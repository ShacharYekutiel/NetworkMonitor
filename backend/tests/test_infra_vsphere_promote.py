"""[infra-S1] S1-13 promotion (owner decision D17): manual promote (dry run with link
suggestions, devices with `dependency_mode = infra`, ping, `runs_on`, skipped reasons, one
vCenter per request), promotion rules (stored disabled, preview digest before enabling and
before changing an enabled rule, RE2 patterns, first matching rule wins, cap with one event per
run where it grew, tags unavailable, group deleted → disabled, deleting a rule leaves its
devices) and the rules' evaluation of new VMs queued by the inventory writer."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import CollectResult, InventoryDelta, InventoryObject
from netmon.infra.inventory import writer as iw
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, requires_db

pytestmark = requires_db
RESOLVED = '{"template": {"requires": {"source": "vsphere", "feature": "infra_virtualization"}}}'


def vm(ref: str, name: str, **attrs: Any) -> InventoryObject:
    a = {"power": "on", "host_ref": "host-1", "folder_path": "Prod/Web", **attrs}
    return InventoryObject(ref=ref, type="vm", name=name, attributes=a)


HOST = InventoryObject(
    ref="host-1", type="host", name="esx1", attributes={"connection": "connected"}
)


async def feed(rt: Runtime, vc: int, delta: InventoryDelta, at: datetime) -> None:
    res = CollectResult("j", "vsphere", vc, at.isoformat(), at.isoformat(), "ok", inventory=delta)
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])


@pytest.fixture
async def virt(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    await admin.put("/api/settings", json={"feature_infra_virtualization_enabled": True})
    rt.infra_inventory_state = iw.InventoryState()
    try:
        yield admin
    finally:
        await admin.put("/api/settings", json={"feature_infra_virtualization_enabled": False})
        await admin.put("/api/settings", json={"infra_vm_autopromote_cap": 200})


async def _vc(rt: Runtime, admin: httpx.AsyncClient, name: str) -> dict[str, int]:
    d = await make_device(admin, name=name)
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'vmware_vcenter', "
                    "1, 'builtin', CAST(:r AS jsonb), repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"], "r": RESOLVED},
            )
        ).scalar_one()
        await s.commit()
    return {"vc": d["id"], "binding": int(b)}


async def _objects(rt: Runtime, bid: int) -> dict[str, dict[str, Any]]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text("SELECT * FROM infra_objects WHERE binding_id = :b"), {"b": bid}
        )
        return {r.ref: dict(r._mapping) for r in rows}  # noqa: SLF001


async def _wait(pred: Any) -> None:
    for _ in range(100):
        if await pred():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")


async def _scalar(rt: Runtime, sql: str, **p: Any) -> Any:
    async with rt.sessionmaker() as s:
        return (await s.execute(text(sql), p)).scalar_one()


async def test_manual_promote(rt: Runtime, virt: httpx.AsyncClient) -> None:
    admin = virt
    lab = await _vc(rt, admin, "VC1")
    gid = await default_group_id(admin)
    host_dev = await make_device(admin, name="esx1-dev")
    existing = await make_device(admin, name="db01", host="10.5.0.9")
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    objs = [
        HOST,
        vm("vm-1", "web01", ip="10.5.0.1"),
        vm("vm-2", "web02", hostname="web02.lab"),
        vm("vm-3", "web03"),
        vm("vm-4", "tmpl", template=True),
        vm("vm-5", "gone"),
        vm("vm-6", "db01"),
    ]
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=objs, counts={}), t0)
    await feed(rt, lab["vc"], InventoryDelta(full=False, removed=["vm-5"]), t0 + timedelta(1))
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE infra_objects SET device_id = :d WHERE ref = 'host-1'"),
            {"d": host_dev["id"]},
        )
        await s.commit()
    o = await _objects(rt, lab["binding"])
    ids = [o[r]["id"] for r in ("vm-1", "vm-2", "vm-3", "vm-4", "vm-5", "vm-6")]
    body = {"object_ids": ids, "group_id": gid, "templates": [], "add_ping": True}
    n_dev = await _scalar(rt, "SELECT count(*) FROM devices")
    r = await admin.post("/api/infra/objects/promote", json={**body, "dry_run": True})
    assert r.status_code == 200, r.text
    dry = r.json()
    assert await _scalar(rt, "SELECT count(*) FROM devices") == n_dev  # nothing written
    by = {c["object_id"]: c for c in dry["created"]}
    assert by[o["vm-6"]["id"]]["match"]["device_id"] == existing["id"]  # a link suggestion
    assert all(c["device_id"] is None for c in dry["created"])
    assert {s["reason"] for s in dry["skipped"]} == {"vm_template", "removed"}
    # unknown template, several vCenters
    r = await admin.post(
        "/api/infra/objects/promote", json={**body, "templates": ["nope"], "dry_run": True}
    )
    assert r.status_code == 422 and "unknown template: nope" in r.text
    other = await _vc(rt, admin, "VC9")
    await feed(rt, other["vc"], InventoryDelta(full=True, added=[vm("x-1", "x")], counts={}), t0)
    xid = (await _objects(rt, other["binding"]))["x-1"]["id"]
    r = await admin.post("/api/infra/objects/promote", json={**body, "object_ids": [ids[0], xid]})
    assert r.status_code == 422
    # promote: three created, one linked
    r = await admin.post(
        "/api/infra/objects/promote",
        json={**body, "link": {str(o["vm-6"]["id"]): existing["id"]}},
    )
    assert r.status_code == 201, r.text
    out = r.json()
    assert len(out["created"]) == 3 and out["linked"] == [
        {"object_id": o["vm-6"]["id"], "device_id": existing["id"]}
    ]
    assert out["count_after"] == 4 and out["cap"] == 200
    async with rt.sessionmaker() as s:
        devs = {
            r.name: r
            for r in await s.execute(
                text(
                    "SELECT d.id, d.name, d.host, d.infra_kind, d.dependency_mode, d.group_id, "
                    "(SELECT count(*) FROM sensors x WHERE x.device_id = d.id AND x.type = 'ping') "
                    "AS pings, (SELECT to_device_id FROM infra_relations r WHERE "
                    "r.from_device_id = d.id AND r.kind = 'runs_on') AS runs_on "
                    "FROM devices d WHERE d.name IN ('web01', 'web02', 'web03')"
                )
            )
        }
    assert devs["web01"].host == "10.5.0.1" and devs["web02"].host == "web02.lab"
    assert devs["web03"].host == "web03"
    for d in devs.values():
        assert (d.infra_kind, d.dependency_mode, d.group_id, d.runs_on) == (
            "vm", "infra", gid, host_dev["id"],
        )  # fmt: skip
    # a ping only where the VM has an address
    assert devs["web01"].pings == 1 and devs["web02"].pings == 1 and devs["web03"].pings == 0
    o = await _objects(rt, lab["binding"])
    assert o["vm-1"]["attributes"]["device_origin"] == "created"
    assert o["vm-6"]["attributes"]["device_origin"] == "linked"
    # already devices now
    r = await admin.post("/api/infra/objects/promote", json={**body, "object_ids": ids[:1]})
    assert r.json()["skipped"] == [{"object_id": ids[0], "reason": "already_device"}]
    audit = (await admin.get("/api/audit", params={"entity_type": "device"})).json()["items"]
    assert any(a["action"] == "infra_object.promote" for a in audit)


async def test_promote_schedules_the_first_probe_at_once(
    rt: Runtime, virt: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[infra-S6] DEFECT_CONFIRM_BIND, the promote path: a schema-2 template bound by the
    promotion (`bind_defaults`) gets its instance sets and, after the commit, the collector's
    first run for exactly the new bindings (`probe_and_run_soon`: the version probe at once,
    then the first collection) — not the daily probe."""
    import types

    from netmon.templates import registry

    admin = virt
    lab = await _vc(rt, admin, "VC-first-run")
    gid = await default_group_id(admin)
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=[HOST, vm("vm-1", "ex01",
               ip="10.5.0.21")], counts={}), t0)  # fmt: skip
    o = await _objects(rt, lab["binding"])
    calls: list[list[int]] = []

    async def reload() -> None:
        return None

    fake = types.SimpleNamespace(probe_and_run_soon=calls.append, reload=reload)
    monkeypatch.setattr(rt, "infra_collector", fake, raising=False)
    tid = "exchange_server"  # a schema-2 template with a version probe and instance sets
    t = registry.current().service_by_id[tid]
    assert t.get("version_probe") and t.get("instance_sets")
    body = {"object_ids": [o["vm-1"]["id"]], "group_id": gid, "templates": [tid],
            "add_ping": False}  # fmt: skip
    r = await admin.post("/api/infra/objects/promote", json=body)
    assert r.status_code == 201, r.text
    (c,) = r.json()["created"]
    assert c["templates"] == [{"id": tid, "ok": True, "message": None}]
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "SELECT b.id, b.detected_at, (SELECT count(*) FROM infra_instance_sets t "
                    "WHERE t.binding_id = b.id) AS n FROM template_bindings b "
                    "WHERE b.device_id = :d AND b.template_id = :t"
                ),
                {"d": c["device_id"], "t": tid},
            )
        ).one()
    assert int(b.n) == len(t["instance_sets"]) and b.detected_at is None
    assert calls == [[int(b.id)]]
    # a dry run binds nothing and schedules nothing
    r = await admin.post("/api/infra/objects/promote", json={**body, "dry_run": True})
    assert r.status_code == 200 and calls == [[int(b.id)]], r.text


