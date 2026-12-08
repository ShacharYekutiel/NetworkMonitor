"""[infra-F0] F0-06 views engine (architecture § IT.3.8; data-model § `views[]`; api.md `ViewPage`).

A view is a table over one instance set of a template, evaluated over a list of bindings of
that template (one binding, a service device and its members, or every binding of the template
inside a group subtree — the callers choose the bindings, this module only evaluates).

- **Columns.** `label`, `key`, `status` / `since` (the instance sensor's status and last status
  change; null for a row without a sensor), `device` (the device name — never the host),
  `attr.<a>` (the instance attribute), `channel.<k>` (the instance sensor's
  `sensor_channels.last_value`; its stored `status` in the row's `cell_status`, IT-X12),
  `lookup.label` / `lookup.attr.<a>` (the one lookup into another
  set of the same binding: this row's attribute `lookup.key` equals the other row's `lookup.on`,
  an attribute or `key`; the first match by instance id). A column flagged `address` is blanked
  (null) for a principal that hides addresses (kiosk screens without `show_addresses`), and is
  then neither searchable nor sortable (the sort falls back to `label`).
- **Cell status (IT-X12).** `rows[].cell_status`: `channel.<k>` column -> that channel's stored
  status, only while the row's instance sensor is up / warning / down (a paused / unknown /
  unreachable sensor's row status already says why) and the cell is not blanked; read with the
  channel values (no extra statement). Lookup and attribute cells never carry one.
- **Bounded.** A page costs a fixed number of statements whatever the set size: one count
  (stopped at `max_rows` + 1), one page query (instances ⋈ sets ⋈ devices ⟕ sensors, and the
  channel of a `channel.*` sort), one read of the page's channel values, one hash-join read of
  the lookup rows for the page's keys. No per-row statement.
- **`backed_by` (S2-15, architecture § IT.7.12a).** A view with `views[].backed_by` links each
  row to a row of **another** template's bindings (`nfs`: LIF address → volume by junction
  path; `vmfs_naa`: NAA id → LUN serial; the pure parts in `backed_by.py`). Only when the
  page's columns include a `backed_by.*` field: `nfs` costs 2 statements per page (the LIFs
  for the page's hosts, then the volumes for the found SVMs × path prefixes), `vmfs_naa` 1
  (the LUNs for the page's serials); the reader's visibility (`Reader.groups`, the device
  groups the principal sees), the target sets and the device names and statuses are joined
  inside them. A target binding whose device the reader cannot see is never a candidate; the
  target template's feature OFF → null cells. Rows of such a view carry
  `backed_by_ambiguous` (several candidates: the first by instance id is shown).
- **Sort and keyset paging.** One sort field (the request's, else the view's first
  `default_sort`, else `label`) then the instance id; rows without a value sort last in both
  directions. A cursor carries the sort value and id of the row it follows / precedes and the
  row's position (for the cap); a cursor made for another sort or search is ignored (first page),
  a malformed one is a request error.
- **Cap.** At most `max_rows` rows (setting `infra_view_max_rows`) are evaluated: `total` is the
  count up to the cap, `capped` says more matched — visible, never silent.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import json
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import (
    DateTime,
    Float,
    Integer,
    Text,
    and_,
    any_,
    case,
    cast,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import aliased

from netmon.infra.sets.forecast import INFO_KEY as FORECAST_INFO_KEY
from netmon.infra.sets.forecast import STATES as FORECAST_STATES
from netmon.models import Device, Sensor, SensorChannel
from netmon.models.infra import InfraInstance, InfraInstanceSet, TemplateBinding
from netmon.services.serialize import iso
from netmon.templates import registry

LIMIT_MIN = 25  # api.md: `limit` (25–100)
LIMIT_MAX = 100
LIMIT_DEFAULT = 25
Q_MAX = 200
# "desc" = problems first (as the dashboard tables' status column)
STATUS_RANK = {"down": 5, "unreachable": 4, "warning": 3, "unknown": 2, "paused": 1, "up": 0}
CELL_STATUS_ROW = ("up", "warning", "down")  # row statuses whose channel cells carry a status
CELL_STATUSES = ("up", "warning", "down", "unknown")  # api.md ViewPage cell_status values

I = InfraInstance  # noqa: E741 - the table alias of every query here
ST = InfraInstanceSet
D = Device
S = Sensor


@dataclass(frozen=True)
class Reader:
    """Who reads the page, for what the page may reach beyond its own bindings (`backed_by`
    candidates): `groups` = the device groups the principal sees (None = every group; a
    signed-in user today, a kiosk without a scope group), `enabled` = whether a feature is ON."""

    groups: frozenset[int] | None
    enabled: Callable[[str], bool]

    @staticmethod
    def of(groups: Collection[int] | None, enabled: Callable[[str], bool]) -> Reader:
        return Reader(None if groups is None else frozenset(int(g) for g in groups), enabled)


class ViewRequestError(ValueError):
    """A request parameter the view cannot use (the API answers 422 on `loc: ["query", field]`)."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


@dataclass(frozen=True)
class PageRequest:
    cursor: str | None = None
    limit: int = LIMIT_DEFAULT
    sort: str | None = None
    dir: str | None = None  # "asc" | "desc"; None = the field's default
    q: str = ""


