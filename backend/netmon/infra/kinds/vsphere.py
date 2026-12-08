"""[infra-S1] Kind `vsphere` (source `vsphere`, safety class R1, user-authorable; architecture
§ IT.6.2, data-model § [infra-F0] Safety).

Typed fields only — our code builds the property specs; nothing in a template reaches vCenter as
text:

- `mode: objects` — `type` (allow-list), `fields: {<row field>: <property path>}` (1–32),
  optional `list: <path>` with `item_fields: {<row field>: <path within an element>}` (1–32):
  one row per object (one per list element with `list`) + `moref`, `name`, `parent`.
- `mode: perf` — `entity_type`, `counters` (1–32 `group.name.rollup`), `instance` (`""` |
  `"*"`), `interval` (`realtime` | `historical`): one row per entity (and instance with `"*"`).
- `mode: alarms` — `exclude: string_list | {param: key}`: one row per triggered alarm state.
- `mode: about` — no field: one row (`version`, `build`, `api_type`, …).

Property paths are checked against the vSphere deny-list (`denylist.VSPHERE_PROPERTIES`) here,
at load, and again at run time (`attrs.read_path`, `denylist.vsphere_filter_properties`).

**Lazy import:** this module never imports pyVmomi; `installed()` asks
`netmon.infra.vsphere.client` (find_spec, evaluated once). Pure: no import from the database
layer or the runtime."""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from typing import Any

from netmon.infra import denylist
from netmon.infra.collector.interface import (
    WHY_SUFFIX,
    CollectFailure,
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    Row,
    clip_cell,
    clip_message,
)
from netmon.infra.kinds.base import (
    FIELD_NAME_RE,
    PARAM_KEY_RE,
    KindFieldError,
    ValidatedFields,
    field_name,
    join,
    known_keys,
    mapping,
    param_ref,
    text,
)
from netmon.infra.vsphere import client

MODES = ("objects", "perf", "alarms", "about")
OBJECT_TYPES = (
    "HostSystem",
    "VirtualMachine",
    "Datastore",
    "ClusterComputeResource",
    "ComputeResource",
    "Datacenter",
    "ResourcePool",
    "Folder",
)
PERF_ENTITY_TYPES = ("HostSystem", "VirtualMachine", "ClusterComputeResource", "Datastore")
PERF_INTERVALS = ("realtime", "historical")  # 20 s samples | 300 s
PERF_INSTANCES = ("", "*")  # aggregate | every instance
ROLLUPS = ("average", "minimum", "maximum", "latest", "summation", "none")
MAX_FIELDS = 32
MAX_COUNTERS = 32
MAX_EXCLUDE = 200  # data-model: `alarm_exclude` max 200 items
MAX_EXCLUDE_ITEM = 256

PATH_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9]*(\.[a-zA-Z][a-zA-Z0-9]*){0,7}$")
COUNTER_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9]*\.[a-zA-Z][a-zA-Z0-9]*\.([a-z]+)$")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")

