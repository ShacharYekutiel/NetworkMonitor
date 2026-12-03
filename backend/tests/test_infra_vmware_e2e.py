"""[infra-S1] S1-Q1 — backend end to end against vcsim (architecture § IT.6.13 S1-Q1).

One flow on the real collector, writer, API and database (both DB modes), vcsim 8.0.3 saved model
behind the privilege shim (tests/sim/vcsim; a read-only account unless a step says otherwise):

part A  bind a vCenter (dry run, then for real) → the first collection: privilege check
        `read_only`, inventory → host preview / confirm → host devices with via-bindings →
        GET /api/infra/objects (VM list, facets, typeahead) → promote (dry run, then for real):
        devices with `dependency_mode = infra`, `runs_on` the host device.
part B  changes on vcsim: power-off by a user (classified `user`), vMotion (`runs_on` follows),
        host maintenance mode (one follow window covering the host and its VMs; ends on exit) →
        privilege block (shim `excess`) / accept / withdraw / back to read-only.

Pending (B1's current work, marked with pytest.skip / annotations so they show up in -rs):
S1-11 inventory conditions (power-off / snapshot condition sensors), S1-14 the bind preview's
`vsphere` block and the GET /api/infra/vsphere sources. Statement counts are recorded in part A
(`STATEMENTS`) for the report, not asserted.
"""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, requires_db
from tests.conftest_vcsim import VCSIM_TEST_ONLY_PASSWORD, VCSIM_TEST_ONLY_USERNAME

pytestmark = [requires_db, pytest.mark.vcsim]

STATEMENTS: dict[str, int] = {}


# ------------------------------------------------------------------ helpers
class Lab:
    """The collector driven by hand: one `cycle()` = one due collection round, flushed."""

    def __init__(self, rt: Runtime) -> None:
        from netmon.infra.collector.runtime import InfraCollector

        self.rt = rt
        self.now = [1000.0]
        self.c = InfraCollector(rt, clock=lambda: self.now[0])
        self.ran: list[int] = []

    async def start(self, monkeypatch: pytest.MonkeyPatch | None = None) -> None:
        if monkeypatch is not None:
            # the vSphere session decides "update interval passed" on time.monotonic(): give it
            # the lab clock, so one cycle (+4000 s) also brings the mirror up to date
            import types

            from netmon.infra.vsphere import session as vsession

            clock = types.SimpleNamespace(
                **{
                    k: getattr(vsession.time, k)
                    for k in dir(vsession.time)
                    if not k.startswith("_")
                }
            )
            clock.monotonic = lambda: self.now[0]
            from netmon.infra.vsphere import mirror as vmirror

            monkeypatch.setattr(vsession, "time", clock)
            monkeypatch.setattr(vmirror, "time", clock)  # waiter.last_full: the same clock
        self.c.running = True
        await self.c.load_settings()
        self.c.writer.start()
        self.old = self.rt.infra_collector
        self.rt.infra_collector = self.c

    async def cycle(self, n: int = 1) -> None:
        for _ in range(n):
            await self.c.idle()
            self.now[0] += 4000
            await self.c.reload()
            self.ran.append(await self.c.run_due())
            await self.c.writer.flush()
            await self.rt.drain()

    async def end(self) -> None:
        self.rt.infra_collector = self.old
        await self.c.end()


async def q(rt: Runtime, sql: str, **p: Any) -> list[Any]:
    async with rt.sessionmaker() as s:
        return list(await s.execute(text(sql), p))


async def scalar(rt: Runtime, sql: str, **p: Any) -> Any:
    async with rt.sessionmaker() as s:
        return (await s.execute(text(sql), p)).scalar_one()


def vim_si(vc: Any) -> Any:
    """A pyVmomi session straight to vcsim (not through the shim): the "vSphere Client" of the
    test, making the changes a vCenter user would make."""
    from pyVim.connect import SmartConnect

    ctx = ssl.create_default_context(cafile=vc.ca_file)
    return SmartConnect(
        host=vc.host,
        port=int(vc.info["vcsim_port"]),
        user=VCSIM_TEST_ONLY_USERNAME,
        pwd=VCSIM_TEST_ONLY_PASSWORD,
        sslContext=ctx,
    )


def vim_obj(si: Any, kind: str, name: str) -> Any:
    from pyVmomi import vim

    t = {"vm": vim.VirtualMachine, "host": vim.HostSystem}[kind]
    view = si.content.viewManager.CreateContainerView(si.content.rootFolder, [t], True)
    try:
        return next(o for o in view.view if o.name == name)
    finally:
        view.Destroy()


