"""[infra-S2] S2-01 kind `rest_get` core (architecture § IT.7.2): the field schema (every error
message once, table-driven), the REST deny-lists (at load and stripped at run time), describe /
grant text / registry entry, and the single-page executor with the F0 status mapping (httpx
`MockTransport`). TLS against the F0 appliance simulator: verify + test CA, the pin, and a wrong
pin refused before any HTTP byte (the server's request log stays empty). Basic credentials are
never sent in clear text and the password never appears in a log record.

No database: the kind and the collector code are pure (import rules)."""

# ruff: noqa: E501  (the error table reads best one case per line)
from __future__ import annotations

import datetime as dt
import ipaddress
import json
import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.infra import denylist, kinds
from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import rest_get, rest_login, tlspin
from netmon.infra.kinds.base import KindFieldError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))
from harness import Appliance, start_appliance  # noqa: E402

PW = "R3st-pw-for-tests-only"  # test credential, never a real one

BASE: dict[str, Any] = {
    "path": "/api/storage/volumes",
    "select": ["name", "space.size"],
    "rows": "/records",
    "extract": [
        {"field": "name", "json_pointer": "/name"},
        {"field": "size", "json_pointer": "/space/size"},
    ],
    "login": "basic",
}


def _v(**over: Any) -> dict[str, Any]:
    d = {**BASE, **over}
    return {k: v for k, v in d.items() if v is not ...}


def _err(fields: dict[str, Any]) -> tuple[str, str]:
    with pytest.raises(KindFieldError) as e:
        rest_get.validate_fields(fields, "q")
    return e.value.path, e.value.message


# ------------------------------------------------------------------ field schema
def test_valid_fields_normalised() -> None:
    v = rest_get.validate_fields(
        _v(
            query={"state": "online", "is_svm_root": False, "type": ["rw", "dp"], "svm.name": {"param": "svm"}},
            paging={"style": "next_link", "link": "/_links/next/href", "page_size_param": "max_records"},
            server_timeout_param="return_timeout",
            extract=[
                {"field": "name", "json_pointer": "/name"},
                {"field": "lag_s", "json_pointer": "/lag_time", "convert": "duration_s"},
                {"field": "used_pct", "json_pointer": "/space/used", "convert": {"pct_of": {"whole": "/space/size"}}},
                {"field": "lat_ms", "json_pointer": "/latency", "convert": {"scale": 0.001}},
                {"field": "time", "json_pointer": "/time"},
            ],
            cursor={"param": "time", "field": "time", "op": ">", "format": "iso8601"},
        ),
        "q",
    )  # fmt: skip
    f = v.fields
    assert f["select_param"] == "fields" and f["list_separator"] == "|"
    assert f["expect_status"] == [200] and f["login"] == "basic"
    assert f["query"]["svm.name"] == {"param": "svm"}
    assert v.row_fields == ("name", "lag_s", "used_pct", "lat_ms", "time")
    assert v.params_used == ("svm",)
    # defaults
    g = rest_get.validate_fields(_v(), "q").fields
    assert g["paging"] == "none" and g["cursor"] is None and g["server_timeout_param"] is None


