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
    ) -> None:
        self.scope = scope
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


CloudQ = Depends(Cloud)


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
        )
    rng = _range(rt, since, until)
    _iface_needs_exporter(if_index, exporter_id, device_id)
    ids = await _ids(session, exporter_id, device_id)
    return await query.top_talkers(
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
        )
    rng = _range(rt, since, until)
    _iface_needs_exporter(if_index, exporter_id, device_id)
    ids = await _ids(session, exporter_id, device_id)
    return await query.top_applications(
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
        )
    rng = _range(rt, since, until, conv=True)
    _iface_needs_exporter(if_index, exporter_id, device_id)
    ids = await _ids(session, exporter_id, device_id)
    rng.source = "minute"
    return await query.top_conversations(
        session,
        rng,
        ids,
        limit=limit,
        services=_services(rt),
        if_index=if_index,
        direction=direction,
    )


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
        )
    rng = _range(rt, since, until)
    _iface_needs_exporter(if_index, exporter_id, device_id)
    ids = await _ids(session, exporter_id, device_id)
    eid = exporter_id if exporter_id is not None else (ids[0] if len(ids) == 1 else None)
    return await query.series(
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
    return await api_flows.breakdown(rt, session, f, by, since, until, limit)
