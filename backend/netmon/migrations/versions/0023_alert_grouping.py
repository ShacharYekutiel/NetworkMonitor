"""[grouping] Per-device alert grouping and pending-notification visibility (release 1.8.0).

- `groups` / `devices`: `alert_grouping` (inherit | on | off) and the nullable values
  `alert_grouping_min_sensors` (2-50), `alert_grouping_window_s` (0-300),
  `alert_grouping_join_max_age_h` (0-720); NULL = inherit.
- `alert_rules.grouping_mode` (NULL | wait | immediate).
- `device_incidents`, `device_incident_members` (data-model "[grouping] device_incidents").
- `alert_state`: `incident_id` (FK ON DELETE SET NULL), `incident_hold`, `hold_reason`,
  `hold_since`, `hold_until`.
- `events`: `incident_id`, `hold_reason`, `hold_until`, `cause_event_id`; kinds
  `alert_grouped`, `notification_held`. A trigger keeps the 1.7.0 `noise` of a
  `notification_held` row equal to the `noise` of its cause `status_change` row (data-model
  "[grouping] Events", merge rule with [if-noise]).

No settings rows are written: every key has a code default, so grouping is ON on an upgraded
install. Plain DDL, identical in TimescaleDB and plain PostgreSQL mode (none of the touched
tables is a hypertable); constant defaults / NULL columns are catalog-only. Idempotent.

`downgrade()` releases held rows (`due_at = now()`, so an older release sends them), deletes the
new event kinds, restores the 1.7.0 kind check and drops everything this revision added
(including the six settings rows).

Numbering: planned as `0022` on top of the interface-noise branch (`0020`); renumbered at the 1.8.0
integration after release 1.7.0 (connection profiles `0019`, interface noise `0020` / `0021`, account
preferences `0022_user_preferences`). `PREVIOUS_EVENT_KINDS` is the kind list as of `0022` (1.7.0:
`0020` added `sensor_flapping`, `0021` / `0022` add none); `alert_grouped` and `notification_held` are
added on top of it.

Revision ID: 0023 (data-model "[grouping] Migration (0023)").
Revises: 0022 (account preferences, head of release 1.7.0)
Create Date: 2026-11-26
"""

from __future__ import annotations

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

# the kind list as of the revision below this one (0022; 1.7.0: 0020 added `sensor_flapping`)
PREVIOUS_EVENT_KINDS = (
    "'status_change','notification','system','discovery','acknowledge','maintenance',"
    "'notification_sent','port_change','config_change','new_device','sensor_flapping'"
)
NEW_EVENT_KINDS = PREVIOUS_EVENT_KINDS + ",'alert_grouped','notification_held'"
HOLD_REASONS = "'rule_delay','dependency','grouping_window','maintenance','flapping'"
SETTINGS_KEYS = (
    "alert_grouping_enabled",
    "alert_grouping_min_sensors",
    "alert_grouping_window_s",
    "alert_grouping_join_max_age_h",
    "alert_grouping_mode",
    "alert_hold_events_enabled",
)


def _overrides(table: str) -> list[str]:
    out = [
        f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS alert_grouping text NOT NULL "
        "DEFAULT 'inherit'",
        f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {table}_alert_grouping_check",
        f"ALTER TABLE {table} ADD CONSTRAINT {table}_alert_grouping_check "
        "CHECK (alert_grouping IN ('inherit','on','off'))",
    ]
    for col, lo, hi in (
        ("alert_grouping_min_sensors", 2, 50),
        ("alert_grouping_window_s", 0, 300),
        ("alert_grouping_join_max_age_h", 0, 720),
    ):
        out += [
            f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} integer NULL",
            f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {table}_{col}_check",
            f"ALTER TABLE {table} ADD CONSTRAINT {table}_{col}_check "
            f"CHECK ({col} IS NULL OR {col} BETWEEN {lo} AND {hi})",
        ]
    return out


