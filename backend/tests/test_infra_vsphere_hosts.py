"""[infra-S1] S1-10 ESXi hosts as devices (owner decision 2): preview (name / short name /
address matching, ambiguity), nothing created before the confirmation, link vs create vs skip,
an ambiguous host never linked, the cap with one warning event, the automatic addition of a
host that appears later (one `infra_sync` event), a removed host marked "no longer exists" and
nothing paused / deleted, and the vCenter unbind `devices` choice (created devices paused /
deleted, linked ones only unlinked). The inventory is fed through the writer (no vcsim)."""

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


def host(ref: str, name: str, ip: str | None = None) -> InventoryObject:
    attrs: dict[str, Any] = {"connection": "connected", "maintenance": False, "version": "8.0.3"}
    if ip:
        attrs["mgmt_ip"] = ip
    return InventoryObject(ref=ref, type="host", name=name, attributes=attrs)


async def feed(rt: Runtime, vc: int, delta: InventoryDelta, at: datetime) -> None:
    res = CollectResult("j", "vsphere", vc, at.isoformat(), at.isoformat(), "ok", inventory=delta)
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])


@pytest.fixture
async def virt(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_virtualization"] = True
    rt.infra_inventory_state = iw.InventoryState()
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_virtualization", None)
        await admin.put("/api/settings", json={"infra_vsphere_host_device_cap": 200})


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


async def _count(rt: Runtime, sql: str, **p: Any) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text(sql), p)).scalar_one())


async def _events(rt: Runtime, vc: int) -> list[str]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text(
                "SELECT message FROM events WHERE kind = 'infra_sync' AND device_id = :d "
                "ORDER BY id"
            ),
            {"d": vc},
        )
        return [r.message for r in rows]