def wait_task(task: Any) -> None:
    import time

    for _ in range(200):
        if task.info.state in ("success", "error"):
            break
        time.sleep(0.05)
    assert task.info.state == "success", task.info.error


@pytest.fixture
async def virt(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_virtualization"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_virtualization", None)


async def bind_vcenter(
    rt: Runtime, admin: httpx.AsyncClient, vc: Any, host: str = "localhost"
) -> dict[str, Any]:
    """The vCenter service device with its vsphere credential. `host` is `localhost` (in the
    test certificate): every vcsim host reports the listen address 127.0.0.1 as its management
    address, so a vCenter device at 127.0.0.1 would match all of them (covered by
    test_hosts_sharing_one_matching_device_are_ambiguous)."""
    d = await make_device(admin, name="vc-e2e", host=host, infra_kind="service")
    cred = {
        "username": vc.username,
        "password": vc.password,
        "port": int(vc.port),
        "verify_tls": True,
        "ca_pem": await asyncio.to_thread(Path(vc.ca_file).read_text, encoding="ascii"),
    }
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/vsphere", json={"credentials": cred}
    )
    assert r.status_code == 200, r.text
    return {"device": int(d["id"])}


def _pending(what: str) -> None:
    import warnings

    warnings.warn(f"S1-Q1 step pending: {what}", stacklevel=2)


