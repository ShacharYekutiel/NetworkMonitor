"""[notif-log] The notification send log (api.md "[notif-log]"). Admin only, like the
notification channels page."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Page
from netmon.api.errors import validation_error
from netmon.services import notification_log as nlog
from netmon.services.serialize import iso, page

router = APIRouter()

MAX_Q = 200


def _csv(value: str | None, allowed: tuple[str, ...], name: str) -> list[str] | None:
    if value is None or value.strip() == "":
        return None
    out = [v.strip() for v in value.split(",") if v.strip()]
    bad = [v for v in out if v not in allowed]
    if bad:
        raise validation_error(["query", name], f"unknown value(s): {bad}")
    return sorted(set(out))


def _ts(value: str | None, name: str) -> datetime | None:
    if value is None or value == "":
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00").replace(" ", "+"))
    except ValueError as exc:
        raise validation_error(["query", name], "must be an ISO-8601 timestamp") from exc
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _ref(id_: Any, name: Any, exists: bool) -> dict[str, Any] | None:
    if id_ is None and name is None:
        return None
    return {"id": int(id_) if id_ is not None and exists else None, "name": name or ""}


def entry_out(r: Any) -> dict[str, Any]:
    channel = None
    if r.channel_id is not None or r.channel_name is not None:
        channel = {
            "id": int(r.channel_id) if r.channel_id is not None and r.ch_exists else None,
            "name": r.channel_name or "",
            "type": r.channel_type,
        }
    return {
        "id": int(r.id),
        "time": iso(r.time),
        "outcome": r.outcome,
        "stage": r.stage,
        "reason": r.reason,
        "channel": channel,
        "rule": _ref(r.rule_id, r.rule_name, bool(r.rule_exists)),
        "sensor": _ref(r.sensor_id, r.sensor_name, bool(r.sensor_exists)),
        "device": _ref(r.device_id, r.device_name, bool(r.device_exists)),
        "old_status": r.old_status,
        "new_status": r.new_status,
        "severity": r.severity,
        "duration_ms": r.duration_ms,
        "transport_status": r.transport_status,
        "error_class": r.error_class,
        "error": r.error,
        "attempt": int(r.attempt or 1),
        "will_retry": bool(r.will_retry),
        "incident_id": int(r.incident_id) if r.incident_id is not None else None,
        "detail": r.detail if isinstance(r.detail, dict) else None,
    }


SELECT = """
SELECT l.*,
    EXISTS (SELECT 1 FROM notification_channels c WHERE c.id = l.channel_id) AS ch_exists,
    EXISTS (SELECT 1 FROM alert_rules x WHERE x.id = l.rule_id) AS rule_exists,
    EXISTS (SELECT 1 FROM sensors x WHERE x.id = l.sensor_id) AS sensor_exists,
    EXISTS (SELECT 1 FROM devices x WHERE x.id = l.device_id) AS device_exists