OBJECT_ROW_FIELDS = ("moref", "name", "parent")
PERF_ROW_FIELDS = ("moref", "name")
ALARM_ROW_FIELDS = (
    "key",
    "system_name",
    "name",
    "status",
    "entity_type",
    "entity_name",
    "time",
    "acknowledged",
    "excluded",
)
ABOUT_ROW_FIELDS = ("version", "build", "api_type", "api_version", "product_line", "instance_uuid")
MODE_KEYS = {
    "objects": ("mode", "type", "fields", "list", "item_fields"),
    "perf": ("mode", "entity_type", "counters", "instance", "interval"),
    "alarms": ("mode", "exclude"),
    "about": ("mode",),
}
# GET /api/infra/kinds `QueryKindInfo.fields` (api.md § [infra-F0] Types)
FIELD_INFO: tuple[dict[str, Any], ...] = (
    {
        "name": "mode",
        "type": "enum",
        "required": True,
        "help": {
            "en": "objects | perf | alarms | about",
            "he": "objects | perf | alarms | about",
        },
    },
    {
        "name": "type",
        "type": "enum",
        "required": False,
        "help": {
            "en": "objects: the managed-object type (HostSystem, VirtualMachine, Datastore, …)",
            "he": "objects: סוג האובייקט המנוהל (HostSystem, VirtualMachine, Datastore, …)",
        },
    },
    {
        "name": "fields",
        "type": "mapping",
        "required": False,
        "help": {
            "en": "objects: row field → property path (1-32)",
            "he": "objects: שדה בשורה ← נתיב מאפיין (1-32)",
        },
    },
    {
        "name": "list",
        "type": "string",
        "required": False,
        "help": {
            "en": "objects: a list property expanded into one row per element",
            "he": "objects: מאפיין רשימה שכל איבר בו הופך לשורה",
        },
    },
    {
        "name": "item_fields",
        "type": "mapping",
        "required": False,
        "help": {
            "en": "objects with list: row field → path within an element (1-32)",
            "he": "objects עם list: שדה בשורה ← נתיב בתוך איבר (1-32)",
        },
    },
    {
        "name": "entity_type",
        "type": "enum",
        "required": False,
        "help": {
            "en": "perf: HostSystem, VirtualMachine, ClusterComputeResource or Datastore",
            "he": "perf: HostSystem, VirtualMachine, ClusterComputeResource או Datastore",
        },
    },
    {
        "name": "counters",
        "type": "list",
        "required": False,
        "help": {
            "en": "perf: performance counters group.name.rollup (1-32)",
            "he": "perf: מוני ביצועים group.name.rollup (1-32)",
        },
    },
    {
        "name": "instance",
        "type": "enum",
        "required": False,
        "help": {
            "en": 'perf: "" (aggregate) or "*" (every instance)',
            "he": 'perf: "" (מצטבר) או "*" (כל מופע)',
        },
    },
    {
        "name": "interval",
        "type": "enum",
        "required": False,
        "help": {
            "en": "perf: realtime (20 s samples) or historical (300 s)",
            "he": "perf: realtime (דגימות של 20 שניות) או historical (300 שניות)",
        },
    },
    {
        "name": "exclude",
        "type": "string_list",
        "required": False,
        "help": {
            "en": "alarms: alarm system names or names marked excluded",
            "he": "alarms: שמות מערכת או שמות של התראות שיסומנו כמוחרגות",
        },
    },
)


# ------------------------------------------------------------------ field schema
def _prop_path(v: Any, path: str, prefix: str = "") -> str:
    """A property path (`^[a-zA-Z][a-zA-Z0-9]*(\\.…){0,7}$`), refused when it — or, for an
    element path, `prefix.path` — is on the deny-list."""
    if not isinstance(v, str) or not PATH_RE.match(v):
        raise KindFieldError(
            path, "invalid value: a property path is up to 8 names joined by . (letters, digits)"
        )
    full = f"{prefix}.{v}" if prefix else v
    if denylist.vsphere_property_denied(full):
        raise KindFieldError(path, denylist.vsphere_message(full))
    return v


def _field_map(v: Any, path: str, prefix: str, taken: set[str]) -> dict[str, str]:
    d = mapping(v, path)
    if not 1 <= len(d) <= MAX_FIELDS:
        raise KindFieldError(path, f"invalid value: must have 1-{MAX_FIELDS} fields")
    out: dict[str, str] = {}
    for name, p in d.items():
        fp = join(path, str(name))
        fname = field_name(name, fp)
        if fname in taken:
            raise KindFieldError(fp, f"duplicate field: {fname}")
        taken.add(fname)
        out[fname] = _prop_path(p, fp, prefix)
    return out


def _enum(d: Mapping[str, Any], key: str, path: str, allowed: tuple[str, ...]) -> str:
    v = d[key]
    if v not in allowed:
        shown = ", ".join(f'"{a}"' if a in ("", "*") else a for a in allowed)
        raise KindFieldError(join(path, key), f"invalid value: must be one of {shown}")
    return str(v)


def counter_field(counter: str) -> str:
    """The row field of a counter: `cpu.usage.average` → `cpu_usage_average`,
    `disk.maxTotalLatency.latest` → `disk_max_total_latency_latest`."""
    return "_".join(_CAMEL.sub("_", part).lower() for part in counter.split("."))


