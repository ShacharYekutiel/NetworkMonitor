"""[infra-S6] S6-01 kind `ldap_read` and the monitoring LDAP client (architecture § IT.11.2,
IT.11.4, IT.11.5; NL-2, NL-3, NL-4).

Against the in-process fake AD (tests/sim/ldap/fake_ad.py) with synthetic configuration-NC
entries added by the test (example.test names only). No password is ever written to a log or a
message: the test password is a marker the tests grep for."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from netmon.infra import denylist, kinds
from netmon.infra.collector.interface import (
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    ResolvedQuery,
    to_dict,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.kinds import ldap_read
from netmon.infra.kinds.base import KindFieldError
from netmon.infra.ldap import connect as lc
from netmon.infra.ldap import filter as lf
from netmon.infra.ldap import search as ls
from netmon.infra.ldap import session as lsess
from netmon.util import egress

REPO = Path(__file__).resolve().parents[2]
LDAP_SIM = REPO / "tests" / "sim" / "ldap"
PACKAGE = REPO / "backend" / "netmon" / "infra" / "ldap"
PASSWORD = "Pw-MARKER-7f3a!"  # noqa: S105 - a test marker, grepped for in every output
BASE = "DC=example,DC=test"
CONFIG = f"CN=Configuration,{BASE}"
EXCH = f"CN=Microsoft Exchange,CN=Services,{CONFIG}"
GUID = bytes(range(16))


# ------------------------------------------------------------------ RFC 4515 / 4514
@pytest.mark.parametrize(
    ("value", "escaped"),
    [
        ("plain", "plain"),
        ("a*b", "a\\2ab"),
        ("(x)", "\\28x\\29"),
        ("back\\slash", "back\\5cslash"),
        ("nul\x00", "nul\\00"),
        ("tab\t", "tab\\09"),
        ("del\x7f", "del\\7f"),
        ("ü", "\\c3\\bc"),
        ("*)(objectClass=*", "\\2a\\29\\28objectClass=\\2a"),
        ("", ""),
    ],
)
def test_rfc4515_escaping_table(value: str, escaped: str) -> None:
    assert lf.escape_value(value) == escaped


def test_filter_terms_built_by_our_code() -> None:
    terms = [
        {"attribute": "name", "op": "eq", "value": "EX*01)(cn=*"},
        {"attribute": "serialNumber", "op": "present", "value": None},
        {"attribute": "whenChanged", "op": "ge", "value": "20250101000000.0Z"},
        {"attribute": "msExchVersion", "op": "le", "value": 99},
        {"attribute": "userAccountControl", "op": "bit_and", "value": 2},
    ]
    assert lf.build("msExchExchangeServer", terms) == (
        "(&(objectClass=msExchExchangeServer)(name=EX\\2a01\\29\\28cn=\\2a)(serialNumber=*)"
        "(whenChanged>=20250101000000.0Z)(msExchVersion<=99)"
        "(userAccountControl:1.2.840.113556.1.4.803:=2))"
    )
    assert lf.build(None, []) == "(objectClass=*)"
    for bad in (
        {"attribute": "name)(x", "op": "eq", "value": "a"},
        {"attribute": "name", "op": "approx", "value": "a"},
        {"attribute": "name", "op": "bit_and", "value": "2"},
        {"attribute": "name", "op": "bit_and", "value": -1},
        {"attribute": "name", "op": "present", "value": "x"},
        {"attribute": "name", "op": "eq", "value": True},
        {"attribute": "name", "op": "eq", "value": "x" * 257},
    ):
        with pytest.raises(lf.FilterError):
            lf.build("x", [bad])
    with pytest.raises(lf.FilterError):
        lf.build("x", [{"attribute": "a", "op": "present"}] * 9)


@pytest.mark.parametrize(
    ("text", "rdns", "rendered"),
    [
        ("", [], ""),
        (
            "CN=Microsoft Exchange,CN=Services",
            [("CN", "Microsoft Exchange"), ("CN", "Services")],
            "CN=Microsoft Exchange,CN=Services",
        ),
        ("CN=a\\,b,OU=x", [("CN", "a,b"), ("OU", "x")], "CN=a\\,b,OU=x"),
        ("CN=\\23hash", [("CN", "#hash")], "CN=\\#hash"),
        ("CN=semi\\3bcolon", [("CN", "semi;colon")], "CN=semi\\;colon"),
    ],
)
def test_rfc4514_relative_dn(text: str, rdns: list[tuple[str, str]], rendered: str) -> None:
    assert lf.parse_relative_dn(text) == rdns
    assert lf.render_dn(rdns) == rendered
    assert lf.absolute_base(rdns, CONFIG) == (f"{rendered},{CONFIG}" if rendered else CONFIG)


@pytest.mark.parametrize(
    "text",
    ["CN=a+OU=b", "CN=a,b", "CN=", "=x", "CN=a;b", "1CN=x", "CN=a\\zz", "CN=" + "x" * 600, " "],
)
def test_rfc4514_refused(text: str) -> None:
    with pytest.raises(lf.FilterError):
        lf.parse_relative_dn(text)


# ------------------------------------------------------------------ field schema
def _fields(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "naming_context": "configuration",
        "base": "CN=Microsoft Exchange,CN=Services",
        "object_class": "msExchExchangeServer",
        "attributes": ["name", "serialNumber", "objectGUID"],
    }
    base.update(kw)
    return {k: v for k, v in base.items() if v is not ...}


def test_fields_normalised() -> None:
    v = kinds.validate_query_fields(
        "ldap_read",
        _fields(filter=[{"attribute": "name", "op": "eq", "value": {"param": "server"}}]),
        "queries[0]",
    )
    assert v.fields == {
        "naming_context": "configuration",
        "base": [["CN", "Microsoft Exchange"], ["CN", "Services"]],
        "scope": "sub",
        "object_class": "msExchExchangeServer",
        "filter": [{"attribute": "name", "op": "eq", "value": {"param": "server"}}],
        "attributes": ["name", "serialNumber", "objectGUID"],
        "max_rows": None,
    }
    assert v.row_fields == ("name", "serialNumber", "objectGUID", "dn")
    assert v.params_used == ("server",)
    assert v.param_fields == (("filter[0].value", "server", ("string", "integer", "enum")),)
    root = ldap_read.validate_fields(
        {"naming_context": "rootdse", "attributes": ["dnsHostName"]}, "q"
    )
    assert root.fields["scope"] == "base" and root.fields["base"] == []
    spec = kinds.REGISTRY["ldap_read"]
    assert (spec.source, spec.safety_class, spec.user_authorable) == ("ldap", "R1", "yes")
    assert kinds.kind_refusal("ldap_read", "user") is None
    assert kinds.kind_refusal("ldap_read", "community") is None


@pytest.mark.parametrize(
    ("fields", "path", "message"),
    [
        (_fields(attributes=["name", "unicodePwd"]), "q.attributes[1]",
         "attribute unicodePwd is on the deny-list"),
        (_fields(attributes=["ms-Mcs-AdmPwd;binary"]), "q.attributes[0]",
         "invalid attribute name: ms-Mcs-AdmPwd;binary"),
        (_fields(attributes=["msLAPS-Password"]), "q.attributes[0]",
         "attribute msLAPS-Password is on the deny-list"),
        (_fields(filter=[{"attribute": "userPassword", "op": "present"}]),
         "q.filter[0].attribute", "attribute userPassword is on the deny-list"),
        (_fields(filter="(cn=*)"), "q.filter",
         "invalid value: must be a list of at most 8 terms"),
        (_fields(filter=[{"attribute": "cn", "op": "eq", "value": "x", "raw": "(x)"}]),
         "q.filter[0]", "unknown key: raw"),
        (_fields(filter=[{"attribute": "cn", "op": "bit_and", "value": "x"}]),
         "q.filter[0].value", "invalid value: bit_and needs a non-negative integer"),
        (_fields(base="DC=example,DC=test+CN=x"), "q.base",
         "invalid value: multi-valued RDNs are not supported"),
        (_fields(naming_context="DC=example,DC=test"), "q.naming_context",
         "invalid value: must be one of configuration, domain, schema, rootdse"),
        (_fields(object_class=...), "q", "missing key: object_class"),
        (_fields(object_class="x)(y"), "q.object_class", "invalid object class: x)(y"),
        (_fields(scope="subtree"), "q.scope", "invalid value: must be one of base, one, sub"),
        (_fields(attributes=[]), "q.attributes",
         "invalid value: must be a list of 1-32 attribute names"),
        (_fields(attributes=["name", "NAME"]), "q.attributes[1]", "duplicate attribute: NAME"),
        (_fields(max_rows=0), "q.max_rows", "invalid value: must be 1-1000000"),
        (_fields(search_filter="(x=y)"), "q", "unknown key: search_filter"),
        ({"naming_context": "rootdse", "base": "CN=x", "attributes": ["a"]}, "q.base",
         "invalid value: the RootDSE has no base"),
    ],
)  # fmt: skip
def test_field_errors(fields: dict[str, Any], path: str, message: str) -> None:
    with pytest.raises(KindFieldError) as e:
        ldap_read.validate_fields(fields, "q")
    assert (e.value.path, e.value.message) == (path, message)


def test_describe_has_no_filter_value() -> None:
    v = ldap_read.validate_fields(
        _fields(filter=[{"attribute": "name", "op": "eq", "value": "SECRET-LITERAL"}]), "q"
    )
    text = ldap_read.describe(v.fields)
    assert text == (
        "LDAP configuration/msExchExchangeServer (sub; 1 condition; name, serialNumber, objectGUID)"
    )
    assert "SECRET" not in text


# ------------------------------------------------------------------ rows and paging
def test_row_values_and_deny_list_stripped_again() -> None:
    sid = bytes([1, 2, 0, 0, 0, 0, 0, 5, 32, 0, 0, 0, 32, 2, 0, 0])
    entry = {
        "dn": f"CN=EX01,CN=Servers,{EXCH}".replace(CONFIG, CONFIG.upper()),
        "raw": {
            "name": [b"EX01"],
            "objectGUID": [GUID],
            "objectSid": [sid],
            "msExchCurrentServerRoles": [b"16439"],
            "isDeleted": [b"FALSE"],
            "networkAddress": [b"ncacn_ip_tcp:ex01.example.test", b"ncalrpc:EX01"],
            "msExchBlob": [b"\x00\x01\xff"],
            "unicodePwd": [b"never"],
        },
    }
    attrs = ["name", "objectGUID", "objectSid", "msExchCurrentServerRoles", "isDeleted",
             "networkAddress", "msExchBlob", "unicodePwd", "missing"]  # fmt: skip
    row = ls.row_of(entry, attrs, CONFIG, 1024)
    assert row == {
        "name": "EX01",
        "objectGUID": "03020100-0504-0706-0809-0a0b0c0d0e0f",
        "objectSid": "S-1-5-32-544",
        "msExchCurrentServerRoles": 16439,
        "isDeleted": False,
        "networkAddress": json.dumps(["ncacn_ip_tcp:ex01.example.test", "ncalrpc:EX01"]),
        "msExchBlob": "0001ff",
        "missing": None,
        "dn": "CN=EX01,CN=Servers,CN=Microsoft Exchange,CN=Services",
    }
    assert "unicodePwd" not in row


class _PagedConn:
    """ldap3-like: three pages of 2 entries, the paged control's cookie between them."""

    def __init__(self, pages: int = 3, per: int = 2) -> None:
        self.pages, self.per = pages, per
        self.calls: list[dict[str, Any]] = []
        self.result: dict[str, Any] = {}
        self.response: list[dict[str, Any]] = []

    def search(self, base: str, filt: str, **kw: Any) -> bool:
        self.calls.append({"base": base, "filter": filt, **kw})
        page = int(kw.get("paged_cookie") or b"0")
        self.response = [
            {"type": "searchResEntry", "dn": f"CN=e{page}{i},{CONFIG}",
             "raw_attributes": {"name": [f"e{page}{i}".encode()]}}
            for i in range(self.per)
        ] + [{"type": "searchResRef", "uri": ["ldap://elsewhere/"]}]  # fmt: skip
        nxt = str(page + 1).encode() if page + 1 < self.pages else b""
        self.result = {
            "result": 0,
            "controls": {ls.PAGED_OID: {"value": {"size": 0, "cookie": nxt}}},
        }
        return True


