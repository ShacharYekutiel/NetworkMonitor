"""[infra-S1] VMware vCenter / ESXi (infrastructure line, slice S1).

- Tables `infra_objects`, `infra_relations`, `infra_vsphere_sources`,
  `infra_inventory_conditions`, `infra_promotion_rules` (data-model § [infra-S1]).
- `template_bindings.via_binding_id` / `object_ref` (+ CHECK: both or neither).
- `maintenance_windows.infra_follow` (NULL for every existing and user-made window).
- `devices_dependency_mode_check` / `groups_dependency_mode_check` + `infra` (append-only).
- `infra_collection_state_state_check` + `blocked`.
- `events_kind_check` + `infra_object_change` (append-only).

No sensor type is added (`vsphere` exists since `0030`): `sensors_type_check` is untouched. No
settings rows (the keys are code defaults). Plain DDL, identical in both DB modes (none of the
tables is a hypertable), idempotent. The upgrade changes no existing row: new tables empty, new
columns NULL, the widened CHECKs accept every old value.

Two indexes beyond the data-model list, both only for foreign-key cascades (reported to the
architect with S1-M): `ix_infra_objects_source_device` (every device delete in the product looks
up `infra_objects.source_device_id`) and `ix_infra_relations_object` (a purge / binding delete
of many objects looks up `infra_relations.to_object_id` once per object). `UNIQUE (device_id)
where not null` and the listed `ix_infra_objects_device` are one partial unique index,
`ux_infra_objects_device`.

`downgrade()`: deletes the inventory-condition sensors (`config->>'query' =
'inventory.condition'`; their channel rows cascade), the events of kind `infra_object_change` and
the host-maintenance follow windows; sets `dependency_mode = 'none'` where it is `infra` — no
suppression after the downgrade, the safe reading — and `state = 'failed'` where it is `blocked`;
then drops the tables and columns and restores the four CHECKs to their `0031` lists. Via-bindings
stay as bindings (their `via_binding_id` / `object_ref` are dropped with the columns).

Provisional number (data-model § [infra-F0] Migration numbering): renumbered by the architect to
follow main's head when a network release reaches main.

Revision ID: 0032
Revises: 0031 (kiosk display)
Create Date: 2026-12-03
"""

from __future__ import annotations

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def _q(items: tuple[str, ...]) -> str:
    return ",".join(f"'{i}'" for i in items)


# the list of `0030_infra_foundations` (unchanged by `0031`)
EVENT_KINDS_0031 = (
    "status_change",
    "notification",
    "system",
    "discovery",
    "acknowledge",
    "maintenance",
    "notification_sent",
    "port_change",
    "config_change",
    "new_device",
    "sensor_flapping",
    "alert_grouped",
    "notification_held",
    "infra_sync",
    "infra_collection",
    "infra_attr_change",
    "infra_binding_version",
)
S1_EVENT_KINDS = ("infra_object_change",)
EVENT_KINDS_0032 = EVENT_KINDS_0031 + S1_EVENT_KINDS

# `0004_phase2b1` (unchanged since)
DEPENDENCY_MODES_0031 = ("inherit", "none", "device")
DEPENDENCY_MODES_0032 = DEPENDENCY_MODES_0031 + ("infra",)

# `0030_infra_foundations`
COLLECTION_STATES_0031 = ("ok", "failed", "backoff", "disabled")
COLLECTION_STATES_0032 = COLLECTION_STATES_0031 + ("blocked",)

OBJECT_TYPES = ("datacenter", "cluster", "host", "vm", "datastore", "resource_pool", "folder")
RELATION_KINDS = ("runs_on", "member_of", "uses_storage", "managed_by", "hosts_app", "backed_by")
RELATION_SOURCES = ("vsphere", "manual")
PRIVILEGE_STATES = ("not_checked", "read_only", "excess", "unknown")
CONDITIONS = (
    "power_off_unexpected",
    "snapshot_age",
    "tools_not_running",
    "heartbeat_lost",
    "guest_disk_full",
)


def _checks(
    dependency_modes: tuple[str, ...],
    collection_states: tuple[str, ...],
    event_kinds: tuple[str, ...],
) -> list[str]:
    out: list[str] = []
    for table in ("devices", "groups"):
        out += [
            f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {table}_dependency_mode_check",
            f"ALTER TABLE {table} ADD CONSTRAINT {table}_dependency_mode_check "
            f"CHECK (dependency_mode IN ({_q(dependency_modes)}))",
        ]
    return [
        *out,
        "ALTER TABLE infra_collection_state DROP CONSTRAINT IF EXISTS "
        "infra_collection_state_state_check",
        "ALTER TABLE infra_collection_state ADD CONSTRAINT infra_collection_state_state_check "
        f"CHECK (state IN ({_q(collection_states)}))",
        "ALTER TABLE events DROP CONSTRAINT IF EXISTS events_kind_check",
        f"ALTER TABLE events ADD CONSTRAINT events_kind_check CHECK (kind IN ({_q(event_kinds)}))",
    ]


