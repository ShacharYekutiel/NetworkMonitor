"""[infra-S3] S3-03 kind `perf_counter` (R1, user-authorable; source `winrm`; architecture
§ IT.8.4): performance counters through the WMI performance classes.

- `provider`, `object` (identifiers) → class `Win32_PerfFormattedData_<provider>_<object>`, or
  `Win32_PerfRawData_<provider>_<object>` with `raw: true` (raw rows add `Timestamp_PerfTime`
  and `Frequency_PerfTime` for the F0 `rate` op);
- `counters` (1–32 property names; the WMI deny-list applies);
- `instances`: `all` (default), `total` (`Name = "_Total"`), one instance name or a list of ≤ 50
  instance names (template values, never row data).

Rows: `Name` (the instance; null for an object without instances) plus the counters."""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery
from netmon.infra.kinds import wmi_class as wc
from netmon.infra.kinds.base import (
    PARAM_KEY_RE,
    KindFieldError,
    ValidatedFields,
    field_name,
    join,
    known_keys,
    mapping,
    param_ref,
)
from netmon.infra.winrm import wql

KEYS = ("provider", "object", "counters", "instances", "raw")
RAW_EXTRA = ("Timestamp_PerfTime", "Frequency_PerfTime")
MAX_INSTANCES = 50


def class_of(f: Mapping[str, Any]) -> str:
    kind = "Raw" if f.get("raw") else "Formatted"
    return f"Win32_Perf{kind}Data_{f['provider']}_{f['object']}"


