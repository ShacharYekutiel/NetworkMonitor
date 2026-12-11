"""[1.10.0] Owner item 8: "a new version is available" (netmon.services.update_check).

OFF: zero outbound requests and no scheduled task. ON (mocked): the banner for admins only, a
dismissal per version, quiet failures with their cause, the exact request, at most one check per
interval (also across a restart)."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import socket
import ssl
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from netmon import __version__, tlsutil
from netmon.services import settings as settings_svc
from netmon.services import update_check as svc
from netmon.util import egress
from tests.conftest import TEST_DATABASE_URL, requires_db

DEFAULT_URL = "https://api.github.com/repos/shacharyekutiel/networkmonitor/releases/latest"
EXPECTED_HEADERS = {
    "host": "api.github.com",
    "accept": "application/json",
    "accept-encoding": "gzip, deflate",
    "connection": "keep-alive",
    "user-agent": "netmon-update-check",
}


def release(tag: str, **kw: Any) -> dict[str, Any]:
    return {
        "tag_name": tag,
        "name": kw.pop("name", f"NetworkMonitor {tag}"),
        "body": kw.pop("body", "## Changes\n- faster polling"),
        "html_url": kw.pop(
            "html_url", f"https://github.com/shacharyekutiel/networkmonitor/releases/tag/{tag}"
        ),
        "published_at": "2026-12-01T10:00:00Z",
        "draft": False,
        "prerelease": False,
        **kw,
    }


def bump(v: str, *, minor: int = 0, patch: int = 0) -> str:
    major, mi, pa = svc.parse_version(v, local=True) or (0, 0, 0)
    return f"{major}.{mi + minor}.{pa + patch}" if minor or patch else f"{major}.{mi}.{pa}"


NEWER = bump(__version__, minor=1)
NEWER2 = bump(__version__, minor=2)


class Mock:
    """A transport that answers like the release server and records every request."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answer: Callable[[httpx.Request], httpx.Response] = lambda r: httpx.Response(
            200, json=release(f"v{NEWER}")
        )

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.answer(request)


@pytest.fixture
def mock(monkeypatch: pytest.MonkeyPatch) -> Iterator[Mock]:
    m = Mock()
    monkeypatch.setattr(svc, "_transport_factory", lambda: httpx.MockTransport(m.handler))
    yield m


# ---------------------------------------------------------------- tripwire: no request at all
class Tripwire:
    def __init__(self) -> None:
        self.attempts: list[str] = []


def _db_hosts() -> set[str]:
    hosts = {"localhost", "127.0.0.1", "::1"}
    if TEST_DATABASE_URL:
        h = urlsplit(TEST_DATABASE_URL.replace("+asyncpg", "")).hostname
        if h:
            hosts.add(h)
    return hosts


@pytest.fixture
def tripwire(monkeypatch: pytest.MonkeyPatch) -> Iterator[Tripwire]:
    """Every outbound path fails the test: the update client, the egress guard, any real HTTP
    transport, and any name lookup / connection except the test database's own."""
    t = Tripwire()
    allowed = _db_hosts()

    def fail(what: str) -> None:
        t.attempts.append(what)
        raise AssertionError(f"outbound attempt while OFF: {what}")

    def no_client(*a: Any, **k: Any) -> Any:
        fail("update_check.make_client")

    def no_guard(*a: Any, **k: Any) -> Any:
        fail("egress.guard_client")

    async def no_http(self: Any, request: httpx.Request) -> Any:
        fail(f"HTTP {request.method} {request.url}")

    real_gai = socket.getaddrinfo

    def gai(host: Any, *a: Any, **k: Any) -> Any:
        if host not in allowed:
            fail(f"DNS {host}")
        return real_gai(host, *a, **k)

    loop_cls = asyncio.BaseEventLoop
    real_loop_gai = loop_cls.getaddrinfo
    real_conn = loop_cls.create_connection

    async def loop_gai(self: Any, host: Any, *a: Any, **k: Any) -> Any:
        if host not in allowed:
            fail(f"DNS {host}")
        return await real_loop_gai(self, host, *a, **k)

    async def loop_conn(self: Any, *a: Any, **k: Any) -> Any:
        host = k.get("host", a[1] if len(a) > 1 else None)
        if host is not None and host not in allowed:
            fail(f"connect {host}")
        return await real_conn(self, *a, **k)

    monkeypatch.setattr(svc, "make_client", no_client)
    monkeypatch.setattr(svc, "fetch_latest", lambda url: fail(f"fetch {url}"))
    monkeypatch.setattr(egress, "guard_client", no_guard)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", no_http)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_http)
    monkeypatch.setattr(socket, "getaddrinfo", gai)
    monkeypatch.setattr(loop_cls, "getaddrinfo", loop_gai)
    monkeypatch.setattr(loop_cls, "create_connection", loop_conn)
    yield t
    assert t.attempts == []


