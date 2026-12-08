"""[infra-S2] S2-06 stored query cursors and vendor events (data-model § [infra-S2]
`infra_query_cursors`, § Vendor events; architecture § IT.7.2 Cursor, § IT.7.9). [infra-S3] S3-09:
moved here from `infra/storage/events.py` (still importable there) — generic for the storage EMS
and the Windows event logs (`event_log`, cursor `{log, record}`, `time` = `TimeWritten`); every
vendor event also gets its `infra_vendor_event_fields` row (channel = the query's `log`, source /
name / subject / level from the declaration) in **one** multi-row INSERT per call.

Called by the F0 batch writer (`infra/collector/writer.py`) inside its transaction:

- **Cursors** (`store_cursors`): one batched upsert per batch of every `ok`, not truncated
  result that carries a `cursor`; a failed or truncated result never advances it (the same
  events are read again rather than lost). A cursor document over `CURSOR_MAX_BYTES` is not
  stored (the query reads from its look-back again). Returns the (binding, query) pairs whose
  cursor advanced in this batch.
- **Vendor events** (`write_events`): for a query whose snapshot declares `events`
  (`{time, level, level_map, name, text, subject?}`), one `infra_vendor_event` per row of an
  `ok`, not truncated result — only when the query keeps no cursor or its cursor advanced in
  this batch (a result served again from the result cache is not written twice). At most
  `infra_vendor_events_max_per_poll` per result (the most severe, then the newest); the rest is
  counted in **one** summary event
  of the same kind, never dropped silently. Message `<PREFIX> <level> <name> on <subject>:
  <text>` (≤ 300 characters, control characters stripped, secret patterns redacted with the
  assistant's redaction); `new_status` = `down` for `critical`, `warning` for `warning`, NULL
  for `info` (and for a value `level_map` does not list); `severity` resolved by the [severity]
  rules of the events sensor while that feature is ON.

Nothing here runs for a source whose area is OFF (`infra_storage` / `infra_servers`; the writer
checks)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

KIND = "infra_vendor_event"
MESSAGE_MAX = 300
CURSOR_MAX_BYTES = 1024
LEVELS = ("info", "warning", "critical")
NEW_STATUS = {"critical": "down", "warning": "warning", "info": None}
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")

_UPSERT = """
INSERT INTO infra_query_cursors AS c (binding_id, query_id, cursor, updated_at)
SELECT b, q, CAST(cur AS jsonb), now()
FROM unnest(CAST(:b AS int[]), CAST(:q AS text[]), CAST(:c AS text[])) AS t(b, q, cur)
WHERE EXISTS (SELECT 1 FROM template_bindings tb WHERE tb.id = t.b)
ON CONFLICT (binding_id, query_id) DO UPDATE SET cursor = EXCLUDED.cursor, updated_at = now()
WHERE c.cursor IS DISTINCT FROM EXCLUDED.cursor
RETURNING binding_id, query_id
"""


@dataclass(frozen=True)
class Declaration:
    """A query's `events` declaration (normalised by the loader, S2-03) and the prefix of its
    messages."""

    time: str
    level: str
    level_map: Mapping[str, str]
    name: str
    text: str
    subject: str | None
    prefix: str
    source: str | None = None  # [infra-S3] the row field of the vendor's source (SourceName)
    channel: str | None = None  # [infra-S3] the query's `log` (event_log), else None

    @classmethod
    def of(
        cls, query_id: str, d: Mapping[str, Any], channel: str | None = None
    ) -> Declaration | None:
        try:
            return cls(
                time=str(d["time"]),
                level=str(d["level"]),
                level_map={str(k): str(v) for k, v in dict(d.get("level_map") or {}).items()},
                name=str(d["name"]),
                text=str(d["text"]),
                subject=str(d["subject"]) if d.get("subject") else None,
                prefix=str(d.get("prefix") or query_id.upper())[:16],
                source=str(d["source"]) if d.get("source") else None,
                channel=clean(channel, 128) or None if channel else None,
            )
        except (KeyError, TypeError, ValueError):
            return None


# ---------------------------------------------------------------- pure
def clean(value: Any, limit: int = MESSAGE_MAX) -> str:
    """Control characters removed, secret patterns redacted, whitespace collapsed, clipped."""
    from netmon.assistant.redact import redact_secrets

    s = _CONTROL.sub(" ", "" if value is None else str(value))
    s = " ".join(redact_secrets(s).split())
    return s[:limit]


def level_of(decl: Declaration, row: Mapping[str, Any]) -> str:
    raw = row.get(decl.level)
    mapped = decl.level_map.get(str(raw)) if raw is not None else None
    if mapped is None and raw is not None:  # case-insensitive, as value maps elsewhere
        low = str(raw).lower()
        mapped = next((v for k, v in decl.level_map.items() if k.lower() == low), None)
    return mapped if mapped in LEVELS else "info"


def message_of(decl: Declaration, row: Mapping[str, Any]) -> str:
    level = level_of(decl, row)
    name = row.get(decl.name) or "-"
    subject = row.get(decl.subject) if decl.subject else None
    where = f" on {subject}" if subject not in (None, "") else ""
    return clean(f"{decl.prefix} {level} {name}{where}: {row.get(decl.text) or ''}")


def time_of(decl: Declaration, row: Mapping[str, Any], at: datetime) -> datetime:
    """The vendor's time when it parses and is not in the future; else the collection time."""
    raw = row.get(decl.time)
    try:
        t = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return at
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return at if t > at else t