ERRORS: list[tuple[dict[str, Any], str, str]] = [
    (_v(path=...), "q", "missing key: path"),
    (_v(select=...), "q", "missing key: select"),
    (_v(extract=...), "q", "missing key: extract"),
    (_v(login=...), "q", "missing key: login"),
    (_v(bogus=1), "q", "unknown key: bogus"),
    (_v(login="token"), "q.login", "unknown login style: token"),
    (_v(path="api/x"), "q.path", "invalid value: the path must start with a single /"),
    (_v(path="/api/security/accounts"), "q.path", "path /api/security/accounts is on the deny-list"),
    (_v(path="/api/private/cli/version"), "q.path", "path /api/private/cli/version is on the deny-list"),
    (_v(path="/api/svm/{param: x}/key-manager"), "q.path",
     "path /api/svm/{param: x}/key-manager is on the deny-list"),
    (_v(path="/api/cluster/tokens"), "q.path", "path /api/cluster/tokens is on the deny-list"),
    (_v(select=[]), "q.select", "invalid value: must be a list of 1-64 items"),
    (_v(select=["*"]), "q.select[0]", "invalid value: a field path like space.size (no wildcards)"),
    (_v(select=["space.**"]), "q.select[0]", "invalid value: a field path like space.size (no wildcards)"),
    (_v(select=["name", "encryption.key"]), "q.select[1]", "field encryption.key is on the deny-list"),
    (_v(select=["snmp.community"]), "q.select[0]", "field snmp.community is on the deny-list"),
    (_v(query={"fields": "name"}), "q.query.fields", "query parameter fields is set by the kind"),
    (_v(query={"max_records": 5}), "q.query.max_records", "query parameter max_records is set by the kind"),
    (_v(query={"return_timeout": 5}), "q.query.return_timeout",
     "query parameter return_timeout is set by the kind"),
    (_v(query={"order_by": "name"}), "q.query.order_by", "query parameter order_by is set by the kind"),
    (_v(query={"Bad": "x"}), "q.query.Bad", "invalid value: name must match ^[a-z_][a-z0-9_.]{0,63}$"),
    (_v(query={"x": 1.5}), "q.query.x",
     "invalid value: must be a string, integer, boolean, list or {param: key}"),
    (_v(query={"x": []}), "q.query.x", "invalid value: a list must have 1-50 items"),
    (_v(query={f"p{i}": 1 for i in range(21)}), "q.query", "invalid value: at most 20 query parameters"),
    (_v(rows="records"), "q.rows", "invalid value: a JSON pointer starts with /"),
    (_v(extract=[]), "q.extract", "invalid value: must be a list of 1-32 items"),
    (_v(extract=[{"field": "a"}]), "q.extract[0]", "missing key: json_pointer"),
    (_v(extract=[{"field": "a", "json_pointer": "/a"}, {"field": "a", "json_pointer": "/b"}]),
     "q.extract[1].field", "duplicate field: a"),
    (_v(extract=[{"field": "a", "json_pointer": "/a", "regex": "x"}]), "q.extract[0]", "unknown key: regex"),
    (_v(extract=[{"field": "a", "json_pointer": "/user/password"}]), "q.extract[0].json_pointer",
     "field /user/password is on the deny-list"),
    (_v(extract=[{"field": "a", "json_pointer": "/a", "convert": "upper"}]), "q.extract[0].convert",
     "invalid value: must be duration_s, present, join, first, {scale: n}, "
     "{pct_of: {whole: pointer}}, {join: {key: k}}, {format: text} or {map: {value: result}}"),
    (_v(extract=[{"field": "a", "json_pointer": "/a", "convert": {"scale": "x"}}]),
     "q.extract[0].convert.scale", "invalid value: must be a number"),
    (_v(extract=[{"field": "a", "json_pointer": "/a", "convert": {"pct_of": {}}}]),
     "q.extract[0].convert.pct_of", "missing key: whole"),
    (_v(extract=[{"field": "a", "json_pointer": "/a", "convert": {"round": 1}}]),
     "q.extract[0].convert", "unknown key: round"),
    (_v(paging={"style": "offset"}), "q.paging.style", "invalid value: must be next_link"),
    (_v(paging={"style": "next_link"}), "q.paging", "missing key: link"),
    (_v(paging={"style": "next_link", "link": "/x", "page_size_param": "Max"}),
     "q.paging.page_size_param", "invalid value: must match ^[a-z_][a-z0-9_.]{0,63}$"),
    (_v(cursor={"param": "time"}), "q.cursor", "missing key: field"),
    (_v(cursor={"param": "time", "field": "nope"}), "q.cursor.field", "unknown field: nope"),
    (_v(cursor={"param": "time", "field": "name", "op": ">="}), "q.cursor.op", "invalid value: must be >"),
    (_v(cursor={"param": "time", "field": "name", "format": "epoch"}), "q.cursor.format",
     "invalid value: must be iso8601"),
    (_v(cursor={"param": "time", "field": "name"}, query={"time": "x"}), "q.query.time",
     "query parameter time is set by the kind"),
    (_v(server_timeout_param="return_timeout", query={"return_timeout": 1}), "q.query.return_timeout",
     "query parameter return_timeout is set by the kind"),
    (_v(list_separator=""), "q.list_separator", "invalid value: must be 1-4 characters"),
    (_v(expect_status=[99]), "q.expect_status[0]", "invalid value: must be 100-599"),
]  # fmt: skip


@pytest.mark.parametrize(("fields", "path", "message"), ERRORS)
def test_field_errors(fields: dict[str, Any], path: str, message: str) -> None:
    assert _err(fields) == (path, message)


