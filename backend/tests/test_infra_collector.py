"""[infra-F0] F0-03 collector runtime (architecture § IT.3.2–3.3; data-model § Lag measurement,
visible degradation, back-pressure): job building per (device, source), sessions and the
single-flight cache, the bounded result queue with back-pressure, batch retry and
`write_failures`, channel values / thresholds / status of binding sensors from the snapshot,
the alert engine (rule fires once; grouping applies), detached sensors, `no_credentials`."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import shutil
import sys
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.clock import FakeClock
from netmon.infra import kinds
from netmon.infra.collector import writer as wr
from netmon.infra.collector.cache import ResultCache, SingleFlight, ttl_for
from netmon.infra.collector.interface import (
    CollectJob,
    CollectResult,
    DeviceRef,
    ExecCtx,
    QueryResult,
    ResolvedQuery,
)
from netmon.infra.collector.runtime import SETTINGS, InfraCollector
from netmon.infra.collector.sessions import SessionPool
from netmon.templates import registry
from tests.conftest import make_device, requires_db
from tests.grouping_helpers import Box, channel, rule, tick

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))
from harness import Appliance, fixture_template, start_appliance  # noqa: E402

SYN = """
schema: 2
id: qa_syn
version: 1
name: {en: "Synthetic"}
priority: 0
match: []
requires: {source: synthetic, feature: infra_servers}
queries:
  - {id: rows, kind: synthetic, interval_s: 60, rows: 5, fields: 3}
  - {id: other, kind: synthetic, interval_s: 60, rows: 1, fields: 3}
sensors:
  - id: first
    name: {en: "First"}
    query: rows
    channels: [{key: f1, from: f1, warning_max: 1000}]
  - id: count
    name: {en: "Count"}
    query: rows
    channels: [{key: n, compute: {op: count}, down_max: 3}]
  - id: total
    name: {en: "Total"}
    query: rows
    channels: [{key: s, compute: {op: sum, field: f1}}]
  - id: other
    name: {en: "Other"}
    query: other
    channels: [{key: v, from: f1}]
instance_sets:
  - id: inst
    name: {en: Instances}
    query: rows
    key: key
    label: label
    attributes: [f1]
    max: 10
    missing_policy: alert
rollups:
  - id: big
    name: {en: "Big"}
    set: inst
    list_field: label
    channels:
      - key: big
        compute: {op: count_where, where: {field: f1, op: gt, value: -1}}
        warning_max: 100
