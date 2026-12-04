"""[1.8.1] Egress filter everywhere the server connects to an admin-supplied address (security
hardening item 2): more address forms (IPv6 metadata, NAT64 / 6to4 / IPv4-compatible forms of
blocked IPv4 addresses, 0.0.0.0/8), and the SMTP server, AD servers, SIEM targets and the
Telegram API base behind the same filter (resolve once, connect to the checked address)."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from netmon.alerts.email import SmtpError, send_email
from netmon.util import egress, netguard
from tests.conftest import requires_db
from tests.test_141_egress import fake_dns, production_filter  # noqa: F401 - fixture

NEW_FORMS = [
    "fd00:ec2::254",  # AWS metadata over IPv6
    "64:ff9b::a9fe:a9fe",  # NAT64 well-known prefix -> 169.254.169.254
    "64:ff9b:1::a9fe:a9fe",  # NAT64 local-use prefix
    "2002:a9fe:a9fe::",  # 6to4 -> 169.254.169.254
    "::a9fe:a9fe",  # IPv4-compatible -> 169.254.169.254
    "2001:0:4136:e378:8000:63bf:5601:5601",  # Teredo client 169.254.169.254 (inverted bits)
    "0.1.2.3",  # 0.0.0.0/8
    "::ffff:7f00:1",  # loopback, mapped
    "64:ff9b::7f00:1",  # loopback through NAT64
]


@pytest.mark.parametrize("host", NEW_FORMS)
async def test_more_blocked_forms(production_filter: None, host: str) -> None:  # noqa: F811
    with pytest.raises(egress.EgressBlocked):
        await egress.checked_addresses(host, 80)


@pytest.mark.parametrize(
    "host", ["10.1.2.3", "192.168.1.1", "fd12:3456::1", "64:ff9b::a00:1", "2001:db8::1"]
)
async def test_private_and_ordinary_v6_stay_open(
    production_filter: None,  # noqa: F811
    host: str,
) -> None:
    assert await egress.checked_addresses(host, 80) == [host]


def test_teredo_case_is_really_teredo() -> None:
    import ipaddress

    ip = ipaddress.IPv6Address(NEW_FORMS[5])
    assert ip.teredo is not None and str(ip.teredo[1]) == "169.254.169.254"
    assert netguard.blocked_endpoint_host(NEW_FORMS[5]) is not None


# ---------------------------------------------------------------- SMTP
def _smtp(host: str, port: int = 25) -> dict[str, Any]:
    return {
        "host": host,
        "port": port,
        "security": "none",
        "from_address": "nm@example.com",
        "from_name": "NM",
    }


async def test_smtp_to_metadata_is_refused_before_connecting(
    production_filter: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tried: list[Any] = []

    async def no_connect(*a: Any, **k: Any) -> None:
        tried.append(a)
        raise AssertionError("must not connect")

    monkeypatch.setattr(asyncio.get_running_loop(), "sock_connect", no_connect)
    for host in ("169.254.169.254", "fd00:ec2::254", "127.0.0.1", "localhost"):
        with pytest.raises(SmtpError, match="Blocked target"):
            await send_email(_smtp(host), ["a@example.com"], "s", "t")
    assert tried == []


async def test_smtp_rebinding_connects_to_the_checked_address(
    production_filter: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The name is resolved once: the connection goes to that (checked) address."""
    seen = fake_dns(monkeypatch, {"mail.example.net": ["10.20.30.40"]})
    targets: list[Any] = []

    async def fake_connect(sock: socket.socket, address: Any) -> None:
        targets.append(address)
        raise ConnectionRefusedError(111, "refused")

    monkeypatch.setattr(asyncio.get_running_loop(), "sock_connect", fake_connect)
    with pytest.raises(SmtpError):
        await send_email(_smtp("mail.example.net", 587), ["a@example.com"], "s", "t")
    assert seen == ["mail.example.net"] and targets == [("10.20.30.40", 587)]
    fake_dns(monkeypatch, {"mail.example.net": ["169.254.169.254"]})
    with pytest.raises(SmtpError, match="Blocked target"):
        await send_email(_smtp("mail.example.net"), ["a@example.com"], "s", "t")


async def test_smtp_on_loopback_works_with_the_setting(smtp_server: Any) -> None:
    """The suite allows loopback (conftest): a local relay still receives the message over
    the pinned socket."""
    ctl, handler = smtp_server
    await send_email(_smtp("127.0.0.1", ctl.port), ["ops@example.com"], "subj", "body")
    assert handler.messages and handler.messages[0].rcpt_tos == ["ops@example.com"]


@pytest.fixture
def smtp_server() -> Iterator[Any]:
    from aiosmtpd.controller import Controller

    class Handler:
        def __init__(self) -> None:
            self.messages: list[Any] = []

        async def handle_DATA(self, server, session, envelope):  # type: ignore[no-untyped-def] # noqa: N802
            self.messages.append(envelope)
            return "250 OK"

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    handler = Handler()
    ctl = Controller(handler, hostname="127.0.0.1", port=port)
    ctl.start()
    yield ctl, handler
    ctl.stop()