# ------------------------------------------------------------------ part A
async def test_part_a_bind_inventory_hosts_list_promote(
    rt: Runtime, virt: httpx.AsyncClient, vcsim_factory: Callable[..., Any]
) -> None:
    admin = virt
    vc = vcsim_factory(version="8.0.3", shim="read_only")
    lab = await bind_vcenter(rt, admin, vc)
    dev = lab["device"]

    # 1. bind preview (dry run): every query ok, version detected; nothing stored
    r = await admin.post(
        f"/api/devices/{dev}/bindings", json={"template_id": "vmware_vcenter", "dry_run": True}
    )
    assert r.status_code == 200, r.text
    p = r.json()
    assert (p["detected_version"], p["version_status"]) == ("8.0.3", "supported")
    assert all(x["status"] == "ok" for x in p["queries"]), [
        (x["id"], x["status"], x.get("message")) for x in p["queries"]
    ]
    if "vsphere" not in p:
        _pending("S1-14 bind preview `vsphere` block (privileges, host preview, condition counts)")
    assert (
        await scalar(rt, "SELECT count(*) FROM template_bindings WHERE device_id = :d", d=dev) == 0
    )

    # 2. bind for real; the shim's call log shows the dry run logged out (vCenter session limits)
    r = await admin.post(
        f"/api/devices/{dev}/bindings", json={"template_id": "vmware_vcenter", "dry_run": False}
    )
    assert r.status_code == 201, r.text
    binding = int(r.json()["id"])
    calls = [c["method"] for c in vc.shim_calls()]
    assert calls.count("Login") == calls.count("Logout"), calls

    # 3. first collection: privilege check (read-only via the shim) → collects the inventory
    coll = Lab(rt)
    await coll.start()
    try:
        vc.shim_clear_calls()
        await coll.cycle(2)
        src = (
            await q(
                rt,
                "SELECT privilege_state, privilege_method, privileges_digest FROM "
                "infra_vsphere_sources WHERE binding_id = :b",
                b=binding,
            )
        )[0]
        assert src.privilege_state == "read_only", src
        assert src.privilege_method == "has_privilege_on_entities"
        assert src.privileges_digest is None
        state = (
            await q(
                rt,
                "SELECT state, error FROM infra_collection_state WHERE device_id = :d AND source "
                "= 'vsphere'",
                d=dev,
            )
        )[0]
        assert state.state == "ok", state
        methods = {c["method"] for c in vc.shim_calls()}
        assert {"HasPrivilegeOnEntities", "WaitForUpdatesEx"} <= methods, methods
        counts = {
            r.type: r.n
            for r in await q(
                rt,
                "SELECT type, count(*) AS n FROM infra_objects WHERE binding_id = :b AND "
                "deleted_at IS NULL GROUP BY type",
                b=binding,
            )
        }
        # vcsim's default model: 4 VMs, 4 hosts (3 in DC0_C0 + the standalone DC0_H0), 1 datastore
        assert counts.get("vm") == 4 and counts.get("host") == 4, counts
        # DC0_C0 + the standalone host's ComputeResource (a `cluster` row, architecture § IT.6.4)
        assert counts.get("cluster") == 2 and counts.get("datastore", 0) >= 1, counts
        vms = {
            r.name: r
            for r in await q(
                rt,
                "SELECT id, ref, name, attributes FROM infra_objects WHERE binding_id = :b AND "
                "type = 'vm'",
                b=binding,
            )
        }
        assert all(v.attributes.get("power") == "on" for v in vms.values()), {
            n: v.attributes.get("power") for n, v in vms.items()
        }
        assert all(v.attributes.get("host_ref") for v in vms.values())

        # 4. hosts: preview (nothing created) → confirm into a group → one device + via-binding each
        r = await admin.get(f"/api/infra/vsphere/{binding}/hosts/preview")
        assert r.status_code == 200, r.text
        prev = r.json()
        n_dev = await scalar(rt, "SELECT count(*) FROM devices")
        assert len(prev["items"]) == 4, prev
        gid = await default_group_id(admin)
        hg = (await admin.post("/api/groups", json={"name": "ESXi e2e", "parent_id": gid})).json()[
            "id"
        ]
        r = await admin.post(f"/api/infra/vsphere/{binding}/hosts/confirm", json={"group_id": hg})
        assert r.status_code == 200, r.text
        await coll.cycle()
        hosts = await q(
            rt,
            "SELECT o.ref, o.name, o.device_id, d.infra_kind, d.group_id FROM infra_objects o "
            "JOIN devices d ON d.id = o.device_id WHERE o.binding_id = :b AND o.type = 'host'",
            b=binding,
        )
        assert len(hosts) == 4 and all(
            h.infra_kind == "hypervisor" and h.group_id == hg for h in hosts
        ), hosts
        assert await scalar(rt, "SELECT count(*) FROM devices") == n_dev + 4
        via = await scalar(
            rt,
            "SELECT count(*) FROM template_bindings WHERE via_binding_id = :b AND template_id = "
            "'vmware_esxi_host'",
            b=binding,
        )
        assert via == 4

        # 5. the VM list API: filters, facets, typeahead
        r = await admin.get("/api/infra/objects", params={"binding_id": binding, "facets": "true"})
        assert r.status_code == 200, r.text
        page = r.json()
        assert page["total"] == 4 and not page["capped"] and not page["stale"], page
        assert page["facets"]["power"].get("on") == 4
        assert all(o["host"] and o["host"]["device_id"] for o in page["items"]), page["items"]
        assert all(o["datastores"] for o in page["items"])
        some_host = page["items"][0]["host"]
        r = await admin.get(
            "/api/infra/objects", params={"binding_id": binding, "host": some_host["ref"]}
        )
        assert r.status_code == 200 and r.json()["total"] >= 1
        r = await admin.get(
            "/api/infra/objects",
            params={"type": "host", "binding_id": binding, "q": "DC0", "limit": 10},
        )
        assert r.status_code == 200 and len(r.json()["items"]) == 4, r.text

        # 6. promote two VMs of the cluster: dry run writes nothing, then devices with infra mode
        cl_vms = sorted(n for n in vms if n.startswith("DC0_C0_"))
        ids = [vms[n].id for n in cl_vms]
        body = {"object_ids": ids, "group_id": gid, "templates": [], "add_ping": False}
        n_dev = await scalar(rt, "SELECT count(*) FROM devices")
        r = await admin.post("/api/infra/objects/promote", json={**body, "dry_run": True})
        assert r.status_code == 200, r.text
        assert await scalar(rt, "SELECT count(*) FROM devices") == n_dev
        r = await admin.post("/api/infra/objects/promote", json={**body, "dry_run": False})
        assert r.status_code == 201, r.text
        assert len(r.json()["created"]) == 2, r.json()
        promoted = await q(
            rt,
            "SELECT o.name, d.id, d.dependency_mode, d.infra_kind, (SELECT to_device_id FROM "
            "infra_relations r "
            "WHERE r.from_device_id = d.id AND r.kind = 'runs_on') AS runs_on, h.device_id AS "
            "host_dev "
            "FROM infra_objects o JOIN devices d ON d.id = o.device_id JOIN infra_objects h ON "
            "h.binding_id = o.binding_id "
            "AND h.ref = o.attributes->>'host_ref' WHERE o.binding_id = :b AND o.type = 'vm' AND "
            "o.device_id IS NOT NULL",
            b=binding,
        )
        assert len(promoted) == 2
        for v in promoted:
            assert v.dependency_mode == "infra" and v.infra_kind == "vm", v
            assert v.runs_on == v.host_dev and v.runs_on is not None, v
        r = await admin.get(
            "/api/infra/objects", params={"binding_id": binding, "promoted": "true"}
        )
        assert r.json()["total"] == 2
    finally:
        await coll.end()


