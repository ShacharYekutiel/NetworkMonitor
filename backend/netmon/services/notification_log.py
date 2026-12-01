"""[notif-log] Notification send log (release 1.8.0, data-model "[notif-log]", api.md
"[notif-log]").

One row per delivery attempt to one channel (`sent` / `failed`) and per decision not to send
(`skipped` with a reason code). The engine and the other senders collect `Entry` objects at the
places where they already decide or send, and write them in batches with `write()` (one INSERT
for any number of rows); `publish()` sends one admin-only WebSocket message per batch.

Nothing here ever changes a send decision, and a failure to log never fails a send.

Secrets: no URL, token, header value, password or message body is stored. Error texts go
through `redact()` (URLs reduced to scheme://host/..., the channel's own secrets replaced, the
generic secret patterns of the assistant redaction) and are capped."""

from __future__ import annotations

import asyncio
import contextvars
import errno
import json
import logging
import re
import socket
import ssl
import time as _time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text

from netmon.services.serialize import iso

log = logging.getLogger("netmon.notification_log")

OUTCOMES = ("sent", "failed", "skipped")
STAGES = (
    "problem",
    "recovery",
    "escalation",
    "reminder",
    "incident_problem",
    "incident_summary",
    "incident_escalation",
    "incident_reminder",
    "incident_update",
    "incident_partial_recovery",
    "incident_recovery",
    "backup_run_report",  # [backup-report] one message per (rule, channel) of a backup run
    "backup_run_recovery",
    "test",
    "existing_problems",
    "discovery",
    "report",
    "digest",
    "ai_note",
)
REASONS = (
    "no_matching_rule",
    "rule_disabled",
    "status_not_in_rule",
    "severity_filtered",
    "not_in_rule_scope",
    "rule_has_no_channels",
    "acknowledged",
    "maintenance",
    "flapping",
    "dependency_parent_down",
    "held_by_grouping",
    "joined_incident",
    "covered_by_incident",
    "dedupe_same_channel",
    "already_attempted",
    "delay_not_elapsed_then_recovered",
    "problem_not_notified",
    "channel_disabled",
    "channel_deleted",
    "in_backup_run_report",  # [backup-report] folded into its run's report
)
ERROR_CLASSES = (
    "timeout",
    "dns",
    "tls",
    "connection_refused",
    "unreachable",
    "connection",
    "http_4xx",
    "http_5xx",
    "rate_limited",
    "auth",
    "smtp_rejected",
    "egress_blocked",
    "not_configured",
    "invalid_config",
    "other",
)
RETENTION_DEFAULT = 30
RETENTION_LIMITS = (1, 365)
SETTINGS_DEFAULTS: dict[str, Any] = {
    "notification_log_retention_days": RETENTION_DEFAULT,
    "notification_log_unmatched": True,
}
MAX_ERROR = 300
MAX_NAME = 200
MAX_IDS = 50
WS_TYPE = "notification_log.created"

# ---------------------------------------------------------------- transport result
# The senders note the target's answer here (HTTP status, Telegram ok, SMTP reply code) so the
# caller can log it without changing their return values. `attempt()` installs a fresh holder.
_TRANSPORT: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "netmon_notif_transport", default=None
)


def note_transport(status: str) -> None:
    holder = _TRANSPORT.get()
    if holder is not None:
        holder["status"] = str(status)[:40]


# ---------------------------------------------------------------- entries
@dataclass
class Entry:
    time: datetime
    outcome: str
    stage: str
    reason: str | None = None
    channel_id: int | None = None
    channel_name: str | None = None
    channel_type: str | None = None
    rule_id: int | None = None
    rule_name: str | None = None
    sensor_id: int | None = None
    sensor_name: str | None = None
    device_id: int | None = None
    device_name: str | None = None
    old_status: str | None = None
    new_status: str | None = None
    severity: str | None = None
    duration_ms: int | None = None
    transport_status: str | None = None
    error_class: str | None = None
    error: str | None = None
    attempt: int = 1
    will_retry: bool = False
    incident_id: int | None = None
    event_id: int | None = None
    detail: dict[str, Any] | None = None

    def row(self) -> dict[str, Any]:
        d = asdict(self)
        d["time"] = iso(self.time)
        for k in ("channel_name", "rule_name", "sensor_name", "device_name"):
            if d[k] is not None:
                d[k] = str(d[k])[:MAX_NAME]
        return d


def channel_ref(channel: dict[str, Any] | None) -> dict[str, Any]:
    if not channel:
        return {}
    return {
        "channel_id": channel.get("id"),
        "channel_name": channel.get("name"),
        "channel_type": channel.get("type"),
    }


