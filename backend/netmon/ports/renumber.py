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

[1.11, migration 0054] Those rows also carry the port's name (`if_name`) and, while the port is
absent, when it was last seen (`if_last_seen`). A port absent from the previous run and back
under another ifIndex gets them back by name (`remembered_moves`: a unique name only, after the
1.10 moves of the run); a row of another named port it would displace in a one-row-per-ifIndex
table is parked (negative ifIndex, never deleted) until its own port is back (`_plan_slots`);
`refresh_names` keeps the names and `if_last_seen` current; `remembered` lists what is kept for
absent ports (`GET /api/devices/{id}/ports`).

`after_commit` re-keys the in-memory flapping tracker (counted transitions, the flapping state,
the alert suppression, the open episode). Running it again changes nothing (the next run sees
every port at its own ifIndex): idempotent.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable, Mapping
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


# ------------------------------------------------------------------ [1.11] remembered ports
# A row's destination: ("snap", the 1.10 move of its whole ifIndex), ("mem", its remembered port
# came back under another ifIndex) or None (it stays).
Mem = Mapping[tuple[int, str], int]


def remembered_moves(
    prev: Mapping[int, str],
    stored: Iterable[tuple[int, str]],
    names: Names,
    moves: Mapping[int, int],
) -> dict[tuple[int, str], int]:
    """[1.11] (ifIndex, remembered name) -> the new ifIndex of a port that was absent from the
    previous inventory run and is back under another ifIndex. `stored`: the (ifIndex, name)
    pairs the device's rows remember (`stored_names`); `prev` / `names` / `moves` as for
    `port_moves` (the 1.10 moves of this run). A name is re-attached only when:

    - it is not a port of the previous snapshot (a port seen in the last run follows the 1.10
      rule, `port_moves`), and no interface answers it at the row's own ifIndex now;
    - exactly one interface answers it now (ifName first, then ifDescr; `if_identity.resolve`);
    - that ifIndex is no 1.10 move's target, no port of the previous snapshot stays there by name,
      and no other remembered name resolves to it.

    Otherwise the rows keep their ifIndex (today's behaviour) and stay remembered."""
    seen = {(n or "").strip() for n in prev.values()} - {""}
    stays = {i for i, n in prev.items() if n and i in names and matches(n.strip(), *names[i])}
    taken = set(moves.values())
    cand: dict[tuple[int, str], int] = {}
    for idx, raw in set(stored):
        name = (raw or "").strip()
        if not name or name in seen:
            continue
        if idx in names and matches(name, *names[idx]):
            continue  # back at its own ifIndex: nothing to move
        target = resolve(name, names)
        if target is None or target == idx or target in stays or target in taken:
            continue
        cand[(idx, name)] = target
    by_target: dict[int, set[str]] = {}
    for (_i, name), t in cand.items():
        by_target.setdefault(t, set()).add(name)
    return {k: t for k, t in cand.items() if len(by_target[t]) == 1}


def _dest(
    idx: int, name: str | None, prev: Mapping[int, str], moves: Mapping[int, int], mem: Mem
) -> tuple[int, str | None]:
    n = (name or "").strip()
    if idx in moves and (not n or n == (prev.get(idx) or "").strip()):
        return moves[idx], "snap"  # a row remembered for another port stays (it is not this port's)
    if n and (idx, n) in mem:
        return mem[(idx, n)], "mem"
    return idx, None


