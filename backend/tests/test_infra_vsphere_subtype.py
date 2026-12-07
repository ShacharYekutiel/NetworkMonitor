"""Owner's round on vCenter 7.0.3 (build 24322018): a real PropertyCollector refuses a property
path that goes into a **subtype** of the declared type (`configurationEx.dasConfig.enabled`,
`info.nas.remoteHost`), which vcsim accepts. The collector asks for the declared root
(`configurationEx`, `info`) and resolves the rest client-side (`schema.collector_path`).

- the path checker: every vSphere property path the product asks for (templates, the attribute
  table, the mirror's extra / common paths, alarms, privileges) is valid as declared once mapped
  by `collector_path`, and still resolves client-side;
- a strict collector in front of vcsim (`tests/vsphere_strict.py`) refusing what a real server
  refuses: the `vmware_vcenter` queries give the same rows as against plain vcsim;
- a bad path stays isolated: it is reported on its own query, the others keep their rows."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from netmon.infra.collector.interface import (
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    ResolvedQuery,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.kinds import vsphere as vkind
from netmon.infra.vsphere import attrs, mirror, schema
from tests.vsphere_strict import strict_collector

pv = pytest.importorskip("pyVmomi")

LIB = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library" / "vmware"
TEMPLATES = ("vmware_vcenter", "vmware_esxi_host")

# the paths a real vCenter refused as the product used to ask for them (the audit's result)
SUBTYPE_PATHS = {
    ("ClusterComputeResource", "configurationEx.dasConfig.enabled"): "configurationEx",
    ("ClusterComputeResource", "configurationEx.drsConfig.enabled"): "configurationEx",
    ("ClusterComputeResource", "configurationEx.dasConfig.admissionControlEnabled"): (
        "configurationEx"
    ),
    ("Datastore", "info.nas.remoteHost"): "info",
    ("Datastore", "info.nas.remotePath"): "info",
    ("Datastore", "info.vmfs.extent.diskName"): "info",
}


def _template_queries(name: str) -> list[dict[str, Any]]:
    data = yaml.safe_load((LIB / f"{name}.yaml").read_text(encoding="utf-8"))
    out = []
    for q in data["queries"]:
        for v in q["variants"]:
            if v.get("kind") == "vsphere":
                f = {k: x for k, x in v.items() if k not in ("when", "verified", "kind")}
                out.append({"id": q["id"], **vkind.validate_fields(f, "q").fields})
    return out


def _wsdl_of(obj_type: str) -> list[str]:
    return [w for w, t in attrs.OBJECT_TYPES.items() if t == obj_type]


def every_path() -> list[tuple[str, str, str]]:
    """(where, managed-object type, logical path) of every path the product asks for."""
    out: list[tuple[str, str, str]] = []
    for name in TEMPLATES:
        for q in _template_queries(name):
            if q["mode"] != "objects":
                continue
            for p in q["fields"].values():
                out.append((f"{name}:{q['id']}", q["type"], p))
            if q.get("list"):
                out.append((f"{name}:{q['id']}:list", q["type"], q["list"]))
                for p in (q.get("item_fields") or {}).values():
                    out.append((f"{name}:{q['id']}:item", q["type"], f"{q['list']}.{p}"))
    for t, table in attrs.ATTRIBUTES.items():
        for key, paths in table.items():
            for p in paths:
                for w in _wsdl_of(t):
                    if w == "ComputeResource" and p.startswith("configurationEx"):
                        continue  # never asked for a standalone host's (mirror._COMPUTE_PATHS)
                    out.append((f"attrs:{t}.{key}", w, p.replace("[]", "")))
    for t, paths in attrs.EXTRA_PATHS.items():
        for p in paths:
            for w in _wsdl_of(t):
                out.append((f"attrs.EXTRA_PATHS:{t}", w, p))
    for w, paths in mirror.INVENTORY_PATHS.items():
        for p in paths:
            out.append(("mirror.INVENTORY_PATHS", w, p))
    # the item paths the mirror reads below a requested list (attrs._mgmt_ip)
    out.append(("attrs._mgmt_ip", "HostSystem", "config.network.vnic.spec.ip.ipAddress"))
    out.append(("attrs._snapshots", "VirtualMachine", "snapshot.rootSnapshotList.createTime"))
    out.append(("attrs._disk_max_pct", "VirtualMachine", "guest.disk.capacity"))
    out.append(("attrs._disk_max_pct", "VirtualMachine", "guest.disk.freeSpace"))
    out.append(("alarms.fetch_definitions", "Alarm", "info.name"))
    out.append(("alarms.fetch_definitions", "Alarm", "info.systemName"))
    out.append(("privileges", "Folder", "name"))
    return out


def test_path_checker_flags_a_subtype_segment() -> None:
    w = schema.walk(pv, "ClusterComputeResource", "configurationEx.dasConfig.enabled")
    assert (w.valid, w.stop) == ("configurationEx", "subtype")
    assert schema.walk(pv, "Datastore", "info.nas.remoteHost").stop == "subtype"
    assert schema.walk(pv, "VirtualMachine", "guest.net.ipAddress").stop == "array"
    assert schema.walk(pv, "VirtualMachine", "runtime.host.name").stop == "moref"
    assert schema.walk(pv, "Datastore", "info.bogus").stop == "unknown"
    assert schema.walk(pv, "HostSystem", "summary.config.product.version").stop is None
    # a typo is never "fixed" by cutting it: the server refuses it and the query reports it
    assert schema.collector_path(pv, "Datastore", "info.bogus") == "info.bogus"
    # never widened to an ancestor of a deny-listed path (`config` holds `config.extraConfig`)
    assert schema.collector_path(pv, "VirtualMachine", "config.hardware.numCPU") == (
        "config.hardware.numCPU"
    )


@pytest.mark.parametrize(("where", "wsdl", "path"), every_path())
def test_every_path_is_valid_as_declared_once_mapped(where: str, wsdl: str, path: str) -> None:
    """The checker over every path: what the collector asks for is valid on a strict server,
    and the logical path still resolves client-side (through subtypes and list elements)."""
    assert schema.resolves(pv, wsdl, path), f"{where}: {wsdl}.{path} does not resolve"
    (asked,) = mirror.spec_paths(pv, {wsdl: [path]})[wsdl]  # what the waiter's spec carries
    w = schema.walk(pv, wsdl, asked)
    assert w.stop is None, f"{where}: {wsdl} asks for {asked} ({w.stop} after {w.valid!r})"
    assert path == asked or path.startswith(asked + ".")


def test_the_audit_found_exactly_the_subtype_paths() -> None:
    """Which logical paths are not valid as written (the ones a real vCenter refused), and
    the root each one is asked through; list paths going on into elements are read through
    the list property (`guest.net`), which the collector always asked for as such."""
    cut = {}
    for _where, wsdl, path in every_path():
        w = schema.walk(pv, wsdl, path)
        if w.stop == "subtype":
            cut[(wsdl, path)] = schema.collector_path(pv, wsdl, path)
        else:
            assert w.stop in (None, "array"), (wsdl, path, w)
    assert cut == SUBTYPE_PATHS


def test_spec_paths_of_the_inventory() -> None:
    sp = mirror.spec_paths(pv, mirror.INVENTORY_PATHS)
    assert "configurationEx" in sp["ClusterComputeResource"]
    assert not any(p.startswith("configurationEx.") for p in sp["ClusterComputeResource"])
    assert sp["ClusterComputeResource"]["configurationEx"] == [
        "configurationEx.dasConfig.enabled",
        "configurationEx.drsConfig.enabled",
        "configurationEx.dasConfig.admissionControlEnabled",
    ]


def _rows_both_ways(wsdl: str, fields: dict[str, str], props: dict[str, Any]) -> list[Any]:
    """Rows and attributes of one object whose values come (a) under the old subtype paths,
    as vcsim reported them, (b) under the declared roots, as a real server reports them."""
    m = mirror.Mirror()
    old = {k: v for k, v in props.items() if not k.startswith("__root__")}
    new: dict[str, Any] = {}
    for p, v in old.items():
        root = schema.collector_path(pv, wsdl, p)
        new[root] = v if root == p else props["__root__" + root]
    out = []
    for i, pr in enumerate((old, new)):
        m.reset()
        m.apply([mirror.Entry("enter", f"x-{i}", wsdl, [(k, "assign", v) for k, v in pr.items()])])
        rows, _ = m.rows(wsdl, fields, None, None, 10, 1000)
        t = attrs.OBJECT_TYPES[wsdl]
        out.append(({k: v for k, v in rows[0].items() if k != "moref"}, attrs.attributes(t, pr)))
    return out


def test_nas_vmfs_and_cluster_values_are_the_same_through_the_root() -> None:
    """A real server's datastore `info` is a `NasDatastoreInfo` / `VmfsDatastoreInfo` and a
    cluster's `configurationEx` a `ClusterConfigInfoEx`: read through the root, every field
    and attribute has the value it had under the old subtype paths."""
    vim = pv.vim
    ds_fields = next(q for q in _template_queries("vmware_vcenter") if q["id"] == "datastores")
    cl_fields = next(q for q in _template_queries("vmware_vcenter") if q["id"] == "clusters")
    nas = vim.host.NasDatastoreInfo(
        name="nfs1", url="ds:///nfs1/", freeSpace=1, maxFileSize=1,
        nas=vim.host.NasVolume(remoteHost="10.0.0.5", remotePath="/vol/vm1", name="nfs1",
                               type="NFS", capacity=10),
    )  # fmt: skip
    vmfs = vim.host.VmfsDatastoreInfo(
        name="vmfs1", url="ds:///vmfs1/", freeSpace=1, maxFileSize=1,
        vmfs=vim.host.VmfsVolume(
            name="vmfs1", type="VMFS", capacity=10, blockSizeMb=1, maxBlocks=1, majorVersion=6,
            version="6.82", uuid="u", ssd=False,
            extent=[vim.host.ScsiDisk.Partition(diskName="naa.600a0980aa", partition=1),
                    vim.host.ScsiDisk.Partition(diskName="naa.6000c29bb", partition=1)],
        ),
    )  # fmt: skip
    expected = {
        "nfs": {"nas_host": "10.0.0.5", "nas_path": "/vol/vm1", "naa": None},
        "vmfs": {"nas_host": None, "nas_path": None, "naa": "naa.600a0980aa,naa.6000c29bb"},
    }
    for kind, info in (("nfs", nas), ("vmfs", vmfs)):
        props: dict[str, Any] = {"name": kind, "summary.capacity": 10, "__root__info": info}
        for p in ds_fields["fields"].values():
            if p.startswith("info."):
                props[p] = attrs.read_path({"info": info}, p)
        (row_old, a_old), (row_new, a_new) = _rows_both_ways(
            "Datastore", ds_fields["fields"], props
        )
        assert row_old == row_new and a_old == a_new
        assert {k: row_new[k] for k in expected[kind]} == expected[kind]
    cfg = vim.cluster.ConfigInfoEx(
        dasConfig=vim.cluster.DasConfigInfo(enabled=True, admissionControlEnabled=False),
        drsConfig=vim.cluster.DrsConfigInfo(enabled=True),
    )
    props = {"name": "c1", "summary.numHosts": 3, "__root__configurationEx": cfg}
    for p in cl_fields["fields"].values():
        if p.startswith("configurationEx."):
            props[p] = attrs.read_path({"configurationEx": cfg}, p)
    (row_old, a_old), (row_new, a_new) = _rows_both_ways(
        "ClusterComputeResource", cl_fields["fields"], props
    )
    assert row_old == row_new and a_old == a_new
    assert (row_new["ha"], row_new["drs"], row_new["admission_control"]) == (True, True, False)
    assert (a_new["ha"], a_new["drs"], a_new["admission_control"]) == (True, True, False)


# ------------------------------------------------------------------ vcsim
def _secret(vc: Any) -> dict[str, Any]:
    return {
        "username": vc.username,
        "password": vc.password,
        "port": int(vc.port),
        "ca_pem": Path(vc.ca_file).read_text(encoding="ascii"),
    }


async def _run(vc: Any, queries: list[dict[str, Any]]) -> Any:
    secret = _secret(vc)

    async def open_credential(_h: CredentialHandle) -> dict[str, Any]:
        return secret

    job = CollectJob(
        job_id="j",
        source="vsphere",
        device=DeviceRef(1, "vc", vc.host),
        binding_ids=[1],
        queries=[
            ResolvedQuery(i + 1, q["id"], "vsphere", {k: v for k, v in q.items() if k != "id"})
            for i, q in enumerate(queries)
        ],
        credential=CredentialHandle("vsphere", "node:1"),
        deadline_s=120,
    )
    pool = SessionPool()
    try:
        return await pool.run_job(job, ExecCtx(), open_credential)
    finally:
        await pool.close()


async def _read_old_paths(vc: Any, queries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each object's fields read with the template's paths as the collector used to ask for
    them (`RetrieveContents` against lenient vcsim), flattened as the rows are."""
    from netmon.infra.vsphere import session as vs

    s = vs.VsphereSession()
    await s.open(DeviceRef(1, "vc", vc.host), _secret(vc))
    want = {q["type"]: q["fields"] for q in queries if q["id"] in ("clusters", "datastores")}

    def read(content: Any) -> dict[str, dict[str, Any]]:
        vim, ps = s._pv.vim, s._pv.vmodl.query.PropertyCollector  # noqa: SLF001
        view = content.viewManager.CreateContainerView(
            content.rootFolder, [getattr(vim, w) for w in want], True
        )
        spec = ps.FilterSpec(
            objectSet=[
                ps.ObjectSpec(
                    obj=view,
                    skip=True,
                    selectSet=[ps.TraversalSpec(path="view", type=vim.view.ContainerView)],
                )
            ],
            propSet=[
                ps.PropertySpec(type=getattr(vim, w), pathSet=list(f.values()))
                for w, f in want.items()
            ],
        )
        out: dict[str, dict[str, Any]] = {}
        for oc in content.propertyCollector.RetrieveContents([spec]) or []:
            got = {p.name: p.val for p in oc.propSet or []}
            fields = want[oc.obj._wsdlName]  # noqa: SLF001
            out[oc.obj._moId] = {f: attrs.flatten(got.get(p)) for f, p in fields.items()}  # noqa: SLF001
        view.Destroy()
        return out

    try:
        return await s.call(read)
    finally:
        await s.close()


