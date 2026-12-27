"""[1.11 stage C] Discovery: the rules and objects become the runtime record (docs/design-1.11.md
§1.4, §2, §7 stage C).

Tests find it by `PLACEHOLDER = "DISCOVERY-RUNTIME"`; `revision` / `down_revision` below are the
only place the number is written.

upgrade (nothing starts or stops, no 1.10 value changes; 1.10 tables are only read):

- Instance sets: the collector's set sync and the 1.10 readers keep writing
  `infra_instance_sets` / `infra_instances` (they stay the record a downgrade needs). Statement
  triggers with transition tables keep `discovery_rules` / `discovered_objects` in step **in the
  same transaction**, whatever writes them (the collector, the bind and unbind, the 1.10 set and
  instance endpoints, foreign-key actions). An instance's change that only moves `last_seen`
  (the attribute refresh of every collection) is not copied, so the collection's write load does
  not double: `last_seen` of an instance-set object is the time of its last change.
- The mirror is re-synchronised once (rules, then objects): a set or instance written between
  0050 and this revision is copied, a copy whose 1.10 row is gone is removed.
- Keep-in-sync (ש5) objects get `attributes.known = true` for the keys of the 1.10 `known` list,
  so the rule's objects carry exactly the two lists (`known`, `ignored`) the sync needs; from
  now on `netmon.links.discovery` reads them there and writes the 1.10 row beside them.
- A unique index on `discovered_objects (legacy_instance_id)` for the mirror's joins.

downgrade: the triggers, their functions and the index are dropped and the `known` marks are
removed; nothing of 1.10 is touched (the 1.10 tables were never altered). 0050's downgrade keeps
its refusal for what only 1.11 has (rules that are not a copy of a 1.10 row, e.g. an interface
rule, and device-template links).
"""

from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0052"
down_revision = "0051"  # 0051_device_kind (1.11 stage B)
branch_labels = None
depends_on = None

PLACEHOLDER = "DISCOVERY-RUNTIME"

_RULE_COLS = (
    "link_id, item_key, kind, auto_add, rules, exclude, max_objects, keep_days, missing_policy, "
    "missing_days, sync_interval_s, last_sync_at, last_result, capped, legacy_source, "
    "legacy_set_id"
)
_RULE_FROM_SET = (
    "n.binding_id, n.set_key, 'instance_set', n.auto_add, n.rules, n.exclude, n.max_instances, "
    "0, n.missing_policy, n.missing_days, n.sync_interval_s, n.last_sync_at, "
    "n.last_sync_result, n.capped, 'instance_set', n.id"
)
_RULE_SET = (
    "link_id = n.binding_id, item_key = n.set_key, auto_add = n.auto_add, rules = n.rules, "
    "exclude = n.exclude, max_objects = n.max_instances, missing_policy = n.missing_policy, "
    "missing_days = n.missing_days, sync_interval_s = n.sync_interval_s, "
    "last_sync_at = n.last_sync_at, last_result = n.last_sync_result, capped = n.capped, "
    "updated_at = now()"
)
_RULE_DIFF = (
    "(r.link_id, r.item_key, r.auto_add, r.rules, r.exclude, r.max_objects, r.missing_policy, "
    "r.missing_days, r.sync_interval_s, r.last_sync_at, r.last_result, r.capped) IS DISTINCT "
    "FROM (n.binding_id, n.set_key::text, n.auto_add, n.rules, n.exclude, n.max_instances, "
    "n.missing_policy, n.missing_days::smallint, n.sync_interval_s, n.last_sync_at, "
    "n.last_sync_result, n.capped)"
)
_OBJ_COLS = (
    "rule_id, key, label, attributes, present, first_seen, last_seen, missing_since, monitor, "
    "sensor_id, legacy_instance_id"
)
_OBJ_FROM_INST = (
    "r.id, n.key, n.label, n.attributes, n.present, n.first_seen, n.last_seen, n.missing_since, "
    "n.monitor, n.sensor_id, n.id"
)
_OBJ_SET = (
    "key = n.key, label = n.label, attributes = n.attributes, present = n.present, "
    "first_seen = n.first_seen, last_seen = n.last_seen, missing_since = n.missing_since, "
    "monitor = n.monitor, sensor_id = n.sensor_id"
)
# a change of last_seen alone is not copied (the attribute refresh of every collection)
_OBJ_DIFF = (
    "(d.key, d.label, d.attributes, d.present, d.first_seen, d.missing_since, d.monitor, "
    "d.sensor_id) IS DISTINCT FROM (n.key::text, n.label::text, n.attributes, n.present, "
    "n.first_seen, n.missing_since, n.monitor, n.sensor_id)"
)

