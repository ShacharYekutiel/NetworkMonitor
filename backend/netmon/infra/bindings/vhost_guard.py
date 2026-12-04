"""[infra-S7] NL-V 5 save-time guard: a check with `vhost` (kind `http_get`) never sends a
credential, so an `http_api` credential that would authenticate must not reach a device with such
a binding. The database side of the rule: the kinds stay pure (architecture § IT.3.2), the pure
helpers (`snapshot_has_vhost`, `secret_conflicts_with_vhost`, the messages) live in
`netmon.infra.kinds.http_get`; this module reads bindings and resolves credentials."""

from __future__ import annotations

from collections.abc import Mapping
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

__all__ = ["check_vhost_credential", "vhost_credential_conflict", "vhost_save_message"]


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


async def vhost_credential_conflict(session: Any) -> str | None:
    """The credential side: after a change to an `http_api` credential (a device's / group's own
    data, a profile, a profile choice) is flushed — the name of the first device that has a
    binding with a vhost check and whose effective `http_api` credential would now authenticate;
    None when there is none. Reads the vhost bindings (few: farms) and resolves only their
    devices."""
    rows = (
        await session.execute(
            sql_text(
                "SELECT b.resolved, b.device_id FROM template_bindings b "
                "WHERE CAST(b.resolved -> 'queries' AS text) LIKE '%\"vhost\"%' ORDER BY b.id"
            )
        )
    ).all()
    seen: set[int] = set()
    for r in rows:
        did = int(r.device_id)
        if did in seen or not snapshot_has_vhost(r.resolved or {}):
            continue
        seen.add(did)
        device = await session.get(Device, did)
        if device is None:
            continue
        res = await cr.resolve_device(session, device, cr.HTTP_API)
        if res.handle is None:
            continue
        plain = await cr.open_handle(session, res.handle)
        if plain is None or secret_conflicts_with_vhost(plain):
            return str(device.name)
    return None