def _by_query(res: Any, queries: list[dict[str, Any]]) -> dict[str, Any]:
    return {q["id"]: r for q, r in zip(queries, res.results, strict=True)}


def _sorted(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda r: str(r.get("moref")))


@pytest.mark.vcsim
async def test_vcenter_queries_on_a_strict_collector_give_the_same_rows(
    vcsim_factory: Any,
) -> None:
    """The `vmware_vcenter` queries against vcsim, then against vcsim behind the strict
    collector: every query ok, the same rows (keys and values) both ways; clusters and
    datastores have rows; the inventory (hosts, VMs) is complete."""
    vc = vcsim_factory()
    queries = [q for q in _template_queries("vmware_vcenter") if q["mode"] != "about"]
    plain = await _run(vc, queries)
    refused: list[tuple[str, str]] = []
    with strict_collector(refused):
        strict = await _run(vc, queries)
    assert refused == [], refused
    for res in (plain, strict):
        bad = [(r.query_id, r.message) for r in res.results if r.status != "ok"]
        assert bad == [], bad
    p, s = _by_query(plain, queries), _by_query(strict, queries)
    for qid in ("clusters", "hosts", "datastores"):
        assert s[qid].rows, qid
        assert _sorted(s[qid].rows) == _sorted(p[qid].rows), qid
    assert all(r["drs"] is True for r in s["clusters"].rows)
    assert all(r["capacity"] > 0 for r in s["datastores"].rows)
    # the same values as before the fix: the old paths read as such (vcsim accepts them)
    old = await _read_old_paths(vc, queries)
    for qid in ("clusters", "datastores"):
        fields = next(q for q in queries if q["id"] == qid)["fields"]
        for r in s[qid].rows:
            assert {f: r[f] for f in fields} == old[r["moref"]], (qid, r)
    assert strict.inventory is not None and plain.inventory is not None
    assert strict.inventory.counts == plain.inventory.counts
    assert strict.inventory.counts["host"] > 0 and strict.inventory.counts["vm"] > 0
    flat = {o.ref: o.attributes for o in strict.inventory.added}
    want = {o.ref: o.attributes for o in plain.inventory.added}
    assert flat == want