def test_registry_describe_and_grant() -> None:
    spec = kinds.get("rest_get")
    assert spec is not None and spec.source == "storage_api" and spec.safety_class == "R1"
    assert spec.user_authorable == "yes" and spec.is_installed()
    assert kinds.kind_refusal("rest_get", "user") is None
    f = rest_get.validate_fields(
        _v(
            select=["name", "state", "space.size", "space.used"],
            paging={"style": "next_link", "link": "/_links/next/href"},
        ),
        "q",
    ).fields
    assert spec.describe is not None and spec.grant_text is not None
    assert spec.describe(f) == "REST GET /api/storage/volumes (name, state, space.size …; paged)"
    g = spec.grant_text(f)
    assert "readonly" in g["en"] and "/api/storage/volumes" in g["en"] and g["he"]
    assert {i["name"] for i in spec.field_info} >= {"path", "select", "extract", "login"}


def test_deny_lists() -> None:
    for p in ("/api/security", "/api/SECURITY/roles", "/api/private/cli", "/api/x/Password",
              "/api/key_manager", "/api/svm/credentials", "/api/x/%70assword"):  # fmt: skip
        assert denylist.rest_path_denied(p), p
    for p in ("/api/storage/volumes", "/api/securityx", "/api/cluster"):
        assert not denylist.rest_path_denied(p), p
    for f in ("encryption.key", "auth.passphrase", "x.private_key", "snmp.community", "a.TOKEN"):
        assert denylist.rest_field_denied(f), f
    assert not denylist.rest_field_denied("encryption.key_id")
    doc = {
        "records": [
            {
                "name": "v1",
                "encryption": {"key_id": "k1", "key": "SECRET"},
                "password": "x",
                "nested": [{"token": "t", "ok": 1}],
            }
        ]
    }
    assert denylist.rest_strip(doc) == {
        "records": [{"name": "v1", "encryption": {"key_id": "k1"}, "nested": [{"ok": 1}]}]
    }


# ------------------------------------------------------------------ executor (mock transport)
def _q(**over: Any) -> ResolvedQuery:
    f = rest_get.validate_fields(_v(**over), "q").fields
    return ResolvedQuery(binding_id=1, query_id="volumes", kind="rest_get", fields=f, timeout_s=10)


async def _session(handler: Any, secret: dict[str, Any] | None = None) -> rest_get.RestSession:
    s = rest_get.RestSession()
    await s.open(
        DeviceRef(1, "c1", "cluster.test", "service"), secret or {"username": "mon", "password": PW}
    )
    assert s.client is not None
    await s.client.aclose()
    s.client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False)
    return s  # fmt: skip


def _ok(records: list[dict[str, Any]]) -> Any:
    def h(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"records": records, "num_records": len(records)})

    return h


async def test_single_page_rows_url_and_stripping() -> None:
    seen: list[httpx.Request] = []

    def h(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(
            200,
            json={
                "records": [
                    {"name": "vol1", "space": {"size": 100, "password": "x"}, "secret": "s"},
                    {"name": "vol2", "space": {"size": 200}},
                ],
                "num_records": 2,
            },
        )

    s = await _session(h)
    q = _q(
        query={"state": "online", "type": ["rw", "dp"], "is_svm_root": False},
        server_timeout_param="return_timeout",
        paging={"style": "next_link", "link": "/_links/next/href", "page_size_param": "max_records"},
    )  # fmt: skip
    r = await rest_get.execute(s, q, ExecCtx(rest_page_size=500, rest_server_timeout_s=15))
    assert r.status == "ok", r
    assert r.rows == [{"name": "vol1", "size": 100}, {"name": "vol2", "size": 200}]
    req = seen[0]
    assert req.method == "GET" and req.url.scheme == "https" and req.url.port in (None, 443)
    assert req.url.host == "cluster.test" and req.url.path == "/api/storage/volumes"
    params = dict(req.url.params)
    assert params == {
        "state": "online",
        "type": "rw|dp",
        "is_svm_root": "false",
        "fields": "name,space.size",
        "max_records": "500",
        "return_timeout": "10",
    }
    assert req.headers["authorization"].startswith("Basic ")
    await s.close()


async def test_one_row_from_the_document_and_row_cap() -> None:
    def h(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"name": "c1", "version": {"full": "9.12.1"}})

    s = await _session(h)
    q = _q(
        path="/api/cluster",
        rows=None,
        select=["name", "version.full"],
        extract=[
            {"field": "name", "json_pointer": "/name"},
            {"field": "version", "json_pointer": "/version/full"},
            {"field": "missing", "json_pointer": "/nope"},
        ],
    )
    r = await rest_get.execute(s, q, ExecCtx())
    assert r.status == "ok" and r.rows == [{"name": "c1", "version": "9.12.1", "missing": None}]
    s = await _session(_ok([{"name": f"v{i}", "space": {"size": i}} for i in range(12)]))
    r = await rest_get.execute(s, _q(), ExecCtx(query_max_rows=10))
    assert r.status == "ok" and len(r.rows) == 10 and r.truncated