async def test_preview_confirm_link_create_skip(rt: Runtime, virt: httpx.AsyncClient) -> None:
    admin = virt
    lab = await _vc(rt, admin, "VC1")
    gid = await default_group_id(admin)
    target = (await admin.post("/api/groups", json={"name": "ESXi", "parent_id": gid})).json()
    linked = await make_device(admin, name="esx1.lab.local", host="10.1.0.1")
    by_ip = await make_device(admin, name="odd-name", host="10.1.0.4")
    await make_device(admin, name="esx3", host="10.9.0.1")
    await make_device(admin, name="ESX3.other", host="10.9.0.2")
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    objs = [
        host("host-1", "esx1"),
        host("host-2", "esx2", "10.1.0.2"),
        host("host-3", "esx3"),
        host("host-4", "esx4", "10.1.0.4"),
    ]
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=objs, counts={"host": 4}), t0)
    url = f"/api/infra/vsphere/{lab['binding']}/hosts"
    devices_before = await _count(rt, "SELECT count(*) FROM devices")
    p = (await admin.get(f"{url}/preview")).json()
    by = {i["ref"]: i for i in p["items"]}
    assert by["host-1"]["proposed"] == "link"
    assert by["host-1"]["match"] == {
        "device_id": linked["id"], "device_name": "esx1.lab.local", "by": "name",
    }  # fmt: skip
    assert by["host-2"]["proposed"] == "create" and by["host-2"]["match"] is None
    assert by["host-3"]["ambiguous"] is True and by["host-3"]["proposed"] == "skip"
    assert by["host-4"]["match"]["by"] == "address"
    assert (p["total"], p["would_create"], p["would_link"], p["over_cap"]) == (4, 1, 2, 0)
    assert await _count(rt, "SELECT count(*) FROM devices") == devices_before  # nothing yet
    # an ambiguous host is never linked, not even by an override
    r = await admin.post(
        f"{url}/confirm",
        json={"group_id": target["id"], "auto_add": True, "overrides": {"host-3": "link"}},
    )
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "overrides", "host-3"]
    r = await admin.post(f"{url}/confirm", json={"group_id": 999999, "auto_add": True})
    assert r.status_code == 422
    r = await admin.post(
        f"{url}/confirm",
        json={"group_id": target["id"], "auto_add": True, "overrides": {"host-4": "skip"}},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["created"], out["linked"], out["skipped"], out["over_cap"]) == (1, 1, 2, 0)
    src = out["source"]
    assert src["hosts"]["confirmed"] is True and src["hosts"]["group_id"] == target["id"]
    assert src["hosts"]["devices"] == 2 and src["hosts"]["needs_decision"] == 1
    async with rt.sessionmaker() as s:
        rows = {
            r.ref: r
            for r in await s.execute(
                text(
                    "SELECT o.ref, d.id, d.name, d.host, d.group_id, d.infra_kind "
                    "FROM infra_objects o JOIN devices d ON d.id = o.device_id "
                    "WHERE o.binding_id = :b"
                ),
                {"b": lab["binding"]},
            )
        }
        via = {
            r.object_ref: r.device_id
            for r in await s.execute(
                text(
                    "SELECT object_ref, device_id FROM template_bindings "
                    "WHERE via_binding_id = :b AND template_id = 'vmware_esxi_host'"
                ),
                {"b": lab["binding"]},
            )
        }
        member = await s.execute(
            text(
                "SELECT from_device_id FROM infra_relations WHERE kind = 'member_of' "
                "AND to_device_id = :v"
            ),
            {"v": lab["vc"]},
        )
        members = {r.from_device_id for r in member}
    assert rows["host-1"].id == linked["id"] and rows["host-1"].infra_kind == "hypervisor"
    assert rows["host-1"].group_id != target["id"]  # a linked device is not moved
    new = rows["host-2"]
    assert (new.name, new.host, new.group_id, new.infra_kind) == (
        "esx2", "10.1.0.2", target["id"], "hypervisor",
    )  # fmt: skip
    assert set(rows) == {"host-1", "host-2"} and by_ip["id"] not in {r.id for r in rows.values()}
    assert via == {"host-1": linked["id"], "host-2": new.id}
    assert members == {linked["id"], new.id}
    assert await _events(rt, lab["vc"]) == ["2 ESXi hosts added from vCenter VC1"]
    audit = (await admin.get("/api/audit", params={"entity_type": "device"})).json()["items"]
    assert any(a["action"] == "infra_vsphere.hosts_confirm" for a in audit)
    # repeatable: the skipped host-4 now as create; existing host devices untouched
    r = await admin.post(
        f"{url}/confirm",
        json={"group_id": target["id"], "auto_add": False, "overrides": {"host-4": "create"}},
    )
    assert r.json()["created"] == 1 and r.json()["source"]["hosts"]["auto_add"] is False


async def test_cap_later_addition_and_removal(rt: Runtime, virt: httpx.AsyncClient) -> None:
    admin = virt
    lab = await _vc(rt, admin, "VC2")
    gid = await default_group_id(admin)
    await admin.put("/api/settings", json={"infra_vsphere_host_device_cap": 3})
    t0 = datetime.now(UTC) - timedelta(minutes=10)
    objs = [host(f"h-{i}", f"cap-esx{i}") for i in range(5)]
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=objs, counts={"host": 5}), t0)
    r = await admin.post(
        f"/api/infra/vsphere/{lab['binding']}/hosts/confirm",
        json={"group_id": gid, "auto_add": True},
    )
    assert r.status_code == 200, r.text
    assert (r.json()["created"], r.json()["over_cap"]) == (3, 2)
    assert r.json()["source"]["hosts"]["not_added_limit"] == 2
    ev = await _events(rt, lab["vc"])
    assert ev[0] == "3 ESXi hosts added from vCenter VC2"
    assert len([e for e in ev if "not added: limit of 3" in e]) == 1  # one warning event
    # the cap raised; a host added to vCenter later becomes a device on its own
    await admin.put("/api/settings", json={"infra_vsphere_host_device_cap": 200})
    later = datetime.now(UTC) + timedelta(minutes=1)
    await feed(rt, lab["vc"], InventoryDelta(full=False, added=[host("h-9", "late-esx")]), later)
    for _ in range(50):
        await asyncio.sleep(0.05)
        if await _count(rt, "SELECT count(*) FROM devices WHERE name = 'late-esx'"):
            break
    assert await _count(rt, "SELECT count(*) FROM devices WHERE name = 'late-esx'") == 1
    # hosts skipped / over the cap at the confirmation are not added automatically
    assert await _count(rt, "SELECT count(*) FROM devices WHERE name LIKE 'cap-esx%'") == 3
    assert (await _events(rt, lab["vc"]))[-1] == "1 ESXi host added from vCenter VC2"
    # removed from vCenter: "no longer exists", nothing paused or deleted
    did = await _count(rt, "SELECT id FROM devices WHERE name = 'late-esx'")
    await feed(rt, lab["vc"], InventoryDelta(full=False, removed=["h-9"]), later + timedelta(1))
    d = (await admin.get(f"/api/devices/{did}")).json()
    assert d["infra_source"]["exists"] is False and d["enabled"] is True


