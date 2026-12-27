"""[1.10 fix] What the user set on a port follows the port by name when the device renumbers its
interfaces (a stack member or module added, a reboot, a stack re-election).

The port inventory run (`netmon.ports.runner`) is the one place that re-points: it holds the
previous snapshot (`switch_ports`: ifIndex -> the port's name) and the fresh walk (ifIndex ->
ifName, ifDescr). The rule is the one of `netmon.services.if_identity` (interface sensors):

- a port **stays at its ifIndex** when it has no name, or the port now at that ifIndex answers
  its name (ifName or ifDescr);
- otherwise, when exactly one interface answers the name (ifName first, then ifDescr) and no
  other port of the previous snapshot had the same name, the port **moved** to that ifIndex;
- a name that no interface (or several) answers: today's behaviour (the ifIndex), and nothing
  moves onto an ifIndex whose own port stays there by name.

`port_moves` computes the full mapping first (old ifIndex -> new ifIndex), so two ports that swap
indexes, or a cycle, move once each. `apply_moves` re-points, in the run's transaction (the
device row is locked FOR UPDATE by the run, like the per-port writes lock it FOR KEY SHARE):

- `port_kind_overrides`, `port_importance_overrides` (rows taken out, then put at the new
  ifIndex; a row a moved port lands on belonged to a port no interface answers any more: the
  moved port's row replaces it);
- both ends of `topology_links` on the device (manual links are never rebuilt by a topology
  refresh; discovered ones would be at the next refresh: re-pointed now so the port list, the map
  and the assistant agree at once);
- the flap condition (`event_conditions` source `flap`) and the ifIndex-keyed Link-down
  conditions of the device's `trap` sensor;
- `port_flap_episodes` of the port (rows recorded under the same port name), so the reports
  keep the port's flapping history together.

`after_commit` re-keys the in-memory flapping tracker (counted transitions, the flapping state,
the alert suppression, the open episode). Running it again changes nothing (the next run sees
every port at its own ifIndex): idempotent.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Mapping
from typing import Any

from sqlalchemy import text

from netmon.services.if_identity import Names, matches, resolve

log = logging.getLogger("netmon.ports")

IF_INDEX_OID = "1.3.6.1.2.1.2.2.1.1"  # ifIndex: the key varbind of the Link-down rules


def port_moves(prev: Mapping[int, str], names: Names) -> dict[int, int]:
    """old ifIndex -> new ifIndex of the ports that moved. `prev`: the previous snapshot's port
    names (ifName, else ifDescr) by ifIndex; `names`: the fresh walk, ifIndex -> (ifName,
    ifDescr)."""
    wanted = {idx: (n or "").strip() for idx, n in prev.items()}
    counts = Counter(n for n in wanted.values() if n)
    stays: set[int] = set()
    cand: dict[int, int] = {}
    for idx, name in wanted.items():
        row = names.get(idx)
        if not name or (row is not None and matches(name, *row)):
            stays.add(idx)
            continue
        if counts[name] != 1:
            continue  # two ports had this name: ifIndex identity
        target = resolve(name, names)
        if target is not None and target != idx:
            cand[idx] = target
    hits = Counter(cand.values())
    return {o: n for o, n in cand.items() if hits[n] == 1 and n not in stays}


def rekey_prev(prev: dict[int, dict[str, Any]], moves: Mapping[int, int]) -> dict[int, dict]:
    """The previous snapshot keyed by the ports' new ifIndexes (counter deltas, oper
    transitions): a moved port brings its row; an ifIndex a port left (and none came to) has no
    previous row."""
    if not moves:
        return prev
    out = {i: r for i, r in prev.items() if i not in moves}
    for old, new in moves.items():
        out[new] = {**prev[old], "if_index": new}
    return out


async def _move_rows(session: Any, table: str, cols: tuple[str, ...], d: int, moves: dict) -> int:
    rows = (
        await session.execute(
            text(  # noqa: S608 (fixed table / column names)
                f"DELETE FROM {table} WHERE device_id = :d AND if_index = ANY(:src) "
                f"RETURNING if_index, {', '.join(cols)}"
            ),
            {"d": d, "src": list(moves)},
        )
    ).mappings()
    params = [{**dict(r), "d": d, "i": moves[r["if_index"]]} for r in rows]
    if params:
        await session.execute(
            text(  # noqa: S608
                f"INSERT INTO {table} (device_id, if_index, {', '.join(cols)}) VALUES (:d, :i, "
                + ", ".join(f":{c}" for c in cols)
                + ") ON CONFLICT (device_id, if_index) DO UPDATE SET "
                + ", ".join(f"{c} = EXCLUDED.{c}" for c in cols)
            ),
            params,
        )
    return len(params)


async def apply_moves(
    session: Any, device_id: int, moves: Mapping[int, int], prev: Mapping[int, str]
) -> dict[str, int]:
    """Re-point the device's ifIndex-keyed data (module docstring) in the caller's transaction.
    Returns counts by kind (for the log and the tests)."""
    if not moves:
        return {}
    m = dict(moves)
    src, dst = list(m), [m[o] for o in m]
    out: dict[str, int] = {}
    out["kind"] = await _move_rows(
        session, "port_kind_overrides", ("kind", "updated_at", "updated_by"), device_id, m
    )
    out["importance"] = await _move_rows(
        session,
        "port_importance_overrides",
        ("important", "updated_at", "updated_by"),
        device_id,
        m,
    )
    links = 0
    for side in ("a", "b"):
        res = await session.execute(
            text(  # noqa: S608
                f"UPDATE topology_links t SET {side}_if_index = x.new "
                "FROM unnest(CAST(:src AS integer[]), CAST(:dst AS integer[])) AS x(old, new) "
                f"WHERE t.{side}_device_id = :d AND t.{side}_if_index = x.old"
            ),
            {"d": device_id, "src": src, "dst": dst},
        )
        links += res.rowcount or 0
    out["links"] = links
    # conditions keyed by the ifIndex: the flap condition and the Link-down rule conditions.
    # Two steps through a temporary key (the unique key includes `key`: swaps).
    cond_where = (
        "c.sensor_id IN (SELECT id FROM sensors WHERE device_id = :d "
        "AND type IN ('port_flap', 'trap')) AND (c.source = 'flap' OR c.rule_id IN "
        "(SELECT id FROM event_rules WHERE kind = 'trap' AND key_varbind_oid = :oid))"
    )
    keys = [str(o) for o in src]
    new_keys = [str(n) for n in dst]
    await session.execute(
        text(  # noqa: S608
            "DELETE FROM event_conditions c WHERE "
            + cond_where
            + " AND NOT (c.key = ANY(:src)) AND EXISTS (SELECT 1 FROM unnest(CAST(:src AS "
            "text[]), CAST(:dst AS text[])) AS x(old, new) JOIN event_conditions o ON "
            "o.key = x.old WHERE x.new = c.key AND o.sensor_id = c.sensor_id AND "
            "o.source = c.source AND COALESCE(o.rule_id, 0) = COALESCE(c.rule_id, 0))"
        ),
        {"d": device_id, "oid": IF_INDEX_OID, "src": keys, "dst": new_keys},
    )
    res = await session.execute(
        text(  # noqa: S608
            "UPDATE event_conditions c SET key = 'renumber:' || x.new "
            "FROM unnest(CAST(:src AS text[]), CAST(:dst AS text[])) AS x(old, new) "
            "WHERE " + cond_where + " AND c.key = x.old"
        ),
        {"d": device_id, "oid": IF_INDEX_OID, "src": keys, "dst": new_keys},
    )
    out["conditions"] = res.rowcount or 0
    if out["conditions"]:
        await session.execute(
            text(  # noqa: S608
                "UPDATE event_conditions c SET key = substr(c.key, 10) WHERE "
                + cond_where
                + " AND c.key LIKE 'renumber:%'"
            ),
            {"d": device_id, "oid": IF_INDEX_OID},
        )
    res = await session.execute(
        text(
            "UPDATE port_flap_episodes p SET if_index = x.new FROM unnest(CAST(:src AS integer[]), "
            "CAST(:dst AS integer[]), CAST(:names AS text[])) AS x(old, new, name) "
            "WHERE p.device_id = :d AND p.if_index = x.old AND p.port_name = x.name"
        ),
        {"d": device_id, "src": src, "dst": dst, "names": [prev.get(o) or "" for o in src]},
    )
    out["flap_episodes"] = res.rowcount or 0
    log.info(
        "Device %s renumbered its interfaces: %d port(s) moved (%s); their settings follow "
        "them by name (%s)",
        device_id,
        len(m),
        ", ".join(f"{prev.get(o) or o}: {o}->{n}" for o, n in sorted(m.items())[:20]),
        ", ".join(f"{k} {v}" for k, v in out.items() if v) or "nothing stored on them",
    )
    return out


def after_commit(rt: Any, device_id: int, moves: Mapping[int, int]) -> None:
    """In-memory state keyed by (device, ifIndex), after the transaction committed."""
    if not moves:
        return
    flapping = getattr(rt, "flapping", None)
    if flapping is not None and hasattr(flapping, "renumber"):
        flapping.renumber(device_id, moves)
    ingest = getattr(rt, "ingest", None)
    if ingest is not None:
        ingest.ports.pop(device_id, None)
