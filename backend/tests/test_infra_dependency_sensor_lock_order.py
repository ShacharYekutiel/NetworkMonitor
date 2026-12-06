"""[1.9] The network line's rule (tests/test_next_dependency_sensor_lock_order.py): every
sensor-delete path locks the groups / devices that DEPEND on the deleted sensors
(`dependency_sensor_id`, ON DELETE SET NULL) FOR NO KEY UPDATE, right after their roots. The infra
sensor / device deletes go through `netmon.infra.inventory.locks` and did not:

- the unbind (`DELETE /api/bindings/{id}?sensors=delete`, every branch: any binding
  `lock_for_delete`; a vCenter / cluster `lock_unbind`, also with `devices=delete`; a host's
  via-binding `lock_binding_root`) and its collection-status sensor;
- the item removal (`PATCH /api/bindings/{id}` with `removed_items=delete`).

`DELETE FROM sensors` locks the sensor, then (its SET NULL) the dependent rows. A dependency
writer that updates one dependent and then points another row at the sensor (its foreign key
takes FOR KEY SHARE on the sensor) closes a cycle with it: 40P01.

Deterministic, in the style of the network test and tests/test_infra_delete_lock_order.py: the
dependency writer is held between its two writes (the dependent row updated and flushed, its row
lock held; the row that points at the sensor not yet written), the infra delete starts and is seen
waiting for a lock (pg_stat_activity: at `DELETE FROM sensors` before the fix, at its dependents
lock after it), then the writer goes on. Before the fix PostgreSQL aborts one of the two with
40P01; after it the delete waits for the writer, which commits, and then deletes the sensors."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector.interface import InventoryDelta
from netmon.runtime import Runtime
from netmon.services import dependencies as deps_svc
from tests.conftest import default_group_id, make_device, make_sensor, requires_db
from tests.grouping_helpers import q
from tests.test_infra_binding_items import _item_sensors, _log, servers  # noqa: F401
from tests.test_infra_delete_lock_order import Gate, _deadlocks, _setup, storage  # noqa: F401
from tests.test_infra_vsphere_hosts import _count, _vc, feed, host, virt  # noqa: F401
from tests.test_next_dependency_sensor_lock_order import depend

pytestmark = requires_db

# where the infra delete waits: at the sensor delete's SET NULL before the fix, at its dependents
# lock (services.sensors / infra.inventory.locks, right after the roots) after it
WAITS = ("DELETE FROM sensors%", "SELECT id FROM groups WHERE dependency_%",
         "SELECT id FROM devices WHERE dependency_%")  # fmt: skip


async def _waiting(rt: Runtime, timeout: float = 10.0) -> str:
    """Until a backend running one of `WAITS` waits for a row lock; returns its query."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        rows = await q(
            rt,
            "SELECT query FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event_type = 'Lock' AND query ILIKE ANY(:likes)",
            likes=list(WAITS),
        )
        if rows:
            return str(rows[0]["query"])
        await asyncio.sleep(0.02)
    raise AssertionError(f"none of {WAITS!r} ever waited for a lock")


def hold_dependency_writer(monkeypatch: pytest.MonkeyPatch) -> Gate:
    """POST /api/devices/dependencies held between its items: before the second item is
    validated, the first one (an UPDATE of a dependent device) is flushed - its row lock held -
    and the request waits. The second item points another device at the sensor; its foreign key
    takes FOR KEY SHARE on the sensor at the request's next flush (`check_no_cycle`). The same
    lock sequence as the unsplit request, with a seam between the two."""
    gate = Gate()
    real = deps_svc.validated_dependency
    calls: list[int] = []

    async def held(session: Any, dep: Any, loc: list[Any]) -> Any:
        calls.append(1)
        if len(calls) == 2 and not gate.used:
            await session.flush()
            await gate.hold()
        return await real(session, dep, loc)

    monkeypatch.setattr(deps_svc, "validated_dependency", held)
    return gate


def _writes(child: int, other: int, parent: int, sid: int) -> dict[str, Any]:
    """The child stops depending on the sensor; `other` starts depending on it."""
    return {
        "items": [
            {"device_id": child, "dependency": {"mode": "none"}},
            {
                "device_id": other,
                "dependency": {"mode": "device", "device_id": parent, "sensor_id": sid},
            },
        ]
    }


