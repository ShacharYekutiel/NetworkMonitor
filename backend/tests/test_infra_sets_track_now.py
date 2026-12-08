"""[infra-S3] S3-Q1 ruling (lead 2026-12-04, QA2's question): instance sensors and rollups read the
value observed **now**; a `track: event` attribute's confirmation delays only its stored value /
history and the `infra_attr_change` event. A service that stops is down at the first collection
after the stop (its instance sensor and the "not running" rollup), while the change event and
the stored attribute wait for the second collection that confirms it. Through the collector's
batch writer and the sets executor with the database."""

# ruff: noqa: E501  (SQL and YAML read best on one line)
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
from netmon.templates import registry
from tests.conftest import make_device, requires_db

T0 = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
TEMPLATE = """
schema: 2
id: qa_track_now
version: 1
name: {en: "Track now"}
priority: 0
match: []
requires: {source: synthetic, feature: infra_servers}
queries:
  - {id: rows, kind: synthetic, interval_s: 60, rows: 2, fields: 4}
instance_sets:
  - id: svcs
    name: {en: Services}
    query: rows
    key: key
    label: label
    attributes: [f2]  # the synthetic kind's fields: f2 is the service state
    track: [f2]
    auto_add: [[{field: key, op: ne, value: ""}]]
    max: 10
    missing_policy: warning
    sensor:
      name: {en: "Service {label}"}
      channels:
        - key: state
          name: {en: State}
          compute: {op: value_map, field: f2, map: {Running: up, Stopped: down}, default: warning}
          primary: true
rollups:
  - id: stopped
    name: {en: "Not running"}
    set: svcs
    list_field: label
    channels:
      - key: count
        name: {en: "Not running"}
        compute: {op: count_where, where: {field: f2, op: ne, value: Running}}
        down_max: 0
        primary: true
"""


@pytest.fixture
def track_template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    (tmp_path / "qa_track_now.yaml").write_text(TEMPLATE)
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert "qa_track_now" in registry.current().service_by_id, registry.current().errors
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
    rt: Any, c: InfraCollector, bid: int, dev: int, states: dict[str, str], at: datetime
) -> None:
    await c.reload()
    targets = [t for u in c.plan.units.values() for t in u.targets if t.binding_id == bid]
    rows = [{"key": k, "label": k, "f2": v} for k, v in states.items()]
    ts = at.isoformat()
    res = CollectResult(
        "j", "synthetic", dev, ts, ts, "ok", results=[QueryResult("rows", bid, "ok", rows=rows)]
    )
    await wr.apply_batch(rt, [wr.WriteItem(res, targets)])
    await rt.drain()


async def _status(rt: Any, bid: int) -> dict[str, str]:
    rows = await _q(
        rt,
        "SELECT s.name, s.status FROM sensors s WHERE s.device_id = (SELECT device_id FROM template_bindings WHERE id = :b) "
        "AND s.config ->> 'binding_id' = CAST(:b AS text)",
        b=bid,
    )
    return {r["name"]: r["status"] for r in rows}


@requires_db
async def test_a_stop_is_down_at_once_and_the_event_waits(
    rt: Any, admin: httpx.AsyncClient, track_template: None, coll: InfraCollector
) -> None:
    d = await make_device(admin, name="srv-track", host="10.9.9.31")
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_track_now"})
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    running = {"w32time": "Running", "spooler": "Running"}
    await _feed(rt, coll, bid, d["id"], running, T0)  # the sync creates the instance sensors
    await _feed(rt, coll, bid, d["id"], running, T0 + timedelta(minutes=1))
    st = await _status(rt, bid)
    assert st == {"Service w32time": "up", "Service spooler": "up", "Not running": "up"}, st

    stopped = {"w32time": "Running", "spooler": "Stopped"}
    await _feed(rt, coll, bid, d["id"], stopped, T0 + timedelta(minutes=2))  # first sight
    st = await _status(rt, bid)
    assert (st["Service spooler"], st["Not running"], st["Service w32time"]) == (
        "down",
        "down",
        "up",
    ), st
    attrs = "SELECT i.key, i.attributes FROM infra_instances i JOIN infra_instance_sets s ON s.id = i.set_id WHERE s.binding_id = :b"
    stored = {x["key"]: x["attributes"] for x in await _q(rt, attrs, b=bid)}
    assert stored["spooler"] == {"f2": "Running"}  # the stored value waits for confirmation
    evs = "SELECT message FROM events WHERE device_id = :d AND kind = 'infra_attr_change'"
    assert await _q(rt, evs, d=d["id"]) == []

    await _feed(rt, coll, bid, d["id"], stopped, T0 + timedelta(minutes=3))  # confirmed
    stored = {x["key"]: x["attributes"] for x in await _q(rt, attrs, b=bid)}
    assert stored["spooler"] == {"f2": "Stopped"}
    assert len(await _q(rt, evs, d=d["id"])) == 1
    st = await _status(rt, bid)
    assert (st["Service spooler"], st["Not running"]) == ("down", "down"), st