@dataclass
class Page:
    columns: list[dict[str, Any]]
    rows: list[dict[str, Any]]
    total: int
    capped: bool
    next_cursor: str | None
    prev_cursor: str | None
    sort: tuple[str, str]
    sensor_ids: list[int] = field(default_factory=list)  # of the page's rows (live updates)
    # [infra-S7] a foreign view's `hidden_rows` / `feature_off` (absent on every other view)
    extra: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "columns": self.columns,
            "rows": self.rows,
            "total": self.total,
            "capped": self.capped,
            "next_cursor": self.next_cursor,
            "prev_cursor": self.prev_cursor,
            **(self.extra or {}),
        }


# ---------------------------------------------------------------- snapshot helpers
DISPLAY_KEYS = ("map", "format")  # [cluster-views] view column display
UNITS_KEY = "_units"  # channel key -> declared unit of the view's set (attached by view_of)


def _with_units(view: dict[str, Any], sets: Any) -> dict[str, Any]:
    """The view with the declared units of its set's instance-sensor channels (ViewColumn
    `unit`, read from the same snapshot: no extra statement)."""
    units: dict[str, str] = {}
    for s in sets if isinstance(sets, list) else []:
        if isinstance(s, dict) and s.get("id") == view.get("set"):
            for ch in ((s.get("sensor") or {}).get("channels")) or []:
                if isinstance(ch, dict) and ch.get("unit"):
                    units[str(ch.get("key"))] = str(ch["unit"])
    view[UNITS_KEY] = units
    return view


def view_of(snapshot: Mapping[str, Any], view_id: str) -> dict[str, Any] | None:
    for v in snapshot.get("views") or []:
        if v.get("id") == view_id:
            return _with_units(dict(v), snapshot.get("instance_sets"))
    return None


def columns_out(view: Mapping[str, Any]) -> list[dict[str, Any]]:
    units = view.get(UNITS_KEY) or {}
    out = []
    for c in view.get("columns") or []:
        col = {
            "field": c["field"],
            "title": c["title"],
            "address": bool(c.get("address")),
            # coordinator addition: the declared unit of a channel.<k> column, else null
            "unit": units.get(c["field"][len("channel.") :])
            if c["field"].startswith("channel.")
            else None,
        }
        # [cluster-views] additive, only when the template declares them: the display of a raw
        # value (`map`: value text → l10n; `format`: "packed_version"); cells stay raw
        for k in DISPLAY_KEYS:
            if c.get(k) is not None:
                col[k] = c[k]
        out.append(col)
    return out


