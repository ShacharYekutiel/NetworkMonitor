"""[infra-S5] S5-07 credential kind `db` (data-model § Credential kind `db`; architecture
§ IT.10.4) and the S5 settings keys (§ IT.10.11): every `422` with its `loc` (required fields
per auth, `strict_not_supported`, `not_available_here`, the TLS rule, KDC hosts through the
egress rules, the instance name, `ntlm_disabled` while `infra_ntlm_allowed` is OFF), the
warnings (`browser_ignored`, `kdc_required_with_sso`), the password write-only and sealed (rekey
covers it), the per-kind gate (`infra_applications`), the username not in audit values; the
settings registry, defaults, ranges, strict parsing and the backup cross-key rule."""

from __future__ import annotations

import json
import secrets
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.api.errors import ApiError
from netmon.infra import credentials as cr
from netmon.infra.servers import capabilities as caps
from netmon.services import secretbox
from tests.conftest import default_group_id, make_device, requires_db

PW = "db-pw-for-tests-only"  # test credential, never a real one
USER = "netmon_reader"
PIN = "ab" * 32
LOC = ("body", "credentials")


def _in(**kw: Any) -> cr.DbIn:
    return cr.DbIn.model_validate(kw)


def _err(fn: Any) -> ApiError:
    with pytest.raises(ApiError) as e:
        fn()
    return e.value


# ---------------------------------------------------------------- pure
def test_prepare_per_auth() -> None:
    out = cr.prepare(_in(username=USER, password=PW), None, LOC)
    assert out["auth"] == "sql" and out["encrypt"] == "mandatory" and out["password"] == PW
    assert out["port"] is None and out["instance"] is None and out["use_browser"] is False
    assert out["verify_tls"] is True and out["kdc"] is None
    assert cr.db_port(out) == 1433
    assert cr.db_port({**out, "use_browser": True}) is None  # ask the Browser
    assert cr.db_port({**out, "port": 14330, "use_browser": True}) == 14330  # the port wins
    cases = [
        ({"auth": "sql"}, "username"),
        ({"auth": "sql", "username": USER}, "password"),
        ({"auth": "kerberos", "username": USER}, "password"),
        ({"auth": "ntlm", "password": PW}, "username"),
        ({"username": USER, "password": PW, "instance": "bad name"}, "instance"),
        ({"username": USER, "password": PW, "instance": "1st"}, "instance"),
        ({"username": USER, "password": PW, "verify_tls": False}, "verify_tls"),
        ({"username": USER, "password": PW, "pinned_sha256": "zz"}, "pinned_sha256"),
        ({"username": USER, "password": PW, "ca_pem": "not a pem"}, "ca_pem"),
    ]
    for kw, field in cases:
        e = _err(lambda kw=kw: cr.prepare(_in(**kw), None, LOC))
        assert e.status == 422 and e.details[0]["loc"] == [*LOC, field], (kw, e.details)
    ok = cr.prepare(
        _in(username=USER, password=PW, verify_tls=False, pinned_sha256=PIN.upper()), None, LOC
    )
    assert ok["pinned_sha256"] == PIN
    named = cr.prepare(_in(username=USER, password=PW, instance=" SQLEXPRESS "), None, LOC)
    assert named["instance"] == "SQLEXPRESS"
    # secrets: omitted / null keep, "" clears (then the sql login has no password)
    assert cr.prepare(_in(port=1500), out, LOC)["password"] == PW
    assert cr.prepare(_in(port=1500), out, LOC)["port"] == 1500
    e = _err(lambda: cr.prepare(_in(password=""), out, LOC))
    assert e.details[0]["loc"] == [*LOC, "password"]


def test_strict_refused_by_name() -> None:
    e = _err(lambda: cr.prepare(_in(username=USER, password=PW, encrypt="strict"), None, LOC))
    assert e.status == 422 and e.code == "strict_not_supported"
    assert e.details[0]["loc"] == [*LOC, "encrypt"]