UPGRADE = [
    *_overrides("groups"),
    *_overrides("devices"),
    "ALTER TABLE alert_rules ADD COLUMN IF NOT EXISTS grouping_mode text NULL",
    "ALTER TABLE alert_rules DROP CONSTRAINT IF EXISTS alert_rules_grouping_mode_check",
    "ALTER TABLE alert_rules ADD CONSTRAINT alert_rules_grouping_mode_check "
    "CHECK (grouping_mode IN ('wait','immediate'))",
    """
    CREATE TABLE IF NOT EXISTS device_incidents (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        device_id integer NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
        state text NOT NULL CHECK (state IN ('open','growing','notified','partially_recovered',
                                             'recovered','released')),
        close_reason text NULL CHECK (close_reason IN ('recovered','below_threshold',
                                                       'maintenance','no_members','grouping_off')),
        kind text NULL CHECK (kind IN ('probably_down','multiple_problems')),
        accepting boolean NOT NULL DEFAULT true,
        min_sensors integer NOT NULL,
        window_s integer NOT NULL,
        join_max_age_s integer NOT NULL,
        opened_at timestamptz NOT NULL,
        decide_at timestamptz NULL,
        notified_at timestamptz NULL,
        problem_since timestamptz NOT NULL,
        immediate_rule_ids integer[] NOT NULL DEFAULT '{}',
        notified_channel_ids integer[] NOT NULL DEFAULT '{}',
        escalated_channel_ids integer[] NOT NULL DEFAULT '{}',
        update_due_at timestamptz NULL,
        update_sent_at timestamptz NULL,
        reminders_sent integer NOT NULL DEFAULT 0,
        messages_sent integer NOT NULL DEFAULT 0,
        recovery_check_at timestamptz NULL,
        partial_since timestamptz NULL,
        partial_sent_at timestamptz NULL,
        closed_at timestamptz NULL,
        ack_at timestamptz NULL,
        ack_user_id integer NULL REFERENCES users(id) ON DELETE SET NULL,
        ack_by varchar(64) NULL,
        ack_comment text NOT NULL DEFAULT '' CHECK (char_length(ack_comment) <= 1000),
        sending_since timestamptz NULL,
        sending_stage text NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT device_incidents_close_reason_state_check CHECK (
            (state IN ('recovered','released')) = (close_reason IS NOT NULL))
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_device_incidents_accepting ON device_incidents "
    "(device_id) WHERE accepting",
    "CREATE INDEX IF NOT EXISTS ix_device_incidents_state ON device_incidents "
    "(state, opened_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_device_incidents_opened ON device_incidents (opened_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_device_incidents_device ON device_incidents "
    "(device_id, opened_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_device_incidents_decide ON device_incidents (decide_at) "
    "WHERE decide_at IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_device_incidents_recovery ON device_incidents "
    "(recovery_check_at) WHERE recovery_check_at IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_device_incidents_update ON device_incidents (update_due_at) "
    "WHERE update_due_at IS NOT NULL",
    """
    CREATE TABLE IF NOT EXISTS device_incident_members (
        incident_id bigint NOT NULL REFERENCES device_incidents(id) ON DELETE CASCADE,
        sensor_id integer NOT NULL,
        sensor_name varchar(128) NOT NULL,
        sensor_type text NOT NULL,
        role text NOT NULL CHECK (role IN ('held','immediate','grouped','joined','released',
                                           'left')),
        joined_at timestamptz NOT NULL,
        event_id bigint NULL,
        status text NOT NULL CHECK (status IN ('down','warning')),
        problem_since timestamptz NOT NULL,
        incident_channel_ids integer[] NOT NULL DEFAULT '{}',
        recovery_channel_ids integer[] NOT NULL DEFAULT '{}',
        recovered_at timestamptz NULL,
        recovery_event_id bigint NULL,
        handed_over_to bigint NULL,
        acked_via_incident boolean NOT NULL DEFAULT false,
        PRIMARY KEY (incident_id, sensor_id)
    )""",
    "CREATE INDEX IF NOT EXISTS ix_device_incident_members_sensor ON device_incident_members "
    "(sensor_id)",
    "ALTER TABLE alert_state ADD COLUMN IF NOT EXISTS incident_id bigint NULL",
    "ALTER TABLE alert_state DROP CONSTRAINT IF EXISTS alert_state_incident_id_fkey",
    "ALTER TABLE alert_state ADD CONSTRAINT alert_state_incident_id_fkey FOREIGN KEY "
    "(incident_id) REFERENCES device_incidents(id) ON DELETE SET NULL",
    "ALTER TABLE alert_state ADD COLUMN IF NOT EXISTS incident_hold boolean NOT NULL DEFAULT false",
    "ALTER TABLE alert_state ADD COLUMN IF NOT EXISTS hold_reason text NULL",
    "ALTER TABLE alert_state DROP CONSTRAINT IF EXISTS alert_state_hold_reason_check",
    "ALTER TABLE alert_state ADD CONSTRAINT alert_state_hold_reason_check "
    f"CHECK (hold_reason IN ({HOLD_REASONS}))",
    "ALTER TABLE alert_state ADD COLUMN IF NOT EXISTS hold_since timestamptz NULL",
    "ALTER TABLE alert_state ADD COLUMN IF NOT EXISTS hold_until timestamptz NULL",
    "CREATE INDEX IF NOT EXISTS ix_alert_state_incident ON alert_state (incident_id) "
    "WHERE incident_id IS NOT NULL",
    "ALTER TABLE events ADD COLUMN IF NOT EXISTS incident_id bigint NULL",
    "ALTER TABLE events ADD COLUMN IF NOT EXISTS hold_reason text NULL",
    "ALTER TABLE events DROP CONSTRAINT IF EXISTS events_hold_reason_check",
    f"ALTER TABLE events ADD CONSTRAINT events_hold_reason_check "
    f"CHECK (hold_reason IN ({HOLD_REASONS}))",
    "ALTER TABLE events ADD COLUMN IF NOT EXISTS hold_until timestamptz NULL",
    "ALTER TABLE events ADD COLUMN IF NOT EXISTS cause_event_id bigint NULL",
    "CREATE INDEX IF NOT EXISTS ix_events_cause ON events (cause_event_id) "
    "WHERE cause_event_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS ix_events_incident ON events (incident_id) "
    "WHERE incident_id IS NOT NULL",
    "ALTER TABLE events DROP CONSTRAINT IF EXISTS events_kind_check",
    f"ALTER TABLE events ADD CONSTRAINT events_kind_check CHECK (kind IN ({NEW_EVENT_KINDS}))",
    # [if-noise] merge rule: a held-notification row follows the visibility of its cause
    """
    CREATE OR REPLACE FUNCTION netmon_held_follow_noise() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        UPDATE events SET noise = NEW.noise
        WHERE cause_event_id = NEW.id AND kind = 'notification_held'
          AND noise IS DISTINCT FROM NEW.noise;
        RETURN NULL;
    END $$""",
    "DROP TRIGGER IF EXISTS events_held_follow_noise ON events",
    """
    CREATE TRIGGER events_held_follow_noise AFTER UPDATE OF noise ON events
    FOR EACH ROW WHEN (NEW.kind = 'status_change' AND OLD.noise IS DISTINCT FROM NEW.noise)
    EXECUTE FUNCTION netmon_held_follow_noise()""",
]

DOWNGRADE = [
    # an older release sends what was held for a collection window
    "UPDATE alert_state SET due_at = now() WHERE incident_hold",
    "DROP TRIGGER IF EXISTS events_held_follow_noise ON events",
    "DROP FUNCTION IF EXISTS netmon_held_follow_noise()",
    "DELETE FROM events WHERE kind IN ('alert_grouped','notification_held')",
    "ALTER TABLE events DROP CONSTRAINT IF EXISTS events_kind_check",
    f"ALTER TABLE events ADD CONSTRAINT events_kind_check CHECK (kind IN ({PREVIOUS_EVENT_KINDS}))",
    "DROP INDEX IF EXISTS ix_events_incident",
    "DROP INDEX IF EXISTS ix_events_cause",
    "ALTER TABLE events DROP CONSTRAINT IF EXISTS events_hold_reason_check",
    "ALTER TABLE events DROP COLUMN IF EXISTS cause_event_id",
    "ALTER TABLE events DROP COLUMN IF EXISTS hold_until",
    "ALTER TABLE events DROP COLUMN IF EXISTS hold_reason",
    "ALTER TABLE events DROP COLUMN IF EXISTS incident_id",
    "DROP INDEX IF EXISTS ix_alert_state_incident",
    "ALTER TABLE alert_state DROP CONSTRAINT IF EXISTS alert_state_hold_reason_check",
    "ALTER TABLE alert_state DROP CONSTRAINT IF EXISTS alert_state_incident_id_fkey",
    *(
        f"ALTER TABLE alert_state DROP COLUMN IF EXISTS {c}"
        for c in ("hold_until", "hold_since", "hold_reason", "incident_hold", "incident_id")
    ),
    "DROP TABLE IF EXISTS device_incident_members",
    "DROP TABLE IF EXISTS device_incidents",
    "ALTER TABLE alert_rules DROP CONSTRAINT IF EXISTS alert_rules_grouping_mode_check",
    "ALTER TABLE alert_rules DROP COLUMN IF EXISTS grouping_mode",
    *(
        f"ALTER TABLE {t} DROP COLUMN IF EXISTS {c}"
        for t in ("devices", "groups")
        for c in (
            "alert_grouping_join_max_age_h",
            "alert_grouping_window_s",
            "alert_grouping_min_sensors",
            "alert_grouping",
        )
    ),
    "DELETE FROM settings WHERE key IN (" + ", ".join(f"'{k}'" for k in SETTINGS_KEYS) + ")",
]


def upgrade() -> None:
    for stmt in UPGRADE:
        op.execute(stmt)


def downgrade() -> None:
    for stmt in DOWNGRADE:
        op.execute(stmt)