def text_of(v: Any) -> str | None:
    """A JSON scalar as PostgreSQL's `->>` prints it (the lookup join compares text)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int | float):
        return json.dumps(v)
    return str(v)


def _in(col: Any, values: Sequence[Any], item_type: Any) -> Any:
    """`col = ANY(:array)`: one parameter whatever the number of values (no IN-list limit)."""
    return col == any_(literal(list(values), ARRAY(item_type)))


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# ---------------------------------------------------------------- sort
@dataclass(frozen=True)
class _Sort:
    field: str
    dir: str
    kind: str  # text | int | float | ts | json
    channel: str | None = None  # channel.<k>: the joined channel key


JOINED_PREFIXES = ("lookup.", "backed_by.")  # joined per page, after the sort


def sortable_fields(view: Mapping[str, Any]) -> list[str]:
    """The fields a request may sort by: the view's own columns and default sort fields, except
    lookup and backed_by columns (joined per page, after the sort)."""
    seen: list[str] = []
    for f in [c["field"] for c in view.get("columns") or []] + [
        s["field"] for s in view.get("default_sort") or []
    ]:
        if not f.startswith(JOINED_PREFIXES) and f not in seen:
            seen.append(f)
    return seen


def _sort_of(view: Mapping[str, Any], req: PageRequest, hidden: set[str]) -> _Sort:
    if req.dir is not None and req.dir not in ("asc", "desc"):
        raise ViewRequestError("dir", "must be asc or desc")
    if req.sort:
        if req.sort not in sortable_fields(view):
            raise ViewRequestError("sort", f"unknown sort field: {req.sort}")
        fld, direction = req.sort, req.dir or "asc"
    else:
        default = next(
            (
                s
                for s in view.get("default_sort") or []
                if not s["field"].startswith(JOINED_PREFIXES)
            ),
            None,
        )
        fld = default["field"] if default else "label"
        direction = req.dir or (default["dir"] if default else "asc")
    if fld in hidden:  # an address column the principal may not see: never an order oracle
        fld = "label"
    if fld in ("label", "key", "device"):
        return _Sort(fld, direction, "text")
    if fld == "status":
        return _Sort(fld, direction, "int")
    if fld == "since":
        return _Sort(fld, direction, "ts")
    if fld.startswith("attr."):
        return _Sort(fld, direction, "json")
    if fld.startswith("channel."):
        return _Sort(fld, direction, "float", fld[len("channel.") :])
    raise ViewRequestError("sort", f"unknown sort field: {fld}")


def _sort_expr(s: _Sort, sc: Any) -> Any:
    if s.field == "label":
        return func.lower(I.label)
    if s.field == "key":
        return I.key
    if s.field == "device":
        return func.lower(D.name)
    if s.field == "status":
        return case(*((S.status == k, v) for k, v in STATUS_RANK.items()), else_=None)
    if s.field == "since":
        return S.last_status_change_at
    if s.kind == "json":
        return I.attributes.op("->")(s.field[len("attr.") :])
    return sc.last_value


def _bind_value(kind: str, v: Any) -> Any:
    try:
        if kind == "text":
            return literal(str(v), Text)
        if kind == "int":
            return literal(int(v), Integer)
        if kind == "float":
            return literal(float(v), Float)
        if kind == "ts":
            return literal(datetime.fromisoformat(str(v)), DateTime(timezone=True))
        return cast(literal(json.dumps(v), Text), JSONB)
    except (TypeError, ValueError):
        raise ViewRequestError("cursor", "invalid cursor") from None


def _json_value(kind: str, v: Any) -> Any:
    if v is None:
        return None
    if kind == "ts":
        return v.isoformat()
    return v


# ---------------------------------------------------------------- cursors
def _encode(d: str, s: _Sort, q: str, is_null: bool, value: Any, iid: int, n: int) -> str:
    doc = {"d": d, "f": s.field, "o": s.dir, "q": q, "x": [is_null, value], "i": iid, "n": n}
    raw = json.dumps(doc, separators=(",", ":"), ensure_ascii=False)
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _decode(cursor: str | None, s: _Sort, q: str) -> dict[str, Any] | None:
    if not cursor:
        return None
    try:
        doc = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        if not isinstance(doc, dict):
            raise ValueError
        d, x, iid, n = doc["d"], doc["x"], doc["i"], doc["n"]
        if d not in ("n", "p") or not isinstance(x, list) or len(x) != 2:
            raise ValueError
        if not isinstance(iid, int) or not isinstance(n, int) or n < 0:
            raise ValueError
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise ViewRequestError("cursor", "invalid cursor") from None
    if doc.get("f") != s.field or doc.get("o") != s.dir or doc.get("q") != q:
        return None  # made for another sort or search: the first page
    return doc


def _keyset(expr: Any, s: _Sort, cur: Mapping[str, Any], forward: bool) -> Any:
    """Rows after (forward) / before the cursor row in the order (value IS NULL, value
    asc|desc, id asc)."""
    is_null, value = cur["x"]
    iid = cur["i"]
    desc = s.dir == "desc"
    if is_null:
        if forward:
            return and_(expr.is_(None), I.id > iid)
        return or_(expr.isnot(None), and_(expr.is_(None), I.id < iid))
    v = _bind_value(s.kind, value)
    if forward:
        beyond = expr < v if desc else expr > v
        return or_(expr.is_(None), beyond, and_(expr == v, I.id > iid))
    before = expr > v if desc else expr < v
    return and_(expr.isnot(None), or_(before, and_(expr == v, I.id < iid)))


def _order(expr: Any, s: _Sort, forward: bool) -> list[Any]:
    desc = s.dir == "desc"
    if forward:
        return [expr.is_(None).asc(), expr.desc() if desc else expr.asc(), I.id.asc()]
    return [expr.is_(None).desc(), expr.asc() if desc else expr.desc(), I.id.desc()]


# ---------------------------------------------------------------- evaluation
def _search(view: Mapping[str, Any], q: str, hidden: set[str]) -> Any:
    pat = _like(q)
    terms = [I.label.ilike(pat, escape="\\"), I.key.ilike(pat, escape="\\")]
    for c in view.get("columns") or []:
        f = c["field"]
        if f in hidden:
            continue
        if f.startswith("attr."):
            terms.append(I.attributes.op("->>")(f[len("attr.") :]).ilike(pat, escape="\\"))
        elif f == "device":
            terms.append(D.name.ilike(pat, escape="\\"))
    return or_(*terms)


async def evaluate(
    session: Any,
    *,
    view: Mapping[str, Any],
    binding_ids: Sequence[int],
    req: PageRequest,
    max_rows: int,
    hide_addresses: bool = False,
    reader: Reader | None = None,
    row_where: Any = None,
) -> Page:
    """One page of `view` over the instances of `binding_ids` (callers check visibility of
    those; `reader` bounds what `backed_by` may reach — a view with `backed_by` columns needs
    it). Raises ViewRequestError for an unusable `sort`, `dir` or `cursor`.

    [infra-S7] A foreign view (`views[].foreign`, no `set`): `binding_ids` are the farm
    bindings; `infra/views/foreign.py` chooses the target bindings with the `reader`'s
    visibility and evaluates the target set here with its `row_where` (the row filter)."""
    if view.get("foreign") and not view.get("set"):
        from netmon.infra.views import foreign

        return await foreign.view_page(
            session, view, binding_ids, req, max_rows, hide_addresses, reader
        )
    if view.get("objects"):  # [infra-S1] an object view: the inventory objects' row source
        from netmon.infra.views import objects

        try:
            return await objects.view_page(
                session, view, binding_ids, req, max_rows, hide_addresses
            )
        except objects.ObjectRequestError as exc:
            raise ViewRequestError(exc.field, exc.message) from None
    cols = columns_out(view)
    hidden = {c["field"] for c in cols if c["address"]} if hide_addresses else set()
    s = _sort_of(view, req, hidden)
    q = (req.q or "").strip()[:Q_MAX]
    cur = _decode(req.cursor, s, q)
    limit = max(1, int(req.limit))
    bids = sorted({int(b) for b in binding_ids})
    if not bids:
        return Page(cols, [], 0, False, None, None, (s.field, s.dir))

    sc = aliased(SensorChannel)
    expr = _sort_expr(s, sc)

    def base(*columns: Any) -> Any:
        stmt = (
            select(*columns)
            .select_from(I)
            .join(ST, ST.id == I.set_id)
            .join(D, D.id == ST.device_id)
            .outerjoin(S, S.id == I.sensor_id)
        )
        if s.channel is not None:
            stmt = stmt.outerjoin(sc, and_(sc.sensor_id == I.sensor_id, sc.key == s.channel))
        stmt = stmt.where(_in(ST.binding_id, bids, Integer), ST.set_key == view["set"])
        if row_where is not None:  # [infra-S7] a foreign view's row filter
            stmt = stmt.where(row_where)
        if q:
            stmt = stmt.where(_search(view, q, hidden))
        return stmt

    # 1. the count, stopped at the cap
    sub = base(I.id).limit(max_rows + 1).subquery()
    matched = int((await session.execute(select(func.count()).select_from(sub))).scalar_one())
    total = min(matched, max_rows)
    capped = matched > max_rows

    # 2. the page
    cols_sel = (
        I.id,
        I.key,
        I.label,
        I.attributes,
        I.sensor_id,
        I.present,  # QA (e): additive row flag, same statement
        ST.binding_id,
        ST.device_id,
        D.name.label("device_name"),
        S.status,
        S.last_status_change_at,
        # the forecast channels' last evaluation (why a `days_to_full` cell has no value)
        S.state[FORECAST_INFO_KEY].label("fc"),
        expr.label("sv"),
        expr.is_(None).label("sn"),
    )
    if cur is None:
        start, forward, take = 0, True, min(limit, total)
    elif cur["d"] == "n":
        start, forward, take = cur["n"], True, min(limit, total - cur["n"])
    else:
        start = max(0, cur["n"] - limit)
        forward, take = False, min(cur["n"], total) - start
    rows: list[Any] = []
    if take > 0:
        stmt = base(*cols_sel)
        if cur is not None:
            stmt = stmt.where(_keyset(expr, s, cur, forward))
        stmt = stmt.order_by(*_order(expr, s, forward)).limit(take)
        rows = list((await session.execute(stmt)).all())
        if not forward:
            rows.reverse()

    # 3. channel values of the page; 4. the lookup (hash join per page)
    chan_keys = [c["field"][len("channel.") :] for c in cols if c["field"].startswith("channel.")]
    sensor_ids = sorted({r.sensor_id for r in rows if r.sensor_id is not None})
    chans: dict[tuple[int, str], float | None] = {}
    chan_status: dict[tuple[int, str], str] = {}
    if chan_keys and sensor_ids:
        res = await session.execute(
            select(
                SensorChannel.sensor_id,
                SensorChannel.key,
                SensorChannel.last_value,
                SensorChannel.status,
            ).where(
                _in(SensorChannel.sensor_id, sensor_ids, Integer),
                _in(SensorChannel.key, chan_keys, Text),
            )
        )
        for r in res:
            chans[(r.sensor_id, r.key)] = r.last_value
            chan_status[(r.sensor_id, r.key)] = r.status
    lookups = await _lookup(session, view, rows, cols)
    backing = await _backed_by(session, view, rows, cols, reader)
    with_backing = view.get("backed_by") is not None

    lookup_key = (view.get("lookup") or {}).get("key")
    out_rows = []
    for r in rows:
        attrs = r.attributes or {}
        other = lookups.get((r.binding_id, text_of(attrs.get(lookup_key)))) if lookup_key else None
        cells: dict[str, Any] = {}
        cell_status: dict[str, str] = {}
        cell_forecast: dict[str, dict[str, Any]] = {}
        fc = r.fc if isinstance(r.fc, Mapping) and r.sensor_id is not None else {}
        with_status = r.sensor_id is not None and r.status in CELL_STATUS_ROW
        for c in cols:
            f = c["field"]
            if f in hidden:
                cells[f] = None
            elif f == "label":
                cells[f] = r.label
            elif f == "key":
                cells[f] = r.key
            elif f == "status":
                cells[f] = r.status if r.sensor_id is not None else None
            elif f == "since":
                cells[f] = iso(r.last_status_change_at) if r.sensor_id is not None else None
            elif f == "device":
                cells[f] = r.device_name
            elif f.startswith("attr."):
                cells[f] = attrs.get(f[len("attr.") :])
            elif f.startswith("channel."):
                cells[f] = chans.get((r.sensor_id, f[len("channel.") :])) if r.sensor_id else None
                st = chan_status.get((r.sensor_id, f[len("channel.") :])) if with_status else None
                if st in CELL_STATUSES:
                    cell_status[f] = st
                why = _forecast_reason(fc.get(f[len("channel.") :]), cells[f])
                if why is not None:
                    cell_forecast[f] = why
            elif f == "lookup.label":
                cells[f] = other["label"] if other else None
            elif f.startswith("lookup.attr."):
                o_attrs = (other["attributes"] or {}) if other else {}
                cells[f] = o_attrs.get(f[len("lookup.attr.") :])
            elif f.startswith("backed_by."):
                cells[f] = _backing_cell(backing.get(r.id), f)
            else:
                cells[f] = None
        row_out: dict[str, Any] = {
            "instance_id": r.id,
            "device_id": r.device_id,
            "cells": cells,
            "status": r.status if r.sensor_id is not None else None,
            "since": iso(r.last_status_change_at) if r.sensor_id is not None else None,
            "cell_status": cell_status,
            # additive (ontap-views): why a forecast cell (`forecast_days`) has no value yet
            "cell_forecast": cell_forecast,
            # QA (e), additive: false = the instance no longer exists in the monitored
            # system (kept by its missing policy), so a row without a sensor can say so
            "present": bool(r.present),
        }
        if with_backing:  # S2-15, additive: only on views with backed_by
            hit = backing.get(r.id)
            row_out["backed_by_ambiguous"] = bool(hit is not None and hit.ambiguous)
        out_rows.append(row_out)
    nxt = prv = None
    if rows:
        first, last = rows[0], rows[-1]
        if start + len(rows) < total:
            nxt = _encode(
                "n", s, q, bool(last.sn), _json_value(s.kind, last.sv), last.id, start + len(rows)
            )
        if start > 0:
            prv = _encode("p", s, q, bool(first.sn), _json_value(s.kind, first.sv), first.id, start)
    return Page(cols, out_rows, total, capped, nxt, prv, (s.field, s.dir), sensor_ids)


def _forecast_reason(info: Any, value: Any) -> dict[str, Any] | None:
    """api.md `cell_forecast`: a `forecast_days` channel cell without a value, with the state of
    its last evaluation (`not_enough_data`: `days_of_data` of `min_days` daily points so far)."""
    if value is not None or not isinstance(info, Mapping):
        return None
    state = info.get("state")
    if state not in FORECAST_STATES or state == "ok":
        return None
    try:
        return {
            "state": state,
            "days_of_data": int(info.get("days_of_data") or 0),
            "min_days": int(info.get("min_days") or 0),
        }
    except (TypeError, ValueError):
        return None


async def _lookup(
    session: Any, view: Mapping[str, Any], rows: Iterable[Any], cols: list[dict[str, Any]]
) -> dict[tuple[int, str | None], dict[str, Any]]:
    """(binding id, join value) -> the first matching row of the lookup set, for this page."""
    lk = view.get("lookup")
    if not lk or not any(c["field"].startswith("lookup.") for c in cols):
        return {}
    wanted: dict[int, set[str]] = {}
    for r in rows:
        v = text_of((r.attributes or {}).get(lk["key"]))
        if v is not None:
            wanted.setdefault(r.binding_id, set()).add(v)
    if not wanted:
        return {}
    on = I.key if lk["on"] == "key" else I.attributes.op("->>")(lk["on"])
    values = sorted({v for vs in wanted.values() for v in vs})
    res = await session.execute(
        select(ST.binding_id, on.label("jv"), I.label, I.attributes)
        .select_from(I)
        .join(ST, ST.id == I.set_id)
        .where(
            _in(ST.binding_id, sorted(wanted), Integer),
            ST.set_key == lk["set"],
            _in(on, values, Text),
        )
        .order_by(I.id)
    )
    out: dict[tuple[int, str | None], dict[str, Any]] = {}
    for r in res:
        out.setdefault((r.binding_id, r.jv), {"label": r.label, "attributes": r.attributes})
    return out


# ---------------------------------------------------------------- backed_by (S2-15)
@dataclass(frozen=True)
class _Backing:
    """The chosen target row of one source row (architecture § IT.7.12a)."""

    label: str | None
    device: str | None
    status: str | None
    attributes: Mapping[str, Any]
    ambiguous: bool


def _backing_cell(hit: _Backing | None, f: str) -> Any:
    if hit is None:
        return None
    if f == "backed_by.label":
        return hit.label
    if f == "backed_by.device":
        return hit.device  # the device name, never its host (as the `device` column)
    if f == "backed_by.status":
        return hit.status
    if f.startswith("backed_by.attr."):
        return hit.attributes.get(f[len("backed_by.attr.") :])
    return None


def _target_feature(template: str) -> str | None:
    """The target template's `requires.feature` from the registry; None = no such template."""
    t = registry.current().service_by_id.get(template)
    return None if t is None else _feature_of(t)