@pytest.mark.parametrize(
    ("status", "want", "msg"),
    [
        (401, "denied", "HTTP 401: authentication failed"),
        (403, "denied", "HTTP 403: the account may not read this"),
        (404, "not_present", "HTTP 404"),
        (302, "error", "HTTP 302: redirect not followed"),
        (500, "error", "unexpected HTTP status 500"),
    ],
)
async def test_status_mapping(status: int, want: str, msg: str) -> None:
    def h(req: httpx.Request) -> httpx.Response:
        return httpx.Response(status, headers={"Location": "https://evil.test/x"}, json={})

    s = await _session(h)
    r = await rest_get.execute(s, _q(), ExecCtx())
    assert (r.status, r.message) == (want, msg)
    assert s.auth_failed is (status == 401)


async def test_size_cap_not_json_and_bad_rows() -> None:
    big = [{"name": "x" * 100, "space": {"size": 1}} for _ in range(100)]
    s = await _session(_ok(big))
    r = await rest_get.execute(s, _q(), ExecCtx(response_max_bytes=1000))
    assert (r.status, r.message) == ("error", "response larger than 1000 bytes")

    def text_body(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>")

    s = await _session(text_body)
    r = await rest_get.execute(s, _q(), ExecCtx())
    assert (r.status, r.message) == ("error", "response is not JSON")

    def no_list(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"records": {}})

    s = await _session(no_list)
    r = await rest_get.execute(s, _q(), ExecCtx())
    assert (r.status, r.message) == ("error", "rows pointer does not point to a list")


async def test_unresolved_and_denied_at_run_time() -> None:
    sent: list[httpx.Request] = []

    def h(req: httpx.Request) -> httpx.Response:
        sent.append(req)
        return httpx.Response(200, json={"records": []})

    s = await _session(h)
    q = _q()
    for path in ("/api/x/{param: a}", "/api/security/accounts", "/api/x/password"):
        bad = ResolvedQuery(1, "x", "rest_get", {**q.fields, "path": path})
        r = await rest_get.execute(s, bad, ExecCtx())
        assert r.status == "error", path
    bad = ResolvedQuery(1, "x", "rest_get", {**q.fields, "query": {"a": {"param": "k"}}})
    assert (await rest_get.execute(s, bad, ExecCtx())).message == "unresolved query parameter"
    assert sent == []  # nothing was sent for any of them


async def test_no_credentials_and_unknown_style() -> None:
    s = rest_get.RestSession()
    with pytest.raises(CollectFailure) as e:
        await s.open(DeviceRef(1, "c1", "h", None), {})
    assert (e.value.step, e.value.error_class) == ("auth", "no_credentials")
    assert str(e.value) == "No storage API credentials"
    with pytest.raises(CollectFailure):
        rest_login.auth_for("token", {"username": "u", "password": "p"})


async def test_401_twice_reports_auth_failure_for_the_backoff() -> None:
    """The runtime's back-off counts `auth_failed` collections (F0-08: two pause the pair); the
    kind sets it on the session at each 401."""
    from netmon.infra import backoff

    def h(req: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={})

    s = await _session(h)
    for _ in range(2):
        s.auth_failed = False
        r = await rest_get.execute(s, _q(), ExecCtx())
        assert r.status == "denied" and s.auth_failed
    assert hasattr(backoff, "settings")


# ------------------------------------------------------------------ TLS against the simulator
def _cert(tmp: Path) -> tuple[Path, Path, str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    from netmon.infra import credentials as cr

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "array.test")])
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
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    (tmp / "c.pem").write_text(pem)
    (tmp / "k.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return (
        tmp / "c.pem",
        tmp / "k.pem",
        pem,
        cr.fingerprint(cert.public_bytes(serialization.Encoding.DER)),
    )


