"""[1.11 stage I] H12: the machines and gateways of the cloud inventory in the device list
(docs/design-1.11.md §10 row H12, §12.3; api.md "[1.11 stage I] Cloud devices").

Runs after each inventory refresh of an account, only while `cloud_inventory` is ON and the
setting `cloud_inventory_devices_enabled` is ON (default OFF: the device list as in 1.10). Reads
only the stored inventory (`cloud_resources`); never a cloud call, never a sensor.

- Which resources: `MACHINES[provider]` — an instance is a `vm`, a NAT gateway, a transit
  gateway or ([1.11] H12) a site-to-site VPN connection a `router` (its addresses: the tunnels'
  outside addresses). Networks, subnets, interfaces, security groups and the rest stay in the
  map and the search only. One row per resource in `cloud_devices`, keyed by (provider, account,
  location, type, resource id).
- Matching a new resource to the existing devices: a device matches by address when its `host`
  or one of its `source_addresses` is one of the resource's addresses, by name when its name
  equals the resource's name (case-insensitive). Exactly one device matching both → `joined`
  automatically. Anything else that matches (address only, name only, or more than one
  device) → `pending` with the candidates ("Matches to approve": approve = join the chosen
  candidate, reject = a device of its own). No match → a new device of its own (`created`) in the
  top-level group `GROUP_NAME` (made on first need), host = its first address (else the
  resource id), enabled, no sensor: nothing is polled until an admin adds a sensor.
- A resource no longer in the inventory (deleted, or its region / account no longer read, or in
  a state of `GONE_STATES`: an instance shutting down / terminated, a NAT gateway deleting /
  deleted / failed, a transit gateway deleting / deleted, a VPN connection deleted) →
  `gone_at` with one event; never deleted. [1.11 cloud fixes] A (a protection: always ON with
  this setting): every enabled `cloud_resource_state` sensor that watches the resource, on any
  device, is checked at once through the normal check path (`processor.persist`: the status
  change event, the alert rules, the status counts) and goes down with "deleted / not found in
  the cloud account". The linked device is paused (`enabled` false) only when it has no enabled
  sensor: a paused device discards its checks and counts as `paused`, which would hide the
  alert; a device with a sensor stays active so its down stands and stays visible (an admin
  pauses or deletes it once the deletion is handled). When the resource comes back, `gone_at`
  is cleared and one event says so; a paused device stays paused (nothing starts by itself).
- Bounded: one batch of `BATCH` resources per statement round; 2 000 instances are a few
  queries (tested)."""

from __future__ import annotations

import ipaddress
import logging
from typing import Any

from sqlalchemy import text

from netmon.cloud import texts

log = logging.getLogger("netmon.cloud.devices")

SETTING = "cloud_inventory_devices_enabled"
GROUP_NAME = "Cloud"
# provider → resource type → device kind
MACHINES: dict[str, dict[str, str]] = {
    "aws": {"instance": "vm", "nat_gateway": "router", "tgw": "router", "vpn_connection": "router"},
}
# provider → resource type → states in which the resource is going away or gone although the
# cloud still lists it for a while: treated as gone, as a resource missing from the inventory (no
# device created or joined; an existing device paused with one event). AWS API reference states:
# Instance `instanceState.name` pending | running | shutting-down | terminated | stopping |
# stopped (a stopped instance still exists: not gone); NatGateway `state` pending | failed |
# available | deleting | deleted (a failed one never becomes available); TransitGateway `state`
# pending | available | modifying | deleting | deleted; VpnConnection `state` pending |
# available | deleting | deleted.
GONE_STATES: dict[str, dict[str, frozenset[str]]] = {
    "aws": {
        "instance": frozenset({"shutting-down", "terminated"}),
        "nat_gateway": frozenset({"deleting", "deleted", "failed"}),
        "tgw": frozenset({"deleting", "deleted"}),
        "vpn_connection": frozenset({"deleted"}),
    },
}
BATCH = 500


