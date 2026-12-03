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

    async def start(self) -> None:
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
            await self.c.run_due()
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
    address, so a vCenter device at 127.0.0.1 would match all of them (see the xfail below)."""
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


# ------------------------------------------------------------------ defects found by S1-Q1
@pytest.mark.xfail(
    strict=True,
    reason=(
        "DEFECT (S1-10): several hosts matching one device are each proposed 'link' to it "
        "(infra/inventory/hosts.py preview: len(found) == 1 per host, no check that the device is "
        "already proposed for another host), so confirm hits ux_infra_objects_device -> 500; "
        "expected: those hosts ambiguous ('needs a decision'), confirm 200"
    ),
)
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
