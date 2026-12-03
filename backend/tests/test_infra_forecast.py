"""[infra-S1] S1-15 capacity forecast `days_to_full` (data-model § [infra-S1] Capacity forecast):
the pure computation (ring of daily maxima, states, rounding, cap, settings), the schema-2 op,
the batch writer keeping the ring in the sensor state, `Sensor.forecast` (present only when
evaluated, read from the stored state: the sensor list costs the same statements with and
without forecast sensors) and the four settings."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra.collector import writer as wr
from netmon.infra.collector.interface import CollectResult, QueryResult
from netmon.infra.collector.runtime import InfraCollector
from netmon.infra.sets import forecast as fc
from netmon.templates import registry
from netmon.templates.schema2 import TemplateError
from tests.conftest import make_device, requires_db

DAY = 86_400.0
D0 = 20_000  # a day number
S = fc.Settings()


def ring_of(values: list[float], start: int = D0) -> list[list[float]]:
    return [[start + i, v] for i, v in enumerate(values)]


# ---------------------------------------------------------------- pure
def test_record_keeps_daily_maxima_and_trims_to_30_days() -> None:
    r = fc.record(None, D0, 0.5)
    r = fc.record(r, D0, 0.4)  # lower later the same day: the maximum stays
    r = fc.record(r, D0, 0.55)
    assert r == [[D0, 0.55]]
    for i in range(1, 40):
        r = fc.record(r, D0 + i, 0.5 + i / 1000)
    assert len(r) == fc.RING and r[0][0] == D0 + 39 - 29 and r[-1][0] == D0 + 39
    assert fc.day_of(D0 * DAY + 3600) == D0 and fc.day_of(D0 * DAY - 1) == D0 - 1  # UTC days


def test_states() -> None:
    # 2 days < min 3 -> not enough data
    f = fc.forecast(ring_of([0.5, 0.51]), D0 + 1, 0.51, S)
    assert (f.state, f.days, f.days_of_data, f.min_days) == ("not_enough_data", None, 2, 3)
    # steady growth of 1 % a day from 50 %: 50 days left at 50 %
    f = fc.forecast(ring_of([0.48, 0.49, 0.50]), D0 + 2, 0.50, S)
    assert (f.state, f.days) == ("ok", 50.0)
    # flat / shrinking -> not growing
    assert fc.forecast(ring_of([0.5, 0.5, 0.5]), D0 + 2, 0.5, S).state == "not_growing"
    assert fc.forecast(ring_of([0.6, 0.55, 0.5]), D0 + 2, 0.5, S).state == "not_growing"
    # zig-zag with a small upward slope -> too noisy
    noisy = [0.5, 0.7, 0.45, 0.72, 0.48, 0.7, 0.52]
    f = fc.forecast(ring_of(noisy), D0 + 6, 0.52, S)
    assert f.state == "too_noisy"
    # min_r2 0 accepts it; full already -> 0; the cap
    assert fc.forecast(ring_of(noisy), D0 + 6, 0.52, fc.Settings(min_r2_pct=0)).state == "ok"
    assert fc.forecast(ring_of([0.98, 0.99, 1.0]), D0 + 2, 1.0, S).days == 0.0
    slow = ring_of([0.1, 0.10001, 0.10002])
    assert fc.forecast(slow, D0 + 2, 0.10002, S).days == 3650.0
    # rounding to 0.1 day
    f = fc.forecast(ring_of([0.47, 0.50, 0.53]), D0 + 2, 0.53, S)
    assert f.days == 15.7


def test_window_and_min_days_settings() -> None:
    old_then_flat = ring_of([0.1 + i * 0.02 for i in range(10)] + [0.3] * 10)
    day = D0 + 19
    # a 7-day window sees only the flat part; a 30-day window the whole rise
    assert fc.forecast(old_then_flat, day, 0.3, fc.Settings(window_days=7)).state == "not_growing"
    assert (
        fc.forecast(old_then_flat, day, 0.3, fc.Settings(window_days=30, min_r2_pct=0)).state
        == "ok"
    )
    # min_days above the window reads as the window
    f = fc.forecast(ring_of([0.1 * i for i in range(7)]), D0 + 6, 0.6, fc.Settings(7, 30))
    assert f.min_days == 7 and f.state == "ok"
    # settings from the stored values, clamped to their ranges
    s = fc.Settings.of({"infra_forecast_window_days": 99, "infra_forecast_min_r2_pct": "x"})
    assert (s.window_days, s.min_r2_pct) == (30, 50)


def test_evaluate_keeps_state_and_no_capacity() -> None:
    state: dict[str, Any] = {"infra_rate": {"x": 1}}
    out = fc.evaluate("days_to_full", 0, 10, state, D0 * DAY, S)
    assert out.state == "no_capacity" and "days_to_full" not in state.get(fc.STATE_KEY, {})
    for i, used in enumerate((48, 49, 50)):
        out = fc.evaluate("days_to_full", 100, used, state, (D0 + i) * DAY + 60, S)
    assert (out.state, out.days) == ("ok", 50.0)
    assert state[fc.STATE_KEY]["days_to_full"] == [[D0, 0.48], [D0 + 1, 0.49], [D0 + 2, 0.5]]
    assert state["infra_rate"] == {"x": 1}
    api = fc.sensor_out(state)
    assert api == {
        "channel": "days_to_full",
        "state": "ok",
        "days": 50.0,
        "days_of_data": 3,
        "window_days": 14,
        "text": {
            "en": "Full in about 50 days at the current growth",
            "he": "יתמלא בעוד כ-50 ימים בקצב הגידול הנוכחי",
        },
    }
    assert fc.sensor_out({}) is None and fc.sensor_out(None) is None
    t = fc.text({"state": "not_enough_data", "days_of_data": 1, "min_days": 3})
    assert t["en"].endswith("(1 of 3 days)") and t["he"].endswith("(1 מתוך 3 ימים)")
    assert set(fc.TEXTS) == set(fc.STATES) and all(
        set(v) == {"en", "he"} for v in fc.TEXTS.values()
    )


def test_compute_channel_op() -> None:
    ch = {"key": "days_to_full", "compute": {"op": "forecast_days", "total": "cap", "free": "free"}}
    state: dict[str, Any] = {}
    sensor_state: dict[str, Any] = {}
    v = None
    for i, free in enumerate((52, 51, 50)):
        v = wr.compute_channel(
            ch, [{"cap": 100, "free": free}], state, (D0 + i) * DAY, sensor_state=sensor_state
        )
    assert v is not None and v.value == 50.0 and state == {}
    assert fc.STATE_KEY in sensor_state and fc.INFO_KEY in sensor_state


def test_schema_op_arguments() -> None:
    from netmon.templates import schema2

    ok = schema2._compute(  # noqa: SLF001
        {"op": "forecast_days", "total": "a", "free": "b"}, "c", None, [], schema2.SENSOR_OPS, True
    )
    assert ok["op"] == "forecast_days"
    with pytest.raises(TemplateError, match="free or used for op forecast_days"):
        schema2._compute(  # noqa: SLF001
            {"op": "forecast_days", "total": "a"}, "c", None, [], tuple(schema2.SENSOR_OPS), True
        )


def test_settings_registered_with_reasons() -> None:
    from netmon.services import settings as st

    for k, v in fc.SETTINGS.items():
        assert st.VSPHERE_LIMITS[k] == v and st.DEFAULTS[k] == v[0]
        assert 20 < len(st.VSPHERE_REASONS[k]) <= 160


# ---------------------------------------------------------------- with the database
TEMPLATE = """
schema: 2
id: qa_forecast
version: 1
name: {en: "Forecast"}
priority: 0
match: []
requires: {source: synthetic, feature: infra_servers}
queries:
  - {id: rows, kind: synthetic, interval_s: 60, rows: 5, fields: 4}
