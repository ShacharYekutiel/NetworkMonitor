"""[infra-S6/S7] Members confirm (`POST /api/infra/exchange/{bid}/members` and
`POST /api/infra/sharepoint/{bid}/members`) against a concurrent `DELETE /api/groups/{id}` of
the group a `create` item goes to. The create never ends in a foreign-key 500 or a 40P01.

`DELETE /api/groups/{id}` takes its subtree's groups FOR UPDATE, then **deletes** the devices
in them (cascade; it never reassigns them) and the groups. The members confirm takes the
create groups FOR KEY SHARE (`exchange.org.check_create_groups` → `locks.share_groups`, lock
order step 1) before it writes a device.

Deterministic, no sleep: one side is held at a known point by a gate (the delete after its
group FOR UPDATE, at its `load_inventory`; the create around `check_create_groups`), the other
side is seen waiting for a row lock in `pg_stat_activity` (the per-test database), then the gate
opens. The four cases, for both endpoints:

- `delete_first`: the delete holds the group; the create waits for it, then gets `422
  validation_error` at `["body","items",0,"group_id"]`; nothing written.
- `create_first`: the create holds the group FOR KEY SHARE (checked with `FOR UPDATE NOWAIT`
  from a third connection) before it writes; the delete waits; a third connection's FOR KEY
  SHARE keeps the delete waiting after the create's commit, so the new device is seen in that
  group; then the delete goes on (204) and deletes it with the group (its cascade).
- `delete_first_parent_inside` / `create_first_parent_inside`: the organisation / farm device
  is in a child group of the deleted group. Delete first: the parent device and its binding are
  gone, `404`. Create first (held before `check_create_groups`, after the binding lookup): the
  create succeeds, then the delete removes everything. This is the case where the binding
  lookup's locks (the parent device's group, its device, its binding) were taken before the
  create group's: delete holds the group and waits for the child group, the create holds the
  child group and waits for the group — a 40P01 unless the create groups come first.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from netmon.api import groups as groups_api
from netmon.infra.exchange import org as xorg
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.grouping_helpers import q
from tests.test_infra_delete_lock_order import Gate, _waits
from tests.test_infra_exchange_org import _org, infra, no_wire  # noqa: F401
from tests.test_infra_sharepoint_farm import F1, _bound_farm

pytestmark = requires_db

DELETE_WAITS = "SELECT id FROM groups WHERE id IN (WITH RECURSIVE%"
CREATE_WAITS = "SELECT id FROM groups WHERE id = ANY%"
TIMEOUT = 30


class Side:
    """One endpoint: the parent device, the URL and the body of one `create` item."""

    def __init__(self, parent: int, url: str, name: str, extra: dict[str, Any]) -> None:
        self.parent, self.url, self.name, self.extra = parent, url, name, extra

    def body(self, group_id: int) -> dict[str, Any]:
        item = {"server": self.name, "action": "create", "group_id": group_id}
        return {"items": [item], **self.extra}


async def _exchange(rt: Runtime, c: httpx.AsyncClient, tag: str) -> Side:
    o = await _org(rt, c, tag)
    return Side(o["org"]["id"], f"/api/infra/exchange/{o['binding']}/members", f"EX2-{tag}", {})


async def _sharepoint(rt: Runtime, c: httpx.AsyncClient, tag: str) -> Side:
    farm, bid = await _bound_farm(rt, c, tag, F1)
    name = f"new-{tag}.corp.example"
    return Side(farm["id"], f"/api/infra/sharepoint/{bid}/members", name, {"add_by_name": [name]})


ENDPOINTS: dict[str, Callable[[Runtime, httpx.AsyncClient, str], Awaitable[Side]]] = {
    "exchange": _exchange,
    "sharepoint": _sharepoint,
}


def hold_group_delete(monkeypatch: pytest.MonkeyPatch) -> Gate:
    """`DELETE /api/groups/{id}` waits after its subtree's FOR UPDATE (at `load_inventory`),
    before it deletes anything."""
    gate = Gate()
    real = groups_api.load_inventory

    async def held(*a: Any, **kw: Any) -> Any:
        if not gate.used:
            await gate.hold()
        return await real(*a, **kw)

    monkeypatch.setattr(groups_api, "load_inventory", held)
    return gate


def hold_create(monkeypatch: pytest.MonkeyPatch, *, after: bool) -> Gate:
    """The members confirm waits just before (`after=False`) or just after its
    `check_create_groups` — both modules look it up in `exchange.org` at call time."""
    gate = Gate()
    real = xorg.check_create_groups

    async def held(*a: Any, **kw: Any) -> Any:
        if not after:
            await gate.hold()
        out = await real(*a, **kw)
        if after:
            await gate.hold()
        return out

    monkeypatch.setattr(xorg, "check_create_groups", held)
    return gate


async def _key_share_held(rt: Runtime, gid: int) -> bool:
    """True when another transaction holds a lock on the group row (FOR UPDATE NOWAIT fails)."""
    async with rt.sessionmaker() as s:
        try:
            await s.execute(
                text("SELECT id FROM groups WHERE id = :g FOR UPDATE NOWAIT"), {"g": gid}
            )
        except DBAPIError as e:
            assert getattr(e.orig, "sqlstate", None) == "55P03", e  # lock_not_available
            return True
        finally:
            await s.rollback()
    return False


async def _gather(*tasks: Awaitable[Any]) -> list[Any]:
    return await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), TIMEOUT)


def _no_500(*responses: Any) -> None:
    for r in responses:
        assert not isinstance(r, BaseException), repr(r)
        assert r.status_code < 500, r.text
        assert "deadlock" not in r.text.lower() and "foreign" not in r.text.lower(), r.text


@pytest.mark.parametrize("endpoint", list(ENDPOINTS))
@pytest.mark.parametrize(
    "case",
    ["delete_first", "create_first", "delete_first_parent_inside", "create_first_parent_inside"],
)
async def test_members_create_vs_group_delete(
    rt: Runtime,
    infra: httpx.AsyncClient,  # noqa: F811
    no_wire: list[Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    case: str,
) -> None:
    c = infra
    tag = f"{endpoint[:2]}{case.replace('_', '')[:14]}"
    side = await ENDPOINTS[endpoint](rt, c, tag)
    # the group the create item goes to; the parent device in it or in a child of it
    gid = (await c.post("/api/groups", json={"name": f"grp-{tag}"})).json()["id"]
    inside = case.endswith("_parent_inside")
    if inside:
        child = await c.post("/api/groups", json={"name": f"child-{tag}", "parent_id": gid})
        assert child.status_code in (200, 201), child.text
        pgid = child.json()["id"]
        assert pgid > gid  # the delete locks gid first (ascending ids), then the child
    else:
        pgid = (await c.post("/api/groups", json={"name": f"parent-{tag}"})).json()["id"]
    r = await c.patch(f"/api/devices/{side.parent}", json={"group_id": pgid})
    assert r.status_code == 200, r.text

    async def created() -> list[dict[str, Any]]:
        return await q(rt, "SELECT id, group_id FROM devices WHERE name = :n", n=side.name)

    async def members() -> list[dict[str, Any]]:
        return await q(
            rt,
            "SELECT from_device_id FROM infra_relations WHERE to_device_id = :p "
            "AND kind = 'member_of'",
            p=side.parent,
        )

    if case.startswith("delete_first"):
        gate = hold_group_delete(monkeypatch)
        delete = asyncio.create_task(c.delete(f"/api/groups/{gid}"))
        await asyncio.wait_for(gate.reached.wait(), TIMEOUT)
        create = asyncio.create_task(c.post(side.url, json=side.body(gid)))
        await _waits(rt, CREATE_WAITS, timeout=TIMEOUT)  # the create waits for the group lock
        gate.released.set()
        d, r = await _gather(delete, create)
        _no_500(d, r)
        assert d.status_code == 204, d.text
        assert await q(rt, "SELECT id FROM groups WHERE id = :g", g=gid) == []
        if inside:  # the parent device (and its binding) went with the group
            assert r.status_code == 404, r.text
        else:
            assert r.status_code == 422, r.text
            err = r.json()["error"]
            assert err["code"] == "validation_error", err
            assert err["details"][0]["loc"] == ["body", "items", 0, "group_id"], err
            assert await members() == []
        assert await created() == []  # nothing written
    else:
        gate = hold_create(monkeypatch, after=not inside)
        create = asyncio.create_task(c.post(side.url, json=side.body(gid)))
        await asyncio.wait_for(gate.reached.wait(), TIMEOUT)
        holder = None
        if not inside:
            # the share lock is taken before any write (no device row yet)
            assert await _key_share_held(rt, gid)
            assert await created() == []
            # a third transaction's FOR KEY SHARE keeps the delete waiting after the create
            holder = rt.sessionmaker()
            await holder.execute(
                text("SELECT id FROM groups WHERE id = :g FOR KEY SHARE"), {"g": gid}
            )
        delete = asyncio.create_task(c.delete(f"/api/groups/{gid}"))
        await _waits(rt, DELETE_WAITS, timeout=TIMEOUT)  # the delete waits for the group
        gate.released.set()
        if holder is not None:
            (r,) = await _gather(create)
            _no_500(r)
            assert r.status_code == 200, r.text
            assert r.json()["created"] == 1, r.text
            (dev,) = await created()
            assert dev["group_id"] == gid  # the device is in that group
            assert [m["from_device_id"] for m in await members()] == [dev["id"]]
            assert not delete.done()
            await holder.rollback()
            await holder.close()
            (d,) = await _gather(delete)
        else:
            r, d = await _gather(create, delete)
            _no_500(r)
            assert r.status_code == 200, r.text
            assert r.json()["created"] == 1, r.text
        _no_500(d)
        assert d.status_code == 204, d.text
        # the group delete deletes the devices in its subtree (cascade), the new one too
        assert await q(rt, "SELECT id FROM groups WHERE id = :g", g=gid) == []
        assert await created() == []
        if inside:
            assert await q(rt, "SELECT id FROM devices WHERE id = :d", d=side.parent) == []
        else:
            assert await members() == []
            assert await q(rt, "SELECT id FROM devices WHERE id = :d", d=side.parent) != []
    await rt.drain()
    assert no_wire == []


async def test_lock_device_roots_with_no_devices_locks_the_extra_groups(
    rt: Runtime,
    infra: httpx.AsyncClient,  # noqa: F811
) -> None:
    """`services.sensors.lock_device_roots(session, [], group_ids)`: no device, but the extra
    groups are still locked FOR KEY SHARE (the early-return branch); without them nothing is."""
    from netmon.services.sensors import lock_device_roots

    gid = (await infra.post("/api/groups", json={"name": "grp-noroot"})).json()["id"]
    async with rt.sessionmaker() as s:
        assert await lock_device_roots(s, [], [gid]) == set()
        assert await _key_share_held(rt, gid)  # held while the transaction is open
        await s.rollback()
    assert not await _key_share_held(rt, gid)
    async with rt.sessionmaker() as s:
        assert await lock_device_roots(s, [], ()) == set()
        assert not await _key_share_held(rt, gid)  # no extra groups: nothing locked
        await s.rollback()