async def test_rules_preview_enable_cap(rt: Runtime, virt: httpx.AsyncClient) -> None:
    admin = virt
    lab = await _vc(rt, admin, "VC2")
    gid = await default_group_id(admin)
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    objs = [HOST] + [vm(f"vm-{i}", f"app{i}") for i in range(5)] + [vm("vm-x", "db9")]
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=objs, counts={}), t0)
    url = f"/api/infra/vsphere/{lab['binding']}/promotion-rules"
    body = {"name": "Apps", "match": {"name_regex": "^app"}, "group_id": gid}
    for bad, msg in (
        ({**body, "match": {}}, "a rule needs at least one condition"),
        ({**body, "match": {"name_regex": "(a)\\1"}}, "invalid regex"),
        ({**body, "templates": ["nope"]}, "unknown template: nope"),
        ({**body, "match": {"power": ["paused"]}}, "power"),
    ):
        r = await admin.post(url, json=bad)
        assert r.status_code == 422 and msg in r.text, r.text
    r = await admin.post(url, json=body)
    assert r.status_code == 201, r.text
    rule = r.json()
    assert rule["enabled"] is False and rule["previewed"] is False
    assert (await admin.post(url, json={**body, "name": "apps"})).status_code == 409
    rurl = f"{url}/{rule['id']}"
    r = await admin.patch(rurl, json={"enabled": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "preview_required"
    await admin.put("/api/settings", json={"infra_vm_autopromote_cap": 2})
    p = (await admin.post(f"{rurl}/preview")).json()
    assert (p["matched"], p["would_promote"], p["over_cap"], p["cap"]) == (5, 2, 3, 2)
    assert p["digest"] == rule["definition_digest"] and len(p["sample"]) == 5
    r = await admin.patch(rurl, json={"enabled": True, "preview_digest": p["digest"]})
    assert r.status_code == 200, r.text
    count = "SELECT count(*) FROM infra_objects WHERE binding_id = :b AND device_id IS NOT NULL"

    async def two() -> bool:
        return await _scalar(rt, count, b=lab["binding"]) == 2

    await _wait(two)

    async def capped_events() -> int:
        return await _scalar(
            rt,
            "SELECT count(*) FROM events WHERE kind = 'infra_sync' AND device_id = :d "
            "AND message LIKE '%not promoted, limit of 2%'",
            d=lab["vc"],
        )

    await _wait(lambda: _true_if(capped_events, 1))
    # the same run again: the capped count did not grow -> no second event
    from netmon.infra.inventory import rules

    await rules.evaluate(rt, lab["binding"], None)
    assert await capped_events() == 1
    got = (await admin.get(url)).json()["items"][0]
    assert got["last_result"]["capped"] == 3 and got["previewed"] is True
    # a definition change of an enabled rule needs the new definition's preview
    r = await admin.patch(rurl, json={"match": {"name_regex": "^db"}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "preview_required"
    assert (await admin.get(url)).json()["items"][0]["match"] == {"name_regex": "^app"}
    # deleting the rule leaves its devices
    assert (await admin.delete(rurl)).status_code == 204
    assert await _scalar(rt, count, b=lab["binding"]) == 2


async def _true_if(fn: Any, want: int) -> bool:
    return await fn() == want


async def test_tags_new_vms_and_deleted_group(rt: Runtime, virt: httpx.AsyncClient) -> None:
    admin = virt
    lab = await _vc(rt, admin, "VC3")
    root = await default_group_id(admin)
    g = (await admin.post("/api/groups", json={"name": "Auto VMs", "parent_id": root})).json()
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    await feed(
        rt, lab["vc"], InventoryDelta(full=True, added=[HOST, vm("vm-1", "a1")], counts={}), t0
    )
    url = f"/api/infra/vsphere/{lab['binding']}/promotion-rules"
    # tags not readable: a tag rule matches nothing and its preview says so
    p = (
        await admin.post(
            f"{url}/preview", json={"name": "T", "match": {"tag": ["gold"]}, "group_id": g["id"]}
        )
    ).json()
    assert p["tags_available"] is False and p["matched"] == 0
    # a power rule enabled; a VM that appears later matches and is promoted by the writer's queue
    r = await admin.post(url, json={"name": "On", "match": {"power": ["on"]}, "group_id": g["id"]})
    rid = r.json()["id"]
    p = (await admin.post(f"{url}/{rid}/preview")).json()
    r = await admin.patch(f"{url}/{rid}", json={"enabled": True, "preview_digest": p["digest"]})
    assert r.status_code == 200
    later = datetime.now(UTC)
    await feed(rt, lab["vc"], InventoryDelta(full=False, added=[vm("vm-2", "late-vm")]), later)

    async def promoted() -> bool:
        return bool(await _scalar(rt, "SELECT count(*) FROM devices WHERE name = 'late-vm'"))

    await _wait(promoted)
    # the target group deleted: the rule is disabled (event + audit system)
    assert (await admin.delete(f"/api/groups/{g['id']}")).status_code in (200, 204)
    items = (await admin.get(url)).json()["items"]
    assert items[0]["enabled"] is False and items[0]["group_id"] is None
    msgs = await _scalar(
        rt,
        "SELECT count(*) FROM events WHERE kind = 'infra_sync' AND message LIKE "
        "'%was disabled: its target group was deleted'",
    )
    assert msgs == 1
