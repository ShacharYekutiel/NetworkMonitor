"""[idea-S2] One Find for the whole system: an IP address or a name -> the devices, the vCenter
inventory (VMs and ESXi hosts), the Windows servers and the AWS inventory that match.

Read only (the stored inventory: nothing is asked of a monitored system). Each part follows its own
feature: devices always (once the search is on), VMs / hosts with `infra_virtualization`, the
Windows server mark with `infra_servers`, AWS with `cloud_inventory` ([1.11 stage D]: the two infra
areas are no longer toggles and always answer ON). The search itself is on while infrastructure is
in use or `cloud_inventory` is ON (`enabled`); otherwise the endpoint answers `409 feature_disabled`
and the Find page is exactly as before (MAC / IP over the port tables only).

An IP is matched exactly (devices.host or, for a device monitored by name, the address its ping
check last resolved the name to [1.10], a VM's guest addresses, an ESXi host's management address,
the AWS IP index); anything else is a case-insensitive substring of a name (device name / host,
object name, AWS Name tag / resource id). Each part returns at most `limit` rows (the request's,
at most the `infra_view_max_rows` setting) and says when it was cut.
"""

from __future__ import annotations

import ipaddress
from typing import Any

from sqlalchemy import text

FEATURES = ("infra_virtualization", "infra_servers", "cloud_inventory")
Q_MIN = 2
Q_MAX = 256
LIMIT_DEFAULT = 25


async def enabled(rt: Any, session: Any) -> bool:
    """[1.11 stage D] infrastructure in use (`infra_used`: the area toggles are removed) or
    `cloud_inventory` ON; otherwise `409` and the Find page searches MAC / IP exactly as before."""
    from netmon.infra.bindings.service import infra_used

    return rt.features.enabled("cloud_inventory") or await infra_used(rt, session)


def parse(q: str) -> tuple[str | None, str]:
    """(the IP address when `q` is one, the trimmed text)."""
    s = q.strip()
    try:
        return str(ipaddress.ip_address(s)), s
    except ValueError:
        return None, s


# [1.10 NET-251] a device monitored by NAME is found by the address its ping check last resolved
# the name to (the ping sensor's `state`, netmon.poller.checks.ping.resolved_state: no lookup of
# its own); only while that name is still the device's host
RESOLVED = (
    "EXISTS (SELECT 1 FROM sensors rs WHERE rs.device_id = d.id AND rs.type = 'ping' "
    "AND rs.state->>'resolved_address' = :ip AND rs.state->>'resolved_from' = d.host)"
)


