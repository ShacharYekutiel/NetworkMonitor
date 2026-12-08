"""[infra-S2] S2-Q0 — pytest fixtures for the ONTAP REST mock (tests/sim/ontap; README.md there).

Loaded from ``tests/conftest.py`` (``pytest_plugins``). ``server.py`` is started with this
interpreter (standard library only), prints one ``READY {json}`` line and stops on SIGTERM. It
needs the ``openssl`` CLI for the per-run test CA; without it the fixtures skip with that reason.

Fixtures:
  ``ontap_mock_factory``  ``start(release="9.12.1", scale=False, capture=None)``
                          → :class:`OntapMock`;
                          everything started is stopped at teardown
  ``ontap_mock``          one 9.12.1 instance with the small cluster

The account password is generated per run here (``secrets.token_urlsafe``), handed to the mock on
stdin and to the tests as ``OntapMock.password``; the READY line, files and logs never carry it, and
no password is stored in the repository.
"""

from __future__ import annotations

import importlib.util
import json
import queue
import secrets
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
ONTAP_DIR = REPO / "tests" / "sim" / "ontap"
SERVER = ONTAP_DIR / "server.py"
START_TIMEOUT_S = 20.0
SCALED_START_TIMEOUT_S = 60.0


def _load_profiles() -> Any:
    spec = importlib.util.spec_from_file_location("ontap_profiles", ONTAP_DIR / "profiles.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ONTAP_PROFILES: dict[str, str] = dict(_load_profiles().PROFILES)


@dataclass
class OntapMock:
    info: dict[str, Any]
    proc: subprocess.Popen[str]
    state_dir: Path
    started_s: float
    _err: Any = field(repr=False)
    _password: str = field(repr=False, default="")

    # ---- connection facts
    @property
    def url(self) -> str:
        return str(self.info["url"])

    @property
    def host(self) -> str:
        return str(self.info["host"])

    @property
    def port(self) -> int:
        return int(self.info["port"])

    @property
    def ca_file(self) -> str:
        return str(self.info["ca_file"])

    @property
    def ca_pem(self) -> str:
        return Path(self.ca_file).read_text(encoding="ascii")

    @property
    def cert_sha256(self) -> str:
        return str(self.info["cert_sha256"])

    @property
    def release(self) -> str:
        return str(self.info["release"])

    @property
    def password(self) -> str:
        return self._password

    def username(self, profile: str = "ro") -> str:
        return ONTAP_PROFILES[profile]

    def ssl_context(self) -> ssl.SSLContext:
        return ssl.create_default_context(cafile=self.ca_file)

    # ---- control API (tests/sim/ontap/README.md "Control API")
    def _control(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.info["control_url"] + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        with urllib.request.urlopen(req, context=self.ssl_context(), timeout=10) as r:  # noqa: S310 - https, test CA
            return json.loads(r.read() or b"null")

    def log(self) -> list[dict[str, Any]]:
        return list(self._control("GET", "log")["items"])

    def clear_log(self) -> None:
        self._control("DELETE", "log")

    def set_faults(self, *faults: dict[str, Any]) -> None:
        self._control("PUT", "faults", {"faults": list(faults)})

    def clear_faults(self) -> None:
        self._control("DELETE", "faults")

    def add_ems(self, *events: dict[str, Any]) -> list[dict[str, Any]]:
        return list(self._control("POST", "ems", {"events": list(events)})["items"])

    def update_record(self, path: str, key: str, **values: Any) -> dict[str, Any]:
        """`values` keyed by dotted path with `__` for `.` (``space__used=…``)."""
        sets = {k.replace("__", "."): v for k, v in values.items()}
        return dict(self._control("POST", "records", {"path": path, "key": key, "set": sets}))

    def delete_record(self, path: str, key: str) -> None:
        self._control("POST", "records", {"path": path, "key": key, "delete": True})

    def add_record(self, path: str, record: dict[str, Any]) -> None:
        self._control("POST", "records", {"path": path, "add": record})

    # ---- lifecycle
    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        self._err.close()

    def logs(self) -> str:
        p = self.state_dir / "server.err"
        return p.read_text(errors="replace")[-4000:] if p.exists() else ""


def start_ontap_mock(
    state_dir: Path, *, release: str = "9.12.1", scale: bool = False, capture: Path | None = None
) -> OntapMock:
    state_dir.mkdir(parents=True, exist_ok=True)
    password = secrets.token_urlsafe(18)  # per run; never written anywhere
    cmd = [sys.executable, str(SERVER), "--password-stdin", "--release", release]
    cmd += ["--state-dir", str(state_dir)]
    if scale:
        cmd.append("--scale")
    if capture is not None:
        cmd += ["--capture", str(capture)]
    err = open(state_dir / "server.err", "wb")  # noqa: SIM115 - closed by OntapMock.stop
    t0 = time.monotonic()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=err, stdin=subprocess.PIPE, text=True
    )
    assert proc.stdin is not None
    proc.stdin.write(password + "\n")
    proc.stdin.close()
    lines: queue.Queue[str | None] = queue.Queue()

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=reader, daemon=True).start()
    deadline = t0 + (SCALED_START_TIMEOUT_S if scale else START_TIMEOUT_S)
    while True:
        try:
            line = lines.get(timeout=max(0.05, deadline - time.monotonic()))
        except queue.Empty:
            line = None
        if line and line.startswith("READY "):
            info = json.loads(line[6:])
            return OntapMock(info, proc, state_dir, time.monotonic() - t0, err, password)
        if line is None or time.monotonic() > deadline:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
            err.close()
            tail = (state_dir / "server.err").read_text(errors="replace")[-2000:]
            raise RuntimeError(f"ONTAP mock did not become ready: {tail}")


@pytest.fixture
def ontap_mock_factory(tmp_path: Path) -> Iterator[Callable[..., OntapMock]]:
    if not shutil.which("openssl"):
        pytest.skip("openssl CLI not found (the ONTAP mock makes a per-run test CA with it)")
    started: list[OntapMock] = []

    def start(**kw: Any) -> OntapMock:
        inst = start_ontap_mock(tmp_path / f"ontap{len(started)}", **kw)
        started.append(inst)
        return inst

    yield start
    for inst in started:
        inst.stop()


@pytest.fixture
def ontap_mock(ontap_mock_factory: Callable[..., OntapMock]) -> OntapMock:
    return ontap_mock_factory()
