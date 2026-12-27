"""[idea-S6] Read-only assistant tools over the AWS inventory and the infrastructure areas (api.md
§ [3b] Tools): `list_cloud_resources`, `list_cloud_changes`, `list_infra_objects`,
`get_infra_status`.

Each is offered only while the assistant and its own feature are ON (the AWS inventory:
`aws_inventory`; VMs / ESXi hosts: `infra_virtualization`; a device's infrastructure status: any
infra area). They read the stored inventory and the collector's stored state only: nothing is asked
of AWS or of a monitored system. Explicit projections: never a secret, a credential, a tag other
than the stored ones, or an AWS error message (codes only). Names written by others (AWS Name tags,
VM names, the collector's error text) are marked untrusted.

[1.10.0] No fixed ceiling: the rows of each answer and the longest range of AWS changes are
settings (`netmon.services.ceilings`: assistant_infra_cloud_max 100, assistant_infra_changes_max
200, assistant_infra_changes_days 31, assistant_infra_objects_max 100 - the former constants). A
`limit` the model asks for above the setting is cut to it and the answer marked truncated; the
argument's own bound is the settings' highest allowed value."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import Field
from sqlalchemy import text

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
    time_range,
)
from netmon.services import ceilings

CLOUD_KEY = "assistant_infra_cloud_max"
CHANGES_KEY = "assistant_infra_changes_max"
CHANGES_DAYS_KEY = "assistant_infra_changes_days"
OBJECTS_KEY = "assistant_infra_objects_max"
ARG_MAX = ceilings.MAX_VALUE  # a `limit` argument's own bound: the settings' highest value


async def _setting(ctx: ToolCtx, key: str) -> int:
    return await ceilings.value(ctx.rt, key)


async def _capped(ctx: ToolCtx, a: Any, key: str) -> Any:
    """`a` with its `limit` cut to the setting `key` (the answer is then marked truncated)."""
    most = await _setting(ctx, key)
    return a if a.limit <= most else a.model_copy(update={"limit": most})


INFRA_AREAS = (
    "infra_servers",
    "infra_virtualization",
    "infra_storage",
    "infra_hardware",
    "infra_applications",
)


def _like(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _gate_all(*names: str) -> Any:
    def gate(g: GateInfo) -> str | None:
        for n in names:
            if not g.on(n):
                return f"feature_off:{n}"
        return None

    return gate


def _gate_infra(g: GateInfo) -> str | None:
    if not g.on("assistant"):
        return "feature_off:assistant"
    if not any(g.on(a) for a in INFRA_AREAS):
        return "feature_off:infra"
    return None


async def _vpc_ids(ctx: ToolCtx, vpc: str | None) -> list[str] | None:
    """A VPC given by id or by its Name tag -> its ids (None = no filter)."""
    if not vpc:
        return None
    rows = (
        await ctx.session.execute(
            text(
                "SELECT resource_id FROM aws_resources WHERE type = 'vpc' AND "
                "(resource_id = :v OR lower(name) = lower(:v))"
            ),
            {"v": vpc.strip()},
        )
    ).all()
    if not rows:
        raise ToolError("not_found", f"no VPC with the id or name {vpc!r} in the inventory")
    return [r[0] for r in rows]


# ---------------------------------------------------------------- list_cloud_resources
class CloudResourcesArgs(Args):
    type: str | None = Field(default=None, max_length=32)
    vpc: str | None = Field(default=None, max_length=256)
    name: str | None = Field(default=None, max_length=100)
    account_id: str | None = Field(default=None, pattern=r"^[0-9]{12}$")
    region: str | None = Field(default=None, max_length=32)
    added_since: str | None = Field(default=None, max_length=40)
    include_deleted: bool = False
    limit: int = Field(default=50, ge=1, le=ARG_MAX)


async def list_cloud_resources(ctx: ToolCtx, a: CloudResourcesArgs) -> ToolOutput:
    from netmon.assistant.tools import parse_time
    from netmon.cloud.project import RESOURCE_TYPES

    if a.type is not None and a.type not in RESOURCE_TYPES:
        raise ToolError("invalid_arguments", f"type: one of {', '.join(RESOURCE_TYPES)}")
    a = await _capped(ctx, a, CLOUD_KEY)
    where = ["TRUE"]
    params: dict[str, Any] = {"n": a.limit + 1}
    vpcs = await _vpc_ids(ctx, a.vpc)
    if vpcs is not None:
        where.append("(r.vpc_id = ANY(:vpcs) OR (r.type = 'vpc' AND r.resource_id = ANY(:vpcs)))")
        params["vpcs"] = vpcs
    for col, val in (("type", a.type), ("account_id", a.account_id), ("region", a.region)):
        if val is not None:
            where.append(f"r.{col} = :{col}")
            params[col] = val
    if a.name:
        where.append("(r.name ILIKE :q ESCAPE '\\' OR r.resource_id ILIKE :q ESCAPE '\\')")
        params["q"] = _like(a.name.strip())
    since = parse_time(a.added_since, "added_since")
    if since is not None:
        where.append("r.first_seen >= :since")
        params["since"] = since
    if not a.include_deleted:
        where.append("r.deleted_at IS NULL")
    rows = (
        await ctx.session.execute(
            text(
                "SELECT r.id, r.type, r.resource_id, r.name, r.vpc_id, v.name AS vpc_name, "
                "r.account_id, r.region, r.state, r.first_seen, r.last_seen, r.deleted_at "
                "FROM aws_resources r LEFT JOIN aws_resources v ON v.type = 'vpc' "
                "AND v.account_id = r.account_id AND v.region = r.region "
                "AND v.resource_id = r.vpc_id "
                f"WHERE {' AND '.join(where)} "
                "ORDER BY r.first_seen DESC, r.id DESC LIMIT :n"
            ),
            params,
        )
    ).all()
    items = [
        {
            "id": r.id,
            "type": r.type,
            "resource_id": r.resource_id,
            "name": cap(r.name),
            "vpc_id": r.vpc_id,
            "vpc_name": cap(r.vpc_name),
            "account_id": r.account_id,
            "region": r.region,
            "state": r.state,
            "first_seen": iso(r.first_seen),
            "last_seen": iso(r.last_seen),
            "deleted_at": iso(r.deleted_at),
        }
        for r in rows[: a.limit]
    ]
    return ToolOutput({"items": items}, len(items), truncated=len(rows) > a.limit)


# ---------------------------------------------------------------- list_cloud_changes
class CloudChangesArgs(Args):
    since: str | None = Field(default=None, max_length=40)
    until: str | None = Field(default=None, max_length=40)
    vpc: str | None = Field(default=None, max_length=256)
    type: str | None = Field(default=None, max_length=32)
    kind: Literal["created", "updated", "deleted"] | None = None
    resource_id: str | None = Field(default=None, max_length=255)
    limit: int = Field(default=100, ge=1, le=ARG_MAX)


async def list_cloud_changes(ctx: ToolCtx, a: CloudChangesArgs) -> ToolOutput:
    a = await _capped(ctx, a, CHANGES_KEY)
    days = await _setting(ctx, CHANGES_DAYS_KEY)
    s, u = time_range(
        a.since, a.until, ctx.now, max_days=days, default=timedelta(days=min(7, days))
    )
    where = ["c.time >= :s", "c.time <= :u"]
    params: dict[str, Any] = {"s": s, "u": u, "n": a.limit + 1}
    vpcs = await _vpc_ids(ctx, a.vpc)
    if vpcs is not None:
        where.append("(c.vpc_id = ANY(:vpcs) OR (c.type = 'vpc' AND c.resource_id = ANY(:vpcs)))")
        params["vpcs"] = vpcs
    for col, val in (("type", a.type), ("kind", a.kind), ("resource_id", a.resource_id)):
        if val is not None:
            where.append(f"c.{col} = :{col}")
            params[col] = val
    rows = (
        await ctx.session.execute(
            text(
                "SELECT c.time, c.kind, c.type, c.resource_id, c.name, c.vpc_id, c.account_id, "
                "c.region, c.change FROM aws_resource_changes c "
                f"WHERE {' AND '.join(where)} ORDER BY c.time DESC, c.id DESC LIMIT :n"
            ),
            params,
        )
    ).all()
    items = []
    for r in rows[: a.limit]:
        change = r.change if isinstance(r.change, dict) else {}
        items.append(
            {
                "time": iso(r.time),
                "kind": r.kind,
                "type": r.type,
                "resource_id": r.resource_id,
                "name": cap(r.name),
                "vpc_id": r.vpc_id,
                "account_id": r.account_id,
                "region": r.region,
                # the changed fields' names only (their values stay on the cloud page)
                "fields": sorted(str(k) for k in change)[:20],
            }
        )
    return ToolOutput(
        {"since": iso(s), "until": iso(u), "items": items},
        len(items),
        truncated=len(rows) > a.limit,
    )


# ---------------------------------------------------------------- list_infra_objects
class InfraObjectsArgs(Args):
    type: Literal["vm", "host"] = "vm"
    name: str | None = Field(default=None, max_length=100)
    power: Literal["poweredOn", "poweredOff", "suspended"] | None = None
    with_condition: bool = False
    limit: int = Field(default=50, ge=1, le=ARG_MAX)


async def list_infra_objects(ctx: ToolCtx, a: InfraObjectsArgs) -> ToolOutput:
    a = await _capped(ctx, a, OBJECTS_KEY)
    where = ["o.deleted_at IS NULL", "o.type = :t"]
    params: dict[str, Any] = {"t": a.type, "n": a.limit + 1}
    if a.name:
        where.append("o.name ILIKE :q ESCAPE '\\'")
        params["q"] = _like(a.name.strip())
    if a.power:
        where.append("o.attributes->>'power' = :p")
        params["p"] = a.power
    if a.with_condition:
        where.append("o.conditions <> '{}'::jsonb")
    rows = (
        await ctx.session.execute(
            text(
                "SELECT o.id, o.type, o.name, o.attributes, o.conditions, o.device_id, "
                "o.first_seen, o.last_seen, s.name AS source_name, h.name AS host_name "
                "FROM infra_objects o JOIN devices s ON s.id = o.source_device_id "
                "LEFT JOIN infra_objects h ON h.binding_id = o.binding_id AND h.type = 'host' "
                "AND h.ref = o.attributes->>'host_ref' "
                f"WHERE {' AND '.join(where)} ORDER BY lower(o.name), o.id LIMIT :n"
            ),
            params,
        )
    ).all()
    items = []
    for r in rows[: a.limit]:
        at = r.attributes if isinstance(r.attributes, dict) else {}
        items.append(
            {
                "id": r.id,
                "type": r.type,
                "name": cap(r.name),
                "power": at.get("power"),
                "ip": at.get("ip") if r.type == "vm" else at.get("mgmt_ip"),
                "guest_os": cap(at.get("guest_os")),
                "host": cap(r.host_name),
                "conditions": sorted((r.conditions or {}).keys()),
                "device_id": r.device_id,
                "source": cap(r.source_name),
                "first_seen": iso(r.first_seen),
                "last_seen": iso(r.last_seen),
            }
        )
    return ToolOutput({"items": items}, len(items), truncated=len(rows) > a.limit)


# ---------------------------------------------------------------- get_infra_status
class InfraStatusArgs(Args):
    device_id: int = Field(ge=1)
    since: str | None = Field(default=None, max_length=40)


async def infra_summary(ctx: ToolCtx, device_id: int, since: datetime) -> dict[str, Any]:
    """The templates applied to a device (changed since `since`?), its collection state per
    source and, for a Windows server, its OS and privilege check (`get_infra_status`, and
    [1.10.0] `get_timeline` of an infra device)."""
    bindings = (
        await ctx.session.execute(
            text(
                "SELECT id, template_id, template_version, state, created_at, updated_at "
                "FROM template_bindings WHERE device_id = :d AND schema = 2 ORDER BY id"
            ),
            {"d": device_id},
        )
    ).all()
    states = (
        await ctx.session.execute(
            text(
                "SELECT source, state, last_success_at, last_attempt_at, error_class, error, "
                "auth_failures, backoff_until FROM infra_collection_state WHERE device_id = :d "
                "ORDER BY source"
            ),
            {"d": device_id},
        )
    ).all()
    win = (
        await ctx.session.execute(
            text(
                "SELECT os_caption, os_version, privilege_state FROM infra_winrm_hosts "
                "WHERE device_id = :d"
            ),
            {"d": device_id},
        )
    ).first()
    return {
        "bindings": [
            {
                "template": b.template_id,
                "version": b.template_version,
                "paused": b.state == "paused",
                "applied_at": iso(b.created_at),
                "updated_at": iso(b.updated_at),
                "changed_since": bool(b.updated_at and b.updated_at >= since),
            }
            for b in bindings
        ],
        "collection": [
            {
                "source": s.source,
                "state": s.state,
                "last_success_at": iso(s.last_success_at),
                "last_attempt_at": iso(s.last_attempt_at),
                "error_class": s.error_class,
                "error": cap(s.error),
                "auth_failures": int(s.auth_failures or 0),
                "backoff_until": iso(s.backoff_until),
            }
            for s in states
        ],
        "windows": (
            {
                "os": cap(win.os_caption),
                "version": win.os_version,
                "privileges": win.privilege_state,
            }
            if win is not None
            else None
        ),  # fmt: skip
    }


async def get_infra_status(ctx: ToolCtx, a: InfraStatusArgs) -> ToolOutput:
    from netmon.assistant.tools import parse_time

    dev = await require_device(ctx.session, a.device_id)
    since = parse_time(a.since, "since") or (ctx.now - timedelta(days=1))
    summary = await infra_summary(ctx, dev.id, since)
    data = {
        "device": {"id": dev.id, "name": cap(dev.name)},
        "since": iso(since),
        **summary,
        "note": "Status changes and alerts in the period: get_timeline / list_events.",
    }
    return ToolOutput(data, len(summary["bindings"]) + len(summary["collection"]))


register(
    ToolDef(
        "list_cloud_resources",
        "The AWS inventory (stored; read-only): resources by type (instance, vpc, subnet, ...), "
        "VPC (id or Name), name, account, region; `added_since` (ISO time) lists those first "
        "seen since then (e.g. instances added to a VPC this week). Newest first.",
        CloudResourcesArgs,
        list_cloud_resources,
        gate=_gate_all("assistant", "aws_inventory"),
        untrusted=("name", "vpc_name"),
    )
)
register(
    ToolDef(
        "list_cloud_changes",
        "Changes the AWS inventory recorded (created / updated / deleted resources) in a range of "
        "at most 31 days (default the last 7), by VPC (id or Name), type, kind or resource id; the "
        "changed fields' names. Read-only.",
        CloudChangesArgs,
        list_cloud_changes,
        gate=_gate_all("assistant", "aws_inventory"),
        untrusted=("name",),
    )
)
register(
    ToolDef(
        "list_infra_objects",
        "The vCenter / ESXi inventory (stored; read-only): VMs or hosts by name, power state, or "
        "only those with a condition (power off unexpected, old snapshot, tools, heartbeat, guest "
        "disk), with IP, guest OS, host and the source vCenter.",
        InfraObjectsArgs,
        list_infra_objects,
        gate=_gate_all("assistant", "infra_virtualization"),
        untrusted=("name", "guest_os", "host", "source"),
    )
)
register(
    ToolDef(
        "get_infra_status",
        "A device's infrastructure monitoring (read-only): the templates applied to it (and "
        "whether one changed since `since`, default 24 h ago), the collection state per source "
        "(state, last success / attempt, error, failed sign-ins, back-off) and, for a Windows "
        "server, its OS and privilege check. Combine with get_timeline for what changed.",
        InfraStatusArgs,
        get_infra_status,
        gate=_gate_infra,
        untrusted=("error", "os"),
    )
)
