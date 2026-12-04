"""[infra-S7] S7-Q1 — pytest fixtures for the SharePoint HTTP mock (tests/sim/sharepoint_http.py)
and the S7 simulator data (architecture § IT.12.13).

Loaded from ``tests/conftest.py`` (``pytest_plugins``). The mock runs with this interpreter (it
needs ``cryptography`` for the per-run PKI). No password exists in the mock; the WS-Man sim's
SharePoint overlays come through ``winrm_sim_factory(sharepoint=..., sharepoint_acl=...)``
(conftest_winrm) and the TDS fixtures through ``tds_sim_factory(capture=sharepoint_tds("se"))``.

Fixtures / helpers:
  ``sharepoint_http_factory``  ``start(farm="QA-SPFARM-SE", base_address=None, sites=None)`` →
                               :class:`SharePointHttp`; each start gets its own block of loopback
                               addresses (127.0.0.170 + 10·n); stopped at teardown. ``sites``: a
                               sites file in place of http_sites.json (an S7-Q5 capture of a
                               ``sharepoint_farm`` binding, ``farm="farm-1"``).
  ``sharepoint_http``          one ``QA-SPFARM-SE`` mock.
  ``sharepoint_tds(version)``  the ``tests/sim/tds/fixtures/sharepoint_<version>.json`` document.
  ``sharepoint_farm_model()``  the ``tests/sim/winrm/sharepoint/farm.py`` module.
"""

from __future__ import annotations

import importlib.util
import ipaddress
import json
import queue
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
MOCK = REPO / "tests" / "sim" / "sharepoint_http.py"
SP_DIR = REPO / "tests" / "sim" / "winrm" / "sharepoint"
TDS_FIXTURES = REPO / "tests" / "sim" / "tds" / "fixtures"
START_TIMEOUT_S = 20.0


def sharepoint_farm_model() -> ModuleType:
    spec = importlib.util.spec_from_file_location("sp_farm_model", SP_DIR / "farm.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("sp_farm_model", mod)
    spec.loader.exec_module(mod)
    return mod


def sharepoint_tds(version: str) -> dict[str, Any]:
    return dict(
        json.loads((TDS_FIXTURES / f"sharepoint_{version}.json").read_text(encoding="utf-8"))
    )


@dataclass
class SharePointHttp:
    info: dict[str, Any]
    proc: subprocess.Popen[str]
    _err: Any = field(repr=False)

    @property
    def port(self) -> int:
        return int(self.info["port"])

    @property
    def http_port(self) -> int:
        return int(self.info["http_port"])

    @property
    def lb(self) -> str | None:
        return self.info["lb"]

    @property
    def ca_file(self) -> str:
        return str(self.info["ca_file"])

    @property
    def ca_pem(self) -> str:
        return Path(self.ca_file).read_text(encoding="ascii")

    def address(self, listener: str) -> str:
        """The loopback address of ``"lb"`` or a member server (``"QA-SPSE-02"``)."""
        return str(self.info["listeners"][listener]["address"])

    def ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.create_default_context(cafile=self.ca_file)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return ctx

    def get(
        self,
        listener: str,
        vhost: str,
        path: str = "/",
        *,
        scheme: str = "https",
        verify: bool = True,
        headers: dict[str, str] | None = None,
        method: str = "GET",
    ) -> tuple[int, dict[str, list[str]], bytes]:
        """One request to ``listener``'s address with SNI and ``Host`` = ``vhost`` (the way S7's
        ``http_get.vhost`` is specified: the destination never changes, only SNI / Host)."""
        import http.client

        addr = self.address(listener)
        if scheme == "https":
            ctx = self.ssl_context()
            if not verify:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            raw = socket.create_connection((addr, self.port), timeout=10)
            sock: socket.socket = ctx.wrap_socket(raw, server_hostname=vhost)
        else:
            sock = socket.create_connection((addr, self.http_port), timeout=10)
        conn = http.client.HTTPConnection(vhost, timeout=10)
        conn.sock = sock
        try:
            conn.request(method, path, headers={"Host": vhost, **(headers or {})})
            r = conn.getresponse()
            body = r.read()
            hdrs: dict[str, list[str]] = {}
            for k, v in r.getheaders():
                hdrs.setdefault(k.lower(), []).append(v)
            return r.status, hdrs, body
        finally:
            conn.close()

    # ---- control API (tests/sim/sharepoint_http.py)
    def _control(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.info["control_url"] + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 - loopback control port
            return json.loads(r.read() or b"null")

    def log(self) -> list[dict[str, Any]]:
        return list(self._control("GET", "log")["items"])

    def requests(self) -> list[dict[str, Any]]:
        """The request entries only (no tls_failed / reset / refused stage entries)."""
        return [e for e in self.log() if "stage" not in e]

    def clear_log(self) -> None:
        self._control("DELETE", "log")

    def violations(self) -> list[dict[str, Any]]:
        return list(self._control("GET", "violations")["items"])

    def clear_violations(self) -> None:
        self._control("DELETE", "violations")

    def set_faults(self, *faults: dict[str, Any]) -> None:
        self._control("PUT", "faults", {"faults": list(faults)})

    def clear_faults(self) -> None:
        self._control("DELETE", "faults")

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(5)
        self._err.close()


def start_sharepoint_http(
    state_dir: Path,
    *,
    farm: str = "QA-SPFARM-SE",
    base_address: str = "127.0.0.170",
    sites: Path | None = None,
) -> SharePointHttp:
    state_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(MOCK), "--farm", farm, "--base-address", base_address,
           "--state-dir", str(state_dir)]  # fmt: skip
    if sites is not None:
        cmd += ["--sites", str(sites)]
    err = open(state_dir / "mock.err", "wb")  # noqa: SIM115 - closed by SharePointHttp.stop
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True)
    lines: queue.Queue[str | None] = queue.Queue()

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=reader, daemon=True).start()
    deadline = time.monotonic() + START_TIMEOUT_S
    while True:
        try:
            line = lines.get(timeout=max(0.05, deadline - time.monotonic()))
        except queue.Empty:
            line = None
        if line and line.startswith("READY "):
            return SharePointHttp(json.loads(line[6:]), proc, err)
        if line is None or time.monotonic() > deadline:
            proc.kill()
            proc.wait(5)
            err.close()
            tail = (state_dir / "mock.err").read_text(errors="replace")[-2000:]
            raise RuntimeError(f"SharePoint HTTP mock did not become ready: {tail}")


@pytest.fixture
def sharepoint_http_factory(tmp_path: Path) -> Iterator[Callable[..., SharePointHttp]]:
    if importlib.util.find_spec("cryptography") is None:
        pytest.skip("cryptography not installed (the SharePoint HTTP mock's test PKI)")
    started: list[SharePointHttp] = []

    def start(
        farm: str = "QA-SPFARM-SE", base_address: str | None = None, sites: Path | None = None
    ) -> SharePointHttp:
        base = base_address or str(ipaddress.ip_address("127.0.0.170") + 10 * len(started))
        inst = start_sharepoint_http(
            tmp_path / f"sp-http{len(started)}", farm=farm, base_address=base, sites=sites
        )
        started.append(inst)
        return inst

    yield start
    for inst in started:
        inst.stop()


@pytest.fixture
def sharepoint_http(sharepoint_http_factory: Callable[..., SharePointHttp]) -> SharePointHttp:
    return sharepoint_http_factory()
