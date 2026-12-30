"""[1.10.0] part 2: the `scope=cloud` handlers of `/api/flows/*` and `/api/flows/cloud/*`
(called by `netmon.api.flows` after its feature gate). Viewers see no bucket, prefix, log group,
connection or access field here (only source id, name, destination, health)."""

from __future__ import annotations

from typing import Any

from netmon.api.errors import validation_error
from netmon.aws.flowlogs import names as nm
from netmon.aws.flowlogs import query as flq
from netmon.aws.flowlogs import settings as fls
from netmon.flows import query as fq
from netmon.services.serialize import iso


def _mode(rt: Any) -> str | None:
    return getattr(rt, "flows_rollup", None)


def _range(rt: Any, since: str | None, until: str | None, conv: bool = False) -> fq.Range:
    try:
        return fq.make_range(rt.clock.now(), since, until, fq.CONV_MAX if conv else fq.RANGE_MAX)
    except fq.QueryError as exc:
        raise validation_error(["query", exc.loc], exc.msg) from None


async def _scope(
    session: Any, f: dict[str, Any], exporter_id: int | None, if_index: int | None
) -> flq.Scope:
    if if_index is not None and exporter_id is None:
        raise validation_error(["query", "if_index"], "interface-level queries need exporter_id")
    try:
        return await flq.scope_of(session, {**f, "exporter_id": exporter_id, "if_index": if_index})
    except flq.ScopeError as exc:
        raise validation_error(["query", exc.loc], exc.msg) from None


async def _cfg(session: Any) -> dict[str, Any]:
    return await fls.load(session)


# ---------------------------------------------------------------- [1.10.0 search] basis rule
class Basis:
    """A filter request: `records` → served from the record store; else the summaries with
    `f` (the coarse parameters merged in). `res` / `info` describe the filter."""

    def __init__(self, res: Any, cfg: dict[str, Any], f: dict[str, Any] | None) -> None:
        self.res = res
        self.cfg = cfg
        self.f = f
        self.records = f is None

    def info(self) -> dict[str, Any]:
        from netmon.aws.flowlogs import filterresolve as fr

        return fr.info(self.res)


async def _basis(
    rt: Any,
    session: Any,
    f: dict[str, Any],
    filter_: str | None,
    exporter_id: int | None = None,
    if_index: int | None = None,
) -> Basis | None:
    """None: no (or an empty) filter: today's answer, byte for byte."""
    from netmon.aws.flowlogs import filterresolve as fr
    from netmon.aws.flowlogs import search

    if search.is_empty(filter_):
        return None
    search.refuse_legacy(f)
    cfg = await _cfg(session)
    res = await search.check(rt, session, filter_, cfg)
    co = fr.coarse(res.ast)
    if co is not None and "action" in co and f.get("action") not in (None, "all", co["action"]):
        co = None  # the Action control and the expression disagree: the records answer
    if co is not None:
        return Basis(res, cfg, {**f, **co})
    if exporter_id is not None or if_index is not None:
        raise validation_error(
            ["query", "filter"], "exporter_id / if_index cannot be combined with a records filter"
        )
    return Basis(res, cfg, None)


def _window(rt: Any, b: Basis, since: str | None, until: str | None) -> Any:
    from netmon.aws.flowlogs import search

    rng = _range(rt, since, until)
    return search.window(rt, b.cfg, rng.since, rng.until)


def _act(f: dict[str, Any], default: str) -> str | None:
    a = f.get("action") or default
    return None if a == "all" else a


def _with_info(out: dict[str, Any], b: Basis | None) -> dict[str, Any]:
    if b is not None:
        out["filter"] = b.info()
    return out


async def talkers(
    rt: Any,
    session: Any,
    f: dict[str, Any],
    exporter_id: int | None,
    if_index: int | None,
    direction: str | None,
    since: str | None,
    until: str | None,
    limit: int,
    side: str,
    group: str,
    filter_: str | None = None,
) -> dict[str, Any]:
    from netmon.aws.flowlogs import search

    b = await _basis(rt, session, f, filter_, exporter_id, if_index)
    if b is not None and b.records:
        return await search.talkers(
            rt,
            session,
            b.cfg,
            b.res,
            _window(rt, b, since, until),
            action=_act(f, "accept"),
            side=side,
            limit=limit,
            group=group,
            direction=direction,
        )
    f = b.f if b is not None and b.f is not None else f
    sc = await _scope(session, f, exporter_id, if_index)
    rng = _range(rt, since, until, conv=sc.codes is not None)
    cfg = await _cfg(session)
    names = nm.names_for(rt, cfg)
    out = await flq.top_talkers(
        rt,
        session,
        rng,
        sc,
        mode=_mode(rt),
        now=rt.clock.now(),
        side=side,
        limit=limit,
        direction=direction,
        group=group,
        cfg=cfg,
        names=names,
    )
    return _with_info(await flq.decorate(rt, session, out, sc, rng, names.state), b)