@pytest.fixture(scope="module")
def tls_app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Appliance, str, str]]:
    c, k, pem, fp = _cert(tmp_path_factory.mktemp("rest-tls"))
    app = start_appliance(version="2.4.1", cert=str(c), key=str(k))
    try:
        yield app, pem, fp
    finally:
        app.stop()


async def _about(app: Appliance, secret: dict[str, Any]) -> Any:
    s = rest_get.RestSession()
    await s.open(DeviceRef(1, "a", "127.0.0.1", None), {"port": app.port, **secret})
    q = ResolvedQuery(
        1,
        "about",
        "rest_get",
        rest_get.validate_fields(
            {
                "path": "/api/about",
                "select": ["version"],
                "extract": [{"field": "version", "json_pointer": "/version"}],
                "login": "basic",
            },
            "q",
        ).fields,
        timeout_s=10,
    )
    try:
        return await rest_get.execute(s, q, ExecCtx())
    finally:
        await s.close()


async def test_tls_verify_ca_pin_and_wrong_pin(
    tls_app: tuple[Appliance, str, str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    app, pem, fp = tls_app
    app.reset()
    app.auth("basic", username="mon", password=PW)
    app.clear_log()
    creds = {"username": "mon", "password": PW}
    # no CA: the self-signed certificate is not trusted, nothing was sent
    r = await _about(app, creds)
    assert r.status == "error", r
    assert app.log() == []
    # the test CA from the credential
    r = await _about(app, {**creds, "ca_pem": pem})
    assert (r.status, r.rows) == ("ok", [{"version": "2.4.1"}]), r
    # verification off only with the pin
    r = await _about(app, {**creds, "verify_tls": False, "pinned_sha256": fp})
    assert r.status == "ok", r
    app.clear_log()
    # a wrong pin: refused right after the handshake — the server saw no request at all
    r = await _about(app, {**creds, "verify_tls": False, "pinned_sha256": "0" * 64})
    assert r.status == "error" and tlspin.PIN_MISMATCH in (r.message or ""), r
    assert app.log() == []
    # wrong password → denied + auth_failed (F0 back-off)
    s = rest_get.RestSession()
    await s.open(DeviceRef(1, "a", "127.0.0.1", None), {"port": app.port, "username": "mon",
                                                       "password": "nope", "ca_pem": pem})  # fmt: skip
    q = ResolvedQuery(1, "about", "rest_get", rest_get.validate_fields({
        "path": "/api/v1/status", "select": ["state"],
        "extract": [{"field": "state", "json_pointer": "/state"}], "login": "basic"}, "q").fields)  # fmt: skip
    r = await rest_get.execute(s, q, ExecCtx())
    await s.close()
    assert r.status == "denied" and s.auth_failed
    # the password is in no log record of the test
    assert all(PW not in rec.getMessage() for rec in caplog.records)
    assert all(PW not in json.dumps(e) for e in app.log())


def test_https_only_and_no_redirects() -> None:
    """There is no `scheme` field (Basic credentials never go in clear text) and the client
    never follows a redirect, ignores proxy variables."""
    assert _err(_v(scheme="http")) == ("q", "unknown key: scheme")
    s = rest_get.RestSession()
    assert s.port == 443
    c = tlspin.client({}, follow_redirects=False, trust_env=False)
    assert c.follow_redirects is False


async def test_400_on_the_field_list_is_not_present() -> None:
    """IT.7.4: a field a release does not know (ONTAP answers 400 with `"target": "fields"`)
    makes only that query `not_present` ("not supported on this version"); any other 400 is an
    error."""

    def unknown_field(req: httpx.Request) -> httpx.Response:
        body = {
            "error": {
                "message": 'The value "x" is invalid for field "fields"',
                "code": "262197",
                "target": "fields",
            }
        }
        return httpx.Response(400, json=body)

    s = await _session(unknown_field)
    r = await rest_get.execute(s, _q(), ExecCtx())
    assert r.status == "not_present" and r.message.startswith("HTTP 400: a field is not known"), r

    def bad_param(req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "bad parameter", "target": "state"}})

    s = await _session(bad_param)
    r = await rest_get.execute(s, _q(), ExecCtx())
    assert (r.status, r.message) == ("error", "HTTP 400: bad parameter")
