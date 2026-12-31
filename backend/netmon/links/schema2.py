"""[1.11] Links of service templates (schema 2): a binding is its own link (`schema = 2`).

Its sensors carry `config.binding_id` as in 1.10 (the collector keeps reading that); `link_id`
and `item_key` are written beside it by `link_pending`, which the collector runs with every plan
reload: a sensor a bind, an upgrade or an instance sync just created is linked within one plan
reload, in a transaction of its own (a bind never fails because of it). The lowest sensor id
wins an item key; a later duplicate stays standalone."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from netmon.links.keys import SCHEMA2_ITEM_KEY_SQL

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.links")

# [1.11 F] Never waits, in the lock order of every binding write (the binding root, then its
# sensors by ascending id; netmon.infra.inventory.locks): the schema-2 bindings FOR KEY SHARE
# (what the link_id foreign key check takes anyway) SKIP LOCKED, so a binding an unbind holds is
# left for the next reload; then their unlinked sensors FOR UPDATE SKIP LOCKED, so two reloads at
# once (or a sensor a writer holds) never wait on each other. Only the locked rows are updated;
# the ranking still counts every unlinked sensor, so a skipped lowest id keeps its item key for
# the next reload and a duplicate is never linked in its place. (Without this, two reloads at
# once deadlocked with each other and with DELETE /api/bindings, a 500; e2e i33 on PostgreSQL.)
LINK_PENDING_SQL = f"""
WITH lb AS (
    SELECT b.id FROM template_bindings b
    WHERE b.schema = 2 AND EXISTS (
        SELECT 1 FROM sensors s
        WHERE s.link_id IS NULL AND jsonb_typeof(s.config->'binding_id') = 'number'
          AND s.config->>'binding_id' = b.id::text
    )
    ORDER BY b.id
    FOR KEY SHARE SKIP LOCKED
), mine AS (
    SELECT s.id FROM sensors s
    WHERE s.link_id IS NULL AND jsonb_typeof(s.config->'binding_id') = 'number'
      AND s.config->>'binding_id' IN (SELECT id::text FROM lb)
    ORDER BY s.id
    FOR UPDATE OF s SKIP LOCKED
)
UPDATE sensors t SET link_id = x.link_id, item_key = x.item_key
FROM (
    SELECT s.id, b.id AS link_id, {SCHEMA2_ITEM_KEY_SQL} AS item_key,
           row_number() OVER (PARTITION BY b.id, {SCHEMA2_ITEM_KEY_SQL} ORDER BY s.id) AS rn
    FROM sensors s
    JOIN template_bindings b ON b.schema = 2 AND b.id::text = s.config->>'binding_id'
    WHERE s.link_id IS NULL AND jsonb_typeof(s.config->'binding_id') = 'number'
) x
WHERE t.id = x.id AND x.rn = 1 AND t.id IN (SELECT id FROM mine)
  AND NOT EXISTS (
      SELECT 1 FROM sensors o WHERE o.link_id = x.link_id AND o.item_key = x.item_key
  )
"""  # noqa: S608 - code constants only


async def link_pending_in(session: Any) -> int:
    """Link the schema-2 sensors not linked yet (the caller commits). Returns the count."""
    r = await session.execute(text(LINK_PENDING_SQL))
    return int(r.rowcount or 0)


async def link_pending(rt: Runtime) -> int:
    """`link_pending_in` in a transaction of its own; never raises (logged)."""
    try:
        async with rt.sessionmaker() as session:
            n = await link_pending_in(session)
            await session.commit()
            return n
    except Exception:  # noqa: BLE001 - a link is bookkeeping: collection goes on without it
        log.exception("Linking new service-template sensors failed")
        return 0
