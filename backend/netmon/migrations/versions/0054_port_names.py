"""[1.11] A port that leaves an inventory run and comes back under a new ifIndex keeps its
settings (data-model § "Port settings follow a renumbered port", 1.11 part).

Tests find it by `PLACEHOLDER = "PORT-NAMES"`; `revision` / `down_revision` below are the only
place the number is written.

upgrade (nothing starts or stops; no existing value changes, only new columns are filled):

- `port_kind_overrides`, `port_importance_overrides`, `event_conditions`: `if_name`
  varchar(255) NULL (the port's name, ifName else ifDescr, as `switch_ports.name` and
  `services.if_identity` use it) and `if_last_seen` timestamptz NULL (set while the named port is
  absent: the last inventory run that saw it). `topology_links`: the same pair per end
  (`a_if_name`, `a_if_last_seen`, `b_if_name`, `b_if_last_seen`). NULL name = not known: the
  row keeps today's behaviour (its ifIndex). `port_flap_episodes` already has `port_name`.
- Backfill, batched (`batch_size`, as 0050 / 0051): the name of the port the current inventory
  (`switch_ports`) has at the row's ifIndex; a row whose ifIndex has no port now stays NULL
  (today's behaviour: a name is never guessed). `event_conditions` only for the device-level
  rows the inventory run re-points (the `flap` conditions of `port_flap` sensors and the
  ifIndex-keyed Link-down conditions of `trap` sensors).

downgrade: refused while a port is remembered (a row with `if_last_seen`, i.e. its port is absent
now and its settings would re-attach when it is back) or a setting is parked (`if_index` < 0: a
remembered setting a renumbered port displaced) unless NETMON_FORCE_DOWNGRADE=1 (the 0043-0053
house rule): 1.10 cannot re-attach them. Then the parked rows (which 1.10 never applies to any
port) are deleted and the columns dropped: every 1.10 table comes back exactly.
"""

from __future__ import annotations

import os
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0054"
down_revision = "0053"  # 0053_fewer_toggles (1.11 stage D)
branch_labels = None
depends_on = None

PLACEHOLDER = "PORT-NAMES"
DEFAULT_BATCH_SIZE = 1000
IF_INDEX_OID = "1.3.6.1.2.1.2.2.1.1"  # frozen copy of netmon.ports.renumber.IF_INDEX_OID

OVERRIDES = ("port_kind_overrides", "port_importance_overrides")
ADD_COLUMNS = [
    *(
        f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS {c}"
        for t in (*OVERRIDES, "event_conditions")
        for c in ("if_name varchar(255) NULL", "if_last_seen timestamptz NULL")
    ),
    *(
        f"ALTER TABLE topology_links ADD COLUMN IF NOT EXISTS {s}_{c}"
        for s in ("a", "b")
        for c in ("if_name varchar(255) NULL", "if_last_seen timestamptz NULL")
    ),
]
DROP_COLUMNS = [
    *(
        f"ALTER TABLE {t} DROP COLUMN IF EXISTS {c}"
        for t in (*OVERRIDES, "event_conditions")
        for c in ("if_last_seen", "if_name")
    ),
    *(
        f"ALTER TABLE topology_links DROP COLUMN IF EXISTS {s}_{c}"
        for s in ("a", "b")
        for c in ("if_last_seen", "if_name")
    ),
]
# the event conditions the inventory run re-points (netmon.ports.renumber `cond_where`)
COND_WHERE = (
    "c.sensor_id = s.id AND s.type IN ('port_flap', 'trap') AND (c.source = 'flap' OR "
    "c.rule_id IN (SELECT id FROM event_rules WHERE kind = 'trap' AND key_varbind_oid = :oid)) "
    "AND c.key ~ '^[0-9]{1,9}$'"
)


def _batch_size() -> int:
    cfg = op.get_context().config
    raw = cfg.attributes.get("batch_size") if cfg is not None else None
    if raw is None:
        raw = os.environ.get("NETMON_MIGRATION_BATCH_SIZE")
    try:
        n = int(raw) if raw is not None else DEFAULT_BATCH_SIZE
    except (TypeError, ValueError):
        n = DEFAULT_BATCH_SIZE
    return n if n >= 1 else DEFAULT_BATCH_SIZE


