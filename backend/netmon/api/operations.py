"""[ops] My operations API (api.md § [ops]).

Every endpoint needs a login (any role, API tokens included) and acts on the caller's own rows
only: another user's id answers `404 not_found` exactly like an unknown id. The kinds' own rules
(role, interactive session, feature) are checked with the caller's role at the time of the action.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from netmon.api.deps import DB, RT, Audit, Page, Viewer
from netmon.api.errors import ApiError, _clean_msg, not_found, validation_error
from netmon.operations import registry
from netmon.operations.files import ExportSpaceError
from netmon.operations.registry import ACTIVE, STATES, Kind, Plan, StartContext
from netmon.operations.service import Handle, iso_ms, operation_out, result_availability
from netmon.schemas.operations import EstimateIn, IdsOrBefore, OperationStart
from netmon.services import settings as settings_svc
from netmon.services.features import feature_error

log = logging.getLogger("netmon.api.operations")

router = APIRouter()

COLS = (
    "id, user_id, kind, origin, params, (input IS NOT NULL) AS has_input, target_type, "
    "target_id, target_name, state, progress_done, progress_total, counters, failures_total, "
    "failures_stored, results_total, results_stored, warnings, warnings_total, error_code, "
    "error, result_type, "
    "result_id, result_key, file_name, "
    "file_media_type, file_size, file_state, file_expires_at, cancel_requested_at, created_at, "
    "started_at, updated_at, finished_at, seen_at, dismissed_at"
)
MAX_Q = 200


# ---------------------------------------------------------------------------- helpers
def _auth(request: Request, user: Any) -> tuple[str, str]:
    """(effective role, "session" | "token") of the request."""
    auth = getattr(request.state, "auth", None)
    if auth is None:
        return user.role, "session"
    return auth.role, auth.kind


def _check_kind(rt: Any, kind: Kind, role: str, auth_kind: str) -> None:
    if not registry.allowed(kind, role, auth_kind):
        if kind.session and auth_kind == "token":
            raise ApiError(403, "forbidden", "API tokens cannot be used for this operation")
        raise ApiError(403, "forbidden", "Administrator role required")
    if kind.features and not any(rt.features.enabled(n) for n in kind.features):
        raise feature_error(*kind.features)


async def _own_row(session: Any, user_id: int, op_id: int, extra: str = "") -> Any:
    r = (
        await session.execute(
            text(f"SELECT {COLS}{extra} FROM operations WHERE id = :i AND user_id = :u"),  # noqa: S608
            {"i": op_id, "u": user_id},
        )
    ).one_or_none()
    if r is None:
        raise not_found("Operation")
    return r


async def outs(
    rt: Any, session: Any, rows: list[Any], role: str, auth_kind: str
) -> list[dict[str, Any]]:
    """`Operation` objects; `result.available` with one query per result type."""
    now = datetime.now(UTC)
    dicts: list[tuple[dict[str, Any], Handle | None]] = []
    for r in rows:
        d = dict(r._mapping)  # noqa: SLF001
        live = rt.operations.get(d["id"]) if d["state"] in ACTIVE else None
        if live is not None and not live.finished:
            d = {**live.row(), "has_input": d["has_input"]}
        dicts.append((d, live))
    refs = []
    for d, _ in dicts:
        kind = registry.get(d["kind"])
        if d.get("result_type") and kind is not None and registry.allowed(kind, role, auth_kind):
            refs.append((d["result_type"], d.get("result_id"), d.get("result_key")))
    avail = await result_availability(session, refs) if refs else {}
    return [
        operation_out(
            d,
            rt=rt,
            role=role,
            auth_kind=auth_kind,
            live=live,
            available=avail.get((d.get("result_type"), d.get("result_id"), d.get("result_key"))),
            now=now,
        )
        for d, live in dicts
    ]


async def one_out(rt: Any, session: Any, row: Any, role: str, auth_kind: str) -> dict[str, Any]:
    return (await outs(rt, session, [row], role, auth_kind))[0]


def _validate(model: type[BaseModel], params: Mapping[str, Any]) -> BaseModel:
    try:
        return model.model_validate(params)
    except ValidationError as exc:
        details = [
            {
                "loc": ["body", "params", *[p for p in e.get("loc", ()) if p is not None]],
                "msg": _clean_msg(str(e.get("msg", "invalid"))),
            }
            for e in exc.errors()
        ]
        raise ApiError(422, "validation_error", "Request validation failed", details) from None


def _input_json(data: BaseModel) -> dict[str, Any]:
    return json.loads(data.model_dump_json())


def _export_space(exc: ExportSpaceError) -> ApiError:
    return ApiError(409, "export_space", str(exc), exc.details())


async def _replay(
    rt: Any, session: Any, user: Any, body: OperationStart, input_json: dict[str, Any]
) -> Any | None:
    r = (
        await session.execute(
            text(
                f"SELECT {COLS}, input FROM operations "  # noqa: S608
                "WHERE user_id = :u AND request_id = :r"
            ),
            {"u": user.id, "r": body.request_id},
        )
    ).one_or_none()
    if r is None:
        return None
    if r.kind != body.kind or (r.input or {}) != input_json:
        raise ApiError(
            409,
            "request_id_conflict",
            "This request id was already used for another operation",
        )
    return r


async def start_planned(
    ctx: StartContext,
    kind: Kind,
    handler: Any,
    data: BaseModel,
    input_json: dict[str, Any],
) -> Handle:
    """precheck → the operation row (strict) → the background run. Shared by the start and
    "Run again" of the `POST /api/operations` kinds."""
    rt = ctx.rt
    try:
        plan: Plan = await handler.precheck(ctx, data)
    except ExportSpaceError as exc:
        raise _export_space(exc) from None
    slot = getattr(handler, "slot", None)
    h = await rt.operations.start(
        user_id=ctx.user.id,
        kind=kind.name,
        params=plan.params,
        target=plan.target,
        total=plan.total,
        queued=plan.queued or slot == "exports",
        request_id=ctx.request_id,
        input=input_json,
        result=plan.result,
        strict=True,
        file=plan.file,
    )

    async def work(handle: Handle) -> None:
        await handler.run(ctx, handle, plan)

    await rt.operations.run(h, work, slot=slot)
    return h


async def _fetch(session: Any, op_id: int) -> Any:
    return (
        await session.execute(
            text(f"SELECT {COLS} FROM operations WHERE id = :i"),  # noqa: S608
            {"i": op_id},
        )
    ).one()


# ---------------------------------------------------------------------------- lists
@router.get("/api/operations")
async def list_operations(
    request: Request,
    user: Viewer,
    rt: RT,
    session: DB,
    page: Page,
    view: Annotated[str, Query(pattern="^(active|finished)$")] = "active",
) -> dict:
    role, auth_kind = _auth(request, user)
    if view == "active":
        where = "user_id = :u AND finished_at IS NULL"
        order = "id DESC"
    else:
        where = "user_id = :u AND finished_at IS NOT NULL AND dismissed_at IS NULL"
        order = "finished_at DESC, id DESC"
    args = {"u": user.id, "n": page.page_size, "o": page.offset}
    total = (
        await session.execute(text(f"SELECT count(*) FROM operations WHERE {where}"), args)  # noqa: S608
    ).scalar()
    rows = (
        await session.execute(
            text(
                f"SELECT {COLS} FROM operations WHERE {where} "  # noqa: S608
                f"ORDER BY {order} LIMIT :n OFFSET :o"
            ),
            args,
        )
    ).all()
    return {
        "items": await outs(rt, session, rows, role, auth_kind),
        "total": int(total or 0),
        "page": page.page,
        "page_size": page.page_size,
        "summary": await rt.operations.summary(user.id, session),
    }


@router.get("/api/operations/summary")
async def get_summary(user: Viewer, rt: RT, session: DB) -> dict:
    return await rt.operations.summary(user.id, session)


def _csv(name: str, value: str | None, allowed: tuple[str, ...]) -> list[str] | None:
    if value is None or value == "":
        return None
    items = [v.strip() for v in value.split(",") if v.strip()]
    bad = [v for v in items if v not in allowed]
    if bad or not items:
        raise validation_error(["query", name], f"unknown value(s): {', '.join(bad)[:200]}")
    return items


def _when(name: str, value: str | None) -> datetime | None:
    if value is None or value == "":
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise validation_error(["query", name], "must be an ISO date-time") from None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


@router.get("/api/operations/history")
async def history(
    request: Request,
    user: Viewer,
    rt: RT,
    session: DB,
    page: Page,
    state: str | None = None,
    kind: str | None = None,
    origin: str | None = None,
    from_: Annotated[str | None, Query(alias="from")] = None,
    to: str | None = None,
    q: Annotated[str | None, Query(max_length=MAX_Q)] = None,
    dismissed: Annotated[str, Query(pattern="^(include|only|exclude)$")] = "include",
) -> dict:
    role, auth_kind = _auth(request, user)
    states = _csv("state", state, STATES)
    kinds = _csv("kind", kind, tuple(registry.KINDS))
    origins = _csv("origin", origin, ("user", "schedule"))
    since, until = _when("from", from_), _when("to", to)
    if since is not None and until is not None and since > until:
        raise validation_error(["query", "from"], "'from' is after 'to'")
    where = ["user_id = :u"]
    args: dict[str, Any] = {"u": user.id, "n": page.page_size, "o": page.offset}
    if states:
        where.append("state = ANY(:states)")
        args["states"] = states
    if kinds:
        where.append("kind = ANY(:kinds)")
        args["kinds"] = kinds
    if origins:
        where.append("origin = ANY(:origins)")
        args["origins"] = origins
    if since is not None:
        where.append("created_at >= :since")
        args["since"] = since
    if until is not None:
        where.append("created_at <= :until")
        args["until"] = until
    if q:
        esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("target_name ILIKE :q")
        args["q"] = f"%{esc}%"
    if dismissed == "only":
        where.append("dismissed_at IS NOT NULL")
    elif dismissed == "exclude":
        where.append("dismissed_at IS NULL")
    cond = " AND ".join(where)
    total = (
        await session.execute(text(f"SELECT count(*) FROM operations WHERE {cond}"), args)  # noqa: S608
    ).scalar()
    rows = (
        await session.execute(
            text(
                f"SELECT {COLS} FROM operations WHERE {cond} "  # noqa: S608
                "ORDER BY id DESC LIMIT :n OFFSET :o"
            ),
            args,
        )
    ).all()
    return {
        "items": await outs(rt, session, rows, role, auth_kind),
        "total": int(total or 0),
        "page": page.page,
        "page_size": page.page_size,
    }


# ---------------------------------------------------------------------------- limits
@router.get("/api/operations/limits")
async def limits(request: Request, user: Viewer, rt: RT, session: DB) -> dict:
    role, _ = _auth(request, user)
    keys = (
        "sensor_bulk_sync_max",
        "tree_move_sync_max_devices",
        "tree_move_sync_max_groups",
        "discovery_import_sync_max_items",
        "audit_export_direct_max_rows",
        "assistant_export_direct_max_rows",
        "config_export_direct_max_devices",
        "exports_retention_hours",
        "cloud_traffic_export_direct_max_rows",  # [1.10.0 search]
    )
    # `config_export_direct_max_devices` alone caps the direct ZIP ([1.9.0] fold), the same
    # value api.configbackup.config_zip_direct_limit reads
    v = {k: int(await settings_svc.get(session, k)) for k in keys}
    usage = None
    if role == "admin":
        usage = await asyncio.to_thread(rt.operations.store.usage)
    return {
        "sync": {
            "sensor_bulk": v["sensor_bulk_sync_max"],
            "tree_move_devices": v["tree_move_sync_max_devices"],
            "tree_move_groups": v["tree_move_sync_max_groups"],
            "discovery_import": v["discovery_import_sync_max_items"],
        },
        "exports": {
            "direct_max_rows": {
                "export.audit_csv": v["audit_export_direct_max_rows"],
                "export.assistant_table": v["assistant_export_direct_max_rows"],
                "export.flow_records_csv": v["cloud_traffic_export_direct_max_rows"],
                "export.flow_conversations_csv": v["cloud_traffic_export_direct_max_rows"],
                "export.flow_exposure_csv": v["cloud_traffic_export_direct_max_rows"],
            },
            "direct_max_devices": {"export.config_zip": v["config_export_direct_max_devices"]},
            "retention_hours": v["exports_retention_hours"],
            "usage": usage,
        },
    }


# ---------------------------------------------------------------------------- seen / dismiss
def _before(body: IdsOrBefore) -> tuple[str, dict[str, Any]]:
    """`finished_at <= finished_before` at the millisecond precision of the API timestamps
    (a row stored with microseconds still matches the value the API showed for it)."""
    cond = "finished_at < CAST(:ts AS timestamptz) + interval '1 millisecond'"
    return cond, {"ts": body.finished_before}


@router.post("/api/operations/seen")
async def mark_seen(body: IdsOrBefore, user: Viewer, rt: RT, session: DB) -> dict:
    if body.ids is not None:
        cond, args = "id = ANY(:ids)", {"ids": sorted(set(body.ids))}
    else:
        cond, args = _before(body)
    ids = [
        r[0]
        for r in await session.execute(
            text(
                "UPDATE operations SET seen_at = now() WHERE user_id = :u "  # noqa: S608
                f"AND finished_at IS NOT NULL AND seen_at IS NULL AND {cond} RETURNING id"
            ),
            {"u": user.id, **args},
        )
    ]
    await session.commit()
    if ids:
        rt.hub.send_to_user(
            user.id,
            "operations.seen",
            {
                "ids": sorted(ids) if body.ids is not None else None,
                "finished_before": iso_ms(body.finished_before),
            },
        )
        rt.operations.schedule_summary(user.id)
    return {"summary": await rt.operations.summary(user.id, session)}


@router.post("/api/operations/dismiss")
async def dismiss(body: IdsOrBefore, user: Viewer, rt: RT, session: DB) -> dict:
    if body.ids is not None:
        cond, args = "id = ANY(:ids)", {"ids": sorted(set(body.ids))}
    else:
        cond, args = _before(body)
    ids = [
        r[0]
        for r in await session.execute(
            text(
                "UPDATE operations SET dismissed_at = now(), seen_at = COALESCE(seen_at, now()) "  # noqa: S608
                "WHERE user_id = :u AND finished_at IS NOT NULL AND dismissed_at IS NULL "
                f"AND {cond} RETURNING id"
            ),
            {"u": user.id, **args},
        )
    ]
    await session.commit()
    if ids:
        rt.hub.send_to_user(
            user.id,
            "operation.removed",
            {
                "ids": sorted(ids) if body.ids is not None else None,
                "finished_before": iso_ms(body.finished_before),
            },
        )
        rt.operations.schedule_summary(user.id)
    return {"summary": await rt.operations.summary(user.id, session), "dismissed": len(ids)}


# ---------------------------------------------------------------------------- start
def _api_kind(name: str, *, export: bool = False) -> tuple[Kind, Any]:
    kind = registry.get(name)
    if kind is None or not kind.api or (export and not kind.export):
        what = "an export kind" if export else "a kind started here"
        raise validation_error(["body", "kind"], f"'{name[:64]}' is not {what}")
    handler = registry.handler_of(kind)
    if handler is None:
        raise validation_error(["body", "kind"], f"'{name}' is not available in this version")
    return kind, handler


@router.post("/api/operations", status_code=202)
async def start_operation(
    body: OperationStart, request: Request, user: Viewer, rt: RT, session: DB, ctx: Audit
) -> dict:
    role, auth_kind = _auth(request, user)
    kind, handler = _api_kind(body.kind)
    _check_kind(rt, kind, role, auth_kind)
    data = _validate(handler.model, body.params)
    input_json = _input_json(data)
    old = await _replay(rt, session, user, body, input_json)
    if old is not None:
        return {"operation": await one_out(rt, session, old, role, auth_kind), "replayed": True}
    sctx = StartContext(rt, session, user, request.state.auth, ctx, str(body.request_id))
    try:
        h = await start_planned(sctx, kind, handler, data, input_json)
    except IntegrityError:  # the same request_id raced in: answer as a replay
        await session.rollback()
        old = await _replay(rt, session, user, body, input_json)
        if old is None:
            raise
        return {"operation": await one_out(rt, session, old, role, auth_kind), "replayed": True}
    return {
        "operation": await one_out(rt, session, await _fetch(session, h.id), role, auth_kind),
        "replayed": False,
    }


@router.post("/api/operations/estimate")
async def estimate(body: EstimateIn, request: Request, user: Viewer, rt: RT, session: DB) -> dict:
    role, auth_kind = _auth(request, user)
    kind, handler = _api_kind(body.kind, export=True)
    _check_kind(rt, kind, role, auth_kind)
    data = _validate(handler.model, body.params)
    sctx = StartContext(rt, session, user, request.state.auth, None, None)
    return dict(await handler.estimate(sctx, data))


# ---------------------------------------------------------------------------- one
@router.get("/api/operations/{op_id}")
async def get_operation(op_id: int, request: Request, user: Viewer, rt: RT, session: DB) -> dict:
    role, auth_kind = _auth(request, user)
    return await one_out(rt, session, await _own_row(session, user.id, op_id), role, auth_kind)


@router.get("/api/operations/{op_id}/failures")
async def failures(op_id: int, user: Viewer, session: DB, page: Page) -> dict:
    r = await _own_row(session, user.id, op_id)
    rows = (
        await session.execute(
            text(
                "SELECT seq, item_type, item_id, item_name, code, message FROM operation_failures "
                "WHERE operation_id = :i ORDER BY seq LIMIT :n OFFSET :o"
            ),
            {"i": op_id, "n": page.page_size, "o": page.offset},
        )
    ).all()
    return {
        "items": [
            {
                "seq": f.seq,
                "item": {"type": f.item_type, "id": f.item_id, "name": f.item_name},
                "code": f.code,
                "message": f.message,
            }
            for f in rows
        ],
        "total": int(r.failures_stored),
        "page": page.page,
        "page_size": page.page_size,
    }


@router.get("/api/operations/{op_id}/results")
async def results(
    op_id: int, user: Viewer, session: DB, page: Page, outcome: str | None = None
) -> dict:
    """Per-item results (api.md § Item results), by `seq`; `total` = stored rows matching the
    filter. A kind without item results: an empty page. While running: what is stored so far."""
    r = await _own_row(session, user.id, op_id)
    kind = registry.get(r.kind)
    allowed = kind.result_outcomes if kind is not None else ()
    outcomes = _csv("outcome", outcome, allowed) if allowed else None
    empty = {"items": [], "total": 0, "page": page.page, "page_size": page.page_size}
    if not allowed:
        return empty
    cond, args = "operation_id = :i", {"i": op_id, "n": page.page_size, "o": page.offset}
    if outcomes:
        cond += " AND outcome = ANY(:oc)"
        args["oc"] = outcomes
    total = (
        await session.execute(
            text(f"SELECT count(*) FROM operation_results WHERE {cond}"),  # noqa: S608
            args,
        )
    ).scalar()
    rows = (
        await session.execute(
            text(
                "SELECT seq, outcome, item_type, item_id, item_name, code, message, detail "  # noqa: S608
                f"FROM operation_results WHERE {cond} ORDER BY seq LIMIT :n OFFSET :o"
            ),
            args,
        )
    ).all()
    return {
        "items": [
            {
                "seq": x.seq,
                "outcome": x.outcome,
                "item": {"type": x.item_type, "id": x.item_id, "name": x.item_name},
                "code": x.code,
                "message": x.message,
                "detail": x.detail or {},
            }
            for x in rows
        ],
        "total": int(total or 0),
        "page": page.page,
        "page_size": page.page_size,
    }


@router.post("/api/operations/{op_id}/cancel", status_code=202)
async def cancel(op_id: int, request: Request, user: Viewer, rt: RT, session: DB) -> dict:
    role, auth_kind = _auth(request, user)
    r = await _own_row(session, user.id, op_id)
    kind = registry.get(r.kind)
    if kind is None or not registry.allowed(kind, role, auth_kind):
        raise ApiError(403, "forbidden", "You may not cancel this operation")
    if r.state == "cancelled":
        return await one_out(rt, session, r, role, auth_kind)
    if r.state not in ACTIVE:
        raise ApiError(
            409, "operation_finished", "The operation has finished", [{"state": r.state}]
        )
    h = rt.operations.get(op_id)
    if r.cancel_requested_at is not None or (h is not None and h.cancel_requested_at):
        return await one_out(rt, session, r, role, auth_kind)
    if h is None or not h.can_cancel():
        raise ApiError(409, "not_cancellable", "This operation cannot be cancelled")
    await rt.operations.request_cancel(h)
    return await one_out(rt, session, await _fetch(session, op_id), role, auth_kind)


@router.post("/api/operations/{op_id}/rerun", status_code=202)
async def rerun(
    op_id: int, request: Request, user: Viewer, rt: RT, session: DB, ctx: Audit
) -> dict:
    role, auth_kind = _auth(request, user)
    r = await _own_row(session, user.id, op_id, ", input")
    kind = registry.get(r.kind)
    if kind is None or not kind.rerun or r.state in ACTIVE or r.input is None:
        raise ApiError(409, "not_rerunnable", "This operation cannot be run again")
    _check_kind(rt, kind, role, auth_kind)
    obj = registry.rerun_of(kind)
    if obj is None:
        raise ApiError(409, "not_rerunnable", "This operation cannot be run again")
    sctx = StartContext(rt, session, user, request.state.auth, ctx, None, rerun_of=op_id)
    if kind.api:
        try:
            data = obj.model.model_validate(r.input)
        except ValidationError:
            raise ApiError(
                409, "not_rerunnable", "The stored input is not valid any more"
            ) from None
        h = await start_planned(sctx, kind, obj, data, _input_json(data))
    else:
        h = await obj(sctx, dict(r.input))
        if h is None or h.id is None:
            raise ApiError(500, "internal_error", "The operation could not be recorded")
    return {"operation": await one_out(rt, session, await _fetch(session, h.id), role, auth_kind)}


@router.get("/api/operations/{op_id}/file")
async def download(op_id: int, request: Request, user: Viewer, rt: RT, session: DB) -> Any:
    role, auth_kind = _auth(request, user)
    r = await _own_row(session, user.id, op_id, ", file_path")
    kind = registry.get(r.kind)
    if kind is None or not kind.export:
        raise not_found("Operation file")
    _check_kind(rt, kind, role, auth_kind)
    if r.state in ACTIVE:
        raise ApiError(409, "operation_not_finished", "The export is still being prepared")
    now = datetime.now(UTC)
    if r.file_state == "expired" or (
        r.file_state == "ready" and r.file_expires_at is not None and r.file_expires_at <= now
    ):
        raise ApiError(410, "export_expired", "The export file has expired")
    if r.file_state != "ready" or not r.file_path:
        raise ApiError(410, "export_missing", "The export file is not available")
    try:
        path = rt.operations.store.path(r.file_path)
    except ValueError:
        raise ApiError(410, "export_missing", "The export file is not available") from None
    if not await asyncio.to_thread(path.is_file):
        # the row stops offering Download (`removed`) and the panels learn it at once
        if await rt.operations.mark_removed([op_id]):
            op = await one_out(rt, session, await _fetch(session, op_id), role, auth_kind)
            rt.hub.send_to_user(user.id, "operation.update", {"id": op_id, "operation": op})
        raise ApiError(410, "export_missing", "The export file is not on the server any more")
    name = r.file_name or path.name
    ascii_name = name.encode("ascii", "replace").decode("ascii").replace("?", "_")
    ascii_name = ascii_name.replace('"', "_").replace("\\", "_")
    disposition = f'attachment; filename="{ascii_name}"'
    if ascii_name != name:
        disposition += f"; filename*=UTF-8''{quote(name)}"
    # a slow GB-scale download must not hold a pooled DB connection ("idle in transaction")
    # for the whole transfer; like `api/audit.py` export_audit
    await session.close()
    return FileResponse(
        path,
        media_type=r.file_media_type or "application/octet-stream",
        headers={
            "Content-Disposition": disposition,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