def addresses(rtype: str, data: dict[str, Any] | None) -> list[str]:
    """The resource's interface addresses from its stored projection (valid IPs only)."""
    d = data or {}
    raw: list[Any] = []
    if rtype == "instance":
        raw = list(d.get("private_ips") or [])
    elif rtype == "nat_gateway":
        for a in d.get("addresses") or []:
            if isinstance(a, dict):
                raw += [a.get("private_ip"), a.get("public_ip")]
    elif rtype == "vpn_connection":  # [1.11] the tunnels' outside addresses
        raw = [t.get("outside_ip") for t in d.get("tunnels") or [] if isinstance(t, dict)]
    out: list[str] = []
    for v in raw:
        try:
            ip = str(ipaddress.ip_address(str(v)))
        except ValueError:
            continue
        if ip not in out:
            out.append(ip)
    return out


async def enabled(session: Any) -> bool:
    from netmon.services import settings as settings_svc

    return bool(await settings_svc.get(session, SETTING))


async def _group(session: Any) -> int:
    gid = (
        await session.execute(
            text("SELECT id FROM groups WHERE parent_id IS NULL AND name = :n ORDER BY id LIMIT 1"),
            {"n": GROUP_NAME},
        )
    ).scalar()
    if gid is not None:
        return int(gid)
    return int(
        (
            await session.execute(
                text("INSERT INTO groups (name) VALUES (:n) RETURNING id"), {"n": GROUP_NAME}
            )
        ).scalar_one()
    )


async def _candidates(session: Any, ips: list[str], name: str | None) -> tuple[set[int], set[int]]:
    by_ip: set[int] = set()
    if ips:
        rows = await session.execute(
            text(
                "SELECT id FROM devices WHERE host = ANY(CAST(:ips AS text[])) "
                "OR source_addresses && CAST(:ips AS inet[])"
            ),
            {"ips": ips},
        )
        by_ip = {int(r[0]) for r in rows}
    by_name: set[int] = set()
    if name:
        rows = await session.execute(
            text("SELECT id FROM devices WHERE lower(name) = lower(:n)"), {"n": name}
        )
        by_name = {int(r[0]) for r in rows}
    return by_ip, by_name


async def new_device(session: Any, row: dict[str, Any]) -> int:
    """A device of the resource's own (no sensor). The kind is set as discovery would (an
    instance through `infra_kind` = vm, a gateway as the detected class `router`)."""
    from netmon.models import Device

    kind = MACHINES[row["provider"]][row["type"]]
    ips = list(row.get("ips") or [])
    d = Device(
        group_id=await _group(session),
        name=(row.get("name") or row["resource_id"])[:128],
        host=(ips[0] if ips else row["resource_id"])[:255],
        description=f"{row['provider']} {row['type']} {row['resource_id']} "
        f"({row['account_id']}, {row['location']})",
        enabled=True,
        infra_kind="vm" if kind == "vm" else None,
    )
    if kind != "vm":
        d.kind, d.kind_source, d.kind_detected = kind, "discovery", kind
        d.__dict__["_netmon_kind_explicit"] = True  # netmon.links.kind.sync: set here
    session.add(d)
    await session.flush()
    return int(d.id)


