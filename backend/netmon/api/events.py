from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Query
from sqlalchemy import case, func, select, true
from sqlalchemy.orm import aliased

from netmon.api.common import csv_list
from netmon.api.deps import DB, RT, Page, Paging, Viewer
from netmon.api.errors import validation_error
from netmon.models import Event
from netmon.services import severity as severity_svc
from netmon.services.serialize import event_out, page
from netmon.services.status import load_inventory

router = APIRouter()
HOLD_REASONS = ("rule_delay", "dependency", "grouping_window", "maintenance", "flapping")
# [infra-S3] S3-09 `log` / `source` filters (api.md § [infra-S3] Type changes, GET /api/events):
# at most 20 values each (one index lookup per value on the side table), each <= 256 characters
FIELD_FILTER_MAX_VALUES = 20
FIELD_FILTER_MAX_LEN = 256
VENDOR_KIND = "infra_vendor_event"


def _field_values(values: list[str] | None, loc: str) -> list[str]:
    out = [v for v in values or [] if v != ""]
    if len(out) > FIELD_FILTER_MAX_VALUES:
        raise validation_error(
            ["query", loc],
            f"at most {FIELD_FILTER_MAX_VALUES} values (each is one index lookup on the "
            "vendor-event fields)",
        )
    for v in out:
        if len(v) > FIELD_FILTER_MAX_LEN:
            raise validation_error(["query", loc], f"at most {FIELD_FILTER_MAX_LEN} characters")
    return [v.lower() for v in out]


def _vendor_out(r: Any) -> dict[str, Any] | None:
    """[infra-S3] `Event.vendor` of an `infra_vendor_event` row (null for rows written before
    0037); values cleaned again on the way out (control characters, secret patterns)."""
    if r.v_level is None:
        return None
    from netmon.infra.vendor_events import clean

    def c(v: Any, n: int) -> str | None:
        return (clean(v, n) or None) if v is not None else None

    return {
        "channel": c(r.v_channel, 128),
        "source": c(r.v_source, 256),
        "name": c(r.v_name, 128),
        "subject": c(r.v_subject, 256),
        "level": r.v_level,
    }


