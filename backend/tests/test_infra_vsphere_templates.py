"""Owner's round on vCenter 7.0.3: VM templates were counted as VMs (the card said 213 VMs;
vSphere has 205 VMs + 6 templates). A template stays in the inventory (`infra_objects.type`
`vm`, `attributes.template` = `config.template` = true) and is counted and filtered apart:

- `InventoryDelta.counts` / `infra_vsphere_sources.inventory_counts`: `vm` excludes templates,
  `template` counts them (`removed_template` for removed ones, never `removed_vm`);
- `VsphereSource.counts.template`; `VspherePreview.inventory.template`;
- a host's `vm_count` excludes templates (vSphere lists them under "VM Templates");
- `GET /api/infra/objects?type=vm&vm_kind=vm|template|all` (default `vm`), facet `vm_kind`;
- the template's object views of `vm` (Virtual machines, Snapshots) list VMs only;
- conditions and promotion already leave templates out (checked here again)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector.interface import ExecCtx
from netmon.infra.inventory import vsphere_bind as vb
from netmon.infra.vsphere import conditions as cd
from netmon.infra.vsphere import mirror
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.test_infra_objects_api import _get, _lab, _names, _obj, virt  # noqa: F401
from tests.test_infra_vsphere_mirror import _base, _enter, _open, _Ref


# ------------------------------------------------------------------ pure: the mirror
def _with_template() -> tuple[mirror.Mirror, Any]:
    m = mirror.Mirror()
    entries = [
        *_base(),
        _enter(
            "vm-9",
            "VirtualMachine",
            name="tpl-ubuntu",
            parent=_Ref("group-v3"),
            runtime__powerState="poweredOff",
            runtime__host=_Ref("host-1"),
            config__template=True,
        ),
    ]
    t, left = m.apply(entries)
    return m, m.delta(True, t, left)


def test_counts_split_templates_from_vms() -> None:
    m, d = _with_template()
    assert d.counts["vm"] == 2 and d.counts["template"] == 1
    assert m.counts() == d.counts
    tpl = next(o for o in d.added if o.ref == "vm-9")
    assert tpl.type == "vm" and tpl.attributes["template"] is True  # kept in the inventory
    host1 = next(o for o in d.added if o.ref == "host-1")
    assert host1.attributes["vm_count"] == 2  # web-01, db-01; not the template


def test_conditions_and_preview_leave_templates_out() -> None:
    m, d = _with_template()
    tpl = next(o for o in d.added if o.ref == "vm-9")
    assert (
        cd.evaluate(tpl.attributes, {}, cd.DEFAULT_ENABLED, {}, cd.Facts(), datetime.now(UTC)) == {}
    )
    counts = vb.condition_counts({o.ref: o for o in d.added}, datetime.now(UTC))
    assert sum(sum(v.values()) for v in counts.values()) == 0


# ------------------------------------------------------------------ API / views
async def _lab_with_template(rt: Runtime, admin: httpx.AsyncClient) -> dict[str, Any]:
    lab = await _lab(rt, admin)
    a = lab["a"]
    lab["ids"]["tpl-01"] = await _obj(
        rt,
        a,
        "vm-50",
        "vm",
        "tpl-01",
        {"power": "off", "host_ref": "host-11", "folder_path": "/Templates", "template": True},
    )
    return lab


@requires_db
async def test_objects_list_vm_kind_filter_and_facet(
    rt: Runtime,
    virt: httpx.AsyncClient,  # noqa: F811
) -> None:
    lab = await _lab_with_template(rt, virt)
    a = lab["a"]["binding"]
    vms = ["app-01", "db-01", "db-02", "lab-01", "web-01", "Web-02"]
    assert _names(await _get(virt, binding_id=a)) == vms  # default: VMs only
    assert _names(await _get(virt, binding_id=a, vm_kind="vm")) == vms
    assert _names(await _get(virt, binding_id=a, vm_kind="template")) == ["tpl-01"]
    assert _names(await _get(virt, binding_id=a, vm_kind="all")) == sorted(
        [*vms, "tpl-01"], key=str.lower
    )
    p = await _get(virt, binding_id=a, vm_kind="vm", power="off", facets="true")
    assert p["total"] == 1  # db-02; the template is off too but not a VM
    assert p["facets"]["vm_kind"] == {"vm": 1, "template": 1}  # under every other filter
    assert p["facets"]["power"]["off"] == 1
    r = await virt.get("/api/infra/objects", params={"vm_kind": "templates"})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["query", "vm_kind"]
    # another type: the filter does not apply
    r = await virt.get("/api/infra/objects", params={"type": "host", "vm_kind": "template"})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["query", "vm_kind"]


@requires_db
async def test_object_views_of_vms_leave_templates_out(
    rt: Runtime,
    virt: httpx.AsyncClient,  # noqa: F811
) -> None:
    from netmon.infra.views import objects as ob

    lab = await _lab_with_template(rt, virt)

    class Req:
        q = None
        sort = None
        dir = None
        cursor = None
        limit = 100

    view = {
        "id": "vms",
        "objects": "vm",
        "columns": [{"field": "label", "title": {"en": "VM", "he": "VM"}}],
    }
    async with rt.sessionmaker() as s:
        page = await ob.view_page(s, view, [lab["a"]["binding"]], Req(), 1000)
    names = sorted(r["cells"]["label"] for r in _rows(page))
    assert "tpl-01" not in names and len(names) == 6


def _rows(page: Any) -> list[dict[str, Any]]:
    rows = getattr(page, "rows", None)
    if rows is None:
        rows = page["rows"]
    return [r if isinstance(r, dict) else r.__dict__ for r in rows]


@requires_db
async def test_source_counts_templates_apart(rt: Runtime, virt: httpx.AsyncClient) -> None:  # noqa: F811
    from netmon.infra.collector.interface import InventoryDelta
    from netmon.infra.inventory import writer

    lab = await _lab_with_template(rt, virt)
    b = lab["a"]["binding"]
    await _obj(
        rt,
        lab["a"],
        "vm-51",
        "vm",
        "tpl-old",
        {"template": True},
        deleted=datetime(2026, 12, 1, tzinfo=UTC),
    )
    async with rt.sessionmaker() as s:
        await writer._counts(  # noqa: SLF001
            s, b, InventoryDelta(full=True, counts={"vm": 6, "template": 1, "host": 3})
        )
        await s.commit()
        raw = (
            await s.execute(
                text("SELECT inventory_counts FROM infra_vsphere_sources WHERE binding_id = :b"),
                {"b": b},
            )
        ).scalar_one()
    raw = raw if isinstance(raw, dict) else json.loads(raw)
    assert raw["removed_vm"] == 1 and raw["removed_template"] == 1  # old-01; tpl-old
    r = await virt.get(f"/api/infra/vsphere/{b}")
    assert r.status_code == 200, r.text
    c = r.json()["counts"]
    assert (c["vm"], c["template"], c["removed_vm"], c["removed_template"]) == (6, 1, 1, 1)


# ------------------------------------------------------------------ vcsim
@pytest.mark.vcsim
async def test_vcsim_mark_as_template(vcsim_factory: Any) -> None:
    """A VM marked as a template in vCenter (`MarkAsTemplate`): counted as a template, not a
    VM; still in the inventory with `template: true`; no condition; its host's `vm_count`
    drops by one."""
    from tests.test_infra_vsphere_mirror import _task, _vm

    vc = vcsim_factory()
    s = await _open(vc)
    now = ExecCtx(vsphere_update_interval_s=0)
    await s.refresh_inventory(now)
    d = s.take_inventory()
    assert d is not None and d.counts["vm"] == 4 and d.counts.get("template", 0) == 0
    vms = {o.ref: o for o in d.added if o.type == "vm"}
    hosts = {o.ref: o for o in d.added if o.type == "host"}
    ref = sorted(vms)[0]
    host = vms[ref].attributes["host_ref"]
    assert await _task(s, lambda vim, c: _vm(vim, c, ref).PowerOffVM_Task()) in ("success", "error")

    def mark(content: Any) -> None:
        _vm(s._pv.vim, content, ref).MarkAsTemplate()  # noqa: SLF001

    await s.call(mark)
    await s.refresh_inventory(ExecCtx(vsphere_update_interval_s=0, vsphere_resync_interval_s=0))
    d = s.take_inventory()
    assert d is not None
    assert d.counts["vm"] == 3 and d.counts["template"] == 1
    flat = s.mirror.flat
    assert flat[ref].type == "vm" and flat[ref].attributes["template"] is True
    assert flat[host].attributes["vm_count"] == hosts[host].attributes["vm_count"] - 1
    await s.close()
