"""[infra-S2] S2-06 vendor events (data-model § Vendor events; architecture § IT.7.9): rows of a
query declaring `events` become `infra_vendor_event` rows (message shape, control characters
stripped, secret patterns redacted, ≤ 300 characters, `new_status` from `level_map`, severity
while [severity] is ON), at most `infra_vendor_events_max_per_poll` per collection plus one
summary naming the rest (cap 0 → only the summary), not written twice for a result served again,
nothing while `infra_storage` is OFF; and the lead's condition: a notification rule fires for a
critical vendor event through the events sensor's status change."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.clock import FakeClock
from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import CollectResult, QueryResult
from netmon.infra.storage import events as st_events
from tests.conftest import make_device, requires_db
from tests.grouping_helpers import Box, channel, rule, tick


def real_snapshot() -> dict[str, Any]:
    """The `netapp_ontap` binding snapshot exactly as a bind stores it (`resolve.resolve` with
    the template's default params) — never hand-built (QA defect: the shape was wrong)."""
    from netmon.infra.bindings import resolve
    from netmon.infra.bindings import service as svc
    from netmon.templates import registry

    t = registry.current().service_by_id["netapp_ontap"]
    return svc.snapshot_or_error(t, resolve.validate_params(t, {}), 10_000_000)


SNAPSHOT = real_snapshot()
EVENTS = next(q["events"] for q in SNAPSHOT["queries"] if q["id"] == "ems")
DECL = st_events.Declaration.of("ems", EVENTS)
SENSOR_DEF = {
    "id": "ems",
    "query": "ems",
    "channels": [
        {
            "key": "critical",
            "compute": {
                "op": "count_where",
                "where": [{"field": "severity", "op": "equals", "value": "emergency"}],
            },
            "down_max": 0,
        }
    ],
}


def _row(i: int, sev: str = "error", msg: str = "a disk failed") -> dict[str, Any]:
    t = datetime(2026, 12, 4, 10, 0, tzinfo=UTC) + timedelta(seconds=i)
    return {
        "time": t.isoformat(),
        "severity": sev,
        "name": f"disk.fail.{i}",
        "text": msg,
        "node": "node-01",
    }


# ---------------------------------------------------------------- pure
def test_message_and_levels() -> None:
    assert DECL is not None and DECL.prefix == "EMS"
    assert (
        st_events.message_of(DECL, _row(1)) == "EMS warning disk.fail.1 on node-01: a disk failed"
    )
    assert st_events.level_of(DECL, _row(1, "EMERGENCY")) == "critical"  # case-insensitive
    assert st_events.level_of(DECL, _row(1, "notice")) == "info"  # not listed: info
    redacted = st_events.message_of(DECL, _row(1, msg="login failed password=xyz\x07\nnext"))
    assert "xyz" not in redacted and "\x07" not in redacted and "\n" not in redacted
    long = st_events.message_of(DECL, _row(1, msg="x" * 1000))
    assert len(long) == st_events.MESSAGE_MAX
    keep, rest = st_events.pick(DECL, [_row(i) for i in range(5)] + [_row(9, "alert")], 2)
    assert [r["name"] for r in keep] == ["disk.fail.4", "disk.fail.9"] and rest == 4
    assert st_events.pick(DECL, [_row(1)], 0) == ([], 1)
    at = datetime(2026, 12, 4, 10, 0, 5, tzinfo=UTC)
    assert st_events.time_of(DECL, _row(1), at) == at - timedelta(seconds=4)
    assert st_events.time_of(DECL, _row(60), at) == at  # in the future: the collection time
    assert st_events.Declaration.of("ems", {"time": "t"}) is None  # incomplete: ignored


# ---------------------------------------------------------------- with the database
@pytest.fixture
async def storage(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_storage"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_storage", None)
        await admin.put("/api/settings", json={"infra_vendor_events_max_per_poll": 100})


async def _setup(rt: Any, admin: httpx.AsyncClient, name: str) -> dict[str, int]:
    d = await make_device(admin, name=name)
    resolved = SNAPSHOT
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'netapp_ontap', 1, "
                    "'builtin', CAST(:r AS jsonb), repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"], "r": json.dumps(resolved)},
            )
        ).scalar_one()
        sid = (
            await s.execute(
                text(
                    "INSERT INTO sensors (device_id, name, type, config, status, status_message) "
                    "VALUES (:d, 'EMS', 'storage_api', CAST(:c AS jsonb), 'up', '') RETURNING id"
                ),
                {
                    "d": d["id"],
                    "c": json.dumps({"binding_id": b, "query": "ems", "sensor": "ems"}),
                },
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO sensor_channels (sensor_id, key, unit, down_max, status) "
                "VALUES (:s, 'critical', '', 0, 'up')"
            ),
            {"s": sid},
        )
        await s.commit()
    return {"device": d["id"], "binding": int(b), "sensor": int(sid)}


async def _feed(rt: Any, ids: dict[str, int], rows: list[dict[str, Any]], cursor: str) -> None:
    at = datetime.now(UTC).isoformat()
    q = QueryResult("ems", ids["binding"], "ok", rows=rows, cursor={"value": cursor})
    res = CollectResult("j", "storage_api", ids["device"], at, at, "ok", results=[q])
    t = fw.Target(ids["sensor"], "sensor", "ems", binding_id=ids["binding"], definition=SENSOR_DEF)
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[t])])
    await rt.drain()


async def _vendor(rt: Any, device_id: int) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text(
                "SELECT message, new_status, sensor_id, severity FROM events "
                "WHERE kind = 'infra_vendor_event' AND device_id = :d ORDER BY time, id"
            ),
            {"d": device_id},
        )
        return [dict(r._mapping) for r in rows]  # noqa: SLF001