def _plan_slots(
    items: dict[Any, dict[str, Any]], scope: Any, park_named: bool
) -> tuple[dict[Any, Any], set[Any], set[Any]]:
    """Unique slots (a PK or unique key): `items` id -> {"slot", "dest", "kind", "name"}; `scope`
    maps an item and a slot to its unique key. -> (id -> final slot, ids deleted, ids parked).

    One row per key: a row that arrives where another stays displaces it as in 1.10 (a 1.10 move
    replaces an unnamed row) or, [1.11] when the staying row is remembered for another port, the
    staying row is parked (`park_named`; never deleted) or the arrival refused (it stays, as
    today). A remembered arrival onto an unnamed row, or two rows arriving at one key, is
    refused."""
    final = {k: v["dest"] for k, v in items.items()}
    drop: set[Any] = set()
    park: set[Any] = set()
    for _ in range(len(items) + 1):
        occ: dict[Any, list[Any]] = {}
        for k, v in items.items():
            if k not in drop and k not in park:
                occ.setdefault(scope(v, final[k]), []).append(k)
        clash = next((ks for ks in occ.values() if len(ks) > 1), None)
        if clash is None:
            break
        movers = [k for k in clash if final[k] != items[k]["slot"]]
        stayers = [k for k in clash if final[k] == items[k]["slot"]]
        if len(movers) != 1 or len(stayers) != 1:
            for k in movers:
                final[k] = items[k]["slot"]  # refused: it stays
            continue
        (m,), (st,) = movers, stayers
        if items[st]["name"] and items[st]["name"] != items[m]["name"]:
            if park_named:
                park.add(st)
            else:
                final[m] = items[m]["slot"]
        elif items[m]["kind"] == "snap":
            drop.add(st)  # 1.10: a row of a port no interface answers is replaced
        else:
            final[m] = items[m]["slot"]
    return final, drop, park


async def _move_rows(
    session: Any,
    table: str,
    cols: tuple[str, ...],
    d: int,
    moves: Mapping[int, int],
    prev: Mapping[int, str],
    mem: Mem,
    prev_at: Mapping[int, Any],
    now: Any,
) -> dict[str, int]:
    rows = (
        await session.execute(
            text(  # noqa: S608 (fixed table / column names)
                f"SELECT if_index, if_name, if_last_seen, {', '.join(cols)} FROM {table} "
                "WHERE device_id = :d"
            ),
            {"d": d},
        )
    ).mappings()
    rows = {int(r["if_index"]): dict(r) for r in rows}
    items = {}
    for i, r in rows.items():
        dest, kind = _dest(i, r["if_name"], prev, moves, mem)
        items[i] = {"slot": i, "dest": dest, "kind": kind, "name": (r["if_name"] or "").strip()}
    final, drop, park = _plan_slots(items, lambda _v, slot: slot, park_named=True)
    out = {"moved": 0, "reattached": 0, "parked": len(park)}
    put: list[dict[str, Any]] = []
    spot = min([*rows, 0]) - 1
    for i in sorted(park):  # [1.11] kept (never applied to a port) until its port is back
        r = rows[i]
        seen = r["if_last_seen"] or (
            prev_at.get(i) if (prev.get(i) or "").strip() == items[i]["name"] else None
        )
        put.append({**r, "d": d, "i": spot, "if_last_seen": seen or now})
        spot -= 1
    for i, r in rows.items():
        if i in drop or i in park or final[i] == i:
            continue
        mem_move = items[i]["kind"] == "mem"
        out["reattached" if mem_move else "moved"] += 1
        put.append({**r, "d": d, "i": final[i], **({"if_last_seen": None} if mem_move else {})})
    src = sorted({*drop, *park, *(i for i in rows if final[i] != i)})
    if not src:
        return out
    await session.execute(
        text(f"DELETE FROM {table} WHERE device_id = :d AND if_index = ANY(:src)"),  # noqa: S608
        {"d": d, "src": src},
    )
    if put:
        allc = (*cols, "if_name", "if_last_seen")
        await session.execute(
            text(  # noqa: S608
                f"INSERT INTO {table} (device_id, if_index, {', '.join(allc)}) VALUES (:d, :i, "
                + ", ".join(f":{c}" for c in allc)
                + ") ON CONFLICT (device_id, if_index) DO UPDATE SET "
                + ", ".join(f"{c} = EXCLUDED.{c}" for c in allc)
            ),
            [{k: p[k] for k in ("d", "i", *allc)} for p in put],
        )
    return out