def _target(template: str, set_key: str, groups: frozenset[int] | None, *columns: Any) -> Any:
    """Rows of `set_key` of `template`'s bindings whose device the reader sees, with the device
    name and the instance sensor's status (one statement, visibility joined in)."""
    stmt = (
        select(*columns)
        .select_from(I)
        .join(ST, ST.id == I.set_id)
        .join(TemplateBinding, TemplateBinding.id == ST.binding_id)
        .join(D, D.id == ST.device_id)
        .outerjoin(S, S.id == I.sensor_id)
        .where(TemplateBinding.template_id == template, ST.set_key == set_key)
    )
    if groups is not None:
        stmt = stmt.where(_in(D.group_id, sorted(groups), Integer))
    return stmt


_TARGET_COLS = (
    I.id,
    I.label,
    I.attributes,
    I.sensor_id,
    S.status,
    ST.binding_id,
    D.name.label("device_name"),
)


def _hit(r: Any, ambiguous: bool) -> _Backing:
    return _Backing(
        r.label,
        r.device_name,
        r.status if r.sensor_id is not None else None,
        r.attributes or {},
        ambiguous,
    )


async def _backed_by(
    session: Any,
    view: Mapping[str, Any],
    rows: Sequence[Any],
    cols: list[dict[str, Any]],
    reader: Reader | None,
) -> dict[int, _Backing]:
    """Source instance id -> its target row, for this page; only when the page shows a
    `backed_by.*` column (2 statements for `nfs`, 1 for `vmfs_naa`, never per row)."""
    from netmon.infra.views import backed_by as bb

    spec = view.get("backed_by")
    if not spec or not rows or not any(c["field"].startswith("backed_by.") for c in cols):
        return {}
    if reader is None:  # never evaluated without the principal's visibility
        raise TypeError("a view with backed_by columns needs the reader's visibility")
    template, match = str(spec.get("template") or ""), spec.get("match")
    feature = _target_feature(template)
    if feature is None or (feature and not reader.enabled(feature)):
        return {}  # target unknown or its feature OFF: null cells
    if reader.groups is not None and not reader.groups:
        return {}  # sees no group: no candidate
    if match == "nfs":
        return await _nfs(session, template, rows, reader.groups)
    if match == "cluster_role":  # [infra-S5] S5-06
        return await _cluster_role(session, template, rows, reader.groups)
    if match == "exchange_db_mount":  # [infra-S6] S6-05
        return await _db_mount(session, template, rows, reader.groups)
    if match == "dag_cluster":  # [infra-S6] S6-05
        return await _dag_cluster(session, template, rows, reader.groups)
    if match == "exchange_queue":  # [infra-S6] S6-05
        return await _exchange_queue(session, template, rows, reader.groups)
    if match == "vmfs_naa":
        out: dict[int, _Backing] = {}
        wanted = {r.id: bb.naa_serials((r.attributes or {}).get("naa")) for r in rows}
        serials = sorted({x for v in wanted.values() for x in v})
        if not serials:
            return {}
        serial = I.attributes.op("->>")("serial")
        res = await session.execute(
            _target(template, "luns", reader.groups, *_TARGET_COLS, serial.label("serial"))
            .where(_in(serial, serials, Text))
            .order_by(I.id)
        )
        by_id: dict[int, Any] = {}
        by_serial: dict[str, list[int]] = {}
        for t in res:
            by_id[t.id] = t
            by_serial.setdefault(t.serial, []).append(t.id)
        for r in rows:
            pick = bb.pick_vmfs((r.attributes or {}).get("naa"), by_serial)
            if pick.instance_id is not None:
                out[r.id] = _hit(by_id[pick.instance_id], pick.ambiguous)
        return out
    return {}  # a matcher this engine does not know (a newer snapshot): null cells