async def test_unbind_devices_choice(rt: Runtime, virt: httpx.AsyncClient) -> None:
    admin = virt
    lab = await _vc(rt, admin, "VC3")
    gid = await default_group_id(admin)
    pre = await make_device(admin, name="old-esx", host="10.7.0.1")
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    objs = [host("x-1", "old-esx"), host("x-2", "new-esx")]
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=objs, counts={"host": 2}), t0)
    r = await admin.post(
        f"/api/infra/vsphere/{lab['binding']}/hosts/confirm",
        json={"group_id": gid, "auto_add": True},
    )
    assert (r.json()["created"], r.json()["linked"]) == (1, 1)
    created = await _count(rt, "SELECT id FROM devices WHERE name = 'new-esx'")
    url = f"/api/bindings/{lab['binding']}"
    r = await admin.delete(url, params={"sensors": "keep"})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["query", "devices"]
    assert "no longer linked to vCenter" in r.json()["error"]["details"][0]["msg"]
    r = await admin.delete(url, params={"sensors": "keep", "devices": "delete"})
    assert r.status_code == 204, r.text
    assert await _count(rt, "SELECT count(*) FROM devices WHERE id = :i", i=created) == 0
    kept = (await admin.get(f"/api/devices/{pre['id']}")).json()
    assert kept["enabled"] is True and "infra_source" not in kept  # only unlinked
    assert (
        await _count(
            rt, "SELECT count(*) FROM template_bindings WHERE via_binding_id = :b", b=lab["binding"]
        )
        == 0
    )
    # pause: created devices disabled
    lab2 = await _vc(rt, admin, "VC4")
    await feed(
        rt, lab2["vc"], InventoryDelta(full=True, added=[host("y-1", "p-esx")], counts={}), t0
    )
    await admin.post(
        f"/api/infra/vsphere/{lab2['binding']}/hosts/confirm",
        json={"group_id": gid, "auto_add": True},
    )
    pid = await _count(rt, "SELECT id FROM devices WHERE name = 'p-esx'")
    r = await admin.delete(
        f"/api/bindings/{lab2['binding']}", params={"sensors": "pause", "devices": "pause"}
    )
    assert r.status_code == 204, r.text
    assert (await admin.get(f"/api/devices/{pid}")).json()["enabled"] is False