UPGRADE = [
    *_checks(DEPENDENCY_MODES_0032, COLLECTION_STATES_0032, EVENT_KINDS_0032),
    # template_bindings: collection through a vCenter binding
    "ALTER TABLE template_bindings ADD COLUMN IF NOT EXISTS via_binding_id integer NULL "
    "REFERENCES template_bindings(id) ON DELETE CASCADE",
    "ALTER TABLE template_bindings ADD COLUMN IF NOT EXISTS object_ref varchar(64) NULL",
    "ALTER TABLE template_bindings DROP CONSTRAINT IF EXISTS template_bindings_via_check",
    "ALTER TABLE template_bindings ADD CONSTRAINT template_bindings_via_check "
    "CHECK ((via_binding_id IS NULL) = (object_ref IS NULL))",
    # maintenance_windows: host maintenance mode follow windows
    "ALTER TABLE maintenance_windows ADD COLUMN IF NOT EXISTS infra_follow text NULL "
    "CONSTRAINT maintenance_windows_infra_follow_check CHECK (infra_follow IN ('host'))",
    f"""
    CREATE TABLE IF NOT EXISTS infra_objects (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        binding_id integer NOT NULL REFERENCES template_bindings(id) ON DELETE CASCADE,
        source_device_id integer NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
        type text NOT NULL CONSTRAINT infra_objects_type_check
            CHECK (type IN ({_q(OBJECT_TYPES)})),
        ref varchar(64) NOT NULL,
        uuid varchar(64) NULL,
        name varchar(256) NOT NULL,
        parent_ref varchar(64) NULL,
        attributes jsonb NOT NULL DEFAULT '{{}}',
        conditions jsonb NOT NULL DEFAULT '{{}}',
        device_id integer NULL REFERENCES devices(id) ON DELETE SET NULL,
        first_seen timestamptz NOT NULL,
        last_seen timestamptz NOT NULL,
        deleted_at timestamptz NULL,
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT ux_infra_objects_ref UNIQUE (binding_id, ref)
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_infra_objects_device ON infra_objects (device_id) "
    "WHERE device_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_infra_objects_list "
    "ON infra_objects (binding_id, type, lower(name), id) WHERE deleted_at IS NULL",
    "CREATE INDEX IF NOT EXISTS ix_infra_objects_removed "
    "ON infra_objects (binding_id, type, deleted_at) WHERE deleted_at IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_infra_objects_uuid ON infra_objects (binding_id, uuid)",
    "CREATE INDEX IF NOT EXISTS ix_infra_objects_source_device ON infra_objects (source_device_id)",
    f"""
    CREATE TABLE IF NOT EXISTS infra_relations (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        from_device_id integer NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
        kind text NOT NULL CONSTRAINT infra_relations_kind_check
            CHECK (kind IN ({_q(RELATION_KINDS)})),
        to_device_id integer NULL REFERENCES devices(id) ON DELETE CASCADE,
        to_object_id bigint NULL REFERENCES infra_objects(id) ON DELETE CASCADE,
        source text NOT NULL CONSTRAINT infra_relations_source_check
            CHECK (source IN ({_q(RELATION_SOURCES)})),
        binding_id integer NULL REFERENCES template_bindings(id) ON DELETE CASCADE,
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT infra_relations_target_check
            CHECK (num_nonnulls(to_device_id, to_object_id) >= 1),
        CONSTRAINT infra_relations_self_check
            CHECK (to_device_id IS DISTINCT FROM from_device_id)
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_infra_relations ON infra_relations "
    "(from_device_id, kind, COALESCE(to_device_id, 0), COALESCE(to_object_id, 0))",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_infra_relations_runs_on ON infra_relations "
    "(from_device_id) WHERE kind = 'runs_on'",
    "CREATE INDEX IF NOT EXISTS ix_infra_relations_to ON infra_relations (to_device_id)",
    "CREATE INDEX IF NOT EXISTS ix_infra_relations_object ON infra_relations (to_object_id) "
    "WHERE to_object_id IS NOT NULL",
    f"""
    CREATE TABLE IF NOT EXISTS infra_vsphere_sources (
        binding_id integer PRIMARY KEY REFERENCES template_bindings(id) ON DELETE CASCADE,
        api_type text NULL,
        hosts_group_id integer NULL REFERENCES groups(id) ON DELETE SET NULL,
        hosts_confirmed_at timestamptz NULL,
        hosts_auto_add boolean NOT NULL DEFAULT true,
        privilege_state text NOT NULL DEFAULT 'not_checked'
            CONSTRAINT infra_vsphere_sources_privilege_state_check
            CHECK (privilege_state IN ({_q(PRIVILEGE_STATES)})),
        privileges_excess jsonb NOT NULL DEFAULT '[]',
        privileges_digest char(64) NULL,
        privileges_checked_at timestamptz NULL,
        privilege_method text NULL,
        risk_accepted_digest char(64) NULL,
        risk_accepted_at timestamptz NULL,
        risk_accepted_by integer NULL REFERENCES users(id) ON DELETE SET NULL,
        last_update_at timestamptz NULL,
        inventory_counts jsonb NOT NULL DEFAULT '{{}}',
        pending_hosts jsonb NULL
    )
    """,
    # [S1-14] a bind-time host choice waiting for the first inventory (lead ruling); the
    # ALTER for databases that ran this provisional migration before the column existed
    "ALTER TABLE infra_vsphere_sources ADD COLUMN IF NOT EXISTS pending_hosts jsonb NULL",
    f"""
    CREATE TABLE IF NOT EXISTS infra_inventory_conditions (
        binding_id integer NOT NULL REFERENCES template_bindings(id) ON DELETE CASCADE,
        condition text NOT NULL CONSTRAINT infra_inventory_conditions_condition_check
            CHECK (condition IN ({_q(CONDITIONS)})),
        enabled boolean NOT NULL,
        params jsonb NOT NULL,
        sensor_id integer NULL REFERENCES sensors(id) ON DELETE SET NULL,
        updated_at timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (binding_id, condition)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS infra_promotion_rules (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        binding_id integer NOT NULL REFERENCES template_bindings(id) ON DELETE CASCADE,
        name varchar(128) NOT NULL,
        enabled boolean NOT NULL DEFAULT false,
        match jsonb NOT NULL,
        group_id integer NULL REFERENCES groups(id) ON DELETE SET NULL,
        templates jsonb NOT NULL DEFAULT '[]',
        add_ping boolean NOT NULL DEFAULT true,
        sort_order integer NOT NULL DEFAULT 0,
        definition_digest char(64) NOT NULL,
        previewed_digest char(64) NULL,
        last_run_at timestamptz NULL,
        last_result jsonb NULL,
        created_by integer NULL REFERENCES users(id) ON DELETE SET NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_infra_promotion_rules_name "
    "ON infra_promotion_rules (binding_id, lower(name))",
]

DOWNGRADE = [
    # rows the 0031 CHECKs would refuse, and rows that mean nothing without the dropped columns
    "DELETE FROM sensors WHERE config->>'query' = 'inventory.condition'",
    f"DELETE FROM events WHERE kind IN ({_q(S1_EVENT_KINDS)})",
    # follow windows (guarded: an idempotent re-run finds the column gone)
    """
    DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'maintenance_windows' AND column_name = 'infra_follow') THEN
            DELETE FROM maintenance_windows WHERE infra_follow IS NOT NULL;
        END IF;
    END $$
    """,
    "UPDATE devices SET dependency_mode = 'none' WHERE dependency_mode = 'infra'",
    "UPDATE groups SET dependency_mode = 'none' WHERE dependency_mode = 'infra'",
    "UPDATE infra_collection_state SET state = 'failed' WHERE state = 'blocked'",
    "DROP TABLE IF EXISTS infra_promotion_rules",
    "DROP TABLE IF EXISTS infra_inventory_conditions",
    "DROP TABLE IF EXISTS infra_vsphere_sources",
    "DROP TABLE IF EXISTS infra_relations",
    "DROP TABLE IF EXISTS infra_objects",
    "ALTER TABLE maintenance_windows DROP COLUMN IF EXISTS infra_follow",
    "ALTER TABLE template_bindings DROP CONSTRAINT IF EXISTS template_bindings_via_check",
    "ALTER TABLE template_bindings DROP COLUMN IF EXISTS object_ref",
    "ALTER TABLE template_bindings DROP COLUMN IF EXISTS via_binding_id",
    *_checks(DEPENDENCY_MODES_0031, COLLECTION_STATES_0031, EVENT_KINDS_0031),
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
