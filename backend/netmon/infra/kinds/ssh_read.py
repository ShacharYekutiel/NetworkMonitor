"""[1.11 stage E] Kind `ssh_read` (R1; source `ssh`; docs/design-1.11.md §13.2).

Fields: `command` — an id of the read-only catalog (`netmon.infra.linux.catalog.CATALOG`), never
a command line; `sample_s` (cpu only, 0.2-10, default 1): the pause between the two counter
reads. The rows are the catalog parser's. A missing program or file (exit 127 / "No such file")
reads `not_present` (so does `systemctl` on a host without systemd); a refused one (exit 126 / "Permission denied") `denied`."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery, clip_message
from netmon.infra.kinds.base import KindFieldError, ValidatedFields, join, known_keys, mapping
from netmon.infra.linux import catalog

KEYS = ("command", "sample_s")
SOURCE = "ssh"
ROW_FIELDS: dict[str, tuple[str, ...]] = {
    "loadavg": ("load1", "load5", "load15", "running", "processes"),
    "meminfo": (
        "mem_total", "mem_free", "mem_available", "buffers", "cached", "swap_total",
        "swap_free", "mem_used", "swap_used",
    ),
    "cpu": ("cpu_pct", "iowait_pct", "steal_pct", "cpus"),
    "uptime": ("uptime_s", "idle_s"),
    "os_release": ("id", "name", "version_id", "pretty_name", "version"),
    "kernel": ("kernel",),
    "df": ("mount", "filesystem", "size_b", "used_b", "avail_b"),
    "netdev": ("name", "rx_bytes", "rx_errors", "rx_drop", "tx_bytes", "tx_errors", "tx_drop"),
    "failed_units": ("unit", "load", "active", "sub", "description"),
}  # fmt: skip
assert set(ROW_FIELDS) == set(catalog.CATALOG)


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    cmd = d.get("command")
    if cmd is None:
        raise KindFieldError(path, "missing key: command")
    if not isinstance(cmd, str) or cmd not in catalog.CATALOG:
        raise KindFieldError(
            join(path, "command"),
            f"invalid value: not a catalog command: {cmd} (one of {', '.join(catalog.CATALOG)})",
        )
    out: dict[str, Any] = {"command": cmd}
    if "sample_s" in d:
        v = d["sample_s"]
        if isinstance(v, bool) or not isinstance(v, int | float) or not 0.2 <= v <= 10:
            raise KindFieldError(join(path, "sample_s"), "invalid value: must be 0.2-10")
        if cmd != "cpu":
            raise KindFieldError(join(path, "sample_s"), "invalid value: only for command cpu")
        out["sample_s"] = float(v)
    return ValidatedFields(fields=out, row_fields=ROW_FIELDS[cmd])


def _status_of(exc: Exception) -> str:
    from netmon.infra.linux.session import CommandFailed

    if isinstance(exc, CommandFailed):
        text = str(exc).lower()
        if exc.status == 127 or "no such file" in text or "not found" in text:
            return "not_present"
        # a host (or container) without systemd as init: no units to read, not an error
        if "not been booted with systemd" in text or "failed to connect to bus" in text:
            return "not_present"
        if exc.status == 126 or "permission denied" in text:
            return "denied"
    return "error"


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    cmd = catalog.CATALOG[str(q.fields["command"])]
    t0 = time.monotonic()
    try:
        text = await session.run(cmd.argv)
        if cmd.twice:
            await asyncio.sleep(float(q.fields.get("sample_s") or 1.0))
            text = text + "\0" + await session.run(cmd.argv)
    except catalog.CommandRefused as exc:
        return QueryResult(q.query_id, q.binding_id, "error", message=clip_message(str(exc)))
    except Exception as exc:  # noqa: BLE001 - a command's failure is the query's
        return QueryResult(
            q.query_id,
            q.binding_id,
            _status_of(exc),  # type: ignore[arg-type]
            message=clip_message(f"{' '.join(cmd.argv)}: {exc}"),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
    rows = cmd.parse(text)
    truncated = len(rows) > ctx.query_max_rows
    rows = rows[: ctx.query_max_rows]
    for r in rows:
        for k, v in list(r.items()):
            if isinstance(v, str):
                r[k] = v[: ctx.cell_max_chars]
    return QueryResult(
        q.query_id,
        q.binding_id,
        "ok",
        rows=rows,
        truncated=truncated,
        duration_ms=int((time.monotonic() - t0) * 1000),
    )


def describe(fields: Mapping[str, Any]) -> str:
    cmd = catalog.CATALOG.get(str(fields.get("command")))
    return f"SSH read: {' '.join(cmd.argv)} ({cmd.what})" if cmd else "SSH read"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    cmd = catalog.CATALOG.get(str(fields.get("command")))
    line = " ".join(cmd.argv) if cmd else ""
    return {
        "en": f"The account of the device's SSH credential needs to run `{line}` (an ordinary "
        "user can; no sudo and no group membership is asked).",
        "he": f"החשבון של פרטי הגישה ל-SSH של ההתקן צריך להריץ את `{line}` (משתמש רגיל יכול; "
        "לא נדרשים sudo או חברות בקבוצה).",
    }


def session_factory() -> Any:
    from netmon.infra.linux.session import LinuxSession

    return LinuxSession()


def installed() -> bool:
    import importlib.util

    return importlib.util.find_spec("asyncssh") is not None


FIELD_INFO: tuple[dict[str, Any], ...] = (
    {
        "name": "command",
        "type": "string",
        "required": True,
        "help": {
            "en": "a read-only catalog command: " + ", ".join(catalog.CATALOG),
            "he": "פקודת קריאה מהקטלוג: " + ", ".join(catalog.CATALOG),
        },
    },
    {
        "name": "sample_s",
        "type": "number",
        "required": False,
        "help": {
            "en": "cpu only: seconds between the two counter reads (0.2-10)",
            "he": "רק cpu: שניות בין שתי קריאות המונים (0.2-10)",
        },
    },
)
