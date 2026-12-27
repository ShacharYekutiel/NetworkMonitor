"""[1.11 stage A] Template links for both template schemas (docs/design-1.11.md §2, §3).

Tests find it by `PLACEHOLDER = "LINKS-BASE"`; `revision` / `down_revision` below are the only
place the number is written.

upgrade (nothing starts or stops, no existing value changes):

- `template_bindings` becomes the link table of both schemas: `schema` smallint (1 | 2, default 2
  so every existing row and every schema-2 insert is a schema-2 link), `parent_link_id` (self,
  SET NULL), `discovery` jsonb; `template_id` widened 32 -> 64 (its CHECK follows).
- `sensors`: `link_id` (-> template_bindings, SET NULL), `item_key`, `overrides` jsonb `{}`;
  unique (link_id, item_key) where link_id is set. `origin` is kept and still written.
- `sensor_channels.follow` boolean, default false: every existing channel keeps its values.
- New tables `discovery_rules`, `discovered_objects` and `upgrade_reports`.
- Backfill, batched (`batch_size`: the `NETMON_MIGRATION_BATCH_SIZE` setting, default 1000):
  1. every `infra_instance_sets` row -> one `discovery_rules` row (`legacy_set_id`), every
     `infra_instances` row -> one `discovered_objects` row (`legacy_instance_id`);
  2. schema-2 sensors (`config.binding_id` of an existing binding) -> `link_id`, `item_key` from
     `config.query/sensor/set/instance/rollup/condition`; detached sensors stay standalone;
  3. schema-1 sensors (`origin = template:<id>`, no `binding_id`) grouped by (device, template)
     into one link (schema 1); `item_key` = the sensor's identity; config, interval, name and
     impact recorded as overrides, thresholds pinned (`follow` stays false). A sensor whose
     identity is None, whose template no longer exists or whose item is already linked stays
     standalone and is listed in the upgrade report;
  4. every `device_template_sync` row -> one `snmp_table` rule of its link; `known` keys ->
     objects (present unless the sync marked the sensor missing), `ignored` -> monitor=ignored.
- One `upgrade_reports` row (version "1.11") and, when there was anything to report, one
  `system` event that points admins to it (names only in the admin API, never in the event).

`infra_instance_sets`, `infra_instances`, `device_template_sync` and `settings` are only read.

downgrade: refused while 1.11 made something a downgrade loses (a device-template link, a
discovery rule that is not a copy of a 1.10 row, a channel that follows its template) unless
NETMON_FORCE_DOWNGRADE=1 (the 0043-0049 pattern): the links, rules and overrides made in 1.11
are lost; the sensors stay ordinary 1.10 sensors with their `origin` and current values. Then
the report event, the schema-1 links, the three new tables and every added column are removed
and the CHECK and width of `template_id` are restored: every 1.10 table comes back exactly.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0050"
down_revision = "0049"  # 0049_template_sync (1.10)
branch_labels = None
depends_on = None

PLACEHOLDER = "LINKS-BASE"
VERSION = "1.11"
DEFAULT_BATCH_SIZE = 1000

# Frozen copy of the item-key expression of a schema-2 sensor (netmon.links.keys keeps the live
# one; a test compares both).
S2_ITEM_KEY_SQL = (
    "jsonb_strip_nulls(jsonb_build_object("
    "'query', s.config->'query', 'sensor', s.config->'sensor', 'set', s.config->'set', "
    "'instance', s.config->'instance', 'rollup', s.config->'rollup', "
    "'condition', s.config->'condition'))::text"
)
# overrides recorded on a schema-1 sensor linked by the upgrade: every field it has now is
# kept as it is (thresholds: `sensor_channels.follow` stays false)
UPGRADE_OVERRIDES = {"config": True, "impact": True, "interval_s": True, "name": True}

UPGRADE = [
    # -- template_bindings: the link table of both schemas
    "ALTER TABLE template_bindings ADD COLUMN IF NOT EXISTS schema smallint NOT NULL DEFAULT 2",
    "ALTER TABLE template_bindings DROP CONSTRAINT IF EXISTS template_bindings_schema_check",
    "ALTER TABLE template_bindings ADD CONSTRAINT template_bindings_schema_check "
    "CHECK (schema IN (1, 2))",
    "ALTER TABLE template_bindings ADD COLUMN IF NOT EXISTS parent_link_id integer NULL "
    "REFERENCES template_bindings(id) ON DELETE SET NULL",
    "ALTER TABLE template_bindings ADD COLUMN IF NOT EXISTS discovery jsonb NULL",
    "ALTER TABLE template_bindings ALTER COLUMN template_id TYPE varchar(64)",
    "ALTER TABLE template_bindings DROP CONSTRAINT IF EXISTS template_bindings_template_id_check",
    "ALTER TABLE template_bindings ADD CONSTRAINT template_bindings_template_id_check "
    "CHECK (template_id ~ '^[a-z][a-z0-9_]{1,63}$')",
    # -- sensors: the link, the template item, the user's overrides
    "ALTER TABLE sensors ADD COLUMN IF NOT EXISTS link_id integer NULL "
    "REFERENCES template_bindings(id) ON DELETE SET NULL",
    "ALTER TABLE sensors ADD COLUMN IF NOT EXISTS item_key text NULL",
    "ALTER TABLE sensors ADD COLUMN IF NOT EXISTS overrides jsonb NOT NULL DEFAULT '{}'",
    "ALTER TABLE sensors DROP CONSTRAINT IF EXISTS sensors_link_item_check",
    "ALTER TABLE sensors ADD CONSTRAINT sensors_link_item_check "
    "CHECK (link_id IS NULL OR item_key IS NOT NULL)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_sensors_link_item ON sensors (link_id, item_key) "
    "WHERE link_id IS NOT NULL",
    # the binding sensors not linked yet (netmon.links.schema2.link_pending, every plan reload)
    "CREATE INDEX IF NOT EXISTS ix_sensors_link_pending ON sensors (id) "
    "WHERE link_id IS NULL AND jsonb_typeof(config->'binding_id') = 'number'",
    # -- sensor_channels: thresholds that follow the template (migrated rows: false)
    "ALTER TABLE sensor_channels ADD COLUMN IF NOT EXISTS follow boolean NOT NULL DEFAULT false",
    # -- discovery rules and the objects they found
    """
    CREATE TABLE IF NOT EXISTS discovery_rules (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        link_id integer NOT NULL REFERENCES template_bindings(id) ON DELETE CASCADE,
        item_key text NOT NULL,
        kind text NOT NULL CONSTRAINT discovery_rules_kind_check
            CHECK (kind IN ('snmp_table','snmp_interfaces','instance_set','inventory')),
        auto_add text NOT NULL DEFAULT 'off' CONSTRAINT discovery_rules_auto_add_check
            CHECK (auto_add IN ('off','rules')),
        rules jsonb NULL,
        exclude jsonb NULL,
        max_objects integer NULL CONSTRAINT discovery_rules_max_objects_check
            CHECK (max_objects >= 1),
        keep_days integer NOT NULL DEFAULT 0 CONSTRAINT discovery_rules_keep_days_check
            CHECK (keep_days >= 0),
        missing_policy text NULL CONSTRAINT discovery_rules_missing_policy_check
            CHECK (missing_policy IN ('alert','warning','pause_after_days','pause')),
        missing_days smallint NULL,
        sync_interval_s integer NULL,
        last_sync_at timestamptz NULL,
        last_result jsonb NULL,
        capped boolean NOT NULL DEFAULT false,
        legacy_source text NULL CONSTRAINT discovery_rules_legacy_source_check
            CHECK (legacy_source IN ('instance_set','template_sync')),
        legacy_set_id integer NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT ux_discovery_rules UNIQUE (link_id, item_key)
    )
    """,
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_discovery_rules_legacy_set "
    "ON discovery_rules (legacy_set_id) WHERE legacy_set_id IS NOT NULL",
    """
    CREATE TABLE IF NOT EXISTS discovered_objects (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        rule_id integer NOT NULL REFERENCES discovery_rules(id) ON DELETE CASCADE,
        key text NOT NULL,
        label text NOT NULL DEFAULT '',
        attributes jsonb NOT NULL DEFAULT '{}',
        present boolean NOT NULL DEFAULT true,
        first_seen timestamptz NOT NULL,
        last_seen timestamptz NOT NULL,
        missing_since timestamptz NULL,
        monitor text NOT NULL DEFAULT 'auto' CONSTRAINT discovered_objects_monitor_check
            CHECK (monitor IN ('auto','on','off','ignored')),
        sensor_id integer NULL REFERENCES sensors(id) ON DELETE SET NULL,
        legacy_instance_id bigint NULL,
        CONSTRAINT ux_discovered_objects UNIQUE (rule_id, key)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_discovered_objects_sensor ON discovered_objects (sensor_id) "
    "WHERE sensor_id IS NOT NULL",
    """
    CREATE TABLE IF NOT EXISTS upgrade_reports (
        id integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        version text NOT NULL CONSTRAINT ux_upgrade_reports_version UNIQUE,
        created_at timestamptz NOT NULL DEFAULT now(),
        report jsonb NOT NULL,
        event_id bigint NULL
    )
    """,
]