async def applications(
    rt: Any,
    session: Any,
    f: dict[str, Any],
    exporter_id: int | None,
    if_index: int | None,
    direction: str | None,
    since: str | None,
    until: str | None,
    limit: int,
    services: Any,
    filter_: str | None = None,
) -> dict[str, Any]:
    from netmon.aws.flowlogs import search

    b = await _basis(rt, session, f, filter_, exporter_id, if_index)
    if b is not None and b.records:
        return await search.applications(
            rt,
            session,
            b.cfg,
            b.res,
            _window(rt, b, since, until),
            action=_act(f, "accept"),
            limit=limit,
            services=services,
            direction=direction,
        )
    f = b.f if b is not None and b.f is not None else f
    sc = await _scope(session, f, exporter_id, if_index)
    rng = _range(rt, since, until, conv=sc.codes is not None)
    out = await flq.top_applications(
        session,
        rng,
        sc,
        mode=_mode(rt),
        now=rt.clock.now(),
        limit=limit,
        services=services,
        direction=direction,
    )
    return _with_info(
        await flq.decorate(rt, session, out, sc, rng, nm.names_for(rt, await _cfg(session)).state),
        b,
    )


async def conversations(
    rt: Any,
    session: Any,
    f: dict[str, Any],
    exporter_id: int | None,
    if_index: int | None,
    direction: str | None,
    since: str | None,
    until: str | None,
    limit: int,
    services: Any,
    filter_: str | None = None,
) -> dict[str, Any]:
    from netmon.aws.flowlogs import search

    b = await _basis(rt, session, f, filter_, exporter_id, if_index)
    if b is not None and b.records:
        return await search.conversations(
            rt,
            session,
            b.cfg,
            b.res,
            _window(rt, b, since, until),
            action=_act(f, "accept"),
            limit=limit,
            services=services,
            direction=direction,
        )
    f = b.f if b is not None and b.f is not None else f
    sc = await _scope(session, f, exporter_id, if_index)
    rng = _range(rt, since, until, conv=True)
    out = await flq.top_conversations(
        session, rng, sc, limit=limit, services=services, direction=direction
    )
    return _with_info(
        await flq.decorate(rt, session, out, sc, rng, nm.names_for(rt, await _cfg(session)).state),
        b,
    )


async def interfaces(
    rt: Any,
    session: Any,
    f: dict[str, Any],
    exporter_id: int | None,
    since: str | None,
    until: str | None,
) -> dict[str, Any]:
    sc = await _scope(session, f, exporter_id, None)
    rng = _range(rt, since, until)
    items = await flq.interfaces(session, rng, sc, mode=_mode(rt), now=rt.clock.now())
    return await flq.decorate(
        rt, session, {"items": items}, sc, rng, nm.names_for(rt, await _cfg(session)).state
    )


async def series(
    rt: Any,
    session: Any,
    f: dict[str, Any],
    exporter_id: int | None,
    if_index: int | None,
    direction: str | None,
    since: str | None,
    until: str | None,
    split: str,
    services: Any,
    filter_: str | None = None,
) -> dict[str, Any]:
    from netmon.aws.flowlogs import search

    b = await _basis(rt, session, f, filter_, exporter_id, if_index)
    if b is not None and b.records:
        if split != "none":
            raise validation_error(["query", "split"], "a records filter supports split=none only")
        return await search.series(
            rt,
            session,
            b.cfg,
            b.res,
            _window(rt, b, since, until),
            action=_act(f, "accept"),
            direction=direction,
        )
    f = b.f if b is not None and b.f is not None else f
    sc = await _scope(session, f, exporter_id, if_index)
    rng = _range(rt, since, until)
    out = await flq.series(
        session,
        rng,
        sc,
        mode=_mode(rt),
        now=rt.clock.now(),
        split=split,
        services=services,
        direction=direction,
    )
    return _with_info(
        await flq.decorate(rt, session, out, sc, rng, nm.names_for(rt, await _cfg(session)).state),
        b,
    )


async def breakdown(
    rt: Any,
    session: Any,
    f: dict[str, Any],
    by: str,
    since: str | None,
    until: str | None,
    limit: int,
    filter_: str | None = None,
) -> dict[str, Any]:
    from netmon.aws.flowlogs import search

    b = await _basis(rt, session, f, filter_)
    if b is not None and b.records:
        return await search.breakdown(
            rt,
            session,
            b.cfg,
            b.res,
            _window(rt, b, since, until),
            action=_act(f, "all"),
            by=by,
            limit=limit,
        )
    f = b.f if b is not None and b.f is not None else f
    f = {**f, "action": f.get("action") or "all"}  # each row has accepted and rejected bytes
    sc = await _scope(session, f, None, None)
    rng = _range(rt, since, until)
    names = nm.names_for(rt, await _cfg(session))
    out = await flq.breakdown(
        session, rng, sc, by=by, limit=limit, mode=_mode(rt), now=rt.clock.now(), names=names
    )
    return _with_info(await flq.decorate(rt, session, out, sc, rng, names.state), b)