# ------------------------------------------------------------------ defects found by S1-Q1 (fixed)
async def test_hosts_sharing_one_matching_device_are_ambiguous(
    rt: Runtime, virt: httpx.AsyncClient, vcsim_factory: Callable[..., Any]
) -> None:
    admin = virt
    vc = vcsim_factory(version="8.0.3", shim="read_only")
    # the vCenter device at 127.0.0.1 = every vcsim host's management address
    dev = (await bind_vcenter(rt, admin, vc, host=vc.host))["device"]
    r = await admin.post(
        f"/api/devices/{dev}/bindings", json={"template_id": "vmware_vcenter", "dry_run": False}
    )
    assert r.status_code == 201, r.text
    binding = int(r.json()["id"])
    coll = Lab(rt)
    await coll.start()
    try:
        await coll.cycle(2)
        r = await admin.get(f"/api/infra/vsphere/{binding}/hosts/preview")
        assert r.status_code == 200, r.text
        links = [i for i in r.json()["items"] if i.get("proposed") == "link"]
        targets = [i["match"]["device_id"] for i in links]
        assert len(targets) == len(set(targets)), f"one device proposed for several hosts: {links}"
        gid = await default_group_id(admin)
        r = await admin.post(f"/api/infra/vsphere/{binding}/hosts/confirm", json={"group_id": gid})
        assert r.status_code == 200, r.text
    finally:
        await coll.end()


# ------------------------------------------------------------------ part B
async def setup_through_promote(
    rt: Runtime, admin: httpx.AsyncClient, vc: Any, coll: Lab
) -> dict[str, Any]:
    """Part A without its assertions: bound, collected, hosts confirmed, the two cluster VMs
    promoted. Returns binding, device ids by VM / host name."""
    dev = (await bind_vcenter(rt, admin, vc))["device"]
    r = await admin.post(
        f"/api/devices/{dev}/bindings", json={"template_id": "vmware_vcenter", "dry_run": False}
    )
    assert r.status_code == 201, r.text
    binding = int(r.json()["id"])
    await coll.cycle(2)
    gid = await default_group_id(admin)
    r = await admin.post(f"/api/infra/vsphere/{binding}/hosts/confirm", json={"group_id": gid})
    assert r.status_code == 200, r.text
    await coll.cycle()
    vms = {
        r.name: int(r.id)
        for r in await q(
            rt,
            "SELECT id, name FROM infra_objects WHERE binding_id = :b AND type = 'vm' "
            "AND name LIKE 'DC0_C0_%'",
            b=binding,
        )
    }
    body = {"object_ids": sorted(vms.values()), "group_id": gid, "templates": []}
    r = await admin.post("/api/infra/objects/promote", json={**body, "add_ping": False})
    assert r.status_code == 201, r.text
    await coll.cycle()
    rows = await q(
        rt,
        "SELECT name, type, ref, device_id, attributes->>'host_ref' AS host_ref FROM infra_objects "
        "WHERE binding_id = :b AND type IN ('vm', 'host') AND device_id IS NOT NULL",
        b=binding,
    )
    return {"binding": binding, "vc_device": dev, "objs": {r.name: r for r in rows}}


async def runs_on(rt: Runtime, device_id: int) -> int | None:
    rows = await q(
        rt,
        "SELECT to_device_id FROM infra_relations WHERE from_device_id = :d AND kind = 'runs_on'",
        d=device_id,
    )
    return int(rows[0].to_device_id) if rows else None


