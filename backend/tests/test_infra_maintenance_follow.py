"""[infra-S1] S1-12 host maintenance mode = maintenance window (data-model § Host maintenance
mode; network-line lead conditions 2026-12-03): one follow window per host device in
maintenance mode, covering the host and the devices whose `runs_on` points at it, `maintenance`
events, extended within the horizon, ended when the host leaves / the feature or the setting
goes OFF, horizon expiry when vCenter is silent; read-only for edit (`409 infra_follow_window`),
deletable and then not re-opened for that maintenance period; `infra_follow` present only on
follow windows. The writer step that calls `sync_host` is S1-08's; tests call it directly."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import text

from netmon.clock import FakeClock
from netmon.infra.inventory import follow
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

pytestmark = requires_db

HORIZON = 3600


@pytest.fixture
async def clock(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[FakeClock]:
    old = rt.clock
    fake = FakeClock(datetime.now(UTC).replace(microsecond=0))
    rt.clock = fake
    yield fake
    rt.clock = old


@pytest.fixture
async def virt(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_infra_virtualization_enabled": True})
    try:
        yield admin
    finally:
        await admin.put("/api/settings", json={"feature_infra_virtualization_enabled": False})
        await admin.put("/api/settings", json={"infra_maintenance_follows_host": True})


async def _lab(rt: Runtime, admin: httpx.AsyncClient) -> dict[str, int]:
    vc = await make_device(admin, name="vc1")
    host = await make_device(admin, name="esx1")
    vm = await make_device(admin, name="web01")
    other = await make_device(admin, name="core-sw")
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'vmware_vcenter', "
                    "1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": vc["id"]},
            )
        ).scalar_one()
        obj = (
            await s.execute(
                text(
                    "INSERT INTO infra_objects (binding_id, source_device_id, type, ref, name, "
                    "first_seen, last_seen, device_id) VALUES (:b, :v, 'host', 'host-12', "
                    "'esx1', now(), now(), :h) RETURNING id"
                ),
                {"b": b, "v": vc["id"], "h": host["id"]},
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO infra_relations (from_device_id, kind, to_device_id, to_object_id, "
                "source, binding_id) VALUES (:vm, 'runs_on', :h, :o, 'vsphere', :b)"
            ),
            {"vm": vm["id"], "h": host["id"], "o": obj, "b": b},
        )
        await s.commit()
    return {"vc": vc["id"], "host": host["id"], "vm": vm["id"], "other": other["id"], "obj": obj}


async def _remembered(rt: Runtime, obj: int) -> int | None:
    async with rt.sessionmaker() as s:
        v = (
            await s.execute(
                text(
                    "SELECT attributes->>'maintenance_window_id' FROM infra_objects WHERE id = :o"
                ),
                {"o": obj},
            )
        ).scalar_one()
    return int(v) if v is not None else None


async def _sync(
    rt: Runtime, lab: dict[str, int], now: datetime, in_maint: bool, on: bool = True
) -> bool:
    facts = follow.HostFacts(
        object_id=lab["obj"],
        device_id=lab["host"],
        name="esx1",
        in_maintenance=in_maint,
        entered_at=now - timedelta(seconds=30),
        remembered=await _remembered(rt, lab["obj"]),
    )
    async with rt.sessionmaker() as s:
        changed = await follow.sync_host(s, facts, now, HORIZON, on)
        await s.commit()
    if changed:
        await rt.maintenance.reload()
    return changed


async def _windows(rt: Runtime) -> list[dict]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text("SELECT * FROM maintenance_windows WHERE infra_follow IS NOT NULL ORDER BY id")
        )
        return [dict(r._mapping) for r in rows]  # noqa: SLF001


async def _events(admin: httpx.AsyncClient) -> list[str]:
    items = (await admin.get("/api/events", params={"kind": "maintenance"})).json()["items"]
    return [e["message"] for e in items]


async def test_follow_window_lifecycle(
    rt: Runtime, virt: httpx.AsyncClient, clock: FakeClock
) -> None:
    admin = virt
    lab = await _lab(rt, admin)
    user = await admin.post(
        "/api/maintenance-windows",
        json={
            "name": "patch",
            "scope": "device",
            "device_id": lab["other"],
            "kind": "once",
            "starts_at": (clock.now() + timedelta(days=1)).isoformat(),
            "ends_at": (clock.now() + timedelta(days=1, hours=1)).isoformat(),
        },
    )
    assert user.status_code == 201
    assert "infra_follow" not in user.json()  # present only on follow windows

    # host enters maintenance: one window, host and its VM covered, a `maintenance` event
    t0 = clock.now()
    assert await _sync(rt, lab, t0, True)
    [w] = await _windows(rt)
    assert w["name"] == "Host maintenance mode: esx1" and w["comment"] == follow.COMMENT
    assert (w["scope"], w["device_id"], w["kind"]) == ("device", lab["host"], "once")
    assert w["created_by"] is None and w["infra_follow"] == "host"
    assert w["ends_at"] == t0 + timedelta(seconds=HORIZON)
    assert await _remembered(rt, lab["obj"]) == w["id"]
    m = rt.maintenance
    assert m.in_maintenance(lab["host"]) and m.in_maintenance(lab["vm"])
    assert not m.in_maintenance(lab["other"]) and not m.in_maintenance(lab["vc"])
    assert 'Maintenance "Host maintenance mode: esx1" started' in await _events(admin)
    got = (await admin.get(f"/api/maintenance-windows/{w['id']}")).json()
    assert got["infra_follow"] == "host" and got["active_now"] is True

    # still in maintenance: extended at most every horizon / 4
    clock.advance(600)
    assert not await _sync(rt, lab, clock.now(), True)
    clock.advance(400)  # 1000 s in: 2600 s left <= 3/4 horizon
    assert await _sync(rt, lab, clock.now(), True)
    [w] = await _windows(rt)
    assert w["ends_at"] == clock.now() + timedelta(seconds=HORIZON)

    # read-only for edit (also a no-op body); the user window is editable as before
    for body in ({"name": "mine"}, {}):
        r = await admin.patch(f"/api/maintenance-windows/{w['id']}", json=body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "infra_follow_window"
    r = await admin.patch(f"/api/maintenance-windows/{user.json()['id']}", json={"name": "p2"})
    assert r.status_code == 200 and "infra_follow" not in r.json()

    # vMotion away: the VM is no longer covered
    async with rt.sessionmaker() as s:
        await s.execute(
            text("DELETE FROM infra_relations WHERE from_device_id = :v"), {"v": lab["vm"]}
        )
        await s.commit()
    await m.evaluate()
    assert m.in_maintenance(lab["host"]) and not m.in_maintenance(lab["vm"])

    # leaves maintenance: ends now, the "ended" event, memory cleared
    clock.advance(60)
    assert await _sync(rt, lab, clock.now(), False)
    [w] = await _windows(rt)
    assert w["ends_at"] == clock.now()
    clock.advance(1)
    await m.evaluate()
    assert not m.in_maintenance(lab["host"])
    assert 'Maintenance "Host maintenance mode: esx1" ended' in await _events(admin)
    assert await _remembered(rt, lab["obj"]) is None


async def test_deleted_window_not_reopened_until_next_period(
    rt: Runtime, virt: httpx.AsyncClient, clock: FakeClock
) -> None:
    admin = virt
    lab = await _lab(rt, admin)
    assert await _sync(rt, lab, clock.now(), True)
    [w] = await _windows(rt)
    r = await admin.delete(f"/api/maintenance-windows/{w['id']}")  # ended early by the user
    assert r.status_code == 204
    assert not rt.maintenance.in_maintenance(lab["host"])
    for _ in range(3):  # same maintenance period: never re-opened
        clock.advance(300)
        assert not await _sync(rt, lab, clock.now(), True)
    assert await _windows(rt) == []
    # leaves, then a new maintenance period: a new window
    clock.advance(60)
    await _sync(rt, lab, clock.now(), False)
    assert await _remembered(rt, lab["obj"]) is None
    clock.advance(60)
    assert await _sync(rt, lab, clock.now(), True)
    assert len(await _windows(rt)) == 1


async def test_horizon_expiry_and_switches(
    rt: Runtime, virt: httpx.AsyncClient, clock: FakeClock
) -> None:
    admin = virt
    lab = await _lab(rt, admin)
    assert await _sync(rt, lab, clock.now(), True)
    # vCenter silent: no extension; the window ends on its own at the horizon
    clock.advance(HORIZON + 1)
    await rt.maintenance.evaluate()
    assert not rt.maintenance.in_maintenance(lab["host"])
    # heard again, still in maintenance: a new window (the old one stays ended)
    assert await _sync(rt, lab, clock.now(), True)
    assert len(await _windows(rt)) == 2
    assert rt.maintenance.in_maintenance(lab["vm"])
    # the protection OFF: every open follow window ends now
    r = await admin.put("/api/settings", json={"infra_maintenance_follows_host": False})
    assert r.status_code == 200
    assert all(w["ends_at"] <= clock.now() for w in await _windows(rt))
    clock.advance(1)
    await rt.maintenance.evaluate()
    assert not rt.maintenance.in_maintenance(lab["host"])
    assert await _remembered(rt, lab["obj"]) is None
    # with the protection OFF nothing opens
    assert not await _sync(rt, lab, clock.now(), True, on=False)
    await admin.put("/api/settings", json={"infra_maintenance_follows_host": True})
    # ON again: a new window; then the feature OFF ends it
    assert await _sync(rt, lab, clock.now(), True)
    assert rt.maintenance.in_maintenance(lab["host"])
    r = await admin.put("/api/settings", json={"feature_infra_virtualization_enabled": False})
    assert r.status_code == 200
    clock.advance(1)
    await rt.maintenance.evaluate()
    assert not rt.maintenance.in_maintenance(lab["host"])
    # a host without a device opens no window
    facts = follow.HostFacts(lab["obj"], None, "esx1", True, None, None)
    async with rt.sessionmaker() as s:
        assert not await follow.sync_host(s, facts, clock.now(), HORIZON, True)


async def test_vm_report_rows_show_the_host_maintenance(
    rt: Runtime, virt: httpx.AsyncClient, clock: FakeClock
) -> None:
    """Lead ruling on S1-08 (3): a VM covered through `runs_on` gets device-scoped
    `maintenance` started / ended events, so its availability report counts the host's
    maintenance as maintenance (not downtime); a vMotion away ends it for the VM."""
    from netmon.models import Device
    from netmon.reports import data as rdata

    admin = virt
    lab = await _lab(rt, admin)
    t0 = clock.now()
    assert await _sync(rt, lab, t0, True)
    clock.advance(600)
    await rt.maintenance.evaluate()
    # vMotion away after 10 min: the VM's coverage ends, the host's goes on
    async with rt.sessionmaker() as s:
        await s.execute(
            text("DELETE FROM infra_relations WHERE from_device_id = :v"), {"v": lab["vm"]}
        )
        await s.commit()
    await rt.maintenance.evaluate()
    async with rt.sessionmaker() as s:
        msgs = [
            (r.device_id, r.message)
            for r in await s.execute(
                text("SELECT device_id, message FROM events WHERE kind = 'maintenance' ORDER BY id")
            )
        ]
        vm_dev, other = await s.get(Device, lab["vm"]), await s.get(Device, lab["other"])
        ivs = await rdata._maintenance_by_device(  # noqa: SLF001
            s, [vm_dev, other], t0 - timedelta(hours=1), t0 + timedelta(hours=1)
        )
    name = 'Maintenance "Host maintenance mode: esx1"'
    assert (lab["vm"], f"{name} started") in msgs and (lab["vm"], f"{name} ended") in msgs
    [(start, end)] = [(iv[0], iv[1]) for iv in ivs[lab["vm"]]]
    assert start == t0 and end == t0 + timedelta(seconds=600)
    assert lab["other"] not in ivs
    # leaving: no second "ended" for the VM (already ended), the host's window ends
    clock.advance(60)
    assert await _sync(rt, lab, clock.now(), False)
    clock.advance(1)
    await rt.maintenance.evaluate()
    async with rt.sessionmaker() as s:
        n = (
            await s.execute(
                text(
                    "SELECT count(*) FROM events WHERE kind = 'maintenance' AND device_id = :v "
                    "AND message LIKE '%ended'"
                ),
                {"v": lab["vm"]},
            )
        ).scalar_one()
    assert n == 1


# ---------------------------------------------------------------- network-lead conditions
_EVENT_COLS = (
    "kind, message, device_id, device_name, group_id, sensor_id, sensor_name, old_status, "
    "new_status, in_maintenance, severity, noise, incident_id, hold_reason, cause_event_id"
)


async def _maint_events(rt: Runtime, since_id: int) -> list[dict]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text(
                f"SELECT {_EVENT_COLS} FROM events WHERE kind = 'maintenance' AND id > :i "  # noqa: S608
                "ORDER BY id"
            ),
            {"i": since_id},
        )
        return [dict(r._mapping) for r in rows]  # noqa: SLF001


async def _last_event_id(rt: Runtime) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text("SELECT coalesce(max(id), 0) FROM events"))).scalar_one())


async def test_off_ordinary_windows_events_unchanged(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock
) -> None:
    """Network-lead condition (1): infra OFF, only ordinary windows (a `runs_on` relation in
    the table changes nothing) → exactly the 2b-1 maintenance events: one started / ended per
    window, scope fields as before, no device-level event for a device a window covers."""
    assert not rt.features.enabled("infra_virtualization")
    lab = await _lab(rt, admin)  # vc, host, vm (runs_on host), other
    root = (await admin.get("/api/groups", params={"parent_id": "root"})).json()["items"][0]
    t0 = clock.now()
    mk = []
    for name, extra in (
        ("dev-win", {"scope": "device", "device_id": lab["host"]}),
        ("grp-win", {"scope": "group", "group_id": root["id"]}),
        ("glob-win", {"scope": "global"}),
    ):
        r = await admin.post(
            "/api/maintenance-windows",
            json={
                "name": name,
                "kind": "once",
                "starts_at": (t0 + timedelta(minutes=1)).isoformat(),
                "ends_at": (t0 + timedelta(minutes=5)).isoformat(),
                **extra,
            },
        )
        assert r.status_code == 201, r.text
        mk.append(r.json()["id"])
    start = await _last_event_id(rt)
    clock.advance(120)
    await rt.maintenance.evaluate()
    assert rt.maintenance.in_maintenance(lab["vm"])  # covered by the group / global window
    clock.advance(240)
    await rt.maintenance.evaluate()
    got = await _maint_events(rt, start)
    base = {
        "kind": "maintenance",
        "sensor_id": None,
        "sensor_name": None,
        "old_status": None,
        "new_status": None,
        "in_maintenance": False,
        "noise": None,
        "incident_id": None,
        "hold_reason": None,
        "cause_event_id": None,
    }
    want = []
    for verb in ("started", "ended"):
        for name, fields in (
            ("dev-win", {"device_id": lab["host"], "device_name": "esx1", "group_id": None}),
            ("grp-win", {"device_id": None, "device_name": None, "group_id": root["id"]}),
            ("glob-win", {"device_id": None, "device_name": None, "group_id": None}),
        ):
            want.append({**base, **fields, "message": f'Maintenance "{name}" {verb}'})
    key = lambda e: (e["message"], e["device_id"] or 0, e["group_id"] or 0)  # noqa: E731
    strip = [{k: v for k, v in e.items() if k != "severity"} for e in got]
    assert sorted(strip, key=key) == sorted(want, key=key)
    for wid in mk:
        await admin.delete(f"/api/maintenance-windows/{wid}")


async def test_runs_on_coverage_events_match_window_events(
    rt: Runtime, virt: httpx.AsyncClient, clock: FakeClock
) -> None:
    """Network-lead condition (2): the events of a device covered through `runs_on` use the
    same kind and fields as the window's own device-scoped events (only the device differs)."""
    lab = await _lab(rt, virt)
    start = await _last_event_id(rt)
    assert await _sync(rt, lab, clock.now(), True)
    clock.advance(60)
    assert await _sync(rt, lab, clock.now(), False)
    clock.advance(1)
    await rt.maintenance.evaluate()
    got = await _maint_events(rt, start)
    host = [e for e in got if e["device_id"] == lab["host"]]
    vm = [e for e in got if e["device_id"] == lab["vm"]]
    assert (
        [e["message"] for e in host]
        == [e["message"] for e in vm]
        == [
            'Maintenance "Host maintenance mode: esx1" started',
            'Maintenance "Host maintenance mode: esx1" ended',
        ]
    )
    for h, v in zip(host, vm, strict=True):
        assert {k: x for k, x in h.items() if k not in ("device_id", "device_name")} == {
            k: x for k, x in v.items() if k not in ("device_id", "device_name")
        }
        assert v["device_name"] == "web01"
    assert {e["kind"] for e in got} == {"maintenance"}
