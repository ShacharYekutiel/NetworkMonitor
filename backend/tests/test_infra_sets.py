"""[infra-F0] F0-05 instance sets (data-model § `infra_instances` attribute refresh and Sync,
§ Rollups; design § 3.4 rules 1–6, § 4.5): the pure sync planner and attribute refresh (table
cases for every rule), then the database side through the collector's batch writer — first sync
with the cap, one `infra_sync` event for ≥ 6 additions, missing policies, whole-set
disappearance, renamed labels vs user-renamed sensors, `track: event` debounce / collapse, one
UPDATE per collection (statement counter), rollups over `channel.*`, audit actor `system` — and
the API (sets, PATCH, instances paging, monitor on / off / auto, sync now, feature OFF)."""

from __future__ import annotations

import sys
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
from netmon.infra.sets import executor as sets_exec
from netmon.infra.sets.attrs import (
    ATTR_ROW_MAX_BYTES,
    AttrTracker,
    StoredInstance,
    attributes_of,
    refresh_plan,
)
from netmon.infra.sets.plan import classify, preview_counts
from netmon.infra.sets.sync import SyncPolicy, missing_status, plan_sync, sensor_name, sync_message
from netmon.templates import registry
from tests.conftest import make_device, requires_db

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

SPEC: dict[str, Any] = {
    "id": "svc",
    "name": {"en": "Services", "he": "שירותים"},
    "query": "rows",
    "key": "name",
    "label": "label",
    "attributes": ["mode", "owner"],
    "track": ["owner"],
    "auto_add": [[{"field": "mode", "op": "equals", "value": "auto"}]],
    "exclude": [{"field": "name", "op": "prefix", "value": "skip"}],
    "max": 3,
    "missing_policy": "alert",
    "sensor": {"name": {"en": "Svc {label}", "he": "שירות {label}"}, "channels": []},
}


def _row(name: str, mode: str = "auto", label: str | None = None, **kw: Any) -> dict[str, Any]:
    return {"name": name, "label": label or name.upper(), "mode": mode, **kw}


def _policy(**kw: Any) -> SyncPolicy:
    base: dict[str, Any] = {
        "has_sensor": True,
        "auto_add_on": True,
        "auto_add": SPEC["auto_add"],
        "exclude": SPEC["exclude"],
        "max_instances": 3,
        "missing_policy": "alert",
        "missing_days": 7,
        "event_threshold": 5,
    }
    return SyncPolicy(**{**base, **kw})


def _stored(key: str, i: int, **kw: Any) -> StoredInstance:
    base: dict[str, Any] = {
        "id": i,
        "key": key,
        "label": key.upper(),
        "attributes": {"mode": "auto"},
        "present": True,
        "last_seen": T0,
    }
    return StoredInstance(**{**base, **kw})


# ---------------------------------------------------------------- pure: the sync planner
def test_first_sync_cap_and_agreement_with_preview() -> None:
    rows = [_row(n) for n in ("e", "d", "c", "b", "a")] + [
        _row("m", mode="manual"),
        _row("skip1"),
        _row("a"),  # duplicate
        {"name": "", "label": "x"},
    ]
    plan = plan_sync(SPEC, {}, rows, _policy(), T0)
    assert [(n.key, n.sensor) for n in plan.insert] == [
        ("a", True),
        ("b", True),
        ("c", True),
        ("d", False),  # rule 1: beyond max, a row without sensor ("not monitored (limit)")
        ("e", False),
        ("m", False),  # no auto_add match: a row only
    ]
    assert plan.capped == 2 and plan.added == 6 and plan.sensors_added == 3
    assert plan.dropped == {"duplicate_key": 1, "missing_key": 1, "excluded": 1}
    # the bind preview counts the same rows the same way (one classification)
    c = preview_counts(SPEC, rows, max_setting=500)
    assert (c["with_sensor"], c["capped"], c["rows_only"]) == (3, 2, 1)
    assert c["dropped"] == plan.dropped


def test_additions_event_threshold() -> None:
    p = _policy(max_instances=100)
    five = plan_sync(SPEC, {}, [_row(f"s{i}") for i in range(5)], p, T0)
    assert sync_message(five, p, "SRV1", "Services") is None  # ≤ threshold: quiet
    six = plan_sync(SPEC, {}, [_row(f"s{i}") for i in range(6)], p, T0)
    assert sync_message(six, p, "SRV1", "Services") == ("Instance sync on SRV1 (Services): 6 added")


def test_cap_event_only_when_newly_hit() -> None:
    rows = [_row(f"s{i}") for i in range(5)]
    p = _policy(max_instances=3)
    plan = plan_sync(SPEC, {}, rows, p, T0)
    assert "2 not monitored (over the limit of 3)" in (sync_message(plan, p, "D", "S") or "")
    again = _policy(max_instances=3, was_capped=2)
    assert sync_message(plan, again, "D", "S") is None


