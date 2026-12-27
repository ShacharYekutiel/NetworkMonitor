"""[1.11 x 1.10 fix] Re-point a device's `snmp_interface` sensors to the ports they follow by name,
all at once (the one shared place for a device-level re-point).

The rule of which port a sensor follows is `services.if_identity.target_index`. Re-pointing one
sensor at a time (the poller's `config_update`) cannot move two linked sensors that swapped
ifIndex: each one's new item key (`["snmp_interface",N]`, unique per template link) is held by
the other. `plan` computes the moves of the whole device from one view of its interfaces
(ifIndex -> (ifName, ifDescr)); `apply` writes them in the caller's transaction, through
temporary item keys (`["snmp_interface_moving",<sensor id>]`, as interface discovery and the
keep-in-sync do), so a swap or a cycle never meets the unique (link_id, item_key) index halfway.
The index stays authoritative: a sensor whose new key is held by a sensor that does not move is
not moved (the poller then refuses its re-point, as before).

A moved sensor: `config.if_index` = the new ifIndex and, on a schema-1 link, `item_key` = the
new ifIndex's key; its counter baseline is dropped (`state`: the next poll starts a new one,
no rate across two ports) and `state.if_moved` marks the first poll after the move (no
oper-status transition from the other port's last value); its id, channels and history stay.
Running it again changes nothing (every sensor is at its port): idempotent.

Callers:
- the port inventory run (`netmon.ports.runner`, the device locked FOR UPDATE): every sensor of
  the device, from the run's ifName / ifDescr walk;
- the poller (`poller.processor`), when a sensor's re-point meets the key of another sensor of
  the link: only the chain of moves through that sensor, the other rows locked NOWAIT (a row
  busy elsewhere: the re-point is refused for this poll, as before);
- template apply (`templates.apply`), from its interface walk, before the new sensors are
  linked (a new sensor at an ifIndex a sensor left takes that ifIndex's key)."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from netmon.services.if_identity import Names, stored_index, target_index

log = logging.getLogger("netmon.if_repoint")

KEY_PREFIX = '["snmp_interface",'
MOVED_KEY = "if_moved"  # state: first poll after a device-level re-point
# poller state dropped on a move: the counter baseline and the re-point markers
DROP_STATE = (
    "t",
    "hc",
    "counter_bits",
    "in_octets",
    "out_octets",
    "in_errors",
    "out_errors",
    "if_name_miss",
    "if_repoint_blocked",
)


@dataclass
class Row:
    id: int
    link_id: int | None
    item_key: str | None
    config: dict[str, Any]
    state: dict[str, Any] | None = None


@dataclass
class Move:
    sensor_id: int
    old: int
    new: int
    new_key: str | None  # None: the sensor has no schema-1 interface item key (kept as it is)


def _keyed(r: Row) -> bool:
    return r.link_id is not None and str(r.item_key or "").startswith(KEY_PREFIX)


def _key(new: int) -> str:
    from netmon.links import keys

    return keys.schema1_key_text(("snmp_interface", int(new)))


def plan(rows: Iterable[Row], names: Names) -> dict[int, Move]:
    """Pure. sensor id -> its move, for the device's interface sensors `rows` on a device that
    answers `names`. A linked sensor moves only when its new key is free once the moves are
    made (held by no sensor that stays, wanted by no other mover)."""
    rows = list(rows)
    if not names:
        return {}
    cand: dict[int, Move] = {}
    for r in rows:
        old = stored_index(r.config)
        new = target_index(r.config, names)
        if old is None or new is None or new == old:
            continue
        cand[r.id] = Move(r.id, old, new, _key(new) if _keyed(r) else None)
    holder = {(r.link_id, str(r.item_key)): r.id for r in rows if r.link_id is not None}
    while True:
        wanted: dict[tuple[int | None, str], list[int]] = {}
        for r in rows:
            m = cand.get(r.id)
            if m is not None and m.new_key is not None:
                wanted.setdefault((r.link_id, m.new_key), []).append(r.id)
        bad = set()
        for k, ids in wanted.items():
            h = holder.get(k)
            if len(ids) > 1 or (h is not None and h not in cand):
                bad.update(ids)
        if not bad:
            return cand
        for i in bad:
            cand.pop(i, None)


def chain(moves: Mapping[int, Move], rows: Iterable[Row], start: int) -> dict[int, Move]:
    """The moves `start`'s move needs: the sensor holding its new key, the one holding that
    one's new key, ... (a swap: two; a cycle: all of it). {} when `start` does not move."""
    if start not in moves:
        return {}
    by_id = {r.id: r for r in rows}
    holder = {(r.link_id, str(r.item_key)): r.id for r in by_id.values() if r.link_id is not None}
    out: dict[int, Move] = {}
    todo = [start]
    while todo:
        sid = todo.pop()
        if sid in out:
            continue
        out[sid] = moves[sid]
        k = moves[sid].new_key
        if k is None:
            continue
        h = holder.get((by_id[sid].link_id, k))
        if h is not None and h in moves:
            todo.append(h)
    return out


