"""[3] Flow collector API (api.md "[3] Flows"; feature `flows`)."""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Viewer, current_user
from netmon.api.errors import ApiError, not_found, validation_error
from netmon.aws.flowlogs.settings import LIMITS as _FLS_LIMITS
from netmon.flows import query
from netmon.flows import storage as flow_storage
from netmon.services import audit
from netmon.services.features import require

log = logging.getLogger("netmon.api.flows")


async def _feature_gate(request: Request, _user: Any = Depends(current_user)) -> None:
    """[1.10.0] part 2: `scope=device` (the default) needs `flows`, `scope=cloud`, a cloud
    exporter `kind`, `/api/flows/cloud/*` and ([1.11 stage I]) `/api/flows/search/*?source=cloud`
    need `cloud_traffic` — the two features gate their
    own scope alone (owner decision). Authenticated first, as `feature_disabled`."""
    rt = request.app.state.rt
    q = request.query_params
    if (
        request.url.path.startswith("/api/flows/cloud/")
        or (request.url.path.startswith("/api/flows/search/") and q.get("source") == "cloud")
        or q.get("scope") == "cloud"
        or q.get("kind") in ("cloud_network", "cloud_unresolved")
    ):
        require(rt, "cloud_traffic")
    else:
        require(rt, "flows")


router = APIRouter(dependencies=[Depends(_feature_gate)])
CLOUD_FILTERS = (
    "action",
    "account_id",
    "region",
    "vpc_id",
    "subnet_id",
    "eni_id",
    "source_id",
    "group",
)


class Cloud:
    """The cloud-scope query parameters (api.md "[4] Flows API: cloud scope")."""

    def __init__(
        self,
        scope: Literal["device", "cloud"] = "device",
        action: Literal["accept", "reject", "all"] | None = None,
        account_id: str | None = Query(default=None, max_length=12),
        region: str | None = Query(default=None, max_length=32),
        vpc_id: str | None = Query(default=None, max_length=32),
        subnet_id: str | None = Query(default=None, max_length=32),
        eni_id: str | None = Query(default=None, max_length=32),
        source_id: int | None = None,
        filter: str | None = None,  # noqa: A002 - the API parameter name ([1.10.0 search])
    ) -> None:
        self.scope = scope
        self.filter = filter
        # [1.10.0 search, on-prem] set by `_cloud_q` from `flows_device_search_enabled` (only read
        # when a device-scope request carries `filter`)
        self.device_search = False
        self.f = {
            "action": action,
            "account_id": account_id,
            "region": region,
            "vpc_id": vpc_id,
            "subnet_id": subnet_id,
            "eni_id": eni_id,
            "source_id": source_id,
        }

    @property
    def cloud(self) -> bool:
        return self.scope == "cloud"

    def check(self, group: str | None = None) -> None:
        if self.scope == "device":
            for k, v in self.f.items():
                if v is not None:
                    raise validation_error(["query", k], "cloud filters need scope=cloud")
            if group is not None:
                raise validation_error(["query", "group"], "cloud filters need scope=cloud")
            # [1.10.0 search, on-prem] with the on-prem search ON, `filter` is accepted in the
            # device scope too (its own grammar: netmon.flows.search; a blank one changes
            # nothing); OFF, it is refused exactly as before
            if self.filter is not None and not self.device_search:
                raise validation_error(["query", "filter"], "cloud filters need scope=cloud")

    @property
    def device_filter(self) -> str | None:
        """The device scope's non-empty expression (None: today's answers, byte for byte)."""
        if (
            not self.device_search
            or self.scope != "device"
            or self.filter is None
            or not self.filter.strip()
        ):
            return None
        return self.filter


async def _cloud_q(session: DB, cloud: Cloud = Depends(Cloud)) -> Cloud:
    """[1.10.0 search, on-prem] reads the on-prem search toggle only for a device-scope request
    with `filter` (every other request: no extra query, today's path)."""
    if cloud.scope == "device" and cloud.filter is not None:
        from netmon.flows import search as dsearch

        cloud.device_search = await dsearch.enabled(session)
    return cloud


CloudQ = Depends(_cloud_q)