def test_existing_rows_get_sensors_when_room_appears() -> None:
    stored = {
        "a": _stored("a", 1, sensor_id=10),
        "b": _stored("b", 2),
        "c": _stored("c", 3, monitor="off"),
        "d": _stored("d", 4),
    }
    rows = [_row(k) for k in "abcd"]
    plan = plan_sync(SPEC, stored, rows, _policy(max_instances=2), T0)
    assert plan.sensors_for == [2] and plan.capped == 1  # c is "never add"; d over the cap
    assert plan.insert == []


def test_auto_add_off_and_attributes_only() -> None:
    rows = [_row("a"), _row("b")]
    off = plan_sync(SPEC, {}, rows, _policy(auto_add_on=False), T0)
    assert [n.sensor for n in off.insert] == [False, False] and off.capped == 0
    inv = plan_sync({**SPEC, "sensor": None}, {}, rows, _policy(has_sensor=False), T0)
    assert [n.sensor for n in inv.insert] == [False, False]


@pytest.mark.parametrize("policy", ["alert", "warning", "pause_after_days"])
def test_missing_policies(policy: str) -> None:
    stored = {"a": _stored("a", 1, sensor_id=10), "b": _stored("b", 2, sensor_id=11)}
    p = _policy(missing_policy=policy, missing_days=2)
    plan = plan_sync(SPEC, stored, [_row("a")], p, T0)
    assert plan.missing == [2] and plan.pause == []
    assert "1 no longer present" in (sync_message(plan, p, "D", "S") or "")
    assert missing_status(policy) == (
        ("warning" if policy == "warning" else "down"),
        "Instance no longer present",
    )
    # days later: only pause_after_days pauses, and only once
    stored["b"].present, stored["b"].missing_since = False, T0
    later = plan_sync(SPEC, stored, [_row("a")], p, T0 + timedelta(days=2))
    assert later.missing == []  # already missing: not counted again
    assert later.pause == ([2] if policy == "pause_after_days" else [])
    paused = plan_sync(
        SPEC, stored, [_row("a")], p, T0 + timedelta(days=3), sensor_paused={11: True}
    )
    assert paused.pause == []


def test_whole_set_disappearing_is_a_collection_failure() -> None:
    stored = {k: _stored(k, i) for i, k in enumerate("abc", 1)}
    plan = plan_sync(SPEC, stored, [], _policy(), T0)
    assert plan.whole_set_gone and plan.missing == [] and not plan.changed()
    assert "collection failure" in plan.result()["error"]
    # but an empty set that stays empty is an ordinary (empty) sync
    assert not plan_sync(SPEC, {}, [], _policy(), T0).whole_set_gone


def test_truncated_answer_marks_nothing_missing() -> None:
    stored = {k: _stored(k, i) for i, k in enumerate("abc", 1)}
    plan = plan_sync(SPEC, stored, [_row("a")], _policy(), T0, truncated=True)
    assert plan.missing == [] and "infra_query_max_rows" in plan.result()["error"]


def test_sensor_name() -> None:
    assert sensor_name(SPEC, "Spooler", "en") == "Svc Spooler"
    assert sensor_name(SPEC, "Spooler", "he") == "שירות Spooler"
    assert len(sensor_name(SPEC, "x" * 300, "en")) == 128


# ---------------------------------------------------------------- pure: attribute refresh
def test_attributes_caps() -> None:
    spec = {"attributes": ["a", "b", "c", "n", "t", "none"]}
    row = {"a": "x" * 300, "b": {"k": 1}, "c": [1, 2], "n": 5, "t": True, "none": None}
    attrs = attributes_of(spec, row)
    assert attrs["a"] == "x" * 256 and attrs["b"] == '{"k":1}' and attrs["c"] == "[1,2]"
    assert attrs["n"] == 5 and attrs["t"] is True and "none" not in attrs
    big = {"attributes": [f"f{i}" for i in range(16)]}
    attrs = attributes_of(big, {f"f{i}": "y" * 256 for i in range(16)})
    import json

    assert len(json.dumps(attrs, separators=(",", ":")).encode()) <= ATTR_ROW_MAX_BYTES
    assert list(attrs) == [f"f{i}" for i in range(len(attrs))]  # the last fields dropped