DOWNGRADE = [
    "DROP TABLE IF EXISTS discovered_objects",
    "DROP TABLE IF EXISTS discovery_rules",
    "DROP TABLE IF EXISTS upgrade_reports",
    "DROP INDEX IF EXISTS ix_sensors_link_pending",
    "DROP INDEX IF EXISTS ux_sensors_link_item",
    "ALTER TABLE sensors DROP CONSTRAINT IF EXISTS sensors_link_item_check",
    "ALTER TABLE sensors DROP COLUMN IF EXISTS overrides",
    "ALTER TABLE sensors DROP COLUMN IF EXISTS item_key",
    "ALTER TABLE sensors DROP COLUMN IF EXISTS link_id",
    "ALTER TABLE sensor_channels DROP COLUMN IF EXISTS follow",
    "ALTER TABLE template_bindings DROP CONSTRAINT IF EXISTS template_bindings_schema_check",
    "ALTER TABLE template_bindings DROP COLUMN IF EXISTS discovery",
    "ALTER TABLE template_bindings DROP COLUMN IF EXISTS parent_link_id",
    "ALTER TABLE template_bindings DROP COLUMN IF EXISTS schema",
    "ALTER TABLE template_bindings DROP CONSTRAINT IF EXISTS template_bindings_template_id_check",
    "ALTER TABLE template_bindings ALTER COLUMN template_id TYPE varchar(32)",
    "ALTER TABLE template_bindings ADD CONSTRAINT template_bindings_template_id_check "
    "CHECK (template_id ~ '^[a-z][a-z0-9_]{1,31}$')",
]


