"""[infra-S5] owner item 40 provisional default (docs/dev/infra-pending-owner.md): the setting
`infra_sql_privilege_skip_dbs`, an RE2 name rule (empty by default = every database checked, as
before) of databases the SQL rights check does not enter (no `USE`, no statement in them, e.g.
SharePoint's). The report notes only how many were skipped, never their names.

- pure: the empty rule changes nothing; a rule skips the matching names (case-insensitive,
  searched); a rule RE2 cannot compile skips none;
- `PUT /api/settings`: an RE2 rule is stored and read back; lookaround / too long → 422;
- against the TDS stub holding a SharePoint farm's databases: the empty rule still enters them
  (today's behaviour), SharePoint's names as the rule enter none of them (and with model /
  tempdb added, the check stays in master / msdb, as the stub's SharePoint instance demands)."""

from __future__ import annotations

import dataclasses
from typing import Any

import httpx

from netmon.infra.collector.interface import DeviceRef
from netmon.infra.sql import privileges as P
from netmon.util import egress
from tests.conftest import requires_db
from tests.conftest_sharepoint import sharepoint_tds
from tests.conftest_tds import mssql_catalog

# SharePoint's database names (configuration, central administration and content, service
# applications), as an admin would write the rule
SP_RULE = (
    r"^(SharePoint_|WSS_|SP_|Search_Service_Application_|Managed Metadata Service_|"
    r"Secure_Store_Service_DB_|AppMng_Service_DB_|Bdc_Service_DB_|StateService_|"
    r"User Profile Service Application_)"
)
# the stub's SharePoint instance allows statements in master / msdb only: model and tempdb too
SP_INSTANCE_RULE = SP_RULE + r"|^(model|tempdb)$"


def test_skip_rule_pure() -> None:
    dbs = ["master", "msdb", "SharePoint_Config", "wss_content_a", "Sales"]
    assert P.skip_databases(dbs, "") == (dbs, 0)
    assert P.skip_databases(dbs, None) == (dbs, 0)
    assert P.skip_databases(dbs, SP_RULE) == (["master", "msdb", "Sales"], 2)  # case-insensitive
    assert P.skip_databases(dbs, "content") == (
        ["master", "msdb", "SharePoint_Config", "Sales"],
        1,
    )  # searched, not anchored
    assert P.skip_databases(dbs, "(?=x)") == (dbs, 0)  # not RE2: refused at save, skips none


def test_report_notes_a_count_only() -> None:
    rep = P.report([], ["databases_skipped: 3"])
    assert rep["notes"] == ["databases_skipped: 3"] and rep["state"] == "read_only"


@requires_db
async def test_setting_put_and_validation(admin: httpx.AsyncClient) -> None:
    assert (await admin.get("/api/settings")).json()["infra_sql_privilege_skip_dbs"] == ""
    try:
        r = await admin.put("/api/settings", json={"infra_sql_privilege_skip_dbs": SP_RULE})
        assert r.status_code == 200, r.text
        assert (await admin.get("/api/settings")).json()["infra_sql_privilege_skip_dbs"] == SP_RULE
        for bad in ("(?=SharePoint)", "x" * 201):
            r = await admin.put("/api/settings", json={"infra_sql_privilege_skip_dbs": bad})
            assert r.status_code == 422, (bad, r.text)
        assert (await admin.get("/api/settings")).json()["infra_sql_privilege_skip_dbs"] == SP_RULE
    finally:
        await admin.put("/api/settings", json={"infra_sql_privilege_skip_dbs": ""})


async def _session(stub: Any, rule: str) -> Any:
    from netmon.infra.sql import session as S

    s = S.SqlSession()
    await s.open(
        DeviceRef(1, "sql", stub.host),
        {"auth": "sql", "username": stub.username, "password": stub.password, "port": stub.port,
         "encrypt": "mandatory", "verify_tls": False, "pinned_sha256": stub.cert_sha256},
    )  # fmt: skip
    s.limits = dataclasses.replace(s.limits, privilege_skip_dbs=rule)
    return s


async def _check(tds_sim_factory: Any, rule: str) -> tuple[dict[str, Any], Any]:
    stub = tds_sim_factory(capture=sharepoint_tds("se"))
    mssql_catalog(stub)
    egress.override_loopback(True)
    try:
        rep = await P.check(await _session(stub, rule))
    finally:
        egress.override_loopback(None)
    return rep, stub


async def test_empty_rule_enters_every_database(tds_sim_factory: Any) -> None:
    rep, stub = await _check(tds_sim_factory, "")
    assert rep["state"] == "read_only"
    assert not any(n.startswith("databases_skipped") for n in rep["notes"])
    assert stub.violations  # today's behaviour: the SharePoint databases are entered


async def test_sharepoint_rule_enters_none_of_them(tds_sim_factory: Any) -> None:
    rep, stub = await _check(tds_sim_factory, SP_RULE)
    assert rep["state"] == "read_only"
    # no SharePoint database entered; model / tempdb (not SharePoint's) still are
    assert {v["database"] for v in stub.violations} == {"model", "tempdb"}
    rep, stub = await _check(tds_sim_factory, SP_INSTANCE_RULE)
    assert rep["state"] == "read_only"
    assert stub.violations == [], sorted({v["database"] for v in stub.violations})
    skipped = [n for n in rep["notes"] if n.startswith("databases_skipped: ")]
    assert len(skipped) == 1 and int(skipped[0].split(": ", 1)[1]) > 0
    assert not any("SharePoint" in n or "WSS_" in n for n in rep["notes"])  # a count only
