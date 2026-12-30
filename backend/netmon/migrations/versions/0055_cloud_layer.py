"""[1.11 stage I] The shared cloud layer (docs/design-1.11.md §10, §12; data-model § "[1.11 stage I]
Shared cloud layer"). AWS is the first provider of one provider-neutral layer.

Tests find it by `PLACEHOLDER = "CLOUD-LAYER"`; `revision` / `down_revision` below are the only
place the number is written.

upgrade (nothing starts or stops; every id, value, state and ciphertext is kept):

1. The AWS tables are renamed **in place** (no copy, the high-volume flow records included —
   hypertable or day-partitioned parent, each partition renamed): `aws_connections` →
   `cloud_connections`, `aws_accounts` → `cloud_accounts`, `aws_resources` → `cloud_resources`,
   `aws_resource_changes` → `cloud_resource_changes`, `aws_flowlog_sources` →
   `cloud_traffic_sources`, `aws_flowlog_objects` → `cloud_traffic_objects`,
   `aws_flowlog_cwl_tail` → `cloud_traffic_tail`, `aws_flow_interfaces` →
   `cloud_traffic_interfaces`, `aws_flow_records` → `cloud_traffic_records`; their constraints,
   indexes and sequences named after the old table follow (`aws_refresh_id_seq` →
   `cloud_refresh_id_seq`). Secrets are untouched: their AAD is `aad_scope` + field name.
2. `provider text NOT NULL DEFAULT 'aws'` on connections, accounts, resources, changes and
   traffic sources (a constant default: no table rewrite).
3. `cloud_resources` / `cloud_resource_changes`: `vpc_id` → `network`, `region` → `location`;
   `account_id` char(12) → varchar(64) there and on `cloud_accounts`, whose 12-digit check now
   applies to `provider = 'aws'` only.
4. One address index (dup): the rows of `aws_ip_index` (`origin = 'inventory'`) and
   `aws_flow_addresses` (their own origin) move, batched (`batch_size`, as 0050), into
   `cloud_addresses`; the two tables are dropped.
5. `flow_exporters`: kind `aws_vpc` / `aws_unresolved` → `cloud_network` / `cloud_unresolved`,
   `provider` ('aws' on cloud rows, NULL on device rows). The columns `account_id` / `region` /
   `vpc_id` keep their names: they hold the provider's own values of a traffic source (§10:
   the traffic tables are renamed in place, not re-shaped).
6. Sensors of type `aws_tgw_attachment` → `cloud_resource_state` (config `attachment_id` →
   `resource_id`, `region` → `location`, + `provider` / `resource_type`); `sensors_type_check`
   follows. Their state, interval, thresholds and history are unchanged.
7. The two cloud toggles (H13) and the cloud settings keep their values under the new keys:
   `feature_aws_inventory_enabled` → `feature_cloud_inventory_enabled`,
   `feature_aws_flow_logs_enabled` → `feature_cloud_traffic_enabled`, `aws_inventory_*` →
   `cloud_inventory_*`, `aws_flowlogs_*` → `cloud_traffic_*`, `aws_change_retention_days` /
   `aws_deleted_keep_days` → `cloud_*` (the rows are renamed: same value, same `updated_at`).
8. New, empty: `cloud_devices` (H12, cloud machines and gateways in the device list; nothing is
   written until `cloud_inventory_devices_enabled` is turned ON) and `flow_records` (H11, NetFlow
   / IPFIX / sFlow raw records; nothing is written until `flow_records_enabled` is turned ON).

downgrade: refused while `cloud_devices` or `flow_records` holds a row unless
NETMON_FORCE_DOWNGRADE=1 (the 0043–0054 house rule); then every step is reversed exactly: the
names, types, columns, constraints, indexes, the two address tables with their rows, the sensors'
type and config, the settings keys. Devices created for cloud resources stay as ordinary devices.
"""

from __future__ import annotations

import os
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0055"
down_revision = "0054"  # 0054_port_names
branch_labels = None
depends_on = None

