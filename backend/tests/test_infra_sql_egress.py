"""[infra-S5] NL-2 — the egress filter on every SQL Server connection (architecture § IT.10.3):
addresses checked at request time and again at connect, for the TDS connection and the SQL
Browser request; each checked address tried in turn only when the **connect** fails; a TLS
failure or a pre-login answer ends the attempt (the password is never sent twice). The TDS
stub's log proves which address got which packet. (The connection-test parts: S5-04.)"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Iterator
from typing import Any

import pytest

from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx
from netmon.infra.sql import browser, connect
from netmon.infra.sql import session as S
from netmon.infra.sql.client import SqlError
from netmon.util import egress

NAME = "sql.example.test"
DBS = "SELECT name, state_desc FROM sys.databases"


@pytest.fixture
def loopback() -> Iterator[None]:
    egress.override_loopback(True)
    yield
    egress.override_loopback(None)


@pytest.fixture
def names(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    table: dict[str, list[str]] = {}
    real = egress._resolve

    async def fake(host: str, port: int) -> list[str]:
        if host in table:
            return list(table[host])
        return await real(host, port)

    monkeypatch.setattr(egress, "_resolve", fake)
    return table


def _secret(stub: Any, **kw: Any) -> dict[str, Any]:
    return {
        "auth": "sql", "username": stub.username, "password": stub.password, "port": stub.port,
        "encrypt": "mandatory", "verify_tls": False, "pinned_sha256": stub.cert_sha256, **kw,
    }  # fmt: skip


def _free_port(addr: str) -> int:
    s = socket.socket()
    s.bind((addr, 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def test_blocked_host_refused_before_any_packet(tds_sim: Any) -> None:
    """Loopback is blocked by default: nothing reaches the server, at request time."""
    egress.override_loopback(False)
    try:
        s = S.SqlSession()
        with pytest.raises(CollectFailure) as e:
            await s.open(DeviceRef(1, "x", tds_sim.host), _secret(tds_sim))
        assert (e.value.step, e.value.error_class) == ("connect", "refused")
        with pytest.raises(SqlError) as e2:
            await S.open_connection(tds_sim.host, _secret(tds_sim), S.SqlLimits())
        assert (e2.value.step, e2.value.reason) == ("connect", "refused")
        for host in ("169.254.169.254", "metadata.google.internal"):
            with pytest.raises(SqlError):
                await connect.addresses(host, 1433)
    finally:
        egress.override_loopback(None)
    assert tds_sim.entries() == []


async def test_checked_again_at_connect(
    loopback: None, tds_sim: Any, names: dict[str, list[str]]
) -> None:
    """A name re-pointed after the request-time check (to a blocked address) is refused at
    connect: the addresses are checked again for every connection."""
    names[NAME] = [tds_sim.host]
    s = S.SqlSession()
    await s.open(DeviceRef(1, "x", NAME), _secret(tds_sim))
    names[NAME] = ["169.254.169.254"]
    with pytest.raises(SqlError) as e:
        await s.connect(ExecCtx())
    assert (e.value.step, e.value.reason) == ("connect", "refused")
    assert tds_sim.entries() == []


async def test_refusing_first_address_then_second(
    loopback: None, tds_sim_factory: Any, loopback_addresses: Any, names: dict[str, list[str]]
) -> None:
    a1, a2 = loopback_addresses(2)
    stub = tds_sim_factory("2022", addresses=(a2,))
    names[NAME] = [a1, a2]  # nothing listens on a1 at the stub's port: refused
    s = S.SqlSession()
    await s.open(DeviceRef(1, "x", NAME), _secret(stub))
    conn = await s.connect(ExecCtx())
    conn.close()
    assert (s.address, s.addresses_tried) == (a2, 2)
    assert {e["addr"] for e in stub.entries()} == {a2}
    assert stub.login7_with_password(a2) == 1


async def test_no_prelogin_answer_moves_on(
    loopback: None, tds_sim_factory: Any, loopback_addresses: Any, names: dict[str, list[str]]
) -> None:
    a1, a2 = loopback_addresses(2)
    stub = tds_sim_factory("2022", addresses=(a1, a2))
    stub.set_fault("drop_after_prelogin", answer=False, address=a1)
    names[NAME] = [a1, a2]
    s = S.SqlSession()
    await s.open(DeviceRef(1, "x", NAME), _secret(stub))
    conn = await s.connect(ExecCtx())
    conn.close()
    assert s.address == a2
    assert stub.entries("prelogin", a1) and stub.entries("login7", a1) == []
    assert stub.login7_with_password(a2) == 1


async def test_prelogin_answer_is_final(
    loopback: None, tds_sim_factory: Any, loopback_addresses: Any, names: dict[str, list[str]]
) -> None:
    """A server that answered the pre-login and then closed: that server's answer, no second
    address."""
    a1, a2 = loopback_addresses(2)
    stub = tds_sim_factory("2022", addresses=(a1, a2))
    stub.set_fault("drop_after_prelogin", answer=True, address=a1)
    names[NAME] = [a1, a2]
    s = S.SqlSession()
    await s.open(DeviceRef(1, "x", NAME), _secret(stub))
    with pytest.raises(SqlError) as e:
        await s.connect(ExecCtx())
    assert e.value.step == "tls"
    assert stub.entries("connect", a2) == []


async def test_tls_failure_on_first_address_no_second_attempt(
    loopback: None, tds_sim_factory: Any, loopback_addresses: Any, names: dict[str, list[str]]
) -> None:
    a1, a2 = loopback_addresses(2)
    stub = tds_sim_factory("2022", addresses=(a1, a2))
    stub.set_fault("tls_cert", "wrong_ca", address=a1)
    names[NAME] = [a1, a2]
    s = S.SqlSession()
    await s.open(DeviceRef(1, "x", NAME), _secret(stub))  # pinned to the good certificate
    with pytest.raises(SqlError) as e:
        await s.connect(ExecCtx())
    assert (e.value.step, e.value.reason) == ("tls", "tls")
    stub.wait_for("close", addr=a1)
    assert stub.entries("connect", a2) == []
    assert stub.login7_with_password() == 0


async def test_login_failure_on_first_address_no_second_attempt(
    loopback: None, tds_sim_factory: Any, loopback_addresses: Any, names: dict[str, list[str]]
) -> None:
    a1, a2 = loopback_addresses(2)
    stub = tds_sim_factory("2022", addresses=(a1, a2))
    stub.set_fault("login_failed", address=a1)
    names[NAME] = [a1, a2]
    s = S.SqlSession()
    await s.open(DeviceRef(1, "x", NAME), _secret(stub))
    with pytest.raises(SqlError) as e:
        await s.connect(ExecCtx())
    assert e.value.reason == "login_failed"
    assert stub.login7_with_password() == 1 and stub.entries("connect", a2) == []


async def test_all_addresses_fail(loopback: None, names: dict[str, list[str]]) -> None:
    port = _free_port("127.0.0.1")
    names[NAME] = ["127.0.0.1"]
    sec = {"auth": "sql", "username": "u", "password": "p", "port": port,
           "encrypt": "mandatory", "verify_tls": False, "pinned_sha256": "00" * 32}  # fmt: skip
    with pytest.raises(SqlError) as e:
        await S.open_connection(NAME, sec, S.SqlLimits())
    assert (e.value.step, e.value.reason, e.value.final) == ("connect", "refused", True)
    names[NAME] = []
    with pytest.raises(SqlError) as e2:
        await connect.addresses(NAME, port)
    assert (e2.value.step, e2.value.reason) == ("resolve", "unreachable")


# ------------------------------------------------------------------ SQL Browser (UDP 1434)
class _Browser(asyncio.DatagramProtocol):
    def __init__(self, answer: bytes | None) -> None:
        self.answer = answer
        self.got: list[tuple[bytes, Any]] = []
        self.transport: Any = None

    def connection_made(self, transport: Any) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self.got.append((data, addr))
        if self.answer is not None:
            self.transport.sendto(self.answer, addr)


def _svr_resp(text: str) -> bytes:
    raw = text.encode("ascii")
    return bytes([0x05]) + len(raw).to_bytes(2, "little") + raw


async def _udp(answer: bytes | None) -> tuple[Any, _Browser, int]:
    loop = asyncio.get_running_loop()
    transport, proto = await loop.create_datagram_endpoint(
        lambda: _Browser(answer), local_addr=("127.0.0.1", 0)
    )
    return transport, proto, transport.get_extra_info("sockname")[1]


async def test_browser_lookup(
    loopback: None, monkeypatch: pytest.MonkeyPatch, names: dict[str, list[str]]
) -> None:
    text = (
        "ServerName;SQL1;InstanceName;OTHER;IsClustered;No;Version;16.0;tcp;1500;;"
        "ServerName;SQL1;InstanceName;INST1;IsClustered;No;Version;16.0;tcp;49733;;"
    )
    transport, proto, port = await _udp(_svr_resp(text))
    try:
        names[NAME] = ["127.0.0.1"]
        assert await browser.lookup_port(NAME, "inst1", 2000, port=port) == 49733
        assert proto.got[0][0] == b"\x04inst1\x00"
        assert len(proto.got) == 1  # one request
        with pytest.raises(SqlError) as e:
            await browser.lookup_port(NAME, "nope", 2000, port=port)
        assert e.value.reason == "instance_not_found"
        # through the session: no port, use_browser, an instance → the Browser's port
        monkeypatch.setattr(browser, "PORT", port)
        t = await S.resolve_target(
            NAME, {"instance": "INST1", "use_browser": True, "port": None}, S.SqlLimits()
        )
        assert (t.port, t.addresses) == (49733, ["127.0.0.1"])
        # a port wins over the Browser (no request)
        n = len(proto.got)
        t2 = await S.resolve_target(
            NAME, {"instance": "INST1", "use_browser": True, "port": 1444}, S.SqlLimits()
        )
        assert t2.port == 1444 and len(proto.got) == n
        # no Browser without use_browser: 1433
        t3 = await S.resolve_target(NAME, {"instance": "INST1"}, S.SqlLimits())
        assert t3.port == 1433 and len(proto.got) == n
    finally:
        transport.close()


async def test_browser_no_answer(loopback: None) -> None:
    transport, proto, port = await _udp(None)
    try:
        with pytest.raises(SqlError) as e:
            await browser.lookup_port("127.0.0.1", "INST1", 200, port=port)
        assert (e.value.step, e.value.reason) == ("connect", "browser_no_answer")
        assert len(proto.got) == 1
    finally:
        transport.close()


async def test_browser_blocked_address_refused() -> None:
    egress.override_loopback(False)
    transport, proto, port = await _udp(_svr_resp("InstanceName;INST1;tcp;1;;"))
    try:
        with pytest.raises(SqlError) as e:
            await browser.lookup_port("127.0.0.1", "INST1", 500, port=port)
        assert (e.value.step, e.value.reason) == ("connect", "refused")
        await asyncio.sleep(0.05)
        assert proto.got == []  # nothing was sent
    finally:
        transport.close()
        egress.override_loopback(None)


def test_browser_parse() -> None:
    assert browser.parse(_svr_resp("InstanceName;A;tcp;1500;;"), "a") == 1500
    for bad in (b"", b"\x04xx", _svr_resp("InstanceName;A;np;x;;"), _svr_resp("x;y;;")):
        with pytest.raises(SqlError):
            browser.parse(bad, "a")
    assert browser.request("INST1") == b"\x04INST1\x00"