def _devices(bind: Any, n: int) -> Any:
    """The devices that have a port inventory, `n` at a time (ascending id)."""
    last = 0
    while True:
        ids = [
            int(r[0])
            for r in bind.execute(
                sa.text(
                    "SELECT DISTINCT device_id FROM switch_ports WHERE device_id > :l "
                    "ORDER BY device_id LIMIT :n"
                ),
                {"l": last, "n": n},
            )
        ]
        if not ids:
            return
        yield ids
        last = ids[-1]


def upgrade() -> None:
    bind = op.get_bind()
    for stmt in ADD_COLUMNS:
        op.execute(sa.text(stmt))
    for ids in _devices(bind, _batch_size()):
        for t in OVERRIDES:
            bind.execute(
                sa.text(
                    f"UPDATE {t} o SET if_name = p.name FROM switch_ports p "  # noqa: S608
                    "WHERE o.device_id = ANY(:ids) AND p.device_id = o.device_id "
                    "AND p.if_index = o.if_index AND o.if_name IS NULL AND p.name <> ''"
                ),
                {"ids": ids},
            )
        for side in ("a", "b"):
            bind.execute(
                sa.text(
                    f"UPDATE topology_links t SET {side}_if_name = p.name "  # noqa: S608
                    f"FROM switch_ports p WHERE t.{side}_device_id = ANY(:ids) "
                    f"AND p.device_id = t.{side}_device_id AND p.if_index = t.{side}_if_index "
                    f"AND t.{side}_if_name IS NULL AND p.name <> ''"
                ),
                {"ids": ids},
            )
        bind.execute(
            sa.text(
                "UPDATE event_conditions c SET if_name = p.name FROM sensors s, switch_ports p "
                "WHERE s.device_id = ANY(:ids) AND " + COND_WHERE + " AND p.device_id = "
                "s.device_id AND p.if_index = CAST(c.key AS integer) AND c.if_name IS NULL "
                "AND p.name <> ''"
            ),
            {"ids": ids, "oid": IF_INDEX_OID},
        )


def _kept(bind: Any) -> int:
    """Rows 1.10 cannot re-attach: remembered (their port absent now) or parked."""
    has = bind.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = "
            "current_schema() AND table_name = 'port_kind_overrides' AND column_name = "
            "'if_last_seen')"
        )
    ).scalar()
    if not has:
        return 0
    n = 0
    for t in OVERRIDES:
        n += int(
            bind.execute(
                sa.text(
                    f"SELECT count(*) FROM {t} WHERE if_last_seen IS NOT NULL OR if_index < 0"  # noqa: S608
                )
            ).scalar()
        )
    n += int(
        bind.execute(
            sa.text("SELECT count(*) FROM event_conditions WHERE if_last_seen IS NOT NULL")
        ).scalar()
    )
    n += int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM topology_links WHERE a_if_last_seen IS NOT NULL "
                "OR b_if_last_seen IS NOT NULL"
            )
        ).scalar()
    )
    return n


def downgrade() -> None:
    bind = op.get_bind()
    kept = _kept(bind)
    if kept and os.environ.get("NETMON_FORCE_DOWNGRADE") != "1":
        raise RuntimeError(
            f"0054 downgrade refused: {kept} port settings are remembered for ports not seen "
            "since an earlier inventory run; 1.10 cannot re-attach them when those ports come "
            "back under a new ifIndex (they stay at their old ifIndex, parked ones are removed). "
            "Set NETMON_FORCE_DOWNGRADE=1 to downgrade."
        )
    if kept:
        for t in OVERRIDES:
            bind.execute(sa.text(f"DELETE FROM {t} WHERE if_index < 0"))  # noqa: S608
    for stmt in DROP_COLUMNS:
        op.execute(sa.text(stmt))