@requires_db
async def test_cap_summary_and_no_duplicates(rt: Any, storage: httpx.AsyncClient) -> None:
    ids = await _setup(rt, storage, "nas1")
    await _feed(rt, ids, [_row(i) for i in range(250)], "c1")
    got = await _vendor(rt, ids["device"])
    assert len(got) == 101
    summary = [g for g in got if "more events" in g["message"]]
    assert [g["message"] for g in summary] == [
        "EMS: 150 more events in this collection, not stored individually"
    ]
    assert all(g["sensor_id"] == ids["sensor"] for g in got)
    assert {g["new_status"] for g in got if g not in summary} == {"warning"}
    # the same result again (same cursor: e.g. served from the result cache): nothing new
    await _feed(rt, ids, [_row(i) for i in range(250)], "c1")
    assert len(await _vendor(rt, ids["device"])) == 101
    # cap 0: only the summary
    await storage.put("/api/settings", json={"infra_vendor_events_max_per_poll": 0})
    await _feed(rt, ids, [_row(i) for i in range(300, 305)], "c2")
    got = await _vendor(rt, ids["device"])
    assert len(got) == 102 and got[-1]["message"].startswith("EMS: 5 more events")
    # redaction through the writer
    await storage.put("/api/settings", json={"infra_vendor_events_max_per_poll": 100})
    await _feed(rt, ids, [_row(400, msg="auth failed password=xyz token=abc123")], "c3")
    # found by its name, not as the last by time: the row keeps its own (past) vendor time, older
    # than the c2 summary stored at the collection time (the wall clock passed the fixed row times)
    got = await _vendor(rt, ids["device"])
    assert len(got) == 103
    last = next(g["message"] for g in got if "disk.fail.400" in g["message"])
    assert "xyz" not in last and "abc123" not in last and last.startswith("EMS warning")


@requires_db
async def test_nothing_written_while_off(rt: Any, admin: httpx.AsyncClient) -> None:
    ids = await _setup(rt, admin, "nas2")
    await _feed(rt, ids, [_row(1, "emergency")], "c1")
    assert await _vendor(rt, ids["device"]) == []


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
async def test_rule_fires_through_the_events_sensor(
    rt: Any, storage: httpx.AsyncClient, box: tuple[Box, FakeClock]
) -> None:
    """Lead ruling on condition (3): alert rules act on the events sensor's status, not on the
    event rows; a critical vendor event makes the sensor down and the rule (all sensors) fires."""
    sender, clock = box
    await storage.put("/api/settings", json={"feature_alert_severity_enabled": True})
    mail = await channel(storage, "mail")
    await rule(storage, [mail])
    ids = await _setup(rt, storage, "nas3")
    await _feed(rt, ids, [_row(1, "emergency", "node panic")], "c1")
    await tick(rt, clock, 40)
    assert sender.log() == [("mail", "problem", ids["sensor"])], sender.log()
    ev = (await _vendor(rt, ids["device"]))[0]
    assert ev["new_status"] == "down" and ev["message"].startswith("EMS critical")
    assert ev["severity"] is not None  # resolved by the [severity] rules while ON
    await storage.put("/api/settings", json={"feature_alert_severity_enabled": False})


# ---------------------------------------------------------------- the real path (QA defect)
@requires_db
async def test_real_binding_writes_vendor_events(
    rt: Any, storage: httpx.AsyncClient, ontap_mock_factory: Any
) -> None:
    """A `netapp_ontap` binding made through the API (its real snapshot) against the ONTAP mock:
    new EMS events become `infra_vendor_event` rows, once each (QA defect on S2-06: the
    declarations were read from a path the snapshot does not have)."""
    from netmon.infra.collector.runtime import InfraCollector

    mock = ontap_mock_factory()
    d = await make_device(storage, name="ontap-ems", host=mock.host, infra_kind="service")
    cred = {"username": mock.username("ro"), "password": mock.password, "port": mock.port,
            "verify_tls": True, "ca_pem": mock.ca_pem}  # fmt: skip
    r = await storage.put(
        f"/api/devices/{d['id']}/node-credentials/storage_api", json={"credentials": cred}
    )
    assert r.status_code == 200, r.text
    r = await storage.post(
        f"/api/devices/{d['id']}/bindings", json={"template_id": "netapp_ontap", "storage": {}}
    )
    assert r.status_code == 201, r.text
    async with rt.sessionmaker() as s:
        decls = await st_events.declarations(s, [r.json()["id"]])
    assert (
        list(decls) == [(r.json()["id"], "ems")] and decls[(r.json()["id"], "ems")].prefix == "EMS"
    )
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = True
    await c.load_settings()
    c.writer.start()
    old = rt.infra_collector
    rt.infra_collector = c

    async def cycle() -> None:
        await c.reload()
        await c.idle()
        now[0] += 4000
        await c.reload()
        await c.run_due()
        await c.writer.flush()
        await rt.drain()

    try:
        await cycle()  # the first collection: the cursor starts
        before = len(await _vendor(rt, d["id"]))
        mock.add_ems(
            {"severity": "error", "name": "qa.disk.slow", "log_message": "disk slow",
             "node": "node-01"},
            {"severity": "emergency", "name": "qa.node.panic", "log_message": "panic",
             "node": "node-02"},
        )  # fmt: skip
        await cycle()
        got = await _vendor(rt, d["id"])
        new = [g["message"] for g in got[before:]]
        assert "EMS warning qa.disk.slow on node-01: disk slow" in new, new
        assert "EMS critical qa.node.panic on node-02: panic" in new, new
        await cycle()  # nothing new: no duplicate
        assert len(await _vendor(rt, d["id"])) == len(got)
    finally:
        rt.infra_collector = old
        await c.end()
