"""[infra-S5] S5-09 Always On availability-group devices (owner item 22; data-model § [infra-S5]
Relations, AG devices; architecture § IT.10.9), fed the way the collector feeds them (a replica's
`db` result with `ag_listeners` rows):

- an AG becomes an **offer** on each replica (`SqlSource.ag`, `device_id: null`); nothing is
  created while `infra_sql_ag_device_auto` is OFF (item 22 default);
- `POST /api/infra/sql/{binding_id}/ag/{ag}/device` creates the device (`service`, host = the
  listener), its marker binding and `member_of` from **every** replica that offers it (source
  `db`); again → `409 conflict`; an AG the replica does not report → `404`;
- a replica bound later **joins automatically**; an AG no longer reported unlinks the replica,
  the last one leaving gives one `infra_sync` event and the device is kept;
- `infra_sql_ag_device_auto` ON: created after the collection, audit `infra_sql.ag_device_auto`,
  one `infra_sync` event;
- **no TDS connection** anywhere in the flow (the `sql_query` session factory is a spy), and the
  AG device has no collection-status sensor and no query.

The `mssql_ag` marker template is B1's (S5-05); until it ships, its binding row is written by a
stand-in with the same params (`ag`, `listener`) and no query."""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import CollectResult, QueryResult
from netmon.infra.sql import ag as sql_ag
from tests.conftest import default_group_id, make_device, requires_db

pytestmark = requires_db


@pytest.fixture
async def apps(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[httpx.AsyncClient, list[Any]]]:
    from netmon.infra import kinds

    opened: list[Any] = []

    class Spy:
        async def open(self, ref: Any, secret: Any) -> None:
            opened.append(ref.host)

        async def close(self) -> None:
            pass

    real_get = kinds.get
    monkeypatch.setattr(
        kinds,
        "get",
        lambda k: (
            dataclasses.replace(real_get(k), session_factory=Spy)
            if k == "sql_query"
            else real_get(k)
        ),
    )
    if sql_ag.MARKER not in _registry_ids():

        async def stand_in(session: Any, dev: Any, ag: str, listener: str | None) -> None:
            await session.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, instance_key, params, resolved, resolved_digest) VALUES "
                    "(:d, :t, 1, 'builtin', :k, CAST(:p AS jsonb), "
                    "'{\"queries\": []}', repeat('b', 64))"
                ),
                {"d": dev.id, "t": sql_ag.MARKER, "k": ag,
                 "p": __import__("json").dumps({"ag": ag, "listener": listener})},
            )  # fmt: skip

        monkeypatch.setattr(sql_ag, "_marker_binding", stand_in)
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    try:
        yield admin, opened
    finally:
        rt.features.values.pop("infra_applications", None)
        await admin.put("/api/settings", json={"infra_sql_ag_device_auto": False})


def _registry_ids() -> set[str]:
    from netmon.templates import registry

    return set(registry.current().service_by_id)


async def _replica(rt: Any, admin: httpx.AsyncClient, name: str, host: str) -> dict[str, int]:
    d = await make_device(admin, name=name, host=host)
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'mssql_instance', 1, "
                    "'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"]},
            )
        ).scalar_one()
        await s.execute(text("INSERT INTO infra_sql_sources (binding_id) VALUES (:b)"), {"b": b})
        await s.commit()
    return {"device": d["id"], "binding": int(b)}


async def _feed(rt: Any, r: dict[str, int], ags: dict[str, str | None]) -> None:
    at = datetime.now(UTC).isoformat()
    bid = r["binding"]
    rows = [{"ag_name": a, "dns_name": lst} for a, lst in ags.items()]
    res = CollectResult(
        "j", "db", r["device"], at, at, "ok",
        results=[QueryResult("ag_listeners", bid, "ok", rows=rows)],
    )  # fmt: skip
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])
    await rt.drain()


async def _members(rt: Any, ag_device: int) -> set[int]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text(
                "SELECT from_device_id FROM infra_relations WHERE to_device_id = :a "
                "AND kind = 'member_of' AND source = 'db'"
            ),
            {"a": ag_device},
        )
        return {int(x[0]) for x in rows}


async def _events(rt: Any, device_id: int) -> list[str]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text("SELECT message FROM events WHERE device_id = :d AND kind = 'infra_sync'"),
            {"d": device_id},
        )
        return [str(x[0]) for x in rows]


