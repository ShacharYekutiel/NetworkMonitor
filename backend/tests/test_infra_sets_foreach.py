"""[infra-S7] Sets over `for_each` queries in the runtime and the writer (architecture § IT.12.11
item 4; B12's `resolve.set_queries` / `union_rows`): every copy is planned for the set and its
targets ride on the first copy; the writer adds one union result under the base id (rows with
`item`, the `each_member` rows' `member` kept), and the set sync stores one instance per
`item / member`; no `ok` copy → the set is not fed (nothing marked missing)."""

from __future__ import annotations

import json
from typing import Any

import httpx
from sqlalchemy import text

from netmon.infra.collector.interface import QueryResult
from netmon.infra.sets import foreach
from tests.conftest import make_device, requires_db

SET = {
    "id": "web_app_servers",
    "query": "web_app_members",
    "for_each": "web_apps",
    "key": ["item", "member"],
    "label": ["item", "member"],
    "attributes": ["alive", "ms"],
    "max": 100,
    "missing_policy": "warning",
}
SNAP = {
    "template": {"id": "sharepoint_farm", "version": 1},
    "queries": [
        {"id": "web_app__a", "item": {"param": "web_apps", "id": "a"}},
        {"id": "web_app_members__a", "item": {"param": "web_apps", "id": "a"}, "each_member": True},
        {"id": "web_app_members__b", "item": {"param": "web_apps", "id": "b"}, "each_member": True},
    ],
    "instance_sets": [SET],
}


def test_plan_targets_moves_the_set_targets_to_the_first_copy() -> None:
    by_query: dict[str, list[Any]] = {"web_app_members": ["t-set", "t-rollup"], "web_app__a": []}
    foreach.plan_targets(SNAP, by_query)
    assert by_query == {
        "web_app__a": [],
        "web_app_members__a": ["t-set", "t-rollup"],
        "web_app_members__b": [],
    }
    empty = {**SNAP, "queries": [SNAP["queries"][0]]}  # every item off: nothing planned
    by_query = {"web_app_members": ["t"]}
    foreach.plan_targets(empty, by_query)
    assert by_query == {}


def test_union_of() -> None:
    res = {
        "web_app_members__a": QueryResult(
            "web_app_members__a", 7, "ok", rows=[{"member": "sp1", "alive": 1},
                                                 {"member": "sp2", "alive": 0, "status": "error"}],
        ),
        "web_app_members__b": QueryResult("web_app_members__b", 7, "error", message="x"),
    }  # fmt: skip
    u = foreach.union_of(SNAP, SET, res)
    assert (u.query_id, u.binding_id, u.status, u.truncated) == ("web_app_members", 7, "ok", False)
    assert u.rows == [
        {"member": "sp1", "alive": 1, "item": "a"},
        {"member": "sp2", "alive": 0, "status": "error", "item": "a"},
    ]
    assert foreach.union_of(SNAP, SET, {"web_app_members__b": res["web_app_members__b"]}) is None


@requires_db
async def test_writer_feeds_the_set(rt: Any, admin: httpx.AsyncClient) -> None:
    from netmon.infra.collector import writer as fw
    from netmon.infra.collector.interface import CollectResult
    from netmon.services.serialize import iso

    farm = await make_device(admin, name="farm-fe1", host="portal-fe1.corp.example")
    async with rt.sessionmaker() as s:
        bid = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'sharepoint_farm', "
                    "1, 'builtin', CAST(:r AS jsonb), repeat('a', 64)) RETURNING id"
                ),
                {"d": farm["id"], "r": json.dumps(SNAP)},
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, max_instances, "
                "missing_policy) VALUES (:b, :d, 'web_app_servers', 100, 'warning')"
            ),
            {"b": bid, "d": farm["id"]},
        )
        await s.commit()

    async def collect(results: list[QueryResult]) -> None:
        at = iso(rt.clock.now())
        res = CollectResult("j", "http", farm["id"], at, at, "ok", results=results)
        await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])
        await rt.drain()

    async def instances() -> dict[str, Any]:
        async with rt.sessionmaker() as s:
            rows = (
                await s.execute(
                    text(
                        "SELECT i.key, i.label, i.present, i.attributes FROM infra_instances i "
                        "JOIN infra_instance_sets s ON s.id = i.set_id WHERE s.binding_id = :b "
                        "ORDER BY i.key"
                    ),
                    {"b": bid},
                )
            ).all()
        return {r.key: r for r in rows}

    await collect([
        QueryResult("web_app_members__a", bid, "ok", rows=[{"member": "sp1", "alive": 1, "ms": 80},
                                                          {"member": "sp2", "alive": 0}]),
        QueryResult("web_app_members__b", bid, "ok", rows=[{"member": "sp1", "alive": 1}]),
    ])  # fmt: skip
    got = await instances()
    assert sorted(got) == ["a/sp1", "a/sp2", "b/sp1"]
    assert got["a/sp1"].label == "a / sp1" and got["a/sp1"].attributes.get("ms") == 80
    assert got["a/sp2"].attributes.get("alive") == 0
    # every copy failed: the set is not fed, nothing marked missing
    await collect([
        QueryResult("web_app_members__a", bid, "error", message="x"),
        QueryResult("web_app_members__b", bid, "timeout", message="y"),
    ])  # fmt: skip
    assert all(r.present for r in (await instances()).values())