def row_ref(r: Any, sev_on: bool = False) -> dict[str, Any]:
    """Snapshot fields of a claimed alert_state row (engine / incidents)."""
    return {
        "rule_id": _int(getattr(r, "rule_id", None)),
        "rule_name": getattr(r, "rule_name", None),
        "sensor_id": _int(getattr(r, "sensor_id", None)),
        "sensor_name": getattr(r, "sname", None),
        "device_id": _int(getattr(r, "device_id", None)),
        "device_name": getattr(r, "dname", None),
        "new_status": getattr(r, "status", None)
        if getattr(r, "status", None) in ("down", "warning", "up")
        else None,
        "severity": getattr(r, "sensor_severity", None) if sev_on else None,
        "event_id": _int(getattr(r, "event_id", None)),
    }


def _int(v: Any) -> int | None:
    try:
        return None if v is None else int(v)
    except (TypeError, ValueError):
        return None


def inactive_reason(r: Any) -> str:
    """Why an engine row's rule no longer applies at send time (`_active` false)."""
    if not getattr(r, "rule_enabled", True):
        return "rule_disabled"
    if not getattr(r, "rule_covers", True):
        return "not_in_rule_scope"
    return "status_not_in_rule"


# ---------------------------------------------------------------- redaction
_URL = re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,15})://([^\s/?#'\"<>]*)[^\s'\"<>]*")


def _url_sub(m: re.Match[str]) -> str:
    host = m.group(2).rsplit("@", 1)[-1]  # never the userinfo
    return f"{m.group(1)}://{host}/…"


def channel_secrets(config: dict[str, Any] | None, smtp: dict[str, Any] | None = None) -> list[str]:
    """The secret values of a channel config (and SMTP) that must never reach the log."""
    out: list[str] = []
    cfg = config or {}
    for k in ("url", "bot_token", "secret", "token", "password"):
        v = cfg.get(k)
        if isinstance(v, str) and v:
            out.append(v)
    headers = cfg.get("headers")
    if isinstance(headers, dict):
        out += [str(v) for v in headers.values() if v]
    if smtp and smtp.get("password"):
        out.append(str(smtp["password"]))
    return out


def redact(value: Any, secrets: Iterable[str] = ()) -> str:
    from netmon.assistant.redact import SECRET_MARK, clean_control, redact_secrets

    s = str(value or "")
    for sec in sorted({x for x in secrets if x and len(x) >= 4}, key=len, reverse=True):
        s = s.replace(sec, SECRET_MARK)
    s = _URL.sub(_url_sub, s)
    s = redact_secrets(s)
    s = clean_control(s).strip()
    if len(s) > MAX_ERROR:
        s = s[: MAX_ERROR - 1] + "…"
    return s


def failure_event_text(channel_name: Any, error: Any, secrets: Iterable[str] = ()) -> str:
    """The message of the `notification` event written when a send attempt failed: worded as
    a failed attempt, the error redacted like the send log (events are readable by viewers)."""
    err = redact(str(error or "") or "error", secrets) or "error"
    return f"Notification to {channel_name} failed (not delivered): {err}"[:1000]


# ---------------------------------------------------------------- error classes
_HTTP = re.compile(r"\bHTTP (\d{3})\b")
_ERRNO = re.compile(r"\[errno (\d+)\]")
REFUSED_ERRNOS = {errno.ECONNREFUSED, 10061}  # 10061: WSAECONNREFUSED
UNREACHABLE_ERRNOS = {
    errno.EHOSTUNREACH,
    errno.ENETUNREACH,
    getattr(errno, "EHOSTDOWN", -1),
    10065,  # WSAEHOSTUNREACH
    10051,  # WSAENETUNREACH
}
_UNREACHABLE = ("no route to host", "network is unreachable", "host is unreachable")
_DNS = (
    "name or service not known",
    "nodename nor servname",
    "temporary failure in name resolution",
    "no address associated",
    "getaddrinfo failed",
    "name resolution",
    "could not resolve",
)


def _chain(exc: BaseException) -> list[BaseException]:
    out: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None and cur not in out and len(out) < 8:
        out.append(cur)
        cur = cur.__cause__ or cur.__context__
    return out


