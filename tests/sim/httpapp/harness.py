"""Start / drive the HTTP appliance simulator from Python tests (backend pytest, scripts).

    import sys; sys.path.insert(0, "<repo>/tests/sim/httpapp")
    from harness import running_appliance

    with running_appliance(version="2.4.1") as app:
        app.port, app.url("/api/about")
        app.set_version("1.9.2"); app.auth("basic", username="mon", password="pw"); app.deny("/api/v2/services")
        app.volumes(remove="vol-0002"); app.log()

The simulator runs as a subprocess of the current interpreter (stdlib only), on free loopback ports.
`fixture_template(name)` returns the path of a schema-2 fixture template of
`backend/tests/fixtures/templates_infra/` (see its README).
"""

from __future__ import annotations

import json
import subprocess
import sys
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
APPLIANCE = HERE / "appliance.py"
TEMPLATES = ROOT / "backend" / "tests" / "fixtures" / "templates_infra"


def fixture_template(name: str) -> Path:
    p = TEMPLATES / name
    if not p.exists():
        raise FileNotFoundError(p)
    return p


class Appliance:
    def __init__(
        self,
        proc: subprocess.Popen[str],
        host: str,
        port: int,
        control_port: int,
        tls: bool,
    ) -> None:
        self.proc, self.host, self.port, self.control_port, self.tls = (
            proc,
            host,
            port,
            control_port,
            tls,
        )

    def url(self, path: str = "/") -> str:
        return f"{'https' if self.tls else 'http'}://{self.host}:{self.port}{path}"

    # ------------------------------------------------------------ control API
    def _ctl(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.control_port}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 - loopback test control port
            return json.loads(r.read() or b"null")

    def state(self) -> dict[str, Any]:
        return self._ctl("GET", "/state")

    def reset(self) -> None:
        self._ctl("POST", "/reset", {})

    def set_version(self, version: str, **facts: str) -> None:
        self._ctl("POST", "/version", {"version": version, **facts})

    def auth(self, mode: str, **creds: str) -> None:
        self._ctl("POST", "/auth", {"mode": mode, **creds})

    def deny(self, *paths: str) -> None:
        self._ctl("POST", "/deny", {"paths": list(paths)})

    def down(self, status: int = 503) -> None:
        self._ctl("POST", "/down", {"status": status})

    def up(self) -> None:
        self._ctl("POST", "/up", {})

    def latency(self, ms: int) -> None:
        self._ctl("POST", "/latency", {"ms": ms})

    def health(self, **h: Any) -> None:
        self._ctl("POST", "/health", h)

    def volumes(self, **verb: Any) -> None:
        self._ctl("POST", "/volumes", verb)

    def services(self, **verb: Any) -> None:
        self._ctl("POST", "/services", verb)

    def log(self) -> list[dict[str, Any]]:
        return self._ctl("GET", "/log")

    def clear_log(self) -> None:
        self._ctl("DELETE", "/log")

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def start_appliance(
    version: str = "2.4.1",
    host: str = "127.0.0.1",
    cert: str | None = None,
    key: str | None = None,
) -> Appliance:
    cmd = [sys.executable, "-I", str(APPLIANCE), "--host", host, "--version", version]
    if cert:
        cmd += ["--cert", cert, "--key", key or ""]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert proc.stdout is not None
    line = proc.stdout.readline().strip()
    if not line.startswith("READY "):
        proc.kill()
        raise RuntimeError(
            f"appliance simulator did not start: {line!r} {proc.stderr.read() if proc.stderr else ''}"
        )
    _, port, ctl = line.split()
    return Appliance(proc, host, int(port), int(ctl), tls=bool(cert))


@contextmanager
def running_appliance(**kw: Any) -> Iterator[Appliance]:
    app = start_appliance(**kw)
    try:
        yield app
    finally:
        app.stop()