FUNCTIONS = {
    "netmon_dr_sets_ins": f"""
        INSERT INTO discovery_rules ({_RULE_COLS}) SELECT {_RULE_FROM_SET} FROM nr n
        ON CONFLICT DO NOTHING;""",
    "netmon_dr_sets_upd": f"""
        UPDATE discovery_rules r SET {_RULE_SET} FROM nr n
        WHERE r.legacy_set_id = n.id AND {_RULE_DIFF};""",
    "netmon_dr_sets_del": """
        DELETE FROM discovery_rules r USING orows o WHERE r.legacy_set_id = o.id;""",
    "netmon_dr_inst_ins": f"""
        INSERT INTO discovered_objects ({_OBJ_COLS}) SELECT {_OBJ_FROM_INST} FROM nr n
        JOIN discovery_rules r ON r.legacy_set_id = n.set_id
        ON CONFLICT (rule_id, key) DO UPDATE SET label = EXCLUDED.label,
            attributes = EXCLUDED.attributes, present = EXCLUDED.present,
            first_seen = EXCLUDED.first_seen, last_seen = EXCLUDED.last_seen,
            missing_since = EXCLUDED.missing_since, monitor = EXCLUDED.monitor,
            sensor_id = EXCLUDED.sensor_id, legacy_instance_id = EXCLUDED.legacy_instance_id;""",
    "netmon_dr_inst_upd": f"""
        UPDATE discovered_objects d SET {_OBJ_SET} FROM nr n
        WHERE d.legacy_instance_id = n.id AND {_OBJ_DIFF};""",
    "netmon_dr_inst_del": """
        DELETE FROM discovered_objects d USING orows o WHERE d.legacy_instance_id = o.id;""",
}
# trigger -> (table, event, transition, function); one event per trigger (transition tables)
TRIGGERS = {
    "netmon_dr_sets_ins": ("infra_instance_sets", "INSERT", "NEW TABLE AS nr"),
    "netmon_dr_sets_upd": ("infra_instance_sets", "UPDATE", "NEW TABLE AS nr"),
    "netmon_dr_sets_del": ("infra_instance_sets", "DELETE", "OLD TABLE AS orows"),
    "netmon_dr_inst_ins": ("infra_instances", "INSERT", "NEW TABLE AS nr"),
    "netmon_dr_inst_upd": ("infra_instances", "UPDATE", "NEW TABLE AS nr"),
    "netmon_dr_inst_del": ("infra_instances", "DELETE", "OLD TABLE AS orows"),
}

RESYNC = [
    # rules: drop copies whose set is gone, add the missing ones, refresh the rest
    "DELETE FROM discovery_rules r WHERE r.legacy_source = 'instance_set' AND NOT EXISTS "
    "(SELECT 1 FROM infra_instance_sets s WHERE s.id = r.legacy_set_id)",
    f"INSERT INTO discovery_rules ({_RULE_COLS}) SELECT {_RULE_FROM_SET} "
    "FROM infra_instance_sets n ORDER BY n.id ON CONFLICT DO NOTHING",
    f"UPDATE discovery_rules r SET {_RULE_SET} FROM infra_instance_sets n "
    f"WHERE r.legacy_set_id = n.id AND {_RULE_DIFF}",
    # objects: the same (an object of a set rule without its instance is removed)
    "DELETE FROM discovered_objects d USING discovery_rules r WHERE r.id = d.rule_id "
    "AND r.legacy_source = 'instance_set' AND NOT EXISTS "
    "(SELECT 1 FROM infra_instances i WHERE i.id = d.legacy_instance_id AND i.set_id = "
    "r.legacy_set_id)",
    f"INSERT INTO discovered_objects ({_OBJ_COLS}) SELECT {_OBJ_FROM_INST} "
    "FROM infra_instances n JOIN discovery_rules r ON r.legacy_set_id = n.set_id ORDER BY n.id "
    "ON CONFLICT (rule_id, key) DO NOTHING",
    f"UPDATE discovered_objects d SET {_OBJ_SET} FROM infra_instances n "
    f"WHERE d.legacy_instance_id = n.id AND ({_OBJ_DIFF} OR d.last_seen <> n.last_seen)",
]


def _item_key(key: Any) -> str:
    """Frozen copy of `netmon.links.keys.schema1_key_text` (as 0050)."""
    v = key if isinstance(key, list) else [key]
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False, sort_keys=True)


def upgrade() -> None:
    bind = op.get_bind()
    op.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_discovered_objects_legacy "
            "ON discovered_objects (legacy_instance_id) WHERE legacy_instance_id IS NOT NULL"
        )
    )
    for stmt in RESYNC:
        op.execute(sa.text(stmt))
    for name, body in FUNCTIONS.items():
        op.execute(
            sa.text(
                f"CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $f$ "
                f"BEGIN {body} RETURN NULL; END $f$"
            )
        )
    for name, (table, event, transition) in TRIGGERS.items():
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS {name} ON {table}"))
        op.execute(
            sa.text(
                f"CREATE TRIGGER {name} AFTER {event} ON {table} REFERENCING {transition} "
                f"FOR EACH STATEMENT EXECUTE PROCEDURE {name}()"
            )
        )
    # keep-in-sync objects: mark the keys of the 1.10 `known` list
    rows = bind.execute(
        sa.text(
            "SELECT r.id, t.known FROM discovery_rules r JOIN template_bindings b ON b.id = "
            "r.link_id JOIN device_template_sync t ON t.device_id = b.device_id AND "
            "t.template_id = b.template_id WHERE r.legacy_source = 'template_sync'"
        )
    ).all()
    for r in rows:
        keys = sorted({_item_key(k) for k in (r.known or [])})
        if keys:
            bind.execute(
                sa.text(
                    "UPDATE discovered_objects SET attributes = attributes || "
                    "'{\"known\": true}'::jsonb WHERE rule_id = :r AND key = ANY(:k)"
                ),
                {"r": r.id, "k": keys},
            )


def downgrade() -> None:
    for name, (table, _event, _transition) in TRIGGERS.items():
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS {name} ON {table}"))
    for name in FUNCTIONS:
        op.execute(sa.text(f"DROP FUNCTION IF EXISTS {name}()"))
    op.execute(sa.text("DROP INDEX IF EXISTS ux_discovered_objects_legacy"))
    op.execute(
        sa.text(
            "UPDATE discovered_objects d SET attributes = d.attributes - 'known' "
            "FROM discovery_rules r WHERE r.id = d.rule_id AND r.legacy_source = 'template_sync' "
            "AND d.attributes ? 'known'"
        )
    )