def _update_tasks() -> list[asyncio.Task[Any]]:
    return [t for t in asyncio.all_tasks() if t.get_name() == "netmon-update-check"]


# ---------------------------------------------------------------- pure
def test_defaults_and_ranges() -> None:
    assert svc.SETTINGS_DEFAULTS == {
        "update_check_enabled": False,
        "update_check_interval_h": 24,
        "update_check_url": DEFAULT_URL,
        "update_check_notes_max_chars": 4000,
        "update_check_timeout_s": 20,
        "update_check_connect_timeout_s": 10,
    }
    assert settings_svc.DEFAULTS["update_check_enabled"] is False
    assert set(svc.REASONS) == set(svc.SETTINGS_DEFAULTS)
    m = svc.UpdateCheckSettingsMixin
    with pytest.raises(ValueError):
        m(update_check_interval_h=23)
    with pytest.raises(ValueError):
        m(update_check_interval_h=721)
    assert m(update_check_interval_h=24).update_check_interval_h == 24


@pytest.mark.parametrize(
    "url",
    [
        "http://mirror.example.net/latest.json",  # https only
        "https://user:pw@mirror.example.net/latest.json",  # no credentials
        "https://token@mirror.example.net/latest.json",
        "https:///latest.json",  # a host
        "https://mirror.example.net/latest.json#x",
        "https://mirror.example.net/a b",
        "ftp://mirror.example.net/latest.json",
        "javascript:alert(1)",
        "",
    ],
)
def test_url_rejected(url: str) -> None:
    with pytest.raises(ValueError):
        svc.UpdateCheckSettingsMixin(update_check_url=url)


def test_url_accepted() -> None:
    url = "https://mirror.example.net:8443/netmon/releases/latest"
    assert svc.UpdateCheckSettingsMixin(update_check_url=url).update_check_url == url


def test_versions() -> None:
    assert svc.parse_version("v1.10.0") == (1, 10, 0)
    assert svc.parse_version("1.10") == (1, 10, 0)
    assert svc.parse_version("1.11.0-rc1") is None
    assert svc.parse_version("latest") is None
    assert svc.parse_version("1.9.0+local", local=True) == (1, 9, 0)
    assert svc.newer_than_installed({"version": "1.10.0"}, "1.9.0") is True
    assert svc.newer_than_installed({"version": "1.9.0"}, "1.9.0") is False
    assert svc.newer_than_installed({"version": "1.8.5"}, "1.9.0") is False
    assert svc.newer_than_installed({"version": "2.0.0", "prerelease": True}, "1.9.0") is False
    assert svc.newer_than_installed(None, "1.9.0") is False


