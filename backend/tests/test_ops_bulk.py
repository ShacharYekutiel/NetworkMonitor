"""[ops] The sensor bulk kinds, `sensors.create_many` and `event_rules.enable_many` (backend-1
conversions): batches of `operations_sensor_batch_size`, the same audit rows as the synchronous
endpoints, `gone` / `unchanged` / `not_started`, cancel between batches, a failing batch,
"Run again"; and the synchronous endpoints' ceiling as a setting (`422` with `max` /
`use_kind`)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.operations.kinds import sensors as kinds_sensors
from netmon.runtime import Runtime
from tests.conftest import make_device, make_sensor, requires_db
from tests.test_ops_api import wait_state

pytestmark = requires_db


async def start(c: httpx.AsyncClient, kind: str, **params: Any) -> httpx.Response:
    return await c.post(
        "/api/operations", json={"kind": kind, "request_id": str(uuid.uuid4()), "params": params}
    )


async def audit_count(rt: Runtime, action: str) -> int:
    async with rt.sessionmaker() as s:
        return int(
            (
                await s.execute(
                    text("SELECT count(*) FROM audit_log WHERE action = :a"), {"a": action}
                )
            ).scalar()
            or 0
        )


@pytest.fixture
async def setup(rt: Runtime, admin: httpx.AsyncClient) -> dict[str, Any]:
    r = await admin.put(
        "/api/settings", json={"feature_audit_enabled": True, "operations_sensor_batch_size": 10}
    )
    assert r.status_code == 200, r.text
    dev = await make_device(admin, name="sw1", host="192.0.2.10")
    ids = [(await make_sensor(admin, dev["id"], "ping", name=f"p{i}"))["id"] for i in range(25)]
    rt.operations.flush_interval_s, rt.operations.frame_interval_s = 0.2, 0.05
    yield {"device": dev, "ids": ids}
    await rt.drain()
    await admin.put("/api/settings", json={"operations_sensor_batch_size": 1000})
    rt.operations.flush_interval_s, rt.operations.frame_interval_s = 2.0, 0.5


async def test_sync_ceiling_is_a_setting(admin: httpx.AsyncClient, setup: dict[str, Any]) -> None:
    ids = setup["ids"]
    await admin.put("/api/settings", json={"sensor_bulk_sync_max": 3})
    try:
        for path, body, kind in (
            ("bulk-impact", {"impact": "warning"}, "sensors.bulk_impact"),
            ("bulk-severity", {"severity_down": None}, "sensors.bulk_severity"),
            ("bulk-event-noise", {"event_noise": {"flap": "off"}}, "sensors.bulk_event_noise"),
            ("bulk-delete", {}, "sensors.bulk_delete"),
        ):
            r = await admin.post(f"/api/sensors/{path}", json={"sensor_ids": ids[:4], **body})
            assert r.status_code == 422, r.text
            err = r.json()["error"]
            assert err["code"] == "validation_error" and kind in err["message"]
            assert err["details"] == [
                {
                    "loc": ["body", "sensor_ids"],
                    "msg": "at most 3 items",
                    "max": 3,
                    "use_kind": kind,
                }
            ]
        r = await admin.post(
            "/api/sensors/bulk-impact", json={"sensor_ids": ids[:3], "impact": "warning"}
        )
        assert r.status_code == 200 and r.json() == {"updated": 3}
    finally:
        await admin.put("/api/settings", json={"sensor_bulk_sync_max": 1000})
    # default 1000: 1001 ids answer 422 as before 1.9 (same loc)
    r = await admin.post("/api/sensors/bulk-delete", json={"sensor_ids": list(range(1, 1002))})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["max"] == 1000


async def test_bulk_impact_batches_rerun_and_gone(
    rt: Runtime, admin: httpx.AsyncClient, setup: dict[str, Any]
) -> None:
    ids = setup["ids"]
    r = await start(admin, "sensors.bulk_impact", sensor_ids=[*ids, ids[0]], impact="warning")
    assert r.status_code == 202, r.text
    op = r.json()["operation"]
    assert op["params"] == {"impact": "warning", "sensors": 25} and op["progress"]["total"] == 25
    op = await wait_state(admin, op["id"], "succeeded", "partial", "failed")
    assert op["state"] == "succeeded"
    assert op["counters"] == {"updated": 25, "unchanged": 0, "gone": 0}
    assert await audit_count(rt, "sensor.update") == 25
    # unknown ids at start: 422 under params, no operation
    r = await start(admin, "sensors.bulk_impact", sensor_ids=[999999], impact="warning")
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "params", "sensor_ids"]
    # run again after deleting 5: unchanged + gone
    await admin.post("/api/sensors/bulk-delete", json={"sensor_ids": ids[:5]})
    r = await admin.post(f"/api/operations/{op['id']}/rerun")
    assert r.status_code == 202, r.text
    op2 = await wait_state(admin, r.json()["operation"]["id"], "succeeded", "partial", "failed")
    assert op2["counters"] == {"updated": 0, "unchanged": 20, "gone": 5}
    assert await audit_count(rt, "sensor.update") == 25


async def test_bulk_delete_cancel_between_batches(
    rt: Runtime, admin: httpx.AsyncClient, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = asyncio.Event()
    orig = kinds_sensors.BulkDelete.after

    async def slow_after(self: Any, rt_: Any, audit: Any, result: Any, batch: list[int]) -> None:
        await orig(self, rt_, audit, result, batch)
        await gate.wait()

    monkeypatch.setattr(kinds_sensors.BulkDelete, "after", slow_after)
    r = await start(admin, "sensors.bulk_delete", sensor_ids=setup["ids"])
    op_id = r.json()["operation"]["id"]
    for _ in range(100):
        if (await admin.get(f"/api/operations/{op_id}")).json()["progress"]["done"] >= 10:
            break
        await asyncio.sleep(0.02)
    r = await admin.post(f"/api/operations/{op_id}/cancel")
    assert r.status_code == 202 and r.json()["cancel_requested"]
    gate.set()
    op = await wait_state(admin, op_id, "cancelled")
    assert op["counters"] == {"deleted": 10, "gone": 0, "not_started": 15}
    assert await audit_count(rt, "sensor.delete") == 10
    async with rt.sessionmaker() as s:
        assert (await s.execute(text("SELECT count(*) FROM sensors"))).scalar() == 15
    # run again: the 10 deleted ones are gone, the rest deleted
    monkeypatch.setattr(kinds_sensors.BulkDelete, "after", orig)
    r = await admin.post(f"/api/operations/{op_id}/rerun")
    op = await wait_state(admin, r.json()["operation"]["id"], "succeeded")
    assert op["counters"] == {"deleted": 15, "gone": 10}


async def test_failing_batch_is_rolled_back_and_counted(
    rt: Runtime, admin: httpx.AsyncClient, setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"n": 0}
    orig = kinds_sensors.BulkSeverity.apply

    async def flaky(self: Any, rt_: Any, session: Any, audit: Any, rows: Any, data: Any) -> Any:
        calls["n"] += 1
        res = await orig(self, rt_, session, audit, rows, data)
        if calls["n"] == 2:
            raise RuntimeError("community public-test")  # never shown: only the class name
        return res

    monkeypatch.setattr(kinds_sensors.BulkSeverity, "apply", flaky)
    r = await start(admin, "sensors.bulk_severity", sensor_ids=setup["ids"], severity_down="minor")
    assert r.status_code == 202, r.text
    assert r.json()["operation"]["params"] == {"severity_down": "minor", "sensors": 25}
    op = await wait_state(admin, r.json()["operation"]["id"], "partial", "failed", "succeeded")
    assert op["state"] == "partial" and op["failures_total"] == 10
    assert op["counters"]["updated"] == 15
    f = (await admin.get(f"/api/operations/{op['id']}/failures")).json()
    assert f["total"] == 10 and f["items"][0]["code"] == "batch_failed"
    assert f["items"][0]["message"] == "RuntimeError" and f["items"][0]["item"]["name"].startswith(
        "p"
    )
    assert await audit_count(rt, "sensor.update") == 15  # the failed batch rolled back
    r = await start(admin, "sensors.bulk_severity", sensor_ids=setup["ids"])
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "params"]


async def test_bulk_event_noise_skips_event_sensors(
    admin: httpx.AsyncClient, setup: dict[str, Any]
) -> None:
    r = await start(
        admin, "sensors.bulk_event_noise", sensor_ids=setup["ids"][:3], event_noise={"flap": "off"}
    )
    assert r.status_code == 202, r.text
    assert r.json()["operation"]["params"] == {"flap": "off", "sensors": 3}
    op = await wait_state(admin, r.json()["operation"]["id"], "succeeded")
    assert op["counters"] == {"updated": 3, "unchanged": 0, "gone": 0, "skipped_passive": 0}


async def test_create_many(rt: Runtime, admin: httpx.AsyncClient, setup: dict[str, Any]) -> None:
    dev = setup["device"]
    items = [
        {"type": "snmp_interface", "config": {"if_index": i, "if_name": f"Gi0/{i}"}} for i in (1, 2)
    ]
    r = await start(admin, "sensors.create_many", device_id=dev["id"], items=items)
    assert r.status_code == 202, r.text
    op = r.json()["operation"]
    assert op["target"] == {"type": "device", "id": dev["id"], "name": "sw1"}
    assert op["params"] == {"type": "snmp_interface", "sensors": 2}
    op = await wait_state(admin, op["id"], "succeeded", "partial", "failed")
    assert op["counters"] == {"created": 2} and op["state"] == "succeeded"
    assert op["result"] == {
        "type": "device",
        "id": dev["id"],
        "key": "sensors",
        "available": True,
        "reason": None,
    }
    assert await audit_count(rt, "sensor.create") == 25 + 2
    for bad, loc in (
        ({"device_id": 999999, "items": items}, ["body", "params", "device_id"]),
        (
            {"device_id": dev["id"], "items": [{"type": "http", "config": {}}]},
            ["body", "params", "items", 0, "type"],
        ),
        ({"device_id": dev["id"], "items": []}, ["body", "params", "items"]),
    ):
        r = await admin.post(
            "/api/operations",
            json={"kind": "sensors.create_many", "request_id": str(uuid.uuid4()), "params": bad},
        )
        assert r.status_code == 422, r.text
        assert r.json()["error"]["details"][0]["loc"][: len(loc)] == loc


async def test_event_rules_enable_many(
    rt: Runtime, admin: httpx.AsyncClient, setup: dict[str, Any]
) -> None:
    r = await start(admin, "event_rules.enable_many", rule_ids=[1], enabled=False)
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    assert (
        await admin.put("/api/settings", json={"feature_syslog_enabled": True})
    ).status_code == 200
    try:
        rules = (await admin.get("/api/event-rules")).json()["items"]
        ids = [x["id"] for x in rules][:3]
        was_off = sum(1 for x in rules[:3] if not x["enabled"])
        r = await start(admin, "event_rules.enable_many", rule_ids=ids, enabled=True)
        assert r.status_code == 202, r.text
        op = await wait_state(admin, r.json()["operation"]["id"], "succeeded", "partial", "failed")
        c = op["counters"]
        assert c.get("updated", 0) == was_off and c.get("updated", 0) + c.get("unchanged", 0) == 3
        assert op["params"] == {"rules": 3, "enabled": True}
        assert await audit_count(rt, "event_rule.update") == was_off
        r = await start(admin, "event_rules.enable_many", rule_ids=ids, enabled=False)
        op = await wait_state(admin, r.json()["operation"]["id"], "succeeded", "partial", "failed")
        assert op["counters"] == {"updated": 3}
        assert await audit_count(rt, "event_rule.update") == was_off + 3
        r = await start(admin, "event_rules.enable_many", rule_ids=[987654], enabled=True)
        assert r.status_code == 422
        r = await admin.post(f"/api/operations/{op['id']}/cancel")
        assert r.status_code == 409 and r.json()["error"]["code"] == "operation_finished"
    finally:
        await admin.put("/api/settings", json={"feature_syslog_enabled": False})
