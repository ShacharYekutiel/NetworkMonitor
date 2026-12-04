"""[infra-S3] S3-03 kind `perf_counter` (R1, user-authorable; source `winrm`; architecture
§ IT.8.4): performance counters through the WMI performance classes.

- `provider`, `object` (identifiers) → class `Win32_PerfFormattedData_<provider>_<object>`, or
  `Win32_PerfRawData_<provider>_<object>` with `raw: true` (raw rows add `Timestamp_PerfTime`
  and `Frequency_PerfTime` for the F0 `rate` op);
- `counters` (1–32 property names; the WMI deny-list applies);
- `instances`: `all` (default), `total` (`Name = "_Total"`) or a list of ≤ 50 instance names
  (template values, never row data).

Rows: `Name` (the instance; null for an object without instances) plus the counters."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery
from netmon.infra.kinds import wmi_class as wc
from netmon.infra.kinds.base import KindFieldError, ValidatedFields, join, known_keys, mapping

KEYS = ("provider", "object", "counters", "instances", "raw")
RAW_EXTRA = ("Timestamp_PerfTime", "Frequency_PerfTime")
MAX_INSTANCES = 50


def class_of(f: Mapping[str, Any]) -> str:
    kind = "Raw" if f.get("raw") else "Formatted"
    return f"Win32_Perf{kind}Data_{f['provider']}_{f['object']}"


def properties_of(f: Mapping[str, Any]) -> list[str]:
    props = ["Name", *[c for c in f["counters"] if c != "Name"]]
    if f.get("raw"):
        props += [p for p in RAW_EXTRA if p not in props]
    return props


def where_of(f: Mapping[str, Any]) -> list[dict[str, Any]]:
    inst = f.get("instances", "all")
    if inst == "total":
        return [{"property": "Name", "op": "eq", "value": "_Total"}]
    if isinstance(inst, list):
        return [{"property": "Name", "op": "in", "value": list(inst)}]
    return []


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    for k in ("provider", "object", "counters"):
        if k not in d:
            raise KindFieldError(path, f"missing key: {k}")
    provider = wc.class_name(d["provider"], join(path, "provider"))
    obj = wc.class_name(d["object"], join(path, "object"))
    counters = wc.prop_list(d["counters"], join(path, "counters"))
    raw = d.get("raw", False)
    if not isinstance(raw, bool):
        raise KindFieldError(join(path, "raw"), "invalid value: must be true or false")
    inst = d.get("instances", "all")
    ipath = join(path, "instances")
    if isinstance(inst, list):
        inst = wc.name_list(inst, ipath, MAX_INSTANCES, "instances")
    elif inst not in ("all", "total"):
        raise KindFieldError(ipath, "invalid value: must be all, total or a list of instance names")
    f = {"provider": provider, "object": obj, "counters": counters, "instances": inst, "raw": raw}
    cls = class_of(f)
    if len(cls) > 128:
        raise KindFieldError(path, f"invalid class name: {cls}")
    return ValidatedFields(fields=f, row_fields=tuple(properties_of(f)))


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.winrm import run

    f = q.fields
    return await run.run_select(
        session, q, ctx, namespace=run.CIMV2, cls=class_of(f), properties=properties_of(f),
        where=where_of(f),
    )  # fmt: skip


def describe(fields: Mapping[str, Any]) -> str:
    """`Performance counters PerfOS Processor (PercentProcessorTime; _Total)`."""
    cs = list(fields.get("counters") or [])
    names = ", ".join(cs[:3]) + (" …" if len(cs) > 3 else "")
    inst = fields.get("instances", "all")
    which = "_Total" if inst == "total" else "all instances" if inst == "all" else (
        f"{len(inst)} instance{'s' if len(inst) != 1 else ''}"
    )  # fmt: skip
    raw = ", raw" if fields.get("raw") else ""
    obj = f"{fields.get('provider')} {fields.get('object')}"
    return f"Performance counters {obj} ({names}; {which}{raw})"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    g = wc.grant("root/cimv2", "performance counters", "מוני ביצועים")
    return {
        "en": g["en"] + " Membership in Performance Monitor Users covers the counters themselves.",
        "he": g["he"] + " חברות בקבוצה Performance Monitor Users מכסה את המונים עצמם.",
    }


session_factory = wc.session_factory

FIELD_INFO: tuple[dict[str, Any], ...] = tuple(
    {"name": n, "type": t, "required": r, "help": {"en": h, "he": h}}
    for n, t, r, h in (
        ("provider", "string", True, "e.g. PerfOS, Tcpip"),
        ("object", "string", True, "e.g. Processor, Memory, NetworkInterface"),
        ("counters", "string_list", True, "1-32 counter properties"),
        ("instances", "string", False, "all (default), total, or a list of instance names"),
        ("raw", "boolean", False, "raw values (for the rate op), default false"),
    )
)
