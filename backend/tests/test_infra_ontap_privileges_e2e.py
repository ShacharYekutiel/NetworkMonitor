"""[infra-S2] S2-07 criteria that need the S2-04 reader against the ONTAP mock, end to end (bind
→ the collector's session pool → `privileges.check.maybe_check` → `ontap_privileges.check` →
`storage.sources.apply_report`):

- `admin` → the source is **blocked**: `excess` with a digest, the cluster status sensor down
  with the blocked text, mark `excess_privileges`, and the mock log shows **only** the
  privilege-check GETs (the call plan: cluster, accounts, no data query);
- `no_role_read` (the account's own security records refused) → `unknown`, the collection runs,
  mark `privileges_unknown`;
- the reader's report has the shape B2's consumer reads: PrivilegeReport fields + `notes`,
  `account: {scope, svm}`, `cluster: {name, uuid}` (both persisted on the source row)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.rest import ontap_privileges as op
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db
from tests.conftest_ontap import OntapMock

pytestmark = requires_db


@pytest.fixture
async def storage(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_storage"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_storage", None)


async def _bind(
    admin: httpx.AsyncClient, mock: OntapMock, name: str, profile: str
) -> dict[str, int]:
    d = await make_device(admin, name=name, host=mock.host, infra_kind="service")
    cred = {
        "username": mock.username(profile),
        "password": mock.password,
        "port": mock.port,
        "verify_tls": True,
        "ca_pem": mock.ca_pem,
    }
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/storage_api", json={"credentials": cred}
    )
    assert r.status_code == 200, r.text
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings", json={"template_id": "netapp_ontap", "dry_run": False}
    )
    assert r.status_code == 201, r.text
    return {"device": int(d["id"]), "binding": int(r.json()["id"])}


async def _collect(rt: Runtime, rounds: int = 2) -> None:
    from netmon.infra.collector.runtime import InfraCollector

    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = True
    await c.load_settings()
    c.writer.start()
    old = rt.infra_collector
    rt.infra_collector = c
    try:
        for _ in range(rounds):
            await c.reload()
            await c.idle()
            now[0] += 4000
            await c.reload()
            await c.run_due()
            await c.writer.flush()
            await rt.drain()
    finally:
        rt.infra_collector = old
        await c.end()


async def _source_row(rt: Runtime, binding: int) -> dict[str, Any]:
    async with rt.sessionmaker() as s:
        row = (
            await s.execute(
                text("SELECT * FROM infra_storage_sources WHERE binding_id = :b"), {"b": binding}
            )
        ).one()
    return dict(row._mapping)  # noqa: SLF001


async def _rows(rt: Runtime, binding: int) -> dict[str, int]:
    async with rt.sessionmaker() as s:
        return {
            r.set_key: r.n
            for r in await s.execute(
                text(
                    "SELECT s.set_key, count(i.id) AS n FROM infra_instance_sets s "
                    "LEFT JOIN infra_instances i ON i.set_id = s.id WHERE s.binding_id = :b "
                    "GROUP BY 1"
                ),
                {"b": binding},
            )
        }


async def test_admin_account_is_blocked_and_only_the_check_reaches_the_cluster(
    rt: Runtime, storage: httpx.AsyncClient, ontap_mock: OntapMock
) -> None:
    mock = ontap_mock
    ids = await _bind(storage, mock, "ontap-admin", "admin")
    mock.clear_log()
    await _collect(rt)
    # only the privilege check's GETs reached the cluster, every round
    log = mock.log()
    assert log, "the check ran"
    assert {e["method"] for e in log} == {"GET"}
    plan_paths = {p.split("?", 1)[0] for p in op.plan(mock.username("admin"))}
    assert {e["path"] for e in log} <= plan_paths | {"/api/security/roles"}, {
        e["path"] for e in log
    }
    assert not [e for e in log if e["path"].startswith(("/api/storage", "/api/network"))]
    assert all(e["user"] == mock.username("admin") for e in log if e.get("user"))
    # the source: excess, blocking, with the reader's account / cluster facts
    r = await storage.get(f"/api/infra/storage/{ids['binding']}")
    assert r.status_code == 200, r.text
    src = r.json()
    pr = src["privileges"]
    assert pr["state"] == "excess" and pr["method"] == "ontap_role" and pr["blocking"] is True
    assert pr["digest"] and pr["excess"][0]["privilege"] == "role admin (predefined)"
    assert pr["notes"] == []
    row = await _source_row(rt, ids["binding"])
    assert (row["account_scope"], row["account_svm"]) == ("cluster", None)
    assert row["cluster_uuid"] and row["cluster_name"]
    # blocked: the status text, the mark, no data rows
    async with rt.sessionmaker() as s:
        st = (
            await s.execute(
                text(
                    "SELECT state, error_class, error FROM infra_collection_state "
                    "WHERE device_id = :d AND source = 'storage_api'"
                ),
                {"d": ids["device"]},
            )
        ).one()
    assert (st.state, st.error_class) == ("blocked", "excess_privileges"), st
    assert st.error.startswith("Collection blocked: the ONTAP account can change the system")
    assert (
        "excess_privileges"
        in (await storage.get(f"/api/devices/{ids['device']}")).json()["infra_warnings"]
    )
    assert sum((await _rows(rt, ids["binding"])).values()) == 0
    async with rt.sessionmaker() as s:
        sensors = [
            dict(r._mapping)  # noqa: SLF001
            for r in await s.execute(
                text("SELECT name, status, status_message FROM sensors WHERE device_id = :d"),
                {"d": ids["device"]},
            )
        ]
    blocked = [x for x in sensors if (x["status_message"] or "").startswith("Collection blocked")]
    assert blocked and all(x["status"] == "down" for x in blocked), sensors


async def test_no_role_read_is_unknown_and_collects(
    rt: Runtime, storage: httpx.AsyncClient, ontap_mock: OntapMock
) -> None:
    mock = ontap_mock
    ids = await _bind(storage, mock, "ontap-norole", "no_role_read")
    mock.clear_log()
    await _collect(rt)
    log = mock.log()
    assert [e for e in log if e["path"].startswith("/api/security") and e["status"] == 403]
    r = await storage.get(f"/api/infra/storage/{ids['binding']}")
    assert r.status_code == 200, r.text
    pr = r.json()["privileges"]
    assert pr["state"] == "unknown" and pr["blocking"] is False and pr["digest"] is None
    assert pr["notes"] == []
    row = await _source_row(rt, ids["binding"])
    assert row["cluster_uuid"] and row["cluster_name"]  # the cluster read still worked
    assert (
        "privileges_unknown"
        in (await storage.get(f"/api/devices/{ids['device']}")).json()["infra_warnings"]
    )
    rows = await _rows(rt, ids["binding"])
    assert rows["volumes"] == 40 and rows["nodes"] == 2, rows  # collected despite unknown