def _counters(v: Any, path: str) -> list[dict[str, str]]:
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_COUNTERS:
        raise KindFieldError(path, f"invalid value: must be a list of 1-{MAX_COUNTERS} counters")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for i, item in enumerate(v):
        p = join(path, i)
        if isinstance(item, Mapping):
            known_keys(item, p, ("field", "counter"))
            for k in ("field", "counter"):
                if k not in item:
                    raise KindFieldError(p, f"missing key: {k}")
            counter, name = item["counter"], field_name(item["field"], join(p, "field"))
            cp = join(p, "counter")
        else:
            counter, name, cp = item, None, p
        m = COUNTER_RE.match(counter) if isinstance(counter, str) else None
        if m is None:
            raise KindFieldError(cp, "invalid value: a counter is group.name.rollup")
        if m.group(1) not in ROLLUPS:
            raise KindFieldError(cp, f"invalid value: rollup must be one of {', '.join(ROLLUPS)}")
        if name is None:
            name = counter_field(counter)
            if not FIELD_NAME_RE.match(name):
                raise KindFieldError(
                    cp, f"invalid value: {name} is not a valid field name; use {{field, counter}}"
                )
        if name in seen or name in PERF_ROW_FIELDS or name == "instance":
            raise KindFieldError(cp, f"duplicate field: {name}")
        seen.add(name)
        out.append({"field": name, "counter": counter})
    return out


def _exclude(
    v: Any, path: str
) -> tuple[list[str] | dict[str, str], list[tuple[str, str, tuple[str, ...]]]]:
    key = param_ref(v)
    if key is not None:
        if not PARAM_KEY_RE.match(key):
            raise KindFieldError(path, f"invalid value: invalid parameter name: {key}")
        return {"param": key}, [("exclude", key, ("string_list",))]
    if not isinstance(v, list) or len(v) > MAX_EXCLUDE:
        raise KindFieldError(
            path, f"invalid value: must be a list of at most {MAX_EXCLUDE} names or {{param: key}}"
        )
    out = [text(x, join(path, i), 1, MAX_EXCLUDE_ITEM) for i, x in enumerate(v)]
    return list(dict.fromkeys(out)), []


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    if "mode" not in d:
        raise KindFieldError(path, "missing key: mode")
    mode = d["mode"]
    if mode not in MODES:
        raise KindFieldError(
            join(path, "mode"), f"invalid value: must be one of {', '.join(MODES)}"
        )
    known_keys(d, path, MODE_KEYS[mode])
    if mode == "objects":
        for k in ("type", "fields"):
            if k not in d:
                raise KindFieldError(path, f"missing key: {k}")
        obj_type = _enum(d, "type", path, OBJECT_TYPES)
        taken = set(OBJECT_ROW_FIELDS)
        fmap = _field_map(d["fields"], join(path, "fields"), "", taken)
        out: dict[str, Any] = {"mode": mode, "type": obj_type, "fields": fmap}
        rows = [*OBJECT_ROW_FIELDS, *fmap]
        if "list" in d:
            if "item_fields" not in d:
                raise KindFieldError(path, "missing key: item_fields")
            lst = _prop_path(d["list"], join(path, "list"))
            items = _field_map(d["item_fields"], join(path, "item_fields"), lst, taken)
            out.update(list=lst, item_fields=items)
            rows += list(items)
        elif "item_fields" in d:
            raise KindFieldError(join(path, "item_fields"), "invalid value: needs list")
        return ValidatedFields(fields=out, row_fields=tuple(rows))
    if mode == "perf":
        for k in ("entity_type", "counters"):
            if k not in d:
                raise KindFieldError(path, f"missing key: {k}")
        entity = _enum(d, "entity_type", path, PERF_ENTITY_TYPES)
        counters = _counters(d["counters"], join(path, "counters"))
        instance = _enum({"instance": d.get("instance", "")}, "instance", path, PERF_INSTANCES)
        interval = _enum(
            {"interval": d.get("interval", "realtime")}, "interval", path, PERF_INTERVALS
        )
        rows = [*PERF_ROW_FIELDS, *(["instance"] if instance == "*" else [])]
        rows += [c["field"] for c in counters]
        return ValidatedFields(
            fields={
                "mode": mode,
                "entity_type": entity,
                "counters": counters,
                "instance": instance,
                "interval": interval,
            },
            row_fields=tuple(rows),
        )
    if mode == "alarms":
        exclude, pf = _exclude(d.get("exclude", []), join(path, "exclude"))
        return ValidatedFields(
            fields={"mode": mode, "exclude": exclude},
            row_fields=ALARM_ROW_FIELDS,
            params_used=tuple(k for _f, k, _t in pf),
            param_fields=tuple(pf),
        )
    return ValidatedFields(fields={"mode": "about"}, row_fields=ABOUT_ROW_FIELDS)


