"""[infra-S7] S7-01 `http_get.vhost`, `extract[].header`, `expect_status: {item}` (architecture
§ IT.12.2; data-model § [infra-S7] Schema-2 additions; the network lead's NL-V, one test per point):

1. vhost is a DNS host name only — anything else is refused at save (the loader's `422`, and
   the bind-time check of a value from a list item);
2. vhost is never resolved — the socket goes to the device's egress-checked address, and no
   lookup of the vhost is made (a resolver that fails on every other name);
3. TLS verification is unchanged and never relaxed — the certificate is checked against the
   vhost; a failure is reported in the row (`tls_ok: 0`, `tls_error`) and no GET is sent over
   an unverified connection; a pin keeps its meaning;
4. a redirect is the answer, never followed — also one to another host while the request
   carries `sni_hostname` (httpx would carry the extension into the next hop);
5. no credential with a vhost — the session's basic / bearer secret is never sent, and a
   device whose `http_api` credential would authenticate cannot be bound to a template with a
   vhost check (`422`, never silently dropped);
6. is the UI's (FE3, S7-F1).

Plus: the response-header allow-list (NL-3), `expect_status` from a `string_list` item."""

from __future__ import annotations

import asyncio
import hashlib
import json
import ssl
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.bindings import vhost_guard
from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import http_get
from netmon.infra.kinds.base import KindFieldError
from netmon.util import egress
from tests.conftest import requires_db
from tests.test_infra_http_sni import DEVICE_NAME, OTHER, VHOST, Pki, _server_ctx, make_pki

MARKER = "farm-page-ok"


# ---------------------------------------------------------------- a configurable TLS server
@dataclass
class Rec:
    port: int = 0
    sni: list[str | None] = field(default_factory=list)
    hosts: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)
    methods: list[str] = field(default_factory=list)
    authorization: list[str] = field(default_factory=list)
    status: int = 200
    headers: list[tuple[str, str]] = field(default_factory=list)