def test_refresh_only_changed_rows_and_last_seen_once_per_interval() -> None:
    spec = {**SPEC, "track": []}
    stored = {
        "a": _stored("a", 1),
        "b": _stored("b", 2),
        "c": _stored("c", 3, present=False, missing_since=T0, sensor_id=9),
    }
    _, kept = classify(spec, [_row("a"), _row("b", label="Bee"), _row("c"), _row("new")])
    now = T0 + timedelta(seconds=60)
    ups, evs = refresh_plan(1, spec, stored, kept, now, 3600)
    by = {u.id: u for u in ups}
    assert set(by) == {2, 3} and evs == []  # a unchanged, "new" waits for the sync
    assert by[2].label == "Bee" and by[2].old_label == "B" and by[2].last_seen == T0
    assert by[3].present and by[3].reappeared and by[3].last_seen == now
    later = T0 + timedelta(seconds=3600)
    ups, _ = refresh_plan(1, spec, stored, kept, later, 3600)
    assert {u.id for u in ups} == {1, 2} and all(not u.changed for u in ups)


def test_track_event_debounce_and_collapse() -> None:
    tr = AttrTracker()
    stored = {"db3": _stored("db3", 1, attributes={"mode": "auto", "owner": "EX1"})}

    def step(owner: str, minute: int) -> list[str]:
        _, kept = classify(SPEC, [_row("db3", owner=owner, label="DB03")])
        ups, evs = refresh_plan(7, SPEC, stored, kept, T0 + timedelta(minutes=minute), 10**6, tr)
        return [e.message() for e in evs]

    assert step("EX2", 0) == []  # first sight: pending, stored value kept
    assert stored["db3"].attributes["owner"] == "EX1"
    assert step("EX2", 1) == ["DB03: owner EX1 → EX2"]  # confirmed
    assert stored["db3"].attributes["owner"] == "EX2"
    assert step("EX1", 2) == [] and step("EX2", 3) == []  # a blip reverting: nothing
    msgs = []
    seq = ["EX1", "EX1", "EX2", "EX2", "EX1", "EX1", "EX2", "EX2"]
    for i, v in enumerate(seq):
        msgs += step(v, 10 + i)
    # IT-X15: 3 single events in the hour, then the 4th change opens the episode with one event
    assert msgs == [
        "DB03: owner EX2 → EX1",
        "DB03: owner EX1 → EX2",
        "DB03: owner changing often: 4 changes in the last hour, now EX1; "
        "further changes are summarised",
    ]
    assert step("EX2", 30) == []  # the 5th change (minute 17) was counted, not written
    assert step("EX2", 18 + 61) == [
        "DB03: owner changed 5 times in the last hour, now EX2"
    ]  # quiet for an hour: the closing event, N = 5
    assert tr.episodes == {} and tr.flush() == []


def _flap(tr: AttrTracker, stored: dict[str, Any], values: list[str], start: int) -> list[str]:
    """Each value confirmed by two collections a minute apart; the event messages."""
    out = []
    for i, v in enumerate(values):
        for j in range(2):
            _, kept = classify(SPEC, [_row("db3", owner=v, label="DB03")])
            at = T0 + timedelta(minutes=start + 2 * i + j)
            out += [e.message() for e in refresh_plan(7, SPEC, stored, kept, at, 10**6, tr)[1]]
    return out


def test_track_event_episode_across_a_restart_and_a_graceful_stop() -> None:
    stored = {"db3": _stored("db3", 1, attributes={"mode": "auto", "owner": "A"})}
    tr = AttrTracker()
    msgs = _flap(tr, stored, ["B", "A", "B", "A"], 0)
    assert len(msgs) == 4 and msgs[3].startswith("DB03: owner changing often: 4 changes")
    assert tr.flush() == []  # nothing suppressed yet: the opening event says it all
    assert list(tr.episodes) == [(7, "db3", "owner")]
    # a restart (new tracker) right after the opening event: no second opening; the next
    # changes are counted afresh (3 single events, the 4th opens a new episode)
    tr2 = AttrTracker()
    msgs = _flap(tr2, stored, ["B", "A", "B", "A"], 10)
    assert msgs[:3] == ["DB03: owner A → B", "DB03: owner B → A", "DB03: owner A → B"]
    assert "changing often" in msgs[3] and len(msgs) == 4
    # a suppressed change, then a graceful stop: the closing event, once
    assert _flap(tr2, stored, ["B"], 20) == []
    closing = tr2.flush()
    assert [e.message() for e in closing] == ["DB03: owner changed 5 times in the last hour, now B"]
    assert tr2.flush() == [] and tr2.episodes == {}
    # three changes or fewer: exactly as before
    tr3 = AttrTracker()
    stored3 = {"db3": _stored("db3", 1, attributes={"mode": "auto", "owner": "A"})}
    msgs = _flap(tr3, stored3, ["B", "A", "B"], 0)
    assert msgs == ["DB03: owner A → B", "DB03: owner B → A", "DB03: owner A → B"]
    assert tr3.episodes == {} and tr3.flush() == []


