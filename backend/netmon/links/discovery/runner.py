"""[1.11 stage C] The scheduled syncs of the 1.11-only rules (`snmp_interfaces`), and the
removal of the gone instances of instance-set rules with `keep_days` (`retention.tick_sets`).
The runtime component is the 1.10 keep-in-sync runner
(`services.template_sync.TemplateSyncRunner`), which runs these after its own pairs at every
tick: one runner, one interval setting
(`template_sync_interval_min`, or the rule's own `sync_interval_s`)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

log = logging.getLogger("netmon.discovery")

DUE_SQL = """
SELECT r.id FROM discovery_rules r
JOIN template_bindings b ON b.id = r.link_id AND b.schema = 1
JOIN devices d ON d.id = b.device_id
WHERE r.kind = 'snmp_interfaces' AND r.auto_add = 'rules' AND d.enabled AND b.state <> 'paused'
  AND (r.last_sync_at IS NULL
       OR r.last_sync_at <= CAST(:now AS timestamptz)
          - make_interval(secs => COALESCE(r.sync_interval_s, CAST(:dflt AS integer))))
ORDER BY r.last_sync_at NULLS FIRST, r.id LIMIT 50
"""


async def due(session: Any, now: datetime, interval_min: int) -> list[int]:
    rows = await session.execute(text(DUE_SQL), {"now": now, "dflt": int(interval_min) * 60})
    return [int(r[0]) for r in rows]


async def tick(rt: Any, interval_min: int) -> int:
    from netmon.links.discovery import interfaces

    async with rt.sessionmaker() as session:
        ids = await due(session, datetime.now(UTC), interval_min)
    for rule_id in ids:
        try:
            await interfaces.run(rt, rule_id)
        except Exception as exc:  # noqa: BLE001 - one rule never stops the others
            log.warning("interface discovery rule %s failed: %s", rule_id, type(exc).__name__)
            async with rt.sessionmaker() as session:
                from netmon.models.links import DiscoveryRule

                rule = await session.get(DiscoveryRule, rule_id)
                if rule is not None:
                    at = datetime.now(UTC)
                    rule.last_sync_at = at
                    rule.last_result = {"at": at.isoformat(), "error": type(exc).__name__}
                    await session.commit()
    # [1.11 D3/H3] the instance-set rules with keep_days: their gone instances past it
    from netmon.links.discovery import retention

    return len(ids) + await retention.tick_sets(rt)
