"""[ש6 flows] Read-only assistant tools over the flow search (api.md § [3b] Tools, architecture
§ 14.4 / § 15.2.35): `flow_search`, `flow_requests_replies`, `flow_filter_check`.

- Gates: the assistant ON and a scope ON — the AWS scope (`cloud`) with `cloud_traffic`, the
  on-prem scope (`device`) with `flows` and the setting `flows_device_search_enabled` (read at
  question time into `GateInfo.settings`, and again at call time). `flow_requests_replies` is the
  AWS scope only (the on-prem conversation summaries keep no direction pairing: said plainly).
- The answers are the Flows page's own (the same functions as `/api/flows/*?filter=`,
  `/api/flows/cloud/rr`, `/api/flows/{cloud,device}/filter`): the filter language, the basis
  rule, the search limits (`cloud_traffic_*`) and the search guard (READ ONLY, local
  `cloud_traffic_search_timeout_ms`, the shared `cloud_traffic_search_concurrency` semaphore).
  Summary answers (no / a coarse filter) run inside the same guard here.
- Bounded summaries, never raw records: ≤ `assistant_flow_rows_max` items, ≤
  `assistant_flow_windows_max` windows per list, then the 16 KiB result cap ([1.10.0] the
  limits are settings: `netmon.assistant.flowlimits`, read at the start of each call; a list
  that was cut says so with its `*_total` and `truncated`).
- Explicit projections: never a bucket, prefix, log group, connection, access or credential
  field (the source NAME only). Names that come from AWS Name tags, device names, DNS and
  interface names are marked untrusted."""

from __future__ import annotations

import functools
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import Field

from netmon.assistant import flowlimits
from netmon.assistant.tools import (
    Args,
    GateInfo,
    ToolCtx,
    ToolDef,
    ToolError,
    ToolOutput,
    cap,
    iso,
    register,
    require_device,
)
from netmon.aws.flowlogs.settings import LIMITS as _FLS_LIMITS

DEVICE_SETTING = "flows_device_search_enabled"
# [1.10.0] the row / window / list caps are settings (`flowlimits`); the `limit` argument's
# schema bound is the setting's code maximum; a larger `limit` than the setting is cut to it
ROWS_KEY = "assistant_flow_rows_max"
LIMIT_ARG_MAX = flowlimits.LIMITS[ROWS_KEY][1]
# the argument's own bound is the code maximum of `cloud_traffic_filter_max_chars`; the parser
# applies the setting itself (default 2000)
FILTER_ARG_MAX = _FLS_LIMITS["cloud_traffic_filter_max_chars"][2]
# the search guard's statement timeout ends this long before the tool's own timeout, so the
# database ends a long query (`search_timeout` naming the setting, slot released) first
GUARD_MARGIN_S = 1.0
LEGACY = ("account_id", "region", "vpc_id", "subnet_id", "eni_id", "source_id")
UNTRUSTED = ("name", "hostname", "label", "labels", "detail", "source_name", "src_name", "dst_name")
NO_RR_DEVICE = (
    "Requests vs replies exist for AWS VPC Flow Logs only (the AWS scope). On-prem flows "
    "(NetFlow / IPFIX / sFlow) are kept as per-minute conversation summaries without the client "
    "port, TCP flags, direction or accept / reject, so requests and replies cannot be paired."
)


# ---------------------------------------------------------------- gates
def cloud_on(g: GateInfo) -> bool:
    return g.on("cloud_traffic")


def device_on(g: GateInfo) -> bool:
    return g.on("flows") and bool(g.settings.get(DEVICE_SETTING))


def _gate_search(g: GateInfo) -> str | None:
    if not g.on("assistant"):
        return "feature_off:assistant"
    if cloud_on(g) or device_on(g):
        return None
    if g.on("flows"):
        return f"setting_off:{DEVICE_SETTING}"
    return "feature_off:cloud_traffic"


def _gate_rr(g: GateInfo) -> str | None:
    if not g.on("assistant"):
        return "feature_off:assistant"
    return None if cloud_on(g) else "feature_off:cloud_traffic"


def _scope_choices(g: GateInfo) -> dict[str, list[str]]:
    """[1.10.0 real-AWS fix] Only the scopes whose switch is ON are offered: with the on-prem
    search OFF the model no longer calls `scope = device` into a `feature_disabled` step. The
    call-time check (`_require_scope`) stays."""
    return {"scope": [x for x, on in (("cloud", cloud_on(g)), ("device", device_on(g))) if on]}


async def _require_scope(ctx: ToolCtx, scope: str) -> None:
    """The scope's own switch, at call time as well (a tool may be offered for the other one)."""
    if scope == "cloud":
        if not cloud_on(ctx.gate):
            raise ToolError("feature_disabled", "the AWS flow-log search is off (cloud_traffic)")
        return
    from netmon.flows import search as dsearch

    if not ctx.gate.on("flows"):
        raise ToolError("feature_disabled", "flows are off (flows)")
    if not device_on(ctx.gate) or not await dsearch.enabled(ctx.session):
        raise ToolError(
            "feature_disabled", f"the search for on-prem flows is off ({DEVICE_SETTING})"
        )