PLACEHOLDER = "CLOUD-LAYER"
DEFAULT_BATCH_SIZE = 1000
NAME_NOTE = "netmon:name-before-0055:"  # an index name that did not fit (see _rename_table)

# (1.10 name, 1.11 name); the order is the order of the renames (FK parents first does not
# matter: a rename keeps every reference, which is by OID)
TABLES: tuple[tuple[str, str], ...] = (
    ("aws_connections", "cloud_connections"),
    ("aws_accounts", "cloud_accounts"),
    ("aws_resources", "cloud_resources"),
    ("aws_resource_changes", "cloud_resource_changes"),
    ("aws_flowlog_sources", "cloud_traffic_sources"),
    ("aws_flowlog_objects", "cloud_traffic_objects"),
    ("aws_flowlog_cwl_tail", "cloud_traffic_tail"),
    ("aws_flow_interfaces", "cloud_traffic_interfaces"),
    ("aws_flow_records", "cloud_traffic_records"),
)
SEQUENCES: tuple[tuple[str, str], ...] = (("aws_refresh_id_seq", "cloud_refresh_id_seq"),)
PROVIDER_TABLES = (
    "cloud_connections",
    "cloud_accounts",
    "cloud_resources",
    "cloud_resource_changes",
    "cloud_traffic_sources",
)
PROVIDERS = "'aws'"
RESOURCE_TABLES = ("cloud_resources", "cloud_resource_changes")
# indexes whose 1.10 name names a renamed column (after the table prefix was swapped)
INDEX_RENAMES: tuple[tuple[str, str], ...] = (("cloud_resources_vpc", "cloud_resources_network"),)
ACCOUNT_CHECK_110 = "CHECK (account_id ~ '^[0-9]{12}$')"
ACCOUNT_CHECK = "CHECK (provider <> 'aws' OR account_id ~ '^[0-9]{12}$')"

TOGGLES: tuple[tuple[str, str], ...] = (
    ("feature_aws_inventory_enabled", "feature_cloud_inventory_enabled"),
    ("feature_aws_flow_logs_enabled", "feature_cloud_traffic_enabled"),
)
# frozen copy of the 1.10 cloud settings keys (netmon.services.settings AWS_LIMITS / AWS_OTHER,
# netmon.aws.flowlogs.settings LIMITS / DEFAULTS at 1.10); a test compares it with the code
SETTINGS_110: tuple[str, ...] = (
    "aws_inventory_interval_min", "aws_change_retention_days", "aws_inventory_max_pages",
    "aws_inventory_concurrency", "aws_inventory_max_row_kb", "aws_inventory_max_page_mb",
    "aws_deleted_keep_days", "aws_inventory_tag_keys",
    "aws_flowlogs_poll_s", "aws_flowlogs_max_sources", "aws_flowlogs_max_records_s",
    "aws_flowlogs_max_concurrent_reads", "aws_flowlogs_max_object_mb",
    "aws_flowlogs_max_decompressed_mb", "aws_flowlogs_batch_records", "aws_flowlogs_batch_objects",
    "aws_flowlogs_max_list_pages", "aws_flowlogs_full_list_pages", "aws_flowlogs_max_partitions",
    "aws_flowlogs_discovery_min", "aws_flowlogs_max_page_mb", "aws_flowlogs_cwl_max_pages",
    "aws_flowlogs_cwl_tail_max", "aws_flowlogs_max_keys_per_batch", "aws_flowlogs_max_vpcs",
    "aws_flowlogs_max_enis_per_vpc", "aws_flowlogs_max_addresses_per_eni",
    "aws_flowlogs_retry_failed", "aws_flowlogs_lookup_timeout_ms", "aws_flowlogs_group_prefix_v4",
    "aws_flowlogs_group_prefix_v6", "aws_flowlogs_raw_retention_hours",
    "aws_flowlogs_raw_max_records_day", "aws_flowlogs_raw_compress_after_hours",
    "aws_flowlogs_raw_chunk_minutes", "aws_flowlogs_raw_partitions_ahead_days",
    "aws_flowlogs_test_estimate_pages", "aws_flowlogs_search_timeout_ms",
    "aws_flowlogs_search_concurrency", "aws_flowlogs_search_page_max",
    "aws_flowlogs_filter_max_chars", "aws_flowlogs_filter_max_terms",
    "aws_flowlogs_filter_max_depth", "aws_flowlogs_filter_max_in_values",
    "aws_flowlogs_filter_max_expansion", "aws_flowlogs_suggest_window_min",
    "aws_flowlogs_suggest_timeout_ms", "aws_flowlogs_export_direct_max_rows",
    "aws_flowlogs_export_max_rows", "aws_flowlogs_rr_red_ratio_pct", "aws_flowlogs_rr_min_requests",
    "aws_flowlogs_rr_max_points", "aws_flowlogs_exposure_top_sources",
    "aws_flowlogs_filter_errors_max", "aws_flowlogs_filter_candidates_max",
    "aws_flowlogs_lookup_max", "aws_flowlogs_exposure_sensitive_ports",
    "aws_flowlogs_require_test", "aws_flowlogs_cidr_blocks",
)  # fmt: skip


