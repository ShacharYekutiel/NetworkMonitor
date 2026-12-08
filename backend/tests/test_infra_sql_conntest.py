"""[infra-S5] S5-04 the `db` connection test (api.md § [infra-S5]; architecture § IT.10.3 /
IT.10.4 / IT.10.7) against the TDS stub: the steps resolve → connect → tls → login → about →
privileges, the `SqlAbout` facts, the privilege report, the 502 details per failing step with
its reason and the server's certificate fingerprint (so it can be pinned) — and through the API:
NL-1 (the stored secret goes only to the device that uses it; a typed host or a changed port is
refused with **no packet** in the stub's log), NL-2 (blocked host refused before any packet;
the address tried), nothing stored by a test."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from netmon.infra.sql import conntest
from netmon.infra.sql import privileges as P
from netmon.infra.sql import session as S
from netmon.util import egress
from tests.conftest import make_device, requires_db

COLUMNS = {
    "about": ["product_version", "product_level", "edition", "engine_edition", "instance_name",
              "machine_name", "is_clustered", "is_hadr_enabled"],
    "host": ["host_platform"],
    "server_roles": ["role", "is_member"],
    "server_permissions": ["permission_name"],
    "privilege_databases": ["name"],
    "db_roles": ["database_name", *P.DB_ROLES],
    "db_permissions": ["database_name", "permission_name"],
    "agent_roles": ["database_name", *P.AGENT_ROLES],
}  # fmt: skip


def sql_stub(factory: Any, version: str = "2022", **kw: Any) -> Any:
    """A stub serving the connection test's own statements (our column names)."""
    stub = factory(version, **kw)
    stub.add_statement("about", conntest.ABOUT, COLUMNS["about"])
    stub.add_statement("host", conntest.HOST, COLUMNS["host"])
    register_privileges(stub)
    return stub


def register_privileges(stub: Any) -> None:
    """The excess-rights reads in the stub's catalog (it answers the per-database ones for the
    database our `USE` selected)."""
    for qid in P.STATEMENTS:
        stub.add_statement(qid, P.STATEMENTS[qid], COLUMNS[qid])


def secret(stub: Any, **kw: Any) -> dict[str, Any]:
    return {
        "auth": "sql", "username": stub.username, "password": stub.password, "port": stub.port,
        "instance": None, "use_browser": False, "encrypt": "mandatory", "verify_tls": False,
        "pinned_sha256": stub.cert_sha256, "ca_pem": None, **kw,
    }  # fmt: skip


@pytest.fixture
def loopback() -> Iterator[None]:
    egress.override_loopback(True)
    yield
    egress.override_loopback(None)


# ------------------------------------------------------------------ the collector function
async def test_ok_steps_about_privileges(loopback: None, tds_sim_factory: Any) -> None:
    stub = sql_stub(tds_sim_factory, "2017")
    ok, out = await conntest.run(stub.host, secret(stub), S.SqlLimits())
    assert ok, out
    assert [s["step"] for s in out["steps"]] == list(conntest.STEPS)
    assert all(s["ok"] for s in out["steps"])
    assert out["about"]["product_version"].startswith("14.")
    assert out["about"]["host_os"] in ("Windows", "Linux")
    assert out["about"]["encryption"] == "mandatory" and out["about"]["clustered"] is False
    assert (out["kind"], out["port"], out["address_tried"]) == ("db", stub.port, 1)
    assert out["certificate_sha256"] == stub.cert_sha256
    assert out["privileges"]["state"] == "read_only" and out["privileges"]["blocking"] is False
    assert stub.violations == []
    assert stub.password not in repr(out)


async def test_about_before_2017_is_windows(loopback: None, tds_sim_factory: Any) -> None:
    stub = sql_stub(tds_sim_factory, "2016")  # sys.dm_os_host_info is 2017+
    ok, out = await conntest.run(stub.host, secret(stub), S.SqlLimits())
    assert ok and out["about"]["host_os"] == "Windows"


async def test_sysadmin_blocks_with_protection(loopback: None, tds_sim_factory: Any) -> None:
    stub = sql_stub(tds_sim_factory, profile="sysadmin")
    ok, out = await conntest.run(stub.host, secret(stub), S.SqlLimits(), protection_on=True)
    assert ok and out["privileges"]["state"] == "excess" and out["privileges"]["blocking"]
    ok, out = await conntest.run(stub.host, secret(stub), S.SqlLimits(), protection_on=False)
    assert ok and out["privileges"]["blocking"] is False