def describe(fields: Mapping[str, Any]) -> str:
    """Safety summary line, e.g. `vSphere VirtualMachine properties (runtime.powerState, …)`."""
    mode = fields.get("mode")
    if mode == "objects":
        paths = list((fields.get("fields") or {}).values())
        lst = fields.get("list")
        if lst:
            paths += [f"{lst}[].{p}" for p in (fields.get("item_fields") or {}).values()]
        return f"vSphere {fields.get('type')} properties ({', '.join(paths)})"
    if mode == "perf":
        names = ", ".join(str(c.get("counter")) for c in fields.get("counters") or [])
        return (
            f"vSphere {fields.get('interval', 'realtime')} performance of "
            f"{fields.get('entity_type')} ({names})"
        )
    if mode == "alarms":
        return "vSphere triggered alarms"
    return "vSphere about (version, build, API type)"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    """[IT-X8] architecture § IT.6.2."""
    return {
        "en": "Grant the account the Read-only role on the vCenter object (or the folders / "
        "clusters to monitor), propagated to children.",
        "he": "יש להעניק לחשבון את התפקיד Read-only על אובייקט ה-vCenter (או על התיקיות / "
        "האשכולות שיש לנטר), עם הפצה לאובייקטים שמתחתיו.",
    }


def installed() -> bool:
    return client.installed()


# ------------------------------------------------------------------ session and executor
def session_factory() -> Any:
    """`KindSpec.session_factory`: the vSphere session (its `open()` applies the lazy-import
    rule: `NotInstalled` → the job fails `connect` / `not_installed`)."""
    from netmon.infra.vsphere.session import VsphereSession

    return VsphereSession()


def _paths(fields: Mapping[str, Any]) -> dict[str, list[str]]:
    from netmon.infra.vsphere import mirror

    return mirror.query_paths(fields)


OVERALL_STATUS = "overallStatus"