def classify(exc: BaseException) -> tuple[str, str | None]:
    """(error class, transport status from the error when known: "HTTP 500", "550")."""
    try:
        import aiosmtplib
    except ImportError:  # pragma: no cover
        aiosmtplib = None  # type: ignore[assignment]
    import httpx

    from netmon.util.egress import EgressBlocked

    chain = _chain(exc)
    msgs = " | ".join(str(e) for e in chain).lower()
    status: str | None = None
    smtp_code: int | None = None
    if aiosmtplib is not None:
        for e in chain:
            if isinstance(e, aiosmtplib.SMTPResponseException):
                smtp_code = int(e.code)
                status = str(e.code)
                break
    m = _HTTP.search(" | ".join(str(e) for e in chain))
    http_code = int(m.group(1)) if m else None
    if http_code is not None:
        status = f"HTTP {http_code}"
    if any(isinstance(e, EgressBlocked) for e in chain) or "blocked target:" in msgs:
        return "egress_blocked", status
    if (
        any(
            isinstance(e, (httpx.TimeoutException, TimeoutError, asyncio.TimeoutError))
            for e in chain
        )
        or (
            aiosmtplib is not None
            and any(isinstance(e, aiosmtplib.SMTPTimeoutError) for e in chain)
        )
        or "timed out" in msgs
    ):
        return "timeout", status
    if aiosmtplib is not None and any(
        isinstance(e, aiosmtplib.SMTPAuthenticationError) for e in chain
    ):
        return "auth", status
    if smtp_code is not None:
        if smtp_code in (530, 534, 535, 454) and "auth" in msgs:
            return "auth", status
        if smtp_code >= 400:
            return "smtp_rejected", status
    if aiosmtplib is not None and any(
        isinstance(e, (aiosmtplib.SMTPRecipientsRefused, aiosmtplib.SMTPSenderRefused))
        for e in chain
    ):
        return "smtp_rejected", status
    if http_code is not None:
        if http_code in (401, 403):
            return "auth", status
        if http_code == 429:
            return "rate_limited", status
        if 400 <= http_code < 500:
            return "http_4xx", status
        if http_code >= 500:
            return "http_5xx", status
    if "unauthorized" in msgs or "forbidden" in msgs:
        return "auth", status
    if "too many requests" in msgs:
        return "rate_limited", status
    if any(isinstance(e, ssl.SSLError) for e in chain) or any(
        w in msgs for w in ("certificate", "ssl", "tls handshake")
    ):
        return "tls", status
    if any(isinstance(e, socket.gaierror) for e in chain) or any(w in msgs for w in _DNS):
        return "dns", status
    # errno from the exceptions or from asyncio's text ("[Errno 113] Connect call failed ...":
    # asyncio writes "Connect call failed" for every connect error, so only the errno decides)
    errnos = {e.errno for e in chain if isinstance(e, OSError) and e.errno is not None}
    errnos |= {int(x) for x in _ERRNO.findall(msgs)}
    if (
        any(isinstance(e, ConnectionRefusedError) for e in chain)
        or errnos & REFUSED_ERRNOS
        or "connection refused" in msgs
    ):
        return "connection_refused", status
    if errnos & UNREACHABLE_ERRNOS or any(w in msgs for w in _UNREACHABLE):
        return "unreachable", status
    if "not configured" in msgs or "no bot token" in msgs or "url configured" in msgs:
        return "not_configured", status
    if "invalid" in msgs and "url" in msgs:
        return "invalid_config", status
    if any(isinstance(e, (httpx.TransportError, OSError, ConnectionError)) for e in chain) or (
        aiosmtplib is not None
        and any(
            isinstance(e, (aiosmtplib.SMTPConnectError, aiosmtplib.SMTPServerDisconnected))
            for e in chain
        )
    ):
        return "connection", status
    return "other", status


# ---------------------------------------------------------------- one attempt
@dataclass
class Attempt:
    ok: bool
    receipt: Any = None
    exc: BaseException | None = None
    duration_ms: int = 0
    transport: str | None = None

    def fields(self, secrets: Iterable[str] = ()) -> dict[str, Any]:
        """outcome / duration / transport / error fields of the log row."""
        out: dict[str, Any] = {
            "outcome": "sent" if self.ok else "failed",
            "duration_ms": self.duration_ms,
            "transport_status": self.transport,
        }
        if not self.ok and self.exc is not None:
            cls, st = classify(self.exc)
            out["error_class"] = cls
            out["error"] = redact(str(self.exc) or type(self.exc).__name__, secrets) or None
            if out["transport_status"] is None:
                out["transport_status"] = st
        return out


async def attempt(fn: Callable[..., Awaitable[Any]], *args: Any, **kw: Any) -> Attempt:
    """Run one send; never raises (except cancellation)."""
    holder: dict[str, Any] = {}
    token = _TRANSPORT.set(holder)
    t0 = _time.perf_counter()
    try:
        receipt = await fn(*args, **kw)
        ok, exc = True, None
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - logged, the caller decides what to do
        receipt, ok, exc = None, False, e
    finally:
        _TRANSPORT.reset(token)
    ms = int(round((_time.perf_counter() - t0) * 1000))
    return Attempt(ok, receipt, exc, max(ms, 0), holder.get("status"))


