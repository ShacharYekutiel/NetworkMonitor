"""[infra-S1] The inventory object list (api.md § [infra-S1] "GET /api/infra/objects"; data-model
§ `infra_objects`): filters, sort, keyset paging, the capped count, facets, the host / cluster
typeahead, and the `InfraObject` shape. Also the object row source of object views (architecture
§ IT.6.7).

**Bounded:** a page costs a fixed number of statements whatever the page size and the inventory
size — the page, the count (stopped at the cap + 1), the facets (one statement, when asked), the
names of the page's hosts / clusters / datastores (one statement), the sources' names and
collection states (one statement). No per-row statement."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    DateTime,
    Float,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    not_,
    or_,
    select,
    true,
    tuple_,
)
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from netmon.models import Device
from netmon.models.infra_vmware import InfraObject
from netmon.services.serialize import iso

O = InfraObject  # noqa: E741
H = aliased(InfraObject, name="host_obj")  # the VM's host (sort by host name)
C = aliased(InfraObject, name="cluster_obj")  # the VM's / host's cluster (sort by cluster name)
TYPES = ("vm", "host", "cluster", "datastore")
POWER = ("on", "off", "suspended")
CONDITIONS = (
    "power_off_unexpected",
    "snapshot_age",
    "tools_not_running",
    "heartbeat_lost",
    "guest_disk_full",
)
STATUSES = ("up", "warning", "down")
REMOVED = ("hide", "include", "only")
VM_KINDS = ("vm", "template", "all")  # owner's round: templates listed apart from VMs
SORTS = (
    "name",
    "power",
    "host",
    "cluster",
    "guest_os",
    "ip",
    "cpu_mhz",
    "mem_mb_used",
    "snapshot_oldest_age_d",
    "snapshot_count",
    "status",
    "first_seen",
    "deleted_at",
)
VM_LIMIT = (25, 500, 100)  # min, max, default (api.md)
PICKER_DEFAULT = 10
Q_MAX = 200
ARRAY_ATTRS = ("tags", "datastore_refs")


class ObjectRequestError(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


@dataclass
class ObjectQuery:
    type: str = "vm"
    binding_id: int | None = None
    source_device_id: int | None = None
    q: str = ""
    power: list[str] = field(default_factory=list)
    host: str | None = None
    cluster: str | None = None
    folder: str | None = None
    tag: str | None = None
    condition: str | None = None
    status: str | None = None
    promoted: bool | None = None
    removed: str = "hide"
    vm_kind: str = "vm"  # `type=vm` only: VMs (default), templates, or both
    sort: str = "name"
    dir: str = "asc"
    cursor: str | None = None
    limit: int = VM_LIMIT[2]
    facets: bool = False

    def filter_key(self) -> str:
        """What a cursor is valid for (filters, sort, direction, type)."""
        d = {k: v for k, v in self.__dict__.items() if k not in ("cursor", "limit", "facets")}
        return hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()[:16]


def validate(q: ObjectQuery, picker_max: int) -> ObjectQuery:
    if q.type not in TYPES:
        raise ObjectRequestError("type", f"must be one of {', '.join(TYPES)}")
    for p in q.power:
        if p not in POWER:
            raise ObjectRequestError("power", f"must be a comma list of {', '.join(POWER)}")
    if q.condition is not None and q.condition != "any" and q.condition not in CONDITIONS:
        raise ObjectRequestError("condition", "must be any or a condition id")
    if q.status is not None and q.status not in STATUSES:
        raise ObjectRequestError("status", f"must be one of {', '.join(STATUSES)}")
    if q.removed not in REMOVED:
        raise ObjectRequestError("removed", f"must be one of {', '.join(REMOVED)}")
    if q.vm_kind not in VM_KINDS:
        raise ObjectRequestError("vm_kind", f"must be one of {', '.join(VM_KINDS)}")
    if q.type != "vm" and q.vm_kind not in ("vm", "all"):
        raise ObjectRequestError("vm_kind", "only for type vm")
    if q.sort not in SORTS:
        raise ObjectRequestError("sort", f"must be one of {', '.join(SORTS)}")
    if q.dir not in ("asc", "desc"):
        raise ObjectRequestError("dir", "must be asc or desc")
    if len(q.q) > Q_MAX:
        raise ObjectRequestError("q", f"at most {Q_MAX} characters")
    if q.type == "vm":
        lo, hi, _ = VM_LIMIT
        if not lo <= q.limit <= hi:
            raise ObjectRequestError("limit", f"must be {lo}-{hi}")
    else:  # the typeahead: clamped to the setting, never refused above it (lead ruling)
        if q.limit < 1:
            raise ObjectRequestError("limit", "must be at least 1")
        q.limit = min(q.limit, picker_max)
        q.facets = False
    return q


# ------------------------------------------------------------------ SQL pieces
def _attr(key: str) -> ColumnElement[Any]:
    return O.attributes[key].astext


def _num(key: str) -> ColumnElement[Any]:
    return cast(O.attributes[key].astext, Float)


def _like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _has_state(state: str) -> ColumnElement[Any]:
    return func.jsonb_path_exists(
        O.conditions, cast(literal(f'$.* ? (@.state == "{state}")'), JSONPATH)
    )


def status_rank() -> ColumnElement[Any]:
    """0 up, 1 warning, 2 down (the worst condition state)."""
    return case((_has_state("down"), 2), (_has_state("warning"), 1), else_=0)


def _sort_expr(sort: str) -> ColumnElement[Any]:
    if sort == "name":
        return func.lower(O.name)
    if sort in ("power", "guest_os", "ip"):
        return func.lower(_attr(sort))
    if sort in ("cpu_mhz", "mem_mb_used", "snapshot_count"):
        return _num(sort)
    if sort == "snapshot_oldest_age_d":  # the oldest snapshot first = the largest age first
        return (
            func.extract(
                "epoch", func.now() - cast(_attr("snapshot_oldest"), DateTime(timezone=True))
            )
            / 86400.0
        )
    if sort == "status":
        return status_rank()
    if sort == "ref":
        return O.ref
    if sort == "device":
        return func.lower(Device.name)
    if sort.startswith("attr:"):  # object views: jsonb order (numbers numerically)
        return O.attributes[sort[5:]]
    if sort == "host":
        return func.lower(H.name)
    if sort == "cluster":
        return func.lower(C.name)
    if sort == "first_seen":
        return O.first_seen
    if sort == "deleted_at":
        return O.deleted_at
    raise ValueError(sort)


def _filters(q: ObjectQuery, binding_ids: Sequence[int]) -> dict[str, ColumnElement[Any]]:
    """name → condition; facets leave their own one out."""
    f: dict[str, ColumnElement[Any]] = {"type": O.type == q.type}
    f["binding"] = O.binding_id.in_(list(binding_ids)) if binding_ids else false()
    if q.source_device_id is not None:
        f["source"] = O.source_device_id == q.source_device_id
    if q.q:
        pat = f"%{_like(q.q.lower())}%"
        if q.type == "vm":
            f["q"] = or_(
                *[
                    func.lower(expr).like(pat, escape="\\")
                    for expr in (O.name, _attr("ip"), _attr("hostname"), _attr("guest_os"))
                ]
            )
        else:
            f["q"] = func.lower(O.name).like(pat, escape="\\")
    if q.power:
        f["power"] = _attr("power").in_(q.power)
    if q.host:
        f["host"] = _attr("host_ref") == q.host
    if q.cluster:
        f["cluster"] = _attr("cluster_ref") == q.cluster
    if q.folder:
        f["folder"] = _attr("folder_path").like(f"{_like(q.folder)}%", escape="\\")
    if q.tag:
        f["tag"] = or_(  # an array (current), or an older `,`-joined text value
            O.attributes["tags"].op("?")(q.tag),
            func.concat(",", _attr("tags"), ",").like(f"%,{_like(q.tag)},%", escape="\\"),
        )
    if q.condition == "any":
        f["condition"] = O.conditions != cast(literal("{}"), JSONB)
    elif q.condition:
        f["condition"] = O.conditions.op("?")(q.condition)
    if q.status:
        f["status"] = status_rank() == STATUSES.index(q.status)
    if q.promoted is not None:
        f["promoted"] = O.device_id.is_not(None) if q.promoted else O.device_id.is_(None)
    if q.type == "vm" and q.vm_kind != "all":
        tpl = _is_template()
        f["vm_kind"] = tpl if q.vm_kind == "template" else not_(tpl)
    if q.removed == "hide":
        f["removed"] = O.deleted_at.is_(None)
    elif q.removed == "only":
        f["removed"] = O.deleted_at.is_not(None)
    return f


def _is_template() -> ColumnElement[Any]:
    return O.attributes.op("@>")(cast(literal('{"template": true}'), JSONB))


def _where(f: Mapping[str, ColumnElement[Any]], skip: Iterable[str] = ()) -> ColumnElement[Any]:
    parts = [c for k, c in f.items() if k not in set(skip)]
    return and_(true(), *parts)


# ------------------------------------------------------------------ cursor
def encode_cursor(key: str, value: Any, name: str, oid: int) -> str:
    v = value.isoformat() if isinstance(value, datetime) else value
    raw = json.dumps({"k": key, "v": v, "n": name, "i": oid}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(c: str) -> dict[str, Any]:
    try:
        raw = base64.urlsafe_b64decode(c + "=" * (-len(c) % 4))
        d = json.loads(raw)
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise ObjectRequestError("cursor", "malformed cursor") from None
    if not isinstance(d, dict) or not {"k", "v", "n", "i"} <= set(d) or not isinstance(d["i"], int):
        raise ObjectRequestError("cursor", "malformed cursor")
    return d


def _after(sort: str, direction: str, cur: Mapping[str, Any]) -> ColumnElement[Any]:
    """Rows after the cursor row: (sort value, lower(name), id), NULL values last in both
    directions, the tie-break always ascending."""
    expr = _sort_expr(sort)
    v = cur["v"]
    if sort in ("first_seen", "deleted_at") and isinstance(v, str):
        v = datetime.fromisoformat(v)
    tie = tuple_(func.lower(O.name), O.id) > tuple_(literal(cur["n"]), literal(cur["i"]))
    if sort.startswith("attr:") and v is not None:
        v = cast(literal(json.dumps(v)), JSONB)
    if v is None:
        return and_(expr.is_(None), tie)
    beyond = expr > v if direction == "asc" else expr < v
    return or_(beyond, and_(expr == v, tie), expr.is_(None))


def _order(sort: str, direction: str) -> list[Any]:
    expr = _sort_expr(sort)
    first = expr.asc().nulls_last() if direction == "asc" else expr.desc().nulls_last()
    return [first, func.lower(O.name).asc(), O.id.asc()]


# ------------------------------------------------------------------ the page
@dataclass
class Scope:
    binding_ids: list[int]
    max_rows: int  # setting infra_view_max_rows (the count's cap)
    # [infra-S1] via-bindings: the vCenter binding's objects restricted to one host —
    # (vCenter binding, host ref) pairs; VMs on that host, or the host itself
    hosts: list[tuple[int, str]] = field(default_factory=list)


async def via_scope(
    session: Any, binding_ids: Sequence[int]
) -> tuple[list[int], list[tuple[int, str]]]:
    """Object-view bindings with via-bindings replaced by (their vCenter binding, host) —
    one statement."""
    if not binding_ids:
        return [], []
    from sqlalchemy import text as sql_text

    rows = await session.execute(
        sql_text(
            "SELECT id, via_binding_id, object_ref FROM template_bindings WHERE id = ANY(:ids)"
        ),
        {"ids": list(binding_ids)},
    )
    plain: list[int] = []
    hosts: list[tuple[int, str]] = []
    for r in rows:
        if r.via_binding_id is not None and r.object_ref:
            hosts.append((int(r.via_binding_id), str(r.object_ref)))
        else:
            plain.append(int(r.id))
    return plain, hosts


async def page(
    session: Any, q: ObjectQuery, scope: Scope, typeahead: bool | None = None
) -> dict[str, Any]:
    f = _filters(q, scope.binding_ids)
    if scope.hosts:  # [infra-S1] via-bindings: the host itself, or the VMs on it
        parts = [
            and_(
                O.binding_id == b,
                or_(O.ref == ref, _attr("host_ref") == ref),
            )
            for b, ref in scope.hosts
        ]
        f["binding"] = or_(f["binding"], *parts)
    where = _where(f)
    key = q.filter_key()
    cur = decode_cursor(q.cursor) if q.cursor else None
    if cur is not None and cur["k"] != key:
        cur = None  # a cursor made for other filters / sort: the first page
    sort_expr = _sort_expr(q.sort)
    page_where = where if cur is None else and_(where, _after(q.sort, q.dir, cur))
    order = _order(q.sort, q.dir)
    if typeahead is None:
        typeahead = q.type != "vm" and bool(q.q)
    if typeahead:  # prefix matches first, then other substring matches (each by lower(name))
        prefix = func.lower(O.name).like(f"{_like(q.q.lower())}%", escape="\\")
        order = [case((prefix, 0), else_=1), *order]
    stmt = select(O, sort_expr.label("sort_value"), Device.name.label("device_name")).outerjoin(
        Device, Device.id == O.device_id
    )
    if q.sort == "host":
        stmt = stmt.outerjoin(H, and_(H.binding_id == O.binding_id, H.ref == _attr("host_ref")))
    if q.sort == "cluster":
        stmt = stmt.outerjoin(C, and_(C.binding_id == O.binding_id, C.ref == _attr("cluster_ref")))
    stmt = stmt.where(page_where).order_by(*order).limit(q.limit + 1)
    rows = (await session.execute(stmt)).all()
    more = len(rows) > q.limit
    rows = rows[: q.limit]
    # the count, stopped at the cap + 1
    sub = select(literal(1)).select_from(O).where(where).limit(scope.max_rows + 1).subquery()
    n = int((await session.execute(select(func.count()).select_from(sub))).scalar_one())
    facets = await _facets(session, f) if q.facets and q.type == "vm" else None
    objs = [r[0] for r in rows]
    names = await _names(session, objs)
    sources = await _sources(session, sorted({*scope.binding_ids, *(b for b, _r in scope.hosts)}))
    items = [
        serialize(o, names, sources, device_name=r.device_name)
        for o, r in zip(objs, rows, strict=True)
    ]
    next_cursor = None
    if more and not typeahead and rows:
        last = rows[-1]
        next_cursor = encode_cursor(key, last.sort_value, last[0].name.lower(), last[0].id)
    return {
        "items": items,
        "total": min(n, scope.max_rows),
        "capped": n > scope.max_rows,
        "next_cursor": next_cursor,
        "facets": facets,
        "stale": any(s["stale"] for s in sources.values()),
    }


async def _facets(session: Any, f: Mapping[str, ColumnElement[Any]]) -> dict[str, Any]:
    """Each facet counted under every filter except its own — one statement."""
    base = _where(f, ("power", "condition", "promoted", "vm_kind"))
    p, c, pr, vk = (f.get(k, true()) for k in ("power", "condition", "promoted", "vm_kind"))
    cols = [
        func.count().filter(and_(c, pr, vk, _attr("power") == v)).label(f"p_{v}") for v in POWER
    ]
    cols += [
        func.count().filter(and_(p, pr, vk, O.conditions.op("?")(k))).label(f"c_{k}")
        for k in CONDITIONS
    ]
    cols.append(func.count().filter(and_(p, c, vk, O.device_id.is_not(None))).label("promoted"))
    tpl = _is_template()
    cols.append(func.count().filter(and_(p, c, pr, not_(tpl))).label("k_vm"))
    cols.append(func.count().filter(and_(p, c, pr, tpl)).label("k_template"))
    r = (await session.execute(select(*cols).select_from(O).where(base))).one()
    m = r._mapping  # noqa: SLF001
    return {
        "power": {v: int(m[f"p_{v}"]) for v in POWER},
        "condition": {k: int(m[f"c_{k}"]) for k in CONDITIONS},
        "promoted": int(m["promoted"]),
        "vm_kind": {"vm": int(m["k_vm"]), "template": int(m["k_template"])},
    }


def _refs(o: InfraObject) -> set[str]:
    a = o.attributes or {}
    out = {a.get("host_ref"), a.get("cluster_ref")}
    out.update(as_list(a.get("datastore_refs")))
    return {r for r in out if isinstance(r, str) and r}


async def _names(session: Any, objs: Sequence[InfraObject]) -> dict[tuple[int, str], Any]:
    """(binding, ref) → (name, device id) of the hosts / clusters / datastores the page names —
    one statement."""
    keys = sorted({(o.binding_id, r) for o in objs for r in _refs(o)})
    if not keys:
        return {}
    stmt = select(O.binding_id, O.ref, O.name, O.device_id).where(
        tuple_(O.binding_id, O.ref).in_(keys)
    )
    return {(r.binding_id, r.ref): (r.name, r.device_id) for r in (await session.execute(stmt))}


async def _sources(session: Any, binding_ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    """binding → {device id, name, stale} — one statement."""
    if not binding_ids:
        return {}
    from sqlalchemy import text as sql_text

    rows = await session.execute(
        sql_text(
            "SELECT b.id AS binding_id, d.id AS device_id, d.name AS name, cs.state AS state "
            "FROM template_bindings b JOIN devices d ON d.id = b.device_id "
            "LEFT JOIN infra_collection_state cs ON cs.device_id = d.id AND cs.source = 'vsphere' "
            "WHERE b.id = ANY(:ids)"
        ),
        {"ids": list(binding_ids)},
    )
    return {
        r.binding_id: {"device_id": r.device_id, "name": r.name, "stale": r.state != "ok"}
        for r in rows
    }


# ------------------------------------------------------------------ shape
def as_list(v: Any) -> list[str]:
    if isinstance(v, list):
        return [str(x) for x in v if x is not None]
    if isinstance(v, str) and v:
        return [x for x in v.split(",") if x]
    return []


def _age_days(iso_text: Any, now: datetime) -> float | None:
    if not isinstance(iso_text, str) or not iso_text:
        return None
    try:
        t = datetime.fromisoformat(iso_text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return round((now - t).total_seconds() / 86400.0, 1)


def worst(conditions: Mapping[str, Any]) -> str:
    states = {str((c or {}).get("state")) for c in (conditions or {}).values()}
    return "down" if "down" in states else "warning" if "warning" in states else "up"


def serialize(
    o: InfraObject,
    names: Mapping[tuple[int, str], Any],
    sources: Mapping[int, Mapping[str, Any]],
    device_name: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """api.md `InfraObject`."""
    now = now or datetime.now(UTC)
    a = dict(o.attributes or {})
    for k in ARRAY_ATTRS:
        if k in a or (k == "tags" and o.type == "vm"):
            a[k] = as_list(a.get(k))
    if o.type == "vm":
        a["snapshot_oldest_age_d"] = _age_days(a.get("snapshot_oldest"), now)
    host = cluster = None
    href, cref = a.get("host_ref"), a.get("cluster_ref")
    if o.type == "vm" and isinstance(href, str) and href:
        n = names.get((o.binding_id, href))
        host = {"ref": href, "name": n[0] if n else href, "device_id": n[1] if n else None}
    if o.type in ("vm", "host") and isinstance(cref, str) and cref:
        n = names.get((o.binding_id, cref))
        cluster = {"ref": cref, "name": n[0] if n else cref}
    datastores = []
    if o.type in ("vm", "host"):
        for r in as_list(a.get("datastore_refs")):
            n = names.get((o.binding_id, r))
            datastores.append({"ref": r, "name": n[0] if n else r})
    conds = {}
    for k, c in (o.conditions or {}).items():
        c = c or {}
        detail = str(c.get("detail") or "")
        conds[k] = {
            "state": c.get("state"),
            "since": c.get("since"),
            "detail": detail,
            "detail_l10n": c.get("detail_l10n") or {"en": detail, "he": detail},
        }
    src = sources.get(o.binding_id) or {}
    return {
        "id": int(o.id),
        "binding_id": o.binding_id,
        "source_device_id": o.source_device_id,
        "source_name": src.get("name") or "",
        "type": o.type,
        "ref": o.ref,
        "name": o.name,
        "attributes": a,
        "host": host,
        "cluster": cluster,
        "datastores": datastores,
        "conditions": conds,
        "status": worst(o.conditions or {}),
        "device": {"id": o.device_id, "name": device_name or ""} if o.device_id else None,
        "first_seen": iso(o.first_seen),
        "last_seen": iso(o.last_seen),
        "deleted_at": iso(o.deleted_at) if o.deleted_at else None,
    }


async def one(session: Any, oid: int, binding_ids: Sequence[int]) -> dict[str, Any] | None:
    stmt = (
        select(O, Device.name.label("device_name"))
        .outerjoin(Device, Device.id == O.device_id)
        .where(O.id == oid, O.binding_id.in_(list(binding_ids)))
    )
    r = (await session.execute(stmt)).first()
    if r is None:
        return None
    names = await _names(session, [r[0]])
    sources = await _sources(session, [r[0].binding_id])
    return serialize(r[0], names, sources, device_name=r.device_name)


# ------------------------------------------------------------------ object views (IT.6.7)
VIEW_SORTS = {
    "label": "name",
    "key": "ref",
    "status": "status",
    "device": "device",
    "host.name": "host",
    "cluster.name": "cluster",
}


def _view_sort(view: Mapping[str, Any], field_: str | None, hidden: set[str]) -> str | None:
    if not field_ or field_ in hidden:
        return None
    if field_ in VIEW_SORTS:
        return VIEW_SORTS[field_]
    if field_.startswith("attr."):
        name = field_[5:]
        return "snapshot_oldest_age_d" if name == "snapshot_oldest_age_d" else f"attr:{name}"
    return None


async def view_page(
    session: Any,
    view: Mapping[str, Any],
    binding_ids: Sequence[int],
    req: Any,
    max_rows: int,
    hide_addresses: bool = False,
) -> Any:
    """One `ViewPage` of an object view (`views[].objects`): the rows are inventory objects of
    the bindings (removed ones excluded), `instance_id` = the object id, `present` = not
    removed, `device_id` = the object's device (promoted / host device). Same statements as the
    list (page, count, names, sources); `prev_cursor` is not offered (forward paging)."""
    from netmon.infra.views import engine

    cols = engine.columns_out(view)
    hidden = {c["field"] for c in cols if c["address"]} if hide_addresses else set()
    default = (view.get("default_sort") or [{}])[0]
    wanted = req.sort or default.get("field")
    sort = _view_sort(view, wanted, hidden)
    direction = req.dir or (default.get("dir") if wanted == default.get("field") else None)
    if sort is None:
        sort, wanted, direction = "name", "label", req.dir or "asc"
    direction = direction or "asc"
    q = ObjectQuery(
        type=str(view["objects"]),
        q=(req.q or "").strip()[:Q_MAX],
        sort=sort,
        dir=direction,
        cursor=req.cursor,
        limit=max(1, int(req.limit)),
    )
    if not binding_ids:
        return engine.Page(cols, [], 0, False, None, None, (wanted or "label", direction))
    plain, hosts = await via_scope(session, binding_ids)
    out = await page(session, q, Scope(plain, max_rows, hosts), typeahead=False)
    rows = []
    for item in out["items"]:
        conds = item["conditions"]
        worst_state = item["status"]
        since = max(
            (
                c["since"]
                for c in conds.values()
                if c.get("state") == worst_state and c.get("since")
            ),
            default=None,
        )
        cells: dict[str, Any] = {}
        for c in cols:
            f = c["field"]
            if f in hidden:
                cells[f] = None
            elif f == "label":
                cells[f] = item["name"]
            elif f == "key":
                cells[f] = item["ref"]
            elif f == "status":
                cells[f] = worst_state
            elif f == "since":
                cells[f] = since
            elif f == "device":
                cells[f] = item["device"]["name"] if item["device"] else None
            elif f == "host.name":
                cells[f] = item["host"]["name"] if item["host"] else None
            elif f == "cluster.name":
                cells[f] = item["cluster"]["name"] if item["cluster"] else None
            elif f.startswith("attr."):
                cells[f] = item["attributes"].get(f[5:])
            elif f.startswith("condition."):
                cells[f] = (conds.get(f[10:]) or {}).get("state")
            else:
                cells[f] = None
        rows.append(
            {
                "instance_id": item["id"],
                "device_id": item["device"]["id"] if item["device"] else None,
                "cells": cells,
                "status": worst_state,
                "since": since,
                "cell_status": {},
                "cell_forecast": {},
                "present": item["deleted_at"] is None,
            }
        )
    return engine.Page(
        cols,
        rows,
        out["total"],
        out["capped"],
        out["next_cursor"],
        None,
        (wanted or "label", direction),
    )
