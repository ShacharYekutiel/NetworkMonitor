"""[infra-S3] S3-03 kind `wmi_method_read` (R1, **reference only**; source `winrm`; architecture
§ IT.8.4): a registry read through `StdRegProv`, only as a catalog reference.

Fields (in every file, shipped included): `ref` ∈ `registry.enum_key`, `registry.get_dword`,
`registry.get_string`, `registry.get_multi_string`; `args.key` exactly one of the catalog's
allowed keys (`netmon.infra.winrm.catalog.ALLOWED_KEYS`); `args.value` (value reads only) one of
`catalog.ALLOWED_VALUES`. `registry.check_access` is code-only (the privilege check).

Rows: `enum_key` → one row `{name}` per sub key; a value read → one row `{present, value}`
(`present: false` when the key or value does not exist — ReturnValue 2 — which is an answer,
not an error). ReturnValue 5 → `denied`; any other non-zero ReturnValue → `error`."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery, clip_cell
from netmon.infra.kinds import wmi_class as wc
from netmon.infra.kinds.base import KindFieldError, ValidatedFields, join, known_keys, mapping
from netmon.infra.winrm import catalog

KEYS = ("ref", "args")
NOT_FOUND = 2
ACCESS_DENIED = 5


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    if "ref" not in d:
        raise KindFieldError(path, "missing key: ref")
    if d["ref"] == catalog.PENDING_REBOOT:  # [S3-05] composite: fixed keys, no args
        if d.get("args") not in (None, {}):
            raise KindFieldError(join(path, "args"), f"invalid value: {d['ref']} takes no args")
        return ValidatedFields(
            fields={"ref": d["ref"], "args": {}}, row_fields=catalog.PENDING_REBOOT_FIELDS
        )
    if d["ref"] == catalog.EXCHANGE_SETUP:  # [infra-S6] composite: fixed key, no args
        if d.get("args") not in (None, {}):
            raise KindFieldError(join(path, "args"), f"invalid value: {d['ref']} takes no args")
        return ValidatedFields(
            fields={"ref": d["ref"], "args": {}}, row_fields=catalog.EXCHANGE_SETUP_FIELDS
        )
    if d["ref"] == catalog.SHAREPOINT_SETUP:  # [infra-S7] composite: fixed keys, no args
        if d.get("args") not in (None, {}):
            raise KindFieldError(join(path, "args"), f"invalid value: {d['ref']} takes no args")
        return ValidatedFields(
            fields={"ref": d["ref"], "args": {}}, row_fields=catalog.SHAREPOINT_SETUP_FIELDS
        )
    r = catalog.REFS.get(d["ref"]) if isinstance(d["ref"], str) else None
    if r is None:
        raise KindFieldError(join(path, "ref"), f"unknown wmi_method_read reference: {d['ref']}")
    apath = join(path, "args")
    args = mapping(d.get("args"), apath)
    known_keys(args, apath, ("key", "value") if r.takes_value else ("key",))
    if args.get("key") not in catalog.ALLOWED_KEYS:
        raise KindFieldError(
            join(apath, "key"), f"invalid value: key not in the catalog: {args.get('key')}"
        )
    out: dict[str, Any] = {"ref": r.ref, "args": {"key": args["key"]}}
    if r.takes_value:
        if args.get("value") not in catalog.ALLOWED_VALUES:
            raise KindFieldError(
                join(apath, "value"),
                f"invalid value: value not in the catalog: {args.get('value')}",
            )
        out["args"]["value"] = args["value"]
    return ValidatedFields(fields=out, row_fields=r.row_fields)


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.winrm import run, wsman
    from netmon.infra.winrm import session as ws

    started = time.perf_counter()
    if q.fields.get("ref") == catalog.PENDING_REBOOT:
        return await _pending_reboot(session, q, ctx, started)
    if q.fields.get("ref") == catalog.EXCHANGE_SETUP:
        return await _exchange_setup(session, q, ctx, started)
    if q.fields.get("ref") == catalog.SHAREPOINT_SETUP:
        return await _sharepoint_setup(session, q, ctx, started)
    r = catalog.REFS[str(q.fields["ref"])]
    a = q.fields.get("args") or {}
    try:
        client = await run.client_of(session, ctx)
    except wsman.WsmanError as exc:
        return run.result(q, started, run.status_of(exc, session), message=exc.message)
    hive, sub = catalog.split_key(str(a["key"]))
    call: dict[str, Any] = {"hDefKey": hive, "sSubKeyName": sub}
    if r.takes_value:
        call["sValueName"] = str(a["value"])
    try:
        out = await client.invoke(
            "root/default", "StdRegProv", r.method, call, ws.limits(ctx, q.timeout_s)
        )
    except wsman.WsmanError as exc:
        return run.result(q, started, run.status_of(exc, session), message=exc.message)
    rv = run.value(out.get("ReturnValue"))
    if rv == ACCESS_DENIED:
        return run.result(q, started, "denied", message=f"access denied reading {a['key']}")
    if r.takes_value:
        if rv == NOT_FOUND:
            return run.result(q, started, "ok", rows=[{"present": False, "value": None}])
        if rv != 0:
            return run.result(q, started, "error", message=f"{r.method} returned {rv}")
        v = next((out[k] for k in ("uValue", "sValue") if k in out), None)
        if v is None:
            v = next((x for k, x in out.items() if k != "ReturnValue"), None)
        v = run.value(v)
        if isinstance(v, list):
            v = "\n".join(str(x) for x in v)
        return run.result(
            q, started, "ok", rows=[{"present": True, "value": clip_cell(v, ctx.cell_max_chars)}]
        )
    if rv == NOT_FOUND:
        return run.result(q, started, "ok", rows=[])
    if rv != 0:
        return run.result(q, started, "error", message=f"{r.method} returned {rv}")
    names = out.get("sNames")
    names = names if isinstance(names, list) else ([] if names is None else [names])
    rows = [{"name": clip_cell(str(n), ctx.cell_max_chars)} for n in names][: ctx.query_max_rows]
    return run.result(q, started, "ok", rows=rows, truncated=len(names) > ctx.query_max_rows)


async def _pending_reboot(
    session: Any, q: ResolvedQuery, ctx: ExecCtx, started: float
) -> QueryResult:
    """The three reads of `registry.pending_reboot` → one row of 0 / 1 per reason and
    `pending` (their max). A key or value that does not exist is 0; access denied on any read
    → `denied` (the row would hide a reason otherwise)."""
    from netmon.infra.winrm import run, wsman
    from netmon.infra.winrm import session as ws

    try:
        client = await run.client_of(session, ctx)
    except wsman.WsmanError as exc:
        return run.result(q, started, run.status_of(exc, session), message=exc.message)
    lim = ws.limits(ctx, q.timeout_s)
    row: dict[str, Any] = {}
    for field, method, key, value_name, signal in catalog.PENDING_REBOOT_READS:
        hive, sub = catalog.split_key(key)
        call: dict[str, Any] = {"hDefKey": hive, "sSubKeyName": sub}
        if value_name is not None:
            call["sValueName"] = value_name
        try:
            out = await client.invoke("root/default", "StdRegProv", method, call, lim)
        except wsman.WsmanError as exc:
            return run.result(q, started, run.status_of(exc, session), message=exc.message)
        rv = run.value(out.get("ReturnValue"))
        if rv == ACCESS_DENIED:
            return run.result(q, started, "denied", message=f"access denied reading {key}")
        if rv == NOT_FOUND:
            row[field] = 0
            continue
        if rv != 0:
            return run.result(q, started, "error", message=f"{method} returned {rv}")
        if signal is not None:
            names = out.get("sNames")
            names = names if isinstance(names, list) else ([] if names is None else [names])
            row[field] = int(any(str(n).lower() == signal.lower() for n in names))
        else:
            v = out.get("sValue")
            vals = v if isinstance(v, list) else ([] if v is None else [v])
            row[field] = int(any(str(x).strip() for x in vals))
    row["pending"] = max(row.values()) if row else 0
    return run.result(q, started, "ok", rows=[row])


async def _exchange_setup(
    session: Any, q: ResolvedQuery, ctx: ExecCtx, started: float
) -> QueryResult:
    """[infra-S6] The four `GetDWORDValue` reads of `registry.exchange_setup` → one row of the
    values plus `version` (`major.minor.build.revision`). The key or a value missing →
    `not_present` (not an Exchange server, or an installation without a setup record); access
    denied on any read → `denied`."""
    from netmon.infra.winrm import run, wsman
    from netmon.infra.winrm import session as ws

    try:
        client = await run.client_of(session, ctx)
    except wsman.WsmanError as exc:
        return run.result(q, started, run.status_of(exc, session), message=exc.message)
    lim = ws.limits(ctx, q.timeout_s)
    hive, sub = catalog.split_key(catalog.EXCHANGE_SETUP_KEY)
    row: dict[str, Any] = {}
    for name in catalog.EXCHANGE_SETUP_VALUES:
        call = {"hDefKey": hive, "sSubKeyName": sub, "sValueName": name}
        try:
            out = await client.invoke("root/default", "StdRegProv", "GetDWORDValue", call, lim)
        except wsman.WsmanError as exc:
            return run.result(q, started, run.status_of(exc, session), message=exc.message)
        rv = run.value(out.get("ReturnValue"))
        if rv == ACCESS_DENIED:
            return run.result(
                q, started, "denied", message=f"access denied reading {catalog.EXCHANGE_SETUP_KEY}"
            )
        if rv == NOT_FOUND:
            return run.result(
                q, started, "not_present", message="no Exchange Server setup key on this server"
            )
        if rv != 0:
            return run.result(q, started, "error", message=f"GetDWORDValue returned {rv}")
        v = run.value(out.get("uValue"))
        try:
            row[name] = int(str(v))
        except ValueError:
            return run.result(q, started, "error", message=f"{name} is not a number")
    row["version"] = ".".join(str(row[n]) for n in catalog.EXCHANGE_SETUP_VALUES)
    return run.result(q, started, "ok", rows=[row])


def farm_guid(v: Any) -> str | None:
    """`{6B4F…}` / `6b4f…` → the lower-case GUID without braces; anything else → None."""
    import uuid

    if not isinstance(v, str):
        return None
    t = v.strip().strip("{}").strip()
    try:
        return str(uuid.UUID(t)) if len(t) == 36 else None
    except ValueError:
        return None


async def _sharepoint_setup(
    session: Any, q: ResolvedQuery, ctx: ExecCtx, started: float
) -> QueryResult:
    """[infra-S7] S7-03 `registry.sharepoint_setup` (architecture § IT.12.4): `EnumKey` of the
    `…\\16.0` key (missing → `not_present`; denied → `denied`), then exactly the three
    `GetStringValue` reads of the catalog — `Version` (denied → `denied`), `WSS\\ServerRole`
    (denied or missing → null) and `Secure\\ConfigDb\\Id` (denied → `farm_id: null`,
    `farm_id_note: unreadable`, the query still `ok`; missing → `farm_id_note: not_present`).
    Nothing else under `Secure` is ever asked for (the `dsn` value above all)."""
    from netmon.infra.winrm import run, wsman
    from netmon.infra.winrm import session as ws

    try:
        client = await run.client_of(session, ctx)
    except wsman.WsmanError as exc:
        return run.result(q, started, run.status_of(exc, session), message=exc.message)
    lim = ws.limits(ctx, q.timeout_s)

    async def invoke(method: str, key: str, value: str | None) -> tuple[int | None, Any]:
        hive, sub = catalog.split_key(key)
        call: dict[str, Any] = {"hDefKey": hive, "sSubKeyName": sub}
        if value is not None:
            call["sValueName"] = value
        out = await client.invoke("root/default", "StdRegProv", method, call, lim)
        return run.value(out.get("ReturnValue")), run.value(out.get("sValue"))

    try:
        rv, _ = await invoke("EnumKey", catalog.SHAREPOINT_KEY, None)
        if rv == ACCESS_DENIED:
            return run.result(
                q, started, "denied", message=f"access denied reading {catalog.SHAREPOINT_KEY}"
            )
        if rv == NOT_FOUND:
            return run.result(
                q, started, "not_present",
                message="no SharePoint Server 2016 / 2019 / Subscription Edition key (16.0)",
            )  # fmt: skip
        if rv != 0:
            return run.result(q, started, "error", message=f"EnumKey returned {rv}")
        row: dict[str, Any] = {"present": 1, "farm_id_note": None}
        for field, key, value in catalog.SHAREPOINT_SETUP_READS:
            rv, v = await invoke("GetStringValue", key, value)
            if rv == 0:
                row[field] = clip_cell(v, ctx.cell_max_chars) if v is not None else None
            elif rv == ACCESS_DENIED and field == "version":
                return run.result(q, started, "denied", message=f"access denied reading {key}")
            elif rv in (ACCESS_DENIED, NOT_FOUND):
                row[field] = None
                if field == "farm_id":
                    row["farm_id_note"] = "unreadable" if rv == ACCESS_DENIED else "not_present"
            else:
                return run.result(q, started, "error", message=f"GetStringValue returned {rv}")
    except wsman.WsmanError as exc:
        return run.result(q, started, run.status_of(exc, session), message=exc.message)
    row["farm_id"] = farm_guid(row.get("farm_id"))
    from netmon.infra.sharepoint import builds  # [infra-S7] S7-04 (data only)

    row["build_month"] = builds.build_month(row.get("version"))
    if row["farm_id"] is None and row["farm_id_note"] is None:
        row["farm_id_note"] = "not_present"  # a value that is not a GUID: no farm identity
    message = "farm_id_unreadable" if row["farm_id_note"] == "unreadable" else None
    return run.result(q, started, "ok", rows=[row], message=message)


def describe(fields: Mapping[str, Any]) -> str:
    """`Registry registry.get_dword HKLM\\…\\Updates UpdateExeVolatile`."""
    if fields.get("ref") == catalog.PENDING_REBOOT:
        return (
            "Registry: pending-reboot signals (component servicing, Windows Update, file renames)"
        )
    if fields.get("ref") == catalog.EXCHANGE_SETUP:
        return "Registry: Exchange Server setup version (MsiProductMajor … MsiBuildMinor)"
    if fields.get("ref") == catalog.SHAREPOINT_SETUP:
        return "Registry: SharePoint Server version, server role and farm identity (ConfigDb Id)"
    a = fields.get("args") or {}
    tail = f" {a['value']}" if a.get("value") else ""
    return f"Registry {fields.get('ref')} {a.get('key')}{tail}"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    key = (fields.get("args") or {}).get("key")
    if fields.get("ref") == catalog.PENDING_REBOOT:
        key = ", ".join(k for _f, _m, k, _v, _s in catalog.PENDING_REBOOT_READS)
    if fields.get("ref") == catalog.EXCHANGE_SETUP:
        key = catalog.EXCHANGE_SETUP_KEY
    if fields.get("ref") == catalog.SHAREPOINT_SETUP:
        key = catalog.SHAREPOINT_KEY
    return wc.grant("root/default", f"the registry key {key}", f"מפתח הרישום {key}")


session_factory = wc.session_factory

FIELD_INFO: tuple[dict[str, Any], ...] = (
    {"name": "ref", "type": "enum", "required": True,
     "help": {"en": ", ".join((*catalog.REFS, *catalog.COMPOSITE_REFS)),
              "he": ", ".join((*catalog.REFS, *catalog.COMPOSITE_REFS))}},
    {"name": "args", "type": "object", "required": False,
     "help": {"en": "{key, value?} from the catalog", "he": "{key, value?} מתוך הקטלוג"}},
)  # fmt: skip