def test_parse_release_and_security() -> None:
    r = svc.parse_release(release("v1.11.0"))
    assert r["version"] == "1.11.0" and r["security"] is False
    assert r["url"] == "https://github.com/shacharyekutiel/networkmonitor/releases/tag/v1.11.0"
    assert svc.parse_release(release("v1.11.1", name="1.11.1 (security)"))["security"] is True
    assert svc.parse_release(release("v1.11.1", body="## Security\n- fix"))["security"] is True
    assert svc.parse_release(release("v1.11.1", body="### אבטחה\n- תיקון"))["security"] is True
    assert svc.parse_release(release("v1.11.1", body="Fixes CVE-2026-12345."))["security"] is True
    # "security" in a plain sentence is not a heading
    assert (
        svc.parse_release(release("v1.11.1", body="- docs: security page typo"))["security"]
        is False
    )
    # a link that is not https is never offered
    assert svc.parse_release(release("v1.11.0", html_url="javascript:alert(1)"))["url"] is None
    long = svc.parse_release(release("v1.11.0", body="x" * 5000))
    assert len(long["notes"]) == 4000 and long["notes_truncated"] is True
    for bad in ([], {"name": "x"}, {"tag_name": "nightly"}):
        with pytest.raises(ValueError):
            svc.parse_release(bad)


async def test_request_is_exact(mock: Mock) -> None:
    """One GET of exactly the URL, exactly these headers: no version, id, host name, cookie or
    credential; no body."""
    latest = await svc.fetch_latest(DEFAULT_URL)
    assert latest["version"] == NEWER
    assert len(mock.requests) == 1
    req = mock.requests[0]
    assert req.method == "GET"
    assert str(req.url) == DEFAULT_URL
    assert req.url.query == b""
    assert dict(req.headers) == EXPECTED_HEADERS
    assert req.content == b""


