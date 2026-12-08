"""[infra-S2] S2-03 `instance_sets[].purge_missing` (data-model § [infra-S2] Schema-2 additions):
a row **without a sensor** missing longer than `infra_inventory_removed_retention_days` is
deleted by the set's sync (one statement, counted in `last_sync_result.purged`); a row with a
sensor never; a set without the key never (F0 unchanged); nothing is purged from a truncated
answer. The pure planner, then the database through the collector's batch writer."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector import writer as wr
from netmon.infra.collector.interface import CollectResult, QueryResult
from netmon.infra.collector.runtime import InfraCollector
from netmon.infra.sets.attrs import StoredInstance
from netmon.infra.sets.sync import SyncPolicy, plan_sync
from netmon.templates import registry
from tests.conftest import make_device, requires_db

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
SPEC: dict[str, Any] = {
    "id": "vols",
    "name": {"en": "Volumes"},
    "query": "rows",
    "key": "key",
    "label": "label",
    "attributes": [],
    "max": 10,
    "missing_policy": "warning",
    "purge_missing": True,
}


def _policy(days: int | None = 30) -> SyncPolicy:
    return SyncPolicy(
        has_sensor=False,
        auto_add_on=True,
        auto_add=None,
        exclude=None,
        max_instances=10,
        missing_policy="warning",
        missing_days=7,
        purge_after_days=days,
    )


def _st(
    key: str, i: int, *, present: bool = False, since_days: float = 31, **kw: Any
) -> StoredInstance:
    return StoredInstance(
        id=i,
        key=key,
        label=key,
        attributes={},
        present=present,
        last_seen=T0,
        missing_since=None if present else T0 - timedelta(days=since_days),
        **kw,
    )  # fmt: skip


# ------------------------------------------------------------------ pure
def test_plan_purges_only_old_rows_without_a_sensor() -> None:
    stored = {
        "old": _st("old", 1),
        "young": _st("young", 2, since_days=29),
        "sensor": _st("sensor", 3, sensor_id=99),
        "here": _st("here", 4, present=True),
        "gone_now": _st("gone_now", 5, present=True),
    }
    rows = [{"key": "here", "label": "here"}]
    plan = plan_sync(SPEC, stored, rows, _policy(), T0)
    assert plan.purge == [1]
    assert plan.missing == [5]  # just went missing: kept (missing_since = now)
    assert plan.result()["purged"] == 1 and plan.changed()
    # no purge from a truncated answer
    plan = plan_sync(SPEC, stored, rows, _policy(), T0, truncated=True)
    assert plan.purge == []
    # a set without the key: F0 unchanged, no `purged` in the result
    plan = plan_sync({**SPEC, "purge_missing": None}, stored, rows, _policy(None), T0)
    assert plan.purge == [] and "purged" not in plan.result()
    # whole set gone: a collection failure, nothing purged either
    plan = plan_sync(SPEC, stored, [], _policy(), T0)
    assert plan.whole_set_gone and plan.purge == []


# ------------------------------------------------------------------ with the database
TEMPLATE = """
schema: 2
id: qa_purge
version: 1
name: {en: "Purge"}
priority: 0
match: []
requires: {source: synthetic, feature: infra_servers}
queries:
  - {id: rows, kind: synthetic, interval_s: 60, rows: 5, fields: 4}
instance_sets:
  - id: vols
    name: {en: Volumes}
    query: rows
    key: key
    label: label
    attributes: [f1]
    max: 10
    missing_policy: warning
    purge_missing: true
  - id: keep
    name: {en: Kept}
    query: rows
    key: key
    label: label
    attributes: [f1]
    max: 10
    missing_policy: warning
"""


@pytest.fixture
def purge_template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    (tmp_path / "qa_purge.yaml").write_text(TEMPLATE)
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert "qa_purge" in registry.current().service_by_id, registry.current().errors
    try:
        yield
    finally:
        registry.install(before)


@pytest.fixture
async def coll(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[InfraCollector]:
    rt.features.values["infra_servers"] = True
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = False
    old = rt.infra_collector
    rt.infra_collector = c
    try:
        yield c
    finally:
        rt.infra_collector = old
        await c.end()
        rt.features.values.pop("infra_servers", None)


async def _q(rt: Any, sql: str, **p: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        return [dict(r._mapping) for r in await session.execute(text(sql), p)]  # noqa: SLF001


async def _feed(
    rt: Any, c: InfraCollector, bid: int, dev: int, keys: list[str], at: datetime
) -> None:
    await c.reload()
    rows = [{"key": k, "label": k, "f1": 1, "f2": "a"} for k in keys]
    ts = at.isoformat()
    qr = QueryResult("rows", bid, "ok", rows=rows)
    await wr.apply_batch(
        rt, [wr.WriteItem(CollectResult("j", "synthetic", dev, ts, ts, "ok", results=[qr]), [])]
    )
    await rt.drain()  # fmt: skip


@requires_db
async def test_purge_through_the_writer(
    rt: Any, admin: httpx.AsyncClient, purge_template: None, coll: InfraCollector
) -> None:
    d = await make_device(admin, name="arr1", host="10.9.9.8")
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_purge"})
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    await _feed(rt, coll, bid, d["id"], ["a", "b", "c"], T0)
    await _feed(rt, coll, bid, d["id"], ["a"], T0 + timedelta(hours=2))  # b, c missing
    keys = "SELECT s.set_key, i.key, i.present FROM infra_instances i JOIN infra_instance_sets s ON s.id = i.set_id WHERE s.binding_id = :b ORDER BY 1, 2"  # noqa: E501
    rows = await _q(rt, keys, b=bid)
    assert sum(1 for x in rows if not x["present"]) == 4  # both sets keep missing rows for now
    # c stays missing past the retention (30 days by default): purged from `vols` only
    await _feed(rt, coll, bid, d["id"], ["a", "b"], T0 + timedelta(days=31, hours=3))
    rows = await _q(rt, keys, b=bid)
    assert [(x["set_key"], x["key"]) for x in rows] == [
        ("keep", "a"),
        ("keep", "b"),
        ("keep", "c"),
        ("vols", "a"),
        ("vols", "b"),
    ]
    res = await _q(
        rt,
        "SELECT set_key, last_sync_result FROM infra_instance_sets WHERE binding_id = :b",
        b=bid,
    )
    by = {x["set_key"]: x["last_sync_result"] for x in res}
    assert by["vols"]["purged"] == 1 and "purged" not in by["keep"]
