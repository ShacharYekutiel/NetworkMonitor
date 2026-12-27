"""[infra-S5] S5-Q4 — `netmon infra-capture` of a `db` binding (`mssql_instance`; plan S5-Q4,
NL-3; backend/netmon/infra/harness/capture.py, the db part).

Each shipped `sql_query` statement runs once through the normal SQL session against the TDS stub;
the document keeps the rows per query id with the result column names (the stub's table format),
names replaced (databases → `db-n` with the system databases kept, servers / replicas / listener
→ `HOST-n`, instances → `INST-n`, jobs → `job-n`, AGs → `ag-n`, logins → `login-n`, GUIDs →
placeholders), statements named by query id only (never their text), no credential, connection
string or host. Round trip: the stub serves the file (`TdsStub(capture=...)`) and a binding on it
collects the same sensors with no statement outside the catalog.
"""

# ruff: noqa: E501, F811  (fixtures imported by name)
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from netmon.infra.harness import capture as cap
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.conftest_tds import TdsStub, mssql_catalog
from tests.test_infra_sql_e2e import NAME, TPL, apps, assert_read_only, names, sql_device, stub_for  # noqa: F401
from tests.test_infra_windows_e2e import WinLab, bind, lab, sensors  # noqa: F401

pytest.importorskip("pytds")
ORIGINAL_NAMES = (
    "qa_app",
    "qa_reports",
    "QA-SQL-01",
    "QA-SQL-02",
    "QA-AG1",
    "qa-ag1-listener",
    "qa-nightly-full",
    "qa-index-maint",
    "6f1c9a52",
    "INSTQA",
    "sql1.example.test",
    "sql-capture",
    "netmon-test",
)
STATEMENT_TEXT = ("SELECT", "SERVERPROPERTY", "sys.databases", "msdb.dbo", "FROM ")


# ------------------------------------------------------------------ the sanitiser (pure)
def _tables() -> dict[str, Any]:
    return {
        "about": {
            "columns": ["product_version", "machine_name", "instance_name", "edition"],
            "types": {},
            "rows": [
                {
                    "product_version": "16.0.4185.3",
                    "machine_name": "SQLPROD07",
                    "instance_name": "PAYROLL",
                    "edition": "Standard Edition (64-bit)",
                }
            ],
        },
        "databases": {
            "columns": ["name", "state_desc", "full_backup_at"],
            "types": {"full_backup_at": "datetime"},
            "rows": [
                {"name": "master", "state_desc": "ONLINE", "full_backup_at": "2026-11-30T10:00:00"},
                {"name": "Payroll_2026", "state_desc": "ONLINE", "full_backup_at": None},
            ],
        },
        "jobs": {
            "columns": ["job_id", "name"],
            "types": {},
            "rows": [{"job_id": "8d2a1c3e-1111-4a2b-9c3d-0123456789ab", "name": "Payroll nightly"}],
        },
        "services": {
            "columns": ["servicename", "status_desc"],
            "types": {},
            "rows": [
                {"servicename": "SQL Server (PAYROLL)", "status_desc": "Running"},
                {"servicename": "SQL Server (MSSQLSERVER)", "status_desc": "Running"},
            ],
        },
        "ag_replicas": {
            "columns": ["replica_key", "ag_name", "replica_server_name", "role_desc"],
            "types": {},
            "rows": [
                {
                    "replica_key": "AG-PAY/SQLPROD07.corp.example",
                    "ag_name": "AG-PAY",
                    "replica_server_name": "SQLPROD07.corp.example",
                    "role_desc": "PRIMARY",
                }
            ],
        },
        "mystery": {
            "columns": ["note"],
            "types": {},
            "rows": [{"note": "call Dana at extension 4411 about Payroll"}],
        },
    }


def test_sanitiser_replaces_names_keeps_system_databases_and_enums() -> None:
    doc = cap.db_document(
        _tables(),
        [],
        template={"id": TPL, "version": 1},
        today="2026-12-04",
        hosts=["sqlprod07.corp.example"],
        logins=["CORP\\svc_netmon"],
    )
    t = doc["tables"]
    text = json.dumps(doc)
    for o in (
        "SQLPROD07",
        "PAYROLL",
        "Payroll_2026",
        "Payroll nightly",
        "AG-PAY",
        "8d2a1c3e",
        "corp.example",
        "svc_netmon",
        "Dana",
    ):
        assert o.lower() not in text.lower(), o
    about = t["about"]["rows"][0]
    assert (
        about["product_version"] == "16.0.4185.3"
        and about["edition"] == "Standard Edition (64-bit)"
    )
    assert about["machine_name"] == "HOST-1" and about["instance_name"] == "INST-1"
    dbs = [r["name"] for r in t["databases"]["rows"]]
    assert dbs[0] == "master" and dbs[1] == "db-1"
    assert t["databases"]["rows"][0]["full_backup_at"] == "2026-11-30T10:00:00"
    assert t["jobs"]["rows"][0]["name"] == "job-1" and t["jobs"]["rows"][0]["job_id"].startswith(
        "00000000-"
    )
    svc = [r["servicename"] for r in t["services"]["rows"]]
    assert svc == ["SQL Server (INST-1)", "SQL Server (MSSQLSERVER)"]  # the default instance kept
    rep = t["ag_replicas"]["rows"][0]
    assert (rep["ag_name"], rep["replica_server_name"], rep["replica_key"], rep["role_desc"]) == (
        "ag-1",
        "HOST-1",
        "ag-1/HOST-1",
        "PRIMARY",
    )
    assert t["mystery"]["rows"][0]["note"].startswith(
        "[text: "
    )  # unknown text: its length class only
    assert (
        doc["source"] == "db" and doc["free_text"] == "redacted" and doc["release"] == "16.0.4185.3"
    )
    for frag in STATEMENT_TEXT[1:]:
        assert frag not in text


