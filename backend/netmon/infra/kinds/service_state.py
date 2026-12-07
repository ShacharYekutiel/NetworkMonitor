"""[infra-S3] S3-03 kind `service_state` (R1, user-authorable; source `winrm`; architecture
§ IT.8.4): a shorthand for `wmi_class` over `Win32_Service`.

Rows: `Name`, `DisplayName`, `State`, `StartMode`, `DelayedAutoStart`, `ProcessId`. Filter:
`names` (≤ 64 exact service names, sent as a WQL `Name` condition) **or** `name_regex` (one RE2
pattern applied **locally** to `Name`, never sent). A server without `DelayedAutoStart`
(2012 R2 — IT.8.13-6) answers the query without it, the result saying so."""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery
from netmon.infra.kinds import wmi_class as wc
from netmon.infra.kinds.base import KindFieldError, ValidatedFields, join, known_keys, mapping
from netmon.infra.winrm import wql

KEYS = ("names", "name_regex")
CLASS = "Win32_Service"
PROPERTIES = ["Name", "DisplayName", "State", "StartMode", "DelayedAutoStart", "ProcessId"]
FALLBACK = [p for p in PROPERTIES if p != "DelayedAutoStart"]
MAX_NAMES = 64
# owner (Server 2025): a refused service list is the Service Control Manager's descriptor, not
# the WMI namespace: the query says so (the read-access guide's section 3.1)
DENIED_TEXT = (
    "the account may not list the Windows services: give it read access to the Service Control "
    "Manager (read-access guide, section 3.1)"
)
REGEX_MAX = 512


def _regex(v: Any, path: str) -> str:
    from netmon.util.saferegex import compile_safe

    if not isinstance(v, str) or not 1 <= len(v) <= REGEX_MAX:
        raise KindFieldError(path, f"invalid value: a pattern of 1-{REGEX_MAX} characters")
    if compile_safe(v) is None:
        raise KindFieldError(path, "invalid value: not a valid RE2 pattern")
    return v


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    from netmon.infra.kinds.base import PARAM_KEY_RE, param_ref

    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    names, rx = d.get("names"), d.get("name_regex")
    params: list[tuple[str, str, tuple[str, ...]]] = []
    if names is not None and rx is not None and param_ref(names) is None and param_ref(rx) is None:
        raise KindFieldError(path, "invalid value: names or name_regex, not both")
    f: dict[str, Any] = {"names": None, "name_regex": None}
    if names is not None:
        f["names"] = wc.names_or_param(names, join(path, "names"), "names", MAX_NAMES, params)
    if rx is not None:
        ref = param_ref(rx)
        if ref is not None:
            if not PARAM_KEY_RE.match(ref):
                raise KindFieldError(
                    join(path, "name_regex"), f"invalid value: invalid parameter name: {ref}"
                )
            params.append(("name_regex", ref, ("string",)))
            f["name_regex"] = {"param": ref}
        else:
            f["name_regex"] = _regex(rx, join(path, "name_regex"))
    return ValidatedFields(
        fields=f,
        row_fields=tuple(PROPERTIES),
        params_used=tuple(dict.fromkeys(k for _p, k, _t in params)),
        param_fields=tuple(params),
    )


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    """`names` / `name_regex` may come from params (S3-05): an empty list or pattern selects
    nothing of its own; both given (from params) → a service matching either is kept, filtered
    here."""
    from netmon.infra.winrm import run
    from netmon.util.saferegex import compile_safe

    started = time.perf_counter()
    f = q.fields
    names = f.get("names")
    pattern = f.get("name_regex")
    if names is not None and not isinstance(names, list):
        return run.result(q, started, "error", message="names must be a list of service names")
    if pattern is not None and not isinstance(pattern, str):
        return run.result(q, started, "error", message="name_regex must be a pattern")
    use_names = names is not None
    use_rx = pattern is not None
    if (use_names or use_rx) and not (names or pattern):
        return run.result(q, started, "ok", rows=[])  # an empty selection: nothing to read
    rx = None
    if pattern:
        rx = compile_safe(pattern)
        if rx is None:
            return run.result(q, started, "error", message="name_regex is not a valid RE2 pattern")
    wanted = {str(n).lower() for n in names or []}
    where: list[dict[str, Any]] = []
    keep = None
    if names and not rx:
        where = [{"property": "Name", "op": "in", "value": list(names)}]
    elif rx is not None:

        def keep(row: dict[str, Any]) -> bool:
            n = str(row.get("Name") or "")
            return n.lower() in wanted or bool(rx.search(n))

        if names:
            for n in names:  # the names are sent nowhere then, but must still be sendable
                try:
                    wql.string_literal(str(n))
                except wql.WqlError as exc:
                    return run.result(q, started, "error", message=str(exc))
    res = await run.run_select(
        session, q, ctx, namespace=run.CIMV2, cls=CLASS, properties=PROPERTIES, where=where,
        keep=keep, fallback_properties=FALLBACK,
    )  # fmt: skip
    if res.status == "denied" and not getattr(session, "auth_failed", False):
        res = dataclasses.replace(res, message=DENIED_TEXT)
    return res


def describe(fields: Mapping[str, Any]) -> str:
    names = fields.get("names")
    if isinstance(names, Mapping):
        which = f"the services named in parameter {names.get('param')}"
    elif names:
        n = len(names)
        which = f"{n} named service{'s' if n != 1 else ''}"
    elif fields.get("name_regex"):
        which = "services matching a pattern (filtered here)"
    else:
        which = "all services"
    return f"Windows services: {which} (name, state, start mode)"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    g = wc.grant("root/cimv2", "the service list (Win32_Service)", "רשימת השירותים (Win32_Service)")
    return {
        "en": g["en"] + " A non-administrator account also needs read access to the Service "
        "Control Manager (connect, enumerate, query, read control: CC LC RP RC; read-access "
        "guide, section 3.1).",
        "he": g["he"] + " חשבון שאינו מנהל צריך גם הרשאת קריאה ל-Service Control Manager "
        "(התחברות, מנייה, שאילתה, קריאת הרשאות: CC LC RP RC; מדריך הרשאות הקריאה, סעיף 3.1).",
    }


session_factory = wc.session_factory

FIELD_INFO: tuple[dict[str, Any], ...] = tuple(
    {"name": n, "type": t, "required": False, "help": {"en": h, "he": h}}
    for n, t, h in (
        ("names", "string_list", "up to 64 exact service names"),
        ("name_regex", "string", "one RE2 pattern, applied here (never sent)"),
    )
)