def test_kdc_through_egress() -> None:
    ok = cr.prepare(
        _in(auth="kerberos", username=USER, password=PW, kdc=["dc1.corp.example", " "]), None, LOC
    )
    assert ok["kdc"] == ["dc1.corp.example"]
    for host in ("169.254.169.254", "metadata.google.internal"):
        e = _err(
            lambda h=host: cr.prepare(
                _in(auth="kerberos", username=USER, password=PW, kdc=[h]), None, LOC
            )
        )
        assert e.details[0]["loc"] == [*LOC, "kdc", 0], (host, e.details)


def test_input_model_strict() -> None:
    from pydantic import ValidationError

    for bad in (
        {"auth": "basic"},
        {"encrypt": "off"},
        {"encrypt": "optional"},
        {"port": 0},
        {"port": "1433"},
        {"use_browser": "yes"},
        {"verify_tls": "false"},
        {"kdc": ["a", "b", "c", "d", "e"]},
        {"token": "x"},
        {"transport": "https"},
    ):
        with pytest.raises(ValidationError):
            _in(**{"username": USER, **bad})


@pytest.fixture
def not_windows(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    caps.reset()
    monkeypatch.setattr(caps, "is_windows", lambda: False)
    monkeypatch.setattr(caps, "in_container", lambda: True)
    yield
    caps.reset()


def test_service_identity_not_available_here(not_windows: None) -> None:
    e = _err(lambda: cr.prepare(_in(auth="service_identity"), None, LOC))
    assert e.status == 422 and e.code == "not_available_here"
    assert e.details[0]["reason"] == "container" and e.details[0]["message_l10n"]["he"]


def test_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    from netmon import kerberos_conf

    base = cr.prepare(_in(username=USER, password=PW), None, LOC)
    assert cr.db_warnings(base) == []
    assert cr.db_warnings({**base, "use_browser": True}) == []
    assert cr.db_warnings({**base, "use_browser": True, "port": 1500}) == ["browser_ignored"]
    monkeypatch.setattr(kerberos_conf, "sso_active", lambda: True)
    kerb = {**base, "auth": "kerberos"}
    assert cr.db_warnings(kerb) == ["kdc_required_with_sso"]
    assert cr.db_warnings({**kerb, "kdc": ["dc1.corp.example"]}) == []
    assert cr.db_warnings(base) == []  # SQL logins never need a KDC


def test_kinds_told_apart_and_secret() -> None:
    d = cr.prepare(_in(username=USER, password=PW, port=1500), None, LOC)
    s = cr.prepare(cr.StorageApiIn(username=USER, password=PW), None, LOC)
    w = cr.prepare(cr.WinrmIn(username=USER, password=PW), None, LOC)
    v = cr.prepare(cr.VsphereIn(username=USER, password=PW), None, LOC)
    assert cr.is_db_data(d) and not cr.is_storage_data(d) and not cr.is_winrm_data(d)
    assert not cr.is_vsphere_data(d)
    for other in (s, w, v):
        assert not cr.is_db_data(other)
    assert cr.is_storage_data(s)
    sec = cr.db_session_secret(d)
    assert sec["password"] == PW and sec["auth"] == "sql" and sec["port"] == 1500
    assert set(sec) == {*cr.DB_PLAIN, "password"}
    assert cr.SOURCE_KIND["db"] == "db" and cr.KIND_FEATURE["db"] == "infra_applications"
    o = cr.db_out(d, False)
    assert o is not None
    assert (o["password"], o["password_set"], o["port"], o["encrypt"]) == (None, True, 1500,
                                                                        "mandatory")  # fmt: skip
    assert PW not in json.dumps(o)


# ---------------------------------------------------------------- API
@pytest.fixture
async def infra(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)


def _no_secret(obj: Any) -> None:
    dumped = json.dumps(obj)
    assert PW not in dumped
    for frag in ("Password=", "PWD="):
        assert frag not in dumped


@requires_db
async def test_profile_write_only_sealed_and_rekey(rt: Any, infra: httpx.AsyncClient) -> None:
    from netmon.services import rekey

    body = {
        "kind": "db",
        "name": "SQL readers",
        "credentials": {"username": USER, "password": PW, "port": 1500, "use_browser": True,
                        "instance": "SQL1"},
    }  # fmt: skip
    r = await infra.post("/api/connection-profiles", json=body)
    assert r.status_code == 201, r.text
    p = r.json()
    _no_secret(p)
    c = p["credentials"]
    assert (c["password"], c["password_set"], c["encrypt"], c["instance"]) == (
        None,
        True,
        "mandatory",
        "SQL1",
    )
    assert c["warnings"] == ["browser_ignored"]
    async with rt.sessionmaker() as s:
        data = (
            await s.execute(
                text("SELECT data FROM connection_profiles WHERE id = :i"), {"i": p["id"]}
            )
        ).scalar_one()
    assert "password" not in data and data["password_enc"]
    # strict and ntlm (setting OFF) are refused by name through the API
    for creds, code in (({"encrypt": "strict"}, "strict_not_supported"),
                        ({"auth": "ntlm"}, "ntlm_disabled")):  # fmt: skip
        r = await infra.patch(f"/api/connection-profiles/{p['id']}", json={"credentials": creds})
        assert r.status_code == 422 and r.json()["error"]["code"] == code, r.text
        assert r.json()["error"]["details"][0]["loc"][:2] == ["body", "credentials"]
    await infra.put("/api/settings", json={"infra_ntlm_allowed": True})
    try:
        r = await infra.patch(
            f"/api/connection-profiles/{p['id']}", json={"credentials": {"auth": "ntlm"}}
        )
        assert r.status_code == 200 and r.json()["credentials"]["auth"] == "ntlm", r.text
    finally:
        await infra.put("/api/settings", json={"infra_ntlm_allowed": False})
    # audit: no secret, no username
    rows = (await infra.get("/api/audit", params={"entity_type": "connection_profile"})).json()
    _no_secret(rows)
    assert USER not in json.dumps(rows)
    # node credential (ntlm refused on a node too) + rekey re-seals the password
    gid = await default_group_id(infra)
    await make_device(infra, name="sql1")
    url = f"/api/groups/{gid}/node-credentials/db"
    r = await infra.put(url, json={"credentials": {"auth": "ntlm", "username": USER,
                                                   "password": PW}})  # fmt: skip
    assert r.status_code == 422 and r.json()["error"]["code"] == "ntlm_disabled", r.text
    r = await infra.put(url, json={"credentials": {"username": USER, "password": PW}})
    assert r.status_code == 200, r.text
    _no_secret(r.json())
    new_key = secrets.token_urlsafe(48)
    async with rt.engine.connect() as conn:
        await conn.run_sync(lambda c: rekey.rekey_all(c, rt.secret_key, new_key))
        node = (
            await conn.execute(text("SELECT id, data FROM node_credentials WHERE kind = 'db'"))
        ).one()
        prof = (
            await conn.execute(
                text("SELECT data FROM connection_profiles WHERE id = :i"), {"i": p["id"]}
            )
        ).scalar_one()
        await conn.rollback()
    plain, bad = secretbox.open_with(new_key, node.data, cr.DB_FIELDS, cr.node_owner(node.id))
    assert not bad and plain["password"] == PW
    plain, bad = secretbox.open_with(new_key, prof, cr.DB_FIELDS, cr.profile_owner(p["id"]))
    assert not bad and plain["password"] == PW


@requires_db
async def test_gated_on_infra_applications(rt: Any, admin: httpx.AsyncClient) -> None:
    rt.features.values["infra_servers"] = True  # another area ON is not enough
    try:
        d = await make_device(admin, name="sql-gate")
        creds = {"username": USER, "password": PW}
        for method, url, body in (
            ("PUT", f"/api/devices/{d['id']}/node-credentials/db", {"credentials": creds}),
            ("POST", "/api/connection-profiles", {"kind": "db", "name": "D",
                                                  "credentials": creds}),
            ("POST", "/api/connection-profiles/test", {"kind": "db", "host": "192.0.2.1",
                                                       "credentials": creds}),
        ):  # fmt: skip
            r = await admin.request(method, url, json=body)
            assert r.status_code == 409, r.text
            assert r.json()["error"]["details"] == [{"feature": "infra_applications"}]
    finally:
        rt.features.values.pop("infra_servers", None)


# ---------------------------------------------------------------- settings (§ IT.10.11)
LIMITS_CONTRACT = {  # key: (default, minimum, maximum)
    "infra_sql_statement_timeout_s": (30, 1, 600),
    "infra_sql_lock_timeout_ms": (5000, 0, 60_000),
    "infra_sql_privilege_check_interval_s": (86_400, 3600, 604_800),
    "infra_sql_privilege_db_batch": (100, 1, 10_000),
    "infra_sql_browser_timeout_ms": (2000, 100, 30_000),
    "infra_sql_backup_full_warning_h": (168, 1, 8760),
    "infra_sql_backup_full_down_h": (336, 1, 8760),
    "infra_sql_backup_log_warning_h": (4, 1, 8760),
    "infra_sql_backup_log_down_h": (24, 1, 8760),
    "infra_sql_database_sensor_max": (500, 1, 100_000),
}
FLAGS_CONTRACT = {"infra_sql_block_excess_privileges": True, "infra_sql_ag_device_auto": False}
OTHER_CONTRACT = {
    "infra_sql_backup_skip_databases": ["model", "tempdb"],
    "infra_sql_job_failed_status": "warning",
    "infra_sql_privilege_skip_dbs": "",  # owner item 40
}


def test_settings_registry_matches_the_contract() -> None:
    from netmon.services import settings as s

    assert s.SQL_LIMITS == LIMITS_CONTRACT
    assert s.SQL_FLAGS == FLAGS_CONTRACT
    assert s.SQL_OTHER == OTHER_CONTRACT
    assert set(s.SQL_REASONS) == set(LIMITS_CONTRACT) | set(FLAGS_CONTRACT) | set(OTHER_CONTRACT)
    assert all(20 < len(r) <= 160 for r in s.SQL_REASONS.values())
    for other in (s.INFRA_LIMITS, s.VSPHERE_LIMITS, s.STORAGE_LIMITS, s.SERVERS_LIMITS):
        assert not set(other) & set(LIMITS_CONTRACT)
    assert not set(s.ADAPTIVE_KEYS) & set(LIMITS_CONTRACT)


@requires_db
async def test_settings_defaults(admin: httpx.AsyncClient) -> None:
    got = (await admin.get("/api/settings")).json()
    for key, (default, _lo, _hi) in LIMITS_CONTRACT.items():
        assert got[key] == default, key
    for key, default in FLAGS_CONTRACT.items():
        assert got[key] is default, key
    for key, default in OTHER_CONTRACT.items():
        assert got[key] == default, key


@requires_db
@pytest.mark.parametrize("key", sorted(LIMITS_CONTRACT))
async def test_settings_limit_ranges(admin: httpx.AsyncClient, key: str) -> None:
    default, lo, hi = LIMITS_CONTRACT[key]
    # keep each down age >= its warning age while one side moves to its bounds
    from netmon.services.settings import SQL_BACKUP_PAIRS

    pair = {d: (w, 1) for w, d in SQL_BACKUP_PAIRS} | {w: (d, hi) for w, d in SQL_BACKUP_PAIRS}
    try:
        for good in (lo, hi):
            extra = {pair[key][0]: pair[key][1]} if key in pair else {}
            r = await admin.put("/api/settings", json={key: good, **extra})
            assert r.status_code == 200, (key, good, r.text)
        for bad in (lo - 1, hi + 1, "5", True, 1.5):
            r = await admin.put("/api/settings", json={key: bad})
            assert r.status_code == 422, (key, bad, r.text)
            assert r.json()["error"]["details"][0]["loc"][:2] == ["body", key]
        r = await admin.put("/api/settings", json={key: None})  # null keeps
        assert r.status_code == 200 and r.json()[key] == hi
    finally:
        await admin.put("/api/settings", json={k: v[0] for k, v in LIMITS_CONTRACT.items()})


@requires_db
@pytest.mark.parametrize("key", sorted(FLAGS_CONTRACT))
async def test_settings_flags_strict(admin: httpx.AsyncClient, key: str) -> None:
    for bad in (1, 0, "true"):
        assert (await admin.put("/api/settings", json={key: bad})).status_code == 422
    flipped = not FLAGS_CONTRACT[key]
    r = await admin.put("/api/settings", json={key: flipped})
    assert r.status_code == 200 and r.json()[key] is flipped
    await admin.put("/api/settings", json={key: FLAGS_CONTRACT[key]})


@requires_db
async def test_settings_other_values(admin: httpx.AsyncClient) -> None:
    key = "infra_sql_backup_skip_databases"
    try:
        r = await admin.put("/api/settings", json={key: [" model", "tempdb", "TEMPDB", "Scratch"]})
        assert r.status_code == 200 and r.json()[key] == ["model", "tempdb", "Scratch"], r.text
        r = await admin.put("/api/settings", json={key: []})
        assert r.status_code == 200 and r.json()[key] == []
        for bad in (["x"] * 101, [""], ["a" * 129], "model", [1], ["a\nb"]):
            r = await admin.put("/api/settings", json={key: bad})
            assert r.status_code == 422, (bad, r.text)
            assert r.json()["error"]["details"][0]["loc"][:2] == ["body", key]
        st = "infra_sql_job_failed_status"
        r = await admin.put("/api/settings", json={st: "down"})
        assert r.status_code == 200 and r.json()[st] == "down"
        for bad in ("critical", "", 1, True):
            assert (await admin.put("/api/settings", json={st: bad})).status_code == 422, bad
    finally:
        await admin.put("/api/settings", json=OTHER_CONTRACT)


@requires_db
async def test_settings_backup_pairs(admin: httpx.AsyncClient) -> None:
    from netmon.services import settings as s_

    try:
        for warn, down in s_.SQL_BACKUP_PAIRS:
            r = await admin.put("/api/settings", json={warn: 50, down: 49})
            assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
                "body",
                down,
            ], r.text
            # against the stored value of the key not in the request; the loc is the down key
            assert (await admin.put("/api/settings", json={warn: 30, down: 40})).status_code == 200
            r = await admin.put("/api/settings", json={warn: 41})
            assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
                "body",
                down,
            ]
            r = await admin.put("/api/settings", json={down: 29})
            assert r.status_code == 422
            assert (await admin.put("/api/settings", json={down: 30})).status_code == 200  # equal
            got = (await admin.get("/api/settings")).json()
            assert (got[warn], got[down]) == (30, 30)  # nothing applied by the refusals
    finally:
        await admin.put("/api/settings", json={k: v[0] for k, v in LIMITS_CONTRACT.items()})


