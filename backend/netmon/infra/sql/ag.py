"""[infra-S5] S5-09 Always On availability-group service devices (owner item 22; data-model
§ [infra-S5] Relations, AG devices; architecture § IT.10.9).

- **Offers**: a bound replica's `ag_listeners` rows (each collection, and the bind preview) give
  `[{"ag", "listener"}]`. An AG that is already a device is not offered: the replica is linked
  to it at once (`member_of` replica device → AG device, source `db`, `binding_id` = the
  replica's `mssql_instance` binding) — **a replica bound later joins automatically**. The
  other AGs stay in the replica's `infra_sql_sources.ag_offers`.
- **Create** (`create_device`, `POST /api/infra/sql/{binding_id}/ag/{ag}/device`, admin; or
  automatically after a collection while `infra_sql_ag_device_auto` is ON, actor `system`, one
  `infra_sync` event): a device (`infra_kind = service`, host = the listener DNS name unless
  given, name = the AG name), the **non-collecting** marker binding `mssql_ag` (params `ag`,
  `listener`; no query, no collection-status sensor) so `scope=service` views and dashboards
  address it, and `member_of` from every replica device whose binding offers that AG. The
  offer is removed from those rows.
- **Never a connection to the listener**: nothing here opens a session, and the marker binding
  has no query (no job is ever planned for the AG device). The AG-wide views are the members'
  rows (`scope=service`).
- **Gone**: an AG no longer reported by a replica unlinks that replica; when no replica is left,
  one `infra_sync` event — the device is kept (never deleted automatically).

The AG device's identity is the marker binding's `params.ag` (AG names are unique within a
Windows cluster; across clusters the first device of that name is used — reversible)."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import text

from netmon.infra import event_texts

log = logging.getLogger("netmon.infra.sql")
MARKER = "mssql_ag"
AG_NAME_MAX = 128


async def devices_by_ag(session: Any) -> dict[str, dict[str, Any]]:
    """lower(AG name) → `{"device_id", "host", "binding_id", "ag"}` of the AG devices."""
    rows = await session.execute(
        text(
            "SELECT b.id, b.device_id, b.params->>'ag' AS ag, d.host FROM template_bindings b "
            "JOIN devices d ON d.id = b.device_id WHERE b.template_id = :m "
            "AND b.params->>'ag' IS NOT NULL ORDER BY b.id"
        ),
        {"m": MARKER},
    )
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        out.setdefault(
            str(r.ag).lower(),
            {"device_id": int(r.device_id), "host": r.host, "binding_id": int(r.id), "ag": r.ag},
        )
    return out


async def devices_by_host(session: Any) -> dict[str, int]:
    """For the bind preview's `ag_offers[].device_id`: lower(AG name) → AG device id."""
    return {k: v["device_id"] for k, v in (await devices_by_ag(session)).items()}


async def memberships(session: Any, binding_ids: Sequence[int]) -> dict[int, list[dict[str, Any]]]:
    """replica binding id → `[{"ag", "device_id", "listener"}]` (its `member_of` AG devices)."""
    if not binding_ids:
        return {}
    rows = await session.execute(
        text(
            "SELECT r.binding_id, r.to_device_id, d.host, m.params->>'ag' AS ag, "
            "m.params->>'listener' AS listener FROM infra_relations r "
            "JOIN devices d ON d.id = r.to_device_id "
            "LEFT JOIN template_bindings m ON m.device_id = r.to_device_id "
            "AND m.template_id = :m "
            "WHERE r.source = 'db' AND r.kind = 'member_of' AND r.binding_id = ANY(:b) "
            "ORDER BY r.binding_id, m.params->>'ag', r.to_device_id"
        ),
        {"m": MARKER, "b": list(binding_ids)},
    )
    out: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(int(r.binding_id), []).append(
            {"ag": r.ag, "device_id": int(r.to_device_id), "listener": r.listener or r.host}
        )
    return out


async def _link(session: Any, replica_binding_id: int, ag_device_id: int) -> bool:
    """`member_of` replica device → AG device (idempotent). True when a row was added."""
    res = await session.execute(
        text(
            "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, binding_id) "
            "SELECT b.device_id, 'member_of', :a, 'db', b.id FROM template_bindings b "
            "WHERE b.id = :b AND b.device_id <> :a ON CONFLICT DO NOTHING"
        ),
        {"a": ag_device_id, "b": replica_binding_id},
    )
    return bool(res.rowcount)


