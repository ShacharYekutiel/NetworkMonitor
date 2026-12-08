"""[infra-S1] S1-03: the inventory mirror (architecture § IT.6.4) — pure apply / diff / merge,
derived attributes, and against vcsim: the first delta is full with every object, power-off /
vMotion / rename / destroy each give one incremental delta with exactly what changed,
`InvalidCollectorVersion` → full, the object cap, truncated update sets (800 VMs), and an
`objects` query served from the mirror with no remote call."""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.collector.interface import (
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    InventoryChange,
    InventoryDelta,
    InventoryObject,
    PowerOff,
    ResolvedQuery,
    to_dict,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.kinds import vsphere as vkind
from netmon.infra.vsphere import attrs, mirror, session

# ------------------------------------------------------------------ pure: the mirror


class _Ref:
    def __init__(self, moid: str) -> None:
        self._moId = moid


def _enter(ref: str, wsdl: str, **props: Any) -> mirror.Entry:
    return mirror.Entry(
        "enter", ref, wsdl, [(k.replace("__", "."), "assign", v) for k, v in props.items()]
    )


def _base() -> list[mirror.Entry]:
    return [
        _enter("datacenter-2", "Datacenter", name="DC0", parent=_Ref("group-d1")),
        _enter("group-v3", "Folder", name="vm", parent=_Ref("datacenter-2")),
        _enter("group-v9", "Folder", name="Prod", parent=_Ref("group-v3")),
        _enter("group-v10", "Folder", name="Web", parent=_Ref("group-v9")),
        _enter("domain-c7", "ClusterComputeResource", name="C1", parent=_Ref("group-h4")),
        _enter("host-1", "HostSystem", name="10.0.0.1", parent=_Ref("domain-c7")),
        _enter("host-2", "HostSystem", name="esx2", parent=_Ref("domain-c7")),
        _enter(
            "vm-1",
            "VirtualMachine",
            name="web-01",
            parent=_Ref("group-v10"),
            runtime__powerState="poweredOn",
            runtime__host=_Ref("host-1"),
            config__instanceUuid="5003-a",
        ),
        _enter(
            "vm-2",
            "VirtualMachine",
            name="db-01",
            parent=_Ref("group-v3"),
            runtime__powerState="poweredOn",
            runtime__host=_Ref("host-1"),
        ),
    ]


def _full() -> tuple[mirror.Mirror, InventoryDelta]:
    m = mirror.Mirror()
    t, left = m.apply(_base())
    return m, m.delta(True, t, left)


def test_full_delta_and_derived_attributes() -> None:
    m, d = _full()
    assert d.full and len(d.added) == 9 and d.removed == [] and d.changed == []
    assert d.counts == {"datacenter": 1, "folder": 3, "cluster": 1, "host": 2, "vm": 2}
    by = {o.ref: o for o in d.added}
    vm1 = by["vm-1"]
    assert (vm1.type, vm1.name, vm1.parent_ref, vm1.uuid) == ("vm", "web-01", "group-v10", "5003-a")
    assert vm1.attributes["power"] == "on" and vm1.attributes["host_ref"] == "host-1"
    assert vm1.attributes["cluster_ref"] == "domain-c7"
    assert vm1.attributes["folder_path"] == "/Prod/Web"
    assert by["vm-2"].attributes["folder_path"] == "/"
    assert by["vm-1"].attributes["snapshot_count"] == 0
    assert by["host-1"].attributes["vm_count"] == 2 and by["host-2"].attributes["vm_count"] == 0
    assert by["host-1"].attributes["mgmt_ip"] == "10.0.0.1"  # the name is an address
    assert by["host-2"].attributes["mgmt_ip"] is None
    assert by["host-1"].attributes["cluster_ref"] == "domain-c7"


def test_incremental_delta_has_exactly_the_changes() -> None:
    m, _ = _full()
    # power-off
    t, left = m.apply(
        [
            mirror.Entry(
                "modify", "vm-1", "VirtualMachine", [("runtime.powerState", "assign", "poweredOff")]
            )
        ]
    )
    d = m.delta(False, t, left)
    assert not d.full and d.added == [] and d.removed == []
    assert d.changed == [InventoryChange("vm-1", {"power": "off"})]
    # vMotion: the VM's host, both hosts' vm_count
    t, left = m.apply(
        [
            mirror.Entry(
                "modify", "vm-1", "VirtualMachine", [("runtime.host", "assign", _Ref("host-2"))]
            )
        ]
    )
    d = m.delta(False, t, left)
    assert {c.ref: c.attrs for c in d.changed} == {
        "vm-1": {"host_ref": "host-2"},
        "host-1": {"vm_count": 1},
        "host-2": {"vm_count": 1},
    }
    # rename
    t, left = m.apply(
        [mirror.Entry("modify", "vm-1", "VirtualMachine", [("name", "assign", "web-02")])]
    )
    d = m.delta(False, t, left)
    assert d.changed == [InventoryChange("vm-1", {}, name="web-02")]
    # a folder rename changes the folder path of the VMs below it
    t, left = m.apply(
        [mirror.Entry("modify", "group-v9", "Folder", [("name", "assign", "Production")])]
    )
    d = m.delta(False, t, left)
    assert {c.ref: (c.attrs, c.name) for c in d.changed} == {
        "group-v9": ({}, "Production"),
        "vm-1": ({"folder_path": "/Production/Web"}, None),
    }
    # destroy
    t, left = m.apply([mirror.Entry("leave", "vm-1", "VirtualMachine")])
    d = m.delta(False, t, left)
    assert d.removed == ["vm-1"] and d.changed == [InventoryChange("host-2", {"vm_count": 0})]
    assert d.counts["vm"] == 1
    # a new VM
    t, left = m.apply(
        [
            _enter(
                "vm-3",
                "VirtualMachine",
                name="new",
                parent=_Ref("group-v3"),
                runtime__host=_Ref("host-2"),
            )
        ]
    )
    d = m.delta(False, t, left)
    assert [o.ref for o in d.added] == ["vm-3"]
    assert d.changed == [InventoryChange("host-2", {"vm_count": 1})]
    # nothing changed: the same values again
    t, left = m.apply(
        [mirror.Entry("modify", "vm-3", "VirtualMachine", [("name", "assign", "new")])]
    )
    assert m.delta(False, t, left).changed == []


def test_apply_ignores_denied_and_list_element_paths() -> None:
    m, _ = _full()
    t, left = m.apply(
        [
            mirror.Entry(
                "modify",
                "vm-1",
                "VirtualMachine",
                [
                    ("config.extraConfig", "assign", "secret"),
                    ('guest.net["4000"]', "add", object()),
                ],
            )
        ]
    )
    assert "config.extraConfig" not in m.objects["vm-1"].props
    assert m.partial  # a list element change: the next update re-reads in full
    m.reset()
    assert m.objects == {} and m.flat == {} and not m.partial


def test_rows_from_the_mirror() -> None:
    m, _ = _full()
    rows, truncated = m.rows(
        "VirtualMachine", {"power": "runtime.powerState"}, None, None, 10, 1024
    )
    assert not truncated
    assert rows == [
        {"moref": "vm-1", "name": "web-01", "parent": "group-v10", "power": "poweredOn"},
        {"moref": "vm-2", "name": "db-01", "parent": "group-v3", "power": "poweredOn"},
    ]
    rows, truncated = m.rows("VirtualMachine", {"power": "runtime.powerState"}, None, None, 1, 1024)
    assert truncated and len(rows) == 1
    rows, _ = m.rows("VirtualMachine", {"x": "config.extraConfig"}, None, None, 10, 1024)
    assert rows[0]["x"] is None  # a denied path is never read
    m.objects["host-1"].props["runtime.healthSystemRuntime.systemHealthInfo.numericSensorInfo"] = [
        {"name": "Fan 1", "currentReading": 4200},
        {"name": "Temp", "currentReading": 41},
    ]
    rows, _ = m.rows(
        "HostSystem",
        {},
        "runtime.healthSystemRuntime.systemHealthInfo.numericSensorInfo",
        {"sensor": "name", "reading": "currentReading"},
        10,
        1024,
        only="host-1",
    )
    assert rows == [
        {
            "moref": "host-1",
            "name": "10.0.0.1",
            "parent": "domain-c7",
            "sensor": "Fan 1",
            "reading": 4200,
        },
        {
            "moref": "host-1",
            "name": "10.0.0.1",
            "parent": "domain-c7",
            "sensor": "Temp",
            "reading": 41,
        },
    ]


def test_merge_keeps_every_change() -> None:
    o = InventoryObject("vm-1", "vm", "a", "f", None, {"power": "on"})
    p = InventoryDelta(
        full=False,
        added=[o],
        changed=[InventoryChange("vm-2", {"power": "off"})],
        removed=["vm-9"],
        counts={"vm": 2},
    )
    n = InventoryDelta(
        full=False,
        changed=[
            InventoryChange("vm-1", {"power": "off"}, name="b"),
            InventoryChange("vm-2", {"host_ref": "h"}),
        ],
        removed=["vm-2"],
        poweroff={"vm-1": PowerOff("user", "ops")},
        counts={"vm": 1},
        tags_available=True,
    )
    m = mirror.merge(p, n)
    assert m.added == [InventoryObject("vm-1", "vm", "b", "f", None, {"power": "off"})]
    assert m.changed == [] and m.removed == ["vm-2", "vm-9"]
    assert m.poweroff == {"vm-1": PowerOff("user", "ops")} and m.counts == {"vm": 1}
    assert m.tags_available is True
    full = InventoryDelta(full=True, added=[o], counts={"vm": 1})
    assert mirror.merge(p, full).full and mirror.merge(p, full).added == [o]
    assert mirror.merge(None, n) is n
    # an added object removed again before the writer saw it: nothing
    gone = mirror.merge(
        InventoryDelta(full=False, added=[o]), InventoryDelta(full=False, removed=["vm-1"])
    )
    assert gone.added == [] and gone.removed == []


def test_inventory_paths() -> None:
    p = mirror.INVENTORY_PATHS
    assert p["VirtualMachine"][:3] == ("name", "parent", "triggeredAlarmState")
    assert "runtime.powerState" in p["VirtualMachine"] and "snapshot" in p["VirtualMachine"]
    assert "configurationEx.dasConfig.enabled" in p["ClusterComputeResource"]  # logical path
    assert not any(x.startswith("configurationEx") for x in p["ComputeResource"])
    # what the collector asks for: the declared root (a real vCenter refuses the subtype path)
    pv = pytest.importorskip("pyVmomi")
    sp = mirror.spec_paths(pv, p)
    assert "configurationEx" in sp["ClusterComputeResource"]
    assert not any(x.startswith("configurationEx.") for x in sp["ClusterComputeResource"])
    u = mirror.path_union({"HostSystem": ["summary.hardware.model", "config.extraConfig"]})
    assert "summary.hardware.model" in u["HostSystem"]
    assert "config.extraConfig" not in u["HostSystem"]  # never requested


def test_snapshot_and_disk_derived() -> None:
    t1 = datetime(2026, 11, 1, tzinfo=UTC)
    t2 = datetime(2026, 10, 1, tzinfo=UTC)
    snap = {"rootSnapshotList": [{"createTime": t1, "childSnapshotList": [{"createTime": t2}]}]}
    d = attrs.own_derived(
        "vm",
        {
            "snapshot": snap,
            "guest.disk": [{"capacity": 100, "freeSpace": 10}, {"capacity": 200, "freeSpace": 150}],
        },
    )
    assert d == {
        "snapshot_count": 2,
        "snapshot_oldest": "2026-10-01T00:00:00Z",
        "guest_disk_max_pct": 90.0,
    }
    assert attrs.own_derived("vm", {})["guest_disk_max_pct"] is None
    assert attrs.flatten([]) is None


# ------------------------------------------------------------------ vcsim
def _secret(vc: Any) -> dict[str, Any]:
    return {
        "username": vc.username,
        "password": vc.password,
        "port": int(vc.port),
        "ca_pem": Path(vc.ca_file).read_text(encoding="ascii"),
    }


async def _open(vc: Any) -> session.VsphereSession:
    s = session.VsphereSession()
    await s.open(DeviceRef(1, "vc", vc.host), _secret(vc))
    return s


NOW = ExecCtx(vsphere_update_interval_s=0)  # every refresh is due


def _task(s: session.VsphereSession, make: Any) -> Any:
    """Run a vSphere task with the session's stub and wait for it (test-only actions)."""

    def run(content: Any) -> str:
        t = make(s._pv.vim, content)  # noqa: SLF001
        for _ in range(400):
            if t.info.state in ("success", "error"):
                return str(t.info.state)
            time.sleep(0.05)
        return "timeout"

    return s.call(run, timeout=30)


def _vm(vim: Any, content: Any, ref: str) -> Any:
    return vim.VirtualMachine(ref, content.rootFolder._stub)  # noqa: SLF001


@pytest.mark.vcsim
async def test_vcsim_full_then_incremental_deltas(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    s = await _open(vc)
    await s.refresh_inventory(NOW)
    d = s.take_inventory()
    assert d is not None and d.full
    assert d.counts == {
        "cluster": 2,
        "folder": 4,
        "host": 4,
        "resource_pool": 2,
        "datacenter": 1,
        "vm": 4,
        "datastore": 1,
    }
    assert len(d.added) == sum(d.counts.values())
    vms = {o.ref: o for o in d.added if o.type == "vm"}
    hosts = {o.ref: o for o in d.added if o.type == "host"}
    vm = next(r for r, o in vms.items() if o.attributes["cluster_ref"])  # a VM in the cluster
    src = vms[vm].attributes["host_ref"]
    dst = next(h for h, o in hosts.items() if o.attributes["cluster_ref"] and h != src)
    # nothing changed: no delta
    await s.refresh_inventory(NOW)
    assert s.take_inventory() is None

    assert await _task(s, lambda vim, c: _vm(vim, c, vm).PowerOffVM_Task()) == "success"
    await s.refresh_inventory(NOW)
    d = s.take_inventory()
    assert d is not None and not d.full
    assert [(c.ref, c.attrs) for c in d.changed] == [(vm, {"power": "off"})]

    def migrate(vim: Any, c: Any) -> Any:
        spec = vim.vm.RelocateSpec(host=vim.HostSystem(dst, c.rootFolder._stub))  # noqa: SLF001
        return _vm(vim, c, vm).RelocateVM_Task(spec)

    assert await _task(s, migrate) == "success"
    await s.refresh_inventory(NOW)
    d = s.take_inventory()
    assert d is not None
    changed = {c.ref: c.attrs for c in d.changed}
    assert changed[vm] == {"host_ref": dst}
    assert changed[src] == {"vm_count": hosts[src].attributes["vm_count"] - 1}
    assert changed[dst] == {"vm_count": hosts[dst].attributes["vm_count"] + 1}
    assert set(changed) == {vm, src, dst}

    assert await _task(s, lambda vim, c: _vm(vim, c, vm).Rename_Task("renamed-vm")) == "success"
    await s.refresh_inventory(NOW)
    d = s.take_inventory()
    assert d is not None and d.changed == [InventoryChange(vm, {}, name="renamed-vm")]

    assert await _task(s, lambda vim, c: _vm(vim, c, vm).Destroy_Task()) == "success"
    await s.refresh_inventory(NOW)
    d = s.take_inventory()
    assert d is not None and d.removed == [vm]
    assert {c.ref: c.attrs for c in d.changed} == {
        dst: {"vm_count": hosts[dst].attributes["vm_count"]}
    }
    assert d.counts["vm"] == 3
    await s.close()


@pytest.mark.vcsim
async def test_vcsim_invalid_collector_version_reads_in_full(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    s = await _open(vc)
    await s.refresh_inventory(NOW)
    s.take_inventory()
    real = s.waiter.pc
    pv = s._pv  # noqa: SLF001

    class Stale:
        def WaitForUpdatesEx(self, *_a: Any) -> Any:  # noqa: N802 - pyVmomi's name
            raise pv.vmodl.query.InvalidCollectorVersion()

        def DestroyPropertyCollector(self) -> None:  # noqa: N802
            real.DestroyPropertyCollector()

    s.waiter.pc = Stale()
    await s.refresh_inventory(NOW)
    d = s.take_inventory()
    assert d is not None and d.full and d.counts["vm"] == 4
    assert s.waiter.pc is not None and not isinstance(s.waiter.pc, Stale)
    await s.close()


@pytest.mark.vcsim
async def test_vcsim_object_cap(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    s = await _open(vc)
    small = ExecCtx(vsphere_update_interval_s=0, vsphere_inventory_max_objects=5)
    with pytest.raises(mirror.InventoryTooLarge) as e:
        await s.refresh_inventory(small)
    assert re.fullmatch(
        r"inventory too large \(\d+ objects; setting infra_vsphere_inventory_max_objects = 5\)",
        str(e.value),
    )
    assert s.take_inventory() is None and s.mirror.objects == {} and not s.waiter.built
    # a query of that job fails with the message; nothing was half-applied
    q = ResolvedQuery(1, "about", "vsphere", {"mode": "about"})
    r = await vkind.execute(s, q, small)
    assert r.status == "error" and "inventory too large" in (r.message or "")
    await s.refresh_inventory(NOW)  # back under the cap: a full read
    d = s.take_inventory()
    assert d is not None and d.full and d.counts["vm"] == 4
    await s.close()


@pytest.mark.vcsim
async def test_vcsim_objects_query_from_the_mirror(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    secret = _secret(vc)

    async def open_credential(_h: CredentialHandle) -> dict[str, Any]:
        return secret

    queries = [
        ResolvedQuery(
            1,
            f"q{i}",
            "vsphere",
            vkind.validate_fields(
                {
                    "mode": "objects",
                    "type": ["HostSystem", "Datastore", "ClusterComputeResource"][i % 3],
                    "fields": {"overall": "overallStatus", "model": "summary.hardware.model"}
                    if i % 3 == 0
                    else {"overall": "overallStatus"},
                },
                "q",
            ).fields,
        )
        for i in range(30)
    ]
    job = CollectJob(
        job_id="j",
        source="vsphere",
        device=DeviceRef(1, "vc", vc.host),
        binding_ids=[1],
        queries=queries,
        credential=CredentialHandle("vsphere", "node:1"),
        deadline_s=120,
    )
    pool = SessionPool()
    res = await pool.run_job(job, ExecCtx(), open_credential)
    assert res.outcome == "ok", [(r.query_id, r.message) for r in res.results if r.status != "ok"]
    assert res.inventory is not None and res.inventory.full
    json.dumps(to_dict(res))  # the result stays plain data
    hosts = res.results[0].rows
    assert len(hosts) == 4 and {"moref", "name", "parent", "overall", "model"} <= set(hosts[0])
    assert all(r["overall"] == "green" for r in hosts)
    sess = pool._slots[(1, "vsphere")].sessions[0]  # noqa: SLF001
    calls = sess.calls
    # the next job within the update interval: 30 queries, no remote call, no delta
    res = await pool.run_job(job, ExecCtx(), open_credential)
    assert res.outcome == "ok" and res.inventory is None
    assert sess.calls == calls
    await pool.close()


@pytest.mark.vcsim
async def test_vcsim_800_vms_truncated_updates(vcsim_factory: Any) -> None:
    vc = vcsim_factory(args=["-vm", "800", "-host", "20", "-standalone-host", "0"])
    s = await _open(vc)
    await s.refresh_inventory(ExecCtx(vsphere_update_interval_s=0), timeout=300)
    d = s.take_inventory()
    assert d is not None and d.full
    assert d.counts["vm"] == 800 and d.counts["host"] == 20
    assert len(d.added) == sum(d.counts.values())
    assert s.waiter.calls > 1  # truncated update sets, continued
    vm = next(o.ref for o in d.added if o.type == "vm")
    assert await _task(s, lambda vim, c: _vm(vim, c, vm).PowerOffVM_Task()) == "success"
    before = s.waiter.calls
    await s.refresh_inventory(NOW, timeout=120)
    d = s.take_inventory()
    assert d is not None and [(c.ref, c.attrs) for c in d.changed] == [(vm, {"power": "off"})]
    assert s.waiter.calls == before + 1
    await s.close()


# ------------------------------------------------------------------ the session-error signal
class _FakeUpdate:
    def __init__(self, objs: list[Any], version: str = "1") -> None:
        self.filterSet = [type("F", (), {"objectSet": objs})()]  # noqa: N815 - pyVmomi's names
        self.version = version
        self.truncated = False


class _Obj:
    def __init__(self, ref: str, wsdl: str, changes: list[Any], missing: list[Any]) -> None:
        self.kind = "enter"
        self.obj = type("O", (), {"_moId": ref, "_wsdlName": wsdl})()
        self.changeSet = changes  # noqa: N815
        self.missingSet = missing  # noqa: N815


class _PV:
    class vmodl:  # noqa: N801 - mimics pyVmomi
        class query:  # noqa: N801
            class InvalidCollectorVersion(Exception):  # noqa: N818
                pass

            class PropertyCollector:
                @staticmethod
                def WaitOptions(**_kw: Any) -> None:  # noqa: N802
                    return None


def test_property_fault_marks_the_delta_partial() -> None:
    fault = type("NoPermission", (), {"_wsdlName": "NoPermission"})()
    change = type("C", (), {"name": "name", "op": "assign", "val": "esx1"})()
    missing = type("M", (), {"path": "runtime.powerState", "fault": fault})()
    updates = [_FakeUpdate([_Obj("host-1", "HostSystem", [change], [missing])]), None]

    class PC:
        def WaitForUpdatesEx(self, *_a: Any) -> Any:  # noqa: N802
            return updates.pop(0)

    w, m = mirror.Waiter(), mirror.Mirror()
    paths = mirror.path_union({})
    w.pc, w.paths = PC(), dict(paths)
    d = mirror.refresh(None, _PV, w, m, paths, False, 100)
    assert d is not None and d.partial
    assert d.partial_reason == "property faults: host-1 runtime.powerState: NoPermission"
    back = InventoryDelta.from_dict(json.loads(json.dumps(to_dict(d))))
    assert back == d
    # nothing new: no delta at all
    assert mirror.refresh(None, _PV, w, m, paths, False, 100) is None


def test_partial_survives_merge() -> None:
    a = mirror.mark_partial(InventoryDelta(full=False, removed=["vm-1"]), "re-login")
    b = InventoryDelta(full=False, removed=["vm-2"])
    m = mirror.merge(a, b)
    assert m.partial and m.partial_reason == "re-login" and m.removed == ["vm-1", "vm-2"]
    assert not mirror.merge(b, b).partial
    full = InventoryDelta(full=True)
    assert not mirror.merge(a, full).partial  # a full re-read replaces what came before
    assert mirror.merge(a, mirror.mark_partial(full, "faults")).partial_reason == "faults"
    assert InventoryDelta.from_dict({"full": True}).partial is False


@pytest.mark.vcsim
async def test_vcsim_relogin_mid_read_is_a_partial_full_read(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    s = await _open(vc)
    await s.refresh_inventory(NOW)
    first = s.take_inventory()
    assert first is not None and first.full and not first.partial
    await s._run(session.client.logout, s.content)  # noqa: SLF001 - the server forgets us
    await s.refresh_inventory(NOW)
    d = s.take_inventory()
    assert s.relogins == 1
    assert d is not None and d.full and d.partial
    assert d.partial_reason == "re-login during the inventory read"
    assert d.counts == first.counts
    await s.refresh_inventory(NOW)
    assert s.take_inventory() is None  # back to quiet incremental reads
    await s.close()