def test_paged_search_follows_cookies_and_caps_rows() -> None:
    c = _PagedConn()
    out = ls.paged_search(c, CONFIG, "sub", "(objectClass=*)", ["name", "unicodePwd"],
                          page_size=2, time_limit=30, max_rows=100)  # fmt: skip
    assert out.status == "ok" and not out.truncated
    assert [e["dn"].split(",")[0] for e in out.entries] == [
        "CN=e00",
        "CN=e01",
        "CN=e10",
        "CN=e11",
        "CN=e20",
        "CN=e21",
    ]
    assert [k.get("paged_size") for k in c.calls] == [2, 2, 2]
    assert all(k["attributes"] == ["name"] for k in c.calls)  # the deny-list: never requested
    assert all(k["time_limit"] == 30 for k in c.calls)
    capped = ls.paged_search(_PagedConn(), CONFIG, "sub", "(objectClass=*)", ["name"],
                             page_size=2, time_limit=30, max_rows=3)  # fmt: skip
    assert capped.truncated and len(capped.entries) == 3


@pytest.mark.parametrize(
    ("code", "status"),
    [(32, "not_present"), (50, "denied"), (3, "timeout"), (10, "not_present"), (53, "error")],
)
def test_search_result_codes(code: int, status: str) -> None:
    class C(_PagedConn):
        def search(self, base: str, filt: str, **kw: Any) -> bool:
            self.response = []
            self.result = {"result": code, "message": "0000208D: NameErr ... 'secret-dn'"}
            return False

    out = ls.paged_search(C(), CONFIG, "sub", "(x=*)", ["name"], page_size=5, time_limit=1,
                          max_rows=5)  # fmt: skip
    assert out.status == status
    assert "secret-dn" not in (out.message or "")  # server texts are never passed on (NL-3)