# ---------------------------------------------------------------- SIEM forwarding
@pytest.mark.parametrize("protocol", ["udp", "tcp", "tls"])
async def test_siem_target_on_metadata_is_refused(
    production_filter: None,  # noqa: F811
    protocol: str,
) -> None:
    from netmon.ingest.forward import Target, send_test

    t = Target.from_dict(
        {"id": "abcdef", "name": "x", "host": "169.254.169.254", "port": 514, "protocol": protocol}
    )
    with pytest.raises(egress.EgressBlocked):
        await send_test(t, "1.8.1", timeout_s=2)


async def test_siem_udp_sends_to_the_checked_address(
    production_filter: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from netmon.ingest.forward import Target, send_test

    fake_dns(monkeypatch, {"siem.example.net": ["127.0.0.1"]})
    t = Target.from_dict(
        {"id": "abcdef", "name": "x", "host": "siem.example.net", "port": 5514, "protocol": "udp"}
    )
    with pytest.raises(egress.EgressBlocked):  # resolves to loopback: blocked by default
        await send_test(t, "1.8.1", timeout_s=2)


# ---------------------------------------------------------------- Active Directory
def test_ldap_server_on_metadata_is_refused(production_filter: None) -> None:  # noqa: F811
    from netmon.auth.ldap import _Conn, _Target, _Unavailable
    from netmon.auth.ldap_config import LdapConfig

    cfg = LdapConfig(servers=["169.254.169.254"], timeout_s=1)
    with pytest.raises(_Unavailable, match="Blocked target"):
        _Conn(cfg, _Target("169.254.169.254", 636)).open()
    with pytest.raises(_Unavailable, match="Blocked target"):
        _Conn(cfg, _Target("fd00:ec2::254", 636)).open()


# ---------------------------------------------------------------- Telegram API base
async def test_telegram_api_base_is_filtered(production_filter: None) -> None:  # noqa: F811
    from netmon.alerts import telegram

    saved = telegram.api_base()
    telegram.configure("http://169.254.169.254")
    try:
        with pytest.raises(telegram.TelegramError, match="Blocked target"):
            await telegram.send_telegram(
                {"bot_token": "123456:" + "a" * 30, "chat_id": "1"}, "hello"
            )
    finally:
        telegram.configure(saved)


async def test_telegram_poller_client_is_guarded() -> None:
    from netmon.chatack.telegram_poller import TelegramPollers

    pollers = TelegramPollers.__new__(TelegramPollers)
    pollers.transport = None
    async with pollers._client(5.0) as client:  # noqa: SLF001
        assert isinstance(client._transport, egress.GuardedTransport)  # noqa: SLF001


async def test_assistant_note_telegram_client_is_guarded() -> None:
    from netmon.assistant.features.notes import NoteWorker

    worker = NoteWorker.__new__(NoteWorker)
    worker.transport = None
    async with worker._tg_client() as client:  # noqa: SLF001
        assert isinstance(client._transport, egress.GuardedTransport)  # noqa: SLF001


# ---------------------------------------------------------------- the upgrade decision
def test_loopback_integrations_of_an_upgrade() -> None:
    import importlib

    m = importlib.import_module("netmon.migrations.versions.0028_security_181")
    assert m.loopback_integrations({"host": "localhost"}, None, None) == ["SMTP server localhost"]
    assert m.loopback_integrations(
        {"host": "10.0.0.5"},
        {"servers": ["[::1]:636", "dc1.example.invalid"], "security": "ldaps"},
        [{"name": "siem", "host": "127.0.0.2"}, {"name": "far", "host": "10.1.1.1"}],
    ) == ["Active Directory server ::1", "SIEM target siem"]
    assert m.loopback_integrations({"host": ""}, {}, []) == []


@requires_db
async def test_startup_report_names_blocked_integrations(
    production_filter: None,  # noqa: F811
    rt: Any,
    admin: httpx.AsyncClient,
) -> None:
    from netmon.services import security as security_svc
    from netmon.services import settings as settings_svc

    async with rt.sessionmaker() as session:
        smtp = await settings_svc.get(session, "smtp")
        await settings_svc.put(session, "smtp", {**smtp, "host": "169.254.169.254"})
        await settings_svc.put(
            session,
            "siem_targets",
            [{"id": "abcdef", "name": "loop", "host": "127.0.0.1", "port": 514}],
        )
        await session.commit()
    found = await security_svc.warn_blocked_targets(rt)
    assert "SMTP server" in found and "SIEM target 'loop'" in found


def test_smtp_failure_names_the_real_port_and_tls_mismatch():
    from netmon.alerts.email import _describe_failure

    exc = OSError(
        "Error connecting to mail.example.net on port None: "
        "[SSL: WRONG_VERSION_NUMBER] wrong version number"
    )
    text = _describe_failure(exc, 25, "ssl")
    assert "port None" not in text and "port 25" in text
    assert "465" in text and "STARTTLS" in text
    assert _describe_failure(OSError("timed out"), 587, "starttls") == "timed out"