async def after_collection(
    session: Any, rt: Any, binding_id: int, dev: Any, offers: Sequence[Mapping[str, Any]]
) -> None:
    """A replica's `ag_listeners` rows of one collection (in the writer's transaction): link it
    to the AG devices that exist, keep the rest as offers, unlink AGs it no longer reports
    (one `infra_sync` event when an AG device has no replica left). With
    `infra_sql_ag_device_auto` ON the offers become devices right away (actor `system`)."""
    from netmon.infra.sql import store
    from netmon.services import settings as settings_svc

    known = await devices_by_ag(session)
    names = {str(o["ag"]).lower() for o in offers}
    remaining: list[dict[str, Any]] = []
    changed = False
    for o in offers:
        k = known.get(str(o["ag"]).lower())
        if k is not None:
            changed = await _link(session, binding_id, k["device_id"]) or changed
        else:
            remaining.append({"ag": o["ag"], "listener": o.get("listener")})
    gone = [
        m
        for m in (await memberships(session, [binding_id])).get(binding_id, [])
        if (m["ag"] or "").lower() not in names
    ]
    for m in gone:
        await _unlink(session, rt, binding_id, m)
        changed = True
    auto = bool(await settings_svc.get(session, "infra_sql_ag_device_auto"))
    if auto and remaining:
        from netmon.services import audit

        actx = audit.AuditCtx.system(rt)
        for o in [o for o in remaining if o.get("listener")]:  # no listener: offered only
            try:
                async with session.begin_nested():  # a refusal keeps the writer's batch
                    out = await _create(session, rt, actx, binding_id, o["ag"],
                                        o.get("listener"), group_id=int(dev.group_id),
                                        host=None, automatic=True)  # fmt: skip
            except Exception as exc:  # noqa: BLE001 - stays offered; the admin can confirm
                log.warning("AG device %s not created automatically: %s", o["ag"],
                            type(exc).__name__)  # fmt: skip
                out = None
            if out is not None:
                remaining = [x for x in remaining if x is not o]
                changed = True
    await store.store_offers(session, binding_id, remaining)
    if changed:
        _pending(rt)["frames"].add(binding_id)  # sent after the writer's commit


async def _unlink(session: Any, rt: Any, binding_id: int, m: Mapping[str, Any]) -> None:
    from netmon.services import events as events_svc

    await session.execute(
        text(
            "DELETE FROM infra_relations WHERE binding_id = :b AND to_device_id = :a "
            "AND kind = 'member_of' AND source = 'db'"
        ),
        {"b": binding_id, "a": m["device_id"]},
    )
    left = (
        await session.execute(
            text(
                "SELECT count(*) FROM infra_relations WHERE to_device_id = :a "
                "AND kind = 'member_of' AND source = 'db'"
            ),
            {"a": m["device_id"]},
        )
    ).scalar_one()
    if left:
        return
    d = (
        await session.execute(
            text("SELECT id, name, group_id FROM devices WHERE id = :a"), {"a": m["device_id"]}
        )
    ).first()
    if d is None:
        return
    ev = await events_svc.add_event(
        session,
        "infra_sync",
        event_texts.render("infra_sync", "ag_gone", ag=m["ag"])["en"],
        device_id=int(d.id),
        device_name=d.name,
        group_id=d.group_id,
    )
    _publish_later(rt, [ev])


def _pending(rt: Any) -> dict[str, Any]:
    """What the writer's transaction gathered for after its commit (`flush_events`)."""
    pending = getattr(rt, "_infra_sql_pending", None)
    if pending is None:
        pending = {"events": [], "frames": set()}
        try:
            rt._infra_sql_pending = pending  # noqa: SLF001
        except AttributeError:
            pass
    return pending


def _publish_later(rt: Any, evs: list[Any]) -> None:
    _pending(rt)["events"].extend(evs)


def flush_events(rt: Any) -> None:
    """After the writer's commit: publish the AG events and frames gathered meanwhile."""
    from netmon.services import events as events_svc

    pending = getattr(rt, "_infra_sql_pending", None)
    if not pending:
        return
    evs, frames = list(pending["events"]), sorted(pending["frames"])
    pending["events"].clear()
    pending["frames"].clear()
    if evs:
        events_svc.published(rt, evs)
    _frames(rt, frames)


def _frames(rt: Any, binding_ids: Sequence[int]) -> None:
    hub = getattr(rt, "hub", None)
    if hub is None:
        return
    for bid in binding_ids:
        hub.broadcast(
            "config.changed",
            {"entity": "infra_sql_source", "id": bid, "action": "updated"},
            admin_only=True,
        )


async def _offering_bindings(session: Any, ag: str) -> list[Any]:
    """The `mssql_instance` bindings whose stored offers name `ag` (case-insensitive)."""
    return list(
        (
            await session.execute(
                text(
                    "SELECT s.binding_id, s.ag_offers FROM infra_sql_sources s "
                    "WHERE EXISTS (SELECT 1 FROM jsonb_array_elements(s.ag_offers) o "
                    "WHERE lower(o->>'ag') = lower(:ag)) ORDER BY s.binding_id"
                ),
                {"ag": ag},
            )
        ).all()
    )


