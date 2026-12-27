"""[infra-S5] the product against a REAL SQL Server (marker ``mssql``; the mssql-nightly workflow,
Developer containers 2017 / 2019 / 2022 / 2025; skipped everywhere else, tests/conftest_mssql.py).

The whole product path once per version: a ``db`` credential (SQL login ``sa`` of the run, TLS
verified with the run's test CA by the product's own checks) → the ``mssql_instance`` dry run
(every shipped statement of the version's variant answers ``ok``; the version, edition, topology and
the login's rights as the server reports them — ``sa`` is ``sysadmin``, so ``excess``) → the bind
with the risk accepted → one collection → the sensors and the ``SqlSource`` → a capture of the
binding (the real answers, sanitised). This is the per-version evidence that the shipped catalog
runs on real servers (every query in architecture § IT.10.8 is **unverified** until it does).

Nothing but version facts and query statuses is printed; the password is read from its file and
appears in no answer, log record or stored text.
"""

# ruff: noqa: E501, F401, F811  (fixtures imported by name)
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from netmon.util import egress
from tests import h1_cards as h1
from tests.conftest import make_device, requires_db
from tests.conftest_mssql import MssqlServer
from tests.test_infra_windows_e2e import (
    SecretGuard,
    WinLab,
    assert_no_secret,
    bind,
    collection,
    guard,
    lab,
    sensors,
)  # noqa: F401

pytestmark = [pytest.mark.mssql, requires_db]
TPL = "mssql_instance"
MAJOR_VERSION = {"14": "2017", "15": "2019", "16": "2022", "17": "2025"}


@pytest.fixture
def loopback() -> Iterator[None]:
    egress.override_loopback(True)  # the nightly server listens on the runner's loopback
    try:
        yield
    finally:
        egress.override_loopback(None)


def db_cred(srv: MssqlServer) -> dict[str, Any]:
    return {
        "auth": "sql",
        "username": srv.admin_user,
        "password": srv.password(),
        "port": srv.port,
        "encrypt": "mandatory",
        "verify_tls": True,
        "ca_pem": Path(srv.ca_file).read_text(encoding="ascii"),
    }


async def test_bind_and_collect_on_the_real_server(
    rt: Runtime,
    admin: httpx.AsyncClient,
    lab: WinLab,
    guard: SecretGuard,
    loopback: None,
    mssql_server: MssqlServer,
) -> None:
    srv = mssql_server
    answers: list[str] = []
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    r = await admin.put("/api/settings", json={"feature_infra_applications_enabled": True})
    assert r.status_code == 200, r.text
    rt.features.values["infra_applications"] = True
    try:
        d = await make_device(admin, name="mssql-nightly", host=srv.host, infra_kind="server")
        dev = int(d["id"])
        r = await admin.put(
            f"/api/devices/{dev}/node-credentials/db", json={"credentials": db_cred(srv)}
        )
        assert r.status_code == 200, r.text
        answers.append(r.text)

        # the dry run: every shipped statement of this version answers
        p = await bind(admin, dev, TPL, dry_run=True)
        answers.append(json.dumps(p, default=str))
        statuses = {x["id"]: x["status"] for x in p["queries"]}
        print(f"SQL Server {p['detected_version']} ({p['sql']['about']['edition']}): {statuses}")
        bad = {q: s for q, s in statuses.items() if s not in ("ok", "not_present")}
        assert bad == {}, {x["id"]: x.get("message") for x in p["queries"] if x["id"] in bad}
        for q in ("about", "databases", "blocking", "long_tx", "perf", "services"):
            assert statuses.get(q) == "ok", (q, statuses)
        if srv.major:
            assert p["detected_version"].startswith(srv.major + "."), p["detected_version"]
            assert p["version_status"] == "supported", (p["version_status"], p["support"])
        sql = p["sql"]
        assert sql["about_error"] is None and sql["about"]["encryption"] == "mandatory"
        assert (
            sql["about"]["engine_edition"] == 3 and "developer" in sql["about"]["edition"].lower()
        )
        assert sql["topology"] == "standalone"
        assert sql["about"]["host_os"] == "Linux"  # the Linux containers (sys.dm_os_host_info)
        # the excess-rights check on a real sysadmin login
        pv = sql["privileges"]
        assert pv["state"] == "excess" and pv["digest"], pv
        assert any("sysadmin" in e["privilege"] for e in pv["excess"]), pv["excess"]
        assert sql["counts"]["databases"]["rows"] >= 4  # master, tempdb, model, msdb

        # bind with the risk accepted, one collection
        b = await bind(admin, dev, TPL, sql={"accept_risk_digest": pv["digest"]})
        bid = int(b["id"])
        await lab.cycle(2)
        st = await collection(rt, dev, "db")
        assert st is not None and st.state == "ok", (
            (st.state, st.error_step, st.error_class) if st else None
        )
        s = await sensors(rt, dev)
        assert s["SQL Server instance"].status == "up"
        assert s["SQL Server performance"].ch.get("page_life_expectancy") is not None
        dbs = {n for n in s if n.startswith("Database ") and n != "Database collection"}
        assert {"Database master", "Database msdb"} <= dbs, dbs
        assert s["Databases not online"].status == "up"
        r = await h1.get(rt, f"/api/infra/sql/{bid}")
        assert r.status_code == 200, r.text
        answers.append(r.text)
        src = r.json()
        assert src["risk"]["accepted"] is True and src["collection"]["state"] == "ok"
        assert src["about"]["product_version"] == p["detected_version"]
        print("sensors:", {n: v.status for n, v in sorted(s.items())})

        # the capture of the real answers: sanitised, statements by query id only
        from netmon.infra.harness import capture as cap

        doc = await cap.capture_binding(rt.sessionmaker, bid, today="2026-12-04")
        text = json.dumps(doc)
        assert doc["source"] == "db" and doc["release"] == p["detected_version"]
        assert {"about", "databases", "perf"} <= set(doc["tables"])
        machine = (doc["tables"]["about"]["rows"] or [{}])[0].get("machine_name")
        assert machine is None or machine.startswith("HOST-"), machine
        for frag in (srv.password(), "SELECT ", "SERVERPROPERTY", "BEGIN CERTIFICATE"):
            assert frag not in text
        print("capture:", {q: len(t["rows"]) for q, t in sorted(doc["tables"].items())})

        for a in answers:
            assert srv.password() not in a
        await assert_no_secret(rt, guard, srv.password())
    finally:
        rt.features.values.pop("infra_applications", None)
        await admin.put("/api/settings", json={"feature_infra_applications_enabled": False})
