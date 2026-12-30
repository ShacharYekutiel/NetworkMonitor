"""[idea-S6] Read-only assistant tools over the AWS inventory and the infrastructure areas (api.md
§ [3b] Tools): `list_cloud_resources`, `list_cloud_changes`, `list_infra_objects`,
`get_infra_status`.

Each is offered only while the assistant and its own feature are ON (the AWS inventory:
`cloud_inventory`; VMs / ESXi hosts: `infra_virtualization`; a device's infrastructure status: any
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
                "SELECT resource_id FROM cloud_resources WHERE type = 'vpc' AND "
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
        where.append("(r.network = ANY(:vpcs) OR (r.type = 'vpc' AND r.resource_id = ANY(:vpcs)))")
        params["vpcs"] = vpcs
    for col, val in (("type", a.type), ("account_id", a.account_id), ("location", a.region)):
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
                "SELECT r.id, r.type, r.resource_id, r.name, r.network AS vpc_id, v.name AS "
                "vpc_name, r.account_id, r.location AS region, r.state, r.first_seen, r.last_seen, "
                "r.deleted_at FROM cloud_resources r LEFT JOIN cloud_resources v ON v.type = 'vpc' "
                "AND v.account_id = r.account_id AND v.location = r.location "
                "AND v.resource_id = r.network "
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
        where.append("(c.network = ANY(:vpcs) OR (c.type = 'vpc' AND c.resource_id = ANY(:vpcs)))")
        params["vpcs"] = vpcs
    for col, val in (("type", a.type), ("kind", a.kind), ("resource_id", a.resource_id)):
        if val is not None:
            where.append(f"c.{col} = :{col}")
            params[col] = val
    rows = (
        await ctx.session.execute(
            text(
                "SELECT c.time, c.kind, c.type, c.resource_id, c.name, c.network AS vpc_id, "
                "c.account_id, c.location AS region, c.change FROM cloud_resource_changes c "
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


# [1.10 NET-252] the explicit collection status of an infra device: "what changed on server X"
# gave sensor states but never said whether the server is still being collected. A source whose
# last success is older than STALE_FACTOR x its shortest sensor interval (at least STALE_MIN_S;
# DEFAULT_INTERVAL_S without a sensor: a facts-only query runs hourly) is stale.
STALE_FACTOR = 3
STALE_MIN_S = 600
DEFAULT_INTERVAL_S = 3600
_RANK = {"failing": 3, "stale": 2, "not_collected": 1, "collecting": 0}


def _source_status(
    source: str,
    row: Any,
    interval_s: int,
    paused: bool,
    now: datetime,
) -> dict[str, Any]:
    """One source's `{source, status, reason, since, last_success_at, stale_after_s}`; codes and
    times only (never the collector's error text)."""
    last = iso(row.last_success_at) if row is not None else None
    out: dict[str, Any] = {
        "source": source,
        "status": "collecting",
        "reason": None,
        "since": None,
        "last_success_at": last,
        "stale_after_s": max(STALE_MIN_S, STALE_FACTOR * interval_s),
    }
    if paused:
        out.update(status="not_collected", reason="paused")
    elif row is None:
        out.update(status="not_collected", reason="not_collected_yet")
    elif row.state == "disabled":
        out.update(status="not_collected", reason="disabled")
    elif row.state == "blocked":
        out.update(status="not_collected", reason=row.error_class or "blocked")
    elif row.state in ("failed", "backoff"):
        out.update(status="failing", reason=row.error_class or "unknown", since=last)
        if row.state == "backoff" and row.backoff_until is not None and row.backoff_until > now:
            out["paused_until"] = iso(row.backoff_until)
    elif row.last_success_at is None or (
        (now - row.last_success_at).total_seconds() > out["stale_after_s"]
    ):
        out.update(status="stale", since=last)
    return out


def _status_text(s: dict[str, Any]) -> str:
    st, src = s["status"], s["source"]
    if st == "collecting":
        return f"{src} collecting (last success {s['last_success_at']})"
    if st == "stale":
        return f"{src} stale since {s['since'] or 'never (no success yet)'}"
    if st == "failing":
        text_ = f"{src} failing ({s['reason']}; last success {s['since'] or 'never'}"
        if s.get("paused_until"):
            text_ += f"; retry paused until {s['paused_until']}"
        return text_ + ")"
    return f"{src} not collected ({s['reason']})"


async def collection_status(
    ctx: ToolCtx, device_id: int, bindings: list[Any], states: list[Any]
) -> dict[str, Any] | None:
    """`{status, line, sources}`: collecting / stale since T / failing (reason code) / not
    collected, per source and overall (the worst), for the model to state; None for a device
    without bindings and collection state."""
    if not bindings and not states:
        return None
    ivals = {
        int(r.b): int(r.i)
        for r in (
            await ctx.session.execute(
                text(
                    "SELECT config->>'binding_id' AS b, min(interval_s) AS i FROM sensors "
                    "WHERE device_id = :d AND enabled AND jsonb_typeof(config->'binding_id') "
                    "= 'number' GROUP BY 1"
                ),
                {"d": device_id},
            )
        ).all()
    }
    by_source: dict[str, list[Any]] = {}
    for b in bindings:
        for src in b.sources or []:
            by_source.setdefault(src, []).append(b)
    rows = {s.source: s for s in states}
    out = []
    for src in sorted({*rows, *by_source}):
        bs = by_source.get(src, [])
        known = [ivals[b.id] for b in bs if b.id in ivals]
        paused = bool(bs) and all(b.state == "paused" for b in bs)
        interval = min(known) if known else DEFAULT_INTERVAL_S
        out.append(_source_status(src, rows.get(src), interval, paused, ctx.now))
    if not out:  # bindings whose snapshot names no source, nothing collected yet
        out.append(
            {
                "source": "all",
                "status": "not_collected",
                "reason": "not_collected_yet",
                "since": None,
                "last_success_at": None,
                "stale_after_s": None,
            }
        )
    worst = max(out, key=lambda x: _RANK[x["status"]])["status"]
    line = "Collection status: " + "; ".join(_status_text(x) for x in out) + "."
    return {"status": worst, "line": line, "sources": out}


async def infra_summary(ctx: ToolCtx, device_id: int, since: datetime) -> dict[str, Any]:
    """The templates applied to a device (changed since `since`?), its collection state per
    source and, for a Windows server, its OS and privilege check (`get_infra_status`, and
    [1.10.0] `get_timeline` of an infra device)."""
    bindings = (
        await ctx.session.execute(
            text(
                "SELECT id, template_id, template_version, state, created_at, updated_at, "
                # [1.10 NET-252] the collector sources its queries use (resolve.sources)
                "ARRAY(SELECT DISTINCT q->>'source' FROM jsonb_array_elements(CASE WHEN "
                "jsonb_typeof(resolved->'queries') = 'array' THEN resolved->'queries' ELSE "
                "'[]'::jsonb END) q WHERE q->>'source' IS NOT NULL) AS sources "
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
        "collection_status": await collection_status(ctx, device_id, list(bindings), list(states)),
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
        "note": "Status changes and alerts in the period: get_timeline / list_events. State "
        "the collection status (collection_status.line) in the answer.",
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
        gate=_gate_all("assistant", "cloud_inventory"),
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
        gate=_gate_all("assistant", "cloud_inventory"),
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
