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
    # R3: rolled back, so nothing is reported done (the card cannot say "those stay done")
    assert op["progress"]["done"] == 0
    assert not any(op["counters"].get(k) for k in ("moved_devices", "moved_groups"))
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


# ---------------------------------------------------------------------------- item results
async def results(c: httpx.AsyncClient, op_id: int) -> list[dict[str, Any]]:
    r = await c.get(f"/api/operations/{op_id}/results", params={"page_size": 1000})
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


def rebuild_apply(op: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    """api.md § Item results: the old ApplyTemplateResult from the operation's items."""
    out: dict[str, Any] = {
        "device_id": op["target"]["id"],
        "template_id": op["params"]["template_id"],
        "created": [],
        "skipped": [],
        "removed": [],
        "replaced": [],
        "kept_important": [],
    }
    for it in items:
        i, o = it["item"], it["outcome"]
        if o in ("created", "replaced"):
            out[o].append({"sensor_id": i["id"], "name": i["name"], "type": it["detail"]["type"]})
        elif o in ("removed", "kept_important"):
            out[o].append({"sensor_id": i["id"], "name": i["name"]})
        else:
            assert o == "skipped"
            out[o].append(
                {
                    "name": i["name"],
                    "type": it["detail"]["type"],
                    "reason": it["code"],
                    "message": it["message"] or "",  # the old lists say "" for no message
                }
            )
    return out


def rebuild_import(items: list[dict[str, Any]]) -> dict[str, Any]:
    created, errors = [], []
    for it in items:
        d = it["detail"]
        if it["outcome"] == "created":
            assert len(d["sensors_skipped"]) == d["sensors_skipped_total"]  # below the cap here
            created.append(
                {
                    "result_id": d["result_id"],
                    "device_id": it["item"]["id"],
                    "device_name": it["item"]["name"],
                    "template_id": d["template_id"],
                    "sensors_created": d["sensors_created"],
                    "sensors_skipped": d["sensors_skipped"],
                    "snmp_mode": d["snmp_mode"],
                    "snmp_profile_id": d["snmp_profile_id"],
                    "ssh_mode": d["ssh_mode"],
                    "ssh_profile_id": d["ssh_profile_id"],
                }
            )
        elif it["outcome"] == "failed":
            errors.append(
                {
                    "result_id": d["result_id"],
                    "code": it["code"],
                    "message": it["message"],
                    "device_id": d["device_id"],
                }
            )
    return {"created": created, "errors": errors}


async def test_template_apply_items_rebuild_the_result(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: Any
) -> None:
    """Every list, in the stated order, rebuilds exactly what apply_template returned."""
    from netmon.templates import apply as apply_mod

    d = await make_device(admin, name="host", host="127.0.22.1")
    fixed = {
        "device_id": d["id"],
        "template_id": "generic_ping",
        "created": [{"sensor_id": 11, "name": "Ping", "type": "ping"}],
        "skipped": [
            {"name": "Uptime", "type": "snmp_uptime", "reason": "exists", "message": ""},
            {"name": "CPU", "type": "snmp_cpu", "reason": "probe_failed", "message": "timeout"},
        ],
        "removed": [{"sensor_id": 12, "name": "Gi1/0/9"}],
        "replaced": [{"sensor_id": 13, "name": "old", "type": "snmp_custom"}],
        "kept_important": [{"sensor_id": 14, "name": "Gi1/0/1"}],
    }

    async def fake(*a: Any, **kw: Any) -> dict[str, Any]:
        return dict(fixed)

    monkeypatch.setattr(apply_mod, "apply_template", fake)
    r = await start(admin, "template.apply", {"device_id": d["id"], "template_id": "generic_ping"})
    assert r.status_code == 202, r.text
    op = await wait_done(admin, r.json()["operation"]["id"])
    items = await results(admin, op["id"])
    assert [i["outcome"] for i in items] == [
        "created", "replaced", "removed", "kept_important", "skipped", "skipped"
    ]  # fmt: skip
    assert rebuild_apply(op, items) == fixed
    assert op["results_total"] == 6 == op["results_stored"]


async def test_template_apply_items_golden_against_sync(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    a = await make_device(admin, name="twin", host="127.0.22.2")
    b = await make_device(admin, name="twin2", host="127.0.22.3")
    body = {"template_id": "generic_ping"}
    sync = await admin.post(f"/api/devices/{a['id']}/apply-template", json=body)
    assert sync.status_code == 200, sync.text
    r = await start(admin, "template.apply", {"device_id": b["id"], **body})
    op = await wait_done(admin, r.json()["operation"]["id"], timeout=60)
    got = rebuild_apply(op, await results(admin, op["id"]))
    want = sync.json()

    def norm(x: dict[str, Any]) -> dict[str, Any]:
        out = {k: x.get(k) or [] for k in ("created", "skipped", "removed", "replaced")}
        out["kept_important"] = x.get("kept_important") or []
        for k in ("created", "removed", "replaced", "kept_important"):
            out[k] = [{**e, "sensor_id": None} for e in out[k]]
        return out

    assert norm(got) == norm(want)
    assert got["template_id"] == want["template_id"] and got["device_id"] == b["id"]


async def test_discovery_import_items_rebuild_the_response(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: Any
) -> None:
    from netmon.discovery import importer

    gid = await default_group_id(admin)
    sid, ids = await _scan_with_results(rt, gid, 5)
    await make_device(admin, name="taken", host="127.0.20.5")  # device_exists for the last
    real = importer._import_one  # noqa: SLF001
    seen: dict[int, tuple[str, dict[str, Any]]] = {}  # result id -> the importer's outcome

    async def capture(*a: Any, **kw: Any) -> tuple[str, dict[str, Any]]:
        out = await real(*a, **kw)
        seen[a[3]["result_id"]] = out
        return out

    monkeypatch.setattr(importer, "_import_one", capture)
    items = [{"result_id": i, "template_id": "generic_ping"} for i in ids]
    items.append({"result_id": 999999, "template_id": "generic_ping"})  # not_found
    r = await start(admin, "discovery.import", {"scan_id": sid, "items": items})
    assert r.status_code == 202, r.text
    op = await wait_done(admin, r.json()["operation"]["id"], timeout=60)
    got = await results(admin, op["id"])
    assert [i["outcome"] for i in got] == ["created"] * 4 + ["failed"] * 2
    order = [it["result_id"] for it in items]
    want = {  # what the synchronous endpoint returns for these outcomes, in request order
        "created": [seen[r][1] for r in order if seen[r][0] == "created"],
        "errors": [seen[r][1] for r in order if seen[r][0] == "error"],
    }
    assert rebuild_import(got) == want  # exactly the synchronous response's lists
    ex = got[4]
    assert ex["item"] == {"type": "discovery_result", "id": ids[4], "name": "127.0.20.5"}
    assert ex["code"] == "device_exists" and ex["detail"]["device_id"] is not None
    assert got[0]["detail"]["ip"] == "127.0.20.1"
    for it in got:  # never a credential
        assert set(it["detail"]) <= {
            "result_id", "ip", "template_id", "sensors_created", "sensors_skipped",
            "sensors_skipped_total", "snmp_mode", "snmp_profile_id", "snmp_profile_name",
            "ssh_mode", "ssh_profile_id", "ssh_profile_name", "device_id",
        }  # fmt: skip


async def test_discovery_import_items_golden_against_sync(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    gid = await default_group_id(admin)
    sid, ids = await _scan_with_results(rt, gid, 3)
    sync = await admin.post(
        f"/api/discovery/scans/{sid}/import",
        json={"items": [{"result_id": ids[0], "template_id": "generic_ping"}]},
    )
    assert sync.status_code == 200, sync.text
    r = await start(
        admin,
        "discovery.import",
        {"scan_id": sid, "items": [{"result_id": ids[1], "template_id": "generic_ping"}]},
    )
    op = await wait_done(admin, r.json()["operation"]["id"], timeout=60)
    got = rebuild_import(await results(admin, op["id"]))
    want = sync.json()
    strip = ("result_id", "device_id", "device_name")
    assert [{k: v for k, v in c.items() if k not in strip} for c in got["created"]] == [
        {k: v for k, v in c.items() if k not in strip} for c in want["created"]
    ]
    assert got["errors"] == want["errors"] == []


async def test_discovery_import_cancel_items(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.discovery import importer

    gid = await default_group_id(admin)
    sid, ids = await _scan_with_results(rt, gid, 6)
    importer_conc = importer.CONCURRENCY
    importer.CONCURRENCY = 1
    try:
        r = await start(
            admin,
            "discovery.import",
            {
                "scan_id": sid,
                "items": [{"result_id": i, "template_id": "generic_ping"} for i in ids],
            },
        )
        op_id = r.json()["operation"]["id"]
        h = rt.operations.get(op_id)
        assert h is not None
        await rt.operations.request_cancel(h)
        op = await wait_done(admin, op_id, timeout=60)
    finally:
        importer.CONCURRENCY = importer_conc
    got = await results(admin, op_id)
    assert len(got) == 6 and got[-1]["outcome"] == "not_started"
    assert got[-1]["code"] == "cancelled" and got[-1]["detail"]["ip"] == "127.0.20.6"
    assert op["state"] == "cancelled"


async def test_import_pool_streams_in_order_and_keeps_a_window() -> None:
    """R11: outcomes are emitted in request order as soon as the prefix is done; only the
    out-of-order window is kept, and a summary (not the outcomes) comes back."""
    import random

    from netmon.discovery import importer

    class H:
        cancel_requested = False

        def __init__(self) -> None:
            self.items: list[tuple[str, Any]] = []

        def progress(self, *a: Any, **k: Any) -> None:
            pass

        def fail_item(self, **k: Any) -> None:
            pass

        def add_result(self, **k: Any) -> None:
            self.items.append((k["outcome"], k["detail"]["result_id"]))

    inflight = {"now": 0, "max": 0, "ahead": 0}

    async def one(item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        inflight["now"] += 1
        inflight["max"] = max(inflight["max"], inflight["now"])
        # how far ahead of the emitted prefix this item starts (the kept window)
        inflight["ahead"] = max(inflight["ahead"], item["result_id"] - 1 - len(h.items))
        # item 1 is slow: the others must not run ahead without bound
        await asyncio.sleep(0.2 if item["result_id"] == 1 else random.random() / 200)
        inflight["now"] -= 1
        rid = item["result_id"]
        if rid % 7 == 0:
            return "error", {"result_id": rid, "code": "device_exists", "message": "x"}
        return "created", {"result_id": rid, "device_id": rid + 1000, "sensors_skipped": []}

    h = H()
    items = [{"result_id": i} for i in range(1, 301)]
    out = await importer._pooled(None, items, one, h, {})  # noqa: SLF001
    assert [rid for _, rid in h.items] == list(range(1, 301))
    assert inflight["max"] <= importer.CONCURRENCY
    assert inflight["ahead"] < importer.WINDOW
    assert len(out["created"]) + len(out["errors"]) == 300
    assert out["errors"][0] == {"result_id": 7, "code": "device_exists"}
    assert out["created"][0] == {"device_id": 1001} and out["not_started"] == 0