async def test_unbind_keep_leaves_ordinary_devices(rt: Runtime, virt: httpx.AsyncClient) -> None:
    """Lead ruling on S1-10: with `devices=keep` the kept devices become ordinary devices — no
    `infra_source`, no mark — and are otherwise unchanged."""
    admin = virt
    lab = await _vc(rt, admin, "VC5")
    gid = await default_group_id(admin)
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    await feed(
        rt, lab["vc"], InventoryDelta(full=True, added=[host("k-1", "keep-esx")], counts={}), t0
    )
    await admin.post(
        f"/api/infra/vsphere/{lab['binding']}/hosts/confirm",
        json={"group_id": gid, "auto_add": True},
    )
    did = await _count(rt, "SELECT id FROM devices WHERE name = 'keep-esx'")
    before = (await admin.get(f"/api/devices/{did}")).json()
    assert before["infra_source"]["exists"] is True
    r = await admin.delete(
        f"/api/bindings/{lab['binding']}", params={"sensors": "keep", "devices": "keep"}
    )
    assert r.status_code == 204, r.text
    after = (await admin.get(f"/api/devices/{did}")).json()
    assert "infra_source" not in after and "infra_warnings" not in after
    same = ("name", "host", "group_id", "enabled", "infra_kind", "dependency")
    assert {k: after[k] for k in same} == {k: before[k] for k in same}
    audit = (await admin.get("/api/audit", params={"entity_type": "binding"})).json()["items"]
    entry = next(a for a in audit if a["action"] == "binding.delete")
    assert entry["changes"]["devices"] == [None, "keep"]


async def test_hosts_sharing_one_device_are_ambiguous(rt: Runtime, virt: httpx.AsyncClient) -> None:
    """Two hosts whose only match is one device, and a host whose only match is the vCenter's
    own device: never proposed `link`; confirm never links one device twice (no 500)."""
    admin = virt
    lab = await _vc(rt, admin, "VC-shared")
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE devices SET host = '10.7.0.9' WHERE id = :d"), {"d": lab["vc"]}
        )
        await s.commit()
    gid = await default_group_id(admin)
    shared = await make_device(admin, name="esx01", host="10.7.0.50")
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    objs = [host("host-a", "esx01.a"), host("host-b", "esx01.b"), host("host-c", "z", "10.7.0.9")]
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=objs, counts={"host": 3}), t0)
    url = f"/api/infra/vsphere/{lab['binding']}/hosts"
    by = {i["ref"]: i for i in (await admin.get(f"{url}/preview")).json()["items"]}
    for ref in ("host-a", "host-b"):
        assert (by[ref]["proposed"], by[ref]["ambiguous"], by[ref]["match"]) == ("skip", True, None)
    assert by["host-c"]["proposed"] == "create" and by["host-c"]["match"] is None
    r = await admin.post(f"{url}/confirm", json={"group_id": gid, "overrides": {"host-a": "link"}})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "overrides", "host-a"]
    r = await admin.post(f"{url}/confirm", json={"group_id": gid})
    assert r.status_code == 200, r.text
    assert (r.json()["created"], r.json()["linked"], r.json()["skipped"]) == (1, 0, 2)
    assert (
        await _count(rt, "SELECT count(*) FROM infra_objects WHERE device_id = :d", d=shared["id"])
        == 0
    )
    assert (
        await _count(rt, "SELECT count(*) FROM infra_objects WHERE device_id = :d", d=lab["vc"])
        == 0
    )
    # promote: a link to the vCenter's own device or to one device twice -> 422, not 500
    vms = [InventoryObject(ref=f"vm-{i}", type="vm", name=f"v{i}", attributes={}) for i in (1, 2)]
    await feed(rt, lab["vc"], InventoryDelta(full=False, added=vms), t0 + timedelta(seconds=1))
    async with rt.sessionmaker() as s:
        ids = {
            r.ref: int(r.id)
            for r in await s.execute(
                text("SELECT id, ref FROM infra_objects WHERE binding_id = :b AND type = 'vm'"),
                {"b": lab["binding"]},
            )
        }
    body = {"object_ids": [ids["vm-1"], ids["vm-2"]], "group_id": gid}
    for link in (
        {str(ids["vm-1"]): lab["vc"]},
        {str(ids["vm-1"]): shared["id"], str(ids["vm-2"]): shared["id"]},
    ):
        r = await admin.post("/api/infra/objects/promote", json={**body, "link": link})
        assert r.status_code == 422, r.text
