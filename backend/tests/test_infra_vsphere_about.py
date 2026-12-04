"""[infra-S1] `VsphereSource.api_type` / `build` follow every successful `about` row of the source
binding (FE defect: both null for a connected vCenter), written only when they change; a host
binding collected through its vCenter is not a source; the version probe keeps the build."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra.bindings import preview as pv
from netmon.infra.bindings import service as svc
from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import CollectResult, QueryResult
from netmon.infra.inventory import writer as iw
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

pytestmark = requires_db
RESOLVED = '{"template": {"requires": {"source": "vsphere", "feature": "infra_virtualization"}}}'


@pytest.fixture
async def virt(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_virtualization"] = True
    rt.infra_inventory_state = iw.InventoryState()
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_virtualization", None)


async def _binding(rt: Runtime, device_id: int, template: str, via: int | None = None) -> int:
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest, via_binding_id, object_ref) "
                    "VALUES (:d, :t, 1, 'builtin', CAST(:r AS jsonb), repeat('a', 64), :v, "
                    "CASE WHEN CAST(:v AS int) IS NULL THEN NULL ELSE 'host-1' END) RETURNING id"
                ),
                {"d": device_id, "t": template, "r": RESOLVED, "v": via},
            )
        ).scalar_one()
        await s.commit()
    return int(b)


async def _about(rt: Runtime, device_id: int, bid: int, api_type: str, build: str) -> None:
    at = datetime.now(UTC).isoformat()
    row = {"version": "8.0.3", "build": build, "api_type": api_type, "api_version": "8.0.3.0"}
    q = QueryResult("about", bid, "ok", rows=[row])
    res = CollectResult("j", "vsphere", device_id, at, at, "ok", results=[q])
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])


async def _source(rt: Runtime, bid: int) -> tuple[Any, Any]:
    async with rt.sessionmaker() as s:
        t = (
            await s.execute(
                text("SELECT api_type FROM infra_vsphere_sources WHERE binding_id = :b"),
                {"b": bid},
            )
        ).scalar_one_or_none()
        f = (
            await s.execute(
                text("SELECT detected_facts FROM template_bindings WHERE id = :b"), {"b": bid}
            )
        ).scalar_one()
    return t, (f or {}).get("build")


async def test_about_fills_api_type_and_build(rt: Runtime, virt: httpx.AsyncClient) -> None:
    admin = virt
    vc = await make_device(admin, name="vc-about")
    bid = await _binding(rt, vc["id"], "vmware_vcenter")
    host = await make_device(admin, name="esx-about")
    hb = await _binding(rt, host["id"], "vmware_esxi_host", via=bid)
    await _about(rt, vc["id"], bid, "VirtualCenter", "24022515")
    assert await _source(rt, bid) == ("VirtualCenter", "24022515")
    got = (await admin.get(f"/api/infra/vsphere/{bid}")).json()
    assert (got["api_type"], got["build"]) == ("VirtualCenter", "24022515")
    # a host binding collected through the vCenter is not a source: nothing written for it
    await _about(rt, host["id"], hb, "HostAgent", "1")
    assert await _source(rt, hb) == (None, None)
    # unchanged values: no write; a new build is one write
    writes: list[str] = []

    def hook(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        st = statement.lstrip()
        changes = st.startswith("INSERT INTO infra_vsphere_sources") or st.startswith(
            "UPDATE template_bindings SET detected_facts"
        )
        if changes and cursor.rowcount > 0:
            writes.append(st)

    eng = rt.engine.sync_engine
    event.listen(eng, "after_cursor_execute", hook)
    try:
        await _about(rt, vc["id"], bid, "VirtualCenter", "24022515")
        assert writes == []
        await _about(rt, vc["id"], bid, "VirtualCenter", "24300000")
        assert len(writes) == 1
    finally:
        event.remove(eng, "after_cursor_execute", hook)
    assert await _source(rt, bid) == ("VirtualCenter", "24300000")


def test_probe_keeps_the_build() -> None:
    q = QueryResult("about", 1, "ok", rows=[{"version": "8.0.3", "build": "99", "api_type": "x"}])
    probe = pv.ProbeOutcome(text="8.0.3", facts={"platform": "VirtualCenter"}, result=q)
    assert svc.facts_of(probe, None) == {"platform": "VirtualCenter", "build": "99"}
    failed = pv.ProbeOutcome(facts={"platform": "VirtualCenter"})
    assert svc.facts_of(failed, {"build": "7"}) == {"platform": "VirtualCenter", "build": "7"}
    assert svc.facts_of(pv.ProbeOutcome(facts=None), None) is None
