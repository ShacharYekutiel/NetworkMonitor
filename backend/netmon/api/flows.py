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
    exporter `kind` and `/api/flows/cloud/*` need `aws_flow_logs` — the two features gate their
    own scope alone (owner decision). Authenticated first, as `feature_disabled`."""
    rt = request.app.state.rt
    q = request.query_params
    if (
        request.url.path.startswith("/api/flows/cloud/")
        or q.get("scope") == "cloud"
        or q.get("kind") in ("aws_vpc", "aws_unresolved")
    ):
        require(rt, "aws_flow_logs")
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


async def _device_search_on(session: DB) -> None:
    """[1.10.0 search, on-prem] `/api/flows/device/*`: `409 feature_disabled` while
    `flows_device_search_enabled` is OFF (after the `flows` gate of the router)."""
    from netmon.flows import search as dsearch

    await dsearch.require(session)


DeviceSearchOn = Depends(_device_search_on)


async def _exposure_on(session: DB) -> None:
    """[1.10.0 search, exposure] `/api/flows/cloud/exposure*`: `409 feature_disabled` while
    `flows_exposure_enabled` is OFF (after the `aws_flow_logs` gate of the router)."""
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
    kind: Literal["device", "aws_vpc", "aws_unresolved"] = "device",
) -> dict:
    if kind != "device":  # [1.10.0] part 2: cloud exporters (needs aws_flow_logs)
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
LimitQ = Query(default=10, ge=1, le=100)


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


# ---------------------------------------------------------------- [1.10.0 search]
@router.get("/api/flows/cloud/filter")
async def cloud_filter(_: Viewer, rt: RT, session: DB, filter: str | None = None) -> dict:  # noqa: A002
    """Parse and resolve names (no records query); `422 filter_invalid`."""
    from netmon.aws.flowlogs import filterresolve as fr
    from netmon.aws.flowlogs import search
    from netmon.aws.flowlogs import settings as fls

    cfg = await fls.load(session)
    return fr.info(await search.check(rt, session, filter, cfg))


@router.get("/api/flows/cloud/records")
async def cloud_records(
    _: Viewer,
    rt: RT,
    session: DB,
    since: str | None = None,
    until: str | None = None,
    filter: str | None = None,  # noqa: A002 - missing = empty
    action: Literal["all", "accept", "reject"] = "all",
    symmetric: bool = False,
    order: Literal["desc", "asc"] = "desc",
    limit: int = 100,
    cursor: str | None = Query(default=None, max_length=512),
) -> dict:
    from netmon.aws.flowlogs import search

    return await search.records(
        rt,
        session,
        filter_=filter,
        since=since,
        until=until,
        action=action,
        symmetric=symmetric,
        order=order,
        limit=limit,
        cursor=cursor,
    )


@router.get("/api/flows/cloud/records.csv")
async def cloud_records_csv(
    _: Viewer,
    rt: RT,
    session: DB,
    ctx: Audit,
    since: str | None = None,
    until: str | None = None,
    filter: str | None = None,  # noqa: A002 - missing = empty
    action: Literal["all", "accept", "reject"] = "all",
    symmetric: bool = False,
) -> Response:
    """The direct CSV (oldest first, ≤ aws_flowlogs_export_direct_max_rows; more: the first N and
    `X-Netmon-Truncated: true`); audited `flow_records.export` (direct)."""
    from netmon.aws.flowlogs import search
    from netmon.aws.flowlogs import settings as fls

    cfg = await fls.load(session)
    s, u = search.parse_range(since, until)
    res = await search.check(rt, session, filter, cfg)
    w = search.window(rt, cfg, s, u)
    mx = fls.num(cfg, "aws_flowlogs_export_direct_max_rows")
    parts: list[str] = []
    rows = 0
    truncated = False
    async for chunk, n, trunc in search.csv_chunks(
        rt, cfg, res, w, action=None if action == "all" else action, symmetric=symmetric,
        max_rows=mx,
    ):  # fmt: skip
        parts.append(chunk)
        rows += n
        truncated = truncated or trunc
    await audit.record(
        session,
        ctx,
        "flow_records.export",
        None,
        search.export_audit(filter, s, u, action, symmetric, rows, "direct", truncated),
    )
    await session.commit()
    headers = {"Content-Disposition": f'attachment; filename="{search.csv_name(s, u)}"'}
    if truncated:
        headers["X-Netmon-Truncated"] = "true"
    return Response(
        "".join(parts).encode("utf-8"), media_type="text/csv; charset=utf-8", headers=headers
    )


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
    aws_flowlogs_export_direct_max_rows; more: the first N and `X-Netmon-Truncated: true`);
    audited `flow_exposure.export` (direct)."""
    from netmon.aws.flowlogs import exposure
    from netmon.aws.flowlogs import settings as fls

    cfg = await fls.load(session)
    s, u = exposure.parse_range(rt, since, until)
    q = await exposure.prepare(rt, session, cfg, since=s, until=u, action=action, filter_=filter)
    mx = fls.num(cfg, "aws_flowlogs_export_direct_max_rows")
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


# [1.10.0] the suggestion lists' `limit`: the setting `aws_flowlogs_lookup_max` (checked at the
# call, 422 naming it); the query bound is the setting's code maximum
SUGGEST_KEY = "aws_flowlogs_lookup_max"
SUGGEST_LIMIT_MAX = _FLS_LIMITS[SUGGEST_KEY][2]


async def _suggest_limit(session: Any, limit: int) -> None:
    from netmon.aws.flowlogs import settings as fls

    mx = fls.num(await fls.load(session), SUGGEST_KEY)
    if limit > mx:
        raise validation_error(["query", "limit"], f"must be 1-{mx} ({SUGGEST_KEY})")


