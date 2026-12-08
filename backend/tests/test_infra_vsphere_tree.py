"""[infra-S1] S1-07c `TreeDevice.infra_warnings` in `GET /api/tree` (api.md § [infra-S1] Type
changes, lead ruling on S1-F4 and S1-07c): present only when not empty and only while
`infra_virtualization` is ON; the tree is byte-identical otherwise; one statement more with the
feature ON, none OFF; live tree frames never carry the list."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from sqlalchemy import event, text

from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

pytestmark = requires_db


async def _source(rt: Runtime, device_id: int, state: str, accepted: bool) -> None:
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES "
                    "(:d, 'vmware_vcenter', 1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": device_id},
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO infra_vsphere_sources (binding_id, privilege_state, "
                "privileges_digest, risk_accepted_digest) VALUES (:b, :st, repeat('d', 64), "
                "CASE WHEN :acc THEN repeat('d', 64) END)"
            ),
            {"b": b, "st": state, "acc": accepted},
        )
        await s.commit()


def _devices(tree: dict[str, Any]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}

    def walk(g: dict[str, Any]) -> None:
        for d in g["devices"]:
            out[d["id"]] = d
        for c in g["children"]:
            walk(c)

    for g in tree["groups"]:
        walk(g)
    return out


async def _measured(rt: Runtime, admin: httpx.AsyncClient) -> tuple[bytes, int]:
    stmts: list[str] = []
    background = ("netmon-rollup", "netmon-infra-load")

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        task = asyncio.current_task()
        if task is None or task.get_name() not in background:
            stmts.append(statement)

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", count)
    try:
        r = await admin.get("/api/tree")
    finally:
        event.remove(eng, "before_cursor_execute", count)
    assert r.status_code == 200
    return r.content, len(stmts)


async def test_tree_marks(rt: Runtime, admin: httpx.AsyncClient) -> None:
    vc1 = await make_device(admin, name="vc-blocked")
    vc2 = await make_device(admin, name="vc-accepted")
    vc3 = await make_device(admin, name="vc-unknown")
    ok = await make_device(admin, name="vc-readonly")
    net = await make_device(admin, name="core-sw")
    before, n_before = await _measured(rt, admin)
    await _source(rt, vc1["id"], "excess", False)
    await _source(rt, vc2["id"], "excess", True)
    await _source(rt, vc3["id"], "unknown", False)
    await _source(rt, ok["id"], "read_only", False)

    # OFF: byte-identical, no extra statement
    off, n_off = await _measured(rt, admin)
    assert off == before and n_off == n_before

    rt.features.values["infra_virtualization"] = True
    try:
        on, n_on = await _measured(rt, admin)
        assert n_on == n_before + 1  # one statement for every device of the tree
        devs = _devices(httpx.Response(200, content=on).json())
        assert devs[vc1["id"]]["infra_warnings"] == ["excess_privileges"]
        assert devs[vc2["id"]]["infra_warnings"] == ["excess_privileges_accepted"]
        assert devs[vc3["id"]]["infra_warnings"] == ["privileges_unknown"]
        for d in (ok, net):
            assert "infra_warnings" not in devs[d["id"]]
        # rows without a mark are unchanged
        off_devs = _devices(httpx.Response(200, content=before).json())
        for did in (ok["id"], net["id"]):
            assert devs[did] == off_devs[did]
        # more devices with marks: still one statement
        for i in range(5):
            d = await make_device(admin, name=f"vc-more-{i}")
            await _source(rt, d["id"], "excess", False)
        _body, n_more = await _measured(rt, admin)
        assert n_more == n_on
    finally:
        rt.features.values.pop("infra_virtualization", None)


async def test_live_frames_never_carry_the_list(rt: Runtime, admin: httpx.AsyncClient) -> None:
    """The tree's live updates (`device.status`, `sensor.update`) are built without it: a
    device status frame of a marked vCenter has no `infra_warnings`."""
    vc = await make_device(admin, name="vc-frames")
    await _source(rt, vc["id"], "excess", False)
    rt.features.values["infra_virtualization"] = True
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    try:
        r = await admin.patch(f"/api/devices/{vc['id']}", json={"enabled": False})
        assert r.status_code == 200
        await asyncio.sleep(0.2)
        frames = []
        while not q.empty():
            frames.append(q.get_nowait())
        assert frames
        assert all("infra_warnings" not in str(f.get("data")) for f in frames)
    finally:
        rt.hub.listeners.remove(q)
        rt.features.values.pop("infra_virtualization", None)
