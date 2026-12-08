"""[infra-S3] S3-03 kind `event_log` (R1, user-authorable; source `winrm`; architecture § IT.8.4):
classic event-log entries through `Win32_NTLogEvent`.

Fields: `log` (`System`, `Application`, or a classic log the template declares in `event_logs:`
— that cross-check is the loader's; here the name syntax `^[A-Za-z0-9 ._-]{1,128}$`), `types`
(`error` 1, `warning` 2, `information` 3, `audit_failure` 5; default error + warning),
`event_ids` (≤ 50), `sources` (≤ 20 exact names), `max_rows` (default 200, also capped by
`infra_query_max_rows`).

Rows: `record`, `time` (TimeWritten, ISO 8601 UTC), `event_id`, `type` (the names above,
`audit_success` for 4), `source`, `message` (≤ 1 KiB), `log`.

**Cursor** `{"log", "record"}` (`infra_query_cursors`, S2 rules): `RecordNumber > record`; the
first run and a lost cursor read `TimeWritten ≥ now − infra_eventlog_lookback_s`. When nothing
newer came back, the cursor's own record is looked up once: gone means the log was cleared (or
wrapped) → read from the look-back again, with one status note.

Order and loss (lead ruling on S3-03 reading 1): the answer's order is not relied on. Up to
`infra_query_max_rows` entries are read, sorted here by RecordNumber (by TimeWritten, then
RecordNumber, when the record numbers wrapped), and the newest `max_rows` are kept; the cursor
moves past them. How many older entries were skipped is said in the result's message and
carried in `QueryResult.skipped`, which the vendor-events writer adds to its summary event: a
busy log is visibly lossy, never silently."""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery, clip_cell
from netmon.infra.kinds import wmi_class as wc
from netmon.infra.kinds.base import (
    PARAM_KEY_RE,
    KindFieldError,
    ValidatedFields,
    int_in,
    join,
    known_keys,
    mapping,
    param_ref,
)

KEYS = ("log", "types", "event_ids", "sources", "max_rows", "cursor")  # cursor: recomputed
LOG_RE = re.compile(r"^[A-Za-z0-9 ._-]{1,128}$")
BUILTIN_LOGS = ("System", "Application")
TYPES = {"error": 1, "warning": 2, "information": 3, "audit_failure": 5}
TYPE_NAMES = {1: "error", 2: "warning", 3: "information", 4: "audit_success", 5: "audit_failure"}
DEFAULT_TYPES = ["error", "warning"]
MAX_IDS = 50
MAX_SOURCES = 20
MAX_ROWS = 100_000
DEFAULT_MAX_ROWS = 200
MESSAGE_MAX = 1024
PROPERTIES = ["RecordNumber", "TimeWritten", "EventCode", "EventType", "SourceName", "Message"]
ROW_FIELDS = ("record", "time", "event_id", "type", "source", "message", "log")
_CIM = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:\.(\d{1,6}))?([+-])(\d{3})$")


def _now() -> datetime:
    return datetime.now(UTC)


def cim_datetime(dt: datetime) -> str:
    """A UTC datetime as a CIM DATETIME (`yyyymmddHHMMSS.mmmmmm+000`)."""
    u = dt.astimezone(UTC)
    return u.strftime("%Y%m%d%H%M%S") + f".{u.microsecond:06d}+000"