async def sync_account(rt: Any, provider: str, account_id: str) -> dict[str, int]:
    """One account after its refresh. Returns the counts (created, joined, pending, gone,
    back). Never raises for the caller's refresh: errors are logged."""
    out = {"created": 0, "joined": 0, "pending": 0, "gone": 0, "back": 0}
    types = list(MACHINES.get(provider, {}))
    if not types:
        return out
    from netmon.services import events as events_svc

    events: list[Any] = []
    recheck: set[int] = set()
    async with rt.sessionmaker() as s:
        live = (
            (
                await s.execute(
                    text(
                        "SELECT location, type, resource_id, name, state, data FROM "
                        "cloud_resources "
                        "WHERE provider = :p AND account_id = :a AND type = ANY(:t) "
                        "AND deleted_at IS NULL ORDER BY location, type, resource_id"
                    ),
                    {"p": provider, "a": account_id, "t": types},
                )
            )
            .mappings()
            .all()
        )
        known = {
            (r["location"], r["type"], r["resource_id"]): r
            for r in (
                await s.execute(
                    text(
                        "SELECT id, location, type, resource_id, device_id, link, gone_at "
                        "FROM cloud_devices WHERE provider = :p AND account_id = :a"
                    ),
                    {"p": provider, "a": account_id},
                )
            ).mappings()
        }
        gone_states = GONE_STATES.get(provider, {})
        live = [r for r in live if r["state"] not in gone_states.get(r["type"], ())]
        now = rt.clock.now()
        seen: set[tuple[str, str, str]] = set()
        for i, r in enumerate(live):
            key = (r["location"], r["type"], r["resource_id"])
            seen.add(key)
            ips = addresses(r["type"], r["data"] if isinstance(r["data"], dict) else None)
            name = r["name"] or None
            k = known.get(key)
            if k is not None:
                await s.execute(
                    text(
                        "UPDATE cloud_devices SET name = :n, ips = CAST(:ips AS inet[]), "
                        "last_seen = :now, gone_at = NULL WHERE id = :id"
                    ),
                    {"n": name, "ips": ips, "now": now, "id": k["id"]},
                )
                if k["gone_at"] is not None:
                    out["back"] += 1
                    paused = await _device_paused(s, k["device_id"])
                    events.append(
                        await events_svc.add_event(
                            s, "system",
                            texts.render("back_paused" if paused else "back",
                                         type=r["type"], id=r["resource_id"])["en"],
                            device_id=k["device_id"],
                        )
                    )  # fmt: skip
                    recheck.update(await watching(s, provider, account_id, key))
                continue
            by_ip, by_name = await _candidates(s, ips, name)
            both = by_ip & by_name
            row = {"provider": provider, "account_id": account_id, "location": r["location"],
                   "type": r["type"], "resource_id": r["resource_id"], "name": name,
                   "ips": ips}  # fmt: skip
            if len(both) == 1 and len(by_ip | by_name) == 1:
                link, reason, dev, cands = "joined", None, next(iter(both)), []
            elif by_ip or by_name:
                cands = sorted(by_ip | by_name)
                reason = "ip_only" if (by_ip and not by_name and len(by_ip) == 1) else "ambiguous"
                link, dev = "pending", None
            else:
                link, reason, dev, cands = "created", None, await new_device(s, row), []
            out[link] += 1
            await s.execute(
                text(
                    "INSERT INTO cloud_devices (provider, account_id, location, type, "
                    "resource_id, name, ips, device_id, link, reason, candidates, first_seen, "
                    "last_seen) VALUES (:p, :a, :l, :t, :r, :n, CAST(:ips AS inet[]), :d, :k, "
                    ":why, CAST(:c AS integer[]), :now, :now)"
                ),
                {"p": provider, "a": account_id, "l": r["location"], "t": r["type"],
                 "r": r["resource_id"], "n": name, "ips": ips, "d": dev, "k": link,
                 "why": reason, "c": cands, "now": now},
            )  # fmt: skip
            if (i + 1) % BATCH == 0:
                await s.flush()
        for key, k in known.items():
            if key in seen or k["gone_at"] is not None:
                continue
            out["gone"] += 1
            await s.execute(
                text("UPDATE cloud_devices SET gone_at = :now WHERE id = :id"),
                {"now": now, "id": k["id"]},
            )
            sensors = await watching(s, provider, account_id, key)
            recheck.update(sensors)
            # [1.11 cloud fixes] A: a device whose sensors would show the deletion stays active
            keep = k["device_id"] is not None and await _has_sensor(s, k["device_id"])
            if k["device_id"] is not None and not keep:
                await s.execute(
                    text("UPDATE devices SET enabled = false WHERE id = :d"), {"d": k["device_id"]}
                )
            code = "gone_kept" if keep else ("gone_paused" if k["device_id"] else "gone")
            events.append(
                await events_svc.add_event(
                    s, "system", texts.render(code, type=key[1], id=key[2])["en"],
                    device_id=k["device_id"],
                )
            )  # fmt: skip
        await s.commit()
    if events:
        events_svc.published(rt, events)
    if recheck:
        await check_now(rt, sorted(recheck))
    return out