def pick(
    decl: Declaration, rows: list[Mapping[str, Any]], limit: int
) -> tuple[list[Mapping[str, Any]], int]:
    """The rows written individually (the most severe, then the newest, at most `limit`; in
    time order) and how many are only counted."""
    rank = {lv: i for i, lv in enumerate(LEVELS)}
    limit = max(0, int(limit))
    chosen = sorted(
        rows, key=lambda r: (rank[level_of(decl, r)], str(r.get(decl.time) or "")), reverse=True
    )[:limit]
    chosen.sort(key=lambda r: str(r.get(decl.time) or ""))
    return chosen, len(rows) - len(chosen)


def summary_text(decl: Declaration, n: int) -> str:
    from netmon.infra import event_texts  # en / he templates (`Event.message_l10n`)

    return event_texts.render("infra_vendor_event", "summary", prefix=decl.prefix, count=n)["en"]


def cursor_ok(cursor: Any) -> str | None:
    """The JSON text to store, or None (not a document, or over the size limit)."""
    if not isinstance(cursor, Mapping):
        return None
    doc = json.dumps(cursor, sort_keys=True, separators=(",", ":"), default=str)
    return doc if len(doc.encode()) <= CURSOR_MAX_BYTES else None


def advancing(results: Iterable[Any]) -> list[tuple[int, str, str]]:
    """(binding, query, cursor JSON) of the results that may advance a cursor."""
    out: dict[tuple[int, str], str] = {}
    for q in results:
        if q.cursor is None or q.status != "ok" or q.truncated or not q.binding_id:
            continue
        doc = cursor_ok(q.cursor)
        if doc is not None:
            out[(int(q.binding_id), str(q.query_id))] = doc
    return [(b, qid, doc) for (b, qid), doc in out.items()]


# ---------------------------------------------------------------- database
async def store_cursors(session: Any, results: Iterable[Any]) -> set[tuple[int, str]]:
    """One upsert for the batch; returns the pairs whose stored cursor changed."""
    rows = advancing(results)
    if not rows:
        return set()
    got = await session.execute(
        text(_UPSERT),
        {"b": [r[0] for r in rows], "q": [r[1] for r in rows], "c": [r[2] for r in rows]},
    )
    return {(int(r.binding_id), str(r.query_id)) for r in got}


async def declarations(session: Any, binding_ids: Iterable[int]) -> dict[tuple[int, str], Any]:
    """(binding, query) → `Declaration` of the queries that declare `events` (one SELECT). The
    snapshot keeps its queries at `resolved.queries` (`resolve.resolve`), not under
    `template` (QA defect on S2-06)."""
    ids = sorted(set(binding_ids))
    if not ids:
        return {}
    rows = await session.execute(
        text(
            "SELECT b.id, q->>'id' AS qid, q->'events' AS ev, "
            "COALESCE(q->'fields'->>'log', q->'variants'->0->'fields'->>'log') AS log "
            "FROM template_bindings b, "
            "jsonb_array_elements(COALESCE(b.resolved->'queries', '[]'::jsonb)) q "
            "WHERE b.id = ANY(:b) AND jsonb_typeof(q->'events') = 'object'"
        ),
        {"b": ids},
    )
    out: dict[tuple[int, str], Any] = {}
    for r in rows:
        d = Declaration.of(str(r.qid), r.ev or {}, r.log)
        if d is not None:
            out[(int(r.id), str(r.qid))] = d
    return out


