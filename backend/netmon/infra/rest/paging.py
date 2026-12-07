"""[infra-S2] Pages and the cursor of a `rest_get` query (architecture § IT.7.2, normative). Pure
apart from the page fetch, which the caller hands in (`rest_get.get_page`).

- **Next link** (`paging: {style: next_link, link: <pointer>}`): followed only when it is a
  **relative** reference whose path equals the request's path; a scheme, a host, `//`, another
  path or a link longer than 2 048 characters → `error` "next link leaves the queried path"
  (nothing is sent there); a link already followed → `error` "paging loop".
- **Row cap:** pages stop at `infra_query_max_rows` rows → `truncated` (nothing marked missing).
- **Empty or short pages are not proof of absence:** a last page with no record after an
  earlier page had records (ONTAP's `return_timeout` quirk) → `truncated`.
- **Cursor** (`cursor: {param, field, op: ">", format: iso8601}`): the first page asks
  `param=><value>` — the stored cursor's value, or now − `infra_rest_cursor_lookback_s` when
  there is none; the result's cursor is `{"value": <the newest value of the field>}` (the value
  asked for when no row came back). The writer stores it only for an `ok`, not truncated result.
- **Seconds precision:** the value sent is always `YYYY-MM-DDThh:mm:ssZ` (UTC, no fraction):
  ONTAP 9.12.1P5 answers 400 to `time=>…:44.405435Z` (owner finding 2026-12-07). A stored value
  with a fraction or an offset is re-written so, floored (an event in that second is read again
  rather than skipped).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlsplit

from netmon.infra.collector.interface import ExecCtx, ResolvedQuery

LINK_MAX = 2048
LEAVES = "next link leaves the queried path"
LOOP = "paging loop"


def check_next(link: Any, request_path: str) -> str:
    """The next link to follow, or raises ValueError(message)."""
    if not isinstance(link, str) or not link or len(link) > LINK_MAX:
        raise ValueError(LEAVES)
    if link.startswith("//") or "\\" in link:
        raise ValueError(LEAVES)
    parts = urlsplit(link)
    if parts.scheme or parts.netloc or parts.fragment:
        raise ValueError(LEAVES)
    if parts.path != request_path:
        raise ValueError(LEAVES)
    if any(ord(c) < 33 or ord(c) == 127 for c in link):
        raise ValueError(LEAVES)
    return link


def _parse_time(v: Any) -> datetime | None:
    if not isinstance(v, str) or not v:
        return None
    try:
        t = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo is not None else t.replace(tzinfo=UTC)


def iso(t: datetime) -> str:
    """A time as REST filters take it: UTC, seconds precision (fraction dropped), `Z`."""
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def cursor_start(q: ResolvedQuery, ctx: ExecCtx, now: datetime | None = None) -> str:
    """The value the first page asks from: the stored cursor, else the look-back (both at
    seconds precision: `iso`)."""
    stored = _parse_time((q.cursor or {}).get("value"))
    if stored is not None:
        return iso(stored)
    now = now or datetime.now(UTC)
    return iso(now - timedelta(seconds=float(ctx.rest_cursor_lookback_s)))


def cursor_param(f: Mapping[str, Any], start: str) -> str:
    c = f["cursor"]
    return (
        f"{quote(str(c['param']), safe='._')}={quote(str(c.get('op') or '>') + start, safe=':.')}"
    )


def next_cursor(rows: list[Mapping[str, Any]], field: str, start: str) -> dict[str, Any]:
    """The newest value of `field` over the rows (by time), else the start asked for."""
    best, best_t = start, _parse_time(start)
    for r in rows:
        t = _parse_time(r.get(field))
        if t is not None and (best_t is None or t > best_t):
            best, best_t = str(r[field]), t
    return {"value": best}


async def collect(
    session: Any, url: str, q: ResolvedQuery, ctx: ExecCtx, started: float
) -> tuple[list[Any], bool]:
    """(records of every page, truncated). Raises `rest_get.PageError`."""
    from netmon.infra.kinds import rest_get

    f = q.fields
    paging = f.get("paging")
    rows_ptr = f.get("rows")
    base = session.base_url()
    request_path = urlsplit(url).path
    records: list[Any] = []
    seen: set[str] = {url[len(base) :]}
    cap = int(ctx.query_max_rows)
    while True:
        doc = await rest_get.get_page(session, url, q, ctx, q.timeout_s)
        page = rest_get.records_of(doc, rows_ptr)
        if page is None:
            raise rest_get.PageError("error", "rows pointer does not point to a list")
        had = len(records)
        records.extend(page)
        if len(records) > cap:
            return records[:cap], True
        if not isinstance(paging, Mapping):
            return records, False
        link = rest_get.resolve_pointer(doc, str(paging["link"]))
        if link is None or link is rest_get.MISSING:
            # the array may end a timed-out page early with nothing in it: not "all gone"
            return records, bool(had and not page)
        try:
            nxt = check_next(link, request_path)
        except ValueError as exc:
            raise rest_get.PageError("error", str(exc)) from None
        if nxt in seen:
            raise rest_get.PageError("error", LOOP)
        seen.add(nxt)
        url = base + nxt