async def _serve(ctx: ssl.SSLContext | None, rec: Rec) -> asyncio.Server:
    if ctx is not None:
        ctx.sni_callback = lambda _o, name, _c: rec.sni.append(name)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            writer.close()
            return
        lines = head.split("\r\n")
        method, path = lines[0].split(" ")[:2]
        rec.methods.append(method)
        rec.paths.append(path)
        for line in lines[1:]:
            k, _, v = line.partition(":")
            if k.lower() == "host":
                rec.hosts.append(v.strip())
            if k.lower() == "authorization":
                rec.authorization.append(v.strip())
        body = f"<html>{MARKER}</html>".encode()
        extra = "".join(f"{k}: {v}\r\n" for k, v in rec.headers)
        writer.write(
            f"HTTP/1.1 {rec.status} X\r\nContent-Type: text/html\r\n{extra}Connection: close\r\n"
            f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        await writer.drain()
        writer.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
    rec.port = srv.sockets[0].getsockname()[1]
    return srv


@pytest.fixture
def lookups(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Every lookup recorded; only the device's own name resolves (NL-V 2)."""
    seen: list[str] = []

    async def resolve(host: str, port: int) -> list[str]:
        seen.append(host)
        if host == DEVICE_NAME:
            return ["127.0.0.1"]
        raise OSError(f"no such host {host}")

    loop_lookup = asyncio.BaseEventLoop.getaddrinfo

    async def getaddrinfo(self: Any, host: Any, *a: Any, **k: Any) -> Any:
        seen.append(str(host))
        if host not in ("127.0.0.1", DEVICE_NAME):
            raise OSError(f"no such host {host}")
        return await loop_lookup(self, "127.0.0.1" if host == DEVICE_NAME else host, *a, **k)

    monkeypatch.setattr(egress, "_resolve", resolve)
    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", getaddrinfo)
    egress.override_loopback(True)
    try:
        yield seen
    finally:
        egress.override_loopback(None)


@pytest.fixture
def pki() -> Pki:
    return make_pki(VHOST, OTHER, DEVICE_NAME)


@pytest.fixture
async def tls_server(pki: Pki, tmp_path: Path) -> AsyncIterator[Rec]:
    rec = Rec()
    srv = await _serve(_server_ctx(pki, VHOST, tmp_path), rec)
    try:
        yield rec
    finally:
        srv.close()
        await srv.wait_closed()


def _fields(**kw: Any) -> dict[str, Any]:
    raw = {
        "path": "/sites/home",
        "vhost": VHOST,
        "expect_status": [200, 302, 401],
        "extract": [
            {"field": "keyword", "contains": MARKER},
            {"field": "health_score", "header": "x-sharepointhealthscore"},
            {"field": "sp_version", "header": "MicrosoftSharePointTeamServices"},
        ],
    }
    raw.update(kw)
    return http_get.validate_fields(raw, "").fields


async def _run(
    secret: dict[str, Any], port: int, fields: dict[str, Any], host: str = "127.0.0.1"
) -> Any:
    s = http_get.HttpSession()
    await s.open(DeviceRef(1, "farm", host), secret)
    try:
        q = ResolvedQuery(1, "web_app__a", "http_get", {**fields, "port": port}, timeout_s=5.0)
        return await http_get.execute(s, q, ExecCtx())
    finally:
        await s.close()


# ---------------------------------------------------------------- NL-V 1
@pytest.mark.parametrize(
    "bad",
    [
        "10.0.0.1", "10.1", "::1", "[::1]", "https://portal.example.test",
        "portal.example.test:443",
        "portal.example.test/x", "user@portal.example.test", "portal example.test",
        "portal.example.test\r\nX: y", "-bad.example.test", "bad-.example.test", "a..b",
        "", "a" * 64 + ".test", ("a" * 60 + ".") * 5 + "test", 7, None,
    ],
)  # fmt: skip
def test_nlv1_vhost_is_a_host_name_only(bad: Any) -> None:
    with pytest.raises(KindFieldError) as exc:
        http_get.check_vhost(bad)
    assert exc.value.message == "vhost must be a host name"
    if bad is not None:  # in a query: refused at load (a template's 422)
        with pytest.raises(KindFieldError) as exc:
            http_get.validate_fields({"path": "/", "extract": [], "vhost": bad}, "q")
        assert (exc.value.path, exc.value.message) in (
            ("q.vhost", "vhost must be a host name"),
            ("q.extract", "invalid value: must be a list of 1-32 items"),
        )


def test_nlv1_good_names_lower_cased_and_auth_forced_off() -> None:
    for good, want in (("Portal.Example.TEST", "portal.example.test"), ("intranet", "intranet"),
                       ("a-1.b2.example", "a-1.b2.example")):  # fmt: skip
        assert http_get.check_vhost(good) == want
    f = _fields()
    assert f["vhost"] == VHOST and f["http_auth"] is False
    vf = http_get.validate_fields({"path": "/", "vhost": VHOST, "extract": [
        {"field": "k", "contains": "x"}]}, "")  # fmt: skip
    assert vf.row_fields == ("k", "alive", "status_code", "ms", "tls_ok", "tls_error")
    with pytest.raises(KindFieldError) as exc:
        http_get.validate_fields(
            {"path": "/", "vhost": VHOST, "http_auth": True, "extract": [
                {"field": "k", "contains": "x"}]}, "q")  # fmt: skip
    assert (exc.value.path, exc.value.message) == ("q.http_auth", http_get.VHOST_AUTH_MESSAGE)
    # without a vhost nothing changes: no new key, no new row field
    vf = http_get.validate_fields({"path": "/", "extract": [{"field": "k", "contains": "x"}]}, "")
    assert "vhost" not in vf.fields and "http_auth" not in vf.fields and vf.row_fields == ("k",)


def test_nlv1_vhost_from_an_item_checked_at_bind() -> None:
    """A vhost from a list item is checked when the binding is saved (ParamError → 422)."""
    from netmon.infra.bindings import resolve
    from tests.schema2_cases import load

    t = load(_template(), "shipped")
    params = resolve.validate_params(t, {"apps": [{"id": "a", "host": "portal.example.test"}]})
    snap = resolve.resolve(t, params)
    assert snap["queries"][0]["fields"]["vhost"] == "portal.example.test"
    for bad in ("10.0.0.5", "portal.example.test:8443", "https://x.example"):
        params = resolve.validate_params(t, {"apps": [{"id": "a", "host": bad}]})
        with pytest.raises(resolve.ParamError) as exc:
            resolve.resolve(t, params)
        assert exc.value.loc == ["body", "params", "apps", 0]
        assert exc.value.message == "web__a: vhost must be a host name"


def _template() -> dict[str, Any]:
    en_he = {"en": "x", "he": "x"}
    return {
        "schema": 2, "id": "t_vh", "version": 1, "name": en_he, "priority": 0, "match": [],
        "requires": {"source": "http", "feature": "infra_applications"},
        "applies_to": {"infra_kind": ["service"]},
        "params": [{
            "key": "apps", "type": "object_list", "item_key": "id", "label": en_he,
            "fields": [
                {"key": "id", "type": "string", "label": en_he},
                {"key": "host", "type": "string", "label": en_he, "max_len": 253},
                {"key": "codes", "type": "string_list", "label": en_he,
                 "default": ["200", "401"]},
                {"key": "port", "type": "integer", "label": en_he, "min": 1, "max": 65535},
            ],
        }],
        "queries": [{
            "id": "web", "interval_s": 60, "for_each": "apps", "kind": "http_get",
            "path": "/", "vhost": {"item": "host"}, "expect_status": {"item": "codes"},
            "port": {"item": "port"},
            "extract": [{"field": "score", "header": "X-SharePointHealthScore"}],
        }],
        "sensors": [{
            "id": "web", "name": {"en": "{item.host}", "he": "{item.host}"}, "query": "web",
            "for_each": "apps", "channels": [{"key": "alive", "from": "alive", "down_max": 0}],
        }],
    }  # fmt: skip


def test_expect_status_from_a_string_list_item() -> None:
    from netmon.infra.bindings import resolve
    from tests.schema2_cases import load

    t = load(_template(), "shipped")
    params = resolve.validate_params(
        t, {"apps": [{"id": "a", "host": "p.example", "codes": ["302"]}]}
    )
    assert resolve.resolve(t, params)["queries"][0]["fields"]["expect_status"] == ["302"]
    assert http_get._expect(["302", "401"], "x") == [302, 401]  # noqa: SLF001
    params = resolve.validate_params(t, {"apps": [{"id": "a", "host": "p.example",
                                                   "codes": ["200", "ok"]}]})  # fmt: skip
    with pytest.raises(resolve.ParamError) as exc:
        resolve.resolve(t, params)
    assert exc.value.message == (
        "web__a: expect_status item codes holds a value that is not a status code"
    )
    params = resolve.validate_params(t, {"apps": [{"id": "a", "host": "p.example",
                                                   "codes": ["99"]}]})  # fmt: skip
    with pytest.raises(resolve.ParamError):
        resolve.resolve(t, params)


def test_header_allow_list_refusals() -> None:
    for name in ("Set-Cookie", "WWW-Authenticate", "Location", "Authorization", "X-Other"):
        with pytest.raises(KindFieldError) as exc:
            http_get.validate_fields(
                {"path": "/", "extract": [{"field": "h", "header": name}]}, "q")  # fmt: skip
        assert (exc.value.path, exc.value.message) == (
            "q.extract[0].header",
            f"response header {name} is not readable",
        )
    with pytest.raises(KindFieldError) as exc:
        http_get.validate_fields(
            {"path": "/", "extract": [{"field": "h", "header": "Server", "contains": "x"}]}, "q"
        )
    assert exc.value.message == (
        "invalid value: exactly one of json_pointer, regex, contains and header"
    )
    vf = http_get.validate_fields({"path": "/", "extract": [{"field": "h", "header": "server"}]},
                                  "")  # fmt: skip
    assert vf.fields["extract"] == [{"field": "h", "header": "Server"}]


# ---------------------------------------------------------------- NL-V 2, 3 against a TLS server
async def test_nlv2_never_resolved_socket_to_device_address(
    pki: Pki, lookups: list[str], tls_server: Rec
) -> None:
    tls_server.headers = [("X-SharePointHealthScore", "3"), ("Set-Cookie", "s=SECRETCOOKIE"),
                          ("MicrosoftSharePointTeamServices", "16.0.0.20326")]  # fmt: skip
    r = await _run({"ca_pem": pki.ca_pem}, tls_server.port, _fields())
    assert r.status == "ok", r.message
    row = r.rows[0]
    assert row["alive"] == 1 and row["status_code"] == 200 and row["tls_ok"] == 1
    assert row["tls_error"] is None and row["keyword"] == 1 and isinstance(row["ms"], int)
    assert row["health_score"] == "3" and row["sp_version"] == "16.0.0.20326"
    assert "SECRETCOOKIE" not in repr(r)  # only allow-listed headers are read (NL-3)
    assert tls_server.sni == [VHOST] and tls_server.hosts == [f"{VHOST}:{tls_server.port}"]
    assert tls_server.methods == ["GET"]
    assert lookups == []  # an address: nothing resolved, the vhost above all
    # the device known by name: only the device's name is resolved, never the vhost
    r = await _run({"ca_pem": pki.ca_pem}, tls_server.port, _fields(), host=DEVICE_NAME)
    assert r.status == "ok" and r.rows[0]["tls_ok"] == 1
    assert lookups == [DEVICE_NAME] and tls_server.sni[-1] == VHOST


async def test_nlv2_vhost_naming_a_blocked_address_goes_to_the_device(
    pki: Pki, lookups: list[str], tls_server: Rec
) -> None:
    """A vhost that would resolve to the metadata address changes nothing: the connection
    goes to the device's checked address only (the vhost is a name, never a destination)."""
    r = await _run(
        {"ca_pem": pki.ca_pem}, tls_server.port, _fields(vhost="metadata.google.internal")
    )
    assert r.status == "ok"
    assert r.rows[0]["tls_ok"] == 0 and r.rows[0]["tls_error"] == "name"  # the cert is VHOST's
    assert tls_server.sni == ["metadata.google.internal"] and tls_server.hosts == []
    assert "metadata.google.internal" not in lookups


async def test_nlv2_blocked_device_address_is_refused(lookups: list[str]) -> None:
    r = await _run({}, 443, _fields(), host="169.254.169.254")
    assert r.status == "error" and "Blocked target" in (r.message or "")


async def test_nlv3_wrong_name_reported_not_relaxed(
    pki: Pki, lookups: list[str], tmp_path: Path
) -> None:
    rec = Rec()
    srv = await _serve(_server_ctx(pki, OTHER, tmp_path), rec)
    try:
        r = await _run({"ca_pem": pki.ca_pem}, rec.port, _fields())
        assert r.status == "ok"
        row = r.rows[0]
        assert (row["tls_ok"], row["tls_error"], row["alive"], row["status_code"]) == (
            0, "name", 0, None,
        )  # fmt: skip
        assert row["keyword"] is None and row["health_score"] is None
        assert rec.sni == [VHOST] and rec.hosts == []  # no HTTP byte: never sent unverified
        # an unknown chain (no CA): chain, still no GET
        r = await _run({}, rec.port, _fields(vhost=OTHER))
        assert r.rows[0]["tls_error"] == "chain" and rec.hosts == []
    finally:
        srv.close()
        await srv.wait_closed()


async def test_nlv3_pin_keeps_its_meaning(pki: Pki, lookups: list[str], tls_server: Rec) -> None:
    good = hashlib.sha256(pki.der(VHOST)).hexdigest()
    wrong = hashlib.sha256(pki.der(OTHER)).hexdigest()
    r = await _run({"verify_tls": False, "pinned_sha256": good}, tls_server.port,
                   _fields(vhost=OTHER))  # fmt: skip
    assert r.rows[0]["tls_ok"] == 1 and r.rows[0]["alive"] == 1  # pin: the name is not checked
    r = await _run({"verify_tls": False, "pinned_sha256": wrong}, tls_server.port, _fields())
    assert r.rows[0]["tls_ok"] == 0 and r.rows[0]["tls_error"] == "pin"
    assert len(tls_server.hosts) == 1  # the wrong pin sent no HTTP byte


def test_tls_failure_classification() -> None:
    def verr(code: int, msg: str) -> ssl.SSLCertVerificationError:
        e = ssl.SSLCertVerificationError(1, msg)
        e.verify_code = code
        e.verify_message = msg
        return e

    def wrapped(inner: BaseException) -> httpx.ConnectError:
        try:
            try:
                raise inner
            except BaseException as e:
                raise httpx.ConnectError("x") from e
        except httpx.ConnectError as out:
            return out

    assert http_get.tls_failure(wrapped(verr(62, "Hostname mismatch"))) == "name"
    assert http_get.tls_failure(wrapped(verr(10, "certificate has expired"))) == "expired"
    assert http_get.tls_failure(wrapped(verr(20, "unable to get local issuer"))) == "chain"
    assert http_get.tls_failure(httpx.ConnectError(http_get.tlspin.PIN_MISMATCH)) == "pin"
    assert http_get.tls_failure(wrapped(ConnectionRefusedError())) is None


# ---------------------------------------------------------------- NL-V 4
@pytest.mark.parametrize("location", ["https://evil.example.test/steal", "/elsewhere"])
async def test_nlv4_redirect_is_the_answer_never_followed(
    pki: Pki, lookups: list[str], tls_server: Rec, location: str
) -> None:
    """A 302 (to another host while the request carries `sni_hostname`, or a relative one) is
    the row; nothing follows it — even with a session client that would follow redirects."""
    tls_server.status = 302
    tls_server.headers = [("Location", location)]
    s = http_get.HttpSession()
    await s.open(DeviceRef(1, "farm", "127.0.0.1"), {"ca_pem": pki.ca_pem})
    assert s.client is not None
    s.client.follow_redirects = True  # the kind passes follow_redirects=False on its own send
    try:
        q = ResolvedQuery(1, "w", "http_get", {**_fields(), "port": tls_server.port}, timeout_s=5)
        r = await http_get.execute(s, q, ExecCtx())
    finally:
        await s.close()
    assert r.status == "ok" and r.rows[0]["status_code"] == 302 and r.rows[0]["alive"] == 1
    assert "redirect not followed" in (r.message or "")
    assert tls_server.paths == ["/sites/home"]  # one request, the redirect not taken
    assert "evil.example.test" not in lookups and location not in repr(r.rows)
    r = await _run({"ca_pem": pki.ca_pem}, tls_server.port, _fields(expect_status=[200]))
    assert r.rows[0]["alive"] == 0 and r.rows[0]["status_code"] == 302


# ---------------------------------------------------------------- NL-V 5
@pytest.mark.parametrize(
    "secret",
    [{"username": "mon", "password": "pw-MARKER"}, {"token": "tok-MARKER"}],
    ids=["basic", "bearer"],
)
async def test_nlv5_no_credential_ever_sent(
    pki: Pki, lookups: list[str], tls_server: Rec, secret: dict[str, Any]
) -> None:
    r = await _run({"ca_pem": pki.ca_pem, **secret}, tls_server.port, _fields())
    assert r.status == "ok" and r.rows[0]["alive"] == 1
    assert tls_server.authorization == []
    assert r.message == http_get.CREDENTIAL_NOT_SENT  # said, never the credential itself
    assert "MARKER" not in repr(r)
    tls_server.status = 401  # a 401 is an answer (alive by the list), not an auth failure
    r = await _run({"ca_pem": pki.ca_pem, **secret}, tls_server.port, _fields())
    assert r.status == "ok" and r.rows[0]["status_code"] == 401 and tls_server.authorization == []


async def test_nlv5_plain_http_vhost_sends_host_and_no_credential(lookups: list[str]) -> None:
    rec = Rec()
    srv = await _serve(None, rec)
    try:
        r = await _run({"username": "mon", "password": "pw"}, rec.port,
                       _fields(scheme="http"))  # fmt: skip
        assert r.status == "ok" and r.rows[0]["tls_ok"] is None
        assert rec.hosts == [f"{VHOST}:{rec.port}"] and rec.authorization == []
    finally:
        srv.close()
        await srv.wait_closed()


def test_nlv5_secret_conflict_rules() -> None:
    assert http_get.secret_conflicts_with_vhost({"username": "u", "password": "p"})
    assert http_get.secret_conflicts_with_vhost({"token": "t"})
    assert http_get.secret_conflicts_with_vhost({"auth": "basic"})
    assert not http_get.secret_conflicts_with_vhost({"verify_tls": True, "ca_pem": "x"})
    assert not http_get.secret_conflicts_with_vhost({"verify_tls": False, "pinned_sha256": "a"})
    assert not http_get.secret_conflicts_with_vhost(None)
    snap = {"queries": [{"kind": "http_get", "fields": {"vhost": "a.b"}}]}
    assert http_get.snapshot_has_vhost(snap)
    assert not http_get.snapshot_has_vhost({"queries": [{"kind": "http_get", "fields": {}}]})
    assert http_get.snapshot_has_vhost(
        {"queries": [{"variants": [{"kind": "http_get", "fields": {"vhost": "a.b"}}]}]}
    )


# ---------------------------------------------------------------- NL-V 5 at save (database)
@pytest.fixture
def vh_templates(tmp_path: Path) -> Iterator[None]:
    import json

    from netmon.templates import registry

    (tmp_path / "t_vh.json").write_text(json.dumps(_template()))
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert "t_vh" in registry.current().service_by_id, registry.current().errors
    try:
        yield
    finally:
        registry.install(before)


@requires_db
async def test_nlv5_credential_refused_at_save(
    rt: Any, admin: httpx.AsyncClient, vh_templates: None
) -> None:
    from tests.conftest import make_device

    rt.features.values["infra_applications"] = True
    try:
        body = {"template_id": "t_vh", "params": {"apps": [{"id": "a", "host": VHOST}]}}
        dev = await make_device(admin, name="farm-vh", host="127.0.0.1", infra_kind="service")
        r = await admin.put(
            f"/api/devices/{dev['id']}/node-credentials/http_api",
            json={"credentials": {"auth": "basic", "username": "mon", "password": "pw-MARKER"}},
        )
        assert r.status_code == 200, r.text
        for dry in (True, False):
            url = f"/api/devices/{dev['id']}/bindings"
            r = await admin.post(url, json={**body, "dry_run": dry})
            assert r.status_code == 422, r.text
            d = r.json()["error"]["details"][0]
            assert (
                d["loc"] == ["body", "template_id"]
                and d["msg"] == http_get.VHOST_CREDENTIAL_MESSAGE
            )
            assert "pw-MARKER" not in r.text
        # trust only (CA / pin, no user name, password or token): allowed
        r = await admin.put(
            f"/api/devices/{dev['id']}/node-credentials/http_api",
            json={"credentials": {"auth": "none", "password": "", "username": ""}},
        )
        assert r.status_code == 200, r.text
        r = await admin.post(f"/api/devices/{dev['id']}/bindings", json={**body, "dry_run": True})
        assert r.status_code == 200, r.text
    finally:
        rt.features.values.pop("infra_applications", None)


# ---------------------------------------------------------------- probe tls_cert.vhost
async def test_probe_tls_cert_vhost(pki: Pki, lookups: list[str], tls_server: Rec) -> None:
    """`probe` `tls_cert` with a vhost: the SNI and the name check are the vhost, the
    connection goes to the device's address, the vhost is never resolved, no HTTP is sent."""
    from netmon.infra.kinds import probe

    vf = probe.validate_fields(
        {"mode": "tls_cert", "port": 443, "vhost": "Portal.Example.Test"}, ""
    )
    assert vf.fields["vhost"] == "portal.example.test"
    plain = probe.validate_fields({"mode": "tls_cert", "port": 443}, "")
    assert "vhost" not in plain.fields
    with pytest.raises(KindFieldError) as exc:
        probe.validate_fields({"mode": "tls_cert", "port": 443, "vhost": "10.0.0.1"}, "q")
    assert (exc.value.path, exc.value.message) == ("q.vhost", "vhost must be a host name")
    with pytest.raises(KindFieldError):
        probe.validate_fields({"mode": "tls_cert", "port": 25, "starttls": "smtp", "vhost": VHOST},
                              "q")  # fmt: skip
    with pytest.raises(KindFieldError):
        probe.validate_fields({"mode": "tcp", "port": 443, "vhost": VHOST}, "q")
    s = http_get.HttpSession()
    await s.open(DeviceRef(1, "farm", "127.0.0.1"), None)
    try:
        for vhost, ok in ((VHOST, True), (OTHER, False)):
            q = ResolvedQuery(
                1,
                "c",
                "probe",
                {"mode": "tls_cert", "port": tls_server.port, "starttls": "none", "vhost": vhost},
                timeout_s=5,
            )
            r = await probe.execute(s, q, ExecCtx())
            assert r.status == "ok", r.message
            assert r.rows[0]["name_ok"] is ok and r.rows[0]["subject_cn"] == VHOST
    finally:
        await s.close()
    assert tls_server.sni == [VHOST, OTHER] and tls_server.hosts == []
    assert lookups == []


async def test_no_connection_reuse_across_vhosts(
    pki: Pki, lookups: list[str], tls_server: Rec
) -> None:
    """One session, two vhosts on the same device address in a row: the second request gets a
    handshake of its own (its SNI, its name check) — a pooled connection verified for the first
    vhost is never reused for another (found against QA7's mock: a wrong-name certificate read as
    accepted after a valid one)."""
    s = http_get.HttpSession()
    await s.open(DeviceRef(1, "farm", "127.0.0.1"), {"ca_pem": pki.ca_pem})
    try:
        out = []
        for vhost in (VHOST, OTHER, VHOST):
            q = ResolvedQuery(
                1, "w", "http_get", {**_fields(vhost=vhost), "port": tls_server.port}, timeout_s=5
            )
            out.append((await http_get.execute(s, q, ExecCtx())).rows[0])
    finally:
        await s.close()
    assert [(r["tls_ok"], r["tls_error"]) for r in out] == [(1, None), (0, "name"), (1, None)]
    assert tls_server.sni == [VHOST, OTHER, VHOST]


@requires_db
async def test_nlv5_credential_side_refused_at_save(
    rt: Any, admin: httpx.AsyncClient, vh_templates: None
) -> None:
    """NL-V 5, the other direction: once a device has a vhost binding, a save that would make an
    http_api credential that authenticates reach it — the device's own, its group's (inherited),
    a profile chosen for it, an edit of that profile — is a 422, and the request's transaction is
    rolled back (the stored credentials, profiles, assignments and the device / group rows are
    byte-for-byte as before). Moving the device into a group with one, or such a group above it,
    is never refused (network lead, option b): the move answers a `vhost_credential_not_sent`
    warning."""
    from tests.conftest import make_device

    async def stored() -> list[Any]:
        out = []
        async with rt.sessionmaker() as session:
            for sql in (
                "SELECT id, kind, device_id, group_id, data FROM node_credentials ORDER BY id",
                "SELECT id, kind, name, data FROM connection_profiles ORDER BY id",
                "SELECT kind, profile_id, device_id, group_id FROM connection_profile_assignments "
                "ORDER BY kind, profile_id, device_id, group_id",
                "SELECT id, group_id FROM devices ORDER BY id",
                "SELECT id, parent_id FROM groups ORDER BY id",
            ):
                out.append([tuple(r) for r in (await session.execute(text(sql))).all()])
        return out

    rt.features.values["infra_applications"] = True
    try:
        r = await admin.post("/api/groups", json={"name": "Farm group"})
        assert r.status_code == 201, r.text
        gid = int(r.json()["id"])
        dev = await make_device(admin, name="farm-vh2", host="127.0.0.1", infra_kind="service",
                                group_id=gid)  # fmt: skip
        body = {"template_id": "t_vh", "params": {"apps": [{"id": "a", "host": VHOST}]}}
        r = await admin.post(f"/api/devices/{dev['id']}/bindings", json=body)
        assert r.status_code == 201, r.text

        async def refused(call: Any, loc: str = "credentials") -> None:
            before = await stored()
            r = await call
            assert r.status_code == 422, r.text
            d = r.json()["error"]["details"][0]
            assert d["loc"] == ["body", loc] and "farm-vh2" in d["msg"]
            assert "pw-MARKER" not in r.text and "tok-MARKER" not in r.text
            assert await stored() == before  # rolled back after the flush

        basic = {"credentials": {"auth": "basic", "username": "mon", "password": "pw-MARKER"}}
        bearer = {"credentials": {"auth": "bearer", "token": "tok-MARKER"}}
        dev_url = f"/api/devices/{dev['id']}/node-credentials/http_api"
        await refused(admin.put(dev_url, json=basic))
        await refused(admin.put(f"/api/groups/{gid}/node-credentials/http_api", json=bearer))
        # trust only on the group is fine
        trust = {"credentials": {"auth": "none"}}
        r = await admin.put(f"/api/groups/{gid}/node-credentials/http_api", json=trust)
        assert r.status_code == 200, r.text
        # a profile that authenticates, chosen for the device: refused
        r = await admin.post("/api/connection-profiles", json={"kind": "http_api", "name": "API",
                             "credentials": {"auth": "basic", "username": "u",
                                             "password": "pw-MARKER"}})  # fmt: skip
        assert r.status_code == 201, r.text
        auth_profile = int(r.json()["id"])
        await refused(admin.put(dev_url, json={"profile_id": auth_profile}))
        # a trust-only profile chosen, then edited to authenticate: the edit is refused
        r = await admin.post("/api/connection-profiles", json={"kind": "http_api", "name": "Trust",
                             "credentials": {"auth": "none"}})  # fmt: skip
        assert r.status_code == 201, r.text
        trust_profile = int(r.json()["id"])
        r = await admin.put(dev_url, json={"profile_id": trust_profile})
        assert r.status_code == 200, r.text
        await refused(
            admin.patch(
                f"/api/connection-profiles/{trust_profile}",
                json={"credentials": {"auth": "bearer", "token": "tok-MARKER"}},
            )
        )
        # back to inheriting from the group; another group with the authenticating profile
        r = await admin.put(dev_url, json={"credentials": None})  # inherit
        assert r.status_code == 200, r.text
        r = await admin.post("/api/groups", json={"name": "Auth group"})
        assert r.status_code == 201, r.text
        auth_gid = int(r.json()["id"])
        r = await admin.put(f"/api/groups/{auth_gid}/node-credentials/http_api",
                            json={"profile_id": auth_profile})  # fmt: skip
        assert r.status_code == 200, r.text  # no vhost device below it yet
        warn = [{"code": "vhost_credential_not_sent", "device_id": dev["id"], "device": "farm-vh2"}]
        # moving the device below that group: done, with the warning
        r = await admin.patch(f"/api/devices/{dev['id']}", json={"group_id": auth_gid})
        assert r.status_code == 200 and r.json()["warnings"] == warn, r.text
        r = await admin.patch(f"/api/devices/{dev['id']}", json={"group_id": gid})
        assert r.status_code == 200 and r.json()["warnings"] == [], r.text  # back: trust only
        # moving the farm's group below that group: the warning only when the farm inherits
        # (the farm group's own trust-only credential wins: no warning; cleared: the warning)
        r = await admin.patch(f"/api/groups/{gid}", json={"parent_id": auth_gid})
        assert r.status_code == 200 and r.json()["warnings"] == [], r.text
        r = await admin.patch(f"/api/groups/{gid}", json={"parent_id": None})
        assert r.status_code == 200, r.text
        r = await admin.put(f"/api/groups/{gid}/node-credentials/http_api",
                            json={"credentials": None})  # fmt: skip
        assert r.status_code == 200, r.text
        r = await admin.patch(f"/api/groups/{gid}", json={"parent_id": auth_gid})
        assert r.status_code == 200 and r.json()["warnings"] == warn, r.text
        # a device without a vhost binding keeps its credential as before
        other = await make_device(admin, name="plain-api", host="127.0.0.2")
        r = await admin.put(f"/api/devices/{other['id']}/node-credentials/http_api", json=basic)
        assert r.status_code == 200, r.text
    finally:
        rt.features.values.pop("infra_applications", None)


@requires_db
async def test_nlv5_save_check_scoped_to_the_affected_devices(
    rt: Any, admin: httpx.AsyncClient, vh_templates: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The save-time check looks only at the devices the change affects: an existing conflict
    on device A (set up past the checks, as an older state could be) does not block a save that
    affects only device B — B's own credential, B's group's credential, a profile A does not
    use, moving B / B's group, a vhost binding on B; a save that reaches A still 422s."""
    from tests.conftest import make_device

    basic = {"credentials": {"auth": "basic", "username": "mon", "password": "pw-MARKER"}}
    bearer = {"credentials": {"auth": "bearer", "token": "tok-MARKER"}}
    vh_body = {"template_id": "t_vh", "params": {"apps": [{"id": "a", "host": VHOST}]}}
    rt.features.values["infra_applications"] = True
    try:
        r = await admin.post("/api/groups", json={"name": "Group A"})
        assert r.status_code == 201, r.text
        ga = int(r.json()["id"])
        r = await admin.post("/api/groups", json={"name": "Group B"})
        assert r.status_code == 201, r.text
        gb = int(r.json()["id"])
        r = await admin.post("/api/groups", json={"name": "Group C"})
        assert r.status_code == 201, r.text
        gc = int(r.json()["id"])
        a = await make_device(admin, name="farm-a", host="127.0.0.1", infra_kind="service",
                              group_id=ga)  # fmt: skip
        b = await make_device(admin, name="farm-b", host="127.0.0.2", infra_kind="service",
                              group_id=gb)  # fmt: skip
        r = await admin.post(f"/api/devices/{a['id']}/bindings", json=vh_body)
        assert r.status_code == 201, r.text
        r = await admin.post("/api/connection-profiles", json={"kind": "http_api", "name": "PA",
                             "credentials": {"auth": "none"}})  # fmt: skip
        assert r.status_code == 201, r.text
        pa = int(r.json()["id"])
        r = await admin.post("/api/connection-profiles", json={"kind": "http_api", "name": "PB",
                             "credentials": {"auth": "none"}})  # fmt: skip
        assert r.status_code == 201, r.text
        pb = int(r.json()["id"])
        # the existing conflict on A: its group's profile PA authenticates (past the checks)
        with monkeypatch.context() as m:
            m.setattr(vhost_guard, "vhost_credential_conflict", _none)
            r = await admin.put(f"/api/groups/{ga}/node-credentials/http_api",
                                json={"profile_id": pa})  # fmt: skip
            assert r.status_code == 200, r.text
            r = await admin.patch(f"/api/connection-profiles/{pa}", json=basic)
            assert r.status_code == 200, r.text
        assert await vhost_guard_conflict(rt) == "farm-a"

        # saves that affect only B (or nothing with a vhost binding): allowed
        r = await admin.post(f"/api/devices/{b['id']}/bindings", json=vh_body)
        assert r.status_code == 201, r.text  # binding create on B
        r = await admin.put(f"/api/devices/{b['id']}/node-credentials/http_api",
                            json={"credentials": {"auth": "none"}})  # fmt: skip
        assert r.status_code == 200, r.text  # B's own credential
        r = await admin.put(f"/api/groups/{gb}/node-credentials/http_api",
                            json={"profile_id": pb})  # fmt: skip
        assert r.status_code == 200, r.text  # B's group credential (B's own one wins)
        r = await admin.patch(f"/api/connection-profiles/{pb}", json=bearer)
        assert r.status_code == 200, r.text  # a profile A does not use (B's own wins)
        r = await admin.patch(f"/api/devices/{b['id']}", json={"group_id": gc})
        assert r.status_code == 200, r.text  # moving B
        r = await admin.patch(f"/api/groups/{gc}", json={"parent_id": gb})
        assert r.status_code == 200, r.text  # moving B's group
        r = await admin.put(f"/api/groups/{gc}/node-credentials/http_api",
                            json={"credentials": {"auth": "none"}})  # fmt: skip
        assert r.status_code == 200, r.text  # B's (new) group

        # a save that reaches B's vhost binding: still refused, naming B
        r = await admin.put(f"/api/devices/{b['id']}/node-credentials/http_api", json=basic)
        assert r.status_code == 422, r.text
        assert "farm-b" in r.json()["error"]["details"][0]["msg"]
        # saves that reach A: still refused, naming A
        for call, loc in (
            (admin.patch(f"/api/connection-profiles/{pa}", json=bearer), "credentials"),
            (admin.put(f"/api/groups/{ga}/node-credentials/http_api", json=basic), "credentials"),
            (admin.put(f"/api/devices/{a['id']}/node-credentials/http_api", json=basic),
             "credentials"),
        ):  # fmt: skip
            r = await call
            assert r.status_code == 422, r.text
            d = r.json()["error"]["details"][0]
            assert d["loc"] == ["body", loc] and "farm-a" in d["msg"], d
        # a move that reaches A: never refused, warns about A only (B's own credential wins)
        r = await admin.patch(f"/api/groups/{ga}", json={"parent_id": gb})
        assert r.status_code == 200, r.text
        assert [w["device"] for w in r.json()["warnings"]] == ["farm-a"]
    finally:
        rt.features.values.pop("infra_applications", None)


@requires_db
async def test_nlv5_moves_warn_never_refuse(
    rt: Any, admin: httpx.AsyncClient, vh_templates: None
) -> None:
    """Network lead, option b: every move path is done and answers `warnings` — one
    `vhost_credential_not_sent` per moved device (or device below a moved group) with a vhost
    check whose effective http_api credential would now authenticate (the send-time rule
    already keeps the credential off the request): PATCH device group_id, PATCH group
    parent_id, POST /api/tree/move (one device, a group, several devices at once), and the
    discovery import into a group (new devices have no binding yet: always `[]`)."""
    from tests.conftest import make_device

    rt.features.values["infra_applications"] = True
    try:
        r = await admin.post("/api/groups", json={"name": "Plain farm group"})
        assert r.status_code == 201, r.text
        fg = int(r.json()["id"])
        r = await admin.post("/api/groups", json={"name": "Authenticating group"})
        assert r.status_code == 201, r.text
        ag = int(r.json()["id"])
        r = await admin.put(
            f"/api/groups/{ag}/node-credentials/http_api",
            json={"credentials": {"auth": "basic", "username": "u", "password": "pw-MARKER"}},
        )
        assert r.status_code == 200, r.text  # no vhost device below it
        farm = await make_device(admin, name="farm-mv", host="127.0.0.1", infra_kind="service",
                                 group_id=fg)  # fmt: skip
        plain = await make_device(admin, name="plain-mv", host="127.0.0.2", group_id=fg)
        body = {"template_id": "t_vh", "params": {"apps": [{"id": "a", "host": VHOST}]}}
        r = await admin.post(f"/api/devices/{farm['id']}/bindings", json=body)
        assert r.status_code == 201, r.text
        warn = [{"code": "vhost_credential_not_sent", "device_id": farm["id"], "device": "farm-mv"}]

        async def place(device_group: int, group_parent: int | None = None) -> None:
            r = await admin.post("/api/tree/move", json={"device_ids": [farm["id"], plain["id"]],
                                 "target_group_id": device_group})  # fmt: skip
            assert r.status_code == 200, r.text
            r = await admin.patch(f"/api/groups/{fg}", json={"parent_id": group_parent})
            assert r.status_code == 200, r.text

        # PATCH /api/devices/{id}
        r = await admin.patch(f"/api/devices/{farm['id']}", json={"group_id": ag})
        assert r.status_code == 200 and r.json()["warnings"] == warn, r.text
        assert r.json()["group_id"] == ag and "pw-MARKER" not in r.text
        r = await admin.patch(f"/api/devices/{farm['id']}", json={"name": "farm-mv"})
        assert r.status_code == 200 and r.json()["warnings"] == [], r.text  # not a move
        await place(fg)
        # PATCH /api/groups/{id}
        r = await admin.patch(f"/api/groups/{fg}", json={"parent_id": ag})
        assert r.status_code == 200 and r.json()["warnings"] == warn, r.text
        assert r.json()["parent_id"] == ag
        await place(fg)
        # POST /api/tree/move: one device (drag and drop)
        r = await admin.post("/api/tree/move", json={"device_ids": [farm["id"]],
                             "target_group_id": ag})  # fmt: skip
        assert r.status_code == 200 and r.json()["warnings"] == warn, r.text
        await place(fg)
        # POST /api/tree/move: a group
        r = await admin.post("/api/tree/move", json={"group_ids": [fg], "target_group_id": ag})
        assert r.status_code == 200 and r.json()["warnings"] == warn, r.text
        await place(fg)
        # POST /api/tree/move: several devices at once (bulk "Move to…"): only the vhost device
        r = await admin.post("/api/tree/move", json={"device_ids": [plain["id"], farm["id"]],
                             "target_group_id": ag})  # fmt: skip
        assert r.status_code == 200 and r.json()["warnings"] == warn, r.text
        assert sorted(r.json()["moved"]["device_ids"]) == sorted([plain["id"], farm["id"]])
        # a move that reaches no vhost device: []
        r = await admin.post("/api/tree/move", json={"device_ids": [plain["id"]],
                             "target_group_id": fg})  # fmt: skip
        assert r.status_code == 200 and r.json()["warnings"] == [], r.text
        # discovery import into the authenticating group: the field is there, always []
        async with rt.sessionmaker() as session:
            sid = (await session.execute(text(
                "INSERT INTO discovery_scans (trigger, status, targets, total_hosts, started_at, "
                "finished_at) VALUES ('manual', 'completed', '{127.0.0.9}', 1, now(), now()) "
                "RETURNING id"))).scalar_one()  # fmt: skip
            rid = (await session.execute(text(
                "INSERT INTO discovery_results (scan_id, ip, ping_ok, snmp_ok, device_class, "
                "suggested_template, is_new) VALUES (:s, '127.0.0.9', true, false, 'unknown', "
                "'generic_ping', true) RETURNING id"), {"s": sid})).scalar_one()  # fmt: skip
            await session.commit()
        item = {"result_id": rid, "template_id": "generic_ping"}
        r = await admin.post(f"/api/discovery/scans/{sid}/import",
                             json={"group_id": ag, "items": [item]})  # fmt: skip
        assert r.status_code == 200, r.text
        assert len(r.json()["created"]) == 1 and r.json()["warnings"] == [], r.text
    finally:
        rt.features.values.pop("infra_applications", None)


async def vhost_guard_conflict(rt: Any, **scope: Any) -> str | None:
    async with rt.sessionmaker() as session:
        return await vhost_guard.vhost_credential_conflict(session, **scope)


@requires_db
async def test_nlv5_send_time_no_credential_from_an_inherited_profile(
    rt: Any,
    admin: httpx.AsyncClient,
    vh_templates: None,
    pki: Pki,
    tls_server: Rec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The send-time guarantee (the save checks are the UX layer): a device with a vhost binding
    whose GROUP has an http_api profile that would authenticate (set up past the save checks, as
    an older state could be). A real collection cycle (the InfraCollector runtime resolves and
    opens the group's credential for the device's http job) sends the GET with no Authorization
    header, and the query says "credential not sent: vhost set" — never the credential."""
    from netmon.infra.collector.runtime import InfraCollector
    from tests.conftest import make_device

    egress.override_loopback(True)
    rt.features.values["infra_applications"] = True
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = True
    old = rt.infra_collector
    try:
        r = await admin.post("/api/groups", json={"name": "Inheriting farm group"})
        gid = int(r.json()["id"])
        dev = await make_device(admin, name="farm-vh3", host="127.0.0.1", infra_kind="service",
                                group_id=gid)  # fmt: skip
        body = {
            "template_id": "t_vh",
            "params": {"apps": [{"id": "a", "host": VHOST, "port": tls_server.port}]},
        }
        r = await admin.post(f"/api/devices/{dev['id']}/bindings", json=body)
        assert r.status_code == 201, r.text
        bid = int(r.json()["id"])
        # past the save checks: the group's profile authenticates (and trusts the test CA)
        monkeypatch.setattr(vhost_guard, "vhost_credential_conflict", _none)
        r = await admin.post("/api/connection-profiles", json={
            "kind": "http_api", "name": "Inherited API",
            "credentials": {"auth": "basic", "username": "mon", "password": "pw-MARKER",
                            "ca_pem": pki.ca_pem}})  # fmt: skip
        assert r.status_code == 201, r.text
        r = await admin.put(f"/api/groups/{gid}/node-credentials/http_api",
                            json={"profile_id": int(r.json()["id"])})  # fmt: skip
        assert r.status_code == 200, r.text
        await c.load_settings()
        c.writer.start()
        rt.infra_collector = c
        await c.reload()  # the unit's first time is spread over its interval (IT-X27)
        now[0] += 4000
        await c.reload()
        assert await c.run_due() == 1
        await c.writer.flush()
        await rt.drain()
        assert tls_server.hosts == [f"{VHOST}:{tls_server.port}"]  # the GET was sent
        assert tls_server.authorization == []  # without the inherited credential
        st = c.query_status(bid)
        entry = st.get("web__a") or {}
        text_ = json.dumps(st, default=str)
        assert http_get.CREDENTIAL_NOT_SENT in text_, st
        assert "pw-MARKER" not in text_ and entry
    finally:
        rt.infra_collector = old
        await c.end()
        rt.features.values.pop("infra_applications", None)
        egress.override_loopback(None)


async def _none(_session: Any, **_scope: Any) -> None:
    return None
