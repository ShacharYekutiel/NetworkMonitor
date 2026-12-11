"""[1.10.0] The limits of the assistant's flow tools (`tools_flowsearch`: `flow_search`,
`flow_requests_replies`, `flow_filter_check`) as settings (owner rule: no hard-coded ceilings,
every limit is a setting with a reason). The defaults are the former constants, so nothing
changes until an admin changes them. Read at the start of each tool call (no restart).

Reaching a limit is said in the tool's answer (`*_total` counts, `truncated`), never dropped
silently."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

# setting key -> default (the former constant). Ranges: LIMITS (and the schema, SettingsPut).
DEFAULTS: dict[str, int] = {
    "assistant_flow_rows_max": 25,  # was tools_flowsearch.ROWS_MAX
    "assistant_flow_windows_max": 25,  # was tools_flowsearch.WINDOWS_MAX
    "assistant_flow_filter_errors_max": 10,
    "assistant_flow_candidates_max": 10,
    "assistant_flow_resolved_items_max": 20,  # values / labels / ids (was RESOLVED_IDS_MAX)
}
KEYS = tuple(DEFAULTS)
LIMITS: dict[str, tuple[int, int]] = {
    "assistant_flow_rows_max": (1, 1000),
    "assistant_flow_windows_max": (1, 1000),
    "assistant_flow_filter_errors_max": (1, 100),
    "assistant_flow_candidates_max": (1, 100),
    "assistant_flow_resolved_items_max": (1, 1000),
}
REASONS: dict[str, str] = {
    "assistant_flow_rows_max": "rows of one assistant flow answer (talkers, applications, "
    "conversations, and the terms, names, sources and warnings listed; a larger `limit` is cut "
    "to it and the answer marked truncated): each row is sent to the model, so more rows cost "
    "more tokens",
    "assistant_flow_windows_max": "red / missing / SYN windows listed per list by "
    "flow_requests_replies (the counts stay complete and the answer says when the list was cut)",
    "assistant_flow_filter_errors_max": "errors of an invalid filter explained by "
    "flow_filter_check (the total is always given)",
    "assistant_flow_candidates_max": "candidates listed for an ambiguous name by "
    "flow_filter_check (the total is always given)",
    "assistant_flow_resolved_items_max": "values, labels and ids listed per term / name by "
    "flow_filter_check (the totals are always given)",
}


def bounded(values: dict[str, Any]) -> dict[str, int]:
    """Every key within its range (the default when missing, unreadable or out of range)."""
    out: dict[str, int] = {}
    for k, d in DEFAULTS.items():
        lo, hi = LIMITS[k]
        try:
            v = int(values.get(k, d))
        except (TypeError, ValueError):
            v = d
        out[k] = v if lo <= v <= hi else d
    return out


async def load(session: AsyncSession) -> dict[str, int]:
    """The current values (read at the start of each tool call)."""
    from sqlalchemy import select

    from netmon.models import Setting

    rows = (await session.execute(select(Setting).where(Setting.key.in_(KEYS)))).scalars()
    return bounded({r.key: r.value for r in rows})
