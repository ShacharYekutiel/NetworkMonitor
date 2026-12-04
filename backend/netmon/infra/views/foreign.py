"""[infra-S7] S7-05 foreign views (architecture § IT.12.8; data-model § [infra-S7] Schema-2
additions; api.md `ViewPage` `hidden_rows` / `feature_off` / `cell_status`).

A view of a service template (`sharepoint_farm`) may name **another template's set** and which of
its bindings to show; nothing is stored again, the F0 engine evaluates the page over the chosen
bindings (`engine.evaluate` with the target set and an extra row condition). This module only
chooses the list and adds what the target rows need:

- **Binding selection** (one statement, the reader's visibility joined in): `bindings: members`
  = the `<template>` bindings of the devices that are `member_of` the farm binding's device
  through that binding (`infra_relations.binding_id`); `bindings: {param: X}` = the binding ids
  in the farm binding's `binding_list` param X (bindings of that template only; a removed one is
  simply absent). Selected bindings whose device the reader may not see (S2-15 ruling (a); a
  kiosk = its scope group) are left out of the page and counted in **`hidden_rows`** (rows, never
  names; one count statement, the row filter applied).
- **Feature:** the target template's `requires.feature` OFF → an empty page with
  **`feature_off`** = that feature and no statement against the target's rows.
- **`row_filter`** (`label` or `attr.<a>`, a pattern from a string param of the farm binding or
  written in the file) → a SQL condition of the page (PostgreSQL `~`; the pattern was checked as
  a safe RE2 subset at load / bind; `(?i)` at its start = case-insensitive, as RE2). An unusable
  pattern matches nothing.
- **`cell_bounds`** → `cell_status` of numeric `attr.*` / `channel.*` cells, read time only (no
  sensor, no alert; owner item 34): the value divided by `divide_by`, against numbers or
  `{setting}` values (a `down_*` setting of 0 = no red); one statement for the settings.

Cost: selection 1 + settings 1 (only with `{setting}` bounds) + hidden count 1 (only when the
reader's scope hides something) + the engine's own (count, page, channel values) — fixed
whatever the row count."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Integer, Text, cast, func, literal, select
from sqlalchemy import text as sql_text

BOUNDS = ("warning_min", "warning_max", "down_min", "down_max")

# one statement: (target binding id, visible) of the selected bindings of the target template
_SELECT = """
WITH farm AS (
    SELECT b.id, b.device_id, b.params FROM template_bindings b WHERE b.id = ANY(:farm)
), chosen AS (
    SELECT tb.id FROM farm
    JOIN infra_relations r ON r.binding_id = farm.id AND r.kind = 'member_of'
     AND r.to_device_id = farm.device_id
    JOIN template_bindings tb ON tb.device_id = r.from_device_id
    WHERE CAST(:members AS boolean)
    UNION
    SELECT CAST(v.value AS integer) FROM farm
    CROSS JOIN LATERAL jsonb_array_elements_text(
        CASE WHEN jsonb_typeof(farm.params -> CAST(:param AS text)) = 'array'
             THEN farm.params -> CAST(:param AS text) ELSE '[]'::jsonb END) AS v(value)
    WHERE NOT CAST(:members AS boolean) AND v.value ~ '^[0-9]{1,9}$'
)
SELECT tb.id, (CAST(:all_groups AS boolean) OR d.group_id = ANY(:groups)) AS visible
FROM chosen JOIN template_bindings tb ON tb.id = chosen.id
JOIN devices d ON d.id = tb.device_id
WHERE tb.template_id = :template
ORDER BY tb.id
"""


async def select_bindings(
    session: Any,
    foreign: Mapping[str, Any],
    farm_ids: Sequence[int],
    groups: frozenset[int] | None,
) -> tuple[list[int], list[int]]:
    """(visible target binding ids, hidden ones) of a foreign view over `farm_ids`."""
    sel = foreign.get("bindings")
    members = sel == "members"
    param = "" if members else str((sel or {}).get("param") or "")
    if not farm_ids or (not members and not param):
        return [], []
    rows = (
        await session.execute(
            sql_text(_SELECT),
            {
                "farm": sorted({int(b) for b in farm_ids}),
                "members": members,
                "param": param,
                "template": str(foreign["template"]),
                "all_groups": groups is None,
                "groups": sorted(groups or ()),
            },
        )
    ).all()
    return [int(r.id) for r in rows if r.visible], [int(r.id) for r in rows if not r.visible]


def row_condition(view: Mapping[str, Any], params: Mapping[str, Any]) -> Any:
    """The `row_filter` as a SQL condition on the instance rows (None: no filter)."""
    from netmon.infra.views.engine import I

    rf = view.get("row_filter")
    if not isinstance(rf, Mapping):
        return None
    rx = rf.get("regex")
    if isinstance(rx, Mapping):
        rx = params.get(str(rx.get("param")))
    if not isinstance(rx, str) or not rx:
        return None  # an empty pattern filters nothing
    from netmon.util.saferegex import SafePatternError, check_safe

    try:
        check_safe(rx, max_len=200, ignorecase=False)
    except SafePatternError:
        return literal(False)
    field = str(rf.get("field") or "label")
    col = I.label if field == "label" else I.attributes[field[len("attr.") :]].astext
    return col.op("~")(cast(literal(rx), Text))


async def farm_params(session: Any, farm_ids: Sequence[int]) -> dict[str, Any]:
    """The params of the (first) farm binding: the row filter's pattern param. One statement,
    only for a `{param}` pattern."""
    from netmon.models.infra import TemplateBinding

    if not farm_ids:
        return {}
    row = (
        await session.execute(
            select(TemplateBinding.params)
            .where(TemplateBinding.id.in_(sorted(int(b) for b in farm_ids)))
            .order_by(TemplateBinding.id)
            .limit(1)
        )
    ).first()
    return dict(row.params or {}) if row is not None else {}


async def bound_settings(session: Any, view: Mapping[str, Any]) -> dict[str, Any]:
    """The current values of the settings `cell_bounds` names (one statement)."""
    from netmon.models import Setting
    from netmon.services import secretbox
    from netmon.services import settings as settings_svc

    keys = sorted(
        {
            str(b["setting"])
            for e in view.get("cell_bounds") or []
            for b in (e.get(k) for k in BOUNDS)
            if isinstance(b, Mapping) and b.get("setting")
        }
    )
    if not keys:
        return {}
    every = settings_svc.defaults()
    out = {k: every.get(k) for k in keys}
    for row in (await session.execute(select(Setting).where(Setting.key.in_(keys)))).scalars():
        v = secretbox.open_setting(row.key, row.value)
        if v is not None:
            out[row.key] = v
    return out


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def cell_status(value: Any, bound: Mapping[str, Any], settings: Mapping[str, Any]) -> str | None:
    """A cell's read-time status by one `cell_bounds` entry; None when the cell is not a
    number."""
    v = _num(value)
    if v is None:
        return None
    v = v / float(bound.get("divide_by") or 1)
    lim: dict[str, float | None] = {}
    for k in BOUNDS:
        b = bound.get(k)
        if isinstance(b, Mapping):
            n = _num(settings.get(str(b.get("setting"))))
            # a {setting} down bound of 0 = no red (data-model § [infra-S7])
            lim[k] = None if n is None or (k.startswith("down") and n == 0) else n
        else:
            lim[k] = _num(b)
    if (lim["down_max"] is not None and v > lim["down_max"]) or (
        lim["down_min"] is not None and v < lim["down_min"]
    ):
        return "down"
    if (lim["warning_max"] is not None and v > lim["warning_max"]) or (
        lim["warning_min"] is not None and v < lim["warning_min"]
    ):
        return "warning"
    return "up"


async def hidden_count(
    session: Any, view: Mapping[str, Any], hidden_ids: Sequence[int], cond: Any, cap: int
) -> int:
    """Rows of the selected bindings the reader may not see (count only, capped)."""
    from netmon.infra.views.engine import ST, I, _in

    if not hidden_ids:
        return 0
    stmt = (
        select(I.id)
        .select_from(I)
        .join(ST, ST.id == I.set_id)
        .where(_in(ST.binding_id, sorted(hidden_ids), Integer), ST.set_key == view["set"])
    )
    if cond is not None:
        stmt = stmt.where(cond)
    sub = stmt.limit(cap + 1).subquery()
    return min(
        int((await session.execute(select(func.count()).select_from(sub))).scalar_one()), cap
    )


async def view_page(
    session: Any,
    view: Mapping[str, Any],
    farm_ids: Sequence[int],
    req: Any,
    max_rows: int,
    hide_addresses: bool,
    reader: Any,
) -> Any:
    """One page of a foreign view over the farm bindings `farm_ids` (see the module docstring).
    Returns the engine's `Page` with `extra = {hidden_rows, feature_off}`."""
    from netmon.infra.views import engine

    foreign = view["foreign"]
    target_view = {**view, "set": foreign["set"]}
    feature = engine._target_feature(str(foreign["template"]))  # noqa: SLF001
    enabled = getattr(reader, "enabled", None)
    if feature is not None and feature and enabled is not None and not enabled(feature):
        page = await engine.evaluate(
            session, view=target_view, binding_ids=[], req=req, max_rows=max_rows,
            hide_addresses=hide_addresses, reader=reader,
        )  # fmt: skip
        page.extra = {"hidden_rows": 0, "feature_off": feature}
        return page
    groups = getattr(reader, "groups", None)
    visible, hidden = await select_bindings(session, foreign, farm_ids, groups)
    rx = (view.get("row_filter") or {}).get("regex")
    params = await farm_params(session, farm_ids) if isinstance(rx, Mapping) else {}
    cond = row_condition(view, params)
    page = await engine.evaluate(
        session, view=target_view, binding_ids=visible, req=req, max_rows=max_rows,
        hide_addresses=hide_addresses, reader=reader, row_where=cond,
    )  # fmt: skip
    hidden_rows = await hidden_count(session, target_view, hidden, cond, max_rows)
    if view.get("cell_bounds"):
        settings = await bound_settings(session, view)
        blanked = (
            {c["field"] for c in page.columns if c.get("address")} if hide_addresses else set()
        )
        for r in page.rows:
            for b in view["cell_bounds"]:
                f = str(b["field"])
                if f in blanked or f not in r["cells"]:
                    continue
                st = cell_status(r["cells"][f], b, settings)
                if st is not None:
                    r["cell_status"][f] = st
    page.extra = {"hidden_rows": hidden_rows, "feature_off": None}
    return page
