"""[infra-S3] S3-03 what the six WinRM kinds share at run time (architecture § IT.8.4):
one WQL enumeration through the session's read-only client, the WS-Man error → query status
mapping, the row values (WMI answers are text), the F0 WMI deny-list applied to returned rows
(defence in depth) and the cell limit. Collector code: no database."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from netmon.infra import denylist
from netmon.infra.collector.interface import (
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    clip_cell,
    clip_message,
)
from netmon.infra.winrm import session as ws
from netmon.infra.winrm import wql, wsman

CIMV2 = "root/cimv2"
WMI_INVALID_QUERY = 0x80041017
_INT = re.compile(r"^-?(0|[1-9][0-9]{0,17})$")
_FLOAT = re.compile(r"^-?(0|[1-9][0-9]{0,17})\.[0-9]{1,17}$")


def value(v: Any) -> Any:
    """A WMI answer's text → bool (`true` / `false`), int / float (a plain decimal: no
    leading zero, so "007" stays text), else the text; lists element-wise; None stays."""
    if isinstance(v, list):
        return [value(x) for x in v]
    if not isinstance(v, str):
        return v
    if v in ("true", "false"):
        return v == "true"
    if _INT.match(v):
        return int(v)
    if _FLOAT.match(v):
        return float(v)
    return v


def result(q: ResolvedQuery, started: float, status: str, **kw: Any) -> QueryResult:
    if "message" in kw:
        kw["message"] = clip_message(kw["message"])
    return QueryResult(
        q.query_id,
        q.binding_id,
        status,  # type: ignore[arg-type]
        duration_ms=int((time.perf_counter() - started) * 1000),
        **kw,
    )


# A WMI *provider* refusing the caller: WS-Man's "The WMI provider returned an 'access denied'
# error" (ERROR_WSMAN_WMI_PROVIDER_ACCESS_DENIED, 0x80338105 — the value is from memory,
# unverified) carrying the provider's E_ACCESSDENIED (0x80070005). The failover-cluster provider
# answers so for MSCluster_Cluster to a `Grant-ClusterAccess -ReadOnly` account (owner's cluster,
# 2026-12-07; Get-CimInstance printed 0x80070005). WMI's own 0x80041003 (and WS-Man's
# 0x80338104, commit 7f668085) are mapped in `wsman.fault_of`.
PROVIDER_DENIED_CODES = frozenset({0x80338105, 0x80070005})
_PROVIDER_DENIED_RE = re.compile(r"returned an .access denied. error", re.IGNORECASE)


def status_of(err: wsman.WsmanError, session: Any) -> str:
    """A WS-Man error as a query status; an authentication failure also marks the session
    (the runtime's F0 back-off), as `rest_get` does with HTTP 401. A WMI provider's access
    denied is `denied` too (not a generic error)."""
    if err.status == "auth_failed":
        session.auth_failed = True
        return "denied"
    if err.status in ("denied", "not_present", "timeout"):
        return err.status
    if err.wmi_code in PROVIDER_DENIED_CODES or _PROVIDER_DENIED_RE.search(err.message or ""):
        return "denied"
    return "error"


def rows_out(
    raw: Iterable[Mapping[str, Any]], ctx: ExecCtx, keep: Callable[[dict[str, Any]], bool] | None
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in raw:
        row = denylist.filter_row({k: value(v) for k, v in r.items()}, (denylist.WMI,))
        if keep is not None and not keep(row):
            continue
        out.append({k: clip_cell(v, ctx.cell_max_chars) for k, v in row.items()})
    return out


async def client_of(session: Any, ctx: ExecCtx) -> Any:
    """The session's client under the installation's protections (`WinrmSession.ensure`)."""
    ensure = getattr(session, "ensure", None)
    if ensure is not None:
        return await ensure(ctx)
    client = getattr(session, "client", None)
    if client is None:
        raise wsman.WsmanError("error", "the WinRM session is not open")
    return client


async def enumerate_rows(
    session: Any,
    q: ResolvedQuery,
    ctx: ExecCtx,
    namespace: str,
    text: str,
    *,
    max_rows: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Raw rows of one WQL query (raises `wsman.WsmanError`)."""
    client = await client_of(session, ctx)
    lim = ws.limits(ctx, q.timeout_s)
    if max_rows is not None:
        lim = wsman.Limits(
            lim.max_envelope_bytes,
            lim.max_elements,
            lim.response_max_bytes,
            max(1, min(lim.max_rows, max_rows)),
            lim.timeout_s,
        )
    return await client.enumerate(namespace, text, lim)


async def run_select(
    session: Any,
    q: ResolvedQuery,
    ctx: ExecCtx,
    *,
    namespace: str,
    cls: str,
    properties: list[str],
    where: list[Mapping[str, Any]],
    keep: Callable[[dict[str, Any]], bool] | None = None,
    fallback_properties: list[str] | None = None,
) -> QueryResult:
    """One `SELECT` → a QueryResult. `fallback_properties`: tried once when the server
    refuses the query as invalid (a property an older version lacks, e.g. `DelayedAutoStart`
    on 2012 R2 — IT.8.13-6), the result saying so."""
    started = time.perf_counter()
    try:
        text = wql.select(cls, properties, where)
    except wql.WqlError as exc:
        return result(q, started, "error", message=str(exc))
    note = None
    try:
        raw, truncated = await enumerate_rows(session, q, ctx, namespace, text)
    except wsman.WsmanError as exc:
        if fallback_properties is None or exc.wmi_code != WMI_INVALID_QUERY:
            return result(q, started, status_of(exc, session), message=exc.message)
        missing = [p for p in properties if p not in fallback_properties]
        note = f"not on this version: {', '.join(missing)}"
        try:
            raw, truncated = await enumerate_rows(
                session, q, ctx, namespace, wql.select(cls, fallback_properties, where)
            )
        except wsman.WsmanError as exc2:
            return result(q, started, status_of(exc2, session), message=exc2.message)
    return result(
        q, started, "ok", rows=rows_out(raw, ctx, keep), truncated=truncated, message=note
    )
