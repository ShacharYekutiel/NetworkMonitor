"""[infra-S3] S3-03 kind `wmi_class` (R1, user-authorable; source `winrm`; architecture § IT.8.4).

Typed fields only; the WQL is built by our code (`netmon.infra.winrm.wql`):
- `namespace` (default `root/cimv2`, `^root(/[A-Za-z0-9_]{1,64}){0,6}$`), `class`
  (`^[A-Za-z_][A-Za-z0-9_]{0,127}$`), `properties` (1–32 identifiers, the F0 WMI deny-list at
  load and on every returned row), `where` (≤ 8 terms `{property, op, value}`; ops `eq ne lt gt
  le ge prefix in`; value a scalar, a list ≤ 50 for `in`, or `{param: key}`), `key_property?`
  (one of the properties).
- Rows: one per instance, the properties as fields (WMI text read as bool / number where it is
  one: `netmon.infra.winrm.run.value`).

This module also holds the field checks and the grant text the other WinRM kinds share.
Collector code: no database."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netmon.infra import denylist
from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery
from netmon.infra.kinds.base import KindFieldError, ValidatedFields, join, known_keys, mapping
from netmon.infra.winrm import wql

KEYS = ("namespace", "class", "properties", "where", "key_property")
SOURCE = "winrm"


# ------------------------------------------------------------------ shared field checks
def namespace(v: Any, path: str) -> str:
    if not isinstance(v, str) or not wql.NAMESPACE_RE.match(v):
        raise KindFieldError(path, f"invalid namespace: {v}")
    return v


def class_name(v: Any, path: str) -> str:
    if not isinstance(v, str) or not wql.IDENT_RE.match(v):
        raise KindFieldError(path, f"invalid class name: {v}")
    if denylist.wmi_class_denied(v):  # [infra-S7] reading it has a side effect
        raise KindFieldError(path, f"the WMI class {v} is never read")
    return v


def prop_name(v: Any, path: str) -> str:
    if not isinstance(v, str) or not wql.IDENT_RE.match(v):
        raise KindFieldError(path, f"invalid property name: {v}")
    if denylist.wmi_property_denied(v):
        raise KindFieldError(path, denylist.wmi_message(v))
    return v


def prop_list(v: Any, path: str, lo: int = 1, hi: int = wql.MAX_PROPERTIES) -> list[str]:
    if not isinstance(v, list) or not lo <= len(v) <= hi:
        raise KindFieldError(path, f"invalid value: must be a list of {lo}-{hi} property names")
    out: list[str] = []
    for i, p in enumerate(v):
        name = prop_name(p, join(path, i))
        if name in out:
            raise KindFieldError(join(path, i), f"duplicate property: {name}")
        out.append(name)
    return out


def name_list(v: Any, path: str, hi: int, what: str = "names") -> list[str]:
    """Exact names (service / process / instance names) sent as WQL string literals."""
    if not isinstance(v, list) or not 1 <= len(v) <= hi:
        raise KindFieldError(path, f"invalid value: {what} must be a list of 1-{hi} items")
    out: list[str] = []
    for i, n in enumerate(v):
        p = join(path, i)
        if not isinstance(n, str) or not 1 <= len(n) <= 256:
            raise KindFieldError(p, "invalid value: must be a name of 1-256 characters")
        try:
            wql.string_literal(n)
        except wql.WqlError as exc:
            raise KindFieldError(p, f"invalid value: {exc}") from None
        out.append(n)
    return list(dict.fromkeys(out))


def names_or_param(
    v: Any,
    path: str,
    rel: str,
    hi: int,
    params: list[tuple[str, str, tuple[str, ...]]],
    what: str = "names",
) -> list[str] | dict[str, str]:
    """[S3-05] Exact names, or `{param: key}` of a string_list param (its values are checked as
    WQL literals at run time: `wql.select` refuses what cannot be sent)."""
    from netmon.infra.kinds.base import PARAM_KEY_RE, param_ref

    ref = param_ref(v)
    if ref is not None:
        if not PARAM_KEY_RE.match(ref):
            raise KindFieldError(path, f"invalid value: invalid parameter name: {ref}")
        params.append((rel, ref, ("string_list",)))
        return {"param": ref}
    return name_list(v, path, hi, what)


def grant(namespace_: str, what_en: str, what_he: str) -> dict[str, str]:
    """[IT-X8] What the server's administrator grants when a WinRM query is denied."""
    ns = namespace_.replace("/", "\\")
    return {
        "en": f"For {what_en}: the account of the device's WinRM credential (winrm) needs "
        "membership in Remote Management Users and, on the WMI namespace "
        f"{ns}, Enable Account and Remote Enable (WMI Control → Security; the read-access "
        "guide's GPO steps).",
        "he": f"עבור {what_he}: החשבון של פרטי הגישה ל-WinRM של ההתקן (winrm) צריך חברות "
        f"בקבוצה Remote Management Users, ובמרחב השמות של WMI {ns} את ההרשאות Enable "
        "Account ו-Remote Enable (WMI Control ← Security; לפי צעדי ה-GPO במדריך הרשאות "
        "הקריאה).",
    }


