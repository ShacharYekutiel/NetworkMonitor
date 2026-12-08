"""[infra-F0] Infrastructure foundations (infrastructure line, slice F0).

- `devices.infra_kind` (NULL = a network device).
- `sensors_type_check` rewritten with the **full** list: the 16 types of `0007` plus the nine
  binding-only types (`ux_sensors_event_type` untouched: they are not passive).
- `events_kind_check` + `infra_sync`, `infra_collection`, `infra_attr_change`,
  `infra_binding_version` (append-only).
- Tables `template_bindings`, `infra_instance_sets`, `infra_instances`, `node_credentials`,
  `infra_collection_state`, `infra_credential_backoff` (data-model § [infra-F0]).

No settings rows (toggles and limits are code defaults). Plain DDL, identical in both DB modes
(none of the tables is a hypertable), idempotent. The upgrade changes no existing row.

`downgrade()`: deletes the sensors of the nine binding-only types (their channel rows cascade;
measurements age out with the retention) and the events of the four new kinds — the CHECKs of
`0032` could not be restored otherwise —, drops the tables and the column, restores both CHECKs.

Provisional number (data-model § [infra-F0] Migration numbering): renumbered by the architect to
follow main's head when a network release reaches main.

Revision ID: 0033
Revises: 0032 (dashboards)
Create Date: 2026-12-02
"""

from __future__ import annotations

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def _q(items: tuple[str, ...]) -> str:
    return ",".join(f"'{i}'" for i in items)


# the list of `0007_phase3` (unchanged since): ping … new_mac
SENSOR_TYPES_0029 = (
    "ping",
    "snmp_system",
    "snmp_cpu",
    "snmp_memory",
    "snmp_interface",
    "http",
    "tcp_port",
    "dns",
    "snmp_custom",
    "snmp_disk",
    "snmp_walk_count",
    "trap",
    "syslog",
    "port_flap",
    "config_backup",
    "new_mac",
)
BINDING_ONLY_TYPES = (
    "win_query",
    "ssh_query",
    "exporter",
    "vsphere",
    "redfish",
    "ipmi",
    "storage_api",
    "db_query",
    "app_probe",
)
SENSOR_TYPES_0030 = SENSOR_TYPES_0029 + BINDING_ONLY_TYPES

# the list of `0023_alert_grouping` (unchanged since)
EVENT_KINDS_0029 = (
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
)
INFRA_EVENT_KINDS = ("infra_sync", "infra_collection", "infra_attr_change", "infra_binding_version")
EVENT_KINDS_0030 = EVENT_KINDS_0029 + INFRA_EVENT_KINDS

INFRA_KINDS = ("server", "hypervisor", "vm", "storage", "bmc", "service")


def _checks(sensor_types: tuple[str, ...], event_kinds: tuple[str, ...]) -> list[str]:
    return [
        "ALTER TABLE sensors DROP CONSTRAINT IF EXISTS sensors_type_check",
        "ALTER TABLE sensors ADD CONSTRAINT sensors_type_check "
        f"CHECK (type IN ({_q(sensor_types)}))",
        "ALTER TABLE events DROP CONSTRAINT IF EXISTS events_kind_check",
        f"ALTER TABLE events ADD CONSTRAINT events_kind_check CHECK (kind IN ({_q(event_kinds)}))",
    ]