async def _marker_binding(session: Any, dev: Any, ag: str, listener: str | None) -> None:
    """The non-collecting `mssql_ag` binding (no query: no job, no status sensor)."""
    from netmon.api.errors import ApiError
    from netmon.infra.bindings import resolve
    from netmon.infra.bindings import service as svc
    from netmon.models.infra import TemplateBinding

    template = svc.registry_template(MARKER)
    if template is None:
        raise ApiError(409, "conflict", "The availability-group template is not installed")
    declared = {p.get("key") or p.get("id") for p in template.get("params") or []}
    raw = {  # a missing listener is no value (the template's default), stored as given below
        k: v for k, v in {"ag": ag, "listener": listener}.items() if k in declared and v is not None
    }
    try:
        params = resolve.validate_params(template, raw)
    except resolve.ParamError as exc:
        raise ApiError(409, "conflict", f"The availability-group template: {exc}"[:300]) from None
    params = {**params, "ag": ag, "listener": listener}
    limit = await svc.setting(session, "infra_binding_snapshot_max_bytes")
    snap = svc.snapshot_or_error(template, params, limit)
    b = TemplateBinding(
        device_id=dev.id,
        template_id=MARKER,
        template_version=int(template["version"]),
        template_source="user" if template.get("source") == "user" else "builtin",
        instance_key=resolve.instance_key(template, params),
        params=params,
        resolved=snap,
        resolved_digest=resolve.digest(template),
        state="active",
    )
    session.add(b)
    await session.flush()


async def _create(
    session: Any,
    rt: Any,
    actx: Any,
    binding_id: int,
    ag: str,
    listener: str | None,
    *,
    group_id: int,
    host: str | None,
    automatic: bool,
) -> dict[str, Any] | None:
    """Create the AG device in the caller's transaction (None: it exists already)."""
    from netmon.models import Device
    from netmon.services import audit
    from netmon.services import events as events_svc

    if str(ag).lower() in await devices_by_ag(session):
        return None
    target = (host or listener or "").strip()
    if not target:
        from netmon.api.errors import validation_error

        raise validation_error(["body", "host"], "the availability group has no listener")
    dev = Device(group_id=group_id, name=str(ag)[:128], host=target[:255],
                 infra_kind="service", enabled=True)  # fmt: skip
    session.add(dev)
    await session.flush()
    await _marker_binding(session, dev, str(ag), listener)
    linked = 0
    rows = await _offering_bindings(session, str(ag))
    bids = sorted({binding_id, *(int(r.binding_id) for r in rows)})
    for bid in bids:
        linked += int(await _link(session, bid, int(dev.id)))
    for r in rows:
        left = [o for o in r.ag_offers or [] if str(o.get("ag", "")).lower() != str(ag).lower()]
        await session.execute(
            text(
                "UPDATE infra_sql_sources SET ag_offers = CAST(:o AS jsonb) WHERE binding_id = :b"
            ),
            {"o": json.dumps(left), "b": int(r.binding_id)},
        )
    action = "infra_sql.ag_device_auto" if automatic else "infra_sql.ag_device_create"
    await audit.record(
        session,
        actx,
        action,
        audit.entity("device", dev.id, dev.name, device_id=dev.id),
        {
            "ag": [None, str(ag)],
            "host": [None, dev.host],
            "group_id": [None, group_id],
            "binding_id": [None, binding_id],
            "linked_replicas": [None, linked],
        },
    )
    if automatic:
        ev = await events_svc.add_event(
            session,
            "infra_sync",
            event_texts.render(
                "infra_sync", "ag_added_one" if linked == 1 else "ag_added", ag=ag, count=linked
            )["en"],
            device_id=int(dev.id),
            device_name=dev.name,
            group_id=group_id,
        )
        _publish_later(rt, [ev])
    return {"device_id": int(dev.id), "linked_replicas": linked, "binding_ids": bids}


async def create_device(
    session: Any,
    rt: Any,
    actx: Any,
    b: Any,
    ag: str,
    *,
    group_id: int,
    host: str | None,
) -> dict[str, Any]:
    """`POST /api/infra/sql/{binding_id}/ag/{ag}/device` (admin, owner item 22 "confirm"):
    the AG must be one this replica reports (its stored offer, or a known AG device → `409
    conflict`); `group_id` must exist. Returns `{"device_id", "linked_replicas"}`."""
    from netmon.api.errors import ApiError, not_found, validation_error
    from netmon.models import Group

    if await session.get(Group, group_id) is None:
        raise validation_error(["body", "group_id"], "group does not exist")
    if str(ag).lower() in await devices_by_ag(session):
        raise ApiError(409, "conflict", "This availability group is already a device")
    src = (
        await session.execute(
            text("SELECT ag_offers FROM infra_sql_sources WHERE binding_id = :b"), {"b": b.id}
        )
    ).first()
    offer = next(
        (o for o in (src.ag_offers if src else []) or []
         if str(o.get("ag", "")).lower() == str(ag).lower()),
        None,
    )  # fmt: skip
    if offer is None:
        raise not_found("Availability group")
    out = await _create(session, rt, actx, b.id, str(offer["ag"]), offer.get("listener"),
                        group_id=group_id, host=host, automatic=False)  # fmt: skip
    assert out is not None  # checked above, in this transaction
    return out


def after_commit(rt: Any, out: Mapping[str, Any]) -> None:
    """The frames of a created AG device (device, its relations' replica sources)."""
    rt.config_changed("device", int(out["device_id"]), "created")
    _frames(rt, list(out.get("binding_ids") or []))
