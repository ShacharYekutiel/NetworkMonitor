"""windows_server instance sensors right after the bind (owner finding on an Exchange server:
the Sensors tab had the "Volumes nearly full" rollup but no "Volume C:" etc. until a sync a day
later; sync rule 1 says they exist after the first sync).

Against the WS-Man simulator, on the real collector, writer and database (both DB modes):

- a bind (POST …/bindings, and the members-confirm path `hosts.bind_defaults`; Server 2022 and
  the Server 2025 + Exchange overlay) is followed by its first collection: the volume /
  service / interface sensors exist at once, within the set's `sync_interval_s`;
- nothing about the first sync is kept in memory: a collector restart between the bind and
  the first collection still syncs at the first collection;
- the v2 → v3 upgrade keeps the sets, their instances and sensors;
- a first sync that found **no** instance (an empty answer, e.g. WMI returned no volume yet)
  does not hold the set back for `sync_interval_s`: the first answer with instances syncs at
  once — also for a set stored that way before this fix (`last_sync_at` set, no instance row:
  healed at the next collection, no migration).
"""

# ruff: noqa: E501
from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.test_infra_vmware_e2e import q
from tests.test_infra_windows_e2e import WinLab, bind, sensors, server_device

pytestmark = [requires_db]


@pytest.fixture
async def servers(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


@pytest.fixture
async def lab(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[WinLab]:
    lb = WinLab(rt, monkeypatch)
    await lb.start()
    try:
        yield lb
    finally:
        await lb.end()


INSTANCE_SETS = ("volumes", "services", "nics")


async def _sets(rt: Runtime, dev: int) -> dict[str, Any]:
    rows = await q(
        rt,
        "SELECT st.id, st.set_key, st.auto_add, st.rules, st.last_sync_at, st.last_sync_result, "
        "st.sync_interval_s, "
        "(SELECT count(*) FROM infra_instances i WHERE i.set_id = st.id) AS n, "
        "(SELECT count(*) FROM infra_instances i WHERE i.set_id = st.id AND i.sensor_id IS NOT NULL) AS ns "
        "FROM infra_instance_sets st JOIN template_bindings b ON b.id = st.binding_id "
        "WHERE b.device_id = :d AND b.template_id = 'windows_server' ORDER BY st.id",
        d=dev,
    )
    return {r.set_key: r for r in rows}


def _by_prefix(names: Any) -> dict[str, list[str]]:
    return {
        p: sorted(n for n in names if n.startswith(p))
        for p in ("Volume ", "Service ", "Interface ")
    }


async def _first_run(rt: Runtime, lab: WinLab, binding_ids: list[int]) -> None:
    """What the members confirm does after its commit (`svc.first_run`): the version probe at
    once, then the first collection; waited for here."""
    from netmon.infra.bindings import service as svc

    svc.first_run(rt, binding_ids)
    for _ in range(50):
        await lab.c.idle()
        await rt.drain()


async def _assert_instance_sensors(rt: Runtime, dev: int, exchange: bool) -> None:
    sets = await _sets(rt, dev)
    for key in INSTANCE_SETS:
        st = sets[key]
        assert (st.auto_add, st.rules) == ("rules", None), st
        assert st.last_sync_at is not None and st.ns > 0, (key, st.last_sync_result, st.n, st.ns)
        assert st.n >= st.ns  # each instance sensor is linked from its row (sync rule 1)
    got = _by_prefix(await sensors(rt, dev))
    assert got["Volume "] == ["Volume C:\\", "Volume D:\\", "Volume E:\\Mount\\Logs\\"], got
    assert len(got["Interface "]) == 2, got
    assert "Service Windows Time" in got["Service "], got
    if exchange:  # the Exchange overlay's automatic services are auto-added too
        assert any("Microsoft Exchange" in n for n in got["Service "]), got


# ------------------------------------------------------------------ a bind, then its first collection
@pytest.mark.parametrize("exchange", [None, "QA-EXSE-01"], ids=["2022", "2025-exchange"])
@pytest.mark.parametrize("via", ["post", "members_confirm"])
async def test_instance_sensors_after_the_first_collection(
    rt: Runtime,
    servers: httpx.AsyncClient,
    lab: WinLab,
    winrm_sim_factory: Any,
    exchange: str | None,
    via: str,
) -> None:
    from netmon.infra.bindings import service as svc
    from netmon.infra.inventory.hosts import bind_defaults
    from netmon.models import Device

    sim = winrm_sim_factory(version="2025", exchange=exchange) if exchange else winrm_sim_factory()
    dev = await server_device(servers, sim, "win-sets")
    if via == "post":
        await bind(servers, dev)
    else:
        async with rt.sessionmaker() as s:
            d = await s.get(Device, dev)
            assert await bind_defaults(s, d, "windows_server") is None
            new = svc.take_new_bindings(s)
            await s.commit()
        await _first_run(rt, lab, new)
    # one collection round (the result times are the wall clock: far within sync_interval_s)
    await lab.cycle(1)
    await _assert_instance_sensors(rt, dev, exchange is not None)


async def test_a_restart_before_the_first_collection_keeps_the_first_sync(
    rt: Runtime, servers: httpx.AsyncClient, winrm_sim: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing about the first sync is in memory: a collector started after the bind syncs at its
    first collection (`last_sync_at` NULL in the database is "due")."""
    dev = await server_device(servers, winrm_sim, "win-restart")
    await bind(servers, dev)  # no collector runs: the bind's run_soon is lost with it
    assert all(st.last_sync_at is None for st in (await _sets(rt, dev)).values())
    fresh = WinLab(rt, monkeypatch)
    await fresh.start()
    try:
        # the first round plans the jobs inside the first-collection spread (IT-X27), the
        # second runs them
        await fresh.cycle(2)
    finally:
        await fresh.end()
    await _assert_instance_sensors(rt, dev, False)


async def test_upgrade_v2_to_v3_keeps_the_instance_sensors(
    rt: Runtime,
    servers: httpx.AsyncClient,
    lab: WinLab,
    winrm_sim: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from netmon.templates import registry
    from tests.test_infra_windows_templates import _ws_previous

    reg = registry.current()
    v3 = reg.service_by_id["windows_server"]
    monkeypatch.setitem(reg.service_by_id, "windows_server", _ws_previous(2))
    dev = await server_device(servers, winrm_sim, "win-up")
    b = await bind(servers, dev)
    await lab.cycle(1)
    await _assert_instance_sensors(rt, dev, False)
    before = {k: (st.last_sync_at, st.n, st.ns) for k, st in (await _sets(rt, dev)).items()}
    monkeypatch.setitem(reg.service_by_id, "windows_server", v3)
    pv = (await servers.get(f"/api/bindings/{b['id']}/upgrade")).json()
    assert (pv["from_version"], pv["to_version"], pv["sets_added"]) == (2, 3, []), pv
    r = await servers.post(
        f"/api/bindings/{b['id']}/upgrade",
        json={"to_version": 3, "digest": pv["digest"], "take_new_defaults": False},
    )
    assert r.status_code == 200, r.text
    after = {k: (st.last_sync_at, st.n, st.ns) for k, st in (await _sets(rt, dev)).items()}
    # the upgrade drops no instance or sensor, and makes every set due again (a changed set
    # definition takes effect at the next collection, not after sync_interval_s)
    assert {k: v[1:] for k, v in after.items()} == {k: v[1:] for k, v in before.items()}
    assert all(v[0] is None for v in after.values()), after
    await lab.cycle(1)
    await _assert_instance_sensors(rt, dev, False)
    synced = {k: (st.last_sync_at, st.n, st.ns) for k, st in (await _sets(rt, dev)).items()}
    assert all(v[0] is not None for v in synced.values()), synced  # synced at that collection
    assert {k: v[1:] for k, v in synced.items()} == {k: v[1:] for k, v in before.items()}


# ------------------------------------------------------------------ an empty first answer
def _hide_volumes(sim: Any) -> None:
    # the volumes query reads DriveType = 3 only: as removable disks, it answers no row
    assert sim.set_instances("Win32_Volume", {"DriveType": 3}, DriveType=2) == 3


def _show_volumes(sim: Any) -> None:
    assert sim.set_instances("Win32_Volume", {"DriveType": 2}, DriveType=3) == 3


async def test_an_empty_first_sync_does_not_hold_the_set_for_its_interval(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_sim: Any
) -> None:
    sim = winrm_sim
    dev = await server_device(servers, sim, "win-empty")
    _hide_volumes(sim)
    await bind(servers, dev)
    await lab.cycle(1)
    st = (await _sets(rt, dev))["volumes"]
    assert (st.n, st.ns) == (0, 0), st
    assert not any(n.startswith("Volume ") for n in await sensors(rt, dev))
    _show_volumes(sim)
    await lab.cycle(1)  # seconds later: far within sync_interval_s (3600)
    st = (await _sets(rt, dev))["volumes"]
    assert (st.n, st.ns) == (3, 3), (st.last_sync_result, st.n, st.ns)
    assert st.last_sync_result["sensors_added"] == 3, st.last_sync_result
    await _assert_instance_sensors(rt, dev, False)


async def test_a_set_stored_after_an_empty_sync_is_healed_at_the_next_collection(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_sim: Any
) -> None:
    """A set the old code synced empty (`last_sync_at` set, no instance row) syncs at the next
    collection that has instances, no migration and no user action."""
    from sqlalchemy import text

    dev = await server_device(servers, winrm_sim, "win-heal")
    await bind(servers, dev)
    async with rt.sessionmaker() as s:  # what the old code left: synced just now, nothing found
        await s.execute(
            text(
                "UPDATE infra_instance_sets SET last_sync_at = now(), last_sync_result = "
                "CAST(:r AS jsonb) WHERE device_id = :d"
            ),
            {
                "d": dev,
                "r": '{"added": 0, "removed": 0, "paused": 0, "capped": 0, "sensors_added": 0, "error": null}',
            },
        )
        await s.commit()
    await lab.cycle(1)
    await _assert_instance_sensors(rt, dev, False)


async def test_a_set_with_instances_still_waits_for_its_interval(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_sim: Any
) -> None:
    """The heal is only for a set with no instance stored: a set that has instances adds a new
    one at its next sync (`sync_interval_s`), as before (rule 1; no sync per collection)."""
    sim = winrm_sim
    dev = await server_device(servers, sim, "win-interval")
    await bind(servers, dev)
    await lab.cycle(1)
    first = (await _sets(rt, dev))["volumes"]
    assert first.n == 3
    assert (
        sim.set_instances(
            "Win32_Volume", {"DriveType": 5}, DriveType=3, Capacity=1073741824, FreeSpace=0
        )
        == 1
    )
    await lab.cycle(1)
    st = (await _sets(rt, dev))["volumes"]
    assert (st.last_sync_at, st.n) == (first.last_sync_at, 3), st