@requires_db
async def test_settings_reach_the_exec_ctx(rt: Any, admin: httpx.AsyncClient) -> None:
    """The SQL session limits reach the collector's `ExecCtx` after a settings change (no
    restart), and the bind preview's `ExecCtx` reads them too."""
    from netmon.api import bindings as api_bindings
    from netmon.infra.collector.runtime import SQL_CTX_KEYS, InfraCollector

    vals = {
        "infra_sql_statement_timeout_s": 45,
        "infra_sql_lock_timeout_ms": 0,
        "infra_sql_browser_timeout_ms": 700,
        "infra_sql_privilege_db_batch": 7,
        "infra_sql_privilege_skip_dbs": "^WSS_",  # owner item 40
    }
    assert set(SQL_CTX_KEYS.values()) == set(vals)
    c = InfraCollector(rt, clock=lambda: 1000.0)
    try:
        await c.load_settings()
        before = c.exec_ctx()
        assert (before.sql_statement_timeout_s, before.sql_lock_timeout_ms) == (30, 5000)
        r = await admin.put("/api/settings", json=vals)
        assert r.status_code == 200, r.text
        await c.load_settings()
        ctx = c.exec_ctx()
        for field, key in SQL_CTX_KEYS.items():
            assert getattr(ctx, field) == vals[key], field
        async with rt.sessionmaker() as s:
            pctx = await api_bindings._exec_ctx(s)  # noqa: SLF001
        for field, key in SQL_CTX_KEYS.items():
            assert getattr(pctx, field) == vals[key], field
    finally:
        await c.end()
        await admin.put(
            "/api/settings",
            json={
                k: LIMITS_CONTRACT[k][0] if k in LIMITS_CONTRACT else OTHER_CONTRACT[k]
                for k in vals
            },
        )


