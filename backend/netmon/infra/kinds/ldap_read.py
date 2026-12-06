"""[infra-S6] S6-01 kind `ldap_read` (R1, user-authorable; source `ldap`; architecture
§ IT.11.2).

Typed fields only — the filter and the base DN are built by our code (`netmon.infra.ldap.filter`):
- `naming_context`: `configuration` | `domain` | `schema` | `rootdse` (read from the RootDSE
  after the bind; never an absolute DN from a file);
- `base`: a relative DN (≤ 512 characters, RDN syntax checked, values re-escaped by RFC 4514)
  appended to the naming context, or `""`; `rootdse` takes `""` only;
- `scope`: `base` | `one` | `sub` (default `sub`; `rootdse`: `base`);
- `object_class`: an identifier, required unless `rootdse`;
- `filter`: ≤ 8 AND-ed terms `{attribute, op: eq | present | ge | le | bit_and, value?}`, values
  literal (string / integer) or `{param: key}` — every value escaped by RFC 4515 when sent;
- `attributes`: 1–32 attribute names; the F0 LDAP deny-list refused here and stripped again
  from every answer;
- `max_rows?`: 1–1 000 000, also capped by `infra_query_max_rows`.

Rows: one per entry, the attributes (as written) plus `dn` relative to the naming context.
`describe` names the naming context and object class, never a filter value (NL-3).
Collector code: no database; ldap3 only inside `netmon.infra.ldap`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netmon.infra import denylist
from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery
from netmon.infra.kinds.base import (
    PARAM_KEY_RE,
    KindFieldError,
    ValidatedFields,
    int_in,
    join,
    known_keys,
    mapping,
    param_ref,
)
from netmon.infra.ldap import filter as lf

SOURCE = "ldap"
KEYS = ("naming_context", "base", "scope", "object_class", "filter", "attributes", "max_rows")
NAMING_CONTEXTS = ("configuration", "domain", "schema", "rootdse")
SCOPES = ("base", "one", "sub")
MAX_ATTRIBUTES = 32
MAX_ROWS = 1_000_000
ROW_DN = "dn"


def _attribute(v: Any, path: str) -> str:
    try:
        name = lf.check_name(v)
    except lf.FilterError:
        raise KindFieldError(path, f"invalid attribute name: {v}") from None
    if denylist.ldap_attribute_denied(name):
        raise KindFieldError(path, denylist.ldap_message(name))
    return name


def _attributes(v: Any, path: str) -> list[str]:
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_ATTRIBUTES:
        raise KindFieldError(
            path, f"invalid value: must be a list of 1-{MAX_ATTRIBUTES} attribute names"
        )
    out: list[str] = []
    for i, a in enumerate(v):
        name = _attribute(a, join(path, i))
        if name.casefold() in (x.casefold() for x in out) or name.casefold() == ROW_DN:
            raise KindFieldError(join(path, i), f"duplicate attribute: {name}")
        out.append(name)
    return out


def _filter(
    v: Any, path: str
) -> tuple[list[dict[str, Any]], list[tuple[str, str, tuple[str, ...]]]]:
    if v is None:
        return [], []
    if not isinstance(v, list) or len(v) > lf.MAX_TERMS:
        raise KindFieldError(path, f"invalid value: must be a list of at most {lf.MAX_TERMS} terms")
    terms: list[dict[str, Any]] = []
    params: list[tuple[str, str, tuple[str, ...]]] = []
    for i, t in enumerate(v):
        p = join(path, i)
        d = mapping(t, p)
        known_keys(d, p, ("attribute", "op", "value"))
        for k in ("attribute", "op"):
            if k not in d:
                raise KindFieldError(p, f"missing key: {k}")
        attr = _attribute(d["attribute"], join(p, "attribute"))
        op = d["op"]
        if op not in lf.OPS:
            raise KindFieldError(
                join(p, "op"), f"invalid value: must be one of {', '.join(lf.OPS)}"
            )
        val = d.get("value")
        ref = param_ref(val)
        if ref is not None:
            if op == "present":
                raise KindFieldError(join(p, "value"), "invalid value: present takes no value")
            if not PARAM_KEY_RE.match(ref):
                raise KindFieldError(
                    join(p, "value"), f"invalid value: invalid parameter name: {ref}"
                )
            types = ("integer",) if op == "bit_and" else ("string", "integer", "enum")
            params.append((f"filter[{i}].value", ref, types))
            terms.append({"attribute": attr, "op": op, "value": {"param": ref}})
            continue
        try:
            lf.term(attr, op, val)
        except lf.FilterError as exc:
            raise KindFieldError(join(p, "value"), f"invalid value: {exc}") from None
        terms.append({"attribute": attr, "op": op, "value": None if op == "present" else val})
    return terms, params


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    for k in ("naming_context", "attributes"):
        if k not in d:
            raise KindFieldError(path, f"missing key: {k}")
    nc = d["naming_context"]
    if nc not in NAMING_CONTEXTS:
        raise KindFieldError(
            join(path, "naming_context"),
            f"invalid value: must be one of {', '.join(NAMING_CONTEXTS)}",
        )
    try:
        base = lf.parse_relative_dn(d.get("base", ""))
    except lf.FilterError as exc:
        raise KindFieldError(join(path, "base"), f"invalid value: {exc}") from None
    scope = d.get("scope", "base" if nc == "rootdse" else "sub")
    if scope not in SCOPES:
        raise KindFieldError(
            join(path, "scope"), f"invalid value: must be one of {', '.join(SCOPES)}"
        )
    oc = d.get("object_class")
    if nc == "rootdse":
        if base:
            raise KindFieldError(join(path, "base"), "invalid value: the RootDSE has no base")
        if scope != "base":
            raise KindFieldError(
                join(path, "scope"), "invalid value: the RootDSE is read with base"
            )
        if oc is not None:
            raise KindFieldError(join(path, "object_class"), "invalid value: not with rootdse")
        if d.get("filter"):
            raise KindFieldError(join(path, "filter"), "invalid value: not with rootdse")
    else:
        if oc is None:
            raise KindFieldError(path, "missing key: object_class")
        try:
            oc = lf.check_name(oc, "object class")
        except lf.FilterError:
            raise KindFieldError(
                join(path, "object_class"), f"invalid object class: {oc}"
            ) from None
    terms, params = _filter(d.get("filter"), join(path, "filter"))
    attrs = _attributes(d["attributes"], join(path, "attributes"))
    max_rows = d.get("max_rows")
    if max_rows is not None:
        max_rows = int_in(max_rows, join(path, "max_rows"), 1, MAX_ROWS)
    return ValidatedFields(
        fields={
            "naming_context": nc,
            "base": [[t, v] for t, v in base],
            "scope": scope,
            "object_class": oc,
            "filter": terms,
            "attributes": attrs,
            "max_rows": max_rows,
        },
        row_fields=(*attrs, ROW_DN),
        params_used=tuple(dict.fromkeys(k for _p, k, _t in params)),
        param_fields=tuple(params),
    )


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.ldap import session as ldap_session

    return await ldap_session.run_query(session, q, ctx)


def session_factory() -> Any:
    from netmon.infra.ldap.session import LdapSession

    return LdapSession()


def installed() -> bool:
    from netmon.infra.ldap import connect

    return connect.installed()


def describe(fields: Mapping[str, Any]) -> str:
    """`LDAP configuration/msExchExchangeServer (sub; 2 conditions; name, serialNumber …)` —
    never a filter value (NL-3)."""
    nc = str(fields.get("naming_context") or "")
    oc = fields.get("object_class")
    head = f"LDAP {nc}/{oc}" if oc else f"LDAP {nc}"
    attrs = list(fields.get("attributes") or [])
    names = ", ".join(attrs[:3]) + (" …" if len(attrs) > 3 else "")
    n = len(fields.get("filter") or [])
    cond = f"; {n} condition{'s' if n != 1 else ''}" if n else ""
    return f"{head} ({fields.get('scope') or 'sub'}{cond}; {names})"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    nc = str(fields.get("naming_context") or "domain")
    return {
        "en": f"For this LDAP read the account of the device's directory credential (ldap) needs "
        f"read access to the {nc} naming context (List Contents and Read Property on the "
        "objects read; any authenticated user has it by default). Never a write permission.",
        "he": f"עבור קריאת LDAP זו, החשבון של פרטי הגישה לספרייה של ההתקן (ldap) צריך הרשאת "
        f"קריאה בהקשר השמות {nc} (List Contents ו-Read Property על האובייקטים הנקראים; כל משתמש "
        "מאומת מקבל אותה כברירת מחדל). לעולם לא הרשאת כתיבה.",
    }


FIELD_INFO: tuple[dict[str, Any], ...] = tuple(
    {"name": n, "type": t, "required": r, "help": {"en": h, "he": he}}
    for n, t, r, h, he in (
        (
            "naming_context",
            "enum",
            True,
            "configuration, domain, schema or rootdse",
            "configuration, domain, schema או rootdse",
        ),
        (
            "base",
            "string",
            False,
            "relative DN under the naming context, e.g. CN=Services",
            "DN יחסי מתחת להקשר השמות, למשל CN=Services",
        ),
        (
            "scope",
            "enum",
            False,
            "base, one or sub (default sub)",
            "base, one או sub (ברירת מחדל sub)",
        ),
        ("object_class", "string", True, "object class to read", "מחלקת האובייקטים לקריאה"),
        (
            "filter",
            "list",
            False,
            "up to 8 {attribute, op, value}; op eq present ge le bit_and",
            "עד 8 {attribute, op, value}; op eq present ge le bit_and",
        ),
        (
            "attributes",
            "string_list",
            True,
            "1-32 attributes to read (deny-listed ones refused)",
            "1-32 תכונות לקריאה (תכונות ברשימת החסימה נדחות)",
        ),
        (
            "max_rows",
            "integer",
            False,
            "most entries kept (also capped by infra_query_max_rows)",
            "מספר הרשומות המרבי (מוגבל גם ב-infra_query_max_rows)",
        ),
    )
)