CLUSTER_TEMPLATE = "windows_failover_cluster"  # [infra-S5] the S4 template (cluster_role)


async def fci_owner_nodes(
    session: Any, machine_names: Mapping[int, Any], reader: Reader
) -> dict[int, str | None]:
    """[infra-S5] S5-06 key → the owner node of the FCI whose virtual network name is the
    value (`SqlSource.fci_owner_node`), from the S4 cluster bindings the reader sees, by the
    `cluster_role` matcher (one statement); never read from SQL Server. No cluster binding, its
    feature OFF or no match → absent."""
    feature = _target_feature(CLUSTER_TEMPLATE)
    if feature is None or (feature and not reader.enabled(feature)) or not machine_names:
        return {}
    if reader.groups is not None and not reader.groups:
        return {}
    rows = [SimpleNamespace(id=k, attributes={"machine_name": v}) for k, v in machine_names.items()]
    hits = await _cluster_role(session, CLUSTER_TEMPLATE, rows, reader.groups)
    out: dict[int, str | None] = {}
    for k, hit in hits.items():
        node = hit.attributes.get("OwnerNode")
        out[k] = str(node) if node not in (None, "") else None
    return out


async def _cluster_role(
    session: Any, template: str, rows: Sequence[Any], groups: frozenset[int] | None
) -> dict[int, _Backing]:
    """[infra-S5] S5-06 an SQL Server FCI's owner node: the `Network Name` resources of the
    cluster bindings the reader sees (one statement; one such resource per clustered role), the
    one carrying the row's `machine_name` chosen in `backed_by.pick_cluster_role`."""
    from netmon.infra.views import backed_by as bb

    wanted = {
        r.id: n
        for r in rows
        if (n := bb.normalise_name((r.attributes or {}).get("machine_name"))) is not None
    }
    if not wanted:
        return {}
    rtype = func.lower(I.attributes.op("->>")("Type"))
    res = await session.execute(
        _target(template, "resources", groups, *_TARGET_COLS)
        .where(rtype == bb.NETWORK_NAME_TYPE)
        .order_by(I.id)
    )
    by_id = {t.id: t for t in res}
    cands = [(t.id, (t.attributes or {}).get("Name"), (t.attributes or {}).get("Type"))
             for t in by_id.values()]  # fmt: skip
    out: dict[int, _Backing] = {}
    for r in rows:
        if r.id not in wanted:
            continue
        pick = bb.pick_cluster_role((r.attributes or {}).get("machine_name"), cands)
        if pick.instance_id is not None:
            out[r.id] = _hit(by_id[pick.instance_id], pick.ambiguous)
    return out