async def _move_links(
    session: Any, d: int, moves: Mapping[int, int], prev: Mapping[int, str], mem: Mem
) -> tuple[int, int]:
    """Both ends of the device's topology links (no unique key on the ifIndex: no conflict)."""
    moved = reattached = 0
    for side in ("a", "b"):
        rows = (
            await session.execute(
                text(  # noqa: S608
                    f"SELECT id, {side}_if_index AS i, {side}_if_name AS n FROM topology_links "
                    f"WHERE {side}_device_id = :d AND {side}_if_index IS NOT NULL"
                ),
                {"d": d},
            )
        ).all()
        ups = []
        for r in rows:
            dest, kind = _dest(int(r.i), r.n, prev, moves, mem)
            if dest != r.i:
                ups.append((int(r.id), dest, kind == "mem"))
                moved += kind == "snap"
                reattached += kind == "mem"
        if ups:
            await session.execute(
                text(  # noqa: S608
                    f"UPDATE topology_links t SET {side}_if_index = x.new, {side}_if_last_seen = "
                    f"CASE WHEN x.mem THEN NULL ELSE t.{side}_if_last_seen END FROM "
                    "unnest(CAST(:ids AS integer[]), CAST(:dst AS integer[]), "
                    "CAST(:mem AS boolean[])) AS x(id, new, mem) WHERE t.id = x.id"
                ),
                {
                    "ids": [u[0] for u in ups],
                    "dst": [u[1] for u in ups],
                    "mem": [u[2] for u in ups],
                },
            )
    return moved, reattached


# the conditions keyed by the ifIndex: the flap condition and the Link-down rule conditions
COND_WHERE = (
    "c.sensor_id IN (SELECT id FROM sensors WHERE device_id = :d "
    "AND type IN ('port_flap', 'trap')) AND (c.source = 'flap' OR c.rule_id IN "
    "(SELECT id FROM event_rules WHERE kind = 'trap' AND key_varbind_oid = :oid)) "
    "AND c.key ~ '^[0-9]{1,9}$'"
)


async def _move_conditions(
    session: Any, d: int, moves: Mapping[int, int], prev: Mapping[int, str], mem: Mem
) -> tuple[int, int]:
    """Unique per (sensor, source, rule, key). A condition is a live state, not a setting: a
    1.10 move replaces the condition at its target as in 1.10; a remembered one never displaces
    another (refused: it stays)."""
    rows = (
        await session.execute(
            text(
                "SELECT c.id, c.sensor_id, c.source, COALESCE(c.rule_id, 0) AS r, c.key, "
                "c.if_name FROM event_conditions c WHERE " + COND_WHERE
            ),
            {"d": d, "oid": IF_INDEX_OID},
        )
    ).all()
    items = {}
    for r in rows:
        dest, kind = _dest(int(r.key), r.if_name, prev, moves, mem)
        items[int(r.id)] = {"slot": int(r.key), "dest": dest, "kind": kind,
                            "name": (r.if_name or "").strip(),
                            "u": (int(r.sensor_id), str(r.source), int(r.r))}  # fmt: skip
    final, drop, _park = _plan_slots(items, lambda v, slot: (*v["u"], slot), park_named=False)
    ids = [k for k in items if k not in drop and final[k] != items[k]["slot"]]
    if drop:
        await session.execute(
            text("DELETE FROM event_conditions WHERE id = ANY(:ids)"), {"ids": sorted(drop)}
        )
    if not ids:
        return 0, 0
    # two steps through a temporary key (the unique key includes `key`: swaps)
    await session.execute(
        text("UPDATE event_conditions SET key = 'renumber:' || id WHERE id = ANY(:ids)"),
        {"ids": ids},
    )
    await session.execute(
        text(
            "UPDATE event_conditions c SET key = x.k, if_last_seen = CASE WHEN x.mem THEN NULL "
            "ELSE c.if_last_seen END FROM unnest(CAST(:ids AS bigint[]), CAST(:keys AS text[]), "
            "CAST(:mem AS boolean[])) AS x(id, k, mem) WHERE c.id = x.id"
        ),
        {
            "ids": ids,
            "keys": [str(final[k]) for k in ids],
            "mem": [items[k]["kind"] == "mem" for k in ids],
        },
    )
    snap = sum(1 for k in ids if items[k]["kind"] == "snap")
    return snap, len(ids) - snap


