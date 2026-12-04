"""[infra-S3] S3-03 kind `service_state` (R1, user-authorable; source `winrm`; architecture
§ IT.8.4): a shorthand for `wmi_class` over `Win32_Service`.

Rows: `Name`, `DisplayName`, `State`, `StartMode`, `DelayedAutoStart`, `ProcessId`. Filter:
`names` (≤ 64 exact service names, sent as a WQL `Name` condition) **or** `name_regex` (one RE2
pattern applied **locally** to `Name`, never sent). A server without `DelayedAutoStart`
(2012 R2 — IT.8.13-6) answers the query without it, the result saying so."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery
from netmon.infra.kinds import wmi_class as wc
from netmon.infra.kinds.base import KindFieldError, ValidatedFields, join, known_keys, mapping

KEYS = ("names", "name_regex")
CLASS = "Win32_Service"
PROPERTIES = ["Name", "DisplayName", "State", "StartMode", "DelayedAutoStart", "ProcessId"]
FALLBACK = [p for p in PROPERTIES if p != "DelayedAutoStart"]
MAX_NAMES = 64
REGEX_MAX = 512


def _regex(v: Any, path: str) -> str:
    from netmon.util.saferegex import compile_safe

    if not isinstance(v, str) or not 1 <= len(v) <= REGEX_MAX:
        raise KindFieldError(path, f"invalid value: a pattern of 1-{REGEX_MAX} characters")
    if compile_safe(v) is None:
        raise KindFieldError(path, "invalid value: not a valid RE2 pattern")
    return v


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    if d.get("names") is not None and d.get("name_regex") is not None:
        raise KindFieldError(path, "invalid value: names or name_regex, not both")
    f: dict[str, Any] = {"names": None, "name_regex": None}
    if d.get("names") is not None:
        f["names"] = wc.name_list(d["names"], join(path, "names"), MAX_NAMES)
    if d.get("name_regex") is not None:
        f["name_regex"] = _regex(d["name_regex"], join(path, "name_regex"))
    return ValidatedFields(fields=f, row_fields=tuple(PROPERTIES))


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.winrm import run
    from netmon.util.saferegex import compile_safe

    f = q.fields
    where = [{"property": "Name", "op": "in", "value": list(f["names"])}] if f.get("names") else []
    keep = None
    if f.get("name_regex"):
        rx = compile_safe(str(f["name_regex"]))
        if rx is None:
            return run.result(q, time.perf_counter(), "error", message="invalid name_regex")
        keep = lambda row: bool(rx.search(str(row.get("Name") or "")))  # noqa: E731
    return await run.run_select(
        session, q, ctx, namespace=run.CIMV2, cls=CLASS, properties=PROPERTIES, where=where,
        keep=keep, fallback_properties=FALLBACK,
    )  # fmt: skip


def describe(fields: Mapping[str, Any]) -> str:
    if fields.get("names"):
        n = len(fields["names"])
        which = f"{n} named service{'s' if n != 1 else ''}"
    elif fields.get("name_regex"):
        which = "services matching a pattern (filtered here)"
    else:
        which = "all services"
    return f"Windows services: {which} (name, state, start mode)"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    return wc.grant(
        "root/cimv2", "the service list (Win32_Service)", "רשימת השירותים (Win32_Service)"
    )


session_factory = wc.session_factory

FIELD_INFO: tuple[dict[str, Any], ...] = tuple(
    {"name": n, "type": t, "required": False, "help": {"en": h, "he": h}}
    for n, t, h in (
        ("names", "string_list", "up to 64 exact service names"),
        ("name_regex", "string", "one RE2 pattern, applied here (never sent)"),
    )
)
