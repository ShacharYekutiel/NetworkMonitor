"""[infra-S3] S3-Q0 — pytest fixtures for the WS-Man (WinRM) simulator (tests/sim/winrm;
README.md there).

Loaded from ``tests/conftest.py`` (``pytest_plugins``). ``server.py`` runs with this interpreter
(it needs pyspnego, a main dependency, for NTLM; gssapi only for Kerberos) and the ``openssl``
CLI; without openssl the fixtures skip.

Fixtures:
  ``winrm_sim_factory``  ``start(version="2022", kdc=None, kerberos_users=None, capture=None)`` →
                         :class:`WinrmSim`; everything started is stopped at teardown. ``kdc``: a
                         ``tests/sim/kdc`` directory after ``setup_kdc.sh winrm`` (the Kerberos
                         acceptor with its ``winrm.keytab``).
  ``winrm_sim``          one 2022 instance, no Kerberos
  ``winrm_kdc``          (module) a KDC with the WinRM principal set; skips when krb5kdc / gssapi
                         are missing. ``.password`` is its svc-read password (generated per run).

The accounts' password is generated per run here (``secrets.token_urlsafe``), piped to the
simulator on stdin and handed to the tests as ``WinrmSim.password``; no password is stored in the
repository.
"""

from __future__ import annotations

import importlib.util
import json
import os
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
WINRM_DIR = REPO / "tests" / "sim" / "winrm"
SERVER = WINRM_DIR / "server.py"
KDC_SH = REPO / "tests" / "sim" / "kdc" / "setup_kdc.sh"
START_TIMEOUT_S = 20.0


@dataclass
class WinrmSim:
    info: dict[str, Any]
    proc: subprocess.Popen[str]
    state_dir: Path
    started_s: float
    _err: Any = field(repr=False)
    _password: str = field(repr=False, default="")

    @property
    def https_url(self) -> str:
        return str(self.info["https_url"])

    @property
    def http_url(self) -> str:
        return str(self.info["http_url"])

    @property
    def host(self) -> str:
        return str(self.info["host"])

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
    def password(self) -> str:
        return self._password

    def username(self, profile: str = "nonadmin", domain: bool = False) -> str:
        user = str(self.info["profiles"][profile])
        return f"{self.info['domain']}\\{user}" if domain else user

    def client_cert(self, profile: str = "nonadmin") -> tuple[str, str]:
        c = self.info["client_certs"][profile]
        return str(c["cert_file"]), str(c["key_file"])

    def ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.create_default_context(cafile=self.ca_file)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return ctx

    # ---- control API (tests/sim/winrm/README.md "Control API")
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

    def set_instances(self, cls: str, match: dict[str, Any], **values: Any) -> int:
        return int(
            self._control("POST", "instances", {"class": cls, "match": match, "set": values})[
                "matched"
            ]
        )

    def eventlog_add(self, log: str, *events: dict[str, Any]) -> list[dict[str, Any]]:
        return list(self._control("POST", "eventlog", {"log": log, "add": list(events)})["items"])

    def eventlog_clear(self, log: str) -> None:
        self._control("POST", "eventlog", {"log": log, "clear": True})

    def set_registry(self, key: str, value: dict[str, Any]) -> None:
        self._control("POST", "registry", {"key": key, "value": value})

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


def start_winrm_sim(
    state_dir: Path,
    *,
    version: str = "2022",
    kdc: Path | None = None,
    kerberos_users: dict[str, str] | None = None,
    capture: Path | None = None,
) -> WinrmSim:
    state_dir.mkdir(parents=True, exist_ok=True)
    password = secrets.token_urlsafe(18)  # per run; never written anywhere
    cmd = [
        sys.executable,
        str(SERVER),
        "--password-stdin",
        "--version",
        version,
        "--state-dir",
        str(state_dir),
    ]
    if kdc is not None:
        cmd += ["--kdc-dir", str(kdc)]
    if capture is not None:  # an `netmon infra-capture` file of a winrm binding (S3-Q4)
        cmd += ["--capture", str(capture)]
    for name, profile in (kerberos_users or {}).items():
        cmd += ["--kerberos-user", f"{name}={profile}"]
    err = open(state_dir / "server.err", "wb")  # noqa: SIM115 - closed by WinrmSim.stop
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
            return WinrmSim(info, proc, state_dir, time.monotonic() - t0, err, password)
        if line is None or time.monotonic() > deadline:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
            err.close()
            tail = (state_dir / "server.err").read_text(errors="replace")[-2000:]
            raise RuntimeError(f"WinRM simulator did not become ready: {tail}")


