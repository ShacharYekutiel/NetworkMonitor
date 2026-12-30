"""[1.11 stage E] The database side of the Linux collector's SSH host keys (docs/design-1.11.md
§13.3): the same `ssh_host_keys` row config backup keeps (one pinned key per device).

- `pin`: trust on first use — the key the collector saw when no key was pinned (insert only;
  a pin that exists meanwhile wins: `ON CONFLICT DO NOTHING`).
- `mark_changed`: a different key was presented — the row turns `changed` with the presented
  key (one system event the first time), exactly as config backup does; the collector then
  refuses the device until an admin accepts the new key on Config backups (the existing
  `POST /api/devices/{id}/ssh-host-key/accept`)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from sqlalchemy import text

log = logging.getLogger("netmon.infra.sshkeys")


async def apply_fact(rt: Any, device_id: int, fact: Mapping[str, Any] | None) -> None:
    if not isinstance(fact, Mapping) or not fact.get("public_key"):
        return
    try:
        if fact.get("pin"):
            await pin(rt, device_id, fact)
        elif fact.get("changed"):
            await mark_changed(rt, device_id, fact)
    except Exception:  # noqa: BLE001 - a host-key write never fails a collection
        log.exception("Cannot store the SSH host key of device %s", device_id)


async def pin(rt: Any, device_id: int, info: Mapping[str, Any]) -> None:
    async with rt.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO ssh_host_keys (device_id, algorithm, fingerprint, public_key, "
                "state, pinned_at) VALUES (:d, :a, :f, :k, 'pinned', :now) "
                "ON CONFLICT (device_id) DO NOTHING"
            ),
            {
                "d": device_id,
                "a": str(info.get("algorithm") or "")[:64],
                "f": str(info.get("fingerprint") or "")[:64],
                "k": str(info["public_key"]),
                "now": rt.clock.now(),
            },
        )
        await session.commit()


async def mark_changed(rt: Any, device_id: int, info: Mapping[str, Any]) -> None:
    from netmon.services import events as events_svc

    async with rt.sessionmaker() as session:
        old = (
            await session.execute(
                text(
                    "SELECT k.state, k.algorithm, k.fingerprint, d.name, d.group_id "
                    "FROM ssh_host_keys k JOIN devices d ON d.id = k.device_id "
                    "WHERE k.device_id = :d"
                ),
                {"d": device_id},
            )
        ).first()
        if old is None:
            return
        await session.execute(
            text(
                "UPDATE ssh_host_keys SET state = 'changed', presented_algorithm = :a, "
                "presented_fingerprint = :f, presented_public_key = :k, "
                "changed_at = CASE WHEN state = 'changed' THEN changed_at ELSE :now END "
                "WHERE device_id = :d"
            ),
            {
                "d": device_id,
                "a": str(info.get("algorithm") or "")[:64],
                "f": str(info.get("fingerprint") or "")[:64],
                "k": str(info["public_key"]),
                "now": rt.clock.now(),
            },
        )
        await session.commit()
    if old.state != "changed":
        await events_svc.write_system_event(
            rt,
            f"SSH host key of {old.name} changed: pinned {old.algorithm} {old.fingerprint}, "
            f"presented {info.get('algorithm')} {info.get('fingerprint')}",
            device_id=device_id,
            device_name=old.name,
            group_id=old.group_id,
        )
