"""[1.10.0] owner item 3: every connection failure shown to a user carries the plain cause and
the "What to check" hints (`util.netcause`), additively.

Real failures (a closed loopback port = refused, a `.invalid` name = DNS, a TLS server with a
self-signed certificate = not trusted, a silent listener = timeout) through:

- the connection-profile Test (`http_api`, `storage_api` (ONTAP), `winrm`, `ssh`, `snmp`):
  `error.cause` / `error.hints` and the failed step's `cause` / `hints`;
- vSphere and SQL Server (their collectors are optional installs): their own failure texts
  (`vsphere.session._failure`, `sql.connect._connect_error`) through the same annotation;
- the infra `CollectionState` (`cause` / `hints`);
- sensors: the check's status message (plain cause appended to a raw exception only),
  `POST /api/sensors/test` (`cause` / `hints`) and `Sensor.status_cause` / `status_hints`;
- the notification channel Tests (webhook, Teams, Telegram, email) and the SMTP test;
- the LDAP test (`servers[].cause` / `hints`, `cause` / `hints`).

No message, cause or hint carries a password, a token, a query string or a full URL."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import socket
import ssl
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.api import conn_profiles as cp_api
from netmon.api.errors import ApiError
from netmon.infra import texts
from netmon.poller.checks import dns as dns_check
from netmon.poller.checks import http as http_check
from netmon.poller.checks import snmp_system, tcp_port
from netmon.poller.sensor_types import validate_config
from netmon.poller.types import CheckContext
from netmon.runtime import Runtime
from netmon.services.serialize import status_cause_of
from netmon.util import netcause
from tests.conftest import free_port, make_device, requires_db

SECRET = "N0t-In-Any-Msg-7b1e"  # a password / token that must appear nowhere
BAD_HOST = "netmon-no-such-host.invalid"
INFRA = ("infra_applications", "infra_virtualization", "infra_storage", "infra_servers")


# ---------------------------------------------------------------- local targets
def _closed_port() -> int:
    return free_port(socket.SOCK_STREAM)


@pytest.fixture(scope="module")
def cert_files(tmp_path_factory: pytest.TempPathFactory) -> tuple[str, str]:
    """A self-signed certificate for 127.0.0.1 / localhost (trusted by nothing here)."""
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "netmon-test-untrusted")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    d: Path = tmp_path_factory.mktemp("netcause-tls")
    cf, kf = d / "c.pem", d / "k.pem"
    cf.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    kf.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(cf), str(kf)


async def _http_answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
    except Exception:  # noqa: BLE001 - the client aborts the handshake
        pass
    finally:
        writer.close()


@pytest.fixture
async def untrusted_tls(cert_files: tuple[str, str]) -> AsyncIterator[int]:
    """An HTTPS server whose certificate is self-signed (the TLS-untrusted case)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(*cert_files)
    srv = await asyncio.start_server(_http_answer, "127.0.0.1", 0, ssl=ctx)
    yield srv.sockets[0].getsockname()[1]
    srv.close()