async def load(session: Any, device_id: int, ids: list[int] | None = None) -> list[Row]:
    sql = (
        "SELECT id, link_id, item_key, config, state FROM sensors WHERE device_id = :d "
        "AND type = 'snmp_interface'"
    )
    params: dict[str, Any] = {"d": device_id}
    if ids is not None:
        sql += " AND id = ANY(:ids)"
        params["ids"] = ids
    return [
        Row(int(r.id), r.link_id, r.item_key, dict(r.config or {}), dict(r.state or {}))
        for r in await session.execute(text(sql + " ORDER BY id"), params)
    ]


async def _write(session: Any, rows: Mapping[int, Row], moves: Mapping[int, Move]) -> None:
    from netmon.poller.sensor_types import validate_config

    keyed = [m.sensor_id for m in moves.values() if m.new_key is not None]
    if keyed:
        await session.execute(
            text(
                "UPDATE sensors SET item_key = '[\"snmp_interface_moving\",' || id || ']' "
                "WHERE id = ANY(:ids)"
            ),
            {"ids": keyed},
        )
    params = []
    for m in moves.values():
        r = rows[m.sensor_id]
        config = validate_config("snmp_interface", {**r.config, "if_index": m.new})
        state = {k: v for k, v in (r.state or {}).items() if k not in DROP_STATE}
        state[MOVED_KEY] = m.new
        params.append(
            {
                "i": m.sensor_id,
                "c": json.dumps(config),
                "s": json.dumps(state),
                "k": m.new_key,
            }
        )
    await session.execute(
        text(
            "UPDATE sensors SET config = CAST(:c AS jsonb), state = CAST(:s AS jsonb), "
            "item_key = COALESCE(CAST(:k AS text), item_key) WHERE id = :i"
        ),
        params,
    )


def _log(device_id: int, moves: Mapping[int, Move], why: str) -> None:
    if moves:
        log.info(
            "Device %s renumbered its interfaces (%s): %d interface sensor(s) re-pointed by "
            "name (%s)",
            device_id,
            why,
            len(moves),
            ", ".join(f"#{m.sensor_id}: {m.old}->{m.new}" for m in list(moves.values())[:20]),
        )


async def apply(session: Any, device_id: int, names: Names, *, why: str) -> dict[int, Move]:
    """Every interface sensor of the device to the port it follows on a device answering
    `names`, in the caller's transaction (the caller holds the device: the port inventory run
    FOR UPDATE, template apply its roots). Returns the moves made."""
    if not names or not plan(await load(session, device_id), names):
        return {}  # the usual case: every sensor at its port, no row locked
    await session.execute(
        text(
            "SELECT id FROM sensors WHERE device_id = :d AND type = 'snmp_interface' "
            "ORDER BY id FOR NO KEY UPDATE"
        ),
        {"d": device_id},
    )
    rows = await load(session, device_id)  # as they are under the locks
    moves = plan(rows, names)
    if moves:
        await _write(session, {r.id: r for r in rows}, moves)
        _log(device_id, moves, why)
    return moves


async def apply_chain(
    session: Any, device_id: int, sensor_id: int, names: Names
) -> dict[int, Move] | None:
    """The poller's: the moves the re-point of `sensor_id` (whose row the caller holds) needs,
    written in a savepoint. None: not possible now (a sensor of the chain does not move, or its
    row is busy in another transaction); nothing written."""
    rows = await load(session, device_id)
    moves = chain(plan(rows, names), rows, sensor_id)
    if not moves:
        return None
    others = sorted(i for i in moves if i != sensor_id)
    try:
        async with session.begin_nested():
            if others:
                await session.execute(
                    text(
                        "SELECT id FROM sensors WHERE id = ANY(:ids) ORDER BY id "
                        "FOR NO KEY UPDATE NOWAIT"
                    ),
                    {"ids": others},
                )
            # under the locks: the same chain from the rows as they are now
            fresh = await load(session, device_id)
            again = chain(plan(fresh, names), fresh, sensor_id)
            if {k: (v.new, v.new_key) for k, v in again.items()} != {
                k: (v.new, v.new_key) for k, v in moves.items()
            }:
                return None
            await _write(session, {r.id: r for r in fresh}, again)
    except (IntegrityError, DBAPIError) as exc:
        log.info("sensor %s: device-level interface re-point not possible now: %s", sensor_id, exc)
        return None
    _log(device_id, moves, f"poll of sensor {sensor_id}")
    return moves