# ------------------------------------------------------------------ frozen helpers
def identity(type_: str, config: dict[str, Any]) -> tuple[Any, ...] | None:
    """Frozen copy of `netmon.templates.apply.identity` as of 1.11 (a test compares both)."""
    if type_ in ("ping", "snmp_system", "snmp_cpu", "snmp_memory"):
        return (type_,)
    if type_ == "snmp_interface":
        try:
            return (type_, int(config.get("if_index")))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
    if type_ == "snmp_disk":
        return (type_, config.get("storage_descr"))
    if type_ == "snmp_custom":
        pct = str(config.get("percent_of_oid") or "").lstrip(".") or None
        return (type_, str(config.get("oid") or "").lstrip("."), pct)
    if type_ == "snmp_walk_count":
        cv = config.get("count_values")
        values = tuple(sorted(cv)) if isinstance(cv, list) else None
        return (type_, str(config.get("oid") or "").lstrip("."), values)
    if type_ == "http":
        return (type_, config.get("url"))
    if type_ == "tcp_port":
        return (type_, config.get("port"))
    if type_ == "dns":
        return (type_, config.get("query_name"), config.get("record_type"))
    return None


def item_key_of(key: Any) -> str:
    """The text form of an identity (frozen copy of `netmon.links.keys.schema1_key_text`)."""
    return json.dumps(list(key), separators=(",", ":"), ensure_ascii=False, sort_keys=True)