def iso_of_cim(v: Any) -> str | None:
    """TimeWritten → ISO 8601 UTC. WinRM's WS-Man CIM binding answers datetimes as
    `<cim:Datetime>` xs:dateTime (ISO 8601, with `Z` or an offset); the DMTF form
    (`yyyymmddHHMMSS.ffffff+UUU`, offset in minutes) is read too. None otherwise."""
    text = str(v or "").strip()
    m = _CIM.match(text)
    if m is None:
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")
    y, mo, d, h, mi, s, frac, sign, off = m.groups()
    dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), tzinfo=UTC)
    offset = timedelta(minutes=int(off)) * (1 if sign == "+" else -1)
    dt = (dt - offset).replace(microsecond=int((frac or "0").ljust(6, "0")))
    return dt.isoformat().replace("+00:00", "Z")


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    if "log" not in d:
        raise KindFieldError(path, "missing key: log")
    params: list[tuple[str, str, tuple[str, ...]]] = []
    log: Any = d["log"]
    ref = param_ref(log)
    if ref is not None:  # [S3-11] from a param / an item: checked when it is substituted
        if not PARAM_KEY_RE.match(ref):
            raise KindFieldError(join(path, "log"), f"invalid value: invalid parameter name: {ref}")
        params.append(("log", ref, ("string",)))
        log = {"param": ref}
    elif not isinstance(log, str) or not LOG_RE.match(log):
        raise KindFieldError(join(path, "log"), f"invalid event log name: {log}")
    elif log.lower() == "security":
        raise KindFieldError(join(path, "log"), "the Security log is never read")
    tpath = join(path, "types")
    types: Any = d.get("types", DEFAULT_TYPES)
    tref = param_ref(types)
    if tref is not None:
        if not PARAM_KEY_RE.match(tref):
            raise KindFieldError(tpath, f"invalid value: invalid parameter name: {tref}")
        params.append(("types", tref, ("string_list",)))
        types = {"param": tref}
    else:
        if not isinstance(types, list) or not 1 <= len(types) <= len(TYPES):
            raise KindFieldError(tpath, f"invalid value: must be a list of {', '.join(TYPES)}")
        for i, t in enumerate(types):
            if t not in TYPES:
                raise KindFieldError(
                    join(tpath, i), f"invalid value: must be one of {', '.join(TYPES)}"
                )
        types = sorted(set(types), key=lambda t: TYPES[t])
    ids: Any = []
    if d.get("event_ids") not in (None, []):  # [] = every id (the normalised form)
        ipath = join(path, "event_ids")
        ref = param_ref(d["event_ids"])
        if ref is not None:  # [S3-05] a string_list param of event ids, checked at run time
            if not PARAM_KEY_RE.match(ref):
                raise KindFieldError(ipath, f"invalid value: invalid parameter name: {ref}")
            params.append(("event_ids", ref, ("string_list",)))
            ids = {"param": ref}
        else:
            if not isinstance(d["event_ids"], list) or not 1 <= len(d["event_ids"]) <= MAX_IDS:
                raise KindFieldError(
                    ipath, f"invalid value: must be a list of 1-{MAX_IDS} event ids"
                )
            ids = sorted(
                {int_in(x, join(ipath, i), 0, 65535) for i, x in enumerate(d["event_ids"])}
            )
    sources: Any = []
    if d.get("sources") not in (None, []):  # [] = every source
        sources = wc.names_or_param(
            d["sources"], join(path, "sources"), "sources", MAX_SOURCES, params, "sources"
        )
    max_rows = int_in(d.get("max_rows", DEFAULT_MAX_ROWS), join(path, "max_rows"), 1, MAX_ROWS)
    f = {
        "log": log,
        "types": types,
        "event_ids": ids,
        "sources": sources,
        "max_rows": max_rows,
        # the S2 events declaration needs a cursor on the query: this kind always keeps one
        "cursor": {"log": log, "field": "record"},
    }
    return ValidatedFields(
        fields=f,
        row_fields=ROW_FIELDS,
        params_used=tuple(dict.fromkeys(k for _p, k, _t in params)),
        param_fields=tuple(params),
    )


def check_run_fields(f: Mapping[str, Any]) -> None:
    """[S3-11] `log` / `types` as resolved (a param or an item gives them): ValueError if bad."""
    log = f.get("log")
    if not isinstance(log, str) or not LOG_RE.match(log):
        raise ValueError(f"invalid event log name: {log}")
    if log.lower() == "security":
        raise ValueError("the Security log is never read")
    types = f.get("types")
    if not isinstance(types, list) or not types or any(t not in TYPES for t in types):
        raise ValueError(f"types must be a list of {', '.join(TYPES)}")


def event_ids_of(v: Any) -> list[int]:
    """Event ids as resolved (a param gives text): 0-65535 each, at most 50; else ValueError."""
    out: list[int] = []
    for x in v or []:
        n = int(str(x).strip()) if not isinstance(x, bool) else -1
        if not 0 <= n <= 65535:
            raise ValueError(f"invalid event id: {x}")
        out.append(n)
    if len(out) > MAX_IDS:
        raise ValueError(f"at most {MAX_IDS} event ids")
    return sorted(set(out))


def where_of(
    f: Mapping[str, Any], cursor_record: int | None, since: datetime | None
) -> list[dict[str, Any]]:
    w: list[dict[str, Any]] = [
        {"property": "Logfile", "op": "eq", "value": f["log"]},
        {"property": "EventType", "op": "in", "value": [TYPES[t] for t in f["types"]]},
    ]
    if f.get("event_ids"):
        w.append({"property": "EventCode", "op": "in", "value": event_ids_of(f["event_ids"])})
    if f.get("sources"):
        w.append({"property": "SourceName", "op": "in", "value": list(f["sources"])})
    if cursor_record is not None:
        w.append({"property": "RecordNumber", "op": "gt", "value": int(cursor_record)})
    elif since is not None:
        w.append({"property": "TimeWritten", "op": "ge", "value": cim_datetime(since)})
    return w


def row_of(r: Mapping[str, Any], log: str, cell_max: int) -> dict[str, Any]:
    msg = r.get("Message")
    return {
        "record": r.get("RecordNumber"),
        "time": iso_of_cim(r.get("TimeWritten")),
        "event_id": r.get("EventCode"),
        "type": TYPE_NAMES.get(r.get("EventType"), str(r.get("EventType"))),  # type: ignore[arg-type]
        "source": clip_cell(r.get("SourceName"), cell_max),
        "message": None if msg is None else str(msg)[:MESSAGE_MAX],
        "log": log,
    }


