"""[scope] Multi-sensor alert rule scope (release 1.8.0).

- `alert_rules.scope_mode` (`all` | `selected`, default `all`) and `alert_rules.scope_sensor_types`
  (text[], default `{}`).
- `alert_rule_sensors`, `alert_rule_groups`, `alert_rule_devices`: the rule's chosen sensors,
  groups (any depth below) and devices; each reference has an FK ON DELETE CASCADE, so a deleted
  sensor / device / group drops out of the scope while the rule (and its mode) stays - a rule is
  never widened by a deletion.
- `alert_rule_covers(rule_id, sensor_id)` and `alert_rule_group_chain(group_id)`: the engine's
  per-(rule, sensor) matching (data-model "[scope] Matching").
- Data: a rule with `sensor_id` N becomes `selected` + `alert_rule_sensors` (N); a rule with
  `sensor_id` NULL stays `all`. Then `alert_rules.sensor_id` is dropped. No behaviour change.

Plain DDL, identical in TimescaleDB and plain PostgreSQL mode (none of the touched tables is a
hypertable); idempotent; no settings rows.

`downgrade()`: a rule whose scope is exactly one sensor gets `sensor_id` back; a `selected` rule
that cannot be represented by one sensor (several sensors, types, groups, devices, or nothing
left) is **disabled** and its name gets the suffix ` [scope lost in downgrade]` (never widened to
all sensors: an older release reads `sensor_id` NULL as "all sensors"). `all` rules are unchanged.

Numbering: release 1.9.0 has its own `0025`; it is renumbered when the branches meet.

Revision ID: 0025
Revises: 0024 (existing problems on rule create / enable)
Create Date: 2026-11-30
"""

from __future__ import annotations

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

DOWNGRADE_SUFFIX = " [scope lost in downgrade]"

GROUP_CHAIN_FN = """
CREATE OR REPLACE FUNCTION alert_rule_group_chain(p_group integer)
RETURNS integer[] LANGUAGE sql STABLE AS $fn$
    WITH RECURSIVE c(id) AS (
        SELECT p_group
        UNION
        SELECT g.parent_id FROM groups g JOIN c ON g.id = c.id WHERE g.parent_id IS NOT NULL
    )
    SELECT COALESCE(array_agg(id), '{}') FROM c WHERE id IS NOT NULL
$fn$
"""

# data-model "[scope] Matching": a sensor matches a `selected` rule when it is one of the rule's
# sensors, or (a filter exists) its type is listed or no type is listed, and its device is listed
# or its group / an ancestor is listed or neither devices nor groups are listed.
COVERS_FN = """
CREATE OR REPLACE FUNCTION alert_rule_covers(p_rule integer, p_sensor integer)
RETURNS boolean LANGUAGE sql STABLE AS $fn$
    SELECT COALESCE((
        SELECT r.scope_mode = 'all'
            OR EXISTS (SELECT 1 FROM alert_rule_sensors x
                       WHERE x.rule_id = r.id AND x.sensor_id = p_sensor)
            OR ((cardinality(r.scope_sensor_types) > 0
                 OR EXISTS (SELECT 1 FROM alert_rule_groups x WHERE x.rule_id = r.id)
                 OR EXISTS (SELECT 1 FROM alert_rule_devices x WHERE x.rule_id = r.id))
                AND EXISTS (
                    SELECT 1 FROM sensors se JOIN devices d ON d.id = se.device_id
                    WHERE se.id = p_sensor
                      AND (cardinality(r.scope_sensor_types) = 0
                           OR se.type = ANY(r.scope_sensor_types))
                      AND ((NOT EXISTS (SELECT 1 FROM alert_rule_groups x WHERE x.rule_id = r.id)
                            AND NOT EXISTS (SELECT 1 FROM alert_rule_devices x
                                            WHERE x.rule_id = r.id))
                           OR EXISTS (SELECT 1 FROM alert_rule_devices x
                                      WHERE x.rule_id = r.id AND x.device_id = se.device_id)
                           OR EXISTS (SELECT 1
                                      FROM unnest(alert_rule_group_chain(d.group_id)) AS c(id)
                                      JOIN alert_rule_groups x
                                        ON x.rule_id = r.id AND x.group_id = c.id))))
        FROM alert_rules r WHERE r.id = p_rule
    ), false)
$fn$
"""