# ---------------------------------------------------------------- NTLM (network lead a / b)
@requires_db
async def test_ntlm_disabled_names_the_setting(rt: Any, infra: httpx.AsyncClient) -> None:
    """(b) the 422 names the setting and where to turn it on (en / he), `loc` at `auth`; the
    same for `winrm` (network lead: no credential that is certain to fail at connect is saved)."""
    for kind, feature in (("db", None), ("winrm", "infra_servers")):
        if feature:
            rt.features.values[feature] = True
        try:
            r = await infra.post(
                "/api/connection-profiles",
                json={"kind": kind, "name": f"N-{kind}", "credentials": {
                    "auth": "ntlm", "username": USER, "password": PW}},
            )  # fmt: skip
        finally:
            if feature:
                rt.features.values.pop(feature, None)
        assert r.status_code == 422, (kind, r.text)
        err = r.json()["error"]
        assert err["code"] == "ntlm_disabled" and "infra_ntlm_allowed" in err["message"]
        d = err["details"][0]
        assert d["loc"] == ["body", "credentials", "auth"] and d["setting"] == "infra_ntlm_allowed"
        assert "Protections" in d["message_l10n"]["en"] and "Allow NTLM" in d["message_l10n"]["en"]
        assert "הגנות" in d["message_l10n"]["he"] and "אפשר NTLM" in d["message_l10n"]["he"]
        assert PW not in r.text