async def test_client_uses_the_shared_outbound_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real client: egress guard on the direct transport (pinned) and on the environment's
    proxy (checked), the shared trust store, no redirects, a generic User-Agent."""
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.net:3128")
    monkeypatch.setattr(svc, "_transport_factory", None)
    client = svc.make_client()
    try:
        direct = client._transport  # noqa: SLF001
        assert isinstance(direct, egress.GuardedTransport) and direct.mode == egress.PIN
        assert direct.inner._pool._ssl_context is tlsutil.client_ssl_context()  # noqa: SLF001
        mounts = [t for t in client._mounts.values() if t is not None]  # noqa: SLF001
        assert mounts and all(
            isinstance(t, egress.GuardedTransport) and t.mode == egress.CHECK for t in mounts
        )
        assert client.follow_redirects is False
        assert client.headers["user-agent"] == "netmon-update-check"
        assert len(client.cookies) == 0
    finally:
        await client.aclose()


# ---------------------------------------------------------------- with the database
async def _put_values(rt: Any, **values: Any) -> None:
    async with rt.sessionmaker() as session:
        for k, v in values.items():
            await settings_svc.put(session, k, v)
        await session.commit()


async def _state(rt: Any) -> dict[str, Any]:
    async with rt.sessionmaker() as session:
        return await svc.load_state(session)


async def _set_last_check(rt: Any, when: dt.datetime) -> None:
    async with rt.sessionmaker() as session:
        state = await svc.load_state(session)
        state["last_check_at"] = when.isoformat()
        await svc.save_state(session, state)
        await session.commit()


async def _counts(rt: Any) -> dict[str, int]:
    from sqlalchemy import text

    async with rt.sessionmaker() as session:
        return {
            t: int((await session.execute(text(f"SELECT count(*) FROM {t}"))).scalar_one())
            for t in ("events", "alert_state", "notification_log", "audit_log")
        }


@requires_db
async def test_off_makes_no_request_and_schedules_nothing(
    rt: Any, admin: httpx.AsyncClient, tripwire: Tripwire
) -> None:
    """OFF (the default): no task, and nothing reaches out, whatever else happens."""
    assert rt.update_check is not None
    assert rt.update_check.task is None and not rt.update_check.scheduled
    assert _update_tasks() == []
    s = (await admin.get("/api/settings")).json()
    assert s["update_check_enabled"] is False
    assert s["update_check_interval_h"] == 24
    assert s["update_check_url"] == DEFAULT_URL
    # other settings saved; the URL and interval saved while OFF: still nothing scheduled
    r = await admin.put(
        "/api/settings",
        json={
            "retention_days": 91,
            "update_check_interval_h": 48,
            "update_check_url": "https://mirror.example.net/latest.json",
        },
    )
    assert r.status_code == 200, r.text
    assert rt.update_check.task is None and _update_tasks() == []
    r = await admin.get("/api/update-check")
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is False and body["status"] == "off"
    assert body["show_banner"] is False and body["latest"] is None
    assert body["next_check_at"] is None
    # the admin's own user object carries no hint while OFF (the shell asks nothing)
    assert "update_check" not in (await admin.get("/api/auth/me")).json()["user"]
    # an explicit run while OFF does nothing
    assert await rt.update_check.run_once() is None
    # a fresh checker started from the stored (OFF) settings schedules nothing
    checker = svc.UpdateChecker(rt)
    await checker.start()
    await asyncio.sleep(0.05)
    assert checker.task is None
    assert await _state(rt) == {}


@requires_db
async def test_on_newer_version_banner_admin_only(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, mock: Mock
) -> None:
    before = await _counts(rt)
    r = await admin.put("/api/settings", json={"update_check_enabled": True})
    assert r.status_code == 200, r.text
    assert rt.update_check.scheduled
    for _ in range(200):
        body = (await admin.get("/api/update-check")).json()
        if body["status"] in ("ok", "failed"):
            break
        await asyncio.sleep(0.02)
    assert body["status"] == "ok", body
    assert body["update_available"] is True and body["show_banner"] is True
    assert body["latest"]["version"] == NEWER
    assert body["latest"]["url"].startswith("https://github.com/")
    assert body["current_version"] == __version__
    assert len(mock.requests) == 1
    # viewers never see it (admin-only endpoint, no hint on their user object)
    assert (await viewer.get("/api/update-check")).status_code == 403
    assert "update_check" not in (await viewer.get("/api/auth/me")).json()["user"]
    assert (await admin.get("/api/auth/me")).json()["user"]["update_check"] is True
    # a settings save (wake) inside the interval does not check again
    r = await admin.put("/api/settings", json={"update_check_interval_h": 25})
    assert r.status_code == 200
    await asyncio.sleep(0.1)
    assert len(mock.requests) == 1
    # OFF: the task goes, the banner goes
    r = await admin.put("/api/settings", json={"update_check_enabled": False})
    assert r.status_code == 200
    assert rt.update_check.task is None
    await asyncio.sleep(0)
    assert _update_tasks() == []
    body = (await admin.get("/api/update-check")).json()
    assert body["show_banner"] is False and body["latest"] is None
    assert "update_check" not in (await admin.get("/api/auth/me")).json()["user"]
    after = await _counts(rt)
    assert {k: after[k] for k in ("events", "alert_state", "notification_log")} == {
        k: before[k] for k in ("events", "alert_state", "notification_log")
    }


@requires_db
@pytest.mark.parametrize("tag", [f"v{__version__}", "v0.1.0", f"v{NEWER}-rc1"])
async def test_same_or_older_version_shows_nothing(
    rt: Any, admin: httpx.AsyncClient, mock: Mock, tag: str
) -> None:
    mock.answer = lambda r: httpx.Response(200, json=release(tag, prerelease=tag.endswith("-rc1")))
    await _put_values(rt, update_check_enabled=True)
    state = await rt.update_check.run_once()
    assert state is not None and state["cause"] is None
    body = (await admin.get("/api/update-check")).json()
    assert body["status"] == "ok"
    assert body["update_available"] is False and body["show_banner"] is False


@requires_db
async def test_dismissal_persists_per_version(
    rt: Any, admin: httpx.AsyncClient, mock: Mock
) -> None:
    await _put_values(rt, update_check_enabled=True)
    await rt.update_check.run_once()
    assert (await admin.get("/api/update-check")).json()["show_banner"] is True
    r = await admin.patch(
        "/api/auth/me/preferences", json={"preferences": {"update.dismissed": NEWER}}
    )
    assert r.status_code == 200, r.text
    body = (await admin.get("/api/update-check")).json()
    assert body["show_banner"] is False and body["dismissed_version"] == NEWER
    me = (await admin.get("/api/auth/me")).json()
    assert me["user"]["preferences"]["update.dismissed"] == NEWER
    # a later release shows the banner again
    mock.answer = lambda r: httpx.Response(200, json=release(f"v{NEWER2}"))
    await _set_last_check(rt, rt.clock.now() - dt.timedelta(hours=25))
    await rt.update_check.run_once()
    body = (await admin.get("/api/update-check")).json()
    assert body["latest"]["version"] == NEWER2 and body["show_banner"] is True
    # only a release version can be stored
    r = await admin.patch(
        "/api/auth/me/preferences", json={"preferences": {"update.dismissed": "<b>"}}
    )
    assert r.status_code == 422


def _raise(exc: BaseException) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        raise exc

    return answer


@requires_db
@pytest.mark.parametrize(
    ("answer", "cause", "status"),
    [
        (_raise(httpx.ReadTimeout("timed out")), "timeout", None),
        (lambda r: httpx.Response(404, json={"message": "Not Found"}), "http", 404),
        (lambda r: httpx.Response(500, text="oops"), "http", 500),
        (lambda r: httpx.Response(200, text="<html>not json</html>"), "invalid_response", None),
        (lambda r: httpx.Response(200, json=["not", "an", "object"]), "invalid_response", None),
        (lambda r: httpx.Response(301, headers={"location": "https://x.example/"}), "http", 301),
        (_raise(httpx.ProxyError("proxy refused")), "proxy", None),
    ],
)
async def test_failures_are_quiet(
    rt: Any,
    admin: httpx.AsyncClient,
    mock: Mock,
    answer: Callable[[httpx.Request], httpx.Response],
    cause: str,
    status: int | None,
) -> None:
    mock.answer = answer
    await _put_values(rt, update_check_enabled=True)
    before = await _counts(rt)
    await rt.update_check.run_once()
    body = (await admin.get("/api/update-check")).json()
    assert body["status"] == "failed"
    assert body["cause"] == cause and body["http_status"] == status
    assert body["show_banner"] is False
    assert await _counts(rt) == before  # no event, alert, notification or audit row


@requires_db
async def test_dns_failure_through_the_real_guarded_path(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real transport (pinned by the egress guard): the name lookup fails."""
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(
        svc,
        "_transport_factory",
        lambda: httpx.AsyncHTTPTransport(verify=tlsutil.httpx_verify(True)),
    )
    seen: list[str] = []

    async def resolve(host: str, port: int) -> list[str]:
        seen.append(host)
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(egress, "_resolve", resolve)
    await _put_values(rt, update_check_enabled=True)
    before = await _counts(rt)
    await rt.update_check.run_once()
    body = (await admin.get("/api/update-check")).json()
    assert seen == ["api.github.com"]
    assert body["status"] == "failed" and body["cause"] == "dns", body
    assert await _counts(rt) == before