async def with_alarm_names(
    session: Any,
    rows: list[Row],
    fields: Mapping[str, Any],
    timeout_s: float,
    max_chars: int,
) -> list[Row]:
    """ESXi finding 3: next to each requested `overallStatus` field, the cell `<field>__why`
    names the alarms triggered on the row's object ("Host storage connectivity"), so a red /
    yellow overall status says why. From the mirror's `triggeredAlarmState` (always part of
    the filter) and the session's alarm-definition cache: the definitions not cached yet are
    read in one call (shared with the `alarms` mode); when that call fails, their system
    names / ids are shown. No `overallStatus` field: rows unchanged, no lookup."""
    from netmon.infra.vsphere import alarms

    keys = [k for k, p in fields.items() if p == OVERALL_STATUS]
    if not keys or not rows:
        return rows
    refs = {r.get("moref") for r in rows}
    found = {k: s for k, s in alarms.states(session.mirror.objects).items() if s["entity"] in refs}
    defs: Mapping[str, Any] = session.alarm_defs
    if found:
        try:
            defs = await session.alarm_definitions(
                alarms.missing(found, session.alarm_defs), timeout_s
            )
        except CollectFailure:
            defs = session.alarm_defs
    for r in rows:
        why = alarms.names_on(found, defs, str(r.get("moref"))) if found else None
        for k in keys:
            r[k + WHY_SUFFIX] = clip_cell(why, max_chars)
    return rows


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    """Every mode first brings the session's inventory mirror up to date when its update
    interval has passed (one incremental call; the delta rides on the job's result).
    `objects`, `about` and `alarms` are then answered from the mirror / the login facts with no
    remote call (alarm definitions not yet cached: one call); `perf` from the values the job's
    `prepare_job` read (one `QueryPerf` per interval kind for the whole job)."""
    from netmon.infra.vsphere import alarms
    from netmon.infra.vsphere.perf import rows as perf_rows

    started = time.perf_counter()

    def result(status: str, **kw: Any) -> QueryResult:
        if "message" in kw:
            kw["message"] = clip_message(kw["message"])
        return QueryResult(
            q.query_id,
            q.binding_id,
            status,  # type: ignore[arg-type]
            duration_ms=int((time.perf_counter() - started) * 1000),
            **kw,
        )

    try:
        client.import_pyvmomi()
    except client.NotInstalled as exc:
        return result("error", message=str(exc))
    if not getattr(session, "is_open", False):
        return result("error", message="vSphere session not open")
    f = q.fields
    mode = f.get("mode")
    try:
        session.add_paths(_paths(f))
        await session.refresh_inventory(ctx, timeout=q.timeout_s)
    except CollectFailure as exc:
        return result("error", message=str(exc))
    if mode == "about":
        about = session.about or {}
        row = {k: clip_cell(about.get(k), ctx.cell_max_chars) for k in ABOUT_ROW_FIELDS}
        return result("ok", rows=[row])
    if mode == "objects":
        wsdl = str(f["type"])
        bad = session.refused(wsdl, _paths(f).get(wsdl, []))
        if bad:
            return result(
                "error", message=f"property {bad[0]} is not valid for {wsdl} on this server"
            )
        rows, truncated = session.mirror.rows(
            wsdl,
            f.get("fields") or {},
            f.get("list"),
            f.get("item_fields"),
            ctx.query_max_rows,
            ctx.cell_max_chars,
            only=f.get("object_ref"),  # a via-binding: its host only
        )
        rows = await with_alarm_names(
            session, rows, f.get("fields") or {}, q.timeout_s, ctx.cell_max_chars
        )
        return result("ok", rows=rows, truncated=truncated)
    if mode == "perf":
        interval = str(f.get("interval") or "realtime")
        if interval not in session.perf_values and not session.perf_error:
            # run alone (the bind preview runs queries one by one, without `prepare_job`)
            await session.prepare_job([q], ctx)
        if session.perf_error:
            return result("error", message=session.perf_error)
        values = session.perf_values.get(interval)
        if values is None:
            return result("error", message="performance values were not read for this job")
        wsdl = str(f["entity_type"])
        refs = sorted(r for r, o in session.mirror.objects.items() if o.wsdl == wsdl)
        if f.get("object_ref") is not None:
            refs = [r for r in refs if r == f["object_ref"]]
        names = {r: session.mirror.objects[r].props.get("name") for r in refs}
        known = session.counters or {}
        if not any(str(c["counter"]) in known for c in f.get("counters") or []):
            return result("not_present", message="none of the counters exists on this server")
        rows = perf_rows(f, refs, names, values)
        return result(
            "ok", rows=rows[: ctx.query_max_rows], truncated=len(rows) > ctx.query_max_rows
        )
    if mode == "alarms":
        found = alarms.states(session.mirror.objects)
        try:
            defs = await session.alarm_definitions(
                alarms.missing(found, session.alarm_defs), q.timeout_s
            )
        except CollectFailure as exc:
            return result("error", message=str(exc))
        exclude = f.get("exclude")
        rows = alarms.rows(
            found,
            defs,
            exclude if isinstance(exclude, list) else [],
            session.mirror.objects,
            ctx.cell_max_chars,
            only=f.get("object_ref"),
        )
        return result(
            "ok", rows=rows[: ctx.query_max_rows], truncated=len(rows) > ctx.query_max_rows
        )
    return result("error", message=f"unknown vSphere query mode: {mode}")
