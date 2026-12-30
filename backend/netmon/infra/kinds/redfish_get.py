"""[1.11 stage E] Kind `redfish_get` (R1; source `redfish`; docs/design-1.11.md §13.2).

Fields: `resource` — one of `netmon.infra.redfish.resources.RESOURCES`. The collector walks the
DMTF standard links from `/redfish/v1` with HTTP GET only (`netmon.infra.redfish.client`); the
rows are the resource's (`resources.ROW_FIELDS`). A resource the BMC does not have reads
`not_present`; a 401 / 403 `denied`."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import (
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    clip_cell,
    clip_message,
)
from netmon.infra.kinds.base import KindFieldError, ValidatedFields, join, known_keys, mapping
from netmon.infra.redfish import resources

KEYS = ("resource",)
SOURCE = "redfish"


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    r = d.get("resource")
    if r is None:
        raise KindFieldError(path, "missing key: resource")
    if not isinstance(r, str) or r not in resources.RESOURCES:
        raise KindFieldError(
            join(path, "resource"),
            f"invalid value: {r} (one of {', '.join(resources.RESOURCES)})",
        )
    return ValidatedFields(fields={"resource": r}, row_fields=resources.ROW_FIELDS[r])


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.redfish.client import RedfishError

    t0 = time.monotonic()
    walk = resources.Walk(session.get, ctx.redfish_max_members)
    try:
        rows = await resources.READERS[str(q.fields["resource"])](walk)
    except RedfishError as exc:
        return QueryResult(
            q.query_id,
            q.binding_id,
            exc.status,  # type: ignore[arg-type]
            message=clip_message(str(exc)),
            duration_ms=int((time.monotonic() - t0) * 1000),
        )
    truncated = len(rows) > ctx.query_max_rows
    rows = [
        {k: clip_cell(v, ctx.cell_max_chars) for k, v in r.items()}
        for r in rows[: ctx.query_max_rows]
    ]
    return QueryResult(
        q.query_id,
        q.binding_id,
        "ok",
        rows=rows,  # type: ignore[arg-type]
        truncated=truncated,
        skipped=walk.skipped,
        duration_ms=int((time.monotonic() - t0) * 1000),
    )


def describe(fields: Mapping[str, Any]) -> str:
    return f"Redfish GET {fields.get('resource')} (DMTF standard resources)"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    return {
        "en": "A BMC account with the Redfish role ReadOnly (Login only; no ConfigureComponents, "
        "ConfigureManager or ConfigureUsers) reads every resource of this template.",
        "he": "חשבון BMC עם תפקיד Redfish ReadOnly (Login בלבד; בלי ConfigureComponents, "
        "ConfigureManager או ConfigureUsers) קורא את כל המשאבים של התבנית.",
    }


def session_factory() -> Any:
    from netmon.infra.redfish.client import RedfishSession

    return RedfishSession()


FIELD_INFO: tuple[dict[str, Any], ...] = (
    {
        "name": "resource",
        "type": "string",
        "required": True,
        "help": {
            "en": "a DMTF Redfish resource: " + ", ".join(resources.RESOURCES),
            "he": "משאב Redfish של DMTF: " + ", ".join(resources.RESOURCES),
        },
    },
)
