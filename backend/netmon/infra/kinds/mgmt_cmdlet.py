"""[infra-S6] S6-07 kind `mgmt_cmdlet` (R2, **reference only**, never user-authorable; source
`psrp`, sensor type `win_query`; architecture § IT.11.6, IT.11.11).

Fields: `ref` — an entry of THE allow-list (`netmon.infra.psrp.catalog`) — and `args`. Every
parameter value is an identifier from our own LDAP reads, bound by code (`for_each_member`
binds the member parameter per member server; the runtime passes the servers): a file never
writes one (`argument X is bound by code`). User and community files may not use the kind at all
(`mgmt_cmdlet queries are allowed only in shipped templates`).

Rows: the entry's kept properties, plus `server` for a `for_each_member` query. `describe`
names the ref only (NL-3). Collector code: no database; psrpcore only inside
`netmon.infra.psrp.client` / `clixml`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery
from netmon.infra.kinds.base import KindFieldError, ValidatedFields, join, known_keys, mapping
from netmon.infra.psrp import catalog

SOURCE = "psrp"
KEYS = ("ref", "args")
USER_REFUSAL = "mgmt_cmdlet queries are allowed only in shipped templates"
MEMBER_ROW_FIELD = "server"


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    if "ref" not in d:
        raise KindFieldError(path, "missing key: ref")
    ref = d["ref"]
    entry = catalog.CATALOG.get(ref) if isinstance(ref, str) else None
    if entry is None:
        raise KindFieldError(
            join(path, "ref"), f"invalid value: must be one of {', '.join(catalog.REFS)}"
        )
    args = mapping(d.get("args") or {}, join(path, "args"))
    for k in args:
        if k not in entry.params:
            raise KindFieldError(join(path, "args"), f"ref {ref} takes no argument {k}")
        raise KindFieldError(join(join(path, "args"), str(k)), f"argument {k} is bound by code")
    return ValidatedFields(
        fields={"ref": ref, "args": {}},
        row_fields=(*entry.properties, MEMBER_ROW_FIELD),
    )


def member_param(ref: str) -> str | None:
    """The entry's member parameter (None: `for_each_member` is not allowed for this ref)."""
    entry = catalog.CATALOG.get(ref)
    return entry.member_param if entry is not None else None


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.psrp import session as psrp_session

    return await psrp_session.run_query(session, q, ctx)


def session_factory() -> Any:
    from netmon.infra.psrp.session import PsrpSession

    return PsrpSession()


def installed() -> bool:
    from netmon.infra.psrp import client

    return client.installed()


def describe(fields: Mapping[str, Any]) -> str:
    ref = str(fields.get("ref") or "")
    entry = catalog.CATALOG.get(ref)
    return f"management cmdlet {ref} ({entry.cmdlet})" if entry else f"management cmdlet {ref}"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    entry = catalog.CATALOG.get(str(fields.get("ref") or ""))
    cmd = entry.cmdlet if entry else "the cmdlet"
    return {
        "en": f"The cmdlet account (psrp) needs {cmd} in its custom Exchange role (derived from "
        "View-Only Configuration and reduced to the approved Get-* cmdlets; see the Exchange "
        "read-access guide). Never a Set-, New-, Remove- or other changing cmdlet.",
        "he": f"חשבון הפקודות (psrp) צריך את {cmd} בתפקיד ה-Exchange המותאם שלו (נגזר מ-View-Only "
        "Configuration ומצומצם לפקודות Get-* המאושרות; ראו את מדריך הרשאות הקריאה של Exchange). "
        "לעולם לא פקודת Set-, New-, Remove- או פקודה משנה אחרת.",
    }


FIELD_INFO: tuple[dict[str, Any], ...] = (
    {
        "name": "ref",
        "type": "enum",
        "required": True,
        "help": {
            "en": "an approved management cmdlet (shipped templates only)",
            "he": "פקודת ניהול מאושרת (בתבניות מובנות בלבד)",
        },
    },
)
