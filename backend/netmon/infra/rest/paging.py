"""[infra-S2] Pages of a `rest_get` query (architecture § IT.7.2). S2-01: one page; the
`next_link` paging, the row cap across pages and the cursor are S2-02."""

from __future__ import annotations

from typing import Any

from netmon.infra.collector.interface import ExecCtx, ResolvedQuery


async def collect(
    session: Any, url: str, q: ResolvedQuery, ctx: ExecCtx, started: float
) -> tuple[list[Any], bool, dict[str, Any] | None]:
    """(records, truncated, cursor) of the query; raises `rest_get.PageError`."""
    from netmon.infra.kinds import rest_get

    doc = await rest_get.get_page(session, url, q, ctx, q.timeout_s)
    records = rest_get.records_of(doc, q.fields.get("rows"))
    if records is None:
        raise rest_get.PageError("error", "rows pointer does not point to a list")
    truncated = len(records) > ctx.query_max_rows
    return records[: ctx.query_max_rows], truncated, None