def _self_signed(tmp: Path) -> ssl.SSLContext:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    (tmp / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp / "k.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(tmp / "c.pem", tmp / "k.pem")
    return ctx


@pytest.fixture
async def untrusted_server(tmp_path: Path) -> AsyncIterator[str]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=_self_signed(tmp_path))
    port = server.sockets[0].getsockname()[1]
    try:
        yield f"https://127.0.0.1:{port}/releases/latest"
    finally:
        server.close()
        await server.wait_closed()


@requires_db
async def test_untrusted_certificate_through_the_real_client(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, untrusted_server: str
) -> None:
    """The real client and trust store against a server whose certificate nobody trusts (the
    suite allows loopback targets)."""
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(svc, "_transport_factory", None)
    await _put_values(rt, update_check_enabled=True, update_check_url=untrusted_server)
    before = await _counts(rt)
    await rt.update_check.run_once()
    body = (await admin.get("/api/update-check")).json()
    assert body["status"] == "failed" and body["cause"] == "tls_untrusted", body
    assert await _counts(rt) == before


@requires_db
async def test_at_most_once_per_interval_also_across_restart(
    rt: Any, admin: httpx.AsyncClient, mock: Mock
) -> None:
    await _put_values(rt, update_check_enabled=True)
    assert await rt.update_check.run_once() is not None
    assert await rt.update_check.run_once() is None  # inside the interval
    assert len(mock.requests) == 1
    stored = await _state(rt)
    assert dt.datetime.fromisoformat(stored["last_check_at"]) <= rt.clock.now()
    # "restart": a new checker reads the stored time and waits for the rest of the interval
    fresh = svc.UpdateChecker(rt)
    due = await fresh._due_in()  # noqa: SLF001
    assert due is not None and 23 * 3600 < due <= 24 * 3600
    assert await fresh.run_once() is None
    assert len(mock.requests) == 1
    # a failure counts as an attempt too
    mock.answer = lambda r: httpx.Response(500)
    await _set_last_check(rt, rt.clock.now() - dt.timedelta(hours=24, minutes=1))
    assert await fresh.run_once() is not None
    assert await fresh.run_once() is None
    assert len(mock.requests) == 2
    # a longer interval is honoured
    await _put_values(rt, update_check_interval_h=48)
    await _set_last_check(rt, rt.clock.now() - dt.timedelta(hours=30))
    assert await fresh.run_once() is None
    assert len(mock.requests) == 2
    body = (await admin.get("/api/update-check")).json()
    assert body["interval_h"] == 48
    nxt = dt.datetime.fromisoformat(body["next_check_at"])
    assert dt.timedelta(hours=17) < nxt - rt.clock.now() <= dt.timedelta(hours=18)