# ------------------------------------------------------------------ the fake AD
def _sim() -> Any:
    if str(LDAP_SIM) not in sys.path:
        sys.path.insert(0, str(LDAP_SIM))
    import fake_ad  # type: ignore[import-not-found]
    import make_certs  # type: ignore[import-not-found]

    return fake_ad, make_certs


@pytest.fixture(scope="module")
def certs(tmp_path_factory: pytest.TempPathFactory) -> Any:
    _, mc = _sim()
    return mc.make_certs(tmp_path_factory.mktemp("ldapcerts"))


def _directory() -> Any:
    fa, _ = _sim()
    d = fa.load_directory(
        {
            "domain": "example.test",
            "base_dn": BASE,
            "users": [
                {
                    "sam": "svc-exread",
                    "upn": "svc-exread@example.test",
                    "password": PASSWORD,
                    "ou": "OU=Service",
                }
            ],
        }  # fmt: skip
    )

    def put(dn: str, **attrs: Any) -> None:
        e = fa.Entry(dn)
        e.set("distinguishedName", [dn])
        for k, v in attrs.items():
            e.set(k, v if isinstance(v, list) else [v])
        d.entries[e.ndn] = e

    for dn in (CONFIG, f"CN=Services,{CONFIG}"):
        put(dn, objectClass=["top", "container"])
    put(EXCH, objectClass=["top", "msExchOrganizationContainer"], name="Example Org",
        objectGUID=GUID)  # fmt: skip
    for i in range(1, 6):
        put(
            f"CN=EX0{i},CN=Servers,CN=Exchange Administrative Group,"
            f"CN=Administrative Groups,{EXCH}",
            objectClass=["top", "server", "msExchExchangeServer"],
            name=f"EX0{i}",
            serialNumber="Version 15.2 (Build 32562.17)",
            networkAddress=[f"ncacn_ip_tcp:ex0{i}.example.test", f"ncalrpc:EX0{i}"],
            objectGUID=bytes([i] * 16),
            unicodePwd="must-never-be-returned",
        )
    return d