# owner item 58, decided b (2026-12-06): a login in one of msdb's SQL Agent roles gets the
# information note `agent_own_jobs` in the connection test's privilege report (never an excess
# entry, never blocking); without such a role, or when the read is refused, no note.
NO_AGENT = dict.fromkeys(P.AGENT_ROLES, 0)


@pytest.mark.parametrize(
    ("agent", "note"),
    [
        ({**NO_AGENT, "SQLAgentUserRole": 1}, True),
        ({**NO_AGENT, "SQLAgentReaderRole": 1}, True),
        ({**NO_AGENT, "SQLAgentOperatorRole": 1}, True),
        (NO_AGENT, False),
        (None, False),  # the read refused: says nothing
    ],
)
async def test_agent_role_note_in_the_test_result(
    loopback: None, tds_sim_factory: Any, agent: dict[str, int] | None, note: bool
) -> None:
    stub = sql_stub(tds_sim_factory)
    stub.tables["agent_roles"] = (
        {"error": (229, 14, "The SELECT permission was denied on the object.")}
        if agent is None
        else [{"database_name": "msdb", **agent}]
    )
    ok, out = await conntest.run(stub.host, secret(stub), S.SqlLimits())
    assert ok, out
    rep = out["privileges"]
    assert (P.NOTE_AGENT_JOBS in rep["notes"]) is note, rep["notes"]
    # information only: the report stays read-only, nothing in excess, never blocking
    assert rep["state"] == "read_only" and rep["excess"] == [] and rep["blocking"] is False
    assert "agent_roles" in stub.catalog_query_ids()
    assert stub.violations == []
    assert stub.password not in repr(out)


@pytest.mark.parametrize(
    ("fault", "kw", "step", "reason"),
    [
        (None, {"pinned_sha256": "ab" * 32}, "tls", "tls"),
        (("encrypt_not_sup",), {}, "tls", "encryption_required"),
        (("login_failed",), {}, "login", "login_failed"),
        (None, {"encrypt": "strict"}, "tls", "strict_not_supported"),
        (None, {"auth": "ntlm"}, "login", "ntlm_disabled"),
    ],
)
async def test_failures(
    loopback: None, tds_sim_factory: Any, fault: Any, kw: dict[str, Any], step: str, reason: str
) -> None:
    stub = sql_stub(tds_sim_factory)
    if fault:
        stub.set_fault(*fault)
    ok, out = await conntest.run(stub.host, secret(stub, **kw), S.SqlLimits())
    assert not ok
    assert (out["step"], out["reason"]) == (step, reason)
    assert set(out["message_l10n"]) == {"en", "he"}
    done = [s["step"] for s in out["steps"]]
    assert done == list(conntest.STEPS)
    failed = [s["step"] for s in out["steps"] if not s["ok"] and s["detail"] != "not run"]
    assert failed == [step]
    if reason == "tls":  # the server's certificate is shown, so it can be pinned
        assert out["certificate_sha256"] == stub.cert_sha256
    if step != "login" or reason == "login_failed":
        assert stub.login7_with_password() == (1 if reason == "login_failed" else 0)
    assert stub.password not in repr(out)


async def test_blocked_host_no_packet(tds_sim_factory: Any) -> None:
    stub = sql_stub(tds_sim_factory)
    egress.override_loopback(False)
    try:
        ok, out = await conntest.run(stub.host, secret(stub), S.SqlLimits())
    finally:
        egress.override_loopback(None)
    assert not ok and (out["step"], out["reason"]) == ("connect", "refused")
    assert stub.entries() == []


def test_reason_texts() -> None:
    for r, t in conntest.REASONS.items():
        assert set(t) == {"en", "he"} and all(t.values()), r
    contract = {"encryption_required", "tls", "login_failed", "kdc_required_with_sso",
                "ntlm_disabled", "browser_no_answer", "instance_not_found", "refused",
                "unreachable", "timeout", "not_installed"}  # fmt: skip
    assert contract <= set(conntest.REASONS)


