"""[ops] The conversions of backend-2 (architecture § 18.6): `tree.move`, `discovery.import`,
`template.apply` and `alert_rule.existing_problems` as `POST /api/operations` kinds (the old
endpoint's checks first, then one operation; same rows and audit rows), and the former
synchronous ceilings as settings (`422` with `max` / `use_kind`)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, requires_db

pytestmark = requires_db


async def start(c: httpx.AsyncClient, kind: str, params: dict[str, Any], rid: str | None = None):  # type: ignore[no-untyped-def]
    return await c.post(
        "/api/operations",
        json={"kind": kind, "request_id": rid or str(uuid.uuid4()), "params": params},
    )


async def wait_done(c: httpx.AsyncClient, op_id: int, timeout: float = 30.0) -> dict[str, Any]:
    end = asyncio.get_running_loop().time() + timeout
    while True:
        op = (await c.get(f"/api/operations/{op_id}")).json()
        if op["state"] not in ("queued", "running"):
            return op
        assert asyncio.get_running_loop().time() < end, op
        await asyncio.sleep(0.05)


async def op_count(rt: Runtime) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text("SELECT count(*) FROM operations"))).scalar_one())


async def audit_actions(rt: Runtime, prefix: str) -> list[str]:
    async with rt.sessionmaker() as s:
        return list(
            (
                await s.execute(
                    text("SELECT action FROM audit_log WHERE action LIKE :p ORDER BY id"),
                    {"p": prefix + "%"},
                )
            ).scalars()
        )


async def put_settings(c: httpx.AsyncClient, **kw: Any) -> None:
    r = await c.put("/api/settings", json=kw)
    assert r.status_code == 200, r.text


async def group(c: httpx.AsyncClient, name: str, parent_id: int | None) -> int:
    r = await c.post("/api/groups", json={"name": name, "parent_id": parent_id})
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


# ---------------------------------------------------------------------------- tree.move
async def test_tree_move_kind(rt: Runtime, admin: httpx.AsyncClient) -> None:
    await put_settings(admin, feature_audit_enabled=True)
    root = await default_group_id(admin)
    target = await group(admin, "Target", root)
    sub = await group(admin, "Sub", root)
    devs = [(await make_device(admin, name=f"d{i}", group_id=root))["id"] for i in range(5)]
    r = await start(
        admin,
        "tree.move",
        {"device_ids": devs, "group_ids": [sub], "target_group_id": target},
    )
    assert r.status_code == 202, r.text
    op = await wait_done(admin, r.json()["operation"]["id"])
    assert op["state"] == "succeeded", op
    assert {k: v for k, v in op["counters"].items() if v} == {"moved_devices": 5, "moved_groups": 1}
    assert op["params"] == {"devices": 5, "groups": 1, "target_group_name": "Target"}
    assert op["target"]["id"] == target and op["result"]["type"] == "group"
    assert op["progress"]["done"] == 6 and op["progress"]["total"] == 6
    assert await audit_actions(rt, "device.move") == ["device.move"] * 5
    assert await audit_actions(rt, "group.move") == ["group.move"]
    # run again: everything is already there (skipped), nothing new in the audit log
    r = await admin.post(f"/api/operations/{op['id']}/rerun")
    assert r.status_code == 202, r.text
    again = await wait_done(admin, r.json()["operation"]["id"])
    assert again["state"] == "succeeded" and again["counters"].get("skipped") == 6
    assert len(await audit_actions(rt, "device.move")) == 5


async def test_tree_move_kind_checks_first(rt: Runtime, admin: httpx.AsyncClient) -> None:
    root = await default_group_id(admin)
    a = await group(admin, "A", root)
    a1 = await group(admin, "A1", a)
    r = await start(admin, "tree.move", {"group_ids": [a], "target_group_id": a1})
    assert r.status_code == 400 and r.json()["error"]["code"] == "group_cycle"
    r = await start(admin, "tree.move", {"device_ids": [999999], "target_group_id": a})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "params", "device_ids", 0]
    assert await op_count(rt) == 0  # a refused request leaves no operation


async def test_tree_move_kind_conflict_and_cancel(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.operations.kinds import tree as tree_kind
    from netmon.services import tree_move

    root = await default_group_id(admin)
    t = await group(admin, "T", root)
    d = (await make_device(admin, name="x", group_id=root))["id"]
    real = tree_move.apply_move

    async def changed_meanwhile(*a: Any, **kw: Any) -> Any:  # the device moved meanwhile
        async with rt.sessionmaker() as s:
            await s.execute(
                text("UPDATE devices SET group_id = :g WHERE id = :d"), {"g": t, "d": d}
            )
            await s.commit()
        return await real(*a, **kw)

    tree_kind.apply_move = changed_meanwhile  # type: ignore[assignment]
    try:
        r = await start(admin, "tree.move", {"device_ids": [d], "target_group_id": t})
        op = await wait_done(admin, r.json()["operation"]["id"])
    finally:
        tree_kind.apply_move = real  # type: ignore[assignment]
    assert op["state"] == "failed" and op["error_code"] == "conflict"
    assert await audit_actions(rt, "device.move") == []

    # cancel before the commit: rolled back, nothing moved
    async with rt.sessionmaker() as s:
        await s.execute(text("UPDATE devices SET group_id = :g WHERE id = :d"), {"g": root, "d": d})
        await s.commit()

    async def cancel_first(*a: Any, **kw: Any) -> Any:
        await rt.operations.request_cancel(kw["op"])
        return await real(*a, **kw)

    tree_kind.apply_move = cancel_first  # type: ignore[assignment]
    try:
        r = await start(admin, "tree.move", {"device_ids": [d], "target_group_id": t})
        op = await wait_done(admin, r.json()["operation"]["id"])
    finally:
        tree_kind.apply_move = real  # type: ignore[assignment]
    assert op["state"] == "cancelled"
    async with rt.sessionmaker() as s:
        gid = (
            await s.execute(text("SELECT group_id FROM devices WHERE id = :d"), {"d": d})
        ).scalar_one()
    assert gid == root


async def test_tree_move_sync_ceiling_is_a_setting(admin: httpx.AsyncClient) -> None:
    root = await default_group_id(admin)
    t = await group(admin, "T", root)
    devs = [(await make_device(admin, name=f"s{i}", group_id=root))["id"] for i in range(3)]
    await put_settings(admin, tree_move_sync_max_devices=2)
    r = await admin.post("/api/tree/move", json={"device_ids": devs, "target_group_id": t})
    assert r.status_code == 422, r.text
    det = r.json()["error"]["details"][0]
    assert det["loc"] == ["body", "device_ids"] and det["max"] == 2
    assert det["use_kind"] == "tree.move"
    await put_settings(admin, tree_move_sync_max_devices=5000)
    r = await admin.post("/api/tree/move", json={"device_ids": devs, "target_group_id": t})
    assert r.status_code == 200, r.text
    assert sorted(r.json()["moved"]["device_ids"]) == sorted(devs)


# ---------------------------------------------------------------------------- discovery.import
async def _scan_with_results(rt: Runtime, gid: int, n: int) -> tuple[int, list[int]]:
    async with rt.sessionmaker() as s:
        sid = (
            await s.execute(
                text(
                    "INSERT INTO discovery_scans (trigger, status, group_id, targets, "
                    "total_hosts, started_at, finished_at) VALUES ('manual', 'completed', :g, "
                    "'{127.0.20.0/24}', :n, now(), now()) RETURNING id"
                ),
                {"g": gid, "n": n},
            )
        ).scalar_one()
        ids = []
        for i in range(n):
            ids.append(
                (
                    await s.execute(
                        text(
                            "INSERT INTO discovery_results (scan_id, ip, ping_ok, snmp_ok, "
                            "device_class, suggested_template, is_new) VALUES (:s, "
                            "CAST(:ip AS inet), true, false, 'unknown', 'generic_ping', true) "
                            "RETURNING id"
                        ),
                        {"s": sid, "ip": f"127.0.20.{i + 1}"},
                    )
                ).scalar_one()
            )
        await s.commit()
    return int(sid), [int(i) for i in ids]


async def test_discovery_import_kind(rt: Runtime, admin: httpx.AsyncClient) -> None:
    await put_settings(admin, feature_audit_enabled=True)
    gid = await default_group_id(admin)
    sid, ids = await _scan_with_results(rt, gid, 4)
    await make_device(admin, name="taken", host="127.0.20.4")  # device_exists for the 4th
    items = [{"result_id": i, "template_id": "generic_ping"} for i in ids]
    # the endpoint's checks first: an unknown template, nothing started
    bad = await start(
        admin,
        "discovery.import",
        {"scan_id": sid, "items": [{"result_id": ids[0], "template_id": "nope"}]},
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["details"][0]["loc"] == [
        "body", "params", "items", 0, "template_id"
    ]  # fmt: skip
    assert await op_count(rt) == 0
    r = await start(admin, "discovery.import", {"scan_id": sid, "items": items})
    assert r.status_code == 202, r.text
    op = await wait_done(admin, r.json()["operation"]["id"], timeout=60)
    assert op["state"] == "partial", op
    assert {k: v for k, v in op["counters"].items() if v} == {"created": 3, "failed": 1}
    assert op["failures_total"] == 1
    assert op["params"] == {"scan_id": sid, "group_name": op["params"]["group_name"], "items": 4}
    assert op["result"]["type"] == "group" and op["result"]["id"] == gid
    fails = (await admin.get(f"/api/operations/{op['id']}/failures")).json()["items"]
    assert fails[0]["code"] == "device_exists" and fails[0]["item"]["name"] == "127.0.20.4"
    assert await audit_actions(rt, "discovery.import") == ["discovery.import"]


async def test_discovery_import_sync_ceiling(rt: Runtime, admin: httpx.AsyncClient) -> None:
    gid = await default_group_id(admin)
    sid, ids = await _scan_with_results(rt, gid, 3)
    await put_settings(admin, discovery_import_sync_max_items=2)
    items = [{"result_id": i, "template_id": "generic_ping"} for i in ids]
    r = await admin.post(f"/api/discovery/scans/{sid}/import", json={"items": items})
    assert r.status_code == 422
    det = r.json()["error"]["details"][0]
    assert det == {
        "loc": ["body", "items"], "msg": "at most 2 items", "max": 2,
        "use_kind": "discovery.import",
    }  # fmt: skip


# ---------------------------------------------------------------------------- template.apply
async def test_template_apply_kind(rt: Runtime, admin: httpx.AsyncClient) -> None:
    d = await make_device(admin, name="host", host="127.0.21.1")
    r = await start(admin, "template.apply", {"device_id": d["id"], "template_id": "nope"})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "params", "template_id"]
    r = await start(admin, "template.apply", {"device_id": 999999, "template_id": "generic_ping"})
    assert r.status_code == 404
    assert await op_count(rt) == 0
    r = await start(admin, "template.apply", {"device_id": d["id"], "template_id": "generic_ping"})
    assert r.status_code == 202, r.text
    op = await wait_done(admin, r.json()["operation"]["id"], timeout=60)
    assert op["state"] == "succeeded", op
    assert op["params"]["template_id"] == "generic_ping"
    assert op["params"]["interfaces"] == "important" and op["params"]["remove"] == 0
    assert op["target"] == {"type": "device", "id": d["id"], "name": "host"}
    assert op["result"]["key"] == "sensors"
    created = op["counters"].get("created", 0)
    # run again: the sensors exist now
    r = await admin.post(f"/api/operations/{op['id']}/rerun")
    again = await wait_done(admin, r.json()["operation"]["id"], timeout=60)
    assert again["counters"].get("created", 0) == 0
    assert again["counters"].get("exists", 0) >= created


# ---------------------------------------------------------------------------- existing problems
async def test_existing_problems_kind_checks(rt: Runtime, admin: httpx.AsyncClient) -> None:
    r = await start(admin, "alert_rule.existing_problems", {"rule_id": 999999, "action": "summary"})
    assert r.status_code == 404
    ch = await admin.post(
        "/api/notification-channels",
        json={"name": "hook", "type": "webhook", "config": {"url": "http://127.0.0.1:9/x"}},
    )
    assert ch.status_code == 201, ch.text
    rule = await admin.post(
        "/api/alert-rules",
        json={"name": "r", "enabled": False, "on_statuses": ["down"],
              "channel_ids": [ch.json()["id"]]},
    )  # fmt: skip
    assert rule.status_code == 201, rule.text
    rid = rule.json()["id"]
    r = await start(admin, "alert_rule.existing_problems", {"rule_id": rid, "action": "summary"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "rule_disabled"
    assert await op_count(rt) == 0
    await admin.patch(f"/api/alert-rules/{rid}", json={"enabled": True})
    req = str(uuid.uuid4())
    r = await start(
        admin, "alert_rule.existing_problems", {"rule_id": rid, "action": "notify"}, req
    )
    assert r.status_code == 202, r.text
    op = await wait_done(admin, r.json()["operation"]["id"])
    assert op["state"] == "succeeded"  # no existing problems: nothing to send
    assert op["params"] == {"rule_name": "r", "action": "notify"}
    assert op["result"] == {
        "type": "alert_rule", "id": rid, "key": None, "available": True, "reason": None
    }  # fmt: skip


async def test_existing_problems_notify_max_setting(rt: Runtime) -> None:
    from netmon.api.errors import ApiError
    from netmon.services import existing_problems as ep
    from netmon.services import settings as settings_svc

    async with rt.sessionmaker() as s:
        await settings_svc.put(s, "existing_problems_notify_max", 2)
        await s.commit()
        await ep.check_notify_max(s, 2)
        try:
            await ep.check_notify_max(s, 3)
        except ApiError as exc:
            assert exc.code == "too_many_problems" and exc.status == 422
        else:
            raise AssertionError("no 422")
        await settings_svc.put(s, "existing_problems_notify_max", 0)  # 0 = no limit
        await s.commit()
        await ep.check_notify_max(s, 10**6)