def test_keep_free_text_still_replaces_names() -> None:
    doc = cap.db_document(_tables(), [], template={"id": TPL}, today="2026-12-04", keep_text=True)
    note = doc["tables"]["mystery"]["rows"][0]["note"]
    assert "Dana" in note and "Payroll" not in note and doc["free_text"] == "kept"


def test_source_and_cli_help_name_sql_server(capsys: pytest.CaptureFixture[str]) -> None:
    assert cap.source_of({"queries": [{"variants": [{"kind": "sql_query"}]}]}) == "db"
    import argparse

    ap = argparse.ArgumentParser()
    cap.add_parser(ap.add_subparsers())
    with pytest.raises(SystemExit):
        ap.parse_args(["infra-capture", "--help"])
    out = capsys.readouterr().out
    assert "tds_stub.py" in out and "SQL Server" in out


# ------------------------------------------------------------------ the binding (database), round trip
@requires_db
async def test_capture_of_a_db_binding_is_sanitised_and_round_trips(
    rt: Runtime,
    apps: httpx.AsyncClient,
    lab: WinLab,
    tds_sim_factory: Any,
    names: dict[str, list[str]],
) -> None:
    admin = apps
    r = await admin.put("/api/settings", json={"feature_infra_applications_enabled": True})
    assert r.status_code == 200, r.text
    try:
        st = stub_for(tds_sim_factory, names, topology="ag_replica")
        st.tables["about"][0]["instance_name"] = "INSTQA"
        dev = await sql_device(admin, st, "sql-capture")
        b = await bind(admin, dev, TPL)
        await lab.cycle(2)
        before = await sensors(rt, dev)
        doc = await cap.capture_binding(rt.sessionmaker, int(b["id"]), today="2026-12-04")
        assert doc["source"] == "db" and doc["template"]["id"] == TPL
        assert {q["id"] for q in doc["queries"] if q["status"] == "ok"} >= {
            "about",
            "databases",
            "jobs",
            "perf",
            "ag_replicas",
        }
        text = json.dumps(doc)
        for o in (*ORIGINAL_NAMES, st.password, str(st.port), st.cert_sha256):
            assert o.lower() not in text.lower(), o
        for frag in STATEMENT_TEXT:
            assert frag not in text, frag
        dbs = {r["name"] for r in doc["tables"]["databases"]["rows"]}
        assert {"master", "msdb", "tempdb", "model"} <= dbs and {"db-1", "db-2"} <= dbs
        assert doc["tables"]["databases"]["types"].get("full_backup_at") == "datetime"
        assert_read_only(st)
        # round trip: the stub serves the file; a binding on it collects the same sensors
        st2 = tds_sim_factory("2022", server_name="sql2.example.test", capture=doc)
        mssql_catalog(st2)
        names["sql2.example.test"] = list(st2.addresses)
        dev2 = await sql_device(admin, st2, "sql-capture-2", host="sql2.example.test")
        p = await bind(admin, dev2, TPL, dry_run=True)
        assert p["detected_version"] == "16.0.4185.3"
        assert [(q["id"], q["status"]) for q in p["queries"] if q["status"] != "ok"] == []
        await bind(admin, dev2, TPL)
        await lab.cycle(2)
        after = await sensors(rt, dev2)
        assert len(after) == len(before)
        assert sorted(v.status for v in after.values()) == sorted(v.status for v in before.values())
        assert "Database db-1" in after or "Database db-2" in after
        assert st2.violations == []
        # [1.11 stage D] the area toggles are removed (1.10: "refused while the feature is
        # off"): a stored 1.10 `infra_applications` OFF no longer refuses the capture (the area
        # reads "available"); the capture stays sanitised and read-only
        r = await admin.put("/api/settings", json={"feature_infra_applications_enabled": False})
        assert r.status_code == 200, r.text
        again = await cap.capture_binding(rt.sessionmaker, int(b["id"]), today="2026-12-04")
        assert again["source"] == "db" and again["template"]["id"] == TPL
        text = json.dumps(again)
        for o in (*ORIGINAL_NAMES, st.password, str(st.port), st.cert_sha256):
            assert o.lower() not in text.lower(), o
        for frag in STATEMENT_TEXT:
            assert frag not in text, frag
        assert_read_only(st)
    finally:
        await admin.put("/api/settings", json={"feature_infra_applications_enabled": False})


def test_stub_capture_rejects_other_sources() -> None:
    with pytest.raises(ValueError, match="db binding"):
        TdsStub(capture={"source": "winrm"})