UPGRADE = [
    "ALTER TABLE devices ADD COLUMN IF NOT EXISTS infra_kind text NULL",
    "ALTER TABLE devices DROP CONSTRAINT IF EXISTS devices_infra_kind_check",
    "ALTER TABLE devices ADD CONSTRAINT devices_infra_kind_check "
    f"CHECK (infra_kind IN ({_q(INFRA_KINDS)}))",
    *_checks(SENSOR_TYPES_0030, EVENT_KINDS_0030),
    """
    CREATE TABLE IF NOT EXISTS template_bindings (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        device_id integer NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
        template_id varchar(32) NOT NULL CONSTRAINT template_bindings_template_id_check
            CHECK (template_id ~ '^[a-z][a-z0-9_]{1,31}$'),
        template_version integer NOT NULL CONSTRAINT template_bindings_template_version_check
            CHECK (template_version >= 1),
        template_source text NOT NULL CONSTRAINT template_bindings_template_source_check
            CHECK (template_source IN ('builtin','user')),
        instance_key varchar(128) NOT NULL DEFAULT '',
        params jsonb NOT NULL DEFAULT '{}',
        resolved jsonb NOT NULL,
        resolved_digest char(64) NOT NULL,
        detected_version varchar(64) NULL,
        detected_facts jsonb NULL,
        detected_at timestamptz NULL,
        version_status text NULL CONSTRAINT template_bindings_version_status_check
            CHECK (version_status IN ('supported','best_effort','newer','unknown')),
        variant_choice jsonb NOT NULL DEFAULT '{}',
        state text NOT NULL DEFAULT 'active' CONSTRAINT template_bindings_state_check
            CHECK (state IN ('active','paused')),
        skipped_version integer NULL,
        created_by integer NULL REFERENCES users(id) ON DELETE SET NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_template_bindings "
    "ON template_bindings (device_id, template_id, instance_key)",
    "CREATE INDEX IF NOT EXISTS ix_template_bindings_template ON template_bindings (template_id)",
    """
    CREATE TABLE IF NOT EXISTS infra_instance_sets (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        binding_id integer NOT NULL REFERENCES template_bindings(id) ON DELETE CASCADE,
        device_id integer NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
        set_key varchar(32) NOT NULL,
        auto_add text NOT NULL DEFAULT 'rules' CONSTRAINT infra_instance_sets_auto_add_check
            CHECK (auto_add IN ('off','rules')),
        rules jsonb NULL,
        exclude jsonb NULL,
        max_instances integer NOT NULL CONSTRAINT infra_instance_sets_max_instances_check
            CHECK (max_instances >= 1),
        missing_policy text NOT NULL CONSTRAINT infra_instance_sets_missing_policy_check
            CHECK (missing_policy IN ('alert','warning','pause_after_days')),
        missing_days smallint NOT NULL DEFAULT 7 CONSTRAINT infra_instance_sets_missing_days_check
            CHECK (missing_days BETWEEN 1 AND 365),
        sync_interval_s integer NOT NULL DEFAULT 3600
            CONSTRAINT infra_instance_sets_sync_interval_s_check
            CHECK (sync_interval_s BETWEEN 600 AND 86400),
        last_sync_at timestamptz NULL,
        last_sync_result jsonb NULL,
        capped boolean NOT NULL DEFAULT false,
        CONSTRAINT ux_infra_instance_sets UNIQUE (binding_id, set_key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_infra_instance_sets_device ON infra_instance_sets (device_id)",
    """
    CREATE TABLE IF NOT EXISTS infra_instances (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        set_id integer NOT NULL REFERENCES infra_instance_sets(id) ON DELETE CASCADE,
        key varchar(256) NOT NULL,
        label varchar(256) NOT NULL,
        attributes jsonb NOT NULL DEFAULT '{}',
        present boolean NOT NULL DEFAULT true,
        first_seen timestamptz NOT NULL,
        last_seen timestamptz NOT NULL,
        missing_since timestamptz NULL,
        monitor text NOT NULL DEFAULT 'auto' CONSTRAINT infra_instances_monitor_check
            CHECK (monitor IN ('auto','on','off')),
        sensor_id integer NULL REFERENCES sensors(id) ON DELETE SET NULL,
        CONSTRAINT ux_infra_instances UNIQUE (set_id, key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_infra_instances_sensor ON infra_instances (sensor_id) "
    "WHERE sensor_id IS NOT NULL",
    """
    CREATE TABLE IF NOT EXISTS node_credentials (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        kind text NOT NULL CONSTRAINT node_credentials_kind_check
            CHECK (kind ~ '^[a-z][a-z0-9_]{1,31}$'),
        group_id integer NULL REFERENCES groups(id) ON DELETE CASCADE,
        device_id integer NULL REFERENCES devices(id) ON DELETE CASCADE,
        data jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT ck_node_credentials_owner CHECK (num_nonnulls(group_id, device_id) = 1),
        CONSTRAINT ux_node_credentials_group UNIQUE (group_id, kind),
        CONSTRAINT ux_node_credentials_device UNIQUE (device_id, kind)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS infra_collection_state (
        device_id integer REFERENCES devices(id) ON DELETE CASCADE,
        source text NOT NULL,
        state text NOT NULL CONSTRAINT infra_collection_state_state_check
            CHECK (state IN ('ok','failed','backoff','disabled')),
        last_success_at timestamptz NULL,
        last_attempt_at timestamptz NULL,
        error_step text NULL,
        error_class text NULL,
        error text NULL CONSTRAINT infra_collection_state_error_check
            CHECK (char_length(error) <= 300),
        auth_failures smallint NOT NULL DEFAULT 0,
        backoff_until timestamptz NULL,
        credential_ref varchar(64) NULL,
        PRIMARY KEY (device_id, source)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS infra_credential_backoff (
        credential_ref varchar(64) PRIMARY KEY,
        paused_until timestamptz NOT NULL,
        failed_targets integer NOT NULL,
        since timestamptz NOT NULL
    )
    """,
]

DOWNGRADE = [
    # rows the 0032 CHECKs would refuse (the binding sensors' channels cascade)
    f"DELETE FROM sensors WHERE type IN ({_q(BINDING_ONLY_TYPES)})",
    f"DELETE FROM events WHERE kind IN ({_q(INFRA_EVENT_KINDS)})",
    "DROP TABLE IF EXISTS infra_credential_backoff",
    "DROP TABLE IF EXISTS infra_collection_state",
    "DROP TABLE IF EXISTS node_credentials",
    "DROP TABLE IF EXISTS infra_instances",
    "DROP TABLE IF EXISTS infra_instance_sets",
    "DROP TABLE IF EXISTS template_bindings",
    *_checks(SENSOR_TYPES_0029, EVENT_KINDS_0029),
    "ALTER TABLE devices DROP CONSTRAINT IF EXISTS devices_infra_kind_check",
    "ALTER TABLE devices DROP COLUMN IF EXISTS infra_kind",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