async def stored_names(session: Any, device_id: int) -> set[tuple[int, str]]:
    """[1.11] The (ifIndex, port name) pairs the device's rows remember: the overrides (parked
    ones included), both topology link ends, the ifIndex-keyed conditions and the flap
    episodes (`port_name`)."""
    rows = await session.execute(
        text(
            "SELECT if_index, if_name FROM port_kind_overrides WHERE device_id = :d "
            "AND if_name IS NOT NULL UNION SELECT if_index, if_name FROM "
            "port_importance_overrides WHERE device_id = :d AND if_name IS NOT NULL "
            "UNION SELECT a_if_index, a_if_name FROM topology_links WHERE a_device_id = :d "
            "AND a_if_index IS NOT NULL AND a_if_name IS NOT NULL "
            "UNION SELECT b_if_index, b_if_name FROM topology_links WHERE b_device_id = :d "
            "AND b_if_index IS NOT NULL AND b_if_name IS NOT NULL "
            "UNION SELECT CAST(c.key AS integer), c.if_name FROM event_conditions c WHERE "
            + COND_WHERE
            + " AND c.if_name IS NOT NULL UNION SELECT if_index, port_name FROM "
            "port_flap_episodes WHERE device_id = :d AND port_name <> ''"
        ),
        {"d": device_id, "oid": IF_INDEX_OID},
    )
    return {(int(r[0]), str(r[1])) for r in rows}


async def apply_moves(
    session: Any,
    device_id: int,
    moves: Mapping[int, int],
    prev: Mapping[int, str],
    mem: Mem | None = None,
    prev_at: Mapping[int, Any] | None = None,
    now: Any = None,
) -> dict[str, int]:
    """Re-point the device's ifIndex-keyed data (module docstring) in the caller's transaction:
    the 1.10 `moves` (whole ifIndexes) and [1.11] the remembered ports back under another
    ifIndex (`mem`, `remembered_moves`). Returns counts by kind (for the log and the tests)."""
    mem = dict(mem or {})
    if not moves and not mem:
        return {}
    m = dict(moves)
    out: dict[str, int] = {}
    for kind, table, col in (
        ("kind", "port_kind_overrides", "kind"),
        ("importance", "port_importance_overrides", "important"),
    ):
        got = await _move_rows(session, table, (col, "updated_at", "updated_by"), device_id, m,
                               prev, mem, prev_at or {}, now)  # fmt: skip
        out[kind] = got["moved"]
        out[f"{kind}_reattached"] = got["reattached"]
        out[f"{kind}_parked"] = got["parked"]
    out["links"], out["links_reattached"] = await _move_links(session, device_id, m, prev, mem)
    out["conditions"], out["conditions_reattached"] = await _move_conditions(
        session, device_id, m, prev, mem
    )
    src = [*m, *(i for i, _n in mem)]
    dst = [*m.values(), *mem.values()]
    names = [prev.get(o) or "" for o in m] + [n for _i, n in mem]
    res = await session.execute(
        text(
            "UPDATE port_flap_episodes p SET if_index = x.new FROM unnest(CAST(:src AS integer[]), "
            "CAST(:dst AS integer[]), CAST(:names AS text[])) AS x(old, new, name) "
            "WHERE p.device_id = :d AND p.if_index = x.old AND p.port_name = x.name"
        ),
        {"d": device_id, "src": src, "dst": dst, "names": names},
    )
    out["flap_episodes"] = res.rowcount or 0
    if m:
        log.info(
            "Device %s renumbered its interfaces: %d port(s) moved (%s); their settings follow "
            "them by name (%s)",
            device_id,
            len(m),
            ", ".join(f"{prev.get(o) or o}: {o}->{n}" for o, n in sorted(m.items())[:20]),
            ", ".join(f"{k} {v}" for k, v in out.items() if v) or "nothing stored on them",
        )
    if mem:
        log.info(
            "Device %s: %d port(s) not seen in the previous inventory run are back under another "
            "ifIndex (%s); what was remembered for them follows them by name (%s)",
            device_id,
            len(mem),
            ", ".join(f"{n}: {o}->{t}" for (o, n), t in sorted(mem.items())[:20]),
            ", ".join(f"{k} {v}" for k, v in out.items() if v) or "nothing stored on them",
        )
    return out