def payload_fields(payload: dict[str, Any] | None) -> dict[str, Any]:
    p = payload or {}
    return {
        "old_status": p.get("old_status"),
        "new_status": p.get("new_status"),
        "severity": p.get("severity"),
    }


# ---------------------------------------------------------------- write / publish
_COLS = (
    ("time", "timestamptz"),
    ("outcome", "text"),
    ("stage", "text"),
    ("reason", "text"),
    ("channel_id", "integer"),
    ("channel_name", "text"),
    ("channel_type", "text"),
    ("rule_id", "integer"),
    ("rule_name", "text"),
    ("sensor_id", "integer"),
    ("sensor_name", "text"),
    ("device_id", "integer"),
    ("device_name", "text"),
    ("old_status", "text"),
    ("new_status", "text"),
    ("severity", "text"),
    ("duration_ms", "integer"),
    ("transport_status", "text"),
    ("error_class", "text"),
    ("error", "text"),
    ("attempt", "smallint"),
    ("will_retry", "boolean"),
    ("incident_id", "bigint"),
    ("event_id", "bigint"),
    ("detail", "jsonb"),
)
_INSERT = (
    "INSERT INTO notification_log ("  # noqa: S608 - fixed column names
    + ", ".join(c for c, _ in _COLS)
    + ") SELECT "
    + ", ".join(f"x.{c}" for c, _ in _COLS)
    + " FROM ROWS FROM (jsonb_to_recordset(CAST(:rows AS jsonb)) AS ("
    + ", ".join(f"{c} {t}" for c, t in _COLS)
    + ")) WITH ORDINALITY AS x("
    + ", ".join(c for c, _ in _COLS)
    + ", n) ORDER BY x.n"
)


async def write(session: Any, entries: list[Entry]) -> int:
    """Insert the rows in ONE statement (in the caller's transaction). Missing channel names
    are filled from `notification_channels` (one query, only when needed)."""
    if not entries:
        return 0
    need = sorted(
        {e.channel_id for e in entries if e.channel_id is not None and not e.channel_name}
    )
    if need:
        known = {
            int(r.id): (r.name, r.type)
            for r in await session.execute(
                text("SELECT id, name, type FROM notification_channels WHERE id = ANY(:i)"),
                {"i": need},
            )
        }
        for e in entries:
            if e.channel_id is not None and not e.channel_name:
                name, typ = known.get(int(e.channel_id), (f"#{e.channel_id}", e.channel_type))
                e.channel_name, e.channel_type = name, e.channel_type or typ
    await session.execute(
        text(_INSERT), {"rows": json.dumps([e.row() for e in entries], default=str)}
    )
    return len(entries)


def publish(rt: Any, entries: list[Entry]) -> None:
    """After commit: one admin-only WebSocket message for the batch."""
    if not entries or rt is None or getattr(rt, "hub", None) is None:
        return
    outcomes = {o: 0 for o in OUTCOMES}
    for e in entries:
        outcomes[e.outcome] = outcomes.get(e.outcome, 0) + 1
    try:
        rt.hub.broadcast(
            WS_TYPE,
            {
                "count": len(entries),
                "outcomes": outcomes,
                "channel_ids": sorted({int(e.channel_id) for e in entries if e.channel_id}),
                "latest": iso(max(e.time for e in entries)),
            },
            admin_only=True,
        )
    except Exception:  # noqa: BLE001 - only a live update
        log.debug("notification_log WS publish failed", exc_info=True)


async def log_entries(rt: Any, entries: list[Entry]) -> None:
    """Write in an own transaction and publish; never raises (a send is never failed by it)."""
    if not entries:
        return
    try:
        async with rt.sessionmaker() as session:
            await write(session, entries)
            await session.commit()
        publish(rt, entries)
    except Exception:  # noqa: BLE001
        log.warning("Cannot write %d notification log row(s)", len(entries), exc_info=True)


@dataclass
class Batch:
    """Entries of one engine pass (or of the status-change buffer)."""

    entries: list[Entry] = field(default_factory=list)

    def add(self, **kw: Any) -> Entry:
        e = Entry(**kw)
        self.entries.append(e)
        return e


# ---------------------------------------------------------------- retention
async def purge_old(rt: Any, days: int, batch: int = 20000) -> int:
    days = max(RETENTION_LIMITS[0], min(RETENTION_LIMITS[1], int(days)))
    total = 0
    while True:
        async with rt.sessionmaker() as session:
            res = await session.execute(
                text(
                    "DELETE FROM notification_log WHERE id IN (SELECT id FROM notification_log "
                    "WHERE time < now() - make_interval(days => :d) LIMIT :n)"
                ),
                {"d": days, "n": batch},
            )
            await session.commit()
        n = res.rowcount or 0
        total += n
        if n < batch:
            return total
        await asyncio.sleep(0)