@requires_db
async def test_attempt_is_recorded_before_the_request(
    rt: Any, clean: None, mock: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash during the request (a restart) still counts the attempt."""
    seen: list[dict[str, Any]] = []
    real_fetch = svc.fetch_latest

    async def fetch(url: str) -> dict[str, Any]:
        seen.append(await _state(rt))
        return await real_fetch(url)

    monkeypatch.setattr(svc, "fetch_latest", fetch)
    await _put_values(rt, update_check_enabled=True)
    await rt.update_check.run_once()
    assert len(seen) == 1 and seen[0].get("last_check_at") and seen[0]["in_progress"] is True
    assert len(mock.requests) == 1
    assert (await _state(rt))["in_progress"] is False


@requires_db
async def test_interrupted_check_is_shown(rt: Any, admin: httpx.AsyncClient) -> None:
    """A check that never finished (the server stopped): `checking` for a moment, then the
    `interrupted` cause; still counted as the attempt."""
    await _put_values(rt, update_check_enabled=True)
    now = rt.clock.now()
    async with rt.sessionmaker() as session:
        await svc.save_state(session, {"last_check_at": now.isoformat(), "in_progress": True})
        await session.commit()
    body = (await admin.get("/api/update-check")).json()
    assert body["status"] == "checking" and body["cause"] is None
    await _set_last_check(rt, now - dt.timedelta(minutes=10))
    body = (await admin.get("/api/update-check")).json()
    assert body["status"] == "failed" and body["cause"] == "interrupted"
    assert await rt.update_check.run_once() is None  # inside the interval


@requires_db
async def test_put_validation(admin: httpx.AsyncClient) -> None:
    for body in (
        {"update_check_interval_h": 1},
        {"update_check_url": "http://mirror.example.net/x"},
        {"update_check_url": "https://u:p@mirror.example.net/x"},
    ):
        r = await admin.put("/api/settings", json=body)
        assert r.status_code == 422, (body, r.text)


def test_no_identifying_data_in_the_module() -> None:
    """The headers are a constant: nothing about the installation can be added at run time."""
    assert svc.REQUEST_HEADERS == {
        "Accept": "application/json",
        "Accept-Encoding": "gzip, deflate",
        "User-Agent": "netmon-update-check",
    }
    text = json.dumps(svc.REQUEST_HEADERS)
    assert __version__ not in text
    assert socket.gethostname() not in text
