"""[infra-S7] Sets over `for_each` queries (architecture § IT.12.11 item 4; data-model
§ [infra-S7] Schema-2 additions): a set whose spec carries `for_each` reads the union of the
expanded copies `<query>__<item id>` (`resolve.set_queries` / `resolve.union_rows`, B12).

- **Planning** (`plan_targets`, runtime): every copy is planned for the set; the set's own
  sensor / rollup targets (which name the base query) ride on the first copy's unit, so they are
  evaluated once per pass.
- **Writing** (`add_unions`, writer, before the set sync): one `QueryResult` under the base id
  per (binding, set) whose copies are in the batch item — the `ok` copies' rows, each with
  `item`; `truncated` when a copy was. No `ok` copy → no union (the set is not fed: a failed
  pass never marks instances missing)."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, MutableMapping, Sequence
from typing import Any


def foreach_sets(snap: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [s for s in snap.get("instance_sets") or [] if s.get("for_each")]


def plan_targets(snap: Mapping[str, Any], by_query: MutableMapping[str, list[Any]]) -> None:
    """In place: each `for_each` set's copies planned; the base id's targets moved to the first
    copy (a set over an empty list plans nothing)."""
    from netmon.infra.bindings import resolve

    for sd in foreach_sets(snap):
        base = str(sd["query"])
        copies = resolve.set_queries(snap, sd)
        targets = by_query.pop(base, [])
        for i, qid in enumerate(copies):
            lst = by_query.setdefault(qid, [])
            if i == 0:
                lst.extend(targets)


def union_of(snap: Mapping[str, Any], sd: Mapping[str, Any], results: Mapping[str, Any]) -> Any:
    """The union `QueryResult` of one set from `results` (query id → QueryResult of one binding),
    or None when no copy is `ok`."""
    from netmon.infra.bindings import resolve
    from netmon.infra.collector.interface import QueryResult

    copies = [q for q in resolve.set_queries(snap, sd) if q in results]
    ok = {q: results[q] for q in copies if results[q].status == "ok"}
    if not ok:
        return None
    first = results[copies[0]]
    return QueryResult(
        str(sd["query"]),
        first.binding_id,
        "ok",
        rows=resolve.union_rows(snap, ok),
        truncated=any(results[q].truncated for q in copies),
        duration_ms=sum(int(results[q].duration_ms or 0) for q in copies),
    )


async def add_unions(session: Any, batch: Sequence[Any]) -> int:
    """In place on each batch item's result: the union results of its `for_each` sets. One
    statement (the snapshots of the bindings with a copy result in the batch). Returns the
    number of unions added."""
    from sqlalchemy import text

    bids = sorted(
        {q.binding_id for it in batch for q in it.result.results or [] if "__" in q.query_id}
    )
    if not bids:
        return 0
    snaps = {
        int(r.id): r.resolved or {}
        for r in await session.execute(
            text(
                "SELECT id, resolved FROM template_bindings WHERE id = ANY(:b) "
                "AND jsonb_path_exists(resolved, '$.instance_sets[*].for_each')"
            ),
            {"b": bids},
        )
    }
    if not snaps:
        return 0
    added = 0
    for it in batch:
        res = it.result
        by_b: dict[int, dict[str, Any]] = {}
        for q in res.results or []:
            if q.binding_id in snaps:
                by_b.setdefault(q.binding_id, {})[q.query_id] = q
        extra = []
        for bid, results in by_b.items():
            for sd in foreach_sets(snaps[bid]):
                if str(sd["query"]) in results:
                    continue  # already there (never twice)
                u = union_of(snaps[bid], sd, results)
                if u is not None:
                    extra.append(u)
        if extra:
            it.result = dataclasses.replace(res, results=[*res.results, *extra])
            added += len(extra)
    return added