async def test_part_b_poweroff_vmotion_maintenance_follow(
    rt: Runtime,
    virt: httpx.AsyncClient,
    vcsim_factory: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = virt
    r = await admin.put("/api/settings", json={"infra_object_change_debounce_s": 0})
    assert r.status_code == 200, r.text
    vc = vcsim_factory(version="8.0.3", shim="read_only")
    coll = Lab(rt)
    await coll.start(monkeypatch)
    si = await asyncio.to_thread(vim_si, vc)
    try:
        lab = await setup_through_promote(rt, admin, vc, coll)
        objs = lab["objs"]
        vm_names = sorted(n for n, o in objs.items() if o.type == "vm")
        assert len(vm_names) == 2, objs
        hosts_by_ref = {o.ref: o for o in objs.values() if o.type == "host"}
        v1, v2 = (objs[n] for n in vm_names)

        # 1. power-off by a vCenter user: power off, classified `user`, the event names the user
        def power_off() -> None:
            wait_task(vim_obj(si, "vm", v1.name).PowerOffVM_Task())

        await asyncio.to_thread(power_off)
        await coll.cycle()
        a = (
            await q(
                rt,
                "SELECT attributes FROM infra_objects WHERE device_id = :d",
                d=v1.device_id,
            )
        )[0].attributes
        assert a.get("power") == "off", a
        msgs = [
            r.message
            for r in await q(
                rt, "SELECT message FROM events WHERE kind = 'infra_object_change' ORDER BY id"
            )
        ]
        assert any(
            v1.name in m and f"powered off by {VCSIM_TEST_ONLY_USERNAME}" in m for m in msgs
        ), msgs
        _pending(
            "S1-11 condition sensor `power_off_unexpected` (expected: not flagged, powered off "
            "by a user)"
        )

        # 2. vMotion: v2 moves to another cluster host → runs_on follows without user action
        old_host = v2.host_ref
        new_ref = next(
            ref
            for ref, h in hosts_by_ref.items()
            if ref != old_host and h.name.startswith("DC0_C0_")
        )

        def vmotion() -> None:
            from pyVmomi import vim

            vm = vim_obj(si, "vm", v2.name)
            target = vim_obj(si, "host", hosts_by_ref[new_ref].name)
            wait_task(vm.RelocateVM_Task(spec=vim.vm.RelocateSpec(host=target)))

        await asyncio.to_thread(vmotion)
        await coll.cycle()
        assert await runs_on(rt, v2.device_id) == hosts_by_ref[new_ref].device_id

        # 3. host maintenance mode → one follow window covering the host and the VM on it
        host = hosts_by_ref[new_ref]

        def maintenance(enter: bool) -> None:
            h = vim_obj(si, "host", host.name)
            wait_task(
                h.EnterMaintenanceMode_Task(timeout=0)
                if enter
                else h.ExitMaintenanceMode_Task(timeout=0)
            )

        # vcsim sets runtime.inMaintenanceMode without a property-collector notification (an
        # incremental WaitForUpdatesEx never reports it; tests/sim/vcsim/README.md): from here
        # each cycle (+4000 s) is past the shortest resync interval, i.e. a full read
        r = await admin.put("/api/settings", json={"infra_vsphere_resync_interval_s": 3600})
        assert r.status_code == 200, r.text
        await coll.c.load_settings()
        await asyncio.to_thread(maintenance, True)
        await coll.cycle()
        wins = await q(
            rt,
            "SELECT id, device_id, infra_follow, ends_at FROM maintenance_windows WHERE "
            "infra_follow IS NOT NULL",
        )
        assert (
            len(wins) == 1
            and wins[0].device_id == host.device_id
            and wins[0].infra_follow == "host"
        ), wins
        for d in (host.device_id, v2.device_id):
            r = await admin.get(f"/api/devices/{d}")
            assert r.json()["in_maintenance"] is True, (d, r.json().get("in_maintenance"))
        r = await admin.get(f"/api/maintenance-windows/{wins[0].id}")
        assert r.json().get("infra_follow") == "host"
        await asyncio.to_thread(maintenance, False)
        await coll.cycle()
        end = (
            await q(
                rt,
                "SELECT ends_at <= now() AS over FROM maintenance_windows WHERE id = :w",
                w=wins[0].id,
            )
        )[0]
        assert end.over, "the follow window ends when the host leaves maintenance mode"
        r = await admin.get(f"/api/devices/{v2.device_id}")
        assert r.json()["in_maintenance"] is False
    finally:
        from pyVim.connect import Disconnect

        await asyncio.to_thread(Disconnect, si)
        await coll.end()


async def test_part_b_privilege_block_accept_withdraw(
    rt: Runtime, virt: httpx.AsyncClient, vcsim_factory: Callable[..., Any]
) -> None:
    admin = virt
    vc = vcsim_factory(version="8.0.3", shim="read_only")
    coll = Lab(rt)
    await coll.start()
    try:
        lab = await setup_through_promote(rt, admin, vc, coll)
        b, dev = lab["binding"], lab["vc_device"]

        async def source() -> Any:
            return (
                await q(
                    rt,
                    "SELECT privilege_state, privileges_digest, privileges_excess, "
                    "risk_accepted_digest FROM infra_vsphere_sources WHERE binding_id = :b",
                    b=b,
                )
            )[0]

        async def state() -> str:
            return (
                await q(
                    rt,
                    "SELECT state FROM infra_collection_state WHERE device_id = :d AND source = "
                    "'vsphere'",
                    d=dev,
                )
            )[0].state

        # the account gains privileges (shim `excess`): a check finds them and blocks
        vc.shim_set_profile("excess")
        r = await admin.post(f"/api/infra/vsphere/{b}/privileges/check")
        assert r.status_code == 200, r.text
        s = await source()
        assert s.privilege_state == "excess" and s.privileges_digest, s
        ids = sorted(e["privilege"] for e in s.privileges_excess)
        assert ids == [
            "Authorization.ModifyPermissions",
            "Host.Config.Maintenance",
            "VirtualMachine.Interact.PowerOff",
            "VirtualMachine.Interact.PowerOn",
        ], ids
        await coll.cycle()
        assert await state() == "blocked"
        # blocked: nothing beyond login / the check / logout reaches vCenter
        vc.shim_clear_calls()
        await coll.cycle()
        sent = {c["method"] for c in vc.shim_calls()} - {"GET /sdk/vimServiceVersions.xml"}
        allowed = {
            "RetrieveServiceContent",
            "Login",
            "Logout",
            "HasPrivilegeOnEntities",
            "Fetch",
            "RetrievePropertiesEx",
            "CreateContainerView",
            "DestroyView",
            "RetrieveProperties",
        }
        assert sent <= allowed, sent - allowed
        assert "WaitForUpdatesEx" not in sent
        # accept: a stale digest 409, the right one collects at once
        r = await admin.post(
            f"/api/infra/vsphere/{b}/privileges/accept",
            json={"digest": "0" * 64, "confirm": "accept_risk"},
        )
        assert r.status_code == 409 and r.json()["error"]["code"] == "privileges_changed", r.text
        r = await admin.post(
            f"/api/infra/vsphere/{b}/privileges/accept",
            json={"digest": s.privileges_digest, "confirm": "accept_risk"},
        )
        assert r.status_code == 200, r.text
        vc.shim_clear_calls()
        await coll.cycle(2)  # the check-only job, then the collection
        assert await state() == "ok"
        assert "WaitForUpdatesEx" in {c["method"] for c in vc.shim_calls()}
        r = await admin.get(f"/api/devices/{dev}")
        assert "excess_privileges_accepted" in (r.json().get("infra_warnings") or []), r.json().get(
            "infra_warnings"
        )
        # a different (larger) set later blocks again
        vc.shim_set_profile("excess_plus")
        r = await admin.post(f"/api/infra/vsphere/{b}/privileges/check")
        assert r.status_code == 200, r.text
        await coll.cycle()
        assert await state() == "blocked"
        # withdraw: blocked at once; back to read-only: collects, no mark
        s2 = await source()
        r = await admin.post(
            f"/api/infra/vsphere/{b}/privileges/accept",
            json={"digest": s2.privileges_digest, "confirm": "accept_risk"},
        )
        assert r.status_code == 200, r.text
        r = await admin.delete(f"/api/infra/vsphere/{b}/privileges/accept")
        assert r.status_code == 200, r.text
        assert await state() == "blocked"
        vc.shim_set_profile("read_only")
        r = await admin.post(f"/api/infra/vsphere/{b}/privileges/check")
        assert r.status_code == 200, r.text
        await coll.cycle()
        assert (await source()).privilege_state == "read_only"
        assert await state() == "ok"
        r = await admin.get(f"/api/devices/{dev}")
        assert not r.json().get("infra_warnings"), r.json().get("infra_warnings")
        audit = [
            r.action
            for r in await q(
                rt, "SELECT action FROM audit_log WHERE action LIKE 'infra_vsphere.%' ORDER BY id"
            )
        ]
        assert (
            audit.count("infra_vsphere.risk_accept") == 2 and "infra_vsphere.risk_withdraw" in audit
        ), audit
    finally:
        await coll.end()
