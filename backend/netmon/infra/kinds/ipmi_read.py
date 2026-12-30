"""[1.11 stage E] Kind `ipmi_read` (R1; source `ipmi`; docs/design-1.11.md §13.2).

Fields: `command` — `sdr`, `chassis`, `fru` or `mc` (the read-only allow-list of
`netmon.infra.ipmi.runner.READ_COMMANDS`; nothing else can be named), optional `sensor_kind`
(sdr only: temperature / fan / voltage / power / current / discrete / other) to keep one kind of
SDR row."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import (
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    clip_cell,
    clip_message,
)
from netmon.infra.ipmi import parse
from netmon.infra.ipmi.runner import READ_COMMANDS
from netmon.infra.kinds.base import KindFieldError, ValidatedFields, join, known_keys, mapping

KEYS = ("command", "sensor_kind")
SOURCE = "ipmi"
SENSOR_KINDS = ("temperature", "fan", "voltage", "power", "current", "discrete", "other")


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    cmd = d.get("command")
    if cmd is None:
        raise KindFieldError(path, "missing key: command")
    if not isinstance(cmd, str) or cmd not in READ_COMMANDS:
        raise KindFieldError(
            join(path, "command"),
            f"invalid value: not an IPMI read command: {cmd} (one of {', '.join(READ_COMMANDS)})",
        )
    out: dict[str, Any] = {"command": cmd}
    if "sensor_kind" in d:
        k = d["sensor_kind"]
        if cmd != "sdr" or k not in SENSOR_KINDS:
            raise KindFieldError(
                join(path, "sensor_kind"),
                f"invalid value: sdr only, one of {', '.join(SENSOR_KINDS)}",
            )
        out["sensor_kind"] = k
    return ValidatedFields(fields=out, row_fields=parse.ROW_FIELDS[cmd])


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.ipmi.runner import CommandRefused, IpmiFailed

    cmd = str(q.fields["command"])
    t0 = time.monotonic()
    try:
        text = await session.run(cmd)
    except CommandRefused as exc:
        return QueryResult(q.query_id, q.binding_id, "error", message=clip_message(str(exc)))
    except IpmiFailed as exc:
        return QueryResult(
            q.query_id,
            q.binding_id,
            exc.status,  # type: ignore[arg-type]
            message=clip_message(str(exc)),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
    rows = parse.PARSERS[cmd](text)
    want = q.fields.get("sensor_kind")
    if want:
        rows = [r for r in rows if r.get("kind") == want]
    truncated = len(rows) > ctx.query_max_rows
    rows = [
        {k: clip_cell(v, ctx.cell_max_chars) for k, v in r.items()}
        for r in rows[: ctx.query_max_rows]
    ]
    return QueryResult(
        q.query_id,
        q.binding_id,
        "ok",
        rows=rows,  # type: ignore[arg-type]
        truncated=truncated,
        duration_ms=int((time.monotonic() - t0) * 1000),
    )


def describe(fields: Mapping[str, Any]) -> str:
    sub = READ_COMMANDS.get(str(fields.get("command")))
    return f"IPMI read: ipmitool {' '.join(sub)}" if sub else "IPMI read"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    return {
        "en": "A BMC user with the IPMI privilege level User (not Operator or Administrator) "
        "and IPMI over LAN enabled reads every command of this template.",
        "he": "משתמש BMC עם רמת הרשאת IPMI ‏User (לא Operator או Administrator) ו-IPMI over LAN "
        "מופעל קורא את כל הפקודות של התבנית.",
    }


def session_factory() -> Any:
    from netmon.infra.ipmi.runner import IpmiSession

    return IpmiSession()


def installed() -> bool:
    from netmon.infra.ipmi.runner import installed as has

    return has()


FIELD_INFO: tuple[dict[str, Any], ...] = (
    {
        "name": "command",
        "type": "string",
        "required": True,
        "help": {
            "en": "an IPMI read command: " + ", ".join(READ_COMMANDS),
            "he": "פקודת קריאה של IPMI: " + ", ".join(READ_COMMANDS),
        },
    },
    {
        "name": "sensor_kind",
        "type": "string",
        "required": False,
        "help": {
            "en": "sdr only: keep one kind of sensor (" + ", ".join(SENSOR_KINDS) + ")",
            "he": "רק sdr: רק סוג חיישן אחד (" + ", ".join(SENSOR_KINDS) + ")",
        },
    },
)