async def _exposure_on(session: DB) -> None:
    """[1.10.0 search, exposure] `/api/flows/cloud/exposure*`: `409 feature_disabled` while
    `flows_exposure_enabled` is OFF (after the `cloud_traffic` gate of the router)."""
    from netmon.aws.flowlogs import exposure

    await exposure.require(session)


ExposureOn = Depends(_exposure_on)


class ExporterPatch(BaseModel):
    model_config = {"extra": "forbid"}

    state: Literal["accepted", "ignored"] | None = None
    device_id: int | None = None
    sampling_override: int | None = Field(default=None, ge=1, le=1000000)


def _collector(rt: Any) -> Any:
    return getattr(rt, "flows", None)


def _mode(rt: Any) -> str | None:
    return getattr(rt, "flows_rollup", None)


def _range(rt: Any, since: str | None, until: str | None, conv: bool = False) -> query.Range:
    try:
        return query.make_range(
            rt.clock.now(), since, until, query.CONV_MAX if conv else query.RANGE_MAX
        )
    except query.QueryError as exc:
        raise validation_error(["query", exc.loc], exc.msg) from None


async def _ids(session: DB, exporter_id: int | None, device_id: int | None) -> list[int]:
    return await query.exporter_ids(session, exporter_id, device_id)


def _services(rt: Any) -> Any:
    c = _collector(rt)
    if c is not None:
        return c.services()
    from netmon.flows.services import default_map

    return default_map()


# ================================================================ status / exporters
@router.get("/api/flows/status")
async def flows_status(user: Viewer, rt: RT) -> dict:
    c = _collector(rt)
    if c is None:
        raise ApiError(503, "unavailable", "The flow collector is not running")
    return await c.status(admin=user.role == "admin")


@router.get("/api/flows/exporters")
async def list_exporters(
    _: Viewer,
    rt: RT,
    session: DB,
    state: Literal["accepted", "pending", "ignored"] | None = None,
    kind: Literal["device", "cloud_network", "cloud_unresolved"] = "device",
) -> dict:
    if kind != "device":  # [1.10.0] part 2: cloud exporters (needs cloud_traffic)
        from netmon.aws.flowlogs import api_flows

        return {"items": await api_flows.cloud_exporters(rt, session, kind, state)}
    return {"items": await query.exporters_out(_collector(rt), session, state=state)}


async def _refuse_cloud_exporter(session: Any, exporter_id: int) -> None:
    """[1.10.0] part 2: cloud exporters are managed by the VPC flow-log sources."""
    kind = (
        await session.execute(
            text("SELECT kind FROM flow_exporters WHERE id = :id"), {"id": exporter_id}
        )
    ).scalar()
    if kind is not None and kind != "device":
        raise ApiError(409, "conflict", "The exporter is managed by VPC flow-log sources")