def _ref_table(name: str, col: str, target: str) -> list[str]:
    return [
        f"""
        CREATE TABLE IF NOT EXISTS {name} (
            rule_id integer NOT NULL REFERENCES alert_rules(id) ON DELETE CASCADE,
            {col} integer NOT NULL REFERENCES {target}(id) ON DELETE CASCADE,
            PRIMARY KEY (rule_id, {col})
        )""",
        f"CREATE INDEX IF NOT EXISTS ix_{name}_{col} ON {name} ({col})",
    ]


UPGRADE = [
    "ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS scope_mode text NOT NULL DEFAULT 'all'",
    "ALTER TABLE alert_rules DROP CONSTRAINT IF EXISTS alert_rules_scope_mode_check",
    "ALTER TABLE alert_rules ADD CONSTRAINT alert_rules_scope_mode_check "
    "CHECK (scope_mode IN ('all','selected'))",
    "ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS scope_sensor_types text[] NOT NULL "
    "DEFAULT '{}'",
    *_ref_table("alert_rule_sensors", "sensor_id", "sensors"),
    *_ref_table("alert_rule_groups", "group_id", "groups"),
    *_ref_table("alert_rule_devices", "device_id", "devices"),
    # existing rows: sensor_id N -> selected + [N]; NULL -> all (only while the column exists)
    """
    DO $do$
    BEGIN
        IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema()
                   AND table_name = 'alert_rules' AND column_name = 'sensor_id') THEN
            INSERT INTO alert_rule_sensors (rule_id, sensor_id)
                SELECT id, sensor_id FROM alert_rules WHERE sensor_id IS NOT NULL
                ON CONFLICT DO NOTHING;
            UPDATE alert_rules SET scope_mode = 'selected' WHERE sensor_id IS NOT NULL;
            ALTER TABLE alert_rules DROP COLUMN sensor_id;
        END IF;
    END
    $do$
    """,
    GROUP_CHAIN_FN,
    COVERS_FN,
]

DOWNGRADE = [
    "ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS sensor_id integer NULL "
    "REFERENCES sensors(id) ON DELETE CASCADE",
    # exactly one sensor and nothing else -> that sensor
    """
    UPDATE alert_rules r SET sensor_id = (
        SELECT x.sensor_id FROM alert_rule_sensors x WHERE x.rule_id = r.id)
    WHERE r.scope_mode = 'selected' AND cardinality(r.scope_sensor_types) = 0
      AND (SELECT count(*) FROM alert_rule_sensors x WHERE x.rule_id = r.id) = 1
      AND NOT EXISTS (SELECT 1 FROM alert_rule_groups x WHERE x.rule_id = r.id)
      AND NOT EXISTS (SELECT 1 FROM alert_rule_devices x WHERE x.rule_id = r.id)
    """,
    # anything else that is not `all` cannot be represented: disabled, never widened
    f"""
    UPDATE alert_rules SET enabled = false,
        name = left(name, {128 - len(DOWNGRADE_SUFFIX)}) || '{DOWNGRADE_SUFFIX}',
        updated_at = now()
    WHERE scope_mode = 'selected' AND sensor_id IS NULL
    """,
    "DROP FUNCTION IF EXISTS alert_rule_covers(integer, integer)",
    "DROP FUNCTION IF EXISTS alert_rule_group_chain(integer)",
    "DROP TABLE IF EXISTS alert_rule_devices",
    "DROP TABLE IF EXISTS alert_rule_groups",
    "DROP TABLE IF EXISTS alert_rule_sensors",
    "ALTER TABLE alert_rules DROP CONSTRAINT IF EXISTS alert_rules_scope_mode_check",
    "ALTER TABLE alert_rules DROP COLUMN IF EXISTS scope_sensor_types",
    "ALTER TABLE alert_rules DROP COLUMN IF EXISTS scope_mode",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