def _cursor_record(q: ResolvedQuery, log: str) -> int | None:
    c = q.cursor if isinstance(q.cursor, Mapping) else None
    if c is None or c.get("log") != log:
        return None
    rec = c.get("record")
    return rec if isinstance(rec, int) and not isinstance(rec, bool) and rec >= 0 else None


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.winrm import run, wql, wsman

    started = time.perf_counter()
    f = q.fields
    log = str(f["log"])
    max_rows = max(1, min(int(f.get("max_rows") or DEFAULT_MAX_ROWS), ctx.query_max_rows))
    since = _now() - timedelta(seconds=float(ctx.eventlog_lookback_s))
    rec = _cursor_record(q, log)
    notes: list[str] = []
    try:
        event_ids_of(f.get("event_ids"))
        check_run_fields(f)
    except ValueError as exc:
        return run.result(q, started, "error", message=str(exc))

    async def read(cursor_record: int | None) -> tuple[list[dict[str, Any]], bool]:
        # up to infra_query_max_rows: the order of the answer is not relied on (sorted below)
        text = wql.select("Win32_NTLogEvent", PROPERTIES, where_of(f, cursor_record, since))
        raw, truncated = await run.enumerate_rows(session, q, ctx, run.CIMV2, text)
        return run.rows_out(raw, ctx, None), truncated

    try:
        rows, truncated = await read(rec)
        if rec is not None and not rows:
            probe = wql.select("Win32_NTLogEvent", ["RecordNumber"], [
                {"property": "Logfile", "op": "eq", "value": log},
                {"property": "RecordNumber", "op": "eq", "value": rec},
            ])  # fmt: skip
            still, _t = await run.enumerate_rows(session, q, ctx, run.CIMV2, probe, max_rows=1)
            if not still:
                notes.append(
                    f"the {log} log was cleared or wrapped since the last collection; "
                    "read again from the look-back"
                )
                rec = None
                rows, truncated = await read(None)
    except wsman.WsmanError as exc:
        return run.result(q, started, run.status_of(exc, session), message=exc.message)
    except wql.WqlError as exc:
        return run.result(q, started, "error", message=str(exc))
    out = newest_first([row_of(r, log, ctx.cell_max_chars) for r in rows])
    kept = out[:max_rows]
    skipped = len(out) - len(kept) + (1 if truncated else 0)
    if skipped:
        least = "at least " if truncated else ""
        notes.append(
            f"{least}{skipped} older {log} event{'s' if skipped != 1 else ''} since the last "
            f"collection skipped (max_rows {max_rows}); the newest {len(kept)} are kept"
        )
    new_rec = kept[0]["record"] if kept and isinstance(kept[0]["record"], int) else rec
    cursor = {"log": log, "record": new_rec} if new_rec is not None else None
    return run.result(
        q, started, "ok", rows=kept, truncated=False, cursor=cursor,
        message="; ".join(notes) or None, skipped=skipped,
    )  # fmt: skip


WRAP_SPAN = 2**31  # record numbers further apart than this have wrapped (32-bit counter)


def newest_first(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """By RecordNumber, newest first; when the record numbers wrapped (their span is above
    half the 32-bit range), by TimeWritten, then RecordNumber."""
    recs = [r["record"] for r in rows if isinstance(r.get("record"), int)]
    wrapped = bool(recs) and max(recs) - min(recs) > WRAP_SPAN

    def key(r: dict[str, Any]) -> tuple[str, int]:
        rec = r["record"] if isinstance(r.get("record"), int) else -1
        return (str(r.get("time") or "") if wrapped else "", rec)

    return sorted(rows, key=key, reverse=True)


def describe(fields: Mapping[str, Any]) -> str:
    """`Event log System (error, warning; since the last record)`."""
    types = ", ".join(fields.get("types") or DEFAULT_TYPES)
    extra = ""
    for key, what in (("event_ids", "event ids"), ("sources", "sources")):
        v = fields.get(key)
        if isinstance(v, Mapping):
            extra += f"; {what} from parameter {v.get('param')}"
        elif v:
            extra += f"; {len(v)} {what}"
    return f"Event log {fields.get('log')} ({types}{extra}; since the last record)"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    g = wc.grant(
        "root/cimv2", f"the {fields.get('log')} event log", f"יומן האירועים {fields.get('log')}"
    )
    return {
        "en": g["en"] + " Membership in Event Log Readers covers reading the log itself.",
        "he": g["he"] + " חברות בקבוצה Event Log Readers מכסה את קריאת היומן עצמו.",
    }


session_factory = wc.session_factory

FIELD_INFO: tuple[dict[str, Any], ...] = tuple(
    {"name": n, "type": t, "required": r, "help": {"en": h, "he": h}}
    for n, t, r, h in (
        (
            "log",
            "string",
            True,
            "System, Application, or a log the template declares in event_logs",
        ),
        (
            "types",
            "string_list",
            False,
            "error, warning, information, audit_failure (default error, warning)",
        ),
        ("event_ids", "integer_list", False, "up to 50 event ids"),
        ("sources", "string_list", False, "up to 20 exact source names"),
        ("max_rows", "integer", False, "default 200 (also capped by infra_query_max_rows)"),
    )
)