async def test_offer_confirm_join_and_gone(
    rt: Any, apps: tuple[httpx.AsyncClient, list[Any]]
) -> None:
    admin, opened = apps
    gid = await default_group_id(admin)
    r1 = await _replica(rt, admin, "sqln1", "192.0.2.41")
    r2 = await _replica(rt, admin, "sqln2", "192.0.2.42")
    for r in (r1, r2):
        await _feed(rt, r, {"AG1": "ag1.corp.test"})
    src = (await admin.get(f"/api/infra/sql/{r1['binding']}")).json()
    assert src["ag"] == [{"ag": "AG1", "device_id": None, "listener": "ag1.corp.test"}]
    async with rt.sessionmaker() as s:  # item 22 default: offered, nothing created
        n = await s.execute(text("SELECT count(*) FROM devices WHERE infra_kind = 'service'"))
        assert n.scalar_one() == 0
    # confirm: unknown AG 404, bad group 422, then created with every offering replica
    url = f"/api/infra/sql/{r1['binding']}/ag/AG9/device"
    assert (await admin.post(url, json={"group_id": gid})).status_code == 404
    url = f"/api/infra/sql/{r1['binding']}/ag/ag1/device"  # the name, any case
    r = await admin.post(url, json={"group_id": 999_999})
    assert r.status_code == 422
    r = await admin.post(url, json={"group_id": gid})
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["linked_replicas"] == 2
    agd = out["device_id"]
    dev = (await admin.get(f"/api/devices/{agd}")).json()
    assert (dev["name"], dev["host"], dev["infra_kind"]) == ("AG1", "ag1.corp.test", "service")
    assert await _members(rt, agd) == {r1["device"], r2["device"]}
    for r in (r1, r2):
        src = (await admin.get(f"/api/infra/sql/{r['binding']}")).json()
        assert src["ag"] == [{"ag": "AG1", "device_id": agd, "listener": "ag1.corp.test"}]
    assert (await admin.post(url, json={"group_id": gid})).status_code == 409
    rows = (await admin.get("/api/audit", params={"entity_type": "device"})).json()["items"]
    assert "infra_sql.ag_device_create" in {i["action"] for i in rows}
    # the AG device collects nothing itself: no status sensor, no query in its binding
    async with rt.sessionmaker() as s:
        sensors = (
            await s.execute(text("SELECT count(*) FROM sensors WHERE device_id = :d"), {"d": agd})
        ).scalar_one()
        resolved = (
            await s.execute(
                text("SELECT resolved FROM template_bindings WHERE device_id = :d"), {"d": agd}
            )
        ).scalar_one()
    assert sensors == 0 and not (resolved or {}).get("queries")
    # a replica bound later joins automatically
    r3 = await _replica(rt, admin, "sqln3", "192.0.2.43")
    await _feed(rt, r3, {"AG1": "ag1.corp.test"})
    assert await _members(rt, agd) == {r1["device"], r2["device"], r3["device"]}
    src = (await admin.get(f"/api/infra/sql/{r3['binding']}")).json()
    assert src["ag"] == [{"ag": "AG1", "device_id": agd, "listener": "ag1.corp.test"}]
    # the AG leaves replicas one by one; the last one leaving: one event, the device kept
    for r in (r1, r2):
        await _feed(rt, r, {})
    assert await _members(rt, agd) == {r3["device"]} and await _events(rt, agd) == []
    await _feed(rt, r3, {})
    assert await _members(rt, agd) == set()
    assert len(await _events(rt, agd)) == 1
    await _feed(rt, r3, {})
    assert len(await _events(rt, agd)) == 1  # once
    assert (await admin.get(f"/api/devices/{agd}")).status_code == 200
    assert opened == []  # no TDS connection in the whole flow (never to the listener)


async def test_auto_create(rt: Any, apps: tuple[httpx.AsyncClient, list[Any]]) -> None:
    admin, opened = apps
    r = await admin.put("/api/settings", json={"infra_sql_ag_device_auto": True})
    assert r.status_code == 200
    r1 = await _replica(rt, admin, "sqla1", "192.0.2.51")
    await _feed(rt, r1, {"AG2": "ag2.corp.test", "AG3": None})
    src = (await admin.get(f"/api/infra/sql/{r1['binding']}")).json()
    ags = {a["ag"]: a for a in src["ag"]}
    assert ags["AG2"]["device_id"] is not None and ags["AG2"]["listener"] == "ag2.corp.test"
    # an AG without a listener cannot become a device on its own: it stays offered
    assert ags["AG3"] == {"ag": "AG3", "device_id": None, "listener": None}
    agd = ags["AG2"]["device_id"]
    assert await _members(rt, agd) == {r1["device"]}
    assert len(await _events(rt, agd)) == 1
    rows = (await admin.get("/api/audit", params={"entity_type": "device"})).json()["items"]
    assert "infra_sql.ag_device_auto" in {i["action"] for i in rows}
    assert opened == []