@pytest.fixture
async def ad(certs: Any) -> Any:
    fa, _ = _sim()
    server = fa.FakeAD(_directory(), certs=certs)
    await server.start()
    yield server
    await server.stop()


def _secret(ad: Any, certs: Any, **kw: Any) -> dict[str, Any]:
    s: dict[str, Any] = {
        "source": "credential",
        "hosts": ["localhost"],
        "domain": None,
        "security": "ldaps",
        "port": ad.ldaps_port,
        "username": "svc-exread@example.test",
        "password": PASSWORD,
        "verify_tls": True,
        "ca_pem": Path(certs.ca).read_text(),
        "pinned_sha256": None,
    }
    s.update(kw)
    return s


def _query(qid: str, **fields: Any) -> ResolvedQuery:
    v = ldap_read.validate_fields(fields, "q")
    return ResolvedQuery(
        binding_id=7, query_id=qid, kind="ldap_read", fields=v.fields, timeout_s=10
    )


def _job(*queries: ResolvedQuery) -> CollectJob:
    return CollectJob(
        job_id=CollectJob.new_id(),
        source="ldap",
        device=DeviceRef(id=1, name="exchange-org", host="org.unreachable.invalid"),
        binding_ids=[7],
        queries=list(queries),
        credential=CredentialHandle("ldap", "node:1"),
        deadline_s=30,
    )


