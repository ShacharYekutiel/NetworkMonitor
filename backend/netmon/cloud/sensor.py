"""[1.10 M8] The `aws_tgw_attachment` sensor (architecture § 15.2.7): the state of one transit
gateway attachment from the last inventory refresh. No AWS call: it reads the stored row.

Status: down unless `available` (channel `available` 1 / 0, down below 1); down when the
attachment is not in the inventory or was deleted. While `aws_inventory` is OFF the sensor reports
a warning that says so (never an error, never an AWS call); a refresh whose attachment call failed
makes the state a warning "may be out of date".

The check plugins get no database handle (`CheckContext`): the collector binds its runtime here
while it runs, i.e. while the feature is ON (`bind` / `unbind`, coordinator option A,
2026-12-10). Unbound = the inventory is not running = the OFF answer."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from netmon.poller.types import CheckContext, CheckResult

TYPE = "aws_tgw_attachment"
FEATURE = "aws_inventory"
ACTION = "ec2:DescribeTransitGatewayAttachments"
_rt: Any = None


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
            True, "The AWS inventory is OFF: no state to show", status_override="warning"
        )
    account = str(ctx.config.get("account_id") or "")
    att = str(ctx.config.get("attachment_id") or "")
    region = ctx.config.get("region") or None
    q = (
        "SELECT region, name, state, deleted_at FROM aws_resources WHERE type = 'tgw_attachment' "
        "AND account_id = :a AND resource_id = :r"
        + (" AND region = :g" if region else "")
        + " ORDER BY deleted_at NULLS FIRST, last_seen DESC LIMIT 1"
    )
    params = {"a": account, "r": att, **({"g": region} if region else {})}
    async with rt.sessionmaker() as s:
        row = (await s.execute(text(q), params)).mappings().first()
        st = (
            await s.execute(
                text("SELECT status FROM aws_accounts WHERE account_id = :a"), {"a": account}
            )
        ).scalar()
    if row is None:
        return CheckResult(False, f"{att} is not in the AWS inventory of account {account}")
    if row["deleted_at"] is not None:
        return CheckResult(False, f"{att} was deleted", values={"available": 0.0})
    state = str(row["state"] or "unknown")
    up = state == "available"
    label = f"{row['name']} ({att})" if row["name"] else att
    status = st if isinstance(st, dict) else (json.loads(st) if st else {})
    reg = ((status or {}).get("regions") or {}).get(row["region"]) or {}
    stale = ACTION in (reg.get("errors") or {}) or "tgw_attachment" in (reg.get("truncated") or [])
    msg = f"{label}: {state}"
    if stale:
        msg += " (may be out of date: the last inventory refresh could not read attachments)"
    if not up:  # down with the state in the message (a threshold line would hide it)
        return CheckResult(False, msg, values={"available": 0.0})
    return CheckResult(
        True, msg, values={"available": 1.0}, status_override="warning" if stale else None
    )
