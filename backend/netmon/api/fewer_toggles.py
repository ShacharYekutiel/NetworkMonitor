"""[1.11 stage D] Fewer toggles, only what the device needs (docs/design-1.11.md §5, §7 row D;
api.md § [1.11 stage D]).

- `GET /api/infra/protections` (admin): the 8 protections (13 -> 8, owner H2) with the old keys
  each merged one replaces and the per-area exceptions the upgrade recorded;
  `DELETE /api/infra/protections/{key}/exceptions/{area}` (admin) ends one exception (the
  merged value then applies to that area). Exceptions are never created here.
- `GET` / `PUT /api/sensors/{id}/risk-acceptance`: the Exchange management cmdlets as a
  risk accepted on the device's PowerShell collection sensor (netmon.infra.exchange.acceptance).
- `GET /api/devices/{id}/sections` (viewer): what the device has, so the device page shows a tab,
  a row or a server card only when there is matching data, and server cards by link (not by
  kind); plus the links and sensors the upgrade paused (netmon.infra.holds).

No response carries a credential or a secret."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, not_found
from netmon.services import audit
from netmon.services import settings as settings_svc

router = APIRouter()

# the 8 protections in the order of design §5 (key -> default)
PROTECTIONS: tuple[tuple[str, bool], ...] = (
    ("infra_user_sql_allowed", False),
    ("templates_auto_upgrade", False),
    ("infra_auth_backoff_enabled", True),
    ("infra_unknown_on_collection_failure", True),
    ("infra_maintenance_follows_host", True),
    ("infra_block_excess_privileges", True),
    ("infra_encrypted_transport_only", True),
    ("infra_ntlm_allowed", False),
)
# the server card a link's template shows on the device page (by link, not by kind); the
# SQL Server, Exchange and SharePoint cards are removed in 1.11 (owner H1): their links show
# their sensors on the generic device page
CARDS: dict[str, str] = {
    "vmware_vcenter": "vmware",
    "vmware_esxi_host": "vmware",
    "netapp_ontap": "ontap",
    "windows_failover_cluster": "failover_cluster",
    "windows_server": "windows",
}


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RiskIn(_In):
    accepted: bool
    confirm: Literal["accept_risk"] | None = None


# ---------------------------------------------------------------- protections
async def _protections(session: Any) -> list[dict[str, Any]]:
    from netmon.services.serialize import iso

    exc: dict[str, list[dict[str, Any]]] = {}
    if await settings_svc.protection_exceptions(session):
        for r in await session.execute(
            text(
                "SELECT key, area, from_key, created_at FROM protection_exceptions "
                "ORDER BY key, area"
            )
        ):
            exc.setdefault(r.key, []).append(
                {"area": r.area, "from_key": r.from_key, "since": iso(r.created_at)}
            )
    out = []
    for key, default in PROTECTIONS:
        out.append(
            {
                "key": key,
                "value": bool(await settings_svc.get(session, key)),
                "default": default,
                "merged_from": [
                    old for old, (m, _a) in settings_svc.MERGED_PROTECTIONS.items() if m == key
                ],
                "areas": [a for _o, (m, a) in settings_svc.MERGED_PROTECTIONS.items() if m == key],
                "exceptions": exc.get(key, []),
            }
        )
    return out


@router.get("/api/infra/protections")
async def get_protections(_: Admin, session: DB) -> dict[str, Any]:
    return {"items": await _protections(session)}


@router.delete("/api/infra/protections/{key}/exceptions/{area}")
async def end_exception(
    key: str, area: str, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    if (key, area) not in await settings_svc.protection_exceptions(session):
        raise not_found("Protection exception")
    got = (
        await session.execute(
            text(
                "DELETE FROM protection_exceptions WHERE key = :k AND area = :a RETURNING from_key"
            ),
            {"k": key, "a": area},
        )
    ).first()
    if got is None:  # ended by a concurrent request
        raise not_found("Protection exception")
    await audit.record(
        session,
        ctx,
        "protection_exception.delete",
        audit.entity("setting", None, key),
        {"area": [area, None], "from_key": [got.from_key, None]},
    )
    from netmon.services.events import add_event

    ev = await add_event(
        session,
        "system",
        f"Protection {key} now applies to {area} too (the exception kept from 1.10 was ended "
        f"by {user.username})",
    )
    items = await _protections(session)
    await session.commit()
    from netmon.services import events as events_svc

    events_svc.published(rt, [ev])
    collector = getattr(rt, "infra_collector", None)
    if collector is not None:
        await collector.settings_changed()
    return {"items": items}


# ---------------------------------------------------------------- risk acceptance
async def _sensor(session: Any, sensor_id: int) -> Any:
    from netmon.models import Sensor

    s = await session.get(Sensor, sensor_id)
    if s is None:
        raise not_found("Sensor")
    return s


@router.get("/api/sensors/{sensor_id}/risk-acceptance")
async def get_risk(sensor_id: int, _: Viewer, session: DB) -> dict[str, Any]:
    from netmon.infra.exchange import acceptance

    return await acceptance.state(session, await _sensor(session, sensor_id))


@router.put("/api/sensors/{sensor_id}/risk-acceptance")
async def put_risk(
    sensor_id: int, body: RiskIn, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.infra.exchange import acceptance

    s = await _sensor(session, sensor_id)
    if not await acceptance.applies(session, s):
        raise ApiError(
            422,
            "risk_not_applicable",
            "This sensor is not the PowerShell collection sensor of an Exchange organisation",
            [{"loc": ["path", "sensor_id"], "msg": "not applicable", "type": "value_error"}],
        )
    if body.accepted and body.confirm != "accept_risk":
        raise ApiError(
            422,
            "confirm_required",
            "Accepting the risk needs confirm: accept_risk",
            [{"loc": ["body", "confirm"], "msg": "accept_risk required", "type": "value_error"}],
        )
    changed = await acceptance.set_accepted(session, s, body.accepted, user)
    if changed:
        await audit.record(
            session,
            ctx,
            "sensor.risk_accept" if body.accepted else "sensor.risk_withdraw",
            audit.entity("sensor", s.id, s.name, device_id=s.device_id),
            {"risk": [None, acceptance.RISK]},
        )
    out = await acceptance.state(session, s)
    await session.commit()
    if changed:  # the collector re-reads its plan with the new gate
        from netmon.infra.bindings import service as svc

        for bid in await _org_links(session, s.device_id):
            svc.collector_changed(rt, bid)
    return out


async def _org_links(session: Any, device_id: int) -> list[int]:
    from netmon.infra.exchange import acceptance

    rows = await session.execute(
        text("SELECT id FROM template_bindings WHERE device_id = :d AND template_id = :t"),
        {"d": device_id, "t": acceptance.TEMPLATE},
    )
    return [int(r.id) for r in rows]


# ---------------------------------------------------------------- device sections
async def _exists(session: Any, sql: str, device_id: int) -> bool:
    return bool((await session.execute(text(f"SELECT EXISTS ({sql})"), {"d": device_id})).scalar())


@router.get("/api/devices/{device_id}/sections")
async def device_sections(device_id: int, _: Viewer, session: DB) -> dict[str, Any]:
    from netmon.infra import holds
    from netmon.infra.exchange import acceptance
    from netmon.models import Device

    if await session.get(Device, device_id) is None:
        raise not_found("Device")
    links = (
        await session.execute(
            text(
                "SELECT id, schema, template_id, state, via_binding_id, "
                "jsonb_typeof(resolved->'views') = 'array' "
                "AND jsonb_array_length(resolved->'views') > 0 AS has_views "
                "FROM template_bindings WHERE device_id = :d ORDER BY id"
            ),
            {"d": device_id},
        )
    ).all()
    held = await holds.held_bindings(session)
    tabs = {
        "ports": await _exists(
            session, "SELECT 1 FROM switch_ports WHERE device_id = :d", device_id
        ),
        "logs": await _exists(
            session, "SELECT 1 FROM syslog_messages WHERE device_id = :d", device_id
        )
        or await _exists(session, "SELECT 1 FROM traps WHERE device_id = :d", device_id),
        "config": await _exists(
            session, "SELECT 1 FROM config_versions WHERE device_id = :d", device_id
        ),
        "templates": bool(links),
        "discovery": await _exists(
            session,
            "SELECT 1 FROM discovery_rules r JOIN template_bindings b ON b.id = r.link_id "
            "WHERE b.device_id = :d",
            device_id,
        ),
        "views": any(bool(r.has_views) for r in links if r.schema == 2),
        "winlogs": await _exists(
            session, "SELECT 1 FROM infra_winrm_hosts WHERE device_id = :d", device_id
        ),
    }
    cards = [
        {
            "card": CARDS[r.template_id],
            "link_id": int(r.id),
            "template_id": r.template_id,
            "state": r.state,
            "paused_reason": holds.HELD_REASON if r.id in held and r.state == "paused" else None,
        }
        for r in links
        if r.schema == 2 and r.template_id in CARDS
    ]
    return {
        "device_id": device_id,
        "tabs": tabs,
        "cards": cards,
        "holds": await holds.device_holds(session, device_id),
        "risk_acceptances": await acceptance.device_items(session, device_id),
    }
