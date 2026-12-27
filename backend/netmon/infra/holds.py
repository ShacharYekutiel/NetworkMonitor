"""[1.11 stage D] What the upgrade paused because an area toggle was removed (docs/design-1.11.md
§3 rule 4; data-model § [1.11 stage D]).

The five area toggles are gone in 1.11. A link whose area was OFF at the upgrade collected
nothing in 1.10 (its sensors read "Feature off"); migration 0053 pauses it (`state = 'paused'`)
and records a hold here, so nothing starts on upgrade. Likewise a detached sensor ("keep" after
an unbind) is disabled when no area was ON (in 1.10 the collector did not run at all then). A
held link reads `HELD_MESSAGE` until an admin resumes it; any state change of the link ends its
hold (`release_binding`); a held sensor is resumed by enabling it. A downgrade puts exactly
the held rows back (0053).

The table exists from 0053 on; every reader here answers "nothing held" before that."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

HELD_REASON = "area_switch_removed"
HELD_MESSAGE = "Paused: the area switch was removed in 1.11. Resume to collect"
HELD_MESSAGE_L10N = {
    "en": HELD_MESSAGE,
    "he": "מושהה: מתג התחום הוסר בגרסה 1.11. יש לחדש כדי לאסוף",
}


async def _exists(session: Any) -> bool:
    return bool(
        (await session.execute(text("SELECT to_regclass('upgrade_records') IS NOT NULL"))).scalar()
    )


async def held_bindings(session: Any) -> set[int]:
    """The ids of the links the upgrade paused that are still paused and held."""
    if not await _exists(session):
        return set()
    rows = await session.execute(
        text("SELECT ref_id FROM upgrade_records WHERE kind = 'binding' AND reason = :r"),
        {"r": HELD_REASON},
    )
    return {int(r.ref_id) for r in rows}


async def is_held(session: Any, binding_id: int) -> bool:
    return int(binding_id) in await held_bindings(session)


async def release_binding(session: Any, binding_id: int) -> bool:
    """End the hold of a link (its state was changed by an admin). True when one ended."""
    if not await _exists(session):
        return False
    res = await session.execute(
        text("DELETE FROM upgrade_records WHERE kind = 'binding' AND ref_id = :b"),
        {"b": int(binding_id)},
    )
    return bool(res.rowcount)


async def device_holds(session: Any, device_id: int) -> list[dict[str, Any]]:
    """The holds of one device: `[{kind, id, reason, message_l10n, since}]` (links still held,
    and held sensors that are still disabled)."""
    if not await _exists(session):
        return []
    rows = await session.execute(
        text(
            "SELECT h.kind, h.ref_id, h.reason, h.created_at FROM upgrade_records h "
            "LEFT JOIN template_bindings b ON h.kind = 'binding' AND b.id = h.ref_id "
            "LEFT JOIN sensors s ON h.kind = 'sensor' AND s.id = h.ref_id "
            "WHERE COALESCE(b.device_id, s.device_id) = :d "
            "AND ((h.kind = 'binding' AND b.state = 'paused') "
            "OR (h.kind = 'sensor' AND NOT s.enabled)) ORDER BY h.kind, h.ref_id"
        ),
        {"d": int(device_id)},
    )
    return [
        {
            "kind": r.kind,
            "id": int(r.ref_id),
            "reason": r.reason,
            "message_l10n": dict(HELD_MESSAGE_L10N),
            "since": r.created_at.isoformat().replace("+00:00", "Z") if r.created_at else None,
        }
        for r in rows
    ]