FROM notification_log l
"""


@router.get("/api/notification-log")
async def list_log(
    _: Admin,
    session: DB,
    pg: Page,
    outcome: str | None = None,
    stage: str | None = None,
    reason: str | None = None,
    channel_id: int | None = None,
    rule_id: int | None = None,
    device_id: int | None = None,
    sensor_id: int | None = None,
    incident_id: int | None = None,
    from_: Annotated[str | None, Query(alias="from")] = None,
    to: str | None = None,
    q: Annotated[str | None, Query(max_length=MAX_Q)] = None,
) -> dict:
    where: list[str] = []
    params: dict[str, Any] = {}
    for name, value, allowed in (
        ("outcome", outcome, nlog.OUTCOMES),
        ("stage", stage, nlog.STAGES),
        ("reason", reason, nlog.REASONS),
    ):
        vals = _csv(value, allowed, name)
        if vals is not None:
            where.append(f"l.{name} = ANY(:{name})")
            params[name] = vals
    for name, value in (
        ("channel_id", channel_id),
        ("rule_id", rule_id),
        ("device_id", device_id),
        ("sensor_id", sensor_id),
        ("incident_id", incident_id),
    ):
        if value is None:
            continue
        if name == "rule_id":
            # a grouped / per-run message stands for several rules: they are listed in the row's
            # detail, not in rule_id, and the rule filter must still find the message
            where.append(
                "(l.rule_id = :rule_id OR (jsonb_typeof(l.detail->'rules') = 'array' AND "
                "l.detail->'rules' @> "
                "jsonb_build_array(jsonb_build_object('id', CAST(:rule_id AS int)))))"
            )
        else:
            where.append(f"l.{name} = :{name}")
        params[name] = int(value)
    t_from, t_to = _ts(from_, "from"), _ts(to, "to")
    if t_from is not None and t_to is not None and t_from > t_to:
        raise validation_error(["query", "from"], "from must not be after to")
    if t_from is not None:
        where.append("l.time >= :t_from")
        params["t_from"] = t_from
    if t_to is not None:
        where.append("l.time < :t_to")
        params["t_to"] = t_to
    if q is not None and q.strip():
        pat = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append(
            "(l.channel_name ILIKE :q OR l.rule_name ILIKE :q OR l.sensor_name ILIKE :q "
            "OR l.device_name ILIKE :q OR l.error ILIKE :q "
            "OR CAST(l.detail->'rules' AS text) ILIKE :q)"
        )
        params["q"] = pat
    cond = (" WHERE " + " AND ".join(where)) if where else ""
    total = (
        await session.execute(
            text(f"SELECT count(*) FROM notification_log l{cond}"),  # noqa: S608 - fixed parts
            params,
        )
    ).scalar_one()
    rows = (
        await session.execute(
            text(  # noqa: S608 - fixed parts, values bound
                f"{SELECT}{cond} ORDER BY l.time DESC, l.id DESC LIMIT :lim OFFSET :off"
            ),
            {**params, "lim": pg.page_size, "off": pg.offset},
        )
    ).all()
    return page([entry_out(r) for r in rows], int(total), pg.page, pg.page_size)


@router.get("/api/notification-log/summary")
async def summary(
    _: Admin,
    rt: RT,
    session: DB,
    hours: Annotated[int, Query(ge=1, le=720)] = 24,
) -> dict:
    since = rt.clock.now() - timedelta(hours=hours)
    counts = {o: 0 for o in nlog.OUTCOMES}
    for r in await session.execute(
        text(
            "SELECT outcome, count(*) AS n FROM notification_log WHERE time >= :s GROUP BY outcome"
        ),
        {"s": since},
    ):
        counts[r.outcome] = int(r.n)
    by_reason = {
        r.reason: int(r.n)
        for r in await session.execute(
            text(
                "SELECT reason, count(*) AS n FROM notification_log WHERE time >= :s "
                "AND outcome = 'skipped' GROUP BY reason ORDER BY reason"
            ),
            {"s": since},
        )
    }
    chans: dict[int, dict[str, Any]] = {}
    for c in await session.execute(text("SELECT id, name, type FROM notification_channels")):
        chans[int(c.id)] = _chan_summary(int(c.id), c.name, c.type)
    for r in await session.execute(
        text(
            """
            SELECT channel_id,
                   (array_agg(channel_name ORDER BY time DESC, id DESC))[1] AS name,
                   (array_agg(channel_type ORDER BY time DESC, id DESC))[1] AS type,
                   count(*) FILTER (WHERE outcome = 'sent') AS sent,
                   count(*) FILTER (WHERE outcome = 'failed') AS failed,
                   count(*) FILTER (WHERE outcome = 'skipped') AS skipped,
                   max(time) FILTER (WHERE outcome = 'sent') AS last_sent_at
            FROM notification_log WHERE time >= :s AND channel_id IS NOT NULL
            GROUP BY channel_id
            """
        ),
        {"s": since},
    ):
        cid = int(r.channel_id)
        item = chans.get(cid)
        if item is None:  # a deleted channel with rows in the period
            item = chans[cid] = _chan_summary(None, r.name, r.type)
        item.update(
            sent=int(r.sent),
            failed=int(r.failed),
            skipped=int(r.skipped),
            last_sent_at=iso(r.last_sent_at),
        )
    for r in await session.execute(
        text(
            "SELECT DISTINCT ON (channel_id) channel_id, time, error_class, error "
            "FROM notification_log WHERE time >= :s AND outcome = 'failed' "
            "AND channel_id IS NOT NULL ORDER BY channel_id, time DESC, id DESC"
        ),
        {"s": since},
    ):
        item = chans.get(int(r.channel_id))
        if item is not None:
            item["last_failure"] = {
                "time": iso(r.time),
                "error_class": r.error_class,
                "error": r.error,
            }
    out = [
        chans[k] for k in sorted(chans, key=lambda k: (str(chans[k]["channel"]["name"]).lower(), k))
    ]
    return {
        "hours": hours,
        "since": iso(since),
        "counts": counts,
        "skipped_by_reason": by_reason,
        "channels": out,
    }


def _chan_summary(cid: int | None, name: Any, type_: Any) -> dict[str, Any]:
    return {
        "channel": {"id": cid, "name": name or "", "type": type_},
        "sent": 0,
        "failed": 0,
        "skipped": 0,
        "last_sent_at": None,
        "last_failure": None,
    }


async def channel_stats(session: Any, ids: list[int]) -> dict[int, dict[str, Any]]:
    """`last_sent_at`, `last_failed_at`, `last_error` of channels, from the log (2 queries)."""
    out = {int(i): {"last_sent_at": None, "last_failed_at": None, "last_error": None} for i in ids}
    if not ids:
        return out
    for r in await session.execute(
        text(
            "SELECT c.id, (SELECT max(time) FROM notification_log l WHERE l.channel_id = c.id "
            "AND l.outcome = 'sent') AS last_sent FROM unnest(CAST(:i AS integer[])) AS c(id)"
        ),
        {"i": sorted(out)},
    ):
        out[int(r.id)]["last_sent_at"] = iso(r.last_sent)
    for r in await session.execute(
        text(
            "SELECT c.id, f.time, f.error FROM unnest(CAST(:i AS integer[])) AS c(id) "
            "CROSS JOIN LATERAL (SELECT time, error FROM notification_log l "
            "WHERE l.channel_id = c.id AND l.outcome = 'failed' "
            "ORDER BY time DESC, id DESC LIMIT 1) f"
        ),
        {"i": sorted(out)},
    ):
        out[int(r.id)]["last_failed_at"] = iso(r.time)
        out[int(r.id)]["last_error"] = r.error
    return out