def _named(
    idx: int,
    name: str | None,
    last: Any,
    names: Names,
    prev: Mapping[int, str],
    prev_at: Mapping[int, Any],
    now: Any,
) -> tuple[str | None, Any]:
    """[1.11] A row's (if_name, if_last_seen) after a run: an unnamed row at a port gets the
    port's name; a named row whose port answers at its ifIndex is seen (no `if_last_seen`); a
    named row whose port is absent is remembered since the last run that saw it."""
    n = (name or "").strip()
    row = names.get(idx)
    if not n:
        here = ((row[0] or row[1]) if row is not None else "").strip()[:255]
        return (here or name), last
    if row is not None and matches(n, *row):
        return name, None
    if last is None:
        seen = prev_at.get(idx) if (prev.get(idx) or "").strip() == n else None
        return name, seen or now
    return name, last


async def refresh_names(
    session: Any,
    device_id: int,
    names: Names,
    prev: Mapping[int, str],
    prev_at: Mapping[int, Any],
    now: Any,
) -> int:
    """[1.11] After the moves of a run whose ifXTable read did not fail: the names and
    `if_last_seen` of the device's rows (`_named`). Only changed rows are written."""
    n = 0
    for table in ("port_kind_overrides", "port_importance_overrides"):
        rows = (
            await session.execute(
                text(  # noqa: S608
                    f"SELECT if_index, if_name, if_last_seen FROM {table} WHERE device_id = :d "
                    "AND if_index > 0"
                ),
                {"d": device_id},
            )
        ).all()
        ups = []
        for r in rows:
            got = _named(int(r.if_index), r.if_name, r.if_last_seen, names, prev, prev_at, now)
            if got != (r.if_name, r.if_last_seen):
                ups.append({"d": device_id, "i": int(r.if_index), "n": got[0], "s": got[1]})
        if ups:
            await session.execute(
                text(  # noqa: S608
                    f"UPDATE {table} SET if_name = :n, if_last_seen = :s WHERE device_id = :d "
                    "AND if_index = :i"
                ),
                ups,
            )
            n += len(ups)
    for side in ("a", "b"):
        rows = (
            await session.execute(
                text(  # noqa: S608
                    f"SELECT id, {side}_if_index AS i, {side}_if_name AS n, {side}_if_last_seen "
                    f"AS s FROM topology_links WHERE {side}_device_id = :d AND {side}_if_index "
                    "IS NOT NULL"
                ),
                {"d": device_id},
            )
        ).all()
        ups = []
        for r in rows:
            got = _named(int(r.i), r.n, r.s, names, prev, prev_at, now)
            if got != (r.n, r.s):
                ups.append({"id": int(r.id), "n": got[0], "s": got[1]})
        if ups:
            await session.execute(
                text(  # noqa: S608
                    f"UPDATE topology_links SET {side}_if_name = :n, {side}_if_last_seen = :s "
                    "WHERE id = :id"
                ),
                ups,
            )
            n += len(ups)
    rows = (
        await session.execute(
            text(
                "SELECT c.id, c.key, c.if_name, c.if_last_seen FROM event_conditions c WHERE "
                + COND_WHERE
            ),
            {"d": device_id, "oid": IF_INDEX_OID},
        )
    ).all()
    ups = []
    for r in rows:
        got = _named(int(r.key), r.if_name, r.if_last_seen, names, prev, prev_at, now)
        if got != (r.if_name, r.if_last_seen):
            ups.append({"id": int(r.id), "n": got[0], "s": got[1]})
    if ups:
        await session.execute(
            text("UPDATE event_conditions SET if_name = :n, if_last_seen = :s WHERE id = :id"), ups
        )
        n += len(ups)
    return n


