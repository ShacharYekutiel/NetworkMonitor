"""[infra-S7] NL-V 5 save-time guard: a check with `vhost` (kind `http_get`) never sends a
credential, so an `http_api` credential that would authenticate must not reach a device with such
a binding. The database side of the rule: the kinds stay pure (architecture § IT.3.2), the pure
helpers (`snapshot_has_vhost`, `secret_conflicts_with_vhost`, the messages) live in
`netmon.infra.kinds.http_get`; this module reads bindings and resolves credentials."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Collection, Iterable, Mapping
from typing import Any

from sqlalchemy import text as sql_text

from netmon.api.errors import validation_error
from netmon.infra import credentials as cr
from netmon.infra.kinds.http_get import (
    VHOST_CREDENTIAL_MESSAGE,
    secret_conflicts_with_vhost,
    snapshot_has_vhost,
    vhost_save_message,
)
from netmon.models import Device
from netmon.services.status import load_inventory

__all__ = [
    "check_vhost_credential",
    "vhost_credential_conflict",
    "vhost_move_warnings",
    "vhost_save_message",
]


async def check_vhost_credential(session: Any, device: Any, snapshot: Mapping[str, Any]) -> None:
    """Binding (or changing the params of) a template whose snapshot has a vhost check on a
    device whose effective `http_api` credential (profile or stored) would authenticate → `422`
    at `["body", "template_id"]`; never silently dropped. Reads the credential only when the
    snapshot has a vhost check."""
    if not snapshot_has_vhost(snapshot):
        return
    res = await cr.resolve_device(session, device, cr.HTTP_API)
    if res.handle is None:
        return
    plain = await cr.open_handle(session, res.handle)
    if plain is None or secret_conflicts_with_vhost(plain):
        # an unreadable stored secret is refused too: it cannot be shown to hold no credential
        raise validation_error(["body", "template_id"], VHOST_CREDENTIAL_MESSAGE)


MOVE_WARNING = "vhost_credential_not_sent"


async def _conflicts(
    session: Any,
    device_ids: Collection[int] | None,
    group_ids: Collection[int] | None,
    profile_id: int | None,
) -> AsyncIterator[Any]:
    """The devices in scope that have a binding with a vhost check and whose effective
    `http_api` credential would authenticate (as flushed), in binding order. Scope: the devices
    of `device_ids`, of the subtrees of `group_ids`, or whose effective `http_api` credential is
    the profile `profile_id`; all three None: every device."""
    rows = (
        await session.execute(
            sql_text(
                "SELECT b.resolved, b.device_id FROM template_bindings b "
                "WHERE CAST(b.resolved -> 'queries' AS text) LIKE '%\"vhost\"%' ORDER BY b.id"
            )
        )
    ).all()
    scoped = device_ids is not None or group_ids is not None or profile_id is not None
    inv: Any = None
    seen: set[int] = set()
    for r in rows:
        did = int(r.device_id)
        if did in seen or not snapshot_has_vhost(r.resolved or {}):
            continue
        seen.add(did)
        device = await session.get(Device, did)
        if device is None:
            continue
        in_scope = not scoped or did in (device_ids or ())
        if not in_scope and group_ids and device.group_id is not None:
            if inv is None:
                inv = await load_inventory(session)
            in_scope = not set(group_ids).isdisjoint(inv.ancestors(int(device.group_id)))
        if not in_scope and profile_id is None:
            continue
        res = await cr.resolve_device(session, device, cr.HTTP_API)
        if res.handle is None:
            continue
        if not in_scope and res.handle.ref != f"profile:{profile_id}":
            continue  # another credential: this profile does not reach the device
        plain = await cr.open_handle(session, res.handle)
        if plain is None or secret_conflicts_with_vhost(plain):
            yield device


async def vhost_credential_conflict(
    session: Any,
    *,
    device_id: int | None = None,
    group_id: int | None = None,
    profile_id: int | None = None,
) -> str | None:
    """The credential side: after a change to an `http_api` credential (a device's / group's own
    data, a profile, a profile choice) is flushed — the name of the first device the change
    affects that has a binding with a vhost check and whose effective `http_api` credential
    would now authenticate; None when there is none. Reads the vhost bindings (few: farms) and
    resolves only their devices.

    The scope (only the devices the change affects; a conflict elsewhere never blocks an
    unrelated save): `device_id` — that device (its own credential); `group_id` — the devices of
    that group's subtree (its credential); `profile_id` — the devices whose effective `http_api`
    credential is that profile, directly or inherited (a profile edit). Several given: any of
    them. None given: every device."""
    dids = None if device_id is None else {device_id}
    gids = None if group_id is None else {group_id}
    async with contextlib.aclosing(_conflicts(session, dids, gids, profile_id)) as found:
        async for device in found:
            return str(device.name)
    return None


async def vhost_move_warnings(
    session: Any, *, device_ids: Iterable[int] = (), group_ids: Iterable[int] = ()
) -> list[dict[str, Any]]:
    """[infra-S7] NL-V 5, moves (network lead, option b): a device / group move is never
    refused; after it is flushed, one warning per moved device (`device_ids`) or device below a
    moved group (`group_ids`) that has a vhost check and whose effective `http_api` credential
    would now authenticate — the credential is not sent (the send-time rule), the user is told.
    `[{"code": "vhost_credential_not_sent", "device_id", "device"}]`; `[]` for an empty scope."""
    dids, gids = set(device_ids), set(group_ids)
    if not dids and not gids:
        return []
    return [
        {"code": MOVE_WARNING, "device_id": int(d.id), "device": str(d.name)}
        async for d in _conflicts(session, dids, gids, None)
    ]
