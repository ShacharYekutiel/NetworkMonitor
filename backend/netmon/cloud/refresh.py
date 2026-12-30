"""[1.10] Pure plan of one inventory refresh of one (account, region) (architecture § 15.2.3).

Input: the rows stored now for that (account, region) and, per resource type, what this refresh
read (`TypeRead`: the projected rows, or that the call failed, or that it was truncated). Output:
what to write — upserts, rows to mark deleted, `missed` counters, change records, the IP index —
with these rules:

- a type whose call **failed** or was **truncated** changes nothing of its stored rows (never a
  deletion, never a `missed` increment, no change records);
- a resource missing from a successful, complete read gets `missed + 1`; at
  `MISSED_TO_DELETE` (2) consecutive misses it is marked deleted (`deleted_at`) — a deleted row
  that reappears is live again (`created` change, `deleted_at` cleared);
- the first successful read of a type for this (account, region) is the **baseline**: rows are
  written, no change records;
- change records come from `project.diff` of the stored and the new row (created / updated /
  deleted);
- the IP index is rebuilt from the live ENI rows plus the ENI rows that were already deleted and
  are still kept (so older flows keep their names, `lookup` § deleted_at)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from netmon.cloud import project
from netmon.cloud.lookup import ip_entries

MISSED_TO_DELETE = 2


@dataclass(frozen=True)
class Stored:
    """One stored `cloud_resources` row of this (account, region)."""

    row: project.Row
    missed: int = 0
    deleted_at: datetime | None = None


@dataclass(frozen=True)
class TypeRead:
    """What this refresh read for one type: `rows` (complete), or `error` (the AWS code), or
    `truncated` (the page cap stopped it)."""

    rows: tuple[project.Row, ...] = ()
    error: str | None = None
    truncated: bool = False

    @property
    def usable(self) -> bool:
        return self.error is None and not self.truncated


@dataclass
class Plan:
    upserts: list[project.Row] = field(default_factory=list)  # seen now: last_seen = now, missed 0
    missed: dict[tuple[str, str], int] = field(default_factory=dict)  # (type, id) -> new count
    deleted: list[tuple[str, str]] = field(default_factory=list)  # (type, id) -> deleted_at = now
    revived: list[tuple[str, str]] = field(default_factory=list)  # deleted_at cleared
    changes: list[tuple[str, str, str, dict[str, Any], project.Row]] = field(default_factory=list)
    baseline_types: list[str] = field(default_factory=list)  # first good read of these now
    errors: dict[str, str] = field(default_factory=dict)  # action -> AWS code
    truncated: list[str] = field(default_factory=list)  # types
    ip_rows: list[tuple[str, str, str]] = field(default_factory=list)  # (ip, eni_id, kind)


def plan(
    stored: Iterable[Stored],
    reads: Mapping[str, TypeRead],
    baseline_done: Iterable[str],
) -> Plan:
    """The writes of one refresh. `reads`: per type read this time (a type absent from `reads`
    was not attempted: unchanged). `baseline_done`: types whose baseline was already taken."""
    out = Plan()
    done = set(baseline_done)
    by_type: dict[str, dict[str, Stored]] = {}
    for s in stored:
        by_type.setdefault(s.row.type, {})[s.row.resource_id] = s
    for t, read in reads.items():
        if read.error is not None:
            out.errors[project.BY_TYPE[t].action] = read.error
            continue
        if read.truncated:
            out.truncated.append(t)
            continue
        old = by_type.get(t, {})
        baseline = t not in done
        if baseline:
            out.baseline_types.append(t)
        new_ids = set()
        for r in read.rows:
            new_ids.add(r.resource_id)
            prev = old.get(r.resource_id)
            out.upserts.append(r)
            if baseline:
                if prev is not None and prev.deleted_at is not None:
                    out.revived.append((t, r.resource_id))
                continue
            if prev is None or prev.deleted_at is not None:
                if prev is not None:
                    out.revived.append((t, r.resource_id))
                out.changes.append(("created", t, r.resource_id, {}, r))
                continue
            d = project.diff(t, prev.row, r)
            if d is not None:
                kind, change = d
                out.changes.append((kind, t, r.resource_id, change, r))
        for rid, prev in old.items():
            if rid in new_ids or prev.deleted_at is not None:
                continue
            n = prev.missed + 1
            if n >= MISSED_TO_DELETE:
                out.deleted.append((t, rid))
                if not baseline:
                    out.changes.append(("deleted", t, rid, {}, prev.row))
            else:
                out.missed[(t, rid)] = n
    # the IP index: ENIs seen now, plus the stored ENIs not refreshed (failed / truncated read or
    # not attempted) and the deleted ones still kept
    eni_read = reads.get("eni")
    if eni_read is not None and eni_read.usable:
        live = list(eni_read.rows)
        kept_deleted = [
            s.row
            for s in by_type.get("eni", {}).values()
            if s.deleted_at is not None or (s.row.type, s.row.resource_id) in set(out.deleted)
        ]
        seen = {r.resource_id for r in live}
        rows = live + [r for r in kept_deleted if r.resource_id not in seen]
    else:
        rows = [s.row for s in by_type.get("eni", {}).values()]
    out.ip_rows = ip_entries(_as_res(rows))
    return out


def _as_res(rows: Iterable[project.Row]) -> list[Any]:
    from netmon.cloud.graph import Res

    return [
        Res(None, "", "", r.type, r.resource_id, r.parent_id, r.vpc_id, r.name, r.state, r.data)
        for r in rows
    ]