async def contend(
    rt: Runtime,
    gate: Gate,
    writer: Callable[[], Awaitable[Any]],
    delete: Callable[[], Awaitable[Any]],
    caplog: pytest.LogCaptureFixture,
) -> tuple[Any, Any]:
    """The writer (held at the gate, its dependent row locked) vs the infra delete (seen
    waiting for a lock). Asserts no deadlock anywhere; returns (writer, delete) results."""
    caplog.set_level(logging.DEBUG)
    first = asyncio.create_task(writer())
    await asyncio.wait_for(gate.reached.wait(), 15)
    second = asyncio.create_task(delete())
    try:
        waited = await _waiting(rt)
    finally:
        gate.released.set()
    res = await asyncio.wait_for(asyncio.gather(first, second, return_exceptions=True), 60)
    await rt.drain()
    logged = [rec.getMessage() + str(rec.exc_info or "") for rec in caplog.records]
    assert _deadlocks(*res, *logged) == [], (res, _deadlocks(*logged))
    assert all(not isinstance(x, BaseException) for x in res), res
    # root first: the delete waited at its dependents lock (with the roots), holding no sensor
    assert "FOR NO KEY UPDATE" in waited and "dependency_" in waited, waited
    return res[0], res[1]


async def _dependency(rt: Runtime, did: int) -> dict[str, Any]:
    rows = await q(
        rt,
        "SELECT dependency_mode, dependency_device_id, dependency_sensor_id FROM devices "
        "WHERE id = :d",
        d=did,
    )
    return dict(rows[0])


