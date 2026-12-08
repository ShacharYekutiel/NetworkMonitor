"""[infra-S1] Via-bindings (a host device's `vmware_esxi_host` collected through its vCenter,
S1-10): the planner puts their queries on the vCenter's job, each restricted to the host
(`object_ref`), so the binding sees only its host's rows; the object views of such a binding
show only the host / its VMs; a host removed in vCenter makes the binding's sensors read
`unknown` "The host no longer exists in vCenter" — nothing paused or deleted."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra import texts
from netmon.infra.collector.interface import ResolvedQuery
from netmon.infra.collector.runtime import InfraCollector
from netmon.infra.kinds import vsphere as vkind
from netmon.infra.vsphere import perf
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, requires_db


# ------------------------------------------------------------------ pure
def test_perf_plan_restricted_to_the_host() -> None:
    f = vkind.validate_fields(
        {"mode": "perf", "entity_type": "HostSystem", "counters": ["cpu.usage.average"]}, "q"
    ).fields
    q_all = ResolvedQuery(1, "perf", "vsphere", dict(f))
    q_one = ResolvedQuery(2, "perf", "vsphere", {**f, "object_ref": "host-2"})
    p = perf.plan([q_one], lambda _t: ["host-1", "host-2", "host-3"])
    assert p.entities("realtime") == ["host-2"]
    p = perf.plan([q_all, q_one], lambda _t: ["host-1", "host-2"])
    assert p.entities("realtime") == ["host-1", "host-2"]


def test_host_removed_texts() -> None:
    assert texts.HOST_REMOVED["en"] == "The host no longer exists in vCenter"
    assert texts.HOST_REMOVED["he"]


# ------------------------------------------------------------------ vcsim, end to end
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


async def _run(c: InfraCollector, rt: Runtime, now: list[float]) -> None:
    await c.idle()
    now[0] += 4000
    await c.reload()
    await c.run_due()
    await c.writer.flush()
    await rt.drain()


@requires_db
@pytest.mark.vcsim
async def test_via_binding_sees_only_its_host(
    rt: Runtime, admin: httpx.AsyncClient, vcsim_factory: Any
) -> None:
    vc = vcsim_factory(version="8.0.3")
    rt.features.values["infra_virtualization"] = True
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = True
    old = rt.infra_collector
    rt.infra_collector = c
    try:
        r = await admin.put("/api/settings", json={"infra_vsphere_block_excess_privileges": False})
        assert r.status_code == 200, r.text  # vcsim gives every account the Admin role
        # "localhost": vcsim reports every host at 127.0.0.1, which S1-10 would match to the
        # vCenter device by address (reported to B2)
        d = await make_device(admin, name="vc-via", host="localhost", infra_kind="service")
        r = await admin.put(
            f"/api/devices/{d['id']}/node-credentials/vsphere", json={"credentials": _cred(vc)}
        )
        assert r.status_code == 200, r.text
        r = await admin.post(
            f"/api/devices/{d['id']}/bindings",
            json={"template_id": "vmware_vcenter", "dry_run": False},
        )
        assert r.status_code == 201, r.text
        vcb = r.json()["id"]
        await c.load_settings()
        c.writer.start()
        await _run(c, rt, now)  # the inventory
        r = await admin.post(
            f"/api/infra/vsphere/{vcb}/hosts/confirm",
            json={"group_id": await default_group_id(admin), "auto_add": True},
        )
        assert r.status_code == 200, r.text
        via = await _q(
            rt,
            "SELECT id, device_id, object_ref FROM template_bindings "
            "WHERE via_binding_id = :b ORDER BY object_ref",
            b=vcb,
        )
        assert len(via) == 4, via  # vcsim's three cluster hosts and the standalone one
        await c.reload()
        # a new via-binding is probed at once, through the vCenter (its variants follow)
        await asyncio.gather(*c._start_probes())  # noqa: SLF001
        await c.reload()
        versions = await _q(
            rt,
            "SELECT detected_version FROM template_bindings WHERE via_binding_id = :b",
            b=vcb,
        )
        assert {v["detected_version"] for v in versions} == {"8.0.3"}, versions
        units = [u for u in c.plan.units.values() if u.binding_id == via[0]["id"]]
        assert units and all(u.device_id == d["id"] for u in units)  # on the vCenter's job
        assert all(u.query.fields["object_ref"] == via[0]["object_ref"] for u in units)
        await _run(c, rt, now)
        await _run(c, rt, now)
        # each host binding: one row, its own host (the state sensor reads its host)
        for v in via:
            rows = await _q(
                rt,
                "SELECT s.status, s.status_message AS message FROM sensors s "
                "WHERE s.device_id = :d AND s.config->>'sensor' = 'state'",
                d=v["device_id"],
            )
            assert rows and rows[0]["status"] == "up", (v, rows)
            # ESXi finding 2: the host's own "vSphere collection" sensor reports the
            # vCenter job that collected it (it read "unknown" forever before)
            st = await _q(
                rt,
                "SELECT s.status, s.last_check_at FROM sensors s WHERE s.device_id = :d "
                "AND s.config->>'query' = 'collector.status' AND s.config->>'source' = 'vsphere'",
                d=v["device_id"],
            )
            assert len(st) == 1 and st[0]["status"] == "up", (v, st)
            assert st[0]["last_check_at"] is not None, (v, st)
        # the object view of a host binding: only the VMs on that host
        hosts = {
            r["ref"]: r["vm_count"]
            for r in await _q(
                rt,
                "SELECT ref, (attributes->>'vm_count')::int AS vm_count FROM infra_objects "
                "WHERE binding_id = :b AND type = 'host'",
                b=vcb,
            )
        }
        for v in via:
            page = await admin.get(f"/api/bindings/{v['id']}/views/vms", params={"limit": 100})
            assert page.status_code == 200, page.text
            assert page.json()["total"] == hosts[v["object_ref"]], v
        # the host removed in vCenter: unknown with the reason, nothing paused or deleted
        gone = via[0]
        async with rt.sessionmaker() as s:
            await s.execute(
                text(
                    "UPDATE infra_objects SET deleted_at = now() WHERE binding_id = :b AND ref = :r"
                ),
                {"b": vcb, "r": gone["object_ref"]},
            )
            await s.commit()
        await c.reload()
        assert not [u for u in c.plan.units.values() if u.binding_id == gone["id"]]
        rows = await _q(
            rt,
            "SELECT s.status, s.status_message AS message, s.enabled FROM sensors s "
            "WHERE s.config->>'binding_id' = :b",
            b=str(gone["id"]),
        )
        assert rows and all(
            r["status"] == "unknown" and r["message"] == texts.HOST_REMOVED["en"] and r["enabled"]
            for r in rows
        ), rows
        b = await _q(rt, "SELECT state FROM template_bindings WHERE id = :b", b=gone["id"])
        assert b == [{"state": "active"}]
        others = [u for u in c.plan.units.values() if u.binding_id == via[1]["id"]]
        assert others  # the other hosts go on
    finally:
        rt.infra_collector = old
        await c.end()
        rt.features.values.pop("infra_virtualization", None)
