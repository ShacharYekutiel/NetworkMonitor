"""[infra-S3] S3-03 kind `process` (R1, user-authorable; source `winrm`; architecture § IT.8.4):
a shorthand for `wmi_class` over `Win32_Process`.

Rows: `Name`, `ProcessId`, `WorkingSetSize`, `HandleCount`, `ThreadCount`. `CommandLine` and
`ExecutablePath` are **never read** (arguments can carry secrets; the F0 deny-list drops them
from any row as well). Filter: `names` (≤ 64 exact process names, e.g. `sqlservr.exe`)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery
from netmon.infra.kinds import wmi_class as wc
from netmon.infra.kinds.base import ValidatedFields, join, known_keys, mapping

KEYS = ("names",)
CLASS = "Win32_Process"
PROPERTIES = ["Name", "ProcessId", "WorkingSetSize", "HandleCount", "ThreadCount"]
MAX_NAMES = 64


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    names = None
    if d.get("names") is not None:
        names = wc.name_list(d["names"], join(path, "names"), MAX_NAMES)
    return ValidatedFields(fields={"names": names}, row_fields=tuple(PROPERTIES))


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.winrm import run

    names = q.fields.get("names")
    where = [{"property": "Name", "op": "in", "value": list(names)}] if names else []
    return await run.run_select(
        session, q, ctx, namespace=run.CIMV2, cls=CLASS, properties=PROPERTIES, where=where
    )


def describe(fields: Mapping[str, Any]) -> str:
    names = fields.get("names")
    which = (
        f"{len(names)} named process{'es' if len(names) != 1 else ''}" if names else "all processes"
    )
    return f"Windows processes: {which} (name, memory, handles, threads; no command lines)"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    return wc.grant(
        "root/cimv2", "the process list (Win32_Process)", "רשימת התהליכים (Win32_Process)"
    )


session_factory = wc.session_factory

FIELD_INFO: tuple[dict[str, Any], ...] = (
    {"name": "names", "type": "string_list", "required": False,
     "help": {"en": "up to 64 exact process names", "he": "עד 64 שמות תהליכים מדויקים"}},
)  # fmt: skip