async def write_events(
    session: Any,
    item: Any,
    dev: Any,
    sensors: Mapping[int, Any],
    decls: Mapping[tuple[int, str], Any],
    advanced: set[tuple[int, str]],
    max_per_poll: int,
    at: datetime,
) -> list[Any]:
    """The vendor events of one write item (returns the `Event` rows, to publish after the
    commit)."""
    from netmon.models import Event
    from netmon.services import severity as severity_svc

    out: list[Any] = []
    fields: list[tuple[Any, dict[str, Any]]] = []  # [infra-S3] (event, its field row)
    for q in item.result.results or []:
        key = (int(q.binding_id), str(q.query_id))
        decl = decls.get(key)
        if decl is None or q.status != "ok" or q.truncated or not q.rows:
            continue
        if q.cursor is not None and key not in advanced:
            continue  # nothing new (e.g. served again from the result cache)
        sensor = next(
            (
                sensors.get(t.sensor_id)
                for t in item.targets
                if t.kind == "sensor" and t.binding_id == key[0] and t.query_id == key[1]
            ),
            None,
        )
        keep, rest = pick(decl, q.rows, max_per_poll)
        rest += max(0, int(getattr(q, "skipped", 0) or 0))  # [infra-S3] read but not returned
        sev_on = severity_svc.session_enabled(session)
        for row in keep:
            new_status = NEW_STATUS[level_of(decl, row)]
            severity = None
            if sev_on and sensor is not None and new_status is not None:
                severity = await severity_svc.resolve_for_sensor(session, sensor, new_status)
            ev = Event(
                time=time_of(decl, row, at),
                kind=KIND,
                sensor_id=sensor.id if sensor is not None else None,
                device_id=dev.id,
                group_id=dev.group_id,
                sensor_name=sensor.name if sensor is not None else None,
                device_name=dev.name,
                new_status=new_status,
                message=message_of(decl, row),
                severity=severity,
            )
            session.add(ev)
            out.append(ev)
            fields.append((ev, field_row(decl, row)))
        if rest:
            ev = Event(
                time=at,
                kind=KIND,
                sensor_id=sensor.id if sensor is not None else None,
                device_id=dev.id,
                group_id=dev.group_id,
                sensor_name=sensor.name if sensor is not None else None,
                device_name=dev.name,
                message=summary_text(decl, rest),
            )
            session.add(ev)
            out.append(ev)
            fields.append((ev, {"channel": decl.channel, "source": None, "name": None,
                                "subject": None, "level": "info"}))  # fmt: skip
    if out:
        await session.flush()
        await write_fields(session, dev.id, fields)
    return out


def field_row(decl: Declaration, row: Mapping[str, Any]) -> dict[str, Any]:
    """[infra-S3] The structured fields of one vendor event (names, never free text; clipped to
    the column sizes, control characters stripped, secret patterns redacted)."""

    def val(key: str | None, limit: int) -> str | None:
        if not key:
            return None
        v = row.get(key)
        return clean(v, limit) or None if v not in (None, "") else None

    return {
        "channel": decl.channel,
        "source": val(decl.source, 256),
        "name": val(decl.name, 128),
        "subject": val(decl.subject, 256),
        "level": level_of(decl, row),
    }


async def write_fields(session: Any, device_id: int, fields: list[tuple[Any, dict]]) -> None:
    """One multi-row INSERT for the events written (their ids known after the flush)."""
    if not fields:
        return
    cols = ("channel", "source", "name", "subject", "level")
    await session.execute(
        text(
            "INSERT INTO infra_vendor_event_fields (event_id, device_id, time, channel, source, "
            "name, subject, level) SELECT e, :d, t, c, s, n, sb, l FROM unnest("
            "CAST(:e AS bigint[]), CAST(:t AS timestamptz[]), CAST(:c AS text[]), "
            "CAST(:s AS text[]), CAST(:n AS text[]), CAST(:sb AS text[]), CAST(:l AS text[])) "
            "AS x(e, t, c, s, n, sb, l) ON CONFLICT (event_id) DO NOTHING"
        ),
        {
            "d": device_id,
            "e": [int(ev.id) for ev, _ in fields],
            "t": [ev.time for ev, _ in fields],
            **{
                k: [f[c] for _, f in fields]
                for k, c in zip(("c", "s", "n", "sb", "l"), cols, strict=True)
            },
        },
    )
