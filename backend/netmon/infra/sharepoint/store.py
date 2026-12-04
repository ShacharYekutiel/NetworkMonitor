"""[infra-S7] S7-07 member notices after a member's collection (architecture § IT.12.3 "Later
changes"; data-model § `infra_sharepoint_farms`; owner item 35).

The writer's hook for a `winrm` result (`apply_result`, in the writer's transaction): when the
result holds an `ok` `sp_setup` row of a `sharepoint_server` binding with a readable `farm_id`:

- for every bound farm with that `farm_id` the server is **not** a member of → a `new` notice and
  one `infra_sync` event ("add / link" on the farm card); with `infra_sharepoint_member_auto` ON
  it is linked at once instead (`member_of`, source `winrm`; audit `infra_sharepoint.member_auto`,
  actor `system`; one event);
- for every farm the server **is** a member of whose `farm_id` differs → a `removed` notice and
  one event ("no longer in this farm"); the `member_of` row is kept, never deleted or paused;
- a notice is announced once, and leaves the list when its condition ends (the S6 rule);
- the farm's `builds_seen` from its members' stored `setup` rows (this server's from the row).

An unreadable (`null`) or missing `farm_id`, a failed / denied / not-present read: nothing
changes. Event texts name the server only (en + he: `notice_text`)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import text

from netmon.infra.sharepoint import farm as spfarm


def notice_text(server: str, change: str, farm: str) -> dict[str, str]:
    if change == "new":
        return {
            "en": f"New SharePoint server in farm {farm}: {server} (add or link it on the farm "
            "card)",
            "he": f"שרת SharePoint חדש בחווה {farm}: {server} (אפשר להוסיף או לקשר אותו בכרטיס "
            "החווה)",
        }
    if change == "auto":
        return {
            "en": f"SharePoint server {server} was linked to farm {farm} automatically",
            "he": f"שרת SharePoint {server} קושר לחווה {farm} באופן אוטומטי",
        }
    return {
        "en": f"SharePoint server {server} is no longer in farm {farm} (the device and its "
        "membership are kept)",
        "he": f"שרת SharePoint {server} כבר לא בחווה {farm} (ההתקן והחברות שלו נשמרים)",
    }


def plan_notices(
    old: Sequence[Any], device_id: int, name: str, state: str | None
) -> tuple[list[dict[str, Any]], bool]:
    """(the farm's notices after this server's read, whether a new change is announced).
    `state`: `new` / `removed` / None (in order). Other servers' notices are kept as they are."""
    keep: list[dict[str, Any]] = []
    have = False
    for n in old or []:
        if not isinstance(n, Mapping):
            continue
        if n.get("device_id") == device_id:
            if state is not None and n.get("change") == state and not have:
                keep.append(dict(n))
                have = True
            continue
        keep.append(dict(n))
    if state is None or have:
        return keep, False
    keep.append({"server": name, "device_id": device_id, "change": state, "at": None})
    return keep, True


def _setup_row(res: Any, binding_ids: Sequence[int]) -> Mapping[str, Any] | None:
    for q in res.results or []:
        if q.query_id == spfarm.SETUP_QUERY and q.binding_id in binding_ids and q.status == "ok":
            return dict(q.rows[0]) if q.rows else None
    return None