# ---------------------------------------------------------------- the time budget
def budgeted(handler: Any) -> Any:
    """Run `handler` with the search guard's deadline at the tool's deadline minus
    `GUARD_MARGIN_S` (each guard: statement timeout = min(cloud_traffic_search_timeout_ms, the time
    left)). The page path never sets it."""

    @functools.wraps(handler)
    async def run(ctx: ToolCtx, a: Any) -> ToolOutput:
        from netmon.aws.flowlogs import search

        if ctx.deadline is None:
            return await handler(ctx, a)
        token = search.DEADLINE.set(ctx.deadline - GUARD_MARGIN_S)
        try:
            return await handler(ctx, a)
        finally:
            search.DEADLINE.reset(token)

    return run


# ---------------------------------------------------------------- errors
def _tool_error(exc: Any) -> ToolError:
    """An ApiError of the search functions -> the tool's error (codes of tools.ERRORS)."""
    code = getattr(exc, "code", "internal")
    msg = str(getattr(exc, "message", "") or exc)
    details = getattr(exc, "details", None) or []
    if code in ("search_timeout", "search_busy"):
        # the guard: a cancelled statement or no free slot; the detail names the setting (and
        # the assistant's limit when that was the shorter one)
        ms = details[0].get("timeout_ms") if details and isinstance(details[0], dict) else None
        extra = f" (timeout_ms {ms}, at most the assistant tool's time left)" if ms else ""
        return ToolError("timeout", f"{code}: {msg}{extra}")
    if code == "filter_invalid":
        first = details[0] if details and isinstance(details[0], dict) else {}
        where = f" at [{first.get('start')}, {first.get('end')})" if first else ""
        return ToolError(
            "invalid_arguments",
            f"filter: {msg}{where}; flow_filter_check explains the expression",
        )
    if code == "validation_error":
        first = details[0] if details and isinstance(details[0], dict) else {}
        loc = (first.get("loc") or ["", ""])[-1]
        return ToolError("invalid_arguments", f"{loc}: {msg}" if loc else msg)
    if code == "feature_disabled":
        return ToolError("feature_disabled", msg)
    if code == "not_found":
        return ToolError("not_found", msg)
    return ToolError("internal", code)


def _range(ctx: ToolCtx, since: str | None, until: str | None, conv: bool) -> Any:
    from netmon.flows import query as fq

    try:
        return fq.make_range(ctx.now, since, until, fq.CONV_MAX if conv else fq.RANGE_MAX)
    except fq.QueryError as exc:
        code = "range_too_large" if "limited" in exc.msg else "invalid_arguments"
        raise ToolError(code, f"{exc.loc}: {exc.msg}") from None


def _exact_range(ctx: ToolCtx, since: str | None, until: str | None) -> tuple[datetime, datetime]:
    """since / until as given (default: the last hour), ≤ 31 days (the flow pages' range)."""
    from netmon.flows import query as fq

    try:
        u = fq.parse_time(until, "until") or ctx.now
        s = fq.parse_time(since, "since") or (u - fq.DEFAULT_RANGE)
    except fq.QueryError as exc:
        raise ToolError("invalid_arguments", f"{exc.loc}: {exc.msg}") from None
    if s >= u:
        raise ToolError("invalid_arguments", "since: must be before until")
    if u - s > fq.RANGE_MAX:
        raise ToolError("range_too_large", "since: the range is limited to 31 days")
    return s, u


def _services(ctx: ToolCtx) -> Any:
    from netmon.assistant.tools_flows import _services as svc

    return svc(ctx)