@pytest.fixture
def winrm_sim_factory(tmp_path: Path) -> Iterator[Callable[..., WinrmSim]]:
    if not shutil.which("openssl"):
        pytest.skip("openssl CLI not found (the WinRM simulator makes a per-run test CA with it)")
    if importlib.util.find_spec("spnego") is None:
        pytest.skip("pyspnego not installed (the WinRM simulator's NTLM / Negotiate acceptor)")
    started: list[WinrmSim] = []

    def start(**kw: Any) -> WinrmSim:
        inst = start_winrm_sim(tmp_path / f"winrm{len(started)}", **kw)
        started.append(inst)
        return inst

    yield start
    for inst in started:
        inst.stop()


@pytest.fixture
def winrm_sim(winrm_sim_factory: Callable[..., WinrmSim]) -> WinrmSim:
    return winrm_sim_factory()


@dataclass
class WinrmKdc:
    dir: Path
    password: str = field(repr=False)
    user: str = "svc-read"
    port: int = 0

    def ensure_up(self) -> None:
        """The KDC answers (a TGT for the WinRM user over TCP, as the product asks); a KDC that died
        or stopped answering under load is restarted on the same port (`setup_kdc.sh start` is
        idempotent and waits up to 10 s for an answer). Called by each Kerberos test: the fixture is
        module-scoped and a long run can lose the process."""
        if self._answers():
            return
        subprocess.run(["bash", str(KDC_SH), "stop", str(self.dir)], capture_output=True)
        r = subprocess.run(
            ["bash", str(KDC_SH), "start", str(self.dir), str(self.port)],
            capture_output=True, text=True,
        )  # fmt: skip
        assert r.returncode == 0, f"KDC restart failed: {r.stderr[-1000:]}"
        deadline = time.monotonic() + 15
        while not self._answers():
            assert time.monotonic() < deadline, "the KDC does not answer after a restart"
            time.sleep(0.3)

    def _answers(self) -> bool:
        cc = self.dir / "ccache_health"
        env = {**os.environ, "KRB5_CONFIG": str(self.krb5_conf)}
        try:
            r = subprocess.run(
                ["kinit", "-c", f"FILE:{cc}", self.user], input=self.password + "\n",
                capture_output=True, text=True, env=env, timeout=10,
            )  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            return False
        finally:
            cc.unlink(missing_ok=True)
        return r.returncode == 0

    @property
    def krb5_conf(self) -> Path:
        return self.dir / "krb5.conf"

    @property
    def client_keytab(self) -> Path:
        return self.dir / f"{self.user}.keytab"


def free_tcp_udp_port(lo: int = 20000, hi: int = 32000) -> int:
    """A port in [lo, hi) that is free for TCP and UDP on 127.0.0.1 right now."""
    import random
    import socket

    for _ in range(500):
        p = random.randrange(lo, hi)
        socks = []
        try:
            for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
                s = socket.socket(socket.AF_INET, kind)
                socks.append(s)
                s.bind(("127.0.0.1", p))
        except OSError:
            continue
        finally:
            for s in socks:
                s.close()
        return p
    raise RuntimeError("no free TCP+UDP port for the KDC")


@pytest.fixture(scope="module")
def winrm_kdc(tmp_path_factory: pytest.TempPathFactory) -> Iterator[WinrmKdc]:
    if (
        sys.platform == "win32"
        or importlib.util.find_spec("gssapi") is None
        or not KDC_SH.is_file()
    ):
        pytest.skip("needs Linux, python-gssapi and tests/sim/kdc")
    d = tmp_path_factory.mktemp("kdc-winrm")
    # a port below the ephemeral range, free for TCP and UDP (as tests/e2e/run.sh picks them): a
    # port the kernel handed out for bind(0) and released can be taken by any outgoing connection
    # before krb5kdc binds it, and krb5kdc listens on both protocols
    port = free_tcp_udp_port()
    r = subprocess.run(
        ["bash", str(KDC_SH), "start", str(d), str(port)], capture_output=True, text=True
    )
    if r.returncode == 3:
        pytest.skip("krb5kdc / kdb5_util not installed")
    assert r.returncode == 0, r.stderr
    pw = secrets.token_urlsafe(18)
    r = subprocess.run(
        ["bash", str(KDC_SH), "winrm", str(d)], input=pw + "\n", capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr
    yield WinrmKdc(d, pw, port=port)
    subprocess.run(["bash", str(KDC_SH), "stop", str(d)], capture_output=True)