def _dt(value: str, loc: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00").replace(" ", "+"))
    except ValueError as exc:
        raise validation_error(["query", loc], "must be an ISO-8601 timestamp") from exc
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


async def list_events_impl(
    session: DB,
    pg: Paging,
    *,
    sensor_id: int | None = None,
    device_id: int | None = None,
    group_id: int | None = None,
    kind: str | None = None,
    status: str | None = None,
    since: str | None = None,
    until: str | None = None,
    in_maintenance: bool | None = None,
    severity: str | None = None,
    sort: str | None = None,
    noise: str | None = None,
    incident_id: int | None = None,
    hold_reason: str | None = None,
    infra_on: bool = False,
    log: list[str] | None = None,
    source: list[str] | None = None,
) -> dict:
    """[infra-S3] S3-09 `infra_on` (infra_storage or infra_servers ON): `log` / `source` filter
    vendor events on their side table (one join, device-bounded), and `Event.vendor` comes from
    one LEFT JOIN on the side table's primary key in the page statement (the count statement
    stays join-free unless filtered). OFF: both are ignored and the statements are today's."""
    from netmon.models.infra_windows import InfraVendorEventFields as Fields

    logs = _field_values(log, "log") if infra_on else []
    srcs = _field_values(source, "source") if infra_on else []
    stmt = select(Event)
    if incident_id is not None:  # [grouping]
        stmt = stmt.where(Event.incident_id == incident_id)
    if hold_reason is not None:
        if hold_reason not in HOLD_REASONS:
            raise validation_error(
                ["query", "hold_reason"], f"must be one of {', '.join(HOLD_REASONS)}"
            )
        stmt = stmt.where(Event.hold_reason == hold_reason)
    # [if-noise] "hide" (default): rows of debounced / flapping changes (and changes still in
    # their debounce hold) are left out; "include": every row; "only": just those rows
    if noise in (None, "hide"):
        stmt = stmt.where(Event.noise.is_(None))
    elif noise == "only":
        stmt = stmt.where(Event.noise.is_not(None))
    levels = severity_svc.parse_levels(csv_list(severity), ["query", "severity"])
    if levels:  # [severity] the stored severity (events written while the feature was ON)
        stmt = stmt.where(Event.severity.in_(levels))
    if in_maintenance is not None:
        stmt = stmt.where(Event.in_maintenance.is_(in_maintenance))
    if sensor_id is not None:
        stmt = stmt.where(Event.sensor_id == sensor_id)
    if device_id is not None:
        stmt = stmt.where(Event.device_id == device_id)
    if group_id is not None:
        inv = await load_inventory(session)
        gids = inv.descendants(group_id) if group_id in inv.groups else [group_id]
        stmt = stmt.where(Event.group_id.in_(gids))
    kinds = csv_list(kind)
    if kinds:
        stmt = stmt.where(Event.kind.in_(kinds))
    statuses = csv_list(status)
    if statuses:
        stmt = stmt.where(Event.new_status.in_(statuses))
    if since:
        stmt = stmt.where(Event.time >= _dt(since, "since"))
    if until:
        stmt = stmt.where(Event.time <= _dt(until, "until"))
    if logs or srcs:  # [infra-S3] only vendor events with stored fields can match
        if device_id is None and sensor_id is None:
            raise validation_error(
                ["query", "log" if logs else "source"], "needs device_id or sensor_id"
            )
        stmt = stmt.join(Fields, Fields.event_id == Event.id).where(Event.kind == VENDOR_KIND)
        if device_id is not None:
            stmt = stmt.where(Fields.device_id == device_id)
        if logs:
            stmt = stmt.where(func.lower(Fields.channel).in_(logs))
        if srcs:
            stmt = stmt.where(func.lower(Fields.source).in_(srcs))
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    order = [Event.time.desc(), Event.id.desc()]
    if sort == "severity":  # [severity] highest first (null last), then newest first
        order.insert(0, case(severity_svc.RANK, value=Event.severity, else_=0).desc())
    if not infra_on:  # today's statement exactly
        rows = (
            await session.execute(stmt.order_by(*order).offset(pg.offset).limit(pg.page_size))
        ).scalars()
        return page([event_out(e) for e in rows], total, pg.page, pg.page_size)
    # the page first (today's access path, ORDER BY + LIMIT), then the side table for those
    # rows only: one primary-key lookup per paged row, never a join over every matching event
    # (which let the planner hash-join a sequential scan of the side table on large tables)
    # A LATERAL lookup per paged row: the planner cannot turn it into a hash join over the whole
    # side table (it did on a small table in CI), so only the paged rows' fields are read.
    page_sq = stmt.order_by(*order).offset(pg.offset).limit(pg.page_size).subquery()
    ev = aliased(Event, page_sq)
    v = (
        select(
            Fields.channel.label("v_channel"),
            Fields.source.label("v_source"),
            Fields.name.label("v_name"),
            Fields.subject.label("v_subject"),
            Fields.level.label("v_level"),
        )
        .where(Fields.event_id == ev.id)
        .limit(1)
        .lateral("v")
    )
    page_order = [ev.time.desc(), ev.id.desc()]
    if sort == "severity":
        page_order.insert(0, case(severity_svc.RANK, value=ev.severity, else_=0).desc())
    paged = (
        select(ev)
        .outerjoin(v, true())
        .add_columns(v.c.v_channel, v.c.v_source, v.c.v_name, v.c.v_subject, v.c.v_level)
        .order_by(*page_order)
    )
    items = []
    for r in (await session.execute(paged)).all():
        out = event_out(r[0])
        if r[0].kind == VENDOR_KIND:  # present only on vendor events
            out["vendor"] = _vendor_out(r)
        items.append(out)
    return page(items, total, pg.page, pg.page_size)


@router.get("/api/events")
async def list_events(
    _: Viewer,
    rt: RT,
    session: DB,
    pg: Page,
    sensor_id: int | None = None,
    device_id: int | None = None,
    group_id: int | None = None,
    kind: str | None = None,
    status: str | None = None,
    since: str | None = None,
    until: str | None = None,
    in_maintenance: bool | None = None,
    severity: str | None = None,
    sort: str | None = Query(default=None, pattern="^(time|severity)$"),
    noise: str | None = Query(default=None, pattern="^(hide|include|only)$"),
    incident_id: int | None = None,  # [grouping]
    hold_reason: str | None = None,
    log: list[str] | None = Query(default=None),  # [infra-S3] repeatable
    source: list[str] | None = Query(default=None),  # [infra-S3] repeatable
) -> dict:
    from netmon.infra.bindings.service import infra_in_use

    # [1.11 stage D] the areas are removed: the filters (and the vendor fields) are there while
    # infrastructure is in use (the collector's plan, read in memory: no extra statement); a
    # network-only installation gets today's statements and answer exactly
    infra_on = infra_in_use(rt)
    out = await list_events_impl(
        session,
        pg,
        sensor_id=sensor_id,
        device_id=device_id,
        group_id=group_id,
        kind=kind,
        status=status,
        since=since,
        until=until,
        in_maintenance=in_maintenance,
        severity=severity,
        sort=sort,
        noise=noise,
        incident_id=incident_id,
        hold_reason=hold_reason,
        infra_on=infra_on,
        log=log,
        source=source,
    )
    if not infra_on:  # [infra-S3] not in use: the parameters are ignored (today's answer)
        ignored = [k for k, v in (("log", log), ("source", source)) if v]
        if ignored:
            out["filters_ignored"] = ignored
    return out


@router.get("/api/events/noisy-sensors")
async def noisy_sensors(
    _: Viewer,
    rt: RT,
    session: DB,
    hours: int = Query(default=24, ge=1, le=720),
    limit: int = Query(default=20, ge=1, le=100),
) -> dict:
    """[if-noise] The sensors with the most status changes in the last `hours` (every change,
    shown or hidden by the debounce / flapping protection), noisiest first."""
    from sqlalchemy import text

    from netmon.services.serialize import iso

    rows = (
        await session.execute(
            text(
                """
                SELECT e.sensor_id, count(*) AS changes,
                       count(*) FILTER (WHERE e.noise IS NULL) AS shown,
                       count(*) FILTER (WHERE e.noise IN ('debounced','flapping')) AS hidden,
                       max(e.time) AS last_change,
                       s.name AS sensor_name, s.type AS sensor_type, s.status,
                       s.noise_debounce, s.noise_flap, s.noise_debounce_polls,
                       s.noise_debounce_min_s,
                       d.id AS device_id, d.name AS device_name,
                       EXISTS (SELECT 1 FROM events f WHERE f.sensor_id = e.sensor_id
                               AND f.kind = 'sensor_flapping' AND f.flap_end IS NULL)
                           AS flapping
                FROM events e
                JOIN sensors s ON s.id = e.sensor_id
                JOIN devices d ON d.id = s.device_id
                WHERE e.kind = 'status_change' AND e.time >= now() - make_interval(hours => :h)
                GROUP BY e.sensor_id, s.id, d.id
                ORDER BY changes DESC, e.sensor_id
                LIMIT :n
                """
            ),
            {"h": hours, "n": limit},
        )
    ).all()
    total = (
        await session.execute(
            text(
                "SELECT count(*) FROM events WHERE kind = 'status_change' "
                "AND time >= now() - make_interval(hours => :h)"
            ),
            {"h": hours},
        )
    ).scalar_one()
    from netmon.services import noise_override as noise_ov

    eff = await noise_ov.effective_for_sensors(
        session, [int(r.sensor_id) for r in rows], noise_ov.glob_of(rt)
    )
    return {
        "hours": hours,
        "total_changes": int(total),
        "items": [
            {
                "sensor_id": r.sensor_id,
                "sensor_name": r.sensor_name,
                "sensor_type": r.sensor_type,
                "status": r.status,
                "device_id": r.device_id,
                "device_name": r.device_name,
                "changes": int(r.changes),
                "shown": int(r.shown),
                "hidden": int(r.hidden),
                "last_change": iso(r.last_change),
                "flapping": bool(r.flapping),
                # [if-noise] the sensor's own overrides and what applies (quick action)
                "event_noise": noise_ov.override_of(r._mapping),
                "effective_event_noise": eff[r.sensor_id].out() if r.sensor_id in eff else None,
            }
            for r in rows
        ],
    }
