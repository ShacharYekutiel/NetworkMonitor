"""[infra-S1] S1-14 binding a vCenter / standalone ESXi against vcsim: the dry run's `vsphere`
block (about, privileges, host preview, condition counts, inventory counts; ≤ 60 s), the apply
body (conditions switches, hosts, `accept_risk_digest`) → binding active, host devices created
after the first inventory, audit rows; a stale digest → 409 and nothing created; a standalone
ESXi → `hosts: null`; the `VsphereSource` GET routes."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector.interface import InventoryObject
from netmon.infra.inventory import vsphere_bind as vb
from netmon.infra.vsphere import conditions as cd
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, requires_db


# ------------------------------------------------------------------ pure
def test_condition_counts_and_host_plan() -> None:
    from datetime import UTC, datetime

    now = datetime(2026, 12, 3, tzinfo=UTC)
    objs = {
        "host-1": InventoryObject("host-1", "host", "esx1.lab", attributes={"maintenance": False}),
        "host-2": InventoryObject("host-2", "host", "esx2.lab", attributes={"maintenance": True}),
        "vm-1": InventoryObject(
            "vm-1",
            "vm",
            "a",
            attributes={
                "power": "on",
                "host_ref": "host-1",
                "snapshot_oldest": "2026-11-01T00:00:00Z",
            },
        ),  # fmt: skip
        "vm-2": InventoryObject(
            "vm-2",
            "vm",
            "b",
            attributes={
                "power": "on",
                "host_ref": "host-2",
                "snapshot_oldest": "2026-11-01T00:00:00Z",
            },
        ),  # fmt: skip
    }
    counts = vb.condition_counts(objs, now)
    assert counts["snapshot_age"] == {"down": 1, "warning": 0}  # vm-2: host in maintenance
    out = vb.conditions_out(counts)
    assert [c["condition"] for c in out] == list(cd.CONDITIONS)
    assert out[1]["objects"] == {"down": 1, "warning": 0} and out[1]["sensor_id"] is None
    plan = vb.hosts_out(objs, [{"id": 7, "name": "esx1", "host": "10.0.0.9"}], 1)
    assert plan["total"] == 2 and plan["would_link"] == 1 and plan["over_cap"] == 1
    assert plan["items"][0]["match"] == {"device_id": 7, "device_name": "esx1", "by": "name"}


# ------------------------------------------------------------------ vcsim
def _cred(vc: Any) -> dict[str, Any]:
    return {
        "username": vc.username,
        "password": vc.password,
        "port": int(vc.port),
        "verify_tls": True,
        "ca_pem": Path(vc.ca_file).read_text(encoding="ascii"),
    }


async def _q(rt: Runtime, sql: str, **p: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as s:
        return [dict(r._mapping) for r in await s.execute(text(sql), p)]  # noqa: SLF001


async def _device(admin: httpx.AsyncClient, vc: Any, name: str) -> dict[str, Any]:
    # "localhost": vcsim reports every host at 127.0.0.1 (no address match to this device)
    d = await make_device(admin, name=name, host="localhost", infra_kind="service")
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/vsphere", json={"credentials": _cred(vc)}
    )
    assert r.status_code == 200, r.text
    return d


@pytest.fixture
async def virt(rt: Runtime, admin: httpx.AsyncClient) -> Any:
    rt.features.values["infra_virtualization"] = True
    r = await admin.put("/api/settings", json={"feature_audit_enabled": True})
    assert r.status_code == 200, r.text
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_virtualization", None)


@requires_db
@pytest.mark.vcsim
async def test_dry_run_and_apply(rt: Runtime, virt: httpx.AsyncClient, vcsim_factory: Any) -> None:
    from netmon.infra.collector.runtime import InfraCollector

    admin = virt
    vc = vcsim_factory(version="8.0.3")
    d = await _device(admin, vc, "vc-bind")
    t = time.monotonic()
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings", json={"template_id": "vmware_vcenter", "dry_run": True}
    )
    assert r.status_code == 200, r.text
    assert time.monotonic() - t < 60
    pv = r.json()
    vs = pv["vsphere"]
    assert vs["about"]["api_type"] == "VirtualCenter" and vs["about"]["version"] == "8.0.3"
    assert vs["about"]["product"]
    assert vs["privileges"]["state"] == "excess"  # vcsim: every account is Admin
    assert vs["privileges"]["blocking"] is True and len(vs["privileges"]["digest"]) == 64
    assert vs["inventory"]["vm"] > 0 and vs["inventory"]["host"] == 4
    assert vs["hosts"]["total"] == 4 and vs["hosts"]["would_create"] == 4
    assert {i["object_id"] for i in vs["hosts"]["items"]} == {0}
    assert [c["condition"] for c in vs["conditions"]] == list(cd.CONDITIONS)
    assert all(c["sensor_id"] is None and c["enabled"] for c in vs["conditions"])
    assert isinstance(vs["tags_available"], bool)
    assert "warnings" not in vs
    assert await _q(rt, "SELECT id FROM template_bindings WHERE device_id = :d", d=d["id"]) == []
    digest = vs["privileges"]["digest"]
    gid = await default_group_id(admin)

    # body checks: 422 before anything remote or stored
    for body, loc in (
        ({"conditions": {"nope": True}}, ["body", "vsphere", "conditions", "nope"]),
        ({"hosts": {"group_id": 999_999}}, ["body", "vsphere", "hosts", "group_id"]),
    ):
        r = await admin.post(
            f"/api/devices/{d['id']}/bindings",
            json={"template_id": "vmware_vcenter", "vsphere": body},
        )
        assert r.status_code == 422, r.text
        assert r.json()["error"]["details"][0]["loc"] == loc
    # a stale digest: 409, nothing created
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": "vmware_vcenter", "vsphere": {"accept_risk_digest": "0" * 64}},
    )
    assert r.status_code == 409, r.text
    assert r.json()["error"]["code"] == "privileges_changed"
    assert r.json()["error"]["details"] == [{"digest": digest}]
    assert await _q(rt, "SELECT id FROM template_bindings WHERE device_id = :d", d=d["id"]) == []

    # apply: conditions switch, hosts, acceptance
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={
            "template_id": "vmware_vcenter",
            "vsphere": {
                "conditions": {"snapshot_age": False},
                "hosts": {"group_id": gid, "auto_add": False},
                "accept_risk_digest": digest,
            },
        },
    )
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    assert r.json()["state"] == "active"
    conds = {
        c["condition"]: c
        for c in await _q(
            rt, "SELECT * FROM infra_inventory_conditions WHERE binding_id = :b", b=bid
        )
    }
    assert set(conds) == set(cd.CONDITIONS)
    assert conds["snapshot_age"]["enabled"] is False and conds["snapshot_age"]["sensor_id"] is None
    assert conds["heartbeat_lost"]["enabled"] and conds["heartbeat_lost"]["sensor_id"]
    src = await admin.get(f"/api/infra/vsphere/{bid}")
    assert src.status_code == 200, src.text
    s = src.json()
    assert s["risk"]["accepted"] and s["risk"]["current"] and s["risk"]["accepted_by"] == "admin"
    assert s["privileges"]["blocking"] is False and s["hosts"]["confirmed"] is False

    # the host choice is stored with the binding: a restart before the first collection keeps it
    pend = await _q(
        rt, "SELECT pending_hosts FROM infra_vsphere_sources WHERE binding_id = :b", b=bid
    )
    assert pend[0]["pending_hosts"]["group_id"] == gid
    assert pend[0]["pending_hosts"]["actor"]["name"] == "admin"
    if hasattr(rt, "infra_bind_hosts_checked"):
        del rt.infra_bind_hosts_checked  # what a restart loses: nothing the choice needs
    # the first collection writes the inventory; the host choice is applied after it
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = True
    old = rt.infra_collector
    rt.infra_collector = c
    try:
        await c.load_settings()
        c.writer.start()
        await c.reload()  # new units: due at their first-collection time
        await c.idle()
        now[0] += 4000
        await c.reload()
        await c.run_due()
        await c.writer.flush()
        await rt.drain()
        hosts = await _q(
            rt,
            "SELECT o.ref, o.device_id FROM infra_objects o WHERE o.binding_id = :b "
            "AND o.type = 'host'",
            b=bid,
        )
        assert len(hosts) == 4 and all(h["device_id"] for h in hosts), hosts
    finally:
        rt.infra_collector = old
        await c.end()
    pend = await _q(
        rt, "SELECT pending_hosts FROM infra_vsphere_sources WHERE binding_id = :b", b=bid
    )
    assert pend == [{"pending_hosts": None}]  # applied once
    s = (await admin.get(f"/api/infra/vsphere/{bid}")).json()
    assert s["hosts"]["confirmed"] and s["hosts"]["devices"] == 4 and not s["hosts"]["auto_add"]
    entries = (await admin.get("/api/audit", params={"limit": 200})).json()["items"]
    acts = {a["action"] for a in entries}
    confirm = [a for a in entries if a["action"] == "infra_vsphere.hosts_confirm"]
    assert confirm and confirm[0]["actor_type"] == "user" and confirm[0]["actor_name"] == "admin"
    assert {"binding.create", "infra_vsphere.risk_accept", "infra_vsphere.hosts_confirm"} <= acts
    # the list; a non-vSphere binding is 404 on the GET
    items = (await admin.get("/api/infra/vsphere")).json()["items"]
    assert [i["binding_id"] for i in items] == [bid]
    # ESXi finding 5: the vCenter card's support phase (as every other source's `support`), so a
    # 7.0 vCenter in technical guidance does not read "Vendor-supported"
    sup = items[0]["support"]
    assert sup is not None and sup["range"] == ">=8.0,<9.0" and sup["phase"] == "general", sup
    assert (await admin.get(f"/api/infra/vsphere/{bid}")).json()["support"] == sup
    via = await _q(rt, "SELECT id FROM template_bindings WHERE via_binding_id = :b", b=bid)
    assert via and (await admin.get(f"/api/infra/vsphere/{via[0]['id']}")).status_code == 404
    assert (await admin.get("/api/infra/vsphere/999999")).status_code == 404


@requires_db
@pytest.mark.vcsim
async def test_standalone_esxi(
    rt: Runtime, virt: httpx.AsyncClient, viewer: httpx.AsyncClient, vcsim_factory: Any
) -> None:
    admin = virt
    vc = vcsim_factory(esx=True, about="8.0.3")
    d = await _device(admin, vc, "esx-bind")
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": "vmware_esxi_host", "dry_run": True},
    )
    assert r.status_code == 200, r.text
    vs = r.json()["vsphere"]
    assert vs["about"]["api_type"] == "HostAgent" and vs["hosts"] is None
    assert vs["inventory"]["host"] == 1
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={
            "template_id": "vmware_esxi_host",
            "vsphere": {"hosts": {"group_id": await default_group_id(admin)}},
        },
    )
    assert r.status_code == 422, r.text
    r = await admin.put("/api/settings", json={"infra_vsphere_block_excess_privileges": False})
    assert r.status_code == 200, r.text
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings", json={"template_id": "vmware_esxi_host"}
    )
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    # the source row is created with the binding (not by the first collection)
    src = await _q(rt, "SELECT binding_id FROM infra_vsphere_sources WHERE binding_id = :b", b=bid)
    assert src == [{"binding_id": bid}]
    n = await _q(
        rt, "SELECT count(*) AS n FROM infra_inventory_conditions WHERE binding_id = :b", b=bid
    )
    assert n == [{"n": 5}]
    # a viewer sees the source without the excess privilege list
    r = await viewer.get(f"/api/infra/vsphere/{bid}")
    assert r.status_code == 200, r.text
    assert r.json()["privileges"]["excess"] == []
    assert [i["binding_id"] for i in (await viewer.get("/api/infra/vsphere")).json()["items"]] == [
        bid
    ]


@requires_db
@pytest.mark.vcsim
@pytest.mark.parametrize("point", ["apply", "collect", "hosts", "probe"])
async def test_delete_at_each_point_of_bind_and_first_collection(
    rt: Runtime,
    virt: httpx.AsyncClient,
    vcsim_factory: Any,
    point: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """QA D1 stress: bind with hosts → apply → first collection (inventory, host devices,
    via-binding probes), with the vCenter binding deleted (`devices=delete`) at several
    points while that work runs. Every delete answers 204, nothing raises in the collector, and
    nothing of the vCenter is left behind."""
    import asyncio

    from netmon.infra.collector.runtime import InfraCollector

    admin = virt
    r = await admin.put("/api/settings", json={"infra_vsphere_block_excess_privileges": False})
    assert r.status_code == 200, r.text
    vc = vcsim_factory(version="8.0.3")
    d = await _device(admin, vc, f"vc-del-{point}")
    gid = await default_group_id(admin)
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": "vmware_vcenter", "vsphere": {"hosts": {"group_id": gid}}},
    )
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = True
    old = rt.infra_collector
    rt.infra_collector = c
    errors: list[BaseException] = []

    async def delete() -> None:
        resp = await admin.delete(
            f"/api/bindings/{bid}", params={"sensors": "delete", "devices": "delete"}
        )
        assert resp.status_code in (204, 404), resp.text

    async def collect() -> None:
        await c.reload()
        await c.idle()
        now[0] += 4000
        await c.reload()
        await c.run_due()
        await c.writer.flush()
        await rt.drain()

    async def probes() -> None:
        await c.reload()
        for t in asyncio.as_completed(c._start_probes()):  # noqa: SLF001
            try:
                await t
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

    try:
        await c.load_settings()
        c.writer.start()
        if point == "apply":
            await delete()
            await collect()
        elif point == "collect":
            await asyncio.gather(collect(), delete())
        elif point == "hosts":  # the inventory written: hosts being added, rules, conditions

            async def late_delete() -> None:
                await asyncio.sleep(0.05)
                await delete()

            await asyncio.gather(collect(), late_delete())
        else:  # the via-bindings' first version probes
            await collect()
            await asyncio.gather(probes(), delete())
        await rt.drain()
    finally:
        rt.infra_collector = old
        await c.end()
    assert errors == []
    bad = [r.getMessage() for r in caplog.records if r.levelname in ("ERROR", "WARNING")]
    assert not [m for m in bad if "deadlock" in m or "never retrieved" in m], bad
    left = await _q(
        rt, "SELECT id FROM template_bindings WHERE id = :b OR via_binding_id = :b", b=bid
    )
    assert left == []
    assert await _q(rt, "SELECT id FROM infra_objects WHERE source_device_id = :d", d=d["id"]) == []
    hosts = await _q(rt, "SELECT id FROM devices WHERE infra_kind = 'hypervisor'")
    assert hosts == [], hosts


# ------------------------------------------------------------------ owner's round: nothing visible
class _Waiter:
    def __init__(self, last_full: float) -> None:
        self.last_full = last_full


class _Mirror:
    def __init__(self, counts: dict[str, int]) -> None:
        self.flat: dict[str, Any] = {}
        self._counts = counts

    def counts(self) -> dict[str, int]:
        return dict(self._counts)


class _Sess:
    is_open = True
    about = {"api_type": "VirtualCenter", "version": "7.0.3", "build": "24322018", "product": "x"}

    def __init__(self, counts: dict[str, int], read: bool = True) -> None:
        self.last_update = 1.0
        self.inventory_error = None
        self.waiter = _Waiter(5.0 if read else 0.0)
        self.mirror = _Mirror(counts)

    def take_inventory(self) -> None:
        return None


async def _block(monkeypatch: pytest.MonkeyPatch, sess: _Sess) -> dict[str, Any]:
    import asyncio

    from netmon.infra.vsphere import privileges

    async def check(_s: Any, _batch: int, timeout: float = 60) -> dict[str, Any]:
        return privileges.report({}, {}, "has_privilege_on_entities")

    monkeypatch.setattr(privileges, "check", check)
    facts = vb.PreviewFacts("vmware_vcenter", [], 10, True, 100)
    runner = type("R", (), {"sessions": {"vsphere": sess}, "ctx": None})()
    return await vb.preview_block(facts, runner, asyncio.get_running_loop().time() + 30)


async def test_no_host_and_no_vm_visible_adds_the_propagate_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Owner's round on vCenter 7.0.3: a read-only role assigned on "This object" only — the
    account logs in, the privileges are read-only, and the inventory holds no host and no VM.
    The preview's privilege message says to check "Propagate to children", in en and he;
    information only (state, blocking and the rest unchanged, no warning)."""
    from netmon.infra import texts

    out = await _block(monkeypatch, _Sess({}))
    p = out["privileges"]
    assert p["state"] == "read_only" and p["blocking"] is False
    assert p["message_l10n"] == {
        "en": f"The account has read rights only. {texts.VSPHERE_NOTHING_VISIBLE['en']}",
        "he": f"לחשבון הרשאות קריאה בלבד. {texts.VSPHERE_NOTHING_VISIBLE['he']}",
    }
    assert "Propagate to children" in p["message_l10n"]["en"]
    assert "Propagate to children" in p["message_l10n"]["he"]
    assert "warnings" not in out
    assert out["inventory"] == {"vm": 0, "template": 0, "host": 0, "cluster": 0, "datastore": 0}


@pytest.mark.parametrize(
    ("counts", "read"),
    [({"host": 8, "vm": 0}, True), ({"host": 0, "vm": 3}, True), ({}, False)],
    ids=["hosts-seen", "vms-seen", "inventory-not-read"],
)
async def test_no_hint_when_something_is_visible_or_nothing_was_read(
    monkeypatch: pytest.MonkeyPatch, counts: dict[str, int], read: bool
) -> None:
    out = await _block(monkeypatch, _Sess(counts, read))
    assert out["privileges"]["message_l10n"] == {
        "en": "The account has read rights only",
        "he": "לחשבון הרשאות קריאה בלבד",
    }