# ------------------------------------------------------------------ the kind
def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    for k in ("class", "properties"):
        if k not in d:
            raise KindFieldError(path, f"missing key: {k}")
    ns = namespace(d.get("namespace", "root/cimv2"), join(path, "namespace"))
    cls = class_name(d["class"], join(path, "class"))
    props = prop_list(d["properties"], join(path, "properties"))
    where, params = wql.check_where(d.get("where"), join(path, "where"))
    kp = d.get("key_property")
    if kp is not None and kp not in props:
        raise KindFieldError(
            join(path, "key_property"), "invalid value: must be one of the properties"
        )
    return ValidatedFields(
        fields={
            "namespace": ns,
            "class": cls,
            "properties": props,
            "where": where,
            "key_property": kp,
        },  # fmt: skip
        row_fields=tuple(props),
        params_used=tuple(dict.fromkeys(k for _p, k, _t in params)),
        param_fields=tuple(params),
    )


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.winrm import run

    f = q.fields
    return await run.run_select(
        session, q, ctx,
        namespace=str(f.get("namespace") or run.CIMV2), cls=str(f["class"]),
        properties=list(f["properties"]), where=list(f.get("where") or []),
    )  # fmt: skip


def describe(fields: Mapping[str, Any]) -> str:
    """`WMI root/cimv2 Win32_Service (Name, State, StartMode …; 1 condition)`."""
    props = list(fields.get("properties") or [])
    names = ", ".join(props[:3]) + (" …" if len(props) > 3 else "")
    n = len(fields.get("where") or [])
    cond = f"; {n} condition{'s' if n != 1 else ''}" if n else ""
    return f"WMI {fields.get('namespace') or 'root/cimv2'} {fields.get('class')} ({names}{cond})"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    cls = str(fields.get("class") or "")
    return grant(str(fields.get("namespace") or "root/cimv2"), f"WMI class {cls}",
                 f"מחלקת WMI {cls}")  # fmt: skip


def session_factory() -> Any:
    from netmon.infra.winrm.session import WinrmSession

    return WinrmSession()


FIELD_INFO: tuple[dict[str, Any], ...] = tuple(
    {"name": n, "type": t, "required": r, "help": {"en": h, "he": h}}
    for n, t, r, h in (
        ("namespace", "string", False, "WMI namespace, default root/cimv2"),
        ("class", "string", True, "WMI class, e.g. Win32_Service"),
        ("properties", "string_list", True, "1-32 properties to read (deny-listed ones refused)"),
        ("where", "list", False, "up to 8 {property, op, value}; op eq ne lt gt le ge prefix in"),
        ("key_property", "string", False, "the property that identifies a row"),
    )
)