async def status(rt: Any, session: Any, since: str | None, until: str | None) -> dict[str, Any]:
    try:
        s = fq.parse_time(since, "since") if since else None
        u = fq.parse_time(until, "until") if until else None
    except fq.QueryError as exc:
        raise validation_error(["query", exc.loc], exc.msg) from None
    names = nm.names_for(rt, await _cfg(session))
    svc = getattr(rt, "flowlogs", None)
    out = (
        await svc.status(session, s, u)
        if svc is not None
        else {"records_per_s": 0.0, "budget_per_s": 0, "sources": [], "degraded": []}
    )
    return {"names": names.state, **out}


async def records_status(rt: Any, session: Any) -> dict[str, Any]:
    """[1.10.0 search] `FlowRecordsStatus` (viewer): the store's mode, size and boundary, and
    per source whether it stores records and its usage (no bucket / prefix / log group)."""
    from datetime import timedelta

    from netmon.aws.flowlogs import rawstore
    from netmon.aws.flowlogs import sources as srcs

    cfg = await _cfg(session)
    now = rt.clock.now()
    st = rawstore.state_of(rt)
    u = st.usage or {}
    ret_h = rawstore.retention_h(cfg)
    boundary = now - timedelta(hours=ret_h)
    rows = await srcs.list_rows(session)
    share = rawstore.approx_bytes(rows, u.get("table_bytes"), cfg, now)
    out = []
    for r in rows:
        usage = rawstore.usage_out(r.get("stats"), cfg, now, approx_bytes=share[r["id"]])
        first = rawstore.parse_time(usage["first_stored_at"])
        out.append(
            {
                "id": r["id"],
                "name": r["name"],
                "raw_store": bool(r.get("raw_store")),
                "records_from": iso(max(first, boundary)) if first is not None else None,
                "deleted": False,
                "usage": usage,
            }
        )
    hyper = st.mode == "hypertable"
    oldest = u.get("oldest_record_at")
    return {
        "mode": st.mode,
        "retention_h": ret_h,
        "compress_after_h": (
            fls.num(cfg, "cloud_traffic_raw_compress_after_hours") if hyper else None
        ),
        "compression": st.compression if hyper else None,
        "table_bytes": u.get("table_bytes"),
        "uncompressed_bytes": u.get("uncompressed_bytes"),
        "measured_row_bytes": rawstore.measured_row_bytes(u),
        "oldest_record_at": iso(oldest) if oldest is not None else None,
        "boundary": iso(boundary),
        "sources": out,
    }


async def entities(
    rt: Any, session: Any, kind: str, f: dict[str, Any], limit: int
) -> dict[str, Any]:
    names = nm.names_for(rt, await _cfg(session))
    items = await flq.entities(session, kind, f, limit)
    if kind in ("vpc", "subnet", "account"):
        found = await names.names([i["id"] for i in items])
        for i in items:
            i["name"] = found.get(i["id"])
    elif kind == "eni":
        found = await names.resolve_enis([i["id"] for i in items])
        for i in items:
            i["name"] = getattr(found.get(i["id"]), "name", None)
    return {"items": items, "names": names.state}


async def cloud_exporters(
    rt: Any, session: Any, kind: str, state: str | None
) -> list[dict[str, Any]]:
    rows = await flq.exporter_rows(
        session, "kind = :k" + (" AND state = :s" if state else ""), {"k": kind, "s": state}
    )
    from sqlalchemy import text

    extra = {
        int(r.id): r
        for r in await session.execute(
            text(
                "SELECT id, protocols, sampling_override, sampling_seen, first_seen, last_seen, "
                "state FROM flow_exporters WHERE id = ANY(:ids)"
            ),
            {"ids": sorted(rows)},
        )
    }
    names = nm.names_for(rt, await _cfg(session))
    found = await names.names([e["vpc_id"] for e in rows.values() if e.get("vpc_id")])
    out = []
    for eid in sorted(rows, key=lambda i: (rows[i]["cloud_key"], rows[i]["action"])):
        e, x = rows[eid], extra[eid]
        name = found.get(e["vpc_id"]) if e.get("vpc_id") else None
        out.append(
            {
                "id": eid,
                "address": None,
                "device_id": None,
                "device_name": None,
                "state": x.state,
                "protocols": sorted(x.protocols or []),
                "sampling_override": x.sampling_override,
                "sampling_seen": x.sampling_seen,
                "first_seen": iso(x.first_seen),
                "last_seen": iso(x.last_seen),
                "records_per_s": 0.0,
                "both_directions_warning": False,
                "unsampled_warning": False,
                "kind": e["kind"],
                "ext_key": e["ext_key"],
                "cloud_key": e["cloud_key"],
                "action": e["action"],
                "account_id": (e.get("account_id") or "").strip() or None,
                "region": e.get("region"),
                "vpc_id": e.get("vpc_id"),
                "source_id": e.get("source_id"),
                "name": name,
            }
        )
    return out