async def apply_result(session: Any, rt: Any, dev: Any, res: Any) -> list[Any]:
    """The writer's hook (see the module docstring). Returns the events to publish after the
    commit; frames wait in `pending_frames`."""
    bids = [
        int(r.id)
        for r in await session.execute(
            text("SELECT id FROM template_bindings WHERE device_id = :d AND template_id = :t"),
            {"d": int(dev.id), "t": spfarm.SERVER_TEMPLATE},
        )
    ]
    if not bids:
        return []
    row = _setup_row(res, bids)
    if row is None:
        return []
    farm_id = spfarm.norm_guid(row.get("farm_id"))
    version = row.get("version")
    if farm_id is None:  # unreadable: never changes membership
        return []
    farms = (
        await session.execute(
            text(
                "SELECT f.binding_id, f.farm_id, f.member_notices, b.device_id, d.name, "
                "d.group_id, EXISTS (SELECT 1 FROM infra_relations r WHERE r.binding_id = "
                "f.binding_id AND r.from_device_id = :d AND r.to_device_id = b.device_id AND "
                "r.kind = 'member_of') AS member FROM infra_sharepoint_farms f "
                "JOIN template_bindings b ON b.id = f.binding_id JOIN devices d "
                "ON d.id = b.device_id WHERE f.farm_id IS NOT NULL AND b.device_id <> :d AND "
                "(f.farm_id = CAST(:f AS uuid) OR EXISTS (SELECT 1 FROM infra_relations r2 "
                "WHERE r2.binding_id = f.binding_id AND r2.from_device_id = :d "
                "AND r2.kind = 'member_of')) ORDER BY f.binding_id FOR UPDATE OF f"
            ),
            {"d": int(dev.id), "f": farm_id},
        )
    ).all()
    if not farms:
        return []
    from netmon.services import settings as settings_svc

    auto = bool(await settings_svc.get(session, "infra_sharepoint_member_auto"))
    evs: list[Any] = []
    at = _now(rt)
    for f in farms:
        same = str(f.farm_id) == farm_id
        member = bool(f.member)
        changes: list[str] = []
        if same and not member and auto:
            await _auto_link(session, rt, f, dev)
            member = True
            changes.append("auto")
        state = "new" if same and not member else ("removed" if member and not same else None)
        notices, announce = plan_notices(f.member_notices or [], int(dev.id), dev.name, state)
        for n in notices:
            if n.get("at") is None:
                n["at"] = at
        if announce and state is not None:
            changes.append(state)
        builds = await _builds(session, int(f.binding_id), int(f.device_id), int(dev.id), version)
        await session.execute(
            text(
                "UPDATE infra_sharepoint_farms SET member_notices = CAST(:n AS jsonb), "
                "builds_seen = CAST(:v AS jsonb) WHERE binding_id = :b"
            ),
            {"b": int(f.binding_id), "n": json.dumps(notices), "v": json.dumps(builds)},
        )
        if changes or notices != list(f.member_notices or []):
            pending_frames(rt).add(int(f.binding_id))
        for ch in changes:
            evs.append(await _event(session, f, dev.name, ch))
    return evs


async def _builds(
    session: Any, binding_id: int, farm_device_id: int, device_id: int, version: Any
) -> list[dict[str, Any]]:
    ms = await spfarm.members(session, binding_id, farm_device_id)
    ids = [int(m.id) for m in ms]
    rows = await spfarm.setup_rows(session, device_ids=ids)
    stored = {r["device_id"]: r["version"] for r in rows}
    if device_id in ids:
        stored[device_id] = version
    return spfarm.builds_seen([stored.get(i) for i in ids])


async def _auto_link(session: Any, rt: Any, f: Any, dev: Any) -> None:
    from netmon.services import audit

    await session.execute(
        text(
            "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, binding_id) "
            "VALUES (:s, 'member_of', :o, 'winrm', :b) ON CONFLICT DO NOTHING"
        ),
        {"s": int(dev.id), "o": int(f.device_id), "b": int(f.binding_id)},
    )
    await audit.record(
        session,
        audit.AuditCtx.system(rt),
        "infra_sharepoint.member_auto",
        audit.entity("device", int(f.device_id), f.name, device_id=int(f.device_id)),
        {"binding_id": [None, int(f.binding_id)], "member": [None, dev.name]},
    )


async def _event(session: Any, f: Any, server: str, change: str) -> Any:
    from netmon.services import events as events_svc

    return await events_svc.add_event(
        session,
        "infra_sync",
        notice_text(server, change, f.name)["en"],
        device_id=int(f.device_id),
        device_name=f.name,
        group_id=f.group_id,
    )


def _now(rt: Any) -> str:
    from netmon.services.serialize import iso

    clock = getattr(rt, "clock", None)
    if clock is not None:
        return str(iso(clock.now()))
    from datetime import UTC, datetime

    return str(iso(datetime.now(UTC)))


def pending_frames(rt: Any) -> set[int]:
    pending = getattr(rt, "_infra_sharepoint_frames", None)
    if pending is None:
        pending = set()
        try:
            rt._infra_sharepoint_frames = pending  # noqa: SLF001
        except AttributeError:
            pass
    return pending  # type: ignore[no-any-return]


def frame(rt: Any, template_id: str, binding_id: int, action: str) -> None:
    """One `config.changed` `{"entity": "infra_sharepoint_farm", "id", "action"}` frame."""
    if not spfarm.applies(template_id):
        return
    rt.hub.broadcast(
        "config.changed",
        {"entity": "infra_sharepoint_farm", "id": binding_id, "action": action},
        admin_only=False,
    )


def flush_frames(rt: Any) -> None:
    pending = getattr(rt, "_infra_sharepoint_frames", None)
    if not pending:
        return
    for bid in sorted(pending):
        frame(rt, spfarm.TEMPLATE, bid, "updated")
    pending.clear()