async def _db_mount(
    session: Any, template: str, rows: Sequence[Any], groups: frozenset[int] | None
) -> dict[int, _Backing]:
    """[infra-S6] S6-05 an organisation `databases` row → the `mounted_databases` row of that
    database on the `exchange_server` binding of the server it is mounted on (`mounted_on`):
    one statement for the page (database labels `IN`, visibility joined in); the server is
    matched by its short name in `backed_by.pick_db_mount`. Nothing is read twice."""
    from netmon.infra.views import backed_by as bb

    wanted = {
        r.id: db
        for r in rows
        if (db := bb.database_key(r.label)) is not None
        and bb.server_key((r.attributes or {}).get("mounted_on")) is not None
    }
    if not wanted:
        return {}
    label = func.lower(I.label)
    res = await session.execute(
        _target(template, "mounted_databases", groups, *_TARGET_COLS)
        .where(_in(label, sorted(set(wanted.values())), Text))
        .order_by(I.id)
    )
    by_id = {t.id: t for t in res}
    cands = [(t.id, t.device_name, t.label) for t in by_id.values()]
    out: dict[int, _Backing] = {}
    for r in rows:
        if r.id not in wanted:
            continue
        pick = bb.pick_db_mount(r.label, (r.attributes or {}).get("mounted_on"), cands)
        if pick.instance_id is not None:
            out[r.id] = _hit(by_id[pick.instance_id], pick.ambiguous)
    return out