@router.patch("/api/flows/exporters/{exporter_id}")
async def patch_exporter(
    exporter_id: int, body: ExporterPatch, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    await _refuse_cloud_exporter(session, exporter_id)
    row = (
        (
            await session.execute(
                text(
                    "SELECT id, host(address) AS address, state, device_id, sampling_override "
                    "FROM flow_exporters WHERE id = :id FOR UPDATE"
                ),
                {"id": exporter_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise not_found("Exporter")
    fields = body.model_fields_set
    new = {
        "state": row["state"],
        "device_id": row["device_id"],
        "sampling_override": row["sampling_override"],
    }
    if "state" in fields:
        if body.state is None:
            raise validation_error(["body", "state"], "must be accepted or ignored")
        new["state"] = body.state
    if "device_id" in fields:
        if body.device_id is not None:
            exists = (
                await session.execute(
                    text("SELECT name FROM devices WHERE id = :d"), {"d": body.device_id}
                )
            ).first()
            if exists is None:
                raise validation_error(["body", "device_id"], "device not found")
        new["device_id"] = body.device_id
    if "sampling_override" in fields:
        new["sampling_override"] = body.sampling_override
    old = {k: row[k] for k in new}
    if new != old:
        await session.execute(
            text(
                "UPDATE flow_exporters SET state = :state, device_id = :device_id, "
                "sampling_override = :sampling_override WHERE id = :id"
            ),
            {**new, "id": exporter_id},
        )
        await audit.record(
            session,
            ctx,
            "flows.exporter_update",
            audit.entity(
                "flow_exporter", exporter_id, str(row["address"]), device_id=new["device_id"]
            ),
            audit.diff(old, new),
        )
    await session.commit()
    c = _collector(rt)
    if c is not None:
        from netmon.ingest.attribution import normalize_ip

        addr = normalize_ip(str(row["address"])) or str(row["address"])
        c.exporter_updated(addr, new["state"], new["device_id"], new["sampling_override"])
    items = await query.exporters_out(c, session, ids=[exporter_id])
    if new != old:
        rt.config_changed("flow_exporter", exporter_id, "updated")
        if new["state"] != old["state"]:
            rt.hub.broadcast("flows.exporter", {"exporter": items[0]}, admin_only=True)
    return items[0]


@router.delete("/api/flows/exporters/{exporter_id}", status_code=204)
async def delete_exporter(exporter_id: int, _: Admin, rt: RT, session: DB, ctx: Audit) -> Response:
    await _refuse_cloud_exporter(session, exporter_id)
    row = (
        (
            await session.execute(
                text(
                    "DELETE FROM flow_exporters WHERE id = :id "
                    "RETURNING host(address) AS address, device_id, state"
                ),
                {"id": exporter_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise not_found("Exporter")
    await audit.record(
        session,
        ctx,
        "flows.exporter_delete",
        audit.entity("flow_exporter", exporter_id, str(row["address"]), device_id=row["device_id"]),
        audit.deleted({"address": str(row["address"]), "state": row["state"]}),
    )
    await session.commit()
    c = _collector(rt)
    if c is not None:
        from netmon.ingest.attribution import normalize_ip

        c.exporter_deleted(normalize_ip(str(row["address"])) or str(row["address"]))
    rt.config_changed("flow_exporter", exporter_id, "deleted")
    rt.spawn(flow_storage.delete_exporter_rows(rt, exporter_id))
    return Response(status_code=204)


# ================================================================ tops
# [1.11 F] no fixed ceiling (design-1.11 §9): the largest limit is the setting
# `flow_top_limit_max` (default 100, the former `le=100`), checked at the call with a 422 naming it
LimitQ = Query(default=10, ge=1)
TOP_LIMIT_KEY = "flow_top_limit_max"


async def _top_limit(session: Any, limit: int) -> None:
    from netmon.services import settings as settings_svc

    mx = int(await settings_svc.get(session, TOP_LIMIT_KEY))
    if limit > mx:
        raise validation_error(["query", "limit"], f"must be 1-{mx} ({TOP_LIMIT_KEY})")


@router.get("/api/flows/top/talkers")
async def talkers(
    _: Viewer,
    rt: RT,
    session: DB,
    exporter_id: int | None = None,
    device_id: int | None = None,
    if_index: int | None = Query(default=None, ge=0),
    direction: Literal["in", "out"] | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = LimitQ,
    side: Literal["src", "dst", "both"] = "both",
    cloud: Cloud = CloudQ,
    group: Literal["ip", "cidr", "eni", "subnet", "vpc"] | None = None,
) -> dict:
    await _top_limit(session, limit)
    cloud.check(group)
    if cloud.cloud:
        from netmon.aws.flowlogs import api_flows

        return await api_flows.talkers(
            rt,
            session,
            cloud.f,
            exporter_id,
            if_index,
            direction,
            since,
            until,
            limit,
            side,
            group or "ip",
            filter_=cloud.filter,
        )
    rng = _range(rt, since, until)
    _iface_needs_exporter(if_index, exporter_id, device_id)
    ds = await _device_search(session, cloud, exporter_id, device_id, if_index)
    if ds is not None and ds[2] is not None:
        exporter_id = ds[2]["exporter_id"]
    ids = await _ids(session, exporter_id, device_id)
    if ds is not None and ds[2] is None:
        from netmon.flows import search as dsearch

        w = dsearch.window(rt, ds[1], rng.since, rng.until)
        return await dsearch.talkers(rt, session, ds[1], ds[0], w, ids, side=side, limit=limit)
    out = await query.top_talkers(
        session,
        rng,
        ids,
        mode=_mode(rt),
        now=rt.clock.now(),
        side=side,
        limit=limit,
        if_index=if_index,
        direction=direction,
    )
    return out if ds is None else _with_filter(out, ds[0])


@router.get("/api/flows/top/applications")
async def applications(
    _: Viewer,
    rt: RT,
    session: DB,
    exporter_id: int | None = None,
    device_id: int | None = None,
    if_index: int | None = Query(default=None, ge=0),
    direction: Literal["in", "out"] | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = LimitQ,
    cloud: Cloud = CloudQ,
) -> dict:
    await _top_limit(session, limit)
    cloud.check()
    if cloud.cloud:
        from netmon.aws.flowlogs import api_flows

        return await api_flows.applications(
            rt,
            session,
            cloud.f,
            exporter_id,
            if_index,
            direction,
            since,
            until,
            limit,
            _services(rt),
            filter_=cloud.filter,
        )
    rng = _range(rt, since, until)
    _iface_needs_exporter(if_index, exporter_id, device_id)
    ds = await _device_search(session, cloud, exporter_id, device_id, if_index)
    if ds is not None and ds[2] is not None:
        exporter_id = ds[2]["exporter_id"]
    ids = await _ids(session, exporter_id, device_id)
    if ds is not None and ds[2] is None:
        from netmon.flows import search as dsearch

        w = dsearch.window(rt, ds[1], rng.since, rng.until)
        return await dsearch.applications(
            rt, ds[1], ds[0], w, ids, limit=limit, services=_services(rt)
        )
    out = await query.top_applications(
        session,
        rng,
        ids,
        mode=_mode(rt),
        now=rt.clock.now(),
        limit=limit,
        services=_services(rt),
        if_index=if_index,
        direction=direction,
    )
    return out if ds is None else _with_filter(out, ds[0])


@router.get("/api/flows/top/conversations")
async def conversations(
    _: Viewer,
    rt: RT,
    session: DB,
    exporter_id: int | None = None,
    device_id: int | None = None,
    if_index: int | None = Query(default=None, ge=0),
    direction: Literal["in", "out"] | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = LimitQ,
    cloud: Cloud = CloudQ,
) -> dict:
    await _top_limit(session, limit)
    cloud.check()
    if cloud.cloud:
        from netmon.aws.flowlogs import api_flows

        return await api_flows.conversations(
            rt,
            session,
            cloud.f,
            exporter_id,
            if_index,
            direction,
            since,
            until,
            limit,
            _services(rt),
            filter_=cloud.filter,
        )
    rng = _range(rt, since, until, conv=True)
    _iface_needs_exporter(if_index, exporter_id, device_id)
    ds = await _device_search(session, cloud, exporter_id, device_id, if_index)
    if ds is not None and ds[2] is not None:
        exporter_id = ds[2]["exporter_id"]
    ids = await _ids(session, exporter_id, device_id)
    rng.source = "minute"
    if ds is not None and ds[2] is None:
        from netmon.flows import search as dsearch

        w = dsearch.window(rt, ds[1], rng.since, rng.until)
        return await dsearch.conversations(
            rt, session, ds[1], ds[0], w, ids, limit=limit, services=_services(rt)
        )
    out = await query.top_conversations(
        session,
        rng,
        ids,
        limit=limit,
        services=_services(rt),
        if_index=if_index,
        direction=direction,
    )
    return out if ds is None else _with_filter(out, ds[0])


@router.get("/api/flows/interfaces")
async def interfaces(
    _: Viewer,
    rt: RT,
    session: DB,
    exporter_id: int | None = None,
    since: str | None = None,
    until: str | None = None,
    cloud: Cloud = CloudQ,
) -> dict:
    cloud.check()
    if cloud.filter is not None:  # [1.10.0 search] the Interfaces view takes no expression
        raise validation_error(["query", "filter"], "not supported by /api/flows/interfaces")
    if cloud.cloud:
        from netmon.aws.flowlogs import api_flows

        return await api_flows.interfaces(rt, session, cloud.f, exporter_id, since, until)
    rng = _range(rt, since, until)
    ids = await _ids(session, exporter_id, None)
    return {"items": await query.interfaces(session, rng, ids, mode=_mode(rt), now=rt.clock.now())}


@router.get("/api/flows/series")
async def flow_series(
    _: Viewer,
    rt: RT,
    session: DB,
    exporter_id: int | None = None,
    device_id: int | None = None,
    if_index: int | None = Query(default=None, ge=0),
    direction: Literal["in", "out"] | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int = LimitQ,
    split: Literal["none", "app", "host"] = "none",
    cloud: Cloud = CloudQ,
) -> dict:
    await _top_limit(session, limit)
    cloud.check()
    if cloud.cloud:
        from netmon.aws.flowlogs import api_flows

        return await api_flows.series(
            rt,
            session,
            cloud.f,
            exporter_id,
            if_index,
            direction,
            since,
            until,
            split,
            _services(rt),
            filter_=cloud.filter,
        )
    rng = _range(rt, since, until)
    _iface_needs_exporter(if_index, exporter_id, device_id)
    ds = await _device_search(session, cloud, exporter_id, device_id, if_index)
    if ds is not None and ds[2] is not None:
        exporter_id = ds[2]["exporter_id"]
    ids = await _ids(session, exporter_id, device_id)
    if ds is not None and ds[2] is None:
        if split != "none":
            raise validation_error(["query", "split"], "a filter supports split=none only")
        from netmon.flows import search as dsearch

        w = dsearch.window(rt, ds[1], rng.since, rng.until)
        return await dsearch.series(rt, ds[1], ds[0], w, ids, rng=rng, direction=direction)
    eid = exporter_id if exporter_id is not None else (ids[0] if len(ids) == 1 else None)
    out = await query.series(
        session,
        rng,
        ids,
        mode=_mode(rt),
        now=rt.clock.now(),
        split=split,
        services=_services(rt),
        exporter_id=eid,
        if_index=if_index,
        direction=direction,
    )
    return out if ds is None else _with_filter(out, ds[0])


async def _device_search(
    session: Any,
    cloud: Cloud,
    exporter_id: int | None,
    device_id: int | None,
    if_index: int | None,
) -> tuple[Any, dict[str, Any], dict[str, Any] | None] | None:
    """[1.10.0 search, on-prem] (resolved filter, settings, coarse) of a device-scope request
    with a non-empty `filter`, else None. `coarse` = `{"exporter_id": n}` when the filter only
    names one exporter and the request has no exporter / device parameter (served by today's
    handlers plus `filter`); otherwise (None) the conversation summaries answer."""
    text_ = cloud.device_filter
    if text_ is None:
        return None
    if if_index is not None:
        raise validation_error(
            ["query", "filter"], "use in_if / out_if / interface in the filter, not if_index"
        )
    from netmon.aws.flowlogs import filterresolve as fr
    from netmon.aws.flowlogs import settings as fls
    from netmon.flows import search as dsearch

    cfg = await fls.load(session)
    res = await dsearch.check(session, text_, cfg)
    co = fr.coarse(res.ast, res.grammar)
    if co is not None and (exporter_id is not None or device_id is not None or not co):
        co = None
    return res, cfg, co


def _with_filter(out: dict[str, Any], res: Any) -> dict[str, Any]:
    from netmon.flows import search as dsearch

    out["filter"] = dsearch.info(res)
    return out


def _iface_needs_exporter(
    if_index: int | None, exporter_id: int | None, device_id: int | None
) -> None:
    if if_index is not None and exporter_id is None and device_id is None:
        raise validation_error(
            ["query", "if_index"], "interface-level queries need exporter_id or device_id"
        )


# ================================================================ [1.10.0] part 2: cloud only
@router.get("/api/flows/cloud/status")
async def cloud_status(
    _: Viewer, rt: RT, session: DB, since: str | None = None, until: str | None = None
) -> dict:
    from netmon.aws.flowlogs import api_flows

    return await api_flows.status(rt, session, since, until)


@router.get("/api/flows/cloud/rr")
async def cloud_rr(
    _: Viewer,
    rt: RT,
    session: DB,
    since: str | None = None,
    until: str | None = None,
    filter: str | None = None,  # noqa: A002 - must be rr-eligible
    bucket_s: int | None = None,
    orientation: Literal["auto", "in", "out"] = "auto",
) -> dict:
    """[1.10.0 search] Requests vs replies of one port or one conversation (architecture
    § 15.2.28): records only, inside the retention, through the search guard."""
    from netmon.aws.flowlogs import rr

    return await rr.series(
        rt,
        session,
        filter_=filter,
        since=since,
        until=until,
        bucket_s=bucket_s,
        orientation=orientation,
    )


@router.get("/api/flows/cloud/exposure", dependencies=[ExposureOn])
async def cloud_exposure(
    _: Viewer,
    rt: RT,
    session: DB,
    since: str | None = None,
    until: str | None = None,
    action: Literal["all", "accept", "reject"] = "all",
    filter: str | None = None,  # noqa: A002 - an optional extra narrowing
) -> dict:
    """[1.10.0 search, exposure] Internet exposure (architecture § 15.2.36): per ENI, protocol
    and destination port, the inbound records from public sources, over the record store
    inside its retention, through the search guard; no AWS call."""
    from netmon.aws.flowlogs import exposure

    return await exposure.answer(
        rt, session, since=since, until=until, action=action, filter_=filter
    )


@router.get("/api/flows/cloud/exposure.csv", dependencies=[ExposureOn])
async def cloud_exposure_csv(
    _: Viewer,
    rt: RT,
    session: DB,
    ctx: Audit,
    since: str | None = None,
    until: str | None = None,
    action: Literal["all", "accept", "reject"] = "all",
    filter: str | None = None,  # noqa: A002
) -> Response:
    """The direct CSV of the exposure rows (the answer's order, ≤
    cloud_traffic_export_direct_max_rows; more: the first N and `X-Netmon-Truncated: true`);
    audited `flow_exposure.export` (direct)."""
    from netmon.aws.flowlogs import exposure
    from netmon.aws.flowlogs import settings as fls

    cfg = await fls.load(session)
    s, u = exposure.parse_range(rt, since, until)
    q = await exposure.prepare(rt, session, cfg, since=s, until=u, action=action, filter_=filter)
    mx = fls.num(cfg, "cloud_traffic_export_direct_max_rows")
    parts: list[str] = []
    rows = 0
    truncated = False
    async for chunk, n, trunc in exposure.csv_chunks(rt, q, max_rows=mx):
        parts.append(chunk)
        rows += n
        truncated = truncated or trunc
    await audit.record(
        session,
        ctx,
        "flow_exposure.export",
        None,
        exposure.export_audit(filter, s, u, action, rows, "direct", truncated),
    )
    await session.commit()
    headers = {"Content-Disposition": f'attachment; filename="{exposure.csv_name(s, u)}"'}
    if truncated:
        headers["X-Netmon-Truncated"] = "true"
    return Response(
        "".join(parts).encode("utf-8"), media_type="text/csv; charset=utf-8", headers=headers
    )


# [1.10.0] the suggestion lists' `limit`: the setting `cloud_traffic_lookup_max` (checked at the
# call, 422 naming it); the query bound is the setting's code maximum
SUGGEST_KEY = "cloud_traffic_lookup_max"
SUGGEST_LIMIT_MAX = _FLS_LIMITS[SUGGEST_KEY][2]


async def _suggest_limit(session: Any, limit: int) -> None:
    from netmon.aws.flowlogs import settings as fls

    mx = fls.num(await fls.load(session), SUGGEST_KEY)
    if limit > mx:
        raise validation_error(["query", "limit"], f"must be 1-{mx} ({SUGGEST_KEY})")


@router.get("/api/flows/cloud/entities")
async def cloud_entities(
    _: Viewer,
    rt: RT,
    session: DB,
    kind: Literal["account", "region", "vpc", "subnet", "eni", "source"],
    account_id: str | None = None,
    region: str | None = None,
    vpc_id: str | None = None,
    subnet_id: str | None = None,
    q: str | None = Query(default=None, max_length=128),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict:
    from netmon.aws.flowlogs import api_flows

    f = {
        "account_id": account_id,
        "region": region,
        "vpc_id": vpc_id,
        "subnet_id": subnet_id,
        "q": q,
    }
    return await api_flows.entities(rt, session, kind, f, limit)


@router.get("/api/flows/cloud/breakdown")
async def cloud_breakdown(
    _: Viewer,
    rt: RT,
    session: DB,
    by: Literal["vpc", "subnet", "eni", "account", "region", "action", "source"],
    since: str | None = None,
    until: str | None = None,
    limit: int = Query(default=20, ge=1, le=200),
    cloud: Cloud = CloudQ,
) -> dict:
    from netmon.aws.flowlogs import api_flows

    f = dict(cloud.f)
    if by == "action" and f.get("action") is None:
        f["action"] = "all"
    return await api_flows.breakdown(rt, session, f, by, since, until, limit, filter_=cloud.filter)


# ================================================================ [1.11 stage I] one search engine
# `/api/flows/search/*?source=device|cloud` (docs/design-1.11.md §10 dup "two search engines →
# one engine, two data sources"; api.md "[1.11 stage I] One flow search"): the same language,
# guard, FilterInfo, paging, CSV and suggestions for both sources. `source=device` needs `flows`
# and `flows_device_search_enabled` (1.10 `/api/flows/device/*`); `source=cloud` needs
# `cloud_traffic` (1.10 `/api/flows/cloud/{filter,records,records.csv,suggest,records/status}`).
# The parameters of the other source are refused (422 naming them).
Source = Literal["device", "cloud"]
SEARCH_PREFIX = "/api/flows/search/"
DEVICE_ONLY = ("exporter_id", "device_id")
CLOUD_ONLY = ("action", "symmetric")


async def _search_source(request: Request, session: DB) -> None:
    """After the router's gate (`flows` or `cloud_traffic` by `source`): the device source also
    needs `flows_device_search_enabled`; a parameter of the other source is a 422."""
    q = request.query_params
    source = q.get("source")
    other = CLOUD_ONLY if source == "device" else DEVICE_ONLY if source == "cloud" else ()
    for k in other:
        if k in q:
            raise validation_error(["query", k], f"not a parameter of source={source}")
    if source == "device":
        from netmon.flows import search as dsearch

        await dsearch.require(session)


SearchOn = Depends(_search_source)


@router.get(SEARCH_PREFIX + "filter", dependencies=[SearchOn])
async def search_filter(
    _: Viewer,
    rt: RT,
    session: DB,
    source: Source,
    filter: str | None = None,  # noqa: A002
) -> dict:
    """Parse and resolve names (no records query); `422 filter_invalid`."""
    from netmon.aws.flowlogs import filterresolve as fr
    from netmon.aws.flowlogs import search
    from netmon.aws.flowlogs import settings as fls
    from netmon.flows import search as dsearch

    cfg = await fls.load(session)
    if source == "device":
        return dsearch.info(await dsearch.check(session, filter, cfg))
    return fr.info(await search.check(rt, session, filter, cfg))


@router.get(SEARCH_PREFIX + "records", dependencies=[SearchOn])
async def search_records(
    _: Viewer,
    rt: RT,
    session: DB,
    source: Source,
    since: str | None = None,
    until: str | None = None,
    filter: str | None = None,  # noqa: A002 - missing = empty
    action: Literal["all", "accept", "reject"] = "all",
    symmetric: bool = False,
    exporter_id: int | None = None,
    device_id: int | None = None,
    order: Literal["desc", "asc"] = "desc",
    limit: int = 100,
    cursor: str | None = Query(default=None, max_length=512),
) -> dict:
    """The matching records: cloud = flow-log records; device = the NetFlow raw records inside
    their retention while `flow_records_enabled` is ON, else the conversation rows (one per
    exporter, minute and conversation)."""
    from netmon.aws.flowlogs import search
    from netmon.flows import search as dsearch

    if source == "device":
        ids = await _ids(session, exporter_id, device_id)
        return await dsearch.records(
            rt, session, filter_=filter, since=since, until=until, ids=ids, order=order,
            limit=limit, cursor=cursor, services=_services(rt),
        )  # fmt: skip
    return await search.records(
        rt, session, filter_=filter, since=since, until=until, action=action,
        symmetric=symmetric, order=order, limit=limit, cursor=cursor,
    )  # fmt: skip


@router.get(SEARCH_PREFIX + "records.csv", dependencies=[SearchOn])
async def search_records_csv(
    _: Viewer,
    rt: RT,
    session: DB,
    ctx: Audit,
    source: Source,
    since: str | None = None,
    until: str | None = None,
    filter: str | None = None,  # noqa: A002 - missing = empty
    action: Literal["all", "accept", "reject"] = "all",
    symmetric: bool = False,
    exporter_id: int | None = None,
    device_id: int | None = None,
) -> Response:
    """The direct CSV (oldest first, ≤ cloud_traffic_export_direct_max_rows; more: the first N
    and `X-Netmon-Truncated: true`); audited `flow_records.export` (cloud) or
    `flow_conversations.export` (device), as in 1.10."""
    from netmon.aws.flowlogs import search
    from netmon.aws.flowlogs import settings as fls
    from netmon.flows import search as dsearch

    cfg = await fls.load(session)
    s, u = search.parse_range(since, until)
    mx = fls.num(cfg, "cloud_traffic_export_direct_max_rows")
    if source == "device":
        res = await dsearch.check(session, filter, cfg)
        w = dsearch.window(rt, cfg, s, u, records=True)
        ids = await _ids(session, exporter_id, device_id)
        chunks = dsearch.csv_chunks(rt, cfg, res, w, ids, max_rows=mx, services=_services(rt))
    else:
        res = await search.check(rt, session, filter, cfg)
        w = search.window(rt, cfg, s, u)
        chunks = search.csv_chunks(
            rt, cfg, res, w, action=None if action == "all" else action, symmetric=symmetric,
            max_rows=mx,
        )  # fmt: skip
    parts: list[str] = []
    rows = 0
    truncated = False
    async for chunk, n, trunc in chunks:
        parts.append(chunk)
        rows += n
        truncated = truncated or trunc
    if source == "device":
        action_name = "flow_conversations.export"
        detail = dsearch.export_audit(filter, s, u, exporter_id, rows, "direct", truncated)
        name = dsearch.csv_name(s, u)
    else:
        action_name = "flow_records.export"
        detail = search.export_audit(filter, s, u, action, symmetric, rows, "direct", truncated)
        name = search.csv_name(s, u)
    await audit.record(session, ctx, action_name, None, detail)
    await session.commit()
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    if truncated:
        headers["X-Netmon-Truncated"] = "true"
    return Response(
        "".join(parts).encode("utf-8"), media_type="text/csv; charset=utf-8", headers=headers
    )


DEVICE_FIELDS = frozenset({"exporter", "in_if", "out_if", "interface"})
CLOUD_FIELDS = frozenset({
    "action", "direction", "flow_direction", "tcp_flags", "instance", "eni", "subnet", "vpc",
    "account", "region", "source",
})  # fmt: skip


@router.get(SEARCH_PREFIX + "suggest", dependencies=[SearchOn])
async def search_suggest(
    _: Viewer,
    rt: RT,
    session: DB,
    source: Source,
    field: Literal[
        "any", "fields", "src_ip", "dst_ip", "ip", "src_port", "dst_port", "port", "protocol",
        "exporter", "in_if", "out_if", "interface",
        "action", "direction", "flow_direction", "tcp_flags", "instance", "eni", "subnet", "vpc",
        "account", "region", "source",
    ] = "any",
    q: str = Query(default="", max_length=128),
    limit: int = Query(default=20, ge=1, le=SUGGEST_LIMIT_MAX),
) -> dict:  # fmt: skip
    from netmon.aws.flowlogs import search
    from netmon.flows import search as dsearch

    if field in (CLOUD_FIELDS if source == "device" else DEVICE_FIELDS):
        raise validation_error(["query", "field"], f"not a field of source={source}")
    await _suggest_limit(session, limit)
    if source == "device":
        return await dsearch.suggest(
            rt, session, field=field, q=q, limit=limit, services=_services(rt)
        )
    return await search.suggest(rt, session, field=field, q=q, limit=limit, services=_services(rt))


@router.get(SEARCH_PREFIX + "records/status", dependencies=[SearchOn])
async def search_records_status(_: Viewer, rt: RT, session: DB, source: Source) -> dict:
    """What the source's search covers: cloud = the record store's mode, size, boundary and
    per-source usage; device = retention, boundary, top-N per minute and (1.11) the NetFlow raw
    records' state."""
    from netmon.aws.flowlogs import api_flows
    from netmon.flows import search as dsearch

    if source == "device":
        return await dsearch.records_status(rt, session)
    return await api_flows.records_status(rt, session)
