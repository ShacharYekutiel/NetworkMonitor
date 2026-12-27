"""[1.11] The upgrade report (docs/design-1.11.md §3.7): what migration 0050 did, written once
by the migration (`upgrade_reports`, version "1.11") and read here. Admin only; it names
devices and sensors but never a configuration value or a secret."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from netmon.services.serialize import iso

VERSION = "1.11"


def _part(items: Any) -> dict[str, Any]:
    items = list(items or [])
    return {"count": len(items), "items": items}


def out(row: Any) -> dict[str, Any]:
    rep = dict(row.report or {})
    links = list(rep.get("links_created") or [])
    s1 = sum(1 for x in links if x.get("schema") == 1)
    return {
        "version": str(row.version),
        "created_at": iso(row.created_at),
        "event_id": int(row.event_id) if row.event_id is not None else None,
        "links_created": {
            "count": len(links),
            "device_templates": s1,
            "service_templates": len(links) - s1,
            "items": links,
        },
        "standalone": _part(rep.get("standalone")),
        "paused_links": _part(rep.get("paused_links")),
        "protection_exceptions": _part(rep.get("protection_exceptions")),
        "discovery": {
            "rules": int(rep.get("discovery_rules") or 0),
            "objects": int(rep.get("discovered_objects") or 0),
            "sync_not_mapped": _part(rep.get("sync_not_mapped")),
        },
        # [1.11 stage B] migration 0051: devices whose kind could not be decided (unknown)
        "device_kinds": {"ambiguous": _part(rep.get("kind_ambiguous"))},
        # [1.11 stage D] migration 0053: links / detached sensors paused because their area
        # switch was removed (`kind` link | sensor), and the Exchange management cmdlets accepted
        # on the PowerShell collection sensor where they ran in 1.10
        "area_holds": _part(rep.get("area_holds")),
        "cmdlets_accepted": _part(rep.get("cmdlets_accepted")),
    }


async def load(session: Any, version: str = VERSION) -> dict[str, Any] | None:
    row = (
        await session.execute(
            text(
                "SELECT version, created_at, report, event_id FROM upgrade_reports "
                "WHERE version = :v"
            ),
            {"v": version},
        )
    ).first()
    return None if row is None else out(row)