# ---------------------------------------------------------------- projections
def _num(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _talker(i: dict[str, Any]) -> dict[str, Any]:
    out = {
        "ip": i.get("ip"),
        "label": cap(i.get("label")),
        "hostname": cap(i.get("hostname")),
        "name": cap(i.get("name")),
        "group_kind": i.get("group_kind"),
        "eni_id": i.get("eni_id"),
        "subnet_id": i.get("subnet_id"),
        "vpc_id": i.get("vpc_id"),
        "bytes": _num(i.get("bytes")),
        "packets": _num(i.get("packets")),
        "flows": _num(i.get("flows")),
        "share": i.get("share"),
    }
    if i.get("device_id"):
        out["device_ref"] = f"device/{int(i['device_id'])}"
    return {k: v for k, v in out.items() if v is not None}


def _application(i: dict[str, Any]) -> dict[str, Any]:
    out = {
        "key": i.get("key"),
        "label": cap(i.get("label")),
        "app": cap(i.get("app")),
        "protocol": i.get("protocol"),
        "port": i.get("port"),
        "bytes": _num(i.get("bytes")),
        "packets": _num(i.get("packets")),
        "flows": _num(i.get("flows")),
        "share": i.get("share"),
    }
    return {k: v for k, v in out.items() if v is not None}


def _conversation(i: dict[str, Any]) -> dict[str, Any]:
    out = {
        "label": cap(i.get("label")),
        "src_ip": i.get("src_ip"),
        "src_hostname": cap(i.get("src_hostname")),
        "src_port": i.get("src_port"),
        "dst_ip": i.get("dst_ip"),
        "dst_hostname": cap(i.get("dst_hostname")),
        "dst_port": i.get("dst_port"),
        "protocol": i.get("protocol"),
        "service": cap(i.get("service")),
        "in_if": i.get("in_if"),
        "out_if": i.get("out_if"),
        "in_eni": i.get("in_eni") if isinstance(i.get("in_eni"), str) else None,
        "out_eni": i.get("out_eni") if isinstance(i.get("out_eni"), str) else None,
        "bytes": _num(i.get("bytes")),
        "packets": _num(i.get("packets")),
        "flows": _num(i.get("flows")),
        "share": i.get("share"),
    }
    return {k: v for k, v in out.items() if v is not None}


PROJECT = {"talkers": _talker, "applications": _application, "conversations": _conversation}


def _sources(raw: Any) -> list[dict[str, Any]]:
    """The searched sources: id and NAME only (never bucket, prefix, log group, connection).
    All of them (the caller cuts the list with `_cut`)."""
    out = []
    for s in raw or []:
        if isinstance(s, dict):
            out.append(
                {
                    "id": s.get("id"),
                    "name": cap(s.get("name")),
                    "records_from": s.get("records_from"),
                }
            )
    return out


def _ts(v: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")) if v else None
    except ValueError:
        return None


async def _first_record(session: Any) -> datetime | None:
    """[1.10 NET-250] The start of the earliest record actually stored (any source, status rows
    included: a NODATA window is covered time too). One probe of the time index
    (`ix_cloud_traffic_records_time`); None when there is none, or when the read fails (the caller
    then keeps the sources' `records_from`)."""
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    from netmon.aws.flowlogs import rawstore

    try:
        async with session.begin_nested():
            v = (
                await session.execute(text(f"SELECT min(start_ts) FROM {rawstore.TABLE}"))  # noqa: S608
            ).scalar()
    except SQLAlchemyError:
        return None
    return v if isinstance(v, datetime) else None


async def _coverage(session: Any, out: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """`coverage` (the page's records boundary) and, when the range asked for is not fully
    covered, a note telling the model to say how far back the records go ([1.10.0] real-AWS
    test: "who talked with port 3343" did not say it). Covered less: the range starts before
    the retention boundary (`clipped`), or before the first records a source stored (its
    `records_from`). [1.10 NET-250] `records_from` is when the first batch was STORED (ingest
    time); the records of a first catch-up start earlier (AWS delivers minutes late: stored at
    01:27, records from 01:07), so the time said is the start of the earliest record actually
    stored, and there is no note when one starts at the range's start or before."""
    cov: dict[str, Any] = {
        "records_since": out.get("records_since"),
        "clipped": bool(out.get("clipped")),
        "retention_h": out.get("retention_h"),
    }
    if cov["clipped"]:
        return cov, (
            f"The records reach back only to {cov['records_since']} (record retention "
            f"{cov['retention_h']} h); the range asked for starts at {out.get('since')}. Say in "
            "the answer how far back the records go."
        )
    since = _ts(out.get("since"))
    firsts = [
        t
        for x in out.get("sources") or []
        if isinstance(x, dict) and (t := _ts(x.get("records_from"))) is not None
    ]
    if since is None or not firsts or min(firsts) <= since:
        return cov, None
    first = min(firsts)
    stored = await _first_record(session)
    if stored is not None:
        if stored <= since:
            return cov, None
        first = stored
    return cov, (
        f"Records have been stored only since {iso(first)}; the range asked for starts "
        f"at {out.get('since')}, so earlier traffic may be missing. Say so in the answer."
    )


def _degraded(raw: Any) -> list[dict[str, Any]]:
    out = []
    for d in raw or []:
        if isinstance(d, dict):
            out.append(
                {
                    "source_name": cap(d.get("source_name")),
                    "code": d.get("code"),
                    "count": d.get("count"),
                    "since": d.get("since"),
                }
            )
    return out


def _cut(data: dict[str, Any], key: str, items: list[Any], mx: int) -> bool:
    """`data[key]` = the first `mx` items and `data[key + "_total"]` = how many there were;
    True when the list was cut (never silently: the total says it)."""
    data[key] = items[:mx]
    data[f"{key}_total"] = len(items)
    return len(items) > mx


async def _limits(ctx: ToolCtx) -> dict[str, int]:
    """[1.10.0] The tool limits (settings, read at the start of each call)."""
    return await flowlimits.load(ctx.session)


def _filter_brief(info: Any) -> dict[str, Any] | None:
    if not isinstance(info, dict):
        return None
    rr = info.get("rr") or {}
    return {
        "normalized": info.get("normalized"),
        "empty": bool(info.get("empty")),
        "coarse": info.get("coarse") is not None,
        "requests_replies": bool(rr.get("eligible")),
    }


# ---------------------------------------------------------------- flow_search
class FlowSearchArgs(Args):
    scope: Literal["cloud", "device"]
    filter: str = Field(default="", max_length=FILTER_ARG_MAX)
    view: Literal["talkers", "applications", "conversations"] = "talkers"
    since: str | None = Field(default=None, max_length=40)
    until: str | None = Field(default=None, max_length=40)
    side: Literal["src", "dst", "both"] = "both"
    group: Literal["ip", "cidr", "eni", "subnet", "vpc"] = "ip"
    action: Literal["accept", "reject", "all"] | None = None
    device_id: int | None = Field(default=None, ge=1)
    # 1..the code maximum here; above the setting `assistant_flow_rows_max` the call cuts it to
    # the setting and marks the answer `truncated`
    limit: int = Field(default=10, ge=1, le=LIMIT_ARG_MAX)


async def _cloud_search(ctx: ToolCtx, a: FlowSearchArgs) -> tuple[dict[str, Any], str]:
    from netmon.aws.flowlogs import api_flows, search
    from netmon.aws.flowlogs import settings as fls

    if a.device_id is not None:
        raise ToolError("invalid_arguments", "device_id: the device scope only")
    if a.group != "ip" and a.view != "talkers":
        raise ToolError("invalid_arguments", "group: talkers only")
    rt, session = ctx.rt, ctx.session
    f: dict[str, Any] = {k: None for k in LEGACY}
    f["action"] = a.action
    services = _services(ctx)
    b = await api_flows._basis(rt, session, f, a.filter)  # noqa: SLF001
    if b is not None and b.records:
        # any other filter: the records inside the retention (the guard is inside each call)
        w = api_flows._window(rt, b, a.since, a.until)  # noqa: SLF001
        act = api_flows._act(f, "accept")  # noqa: SLF001
        if a.view == "talkers":
            out = await search.talkers(
                rt, session, b.cfg, b.res, w, action=act, side=a.side, limit=a.limit,
                group=a.group, direction=None,
            )  # fmt: skip
        elif a.view == "applications":
            out = await search.applications(
                rt, session, b.cfg, b.res, w, action=act, limit=a.limit, services=services,
                direction=None,
            )  # fmt: skip
        else:
            out = await search.conversations(
                rt, session, b.cfg, b.res, w, action=act, limit=a.limit, services=services,
                direction=None,
            )  # fmt: skip
        return out, "records"
    # no / a coarse filter: the summaries, inside the same guard (read-only, timeout, slots)
    cfg = b.cfg if b is not None else await fls.load(session)
    ff = b.f if b is not None and b.f is not None else f
    async with search.guard(rt, cfg) as s:
        if a.view == "talkers":
            out = await api_flows.talkers(
                rt, s, ff, None, None, None, a.since, a.until, a.limit, a.side, a.group
            )
        elif a.view == "applications":
            out = await api_flows.applications(
                rt, s, ff, None, None, None, a.since, a.until, a.limit, services
            )
        else:
            out = await api_flows.conversations(
                rt, s, ff, None, None, None, a.since, a.until, a.limit, services
            )
    return api_flows._with_info(out, b), "summaries"  # noqa: SLF001


async def _device_search(ctx: ToolCtx, a: FlowSearchArgs) -> tuple[dict[str, Any], str]:
    from netmon.aws.flowlogs import filterresolve as fr
    from netmon.aws.flowlogs import search
    from netmon.aws.flowlogs import settings as fls
    from netmon.flows import query
    from netmon.flows import search as dsearch

    if a.action is not None:
        raise ToolError("invalid_arguments", "action: the AWS scope only (on-prem flows keep none)")
    if a.group != "ip":
        raise ToolError("invalid_arguments", "group: the AWS scope only")
    rt, session = ctx.rt, ctx.session
    if a.device_id is not None:
        await require_device(session, a.device_id)
    conv = a.view == "conversations"
    rng = _range(ctx, a.since, a.until, conv=conv)
    if conv:
        rng.source = "minute"
    cfg = await fls.load(session)
    services = _services(ctx)
    res = None
    exporter_id = None
    if not search.is_empty(a.filter):
        res = await dsearch.check(session, a.filter, cfg)
        co = fr.coarse(res.ast, res.grammar)
        if co and a.device_id is None:
            exporter_id = co["exporter_id"]
        else:
            ids = await query.exporter_ids(session, None, a.device_id)
            w = dsearch.window(rt, cfg, rng.since, rng.until)
            if a.view == "talkers":
                out = await dsearch.talkers(
                    rt, session, cfg, res, w, ids, side=a.side, limit=a.limit
                )
            elif a.view == "applications":
                out = await dsearch.applications(
                    rt, cfg, res, w, ids, limit=a.limit, services=services
                )
            else:
                out = await dsearch.conversations(
                    rt, session, cfg, res, w, ids, limit=a.limit, services=services
                )
            return out, "conversations"
    mode = getattr(rt, "flows_rollup", None)
    async with search.guard(rt, cfg) as s:
        ids = await query.exporter_ids(s, exporter_id, a.device_id)
        if a.view == "talkers":
            out = await query.top_talkers(
                s, rng, ids, mode=mode, now=ctx.now, side=a.side, limit=a.limit
            )
        elif a.view == "applications":
            out = await query.top_applications(
                s, rng, ids, mode=mode, now=ctx.now, limit=a.limit, services=services
            )
        else:
            out = await query.top_conversations(s, rng, ids, limit=a.limit, services=services)
    if res is not None:
        out["filter"] = dsearch.info(res)
    return out, "summaries"


async def flow_search(ctx: ToolCtx, a: FlowSearchArgs) -> ToolOutput:
    from netmon.api.errors import ApiError

    lim = await _limits(ctx)
    # a `limit` above the setting is cut to it and the answer is marked `truncated`
    asked = a.limit
    capped = asked > lim[ROWS_KEY]
    if capped:
        a = a.model_copy(update={"limit": lim[ROWS_KEY]})
    await _require_scope(ctx, a.scope)
    try:
        if a.scope == "cloud":
            out, basis = await _cloud_search(ctx, a)
        else:
            out, basis = await _device_search(ctx, a)
    except ApiError as exc:
        raise _tool_error(exc) from None
    proj = PROJECT[a.view]
    items = [proj(i) for i in (out.get("items") or [])[: a.limit] if isinstance(i, dict)]
    total = _num(out.get("total_bytes"))
    data: dict[str, Any] = {
        "scope": a.scope,
        "view": a.view,
        "since": out.get("since"),
        "until": out.get("until"),
        "basis": basis,
        "total_bytes": total,
        "shown_bytes": sum(i.get("bytes", 0) for i in items),
        "other_bytes": _num(out.get("other_bytes")),
        "filter": _filter_brief(out.get("filter")),
        "items": items,
    }
    notes = []
    if "records_since" in out:
        data["coverage"], cov_note = await _coverage(ctx.session, out)
        if cov_note:
            notes.append(cov_note)
        if "unsearched_bytes" in out:  # device scope: the "other" rows no filter can reach
            data["coverage"]["unsearched_bytes"] = _num(out.get("unsearched_bytes"))
            data["coverage"]["top_conversations"] = out.get("top_conversations")
    cut = capped
    if a.scope == "cloud":
        mx = lim[ROWS_KEY]
        cut |= _cut(data, "sources", _sources(out.get("sources")), mx)
        data["names"] = out.get("names")
        cut |= _cut(data, "degraded", _degraded(out.get("degraded")), mx)
    if capped:
        data["limit"] = {"asked": asked, "used": a.limit, "setting": ROWS_KEY}
        notes.append(f"At most {a.limit} rows (setting {ROWS_KEY}); {asked} were asked.")
    if a.scope == "device":
        notes.append("On-prem flows have no requests-vs-replies view and no accept / reject.")
    return ToolOutput(data, len(items), truncated=cut, note=" ".join(notes) or None)


# ---------------------------------------------------------------- flow_requests_replies
class FlowRrArgs(Args):
    filter: str = Field(min_length=1, max_length=FILTER_ARG_MAX)
    scope: Literal["cloud", "device"] = "cloud"
    since: str | None = Field(default=None, max_length=40)
    until: str | None = Field(default=None, max_length=40)
    bucket_s: int | None = Field(default=None, ge=60, le=86_400)
    orientation: Literal["auto", "in", "out"] = "auto"


def _text(orientation: str, req: int, ans: int, pct: int) -> tuple[str, str]:
    """`ans` = the ANSWERED packets (Σ min(req_K, rep_K)), the numerator of `pct`: a reply
    surplus of one conversation never reads as answers to another's requests."""
    if orientation == "out":
        return f"sent {req}, answered {ans} ({pct}%)", f"נשלחו {req}, נענו {ans} ({pct}%)"
    return f"received {req}, answered {ans} ({pct}%)", f"התקבלו {req}, נענו {ans} ({pct}%)"


def _runs(points: list[dict[str, Any]], bucket_s: int, key: Any) -> list[list[dict[str, Any]]]:
    """Consecutive buckets with the same non-None key -> runs."""
    runs: list[list[dict[str, Any]]] = []
    prev_t: datetime | None = None
    prev_k: Any = None
    for p in points:
        k = key(p)
        t = datetime.fromisoformat(str(p["t"]).replace("Z", "+00:00"))
        if k is None:
            prev_t, prev_k = t, None
            continue
        adjacent = prev_t is not None and t - prev_t == timedelta(seconds=bucket_s)
        if runs and adjacent and prev_k == k:
            runs[-1].append(p)
        else:
            runs.append([p])
        prev_t, prev_k = t, k
    return runs


def _missing_key(p: dict[str, Any]) -> Any:
    return p.get("missing") if p.get("state") == "missing" else None


def _end(p: dict[str, Any], bucket_s: int) -> str | None:
    t = datetime.fromisoformat(str(p["t"]).replace("Z", "+00:00"))
    return iso(t + timedelta(seconds=bucket_s))


async def flow_requests_replies(ctx: ToolCtx, a: FlowRrArgs) -> ToolOutput:
    from netmon.api.errors import ApiError
    from netmon.aws.flowlogs import rr

    if a.scope == "device":
        raise ToolError("invalid_arguments", NO_RR_DEVICE)
    lim = await _limits(ctx)
    await _require_scope(ctx, "cloud")
    since, until = _exact_range(ctx, a.since, a.until)
    try:
        out = await rr.series(
            ctx.rt,
            ctx.session,
            filter_=a.filter,
            since=iso(since),
            until=iso(until),
            bucket_s=a.bucket_s,
            orientation=a.orientation,
        )
    except ApiError as exc:
        if exc.code == "validation_error" and "narrow the filter" in exc.message:
            raise ToolError(
                "invalid_arguments",
                "filter: requests vs replies need one port (port = 3343) or one conversation "
                "(two single addresses, or an address and one instance / ENI); "
                "flow_filter_check tells whether a filter qualifies",
            ) from None
        raise _tool_error(exc) from None
    bs = int(out["bucket_s"])
    orient = str(out.get("orientation") or "in")
    points = [p for p in out.get("points") or [] if isinstance(p, dict)]
    counted = [p for p in points if p.get("state") != "pending"]
    req = sum(_num(p.get("req_packets")) for p in counted)
    rep = sum(_num(p.get("rep_packets")) for p in counted)
    ans = sum(_num(p.get("answered_packets")) for p in counted)
    pct = (ans * 100) // req if req else None
    reds = []
    for s in out.get("spans") or []:
        sr, sp, sa = _num(s.get("req_packets")), _num(s.get("rep_packets")), _num(s.get("pct"))
        en, he = _text(orient, sr, _num(s.get("answered_packets")), sa)
        reds.append(
            {
                "start": s.get("start"),
                "end": s.get("end"),
                "received": sr,
                "replied": sp,
                "answered": _num(s.get("answered_packets")),
                "pct": sa,
                "text_en": en,
                "text_he": he,
            }
        )
    missing = [
        {"start": r[0]["t"], "end": _end(r[-1], bs), "kind": r[0].get("missing")}
        for r in _runs(points, bs, _missing_key)
    ]
    syn_windows: list[dict[str, Any]] = []
    syn_total = None
    if out.get("tcp_flags"):
        syn_total = {
            "syn": sum(_num(p.get("syn")) for p in counted),
            "syn_ack": sum(_num(p.get("syn_ack")) for p in counted),
            "syn_unanswered": sum(_num(p.get("syn_unanswered")) for p in counted),
        }
        for r in _runs(counted, bs, lambda p: True if _num(p.get("syn_unanswered")) else None):
            syn_windows.append(
                {
                    "start": r[0]["t"],
                    "end": _end(r[-1], bs),
                    "syn": sum(_num(p.get("syn")) for p in r),
                    "syn_ack": sum(_num(p.get("syn_ack")) for p in r),
                    "syn_unanswered": sum(_num(p.get("syn_unanswered")) for p in r),
                }
            )
    states: dict[str, int] = {}
    for p in points:
        st = str(p.get("state"))
        states[st] = states.get(st, 0) + 1
    finfo = out.get("filter") or {}
    rr_info = finfo.get("rr") or {}
    coverage, cov_note = await _coverage(ctx.session, out)
    data: dict[str, Any] = {
        "since": out.get("since"),
        "until": out.get("until"),
        "coverage": coverage,
        "filter": {"normalized": finfo.get("normalized"), "kind": rr_info.get("kind")},
        "bucket_s": bs,
        "window_s": out.get("window_s"),
        "unit": "packets",
        "orientation": orient,
        "orientation_source": out.get("orientation_source"),
        "service": out.get("service"),
        "threshold_pct": out.get("threshold_pct"),
        "min_requests": out.get("min_requests"),
        "totals": {"received": req, "replied": rep, "answered": ans, "pct": pct},
        "buckets": states,
        "tcp_flags": bool(out.get("tcp_flags")),
        "syn": syn_total,
        "pending_from": out.get("pending_from"),
        "names": out.get("names"),
    }
    wmx, rmx = lim["assistant_flow_windows_max"], lim[ROWS_KEY]
    truncated = _cut(data, "red_windows", reds, wmx)
    truncated |= _cut(data, "missing_windows", missing, wmx)
    truncated |= _cut(data, "syn_unanswered_windows", syn_windows, wmx)
    truncated |= _cut(data, "sources", _sources(out.get("sources")), rmx)
    truncated |= _cut(data, "degraded", _degraded(out.get("degraded")), rmx)
    note = (
        "Missing windows (NODATA / SKIPDATA) are missing data, not zero traffic and never red; "
        "pending buckets wait for AWS to deliver both directions."
    )
    if cov_note:
        note = f"{note} {cov_note}"
    return ToolOutput(data, len(reds), truncated=truncated, note=note)


# ---------------------------------------------------------------- flow_filter_check
class FlowFilterArgs(Args):
    scope: Literal["cloud", "device"]
    filter: str = Field(max_length=FILTER_ARG_MAX)


def _candidate(c: Any) -> dict[str, Any]:
    c = c if isinstance(c, dict) else {}
    return {
        "kind": c.get("kind"),
        "id": c.get("id"),
        "name": cap(c.get("name")),
        "detail": cap(c.get("detail")),
        "account_id": c.get("account_id"),
        "region": c.get("region"),
        "vpc_id": c.get("vpc_id"),
        "subnet_id": c.get("subnet_id"),
    }


def _pointer(expr: str, start: int, end: int) -> str:
    """The expression and a caret line under [start, end) (code points)."""
    line = expr.replace("\n", " ").replace("\t", " ")
    start = max(0, min(start, len(line)))
    width = max(1, min(end, len(line) + 1) - start)
    return f"{line}\n{' ' * start}{'^' * width}"


def _rr_explain(rr: dict[str, Any], scope: str) -> str:
    if scope == "device" or rr.get("reason") == "scope":
        return NO_RR_DEVICE
    if rr.get("eligible"):
        if rr.get("kind") == "port":
            return f"Requests vs replies are available for port {rr.get('port')}."
        return "Requests vs replies are available for this conversation."
    return (
        "Requests vs replies need one port (e.g. port = 3343) or one conversation (two single "
        "addresses, or an address and one instance / ENI)."
    )


async def flow_filter_check(ctx: ToolCtx, a: FlowFilterArgs) -> ToolOutput:
    from netmon.api.errors import ApiError
    from netmon.aws.flowlogs import settings as fls
    from netmon.flows import search as dsearch

    lim = await _limits(ctx)
    emx, cmx = lim["assistant_flow_filter_errors_max"], lim["assistant_flow_candidates_max"]
    imx, rmx = lim["assistant_flow_resolved_items_max"], lim[ROWS_KEY]
    await _require_scope(ctx, a.scope)
    cfg = await fls.load(ctx.session)
    try:
        if a.scope == "cloud":
            info = await _cloud_info(ctx, a.filter, cfg)
        else:
            info = dsearch.info(await dsearch.check(ctx.session, a.filter, cfg))
    except ApiError as exc:
        if exc.code != "filter_invalid":
            raise _tool_error(exc) from None
        errors = []
        details = [e for e in (exc.details or []) if isinstance(e, dict)]
        # the filter search may have cut its own list (`cloud_traffic_filter_errors_max`): its
        # `details_total` is the real count
        errors_total = max(len(details), _num(getattr(exc, "extra", {}).get("details_total")))
        cut = errors_total > emx
        for e in details[:emx]:
            start, end = _num(e.get("start")), _num(e.get("end"))
            cands = e.get("candidates") or None
            # the search may have cut the candidates already (`candidates_total` then)
            ctotal = max(len(cands or []), _num(e.get("candidates_total")))
            cut |= ctotal > min(len(cands or []), cmx)
            errors.append(
                {
                    "code": e.get("code"),
                    "message": cap(e.get("message"), 300),
                    "start": start,
                    "end": end,
                    "at": cap(a.filter[start:end], 100),
                    "field": e.get("field"),
                    "expected": (e.get("expected") or None),
                    "suggestion": cap(e.get("suggestion")),
                    "candidates": [_candidate(c) for c in cands[:cmx]] if cands else None,
                    "candidates_total": ctotal,
                    "hint": e.get("hint"),
                    "setting": e.get("setting"),
                }
            )
        first = errors[0] if errors else {"start": 0, "end": 0}
        data = {
            "scope": a.scope,
            "valid": False,
            "expr": cap(a.filter, 2000),
            "pointer": _pointer(cap(a.filter, 2000), first["start"], first["end"]),
            "errors": errors,
            "errors_total": errors_total,
        }
        return ToolOutput(data, len(errors), truncated=cut)
    coarse = info.get("coarse")
    rr = dict(info.get("rr") or {})
    cut = False
    terms = []
    for t in info.get("conjuncts") or []:
        if not isinstance(t, dict):
            continue
        values, labels = list(t.get("values") or []), list(t.get("labels") or [])
        cut |= max(len(values), len(labels)) > imx
        terms.append(
            {
                "field": t.get("field"),
                "op": t.get("op"),
                "negated": bool(t.get("negated")),
                "values": [cap(v, 100) for v in values[:imx]],
                "values_total": len(values),
                "labels": [cap(v, 100) for v in labels[:imx]],
                "labels_total": len(labels),
                "start": t.get("start"),
                "end": t.get("end"),
            }
        )
    resolved = []
    for r in info.get("resolved") or []:
        if not isinstance(r, dict):
            continue
        ids = list(r.get("ids") or [])
        cut |= len(ids) > imx
        resolved.append(
            {
                "field": r.get("field"),
                "value": cap(r.get("value"), 100),
                "ids": ids[:imx],
                "ids_total": len(ids),
                "label": cap(r.get("label")),
            }
        )
    warnings = [
        {
            "code": w.get("code"),
            "field": w.get("field"),
            "start": w.get("start"),
            "end": w.get("end"),
            "message": cap(w.get("message"), 300),
        }
        for w in (info.get("warnings") or [])
        if isinstance(w, dict)
    ]
    if info.get("empty") or coarse is not None:
        basis = "summaries"
    else:
        basis = "records" if a.scope == "cloud" else "conversations"
    data = {
        "scope": a.scope,
        "valid": True,
        "expr": cap(info.get("expr"), 2000),
        "normalized": cap(info.get("normalized"), 2000),
        "empty": bool(info.get("empty")),
        "basis": basis,
        "coarse": coarse,
        "requests_replies": {
            "eligible": bool(rr.get("eligible")) and a.scope == "cloud",
            "kind": rr.get("kind"),
            "port": rr.get("port"),
            "protocol": rr.get("protocol"),
            "reason": rr.get("reason"),
            "explain": _rr_explain(rr, a.scope),
        },
    }
    cut |= _cut(data, "terms", terms, rmx)
    cut |= _cut(data, "resolved", resolved, rmx)
    cut |= _cut(data, "warnings", warnings, rmx)
    return ToolOutput(data, len(data["terms"]), truncated=cut)


async def _cloud_info(ctx: ToolCtx, text_: str, cfg: dict[str, Any]) -> dict[str, Any]:
    from netmon.aws.flowlogs import filterresolve as fr
    from netmon.aws.flowlogs import search

    return fr.info(await search.check(ctx.rt, ctx.session, text_, cfg))


# ---------------------------------------------------------------- registration
register(
    ToolDef(
        "flow_search",
        "Search flows with the Flows page's filter language (read-only; a bounded summary, never "
        "raw records): top talkers, applications or conversations plus totals for `filter` in a "
        "scope — `cloud` (AWS VPC Flow Logs) or `device` (on-prem NetFlow / IPFIX / sFlow). "
        "Default range the last hour (conversations ≤ 24 h, else ≤ 31 days); records exist only "
        "inside the retention (`coverage`): when `coverage.clipped` is true or the result's note "
        "says the records reach back less far, say in the answer how far back the records go. "
        "Filter examples: `port = 3343 AND instance = web-1`, "
        "`dst_port IN (22, 3389) AND action = reject`, `exporter = core-sw AND out_if = Gi0/3`. "
        "On an invalid filter use flow_filter_check.",
        FlowSearchArgs,
        budgeted(flow_search),
        gate=_gate_search,
        untrusted=UNTRUSTED + ("src_hostname", "dst_hostname"),
        source_key="flows",
        arg_choices=_scope_choices,
    )
)
register(
    ToolDef(
        "flow_requests_replies",
        "Requests vs replies of ONE port or ONE conversation in AWS VPC Flow Logs (the 3343 "
        'case; read-only): the red windows ("received N, answered A (x%)" in packets), the '
        "missing-data windows (NODATA / SKIPDATA: missing, never zero traffic) and SYN without "
        "SYN-ACK when the records carry TCP flags. Cloud scope only; on-prem flows have none. "
        "Default range the last hour; when `coverage.clipped` is true or the result's note says "
        "the records reach back less far, say in the answer how far back the records go.",
        FlowRrArgs,
        budgeted(flow_requests_replies),
        gate=_gate_rr,
        untrusted=UNTRUSTED,
        source_key="flows",
        arg_choices=_scope_choices,
    )
)
register(
    ToolDef(
        "flow_filter_check",
        "Validate and explain a flow filter expression (read-only, no flow query) in a scope "
        "(`cloud` or `device`): the error with its position [start, end) and a caret pointer, "
        "ambiguous names with their candidates, the resolved names, whether the summaries or the "
        "records answer it, and whether requests vs replies are available for it.",
        FlowFilterArgs,
        budgeted(flow_filter_check),
        gate=_gate_search,
        untrusted=UNTRUSTED,
        source_key="flows",
        arg_choices=_scope_choices,
    )
)
