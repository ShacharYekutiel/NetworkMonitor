"""[1.11 x 1.10 fix] The device-level interface re-point (`services.if_repoint`): two linked
`snmp_interface` sensors that swap ifIndex (or a cycle) are re-pointed together, without an
interface discovery rule, by the port inventory run or by the first poll that sees it; the
unique (link_id, item_key) index stays authoritative; counters start a new baseline, the
history stays; idempotent. Template apply re-points before it links a new sensor at an ifIndex
a sensor left (linked, not standalone)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.poller.checks import snmp_interface
from netmon.services import if_repoint
from netmon.services.if_repoint import Row
from tests.conftest import make_device, requires_db
from tests.test_discovery_rules_api import ETH, SECRET, TID_IF, UP, IfBox, _ifs
from tests.test_discovery_rules_api import if_template as _if_template  # noqa: F401
from tests.test_if_renumber_links import _points, _run, _sensor

if_template = _if_template


def _row(i: int, idx: int, name: str, link: int | None = 1, key: int | None = None) -> Row:
    k = None if link is None else f'["snmp_interface",{idx if key is None else key}]'
    return Row(i, link, k, {"if_index": idx, "if_name": name}, {"t": 1.0, "in_octets": 5})


def _n(**by_index: str) -> dict[int, tuple[str, str]]:
    return {int(k[1:]): (v, v) for k, v in by_index.items()}


# ---------------------------------------------------------------- pure
def test_plan_swap_cycle_and_blocked() -> None:
    swap = [_row(1, 1, "a"), _row(2, 2, "b")]
    moves = if_repoint.plan(swap, _n(i1="b", i2="a"))
    assert {k: (m.old, m.new, m.new_key) for k, m in moves.items()} == {
        1: (1, 2, '["snmp_interface",2]'),
        2: (2, 1, '["snmp_interface",1]'),
    }
    assert set(if_repoint.chain(moves, swap, 1)) == {1, 2}
    # a cycle of three
    cyc = [_row(1, 1, "a"), _row(2, 2, "b"), _row(3, 3, "c")]
    moves = if_repoint.plan(cyc, _n(i1="c", i2="a", i3="b"))
    assert {k: m.new for k, m in moves.items()} == {1: 2, 2: 3, 3: 1}
    assert set(if_repoint.chain(moves, cyc, 2)) == {1, 2, 3}
    # the holder of the new key stays (its port did not move): refused, the index decides
    held = [_row(1, 1, "a"), _row(2, 2, "x")]
    assert if_repoint.plan(held, _n(i1="z", i2="a")) == {}
    # a move to a free ifIndex: alone; a chain through it ends there
    free = [_row(1, 1, "a"), _row(2, 2, "b")]
    moves = if_repoint.plan(free, _n(i1="x", i2="a", i3="b"))
    assert {k: m.new for k, m in moves.items()} == {1: 2, 2: 3}
    assert set(if_repoint.chain(moves, free, 2)) == {2}
    assert set(if_repoint.chain(moves, free, 1)) == {1, 2}
    # a standalone sensor moves without a key; another link's key is not in the way
    other = [_row(1, 1, "a", link=None), _row(2, 2, "b", link=7)]
    moves = if_repoint.plan(other, _n(i1="b", i2="a"))
    assert {k: (m.new, m.new_key) for k, m in moves.items()} == {
        1: (2, None),
        2: (1, '["snmp_interface",1]'),
    }
    # idempotent: every sensor at its port
    assert if_repoint.plan([_row(1, 2, "a"), _row(2, 1, "b")], _n(i1="b", i2="a")) == {}
    assert if_repoint.plan(swap, {}) == {}


# ---------------------------------------------------------------- DB
@pytest.fixture
def ifbox() -> Iterator[IfBox]:
    b = IfBox("127.0.7.152")
    yield b
    b.stop()


async def _swap_device(admin: httpx.AsyncClient, ifbox: IfBox, name: str, **kw: Any) -> Any:
    await ifbox.serve([(1, "eth1", ETH, UP), (2, "eth2", ETH, UP)])
    creds = {"port": ifbox.port, "timeout_s": 1, "retries": 0, "community": SECRET}
    dev = await make_device(admin, name=name, host=ifbox.ip, snmp_credentials=creds, **kw)
    r = await admin.post(
        f"/api/devices/{dev['id']}/apply-template",
        json={"template_id": TID_IF, "interfaces": [1, 2]},
    )
    assert r.status_code == 200, r.text
    return dev


async def _count(rt: Any, did: int) -> int:
    async with rt.sessionmaker() as s:
        return int(
            (
                await s.execute(
                    text(
                        "SELECT count(*) FROM sensors WHERE device_id = :d "
                        "AND type = 'snmp_interface'"
                    ),
                    {"d": did},
                )
            ).scalar_one()
        )


async def _assert_swapped(rt: Any, did: int, s1: int, s2: int) -> None:
    for sid, idx in ((s1, 2), (s2, 1)):
        s = await _sensor(rt, sid)
        assert s["config"]["if_index"] == idx and s["item_key"] == f'["snmp_interface",{idx}]'
        assert snmp_interface.BLOCKED_KEY not in (s["state"] or {})
    assert await _count(rt, did) == 2


@requires_db
async def test_swap_resolved_by_the_first_poll(
    rt: Any, admin: httpx.AsyncClient, if_template: Any, ifbox: IfBox
) -> None:
    dev = await _swap_device(admin, ifbox, "rp-poll")
    ifs = await _ifs(rt, dev["id"])
    s1, s2 = ifs[1].id, ifs[2].id
    for sid in (s1, s2):
        assert (await _run(admin, sid))["ok"] is True
    points = await _points(rt, s2)
    # the two ports swap ifIndex; no discovery rule
    await ifbox.serve([(1, "eth2", ETH, UP), (2, "eth1", ETH, UP)])
    r = await _run(admin, s1)
    assert r["ok"] is True, r
    await _assert_swapped(rt, dev["id"], s1, s2)
    st = await _sensor(rt, s1)
    assert st["status"] != "unknown"
    # the other sensor was moved with it: a new baseline, its history kept
    other = await _sensor(rt, s2)
    assert "t" not in (other["state"] or {}) and other["state"][if_repoint.MOVED_KEY] == 1
    assert await _points(rt, s2) == points
    r = await _run(admin, s2)
    assert r["ok"] is True, r
    other = await _sensor(rt, s2)
    assert other["status"] != "unknown" and if_repoint.MOVED_KEY not in other["state"]
    assert await _points(rt, s2) > points
    # stable
    for sid in (s1, s2):
        assert (await _run(admin, sid))["ok"] is True
    await _assert_swapped(rt, dev["id"], s1, s2)


@requires_db
async def test_swap_resolved_by_the_port_inventory_run(
    rt: Any, admin: httpx.AsyncClient, if_template: Any, ifbox: IfBox
) -> None:
    dev = await _swap_device(admin, ifbox, "rp-inv", port_inventory="on")
    did = dev["id"]
    ifs = await _ifs(rt, did)
    s1, s2 = ifs[1].id, ifs[2].id
    for sid in (s1, s2):
        assert (await _run(admin, sid))["ok"] is True

    async def refresh() -> None:
        r = await admin.post(f"/api/devices/{did}/ports/refresh")
        assert r.status_code == 202, r.text
        await rt.ports.idle()

    await refresh()
    await ifbox.serve([(1, "eth2", ETH, UP), (2, "eth1", ETH, UP)])
    await refresh()
    await _assert_swapped(rt, did, s1, s2)
    for sid in (s1, s2):  # each at its port: no re-point, never unknown
        r = await _run(admin, sid)
        assert r["ok"] is True and "renumbered" not in (r.get("message") or ""), r
        assert (await _sensor(rt, sid))["status"] != "unknown"
    await refresh()  # idempotent
    await _assert_swapped(rt, did, s1, s2)


@requires_db
async def test_apply_links_a_new_sensor_at_an_index_a_sensor_left(
    rt: Any, admin: httpx.AsyncClient, if_template: Any, ifbox: IfBox
) -> None:
    await ifbox.serve([(1, "eth1", ETH, UP)])
    creds = {"port": ifbox.port, "timeout_s": 1, "retries": 0, "community": SECRET}
    dev = await make_device(admin, name="rp-apply", host=ifbox.ip, snmp_credentials=creds)
    did = dev["id"]
    r = await admin.post(
        f"/api/devices/{did}/apply-template", json={"template_id": TID_IF, "interfaces": [1]}
    )
    assert r.status_code == 200, r.text
    s1 = (await _ifs(rt, did))[1]
    # eth1 1 -> 12, a new port eth3 at ifIndex 1; an apply before any poll
    await ifbox.serve([(1, "eth3", ETH, UP), (12, "eth1", ETH, UP)])
    r = await admin.post(
        f"/api/devices/{did}/apply-template", json={"template_id": TID_IF, "interfaces": [1, 12]}
    )
    assert r.status_code == 200, r.text
    ifs = await _ifs(rt, did)
    assert set(ifs) == {1, 12} and ifs[12].id == s1.id
    assert ifs[12].item_key == '["snmp_interface",12]'
    assert ifs[1].link_id == s1.link_id and ifs[1].item_key == '["snmp_interface",1]'


def test_no_flap_input_after_a_device_level_move() -> None:
    from types import SimpleNamespace

    from netmon.poller.processor import _oper_transition
    from netmon.poller.types import EvaluatedResult

    sensor = SimpleNamespace(
        type="snmp_interface", config={"if_index": 2}, device_id=1, state={"if_moved": 2}
    )
    row = SimpleNamespace(last_value=2.0)  # the other port's last value
    chan = SimpleNamespace(key="oper_status", value=1.0)
    ev = EvaluatedResult(True, "up", "", 1.0, None, [chan], None, None)  # type: ignore[arg-type]
    assert _oper_transition(sensor, {"oper_status": row}, ev) is None  # type: ignore[arg-type]
    sensor.state = {}
    assert _oper_transition(sensor, {"oper_status": row}, ev) == (1, 2, True, None)  # type: ignore[arg-type]
