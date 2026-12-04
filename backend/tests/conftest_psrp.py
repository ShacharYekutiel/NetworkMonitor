"""[infra-S6] S6-Q5 — pytest fixtures for the PSRP stub (tests/sim/psrp; README.md there).

Loaded from ``tests/conftest.py`` (``pytest_plugins``). ``stub.py`` runs with this interpreter
(psrpcore, pyspnego's helpers through the WS-Man sim, gssapi for Kerberos) and the ``openssl``
CLI; without openssl or psrpcore the fixtures skip.

Fixtures:
  ``psrp_stub_factory``  ``start(version="se", servers=None, kdc=None, kerberos_users=None,
                         allow_basic=False, profile="exact", capture=None)`` → :class:`PsrpStub`;
                         everything started is stopped at teardown. ``capture``: [infra-S6] a
                         `netmon infra-capture` file whose cmdlet rows it serves (``servers`` then
                         take its placeholder names). ``servers``: ``["QA-EXSE-01=127.0.0.151",
                         "QA-EXSE-02=127.0.0.152"]`` (names of tests/sim/psrp/org.py; one process,
                         one CA, the same ports on every address). ``kdc``: a :class:`PsrpKdc`.
  ``psrp_stub``          one SE server (QA-EXSE-01 on 127.0.0.1) with Basic allowed (no KDC needed)
  ``psrp_kdc``           (module) a KDC with the PSRP principal set (``setup_kdc.sh psrp``): the
                         SPNs ``HTTP/<fqdn>`` of every organisation server and the user
                         ``svc-exch``; skips when krb5kdc / gssapi are missing. ``.password`` is
                         generated per run.

``PsrpStub.run(plan, ...)`` drives the stub with the reference client (tests/sim/psrp/ref_client.py)
in a subprocess (its own KRB5 environment). The Basic password is generated per run
(``secrets.token_urlsafe``), piped to the stub on stdin and kept only in memory here.
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import secrets
import shutil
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

from tests.conftest_winrm import KDC_SH, WinrmKdc, free_tcp_udp_port

REPO = Path(__file__).resolve().parents[2]
PSRP_DIR = REPO / "tests" / "sim" / "psrp"
STUB = PSRP_DIR / "stub.py"
REF_CLIENT = PSRP_DIR / "ref_client.py"
START_TIMEOUT_S = 20.0


class PsrpKdc(WinrmKdc):
    """The KDC sim with the PSRP principals (``user`` svc-exch)."""

    @property
    def keytab(self) -> Path:
        return self.dir / "psrp.keytab"


@dataclass
class PsrpStub:
    info: dict[str, Any]
    proc: subprocess.Popen[str]
    state_dir: Path
    started_s: float
    kdc: PsrpKdc | None
    _err: Any = field(repr=False)
    _password: str = field(repr=False, default="")

    @property
    def password(self) -> str:
        """The Basic test account's password (only with ``allow_basic``)."""
        return self._password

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
    def https_port(self) -> int:
        return int(self.info["https_port"])

    @property
    def http_port(self) -> int:
        return int(self.info["http_port"])

    def server(self, name: str | None = None) -> dict[str, Any]:
        servers = self.info["servers"]
        if name is None:
            return dict(servers[0])
        return dict(next(s for s in servers if s["name"].lower() == name.lower()))

    def url(self, name: str | None = None, https: bool = True) -> str:
        return str(self.server(name)["https_url" if https else "http_url"])

    # ---- control API (tests/sim/psrp/README.md "Control API")
    def _control(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.info["control_url"] + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 - 127.0.0.1 control API
            return json.loads(r.read() or b"null")

    def log(self) -> list[dict[str, Any]]:
        return list(self._control("GET", "log")["items"])

    def clear_log(self) -> None:
        self._control("DELETE", "log")

    def violations(self) -> list[dict[str, Any]]:
        return list(self._control("GET", "violations")["items"])

    def clear_violations(self) -> None:
        self._control("DELETE", "violations")

    def pipelines(self) -> list[dict[str, Any]]:
        """Every pipeline the stub received: ``{commands: [{name, is_script, parameters: [{name,
        type, value}]}], no_input, server, shell_id, pipeline_id}``."""
        return [e for e in self.log() if e["op"] == "pipeline"]

    def message_types(self, direction: str = "in") -> list[str]:
        return [e["message_type"] for e in self.log() if e["op"] == f"psrp_{direction}"]

    def set_faults(self, *faults: dict[str, Any]) -> None:
        self._control("PUT", "faults", {"faults": list(faults)})

    def clear_faults(self) -> None:
        self._control("DELETE", "faults")

    def set_profile(self, profile: str) -> None:
        self._control("PUT", "profile", {"profile": profile})

    def shells(self) -> list[dict[str, Any]]:
        return list(self._control("GET", "shells")["items"])

    def set_objects(self, cmdlet: str, match: dict[str, str], **values: Any) -> int:
        return int(
            self._control("POST", "objects", {"cmdlet": cmdlet, "match": match, "set": values})[
                "matched"
            ]
        )

    def run(
        self,
        plan: list[dict[str, Any]],
        *,
        server: str | None = None,
        https: bool = True,
        auth: str | None = None,
        user: str | None = None,
        password: str | None = None,
        on_key_request: str = "refuse",
        timeout: float = 30.0,
        receive_timeout: float = 5.0,
        delete: bool = True,
    ) -> dict[str, Any]:
        """One reference-client session (open the pool, each pipeline of ``plan``, close) →
        its JSON result. Kerberos when the stub has a KDC, else Basic."""
        auth = auth or ("kerberos" if self.kdc is not None else "basic")
        srv = self.server(server)
        if auth == "kerberos":
            assert self.kdc is not None
            user = user or self.kdc.user
            password = self.kdc.password if password is None else password
        else:
            user = user or str(self.info["basic"]["user"])
            password = self._password if password is None else password
        cmd = [
            sys.executable,
            str(REF_CLIENT),
            "--url",
            srv["https_url" if https else "http_url"],
            "--auth",
            auth,
            "--user",
            user,
            "--spn-host",
            srv["fqdn"],
            "--ca-file",
            self.ca_file,
            "--plan",
            json.dumps(plan),
            "--on-key-request",
            on_key_request,
            "--timeout",
            str(timeout),
            "--receive-timeout",
            str(receive_timeout),
        ]
        if not delete:
            cmd.append("--no-delete")
        env = dict(os.environ)
        if self.kdc is not None:
            env.update(KRB5_CONFIG=str(self.kdc.krb5_conf), KRB5CCNAME="MEMORY:qa-psrp")
        r = subprocess.run(
            cmd,
            input=password + "\n",
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout + 60,
        )
        assert r.returncode == 0, r.stderr[-3000:]
        return dict(json.loads(r.stdout.strip().splitlines()[-1]))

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
        p = self.state_dir / "stub.err"
        return p.read_text(errors="replace")[-4000:] if p.exists() else ""


def start_psrp_stub(
    state_dir: Path,
    *,
    version: str = "se",
    servers: list[str] | None = None,
    kdc: PsrpKdc | None = None,
    kerberos_users: list[str] | None = None,
    allow_basic: bool = False,
    profile: str = "exact",
    capture: Path | None = None,
) -> PsrpStub:
    state_dir.mkdir(parents=True, exist_ok=True)
    password = secrets.token_urlsafe(18)  # per run; never written anywhere
    cmd = [
        sys.executable,
        str(STUB),
        "--password-stdin",
        "--version",
        version,
        "--profile",
        profile,
        "--state-dir",
        str(state_dir),
    ]
    for s in servers or []:
        cmd += ["--server", s]
    if kdc is not None:
        cmd += ["--kdc-dir", str(kdc.dir)]
    for u in kerberos_users or []:
        cmd += ["--kerberos-user", u]
    if allow_basic:
        cmd.append("--allow-basic")
    if capture is not None:  # [infra-S6] S6-Q4 serve a `netmon infra-capture` file's cmdlet rows
        cmd += ["--capture", str(capture)]
    err = open(state_dir / "stub.err", "wb")  # noqa: SIM115 - closed by PsrpStub.stop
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
    deadline = t0 + START_TIMEOUT_S
    while True:
        try:
            line = lines.get(timeout=max(0.05, deadline - time.monotonic()))
        except queue.Empty:
            line = None
        if line and line.startswith("READY "):
            info = json.loads(line[6:])
            return PsrpStub(info, proc, state_dir, time.monotonic() - t0, kdc, err, password)
        if line is None or time.monotonic() > deadline:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
            err.close()
            tail = (state_dir / "stub.err").read_text(errors="replace")[-2000:]
            raise RuntimeError(f"PSRP stub did not become ready: {tail}")


@pytest.fixture
def psrp_stub_factory(tmp_path: Path) -> Iterator[Callable[..., PsrpStub]]:
    if not shutil.which("openssl"):
        pytest.skip("openssl CLI not found (the PSRP stub makes a per-run test CA with it)")
    if importlib.util.find_spec("psrpcore") is None:
        pytest.skip("psrpcore not installed (the PSRP stub's server side)")
    started: list[PsrpStub] = []

    def start(**kw: Any) -> PsrpStub:
        inst = start_psrp_stub(tmp_path / f"psrp{len(started)}", **kw)
        started.append(inst)
        return inst

    yield start
    for inst in started:
        inst.stop()


@pytest.fixture
def psrp_stub(psrp_stub_factory: Callable[..., PsrpStub]) -> PsrpStub:
    return psrp_stub_factory(allow_basic=True)


@pytest.fixture(scope="module")
def psrp_kdc(tmp_path_factory: pytest.TempPathFactory) -> Iterator[PsrpKdc]:
    if (
        sys.platform == "win32"
        or importlib.util.find_spec("gssapi") is None
        or not KDC_SH.is_file()
    ):
        pytest.skip("needs Linux, python-gssapi and tests/sim/kdc")
    d = tmp_path_factory.mktemp("kdc-psrp")
    port = free_tcp_udp_port()
    r = subprocess.run(
        ["bash", str(KDC_SH), "start", str(d), str(port)], capture_output=True, text=True
    )
    if r.returncode == 3:
        pytest.skip("krb5kdc / kdb5_util not installed")
    assert r.returncode == 0, r.stderr
    pw = secrets.token_urlsafe(18)
    r = subprocess.run(
        ["bash", str(KDC_SH), "psrp", str(d)], input=pw + "\n", capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr
    yield PsrpKdc(d, pw, user="svc-exch", port=port)
    subprocess.run(["bash", str(KDC_SH), "stop", str(d)], capture_output=True)