@requires_db
async def test_ntlm_saved_while_allowed_is_kept_and_refused_visibly(
    rt: Any, infra: httpx.AsyncClient
) -> None:
    """(a) the check is at save only: a db / winrm credential saved with NTLM while it was
    allowed stays stored and unchanged after the protection goes OFF. Collection while OFF is
    refused at connect with the named reason `ntlm_disabled` (never a silent stop): the db and
    WinRM auth layers refuse before anything is sent, and the collection state shows it."""
    from netmon.infra.collector import writer as fw
    from netmon.infra.collector.interface import CollectError, CollectResult
    from netmon.infra.sql import auth as sql_auth
    from netmon.infra.sql.client import SqlError
    from netmon.infra.winrm import auth as winrm_auth

    rt.features.values["infra_servers"] = True
    d = await make_device(infra, name="sqlntlm", host="192.0.2.60")
    url = f"/api/devices/{d['id']}/node-credentials"
    creds = {"auth": "ntlm", "username": USER, "password": PW}
    try:
        assert (
            await infra.put("/api/settings", json={"infra_ntlm_allowed": True})
        ).status_code == 200
        for kind in ("db", "winrm"):
            r = await infra.put(f"{url}/{kind}", json={"credentials": creds})
            assert r.status_code == 200, (kind, r.text)
        assert (
            await infra.put("/api/settings", json={"infra_ntlm_allowed": False})
        ).status_code == 200
        items = {i["kind"]: i for i in (await infra.get(url)).json()["items"]}
        for kind in ("db", "winrm"):
            c = items[kind]["credentials"]
            assert items[kind]["mode"] == "manual" and c["auth"] == "ntlm" and c["password_set"]
        # poll time while OFF: refused with the named reason, nothing sent
        with pytest.raises(SqlError) as e:
            sql_auth.plugin("sql1.corp.test", creds, port=1433, ntlm_allowed=False)
        assert e.value.reason == "ntlm_disabled" and "infra_ntlm_allowed" in str(e.value)
        with pytest.raises(winrm_auth.AuthRefused) as w:
            winrm_auth.plan(dict(creds), "srv1.corp.test", winrm_auth.Policy(ntlm_allowed=False))
        assert w.value.reason == "ntlm_disabled" and "infra_ntlm_allowed" in str(w.value)
        # the collection state carries the reason (the device's status, not a silent stop)
        at = "2026-12-04T10:00:00Z"
        res = CollectResult(
            "j", "db", d["id"], at, at, "failed",
            error=CollectError("login", "ntlm_disabled", str(e.value)),
        )  # fmt: skip
        await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])
        await rt.drain()
        async with rt.sessionmaker() as s:
            st = (
                await s.execute(
                    text(
                        "SELECT state, error_class, error FROM infra_collection_state "
                        "WHERE device_id = :d AND source = 'db'"
                    ),
                    {"d": d["id"]},
                )
            ).one()
        assert st.state == "failed" and st.error_class == "ntlm_disabled"
        assert "infra_ntlm_allowed" in st.error
    finally:
        rt.features.values.pop("infra_servers", None)
        await infra.put("/api/settings", json={"infra_ntlm_allowed": False})