async def test_binding_delete_vs_dependency_write(
    rt: Runtime, storage: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """Any binding (`locks.lock_for_delete`), `sensors=delete`: the writer holds the child that
    depends on the binding's sensor and then points `other` at it."""
    admin = storage
    ids = await _setup(rt, admin, "dep-lock-1")
    child = (await make_device(admin, name="dep-child-1", host="10.79.0.2"))["id"]
    other = (await make_device(admin, name="dep-other-1", host="10.79.0.3"))["id"]
    await depend(admin, child, ids["device"], ids["sensor"])
    gate = hold_dependency_writer(monkeypatch)
    w, d = await contend(
        rt,
        gate,
        lambda: admin.post(
            "/api/devices/dependencies", json=_writes(child, other, ids["device"], ids["sensor"])
        ),
        lambda: admin.delete(f"/api/bindings/{ids['binding']}", params={"sensors": "delete"}),
        caplog,
    )
    assert w.status_code == 200, w.text
    assert d.status_code == 204, d.text
    assert await q(rt, "SELECT id FROM sensors WHERE id = :s", s=ids["sensor"]) == []
    assert (await _dependency(rt, child))["dependency_mode"] == "none"
    # the writer committed first; the sensor delete then set its dependency to NULL
    assert (await _dependency(rt, other))["dependency_sensor_id"] is None


async def _vc_lab(rt: Runtime, admin: httpx.AsyncClient, name: str) -> dict[str, int]:
    """A vCenter binding with one sensor (on the vCenter device) and one host device it created
    (with a via-binding), a ping sensor on the host and a device depending on that sensor."""
    lab = await _vc(rt, admin, name)
    gid = await default_group_id(admin)
    t0 = datetime.now(UTC) - timedelta(minutes=5)
    await feed(rt, lab["vc"], InventoryDelta(full=True, added=[host("h-0", f"{name}-esx0")],
                                             counts={"host": 1}), t0)  # fmt: skip
    r = await admin.post(
        f"/api/infra/vsphere/{lab['binding']}/hosts/confirm",
        json={"group_id": gid, "auto_add": True},
    )
    assert r.status_code == 200 and r.json()["created"] == 1, r.text
    esx = await _count(rt, "SELECT id FROM devices WHERE name = :n", n=f"{name}-esx0")
    svc = (await make_sensor(admin, lab["vc"], "ping", name="VC svc"))["id"]
    async with rt.sessionmaker() as s:  # a sensor of the vCenter binding
        await s.execute(
            text(
                "UPDATE sensors SET config = config || jsonb_build_object('binding_id', "
                "CAST(:b AS int)) WHERE id = :s"
            ),
            {"b": lab["binding"], "s": svc},
        )
        await s.commit()
    hs = (await make_sensor(admin, esx, "ping", name="ESX ping"))["id"]
    on_host = (await make_device(admin, name=f"{name}-onhost", host="10.79.1.1"))["id"]
    await depend(admin, on_host, esx, hs)
    return {**lab, "esx": esx, "sensor": svc, "host_sensor": hs, "on_host": on_host}


@pytest.mark.parametrize("devices", ["keep", "delete"])
async def test_vcenter_unbind_vs_dependency_write(
    rt: Runtime, virt: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    caplog: pytest.LogCaptureFixture, devices: str,
) -> None:  # fmt: skip
    """A vCenter unbind (`locks.lock_unbind`), `sensors=delete`, with `devices=keep` and with
    `devices=delete` (its host device - and the device that depends on the host's sensor - in
    the same transaction): the writer holds the child that depends on the vCenter binding's
    sensor and then points `other` at it."""
    admin = virt
    lab = await _vc_lab(rt, admin, f"dep-vc-{devices}")
    child = (await make_device(admin, name=f"dep-child-{devices}", host="10.79.0.2"))["id"]
    other = (await make_device(admin, name=f"dep-other-{devices}", host="10.79.0.3"))["id"]
    await depend(admin, child, lab["vc"], lab["sensor"])
    gate = hold_dependency_writer(monkeypatch)
    w, d = await contend(
        rt,
        gate,
        lambda: admin.post(
            "/api/devices/dependencies", json=_writes(child, other, lab["vc"], lab["sensor"])
        ),
        lambda: admin.delete(
            f"/api/bindings/{lab['binding']}", params={"sensors": "delete", "devices": devices}
        ),
        caplog,
    )
    assert w.status_code == 200, w.text
    assert d.status_code == 204, d.text
    assert await q(rt, "SELECT id FROM sensors WHERE id = :s", s=lab["sensor"]) == []
    assert (await _dependency(rt, child))["dependency_mode"] == "none"
    assert (await _dependency(rt, other))["dependency_sensor_id"] is None
    on_host = await _dependency(rt, lab["on_host"])
    if devices == "delete":
        assert await q(rt, "SELECT id FROM devices WHERE id = :d", d=lab["esx"]) == []
        assert on_host == {"dependency_mode": "none", "dependency_device_id": None,
                           "dependency_sensor_id": None}  # fmt: skip
    else:
        assert on_host["dependency_sensor_id"] == lab["host_sensor"]


async def test_via_binding_unbind_vs_dependency_write(
    rt: Runtime, virt: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """A host's via-binding (`locks.lock_binding_root`, its vCenter's root), `sensors=delete`:
    the writer holds the child that depends on the via-binding's sensor (on the host device)
    and then points `other` at it."""
    admin = virt
    lab = await _vc_lab(rt, admin, "dep-via")
    via = await _count(
        rt, "SELECT id FROM template_bindings WHERE via_binding_id = :b", b=lab["binding"]
    )
    async with rt.sessionmaker() as s:  # the host's ping sensor: a sensor of the via-binding
        await s.execute(
            text(
                "UPDATE sensors SET config = config || jsonb_build_object('binding_id', "
                "CAST(:b AS int)) WHERE id = :s"
            ),
            {"b": via, "s": lab["host_sensor"]},
        )
        await s.commit()
    child = (await make_device(admin, name="dep-child-via", host="10.79.0.2"))["id"]
    other = (await make_device(admin, name="dep-other-via", host="10.79.0.3"))["id"]
    await depend(admin, child, lab["esx"], lab["host_sensor"])
    gate = hold_dependency_writer(monkeypatch)
    w, d = await contend(
        rt,
        gate,
        lambda: admin.post(
            "/api/devices/dependencies",
            json=_writes(child, other, lab["esx"], lab["host_sensor"]),
        ),
        lambda: admin.delete(f"/api/bindings/{via}", params={"sensors": "delete"}),
        caplog,
    )
    assert w.status_code == 200, w.text
    assert d.status_code == 204, d.text
    assert await q(rt, "SELECT id FROM sensors WHERE id = :s", s=lab["host_sensor"]) == []
    assert (await _dependency(rt, other))["dependency_sensor_id"] is None
    assert (await _dependency(rt, lab["on_host"]))["dependency_sensor_id"] is None


async def test_dependent_after_the_roots_restarts_the_unbind(
    rt: Runtime, storage: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:  # fmt: skip
    """`locks.seal_dependents`: a device pointed at the binding's sensor after the unbind
    locked its dependents (with the roots), and held by another transaction when the unbind
    has its binding lock, is not waited for there (that would be a level above the binding):
    the attempt rolls back and restarts (bounded, `UnbindRestart`); the next attempt locks it
    with the roots and the unbind succeeds."""
    from netmon.infra.inventory import locks

    admin = storage
    ids = await _setup(rt, admin, "dep-seal")
    late = (await make_device(admin, name="dep-late", host="10.79.0.4"))["id"]
    real_seal = locks.seal_dependents
    holder: list[Any] = []
    seals: list[int] = []

    async def seal(session: Any, *a: Any, **kw: Any) -> Any:
        seals.append(1)
        if len(seals) == 1:  # after the roots and the binding lock of attempt 1
            async with rt.sessionmaker() as s:
                await s.execute(
                    text(
                        "UPDATE devices SET dependency_mode = 'device', dependency_device_id = "
                        ":p, dependency_sensor_id = :s WHERE id = :d"
                    ),
                    {"p": ids["device"], "s": ids["sensor"], "d": late},
                )
                await s.commit()
            y = rt.sessionmaker()  # another transaction holds the new dependent
            await y.execute(text("UPDATE devices SET name = name WHERE id = :d"), {"d": late})
            holder.append(y)
        return await real_seal(session, *a, **kw)

    async def backoff(_s: float) -> None:  # the restart's wait: the holder commits
        await holder[0].commit()
        await holder[0].close()

    monkeypatch.setattr(locks, "seal_dependents", seal)
    monkeypatch.setattr("netmon.api.bindings._unbind_backoff", backoff)
    try:
        r = await admin.delete(f"/api/bindings/{ids['binding']}", params={"sensors": "delete"})
    finally:
        for y in holder:
            await y.close()
    assert r.status_code == 204, r.text
    assert len(seals) == 2, seals  # one restart
    assert (await _dependency(rt, late))["dependency_sensor_id"] is None
    assert await q(rt, "SELECT id FROM sensors WHERE id = :s", s=ids["sensor"]) == []


async def test_binding_delete_vs_group_dependency_write(
    rt: Runtime, storage: httpx.AsyncClient, caplog: pytest.LogCaptureFixture,  # noqa: F811
) -> None:  # fmt: skip
    """The group level: two groups depend on / are pointed at the binding's sensor. A group
    writer that updates one dependent group and then points another one at the sensor (the lock
    sequence of `PUT /api/groups/{id}`: the row, then its foreign key check; here in two
    statements of one transaction, held between them)."""
    caplog.set_level(logging.DEBUG)
    admin = storage
    ids = await _setup(rt, admin, "dep-lock-g")
    p, sid = ids["device"], ids["sensor"]
    gids = []
    for n in ("dep-g1", "dep-g2"):
        r = await admin.post("/api/groups", json={"name": n})
        assert r.status_code in (200, 201), r.text
        gids.append(int(r.json()["id"]))
    g1, g2 = gids
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "UPDATE groups SET dependency_mode = 'device', dependency_device_id = :p, "
                "dependency_sensor_id = :s WHERE id = :g"
            ),
            {"p": p, "s": sid, "g": g1},
        )
        await s.commit()
    gate = Gate()

    async def writer() -> Any:
        async with rt.sessionmaker() as s:
            await s.execute(
                text(
                    "UPDATE groups SET dependency_mode = 'none', dependency_device_id = NULL, "
                    "dependency_sensor_id = NULL WHERE id = :g"
                ),
                {"g": g1},
            )
            await gate.hold()
            await s.execute(
                text(
                    "UPDATE groups SET dependency_mode = 'device', dependency_device_id = :p, "
                    "dependency_sensor_id = :s WHERE id = :g"
                ),
                {"p": p, "s": sid, "g": g2},
            )
            await s.commit()
            return "ok"

    w, d = await contend(
        rt,
        gate,
        writer,
        lambda: admin.delete(f"/api/bindings/{ids['binding']}", params={"sensors": "delete"}),
        caplog,
    )
    assert w == "ok"
    assert d.status_code == 204, d.text
    rows = await q(
        rt, "SELECT id, dependency_sensor_id FROM groups WHERE id = ANY(:g) ORDER BY id", g=gids
    )
    assert [r["dependency_sensor_id"] for r in rows] == [None, None], rows


async def test_item_removal_vs_dependency_write(
    rt: Runtime, servers: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:  # fmt: skip
    """`PATCH /api/bindings/{id}` with `removed_items=delete` deletes the removed items'
    sensors: the writer holds the child that depends on one of them and then points `other` at
    it."""
    admin = servers
    d0 = await make_device(admin, name="dep-app", host="192.0.2.70", infra_kind="server")
    logs = [_log("application", "Application"), _log("system", "System")]
    r = await admin.post(f"/api/devices/{d0['id']}/bindings",
                         json={"template_id": "windows_app_generic",
                               "params": {"event_logs": logs}})  # fmt: skip
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    sid = (await _item_sensors(rt, bid))["application"].id
    child = (await make_device(admin, name="dep-child-i", host="10.79.0.2"))["id"]
    other = (await make_device(admin, name="dep-other-i", host="10.79.0.3"))["id"]
    await depend(admin, child, d0["id"], sid)
    gate = hold_dependency_writer(monkeypatch)
    w, d = await contend(
        rt,
        gate,
        lambda: admin.post("/api/devices/dependencies", json=_writes(child, other, d0["id"], sid)),
        lambda: admin.patch(
            f"/api/bindings/{bid}",
            json={"params": {"event_logs": logs[1:]}, "removed_items": "delete"},
        ),
        caplog,
    )
    assert w.status_code == 200, w.text
    assert d.status_code == 200, d.text
    assert await q(rt, "SELECT id FROM sensors WHERE id = :s", s=sid) == []
    assert (await _dependency(rt, child))["dependency_mode"] == "none"
    assert (await _dependency(rt, other))["dependency_sensor_id"] is None