"""


# ---------------------------------------------------------------- pure: values
def test_compute_channel_ops() -> None:
    cc = wr.compute_channel
    row = {"total": 200, "free": 50, "used": 150, "part": 25, "s": "running", "t": "12", "b": True}
    assert cc({"key": "x", "from": "t"}, [row], {}, 0).value == 12.0
    assert cc({"key": "x", "from": "b"}, [row], {}, 0).value == 1.0
    vm = {
        "key": "x",
        "from": "s",
        "value_map": {"Running": "up", "stopped": "down"},
        "value_map_default": "warning",
    }
    assert cc(vm, [row], {}, 0).status == "up"  # case-insensitive
    assert cc(vm, [{"s": "odd"}], {}, 0).status == "warning"
    assert cc({"key": "x", "from": "s", "value_map": {"running": 7}}, [row], {}, 0).value == 7.0

    def comp(
        op: dict[str, Any],
        rows: list[dict[str, Any]] | None = None,
        state: dict | None = None,
        now: float = 0,
    ) -> Any:
        rows = [row] if rows is None else rows
        return cc({"key": "k", "compute": op}, rows, {} if state is None else state, now).value

    assert comp({"op": "pct_used", "total": "total", "free": "free"}) == 75.0
    assert comp({"op": "pct_used", "total": "total", "used": "used"}) == 75.0
    assert comp({"op": "pct_used", "total": "zero", "free": "free"}) is None
    assert comp({"op": "pct", "part": "part", "total": "total"}) == 12.5
    st: dict[str, Any] = {}
    assert comp({"op": "rate", "field": "c"}, [{"c": 100}], st, 10) is None
    assert comp({"op": "rate", "field": "c"}, [{"c": 160}], st, 40) == 2.0
    assert comp({"op": "rate", "field": "c"}, [{"c": 10}], st, 50) is None  # counter reset
    st = {}
    comp({"op": "delta", "field": "c"}, [{"c": 5}], st, 0)
    assert comp({"op": "delta", "field": "c"}, [{"c": 8}], st, 1) == 3.0
    epoch = datetime(2026, 1, 1, tzinfo=UTC).timestamp()
    assert (
        comp(
            {"op": "age_s", "field": "t", "format": "iso"},
            [{"t": "2026-01-01T00:00:00Z"}],
            now=epoch + 60,
        )
        == 60
    )
    assert (
        comp({"op": "age_s", "field": "t", "format": "epoch"}, [{"t": epoch}], now=epoch + 5) == 5
    )
    wmi = "20260101020000.000000+120"  # 02:00 at UTC+2 = 00:00 UTC
    assert (
        comp({"op": "age_s", "field": "t", "format": "wmi_datetime"}, [{"t": wmi}], now=epoch + 1)
        == 1
    )
    rows = [{"v": 1, "s": "a"}, {"v": 5, "s": "b"}, {"v": "x", "s": "b"}]
    where = [{"field": "s", "op": "equals", "value": "b"}]
    assert comp({"op": "count"}, rows) == 3
    assert comp({"op": "count_where", "where": where}, rows) == 2
    assert comp({"op": "sum", "field": "v"}, rows) == 6
    assert comp({"op": "min", "field": "v"}, rows) == 1
    assert comp({"op": "max", "field": "v", "where": where}, rows) == 5
    assert comp({"op": "sum", "field": "v"}, []) == 0
    assert comp({"op": "first", "field": "v"}, rows) == 1
    m = {"op": "value_map", "field": "s", "map": {"a": "down"}, "default": "up"}
    assert cc({"key": "k", "compute": m}, rows, {}, 0).status == "down"


class _Ch:
    def __init__(self, key: str, **t: float | None) -> None:
        self.key, self.unit = key, ""
        for b in ("warning_min", "warning_max", "down_min", "down_max"):
            setattr(self, b, t.get(b))


def test_evaluate_values() -> None:
    at = datetime.now(UTC)
    rows = [_Ch("a", warning_max=10, down_max=20), _Ch("b")]
    ev = wr.evaluate_values([wr.ChannelValue("a", 15), wr.ChannelValue("b", 1)], rows, 1, at)
    assert (ev.status, ev.message) == ("warning", "a 15 > 10")
    ev = wr.evaluate_values(
        [wr.ChannelValue("a", 5), wr.ChannelValue("b", None, "down")], rows, 1, at
    )
    assert (ev.status, ev.message) == ("down", "b: down")
    ev = wr.evaluate_values([wr.ChannelValue("a", None)], rows, 1, at)
    assert ev.status == "unknown"


def test_rollup_message() -> None:
    r = {
        "id": "stopped",
        "list_field": "label",
        "channels": [
            {
                "key": "n",
                "compute": {
                    "op": "count_where",
                    "where": [{"field": "state", "op": "equals", "value": "stopped"}],
                },
            }
        ],
    }
    rows = [{"name": f"s{i}", "state": "stopped"} for i in range(13)]
    msg = wr.rollup_message(r, rows, "name")
    assert msg.startswith("stopped: s0, s1") and msg.endswith("+3 more")


# ---------------------------------------------------------------- pure: queue / cache / sessions
def _result(i: int = 0) -> CollectResult:
    return CollectResult(f"j{i}", "http", 1, "2026-01-01T00:00:00Z", "2026-01-01T00:00:01Z", "ok")


async def test_queue_full_producers_wait_nothing_lost() -> None:
    written: list[str] = []

    async def process(batch: list[wr.WriteItem]) -> int:
        await asyncio.sleep(0.01)
        written.extend(i.result.job_id for i in batch)
        return len(batch)

    w = wr.ResultWriter(process, queue_max=3, batch_max=2, flush_interval_s=0.01)
    w.start()
    await asyncio.gather(*(w.put(wr.WriteItem(_result(i), [])) for i in range(40)))
    await w.flush()
    await asyncio.sleep(0.05)
    await w.stop()
    assert sorted(written) == sorted(f"j{i}" for i in range(40))  # every result written once
    assert w.stats.results_written == 40 and w.stats.write_failures == 0
    assert w.stats.producer_waits > 0  # back-pressure happened
    assert w.stats.depth_max <= 3


async def test_batch_retry_then_write_failures() -> None:
    calls = 0
    reported: list[int] = []

    async def failing(batch: list[wr.WriteItem]) -> int:
        nonlocal calls
        calls += 1
        raise RuntimeError("db down")

    async def on_failure(n: int, err: str) -> None:
        reported.append(n)
        assert "db down" in err

    w = wr.ResultWriter(
        failing, queue_max=10, batch_max=10, on_failure=on_failure, retry_delays=(0, 0, 0)
    )
    for i in range(3):
        await w.put(wr.WriteItem(_result(i), []))
    await w.flush()
    assert calls == 4  # first try + 3 retries
    assert w.stats.write_failures == 3 and reported == [3]
    attempts = 0

    async def flaky(batch: list[wr.WriteItem]) -> int:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise RuntimeError("busy")
        return 7

    w2 = wr.ResultWriter(flaky, queue_max=10, batch_max=10, retry_delays=(0, 0, 0))
    await w2.put(wr.WriteItem(_result(), []))
    await w2.flush()
    assert (w2.stats.write_failures, w2.stats.results_written, w2.stats.rows_written) == (0, 1, 7)


async def test_cache_and_single_flight() -> None:
    now = [0.0]
    c = ResultCache(lambda: now[0])
    assert (ttl_for(4), ttl_for(60), ttl_for(10_000)) == (10, 30, 300)
    ok = QueryResult("q", 1, "ok", rows=[{"a": 1}])
    c.put((1, "http", 1, "q"), ok, 60)
    c.put((1, "http", 1, "bad"), QueryResult("bad", 1, "error"), 60)
    assert c.get((1, "http", 1, "q")) is ok and c.get((1, "http", 1, "bad")) is None
    now[0] = 31
    assert c.get((1, "http", 1, "q")) is None
    sf = SingleFlight()
    runs = 0

    async def slow() -> int:
        nonlocal runs
        runs += 1
        await asyncio.sleep(0.02)
        return 5

    assert await asyncio.gather(sf.run("k", slow), sf.run("k", slow)) == [5, 5]
    assert runs == 1


async def test_no_credentials_never_counts_for_backoff() -> None:
    pool = SessionPool()
    job = CollectJob(
        "j",
        "winrm",
        DeviceRef(1, "srv", "10.0.0.1"),
        [1],
        [ResolvedQuery(1, "q", "http_get", {"path": "/"})],
        None,
        30,
    )
    res = await pool.run_job(job, ExecCtx())
    assert res.outcome == "failed" and res.auth_failed is False
    assert (res.error.step, res.error.cls, res.error.message) == (
        "auth",
        "no_credentials",
        "No winrm credentials",
    )
    assert pool.opened(1, "winrm") == 0  # the target was never contacted


# ---------------------------------------------------------------- with the database
@pytest.fixture
def syn_templates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    (tmp_path / "qa_syn.yaml").write_text(SYN)
    shutil.copy(fixture_template("v1/qa_appliance.yaml"), tmp_path / "qa_appliance.yaml")
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert "qa_syn" in registry.current().service_by_id, registry.current().errors
    try:
        yield
    finally:
        registry.install(before)


@pytest.fixture
def counting(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    spec = kinds.REGISTRY["synthetic"]

    async def counted(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
        calls.append(q.query_id)
        return await spec.executor(session, q, ctx)

    monkeypatch.setitem(kinds.REGISTRY, "synthetic", dataclasses.replace(spec, executor=counted))
    return calls


@pytest.fixture
async def coll(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[InfraCollector]:
    for f in ("infra_servers", "infra_applications"):
        rt.features.values[f] = True
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.now = now  # type: ignore[attr-defined]
    c.running = True  # driven by run_due, no background loop
    c.writer.start()
    old = rt.infra_collector
    rt.infra_collector = c  # the binding API reads the query statuses from it
    try:
        yield c
    finally:
        rt.infra_collector = old
        await c.end()
        for f in ("infra_servers", "infra_applications"):
            rt.features.values.pop(f, None)


async def _q(rt: Any, sql: str, **p: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        return [dict(r._mapping) for r in await session.execute(text(sql), p)]  # noqa: SLF001


async def _collect(c: InfraCollector, rt: Any, advance: float = 0) -> int:
    c.now[0] += advance  # type: ignore[attr-defined]
    n = await c.run_due()
    await c.writer.flush()
    await rt.drain()
    return n


async def _sensors(rt: Any, device_id: int) -> dict[str, dict[str, Any]]:
    rows = await _q(
        rt,
        "SELECT id, name, status, status_message, config FROM sensors WHERE device_id = :d",
        d=device_id,
    )
    return {r["name"]: r for r in rows}


@requires_db
async def test_one_job_serves_many_sensors(
    rt: Any,
    admin: httpx.AsyncClient,
    syn_templates: None,
    counting: list[str],
    coll: InfraCollector,
) -> None:
    d = await make_device(admin, host="10.1.1.1")
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_syn"})
    assert r.status_code == 201, r.text
    counting.clear()  # the bind's own probe / preview do not count
    await coll.idle()  # the bind's run_soon reload
    await coll.reload()
    assert len(coll.plan.units) == 2  # two queries feed the five sensors
    assert await _collect(coll, rt) == 1  # one job for (device, synthetic)
    assert sorted(counting) == ["other", "rows"]  # each query once for all its sensors
    assert coll.pool.opened(d["id"], "synthetic") == 1
    s = await _sensors(rt, d["id"])
    assert s["Count"]["status"] == "down" and "n 5 > 3" in s["Count"]["status_message"], s
    assert s["First"]["status"] == "up" and s["Total"]["status"] == "up"
    assert s["Big"]["status"] == "up" and s["Other"]["status"] == "up"
    assert s["Synthetic collection"]["status"] == "up"
    meas = await _q(rt, "SELECT sensor_id, channel FROM measurements")
    assert {(m["sensor_id"], m["channel"]) for m in meas} >= {
        (s["Count"]["id"], "n"),
        (s["Synthetic collection"]["id"], "ok"),
        (s["Synthetic collection"]["id"], "duration_ms"),
    }
    chans = await _q(
        rt,
        "SELECT key, last_value, status FROM sensor_channels WHERE sensor_id = :s",
        s=s["Count"]["id"],
    )
    assert chans == [{"key": "n", "last_value": 5.0, "status": "down"}]
    state = await _q(rt, "SELECT state, error_class FROM infra_collection_state")
    assert state == [{"state": "ok", "error_class": None}]
    # nothing is due until the interval passed; then again one job
    assert await _collect(coll, rt, advance=30) == 0
    assert await _collect(coll, rt, advance=31) == 1
    assert sorted(counting) == ["other", "other", "rows", "rows"]
    assert coll.query_status(r.json()["id"])["rows"]["status"] == "ok"
    b = (await admin.get(f"/api/devices/{d['id']}/bindings")).json()["items"][0]
    assert {q["id"]: q["last_status"] for q in b["queries"]} == {"rows": "ok", "other": "ok"}
    m = coll.metrics()
    assert m["write_failures"] == 0 and m["jobs_run"] == 2 and m["results_written"] == 2


@requires_db
async def test_feature_off_and_paused_not_collected(
    rt: Any,
    admin: httpx.AsyncClient,
    syn_templates: None,
    counting: list[str],
    coll: InfraCollector,
) -> None:
    d = await make_device(admin, host="10.1.1.2")
    b = (
        await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_syn"})
    ).json()
    await admin.patch(f"/api/bindings/{b['id']}", json={"state": "paused"})
    counting.clear()
    await coll.idle()  # the bind's run_soon reload
    await coll.reload()
    assert coll.plan.units == {} and await _collect(coll, rt) == 0
    await admin.patch(f"/api/bindings/{b['id']}", json={"state": "active"})
    await _collect(coll, rt)
    rt.features.values["infra_servers"] = False
    await coll.idle()  # the bind's run_soon reload
    await coll.reload()
    assert coll.plan.feature_off == {b["id"]: "infra_servers"} and coll.plan.units == {}
    s = await _sensors(rt, d["id"])
    assert s["First"]["status"] == "unknown"
    assert s["First"]["status_message"] == "Feature off: infra_servers"


@pytest.fixture(scope="module")
def appliance() -> Iterator[Appliance]:
    app = start_appliance(version="2.4.1")
    try:
        yield app
    finally:
        app.stop()


@requires_db
async def test_http_collection_failure_and_detached(
    rt: Any,
    admin: httpx.AsyncClient,
    syn_templates: None,
    appliance: Appliance,
    coll: InfraCollector,
) -> None:
    appliance.reset()
    # [F0-08] members read unknown only while per-device alert grouping is not in effect
    # (with grouping: down, one grouped message — tests/test_infra_backoff.py)
    await admin.put("/api/settings", json={"alert_grouping_enabled": False})
    d = await make_device(admin, host="127.0.0.1")
    b = (
        await admin.post(
            f"/api/devices/{d['id']}/bindings",
            json={"template_id": "qa_appliance", "params": {"port": appliance.port}},
        )
    ).json()
    await coll.idle()  # the bind's run_soon reload
    await coll.reload()
    assert await _collect(coll, rt) == 1  # every due query of (device, http) in one job
    s = await _sensors(rt, d["id"])
    assert s["Appliance health"]["status"] == "up"
    assert s["Stopped services"]["status"] == "warning"
    assert s["Stopped services"]["status_message"].startswith("stopped 3 > 0")
    assert "legacy_ftp" in s["Stopped services"]["status_message"]
    assert s["HTTP collection"]["status"] == "up"
    # the appliance answers 503 everywhere: the collection fails as a whole
    appliance.down(503)
    await _collect(coll, rt, advance=4000)
    s = await _sensors(rt, d["id"])
    assert s["HTTP collection"]["status"] == "down"
    assert s["Appliance health"]["status"] == "unknown"
    assert s["Appliance health"]["status_message"].startswith("No data: collection failed")
    st = (
        await _q(
            rt, "SELECT state, error_step, error_class, auth_failures FROM infra_collection_state"
        )
    )[0]
    assert (st["state"], st["error_step"], st["error_class"], st["auth_failures"]) == (
        "failed",
        "query",
        "protocol",
        0,
    )
    ev = await _q(rt, "SELECT message FROM events WHERE kind = 'infra_collection'")
    assert len(ev) == 1 and "collection failed" in ev[0]["message"]
    appliance.up()
    # unbind keeping the sensors: they are collected from their frozen query
    r = await admin.delete(f"/api/bindings/{b['id']}", params={"sensors": "keep"})
    assert r.status_code == 204
    await coll.idle()  # the bind's run_soon reload
    await coll.reload()
    assert all(u.binding_id == 0 for u in coll.plan.units.values()) and coll.plan.units
    await _collect(coll, rt, advance=4000)
    s = await _sensors(rt, d["id"])
    assert s["Appliance health"]["status"] == "up"
    assert s["Appliance health"]["config"]["binding_id"] is None
    assert s["HTTP collection"]["status"] == "up"  # kept while detached sensors exist


# ---------------------------------------------------------------- alerts
@pytest.fixture
async def box(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[tuple[Box, FakeClock]]:
    old = rt.clock
    fake = FakeClock(datetime.now(UTC).replace(microsecond=0))
    rt.clock = fake
    b = Box()
    b.clock = fake
    rt.alerts.sender = b
    try:
        yield b, fake
    finally:
        rt.clock = old


@requires_db
async def test_down_channel_alerts_once_and_grouping_applies(
    rt: Any,
    admin: httpx.AsyncClient,
    syn_templates: None,
    coll: InfraCollector,
    box: tuple[Box, FakeClock],
) -> None:
    sender, clock = box
    mail = await channel(admin, "mail")
    await rule(admin, [mail])
    d = await make_device(admin, host="10.1.1.3")
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_syn"})
    assert r.status_code == 201
    await coll.idle()  # the bind's run_soon reload
    await coll.reload()
    await _collect(coll, rt)  # Count goes down (5 rows > 3)
    await tick(rt, clock, 40)
    await _collect(coll, rt, advance=61)  # still down: no second alert
    await tick(rt, clock, 40)
    stages = sender.log()
    s = await _sensors(rt, d["id"])
    assert stages == [("mail", "problem", s["Count"]["id"])], stages
    # three more binding sensors of the device down together: one grouped message (grouping ON)
    sender.clear()
    r = await admin.patch(
        f"/api/sensors/{s['First']['id']}",
        json={"channels": [{"key": "f1", "warning_max": None, "down_max": 0}]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["channels"][0]["down_max"] == 0
    r = await admin.patch(
        f"/api/sensors/{s['Total']['id']}", json={"channels": [{"key": "nope", "down_max": 0}]}
    )
    assert r.status_code == 422
    r = await admin.patch(
        f"/api/sensors/{s['Total']['id']}", json={"channels": [{"key": "s", "down_max": 0}]}
    )
    assert r.status_code == 200, r.text
    r = await admin.patch(
        f"/api/sensors/{s['Other']['id']}", json={"channels": [{"key": "v", "down_max": 0}]}
    )
    assert r.status_code == 200, r.text
    await _collect(coll, rt, advance=61)
    await tick(rt, clock, 40)
    assert [p.get("event") for _, p in sender.items] == ["device.incident"], sender.log()


def test_settings_have_reasons() -> None:
    assert set(SETTINGS) >= {
        "infra_collect_concurrency",
        "infra_result_queue_max",
        "infra_write_batch_max",
        "infra_sessions_per_target",
    }
    assert all(len(d.reason) > 20 for d in SETTINGS.values())


def test_set_query_without_sensors_is_scheduled() -> None:
    """A set's query runs before the set has any sensor (first sync, attributes-only sets):
    a unit with no targets (needed by F0-05's sync)."""
    from types import SimpleNamespace

    from netmon.infra.collector.runtime import plan_binding

    q = {"id": "svc", "kind": "synthetic", "source": "synthetic", "fields": {}, "interval_s": 120}
    snap = {
        "template": {"priority_class": "inventory"},
        "queries": [q, {**q, "id": "unused"}],
        "instance_sets": [{"id": "s", "query": "svc", "key": "key", "label": "label"}],
        "sensors": [],
    }
    b = SimpleNamespace(id=7, resolved=snap, variant_choice=None, detected_version=None)
    units = plan_binding(b, [], DeviceRef(1, "d", "127.0.0.1", "server"))
    assert [(u.query.query_id, u.targets, u.interval_s) for u in units] == [("svc", [], 120)]


# ---------------------------------------------------------------- IT-X27 first-collection spread
def _spread_plan(n: int, interval: int = 60, first_binding: int = 1) -> Any:
    from netmon.infra.collector.runtime import Plan, Unit

    plan = Plan()
    for i in range(n):
        bid = first_binding + i
        for qid, iv in (("fast", interval), ("slow", 300)):
            q = ResolvedQuery(bid, qid, "synthetic", {})
            u = Unit((bid, qid), bid, "synthetic", bid, q, iv, "availability", [])
            plan.units[u.key] = u
    return plan


def _spread_collector(rt: Any = None, spread: int = 60, burst: int = 10) -> Any:
    now = [1000.0]
    c = InfraCollector(rt or SimpleRt(), clock=lambda: now[0])
    c.now = now  # type: ignore[attr-defined]
    c.settings["infra_first_collection_spread_s"] = spread
    c.settings["infra_first_collection_burst"] = burst
    return c


class SimpleRt:
    """Just enough runtime for scheduling without a database."""

    infra_load = None

    class features:  # noqa: N801
        @staticmethod
        def enabled(name: str) -> bool:
            return True


def _first_due(c: Any) -> dict[int, float]:
    out: dict[int, float] = {}
    for (bid, _), t in c._due.items():  # noqa: SLF001
        out[bid] = min(out.get(bid, t), t)
    return out


def test_first_collections_spread_after_a_start() -> None:
    """400 bindings at a collector start: every first due within [now, now + min(I, 60 s)),
    no 1-s bucket above 3x the mean, each binding's first result within one interval, all
    units of one (device, source) in one job; the same times after a restart."""
    c = _spread_collector()
    c.install_plan(_spread_plan(400))
    due = _first_due(c)
    assert len(due) == 400 and all(1000.0 <= t < 1060.0 for t in due.values())
    assert all(t == due[b] for (b, _), t in c._due.items())  # noqa: SLF001 - one job per (dev, src)
    buckets: dict[int, int] = {}
    for t in due.values():
        buckets[int(t)] = buckets.get(int(t), 0) + 1
    mean = 400 / 60
    assert max(buckets.values()) <= 3 * mean, sorted(buckets.items())
    assert len(buckets) >= 50  # spread over the window, not a few clumps
    # deterministic: a restarted collector puts every job at the same place in the window
    again = _spread_collector()
    again.install_plan(_spread_plan(400))
    assert _first_due(again) == due
    # a 20 s interval: first result within that interval
    short = _spread_collector()
    short.install_plan(_spread_plan(50, interval=20))
    assert all(1000.0 <= t < 1020.0 for t in _first_due(short).values())
    # existing units keep their due time on a reload; only new units are spread
    c.now[0] = 1500.0
    c._due[(1, "fast")] = 1234.0  # noqa: SLF001
    c.install_plan(_spread_plan(401))
    assert c._due[(1, "fast")] == 1234.0  # noqa: SLF001
    assert 1500.0 <= _first_due(c)[401] < 1560.0
    # spread 0: everything at once (the behaviour before IT-X27)
    zero = _spread_collector(spread=0)
    zero.install_plan(_spread_plan(400))
    assert set(_first_due(zero).values()) == {1000.0}


async def test_bind_is_immediate_until_a_burst() -> None:
    c = _spread_collector(burst=10)
    c.running = True
    plan = _spread_plan(0)

    async def reload() -> None:
        c.install_plan(plan)

    c.reload = reload  # type: ignore[method-assign]

    async def bind(bid: int, first: bool = True) -> float:
        plan.units.update(_spread_plan(1, first_binding=bid).units)
        await c._soon(bid, first)  # noqa: SLF001
        return _first_due(c)[bid]

    # one bind on a quiet collector: due now
    assert await bind(1) == 1000.0
    # binds 2..10 too; the 11th within the window joins the spread
    for bid in range(2, 11):
        assert await bind(bid) == 1000.0
    eleventh = await bind(11)
    assert 1000.0 < eleventh < 1060.0
    # "sync now" (first=False) and "retry now" are never spread, even during the burst
    plan.units.update(_spread_plan(1, first_binding=12).units)
    c.install_plan(plan)
    assert c._first[(12, "synthetic")] is False  # noqa: SLF001 - a first collection, spread
    await c._soon(12, first=False)  # noqa: SLF001
    assert _first_due(c)[12] == 1000.0
    c.run_device_soon(11, "synthetic")
    assert _first_due(c)[11] == 1000.0
    # the window passes: a bind is immediate again
    c.now[0] = 1061.0
    assert await bind(13) == 1061.0
    # spread 0: never limited
    c.settings["infra_first_collection_spread_s"] = 0
    for bid in range(14, 30):
        assert await bind(bid) == 1061.0


def test_first_collections_of_a_start_count_for_the_burst() -> None:
    """The first collections a start spread are counted as they start: a user's bind in the
    same window then joins the spread instead of adding to the burst."""
    c = _spread_collector(burst=10)
    c.install_plan(_spread_plan(40))
    c.now[0] = 1060.0
    groups = c.due_groups()
    assert len(groups) == 40  # all due within the window, one job each
    assert not c.burst_allows(c.now[0])
    # their next runs are regular ones (not counted again)
    c.now[0] = 1121.0
    c.due_groups()
    assert len(c._first_starts) == 40  # noqa: SLF001
    c.now[0] = 1200.0
    assert c.burst_allows(c.now[0])


async def test_result_keeps_its_credential_across_a_plan_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plan reload (a bind's run-soon, a binding change, the minute reload) clears the
    resolved-credential cache while a job runs: the result must still carry the credential
    the job ran with (back-off and the collection state attribute it to that credential).
    Seen once as `credential: None` in test_infra_backoff (the evidence of the flaky
    test_backoff_retry_and_edit)."""
    from netmon.infra.collector.interface import CredentialHandle
    from netmon.infra.collector.runtime import Plan, Unit

    c = InfraCollector(SimpleRt(), clock=lambda: 1000.0)
    handle = CredentialHandle("http_api", "profile:1", 1)
    gk = (1, "http")

    async def resolve(key: Any) -> Any:
        c._creds[key] = handle  # noqa: SLF001
        return handle

    async def not_blocked(key: Any, h: Any) -> None:
        return None

    release = asyncio.Event()

    async def slow_job(job: Any, ctx: Any, opener: Any) -> CollectResult:
        await release.wait()
        return CollectResult(job.job_id, "http", 1, "t", "t", "ok")

    items: list[Any] = []

    async def put(item: Any) -> None:
        items.append(item)

    monkeypatch.setattr(c, "resolve_credential", resolve)
    monkeypatch.setattr(c, "_blocked", not_blocked)
    monkeypatch.setattr(c.pool, "run_job", slow_job)
    monkeypatch.setattr(c.writer, "put", put)
    q = ResolvedQuery(1, "q", "http_get", {"path": "/"})
    u = Unit((1, "q"), 1, "http", 1, q, 60, "availability", [])
    plan = Plan()
    plan.units[u.key] = u
    plan.devices[1] = DeviceRef(1, "d", "127.0.0.1", None)
    c.install_plan(plan)
    task = asyncio.create_task(c._run_group(gk, [u], 1000.0))  # noqa: SLF001
    await asyncio.sleep(0.01)
    c.install_plan(plan)  # what reload() does: clears the credential cache meanwhile
    assert gk not in c._creds  # noqa: SLF001
    release.set()
    await task
    assert [it.credential_ref for it in items] == ["profile:1"]


# ---------------------------------------------------------------- run_soon while starting
class _ToggleRt:
    """Scheduling without a database, with real area toggles (`_any_on`)."""

    infra_load = None

    def __init__(self) -> None:
        self.on: dict[str, bool] = {"infra_servers": True}
        outer = self

        class Features:
            @staticmethod
            def enabled(name: str) -> bool:
                return outer.on.get(name, False)

        self.features = Features()


def _starting_collector(plan: Any) -> tuple[Any, asyncio.Event, list[set[int]]]:
    """A collector whose start (`begin`) waits in its plan reload until `gate` is set — the
    window of a feature switched ON while the collector is still starting. The reload reads the
    plan (the bindings in the database) before it waits, as the real one does; nothing runs in
    the background (the test reads the due times: due at the clock's `now` = collected at the
    loop's next pass)."""
    from netmon.infra.collector.runtime import Plan

    c = _spread_collector(_ToggleRt())
    gate = asyncio.Event()
    reloads: list[set[int]] = []

    async def reload() -> None:
        snap = Plan(units=dict(plan.units))  # what the database held when the reload read it
        reloads.append({u.binding_id for u in snap.units.values()})
        if len(reloads) == 1:
            await gate.wait()  # the start's reload, slow (a busy database)
        c.install_plan(snap)

    async def nothing() -> None:
        return None

    async def no_loop() -> None:
        await asyncio.Event().wait()

    c.reload = reload
    c.load_settings = nothing
    c.kerberos_conf = nothing
    c._loop = no_loop  # noqa: SLF001
    c.writer.on_final = nothing
    return c, gate, reloads


def _late_binding(bid: int) -> int:
    """A binding id whose (device, source) is placed late in the first-collection window (so
    "due at once" and "spread" cannot coincide)."""
    from netmon.infra.collector.runtime import spread_fraction

    assert spread_fraction(bid, "synthetic") > 0.2
    return bid


async def test_bind_while_the_collector_starts_runs_at_once() -> None:
    """i17 candidate (1): an area switched ON, the collector still starting (`running` False);
    a binding created and bound then (its `run_soon` arrives before the collector is up, after
    the start's reload read the bindings) is collected at once when the collector is up — not
    at the next plan reload (RELOAD_S) plus its spread."""
    plan = _spread_plan(0)
    c, gate, reloads = _starting_collector(plan)
    start = asyncio.create_task(c.feature_changed("infra_servers", True))
    await asyncio.sleep(0)
    assert reloads == [set()] and not c.running  # starting: the reload read no binding yet
    bid = _late_binding(7)
    plan.units.update(_spread_plan(1, first_binding=bid).units)  # POST …/bindings committed
    c.run_binding_soon(bid)  # its run_soon while the collector starts
    gate.set()
    await start
    await c.idle()
    try:
        assert c.running
        assert _first_due(c).get(bid) == 1000.0, (_first_due(c), reloads)
    finally:
        await c.end()


async def test_soon_requests_while_starting_are_deduplicated_and_bounded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    plan = _spread_plan(0)
    c, gate, reloads = _starting_collector(plan)
    c.soon_queue_max = 3
    start = asyncio.create_task(c.feature_changed("infra_servers", True))
    await asyncio.sleep(0)
    a, b, d, e = (_late_binding(x) for x in (7, 10, 17, 18))
    for bid in (a, b, d, e):
        plan.units.update(_spread_plan(1, first_binding=bid).units)
    for _ in range(5):
        c.run_binding_soon(a)  # repeated: one entry
    c.run_binding_soon(b, first=False)
    c.run_binding_soon(b)  # "sync now" stays never-spread
    c.run_binding_soon(d)
    with caplog.at_level(logging.WARNING, "netmon.infra.collector"):
        c.run_binding_soon(e)  # over the bound: logged, left to the start's spread
    assert "infra_soon_queue_max = 3 reached" in caplog.text
    assert c._soon_pending == {a: True, b: False, d: True}  # noqa: SLF001
    gate.set()
    await start
    await c.idle()
    try:
        assert len(reloads) == 2  # the start's reload, then one for all the queued requests
        due = _first_due(c)
        assert due[a] == due[b] == due[d] == 1000.0
        assert 1000.0 < due[e] < 1060.0  # in the plan, spread within its first interval
        assert c._soon_pending == {}  # noqa: SLF001
    finally:
        await c.end()


async def test_soon_requests_dropped_when_the_feature_goes_off(
    caplog: pytest.LogCaptureFixture,
) -> None:
    plan = _spread_plan(0)
    c, gate, reloads = _starting_collector(plan)
    gate.set()  # no wait: the collector is simply not running (start timed out, or not yet)
    bid = _late_binding(7)
    plan.units.update(_spread_plan(1, first_binding=bid).units)
    c.run_binding_soon(bid)
    assert c._soon_pending == {bid: True}  # noqa: SLF001
    c.rt.on["infra_servers"] = False  # the last area OFF
    with caplog.at_level(logging.INFO, "netmon.infra.collector"):
        await c.feature_changed("infra_servers", False)
        assert c._soon_pending == {}  # noqa: SLF001
        assert "Dropped the immediate collection of 1 binding(s)" in caplog.text
        assert f"[{bid}]" in caplog.text
        c.run_binding_soon(bid)  # everything OFF: nothing to queue for (logged)
    assert c._soon_pending == {}  # noqa: SLF001
    assert "every infrastructure area is OFF" in caplog.text
    # ON again: the binding gets the start's spread, not a stale "at once"
    c.rt.on["infra_servers"] = True
    n = len(reloads)
    await c.feature_changed("infra_servers", True)
    await c.idle()
    try:
        assert len(reloads) == n + 1  # the start's reload only
        assert 1000.0 < _first_due(c)[bid] < 1060.0
    finally:
        await c.end()


async def test_soon_request_for_a_binding_deleted_while_queued() -> None:
    plan = _spread_plan(0)
    c, gate, reloads = _starting_collector(plan)
    start = asyncio.create_task(c.feature_changed("infra_servers", True))
    await asyncio.sleep(0)
    plan.units.update(_spread_plan(1, first_binding=7).units)
    c.run_binding_soon(7)
    for key in [k for k, u in plan.units.items() if u.binding_id == 7]:
        del plan.units[key]  # deleted before the collector is up
    gate.set()
    await start
    await c.idle()
    try:
        assert c.running and c._due == {} and c._soon_pending == {}  # noqa: SLF001
        assert c.due_groups(2000.0) == []
    finally:
        await c.end()


@requires_db
async def test_bind_during_the_feature_start_is_collected_promptly(
    rt: Any,
    admin: httpx.AsyncClient,
    syn_templates: None,
    counting: list[str],
) -> None:
    """The same with the database and the background loop: the area switched ON (the toggle is
    already visible to requests) while the collector's start is still reading the plan; a bind
    then; its first collection runs within seconds of the collector being up."""
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    real_reload = c.reload
    gate = asyncio.Event()
    waiting = asyncio.Event()
    calls = [0]

    async def reload() -> None:
        calls[0] += 1
        await real_reload()
        if calls[0] == 1:
            waiting.set()
            await gate.wait()  # the start's reload has read the plan; still starting

    c.reload = reload  # type: ignore[method-assign]
    old = rt.infra_collector
    rt.infra_collector = c
    rt.features.values["infra_servers"] = True
    start = asyncio.create_task(c.feature_changed("infra_servers", True))
    try:
        await asyncio.wait_for(waiting.wait(), 30)
        d = await make_device(admin, host="10.1.1.9")
        r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_syn"})
        assert r.status_code == 201, r.text
        assert not c.running
        counting.clear()  # the bind's own probe / preview do not count
        gate.set()
        await start
        for _ in range(100):  # 5 s of real time; the fake clock never reaches RELOAD_S
            if counting:
                break
            await asyncio.sleep(0.05)
        assert sorted(counting) == ["other", "rows"], c._due  # noqa: SLF001
    finally:
        gate.set()
        rt.features.values.pop("infra_servers", None)
        await c.end()
        rt.infra_collector = old