def new_setting_key(old: str) -> str:
    """The 1.11 key of a 1.10 cloud setting (also used by the code's test)."""
    if old.startswith("aws_flowlogs_"):
        return "cloud_traffic_" + old[len("aws_flowlogs_") :]
    return "cloud_" + old[len("aws_") :]


SETTINGS: tuple[tuple[str, str], ...] = tuple((k, new_setting_key(k)) for k in SETTINGS_110)

# ---------------------------------------------------------------- the address index (dup)
ADDRESSES_DDL = [
    f"""
    CREATE TABLE IF NOT EXISTS cloud_addresses (
        provider text NOT NULL DEFAULT 'aws'
            CONSTRAINT cloud_addresses_provider_check CHECK (provider IN ({PROVIDERS})),
        ip inet NOT NULL,
        interface_id varchar(64) NOT NULL,
        origin text NOT NULL CONSTRAINT cloud_addresses_origin_check
            CHECK (origin IN ('inventory', 'record', 'learned', 'lookup')),
        traffic_key varchar(128) NULL,
        account_id varchar(64) NULL,
        location varchar(32) NULL,
        network varchar(64) NULL,
        subnet varchar(64) NULL,
        name varchar(256) NULL,
        kind text NULL CONSTRAINT cloud_addresses_kind_check
            CHECK (kind IN ('private', 'secondary', 'public', 'ipv6')),
        last_seen timestamptz NULL,
        CONSTRAINT cloud_addresses_shape_check CHECK (
            (origin = 'inventory' AND traffic_key IS NULL AND account_id IS NOT NULL
             AND location IS NOT NULL AND kind IS NOT NULL AND last_seen IS NULL)
            OR (origin <> 'inventory' AND traffic_key IS NOT NULL AND last_seen IS NOT NULL
                AND kind IS NULL AND account_id IS NULL AND location IS NULL))
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS cloud_addresses_inventory_key ON cloud_addresses "
    "(ip, interface_id) WHERE origin = 'inventory'",
    "CREATE UNIQUE INDEX IF NOT EXISTS cloud_addresses_traffic_key ON cloud_addresses "
    "(traffic_key, ip) WHERE origin <> 'inventory'",
    "CREATE INDEX IF NOT EXISTS cloud_addresses_account_location ON cloud_addresses "
    "(account_id, location) WHERE origin = 'inventory'",
    "CREATE INDEX IF NOT EXISTS cloud_addresses_interface ON cloud_addresses "
    "(traffic_key, interface_id) WHERE origin <> 'inventory'",
]
# frozen copies of the 1.10 DDL (0044 / 0045) for the downgrade
IP_INDEX_110 = [
    """
    CREATE TABLE IF NOT EXISTS aws_ip_index (
        ip inet NOT NULL,
        eni_id varchar(32) NOT NULL,
        account_id char(12) NOT NULL,
        region varchar(32) NOT NULL,
        vpc_id varchar(32) NULL,
        subnet_id varchar(32) NULL,
        name varchar(256) NULL,
        kind text NOT NULL
            CONSTRAINT aws_ip_index_kind_check
            CHECK (kind IN ('private', 'secondary', 'public', 'ipv6')),
        PRIMARY KEY (ip, eni_id)
    )""",
    "CREATE INDEX IF NOT EXISTS aws_ip_index_account_region ON aws_ip_index (account_id, region)",
]
FLOW_ADDRESSES_110 = [
    """
    CREATE TABLE IF NOT EXISTS aws_flow_addresses (
        cloud_key varchar(128) NOT NULL,
        ip inet NOT NULL,
        eni_id varchar(32) NOT NULL,
        origin text NOT NULL CONSTRAINT aws_flow_addresses_origin_check
            CHECK (origin IN ('record', 'learned', 'lookup')),
        last_seen timestamptz NOT NULL,
        PRIMARY KEY (cloud_key, ip)
    )""",
    "CREATE INDEX IF NOT EXISTS ix_aws_flow_addresses_eni ON aws_flow_addresses "
    "(cloud_key, eni_id)",
]

# ---------------------------------------------------------------- flow_exporters
KIND_CHECK_110 = "CHECK (kind IN ('device', 'aws_vpc', 'aws_unresolved'))"
KIND_CHECK = "CHECK (kind IN ('device', 'cloud_network', 'cloud_unresolved'))"
KINDS: tuple[tuple[str, str], ...] = (
    ("aws_vpc", "cloud_network"),
    ("aws_unresolved", "cloud_unresolved"),
)

# ---------------------------------------------------------------- new tables
NEW_TABLES = [
    f"""
    CREATE TABLE IF NOT EXISTS cloud_devices (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        provider text NOT NULL DEFAULT 'aws'
            CONSTRAINT cloud_devices_provider_check CHECK (provider IN ({PROVIDERS})),
        account_id varchar(64) NOT NULL,
        location varchar(32) NOT NULL,
        type text NOT NULL,
        resource_id varchar(255) NOT NULL,
        name varchar(256) NULL,
        ips inet[] NOT NULL DEFAULT '{{}}',
        device_id integer NULL REFERENCES devices(id) ON DELETE SET NULL,
        link text NOT NULL CONSTRAINT cloud_devices_link_check
            CHECK (link IN ('created', 'joined', 'pending')),
        reason text NULL CONSTRAINT cloud_devices_reason_check
            CHECK (reason IN ('ip_only', 'ambiguous')),
        candidates integer[] NOT NULL DEFAULT '{{}}',
        first_seen timestamptz NOT NULL DEFAULT now(),
        last_seen timestamptz NOT NULL DEFAULT now(),
        gone_at timestamptz NULL,
        decided_by varchar(64) NULL,
        decided_at timestamptz NULL,
        CONSTRAINT cloud_devices_key UNIQUE (provider, account_id, location, type, resource_id),
        CONSTRAINT cloud_devices_pending_check CHECK ((link = 'pending') = (reason IS NOT NULL))
    )""",
    "CREATE INDEX IF NOT EXISTS cloud_devices_device ON cloud_devices (device_id)",
    "CREATE INDEX IF NOT EXISTS cloud_devices_pending ON cloud_devices (id) WHERE link = 'pending'",
    """
    CREATE TABLE IF NOT EXISTS flow_records (
        time timestamptz NOT NULL,
        exporter_id integer NOT NULL,
        in_if integer NOT NULL DEFAULT 0,
        out_if integer NOT NULL DEFAULT 0,
        src_ip inet NOT NULL,
        dst_ip inet NOT NULL,
        protocol smallint NOT NULL DEFAULT 0,
        src_port integer NOT NULL DEFAULT 0,
        dst_port integer NOT NULL DEFAULT 0,
        bytes bigint NOT NULL DEFAULT 0,
        packets bigint NOT NULL DEFAULT 0,
        tcp_flags smallint NULL
    )""",
    "CREATE INDEX IF NOT EXISTS ix_flow_records_time ON flow_records (time DESC)",
    "CREATE INDEX IF NOT EXISTS ix_flow_records_exporter ON flow_records (exporter_id, time DESC)",
    "CREATE INDEX IF NOT EXISTS ix_flow_records_src_ip ON flow_records (src_ip, time)",
    "CREATE INDEX IF NOT EXISTS ix_flow_records_dst_ip ON flow_records (dst_ip, time)",
]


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


def _exists(bind: Any, name: str) -> bool:
    return bool(bind.execute(sa.text("SELECT to_regclass(:n) IS NOT NULL"), {"n": name}).scalar())


def _swap(name: str, old: str, new: str) -> str | None:
    """`name` with the table prefix `old` replaced by `new` (also behind `ix_` / `ux_`)."""
    for pre in ("", "ix_", "ux_"):
        if name.startswith(pre + old):
            return pre + new + name[len(pre + old) :]
    return None


def _rename_table(bind: Any, old: str, new: str) -> None:
    """Rename one table with its own constraints, indexes, owned sequences and partitions."""
    if not _exists(bind, old):
        return
    op.execute(f"ALTER TABLE {old} RENAME TO {new}")
    # partitions of a range-partitioned parent (plain PostgreSQL record store)
    parts = [
        str(r[0])
        for r in bind.execute(
            sa.text(
                "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = "
                "current_schema() AND i.inhparent = CAST(:t AS regclass) ORDER BY 1"
            ),
            {"t": new},
        )
    ]
    for p in parts:
        to = _swap(p, old, new)
        if to is not None:
            op.execute(f"ALTER TABLE {p} RENAME TO {to}")
    # constraints defined on the table itself (inherited ones follow the parent's rename)
    for (con,) in bind.execute(
        sa.text(
            "SELECT conname FROM pg_constraint WHERE conrelid = CAST(:t AS regclass) "
            "AND conislocal ORDER BY 1"
        ),
        {"t": new},
    ).all():
        to = _swap(str(con), old, new)
        if to is not None:
            op.execute(f'ALTER TABLE {new} RENAME CONSTRAINT "{con}" TO "{to}"')
    # indexes of the table and of its partitions (names left by a constraint rename are done).
    # A partition's index name made by PostgreSQL may not fit 63 bytes under the longer table
    # name: it is cut, and its exact old name is kept in the index's comment, which the
    # reverse rename reads (and clears), so the downgrade restores it exactly.
    for t in (new, *(_swap(p, old, new) or p for p in parts)):
        for idx, note in bind.execute(
            sa.text(
                "SELECT i.indexname, obj_description(CAST(quote_ident(i.indexname) AS regclass), "
                "'pg_class') FROM pg_indexes i WHERE i.schemaname = current_schema() "
                "AND i.tablename = :t ORDER BY 1"
            ),
            {"t": t},
        ).all():
            keep = None
            if note and str(note).startswith(NAME_NOTE):
                to: str | None = str(note)[len(NAME_NOTE) :]
                op.execute(f'COMMENT ON INDEX "{idx}" IS NULL')
            else:
                to = _swap(str(idx), old, new)
                if to is not None and len(to.encode()) > 63:
                    to, keep = to.encode()[:63].decode(errors="ignore"), str(idx)
            if to is not None and to != idx:
                op.execute(f'ALTER INDEX "{idx}" RENAME TO "{to}"')
                if keep is not None:
                    op.execute(f"COMMENT ON INDEX \"{to}\" IS '{NAME_NOTE}{keep}'")
    # sequences: identity / owned ones and the record store's own `<table>_id_seq`
    for (seq,) in bind.execute(
        sa.text(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relkind = 'S' AND n.nspname = current_schema() AND c.relname LIKE :p "
            "ORDER BY 1"
        ),
        {"p": old + "\\_%"},
    ).all():
        to = _swap(str(seq), old, new)
        if to is not None:
            op.execute(f'ALTER SEQUENCE "{seq}" RENAME TO "{to}"')


def _rename_index(bind: Any, old: str, new: str) -> None:
    if _exists(bind, old):
        op.execute(f'ALTER INDEX "{old}" RENAME TO "{new}"')


def _retype(bind: Any, old: str, new: str, update: str) -> None:
    """`sensors_type_check` with the type `old` replaced by `new` (the rest of the list kept),
    the rows moved by `update` between the DROP and the ADD."""
    row = bind.execute(
        sa.text(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = "
            "'sensors_type_check' AND conrelid = CAST('sensors' AS regclass)"
        )
    ).first()
    definition = str(row[0]) if row is not None else ""
    if f"'{old}'" not in definition:
        op.execute(update)
        return
    op.execute("ALTER TABLE sensors DROP CONSTRAINT sensors_type_check")
    op.execute(update)
    op.execute(
        "ALTER TABLE sensors ADD CONSTRAINT sensors_type_check "
        + definition.replace(f"'{old}'", f"'{new}'")
    )


def _rename_settings(bind: Any, pairs: tuple[tuple[str, str], ...]) -> None:
    for old, new in pairs:
        bind.execute(
            sa.text(
                "UPDATE settings SET key = :n WHERE key = :o "
                "AND NOT EXISTS (SELECT 1 FROM settings WHERE key = :n)"
            ),
            {"o": old, "n": new},
        )


def _move(
    bind: Any, table: str, where: str, key: tuple[str, str], cols: str, insert: str, n: int
) -> None:
    """Copy the rows of `table` matching `where`, ordered by `key` (an inet `ip` column and a
    text column, in either order), `n` at a time, with `insert`. The SELECT gives `ip` as
    `ip_t` text (bound back with a CAST), so the ORDER BY and the keyset compare the inet."""
    last: dict[str, Any] | None = None
    order = ", ".join(key)
    marks = ", ".join("CAST(:k_ip AS inet)" if c == "ip" else f":k_{c}" for c in key)
    while True:
        cond = "" if last is None else f" AND ({order}) > ({marks})"
        rows = (
            bind.execute(
                sa.text(
                    f"SELECT ip::text AS ip_t, {cols} FROM {table} WHERE {where}{cond} "  # noqa: S608
                    f"ORDER BY {order} LIMIT :n"
                ),
                {**(last or {}), "n": n},
            )
            .mappings()
            .all()
        )
        if not rows:
            return
        bind.execute(sa.text(insert), [dict(r) for r in rows])
        tail = rows[-1]
        last = {f"k_{c}": (tail["ip_t"] if c == "ip" else tail[c]) for c in key}


# ================================================================ upgrade
def upgrade() -> None:
    bind = op.get_bind()
    n = _batch_size()
    for old, new in TABLES:
        _rename_table(bind, old, new)
    for old, new in SEQUENCES:
        if _exists(bind, old):
            op.execute(f"ALTER SEQUENCE {old} RENAME TO {new}")
    for t in PROVIDER_TABLES:
        op.execute(
            f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS provider text NOT NULL DEFAULT 'aws' "
            f"CONSTRAINT {t}_provider_check CHECK (provider IN ({PROVIDERS}))"
        )
    # resources / changes: generic column names, account ids as text
    for t in RESOURCE_TABLES:
        op.execute(f"ALTER TABLE {t} RENAME COLUMN vpc_id TO network")
        op.execute(f"ALTER TABLE {t} RENAME COLUMN region TO location")
        op.execute(f"ALTER TABLE {t} ALTER COLUMN account_id TYPE varchar(64)")
    op.execute("ALTER TABLE cloud_accounts DROP CONSTRAINT cloud_accounts_account_id_check")
    op.execute("ALTER TABLE cloud_accounts ALTER COLUMN account_id TYPE varchar(64)")
    op.execute(
        f"ALTER TABLE cloud_accounts ADD CONSTRAINT cloud_accounts_account_id_check {ACCOUNT_CHECK}"
    )
    # one address index
    for stmt in ADDRESSES_DDL:
        op.execute(stmt)
    if _exists(bind, "aws_ip_index"):
        _move(
            bind,
            "aws_ip_index",
            "true",
            ("ip", "eni_id"),
            "eni_id, account_id, region, vpc_id, subnet_id, name, kind",
            "INSERT INTO cloud_addresses (ip, interface_id, origin, account_id, location, "
            "network, subnet, name, kind) VALUES (CAST(:ip_t AS inet), :eni_id, 'inventory', "
            ":account_id, :region, :vpc_id, :subnet_id, :name, :kind)",
            n,
        )
        op.execute("DROP TABLE aws_ip_index")
    if _exists(bind, "aws_flow_addresses"):
        _move(
            bind,
            "aws_flow_addresses",
            "true",
            ("cloud_key", "ip"),
            "cloud_key, eni_id, origin, last_seen",
            "INSERT INTO cloud_addresses (ip, interface_id, origin, traffic_key, last_seen) "
            "VALUES (CAST(:ip_t AS inet), :eni_id, :origin, :cloud_key, :last_seen)",
            n,
        )
        op.execute("DROP TABLE aws_flow_addresses")
    # flow_exporters: the generic cloud kind
    op.execute("ALTER TABLE flow_exporters DROP CONSTRAINT IF EXISTS flow_exporters_kind_check")
    for old, new in KINDS:
        bind.execute(
            sa.text("UPDATE flow_exporters SET kind = :n WHERE kind = :o"), {"o": old, "n": new}
        )
    op.execute(f"ALTER TABLE flow_exporters ADD CONSTRAINT flow_exporters_kind_check {KIND_CHECK}")
    op.execute("ALTER TABLE flow_exporters ADD COLUMN IF NOT EXISTS provider text NULL")
    op.execute("UPDATE flow_exporters SET provider = 'aws' WHERE kind <> 'device'")
    op.execute(
        "ALTER TABLE flow_exporters ADD CONSTRAINT flow_exporters_provider_check "
        f"CHECK (provider IN ({PROVIDERS}))"
    )
    op.execute(
        "ALTER TABLE flow_exporters ADD CONSTRAINT flow_exporters_provider_kind_check "
        "CHECK ((kind = 'device') = (provider IS NULL))"
    )
    for old, new in INDEX_RENAMES:
        _rename_index(bind, old, new)
    # one cloud resource-state sensor
    _retype(
        bind,
        "aws_tgw_attachment",
        "cloud_resource_state",
        "UPDATE sensors SET type = 'cloud_resource_state', config = (config - 'attachment_id' "
        "- 'region') || jsonb_build_object('provider', 'aws', 'resource_type', "
        "'tgw_attachment', 'resource_id', config -> 'attachment_id') || CASE WHEN config ? "
        "'region' THEN jsonb_build_object('location', config -> 'region') ELSE '{}'::jsonb END "
        "WHERE type = 'aws_tgw_attachment'",
    )
    # the two cloud toggles and the cloud settings, values kept
    _rename_settings(bind, TOGGLES + SETTINGS)
    for stmt in NEW_TABLES:
        op.execute(stmt)


# ================================================================ downgrade
def _count(bind: Any, table: str) -> int:
    if not _exists(bind, table):
        return 0
    return int(bind.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one())  # noqa: S608


def downgrade() -> None:
    bind = op.get_bind()
    n = _batch_size()
    devices = _count(bind, "cloud_devices")
    records = (
        bool(bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM flow_records)")).scalar())
        if _exists(bind, "flow_records")
        else False
    )
    if (devices or records) and os.environ.get("NETMON_FORCE_DOWNGRADE") != "1":
        raise RuntimeError(
            f"0055 downgrade refused: {devices} cloud resources are linked to the device list "
            f"and the NetFlow record store is {'not empty' if records else 'empty'}; 1.10 has "
            "neither. Turn 'Cloud resources in the device list' and 'Store NetFlow records' off, "
            "or set NETMON_FORCE_DOWNGRADE=1 (the devices then stay as ordinary devices and the "
            "stored NetFlow records are deleted)."
        )
    op.execute("DROP TABLE IF EXISTS cloud_devices")
    op.execute("DROP TABLE IF EXISTS flow_records CASCADE")
    _rename_settings(bind, tuple((new, old) for old, new in TOGGLES + SETTINGS))
    _retype(
        bind,
        "cloud_resource_state",
        "aws_tgw_attachment",
        "UPDATE sensors SET type = 'aws_tgw_attachment', config = (config - 'provider' - "
        "'resource_type' - 'resource_id' - 'location') || jsonb_build_object('attachment_id', "
        "config -> 'resource_id') || CASE WHEN config ? 'location' THEN jsonb_build_object("
        "'region', config -> 'location') ELSE '{}'::jsonb END "
        "WHERE type = 'cloud_resource_state'",
    )
    for old, new in INDEX_RENAMES:
        _rename_index(bind, new, old)
    op.execute(
        "ALTER TABLE flow_exporters DROP CONSTRAINT IF EXISTS flow_exporters_provider_kind_check"
    )
    op.execute("ALTER TABLE flow_exporters DROP CONSTRAINT IF EXISTS flow_exporters_provider_check")
    op.execute("ALTER TABLE flow_exporters DROP COLUMN IF EXISTS provider")
    op.execute("ALTER TABLE flow_exporters DROP CONSTRAINT IF EXISTS flow_exporters_kind_check")
    for old, new in KINDS:
        bind.execute(
            sa.text("UPDATE flow_exporters SET kind = :o WHERE kind = :n"), {"o": old, "n": new}
        )
    op.execute(
        f"ALTER TABLE flow_exporters ADD CONSTRAINT flow_exporters_kind_check {KIND_CHECK_110}"
    )
    # the two 1.10 address tables with their rows
    for stmt in IP_INDEX_110 + FLOW_ADDRESSES_110:
        op.execute(stmt)
    if _exists(bind, "cloud_addresses"):
        _move(
            bind,
            "cloud_addresses",
            "origin = 'inventory'",
            ("ip", "interface_id"),
            "interface_id, account_id, location, network, subnet, name, kind",
            "INSERT INTO aws_ip_index (ip, eni_id, account_id, region, vpc_id, subnet_id, name, "
            "kind) VALUES (CAST(:ip_t AS inet), :interface_id, :account_id, :location, :network, "
            ":subnet, :name, :kind)",
            n,
        )
        _move(
            bind,
            "cloud_addresses",
            "origin <> 'inventory'",
            ("traffic_key", "ip"),
            "traffic_key, interface_id, origin, last_seen",
            "INSERT INTO aws_flow_addresses (cloud_key, ip, eni_id, origin, last_seen) VALUES "
            "(:traffic_key, CAST(:ip_t AS inet), :interface_id, :origin, :last_seen)",
            n,
        )
        op.execute("DROP TABLE cloud_addresses")
    op.execute("ALTER TABLE cloud_accounts DROP CONSTRAINT cloud_accounts_account_id_check")
    op.execute("ALTER TABLE cloud_accounts ALTER COLUMN account_id TYPE char(12)")
    op.execute(
        "ALTER TABLE cloud_accounts ADD CONSTRAINT cloud_accounts_account_id_check "
        f"{ACCOUNT_CHECK_110}"
    )
    for t in RESOURCE_TABLES:
        op.execute(f"ALTER TABLE {t} ALTER COLUMN account_id TYPE char(12)")
        op.execute(f"ALTER TABLE {t} RENAME COLUMN location TO region")
        op.execute(f"ALTER TABLE {t} RENAME COLUMN network TO vpc_id")
    for t in PROVIDER_TABLES:
        op.execute(f"ALTER TABLE {t} DROP CONSTRAINT IF EXISTS {t}_provider_check")
        op.execute(f"ALTER TABLE {t} DROP COLUMN IF EXISTS provider")
    for old, new in SEQUENCES:
        if _exists(bind, new):
            op.execute(f"ALTER SEQUENCE {new} RENAME TO {old}")
    for old, new in reversed(TABLES):
        _rename_table(bind, new, old)