async def watching(
    session: Any, provider: str, account_id: str, key: tuple[str, str, str]
) -> set[int]:
    """[1.11 cloud fixes] A: the enabled `cloud_resource_state` sensors (any device) that watch
    the resource `key` = (location, type, resource_id) of the account (a sensor without a
    location watches it in any location)."""
    location, rtype, rid = key
    rows = await session.execute(
        text(
            "SELECT id FROM sensors WHERE type = 'cloud_resource_state' AND enabled "
            "AND coalesce(nullif(config->>'provider', ''), 'aws') = :p "
            "AND config->>'resource_type' = :t AND config->>'account_id' = :a "
            "AND config->>'resource_id' = :r "
            "AND coalesce(nullif(config->>'location', ''), :g) = :g"
        ),
        {"p": provider, "t": rtype, "a": account_id, "r": rid, "g": location},
    )
    return {int(x[0]) for x in rows}


async def _has_sensor(session: Any, device_id: int) -> bool:
    return bool(
        (
            await session.execute(
                text("SELECT EXISTS (SELECT 1 FROM sensors WHERE device_id = :d AND enabled)"),
                {"d": device_id},
            )
        ).scalar()
    )


async def _device_paused(session: Any, device_id: int | None) -> bool:
    if device_id is None:
        return False
    on = (
        await session.execute(text("SELECT enabled FROM devices WHERE id = :d"), {"d": device_id})
    ).scalar()
    return on is False


async def check_now(rt: Any, sensor_ids: list[int]) -> None:
    """Run these sensors' checks now, each as the scheduler / "Run now" does (`execute_check` +
    `persist`: status, status-change event, alerts). A paused sensor or device is skipped; a
    failure is logged, never raised (the refresh goes on)."""
    from netmon.models import Device, Sensor
    from netmon.poller.processor import execute_check, persist
    from netmon.services.sensors import build_context, effective_paused

    for sid in sensor_ids:
        try:
            async with rt.sessionmaker() as s:
                sensor = await s.get(Sensor, sid)
                device = await s.get(Device, sensor.device_id) if sensor is not None else None
                if sensor is None or device is None or effective_paused(sensor, device):
                    continue
                ctx = await build_context(s, sensor, device)
            raw, duration, checked_at = await execute_check(ctx, getattr(rt, "semaphore", None))
            await persist(rt, sid, raw, duration, checked_at)
        except Exception:  # noqa: BLE001
            log.exception("Check of cloud sensor %s after an inventory change failed", sid)


async def after_put(rt: Any, before: dict[str, Any], after: dict[str, Any]) -> list[int]:
    """[1.11 cloud fixes] C: the setting turned ON → every enabled account is refreshed now
    (the existing "refresh now" queue: read-only, as the timed refresh), so the machines and
    gateways appear without waiting for the interval. Returns the accounts queued."""
    if before.get(SETTING) or not after.get(SETTING):
        return []
    collector = getattr(rt, "cloud", None)
    if collector is None or not getattr(collector, "on", False):
        return []  # cloud_inventory OFF: nothing runs (turning it ON refreshes anyway)
    from netmon.cloud import accounts as accts

    async with rt.sessionmaker() as s:
        ids = [int(r["id"]) for r in await accts.list_rows(s) if r["enabled"]]
    for i in ids:
        collector.request(i)
    return ids


def row_out(r: Any, devices: dict[int, str]) -> dict[str, Any]:
    return {
        "id": int(r["id"]),
        "provider": r["provider"],
        "account_id": r["account_id"],
        "location": r["location"],
        "type": r["type"],
        "kind": MACHINES.get(r["provider"], {}).get(r["type"]),
        "resource_id": r["resource_id"],
        "name": r["name"],
        "ips": [str(x) for x in (r["ips"] or [])],
        "device_id": r["device_id"],
        "device_name": devices.get(int(r["device_id"])) if r["device_id"] is not None else None,
        "link": r["link"],
        "reason": r["reason"],
        "candidates": [
            {"id": int(c), "name": devices.get(int(c))} for c in (r["candidates"] or [])
        ],
        "gone": r["gone_at"] is not None,
        "first_seen": r["first_seen"],
        "last_seen": r["last_seen"],
        "decided_by": r["decided_by"],
        "decided_at": r["decided_at"],
    }