async def _dag_cluster(
    session: Any, template: str, rows: Sequence[Any], groups: frozenset[int] | None
) -> dict[int, _Backing]:
    """[infra-S6] S6-05 an organisation `dags` row → the S4 cluster binding whose cluster name is
    the DAG name (`infra_cluster_sources.cluster_name`; the cluster is never read again): one
    statement for the page. The backing's label is the cluster name, its device the cluster
    device, its status none (a binding, not a set row); attributes `binding_id`."""
    from netmon.infra.views import backed_by as bb
    from netmon.models.infra_cluster import InfraClusterSource as CS

    wanted = {r.id: n for r in rows if (n := bb.normalise_name(r.label)) is not None}
    if not wanted:
        return {}
    stmt = (
        select(CS.binding_id, CS.cluster_name, D.name.label("device_name"))
        .select_from(CS)
        .join(TemplateBinding, TemplateBinding.id == CS.binding_id)
        .join(D, D.id == TemplateBinding.device_id)
        .where(TemplateBinding.template_id == template, CS.cluster_name.isnot(None))
        .order_by(CS.binding_id)
    )
    if groups is not None:
        stmt = stmt.where(_in(D.group_id, sorted(groups), Integer))
    found = {int(t.binding_id): t for t in await session.execute(stmt)}
    cands = [(b, t.cluster_name) for b, t in found.items()]
    out: dict[int, _Backing] = {}
    for r in rows:
        if r.id not in wanted:
            continue
        pick = bb.pick_dag_cluster(r.label, cands)
        if pick.instance_id is not None:
            t = found[pick.instance_id]
            out[r.id] = _Backing(
                t.cluster_name, t.device_name, None, {"binding_id": pick.instance_id},
                pick.ambiguous,
            )  # fmt: skip
    return out


QUEUES_SENSOR = "queues"  # [infra-S6] the exchange_server sensor `exchange_queue` reads


async def _exchange_queue(
    session: Any, template: str, rows: Sequence[Any], groups: frozenset[int] | None
) -> dict[int, _Backing]:
    """[infra-S6] S6-05 an organisation `servers` row → the `queues` sensor of that server's own
    `exchange_server` binding (the queue lengths read on the server, never again): one statement
    for the page — the candidate sensors whose device's short name or host matches a row's
    server name (label) or DNS name, visibility joined in, with their channels' last values. The
    server is chosen in `backed_by.pick_server` (by device name, then by host). The backing's
    label is the sensor's name, its device the server device, its status the sensor's;
    attributes: channel key → last value."""
    from netmon.infra.views import backed_by as bb

    def keys_of(r: Any) -> list[str]:
        out = [bb.server_key(r.label), bb.server_key((r.attributes or {}).get("dns_name"))]
        return [k for k in dict.fromkeys(out) if k is not None]

    wanted = {r.id: ks for r in rows if (ks := keys_of(r))}
    if not wanted:
        return {}
    names = sorted({k for ks in wanted.values() for k in ks})
    short_name = func.lower(func.split_part(D.name, ".", 1))
    short_host = func.lower(func.split_part(D.host, ".", 1))
    values = func.jsonb_object_agg(
        func.coalesce(SensorChannel.key, ""), SensorChannel.last_value
    ).filter(SensorChannel.key.isnot(None))
    stmt = (
        select(
            S.id, S.name, S.status, D.name.label("device_name"), D.host, values.label("values")
        )  # fmt: skip
        .select_from(S)
        .join(TemplateBinding, TemplateBinding.id == cast(S.config["binding_id"].astext, Integer))
        .join(D, D.id == TemplateBinding.device_id)
        .outerjoin(SensorChannel, SensorChannel.sensor_id == S.id)
        .where(
            TemplateBinding.template_id == template,
            S.config["sensor"].astext == QUEUES_SENSOR,
            or_(_in(short_name, names, Text), _in(short_host, names, Text)),
        )
        .group_by(S.id, D.name, D.host)
        .order_by(S.id)
    )
    if groups is not None:
        stmt = stmt.where(_in(D.group_id, sorted(groups), Integer))
    found = {int(t.id): t for t in await session.execute(stmt)}
    by_name = [(i, t.device_name) for i, t in found.items()]
    by_host = [(i, t.host) for i, t in found.items()]
    out: dict[int, _Backing] = {}
    for r in rows:
        pick = bb.Pick(None, False)
        for k in wanted.get(r.id, []):
            pick = bb.pick_server(k, by_name)
            if pick.instance_id is None:
                pick = bb.pick_server(k, by_host)
            if pick.instance_id is not None:
                break
        if pick.instance_id is not None:
            t = found[pick.instance_id]
            out[r.id] = _Backing(t.name, t.device_name, t.status, dict(t.values or {}),
                                 pick.ambiguous)  # fmt: skip
    return out


