"""[infra-S1] A reused keep-alive connection that the server (a vCenter restart, a load
balancer's idle timeout) closed: the call is retried once at once on a fresh connection
(i17 CI evidence: the first collection failed `connect` / `refused` with "BrokenPipeError:
[Errno 32] Broken pipe"). Never retried: a fresh connection that fails, a refused connection,
an authentication or a TLS failure.

The vcsim-marked tests put a TCP proxy between the session and vcsim that can abort the
connections it carries (RST), as a load balancer dropping idle connections does."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import ssl
import struct
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from netmon.infra.collector.interface import CollectFailure, DeviceRef
from netmon.infra.vsphere import client, session


class _Proxy:
    """TCP proxy to `target` in its own threads (plain sockets, no event loop);
    `abort_clients()` resets every connection it carries (SO_LINGER 0: RST)."""

    def __init__(self, host: str, target: int) -> None:
        self.host, self.target = host, target
        self._lock = threading.Lock()
        self._socks: list[socket.socket] = []
        self._srv = socket.create_server((host, 0))
        self.port = self._srv.getsockname()[1]
        self._stop = False

    async def start(self) -> None:
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while not self._stop:
            try:
                c, _ = self._srv.accept()
            except OSError:
                return
            u = socket.create_connection((self.host, self.target))
            with self._lock:
                self._socks += [c, u]
            for a, b in ((c, u), (u, c)):
                threading.Thread(target=self._pipe, args=(a, b), daemon=True).start()

    @staticmethod
    def _pipe(src: socket.socket, dst: socket.socket) -> None:
        with contextlib.suppress(OSError):
            while data := src.recv(65536):
                dst.sendall(data)
        with contextlib.suppress(OSError):
            dst.shutdown(socket.SHUT_WR)

    def abort_clients(self) -> None:
        with self._lock:
            socks, self._socks = self._socks, []
        for sk in socks:
            with contextlib.suppress(OSError):
                sk.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                sk.shutdown(socket.SHUT_RDWR)

    async def stop(self) -> None:
        self._stop = True
        with contextlib.suppress(OSError):
            self._srv.shutdown(socket.SHUT_RDWR)
        self._srv.close()
        self.abort_clients()


def _secret(vc: Any, port: int) -> dict[str, Any]:
    return {
        "username": vc.username,
        "password": vc.password,
        "port": port,
        "verify_tls": True,
        "ca_pem": Path(vc.ca_file).read_text(encoding="ascii"),
    }


@pytest.mark.vcsim
async def test_reused_connection_reset_by_the_server_is_retried_once(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    proxy = _Proxy(vc.host, int(vc.port))
    await proxy.start()
    s = session.VsphereSession()
    try:
        await s.open(DeviceRef(1, "vc", vc.host), _secret(vc, proxy.port))
        assert await s.call(lambda c: c.rootFolder.name) == "Datacenters"
        proxy.abort_clients()  # the kept-alive connection is gone on the server side
        await asyncio.sleep(0.05)
        assert await s.call(lambda c: c.rootFolder.name) == "Datacenters"
        assert s.stale_retries == 1 and not s.broken and s.relogins == 0
    finally:
        await s.close()
        await proxy.stop()


@pytest.mark.vcsim
async def test_reset_then_refused_is_not_retried_again(vcsim_factory: Any) -> None:
    """The retry on a fresh connection is refused (the server is really gone): one retry only,
    the job fails `refused`."""
    vc = vcsim_factory()
    proxy = _Proxy(vc.host, int(vc.port))
    await proxy.start()
    s = session.VsphereSession()
    try:
        await s.open(DeviceRef(1, "vc", vc.host), _secret(vc, proxy.port))
        assert await s.call(lambda c: c.rootFolder.name) == "Datacenters"
        await proxy.stop()  # no listener any more, every connection reset
        await asyncio.sleep(0.05)
        with pytest.raises(CollectFailure) as e:
            await s.call(lambda c: c.rootFolder.name)
        assert e.value.error_class == "refused" and s.stale_retries == 1 and s.broken
        # (a fresh session to the closed port: never retried — the unit tests below; opening
        # one here made the next module's vcsim keep-alive reuse fail, see infra-team.md i17)
    finally:
        await s.close()


# ------------------------------------------------------------------ without vcsim
class _Stub:
    def __init__(self, idle: int) -> None:
        self.pool = [(SimpleNamespace(timeout=None, sock=None), 0.0) for _ in range(idle)]
        self.schemeArgs: dict[str, Any] = {}
        self.dropped = 0

    def DropConnections(self) -> None:  # noqa: N802 - pyVmomi's name
        self.dropped += 1
        self.pool = []


def _session(idle: int) -> tuple[session.VsphereSession, _Stub]:
    s = session.VsphereSession()
    stub = _Stub(idle)
    s._si = SimpleNamespace(_stub=stub)  # noqa: SLF001
    s._content = object()  # noqa: SLF001
    s._pv = client.import_pyvmomi()  # noqa: SLF001
    return s, stub


def _failing(*errors: BaseException) -> tuple[Any, list[int]]:
    calls = [0]

    def fn(_content: Any) -> str:
        calls[0] += 1
        if calls[0] <= len(errors):
            raise errors[calls[0] - 1]
        return "ok"

    return fn, calls


async def test_stale_retry_only_for_a_reused_connection_reset_or_closed() -> None:
    pytest.importorskip("pyVmomi")
    for err in (BrokenPipeError(32, "Broken pipe"), ConnectionResetError(104, "reset")):
        s, stub = _session(idle=1)
        fn, calls = _failing(err)
        assert await s.call(fn) == "ok"
        assert calls[0] == 2 and s.stale_retries == 1 and stub.dropped == 1
    # a fresh connection (nothing idle in the pool): never retried
    s, _ = _session(idle=0)
    fn, calls = _failing(BrokenPipeError(32, "Broken pipe"))
    with pytest.raises(CollectFailure):
        await s.call(fn)
    assert calls[0] == 1 and s.stale_retries == 0


async def test_no_stale_retry_for_refused_auth_or_tls() -> None:
    pytest.importorskip("pyVmomi")
    pv = client.import_pyvmomi()
    verify = ssl.SSLCertVerificationError("x")
    verify.verify_message = "self-signed certificate"
    for err in (
        ConnectionRefusedError(111, "Connection refused"),
        verify,
        ssl.SSLError("handshake failure"),
        pv.vim.fault.InvalidLogin(),
    ):
        s, _ = _session(idle=1)
        fn, calls = _failing(err)
        with pytest.raises(Exception):  # noqa: B017, PT011 - each its own class
            await s.call(fn)
        assert calls[0] == 1 and s.stale_retries == 0, err


async def test_open_login_on_a_closed_keepalive_connection_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The CI failure's path: `open` logs in on the connection the version discovery and
    `RetrieveContent` kept alive; the server closed it meanwhile → "BrokenPipeError: [Errno 32]
    Broken pipe" (`connect` / `refused`). Now: one retry on a fresh connection, then logged in."""
    pytest.importorskip("pyVmomi")
    stub = _Stub(idle=1)
    si = SimpleNamespace(_stub=stub)
    content = SimpleNamespace()

    async def addresses(host: str, port: int, timeout: float = 0) -> list[str]:
        return ["127.0.0.1"]

    logins = [0]

    def login(_content: Any, user: str, password: str) -> None:
        logins[0] += 1
        if logins[0] == 1:
            raise BrokenPipeError(32, "Broken pipe")

    monkeypatch.setattr(session.egress, "checked_addresses", addresses)
    monkeypatch.setattr(client, "connect", lambda *a: (si, content))
    monkeypatch.setattr(client, "login", login)
    monkeypatch.setattr(client, "about", lambda c: {"api_type": "VirtualCenter"})
    s = session.VsphereSession()
    await s.open(DeviceRef(1, "vc", "127.0.0.1"), {"username": "u", "password": "p"})
    assert logins[0] == 2 and s.stale_retries == 1 and s.is_open