# ------------------------------------------------------------------ through the API (NL-1)
@pytest.fixture
async def apps(rt: Any, admin: httpx.AsyncClient) -> Any:
    rt.features.values["infra_applications"] = True
    egress.override_loopback(True)
    try:
        yield admin
    finally:
        egress.override_loopback(None)
        rt.features.values.pop("infra_applications", None)


def _cred(stub: Any) -> dict[str, Any]:
    return {"username": stub.username, "password": stub.password, "port": stub.port,
            "verify_tls": False, "pinned_sha256": stub.cert_sha256}  # fmt: skip


@requires_db
async def test_api_device_test_uses_the_stored_secret(
    apps: httpx.AsyncClient, tds_sim_factory: Any
) -> None:
    c = apps
    stub = sql_stub(tds_sim_factory)
    d = await make_device(c, name="sql-ct", host=stub.host)
    r = await c.put(
        f"/api/devices/{d['id']}/node-credentials/db", json={"credentials": _cred(stub)}
    )
    assert r.status_code == 200, r.text
    before = (await c.get(f"/api/devices/{d['id']}/node-credentials/db")).json()
    r = await c.post("/api/connection-profiles/test", json={"kind": "db", "device_id": d["id"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["kind"] == "db"
    assert body["privileges"]["state"] == "read_only"
    assert set(body["privileges"]) >= {"state", "method", "excess", "digest", "blocking", "notes"}
    # owner item 58: the sim's login holds SQLAgentReaderRole, as the setup guide grants it
    assert P.NOTE_AGENT_JOBS in body["privileges"]["notes"]
    assert body["privileges"]["blocking"] is False
    assert stub.login7_with_password() == 1
    assert stub.password not in r.text
    # nothing stored: the credential is unchanged (no pin taken, nothing accepted)
    after = (await c.get(f"/api/devices/{d['id']}/node-credentials/db")).json()
    assert after == before
    # NL-1: a changed port / a typed host → 422, and no packet at all
    stub.wait_for("close")  # the stub logs the test's connection close after the answer
    n = len(stub.entries())
    r = await c.post(
        "/api/connection-profiles/test",
        json={"kind": "db", "device_id": d["id"], "port": stub.port + 1},
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required", r.text
    r = await c.post(
        "/api/connection-profiles/test",
        json={"kind": "db", "host": stub.host, "credentials": {"username": stub.username}},
    )
    assert r.status_code == 422, r.text
    assert len(stub.entries()) == n
    # a typed host with the password typed: tested with exactly those values
    r = await c.post(
        "/api/connection-profiles/test",
        json={"kind": "db", "host": stub.host, "credentials": _cred(stub)},
    )
    assert r.status_code == 200, r.text


@requires_db
async def test_api_db_test_localises_the_sql_entries(
    apps: httpx.AsyncClient, tds_sim_factory: Any
) -> None:
    """The `db` connection test answers SQL Server's own entry texts (`infra.sql.store`), not the
    ONTAP / WinRM table: every excess entry has its `privilege_l10n` with Hebrew."""
    c = apps
    stub = sql_stub(tds_sim_factory, profile="sysadmin")
    r = await c.post(
        "/api/connection-profiles/test",
        json={"kind": "db", "host": stub.host, "credentials": _cred(stub)},
    )
    assert r.status_code == 200, r.text
    rep = r.json()["privileges"]
    assert rep["state"] == "excess" and rep["excess"], rep
    for e in rep["excess"]:
        l10n = e.get("privilege_l10n")
        assert l10n and l10n["en"] and l10n["he"] and l10n["he"] != l10n["en"], e
    assert stub.password not in r.text


@requires_db
async def test_api_failure_is_502_db_error(apps: httpx.AsyncClient, tds_sim_factory: Any) -> None:
    stub = sql_stub(tds_sim_factory)
    stub.set_fault("login_failed")
    r = await apps.post(
        "/api/connection-profiles/test",
        json={"kind": "db", "host": stub.host, "credentials": _cred(stub)},
    )
    assert r.status_code == 502, r.text
    err = r.json()["error"]
    assert err["code"] == "db_error"
    d = err["details"][0]
    assert (d["step"], d["reason"]) == ("login", "login_failed")
    assert set(d) == {"step", "steps", "certificate_sha256", "reason", "message_l10n", "kerberos"}
    assert d["kerberos"] is None  # [infra-owner §8] a SQL login: no Kerberos failure
    assert stub.password not in r.text