def _like(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


async def _devices(session: Any, ip: str | None, q: str, limit: int, servers: bool) -> list[Any]:
    where = (
        f"(d.host = :ip OR {RESOLVED})"
        if ip
        else "(d.name ILIKE :q ESCAPE '\\' OR d.host ILIKE :q ESCAPE '\\')"
    )
    win = (
        "EXISTS (SELECT 1 FROM infra_winrm_hosts w WHERE w.device_id = d.id)"
        if servers
        else "false"
    )
    winos = (
        "(SELECT w.os_caption FROM infra_winrm_hosts w WHERE w.device_id = d.id)"
        if servers
        else "NULL"
    )
    sql = (
        f"SELECT d.id, d.name, d.host, g.name AS group_name, {win} AS windows, {winos} AS os "
        "FROM devices d LEFT JOIN groups g ON g.id = d.group_id "
        f"WHERE {where} ORDER BY lower(d.name), d.id LIMIT :lim"
    )
    return list(
        (await session.execute(text(sql), {"ip": ip, "q": _like(q), "lim": limit + 1})).all()
    )


async def _objects(session: Any, ip: str | None, q: str, limit: int) -> list[Any]:
    if ip:
        where = (
            "(o.attributes->>'ip' = :ip OR o.attributes->'ips' ? :ip "
            "OR o.attributes->>'mgmt_ip' = :ip)"
        )
    else:
        where = "o.name ILIKE :q ESCAPE '\\'"
    sql = (
        "SELECT o.id, o.type, o.name, o.attributes->>'ip' AS ip, "
        "o.attributes->>'mgmt_ip' AS mgmt_ip, "
        "o.attributes->>'power' AS power, o.device_id, o.source_device_id, "
        "s.name AS source_name FROM infra_objects o "
        "JOIN devices s ON s.id = o.source_device_id "
        f"WHERE o.deleted_at IS NULL AND o.type IN ('vm', 'host') AND {where} "
        "ORDER BY lower(o.name), o.id LIMIT :lim"
    )
    return list(
        (await session.execute(text(sql), {"ip": ip, "q": _like(q), "lim": limit + 1})).all()
    )


async def _cloud(session: Any, q: str, limit: int) -> list[Any]:
    """By name: the resources themselves (an ENI is found by its address, through its owner)."""
    sql = (
        "SELECT r.id, r.account_id, r.location AS region, r.network AS vpc_id, r.name, r.type, "
        "r.resource_id, r.state "
        "FROM cloud_resources r WHERE r.deleted_at IS NULL AND r.type <> 'eni' AND "
        "(r.name ILIKE :q ESCAPE '\\' OR r.resource_id ILIKE :q ESCAPE '\\') "
        "ORDER BY lower(COALESCE(r.name, r.resource_id)), r.id LIMIT :lim"
    )
    return list((await session.execute(text(sql), {"q": _like(q), "lim": limit + 1})).all())


def _part(rows: list[Any], limit: int, conv: Any) -> dict[str, Any]:
    return {"items": [conv(r) for r in rows[:limit]], "truncated": len(rows) > limit}


async def search(session: Any, rt: Any, q: str, limit: int) -> dict[str, Any]:
    ip, s = parse(q)
    servers = rt.features.enabled("infra_servers")
    out: dict[str, Any] = {"query": {"q": s, "ip": ip}, "parts": {}}
    out["parts"]["devices"] = _part(
        await _devices(session, ip, s, limit, servers),
        limit,
        lambda r: {
            "id": r.id,
            "name": r.name,
            "host": r.host,
            "group_name": r.group_name,
            "windows_server": bool(r.windows),
            "os": r.os,
        },
    )
    if rt.features.enabled("infra_virtualization"):
        out["parts"]["vsphere"] = _part(
            await _objects(session, ip, s, limit),
            limit,
            lambda r: {
                "id": r.id,
                "type": r.type,
                "name": r.name,
                "ip": r.ip if r.type == "vm" else r.mgmt_ip,
                "power_state": r.power,
                "device_id": r.device_id,
                "source_device_id": r.source_device_id,
                "source_name": r.source_name,
            },
        )
    if rt.features.enabled("cloud_inventory") and ip:
        # the flow views' own lookup: the instance (or load balancer, NAT, ...) behind the ENI
        import dataclasses

        from netmon.cloud import lookup
        from netmon.services.serialize import iso

        ref = (await lookup.DbLookup(rt).resolve_ips([ip])).get(ip)
        items = []
        if ref is not None:
            d = dataclasses.asdict(ref)
            d["deleted_at"] = iso(ref.deleted_at) if ref.deleted_at else None
            # the inventory row to open: the owner (an instance, ...) when it is one, else the ENI
            pk = (
                await session.execute(
                    text(
                        "SELECT id FROM cloud_resources WHERE account_id = :a AND location = :r "
                        "AND resource_id = ANY(:ids) ORDER BY (resource_id = :o) DESC, id LIMIT 1"
                    ),
                    {
                        "a": ref.account_id,
                        "r": ref.region,
                        "o": ref.owner_id or "",
                        "ids": [x for x in (ref.owner_id, ref.eni_id) if x],
                    },
                )
            ).scalar()
            d["resource_pk"] = pk
            items.append(d)
        out["parts"]["cloud"] = {"items": items, "truncated": False}
    elif rt.features.enabled("cloud_inventory"):
        out["parts"]["cloud"] = _part(
            await _cloud(session, s, limit),
            limit,
            lambda r: {
                "id": r.id,
                "account_id": r.account_id,
                "region": r.region,
                "vpc_id": r.vpc_id,
                "name": r.name,
                "type": r.type,
                "resource_id": r.resource_id,
                "state": r.state,
            },
        )
    return out