async def _nfs(
    session: Any, template: str, rows: Sequence[Any], groups: frozenset[int] | None
) -> dict[int, _Backing]:
    from netmon.infra.views import backed_by as bb

    hosts: dict[int, str] = {}
    for r in rows:
        a = bb.normalise_address((r.attributes or {}).get("nas_host"))
        if a is not None and bb.path_prefixes((r.attributes or {}).get("nas_path")):
            hosts[r.id] = a
    if not hosts:
        return {}
    # stored LIF addresses are compared lower-cased; IPv6 also in its exploded spelling
    spellings: set[str] = set()
    for a in hosts.values():
        spellings.add(a)
        if ":" in a:
            spellings.add(ipaddress.ip_address(a).exploded)
    address = func.lower(I.attributes.op("->>")("address"))
    lif_svm = I.attributes.op("->>")("svm")
    # 1. the LIFs of the page's hosts -> (binding, svm) per normalised address
    by_host: dict[str, set[tuple[int, str]]] = {}
    res = await session.execute(
        _target(
            template, "lifs", groups, ST.binding_id, address.label("a"), lif_svm.label("svm")
        ).where(_in(address, sorted(spellings), Text), lif_svm.isnot(None))
    )
    for t in res:
        a = bb.normalise_address(t.a)
        if a is not None:
            by_host.setdefault(a, set()).add((int(t.binding_id), str(t.svm)))
    pairs = {p for a in hosts.values() for p in by_host.get(a, ())}
    if not pairs:
        return {}
    # 2. the volumes of the found bindings and SVMs whose junction path is a segment prefix
    prefixes: set[str] = set()
    for r in rows:
        if r.id in hosts and by_host.get(hosts[r.id]):
            for p in bb.path_prefixes((r.attributes or {}).get("nas_path")):
                prefixes.add(p)
                if p != "/":
                    prefixes.add(p + "/")  # a stored trailing `/` is ignored as well
    vol_svm = I.attributes.op("->>")("svm")
    junction = I.attributes.op("->>")("junction_path")
    res = await session.execute(
        _target(template, "volumes", groups, *_TARGET_COLS, vol_svm.label("svm"))
        .add_columns(junction.label("jp"))
        .where(
            _in(ST.binding_id, sorted({b for b, _ in pairs}), Integer),
            _in(vol_svm, sorted({v for _, v in pairs}), Text),
            _in(junction, sorted(prefixes), Text),
        )
        .order_by(I.id)
    )
    vols: dict[tuple[int, str], list[Any]] = {}
    by_id: dict[int, Any] = {}
    for t in res:
        by_id[t.id] = t
        vols.setdefault((int(t.binding_id), str(t.svm)), []).append(t)
    out: dict[int, _Backing] = {}
    for r in rows:
        a = hosts.get(r.id)
        if a is None:
            continue
        cands = [(t.id, t.jp) for p in sorted(by_host.get(a, ())) for t in vols.get(p, [])]
        iid, ambiguous = bb.best_junction((r.attributes or {}).get("nas_path"), cands)
        if iid is not None:
            out[r.id] = _hit(by_id[iid], ambiguous)
    return out


# ---------------------------------------------------------------- bindings of a template
def _feature_of(template: Mapping[str, Any]) -> str:
    return str((template.get("requires") or {}).get("feature") or "")


_GROUP_BINDINGS = """
WITH RECURSIVE sub(id) AS (
    SELECT id FROM groups WHERE id = :g
    UNION ALL
    SELECT g.id FROM groups g JOIN sub ON g.parent_id = sub.id
)
SELECT b.id FROM template_bindings b JOIN devices d ON d.id = b.device_id
WHERE b.template_id = :t AND d.group_id IN (SELECT id FROM sub)
"""

_NEWEST_VIEW = """
SELECT jsonb_path_query_first(resolved, '$.views[*] ? (@.id == $v)',
                              jsonb_build_object('v', CAST(:v AS text))) AS view,
       resolved #>> '{template,requires,feature}' AS feature,
       resolved -> 'instance_sets' AS sets
FROM template_bindings
WHERE id = ANY(:ids)
  AND jsonb_path_exists(resolved, '$.views[*] ? (@.id == $v)',
                        jsonb_build_object('v', CAST(:v AS text)))
ORDER BY template_version DESC, id DESC
LIMIT 1
"""


async def template_bindings(session: Any, template: str, group_id: int | None) -> list[int]:
    """Every binding of `template` whose device is in the group subtree (None: all)."""
    if group_id is None:
        rows = await session.execute(
            sql_text("SELECT id FROM template_bindings WHERE template_id = :t"), {"t": template}
        )
    else:
        rows = await session.execute(sql_text(_GROUP_BINDINGS), {"g": group_id, "t": template})
    return sorted(r.id for r in rows)


async def view_definition(
    session: Any, template: str, view_id: str, binding_ids: list[int]
) -> tuple[dict[str, Any], str] | None:
    """(view, feature) of the newest bound version holding the view; else the registry's."""
    if binding_ids:
        row = (
            await session.execute(sql_text(_NEWEST_VIEW), {"ids": binding_ids, "v": view_id})
        ).first()
        if row is not None and row.view is not None:
            return _with_units(dict(row.view), row.sets), row.feature or ""
    t = registry.current().service_by_id.get(template)
    if t is None:
        return None
    view = view_of(t, view_id)
    return (view, _feature_of(t)) if view is not None else None