def _servers_query(qid: str = "servers", **kw: Any) -> ResolvedQuery:
    return _query(
        qid,
        naming_context="configuration",
        base="CN=Microsoft Exchange,CN=Services",
        object_class="msExchExchangeServer",
        attributes=["name", "serialNumber", "networkAddress", "objectGUID"],
        **kw,
    )


async def _run(job: CollectJob, secret: dict[str, Any], ctx: ExecCtx | None = None) -> Any:
    pool = SessionPool()

    async def open_credential(_h: CredentialHandle) -> dict[str, Any]:
        return secret

    try:
        return await pool.run_job(job, ctx or ExecCtx(ldap_page_size=2), open_credential)
    finally:
        await pool.close()


async def test_end_to_end_search_only(
    ad: Any, certs: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    org = _query(
        "org",
        naming_context="configuration",
        base="CN=Services",
        scope="one",
        object_class="msExchOrganizationContainer",
        attributes=["name", "objectGUID"],
    )
    one = _servers_query("one", filter=[{"attribute": "name", "op": "eq", "value": "EX02"}])
    root = _query("root", naming_context="rootdse", attributes=["dnsHostName", "currentTime"])
    res = await _run(_job(org, _servers_query(), one, root), _secret(ad, certs))
    assert res.outcome == "ok", res
    by = {r.query_id: r for r in res.results}
    assert by["org"].rows == [
        {"name": "Example Org", "objectGUID": "03020100-0504-0706-0809-0a0b0c0d0e0f",
         "dn": "CN=Microsoft Exchange,CN=Services"}
    ]  # fmt: skip
    names = sorted(r["name"] for r in by["servers"].rows)
    assert names == ["EX01", "EX02", "EX03", "EX04", "EX05"]
    assert by["servers"].rows[0]["serialNumber"] == "Version 15.2 (Build 32562.17)"
    assert all("unicodePwd" not in r for r in by["servers"].rows)
    assert [r["name"] for r in by["one"].rows] == ["EX02"]
    assert by["root"].rows == [{"dnsHostName": "dc1.test", "currentTime": None, "dn": ""}]
    # the directory saw one bind and searches only, each filter built by our code
    assert [b["result"] for b in ad.binds] == [0]
    filters = [s["filter"] for s in ad.searches]
    assert any("EX02" in f for f in filters)
    assert all(s["attributes"] != ["unicodePwd"] for s in ad.searches)
    # NL-3: the password is nowhere (result, log)
    blob = json.dumps(to_dict(res)) + caplog.text
    assert PASSWORD not in blob


async def test_rows_capped_by_query_max_rows(ad: Any, certs: Any) -> None:
    res = await _run(_job(_servers_query(max_rows=10)), _secret(ad, certs),
                     ExecCtx(query_max_rows=3, ldap_page_size=2))  # fmt: skip
    r = res.results[0]
    assert r.status == "ok" and r.truncated and len(r.rows) == 3


async def test_filter_injection_is_a_literal(ad: Any, certs: Any) -> None:
    res = await _run(
        _job(_servers_query(filter=[{"attribute": "name", "op": "eq", "value": "*)(name=*"}])),
        _secret(ad, certs),
    )
    assert res.results[0].status == "ok" and res.results[0].rows == []


async def test_bind_refused_counts_for_backoff(ad: Any, certs: Any) -> None:
    res = await _run(_job(_servers_query()), _secret(ad, certs, password="wrong-" + PASSWORD))
    assert res.outcome == "failed" and res.auth_failed
    assert (res.error.step, res.error.cls) == ("bind", "auth_failed")
    assert PASSWORD not in json.dumps(to_dict(res))
    assert len(ad.binds) == 1  # one bind, never repeated on another address
    assert ad.searches == []


@pytest.mark.parametrize("security", ["none", "plain", "ldap"])
async def test_plain_ldap_refused(ad: Any, certs: Any, security: str) -> None:
    res = await _run(_job(_servers_query()), _secret(ad, certs, security=security,
                                                     port=ad.ldap_port))  # fmt: skip
    assert res.outcome == "failed"
    assert (res.error.step, res.error.cls) == ("tls", "plain_ldap_refused")
    assert ad.binds == [] and ad.connections == 0
    with pytest.raises(lc.LdapError) as e:
        await lc.connect([lc.Target("localhost", ad.ldap_port)], "none", lc.TlsPolicy(),
                         "svc-exread@example.test", PASSWORD, 5)  # fmt: skip
    assert e.value.reason == "plain_ldap_refused"
    assert ad.connections == 0


async def test_starttls(ad: Any, certs: Any) -> None:
    res = await _run(
        _job(_servers_query()), _secret(ad, certs, security="starttls", port=ad.ldap_port)
    )
    assert res.outcome == "ok", res
    assert ad.binds[0]["tls"] is True


async def test_no_credentials(ad: Any) -> None:
    res = await _run(_job(_servers_query()), {})
    assert (res.error.step, res.error.cls) == ("bind", "no_credentials")
    assert res.error.message == "No directory credentials"
    assert not res.auth_failed


async def test_device_host_is_never_contacted(ad: Any, certs: Any) -> None:
    """The organisation device's host is display only: the job goes to the credential's DCs.
    (The device host does not even resolve: the job still succeeds.)"""
    res = await _run(_job(_servers_query()), _secret(ad, certs))
    assert res.outcome == "ok"


# ------------------------------------------------------------------ NL-2
async def test_blocked_host_refused_before_any_packet(
    ad: Any, certs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    egress.override_loopback(False)
    try:
        res = await _run(_job(_servers_query()), _secret(ad, certs))
    finally:
        egress.override_loopback(True)
    assert res.outcome == "failed"
    assert (res.error.step, res.error.cls) == ("connect", "refused")
    assert ad.connections == 0 and ad.binds == []
    meta = await _run(_job(_servers_query()), _secret(ad, certs, hosts=["169.254.169.254"]))
    assert (meta.error.step, meta.error.cls) == ("connect", "refused")
    assert ad.connections == 0


async def test_checked_again_at_connect(
    ad: Any, certs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A name re-pointed after the request-time check is refused at connect."""
    sess = lsess.LdapSession()
    await sess.open(DeviceRef(1, "org", "org.invalid"), _secret(ad, certs))
    egress.override_loopback(False)
    try:
        with pytest.raises(Exception) as e:
            await sess.prepare_job([_servers_query()], ExecCtx())
    finally:
        egress.override_loopback(True)
        await sess.close()
    assert getattr(e.value, "error_class", None) == "refused"
    assert ad.connections == 0


async def test_refused_first_address_then_second(
    ad: Any, certs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """127.0.0.2 has no listener (refused): the next checked address is used."""
    seen: list[str] = []
    real = egress.checked_addresses

    async def two(host: str, port: int, **kw: Any) -> list[str]:
        await real(host, port, **kw)  # the real check still runs
        seen.append(host)
        return ["127.0.0.2", "127.0.0.1"]

    monkeypatch.setattr(egress, "checked_addresses", two)
    b = await lsess.connect_secret(_secret(ad, certs), 5)
    try:
        assert (b.address, b.tried) == ("127.0.0.1", 2)
        assert b.naming_contexts["configurationNamingContext"] == CONFIG
    finally:
        b.close()
    assert len(ad.binds) == 1
    assert len(seen) >= 1


async def test_unusable_first_address_then_second(
    ad: Any, certs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ldap3 cannot build a Server for the first checked address: a per-address failure (the next
    checked address is used, NL-2), not a failed collection."""
    import ldap3

    real = egress.checked_addresses
    real_server = ldap3.Server

    async def two(host: str, port: int, **kw: Any) -> list[str]:
        await real(host, port, **kw)
        return ["127.0.0.3", "127.0.0.1"]

    def server(host: str, *a: Any, **kw: Any) -> Any:
        if host == "127.0.0.3":
            raise ldap3.core.exceptions.LDAPInvalidServerError("invalid server address")
        return real_server(host, *a, **kw)

    monkeypatch.setattr(egress, "checked_addresses", two)
    monkeypatch.setattr(ldap3, "Server", server)
    b = await lsess.connect_secret(_secret(ad, certs), 5)
    try:
        assert (b.address, b.tried) == ("127.0.0.1", 2)
    finally:
        b.close()
    assert len(ad.binds) == 1
    res = await _run(_job(_servers_query()), _secret(ad, certs))
    assert res.outcome == "ok", res


async def test_tls_failure_is_final(ad: Any, certs: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pin that does not match: TLS fails on the first address, the second is never tried and
    no bind (no password) is sent."""
    real = egress.checked_addresses

    async def two(host: str, port: int, **kw: Any) -> list[str]:
        await real(host, port, **kw)
        return ["127.0.0.1", "127.0.0.1"]

    monkeypatch.setattr(egress, "checked_addresses", two)
    with pytest.raises(lc.LdapError) as e:
        await lsess.connect_secret(_secret(ad, certs, verify_tls=False, pinned_sha256="0" * 64), 5)
    assert (e.value.step, e.value.reason, e.value.tried) == ("tls", "tls", 1)
    assert re.fullmatch(r"[0-9a-f]{64}", e.value.certificate_sha256 or "")
    assert ad.binds == []
    # the right pin works
    b = await lsess.connect_secret(
        _secret(ad, certs, verify_tls=False, pinned_sha256=e.value.certificate_sha256), 5
    )
    b.close()


async def test_untrusted_certificate_refused(ad: Any, certs: Any) -> None:
    with pytest.raises(lc.LdapError) as e:
        await lsess.connect_secret(_secret(ad, certs, ca_pem=None), 5)
    assert (e.value.step, e.value.reason) == ("tls", "tls")
    assert e.value.certificate_sha256  # offered for pinning
    assert ad.binds == []


async def test_verify_off_needs_a_pin(ad: Any, certs: Any) -> None:
    res = await _run(_job(_servers_query()), _secret(ad, certs, verify_tls=False))
    assert (res.error.step, res.error.cls) == ("tls", "tls")
    assert ad.connections == 0


async def test_srv_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    from netmon.infra.ldap import srv

    async def fake(domain: str, timeout: float) -> list[str]:
        assert domain == "example.test"
        return ["dc2.example.test", "dc1.example.test"]

    monkeypatch.setattr(srv, "lookup", fake)
    t = await lsess.targets_of({"domain": "example.test", "security": "ldaps"})
    assert t == [lc.Target("dc2.example.test", 636), lc.Target("dc1.example.test", 636)]
    t = await lsess.targets_of({"hosts": ["dc9.example.test"], "security": "starttls"})
    assert t == [lc.Target("dc9.example.test", 389)]
    with pytest.raises(srv.SrvNotFound):
        srv.srv_name("not a domain")


# ------------------------------------------------------------------ NL-4 static
_FORBIDDEN = re.compile(
    r"\.(add|modify|modify_dn|delete|compare|extended|password_modify)\s*\(|\.extend\.|"
    r"\bMODIFY_(ADD|REPLACE|DELETE|INCREMENT)\b"
)


def test_ldap_package_sends_search_only() -> None:
    files = sorted(PACKAGE.glob("*.py"))
    assert {f.name for f in files} >= {
        "connect.py",
        "filter.py",
        "search.py",
        "srv.py",
        "session.py",
    }
    for f in files:
        for n, line in enumerate(f.read_text().splitlines(), 1):
            code = line.split("#", 1)[0]
            assert not _FORBIDDEN.search(code), f"{f.name}:{n}: {line.strip()}"
    # the only ldap3 operations used: open / start_tls / bind / search / unbind
    ops = set()
    for f in files:
        ops |= set(re.findall(r"\bconn\.(\w+)\(", f.read_text()))
    assert ops <= {"open", "start_tls", "bind", "search", "unbind"}, ops


def test_only_infra_ldap_imports_ldap3_for_monitoring() -> None:
    infra = REPO / "backend" / "netmon" / "infra"
    users = {
        str(p.relative_to(infra))
        for p in infra.rglob("*.py")
        if re.search(r"^\s*(from|import) ldap3", p.read_text(), re.M)
    }
    # the S3 AD import (servers/adimport.py) is an import tool, not a monitoring read
    assert users - {"servers/adimport.py"} <= {f"ldap/{f.name}" for f in PACKAGE.glob("*.py")}


def test_deny_list_family_declared() -> None:
    assert kinds.REGISTRY["ldap_read"].deny_checks == (denylist.LDAP,)


@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "2001:db8::5", "fe80::1%eth0"])
def test_ldap3_server_accepts_every_checked_address(address: str) -> None:
    """An IPv6 address (a DC resolved over AAAA, `localhost` on a dual-stack host) builds an
    ldap3 Server: the bracketed form was refused with LDAPInvalidServerError before connect."""
    from ldap3 import Server

    from netmon.infra.ldap.connect import _ldap3_host

    server = Server(_ldap3_host(address), port=636, use_ssl=True)
    assert server.host == address.split("%", 1)[0]


@pytest.mark.parametrize(
    "policy",
    [{"verify": True, "ca_pem": "own"}, {"verify": False, "pin": "ab" * 32}],
    ids=["own-ca", "pinned"],
)
def test_every_ldap_tls_context_has_the_tls12_floor(
    policy: dict[str, Any], certs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The LDAP client's own contexts refuse TLS 1.0 / 1.1 and are new objects per call. (The
    system-store path uses the shared tlsutil.client_ssl_context, which is never changed here.)"""
    import ssl

    from netmon.infra.ldap import connect

    if policy.get("ca_pem") == "own":
        policy = {**policy, "ca_pem": Path(certs.ca).read_text()}
    p = connect.TlsPolicy(**policy)
    a, b = connect._context(p), connect._context(p)
    assert a is not b
    assert a.minimum_version == ssl.TLSVersion.TLSv1_2