# ---------------------------------------------------------------- with the database
SETS_TEMPLATE = """
schema: 2
id: qa_sets
version: 1
name: {en: "Sets"}
priority: 0
match: []
requires: {source: synthetic, feature: infra_servers}
queries:
  - {id: rows, kind: synthetic, interval_s: 60, rows: 5, fields: 4}
instance_sets:
  - id: svc
    name: {en: Services, he: שירותים}
    query: rows
    key: key
    label: label
    attributes: [f1, f2]
    track: [f2]
    auto_add: [[{field: f1, op: gt, value: 10}]]
    exclude: [{field: key, op: prefix, value: skip}]
    max: 3
    missing_policy: alert
    sensor:
      name: {en: "Svc {label}", he: "שירות {label}"}
      channels: [{key: v, from: f1, warning_max: 90}]
  - id: inv
    name: {en: Inventory}
    query: rows
    key: key
    label: label
    attributes: [f1]
    max: 10
    missing_policy: pause_after_days
    missing_days: 2
rollups:
  - id: hot
    name: {en: "Hot"}
    set: svc
    list_field: label
    channels:
      - key: n
        compute: {op: count_where, where: {field: channel.v, op: gt, value: 50}}
        warning_max: 0
      - key: top
        compute: {op: max, field: channel.v}
"""


@pytest.fixture
def sets_template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    (tmp_path / "qa_sets.yaml").write_text(SETS_TEMPLATE)
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert "qa_sets" in registry.current().service_by_id, registry.current().errors
    try:
        yield
    finally:
        registry.install(before)