@router.get("/api/flows/cloud/suggest")
async def cloud_suggest(
    _: Viewer,
    rt: RT,
    session: DB,
    field: Literal[
        "any", "fields", "src_ip", "dst_ip", "ip", "src_port", "dst_port", "port", "protocol",
        "action", "direction", "flow_direction", "tcp_flags", "instance", "eni", "subnet", "vpc",
        "account", "region", "source",
    ] = "any",
    q: str = Query(default="", max_length=128),
    limit: int = Query(default=20, ge=1, le=SUGGEST_LIMIT_MAX),
) -> dict:  # fmt: skip
    from netmon.aws.flowlogs import search

    await _suggest_limit(session, limit)
    return await search.suggest(rt, session, field=field, q=q, limit=limit, services=_services(rt))


@router.get("/api/flows/cloud/records/status")
async def cloud_records_status(_: Viewer, rt: RT, session: DB) -> dict:
    """[1.10.0 search] The record store's mode, size, boundary and per-source usage."""
    from netmon.aws.flowlogs import api_flows

    return await api_flows.records_status(rt, session)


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


# ================================================================ [1.10.0 search, on-prem]
# The device scope's search (architecture § 15.2.34): feature `flows` (the gate above), the same
# language, guard and FilterInfo as the AWS scope, over the conversation summaries.
@router.get("/api/flows/device/filter", dependencies=[DeviceSearchOn])
async def device_filter(_: Viewer, session: DB, filter: str | None = None) -> dict:  # noqa: A002
    """Parse (device grammar) and resolve names (no flow query); `422 filter_invalid`."""
    from netmon.aws.flowlogs import settings as fls
    from netmon.flows import search as dsearch

    cfg = await fls.load(session)
    return dsearch.info(await dsearch.check(session, filter, cfg))


@router.get("/api/flows/device/records", dependencies=[DeviceSearchOn])
async def device_records(
    _: Viewer,
    rt: RT,
    session: DB,
    since: str | None = None,
    until: str | None = None,
    filter: str | None = None,  # noqa: A002 - missing = empty
    exporter_id: int | None = None,
    device_id: int | None = None,
    order: Literal["desc", "asc"] = "desc",
    limit: int = 100,
    cursor: str | None = Query(default=None, max_length=512),
) -> dict:
    """The conversation rows (one per exporter, minute and conversation) that match."""
    from netmon.flows import search as dsearch

    ids = await _ids(session, exporter_id, device_id)
    return await dsearch.records(
        rt,
        session,
        filter_=filter,
        since=since,
        until=until,
        ids=ids,
        order=order,
        limit=limit,
        cursor=cursor,
        services=_services(rt),
    )


@router.get("/api/flows/device/records.csv", dependencies=[DeviceSearchOn])
async def device_records_csv(
    _: Viewer,
    rt: RT,
    session: DB,
    ctx: Audit,
    since: str | None = None,
    until: str | None = None,
    filter: str | None = None,  # noqa: A002 - missing = empty
    exporter_id: int | None = None,
    device_id: int | None = None,
) -> Response:
    """The direct CSV (oldest first, ≤ aws_flowlogs_export_direct_max_rows; more: the first N and
    `X-Netmon-Truncated: true`); audited `flow_conversations.export` (direct)."""
    from netmon.aws.flowlogs import search
    from netmon.aws.flowlogs import settings as fls
    from netmon.flows import search as dsearch

    cfg = await fls.load(session)
    s, u = search.parse_range(since, until)
    res = await dsearch.check(session, filter, cfg)
    w = dsearch.window(rt, cfg, s, u)
    ids = await _ids(session, exporter_id, device_id)
    mx = fls.num(cfg, "aws_flowlogs_export_direct_max_rows")
    parts: list[str] = []
    rows = 0
    truncated = False
    async for chunk, n, trunc in dsearch.csv_chunks(
        rt, cfg, res, w, ids, max_rows=mx, services=_services(rt)
    ):
        parts.append(chunk)
        rows += n
        truncated = truncated or trunc
    await audit.record(
        session,
        ctx,
        "flow_conversations.export",
        None,
        dsearch.export_audit(filter, s, u, exporter_id, rows, "direct", truncated),
    )
    await session.commit()
    headers = {"Content-Disposition": f'attachment; filename="{dsearch.csv_name(s, u)}"'}
    if truncated:
        headers["X-Netmon-Truncated"] = "true"
    return Response(
        "".join(parts).encode("utf-8"), media_type="text/csv; charset=utf-8", headers=headers
    )


@router.get("/api/flows/device/suggest", dependencies=[DeviceSearchOn])
async def device_suggest(
    _: Viewer,
    rt: RT,
    session: DB,
    field: Literal[
        "any", "fields", "src_ip", "dst_ip", "ip", "src_port", "dst_port", "port", "protocol",
        "exporter", "in_if", "out_if", "interface",
    ] = "any",
    q: str = Query(default="", max_length=128),
    limit: int = Query(default=20, ge=1, le=SUGGEST_LIMIT_MAX),
) -> dict:  # fmt: skip
    from netmon.flows import search as dsearch

    await _suggest_limit(session, limit)
    return await dsearch.suggest(rt, session, field=field, q=q, limit=limit, services=_services(rt))


@router.get("/api/flows/device/records/status", dependencies=[DeviceSearchOn])
async def device_records_status(_: Viewer, rt: RT, session: DB) -> dict:
    """What the device-scope search covers (retention, boundary, top-N per minute)."""
    from netmon.flows import search as dsearch

    return await dsearch.records_status(rt, session)
