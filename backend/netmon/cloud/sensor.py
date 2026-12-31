"""[1.10 M8, 1.11 stage I] The cloud resource-state sensor `cloud_resource_state` (architecture
§ 15.2.7; 1.10's `aws_tgw_attachment`, migration 0055): the state of one cloud resource from the
last inventory refresh. No cloud call: it reads the stored row.

Config: `provider` (`aws`), `resource_type` (one of `UP_STATES[provider]`), `account_id`,
`resource_id`, `location` (optional: any location of the account). Status: down unless the
state is the type's "up" state (channel `available` 1 / 0, down below 1); down when the resource
is not in the inventory or was deleted, and down with "deleted or being deleted" when the cloud
still lists it in a going-away state (`DELETED_STATES`: `devices.GONE_STATES` plus an attachment
`deleting` / `deleted`) — [1.11 cloud fixes] A: a deleted resource always says so. While
`cloud_inventory` is OFF the sensor reports a warning that says so (never an error, never a
cloud call); a refresh whose call for this type failed makes the state a warning "may be out of
date".

The check plugins get no database handle (`CheckContext`): the collector binds its runtime here
while it runs, i.e. while the feature is ON (`bind` / `unbind`, coordinator option A,
2026-12-10). Unbound = the inventory is not running = the OFF answer."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from netmon.poller.types import CheckContext, CheckResult
from netmon.services import status_codes

TYPE = "cloud_resource_state"
FEATURE = "cloud_inventory"
# provider → resource type → (the "up" state, the inventory call whose failure makes it stale)
UP_STATES: dict[str, dict[str, tuple[str, str]]] = {
    "aws": {
        "tgw_attachment": ("available", "ec2:DescribeTransitGatewayAttachments"),
        "tgw": ("available", "ec2:DescribeTransitGateways"),
        "nat_gateway": ("available", "ec2:DescribeNatGateways"),
        "instance": ("running", "ec2:DescribeInstances"),
        # [1.11] the connection's state; its tunnels' UP / DOWN is shown in the message only
        "vpn_connection": ("available", "ec2:DescribeVpnConnections"),
    }
}
NAMES = {"tgw_attachment": "attachment", "tgw": "transit gateway", "nat_gateway": "NAT gateway",
         "instance": "instance", "vpn_connection": "VPN connection"}  # fmt: skip
# [1.11 cloud fixes] A: the states in which the cloud still lists a resource that is deleted or
# being deleted (the inventory's GONE_STATES; an attachment is not a device, its own here)
DELETED_STATES: dict[str, dict[str, frozenset[str]]] = {
    "aws": {"tgw_attachment": frozenset({"deleting", "deleted"})},
}
_rt: Any = None


def deleted_states(provider: str, rtype: str) -> frozenset[str]:
    from netmon.cloud.devices import GONE_STATES

    return GONE_STATES.get(provider, {}).get(rtype, frozenset()) | DELETED_STATES.get(
        provider, {}
    ).get(rtype, frozenset())


def bind(rt: Any) -> None:
    global _rt
    _rt = rt


def unbind(rt: Any) -> None:
    """Only the runtime that holds the binding releases it."""
    global _rt
    if _rt is rt:
        _rt = None


async def run(ctx: CheckContext) -> CheckResult:
    rt = _rt
    if rt is None or not rt.features.enabled(FEATURE):
        return CheckResult(
            True, "The cloud inventory is OFF: no state to show", status_override="warning"
        )
    provider = str(ctx.config.get("provider") or "aws")
    rtype = str(ctx.config.get("resource_type") or "tgw_attachment")
    spec = UP_STATES.get(provider, {}).get(rtype)
    if spec is None:
        return CheckResult(False, f"{provider} {rtype}: not a resource with a known state")
    up_state, action = spec
    account = str(ctx.config.get("account_id") or "")
    rid = str(ctx.config.get("resource_id") or "")
    location = ctx.config.get("location") or None
    q = (
        "SELECT location, name, state, data, deleted_at FROM cloud_resources WHERE provider = :p "
        "AND type = :t AND account_id = :a AND resource_id = :r"
        + (" AND location = :g" if location else "")
        + " ORDER BY deleted_at NULLS FIRST, last_seen DESC LIMIT 1"
    )
    params = {"p": provider, "t": rtype, "a": account, "r": rid,
              **({"g": location} if location else {})}  # fmt: skip
    async with rt.sessionmaker() as s:
        row = (await s.execute(text(q), params)).mappings().first()
        st = (
            await s.execute(
                text("SELECT status FROM cloud_accounts WHERE provider = :p AND account_id = :a"),
                {"p": provider, "a": account},
            )
        ).scalar()
    if row is None:
        return CheckResult(
            False,
            status_codes.text("cloud_not_found", resource=rid, account=account),
            values={"available": 0.0},
        )
    label = f"{row['name']} ({rid})" if row["name"] else rid
    if row["deleted_at"] is not None:
        return CheckResult(
            False, status_codes.text("cloud_deleted_gone", label=label, account=account),
            values={"available": 0.0},
        )  # fmt: skip
    state = str(row["state"] or "unknown")
    if state in deleted_states(provider, rtype):
        return CheckResult(
            False, status_codes.text("cloud_deleting", label=label, state=state, account=account),
            values={"available": 0.0},
        )  # fmt: skip
    up = state == up_state
    status = st if isinstance(st, dict) else (json.loads(st) if st else {})
    reg = ((status or {}).get("regions") or {}).get(row["location"]) or {}
    stale = action in (reg.get("errors") or {}) or rtype in (reg.get("truncated") or [])
    msg = f"{label}: {state}"
    if rtype == "vpn_connection":
        msg += _tunnels(row["data"])
    if stale:
        msg += (
            f" (may be out of date: the last inventory refresh could not read "
            f"{NAMES.get(rtype, rtype)}s)"
        )
    if not up:  # down with the state in the message (a threshold line would hide it)
        return CheckResult(False, msg, values={"available": 0.0})
    return CheckResult(
        True, msg, values={"available": 1.0}, status_override="warning" if stale else None
    )


def _tunnels(data: Any) -> str:
    """[1.11] " (tunnels up: n of m)" of a VPN connection; empty when no tunnel is known."""
    d = data if isinstance(data, dict) else (json.loads(data) if data else {})
    tunnels = [t for t in (d or {}).get("tunnels") or [] if isinstance(t, dict)]
    if not tunnels:
        return ""
    up = sum(1 for t in tunnels if str(t.get("status") or "").upper() == "UP")
    return f" (tunnels up: {up} of {len(tunnels)})"