instance_sets:
  - id: vol
    name: {en: Volumes}
    query: rows
    key: key
    label: label
    attributes: [f1, f2]
    max: 10
    missing_policy: alert
    sensor:
      name: {en: "Vol {label}"}
      channels:
        - {key: used_pct, unit: "%", compute: {op: pct_used, total: f1, free: f2}, primary: true}
        - key: days_to_full
          unit: d
          compute: {op: forecast_days, total: f1, free: f2}
          warning_min: 30
          down_min: 7
"""


@pytest.fixture
def template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    (tmp_path / "qa_forecast.yaml").write_text(TEMPLATE)
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert "qa_forecast" in registry.current().service_by_id, registry.current().errors
    try:
        yield
    finally:
        registry.install(before)


@pytest.fixture
async def coll(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[InfraCollector]:
    rt.features.values["infra_servers"] = True
    c = InfraCollector(rt, clock=lambda: 1000.0)
    c.running = False
    old = rt.infra_collector
    rt.infra_collector = c
    try:
        yield c
    finally:
        rt.infra_collector = old
        await c.end()
        rt.features.values.pop("infra_servers", None)


async def _feed(rt: Any, coll: InfraCollector, b: dict[str, Any], rows: list, at: datetime) -> None:
    await coll.reload()
    targets = [t for u in coll.plan.units.values() if u.binding_id == b["id"] for t in u.targets]
    ts = at.isoformat()
    qr = QueryResult("rows", b["id"], "ok", rows=rows)
    res = CollectResult("j", "synthetic", b["device_id"], ts, ts, "ok", results=[qr])
    await wr.apply_batch(rt, [wr.WriteItem(res, targets)])
    await rt.drain()


def _rows(free_a: float, free_b: float) -> list[dict[str, Any]]:
    return [
        {"key": "a", "label": "A", "f1": 1000.0, "f2": free_a},
        {"key": "b", "label": "B", "f1": 1000.0, "f2": free_b},
    ]


@requires_db
async def test_writer_ring_status_and_sensor_forecast(
    rt: Any, admin: httpx.AsyncClient, template: None, coll: InfraCollector
) -> None:
    d = await make_device(admin, name="nas1", host="10.9.8.7")
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_forecast"})
    assert r.status_code == 201, r.text
    b = r.json()
    t0 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    await _feed(rt, coll, b, _rows(500, 500), t0)  # the sync creates the instance sensors
    listed = (await admin.get("/api/sensors", params={"device_id": d["id"]})).json()["items"]
    assert all("forecast" not in s for s in listed)  # absent until evaluated
    # A grows 10 units/day (5 days to full at day 3: 50 left / 10); B is flat
    for i, (fa, fb) in enumerate(((80, 500), (70, 500), (60, 500), (50, 500))):
        await _feed(rt, coll, b, _rows(fa, fb), t0 + timedelta(days=i, minutes=1))
    async with rt.sessionmaker() as s:
        rows = {
            r.name: r
            for r in await s.execute(
                text(
                    "SELECT s.id, s.name, s.status, s.status_message, s.state, c.last_value "
                    "FROM sensors s JOIN sensor_channels c ON c.sensor_id = s.id "
                    "AND c.key = 'days_to_full' WHERE s.device_id = :d"
                ),
                {"d": d["id"]},
            )
        }
    a, bb = rows["Vol A"], rows["Vol B"]
    assert a.last_value == 5.0 and a.status == "down", a.status_message  # < down_min 7
    assert "days_to_full" in a.status_message
    assert bb.status == "up" and bb.last_value is None  # not growing: ignored, pct is up
    assert len(a.state[fc.STATE_KEY]["days_to_full"]) == 4  # one point per day (5 feeds)
    one = (await admin.get(f"/api/sensors/{a.id}")).json()
    assert one["forecast"]["state"] == "ok" and one["forecast"]["days"] == 5.0
    other = (await admin.get(f"/api/sensors/{bb.id}")).json()["forecast"]
    assert other["state"] == "not_growing" and other["days"] is None
    assert other["text"]["he"] == "תחזית: השימוש אינו גדל"
    # a stricter setting applies at the next evaluation
    r = await admin.put("/api/settings", json={"infra_forecast_min_days": 10})
    assert r.status_code == 200, r.text
    await _feed(rt, coll, b, _rows(40, 500), t0 + timedelta(days=4, minutes=1))
    got = (await admin.get(f"/api/sensors/{a.id}")).json()["forecast"]
    assert (got["state"], got["days_of_data"]) == ("not_enough_data", 5)
    await admin.put("/api/settings", json={"infra_forecast_min_days": 3})


@requires_db
async def test_sensor_list_statements_same_with_and_without_forecasts(
    rt: Any, admin: httpx.AsyncClient, template: None, coll: InfraCollector
) -> None:
    """Network-lead condition: the list reads the stored state, no per-row work or query."""
    d = await make_device(admin, name="nas2", host="10.9.8.8")
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_forecast"})
    b = r.json()
    t0 = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    for i in range(4):
        await _feed(rt, coll, b, _rows(80 - i * 10, 500), t0 + timedelta(days=i, minutes=1))
    stmts: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        task = asyncio.current_task()
        if task is None or not task.get_name().startswith("netmon-"):
            stmts.append(statement)

    async def measured() -> tuple[int, list[dict[str, Any]]]:
        stmts.clear()
        eng = rt.engine.sync_engine
        event.listen(eng, "before_cursor_execute", count)
        try:
            r = await admin.get("/api/sensors", params={"device_id": d["id"]})
        finally:
            event.remove(eng, "before_cursor_execute", count)
        assert r.status_code == 200, r.text
        return len(stmts), r.json()["items"]

    with_fc, items = await measured()
    assert sum(1 for s in items if "forecast" in s) == 2
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "UPDATE sensors SET state = state - 'infra_forecast' - 'infra_forecast_state' "
                "WHERE device_id = :d"
            ),
            {"d": d["id"]},
        )
        await s.commit()
    without, items = await measured()
    assert all("forecast" not in s for s in items)
    assert with_fc == without, (with_fc, without)