async def remembered(session: Any, device_id: int) -> list[dict[str, Any]]:
    """[1.11] What is remembered for the device's ports that are absent now (`if_last_seen`
    set) or parked: one item per remembered port name, for `GET /api/devices/{id}/ports`."""
    out: dict[str, dict[str, Any]] = {}

    def item(name: str, idx: int | None, seen: Any) -> dict[str, Any]:
        it = out.setdefault(name, {"name": name, "if_index": None, "last_seen": None,
                                   "connected_kind": None, "important": None, "links": 0,
                                   "conditions": 0})  # fmt: skip
        if idx is not None and idx > 0 and it["if_index"] is None:
            it["if_index"] = idx
        if seen is not None and (it["last_seen"] is None or seen > it["last_seen"]):
            it["last_seen"] = seen
        return it

    rows = await session.execute(
        text(
            "SELECT if_index, if_name, if_last_seen, kind FROM port_kind_overrides WHERE "
            "device_id = :d AND if_name IS NOT NULL AND (if_last_seen IS NOT NULL OR "
            "if_index < 0)"
        ),
        {"d": device_id},
    )
    for r in rows:
        item(r.if_name, r.if_index, r.if_last_seen)["connected_kind"] = r.kind
    rows = await session.execute(
        text(
            "SELECT if_index, if_name, if_last_seen, important FROM port_importance_overrides "
            "WHERE device_id = :d AND if_name IS NOT NULL AND (if_last_seen IS NOT NULL OR "
            "if_index < 0)"
        ),
        {"d": device_id},
    )
    for r in rows:
        item(r.if_name, r.if_index, r.if_last_seen)["important"] = bool(r.important)
    for side in ("a", "b"):
        rows = await session.execute(
            text(  # noqa: S608
                f"SELECT {side}_if_index AS i, {side}_if_name AS n, {side}_if_last_seen AS s "
                f"FROM topology_links WHERE {side}_device_id = :d AND {side}_if_last_seen IS NOT "
                f"NULL AND {side}_if_name IS NOT NULL"
            ),
            {"d": device_id},
        )
        for r in rows:
            item(r.n, r.i, r.s)["links"] += 1
    rows = await session.execute(
        text(
            "SELECT c.key, c.if_name, c.if_last_seen FROM event_conditions c WHERE "
            + COND_WHERE
            + " AND c.if_last_seen IS NOT NULL AND c.if_name IS NOT NULL"
        ),
        {"d": device_id, "oid": IF_INDEX_OID},
    )
    for r in rows:
        item(r.if_name, int(r.key), r.if_last_seen)["conditions"] += 1
    return sorted(out.values(), key=lambda x: x["name"])


def after_commit(rt: Any, device_id: int, moves: Mapping[int, int]) -> None:
    """In-memory state keyed by (device, ifIndex), after the transaction committed. Only the
    1.10 moves re-key the flapping tracker (a whole ifIndex moved); [1.11] a remembered port that
    is back had no state of its own (absent), so only the cached port data is dropped."""
    flapping = getattr(rt, "flapping", None)
    if moves and flapping is not None and hasattr(flapping, "renumber"):
        flapping.renumber(device_id, moves)
    ingest = getattr(rt, "ingest", None)
    if ingest is not None:
        ingest.ports.pop(device_id, None)