@pytest.fixture
async def coll(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[InfraCollector]:
    rt.features.values["infra_servers"] = True
    rt.features.values["audit"] = True
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = False  # driven by the tests through the writer, no background work
    old = rt.infra_collector
    rt.infra_collector = c
    try:
        yield c
    finally:
        rt.infra_collector = old
        await c.end()
        for f in ("infra_servers", "audit"):
            rt.features.values.pop(f, None)


async def _q(rt: Any, sql: str, **p: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        return [dict(r._mapping) for r in await session.execute(text(sql), p)]  # noqa: SLF001


def _rows(n: int, *, f1: float = 60.0, prefix: str = "i", **extra: Any) -> list[dict[str, Any]]:
    return [
        {"key": f"{prefix}{i}", "label": f"Item {prefix}{i:04d}", "f1": f1, "f2": "a", **extra}
        for i in range(n)
    ]


async def _feed(
    rt: Any,
    coll: InfraCollector,
    b: dict[str, Any],
    rows: list[dict[str, Any]],
    at: datetime,
    *,
    status: str = "ok",
    truncated: bool = False,
) -> None:
    """One collection result of the binding's `rows` query through the batch writer, with the
    targets the collector's plan gives (instance sensors appear after a sync)."""
    await coll.reload()
    targets = [t for u in coll.plan.units.values() if u.binding_id == b["id"] for t in u.targets]
    ts = at.isoformat()
    qr = QueryResult("rows", b["id"], status, rows=rows, truncated=truncated)
    res = CollectResult("j", "synthetic", b["device_id"], ts, ts, "ok", results=[qr])
    await wr.apply_batch(rt, [wr.WriteItem(res, targets)])
    await rt.drain()


async def _bind(admin: httpx.AsyncClient, name: str = "srv1") -> dict[str, Any]:
    d = await make_device(admin, name=name, host="10.9.9.9")
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_sets"})
    assert r.status_code == 201, r.text
    return r.json()


async def _sensors(rt: Any, device_id: int) -> dict[str, dict[str, Any]]:
    rows = await _q(
        rt,
        "SELECT id, name, status, status_message, enabled, config FROM sensors "
        "WHERE device_id = :d",
        d=device_id,
    )
    return {r["name"]: r for r in rows}


async def _sets(admin: httpx.AsyncClient, b: dict[str, Any]) -> dict[str, dict[str, Any]]:
    r = await admin.get(f"/api/bindings/{b['id']}/sets")
    assert r.status_code == 200, r.text
    return {s["set_key"]: s for s in r.json()["items"]}


@requires_db
async def test_sync_through_the_writer(
    rt: Any, admin: httpx.AsyncClient, sets_template: None, coll: InfraCollector
) -> None:
    b = await _bind(admin)
    rows = _rows(8) + [{"key": "skipme", "label": "S", "f1": 60, "f2": "a"}]
    rows += [{"key": "cold", "label": "Cold", "f1": 1, "f2": "a"}]
    await _feed(rt, coll, b, rows, T0)
    sets = await _sets(admin, b)
    svc, inv = sets["svc"], sets["inv"]
    # rule 1: 3 sensors (max), 5 capped rows, 1 row only (no match), 1 excluded
    assert svc["counts"] == {"present": 9, "missing": 0, "monitored": 3, "ignored": 0, "new": 9}
    # [ש5] the next sync is due one sync interval after this one
    last = datetime.fromisoformat(svc["last_sync_at"])
    nxt = datetime.fromisoformat(svc["next_sync_at"])
    assert nxt - last == timedelta(seconds=svc["sync_interval_s"])
    assert svc["capped"] and svc["last_sync_result"]["capped"] == 5
    assert svc["last_sync_result"]["added"] == 9 and svc["name"]["he"] == "שירותים"
    assert inv["counts"]["present"] == 10 and inv["counts"]["monitored"] == 0  # attributes only
    s = await _sensors(rt, b["device_id"])
    inst = sorted(n for n in s if n.startswith("Svc "))
    assert inst == ["Svc Item i0000", "Svc Item i0001", "Svc Item i0002"]
    assert all(s[n]["status"] == "unknown" for n in inst)  # rule 2: unknown until a result
    # rule 3: one event per sync, not one per instance; audit with actor system
    evs = await _q(rt, "SELECT message FROM events WHERE kind = 'infra_sync' ORDER BY id")
    assert [e["message"] for e in evs] == [
        "Instance sync on srv1 (Services): 9 added, 5 not monitored (over the limit of 3)",
        "Instance sync on srv1 (Inventory): 10 added",
    ]
    aud = await _q(
        rt, "SELECT actor_type, entity_id FROM audit_log WHERE action = 'infra_set.sync'"
    )
    assert {(a["actor_type"], a["entity_id"]) for a in aud} == {
        ("system", svc["id"]),
        ("system", inv["id"]),
    }
    # the next collection feeds the instance sensors and the rollup over channel.v
    await _feed(rt, coll, b, rows, T0 + timedelta(seconds=60))
    s = await _sensors(rt, b["device_id"])
    assert s["Svc Item i0000"]["status"] == "up"
    assert s["Hot"]["status"] == "warning", s["Hot"]  # 3 instance values > 50
    chans = await _q(
        rt,
        "SELECT key, last_value FROM sensor_channels WHERE sensor_id = :s ORDER BY key",
        s=s["Hot"]["id"],
    )
    assert chans == [{"key": "n", "last_value": 3.0}, {"key": "top", "last_value": 60.0}]
    assert "Item i0000" in s["Hot"]["status_message"]
    # rule 4: i1 disappears at the next sync (an hour later); a missing instance's sensor is down
    later = T0 + timedelta(hours=1, seconds=60)
    await _feed(rt, coll, b, [r for r in rows if r["key"] != "i1"], later)
    s = await _sensors(rt, b["device_id"])
    assert s["Svc Item i0001"]["status"] == "down"
    assert s["Svc Item i0001"]["status_message"] == "Instance no longer present"
    sets = await _sets(admin, b)
    assert sets["svc"]["counts"]["missing"] == 1 and sets["svc"]["last_sync_result"]["removed"] == 1
    assert sets["svc"]["counts"]["new"] == 0  # [ש5] a sync that adds nothing clears "new"
    # whole set gone: a collection failure, nothing marked missing
    await _feed(rt, coll, b, [], later + timedelta(hours=1, seconds=60))
    sets = await _sets(admin, b)
    assert sets["svc"]["counts"]["missing"] == 1
    assert "collection failure" in sets["svc"]["last_sync_result"]["error"]
    # pause_after_days on the attributes-only set has no sensors to pause: rows stay
    assert sets["inv"]["counts"]["present"] + sets["inv"]["counts"]["missing"] == 10


@requires_db
async def test_graceful_stop_writes_the_closing_event_once(
    rt: Any, admin: httpx.AsyncClient, sets_template: None, coll: InfraCollector
) -> None:
    """IT-X15 / IT-X24: an open episode that suppressed a change is closed by the writer's
    final stop (`InfraCollector.end()` only): a queue resize while running and any other stop
    write nothing; a second `end()` writes nothing more."""
    b = await _bind(admin)
    await _feed(rt, coll, b, _rows(1), T0)  # the sync: instance i0 with f2 = "a"
    minute = 1
    for v in ["b", "a", "b", "a", "b"]:  # 5 confirmed changes within the hour
        for _ in range(2):
            await _feed(rt, coll, b, _rows(1, f2=v), T0 + timedelta(minutes=minute))
            minute += 1

    async def messages() -> list[str]:
        rows = await _q(
            rt, "SELECT message FROM events WHERE kind = 'infra_attr_change' ORDER BY id"
        )
        return [r["message"] for r in rows]

    before = await messages()
    assert len(before) == 4 and "changing often: 4 changes" in before[3]
    # a queue-size change while running replaces the writer: not a final stop
    coll.running = True
    first_writer = coll.writer
    r = await admin.put("/api/settings", json={"infra_result_queue_max": 500})
    assert r.status_code == 200, r.text
    await coll.load_settings()
    assert coll.writer is not first_writer and coll.writer.stats.queue_max == 500
    assert await messages() == before
    # any other stop of a writer (not final), whatever the collector's state
    coll.running = False
    await coll.writer.stop()
    await first_writer.stop()
    assert await messages() == before
    await coll.end()  # feature OFF / shutdown: the one final stop
    after = await messages()
    assert after[4:] == ["Item i0000: f2 changed 5 times in the last hour, now b"]
    await coll.end()  # a second stop writes nothing more
    assert await messages() == after


@requires_db
async def test_instance_sensor_names_in_the_creators_language(
    rt: Any, admin: httpx.AsyncClient, sets_template: None, coll: InfraCollector
) -> None:
    """Names in the language of the account that created the binding; English when that
    account no longer exists (created_by set to NULL by the user's deletion)."""
    users = []
    for name in ("heb1", "heb2"):
        r = await admin.post(
            "/api/users", json={"username": name, "password": f"pw-{name}-secret", "role": "admin"}
        )
        assert r.status_code == 201, r.text
        users.append(r.json()["id"])
    bs = []
    for i, uid in enumerate(users):
        d = await make_device(admin, name=f"srv{i}", host=f"10.9.8.{i + 1}")
        r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_sets"})
        assert r.status_code == 201, r.text
        bs.append(r.json())
        async with rt.sessionmaker() as session:
            await session.execute(
                text("UPDATE users SET language = 'he' WHERE id = :u"), {"u": uid}
            )
            await session.execute(
                text("UPDATE template_bindings SET created_by = :u WHERE id = :b"),
                {"u": uid, "b": bs[-1]["id"]},
            )
            await session.commit()
    assert (await admin.delete(f"/api/users/{users[1]}")).status_code in (200, 204)
    gone = await _q(rt, "SELECT created_by FROM template_bindings WHERE id = :b", b=bs[1]["id"])
    assert gone == [{"created_by": None}]
    for b in bs:
        await _feed(rt, coll, b, _rows(1), T0)
    he = await _sensors(rt, bs[0]["device_id"])
    en = await _sensors(rt, bs[1]["device_id"])
    assert "שירות Item i0000" in he and "Svc Item i0000" not in he
    assert "Svc Item i0000" in en  # the creator's account no longer exists: English


@requires_db
async def test_label_rename_respects_user_rename(
    rt: Any, admin: httpx.AsyncClient, sets_template: None, coll: InfraCollector
) -> None:
    b = await _bind(admin)
    rows = _rows(2)
    await _feed(rt, coll, b, rows, T0)
    s = await _sensors(rt, b["device_id"])
    user_renamed = s["Svc Item i0001"]["id"]
    async with rt.sessionmaker() as session:
        await session.execute(
            text("UPDATE sensors SET name = 'Mine' WHERE id = :i"), {"i": user_renamed}
        )
        await session.commit()
    rows = [{**r, "label": r["label"] + " new"} for r in rows]
    await _feed(rt, coll, b, rows, T0 + timedelta(seconds=60))  # refresh, not a sync
    s = await _sensors(rt, b["device_id"])
    assert "Svc Item i0000 new" in s and "Mine" in s  # rule 5
    labels = await _q(rt, "SELECT label FROM infra_instances ORDER BY label")
    assert {x["label"] for x in labels} == {"Item i0000 new", "Item i0001 new"}


@requires_db
async def test_one_update_per_collection_at_5000_rows(
    rt: Any, admin: httpx.AsyncClient, sets_template: None, coll: InfraCollector
) -> None:
    b = await _bind(admin)
    await _feed(rt, coll, b, _rows(5000, f1=1), T0)  # first sync: rows only (no match)
    n = await _q(rt, "SELECT count(*) AS n FROM infra_instances")
    assert n[0]["n"] == 10_000  # two sets over the same query
    stmts: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        stmts.append(statement)

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", count)
    try:
        await _feed(rt, coll, b, _rows(5000, f1=2), T0 + timedelta(seconds=60))
    finally:
        event.remove(eng, "before_cursor_execute", count)
    updates = [x for x in stmts if x.lstrip().upper().startswith("UPDATE INFRA_INSTANCES")]
    assert len(updates) == 1, updates
    assert len(stmts) < 40, stmts  # bounded, independent of the row count
    attrs = await _q(rt, "SELECT DISTINCT attributes->>'f1' AS f1 FROM infra_instances")
    assert attrs == [{"f1": "2.0"}] or attrs == [{"f1": "2"}]


@requires_db
async def test_sync_with_six_additions_and_cap_raise(
    rt: Any, admin: httpx.AsyncClient, sets_template: None, coll: InfraCollector
) -> None:
    b = await _bind(admin)
    await _feed(rt, coll, b, _rows(3), T0)
    sets = await _sets(admin, b)
    r = await admin.patch(f"/api/infra/sets/{sets['svc']['id']}", json={"max_instances": 20})
    assert r.status_code == 200, r.text
    await admin.post(f"/api/bindings/{b['id']}/sync")
    # QA D5: the forced sync takes a collection that started after the request
    later = datetime.now(UTC) + timedelta(seconds=1)
    await _feed(rt, coll, b, _rows(3) + _rows(6, prefix="n"), later)
    sets = await _sets(admin, b)
    assert sets["svc"]["counts"]["monitored"] == 9 and not sets["svc"]["capped"]
    evs = await _q(
        rt, "SELECT message FROM events WHERE kind = 'infra_sync' AND message LIKE '%Services%'"
    )
    assert [e["message"] for e in evs][-1] == "Instance sync on srv1 (Services): 6 added"


@requires_db
async def test_api_instances_monitor_and_patch(
    rt: Any,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    sets_template: None,
    coll: InfraCollector,
) -> None:
    b = await _bind(admin)
    await _feed(rt, coll, b, _rows(7), T0)
    sid = (await _sets(admin, b))["svc"]["id"]
    # paging by label with keyset cursors (viewer)
    seen: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 3}
        if cursor:
            params["cursor"] = cursor
        r = await viewer.get(f"/api/infra/sets/{sid}/instances", params=params)
        assert r.status_code == 200, r.text
        seen += [i["label"] for i in r.json()["items"]]
        cursor = r.json()["next_cursor"]
        if not cursor:
            break
    assert seen == [f"Item i{i:04d}" for i in range(7)]
    r = await viewer.get(f"/api/infra/sets/{sid}/instances", params={"q": "i0006"})
    item = r.json()["items"][0]
    assert item["key"] == "i6" and item["sensor_id"] is None and item["status"] is None
    assert set(item) == {
        "id", "key", "label", "attributes", "present", "first_seen", "last_seen",
        "missing_since", "new", "monitor", "sensor_id", "status",
    }  # fmt: skip
    assert item["new"] is True  # [ש5] first seen by the latest sync
    # monitor on: a sensor now, even above max
    url = f"/api/infra/sets/{sid}/instances/{item['id']}/monitor"
    assert (await viewer.post(url, json={"monitor": "on"})).status_code == 403
    r = await admin.post(url, json={"monitor": "on"})
    assert r.status_code == 200 and r.json()["sensor_id"] is not None, r.text
    sensor_id = r.json()["sensor_id"]
    r = await admin.post(url, json={"monitor": "off"})
    assert r.json()["monitor"] == "off" and r.json()["status"] == "paused"
    rows = await _q(rt, "SELECT enabled FROM sensors WHERE id = :i", i=sensor_id)
    assert rows == [{"enabled": False}]  # paused, nothing deleted
    r = await admin.post(url, json={"monitor": "auto"})
    assert r.json()["monitor"] == "auto" and r.json()["status"] == "unknown"
    # PATCH: validation, null = back to the template's rules, audit
    p = f"/api/infra/sets/{sid}"
    bad = await admin.patch(p, json={"rules": [[{"field": "f1", "op": "nope", "value": 1}]]})
    assert bad.status_code == 422, bad.text
    assert (await admin.patch(p, json={"max_instances": 10**6})).status_code == 422
    assert (await admin.patch(p, json={"sync_interval_s": 60})).status_code == 422
    r = await admin.patch(
        p,
        json={"rules": [[{"field": "f1", "op": "gt", "value": 100}]], "missing_policy": "warning"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["rules"] == [[{"field": "f1", "op": "gt", "value": 100.0}]]
    assert r.json()["template_rules"] == [[{"field": "f1", "op": "gt", "value": 10.0}]]
    r = await admin.patch(p, json={"rules": None})
    assert r.json()["rules"] is None and r.json()["missing_policy"] == "warning"
    aud = await _q(rt, "SELECT count(*) AS n FROM audit_log WHERE action = 'infra_set.update'")
    assert aud[0]["n"] == 2
    aud = await _q(
        rt, "SELECT count(*) AS n FROM audit_log WHERE action = 'infra_instance.monitor'"
    )
    assert aud[0]["n"] == 3
    # sync now: due at the next collection
    assert (await admin.post(f"/api/bindings/{b['id']}/sync")).status_code == 202
    assert (await _sets(admin, b))["svc"]["last_sync_at"] is None


@requires_db
async def test_set_endpoints_off(
    rt: Any, admin: httpx.AsyncClient, sets_template: None, coll: InfraCollector
) -> None:
    b = await _bind(admin)
    await _feed(rt, coll, b, _rows(1), T0)
    sid = (await _sets(admin, b))["svc"]["id"]
    rt.features.values["infra_servers"] = False
    for method, path in (
        ("GET", f"/api/bindings/{b['id']}/sets"),
        ("POST", f"/api/bindings/{b['id']}/sync"),
        ("PATCH", f"/api/infra/sets/{sid}"),
        ("GET", f"/api/infra/sets/{sid}/instances"),
    ):
        r = await admin.request(method, path, json={} if method != "GET" else None)
        assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled", path
    assert (await admin.get("/api/infra/sets/999999/instances")).status_code == 409


@requires_db
async def test_infra_instances_frame_debounced(
    rt: Any, admin: httpx.AsyncClient, sets_template: None, coll: InfraCollector
) -> None:
    import asyncio

    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    try:
        n = sets_exec.notifier_for(rt)
        for t in n.timers.values():
            t.cancel()
        n.timers.clear()
        n.last.clear()
        n.pending.clear()
        b = await _bind(admin)
        await _feed(rt, coll, b, _rows(2), T0)

        def frames() -> list[dict[str, Any]]:
            out = []
            while not q.empty():
                m = q.get_nowait()
                if m.get("type") == "infra.instances":
                    out.append(m["data"])
            return out

        # the first set's change goes out at once; the second set of the same binding within
        # 5 s is held back (debounce per binding) and sent when the 5 s are over
        assert frames() == [
            {"binding_id": b["id"], "set_key": "svc", "added": 2, "removed": 0, "changed": 0}
        ]
        assert n.pending == {(b["id"], "inv"): {"added": 2, "removed": 0, "changed": 0}}
        assert b["id"] in n.timers
        await _feed(rt, coll, b, _rows(2, f1=70), T0 + timedelta(seconds=60))
        assert frames() == []  # still within the 5 s: summed
        n.timers.pop(b["id"]).cancel()
        n.flush(b["id"])  # what the timer does
        got = frames()
        assert {(f["set_key"], f["added"], f["changed"]) for f in got} == {
            ("inv", 2, 2),
            ("svc", 0, 2),
        }
    finally:
        rt.hub.listeners.remove(q)


INV_ONLY = """
schema: 2
id: qa_inv
version: 1
name: {en: "Inventory only"}
priority: 0
match: []
requires: {source: synthetic, feature: infra_servers}
queries:
  - {id: rows, kind: synthetic, interval_s: 60, rows: 4, fields: 3}
instance_sets:
  - id: inv
    name: {en: Inventory}
    query: rows
    key: key
    label: label
    attributes: [f1]
    max: 10
    missing_policy: alert
"""


@requires_db
async def test_attributes_only_set_through_the_collector(
    rt: Any, admin: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No sensor reads the set's query: the collector still schedules it (be0fa5d) and the
    writer syncs the set and refreshes its attributes at every collection."""
    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    (tmp_path / "qa_inv.yaml").write_text(INV_ONLY)
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    rt.features.values["infra_servers"] = True
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = True
    c.writer.start()
    old = rt.infra_collector
    rt.infra_collector = c
    try:
        d = await make_device(admin, name="inv1", host="10.9.9.8")
        r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "qa_inv"})
        assert r.status_code == 201, r.text
        await c.idle()
        await c.reload()
        assert await c.run_due() == 1
        await c.writer.flush()
        await rt.drain()
        rows = await _q(rt, "SELECT key, attributes FROM infra_instances ORDER BY key")
        assert [x["key"] for x in rows] == ["i0", "i1", "i2", "i3"]
        first = await _q(rt, "SELECT last_sync_at FROM infra_instance_sets")
        now[0] += 61  # the next collection refreshes; the sync keeps its own interval
        assert await c.run_due() == 1
        await c.writer.flush()
        await rt.drain()
        assert c.jobs_run == 2
        assert await _q(rt, "SELECT last_sync_at FROM infra_instance_sets") == first
        sets = (await admin.get(f"/api/bindings/{r.json()['id']}/sets")).json()["items"]
        assert sets[0]["counts"] == {
            "present": 4, "missing": 0, "monitored": 0, "ignored": 0, "new": 4,
        }  # fmt: skip
    finally:
        rt.infra_collector = old
        await c.end()
        rt.features.values.pop("infra_servers", None)
        registry.install(before)