@pytest.fixture
async def silent() -> AsyncIterator[int]:
    """Accepts TCP and never answers (the timeout case)."""
    conns: list[asyncio.StreamWriter] = []

    async def hold(_r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        conns.append(w)

    srv = await asyncio.start_server(hold, "127.0.0.1", 0)
    yield srv.sockets[0].getsockname()[1]
    for w in conns:
        w.close()
    srv.close()


def _clean(body: Any) -> None:
    raw = json.dumps(body)
    assert SECRET not in raw
    assert "?" not in "".join(
        str(h.get("values")) for h in _all_hints(body)
    )  # no query string in any value


def _all_hints(body: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(body, dict):
        for k, v in body.items():
            if k == "hints" and isinstance(v, list):
                out += v
            else:
                out += _all_hints(v)
    elif isinstance(body, list):
        for v in body:
            out += _all_hints(v)
    return out


def _check_error(body: dict[str, Any], cause: str, hint: str, host: str) -> dict[str, Any]:
    err = body["error"]
    assert err["cause"] == cause, err
    assert [h["code"] for h in err["hints"]] == [hint]
    assert err["hints"][0]["text"] == netcause.HINT_TEXTS[hint]
    assert err["hints"][0]["values"]["host"] == host
    steps = (err.get("details") or [{}])[0].get("steps") or []
    failed = [s for s in steps if not s["ok"]]
    if failed:  # the first failed step carries the same; the steps that did not run nothing
        assert failed[0]["cause"] == cause and failed[0]["hints"] == err["hints"]
        assert all("cause" not in s for s in failed[1:])
    _clean(body)
    return err


# ---------------------------------------------------------------- connection-profile Test
@pytest.fixture
async def infra_on(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    for f in INFRA:
        rt.features.values[f] = True
    try:
        yield admin
    finally:
        for f in INFRA:
            rt.features.values.pop(f, None)


async def _ptest(c: httpx.AsyncClient, kind: str, host: str, creds: dict[str, Any],
                 port: int | None = None) -> dict[str, Any]:  # fmt: skip
    body: dict[str, Any] = {"kind": kind, "host": host, "credentials": creds}
    if port is not None:
        body["port"] = port
    r = await c.post("/api/connection-profiles/test", json=body)
    assert r.status_code == 502, r.text
    out: dict[str, Any] = r.json()
    return out


HTTP_API = {"username": "monitor", "password": SECRET}
STORAGE = {"auth": "basic", "username": "monitor", "password": SECRET}
WINRM = {"auth": "basic", "username": "monitor", "password": SECRET, "verify_tls": True}


@requires_db
@pytest.mark.parametrize(
    ("kind", "creds"),
    [("http_api", HTTP_API), ("storage_api", STORAGE), ("winrm", WINRM)],
)
async def test_profile_test_refused_and_dns(
    infra_on: httpx.AsyncClient, kind: str, creds: dict[str, Any]
) -> None:
    body = await _ptest(infra_on, kind, "127.0.0.1", dict(creds), _closed_port())
    _check_error(body, "refused", "net_refused", "127.0.0.1")
    body = await _ptest(infra_on, kind, BAD_HOST, dict(creds), 443)
    _check_error(body, "dns", "net_dns", BAD_HOST)


@requires_db
@pytest.mark.parametrize(("kind", "creds"), [("http_api", HTTP_API), ("storage_api", STORAGE)])
async def test_profile_test_untrusted_certificate(
    infra_on: httpx.AsyncClient, untrusted_tls: int, kind: str, creds: dict[str, Any]
) -> None:
    body = await _ptest(infra_on, kind, "127.0.0.1", dict(creds), untrusted_tls)
    err = _check_error(body, "tls_untrusted", "net_tls_ca", "127.0.0.1")
    text = err["hints"][0]["text"]
    assert "deploy/certs" in text and "NETMON_EXTRA_CA_FILE" in text
    # the existing members are unchanged: the step, the fingerprint to pin
    d0 = err["details"][0]
    assert d0["step"] == "tls" and len(d0["certificate_sha256"]) == 64


@requires_db
async def test_profile_test_timeout(
    infra_on: httpx.AsyncClient, silent: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.infra import http_test

    monkeypatch.setattr(http_test, "STEP_TIMEOUT_S", 0.5)
    body = await _ptest(infra_on, "http_api", "127.0.0.1", dict(HTTP_API), silent)
    _check_error(body, "timeout", "net_timeout", "127.0.0.1")


@requires_db
async def test_profile_test_ssh_and_snmp(infra_on: httpx.AsyncClient) -> None:
    port = _closed_port()
    body = await _ptest(
        infra_on, "ssh", "127.0.0.1", {"username": "u", "password": SECRET, "port": port}
    )
    err = _check_error(body, "refused", "net_refused", "127.0.0.1")
    assert err["code"] == "ssh_error" and err["details"][0]["error"] == "connect_refused"
    body = await _ptest(infra_on, "snmp", BAD_HOST, {})
    err = _check_error(body, "dns", "net_dns", BAD_HOST)
    assert err["code"] == "snmp_error" and err["details"] is None  # unchanged: null


def _infra_error(step: str, message: str, reason: str | None) -> ApiError:
    """The 502 shape of the vsphere / db / winrm Tests (`details[0]` = step, steps, reason)."""
    steps = []
    if step != "resolve":
        steps.append({"step": "resolve", "ok": True, "detail": "10.0.0.5", "ms": 1})
    steps.append({"step": step, "ok": False, "detail": message, "ms": 0})
    steps.append({"step": "login", "ok": False, "detail": "not run", "ms": 0})
    return ApiError(502, "x_error", f"test failed at {step}: {message}",
                    [{"step": step, "steps": steps, "reason": reason}])  # fmt: skip


@pytest.mark.parametrize(
    ("exc", "cause"),
    [
        (ssl.SSLCertVerificationError(1, "x"), "tls_untrusted"),
        (ConnectionRefusedError(), "refused"),
        (TimeoutError(), "timeout"),
        (httpx.ConnectError("could not resolve vc.corp.example: [Errno -2] Name or service not "
                            "known"), "dns"),
        (OSError(113, "No route to host"), "connect"),
    ],
)  # fmt: skip
def test_vsphere_failures(exc: BaseException, cause: str) -> None:
    from netmon.infra.vsphere import session

    if isinstance(exc, ssl.SSLCertVerificationError):
        exc.verify_message = "unable to get local issuer certificate"
    f = session._failure(exc)
    err = _infra_error(f.step, str(f), f.error_class)
    cp_api.error_causes(err, "vc.corp.example", 443)
    assert err.extra["cause"] == cause, (str(f), f.step, f.error_class)
    assert err.extra["hints"][0]["code"] == netcause.CAUSE_HINTS[cause]
    assert err.details[0]["steps"][-1] == {"step": "login", "ok": False, "detail": "not run",
                                           "ms": 0}  # fmt: skip


@pytest.mark.parametrize(
    ("exc", "cause"),
    [(ConnectionRefusedError(), "refused"), (TimeoutError(), "timeout"),
     (OSError(113, "No route to host"), "connect")],
)  # fmt: skip
def test_sql_failures(exc: OSError, cause: str) -> None:
    from netmon.infra.sql import connect

    e = connect._connect_error(exc)
    err = _infra_error(e.step, e.message, e.reason)
    cp_api.error_causes(err, "sql01.corp.example", 1433)
    assert err.extra["cause"] == cause
    assert err.extra["hints"][0]["values"] == {"host": "sql01.corp.example", "port": "1433"}


def test_sql_dns_and_tls_texts() -> None:
    for step, reason, msg, cause in (
        ("resolve", "unreachable", "the server name does not resolve", "dns"),
        ("resolve", "timeout", "resolving the server name timed out", "timeout"),
        ("tls", "tls", "SSL Provider: The certificate chain was issued by an authority that is "
         "not trusted.", "tls_untrusted"),
        ("login", "login_failed", "Login failed for user 'monitor'.", None),
    ):  # fmt: skip
        err = _infra_error(step, msg, reason)
        cp_api.error_causes(err, "sql01", None)
        assert err.extra.get("cause") == cause, msg


def test_success_answer_is_unchanged() -> None:
    out = {"ok": True, "steps": [{"step": "connect", "ok": True, "detail": "x", "ms": 1}]}
    assert cp_api.with_causes(json.loads(json.dumps(out)), "h", None) == out


# ---------------------------------------------------------------- infra CollectionState
@pytest.mark.parametrize(
    ("cls", "step", "error", "cause"),
    [
        ("refused", "connect", "ConnectionRefusedError: [Errno 111] Connection refused", "refused"),
        ("refused", "resolve", "[Errno -2] Name or service not known", "dns"),
        ("timeout", "connect", "connect timed out", "timeout"),
        ("tls", "tls", "certificate verify failed: unable to get local issuer certificate",
         "tls_untrusted"),
        ("auth_failed", "auth", "vSphere authentication failed", None),
        ("refused", "connect", "Blocked target: 169.254.169.254 is not allowed (loopback / "
         "link-local / cloud metadata)", None),
    ],
)  # fmt: skip
def test_collection_state_cause(cls: str, step: str, error: str, cause: str | None) -> None:
    row = {
        "device_id": 1, "source": "vsphere", "state": "error", "last_success_at": None,
        "last_attempt_at": None, "error_step": step, "error_class": cls, "error": error,
        "backoff_until": None, "credential_ref": None,
    }  # fmt: skip
    st = texts.state_out(row, {}, now=dt.datetime.now(dt.UTC))
    assert st["cause"] == cause
    assert [h["code"] for h in st["hints"]] == ([netcause.CAUSE_HINTS[cause]] if cause else [])
    assert st["error"] == error and st["error_class"] == cls  # unchanged
    assert texts.state_out({**row, "state": "ok"}, {}, now=dt.datetime.now(dt.UTC))["cause"] is None


# ---------------------------------------------------------------- sensors
def _ctx(type_: str, config: dict[str, Any], host: str = "127.0.0.1") -> CheckContext:
    return CheckContext(1, type_, validate_config(type_, config), host, {}, {}, timeout_s=30)


# The stored status message is never changed by ש3 (it reaches alerts, notifications, webhook
# payloads, events, exports and reports): the raw-exception texts are exactly the 1.9 ones, with
# no " — <cause>" suffix; the cause is classified from that unchanged text at read time.
CAUSE_SUFFIXES = tuple(f" — {t}" for t in netcause.CAUSE_TEXTS.values())


def _unchanged_and_cause(message: str, cause: str) -> None:
    assert not any(sfx in message for sfx in CAUSE_SUFFIXES), message
    assert not any(t in message for t in netcause.CAUSE_TEXTS.values()), message
    out = status_cause_of(_S("down", message), "h.example")
    assert out["status_cause"] == cause, (message, out)
    assert out["status_hints"][0]["code"] == netcause.CAUSE_HINTS[cause]


async def test_http_check_messages_unchanged(untrusted_tls: int, silent: int) -> None:
    port = _closed_port()
    r = await http_check.run(_ctx("http", {"url": f"http://127.0.0.1:{port}/"}))  # refused
    assert r.message == "Connection failed: All connection attempts failed"
    _unchanged_and_cause(r.message, "connect")  # httpx names no reason in its text
    r = await http_check.run(
        _ctx("http", {"url": f"http://monitor:{SECRET}@{BAD_HOST}/x?token={SECRET}"})
    )
    assert r.message.startswith("Connection failed: ") and SECRET not in r.message
    _unchanged_and_cause(r.message, "dns")
    r = await http_check.run(_ctx("http", {"url": f"https://127.0.0.1:{untrusted_tls}/"}))
    assert r.message.startswith("Connection failed: ")
    _unchanged_and_cause(r.message, "tls_untrusted")
    r = await http_check.run(_ctx("http", {"url": f"http://127.0.0.1:{silent}/", "timeout_s": 1}))
    assert r.message == "Request timed out after 1 s"
    _unchanged_and_cause(r.message, "timeout")


async def test_tcp_check_messages_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    port = _closed_port()
    r = await tcp_port.run(_ctx("tcp_port", {"port": port}))
    assert r.message == f"Connection to port {port} refused"
    _unchanged_and_cause(r.message, "refused")
    r = await tcp_port.run(_ctx("tcp_port", {"port": 80, "timeout_s": 2}, host=BAD_HOST))
    assert r.message.startswith("Connection to port 80 failed: ")
    _unchanged_and_cause(r.message, "dns")

    async def never(*_a: Any, **_k: Any) -> Any:  # a target that does not answer the SYN
        await asyncio.sleep(30)

    monkeypatch.setattr(tcp_port.asyncio, "open_connection", never)
    r = await tcp_port.run(_ctx("tcp_port", {"port": 80, "timeout_s": 1}, host="192.0.2.1"))
    assert r.message == "Connection to port 80 timed out"
    _unchanged_and_cause(r.message, "timeout")


async def test_dns_check_messages_unchanged() -> None:
    r = await dns_check.run(_ctx("dns", {"query_name": "example.com", "server": BAD_HOST}))
    assert r.message.startswith(f"Cannot resolve DNS server {BAD_HOST}: ")
    _unchanged_and_cause(r.message, "dns")
    r = await dns_check.run(
        _ctx("dns", {"query_name": "example.com", "server": "127.0.0.1",
                     "port": _closed_port(), "timeout_s": 1})
    )  # fmt: skip
    # UDP to a closed port: the ICMP answer (refused) or nothing (timeout), per OS
    if r.message.startswith("DNS query failed: "):
        _unchanged_and_cause(r.message, "refused")
    else:
        assert r.message == "DNS query timed out after 1 s"
        _unchanged_and_cause(r.message, "timeout")


async def test_ping_and_snmp_check_messages_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    import icmplib

    from netmon.poller.checks import ping as ping_check

    # The ping mode depends on the host (icmplib unprivileged / privileged, or the system `ping`
    # binary, which reports a lookup failure as "Host unreachable" on some runners): the name
    # lookup failure is raised by icmplib itself so the message is the one the check builds.
    async def no_such_name(host: str, **_: object) -> None:
        raise icmplib.NameLookupError(host)

    monkeypatch.setattr(icmplib, "async_ping", no_such_name)
    monkeypatch.setattr(ping_check, "_mode", None)
    r = await ping_check.run(_ctx("ping", {"count": 1, "timeout_ms": 500}, host=BAD_HOST))
    assert r.message.startswith("Cannot resolve host: ")
    _unchanged_and_cause(r.message, "dns")
    creds = {"version": "v2c", "community": "public", "timeout_s": 1, "retries": 0}
    r = await snmp_system.run(CheckContext(1, "snmp_system", {}, BAD_HOST, creds, {},
                                           timeout_s=10))  # fmt: skip
    assert r.message.startswith("SNMP: Cannot resolve ")
    _unchanged_and_cause(r.message, "dns")
    r = await snmp_system.run(CheckContext(1, "snmp_system", {}, "127.0.0.1", creds, {},
                                           timeout_s=10))  # fmt: skip
    assert r.message == "SNMP: No SNMP response received before timeout"
    _unchanged_and_cause(r.message, "timeout")


def test_netcause_only_in_api_fields_and_ui() -> None:
    """No poller check, notification channel / template, event, export or report code uses the
    classifier: the cause lives only in API response fields (and the UI)."""
    root = Path(__file__).resolve().parents[1] / "netmon"
    allowed = {
        "util/netcause.py",  # the classifier
        "aws/errors.py",  # its AWS re-exports (Test hints)
        "api/errors.py", "api/conn_profiles.py", "api/alerting.py", "api/settings.py",
        "api/ldap.py", "api/sensors.py",  # API response fields
        "services/serialize.py",  # Sensor detail / CheckResult fields (read time)
        "infra/texts.py",  # CollectionState fields (REST / UI frame)
        "services/update_check.py",  # the update-check status line (settings card, API only)
    }  # fmt: skip
    users = {
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if "netcause" in p.read_text(encoding="utf-8") or "with_cause" in p.read_text("utf-8")
    }
    assert users <= allowed, users - allowed
    for d in ("poller", "alerts", "reports", "operations", "chatack", "ingest", "templates"):
        assert not any(u.startswith(f"{d}/") for u in users), d
    assert not hasattr(netcause, "with_cause")


@requires_db
async def test_sensor_test_endpoint_and_status_cause(admin: httpx.AsyncClient) -> None:
    port = _closed_port()
    r = await admin.post(
        "/api/sensors/test",
        json={"type": "tcp_port", "host": "127.0.0.1", "config": {"port": port}},
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["message"] == f"Connection to port {port} refused"  # unchanged
    assert res["cause"] == "refused"
    assert res["hints"][0]["code"] == "net_refused"
    assert res["hints"][0]["values"] == {"host": "127.0.0.1"}
    d = await make_device(admin, name="nc-ok", host="127.0.0.1")
    srv = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", 0)
    try:
        ok_port = srv.sockets[0].getsockname()[1]
        r = await admin.post(
            "/api/sensors/test",
            json={"type": "tcp_port", "device_id": d["id"], "config": {"port": ok_port}},
        )
    finally:
        srv.close()
    assert r.json()["status"] == "up" and (r.json()["cause"], r.json()["hints"]) == (None, [])


class _S:
    def __init__(self, status: str, message: str | None) -> None:
        self.status, self.status_message = status, message


def test_sensor_status_cause_keys() -> None:
    out = status_cause_of(_S("down", "Connection failed: [Errno -2] Name or service not known"))
    assert out["status_cause"] == "dns" and out["status_hints"][0]["code"] == "net_dns"
    # every other sensor's object is unchanged (no key)
    assert status_cause_of(_S("up", "")) == {}
    assert status_cause_of(_S("down", "Unexpected status code 503")) == {}
    assert status_cause_of(_S("down", "Keyword not found: x")) == {}
    assert status_cause_of(_S("unknown", "Check timed out after 10 s")) == {}


# ---------------------------------------------------------------- notification channel Tests
async def _channel(c: httpx.AsyncClient, name: str, typ: str, cfg: dict[str, Any]) -> int:
    r = await c.post("/api/notification-channels", json={"name": name, "type": typ, "config": cfg})
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


@requires_db
async def test_channel_tests(admin: httpx.AsyncClient, untrusted_tls: int) -> None:
    from netmon.alerts import telegram

    port = _closed_port()
    hook = await _channel(admin, "nc-hook", "webhook",
                          {"url": f"http://127.0.0.1:{port}/hook?token={SECRET}"})  # fmt: skip
    r = await admin.post(f"/api/notification-channels/{hook}/test")
    assert r.status_code == 502 and r.json()["error"]["code"] == "webhook_error"
    _check_error(r.json(), "refused", "net_refused", "127.0.0.1")
    hook2 = await _channel(admin, "nc-hook-tls", "webhook",
                           {"url": f"https://127.0.0.1:{untrusted_tls}/x"})  # fmt: skip
    r = await admin.post(f"/api/notification-channels/{hook2}/test")
    err = _check_error(r.json(), "tls_untrusted", "net_tls_ca", "127.0.0.1")
    assert "deploy/certs" in err["hints"][0]["text"]
    url = f"https://127.0.0.1:{untrusted_tls}/workflows/x?sig={SECRET}"
    teams = await _channel(admin, "nc-teams", "teams", {"url": url})
    r = await admin.post(f"/api/notification-channels/{teams}/test")
    assert r.json()["error"]["code"] == "teams_error"
    _check_error(r.json(), "tls_untrusted", "net_tls_ca", "127.0.0.1")
    saved = telegram.api_base()
    telegram.configure(f"http://127.0.0.1:{port}")
    try:
        tg = await _channel(admin, "nc-tg", "telegram",
                            {"bot_token": "123456:" + "A" * 35, "chat_id": "-1001"})  # fmt: skip
        r = await admin.post(f"/api/notification-channels/{tg}/test")
    finally:
        telegram.configure(saved)
    assert r.json()["error"]["code"] == "telegram_error"
    _check_error(r.json(), "refused", "net_refused", "127.0.0.1")


@requires_db
async def test_smtp_tests(admin: httpx.AsyncClient) -> None:
    port = _closed_port()
    r = await admin.put(
        "/api/settings",
        json={"smtp": {"host": "127.0.0.1", "port": port, "security": "none",
                       "from_address": "netmon@example.com", "username": "u",
                       "password": SECRET}},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    r = await admin.post("/api/settings/smtp/test", json={"to": "me@example.com"})
    assert r.status_code == 502
    err = _check_error(r.json(), "refused", "net_refused", "127.0.0.1")
    assert err["hints"][0]["values"]["port"] == str(port)
    mail = await _channel(admin, "nc-mail", "email", {"to": ["me@example.com"]})
    r = await admin.post(f"/api/notification-channels/{mail}/test")
    assert r.json()["error"]["code"] == "smtp_error"
    _check_error(r.json(), "refused", "net_refused", "127.0.0.1")
    r = await admin.put("/api/settings", json={"smtp": {"host": BAD_HOST, "port": 25}})
    r = await admin.post("/api/settings/smtp/test", json={"to": "me@example.com"})
    _check_error(r.json(), "dns", "net_dns", BAD_HOST)


# ---------------------------------------------------------------- LDAP test
@requires_db
async def test_ldap_test(admin: httpx.AsyncClient) -> None:
    port = _closed_port()
    ldap = {"servers": [f"127.0.0.1:{port}"], "security": "starttls", "domain": "example.net",
            "bind_dn": "svc@example.net", "bind_password": SECRET, "timeout_s": 2}  # fmt: skip
    r = await admin.post("/api/ldap/test", json={"ldap": ldap})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["ok"] is False and res["servers"][0]["ok"] is False
    row = res["servers"][0]
    assert row["cause"] == "refused" and row["hints"][0]["values"]["host"] == "127.0.0.1"
    assert res["cause"] == "refused" and res["hints"] == row["hints"]
    _clean(res)


@requires_db
async def test_sensor_detail_status_cause(admin: httpx.AsyncClient, rt: Runtime) -> None:
    """`GET /api/sensors/{id}` carries `status_cause` / `status_hints` while the message is a
    connection failure; the list keeps its objects unchanged (no key)."""
    from tests.conftest import make_sensor

    d = await make_device(admin, name="nc-detail", host="10.9.9.9")
    s = await make_sensor(admin, d["id"], "tcp_port", {"port": 22})
    msg = "Connection to port 22 failed: No route to host"  # the unchanged 1.9 text
    async with rt.engine.begin() as conn:
        from sqlalchemy import text

        await conn.execute(
            text("UPDATE sensors SET status = 'down', status_message = :m WHERE id = :i"),
            {"m": msg, "i": s["id"]},
        )
    one = (await admin.get(f"/api/sensors/{s['id']}")).json()
    assert one["status_message"] == msg and one["status_cause"] == "connect"
    assert one["status_hints"][0]["code"] == "net_connect"
    assert one["status_hints"][0]["values"] == {"host": "10.9.9.9"}
    items = (await admin.get(f"/api/sensors?device_id={d['id']}")).json()["items"]
    assert "status_cause" not in items[0] and "status_hints" not in items[0]