@pytest.mark.vcsim
async def test_esxi_host_queries_on_a_strict_collector(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    queries = [q for q in _template_queries("vmware_esxi_host") if q["mode"] == "objects"]
    refused: list[tuple[str, str]] = []
    with strict_collector(refused):
        res = await _run(vc, queries)
    assert refused == []
    assert [(r.query_id, r.status) for r in res.results if r.status != "ok"] == []


@pytest.mark.vcsim
async def test_a_refused_path_stays_on_its_own_query(vcsim_factory: Any) -> None:
    """A path the strict server refuses (a typo, so not mapped) fails only the query that asked
    for it, with the server's message; the other queries and the inventory keep their data."""
    vc = vcsim_factory()
    queries = [
        {
            "id": "bad",
            **vkind.validate_fields(
                {"mode": "objects", "type": "Datastore", "fields": {"x": "info.noSuchThing"}}, "q"
            ).fields,
        },  # fmt: skip
        *[q for q in _template_queries("vmware_vcenter") if q["id"] in ("clusters", "hosts")],
    ]
    refused: list[tuple[str, str]] = []
    with strict_collector(refused):
        res = await _run(vc, queries)
    r = _by_query(res, queries)
    assert r["bad"].status == "error"
    assert r["bad"].message == "property info.noSuchThing is not valid for Datastore on this server"
    assert r["clusters"].status == "ok" and r["clusters"].rows
    assert r["hosts"].status == "ok" and r["hosts"].rows
    assert res.inventory is not None and res.inventory.counts["vm"] > 0
    assert ("CreateFilter", "info.noSuchThing") in refused


def test_refused_paths_never_exhaust_into_an_empty_inventory() -> None:
    """More refused paths than a fixed retry budget: every one is dropped and the filter is
    still created (it used to stop after 16 tries with no filter: an empty inventory)."""
    bad = [f"summary.bad{i}" for i in range(40)]
    created: list[list[str]] = []

    class Fault(Exception):
        def __init__(self, name: str) -> None:
            super().__init__(name)
            self.name = name

    class PC:
        def CreateFilter(self, spec: Any, partialUpdates: bool) -> None:  # noqa: N802, N803
            for ps in spec.propSet:
                for p in ps.pathSet:
                    if p in bad:
                        raise Fault(p)
            created.append([p for ps in spec.propSet for p in ps.pathSet])

    class NS:
        def __init__(self, **kw: Any) -> None:
            self.__dict__.update(kw)

    class Content:
        class viewManager:  # noqa: N801
            @staticmethod
            def CreateContainerView(*_a: Any) -> Any:  # noqa: N802
                return object()

        class propertyCollector:  # noqa: N801
            @staticmethod
            def CreatePropertyCollector() -> Any:  # noqa: N802
                return PC()

        rootFolder = object()

    class Vim:
        def __getattr__(self, name: str) -> Any:
            return name

        class view:  # noqa: N801
            ContainerView = "ContainerView"

    class Vmodl:
        class query:  # noqa: N801
            InvalidProperty = Fault

            class PropertyCollector:  # noqa: N801
                FilterSpec = ObjectSpec = TraversalSpec = PropertySpec = NS

    class PV:
        vim = Vim()
        vmodl = Vmodl
        VmomiSupport = pv.VmomiSupport

    w = mirror.Waiter()
    paths = {"HostSystem": (*mirror.INVENTORY_PATHS["HostSystem"], *bad)}
    w.build(PV(), Content(), paths)
    assert created and not any(p in bad for p in created[-1])
    assert {p for _w, p in w.refused} == set(bad)