async def test_login_retried_only_when_it_cannot_have_reached_the_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`Login` creates a session: a reset while reading its answer (it may have been processed)
    is not retried — no second session; a broken pipe on the write is."""
    pytest.importorskip("pyVmomi")
    for err, retried in (
        (ConnectionResetError(104, "reset"), False),
        (BrokenPipeError(32, "Broken pipe"), True),
    ):
        s, _ = _session(idle=1)
        calls = [0]

        def login(
            _content: Any, user: str, password: str, err: BaseException = err, calls: list = calls
        ) -> None:
            calls[0] += 1
            if calls[0] == 1:
                raise err

        monkeypatch.setattr(client, "login", login)
        if retried:
            s._fresh_on_stale(client.login, object(), "u", "p")  # noqa: SLF001
        else:
            with pytest.raises(ConnectionResetError):
                s._fresh_on_stale(client.login, object(), "u", "p")  # noqa: SLF001
        assert calls[0] == (2 if retried else 1) and s.stale_retries == int(retried)


def test_closed_connection_failure_says_so() -> None:
    """After the one retry a reset / closed connection is still `refused` (the closest class:
    data-model has no class for it) but its text says the server closed the connection."""
    f = session._failure(BrokenPipeError(32, "Broken pipe"))  # noqa: SLF001
    assert (f.step, f.error_class) == ("connect", "refused")
    assert "closed by the server" in str(f)
    assert "closed by the server" not in str(session._failure(ConnectionRefusedError()))  # noqa: SLF001