def pairs_of(f: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(counter property, row field) of each counter: a plain name is its own field; the
    `{counter, field}` form (S3-11) names the row field (`value` for an expanded query)."""
    out = []
    for c in f["counters"]:
        if isinstance(c, Mapping):
            out.append((str(c["counter"]), str(c["field"])))
        else:
            out.append((str(c), str(c)))
    return out


def properties_of(f: Mapping[str, Any]) -> list[str]:
    props = ["Name", *[c for c, _f in pairs_of(f) if c != "Name"]]
    if f.get("raw"):
        props += [p for p in RAW_EXTRA if p not in props]
    return list(dict.fromkeys(props))


def where_of(f: Mapping[str, Any]) -> list[dict[str, Any]]:
    inst = f.get("instances", "all")
    if inst == "total":
        return [{"property": "Name", "op": "eq", "value": "_Total"}]
    if isinstance(inst, list):
        return [{"property": "Name", "op": "in", "value": list(inst)}]
    if isinstance(inst, str) and inst not in ("all", ""):  # one name (from a param / an item)
        return [{"property": "Name", "op": "eq", "value": inst}]
    return []


def group_key(f: Mapping[str, Any]) -> str:
    """Queries with the same key read the same class with the same instance filter."""
    from netmon.infra.winrm import wql

    return wql.select(class_of(f), ["Name"], where_of(f))


def _ident_or_param(
    v: Any, path: str, rel: str, params: list[tuple[str, str, tuple[str, ...]]]
) -> Any:
    ref = param_ref(v)
    if ref is not None:  # [S3-11] from a param / an item: checked as an identifier at run time
        if not PARAM_KEY_RE.match(ref):
            raise KindFieldError(path, f"invalid value: invalid parameter name: {ref}")
        params.append((rel, ref, ("string",)))
        return {"param": ref}
    return wc.class_name(v, path)


def _counters(
    v: Any, path: str, params: list[tuple[str, str, tuple[str, ...]]]
) -> tuple[list[Any], list[str]]:
    if not isinstance(v, list) or not 1 <= len(v) <= wql.MAX_PROPERTIES:
        raise KindFieldError(
            path, f"invalid value: must be a list of 1-{wql.MAX_PROPERTIES} counters"
        )
    if all(isinstance(c, str) for c in v):
        names = wc.prop_list(v, path)
        return names, names
    out: list[Any] = []
    fields: list[str] = []
    for i, c in enumerate(v):
        p = join(path, i)
        d = mapping(c, p)
        known_keys(d, p, ("counter", "field"))
        for k in ("counter", "field"):
            if k not in d:
                raise KindFieldError(p, f"missing key: {k}")
        ref = param_ref(d["counter"])
        if ref is not None:
            if not PARAM_KEY_RE.match(ref):
                raise KindFieldError(
                    join(p, "counter"), f"invalid value: invalid parameter name: {ref}"
                )
            params.append((f"counters[{i}].counter", ref, ("string",)))
            counter: Any = {"param": ref}
        else:
            counter = wc.prop_name(d["counter"], join(p, "counter"))
        field = field_name(d["field"], join(p, "field"))
        if field in fields:
            raise KindFieldError(join(p, "field"), f"duplicate field: {field}")
        fields.append(field)
        out.append({"counter": counter, "field": field})
    return out, fields


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    for k in ("provider", "object", "counters"):
        if k not in d:
            raise KindFieldError(path, f"missing key: {k}")
    params: list[tuple[str, str, tuple[str, ...]]] = []
    provider = _ident_or_param(d["provider"], join(path, "provider"), "provider", params)
    obj = _ident_or_param(d["object"], join(path, "object"), "object", params)
    counters, row_names = _counters(d["counters"], join(path, "counters"), params)
    raw = d.get("raw", False)
    if not isinstance(raw, bool):
        raise KindFieldError(join(path, "raw"), "invalid value: must be true or false")
    inst: Any = d.get("instances", "all")
    ipath = join(path, "instances")
    iref = param_ref(inst)
    if iref is not None:  # all / total / one instance name (string) or names (string_list)
        if not PARAM_KEY_RE.match(iref):
            raise KindFieldError(ipath, f"invalid value: invalid parameter name: {iref}")
        params.append(("instances", iref, ("string", "string_list")))
        inst = {"param": iref}
    elif isinstance(inst, list):
        inst = wc.name_list(inst, ipath, MAX_INSTANCES, "instances")
    elif isinstance(inst, str) and inst and inst not in ("all", "total"):
        # [infra-S3] one instance name (an item's / a param's string once substituted)
        inst = wc.name_list([inst], ipath, MAX_INSTANCES, "instances")
    elif inst not in ("all", "total"):
        raise KindFieldError(
            ipath, "invalid value: must be all, total, an instance name or a list of them"
        )
    f = {"provider": provider, "object": obj, "counters": counters, "instances": inst, "raw": raw}
    if isinstance(provider, str) and isinstance(obj, str) and len(class_of(f)) > 128:
        raise KindFieldError(path, f"invalid class name: {class_of(f)}")
    rows = ["Name", *[n for n in row_names if n != "Name"]]
    if raw:
        rows += [x for x in RAW_EXTRA if x not in rows]
    return ValidatedFields(
        fields=f,
        row_fields=tuple(dict.fromkeys(rows)),
        params_used=tuple(dict.fromkeys(k for _p, k, _t in params)),
        param_fields=tuple(params),
    )


def _shape(raw: list[dict[str, Any]], f: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Rows of one query from the class's rows: `Name`, its counters under their fields, the
    raw-rate properties."""
    pairs = pairs_of(f)
    extra = RAW_EXTRA if f.get("raw") else ()
    out = []
    for r in raw:
        row = {"Name": r.get("Name")}
        for counter, field in pairs:
            row[field] = r.get(counter)
        for x in extra:
            row[x] = r.get(x)
        out.append(row)
    return out


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.winrm import run

    started = time.perf_counter()
    f = q.fields
    try:
        for k in ("provider", "object"):
            wql.identifier(f.get(k), k)
        for c, _fld in pairs_of(f):
            wql.identifier(c, "counter")
    except wql.WqlError as exc:
        return run.result(q, started, "error", message=str(exc))
    pre = getattr(session, "perf_prefetched", None)
    hit = pre.get(group_key(f)) if isinstance(pre, dict) else None
    if hit is not None:  # [S3-11] read once for every perf query of this job on the class
        if isinstance(hit, Exception):
            from netmon.infra.winrm import wsman

            if isinstance(hit, wsman.WsmanError):
                return run.result(q, started, run.status_of(hit, session), message=hit.message)
            return run.result(q, started, "error", message=str(hit))
        raw, truncated = hit
        return run.result(
            q, started, "ok", rows=run.rows_out(_shape(raw, f), ctx, None), truncated=truncated
        )
    res = await run.run_select(
        session, q, ctx, namespace=run.CIMV2, cls=class_of(f), properties=properties_of(f),
        where=where_of(f),
    )  # fmt: skip
    if res.status == "ok" and any(c != fld for c, fld in pairs_of(f)):
        rename = {c: fld for c, fld in pairs_of(f)}
        rows = [{rename.get(k, k): v for k, v in r.items()} for r in res.rows]
        res = dataclasses.replace(res, rows=rows)  # QueryResult is frozen
    return res


async def prefetch(session: Any, queries: list[ResolvedQuery], ctx: ExecCtx) -> None:
    """[S3-11] `WinrmSession.prepare_job`: perf queries of one job that read the same class
    with the same instance filter → one enumeration of the union of their counters."""
    from netmon.infra.winrm import run, wsman

    groups: dict[str, list[ResolvedQuery]] = {}
    for q in queries:
        if q.kind != "perf_counter":
            continue
        try:
            for k in ("provider", "object"):
                wql.identifier(q.fields.get(k), k)
            for c, _f in pairs_of(q.fields):
                wql.identifier(c, "counter")
            key = group_key(q.fields)
        except (wql.WqlError, KeyError, TypeError):
            continue
        groups.setdefault(key, []).append(q)
    store: dict[str, Any] = {}
    for key, qs in groups.items():
        if len(qs) < 2:
            continue
        f0 = qs[0].fields
        props = list(dict.fromkeys(p for q in qs for p in properties_of(q.fields)))
        if len(props) > wql.MAX_PROPERTIES:
            continue  # too wide for one WQL: each query reads its own
        try:
            text = wql.select(class_of(f0), props, where_of(f0))
            store[key] = await run.enumerate_rows(session, qs[0], ctx, run.CIMV2, text)
        except (wsman.WsmanError, wql.WqlError) as exc:
            store[key] = exc
    session.perf_prefetched = store


def describe(fields: Mapping[str, Any]) -> str:
    """`Performance counters PerfOS Processor (PercentProcessorTime; _Total)`."""
    cs = [c["counter"] if isinstance(c, Mapping) else c for c in fields.get("counters") or []]
    cs = [f"{{param: {c['param']}}}" if isinstance(c, Mapping) and "param" in c else
          f"{{item: {c['item']}}}" if isinstance(c, Mapping) else str(c) for c in cs]  # fmt: skip
    names = ", ".join(cs[:3]) + (" …" if len(cs) > 3 else "")
    inst = fields.get("instances", "all")
    which = "_Total" if inst == "total" else "all instances" if inst == "all" else (
        "instances from a parameter" if isinstance(inst, Mapping)
        else f"{len(inst)} instance{'s' if len(inst) != 1 else ''}"
    )  # fmt: skip
    raw = ", raw" if fields.get("raw") else ""
    obj = " ".join(
        f"{{{next(iter(v))}: {next(iter(v.values()))}}}" if isinstance(v, Mapping) else str(v)
        for v in (fields.get("provider"), fields.get("object"))
    )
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