def template_digest(template: dict[str, Any]) -> str:
    text = json.dumps(template, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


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


def _schema1_templates() -> dict[str, dict[str, Any]]:
    """The schema-1 templates that exist now: the built-in library and, when the data
    directory is known, the user templates (a valid user file replaces a built-in one)."""
    from netmon.templates import registry

    cfg = op.get_context().config
    data_dir = cfg.attributes.get("data_dir") if cfg is not None else None
    if data_dir is None:
        data_dir = os.environ.get("NETMON_DATA_DIR")
    user_root = Path(data_dir) / "templates" if data_dir else None
    if user_root is not None and not user_root.is_dir():
        user_root = None
    reg = registry.build(registry.BUILTIN_DIR, user_root)
    return dict(reg.by_id)


# ------------------------------------------------------------------ upgrade
def upgrade() -> None:
    bind = op.get_bind()
    for stmt in UPGRADE:
        op.execute(sa.text(stmt))
    n = _batch_size()
    report: dict[str, Any] = {
        "version": VERSION,
        "links_created": [],
        "standalone": [],
        "paused_links": [],
        "protection_exceptions": [],
        "discovery_rules": 0,
        "discovered_objects": 0,
        "sync_not_mapped": [],
    }
    _schema2(bind, n, report)
    templates = _schema1_templates()
    links: dict[tuple[int, str], int] = {}
    _schema1(bind, n, templates, links, report)
    _template_sync(bind, n, templates, links, report)
    _links_out(bind, report)
    _paused(bind, report)
    _finish(bind, report)


def _schema2(bind: Any, n: int, report: dict[str, Any]) -> None:
    # 1. instance sets -> discovery rules, instances -> objects (old tables only read)
    bind.execute(
        sa.text(
            "INSERT INTO discovery_rules (link_id, item_key, kind, auto_add, rules, exclude, "
            "max_objects, keep_days, missing_policy, missing_days, sync_interval_s, "
            "last_sync_at, last_result, capped, legacy_source, legacy_set_id) "
            "SELECT binding_id, set_key, 'instance_set', auto_add, rules, exclude, "
            "max_instances, 0, missing_policy, missing_days, sync_interval_s, last_sync_at, "
            "last_sync_result, capped, 'instance_set', id FROM infra_instance_sets ORDER BY id "
            "ON CONFLICT DO NOTHING"
        )
    )
    last = 0
    while True:
        top = bind.execute(
            sa.text(
                "SELECT max(id) FROM (SELECT id FROM infra_instances WHERE id > :l ORDER BY id "
                "LIMIT :n) x"
            ),
            {"l": last, "n": n},
        ).scalar()
        if top is None:
            break
        bind.execute(
            sa.text(
                "INSERT INTO discovered_objects (rule_id, key, label, attributes, present, "
                "first_seen, last_seen, missing_since, monitor, sensor_id, legacy_instance_id) "
                "SELECT r.id, i.key, i.label, i.attributes, i.present, i.first_seen, "
                "i.last_seen, i.missing_since, i.monitor, i.sensor_id, i.id "
                "FROM infra_instances i JOIN discovery_rules r ON r.legacy_set_id = i.set_id "
                "WHERE i.id > :l AND i.id <= :t ORDER BY i.id ON CONFLICT DO NOTHING"
            ),
            {"l": last, "t": top},
        )
        last = int(top)
    # 2. schema-2 sensors -> their binding (the lowest id wins an item key; later ones stay
    # standalone and are reported)
    last = 0
    while True:
        top = bind.execute(
            sa.text(
                "SELECT max(id) FROM (SELECT id FROM sensors WHERE id > :l ORDER BY id LIMIT :n) x"
            ),
            {"l": last, "n": n},
        ).scalar()
        if top is None:
            break
        rows = bind.execute(
            sa.text(
                "SELECT s.id, s.name, s.device_id, d.name AS device_name, b.id AS link_id, "  # noqa: S608
                f"{S2_ITEM_KEY_SQL} AS item_key, "
                "jsonb_typeof(s.config->'binding_id') AS bt "
                "FROM sensors s JOIN devices d ON d.id = s.device_id "
                "LEFT JOIN template_bindings b ON jsonb_typeof(s.config->'binding_id') = "
                "'number' AND b.id::text = s.config->>'binding_id' "
                "WHERE s.id > :l AND s.id <= :t AND s.config ? 'binding_id' "
                "AND s.link_id IS NULL AND (s.origin LIKE 'template:%' OR "
                "jsonb_typeof(s.config->'binding_id') = 'number') ORDER BY s.id"
            ),
            {"l": last, "t": top},
        ).all()
        updates = []
        taken = _taken(bind, [(int(r.link_id), str(r.item_key)) for r in rows if r.link_id])
        for r in rows:
            if r.link_id is None:
                reason = "detached" if r.bt != "number" else "link_missing"
                report["standalone"].append(_standalone(r, reason, 2))
                continue
            k = (int(r.link_id), str(r.item_key))
            if k in taken:
                report["standalone"].append(_standalone(r, "duplicate_item", 2))
                continue
            taken.add(k)
            updates.append({"id": r.id, "l": k[0], "k": k[1]})
        if updates:
            bind.execute(
                sa.text("UPDATE sensors SET link_id = :l, item_key = :k WHERE id = :id"),
                updates,
            )
        last = int(top)


def _taken(bind: Any, pairs: list[tuple[int, str]]) -> set[tuple[int, str]]:
    """The (link, item key) pairs among `pairs` that a sensor already holds (one query)."""
    if not pairs:
        return set()
    rows = bind.execute(
        sa.text(
            "SELECT link_id, item_key FROM sensors WHERE link_id = ANY(:l) AND item_key = ANY(:k)"
        ),
        {"l": sorted({p[0] for p in pairs}), "k": sorted({p[1] for p in pairs})},
    )
    return {(int(r.link_id), str(r.item_key)) for r in rows} & set(pairs)


def _standalone(r: Any, reason: str, schema: int) -> dict[str, Any]:
    return {
        "sensor_id": int(r.id),
        "name": str(r.name),
        "device_id": int(r.device_id),
        "device_name": str(r.device_name),
        "schema": schema,
        "reason": reason,
    }


def _link(
    bind: Any,
    links: dict[tuple[int, str], int],
    device_id: int,
    template: dict[str, Any],
) -> int | None:
    """The schema-1 link of (device, template): created once (ON CONFLICT: an existing row of
    the other schema with the same id is never taken over -> None)."""
    k = (device_id, str(template["id"]))
    if k in links:
        return links[k]
    resolved = {
        "schema": 1,
        "template": {
            "id": template["id"],
            "version": int(template.get("version") or 1),
            "source": "user" if template.get("source") == "user" else "builtin",
        },
    }
    new_id = bind.execute(
        sa.text(
            "INSERT INTO template_bindings (device_id, template_id, template_version, "
            "template_source, instance_key, params, resolved, resolved_digest, schema, state) "
            "VALUES (:d, :t, :v, :src, '', '{}'::jsonb, CAST(:r AS jsonb), :dg, 1, 'active') "
            "ON CONFLICT (device_id, template_id, instance_key) DO NOTHING RETURNING id"
        ),
        {
            "d": device_id,
            "t": template["id"],
            "v": resolved["template"]["version"],
            "src": resolved["template"]["source"],
            "r": json.dumps(resolved),
            "dg": template_digest(template),
        },
    ).scalar()
    if new_id is None:
        row = bind.execute(
            sa.text(
                "SELECT id, schema FROM template_bindings WHERE device_id = :d "
                "AND template_id = :t AND instance_key = ''"
            ),
            {"d": device_id, "t": template["id"]},
        ).first()
        if row is None or int(row.schema) != 1:
            return None
        new_id = row.id
    links[k] = int(new_id)
    return int(new_id)


def _schema1(
    bind: Any,
    n: int,
    templates: dict[str, dict[str, Any]],
    links: dict[tuple[int, str], int],
    report: dict[str, Any],
) -> None:
    overrides = json.dumps(UPGRADE_OVERRIDES)
    last = 0
    while True:
        rows = bind.execute(
            sa.text(
                "SELECT s.id, s.name, s.type, s.config, s.origin, s.device_id, "
                "d.name AS device_name FROM sensors s JOIN devices d ON d.id = s.device_id "
                "WHERE s.id > :l AND s.origin LIKE 'template:%' AND NOT (s.config ? 'binding_id') "
                "AND s.link_id IS NULL ORDER BY s.id LIMIT :n"
            ),
            {"l": last, "n": n},
        ).all()
        if not rows:
            break
        updates = []
        candidates: list[tuple[Any, tuple[int, str]]] = []
        for r in rows:
            template = templates.get(str(r.origin)[len("template:") :])
            cfg = r.config if isinstance(r.config, dict) else {}
            key = identity(str(r.type), cfg)
            if template is None:
                report["standalone"].append(_standalone(r, "template_missing", 1))
                continue
            if key is None:
                report["standalone"].append(_standalone(r, "no_identity", 1))
                continue
            link_id = _link(bind, links, int(r.device_id), template)
            if link_id is None:
                report["standalone"].append(_standalone(r, "template_conflict", 1))
                continue
            candidates.append((r, (link_id, item_key_of(key))))
        taken = _taken(bind, [k for _, k in candidates])
        for r, k in candidates:
            if k in taken:
                report["standalone"].append(_standalone(r, "duplicate_item", 1))
                continue
            taken.add(k)
            updates.append({"id": r.id, "l": k[0], "k": k[1], "o": overrides})
        if updates:
            bind.execute(
                sa.text(
                    "UPDATE sensors SET link_id = :l, item_key = :k, overrides = CAST(:o AS jsonb) "
                    "WHERE id = :id"
                ),
                updates,
            )
        last = int(rows[-1].id)


def _template_sync(
    bind: Any,
    n: int,
    templates: dict[str, dict[str, Any]],
    links: dict[tuple[int, str], int],
    report: dict[str, Any],
) -> None:
    last: tuple[int, str] = (0, "")
    while True:
        rows = bind.execute(
            sa.text(
                "SELECT t.device_id, t.template_id, t.enabled, t.known, t.ignored, "
                "t.last_sync_at, t.last_result, t.created_at, d.name AS device_name "
                "FROM device_template_sync t JOIN devices d ON d.id = t.device_id "
                "WHERE (t.device_id, t.template_id) > (:d, :t) "
                "ORDER BY t.device_id, t.template_id LIMIT :n"
            ),
            {"d": last[0], "t": last[1], "n": n},
        ).all()
        if not rows:
            break
        for r in rows:
            template = templates.get(str(r.template_id))
            link_id = (
                _link(bind, links, int(r.device_id), template) if template is not None else None
            )
            if link_id is None:
                report["sync_not_mapped"].append(
                    {
                        "device_id": int(r.device_id),
                        "device_name": str(r.device_name),
                        "template_id": str(r.template_id),
                        "reason": "template_missing" if template is None else "template_conflict",
                    }
                )
                continue
            _sync_rule(bind, link_id, r)
        last = (int(rows[-1].device_id), str(rows[-1].template_id))


def _sync_rule(bind: Any, link_id: int, r: Any) -> None:
    rule_id = bind.execute(
        sa.text(
            "INSERT INTO discovery_rules (link_id, item_key, kind, auto_add, keep_days, "
            "missing_policy, last_sync_at, last_result, legacy_source) VALUES (:l, 'snmp_table', "
            "'snmp_table', :a, 0, 'pause', :ls, CAST(:lr AS jsonb), 'template_sync') "
            "ON CONFLICT (link_id, item_key) DO NOTHING RETURNING id"
        ),
        {
            "l": link_id,
            "a": "rules" if r.enabled else "off",
            "ls": r.last_sync_at,
            "lr": None if r.last_result is None else json.dumps(r.last_result),
        },
    ).scalar()
    if rule_id is None:
        return
    seen = r.last_sync_at or r.created_at
    sensors = {
        str(s.item_key): s
        for s in bind.execute(
            sa.text("SELECT id, name, item_key, state FROM sensors WHERE link_id = :l"),
            {"l": link_id},
        )
    }
    ignored = {item_key_of(k if isinstance(k, list) else [k]) for k in (r.ignored or [])}
    # [1.10.0] the row-keys mark `["#row-keys", 1]` of `known` is no key: it stays on the row
    keys = [item_key_of(k if isinstance(k, list) else [k]) for k in (r.known or [])
            if k != ["#row-keys", 1]]  # fmt: skip
    keys += [k for k in sorted(ignored) if k not in set(keys)]
    rows = []
    for key in dict.fromkeys(keys):
        s = sensors.get(key)
        state = (s.state if s is not None and isinstance(s.state, dict) else {}) or {}
        missing = state.get("template_sync_missing")
        rows.append(
            {
                "r": rule_id,
                "k": key,
                "lb": str(s.name) if s is not None else key,
                "p": not missing,
                "fs": seen,
                "lsn": seen,
                "ms": _when(missing),
                "m": "ignored" if key in ignored else "auto",
                "s": s.id if s is not None else None,
            }
        )
    if rows:
        bind.execute(
            sa.text(
                "INSERT INTO discovered_objects (rule_id, key, label, present, first_seen, "
                "last_seen, missing_since, monitor, sensor_id) VALUES (:r, :k, :lb, :p, :fs, "
                ":lsn, :ms, :m, :s) ON CONFLICT DO NOTHING"
            ),
            rows,
        )


def _when(v: Any) -> datetime | None:
    """A "missing since" mark of the template sync (ISO text), else None."""
    if not isinstance(v, str):
        return None
    try:
        dt = datetime.fromisoformat(v)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _links_out(bind: Any, report: dict[str, Any]) -> None:
    for r in bind.execute(
        sa.text(
            "SELECT b.id, b.schema, b.device_id, d.name AS device_name, b.template_id, "
            "(SELECT count(*) FROM sensors s WHERE s.link_id = b.id) AS sensors "
            "FROM template_bindings b JOIN devices d ON d.id = b.device_id ORDER BY b.id"
        )
    ):
        report["links_created"].append(
            {
                "link_id": int(r.id),
                "schema": int(r.schema),
                "device_id": int(r.device_id),
                "device_name": str(r.device_name),
                "template_id": str(r.template_id),
                "sensors": int(r.sensors),
            }
        )
    report["discovery_rules"] = int(
        bind.execute(sa.text("SELECT count(*) FROM discovery_rules")).scalar_one()
    )
    report["discovered_objects"] = int(
        bind.execute(sa.text("SELECT count(*) FROM discovered_objects")).scalar_one()
    )


def _paused(bind: Any, report: dict[str, Any]) -> None:
    """Links that collect nothing at the upgrade: paused bindings and bindings whose area toggle
    is OFF (their sensors read "Feature off"). Nothing about them changes here."""
    for r in bind.execute(
        sa.text(
            "SELECT b.id, b.device_id, d.name AS device_name, b.template_id, b.state, "
            "b.resolved #>> '{template,requires,feature}' AS feature, "
            "(SELECT st.value FROM settings st WHERE st.key = 'feature_' || "
            "(b.resolved #>> '{template,requires,feature}') || '_enabled') AS on "
            "FROM template_bindings b JOIN devices d ON d.id = b.device_id "
            "WHERE b.schema = 2 ORDER BY b.id"
        )
    ):
        if r.state != "active":
            reason = "paused"
        elif r.feature and r.on is not True:
            reason = f"feature_off:{r.feature}"
        else:
            continue
        report["paused_links"].append(
            {
                "link_id": int(r.id),
                "device_id": int(r.device_id),
                "device_name": str(r.device_name),
                "template_id": str(r.template_id),
                "reason": reason,
            }
        )


def _finish(bind: Any, report: dict[str, Any]) -> None:
    s1 = sum(1 for x in report["links_created"] if x["schema"] == 1)
    s2 = len(report["links_created"]) - s1
    event_id = None
    if report["links_created"] or report["standalone"] or report.get("sync_not_mapped"):
        message = (
            f"Upgrade to {VERSION}: {s1 + s2} template links ({s1} device templates, {s2} "
            f"service templates), {len(report['standalone'])} template sensors stay standalone, "
            f"{len(report['paused_links'])} links paused. Nothing was started or stopped. "
            "Admins: see the upgrade report."
        )
        event_id = bind.execute(
            sa.text("INSERT INTO events (kind, message) VALUES ('system', :m) RETURNING id"),
            {"m": message},
        ).scalar()
    bind.execute(
        sa.text(
            "INSERT INTO upgrade_reports (version, report, event_id) "
            "VALUES (:v, CAST(:r AS jsonb), :e) ON CONFLICT (version) DO UPDATE "
            "SET report = EXCLUDED.report, event_id = EXCLUDED.event_id, created_at = now()"
        ),
        {"v": VERSION, "r": json.dumps(report, ensure_ascii=False), "e": event_id},
    )


# ------------------------------------------------------------------ downgrade
def _made_in_111(bind: Any) -> dict[str, int]:
    """What a downgrade would lose: device-template links, discovery rules that are not a copy
    of a 1.10 row, rules (copies of a 1.10 row) with `keep_days` > 0, channels that follow
    their template."""
    if not bind.execute(sa.text("SELECT to_regclass('discovery_rules')")).scalar():
        return {}
    got = {
        "device template links": "SELECT count(*) FROM template_bindings WHERE schema <> 2",
        "discovery rules": "SELECT count(*) FROM discovery_rules WHERE legacy_source IS NULL",
        # [1.11 D3/H3] a copy of a 1.10 row that removes its gone objects after `keep_days`:
        # 1.10 has no such concept (it would silently keep them forever again)
        "discovery rules with automatic removal of gone objects (keep_days)": (
            "SELECT count(*) FROM discovery_rules WHERE legacy_source IS NOT NULL AND keep_days > 0"
        ),
        "channels following their template": "SELECT count(*) FROM sensor_channels WHERE follow",
    }
    out = {k: int(bind.execute(sa.text(q)).scalar_one()) for k, q in got.items()}
    return {k: v for k, v in out.items() if v}


def downgrade() -> None:
    bind = op.get_bind()
    lost = _made_in_111(bind)
    if lost and os.environ.get("NETMON_FORCE_DOWNGRADE") != "1":
        what = ", ".join(f"{v} {k}" for k, v in lost.items())
        raise RuntimeError(
            f"0050 downgrade refused: going back to 1.10 loses what 1.11 made ({what}): the "
            "template links, discovery rules and overrides. The sensors stay as ordinary 1.10 "
            "sensors with their origin and their current values. Set NETMON_FORCE_DOWNGRADE=1 "
            "to downgrade."
        )
    has_reports = bind.execute(sa.text("SELECT to_regclass('upgrade_reports')")).scalar()
    if has_reports:
        bind.execute(
            sa.text(
                "DELETE FROM events WHERE id IN (SELECT event_id FROM upgrade_reports "
                "WHERE event_id IS NOT NULL)"
            )
        )
    has_schema = bind.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = "
            "current_schema() AND table_name = 'template_bindings' AND column_name = 'schema')"
        )
    ).scalar()
    if has_schema:  # their sensors' link_id is set NULL by the foreign key
        bind.execute(sa.text("DELETE FROM template_bindings WHERE schema <> 2"))
    long_ids = bind.execute(
        sa.text("SELECT count(*) FROM template_bindings WHERE length(template_id) > 32")
    ).scalar_one()
    if long_ids:
        raise RuntimeError(
            f"0050 downgrade refused: {long_ids} template bindings have a template id longer "
            "than 32 characters, which 1.10 cannot store. Unbind them first."
        )
    for stmt in DOWNGRADE:
        op.execute(sa.text(stmt))
