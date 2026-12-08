"""[ops] The existing asynchronous subsystems as operations (architecture § 18.5).

Two parts:

- small helpers the routes and subsystems use to create and drive their operation without
  depending on whether the record could be written: `start_op` never raises (a failure, or a
  runtime without `rt.operations`, gives `None`), `ensure(op)` turns `None` into a no-op handle,
  so the subsystem code calls `op.progress(...)` unconditionally;
- the "Run again" adapters of these kinds (`RERUN`): they start the same work through the same
  path as the original endpoint (same checks, same audit rows, same errors) from the stored
  `input`, with the new handle.

Nothing here imports a subsystem at module level (the subsystems import this module).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from netmon.operations.service import TooManyOperations

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.operations")


# ---------------------------------------------------------------------- no-op handle
class _NoopHandle:
    """Stands in for a missing operation: every method does nothing."""

    id = None
    cancel_requested = False

    def running(self) -> None:
        return None

    def progress(self, *args: Any, **kwargs: Any) -> None:
        return None

    def fail_item(self, *args: Any, **kwargs: Any) -> None:
        return None

    def set_result(self, *args: Any, **kwargs: Any) -> None:
        return None

    def add_result(self, *args: Any, **kwargs: Any) -> None:
        return None

    def set_target(self, *args: Any, **kwargs: Any) -> None:
        return None

    def on_cancel(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def finish(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def discard(self) -> None:
        return None

    def __bool__(self) -> bool:
        return False


NOOP: Any = _NoopHandle()


def ensure(op: Any) -> Any:
    """`op`, or the no-op handle when there is none."""
    return NOOP if op is None else op


def op_id(op: Any) -> int | None:
    """The id for the additive `operation_id` response field (null: no record)."""
    return None if op is None else getattr(op, "id", None)


def target(type_: str, id_: int | None, name: str | None) -> Any:
    try:
        from netmon.operations.service import Target
    except ImportError:  # no operations service in this build: nothing records it
        return None
    return Target(type=type_, id=None if id_ is None else int(id_), name=name)


def result(type_: str, id_: int | None = None, key: str | None = None) -> Any:
    try:
        from netmon.operations.service import ResultRef
    except ImportError:  # no operations service in this build: nothing records it
        return None
    return ResultRef(type=type_, id=None if id_ is None else int(id_), key=key)


async def start_op(
    rt: Runtime | Any,
    *,
    user_id: int | None,
    kind: str,
    params: Mapping[str, Any] | None = None,
    target: Any = None,
    total: int | None = None,
    result: Any = None,
    input: Mapping[str, Any] | None = None,
    origin: str = "user",
    queued: bool = False,
    strict: bool = False,
) -> Any:
    """Create the operation of an existing subsystem (architecture § 18.4: a record that cannot
    be written never stops the work). Returns the handle or None. `strict` ("Run again"): the
    record is required, a failure raises (500) and nothing runs."""
    svc = getattr(rt, "operations", None)
    if strict:
        if svc is None:
            raise RuntimeError("no operations service")
        return await svc.start(
            user_id=int(user_id),  # type: ignore[arg-type]
            kind=kind,
            params=params,
            target=target,
            total=total,
            queued=queued,
            origin=origin,  # type: ignore[arg-type]
            input=input,
            result=result,
            strict=True,
        )
    if svc is None or user_id is None:
        return None
    try:
        return await svc.start(
            user_id=int(user_id),
            kind=kind,
            params=params,
            target=target,
            total=total,
            queued=queued,
            origin=origin,  # type: ignore[arg-type]
            input=input,
            result=result,
        )
    except TooManyOperations:
        raise  # [ops] R5: 409 before the subsystem starts anything
    except Exception as exc:  # noqa: BLE001
        log.warning("Cannot record the %s operation: %s", kind, type(exc).__name__)
        return None


async def check_limit(rt: Runtime | Any, user_id: int | None) -> None:
    """[ops] R5: `409 too_many_operations` before a route writes anything (audit rows)."""
    svc = getattr(rt, "operations", None)
    if svc is not None and user_id is not None:
        await svc.check_active_limit(int(user_id))


async def discard(op: Any) -> None:
    """The subsystem refused to start (busy, invalid): the row goes away."""
    if op is None:
        return
    try:
        await op.discard()
    except Exception as exc:  # noqa: BLE001
        log.warning("Cannot discard operation %s: %s", getattr(op, "id", None), exc)


async def finish(op: Any, state: str, **kwargs: Any) -> None:
    """`op.finish` that never raises into the subsystem (the service already promises it;
    this also covers a detached or absent handle)."""
    if op is None:
        return
    try:
        await op.finish(state, **kwargs)
    except Exception as exc:  # noqa: BLE001
        log.warning("Cannot finish operation %s: %s", getattr(op, "id", None), exc)


def too_many(loc: list[Any], limit: int, kind: str, what: str = "items") -> Exception:
    """[ops] A synchronous endpoint above its (setting) ceiling: 422 validation_error with the
    same `loc` as before, plus `max` and `use_kind` (api.md § The synchronous endpoints stay)."""
    from netmon.api.errors import ApiError

    return ApiError(
        422,
        "validation_error",
        f"At most {limit} {what} per request; use POST /api/operations (kind {kind}) for more",
        [{"loc": loc, "msg": f"at most {limit} items", "max": limit, "use_kind": kind}],
    )


def params_loc(exc: Any) -> Any:
    """[ops] An old endpoint's ApiError for `POST /api/operations`: every `loc` that starts with
    "body" is moved under ["body", "params", ...]."""
    details = getattr(exc, "details", None)
    if isinstance(details, list):
        for d in details:
            loc = d.get("loc") if isinstance(d, dict) else None
            if isinstance(loc, list) and loc[:1] == ["body"] and loc[1:2] != ["params"]:
                d["loc"] = ["body", "params", *loc[1:]]
    return exc


# ---------------------------------------------------------------------- [ops-sched]
async def schedule_owner(rt: Runtime | Any, table: str, row_id: int) -> int | None:
    """[ops-sched] The user whose schedule this is, when that user asked to see scheduled runs
    (`operations.scheduled`), else None. Read once per run. `table` is a fixed name."""
    if table not in ("discovery_profiles", "reports"):
        raise ValueError(table)
    if getattr(rt, "operations", None) is None:
        return None
    try:
        async with rt.sessionmaker() as session:
            row = (
                await session.execute(
                    text(
                        f"SELECT u.id, u.preferences FROM {table} t "  # noqa: S608
                        "JOIN users u ON u.id = t.configured_by WHERE t.id = :id"
                    ),
                    {"id": int(row_id)},
                )
            ).first()
    except Exception as exc:  # noqa: BLE001
        log.warning("Cannot read the schedule owner of %s %s: %s", table, row_id, exc)
        return None
    if row is None:
        return None
    from netmon.services import preferences

    if preferences.clean(row.preferences).get("operations.scheduled") is True:
        return int(row.id)
    return None


async def set_configured_by(session: Any, table: str, row_id: int, user_id: int | None) -> None:
    """[ops-sched] Remember who saved the schedule (in the caller's transaction)."""
    if table not in ("discovery_profiles", "reports") or user_id is None:
        return
    await session.execute(
        text(f"UPDATE {table} SET configured_by = :u WHERE id = :id"),  # noqa: S608
        {"u": int(user_id), "id": int(row_id)},
    )


# ---------------------------------------------------------------------- Run again
# registry `rerun_handler` adapters: ``async def fn(ctx: StartContext, input) -> Handle``. Each
# runs the original route's start path (same checks, audit rows and errors) with the stored
# input and returns the NEW handle (started strict: a database failure answers 500). They are
# called after the registry's role / session / feature checks.


def _not_rerunnable(why: str) -> Exception:
    from netmon.api.errors import ApiError

    return ApiError(409, "not_rerunnable", why)


def _int(value: Any) -> int | None:
    try:
        return None if value is None or isinstance(value, bool) else int(value)
    except (TypeError, ValueError):
        return None


async def rerun_discovery_scan(ctx: Any, input: Mapping[str, Any] | None) -> Any:
    """Only a profile scan: an ad-hoc scan's typed credentials are not kept."""
    from netmon.api.discovery import start_profile_scan

    profile_id = _int((input or {}).get("profile_id"))
    if profile_id is None:
        raise _not_rerunnable("Only a profile scan can be run again")
    _out, op = await start_profile_scan(
        ctx.rt, ctx.session, ctx.user, ctx.audit, profile_id, strict=True
    )
    return op


async def rerun_topology_refresh(ctx: Any, input: Mapping[str, Any] | None) -> Any:  # noqa: ARG001
    from netmon.api.topology import start_topology_refresh

    _out, op = await start_topology_refresh(ctx.rt, ctx.user, strict=True)
    return op


async def rerun_config_backup(ctx: Any, input: Mapping[str, Any] | None) -> Any:
    """`device_id`: "Back up now" of one device; else the run over `device_ids` (null = all)."""
    from netmon.api.configbackup import start_backup_run, start_device_backup

    data = dict(input or {})
    device_id = _int(data.get("device_id"))
    if device_id is not None:
        _out, op = await start_device_backup(ctx.rt, ctx.session, ctx.user, device_id, strict=True)
        return op
    ids = data.get("device_ids")
    device_ids = None if ids is None else [i for i in (_int(x) for x in ids) if i is not None]
    _out, op = await start_backup_run(
        ctx.rt, ctx.session, ctx.user, ctx.audit, device_ids, strict=True
    )
    return op


async def rerun_ports_refresh(ctx: Any, input: Mapping[str, Any] | None) -> Any:
    from netmon.api.ports import start_ports_refresh

    device_id = _int((input or {}).get("device_id"))
    if device_id is None:
        raise _not_rerunnable("Nothing to run again")
    _out, op = await start_ports_refresh(ctx.rt, ctx.session, ctx.user, device_id, strict=True)
    return op


async def rerun_report_run(ctx: Any, input: Mapping[str, Any] | None) -> Any:
    """The same report, period and `send` as the original run."""
    from netmon.api.reports import RunIn, start_report_run

    data = dict(input or {})
    report_id = _int(data.get("report_id"))
    if report_id is None:
        raise _not_rerunnable("Nothing to run again")
    body = RunIn(
        period_start=data.get("period_start"),
        period_end=data.get("period_end"),
        send=bool(data.get("send")),
    )
    _out, op = await start_report_run(
        ctx.rt, ctx.session, ctx.user, ctx.audit, report_id, body, strict=True
    )
    return op
