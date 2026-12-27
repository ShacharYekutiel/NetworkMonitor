"""[1.11 stage D] Exchange management cmdlets (option B) as a per-sensor risk acceptance
(docs/design-1.11.md §7 row D; api.md § [1.11 stage D] "Management cmdlets: risk acceptance").

In 1.10 option B needed three switches: the `infra_applications` area, the global
`infra_mgmt_cmdlets` toggle and the organisation's opt-in on the Exchange card. 1.11 removes the
two toggles and the card (owner H1, H6); what stays is one decision where the risk is taken: the
device's **PowerShell collection** sensor (the collection-status sensor of the `psrp` source,
`config = {binding_id: null, query: "collector.status", source: "psrp"}`), on a device with an
`exchange_org` link. While the risk is accepted on that sensor the organisation's cmdlet queries
run (still behind the privilege check, `infra_block_excess_privileges`); without it they do not,
and their sensors read "Management cmdlets are off" as in 1.10.

Migration 0053 accepts it (`origin = 'upgrade'`) exactly where option B ran in 1.10 (both toggles
ON and the organisation opted in), so nothing starts or stops on upgrade. The 1.10 opt-in column
(`infra_exchange_orgs.cmdlets_opt_in`) is no longer read or written (kept for a downgrade)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

RISK = "mgmt_cmdlets"
TEMPLATE = "exchange_org"
SOURCE = "psrp"
STATUS_QUERY = "collector.status"


async def _exists(session: Any) -> bool:
    return bool(
        (
            await session.execute(text("SELECT to_regclass('sensor_risk_acceptances') IS NOT NULL"))
        ).scalar()
    )


async def accepted_bindings(session: Any) -> set[int]:
    """The `exchange_org` links whose device's PowerShell collection sensor has the risk
    accepted (the collector's option-B gate)."""
    if not await _exists(session):
        return set()
    rows = await session.execute(
        text(
            "SELECT b.id FROM template_bindings b "
            "JOIN sensors s ON s.device_id = b.device_id "
            "AND s.config->>'query' = :q AND s.config->>'source' = :src "
            "JOIN sensor_risk_acceptances a ON a.sensor_id = s.id AND a.risk = :risk "
            "WHERE b.template_id = :t"
        ),
        {"q": STATUS_QUERY, "src": SOURCE, "risk": RISK, "t": TEMPLATE},
    )
    return {int(r.id) for r in rows}


async def applies(session: Any, sensor: Any) -> bool:
    """The sensor is a PowerShell collection sensor on a device with an `exchange_org` link."""
    cfg = sensor.config or {}
    if cfg.get("query") != STATUS_QUERY or cfg.get("source") != SOURCE:
        return False
    return bool(
        (
            await session.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM template_bindings "
                    "WHERE device_id = :d AND template_id = :t)"
                ),
                {"d": int(sensor.device_id), "t": TEMPLATE},
            )
        ).scalar()
    )


async def state(session: Any, sensor: Any) -> dict[str, Any]:
    """`RiskAcceptance` of one sensor."""
    from netmon.services.serialize import iso

    row = None
    if await _exists(session):
        row = (
            await session.execute(
                text(
                    "SELECT a.origin, a.accepted_at, COALESCE(u.username, a.accepted_by_name) "
                    "AS by_name FROM sensor_risk_acceptances a "
                    "LEFT JOIN users u ON u.id = a.accepted_by "
                    "WHERE a.sensor_id = :s AND a.risk = :risk"
                ),
                {"s": int(sensor.id), "risk": RISK},
            )
        ).first()
    return {
        "sensor_id": int(sensor.id),
        "risk": RISK,
        "applies": await applies(session, sensor),
        "accepted": row is not None,
        "origin": row.origin if row is not None else None,
        "accepted_at": iso(row.accepted_at) if row is not None else None,
        "accepted_by": row.by_name if row is not None else None,
    }


async def set_accepted(session: Any, sensor: Any, accepted: bool, user: Any) -> bool:
    """Accept or withdraw. True when something changed."""
    if accepted:
        res = await session.execute(
            text(
                "INSERT INTO sensor_risk_acceptances "
                "(sensor_id, risk, accepted_by, accepted_by_name, origin) "
                "VALUES (:s, :risk, :u, :n, 'user') ON CONFLICT (sensor_id, risk) DO NOTHING"
            ),
            {
                "s": int(sensor.id),
                "risk": RISK,
                "u": getattr(user, "id", None),
                "n": getattr(user, "username", None),
            },
        )
    else:
        res = await session.execute(
            text("DELETE FROM sensor_risk_acceptances WHERE sensor_id = :s AND risk = :risk"),
            {"s": int(sensor.id), "risk": RISK},
        )
    return bool(res.rowcount)


async def device_items(session: Any, device_id: int) -> list[dict[str, Any]]:
    """The device's sensors a risk acceptance applies to, with their state (the rows the
    frontend shows; empty for any other device)."""
    from sqlalchemy import select

    from netmon.models import Sensor

    rows = (
        (
            await session.execute(
                select(Sensor).where(
                    Sensor.device_id == int(device_id),
                    Sensor.config["query"].astext == STATUS_QUERY,
                    Sensor.config["source"].astext == SOURCE,
                )
            )
        )
        .scalars()
        .all()
    )
    out = []
    for s in rows:
        st = await state(session, s)
        if st["applies"]:
            out.append({**st, "sensor_name": s.name})
    return out
