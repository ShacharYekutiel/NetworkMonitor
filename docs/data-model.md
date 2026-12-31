# NetworkMonitor — Data Model (Phase 1 + Phase 2a + Phase 2b-1 + Phase 2b-2 + Phase 2b-3 + Phase 3 + Phase 3b)
# NetworkMonitor — Data Model (Phase 1 + Phase 2a + Phase 2b-1 + Phase 2b-2 + Phase 2b-3 + Phase 3 + 1.3)

Sections and rows marked **[2a]** belong to the Phase 2a contract (auto-discovery, device templates,
`snmp_custom` / `snmp_disk` sensors, Telegram channel). Everything else is the Phase 1 contract and is unchanged.
Phase 2a schema changes are all in **migration `0003`** (see [§ Phase 2a migration](#phase-2a-migration-0003)).
Sections marked **[2b-1]** (dependencies, `unreachable`, maintenance, acknowledge, escalation, fingerprinting,
HPE switch templates, topology) are in [§ Phase 2b-1](#2b-1-phase-2b-1-additions), migration `0004`.
Sections marked **[2b-2]** (switch ports view, template library, vendor templates) are in
[§ Phase 2b-2](#2b-2-phase-2b-2-additions), migration `0005`.
Sections marked **[2b-3]** (feature toggles, traps, syslog, event rules, flapping, SIEM forwarding, LAG,
Active Directory, audit log, timeline, Teams, API tokens) are in [§ Phase 2b-3](#2b-3-phase-2b-3-additions),
migration `0006`.
Sections marked **[3]** (config backup, flows, new-device alerts, SSO, reports, NOC screens, chat acknowledge)
are in [§ Phase 3](#3-phase-3-additions), migration `0007`.
Sections marked **[3b]** (assistant on Amazon Bedrock and the AI features) are in
[§ Phase 3b](#3b-phase-3b-additions), migration `0010`.
Sections marked **[1.3]** (sensor impact, important ports, LAG degraded, template options, IRF) are in
[§ Release 1.3](#13-release-13-additions), migration `0008`.
Sections marked **[1.3.1]** (IRF ports are important, named value maps, IRF role names) are in
[§ Release 1.3.1](#131-release-131-additions), migration `0009`.
Sections marked **[severity]** (alert severity: levels, mapping, overrides, rule severities) are in
[§ Alert severity](#severity-alert-severity), migration `0015`.
Sections marked **[profiles]** (release 1.6.0: connection profiles for SNMP and SSH credentials) are in
[§ Connection profiles](#profiles-connection-profiles-release-160), migration `0019`.
Sections marked **[if-noise]** (release 1.7.0: sensor event debounce / flapping, important-port criteria and
overrides) are in [§ Interface sensor event noise](#if-noise-interface-sensor-event-noise), migrations `0020` and
`0021` (per sensor / device / group overrides of the two protections).
Sections marked **[prefs]** (release 1.7.0: UI preferences stored in the account) are in
[§ users.preferences](#prefs-userspreferences), migration `0022`.
Sections marked **[grouping]** (per-device alert grouping, release 1.8.0: device incidents, overrides, rule mode, held-notification bookkeeping)
are in [§ Per-device alert grouping](#grouping-per-device-alert-grouping-release-180), migration `0023`.
Sections marked **[existing]** (existing problems when an alert rule is created or enabled, release 1.8.0) are in
[§ Existing problems on rule create / enable](#existing-existing-problems-on-rule-create--enable-release-180), migration
`0024`.
Sections marked **[scope]** (multi-sensor alert rule scope, release 1.8.0: all sensors, or chosen sensors / sensor
types / groups / devices) are in [§ Multi-sensor rule scope](#scope-multi-sensor-rule-scope-release-180), migration
`0025`.
Sections marked **[notif-log]** (the notification send log, release 1.8.0) are in
[§ Notification send log](#notif-log-notification-send-log-release-180), migration `0026`.
Sections marked **[backup-report]** (one report per configuration backup run, release 1.8.0) are in
[§ Backup run report](#backup-report-one-report-per-configuration-backup-run-release-180), migration `0027`.
Sections marked **[ops]** (My operations: `operations`, `operation_failures`, export files) are in
[§ My operations](#ops-my-operations), migration `0042` (after the infra chain `0031`–`0041`; 1.9.0 integration).
**Cross-reference (infrastructure line, branch `infra`; not yet released):** sections marked **[teams-T]** (teams,
membership only), **[dash-D1]** (dashboard builder) and **[infra-F0]** (infrastructure foundations) are at the end of
this file, provisional migrations `0031_infra_teams`, `0032_infra_dashboards`, `0033_infra_foundations`,
`0034_infra_kiosk_display` (renumbered
after each network release, § [infra-F0] Migration numbering).

PostgreSQL ≥ 14 holds the data, and TimescaleDB is optional (see [architecture.md §6](architecture.md)). Alembic
migrations own the schema.

## General rules

- Every timestamp is `timestamptz` and is stored in UTC. The API renders them as ISO-8601 with a `Z` suffix.
- Enum-like columns are `text` with a `CHECK` constraint, not PG enums, so later migrations stay cheap.
- `created_at` / `updated_at`: `timestamptz NOT NULL DEFAULT now()`. The ORM sets `updated_at` on update.
- IDs are `integer GENERATED ALWAYS AS IDENTITY`, except `events.id`, which is `bigint`.
- JSON columns are `jsonb NOT NULL DEFAULT '{}'`, unless the column is noted as nullable.

## Enums

| Name | Values |
|---|---|
| `status` | `up`, `warning`, `down`, `paused`, `unknown` |
| `role` | `admin`, `viewer` |
| `language` | `en`, `he` |
| `sensor_type` | `ping`, `snmp_system`, `snmp_cpu`, `snmp_memory`, `snmp_interface`, `http`, `tcp_port`, `dns`, **[2a]** `snmp_custom`, `snmp_disk` |
| `snmp_version` | `v1`, `v2c`, `v3` |
| `notification_type` | `email`, `webhook`, **[2a]** `telegram` |
| `event_kind` | `status_change`, `notification`, `system`, **[2a]** `discovery` |
| **[2a]** `device_class` | `router`, `switch`, `access_point`, `printer`, `nas`, `server`, `workstation`, `unknown` (`router` covers firewalls and gateways) |
| **[2a]** `scan_status` | `running`, `completed`, `cancelled`, `failed` |
| **[2a]** `scan_trigger` | `manual`, `scheduled` |

**Status severity** is used for rollups and sorting, from highest to lowest: `down` (4) > `warning` (3) >
`unknown` (2) > `up` (1) > `paused` (0). **[2b-1]** adds `unreachable` between `warning` and `unknown`
([§ enum changes](#2b-1-enum-changes)).

## Tables

### `users`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| username | varchar(64) | NOT NULL, `^[A-Za-z0-9._-]{3,64}$`, unique index on `lower(username)` |
| email | varchar(255) | NULL |
| password_hash | text | NOT NULL (argon2id, argon2-cffi defaults) |
| role | text | NOT NULL CHECK in role, DEFAULT `viewer` |
| language | text | NOT NULL CHECK in language, DEFAULT `en` |
| preferences **[prefs]** | jsonb | NOT NULL DEFAULT `'{}'` — the account's UI preferences, see [§ [prefs]](#prefs-userspreferences) |
| is_active | boolean | NOT NULL DEFAULT true |
| token_version | integer | NOT NULL DEFAULT 0. Incremented on password change, role change, deactivation and logout-all. JWTs carry it. |
| last_login_at | timestamptz | NULL |
| created_at, updated_at | timestamptz | |

### `groups`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| parent_id | integer | NULL, FK `groups.id` ON DELETE CASCADE |
| name | varchar(128) | NOT NULL. Unique index on `(COALESCE(parent_id, 0), lower(name))`. |
| description | text | NOT NULL DEFAULT '' |
| snmp_credentials | jsonb | **NULL** = inherit from the parent (see SNMP credentials) |
| sort_order | integer | NOT NULL DEFAULT 0 |
| created_at, updated_at | timestamptz | |

The API layer prevents cycles: if `parent_id` would make the group its own ancestor, the API returns
`400 group_cycle` (also for the bulk `POST /api/tree/move`, [tree-move] in api.md).

### `devices`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| group_id | integer | NOT NULL, FK `groups.id` ON DELETE CASCADE, index |
| name | varchar(128) | NOT NULL |
| host | varchar(255) | NOT NULL. A hostname, an IPv4 address or an IPv6 address. |
| description | text | NOT NULL DEFAULT '' |
| enabled | boolean | NOT NULL DEFAULT true. When false, all of the device's sensors are effectively paused. |
| snmp_credentials | jsonb | **NULL** = inherit from the group chain |
| sort_order | integer | NOT NULL DEFAULT 0 |
| created_at, updated_at | timestamptz | |

### `sensors`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| device_id | integer | NOT NULL, FK `devices.id` ON DELETE CASCADE, index |
| name | varchar(128) | NOT NULL |
| type | text | NOT NULL CHECK in sensor_type. Immutable after creation. |
| config | jsonb | NOT NULL. The per-type schema below. |
| interval_s | integer | NOT NULL DEFAULT 60, CHECK `10 <= interval_s <= 86400` |
| enabled | boolean | NOT NULL DEFAULT true (false = paused by the user) |
| status | text | NOT NULL CHECK in status, DEFAULT `unknown` |
| status_message | text | NOT NULL DEFAULT '' (e.g. "Request timed out", "latency_ms 612 > 500") |
| last_check_at | timestamptz | NULL |
| last_status_change_at | timestamptz | NULL |
| state | jsonb | NOT NULL DEFAULT '{}'. Internal poller state (e.g. the last SNMP counters). **Never exposed by the API.** |
| sort_order | integer | NOT NULL DEFAULT 0 |
| impact | text | **[1.3]** NOT NULL DEFAULT `critical` CHECK in (`critical`,`warning`,`none`): contribution to the device status ([§ 1.3](#13-sensor-impact)) |
| origin | text | **[template-switch]** NULL. `manual` (sensor form / `POST /api/sensors`), `auto` (default sensors of `POST /api/devices`, automatic event sensors), `template:<id>` (apply template, discovery import); NULL = created before migration `0016`. Not exposed by the sensor API; read by the apply dialog ([§ Sensors a template replaces](#template-switch-sensors-a-template-replaces)) |
| created_at, updated_at | timestamptz | |

Index: `(status)`.

The stored `status` is `paused` whenever `enabled = false` or the device has `enabled = false`. The API writes
this in the same transaction as the pause. When a sensor resumes, its status is set to `unknown` until the next
check runs.

### `sensor_channels`
The rows are created automatically from the sensor type's channel definitions when a sensor is created.
Thresholds start from the defaults and can be overridden.

| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| sensor_id | integer | NOT NULL, FK `sensors.id` ON DELETE CASCADE |
| key | varchar(64) | NOT NULL. UNIQUE `(sensor_id, key)`. |
| unit | varchar(16) | NOT NULL (copied from the definition). **[2a]** For `snmp_custom` it is copied from `config.unit` and updated when a PATCH changes `config.unit`. |
| warning_min | double precision | NULL |
| warning_max | double precision | NULL |
| down_min | double precision | NULL |
| down_max | double precision | NULL |
| last_value | double precision | NULL |
| status | text | NOT NULL CHECK in (`up`,`warning`,`down`,`unknown`) DEFAULT `unknown` |

**Threshold semantics** (each limit is optional, and a null limit is ignored):

| Channel status | Rule |
|---|---|
| `down` | `value > down_max` OR `value < down_min` |
| `warning` | otherwise, `value > warning_max` OR `value < warning_min` |
| `up` | otherwise |

**Sensor status** after a check:

- If the check itself failed (timeout, unreachable, auth error, HTTP keyword mismatch, unexpected status code,
  DNS expected answer mismatch, ...), the sensor is `down` and `status_message` holds the error.
- Otherwise the sensor takes the worst status among its channels. A channel that returned no value this run
  (e.g. `ssl_days_left` on plain HTTP) keeps `last_value = NULL`, gets `status = 'unknown'`, and is ignored in
  the worst-of calculation.

### `measurements` (time-series; a hypertable when Timescale is available)
| Column | Type | Constraints |
|---|---|---|
| time | timestamptz | NOT NULL |
| sensor_id | integer | NOT NULL. **No FK** (for hypertable/bulk-delete performance). |
| channel | varchar(64) | NOT NULL (= `sensor_channels.key`) |
| value | double precision | NOT NULL |

- Index: `(sensor_id, channel, time DESC)`. In fallback mode there is also a BRIN index on `(time)`.
- There is no primary key.
- One row is written per channel per successful check. A failed check writes no rows. Its status lives in
  `sensors` and `events`.
- When a sensor is deleted, a background task runs `DELETE FROM measurements WHERE sensor_id = $1`. Orphan rows
  are harmless and age out through retention anyway.

### `events`
| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK |
| time | timestamptz | NOT NULL DEFAULT now() |
| kind | text | NOT NULL CHECK in event_kind |
| sensor_id | integer | NULL, FK `sensors.id` ON DELETE SET NULL |
| device_id | integer | NULL, FK `devices.id` ON DELETE SET NULL |
| group_id | integer | NULL, FK `groups.id` ON DELETE SET NULL (the device's group at event time) |
| sensor_name | varchar(128) | NULL. A snapshot, so the event stays readable after a delete. |
| device_name | varchar(128) | NULL. A snapshot. |
| old_status | text | NULL CHECK in status |
| new_status | text | NULL CHECK in status |
| message | text | NOT NULL DEFAULT '' |

Indexes: `(time DESC)`, `(sensor_id, time DESC)`, `(device_id, time DESC)`.

- `status_change`: written for every sensor status transition, including to and from `paused` and `unknown`.
- `notification`: a failed notification. The `message` holds the channel name and the error.
- `system`: e.g. "NetworkMonitor started", "TimescaleDB not available — using plain PostgreSQL".
- **[2a]** `discovery`: a scheduled discovery scan found new hosts, or a scheduled scan failed. All
  sensor/device/group columns are NULL. The new-hosts event is written for **every** completed, non-baseline
  scheduled scan with `new_hosts > 0`, **whether or not** the profile has `notify_new_hosts`; only the
  notifications (email/webhook/Telegram) are opt-in. Example message: `Discovery "LAN": 2 new hosts: 10.0.0.5 (printer, brother), 10.0.0.9`.

### `notification_channels`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| name | varchar(128) | NOT NULL, unique |
| type | text | NOT NULL CHECK in notification_type |
| config | jsonb | NOT NULL (the schemas below) |
| enabled | boolean | NOT NULL DEFAULT true |
| created_at, updated_at | timestamptz | |

- `email` config: `{"to": ["ops@example.com", ...]}` (1–20 addresses). The SMTP server comes from `settings.smtp`.
- `webhook` config:
  `{"url": "https://...", "headers": {"X-Token": "..."}, "verify_tls": true, "timeout_s": 10}`.
  `headers` defaults to `{}`, `verify_tls` to true, and `timeout_s` (1–60) to 10. The method is always POST with
  a JSON body (the payload is in [api.md](api.md#webhook-payload)).
- **[2a]** `telegram` config:
  `{"bot_token": "123456789:AAE...", "chat_id": "-1001234567890", "parse_mode": "HTML", "disable_notification": false}`.
  - `bot_token`: **secret** (write-only, `bot_token_set` in responses). Required on create. Validated with
    `^\d{3,20}:[A-Za-z0-9_-]{20,100}$`.
  - `chat_id`: string. Either a numeric id `^-?\d{1,20}$` (negative for groups/supergroups/channels, e.g.
    `-1001234567890`) or a public channel/group username `^@[A-Za-z][A-Za-z0-9_]{3,31}$`.
  - `parse_mode`: `"HTML"` (default) or `null` (plain text).
  - `disable_notification`: bool, default false (Telegram "silent" message).
  - Sending is described in [api.md § Telegram](api.md#telegram-messages-2a).

### `alert_rules`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| name | varchar(128) | NOT NULL |
| sensor_id | integer | **NULL = global rule** (all sensors). FK `sensors.id` ON DELETE CASCADE. **[scope] Dropped in `0025`**: replaced by `scope_mode` and `alert_rule_sensors` (see [§ [scope]](#scope-multi-sensor-rule-scope-release-180)). |
| on_statuses | text[] | NOT NULL, non-empty, subset of {`down`,`warning`,`up`} |
| delay_s | integer | NOT NULL DEFAULT 0, CHECK `0 <= delay_s <= 86400` |
| enabled | boolean | NOT NULL DEFAULT true |
| created_at, updated_at | timestamptz | |

### `alert_notified`
| Column | Type | Constraints |
|---|---|---|
| rule_id | integer | FK `alert_rules.id` ON DELETE CASCADE |
| sensor_id | integer | FK `sensors.id` ON DELETE CASCADE |
| status | text | NOT NULL CHECK in (`down`,`warning`): the problem status last notified |
| time | timestamptz | NOT NULL DEFAULT now() |
| | | PK `(rule_id, sensor_id)` |

A row is written when a rule sent a `down`/`warning` notification and deleted when it sent the `up`.

### `alert_rule_channels`
| Column | Type | Constraints |
|---|---|---|
| rule_id | integer | FK `alert_rules.id` ON DELETE CASCADE |
| channel_id | integer | FK `notification_channels.id` ON DELETE CASCADE |
| | | PK `(rule_id, channel_id)` |

**Alert semantics:**

- A `status_change` event to a status S matches a rule when all of these hold:
  - the rule is enabled;
  - the rule's `sensor_id` is NULL or equal to the event's sensor;
  - S is in `on_statuses`.
- A transition to `up` fires for a rule only when that rule actually **sent** a `down`/`warning` notification
  for this sensor before (at least one channel succeeded). This is persisted in `alert_notified`, so it
  survives restarts, pauses and `unknown` in between, and a delayed rule whose problem recovered within the
  delay sends no orphan `up`.
- Transitions to `paused` or `unknown` never fire.
- With `delay_s > 0`, the engine schedules an in-memory timer. When it expires, the engine sends only if the
  sensor's current status is still S, nothing else changed the status in between, and the rule still exists,
  is enabled and still matches (its current channels are used). Pending timers are lost on
  restart, which is acceptable for the MVP. **[2b-1] Superseded:** delays, escalation and reminders are
  persisted in `alert_state` ([§ alert state](#2b-1-alert-state-escalation-reminders-ack)); `alert_notified` is
  replaced by it.
- One notification is sent per (rule, channel). If a global rule and a sensor rule both target the same channel
  for the same event, the engine sends it once. [1.8.0] Decided from persisted state (`engine.told_channels`): a
  problem message skips a channel that another rule's `alert_state` row for the same sensor and status-change event
  has already reached (`primary_sent_at` set, the channel in its `notified_channel_ids` and among that rule's own
  channels), so this also holds after a restart; the existing-problems estimate `already_notified` reads the same.

### `settings`
Key/value store: `key varchar(64) PK`, `value jsonb NOT NULL`, `updated_at`. Every key has a code default, so a
missing row means the default applies.

| key | value schema | default |
|---|---|---|
| `smtp` | `{"host": str, "port": int, "security": "none"\|"starttls"\|"ssl", "username": str\|null, "password": str\|null, "from_address": str, "from_name": str}` | `{"host":"","port":587,"security":"starttls","username":null,"password":null,"from_address":"","from_name":"NetworkMonitor"}` |
| `retention_days` | int, 1–3650 | `90` |
| `event_retention_days` | int, 1–3650 | `365` |
| `default_interval_s` | int, 10–86400 | `60` |
| `default_language` | `"en"` \| `"he"` | `"en"` (used for notifications and the login page) |
| `public_base_url` | str \| null | `null` (used for links in notifications, e.g. `http://netmon.local:8080`) |
| **[1.10.0]** `poll_write_timeouts_enabled`, `poll_write_lock_timeout_ms`, `poll_write_statement_timeout_s`, `poll_stuck_watch_enabled`, `poll_stuck_margin_s`, `sensor_stuck_intervals` | see [§ Poll robustness settings](#poll-robustness-settings) | ON (`true`, 5000, 30, `true`, 60, 3) |
| **[1.10.0]** former constants: `poll_write_failure_event_every_s`, `assistant_flow_rows_max`, `assistant_flow_windows_max`, `assistant_flow_filter_errors_max`, `assistant_flow_candidates_max`, `assistant_flow_resolved_items_max`, `aws_cert_expiring_days`, `aws_http_connect_timeout_s`, `aws_http_timeout_s`, `aws_stream_first_event_timeout_s`, `aws_stream_idle_timeout_s`, `aws_metadata_timeout_s` | see [§ Former constants made settings](#settings-110-former-constants) | the old constants (3600, 25, 25, 10, 10, 20, 30, 10, 90, 60, 30, 2) |

## SNMP credentials (jsonb in `groups.snmp_credentials` / `devices.snmp_credentials`)

```json
{
  "version": "v2c",
  "port": 161,
  "timeout_s": 2,
  "retries": 1,
  "community": "public",
  "v3_username": null,
  "v3_security_level": null,
  "v3_auth_protocol": null,
  "v3_auth_key": null,
  "v3_priv_protocol": null,
  "v3_priv_key": null
}
```

| Field | Values and limits |
|---|---|
| `version` | `v1`, `v2c`, `v3` |
| `port` | 1–65535 |
| `timeout_s` | 1–30 |
| `retries` | 0–5 |
| `community` | Used by v1/v2c only |
| `v3_security_level` | `noAuthNoPriv`, `authNoPriv`, `authPriv` |
| `v3_auth_protocol` | `MD5`, `SHA`, `SHA224`, `SHA256`, `SHA384`, `SHA512` |
| `v3_priv_protocol` | `DES`, `AES128`, `AES192`, `AES256` |
| `v3_auth_key`, `v3_priv_key` | Secret. 8–64 characters. |

- **Resolution:** use the device's credentials. If they are NULL, walk up the group chain and use the first
  non-null `snmp_credentials`. If none is found, use the built-in default:
  `{"version":"v2c","port":161,"timeout_s":2,"retries":1,"community":"public"}`.
- **Secret fields** (`community`, `v3_auth_key`, `v3_priv_key`, `settings.smtp.password`, **[2a]**
  `notification_channels.config.bot_token` (telegram), and the discovery `extra_communities` / `extra_v3[].v3_auth_key` /
  `extra_v3[].v3_priv_key`) are write-only in the API (see
  [api.md § Secret fields](api.md#secret-fields)). Phase 1 stores them in plaintext in the DB. The DB is not
  exposed outside the host or container network.

## Sensor types: config and channels

`poller/sensor_types.py` is the code source of truth and must match this section. `GET /api/sensor-types` serves
these definitions.

- **Config keys:** the API rejects unknown config keys (`422`) and fills omitted keys with their defaults. The
  stored config is always complete.
- **Primary channel:** the channel shown in the tree and lists.
- **Default thresholds:** written as `warning_max`/`down_max` and `warning_min`/`down_min`. "—" means null.

### `ping`
Config:

| Key | Type | Default | Limits |
|---|---|---|---|
| `count` | int | 4 | 1–20 |
| `timeout_ms` | int | 1000 | 100–10000, per packet |
| `packet_size` | int | 56 | 16–1472 |

Channels (primary: `latency_ms`):

| key | unit | meaning | warning_max | down_max | min limits |
|---|---|---|---|---|---|
| `latency_ms` | ms | average round-trip time (RTT) of the replies | 100 | 500 | — |
| `packet_loss_pct` | % | 0–100 | 10 | 50 | — |

A loss of 100 % means the check failed: the sensor goes `down` with "Host unreachable" and no rows are written.

### `snmp_system`
Config: `{}` (none).

Channels (primary: `uptime_s`):

| key | unit | meaning | thresholds |
|---|---|---|---|
| `uptime_s` | s | `sysUpTime` / 100 | none |

On success, `status_message` = `sysName — sysDescr` (the first 200 characters).

### `snmp_cpu`
Config: `{}`.

Channels (primary: `cpu_load_pct`):

| key | unit | meaning | warning_max | down_max |
|---|---|---|---|---|
| `cpu_load_pct` | % | average of all `hrProcessorLoad` rows (1.3.6.1.2.1.25.3.3.1.2) | 80 | 95 |

If the walk returns no rows, the check failed with "HOST-RESOURCES-MIB hrProcessorLoad not supported".

### `snmp_memory`
Config:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `storage_index` | int \| null | null | null = the first `hrStorageTable` row whose `hrStorageType` = hrStorageRam (1.3.6.1.2.1.25.2.1.2) |
| `storage_descr` | str | "" | Informational, filled by the backend |

Channels (primary: `mem_used_pct`):

| key | unit | meaning | warning_max | down_max |
|---|---|---|---|---|
| `mem_used_pct` | % | used / size × 100 | 85 | 95 |
| `mem_used_bytes` | B | hrStorageUsed × hrStorageAllocationUnits | — | — |
| `mem_total_bytes` | B | hrStorageSize × hrStorageAllocationUnits | — | — |

### `snmp_interface`
Config:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `if_index` | int | **required** | |
| `if_name` | str | "" | The interface's name (ifName, else ifDescr) when it was added; **[1.10 fix]** the sensor follows its port by it (below) |
| `speed_bps_override` | int \| null | null | When null, uses ifHighSpeed × 10⁶, else ifSpeed |

Channels (primary: `in_bps`):

| key | unit | meaning | warning_max | down_max |
|---|---|---|---|---|
| `in_bps` | bit/s | Δ ifHCInOctets × 8 / Δt | — | — |
| `out_bps` | bit/s | Δ ifHCOutOctets × 8 / Δt | — | — |
| `in_util_pct` | % | in_bps / speed × 100 (omitted when the speed is unknown or 0) | — | — |
| `out_util_pct` | % | out_bps / speed × 100 | — | — |
| `oper_status` | code | IF-MIB ifOperStatus: 1 = up, 2 = down, 3 = testing, … 7 = lowerLayerDown | — | **1** (anything other than up → down) |
| `in_errors_ps` | /s | Δ ifInErrors / Δt | — | — |
| `out_errors_ps` | /s | Δ ifOutErrors / Δt | — | — |

Counter handling:

- The previous counters and their timestamp are kept in `sensors.state`:
  `{"t": epoch_float, "in_octets": int, "out_octets": int, "in_errors": int, "out_errors": int, "hc": bool,
  "counter_bits": 64 | 32}` (**[1.10 fix]** `counter_bits`: the octet-counter width in use, 64 = ifHC*; a state
  written before 1.10 has no `counter_bits` and is read as before, from `hc`).
- The first poll after creation or a restart with an empty state stores the counters and writes only
  `oper_status`.
- When a 32-bit counter wraps (Δ < 0 with `hc` false), the delta becomes Δ + 2³². A negative Δ on 64-bit
  counters is treated as a counter reset: skip that rate and store the new baseline.
- If the device has no ifHC* (SNMP v1 or an old agent), the check falls back to ifInOctets/ifOutOctets
  (`hc: false`).
- **[1.10 fix] A failed ifHC* request is a failed poll, not a switch to 32-bit.** The ifXTable GET is retried
  once; when it still fails (timeout, error status) and the stored state has `hc: true`, the poll fails with
  `SNMP: 64-bit counters (ifHC*) not answered: …` and the state (the 64-bit baseline) is kept, so the next
  answered poll reports the rate over the whole gap. Only a sensor that has never had 64-bit counters (no
  state, or `hc: false`) falls back to ifInOctets/ifOutOctets when the request fails; a device that answers
  the request without ifHC* values still falls back as before.
- **[1.10 fix] Genuine 32-bit counters on a fast port.** With `hc: false` (SNMP v1, or an agent without
  ifHC*), when the line rate (`speed_bps_override`, else ifHighSpeed × 10⁶, else ifSpeed) / 8 × Δt exceeds
  2³² octets, a counter may have wrapped more than once between the two polls and the delta cannot tell how
  often. The poll then writes no `in_bps` / `out_bps` / `in_util_pct` / `out_util_pct` (they stay empty,
  no wrong number), keeps `oper_status` and the error rates, moves the baseline on, and stays `ok` with the
  status message `32-bit counters wrap faster than the poll interval at this speed, so no traffic rate is
  shown; use SNMP v2c/v3 (64-bit counters) or a shorter interval`. The bound is the line rate, not the
  measured traffic: 10 Gbit/s (or v1's capped ifSpeed 4294967295) wraps in ~3.4 s, 1 Gbit/s in ~34 s,
  100 Mbit/s in ~344 s. Below the bound, or with no known speed, nothing changes (one wrap is corrected as
  above). No setting: the bound follows from the counter width.

**[1.10 fix] The sensor follows its port by name** (a device renumbers its interfaces when a stack member or
module is added, after a reboot or a stack re-election). Each poll also reads ifName and ifDescr at
`if_index` (in the GETs it already sends). When `if_name` is set and the interface there carries neither as
its name (or the ifIndex is no longer answered), the check walks ifName and ifDescr once: when exactly one
interface answers `if_name` (by ifName; when no ifName matches, by ifDescr), the sensor is **re-pointed**:
`config.if_index` becomes that ifIndex (our database only; the device is only read), the poll reads that
interface, the counters start a new baseline (no rate that poll, no spike), the status message says
"Interface {if_name} renumbered by the device: now ifIndex {n}", no port-flap input is taken from that poll,
and the sensor id, history and events stay. No `if_name`, a name no interface answers or several answer, or
a port answering neither ifName nor ifDescr: the stored ifIndex is read as before; the miss is remembered in
`sensors.state.if_name_miss` (`"<ifIndex>|<name there>"`), so the walk repeats only when the answer at that
ifIndex changes. SNMP v1: matched by ifDescr; an ifIndex the v1 agent no longer answers fails as before.
The interface pickers mark a port as monitored by the same rule (api.md `existing_sensor_id`).
**[1.11]** A sensor of a template link (`link_id` set, `item_key` `["snmp_interface",N]`) takes the item key of
the new ifIndex in the same transaction as its new `config.if_index`. When another sensor of the link already
holds that item key and moves too (two ports swapped, or a cycle), the whole chain of moves is re-pointed in that
transaction (`services.if_repoint`, through temporary item keys `["snmp_interface_moving",<sensor id>]`; the
other rows locked NOWAIT, a row busy elsewhere refuses for this poll). When the holder does not move (its port
is still at its ifIndex, or its name is answered nowhere), the re-point is refused: `if_index` and `item_key` stay, nothing
of that poll is stored, the counter baseline is kept, the status is `unknown` with the message "Interface
{if_name} is now ifIndex {n} on the device, but another sensor of the template link holds that ifIndex: this
sensor stays on ifIndex {m} (...)" and `sensors.state.if_repoint_blocked` = n; every poll tries again (no
`if_name_miss`). Interface discovery's `moved` (§ discovered objects, kind `snmp_interfaces`) uses the same
rule (`services.if_identity`); it moves a swap in one sync, and a sensor the poller already re-pointed only
has its object take the new key (not `moved`, counters kept). keep_days removal of a gone interface object
never deletes a sensor no longer at that object's ifIndex.
**[1.11 x 1.10 fix] Device-level re-point** (`services.if_repoint`, no discovery rule needed): the port
inventory run (from its ifName / ifDescr walk; not when the ifXTable read failed) and template apply (from its
interface walk, before the new sensors are linked) re-point every interface sensor of the device to the port it
follows by the rule above, all at once: swaps and cycles of linked sensors move once each, the unique
(link_id, item_key) index stays authoritative (a sensor whose new key is held by a sensor that stays does not
move). A moved sensor keeps its id, channels and history; its counter baseline and the re-point markers are
dropped from `state` and `state.if_moved` = the new ifIndex marks its next poll (a new baseline, no
oper-status transition from the other port's last value). Idempotent.

### `http`
Config:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `url` | str | **required** | `http(s)://...`. The literal `{host}` is replaced with the device host. |
| `method` | `"GET"` \| `"HEAD"` | `"GET"` | |
| `timeout_s` | int | 10 | 1–60 |
| `expected_status` | int[] \| null | null | null = any 2xx/3xx is OK |
| `keyword` | str \| null | null | |
| `keyword_must_exist` | bool | true | false = the keyword must NOT appear |
| `verify_tls` | bool | true | |
| `follow_redirects` | bool | true | |
| `headers` | object | {} | |

Channels (primary: `response_time_ms`):

| key | unit | meaning | warning | down |
|---|---|---|---|---|
| `response_time_ms` | ms | time to the full response | max 1000 | max 5000 |
| `status_code` | code | HTTP status | — | — |
| `ssl_days_left` | d | days until the cert's notAfter (https only, fractional) | **min 14** | **min 3** |

Failure cases (`down`): a connection or TLS error, a status that is not expected, or a keyword rule violation.
A TLS verification error with `verify_tls=true` is a failure. `ssl_days_left` is still read from the peer
certificate when it is reachable.

### `tcp_port`
Config:

| Key | Type | Default | Limits |
|---|---|---|---|
| `port` | int | **required** | 1–65535 |
| `timeout_s` | int | 5 | 1–60 |

Channels (primary: `connect_time_ms`):

| key | unit | warning_max | down_max |
|---|---|---|---|
| `connect_time_ms` | ms | 500 | 2000 |

A refused connection or a timeout → `down`.

### `dns`
Config:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `query_name` | str | **required** | |
| `record_type` | `"A"` \| `"AAAA"` \| `"CNAME"` \| `"MX"` \| `"NS"` \| `"TXT"` \| `"PTR"` | `"A"` | |
| `server` | str \| null | null | null = use **the device host** as the DNS server |
| `port` | int | 53 | |
| `timeout_s` | int | 5 | 1–30 |
| `expected` | str \| null | null | When set, at least one answer's text (rdata `to_text()`, trailing dot stripped, case-insensitive) must equal it |

Channels (primary: `resolve_time_ms`):

| key | unit | warning_max | down_max |
|---|---|---|---|
| `resolve_time_ms` | ms | 200 | 1000 |

These results → `down`: NXDOMAIN, no answer, a timeout, or an expected-answer mismatch.

### **[2a]** New config field type `float`
`config_fields[].type` gains `float`: a JSON number (int or float, not bool). `min`/`max` still apply and may be
fractional. `ConfigField.min`/`max` become `float | None` in code. Only `snmp_custom.multiplier` uses it.

### **[2a]** `snmp_custom`
One SNMP GET of a single OID, interpreted as a gauge, a counter rate, or a string match. `requires_snmp: true`.

Config:

| Key | Type | Default | Meaning / limits |
|---|---|---|---|
| `oid` | str | **required** | Numeric dotted OID, regex `^\.?[0-2](\.\d+){1,127}$`. A leading dot is stripped on save. MIB names are **not** accepted. |
| `value_type` | `"gauge"` \| `"counter"` \| `"string"` | `"gauge"` | See below |
| `unit` | str | `""` | 0–16 characters. Copied to `sensor_channels.unit` of channel `value`. |
| `multiplier` | float | `1.0` | Range `-1e12`…`1e12`, not 0. Applied to the raw value (gauge) or to the per-second rate (counter). E.g. `8` for octets → bit/s, `0.1` for tenths of a degree. |
| `label` | str | `""` | 0–64 characters. When non-empty, the success `status_message` is `"<label>: <value text>"`. |
| `percent_of_oid` | str_nullable | null | Gauge only (422 otherwise). When set, both OIDs are fetched in **one** GET and `value = raw / divisor × 100` (multiplier ignored). |
| `expected` | str_nullable | null | String only (ignored otherwise). |
| `match` | `"equals"` \| `"contains"` | `"equals"` | String only. Case-sensitive, on the decoded, trimmed text. |

Channels (primary: `value`):

| key | unit | thresholds |
|---|---|---|
| `value` | `config.unit` | none by default (the user or a template sets them) |

Evaluation:

- **Missing OID** (`noSuchObject`, `noSuchInstance`, `endOfMibView`, or v1 `noSuchName`) → check failed,
  message `OID not found: <oid>`.
- **`gauge`**: an integer value is used as is. An OctetString is decoded (UTF-8, errors replaced, NULs and
  whitespace stripped) and parsed with `^[-+]?\d+(\.\d+)?` (e.g. UCD `laLoad` = `"0.15"`). Not numeric → check
  failed, `Value is not numeric: '<first 40 chars>'`. Then `value = raw × multiplier`, rounded to 6 decimals.
  - With `percent_of_oid`: if `raw < 0` or `divisor <= 0` (e.g. Printer-MIB `-3` "some remaining", `-2`
    "unknown"), the check is **ok**, the channel has **no value** (`unknown`) and the message is
    `"<label or oid>: level not reported (raw=<raw>)"`. The sensor is then `up` (worst-of ignores `unknown`).
- **`counter`**: per-second rate like `snmp_interface`. State in `sensors.state`:
  `{"t": epoch_float, "v": int, "bits": 32 | 64}`. The first poll stores the baseline and writes no value.
  `bits` comes from the ASN.1 type of the response: `Counter32` → 32; `Counter64` → 64; any other integer type
  → 64. Δ < 0 with `bits = 32` → Δ + 2³²; Δ < 0 with `bits = 64` → reset (skip, new baseline). A change of
  `bits` between polls → new baseline. `value = Δ / Δt × multiplier`, rounded to 3 decimals. A non-integer
  response → check failed, `Value is not a counter`.
- **`string`**: the decoded text (integers are rendered with `str()`). With `expected = null` the check is ok
  and `value = 1`. With `expected` set: a match (`equals` / `contains`) → ok, `value = 1`; no match → check
  failed (`down`), message `"<label or oid>: '<got, first 80 chars>' does not match '<expected>'"`.
  On success, `status_message` = `"<label>: <text>"` (or just the text when `label` is empty), 200 chars max.
- A PATCH that changes `oid`, `value_type` or `percent_of_oid` resets `sensors.state` to `{}`.
- Backend note: `snmp_client` gains `snmp_get_typed(host, creds, oids) -> {oid: (value, asn1_type_name)}`
  (type names as pysnmp class names: `Counter32`, `Counter64`, `Gauge32`, `Integer32`, `Integer`,
  `OctetString`, `TimeTicks`, ...), used by `snmp_custom`.

### **[2a]** `snmp_disk`
HOST-RESOURCES-MIB `hrStorageTable` usage of one storage entry, selected **by description** on every poll
(indexes are not stable across reboots on some agents). `requires_snmp: true`.

Decision: a dedicated type rather than `snmp_custom`, because usage needs three columns of one row
(size, used, allocation units) and the row has to be found by description.

Config:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `storage_descr` | str | **required** | 1–255 characters. Matched against `hrStorageDescr` (1.3.6.1.2.1.25.2.3.1.3): first an **exact** match; only when `storage_descr` is a Windows drive (`^[A-Za-z]:\\?$`, e.g. `C:\`) and there is no exact match, the first row whose description **starts with** it (Windows reports `C:\ Label:...  Serial Number ...`). No other prefix matching, so `/` never matches `/boot`. Rows of type RAM / virtual memory are never matched. |
| `storage_index` | int_nullable | null | Informational. The backend writes the matched index through `config_update`. |

Channels (primary: `disk_used_pct`):

| key | unit | meaning | warning_max | down_max |
|---|---|---|---|---|
| `disk_used_pct` | % | used / size × 100 (2 decimals) | 85 | 95 |
| `disk_used_bytes` | B | hrStorageUsed × hrStorageAllocationUnits | — | — |
| `disk_free_bytes` | B | (size − used) × units | — | — |
| `disk_total_bytes` | B | hrStorageSize × hrStorageAllocationUnits | — | — |

- Each run walks `hrStorageDescr` (cap 500 rows) and `hrStorageType`, then GETs
  `hrStorageAllocationUnits` (.4), `hrStorageSize` (.5) and `hrStorageUsed` (.6) for the matched index.
- No match → check failed, `Storage '<storage_descr>' not found`. Size 0 → check failed, `Storage '<descr>' reports size 0`.
- Excluded types: hrStorageRam `1.3.6.1.2.1.25.2.1.2`, hrStorageVirtualMemory `1.3.6.1.2.1.25.2.1.3`.
- Default name: `Disk <storage_descr>` (e.g. `Disk /`).
- Negative `Integer32` values (agents that overflow on big disks) are converted with `+ 2³²`.

## Status rollup (computed on read; not stored)

- **Device status:**
  - if `devices.enabled = false` → `paused`;
  - else if it has no sensors → `unknown`;
  - else if all sensors are `paused` → `paused`;
  - else the highest-severity status among its non-paused sensors.
  - **[1.3]** each sensor contributes its status through its `impact` first ([§ 1.3 Sensor impact](#13-sensor-impact)).
- **Group status:** the highest-severity status over its direct devices and its child groups, with paused
  members excluded. A group with no members, or only paused members → `unknown` or `paused` respectively.
  A child group that has no members at all (no devices anywhere below it) is not counted as a member, so an
  empty sub-group does not turn its parent `unknown`.
- `status_counts` (in the API) for a device or group counts the **sensors** beneath it, recursively, by status.

---

# **[2a]** Phase 2a additions

## Discovery tables

### `discovery_profiles`
A saved scan definition. It can run on demand or on a simple schedule.

| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| name | varchar(128) | NOT NULL, unique index on `lower(name)` |
| targets | text[] | NOT NULL, 1–64 entries (syntax in [§ Scan targets](#scan-targets)) |
| group_id | integer | NOT NULL, FK `groups.id` **ON DELETE CASCADE**. Supplies the effective SNMP credentials and is the default import group. |
| options | jsonb | NOT NULL. [Scan options](#scan-options), **including secrets** (plaintext, like device credentials). |
| schedule_enabled | boolean | NOT NULL DEFAULT false |
| schedule_every_hours | integer | NOT NULL DEFAULT 24, CHECK `1 <= schedule_every_hours <= 720`. The UI offers Daily (24), Weekly (168) and "every N hours". |
| notify_new_hosts | boolean | NOT NULL DEFAULT false |
| notify_channel_ids | integer[] | NOT NULL DEFAULT '{}'. Ids of `notification_channels`. The API validates that they exist. Ids deleted later are ignored at send time. |
| last_run_at | timestamptz | NULL. Start of the last scan of this profile (manual or scheduled). |
| next_run_at | timestamptz | NULL. NULL when `schedule_enabled = false`. |
| last_scan_id | integer | NULL (no FK; the scan may have been pruned) |
| created_at, updated_at | timestamptz | |

Scheduling:

- When `schedule_enabled` turns true, or `schedule_every_hours` changes while enabled:
  `next_run_at = now() + 1 minute`.
- A background loop (`netmon.discovery.scheduler`) wakes every 30 s. For each enabled profile with
  `next_run_at <= now()` it starts a scan (`trigger = scheduled`) and sets
  `next_run_at = now() + schedule_every_hours`. If another scan is running, it does **not** start; it sets
  `next_run_at = now() + 10 minutes` and logs at info.
- Any scan of the profile sets `last_run_at` and `last_scan_id` when it starts.
- **Baseline rule:** a scheduled scan whose profile had `last_run_at IS NULL` before it started sends no
  new-host notification (otherwise the first run reports every host as new).

### `discovery_scans`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| profile_id | integer | NULL, FK `discovery_profiles.id` ON DELETE SET NULL |
| profile_name | varchar(128) | NULL. Snapshot. |
| trigger | text | NOT NULL CHECK in scan_trigger |
| status | text | NOT NULL CHECK in scan_status |
| group_id | integer | NULL, FK `groups.id` ON DELETE SET NULL |
| targets | text[] | NOT NULL |
| options | jsonb | NOT NULL. The options used, **with secrets removed** (`extra_communities` → `[]`, v3 keys → null, each `extra_v3` entry keeps `v3_auth_key_set` / `v3_priv_key_set` so the API can report them), plus `extra_communities_count`, `extra_v3_count`. |
| credentials | jsonb | NOT NULL DEFAULT '[]'. **Internal, never returned by the API.** The ordered list of full SNMP credential objects tried (index 0 = the group's effective credentials, with the `snmp_port` override applied). Used by import. |
| total_hosts | integer | NOT NULL |
| scanned_hosts | integer | NOT NULL DEFAULT 0 |
| found_hosts | integer | NOT NULL DEFAULT 0 |
| new_hosts | integer | NOT NULL DEFAULT 0 |
| error | text | NULL (set when `failed`) |
| created_by | integer | NULL, FK `users.id` ON DELETE SET NULL (NULL for scheduled scans) |
| started_at | timestamptz | NOT NULL DEFAULT now() |
| finished_at | timestamptz | NULL |

- Index: `(started_at DESC)`. A partial unique index `ux_discovery_scans_running ON discovery_scans ((true)) WHERE status = 'running'`
  enforces **at most one running scan**.
- **Restart:** at startup (after migrations) every `running` scan becomes `failed` with
  `error = 'Interrupted by restart'` and `finished_at = now()`.
- **Retention:** when a scan finishes, delete all scans except the newest **20** by `id` (the running scan is
  never deleted). Results cascade.
- `scanned_hosts` counts hosts whose probing finished (found or not). It is flushed to the DB at most once per
  second and on finish.

### `discovery_results`
One row per **found** host (a host is found when ping answered, SNMP answered, or at least one TCP port was open).

| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| scan_id | integer | NOT NULL, FK `discovery_scans.id` ON DELETE CASCADE |
| ip | inet | NOT NULL. UNIQUE `(scan_id, ip)`. |
| hostname | varchar(255) | NULL. Reverse DNS (PTR, trailing dot stripped), or the target name when the target was a hostname. When a hostname target resolves to an address another target already found, the first row written wins (UNIQUE `(scan_id, ip)`), so `hostname` may be the PTR name. |
| mac | varchar(17) | NULL. Best effort, lower-case `aa:bb:cc:dd:ee:ff` (see architecture). |
| ping_ok | boolean | NOT NULL |
| ping_rtt_ms | double precision | NULL |
| snmp_ok | boolean | NOT NULL |
| snmp_version | text | NULL CHECK in snmp_version |
| snmp_credential_index | integer | NULL. Index into `discovery_scans.credentials`. **Internal.** |
| sys_name | varchar(255) | NULL |
| sys_descr | text | NULL (first 1000 characters) |
| sys_object_id | varchar(255) | NULL |
| open_ports | integer[] | NOT NULL DEFAULT '{}' (sorted ascending) |
| device_class | text | NOT NULL CHECK in device_class |
| vendor | varchar(32) | NULL. A vendor slug from the [vendor table](#vendor-table). |
| suggested_template | varchar(32) | NOT NULL. A template id. |
| is_new | boolean | NOT NULL. See [new hosts](#new-hosts). |
| imported_device_id | integer | NULL, FK `devices.id` ON DELETE SET NULL. Set by import. |
| created_at | timestamptz | NOT NULL DEFAULT now() |

`existing_device_id` is **not stored**. The API computes it on read (and when the WS `discovery.result` is
sent): the smallest `devices.id` with `host = host(ip)` or (hostname not null and `lower(host) = lower(hostname)`).

### `discovery_known_hosts`
Every IP any finished (completed or cancelled) scan has found. Used to decide "new".

| Column | Type | Constraints |
|---|---|---|
| ip | inet | PK |
| first_seen_at | timestamptz | NOT NULL DEFAULT now() |
| last_seen_at | timestamptz | NOT NULL DEFAULT now() |
| last_scan_id | integer | NULL (no FK) |

#### New hosts
At the time a result row is written, `is_new = (ip NOT IN discovery_known_hosts) AND (no existing device matches)`.
When the scan finishes (completed or cancelled), all its result IPs are upserted into `discovery_known_hosts`.
`discovery_scans.new_hosts` = count of `is_new` rows. Known hosts are never pruned (one row per IP).

## Scan targets
Each entry of `targets` is one of:

| Form | Example | Rules |
|---|---|---|
| IPv4 CIDR | `192.168.1.0/24` | Prefix `/8`–`/32`. Host bits set are normalised (`192.168.1.5/24` → `192.168.1.0/24`). For prefixes ≤ /30 the network and broadcast addresses are excluded. |
| IPv4 range, short | `192.168.1.10-50` | Last octet range, start ≤ end ≤ 255 |
| IPv4 range, full | `192.168.1.10-192.168.2.20` | start ≤ end |
| Single IPv4 / IPv6 | `10.0.0.1`, `fd00::1` | IPv6 only as single addresses (no IPv6 CIDR/range) |
| Hostname | `nas.lan` | RFC 1123, ≤ 253 chars. Resolved at scan time (first A, else AAAA). Not resolvable → not found (counts as scanned). |

- Rejected addresses (whole request → `422 validation_error`, loc `["body","targets",i]`): multicast
  (`224.0.0.0/4`, `ff00::/8`), `0.0.0.0/8`, `240.0.0.0/4` (includes `255.255.255.255`), unspecified `::`,
  IPv6 with a **scope id** (`fe80::1%eth0`), and **IPv4-mapped IPv6** (`::ffff:0:0/96`, e.g.
  `::ffff:10.0.0.1` — give the IPv4 address instead). Loopback **is allowed** (QA simulators use `127.0.0.x`).
- A hostname target whose resolved address falls in any rejected class above (including a scope id or an
  IPv4-mapped address) is treated as not resolvable: not found, counts as scanned.
- Duplicates across entries are removed. **Total after expansion ≤ 4096**, else `422 too_many_hosts`
  (details `[{"count": 65534, "max": 4096}]`). A `/20` (4094 hosts) fits.
- Hosts are scanned in ascending address order (hostnames last, in given order).

## Scan options
Stored in `discovery_profiles.options`, sent in scan requests. Every key is optional on input; omitted keys
take the defaults. Unknown keys → 422.

| Key | Type | Default | Meaning / limits |
|---|---|---|---|
| `ping` | bool | true | ICMP echo, 1 packet |
| `ping_timeout_ms` | int | 1000 | 100–5000 |
| `snmp` | bool | true | SNMP probe |
| `snmp_port` | int \| null | null | 1–65535. null = the port of the group's effective credentials. When set, **every** credential tried uses this port (QA uses 1161). |
| `snmp_timeout_s` | int | 1 | 1–10, per credential attempt (retries = 0 during discovery) |
| `extra_communities` | str[] | [] | **Secret.** 0–5 entries, 1–64 chars each. Tried as `v2c` after the group credentials. |
| `extra_v3` | object[] | [] | **Secret keys.** 0–3 entries: `{v3_username, v3_security_level, v3_auth_protocol, v3_auth_key, v3_priv_protocol, v3_priv_key}` with the same rules as SNMP credentials. |
| `tcp` | bool | true | TCP connect probe |
| `tcp_ports` | int[] | `[22, 23, 53, 80, 443, 445, 631, 3389, 8080, 8443, 9100]` | 1–32 distinct ports, 1–65535 |
| `tcp_timeout_ms` | int | 1000 | 100–5000 |
| `dns` | bool | true | Reverse DNS for found hosts |

At least one of `ping`, `snmp`, `tcp` must be true (422 otherwise).

**Credential order** (stops at the first that answers): 1) the target group's effective credentials (device →
group chain → built-in default, see SNMP credentials), 2) each `extra_communities` entry as v2c, 3) each
`extra_v3` entry. All use `snmp_port` when set, `timeout_s = snmp_timeout_s`, `retries = 0`. Max 9 attempts per host, all within the **25 s SNMP budget** per host (attempts not started
within the budget are skipped). Ping and TCP results are kept regardless ([architecture.md § 9.2](architecture.md#92-scan-execution)).

## Classification
Inputs per host: `sys_object_id`, `sys_descr`, `sys_name`, open ports, and up to three **subtree probes**.
After a successful SNMP GET of `sysDescr.0` (1.3.6.1.2.1.1.1.0), `sysObjectID.0` (1.3.6.1.2.1.1.2.0) and
`sysName.0` (1.3.6.1.2.1.1.5.0), the scanner sends **one GETNEXT** with these varbinds and records which ones
return an OID that is still inside the requested subtree:

| Probe | OID | Means |
|---|---|---|
| `unifi_vap` | `1.3.6.1.4.1.41112.1.6` | UBNT-UniFi-MIB `unifiApSystem`/VAP table present → UniFi AP |
| `printer_mib` | `1.3.6.1.2.1.43` | Printer-MIB present → printer |
| `synology` | `1.3.6.1.4.1.6574` | SYNOLOGY-SYSTEM-MIB present → Synology NAS |
| `qnap` | `1.3.6.1.4.1.24681` | QNAP NAS-MIB present → QNAP NAS |

For FreeBSD agents (sysObjectID `1.3.6.1.4.1.8072.3.2.8`, or sysDescr starting with `FreeBSD`) the scanner
also walks `ifDescr` (1.3.6.1.2.1.2.2.1.2, max 200 rows) and sets `pf = true` when a row equals `pflog0`.

`enterprise` = the arc right after `1.3.6.1.4.1.` in `sys_object_id`. Regexes are case-insensitive.
**Rules are evaluated in order; the first match sets class and vendor.** Inside the table, `\|` is a regex `|` escaped for
Markdown. Vendor slugs outside the vendor table that rules can produce: `opnsense`, `pfsense`, `freebsd`, `linux`, `apple`.

| # | Condition | device_class | vendor |
|---|---|---|---|
| 1 | `/opnsense/` in sysDescr or sysName, or (sysDescr starts with `FreeBSD` and matches `/stable\/\d{2}\.\d/`) | router | opnsense |
| 2 | `/pfsense/` in sysDescr or sysName, or enterprise = 12325 | router | pfsense |
| 3 | probe `unifi_vap`, or sysDescr `/\b(UAP\|U6\|U7\|UAL\|UAE)[-\w]*/` (case-sensitive) or `/unifi.*(ap\b\|access point)/` | access_point | ubiquiti |
| 4 | enterprise 41112 or sysDescr `/\bUSW\|\bUS-\d\|unifi.*switch/` → if sysDescr `/\bUSW\|\bUS-\d\|switch/`: switch; elif `/EdgeOS\|EdgeRouter\|UDM\|UXG\|USG\|UniFiOS/`: router; else unknown | (as stated) | ubiquiti |
| 5 | probe `printer_mib`, or enterprise ∈ {2435, 1602, 1248, 253, 367, 1347, 641}, or sys_object_id starts with `1.3.6.1.4.1.11.2.3.9.` | printer | from vendor table (HP → hp) |
| 6 | probe `synology` or enterprise 6574 or sysDescr `/synology\|diskstation/` | nas | synology |
| 7 | probe `qnap` or enterprise 24681 | nas | qnap |
| 8 | enterprise 311 (Microsoft) | sysDescr `/server/` → server, else workstation | microsoft |
| 9 | FreeBSD with `pf = true` | router | freebsd |
| 10 | enterprise in the vendor table with a plain (not parenthesised) default class | sysDescr `/switch\|catalyst\|procurve\|nexus\|jetstream\|\bCRS\d\|\bEX\d{4}\|\bC(2\|3\|9)\d{3}\|\b(GS\|SG\|XS)\d{3}/` → switch; `/\b(access point\|aironet)\b\|\bAP\d/` → access_point; else the vendor's default class | from table |
| 11 | sys_object_id starts with `1.3.6.1.4.1.8072.3.2.` (net-snmp): `.10` → server/linux, `.8` → server/freebsd, `.13` → workstation/microsoft, `.16` → workstation/apple, other → server/null | (as stated) | (as stated) |
| 12 | any other SNMP answer: sysDescr `/switch/` → switch, `/router\|routeros\|gateway/` → router, `/printer\|jetdirect/` → printer, `/linux\|unix\|bsd/` → server, `/windows/` → workstation; else unknown | (as stated) | vendor table by enterprise, else null |
| 13 | no SNMP, ports: 9100 or 631 open → printer | printer | null |
| 14 | no SNMP: 3389 open → workstation (server if 53 also open) | workstation/server | null |
| 15 | no SNMP: 53 open and (80 or 443 open) → router | router | null |
| 16 | no SNMP: 22 open → server | server | null |
| 17 | no SNMP: 445 open → workstation | workstation | null |
| 18 | otherwise | unknown | null |

The port rules (13–18) are heuristics; the UI lets the user pick any template before import.

### Vendor table
`enterprise` → vendor slug. Confidence: **high** = verified from IANA assignments / common agent output as far
as the architect knows; **medium** = believed correct, verify with a real device if it matters.

| Enterprise | Vendor slug | Default class (rule 10) | Confidence | Notes |
|---|---|---|---|---|
| 9 | cisco | router | high | |
| 11 | hp | switch | high | HP/HPE incl. ProCurve (`.11.2.3.7.*`) and JetDirect printers (`.11.2.3.9.*`, rule 5) |
| 171 | d-link | switch | high | |
| 253 | xerox | (printer) | high | |
| 311 | microsoft | (rule 8) | high | |
| 318 | apc | unknown | high | UPS / PDU |
| 367 | ricoh | (printer) | high | |
| 641 | lexmark | (printer) | high | |
| 674 | dell | server | high | Dell servers/switches |
| 890 | zyxel | switch | high | |
| 1248 | epson | (printer) | high | |
| 1347 | kyocera | (printer) | medium | |
| 1602 | canon | (printer) | high | |
| 2011 | huawei | router | high | |
| 2435 | brother | (printer) | high | |
| 2636 | juniper | router | high | |
| 4413 | broadcom | switch | high | FASTPATH-based switches (some Netgear, Ubiquiti EdgeSwitch) |
| 4526 | netgear | switch | high | |
| 6574 | synology | (nas) | high | |
| 8072 | (net-snmp) | (rule 11) | high | Generic agent; vendor comes from sysDescr. OPNsense with os-net-snmp and UniFi APs often report `1.3.6.1.4.1.8072.3.2.10`/`.8`. |
| 11863 | tp-link | switch | high | Managed TP-Link only; Easy Smart switches have no SNMP |
| 12325 | pfsense | (rule 2) | high | Actually Fraunhofer FOKUS "begemot" — `bsnmpd`, used by pfSense and FreeBSD's base `bsnmpd`. Treated as pfSense when sysDescr does not say otherwise. |
| 12356 | fortinet | router | high | |
| 14823 | aruba | access_point | high | Aruba Networks (pre-HPE) |
| 14988 | mikrotik | router | high | |
| 24681 | qnap | (nas) | high | |
| 25461 | paloalto | router | high | |
| 41112 | ubiquiti | (rules 3–4) | high | |

net-snmp agent sub-OIDs under `1.3.6.1.4.1.8072.3.2.`: `8` = FreeBSD, `10` = Linux, `13` = Windows (win32),
`16` = macOS (confidence: high for 8/10, medium for 13/16).

**OPNsense detection** (the owner's firewall runs `os-net-snmp`, i.e. net-snmp): it reports
`sysObjectID = 1.3.6.1.4.1.8072.3.2.8` and `sysDescr` like
`FreeBSD OPNsense.localdomain 14.1-RELEASE-p5 FreeBSD 14.1-RELEASE-p5 stable/24.7-n267... amd64`. Rule 1 catches
it by the word `OPNsense` (usually the default hostname) or by the `stable/NN.N` build tag. If the host was
renamed and the tag is absent, rule 9 (`pflog0` interface) still classifies it as `router` / `freebsd`, and the
suggested template is still `opnsense`.

**UniFi AP detection** (controller-managed APs with SNMP enabled in the UniFi Network application): rule 3, by
the `unifi_vap` subtree probe (most reliable; works even when sysObjectID is the net-snmp Linux OID) **or** by
sysDescr/model patterns (`UAP-AC-Pro`, `U6-Lite`, `U7-Pro`, ...) **or** enterprise 41112 + AP pattern.

## Device templates (built-in, code)
Templates live in `netmon/templates/builtin.py` as data and are read-only. The API shape is in
[api.md § Device templates](api.md#device-templates-2a). Each template has:

- `id` (slug), `name` / `description` (`{"en": ..., "he": ...}`), `requires_snmp`, `priority` (int, higher wins
  for suggestions), `match` (list of rules), `entries` (what to create).
- **Match rule:** `{"device_classes": [..] | null, "vendors": [..] | null, "requires_snmp": bool, "any_open_ports": [..] | null}`.
  A rule matches a discovery result when every non-null field matches (`requires_snmp: true` needs
  `snmp_ok`; `vendors` matches `vendor`; `any_open_ports` needs at least one of them open). A template matches
  when any of its rules matches. **Suggested template** = the matching template with the highest priority.
  `generic_ping` matches everything, so a suggestion always exists.

### Entry kinds
| kind | Fields | Behaviour at apply time |
|---|---|---|
| `sensor` | `type`, `name` (en/he), `config`, `channels` (threshold overrides, as in POST /api/sensors), `interval_s` (int \| null = default), `probe` (bool) | Creates one sensor. With `probe: true`, the backend first runs the check once (exactly like `POST /api/sensors/test`) and creates the sensor only if the result has `ok: true`. |
| `snmp_interfaces` | `oper_up_only` (bool), `exclude_if_types` (int[]), `include_name_regex` (str \| null), `exclude_name_regex` (str \| null), `max` (int), `channels` | Enumerates interfaces like `GET /api/devices/{id}/snmp/interfaces`. Keeps interfaces with `oper_status = up` (if `oper_up_only`), `type` not in `exclude_if_types`, name (ifName, else ifDescr) matching include and not matching exclude (Python `re.search`, case-insensitive). Sorted by `if_index`; the first `max` are created as `snmp_interface` with `{"if_index", "if_name"}` and name = if_name. |
| `snmp_table` | `walk_oid`, `label_oid` (\| null), `label2_oid` (\| null), `percent_of_column` (\| null), `name` (en/he, with `{label}` and `{index}` placeholders), `config` (snmp_custom config without `oid`/`percent_of_oid`/`label`), `channels`, `max` | Walks `walk_oid`. For each row suffix `S` (sorted, first `max`): creates an `snmp_custom` sensor with `oid = walk_oid + "." + S`, `percent_of_oid = percent_of_column + "." + S` (when set), `label` = text of `label_oid.S` (+ `" (" + label2_oid.S + ")"` when label2 is set and non-empty), falling back to `S`. **Unique labels (2b-2, owner's IRF test):** when several selected rows share a label, and `label_oid` is ENTITY-MIB `entPhysicalName`, each gets `" · " + unit`, where unit is the chassis (`entPhysicalClass` 3) it sits in via `entPhysicalContainedIn`: the chassis name when all chassis names differ, else `Unit n` / `יחידה n` (chassis in index order); only when the device has more than one chassis. Labels still shared then get `" #n"`. Re-applying renames an existing sensor (same identity) whose name is still the old ambiguous one; a name the user changed is kept (skip reason `exists`, message `Renamed`). Name = `name` with `{label}`/`{index}` substituted, cut to 128 chars. |

### Idempotency ("apply" adds only what is missing)
A template entry is skipped with reason `exists` when the device already has a sensor with the same identity:

| type | identity |
|---|---|
| `ping`, `snmp_system`, `snmp_cpu`, `snmp_memory` | the type |
| `snmp_interface` | `config.if_index` |
| `snmp_disk` | `config.storage_descr` |
| `snmp_custom` | **[2b-1]** `(type, config.oid, config.percent_of_oid)` (leading dots stripped; a missing/empty `percent_of_oid` is null). Phase 2a was `config.oid` alone; existing sensors without `percent_of_oid` keep matching. Needed because the HPE templates read the PoE consumption column both as a percentage and in W. |
| `http` | `config.url` (exact string, before `{host}` substitution) |
| `tcp_port` | `config.port` |
| `dns` | `(config.query_name, config.record_type)` |

Skip reasons (enum `skip_reason`): `exists`, `probe_failed`, `snmp_error` (an enumeration/walk failed), `max_reached`
(rows beyond `max`, reported once per entry with the count in `message`), `no_rows` (walk returned nothing).

**[1.10 fix] Table rows on a re-apply are matched by label, as the keep-in-sync does** (api.md § "[idea-S5] Keep a
device template in sync", one shared rule: `services.template_sync.follow_rows`). Before the identity check of an
`snmp_table` entry's rows, a sensor of the template (`origin = template:<id>`, `snmp_custom`, its `oid` under the
entry's `walk_oid`, the same percent column) whose stored `config.label` is the unique label of a row the walk
answered now is that row's sensor: when the device renumbered the row, its `oid` / `percent_of_oid` are re-pointed
there in the apply's transaction (`template_sync.repoint`: same id, name, history and channels; the counter state is
reset) and the row is `exists` with message `Followed its row`. A label shared by several rows, or a sensor without a
usable label, keeps the index identity; a re-point onto an index another sensor keeps is not done (`exists`, message
`Its row is at another index now, which another sensor keeps: not moved`). **[1.10 fix] A row that is gone:** a
sensor of the entry whose stored label is unique among the template's sensors of that table and is no row's label
now (`TablePlan.labels_any`: every row's plain label in either language, and a label made unique from one, `" #n"` /
`" · unit"`, counts as present), while its own index is gone from the walk or holds another labelled row (not a
longer / shorter form of its label: a row replaced by another, or renamed, at the same index), is gone. It is derived from the sensor's own label, not from the keep-in-sync's
known rows, so an apply and a sync turned on afterwards find it alike. Only for a walk read in full: the value
column answered rows, was not cut at `snmp_template_table_max_rows`, and its label columns were not cut; an SNMP
error or timeout, an empty walk or a cut walk pauses and moves nothing; an entry with `rename_from` (its sensors'
labels may come from another column) never calls a row gone by label. A gone sensor is paused as the keep-in-sync
pauses one (`enabled = false`, `status = paused`, status message `No longer present on the device`,
`state.template_sync_missing` = the time, its channels' `last_value` cleared, as the sync's pause now does too: no
number that may be another row's; never deleted, measurements kept), unless it is already paused: a sensor the
user paused stays as it is (no mark). Its identity no longer holds its index: another sensor may follow its row
onto it, or a row now there gets a new sensor. Reported `exists`, message `No longer present on the device: paused`
(while it stays gone and carries the mark), audited `paused`. When the label is a row's again, the sensor follows it
and, if it carries the mark, is resumed as the sync resumes one (mark removed, `enabled = true`, status message
`Present on the device again`; `exists`, message `Present on the device again: resumed`, audited `resumed`); not
when it cannot follow the row (stuck). **Duplicates** an earlier apply created (two or more
sensors of the entry with the same such label): the oldest (lowest id, its history) is kept and followed; a newer one
is deleted (listed in `removed`, audited, its measurements deleted) only when it is exactly as the template creates
it (name in either language, config, interval, channels, impact, enabled, no overrides, never acknowledged) and no
row refers to it (a dependency, an alert rule scope, an infra binding); otherwise it is kept and reported (`exists`,
message `Duplicate of sensor #<id>, changed by a user: not removed`). The sensors to re-point, pause, resume or delete
are locked and checked again in the write transaction; moved or deleted meanwhile -> `409 conflict`, nothing written
(one a user paused or resumed meanwhile is left as it is). No migration.

Sensor names use the requesting user's language (`users.language`); scheduled contexts never apply templates.

### Built-in templates

`IF_EXCLUDE` (the default `exclude_name_regex`):
`^(lo\d*|pflog\d*|pfsync\d*|enc\d*|gif\d*|gre\d*|ovpn[cs]?\d*|wg\d+|tun\d*|tap\d*|ipfw\d*|docker\d*|veth.*|virbr.*|br-.*|dummy\d*|sit\d*|ifb\d*|imq\d*|teql\d*|ip6tnl\d*|wifi\d+|ath\d+|ra\d+|rai\d+)$`
and `exclude_if_types = [24]` (softwareLoopback).

| id | name en / he | priority | match | entries |
|---|---|---|---|---|
| `generic_ping` | Ping only / פינג בלבד | 0 | `{}` (everything) | Ping |
| `http_server` | Web server / שרת אינטרנט | 10 | no-SNMP rule: `any_open_ports [80,443,8080,8443]` | Ping; HTTP `http://{host}/` probe; HTTPS `https://{host}/` (`verify_tls: false`) probe; HTTP 8080 `http://{host}:8080/` probe; HTTPS 8443 `https://{host}:8443/` (`verify_tls: false`) probe |
| `generic_snmp` | Generic SNMP device / התקן SNMP כללי | 20 | `requires_snmp` | Ping; System; CPU Load (probe); Memory (probe); `snmp_interfaces` (up only, IF_EXCLUDE, max 32) |
| `nas_server` | Server / NAS | 40 | `requires_snmp`, classes `[server, nas, workstation]` | Ping; System; CPU Load (probe); Memory (probe); Disk `/` (`snmp_disk`, probe); Disk `/volume1` (probe; Synology/QNAP data volume); Disk `C:\` (probe; Windows); `snmp_interfaces` (up only, IF_EXCLUDE, max 8) |
| `printer` | Printer / מדפסת | 60 | `requires_snmp`, classes `[printer]` | Ping; System; `snmp_table` toner/supplies; Page counter (probe); HTTP `http://{host}/` probe |
| `unifi_ap` | UniFi access point / נקודת גישה UniFi | 80 | `requires_snmp`, classes `[access_point]`, vendors `[ubiquiti]` | Ping; System; CPU Load (probe); Memory (probe); `snmp_interfaces` uplink (`include_name_regex: ^eth0$`, up only, max 1); `snmp_table` clients per VAP |
| `opnsense` | OPNsense / pfSense firewall / חומת אש OPNsense / pfSense | 90 | `requires_snmp`, vendors `[opnsense, pfsense]`; and `requires_snmp`, classes `[router]`, vendors `[freebsd]` | Ping; System; CPU Load (probe); Memory (probe); Disk `/` (probe); `snmp_interfaces` (up only, IF_EXCLUDE, max 16); Web GUI `https://{host}/` (`verify_tls: false`, probe) |

Hebrew names for the other generic templates: `generic_snmp` = "התקן SNMP כללי", `nas_server` = "שרת / NAS".

Entry details:

- **Printer supplies** (`snmp_table`): `walk_oid` = prtMarkerSuppliesLevel `1.3.6.1.2.1.43.11.1.1.9`,
  `label_oid` = prtMarkerSuppliesDescription `1.3.6.1.2.1.43.11.1.1.6`, `percent_of_column` =
  prtMarkerSuppliesMaxCapacity `1.3.6.1.2.1.43.11.1.1.8`, name `"Supply {label}"` / `"חומר מתכלה {label}"`,
  config `{"value_type": "gauge", "unit": "%"}`, channels `[{"key":"value","warning_min":15,"down_min":5}]`, max 8.
  Row suffixes are two arcs (`hrDeviceIndex.supplyIndex`, e.g. `1.1`). Confidence: high.
- **Page counter** (`sensor`, `snmp_custom`): prtMarkerLifeCount `1.3.6.1.2.1.43.10.2.1.4.1.1`,
  `value_type: gauge`, unit `pages`, label `Pages`, interval 3600. Confidence: high.
- **UniFi clients per VAP** (`snmp_table`): `walk_oid` = unifiVapNumStations
  `1.3.6.1.4.1.41112.1.6.1.2.1.8` (confidence **high**), `label_oid` = unifiVapEssId
  `1.3.6.1.4.1.41112.1.6.1.2.1.6` (confidence **high**), `label2_oid` = unifiVapRadio
  `1.3.6.1.4.1.41112.1.6.1.2.1.9` (values like `ng` / `na`; confidence **medium**). Name `"Clients {label}"` /
  `"לקוחות {label}"`, config `{"value_type": "gauge", "unit": "clients"}`, no thresholds, max 16.
  Example result: `Clients HomeWiFi (na)`. One VAP row exists per SSID per radio.
- Template sensor names (en / he): Ping / פינג, System / מערכת, CPU Load / עומס מעבד, Memory / זיכרון,
  `Disk {descr}` / `דיסק {descr}`, HTTP / HTTP, HTTPS / HTTPS, `HTTP 8080`, `HTTPS 8443`, Web GUI / ממשק ניהול,
  Page counter / מונה דפים, interfaces = if_name.

## Phase 2a migration (`0003`)
File `backend/netmon/migrations/versions/0003_phase2a.py`, `revision = "0003"`, `down_revision = "0002"`.
Plain PostgreSQL DDL only.

1. Widen CHECK constraints (inline column checks from 0001 have the PostgreSQL default names):
   - `ALTER TABLE sensors DROP CONSTRAINT sensors_type_check`, re-add `sensors_type_check` with the 10 types.
   - `ALTER TABLE notification_channels DROP CONSTRAINT notification_channels_type_check`, re-add with
     `('email','webhook','telegram')`.
   - `ALTER TABLE events DROP CONSTRAINT events_kind_check`, re-add with
     `('status_change','notification','system','discovery')`.
2. `CREATE TABLE discovery_profiles`, `discovery_scans`, `discovery_results`, `discovery_known_hosts` as above,
   with indexes `ux_discovery_profiles_name_lower`, `ix_discovery_scans_started_at`,
   `ux_discovery_scans_running` (partial), `ix_discovery_results_scan_id`.
3. `downgrade()`: drop the four tables, delete rows using the new enum values
   (`sensors` of the new types, `telegram` channels, `discovery` events), and restore the old checks.

---

# **[2b-1]** Phase 2b-1 additions

Scope: device dependencies + `unreachable` status, maintenance windows, acknowledge, two-stage escalation
(persistent alert state), device fingerprinting without SNMP + re-identify, the HPE switch templates (`hpe_arubaos_switch`, `hpe_comware`), `snmp_custom` `enum` mode, and the
topology map (LLDP/CDP links). All schema changes are in **migration `0004`**
([§ Phase 2b-1 migration](#2b-1-phase-2b-1-migration-0004)). Everything is additive except that
`alert_notified` is **replaced** by `alert_state` (rows are migrated).

## [2b-1] Enum changes

| Name | Values |
|---|---|
| `status` | `up`, `warning`, `down`, `paused`, `unknown`, **[2b-1]** `unreachable` |
| `event_kind` | `status_change`, `notification`, `system`, `discovery`, **[2b-1]** `acknowledge`, `maintenance` |
| **[2b-1]** `dependency_mode` | `inherit`, `none`, `device` |
| **[2b-1]** `maintenance_scope` | `global`, `group`, `device` |
| **[2b-1]** `maintenance_kind` | `once`, `weekly` |
| **[2b-1]** `alert_state_status` | `down`, `warning`, `up`, `suspended` |
| **[2b-1]** `classified_by` | `snmp`, `fingerprint`, `ports`, `none` |
| **[2b-1]** `confidence` | `high`, `medium`, `low` |
| **[2b-1]** `link_source` | `lldp`, `cdp`, `manual` |
| **[2b-1]** `topology_refresh_status` | `running`, `completed`, `failed` |

`sensor_channels.status` is unchanged (`up`,`warning`,`down`,`unknown`): `unreachable` is a sensor status only.
`alert_rules.on_statuses` is unchanged (subset of `down`,`warning`,`up`): `unreachable` never alerts.

**[2b-1] Status severity** (replaces the Phase 1 line; rollups, sorting, "worst first"):
`down` (5) > `warning` (4) > `unreachable` (3) > `unknown` (2) > `up` (1) > `paused` (0).
Rationale: a group containing a down router and its unreachable children shows `down` (the root cause);
a device whose only problem is a dead parent shows `unreachable`, which outranks `unknown`/`up` but never hides
a real `warning`/`down`. The code constant is `netmon.poller.types.SEVERITY`; the frontend mirror is
`frontend/src/lib/status.ts`.

## [2b-1] Device dependencies

### Columns
`groups` gains:

| Column | Type | Constraints |
|---|---|---|
| dependency_mode | text | NOT NULL DEFAULT `inherit` CHECK in dependency_mode |
| dependency_device_id | integer | NULL, FK `devices.id` ON DELETE SET NULL |
| dependency_sensor_id | integer | NULL, FK `sensors.id` ON DELETE SET NULL |

`devices` gains the same three columns (same names, same FKs), plus the identity/topology columns in later
sections.

- `mode = device` with `dependency_device_id IS NULL` (the parent was deleted through a cascade) behaves as
  `none`. The device-delete API resets dependents to `none` explicitly in the same transaction
  (`UPDATE devices/groups SET dependency_mode='none', dependency_device_id=NULL, dependency_sensor_id=NULL WHERE dependency_device_id=:id`).
- `dependency_sensor_id` must be a sensor of `dependency_device_id` (API `422`, loc
  `["body","dependency","sensor_id"]`). With mode `inherit`/`none` both ids are stored NULL.
- A root group with `inherit` = `none`.

### Effective dependency (computed, not stored)
For device D:
1. `D.dependency_mode = device` → parent = `D.dependency_device_id` (source `device`).
2. `none` → no parent.
3. `inherit` → walk D's group, then its ancestors: the first group whose mode is not `inherit` decides
   (`device` → that group's device/sensor, source `group`; `none` → no parent). Root reached → no parent.
4. **Self rule:** an *inherited* parent equal to D itself is ignored (D has no parent). This makes "group
   *Branch* depends on *branch-gw*" work while *branch-gw* lives in *Branch*. An explicit self-dependency is a
   cycle (below).

The **dependency sensor** S of parent P: the configured `dependency_sensor_id`, else P's **primary
availability sensor** = P's enabled `ping` sensor with the lowest `(sort_order, id)`; if P has no enabled ping
sensor, S = none ("whole device" mode).

**Parent down** (evaluated at the moment it is needed, from the DB):
- P disabled (`enabled = false`) → **not** down (children evaluate normally).
- S set → `S.status ∈ {down, unreachable}`.
- No S → every non-paused sensor of P has status `down` or `unreachable`, and there is at least one.
- Chains are transitive automatically: if P is itself unreachable, its ping sensor is `unreachable`, which
  counts as down.

### Cycles
Validated by the API on every change of a device's or group's dependency fields **and** on device moves
(`group_id` change) and group moves (`parent_id` change, which changes what the devices below inherit): compute the effective parent of every device; following parents from any device must not
return to it. Otherwise `400 dependency_cycle`, `details: [{"device_ids": [3, 7, 3]}]` (the cycle path). The
check is in `netmon.services.dependencies.find_cycle(inventory) -> list[int] | None` (pure).

### Status evaluation with a dependency (`netmon.poller.processor.persist`)
After `evaluate()`: if the evaluated status is `down` (check failed **or** a down threshold) **and** the
device has an effective parent that is down → the sensor's status is **`unreachable`** instead, and
`status_message = "Unreachable (parent <parent device name> down): <original message>"`. The channels keep
their evaluated values/statuses. `warning`/`up` are never changed. The parent state is read in the same
transaction (one query; only on a failing check).

**Parent down for a check** (review H2): for this rule the parent counts as down when it is down now **or** its
dependency sensor (whole-device mode: any of its non-paused sensors) changed status *out of* `down`/`unreachable`
at or after the check's start time (`checked_at`), i.e. the parent recovered while this child's check was
running. Such a check failed because of the parent, so the child becomes `unreachable`, not `down`.

**Child before parent** (review H2): when a check of C evaluates `down`, C has an effective parent P and P is
**not** down:
- the scheduler re-checks P's dependency sensor right away (`run_soon([S])`, jitter 0; whole-device mode: all
  of P's enabled sensors), and
- the alert engine holds the new problem: a new problem row of a sensor whose device has an effective parent
  gets `due_at = t + max(R.delay_s, hold)`, with `hold` = the parent's interval plus timeout
  (`S.interval_s + S.timeout_s` of the dependency sensor S; whole-device mode: the largest `interval_s +
  timeout_s` among P's enabled sensors). This applies with `delay_s = 0` too; escalation/reminder timers are
  unchanged. If P goes down meanwhile, the cascade turns C `unreachable` and the held row is deleted
  (nothing was notified) before anything is sent.
`delay_s ≥ the parent's interval` (owner note) remains the robust setting; the hold covers the common case
without it.

**Cascade** (`netmon.services.dependencies.on_status_change`, called from `events.published` for
`status_change` events): when a sensor of device P changes status, for every device C whose effective parent
is P (and whose dependency sensor is this sensor, or "whole device" mode):
- P **became down** → each sensor of C with status `down` becomes `unreachable` (via `set_sensor_status`-like
  code, writes a `status_change` event `down → unreachable` with the message above, keeps `last_check_at`).
- P **is no longer down** → each sensor of C with status `unreachable` is queued for an immediate re-check
  (`scheduler.run_soon(sensor_ids)`, random jitter 0–5 s each; does not move the regular schedule). A
  `run_soon` for a sensor that is **running at that moment** is not dropped: one follow-up run is queued and
  starts right after the running check finishes (at most one pending follow-up per sensor). The status
  stays `unreachable` until that check runs; then it becomes whatever the check says. A child that is
  genuinely down after the parent recovered goes `unreachable → down` and **alerts** like any new problem.
- The cascade re-evaluates "P is down" inside the transaction that changes C's sensors (not from an earlier
  snapshot), so a parent that recovered meanwhile does not leave C stuck `unreachable`.
- The cascade recurses naturally (C's own sensor changes trigger C's children).

Interaction with other statuses: `paused` always wins (paused sensors are not checked); `unknown` (resume,
stale start) is replaced by the next check result; startup does not touch `unreachable` sensors.

**[next] Stale start.** With the poller running, startup no longer sets `up` sensors to `unknown` (that wrote an
`up → unknown → up` pair of `status_change` events per sensor on every restart after a downtime of more than 3
intervals). The stale pass is deferred: every 30 s after the poller started, an `up` sensor that the poller has
**not checked since it started** and whose 3 intervals have passed since the start becomes `unknown` (with its
event); the pass ends once every `up` sensor was checked or marked. A sensor checked after the restart keeps its
real status: no event when it did not change, the usual event when it did. Without a poller (`run_poller=False`)
the old immediate pass is kept.

**Rollup:** `unreachable` takes part in the worst-of like any status. `status_counts` gain an `unreachable`
key.

## [2b-1] Maintenance windows

### `maintenance_windows`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| name | varchar(128) | NOT NULL |
| enabled | boolean | NOT NULL DEFAULT true |
| scope | text | NOT NULL CHECK in maintenance_scope |
| group_id | integer | NULL, FK `groups.id` ON DELETE CASCADE. Required iff scope = group. |
| device_id | integer | NULL, FK `devices.id` ON DELETE CASCADE. Required iff scope = device. |
| kind | text | NOT NULL CHECK in maintenance_kind |
| starts_at | timestamptz | `once` only (else NULL) |
| ends_at | timestamptz | `once` only. `starts_at < ends_at`, span ≤ 366 days. |
| weekdays | smallint[] | `weekly` only: ISO weekdays 1 = Monday … 7 = Sunday, 1–7 distinct values, stored sorted. NULL for `once`. |
| start_time | time | `weekly` only: local wall-clock start (minute precision) |
| duration_min | integer | `weekly` only: 1–10080 (7 days) |
| comment | text | NOT NULL DEFAULT '' (≤ 1000 chars) |
| created_by | integer | NULL, FK `users.id` ON DELETE SET NULL |
| created_at, updated_at | timestamptz | |

Table CHECK: `(scope='group') = (group_id IS NOT NULL) AND (scope='device') = (device_id IS NOT NULL)` and
`(kind='once' AND starts_at IS NOT NULL AND ends_at IS NOT NULL AND ends_at > starts_at AND weekdays IS NULL AND start_time IS NULL AND duration_min IS NULL) OR (kind='weekly' AND starts_at IS NULL AND ends_at IS NULL AND weekdays IS NOT NULL AND start_time IS NOT NULL AND duration_min BETWEEN 1 AND 10080)`.

### Time zone
New settings key **`timezone`**: an IANA zone name (e.g. `Asia/Jerusalem`). Default: the `TZ` environment
variable if it is a valid IANA name (`zoneinfo.ZoneInfo(TZ)` succeeds), else `"UTC"`. Validated with
`zoneinfo` on `PUT /api/settings` (422). `POST /api/setup` **ignores** an invalid `timezone` (the default
above is stored instead and a warning is logged), because the wizard has no field to correct it. The setup wizard sends the browser zone
(`Intl.DateTimeFormat().resolvedOptions().timeZone`) so no one has to configure it. The backend adds the
**`tzdata`** PyPI package as a dependency (Windows and slim images have no system zone database).

Only `weekly` windows use it. `once` windows are absolute instants (the UI converts from the configured zone
for display and input).

### Occurrences (pure function `netmon.services.maintenance.occurrences(window, tz, start, end)`)
- `weekly`: for every local date `d` with ISO weekday in `weekdays`: start = `datetime.combine(d, start_time, tzinfo=tz)`
  (Python `zoneinfo`, `fold=0`; a start time inside a DST gap therefore lands after the gap), end = start +
  `duration_min` real minutes. Occurrences may cross midnight and overlap each other (overlaps just merge).
- `once`: `[starts_at, ends_at)`.
- A window is **active** at instant t when it is enabled and some occurrence has `start <= t < end`.

### Coverage
A device is **in maintenance** at t when an active window has scope `global`, or scope `device` with its id, or
scope `group` with its group or any ancestor of its group. Maintenance is **not a status**: checks run,
measurements and statuses are stored as usual; it is a flag.

- Sensors/devices expose `in_maintenance` (from the device). Groups do not.
- `events.in_maintenance boolean NOT NULL DEFAULT false`: for `status_change` and `acknowledge` events, true
  when the event's device was in maintenance at event time.
- **Notifications:** while a device is in maintenance no problem, escalation or reminder notification is sent
  for its sensors (see [alert state](#2b-1-alert-state-escalation-reminders-ack)). **Exception:** a recovery
  (`up`) for a problem that **was** notified before is still sent, so nobody is left with a dangling DOWN.
- **When a device leaves maintenance** and one of its sensors has a problem whose notification was
  suppressed (`alert_state.maintenance_suppressed`), and the problem is still active and not acknowledged, the
  problem notification is sent **once** (`after_maintenance: true`) and the escalation timer restarts from the
  window end. A problem that started and ended inside the window sends nothing.

### Tracker
`netmon.services.maintenance.MaintenanceTracker` (on the runtime, `rt.maintenance`): keeps the windows in
memory (reloaded after every window mutation), evaluates coverage, and runs a loop that wakes at the next
occurrence boundary or after 30 s, whichever is first, and when `rt.clock` changes (tests). On a change of the
active set it: writes one `maintenance` event per window that started/ended (message
`Maintenance "Night patch" started` / `... ended`; `device_id`/`group_id` set for those scopes,
`device_name` snapshot), broadcasts `maintenance.changed`, requests a rollup, and hands the devices that left
maintenance to the alert engine. The **first** evaluation after process start only establishes the active set:
it writes no events and broadcasts nothing, so a window that is already active at startup has no `started`
event (its later `ended` event can appear without a `started` one), and a window that ended while the process
was down writes no `ended` event (its suppressed alerts are still handled, see leaving maintenance). API: `in_maintenance(device_id) -> bool`, `active_window_ids() -> list[int]`,
`window_for(device_id) -> (window_id, name, ends_at) | None` (the covering active occurrence with the latest end).

## [2b-1] Acknowledge

`sensors` gains:

| Column | Type | Constraints |
|---|---|---|
| ack_at | timestamptz | NULL. NULL = not acknowledged. |
| ack_user_id | integer | NULL, FK `users.id` ON DELETE SET NULL |
| ack_by | varchar(64) | NULL. Username snapshot. |
| ack_comment | text | NOT NULL DEFAULT '' (≤ 1000 chars) |
| ack_status | text | NULL CHECK in (`down`,`warning`): the status that was acknowledged |

- Allowed only when the sensor status is `down` or `warning` (not `unreachable`: it never alerts, and its
  cause is the parent, which is what should be acknowledged). Otherwise `409 not_acknowledgeable`.
- Re-acknowledging an acknowledged sensor replaces comment/user/time.
- **Auto-clear:** any status change of the sensor clears all five columns (to up, to another problem status,
  to unreachable/paused/unknown). No extra event is written for the auto-clear (the `status_change` event
  is the record); a `sensor.ack` WS message with `acknowledgement: null` is sent.
- Effect: the acknowledged problem sends no further problem/escalation/reminder notifications; its recovery is
  still sent to everyone notified. Status and rollups are unchanged (an acknowledged down sensor is still
  `down`).
- `acknowledge` events: `sensor_id`/`device_id`/`group_id`/names set, `old_status = new_status =` the sensor
  status, message `Acknowledged by admin: <comment>` (or without `: <comment>` when empty) /
  `Acknowledgement removed by admin`.

## [2b-1] Escalation and persistent alert state

### `alert_rules` gains
| Column | Type | Constraints |
|---|---|---|
| escalation_after_s | integer | NULL, CHECK `60 <= escalation_after_s <= 604800` |
| escalation_channel_ids | integer[] | NOT NULL DEFAULT '{}'. Validated to exist on write; ids deleted later are ignored at send time. |
| repeat_every_s | integer | NULL, CHECK `300 <= repeat_every_s <= 604800`. Reminder to the primary channels. |

API validation (422): `escalation_after_s` and a non-empty `escalation_channel_ids` must be given together;
`escalation_after_s >= delay_s`; escalation/repeat require `down` or `warning` in `on_statuses`.

### [2b-1] Alert state, escalation, reminders, ack
**`alert_state`** replaces `alert_notified` and the in-memory delay timers (survives restarts).

| Column | Type | Constraints |
|---|---|---|
| rule_id | integer | FK `alert_rules.id` ON DELETE CASCADE |
| sensor_id | integer | FK `sensors.id` ON DELETE CASCADE |
| status | text | NOT NULL CHECK in alert_state_status |
| event_id | bigint | NULL (no FK; events age out). The status_change event being notified. |
| problem_since | timestamptz | NOT NULL. Start of the current problem; kept unchanged when the row turns `up` (the recovery time is the recovery event's `time`). |
| due_at | timestamptz | NULL. When the problem (or recovery, for status `up`) notification is due. NULL = nothing pending. |
| primary_sent_at | timestamptz | NULL |
| escalation_due_at | timestamptz | NULL |
| escalated_at | timestamptz | NULL |
| next_reminder_at | timestamptz | NULL |
| reminders_sent | integer | NOT NULL DEFAULT 0 |
| maintenance_suppressed | boolean | NOT NULL DEFAULT false |
| notified_channel_ids | integer[] | NOT NULL DEFAULT '{}'. Every channel that successfully received a problem/escalation/reminder for this problem. |
| sending_since | timestamptz | NULL. **[review H3]** In-flight marker of the pass that is sending for this row (see the alert loop). |
| updated_at | timestamptz | NOT NULL DEFAULT now() |
| | | PK `(rule_id, sensor_id)`; index on `sensor_id` |

A rule R **matches** status S for a sensor when R is enabled, `R.sensor_id` is NULL or the sensor, and S ∈
`R.on_statuses`. **Still active** for a row = the sensor's current status ∈ {down, warning} ∩ `R.on_statuses`.

**On a `status_change` event E (sensor X, new status S, time t):**

| S | Action per rule |
|---|---|
| `down` / `warning` | For each rule R matching S: if there is no row, or the row status ∉ {down, warning} → **new problem**: upsert `status=S, event_id=E, problem_since=t, due_at=t+R.delay_s, primary_sent_at=NULL, escalation_due_at = t+R.escalation_after_s` (NULL when no escalation), `escalated_at=NULL, next_reminder_at=NULL, reminders_sent=0, maintenance_suppressed=false`, **keeping** `notified_channel_ids` (an unsent recovery). If the row is already `down`/`warning` → **change within the problem**: `status=S, event_id=E, due_at=t+R.delay_s` (Phase 1 behaviour: every down↔warning transition notifies); additionally, when R has escalation, `escalated_at IS NULL` and `escalation_due_at IS NULL` (it was consumed while the row was not active), `escalation_due_at = t + R.escalation_after_s` (re-armed); rest unchanged. Rows of rules that do **not** match S: `due_at=NULL` (a pending delayed notification is dropped, as in Phase 1). |
| `up` | For each row of X: `notified_channel_ids` empty → delete. Else if R is enabled and `up` ∈ `R.on_statuses` → `status=up, event_id=E, due_at=t+R.delay_s` (`problem_since` **kept**: the original problem start), escalation/reminder cleared. Else delete (no recovery wanted). |
| `unreachable` / `paused` / `unknown` | For each row: `notified_channel_ids` empty → delete; else `status=suspended`, `due_at`/`escalation_due_at`/`next_reminder_at` = NULL (a later `up` sends the recovery; a later `down` is a new problem). |

**Alert loop** (`AlertEngine` task): wakes at the earliest of `due_at`, `escalation_due_at`,
`next_reminder_at` (one query), on any `notify()` from the event path, on `rt.clock` changes, and at least every
30 s. It locks due rows (`FOR UPDATE SKIP LOCKED`) and, per row, using `now = rt.clock.now()`:

- **Maintenance must be known first** (review H1): the runtime creates and starts (`reload` + first `evaluate`)
  the `MaintenanceTracker` **before** `AlertEngine.start()`. Defensively, while the tracker is missing or not yet
  initialized, the loop treats every device as in maintenance for sending purposes: it sends nothing for problem,
  escalation and reminder stages and leaves those rows untouched (still due), so they are processed once
  coverage is known. Recoveries are not held.
- **Sends happen outside the engine lock** (review H3): a pass plans under the lock in one short transaction
  that also stamps every row it will send for with an in-flight marker (`alert_state.sending_since =
  now`, cleared when the pass applies its result), then releases the lock, sends (≤ 16 in parallel), and
  re-takes the lock only to apply the results (`notified_channel_ids`, `primary_sent_at`, …) to rows that still
  carry its marker. The event path, acknowledge and leaving-maintenance never wait for a channel. A row with
  `sending_since` set counts as **notified** for the `up`/`unreachable`/`paused`/`unknown` rules of the
  `status_change` table (it is not deleted, so a recovery is still sent once the in-flight send has landed in
  `notified_channel_ids`), and is skipped by other passes. A marker older than 10 minutes (crash) is ignored.

1. **Problem due** (`status ∈ {down,warning}`, `due_at <= now`): not still active → `due_at=NULL` (delete the
   row if nothing was notified). Acknowledged → `due_at=NULL`. Device in maintenance → `due_at=NULL,
   maintenance_suppressed=true`. Else send stage `problem` to R's current channels; on ≥ 1 success add them to
   `notified_channel_ids`, `primary_sent_at=now`; always `due_at=NULL`; `next_reminder_at = now +
   R.repeat_every_s` when set.
2. **Recovery due** (`status = up`, `due_at <= now`): sensor still `up` → send stage `recovery` to the enabled
   channels in `notified_channel_ids` (even in maintenance), then delete the row. Not up → `due_at=NULL`.
3. **Escalation due**: still active, not acknowledged, R still has escalation → send stage `escalation` to
   `R.escalation_channel_ids`, add successes to `notified_channel_ids`, `escalated_at=now`. In maintenance →
   `maintenance_suppressed=true`. In every case `escalation_due_at=NULL`.
4. **Reminder due**: still active, not acknowledged, R still has `repeat_every_s`, not in maintenance → send
   stage `reminder` to R's channels, `reminders_sent += 1`. Then `next_reminder_at = now + R.repeat_every_s`
   (also when skipped for maintenance); NULL when acknowledged / not active / repeat removed. After a long
   downtime only one overdue reminder is sent (no burst).

**Leaving maintenance** (from the tracker): for rows of the device's sensors with `maintenance_suppressed`,
still active and not acknowledged, two independent re-arms:
- **Problem:** only when the problem notification was never sent (`primary_sent_at IS NULL`) and nothing is
  pending (`due_at IS NULL`) → `due_at = now` (sent once by step 1, payload `after_maintenance: true`). A
  problem already notified before the window is **not** sent again (its suppressed stage was an escalation).
- **Escalation:** when R has escalation, `escalated_at IS NULL` and `escalation_due_at IS NULL` →
  `escalation_due_at = now + R.escalation_after_s`, regardless of `due_at`.
- The flag stays `true` only while a problem re-arm is pending (it is the persisted "after maintenance" marker,
  so it survives a restart between the window end and the send; step 1 clears it). In every other case —
  nothing to re-arm, only the escalation re-armed, not active, acknowledged — `maintenance_suppressed=false`.
The check runs on every coverage change and once at startup, so a window that ended while the process was down
is handled too.

**Acknowledge** sets `due_at`/`escalation_due_at`/`next_reminder_at` = NULL on the sensor's down/warning rows
(defensive; steps 1/3/4 also check). **Unacknowledge** (review M1) re-arms what the acknowledgement
prevented, for the sensor's still-active down/warning rows:
- `primary_sent_at IS NULL` → `due_at = now` (the problem notification was never sent; sent by step 1, normal
  payload; in maintenance step 1 suppresses it as usual);
- R has escalation and `escalated_at IS NULL` → `escalation_due_at = now + R.escalation_after_s`;
- R has `repeat_every_s` and `primary_sent_at IS NOT NULL` → `next_reminder_at = now + repeat_every_s`
  (reminders resume; with a pending problem send, step 1 arms them).

**De-duplication:** one send per `(sensor_id, event_id, stage, channel_id)` within the process (bounded
in-memory set, as in Phase 1). Reminders count as distinct stages (`reminder:<n>`), and the after-maintenance
problem send is distinct from a pre-window problem send of the same event. A send failure writes a `notification` event; there is no retry.

**Restart:** rows are persisted; overdue rows are processed right after startup (validated against the current
state), once the maintenance tracker has evaluated coverage (above). The Phase 1 sentence "Pending timers are
lost on restart" no longer applies. Sends are at-least-once: a crash between a send and the result being applied
can repeat that send after the restart.

## [2b-1] Device identity and fingerprinting

### Columns
`discovery_results` gains:

| Column | Type | Constraints |
|---|---|---|
| fingerprint | jsonb | NULL (NULL = fingerprinting off or nothing to fingerprint). Schema below. |
| model | varchar(64) | NULL |
| classified_by | text | NOT NULL DEFAULT `ports` CHECK in classified_by |
| confidence | text | NOT NULL DEFAULT `low` CHECK in confidence |

`devices` gains `identity jsonb NULL`: the last identification (from import or `POST /api/devices/{id}/identify`),
shape `DeviceIdentity` in api.md.

### Fingerprint JSON
```json
{ "http": [ { "port": 443, "scheme": "https", "status": 200, "title": "Login | OPNsense", "server": "OPNsense",
              "realm": null, "markers": ["opnsense"], "redirects": 1, "error": null } ],
  "ssh": { "port": 22, "banner": "SSH-2.0-OpenSSH_9.7" },
  "telnet": null }
```
- `http`: one entry per open port of {80, 443, 8080, 8443} (443/8443 → `https`, others `http`); always present
  (possibly `[]`). `error` is a short text (`timeout`, `tls error`, `connection refused`, ...) with the other
  fields null/[]. `title` ≤ 200 chars (first `<title>`, HTML-unescaped, whitespace collapsed), `server` = the
  `Server` header ≤ 200, `realm` = `realm="..."` of the first `WWW-Authenticate` header ≤ 200, `markers` =
  sorted subset of the marker list below found in title + body.
- `ssh`: when 22 is open; the first line received within the timeout (≤ 255 printable ASCII chars), else
  `{"port":22,"banner":null}`.
- `telnet`: when 23 is open; up to 512 bytes read within the timeout, IAC sequences (0xFF + 2 bytes; SB…SE)
  removed, non-printables dropped, first non-empty line ≤ 255 chars. Nothing is ever sent.

**Markers** (case-insensitive, regex `\b<marker>\b` over title + the first 64 KiB of the body):
`opnsense, pfsense, unifi, ubiquiti, airos, edgeos, mikrotik, routeros, tp-link, tplink, easy smart, omada,
procurve, aruba, arubaos, officeconnect, comware, h3c, hpe, cisco, netgear, prosafe, d-link, dlink, zyxel,
fortinet, fortigate, synology, diskstation, qnap, laserjet, officejet, brother, canon, kyocera, ricoh, epson,
xerox, lexmark, ilo, idrac, supermicro, megarac`.

### Fingerprint classification rules (pure, `netmon.discovery.classify.classify_fingerprint(fp) -> FpMatch | None`)
Applied when **SNMP did not answer**, and also when SNMP answered but rules 1–12 ended in class `unknown`
(then the SNMP vendor is kept if the fingerprint rule gives none). Evaluated **before** the port rules 13–18;
first match wins. Fields: **T** = all HTTP titles, **S** = Server headers, **R** = realms, **M** = markers,
**B** = SSH banner, **N** = telnet banner. Regexes are case-insensitive.

| # | Condition | class | vendor | confidence | Notes |
|---|---|---|---|---|---|
| F1 | T or M `opnsense` | router | opnsense | high | Login page title `Login \| OPNsense` |
| F2 | T or M `pfsense` | router | pfsense | high | |
| F3 | T `RouterOS\|mikrotik\|webfig`, or B starts `SSH-2.0-ROSSSH` | router | mikrotik | high | ROSSSH is MikroTik's SSH server |
| F4 | T `UniFi OS` | router | ubiquiti | medium | UDM/UCG consoles |
| F5 | T `UniFi Network` | server | ubiquiti | medium | Self-hosted controller (8443) |
| F6 | T or M `edgeos\|edgerouter` → router; `edgeswitch` → switch; `airos` → access_point; other M `unifi\|ubiquiti` → unknown | (stated) | ubiquiti | medium / low for the last | |
| F7 | T or M `TL-SG\d+\w*E\b\|easy smart` | switch | tp-link | medium | Easy Smart (TL-SG105E/108E/116E/1016DE/1024DE …). Title/body text varies by firmware |
| F8 | T `\bTL-SG\|\bT\d{4}\|jetstream` → switch; T or M `omada\|\bEAP\d` → access_point; other M `tp-link\|tplink` → unknown | (stated) | tp-link | medium / low | |
| F9 | B `Comware` | switch | h3c | high | Comware SSH banner `SSH-2.0-Comware-x.y` |
| F10 | T or M `comware\|h3c\|officeconnect\|procurve\|arubaos\|aruba.*switch\|hpe.*switch` | switch | hp (h3c for comware/h3c) | medium | ProCurve/ArubaOS-Switch/OfficeConnect web UIs |
| F11 | S `^eHTTP` | switch | hp | medium | Old ProCurve web server |
| F12 | T or M `\bilo\b\|integrated lights-out` | server | hp | high | |
| F13 | T or M `idrac` | server | dell | high | |
| F14 | T or M `supermicro\|megarac` or T `\bIPMI\b` | server | null (supermicro when that word) | medium | BMC |
| F15 | T or M `synology\|diskstation` | nas | synology | high | DSM ports 5000/5001 are not probed; 80/443 redirect usually shows it |
| F16 | T or M `qnap\|\bQTS\b` | nas | qnap | medium | |
| F17 | T or M `laserjet\|officejet\|pagewide\|designjet`, or S `HP HTTP Server\|HP-ChaiSOE` | printer | hp | high (title) / medium (server) | |
| F18 | T or M `brother`, or S `^debut` | printer | brother | high / medium | |
| F19 | T or M `canon`, or S `CANON HTTP Server\|KS_HTTP` | printer | canon | medium | |
| F20 | T or M `kyocera\|command center` , or S `KM-MFP-http` | printer | kyocera | medium | |
| F21 | T or M `ricoh\|web image monitor` | printer | ricoh | medium | |
| F22 | T or M `epson` → printer/epson; `xerox` → printer/xerox; `lexmark` → printer/lexmark | printer | (stated) | medium | |
| F23 | T or M `fortigate\|fortinet`, or S `^xxxxxxxx-xxxxx$` | router | fortinet | medium | |
| F24 | B `Cisco-\d`, or S `cisco`, or T `cisco` | T `\bSG\d{3}\|\bCBS\d{3}\|catalyst\|switch` → switch, else router | cisco | medium | Banner `SSH-2.0-Cisco-1.25` does not say the device type |
| F25 | T or M `netgear\|prosafe` | T `\b(GS\|XS\|MS)\d{3}` → switch, else unknown | netgear | medium / low | |
| F26 | T or M `d-link\|dlink` | T `\b(DGS\|DES\|DXS)-` → switch, else unknown | d-link | medium / low | |
| F27 | T or M `zyxel` | T `\b(GS\|XGS\|XS)\d{3,4}` → switch, else unknown | zyxel | medium / low | |
| F28 | S `Microsoft-IIS` | server | microsoft | low | |
| F29 | B `OpenSSH.*(Ubuntu\|Debian\|Raspbian)` | server | linux | low | |

**Model** — the regexes below are tried, in the order listed, against the HTTP titles (**T**), then the HTTP
realms (**R**, the `realm="..."` of `WWW-Authenticate`), then the telnet banner (**N**): the first text that
yields a match wins (T → R → N; within one text, the first regex in the list). Stored ≤ 64 chars, else null. R
is what gives `DGS-1210-28` for the `realm="DGS-1210-28"` fingerprint sim. Regexes:
`\b(TL-[A-Z]{2,5}\d{2,5}[A-Z]{0,3})\b`,
`\b(J[L]?\d{3,4}A)\b` (HPE part numbers), `OfficeConnect\s+(?:Switch\s+)?(\d{4}S?)`,
`\b((?:DS|RS)\d{3,4}\+?)(?!\w)` (no trailing `\b`, so `DS920+` keeps its `+`),
`\b((?:GS|XS|MS)\d{3}[A-Z]{0,4})\b`, `\b((?:DGS|DES|DXS)-\d{4}[-\w]*)\b`, `\b(U[67]-[\w-]+|UAP-[\w-]+)\b`.

These rules are **heuristics**. Confidence `high` means "the string is vendor-specific as far as the architect
knows", never certainty; the UI shows the confidence and the user always chooses the template.

**`classified_by` / `confidence` for every result:** SNMP rules 1–10 → `snmp`/`high`; 11–12 → `snmp`/`medium`
(12 ending in `unknown` → fingerprint rules may take over); fingerprint match → `fingerprint`/rule confidence;
port rules 13–17 → `ports`/`low`; rule 18 → `none`/`low`.

New vendor slugs: `h3c`, `supermicro`; `aruba` now also comes from enterprise 47196.

### Vendor table additions
| Enterprise | Vendor slug | Default class (rule 10) | Confidence | Notes |
|---|---|---|---|---|
| 25506 | h3c | switch | high | H3C / HPE Comware (OfficeConnect 1920 non-S, 1950, 5130, 5510 …) |
| 47196 | aruba | switch | medium | Aruba (HPE) AOS-CX switches (6100/6200/6300 …). Classified only; no dedicated template |

Rule 10's switch regex gains `officeconnect|comware|arubaos|aruba.*switch`.

### Template match: new field `enterprises`
Match rules gain `"enterprises": int[] | null`: matches when the result's `sys_object_id` enterprise is in
the list (`null` = any). `suggest()` gains the `sys_object_id` argument. Existing templates get
`"enterprises": null`.

### `snmp_table` entry additions
| Field | Type | Default | Meaning |
|---|---|---|---|
| `skip_zero` | bool | false | Rows whose walked value is `0` or not numeric are ignored (not counted towards `max`). |
| `entity_sensor_scale` | bool | false | **[1.2.1]** ENTITY-SENSOR-MIB tables: at apply time read `entPhySensorScale` (`…99.1.1.1.2`) and `entPhySensorPrecision` (`…99.1.1.1.3`) per row and store `multiplier = 10^(3·(scale−9) − precision)` (times the entry's own multiplier) in the sensor config. Unreadable/out-of-range values count as units / 0. Omitted from the parsed template when false. |
| `filters` | `{"oid": str, "in": int[] \| null, "not_in": int[] \| null}[]` | `[]` | Each filter GETs `oid + "." + S` for the row suffix S; the row is kept only when the value (integer) is in `in` (when set) and not in `not_in` (when set). A missing/non-integer value drops the row. All filters must pass. |

`config` of an `snmp_table` entry may contain every `snmp_custom` key except `oid`/`percent_of_oid`/`label`
(so also `value_type: "enum"` with `value_map` / `value_map_default`). New entry field `interval_s: int | null`
(default null = `settings.default_interval_s`) sets the interval of the created sensors.

## [2b-1] `snmp_custom`: new value type `enum`
`value_type` gains **`enum`**, for integer status columns (fan/PSU/sensor states). New config keys:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `value_map` | `value_map` (new config field type): object, key = integer as a decimal string, value = `{"status": "up"\|"warning"\|"down", "text": str}` (`text` 0–32 chars) | `{}` | **Required non-empty** for `enum` (422 otherwise); ignored for other types. ≤ 32 entries. |
| `value_map_default` | `"up"` \| `"warning"` \| `"down"` | `"warning"` | Status for a value not in the map |

Evaluation (`enum`): the response must be an integer (else check failed, `Value is not an integer`). The
channel `value` = the raw integer (no multiplier). The check is **ok** and the sensor status is the mapped
status (`CheckResult.status_override`, new optional field: `evaluate()` uses `worst(override, channel
statuses)` for an ok result). `status_message` = `"<label>: <text> (<raw>)"` (text = the map text, or
`unexpected value` when unmapped). Thresholds still apply to `value` but none are set by default.
`GET /api/sensor-types` lists `value_map` (type `value_map`) and `value_map_default` (type `enum`). The
frontend renders `value_map` as an editable table (value, status, text).

Decision: a mapping on `snmp_custom` rather than a new sensor type — same GET path, one extra branch, and the
templates can create it from tables.

## [2b-1] HPE switch templates

Two templates, chosen automatically by sysObjectID enterprise (no conditional rows):

| id | name en / he | priority | match |
|---|---|---|---|
| `hpe_arubaos_switch` | HPE ArubaOS-Switch / ProCurve / מתג HPE ArubaOS | 50 | `requires_snmp`, classes `[switch]`, `enterprises [11]` |
| `hpe_comware` | HPE Comware / H3C switch / מתג HPE Comware | 50 | `requires_snmp`, classes `[switch]`, `enterprises [25506]` |

Class `switch` keeps HP JetDirect printers (also enterprise 11) out. **Aruba CX (47196) gets no template**: the
architect is not confident about its CPU/memory/health MIBs; CX devices fall to `generic_snmp` (probed
HOST-RESOURCES CPU/memory). Descriptions: en `Ping, system, CPU, memory, hardware health, PoE and active
ports`, he `פינג, מערכת, מעבד, זיכרון, תקינות חומרה, PoE ופורטים פעילים`.

Every vendor row is either `probe: true` (single OID) or an `snmp_table` (a walk with no rows → skipped
`no_rows`), so unsupported objects never create sensors. Confidence: **high** = matches the published MIB as far
as the architect knows; **medium** = believed correct, verify; **low** = unsure. **The owner verifies all
vendor rows on his switches.**

Common enum maps (stored in the entry config):

- `HPICF_SENSOR_MAP` (hpicfSensorStatus: unknown(1), bad(2), warning(3), good(4), notPresent(5)):
  `{"1":{"status":"warning","text":"unknown"},"2":{"status":"down","text":"bad"},"3":{"status":"warning","text":"warning"},"4":{"status":"up","text":"good"}}`,
  default `warning`. Enum values: **medium-high** confidence.
- `HH3C_ERROR_MAP` (hh3cEntityExtErrorStatus): `{"2":{"status":"up","text":"normal"}}`, default **`down`**
  (every other value is a fault: postFailure(3), fanError(41), psuError(51), rpsError(61), hardwareFaulty(91), …).
  **[1.3.1]** replaced in `hpe_comware` by the shared code table `hh3c_error_status` (`value_map_ref`,
  localized texts, [§ 1.3.1 Named value maps](#131-named-value-maps)); migration 0009 moves unedited sensors to it.
  `normal(2)` / `notSupported(1)` / `entityAbsent(4)`: **medium** confidence.

### `hpe_arubaos_switch` entries
| # | Entry | Details | Confidence |
|---|---|---|---|
| 1 | Ping | | |
| 2 | System | uptime | high |
| 3 | `CPU` (`snmp_custom` gauge, probe) | `1.3.6.1.4.1.11.2.14.11.5.1.9.6.1.0` hpSwitchCpuStat, unit `%`, label `CPU`, channel value warning_max 80 / down_max 95 | **high** (2530/2540/2920/2930/3810/5400). **low** on OfficeConnect 1820/1920S (also enterprise 11): may be absent → skipped |
| 4 | `Memory {index}` (`snmp_table`) | walk hpLocalMemAllocBytes `1.3.6.1.4.1.11.2.14.11.5.1.1.2.1.1.1.7`, `percent_of_column` hpLocalMemTotalBytes `…1.1.1.5`, gauge `%`, 85/95, max 8. Index = slot / stack member (`1` standalone) | **medium** (NETSWITCH-MIB hpLocalMemEntry .5 Total, .6 Free, .7 Alloc) |
| 5 | `{label}` health (`snmp_table`) | walk hpicfSensorStatus `1.3.6.1.4.1.11.2.14.11.1.2.6.1.4`, `label_oid` hpicfSensorDescr `…6.1.7`, `filters [{"oid":"1.3.6.1.4.1.11.2.14.11.1.2.6.1.4","not_in":[5]}]` (skip notPresent), config `{"value_type":"enum","value_map":HPICF_SENSOR_MAP,"value_map_default":"warning"}`, name `{label}` (e.g. `Fan Sensor`, `Power Supply Sensor`, `Over-temperature Sensor`), max 16, interval 300 | table/column layout **medium-high** (HP-ICF-CHASSIS hpicfSensorEntry: .1 Index, .2 ObjectId, .3 Number, .4 Status, .5 Warnings, .6 Failures, .7 Descr). hpicfSensorObjectId (.2) is not needed: the description names the sensor |
| 6 | `PoE {index} usage` (`snmp_table`) | walk pethMainPseConsumptionPower `1.3.6.1.2.1.105.1.3.1.1.4`, `percent_of_column` pethMainPsePower `…1.1.2`, `filters [{"oid":"1.3.6.1.2.1.105.1.3.1.1.2","not_in":[0]}]`, gauge `%`, warning_max 80 / down_max 95, max 8 | **high** (RFC 3621). Present only on PoE models |
| 7 | `PoE {index} power` (`snmp_table`) | walk `…105.1.3.1.1.4` (consumption), same filter, gauge unit `W`, no thresholds, max 8 | high |
| 8 | `PoE {index} budget` (`snmp_table`) | walk `…105.1.3.1.1.2` (nominal), `skip_zero`, gauge unit `W`, `interval_s` 3600, max 8 | high |
| 9 | `snmp_interfaces` | up only, `exclude_if_types [1, 24, 53, 131, 136]` (other, loopback, propVirtual/VLAN, tunnel, l3ipvlan), `exclude_name_regex` IF_EXCLUDE, max 52 | high |

ArubaOS-Switch has no plain temperature gauge in this template (the over-temperature *status* is row 5; the
`hpSystemAirTempTable` value is a string like `38C`, confidence low — future item).

### `hpe_comware` entries
| # | Entry | Details | Confidence |
|---|---|---|---|
| 1 | Ping | | |
| 2 | System | uptime | high |
| 3 | `CPU {label}` (`snmp_table`) | walk hh3cEntityExtCpuUsage `1.3.6.1.4.1.25506.2.6.1.1.1.1.6`, `label_oid` entPhysicalName `1.3.6.1.2.1.47.1.1.1.1.7`, `skip_zero`, gauge `%`, 80/95, max 8 | OID **high**; non-zero row selection **medium** (only boards/MPUs report CPU; a board at exactly 0 % at apply time is skipped — re-apply adds it) |
| 4 | `Memory {label}` (`snmp_table`) | walk hh3cEntityExtMemUsage `…1.1.1.1.8`, label entPhysicalName, `skip_zero`, gauge `%`, 85/95, max 8 | as row 3 |
| 5 | `Temperature {label}` (`snmp_table`) | walk hh3cEntityExtTemperature `…1.1.1.1.12`, label entPhysicalName, `skip_zero`, gauge unit `°C`, warning_max 65 / down_max 80, max 16 | column **medium**; thresholds are generic defaults (Comware's own threshold `.13` is not used) |
| 6 | `{label}` fan/PSU (`snmp_table`) | walk hh3cEntityExtErrorStatus `…1.1.1.1.19`, label entPhysicalName, `filters [{"oid":"1.3.6.1.2.1.47.1.1.1.1.5","in":[6,7]}, {"oid":"1.3.6.1.4.1.25506.2.6.1.1.1.1.19","not_in":[1,4]}]` (entPhysicalClass powerSupply(6)/fan(7); skip notSupported/absent), config `{"value_type":"enum","value_map":HH3C_ERROR_MAP,"value_map_default":"down"}`, max 16, interval 300 | entPhysicalClass values **high** (ENTITY-MIB); ErrorStatus column number `.19` **medium** |
| 7–9 | PoE usage / power / budget | identical to `hpe_arubaos_switch` rows 6–8 | MIB high; Comware support **medium** |
| 10 | `snmp_interfaces` | as ArubaOS row 9 (Comware `Vlan-interface*` is type 136, `NULL0` type 1, `InLoopBack0` type 24) | high |

`hh3cEntityExtEntry` is indexed by `entPhysicalIndex`, so the created sensors use fixed
`<column>.<entPhysicalIndex>` OIDs (stable on a fixed chassis/stack: medium). Comware sysObjectIDs are
`1.3.6.1.4.1.25506.11.1.<model>` (medium); OfficeConnect 1920 (non-S)/1950 are Comware, OfficeConnect
1820/1920S report enterprise 11.

**Future items (not 2b-1):** per-port PoE status (`pethPsePortTable`), ArubaOS temperature value, Aruba CX template.

## [2b-1] Topology

### `devices` gains
| Column | Type | Constraints |
|---|---|---|
| lldp_chassis_id | varchar(255) | NULL. Normalised (below) own `lldpLocChassisId`, written by refresh. |
| lldp_sys_name | varchar(255) | NULL. `lldpLocSysName`. |

### `topology_neighbors` (unmanaged nodes)
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| chassis_id | varchar(255) | NOT NULL, UNIQUE (normalised; CDP neighbours use `cdp:<deviceId>`) |
| sys_name | varchar(255) | NULL |
| sys_descr | text | NULL (≤ 1000) |
| mgmt_address | varchar(64) | NULL (first IPv4, else IPv6) |
| first_seen, last_seen | timestamptz | NOT NULL DEFAULT now() |

### `topology_links`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| source | text | NOT NULL CHECK in link_source |
| a_device_id | integer | NOT NULL, FK `devices.id` ON DELETE CASCADE |
| a_if_index | integer | NULL |
| a_port | varchar(255) | NOT NULL DEFAULT '' (ifName, else ifDescr, else LLDP port id) |
| b_device_id | integer | NULL, FK `devices.id` ON DELETE CASCADE |
| b_neighbor_id | integer | NULL, FK `topology_neighbors.id` ON DELETE CASCADE |
| b_if_index | integer | NULL |
| b_port | varchar(255) | NOT NULL DEFAULT '' |
| first_seen, last_seen | timestamptz | NOT NULL DEFAULT now() (manual: creation / update time) |
| missed_refreshes | integer | NOT NULL DEFAULT 0 |
| stale | boolean | NOT NULL DEFAULT false |
| created_by | integer | NULL, FK `users.id` ON DELETE SET NULL (manual only) |

- CHECK exactly one of `b_device_id` / `b_neighbor_id` is set; CHECK `b_device_id IS NULL OR b_device_id <> a_device_id`.
- **Canonical order** for device–device links: `a_device_id < b_device_id` (endpoints swapped when needed), so
  both sides' LLDP reports collapse into one row.
- UNIQUE index `ux_topology_links_ends` on `(source, a_device_id, a_port, COALESCE(b_device_id,0), COALESCE(b_neighbor_id,0), b_port)`.
- Manual links are never stale and never touched by refresh. A discovered link with the same endpoints and
  ports as a manual one is still stored; the graph API hides discovered duplicates of manual links.

### `topology_layout`
`node_key varchar(32) PK` (`d:<device_id>` or `n:<neighbor_id>`), `x double precision NOT NULL`,
`y double precision NOT NULL`, `updated_at`. One global layout. Rows of deleted nodes are removed by the
refresh and ignored by the graph API.

### `topology_refreshes`
`id` PK, `trigger` (`manual`|`scheduled`), `status` (topology_refresh_status), `started_at`, `finished_at` NULL,
`devices_total`, `devices_ok`, `devices_failed`, `links_found` (integers, default 0), `error` text NULL,
`created_by` FK users SET NULL. Partial unique index on `status='running'`; startup marks `running` rows
`failed` ("Interrupted by restart"); keep the newest 20.

### Settings key
`topology_refresh_min`: int, `0` (off) or 5–1440, default `30`.

### SNMP data (LLDP-MIB `1.0.8802.1.1.2`, CDP)
| Object | OID | Index | Confidence |
|---|---|---|---|
| lldpLocChassisIdSubtype / lldpLocChassisId | `1.0.8802.1.1.2.1.3.1.0` / `.1.3.2.0` | scalar | high |
| lldpLocSysName | `1.0.8802.1.1.2.1.3.3.0` | scalar | high |
| lldpLocPortIdSubtype / PortId / PortDesc | `1.0.8802.1.1.2.1.3.7.1.2` / `.3` / `.4` | `lldpLocPortNum` | high |
| lldpRemChassisIdSubtype / ChassisId | `1.0.8802.1.1.2.1.4.1.1.4` / `.5` | `lldpRemTimeMark.lldpRemLocalPortNum.lldpRemIndex` | high |
| lldpRemPortIdSubtype / PortId / PortDesc | `…4.1.1.6` / `.7` / `.8` | same | high |
| lldpRemSysName / SysDesc | `…4.1.1.9` / `.10` | same | high |
| lldpRemManAddrIfSubtype | `1.0.8802.1.1.2.1.4.2.1.3` | `TimeMark.LocalPortNum.Index.AddrSubtype.<len>.<addr octets>` (address is in the **index**) | high for the layout; address subtype 1 = IPv4 (len 4), 2 = IPv6 (len 16) |
| cdpCacheAddressType / Address | `1.3.6.1.4.1.9.9.23.1.2.1.1.3` / `.4` | `cdpCacheIfIndex.cdpCacheDeviceIndex` | high (type 1 = IPv4, 4 octets) |
| cdpCacheDeviceId / DevicePort / Platform | `….1.1.6` / `.7` / `.8` | same; **local side = ifIndex directly** | high |

The time mark (first index arc) is ignored; LocalPortNum and RemIndex identify the neighbour row.

**Normalisation:** chassis/port id subtype 4 (`macAddress`) or any 6-octet value under subtype 3/4 →
`aa:bb:cc:dd:ee:ff`; subtype 5 (`networkAddress`) → the address text; other subtypes → decoded text when
printable, else lower-case hex `0x…`.

**Local port → ifIndex/ifName** (in this order, against the device's ifName/ifDescr walk):
1. `lldpLocPortIdSubtype` 5 (`interfaceName`) or 7 (`local`) and the port id text equals an `ifName` or `ifDescr` → that ifIndex.
2. `lldpLocPortDesc` equals an `ifName` or `ifDescr` → that ifIndex.
3. `lldpLocPortNum` is an existing ifIndex → that ifIndex.
4. Else `a_if_index = NULL`, `a_port` = port desc or id.

Per family: **ArubaOS-Switch/ProCurve**: lldpLocPortNum = ifIndex = port number, ifName `1`, `2`, `A1` …
(confidence **medium-high**; step 3 catches it, step 1 usually too — port id subtype 7 "local" = port
number). **Comware**: lldpLocPortNum is **not** the ifIndex in general (confidence **medium**); the port id is
usually subtype 5 with the interface name (`GigabitEthernet1/0/1`), so step 1 resolves it. Step 3 is a
last-resort guess and may be wrong on Comware — that is why it comes last. Comware 7 may also populate the
LLDP-V2 MIB; only the v1 LLDP-MIB is used here (if a device answers only V2, it shows no links — report it).

### Refresh (`netmon.topology.refresh`)
- Devices walked: `enabled` devices that have at least one SNMP sensor (`requires_snmp` type) — ping-only
  devices are skipped. Concurrency 8 (own semaphore), each device a 30 s budget, effective SNMP credentials,
  the shared SNMP client/engine. Per device: local scalars, lldpLocPortTable, lldpRemTable,
  lldpRemManAddrTable, cdpCacheTable (missing tables = no rows, not a failure), and ifName/ifDescr. A device
  counts as **ok** when the lldpLocChassisId GET or any walk succeeded; a timeout/auth failure → failed.
- **Matching** a neighbour row to a device (first rule that gives exactly one device; ties → lowest id):
  1. a management address equals a device `host` (IP text compare after normalisation);
  2. normalised remote chassis id equals a device's `lldp_chassis_id`;
  3. remote sysName equals (case-insensitive) a device `lldp_sys_name`, `name`, or `host`; also with the
     domain stripped (`sw1.lan` ↔ `sw1`).
  Unmatched → upsert a `topology_neighbors` row by chassis id (sys_name, sys_descr, mgmt_address, last_seen).
- The remote port: matched device → resolve `b_if_index` against **that** device's ifName/ifDescr with rule 1/2
  (port id subtype 5/7 or port desc), else NULL; `b_port` = port id or desc text.
- Upsert links (canonical order), `last_seen = now`, `missed_refreshes = 0`, `stale = false`.
- **Stale:** for every non-manual link not seen in this refresh where at least one endpoint device was walked
  **ok and reported LLDP/CDP data** in this refresh (a non-empty lldpLocPortTable, lldpRemTable or
  cdpCacheTable): `missed_refreshes += 1`; `>= 3` → `stale = true`. An endpoint that answers SNMP but has no
  LLDP/CDP data could never report the link, so its successful walk does not count as a miss. Stale links are
  never deleted automatically.
- **Promotion:** a neighbour that now matches a device (rules above) has its links re-pointed to the device
  (duplicates merged, keeping the oldest `first_seen`), its layout row renamed when the device has none, and is
  deleted. Neighbours with no links left are deleted at the end.
- **Startup:** `topology_refreshes` rows still `running` (left by a crash or kill) are marked `failed` with
  `error = 'Interrupted by restart'` and `finished_at = now()` before anything else uses the runner.
- One refresh at a time. Scheduled by a loop (like discovery) every `topology_refresh_min` minutes (first run 2
  minutes after startup); off when 0.

### Dependency suggestions (pure, `netmon.topology.suggest_dependencies(graph, root_device_id)`)
- Graph = non-stale device–device links (manual included). Root = the request's `root_device_id`, else the
  device with the most such links (ties → lowest id).
- BFS from the root; each reached device's suggested parent = its BFS predecessor (ties → the neighbour with
  more links, then lowest id). The root and unreached devices get `null`.
- Nothing is applied automatically; applying goes through the bulk endpoint, which validates cycles.

## [2b-1] Phase 2b-1 migration (`0004`)
File `backend/netmon/migrations/versions/0004_phase2b1.py`, `revision = "0004"`, `down_revision = "0003"`.
Plain PostgreSQL DDL only.

`upgrade()`:
1. Widen checks: `sensors_status_check` (`status` + `unreachable`), `events_old_status_check`,
   `events_new_status_check` (same list), `events_kind_check` (+ `acknowledge`, `maintenance`).
2. `ALTER TABLE groups ADD dependency_mode …, dependency_device_id …, dependency_sensor_id …`.
3. `ALTER TABLE devices ADD dependency_mode, dependency_device_id, dependency_sensor_id, identity jsonb NULL,
   lldp_chassis_id, lldp_sys_name`; index `ix_devices_dependency_device_id`.
4. `ALTER TABLE sensors ADD ack_at, ack_user_id, ack_by, ack_comment, ack_status`.
5. `ALTER TABLE events ADD in_maintenance boolean NOT NULL DEFAULT false`.
6. `ALTER TABLE alert_rules ADD escalation_after_s, escalation_channel_ids, repeat_every_s` (+ checks).
7. `CREATE TABLE alert_state` (+ `ix_alert_state_sensor_id`; includes the **[review H3]** in-flight column
   `sending_since timestamptz NULL` — 0004 is unreleased, so it goes into the same `CREATE TABLE`); copy
   `INSERT INTO alert_state (rule_id, sensor_id, status, problem_since, primary_sent_at, notified_channel_ids)
   SELECT n.rule_id, n.sensor_id, n.status, n.time, n.time, COALESCE((SELECT array_agg(channel_id) FROM alert_rule_channels c WHERE c.rule_id = n.rule_id), '{}') FROM alert_notified n`;
   `DROP TABLE alert_notified`.
8. `CREATE TABLE maintenance_windows` (+ `ix_maintenance_windows_group_id`, `ix_maintenance_windows_device_id`).
9. `ALTER TABLE discovery_results ADD fingerprint, model, classified_by, confidence`;
   `UPDATE discovery_results SET classified_by='snmp', confidence='medium' WHERE snmp_ok`.
10. `CREATE TABLE topology_neighbors, topology_links, topology_layout, topology_refreshes` with
    `ux_topology_links_ends`, `ix_topology_links_b_device_id`, `ix_topology_links_b_neighbor_id`,
    `ux_topology_refreshes_running` (partial).

`downgrade()` (reverse order): drop the topology tables, `maintenance_windows`; recreate `alert_notified` and
copy `alert_state` rows with `status IN ('down','warning') AND cardinality(notified_channel_ids) > 0`, drop
`alert_state`; drop the added columns; `UPDATE sensors SET status='down' WHERE status='unreachable'`,
`UPDATE events SET old_status='down' WHERE old_status='unreachable'` (same for `new_status`),
`DELETE FROM events WHERE kind IN ('acknowledge','maintenance')`; restore the old checks. Settings rows
`timezone`/`topology_refresh_min` are harmless and stay.

---

# **[2b-2]** Phase 2b-2 additions

Scope: the **switch ports view** (port inventory job, MAC table, ARP, reverse DNS, OUI vendors, uplink detection,
health strip) and the **vendor template library** (templates as YAML data files, user overrides, reload,
`verified` / `confidence`, new vendor templates, new sensor type `snmp_walk_count`, small `snmp_custom` /
template additions). All schema changes are in **migration `0005`**
([§ Phase 2b-2 migration](#2b-2-phase-2b-2-migration-0005)). Everything is **additive** to 2b-1: no column
changes meaning, no row is rewritten.

API shapes: [api.md § Phase 2b-2](api.md#2b-2-phase-2b-2-contract). Components and the faceplate parser:
[architecture.md § 11](architecture.md#11-phase-2b-2-switch-ports-view-vendor-template-library).

## [2b-2] Enum changes

| Name | Values |
|---|---|
| `sensor_type` | … 2a/2b-1 values, **[2b-2]** `snmp_walk_count` |
| `skip_reason` | `exists`, `probe_failed`, `snmp_error`, `max_reached`, `no_rows`, **[2b-2]** `not_applicable` |
| **[2b-2]** `inventory_mode` | `auto`, `on`, `off` (for `devices.port_inventory` and `devices.arp_collect`) |
| **[2b-2]** `port_kind` | `physical`, `lag`, `vlan`, `mgmt`, `other` |
| **[2b-2]** `port_state` | `up`, `down`, `admin_down`, `absent` (computed, not stored) |
| **[2b-2]** `port_mode` | `access`, `trunk` |
| **[2b-2]** `duplex` | `full`, `half`, `unknown` |
| **[2b-2]** `poe_detection` | `disabled`, `searching`, `delivering`, `fault`, `test`, `other_fault` |
| **[2b-2]** `connected_kind` | `none`, `client`, `ap`, `switch` (computed) — **[premium]** replaced by `computer`, `phone`, `ap`, `printer`, `camera`, `server`, `switch`, `router`, `unknown` or NULL ([§ Premium](#premium-premium-ui-additions)) |
| **[2b-2]** `uplink_reason` | `neighbor`, `mac_count` (computed) |
| **[2b-2]** `health_category` | `cpu`, `memory`, `temperature`, `poe`, `psu`, `fan` (computed) |
| **[2b-2]** `source_state` | `ok`, `empty`, `error`, `skipped`, `unmapped` |
| **[2b-2]** `template_source` | `builtin`, `user` |
| `confidence` (2b-1) | `high`, `medium`, `low` — now also used per template entry |

`device_class` is **unchanged** (no `firewall` / `ups` class): `router` keeps covering firewalls and
gateways; UPS / BMC templates match by enterprise / sysObjectID, not by class.

## [2b-2] Devices: inventory flags

`devices` gains:

| Column | Type | Constraints |
|---|---|---|
| port_inventory | text | NOT NULL DEFAULT `auto`, CHECK in inventory_mode (`devices_port_inventory_check`) |
| arp_collect | text | NOT NULL DEFAULT `auto`, CHECK in inventory_mode (`devices_arp_collect_check`) |

**Effective class** of a device (used by `auto`, by uplink detection and by the neighbour icon):
`devices.identity.device_class` when `identity` is not null, else `port_inventory_status.detected_class`
(below), else `unknown`.

**Eligibility** (evaluated by the scheduler on every pass, and by the API for `ports_effective` /
`arp_effective`):

| Flag | `on` | `auto` | `off` |
|---|---|---|---|
| ports (`port_inventory`) | device `enabled` | device `enabled` AND ≥ 1 sensor of a `requires_snmp` type AND effective class = `switch` | never |
| ARP (`arp_collect`) | device `enabled` | device `enabled` AND ≥ 1 `requires_snmp` sensor AND effective class = `router` | never |

**Class detection for devices without `identity`** (manually added, or imported before 2b-1): for an `auto`
device with ≥ 1 SNMP sensor whose `identity` is null and whose `detected_at` is null or older than 24 h, the
scheduler GETs `sysDescr.0`, `sysObjectID.0`, `sysName.0` (effective credentials **with the device's own
`retries`**) plus **one GETNEXT with the five `SUBTREE_PROBES` varbinds** (as discovery, so a Check Point
gateway behind the net-snmp Linux sysObjectID is found by the `checkpoint` probe), and runs the pure
`classify()` rules 1–12 (no FreeBSD walk, `snmp_ok = true`). The class is written to
`port_inventory_status.detected_class` / `detected_at`. 10 s budget per device.
**Detection failure** (SNMP error / timeout): the previous `detected_class` is **kept** (only a device that never
had a class gets `unknown`), and `detected_at = now − 23 h` so detection retries in ≈ 1 h; a failure never
demotes a known class. A later identify / import that fills `identity` takes precedence.
`PATCH /api/devices/{id}` clears `detected_at` (and makes the device due) only on a **real change**: `host`
differs from the stored host, or the merged `snmp_credentials` (after secret merging) differ from the stored
credentials. Re-sending unchanged credentials (the device form always sends them) changes nothing.

## [2b-2] `switch_ports` (latest snapshot per port)

One row per ifTable row of an inventoried device. Only the latest snapshot is kept: each **successful** run
upserts every row it saw and deletes the device's rows it did not see.

| Column | Type | Constraints / meaning |
|---|---|---|
| device_id | integer | NOT NULL, FK `devices.id` ON DELETE CASCADE |
| if_index | integer | NOT NULL. PK `(device_id, if_index)` |
| name | varchar(255) | NOT NULL DEFAULT '' — ifName, else ifDescr |
| descr | varchar(255) | NOT NULL DEFAULT '' — ifDescr |
| alias | varchar(255) | NOT NULL DEFAULT '' — ifAlias |
| if_type | integer | NULL — ifType |
| kind | text | NOT NULL CHECK in port_kind (rule below) |
| admin_status | text | NOT NULL — IF-MIB name (`up`, `down`, `testing`, `unknown`, `dormant`, `notPresent`, `lowerLayerDown`), as in `services/snmp_enum.IF_STATUS`; unknown codes → `unknown` |
| oper_status | text | NOT NULL — same names |
| speed_bps | bigint | NULL — ifHighSpeed × 10⁶ when > 0, else ifSpeed when > 0, else NULL |
| duplex | text | NULL CHECK in duplex — dot3StatsDuplexStatus: 1 → `unknown`, 2 → `half`, 3 → `full`; no row → NULL |
| mac | varchar(17) | NULL — ifPhysAddress, `aa:bb:cc:dd:ee:ff`; not 6 octets → NULL |
| last_change_at | timestamptz | NULL — see [last change](#last-change) |
| bridge_port | integer | NULL — dot1dBasePort mapped to this ifIndex |
| pvid | integer | NULL — dot1qPvid of `bridge_port` |
| mode | text | NULL CHECK in port_mode |
| untagged_vlans | integer[] | NOT NULL DEFAULT '{}' — sorted asc |
| tagged_vlans | integer[] | NOT NULL DEFAULT '{}' — sorted asc |
| poe_admin_enabled | boolean | NULL (no PoE row for the port → all `poe_*` NULL) |
| poe_detection | text | NULL CHECK in poe_detection |
| poe_class | smallint | NULL — 0–4 |
| poe_power_w | double precision | NULL — vendor per-port power, see [PoE](#poe-per-port) |
| in_octets / out_octets | numeric(20,0) | NULL — raw counters of this snapshot (HC when available) |
| counter_bits | smallint | NULL — 32 or 64 (which counters the octets are) |
| in_errors / out_errors | bigint | NULL — raw ifInErrors / ifOutErrors |
| in_bps / out_bps | double precision | NULL — rate since the previous snapshot |
| in_errors_delta / out_errors_delta | bigint | NULL — errors since the previous snapshot |
| mac_count | integer | NOT NULL DEFAULT 0 — present learned MACs on this port |
| collected_at | timestamptz | NOT NULL — time of the run that wrote the row |

Index: none beyond the PK.

**`kind`** (pure `netmon.ports.collect.port_kind(if_type, name)`), first match wins:
1. `name` matches `(?i)^(m-gigabitethernet|mgmt|management|oobm|mgmteth|ma\d)` → `mgmt`;
2. `if_type` ∈ {6 ethernetCsmacd, 62 fastEther, 69 fastEtherFX, 117 gigabitEthernet} → `physical`;
3. `if_type` ∈ {161 ieee8023adLag, 54 propMultiplexor} → `lag` (ArubaOS `Trk*`, Comware `Bridge-Aggregation*`;
   medium);
4. `if_type` ∈ {53 propVirtual, 136 l3ipvlan, 135 l2vlan} → `vlan`;
5. else `other`.

**Rates.** With the previous row of the same port (same `counter_bits`):
`Δt = collected_at − previous.collected_at` (seconds, must be > 0); `Δ = octets − previous.octets`; `Δ < 0` with
32 bits → `Δ + 2³²`; `Δ < 0` with 64 bits → rate NULL; `in_bps = Δ × 8 / Δt` (rounded to 1 decimal). No
previous row, a changed `counter_bits`, or a missing counter → NULL. Error deltas: `Δ ≥ 0` → Δ, `Δ < 0` →
NULL (counter reset / 32-bit wrap is not corrected for errors). Counters come from ifHCInOctets/ifHCOutOctets
when that column answered for the port (`counter_bits = 64`), else ifInOctets/ifOutOctets (32).

### Last change
`ifLastChange` (TimeTicks of sysUpTime at the last oper change). With `sysUpTime.0` from the same run:
`ifLastChange = 0` or `ifLastChange > sysUpTime` → NULL; else
`last_change_at = collected_at − (sysUpTime − ifLastChange) / 100 s`. (sysUpTime wraps after 497 days; the
value is then wrong, accepted.)

## [2b-2] `port_macs` (MAC table with first/last seen)

| Column | Type | Constraints / meaning |
|---|---|---|
| id | bigint | PK, GENERATED ALWAYS AS IDENTITY |
| device_id | integer | NOT NULL, FK `devices.id` ON DELETE CASCADE |
| if_index | integer | NOT NULL — the port it was last learned on |
| mac | varchar(17) | NOT NULL — `aa:bb:cc:dd:ee:ff` |
| vlan | integer | NULL — NULL when the FDB came from BRIDGE-MIB (no VLAN) |
| present | boolean | NOT NULL DEFAULT true — in the latest successful FDB read |
| first_seen | timestamptz | NOT NULL — first seen **on this port** |
| last_seen | timestamptz | NOT NULL |

Indexes: `ux_port_macs_key` UNIQUE on `(device_id, mac, COALESCE(vlan, -1))`, `ix_port_macs_mac` on `(mac)`,
`ix_port_macs_mac_prefix` on `(mac varchar_pattern_ops)` (MAC prefix search),
`ix_port_macs_device_if` on `(device_id, if_index)` WHERE `present`.

Write rules for a run whose FDB read succeeded (`sources.fdb` = `ok` or `empty`):
- every learned entry → upsert by key: `present = true`, `last_seen = now`; a new row gets `first_seen = now`; an
  existing row whose `if_index` changed (the MAC moved) gets the new `if_index` and `first_seen = now`;
- every other row of the device with `present = true` → `present = false` (`last_seen` kept);
- `switch_ports.mac_count` = number of present rows per port.
A run whose FDB read failed (`error`) leaves `port_macs` and `mac_count` untouched.
**Retention:** a daily task deletes rows with `present = false AND last_seen < now − port_mac_retention_days`.

## [2b-2] `arp_entries` (MAC → IP from L3 devices)

| Column | Type | Constraints / meaning |
|---|---|---|
| source_device_id | integer | NOT NULL, FK `devices.id` ON DELETE CASCADE |
| ip | varchar(45) | NOT NULL — IPv4 dotted text (IPv6 entries are ignored in 2b-2). PK `(source_device_id, ip)` |
| mac | varchar(17) | NOT NULL |
| if_index | integer | NULL |
| present | boolean | NOT NULL DEFAULT true |
| first_seen, last_seen | timestamptz | NOT NULL (`first_seen` resets when the IP's MAC changes) |

Indexes: `ix_arp_entries_mac` on `(mac)`, `ix_arp_entries_ip` on `(ip)`. Same present/retention rules as
`port_macs` (keyed by IP), using `port_mac_retention_days`.

**MAC → IP** (read side): the present rows for that MAC over all sources; `ip` = the one with the newest
`last_seen` (ties: lowest IP numerically), `ips` = all of them sorted numerically. If none is present, the
newest non-present row is used for `ip` (shown as last known), and `ips` is `[]`.

## [2b-2] `dns_cache` (reverse DNS)

| Column | Type | Constraints |
|---|---|---|
| ip | varchar(45) | PK |
| name | varchar(255) | NULL (NULL = no PTR / lookup failed) |
| resolved_at | timestamptz | NOT NULL |

- Filled **only by the inventory job** (never on an API request), after the ARP read, for IPs of present
  `arp_entries` whose cache row is missing, older than 24 h (name found) or older than 1 h (no name).
- Lookup: `socket.getnameinfo((ip, 0), socket.NI_NAMEREQD)` (system resolver, works on Windows) run in a
  **dedicated module-level `ThreadPoolExecutor(max_workers=8)`** (`loop.run_in_executor(_dns_pool, …)`), never
  the default executor (pysnmp resolves every SNMP target through `loop.getaddrinfo` on the default executor;
  slow PTR lookups there would stall all polling). 2 s timeout, at most 8 concurrent **in total** (one
  module-level `asyncio.Semaphore(8)` shared by all devices), at most 256 lookups per job pass. The trailing dot is stripped; names are lower-cased.
- Off when `settings.reverse_dns = false` (the cache is then not read either: `hostname` is null).
- Test hook: with `NETMON_TEST_MODE=1`, `NETMON_TEST_PTR_FILE` (a JSON object `{"10.0.0.11": "pc.lan"}`)
  replaces the resolver; IPs missing from the file resolve to no name.
- Rows older than 7 days are deleted by the daily task.

## [2b-2] `port_inventory_status`

| Column | Type | Constraints / meaning |
|---|---|---|
| device_id | integer | PK, FK `devices.id` ON DELETE CASCADE |
| last_run_at | timestamptz | NULL — start of the last run (ok or not) |
| last_ok_at | timestamptz | NULL — start of the last run whose ifTable read succeeded |
| duration_ms | integer | NULL |
| error | text | NULL — last failure (`Timeout`, `ifTable not available`, SNMP error text), NULL after an ok run |
| ports | integer | NOT NULL DEFAULT 0 |
| macs | integer | NOT NULL DEFAULT 0 — present `port_macs` rows |
| arp_entries | integer | NOT NULL DEFAULT 0 — present `arp_entries` rows with this device as source |
| sources | jsonb | NOT NULL DEFAULT '{}' — see below |
| detected_class | text | NULL CHECK in device_class |
| detected_at | timestamptz | NULL |

`sources` keys (each a `source_state`): `if_xtable`, `duplex`, `bridge`, `vlans`, `fdb`, `poe`, `arp`, plus
`fdb_mib` (`"q_bridge"` \| `"bridge"` \| null) and `vlan_mib` (`"static"` \| `"current"` \| null). `skipped` =
not attempted (v1 for ifXTable; ARP not enabled; ports not enabled on an ARP-only device). `empty` = the walk
answered with no rows (the MIB is not implemented). `unmapped` = PoE rows exist but could not be mapped to
ifIndexes.

## [2b-2] Settings keys
| Key | Type | Default | Limits | Meaning |
|---|---|---|---|---|
| `port_inventory_min` | int | `10` | `0` (off) or 5–1440 | Interval of the port inventory / ARP job per device |
| `uplink_mac_threshold` | int | `5` | 1–1000 | A port with **more than** this many present MACs is an uplink |
| `port_mac_retention_days` | int | `30` | 1–365 | Retention of non-present `port_macs` / `arp_entries` rows |
| `reverse_dns` | bool | `true` | | Reverse DNS for ARP IPs |

## [2b-2] Port inventory: SNMP data

All walks use the device's effective credentials and the shared SNMP client (`snmp_walk`, per-v3-credential
engines). Walk caps: ifTable/ifXTable/dot1d/dot1q/PoE columns 5000 rows each, FDB and ARP 20000 rows each.
A walk that returns **exactly the cap** is treated as truncated: that source is `error` (the previous data is
kept, a WARNING is logged), so a truncated FDB/ARP never marks the tail `present = false`.

| # | Object | OID | Index | Required | Confidence |
|---|---|---|---|---|---|
| 1 | sysUpTime.0 | `1.3.6.1.2.1.1.3.0` (GET) | scalar | no | high |
| 2 | ifDescr / ifType / ifSpeed / ifPhysAddress / ifAdminStatus / ifOperStatus / ifLastChange | `1.3.6.1.2.1.2.2.1` `.2` `.3` `.5` `.6` `.7` `.8` `.9` | ifIndex | **ifDescr yes** (no rows or an error → run failed) | high |
| 3 | ifInOctets / ifInErrors / ifOutOctets / ifOutErrors | `1.3.6.1.2.1.2.2.1` `.10` `.14` `.16` `.20` | ifIndex | no | high |
| 4 | ifName / ifHCInOctets / ifHCOutOctets / ifHighSpeed / ifAlias | `1.3.6.1.2.1.31.1.1.1` `.1` `.6` `.10` `.15` `.18` | ifIndex | no (skipped on v1) | high |
| 5 | dot3StatsDuplexStatus | `1.3.6.1.2.1.10.7.2.1.19` | dot3StatsIndex = ifIndex | no | high |
| 6 | dot1dBasePortIfIndex | `1.3.6.1.2.1.17.1.4.1.2` | dot1dBasePort | no | high |
| 7 | dot1qPvid | `1.3.6.1.2.1.17.7.1.4.5.1.1` | dot1dBasePort | no | high |
| 8 | dot1qVlanStaticEgressPorts / UntaggedPorts | `1.3.6.1.2.1.17.7.1.4.3.1.2` / `.4` | dot1qVlanIndex | no | high |
| 8b | fallback: dot1qVlanCurrentEgressPorts / UntaggedPorts | `1.3.6.1.2.1.17.7.1.4.2.1.4` / `.5` | dot1qVlanTimeMark.dot1qVlanIndex | used only when 8 has no rows | high |
| 9 | dot1qVlanFdbId | `1.3.6.1.2.1.17.7.1.4.2.1.3` | TimeMark.VlanIndex → FdbId | no | high |
| 10 | dot1qTpFdbPort / dot1qTpFdbStatus | `1.3.6.1.2.1.17.7.1.2.2.1.2` / `.3` | dot1qFdbId.<6 MAC octets> | no | high |
| 10b | fallback: dot1dTpFdbPort / dot1dTpFdbStatus | `1.3.6.1.2.1.17.4.3.1.2` / `.3` | <6 MAC octets> | used only when 10 has no rows | high |
| 11 | pethPsePortAdminEnable / DetectionStatus / PowerClassifications | `1.3.6.1.2.1.105.1.1.1.3` / `.6` / `.10` | pethPsePortGroupIndex.pethPsePortIndex | no | high |
| 12 | ipNetToPhysicalPhysAddress / Type | `1.3.6.1.2.1.4.35.1.4` / `.6` | ifIndex.addrType.addrLen.<addr octets> | ARP sources only | high |
| 12b | fallback: ipNetToMediaPhysAddress / Type | `1.3.6.1.2.1.4.22.1.2` / `.4` | ifIndex.a.b.c.d | used only when 12 gives no IPv4 rows | high |

Vendor notes: **Cisco IOS** keeps the FDB per VLAN (`community@vlan` / v3 context): the MAC table is usually
empty → `sources.fdb = empty` (documented limitation, no context support in 2b-2). **Aruba CX** Q-BRIDGE and
FDB support: medium (the CX sim exercises both fallbacks). **Comware** fdbId ≠ VLAN on some releases: handled by
#9.

### Pure parsers (`netmon.ports.collect`, exhaustively unit-tested)
- **`portlist(octets: bytes) -> set[int]`** (Q-BRIDGE PortList): bit 7 (MSB) of octet 0 = bridge port 1, bit 0
  of octet 0 = port 8, MSB of octet 1 = port 9, … A non-bytes value → empty set.
- **Bridge port → ifIndex:** from #6. When #6 has no rows, bridge port `n` → ifIndex `n` if that ifIndex
  exists (ArubaOS-Switch style; `sources.bridge = empty`).
- **VLANs per port** (bridge port `p`): `untagged_vlans = {v : p ∈ Untagged_v}`,
  `tagged_vlans = {v : p ∈ Egress_v \ Untagged_v}`; `mode = trunk` if `tagged_vlans` ≠ ∅, else `access` if
  `untagged_vlans` ≠ ∅, else NULL. `pvid` = #7 for `p`; when #7 is missing and exactly one untagged VLAN exists,
  that VLAN. Ports without a bridge port: all NULL / empty.
- **FDB** (#10): suffix = `fdbId.m1.m2.m3.m4.m5.m6`; keep rows with status **learned(3)** only; bridge port 0 or
  unmapped → dropped. `vlan` = the VLAN whose dot1qVlanFdbId (#9) equals `fdbId` (lowest VLAN when several);
  when #9 has no rows, `vlan = fdbId`. **Fallback** (#10b): suffix = `m1…m6`, status learned(3) only,
  `vlan = NULL`. Duplicate (mac, vlan) rows → the first by suffix order wins.
- **ARP** (#12): suffix `ifIndex.1.4.a.b.c.d` = IPv4 (addrType 1 = ipv4, length 4); other addrTypes ignored.
  (Some agents omit the length arc: `ifIndex.1.a.b.c.d` is also accepted.) Keep Type ∈ {3 dynamic, 4 static}
  (drop 1 other, 2 invalid, 5 local). MAC must be 6 octets and not `00:00:00:00:00:00` / `ff:ff:ff:ff:ff:ff`.
  **Fallback** (#12b): suffix `ifIndex.a.b.c.d`, Type ∈ {3, 4} (drop 1 other, 2 invalid).
- **MAC text:** 6 octets → lower-case `aa:bb:cc:dd:ee:ff`. **Locally administered** = bit 0x02 of the first
  octet (random/private MACs of phones and VMs).

### PoE per port
- `pethPsePortDetectionStatus`: 1 disabled, 2 searching, 3 delivering (deliveringPower), 4 fault, 5 test,
  6 other_fault. `pethPsePortAdminEnable`: 1 → true, 2 → false. `pethPsePortPowerClassifications`: 1–5 →
  class 0–4.
- **(group, port) → ifIndex** (pure `map_pse_ports(keys, ports)`), first rule that maps every row:
  1. every PSE `port` value is distinct and is the ifIndex of a `physical` port → ifIndex = `port`
     (ArubaOS-Switch standalone; Comware, medium);
  2. else, using the **name tail** of each physical port — member = the first number in the name when the name
     has ≥ 2 numbers, else 1; port number = the last number — (group, port) → the physical port with
     member = `group` and port number = `port` (ArubaOS stacks `2/14`, CX `1/1/14`; medium);
  3. else nothing is mapped and `sources.poe = unmapped`.
- **`poe_power_w`** (per-port power): RFC 3621 has no per-port power column. No vendor OID is used in 2b-2 (the
  architect is not confident about the HP-ICF-POE-MIB / HH3C PSE port power columns) → always NULL. The code
  keeps a table `PORT_POWER_OIDS: dict[str, tuple[str, float]]` (vendor slug → column OID indexed like
  pethPsePortTable, multiplier to W), **empty in 2b-2**; the owner's snmpwalk (architecture § 11.8) fills it.

### Uplinks, neighbours and tile fields (computed on read, pure `netmon.ports.view`)
Inputs: the port row, non-stale `topology_links` of the device, the effective class of linked devices, the
linked interface sensor, `settings.uplink_mac_threshold`.

- **Neighbours of a port**: non-stale links (any source, manual included) where (`a_device_id` = device AND
  (`a_if_index` = if_index OR (`a_if_index` IS NULL AND lower(`a_port`) ∈ {lower(name), lower(descr)}))) or
  the same on the `b_*` side. Sorted: device neighbours before unmanaged neighbours, then link id. The
  **primary neighbour** is the first.
- **is_uplink** = some neighbour is a device whose effective class ∈ {`switch`, `router`, `access_point`}
  (`uplink_reason = neighbor`), else `mac_count > uplink_mac_threshold` (`uplink_reason = mac_count`), else false
  (`uplink_reason = null`).
- **state**: `admin_status = down` → `admin_down`; else `oper_status = up` → `up`; else
  `oper_status = notPresent` → `absent`; else `down`.
- **alert** (never for `admin_down`) = any of the `alert_reasons`, in this order:
  `sensor` (the linked `snmp_interface` sensor is `down` or `warning`), `errors`
  (`in_errors_delta + out_errors_delta > 0`, NULLs as 0), `poe_fault` (`poe_detection` ∈ {`fault`,
  `other_fault`}).
- **connected_kind** (2b-2; **replaced in [premium]**, see [§ Premium UI additions](#premium-premium-ui-additions)): state ≠ `up` → `none`; primary neighbour is a device of class `switch` or `router` →
  `switch`; class `access_point` → `ap`; otherwise → `client` (also for a MAC-count uplink and for unmanaged
  LLDP neighbours such as phones).
- **trunk** = `mode = trunk`.
- **Linked sensor**: the `snmp_interface` sensor of the device with `config.if_index = if_index` (lowest id).
- **MAC list of a port**: present `port_macs` rows sorted by `vlan` (NULL first), then `mac`. Hidden (count
  only) when `is_uplink`. **first_mac** (summary) = the first of the list ordered by (has an IP desc,
  `last_seen` desc, `mac`); null for uplinks.
- **Read cost:** `GET /api/devices/{id}/ports` loads MAC details (ARP/IP, DNS, OUI, monitored device) only for
  ports that are not uplinks (uplink ports need only `mac_count`); the port detail with
  `include_uplink_macs=true` loads them for that port (capped at 1000). The device map used for neighbours is
  built once per request, not per port / search row.

### Health strip (computed on read, pure `netmon.ports.health.categorize(sensor) -> category | None`)
Over the device's sensors, first matching rule wins (regexes case-insensitive, on the sensor **name**):

| # | Rule | Category |
|---|---|---|
| 1 | name `^poe\b` | `poe` |
| 2 | `snmp_custom` and (name `temp\|טמפרטורה` or `config.unit` ∈ {`°C`, `C`}) | `temperature` |
| 3 | type `snmp_cpu`, or type `snmp_custom` and name `\bcpu\b\|מעבד` | `cpu` |
| 4 | type `snmp_memory`, or `snmp_custom` and name `\bmem(ory)?\b\|זיכרון` | `memory` |
| 5 | `snmp_custom` and name `\bfans?\b\|cooling\|מאוורר` | `fan` |
| 6 | `snmp_custom` and name `power supply\|\bpsu\b\|\bpower\b\|ספק כוח` | `psu` |

One item per category that has ≥ 1 sensor, order cpu, memory, temperature, poe, psu, fan:
- `status` = worst (severity) over the category's non-paused sensors (`paused` when all are paused);
- `value`/`unit`: cpu, memory, poe → the max primary-channel `last_value` over sensors whose unit is `%`
  (null if none), unit `%`; temperature → max over sensors with unit `°C`/`C`, unit `°C`; psu, fan → null, `""`;
- `text`: psu, fan, and temperature without a value → `"<n up>/<n total>"`; others `""`;
- `sensor_ids` sorted by id; `primary_sensor_id` = the worst sensor (ties: higher value, then lowest id).
Temperature is checked before cpu/memory so readings named after a component ("Temperature CPU" on Check Point,
"CPU temperature" on MikroTik) land in `temperature`; a status sensor without `temp`/°C such as HPE `CPU Board`
stays `cpu` (2b-2 QA finding #3).
These rules cover the 2b-1 HPE names (`Fan Sensor`, `Power Supply Sensor`, `Over-temperature Sensor`,
`CPU Board`, `PSU 1`, `PoE 1 usage`, …) and the 2b-2 templates. Renamed sensors may leave the strip.

### OUI vendor lookup (`netmon.ports.oui`)
- Data: **`backend/netmon/data/oui.tsv.gz`** (package data). Gzip (deterministic: `mtime=0`) of UTF-8 text,
  sorted by prefix, one line per IEEE **MA-L** assignment: `AABBCC<TAB>Organization Name`. Lines starting with
  `#` are header comments: `# source: https://standards-oui.ieee.org/oui/oui.csv`, `# retrieved: <date>`,
  `# entries: <n>`. Names: whitespace collapsed, trimmed, cut to 64 chars. Expected size ≈ 38 000 lines,
  **≈ 0.4–0.6 MB** gzipped (QA asserts < 1 MB).
- Source and licence: the IEEE Registration Authority public MA-L listing (`oui.csv`), freely downloadable
  from IEEE; it is factual registry data. The same file is redistributed by permissively licensed projects
  (e.g. Python `netaddr`, BSD). The repo's `NOTICE`/README credits "OUI data © IEEE Registration Authority,
  from the public MA-L listing". (Not legal advice: the owner may confirm.) MA-M / MA-S (28/36-bit blocks) are
  **not** included in 2b-2.
- Lookup: first 3 octets → name, else null. Loaded lazily once per process (dict ≈ 4 MB). A locally
  administered MAC returns null vendor (`locally_administered: true` in the API) without a lookup.
- Updates: maintainers run `python backend/scripts/update_oui.py` (stdlib only: urllib, csv, gzip; honours
  `HTTPS_PROXY`), which downloads `oui.csv`, writes the file and prints the entry count. **No runtime
  download.**

## [1.10 fix] Port settings follow a renumbered port

A device can renumber its interfaces (a stack member or module added, a reboot, a stack re-election): the
ifIndex that keyed what the user set on a port then belongs to another port. The **port inventory run** is
the one place that re-points (`netmon.ports.renumber`, called from `netmon.ports.runner` in the run's one
transaction, the device row locked `FOR UPDATE` as before). It compares the previous snapshot (`switch_ports`:
ifIndex → `name`, i.e. ifName, else ifDescr) with the fresh ifTable / ifXTable walk (ifIndex → ifName,
ifDescr), with the rule of the interface sensors (§ `snmp_interface`, "follows its port by name"):

- a port **stays** at its ifIndex when it has no name, or the interface now at that ifIndex answers its name
  (ifName or ifDescr);
- otherwise it **moved** to the one interface that answers the name (ifName first, then ifDescr), when exactly
  one does and no other port of the previous snapshot had the same name;
- a name no interface (or several) answers: today's behaviour (the ifIndex). Nothing moves onto an ifIndex
  whose own port stays there by name, nor onto one two names resolve to.
- No re-pointing when the ifXTable read failed in that run (the snapshot keeps the previous names by ifIndex;
  the next complete run re-points).

The full mapping (old → new ifIndex) is computed first and applied once, so ports that swap indexes or form a
cycle move once each. Re-pointed in that transaction:

| Data | How |
|---|---|
| `port_kind_overrides`, `port_importance_overrides` | the moved ports' rows are taken out, then written at the new ifIndex (a row already at that ifIndex belonged to a port no interface answers any more: the moved port's row replaces it) |
| `topology_links` | `a_if_index` / `b_if_index` of the device's ends (manual links too; `a_port` / `b_port` already hold the name). A topology refresh would re-derive discovered links only, and only at its next run |
| `event_conditions` | the `flap` condition (`key` = ifIndex) of the device's `port_flap` sensor and the ifIndex-keyed Link-down conditions (rules with `key_varbind_oid` = ifIndex) of its `trap` sensor: `key` becomes the new ifIndex |
| `port_flap_episodes` | rows of the old ifIndex recorded under the port's name (`port_name`) get the new ifIndex, so the reports keep its flapping history together; rows of another name at that ifIndex stay |
| previous snapshot (in memory) | counter deltas and oper up/down transitions (flapping input, `port_change` events) compare each port with its own previous row; an ifIndex a port left has no previous row that run |
| flapping tracker (in memory, after commit) | the counted transitions, the flapping state, the alert suppression and the open episode follow the port |

`interface_sensors` (the port list's linked sensor), the sensor of a topology link end (`GET /api/topology`,
`/api/topology/links`), the importance mark's sensor lookup (`netmon.ports.mark_sensor`) and template apply (idempotency key, `remove_unselected_interfaces`) resolve an
`snmp_interface` sensor to the port it follows by name (`services.if_identity`, against the stored inventory or
the apply's own walk), so they are right before the sensor's next poll re-points `config.if_index`.

The run logs one INFO line per device with the moved ports. Running again with the same answer moves nothing.
No schema change in 1.10: the name comes from the previous snapshot. Limits of 1.10 (the first is lifted in
1.11, below): a port missing from a snapshot (its `switch_ports` row deleted, e.g. a stack member down for a
run) and back under a new ifIndex has no previous name, so what is stored on it stays at its old ifIndex; a
device without a port inventory run re-points nothing (its manual topology links keep their ifIndex).

### [1.11] Port settings remembered by name (migration 0054)

What is stored on a port now carries the port's name beside its ifIndex (`if_name`, ifName else ifDescr, as
`switch_ports.name` and `services.if_identity` use it) and, while the port is absent, when it was last seen
(`if_last_seen`): `port_kind_overrides`, `port_importance_overrides`, both ends of `topology_links`
(`a_if_name`, `a_if_last_seen`, `b_…`) and the ifIndex-keyed `event_conditions` (flap, Link-down). The flap
history (`port_flap_episodes.port_name`) already had it. So a port **absent for one or more runs and back
under another ifIndex** gets its settings back, in the run's one transaction, after the 1.10 moves of that run
(`renumber.remembered_moves`, `apply_moves(…, mem)`):

- only a name **no port of the previous snapshot had** (a port seen last run follows the 1.10 rule), that no
  interface answers at the row's own ifIndex now, and that **exactly one** interface answers now (ifName first,
  then ifDescr); the target is no 1.10 move's target, no previous port stays there by name, and no other
  remembered name resolves to it. A missing or non-unique name: today's behaviour (the rows keep their ifIndex
  and stay remembered).
- one row per (device, ifIndex) in the override tables: a row arriving where a row of **another named port**
  stays parks that row (`if_index` negative, `if_last_seen` set: kept, applied to no port, never deleted)
  until its own port is back; a remembered row never replaces an unnamed row (the arrival is refused, it stays).
  A 1.10 move still replaces an unnamed row, as in 1.10. Conditions (a live state, not a setting) are never
  parked: a remembered condition that would displace another stays where it is.
- after the moves (`renumber.refresh_names`, only when the ifXTable read did not fail): an unnamed row at a
  port gets the port's name; a named row whose port answers at its ifIndex has `if_last_seen = NULL`; a named
  row whose port is absent keeps (or gets) `if_last_seen` = the `collected_at` of the last snapshot that had
  it (the run's time when not known). Writes from the UI (`PUT …/ports/{if_index}/kind|importance`) store the
  port's current name; a condition written by the ingest gets `if_name = NULL` and is named by the next run.
- **Nothing stops or starts silently:** a port that is still absent keeps its settings (nothing is deleted);
  `GET /api/devices/{id}/ports` lists them in `remembered` (api.md `RememberedPort`) and the Ports tab says
  "Remembered for ports not seen since an earlier inventory run" with, per port, "not seen since …", what is
  kept and where (an ifIndex another port has now: "it applies there until … is back"; parked: "applied to no
  port until it is back"). The run logs one INFO line per device with the ports re-attached.
- The race is unchanged: the run holds the device row `FOR UPDATE`, the per-port writes `FOR KEY SHARE`; the
  in-memory flapping tracker is re-keyed only for the 1.10 moves (an absent port had no live state).

Limits (kept, by design): a device without a port inventory run re-points nothing (a manual topology link end
on such a device has no name); a port renamed in place (same ifIndex, new name) is shown as remembered under
its old name, and its rows stay at that ifIndex, applying to the renamed port as before.

## [2b-2] New sensor type `snmp_walk_count`
Counts the rows of one table column, and the rows whose integer value is in a set (e.g. "APs up", "VPN tunnels
up", "Wi-Fi clients"). `requires_snmp: true`.

Config:

| Key | Type | Default | Meaning |
|---|---|---|---|
| `oid` | str | **required** | Numeric column OID (same regex as `snmp_custom.oid`, leading dot stripped) |
| `count_values` | int_list | null | Values counted as `matched`; null = every row matches |
| `label` | str | `""` | 0–64 chars |
| `max_rows` | int | `5000` | 1–10000 (walk cap) |

Channels (primary `matched`), unit `#`, no default thresholds: `rows`, `matched`, `unmatched`.

- Walk error/timeout → check failed (message = the SNMP error). No rows → ok, all channels 0.
- An integer value in `count_values` → matched; anything else (other integers, non-integers) → unmatched.
  `count_values = null` → `matched = rows`, `unmatched = 0`.
- `status_message` = `"<label or oid>: <matched> of <rows>"`.
- Idempotency identity: `(type, oid, tuple(sorted(count_values)) | None)`.
- **Template probe rule:** a `probe: true` entry of this type is created only when the probe is ok **and**
  `rows ≥ 1`; otherwise it is skipped `probe_failed` with message `No rows`.
- Default name (API): `Count <oid>`. i18n `sensorType.snmp_walk_count` = "SNMP row count" / "ספירת שורות SNMP".

## [2b-2] `snmp_custom`: `percent_base`
New config key `percent_base`: `"total"` (default, unchanged 2a behaviour: `raw / divisor × 100`) or `"sum"`:
`value = raw / (raw + other) × 100`, where `percent_of_oid` names the *other part* (e.g. free memory next to
used memory, CISCO-MEMORY-POOL has no total column). With `"sum"`: `raw < 0`, `other < 0` or
`raw + other ≤ 0` → ok, no value (as `percent_of_oid` today). The key is stored only when given (absent = `"total"`, so the stored config of existing
sensors is unchanged). `"sum"` without `percent_of_oid` → 422 (loc
`["body","config","percent_base"]`). A PATCH changing the **effective** `percent_base` resets `sensors.state`
(compared normalised: `config.get("percent_base") or "total"` on both sides, so writing `"total"` to a sensor
that had no key is not a change). Not part of the
idempotency identity. `GET /api/sensor-types` lists it as type `enum`, options `["total","sum"]`.

## [2b-2] Template library (data files)

Templates move from `netmon/templates/builtin.py` to YAML files. **Behaviour of the nine 2a/2b-1 templates is
identical** (same entries, order, configs, thresholds, names, priorities, match).

### Format decision: YAML
YAML (PyYAML ≥ 6, **`yaml.safe_load` only**) over JSON because templates are hand-written by maintainers and
users: comments carry the per-OID notes, regexes need no double escaping, value maps can be shared inside a
file with anchors (`&map` / `*map`), and diffs stay readable. New backend dependency `PyYAML>=6.0.1` (wheels for
Windows/Linux/macOS). `.json` files are also accepted (parsed with `json.loads`, same schema) for generated
templates (the later UI editor).

YAML pitfalls the loader **defends against** (the schema below rejects them): unquoted `on`/`off`/`yes`/`no`
become booleans; unquoted `1.3.6.1…` OIDs are strings already but `1.10` would be a float → OIDs must be
strings (quote them: `'1.3.6.1.2.1.1.3.0'`); value-map keys may be YAML ints or strings and are normalised to
decimal strings.

### Locations, precedence
- **Built-in library:** `backend/netmon/templates/library/<vendor>/<id>.yaml` (package data;
  `pyproject.toml` `package-data` gains `templates/library/*/*.yaml` and `data/*.gz`).
  Vendor folders: `generic`, `ubiquiti`, `opnsense`, `hpe`, `aruba`, `checkpoint`, `fortinet`, `cisco`,
  `paloalto`, `mikrotik`, `apc`, `dell`, **[1.8.1]** `mellanox` (`mellanox_onyx`, `nvidia_cumulus`, `sonic`; not
  verified on equipment, sources and certainty per OID in `backend/tests/fixtures/mellanox/README.md`).
- **User directory:** `${NETMON_DATA_DIR}/templates/` (created empty at startup if missing), read recursively,
  files `*.yaml`, `*.yml`, `*.json` (case-insensitive extension), max 200 files, each ≤ 256 KiB.
- A **user template replaces the built-in template with the same id** entirely (`source: "user"`,
  `overrides_builtin: true`). A user file that fails validation does not override (the built-in stays, the
  error is reported).
- The file name stem must equal `id` (`hpe/hpe_comware.yaml` → `hpe_comware`).
- Duplicate ids inside one source: files are processed in sorted relative-path order (forward slashes); the
  first valid one wins, later ones are errors.
- Loaded at startup and by `POST /api/device-templates/reload`. The registry is swapped atomically; a reload
  never touches existing sensors.
- Final list order (API, suggestion): `priority` desc, then `id` asc. (Same order as 2b-1 for the nine
  existing templates.)

### Schema (`schema: 1`)
Unknown keys anywhere → error. "default" = value used when the key is absent.

**Template (top level)**

| Key | Type | Default | Rules |
|---|---|---|---|
| `schema` | int | **required** | must be `1` (else `unsupported schema version: <n>`) |
| `id` | str | **required** | `^[a-z][a-z0-9_]{1,31}$`, equals the file stem |
| `version` | int | `1` | ≥ 1; bumped by the author on every change (informational) |
| `name` | `{en, he}` | **required** | `en` required (1–128 chars); `he` optional, default = `en` |
| `description` | `{en, he}` | `{en:"", he:""}` | ≤ 500 chars each; `he` default = `en` |
| `vendor` | str \| null | null | informational slug |
| `verified` | bool | `false` | true only after a test on real equipment |
| `verified_note` | str | `""` | ≤ 200 chars, e.g. `"2930F WC.16.11, 2026-11"` |
| `requires_snmp` | bool | `false` | |
| `priority` | int | **required** | 0–1000 |
| `match` | rule[] | **required** | 1–20 rules |
| `entries` | entry[] | **required** | 1–100 entries |
| `replaces` | str[] | `[]` | **[template-switch]** generic sensor types this template measures another way: any of `snmp_cpu`, `snmp_memory`, `snmp_disk`, no duplicates, never a type the template has a `sensor` entry for. Applying it offers to delete the device's sensors of these types ([§ Sensors a template replaces](#template-switch-sensors-a-template-replaces)) |

**Match rule** (all keys optional; absent = null = "any", except `requires_snmp` default false). A rule matches
when every non-null field matches; a template matches when any rule matches.

| Key | Type | Matches when |
|---|---|---|
| `device_classes` | device_class[] | result class in list |
| `vendors` | str[] | result vendor in list |
| `requires_snmp` | bool | true → `snmp_ok` |
| `any_open_ports` | int[] | ≥ 1 of them open |
| `enterprises` | int[] | (2b-1) enterprise of sysObjectID in list |
| **[2b-2]** `sys_object_id_prefixes` | str[] | sysObjectID (leading dot stripped) equals a prefix or starts with `prefix + "."` (prefixes: numeric OIDs, no trailing dot) |
| **[2b-2]** `sys_descr_regex` | str | `re.search(regex, sys_descr or "", re.IGNORECASE)` (must compile) |

`suggest()` / `template_matches()` / `rule_matches()` gain the keyword argument `sys_descr: str | None = None`;
`classify.suggest_template()` passes the result's `sys_descr`.

**Entries — common keys** (in addition to the 2a/2b-1 fields)

| Key | Type | Default | Meaning |
|---|---|---|---|
| `kind` | `sensor` \| `snmp_interfaces` \| `snmp_table` | **required** | |
| `confidence` | `high` \| `medium` \| `low` \| null | null | Confidence in the OID(s) of this entry. **Required (non-null) for entries that read a vendor OID** (an OID under `1.3.6.1.4.1.`), i.e. `snmp_custom`/`snmp_walk_count` sensors and `snmp_table`s with a vendor `walk_oid`; null allowed elsewhere. |
| `notes` | str | `""` | ≤ 500 chars, English, shown in the template details (maintainer notes, MIB name) |

**`sensor` entry**: `type` (required, a sensor type), `name` (required `{en, he?}`), `config` (`{}`),
`channels` (`[]`), `interval_s` (null, else 10–86400), `probe` (false), **[2b-2]** `when` (`[]`).
`config` must pass `validate_config(type, config)` and `channels` `validate_channel_overrides`.

**[2b-2] `when`** (sensor entries only): list of `{oid, in, not_in}` (same shape as `snmp_table.filters`, but
`oid` is a complete instance OID). At apply time each OID is GET (one GET for all); the entry is created only
when every value is an integer passing `in`/`not_in`. Otherwise it is skipped with reason **`not_applicable`**,
message `Condition not met: <oid>` (missing OID / SNMP error → also `not_applicable`). Order per entry:
`exists` check → `when` → `probe`. `when` GETs share the apply budget and the per-device probe semaphore.

**`snmp_interfaces` entry**: `oper_up_only` (true), `exclude_if_types` (`[24]`), `include_name_regex` (null),
`exclude_name_regex` (**absent → `IF_EXCLUDE`**, explicit `null` → none), `max` (**required**, 1–1000),
`channels` (`[]`).

**`snmp_table` entry**: `walk_oid` (**required**), `name` (**required**), `config` (**required**; validated as
`snmp_custom` config with a dummy `oid`, without `oid`/`percent_of_oid`/`label`), `label_oid` (null),
`label2_oid` (null), `percent_of_column` (null), `channels` (`[]`), `max` (8, 1–1000), `skip_zero` (false),
`filters` (`[]`), `interval_s` (null).

All OIDs: strings matching `^\.?[0-2](\.\d+){1,127}$` (leading dot stripped). Regexes must compile.
`value_map` keys must be integers (YAML int or decimal string).

The in-memory / API template dict = the 2b-1 dict **plus** `version`, `verified`, `verified_note`, `vendor`,
`source`, `overrides_builtin`, `file` (path relative to its root, forward slashes), entries plus `confidence`,
`notes`, sensor entries plus `when`, rules plus `sys_object_id_prefixes`, `sys_descr_regex`. Absent keys are
filled with their defaults, so every key is always present.

### Load errors
Pure `netmon.templates.library.load_dir(root, source) -> (templates, errors)`; any error rejects the **whole
file** (other files still load). **[1.5.1]** Nesting deeper than 32 levels is rejected explicitly (`invalid YAML: nesting
too deep` / `invalid JSON: nesting too deep`; the deepest built-in template uses 6), because from Python 3.14 the
JSON parser's own depth guard depends on the thread's stack size. The per-file handler also catches `RecursionError`
(same message) and, as a safety net, any other exception
(`invalid value: <exception text>`), so no file can make a reload fail or drop the other user templates. The
size cap (`file too large`, 256 KiB) is checked before reading.

```json
{ "source": "user", "file": "acme/acme_ups.yaml", "template_id": "acme_ups",
  "path": "entries[2].config.value_map", "message": "value_map keys must be integers" }
```

`template_id` is null when the id could not be read; `path` is `""` for file-level errors. Messages (English,
fixed prefixes so tests can match): `invalid YAML: <parser message>` / `invalid JSON: …`, `file too large`,
`too many files` (once, for the files beyond 200), `not a mapping`, `unsupported schema version: <n>`,
`missing key: <key>`, `unknown key: <key>`, `invalid value: <detail>`, `id must match the file name (expected
"<stem>")`, `duplicate id "<id>" (also in <file>)`, `invalid OID: <oid>`, `invalid regex: <detail>`, `unknown
sensor type: <type>`, `invalid config: <validate_config message>`, `invalid channels: <message>`,
`confidence required for vendor OIDs`. The **built-in library must load with zero errors** (a unit test);
at runtime built-in errors are logged at ERROR and reported like user errors.

### Module layout and compatibility
- `netmon/templates/library.py`: schema validation + `load_dir()` (reads files; otherwise pure).
- `netmon/templates/registry.py`: `Registry` (templates sorted, `by_id`, `errors`, `loaded_at`), `reload(rt)`,
  `current()`. Reload is synchronous file I/O run via `asyncio.to_thread`.
- `netmon/templates/builtin.py` keeps the pure helpers `enterprise()`, `rule_matches()`,
  `template_matches()`, `suggest()`, `IF_EXCLUDE`, `SKIP_REASONS` (+ `not_applicable`) and the functions
  `list_templates()` / `get_template(id)` (deep copies from `registry.current()`). `TEMPLATES` stays a
  module-level **list that is updated in place** on every (re)load; `BY_ID` likewise (dict updated in place).
  `TEMPLATE_IDS` (frozenset) is **removed**: `api/discovery.py` validates with `registry.current().by_id`.
  At import, `builtin.py` loads the built-in library (package files only, no user dir) so pure unit tests work
  without a runtime.
- Tests: `test_discovery_units.py::test_templates_data` is **updated** for 2b-2 (the id list gains the new
  templates in the order above; the key sets gain the new keys). All other existing tests stay unchanged and
  must pass. **Identity proof:** before deleting the Python data, a fixture
  `backend/tests/fixtures/templates_2b1.json` is generated from the 2b-1 `builtin.TEMPLATES`; a test asserts that
  the loaded nine templates, with every 2b-2-only key removed, equal the fixture exactly (including order).

### Example file
```yaml
# backend/netmon/templates/library/hpe/hpe_arubaos_switch.yaml
schema: 1
id: hpe_arubaos_switch
version: 2
vendor: hp
verified: false            # flip after the owner's 2b-1 test (architecture § 11.8)
verified_note: ""
name: {en: "HPE ArubaOS-Switch / ProCurve", he: "מתג HPE ArubaOS"}
description:
  en: "Ping, system, CPU, memory, hardware health, PoE and active ports"
  he: "פינג, מערכת, מעבד, זיכרון, תקינות חומרה, PoE ופורטים פעילים"
requires_snmp: true
priority: 50
match:
  - {device_classes: [switch], requires_snmp: true, enterprises: [11]}
entries:
  - {kind: sensor, type: ping, name: {en: Ping, he: פינג}}
  - {kind: sensor, type: snmp_system, name: {en: System, he: מערכת}}
  - kind: sensor
    type: snmp_custom
    name: {en: CPU, he: מעבד}
    config: {oid: '1.3.6.1.4.1.11.2.14.11.5.1.9.6.1.0', value_type: gauge, unit: '%', label: CPU}
    channels: [{key: value, warning_max: 80, down_max: 95}]
    probe: true
    confidence: high
    notes: "hpSwitchCpuStat (STATISTICS-MIB). May be absent on OfficeConnect 1820/1920S."
  - kind: snmp_table
    walk_oid: '1.3.6.1.4.1.11.2.14.11.1.2.6.1.4'      # hpicfSensorStatus
    label_oid: '1.3.6.1.4.1.11.2.14.11.1.2.6.1.7'     # hpicfSensorDescr
    name: {en: '{label}', he: '{label}'}
    config:
      value_type: enum
      value_map: &hpicf
        1: {status: warning, text: unknown}
        2: {status: down, text: bad}
        3: {status: warning, text: warning}
        4: {status: up, text: good}
      value_map_default: warning
    filters: [{oid: '1.3.6.1.4.1.11.2.14.11.1.2.6.1.4', not_in: [5]}]
    max: 16
    interval_s: 300
    confidence: medium
  # … memory, PoE ×3, snmp_interfaces exactly as in 2b-1 …
  - {kind: snmp_interfaces, oper_up_only: true, exclude_if_types: [1, 24, 53, 131, 136], max: 52}
```

### Converted templates (identical behaviour)
| id | file | verified |
|---|---|---|
| `generic_ping` | `generic/generic_ping.yaml` | true (no OIDs) |
| `http_server` | `generic/http_server.yaml` | true (no OIDs) |
| `generic_snmp` | `generic/generic_snmp.yaml` | true (standard MIBs) |
| `nas_server` | `generic/nas_server.yaml` | false |
| `printer` | `generic/printer.yaml` | false |
| `unifi_ap` | `ubiquiti/unifi_ap.yaml` | false |
| `opnsense` | `opnsense/opnsense.yaml` | false |
| `hpe_arubaos_switch` | `hpe/hpe_arubaos_switch.yaml` | false (until the owner confirms) |
| `hpe_comware` | `hpe/hpe_comware.yaml` | false (until the owner confirms) |

Confidence values for the converted vendor rows are the ones in the 2b-1 tables (`medium-high` → `medium`).

## [2b-2] Classification changes
- **Vendor table additions:**

  | Enterprise | Vendor slug | Default class (rule 10) | Confidence | Notes |
  |---|---|---|---|---|
  | 232 | hp | server | high | Compaq/HPE server management (iLO, Insight agents) |
  | 2620 | checkpoint | router | high | Check Point (Gaia) |

- **Subtree probe addition:** `checkpoint` = `1.3.6.1.4.1.2620.1.6` (svn MIB; present on every Gaia gateway,
  also when sysObjectID is the net-snmp Linux OID). The probe GETNEXT carries five varbinds.
- **New rule 9a** (after rule 9, before rule 10): enterprise 2620 **or** probe `checkpoint` → `router` /
  `checkpoint`. `classified_by = snmp`, `confidence = high` (like rules 1–10).
- **Fingerprint rule F23a** (after F23): T or M `check point|gaia portal|\bgaia\b` → router / checkpoint,
  medium. Markers gain `check point`, `gaia`.
- Rule 10's switch regex is unchanged (Aruba CX `Swch` in sysDescr is covered by enterprise 47196's default
  class `switch`).
- **Rule 10 exception for enterprise 14823 (Aruba Wi-Fi)**, evaluated in rule 10 **before** the switch regex
  (the regex's `arubaos` would otherwise turn every Instant AP / controller into a switch): sysDescr matches
  `(?i)\(MODEL:\s*S\d{4}|\bswitch\b` (Mobility Access Switch S1500/S2500/S3500) → `switch` / `aruba`; else →
  `access_point` / `aruba` (Instant / AOS10 APs `MODEL: 515`, `IAP-…`; Mobility Controllers `MODEL:
  Aruba7010…`, no controller class). Rule number 10, confidence medium. Unit vectors: `ArubaOS (MODEL: 515),
  Version 8.10.0.6` → access_point; `ArubaOS (MODEL: Aruba7010-US), Version 8.7.1.0` → access_point;
  `ArubaOS (MODEL: S2500-24P), Version 7.4` → switch. Class detection (§ Devices: inventory flags) uses the
  same rule.

### [1.8.1] Mellanox / NVIDIA switches
- **Vendor table additions:** `33049` → `mellanox` / `switch`, `40310` → `nvidia` / `switch` (Cumulus Linux's
  default sysObjectID).
- **New rule 9b** (after 9a, before rule 10; reported as rule 10, confidence high): sysDescr
  `(?i)SONiC Software Version|\bSONiC\.\d` → `switch` / `sonic`; sysDescr `(?i)Cumulus Linux|\bSMP
  Cumulus\b|-cl-\d+-(amd64|arm64|armhf)\b|\+cl\d+\.\d` → `switch` / `nvidia`. Both OSes may answer the Net-SNMP
  Linux sysObjectID (`1.3.6.1.4.1.8072.3.2.10`), which rule 11 would class as `server`.
- **Rule 10 exception for enterprise 33049:** only sysObjectIDs under `1.3.6.1.4.1.33049.1.1.1.` (MELLANOX-PRODUCTS-MIB
  switchXFamily: every Ethernet and InfiniBand switch model) or a sysDescr matching `(?i)\bOnyx\b|MLNX-?OS|,SWv\d`
  take rule 10. Other 33049 devices (UFM `.1.1.2`, NEO `.1.1.3` appliances) skip rule 10 and fall through to
  rules 11/12 (class unchanged, vendor `mellanox`).
- No model extraction (the model patterns read fingerprints only); the Onyx model is the last arc of the
  sysObjectID, the SONiC model the `HwSku` in sysDescr.
- Regression: `backend/tests/test_classification_golden.py` (559 inputs classified before this change: no class
  or rule changes).

## [2b-2] New vendor templates

All ship `verified: false`. Priority **50** (like the HPE templates; the enterprise/sysObjectID rules do not
overlap, and 50 beats `nas_server` 40 and `generic_snmp` 20). Every vendor row is `probe: true`, a `when`
condition, or an `snmp_table` (no rows → `no_rows`), so missing objects never create sensors. Confidence as in
2b-1: **high** = matches the published MIB as far as the architect knows; **medium** = believed correct, verify;
**low** = unsure (expect corrections). Thresholds are generic defaults.

Shared value maps (YAML anchors inside each file):

- `CONDITION_MAP` (CPQ* condition): `1 warning other`, `2 up ok`, `3 warning degraded`, `4 down failed`; default `warning`.
- `DELL_STATUS_MAP` (ObjectStatusEnum): `1 warning other`, `2 warning unknown`, `3 up ok`, `4 warning nonCritical`, `5 down critical`, `6 down nonRecoverable`; default `warning`.
- `CISCO_ENVMON_MAP` (CiscoEnvMonState): `1 up normal`, `2 warning warning`, `3 down critical`, `4 down shutdown`, `6 down notFunctioning`; default `warning` (`5 notPresent` is filtered).
- `ENTITY_SENSOR_MAP` (EntitySensorStatus): `1 up ok`, `2 warning unavailable`, `3 down nonoperational`; default `warning`.

`IFX` below = `snmp_interfaces` with `oper_up_only: true`, `exclude_if_types: [1, 24, 53, 131, 136]`,
IF_EXCLUDE; `max` as stated.

### `aruba_cx` — Aruba CX switch (`aruba/aruba_cx.yaml`)
Match: `requires_snmp`, `enterprises [47196]`. Name en "Aruba CX switch" / he "מתג Aruba CX".
**ARUBAWIRED-\* MIBs are not used**: the architect is not confident about their column layout and value types;
the template uses standard MIBs only and is completed after the owner's snmpwalk (§ 11.8).

| # | Entry | Details | Confidence |
|---|---|---|---|
| 1–2 | Ping, System | | |
| 3 | CPU Load (`snmp_cpu`, probe) | HOST-RESOURCES / UCD (generic) | **low** (CX support unknown) |
| 4 | Memory (`snmp_memory`, probe) | generic | **low** |
| 5 | `Temperature {label}` (`snmp_table`) | walk entPhySensorValue `1.3.6.1.2.1.99.1.1.1.4`, label entPhysicalName `1.3.6.1.2.1.47.1.1.1.1.7`, `filters [{oid: 1.3.6.1.2.1.99.1.1.1.1, in: [8]}]` (type celsius), gauge `°C`, 65/80, max 16 | MIB high; CX support **medium**; scale/precision (`.2`/`.3`) ignored (low) |
| 6 | `{label} status` (`snmp_table`) | walk entPhySensorOperStatus `1.3.6.1.2.1.99.1.1.1.5`, label entPhysicalName, enum `ENTITY_SENSOR_MAP`, max 32, interval 300 | MIB high; CX support **medium** |
| 7–9 | PoE usage / power / budget | identical to `hpe_arubaos_switch` rows 6–8 | high |
| 10 | IFX max 52 | | high |

### `aruba_wifi` — Aruba Instant / Mobility Controller (`aruba/aruba_wifi.yaml`)
Match: `requires_snmp`, `enterprises [14823]`. Name "Aruba Wi-Fi (Instant / controller)" / "Aruba Wi-Fi
(Instant / בקר)". One template for both product lines: every row is probed, so the MIB that answers wins
(Instant virtual controller: AI-AP-MIB `1.3.6.1.4.1.14823.2.3.3.1`; Mobility Controller: WLSX-WLAN-MIB /
WLSX-SWITCH-MIB `1.3.6.1.4.1.14823.2.2.1`). Poll the **Instant virtual controller IP** (it answers for the
cluster).

| # | Entry | Details | Confidence |
|---|---|---|---|
| 1–2 | Ping, System | | |
| 3 | CPU Load, Memory (generic, probe) | | low |
| 4 | `APs up` (`snmp_walk_count`, probe) | Instant aiAPStatus `1.3.6.1.4.1.14823.2.3.3.1.2.1.1.11`, `count_values [1]` (up(1), down(2)), label `APs up`, channel `unmatched` warning_max 0 | MIB root medium; column **low** |
| 5 | `AP {label}` (`snmp_table`) | walk aiAPStatus `…2.1.1.11`, label aiAPName `…2.1.1.2`, enum `{1 up "up", 2 down "down"}` default warning, max 64, interval 300 | **low** |
| 6 | `Wi-Fi clients` (`snmp_walk_count`, probe) | Instant aiClientIPAddress `1.3.6.1.4.1.14823.2.3.3.1.2.4.1.3`, `count_values` null (counts clients; a non-index column, since the MAC index column `…4.1.1` may be not-accessible) | **low** |
| 7 | `APs up` (`snmp_walk_count`, probe) | controller wlanAPStatus `1.3.6.1.4.1.14823.2.2.1.5.2.1.4.1.19`, `count_values [1]`, `unmatched` warning_max 0 | **low** |
| 8 | `AP {label}` (`snmp_table`) | walk wlanAPStatus `…5.2.1.4.1.19`, label wlanAPName `…5.2.1.4.1.3`, same enum, max 64, interval 300 | **low** |
| 9 | `Wi-Fi clients` (`snmp_custom` gauge, probe) | wlsxSwitchTotalNumStationsAssociated `1.3.6.1.4.1.14823.2.2.1.1.3.2.0`, unit `clients` | **low** |
| 10 | IFX max 8 | | high |

Rows 4 and 7 have different OIDs, so both are idempotent separately; on a given device only one family answers.
**Clients per AP is not included** (the architect is not confident about the AI-AP-MIB radio table columns);
it is added after the owner's snmpwalk.

### `checkpoint_gaia` — Check Point Gaia firewall (`checkpoint/checkpoint_gaia.yaml`)
Match: `requires_snmp`, `vendors [checkpoint]`; and `requires_snmp`, `enterprises [2620]`. Name "Check Point
Gaia firewall" / "חומת אש Check Point Gaia". CHECKPOINT-MIB root `1.3.6.1.4.1.2620`.

| # | Entry | Details | Confidence |
|---|---|---|---|
| 1–2 | Ping, System | | |
| 3 | `CPU` (`snmp_custom` gauge, probe) | procUsage `1.3.6.1.4.1.2620.1.6.7.2.4.0`, `%`, 80/95 | medium-high → `medium` |
| 4 | `Memory` (`snmp_custom` gauge, probe) | memActiveReal64 `1.3.6.1.4.1.2620.1.6.7.4.4.0`, `percent_of_oid` memTotalReal64 `…7.4.3.0`, `%`, 85/95 | medium |
| 5 | `Concurrent connections` (gauge, probe) | fwNumConn `1.3.6.1.4.1.2620.1.1.25.3.0`, unit `conn` | **high** |
| 6 | `Connection table usage` (gauge, probe) | fwNumConn with `percent_of_oid` fwConnTableLimit `1.3.6.1.4.1.2620.1.1.25.10.0`, `%`, 80/95. Limit 0 ("automatic") → no value (ok) | medium |
| 7 | `ClusterXL state` (`snmp_custom` string, no `expected`) | haState `1.3.6.1.4.1.2620.1.5.6.0` (`active`, `standby`, …), label `ClusterXL`; `when [{oid: 1.3.6.1.4.1.2620.1.5.2.0, in: [1]}]` (haInstalled) | haState **high**; haInstalled = 1 on members **medium** |
| 8 | `ClusterXL status` (`snmp_custom` enum) | haStatCode `1.3.6.1.4.1.2620.1.5.101.0`, map `{0 up OK, 1 warning warning, 2 down problem}`, default `down`; same `when`; interval 60 | **low-medium** → `low` |
| 9 | `VPN tunnels up` (`snmp_walk_count`, probe) | tunnelState `1.3.6.1.4.1.2620.500.9002.1.3`, `count_values [3]` (active(3); destroy(4), idle(129), phase1(130), down(131), init(132)), `unmatched` warning_max 0. Lists **permanent tunnels** only | **low** |
| 10 | `Temperature {label}` (`snmp_table`) | walk tempertureSensorValue `1.3.6.1.4.1.2620.1.6.7.8.1.1.3` (DisplayString, parsed as number), label `…8.1.1.2`, gauge `°C`, 70/85, max 16 | medium (appliances only; VMs → `no_rows`) |
| 11 | `{label}` fans (`snmp_table`) | walk fanSpeedSensorStatus `1.3.6.1.4.1.2620.1.6.7.8.2.1.6`, label `…8.2.1.2`, enum `{0 up normal, 1 down abnormal, 2 warning unknown}`, default warning, max 16, interval 300 | **low-medium** → `low` |
| 12 | `Power supply {label}` (`snmp_table`) | walk powerSupplyStatus `1.3.6.1.4.1.2620.1.6.7.9.1.1.2` (DisplayString), label powerSupplyIndex `…9.1.1.1`, `value_type: string`, `expected: "Up"`, `match: equals`, max 8, interval 300 | medium |
| 13 | Disk `/` (`snmp_disk`, probe) | HOST-RESOURCES | high |
| 14 | Disk `/var/log` (`snmp_disk`, probe) | Gaia log partition | high |
| 15 | IFX max 32 | | high |

### `fortinet_fortigate` (`fortinet/fortinet_fortigate.yaml`)
Match: `requires_snmp`, `enterprises [12356]`. FORTINET-FORTIGATE-MIB `1.3.6.1.4.1.12356.101`.

| # | Entry | Details | Confidence |
|---|---|---|---|
| 1–2 | Ping, System | | |
| 3 | `CPU` (gauge, probe) | fgSysCpuUsage `1.3.6.1.4.1.12356.101.4.1.3.0`, `%`, 80/95 | high |
| 4 | `Memory` (gauge, probe) | fgSysMemUsage `…101.4.1.4.0`, `%`, 85/95 | high |
| 5 | `Sessions` (gauge, probe) | fgSysSesCount `…101.4.1.8.0`, unit `sessions` | high |
| 6 | `Disk` (gauge, probe) | fgSysDiskUsage `…101.4.1.6.0` `percent_of_oid` fgSysDiskCapacity `…101.4.1.6.0`, `%`, 85/95 (capacity 0 → no value) | high |
| 7 | `HA mode` (enum, probe) | fgHaSystemMode `1.3.6.1.4.1.12356.101.13.1.1.0`, `{1 up standalone, 2 up active-active, 3 up active-passive}` | high |
| 8 | `HA sync {label}` (`snmp_table`) | walk fgHaStatsSyncStatus `1.3.6.1.4.1.12356.101.13.2.1.1.12`, label fgHaStatsHostname `…13.2.1.1.11`, enum `{0 warning unsynchronized, 1 up synchronized}`, max 8 | medium |
| 9 | `VPN tunnels up` (`snmp_walk_count`, probe) | fgVpnTunEntStatus `1.3.6.1.4.1.12356.101.12.2.2.1.20`, `count_values [2]` (down(1), up(2)), `unmatched` warning_max 0 | medium |
| 10 | IFX max 32 | | high |

### `cisco_ios` — Cisco IOS / IOS-XE (`cisco/cisco_ios.yaml`)
Match: `requires_snmp`, `enterprises [9]`.

| # | Entry | Details | Confidence |
|---|---|---|---|
| 1–2 | Ping, System | | |
| 3 | `CPU {index}` (`snmp_table`) | walk cpmCPUTotal5minRev `1.3.6.1.4.1.9.9.109.1.1.1.1.8`, `%`, 80/95, max 8 | high |
| 4 | `Memory {label}` (`snmp_table`) | walk ciscoMemoryPoolUsed `1.3.6.1.4.1.9.9.48.1.1.1.5`, `percent_of_column` ciscoMemoryPoolFree `…48.1.1.1.6`, config `percent_base: sum`, label ciscoMemoryPoolName `…48.1.1.1.2`, `%`, 85/95, max 4 | high (IOS); IOS-XE pools medium |
| 5 | `Temperature {label}` (`snmp_table`) | walk ciscoEnvMonTemperatureStatusValue `1.3.6.1.4.1.9.9.13.1.3.1.3`, label `…13.1.3.1.2`, `skip_zero`, `°C`, 65/80, max 16 | high |
| 6 | `{label}` temperature state | walk ciscoEnvMonTemperatureState `…13.1.3.1.6`, label `…3.1.2`, enum `CISCO_ENVMON_MAP`, filter `not_in [5]`, max 16, interval 300 | high |
| 7 | `{label}` fan | walk ciscoEnvMonFanState `…13.1.4.1.3`, label `…4.1.2`, same map/filter, max 16, interval 300 | high |
| 8 | `{label}` power supply | walk ciscoEnvMonSupplyState `…13.1.5.1.3`, label `…5.1.2`, same map/filter, max 8, interval 300 | high |
| 9 | IFX max 52 | | high |

### `paloalto_panos` (`paloalto/paloalto_panos.yaml`)
Match: `requires_snmp`, `enterprises [25461]`.

| # | Entry | Details | Confidence |
|---|---|---|---|
| 1–2 | Ping, System | | |
| 3 | `CPU {index}` (`snmp_table`) | walk hrProcessorLoad `1.3.6.1.2.1.25.3.3.1.2`, `%`, 80/95, max 4 (management/data plane rows) | MIB high; row meaning medium |
| 4 | `Session utilization` (gauge, probe) | panSessionUtilization `1.3.6.1.4.1.25461.2.1.2.3.1.0`, `%`, 80/95 | high |
| 5 | `Active sessions` (gauge, probe) | panSessionActive `…25461.2.1.2.3.3.0`, unit `sessions` | high |
| 6 | `HA state` (string, probe) | panSysHAState `…25461.2.1.2.1.11.0`, label `HA` | medium |
| 7 | `HA peer state` (string, probe) | panSysHAPeerState `…25461.2.1.2.1.12.0`, label `HA peer` | medium |
| 8 | IFX max 32 | | high |

### `mikrotik_routeros` (`mikrotik/mikrotik_routeros.yaml`)
Match: `requires_snmp`, `enterprises [14988]`. MIKROTIK-MIB `1.3.6.1.4.1.14988.1.1.3` (health).

| # | Entry | Details | Confidence |
|---|---|---|---|
| 1–4 | Ping, System, CPU Load (probe), Memory (probe) | HOST-RESOURCES | high |
| 5 | `Temperature` (gauge, probe) | mtxrHlTemperature `1.3.6.1.4.1.14988.1.1.3.10.0`, multiplier 0.1, `°C`, 60/75 | medium (absent on many RouterOS 7 models) |
| 6 | `CPU temperature` (gauge, probe) | mtxrHlProcessorTemperature `…1.1.3.11.0`, ×0.1, `°C`, 70/85 | medium |
| 7 | `Voltage` (gauge, probe) | mtxrHlVoltage `…1.1.3.8.0`, ×0.1, unit `V` | medium |
| 8 | `{label}` temperature (`snmp_table`) | walk mtxrGaugeValue `1.3.6.1.4.1.14988.1.1.3.100.1.3`, label mtxrGaugeName `…100.1.2`, filter mtxrGaugeUnit `…100.1.4` `in [1]` (celsius), `°C`, 70/85, max 8 | medium (RouterOS ≥ 6.47 / 7) |
| 9 | `{label}` voltage | same walk, filter `in [3]` (dV), ×0.1, `V`, max 8 | medium |
| 10 | `{label}` fan | same walk, filter `in [2]` (rpm), unit `rpm`, max 8 | medium |
| 11 | IFX max 32 | | high |

Rows 5–7 and 8–10 may both exist on some models (different OIDs → duplicates of the same reading); accepted for
an unverified template.

### `apc_ups` — APC UPS (`apc/apc_ups.yaml`)
Match: `requires_snmp`, `enterprises [318]`. PowerNet-MIB `1.3.6.1.4.1.318.1.1.1`. No interfaces.

| # | Entry | Details | Confidence |
|---|---|---|---|
| 1–2 | Ping, System | | |
| 3 | `Battery capacity` (gauge, probe) | upsAdvBatteryCapacity `1.3.6.1.4.1.318.1.1.1.2.2.1.0`, `%`, **warning_min 50 / down_min 20** | high |
| 4 | `Runtime remaining` (gauge, probe) | upsAdvBatteryRunTimeRemaining `…1.1.1.2.2.3.0` (TimeTicks), multiplier `0.0001666667` (→ minutes), unit `min`, **warning_min 15 / down_min 5** | high |
| 5 | `Output load` (gauge, probe) | upsAdvOutputLoad `…1.1.1.4.2.3.0`, `%`, 80/95 | high |
| 6 | `Output status` (enum, probe, interval 30) | upsBasicOutputStatus `…1.1.1.4.1.1.0`: `1 warning unknown`, `2 up on line`, **`3 down on battery`**, `4 warning smart boost`, `5 warning timed sleeping`, `6 warning software bypass`, `7 down off`, `8 warning rebooting`, `9 warning switched bypass`, `10 down hardware failure bypass`, `11 down sleeping until power return`, `12 warning smart trim`, `13 up eco mode`, `14 warning hot standby`, `15 warning battery test`; default warning | high (1–12), medium (13–15) |
| 7 | `Battery status` (enum, probe) | upsBasicBatteryStatus `…1.1.1.2.1.1.0`: `1 warning unknown`, `2 up normal`, `3 down low`, `4 down fault`; default warning | high |
| 8 | `Battery replacement` (enum, probe, interval 3600) | upsAdvBatteryReplaceIndicator `…1.1.1.2.2.4.0`: `1 up ok`, `2 warning replace battery`; default warning | high |
| 9 | `Battery temperature` (gauge, probe) | upsAdvBatteryTemperature `…1.1.1.2.2.2.0`, `°C`, 40/50 | high |

"Alerting defaults" = these thresholds/maps: on battery → sensor `down` → the global alert rules notify.

### `hpe_ilo` — HPE iLO / ProLiant (`hpe/hpe_ilo.yaml`)
Match: `requires_snmp`, `enterprises [232]`; and `requires_snmp`, `sys_descr_regex: 'Integrated Lights-Out|\biLO ?\d'`.

| # | Entry | Details | Confidence |
|---|---|---|---|
| 1–2 | Ping, System | | |
| 3 | `Server health` (enum, probe) | cpqHeMibCondition `1.3.6.1.4.1.232.6.1.3.0`, `CONDITION_MAP` | high |
| 4 | `Power supply {index}` (`snmp_table`) | walk cpqHeFltTolPowerSupplyCondition `1.3.6.1.4.1.232.6.2.9.3.1.4`, filter cpqHeFltTolPowerSupplyPresent `…9.3.1.3` `in [3]`, `CONDITION_MAP`, max 8, interval 300 | medium |
| 5 | `Fan {index}` (`snmp_table`) | walk cpqHeFltTolFanCondition `1.3.6.1.4.1.232.6.2.6.7.1.9`, filter cpqHeFltTolFanPresent `…6.7.1.4` `in [3]`, `CONDITION_MAP`, max 16, interval 300 | medium |
| 6 | `Temperature {index}` (`snmp_table`) | walk cpqHeTemperatureCelsius `1.3.6.1.4.1.232.6.2.6.8.1.4`, `skip_zero`, gauge `°C`, no thresholds (server-specific), max 32 | medium |
| 7 | `Disk {index}` (`snmp_table`) | walk cpqDaPhyDrvCondition `1.3.6.1.4.1.232.3.2.5.1.1.37`, `CONDITION_MAP`, max 32, interval 300 | medium (Smart Array) |
| 8 | Web `https://{host}/` (`http`, `verify_tls: false`, probe) | | |

### `dell_idrac` — Dell iDRAC (`dell/dell_idrac.yaml`)
Match: `requires_snmp`, `sys_object_id_prefixes ['1.3.6.1.4.1.674.10892.5']`; and `requires_snmp`,
`enterprises [674]`, `sys_descr_regex: 'idrac'`. IDRAC-MIB-SMIv2 `1.3.6.1.4.1.674.10892.5`.

| # | Entry | Details | Confidence |
|---|---|---|---|
| 1–2 | Ping, System | | |
| 3 | `System status` (enum, probe) | globalSystemStatus `1.3.6.1.4.1.674.10892.5.2.1.0`, `DELL_STATUS_MAP` | high |
| 4 | `{label}` power supply | walk powerSupplyStatus `1.3.6.1.4.1.674.10892.5.4.600.12.1.5`, label powerSupplyLocationName `…600.12.1.8`, `DELL_STATUS_MAP`, max 8, interval 300 | medium |
| 5 | `{label}` fan | walk coolingDeviceStatus `…5.4.700.12.1.5`, label coolingDeviceLocationName `…700.12.1.8`, `DELL_STATUS_MAP`, max 16, interval 300 | medium |
| 6 | `{label}` (temperature) | walk temperatureProbeReading `…5.4.700.20.1.6`, ×0.1, label temperatureProbeLocationName `…700.20.1.8`, `skip_zero`, `°C`, no thresholds, max 16 | medium |
| 7 | `Disk {label}` | walk physicalDiskComponentStatus `1.3.6.1.4.1.674.10892.5.5.1.20.130.4.1.24`, label physicalDiskName `…130.4.1.2`, `DELL_STATUS_MAP`, max 32, interval 300 | medium |
| 8 | Web `https://{host}/` (`http`, `verify_tls: false`, probe) | | |

Final library order (priority desc, id asc): `opnsense` (90), `unifi_ap` (80), `printer` (60), `apc_ups`,
`aruba_cx`, `aruba_wifi`, `checkpoint_gaia`, `cisco_ios`, `dell_idrac`, `fortinet_fortigate`,
`hpe_arubaos_switch`, `hpe_comware`, `hpe_ilo`, `mikrotik_routeros`, `paloalto_panos` (50), `nas_server` (40),
`generic_snmp` (20), `http_server` (10), `generic_ping` (0).

## [2b-2] Phase 2b-2 migration (`0005`)
File `backend/netmon/migrations/versions/0005_phase2b2.py`, `revision = "0005"`, `down_revision = "0004"`.
Plain PostgreSQL DDL only (no Timescale calls; none of the new tables is a hypertable).

`upgrade()`:
1. `ALTER TABLE sensors DROP CONSTRAINT IF EXISTS sensors_type_check`, re-add with the 10 types of 0003 +
   `'snmp_walk_count'`.
2. `ALTER TABLE devices ADD COLUMN port_inventory text NOT NULL DEFAULT 'auto' CONSTRAINT
   devices_port_inventory_check CHECK (port_inventory IN ('auto','on','off'))`; same for `arp_collect`
   (`devices_arp_collect_check`).
3. `CREATE TABLE switch_ports (…)` with `PRIMARY KEY (device_id, if_index)` and the checks
   `switch_ports_kind_check`, `switch_ports_duplex_check`, `switch_ports_mode_check`,
   `switch_ports_poe_detection_check`, `switch_ports_counter_bits_check` (`IN (32,64)`),
   `switch_ports_poe_class_check` (`BETWEEN 0 AND 4`).
4. `CREATE TABLE port_macs (…)`; `CREATE UNIQUE INDEX ux_port_macs_key ON port_macs (device_id, mac,
   (COALESCE(vlan, -1)))`; `CREATE INDEX ix_port_macs_mac ON port_macs (mac)`; `CREATE INDEX
   ix_port_macs_mac_prefix ON port_macs (mac varchar_pattern_ops)` (prefix search, any collation); `CREATE INDEX
   ix_port_macs_device_if ON port_macs (device_id, if_index) WHERE present`.
5. `CREATE TABLE arp_entries (…, PRIMARY KEY (source_device_id, ip))`; `ix_arp_entries_mac`, `ix_arp_entries_ip`.
6. `CREATE TABLE dns_cache (…)`.
7. `CREATE TABLE port_inventory_status (…)` with `port_inventory_status_detected_class_check` (the 8
   device classes).

`downgrade()` (reverse order): drop `port_inventory_status`, `dns_cache`, `arp_entries`, `port_macs`,
`switch_ports`; `ALTER TABLE devices DROP COLUMN arp_collect, DROP COLUMN port_inventory`;
`DELETE FROM sensors WHERE type = 'snmp_walk_count'` (channels/measurements cascade or are removed with them as
in 0003's downgrade); restore `sensors_type_check` with the 10 types. Settings rows
(`port_inventory_min`, `uplink_mac_threshold`, `port_mac_retention_days`, `reverse_dns`) are harmless and stay.
`snmp_custom` sensors with `config.percent_base` keep the key (ignored by 2b-1 code).

# **[2b-3]** Phase 2b-3 additions

Scope: feature toggles, SNMP trap and syslog reception (storage, parsing, attribution), event rules and
passive event sensors, port flapping, SIEM forwarding, LAG membership, Active Directory login, audit log,
device timeline, Microsoft Teams channel, API tokens. All schema changes are in **migration `0006`**
([§ Phase 2b-3 migration](#2b-3-phase-2b-3-migration-0006)). Everything is additive; `users.password_hash`
becomes nullable (LDAP users).

API shapes: [api.md § Phase 2b-3](api.md#2b-3-phase-2b-3-contract). Components, pipeline, flows:
[architecture.md § 12](architecture.md#12-phase-2b-3-traps-syslog-event-alerts-lag-active-directory-audit-timeline-teams-flapping-siem-forwarding-api-tokens).

## [2b-3] Enum changes

| Name | Values |
|---|---|
| `sensor_type` | … 2b-2 values, **[2b-3]** `trap`, `syslog`, `port_flap` (passive event sensors) |
| `notification_type` | `email`, `webhook`, `telegram`, **[2b-3]** `teams` |
| `event_kind` | … 2b-1 values, **[2b-3]** `notification_sent`, `port_change` |
| **[2b-3]** `user_source` | `local`, `ldap` |
| **[2b-3]** `event_rule_kind` | `trap`, `syslog` |
| **[2b-3]** `event_rule_action` | `warning`, `down`, `ignore` |
| **[2b-3]** `rule_scope` | `global`, `group`, `device` |
| **[2b-3]** `condition_source` | `rule`, `flap` |
| **[2b-3]** `trap_version` | `v1`, `v2c`, `v3` |
| **[2b-3]** `trap_pdu` | `trap`, `inform` |
| **[2b-3]** `syslog_format` | `rfc5424`, `rfc3164`, `raw` |
| **[2b-3]** `transport` | `udp`, `tcp` |
| **[2b-3]** `actor_type` | `user`, `token`, `system`, `anonymous` |
| **[2b-3]** `feature` | `traps`, `syslog`, `event_alerts`, `lag`, `ldap`, `audit`, `timeline`, `flapping`, `siem_forwarding` |

Syslog severity 0–7 (emerg, alert, crit, err, warning, notice, info, debug); facility 0–23 (RFC 5424 table).

## [2b-3] Feature toggles

Settings keys `feature_<name>_enabled` (bool), **default `false`** for every feature, also on upgraded
installs (no migration writes them). Turning one ON/OFF takes effect at runtime (architecture § 12.0).

| Key | ON | OFF means exactly |
|---|---|---|
| `feature_traps_enabled` | trap UDP socket open, decoding, storage | socket closed; `/api/traps*` 409; no trap rows written; v3 engine dropped |
| `feature_syslog_enabled` | syslog UDP+TCP sockets, storage | sockets and TCP connections closed; `/api/syslog*` 409 |
| (traps or syslog) | | `/api/ingest/*` and `/api/event-rules*` answer 409 only when **both** are OFF |
| `feature_event_alerts_enabled` | rules evaluated, `trap`/`syslog` event sensors created/updated, expiry loop | no evaluation; all `rule` conditions deleted, `trap`/`syslog` sensors set `up` ("Event alerts are turned off"); rule CRUD stays available (prepare before enabling); `/clear` and `/conditions` still work |
| `feature_flapping_enabled` | transition tracking, `port_flap` sensors, suppression | no tracking; `flap` conditions deleted (sensors `up`), suppression set emptied with re-arm |
| `feature_siem_forwarding_enabled` | forwarder tasks per enabled target | tasks stopped, queues discarded; `POST /api/ingest/forwarders/test` 409; targets stay in settings |
| `feature_lag_enabled` | walks #13/#14, LAG fields in ports/search | walks not sent; `lag`, `lag_members`, `vlans_from_lag`, `via_lag` returned as null/[]/false; stored columns untouched |
| `feature_ldap_enabled` | AD login | login is local-only (LDAP users get 401 `invalid_credentials`, audit reason `ldap_disabled`); `POST /api/ldap/test*` **still allowed** |
| `feature_audit_enabled` | `audit_log` written | nothing written; `/api/audit*` 409; retention still deletes old rows |
| `feature_timeline_enabled` | timeline endpoint; `port_change` events written | endpoint 409; no `port_change` events (the other event kinds, incl. `notification_sent`, are always written) |

Not toggles (owner decision): the Microsoft Teams channel type and API tokens are **always available**.
Rows `feature_teams_enabled` / `feature_api_tokens_enabled` left by earlier builds are ignored when reading
settings (no migration removes them); `PUT /api/settings` accepts and ignores those keys like any unknown key
(they are not stored and not returned).

## [2b-3] `traps` (a hypertable when Timescale is available)

| Column | Type | Constraints / meaning |
|---|---|---|
| id | bigint | GENERATED ALWAYS AS IDENTITY. PK `(id, time)` (a hypertable needs the time column in unique keys) |
| time | timestamptz | NOT NULL — receive time |
| source_ip | inet | NOT NULL — UDP peer (IPv4-mapped IPv6 normalised) |
| agent_addr | inet | NULL — v1 agent-addr |
| device_id | integer | NULL — attributed device. **No FK** (like `measurements`); device delete → background `UPDATE … SET device_id = NULL` |
| version | text | NOT NULL CHECK in trap_version |
| pdu | text | NOT NULL CHECK in trap_pdu |
| security_name | varchar(64) | NULL — v3 user name (the community is never stored) |
| trap_oid | varchar(255) | NOT NULL — snmpTrapOID (v1 converted, RFC 3584) |
| trap_name | varchar(128) | NULL — OID name (below) |
| uptime_ticks | bigint | NULL |
| varbinds | jsonb | NOT NULL DEFAULT `'[]'` — `[{"oid","name","type","value","display"}]`, ≤ 128, without sysUpTime.0 / snmpTrapOID.0 |
| summary | text | NOT NULL (≤ 1000 chars, architecture § 12.2.3) |
| matched_rule_ids | integer[] | NOT NULL DEFAULT '{}' — rules that cleared or raised a condition (or `ignore`d) for this record |

Indexes: `ix_traps_time (time DESC)`, `ix_traps_device_time (device_id, time DESC)`, `ix_traps_unknown
(source_ip, time DESC) WHERE device_id IS NULL`, `ix_traps_oid (trap_oid varchar_pattern_ops)`; trigram
`ix_traps_summary_trgm USING gin (summary gin_trgm_ops)` (bootstrap, see Text search). `type` in varbinds is the
SMI name: `Integer`, `OctetString`, `ObjectIdentifier`, `IpAddress`, `Counter32`, `Gauge32`, `TimeTicks`,
`Counter64`, `Opaque`, `Null`, `noSuchObject`, `noSuchInstance`, `endOfMibView`.

## [2b-3] `syslog_messages` (a hypertable when Timescale is available)

| Column | Type | Constraints / meaning |
|---|---|---|
| id | bigint | identity; PK `(id, time)` |
| time | timestamptz | NOT NULL — receive time |
| device_time | timestamptz | NULL — parsed device timestamp |
| source_ip | inet | NOT NULL |
| device_id | integer | NULL, no FK (as traps) |
| transport | text | NOT NULL CHECK in transport |
| format | text | NOT NULL CHECK in syslog_format |
| facility | smallint | NOT NULL CHECK 0–23 |
| severity | smallint | NOT NULL CHECK 0–7 |
| hostname | varchar(255) | NOT NULL DEFAULT '' |
| program | varchar(128) | NOT NULL DEFAULT '' — APP-NAME / TAG / Comware module |
| pid | varchar(128) | NOT NULL DEFAULT '' — PROCID / `[pid]` |
| msgid | varchar(64) | NOT NULL DEFAULT '' — MSGID / Comware digest / ArubaOS event id |
| structured_data | text | NULL — RFC 5424 SD text as received |
| message | text | NOT NULL — ≤ 8192 bytes UTF-8 |
| truncated | boolean | NOT NULL DEFAULT false |
| matched_rule_ids | integer[] | NOT NULL DEFAULT '{}' |

Indexes: `ix_syslog_time (time DESC)`, `ix_syslog_device_time (device_id, time DESC)`, `ix_syslog_unknown
(source_ip, time DESC) WHERE device_id IS NULL`; trigram `ix_syslog_message_trgm USING gin (message
gin_trgm_ops)` (bootstrap).

### Timescale / fallback
`netmon.db.timescale.bootstrap()` additionally runs, in Timescale mode:
`create_hypertable('traps', 'time', chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE,
migrate_data => TRUE, create_default_indexes => FALSE)` and the same for `syslog_messages` with `INTERVAL '1
day'`; retention policies `trap_retention_days` / `syslog_retention_days` (re-applied on `PUT /api/settings`
change). No compression. Fallback (or policy API missing): the hourly loop deletes `time < now() − N days` in
batches of 50 000 (same SQL pattern as measurements). The `measurements`-style BRIN index on `time` is added in
fallback mode only.

### Text search: trigram, not tsvector
Log lines are full of tokens that a text-search parser breaks or stems (`GigabitEthernet1/0/5`,
`%%10IFNET/4/PHY_UPDOWN`, IPs, MACs, `sshd[2211]`); operators expect grep-like substring search. **`pg_trgm`**
GIN indexes serve `ILIKE '%text%'` for any substring ≥ 3 characters, language-independent, and need no extra
column. `pg_trgm` is a contrib extension shipped with PostgreSQL packages (Docker `postgres`/`timescaledb`
images, Debian/Ubuntu, the EDB Windows installer) and is **trusted** since PG 13 (the DB owner may create it).
Bootstrap (`netmon.db.extensions.ensure_trgm()` after migrations, in a savepoint): `CREATE EXTENSION IF NOT
EXISTS pg_trgm`, then `CREATE INDEX IF NOT EXISTS` the two trigram indexes. On failure: WARNING, flag
`rt.trgm_enabled = false` (reported by `/api/health/details`); text search still works (sequential scan bounded by the
time range). Queries: `message ILIKE '%' || :q || '%'` with `\`, `%`, `_` escaped in `:q`.

## [2b-3] Syslog parsing (pure `netmon.ingest.syslog_parse.parse_syslog`)

Input: raw bytes (one datagram or TCP frame), receive time, time zone. Pre-processing: strip trailing `\n`,
`\r`, `\0`; decode UTF-8 with `errors="replace"`; replace NUL with U+FFFD; cut the message part to 8192 bytes.

1. **PRI:** `^<(\d{1,3})>` with value 0–191 → facility = v // 8, severity = v % 8. Missing/invalid → facility
   1, severity 5, `format = raw`, `message` = the whole line, other fields empty. Stop.
2. **RFC 5424:** after PRI `1 ` → `TIMESTAMP SP HOSTNAME SP APP-NAME SP PROCID SP MSGID SP SD [SP MSG]`; `-` =
   empty/null; TIMESTAMP RFC 3339 → `device_time`; SD = `-` or one or more `[...]` elements (respecting `\]`
   escapes) → `structured_data`; MSG with a leading UTF-8 BOM stripped. Malformed header → fall through to 3.
3. **RFC 3164 (lenient):** optional timestamp `Mmm dd hh:mm:ss` (day may be space-padded; optional `.fff`;
   optional ` yyyy` after the time (Comware) or `yyyy ` before the time); then optional HOSTNAME = next token
   unless that token ends with `:` or matches the TAG pattern followed by `:`; then:
   - **Comware:** `^%%(\d{2})?([A-Za-z0-9_-]+)/(\d)/([A-Za-z0-9_]+)(\([a-z]\))?:\s?(.*)$` → `program` = group 2,
     `msgid` = group 4, `message` = group 6 (the in-text severity is informational; PRI stays authoritative);
   - **ArubaOS-Switch:** `^(\d{5}) ([^\s:\[]{1,48}):\s?(.*)$` → `msgid` = event id, `program`, `message`
     (medium confidence; verified on the owner's switches);
   - **TAG:** `^([^\s:\[]{1,48})(\[([^\]]{1,128})\])?:\s?(.*)$` → `program`, `pid`, `message`;
   - else `program` = '', `message` = rest.
   No year → current year in `tz`, minus one if that is > 1 day in the future. No timestamp → `device_time`
   null. `format = rfc3164`.

**Test vectors** (tz `Asia/Jerusalem`, received `2026-11-08T10:00:05Z`):

| # | Input | facility / severity | Expected fields |
|---|---|---|---|
| S1 | `<165>1 2026-11-08T10:00:00.003Z sw1.example.net evntslog 1234 ID47 [exampleSDID@32473 iut="3"] \xEF\xBB\xBFAn application event` | 20 / 5 | rfc5424, device_time `2026-11-08T10:00:00.003Z`, hostname `sw1.example.net`, program `evntslog`, pid `1234`, msgid `ID47`, sd `[exampleSDID@32473 iut="3"]`, message `An application event` |
| S2 | `<34>1 - - - - - - plain` | 4 / 2 | rfc5424, all empty, device_time null, sd null, message `plain` |
| S3 | `<34>Oct 11 22:14:15 mymachine su: 'su root' failed for lonvick on /dev/pts/8` | 4 / 2 | rfc3164, hostname `mymachine`, program `su`, message `'su root' failed for lonvick on /dev/pts/8`, device_time 2026-10-11T19:14:15Z (Oct 11 2026 is before the receive date, so the current year; IDT +3) |
| S4 | `<30>Nov  8 09:05:01 gw-hq sshd[2211]: Accepted password for admin` | 3 / 6 | hostname `gw-hq`, program `sshd`, pid `2211`, device_time `2026-11-08T07:05:01Z` (IST +2) |
| S5 | `<188>Nov  8 12:00:00 2026 FF5945-IRF %%10IFNET/4/PHY_UPDOWN: Physical state on the interface Ten-GigabitEthernet1/0/49 changed to down.` | 23 / 4 | hostname `FF5945-IRF`, program `IFNET`, msgid `PHY_UPDOWN`, message `Physical state on the interface Ten-GigabitEthernet1/0/49 changed to down.` |
| S6 | `<190>Nov  8 12:00:00 10.0.0.2 00076 ports: port 5 is now on-line` | 23 / 6 | hostname `10.0.0.2`, msgid `00076`, program `ports`, message `port 5 is now on-line` |
| S7 | `<13>Nov  8 12:00:00 su: test` | 1 / 5 | hostname '', program `su`, message `test` |
| S8 | `<13>hello world` | 1 / 5 | rfc3164, device_time null, hostname '', program '', message `hello world` |
| S9 | `just text` | 1 / 5 | raw, message `just text` |
| S10 | `<999>x` | 1 / 5 | raw, message `<999>x` |
| S11 | `<14>Nov  8 12:00:00 host app: a\x00b` + 9000 × `x` | 1 / 6 | message has U+FFFD for NUL, ≤ 8192 bytes, truncated true |

**TCP framing vectors** (one connection): `27 <13>1 - h a - - - octet one` then `<13>lf one\n` then `<13>lf
two\r\n` → three records (`octet one`, `lf one`, `lf two`); `99999999 x` → connection closed (`too_large`).

## [2b-3] OID name table (`netmon.ingest.oid_names`, longest prefix)

| OID | Name |
|---|---|
| `1.3.6.1.6.3.1.1.5.1` … `.6` | `coldStart`, `warmStart`, `linkDown`, `linkUp`, `authenticationFailure`, `egpNeighborLoss` |
| `1.3.6.1.2.1.1.3.0` / `1.3.6.1.6.3.1.1.4.1.0` / `1.3.6.1.6.3.1.1.4.3.0` | `sysUpTime.0` / `snmpTrapOID.0` / `snmpTrapEnterprise.0` |
| `1.3.6.1.6.3.18.1.3.0` / `1.3.6.1.6.3.18.1.4.0` | `snmpTrapAddress.0` / `snmpTrapCommunity.0` |
| `1.3.6.1.2.1.1.1.0` / `1.3.6.1.2.1.1.5.0` | `sysDescr.0` / `sysName.0` |
| `1.3.6.1.2.1.2.2.1.1` / `.2` / `.3` / `.7` / `.8` | `ifIndex` / `ifDescr` / `ifType` / `ifAdminStatus` / `ifOperStatus` (status display `up(1)`, `down(2)`, `testing(3)`, `unknown(4)`, `dormant(5)`, `notPresent(6)`, `lowerLayerDown(7)`) |
| `1.3.6.1.2.1.31.1.1.1.1` / `.18` | `ifName` / `ifAlias` |
| `1.3.6.1.2.1.17.0.1` / `.2` | `newRoot` / `topologyChange` |
| `1.3.6.1.2.1.47.2.0.1` | `entConfigChange` |
| `1.0.8802.1.1.2.0.0.1` | `lldpRemTablesChange` |
| `1.3.6.1.2.1.105.0.1` / `.2` / `.3` | `pethPsePortOnOffNotification` / `pethMainPowerUsageOnNotification` / `pethMainPowerUsageOffNotification` |
| `1.3.6.1.4.1.8072.4.0.1` / `.2` / `.3` | `nsNotifyStart` / `nsNotifyShutdown` / `nsNotifyRestart` |
| `1.3.6.1.4.1.11` / `.25506` / `.14823` / `.47196` / `.2620` / `.9` / `.8072` | vendor roots `hp` / `h3c` / `aruba` / `arubaCx` / `checkpoint` / `cisco` / `netSnmp` (remainder appended: `h3c.2.6.2.0.1`) |

## [2b-3] Attribution, sources

`devices` gains:

| Column | Type | Constraints |
|---|---|---|
| source_addresses | inet[] | NOT NULL DEFAULT '{}' — ≤ 16 additional sender IPs (no prefixes), unique per device |
| event_sensor_optout | text[] | NOT NULL DEFAULT '{}' — subset of {`trap`,`syslog`,`port_flap`}: event sensors deleted by a user and not to be re-created |

Rules: architecture § 12.2.5. The `SourceMap` is in memory; an IP in another device's `source_addresses`
is allowed (precedence decides) but the API returns a warning list in the device response
(`source_address_conflicts`).

## [2b-3] Event rules

### `event_rules`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| name | varchar(128) | NOT NULL |
| kind | text | NOT NULL CHECK in event_rule_kind |
| enabled | boolean | NOT NULL DEFAULT true |
| builtin_key | varchar(64) | NULL, UNIQUE — set on seeded rules |
| priority | integer | NOT NULL DEFAULT 100 (0–100000; lower first; ties by id) |
| scope | text | NOT NULL DEFAULT `global` CHECK in rule_scope |
| group_id | integer | NULL FK `groups.id` ON DELETE CASCADE — iff scope group (subgroups included) |
| device_id | integer | NULL FK `devices.id` ON DELETE CASCADE — iff scope device |
| match | jsonb | NOT NULL — `TrapMatch` / `SyslogMatch` by kind |
| action | text | NOT NULL CHECK in event_rule_action |
| key_varbind_oid | varchar(255) | NULL — trap rules only |
| key_regex | varchar(200) | NULL — syslog rules only; exactly one capture group |
| clear_match | jsonb | NULL — same shape as `match`; only with action warning/down |
| clear_after_min | integer | NULL CHECK 1–10080; only with action warning/down |
| last_matched_at | timestamptz | NULL (updated at most once per minute) |
| created_at, updated_at | timestamptz | |

Table CHECK: scope/group/device consistency as `maintenance_windows`. API validation (422): action `ignore`
has no key/clear; warning/down rules need `clear_match` or `clear_after_min` (a condition must be able to end;
manual clear exists but is not enough); regexes compile, ≤ 200 chars; OIDs numeric dotted.
**[1.3.3]** every rule regex (varbind `regex`, syslog `text`, `key_regex`) is validated and matched with
**RE2** (`netmon.util.saferegex`), a linear-time engine, not Python `re` — this closes the ReDoS exposure on
the unauthenticated UDP trap/syslog ingest path. Validation (422) rejects features RE2 cannot run in linear
time (**backreferences, lookaround**); matching stays case-insensitive. A stored pre-1.3.3 pattern RE2 cannot
compile is treated as no-match and logged at startup (listing the rule ids). See architecture § 12.15.

```json
// TrapMatch
{ "trap_oids": ["1.3.6.1.6.3.1.1.5.3"],                 // prefixes of trap_oid; [] = any trap
  "varbinds": [ { "oid": "1.3.6.1.2.1.2.2.1.7", "op": "ne", "value": "2" } ],   // all must hold, ≤ 8
  "ports": "important" }                                 // "any" | "important"
// SyslogMatch
{ "severity_max": 3,                                     // 0–7 or null (any); matches severity <= value
  "facilities": [], "programs": [],                      // [] = any; programs case-insensitive exact, ≤ 16
  "text": null, "text_regex": false }                    // contains (case-insensitive) or regex
```
Varbind ops on the **first** varbind whose OID equals or starts with `oid.`: `eq` / `ne` (raw `value` string
equality), `contains` (case-insensitive), `regex` (search), `exists`, `absent`. A missing varbind: `ne` and
`absent` true, everything else false.

### Rule evaluation (pure `netmon.ingest.rules.evaluate(record, rules, ctx) -> Outcome`)
Inputs: the record (device attributed, event sensor not paused, device enabled), the enabled rules of that kind
in scope for the device sorted by `(priority, id)`, `ctx` (important-port predicate, flapping ports).
1. **Key** of a rule for the record: trap — `value` of the first varbind matching `key_varbind_oid` (absent →
   `""`); syslog — group 1 of `key_regex` searched in `message` (no match → `""`); no key field → `""`.
   Keys are cut to 128 chars.
2. **Clears:** every rule with a `clear_match` that matches → clear `(rule, key)`.
3. **Raise:** the first rule whose `match` matches (incl. the port filter): `ignore` → stop; `warning`/`down` →
   if `(device, ifIndex key)` is currently flapping and the rule's `key_varbind_oid` is the ifIndex column
   (`1.3.6.1.2.1.2.2.1.1`) → no condition (suppressed); else upsert condition `(rule, key)`.
4. `matched_rule_ids` = clearing rules + the raising/ignoring rule (in that order, distinct).

**Important port** (`ports: "important"`, the ifIndex is the value of varbind `1.3.6.1.2.1.2.2.1.1`): no such
varbind → important; else important when an `snmp_interface` sensor of the device has `config.if_index` =
ifIndex, or the `switch_ports` row has kind `lag` or `lag_if_index` not null, or the port is an uplink per
data-model § Uplinks; a device with no `switch_ports` rows and no `snmp_interface` sensors → important.
**[1.3]** replaced by [§ 1.3 Important ports](#13-important-ports): the shared definition (uplink, LAG / member,
trunk while `event_linkdown_include_trunks`) plus ports whose `snmp_interface` sensor has impact **`critical`**;
a device with neither `switch_ports` rows nor critical interface sensors → every port important.

### Built-in rules (seeded by `0006`, **enabled = false**)
| builtin_key | name (en / he) | kind | priority | match | action | key | clear |
|---|---|---|---|---|---|---|---|
| `trap_link_down` | Link down / קישור נפל | trap | 1000 | `{"trap_oids":["1.3.6.1.6.3.1.1.5.3"],"varbinds":[{"oid":"1.3.6.1.2.1.2.2.1.7","op":"ne","value":"2"}],"ports":"important"}` | warning | `key_varbind_oid` `1.3.6.1.2.1.2.2.1.1` | `clear_match {"trap_oids":["1.3.6.1.6.3.1.1.5.4"],"varbinds":[],"ports":"any"}`, `clear_after_min` 1440 |
| `trap_auth_failure` | SNMP authentication failure / כשל אימות SNMP | trap | 1010 | `{"trap_oids":["1.3.6.1.6.3.1.1.5.5"],"varbinds":[],"ports":"any"}` | warning | — | 60 |
| `trap_restart` | Device restarted / ההתקן הופעל מחדש | trap | 1020 | `{"trap_oids":["1.3.6.1.6.3.1.1.5.1","1.3.6.1.6.3.1.1.5.2"],"varbinds":[],"ports":"any"}` | warning | — | 30 |
| `syslog_error` | Syslog error or worse / שגיאת Syslog ומעלה | syslog | 1030 | `{"severity_max":3,"facilities":[],"programs":[],"text":null,"text_regex":false}` | warning | — | 30 |

The name is stored in the default language at seed time; `POST /api/event-rules/{id}/reset` restores the row
above (name in the current `default_language`, `enabled` unchanged). The API returns `name` of a built-in
rule in the requesting user's language (he/en) while the stored name is one of the two default names.

### `event_conditions`
| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK identity |
| sensor_id | integer | NOT NULL FK `sensors.id` ON DELETE CASCADE |
| source | text | NOT NULL CHECK in condition_source |
| rule_id | integer | NULL FK `event_rules.id` ON DELETE CASCADE — required iff source = rule |
| key | varchar(128) | NOT NULL DEFAULT '' (flap: the ifIndex as text) |
| status | text | NOT NULL CHECK in (`warning`,`down`) |
| first_at | timestamptz | NOT NULL |
| last_at | timestamptz | NOT NULL |
| count | integer | NOT NULL DEFAULT 1 (matches, or transitions for flap) |
| message | text | NOT NULL (≤ 500) |
| last_kind | text | NULL CHECK in (`trap`,`syslog`) |
| last_ref_id | bigint | NULL — id of the last trap/syslog row (no FK) |
| expires_at | timestamptz | NULL |

Unique index `ux_event_conditions_key (sensor_id, source, COALESCE(rule_id, 0), key)`; index `(expires_at)
WHERE expires_at IS NOT NULL`. At most 256 conditions per sensor (the oldest `last_at` is removed first).
Condition `expires_at` = `last_at + clear_after_min` (rule) or `last_at + flap_quiet_min` (flap).

### Event sensor types (`poller/sensor_types.py`)
`trap`, `syslog`, `port_flap`: `requires_snmp false`, **`passive true`** (new `SensorTypeDef` field, served by
`/api/sensor-types`), no config fields, one channel `active` (unit `#`, no thresholds, primary). The channel's
`last_value` = active conditions; its `status` = the sensor status. Default names: `SNMP traps`, `Syslog`,
`Port flapping`. Unique index `ux_sensors_event_type (device_id, type) WHERE type IN
('trap','syslog','port_flap')`. `alert_state` gains `flap_suppressed boolean NOT NULL DEFAULT false`
(architecture § 12.4). **[1.5.1]** A new problem on the same `(rule_id, sensor_id)` resets `flap_suppressed` to `false`
together with the other per-problem fields, so the next message is not labelled as held by flapping.

## [2b-3] Port flapping
Settings `flap_threshold` (int, 3–50, default 5), `flap_window_min` (1–120, default 10), `flap_quiet_min`
(1–1440, default 15). Pure tracker vectors (threshold 5, window 10, quiet 15; times in minutes): transitions
at 0 d, 1 u, 2 d, 3 u → none; + 4 d → **start** (5 in 10 min); 4.5 d → duplicate (same direction < 60 s) ignored;
transitions until 9, then none → **end** at 24; 0 d, 3 u, 6 d, 9 u, 12 d → none (only 4 within any 10 min).

## [2b-3] SIEM forwarding target (settings `siem_targets`, list ≤ 4)
```json
{ "id": "a1b2c3", "name": "QRadar", "enabled": true, "host": "siem.example.net", "port": 6514,
  "protocol": "tls", "tls_verify": true,
  "kinds": ["syslog", "trap"], "min_severity": 7, "sources": [], "include_unknown": false }
```
`id`: server-generated 6 hex chars (kept across edits; new entries without id get one). `protocol` `udp` |
`tcp` | `tls`; `port` 1–65535; `min_severity` 0–7 (forward records with severity ≤ value; traps: 5, or 4/2 when a
rule raised warning/down); `sources`: IPs/CIDRs (≤ 64; [] = all); `include_unknown`: forward unknown sources.
Rendering: architecture § 12.5. Example syslog S5 forwarded: `<188>1 2026-11-08T10:00:00Z FF5945-IRF IFNET -
PHY_UPDOWN [origin ip="10.0.0.12" software="NetworkMonitor" swVersion="1.1.0"] Physical state on the interface
Ten-GigabitEthernet1/0/49 changed to down.`; TCP/TLS frame = `<length> <message>`.

## [2b-3] LAG membership (`switch_ports` gains)

| Column | Type | Constraints |
|---|---|---|
| lag_if_index | integer | NULL — aggregator ifIndex of this physical port |
| lag_attached | boolean | NULL — true: attached (LAG-MIB); false: configured (ifStack) but LAG-MIB reports not attached; null: membership known from ifStack only |
| irf_port **[1.3.1]** | smallint | NULL — the IRF port (1/2) this physical port is bound to (Comware IRF, [§ 1.3.1 IRF ports](#131-irf-physical-ports)); null: not an IRF port |

`port_inventory_status.sources` gains key `lag` (`source_state`) and `lag_mib` (`"ieee8023"` \| `"if_stack"` \|
`"both"` \| null). Walks and `resolve_lag`: architecture § 12.6.

| # | Object | OID | Index | Confidence |
|---|---|---|---|---|
| 13 | dot3adAggPortAttachedAggID | `1.2.840.10006.300.43.1.2.1.1.13` | member ifIndex → aggregator ifIndex (0 = none) | high (MIB); vendor support medium (static ArubaOS trunks may be absent → #14) |
| 14 | ifStackStatus | `1.3.6.1.2.1.31.1.2.1.3` | higher.lower ifIndex, value 1 active | high |

**Pure vectors:** physical {1, 2, 3, 4}, lag {11}; #13 `{3: 11, 4: 11, 1: 0}`, #14 `{}` → 3 → (11, true), 4 →
(11, true); #13 `{3: 11, 4: 0}`, #14 `{(11,3): 1, (11,4): 1}` → 3 (11, true), 4 (11, false); #13 `{}`, #14
`{(11,4): 1, (0,11): 1, (4,0): 1}` → 4 (11, null); #13 `{3: 99}` (99 not a lag) → none; #14 `{(11,3): 2}` →
none; #14 `{(12,3):1, (11,3):1}` with lags {11, 12} → (11, null).
Inheritance vectors: member without bridge port, LAG untagged [1] tagged [10, 20] → member inherits
(`vlans_from_lag: true`); member with own untagged [5] → keeps [5]; member mac_count 0 + LAG 2 → 2; LAG uplink
by neighbour on member 3 → members 3 and 4 uplink.

## [2b-3] Users, Active Directory

`users` changes:

| Column | Type | Constraints |
|---|---|---|
| password_hash | text | now **NULL** allowed |
| source | text | NOT NULL DEFAULT `local` CHECK in user_source |
| external_id | varchar(64) | NULL — AD objectGUID (lower-case hex, 32 chars). Unique index WHERE NOT NULL |
| display_name | varchar(256) | NULL |
| ldap_dn | text | NULL |
| ldap_synced_at | timestamptz | NULL — last successful AD login |

CHECK `users_source_password_check`: `(source = 'local') = (password_hash IS NOT NULL)`. Username: local
users keep `^[A-Za-z0-9._-]{3,64}$`; LDAP users store lower(sAMAccountName) (1–64 chars, any printable except
`"/\[]:;|=,+*?<>@`), still unique on `lower(username)`. Migration `0006` replaces the 0001 inline check
`users_username_check` by `(source = 'local' AND <local pattern>) OR (source = 'ldap' AND <ldap rule>)`.

### LDAP settings (key `ldap`)
```json
{ "servers": ["dc1.example.net", "dc2.example.net:636"],   // ≤ 8; host | host:port | [v6]:port; [] = DNS SRV
  "security": "ldaps",                                    // "ldaps" (default port 636) | "starttls" (389)
  "tls_verify": true,
  "domain": "example.net", "netbios_domain": "EXAMPLE",
  "base_dn": "DC=example,DC=net",                          // "" → derived from domain
  "bind_dn": "svc-netmon@example.net",                     // DN or UPN
  "bind_password_enc": "v1:…",                            // stored only; API exposes bind_password (write-only)
  "admin_group_dn": "CN=NetMon-Admins,OU=Groups,DC=example,DC=net",
  "viewer_group_dn": "CN=NetMon-Viewers,OU=Groups,DC=example,DC=net",
  "timeout_s": 5 }                                        // 1–30
```
Default: servers [], security ldaps, tls_verify true, other strings "", timeout 5, no password. Validation when
`feature_ldap_enabled` is turned on or `ldap` is saved while it is on (422): `bind_dn`, a stored password,
servers or domain, base DN (given or derivable), at least one group DN. Group DNs and base DN must parse as DNs
(`ldap3.utils.dn.parse_dn`).

**Encryption** (`netmon.services.crypto`): key = HKDF-SHA256(`secret.key` bytes, salt none, info
`b"netmon/settings/v1"`, 32 bytes); value = `"v1:" + base64url(nonce12 ‖ AESGCM(ciphertext ‖ tag))`, AAD
`b"ldap.bind_password"`. Decryption failure (secret.key replaced) → treated as unset, `bind_password_unreadable:
true` in the API, one `system` event, LDAP logins → 503 `directory_unavailable`.

**Pure helpers** (`netmon.auth.ldap_pure`) with vectors: `parse_login("jdoe")` → sam `jdoe`;
`("EXAMPLE\\jdoe")` → sam `jdoe`; `("example\\jdoe")` → sam (case-insensitive); `("OTHER\\jdoe")` → not a
directory name; `("John.Doe@EXAMPLE.NET")` → upn `John.Doe@EXAMPLE.NET`, fallback sam `John.Doe`;
`("x@other.com")` → upn only; `escape("a*)(uid=*")` → `a\2a\29\28uid=\2a`; `escape("CN=A\\,B")` →
`CN=A\5c,B`; UAC 512 → ok, 514 → disabled, computed 0x10 → locked, 0x800000 → password_expired;
`accountExpires` 0 and 9223372036854775807 → never; AD message `…data 775,…` → `account_locked`.

## [2b-3] `audit_log`
| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK identity |
| time | timestamptz | NOT NULL DEFAULT now() |
| actor_type | text | NOT NULL CHECK in actor_type (`anonymous` = failed login) |
| actor_user_id | integer | NULL (no FK: survives user deletion) |
| actor_name | varchar(256) | NOT NULL DEFAULT '' — username snapshot, or the name typed at a failed login (cut to 256) |
| token_id | integer | NULL — API token used |
| ip | varchar(45) | NULL — client IP (rightmost X-Forwarded-For when the proxy is trusted) |
| action | varchar(64) | NOT NULL — dotted, list below |
| entity_type | varchar(32) | NULL |
| entity_id | bigint | NULL |
| entity_name | varchar(256) | NULL |
| device_id | integer | NULL — the device concerned (devices, sensors, acks, event clears) for the timeline |
| source | text | NULL CHECK in (`local`,`ldap`,`token`) — logins |
| reason | varchar(64) | NULL — login failure reason codes (api.md) |
| changes | jsonb | NOT NULL DEFAULT '{}' — `{"field": [old, new]}`; secrets as `["***","***"]` when changed (never values); create = new values; delete = old values (secrets omitted) |

Indexes: `(time DESC)`, `(actor_user_id, time DESC)`, `(entity_type, entity_id, time DESC)`, `(device_id, time
DESC) WHERE device_id IS NOT NULL`, `(action, time DESC)`.
Trigger `audit_log_immutable` (plpgsql, migration `0006`): `BEFORE UPDATE` → raise; `BEFORE DELETE` → raise
unless `current_setting('netmon.audit_purge', true) = 'on'`. Retention (hourly loop): `SET LOCAL
netmon.audit_purge = 'on'; DELETE … WHERE time < now() − audit_retention_days` (batches of 50 000).

Actions: `auth.login`, `auth.login_failed`, `auth.logout` (**[1.4.1]** `changes.everywhere` for logout
everywhere; **[premium]** `changes.session = [null, <public id>]` for a session ended from the signed-in browsers
list), `<entity>.create|update|delete` for `device`,
`group`, `sensor`, `alert_rule`, `notification_channel`, `maintenance_window`, `event_rule`, `topology_link`,
`discovery_profile`, `user`, `api_token` (create/revoke = `api_token.create|revoke`), `device.apply_template`,
`discovery.import`, `settings.update` (entity null, `changes` per key; the `ldap` object diffed per field),
`feature.enable|disable` (entity_name = feature), `sensor.acknowledge|unacknowledge|clear_events`,
`user.ldap_create`, `user.ldap_role_change`, `ingest.assign_source`.

## [2b-3] `api_tokens`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| user_id | integer | NOT NULL FK `users.id` ON DELETE CASCADE |
| name | varchar(128) | NOT NULL (unique per user, case-insensitive) |
| prefix | varchar(12) | NOT NULL — `nmt_` + first 8 chars of the secret part (display) |
| token_hash | char(64) | NOT NULL UNIQUE — SHA-256 hex of the full token |
| role | text | NOT NULL CHECK in role |
| created_at | timestamptz | NOT NULL |
| expires_at | timestamptz | NOT NULL — 1–365 days after creation |
| last_used_at | timestamptz | NULL |
| last_used_ip | varchar(45) | NULL |
| revoked_at | timestamptz | NULL |

Expired/revoked tokens are deleted 30 days after expiry/revocation by the daily cleanup.

## [2b-3] Events additions
- `notification_sent`: one row per successful send of a stage (problem, escalation, reminder, recovery) per
  rule: `sensor_id`/`device_id`/`group_id`/names set, `old_status`/`new_status` = the notified transition,
  message `Sent DOWN to Ops mail, Ops Teams (rule "All down")`. Written always (needed by the timeline, cheap).
- `port_change`: `device_id` set, `sensor_id` = the port's linked interface sensor or NULL, `old_status` /
  `new_status` = `up`/`down`, message `Port 5 (GigabitEthernet1/0/5) down`; only while `timeline` is ON, ≤ 200
  per run, physical/lag ports, not on the first snapshot of a device.
- Index `ix_events_maintenance (time DESC) WHERE kind = 'maintenance'`.

## [2b-3] Settings keys
| Key | Type | Default | Limits / meaning |
|---|---|---|---|
| `feature_*_enabled` (11 keys) | bool | `false` | § Feature toggles |
| `trap_retention_days` | int | 30 | 1–3650 |
| `syslog_retention_days` | int | 30 | 1–3650 |
| `trap_community_check` | `"any"` \| `"known"` | `"any"` | |
| `trap_communities` | str[] | [] | ≤ 32, each 1–64; **secret list** (write-only) |
| `trap_v3_users` | object[] | [] | ≤ 32 `{username, security_level, auth_protocol, auth_key, priv_protocol, priv_key}` (same value sets as SnmpCredentials; keys secret) |
| `ingest_unknown_sources` | `"store"` \| `"drop"` | `"store"` | |
| `ingest_ignored_sources` | str[] | [] | ≤ 256 IPs or CIDRs |
| `trap_collapse_enabled` | bool | false | **[1.2.1]** keep only the newest traps of `trap_collapse_oids` per source IP and OID (pruned after each write and once when turned on; event rules still see every trap) |
| `trap_collapse_oids` | str[] | hh3cPeriodicalTrap, syslogMsgNotification | ≤ 64 numeric OIDs (leading dot stripped) |
| `trap_collapse_keep` | int | 10 | 1–1000 |
| `syslog_dedup_enabled` | bool | **true** | **[syslog-protection]** identical syslog messages within the window are one row with `repeat_count` (ON by default, also after an upgrade) |
| `syslog_dedup_window_s` | int | 60 | 5–3600, from the first message of the row |
| `syslog_rate_limit_enabled` | bool | **true** | **[syslog-protection]** per-source storage rate limit (ON by default) |
| `syslog_rate_limit_per_min` | int | 3000 | 10–100 000 new rows per source and minute; the excess is counted, not stored |
| `trap_names_version` | str | "" | internal: OID name table version the stored `traps.trap_name` values were last updated to (startup backfill) |
| `flap_threshold`, `flap_window_min`, `flap_quiet_min` | int | 5, 10, 15 | § Port flapping |
| `event_linkdown_scope` | `"important"` \| `"all"` | `"important"` | link-down / flapping alert scope (architecture § 12.3, § 12.4); other values → 422 |
| `siem_targets` | object[] | [] | § SIEM |
| `ldap` | object | above | § LDAP settings |
| `audit_retention_days` | int | 365 | 30–3650 |

Process env (not settings): `NETMON_TRAP_PORT`, `NETMON_SYSLOG_PORT`, `NETMON_SYSLOG_TCP_PORT`,
`NETMON_INGEST_HOST` (architecture § 4 / § 12.2.1).

## [2b-3] Phase 2b-3 migration (`0006`)
File `backend/netmon/migrations/versions/0006_phase2b3.py`, `revision = "0006"`, `down_revision = "0005"`.
Plain PostgreSQL DDL (+ one plpgsql trigger function); no Timescale or extension calls.

`upgrade()`:
1. `sensors_type_check` re-added with the 11 types of 0005 + `'trap','syslog','port_flap'`;
   `CREATE UNIQUE INDEX ux_sensors_event_type …`.
2. `notification_channels_type_check` + `'teams'`; `events_kind_check` + `'notification_sent','port_change'`;
   `CREATE INDEX ix_events_maintenance …`.
3. `users`: `ALTER COLUMN password_hash DROP NOT NULL`, add `source` (+ check), `external_id` (+ unique partial
   index `ux_users_external_id`), `display_name`, `ldap_dn`, `ldap_synced_at`, `users_source_password_check`.
4. `devices`: add `source_addresses inet[] NOT NULL DEFAULT '{}'`, `event_sensor_optout text[] NOT NULL DEFAULT
   '{}'`.
5. `switch_ports`: add `lag_if_index integer`, `lag_attached boolean`.
6. `alert_state`: add `flap_suppressed boolean NOT NULL DEFAULT false`.
7. `CREATE TABLE traps`, `syslog_messages` with their checks and btree indexes (trigram indexes are created by
   the bootstrap).
8. `CREATE TABLE event_rules` (+ checks), seed the 4 built-in rules (English names, `enabled = false`);
   `CREATE TABLE event_conditions` (+ indexes).
9. `CREATE TABLE audit_log` (+ indexes), `CREATE FUNCTION netmon_audit_immutable()` and the trigger.
10. `CREATE TABLE api_tokens`.

`downgrade()` (reverse): drop `api_tokens`, the audit trigger/function and `audit_log`, `event_conditions`,
`event_rules`, `syslog_messages`, `traps`; drop the new columns of `alert_state`, `switch_ports`, `devices`;
`DELETE FROM users WHERE source = 'ldap'` (their FKs are SET NULL/CASCADE as today), drop the user columns,
`SET NOT NULL` on `password_hash`; `DELETE FROM events WHERE kind IN ('notification_sent','port_change')`,
restore `events_kind_check`; `DELETE FROM notification_channels WHERE type = 'teams'` (rule links cascade),
restore its check; drop `ix_events_maintenance`, `ux_sensors_event_type`; `DELETE FROM sensors WHERE type IN
('trap','syslog','port_flap')`, restore `sensors_type_check`. Settings rows stay (harmless). A Timescale
hypertable is dropped by `DROP TABLE` like a plain table.

# **[3]** Phase 3 additions

Scope: network device config backup, NetFlow/IPFIX/sFlow collector, new-device alerts, SSO (Kerberos, OIDC),
reports, NOC kiosk screens, acknowledge from Telegram/Teams. All schema changes are in **migration `0007`**
([§ Phase 3 migration](#3-phase-3-migration-0007)). Everything is additive.

API shapes: [api.md § Phase 3](api.md#3-phase-3-contract). Components and flows:
[architecture.md § 13](architecture.md#13-phase-3-config-backup-flows-new-device-alerts-sso-reports-noc-mode-chat-acknowledge).

## [3] Enum changes

| Name | Values |
|---|---|
| `sensor_type` | … 2b-3 values, **[3]** `config_backup`, `new_mac` (passive event sensors) |
| `event_kind` | … 2b-3 values, **[3]** `config_change`, `new_device` |
| `user_source` | `local`, `ldap`, **[3]** `oidc` (Kerberos SSO users are AD users: `ldap`) |
| `condition_source` | `rule`, `flap`, **[3]** `backup_failed`, `host_key`, `config_changed`, `new_mac` |
| `event_rule_action` | `warning`, `down`, `ignore`, **[3]** `config_backup` |
| `actor_type` | unchanged (`user`, `token`, `system`, `anonymous`); kiosk requests are not audited |
| `feature` | … 11 values of 2b-3, **[3]** `config_backup`, `flows`, `new_device_alerts`, `sso_kerberos`, `sso_oidc`, `reports`, `noc`, `chat_ack` |
| **[3]** `backup_mode` | `auto`, `on`, `off` |
| **[3]** `backup_result` | `ok`, `unchanged`, `failed`, `cancelled` |
| **[3]** `backup_trigger` | `schedule`, `manual`, `event`, `retry` |
| **[3]** `backup_error` | `connect_timeout`, `connect_refused`, `auth_failed`, `host_key_changed`, `prompt_timeout`, `command_error`, `too_large`, `no_driver`, `no_credentials`, `cancelled`, `internal` |
| **[3]** `host_key_state` | `pinned`, `changed` |
| **[3]** `flow_protocol` | `netflow5`, `netflow9`, `ipfix`, `sflow5` |
| **[3]** `exporter_state` | `accepted`, `pending`, `ignored` |
| **[3]** `if_direction` | `in`, `out` |
| **[3]** `host_direction` | `src`, `dst` |
| **[3]** `known_mac_state` | `baseline`, `new`, `known`, `allowed` |
| **[3]** `report_schedule` | `weekly`, `monthly`, `none` |
| **[3]** `report_section` | `availability`, `top_alerts`, `flapping_ports`, `port_errors`, `config_changes`, `new_devices`, `top_talkers` |
| **[3]** `kiosk_widget` | `summary`, `down_devices`, `problems`, `recent_alerts`, `map`, `group_tiles` |
| **[3]** `chat_provider` | `telegram` |

## [3] Feature toggles

Keys `feature_<name>_enabled` (bool, **default `false`**, also on upgraded installs; no migration writes them).

| Key | ON | OFF means exactly |
|---|---|---|
| `feature_config_backup_enabled` | scheduler, manual/trigger queue, `config_backup` sensors, `config_backup` rule action | no SSH connection is opened; scheduler/queue stopped, running sessions cancelled; `config_backup` conditions deleted (sensors `up`, "Configuration backup is turned off"); `/api/config-backups*` and the device `…/config*` endpoints 409 (`POST /api/devices/{id}/ssh/test` stays allowed, so credentials can be prepared); versions, status and host keys kept; retention still runs; `config_backup` rule actions are skipped |
| `feature_flows_enabled` | UDP sockets 2055/4739/6343, worker, writer | sockets closed, worker stopped (current minute discarded); `/api/flows*` 409; data kept; retention and (fallback) hourly rollup still run |
| `feature_new_device_alerts_enabled` | detection after FDB writes, `new_mac` sensors | no detection; `new_mac` conditions deleted (sensors `up`); `/api/new-devices*` 409; `known_macs`, allow-list, learning end kept |
| `feature_sso_kerberos_enabled` | `GET /api/auth/sso/kerberos` negotiates; keytab file present | endpoint 409 (`feature_disabled`); keytab file deleted; settings (incl. the encrypted keytab) kept and editable (`/api/sso/kerberos*` admin endpoints stay available so the admin can prepare) |
| `feature_sso_oidc_enabled` | `/api/auth/oidc/start|callback` work | both 409 (callback: redirect to `/login?sso_error=feature_disabled`); settings editable, `POST /api/sso/oidc/test` still allowed; OIDC users get 401 at their next session check (`src = oidc` sessions are refused while OFF) |
| `feature_reports_enabled` | scheduler, sends, report pages | scheduler stopped; `/api/reports*` 409; definitions and runs kept; run retention still runs |
| `feature_noc_enabled` | kiosk API/WS answer | every kiosk request 404 (indistinguishable), kiosk WS closed (4403); `/api/kiosk-screens*` (admin management) 409; screens kept |
| `feature_chat_ack_enabled` | ack buttons/links added to messages, Telegram poller, ack page API, linking | no buttons/links in new messages; poller stopped; `/api/chat-ack/*` and `/api/chat-links*` 409; presses on old buttons are not received (no poller); links and identities kept |

## [3] SSH credentials (jsonb in `groups.ssh_credentials` / `devices.ssh_credentials`)

`groups` and `devices` gain `ssh_credentials jsonb NULL` (NULL = inherit; device → its group → parent groups →
none). Stored shape (secrets only encrypted, `"v1:…"` as § [2b-3] Encryption, AAD
`b"ssh.<field>"`, e.g. `b"ssh.password"`):

```json
{ "username": "netmon-backup", "port": 22,
  "password_enc": "v1:…",            // null when key auth only
  "private_key_enc": null,           // OpenSSH or PEM private key text (≤ 16 KiB), encrypted
  "passphrase_enc": null,            // for an encrypted private key
  "enable_password_enc": null,       // Cisco enable / other privilege step
  "legacy_algorithms": false }
```
Validation (422): `username` 1–64 printable; `port` 1–65535; at least one of password / private key on create;
private key must parse with asyncssh (`import_private_key`, with the passphrase) — the error text never includes
key material. API secret rules as `SnmpCredentials` (null + `*_set` in responses; omitted/null keep, `""` clears,
string replaces). Decryption failure → treated as unset, `credentials_unreadable: true`, one `system` event.

`devices` also gains:

| Column | Type | Constraints |
|---|---|---|
| config_backup | text | NOT NULL DEFAULT `auto` CHECK in backup_mode |
| config_backup_driver | varchar(64) | NULL — driver id override (validated against the loaded drivers) |
| newdev_excluded_ports | integer[] | NOT NULL DEFAULT '{}' — ifIndexes never treated as access ports (≤ 256) |

## [3] Config backup drivers (data files)

`backend/netmon/configbackup/drivers/<id>.yaml`, loaded at startup with `yaml.safe_load` (package data
`configbackup/drivers/*.yaml`), validated by the pure `validate_driver` (an invalid file is skipped with a load
error shown on the Config backups page, like the 2b-2 template library). Style rules as 2b-2 templates (quote
regexes with single quotes, quote OIDs).

| Key | Type | Meaning |
|---|---|---|
| `id` | str | `^[a-z0-9_]{2,64}$`, equals the file name |
| `name` | str | display name |
| `version` | int | bumped on change |
| `confidence` | `verified` \| `unverified` | |
| `priority` | int | match order (lower first, ties by id) |
| `match.templates` | str[] | 2b-2 template ids (`hpe_comware`, …) |
| `match.sys_object_id` | str[] | sysObjectID prefixes: digits and dots; the device's sysObjectID (leading dot stripped) equals the prefix (trailing dot ignored) or starts with it (`prefix.`). **[1.10]** An entry ending in `$` (digits and dots ending in a digit, then one `$`, e.g. `1.3.6.1.4.1.19046.1.18.27$`) matches **only** that exact OID (strict equality; not OIDs below it). Any other form (`.$`, `$` mid-string, empty) rejects the driver |
| `mode` | `shell` \| `exec` | |
| `prompt` | regex | matched against the last line of the cleaned buffer (multiline off) |
| `pre_prompt` | `[{pattern, send}]` | e.g. `{'pattern': 'Press any key to continue', 'send': '\n'}` (≤ 4) |
| `enable` | `{when: regex, command, password_prompt: regex}` \| null | |
| `session_setup` | str[] | session-only commands; each must be in the global allow-list below |
| `commands` | `[{command, fallback?}]` | backup commands (1–4) |
| `error_patterns` | regex[] | output lines that mean failure |
| `ignore_lines` | regex[] | removed before hashing (`^`-anchored, applied per line) |
| `secrets` | regex[] | per line; every match (`finditer`: a line may hold several secrets, e.g. SNMPv3 auth + priv keys) of every regex is taken on the **original** line and the union of the spans of **every participating capture group** (**[1.8.1]**; before: group 1 only) is replaced by `<secret removed>` (order-independent; a capture that touches an existing placeholder takes the whole placeholder, so masked text masks to itself). A rule must capture the secret, never a keyword: use a negative look-ahead where a keyword can follow (Comware `cipher authentication-mode …`) and no `^` anchor on rules that must hit several secrets on one line. Run on RE2 (linear time) when the pattern compiles there, else Python `re` (bounded look-around only) |
| `blocks` | object \| null | **[1.8.1]** block-scoped line rules: `{style: nested \| section (default nested), open: regex (group 1 = block name), close: regex (nested only), quote: '"' \| "'" \| null, rules: [{inside: [name, …], pattern: regex}]}` (1-32 rules). `nested`: `open` pushes the name (white space collapsed), `close` pops; `section`: every `open` line replaces the current section (RouterOS `/export` headers, also the terse form with the command on the header line). A rule applies to the lines whose innermost blocks equal `inside`. With `quote`, lines inside a quoted string that spans lines are not structure, and a string opened inside a masked value is masked up to its closing quote. Fail closed: a `close` without a block masks every block rule's matches on every following line (note "a block end without a matching block start"); a block or string still open at the end is noted. Regexes must be RE2 |
| `multiline_secrets` | `[{start, end}]` \| null | **[1.8.1]** ≤ 16. A value from `start` (the secret begins where its group 1 begins; the group may be empty) to the first `end` match (the secret ends where `end`'s group 1, or the match, begins), searched on the same line first: masked as **one** `<secret removed>` token (the lines between collapse). Never terminated: masked to the end of the output (note). Built in for every driver: `-----BEGIN … PRIVATE KEY…-----` to `-----END … PRIVATE KEY…-----`. RE2 |
| `structure` | object \| null | **[1.8.1]** indented JSON / YAML (not with `blocks`): `{keys_under: [name, …], values_of: [{keys: [name, …], under?: [name, …]}]}`. The **keys** directly below a `keys_under` key are secrets (inside the quotes when quoted; also the redis-dump form `NAME\|<key>`); a scalar value there (`readonly-community: x`) is masked; a list item directly below is masked. The scalar **values** of `values_of` keys (anywhere, or only below an `under` ancestor) are masked; a block scalar (`\|`, `>`) or a nested value masks every deeper line. Fail closed: a secret parent inside compact / flow content (`{"SNMP_COMMUNITY": {…}}` on one line, `readonly-community: {public: …}`) masks the rest of the line (note); value keys in flow content are masked whatever their parent; mixed tab / space indentation below a secret parent masks the whole line (note) |
| `strip_ansi` | bool | default true |
| `legacy_algorithms` | bool | default false |
| `timeouts` | `{prompt_s, command_s}` | defaults 30, 90 |
| `notes` | str | |

**Allow-list of `session_setup` commands** (exact, case-insensitive): `screen-length disable`, `no page`, `terminal
length 0`, `terminal width 0`, `terminal pager 0`, `set clienv rows 0`, **[1.8.1]** `no cli session paging enable`
(Onyx; the manual: "Configures CLI options for this session only"), **[1.10]** `terminal-length 0` (Lenovo ENOS; the
ENOS 8.4 command reference: "Configures the number of lines per screen displayed in the CLI for the current session.
A value of 0 disables paging.", command mode All). **Backup commands** must start with
`display `, `show `, `/export` or `clish -c "show `, or be **exactly** one of **[1.8.1]** `nv config show` (Cumulus
Linux NVUE, owner decision; exact string, no arguments: every other `nv …` command is rejected), and contain none of `;`, `|`, `&`, `>`, `<`, backtick, `$(`,
newline. Forbidden first words for any command (defence in depth): `save`, `write`, `commit`, `configure`,
`config`, `conf`, `copy`, `delete`, `erase`, `reload`, `reboot`, `reset`, `system-view`, `undo`, `set`, `add`,
`remove`, `/system`. Violations → the driver is rejected.

Example (`hpe_comware.yaml`):
```yaml
id: hpe_comware
name: 'HPE Comware 7'
version: 1
confidence: unverified
priority: 100
match:
  templates: ['hpe_comware']
  sys_object_id: ['1.3.6.1.4.1.25506.', '1.3.6.1.4.1.11.2.3.7.11.']
mode: shell
prompt: '^(<[^<>\r\n]{1,64}>|\[[^\[\]\r\n]{1,64}\])\s*$'
pre_prompt: []
enable: null
session_setup: ['screen-length disable']
commands:
  - command: 'display current-configuration'
error_patterns: ['^\s*% (Unrecognized|Incomplete|Too many|Wrong parameter)']
ignore_lines: []
secrets:
  - '\b(?:cipher|hash)\s+(?!authentication-mode\b|privacy-mode\b)(\S+)'
  - '^\s*snmp-agent community (?:(?:read|write)\s+)?(?:simple\s+|cipher\s+)?(\S+)'
  - '\b(?:authentication-mode|privacy-mode)\s+\S+\s+(?!cipher\b|simple\b)(\S+)'
  - '\b(?:key|password)\s+(?:\S+\s+)?(?:simple|cipher)\s+(\S+)'
  - '\bsecurityname (\S+)'  # [1.8.1] v1/v2c trap targets: the security name is the community
notes: 'IRF: one config for the stack. Verify on FF 5945.'
```

The other drivers (values; full files ship in the repo):

| id | match | prompt | setup | commands | ignore_lines | secrets (group 1 masked) |
|---|---|---|---|---|---|---|
| `hpe_arubaos_switch` | templates `hpe_arubaos_switch`; sysObjectID `1.3.6.1.4.1.11.2.3.7.11.` (after Comware by priority 110: Comware matches by template first) | `'^[\w.\-]{1,64}(\([\w\-]+\))?# ?$'` | `no page` | `show running-config` | `'^Running configuration:$'` | `'^\s*password (?:manager\|operator\|port-access) .*?(?:sha1\|sha256\|plaintext) (?:"([^"]+)\|([^"\s]+))'`, `'\bpassword\b.*?\b(?:sha1\|sha256\|plaintext) (?:"([^"]+)\|([^"\s]+))'`, `'^\s*snmp-server community "([^"]+)"'`, `'^\s*snmp-server host \S+ community (?:"([^"]+)\|([^"\s]+))'`, `'\bkey-value (?:"([^"]+)\|([^"\s]+))'`, `'\bkey (?:"([^"]+)\|([^"\s]+))'`, `'\b(?:auth\|priv)\s+(?:md5\|sha\S*\|des\|3des\|aes\S*)\s+(?:"([^"]+)\|([^"\s]+))'` ; `pre_prompt` "Press any key to continue" → `\n` |
| `aruba_cx` | templates `aruba_cx`; sysObjectID `1.3.6.1.4.1.47196.` | `'^[\w.\-]{1,64}# ?$'` | `no page` | `show running-config` | `'^Current configuration:$'` | `'\bciphertext (\S+)'`, `'\bplaintext (\S+)'`, `'^\s*snmp-server community (\S+)'`, `'^\s*snmp-server host .*?\bcommunity (?:(?:ciphertext\|plaintext) )?(\S+)'` |
| `checkpoint_gaia` | templates `checkpoint_gaia`; sysObjectID `1.3.6.1.4.1.2620.` | — (exec) | — | `show configuration` (fallback `clish -c "show configuration"`) | `'^# Exported by \S+ on '`, `'^# Configuration of \S+$'` (keeps hostname stable) | `'password-hash (\S+)'`, `'^(?:add\|set) snmp community (\S+)'`, `'^(?:add\|set) snmp traps receiver .*?\bcommunity (\S+)'`, `'(?:^\|[^\w-])password (\S+)'`, `'^set expert-password-hash (\S+)'`, `'\b(?:auth\|privacy)-pass-(?:phrase\|hash) (\S+)'`, `'(?:^\|[^\w-])secret (\S+)'`, `'^(?:add\|set) aaa tacacs-servers .*?\bkey (\S+)'` |
| `cisco_ios` | templates `cisco_ios`; sysObjectID `1.3.6.1.4.1.9.1.` | `'^[\w.\-:/]{1,64}[>#] ?$'`; enable when `'>\s*$'` | `terminal length 0`, `terminal width 0` | `show running-config` | `'^! (Last configuration change\|NVRAM config last updated) at'`, `'^Building configuration'`, `'^Current configuration : \d+ bytes'`, `'^ntp clock-period'` | `'^\s*enable (?:secret\|password)(?: (?:level\|<secret removed>) \d+)?(?: \d)? (\S+)'`, `'^\s*username \S+ .*?(?:secret\|password)(?: \d)? (\S+)'`, `'^\s*snmp-server community (\S+)'`, `'^\s*snmp-server host \S+ (?:informs \|traps )?(?:version (?:1\|2c\|3 \S+) )?(\S+)'`, `'\bpre-shared-key(?: (?:local\|remote))?(?: \d)? (\S+)'`, `'\bkey(?:-string)?(?: \d+)?(?: md5)?(?: \d)? (\S+)'`, `'(?:^\|[^\w-])password(?: \d)? (\S+)'`, `'\bauth (?:md5\|sha\S*) (\S+)'`, `'\bpriv (?:des\S*\|3des\|aes(?: \d+)?) (\S+)'`, `'^\s*standby(?: \d+)? authentication (?!md5\b)(?:text )?(\S+)'`, `'^\s*vrrp \d+ authentication (?!md5\b)(?:text )?(\S+)'`, `'^\s*ip nhrp authentication (\S+)'`, `'\bwpa-psk (?:ascii\|hex)(?: \d)? (\S+)'` |
| `fortigate` | templates `fortigate`; sysObjectID `1.3.6.1.4.1.12356.` | — (exec) | — | `show full-configuration` | `'^#conf_file_ver='`, `'^#buildno='` | `'\bset [\w-]+ ENC (\S+)'` (every `ENC` value is a secret). **[1.8.1]** `blocks` (nested, `config …` / `end`, quote `"`): inside `system snmp community`, `set name "<community>"`; `multiline_secrets`: `set …private-key "` to the closing quote |
| `mikrotik_routeros` | templates `mikrotik`; sysObjectID `1.3.6.1.4.1.14988.` | — (exec) | — | `/export` | `'^# \S+ \d\d:\d\d:\d\d by RouterOS'`, `'^# \d{4}-\d\d-\d\d \d\d:\d\d:\d\d by RouterOS'`, `'^# software id = '` | `'\b[\w-]*(?:password\|secret\|passphrase\|pre-shared-key\|preshared-key\|private-key\|auth-key\|md5-key\|psk\|trap-community)=(<secret removed>\S*\|"(?:[^"\\]\|\\.)*"\|\S+)'` (RouterOS 7 hides most secrets in `/export`; this covers v6 and `show-sensitive` exports). **[1.8.1]** `blocks` (section, `/<path>` headers, quote `"`): inside `snmp community`, `name=<community>` |
| **[1.8.1]** `mellanox_onyx` (unverified) | templates `mellanox_onyx`; sysObjectID `1.3.6.1.4.1.33049.1.1.1.` | `'^\S{1,64} \[[^\[\]\r\n]{1,64}\] ?[#>] ?$\|^[\w.\-]{1,64} ?[#>] ?$'`; enable when `'>\s*$'` | `no cli session paging enable` | `show running-config` | `'^#+ ?Generated at '` | `'^\s*snmp-server community (\S+)'`, `'^\s*username \S+ password(?: \d+)? (\S+)'`, `'(?:^\|[^\w-])password(?: \d+)? (\S+)'`, `'(?:^\|[^\w-])key(?: \d+)? (\S+)'`, `'\b(?:auth\|priv)\s+(?:md5\|sha\S*\|des\|3des\|aes\S*)\s+(\S+)'`, `'^\s*snmp-server host \S+ (?:informs\|traps)(?: port \d+)?(?: version (?:1\|2c))? (\S+)'`, `'\bauthentication-key \d+ \S+ (\S+)'` |
| **[1.10]** `lenovo_enos` (unverified) | templates `lenovo_enos`; sysObjectID `1.3.6.1.4.1.19046.1.18.27$` (exactly that OID: not OIDs below it, not a sibling, never the Lenovo enterprise prefix `1.3.6.1.4.1.19046.` other Lenovo products share) | `'^[\w.\-]{1,64}[>#] ?$'`; enable when `'>\s*$'` (optional enable password, as for every driver) | `terminal-length 0` | `show running-config` | — | value `(?:"([^"]*)"\|([^"\s]\S*))` (V) after: `(administrator-\|operator-\|user-\|authentication-\|privacy-)?(e)password [encrypted]`, `key` / `ekey [encrypted]` (not `lacp key`, `adminkey`, `ntp primary-key` / `secondary-key` / `trusted-key`), `radius-server` / `tacacs-server` `[primary-\|secondary-](e)key`, `md5-(e)key` / `auth-key` / `cipher-key`, `ntp message-digest-key\|authentication-key <n> md5\|sha…`, `snmp-server read-community\|write-community[-additional]`, `snmp-server community <n> name\|user-name`, `snmp-server host <ip>`, `encrypted` |
| **[1.8.1]** `sonic` (unverified) | templates `sonic` | — (exec) | — | `show runningconfiguration all` | — | `'"(?i:[a-z0-9_]*(?:passkey\|password\|passwd\|secret\|_cak\|psk\|private_key\|token))"\s*:\s*"((?:[^"\\]\|\\.)*)"'`; `structure`: keys under `SNMP_COMMUNITY`, `value` under `NTP_KEY` |
| **[1.8.1]** `nvidia_cumulus` (unverified) | templates `nvidia_cumulus` | — (exec) | — | `nv config show` | — | `structure`: keys under `readonly-community`, `readonly-community-v6`, `community-password`, `auth-md5`, `auth-sha`, `encrypt-aes`, `encrypt-des`; values of `password`, `hashed-password`, `secret`, `key`, `md5-key`, `auth-key`, `passphrase`, `pre-shared-key`, `psk`, `private-key`, `token`, `api-key`, `community` (and the key parents above when scalar), `value` under `key` / `authentication-key` / `keys` |

**[1.8.1] Masking audit** (what each shipped driver masks; certainty: (b) vendor documentation, URL in
`backend/tests/fixtures/configbackup/README.md` / `fixtures/mellanox/README.md`; (c) memory or inference,
unverified). Every driver also masks PEM `PRIVATE KEY` blocks (built in). Synthetic fixtures per driver:
`backend/tests/fixtures/configbackup/` (`tests/test_181_masking.py`).

| Driver | Masked | Not masked / open | Certainty |
|---|---|---|---|
| `cisco_ios` | enable secret / password (also `level N`), username secret / password, SNMP community (`snmp-server community`, `snmp-server host … <community>`), SNMPv3 auth / priv keys, `key` / `key-string` (TACACS+, RADIUS, key chains, ISAKMP, NTP keys, OSPF MD5), pre-shared keys, `password` (BGP neighbors, lines, PPP), **[1.8.1]** HSRP / VRRP text authentication, NHRP authentication, WPA PSK | NX-OS forms (`priv 0x…` without algorithm; NX-OS is not matched by this driver); IPsec manual keys (`set session-key …`), OSPFv3 IPsec keys; over-masking of the keyword after `key` (`key chain <name>`) kept as before | (c) |
| `aruba_cx` | every `ciphertext` / `plaintext` value (users, SNMPv3, RADIUS / TACACS+, BGP, OSPF, NTP), `snmp-server community`, **[1.8.1]** trap receiver `community` | — known | verified driver; 1.8.1 addition (c) |
| `hpe_arubaos_switch` | manager / operator passwords, `snmp-server community`, `key "…"`, SNMPv3 auth / priv, **[1.8.1]** trap receiver community, NTP `key-value` | — known | (c) |
| `hpe_comware` | `cipher` / `hash` values (communities, local users, RADIUS / HWTACACS keys, NTP, OSPF, IKE, Wi-Fi PSK), `simple` values after key / password, SNMPv3 keys, **[1.8.1]** `securityname` of trap targets (the v1/v2c community) | — known | verified driver; 1.8.1 addition (c) |
| `checkpoint_gaia` | password hashes, expert password hash, SNMPv3 pass phrases, `secret` (RADIUS, OSPF / BGP auth), TACACS+ key, **[1.8.1]** `add snmp community`, trap receiver community, `password` values | BGP MD5 written as `md5-secret` (if that form exists) | (c) |
| `fortigate` | every `ENC` value (admin / user passwords, PSKs, SNMPv3 keys, RADIUS / LDAP, Wi-Fi, HA, BGP / OSPF keys, API keys), **[1.8.1]** SNMP community `set name` inside `config system snmp community` (b), every `set …private-key "…"` multi-line value (b: type "user", PEM) | non-ENC secrets in automation webhook headers / URLs, IPsec manual-key `authkey` / `enckey` (format unknown); the quoted multi-line print form of `show full-configuration` (c) | (b) / (c) |
| `mikrotik_routeros` | `…password=`, `secret=`, `passphrase=`, `pre-shared-key=`, `private-key=`, `auth-key=`, `psk=`, **[1.8.1]** `preshared-key=` (WireGuard peers), `…md5-key=` (BGP), `trap-community=`, `/snmp community` `name=`; quoted values with escaped quotes whole | RouterOS 7 hides most secrets unless `show-sensitive`; other key names unknown | (c) |
| `mellanox_onyx` | SNMP community, usernames' passwords, `password`, `key`, SNMPv3 auth / priv, **[1.8.1]** trap host community, NTP `authentication-key` | — known | (b) for community / username [X1]; rest (c) |
| `lenovo_enos` | **[1.10]** `access user administrator-password` / `operator-password` / `user-password` / `<n> password`, SNMPv3 `authentication-password` / `privacy-password`, `snmp-server read-community` / `write-community` (and `-additional`), community table `name` / `user-name`, trap host community, RADIUS / TACACS+ host `key` (and `radius-server key` / `secondary-key`), NTP `message-digest-key … md5-key`, OSPF / RIP keys and `md5-key`, IPsec `auth-key` / `cipher-key`, BGP neighbor and VRRP passwords, any `encrypted` value | the print form of `show running-config` (quoting, `encrypted` / `ekey` forms); `ldap-server` has no key in the reference | (b) command shapes (ENOS 8.4 command reference, URL in `fixtures/configbackup/README.md`); print form (c) |
| `sonic` | values of `*passkey*`, `*password*` (SNMP_USER, LDAP bind, BGP `auth_password`, TACACS+ / RADIUS `passkey`), `*secret*`, `*_cak` (MACsec), keys under `SNMP_COMMUNITY`, `value` under `NTP_KEY` | the exact print form of `show runningconfiguration all` (indented JSON assumed; compact JSON fails closed) | (b) table / field names (sonic-buildimage YANG models and sample config_db); output shape (c) |
| `nvidia_cumulus` | keys under the NVUE identifier-secrets (`readonly-community[-v6]`, `community-password`, `auth-md5`, `auth-sha`, `encrypt-aes`, `encrypt-des`), values of password / secret / key names | whether `nv config show` nests exactly like this (both a key and a scalar shape are masked); NTP key and other secret names | (b) command shapes (NVUE reference); YAML shape (c) |

**`match_driver` vectors** (drivers above): device with template `hpe_comware` → `hpe_comware`; template
`hpe_arubaos_switch` → `hpe_arubaos_switch`; no template, sysObjectID `1.3.6.1.4.1.25506.11.1.240` →
`hpe_comware`; no template, `1.3.6.1.4.1.11.2.3.7.11.181` → `hpe_comware` (priority 100 < 110; the HP prefix is
shared — **documented ambiguity**: ArubaOS-Switch devices are identified by their template, which 2b-2 classifies
from sysDescr); sysObjectID `1.3.6.1.4.1.2620.1.6.123` → `checkpoint_gaia`; `1.3.6.1.4.1.8072.3.2.10` (net-snmp,
no template) → none; override `cisco_ios` on any device → `cisco_ios`; override with an unknown id → 422 at save.
**[1.10]** template `lenovo_enos` → `lenovo_enos`; no template, sysObjectID `1.3.6.1.4.1.19046.1.18.27` → `lenovo_enos`;
`1.3.6.1.4.1.19046.1.18.27.1`, `1.3.6.1.4.1.19046.1.18.270`, `1.3.6.1.4.1.19046.1.18.28` or any other `1.3.6.1.4.1.19046.` OID → none.

## [3] `ssh_host_keys`
| Column | Type | Constraints |
|---|---|---|
| device_id | integer | PK, FK `devices.id` ON DELETE CASCADE |
| algorithm | varchar(64) | NOT NULL — e.g. `ssh-ed25519`, `rsa-sha2-512` key type `ssh-rsa` |
| fingerprint | varchar(64) | NOT NULL — `SHA256:` + base64 (OpenSSH style, no padding) |
| public_key | text | NOT NULL — OpenSSH one-line format |
| state | text | NOT NULL DEFAULT `pinned` CHECK in host_key_state |
| presented_algorithm | varchar(64) | NULL — key seen while `changed` |
| presented_fingerprint | varchar(64) | NULL |
| presented_public_key | text | NULL |
| pinned_at | timestamptz | NOT NULL |
| changed_at | timestamptz | NULL |
| accepted_by | varchar(64) | NULL — username of the last accept |

Decisions (pure `host_key_decision(row, presented) -> accept | pin | reject_changed`): no row → `pin` (insert);
row `pinned` and same fingerprint → `accept`; row `pinned`, different → `reject_changed` (state `changed`,
`presented_*` stored); row `changed` → `reject_changed` (presented updated) until accept. **Accept** (admin, with
the fingerprint shown in the UI as a guard: request carries `fingerprint`, must equal `presented_fingerprint`, else
409 `host_key_mismatch`) → the presented key becomes the pinned key, state `pinned`. **Reset** → row deleted
(next connection pins).

## [3] `config_backup_status`
| Column | Type | Constraints |
|---|---|---|
| device_id | integer | PK, FK `devices.id` ON DELETE CASCADE |
| driver | varchar(64) | NULL — driver used by the last attempt |
| last_attempt_at | timestamptz | NULL |
| last_result | text | NULL CHECK in backup_result |
| last_error | text | NULL CHECK in backup_error |
| last_message | varchar(500) | NULL — human detail (never secrets) |
| last_trigger | text | NULL CHECK in backup_trigger |
| last_duration_ms | integer | NULL |
| last_success_at | timestamptz | NULL — last `ok` or `unchanged` |
| last_change_at | timestamptz | NULL — last stored non-initial version |
| last_unchanged_at | timestamptz | NULL |
| consecutive_failures | integer | NOT NULL DEFAULT 0 |
| next_due_at | timestamptz | NULL — next scheduled/retry/debounced run |
| pending_trigger | boolean | NOT NULL DEFAULT false — "run again after the current/limit window" |

## [3] `config_versions`
| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK identity |
| device_id | integer | NOT NULL FK `devices.id` ON DELETE CASCADE |
| collected_at | timestamptz | NOT NULL |
| trigger | text | NOT NULL CHECK in backup_trigger |
| driver | varchar(64) | NOT NULL |
| sha256 | char(64) | NOT NULL — of the normalized content |
| content | text | NOT NULL — normalized (masked when masking was on) |
| masked | boolean | NOT NULL |
| size_bytes | integer | NOT NULL |
| lines | integer | NOT NULL |
| added | integer | NOT NULL DEFAULT 0 — vs the previous version (0 for initial) |
| removed | integer | NOT NULL DEFAULT 0 |
| initial | boolean | NOT NULL — first version of the device (or first after all versions were deleted) |
| is_latest | boolean | NOT NULL |
| mask_rev | smallint | NOT NULL DEFAULT 0 — **[1.8.1]** (migration 0029) the masking revision (`netmon.configbackup.masking.MASK_REV`, 1 in 1.8.1) the content was written or re-masked with; `masked` rows below the current revision are re-masked after start-up (`netmon.configbackup.remask`: content, sha256, size_bytes, lines rewritten; id, collected_at, order, added / removed kept). Every masking change of a shipped driver bumps `MASK_REV` |

Indexes: `ix_config_versions_device (device_id, collected_at DESC)`, unique partial `ux_config_versions_latest
(device_id) WHERE is_latest`; trigram (bootstrap, `rt.trgm_enabled`) `ix_config_versions_trgm USING gin (content
gin_trgm_ops) WHERE is_latest`. `version_no` in the API = row number per device by `collected_at` (computed).

**Retention selection** (pure `select_expired(versions, now, max_versions, retention_days, min_versions)`): sort
newest first; keep index 0 (latest) and indexes < `min_versions`; from the rest delete those with index ≥
`max_versions` or `collected_at < now − retention_days`. Vectors (max 5, days 30, min 2): 7 versions all fresh →
delete the 2 oldest; versions aged 0, 40, 50 d → keep 0 and 40 (min 2), delete 50; 1 version aged 400 d → keep.

**Normalisation vectors** (pure `normalize`): Cisco raw `show running-config\r\nBuilding configuration...\r\n\r\nCurrent
configuration : 1234 bytes\r\n!\r\n! Last configuration change at 10:00:00 UTC Sun Nov 8 2026\r\nhostname r1\r\nenable
secret 9 $9$abc\r\nr1#` → `!\nhostname r1\nenable secret 9 <secret removed>\n` (masking on); ArubaOS raw with
`\x1b[24;1H\x1b[2K` sequences and `-- MORE --, next page: Space` absent (paging off) → ANSI removed; Comware
`display current-configuration\n#\n version 7.1.070\n#\n snmp-agent community read cipher $c$3$xyz\n#\nreturn\n<sw1>`
→ `#\n version 7.1.070\n#\n snmp-agent community read cipher <secret removed>\n#\nreturn\n`; the same with masking
off keeps `$c$3$xyz`; two outputs equal except an ignored line → same sha256.

## [3] Event rule action `config_backup`
`event_rules.action` gains `config_backup`: valid for trap and syslog rules, no key, no clear fields (422
otherwise). Evaluation (pure `rules.backup_triggers(record, rules) -> bool`): any enabled `config_backup` rule in
scope whose `match` matches → the device is queued (architecture § 13.2.4). These rules are evaluated when
`config_backup` is ON, independent of `event_alerts`, and are **skipped** by the 2b-3 raise/clear evaluation
(`evaluate` ignores them). `matched_rule_ids` of the record includes them.

### Built-in config-change rules (seeded by `0007`, **enabled = false**)
| builtin_key | name (en / he) | kind | priority | match | action |
|---|---|---|---|---|---|
| `syslog_comware_cfg_changed` | Comware configuration changed / שינוי תצורה Comware | syslog | 2000 | `{"severity_max":null,"facilities":[],"programs":["CFGMAN"],"text":null,"text_regex":false}` (every message of the Comware configuration-management module, e.g. `%%10CFGMAN/5/CFGMAN_CFGCHANGED: …`; the debounce merges a save and a change into one backup) | config_backup |
| `syslog_arubaos_cfg_changed` | ArubaOS-Switch configuration changed / שינוי תצורה ArubaOS | syslog | 2010 | `{"severity_max":null,"facilities":[],"programs":["mgr"],"text":"(running\|startup) config(uration)? (file )?changed","text_regex":true}` | config_backup |
| `syslog_cisco_config_i` | Cisco IOS configured / שינוי תצורה Cisco | syslog | 2020 | `{"severity_max":null,"facilities":[],"programs":[],"text":"%SYS-5-CONFIG_I","text_regex":false}` | config_backup |

Confidence: Cisco high; Comware and ArubaOS **medium** — the owner sends real lines (architecture § 13.13) and the
patterns are adjusted before they are marked verified. Turning `config_backup` ON for the first time shows "Enable
the built-in config-change triggers?" (like 2b-3).

## [3] Flow collector

### `flow_exporters`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| address | inet | NOT NULL UNIQUE — sFlow agent address / NetFlow-IPFIX UDP source |
| device_id | integer | NULL FK `devices.id` ON DELETE SET NULL |
| state | text | NOT NULL CHECK in exporter_state |
| protocols | text[] | NOT NULL DEFAULT '{}' — subset of flow_protocol seen |
| sampling_override | integer | NULL CHECK 1–1 000 000 |
| sampling_seen | integer | NULL — last effective rate |
| first_seen, last_seen | timestamptz | NOT NULL |
| records_total | bigint | NOT NULL DEFAULT 0 (updated at most once per minute) |

Auto state at first sight: attributed to a device → `accepted` (device_id set); else `pending`. A device's
source-address change re-attributes `pending` exporters on the next minute. ≤ 256 rows (more → not inserted,
`exporter_limit`).

### 1-minute tables (hypertables in Timescale mode, chunk 6 h; plain tables otherwise)
All have `time timestamptz NOT NULL` (minute start, UTC), `exporter_id integer NOT NULL` (no FK — like
`measurements`; exporter delete → background delete), `bytes bigint NOT NULL`, `packets bigint NOT NULL`, `flows
integer NOT NULL` (after sampling correction for bytes/packets; `flows` = records).

| Table | Extra columns | Key (unique index) | Other index |
|---|---|---|---|
| `flow_if_1m` | `if_index integer NOT NULL`, `direction text NOT NULL CHECK in if_direction` | `(exporter_id, if_index, direction, time)` | `(time DESC)` |
| `flow_app_1m` | `protocol smallint NOT NULL`, `port integer NOT NULL` (-1 = other) | `(exporter_id, protocol, port, time)` | `(time DESC)` |
| `flow_host_1m` | `ip inet NOT NULL`, `direction text NOT NULL CHECK in host_direction`, `other boolean NOT NULL DEFAULT false` (ip `0.0.0.0` when other) | `(exporter_id, ip, direction, other, time)` | `(time DESC)`, `(ip, time DESC)` |
| `flow_conv_1m` | `in_if integer`, `out_if integer`, `src_ip inet`, `dst_ip inet`, `protocol smallint`, `src_port integer`, `dst_port integer` (all NOT NULL; the non-service port is 0), `other boolean NOT NULL DEFAULT false` | none (insert only) | `(exporter_id, time DESC)` |

Hourly objects (bootstrap-created, architecture § 13.3.6): `flow_if_1h (time, exporter_id, if_index, direction,
bytes, packets, flows)`, `flow_app_1h (time, exporter_id, protocol, port, …)`, `flow_host_1h (time, exporter_id,
ip, direction, other, …)`. Fallback tables have PK `(exporter_id, <keys>, time)`. Timescale bootstrap SQL
(in a savepoint each; any failure → fallback tables for all three, `flows_rollup = "table"`):
```sql
SELECT create_hypertable('flow_if_1m','time', chunk_time_interval => INTERVAL '6 hours',
       if_not_exists => TRUE, migrate_data => TRUE, create_default_indexes => FALSE);   -- same for app/host/conv
CREATE MATERIALIZED VIEW IF NOT EXISTS flow_if_1h WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
  SELECT time_bucket(INTERVAL '1 hour', time) AS time, exporter_id, if_index, direction,
         sum(bytes)::bigint AS bytes, sum(packets)::bigint AS packets, sum(flows)::bigint AS flows
  FROM flow_if_1m GROUP BY 1, 2, 3, 4 WITH NO DATA;
SELECT add_continuous_aggregate_policy('flow_if_1h', start_offset => INTERVAL '6 hours',
       end_offset => INTERVAL '1 hour', schedule_interval => INTERVAL '15 minutes', if_not_exists => TRUE);
SELECT add_retention_policy('flow_if_1m', INTERVAL '<flow_minute_retention_hours> hours', if_not_exists => TRUE);
SELECT add_retention_policy('flow_if_1h', INTERVAL '<flow_rollup_retention_days> days', if_not_exists => TRUE);
-- flow_conv_1m: retention <flow_raw_retention_hours> hours; policies re-applied on settings change
```
Fallback rollup (hourly loop, last 3 complete hours, idempotent):
```sql
INSERT INTO flow_if_1h (time, exporter_id, if_index, direction, bytes, packets, flows)
SELECT date_bin(INTERVAL '1 hour', time, TIMESTAMPTZ '2000-01-01'), exporter_id, if_index, direction,
       sum(bytes), sum(packets), sum(flows)
FROM flow_if_1m WHERE time >= :from AND time < :to GROUP BY 1, 2, 3, 4
ON CONFLICT (exporter_id, if_index, direction, time)
DO UPDATE SET bytes = EXCLUDED.bytes, packets = EXCLUDED.packets, flows = EXCLUDED.flows;
```

### Services map (`backend/netmon/data/services.tsv`, pure `netmon.flows.services`)
UTF-8 TSV `protocol<TAB>port<TAB>name` (~250 rows, from the IANA service-name registry subset + common
enterprise ports: 22 ssh, 53 dns, 80 http, 123 ntp, 161/162 snmp, 389/636 ldap(s), 443 https, 445 smb, 514
syslog, 1433 mssql, 3389 rdp, 5985/5986 winrm, 8080 http-alt, 8443 https-alt, 2055/4739/6343 flows, …); protocol 6
tcp, 17 udp; ICMP (1) and ICMPv6 (58) → port 0 name `icmp`/`icmpv6`; GRE 47, ESP 50 → port 0 with protocol
names. Settings `flow_app_overrides` (≤ 200 `{protocol, port, name}`) win over the file.
`service_port(proto, sp, dp)`: proto without ports → 0; else the port present in the map (dp first, then sp);
else the lower of the two when it is < 1024; else the lower of the two ports when either is < 49152; else 0
(both ephemeral). Vectors: (6, 51000, 443) → 443; (6, 443, 51000) → 443; (17, 53000, 53) → 53; (6, 50000, 8443) →
8443; (6, 3000, 50000) → 3000; (17, 60000, 61000) → 0; (1, 0, 0) → 0.

### Decoder vectors (QA builds the datagrams with `tests/sim/flows/send_flows.py`; unit tests use bytes literals)
- v5: header count 2, sampling `0x4064` (mode 1, interval 100) → 2 records, rate 100; count 31 → `parse_error`.
- v9: template 256 (fields 8,12,7,11,4,1,2,10,14) then data → records; data before template → `no_template`; options
  template 257 with 34 = 512 → exporter rate 512; a data record whose length is shorter than the template →
  `parse_error` for that set only (other sets of the datagram still processed).
- IPFIX: template 300 with a variable-length field (65535) and an enterprise field (bit 15, PEN 9) → skipped
  correctly; withdrawal (field count 0) then data → `no_template`; 305/306 = 1/99 → rate 100.
- sFlow: expanded flow sample, sampling rate 4096, raw header (Ethernet + 802.1Q + IPv4 + TCP 51000→443),
  frame_length 1514 → 1 record bytes 1514 × 4096 = 6 201 344, packets 4096, ingress ifIndex from the sample;
  agent address 10.0.0.12 used as exporter even when the UDP source is 172.17.0.1.

### Aggregation vectors (pure `MinuteAggregator`, top_apps 2, top_hosts 1, top_conversations 1)
Records (bytes): A 10.0.0.1:51000→10.0.0.9:443 tcp 600 in_if 1 out_if 2; B 10.0.0.2:52000→10.0.0.9:443 tcp 300 in 1
out 2; C 10.0.0.1:53000→8.8.8.8:53 udp 100 in 1 out 3. → `flow_if_1m`: (1,in) 1000, (2,out) 900, (3,out) 100;
`flow_app_1m`: (6,443) 900, (17,53) 100; `flow_host_1m` src: 10.0.0.1 700 + other 300, dst: 10.0.0.9 900 + other
100; `flow_conv_1m`: (1,2,10.0.0.1,10.0.0.9,6,0,443) 600 + other 400. Sums per table = 1000.

## [3] New-device alerts

### `known_macs`
| Column | Type | Constraints |
|---|---|---|
| mac | varchar(17) | PK — `aa:bb:cc:dd:ee:ff` |
| state | text | NOT NULL CHECK in known_mac_state |
| vendor | varchar(64) | NULL — OUI snapshot |
| first_seen | timestamptz | NOT NULL |
| first_device_id | integer | NULL FK `devices.id` ON DELETE SET NULL |
| first_if_index | integer | NULL |
| first_port_name | varchar(255) | NULL — snapshot |
| first_vlan | integer | NULL |
| first_ip | varchar(45) | NULL — snapshot at detection |
| first_hostname | varchar(255) | NULL |
| last_seen | timestamptz | NOT NULL |
| last_device_id | integer | NULL FK `devices.id` ON DELETE SET NULL |
| last_if_index | integer | NULL |
| last_vlan | integer | NULL |
| detected_at | timestamptz | NULL — when it became `new` |
| ack_at | timestamptz | NULL |
| ack_by | varchar(64) | NULL |
| ack_comment | varchar(500) | NOT NULL DEFAULT '' |

Indexes: `(state, detected_at DESC)`, `(first_seen DESC)`, `(last_device_id)`. Not subject to retention (the
register is the baseline; "Forget" deletes rows; rows of MACs not seen for `newdev_forget_after_days` — default
**0 = never** — are deleted by the daily task).

### `mac_allowlist`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| prefix | varchar(17) | NOT NULL UNIQUE — normalised lower-case hex with colons: 6 hex digits (OUI, `00:1b:21`), 7 (`00:1b:21:a`), 9 (`00:1b:21:aa:b`) or 12 (full MAC) |
| bits | smallint | NOT NULL CHECK in (24, 28, 36, 48) |
| comment | varchar(200) | NOT NULL DEFAULT '' |
| created_by | varchar(64) | NULL |
| created_at | timestamptz | NOT NULL |

≤ 5000 rows. Match = the MAC's first `bits` bits equal the prefix.

### Pure rules and vectors
`is_access_port(port, view)`: (kind `physical`, lag_if_index null, not uplink, mode ≠ `trunk`, if_index ∉
excluded). Vectors: physical access, 1 MAC → true; physical, `mac_count` 40 > threshold 25 → false (uplink by
mac_count); physical with LLDP neighbour switch → false; `Trk1` member → false; mode `trunk` → false; mode null
(no VLAN data) → true; kind `mgmt` → false; excluded ifIndex → false.

`classify_sightings(sightings, known, allowlist, ctx{first_read, learning, ignore_random})` → per MAC one of
`skip_random`, `update_known`, `baseline`, `allowed`, `new`; order exactly as architecture § 13.4 rules 2–7.
Vectors: `02:00:00:aa:00:02` ignore_random → `skip_random`; `01:00:5e:00:00:01` (multicast) → `skip_random`;
known MAC → `update_known`; unknown + first_read → `baseline`; unknown + learning → `baseline`; unknown + OUI
`3c:a8:2a` allow-listed → `allowed`; unknown otherwise → `new`; 25 `new` in one run → 20 events + 1 summary.

Settings: `newdev_learning_days` (0–60, default 7), `newdev_learning_until` (timestamptz, set by the first ON;
read-only in the API except through "Restart learning"), `newdev_scope_group_ids` (int[], ≤ 100, [] = all),
`newdev_ignore_random_macs` (bool, true), `newdev_condition_clear_min` (10–10080, 1440), `newdev_forget_after_days`
(0 or 30–3650, 0). Per-switch "first read since ON" is tracked in `port_inventory_status.newdev_baselined_at`
(timestamptz NULL, new column; cleared for all rows when the feature is turned ON).

## [3] Users, SSO

`users.source` gains `oidc` (check updated). `users_source_password_check` unchanged (`oidc` users have no
password). `external_id` holds the Entra `oid` for `oidc` users (GUID lower-case, 36 chars with dashes — column
widened to `varchar(64)` already). Sessions: JWT claim `am` (`password` | `kerberos` | `oidc` | absent = password).

### Kerberos settings (key `kerberos`)
```json
{ "realms": ["EXAMPLE.NET"],            // accepted client realms (upper-case), 1–8
  "auto_login": true,
  "keytab_enc": "v1:…",                // stored only; AAD b"kerberos.keytab"; API: keytab_set, keytab_entries
  "keytab_uploaded_at": "2026-11-08T10:00:00Z" }
```
Default: realms derived from `ldap.domain` upper-cased when empty, auto_login true, no keytab. Turning the feature
ON requires a keytab with ≥ 1 entry and `feature_ldap_enabled` (422 `details` with the missing parts).

**Keytab parser vectors** (pure `parse_keytab(bytes) -> [{principal, kvno, enctype}]`): file version `0x0502`,
entries `int32 size` (negative = deleted, skipped), principal components with realm, name type, timestamp, kvno8
(and the optional 32-bit kvno at the end of the entry when present), enctype, key. Version `0x0501` → 422
`invalid_keytab`; truncated → 422; enctype 23 only → warning `rc4_only`; no `HTTP/` principal → warning
`no_http_principal`.

**Principal → account** (pure `kerberos_pure.split_principal`): `jdoe@EXAMPLE.NET` → (`jdoe`, `EXAMPLE.NET`);
`JDoe@example.net` → realm upper-cased; `HTTP/x@EXAMPLE.NET` (service principal) → refused `sso_failed`;
`a@b@C` → refused. sAMAccountName = the name part (AD Kerberos principal names equal sAMAccountName).

**NTLM detection vectors** (`token_mech`): `NTLMSSP\0…` → `ntlm`; SPNEGO NegTokenInit (`0x60 … 1.3.6.1.5.5.2`) with
mechTypes [`1.2.840.48018.1.2.2` (MS KRB5), `1.2.840.113554.1.2.2`] → `kerberos`; mechTypes [`1.3.6.1.4.1.311.2.2.10`
(NTLM)] only → `ntlm`; NegTokenInit with Kerberos mechTypes but an NTLMSSP mechToken → `ntlm`; garbage → `invalid`.

### OIDC settings (key `oidc`)
```json
{ "tenant_id": "00000000-0000-0000-0000-000000000000",
  "client_id": "11111111-1111-1111-1111-111111111111",
  "client_secret_enc": "v1:…",           // AAD b"oidc.client_secret"; API: client_secret (write-only), client_secret_set
  "client_secret_expires_at": null,      // optional date entered by the admin (reminder only)
  "role_source": "app_roles",            // "app_roles" | "groups"
  "admin_values": ["NetMon.Admin"],      // app role values, or group object ids when role_source = groups (≤ 16)
  "viewer_values": ["NetMon.Viewer"],
  "button_label": null }                 // optional, else "Sign in with Microsoft"
```
Turning `sso_oidc` ON validates tenant/client ids (GUIDs), a stored secret, and ≥ 1 admin or viewer value (422).
Process env `NETMON_OIDC_AUTHORITY` (default `https://login.microsoftonline.com`, tests only).

**id_token validation vectors** (pure `oidc.validate_claims(claims, cfg, nonce, now)`): valid → ok; `iss` other
tenant → `sso_failed`; `aud` other client → `sso_failed`; `exp` = now − 301 s → `sso_failed`; `exp` = now − 299 s →
ok (leeway); `nonce` mismatch → `sso_failed`; `roles` [`NetMon.Viewer`] → viewer; [`NetMon.Admin`,
`NetMon.Viewer`] → admin; [] → `not_in_group`; role_source groups with `_claim_names.groups` → `oidc_group_overage`.

## [3] Port flapping episodes (for reports)
### `port_flap_episodes`
| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK identity |
| device_id | integer | NOT NULL FK `devices.id` ON DELETE CASCADE |
| if_index | integer | NOT NULL |
| port_name | varchar(255) | NOT NULL DEFAULT '' |
| started_at | timestamptz | NOT NULL |
| ended_at | timestamptz | NULL |
| transitions | integer | NOT NULL |

Written by the 2b-3 flapping tracker (insert at start, update at end and on each transition, at most once per 10 s)
while `flapping` is ON. Index `(started_at DESC)`, `(device_id, started_at DESC)`. Retention with
`event_retention_days`.

## [3] Reports

### `reports`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| name | varchar(128) | NOT NULL UNIQUE (case-insensitive) |
| enabled | boolean | NOT NULL DEFAULT true |
| language | text | NOT NULL CHECK in language |
| scope_group_ids | integer[] | NOT NULL DEFAULT '{}' — recursive; with `scope_device_ids` both empty = everything |
| scope_device_ids | integer[] | NOT NULL DEFAULT '{}' |
| sections | text[] | NOT NULL — ordered, distinct, ⊆ report_section, ≥ 1 |
| schedule | text | NOT NULL CHECK in report_schedule |
| weekday | smallint | NULL — 1 (Mon)–7, iff weekly |
| month_day | smallint | NULL — 1–28, iff monthly |
| send_time | varchar(5) | NULL — `HH:MM`, iff weekly/monthly |
| email_to | text[] | NOT NULL DEFAULT '{}' — ≤ 50 addresses |
| channel_ids | integer[] | NOT NULL DEFAULT '{}' — notification channels (email/teams/telegram/webhook) |
| next_run_at | timestamptz | NULL |
| last_run_id | bigint | NULL |
| created_at, updated_at | timestamptz | |

### `report_runs`
| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK identity |
| report_id | integer | NULL FK `reports.id` ON DELETE SET NULL (on-demand runs of unsaved definitions: NULL) |
| report_name | varchar(128) | NOT NULL — snapshot |
| trigger | text | NOT NULL CHECK in (`schedule`,`manual`) |
| period_start, period_end | timestamptz | NOT NULL |
| started_at, finished_at | timestamptz | `finished_at` NULL while running |
| status | text | NOT NULL CHECK in (`running`,`ok`,`partial`,`failed`) — partial = some deliveries failed |
| language | text | NOT NULL |
| data | jsonb | NOT NULL — `ReportData` (api.md) |
| html | text | NULL — the rendered email/page HTML (≤ 2 MB) |
| deliveries | jsonb | NOT NULL DEFAULT '[]' — `[{"target": "email:ops@example.net" \| "channel:4", "ok": true, "error": null, "at": "…"}]` |
| created_by | varchar(64) | NULL |

Index `(report_id, started_at DESC)`, `(started_at DESC)`. Retention `report_retention_days` (30–3650, 400).

### Report vectors (pure `availability`, period 2026-11-02T00:00 → 2026-11-09T00:00 = 168 h)
1. Last change before the period → `up`; changes: down at +10 h, up at +12 h → measured 168 h, downtime 2 h,
   availability 98.81 %, outages 1, longest 2 h.
2. As 1 plus a maintenance window +11 h → +13 h covering the device → measured 166 h, downtime 1 h → 99.40 %.
3. `down` from before the period until +1 h, then `unreachable` +1 h → +5 h, then `up` → measured 164 h, downtime 1 h
   → 99.39 %, outages 1 (the outage started before the period: counted, longest = 1 h within the period).
4. Sensor created at +100 h (first event `unknown`→`up`), never down → measured 68 h, 100.00 %.
5. Paused the whole period → measured 0 → `null` ("n/a").
6. `warning` for 20 h, otherwise up → 100.00 %.
Group: devices of vectors 1 (168 h measured, 98.81) and 4 (68 h, 100) → (166 + 68) / (168 + 68) = 99.15 %.
Schedule vectors (tz `Asia/Jerusalem`): weekly Monday 07:47 created Sunday 2026-11-08 12:00 → next 2026-11-09T05:47Z
(IST +2), period 2026-11-02T00:00+02 → 2026-11-09T00:00+02; monthly day 1 07:47 on 2026-03-31 → next
2026-04-01T04:47Z (IDT +3), period March (2026-03-01T00:00+02 → 2026-04-01T00:00+03, 743 h).

## [3] NOC kiosk screens

### `kiosk_screens`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| name | varchar(128) | NOT NULL UNIQUE |
| enabled | boolean | NOT NULL DEFAULT true |
| token_hash | char(64) | NOT NULL UNIQUE — SHA-256 hex of the token |
| token_prefix | varchar(12) | NOT NULL — `nmk_` + 8 chars (display) |
| allowed_sources | text[] | NOT NULL — 1–64 IPs/CIDRs (IPv4/IPv6), validated |
| scope_group_id | integer | NULL FK `groups.id` ON DELETE SET NULL (NULL = everything) |
| widgets | text[] | NOT NULL — ordered, distinct, ⊆ kiosk_widget, ≥ 1 |
| language | text | NOT NULL CHECK in language |
| show_addresses | boolean | NOT NULL DEFAULT false |
| refresh_s | integer | NOT NULL DEFAULT 30 CHECK 10–300 |
| last_seen_at | timestamptz | NULL (updated at most once per minute) |
| last_seen_ip | varchar(45) | NULL |
| created_at, updated_at | timestamptz | |

Token `nmk_` + `secrets.token_urlsafe(32)` (43 chars). Guard vectors (pure `kiosk.guard(ip, sources)`):
`10.1.2.3` in [`10.1.2.0/24`] → ok; `10.1.3.1` → deny; `::ffff:10.1.2.3` normalised → ok; [] → deny (cannot be
saved anyway).

## [3] Chat acknowledge

### `chat_identities`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK |
| user_id | integer | NOT NULL FK `users.id` ON DELETE CASCADE |
| provider | text | NOT NULL CHECK in chat_provider |
| external_id | varchar(64) | NOT NULL — Telegram `from.id` as text |
| display | varchar(128) | NOT NULL DEFAULT '' — `@username` or first/last name |
| linked_at | timestamptz | NOT NULL |
| last_used_at | timestamptz | NULL |

Unique `(provider, external_id)` (one NetworkMonitor user per Telegram account); a user may link several.

### `chat_link_codes`
| Column | Type | Constraints |
|---|---|---|
| code_hash | char(64) | PK — SHA-256 of the normalised code (upper-case, no `NM-`) |
| user_id | integer | NOT NULL FK `users.id` ON DELETE CASCADE |
| provider | text | NOT NULL |
| expires_at | timestamptz | NOT NULL — created + 10 min |
| used_at | timestamptz | NULL |

At most 3 unexpired codes per user (oldest replaced); rows deleted 1 day after expiry.

### `telegram_poll_state`
| Column | Type | Constraints |
|---|---|---|
| bot_key | char(64) | PK — SHA-256 of the bot token |
| bot_username | varchar(64) | NULL — from `getMe` |
| next_offset | bigint | NOT NULL DEFAULT 0 |
| state | text | NOT NULL DEFAULT `idle` — `idle` \| `polling` \| `error` |
| last_error | varchar(500) | NULL |
| updated_at | timestamptz | NOT NULL |

### Channel config additions (`notification_channels.config`)
- `telegram`: `ack_buttons` (bool, default false), `ack_link` (bool, default false; URL button, used only when
  `ack_buttons` is false).
- `teams`: `ack_link` (bool, default true).
- `email`: `ack_link` (bool, default false).
Buttons/links are added only when `chat_ack` is ON (link: and `public_base_url` is set), for stages problem,
escalation and reminder.

### Ack token vectors (pure `chatack.tokens`, key = 32 bytes `0x01…0x20` in tests)
`encode(sensor_id=7, event_id=991, exp_min=29_400_000)` → `a1.` + 38 base64url chars (length 41); `decode` of it →
(7, 991, 29 400 000); one flipped character → `invalid`; `exp_min` < now → `expired`; prefix `a2.` → `invalid`;
length ≠ 41 → `invalid`.

## [3] Events additions
- `config_change`: `device_id` set, `sensor_id` = the device's `config_backup` sensor or NULL, `old_status` /
  `new_status` NULL, message `Configuration changed (+12 −3 lines), version 37` (en, built from fields by the UI).
- `new_device`: `device_id` = the switch, `sensor_id` = its `new_mac` sensor or NULL, message as architecture §
  13.4; summary rows `+N more new devices on …`.
- Timeline kinds `config` (from `config_change`) and `new_mac` (from `new_device`) read these via `ix (device_id,
  time DESC)`.

## [3] Settings keys
| Key | Type | Default | Limits / meaning |
|---|---|---|---|
| `feature_*_enabled` (8 new keys) | bool | `false` | § [3] Feature toggles |
| `config_backup_time` | `HH:MM` | `"02:47"` | local time |
| `config_backup_window_min` | int | 60 | 0–720 (0 = all at once, still capped by concurrency) |
| `config_backup_concurrency` | int | 4 | 1–16 |
| `config_backup_timeout_s` | int | 120 | 30–600 |
| `config_backup_mask_secrets` | bool | true | |
| `config_backup_max_versions` | int | 100 | 2–1000 |
| `config_backup_min_versions` | int | 10 | 1–100, ≤ max |
| `config_backup_retention_days` | int | 365 | 7–3650 |
| `config_backup_fail_threshold` | int | 1 (**1.8.0**; was 2 — an install that never saved it follows the new default) | 1–10 |
| `config_backup_run_report` | bool | true | **[backup-report]** one report per backup run (false: one message per device, as 1.7.0) |
| `config_change_alert` | bool | false | condition `config_changed` on changes |
| `config_change_clear_min` | int | 60 | 5–10080 |
| `flow_max_records_per_s` | int | 10000 | 1000–50000 |
| `flow_top_conversations` | int | 500 | 50–5000 |
| `flow_top_hosts` | int | 200 | 20–2000 |
| `flow_top_apps` | int | 100 | 10–1000 |
| `flow_raw_retention_hours` | int | 24 | 1–168 |
| `flow_minute_retention_hours` | int | 48 | 24–336 (must exceed the cagg start_offset 6 h; ≥ 24 enforced) |
| `flow_rollup_retention_days` | int | 30 | 7–400 |
| `flow_top_limit_max` | int | 100 | 10–5000. **[1.11 F]** the largest `limit` of `/api/flows/top/*` and `/api/flows/series` (was a fixed 100). The lists are read from the per-minute summaries, which keep at most `flow_top_conversations` (≤ 5000) rows, so a larger bound would show nothing more |
| `flow_app_overrides` | object[] | [] | ≤ 200 `{protocol, port, name}` |
| `newdev_*` | | | § [3] New-device alerts |
| `kerberos` | object | above | |
| `oidc` | object | above | |
| `report_retention_days` | int | 400 | 30–3650 |
| `chat_ack_ttl_h` | int | 168 | 1–720 |
| `telegram_poll_timeout_s` | int | 50 | 10–50 |

Process env: `NETMON_NETFLOW_PORT` (2055), `NETMON_IPFIX_PORT` (4739), `NETMON_SFLOW_PORT` (6343),
`NETMON_FLOW_HOST` (`0.0.0.0`), `NETMON_OIDC_AUTHORITY` (tests).

## [3] Phase 3 migration (`0007`)
File `backend/netmon/migrations/versions/0007_phase3.py`, `revision = "0007"`, `down_revision = "0006"`. Plain
PostgreSQL DDL only (hypertables, continuous aggregates, hourly fallback tables and trigram indexes are created by
the bootstrap).

`upgrade()`:
1. `sensors_type_check` re-added with the 2b-3 types + `'config_backup','new_mac'`; `ux_sensors_event_type`
   recreated with the five passive types; `devices.event_sensor_optout` values check widened accordingly (API
   validation).
2. `events_kind_check` + `'config_change','new_device'`.
3. `users_source_check` + `'oidc'` (and `users_username_check` gains `source = 'oidc'`: 1–64 characters, no
   control characters or white space); `audit_log_source_check` + `'oidc'` (OIDC sign-ins).
4. `event_conditions` source check + `'backup_failed','host_key','config_changed','new_mac'`; `event_rules`
   action check + `'config_backup'` (and the table CHECK: `config_backup` rows have no key/clear fields); seed the
   3 built-in config-change rules (English names, `enabled = false`).
5. `groups.ssh_credentials jsonb NULL`; `devices.ssh_credentials jsonb NULL`, `config_backup text NOT NULL
   DEFAULT 'auto'` (+ check), `config_backup_driver varchar(64)`, `newdev_excluded_ports integer[] NOT NULL DEFAULT
   '{}'`.
6. `port_inventory_status.newdev_baselined_at timestamptz NULL`.
7. `CREATE TABLE ssh_host_keys`, `config_backup_status`, `config_versions` (+ indexes).
8. `CREATE TABLE flow_exporters`, `flow_if_1m`, `flow_app_1m`, `flow_host_1m`, `flow_conv_1m` (+ btree indexes).
9. `CREATE TABLE known_macs`, `mac_allowlist`.
10. `CREATE TABLE port_flap_episodes`.
11. `CREATE TABLE reports`, `report_runs`.
12. `CREATE TABLE kiosk_screens`.
13. `CREATE TABLE chat_identities`, `chat_link_codes`, `telegram_poll_state`.

`downgrade()` (reverse): `DROP MATERIALIZED VIEW IF EXISTS flow_if_1h, flow_app_1h, flow_host_1h CASCADE` and
`DROP TABLE IF EXISTS` the same names (whichever the bootstrap created); drop the tables of steps 13 → 7; drop the
columns of steps 6 and 5; `DELETE FROM event_rules WHERE action = 'config_backup'`, restore the action and
condition-source checks after `DELETE FROM event_conditions WHERE source IN (…new…)`; `UPDATE audit_log SET source = NULL WHERE source = 'oidc'` (with the
append-only trigger `audit_log_immutable` disabled for that statement), restore the audit source check; `DELETE FROM
users WHERE source = 'oidc'`, restore the user checks; `DELETE FROM events WHERE kind IN ('config_change','new_device')`,
restore the kind check; `DELETE FROM sensors WHERE type IN ('config_backup','new_mac')`, restore the type check
and `ux_sensors_event_type`. Settings rows stay (harmless).

# **[3b]** Phase 3b additions

Scope: the "Ask the network" assistant (Amazon Bedrock Converse with read-only tools) and 10 AI features. All
schema changes are in **migration `0010`** ([§ Phase 3b migration](#3b-phase-3b-migration-0010)). Everything is
additive. API shapes: [api.md § Phase 3b](api.md#3b-phase-3b-contract). Components and flows:
[architecture.md § 14](architecture.md#14-phase-3b-ask-the-network-assistant-and-ai-features-amazon-bedrock).

## [3b] Enum changes

| Name | Values |
|---|---|
| `feature` | … 19 values of 2b-3 + 3, **[3b]** `assistant`, `ai_explain_alert`, `ai_correlation`, `ai_alert_notes`, `ai_config_diff`, `ai_syslog_digest`, `ai_rule_drafts`, `ai_template_drafts`, `ai_knowledge`, `ai_chat_ask`, `ai_report_summary` (28 toggles in total; Teams and API tokens are not toggles) |
| **[3b]** `assistant_purpose` | `ask`, `explain`, `incident`, `alert_note`, `diff_explain`, `digest`, `rule_draft`, `template_draft`, `chat_ask`, `report_summary`, `test`, `title` (the neutral audit title of a question, light model) |
| **[3b]** `assistant_channel` | `web`, `telegram` |
| **[3b]** `conversation_kind` | `chat`, `explain`, `rule_draft`, `template_draft` |
| **[3b]** `message_role` | `user`, `assistant` |
| **[3b]** `message_status` | `running`, `complete`, `cancelled`, `error`, `limit_reached` |
| **[3b]** `artifact_kind` | `explain`, `incident_summary`, `alert_note`, `diff_explain`, `digest`, `rule_draft`, `template_draft`, `report_summary` |
| **[3b]** `artifact_status` | `ok`, `failed`, `skipped`, `running` |
| **[3b]** `incident_state` | `open`, `resolved`, `stale` |
| **[3b]** `walk_status` | `running`, `ok`, `partial`, `failed`, `cancelled` |
| **[3b]** `auth_mode` | `roles_anywhere`, `access_key`, `default_chain` |
| **[3b]** `proxy_mode` | `env`, `direct`, `custom` |

## [3b] Feature toggles

Keys `feature_<name>_enabled` (bool, **default `false`**, also on upgraded installs; no migration writes them).
`feature_assistant_enabled` and `feature_ai_knowledge_enabled` can be turned ON only through their configure-first
endpoints with a valid `test_id` (architecture § 14.2.6); `PUT /api/settings` setting them to `true` →
`422 assistant_test_required`; `false` is accepted there. `feature_assistant_enabled` ON requires
`feature_audit_enabled` ON, and `audit` cannot be turned OFF while `assistant` is ON (`422 feature_dependency`).

| Key | ON | OFF means exactly |
|---|---|---|
| `feature_assistant_enabled` | credentials provider, agent executor, `/assistant`, conversations, usage | running questions cancelled; credentials dropped from memory; `/api/assistant/*` 409 except `GET/PUT /api/assistant/settings`, `POST /api/assistant/test`, `POST|DELETE /api/assistant/cert`, `POST /api/assistant/models`, `GET /api/assistant/usage` (prepare, review cost); every AI feature idles; conversations, usage, artifacts kept; retention still runs |
| `feature_ai_explain_alert_enabled` | *Explain* buttons, `POST /api/assistant/explain` | endpoint 409, buttons hidden; stored explanations kept (readable in conversations) |
| `feature_ai_correlation_enabled` | correlation listener, incident API, WS `incident.update` | listener stopped (open incidents set `stale`); `/api/incidents*` 409; incidents kept |
| `feature_ai_alert_notes_enabled` | note worker, `alert_rules.ai_note` honoured | no note jobs (queue dropped); `ai_note` flags kept and ignored; alerts unchanged |
| `feature_ai_config_diff_enabled` | `POST /api/assistant/config-diff/explain`, risk flags in the diff view | endpoint 409; flags not shown; stored explanations kept |
| `feature_ai_syslog_digest_enabled` | digest scheduler, digest API, signature register updates | scheduler stopped; `/api/assistant/digests*` 409; digests and signatures kept |
| `feature_ai_rule_drafts_enabled` | `POST /api/assistant/rule-drafts` | 409; the rule forms hide *Describe* |
| `feature_ai_template_drafts_enabled` | walks and drafts | running walks cancelled; `/api/assistant/template-drafts*` 409; `POST /api/device-templates/user` stays available (normal admin feature) |
| `feature_ai_knowledge_enabled` | `search_knowledge` offered | tool not offered; `GET/PUT /api/assistant/knowledge` and `POST /api/assistant/knowledge/test` stay available |
| `feature_ai_chat_ask_enabled` | `/ask` handled by the phase-3 poller for channels with `ai_ask` | `/ask` answered "Asking is turned off" (only while the poller runs for `chat_ack`), no question started |
| `feature_ai_report_summary_enabled` | `reports.ai_summary` honoured | reports render without the summary (`ai_summary_status = "disabled"`) |

## [3b] Settings

### Assistant connection and data sharing (key `assistant`, object)
```json
{ "auth_mode": "roles_anywhere",                  // roles_anywhere | access_key | default_chain
  "region": "us-east-1",                          // required; [a-z]{2}(-gov)?-[a-z]+-\d; default us-east-1
                                                   //   (owner: us-east-1 + us. profile recommended;
                                                   //   il-central-1 + global. profile supported)
  "model_id": "",                                  // required to enable, 1–256 chars, [A-Za-z0-9.:/_-];
                                                   //   no default (never hard-coded); global. → warning
  "model_id_light": null,                          // optional, same syntax
  "endpoint_url": null,                            // null = https://bedrock-runtime.<region>.amazonaws.com
  "control_endpoint_url": null,                    // optional, for List models
  "proxy_mode": "env", "proxy_url": null,          // custom: http(s)://host:port, no userinfo
  "prompt_caching": true,
  "access_key_id": null,                           // AKIA/ASIA + 16 [A-Z0-9]
  "secret_access_key_enc": null,                   // AAD b"assistant.secret_access_key"; API: secret_access_key (write-only), _set, _unreadable
  "session_token_enc": null,                       // optional session token of temporary credentials (ASIA… ids, e.g.
                                                   //   IAM Identity Center / STS), ≤ 4096 base64 chars, AAD
                                                   //   b"assistant.session_token"; API: session_token (write-only, "" clears),
                                                   //   session_token_set, session_token_unreadable; sent as X-Amz-Security-Token
  "access_key_created_at": null,                   // optional date, reminder only
  "ra_region": null,                               // null = region
  "ra_endpoint_url": null,
  "ra_trust_anchor_arn": null,                     // arn:aws[a-z-]*:rolesanywhere:<region>:<12 digits>:trust-anchor/<uuid>
  "ra_profile_arn": null,                          // …:profile/<uuid>
  "ra_role_arn": null,                             // arn:aws[a-z-]*:iam::<12 digits>:role/<path/name>
  "ra_session_seconds": 3600,                      // 900–43200
  "ra_cert_pem": null, "ra_chain_pem": null,       // public; stored as uploaded (normalised PEM)
  "ra_key_enc": null,                              // PKCS#8 PEM, AAD b"assistant.ra_key"; never returned
  "ra_cert_uploaded_at": null,
  "ra_csr_pem": null, "ra_csr_subject": null,      // [3b owner] Generate CSR: pending CSR (public)
  "ra_csr_key_enc": null,                          // its key, PKCS#8 PEM, AAD b"assistant.ra_csr_key"; never returned
  "ra_csr_created_at": null,
  "last_test": null,                               // {"ok", "at", "by", "error_code"} of the last Test
  "send_config_excerpts": false,
  "redact_internal_ips": true,                     // [1.4.0] default true (pentest finding B); a row without the key → true
  "internal_cidrs": [],                            // ≤ 64 extra CIDRs treated as internal
  "chat_redact_ips": true,
  "prices": { "currency": "USD", "input_per_mtok": null, "output_per_mtok": null,
              "cache_read_per_mtok": null, "cache_write_per_mtok": null },  // numbers ≥ 0, ≤ 1000
                                                   // currency label, default USD (the cost cap is in it);
                                                   // one price set for every model
  "chat_models": [] }                              // [3b owner] [{"id": <model id, MODEL syntax>, "label": str|null
                                                   //   (≤ 60)}], ≤ 8, unique ids; models an admin may pick in the
                                                   //   chat composer. Allowed list = model_id first (always, the
                                                   //   default) + these; [] = model_id + model_id_light (if set).
                                                   //   Not a connection field (no test_id). Telegram /ask and the
                                                   //   AI features keep model_id / model_id_light
```
Validation per auth mode when enabling/testing: `roles_anywhere` needs the three ARNs + a certificate and key
(uploaded or host files); `access_key` needs both key fields, and an `ASIA…` (temporary) key id also needs
`session_token_enc` (otherwise the Test fails at the credentials step with `aws_session_token_required`; a set
token adds the warning `temporary_credentials`); `default_chain` needs nothing else. ARNs' account
ids must be equal (warning, not error). A connection-field change while ON needs a `test_id`
(architecture § 14.2.6). **Connection fields** (hashed for `test_id`): `auth_mode`, `region`, `model_id`,
`model_id_light`, `endpoint_url`, `control_endpoint_url`, `proxy_mode`, `proxy_url`, `prompt_caching`,
`access_key_id`, SHA-256 of the decrypted secret key, SHA-256 of the decrypted session token, every `ra_*` field (cert/chain/key by SHA-256).

### Knowledge Base (key `assistant_kb`, object)
```json
{ "knowledge_base_id": "ABCDEFGHIJ",   // [0-9A-Z]{10}
  "region": null,                      // null = assistant.region
  "endpoint_url": null,                // null = https://bedrock-agent-runtime.<region>.amazonaws.com
  "results": 5,                        // 1–10
  "min_score": 0.0,                    // 0–1
  "description": "IT runbooks and network diagrams" }   // ≤ 300 chars, shown to the model
```
KB connection fields for its `test_id`: all of the above except `description`, plus the assistant connection hash.

### Scalar keys
| Key | Type | Default | Limits / meaning |
|---|---|---|---|
| `feature_*_enabled` (11 new keys) | bool | `false` | § [3b] Feature toggles |
| `assistant_daily_questions_per_user` | int | 50 | 1–1000 |
| `assistant_monthly_token_cap` | int | 5000000 | 100000–1000000000 (input + output + 10 % of cache reads + cache writes) |
| `assistant_monthly_cost_cap` | number \| null | null | ≥ 0, USD (the prices' currency); admin setting, effective only with prices; questions stop at it, background work at `assistant_background_stop_pct` |
| `assistant_background_stop_pct` | int | 80 | 10–100 |
| `assistant_max_model_calls` | int | 8 | 2–15 |
| `assistant_max_tool_calls` | int | 12 | 1–30 |
| `assistant_max_output_tokens` | int | 2000 | 256–8192 |
| `assistant_question_timeout_s` | int | 120 | 30–300 |
| `assistant_max_concurrent` | int | 4 | 1–16 |
| `assistant_context_budget_tokens` | int | 40000 | 8000–150000 |
| `assistant_retention_days` | int | 90 | 1–730 |
| `assistant_artifact_retention_days` | int | 180 | 7–730 |
| `correlation_window_min` | int | 5 | 1–30 |
| `correlation_min_alerts` | int | 3 | 2–50 |
| `correlation_attach_to_alert` | bool | false | |
| `correlation_daily_summaries` | int | 50 | 0–500 |
| `alert_note_timeout_s` | int | 45 | 10–120 |
| `alert_notes_daily_cap` | int | 100 | 0–5000 |
| `config_diff_auto` | bool | false | explain the latest change automatically when the diff view opens |
| `config_diff_daily_cap` | int | 50 | 0–500 |
| `digest_time` | `HH:MM` | `"07:17"` | local time |
| `digest_language` | `"en"` \| `"he"` \| null | null | null = `default_language` |
| `digest_email_to` | string[] | [] | ≤ 20 addresses |
| `digest_channel_ids` | int[] | [] | Teams/Telegram/email channel ids, ≤ 10 |
| `chat_ask_per_user_hour` | int | 10 | 1–60 |

## [3b] `assistant_conversations`
| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK identity |
| user_id | integer | NOT NULL FK `users.id` ON DELETE CASCADE |
| kind | text | NOT NULL DEFAULT 'chat' CHECK in conversation_kind |
| channel | text | NOT NULL DEFAULT 'web' CHECK in assistant_channel |
| title | varchar(200) | NOT NULL — first question cut to 80 chars (rename ≤ 200) |
| language | varchar(2) | NOT NULL DEFAULT 'en' — of the last question |
| ref_sensor_id | integer | NULL FK `sensors.id` ON DELETE SET NULL — `explain` |
| ref_event_id | bigint | NULL — `explain` (no FK: events may be retention-deleted) |
| redaction_map | jsonb | NOT NULL DEFAULT '{}' — `{"IP-1": "10.0.0.9", …}` (never sent to the model) |
| known_refs | text[] | NOT NULL DEFAULT '{}' — refs issued by tools in this conversation (≤ 5000, oldest dropped) |
| message_count | integer | NOT NULL DEFAULT 0 |
| created_at, updated_at, last_message_at | timestamptz | NOT NULL DEFAULT now() |

Indexes: `(user_id, last_message_at DESC)`, `(last_message_at)` (retention), `(ref_sensor_id, ref_event_id) WHERE kind = 'explain'`.

## [3b] `assistant_messages`
| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK identity |
| conversation_id | bigint | NOT NULL FK ON DELETE CASCADE |
| seq | integer | NOT NULL — 1, 2, … within the conversation; UNIQUE (conversation_id, seq) |
| role | text | NOT NULL CHECK in message_role |
| purpose | text | NOT NULL CHECK in assistant_purpose |
| content | text | NOT NULL DEFAULT '' — user: the question as typed (≤ 2000); assistant: final answer Markdown with validated `nm:` links, de-tokenised |
| notes | jsonb | NOT NULL DEFAULT '[]' — texts of intermediate rounds `[{"round": 1, "text": "…"}]` |
| sources | jsonb | NOT NULL DEFAULT '[]' — `[{"ref": "device/12", "label": "core-sw"}]`; KB sources `{"ref": "kb/1", "label": "…", "url": "…"}` |
| converse_turns | jsonb | NULL — assistant only: the Converse messages of this exchange as sent (toolUse + toolResult blocks, redacted, capped); ≤ 512 KiB |
| status | text | NOT NULL DEFAULT 'complete' CHECK in message_status |
| error_code | varchar(64) | NULL |
| notices | text[] | NOT NULL DEFAULT '{}' — `limit_reached`, `truncated_context`, `kb_unavailable`, `usage_estimated` (no Bedrock usage metadata: tokens estimated), … |
| stop_reason | varchar(32) | NULL — last Bedrock `stopReason` |
| model_id | varchar(256) | NULL |
| model_calls, tool_calls | integer | NOT NULL DEFAULT 0 |
| input_tokens, output_tokens, cache_read_tokens, cache_write_tokens | integer | NOT NULL DEFAULT 0 |
| cost_estimate | numeric(12,6) | NULL — null without prices |
| duration_ms | integer | NULL |
| feedback | smallint | NULL CHECK in (-1, 1) |
| feedback_comment | varchar(1000) | NULL |
| created_at | timestamptz | NOT NULL DEFAULT now() |
| finished_at | timestamptz | NULL |

Index: `(conversation_id, seq)` (unique). At startup, rows still `running` become `error` with `error_code =
'interrupted'`.

## [3b] `assistant_tool_calls`
| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK identity |
| message_id | bigint | NOT NULL FK `assistant_messages.id` ON DELETE CASCADE |
| seq | integer | NOT NULL |
| round | smallint | NOT NULL — model call number |
| tool_use_id | varchar(64) | NOT NULL — Bedrock `toolUseId` |
| tool | varchar(64) | NOT NULL |
| arguments | jsonb | NOT NULL — as validated (placeholders translated back are **not** stored; the model's form is stored) |
| ok | boolean | NOT NULL |
| error_code | varchar(64) | NULL |
| rows | integer | NULL |
| result_bytes | integer | NOT NULL DEFAULT 0 |
| truncated | boolean | NOT NULL DEFAULT false |
| duration_ms | integer | NOT NULL |
| started_at | timestamptz | NOT NULL |

Index `(message_id, seq)`.

## [3b] `assistant_usage`
| Column | Type | Constraints |
|---|---|---|
| day | date | NOT NULL — local date (`settings.timezone`) |
| user_id | integer | NOT NULL — 0 = system (background purposes); no FK (survives user deletion) |
| purpose | text | NOT NULL CHECK in assistant_purpose |
| model_id | text | NOT NULL DEFAULT `''` — **[3b owner]** the model / inference profile of the counted calls (≤ 256 chars); `''` = no model call (the `questions` counter, errors before a call) |
| questions, model_calls, tool_calls, errors, throttles | integer | NOT NULL DEFAULT 0 |
| input_tokens, output_tokens, cache_read_tokens, cache_write_tokens | bigint | NOT NULL DEFAULT 0 |
| cost_estimate | numeric(14,6) | NOT NULL DEFAULT 0 — at the prices valid when counted |

PK `(day, user_id, purpose, model_id)`. Upsert (`ON CONFLICT … DO UPDATE SET x = x + EXCLUDED.x`) after every model call (tokens)
and at question start (`questions`). Monthly totals: `SUM` over the month's days. Retention 730 days.
**Cap arithmetic** (pure `usage.cap_tokens(row) = input + output + cache_write + ceil(cache_read / 10)`).

## [3b] `assistant_artifacts`
| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK identity |
| kind | text | NOT NULL CHECK in artifact_kind |
| key | varchar(200) | NOT NULL — `explain:<sensor>:<event>`, `incident:<id>:<n>`, `note:<event_id>`, `diff:<device>:<from>:<to>`, `digest:<yyyy-mm-dd>`, `draft:<uuid>`, `report:<run_id>` |
| status | text | NOT NULL CHECK in artifact_status |
| skip_reason | varchar(64) | NULL — `cap`, `background_stop`, `timeout`, `queue_full`, `unsupported_channel`, `feature_off`, `unverified_numbers`, error codes |
| content | text | NOT NULL DEFAULT '' — Markdown / plain text |
| data | jsonb | NOT NULL DEFAULT '{}' — kind-specific (diff: `{"flags": [...], "risks": [...]}`; digest: `{"stats": …}`; drafts: `{"draft": …, "validation": …}`) |
| conversation_id | bigint | NULL FK ON DELETE SET NULL |
| created_by | integer | NULL (user id; null = system) |
| model_id | varchar(256) | NULL |
| input_tokens, output_tokens | integer | NOT NULL DEFAULT 0 |
| cost_estimate | numeric(12,6) | NULL |
| created_at | timestamptz | NOT NULL DEFAULT now() |

UNIQUE `(kind, key)` (a refresh replaces the row). Index `(created_at)` for retention (`assistant_artifact_retention_days`; digests 400 days).

## [3b] `assistant_incidents` and `assistant_incident_members`
`assistant_incidents`:

| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK identity |
| state | text | NOT NULL CHECK in incident_state |
| opened_at | timestamptz | NOT NULL |
| last_change_at | timestamptz | NOT NULL |
| resolved_at | timestamptz | NULL |
| title | varchar(200) | NOT NULL — deterministic title (en; the UI builds he from `title_fields`) |
| title_fields | jsonb | NOT NULL — `{"root": "core-sw", "root_status": "down", "count": 14, "unit": "devices", "status": "unreachable"}` |
| root_device_id | integer | NULL FK `devices.id` ON DELETE SET NULL |
| root_candidates | integer[] | NOT NULL DEFAULT '{}' |
| ai_title | varchar(200) | NULL |
| ai_summary | text | NULL |
| ai_root_guess | jsonb | NULL — `{"device_id": 3, "confidence": "high"}` |
| ai_summaries | smallint | NOT NULL DEFAULT 0 — ≤ 5 |
| member_count | integer | NOT NULL DEFAULT 0 |
| note_sent | boolean | NOT NULL DEFAULT false — attach-to-alert done |

Indexes `(state, last_change_at DESC)`, `(opened_at DESC)`.

`assistant_incident_members`: `incident_id` bigint FK ON DELETE CASCADE, `event_id` bigint NOT NULL (the
`status_change` event), `sensor_id` integer NULL, `device_id` integer NULL, `status` text, `time` timestamptz,
`recovered_at` timestamptz NULL; PK `(incident_id, event_id)`; index `(sensor_id, time DESC)`. Retention with
artifacts (resolved incidents older than `assistant_artifact_retention_days`).

## [3b] `assistant_note_targets`
Where a problem notification was delivered, so the note can follow it (written by the dispatcher only for rules with
`ai_note` while `ai_alert_notes` is ON):

| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK identity |
| event_id | bigint | NOT NULL |
| rule_id | integer | NULL FK `alert_rules.id` ON DELETE SET NULL |
| channel_id | integer | NOT NULL FK `notification_channels.id` ON DELETE CASCADE |
| channel_type | text | NOT NULL — `telegram`, `teams`, `email` |
| ref | jsonb | NOT NULL — telegram `{"chat_id": "…", "message_id": 123, "text": "<sent html>"}`; email `{"message_id": "<…@netmon>", "subject": "…", "to": [...]}`; teams `{}` |
| sent_at | timestamptz | NOT NULL |
| note_status | text | NULL — `sent`, `edited`, `replied`, `skipped:<reason>` |

Index `(event_id)`; rows older than 2 days deleted hourly.

## [3b] `assistant_syslog_signatures`
| Column | Type | Constraints |
|---|---|---|
| signature | char(16) | PK — hex of SHA-1 of the normalised text |
| sample | varchar(300) | NOT NULL — normalised text (placeholders) |
| first_seen, last_seen | date | NOT NULL |
| days_seen | integer | NOT NULL DEFAULT 1 |
| count | bigint | NOT NULL DEFAULT 0 |

Updated by the digest job; rows with `last_seen` older than 30 days deleted.

## [3b] `assistant_snmp_walks`
| Column | Type | Constraints |
|---|---|---|
| id | bigint | PK identity |
| device_id | integer | NOT NULL FK ON DELETE CASCADE |
| requested_by | integer | NULL |
| status | text | NOT NULL CHECK in walk_status |
| subtrees | text[] | NOT NULL |
| varbinds | jsonb | NOT NULL DEFAULT '[]' — `[["1.3.6.1.2.1.1.1.0", "OctetString", "…≤ 256 chars"]]`, ≤ 5000 |
| counts | jsonb | NOT NULL DEFAULT '{}' — per subtree; `[maint-1.4]` plus `"_walk": {"outcomes": [{subtree, status, count, error_code, error}], "error_code"}` (api.md `SnmpWalk`; not a count, never an OID) |
| error | varchar(300) | NULL |
| started_at | timestamptz | NOT NULL |
| finished_at | timestamptz | NULL |

Retention 7 days.

## [3b] Column additions
- `alert_rules.ai_note boolean NOT NULL DEFAULT false`.
- `reports.ai_summary boolean NOT NULL DEFAULT false`; `report_runs.ai_summary_status text NULL` CHECK in
  (`ok`, `failed`, `skipped_cap`, `timeout`, `unverified_numbers`, `disabled`); `ReportData` (json in
  `report_runs.data`) gains `ai_summary: string | null`.
- `notification_channels.config`: Telegram gains `ai_ask: bool` (default false); email gains `ai_note_email: bool`
  (default true).
- `audit_log.source` CHECK gains `telegram` (for `assistant.question` from `/ask`).

## [3b] Pure vectors

### Signing vectors (`netmon.assistant.sigv4`)
1. **AWS `get-vanilla`:** `GET /`, headers `Host: example.amazonaws.com`, `X-Amz-Date: 20150830T123600Z`, empty body,
   key `AKIDEXAMPLE` / `wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY`, region `us-east-1`, service `service` → signature
   `5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31`.
2. **Bedrock Converse:** model id `eu.anthropic.claude-test-v1:0` → request path
   `/model/eu.anthropic.claude-test-v1%3A0/converse` (model id percent-encoded with no safe characters); canonical
   URI **`/model/eu.anthropic.claude-test-v1%253A0/converse`** (each segment encoded again); body
   `{"messages":[{"role":"user","content":[{"text":"ping"}]}],"inferenceConfig":{"maxTokens":5}}` (exact bytes,
   SHA-256 `6df0851f0b28f3a611972fc70e4b1125520ef1133a54940f39609fb54f780a69`); headers `Host:
   bedrock-runtime.eu-central-1.amazonaws.com`, `Content-Type: application/json`, `X-Amz-Date: 20261109T120000Z`,
   `X-Amz-Security-Token: FQoGZXIvYXdzEXAMPLETOKEN`; signed headers `content-type;host;x-amz-date;x-amz-security-token`;
   same key as vector 1, region `eu-central-1`, service **`bedrock`** → canonical request SHA-256
   `52ce1d34b2b4abf31938695167c6d8c532ce88217496117380e25836634cf708`, signature
   `2584eff908463e2cb9f972d9e432585ee8fb20adc50f7e26ffa5a24b2065a3e8`.
3. **Roles Anywhere CreateSession:** `POST /sessions`, body
   `{"durationSeconds":3600,"profileArn":"arn:aws:rolesanywhere:eu-central-1:111122223333:profile/p-1","roleArn":"arn:aws:iam::111122223333:role/netmon-bedrock","trustAnchorArn":"arn:aws:rolesanywhere:eu-central-1:111122223333:trust-anchor/ta-1"}`
   (SHA-256 `b156a6b2d763ba2b892b764f394878e1e0283bcd6625c4f5016b0d177b9996c2`), headers `Host:
   rolesanywhere.eu-central-1.amazonaws.com`, `Content-Type: application/json`, `X-Amz-Date: 20261109T120000Z`,
   `X-Amz-X509: MIIBTESTCERT` (placeholder) → signed headers `content-type;host;x-amz-date;x-amz-x509`, string to sign
   ```
   AWS4-X509-RSA-SHA256
   20261109T120000Z
   20261109/eu-central-1/rolesanywhere/aws4_request
   5fb1c33641630cafe7c989350f015c1e6226cfc92d1ccf977798482982629f68
   ```
   The test signs it with a generated RSA key (PKCS#1 v1.5, SHA-256) and verifies with the public key; ECDSA variant:
   algorithm `AWS4-X509-ECDSA-SHA256`, DER signature verified. `Credential=` uses the leaf serial in **decimal**
   (serial `0x1234` → `4660`). With a chain, `x-amz-x509-chain` is signed too (signed headers
   `content-type;host;x-amz-date;x-amz-x509;x-amz-x509-chain`).

### Event-stream vector (`netmon.assistant.eventstream`)
Hex of one message (159 bytes), headers `:event-type` = `contentBlockDelta`, `:content-type` = `application/json`,
`:message-type` = `event` (header value type 7 = string), payload
`{"contentBlockIndex":0,"delta":{"text":"Hi"},"p":"abcd"}`:
```
0000009f00000057c37babff0b3a6576656e742d74797065070011636f6e74656e74426c6f636b44656c74610d3a636f6e74656e742d74
7970650700106170706c69636174696f6e2f6a736f6e0d3a6d6573736167652d747970650700056576656e747b22636f6e74656e744
26c6f636b496e646578223a302c2264656c7461223a7b2274657874223a224869227d2c2270223a2261626364227df2ace5ff
```
(prelude total length 159, headers length 87, prelude CRC32 `c37babff`, message CRC32 `f2ace5ff`). Feeding it in
1-byte chunks yields exactly one message; flipping any prelude byte → `bad_prelude_crc`; flipping a payload byte →
`bad_message_crc`; total length > 1 MiB → `frame_too_large`. Exception frames: `:message-type` = `exception`,
`:exception-type` = `throttlingException`.

### Redaction vectors (`redact.apply`)
| Input | Output |
|---|---|
| ` snmp-agent community read cipher $c$3$abcd==` | ` snmp-agent community read cipher <secret removed>` |
| `password=Hunter2 user=jdoe` | `password=<secret removed> user=jdoe` |
| `username admin secret 9 $9$xyz` | `username admin secret <secret removed>` |
| `-----BEGIN RSA PRIVATE KEY-----…-----END RSA PRIVATE KEY-----` | `<pem removed>` |
| `Link down on Gi1/0/1 from 10.0.0.9` (redaction on) | `Link down on Gi1/0/1 from IP-1`; again `10.0.0.9` in the same conversation → `IP-1`; `10.0.0.10` → `IP-2` |
| `8.8.8.8 unreachable` (redaction on) | unchanged (public) |
| tool argument `{"ip": "IP-2"}` | translated to `{"ip": "10.0.0.10"}` before the tool runs; unknown placeholder → `invalid_arguments` |
| `abc\x1b[31mred\x00` | `abc[31mred` (control characters removed) |

### Language vectors (`detect_language`)
`"Which devices are down?"` → `en`; `"אילו מכשירים למטה?"` → `he`; `"מה קרה ל-core-sw אתמול?"` → `he` (Hebrew
letters 11 of 17 ≥ 30 %); `"10.0.0.1?"` → user's UI language.

### Correlation vectors (`correlate.cluster`, window 5 min, min 3)
Graph: `core` parent of `a`, `b`, `c` (2b-1 dependencies); `x` unrelated; topology link `core`–`dist`.
- `core` down 12:00:00, `a` `b` `c` unreachable 12:00:30 → one incident, root `core`, title `core down — 3 devices
  unreachable`.
- add `x` down 12:01 → not a member (no edge).
- `dist` down 12:03 → member (topology neighbour of `core`), title unchanged root.
- `a` warning 12:10 alone after the incident's last change 12:03 → not a member (window passed) and no new incident (1 < 3).
- two problems only (`core`, `a`) → no incident.

### Diff risk-flag vectors (`risk_flags`, data file `risk_rules.yaml`)
| Driver | Diff line | Flag |
|---|---|---|
| `hpe_comware` | `+ snmp-agent community write cipher <secret removed>` | `snmp_community_added` high |
| `hpe_comware` | `- ssh server acl 2001` | `mgmt_acl_removed` high |
| `cisco_ios` | `+ access-list 10 permit any` | `acl_permit_any` high |
| `hpe_arubaos_switch` | `- logging 10.0.0.50` | `syslog_host_removed` medium |
| `cisco_ios` | `+ username tmp privilege 15 secret <secret removed>` | `privileged_user_added` high |
| any | `+ ntp server 1.2.3.4` | `ntp_changed` info |
| any | `+ description uplink` | none |

### Digest vectors (`digest.signature`, `digest.compare`)
`"Interface GigabitEthernet1/0/12 changed state to down"` and `"Interface GigabitEthernet1/0/7 changed state to
down"` → same signature (normalised `interface gigabitethernet<n>/<n>/<n> changed state to down`);
`"Login failed for user 'bob' from 10.1.1.5"` → `login failed for user <str> from <ip>`. Compare: baseline mean 10,
day 35 → unusual (×3.5, +25); baseline 10, day 25 → not (×2.5); baseline 0, day 20 for severity ≤ 3 → unusual.

### Pricing vector (`pricing.estimate`)
Prices input 3, output 15, cache read empty (→ 0.3), cache write empty (→ 3.75) per million; usage input 6000, output
600, cache read 6000, cache write 0 → 0.018 + 0.009 + 0.0018 = **0.0288**. Cap tokens: 6000 + 600 + 0 + 600 = 7200.

### Context trim vectors (`context.trim`, budget 1000 estimated tokens)
Conversation of 6 exchanges each with a 1500-char tool result: step 1 stubs results of exchanges 1–5 (oldest first)
until under budget; still over → drops exchanges 2.. keeping 1 and the last 4; the current exchange is never dropped.

## [3b] Phase 3b migration (`0010`)
File `backend/netmon/migrations/versions/0010_phase3b.py`, `revision = "0010"`, `down_revision = "0009"` (on top of
[1.3.1 `0009`](#131-migration-0009)). Plain PostgreSQL DDL only. **[3b owner]** renumbered from `0009` when 1.3.1 was
merged; a development database that ran the earlier 3b `0009` is not on the 1.3.1 chain and is recreated.

`upgrade()`:
1. `CREATE TABLE assistant_conversations`, `assistant_messages`, `assistant_tool_calls` (+ indexes).
2. `CREATE TABLE assistant_usage` (with `model_id`, PK `(day, user_id, purpose, model_id)`; **[3b owner]** edited
   in place while phase 3b is unreleased — a database that already ran the earlier `0008` needs, once:
   `ALTER TABLE assistant_usage ADD COLUMN IF NOT EXISTS model_id text NOT NULL DEFAULT ''; ALTER TABLE
   assistant_usage DROP CONSTRAINT assistant_usage_pkey; ALTER TABLE assistant_usage ADD PRIMARY KEY (day, user_id,
   purpose, model_id);`).
3. `CREATE TABLE assistant_artifacts`, `assistant_incidents`, `assistant_incident_members`.
4. `CREATE TABLE assistant_note_targets`, `assistant_syslog_signatures`, `assistant_snmp_walks`.
5. `ALTER TABLE alert_rules ADD ai_note boolean NOT NULL DEFAULT false`; `ALTER TABLE reports ADD ai_summary boolean
   NOT NULL DEFAULT false`; `ALTER TABLE report_runs ADD ai_summary_status text NULL` (+ check).
6. `audit_log_source_check` + `'telegram'`.

Implementation additions (compatible with the tables above): index `ix_assistant_snmp_walks_device (device_id,
started_at DESC)`; `assistant_incidents.ai_summaries` CHECK 0–5; `assistant_incident_members.status` / `time`
nullable as listed. Owner decision (3b): no `assistant_audit_question_text` key — the question text is never
written to the audit log (architecture § 14.7).

`downgrade()` (reverse): `UPDATE audit_log SET source = NULL WHERE source = 'telegram'` (with the append-only
trigger disabled for that statement, as in `0007`), restore the check; drop the columns of step 5; drop the tables of
steps 4 → 1. Settings rows stay (harmless).

---

# **[1.3]** Release 1.3 additions

Core-behaviour improvements (no feature toggle). API: [api.md § 1.3](api.md#13-release-13-contract). Behaviour:
[architecture.md § 14](architecture.md#14-release-13-sensor-impact-important-ports-interface-selection-connected-hosts-lag-degraded-irf).

## [1.3] Sensor impact
`sensors.impact` (`critical` default | `warning` | `none`) decides what a sensor contributes to its **device**
status (pure `netmon.services.status.impact_status`):

| sensor status | critical | warning | none |
|---|---|---|---|
| down | down | **warning** | **up** |
| unreachable | unreachable | **warning** | **up** |
| warning | warning | warning | **up** |
| up / unknown / paused | unchanged | unchanged | unchanged |

The device rollup ([§ Status rollup](#status-rollup-computed-on-read-not-stored)) then runs unchanged on these
contributions. Decision for "all sensors `none`": `paused` and `unknown` are passed through for every impact, so a
device whose sensors are all `none` is `paused` when they are all paused, `unknown` while one is unknown, else `up`
— never a problem status. The sensor's own status, its events, alerts, notifications, acknowledge and maintenance
are unchanged by impact. `status_counts` still count raw sensor statuses.

Every consumer goes through `Inventory` (`load_inventory` → `compute`): device and group status in the API, tree,
dashboard `device_counts`, kiosk, topology/ports neighbour status, the `device.status` / `group.status` WS
rollup. Not affected: the dependency cascade ("parent down" tests the parent's sensors, reachability, not the
rolled-up status) and report availability (computed from the ping / system sensor's own status history).

Defaults: every new sensor `critical`, except a new `snmp_interface` sensor without an explicit impact
(`POST /api/sensors`, template apply): important port → `critical`, other port → `warning`, device without port
inventory → `critical`. IRF and all other template sensors: `critical`.

**Upgrade backfill** (`netmon.services.impact.backfill`, spawned at startup, guarded by the internal settings key
`impact_backfill_version` = `"1"`): `snmp_interface` sensors with impact `critical` of devices that have
`switch_ports` rows → `warning` when their ifIndex is not important; important ports keep `critical`; devices
without port inventory are left as they are. Runs once (a failure is logged and retried at the next start).

## [1.3] Important ports
One definition, pure `netmon.ports.importance.port_reasons(rows, neighbors_of, threshold, trunk_min)`; reasons in
this order:

| reason | when |
|---|---|
| `uplink` | the 2b-2 rule (§ Uplinks: a switch/router/AP device neighbour, or `mac_count` > `uplink_mac_threshold`); a LAG uses its own and all members' neighbours; a member also inherits its LAG's uplink state |
| `lag` | `kind = 'lag'` or `lag_if_index` not null (stored LAG data, whether or not the `lag` feature is ON) |
| `trunk` | `mode = 'trunk'` and ≥ `trunk_min_tagged_vlans` tagged VLANs; a member without its own VLANs uses its LAG's (`member_vlans`). One tagged VLAN (hybrid access + voice VLAN) is not a trunk at the default 2 |
| `irf` **[1.3.1]** | `irf_port` not null: an IRF physical port of an HPE Comware IRF stack (an IRF link down hurts the whole stack). Always important, also for the link-down scope (unlike trunks it does not depend on `event_linkdown_include_trunks`) |

Used by: ports API (`important`, `important_reasons`), apply selection and `/apply-template/interfaces`, the
new-interface-sensor impact and the backfill, and the ingest `PortInfo` (link-down / flapping scope
`important`), where trunks count only while `event_linkdown_include_trunks` is true and ports with a
**critical** interface sensor are added.

## [1.3] Settings keys
| Key | Type | Default | Limits / meaning |
|---|---|---|---|
| `trunk_min_tagged_vlans` | int | 2 | 1–100: tagged VLANs a trunk needs |
| `event_linkdown_include_trunks` | bool | true | trunks are important for link-down / flapping alerts under scope `important` (scope `all` unchanged) |
| `impact_backfill_version` | str | "" | internal (not in the API): the impact backfill that has run |

A change of the first two reloads the ingest configuration and drops the cached important-port sets.

## [1.3] LAG degraded condition
`condition_source` gains **`lag_degraded`**: on the device's `trap` event sensor, `rule_id` NULL, `key` = the LAG
ifIndex, status `warning`, message `LAG <name> degraded (<up> of <n> members up)`, `expires_at` = last refresh
+ the built-in link-down rule's `clear_after_min` (1440). Raised while 0 < up < n; removed when all members are up
or all are down (fully down = the existing link-down alert). Active while `event_alerts` is ON and the built-in
`trap_link_down` rule is enabled and in scope for the device; disabling / editing that rule or turning
`event_alerts` OFF deletes these conditions. Members = physical `switch_ports` rows whose `lag_if_index` is a
`lag` row of the device; member state = stored `oper_status`, overridden by linkDown/linkUp traps until the next
successful port inventory run (`reconcile`). `rules.Rule` gains `builtin_key`.

## [1.3] Template options
| Entry | Key | Meaning |
|---|---|---|
| `sensor` | `expect_from_probe: {channel, bound}` (only when set) | needs `probe: true`; at apply time the probe's value of `channel` becomes the channel threshold `bound` (`warning_min` / `warning_max` / `down_min` / `down_max`). A probe without that value → skipped `probe_failed` "No value". |
| `snmp_table` | `when` (only when set; same shape as sensor `when`) | evaluated before the walk; a failing condition → one skip `not_applicable` `Condition not met: <oid>` |

## [1.3] IRF sensors (`hpe_comware` v4, [1.3.1] v5)
Before the `snmp_interfaces` entry; every IRF entry has `when [{oid: hh3cStackMemberNum.0, not_in: [0, 1]}]` (only
IRF stacks of ≥ 2 members). **[1.3.1]** Verified on the owner's HPE 5510-HI IRF stack (4 members, ring) with
`deploy/tools/irf_dump.py`: `confidence: high`, notes "verified on HPE 5510-HI IRF, 4 members, ring" (1.3:
`confidence: low`, `verified: false`). HH3C-STACK-MIB, `hh3cStack` = `1.3.6.1.4.1.25506.2.91`:

| # | Entry | OID | Details |
|---|---|---|---|
| 1 | `IRF members` (`snmp_custom` gauge, unit `#`, probe, interval 120) | hh3cStackMemberNum `…2.91.1.2.0` | `expect_from_probe {channel: value, bound: down_min}`: down when fewer members than at apply time (re-apply after adding a member) |
| 2 | `IRF role · {label}` (`snmp_table`, enum, max 16, interval 120) | hh3cStackBoardRole `…2.91.3.1.1` (INDEX entPhysicalIndex), **[1.3.1]** label hh3cStackBoardBelongtoMember `…2.91.3.1.2` (same INDEX) with `label_format` `Unit {label}` / `יחידה {label}` → `IRF role · Unit 1` / `תפקיד IRF · יחידה 1` (1.3: label entPhysicalName = "Board" on every member → "IRF role Board · Unit n"; `rename_from` renames those on re-apply) | slave(1) → up "standby", master(2) → up "master", loading(3) / other(4) → warning; default warning. A member that leaves loses its row → check fails → down |
| 3 | `IRF port {index}` (`snmp_table`, enum, max 16, interval 120) | hh3cStackPortStatus `…2.91.4.1.3` (INDEX memberID.portIndex) | up(1) → up, down(2) / silent(3) / disabled(4) → warning; rows `disabled` at apply time are not created (IRF port without links) |
| 4 | `IRF links up` (`snmp_walk_count`, probe, interval 120) | the same column, `count_values [1]` | channel `matched` `down_min 1`: every IRF port down → down |

Enumerations from H3C's HH3C-STACK-MIB reference (mibs.observium.org object pages); table layout from the
Observium MIB browser. Impact: `critical` (default).

## [1.3] Migration (`0008`)
File `backend/netmon/migrations/versions/0008_v13.py`, `revision = "0008"`, `down_revision = "0007"`. Plain DDL.

`upgrade()`: `ALTER TABLE sensors ADD COLUMN impact text NOT NULL DEFAULT 'critical'` + `sensors_impact_check`;
`event_conditions_source_check` re-added with `'lag_degraded'`.
`downgrade()`: `DELETE FROM event_conditions WHERE source = 'lag_degraded'`, restore the source check, drop the
impact check and column, delete the settings row `impact_backfill_version` (the backfill runs again after a
re-upgrade).


---

# **[1.3.1]** Release 1.3.1 additions

Patch release after 1.3.0 in production (HPE 5510-HI IRF stack, 4 members, ring). Improvements of existing
behaviour: **not feature-flagged**.

## [1.3.1] IRF physical ports
The port inventory run (after walks #2-#14) reads HH3C-STACK-MIB **hh3cStackPhyPortInfoBelongtoPort**
`1.3.6.1.4.1.25506.2.91.5.1.1` (INDEX entPhysicalIndex; value = the IRF port 1/2 the physical port is bound to,
0 = not an IRF port). Only when it has rows bound to an IRF port: ENTITY-MIB **entAliasMappingIdentifier**
`1.3.6.1.2.1.47.1.3.2.1.2` (INDEX entPhysicalIndex.entLogicalIndexOrZero, value `ifIndex.<n>`; logical 0 wins)
and, for the entities without an alias mapping (or whose ifIndex does not exist), **entPhysicalName**
`1.3.6.1.2.1.47.1.1.1.1.7`, matched case-insensitively to exactly one port's `name`, else exactly one port's
`descr`. Pure functions `collect.parse_irf_belongto`, `parse_alias_mapping`, `map_irf_ports`.

On other devices the first walk returns no rows (one PDU): nothing else is read. `sources.irf` (`source_state`):
`ok` / `empty` (no IRF-bound rows) / `unmapped` (rows, but no port matched) / `error` (the IRF column or the
needed name walk failed; a failed alias walk falls back to the names) / `skipped`. `error` keeps the previous
`switch_ports.irf_port` values (as the other optional sources); `empty` clears them (stack dissolved).

## [1.3.1] Interface sensor impact of IRF ports
New `snmp_interface` sensors (sensor form, template apply) default to `critical` on IRF ports (they are
important). **Existing** sensors are not changed: `sensors.impact` does not record whether a value was set by
the 1.3 backfill or by a user, and the audit log (feature-flagged) cannot tell it reliably, so the release does
not override a possible user choice. The owner sets IRF-port interface sensors to `critical` once (bulk impact).

## [1.3.1] Named value maps
`snmp_custom` config gains **`value_map_ref`** (`enum`, options `""` + the names below; stored only when set,
`""` clears it). With it, an enum sensor uses a shared code table (`netmon/poller/value_maps.py`) for every
value its own `value_map` does not list (own entries win; `value_map` may be empty). Status message:
`<label>: <text> (<mib>, <code>)`, text in the server `default_language` (as notifications); an unknown code:
`<label>: <unknown text>` with status `value_map_default`. `GET /api/sensor-types` returns
the tables as `value_maps` (texts `{en, he}`), so the UI shows them in the viewer's language (value text,
value-map table with a MIB column). Texts live only in the table: corrections reach every sensor that uses it.

| name | codes (status down unless noted; text en / he) |
|---|---|
| `hh3c_error_status` (HH3C-ENTITY-EXT-MIB hh3cEntityExtErrorStatus) | 1 notSupported, 2 normal (**up**, Normal / תקין), 3 postFailure (Power-on self-test failed / בדיקת חומרה נכשלה בהפעלה), 4 entityAbsent, 11 poeError, 21 stackError, 22 stackPortBlocked, 23 stackPortFailed, 31 sfpRecvError, 32 sfpSendError, 33 sfpBothError, 41 fanError, 51 psuError (Power supply fault / ספק כוח תקול), 61 rpsError, 71 moduleFaulty, 81 sensorError, 91 hardwareFaulty; unknown: "Unknown fault code (N)" / "קוד תקלה לא מוכר (N)" |

`hpe_comware` fan/PSU entry: config `{"value_type":"enum","value_map_ref":"hh3c_error_status",
"value_map_default":"down"}` (was `HH3C_ERROR_MAP`, which showed faults as "unexpected value (51)").

## [1.3.1] Template options (`snmp_table`)
| Key | Meaning |
|---|---|
| `label_format` (l10n, needs `{label}`; only when set) | the row label text is formatted, e.g. member `1` → `Unit 1` (before the unique-label suffixes) |
| `rename_from: {name (l10n), label_oid \| null}` (only when set) | how an earlier template version named the rows. Re-applying renames an existing sensor (same identity) whose name is still such a name in either language (`name` with `{label}` = the `label_oid` text, or the index), also with the unique-label suffixes ` · <unit>` / ` #n`; a name the user changed is kept (skip `exists`, message `Renamed`) |

## [1.3.1] Migration (`0009`)
File `backend/netmon/migrations/versions/0009_v131.py`, `revision = "0009"`, `down_revision = "0008"`.
`upgrade()`: `ALTER TABLE switch_ports ADD COLUMN irf_port smallint NULL`; `snmp_custom` sensors on
hh3cEntityExtErrorStatus (`config.oid` under `1.3.6.1.4.1.25506.2.6.1.1.1.1.19.`) whose config is still exactly the
1.3 template's (`value_type` enum, `value_map` `{"2":{"status":"up","text":"normal"}}`, `value_map_default` down,
no `value_map_ref`) get `value_map_ref = "hh3c_error_status"` and `value_map = {}`; edited maps are left alone.
`downgrade()`: sensors with `value_map_ref` lose it (an empty `value_map` gets the 1.3 map back); drop the column.


## [1.4.1] Security settings
Settings keys (table `settings`, code defaults in `netmon.services.security.DEFAULTS`; cached on the runtime, so
they take effect right after `PUT /api/settings` without a restart):

| Key | Type | Default | Notes |
|---|---|---|---|
| `egress_allow_loopback` | bool | `false` | SSRF egress filter: loopback targets of webhook / Teams channels and HTTP sensors. Also forced on by `NETMON_TEST_MODE` (the E2E simulators are on `127.0.0.x`). |
| `session_max_age_h` | int 1–720 | `168` | absolute session lifetime; `ldap` / `oidc` users: `min(12, value)` |
| `login_ip_max_failures` | int 0–10000 | `20` | failed logins per client address / 5 min; `0` = off |
| `frame_ancestors` | text[] (≤ 20 origins) | `[]` | extra CSP `frame-ancestors` sources; validated again when read, so a hand-edited row can never inject a directive |

## [1.4.1] `revoked_sessions`
Session ids ended by `POST /api/auth/logout` (**[premium]** or `DELETE /api/auth/sessions/{id}`). Loaded into memory at start (the server is one process); a cookie
whose `sid` is listed is refused.

| Column | Type | Notes |
|---|---|---|
| `sid` | varchar(64) PK | the `sid` claim of the revoked session |
| `user_id` | integer NULL → `users(id)` ON DELETE CASCADE | |
| `revoked_at` | timestamptz NOT NULL DEFAULT now() | |
| `expires_at` | timestamptz NOT NULL, indexed | `revoked_at` + 31 days (longer than the largest `session_max_age_h`); rows past it are deleted at start and on every logout |

## [1.4.1] Migration (`0011`)
File `backend/netmon/migrations/versions/0011_v141.py`, `revision = "0011"`, `down_revision = "0010"`.
`upgrade()`: `CREATE TABLE revoked_sessions` and its `expires_at` index. No data is changed.
`downgrade()`: drop the table (1.4.0 ignores the `sid` claim, so sessions issued by 1.4.1 keep working).

## [1.4.2] Secrets at rest
Pentest finding 9 / static review item 5. Every secret that earlier releases stored only as plaintext gets an
AES-256-GCM encrypted copy (`netmon.services.crypto`: key = HKDF-SHA256 of `secret.key`, `v1:` + base64url of
nonce ‖ ciphertext ‖ tag). Code: `netmon.services.secretbox` (storage form), `netmon.services.rekey` (re-key).

**Storage form.** Next to a secret field `f` of a JSON object: `f_enc` = `encrypt(json.dumps(value))`. The AAD is
`netmon/secret/<owner>/<field>`, so a ciphertext copied to another row, another kind or another field does not
decrypt (static review "low": AAD without row identity — fixed for these secrets; the SSH credentials of 3.0 keep
their `ssh.<field>` AAD).

| Where | Secret fields | Owner in the AAD |
|---|---|---|
| `groups.snmp_credentials` | `community`, `v3_auth_key`, `v3_priv_key` | `group:<id>` |
| `devices.snmp_credentials` | same | `device:<id>` |
| `discovery_profiles.options` | `extra_communities` (list), `extra_v3` (list of v3 credentials) | `discovery_profile:<id>` |
| `discovery_scans.credentials` | the whole credential snapshot (list) | `discovery_scan:<id>` |
| `notification_channels.config` | telegram `bot_token`; teams `url`; webhook `url`, `headers` | `channel:<id>` |
| `settings['smtp']` | `password` | `settings:smtp` |
| `settings['trap_v3_users'][i]` | `auth_key`, `priv_key` | `settings:trap_v3_users:<username>` |
| `settings['trap_communities']` | the whole list | `settings:trap_communities` |

A new row is inserted without its secret fields and the sealed object is written after the flush (the row id is
part of the AAD; the INSERT never carries the plaintext).

**Transition (1.4.2 only): plaintext kept in sync.** The automatic GitOps rollback starts the previous image on the
migrated database (1.4.1 starts on a newer revision without migrating) and 1.4.1 reads only the plaintext. So 1.4.2
keeps the plaintext field in place and in sync next to `f_enc` by default. Non-object values (the trap community
list, the scan snapshot) keep their plaintext form; without the plaintext copy they are stored as
`{"_sealed": <ciphertext>}` (a scan snapshot as `[{"_sealed": …}]`).

- **Read rule:** a plaintext field that is present wins (it is either in sync, or newer — written by 1.4.1 after a
  rollback); otherwise `f_enc` is decrypted. A value that cannot be decrypted (other `secret.key`) reads as not set,
  logs one WARNING per owner, and the API reports `credentials_unreadable: true` (SNMP) — never the default
  community.
- **Every start** of the server brings all rows to the configured form (`transform_all`): missing or stale
  encrypted copies are re-written from the plaintext (e.g. a community 1.4.1 changed after a rollback); rows already
  in form are not touched.
- **Removing the plaintext:** `netmon secrets remove-plaintext` (sets the internal settings key
  `secrets_plaintext_removed = true`; the server then writes encrypted copies only).
  `netmon secrets restore-plaintext` reverses it. The next release (1.4.3) removes the plaintext in its migration.

## [1.4.2] Migration (`0012`)
File `backend/netmon/migrations/versions/0012_v142.py`, `revision = "0012"`, `down_revision = "0011"`. No schema
change. Needs `secret.key` (passed by the server; the alembic CLI reads `${NETMON_DATA_DIR}/secret.key`) only when a
stored value has to be encrypted or decrypted.

- `upgrade()`: adds the encrypted copy to every secret listed above, plaintext kept (idempotent). One-way: audit
  rows written before 1.4.2 that hold discovery `options.extra_communities` or a webhook `config.url` in clear get
  those values replaced by `"***"` (the audit masks both from 1.4.2 on; `audit_log_immutable` is disabled for the
  statement, as in 0007).
- `downgrade()`: the exact 1.4.1 form — plaintext restored where only the encrypted copy exists (after
  `remove-plaintext`), every `*_enc` / `_sealed` removed, `secrets_plaintext_removed` deleted. A value that has no
  plaintext and cannot be decrypted with this `secret.key` stops the downgrade with an error; nothing is changed.

# **[premium]** Premium UI additions

API: [api.md § Premium UI additions](api.md#premium-premium-ui-additions). No feature toggle; nothing here is ever
sent to a device.

## [premium] Connected device kind (computed on read, pure `netmon.ports.kind.derive`)
`Port.connected_kind` / `connected_kind_source` of a port, first rule that gives a kind wins:

1. **Manual override**: a `port_kind_overrides` row of (device, ifIndex) → that kind, source `manual`. Returned
   whatever the port state (a labelled port that is down keeps its label).
2. Port state ≠ `up` → NULL / NULL.
3. **Primary neighbour** (the 2b-2 rule, LAG members inherit their LAG's): source = the link source (`lldp`, `cdp`;
   a manual topology link → `manual`).
   - a monitored device → by its effective class: `switch` → `switch`, `router` → `router`, `access_point` → `ap`,
     `printer` → `printer`, `server` / `nas` → `server`, `workstation` → `computer`. Class `unknown`: `switch` when
     the port is a LAG, a LAG member or a trunk (an uplink to a managed device), else go on with rule 4.
   - an unmanaged neighbour → its `topology_neighbors.capabilities`, by priority `telephone` → `phone`,
     `wlan_ap` → `ap`, `bridge` → `switch`, `router` / `docsis` → `router`, `station` → `computer` (a phone also
     announces `bridge`; an L3 switch `bridge` + `router`); else its `sys_descr` (LLDP system description / CDP
     platform) by keywords (`IP Phone`, `SEP…`, `AIR-`, `access point`, `printer`, `camera`, `ESXi`, …); else rule 4.
4. **MAC table** (source `oui`; the present `port_macs` of the port, the LAG's for a member): no MAC → NULL / NULL.
   One MAC → its vendor kind (below), else `computer`. Several MACs (or an uplink by MAC count, whose MACs are not
   loaded) → `phone` when one of them is a phone MAC (a PC behind a phone), else `server` when one is a
   hypervisor MAC (virtual machines), else `unknown`.

**Vendor kind** (heuristic, offline): the MAC's first three octets → `PREFIX_KINDS` (a few blocks registered under a
mixed vendor name: Hyper-V `00:15:5D`, Aruba blocks now listed as Hewlett Packard Enterprise), else the IEEE MA-L
organisation (`netmon.ports.oui`, the bundled listing) matched, case-insensitively at its start, against
`VENDOR_KINDS` — about 50 vendors whose blocks are dominated by one product kind: printers (Brother, Canon, Epson,
Lexmark, Xerox, Ricoh, Kyocera, Konica Minolta, Zebra, Toshiba TEC, FUJIFILM BI, Pantum), cameras (Axis,
Hikvision, Dahua, Uniview, Hanwha Vision, Vivotek, Mobotix, Avigilon, Bosch Security, Reolink, Milesight), phones
(Yealink, Polycom, Grandstream, snom, Avaya, Mitel, Fanvil, Gigaset, Spectralink), access points (Ubiquiti, Ruckus,
Cambium, Cisco Meraki, Mist, EnGenius), servers / hypervisors (VMware, Supermicro, Nutanix, XenSource, Proxmox,
Parallels, VirtualBox). Mixed vendors (Cisco, HP / HPE, Dell, Lenovo, Apple, …) are not listed, so their MACs read
as `computer`; a locally administered (random) MAC has no vendor. A unit test checks every pattern against the
bundled listing.

## [premium] `port_kind_overrides`
| Column | Type | Constraints |
|---|---|---|
| device_id | integer | NOT NULL FK `devices.id` ON DELETE CASCADE; PK (device_id, if_index) |
| if_index | integer | NOT NULL — the port's ifIndex (the `port_key` of the API) |
| kind | text | NOT NULL CHECK in (`computer`, `phone`, `ap`, `printer`, `camera`, `server`, `switch`, `router`, `unknown`) |
| updated_at | timestamptz | NOT NULL DEFAULT now() |
| updated_by | integer | NULL — user id (no FK, like `audit_log.actor_user_id`) |

Written by `PUT /api/devices/{id}/ports/{if_index}/connected-kind` (`kind: null` deletes the row). Not tied to
`switch_ports` rows, so a port that is briefly missing from a snapshot keeps its label. **[1.10 fix]** When the
device renumbers its interfaces the row follows its port by name (§ "Port settings follow a renumbered port").

## [premium] `topology_neighbors.capabilities`
`text[] NULL` — the system capabilities of an unmanaged LLDP / CDP neighbour, normalised names: LLDP
`lldpRemSysCapEnabled` (column 12 of `lldpRemTable`), or `lldpRemSysCapSupported` (11) when nothing is enabled, bits
→ `other`, `repeater`, `bridge`, `wlan_ap`, `router`, `telephone`, `docsis`, `station`, `cvlan`, `svlan`, `tpmr`; CDP
`cdpCacheCapabilities` (column 9) → `router` (0x01), `bridge` (0x02 / 0x04 / 0x08), `station` (0x10), `repeater`
(0x40), `telephone` (0x80). Both come from the table walks the topology refresh already does (no new SNMP
request). Updated on every refresh that sees the neighbour (an empty set keeps the stored value); NULL until the
first refresh after the upgrade.

## [premium] Home map setting
Settings key `home_map` (table `settings`, default in `netmon.services.home_map.DEFAULT`; not part of
`GET /api/settings`, served by `GET/PUT /api/settings/home-map`):

| Field | Type | Default | Notes |
|---|---|---|---|
| `mode` | `auto` \| `backbone` | `auto` | |
| `show_internet` | bool | `true` | internet tile above the backbone (backbone mode) |
| `backbone_device_ids` | int[] (≤ 8, ordered) | `[]` | ids that no longer exist are skipped when read |
| `max_groups` | int 1–50 | `12` | leaves under the last node |

The map itself is computed on read (`netmon.services.home_map`), see api.md.

## [premium] `user_sessions` (signed-in browsers)
A registry of login sessions for `GET` / `DELETE /api/auth/sessions` (code: `netmon.services.sessions`). It is
**not** the credential: a session is valid by the 1.4.1 rules (signed cookie, `token_version`, `sid` not in
`revoked_sessions`, absolute lifetime) whether or not it has a row.

| Column | Type | Notes |
|---|---|---|
| `id` | bigserial PK | internal |
| `public_id` | varchar(32) NOT NULL UNIQUE | the API `id`: random (`secrets.token_urlsafe(12)`), unrelated to the cookie and its `sid` |
| `sid` | varchar(64) NOT NULL UNIQUE | the session's `sid` claim (never returned by the API) |
| `user_id` | integer NOT NULL → `users(id)` ON DELETE CASCADE, indexed | |
| `token_version` | integer NOT NULL | the cookie's `tv`; a row whose value differs from the user's is dead |
| `created_at` | timestamptz NOT NULL | sign-in time (the cookie's `at`, kept across renewals) |
| `last_seen_at` | timestamptz NULL, indexed | last request (app clock) |
| `ip` | varchar(64) NULL | client address of that request (`netmon.api.deps.client_ip`, the audit-log rule) |
| `user_agent` | varchar(256) NULL | User-Agent of that request (non-printable characters removed, truncated) |

- **Written** by the session authentication of every HTTP request (`current_user`), at most once per minute per
  session: an in-memory throttle per `sid`, and the upsert itself only updates a row whose `last_seen_at` is a
  minute old or more. The first write of a `sid` inserts the row (also for a session issued before migration 0014)
  unless the `sid` is revoked. WebSocket and API token requests never write.
- **Listed / deletable** while alive: `token_version` = the user's, `created_at` within `session_max_age_h`
  (AD / OIDC: 12 h), `last_seen_at` within 12 h + 2 min (the cookie lifetime), `sid` not revoked; the current
  session always.
- **Removed**: the row of a session ended by logout or by `DELETE /api/auth/sessions/{id}`; all rows of the user on
  logout everywhere; dead rows of a user when one of their sessions is first recorded; at start, rows idle longer
  than 31 days and rows whose `token_version` is outdated.

## [template-switch] Sensors a template replaces
Applying a template only adds sensors. When it supersedes what the device had (generic SNMP → vendor template,
one vendor template → another), the apply dialog lists the device's sensors the new template replaces and the
user ticks the ones to delete (pure `netmon.templates.replaces.candidates_for`, no SNMP).

A sensor is a **candidate** when the new template does not produce it (a `sensor` entry with the same identity
([§ Idempotency](#idempotency-apply-adds-only-what-is-missing)), or a row `walk_oid.<row>` of an `snmp_table`
entry with the matching `percent_of_column`) and

- **`replaced`**: its type is in the new template's `replaces` list, whatever created it except by hand; or
- **`other_template`**: `origin` = `template:<other id>`; for `origin` NULL (before `0016`) when another library
  template produces exactly this sensor (`from_template` = that template when exactly one does) — except the
  default sensor types (`ping`, `snmp_system`, `snmp_cpu`, `snmp_memory`), which an unknown origin only makes a
  candidate through `replaces`.

Never candidates: `origin = manual`, `ping`, `snmp_system`, `snmp_interface` (the Ports section of the dialog
handles interfaces), passive event sensors, sensors created by the same template id (an earlier version).

**`failing`**: `status = down` and the message says the device lacks the data ("not found", "not supported",
"not available", "noSuchObject" / "noSuchInstance", "endOfMibView", "unknown object"; case-insensitive). The
dialog pre-ticks these; a sensor that is down for a real reason (a value over its limit) is not failing.

Library templates with `replaces: [snmp_cpu, snmp_memory]` (own CPU and memory from the vendor MIB):
`hpe_comware`, `hpe_arubaos_switch`, `cisco_ios`, `checkpoint_gaia`, `fortinet_fortigate`.

## [template-switch] Migration (`0016`)
File `backend/netmon/migrations/versions/0016_sensor_origin.py`, `revision = "0016"`, `down_revision = "0014"`
(**merge note:** another branch adds `0015`; when both are merged `down_revision` here becomes `"0015"` — the id
is written only in that file, tests read the head and the down revision from the scripts). Plain DDL, identical
in TimescaleDB and plain PostgreSQL mode, idempotent. `upgrade()`: `ALTER TABLE sensors ADD COLUMN origin text
NULL` (existing sensors keep NULL = origin unknown). `downgrade()`: drops the column.

## [premium] Migration (`0014`)
File `backend/netmon/migrations/versions/0014_sessions.py`, `revision = "0014"`, `down_revision = "0013"`. Plain DDL,
identical in TimescaleDB and plain PostgreSQL mode, idempotent. `upgrade()`: `CREATE TABLE user_sessions` and its
two indexes; no data is changed and no session is signed out. `downgrade()`: drops the table (every session keeps
working; only the list is lost).

## [premium] Migration (`0013`)
File `backend/netmon/migrations/versions/0013_premium.py`, `revision = "0013"`, `down_revision = "0012"` (the
number may change when another `0013` is merged first: the id is written only in that file; tests read the head
from the migration scripts). Plain DDL, identical in TimescaleDB and plain PostgreSQL mode, idempotent.
`upgrade()`: `CREATE TABLE port_kind_overrides`; `ALTER TABLE topology_neighbors ADD COLUMN capabilities text[]`.
`downgrade()`: drops both (the overrides are lost; 1.4.2 does not use them).

The 1.4.2 start-up check for the secrets-at-rest form and `netmon secrets remove-plaintext` accept any revision at
or after `0012` (they compared with `0012` exactly).

# **[severity]** Alert severity

Active problems and events are classified by severity (API: [api.md § Alert severity](api.md#severity-alert-severity);
code: `netmon.services.severity`). Feature toggle `feature_alert_severity_enabled` (bool, default `false`, also on
upgraded installs): **OFF means exactly** nothing is resolved or written (`events.severity`, `sensors.severity`,
`alert_state.severity` stay NULL for new rows; `sensors.severity` is cleared when the feature is turned off),
`alert_rules.severities` is ignored by the rule matching, notification payloads have no `severity` key (messages
byte-identical), lists keep their orders. Stored configuration (overrides, rule severities, mapping) is kept and
editable while OFF.

## [severity] Levels

Enum `severity`, ordered highest first: `critical` (rank 5) > `major` (4) > `minor` (3) > `warning` (2) > `info` (1).
Sorting by severity uses the rank, NULL = 0 (last). "Highest" of a set = the highest rank.

## [severity] Resolution (when a status_change event is written, `EventWriter.add_status_change`)

For the sensor's new status S (only while the feature is ON):

1. S = `down` and `sensors.severity_down` is set → it; S = `warning` and `severity_warning` is set → it;
2. S ∈ {down, warning}, sensor type `trap` / `syslog`, and the event rule of the worst active condition (order of
   `EventSensors.recompute`: down before warning, newest `last_at`, highest id) has `severity` → it;
3. S ∈ {down, warning} → `severity_mapping["<S>_<sensors.impact>"]`;
4. any other S (`up`, `paused`, `unreachable`, `unknown`) → `severity_mapping["info"]`.

The result is written to `events.severity`, and `sensors.severity` = the result when S ∈ {down, warning}, else
NULL. `alert_state.severity` takes the event's severity when a rule row opens or changes within the problem and keeps
it through the recovery (recovery payloads name the severity of the problem that recovered).
`notification_sent` events copy the severity of the payload they record.

**Re-resolution (active problems only).** A change of the mapping (PUT / reset), of a sensor's
`severity_down` / `severity_warning` (PATCH, bulk) or of its `impact` (PATCH, bulk-impact) recomputes, for every
affected sensor whose status is down / warning, the severity by the same rules and updates `sensors.severity`
and `alert_state.severity` of its down / warning rows. `events` rows are never updated (history is stable). One
audit row `sensor.severity` per sensor whose severity changed (`changes: {"severity": [old, new]}`, `reason`:
`mapping` / `override` / `impact`), in its own transaction right after the change was committed. An event sensor
whose worst condition changes without a status change follows the same way (no audit row). The notification
rule match is not redone by a re-resolution (it is decided when the problem opens or changes status, like
`on_statuses`).

**Turning the feature ON** resolves every sensor that is down / warning now (sets `sensors.severity` and
`alert_state.severity`); the events that opened those problems stay NULL (no backfill guessing). Turning it OFF
sets `sensors.severity` = NULL everywhere.

## [severity] Settings key `severity_mapping`

Object, default below (not part of `GET /api/settings`; served by `GET/PUT /api/settings/severity-mapping`, reset by
`POST /api/settings/severity-mapping/reset`). Read with `normalize()`: unknown keys and invalid levels are dropped,
missing keys take the default.

| Key | Default |
|---|---|
| `down_critical` | `critical` |
| `down_warning` | `major` |
| `down_none` | `minor` |
| `warning_critical` | `warning` |
| `warning_warning` | `warning` |
| `warning_none` | `warning` |
| `info` | `info` |

Settings key **`severity_in_subject`** (bool, default `false`; served and changed with the mapping through
`GET/PUT /api/settings/severity-mapping`, not part of `GET /api/settings`; the mapping reset keeps it): while it and
the feature are ON, email subjects of notifications with a severity read `[NetworkMonitor] [<Level>] <STATUS>: …`
(`netmon.alerts.templates.SUBJECT_SEVERITY`, set by the alert engine around its sends). Off: subjects unchanged.

## [severity] Columns (migration `0015`)

| Table.column | Type | Meaning |
|---|---|---|
| `sensors.severity` | text NULL CHECK in severity | current problem's resolved severity; NULL = not down / warning, or the feature is OFF |
| `sensors.severity_down` | text NULL CHECK in severity | override for the down state (NULL = rule / mapping) |
| `sensors.severity_warning` | text NULL CHECK in severity | override for the warning state |
| `events.severity` | text NULL CHECK in severity | resolved when written (status_change; notification_sent copies its payload's); never updated. Partial index `ix_events_severity_time (severity, time DESC) WHERE severity IS NOT NULL` |
| `event_rules.severity` | text NULL CHECK in severity | optional; the API accepts it only for `action` warning / down |
| `alert_rules.severities` | text[] NOT NULL DEFAULT `'{}'` CHECK `severities <@ ARRAY[levels]` | the rule applies to these severities; `{}` = all |
| `alert_state.severity` | text NULL CHECK in severity | the notified problem's severity (escalation, reminder, recovery payloads) |

Rule matching in `alert_engine.apply_event` (problem statuses): `enabled AND (sensor_id IS NULL OR sensor_id = X)
AND S = ANY(on_statuses) AND (E.severity IS NULL OR cardinality(severities) = 0 OR E.severity = ANY(severities))`
— `E.severity` is NULL exactly while the feature is OFF, so the OFF matching is the one before 0015.

## [severity] Migration (`0015`)
File `backend/netmon/migrations/versions/0015_alert_severity.py`, `revision = "0015"`, `down_revision = "0014"`.
Plain DDL (`events` is a plain table in both modes), identical in TimescaleDB and plain PostgreSQL mode, idempotent
(`ADD COLUMN IF NOT EXISTS`, constraints dropped and re-added). `upgrade()`: the columns, checks and index above;
existing rows NULL / `{}`. `downgrade()`: drops them and deletes the settings rows `severity_mapping`, `severity_in_subject` and
`feature_alert_severity_enabled` (the stored severities, overrides, rule filters, mapping and option are lost).

## [syslog-protection] Syslog flood protection

Owner's finding: one device that logs every SNMP GET wrote 85 075 syslog rows in 24 h, 99.7 % program `SNMP`,
severity info, three lines per request (`seqNO=…`, `PART=1`, `PART=2`) — ~6.2 million rows at 30-day retention.
`netmon.ingest.syslog_protect` (in memory, O(rules) per message) after event rules, config-backup triggers and
SIEM forwarding, which see every message:

1. **Filter rules** (`syslog_filters`, ordered, first enabled match wins; empty by default): `drop` → not stored
   (`dropped.filter_rule`); `keep` → stored with `filter_rule_id`, then `DELETE … WHERE filter_rule_id = R AND
   source_ip = S ORDER BY time DESC, id DESC OFFSET keep_n` for each (rule, source) of the batch (partial index:
   O(keep_n) per write). Hit counters are kept in memory and added to `syslog_filters.hits` every 10 s.
2. **Deduplication** (`syslog_dedup_enabled`, ON): key = BLAKE2b-128 of (source IP, program, MSGID, severity,
   message). Within `syslog_dedup_window_s` of the first message the repeat is folded: the row's `repeat_count` /
   `last_seen` are written every 2 s (`UPDATE … FROM unnest(...) WHERE id = x.i AND time = x.t`, absolute values).
   At most 20 000 open entries (FIFO eviction; an evicted entry's next repeat starts a new row). Lines that differ
   by a sequence number (the owner's device) are **not** identical: dedup alone does not collapse them — a filter
   rule does.
3. **Per-source rate limit** (`syslog_rate_limit_enabled`, ON, `syslog_rate_limit_per_min` 3000): new rows per
   source IP and calendar minute (deduplicated repeats do not count); the excess → `dropped.source_rate_limit`.
   3000/min (50/s) is ~50× the owner's noisiest device (~59 rows/min) and far above a healthy device even during a
   reboot or a link flap (a few hundred lines); it is a storm guard (loops, a device logging every packet), below
   the receiver's own token bucket (200/s per source, `rate_limited`). State for at most 4096 sources (LRU).

Per-source counters (filter_rule, deduplicated, source_rate_limit, pruned; 4096 sources LRU) and rule hits since
boot are in `GET /api/ingest/status` → `syslog_protection`.

### `syslog_filters`
| Column | Type | Constraints / meaning |
|---|---|---|
| id | integer | identity PK |
| name | varchar(100) | NOT NULL |
| enabled | boolean | NOT NULL DEFAULT true |
| position | integer | NOT NULL DEFAULT 0 — order (1 = first) |
| sources | text[] | NOT NULL DEFAULT '{}' — CIDRs |
| device_ids | integer[] | NOT NULL DEFAULT '{}' (no FK; a deleted device simply never matches) |
| program | varchar(128) | NOT NULL DEFAULT '' |
| program_match | text | NOT NULL DEFAULT 'exact' CHECK in (exact, prefix) |
| msgid | varchar(64) | NOT NULL DEFAULT '' |
| severity_min | smallint | NULL CHECK 0–7 — matches severity ≥ n ("this severity and less important") |
| message_contains | varchar(200) | NOT NULL DEFAULT '' |
| action | text | NOT NULL DEFAULT 'drop' CHECK in (drop, keep) |
| keep_n | integer | NOT NULL DEFAULT 100 CHECK 1–100 000 |
| hits | bigint | NOT NULL DEFAULT 0 |
| last_hit_at | timestamptz | NULL |
| hits_since | timestamptz | NOT NULL DEFAULT now() — reset with `hits` when the conditions / action change |
| created_at, updated_at | timestamptz | NOT NULL DEFAULT now() |

### `syslog_messages` additions
| Column | Type | Meaning |
|---|---|---|
| repeat_count | integer | NOT NULL DEFAULT 1 — messages folded into this row |
| last_seen | timestamptz | NULL — the newest folded message (NULL = not deduplicated) |
| filter_rule_id | integer | NULL, no FK — the `keep` rule the row was stored under (or tagged by its cleanup) |

Index `ix_syslog_filter_rule (filter_rule_id, source_ip, time DESC) WHERE filter_rule_id IS NOT NULL`.
`/api/syslog/stats` counts messages (`sum(repeat_count)`) and also returns `rows`; other readers (assistant
tools, digest, unknown sources, timeline) still count rows.

**TimescaleDB.** `syslog_messages` is a hypertable **without compression** (rows are updated by "assign", device
delete and now the repeat count), so ADD/DROP COLUMN, the repeat-count UPDATE and the cleanup DELETE are plain
DML on uncompressed chunks. Tested anyway on a manually compressed chunk (TimescaleDB 2.31): ADD COLUMN with a
constant default, the UPDATE and the DELETE work (DML on compressed chunks, ≥ 2.11).

### Cleaning what is stored (offered, never automatic)
`netmon.ingest.syslog_cleanup`: the preview counts the matching rows stored up to `until` (for `keep`: the rows
beyond the newest `keep_n` per source); the cleanup deletes exactly those, walking `time` in one-hour slices
(`ix_syslog_time` / chunk exclusion) with `DELETE … WHERE (id, time) IN (SELECT … LIMIT 5000)` per transaction
and a short pause between statements, so the ingest writer keeps going and no long table lock is taken in either
mode. `keep` cutoffs: the `keep_n`-th newest row per source (`row_number()`), then the rows that stay are tagged
with the rule so the per-write prune keeps the total at `keep_n`.

## [syslog-protection] Migration (`0018`)
File `backend/netmon/migrations/versions/0018_syslog_protection.py`, `revision = "0018"`, `down_revision = "0016"`
(**merge note:** another branch may add `0017`; when both are merged `down_revision` here becomes `"0017"` — the id
is written only in that file, tests read the head from the scripts). Plain DDL, identical in TimescaleDB and plain
PostgreSQL mode, idempotent. `upgrade()`: `CREATE TABLE syslog_filters`; `ALTER TABLE syslog_messages ADD COLUMN
repeat_count integer NOT NULL DEFAULT 1, last_seen timestamptz NULL, filter_rule_id integer NULL` (constant
defaults: catalog only, no rewrite of the existing rows); the partial index. `downgrade()`: drops the index, the
three columns (repeat counts are lost, every row stays) and the table. An older release on the upgraded database
keeps working: its INSERT leaves the new columns at their defaults.

# **[profiles]** Connection profiles (release 1.6.0)

API: [api.md § Connection profiles](api.md#profiles-connection-profiles). Work split, edge cases and open questions:
[connection-profiles.md](connection-profiles.md). UI name: "Connection profiles" / "פרופילי חיבור" (never "templates":
that word belongs to the sensor/device templates). No feature toggle (owner decision). Code:
`netmon.services.conn_profiles`.

A **connection profile** is a named, globally defined credential set of one **kind** (`snmp` or `ssh` in 1.6.0).
Every group and device chooses, **per kind**, one of three **modes**:

| Mode | Stored as | Meaning |
|---|---|---|
| `inherit` | no assignment row and `<kind>_credentials` NULL | as before 1.6.0: take the parent's |
| `profile` | a `connection_profile_assignments` row for (node, kind); `<kind>_credentials` NULL **or the node's earlier manual data, kept dormant** | a **reference**: the profile's current data is used, so editing the profile takes effect everywhere at once. Dormant manual data is never used while the reference exists; it comes back when the node leaves the profile for manual (owner decision Q2) |
| `manual` | `<kind>_credentials` NOT NULL (the existing jsonb, unchanged form); no assignment row | as before 1.6.0: the node's own data |

A profile reference inherits down the tree exactly like manual data: a group in mode `profile` gives that profile
to every descendant group and device that is in mode `inherit`.

## [profiles] Kinds (code registry, not a table)
`netmon.services.conn_profiles.KINDS` maps a kind to: the API input model, the stored form (merge / seal / open),
the response serializer, the node column (`groups.<column>` / `devices.<column>`), the "nothing found" fallback and
the connection test. 1.6.0 registers:

| kind | Node column | Credential shape (stored form and validation unchanged) | Fallback at the end of the chain |
|---|---|---|---|
| `snmp` | `snmp_credentials` | [SNMP credentials](#snmp-credentials-jsonb-in-groupssnmp_credentials--devicessnmp_credentials) | the built-in default (`v2c`, community `public`), source `default` |
| `ssh` | `ssh_credentials` | [[3] SSH credentials](#3-ssh-credentials-jsonb-in-groupsssh_credentials--devicesssh_credentials) | none (source `none`) |

A future kind (e.g. `wmi`, `http_auth`) is added by registering it in `KINDS` (plus its own node column for the
manual mode, as every credential kind has today). The two profile tables below need **no** change: `kind` is
checked by format in the database and by the registry in the API.

## [profiles] `connection_profiles`
| Column | Type | Constraints |
|---|---|---|
| id | integer | identity PK |
| kind | text | NOT NULL, `CHECK (kind ~ '^[a-z][a-z0-9_]{1,31}$')`. The API accepts only registered kinds. **Immutable** after create. |
| name | varchar(128) | NOT NULL (trimmed, 1–128). Unique index `ux_connection_profiles_name (kind, lower(name))`: unique **per kind**, case-insensitive (an SNMP and an SSH profile may both be called "Core") |
| description | text | NOT NULL DEFAULT '' (≤ 1000 characters, API-checked) |
| data | jsonb | NOT NULL. The credential object in the stored form of its kind (below) |
| created_at, updated_at | timestamptz | NOT NULL DEFAULT now() |

`UNIQUE (id, kind)` (constraint `uq_connection_profiles_id_kind`): the target of the composite foreign key below.

**Stored form of `data`** — "encrypted the same way as today", with the same helpers as the node columns:

- `snmp`: the [1.4.2] storage form (`netmon.services.secretbox`, `seal_snmp` / `open_snmp`) with owner
  `conn_profile:<id>` (AAD `netmon/secret/conn_profile:<id>/<field>`). **Encrypted copies only, never a plaintext
  copy**, whatever `secrets_plaintext_removed` says: no older release reads this table, so the 1.4.2 plaintext
  transition does not apply. As for every sealed row, the row is inserted without secrets and sealed after the
  flush (the id is part of the AAD).
- `ssh`: the [3] form exactly (`username`, `port`, `legacy_algorithms`, `password_enc`, `private_key_enc`,
  `passphrase_enc`, `enable_password_enc`; AAD `b"ssh.<field>"`), written by `configbackup.credentials.merge`, so
  the config-backup code decrypts profile and manual SSH data with one function.
- Validation of a profile's credentials is exactly the validation of the manual credentials of that kind
  (SNMP: `api/common.py` v3 rules, a new object without `community` gets `"public"`; SSH: username required, a
  password or a private key required, the key must parse).
- A secret that cannot be decrypted (database restored on a server with another `secret.key`) reads as not set,
  as for manual credentials: the profile reports `credentials_unreadable: true`; devices using it **do not** fall
  back to the default community (same rule as [1.4.2]); SSH devices using it are not eligible for config backup
  (`no_credentials`). Re-entering the secret in the profile repairs every device that uses it.

## [idea-S9] `credential_accounts`

Shared logins (migration `CRED-ACCOUNTS`, `0047_credential_accounts`; nothing else touched).

| Column | Type | Notes |
|---|---|---|
| id | integer identity | PK |
| name | varchar(128) | NOT NULL; unique index `ux_credential_accounts_name (lower(name))` |
| description | text | NOT NULL DEFAULT '' |
| data | jsonb | NOT NULL: `{username, password_enc}`, sealed with the owner `credential_account:<id>` (the password encrypted only) |
| created_at / updated_at | timestamptz | NOT NULL DEFAULT now() |

A profile of kind `winrm` / `ldap` / `psrp` / `db` that uses an account has `account_id` (clear) in its own
`connection_profiles.data` **and a sealed copy** of the account's username / password in its own secret fields
(owner `conn_profile:<id>`, as before). Every reader of profiles (collector handles, tests, AD import, an older
release after a downgrade) therefore reads the profile unchanged; `PATCH /api/credential-accounts/{id}`
refreshes the copies in the same transaction. No foreign key (the reference lives in JSONB): deleting an account
in use is refused by the API (`account_in_use`, rows locked `FOR UPDATE` / `FOR SHARE` against a concurrent
profile save). A manual copy to a group / device (`copy-from-profile`) copies the login, never `account_id`.
`netmon secrets rekey` re-encrypts `credential_accounts.data`. Downgrade: refused while accounts exist unless
`NETMON_FORCE_DOWNGRADE=1`; profiles keep their last login.

## [idea-S5] `device_template_sync`

A device template kept in sync (migration `TEMPLATE-SYNC`, `0049_template_sync`; nothing else touched).

| Column | Type | Notes |
|---|---|---|
| device_id | integer | PK part; FK devices ON DELETE CASCADE |
| template_id | varchar(64) | PK part; the device template's id |
| enabled | boolean | NOT NULL DEFAULT false |
| known | jsonb | NOT NULL DEFAULT '[]': row keys the sync has seen (a sensor the user deleted is never re-added); [1.10.0] a row key is `["row", walk_oid, percent column \| null, label]` for a row with a unique label, else the index identity key; the first element `["#row-keys", 1]` marks keys already in this form (without it, index keys of an earlier version, mapped once at the next sync; no migration) |
| ignored | jsonb | NOT NULL DEFAULT '[]': row keys the user excluded (same form) |
| last_sync_at, last_result | timestamptz / jsonb | NULL until the first sync |
| created_at, updated_at | timestamptz | NOT NULL DEFAULT now() |

Index `ix_device_template_sync_due (last_sync_at) WHERE enabled`. The sensors a sync adds are ordinary template
sensors (`origin = template:<id>`); its marks are flags in `sensors.state` (`template_sync_new`,
`template_sync_missing`). For 1.11 (linked templates) the table maps one-to-one to a device's link to a template.
Downgrade: refused while rows exist unless `NETMON_FORCE_DOWNGRADE=1`.

## [profiles] `connection_profile_assignments`
One row per (node, kind) in mode `profile`.

| Column | Type | Constraints |
|---|---|---|
| id | integer | identity PK |
| kind | text | NOT NULL |
| profile_id | integer | NOT NULL, index `ix_cpa_profile (profile_id)` |
| group_id | integer | NULL, FK `groups.id` ON DELETE CASCADE |
| device_id | integer | NULL, FK `devices.id` ON DELETE CASCADE |
| created_at | timestamptz | NOT NULL DEFAULT now() |

- `CHECK (num_nonnulls(group_id, device_id) = 1)` (`ck_cpa_one_owner`).
- `FOREIGN KEY (profile_id, kind) REFERENCES connection_profiles (id, kind) ON DELETE RESTRICT`
  (`fk_cpa_profile_kind`): a node can never reference a profile of another kind (**kind mismatch is impossible
  in the database**, the API answers `422 profile_kind_mismatch` before that), and a referenced profile can never
  be deleted (the API answers `409 profile_in_use` before that).
- `UNIQUE (group_id, kind)` (`ux_cpa_group`) and `UNIQUE (device_id, kind)` (`ux_cpa_device`): one reference per
  node and kind (NULLs are distinct, so the two constraints do not collide).
- Deleting a group or device deletes its rows (cascade, also for whole subtrees).
- **[1.7.0]** A group / device update that changes only its reference or mode (rows here, the node row itself
  unchanged) still sets the node's `updated_at`; a request that changes nothing does not.

**Dormant manual data** (owner decision Q2, changed after the first contract): choosing a profile on a node in
mode `manual` **keeps** its `<kind>_credentials` unchanged (dormant, still encrypted as before, covered by
`secrets rekey` and `transform_all` like any node column). An assignment row therefore decides the mode, whatever
the column holds. Writes (every API write, same transaction):

- set a profile → insert / update the assignment row; the column is left as it is (dormant), unless the request
  also says `K_credentials: null`, which clears it;
- leave the profile for manual **restoring** the dormant data → delete the assignment row (the column becomes
  active again);
- set new manual data → write the column, delete the assignment row;
- inherit → delete the assignment row **and** set the column to NULL (dormant data is discarded);
- copy into manual (`copy-from-profile`) → the column is overwritten with a copy of the profile, the assignment
  row deleted.

## [profiles] Resolution (pure `netmon.services.conn_profiles.resolve(kind, chain, profiles)`)
`chain` = the device, then its group, its parent group, … up to the root (the group chain is walked at most 100
deep, as today; a group's own effective value starts the chain at that group). Each element carries the node's
`<kind>_credentials` (stored form) and its assignment's `profile_id` (or NULL).

1. Walk the chain from the device upward. At each node:
   1. an assignment row exists → use the profile's current `data` (decrypted with the profile's owner);
      source = this node, mode `profile`, `profile_id`. Stop. (The node's column, if set, is dormant manual data
      and is not used.)
   2. else `<kind>_credentials` NOT NULL → use it (decrypted with the node's owner); source = this node, mode
      `manual`. Stop.
   3. else (mode `inherit`) → go to the parent.
2. Nothing found → the kind's fallback (SNMP: built-in default, source `default`; SSH: none, source `none`).
3. SNMP result as today: `{**DEFAULT_SNMP, **data}`, always plaintext, used only in memory.

**Both present on one node** is a normal state: mode `profile` with dormant manual data (rule 1.1). There is no
start-up repair. Readers that collect "every credential object" (the trap receiver's known communities and v3
users) ignore dormant data: only active data (manual nodes and profiles) counts.

**Origin** (what the UI shows, computed with the same walk, `netmon.services.conn_profiles.origin`): the deciding
node (`self` / an ancestor group / `default` / `none`), its mode and its profile id and name (API field
`effective_snmp` / `effective_ssh`, see api.md). The existing `Device.effective_snmp_source` / `effective_ssh_source`
keep their meaning: `device` = the device decides itself (manual **or** profile), `group` = an ancestor decides.

Every reader of credentials goes through this one function: the poller (`services.sensors.effective_credentials`
→ `build_context`), SNMP interface enumeration, template apply and interface selection, port inventory
(`ports/runner`), topology refresh, the config-backup sysObjectID probe and `configbackup.service.load_contexts`,
the trap receiver's v3 users and known communities (`ingest.pipeline.rebuild_sources`), discovery (group
credentials) and import, the tree-move preview, the assistant's template-draft walk. A reader that resolves from a
preloaded inventory (`services.status.Inventory`, topology, ingest) loads the assignment rows and the profiles in
the same pass (one query each), never per device.

## [profiles] Deleting a profile
A profile is **in use** while any of these reference it: an assignment row (group or device, direct reference),
or a saved discovery profile whose `options.snmp_profile_ids` or `options.ssh_profile_ids` contains its id. A profile in use cannot be deleted
(`409 profile_in_use`, with the counts); the "used by" list is `GET /api/connection-profiles/{id}/usage`.
Devices that only **inherit** the profile through a group are not direct uses (removing the group's reference
removes theirs) but are counted (`devices_effective`) so the UI can say how many devices an edit affects.
**[infra-F0] Correction (IT-X17):** this holds for **every** kind, the node-table kinds (`http_api`, later ones)
included: `devices_effective` counts the devices whose effective credential of that kind resolves to the profile
(direct assignment, or inherited through the group chain from a `node_credentials` row referencing it), computed with
the same resolution as the collector's resolver (one set-based query per kind, never per device). Undercounting would
tell an admin that an edit affects fewer devices than it does.

Not a use: a finished or running discovery scan (it keeps its own sealed snapshot of the credentials), audit rows
(they hold the name as text).

Race-free check: `DELETE` locks the profile row (`SELECT … FOR UPDATE`), counts the uses, then deletes; every write
that adds a use (assignment, discovery profile `snmp_profile_ids` / `ssh_profile_ids`) first takes `SELECT … FOR SHARE` on the profile
row. The foreign key `fk_cpa_profile_kind` (RESTRICT) is the last safety net for assignments.

## [profiles] Discovery
- **Scan options** gain `snmp_profile_ids` (int[], default `[]`, 0–8 distinct ids, each an existing profile of
  kind `snmp`). Stored in `discovery_profiles.options` and in `discovery_scans.options` (ids only, no secrets).
- **Credential order** (replaces the 2a order; stops at the first that answers): 1) the target group's effective
  SNMP credentials (now profile-aware), 2) each profile of `snmp_profile_ids` in the given order — skipped when it
  is the profile that already supplied 1) —, 3) each `extra_communities` entry (v2c), 4) each `extra_v3` entry.
  All attempts use `snmp_port` when set (else the credential's own port), `timeout_s = snmp_timeout_s`,
  `retries = 0`. At most 17 attempts per host (1 + 8 + 5 + 3), still within the 25 s SNMP budget per host.
- **Snapshot:** each entry of `discovery_scans.credentials` (internal, sealed as today) gains `"_profile_id"`
  (int | null; for entry 0 the profile the group's effective credentials came from, if any) and `"_origin"`
  (`group` | `profile` | `extra`). Profiles are read **once when the scan starts**; editing or deleting a profile
  later does not change a running scan.
- **`discovery_results` gains** `snmp_profile_id integer NULL` (no FK: a snapshot; the profile may be deleted
  later): the `_profile_id` of the credential that answered.
- **Import** (`netmon.discovery.importer`, pure decision `snmp_choice(C, index, G, G_origin, profile_now,
  port_used)`), for an item whose SNMP answered and whose `save_snmp` is `true` (owner decision for 1.6.0: per
  item, omitted / null / `false` → `inherit`, nothing stored, the device may then not answer SNMP; whether it would
  is reported by `inheritance()` below). `C` = the credential that answered, `P` = its `_profile_id`,
  `G` = the import group's current effective credentials and `G_origin` their origin:
  1. `index = 0` and `C` equals `G` (the 2a comparison: every field except `timeout_s` / `retries`) → `inherit`
     (unchanged 2a rule).
  2. `P` is not NULL and `G_origin` is profile `P` (the import group already inherits that profile) → `inherit`.
  3. `P` is not NULL, profile `P` still exists with kind `snmp`, and the port used for `C` equals the profile's
     current port (no `snmp_port` override, or an override equal to it) → mode `profile`, an assignment row
     device → `P`. **This is the "linked to the profile that worked".**
  4. Otherwise → mode `manual`, a copy of `C` with `timeout_s = 2`, `retries = 1` (the 2a rule; covers a deleted
     profile and a port override).
- **SSH login check (owner decision Q3, opt-in).** Scan options gain `ssh_profile_ids` (int[], default `[]`, 0–3
  distinct ids of profiles of kind `ssh`) and `ssh_credentials` (typed SSH credentials for this scan / discovery
  profile, the [3] input object; default none). A scan with neither behaves exactly as before. Otherwise, for every
  **found** host, after the probes and before the result is stored:
  - candidates in order: each profile of `ssh_profile_ids`, then the typed credentials; at most 4;
  - a candidate is tried only when its own port is among the host's `open_ports` of this scan (so TCP probing must
    be on and its port in `tcp_ports`; 22 is a default port); otherwise it is skipped (not an attempt);
  - **one** login attempt per candidate, stop at the first success; each attempt is the session engine's
    connect → host key → auth, then disconnect (`run_session(driver=None, commands=False)`): no shell, no prompt,
    **no command** of any kind; at most 20 s per attempt; at most 4 hosts in SSH at a time per scan;
  - host keys: every presented key is accepted for this check and **nothing is stored or pinned** (discovered
    hosts are usually not devices yet). The existing config-backup flow pins the key at a device's first backup or
    device SSH test (TOFU), as before;
  - snapshot: the candidates are copied into `discovery_scans.ssh_candidates` (jsonb list, internal, never
    returned) **once when the scan starts**: `{"_profile_id": int | null, "_origin": "profile" | "typed", ...the
    [3] stored form}` (secrets stay encrypted with the [3] AAD `ssh.<field>`; covered by `netmon secrets rekey`).
  - **Operational risk:** a failed SSH login can lock an account or raise a security alert on the device. Hence
    opt-in, at most 4 candidates, one attempt each, only on hosts whose SSH port is open; the UI shows a warning.
- **`discovery_results` gains** `ssh_attempted boolean NOT NULL DEFAULT false` (at least one candidate was tried),
  `ssh_ok boolean NOT NULL DEFAULT false`, `ssh_credential text NULL` (`profile` | `typed`, the candidate that
  logged in) and `ssh_profile_id integer NULL` (no FK, snapshot). Never a secret.
- **Saved discovery profiles:** `options.ssh_profile_ids` is stored as is (ids); `options.ssh_credentials` in the
  [3] stored form (encrypted; covered by `netmon secrets rekey`). Listing an SSH profile makes it "in use", like
  `snmp_profile_ids`.
- **Import of SSH** (pure decision `netmon.discovery.importer.ssh_choice(save, ssh_ok, candidate, G_origin,
  profile_now)`): `save` = the item's `save_ssh` (omitted / null = false, owner decision for 1.6.0). Not saved, or no login succeeded → `inherit` (as before). Else, with `C` the candidate that
  logged in and `P` its `_profile_id`:
  1. `P` set and the import group's effective SSH already comes from profile `P` → `inherit`;
  2. `P` set and profile `P` still exists with kind `ssh` → mode `profile` (assignment device → `P`);
  3. otherwise (typed credentials, or the profile was deleted since) → mode `manual`, a copy of `C`'s stored form.
  Each SSH assignment / manual save is audited (`device.update`, `reason: "discovery_import"`).
- **Inheritance check** (`netmon.discovery.importer.inheritance(scan, group)`, api.md `GET …/inheritance`; pure
  helpers `snmp_inherits_same` / `ssh_inherits_same`): per result, `same` when the import group's effective
  credential comes from the profile that worked (`_profile_id`) or equals the credential that worked (SNMP: the 2a
  comparison; SSH: the decrypted login), else `differs`. Read-only.

## [profiles] Secrets tooling, backup and restore
- `pg_dump` / `ops/restore.sh` / the daily backup cover the two tables like any other. A restore on a server with a
  different `secret.key` behaves as described above (`credentials_unreadable`).
- `netmon secrets rekey` (`services/rekey.py`) re-encrypts `connection_profiles.data` (SNMP owner
  `conn_profile:<id>`, SSH `ssh.<field>`).
- `secretbox.transform_all` (start-up, `remove-plaintext`, `restore-plaintext`, the 0012 downgrade): profile rows
  are always kept **encrypted-only**; `keep_plaintext=None` (the 1.4.1 form) leaves them untouched (1.4.1 has no
  such table).
- The audit log never contains a profile secret: the secret fields are masked by the existing
  `services.audit.redact` (`community`, `v3_*_key`, `*_enc`, …); profile audits record the non-secret fields and
  `"***"` for a changed secret.

## [profiles] Migration (`0019`)
File `backend/netmon/migrations/versions/0019_connection_profiles.py`, `revision = "0019"`,
`down_revision = "0018"` (release 1.6.0 ships directly on 1.5.1; the interface-noise and preferences migrations of
1.7.0 follow it as `0020`–`0022`). Tests read the head and the down revision from the scripts. Plain DDL, identical in TimescaleDB and plain PostgreSQL mode (no
hypertable is touched; `discovery_results` is a plain table), idempotent (`IF NOT EXISTS`, constraints dropped and
re-added).

- `upgrade()`: `CREATE TABLE connection_profiles` (+ `uq_connection_profiles_id_kind`,
  `ux_connection_profiles_name`, the kind check); `CREATE TABLE connection_profile_assignments` (+ the FKs, checks,
  unique constraints, `ix_cpa_profile`); `ALTER TABLE discovery_results ADD COLUMN IF NOT EXISTS snmp_profile_id
  integer NULL`; `discovery_results.ssh_attempted` / `ssh_ok` (boolean NOT NULL DEFAULT false), `ssh_credential`
  (text NULL), `ssh_profile_id` (integer NULL); `discovery_scans.ssh_candidates` (jsonb NOT NULL DEFAULT '[]').
  **No data is changed**: every existing group and device stays `manual` (credentials set) or
  `inherit` (NULL), and every effective credential is byte-identical.
- `downgrade()`: needs `secret.key` (passed like 0012) only when an assignment exists. For every assignment row the
  profile's data (the node's effective value) is **materialised** into the node's column, overwriting dormant
  manual data there (SNMP re-sealed for the node owner in the current secrets form; SSH copied as is), so the node
  keeps working credentials as `manual`;
  then the column, the assignments and the profiles are dropped. A profile secret that cannot be decrypted stops the
  downgrade with an error, nothing changed. Discovery profiles lose `snmp_profile_ids`, `ssh_profile_ids` and
  `ssh_credentials` (the 1.5 options model rejects unknown keys, so the keys are removed from
  `discovery_profiles.options` and `discovery_scans.options`); the new result / scan columns are dropped.
- **Container rollback without downgrade** (an older image on the migrated database; owner decision Q1: accepted,
  documented): the older release ignores both tables, so a node in mode `profile` behaves there as its column
  says: with dormant manual data it uses that data (the node's settings before the profile was chosen), without
  it as `inherit`. When 1.6 is back, the reference decides again (an edit of the manual data made by the older
  release stays dormant). See [connection-profiles.md](connection-profiles.md#owner-decisions).

---

# **[if-noise]** Interface sensor event noise

Improvements of existing behaviour: plain settings keys, **ON by default (also after an upgrade)**, each with an
off switch. API: [api.md § [if-noise]](api.md#if-noise-interface-sensor-event-noise). Finding behind it (an
installation with 18,140 events): 90 % were interface sensors going up / down, 20 sensors (1.9 %) made 28 % —
user ports following PCs; and "important ports only" treated every port with an interface sensor as important.

## [if-noise] Columns (`events`)
| Column | Type | Meaning |
|---|---|---|
| `noise` | text NULL CHECK IN (`pending`,`debounced`,`flapping`) | NULL = shown in the event log. `pending`: a change still in its debounce hold; `debounced`: it reverted within the hold (and so did the change back); `flapping`: collapsed into the sensor's `sensor_flapping` row |
| `noise_until` | timestamptz NULL | `pending`: when the row is shown at the latest, if no check confirms it first (index `ix_events_noise_pending (sensor_id, noise_until)` WHERE `noise = 'pending'`) |
| `flap_count` | integer NULL | `sensor_flapping`: changes counted in the episode (the window count at the start, then +1 per change) |
| `flap_last` | timestamptz NULL | `sensor_flapping`: the last change |
| `flap_end` | timestamptz NULL | `sensor_flapping`: when the episode settled; NULL = still flapping (index `ix_events_flapping_open`) |

`events.kind` gains **`sensor_flapping`**. Rows are never deleted by the protections (retention as before), so
reports, availability, the AI correlation and anything else reading `events` directly still see every change; the
event-log readers (`GET /api/events` default, dashboard recent events, device timeline `status`, NOC recent
alerts) filter `noise IS NULL`.

## [if-noise] Sensor event debounce (`netmon.services.event_noise`, called by `poller.processor.persist`)
For a `status_change` written by the poller, in the same transaction (the sensor row is locked), when
`sensor_event_debounce_enabled` and the old status is not NULL / `unknown` / `paused` (first check, resume,
restart: never debounced) and the new one is not `unknown` / `paused`:

1. `hold = max((sensor_event_debounce_polls + 0.5) × interval_s, sensor_event_debounce_min_s)` (pure
   `hold_seconds`).
2. The sensor's newest `pending` row P (`FOR UPDATE`): if the new status is P's `old_status` and the change is at
   most `hold` after P → both rows `debounced` (a blip). Otherwise P is shown now (`noise` NULL) — the earlier
   status held until something else happened.
3. The new row becomes `pending`, `noise_until = time + hold + timeout + 5 s` (timeout = min(interval, 120), so a
   check that started inside the hold and is still running can still cancel it).
4. **Confirmation** (`EventNoise.on_same`, a check that keeps the status): after `sensor_event_debounce_polls`
   confirming checks (and at least `sensor_event_debounce_min_s` after the change) the pending row is shown
   (`noise` NULL, `event.created`). Which sensors have a pending row is kept in memory (rebuilt from the table at
   start), so the other checks cost no query.

A sweeper (every 5 s, `rt.clock`) is the fallback for a change no check confirms (sensor paused / deleted, poller
stopped): `UPDATE events SET noise = NULL … WHERE noise = 'pending' AND noise_until <= now RETURNING …`, then
`event.created`. The state is in the database, so a restart shows the due rows on the first sweep. Event sensors
(trap / syslog / flap / backup …) and the other writers (pause, cascade `unreachable`, stale marking) are not
debounced. Examples at a 60 s interval and the defaults: down at t, up at t+60 → no rows shown; down at t, still
down at t+60 → the down is shown at t+60 with its real time t.

## [if-noise] Flapping collapse
One definition of flapping: the [2b-3] pure `FlapTracker` (`ingest/flapping.py`) and its keys `flap_threshold`
(5 changes) / `flap_window_min` (10) / `flap_quiet_min` (15), keyed per polled sensor (`(sensor_id, 0)`) in a
second instance (`rt.event_noise.tracker`) that runs whether or not the `flapping` feature is ON — the feature's
port tracker, alert suppression and `port_flap` sensors are unchanged. Every change that passes the exemptions
above (also debounced ones) is fed in, before the debounce.
- From the change that reaches the threshold on (and while flapping): the row gets `noise = 'flapping'`; pending
  rows of the sensor become `flapping`; the sensor's open `sensor_flapping` row is created (`flap_count` = the
  window count) or updated (`flap_count` + 1, `flap_last`, `new_status` = the latest status, message).
- Settled (no change for `flap_quiet_min`, sweeper `tracker.expire`): `flap_end` is set, `new_status` = the
  sensor's status. If the newest **shown** `status_change` of the sensor does not end in its current status, the
  newest hidden (`flapping` / `debounced`) change to that status is shown, so the log always ends in the real state.
- Restart: open rows (`flap_end` NULL) are restored into the tracker (`mark_flapping` at `flap_last`).
- `sensor_event_flap_enabled` OFF: open episodes are settled at once; nothing is collapsed afterwards (both only for
  sensors without an override `on`; see Overrides).

## [if-noise] Important-port criteria (`netmon.ports.importance`)
`port_reasons` adds two reasons: **`description`** (`switch_ports.alias` matches
`important_port_description_pattern`, RE2, case-insensitive, via `util.saferegex`) and **`marked`** (override
`true`). `DeviceImportance.counted(idx)` keeps the reasons in `important_port_criteria` plus `description` /
`marked`; a port with override `false` counts nothing. Used by the ports API, the apply selection, the default
impact of new interface sensors and the ingest `PortInfo` (link-down / flapping scope `important`), where
`critical_sensor` in the criteria adds the ports with a `critical` `snmp_interface` sensor (the pre-upgrade rule),
`event_linkdown_include_trunks` still filters trunks, and override `false` ports are removed. A device with neither
port inventory nor counted critical sensors keeps "every port important" (importance unknown).

**Upgrade.** Before, the link-down scope always added ports with a critical interface sensor, so after a template
created sensors on every port of a device without port inventory (impact `critical` there) every port became
important. Migration `0020` writes `important_port_criteria = ["uplink","lag","trunk","irf","critical_sensor"]` on an
**existing** install (any `settings` row present): nothing that alerted before stops alerting; the Settings card
shows a notice to clear `critical_sensor`. A fresh install uses the code default without it.

## [if-noise] Table `port_importance_overrides`
| Column | Type | Notes |
|---|---|---|
| device_id | integer NOT NULL FK devices ON DELETE CASCADE | PK with if_index |
| if_index | integer NOT NULL | |
| important | boolean NOT NULL | true = always important, false = never |
| updated_at | timestamptz NOT NULL DEFAULT now() | |
| updated_by | integer NULL | user id (no FK, as `port_kind_overrides`) |

**[1.10 fix]** When the device renumbers its interfaces the row follows its port by name (§ "Port settings
follow a renumbered port").

## [if-noise] Settings keys
| Key | Type | Default | Limits / meaning |
|---|---|---|---|
| `sensor_event_debounce_enabled` | bool | **true** | debounce of polled-sensor event rows |
| `sensor_event_debounce_polls` | int | 1 | 1–10 |
| `sensor_event_debounce_min_s` | int | 0 | 0–3600 |
| `sensor_event_flap_enabled` | bool | **true** | flapping collapse of polled-sensor event rows |
| `important_port_criteria` | list | `["uplink","lag","trunk","irf"]` | subset of `uplink`, `lag`, `trunk`, `irf`, `critical_sensor`; an upgraded install gets `critical_sensor` added by migration `0020` |
| `important_port_description_pattern` | str | `""` | ≤ 200, RE2 |

A change of the first four re-reads `rt.event_noise` (OFF shows the pending rows / settles the episodes of every
sensor whose effective value is now OFF — an override `on` keeps it; see Overrides); a change of the last two drops
the ingest's cached important-port sets. The first four are the global values of the per-sensor / device / group
overrides below.

## [if-noise] Overrides (`groups`, `devices`, `sensors`; migration `0021`)
| Column (on each of the three tables) | Type | Meaning |
|---|---|---|
| `noise_debounce` | text NOT NULL DEFAULT `'inherit'` CHECK IN (`inherit`,`on`,`off`) | debounce of the sensor's event-log rows |
| `noise_flap` | text NOT NULL DEFAULT `'inherit'` CHECK IN (`inherit`,`on`,`off`) | flapping collapse |
| `noise_debounce_polls` | integer NULL CHECK 1–10 | NULL = inherit |
| `noise_debounce_min_s` | integer NULL CHECK 0–3600 | NULL = inherit |

**Resolution** (pure `netmon.services.noise_override.resolve`): levels most specific first — the sensor, its device,
the device's group, the parent groups (`groups.parent_id` chain, nearest first, the same walk as the inherited SNMP /
SSH credentials and the dependency `inherit`) — then the global settings key. A mode key is decided by the first
level that says `on` / `off`; a value key by the first non-NULL value. Each key is resolved on its own (e.g. the
device may decide `flap` while a group decides `debounce_polls`). Loading: `sensor_levels` (sensors ⋈ devices for
any set of ids, then one `WITH RECURSIVE` over the groups they need); the inventory (`load_inventory`) carries the
group / device overrides for `device_out` / `group_out`.

**Write path.** `EventNoise.on_change` resolves the sensor's effective values (two small queries per status change;
transitions exempt from the protections cost none) and applies the debounce / flapping rules above with the
sensor's `polls` / `min_s`; a sensor whose flapping collapse is OFF is not fed into the tracker. `on_same` resolves
only for a sensor with a pending row (in memory, as before); a sensor whose debounce became OFF shows such a row on
its next check.

**Release** (`EventNoise.release()`): called after an override change (sensor / device / group PATCH, create, bulk),
a device moved to another group, a group's parent changed, `POST /api/tree/move`, a change of the global keys
(`reload`) and at start. It resolves only the sensors with something held back (pending rows, open
`sensor_flapping` rows, tracker entries): debounce OFF → their `pending` rows are shown (`event.created`); flapping
OFF → the open episode is settled (`flap_end`, reconcile) and the tracker forgets the sensor. Deleted sensors are
dropped from memory. The overrides live in the tables, so a restart applies them as before it.

## [if-noise] Migration (`0021`)
File `backend/netmon/migrations/versions/0021_noise_overrides.py`, `revision = "0021"`, `down_revision = "0020"`.
`upgrade()` adds the four columns with their CHECK constraints to `groups`, `devices` and `sensors` (constant
default / NULL: catalog only, no rewrite; none of the three is a hypertable, identical in TimescaleDB and plain
PostgreSQL mode); idempotent. `downgrade()` drops them (every sensor follows the global settings again). Existing rows
get `inherit`, so nothing changes until an override is set.

## [if-noise] Migration (`0020`)
File `backend/netmon/migrations/versions/0020_event_noise.py`, `revision = "0020"`, `down_revision = "0019"`
(`0019_connection_profiles`, release 1.6.0). Plain
DDL, identical in TimescaleDB and plain PostgreSQL mode (`events` is a plain table in both), idempotent.
`upgrade()`: `events_kind_check` with `sensor_flapping`; `events.noise` (+ `events_noise_check`), `noise_until`,
`flap_count`, `flap_last`, `flap_end` (NULL defaults: catalog only); the two partial indexes;
`port_importance_overrides`; on an existing install the `important_port_criteria` row (see Upgrade).
`downgrade()`: deletes the settings row and the `sensor_flapping` rows, drops the table, indexes, columns (hidden
rows become ordinary shown rows for the older release) and restores the kind check. An older release on the upgraded
database keeps working (its INSERT leaves the new columns NULL = shown).

# **[prefs]** `users.preferences`

Migration `0022_user_preferences` (down_revision `0021`). API:
[api.md § [prefs]](api.md#prefs-account-ui-preferences).

| Column | Type | Constraints |
|---|---|---|
| preferences | jsonb | NOT NULL DEFAULT `'{}'::jsonb` |

- An object of the account's UI preferences (theme, topology map options, logs live tail, sensor chart range,
  menu state, inventory tree nodes, port list columns, data table column layouts, assistant chat model). The keys
  and value types are a whitelist in `netmon.services.preferences` (`PREFERENCES` for exact keys, `FAMILIES` for
  key patterns with a cap: `table.<table id>`, at most 30); the API refuses anything else, every value is bounded,
  and the stored object is at most 32 KiB, so the column cannot grow without bound. Stored values are never
  `null` (a `null` in a PATCH removes the key). The full key list: api.md.
- Written only by `PATCH /api/auth/me` as one `UPDATE users SET preferences = (preferences || $set) - $remove`
  (merge per key, atomic). No audit row. `updated_at` changes with it.
- Returned only to the user themself through `serialize.me_out` (`user_out`, used for anyone else, omits it),
  which returns only known keys with valid values: a key dropped from the
  whitelist by a later release, or a hand-edited row, is ignored (and stays until removed).
- `users` is not a hypertable in either mode (TimescaleDB or `NETMON_DISABLE_TIMESCALE=1`); adding the column
  with a constant default is catalog-only (no table rewrite). Migration idempotent (`ADD COLUMN IF NOT EXISTS`).
  `downgrade()` drops the column (the saved preferences are lost; the UI shows its defaults, and an older UI reads
  the browsers' old localStorage values again, which this release left in place).
- Numbering: the connection-profiles release shipped first (1.6.0, `0019_connection_profiles`); the noise
  revisions follow it as `0020` / `0021` and this one is `0022` (release 1.7.0).

---

# **[grouping]** Per-device alert grouping (release 1.8.0)

When several sensors of one device fail close together, the alert engine sends **one** notification per channel
about the device ("the device probably went down" / "multiple problems") instead of one per sensor. Release 1.8.0
also makes **held notifications visible** (§ Pending notification visibility). Decisions, final behaviour, upgrade
behaviour, task split, tests, acceptance tests and message templates: [alert-grouping.md](alert-grouping.md). API:
[api.md § [grouping]](api.md#grouping-per-device-alert-grouping).

Grouping is an improvement of existing behaviour and follows the project rule for protections: **ON by default
(also after an upgrade), with an off switch** at every level. It is **not** a 2b-3 feature toggle (those default to
OFF: `FeatureManager.load` reads a missing `feature_*_enabled` row as false, and `reset()` means "everything OFF");
it is the plain settings key `alert_grouping_enabled` (default `true`) plus group / device overrides, exactly like
the 1.7.0 event-noise protections.

**Off means exactly:** for a device whose resolved grouping is off (§ Overrides) the engine never opens a device
incident for it, never holds its rows for a collection window, and every notification about its sensors (problem,
recovery, escalation, reminder) is planned, sent and recorded as in 1.7.0 (same payloads, same times, same
`notification_sent` events, `alert_state.incident_id` NULL). The only differences from 1.7.0 that remain with
grouping off everywhere are the two visibility additions, which never change *when* or *whether* anything is sent:
the `notification_held` events (own switch `alert_hold_events_enabled`) and the pending-notification fields of the
API; and the "(after flapping)" label that email and Telegram now carry like Teams already did (§ Labels).

Nothing in this section reads from or writes to a monitored device.

## [grouping] Terms

| Term | Meaning |
|---|---|
| **row** | an `alert_state` row (rule R, sensor X) as in [2b-1](#2b-1-alert-state-escalation-reminders-ack). Rows are created, changed and deleted by `apply_event` exactly as before: rule matching (`on_statuses`, `severities`, sensor-specific rules), `delay_s`, the dependency hold, `problem_since`, escalation timer. |
| **T_due(r)** | the row's due time exactly as today: event time + the rule's `delay_s`, raised to the dependency hold (`parent_hold_until`) for a child's DOWN. |
| **sendable row** | a row whose problem notification is due now and that step 1 of the alert loop would **send** today: status down / warning, rule still active, sensor not acknowledged, device not in maintenance, port not flap-suppressed. Only sendable rows are ever grouped. |
| **grouping effective for device D** | the resolved `grouping` of D is on (§ Overrides) **and** D has at least N enabled, non-paused sensors (a device that can never reach N is never held: `too_few_sensors`). |
| **N** | the resolved `min_sensors` of D (default 3), snapshotted on the incident when it opens. |
| **W** | the resolved `window_s` of D (default 30 s, 0 = no wait), snapshotted on the incident when it opens. |
| **A** | the resolved `join_max_age_h` of D (default 24 h, 0 = no limit), snapshotted on the incident (as seconds) when it opens: the **join age limit**. |
| **mode** of a row | its rule's `grouping_mode`, or the global `alert_grouping_mode` when NULL: `wait` (default) or `immediate`. |
| **member** | a sensor of D that belongs to an incident (one `device_incident_members` row per sensor, however many rules match it). |
| **routed to channel c** | member X is routed to c when one of X's rows in the incident has c in its rule's channels (`alert_rule_channels`; for escalation: `escalation_channel_ids`). |
| **incident channel of X** | a channel that received an incident message (problem / summary) naming X, or that covered X when it joined (`device_incident_members.incident_channel_ids`). On those channels X's later stages (escalation, reminder, recovery) are incident messages; on X's other notified channels X keeps the individual flow of today. |
| **reachability sensor** of D | D's *primary availability sensor* as defined for dependencies ([2b-1](#2b-1-device-dependencies)): D's enabled `ping` sensor with the lowest `(sort_order, id)`; none when D has no enabled ping sensor. "The ping sensor" in the owner's wording. |
| **accepting** incident | an incident that new failures of D join (`device_incidents.accepting`): collecting, or notified and younger than A, and no partial recovery sent yet. At most one per device. |

## [grouping] Overrides (`groups`, `devices`; migration `0023`)

The pattern of the 1.7.0 event-noise overrides ([if-noise] § Overrides, branch `if-noise`): a mode column
`inherit` / `on` / `off` and a nullable value column per key and level; for every key the **first level that
decides wins**: the device → its group → the parent groups (nearest first, the same `groups.parent_id` walk as the
inherited SNMP / SSH credentials and the dependency `inherit`) → the global settings key. Each key is resolved on
its own (a device can take N from its group, W from the global setting and its own on / off). There is **no sensor
level** (the requirement is per device and per group).

| Column (on `groups` and `devices`) | Type | Meaning |
|---|---|---|
| `alert_grouping` | text NOT NULL DEFAULT `'inherit'` CHECK IN (`inherit`,`on`,`off`) | `off` = this device / every device below this group is never grouped; `on` = grouped even if an ancestor or the global switch says off |
| `alert_grouping_min_sensors` | integer NULL CHECK `2 <= v <= 50` | N; NULL = inherit |
| `alert_grouping_window_s` | integer NULL CHECK `0 <= v <= 300` | W in seconds; 0 = no wait; NULL = inherit |
| `alert_grouping_join_max_age_h` | integer NULL CHECK `0 <= v <= 720` | A in hours; 0 = no limit; NULL = inherit |

Global level: `alert_grouping_enabled`, `alert_grouping_min_sensors`, `alert_grouping_window_s`,
`alert_grouping_join_max_age_h` (§ Settings keys). The value columns are used whatever the mode column says (a group
can set W = 10 while inheriting on / off). Resolution is the pure function `netmon.services.inherited.resolve(levels,
keys)` — the shared inheritance resolver (alert-grouping.md § Task split: if 1.7.0 is merged first the generic part
of `noise_override.resolve` moves there; otherwise `inherited.py` is written with the identical algorithm and
`noise_override` switches to it at merge; one algorithm, two users). It returns, per key, `(value, source,
source_id, source_name)` with `source` ∈ `device` / `group` / `global`.

## [grouping] Settings keys

| Key | Type | Default | Limits / meaning |
|---|---|---|---|
| `alert_grouping_enabled` | bool | **`true`** | global level of the on / off resolution (the off switch for every device without an `on` override) |
| `alert_grouping_min_sensors` | int | 3 | 2–50; global N |
| `alert_grouping_window_s` | int | 30 | 0–300; global W (0 = no wait) |
| `alert_grouping_join_max_age_h` | int | 24 | 0–720; global A (0 = no limit) |
| `alert_grouping_mode` | text | `"wait"` | `wait` \| `immediate`; mode of rules whose `grouping_mode` is NULL |
| `alert_hold_events_enabled` | bool | **`true`** | write `notification_held` events (§ Pending notification visibility). Off: no such events; the API fields stay. |

No settings row is written by the migration: an upgraded install reads the code defaults, so grouping is ON after
the upgrade (alert-grouping.md § Upgrade behaviour).

## [grouping] `alert_rules` gains

| Column | Type | Constraints |
|---|---|---|
| `grouping_mode` | text | NULL CHECK IN (`wait`,`immediate`). NULL = the global `alert_grouping_mode`. |

## [grouping] `alert_state` gains

| Column | Type | Constraints |
|---|---|---|
| `incident_id` | bigint | NULL, FK `device_incidents.id` ON DELETE SET NULL. The incident the row belongs to (held, sent immediately, grouped or joined). NULL = the row follows today's flow only. |
| `incident_hold` | boolean | NOT NULL DEFAULT false. True = the row's problem send is **held** for the incident's decision (then `due_at` is NULL; the incident's `decide_at` wakes the loop). |
| `hold_reason` | text | NULL CHECK IN (`rule_delay`,`dependency`,`grouping_window`,`maintenance`,`flapping`). Why the row's problem notification is not sent yet (§ Pending notification visibility). NULL = nothing held. |
| `hold_since` | timestamptz | NULL — when the current hold began |
| `hold_until` | timestamptz | NULL — end of the current hold when it is exact (`rule_delay`, `dependency`: = `due_at`; `grouping_window`: = the incident's `decide_at`); NULL for `maintenance` / `flapping` (computed when read) |

Index `ix_alert_state_incident (incident_id) WHERE incident_id IS NOT NULL`.

## [grouping] `device_incidents`

| Column | Type | Constraints / meaning |
|---|---|---|
| id | bigint | PK identity |
| device_id | integer | NOT NULL FK `devices.id` ON DELETE CASCADE |
| state | text | NOT NULL CHECK IN (`open`,`growing`,`notified`,`partially_recovered`,`recovered`,`released`) |
| close_reason | text | NULL CHECK IN (`recovered`,`below_threshold`,`maintenance`,`no_members`,`grouping_off`). Set exactly when `state` ∈ {`recovered`,`released`}. |
| kind | text | NULL CHECK IN (`probably_down`,`multiple_problems`). The wording of the **last incident message** sent (NULL before the first). |
| accepting | boolean | NOT NULL DEFAULT true — new failures of the device join this incident (§ Terms). Set false, never back to true, when: a partial recovery is sent, the incident closes, or a join is refused by the age limit (G1). |
| min_sensors | integer | NOT NULL — N at opening |
| window_s | integer | NOT NULL — W at opening |
| join_max_age_s | integer | NOT NULL — A × 3600 at opening (0 = no limit) |
| opened_at | timestamptz | NOT NULL — the incident's start (the first row's `T_due`); the age limit counts from here |
| decide_at | timestamptz | NULL — window end; set while `open` / `growing` |
| notified_at | timestamptz | NULL — when the grouped message was planned |
| problem_since | timestamptz | NOT NULL — the earliest `problem_since` of its members |
| immediate_rule_ids | integer[] | NOT NULL DEFAULT '{}' — rules (mode `immediate`) whose first alert of this incident was already sent individually |
| notified_channel_ids | integer[] | NOT NULL DEFAULT '{}' — channels that received at least one incident problem / summary message |
| escalated_channel_ids | integer[] | NOT NULL DEFAULT '{}' — channels that received an incident escalation |
| update_due_at | timestamptz | NULL — when the "no longer answers at all" update is evaluated (G6) |
| update_sent_at | timestamptz | NULL — when it was sent; set ⇒ never again for this incident |
| reminders_sent | integer | NOT NULL DEFAULT 0 |
| messages_sent | integer | NOT NULL DEFAULT 0 — sequence of incident sends (de-duplication key) |
| recovery_check_at | timestamptz | NULL — when the recovery evaluation runs next |
| partial_since | timestamptz | NULL — first time a partial-recovery trigger held |
| partial_sent_at | timestamptz | NULL |
| closed_at | timestamptz | NULL |
| ack_at | timestamptz | NULL — incident acknowledgement |
| ack_user_id | integer | NULL FK `users.id` ON DELETE SET NULL |
| ack_by | varchar(64) | NULL — username snapshot |
| ack_comment | text | NOT NULL DEFAULT '' (≤ 1000) |
| sending_since | timestamptz | NULL — in-flight marker of the pass sending an incident message (as `alert_state.sending_since`) |
| sending_stage | text | NULL — the stage in flight (`incident_problem`, `incident_summary`, `incident_update`, `incident_partial_recovery`, `incident_recovery`; escalations and reminders are in flight on their rows) |
| created_at, updated_at | timestamptz | |

Indexes: **unique** `ux_device_incidents_accepting (device_id) WHERE accepting` (at most one incident per device
takes new members), `(state, opened_at DESC)`, `(opened_at DESC)`, `(device_id, opened_at DESC)`, partial
`(decide_at) WHERE decide_at IS NOT NULL`, partial `(recovery_check_at) WHERE recovery_check_at IS NOT NULL`,
partial `(update_due_at) WHERE update_due_at IS NOT NULL`.

A device can therefore have one accepting incident **and** older active incidents that no longer accept (partially
recovered, or older than A); each runs to its own end.

## [grouping] `device_incident_members`

| Column | Type | Constraints / meaning |
|---|---|---|
| incident_id | bigint | FK `device_incidents.id` ON DELETE CASCADE |
| sensor_id | integer | NOT NULL, **no FK** (history survives a sensor delete) |
| sensor_name | varchar(128) | NOT NULL — snapshot |
| sensor_type | text | NOT NULL — snapshot |
| role | text | NOT NULL CHECK IN (`held`,`immediate`,`grouped`,`joined`,`released`,`left`) |
| joined_at | timestamptz | NOT NULL |
| event_id | bigint | NULL — the `status_change` event of its current problem |
| status | text | NOT NULL CHECK IN (`down`,`warning`) — its problem status when last seen in a problem |
| problem_since | timestamptz | NOT NULL |
| incident_channel_ids | integer[] | NOT NULL DEFAULT '{}' — channels whose incident problem / summary message named it, or that covered it when it joined |
| recovery_channel_ids | integer[] | NOT NULL DEFAULT '{}' — the subset whose routing rule has `up` in `on_statuses` (recipients of incident recoveries) |
| recovered_at | timestamptz | NULL — when it was found recovered (its `up` time) |
| recovery_event_id | bigint | NULL |
| handed_over_to | bigint | NULL (no FK) — the newer incident its re-failure went to after this one stopped accepting (G1); it then counts as recovered here at `recovered_at` |
| acked_via_incident | boolean | NOT NULL DEFAULT false — its sensor acknowledgement was set by the incident acknowledge |
| | | PK `(incident_id, sensor_id)`; index `(sensor_id)` |

Roles: `held` (waiting for the decision), `immediate` (its first alert was sent at once, mode `immediate`),
`grouped` (named in the grouped message), `joined` (joined after the grouped message), `released` (the incident was
released; it got its individual alert), `left` (left before the decision: recovered, acknowledged, deleted, became
not active / unreachable / suspended). Only `immediate`, `grouped` and `joined` members are listed in incident
messages.

Retention: closed incidents (`closed_at` older than `event_retention_days`) are deleted by the retention job with
their members.

## [grouping] Events

`events.kind` gains **`alert_grouped`** and **`notification_held`**; `events` gains three nullable columns (no FK):

| Column | Type | Set on |
|---|---|---|
| `incident_id` | bigint NULL | `alert_grouped`; `notification_held` with reason `grouping_window`; the `notification_sent` / `notification` (send failure) rows of incident messages; the `acknowledge` rows written by an incident acknowledge |
| `hold_reason` | text NULL CHECK IN (`rule_delay`,`dependency`,`grouping_window`,`maintenance`,`flapping`) | `notification_held` only |
| `hold_until` | timestamptz NULL | `notification_held`: the end of the hold when known at write time (see below) |
| `cause_event_id` | bigint NULL | `notification_held` and `alert_grouped`: the sensor's `status_change` event whose notification is held / absorbed (index `ix_events_cause (cause_event_id) WHERE cause_event_id IS NOT NULL`) |

- **`alert_grouped`**: one row per sensor each time a sensor's problem is absorbed into an incident **without a
  separate message** (at the grouped decision for `held` members, at a silent join). Sensor / device / group columns
  and names set, `old_status` NULL, `new_status` = the sensor's status, `severity` = the sensor's current severity
  (NULL while `alert_severity` is OFF), message (en) `Grouped into device incident #12: no separate notification
  (rule "All down")` (several rules: `(rules "A", "B")`).
- **`notification_held`**: § Pending notification visibility.
- Incident messages write **one** `notification_sent` event per send stage: `device_id`, `group_id`, `device_name`
  set, `sensor_id` / `sensor_name` NULL, `new_status` = the payload's `new_status`, message (en)
  `Sent DEVICE PROBABLY DOWN (incident #12, 3 sensors) to Ops mail, Ops TG` (labels: `DEVICE PROBABLY DOWN`,
  `MULTIPLE PROBLEMS`, `SUMMARY`, `UPDATE`, `ESCALATION`, `REMINDER`, `PARTIALLY RECOVERED`, `DEVICE RECOVERED`).
- Every sensor `status_change` is still written and shown exactly as before (grouping affects notifications only).
- **1.7.0 event noise (merge rule).** `alert_grouped` and incident `notification_sent` rows are never hidden
  (`noise` NULL). A `notification_held` row is written with the `noise` of its `cause_event_id` row at write time,
  and whenever `event_noise` changes the `noise` of a `status_change` row (shown / `debounced` / `flapping`) it
  applies the same value to the `notification_held` rows with that `cause_event_id` (one indexed UPDATE). So a blip
  that the 1.7.0 debounce hides does not reappear as a visible "notification held" line, and the log stays
  consistent. (1.7.0 is part of 1.8.0, so the `noise` column always exists.)

## [grouping] Pending notification visibility

Shows **that** a problem notification is being held, **why** and **until when**, next to the sensor and in the
event log. Pure bookkeeping: no rule below changes when or whether a notification is sent. It works for every
device, whether or not grouping is effective.

### Hold reasons

| `hold_reason` | Set when (engine step) | `hold_until` |
|---|---|---|
| `rule_delay` | `apply_event` creates a problem row (or changes the problem of a row not yet notified) with `T_due > t` because of the rule's `delay_s` | `due_at` (exact) |
| `dependency` | the same, when the dependency hold raised `due_at` above `t + delay_s` (`min_due` applied) | `due_at` (exact: the parent's re-check) |
| `grouping_window` | G1.2 holds the row for the incident's decision (W > 0 only) | `I.decide_at` (exact) |
| `maintenance` | step 1 finds the device in maintenance at `T_due` (`maintenance_suppressed = true`) | NULL; read time: the end of the covering maintenance occurrence (`MaintenanceTracker.window_for`) |
| `flapping` | step 1 finds the port flap-suppressed at `T_due` (`flap_suppressed = true`, feature `flapping`, 2b-3) | NULL; read time: the earliest possible end = the port's last transition + `flap_quiet_min` (moves later while it keeps flapping); NULL when the tracker has no entry |

"Flapping" here is the 2b-3 **port** flap suppression — the only flapping that holds a notification. The 1.7.0
sensor-flapping collapse only hides event-log rows; the alert engine is fed every change at once, so it never holds
a notification and is not a hold reason.

`hold_reason`, `hold_since`, `hold_until` are cleared (NULL) when the problem notification is sent (any channel
attempted), when the row is deleted or suspended, when it is acknowledged (`acknowledged()` / incident
acknowledge), when it is absorbed silently into a notified incident (G1.3), and for a row whose rule no longer
matches. A row moving from one hold to the next (delay → window, window → maintenance at the decision, maintenance
end → window) gets the new reason, `hold_since = now`. Only rows with `primary_sent_at IS NULL` or with a pending
re-notification of a changed problem status carry a hold; escalations and reminders never do.

### Read model (API `PendingNotification`)

A sensor has a **pending notification** when at least one of its rows is in a problem, not acknowledged, and has
`hold_reason` set. Per such row the API computes:
- `until` = `hold_until`, or the read-time value for `maintenance` / `flapping`; `until_exact` = reason ∈
  {`rule_delay`, `dependency`, `grouping_window`} (maintenance windows are exact too when the occurrence has an end:
  `until_exact = true` then);
- `next` — what follows the hold, evaluated now (an estimate; another hold may still start, e.g. a maintenance
  window): `join_incident` when D has an accepting **notified** incident and every channel of the row's rule is in
  its `notified_channel_ids` (no separate message will be sent); else `grouping_window` when the reason is not
  `grouping_window`, grouping is effective for D, the row's mode is `wait` (or `immediate` with the rule already in
  the accepting incident's `immediate_rule_ids`) and W > 0; else `send`;
- `expected_send_at`: `null` for `join_incident` or when `until` is null; `until` for `send`; for
  `grouping_window`: the accepting collecting incident's `decide_at` when it is later than `until`, else
  `until + W`.

The sensor's summary is the row with the earliest `expected_send_at` (nulls last, then earliest `until`); the rules
sharing that reason and `until` are listed with it. The sensor detail lists every held row (one per rule).

### `notification_held` events

Written when `alert_hold_events_enabled` is true, in the same transaction as the hold, **one row per sensor and
hold start** (rows of several rules entering the same reason in the same step are merged and their rules listed;
a reason already announced for the sensor's current problem is not repeated, e.g. a down → warning change inside
the delay). Not written for a hold of 0 s (delay 0, W = 0), nor for event sensors' rows whose rules have no delay.
Columns: sensor / device / group and names, `old_status` NULL, `new_status` = the sensor's problem status,
`severity` as `alert_grouped`, `hold_reason`, `hold_until` (exact reasons; maintenance: the occurrence end;
flapping: NULL), `incident_id` (window), `cause_event_id`. Message (always English, like every event message; the
UI renders its own translated line from `hold_reason`, `hold_until`, `incident_id`):

| Reason | Message (en) |
|---|---|
| `rule_delay` | `Notification held: rule delay of 60 s (rule "All down"), due 12:01:00` |
| `dependency` | `Notification held: waiting for parent device "core-sw" to be re-checked, due 12:00:25` |
| `grouping_window` | `Notification held: collecting other failing sensors of this device for 30 s (device incident #12), due 12:00:30` |
| `maintenance` | `Notification held: device in maintenance ("Night works"), until 06:00` (no end known: `until the window ends`) |
| `flapping` | `Notification held: port is flapping; sent when it stops (2b-3 flap suppression)` |

Times in the message are `settings.timezone` (`format_local`, `HH:MM:SS`; maintenance `HH:MM`, with the date when
not today). The outcome of a hold is visible in the existing rows: `notification_sent` (sent), `alert_grouped`
(absorbed), `acknowledge`, or the recovering `status_change` (the problem ended within the hold: nothing sent, as
today).

## [grouping] State machine

```
                    first sendable row of D due (grouping effective, no accepting incident)
                                      │
                                      ▼
   member leaves ┌──────────┐ count ≥ N ┌──────────┐
   (count < N)   │   open   │──────────►│ growing  │
        ┌───────►│(collect) │◄──────────│(collect) │
        │        └────┬─────┘ count < N └────┬─────┘
        │             │ decide_at,           │ decide_at, count ≥ N
        │             │ count < N            ▼
        │             │ / maintenance   ┌──────────┐  sensors join silently while accepting
        │             │ / grouping off  │ notified │◄─┐ (age < A); at most one update
        │             ▼ / no members    └────┬─────┘──┘ "no longer answers at all" (G6)
        │        ┌──────────┐                │ partial recovery sent (accepting := false)
        │        │ released │                ▼
        │        │ (closed) │          ┌─────────────────────┐ members re-failing within A
        │        └──────────┘          │ partially_recovered │ stay silently (no new sensors)
        │                              └────────┬────────────┘
        │                     all members done  │  (also directly from notified)
        │                                       ▼
        │                                ┌───────────┐
        └────────────────────────────────│ recovered │ (closed; final message)
                                         └───────────┘
```

`open` / `growing`: collecting (no incident message yet). `growing` = at least N members are counted before the
window ends; it falls back to `open` when members leave. Both end at `decide_at`. `accepting` is orthogonal: true
from opening until the partial recovery, the close, or the first join refused by the age limit.

## [grouping] Engine rules

Everything below runs inside the existing alert loop ([2b-1] § Alert loop): same lock, same claim / send outside
the lock / apply results structure, same `rt.clock`, same in-flight markers, same "maintenance must be known first"
rule (while the tracker is not initialized, no incident decision, update, recovery evaluation, escalation or
reminder runs; those stay due). The loop's wake-up query adds `min(device_incidents.decide_at)`,
`min(device_incidents.update_due_at)` and `min(device_incidents.recovery_check_at)`. A pass first plans the due
rows (in today's order, grouped by device), then the due incidents, so a row that becomes due exactly at
`decide_at` is in the decision. For a device whose grouping is not effective none of G1–G6 runs (guard at the top
of the incident hook); the `hold_*` bookkeeping runs for every device.

### `apply_event` additions (the 2b-1 `status_change` table is otherwise unchanged)

- **New problem** upsert: also `incident_hold = false` (`incident_id` is kept; G1 sets it again) and the hold
  columns: `dependency` when `min_due` raised the due time, else `rule_delay` when `delay_s > 0`, else NULL;
  `hold_since = t`, `hold_until = due_at`; `notification_held` event per § Pending notification visibility.
- **Change within the problem** (down ↔ warning) of a **held** row (`incident_hold`): `status`, `event_id`,
  `severity` updated as today, but `due_at` stays NULL, `incident_hold` true and the hold columns unchanged (the
  decision sends it); the member's `status` / `event_id` are refreshed at the decision.
- The same change of a row of a **notified** incident: as today (`due_at = t + delay_s`, hold `rule_delay` when
  `delay_s > 0`); when due it goes through G1.3, i.e. silently on the incident channels.
- `up` / `unreachable` / `paused` / `unknown` of a held row: as today — a held row was never notified, so it is
  deleted and the member simply stops counting.
- Any status change of a member of a `notified` / `partially_recovered` incident also sets `recovery_check_at`
  (G5).
- A `down` of D's reachability sensor, or a `down` after which every enabled, non-paused sensor of D is `down`,
  while D has an accepting `notified` incident I with `kind = multiple_problems` and `update_sent_at IS NULL` (or
  the reachability sensor is already a member of a `notified` I): `I.update_due_at = coalesce(I.update_due_at,
  T_ping + I.window_s)` where `T_ping` = that sensor's `T_due` (event time + the largest `delay_s` of its matching
  rules, raised to the dependency hold; the event time when no rule matches it) (G6).

### G1 — a sendable row r of device D becomes due (replaces the send of step 1 when grouping is effective)

Let I = the incident of D that already has X as a member and is not closed (a member re-failing), if any; else D's
accepting incident.

0. **Age limit.** If r is a **new failure** for I (X is not a member of I, or X is a member with `recovered_at`
   set — a member whose problem simply continues, e.g. down → warning, is never a new failure), I is `notified` /
   `partially_recovered`, `I.join_max_age_s > 0` and `now >= I.opened_at + join_max_age_s` → I does not take r: `I.accepting = false` (if it still was); when X is a member of I,
   `handed_over_to` is set once the new incident exists; continue with I := none (step 1 opens a new incident with
   its own message). A collecting incident is never older than W, so the limit never applies to it.
1. **No such I** (and grouping effective for D) → open I: `state = open`, `accepting = true`, `opened_at = now`,
   `decide_at = now + W`, `min_sensors = N`, `window_s = W`, `join_max_age_s = A × 3600`, `problem_since =
   r.problem_since`. Continue with 2. (Grouping not effective → today's step 1, nothing else.)
   **W = 0:** the incident is opened only when at least N sendable rows of D (distinct sensors) are due in this
   pass; then `decide_at = now` and G2 decides in the same pass. Otherwise each row takes today's step 1 at once —
   no incident row, no hold, no delay. With W = 0 a device is therefore grouped only when N of its sensors become
   due at the same moment; joins into an already notified incident stay silent as for any W.
2. **I collecting** (`open` / `growing`): r gets `incident_id = I`; member X added (`role held`) or refreshed
   (`event_id`, `status`, `problem_since`).
   - mode `immediate` and r's rule ∉ `I.immediate_rule_ids` → r is **sent at once** as today (stage `problem`,
     today's payload, today's results); rule added to `immediate_rule_ids`; member role `immediate`.
   - otherwise → **held**: `incident_hold = true`, `due_at = NULL`, `next_reminder_at` untouched (NULL),
     `hold_reason = grouping_window`, `hold_since = now`, `hold_until = I.decide_at` (+ `notification_held` event),
     and `escalation_due_at = greatest(escalation_due_at, I.decide_at)` (an escalation never precedes the problem
     message).
   - then `count` (below) ≥ N → `growing`, else `open`.
3. **I `notified`** (or the member's own `partially_recovered` incident) → **join**: r gets `incident_id = I`;
   member X added with role `joined` (or, for an existing member, `recovered_at = NULL`, `handed_over_to = NULL`
   and its problem fields refreshed). `covered = rule channels ∩ I.notified_channel_ids`:
   - covered channels get **nothing**; they are added to r's `notified_channel_ids`, to X's
     `incident_channel_ids` (and `recovery_channel_ids` when r's rule has `up`), `primary_sent_at = now` when
     `covered` is non-empty, `next_reminder_at = now + repeat_every_s` when set; hold columns cleared;
   - the other rule channels (never told about this incident) get X's **individual** problem alert (stage
     `problem`, today's payload) — unless the incident is acknowledged, in which case nothing is sent for X and its
     escalation / reminder timers are cleared (covered by the incident acknowledgement);
   - one `alert_grouped` event for X (first absorption of X into I only; a re-failing member writes another).
   - I stays in its state; `problem_since` of I is unchanged.

**Count** of a collecting incident = the number of distinct sensors with at least one row of I that is held
(`incident_hold`) or was sent immediately and is still in a problem — re-validated at use (still active, not
acknowledged, not flap-suppressed).

### G2 — decision (`decide_at <= now`, state `open` / `growing`)

1. Device in maintenance → every held row: `incident_hold = false`, `incident_id = NULL`,
   `maintenance_suppressed = true`, `hold_reason = maintenance` (exactly step 1's maintenance branch); rows sent
   immediately are detached (`incident_id = NULL`) and continue individually; I → `released` (`maintenance`),
   `accepting = false`.
2. Grouping no longer effective for D (resolved off, too few sensors) → **release** (below, reason
   `grouping_off`).
3. Re-validate each held row like step 1 does today: not active → `incident_hold = false` (deleted when nothing
   was notified); acknowledged → `incident_hold = false`; port flap-suppressed → `incident_hold = false,
   flap_suppressed = true, hold_reason = flapping`. Members without a valid row → role `left`.
4. `count = 0` → `released` (`no_members`).
5. `count < I.min_sensors` → **release** (`below_threshold`): in **this** pass every valid held row is planned as
   its normal individual problem send (stage `problem`, today's payload incl. `after_maintenance` /
   `after_flapping`), `incident_hold = false`, `incident_id = NULL`; rows sent immediately are detached; members →
   `released`; I → `released`, `accepting = false`. These rows do not go through G1 again.
6. `count >= I.min_sensors` → **grouped**: I → `notified`, `notified_at = now`, `decide_at = NULL`. For each channel
   c routed from at least one valid row (held or immediate) — rule channels of enabled channels only:
   - `members(c)` = the counted members routed to c;
   - stage = **`incident_summary`** when c received an immediate alert of this incident (an immediate row routed
     to c), else **`incident_problem`**;
   - a summary is sent only when `members(c)` contains at least one member that c has **not** received yet;
     otherwise c gets nothing more (its only member(s) were already announced individually and stay individual);
   - one message per channel (a sensor matched by several rules sending to c is listed once).
   Held rows: `incident_hold = false`, hold columns cleared, in flight with the incident. Results (per channel
   success, as today): each row routed to an ok channel adds it to `notified_channel_ids`, `primary_sent_at = now`
   (first success), `next_reminder_at = now + repeat_every_s`; member X: ok channels → `incident_channel_ids` (and
   `recovery_channel_ids` when the routing rule has `up`), role `grouped` (immediate members keep `immediate`); I:
   ok channels → `notified_channel_ids`; `alert_grouped` event per `held` member that is now `grouped`; one
   `notification_sent` event (failures: one `notification` event per failed channel with `incident_id`). Channels
   that failed are not retried (as today); a held row with no successful channel at all keeps
   `primary_sent_at = NULL` (it then behaves as a never-notified problem, as today).
7. `kind` is computed for the message (§ Wording) and stored on I. If the stored kind is `multiple_problems` and an
   update trigger already happened inside the window, nothing extra: the grouped message itself carries the current
   kind (G6 only covers changes after the grouped message).

### G3 — escalation of member rows (row's `escalation_due_at <= now`, I `notified` / `partially_recovered`, the row has at least one incident channel)

Rows of I whose problem was announced only individually (no incident channel) escalate individually as today.
For an escalation-due member row r (still active, not acknowledged, not suppressed — else today's handling):

- `E = r.escalation_channel_ids − I.escalated_channel_ids`. E empty → r's escalation is **consumed** silently
  (`escalation_due_at = NULL`, `escalated_at = now`).
- Otherwise one **`incident_escalation`** per channel e ∈ E, listing every active, unacknowledged,
  not-suppressed member routed to e by escalation; **all** those members' rows with e in their escalation channels
  are consumed (`escalated_at = now`, `escalation_due_at = NULL`) — the earliest member escalation escalates the
  incident. Ok channels → `I.escalated_channel_ids` and the rows' `notified_channel_ids`.
  [implementation] Another member's row is consumed only when every channel in its `escalation_channel_ids` is
  escalated now or before; a row that also escalates to a channel not escalated yet keeps its timer and later
  escalates the incident to the remaining channels only (otherwise its other escalation channel would never be told).
- Device in maintenance / port flap-suppressed: today's flags (`maintenance_suppressed` / `flap_suppressed`),
  re-armed as today when the window / flapping ends.

### G4 — reminders of member rows (row's `next_reminder_at <= now`, I `notified` / `partially_recovered`)

Rule channels of r that are incident channels of X → **`incident_reminder`** to each such channel c, listing every
active, unacknowledged, not-suppressed member routed to c; then every member row routed to c gets
`next_reminder_at = now + its rule's repeat_every_s` (aligned) and `reminders_sent + 1`; `I.reminders_sent + 1`.
A channel therefore receives incident reminders at the **shortest** `repeat_every_s` among the rules routing members
to it. r's other rule channels get today's individual reminder. Maintenance / flapping / acknowledgement: as today
(skipped, timer re-armed; NULL when acknowledged / not active).

### G5 — recovery

Rows recover exactly as today in `apply_event` (`up`: delete when nothing was notified or the rule has no `up`;
else `status = up`, `due_at = t + delay_s`). In addition, an `up` (or `unreachable` / `paused` / `unknown`) event of
a sensor that is a member of a `notified` / `partially_recovered` incident sets
`I.recovery_check_at = least(I.recovery_check_at, t + max(delay_s of its rules with up, 0))`.

**Recovery due row** r (status up, `due_at <= now`, `incident_id = I`): sensor still up → individual stage
`recovery` only to `r.notified_channel_ids − X.incident_channel_ids` (nothing when empty), then the row is deleted
as today; sensor not up → as today.

**Member state at evaluation** (computed from the current DB, never cached):
- *handed over*: `handed_over_to` set (its new failure belongs to a newer incident) → counts as *recovered* here
  with its `recovered_at`;
- *failing*: sensor status ∈ {down, warning} and at least one of its rows still belongs to I and is active;
- *suspended*: sensor status ∈ {unreachable, paused, unknown} and it still has a (suspended) row of I;
- *recovering*: sensor status `up` since less than the largest `delay_s` of its rules with `up`;
- *recovered*: sensor status `up` for at least that delay (`recovered_at` = its `last_status_change_at`,
  `recovery_event_id` = that `up` event);
- *dropped*: none of the above (no row left: rule deleted / disabled, sensor deleted) — ignored from now on.

**Evaluation** at `recovery_check_at <= now` (members with role `immediate` / `grouped` / `joined`):
1. No member failing, suspended or recovering → **final**: one **`incident_recovery`** ("all recovered") per channel
   c in the union of the members' `recovery_channel_ids`, listing the members whose `recovery_channel_ids` contain
   c; I → `recovered` (`recovered`), `accepting = false`, `closed_at = now`, `recovery_check_at = NULL`,
   `update_due_at = NULL`. No recipient → closed without a message. Every member dropped and nothing recovered →
   closed `no_members` silently.
2. Else, if `partial_sent_at IS NULL`, at least one member is recovered and **a member is recovering** (up, but
   still inside its recovery delay) → no partial decision yet: `recovery_check_at` = the earliest end of a
   recovering member's delay. Until its delay is over it is not known whether that member recovers (then, if
   nothing else fails, only the final message is sent) or fails again; a partial-recovery message is never sent
   while a member is recovering. (Clarification of 1.8.0: with a recovery `delay_s > 0` and members going up
   seconds apart, the earlier rule sent "partially recovered" just before "device recovered".)
3. Else, if `partial_sent_at IS NULL` and a **partial trigger** holds and at least one member is recovered:
   - trigger A (*reachable again*): `I.kind = probably_down` and the reachability sensor is now `up`;
   - trigger B (*below threshold*): failing + suspended members < `I.min_sensors` (no member is recovering here);
   - `partial_since = coalesce(partial_since, now)`; `partial_due = min(latest effective recovery + W,
     partial_since + 10 × W)` where a member's **effective recovery** is its up time + its recovery delay (the
     largest `delay_s` of its rules with `up`), i.e. the moment its recovery became due — not its up time
     (`recovered_at`, which messages show); a sliding settle window capped at 10 W; with W = 0 the partial is due
     at once;
   - `now >= partial_due` → one **`incident_partial_recovery`** ("partially recovered, still failing: …") per
     channel c in the union of `recovery_channel_ids` of the listed members, listing recovered members and still
     failing / suspended ones; `partial_sent_at = now`, state `partially_recovered`, `accepting = false`,
     `update_due_at = NULL`; else `recovery_check_at = partial_due`.
   - One snapshot: in the payload of the recovery stages a listed member is *still failing* exactly when its
     `recovered_at` is null (the evaluation sets it for the recovered ones); `failing_count`, `recovered_count`,
     `new_status`, `message`, the texts and the `notification_sent` event message are all computed from that.
4. Else → `recovery_check_at` = the earliest end of a recovering member's delay, or NULL.

**At most one partial-recovery message per incident.** After it, members recovering are silent on the incident
channels — **no per-sensor recovery messages** there — until the final "all recovered" message (reminders, when
configured, keep naming what still fails). A member that re-fails within A is a failing member again (G1.3,
silent); after A it is handed over to a new incident (G1.0). A channel that only ever received a member's
*individual* alerts (never an incident message naming it) still gets that member's individual recovery (row rule
above): it was told about the problem individually and must hear that it ended. Recoveries are sent even while the
device is in maintenance (as today).

### G6 — the "no longer answers at all" update (`update_due_at <= now`)

At most **one** `incident_update` per incident, for the change *multiple problems → probably down* after the grouped
message. Evaluated at `I.update_due_at` (set by `apply_event`, above: the reachability sensor's own `T_due` + W, so
the update respects its rule delay and the dependency hold and collects the sensors failing with it):
- `update_due_at = NULL` first; then send only if: I is `notified` (no partial sent), `update_sent_at IS NULL`, the
  current wording (§ Wording) is `probably_down`, I is not acknowledged, the device is not in maintenance, and at
  least one channel qualifies. Otherwise nothing is sent and the update is **not used up** (a later trigger can
  still send it once).
- Recipients: each enabled channel in `I.notified_channel_ids` with at least one failing member routed to it; the
  list = those members (including sensors that joined silently, among them usually the ping sensor) plus "also in a
  problem" as in every incident message.
- Results: `update_sent_at = now` on the first planned send (even if every channel fails — at-least-once applies
  through the in-flight marker, not retries), `kind = probably_down`; one `notification_sent` (or failure
  `notification`) event with `incident_id`. Escalations, reminders, partial and final messages afterwards use the
  wording of the moment as always.
- No other kind change ever sends a message (probably down → multiple problems, warning ↔ down): those are shown in
  the incident and in the next escalation / reminder / recovery message.

### Acknowledge

- **Incident acknowledge** (UI, chat link, Telegram button with an incident token): for every member in a problem
  (`down` / `warning`) that is not acknowledged, the 2b-1 sensor acknowledgement (sensor ack columns, `acknowledge`
  event with `incident_id`, `sensor.ack`, `AlertEngine.acknowledged(sensor)`), `acked_via_incident = true`; the
  incident's `ack_*` columns set. Allowed while the incident is `open`, `growing`, `notified` or
  `partially_recovered` and at least one member is in a problem (`409 not_acknowledgeable` otherwise).
  It acknowledges **the incident**: no further incident or individual problem / update / escalation / reminder
  message for any member, also for sensors joining later (G1.3: they join silently, their timers are cleared; their
  own sensor ack columns stay empty — the UI shows "covered by the incident acknowledgement"). Recoveries (partial
  and final) are still sent. Held rows lose their hold (no pending notification).
- **Incident unacknowledge**: clears the incident's `ack_*`; for members with `acked_via_incident` whose sensor is
  still acknowledged, the 2b-1 unacknowledge (event, `sensor.ack`, `AlertEngine.unacknowledged`, which re-arms what
  the acknowledgement prevented; a re-armed problem goes through G1 again).
- **Sensor acknowledge** of one member: as today; that member is left out of the incident's escalations and
  reminders; a held member that is acknowledged leaves the hold (`incident_hold = false`, role `left`, hold columns
  cleared) and does not count. Auto-clear on a status change is unchanged.

### Maintenance, flapping, dependencies

- Only sendable rows join: a row suppressed by maintenance or port flapping never becomes a member. Leaving
  maintenance / flapping re-arms it as today (`due_at = now`, marker `maintenance_suppressed` /
  `flap_suppressed`) and it then goes through G1: it opens / joins a collecting incident (the grouped message has
  `after_maintenance` / `after_flapping` true when any listed member carries the marker) or joins a notified one
  silently.
- Maintenance at the decision → released, rows suppressed (G2.1). In maintenance after the grouped message: no
  update, escalation or reminder (G3 / G4 / G6), recoveries still sent.
- Dependencies: a child's DOWN is held by `parent_hold_until` **before** it is due, so the hold happens before G1
  (hold reason `dependency`). A sensor that becomes `unreachable` (cascade) deletes its never-notified rows (a held
  member leaves) or suspends notified ones (a suspended member keeps the incident open until it recovers).
  `unreachable` sensors never alert, so a device whose parent is down never opens an incident.

### Restart and at-least-once

All state is in `alert_state`, `device_incidents` and `device_incident_members`; there is no in-memory timer.
`recover_inflight` (startup) handles incidents **before** rows:
- `sending_stage` ∈ {`incident_problem`, `incident_summary`} with the results not applied
  (`notified_channel_ids` unchanged since the claim) → I back to `growing` (`open` if the count is below N),
  `decide_at = now`, `notified_at = NULL`; its rows with `primary_sent_at IS NULL`, still in a problem and not sent
  immediately → `incident_hold = true`, `due_at = NULL`, `sending_since = NULL`, `hold_reason = grouping_window`.
  The decision runs again and the grouped message is sent again (at-least-once, never degraded into individual
  messages).
- `sending_stage = incident_update` with `update_sent_at` equal to the marker time → `update_sent_at = NULL`,
  `update_due_at = now`.
- `sending_stage` ∈ {`incident_partial_recovery`, `incident_recovery`} → `recovery_check_at = now`
  (`partial_sent_at` reset when it equals the marker time; a closed incident is reopened to its previous state).
- Escalations / reminders are in flight on their rows and are re-armed by today's rules.
- `sending_since = NULL`, `sending_stage = NULL`.
A restart mid-window therefore decides at the persisted `decide_at` (or at once when it passed while the process
was down). De-duplication within a process: key `("incident", incident_id, stage, messages_sent, channel_id)`. A
failed channel send writes a `notification` event and is not retried — exactly today's guarantee.

### [grouping] Turning grouping off (setting or override)

Setting `alert_grouping_enabled` to false (devices without an `on` override), setting a device's (or an ancestor
group's) override to `off`, moving a device under such a group, or a device dropping below N sensors: incidents
that are **collecting** for an affected device are released at once (G2 step 5 with reason `grouping_off`: held rows
are sent individually in the next pass). Incidents already **notified** run to their end (their members'
escalations, reminders, update and recoveries stay incident messages; no new member joins — `accepting = false`; no
new incident opens), so no message is lost or duplicated. Changing N, W or A never touches an existing incident
(they are snapshotted). Turning grouping on never touches rows already notified individually.

## [grouping] Wording (`kind`)

Computed when an incident message is built, from the current DB:
- **`probably_down`** when D's reachability sensor has status `down`, **or** every enabled, non-paused sensor of D
  has status `down` (at least two sensors);
- otherwise **`multiple_problems`**.
The reachability sensor need not be a member (it may have no matching rule) — its status is a fact about the
device. Warning statuses never make a device "probably down".

## [grouping] Timing rules

- An incident opens at the first sendable row's `T_due` (the pass time); **the window W starts there, after the
  rule delay** (owner decision Q1): it never shortens a rule's `delay_s` (a blip shorter than the delay is never a
  member). The window is fixed (members joining do not extend it).
- **WAIT** (default): every problem message of the incident's first window is sent at `decide_at = T_due(first) +
  W` — grouped, or individually when fewer than N members were counted. **Cost, stated explicitly:** on a device
  where grouping is effective, *every* first problem message — also that of a single failing sensor, because during
  the window it is not yet known whether others will join — is sent **W later than in 1.7.0** (default 30 s: first
  message at `delay_s + 30 s` after the failure). Devices with fewer than N enabled sensors, devices / groups set to
  `off`, rules in IMMEDIATE mode and W = 0 do not pay it.
- **IMMEDIATE**: the first due row **per rule** is sent at its `T_due` (today's message); the others wait for the
  decision (summary, or individual when fewer than N).
- **W = 0**: no wait at all; grouping only when N sensors are due in the same pass (G1.1).
- After the grouped message: joining rows send nothing (covered channels) at their `T_due` — for A (24 h) after
  `opened_at`; later failures open a new incident with its own message.
- Update (G6): the reachability sensor's `T_due` + W.
- Escalation of the incident to channel e: the earliest `escalation_due_at` of its member rows routed to e (=
  `problem_since + escalation_after_s`, as today; never before `decide_at`). Reminders: the earliest
  `next_reminder_at` per channel.
- Recovery: final at the last member's `up` + its rule's recovery `delay_s`; partial at
  `min(latest recovery + W, first trigger + 10 W)`, where a recovery counts from its up + recovery `delay_s`, and
  never while a member is still inside its recovery delay (G5 step 2).
- What the UI tells the user (rule form, settings card, override control): "Wait: the first message about a device
  is sent W seconds after this rule's delay (delay_s + W), also when only one sensor fails, so that other failing
  sensors are included. Immediate: the first alert is sent after the delay as before; sensors failing within the
  next W seconds follow in one summary. A window of 0 sends at once but groups only sensors that fail at the same
  moment."

### Worked timelines

Device *core-sw* with sensors Ping, CPU, Port1, Port2, HTTP; N = 3, W = 30 s, A = 24 h; rule R1 = global,
`on_statuses` `[down, up]`, `delay_s` 0, channels Mail + TG, mode per the timeline. Times are `T_due`.

**T1 — WAIT, device down and back**

| Time | Happens | Sent |
|---|---|---|
| 12:00:00 | Ping down → I#12 `open`, `decide_at` 12:00:30, Ping held (`notification_held`, window) | — |
| 12:00:08 | Port1 down → held (2) | — |
| 12:00:15 | HTTP down → held (3) → `growing` | — |
| 12:00:30 | decision: 3 ≥ 3 → `notified`; `alert_grouped` × 3 | Mail, TG: `incident_problem` *DEVICE PROBABLY DOWN: core-sw (3 sensors)* |
| 12:00:50 | Port2 down → joins silently (`alert_grouped`) | — |
| 12:05:00 | Ping up → evaluation: trigger A (reachable again), `partial_due` 12:05:30 | — |
| 12:05:10 / :20 | Port1 / HTTP up → `partial_due` slides to 12:05:40 / 12:05:50 | — |
| 12:05:40 | Port2 up → nothing failing → final | Mail, TG: `incident_recovery` *DEVICE RECOVERED: core-sw (4 sensors)* |

Two messages per channel instead of eight.

**T2 — WAIT, partial recovery**: as T1, but HTTP stays down. 12:05:40 Port2 up (last recovery) → `partial_due`
12:06:10 → Mail, TG: `incident_partial_recovery` *PARTIALLY RECOVERED: core-sw (1 of 4 sensors still failing)*.
12:20 Port1 fails and recovers again: silent (member, within A). 13:00:00 HTTP up → `incident_recovery`. Three
messages; no per-sensor recovery message after the partial.

**T3 — WAIT, below threshold**: 12:00:00 Ping down (I#13 opens), 12:00:20 Port1 down; 12:00:30 decision 2 < 3 →
released: Ping and Port1 each get today's DOWN message at 12:00:30. 12:01:10 Port2 down → I#14 opens, alone at
12:01:40 → today's DOWN message at 12:01:40 (a single failing sensor gets today's message W later — the stated cost).

**T4 — IMMEDIATE**: 12:00:00 Ping down → I#15 opens, Ping sent at once (today's DOWN, Mail + TG); Port1 (:08), HTTP
(:15) held; 12:00:30 → 3 ≥ 3 → Mail, TG: `incident_summary` *SUMMARY DEVICE PROBABLY DOWN: core-sw (3 sensors)*
listing Ping (already notified), Port1, HTTP. Below threshold (only Ping and Port1): Ping at once, Port1
individually at 12:00:30.

**T5 — WAIT with `delay_s` 60**: Ping fails 12:00:00 (due 12:01:00, `notification_held` rule delay), Port1 12:00:10
(due 12:01:10), HTTP 12:00:20 (due 12:01:20), Port2 blips 12:00:05–12:00:40 (due 12:01:05, recovered before: its row
is deleted, never a member). 12:01:00 I opens; 12:01:30 grouped message with Ping, Port1, HTTP — 90 s after the
first failure = `delay_s` + W.

**T6 — two rules, two channels, two modes**: R1 (global, Mail, WAIT) and R2 (sensor rule on Ping, TG, IMMEDIATE).
12:00:00 Ping down: R1/Ping opens I and is held; R2/Ping is sent at once to TG (today's message). Port1 (:08), HTTP
(:15) held (R1 only). 12:00:30 decision, count 3: Mail gets `incident_problem` listing Ping, Port1, HTTP; TG's only
routed member is Ping, already told → TG gets nothing more. Recovery: Mail gets `incident_recovery`; Ping's TG
channel is not an incident channel → TG gets today's individual RECOVERED for Ping.

**T7 — update (Q2)**: 12:00:00 CPU warning, Port1, HTTP down (Ping up) → 12:00:30 Mail, TG: `incident_problem`
*MULTIPLE PROBLEMS: core-sw (3 sensors)*. 12:03:00 Ping down → `update_due_at` 12:03:30; 12:03:10 Port2 down → joins
silently. 12:03:30 Ping still down → Mail, TG: `incident_update` *UPDATE DEVICE PROBABLY DOWN: core-sw (5 sensors)*
("The device no longer answers at all"). 12:10 Ping up, 12:11 Ping down again → no second update (already sent).

**T8 — age limit (Q3)**: Monday 09:00 I#20 notified (Port1, Port2, HTTP down; a cable cut). Monday 15:00 Port3
fails → joins silently (6 h < 24 h). Tuesday 10:00 (25 h after `opened_at`) CPU fails → I#20 stops accepting; I#21
opens with CPU and is decided after W: 1 < 3 → CPU gets today's individual DOWN message (or a grouped message if
two more sensors fail within W). I#20 keeps its members and ends with its own recovery messages.

**T9 — maintenance**: a window covers core-sw 02:00–04:00. 02:10 Ping, Port1, HTTP down → at `T_due` rows are
suppressed (`notification_held`, maintenance, until 04:00); UI "Notification held: maintenance until 04:00". 04:00
the window ends → rows re-armed → I opens, held for W (`notification_held`, window) → 04:00:30 one
`incident_problem` with `after_maintenance: true`.

## [grouping] Send order

Messages of one alert-loop pass to the **same channel** are sent one after the other (the next starts when the
previous one returned), in this order: the claimed due rows in the claim order (rows of rules with a chosen
scope first — 1.7.0: sensor-specific rules — then rules for all sensors, then by rule id, then sensor id:
`ORDER BY (r.scope_mode = 'all'), s.rule_id, s.sensor_id`; 1.7.0: `r.sensor_id NULLS LAST`, the same order; so the
more specific rule wins the per-channel dedupe, on the ungrouped path and for rows released by an incident alike), then the rows released by
an incident decision of the pass (incidents by id, their rows in the same claim order), then the incident messages
(incidents by id, in planning order: decision, update, recovery evaluation; escalations / reminders with the row
that triggered them). Different channels are sent concurrently (at most 16 at a time); the relative order of
messages to different channels is not defined. Every query whose result decides this order has an `ORDER BY`
(never the physical row order). Passes themselves follow each other in time.

## [grouping] Composition with existing behaviour

**`config_backup` sensors are never grouped** (owner decision, 1.8.0; `alert_grouping.UNGROUPED_TYPES`). Their rows
skip G1 (no `grouping_window` hold, never collected into or joined to a device incident, never an incident member, so
they never count toward `min_sensors`), G3 / G4 (incident escalation / reminder) and G5 (incident recovery
channels), in `wait` and `immediate` mode and whatever the device / group grouping overrides say. A backup failure is
sent at once outside a backup run and in the run report inside one ([backup-report]); the rule's delay,
acknowledge, maintenance, port flapping, the cross-rule dedupe and the `backup_run` hold apply as for any row. The
send log therefore never shows `held_by_grouping` for them, and `PendingNotification.next` is never
`grouping_window` / `join_incident` for them. Only `config_backup` (not trap / syslog / port_flap / new_mac). They
still count in the incident's descriptive device numbers (`device_sensor_count`, the "every sensor down" wording
test of `kind`).

| Existing behaviour | With grouping |
|---|---|
| Rule matching (`on_statuses`, `severities`, sensor-specific rules) | Unchanged: it decides which rows exist. Grouping only changes how a sendable row's problem is delivered. A rule without `down` / `warning` in `on_statuses` has no problem rows, so it contributes no member; a rule without `up` contributes no recovery recipient (the member's `recovery_channel_ids` exclude its channels). |
| A rule matching only some sensors of D | Only sensors with a sendable row are members and count towards N. Other failing sensors are named "also in a problem on this device" and count for the wording. A sensor rule on Ping alone → one member → never grouped (today's message, W later in WAIT mode). |
| Different rules / channels per sensor | Fan-out per channel: each channel gets one message listing only the members routed to it; a sensor matched by a global and a sensor rule on the same channel is listed once (today's "same event, same channel → once"). A channel with no routed member gets nothing. Escalation channels are routed by `escalation_channel_ids`. |
| Warning vs down | Both count and are listed with their status; the payload `new_status` is the worst listed status; "probably down" needs the reachability sensor down or every sensor down (§ Wording). Today a down↔warning change re-notifies; inside a notified incident it is silent (G1.3) and shows in the incident and in the next update / escalation / reminder / recovery message. |
| `delay_s` | Applied first, per rule, unchanged; W starts at the first due row (§ Timing). Recovery `delay_s` applies per member. Shown as hold reason `rule_delay`. |
| Dependency hold (`parent_hold_until`) | Applied first (part of `T_due`); hold reason `dependency`. |
| Escalation | G3: the earliest member escalation escalates the incident once per escalation channel; later member escalations to the same channel are consumed. Never before the grouped message. |
| Reminders | G4: per channel at the shortest repeat interval of the rules routing members to it; aligned. |
| Acknowledge (UI, chat link, Telegram button) | § Acknowledge. Incident messages carry an **incident token** (same `a1.` format, `sensor_id = 0`, `event_id = incident id`); individual messages keep sensor tokens and acknowledge one sensor as today. |
| Maintenance windows | Suppressed rows never join; decision in maintenance → released + suppressed; leaving re-arms through G1 (`after_maintenance`). Recoveries always sent. Hold reason `maintenance`. |
| Parent / child dependency suppression | `unreachable` never alerts, so a child device of a down parent opens nothing. |
| Port flapping suppression (2b-3, feature `flapping`) | Flap-suppressed rows never join; members that start flapping are left out of escalations / reminders; re-armed rows go through G1 (`after_flapping`, label "(after flapping)"). Hold reason `flapping`. |
| 1.7.0 event debounce / flapping collapse | Independent of sending: they decide which `status_change` rows the event log **shows**; the alert engine is fed every change at once, so membership follows the real statuses. `alert_grouped` / incident `notification_sent` rows are never hidden; `notification_held` rows follow their cause row (§ Events). |
| Severity (`alert_severity`) | Rule `severities` decide rows (unchanged). Incident payload `severity` (only while ON, last key) = the highest current severity of the listed members; each listed sensor carries its own. `severity_in_subject` applies to incident subjects. |
| AI alert notes (`ai_note`) | Not in 1.8.0: incident messages are not passed to `after_alert_sends` (individual messages unchanged). |
| Events page | Every sensor event is written and shown as before; `notification_held` explains each hold, `alert_grouped` each absorbed sensor; the incident's messages are `notification_sent` rows on the device. |

## [grouping] Migration (`0023`)

File `backend/netmon/migrations/versions/0023_alert_grouping.py`, `revision = "0023"`, **`down_revision = "0022"`**
(1.7.0's `0022_user_preferences`; planned as `0022` on the interface-noise `0020`, renumbered at the 1.8.0
integration). The `events_kind_check` written here is the kind list as of `0022` — it **keeps 1.7.0's
`sensor_flapping`** — plus `alert_grouped` and `notification_held`; `downgrade()` restores the `0022` list.
[if-noise merge rule, implementation] The `noise` of `notification_held` rows follows their cause row through a trigger
`events_held_follow_noise` (AFTER UPDATE OF noise on `status_change` rows, one indexed UPDATE by
`cause_event_id`), so every 1.7.0 code path that changes `noise` is covered; the 1.7.0 lookups of a sensor's
`pending` row are restricted to `kind = 'status_change'`. `downgrade()` drops the trigger and its function. The revision id
is written only in that file (tests read the head from the scripts). Plain DDL, identical in TimescaleDB and plain
PostgreSQL mode (none of the touched tables is a hypertable; `events` is a plain table in both modes), idempotent
(`IF NOT EXISTS`, constraints dropped and re-added). Every new column has a constant default or is NULL: catalog
only, no table rewrite (also on a large `events` table).

`upgrade()`:
- `groups`, `devices`: `alert_grouping` (+ CHECK), `alert_grouping_min_sensors`, `alert_grouping_window_s`,
  `alert_grouping_join_max_age_h` (+ CHECKs);
- `alert_rules.grouping_mode` (+ CHECK);
- `CREATE TABLE device_incidents`, `device_incident_members` with their indexes;
- `alert_state.incident_id` (FK ON DELETE SET NULL), `incident_hold boolean NOT NULL DEFAULT false`, `hold_reason`
  (+ CHECK), `hold_since`, `hold_until`, the partial index;
- `events.incident_id`, `events.hold_reason` (+ CHECK), `events.hold_until`, `events.cause_event_id`, index
  `ix_events_cause`; `events_kind_check` with `alert_grouped`, `notification_held`.
No settings rows are written (every key has a code default; grouping is ON on the upgraded install). Rows already in
`alert_state` keep NULL hold columns until their next change (no backfill: a row waiting for its delay at upgrade
time shows no pending notification until it is due — at most `delay_s`).

`downgrade()`: releases held rows first (`UPDATE alert_state SET due_at = now() WHERE incident_hold`, so an older
release sends them), deletes `events` rows of kind `alert_grouped` / `notification_held`, restores the previous kind
check, drops the four `events` columns and the index, the `alert_state` columns and index, both tables, the rule and
override columns, and the settings rows `alert_grouping_enabled`, `alert_grouping_min_sensors`,
`alert_grouping_window_s`, `alert_grouping_join_max_age_h`, `alert_grouping_mode`, `alert_hold_events_enabled`. An
older release on the upgraded database keeps working: its INSERTs leave the new columns at their defaults and it
never reads them.

# **[existing]** Existing problems on rule create / enable (release 1.8.0)

Decisions D1–D10, behaviour and texts: [alert-existing-problems.md](alert-existing-problems.md). API:
[api.md § [existing]](api.md#existing-existing-problems-on-rule-create--enable).

## [existing] Terms

| Term | Meaning |
|---|---|
| **covered now** by rule R | sensor S whose current status a `status_change` to that status would match R with (the `apply_event` query): `S.status ∈ R.on_statuses ∩ {down, warning}`, `R.sensor_id IS NULL OR = S.id` (**[scope]**: R's scope matches S, `alert_rule_covers(R, S)`), and while `alert_severity` is ON `cardinality(R.severities) = 0 OR S.severity IS NULL OR S.severity = ANY(R.severities)`. `R.enabled` is ignored (preview of a disabled rule = "if enabled now"). |
| **live row** | an `alert_state` row (R, S) with status down / warning and any of: `cardinality(notified_channel_ids) > 0`, `primary_sent_at`, `due_at`, `incident_hold`, `maintenance_suppressed`, `flap_suppressed`, `sending_since` younger than 600 s. The engine already handles S for R. |
| **existing problem** of R | a sensor covered now by R without a live row of R (no row, a `suspended` / `up` row being replaced, or a *dead* problem row: never notified, nothing pending). |

## [existing] `alert_rule_existing_actions` (migration `0024`)

One row per executed action (b) / (c) — the idempotency key, the in-flight marker of a summary and the history the
preview shows as `last_action`. Option (a) writes nothing. No per-sensor data (a summary creates no per-sensor
state, D4).

| Column | Type | Constraints / meaning |
|---|---|---|
| id | bigint | PK identity |
| rule_id | integer | NULL, FK `alert_rules.id` ON DELETE SET NULL |
| rule_name | varchar(128) | NOT NULL — snapshot |
| request_id | uuid | NOT NULL, **unique** — generated by the client per confirmation dialog |
| action | text | NOT NULL CHECK IN (`summary`,`notify`) |
| state | text | NOT NULL CHECK IN (`running`,`done`). `running` only while a summary is being sent (between its two transactions); `notify` is written `done` in one transaction |
| actor_user_id | integer | NULL, FK `users.id` ON DELETE SET NULL |
| actor_name | varchar(64) | NOT NULL DEFAULT '' — username snapshot (`system` for a token without user) |
| sensor_count | integer | NOT NULL DEFAULT 0 |
| device_count | integer | NOT NULL DEFAULT 0 |
| result | jsonb | NOT NULL DEFAULT '{}' — the `summary` / `notify` object of `ExistingProblemsResult` |
| created_at | timestamptz | NOT NULL DEFAULT now() (engine clock time) |
| finished_at | timestamptz | NULL |

Index `ix_alert_rule_existing_actions_rule (rule_id, created_at DESC)`. Retention: rows older than
`event_retention_days` are deleted by the retention job. A summary interrupted by a restart stays `running`; after
600 s it no longer blocks new actions of the rule (`action_in_progress`) and its `request_id` replays it as
`running` (nothing is re-sent automatically: a one-off report is at most once, unlike engine notifications).

## [existing] Option (c): rows written

Under the engine lock, one transaction; lock order: the rule row `FOR UPDATE`, then **[1.9]** root first (architecture
§1 "Lock order of the alerting writers"): the candidates' groups and devices `FOR KEY SHARE`, their sensors
`FOR KEY SHARE` (ascending), then the rule's `alert_state` rows of those sensors ascending `sensor_id` `FOR UPDATE`,
upserts ascending `sensor_id`. The candidates are read once without a lock (to know what to lock) and again under the
locks, kept to the sensors locked. Per existing problem S:

```sql
INSERT INTO alert_state (rule_id, sensor_id, status, event_id, problem_since, due_at,
                         escalation_due_at, severity, hold_reason, hold_since, hold_until)
VALUES (:r, :s, S.status, :current_event, :problem_since, greatest(:now, :dep_hold),
        :now + escalation_after_s, S.severity, :dep_reason, :now_or_null, :dep_hold_or_null)
ON CONFLICT (rule_id, sensor_id) DO UPDATE SET <every column as apply_event's new problem>
WHERE NOT <live row>                      -- never overwrites a row the engine handles
```

- `:current_event` = the latest `status_change` event of S if its `new_status` is S's status, else NULL (purged).
- `:problem_since` = the time of S's first `status_change` into a status in `R.on_statuses ∩ {down, warning}` after
  its last change into any other status (falls back to `sensors.last_status_change_at`, then now).
- `:dep_hold` = `parent_hold_until(S.device, problem_since)` for a `down` sensor (D5: almost always in the past →
  `due_at = now`, no hold); `hold_reason = 'dependency'` only while it is in the future.
- `escalation_due_at` only when the rule escalates (`escalation_after_s` and channels).
- `primary_sent_at`, `notified_channel_ids`, `escalated_at`, `next_reminder_at`, `reminders_sent`, `incident_id`,
  `incident_hold`, `maintenance_suppressed`, `flap_suppressed`: their defaults (NULL / `{}` / 0 / false).

Afterwards nothing is special: the alert loop claims the rows (`due_at <= now`), step 1 / G1–G6 apply. The rows are
indistinguishable from rows of a rule that existed when S failed and whose problem notification became due now.

## [existing] Migration (`0024`)

File `backend/netmon/migrations/versions/0024_rule_existing_problems.py`, `revision = "0024"`,
**`down_revision = "0023"`** (per-device alert grouping; planned as `0023`, renumbered at the 1.8.0 integration). `upgrade()`: `CREATE TABLE IF NOT
EXISTS alert_rule_existing_actions` with its index. `downgrade()`: `DROP TABLE IF EXISTS`. Plain DDL, identical in
TimescaleDB and plain PostgreSQL mode, no settings rows, no change to `events_kind_check` (the rows use the existing
kinds `notification_sent`, `notification`, `system`).

# **[scope]** Multi-sensor rule scope (release 1.8.0)

API: [api.md § [scope]](api.md#scope-multi-sensor-rule-scope). A rule applies to all sensors (`all`) or to a chosen
set (`selected`): specific sensors, plus an optional filter by sensor type, group (any depth below it) and device.

## [scope] Tables (migration `0025`)

`alert_rules` gains:

| Column | Type | Constraints |
|---|---|---|
| scope_mode | text | NOT NULL DEFAULT `'all'`, CHECK `IN ('all','selected')` |
| scope_sensor_types | text[] | NOT NULL DEFAULT `'{}'`; sensor `type` values (validated by the API against the sensor types) |

`alert_rules.sensor_id` is **dropped**. Three reference tables (each PK `(rule_id, <ref>)`, an index on `<ref>`):

| Table | Columns |
|---|---|
| `alert_rule_sensors` | rule_id integer FK `alert_rules.id` ON DELETE CASCADE; sensor_id integer FK `sensors.id` ON DELETE CASCADE |
| `alert_rule_groups` | rule_id …; group_id integer FK `groups.id` ON DELETE CASCADE |
| `alert_rule_devices` | rule_id …; device_id integer FK `devices.id` ON DELETE CASCADE |

A row in these tables is ignored while `scope_mode = 'all'` (the API never writes one then).

**Deletions.** Deleting a sensor / device / group removes only its reference rows (the cascade of a group or device
delete removes the rows of everything below it too). `scope_mode` never changes, so a `selected` rule is never
widened; when its last reference goes it matches nothing and the API reads `scope_empty: true`. The rule itself is
kept (1.7.0 deleted a sensor-specific rule with its sensor). The rule's `alert_state` rows of a deleted sensor
cascade as before.

## [scope] Matching

Sensor S (type T, device D in group G) matches rule R when `R.scope_mode = 'all'`, or

    S ∈ R.sensors
    OR ( (R.scope_sensor_types ≠ {} OR R.groups ≠ ∅ OR R.devices ≠ ∅)
         AND (R.scope_sensor_types = {} OR T ∈ R.scope_sensor_types)
         AND ( (R.groups = ∅ AND R.devices = ∅) OR D ∈ R.devices OR (G or an ancestor of G) ∈ R.groups ) )

A `selected` scope with nothing in it matches nothing. Evaluated live (moves, new sensors and devices follow).

Two implementations of this one rule, kept equal by tests (`tests/test_rule_scope.py`):

- **`alert_rule_covers(rule_id integer, sensor_id integer) RETURNS boolean`** (SQL, `STABLE`, migration `0025`) with
  `alert_rule_group_chain(group_id integer) RETURNS integer[]` (the group and its ancestors, one recursive walk). It
  replaces `R.sensor_id IS NULL OR R.sensor_id = S.id` everywhere the engine matches: the `status_change` rule query
  of `apply_event`, the "still active" check of due rows (claim, incidents, maintenance end, flapping end), the
  dependency-delay query. Callers write `(r.scope_mode = 'all' OR alert_rule_covers(r.id, s))` so a global rule
  costs nothing; for a `selected` rule it is a few index lookups plus one ancestry walk (only when the rule has
  groups). There is no in-memory tree cache in the engine; grouping and maintenance resolve ancestry per query too.
- **`rule_scope.matches_cte`** (`backend/netmon/services/rule_scope.py`): set-based, all sensors of one or many
  stored scopes or of an unsaved draft (group descendants expanded once, then devices, then sensors). Used for
  `matched_sensor_count`, `POST /api/alert-rules/scope-preview`, existing problems (`candidates`, D1) and
  `GET /api/sensors?alert_rule_id=`.

`matched_sensor_count` counts every matching sensor (also paused / disabled ones).

## [scope] Composition

| Feature | With a scope |
|---|---|
| Rule fields (statuses, delay, severities, escalation, reminders, ai_note, channels) | unchanged, per (rule, sensor) row as for a global rule |
| Per-device grouping | a `selected` rule matching several sensors of a device takes part exactly like a global rule (rows per sensor, incidents per device) |
| Scope change of an existing rule | rows of sensors that leave the scope are no longer "active": a never-notified row is dropped when due, no escalation / reminder follows, a notified problem still gets its recovery (as in 1.7.0 when `sensor_id` was changed); a sensor that newly enters the scope is notified on its next status change, or via the existing-problems action ([existing], api.md § [scope]) |
| Existing problems | "covered now" uses the scope; the draft preview accepts `scope` and `rule_id` (the edited rule's live rows count as `already_handled`) |
| Claim / send order | `ORDER BY (r.scope_mode = 'all'), s.rule_id, s.sensor_id` (identical to 1.7.0's `r.sensor_id NULLS LAST`); rows released by a device incident use the same order (`claim_key`): a `selected` rule wins the per-channel dedupe over a rule for all sensors |
| Audit | `alert_rule.create/update/delete` carry `scope` instead of `sensor_id` |

## [scope] Migration (`0025`)

File `backend/netmon/migrations/versions/0025_rule_scope.py`, `revision = "0025"`, `down_revision = "0024"`. Plain
DDL, identical in TimescaleDB and plain PostgreSQL mode, idempotent, no settings rows.

- `upgrade()`: the two columns (+ CHECK), the three tables with indexes; then — only while `alert_rules.sensor_id`
  exists — every rule with `sensor_id` N gets `scope_mode = 'selected'` and the row `(rule, N)` in
  `alert_rule_sensors`, rules with NULL stay `all`; `sensor_id` is dropped; the two functions are created. No
  behaviour change.
- `downgrade()`: `sensor_id` is added back; a rule whose scope is exactly one sensor gets that `sensor_id`; every
  other `selected` rule (several sensors, types, groups, devices, or nothing left) **cannot be represented** and is
  **disabled**, its name truncated to 102 characters and suffixed ` [scope lost in downgrade]` — never widened to
  all sensors (an older release reads `sensor_id` NULL as global). `all` rules are unchanged. Then the functions,
  tables and columns are dropped.

---

# [notif-log] Notification send log (release 1.8.0)

API: [api.md § [notif-log]](api.md#notif-log-notification-send-log). Code: `netmon/services/notification_log.py`
(entries, redaction, error classes, batch insert), the decision points in `netmon/alerts/engine.py` and
`netmon/alerts/incidents.py`, the other senders listed below.

## [notif-log] `notification_log` (migration `0026`)

A **plain table in both modes** (like its neighbours `events` and `audit_log`; not a hypertable). No foreign keys:
ids and names are snapshots, so a row survives the deletion of its channel / rule / sensor / device.

| Column | Type | Notes |
|---|---|---|
| id | bigserial PK | |
| time | timestamptz NOT NULL | decision / attempt start (engine clock) |
| outcome | text NOT NULL | CHECK `IN ('sent','failed','skipped')` |
| stage | text NOT NULL | api.md `NotificationLogStage` |
| reason | text NULL | CHECK: set exactly when `outcome = 'skipped'` |
| channel_id, channel_name, channel_type | integer / text / text NULL | snapshot |
| rule_id, rule_name | integer / text NULL | snapshot |
| sensor_id, sensor_name | integer / text NULL | snapshot |
| device_id, device_name | integer / text NULL | snapshot |
| old_status, new_status, severity | text NULL | the status change the message is about (severity: null while the feature is OFF) |
| duration_ms | integer NULL | sent / failed |
| transport_status | text NULL | `HTTP 204`, `ok`, `250`, `HTTP 500`, `550` … |
| error_class, error | text NULL | failed: class and redacted text (≤ 300 chars) |
| attempt | smallint NOT NULL DEFAULT 1 | the engine does not retry a failed send: always 1 |
| will_retry | boolean NOT NULL DEFAULT false | always false today |
| incident_id | bigint NULL | [grouping] device incident |
| event_id | bigint NULL | the status-change event of an engine row |
| detail | jsonb NULL | api.md table of keys |

Indexes: `(time DESC, id DESC)`; `(channel_id, time DESC)` plus two partial ones for `outcome = 'sent'` / `'failed'`
(channel last send / last error); `(rule_id, time DESC)`, `(sensor_id, time DESC)`, `(device_id, time DESC)`,
`(incident_id)` where not null.

Settings keys (code defaults, no rows): `notification_log_retention_days` (1–365, default 30) and
`notification_log_unmatched` (default true). Retention: the daily retention job (`services/retention.py`) deletes rows
older than the period in batches of 20 000. Downgrade drops the table and the two settings rows.

## [notif-log] What is stored, what is not

Stored: outcome, stage, reason, the snapshots above, statuses, duration, the target's answer (status code / SMTP
reply code / Telegram `ok`), an error class and a short redacted error text, the email subject (`detail.subject`).
**Never stored**: webhook / Teams URLs, bot tokens, header values, SMTP password, message bodies, recipients.
`redact()`: the channel's own secret values (URL, bot token, header values, SMTP password) → `<secret removed>`; every
`scheme://…` → `scheme://host/…` (userinfo, path and query dropped); the assistant's generic secret patterns
(`netmon.assistant.redact.redact_secrets`); control characters removed; cut to 300 characters. The `502` message of
the channel test is the same redacted text. The `notification` event written on a failed attempt (kind unchanged,
readable by viewers) uses the same redaction and reads `Notification to <channel> failed (not delivered): <error>`
(**changed** in 1.8.0; 1.7.0 wrote `<channel>: <raw error>`, which could contain the webhook URL with its token).

The senders note the target's answer through a context variable (`note_transport`) so no sender's return value
changed: webhook / Teams `HTTP <code>`, Telegram `ok` or `HTTP <code>`, email `250` after the message was accepted;
an SMTP error's reply code comes from the exception.

## [notif-log] Decision points (every branch where a notification is not sent)

Status-change path (`apply_event`, rows **buffered** in the engine and written with its next pass):

| Branch | Logged as |
|---|---|
| change into down / warning, no rule covers the sensor at all (`notification_log_unmatched`) | `no_matching_rule` (stage problem; only when the old status was not a problem) |
| a covering rule is disabled | `rule_disabled` per rule |
| the status is not in a covering rule's `on_statuses` | `status_not_in_rule` per rule (also down → warning for a rule on `down` only) |
| [severity] the rule's severities exclude the event's | `severity_filtered` per rule |
| recovery to up from down / warning, no row and no covering rule (`notification_log_unmatched`) | `no_matching_rule` (stage recovery) |
| recovery of a row whose problem was never sent: still inside the rule delay (or the parent re-check hold) | `delay_not_elapsed_then_recovered` (stage recovery) |
| … held for a collecting device incident | `held_by_grouping`, `detail.ended = "recovered_before_decision"` |
| … skipped earlier for another reason | `problem_not_notified` |
| recovery of a sent problem, rule disabled or `up` not in `on_statuses` (row deleted) | `rule_disabled` / `status_not_in_rule` (stage recovery) |
| the sensor becomes `unreachable` (parent down): a pending, never-sent problem row | `dependency_parent_down` |
| acknowledge (sensor, device incident, chat): a problem whose notification was not sent yet (delay running or held) is cancelled | `acknowledged` per rule (written in the acknowledge transaction) |
| … no row, a covering enabled rule notifies `down` | `dependency_parent_down` per rule |

Due-time path (`_claim` / `_plan`, written in the claim transaction):

| Branch | Logged as |
|---|---|
| problem due, rule no longer active (`_active`) | `rule_disabled` / `not_in_rule_scope` / `status_not_in_rule` |
| problem due, acknowledged | `acknowledged` |
| problem due, device in maintenance | `maintenance` (`detail.window`, `until`) |
| problem due, port flapping hold-down | `flapping` |
| problem due, the rule has no channel | `rule_has_no_channels` |
| escalation due: maintenance / flapping / acknowledged / inactive | `maintenance` / `flapping` / `acknowledged` / inactive reason (stage escalation) |
| reminder due: maintenance / flapping (rescheduled) | `maintenance` / `flapping` (stage reminder) |
| reminder due: acknowledged / inactive (reminders stop) | `acknowledged` / inactive reason (stage reminder) |
| recovery of a member: a channel the incident's recovery covers (G5) | `covered_by_incident` per channel |
| G1 hold for the decision (W > 0, once per hold) | `held_by_grouping` (`detail.incident_id`, `until`, `window_s`) |
| G1 join: channel the incident already told | `joined_incident` per channel |
| G1 join on an acknowledged incident: the other channels | `acknowledged` per channel |
| G2.1 decision in maintenance: held rows | `maintenance` |
| G2.3 held row no longer valid (inactive / acknowledged / flapping) | its reason |
| G2.5 / G2.2 release: valid rows | sent individually; their `problem` rows carry `detail.released_from_incident` / `release_reason` |
| G2.5 / G2.2 release: rows not sendable (maintenance / invalid) | `maintenance` / its reason |
| G2.6 grouped message: a held row's rule channel that is disabled | `channel_disabled` per channel; rule without channels: `rule_has_no_channels` |

Send phase (`_send_all`, written with the results):

| Branch | Logged as |
|---|---|
| the channel is disabled / deleted (rows' rule or escalation channels) | `channel_disabled` / `channel_deleted` per channel |
| another rule already told this channel about this problem (persisted `alert_state`) | `dedupe_same_channel` (`detail.other_rule_id`, `other_rule_name`) |
| two rules of the same pass, same sensor, stage and channel | `dedupe_same_channel` for the second |
| the same message key was already attempted by this process (`_sent`) | `already_attempted` (`detail.previous_ok`) |
| every attempt | `sent` / `failed` with the transport fields |

Other senders (written by the sender in its own transaction, or with its events):

| Sender | Stage | Rows |
|---|---|---|
| channel test button | `test` | one sent / failed |
| [existing] "send one summary" | `existing_problems` | one per rule channel: sent / failed / `channel_disabled` / `channel_deleted` (the "notify as new" option goes through the engine: `problem` rows) |
| [2a] discovery new hosts | `discovery` | per profile channel |
| [3] report delivery | `report` | per `channel:` target (direct `email:` addresses are not channels and are not logged) |
| [3b] syslog digest | `digest` | per `channel:` target (direct addresses not logged) |
| [3b] AI note follow-up | `ai_note` | per note target |

**Not logged** (no message was due, so there is no decision to explain): rows waiting for their delay, the parent
re-check or the maintenance tracker's first evaluation (the hold is visible as `PendingNotification` /
`notification_held`); a row whose recovery is pending when the sensor fails again (the new problem replaces it); an
incident summary that is not needed because every member was announced individually (T6); the G6 update and the
incident recovery when no channel / condition applies; the chat-acknowledge replies (not notifications); the
`[if-noise]` debounce / flapping collapse of the event log (it never changes alert timing, api.md [if-noise]).
There is no "edge port muted" decision in the code: port importance decides whether a trap / link-down **event
sensor** changes status at all, before the engine.

## [notif-log] Volume

- `sent` / `failed`: one row per message and channel (always).
- `skipped`: only where a rule or channel was a candidate (one row per (rule, sensor) decision, or per channel for
  channel-level reasons); `no_matching_rule` only without any covering rule, only for changes into down / warning
  and back to up, only while `notification_log_unmatched` is true.
- Batching: the status-change path appends to an in-memory buffer (`AlertEngine._log_buf`) after its commit; the
  next pass that claims rows writes the buffer and its own decisions with **one**
  `INSERT … SELECT FROM ROWS FROM (jsonb_to_recordset(...)) WITH ORDINALITY` in the claim transaction; a pass that
  claims nothing writes the buffer only once it is 1 s old (`LOG_FLUSH_S`) or holds 500 rows (`LOG_FLUSH_N`; the
  loop wakes within 1 s while rows are buffered; `idle()` and shutdown write it at once); the send phase's rows are
  one more statement in the results transaction. A mass outage of N sensors therefore adds one insert per
  pass, not N round trips. The covering-rules query replaces the former matching query for problem changes (same
  matching, done in Python); recoveries without a row and changes to `unreachable` without a row run it once (only
  then). A crash loses at most the buffered rows since the last pass; a failed log write is logged and never fails a
  send (savepoint).
- WebSocket: one admin-only `notification_log.created` per written batch.

---

# [backup-report] One report per configuration backup run (release 1.8.0)

API: [api.md § [backup-report]](api.md#backup-report-one-report-per-configuration-backup-run). Code:
`netmon/configbackup/runner.py` (runs), `netmon/alerts/engine.py` (hold, release, aggregation),
`netmon/alerts/backup_report.py` (payload and texts).

## [backup-report] What a run is

- **Scheduled run:** the devices queued by one `schedule_pass` (the daily pass, staggered over
  `config_backup_window_min`). The run is over when every one of them had its **first** attempt (trigger `schedule`);
  the 15-minute automatic retries (`retry`) are not part of it: a retry that fails later changes nothing (the device
  is already in the report and in a problem), a retry that succeeds is a recovery (sent at once, or in the report of
  the run the device is in at that time).
- **Manual run:** `POST /api/config-backups/run` over **two or more** devices (also the "back up all / a group"
  actions, which call it with a list). A single-device "run now" (`POST /api/devices/{id}/config/backup`) and the
  syslog / trap triggered backups are not runs: their failure is sent at once with its reason, as before.
- A device is in at most one open run; one already in an open run is not added to a newer one.
- **Deadline (the cap):** `run_deadline` = the later of the last device's due time and `ceil(n / concurrency) ×
  config_backup_timeout_s` after the start, **plus one `config_backup_timeout_s` and 300 s**. At the deadline the run
  ends whatever is still pending (logged as a warning), so one stuck device never holds the report longer.
- A run of fewer than two devices, or with `config_backup_run_report` false, or without the alert engine, is not
  opened (devices report one by one).

## [backup-report] `config_backup_runs` and `alert_state.backup_run_id` (migration `0027`)

| Column | Type | Notes |
|---|---|---|
| id | bigserial PK | |
| kind | text NOT NULL | `schedule` \| `manual` |
| started_at, deadline | timestamptz NOT NULL | |
| device_count | integer NOT NULL DEFAULT 0 | devices in the run |
| attempted, failed | integer NOT NULL DEFAULT 0 | written when the run ends |
| ended_at | timestamptz NULL | set when it ends (all attempted, deadline, or a restart) |

`alert_state.backup_run_id` bigint NULL, FK `config_backup_runs.id` ON DELETE SET NULL. `hold_reason` (alert_state and
events) gains `backup_run`. Plain tables in both modes. Ended runs are deleted by the retention job after
`event_retention_days` (a row still pointing at one gets `backup_run_id` NULL). Downgrade: held rows lose the hold (their `due_at`, the
deadline, stays: they are sent one by one), the column, the table and the hold reason go.

## [backup-report] Engine

The report goes **through the alert rules**: the runner records each attempt exactly as before (status row and the
`backup_failed` / `host_key` condition of the device's passive `config_backup` sensor, threshold
`config_backup_fail_threshold`), the sensor's status change reaches the engine, and `apply_event` creates / updates
the per-(rule, sensor) `alert_state` rows of the matching rules as always (enabled, scope, `on_statuses`, severity).
What changes while the sensor's device is in an open run:

1. **Hold.** A new problem row (or the `up` of a notified row, when the rule notifies `up`) gets
   `hold_reason = 'backup_run'`, `backup_run_id`, `hold_since` = the change, `due_at` = `hold_until` = the run's
   deadline + 60 s (`RUN_HOLD_SLACK_S`: the runner ends the run at the deadline and releases the rows with its final
   counts first; escalation timers are moved to at least that time). A change within the problem keeps the hold.
   A never-notified held problem that recovers before the run ends is dropped (nothing sent, send log
   `problem_not_notified`) — a failure fixed by a retry inside the run is never announced.
2. **Release** (`AlertEngine.release_backup_run`, when the run ends): after the pending status changes are applied,
   every held row of the run becomes due at `GREATEST(now, latest hold_since of its rule + the rule's delay_s)` —
   so all rows of one rule fall due together, in one pass (a rule's delay still applies, measured from the last
   failure of the run).
3. **Pass.** The rows are planned exactly as individual rows: acknowledged, maintenance, port flapping, inactive
   rule, disabled / deleted channel and the cross-rule "same event, same channel → once" dedupe (the specific rule
   wins, claim order) are decided per row and per channel as for any notification. Rows of a run **bypass per-device
   grouping (G1)**: a held device incident never collects, joins or duplicates them; the backup failure is reported
   only in the run report (other sensors of the device group as usual).
4. **Aggregation** (`_send_all`): the problem (or recovery) sends of rows of one run are grouped by (run, rule,
   stage, channel). A group of **two or more** devices becomes **one** message (`event: "config_backup.run_report"`,
   stage `backup_run_report` / `backup_run_recovery`) listing only that group's devices; a group of one is the normal
   single-device message. The message's result is applied to every member row, so `notified_channel_ids`,
   `primary_sent_at`, reminders, escalation, recovery and "existing problems" continue exactly as if each row had sent
   its own message, and nothing is sent twice. `backup_run_id` is cleared when the send is planned.
5. **Restart.** Held rows are persisted with `due_at` = the deadline. At the next start the runner ends every run of
   the previous process (`ended_at`) and releases it at once, so the report is sent once with what was recorded; if
   the runner does not start (feature off), the rows fall due at the deadline and are aggregated by `backup_run_id`
   in that pass. A report interrupted while being sent is re-armed like any row (at-least-once; then per row).
6. A report with more than `BATCH` (500) due rows in one pass is split over passes (one message per pass and
   channel).

Not aggregated: escalations and reminders of the rows (individual, as before), AI notes (`after_alert_sends` sees no
receipt of a combined message), the chat-acknowledge button (a report has no single sensor).

## [backup-report] Send log

One `sent` / `failed` row per (rule, channel) message, stage `backup_run_report` / `backup_run_recovery`,
`detail`: `run_id`, `device_count`, `attempted`, `device_ids` and `sensor_ids` (≤ 50), `reasons` (code → count).
Every device folded into it gets a `skipped` row with reason **`in_backup_run_report`** (`detail.run_id`,
`detail.report`) on its own rule / sensor / channel, so "why did device X not get its own message" is answered by
the log.

## [1.8.1] Security hardening: settings and migration `0028`

### Settings keys
| Key | Type | Default | Notes |
|---|---|---|---|
| `login_user_slowdown_after` | int 0–1000 | `5` | `netmon.services.security`; failed password logins per user name (any address) in 15 min before attempts for it are slowed down (one at a time, 1 s doubling to 10 s); `0` = off. In memory (one process), like the other login throttles. |
| `ingest_unknown_sources` | `store` \| `drop` | **`drop`** (was `store`) | the code default of a new installation; an existing one keeps `store` (row written by 0028 when missing). With `drop` the senders (not the messages) are recorded in `ingest_dropped_sources` (migration 0030) |
| `ingest_dropped_sources_max` | int 0–10000 | `1000` | cap of `ingest_dropped_sources` rows and of the in-memory pending set (least recently seen evicted first); `0` = record none. Reason: the receive path is reachable by any UDP sender with any source address |
| `egress_allow_loopback` | bool | `false` | unchanged default; now also covers SMTP, AD, SIEM targets and the Telegram API base |
| `secrets_plaintext_removed` | bool | `true` after 0028 | `true` = every secret is stored encrypted only (the default from 1.8.1); `false` only after `netmon secrets restore-plaintext` |
| `egress_allow_loopback_auto` | object \| null | `null` | read-only; `{"at": ISO UTC, "targets": [{"kind": "smtp"\|"ldap"\|"siem", "host": "host:port"}]}` written by 0028 when it turns `egress_allow_loopback` on (user info stripped, no secrets); set to `null` by `PUT /api/settings` whenever `egress_allow_loopback` is saved |

### Process settings (environment / `netmon.env`)
| Variable | Default | Notes |
|---|---|---|
| `NETMON_MAX_BODY_BYTES` | `2097152` | request body limit in bytes, `0` = none (`netmon.util.bodylimit`) |
| `NETMON_SETUP_TOKEN_REQUIRED` | `true` | the first-admin setup needs the one-time setup token (`netmon.services.setup_token`) |
| `NETMON_SETUP_TOKEN` | unset | presets the setup token (automated installations); not printed, not written |

### Files
`${NETMON_DATA_DIR}/setup-token`: the one-time setup token (one line, owner-only permissions; on Windows the same
ACL as `secret.key`). Exists only while no user exists and the token is required; deleted by the setup (and at a
start that finds users).

### Secrets at rest — **changed**
From 1.8.1 every secret listed in [1.4.2] Secrets at rest is stored **encrypted only** (`<field>_enc`, or
`{"_sealed": …}` for the non-object values); the plaintext copy that 1.4.2 – 1.8.0 kept for a rollback to 1.4.1 is
gone. `netmon secrets restore-plaintext` brings the copies back on purpose (required before a rollback to 1.4.1 only),
`netmon secrets remove-plaintext` removes them again; the server re-synchronises the stored form at every start
(`secrets_plaintext_removed`). Webhook channels: `url` and `headers` (as before, encrypted) are now also write-only
in the API.

### Migration `0028`
File `backend/netmon/migrations/versions/0028_security_181.py`, `revision = "0028"`, `down_revision = "0027"`. No
schema change; plain SQL / Python on `settings` and the secret columns, the same in both database modes. Idempotent.

`upgrade()`:
1. An **existing installation** (`users` has a row): `ingest_unknown_sources = "store"` inserted when the row is
   missing (an explicit value is kept); when the SMTP server, an AD server (`ldap.servers`) or a SIEM target
   (`siem_targets[].host`) is on this server (`localhost`, a loopback literal, or a name that resolves to loopback
   within 3 s) and `egress_allow_loopback` is not already true, it is set to `true`, the targets are logged and
   `egress_allow_loopback_auto` is written (one `{kind, host:port}` per target, with the upgrade time).
   A new installation gets no rows (the code defaults apply).
2. `secretbox.transform_all(keep_plaintext=False)`: every plaintext copy removed (needs `secret.key` only when a row
   holds a secret; an undecryptable value is left as it is, with a warning); `secrets_plaintext_removed = true`.

`downgrade()`: nothing (1.8.0 reads the encrypted copies and honours the rows as written).

## [1.8.1] Dropped unknown senders: table `ingest_dropped_sources` (migration `0030`)

With `ingest_unknown_sources = "drop"` a syslog message or trap from an address that is not a device is not stored
(counted as `unknown_source`), but its **sender** is recorded so the Unknown sources list can show it.

| Column | Type | Notes |
|---|---|---|
| `source_ip` | inet PK | the packet's source address (one row per address: the dimension of the Unknown sources list) |
| `first_seen` | timestamptz NOT NULL | first dropped message (receive time) |
| `last_seen` | timestamptz NOT NULL | newest dropped message; index `ingest_dropped_sources_last_seen` |
| `syslog_count` | bigint NOT NULL DEFAULT 0 | dropped syslog messages |
| `trap_count` | bigint NOT NULL DEFAULT 0 | dropped traps |

Nothing of the content is kept (no payload, community, user name, hostname). Plain table in both database modes.

Rules (`netmon.ingest.dropped`):
- **Write path.** The receive path only updates an in-memory set (no I/O); every 10 s (and when the ingest stops)
  all pending senders are written in one upsert (`first_seen` = least, `last_seen` = greatest, counts added), then
  the table is trimmed to `ingest_dropped_sources_max` rows (oldest `last_seen` removed first). The in-memory set has
  the same cap (least recently seen evicted). Counts noted since the last flush are lost on a crash (not on a stop).
- **Noise.** Only messages that decoded as a valid syslog message / trap reach this step (after the ignore list, the
  rate limits and the trap community check); unspecified, multicast and reserved / broadcast source addresses are
  not recorded.
- **Expiry.** The daily retention deletes rows whose `last_seen` is older than the longer of `trap_retention_days`
  and `syslog_retention_days` (also in Timescale mode).
- **Resolved.** When an address becomes a device source (assigned on the Unknown sources page, a device's host or
  additional source address), its row is deleted (at the source-map rebuild and by the assign call) and the next
  messages are stored for the device.
- **Policy switch.** `drop` → `store` keeps the rows (listed until they expire, next to the stored messages);
  `store` → `drop` deletes no stored message. With `store` (an upgraded installation) nothing is written here.

Migration `0030` (`backend/netmon/migrations/versions/0030_dropped_sources.py`, `down_revision = "0029"`):
`CREATE TABLE IF NOT EXISTS` + index, idempotent; `downgrade()` drops the table.

## [1.8.1] Important port: automatic interface sensor

No schema change, no migration (the setting's code default applies to new and upgraded installations alike).

### Settings keys
| Key | Type | Default | Notes |
|---|---|---|---|
| `important_port_auto_sensor` | bool | `true` | `netmon.ports.mark_sensor`; the manual importance mark (`port_importance_overrides`) creates / deletes the port's `snmp_interface` sensor; `false` = the 1.8.0 behaviour |

### Rules (`netmon.ports.mark_sensor`)
- **Port's sensors**: `sensors` rows of the device with `type = 'snmp_interface'` and `config.if_index` = the port's
  ifIndex (identity as in template apply).
- **Mark `true`**: no such sensor → one new row: `impact = 'critical'`, `name` = `switch_ports.name` (else `descr`,
  else `Interface <n>`), `config = {if_index, if_name}`, channels from `build_channels` with the template entry's
  overrides, `interval_s` = the entry's or `default_interval_s`, `enabled = true`, `status = 'unknown'` (`'paused'`
  for a disabled device), `sort_order` = max + 1, `origin = 'template:<id>'` (the device's template) or `'auto'`
  (generic SNMP fallback). Existing sensors: `impact` set to `critical` where it was not.
- **Device's template**: over `sensors.origin LIKE 'template:%'` of the device by descending `id`, the first template
  that exists in the library and has an `snmp_interfaces` entry; none → `generic_snmp`.
- **Mark removed** (`true` → `false`; `true` → `null` unless the criteria without `marked` make the port important):
  the port's sensors deleted through `api.sensors.delete_rows` / `after_delete` (the manual delete path: audit,
  passive opt-out, what the database does on any sensor delete (rule-scope references dropped, the rule kept),
  incident membership, scheduler, measurements,
  WebSocket).
- **Template apply** (`remove_unselected_interfaces`): sensors whose ifIndex has `port_importance_overrides.important =
  true` are skipped while the setting is ON (`kept_important` in the result).
- **Locking**: the mark runs under `templates.apply.device_lock(device_id)` (the per-device lock of template apply /
  discovery import); impact changes and deletes lock the sensor rows in ascending id (`FOR UPDATE`), as the bulk
  sensor endpoints do.
- **Audit `reason`**: `port_marked_important` (`sensor.create`, `sensor.update`), `port_mark_removed`
  (`sensor.delete`).

## [ws-burst] WebSocket outbox settings

No table, no migration: two settings keys (rows of `settings`, code defaults until saved), read at startup and
applied by `PUT /api/settings` at once, also to open sockets (`netmon.realtime.hub.Hub.configure`). Behaviour:
[api.md § Outbox, coalescing and `resync`](api.md#ws-burst-outbox-coalescing-and-resync).

| Key | Type | Default | Notes |
|---|---|---|---|
| `ws_queue_max_frames` | int 100–100000 | `10000` | frames that may wait for one socket (the former fixed queue size: 1 000 up to 1.8.0, 10 000 in 1.8.1 — the default keeps the 1.8.1 value so an upgrade never lowers it). One more → the waiting coalescable frames (and, if events would still fill more than half, the waiting events) are dropped and one `resync` is queued; the socket stays open. Reason: memory per open screen is bounded (at most this many frames + one `resync`) whatever the burst. Below 100 a normal poll burst would resync all the time |
| `ws_send_timeout_s` | int 5–600 | `30` | a send to one socket without progress for this long closes it with 1008 (the client reconnects and refetches). Reason: a client that stopped reading must not keep its outbox and a sender task forever; uvicorn's own ping (30 s) catches dead connections, this catches live ones that do not read |

Not stored: the outbox itself (in memory, per socket, lost on restart like the sockets).


# [ops] My operations

API: [api.md § [ops]](api.md#ops-my-operations). Process model, service API, files, ownership split, test plan:
[architecture.md § 18](architecture.md#18-my-operations-ops). Code: `netmon/operations/` (service, registry,
sanitizer, export files), `netmon/api/operations.py`. Rows marked **[ops-sched]** are the "scheduled runs I configured"
option (approved by the owner: scheduled discovery profiles and scheduled reports, OFF by default; kept separable,
architecture § 18.10).

## [ops] `operations` (migration `0042`, provisional)

One row per user action, however many items it covers. A plain table in both database modes (small; never a
hypertable).

| Column | Type | Notes |
|---|---|---|
| `id` | bigint GENERATED ALWAYS AS IDENTITY PK | |
| `user_id` | integer NOT NULL, FK `users(id)` ON DELETE CASCADE | the owner: who started it ([ops-sched] or whose schedule it is). A deleted user's operations go with the user; their export files are removed by the orphan sweep |
| `kind` | text NOT NULL | registry key (api.md § Kinds); no CHECK, so a kind can be added without a migration; the service refuses unknown kinds |
| `origin` | text NOT NULL DEFAULT `'user'`, CHECK `origin IN ('user','schedule')` | [ops-sched] |
| `request_id` | uuid NULL | `POST /api/operations` idempotency key; NULL for the kinds started by their own endpoints |
| `params` | jsonb NOT NULL DEFAULT `'{}'` | **returned by the API**: only the kind's whitelisted keys (api.md § Kinds), scalars only, strings ≤ 200 chars. The service drops any other key before the insert (whitelist, not a blacklist) |
| `input` | jsonb NULL | **never returned by the API, never in a frame or log**: what "Run again" and the background handler need (ids, items, filter, profile id). Checked at start: no secret can be in it (only the kinds' validated request models, whose fields hold ids, names, levels, filters; `sensors.create_many` only allows `snmp_interface` / `snmp_disk`, whose configs hold no secret). Bounded by the request body limit |
| `target_type`, `target_id`, `target_name` | text NULL, bigint NULL, text NULL (≤ 200) | name snapshot at start |
| `state` | text NOT NULL, CHECK `state IN ('queued','running','succeeded','partial','failed','cancelled','interrupted')` | state machine below |
| `progress_done` | bigint NOT NULL DEFAULT 0 | |
| `progress_total` | bigint NULL | NULL = indeterminate |
| `counters` | jsonb NOT NULL DEFAULT `'{}'` | kind's keys → non-negative integers |
| `failures_total` | bigint NOT NULL DEFAULT 0 | exact |
| `failures_stored` | integer NOT NULL DEFAULT 0 | rows in `operation_failures` (≤ `operations_failure_details_max` at the time) |
| `results_total` | bigint NOT NULL DEFAULT 0 | exact number of per-item results (`template.apply`, `discovery.import`) |
| `results_stored` | integer NOT NULL DEFAULT 0 | rows in `operation_results` (≤ `operations_result_details_max` at the time) |
| `warnings` | jsonb NOT NULL DEFAULT `'[]'` | [ops] x [infra-S7] (1.9.0) `[{code, message, params}]` (api.md `OperationWarning`), ≤ 200 entries; known codes and their params only (`netmon.operations.sanitize.WARNING_PARAMS`), never a secret |
| `warnings_total` | integer NOT NULL DEFAULT 0 | every warning the kind reported (≥ the entries of `warnings`) |
| `error_code` | text NULL | api.md `OperationErrorCode`; CHECK on the listed values |
| `error` | text NULL | sanitized (architecture § 18.9), ≤ 1000 chars |
| `result_type`, `result_id`, `result_key` | text NULL, bigint NULL, text NULL (≤ 64) | the UI builds the route; a stored type, never a URL |
| `file_name` | text NULL (≤ 255) | export download name |
| `file_path` | text NULL | relative to `${NETMON_DATA_DIR}/exports/`, server-made (`<id>.<ext>`), never user input; never returned |
| `file_media_type` | text NULL | |
| `file_size` | bigint NULL | bytes, set when ready |
| `file_state` | text NULL, CHECK `file_state IN ('building','ready','expired','removed')` | NULL for non-export kinds |
| `file_expires_at` | timestamptz NULL | ready time + `exports_retention_hours` |
| `cancel_requested_at` | timestamptz NULL | |
| `created_at` | timestamptz NOT NULL DEFAULT now() | |
| `started_at` | timestamptz NULL | queued → running |
| `updated_at` | timestamptz NOT NULL DEFAULT now() | last progress / state write (not seen / dismiss) |
| `finished_at` | timestamptz NULL | NULL exactly while `state IN ('queued','running')` (CHECK `(finished_at IS NULL) = (state IN ('queued','running'))`) |
| `seen_at` | timestamptz NULL | only set when finished |
| `dismissed_at` | timestamptz NULL | only set when finished; also sets `seen_at` |

Indexes (all `IF NOT EXISTS`):

| Name | Definition | Used by |
|---|---|---|
| `ix_operations_user_active` | `(user_id, id DESC) WHERE finished_at IS NULL` | panel "running", summary counts, startup sweep |
| `ix_operations_user_finished` | `(user_id, finished_at DESC, id DESC) WHERE finished_at IS NOT NULL` | panel "finished", seen / dismiss by `finished_before` |
| `ix_operations_unseen` | `(user_id) WHERE finished_at IS NOT NULL AND seen_at IS NULL AND dismissed_at IS NULL` | summary (`unseen*` counts) |
| `ix_operations_user_id` | `(user_id, id DESC)` | history page |
| `ix_operations_finished` | `(finished_at) WHERE finished_at IS NOT NULL` | retention |
| `ix_operations_file_expiry` | `(file_expires_at) WHERE file_state = 'ready'` | export expiry |
| `ux_operations_request` | UNIQUE `(user_id, request_id) WHERE request_id IS NOT NULL` | idempotency |

## [ops] `operation_failures` (migration `0042`)

Per-item failure details, so one operation over 50 000 items stays one small `operations` row and the details page.

| Column | Type | Notes |
|---|---|---|
| `operation_id` | bigint NOT NULL, FK `operations(id)` ON DELETE CASCADE | |
| `seq` | integer NOT NULL | 1.. per operation; PK `(operation_id, seq)` |
| `item_type` | text NULL | `sensor`, `device`, `host`, `rule`, `group`, … |
| `item_id` | bigint NULL | |
| `item_name` | text NOT NULL (≤ 200) | name / address snapshot |
| `code` | text NOT NULL (≤ 64) | machine code |
| `message` | text NULL (≤ 500) | sanitized |

Written in batches by the flush loop (one multi-row INSERT per flush, `INSERT … SELECT FROM unnest(…)`). Only the first `operations_failure_details_max`
failures of an operation are stored; `failures_total` keeps counting.

## [ops] `operation_results` (migration `0042`)

Per-item **results** of the kinds whose old synchronous response listed every item (`template.apply`,
`discovery.import`; api.md § Item results gives the exact outcomes and `detail` keys). A sibling of
`operation_failures` with the same shape plus `outcome` and `detail`, so the failure code paths stay as they are.

| Column | Type | Notes |
|---|---|---|
| `operation_id` | bigint NOT NULL, FK `operations(id)` ON DELETE CASCADE | |
| `seq` | integer NOT NULL | 1.. per operation; PK `(operation_id, seq)` |
| `outcome` | text NOT NULL (≤ 32) | per kind (`created`, `skipped`, `removed`, `replaced`, `kept_important`, `failed`, `not_started`) |
| `item_type` | text NULL | `sensor`, `device`, `discovery_result` |
| `item_id` | bigint NULL | |
| `item_name` | text NOT NULL (≤ 200) | |
| `code` | text NULL (≤ 64) | |
| `message` | text NULL (≤ 500) | sanitized |
| `detail` | jsonb NOT NULL DEFAULT `'{}'` | only the kind's whitelisted keys (registry `result_detail_keys`); lists inside it are bounded (import `sensors_skipped` ≤ 200 with an exact `sensors_skipped_total`) |

Index: `ix_operation_results_outcome (operation_id, outcome, seq)` (the `outcome` filter). Written like the failures:
in memory until the flush loop, one multi-row INSERT per flush, the first `operations_result_details_max` per
operation; `results_total` keeps counting. Deleted with the operation (retention, user deletion).

## [ops] [ops-sched] Who configured a schedule (migration `0042`)

| Table | Column | Notes |
|---|---|---|
| `discovery_profiles` | `configured_by integer NULL` FK `users(id)` ON DELETE SET NULL | set by `POST /api/discovery/profiles` and by every `PATCH` that sends `schedule_enabled` or `schedule_every_hours`, to the caller |
| `reports` | `configured_by integer NULL` FK `users(id)` ON DELETE SET NULL | set by `POST /api/reports` and every `PATCH` that sends `schedule`, `weekday`, `month_day`, `send_time` or `enabled` |

NULL after the upgrade (there is no reliable source: the audit log can be OFF) until the schedule is saved again; such
runs are recorded for nobody. Not returned by the API (internal), not audited separately (the profile / report
update is audited as today).

## [ops] State machine

```
            start(state="queued")          start(state="running")
                 │                                 │
                 ▼          running()              ▼
             queued ─────────────────────────► running ──┬──► succeeded
                 │                                 │      ├──► partial      (failures_total > 0 and something done)
                 │ cancel / feature off / stop     │      ├──► failed
                 ▼                                 │      ├──► cancelled    (cancel requested by the owner)
     cancelled | failed | interrupted              │      └──► interrupted  (stop / restart)
                                                   ▼
                                     cancel_requested_at set (state stays running until the work stops)
```

- Allowed: `queued → running | cancelled | failed | interrupted`; `running → succeeded | partial | failed |
  cancelled | interrupted`. Terminal states never change again (the service ignores a second `finish`, with a
  WARNING log); `seen_at` / `dismissed_at` / `file_state` (`ready → expired | removed`) are the only later writes.
- `partial` vs `failed`: a kind that finishes with `failures_total > 0` is `partial` when at least one item
  succeeded (`progress_done - failures_total > 0`, or a kind counter says so), else `failed`. A whole-action
  failure (exception, timeout, budget) is `failed` with an `error_code`, whatever was done before; the counters
  still say what was done.
- `cancelled` only follows a cancel request; a subsystem that stops for another reason reports `failed` (with
  `feature_off`, `timeout`, …) or `interrupted`.
- While the service is stopping, a `finish("cancelled" | "failed")` of an operation without `cancel_requested_at`
  is stored as `interrupted` / `shutdown` (graceful stop cancels the discovery scan and the topology refresh
  internally: `discovery/runner.py:317-324`, `topology/refresh.py:201-202`; that must not read as "you cancelled
  it" or "it failed").

## [ops] What the service writes when

| Event | Write | Frame |
|---|---|---|
| `start` | INSERT (one statement, own transaction), awaited | `operation.update`, `operations.summary` |
| `running()`, `cancel` requested | UPDATE at once (the flush loop is woken) | `operation.update` at once (+ summary on state change) |
| `progress` / `fail_item` | memory only; the flush loop writes every dirty operation in **one** `UPDATE … FROM unnest(<one array per column>)` (same as `FROM (VALUES …)`, but a fixed 15 parameters for any number of rows) and the new failures in **one** INSERT every `operations_flush_interval_s` | throttled `operation.update` |
| `finish` | UPDATE (+ pending failures) awaited, 3 attempts (0.5 s, 1 s, 1.5 s apart, as `topology/refresh.py:210-218`); still failing: kept in memory and retried by every flush; a crash before it lands leaves the row unfinished → `interrupted` at the next start | `operation.update`, `operations.summary` at once |
| seen / dismiss | one UPDATE … WHERE user_id AND (ids \| finished_at <= ts, compared at the API's millisecond precision) | `operations.seen` / `operation.removed`, summary |
| startup sweep | `UPDATE operations SET state='interrupted', error_code='restart', finished_at=now(), file_state=CASE WHEN file_state='building' THEN NULL ELSE file_state END WHERE finished_at IS NULL` | none (no socket yet) |
| retention (hourly, `services/retention.py`) | `DELETE … WHERE finished_at < now() - operations_retention_days` in batches of 5 000 (failures cascade; files of deleted rows removed); expiry: `file_state='ready' AND file_expires_at < now()` → file deleted, `file_state='expired'` | none |

A crash loses at most the progress of the last `operations_flush_interval_s` and the failure details collected in it
(`failures_total` of an `interrupted` row may then be lower than what happened; the subsystem's own rows and the
audit log are complete).

## [ops] Settings keys

Rows of `settings`, code defaults until saved (no migration). Validated by `OperationsSettingsMixin`
(`netmon/schemas/operations.py`; the ranges in `netmon/services/settings_ops.py`), read by `rt.operations` at start and after every `PUT /api/settings`.

| Key | Type | Default | Notes and reason |
|---|---|---|---|
| `operations_retention_days` | int 1–3650 | `30` | owner decision 7. Finished operations and their failure details are deleted after this; running ones never. 30 matches `notification_log_retention_days`. Below 1 the panel could lose a result before the user saw it |
| `operations_flush_interval_s` | int 1–60 | `2` | how much live progress a crash can lose, against one batched UPDATE per interval whatever the item rate (discovery already writes its counters every 1 s). Above 60 a restarted server would show stale progress for minutes |
| `operations_frame_interval_ms` | int 100–10000 | `500` | WebSocket cost per running operation (one frame per interval per owner socket at most) against how live the bar looks. Below 100 ms a 200-operation burst would make thousands of frames per second |
| `operations_failure_details_max` | int 0–1000000 | `1000` | per-item failure text kept per operation (≈ 300 bytes each: 1 000 ≈ 300 KB). The count is always exact and the UI says "details of 1 000 of 4 210 failures"; nothing is dropped silently. `0` = counts only |
| `operations_result_details_max` | int 0–1000000 | `10000` | per-item results kept per operation (`template.apply`, `discovery.import`; ≈ 300 bytes each, an import item with skipped sensors up to ≈ 20 KB). 10 000 covers an apply on any switch and a large import in full; above it the count stays exact and the UI says "showing 10 000 of 25 000"; `0` = counts only |
| `operations_active_max_per_user` | int 0–100000 | `20` | owner decision (review R5, option A): one user (or one API token) cannot fill the export queue, the memory of live operations and the shared export disk quota so that other users' operations are refused. One action over thousands of items is ONE operation, so normal work is not limited by it. Counts the user's own `queued` + `running` rows with `origin = 'user'`; checked under a per-user transaction advisory lock (`pg_advisory_xact_lock(727031, user_id)`) in the INSERT's transaction, so two parallel starts cannot both pass at the limit. `0` = no limit |
| `operations_sensor_batch_size` | int 10–10000 | `1000` | sensors per transaction in the bulk sensor kinds and `sensors.create_many`: 1 000 is what the synchronous endpoints have run in one transaction since 1.3 (proven lock time and audit volume); smaller = shorter row locks against the poller, more commits |
| `sensor_bulk_sync_max` | int 1–100000 | `1000` | the former fixed `max_length=1000` (`schemas/__init__.py:381-398`, `schemas/noise.py:75`): one transaction inside one HTTP request must end before proxy timeouts (Caddy / browsers ≈ 60–300 s). The operation kinds have no ceiling |
| `tree_move_sync_max_devices` | int 1–1000000 | `5000` | the former `max_length=5000` (`schemas/__init__.py:205`): same reason (one request, one transaction, advisory lock 727004 held for its length) |
| `tree_move_sync_max_groups` | int 1–1000000 | `1000` | the former `max_length=1000` (`schemas/__init__.py:206`) |
| `discovery_import_sync_max_items` | int 1–100000 | `256` | the former `max_length=256` (`schemas/__init__.py:954`): the synchronous import also stops at `NETMON_IMPORT_BUDGET_S` (90 s, `discovery/importer.py:28`) and reports the rest as "retry"; more items in one request only produce more retries. The `discovery.import` kind has no ceiling and no overall budget |
| `discovery_keep_scans` | int 1–100000 | `200` | the former `KEEP_SCANS = 20` (`discovery/runner.py:36,714`). Owner decision: default 200, so "Open result" links in My operations stay valid for about 30 days of typical scanning (the operations themselves are kept `operations_retention_days`); lower it to save space: each scan keeps its results (one row per host found), so more scans = more rows. An upgrade therefore keeps more scans than 1.8.1 (nothing is deleted earlier than before). A scan pruned anyway shows "Result no longer kept" in the panel (`result.available: false`) |
| `existing_problems_notify_max` | int 0–1000000 | `10000` | the former `MAX_NOTIFY` (`services/existing_problems.py:46`): a protection against flooding the channels by mistake (on by default, `0` = off). Applies to the old endpoint and to the kind alike |
| `audit_export_direct_max_rows` | int 1000–10000000 | `100000` | the former `EXPORT_MAX_ROWS` (`services/audit.py:42`): the direct CSV streams, but through one request; above it the UI offers only the background export (the estimate says so), the API client gets `X-Netmon-Truncated` as before |
| `config_export_direct_max_devices` | int 1–10000 | `2000` | the former `EXPORT_MAX_DEVICES` (`api/configbackup.py:43`): the direct ZIP is built **in memory** (`api/configbackup.py` `export_zip`) before the first byte, so memory and the wait for the first byte grow with it (≈ devices × config size). [1.9.0] Built in memory; tested to 10 000 devices at ~75 KB each: peak +0.9–1.0 GB (RSS of the server process), first byte 11–12 s (2 000: +0.2 GB, 2.4 s; 50 000: +4.5 GB, 58 s, refused as the max). With larger configs it grows in proportion (10 000 × 300 KB: +3.3 GB, 46 s; 2 000 × 300 KB: +0.7 GB, 9 s), so sites with large configs keep the default 2 000. Above it use the background export (`export.config_zip`), which streams to disk. This key alone caps the direct ZIP, and the estimate's `direct_max` and `/api/operations/limits` report it. **[1.9.0]** The network line's `config_export_max_devices` (same default, range 1–10 000 000 with no measured basis) was folded into this key and removed; a stored row of it is ignored (`services/settings.py` `get_all` reads only known keys). |
| `assistant_export_direct_max_rows` | int 100–100000 | `5000` | the former `tables.EXPORT_MAX_ROWS` (`assistant/tables.py:30`): the tool result and the XLSX are built in memory within the 30 s `EXPORT_TIMEOUT_S` |
| `exports_assistant_max_rows` | int 1000–10000000 | `100000` | the background data table re-runs the tool with this row limit; the tool builds its result in memory (≈ 1 KB per row: 100 MB at the default), so it stays bounded; a capped file says "capped" exactly as today |
| `exports_assistant_timeout_s` | int 10–3600 | `300` | the tool re-run of a background data table; the direct path keeps 30 s |
| `exports_retention_hours` | int 1–8760 | `72` | export files are copies of data (configs may contain unmasked lines when masking is OFF): they should not stay on disk longer than needed. 72 h covers a weekend. The operation row stays (file "expired") |
| `exports_max_total_mb` | int 10–10000000 | `5120` | disk protection for the data directory (it also holds `secret.key`, templates, the setup token: a full disk breaks the server). Visible: the export fails with `export_space`, new ones answer `409 export_space`, the Settings card shows the use |
| `exports_min_free_mb` | int 0–10000000 | `1024` | same protection by free space on the volume (`shutil.disk_usage`), checked at start and every 16 MB written; `0` = off |
| `exports_concurrency` | int 1–16 | `2` | background exports read large tables; two at a time keep the database responsive for the poller; the rest wait `queued` (visible in the panel) |

Not a setting on purpose: the discovery import concurrency (8, `discovery/importer.py:27`) and the per-device apply
budget (120 s, `:29`) stay as they are (rates, not ceilings); the request body limit `NETMON_MAX_BODY_BYTES` stays
the bound of an id list (already a setting).

## [ops] Account preferences (`users.preferences`)

Whitelist entries in `netmon/services/preferences.py` (`PREFERENCES`), mirrored in `frontend/src/lib/prefs.ts`
`ACCOUNT_ONLY_PREF_KEYS` (born in the account: nothing to adopt from the browser).

| Key | Checker | UI default |
|---|---|---|
| `operations.toast` | `_enum("all", "failures", "off")` | `all` |
| `operations.toast_own_screen` | `_bool` | `false` |
| `exports.mode` | `_enum("direct", "background")` | `direct` |
| `operations.scheduled` [ops-sched] | `_bool` | `false` |

`operations.scheduled` is read by the server (the only one of these): at the start of a scheduled discovery profile
run or scheduled report run, from `configured_by`'s row (`preferences.clean`), once per run.

## [ops] Export files

`${NETMON_DATA_DIR}/exports/` (Docker `/data/exports`, Linux `/var/lib/netmon/exports`, Windows
`%ProgramData%\NetworkMonitor\exports`). Created by the service at start (mode `0700`; files `0600`, created with
`os.open(..., 0o600)` like `secret.key`; Windows: the data directory's ACL, which the installer restricts). Names
`<operation id>.<ext>`, written as `<id>.<ext>.part` and renamed when complete. The rows hold the truth: a file
without a `ready` / `building` row, and every `.part` at startup, is deleted (startup and every retention run).
Not backed up (`deploy/production/ops/backup.sh` excludes `./exports` like `./run`).

## [ops] Migration `0042` (provisional number)

File `backend/netmon/migrations/versions/0042_operations.py`, `revision = "0042"`, `down_revision = "0041"`
(`0041_infra_sharepoint`, the infra head). Was `0031` on 1.8.1's `0030` on the ops line; renumbered at the 1.9.0
integration of `infra` into `ops`, after the infra chain `0031`–`0041` (file name, `revision`, `down_revision`, and
this paragraph). Lineage markers (`netmon.db.migrate.LINEAGE_MARKERS`, slug `operations`): the tables `operations`,
`operation_failures`, `operation_results` and `discovery_profiles.configured_by` / `reports.configured_by` exist
exactly when the recorded revision reaches `0042`, so an ops test database stamped `0031` is refused at start-up
(§ [infra-F0] Migration numbering). **Provisional:** [infra-S8] `infra_custom_scripts` takes the next free number (1.10.0 takes `0043_aws_connections` and `0044_aws_inventory`; numbers are taken in the order migrations land, so the flow-log sources take the next free one when they land). The id is the only place the number appears in the
file; nothing else (tests, code) refers to it.

`upgrade()` (idempotent; plain SQL, the same in both database modes):
1. `CREATE TABLE IF NOT EXISTS operations (…)` with the CHECKs, then every index above with `IF NOT EXISTS`.
   `warnings` / `warnings_total` (1.9.0 integration) are in the CREATE and also `ADD COLUMN IF NOT EXISTS` (a
   database made by an earlier draft); no lineage marker of their own (the `operations` table marks `0042`).
2. `CREATE TABLE IF NOT EXISTS operation_failures (…)`, `CREATE TABLE IF NOT EXISTS operation_results (…)` and its
   index (migration 0042 is not released: changed in place).
3. [ops-sched] a separate statement list `SCHEDULED_UPGRADE`: `ALTER TABLE discovery_profiles ADD COLUMN IF NOT
   EXISTS configured_by …`, the same for `reports`.

`downgrade()`: [ops-sched] `SCHEDULED_DOWNGRADE` (drop the two columns), then `DROP TABLE IF EXISTS
operation_results`, `DROP TABLE IF EXISTS operation_failures`, `DROP TABLE IF EXISTS operations`. The export directory is left on disk (1.8.1 never reads it;
the operator may delete it).

Upgrade from 1.8.1: no data to convert; operations start empty. Nothing that ran before the upgrade appears.

---

# **[teams-T]** Teams, membership only (infrastructure line, slice T)

Design: infra-monitoring.md § 5.3 (owner decision D12) and scoped-permissions.md § 2.2, § 5, § 9.1. API:
[api.md § [teams-T]](api.md#teams-t-teams). Architecture and work breakdown: architecture.md § IT.1, § IT.4.2.
Migration `0031_infra_teams` (provisional number, data-model § [infra-F0] Migration numbering).

A **team** is a named set of users: members picked in NetworkMonitor (`local`), the members of one directory group
(`ldap`), or the users whose OIDC token carries one claim value (`oidc`). In this slice a team grants **nothing**:
it is used only to own and share dashboards ([dash-D1]). Roles, assignments and scopes come later with scoped
permissions, on top of these two tables, without migrating them.

## [teams-T] What of scoped-permissions § 9.1 is built now, and what waits

| § 9.1 object | Now (slice T) | Later (scoped permissions) |
|---|---|---|
| `teams` — every column exactly as § 9.1 | **created**, all columns. Used now: `name`, `description`, `source`, `directory_ref`, `directory_sid`, `last_directory_check_at`, `directory_missing`, timestamps | `outside_visibility` and `allowed_cidrs` are created with their § 9.1 defaults (`'inherit'`, `'{}'`) and are **dormant**: not in the API, never read by code. Scoped permissions starts using them with no DDL |
| `ux_teams_name` (unique `lower(name)`) | **created** | — |
| `team_members` — every column exactly as § 9.1 | **created** and used (`origin` `manual` / `directory`, `synced_at`) | — |
| directory membership refresh at login (§ 5) | **built** (LDAP / Kerberos / OIDC), only while `feature_user_teams_enabled` | the optional periodic sync (§ 5, "later") |
| DN + objectSid binding, "directory group not found" badge (§ 5, § 8.1) | **built** (`directory_sid`, `directory_missing`) | — |
| `roles`, `role_permissions`, `access_assignments`, `connection_profile_teams`, `notification_channel_teams` | **not created** | created by `00NN_scoped_access` with FKs to `teams(id)` |
| `users.scoped_only`, `users.outside_visibility`, `api_tokens.scope_*`, `reports.owner_user_id`, `alert_rules.scope_kind/scope_id` | **not created** | scoped permissions |
| login rule "member of any team is enough to sign in" (§ 5), `access` in `/me`, `scoped_only_feature_off` | **not built**: login still needs the admin / viewer group exactly as today | scoped permissions |
| settings `scoped_*`, `feature_scoped_access_enabled` | **not created** | scoped permissions; `scoped_access` will declare a dependency on `user_teams` (`422 feature_dependency` when `user_teams` is OFF) |

Rule for the later work: the scoped-permissions migration must not alter or rewrite `teams` / `team_members`; it
only adds tables and FKs. The scoped-permissions owner reviews this section (shared contract, infra-monitoring.md
§ 10.3).

## [teams-T] `teams`

| Column | Type | Constraints |
|---|---|---|
| id | integer | identity PK |
| name | varchar(128) | NOT NULL (trimmed, 1–128). Unique index `ux_teams_name ON teams (lower(name))` |
| description | text | NOT NULL DEFAULT '' (≤ 1000 characters, API-checked) |
| source | text | NOT NULL `CHECK (source IN ('local','ldap','oidc'))`. **Immutable** after create (API) |
| directory_ref | varchar(1024) | NULL. `ldap`: the group's DN; `oidc`: one value of the configured claim (the `groups` claim: an Entra group object id; the `roles` claim: an app-role value); NULL for `local`. API: required for `ldap` / `oidc`, must be NULL for `local` |
| directory_sid | varchar(184) | NULL. `ldap`: the group's `objectSid` (string form `S-1-5-…`) read when the team is saved or tested; `oidc`: NULL (the object id is `directory_ref` itself) |
| outside_visibility | text | NOT NULL DEFAULT `'inherit'` `CHECK (outside_visibility IN ('inherit','hidden','read_only'))` — **dormant** |
| allowed_cidrs | cidr[] | NOT NULL DEFAULT `'{}'` — **dormant** |
| last_directory_check_at | timestamptz | NULL — last time the group was resolved (save, test, or a member's login) |
| directory_missing | boolean | NOT NULL DEFAULT false — the DN did not resolve, or resolved to another `objectSid` than stored (renamed / reused group): the binding is suspended (no member is added or removed by logins) until an admin re-saves the team |
| created_at, updated_at | timestamptz | NOT NULL DEFAULT now() |

## [teams-T] `team_members`

| Column | Type | Constraints |
|---|---|---|
| team_id | integer | FK `teams.id` ON DELETE CASCADE |
| user_id | integer | FK `users.id` ON DELETE CASCADE |
| origin | text | NOT NULL `CHECK (origin IN ('manual','directory'))` |
| synced_at | timestamptz | NULL — `directory`: the login that last confirmed the membership |

PK `(team_id, user_id)`; index `ix_team_members_user (user_id)` (the "my teams" lookup on every dashboard list).

- `local` teams hold only `manual` rows. `ldap` / `oidc` teams hold only `directory` rows, written by logins;
  manual edits of a directory team are refused (`409 team_directory_managed`). Any user (local or directory) can be
  a manual member of a local team.
- A deactivated user (`users.is_active = false`) keeps his rows; he is not counted as a member anywhere (lists show
  him greyed). A deleted user's rows cascade.

## [teams-T] Membership refresh at login (only while `feature_user_teams_enabled`)

Runs inside the existing sign-in paths after the role decision, in the same database transaction that updates the
user row, so a sign-in never sees half a refresh. It never blocks a sign-in: any error is logged (no secrets), the
team keeps its previous members, and `last_directory_check_at` is not advanced.

| Sign-in path | How membership is decided | Where |
|---|---|---|
| LDAP password login | for each `ldap` team not `directory_missing`: the existing nested-membership test (`memberOf:1.2.840.113556.1.4.1941:=<DN>`, `auth/ldap.py` `_in_group`) on the **same connection and deadline** as the login; at most `teams_ldap_max_groups_per_login` teams per sign-in, in `id` order, rotating the start on each sign-in (`users.id + epoch-minute` mod n) so all teams are reached over successive logins | `auth/ldap.py` `authenticate_sync` (shared file) |
| Kerberos SSO | the same tests after `lookup_sync` | `auth/ldap.py` `lookup_sync` |
| OIDC | `source = 'oidc'` teams whose `directory_ref` is in the configured claim (`groups`: case-insensitive; `roles`: exact). Group overage (`_claim_names.groups`): **no change** to that user's OIDC memberships, one audit row `team.member_sync` with `{"overage": true}` | `auth/oidc.py` after `validate_claims` |
| Local password | no directory teams | — |

**Readings confirmed (T-B3) and the sign-in cost bound.** OIDC teams match the claim chosen by the existing
`role_source` setting (`groups` or `roles`), the same claim the role decision reads. With `role_source = groups` an
overage token is already refused by the role mapping (`oidc_group_overage`), so the "overage → no change + audit row"
path is reachable only with `roles` and is covered by unit tests of the pure function. Per LDAP team the refresh
costs **two** searches on the sign-in's connection (the membership test and a base search of the group for its
`objectSid`, to detect a renamed / reused group); `teams_ldap_max_groups_per_login` counts **teams** (so ≤ 2 × the
cap searches). **Latency bound:** the refresh runs inside the existing sign-in budget `min(3 × timeout_s + 2, 30)` s
and never extends it — when the deadline is reached the remaining teams are skipped for this sign-in (rotation
reaches them later) and the sign-in proceeds; with the feature OFF it costs nothing (no search).

Effect per (user, directory team): member now and not before → insert `origin = 'directory'`; member before and
not now → delete; unchanged → `synced_at = now`. One audit row `team.member_sync` per sign-in that changed anything
(actor = the user, `changes: {"added": [team ids], "removed": [team ids]}`). A team whose DN does not resolve at a
test → `directory_missing = true` (once; event-free; the Teams screen shows the badge).

## [teams-T] Settings keys (`GET/PUT /api/settings`, admin)

| Key | Type | Default | Reason / meaning |
|---|---|---|---|
| `feature_user_teams_enabled` | bool | **false** | the toggle (feature registry name `user_teams`) |
| `teams_ldap_max_groups_per_login` | int 1–1000 | 50 | each LDAP team is one directory search during a sign-in; the cap bounds the sign-in time. Teams beyond it are refreshed on later sign-ins (rotation above) |

**Why `user_teams`, not `teams`.** `feature_teams_enabled` was the 2b-3 toggle of the Microsoft Teams notification
channel; that channel became always available and upgraded installs may still hold a row `feature_teams_enabled =
true`, which every release ignores and never removes (§ [2b-3] above). Registering a feature named `teams` would read
that row and switch the feature **ON at upgrade**. So the feature is named **`user_teams`** (key
`feature_user_teams_enabled`); the old key is neither reused nor deleted (it stays ignored), and a test
(`tests/test_infra_off.py`) upgrades a database holding `feature_teams_enabled = true` and asserts `user_teams` is OFF.
The name also keeps the feature apart from the Teams *channel* in the UI: display name **"User teams"** /
**"צוותי משתמשים"** (Settings › Features and the Users page tab); help text "Group users into teams (by hand or from
directory groups) so teams can own and share dashboards. Not related to Microsoft Teams notifications; grants no
permissions." / "קיבוץ משתמשים לצוותים (ידנית או לפי קבוצות מהמדריך) כדי שצוותים יוכלו להחזיק ולשתף לוחות מחוונים.
אין קשר להתראות Microsoft Teams, ולא מעניק הרשאות.". Routes (`/api/teams*`), tables (`teams`, `team_members`),
audit actions (`team.*`) and the `config.changed` entity `team` keep their names (no collision there).

**Toggle OFF** (default, also after the upgrade): `/api/teams*` answer `409 feature_disabled`; no refresh at login
(membership is frozen as stored); the Teams tab is hidden. Stored teams and members are kept, and team dashboards
stay visible to their stored members ([dash-D1] Visibility). Turning it ON changes nothing until a team is created.

## [teams-T] Migration (`0031_infra_teams`)

`revision = "0031"`, `down_revision = "0030"` (main's `0030_dropped_sources`, 1.8.1; renumbered with main, data-model § [infra-F0] Migration numbering).
Plain DDL, identical in both DB modes, idempotent (`CREATE TABLE IF NOT EXISTS`, `CREATE … INDEX IF NOT EXISTS`).
No settings rows (code defaults). `downgrade()`: drops `team_members`, then `teams` (only if `dashboards` does not
exist, i.e. `0032` is already downgraded — Alembic order guarantees it).

---

# **[dash-D1]** Dashboard builder (infrastructure line, slice D1)

Design: infra-monitoring.md § 5 (decisions D7, D13, D14, D16, D19). API:
[api.md § [dash-D1]](api.md#dash-d1-dashboard-builder). Architecture, frontend contract and work breakdown:
architecture.md § IT.2, § IT.4.1. Migration `0032_infra_dashboards`.

D1 works on today's (network) sensors, devices and groups and needs nothing from [infra-F0]; the binding kinds
`view` and `template_sensor` and the variable type `binding` are **reserved** in D1 (accepted by the validator only
once F0 is merged, see § Definition) and specified in [infra-F0].

## [dash-D1] `dashboards`

| Column | Type | Constraints |
|---|---|---|
| id | integer | identity PK |
| name | varchar(128) | NOT NULL (trimmed, 1–128; any characters except control characters). **Not unique** (two "Servers" dashboards of two users, or a copy, are normal) |
| owner_user_id | integer | NULL, FK `users.id` ON DELETE CASCADE — set for a **personal** dashboard |
| team_id | integer | NULL, FK `teams.id` ON DELETE CASCADE — set for a **team** dashboard |
| builtin_key | varchar(48) | NULL, UNIQUE — `'overview'` for the shipped read-only Overview; no other value in D1 |
| shared_all | boolean | NOT NULL DEFAULT false — admin-set: readable by every signed-in user |
| team_can_edit | boolean | NOT NULL DEFAULT false — team dashboards: every member may edit (else only its creator and admins) |
| definition | jsonb | NOT NULL — the document below, ≤ `dashboards_definition_max_bytes` (JSON-encoded) |
| source | jsonb | NULL — provenance: `{"kind": "template", "template": "<id>", "template_version": 4, "dashboard": "<id>"}` (F0), `{"kind": "import", "file_name": "x.json", "imported_at": "…"}`, `{"kind": "duplicate", "dashboard_id": 7, "revision": 3}`; NULL for one built from scratch |
| revision | integer | NOT NULL DEFAULT 1, `CHECK (revision >= 1)`; +1 on every saved change of `name` or `definition` |
| created_by | integer | NULL, FK `users.id` ON DELETE SET NULL |
| updated_by | integer | NULL, FK `users.id` ON DELETE SET NULL |
| created_at, updated_at | timestamptz | NOT NULL DEFAULT now() |

Constraints and indexes:
- `ck_dashboards_owner CHECK (num_nonnulls(owner_user_id, team_id, builtin_key) = 1)`;
- `ck_dashboards_team_edit CHECK (NOT team_can_edit OR team_id IS NOT NULL)`;
- `ck_dashboards_builtin_flags CHECK (builtin_key IS NULL OR (NOT shared_all AND NOT team_can_edit))`;
- `ix_dashboards_owner (owner_user_id) WHERE owner_user_id IS NOT NULL`, `ix_dashboards_team (team_id) WHERE team_id
  IS NOT NULL`, `ix_dashboards_shared (id) WHERE shared_all`.

**The Overview row.** The migration inserts `(builtin_key 'overview', name 'Overview', definition = the code
constant)`. At every start the definition is **re-synced from code** (`netmon.dashboards.builtin.OVERVIEW`; only the
`definition` and `revision` change, `revision` +1 when it differs), so a release that changes today's home page ships
the matching Overview without a migration. The row is never deleted by the API (`409 dashboard_builtin`); its id is
install-specific and is found by `builtin_key`.

## [dash-D1] `dashboard_revisions`

| Column | Type | Constraints |
|---|---|---|
| dashboard_id | integer | FK `dashboards.id` ON DELETE CASCADE |
| revision | integer | NOT NULL |
| name | varchar(128) | NOT NULL — the name at that revision |
| definition | jsonb | NOT NULL |
| saved_by | integer | NULL, FK `users.id` ON DELETE SET NULL |
| saved_at | timestamptz | NOT NULL |

PK `(dashboard_id, revision)`. Every save writes the **new** state here in the same transaction (so the newest row
equals the dashboard), then deletes rows older than the newest `dashboards_revisions_kept`. A restore is a new save
whose definition is the old one (revision numbers only grow). Not written for the Overview.

## [dash-D1] `kiosk_screen_dashboards` and `kiosk_screens.rotation_s`

| Column | Type | Constraints |
|---|---|---|
| screen_id | integer | FK `kiosk_screens.id` ON DELETE CASCADE |
| position | smallint | NOT NULL, `CHECK (position >= 0)` |
| dashboard_id | integer | FK `dashboards.id` ON DELETE CASCADE |
| dwell_s | integer | NULL, `CHECK (dwell_s BETWEEN 10 AND 3600)` — NULL = the screen's `rotation_s` |

PK `(screen_id, position)`; index `ix_ksd_dashboard (dashboard_id)` (the "shown on kiosk screens" badge). The API
writes the whole list per screen (delete + insert, positions 0…n-1). A deleted dashboard cascades out of every
rotation; readers order by `position` and never rely on contiguity. At most `kiosk_rotation_max` rows per screen (API).

`kiosk_screens` gains `rotation_s integer NOT NULL DEFAULT 30 CHECK (rotation_s BETWEEN 10 AND 3600)`. **No rows for a
screen = today's fixed widgets** (`widgets`, unchanged). With rows, `widgets` is kept but not shown.

**[dash-D1] Owner decision 2026-12-03 — a dashboard taller than the screen** (migration `0034_infra_kiosk_display`,
provisional; `kiosk_screens` has no JSON options column, so these are plain columns):

| Column | Type | Constraints |
|---|---|---|
| display | text | NOT NULL DEFAULT `'fit'`, `CHECK (display IN ('fit','scroll'))` — `fit`: the kiosk scales the dashboard to fit the screen (never clipped); `scroll`: slow scroll down and back |
| viewport_w, viewport_h | integer | NULL — the CSS-pixel size the kiosk page last reported (`GET /api/kiosk/view?viewport=`); `CHECK` both NULL or both 100–20000. Written only while `dashboards` is ON and the screen has rotation rows |

`0034`: `revision = "0034"`, `down_revision = "0033"`; plain DDL, identical in both modes, idempotent (`ADD COLUMN IF
NOT EXISTS`, the viewport CHECK dropped and re-added); the upgrade changes no value (every screen `fit`, size
unknown). `downgrade()` drops the three columns.

## [dash-D1] Visibility and edit rights (one predicate, `netmon.dashboards.access`)

For user U (role `admin` or `viewer`; `T(U)` = the teams with a `team_members` row for U):

| | visible to U when | U may edit when | U may delete when |
|---|---|---|---|
| Overview (`builtin_key`) | always | never | never |
| personal (`owner_user_id = O`) | `O = U`, or `shared_all` | `O = U` | `O = U` |
| team (`team_id = T`) | `T ∈ T(U)`, or `shared_all`, or U is admin | U is admin, or (`T ∈ T(U)` and (`created_by = U` or `team_can_edit`)) | U is admin, or (`T ∈ T(U)` and `created_by = U`) |

- "Shared with everyone" makes a dashboard **readable** by every user and duplicable; it never grants edit.
- Admins do **not** see other users' personal dashboards (privacy); they see only counts in the user-delete dialog.
- Membership is evaluated at request time (a user removed from a team loses the team dashboards at once).
- With `feature_user_teams_enabled` OFF the stored membership is used as is (frozen), so team dashboards stay readable.
- **A dashboard never grants data** (infra-monitoring.md § 5.3): widget data is computed with the viewer's
  principal. Today that is "everything a signed-in user can read through the API" — so in D1 two viewers see the
  same data, and an admin's widget data differs only where the existing API reveals more to admins (nothing in the D1
  widget types: secrets are never part of widget data). The principal is an argument of every data function, so
  scoped permissions later filters there.

## [dash-D1] Definition document (`definition`, `"schema": 1`)

Validated by `netmon.dashboards.definition.validate(doc, ctx) -> Normalised` (pure; no database access; the
same function validates API writes, imports and template dashboards). Unknown keys anywhere → error. Every key below
is always present in the normalised form (defaults filled), so stored documents are uniform.

```json
{ "schema": 1,
  "variables": [ { "key": "dev", "type": "device", "label": {"en": "Device", "he": "התקן"},
                   "default": null, "filter": {"group_id": 4} } ],
  "widgets": [
    { "id": "w1", "type": "value", "x": 0, "y": 0, "w": 3, "h": 2,
      "title": null, "bind": {"sensor": {"sensor_id": 812, "channel": "latency_ms"}},
      "options": {"sparkline": true, "decimals": null} } ],
  "mobile": { "order": null, "heights": {} } }
```

### Top level

| Key | Type | Rule | Error code |
|---|---|---|---|
| `schema` | integer | `1` | `schema_unsupported` |
| `variables` | list | 0–`dashboards_max_variables` items | `too_many_variables` |
| `widgets` | list | 0–`dashboards_max_widgets` items; ids unique | `too_many_widgets`, `widget_id_duplicate` |
| `mobile` | object | below; default `{"order": null, "heights": {}}` | `invalid_value` |
| (whole document) | | JSON-encoded ≤ `dashboards_definition_max_bytes`; nesting ≤ 32 | `definition_too_large` |

### Variables

| Key | Type | Rule | Error code |
|---|---|---|---|
| `key` | string | `^[a-z][a-z0-9_]{0,15}$`, unique in the document | `invalid_value`, `variable_key_duplicate` |
| `type` | string | `device` \| `group`; `binding` only once [infra-F0] is merged | `variable_type_unknown` |
| `label` | string \| `{"en", "he"?}` | string 1–64 characters (free text, shown as is), or l10n object (`en` required, `he` defaults to `en`) | `invalid_value` |
| `default` | integer \| null | an id ≥ 0 of the variable's type, or null (the viewer must pick); `0` = an unresolved import reference, treated as null | `invalid_value` |
| `filter` | object | `device`: `{"group_id": int \| null}` (offer devices of this group and its subgroups); `group`: `{"parent_group_id": int \| null}`; `binding` (F0): `{"template": "<template id>"}` (required) | `invalid_value` |

The viewer's chosen values are an account preference (`dashvars.<dashboard id>`, § Preferences); the kiosk uses
`default`. An unset variable (no choice, no default) renders the widgets that use it as `misconfigured /
variable_unset` with a picker prompt.

### Widgets (common keys)

| Key | Type | Rule | Error code |
|---|---|---|---|
| `id` | string | `^[a-z0-9][a-z0-9_-]{0,31}$`, unique in the document (the client generates it; stable across saves) | `invalid_value`, `widget_id_duplicate` |
| `type` | string | one of `value`, `gauge`, `status_grid`, `status_list`, `table`, `chart`, `top_n`, `text`, `builtin` | `widget_type_unknown` |
| `x` | integer | 0–11 (column from the **start** edge: right in Hebrew, left in English) | `widget_out_of_grid` |
| `w` | integer | 1–12, `x + w ≤ 12` | `widget_out_of_grid` |
| `y` | integer | 0–9999 (row) | `widget_out_of_grid` |
| `h` | integer | 1–48 rows (one row = 48 px + gap, architecture § IT.2.6) | `widget_out_of_grid` |
| (layout) | | no two widgets overlap (`[x, x+w) × [y, y+h)` intersect) | `widget_overlap` (`details[].loc` names both) |
| `title` | null \| string \| `{"en","he"?}` | null = the automatic title (sensor / device name, block name); string 1–128; l10n as variables | `invalid_value` |
| `bind` | object \| null | exactly one binding kind (next table) allowed for the type; `null` only for `text` | `binding_missing`, `binding_not_allowed` |
| `options` | object | per type (table after next); unknown keys rejected; defaults filled | `invalid_value` |

The server stores widgets sorted by `(y, x)` (reading order). Saving moves nothing else: the client sends a
complete, non-overlapping layout.

### Bindings

`Scope` = `{"group_id": int}` (the group and all its subgroups) \| `{"device_id": int}` \| `{"var": "<key>"}` (the
variable's current value; a `device` variable gives a device scope, a `group` variable a group scope) \|
`{"binding_id": int}` (F0). A `var` that is not declared → `unknown_variable`; a binding variable where a
device/group is required → `variable_type_mismatch`.

| Kind | JSON | Fields | Allowed for types |
|---|---|---|---|
| `sensor` | `{"sensor": {"sensor_id": 812, "channel": "used_pct"}}` | `sensor_id` int ≥ 0 (`0` = an unresolved import reference, renders `not_found`; the same applies to every id in a binding or scope); `channel` string ≤ 64 or null (= the sensor type's primary channel) | `value`, `gauge` |
| `series` | `{"series": [{"sensor_id": 812, "channel": "in_bps"}, …]}` | 1–`dashboards_max_chart_series` items, each as `sensor`; duplicates rejected | `chart` |
| `selector` | `{"selector": {"of": "sensors", "scope": Scope \| null, "sensor_types": [], "name_regex": null, "status": [], "channel": null, "template": null}}` | `of` ∈ `sensors` \| `devices` \| `groups`; `scope` null = everything visible; `sensor_types` ≤ 16 registered types (`of: sensors` only); `name_regex` RE2 ≤ 200 characters, matched case-insensitively against the item name (`netmon.util.saferegex`); `status` ⊆ {`up`,`warning`,`down`,`unreachable`,`paused`,`unknown`} (empty = all); `channel` (sensors; required for `top_n` and for `chart` from a selector — missing → `missing_key`; `chart` with a selector also requires `options.top` — missing → `missing_key`); `template` (F0 only; sensors created by that template) | `status_grid`, `status_list`, `table`, `top_n`, `chart` (`of: sensors`, with `options.top`) |
| `builtin` | `{"builtin": {"block": "problems", "scope": null}}` | `block` from § Built-in blocks; `scope` null or `{"group_id"}` where the block supports it | `builtin` |
| `view` (F0) | `{"view": {"template": "exchange_org", "view": "db_copies", "scope": Scope}}` | [infra-F0] | `table`, `status_grid`, `status_list` |
| `template_sensor` (F0) | `{"template_sensor": {"template": "windows_server", "sensor": "memory", "channel": "used_pct", "scope": Scope}}` | [infra-F0] | `value`, `gauge`, `chart` |

Rules: references are ids inside the JSON (no foreign keys); validation never looks them up — a missing target is
a **render** state (`not_found`), so imports and deletions never make a save fail. `view` / `template_sensor` before
F0 is merged → `binding_not_allowed` (with `details[].msg` "needs infrastructure foundations"). **"Merged" means
task F0-06** (views engine): it sets `INFRA_BINDINGS_AVAILABLE = True`. Until then a dashboard copied from a template
(F0-11) is stored and opens; its `view` / `template_sensor` widgets render `unavailable / needs_infra` ("Needs the
infrastructure views — not available in this build yet"), and Edit, Duplicate and Export-then-import of that
dashboard are refused by the validator (`binding_not_allowed`); the UI disables Edit / Duplicate on it with that
reason. Nothing of this reaches a release: F0-06 lands before any infra slice is released.

### Options per type (all keys optional on input; defaults shown)

| Type | Options | Rules |
|---|---|---|
| `value` | `{"sparkline": true, "decimals": null}` | `decimals` 0–6 or null (unit default) |
| `gauge` | `{"min": null, "max": null}` | numbers or null; null `max` needs a `%` channel or a channel `down_max`/`warning_max` threshold (else render `misconfigured / gauge_needs_max`); `min < max` when both set |
| `status_grid` | `{"group_by": "none", "show_counts": true}` | `group_by` ∈ `none` \| `group` \| `device` (`of: sensors`) |
| `status_list` | `{"limit": 50, "include_acknowledged": true, "sort": "problems_first", "show": "all"}` | `limit` 1–200; `sort` ∈ `problems_first` \| `name` \| `since`; `show` ∈ `problems` \| `all` — **[dash-D1] owner decision 2026-12-03:** a new list shows problems only (the editor's new widget writes `"show": "problems"`; the user can choose `all`); the key **absent = `all`**, so every definition stored, exported or shipped before the key keeps showing every item (no data migration). Problems = `down`, `unreachable`, `warning` (not `unknown`, `paused`, `up`) |
| `table` | `{"columns": ["name","device","status","value","since"], "page_size": 25, "sort": {"col": "status", "dir": "desc"}}` | selector tables: `columns` ⊆ {`name`, `device`, `group`, `type`, `status`, `value`, `since`, `message`, `address`} (1–9, unique); `page_size` 25 \| 50 \| 100; view tables (F0): the view's columns |
| `chart` | `{"range": "24h", "top": null, "order": "desc", "stacked": false}` | `range` ∈ `1h` `6h` `24h` `7d` `30d` `90d`; `top` 1–`dashboards_max_chart_series` (required with a selector); `order` ∈ `desc` \| `asc` |
| `top_n` | `{"n": 10, "order": "desc"}` | `n` 1–25 |
| `text` | `{"markdown": ""}` | ≤ 4096 bytes UTF-8 (`text_too_long`); rendered with `markdown-it` with `html: false`, links `http(s)` only with `rel="noopener noreferrer"`, no images (architecture § IT.2.7) |
| `builtin` | `{}` | blocks have no options in D1 |

### `mobile` (phone layout, < 640 px)

`{"order": [widget ids] | null, "heights": {"<widget id>": 1–48}}`. `order` null = reading order `(y, x)`. When set
it must be a permutation of a subset of the widget ids (unknown ids → `invalid_value`); widgets missing from it are
appended in reading order **when rendering** (so a widget added on desktop appears on the phone); the stored `order`
is kept as the client sent it. `heights` overrides `h` on the phone only; entries of removed widgets are dropped on
save. Editing on a phone writes only `mobile`; editing on desktop
writes only `x, y, w, h` (architecture § IT.2.6).

### Validation error envelope

`422 validation_error` (api.md § Error format) with `details[]` items `{"loc": ["body", "definition", "widgets", 3,
"w"], "msg": "x + w must be at most 12", "code": "widget_out_of_grid"}`. `code` is new and additive (stable reason
codes from the tables above, plus `unknown_key`, `missing_key`, `invalid_value`, `regex_invalid`). All errors are
reported, at most 50 (first problems first).

## [dash-D1] Built-in blocks (`builtin` widget, `block` values)

Each block is today's component, extracted from `frontend/src/pages/Dashboard.tsx` (architecture § IT.2.5) and
reused unchanged by the old page and by the Overview.

| `block` | Today's element | Scope | Data source (session) | Kiosk |
|---|---|---|---|---|
| `home_header` | site picker, headline ("N need attention" / "All good"), subline | — | `GET /api/dashboard` + overview map scope | headline only (no picker) |
| `home_map` | overview map hero (and "Edit map" for admins) | site from the header | `GET /api/overview/map` (existing premium endpoint) | read-only |
| `quick_actions` | quick-action row | — | — | omitted |
| `status_counts` | counters | `group_id` optional | `GET /api/dashboard` (no scope) / batch data (scope) | yes |
| `maintenance_banner` | active maintenance banner | — | `GET /api/dashboard` | yes |
| `ai_incidents` | open AI-correlation incidents (feature `ai_correlation`) | — | existing component query | omitted |
| `problems` | problems list with severity chips and the `?rule=` filter | `group_id` optional | `GET /api/dashboard` (+ existing filtered queries) | yes (no chips) |
| `acknowledged` | acknowledged list | `group_id` optional | `GET /api/dashboard` | yes |
| `unreachable` | unreachable devices | `group_id` optional | `GET /api/dashboard` | yes |
| `screens_nav` | the "network" screen list | — | features | omitted |
| `recent_events` | recent events table | `group_id` optional | `GET /api/dashboard` | yes |
| `group_tiles` | top-level group tiles (kiosk widget today) | `group_id` optional | batch data | yes |
| `topology_map` | topology map (kiosk `map` widget today) | `group_id` optional | batch data | yes |

A block with a `group_id` scope reads from the batch data endpoint instead of `GET /api/dashboard` (which has no
scope); unscoped blocks on the Overview read exactly what today's page reads, so parity is by construction.

**The Overview definition** (`netmon.dashboards.builtin.OVERVIEW`, widgets in this order, all `builtin`, no
titles): `home_header` (0,0,12,3), `home_map` (0,3,12,8), `quick_actions` (0,11,12,2), `status_counts` (0,13,12,2),
`maintenance_banner` (0,15,12,1), `ai_incidents` (0,16,12,1), `problems` (0,17,6,6), `acknowledged` (0,23,6,3),
`unreachable` (0,26,6,3), `screens_nav` (6,17,6,12), `recent_events` (0,29,12,6) — `(x, y, w, h)`. Blocks that
render nothing today (no map, no maintenance, no incidents, no acknowledged, no unreachable) collapse to zero height
in view mode exactly as today (empty rows take no space: architecture § IT.2.6 "collapsible"). The Overview carries
an **explicit** `mobile.order` = the list above (today's phone order: the pure `(y, x)` order would put `screens_nav`
right after `problems`).

**How the Overview renders (decision 2026-12, replaces "the Overview is a grid"):** the unmodified built-in Overview
is **not** laid out by the dashboard grid. Wherever it is shown in a session (`/` and `/dashboards/<its id>`) its body
is today's page composition (`components/home/blocks` arranged exactly as `pages/Dashboard.tsx` does: same
breakpoints — two columns from 1024 px —, gaps, margins, no extra header), so turning `dashboards` ON does not change
the home page by a single pixel. At `/` nothing is added above it; at `/dashboards/<id>` the standard dashboard title
bar (name, "Duplicate to edit") is shown above the identical body. The definition above is used for "Duplicate to
edit" (the copy is a normal grid dashboard and so follows the grid rules of architecture § IT.2.6 — close to, but not
pixel-identical with, today's page) and by the kiosk (which renders blocks without controls on the grid).

## [dash-D1] Limits (settings keys; `GET/PUT /api/settings`, admin; code defaults, no rows)

Owner rule (a): no hard-coded ceilings. The code maximum in brackets protects memory and is stated in the settings
help.

| Key | Default (range) | Reason shown next to it |
|---|---|---|
| `dashboards_max_per_user` | 100 (1–10 000) | personal dashboards per account: bounds the list and storage per user |
| `dashboards_max_per_team` | 200 (1–10 000) | the same per team |
| `dashboards_max_widgets` | 60 (1–500) | each widget is a query in the batch data call; more widgets = slower dashboard |
| `dashboards_max_variables` | 3 (0–10) | each variable is a picker above the dashboard |
| `dashboards_max_chart_series` | 8 (1–50) | series per chart: readability and points per call |
| `dashboards_max_selector_items` | 2000 (10–100 000) | items one selector may resolve to; more are grouped / truncated with a count |
| `dashboards_data_budget_ms` | 3000 (500–30 000) | server time per data call; slower widgets return `pending` and are fetched by a second call |
| `dashboards_data_max_bytes` | 2 097 152 (262 144–16 777 216) | size of one data response |
| `dashboards_definition_max_bytes` | 262 144 (16 384–2 097 152) | size of one stored dashboard |
| `dashboards_revisions_kept` | 20 (1–200) | revisions kept per dashboard for "restore" |
| `dashboards_cache_s` | 5 (0–60) | server cache of a data response per (dashboard revision, variables, principal) |
| `dashboards_chart_max_points` | 2000 (100–20 000) | points per chart series after downsampling |
| `kiosk_rotation_max` | 20 (1–100) | dashboards in one kiosk rotation: a longer wall rotation is unreadable |
| `ws_subscription_max_ids` | 5000 (100–100 000) | ids one WebSocket may subscribe to (memory per socket); above it the socket falls back to unfiltered |

**Strict parsing** (every infrastructure-line settings key: these limits, `teams_ldap_max_groups_per_login`, the
[infra-F0] keys, the `feature_*` toggles of `dashboards` / `user_teams` / `infra_*`): an integer key accepts only a
JSON integer (not `true`, not `"5"`, not `1.5`) within its range; a boolean only `true` / `false`; anything else →
`422 validation_error` (`loc: ["body", "<key>"]`), nothing applied. The network line's existing keys keep their
current (lax) parsing — unchanged by the infra line.

Lowering a limit never deletes anything: existing dashboards over the new limit keep working and can be saved only
with fewer items (`409 dashboard_limit` / `422 too_many_widgets` name the limit and the setting).

## [dash-D1] Preferences (`users.preferences` whitelist, `netmon.services.preferences`)

| Key | Type | UI default (absent) | What |
|---|---|---|---|
| `dashboard.home` | `"overview"` \| integer id ≥ 1 | `"overview"` | the dashboard shown at `/` while the feature is ON. A dashboard that no longer exists or is no longer visible → the Overview, and the UI removes the key |
| `dashboard.order` | list of integer ids, ≤ 200, distinct | by name | order of the dashboard list / switcher; unknown ids ignored |
| `dashvars.<dashboard id>` (family; key pattern `^dashvars\.[1-9][0-9]{0,9}$`; **at most 30 such keys** per account, counted separately from the 30 `table.*` keys) | object `{"<var key>": integer id ≥ 1}` with 1–10 entries; var key `^[a-z][a-z0-9_]{0,15}$` (the definition's variable key pattern) | the variable's `default` | the viewer's chosen variable values. The server never evicts: a PATCH that would leave more than 30 keys → `422 validation_error`, nothing applied. **The UI evicts** (the frontend's 30-key eviction is confirmed): when adding a 31st key it sends, in the **same** PATCH, `null` for the key of the least recently opened dashboard (open order kept in memory for the session; keys of dashboards not opened this session first, lowest id first). Keys of deleted dashboards are left until evicted (harmless) |

These keys are accepted whatever the feature state (they are view options); the UI ignores them while OFF. All three
are added to `netmon.services.preferences` by task D1-B10 (`dashboard.home` and `dashboard.order` in `PREFERENCES`,
`dashvars` in `FAMILIES`), **append-only**: new entries at the end of each table, no existing key, checker or cap
changed (the whitelist is shared with the network line). Worst case added size: 30 × 10 entries ≈ 9 KiB, inside the
existing 32 KiB per-account cap, which stays the overall guard.
[infra-F0] adds one more key the same way (task IT-X3): `infra.server.tab`, a string `^[a-z][a-z0-9_-]{0,31}$` (the
server page's last chosen tab; an unknown id → the first tab).

## [dash-D1] Feature toggle

`feature_dashboards_enabled` (registry name `dashboards`), **OFF by default, also after the upgrade**.

| OFF (default) | ON |
|---|---|
| `/` renders today's `DashboardPage` (the unchanged component); no "Dashboards" menu entry | `/` renders the home dashboard (`dashboard.home`, default Overview) |
| `/api/dashboards*` → `409 feature_disabled` | API available |
| kiosk screens show their fixed widgets even if rotation rows exist; `PATCH /api/kiosk-screens/{id}` with `dashboards` / `rotation_s` / `display` → `409 feature_disabled` (other fields as today); the reported viewport is not written | rotation rows used |
| the WebSocket topics of § WebSocket are accepted (transport level; harmless) but the SPA never sends them | the SPA sends them from dashboard pages |
| data kept | — |

How OFF = today is tested: api.md § [dash-D1] "OFF is today" and architecture § IT.4.1 (D1-Q1).

## [dash-D1] Migration (`0032_infra_dashboards`)

`revision = "0032"`, `down_revision = "0031"`. Plain DDL, identical in both modes, idempotent. Creates the three
tables, the column, the indexes and constraints, inserts the Overview row if absent (definition from the code
constant at migration time; re-synced at start). `downgrade()` drops `kiosk_screen_dashboards`,
`kiosk_screens.rotation_s`, `dashboard_revisions`, `dashboards` (user-built dashboards are lost; the downgrade note in
production.md says so). No settings rows; the preference keys stay in `users.preferences` and are ignored by an older
release (its whitelist drops unknown keys on read).

---

# **[infra-F0]** Infrastructure foundations (infrastructure line, slice F0)

Design: infra-monitoring.md § 2.1, § 3, § 4, § 7.5, § 8, § 9 (owner decisions D2, D6, D10, D15, D18, D20). API:
[api.md § [infra-F0]](api.md#infra-f0-infrastructure-foundations). Architecture and work breakdown: architecture.md
§ IT.3, § IT.4.3. Migration `0033_infra_foundations`.

F0 ships the machinery and **one** real query kind (`http_get`, R1) so the machinery is exercised end to end on any
web server; the protocol kinds arrive with their slices (S1 `vsphere`, S2 `rest_get`, S3 `wmi_class` …). Every
table and column here is used by F0 code; `infra_relations` and `infra_objects` (design § 3.5, § 3.6) are created by
the S1 migration, the method-override columns (§ 2.10) by S3.

## [infra-F0] `devices.infra_kind`

`text NULL CHECK (infra_kind IN ('server','hypervisor','vm','storage','bmc','service'))`. NULL = a network device
(today's page layout). Set by the user (device form), or offered when binding a template whose `applies_to.infra_kind`
does not contain the device's current value (the bind dialog asks; never silent). Drives the server page layout
(architecture § IT.3.11). Shared contract: `Device` gains the field (api.md § [infra-F0] Type changes).

## [infra-F0] Sensor types (`sensors_type_check`, `SENSOR_TYPES_ORDER`)

Nine **binding-only** types are added, one per source (design § 3.1 (c)): `win_query`, `ssh_query`, `exporter`,
`vsphere`, `redfish`, `ipmi`, `storage_api`, `db_query`, `app_probe`. `SensorTypeDef` gains `binding_only: bool`
(true for these, false for all existing types) and `source: str | None`.

| Source (collector) | Sensor type | Kinds (slice) |
|---|---|---|
| `http` | `app_probe` | `http_get` (F0), `probe` (S6) |
| `synthetic` | `app_probe` | `synthetic` (F0; tests and the load harness only, never loadable from a library file unless `NETMON_LOAD_HARNESS=1`) |
| `winrm` | `win_query` | `wmi_class`, `perf_counter`, `event_log`, `wmi_method_read`, `service_state`, `process` (S3) |
| `psrp` | `win_query` | `mgmt_cmdlet` (S6b) |
| `vsphere` | `vsphere` | `vsphere` (S1) |
| `storage_api` | `storage_api` | `rest_get` (S2) |
| `db` | `db_query` | `sql_query` (S5) |
| `ldap` | `app_probe` | `ldap_read` (S6) |
| `ssh` | `ssh_query` | `ssh_command` (later) |
| `exporter` | `exporter` | `exporter_metric` (later) |
| `redfish` | `redfish` | `redfish` (later) |
| `ipmi` | `ipmi` | (later) |

- Sensor `config` of these types: `{"binding_id": int, "query": "<query id>", "sensor": "<template sensor id>" |
  null, "set": "<set id>" | null, "instance": "<instance key>" | null, "rollup": "<rollup id>" | null}` — exactly one
  of `sensor` / `set`+`instance` / `rollup`; or `{"binding_id": null, "query": "collector.status", "source":
  "<source>"}` for the collection-status sensor (§ Collection status); or, after an unbind with "keep" / "pause"
  (api.md § [infra-F0] Unbind choices), `{"binding_id": null, "detached_snapshot": {"source", "query": <the frozen
  query>, "sensor" | "rollup" | "set"+"instance", "params"}}` — a **detached** sensor, still collected, no longer
  following upgrades or syncs. Channels are created from the binding's snapshot. `origin = 'template:<template id>'` (existing column).
- `POST /api/sensors` with a binding-only type → `422 binding_only_sensor_type`; `PATCH` may change only `name`,
  `interval_s`, `paused`, `enabled`, channel thresholds, `impact`, the noise overrides (as for any sensor); a change of
  `config` or `type` → `422 binding_only_sensor_type`.
- Every migration that adds a sensor type rewrites `sensors_type_check` with the **full** list (the merge rule of
  infra-monitoring.md § 10.3: the line that merges second includes the other's types; `tests/test_sensor_types_check.py`
  compares the CHECK with `SENSOR_TYPES_ORDER`).

## [infra-F0] Event kinds (`events_kind_check`, append-only)

| kind | Written when | `message` example |
|---|---|---|
| `infra_sync` | an instance-set sync added ≥ 6 or removed / paused any instances, or hit its cap | `Instance sync on SRV1 (Windows services): 12 added, 1 no longer present` |
| `infra_collection` | a (device, source) collection changed state ok ↔ failed, or entered / left back-off | `WinRM collection failed on SRV1: authentication failed (paused 1 h to avoid locking the account)` |
| `infra_attr_change` | an attribute with `track: event` changed (debounced, § Instance sets) | `DB03: mounted_on EX1 → EX2` — **[infra-owner] l10n (68b24b14):** stored in English like every message; the API adds `Event.message_l10n` (en / he) parsed from it at read time (api.md § [infra-F0] Type changes); nothing stored |
| `infra_binding_version` | a binding's detected product version changed, or variants switched | `SQL Server on DB1 is now 16.0.4135 (was 16.0.4125); 3 queries switched variant` |

All carry `device_id`; `sensor_id` where one sensor is concerned. Visible to viewers like other events. **[infra-owner] leftovers:** every infra kind (these four, `infra_object_change` and `infra_vendor_event`) is written from the en / he templates of `netmon/infra/event_texts.py` (the stored message is the `en` text, unchanged) and gets `Event.message_l10n` the same way; nothing stored.

## [infra-F0] `template_bindings`

| Column | Type | Constraints |
|---|---|---|
| id | integer | identity PK |
| device_id | integer | NOT NULL FK `devices.id` ON DELETE CASCADE |
| template_id | varchar(32) | NOT NULL (`^[a-z][a-z0-9_]{1,31}$`) |
| template_version | integer | NOT NULL ≥ 1 — the version of the snapshot |
| template_source | text | NOT NULL `CHECK (template_source IN ('builtin','user'))` |
| instance_key | varchar(128) | NOT NULL DEFAULT '' — the value of the template's `instance_param` (e.g. a SQL named instance); '' when the template has none |
| params | jsonb | NOT NULL DEFAULT '{}' — validated against the template's `params` |
| resolved | jsonb | NOT NULL — the **snapshot**: the template's queries (after `variants` filtering by nothing: all variants kept), sensors, sets, rollups, views and dashboards as bound, with `params` substituted; ≤ `infra_binding_snapshot_max_bytes` |
| resolved_digest | char(64) | NOT NULL — SHA-256 of the canonical JSON of the template file's normalised form at bind / upgrade |
| detected_version | varchar(64) | NULL |
| detected_facts | jsonb | NULL — `{"edition": …, "platform": …}` from the version probe |
| detected_at | timestamptz | NULL |
| version_status | text | NULL `CHECK (version_status IN ('supported','best_effort','newer','unknown'))` |
| variant_choice | jsonb | NOT NULL DEFAULT '{}' — `{"<query id>": <variant index> | null}` for the detected version (null = no variant matches: "not supported on <version>") |
| state | text | NOT NULL DEFAULT 'active' `CHECK (state IN ('active','paused'))` |
| skipped_version | integer | NULL — the newer template version the user chose to skip (the "update available" badge hides until a still newer one) |
| created_by | integer | NULL FK `users.id` ON DELETE SET NULL |
| created_at, updated_at | timestamptz | NOT NULL DEFAULT now() |

`ux_template_bindings (device_id, template_id, instance_key)`; `ix_template_bindings_template (template_id)`.

- **The collector reads `resolved`, never the template registry** (design § 4.8). A template file that changes or
  disappears changes nothing until an upgrade is applied.
- A binding of a template whose `requires.feature` is OFF is kept and not collected; its sensors read `unknown`
  "Feature off: <feature>". **Ratified (27998b8):** this holds also when the toggle that goes OFF is the **last**
  infra area: the collector stops first (its writer flushes the results still queued, which would otherwise
  overwrite the mark) and then marks every binding sensor, and every collection-status sensor whose source no
  active binding collects, `unknown` "Feature off: <feature>".
- **Readings confirmed (F0-07a / F0-07b):** the snapshot also stores `source_template` (the normalised template as
  bound, params **not** substituted), so a params change re-resolves from it and an upgrade diffs against what was
  bound; a bind and a params change re-run the version probe; `409 binding_exists` also answers a dry run; with an
  unknown version the variant without a version condition is used, else the newest variant; upgrades never delete
  sensors (unfed ones are paused, user-edited thresholds kept unless `take_new_defaults`); an upgrade item whose new
  form only adds is listed as `changed`, and the preview's `only_adds` is true when every change is additive.
- **Ratified (IT-X8, 5713bc3):** `UpgradePreview.only_adds` is `false` when any param is removed, when a kept value
  no longer validates under the new definition, or when an added param needs a value; an added param **with** a
  default keeps `only_adds` true (auto-upgrade applies it with the default). None of the others is "only adds".
- **Correction (state `paused`):** pausing a binding makes the collector skip it and does **not** pause its sensors
  (resuming restores them as they were; only the unbind choice "pause" pauses sensors) — but its sensors must not
  show stale values as current: while the binding is paused they read `unknown` "Template binding paused" (no
  alerts: `unknown` never alerts) unless a sensor is individually paused. Task IT-X8 (B2).
- **`version_status` refinements:** `best_effort` also for a version that lies between two supported ranges (it is
  not in any of them and not newer than all); `unknown` when the template has a probe but no `supported_versions`.

## [infra-F0] `infra_instance_sets`

One row per (binding, instance set declared by the template).

| Column | Type | Constraints |
|---|---|---|
| id | integer | identity PK |
| binding_id | integer | NOT NULL FK `template_bindings.id` ON DELETE CASCADE |
| device_id | integer | NOT NULL FK `devices.id` ON DELETE CASCADE (denormalised for lookups) |
| set_key | varchar(32) | NOT NULL — the template set id; `UNIQUE (binding_id, set_key)` |
| auto_add | text | NOT NULL DEFAULT 'rules' `CHECK (auto_add IN ('off','rules'))` |
| rules | jsonb | NULL — the user's own auto-add rule lists (same grammar as the template's `auto_add`); NULL = the template's |
| exclude | jsonb | NULL — the user's exclude rules; NULL = the template's |
| max_instances | integer | NOT NULL — the template's `max`, adjustable 1–`infra_set_max_instances` |
| missing_policy | text | NOT NULL `CHECK (missing_policy IN ('alert','warning','pause_after_days'))` |
| missing_days | smallint | NOT NULL DEFAULT 7 `CHECK (missing_days BETWEEN 1 AND 365)` |
| sync_interval_s | integer | NOT NULL DEFAULT 3600 `CHECK (sync_interval_s BETWEEN 600 AND 86400)` |
| last_sync_at | timestamptz | NULL |
| last_sync_result | jsonb | NULL — `{"added": n, "removed": n, "paused": n, "capped": n, "error": null | "…"}` |
| capped | boolean | NOT NULL DEFAULT false — the last sync found more matching instances than `max_instances` |

## [infra-F0] `infra_instances`

| Column | Type | Constraints |
|---|---|---|
| id | bigint | identity PK |
| set_id | integer | NOT NULL FK `infra_instance_sets.id` ON DELETE CASCADE |
| key | varchar(256) | NOT NULL — stable instance key (service name, volume GUID, VM moref …); `UNIQUE (set_id, key)` |
| label | varchar(256) | NOT NULL |
| attributes | jsonb | NOT NULL DEFAULT '{}' — ≤ 16 declared fields, each value a string ≤ 256 characters, number or boolean; row ≤ 4 KiB |
| present | boolean | NOT NULL DEFAULT true |
| first_seen, last_seen | timestamptz | NOT NULL |
| missing_since | timestamptz | NULL — set when `present` goes false |
| monitor | text | NOT NULL DEFAULT 'auto' `CHECK (monitor IN ('auto','on','off'))` — `on`: the user forced a sensor; `off`: "never add" |
| sensor_id | integer | NULL FK `sensors.id` ON DELETE SET NULL; index |

**Attribute refresh at every collection** of the set's query (design § 4.5): the collector result's rows are
compared with the stored ones in memory; only rows whose `label`, `attributes` or `present` changed are written, in
**one** batched `UPDATE … FROM unnest(<arrays>)` per write batch (no per-row statements; arrays rather than
`VALUES` so the statement has the same few parameters for any row count and never meets the driver's parameter limit); `last_seen` is written at most once
per `sync_interval_s` per row (otherwise every collection would rewrite every row). New keys and disappeared keys
are **not** acted on by the attribute refresh: they wait for the sync (below).

**Sync** (every `sync_interval_s`, at bind and on "sync now"; also as soon as an answer has instances while the set has none stored — an empty or failed first answer no longer holds a set back a whole interval, 2026-12-08; design § 3.4 rules 1–6, normative): new matching keys
up to `max_instances` get a sensor (`monitor = 'auto'`, rules matched) or a row only (attributes-only sets, or not
matching); more than `max_instances` → the rest are rows without sensors and `capped = true` with one warning on the
set; ≥ 6 additions in one sync → one `infra_sync` event (never one per instance); keys absent → `present = false`,
`missing_since = now`, sensor per `missing_policy` (`alert`: down "Instance no longer present"; `warning`; or
`pause_after_days`: down for `missing_days`, then paused with an `infra_sync` event); **never deleted
automatically**. A query that returns **zero rows where it returned rows before**, or fails, is a collection failure
(§ Collection status), not "all instances missing". Every automatic change is audited with actor `system`.

`track: event` attributes: a change writes `infra_attr_change` after it has been stable for one more collection
(debounce); more than 3 changes of one attribute in 1 h are collapsed into one event "changed N times" (the 1.7.0
flapping pattern).

**Readings confirmed (F0-05, 5b465c6).**
- Whole set gone = the query's **raw** row count is zero while present instances are stored; an answer truncated at
  `infra_query_max_rows` marks nothing missing and `last_sync_result.error` says so. In both cases `last_sync_at` is
  not advanced, so the sync is retried at the next collection (visible on the set, never silent).
- Rule 2 "grace of one interval": the first result of a **new** instance sensor that is `down` is stored as
  `unknown` "New instance, confirming at the next collection"; from then on the normal noise debounce applies.
- Cap: every instance that has a sensor counts (also `monitor = on` ones); a stored row with `monitor = auto` and no
  sensor gets one at a later sync when room appears (a larger `max_instances`, changed rules). The `infra_sync` cap
  event is written only when the cap is **newly** hit or more instances are capped than at the last sync — the set's
  `capped` flag and `counts` keep showing it at every read, so repeating the event would add noise, not information.
- Missing policies: `alert` → `down`, `warning` → `warning`, `pause_after_days` → `down`, then paused after
  `missing_days` (flagged in the sensor's state as paused by the sync); an instance that comes back resumes **only**
  a sensor paused that way (a user's pause is kept). Missing rows are never deleted.
- Rollups are computed over the set's **instances** (duplicate keys, rows without key and excluded rows are not
  instances); their rows carry `key`, `label`, the attributes and `channel.<key>` of the instance sensors evaluated in
  the same batch; a paused instance sensor contributes no channel value.
- Instance sensor names are written in the language of the account that created the binding (`en` when that account
  no longer exists); a label change renames the sensor only while its name equals the template's name for the old
  label in `en` or `he` (a user's rename is never overwritten, rule 5).
- "Sync now" sets `last_sync_at = NULL` and asks the collector for an immediate collection; the sync always runs in
  the batch writer, never in the request. `monitor: on` for an instance of an attributes-only set (no `sensor:`
  defined) → `409 conflict`.

**Correction (`track: event` across a restart; task IT-X15, backend 1).** The debounce / collapse tracker lives in
memory (kept: persisting it would add a write per collection for a rare case). A **pending** change survives a
restart by itself (the stored value is still the old one, so it is detected again). An **open collapse episode** must
not be lost silently, so:
- when an attribute's changes start being collapsed (the 4th confirmed change within 1 h), **one** event is written
  at once: "changing often: N changes in the last hour, now X; further changes are summarised" — so the episode is on
  record before anything is suppressed; the closing "changed N times in the last hour, now X" follows when the
  attribute has been quiet for 1 h, as before (at most two events per episode instead of one);
- a graceful stop writes the closing event of every open episode that suppressed a change;
- after an unclean stop only the closing count of an open episode is lost; its opening event is on record and the
  instance's stored attribute is current. The contract states this; nothing else is dropped.
**Ratified as built (IT-X15, d5ab0c5):** event texts "<label>: <field> changing often: 4 changes in the last hour,
now X; further changes are summarised" (opening) and "… changed N times in the last hour, now X" (closing); a
graceful stop closes only episodes that suppressed a change (count above the opening count) — an episode with
nothing suppressed has said everything in its opening event; an instance removed meanwhile → the event is written
without a device, never dropped; a restart counts the next changes afresh (no duplicate opening). **The stop-hook
reading is interim:** `ResultWriter.stop()` calls the episode flush only when `rt.infra_collector.writer is writer
and not running`, because the queue-resize path of `InfraCollector.load_settings` also stops a writer. That identity
test is fragile (any future path that stops the collector's writer while not running would close episodes); task
**IT-X24** replaces it with an explicit `stop(final: bool)` (final only from `InfraCollector.end()`), now that
F0-09's changes to `infra/collector/runtime.py` have landed. Whether two events per episode are wanted is on the
owner list (architecture § IT.4.5).

## [infra-F0] Rollups

A rollup is an ordinary sensor (`config.rollup`) whose channels are computed over the current rows of one set at every
collection of the set's query: `count`, `count_where`, `sum`, `min`, `max` (over `attributes` fields or the
instances' sensor channel values), with thresholds like any channel. Its status message lists up to 10 matching
labels ("Stopped: Spooler, W3SVC, +3 more"); a row that names its object (`entity_name`, the vCenter `alarms` set)
is listed as "label (object)" ("Red: Host storage connectivity (esx1), Host storage connectivity (esx2)"), so the same
alarm on several objects stays readable (ESXi finding 3). Thresholds, alert rules, grouping and maintenance apply (D6).

## [infra-F0] `node_credentials`

Manual credentials of the kinds registered after 1.6.0 (design § 3.7, "recommended deviation"), instead of a node
column per kind. `snmp` / `ssh` keep their node columns unchanged.

| Column | Type | Constraints |
|---|---|---|
| id | integer | identity PK |
| kind | text | NOT NULL `CHECK (kind ~ '^[a-z][a-z0-9_]{1,31}$')`, a registered kind with `node_table = True` (API) |
| group_id | integer | NULL FK `groups.id` ON DELETE CASCADE |
| device_id | integer | NULL FK `devices.id` ON DELETE CASCADE |
| data | jsonb | NOT NULL — the stored form of the kind (secrets sealed with owner `node_credential:<id>`, AAD `netmon/secret/node_credential:<id>/<field>`; inserted without secrets, sealed after the flush, as profiles) |
| created_at, updated_at | timestamptz | NOT NULL DEFAULT now() |

`CHECK (num_nonnulls(group_id, device_id) = 1)`; `UNIQUE (group_id, kind)`, `UNIQUE (device_id, kind)`. The
assignment table ([profiles]) is unchanged and decides mode `profile`; a `node_credentials` row is the manual data
(active when no assignment row exists, dormant behind one — the Q2 rule). The resolver reads the node column for
`snmp` / `ssh` and this table for other kinds; `netmon secrets rekey` and `transform_all` cover it.

F0 registers one kind, **`http_api`**: `{"auth": "none" | "basic" | "bearer", "username": str | null, "password":
secret | null, "token": secret | null, "verify_tls": true, "ca_pem": str | null, "pinned_sha256": str | null}` — used
by `http_get` (and by S2's `rest_get` login style `basic`). **TLS for `http_get`** (task F0-08): verification comes
from the device's effective `http_api` credential: `verify_tls` (default **true**) with the system trust store
(`netmon.tlsutil`) plus `ca_pem` when set; `verify_tls: false` is accepted only together with `pinned_sha256` (the
certificate's SHA-256 fingerprint, offered by the connection test's "pin this certificate"), else `422` — protection
ON, off switch per credential with a pin (design § 8.8). No credential resolves → verification ON with the system
trust store, no authentication. Test: one `GET /` (or the template's probe path) on the target with the credentials,
steps `connect`, `tls`, `auth`, reported like the SSH test; nothing stored.

## [infra-F0] `infra_collection_state` and `infra_credential_backoff`

`infra_collection_state` — one row per (device, source) that has bindings:

| Column | Type | Constraints |
|---|---|---|
| device_id | integer | FK `devices.id` ON DELETE CASCADE |
| source | text | NOT NULL |
| state | text | NOT NULL `CHECK (state IN ('ok','failed','backoff','disabled'))` |
| last_success_at, last_attempt_at | timestamptz | NULL |
| error_step | text | NULL — `resolve`, `connect`, `tls`, `auth`, `query`, `parse` |
| error_class | text | NULL — `timeout`, `refused`, `auth_failed`, `no_credentials`, `access_denied`, `not_present`, `tls`, `protocol`, `internal`; [infra-S1] `not_installed` (the collector's library is missing, architecture § IT.6.1; never counts for back-off), `excess_privileges` |
| error | text | NULL — sanitised (≤ 300 characters; no secrets; usernames kept, passwords never) |
| auth_failures | smallint | NOT NULL DEFAULT 0 — consecutive |
| backoff_until | timestamptz | NULL |
| credential_ref | varchar(64) | NULL — `profile:<id>` \| `node:<id>` \| `snmp-node:<id>` …: which credential the last attempt used (never the secret) |

PK `(device_id, source)`.

`infra_credential_backoff` — the cross-target pause (design § 8.6):

| Column | Type | Constraints |
|---|---|---|
| credential_ref | varchar(64) | PK |
| paused_until | timestamptz | NOT NULL |
| failed_targets | integer | NOT NULL |
| since | timestamptz | NOT NULL |

Rules (normative; settings below): after `infra_auth_backoff_failures` (2) consecutive authentication failures for
one (credential, device) the pair backs off `infra_auth_backoff_initial_s` (3600), doubling up to
`infra_auth_backoff_max_s` (86 400); one credential failing on more than `infra_auth_backoff_targets` (5) devices within
`infra_auth_backoff_window_s` (600) is paused **everywhere** (row above) for `infra_auth_backoff_initial_s`. A profile
or node-credential edit, or "retry now", clears both for that credential. Only authentication failures count
(`error_class = 'auth_failed'`); timeouts never back off. Protection **ON** by default (`infra_auth_backoff_enabled`).

## [infra-F0] Collection status sensor (design § 7.5)

One sensor per (device, source) with bindings, created with the first binding of that source and deleted with the
last (after asking, like every unbind). Type = the source's type, `config = {"binding_id": null, "query":
"collector.status", "source": …}`, channels `ok` (1/0) and `duration_ms`; status `down` with the real cause when the
collection fails ("WinRM authentication failed — paused 1 h to avoid locking the account"). When a collection fails
as a whole, the member sensors of that (device, source) are set:
- with per-device grouping effective for the device ([grouping]): `down` with the same message (grouping turns them
  into one "MULTIPLE PROBLEMS — <cause>" message);
- otherwise: `unknown` "No data: collection failed" when `infra_unknown_on_collection_failure` (ON, protection), so
  only the collection-status sensor alerts; `down` when it is OFF.

**One failing query never puts an unrelated sensor in error (ONTAP 9.12.1P5 round, finding 7, 2026-12-07).** "Fails
as a whole" applies only to the sensors whose query has no answer in the result or failed with it. A sensor whose
query answered `ok` in the same result (run in the job, or served from the collector cache) is evaluated on its own
rows. And a job whose run queries all failed while cached ones answered is `partial`, not `failed` (the collection
state and the status sensor read "Some queries failed: …"). Before, a job that ran only EMS (every other ONTAP query
was still cached) failed with EMS's 400 and the cached `about` result was written as "No data: collection failed
(<EMS's error>)" on the Cluster sensor.

**Ratified as built (F0-08, 3ec31b9):** grouping is "in effect" per device exactly as [grouping] decides it (it is ON
by default, so the common case is `down` + one grouped message; tests of the `unknown` branch turn grouping off for
the device). Back-off counts only `auth_failed` (never timeouts or `no_credentials`); the global pause counts the
credential's collection-state rows with an authentication failure attempted within `infra_auth_backoff_window_s`.

**When nothing of the source is collected (ratified 2e54e4d, completed here; tests: IT-X23).** The status sensor of
a (device, source) reports the collections of what is actually collected there: the **active** bindings of that
source whose feature is ON, and the detached sensors of that source (§ Unbind choices). A paused binding's queries
are not run, so they are never "failed". When **nothing** of that (device, source) is collected:
- no binding of the source has its template's feature ON (another infra area being ON) → `unknown` "Feature off:
  <feature>" (several features: their ids sorted, joined with ", ") — **confirmed**: the same reason the binding's
  own sensors show, and turning the feature on is the one action that helps;
- otherwise (features ON, every binding paused) → `unknown` "Template binding paused".
`unknown` never alerts; the next collection after a resume / feature ON restores the real status. The example
message above ("paused 1 h") is the text at the moment the pause starts: every text naming a pause states the time
**remaining** when it is produced (api.md § [infra-F0] "Ratified at the F0 completion pass"); the localised form is
`CollectionState.error_l10n`. The status sensor's own `status_message` is a network-line column and stays English
(api.md "Server-written texts").

## [infra-F0] Lag measurement, visible degradation, back-pressure (product rule (a))

| Measurement / behaviour | Where | Contract |
|---|---|---|
| **Lag** per sensor run = actual start − scheduled start | poller scheduler (shared code, measurement only) | kept in memory per sensor (EWMA, α = 0.2) and as a histogram per minute (p50 / p95 / max); never written per run |
| **Monitoring load** | `netmon.infra.load`; System health page; `GET /api/infra/load` | lag p95, runs per second, result-queue depth, write rate and `write_failures` (always 0 unless reported). **Deviation from design § 3.9:** not a "built-in sensor" — a sensor needs a device to belong to, and there is none for the server itself; instead the health entry, an event of kind `system` on every state change and the WebSocket message `infra.load` |
| **Degraded state** | `netmon.infra.load` | `ok` → `degraded` when lag p95 > `infra_lag_warning_s` (30) for 5 consecutive minutes; → `overloaded` when p95 > `infra_lag_critical_s` (120); back to `ok` after 10 minutes below. Each change writes an event `system` "Monitoring is running late: p95 delay 45 s" and a WebSocket `infra.load` message; admins see a banner naming the slowest 10 sensors with their delay. **Ratified as built (b4e65eb)** — below the table |
| **Interval stretching** | collector scheduling of **binding** sensors only | in `degraded` / `overloaded`, binding sensors of priority classes `inventory` (sync), `capacity`, `certificate` (template `priority_class`) run at `×2` / `×4` their interval; each stretched sensor shows "collected every 240 s instead of 60 s: system overloaded" (sensor field `stretched_interval_s`). **Network (non-binding) sensors are never stretched by F0**: that would change network-line behaviour; extending it is a network-line decision |
| **Back-pressure** | collector result writer | collector results go through one bounded queue (`infra_result_queue_max`, 10 000 results) to a batch writer (one transaction per ≤ `infra_write_batch_max` results or 1 s). When the queue is full, the collector **waits** to enqueue (the next collections start later, visibly as lag) — results are never discarded. A batch that fails is retried 3 times (1 s, 5 s, 30 s); then its results are counted in `write_failures` (shown on the health page, event `system`) — never silently ignored. The network poller's own write path is unchanged |
| **First-collection spread** (IT-X27) | collector scheduling of **binding** sensors only | see "First-collection spread" below |

**Load state, ratified as built (F0-09, b4e65eb).**
- **OFF = exactly today:** the measurement and `GET /api/infra/load` work whatever the toggles (they measure every
  sensor's lag), but the state-change `system` event and the `infra.load` frame are written / sent **only while at
  least one infra area is ON**; `GET /api/health/details` carries `infra_load` only then (api.md § [infra-F0] Health
  details, IT-X22).
- **Evaluation** once per completed minute, from that minute's p95, against the two settings read at each evaluation.
  **Hysteresis:** `ok` → `degraded` after 5 consecutive minutes with p95 > warning (straight to `overloaded` when the
  5th minute is also > critical); `degraded` → `overloaded` at one minute > critical; `degraded` / `overloaded` →
  `ok` after 10 consecutive minutes ≤ warning; `overloaded` → `degraded` after 10 consecutive minutes ≤ critical.
- **A minute without runs** counts as on time **only when nothing is waiting** (correction, task IT-X28): today lag
  is measured at a run's start, so a collector or poller that starts nothing at all (every slot held by hung jobs)
  shows no lag — degradation that is not visible. From IT-X28 each minute's statistics also take **one sample per
  run that is due and has not started** (collector: units past their due time that are not running; network
  scheduler: sensors whose scheduled start has passed, including those waiting for a concurrency slot), valued at
  its current age (now − due). One slow target adds a few samples and leaves p95 alone; a stalled collector makes
  every sample late and turns the state `degraded` within 5 minutes. Observation only in the shared scheduler (no
  scheduling change), as F0-09.
- **Event texts** (English; `events.message` is a network-line column, api.md "Server-written texts"): `degraded`
  "Monitoring is running late: p95 delay N s"; `overloaded` "Monitoring is overloaded: p95 delay N s"; back to `ok`
  "Monitoring is on time again: p95 delay N s". The admin banner (frontend, `infra.f0.*` strings) is localised.
- `InfraLoad` window and `slowest`: api.md § [infra-F0] Types.

**First-collection spread (task IT-X27; the F0-10 smoke run's finding, `docs/dev/infra-load-results.md`).** 400
bindings created within a minute started their first collections together; the burst of `sensor.update` frames
filled every socket's queue (1 000 frames) and the hub dropped every WebSocket once. Rule:
- A **first collection** is the first run of a (device, source) job's units after: the collector starts (server
  start, the first infra area ON), a plan reload that adds units with no due time, a bind, a binding resumed
  (`state: active`), an upgrade or params change that adds units. It is due at `now + U(0, min(I,
  infra_first_collection_spread_s))`, uniform per job, where `I` = the shortest interval among the job's units — so
  the first result always arrives **within one interval**, and with the default spread (60 s) within a minute.
- **Interactive exception (correction of the reading "spread every first collection"):** a bind / resume requested
  by a user starts **at once** (the contract's `run_soon`, what a user watching the bind dialog expects) while fewer
  than `infra_first_collection_burst` first collections have started within the last
  `infra_first_collection_spread_s`; beyond that it joins the spread. A single bind on a quiet server is therefore
  immediate; a bulk of binds is spread after the first few.
- **Never spread:** "sync now" (`POST /api/bindings/{id}/sync`) and "retry now" (`…/collection/{source}/retry`) —
  explicit actions on one target — and the regular schedule after the first run.
- `infra_first_collection_spread_s = 0` → every first collection at once (the behaviour before IT-X27).
- Scope: binding sensors only. The network poller keeps its own start jitter (`U(0, min(interval, 30 s))` at start,
  `U(0.5, 2 s)` for a new sensor) unchanged.

## [infra-F0] Version detection and variant selection (product rule (b))

- **Probe:** the template's `version_probe` names one of its queries and a field; it runs at bind (in the dry run),
  then daily (`infra_version_probe_interval_s`, 86 400), and after a collection failure of class `not_present`
  ("class / column / path not found"). The result is parsed (`dotted`: up to 4 numeric components; `semver`;
  `regex`: one RE2 group) into a comparable tuple; facts (`edition`, `platform`) come from the declared fields.
- **Selection:** for each query with `variants`, the **first** variant whose `when` matches (version ranges AND
  edition AND platform) is used; stored in `variant_choice`. No match → that query is skipped with the reason "not
  supported on <version>"; its sensors read `unknown` with that text (never deleted).
- **`version_status`:** `supported` when the detected version is within `supported_versions` (each entry a range
  like `">=16.0,<17.0"`) **and, for an entry with support phases, today is not past its support end** (S1 decision 6:
  § [infra-S1] Support phases — the status then changes by date alone, recomputed daily); `best_effort` when below every supported range (or below `best_effort_below`); `newer` when
  above every range (then the newest variant whose lower bound matches is used and only the queries that fail are
  marked "not supported on this version yet"); `unknown` when the probe failed or the template has no probe. The
  binding never fails as a whole because of the version.
- **Change:** a detected version different from the stored one re-resolves `variant_choice`, writes one
  `infra_binding_version` event, keeps every sensor (keys unchanged, so history continues).

## [infra-F0] Service template file format (`schema: 2`)

Loaded by the existing library loader (`netmon.templates.library`), from the same folders. `schema: 1` files are
validated by the **unchanged** schema-1 code path; `schema: 2` files by `netmon.templates.schema2` (new module).

**Schema-1 identity guarantee.** For every file with `schema: 1` (shipped and user), the normalised template returned
by the loader after F0 is **deep-equal** to the one before F0 (fixture `tests/fixtures/templates_schema1_golden.json`,
generated by task F0-01 **before** any loader change and committed); `TOP_KEYS`, `ENTRY_KEYS`, every schema-1 error
message and the 2b-1 identity test stay unchanged. A schema-2 key in a schema-1 file is still `unknown key: <key>`.
The only loader change on the shared path: the schema check accepts `1` or `2`; any other value keeps the message
`unsupported schema version: <value>`.

### Top-level keys

| Key | Type | Required | Rule (error message, `path` as in schema 1) |
|---|---|---|---|
| `schema` | int | yes | `2` |
| `id`, `version`, `vendor`, `verified`, `verified_note`, `name`, `description`, `priority`, `match`, `replaces` | | as schema 1 | **same rules and messages as schema 1**; `match` may be empty (`[]`) when the template is only bound by hand |
| `entries` | list | no | schema-1 entries (`sensor`, `snmp_interfaces`, `snmp_table`), same rules; default `[]` |
| **[infra-S5]** `collects` | bool | no | default true; **`false`** = a **non-collecting marker template** (as built, 639d427; e.g. `mssql_ag`): it only gives a device a binding (for `scope=service` views and dashboards) — no `queries`, `sensors`, `instance_sets`, `rollups`, `views` or `version_probe` (`a template that does not collect has no X`); `queries` is then not required. Present in the normalised form only when false |
| `requires` | map | yes | `{"source": <source>, "feature": <infra feature>}` — `unknown source: X`; `the requires.feature X is not an infrastructure feature` (allowed: `infra_servers`, `infra_virtualization`, `infra_storage`, `infra_hardware`, `infra_applications`) |
| `applies_to` | map | no | `{"infra_kind": [kinds]}` — `invalid value: unknown infra kind X` |
| `coverage_date` | string | yes when `supported_versions` is set | `YYYY-MM-DD` — `invalid value: must be a date YYYY-MM-DD` |
| `supported_versions` | list | no | each a version range string (`>=16.0,<17.0`; operators `>=`, `>`, `<`, `<=`, `==`; comma = AND) — `invalid version range: X` — **or** (S1 decision 6) a map `{range, phases}` with support-end dates: § [infra-S1] Support phases |
| `best_effort_below` | string \| null | no | a version — `invalid version: X` |
| `coverage_note` | l10n \| null | no | ≤ 300; where the support dates come from (§ [infra-S1] Support phases) |
| `version_probe` | map | no | `{"query": <query id>, "field": <field>, "parse": "dotted"\|"semver"\|{"regex": RE2 with one group}, "edition_field": str?, "platform_field": str?}` — `version_probe.query must be a query of this template`; `invalid regex: …` |
| `instance_param` | string \| null | no | the key of a `params` entry of type `string` whose value distinguishes several bindings on one device — `unknown param: X` |
| `priority_class` | string | no | `availability` (default) \| `performance` \| `capacity` \| `inventory` \| `certificate` — for interval stretching |
| `params` | list | no | ≤ 30 — `too many params (max 30)` |
| `queries` | list | yes (≥ 1) unless `collects: false` | ≤ 40 — `too many queries (max 40)` |
| `sensors` | list | no | ≤ 100 |
| `instance_sets` | list | no | ≤ 20 |
| `rollups` | list | no | ≤ 40 |
| `views` | list | no | ≤ 20 |
| `dashboards` | list | no | ≤ 5 |

Ids of every list item: `^[a-z][a-z0-9_]{1,31}$` — `invalid value: id must match ^[a-z][a-z0-9_]{1,31}$`; unique
per list — `duplicate id: X`. File ≤ 256 KiB, nesting ≤ 32, ≤ 200 files (as schema 1). These format limits are
**constants**, not settings, deliberately: a template must be valid or invalid the same way on every installation,
or shared templates would load in one place and not another (the one stated exception to "every limit is a
setting").

### `params[]`

`{key, type, default, label, help?, required?, min?, max?, unit?, max_items?, max_len?, values?}` — `type` ∈
`string`, `string_list`, `integer`, `number`, `boolean`, `enum`; `default` must validate against the type (`invalid
default for param X`); `required` (default false: the default is used when the user leaves it empty; true and no
`default` → the bind dialog requires a value); `min` / `max` for `integer` / `number`; `unit` (string ≤ 16, shown
after a number field, e.g. `%`, `s`); `values` (enum) 1–50 items, each a string or `{value: string, label: l10n}`
(a plain string is its own label); `string` ≤ `max_len` (default 128, max 1024); `string_list` ≤ `max_items`
(default 64, max 500). Params are substituted only into **typed** fields (a `where` value, an instance filter, a
port, a path segment declared `{param: key}`), never into free text (design § 8.3).

**Params never hold secrets.** A template has no credential fields (§ 4.9); credentials come from the connection
profile / node credential of the device. A param whose `key` contains `password`, `passwd`, `secret`, `token`,
`apikey`, `api_key` or `credential` (case-insensitive) is refused — `params cannot hold secrets (credentials come
from a connection profile)`. Param values are stored in `template_bindings.params` in clear and shown to viewers.

**Human-facing texts (all schema-2 l10n values).** Every text a user sees is an l10n object `{en, he}`: param
`label` (1–64) and `help` (0–500); query `name` (optional, 1–64; the UI falls back to the query id) and `description`
(optional, 0–300) and **`grant`** (optional, **1–300** — an empty grant text would say nothing, so absent means
"use the kind's built-in text", and the shipped-files en + he rule applies to it; ratified from IT-X8, 5713bc3: what the target's administrator grants when the query is
denied; replaces the kind's built-in text); instance set **`name` (required, 1–64)** and `description` (optional); sensor / rollup `name`,
channel `name`, view `title`, view column `title`, dashboard `title`, template `name` / `description` as before.
- **Shipped files** (`templates/library`): both `en` and `he` are required and non-empty wherever the text is
  required — `missing Hebrew text (shipped templates need en and he)` / `missing English text (…)` at the `.he` /
  `.en` path. A test checks every shipped file.
- **User, imported and community files:** at least one of `en` / `he`; the missing language falls back to the other
  (a file may be written in Hebrew only). A bare string is accepted as both languages.
- Schema 1 is unchanged (its `_l10n`: `en` required, `he` defaults to `en`).
These are additive keys of the unreleased `schema: 2` format: the format version (`schema: 2`) and the loader's
version constants do **not** change; no template has shipped yet, so no file `version` bump is needed (fixtures are
updated with the loader change). Change: task F0-04c (backend 1); bind dialog: F0-F2b (frontend).

### `queries[]`

`{id, name?, description?, kind, interval_s, timeout_s?, …kind fields}` or `{id, name?, description?, interval_s,
timeout_s?, variants: [{when, verified?, kind, …kind fields}, …]}` (1–10 variants).

- `interval_s` 10–86 400 — `invalid value: must be 10-86400`; `timeout_s` 1–120 (default 30).
- `kind`: a registered kind — `unknown query kind: X`. The kind's field schema validates the rest (each kind's
  fields are listed in its slice; F0's two below). Kind not available in this file's source (§ Safety) →
  `kind X is not allowed in user templates (safety class R2)` / `kind X can only be referenced by id (safety
  class X)` / `user SQL is turned off (setting infra_user_sql_allowed)`.
- `when`: `{"version": "<range>"?, "edition": [str]?, "platform": [str]?}` — `invalid version range: X`; a variant
  that can never match (empty range) — `variant never matches: X`.
- Deny-lists (§ Safety) — `property X is on the deny-list` / `attribute X is on the deny-list`.

**`http_get`** (F0, source `http`, R1): `{scheme: "https"|"http" (default https), port: 1–65535 | null, path:
"/…" (≤ 512 characters; segments may be `{param: key}`), headers: {name: value} (≤ 10; names from the allow-list
`Accept`, `Accept-Language`, `User-Agent`, `X-Requested-With`; never `Authorization`, `Cookie`, `*-Key`, `*-Token` —
`header X is not allowed (credentials come from the profile)`), extract: [{field, json_pointer | regex}] (1–32;
RE2 ≤ 200), rows: json_pointer | null (a list → one row per element), expect_status: [int] (default [200])}`. Always
to the bound device's own host; no redirects followed; response cap `infra_response_max_bytes`.
**Credentials:** `CollectJob.credential` is `CredentialHandle | None`. For `http_get` it is the device's effective
`http_api` credential, or `None` when none resolves (the request is sent without authentication; a `401` is then the
query status `denied`, not an authentication failure, so it never triggers back-off). A kind that needs a credential
(every later protocol kind) with none resolved fails the collection with `error_step: auth`, `error_class:
no_credentials` (message "No <kind> credentials"), which does not count for back-off.

**`synthetic`** (F0, harness/test only): `{rows: 1–5000, fields: 1–16, latency_ms: 0–60 000, fail_rate: 0–1,
churn: 0–1}` — deterministic pseudo-random rows for the load harness; rejected in **every** file (shipped, user,
community, import) unless the process runs with `NETMON_LOAD_HARNESS=1` — `kind synthetic is only available to the
load harness`; not listed by `GET /api/infra/kinds` either unless that variable is set.

### `sensors[]`

`{id, name, query, interval_s?, channels: [{key, name?, unit?, from? | compute?, value_map?, value_map_default?,
warning_min?, warning_max?, down_min?, down_max?, primary?}]}` — `query` must exist (`unknown query: X`); exactly one
of `from` (a field of the query's rows; `unknown field: X (not in the query's fields)` when the kind declares its
fields) and `compute`; channel keys `^[a-z][a-z0-9_]{0,31}$`, unique per sensor; exactly one `primary` (default: the
first). `compute.op` ∈ `pct_used`, `pct`, `rate`, `delta`, `age_s`, `count`, `count_where`, `sum`, `min`, `max`,
`first`, `value_map`, **[infra-S1]** `forecast_days` — `unknown compute op: X`; arguments per op (`pct_used: {total, free | used}`, **[infra-S1]** `forecast_days: {total, free | used}` (§ [infra-S1] Capacity forecast), `pct: {part,
total}`, `rate` / `delta: {field}`, `age_s: {field, format: iso | wmi_datetime | epoch}`, `count_where` / `sum` /
`min` / `max: {field?, where?}`, `first: {field}`, `value_map: {field, map, default}`) — `missing argument X for op
Y`. `value_map` values ∈ status names or numbers.

**[infra-S5] Values that follow a setting** (loader B5, evaluation B6). Four forms; each appears **only when used**,
and the existing keys stay numbers in the normalised form, so code that reads `warning_max`, `max`, … unchanged keeps
working.

1. **Setting-backed bound.** In the file, each of `warning_min` / `warning_max` / `down_min` / `down_max` (here, in
   `instance_sets[].channels` and in `rollups[].channels`) is either a number (as before) or `{setting: <settings
   key>, param: <param key>}`. `setting` must be a registered **integer or number** settings key (`unknown setting:
   X` / `setting X is not numeric`); `param` is optional and, when given, a declared `integer` (or `number`) param of
   the template (`unknown param: X` / `param X is not numeric`). **Normalised form** (the loader's output and the
   snapshot `template_bindings.resolved`): the bound key holds a **number — the setting's default** — and beside it
   `bounds_from: {<bound key>: {setting, param | null}}`, e.g. `{"warning_max": 168, "bounds_from": {"warning_max":
   {"setting": "infra_sql_backup_full_warning_h", "param": "backup_full_warning_h"}}}`.
   **Value at evaluation** (read each evaluation): the per-sensor channel override (`PATCH` of the channel / bind-time
   `ChannelOverride`) wins; else the binding's param value when the param is named, set and not **null / 0**; else the
   setting's **current** value. So a settings change applies at the next evaluation to every binding and sensor that
   did not set its own value — no rebind, no re-resolve. The sensor's stored channel threshold stays **null** while it
   follows the setting / param; the API shows the effective value and its source (`sensor` | `param` | `setting`)
   where it shows thresholds.
2. **`max_from: {setting}`** on `instance_sets[]`: `max` stays an integer (normalised: the setting's default) and the
   set's effective cap is the setting's current value, clamped to `infra_set_max_instances`, read at each sync;
   a set cap the user changed on the binding wins. `setting` must be an integer settings key. First user:
   `mssql_instance` `databases` (`infra_sql_database_sensor_max`, owner item 20).
3. **`skip_when: {field, in_setting}`** on a channel of `instance_sets[].channels` or `rollups[].channels`:
   `in_setting` must be a `string_list` settings key and `field` an attribute of the set (`unknown field: X`). A row
   whose `field` value is in the setting's current list (case-insensitive) is, for a **set** channel, not evaluated
   (the channel has no value and no status for that row: "not checked"); for a **rollup** channel, left out of the
   computation. First user: the backup channels with `infra_sql_backup_skip_databases`.
4. **`status_from: {setting}`** on `rollups[].channels` only (`status_from is only for rollup channels`): the setting
   is an `enum` settings key whose values are status names plus optionally `off`; when the channel's value is **> 0**
   its status is the setting's current value (`off` → ok, shown only), else ok. Not combined with bounds on the same
   channel (`status_from and thresholds on channel X`). First users: S5 `jobs_failed` (`infra_sql_job_failed_status`,
   item 21), S6 `databases_not_preferred` / `servers_in_maintenance` (items 26 / 27).

`max_from`, `skip_when` and `status_from` are written in the file exactly as normalised. Unknown setting keys in any
form → `unknown setting: X`.

### `instance_sets[]`

`{id, name, description?, query, key, label, attributes: [fields ≤ 16], track: [fields ⊆ attributes]?, auto_add: [[rule …] …]?,
exclude: [rule …]?, max: 1–500, missing_policy: alert | warning | pause_after_days, missing_days?: 1–365,
sync_interval_s?: 600–86 400, sensor?: {name: l10n with "{label}", channels: […as sensors]}}`. Rule: `{field, op,
value}` with `op` ∈ `equals`, `ne`, `in`, `not_in`, `regex`, `prefix`, `gt`, `lt`; `value` a scalar, a list (`in` /
`not_in`) or `{param: key}`; `regex` RE2 ≤ 200 — `invalid regex: …`; ≤ 20 rules per list, ≤ 10 lists. `max` above the
installation's `infra_set_max_instances` is clamped at bind (with a note in the preview), not an error (portability).

**[win-preview] Two optional keys (present in the normalised form only when declared; other digests unchanged):**
- an **`exclude` rule may carry `unless: {param: <boolean param>}`** — `unless needs a boolean param` otherwise
  (`invalid value: must be {param: <a boolean param>}` / the param-type message). The binding snapshot resolves it
  (`resolve.gate_rules`): while the param is true the rule is dropped, otherwise it is kept **without** the key — the
  snapshot, the preview, the sync and `InstanceSet.template_exclude` only ever see plain rules. Changing the param
  (binding params patch, upgrade) re-resolves the snapshot, so the set's rules follow.
- **`label_alt: [{when: [rule …], label: l10n}]`** (1–4 entries; `when` ≥ 1 rule, all must match; first matching entry
  wins) — a readable label for rows whose `label` field is not one. In `label` (1–128 per language) `{Field}` is a row
  field's text and `{Field:size}` a byte count as `614 MB` / `1.5 GB` / `100 GB` (binary units; one decimal below 10;
  `?` when not a number); `unknown field: X`, `unknown format: X`. The label is rendered in the language of the
  binding's creator (as its instance sensor names; the bind preview: the reader's) and stored as the instance label
  (data, one language, ≤ 256). A label change renames the instance sensor under rule 5 of the sync (only a sensor that
  still has the template's name).

**Rule values and YAML booleans (ratified, IT-X11 4d54899).** An author who writes a rule value as a bare `on` /
`off` / `yes` / `no` (any case) gets a YAML boolean; the loader keeps the author's text: the normalised rule gains
**`value_text`** (a string; for `in` / `not_in` a list aligned with `value`, `null` for items written otherwise).
The key is absent for every other rule, so existing templates' digests do not change. Comparison (bind preview and
sync share `infra/sets/rules.py`):
- a boolean rule value against a **string** attribute compares as text, case-insensitive: `value_text` when
  present, else `"true"` / `"false"` (so `equals: on` matches the attribute `"On"`); `prefix` uses the same text;
- against a **boolean** attribute: as the boolean;
- **booleans only equal booleans:** a boolean rule value never equals the numbers 1 / 0, a number rule value never
  equals a boolean attribute, and a string rule value (`"true"` quoted) never equals a boolean attribute. The
  attribute's type comes from the monitored data, so the loader cannot warn; the dry-run preview's set counts
  (`excluded`, `with_sensor`) show the effect before anything is stored.

### `rollups[]`

`{id, name, set, channels: [{key, unit?, compute: {op: count | count_where | sum | min | max, field?, where?},
thresholds…}], list_field?: <attribute or "label"> }` — `unknown set: X`.

### `views[]`

`{id, title, set, lookup?: {set, key: <attribute of this set>, on: <attribute or "key" of the other set>}, columns:
[{field, title, address?: bool}] (1–24), default_sort?: [{field, dir: asc | desc}] (≤ 3), card_fields?: [field, field]
}` — `field` ∈ `label`, `key`, `status`, `since`, `device`, `attr.<attribute>`, `channel.<channel key>`,
`lookup.attr.<attribute>`, `lookup.label` — `unknown field: X`; `address: true` marks a column hidden on kiosks
without `show_addresses` (and for `device` columns the device host is never shown there).

**Column display (`map` / `format`, cluster-views).** An `attr.<a>` / `lookup.attr.<a>` column may carry one of:
`map: {<value>: l10n (1–64)}` (1–64 entries; keys are the value as JSON text: `0`, `-1`, `true`, `Running`) — the
UI shows the text of a value in the map and any other value as it is (no thousands separator), the raw value in
the tooltip; or `format: packed_version` — an integer `major << 16 | minor` shown as `major.minor` (786438 →
`12.6`). Display only: cells, sort, search, rules and rollups keep the raw value. Errors: `X is only for attr.<a>
columns`, `a column has map or format`, `must be one of packed_version`, `must have 1-64 entries`. The keys are kept
on the normalised column only when declared (templates without them keep their digest).

**`lookup.on` and YAML (no trap for authors).** YAML 1.1 (PyYAML, `yaml.safe_load`) reads an unquoted `on` (also
`On` / `ON`, and `yes` / `true`) as the boolean `true`, so `lookup: {set: hosts, key: host_id, on: key}` arrives as
the key `true`. The schema-2 loader therefore accepts **the boolean key `true` inside `lookup` as `on`**; quoting it
(`"on": key`) is equally valid and is what every product writer emits (PyYAML's own representer quotes it). Rules
(task IT-X11, backend 1):
- only inside `views[].lookup`; nowhere else is a boolean key renamed;
- both a boolean `true` key and a string `"on"` key in the same `lookup` (`on: key` plus `"on": label`) →
  `duplicate key: on`;
- **duplicate keys in schema-2 files.** PyYAML keeps the last of two equal keys silently (`on:` plus `On:` are one
  key `true`; so are two `name:` lines). A YAML file whose `schema` is `2` is therefore parsed a second time with a
  `yaml.SafeLoader` subclass that refuses a repeated key in a mapping — `duplicate key: X` at the mapping's path (a
  boolean key reported as `on` / `off` inside `lookup`, else as `true` / `false`). Schema-1 files keep today's parse
  (identity guarantee); no new dependency;
- the normalised template always holds the string key `on` (so exports of a normalised form, previews and the
  template detail endpoint never show `true`);
- anywhere else in a schema-2 file a boolean **key** is refused with `unknown key: true (YAML reads an unquoted on /
  off / yes / no as true / false; put the key in quotes)` (or `false`), instead of the bare `unknown key: True`;
  schema-1 messages are unchanged (identity guarantee).
- A boolean **value** where a string is required in a schema-2 file gets the same hint appended to the existing
  message (e.g. an enum `values: [on, off]`).
Authoring note (this section is the format guide): keys and values `on`, `off`, `yes`, `no` are best quoted; the
loader accepts `on:` unquoted inside `lookup` and explains every other case in its error message.
**Ratified as built (4d54899):** the strict re-parse walks the YAML node graph (each mapping once, so aliases cost
nothing); merge keys (`<<`) are not duplicates (overriding a merged key is YAML's intent); key equality is the
parsed value's (what PyYAML would collapse). The value hint reads "(…; put the value in quotes)" and is appended to
any error whose offending value is a YAML boolean, except "must be true or false"; it is never added for `.json`
files (`true` is explicit there). A schema-1 file with a repeated key loads as today.

### `dashboards[]`

`{id, title, variables, widgets, mobile?}` — exactly the [dash-D1] definition document (schema 1) with `id` and
`title` added, where bindings may only be `template_sensor`, `view` and `selector` with `template`, and every
`template` must be this template's id — `dashboard widget X references template Y (only this template is allowed)`.

## [infra-F0] Safety classes, kind registry and deny-lists

The **kind registry** (`netmon.infra.kinds.REGISTRY`, code) maps a kind to `{source, safety_class: "R1" | "R2" |
"X", user_authorable: "yes" | "switch" | "reference_only", field_schema, deny_checks, executor}`.

| File source | R1 | R2 | X |
|---|---|---|---|
| shipped (`templates/library`) | yes | yes | yes |
| user directory / imported | yes | `sql_query` only while `infra_user_sql_allowed` (OFF); `mgmt_cmdlet` never | only by reference to a shipped command id (`command: linux.df`); never a command text |
| community (`templates/community`, loaded only on import) | treated as user files | | |

**"Reference only"** (`user_authorable: "reference_only"`: `ssh_command`, `mgmt_cmdlet`, `wmi_method_read`): the
operation lives in a **code-shipped list** (`netmon.infra.kinds.<kind>.CATALOG`, reviewed like code). A query of such
a kind — in **any** file, shipped ones included — has exactly the keys `{id, kind, ref, args?, interval_s,
timeout_s?}`: `ref` names a catalog entry (`unknown <kind> reference: X`), `args` gives values only for the typed
parameters that entry declares (each a literal of the declared type or `{param: key}`; `unknown argument X for Y`,
`invalid value …`); any other kind field → `unknown key: X`. The executor takes the command / cmdlet / method text,
fixed arguments and parsing from the catalog entry; nothing in the file reaches the target except the validated
argument values. A user file may use a reference-only kind subject to the class rules above (`mgmt_cmdlet`: never in
user files).

Deny-lists (code constants in `netmon.infra.denylist`, applied to every file and again at run time to the returned
data; comparisons case-insensitive):
- WMI / CIM properties: `CommandLine`; any property whose name contains `Password`, `Secret` or `Key`, except the
  allow-list `KeyLength`, `KeyboardType`, `KeyName`; `ExecutablePath` is readable but its arguments part is cut.
- LDAP attributes: `unicodePwd`, `userPassword`, `supplementalCredentials`, `ms-Mcs-AdmPwd`, `msLAPS-Password`,
  `msLAPS-EncryptedPassword`, `msLAPS-EncryptedDSRMPassword`, `ms-FVE-RecoveryPassword`, `msDS-ManagedPassword`,
  `msPKIAccountCredentials`, `msPKIDPAPIMasterKeys`, `msPKIRoamingTimeStamp`.
- SQL (`netmon.infra.sqlcheck`, used by S5; F0 ships the tokeniser and its tests). **This checker is defence in
  depth only: the real control is the least-privilege login** (no write grants; the connection test warns on
  `sysadmin` / `db_owner` / write grants), plus `SET TRANSACTION READ ONLY` on PostgreSQL. Rules, applied to the
  token stream outside string literals, quoted identifiers and comments, case-insensitive:
  1. the statement starts with `SELECT` or `WITH`;
  2. **one statement**: no `;` except one trailing; no `GO` batch separator line; and at parenthesis depth 0 the
     keyword `SELECT` occurs once, plus once more after each set operator (`UNION`, `INTERSECT`, `EXCEPT`, `MINUS`,
     optionally followed by `ALL` / `DISTINCT`) — this catches T-SQL's `SELECT 1 SELECT 2` without a semicolon (a
     `WITH` statement: the final depth-0 `SELECT`, the CTE bodies are inside parentheses);
  3. forbidden tokens anywhere: `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `UPSERT`, `REPLACE` (as a statement keyword:
     MySQL), `TRUNCATE`, `DROP`, `ALTER`, `CREATE`, `RENAME`, `GRANT`, `REVOKE`, `DENY`, `EXEC`, `EXECUTE`, `CALL`, `DO`,
     `DECLARE`, `SET`, `USE`, `INTO` (covers `SELECT … INTO`, `INTO OUTFILE` / `DUMPFILE`), `OPENROWSET`, `OPENQUERY`,
     `OPENDATASOURCE`, `OPENXML`, `BULK`, `BACKUP`, `RESTORE`, `SHUTDOWN`, `KILL`, `RECONFIGURE`, `DBCC`, `WAITFOR`,
     `LOAD`, `LOAD_FILE`, `COPY`, `VACUUM`, `ANALYZE`, `REINDEX`, `CLUSTER`, `LISTEN`, `NOTIFY`, `LOCK`, `UNLOCK`,
     `HANDLER`, `PREPARE`, `DEALLOCATE`, `COMMENT`, `SECURITY`, `CHECKPOINT`, `REFRESH`; identifiers starting with
     `xp_` or `sp_` (any schema prefix); PostgreSQL functions `pg_*`, `lo_*`, `dblink*` except the read allow-list
     (`pg_database_size`, `pg_relation_size`, `pg_total_relation_size`, `pg_size_pretty`, `pg_is_in_recovery`,
     `pg_last_xact_replay_timestamp`, `pg_postmaster_start_time`, `pg_current_wal_lsn`, `pg_wal_lsn_diff`);
  4. a token the tokeniser cannot classify (unterminated literal, unknown quoting) → refused.
  5. locking clauses `FOR UPDATE`, `FOR NO KEY UPDATE`, `FOR SHARE`, `FOR KEY SHARE`, `LOCK IN SHARE MODE` and the
     T-SQL hints `UPDLOCK`, `XLOCK`, `TABLOCKX` are refused (they take locks on the monitored database).
  Refusal messages: `SQL statement refused: <rule>` naming the token (e.g. `SQL statement refused: more than one
  statement (second SELECT at position 9)`).
- HTTP headers: as `http_get` above.

## [infra-F0] Settings keys (`GET/PUT /api/settings`, admin; code defaults, strict parsing)

Every key is registered in `services/settings.py` and writable through `schemas/infra_settings.py` (task IT-X6,
backend 2). "Where" = the place in the UI (Settings › Features › "Dashboards, cloud and server collectors"): **Toggles** (the
feature switches), **Protections** (§ IT.3.12), **Limits and tuning** (a collapsed "Advanced" subsection below them,
admins, each field with its reason as help text; task IT-X7, frontend). Adaptive defaults are computed at start-up and
shown as "automatic (N)" until the admin sets a value; `null` in a PUT returns a key to automatic.

| Key | Default (range) | Where | Reason / meaning |
|---|---|---|---|
| `feature_infra_servers_enabled`, `…_virtualization_…`, `…_storage_…`, `…_hardware_…`, `…_applications_…` | **false** | Toggles | the area toggles (design § 9.1); with all five OFF no schema-2 template is listed, suggested, bindable or collected — the product is exactly as before |
| `infra_user_sql_allowed` | false | Protections | user-written SQL in templates; the database login's rights are the real control |
| `templates_auto_upgrade` | false | Protections | auto-apply template upgrades whose preview only adds things and needs no new param value |
| `infra_auth_backoff_enabled` | true | Protections | account-lockout protection |
| `infra_unknown_on_collection_failure` | true | Protections | when a collection fails and per-device alert grouping is not in effect for the device, its sensors read `unknown` so only the collection-status sensor alerts (with grouping in effect they read `down` and go out as one grouped message) |
| `infra_auth_backoff_failures` | 2 (1–10) | Limits | consecutive authentication failures before backing off |
| `infra_auth_backoff_initial_s` | 3600 (60–86 400) | Limits | first back-off; doubles each time |
| `infra_auth_backoff_max_s` | 86 400 (3600–604 800) | Limits | longest back-off |
| `infra_auth_backoff_targets` | 5 (1–1000) | Limits | one credential failing on more devices than this within the window is paused everywhere |
| `infra_auth_backoff_window_s` | 600 (60–86 400) | Limits | the window for that count |
| `infra_collect_concurrency` | automatic: `min(64, 8 × CPUs)` (1–1024) | Limits | collections running at the same time in total, and the size of the SQL Server driver's thread pool (S5) |
| `infra_sessions_per_target` | 1 (1–8) | Limits | concurrent sessions per (device, source): protects the monitored system |
| `infra_result_queue_max` | 10 000 (100–1 000 000) | Limits | results waiting to be written; when full, collection waits (back-pressure, never data loss) |
| `infra_write_batch_max` | automatic: 500 with TimescaleDB, 250 plain PostgreSQL (10–5000) | Limits | results per database transaction (plain PostgreSQL writes uncompressed rows, so smaller batches keep transactions short) |
| `infra_response_max_bytes` | 4 194 304 (65 536–67 108 864) | Limits | largest answer accepted from a monitored system |
| `infra_query_max_rows` | 5000 (100–1 000 000) | Limits | rows one query may return |
| `infra_set_max_instances` | 500 (1–100 000) | Limits | ceiling for an instance set's `max`; each instance can become a sensor |
| `infra_view_max_rows` | 5000 (100–1 000 000) | Limits | rows a view evaluates server-side (paged) |
| `infra_binding_snapshot_max_bytes` | 262 144 (65 536–4 194 304) | Limits | size of one binding snapshot |
| `infra_version_probe_interval_s` | 86 400 (3600–604 800) | Limits | how often the monitored product's version is re-detected |
| `infra_instance_event_threshold` | 5 (1–1000) | Limits | more additions than this in one sync → one summary event |
| `infra_lag_warning_s` / `infra_lag_critical_s` | 30 (5–3600) / 120 (10–86 400; > warning) | Limits | p95 delay at which monitoring counts as degraded / overloaded |
| `infra_first_collection_spread_s` | 60 (0–600) | Limits | first collections after a start or a burst of binds are spread over this many seconds (at most one interval), so a burst does not flood the database and every open screen at once; 0 = all at once (IT-X27) |
| `infra_first_collection_burst` | 10 (1–10 000) | Limits | first collections a user's bind / resume may start at once within the spread window before further ones are spread (IT-X27) |
| `infra_unbind_max_rounds` | 3 (1–20) | Limits | device-locking rounds one attempt of an unbind (a vCenter / ESXi source, a cluster) may take while its device plan grows, before the attempt starts again (architecture § IT.3.14) |
| `infra_unbind_max_restarts` | 3 (0–5) | Limits | times such an unbind, whose devices keep changing, rolls back and starts again from scratch before it answers `409 unbind_plan_changed` ("try again", nothing deleted); 0 = no restart |
| `infra_unbind_backoff_ms` | 50 (0–1000) | Limits | wait before the unbind's first restart, doubled for each next one (50 / 100 / 200 ms by default), so a restart does not race the same writer (e.g. a VM promotion) again; 0 = at once. The waits happen inside the `DELETE` request, **after** the rollback (no lock and no transaction held while waiting): the total is `infra_unbind_backoff_ms × (2^infra_unbind_max_restarts − 1)` — 350 ms by default, at most 1000 × 31 ms = 31 s at the range maxima, well under a request timeout |

## [infra-F0] Migration (`0033_infra_foundations`)

`revision = "0033"`, `down_revision = "0032"`. Plain DDL, both modes, idempotent:
`devices.infra_kind`; `sensors_type_check` rewritten with the nine types (and `ux_sensors_event_type` untouched: they
are not passive); `events_kind_check` + the four kinds; tables `template_bindings`, `infra_instance_sets`,
`infra_instances`, `node_credentials`, `infra_collection_state`, `infra_credential_backoff`. Upgrade changes nothing
for existing data (all toggles OFF, columns NULL). `downgrade()`: deletes sensors of the nine types (their
measurements age out; channel rows cascade), drops the tables and the column, restores both CHECKs to the `0032`
lists (an `events` row of a new kind is deleted first: the CHECK could not be restored otherwise; the downgrade note
says so).

## [infra-F0] Migration numbering (applies to T, D1, F0)

Main = 1.8.0, head `0027_backup_run_report`; `rel-1.8.1` had no migration on 2026-12-02 (`git ls-tree
origin/rel-1.8.1 backend/netmon/migrations/versions/`) but may add `0028` and more. The infra line uses the
**provisional** chain `0031_infra_teams` → `0032_infra_dashboards` → `0033_infra_foundations` →
`0034_infra_kiosk_display` → `0035_infra_vmware` ([infra-S1]) (infra-monitoring.md § 10.4). When a network release reaches main with N new migrations,
the merge of main into `infra` renumbers them to `0027+N+1` … in order (file name, `revision`, `down_revision`, the docs' headings), in one commit. Tests
find revisions by slug (`tests/infra_helpers.py` `revision_of("infra_dashboards")`), never by number.

**Renumbered at the 1.8.1 merge** (main's head `0030_dropped_sources`, after `0028_security_181` and
`0029_config_mask_rev`): every infra migration +3, `0031_infra_teams` revises `0030`. Chain now:
`0031_infra_teams` → `0032_infra_dashboards` → `0033_infra_foundations` → `0034_infra_kiosk_display` → `0035_infra_vmware` → `0036_infra_netapp` → `0037_infra_windows` → `0038_infra_cluster` → `0039_infra_sql` → `0040_infra_exchange` → `0041_infra_sharepoint` (the ops line's `0042_operations` follows at the 1.9.0 integration; 1.10.0 adds `0043_aws_connections` and `0044_aws_inventory`; the flow-log sources and S8's `infra_custom_scripts` take the next free numbers in the order they land). Infra databases are throw-away
(docs/dev/infra-team.md § Migrations): a database stamped with an old provisional number is recreated, never
migrated in place. Start-up refuses it: `netmon.db.migrate.lineage_mismatch` compares the recorded revision with
schema markers (`config_versions.mask_rev` ↔ `0029_config_mask_rev`, `ingest_dropped_sources` ↔
`0030_dropped_sources`, `teams` ↔ `*_infra_teams`, [ops] `operations` / `operation_failures` / `operation_results` /
`discovery_profiles.configured_by` / `reports.configured_by` ↔ `*_operations`, found by slug): each must exist exactly when the revision
reaches its migration. `Runtime.start` runs this check (`check_lineage`, read-only) before the TimescaleDB extension update and
`run_migrations` repeats it; on a mismatch they raise `SchemaRevisionMismatch` before any step ("schema
revision N is unknown … Recreate the database"): `netmon migrate` exits 1, `netmon serve` exits 3 (application
start-up failed); nothing is written. A revision these scripts do not know at all keeps the 1.4.1 rule (newer
release: start without migrating).

# **[infra-S1]** VMware vCenter / ESXi (infrastructure line, slice S1)

Design: infra-monitoring.md § 2.4, § 3.3–3.7, § 4.2–4.9, § 4.7 (S1 row), § 4.7.1, § 6.1–6.2, § 7.3, § 8, § 9, § 10.1,
§ 11, and the owner decisions of **2026-12-03** (S1 decisions 2–5, D20) — quoted where they apply, never reinterpreted.
API: [api.md § [infra-S1]](api.md#infra-s1-vmware-vcenter--esxi). Architecture and work breakdown: architecture.md
§ IT.6. Migration `0035_infra_vmware` (provisional, below). Builds on [infra-F0]: bindings, instance sets, rollups,
views, node credentials, collection state, back-off, load accounting; nothing of F0 changes meaning.

**OFF is today.** Everything here is gated by the existing toggle **`feature_infra_virtualization_enabled`** (OFF by
default, also after an upgrade). With it OFF: no vSphere collection, no inventory update, no host device created, no
VM promoted, no rule evaluated, no condition evaluated, no maintenance window opened; `dependency_mode = 'infra'`
resolves as `none` (no suppression from stale data); stored inventory, rules and settings are **kept** and shown as
stale where shown at all; every [infra-S1] endpoint answers `409 feature_disabled` (`details: [{"feature":
"infra_virtualization"}]`). Upgrading a database changes no existing row (new tables empty, new columns NULL, the
widened CHECKs accept every old value). A test proves it (task S1-Q2, `test_infra_off.py` entries).

**Unverified vendor facts** in this section are marked **unverified**; "verified on vcsim" means checked against
govmomi's simulator `vcsim` built from govmomi v0.56.2 on 2026-12-03 (architecture § IT.6.9) — that is evidence about
the simulator, **not** about vCenter.

## [infra-S1] `infra_objects` (inventory objects that are not devices; design § 3.6)

One row per vSphere managed object of the inventory of one vCenter (or standalone ESXi) binding. 800 VMs = 800 small
rows, refreshed incrementally, **no sensors** unless promoted. The VM list (§ 6.2), the conditions, the promotion
rules and the relations read from it.

| Column | Type | Constraints |
|---|---|---|
| id | bigint | identity PK |
| binding_id | integer | NOT NULL FK `template_bindings.id` ON DELETE CASCADE — the `vmware_vcenter` (or standalone `vmware_esxi_host`) binding whose collector reports the object |
| source_device_id | integer | NOT NULL FK `devices.id` ON DELETE CASCADE — denormalised (the binding's device) |
| type | text | NOT NULL `CHECK (type IN ('datacenter','cluster','host','vm','datastore','resource_pool','folder'))` — later slices widen the CHECK (design § 3.6: `pool`, `volume`, `disk`) |
| ref | varchar(64) | NOT NULL — the managed-object reference value (`vm-62`, `host-12`); `UNIQUE (binding_id, ref)` |
| uuid | varchar(64) | NULL — VM `config.instanceUuid`, host `hardware.systemInfo.uuid`; used to recognise a VM that was re-registered under a new moref (same `uuid`, old row `deleted_at` set) |
| name | varchar(256) | NOT NULL |
| parent_ref | varchar(64) | NULL — the inventory parent (folder / cluster / resource pool) |
| attributes | jsonb | NOT NULL DEFAULT '{}' — the fixed attribute list of the type (below); ≤ 8 KiB per row (larger values truncated, `attributes._truncated = true`) |
| conditions | jsonb | NOT NULL DEFAULT '{}' — `{"<condition>": {"state": "warning" \| "down", "since": iso, "detail": str ≤ 200, "detail_l10n": {"en", "he"} (each ≤ 200)}}`, only conditions currently met (§ Inventory conditions). **[infra-owner] l10n (68b24b14):** `detail_l10n` written beside `detail` (= its `en`) by every vSphere condition; a condition written before has none until re-evaluated (the API then answers `{en: detail, he: detail}`) |
| device_id | integer | NULL FK `devices.id` ON DELETE SET NULL — the device this object **is** (a promoted VM, a host device, a linked existing device); `UNIQUE (device_id)` where not null (one device ↔ one object) |
| first_seen, last_seen | timestamptz | NOT NULL |
| deleted_at | timestamptz | NULL — the object no longer exists in vCenter ("no longer exists", never removed at once) |
| updated_at | timestamptz | NOT NULL DEFAULT now() |

Indexes: `ix_infra_objects_list (binding_id, type, lower(name), id) WHERE deleted_at IS NULL` (the VM list's default
order and paging), `ix_infra_objects_removed (binding_id, type, deleted_at) WHERE deleted_at IS NOT NULL`,
`ux_infra_objects_device (device_id) WHERE device_id IS NOT NULL` (**unique**: the `UNIQUE (device_id)` above and the
device lookup are one partial unique index — reading S1-M), `ix_infra_objects_uuid (binding_id, uuid)`,
`ix_infra_objects_source_device (source_device_id)` (reading S1-M: the `ON DELETE CASCADE` lookup of every device
delete in the product, which would otherwise scan the table).

**Attributes per type** (code constant `netmon.infra.vsphere.attrs.ATTRIBUTES`; each value a string ≤ 256, number,
boolean or null — except `tags` and `datastore_refs`, arrays of strings; morefs as their value; times ISO UTC). Property paths are the collector's; every path is
**unverified** per version unless the variant marks say otherwise (§ Versions):

| type | attributes (key ← vSphere property) |
|---|---|
| `vm` | `power` ← `runtime.powerState` (`on` / `off` / `suspended`); `host_ref` ← `runtime.host`; `cluster_ref` (derived: the host's cluster); `folder_path` (derived: the VM-folder chain below the datacenter, `/`-joined, ≤ 256); `resource_pool_ref` ← `resourcePool`; `guest_os` ← `config.guestFullName` (else `summary.guest.guestFullName`); `ip` ← `guest.ipAddress`; `ips` ← `guest.net[].ipAddress` (≤ 16, joined `,`); `hostname` ← `guest.hostName`; `tools` ← `guest.toolsRunningStatus` (`running` / `not_running` / `executing_scripts`); `tools_version_status` ← `guest.toolsVersionStatus2`; `heartbeat` ← `guestHeartbeatStatus` (`green` / `yellow` / `red` / `gray`); `cpu_mhz` ← `summary.quickStats.overallCpuUsage`; `cpu_count` ← `config.hardware.numCPU`; `mem_mb_used` ← `summary.quickStats.guestMemoryUsage`; `mem_mb` ← `config.hardware.memoryMB`; `snapshot_count`, `snapshot_oldest` (ISO), `snapshot_oldest_age_d` (derived at read time) ← `snapshot.rootSnapshotList` (walked, depth ≤ 32); `datastore_refs` ← `datastore` (array of morefs, ≤ 16; internal: the API resolves it into `InfraObject.datastores` with names — reading S1-F1); `guest_disk_max_pct` (derived from `guest.disk[]` capacity / freeSpace; null without guest info); `template` ← `config.template` (templates are listed, never promoted by rules; **[1.9] owner round §4**: a template stays a `vm` object with `template: true`, but is counted apart — `template` / `removed_template` in `inventory_counts`, never `vm` / `removed_vm` — is left out of its host's `vm_count`, of the conditions and of object views over `vm`, and is listed only with `vm_kind=template` / `all` of `GET /api/infra/objects`); `annotation` — **not read** (free text that may hold secrets); `tags` (an **array** of tag names, ≤ 32, each ≤ 128, no separator joining — reading S1-F1; from the tagging service, § Tags); `boot_time` ← `runtime.bootTime` |
| `host` | `connection` ← `runtime.connectionState` (`connected` / `disconnected` / `not_responding`); `power` ← `runtime.powerState` (`on` / `off` / `standby` / `unknown`); `maintenance` ← `runtime.inMaintenanceMode` (bool); `overall` ← `overallStatus`; `cluster_ref`; `version` ← `summary.config.product.version`; `build` ← `summary.config.product.build`; `mgmt_ip` (first `config.network.vnic[].spec.ip.ipAddress` of a management vmknic, **unverified** how to tell management vmknics apart per version; fallback the name when it is an address); `cpu_mhz` ← `summary.quickStats.overallCpuUsage`; `mem_mb_used` ← `summary.quickStats.overallMemoryUsage`; `boot_time` ← `runtime.bootTime`; `vm_count` (derived; **[1.9] owner round §4**: VMs only, templates not counted, as vSphere lists them under "VM Templates") |
| `cluster` | `ha` ← `configurationEx.dasConfig.enabled`; `drs` ← `configurationEx.drsConfig.enabled`; `admission_control` ← `configurationEx.dasConfig.admissionControlEnabled`; `hosts`, `effective_hosts` ← `summary.numHosts` / `numEffectiveHosts`; `overall` ← `overallStatus` |
| `datastore` | `capacity`, `free` ← `summary.capacity` / `freeSpace` (bytes); `accessible` ← `summary.accessible`; `ds_type` ← `summary.type`; `url` ← `summary.url`; `overall` ← `overallStatus`; `maintenance` ← `summary.maintenanceMode` |
| `datacenter`, `folder`, `resource_pool` | none beyond `name` / `parent_ref` (they exist for the folder path and the filters) |

**Write rules** (normative, the F0 attribute-refresh pattern): the collector's inventory deltas (architecture
§ IT.6.3) are applied in the batch writer — only rows whose `name`, `parent_ref`, `attributes` or `deleted_at` changed
are written, in **one** batched `UPDATE … FROM unnest(…)` / `INSERT … ON CONFLICT` per write batch; `last_seen` is
written at most once per `infra_vsphere_resync_interval_s` per row. An object that leaves the property collector's view
(`exit` in the update set) gets `deleted_at = now` (once). **Flood guard:** a full re-sync (reconnect, truncated
update, daily re-sync) that returns **zero** objects of a type where rows of that type exist, or fewer than half of
them while the session saw an error, is a **collection failure** (collection status), not "everything deleted" — the
F0 rule "whole set gone" applied to inventory. An object that reappears (same `ref`) gets `deleted_at = NULL`.

**Retention of removed objects.** A row with `deleted_at` older than **`infra_inventory_removed_retention_days`**
(setting, default **30**, reason: "how long a VM deleted in vCenter stays visible as 'no longer exists'") is purged by
the collector's hourly housekeeping — **except** while `device_id` is set (the device keeps its "source object no
longer exists" mark until the user decides; owner decision D17). Visible meanwhile with the filter "include removed".

**Change events.** A change of `power`, `host_ref` (vMotion), `connection`, `maintenance`, or a condition state
writes one `infra_object_change` event (kind below) — debounced: written only when the new value is still the same
`infra_object_change_debounce_s` (setting, default **60**) later, and collapsed like `track: event` (more than 3
changes of one object in 1 h → one opening "changing often" event and one closing summary, the IT-X15 texts with
the object name as label). Events carry `device_id` = the vCenter device (and the object's own device when promoted,
in `details.object_device_id`) and `details: {"object_id", "ref", "type", "field", "from", "to"}`. **Lead ruling
(S1-08, 2026-12-03): `details` is future** — the shared `events` table gets no new column now; the information is in
the message (`netmon.infra.inventory.changes.Change.details()` builds the object, ready for a later column).

## [infra-S1] `infra_relations` (design § 3.5)

| Column | Type | Constraints |
|---|---|---|
| id | bigint | identity PK |
| from_device_id | integer | NOT NULL FK `devices.id` ON DELETE CASCADE |
| kind | text | NOT NULL `CHECK (kind IN ('runs_on','member_of','uses_storage','managed_by','hosts_app','backed_by'))` (S1 writes the first three) |
| to_device_id | integer | NULL FK `devices.id` ON DELETE CASCADE |
| to_object_id | bigint | NULL FK `infra_objects.id` ON DELETE CASCADE |
| source | text | NOT NULL `CHECK (source IN ('vsphere','manual'))` (S1: `vsphere` only; `manual` arrives with the slice that offers it) |
| binding_id | integer | NULL FK `template_bindings.id` ON DELETE CASCADE — the binding whose inventory wrote it (NULL for `manual`) |
| updated_at | timestamptz | NOT NULL DEFAULT now() |

`CHECK (num_nonnulls(to_device_id, to_object_id) >= 1)`; `CHECK (to_device_id IS DISTINCT FROM from_device_id)`;
`UNIQUE (from_device_id, kind, COALESCE(to_device_id, 0), COALESCE(to_object_id, 0))` (expression index);
`ux_infra_relations_runs_on (from_device_id) WHERE kind = 'runs_on'` (a device runs on at most one host);
`ix_infra_relations_to (to_device_id)`; `ix_infra_relations_object (to_object_id) WHERE to_object_id IS NOT NULL`
(reading S1-M: the `ON DELETE CASCADE` lookup when a purge or a binding delete removes many objects). Constraint names:
`infra_relations_target_check`, `infra_relations_self_check`, `ux_infra_relations`.

S1 writes, from the inventory, **only between objects that are devices** (`infra_objects.device_id` set):

| kind | from → to | written when |
|---|---|---|
| `runs_on` | VM device → host device (`to_object_id` = the host object too) | the VM's `host_ref` object has a device; updated in the same write batch as the `host_ref` change (vMotion, HA restart) — no user action; deleted when the host has no device or the VM no longer exists |
| `member_of` | host device → the vCenter service device (`to_device_id`) **and** its cluster object (`to_object_id`; NULL for a host outside a cluster) — one row | host device created / linked; cluster change updates the row. This is what `scope=service` of the F0 views endpoints means for a vCenter ("a service device and its `member_of` members") |
| `uses_storage` | VM / host device → datastore object | from `datastore_refs`; for the impact list on the alert page (design § 7.3), no notification of its own |

Every change of a `runs_on` row asks the poller to re-check the VM device's sensors (`run_soon`, design § 7.3) and
re-evaluates its effective dependency (below). Relations of a binding are deleted with the binding (FK).

## [infra-S1] `dependency_mode = 'infra'` (design § 3.5, § 7.3; shared with the network line)

The CHECKs `devices_dependency_mode_check` and `groups_dependency_mode_check` ([2b-1]) become
`dependency_mode IN ('inherit','none','device','infra')` (append-only value). With `infra`, `dependency_device_id`
and `dependency_sensor_id` are stored NULL (API `422` otherwise, loc `["body","dependency","device_id"]`).

**Effective parent** ([2b-1] § Effective dependency, one step added; `netmon.services.dependencies.effective_parent`):
- device `D.dependency_mode = infra` → parent = the `to_device_id` of D's `runs_on` relation (source `infra`); no
  relation → no parent;
- `inherit` reaching a group whose mode is `infra` → the same rule for D ("each VM below depends on its own host"),
  source `infra`, `group_id` = that group; a device below without a `runs_on` relation (a physical server in the same
  group) → **no parent** (never the group's own dependency device: an `infra` group has none);
- while `feature_infra_virtualization_enabled` is OFF, `infra` resolves as **none** everywhere (OFF = no effect).

**Dependency sensor** of a host parent: the configured rule of [2b-1] (the host's primary `ping` sensor), else — new —
the host device's **availability sensor of a binding**: the sensor of the template sensor marked `availability: true`
(schema-2 key below; in `vmware_esxi_host` the `state` sensor), else "whole device". Parent down, `unreachable`
statuses and messages, transitivity and the H2 rule are unchanged. Cycles cannot arise from `runs_on` (VM → host only;
a host has no `runs_on`), and `find_cycle` still runs on every dependency / move change.

**Schema-2 addition** (`sensors[]`, additive; F0 file format): `availability: bool` (default false; at most one per
template — `only one sensor can be the availability sensor`); ignored for schema 1.

## [infra-S1] Host maintenance mode = maintenance window (design § 7.3, protection ON)

Setting **`infra_maintenance_follows_host`** (protection, default **true**, off switch in Protections). While ON and a
host **device** is in vSphere maintenance mode (`host.maintenance = true`), NetworkMonitor keeps **one** maintenance
window open for it, so alert suppression, reports, the timeline and the `maintenance` events work exactly as for a
window an admin created:
- `maintenance_windows` gains **`infra_follow`** `text NULL CHECK (infra_follow IN ('host'))` (shared table; NULL for
  every existing and user-made window). A follow window has `scope = 'device'` (the host device), `kind = 'once'`,
  `starts_at` = the moment the host entered maintenance mode, `created_by` NULL, `name` "Host maintenance mode: <host
  name>" (≤ 128), `comment` "Opened by NetworkMonitor because vCenter reports the host in maintenance mode; closes when
  the host leaves it."
- **Coverage:** a window with `infra_follow = 'host'` covers its device **and every device whose current `runs_on`
  relation points to that device** (the VMs on the host; `MaintenanceTracker` reads the relations in the same
  evaluation — one query). Non-follow windows: unchanged. **Reports (lead ruling on S1-08):** availability reports
  read device-scoped `maintenance` started / ended events, so the tracker writes those events for each device covered
  **only through `runs_on`** when that coverage starts or ends (enter, leave, vMotion to another host, window end) —
  the VM's report rows count the host's maintenance as maintenance, not downtime; bounded by the VMs on the hosts in
  maintenance.
- **End:** `ends_at` is kept at `now + infra_maintenance_follow_horizon_s` (setting, default **3600**, reason: "if
  NetworkMonitor stops hearing from vCenter, suppression ends on its own instead of lasting forever"), extended by the
  inventory writer at most every horizon / 4; when the host leaves maintenance mode, the host device is deleted, the
  setting or the feature goes OFF, `ends_at = now` (the window then ends through the normal evaluation, writing the
  "ended" event). Never re-opened for the same maintenance period after a user deleted it (editing a follow window is refused,
  network-line lead condition 2026-12-03; the user's choice wins; the host object's `attributes.maintenance_window_id` remembers it until the host leaves maintenance).
- Hosts without a device (no host devices confirmed) open no window; the conditions still honour maintenance from
  the inventory (§ Inventory conditions).

## [infra-S1] `template_bindings` additions (collection through the vCenter)

| Column | Type | Constraints |
|---|---|---|
| via_binding_id | integer | NULL FK `template_bindings.id` ON DELETE CASCADE — a host binding whose data comes **through** a vCenter binding (the host device has no credential of its own to use) |
| object_ref | varchar(64) | NULL — the managed object this binding reads (the host's moref); `CHECK ((via_binding_id IS NULL) = (object_ref IS NULL))` |

A `vmware_esxi_host` binding on a host device created or linked from a vCenter has both set: its jobs run on the
vCenter's session (same session, same mirror, same credential, same back-off pair), restricted to `object_ref`; the
host device's own `vsphere` credential (if any) is not used. A standalone ESXi binding has both NULL and uses the
device's own credential. Unbinding a vCenter applies the unbind's `sensors` choice to its via-bindings too (api.md).
**Created or linked (reading S1-10, lead accepted):** the inventory object records how its device came to be —
`attributes.device_origin` = `created` (a host device or a promoted VM this vCenter created) or `linked` (a
pre-existing device it linked); a key the inventory writer keeps across full re-reads. The unbind's `devices` choice
pauses / deletes only `created` devices; `linked` ones are only unlinked. With `devices = keep` the kept devices become
**ordinary devices, no longer linked to vCenter** (no `infra_source`, no mark: the objects go with the binding) — lead
ruling on S1-10, 2026-12-03.

## [infra-S1] Credential kind `vsphere` (node table; design § 3.7)

Registered in `conn_profiles.NODE_KINDS` exactly like F0's `http_api` (profiles, node credentials, inherit / manual /
profile, sealing with owner `node_credential:<id>` / `conn_profile:<id>`, write-only, rekey, "copy into manual",
usage counts through the IT-X17 chain):

`{"username": str (1–256), "password": secret, "port": 1–65535 (default 443), "verify_tls": true, "ca_pem": str |
null, "pinned_sha256": str | null}` — **TLS exactly as `http_api`** (data-model § [infra-F0] `node_credentials`,
`infra/kinds/tlspin.py` semantics): `verify_tls` default **true** with the system trust store plus `ca_pem`;
`verify_tls: false` only together with `pinned_sha256` (64 lowercase hex), else `422`; a pin with `verify_tls: true`
is checked as well. The pin is checked **by the collector's own TLS wrapper after the handshake and before the first SOAP request** (never by pyVmomi's `thumbprint`, which 9.1.2.0 checks only as a fallback after a failed chain verification — correction from S1-Q0) (the credential is never
sent to an unpinned server; asserted by a test). No credential resolved → the collection fails `error_step: auth`,
`error_class: no_credentials` ("No vSphere credentials"), no back-off. Login failures (`vim.fault.InvalidLogin`) are
`auth_failed` and count for the F0 back-off (two failures → paused, so a changed password never locks the SSO account).

## [infra-S1] `infra_vsphere_sources` (one per vCenter / standalone ESXi binding)

| Column | Type | Constraints |
|---|---|---|
| binding_id | integer | PK, FK `template_bindings.id` ON DELETE CASCADE |
| api_type | text | NULL — `VirtualCenter` / `HostAgent` (from `about.apiType`); no CHECK (reading S1-M: a value the vendor adds must not fail the write) |
| hosts_group_id | integer | NULL FK `groups.id` ON DELETE SET NULL — target group of host devices, chosen in the host preview |
| hosts_confirmed_at | timestamptz | NULL — NULL = the host preview was not confirmed: **no host device is created** |
| hosts_auto_add | boolean | NOT NULL DEFAULT true — after confirmation, hosts added to vCenter later become devices automatically (owner decision 2); the admin may switch it off |
| privilege_state | text | NOT NULL DEFAULT 'not_checked' `CHECK (privilege_state IN ('not_checked','read_only','excess','unknown'))` |
| privileges_excess | jsonb | NOT NULL DEFAULT '[]' — sorted privilege ids beyond read (≤ 2 000), with the entities where they were found (`[{"privilege", "entities": [name ≤ 5], "more": n}]`) |
| privileges_digest | char(64) | NULL — SHA-256 of the sorted excess privilege ids (newline-joined) |
| privileges_checked_at | timestamptz | NULL |
| privilege_method | text | NULL — `has_privilege_on_entities` \| `fetch_user_privileges` \| `none` (what the check could use on this version); no CHECK (reading S1-M: validated in code) |
| risk_accepted_digest | char(64) | NULL — the `privileges_digest` an admin accepted |
| risk_accepted_at | timestamptz | NULL |
| risk_accepted_by | integer | NULL FK `users.id` ON DELETE SET NULL |
| last_update_at | timestamptz | NULL — last inventory update applied |
| inventory_counts | jsonb | NOT NULL DEFAULT '{}' — `{"vm": n, "template": n, "host": n, …, "removed_vm": n, "removed_template": n}` written with each update batch. **[1.9] owner round §4**: `vm` / `removed_vm` exclude VM templates (`attributes.template` = true), counted in `template` / `removed_template` (a row written before this rule reads 0 for the template keys until the next batch) |
| pending_hosts | jsonb | NULL — **[S1-14]** the bind dialog's host choice (`{"group_id", "auto_add", "overrides", "actor": {"type", "user_id", "name", "token_id", "ip"}}`) until it is applied: written in the bind transaction; host devices need the stored inventory, so the inventory writer's after-commit hook claims it (read and cleared in one statement) after the binding's first inventory write and applies it as `hosts/confirm` would, audited `infra_vsphere.hosts_confirm` as the binding user; a failure puts it back for the next write. Survives a restart (lead ruling on S1-14 reading 1: a user's decision is never dropped) |

Created with the binding of `vmware_vcenter` (or a standalone `vmware_esxi_host`), deleted with it.

**Privilege check and the block — owner decision 4 (2026-12-03), as recorded:** "the connection test reads the
connected account's effective privileges … and lists every privilege beyond read. **Protection ON by default:**
collection does not start with such an account until an admin explicitly accepts the risk for that vCenter ('I
accept the risk'), which is audited and leaves a permanent warning mark on the vCenter device; the acceptance can be
withdrawn. Where the privileges cannot be read reliably on a version, the behaviour there is warning-only, and the
owner is told." Contract:
- **Read set** (code constant): `System.Anonymous`, `System.Read`, `System.View` — the privileges of the built-in
  Read-only role (**unverified** per version; vcsim's role list is not the vendor's).
- **Check** (at the connection test, in the bind preview, at the first connect of a session, then every
  `infra_vsphere_privilege_check_interval_s`, default 86 400): the collector asks
  `AuthorizationManager.HasPrivilegeOnEntities` for the current session over the root folder, every datacenter,
  cluster, host, folder, resource pool and datastore of the inventory (not VMs: too many; batched ≤
  `infra_vsphere_privilege_batch` entities per call, default 200), with the full `privilegeList` minus the read set.
  Where that method is missing (`MethodNotFound`) it tries `FetchUserPrivilegeOnEntities`; where both fail,
  `privilege_state = 'unknown'`, `privilege_method = 'none'`. On vcsim v0.56.2 (2026-12-03): `HasPrivilegeOnEntities`
  answers "granted" for any id and `FetchUserPrivilegeOnEntities` returns the Admin role's 482 ids for any user —
  **verified on vcsim** (correction from S1-Q0, f9297d1): vcsim models no privileges, so the read-only, excess and
  "cannot read" cases are tested through the S1-Q0 privilege shim's profiles; on vCenter 7.0 / 8.0 / 9.x
  whether a Read-only session may call either for itself is **unverified** (the real-environment stop (infra-monitoring.md § 11)).
- **State:** `read_only` (nothing beyond the read set) → collect. `excess` → **collection blocked** unless
  `risk_accepted_digest = privileges_digest`: the (device, source) collection state is `blocked` (new value, below),
  the collection-status sensor is `down` "Collection blocked: the vCenter account has more than read rights (N
  privileges) — accept the risk or use a read-only account", no query is sent beyond the session login, the check
  itself and the logout. `unknown` → **warning only**: collection runs, the vCenter device carries the warning mark
  "Privileges could not be read on this version", the status sensor stays `up` with that text appended; the owner is
  told through the release notes (decision: "warning-only, and the owner is told").
- **A different excess set later** (a privilege added, so the digest changes) blocks again until accepted again; a
  smaller set that is a subset of the accepted one keeps the acceptance (digest recomputed and stored as accepted, audit
  `system`). Withdrawing the acceptance blocks at once.
- **Off switch** (owner rule 2): setting **`infra_vsphere_block_excess_privileges`** (protection, default **true**).
  OFF → `excess` is warning-only like `unknown` (still checked, still marked, still audited).
- **Warning mark** (permanent while it applies): the vCenter device carries `infra_warnings` (api.md) —
  `excess` not accepted → `excess_privileges` (whether collection is blocked or the protection is OFF: a blocked
  vCenter is visible in the tree, not only through its status sensor — lead ruling 2026-12-03, S1-07c);
  `excess` accepted → `excess_privileges_accepted`; `unknown` → `privileges_unknown`. The protection switch does not
  change the mark.

`infra_collection_state.state` CHECK gains **`blocked`**; `error_class` gains `excess_privileges` (a code value: `error_class` has no CHECK, so the migration does nothing for it — reading S1-M). A blocked state
never counts for back-off and is left only by an acceptance, a new check that finds `read_only`, or the switch OFF.

## [infra-S1] ESXi hosts as devices (owner decision 2, 2026-12-03)

As recorded: "when a vCenter is bound, every ESXi host it reports becomes a device (`infra_kind = hypervisor`, template
`vmware_esxi_host`, `member_of` its cluster) **after a preview**: the user sees the hosts found, picks the target group
and confirms. A host added to vCenter later is added automatically with one `infra_sync` event; a host removed from
vCenter is marked 'source object no longer exists' and is never deleted automatically (keep / pause / delete is the
user's choice). A per-vCenter cap applies (setting, default 200, reason: 'a mistaken binding must not create a flood of
devices')." Contract:
- **Preview** (in the bind dry run and again any time before / after confirmation): every `host` object with, per
  host, `match` = an existing device with the same name (case-insensitive, also the short name before the first dot)
  or whose `host` equals the host's `mgmt_ip` — a unique match is offered as **link** (the existing device becomes the
  host device: `infra_kind` set to `hypervisor` with the user's confirmation, binding added), else **create**; the user
  may set **skip** per host. Nothing is created before the confirmation. Match candidates are only devices not
  already linked to an inventory object and **never a vCenter's own device** (the device of a `vmware_vcenter`
  binding or the source of inventory objects; e.g. vcsim reports every host at the vCenter's address). A device that
  is the only match of **several** hosts is not unique: those hosts are `ambiguous` ("needs a decision", `match`
  null), never linked automatically; a `link` override for them → `422` at `body.overrides.<ref>`. Confirm
  re-checks each link target in its transaction (linked meanwhile → skipped), so one device never gets two objects.
  The same candidate rule applies to the suggestions and `link` of VM promotion (`422` at `body.link.<object id>`
  for a vCenter's device, an already-linked device or one device named twice).
- **Confirm:** target group (required), per-host overrides, `auto_add` (default true). Creates / links in one
  transaction per batch of ≤ 100 hosts: device `name` = host name, `host` = `mgmt_ip` or the name, `infra_kind =
  'hypervisor'`, a `vmware_esxi_host` binding with `via_binding_id` / `object_ref`, a `member_of` relation, the
  dependency mode untouched (hosts have no parent by default). One audit entry `infra_vsphere.hosts_confirm` and one
  `infra_sync` event ("12 ESXi hosts added from vCenter VC1", ≥ `infra_instance_event_threshold` → one summary).
- **Cap:** **`infra_vsphere_host_device_cap`** (setting, default **200**, range 0–100 000, reason as quoted). Hosts
  beyond the cap are not created and are listed "not added (limit)"; one warning event. The cap counts host devices
  linked to this vCenter (created or linked).
- **Later additions** (`hosts_auto_add` true): a new host object → created / linked automatically (unique match →
  link, ambiguous match → **not** added, listed "needs a decision" in the preview), audited `system`
  (`infra_vsphere.host_add`), one `infra_sync` event per update batch.
- **Removal:** a host object with `deleted_at` whose `device_id` is set → the device shows "source object no longer
  exists" (api.md `Device.infra_source.exists = false`); its binding's sensors read `unknown` "The host no longer
  exists in vCenter"; nothing is paused or deleted until the user chooses keep / pause / delete (existing device
  actions). Mapping (lead ruling on S1-F4, 2026-12-03): **keep** = no request, the mark stays (it is information, never
  hidden); **pause** = the existing device `PATCH` with `enabled: false`; **delete** = the existing device delete with
  its confirmation. No new endpoint.
- Skipped hosts and hosts over the cap stay inventory objects (filterable, promotable by hand from the hosts list).

## [infra-S1] VMs: promotion (owner decision D17, 2026-12-02)

"Inventory list + manual promote per VM, and **promotion rules** (folder / tag / name pattern (RE2) / power state) that
promote matching VMs into a chosen group with chosen templates and `dependency_mode = infra`. Rules are **OFF by
default**; each rule shows a preview count before it is enabled; a per-vCenter cap applies (setting, default 200, with
the reason 'a mistaken rule must not create thousands of devices'; raising it is allowed)."

**Promote** (manual or by a rule) = in one transaction: create the device (`name` = VM name, `host` = the VM's `ip`
when present, else its `hostname`, else the name; `infra_kind = 'vm'`; `group_id` = the chosen group;
`dependency_mode = 'infra'`), set `infra_objects.device_id`, write the `runs_on` relation when the host has a device,
add a `ping` sensor when `add_ping` (default true; omitted when the VM has no address — the dialog says so), apply /
bind each chosen template (schema-1 apply or schema-2 bind with defaults; a template that cannot apply is reported per
VM, never fatal). A VM that already has a device → `skipped: already_device`; a VM template (`attributes.template`) →
`skipped: vm_template`; a removed object → `skipped: removed`. Linking an existing device instead of creating one is
offered when its name / host matches uniquely (as for hosts).

**`infra_promotion_rules`**

| Column | Type | Constraints |
|---|---|---|
| id | integer | identity PK |
| binding_id | integer | NOT NULL FK `template_bindings.id` ON DELETE CASCADE |
| name | varchar(128) | NOT NULL; `UNIQUE (binding_id, lower(name))` |
| enabled | boolean | NOT NULL DEFAULT **false** |
| match | jsonb | NOT NULL — `{"folder"?: [path prefix ≤ 256] ≤ 20, "tag"?: [tag name ≤ 128] ≤ 20, "name_regex"?: RE2 ≤ 200, "power"?: ["on" \| "off" \| "suspended"]}`; AND of the given keys, OR within a list; at least one key — `a rule needs at least one condition` |
| group_id | integer | NULL FK `groups.id` ON DELETE SET NULL — NULL after the group was deleted: the rule is **disabled** by the same transaction (event, audit `system`) |
| templates | jsonb | NOT NULL DEFAULT '[]' — template ids (≤ 10), each validated at save (`unknown template: X`) |
| add_ping | boolean | NOT NULL DEFAULT true |
| sort_order | integer | NOT NULL DEFAULT 0 — first matching enabled rule wins for a VM |
| definition_digest | char(64) | NOT NULL — SHA-256 of the canonical JSON of `match`, `group_id`, `templates`, `add_ping` |
| previewed_digest | char(64) | NULL — the `definition_digest` whose preview an admin last fetched (enabling requires equality) |
| last_run_at | timestamptz | NULL |
| last_result | jsonb | NULL — `{"matched", "promoted", "already", "capped", "errors": [≤ 10 texts]}` |
| created_by | integer | NULL FK `users.id` ON DELETE SET NULL |
| created_at, updated_at | timestamptz | NOT NULL DEFAULT now() |

- **Preview before enable:** a rule is stored disabled; `PATCH enabled: true` requires `preview_digest` =
  `definition_digest` of the rule as stored, obtained from the rule's preview (else `409 preview_required`). A PATCH
  that changes `match` / `group_id` / `templates` / `add_ping` of an **enabled** rule must carry the `preview_digest`
  of the new definition (from `POST …/promotion-rules/preview` with the new body), else `409 preview_required` and
  nothing changes — an enabled rule never runs a definition nobody previewed.
- **Evaluation:** at every inventory update batch for VMs that are new or whose `folder_path` / `tags` / `name` /
  `power` changed, and for all VMs when a rule is enabled; first matching enabled rule (by `sort_order`, then id).
- **Cap:** **`infra_vm_autopromote_cap`** (setting, default **200**, range 0–100 000, reason as quoted). Counted per
  vCenter binding: VM objects of that binding with `device_id` set (promoted manually or by rules). When a rule would
  exceed it, it promotes up to the cap, nothing beyond, records `capped` in `last_result`, writes **one** warning
  event per rule and run where the capped count grew (the F0 cap-event rule), and its preview shows `over_cap`.
  Manual promote of up to 100 VMs per request is **not** stopped by the cap (an explicit choice per VM) but counts
  toward it; the dialog states the count against the cap.
- Deleting a rule never touches devices it created. A VM that stops matching is never demoted.

**Tags.** vSphere tags are not properties of the SOAP inventory; they are read from the vSphere Automation tagging
service (`/api/cis/tagging/…` from 7.0 U2, `/rest/com/vmware/cis/tagging/…` before; **unverified** paths, variants per
version) with the same credential over the egress-guarded HTTPS client, every `infra_vsphere_tags_interval_s`
(default 600). Unavailable (refused, not present) → `attributes.tags` absent, rules with `tag` conditions match
nothing and their preview says "tags cannot be read from this vCenter"; never an error of the collection.

## [infra-S1] Inventory conditions (alerts on the inventory without promoting; D17, decision 3)

As recorded: "inventory alert conditions are evaluated per object at every inventory update and feed ordinary rollup
sensors on the vCenter service device (D6: every value is a sensor or instance row), so alert rules, grouping and
maintenance apply. Shipped conditions (each on / off, thresholds editable): unexpected power-off …, snapshot older than
N days, VMware Tools not running, heartbeat lost, guest disk above N % (when guest info is available). The rollup
sensor's status text names the objects; each object's row in the list shows its own condition state; an
`infra_object_change` event is written per object state change (debounced)."

**`infra_inventory_conditions`** — one row per (vCenter binding, condition), created with the binding:

| Column | Type | Constraints |
|---|---|---|
| binding_id | integer | FK `template_bindings.id` ON DELETE CASCADE |
| condition | text | `CHECK (condition IN ('power_off_unexpected','snapshot_age','tools_not_running','heartbeat_lost','guest_disk_full'))` |
| enabled | boolean | NOT NULL |
| params | jsonb | NOT NULL — per condition (below) |
| sensor_id | integer | NULL FK `sensors.id` ON DELETE SET NULL — the condition's rollup sensor |
| updated_at | timestamptz | NOT NULL DEFAULT now() |

PK `(binding_id, condition)`.

| condition | object state | params (default; range) | default |
|---|---|---|---|
| `power_off_unexpected` | `down` | `alert_every_power_off` (false) | ON |
| `snapshot_age` | `warning` at ≥ `warning_days`, `down` at ≥ `down_days` (oldest snapshot) | `warning_days` (3; 1–3650), `down_days` (14; 1–3650, ≥ warning) | ON |
| `heartbeat_lost` | `down` when `power = on`, tools installed and `heartbeat = red` | — | ON |
| `tools_not_running` | `warning` when `power = on` and `tools ≠ running` | `only_installed` (true: VMs without Tools installed are not counted) | ON |
| `guest_disk_full` | `warning` at ≥ `warning_pct`, `down` at ≥ `down_pct` of `guest_disk_max_pct` | `warning_pct` (85; 1–100), `down_pct` (95; 1–100, ≥ warning) | ON |

Defaults are the template's shipped values; **the bind preview lists every condition with the number of VMs it would
flag right now**, and the admin switches any off before confirming (owner rule 4: the choice before anything alerts).
Objects excluded from every condition: VM templates, removed objects, and objects whose **host is in maintenance mode**
or that a NetworkMonitor maintenance window covers (promoted VMs and host devices). The exclusion blocks **new** hits and
clears the non-sticky states; an unexpected power-off raised **before** the maintenance stays (lead ruling on S1-11
reading 2: maintenance never hides an earlier problem).

**Evaluation (S1-11, as built).** In the inventory writer's update batch, after the objects are written: the VMs the
delta touched; every VM after a full re-read, a params / switch change, a host maintenance-mode change, and hourly
(`snapshot_age` moves with time). Changed states are stored in one statement. Each object state change is an
`infra_object_change` event through the same debounce / collapse as the other tracked fields, as the field
`condition:<condition>` — e.g. "VM web01: Unexpected power-off down (power-off source unknown)", "VM web01: Old
snapshots cleared". The rows of `infra_inventory_conditions` and the sensors are created at bind (S1-14), or on first
use for a binding made earlier.

**Unexpected power-off — owner decision 3 (2026-12-03), as recorded:** "a VM that was on and is now off alerts
unless (a) the power-off was initiated by a vCenter user (a task / event with a user name), (b) the VM or its host
was in maintenance, or (c) a clean guest shutdown is recognisable (VMware Tools). When the source cannot be
determined, it **alerts** and the text says 'power-off source unknown'. A per-condition switch 'alert on every
power-off' restores the plain behaviour." Contract:
- Trigger: `power` changes `on` → `off` in an inventory update (not `on` → `suspended`; not a VM first seen off).
- Classification (collector, within `infra_vsphere_poweroff_lookback_s` = 600 s before the change): (a) a power-off /
  shutdown / reset task or event of that VM whose `userName` is non-empty → expected ("powered off by <user>");
  (b) the VM's host was in maintenance mode at the change, or a maintenance window covered the VM's or its host's
  device → expected; (c) a guest shutdown event or the guest state `shuttingDown` seen before `off` → expected ("shut
  down from the guest"); otherwise → **alert**, detail "power-off source unknown". vcsim records the power-off task
  with `TaskReasonUser` and a user name (**verified on vcsim**); which events vCenter writes for each source, and
  whether an internal user (e.g. a solution user) appears as a user name, is **unverified** (checked on vcsim first and
  at the real-environment stop (infra-monitoring.md § 11)); where it is not possible, every power-off is "source unknown".
- `alert_every_power_off: true` → every `on` → `off` change is `down` with the source in the detail when known.
- The state stays until the VM is powered on, removed, or the admin acknowledges the condition sensor (ordinary
  acknowledge) — a powered-off VM is not "fixed" by time.

**Condition sensors.** One sensor per enabled condition on the vCenter service device, type `vsphere`,
`origin = 'template:vmware_vcenter'`, **an additional `config` form** of binding sensors (F0 § Sensor types):
`{"binding_id": B, "query": "inventory.condition", "condition": "<condition>"}` — collected by the inventory
writer, never by a query. Channels `down_count` (`down_max: 0`) and `warning_count` (`warning_max: 0`), unit `count`;
status message "<n> VMs: <names ≤ 10>, +k more" with the worst state first. Thresholds, alert rules, grouping,
maintenance and acknowledge apply (D6). Switching a condition **off** pauses its sensor ("Condition turned off") and
clears the objects' state for it (no recovery notification is sent for a paused sensor); **on** resumes it.
Changing params re-evaluates every object at the next update batch. A sensor whose values did not change is
re-written (last check, measurements) at most every 60 s.

## [infra-S1] vCenter alarms rollup (owner decision 5, 2026-12-03)

As recorded: "triggered vCenter alarms feed one rollup sensor on the vCenter service device that **alerts**, except
alarms that duplicate our own sensors (datastore usage, host connection / power, hardware health, host and VM CPU /
memory), which are **excluded by default** through an editable exclude list on the binding; every triggered alarm
(excluded or not) is always shown in the 'alarms' view and on the dashboard. One problem → one alert."
- The exclude list is the `vmware_vcenter` **binding param `alarm_exclude`** (`string_list`, max 200 items, each a
  built-in alarm's system name `alarm.<Name>` or an alarm's exact name), edited through `PATCH /api/bindings/{id}`
  (audited `binding.update`). The shipped default (**unverified** identifiers, from VMware documentation and vcsim;
  checked at the real-environment stop (infra-monitoring.md § 11)): `alarm.DatastoreDiskUsageAlarm`, `alarm.HostConnectionStateAlarm`,
  `alarm.HostConnectivityAlarm`, `alarm.HostPowerStateAlarm`, `alarm.HostCPUUsageAlarm`, `alarm.HostMemoryUsageAlarm`,
  `alarm.VmCPUUsageAlarm`, `alarm.VmMemoryUsageAlarm`, `alarm.HostHardwareFanAlarm`, `alarm.HostHardwarePowerAlarm`,
  `alarm.HostHardwareTemperatureAlarm`, `alarm.HostHardwareVoltageAlarm`, `alarm.HostHardwareSystemBoardAlarm`,
  `alarm.HostHardwareStorageAlarm`, `alarm.HostHardwareMemoryAlarm`, `alarm.HostHardwareProcessorAlarm`. vcsim
  v0.56.2 defines only `alarm.HostErrorAlarm` and `alarm.VmErrorAlarm` (**verified on vcsim**), so tests define their
  own alarms.
- The `alarms` query (kind `vsphere`, mode `alarms`, architecture § IT.6.2) returns one row per triggered alarm state
  (`key` = alarm moref + `/` + entity moref; `system_name`, `name`, `status` red / yellow, `entity_type`,
  `entity_name`, `time`, `acknowledged`, `excluded` (matched by `exclude: {param: alarm_exclude}`)) into the
  attributes-only instance set `alarms`; the rollup `alarms` counts `status = red` and not excluded (`down_max: 0`) and
  `status = yellow` and not excluded (`warning_max: 0`); its status text names the alarms. The `alarms` view lists all
  rows with the `excluded` column.
- **Why an object is red / yellow (ESXi finding 3, owner decision 2026-12-07: red stays `down`).** `overallStatus` is
  vCenter's alarm rollup; the shipped mappings are unchanged (host / VM / cluster / datastore `overall`: red → `down`,
  yellow → `warning`, green → `up`, gray → `unknown`; no setting, no template version change). In `objects` mode every
  requested field whose path is `overallStatus` gets a companion row cell `<field>__why` (collector
  `interface.WHY_SUFFIX`): the alarms triggered on that object itself, red first then by name, at most 3 then
  "+N more" (a definition not read: its system name, else the alarm moref; none: null). It is read from the mirrored
  `triggeredAlarmState` and the session's alarm-definition cache — no call per object; definitions not cached yet:
  one call for the job, the same one the `alarms` mode makes. A value-mapped channel whose `from` field has a
  `__why` cell and that sets `warning` / `down` words its part of the status message `<key>: <raw value> — <why>`
  ("overall: red — Host storage connectivity") instead of `<key>: <status>` ("overall: down", still the text when
  no alarm is known). The message is the English network-line `status_message` (api.md "Server-written texts");
  the alarm names are vCenter's own.

## [infra-S1] Capacity forecast `days_to_full` (design § 7.1; task S1-15, shared with S2)

One computation for every capacity sensor of the infrastructure line — S1 datastores now, S2 pools / volumes /
LUNs and filesystems later. Nothing in it is vSphere-specific; S2 only adds the channel to its templates.

- **Template side.** A schema-2 channel with `compute: {op: forecast_days, total: <field>, free: <field>}` (or
  `used:` instead of `free:`, exactly as `pct_used`), on a scalar sensor or an instance set's `sensor`. Convention:
  channel key `days_to_full`, unit `d`, `warning_min: 30`, `down_min: 7` (the design's defaults). These are ordinary
  **channel thresholds**: user-adjustable per sensor (`PATCH` of the channel, bind-time `ChannelOverride`) like the
  percentage thresholds next to them — not settings. The forecast never replaces the percentage channels; both exist,
  and the sensor's status is the worst of its channels as today.
- **History (stored, no remote call).** Each evaluation of the channel updates a ring of **daily maxima** of the used
  fraction (`used / total`, 0–1) in `sensors.state.infra_forecast.<channel key>`: `[[day, max_fraction], …]`, `day`
  = days since 1970-01-01 in UTC, one point per day (today's point is the maximum so far), at most **30 points**
  (the largest window; older points dropped). Internal: never in any API answer, frame or export; a sensor whose
  `state` is reset (existing rules, e.g. a type change) starts over. A row without a usable `total` (missing, 0 or
  negative) or `used` / `free` writes no point. The fraction, not bytes, is kept so that a datastore that is
  **grown** shows falling usage (no false alarm); the forecast returns once the new growth is a clear trend.
- **Computation (pure, `netmon.infra.sets.forecast`).** Over the points of the last `infra_forecast_window_days`
  days (today included): fewer than `infra_forecast_min_days` points (days) → state `not_enough_data`; the
  least-squares slope of fraction per day ≤ 0 → `not_growing`; coefficient of determination R² below
  `infra_forecast_min_r2_pct` / 100 → `too_noisy`; otherwise `ok` with `days_to_full = (1 − current fraction) /
  slope` (current = this evaluation's value; already full → 0), rounded to 0.1 day and capped at
  `infra_forecast_max_days`. Every state but `ok` gives the channel value **NULL** → channel status `unknown`
  (ignored by the sensor's status, the existing rule); no measurement row is written for NULL (as today). A
  `min_days` larger than the window is read as the window.
- **Explicit state.** The last evaluation's `{state, days, days_of_data, window_days}` is kept next to the ring
  (`sensors.state.infra_forecast_state.<channel key>`) and returned as `Sensor.forecast` (api.md § [infra-S1] Type
  changes) with an en / he text, so "not enough data (2 of 3 days)" is shown instead of a bare "no value".
  States and texts:

  | state | en | he |
  |---|---|---|
  | `ok` | Full in about {days} days at the current growth | יתמלא בעוד כ-{days} ימים בקצב הגידול הנוכחי |
  | `not_enough_data` | Forecast: not enough data yet ({days_of_data} of {min_days} days) | תחזית: אין עדיין מספיק נתונים ({days_of_data} מתוך {min_days} ימים) |
  | `not_growing` | Forecast: usage is not growing | תחזית: השימוש אינו גדל |
  | `too_noisy` | Forecast: usage changes too irregularly for a forecast | תחזית: השימוש משתנה באופן לא סדיר מכדי לחזות |
  | `no_capacity` | Forecast: the capacity is not known | תחזית: הקיבולת אינה ידועה |

- **Settings** (§ [infra-S1] Settings keys): `infra_forecast_window_days`, `infra_forecast_min_days`,
  `infra_forecast_min_r2_pct`, `infra_forecast_max_days` — read once per writer batch, applied at the next
  evaluation (no data rewritten: the ring holds raw daily maxima, so a changed window or threshold needs no
  migration).
- **Cost.** One JSON array of ≤ 30 pairs per forecast channel in `sensors.state`, written by the batch writer in the
  same `UPDATE` as today's `state` (only when a point changed or the state changed); no extra query, no history
  read from the measurements tables. Charts and top-N widgets keep using the hourly aggregate (design § 7.1).
- **`vmware_vcenter`.** The `datastores` set's sensor gains the `days_to_full` channel (`forecast_days` over
  `capacity` / `free`); bindings made before keep their snapshot and get the channel through the existing binding upgrade (F0: `template_version` bumped, "following upgrades"); new bindings have it at once.

## [infra-S1] Support phases and support-end dates in template metadata (S1 decision 6, owner, 2026-12-03)

**Decision (owner, 2026-12-03, S1 decision 6), as recorded:** vCenter / ESXi **7.0 is vendor-supported until the end
of VMware's technical guidance, 2027-04-02** — the owner counts technical guidance / extended vendor support as vendor
support for product rule (b) "all versions in vendor support". After that date 7.0 becomes best effort
**automatically, with no code change**; 6.7 and older stay best effort. Dates stay **unverified at the vendor** until
F0-14. The mechanism is general: every schema-2 template (and schema-1 templates once they gain `version_probe`,
design § 10.3) uses it.

**File format (schema 2, additive; F0 loader).** A `supported_versions` item is either the F0 string (a range, no end
date: supported until the template is revised — unchanged meaning) **or** a map:

```yaml
supported_versions:
  - range: ">=7.0,<8.0"
    phases:                                   # the vendor's support phases for this range, in time order
      - {phase: general, ends: 2025-10-02}
      - {phase: technical_guidance, ends: 2027-04-02}
  - range: ">=8.0,<9.0"
    phases: [{phase: general, ends: 2027-10-11}]
  - range: ">=9.0,<9.2"
    phases: [{phase: general, ends: 2027-09-17}]      # 9.0; a 9.1 range carries its own dates
best_effort_below: "7.0"
```

- `range`: an F0 version range (`invalid version range: X`). `phases`: 1–6 items, each `{phase, ends}`; `phase` ∈
  `general`, `mainstream`, `extended`, `technical_guidance`, `limited`, `self_service`, `paid_esu` (`unknown support
  phase: X`); `ends` a date `YYYY-MM-DD` (the vendor's last day of that phase) or `null` = no announced end (Modern
  Lifecycle; only the last phase may be open — `only the last phase may have no end date`); dates strictly ascending
  (`support phases must end in time order`); a map entry needs `coverage_date` (as today). Unknown keys → `unknown key`.
- **Which phases count as vendor support** (code constant `netmon.infra.bindings.version.COUNTED_PHASES`): `general`,
  `mainstream`, `extended`, `technical_guidance`, `limited` — per S1 decision 6. **Not counted:** `paid_esu` (paid
  extended security updates) and `self_service` (documentation / knowledge base only, no vendor engineer) — **S1
  decision 7 (owner, 2026-12-03)**: neither counts (the versions are marked best effort and keep working); counting them later is a one-line change of
  the constant, no file change. `support_ends` (derived) = the `ends` of the last **counted** phase (null = open). **A range with no counted phase at all** (only `paid_esu` / `self_service`) is **out of vendor support (best effort)** — never "open" (lead ruling 2026-12-03 on S1-16; `support_ends` null there does not mean open: the computation checks "no counted phase" first).
- Shipped files: every range of a shipped template **should** carry phases when the vendor publishes dates (the
  `test_template_coverage.py` warning of IT.3.13 also lists ranges without phases).

**`version_status`** (F0 § Version detection, extended; pure `version_status(meta, version, today)`): `today` = the
current date in the installation's `timezone` setting.
- version in a range whose `support_ends` is null or `today ≤ support_ends` → `supported`;
- version in a range whose `support_ends < today` → `best_effort` ("out of vendor support since <support_ends>");
- otherwise the F0 rules (below every range or `best_effort_below` → `best_effort`; gap → `best_effort`; above every
  range → `newer`; no version → `unknown`).
- **Stored value kept current without a probe:** besides the probe (bind, daily, on failure), a **daily support pass**
  (00:05 in the installation's time zone, and at start-up) recomputes `version_status` of every binding from its
  snapshot and `detected_version` — no remote call; a change writes one `infra_binding_version` event (English, stored
  column): "vCenter 7.0.3 on VC1 is now out of vendor support (technical guidance ended 2027-04-02) — best effort".
  A support status change never changes variants or sensors (only the label and the event).
- The API computes the support facts at read time (api.md `Binding.support`), so a page opened at 00:01 is already
  right.

**What the UI shows.** Next to the detected version: "vendor-supported — general support until 2027-10-11" (the
current counted phase and its end), "out of vendor support since 2027-04-02 — best effort", "newer than this template — partial"; when `days_left ≤
infra_support_end_notice_days` (setting, default **90**, range 0–730, reason: "time to plan an upgrade before a
version leaves vendor support"; 0 = no notice) a notice "vendor support ends in N days".
**Technical guidance (ESXi finding 5, 2026-12-07).** `technical_guidance` still counts (S1 decision 6: the version is
`supported`, no best effort, no event) but general support has ended — no new patches — so the UI never calls it
"vendor-supported": the version badge reads "Technical guidance only (general support ended)" / "הנחיה טכנית בלבד
(התמיכה הכללית הסתיימה)" in the warning tone (`infra.f0.version.technical_guidance`), and the support line reads
"technical guidance only (general support ended) — until 2 Apr 2027" (`infra.s1.support.reducedUntil` with
`infra.s1.support.reduced.<phase>`; open end: `reducedOpen`). The badge takes the phase from the same object's
`support` (every badge that has one: bindings, bind previews, the vCenter, ONTAP, Windows server / cluster, SQL,
Exchange and SharePoint cards).
**Reduced phases (ONTAP 9.12.1P5 round, finding 5, 2026-12-07).** The same applies to every counted phase that is not
full support: NetApp `limited` — badge "Limited support (fixes for critical issues only)" / "תמיכה מוגבלת (תיקונים
לבעיות קריטיות בלבד)", line "limited support (fixes for critical issues only) — until 28 Feb 2028" — and Microsoft
`extended` — "Extended support (security updates only)" / "תמיכה מורחבת (עדכוני אבטחה בלבד)". Badge and line use
the warning tone (`data-reduced` on the line). Only `general` / `mainstream` / `full` read "vendor-supported —
<phase>"; `self_service` / `paid_esu` are not counted, so "out of vendor support". The version status is unchanged
(`supported`: no best effort, no event). The Templates page lists per
range its phases with dates and marks "dates unverified at the vendor" while the template's `coverage_note` says so.

**Template header key `coverage_note`** (optional l10n ≤ 300, additive): free text about the source of the dates
(e.g. "Dates from a secondary source; not yet checked at the vendor") — shown on the Templates page and in the
binding's support tooltip.

## [infra-S1] Settings keys (`GET/PUT /api/settings`, admin; registered as F0 IT-X6)

| Key | Default (range) | Where | Reason / meaning |
|---|---|---|---|
| `infra_maintenance_follows_host` | **true** | Protections | host maintenance mode opens a maintenance window for the host and its VMs (design § 7.3) |
| `infra_vsphere_block_excess_privileges` | **true** | Protections | an account with more than read rights collects nothing until an admin accepts the risk (owner decision 4); OFF = warning only |
| `infra_collect_threads_vsphere` | automatic: `min(8, max(2, CPUs))` (1–64) | Limits | threads that run vSphere calls (pyVmomi is synchronous); every vCenter uses one session, so more threads help only with many vCenters |
| `infra_vsphere_update_interval_s` | 15 (5–300) | Limits | how often each vCenter is asked for inventory changes; each call returns only what changed |
| `infra_vsphere_resync_interval_s` | 86 400 (3600–604 800) | Limits | full re-read of the inventory, a guard against a missed change |
| `infra_vsphere_perf_batch` | 250 (10–5000) | Limits | entities per performance query call; protects vCenter from very large calls |
| `infra_vsphere_inventory_max_objects` | 100 000 (1000–5 000 000) | Limits | objects one vCenter may report before the collection stops with "inventory too large" (protects memory; each object ≈ 2 KiB in memory) |
| `infra_vsphere_privilege_check_interval_s` | 86 400 (3600–604 800) | Limits | how often the account's privileges are re-checked |
| `infra_vsphere_privilege_batch` | 200 (10–2000) | Limits | entities per privilege-check call |
| `infra_vsphere_tags_interval_s` | 600 (60–86 400) | Limits | how often vSphere tags are read (for promotion rules and the VM list) |
| `infra_vsphere_poweroff_lookback_s` | 600 (60–3600) | Limits | how far back tasks / events are searched to explain a power-off |
| `infra_vsphere_host_device_cap` | 200 (0–100 000) | Limits | "a mistaken binding must not create a flood of devices" (owner decision 2) |
| `infra_vm_autopromote_cap` | 200 (0–100 000) | Limits | "a mistaken rule must not create thousands of devices" (D17) |
| `infra_inventory_removed_retention_days` | 30 (1–3650) | Limits | how long an object deleted in vCenter stays visible as "no longer exists" |
| `infra_object_change_debounce_s` | 60 (0–3600) | Limits | a change of an inventory object is recorded as an event only when it lasts this long |
| `infra_support_end_notice_days` | 90 (0–730) | Limits | time to plan an upgrade before a version leaves vendor support; 0 = no notice (S1 decision 6) |
| `infra_object_picker_max` | 50 (10–1000) | Limits | rows a host / cluster picker returns per keystroke (typeahead); typing narrows the list, a long list would only slow the screen (reading S1-F1) |
| `infra_maintenance_follow_horizon_s` | 3600 (600–86 400) | Limits | a host-maintenance window ends on its own this long after NetworkMonitor last heard from vCenter |
| `infra_forecast_window_days` | 14 (7–30) | Limits | days of daily maxima the `days_to_full` trend is fitted on (design § 7.1: 7 / 14 / 30); shorter reacts faster, longer is steadier |
| `infra_forecast_min_days` | 3 (2–30) | Limits | days of data before a forecast is given; fewer points make a straight line meaningless |
| `infra_forecast_min_r2_pct` | 50 (0–100) | Limits | how well usage must follow a straight line (R² in percent) before a forecast is trusted; below it the channel reads "too irregular" instead of a misleading date |
| `infra_forecast_max_days` | 3650 (30–36 500) | Limits | longest forecast shown; a slower trend is shown as this value, since beyond it the trend says nothing useful |

`infra_inventory_change_retention_days` (design § 9.2) is **not** introduced: object changes are `infra_object_change`
events, which follow the existing event retention; a second retention for them would be a second rule for one table.

## [infra-S1] Event kinds

`events_kind_check` + **`infra_object_change`** (append-only): written per object state change as § `infra_objects`
"Change events" (message e.g. `VM web01: powered off (power-off source unknown)`, `VM db02 moved to host esx3`). The
F0 kind `infra_sync` also covers host additions / removals and promotion-rule runs that created devices or hit the cap.

## [infra-S1] Preferences (`users.preferences`, append-only; as D1-B10)

- `table.infra-vms` — the VM list's column layout, in the existing `table.<id>` family (design § 6.2 named it
  `table.infra_vms`; the family pattern allows `-` only, so the id is `infra-vms`).
- `infra.vms.view` — one-key family as `infra.server.tab` (**readings S1-F1, lead's rulings 2026-12-03**): every
  filter of the VM list is saved **except the free-text search**:
  ```
  {"filters"?: {"source"?: int,                     // the vCenter **binding id** (binding_id of GET /api/infra/objects)
                "power"?: ["on" | "off" | "suspended"],
                "condition"?: "any" | "<condition id>",
                "status"?: "up" | "warning" | "down",
                "promoted"?: bool,
                "removed"?: "hide" | "include" | "only",   // tri-state, same values as the API query `removed`
                "host"?: "<host ref>", "cluster"?: "<cluster ref>",
                "folder"?: "<path prefix ≤ 256>", "tag"?: "<tag name ≤ 128>"},
                // [1.9] owner round §4: the VMs / Templates / All choice (`vm_kind`) is NOT stored (no such key;
                // it would be a 422): each visit starts with VMs, as the vCenter card counts; `?vm_kind=` in the
                // address chooses it for that visit
   "sort"?: {"field": "<a sort field of the API>", "dir": "asc" | "desc"},
   "hidden"?: ["<column id>", …]}                   // hidden columns: the `_table_view` pattern of notification_log.view
  ```
  Every key optional; ≤ 2 KiB; column ids validated as `_table_view`'s (`_COL_ID`, ≤ `MAX_COLUMNS`); an unknown key or a
  value of the wrong type → `422`. `host` / `cluster` refs are stored with `source` (a ref is only meaningful within
  one vCenter); a stored ref that no longer exists is ignored by the UI. Search text is **not** stored. Column
  **order and widths** stay in `table.infra-vms`; `hidden` here is the chooser's visibility. Validator: task
  **S1-07b** (B2).

## [infra-S1] Migration (`0035_infra_vmware`, provisional)

`revision = "0035"`, `down_revision = "0034"` (the branch's head on 2026-12-03 is `0034_infra_kiosk_display`;
renumbered with the chain, § [infra-F0] Migration numbering; tests find it with `revision_of("infra_vmware")`). Plain
DDL, identical in both DB modes (no hypertable involved), idempotent:
tables `infra_objects`, `infra_relations`, `infra_vsphere_sources`, `infra_inventory_conditions`,
`infra_promotion_rules`; `template_bindings.via_binding_id` / `object_ref` (+ CHECK); `maintenance_windows.infra_follow`;
`devices_dependency_mode_check` / `groups_dependency_mode_check` + `infra`; `infra_collection_state` state CHECK +
`blocked`; `events_kind_check` + `infra_object_change`. No sensor type is added (`vsphere` exists since F0), so
`sensors_type_check` is untouched. Upgrade changes no existing row. ORM (reading S1-M): the five tables in
`models/infra_vmware.py`; the S1 columns of shared tables where those tables are mapped — `TemplateBinding.via_binding_id`
/ `object_ref` and `COLLECTION_STATES` + `blocked` in `models/infra.py`, `MaintenanceWindow.infra_follow` in
`models/phase2b.py`. CHECK name of the binding pair: `template_bindings_via_check`.

`downgrade()`: deletes sensors whose `config->>'query' = 'inventory.condition'`, `events` of kind
`infra_object_change`, follow windows (`infra_follow IS NOT NULL`); sets `dependency_mode = 'none'` where it is
`infra` (no suppression — the safe reading; the downgrade note says so) and `state = 'failed'` where it is `blocked`;
then drops the tables / columns and restores the four CHECKs to their `0034` lists.

# **[infra-S2]** NetApp ONTAP (infrastructure line, slice S2)

Design: infra-monitoring.md § 2.5, § 3.4–3.7, § 4.4 (`rest_get`), § 4.7 (NetApp row), § 4.7.2, § 7.1, § 8, § 9.4,
§ 10.1 (S2), § 11 / § 12, with S1 decisions 4, 6 and 7 applied to ONTAP. API: [api.md § [infra-S2]](api.md#infra-s2-netapp-ontap).
Architecture and work breakdown: architecture.md § IT.7, `docs/dev/infra-s2-plan.md`. Migration `0036_infra_netapp`
(provisional, below). Builds on [infra-F0] and [infra-S1]; nothing of either changes meaning, except the two
additive, opt-in keys named below (`purge_missing`, phase `full`). Product defaults that wait for the owner are
listed in `docs/dev/infra-pending-owner.md` (each reversible, no migration).

**OFF is today.** Everything here is gated by the existing toggle **`feature_infra_storage_enabled`** (OFF by
default, also after an upgrade). With it OFF: no `storage_api` collection, no privilege check, no cursor advanced, no
vendor event written, no instance row purged; stored rows are **kept**; every [infra-S2] endpoint answers `409
feature_disabled` (`details: [{"feature": "infra_storage"}]`). Upgrading changes no existing row (new tables empty,
widened CHECK accepts every old value). Test: S2-Q2 (`test_infra_off.py` entries).

**Unverified vendor facts** are marked **unverified**; "on the mock" means checked against the team's ONTAP REST mock
(`tests/sim/ontap/`, synthetic fixtures), which is evidence about the mock, **not** about ONTAP.

## [infra-S2] Credential kind `storage_api` (node table; design § 3.7)

Registered in `conn_profiles.NODE_KINDS` exactly like `vsphere` (profiles, node credentials, inherit / manual /
profile, sealing with owner `node_credential:<id>` / `conn_profile:<id>`, write-only, rekey, "copy into manual",
usage counts):

`{"auth": "basic", "username": str (1–256), "password": secret, "port": 1–65535 (default 443), "verify_tls": true,
"ca_pem": str | null, "pinned_sha256": str | null}` — **TLS exactly as `http_api` / `vsphere`** (`tlspin`
semantics): `verify_tls` default **true** (system trust store + `ca_pem`); `verify_tls: false` only together with
`pinned_sha256` (64 lowercase hex), else `422`; a pin with `verify_tls: true` is checked as well; the pin is checked
after the handshake and **before any HTTP byte**, so the password is never sent to an unpinned server (test). `auth`
has the single value `basic` in S2 (an unknown value → `422`). No credential resolved → `error_step: auth`,
`error_class: no_credentials` ("No storage API credentials"), no back-off; `401` → `auth_failed` (F0 back-off). This
kind replaces the F0 note that `rest_get` would use `http_api` (architecture § IT.7.3).

## [infra-S2] `infra_storage_sources` (one per `netapp_ontap` binding)

The privilege state of S1's `infra_vsphere_sources`, for storage sources, plus the cluster facts.

| Column | Type | Constraints |
|---|---|---|
| binding_id | integer | PK, FK `template_bindings.id` ON DELETE CASCADE |
| vendor | text | NOT NULL — `netapp` in S2 (no CHECK: later vendors add values in code) |
| cluster_uuid | varchar(64) | NULL — `/api/cluster` `uuid` |
| cluster_name | varchar(256) | NULL |
| account_scope | text | NULL `CHECK (account_scope IN ('cluster','svm'))` — NULL until the first check |
| account_svm | varchar(256) | NULL — the SVM of an SVM-scoped account |
| privilege_state | text | NOT NULL DEFAULT 'not_checked' `CHECK (privilege_state IN ('not_checked','read_only','excess','unknown'))` |
| privileges_excess | jsonb | NOT NULL DEFAULT '[]' — `[{"privilege": "<entry>", "entities": [<application names> ≤ 5], "more": n}]`, sorted; an entry is `role <name> (predefined)` or `role <name>: <path> <access>` (≤ 2 000 entries) |
| privilege_notes | jsonb | NOT NULL DEFAULT '[]' — informational codes that never block: `broad_read` (the predefined `readonly` role also reads the security configuration; owner list decision 5) |
| privileges_digest | char(64) | NULL — SHA-256 of the sorted entries, newline-joined |
| privileges_checked_at | timestamptz | NULL |
| privilege_method | text | NULL — `ontap_role` \| `none` (no CHECK, validated in code) |
| risk_accepted_digest | char(64) | NULL |
| risk_accepted_at | timestamptz | NULL |
| risk_accepted_by | integer | NULL FK `users.id` ON DELETE SET NULL |

Created with the binding (in the bind transaction, as S1's source row after the S1 QA defect), deleted with it.

**Privilege check and the block — S1 decision 4 applied to ONTAP** (the rule's text and every state, transition,
off-switch and warning mark exactly as § [infra-S1] `infra_vsphere_sources`, with these differences):
- **Read set** (code constant): predefined roles `readonly`, `vsadmin-readonly`, `none`; in a custom role the accesses
  `readonly` and `none`. Everything else is an excess entry. The check sends only GETs:
  `/api/security/accounts?name=<user>&fields=owner,role,applications,locked` and, for a custom role,
  `/api/security/roles/<owner uuid>/<role>?fields=privileges` (architecture § IT.7.6). Whether a read-only account may
  read them for itself is **unverified**; a `403` gives `unknown` (warning only, method `none`).
- When: connection test, bind preview, first connect of a session, then every
  `infra_storage_privilege_check_interval_s`.
- Off switch: **`infra_storage_block_excess_privileges`** (protection, default **true**); OFF → `excess` is
  warning-only (still checked, marked, audited).
- Collection state while blocked: `infra_collection_state.state = 'blocked'`, `error_class = 'excess_privileges'`
  (both exist since S1); the status sensor `down` "Collection blocked: the ONTAP account can change the system (N
  rights beyond read) — accept the risk or use a read-only account"; only the privilege GETs are sent.
- Warning marks on the cluster device: the S1 values `excess_privileges`, `excess_privileges_accepted`,
  `privileges_unknown` (`Device.infra_warnings`, tree); read from both source tables.

## [infra-S2] `infra_query_cursors` (the F0 `cursor` of a query, stored)

F0 put `cursor` into `ResolvedQuery` / `QueryResult` but stored it nowhere. S2 stores it; S3's `event_log` reuses it.

| Column | Type | Constraints |
|---|---|---|
| binding_id | integer | FK `template_bindings.id` ON DELETE CASCADE |
| query_id | varchar(32) | NOT NULL |
| cursor | jsonb | NOT NULL — the kind's cursor document (`rest_get`: `{"value": "<ISO time>"}`), ≤ 1 KiB serialised (larger → **not stored**: the stored cursor stays as it was, the query reads from it (or its look-back) again and the status text says so — reading S2-06) |
| updated_at | timestamptz | NOT NULL DEFAULT now() |

PK `(binding_id, query_id)`. Written by the batch writer in the result's transaction (one batched upsert per batch);
only an `ok` and not `truncated` result advances it (a failed, partial or truncated result leaves the stored cursor
unchanged, so the same events are read again rather than lost; reading S2-06). Read by the runtime when it builds a job. A binding upgrade that
removes the query leaves the row until the binding is deleted (harmless; purged with it). Never in an API answer,
frame or export.

## [infra-S2] Schema-2 additions (additive; F0 file format)

- **`rest_get`** kind fields (source `storage_api`, R1, user-authorable): `{path, query?, select, rows?, extract,
  paging?, cursor?, server_timeout_param?, select_param?, list_separator?, login: "basic", expect_status?}` — exact
  grammar and messages in architecture § IT.7.2 (`path X is on the deny-list`, `field X is on the deny-list`, `query
  parameter X is set by the kind`, `unknown login style: X`, `invalid value: …`).
- **`instance_sets[].purge_missing: bool`** (default false). True: a row **without a sensor** whose `missing_since`
  is older than `infra_inventory_removed_retention_days` is deleted by the set's sync (one batched `DELETE`; counted
  in `last_sync_result.purged`); rows with a sensor are never purged (they follow `missing_policy` until the user
  decides). False (every existing template): F0's "missing rows are never deleted" unchanged. The key is present in
  the normalised form only when true (existing digests unchanged).
- **`queries[].events`** (any row-returning kind): `{time, level, level_map: {<vendor value>: "info" | "warning" |
  "critical"}, name, text, subject?, prefix?}` — each a row field of the query (`unknown field: X`); `level_map` 1–16
  entries; `prefix` (optional, 1–16 characters, the message prefix; **default the query id upper-cased**: `ems` →
  `EMS` — reading S2-06). **An `events` declaration needs a `cursor` on its query** (on every variant that has the
  declaration): without one the loader refuses the file — `events need a cursor on query X` (reading S2-06: without a
  cursor every collection would write the same events again). Effect: § Vendor events below.
- **`views[].backed_by`** (S2-15, stretch; architecture § IT.7.12a): `{template: <template id>, match: "nfs" |
  "vmfs_naa"}` — only on set views (`backed_by is not allowed on object views`), one per view; source attributes the
  view's set must declare: `nfs` → `nas_host`, `nas_path`; `vmfs_naa` → `naa` (`backed_by X needs attributes … on
  set Y`); `unknown matcher: X`. Column fields gain `backed_by.label`, `backed_by.device`, `backed_by.status`,
  `backed_by.attr.<a>` (only in a view with `backed_by`, else `unknown field: X`; not sortable, not searchable). The
  target template's sets are read by fixed names (`nfs`: `lifs` {`address`, `svm`}, `volumes` {`svm`,
  `junction_path`}; `vmfs_naa`: `luns` {`serial`}); missing at read time → null cells. Nothing is stored. Present in
  the normalised form only when declared (existing digests unchanged). Template attributes it adds: `vmware_vcenter`
  set `datastores` + `nas_host` (address), `nas_path`, `naa`; `netapp_ontap` set `volumes` + `junction_path`.
- **Support phase `full`** (S1 § Support phases, the phase list): NetApp's "full support"; **counted**
  (`COUNTED_PHASES` gains it). Unknown phases still refused.

## [infra-S2] Instance sets of `netapp_ontap` (what is stored where)

The ONTAP inventory is held in the binding's F0 instance sets (`infra_instances`), **not** in `infra_objects`, and S2
writes **no** `infra_relations` row (architecture § IT.7.5: nothing is promoted to a device; with owner list decision 6
= "nodes become devices" the S1 `member_of` shape would be used). Sets, keys and attributes (each attribute a row
field of the query; ≤ 16 per set, F0):

| Set | key | label | attributes |
|---|---|---|---|
| `nodes` | `uuid` | `name` | `state`, `model`, `serial`, `uptime`, `ha_enabled`, `ha_partner`, `takeover_state`, `giveback_state` |
| `aggregates` | `uuid` | `name` | `state`, `node`, `size`, `used`, `available`, `used_pct` |
| `volumes` | `uuid` | `<svm>:<name>` | `svm`, `state`, `type`, `style`, `is_svm_root`, `size`, `used`, `available`, `used_pct`, `aggregates`, `protected` |
| `luns` | `uuid` | `name` (path) | `svm`, `volume`, `size`, `used`, `state`, `mapped`, `read_only`, `os_type`, `serial` |
| `disks` | `name` | `name` | `state`, `container_type`, `node`, `type`, `class`, `model`, `serial`, `shelf`, `bay`, `usable_size` |
| `svms` | `uuid` | `name` | `state`, `subtype` |
| `ports` | `uuid` | `<node>:<name>` | `node`, `state`, `enabled`, `type`, `speed`, `mtu`, `broadcast_domain`, `in_domain` |
| `lifs` | `uuid` | `<svm>:<name>` | `svm`, `state`, `enabled`, `address` (address column), `is_home`, `home_node`, `node`, `port` |
| `snapmirror` | `uuid` | `destination_path` | `source_path`, `state`, `healthy`, `unhealthy_reason`, `lag_s`, `transfer_state`, `policy`, `policy_type` |

`serial` / `address` values are equipment facts, not secrets (shown to viewers like device addresses; address columns
blanked on kiosks without `show_addresses`, F0). `track: event` on `nodes.state`, `aggregates.state`,
`volumes.state`, `snapmirror.state`, `lifs.is_home` (debounced / collapsed, F0).

## [infra-S2] Vendor events (`infra_vendor_event`)

`events_kind_check` + **`infra_vendor_event`** (append-only). Written by the batch writer for each new row of a query
with an `events` declaration (S2: `ems`): `device_id` = the binding's device, `sensor_id` = the query's events sensor
(`ems`), `message` = `<prefix, e.g. "EMS"> <level> <name> on <subject>: <text>`
(≤ 300 characters, control characters stripped, secret patterns redacted — the same redaction the assistant
context uses), `new_status` = `down` for `critical`, `warning` for `warning`, NULL for `info`; `severity` resolved by
the existing [severity] rules. Readings S2-06 (settled):
- **Time:** the event's `time` is the vendor's time from the row, unless it is unparseable or later than the
  collection time — then the collection time.
- **Written once:** rows are written only for a result whose cursor **advanced** (the stored cursor changed in this
  batch); a result served from the F0 result cache, or a repeated delivery of the same result, writes nothing.
- **Cap:** at most **`infra_vendor_events_max_per_poll`** per collection. Above it the writer keeps the **most
  severe first** (`critical`, then `warning`, then `info`), then the **newest** within a level; the rest is counted in
  **one** summary event of the same kind naming how many were not stored per level ("EMS: 150 more events in this
  collection not stored individually (3 critical, 147 warning) — see the array's event log") — never a silent drop.
  A limit of **0** writes only the summary event (with the full count).
Viewers see them like other events; retention = the event retention.

## [infra-S2] Settings keys (`GET/PUT /api/settings`, admin; registered as F0 IT-X6)

| Key | Default (range) | Where | Reason / meaning |
|---|---|---|---|
| `infra_storage_block_excess_privileges` | **true** | Protections | a storage account that can change the system collects nothing until an admin accepts the risk (S1 decision 4 applied to storage); OFF = warning only |
| `infra_storage_privilege_check_interval_s` | 86 400 (3600–604 800) | Limits | how often the storage account's role is re-checked |
| `infra_rest_page_size` | 1000 (50–10 000) | Limits | records asked per page of a vendor REST list; smaller pages keep each answer below the response cap and the array responsive |
| `infra_rest_server_timeout_s` | 15 (1–120) | Limits | time the array may spend on one page before it answers with what it has (ONTAP `return_timeout`); longer asks more of the array |
| `infra_rest_cursor_lookback_s` | 900 (60–86 400) | Limits | how far back an event query reads at its first collection (or when its cursor was lost) |
| `infra_vendor_events_max_per_poll` | 100 (0–10 000) | Limits | vendor events written to the event log per collection; more are counted in one summary event, never dropped silently; 0 = count only |

Existing keys S2 uses unchanged: `infra_query_max_rows`, `infra_response_max_bytes`, `infra_set_max_instances`,
`infra_view_max_rows`, `infra_inventory_removed_retention_days` (now also for `purge_missing` sets — its reason reads
"how long an object deleted at the source stays visible as 'no longer exists'"), the forecast keys of [infra-S1],
`infra_support_end_notice_days`.

## [infra-S2] Migration (`0036_infra_netapp`, provisional)

`revision = "0036"`, `down_revision = "0035"` (head on 2026-12-03: `0035_infra_vmware`; renumbered with the chain,
§ [infra-F0] Migration numbering; tests use `revision_of("infra_netapp")`). Plain DDL, identical in both DB modes,
idempotent: tables `infra_storage_sources`, `infra_query_cursors`; `events_kind_check` + `infra_vendor_event`. No
sensor type (`storage_api` exists since F0), no node-credential DDL (`kind` is a pattern CHECK). Upgrade changes no
existing row. ORM: both tables in `models/infra_netapp.py`.

`downgrade()`: deletes `events` of kind `infra_vendor_event`, drops both tables, restores `events_kind_check` to its
`0035` list. Credentials of kind `storage_api` (`node_credentials`, `connection_profiles`) are **kept**, exactly as
`0035`'s downgrade keeps `vsphere` ones (no DDL names the kind; the code registry decides what is listed). Sensors of `netapp_ontap` bindings are
ordinary F0 rows and stay (their type exists below).

# **[infra-S3]** Windows servers over WinRM (infrastructure line, slice S3)

Design: infra-monitoring.md § 2.2, § 3.1–3.4, § 4.4, § 4.4.2, § 4.7.3, § 6.1, § 6.5, § 8, § 10.1 (S3); S1 decisions 4,
6, 7. API: [api.md § [infra-S3]](api.md#infra-s3-windows-servers-over-winrm). Architecture and tasks: architecture.md
§ IT.8, `docs/dev/infra-s3-plan.md`. Migration `0037_infra_windows` (provisional). Owner items: `infra-pending-owner.md`
9–13 (reversible provisional defaults).

**OFF is today.** Gated by the existing **`feature_infra_servers_enabled`** (OFF by default, also after an upgrade).
OFF: no WinRM connection, no privilege check, no AD import, no event cursor advanced; stored rows kept; every
[infra-S3] endpoint `409 feature_disabled` (`details: [{"feature": "infra_servers"}]`); the `winrm` credential kind is
written only while the area is ON (per-kind area gate). Upgrading changes no existing row. Test: S3-Q2.

## [infra-S3] Credential kind `winrm` (node table)

Fields and rules: architecture § IT.8.3 (normative). Stored form: `{"auth", "username", "password": sealed | null,
"realm", "kdc": [...], "spn_host", "keytab": sealed | null, "client_cert_pem", "client_key_pem": sealed | null,
"transport", "port", "verify_tls", "ca_pem", "pinned_sha256"}`; secrets sealed with owner `node_credential:<id>` /
`conn_profile:<id>` (field AAD as F0), write-only (`password_set`, `keytab_set`, `client_key_set`). Validation (`422`
with `loc`): `auth` required fields (`kerberos`: username + (password or keytab); `ntlm` / `basic`: username +
password; `certificate`: cert + key; `service_identity`: nothing else, and only on a native Windows install — else
`not_available_here`); `transport: http` with `basic` / `certificate` → `basic_needs_https`; `verify_tls: false` only
with `pinned_sha256`; `kdc` hosts pass `netguard`; `keytab` ≤ 64 KiB base64 and parseable (MIT keytab format,
entries counted, principals listed in the answer as names only). `KIND_FEATURE["winrm"] = "infra_servers"`.
No credential resolved → `error_step: auth`, `error_class: no_credentials` ("No WinRM credentials"), no back-off.
`auth_failed` (401 / Kerberos pre-auth failure) counts for the F0 back-off and the cross-target pause (design § 8.6:
a changed domain password never locks the account through many servers).

## [infra-S3] `infra_winrm_hosts` (one per device with a `winrm` binding)

| Column | Type | Constraints |
|---|---|---|
| device_id | integer | PK, FK `devices.id` ON DELETE CASCADE |
| os_caption | varchar(256) | NULL — `Win32_OperatingSystem.Caption` |
| os_version | varchar(64) | NULL — `Version` (`10.0.20348`) |
| product_type | smallint | NULL `CHECK (product_type IN (1,2,3))` — workstation / domain controller / server |
| account_kind | text | NULL `CHECK (account_kind IN ('domain','local','service'))` |
| privilege_state | text | NOT NULL DEFAULT 'not_checked' `CHECK (privilege_state IN ('not_checked','read_only','excess','unknown'))` |
| privileges_excess | jsonb | NOT NULL DEFAULT '[]' — `[{"privilege": "registry write: HKLM\\…" \| "member of Administrators", "entities": [], "more": 0}]`, sorted |
| privilege_notes | jsonb | NOT NULL DEFAULT '[]' — `uac_filtered` (a local administrator whose remote token is filtered), and (S4 cluster access) `cluster_access_unknown`, `cluster_access_via_group_unknown` — the full list (`winrm/privileges.py` `NOTES`) |
| privileges_digest | char(64) | NULL |
| privileges_checked_at | timestamptz | NULL |
| privilege_method | text | NULL — `check_access` \| `none` |
| risk_accepted_digest | char(64) | NULL |
| risk_accepted_at | timestamptz | NULL |
| risk_accepted_by | integer | NULL FK `users.id` ON DELETE SET NULL |

Created with the device's first `winrm` binding (in the bind transaction), deleted with the device or when its last
`winrm` binding goes. The privilege rules, states, marks, protection switch and audit are those of § [infra-S1]
`infra_vsphere_sources` through the shared `infra/privileges` module, **keyed by device** (one account and session
per device and source); protection key `infra_winrm_block_excess_privileges`, interval
`infra_winrm_privilege_check_interval_s`, audit prefix `infra_servers`. Blocked: `infra_collection_state` (device,
`winrm`) `state = 'blocked'`, `error_class = 'excess_privileges'`.

## [infra-S3] Schema-2 additions (additive)

- Kinds `wmi_class`, `perf_counter`, `event_log`, `wmi_method_read` (reference only), `service_state`, `process`:
  fields and messages in architecture § IT.8.4 (`invalid namespace: X`, `invalid class name: X`, `property X is on the
  deny-list`, `unknown wmi_method_read reference: X`, `event log X is not declared in event_logs`, …).
- Top-level **`event_logs: [name | "any_classic"]`** (≤ 10; classic log names beyond `System` / `Application` the
  template may read; `any_classic` = any classic log name by the `event_log` syntax except `Security`, never read).
- **Param type `object_list`**, **`for_each`** on queries / sensors, **`{item: field}`** substitution, expanded ids
  `<id>__<item id>`, **`dashboards[].companions`** — normative text: architecture § IT.8.5a (messages listed there).
  Expansion lives only in `template_bindings.resolved`; template digests are unchanged by user lists; file counts apply
  to the file. Setting **`infra_param_list_max_items`** | 64 (1–10 000) | Limits | "each item of a list parameter
  becomes one query and one sensor collected from the monitored server".
- [S3-11, B1] Kind additions for expanded entries (additive): **`perf_counter`** `counters` may be
  `[{counter, field}]` (the row field named, `value` in an expanded query), `provider` / `object` / `instances` / a
  counter may be `{param}` / `{item}`, and `instances` may be **one instance name** (string) besides `all`, `total`
  and a list (message `must be all, total, an instance name or a list of them`); **`http_get`** `path` may be a whole
  `{param: key}` / `{item: f}` (checked as a file path once substituted), `expect_status` may be `{param: key}` (an
  integer; null → `[200]`), and an extract may be **`{field, contains: text | {param: key}}`** (≤ 256 characters, a
  literal, never a pattern: 1 when the body holds it, 0 when not, null when empty; message `exactly one of
  json_pointer, regex and contains`); `scheme` may be `{param: key}` (an enum / string param); new field **`http_auth: bool`**
  (default true, normalised form only when false; **forced false when `scheme` comes from a param / an item**):
  false = over plain `http` the credential is never sent (no client auth, no `Authorization` header; a `401` is
  then only `denied`, never `auth_failed`); the egress guard applies as for https (lead 2026-12-04). A template's own
  `scheme: http` keeps the F0 behaviour. A dashboard widget may not name a `for_each` sensor (`dashboard widget X reads
  the for_each sensor Y (it exists only as one copy per item)`); its `template` message keeps the F0 text unless the
  dashboard declares companions (`only this template and its companions are allowed`).
- [S3-11] Shipped **`generic/http_paths.yaml`** (schema 2, `http`): param `paths` (`object_list` `{id, path, scheme = https
  (https | http), port? (empty = the scheme's), expect_status = 200, keyword = ""}`) → per path one `http_get` (the
  item's scheme, port, path and expected status;
  extract `keyword` = `contains`) and one sensor (`ok` = rows answered, primary; `keyword` down below 1; the response
  time is the sensor's); an `http` item's dry-run result carries `note: "not encrypted: plain HTTP (no credentials are
  sent)"`, also one `BindingPreview.warnings` line `<query>: <note>` (`resolve.item_warnings`). **`windows_app_generic` v2**: params `counters` (`{id, label, provider, object, counter,
  instances = total, unit, warning_max?, down_max?}`) and `event_logs` (`{id, log, sources, event_ids, types}`,
  default one `application` item = the S3-05 behaviour) replace `event_sources` / `event_ids`; `event_logs:
  [any_classic]`; dashboard `companions: [http_paths]` (its widgets over the companion wait for the D1 `device_of`
  scope, S3-12).
- **Widgets over `for_each` copies** (reading S3-11 part 2): a template dashboard widget may name a `for_each` sensor's
  **base id** in `template_sensor`; it then means every copy in the scope (api.md § [infra-S3] Type changes: allowed
  widget types, `options.aggregate` ∈ `sum` / `max` / `min` / `count_not_up` for `value`, `options.copy_order` ∈ `item` / `status` (default `item`; only with a `template_sensor` binding — `order` keeps its existing chart meaning `desc` / `asc`), `empty_reason: "no_items"`, caps by `dashboards_max_selector_items` / chart `top`). **Validation (B1, in D1's `dashboards/definition.py`, for user dashboards and template dashboards alike):** `template_sensor` is now accepted on `status_grid`, `status_list` and `table`; `copy_order` only with a `template_sensor` binding (`copy_order needs a template_sensor binding`); the `device_of` scope (a declared variable of type `binding`, else `unknown_variable` / `variable_type_mismatch`). The loader also refuses it on a
  `gauge` or a `value` without `aggregate` (`dashboard widget X: a for_each sensor needs a list widget or value with
  aggregate`) and refuses `aggregate` on a non-`for_each` sensor (`aggregate needs a for_each sensor`). The D1 user
  editor offers the same for template sensors whose `kind` is a `for_each` copy (FE). Nothing stored.
- D1 `Scope` gains **`{"device_of": "<var>"}`** (the device of a `binding` variable's binding; a non-binding variable
  → `variable_type_mismatch`); a template widget whose (companion) template is not bound on that device renders `state: unavailable`, `reason: not_bound`, `reason_detail: <template id>` (no new widget state).
- **`supported_versions[].platform: [str]`** (optional, map items only, 1–8 values): the item matches only when the
  binding's detected platform fact is listed (Windows: `ProductType`); without it, as before. Present in the
  normalised form only when declared (digests unchanged).
- `event_log` queries carry a cursor `{"log", "record"}` stored in `infra_query_cursors` (S2 rules: ≤ 1 KiB, only ok
  and not truncated advances it); with an `events` declaration their rows become `infra_vendor_event` rows (S2 rules:
  cap `infra_vendor_events_max_per_poll`, most severe then newest, one summary, redaction). Event `time` =
  `TimeWritten`.

## [infra-S3] Sensor identity and the server header (reading S3-F3)

- Binding sensors' `config` (F0) may carry **`item: {"param": "<key>", "id": "<item id>"}`** on `for_each` copies
  (S3-11); `config.sensor` keeps the expanded id. `Sensor.binding.sensor_key` / `kind` / `instance_key` / `item_id`
  (api.md) are derived from `config` — no column.
- `windows_server` sensor `pending_reboot` reads the code catalog ref **`registry.pending_reboot`** (composite,
  read-only, no args: the three registry reads in one query, one row; missing key = 0; access denied on any → query
  `denied`; architecture § IT.8.4) and has fixed channels **`component_servicing`**, **`windows_update`**,
  **`file_rename_operations`** (0 / 1 each) and **`pending`** (max of them; warning at
  1, the primary channel). `uptime` keeps `age_s` of `LastBootUpTime` (s). `WinrmHost.last_boot` / `uptime_s` /
  `pending_reboot` are computed from these at read time (one statement for a page of hosts), nothing stored.

## [infra-S3] `infra_vendor_event_fields` (structured fields of vendor events; reading S3-F3, c3b826e)

Vendor events (S2, `infra_vendor_event`) kept their log / source only inside `message`, so the server page's Logs tab
could filter only the newest page on the client. The shared `events` table gets **no** new column (lead ruling on
S1-08: `events.details` is future); the fields go into an infra-owned side table, one row per vendor event:

| Column | Type | Constraints |
|---|---|---|
| event_id | bigint | PK, FK `events.id` ON DELETE CASCADE (event retention removes them together) |
| device_id | integer | NOT NULL (denormalised from the event; no FK — the event's own FK governs) |
| time | timestamptz | NOT NULL (= `events.time`) |
| channel | varchar(128) | NULL — the log the event came from (`event_log` query's `log`: `System`, `Application`, …); NULL for EMS |
| source | varchar(256) | NULL — the vendor's source (Windows `SourceName`); from the `events` declaration's new optional key `source: <row field>` |
| name | varchar(128) | NULL — the event id / message name (Windows `EventCode`, EMS `message.name`) |
| subject | varchar(256) | NULL — the `events.subject` value (EMS node) |
| level | text | NOT NULL — `info` / `warning` / `critical` (the `level_map` result) |

Indexes: `ix_ivef_device_channel_time (device_id, lower(channel), time DESC, event_id DESC)`,
`ix_ivef_device_source_time (device_id, lower(source), time DESC, event_id DESC)`. Written by the vendor-events
writer **in the same statement batch** as the `events` rows (one multi-row `INSERT` per batch; no per-row statement).
Rows written before `0037` have no field row (they never match a field filter; said in the API). Values are clipped
to the column sizes; control characters stripped; never a secret (they are names, not free text). The F0 `events`
declaration gains optional **`source: <row field>`**; `channel` is taken from the query's `log` field when the kind
has one (else NULL).

## [infra-S3] Sets of `windows_server`

Attribute names are the WMI property names as read (no rename in `wmi_class`; see § [infra-S4] Sets; as built in the
S3 templates). `used_pct` is a channel, not an attribute.

| Set | key | label | attributes | sensor |
|---|---|---|---|---|
| `volumes` | `DeviceID` (volume GUID path) | `Name` (drive letter or mount path; v3: `label_alt` for a volume without either) | `Label`, `FileSystem`, `Capacity`, `FreeSpace` | `used_pct` 85 / 95, `free`, `days_to_full`; missing → warning |
| `services` | `Name` | `DisplayName` | `StartMode`, `DelayedAutoStart`, `State`, `ProcessId` (`track: event` on `State`) | `state` (Running up, Stopped down, others warning) for auto-add matches (≤ 64) |
| `nics` | adapter `Name` | adapter `Name` | `CurrentBandwidth` | throughput / errors for adapters with a bandwidth (auto-add `CurrentBandwidth gt 0`, ≤ 32) |

**`windows_server` v3 ([win-preview], the owner's bind preview on Server 2025 + Exchange).** Every `perf_counter`
query (`cpu`, `memory_perf`, `nics`) has `timeout_s` **60** (v2: 30 for `cpu` / `memory_perf`): the first query of a
job that reads a `Win32_PerfFormattedData_*` class pays the WMI performance provider's cold start (it loads every
performance library on the server; an Exchange server has hundreds), and `cpu` is that first query — it timed out
after 30 s while the queries after it answered at once. `cpu` already reads `_Total` only. **Since the follow-up, a `perf_counter` query runs with at least the setting
`infra_winrm_perf_timeout_s` (default 60; a floor: a larger template `timeout_s` is kept)** (§ [infra-S3] Settings
keys). The 30 s was the template's
own `timeout_s` (the schema default when a query gives none, `schema2.QUERY_TIMEOUT_DEFAULT_S`), not a constant of
the collector or the preview. A changed query timeout is not an "only adds" upgrade: an existing binding gets it when
its upgrade is applied.

**`windows_server` v3, volumes without a drive letter (same release).** A volume with neither a drive letter nor a
mount folder (System Reserved, Recovery, EFI; its WMI `Name` is its GUID path `\\?\Volume{…}\`) was named by that
path ("Volume \\?\Volume{0bb8…}\"). v3: new param **`include_volumes_without_letter`** (boolean, default **false**);
the `volumes` set excludes `Name` prefix `\\?\Volume{` `unless` the param is true, and names such a volume through
`label_alt`: its volume label and size ("Recovery (614 MB)"), else "without a letter (100 MB)" / "ללא אות (100 MB)"
(sensor "Volume without a letter (100 MB)" / "כונן ללא אות (100 MB)"). The instance **key stays `DeviceID`** (the
GUID path), so history is kept. **Existing bindings** upgraded to v3 (not an "only adds" upgrade: the set changed)
take the default: their GUID-named instances become excluded rows — at the next sync they are marked missing
(`present = false`) and their sensors follow the set's `missing_policy` (`warning`, "Instance no longer present");
nothing is deleted. Setting the param to true brings them back present, renamed to the readable label (their
sensors too, while they still have the template's name).

**AD import binds without a dry run** (c940da6): templates chosen in the import are bound to the created / linked
devices with their default params and no per-device dry run (the S1 host-import rule; up to 100 servers per
transaction). `detected_version` stays NULL until each binding's first collection, which detects it as usual. A computer
without `dNSHostName` is proposed `create` with its computer name as the host (resolved through the DNS search
domain; b1df793); the preview shows it, so the admin can choose `skip`.

## [infra-S3] Settings keys

| Key | Default (range) | Where | Reason / meaning |
|---|---|---|---|
| `infra_winrm_https_only` | **true** | Protections | WinRM only over HTTPS; OFF allows HTTP 5985 with Kerberos / NTLM message encryption (never Basic or certificate over HTTP) |
| `infra_ntlm_allowed` | **false** | Protections | NTLM is weaker than Kerberos; ON allows `auth: ntlm` |
| `infra_winrm_block_excess_privileges` | **true** | Protections | a Windows account that can change the server collects nothing there until an admin accepts the risk (S1 decision 4 applied to Windows); OFF = warning only |
| `infra_collect_threads_winrm` | automatic `min(8, max(2, CPUs))` (1–64) | Limits | threads for the synchronous Kerberos / GSSAPI calls; more help only with many servers whose tickets renew at once |
| `infra_winrm_max_envelope_bytes` | 512 000 (153 600–8 388 608) | Limits | largest WS-Man answer asked for; must not exceed the servers' `MaxEnvelopeSizekb` (Windows default 500 KB) |
| `infra_winrm_max_elements` | 100 (1–10 000) | Limits | items per WS-Man page; fewer keeps each answer under the envelope size |
| `infra_winrm_privilege_check_interval_s` | 86 400 (3600–604 800) | Limits | how often the Windows account's rights are re-checked per server |
| `infra_eventlog_lookback_s` | 900 (60–86 400) | Limits | how far back an event-log query reads at its first collection or after the log was cleared |
| `infra_winrm_perf_timeout_s` | 60 (10–120) | Limits | **[win-preview]** the **minimum** timeout of a `perf_counter` query: effective = max(template `timeout_s`, setting) — a floor, so a template's (or a user copy's) larger value is kept, never lowered (collection, bind preview and capture harness alike: `interface.with_ctx_timeout`; the job deadline sums the effective timeouts, capped at 600 s as before). Reason: the first performance query of a collection pays the WMI performance provider's cold start (every performance library on the server is loaded; over 30 s on the owner's Server 2025 with Exchange) — a property of the server, not of the template. Upper bound 120 s: the range a template's `timeout_s` has (schema 2, 1–120), so the floor never asks more than a template may. Every other kind keeps its template `timeout_s` (changed through a template copy) |
| `infra_ad_import_page_size` | 500 (50–5000) | Limits | LDAP page size of the AD computer import; AD's own MaxPageSize is 1000 by default |
| `infra_ad_import_max` | 5000 (1–1 000 000; minimum 1 as built in c940da6) | Limits | computer objects shown in one import preview; a larger result asks the user to narrow the OU or filter (said, never cut silently) |

`infra_collect_threads_winrm` is automatic (`settings_automatic` gains it).

## [infra-S3] Event kinds

None new: Windows event-log entries are `infra_vendor_event` rows (S2); AD imports and acceptances are audit actions.

## [infra-S3] Migration (`0037_infra_windows`, provisional)

`revision = "0037"`, `down_revision = "0036"` (tests: `revision_of("infra_windows")`). Plain DDL, both DB modes,
idempotent: tables `infra_winrm_hosts`, `infra_vendor_event_fields` (+ its two indexes). No sensor type (`win_query` since F0), no event kind, no credential DDL.
Upgrade changes no row. `downgrade()`: drops both tables (vendor events keep their message text); `infra_collection_state` rows of source `winrm` with `state =
'blocked'` become `failed` (as S1's downgrade does); `winrm` credentials kept (as `vsphere` / `storage_api`). ORM:
`models/infra_windows.py`.

# **[infra-S4]** Windows Server Failover Clustering (infrastructure line, slice S4)

Design: infra-monitoring.md § 2.4, § 3.5, § 4.2, § 4.7.4, § 10.1 (S4). API: [api.md § [infra-S4]](api.md#infra-s4-windows-server-failover-clustering).
Architecture: § IT.9; tasks `docs/dev/infra-s4-plan.md`. Migration `0038_infra_cluster` (provisional). Owner items
14–17 (reversible provisional defaults).

**OFF is today.** Gated by **`feature_infra_servers_enabled`** (OFF by default). OFF: no cluster read, no node
matching, no relation written, no cluster event; stored rows kept; every [infra-S4] endpoint `409 feature_disabled`.
Upgrading changes no row (new table empty, widened CHECK and column accept every old value). Test: S4-Q2.

## [infra-S4] `infra_cluster_sources` (one per `windows_failover_cluster` binding)

| Column | Type | Constraints |
|---|---|---|
| binding_id | integer | PK, FK `template_bindings.id` ON DELETE CASCADE |
| cluster_name | varchar(256) | NULL — `MSCluster_Cluster.Name` |
| cluster_fqdn | varchar(256) | NULL |
| functional_level | integer | NULL |
| quorum_type | varchar(64) | NULL |
| node_order | jsonb | NOT NULL DEFAULT '[]' — device ids in the preferred collection order (≤ the cluster's node count; ids that are no longer members are skipped) |
| collection_device_id | integer | NULL FK `devices.id` ON DELETE SET NULL — the node that served the last collection |
| node_failures | jsonb | NOT NULL DEFAULT '{}' — `{"<device id>": {"at": iso, "step": str, "class": str}}`, **for display** (sanitised, no secret); the retry clock of `infra_cluster_node_retry_s` lives in the collector's memory (a restart retries every node at once — runtime rule 1, 7a5c911) |
| nodes_confirmed_at | timestamptz | NULL — NULL = the node preview was not confirmed: no node device created or linked |
| pending_nodes | jsonb | NULL — the bind dialog's node choice until applied after the first collection (the S1 `pending_hosts` pattern: `{"group_id", "templates", "overrides", "actor"}`) |
| last_update_at | timestamptz | NULL |
| created_nodes | jsonb | NOT NULL DEFAULT '[]' — **[S4-06, 3aa257a]** the device ids of node devices **this cluster setup created** (an array of integers), as opposed to linked pre-existing devices: an unbind's `devices` choice pauses / deletes only these; linked devices are only unlinked |
| node_notices | jsonb | NOT NULL DEFAULT '{}' — **[S4-06]** `{"<node name>": "added" \| "evicted"}`: what was already announced, so each new-node / evicted-node change gives **one** `infra_sync` event and card line; notices start only after the first confirm (`nodes_confirmed_at` set) |

Created with the binding (bind transaction), deleted with it. **Runtime rules** (S4-05 / S4-06 readings, lead-accepted
7a5c911; reversible implementation defaults, listed in `docs/dev/infra-s4-plan.md`): a node's failure inside a cluster
pass does **not** count toward that node's own authentication back-off, and the cluster device never counts one;
member nodes = `node_order`, then the `member_of` (source `winrm`) devices; an evicted node stays in the order until
unlinked; created node devices are bound with template defaults and **no per-device dry run** (as the AD import), and
their `host` is the node name plus the cluster's DNS suffix when known — `MSCluster_Node` carries no address, so nodes
match devices **by name only**.

## [infra-S4] Relations, cursors, follow windows (shared-table changes)

- `infra_relations.source` CHECK gains **`winrm`** (`member_of` node device → cluster device, `binding_id` = the
  cluster binding). A node evicted from the cluster keeps its relation row; "no longer a member" is read from the
  `nodes` set's instance row (`present = false`, F0); the relation is deleted only when the user unlinks the node,
  deletes the device or unbinds the cluster.
- `infra_query_cursors.query_id` widened to **varchar(64)** (per-node cursors `<query id>@<device id>`).
- **Owner item 17 (paused / drained node):** provisional default = the paused node reads `warning`, **no maintenance
  window**. If the owner chooses "pause = maintenance", `maintenance_windows.infra_follow` gains `cluster_node`
  (a network-line table: cleared with the network lead first, as S1's `host` value was) in a follow-up to `0038` before
  release — not in `0038` now.

## [infra-S4] Schema-2 additions

**`facts: [{fact, query, op: "rows"}]`** (S4-04, 305ed05; lead ruling (a)): a template may declare binding facts.
`fact` ∈ the code-known list `netmon.templates.schema2.FACT_NAMES` (today `cluster_member`, `sql_host_info`,
`sql_ag_listeners` — B6, c9ad096; a template never writes an arbitrary fact that drives product behaviour; `unknown fact: X`); `query` a plain query of the template, not
`for_each` / `each_node` (`unknown query: X`, `a fact reads one query of the binding (not for_each / each_node)`);
`op: rows` only (true when the query returned at least one row, false when it returned none). The binding snapshot
carries `facts` (and `members`) top-level only when declared. **Evaluation** (`netmon.infra.bindings.facts.facts_from(declared,
results, previous) -> dict | None`, pure; called by the batch writer): only an `ok`, **not truncated** result sets its
fact; an `error`, `timeout`, `denied`, `not_present`, `unsupported_version` or truncated result — or a query that did not
run in this collection — **keeps the previous value** (an absent fact stays absent; a fact never flips to false on an
error); other keys of `detected_facts` are kept; `None` = nothing changed (no write). The planner runs every query a
`facts` entry names at **3600 s**, even when no sensor reads it. `template_bindings.detected_facts` values are therefore
strings (probe facts: edition, platform) **or booleans** (declared facts). `windows_server` v2: query `cluster_probe`
(`service_state` `ClusSvc`) + `facts: [{fact: cluster_member, query: cluster_probe, op: rows}]`.
**[infra-S5]** `mssql_instance` v2 (B6, c9ad096; QA4's S5-Q1 finding: a query that feeds no sensor, set or fact never
runs): `facts: [{fact: sql_host_info, query: host, op: rows}, {fact: sql_ag_listeners, query: ag_listeners, op:
rows}]`, so `host` and `ag_listeners` run every 3600 s.

`queries[].each_node: bool` and `template.members: {query, key, match: "name"}` — architecture § IT.9.3 (messages
`each_node needs a cluster template`, `members.query must be a query of this template`, `members needs exactly one
row-set query`). Present in the normalised form only when used (digests unchanged).

## [infra-S4] Sets of `windows_failover_cluster`

Attribute names are the **WMI property names** as read (`State`, `OwnerNode`, …): the `wmi_class` kind returns
properties under their own names and has no rename (a rename would be a field mapping per query — not in the kind,
IT.8.4), so every S3 / S4 template keys, labels, attributes, rules, rollups and view columns on the WMI names
(alignment with the as-built template, 7bb27a6). Channel keys (`state`, `used_pct`, …) are the template's own.
Version 3 (owner's recheck): the views name the enumerations (view column `map`, en / he), show
`NodeHighestVersion` as major.minor (`format: packed_version`), and the roles view shows each role's `State`
instead of the sensor status (core groups have no sensor).

| Set | key | label | attributes | sensor |
|---|---|---|---|---|
| `nodes` | `Name` | `Name` | `State`, `NodeDrainStatus`, `NodeWeight`, `DynamicWeight`, `NodeHighestVersion` | per node: state (up up; down down; paused warning (owner item 17); joining warning; unknown warning) |
| `roles` | `Name` | `Name` | `State`, `OwnerNode` (`track: event`), `GroupType`, `IsCore`, `Priority`; `exclude` GroupType 124 unless `include_internal_roles` (boolean param, off; v3) | per role by auto-add (owner item 16): state (online up; partial online warning; offline warning; failed down; pending warning) |
| `resources` | `Name` | `Name` | `Type`, `State`, `OwnerGroup`, `OwnerNode`, `CoreResource` | attributes-only (rollups) |
| `networks` | `Name` | `Name` | `State`, `Role`, `Address`, `AddressMask` (v3) | attributes-only; rollup `networks_not_up` |
| `interfaces` | `Name` | `Name` | `Node`, `Network`, `State` | attributes-only; rollup `interfaces_failed` |
| `disks` | `VolumeGuid` | `Path` | `VolumeLabel`, `TotalSize`, `FreeSpace` (MB, as WMI reports them) | per disk: channels `used_pct` 85 / 95, `free`, `days_to_full` (computed from `TotalSize` / `FreeSpace`) |

## [infra-S4] Settings keys

| Key | Default (range) | Where | Reason |
|---|---|---|---|
| `infra_cluster_node_retry_s` | 300 (60–86 400) | Limits | a node that failed to serve the cluster's queries is tried again after this time; meanwhile the next node in the order collects |

## [infra-S4] Migration (`0038_infra_cluster`, provisional)

`revision = "0038"`, `down_revision = "0037"` (`revision_of("infra_cluster")`). Plain DDL, both modes, idempotent:
table `infra_cluster_sources`; `infra_relations_source_check` + `winrm`; `infra_query_cursors.query_id` →
`varchar(64)`. `downgrade()`: deletes `infra_relations` rows with `source = 'winrm'`, deletes cursors whose
`query_id` is longer than 32, restores the CHECK and the column, drops the table. ORM: `models/infra_cluster.py`.

# **[infra-S5]** SQL Server (infrastructure line, slice S5)

Design: infra-monitoring.md § 2.7, § 4.4, § 4.7.5, § 8.3, § 10.1 (S5). API: [api.md § [infra-S5]](api.md#infra-s5-sql-server).
Architecture: § IT.10 (normative NL-1…NL-4); tasks `docs/dev/infra-s5-plan.md`. Migration `0039_infra_sql`
(provisional). Owner items 19–23: provisional defaults are the settings below.

**OFF is today.** Gated by **`feature_infra_applications_enabled`** (OFF by default). OFF: no SQL connection, no
privilege check, no AG device; stored rows kept; every [infra-S5] endpoint `409 feature_disabled`. Upgrading changes no
row. Test: S5-Q2.

**Unverified:** every query of IT.10.8 (oldest version per design § 4.7.5 is recollection); the Kerberos SPN form of
named instances; the 2022+ split permission names. **Verified (DevOps, be126b1 / S5-D1):** the 2025 major number is
17; pytds 1.17.1 needs pyOpenSSL for TLS, verifies only against a CA file, fixes TLS 1.2, has no pinning and no TDS 8
strict (architecture § IT.10.3).

## [infra-S5] Credential kind `db` (node table)

Fields: architecture § IT.10.4. Stored form `{"auth", "username", "password": sealed | null, "realm", "kdc",
"spn_host", "port", "instance", "use_browser", "encrypt", "verify_tls", "ca_pem", "pinned_sha256"}`; write-only
`password_set`; `KIND_FEATURE["db"] = "infra_applications"`. Validation (`422`): `auth` required fields (`sql` /
`ntlm`: username + password; `kerberos`: username + password (or the S3 keytab rules); `service_identity`: native
Windows only — `not_available_here`); `encrypt` = `mandatory` only (no "off": protection; `strict` → `422 strict_not_supported`: pytds has no TDS 8); `verify_tls: false`
only with `pinned_sha256`; `ntlm` while `infra_ntlm_allowed` OFF → `422 ntlm_disabled`; `use_browser` with a `port`
→ the port wins (`warnings: ["browser_ignored"]`). **NL-1:** every use goes through `device_may_use` /
`resolve_device`; a typed host, another device or a changed host / port / instance / Browser use / auth / encryption /
TLS trust → `422 secret_required`, no connection. No credential → `error_step: auth`, `error_class: no_credentials`
("No database credentials"). Login failure (`18456`) → `auth_failed` (F0 back-off and the cross-target pause).

## [infra-S5] `infra_sql_sources` (one per `mssql_instance` binding)

| Column | Type | Constraints |
|---|---|---|
| binding_id | integer | PK, FK `template_bindings.id` ON DELETE CASCADE |
| product_version | varchar(64) | NULL — `ProductVersion` |
| product_level | varchar(32) | NULL — `ProductLevel` (RTM / CU) |
| edition | varchar(128) | NULL |
| engine_edition | smallint | NULL — `EngineEdition` (2 Standard, 3 Enterprise / Developer, 4 Express, 5 / 8 Azure) |
| host_os | varchar(16) | NULL — `Windows` / `Linux` |
| instance_name | varchar(128) | NULL |
| machine_name | varchar(256) | NULL — the VNN for the FCI `cluster_role` match (`Network Name` resource; architecture § IT.10.9) |
| topology | text | NULL `CHECK (topology IN ('standalone','fci','ag_replica','fci_ag'))` |
| encryption | text | NULL `CHECK (encryption IN ('mandatory','strict'))` — what was negotiated (always `mandatory` with pytds 1.17.1; `strict` kept in the CHECK for a later client) |
| privilege_state, privileges_excess, privilege_notes, privileges_digest, privileges_checked_at, privilege_method, risk_accepted_digest, risk_accepted_at, risk_accepted_by | as `infra_storage_sources` | `privilege_method` ∈ `sql_permissions` \| `none` (code); `privilege_notes` may hold `database_unreadable: <db>`, `database_not_checked: <db>`, `databases_unreadable`, `databases_skipped: <count>` (**[infra-owner] leftovers:** stored as the check writes them, `infra/sql/store.py` `stored_notes`; before, only `broad_read` / `view_state_implied` were kept), and **[infra-owner] `agent_own_jobs`** (owner item 58: information only, never in `privileges_excess` or the digest; architecture § IT.10.7). `privileges_excess[].privilege` stays the English entry; its en / he text (`privilege_l10n`) is derived at read time, not stored |
| ag_offers | jsonb | NOT NULL DEFAULT '[]' — AGs found on this replica and not yet a device: `[{"ag": name, "listener": dns name \| null}]` (item 22) |

Created with the binding (bind transaction), deleted with it. Privileges: the shared `infra/privileges` rules
(architecture § IT.10.7), protection `infra_sql_block_excess_privileges`, audit prefix `infra_sql`.

## [infra-S5] Relations, AG devices

`infra_relations.source` CHECK gains **`db`**: `member_of` replica device → AG service device (`binding_id` = the
replica's `mssql_instance` binding). An AG device (`infra_kind = service`, host = the listener DNS name) has no
connecting binding; it gets a non-collecting binding of the **`mssql_ag`** marker template (`requires.source: db`,
`collects: false`, params `ag` / `listener`, no queries) so `scope=service` views and dashboards address it. Created on confirm (`infra_sql_ag_device_auto` false) or
automatically (true). Never deleted automatically; an AG that disappears from every replica → one `infra_sync`
event, device kept.

## [infra-S5] Sets of `mssql_instance`

Attribute names = the result column names of the shipped statements (the `columns` map), e.g.:

| Set | key | label | attributes | sensor |
|---|---|---|---|---|
| `databases` | `name` | `name` | `state_desc`, `recovery_model_desc`, `log_reuse_wait_desc`, `is_read_only`, `size_mb`, `volume_free_mb`, `log_used_pct`, `full_backup_at`, `diff_backup_at`, `log_backup_at` | per database by auto-add (user DBs + `master` / `msdb`), max = `infra_sql_database_sensor_max`; channels `state`, `log_used_pct` 80 / 95, `size`, `days_to_full`, `full_backup_age_h`, `log_backup_age_h` (thresholds from the item 19 settings unless set on the binding / sensor); `missing_policy: warning` |
| `jobs` | `job_id` | `name` | `enabled`, `last_run_outcome`, `last_run_at` | attributes-only; rollup `jobs_failed` (status `infra_sql_job_failed_status`; `critical_jobs` param → `down`) |
| `ag_replicas` | `replica_server_name` + `ag_name` | same | `role_desc`, `synchronization_health_desc`, `connected_state_desc` | per replica: health |
| `ag_databases` | `ag_name` + `database_name` + `replica_server_name` | `database_name` | `synchronization_state_desc`, `log_send_queue_size`, `redo_queue_size` | attributes-only + rollups |

## [infra-S5] Settings keys

The table of architecture § IT.10.11 (normative there): `infra_sql_block_excess_privileges` (Protections),
`infra_sql_statement_timeout_s`, `infra_sql_lock_timeout_ms`, `infra_sql_privilege_check_interval_s`,
`infra_sql_privilege_db_batch`, `infra_sql_browser_timeout_ms`, the owner-item settings
`infra_sql_backup_full_warning_h` / `_down_h`, `infra_sql_backup_log_warning_h` / `_down_h`,
`infra_sql_backup_skip_databases`, `infra_sql_database_sensor_max`, `infra_sql_job_failed_status`,
`infra_sql_ag_device_auto` (Limits). Cross-key rule: a `_down_h` below its `_warning_h` → `422` at the down key.
**`infra_sql_privilege_skip_dbs`** (owner item 40, provisional default; Limits): text, an RE2 name rule (≤ 200
characters, case-insensitive, searched in the database name; lookaround / backreferences → `422`), default `""` =
every database checked (the behaviour before). Reason: "databases the SQL rights check does not enter, e.g.
SharePoint's; excess rights inside them are not found". The per-database step of the rights check
(`infra/sql/privileges.py`) sends no `USE` and no statement to a matching database; the report's `notes` gain
`databases_skipped: <count>` (a count only, never the names).
Binding params of `mssql_instance` with the same meaning (`backup_full_warning_h`, …) default to null; the backup
channels' bounds are written `{setting: infra_sql_backup_full_warning_h, param: backup_full_warning_h}` etc. and
normalised to the number plus `bounds_from` (§ Schema 2 `sensors[]`, values that follow a setting): param **null / 0 =
follow the setting**, read at evaluation, the per-sensor override still wins, so a settings change applies to every
binding that did not set its own value without a rebind. The `databases` set uses `max_from:
{setting: infra_sql_database_sensor_max}` (item 20), its backup channels `skip_when: {field: name, in_setting:
infra_sql_backup_skip_databases}`, and the rollup `jobs_failed` `status_from: {setting: infra_sql_job_failed_status}`
(item 21). `critical_jobs` (a `string_list`) is not a bound; empty = none.

## [infra-S5] Migration (`0039_infra_sql`, provisional)

`revision = "0039"`, `down_revision = "0038"` (`revision_of("infra_sql")`). Plain DDL, both modes, idempotent: table
`infra_sql_sources`; `infra_relations_source_check` + `db`. No sensor type (`db_query` since F0), no event kind.
`downgrade()`: deletes `infra_relations` rows with `source = 'db'`, turns `blocked` collection states of source `db`
into `failed`, restores the CHECK, drops the table; `db` credentials kept (as other kinds). ORM: `models/infra_sql.py`.

# **[infra-S6]** Exchange Server (infrastructure line, slice S6 and S6b)

Design: infra-monitoring.md § 2.7, § 4.4, § 4.6, § 4.7.6, § 8.3, § 9.1, § 10.1 (S6 / S6b). API: [api.md
§ [infra-S6]](api.md#infra-s6-exchange-server). Architecture: § IT.11 (normative NL-1…NL-4 and the allow-list);
tasks `docs/dev/infra-s6-plan.md`. Migration `0040_infra_exchange` (provisional). Owner items 24–28: provisional
defaults are the settings below (item 29 is documentation).

**OFF is today.** Option A is gated by **`feature_infra_applications_enabled`**, option B additionally by
**`feature_infra_mgmt_cmdlets_enabled`** and the per-organisation opt-in (all OFF by default). OFF: no LDAP, probe or
PSRP connection, no privilege check, no member notice; stored rows kept; every [infra-S6] endpoint `409
feature_disabled`. Upgrading changes no row (`cmdlets_opt_in` false). Test: S6-Q2.

**Unverified** (each a stop step): every LDAP attribute, perf counter, service / event source name and CLIXML property
of architecture § IT.11.8 / IT.11.6; the `serialNumber` build format; the RBAC proxy command set. **Verified:** the
SE build floor 15.2.2562.17 and the lifecycle (§ IT.11.14); `msExchMDBAvailabilityGroup` as the DAG class; the
cmdlets' applicability to 2016 / 2019 / SE.

## [infra-S6] Credential kind `ldap` (node table)

Fields: architecture § IT.11.4. Stored form `{"source", "hosts", "domain", "security", "port", "username", "password":
sealed | null, "verify_tls", "ca_pem", "pinned_sha256"}`; write-only `password_set`; `KIND_FEATURE["ldap"] =
"infra_applications"`. Validation (`422`): `source: credential` needs `hosts` (1–4 host names / addresses) **or**
`domain` (DNS name), not both, plus `username` (UPN `user@domain`) and a password; `source: login_settings` takes no
other field (`login_settings_not_configured` when the AD login settings are absent or not LDAPS / StartTLS);
`security` ∈ `ldaps` / `starttls` (anything else → `plain_ldap_refused`); `verify_tls: false` only with
`pinned_sha256`. **NL-1:** every use goes through `device_may_use` / `resolve_device`; a typed host, another device or
a changed hosts / domain / port / security / TLS trust → `422 secret_required`, no connection. No credential →
`error_step: bind`, `error_class: no_credentials` ("No directory credentials"). Bind failure (LDAP result 49) →
`auth_failed` (F0 back-off and the cross-target pause).

## [infra-S6] Credential kind `psrp` (node table)

Fields: architecture § IT.11.4. Stored form `{"username", "password": sealed | null, "keytab": sealed | null, "realm",
"kdc", "transport", "port", "verify_tls", "ca_pem", "pinned_sha256"}`; write-only `password_set`, `keytab_set`;
`KIND_FEATURE["psrp"] = "infra_mgmt_cmdlets"`. Kerberos only (no `auth` field). Validation (`422`): `username` (UPN)
and a password or keytab (S3 keytab rules); `transport: http` while `infra_exchange_psrp_https_only` is ON →
`https_required`; `verify_tls: false` only with `pinned_sha256`; `kdc_required_with_sso` as a warning (S3).
**NL-1:** used only for KDCs of its realm and for member servers of the organisation device whose effective `psrp`
credential it is; a typed host, a non-member or a changed realm / KDC / transport / port / TLS trust → `422
secret_required`, no connection.

## [infra-S6] `infra_exchange_orgs` (one per `exchange_org` binding)

| Column | Type | Constraints |
|---|---|---|
| binding_id | integer | PK, FK `template_bindings.id` ON DELETE CASCADE |
| org_name | varchar(256) | NULL — from the `org` query |
| org_guid | uuid | NULL — `objectGUID` of the organisation container; a binding whose credential later reads another GUID → `error` "a different Exchange organisation" (no silent switch) |
| versions_seen | jsonb | NOT NULL DEFAULT '[]' — `[{"version": "15.2.2562.17", "servers": n}]` |
| server_order | jsonb | NOT NULL DEFAULT '[]' — member device ids in PSRP serving order (default: preview order, editable) |
| created_members | jsonb | NOT NULL DEFAULT '[]' — device ids this organisation's confirm created |
| member_notices | jsonb | NOT NULL DEFAULT '[]' — `[{"server": name, "change": "new" \| "removed", "at"}]`, one per open change (announced once with one `infra_sync` event; leaves the list when the change ends) |
| server_failures | jsonb | NOT NULL DEFAULT '{}' — `{device_id: {"reason", "at"}}` for display only (the retry clock is in memory) |
| cmdlets_opt_in | boolean | NOT NULL DEFAULT false |
| cmdlets_opt_in_by | integer | NULL, FK `users.id` ON DELETE SET NULL |
| cmdlets_opt_in_at | timestamptz | NULL |
| privilege_state, privileges_excess, privilege_notes, privileges_digest, privileges_checked_at, privilege_method, risk_accepted_digest, risk_accepted_at, risk_accepted_by | as `infra_storage_sources` | `privilege_method` ∈ `exchange_rbac` \| `none` (code); `privileges_excess` holds cmdlet **names** only; `privilege_notes` may hold `missing: <cmdlet>` |

Created with the binding (bind transaction), deleted with it. Unique: one `exchange_org` binding per `org_guid` (a
second → `409 exchange_org_bound` naming the existing device). Privileges: the shared `infra/privileges` rules
(architecture § IT.11.7), protection `infra_mgmt_cmdlets_block_excess`, audit prefix `infra_exchange`. Audit actions:
`infra_exchange.members`, `.server_order`, `.cmdlets_on`, `.cmdlets_off`, `.risk_accept`, `.risk_withdraw`; actor
`system`: `.blocked` / `.unblocked` (api.md § [infra-S6]).

## [infra-S6] Relations

`infra_relations.source` CHECK gains **`ldap`**: `member_of` Exchange server device → organisation service device
(`binding_id` = the `exchange_org` binding). Never deleted automatically; a server gone from the configuration NC →
the row kept, one `removed` entry in `infra_exchange_orgs.member_notices` and one `infra_sync` event (contract
correction: `infra_relations` has no `attributes` column, so the "removed" mark is the notice, not
`attributes.removed_at`; api.md `ExchangeOrg.members[].removed` reads it).

## [infra-S6] Schema-2 additions

- `queries[].requires_opt_in: mgmt_cmdlets` and `queries[].for_each_member: true` — rules and messages in
  architecture § IT.11.11.
- Kind field schemas: `ldap_read` (§ IT.11.2), `probe` (§ IT.11.3; source `http`), `mgmt_cmdlet` (reference only,
  `ref` ∈ `exchange.copy_status`, `exchange.database_status`, `exchange.dag_status`, `exchange.servers`,
  `exchange.component_state`, `exchange.queues`, `exchange.certificates`; a member parameter (`Server` / `Identity`)
  is never written in a file — it is bound by code through `for_each_member` from the organisation's LDAP rows
  (`argument X is bound by code`); in user files `mgmt_cmdlet queries are allowed only in shipped templates`).
- `wmi_method_read` catalog gains `registry.exchange_setup` (composite, one row, architecture § IT.11.8).
- Cross-binding matchers `exchange_db_mount`, `exchange_queue`, `dag_cluster` (`views[].backed_by.match`).

## [infra-S6] Sets

| Template | Set | key | label | attributes | sensor |
|---|---|---|---|---|---|
| `exchange_server` | `services` | `Name` | `DisplayName` | `State`, `StartMode` | attributes-only; rollup `services_stopped` (auto-start services not running) |
| `exchange_server` | `copy_queues` | `Name` (counter instance = database) | same | `CopyQueueLength`, `ReplayQueueLength` (as built) | per passive copy: channels `copy_queue`, `replay_queue` (no default thresholds) |
| `exchange_server` | `mounted_databases` | `Name` (counter instance = database) | same | `DatabaseMounted` (SE / 2019), `ActiveMailboxes` (2016 variant: `MSExchangeIS Store` instances) | attributes-only (read by the org join); v2: the counter's `_total` instance excluded |
| `exchange_endpoints` (v2) | `cert_smtp_25`, `cert_smtp_587`, `cert_tls_443` (one per certificate probe: `smtp_25`, `smtp_587`, `tls_443`) | `sha256` | `sha256` | `subject_cn` only (as the probe reports it; never the full subject, issuer, SAN or dates) | attributes-only; `ExchangeOrg.certificates_expiring[].subject_cn` (item 25) |
| `exchange_org` | `servers` | `objectGUID` | `name` | `dns_name`, `version`, `roles`, `dag` | attributes-only; view with `exchange_queue` |
| `exchange_org` | `dags` | `objectGUID` | `name` | `servers` (count), `ipv4` | attributes-only; view with `dag_cluster` |
| `exchange_org` | `databases` | `objectGUID` | `name` | `owning`, `dag`, `preferred_server`, `copies`, `mounted_on`, `on_preferred`, option B: `mounted`, `size_mb`, `last_full_backup_at` | rollup `databases_not_preferred` (`status_from: {setting: infra_exchange_db_not_preferred_status}`, item 26); view with `exchange_db_mount` |
| `exchange_org` | `copies` | `dn` (the copy object under its database) | `database` | `database`, `server`, `activation_preference` | attributes-only |
| `exchange_org` (B) | `copy_status` (query `for_each_member`: without `-Server` only the serving server's copies come back) | `Name` (`<database>\<server>`) | `Name` | `Status`, `ContentIndexState`, `CopyQueueLength`, `ReplayQueueLength`, `LastInspectedLogTime` | per copy: `status` (`value_map`: `Healthy` / `Mounted` ok; `Seeding` / `Initializing` / `Resynchronizing` / `SeedingSource` warning; `Failed` / `FailedAndSuspended` / `ServiceDown` / `Dismounted` down; `Suspended` warning; default unknown), `content_index` (`Healthy` ok, else warning) |
| `exchange_org` (B) | `database_status` | `Name` | `Name` | `MountedOnServer`, `Mounted`, `DatabaseSize`, `LastFullBackup` | attributes-only; read by the organisation join |
| `exchange_org` (B) | `component_state` | `state_key` (derived: `<server>/<Component>`) | `Component` | `server`, `Component`, `State` | attributes-only; rollup `servers_in_maintenance` (`status_from: {setting: infra_exchange_maintenance_status}`, item 27; counts only `ServerWideOffline` = `Inactive` rows — a paused S4 cluster node is not counted, later revision) |
| `exchange_org` (B) | `cmdlet_queues` | `Identity` (`<server>\<queue>`) | `Identity` | `server`, `DeliveryType`, `Status`, `MessageCount`, `NextHopDomain` | attributes-only |
| `exchange_org` (B) | `certificates` | `cert_key` (derived: `<server>/<Thumbprint>`) | `Subject` | `server`, `Thumbprint`, `Issuer`, `NotAfter`, `Services`, `Status`, `IsSelfSigned` | attributes-only |

Template sensor (rollup over a set) **`copies_unhealthy`** (option B): `count_where Status not_in [Healthy, Mounted]` on
`copy_status`, `warning_max: 0`, list field label.

**Derived row fields (as built, B9 S6-04; reversible default accepted by the lead).** The `exchange_org` attributes
that no LDAP / cmdlet row has — `servers.dns_name` / `version` / `roles` / `dag`, `dags.servers` (count) / `ipv4`,
`db_copies.database` / `server` / `activation_preference`, `databases.owning` / `dag` / `copies` / `preferred_server` /
`mounted_on` / `on_preferred` (and option B `mounted` / `size_mb` / `last_full_backup_at`), and the key fields
`component_state.state_key` (`<server>/<Component>`) and `certificates.cert_key` (`<server>/<Thumbprint>`) — are added
by the writer join `netmon.infra.exchange.join.enrich`, called from `writer.apply_batch` **before the set sync**, with
**at most 3 statements per batch** (architecture § IT.11.8). Value forms: `mounted_on` is the server's **short name in
lower case**; `preferred_server` is the server name **as Exchange reports it**; `on_preferred` compares the two by
short name (before the first dot), **case-insensitively**. The loader accepts these names **only on the shipped
`exchange_org`** (`schema2.derived_row_fields(template_id, file_source)` → `join.DERIVED`; empty for any other template
and for user / community / imported files, where they are `unknown field`).

Status values of `copy_status` are **unverified** per version (CLIXML fixtures + stop). Set caps: the template's
`max` up to `infra_set_max_instances`, as F0.

## [infra-S6] Settings keys

The table of architecture § IT.11.13 (normative there): `infra_mgmt_cmdlets_block_excess`,
`infra_exchange_psrp_https_only` (Protections); `infra_ldap_page_size`, `infra_ldap_timeout_s`,
`infra_probe_timeout_s`, `infra_psrp_operation_timeout_s`, `infra_psrp_max_objects`,
`infra_exchange_privilege_check_interval_s`, `infra_exchange_psrp_server_retry_s`, the owner-item settings
`infra_exchange_queue_warning` / `_down`, `infra_exchange_poison_warning`, `infra_exchange_cert_warning_days` /
`_down_days`, `infra_exchange_db_not_preferred_status`, `infra_exchange_maintenance_status` (Limits). Cross-key rules
there.

| Key | Default (range) | Group | Reason |
|---|---|---|---|
| `infra_first_run_concurrency` | 4 (1–1024, the same upper bound as `infra_collect_concurrency`: first runs are collections and run inside that total) | Limits | how many newly bound servers get their first version check and collection at the same time (the bindings a members / nodes confirm, the AD import or a VM promote creates); protects the collector and the monitored servers after a large confirm. The others wait, `Binding.first_run = "waiting"` (api.md) |
| `infra_soon_queue_max` | 1000 (1–100 000) | Limits | [infra-F0] bindings whose immediate collection (`run_soon`: a bind, a resume, sync now) was asked while the collector is starting (an area just switched ON), kept — one entry per binding — and run as soon as it is up; a request beyond it is logged and its binding gets the start's first-collection spread (within one interval, IT-X27). Every area switched OFF drops the kept requests (logged) |

Binding params with the same meaning (`queue_warning`, `queue_down`, `poison_warning`, `cert_warning_days`,
`cert_down_days`; integer, **default 0 = follow the setting** — not null: the loader refuses a null `integer`
default) are the `param` halves of setting-backed bounds (§ Schema 2 `sensors[]`):
null / 0 = follow the setting, read at evaluation; the per-sensor override wins.

## [infra-S6] Migration (`0040_infra_exchange`, provisional)

`revision = "0040"`, `down_revision = "0039"` (`revision_of("infra_exchange")`). Plain DDL, both modes, idempotent:
table `infra_exchange_orgs`; `infra_relations_source_check` + `ldap`. No sensor type (`app_probe` / `win_query`
since F0), no event kind (vendor events use `infra_vendor_event`). `downgrade()`: deletes `infra_relations` rows with
`source = 'ldap'`, turns `blocked` collection states of source `psrp` into `failed`, restores the CHECK, drops the
table; `ldap` / `psrp` credentials kept (as other kinds). ORM: `models/infra_exchange.py`.

# **[infra-S7]** SharePoint Server (infrastructure line, slice S7)

Design: infra-monitoring.md § 2.7, § 4.5, § 4.6 (no SharePoint cmdlets), § 4.7.7, § 8.3, § 10.1 (S7). API: [api.md
§ [infra-S7]](api.md#infra-s7-sharepoint-server). Architecture: § IT.12 (normative NL-1…NL-4); tasks
`docs/dev/infra-s7-plan.md`. Migration `0041_infra_sharepoint` (provisional). Owner items 30–39: provisional defaults
are the settings and param defaults below.

**OFF is today.** Gated by **`feature_infra_applications_enabled`** (OFF by default; no new toggle). OFF: no WinRM
query of the SharePoint templates, no web-application request, no member notice; stored rows kept; every [infra-S7]
endpoint `409 feature_disabled`. Upgrading changes no row. Test: S7-Q4.

**Never read with SQL:** the SharePoint databases (configuration, content, service applications). S7 has no
`sql_query`; content databases are the S5 `mssql_instance` `databases` rows, shown by a foreign view.

**Unverified** (each a stop step): every registry value of architecture § IT.12.4, every performance-counter class /
counter, service name and event source of § IT.12.6, the SharePoint response headers except
`X-SharePointHealthScore`, the content-database naming default, the 200 GB guidance. **Verified (2026-12-04):** the
build families (2016 16.0.4366–16.0.5565, 2019 16.0.10338–16.0.10417, SE from RTM 16.0.14326.20450, newest
16.0.20326.20278 of 2026-11-10), the SE one-year-per-build servicing policy, `X-SharePointHealthScore` 0–10 (MS-WSSHP
§ 3.1.5.19); lifecycle (design § 12, 2026-12-02).

## [infra-S7] `infra_sharepoint_farms` (one per `sharepoint_farm` binding)

| Column | Type | Constraints |
|---|---|---|
| binding_id | integer | PK, FK `template_bindings.id` ON DELETE CASCADE |
| farm_id | uuid | NULL — the seed's `…\Secure\ConfigDb` `Id` at bind; a member later reporting another GUID is a "no longer in this farm" notice, never a silent switch; **unique where not null** (`ux_infra_sharepoint_farms_farm_id`) → `409 sharepoint_farm_bound` |
| seed_device_id | integer | NULL, FK `devices.id` ON DELETE SET NULL — display only |
| created_members | jsonb | NOT NULL DEFAULT '[]' — device ids this farm's confirm created (an unbind's delete / pause touches only these) |
| member_notices | jsonb | NOT NULL DEFAULT '[]' — `[{"server": name, "device_id": int \| null, "change": "new" \| "removed", "at"}]`, one per change; a notice leaves the list when its condition ends (the S6 rule) |
| builds_seen | jsonb | NOT NULL DEFAULT '[]' — `[{"build": "16.0.20326.20278", "servers": n}]`, refreshed after member collections |

Created with the binding (bind transaction), deleted with it. No privilege columns (the farm uses no account;
`sharepoint_server` uses the S3 per-device state).

## [infra-S7] Relations

`member_of` SharePoint server device → farm service device, **source `winrm`** (already in
`infra_relations_source_check` since S4; no CHECK change), `binding_id` = the `sharepoint_farm` binding. Created only
by the members confirm, or automatically when `infra_sharepoint_member_auto` is true (one `infra_sync` event, audit
actor `system`). Never deleted automatically; `DELETE …/members/{device_id}` removes the row only.

## [infra-S7] Schema-2 additions (loader S7-02; messages normative)

- **`http_get.vhost`**: `<host name> | {param: key} | {item: field}` — RFC 1123, ≤ 253, no IP literal (`vhost must
  be a host name`); with `vhost`, `http_auth` is forced false (`http_auth cannot be true with vhost` when written
  true). **`http_get.extract[].header`**: `{field, header: <name>}`, name ∈ `HTTP_RESPONSE_HEADERS_READABLE` (`Server`,
  `Content-Type`, `MicrosoftSharePointTeamServices`, `SPRequestDuration`, `SPIisLatency`, `X-SharePointHealthScore`;
  case-insensitive) — else `response header X is not readable`; exactly one of `json_pointer` / `regex` / `contains`
  / `header`. **`http_get.expect_status: {item: field}`** of a `string_list` field (`expect_status item X holds a
  value that is not a status code`). **`probe` `tls_cert.vhost`**: as `http_get.vhost`.
- **`queries[].each_member: true`**: only in templates with `applies_to: {infra_kind: [service]}` and
  `requires.source: http` (`each_member needs a service template over http`); not with `each_node`; rows gain
  `member`. A sensor may not read an `each_member` query directly (`each_member queries feed sets`); a set reads it.
- **`queries[].for_each_when: <field>`** (and on the `for_each` sensor of that query): a `boolean` field of the
  `for_each` param's items (`for_each_when needs for_each` / `item field X is not a boolean`).
- **Sets over `for_each` queries**: `instance_sets[].query` may name a `for_each` query; the set reads the union of the
  expanded copies, each row gaining `item`; `key` may use `item` (e.g. `key: [item, member]`, joined with `/`).
- **Bounds `{setting, item}`** inside `for_each` sensors / sets: as the S5 `{setting, param}` form (normalised to the
  number plus `bounds_from: {<bound>: {setting, item}}`); item value null / 0 = follow the setting; the per-sensor
  override still wins. `item` must be an `integer` / `number` field (`item field X is not numeric`).
- **Param type `binding_list`**: `{key, type: binding_list, template: <template id>, max_items?: 1–64 (default 16),
  default: [], label, help?}` — `template` syntax checked at load (the target is another file); values checked at
  bind / params change (API § [infra-S7]).
- **`views[].foreign`**: `{template, set, bindings: "members" | {param: <binding_list key>}}`; the view then has no
  `set` (`foreign views name their set in foreign`); allowed only with `applies_to: [service]` (`foreign views are for
  service templates`); no `lookup` / `backed_by` on it. `views[].row_filter: {field: label | attr.<a>, regex: {param:
  <string key>} | <RE2 ≤ 200>}`. `views[].cell_bounds: [{field: attr.<a> | channel.<k>, divide_by?: 1–1 048 576,
  warning_min?, warning_max?, down_min?, down_max?}]` (≤ 8; each bound a number or `{setting}` of a numeric setting;
  0 on a `{setting}` down bound = none). Columns are checked against the target at read time (unknown → null cell).
- **`wmi_method_read`** catalog gains `registry.sharepoint_setup` (composite; reads exactly `…\16.0` `Version`, `…\16.0\WSS`
  `ServerRole`, `…\16.0\Secure\ConfigDb` `Id`; architecture § IT.12.4). F0 WMI class deny-list gains `Win32_Product`.
- **As built (S7-01…05, lead 2026-12-04):** with `vhost`, `http_get` rows gain `alive`, `status_code`, `ms`, `tls_ok`,
  `tls_error`; a TLS certificate failure is the row (`tls_ok: 0`, `alive: 0`, `status_code: null`) and no GET is sent.
  A set's `key` / `label` may be a list of 2–4 fields (joined `/` / ` / `). `{setting, item}` bounds only in `for_each`
  sensors. `row_filter` / `cell_bounds` only on foreign views (`X is only for foreign views`). NL-V 5 at save in both
  directions (binding → `422` at `template_id`; credential / profile → `422` at `credentials`).

## [infra-S7] Sets

| Template | Set | key | label | attributes | sensor |
|---|---|---|---|---|---|
| `sharepoint_server` | `setup` | `present` (one row) | version | `version`, `server_role`, `farm_id`, `farm_id_note` (`unreadable` \| `not_present` \| null), `build_month` | attributes-only (read by the farm's member logic and the `servers` foreign view) |
| `sharepoint_server` | `services` | `Name` | `DisplayName` | `State`, `StartMode` | attributes-only; rollup `services_stopped` (Auto and not Running) |
| `sharepoint_server` | `app_pools` | counter instance (`_Total` excluded) | same | the counter names `CurrentApplicationPoolState`, `CurrentApplicationPoolUptime`, `TotalWorkerProcessFailures`, `TotalApplicationPoolRecycles`, `CurrentWorkerProcesses` (sensor channels `state`, `uptime_s`, `failures`, `recycles`) | per pool (skip `infra_sharepoint_app_pools_ignore`), `max_from: {setting: infra_sharepoint_app_pool_sensor_max}`, `missing_policy: warning`; rollup `app_pools_not_running` (`status_from: {setting: infra_sharepoint_app_pool_stopped_status}`) |
| `sharepoint_server` | `iis_sites` | counter instance | same | `current_connections`, `service_uptime` | attributes-only; rollup `sites_stopped` |
| `sharepoint_farm` | `web_app_servers` | `item` + `member` | `<item host> on <member>` | `alive`, `ms`, `health_score`, `tls_ok`, `tls_error`, `status_code` | per row; rollup `web_app_server_failures` (`count_where alive = 0`) |

Template sensors: `sharepoint_server` `aspnet`, `sharepoint_requests`, `sp_events`; `sharepoint_farm` per web
application `web_app__<id>` (channels `alive`, `ms`, `health_score`, `server_ms`, `tls_ok`, `keyword`) and
`cert__<id>` (`days_left`, `chain_ok`, `name_ok`). Every query feeds a sensor or a set (architecture § IT.12.6).

## [infra-S7] Settings keys

The table of architecture § IT.12.12 (normative there): `infra_sharepoint_web_app_warning_ms` / `_down_ms`,
`infra_sharepoint_health_score_warning` / `_down`, `infra_sharepoint_cert_warning_days` / `_down_days`,
`infra_each_member_requests_max`, `infra_sharepoint_app_pool_sensor_max`, `infra_sharepoint_app_pools_ignore`
(`string_list`), `infra_sharepoint_app_pool_stopped_status` (`warning` \| `down`),
`infra_sharepoint_content_db_warning_gb` / `_down_gb`, `infra_sharepoint_member_auto` (Limits). No protection key.
Item fields `warning_ms` / `down_ms` of `web_apps` are the `item` halves of setting-backed bounds (null / 0 = follow).

## [infra-S7] Migration (`0041_infra_sharepoint`, provisional)

`revision = "0041"`, `down_revision = "0040"` (`revision_of("infra_sharepoint")`). Plain DDL, both modes,
idempotent: table `infra_sharepoint_farms` + the partial unique index on `farm_id`. No sensor type (`win_query` /
`app_probe` since F0), no event kind, no relation-source change (`winrm` since S4). `downgrade()`: deletes the
`infra_relations` rows whose `binding_id` is a `sharepoint_farm` binding, drops the index and the table. ORM:
`models/infra_sharepoint.py`.


## [infra-S8] Custom script sensor (infrastructure line, slice S8)

Architecture § IT.13 (normative for the runner, protocol, isolation, results and settings); api.md § [infra-S8].
Feature `custom_scripts` (OFF by default; requires `audit`). Lines marked **[needs NL approval]** change a
network-line table, CHECK or list.

## [infra-S8] `custom_script_files` (one per file ever listed or approved)

| Column | Type | Constraints |
|---|---|---|
| id | integer | PK, identity |
| path | text | NOT NULL, UNIQUE — relative to the runner's scripts directory, `/`-separated, ≤ 512, no `..`, no leading `/` (CHECK `path !~ '(^/|(^|/)\.\.(/|$))'`) |
| state | text | NOT NULL DEFAULT `'unapproved'`, CHECK in (`unapproved`, `pending_second`, `approved`, `changed`, `missing`, `not_runnable`, `revoked`) |
| state_detail | text | NULL — the runner's file-state detail for `not_runnable` (`not_admin_owned`, `writable_by_others`, `symlink`, `too_large`, `unsupported_type`, `not_executable`), ≤ 200 |
| kind | text | NULL, CHECK in (`exec`, `py`, `ps1`) — from the last listing |
| seen_sha256 | char(64) | NULL — last listed hash (lower-case hex); null for `too_large` / never listed |
| seen_size | bigint | NULL |
| seen_at | timestamptz | NULL — last listing that contained the file |
| approved_sha256 | char(64) | NULL — set by approve; kept on `changed` / `missing` / `revoked` (shows what was approved) |
| approved_size | bigint | NULL |
| approved_by | integer | NULL, FK `users.id` ON DELETE SET NULL |
| approved_by_name | text | NULL — kept when the user is deleted (audit-style display) |
| approved_at | timestamptz | NULL |
| first_approved_by | integer | NULL, FK `users.id` ON DELETE SET NULL — the first admin while `pending_second` (owner item 52); confirm by the same user → `409 second_admin_required` |
| secret_mode | text | NOT NULL DEFAULT `'none'`, CHECK in (`none`, `env`, `stdin`) — set at approve |
| note | text | NOT NULL DEFAULT `''`, ≤ 500 — the approver's note |
| created_at | timestamptz | NOT NULL DEFAULT now() |

Rows are never deleted by a scan (a vanished file is `missing`); `DELETE /api/custom-scripts/files/{id}` removes a row
that is not `approved` / `pending_second` and has no sensor (`409 script_in_use`). A file listed again after `missing`
with the approved hash goes back to `approved` (audit actor `system`).

## [infra-S8] Sensor type `custom_script` [needs NL approval]

`SENSOR_TYPES_ORDER` += `custom_script` (not binding-only; `source: "script"`; `SCRIPT_TYPES`); no fixed config
fields or channels. Created, changed and tested only through `/api/custom-scripts/sensors`; `POST /api/sensors`,
`POST /api/sensors/test` and a `PATCH /api/sensors/{id}` of `type` / `config` → `422 custom_script_sensor_type`.
`origin = 'custom_script'` (existing column).

**`sensors.config`** (validated by `schemas/custom_scripts.py`; never holds a secret value):

```json
{"script_id": 12,
 "args": [{"name": "port", "type": "number", "value": 443, "pass": "argv"},
          {"name": "host", "type": "placeholder", "value": "{host}", "pass": "argv"},
          {"name": "api_token", "type": "secret", "value": null, "pass": "env"}],
 "profile_id": null, "timeout_s": null, "on_failure": "default", "format": "auto"}
```

- `args` ≤ `custom_scripts_max_args`; `name` `^[A-Za-z][A-Za-z0-9_]{0,31}$`, unique case-insensitively; `type` ∈
  `text | number | placeholder | secret`; `pass` ∈ `argv | env | stdin`; **`secret` + `argv` → `422 secret_in_argv`**;
  a `secret` item's `value` is always `null` in `config` (the value is in `custom_script_sensor_secrets`).
- `profile_id`: a `connection_profiles.id` listed in `custom_script_profile_grants`, or null.
- `timeout_s`: null (= `custom_scripts_timeout_s`) or 1–`custom_scripts_timeout_max_s`.
- `on_failure` ∈ `default | unknown | down` (owner item 48); `format` ∈ `auto | nagios | json`.
- `interval_s` (sensor column) ≥ `custom_scripts_min_interval_s` at save (`422 interval_below_floor`).

**`sensors.state.custom_script`** (last run only, owner item 49; written by the runtime):
`{"at", "sha256", "exit_code", "signal", "timed_out", "run_id", "killed_reason", "survivors", "leftover_killed", "orphans_killed", "supervisor_signal", "notes", "duration_ms", "format_used": "nagios" |
"json" | null, "message", "long_text" (masked, ≤ stdout cap, admin-only in the API), "stdout_truncated",
"perf_skipped": n, "channels_over_cap": n, "skipped_runs": n, "effective_interval_s", "effective_timeout_s",
"labels": {key: label} (stable key assignment, architecture § IT.13.7; ≤ `custom_scripts_max_channels` entries, an
entry removed with its channel), "script_thresholds": {key: {warning_min, warning_max, down_min, down_max}} (the
defaults last written), "ranges": {key: {warn, crit}} (range text, ≤ 64 characters each)}`. No stderr (debug log only, masked). No history table: past statuses and messages are the sensor's events.

**Channels:** `sensor_channels` rows created by the runtime from perf labels / JSON keys (key `[a-z0-9_]{1,64}`, unit
from the UOM, ≤ `custom_scripts_max_channels`); default thresholds from the script's ranges (architecture § IT.13.7
mapping) are written into the four threshold columns while those still equal `state.custom_script.script_thresholds`
(or are all null); `Channel.effective_thresholds.source` is then `"script"`, else `"admin"` and the runtime never
overwrites them. No new column on the shared `sensor_channels` table.

## [infra-S8] `custom_script_sensor_secrets`

| Column | Type | Constraints |
|---|---|---|
| sensor_id | integer | FK `sensors.id` ON DELETE CASCADE |
| name | text | the `args[].name` of a `secret` item |
| sealed | jsonb | NOT NULL — `credentials.seal({"value": …}, owner="custom_script_sensor:<sensor_id>")` |
| updated_at | timestamptz | NOT NULL DEFAULT now() |

PK `(sensor_id, name)`. Written only by `POST` / `PATCH /api/custom-scripts/sensors` (write-only field); a secret
item removed from `args` deletes its row in the same transaction. Never read by an API; never exported, captured or
backed up in clear (the database backup holds the sealed value, as every credential).

## [infra-S8] `custom_script_profile_grants` (owner item 44)

| Column | Type | Constraints |
|---|---|---|
| profile_id | integer | PK, FK `connection_profiles.id` ON DELETE CASCADE |
| granted_by | integer | NULL, FK `users.id` ON DELETE SET NULL |
| granted_at | timestamptz | NOT NULL DEFAULT now() |

Empty by default. An infra table, so the shared `connection_profiles` table gets no column. Ungranting a profile used
by sensors is allowed (the choice is the admin's): those sensors go `unknown` "profile no longer granted" at the next
run and the response lists them (`affected_sensors`).

## [infra-S8] Event kind `custom_script_runner` (approved by the network lead)

`events_kind_check` + `custom_script_runner` (network lead's condition 1, architecture § IT.13.9; the kind
**approved** 2026-12-04, both CHECKs `NOT VALID` + `VALIDATE`): written when the
runner verdict changes (`ok` ↔ `not_reachable` / `not_isolated: <check>` / protocol mismatch), `device_id`,
`sensor_id`, `group_id` null, `new_status` `down` (not ok) or `up` (ok again), message e.g. `Script runner not
isolated: data directory readable`. One event per change, never per retry. Visible to admins and viewers like other
system events; not an alert source by itself (the script sensors' own `unknown` statuses are).

## [infra-S8] Feature and settings keys

- `feature_custom_scripts_enabled` (bool, **false**): `custom_scripts` in `FEATURES`, `INFRA_FEATURES`,
  `NON_AREA_FEATURES`; `FEATURE_REQUIRES["custom_scripts"] = "audit"` (**approved** by the network lead
  2026-12-04: the `infra_mgmt_cmdlets` pattern — 422 on enabling, "inactive" with a confirm, audit `inactive` /
  `reactivated`, round-trip test; architecture § IT.13).
- Settings: the table of architecture § IT.13.11 (normative there): Limits `custom_scripts_timeout_s`,
  `_timeout_max_s`, `_concurrency`, `_min_interval_s`, `_stdout_max_bytes`, `_stderr_max_bytes`, `_cpu_seconds`,
  `_memory_mb`, `_max_processes`, `_kill_grace_s`, `_kill_deadline_s`, `_max_args`, `_max_channels`, `_scan_interval_s`, `_max_files`, `_max_depth`,
  `_max_file_mb`, `_content_view_max_bytes`, `_json_max_depth`, `_sealed_suspect_ms`, `_failure_status` (`unknown` | `down`), `_badge_in_notifications`;
  Protections `custom_scripts_check_host_egress` (true), `_require_sealed_copy` (true), `_require_admin_owned` (true), `_follow_symlinks` (false),
  `_show_content` (false), `_two_admin_approval` (false), `_windows_powershell` (false). Every key carries its reason
  text in `SETTING_REASONS`; cross-key rule `timeout_s ≤ timeout_max_s`. Appended to `services/settings.py` /
  `schemas/infra_settings.py` **[needs NL approval: shared append-only list]**.
- Preferences: family `infra.scripts.view` `{"filter"?: "all" | "attention" | "approved" | "unapproved",
  "last_run_expanded"?: bool}` in `users.preferences` (`services/preferences.py`, append **[needs NL approval]**).

## [infra-S8] Audit actions

As architecture § IT.13.10: entity types `custom_script_file` (id, path) and `sensor` (id, name, device). `changes`
never hold a secret value: secret `args` items appear as `{"name", "type": "secret", "pass", "value": "***"}`, and
`redact()` runs on top. Content of a script is never audited (only `path` + `sha256` of a view).

## [infra-S8] Migration (`infra_custom_scripts`, provisional: the next free number)

`revision` / `down_revision` provisional: the next free number, after 1.10.0's `0043_aws_connections` and `0044_aws_inventory` (`revision_of("infra_custom_scripts")`). Both DB modes; idempotent.

**Upgrade:**
1. `CREATE TABLE IF NOT EXISTS` `custom_script_files`, `custom_script_sensor_secrets`, `custom_script_profile_grants`.
2. `sensors_type_check` (approved 2026-12-04; the hunk still goes to the lead before pushing): `ALTER TABLE sensors DROP CONSTRAINT IF EXISTS sensors_type_check;
   ALTER TABLE sensors ADD CONSTRAINT sensors_type_check CHECK (type IN (<full list incl. custom_script>)) NOT VALID;
   ALTER TABLE sensors VALIDATE CONSTRAINT sensors_type_check;` (full list = `SENSOR_TYPES_ORDER`, § 10.3 merge rule;
   `NOT VALID` keeps the lock short, `VALIDATE` proves existing rows).
3. `events_kind_check` + `custom_script_runner` the same way (`NOT VALID`, then `VALIDATE`) (approved 2026-12-04).
4. No data change; feature stays OFF (no settings row written).

**Downgrade — split, following the `0036` precedent** (network lead, 2026-12-04):
1. **`custom_script` sensors (user configuration) → refuse.** `SELECT count(*) FROM sensors WHERE type =
   'custom_script'`; > 0 → raise `RuntimeError("0042 downgrade refused: N custom_script sensor(s) exist; delete them
   in Settings › Custom scripts first")` **before anything is changed**. Never deleted by the migration.
2. **`custom_script_runner` events (history) → deleted**, explicitly, as `0036` does for `infra_vendor_event`:
   `DELETE FROM events WHERE kind = 'custom_script_runner'`; the exact row count is **printed and logged**
   (`log.warning("infra_custom_scripts downgrade: deleted %d event(s) of kind custom_script_runner", n)`).
3. Drop the three tables; re-add both CHECKs without the new values (`NOT VALID`, then `VALIDATE`).
Test `tests/test_infra_migration_scripts.py`: up / down / up in both modes; downgrade with one sensor → refused, the
message carries the count, sensor and events untouched; downgrade with no sensor and 3 runner events → succeeds, the
log line says 3, no such event left; `test_sensor_types_check.py` green. ORM: `models/infra_scripts.py`.

# **[1.10.0]** Phase 4, part 1: shared AWS connections
<a id="aws-connections-1-10"></a>

Ported from the phase-4 data model of branch `phase4-0a` (PR #37, "[4] Phase 4 additions"), trimmed to the
connections; the cloud / flow-log tables come with part 2. The text below is phase4-0a's; read "1.4.x" as **1.9.0**
(the release the legacy mirror serves for a container rollback). Changes against the PR: architecture § 15.1.20.

## [4] Enum changes (connections part)
| Name | Values |
|---|---|
| **[4]** `aws_auth_mode` | `roles_anywhere`, `access_key`, `default_chain` |
| **[4]** `aws_access_mode` | `direct`, `assume_role`, `ra_role` |

No feature toggle and no settings key (a connection is configuration).

## [4] AWS connections (migration P4-1 = `0043_aws_connections`)

Implementation spec: [architecture § 15.1](architecture.md#spec-4-0a) (1.10.0: [§ 19](architecture.md#aws-1-10)). Partition `aws` only; one hop per consumer.

### `aws_connections`
| Column | Type | Constraints |
|---|---|---|
| id | integer | PK identity |
| name | varchar(64) | NOT NULL UNIQUE; 1–64 printable characters, trimmed |
| is_default | boolean | NOT NULL DEFAULT false; partial unique index `aws_connections_one_default ON (is_default) WHERE is_default` |
| auth_mode | text | NOT NULL CHECK in aws_auth_mode |
| region | varchar(32) | NOT NULL — 3b `REGION_RE`; the STS region and the default Roles Anywhere region |
| proxy_mode | text | NOT NULL DEFAULT 'env' CHECK in (`env`, `direct`, `custom`) |
| proxy_url | varchar(512) | NULL — required for `custom`; 3b `proxy_error` rules (http(s)://host:port, no credentials, netguard) |
| endpoint_overrides | jsonb | NOT NULL DEFAULT '[]' — `[{"service": "sts", "region": "il-central-1", "url": "https://vpce-0abc-xyz.sts.il-central-1.vpce.amazonaws.com"}]`; ≤ 40 rows; unique (service, region); `service` in the registered list (4-0a: `sts`, `rolesanywhere`; later PRs add `ec2`, `directconnect`, `logs`, `monitoring`, `s3`, `route53`, `sns`); `region` matches `REGION_RE`; `url` passes the 3b `endpoint_error` (https://host[:port], no path / query / credentials, netguard) |
| settings | jsonb | NOT NULL DEFAULT '{}' — the mode's fields, same names and rules as the 3b `assistant` object: `access_key_id`, `secret_access_key_enc`, `session_token_enc`, `access_key_created_at`, `ra_region` (null = `region`), `ra_trust_anchor_arn`, `ra_profile_arn`, `ra_role_arn`, `ra_session_seconds` (900–43200, default 3600), `ra_cert_pem`, `ra_chain_pem`, `ra_key_enc`, `ra_cert_uploaded_at`, **[1.10.0]** `ra_key_source` (`"upload"` \| `"csr"` \| null = unknown: where the stored certificate's key came from; set when the certificate is stored, copied with it, cleared with it; not a secret, no migration), `ra_csr_pem`, `ra_csr_key_enc`, `ra_csr_subject`, `ra_csr_created_at` |
| aad_scope | varchar(48) | NOT NULL — `assistant` for the row created by P4-1; `aws.conn.<16 hex>` for every other row (generated at create, never changed) |
| last_test | jsonb | NULL — `{"ok", "at", "by", "error_code", "account", "arn"}` |
| created_at, updated_at | timestamptz | NOT NULL DEFAULT now() |

- **Secrets**: AES-GCM (`services/crypto.py`) with AAD `f"{aad_scope}.{field}".encode()`, `field` ∈
  `secret_access_key`, `session_token`, `ra_key`, `ra_csr_key`. For `aad_scope = 'assistant'` these are exactly the
  1.4.x AADs (`AAD_SECRET_ACCESS_KEY` … in `assistant/config.py`), so P4-1 copies ciphertexts verbatim.
- **Validation** (pure `aws.connections.field_errors` / `required_errors`): the 3b rules for the mode's fields
  (`TRUST_ANCHOR_RE`, `PROFILE_RE`, `ROLE_RE` narrowed to `arn:aws:`; `ACCESS_KEY_RE`; session token ≤ 4096); an ARN
  value containing `arn:` twice → "the ARN appears twice — paste it once"; required fields per mode as 3b
  `required_errors` (without the Bedrock `model_id`).
- **Host certificate files** (`NETMON_AWS_RA_CERT_FILE`, `…_KEY_FILE`, `…_CHAIN_FILE`, 3b) apply to the **default**
  connection only, when it is `roles_anywhere`; certificate upload / CSR on that connection then answer `409
  conflict` (as 3b).
- `connection_hash(view)` (pure, test binding and cache key) = SHA-256 of the canonical JSON of `auth_mode`, `region`,
  `proxy_mode`, `proxy_url`, `endpoint_overrides` (sorted), the non-secret `settings` fields, and SHA-256 of each
  secret / certificate / chain / key (3b `connection_hash` method).
- **Delete**: `409 conflict` while a consumer references it (explicitly, or implicitly through `connection_id: null`
  while it is the default — for the assistant only while it is ON or has a model configured, architecture
  § 15.1.16), or while it is the default and another connection exists. Deleting the last connection
  is allowed when nothing uses it.

### Consumer access (the same shape everywhere)
`connection_id integer NULL` (FK `aws_connections.id` ON DELETE RESTRICT where it is a column; null = the default
connection) and `access jsonb NOT NULL DEFAULT '{"mode": "direct"}'` = `{"mode": aws_access_mode, "role_arn": str |
null, "external_id": str | null}`.
- `assume_role`: `role_arn` required (`^arn:aws:iam::\d{12}:role/[\w+=,.@/-]{1,512}$`); `external_id` optional,
  2–1224 characters of `[\w+=,.@:/-]`.
- `ra_role`: `role_arn` required, the connection must be `roles_anywhere`, the role's account must equal the
  profile ARN's account (`422` "must be in the profile's account"); `external_id` must be null.
- `direct`: `role_arn` and `external_id` null.
- `external_id` is stored in clear (it is not a secret in the AWS model), returned to admins, never written to audit
  rows or logs (audit shows `external_id_set: true`).
- Stored in: the settings object `assistant` (4-0a); later `aws_accounts`, `aws_flowlog_sources` (columns),
  `s3_backup`, `ha.dns` (keys).

### `assistant` settings object (3b) after P4-1
- Gains `"connection_id": <id> | null` and `"access": {"mode": "direct", "role_arn": null, "external_id": null}`.
- `region` (Bedrock region), `model_id*`, `endpoint_url`, `control_endpoint_url`, `prompt_caching`, the
  data-sharing options, `prices`, `chat_models`, `last_test` are unchanged.
- **Legacy authentication keys** (`auth_mode`, `access_key_id`, `secret_access_key_enc`, `session_token_enc`,
  `access_key_created_at`, every `ra_*` incl. `ra_endpoint_url`, `proxy_mode`, `proxy_url`) stay in the row, are no
  longer read by the app, and are **mirrored** from the `aad_scope = 'assistant'` connection while the assistant uses
  it with access `direct` (architecture § 15.1.4). Dropped by the first migration of the release after phase 4.
- `connection_hash` of the assistant (test binding): SHA-256 over `region`, `model_id`, `model_id_light`,
  `endpoint_url`, `control_endpoint_url`, `prompt_caching`, the resolved connection id, that connection's
  `connection_hash`, `access.mode`, `access.role_arn` and SHA-256 of `access.external_id`.
- `assistant_kb` is unchanged (the Knowledge Base uses the assistant's chain).

### Pure vectors (`aws.credcache.chain_key`, `aws.sts.session_name`, `aws.errors.map_sts`, `aws.errors.hints_for`, `aws.certs.source_identity`)
- Chain key: connection 1 (hash `h1`), access `direct` → `(1, "h1", "direct", None, None)`; access `{assume_role,
  arn:aws:iam::222222222222:role/netmon-bedrock, "ext"}` → `(1, "h1", "assume_role", "arn:…:role/netmon-bedrock",
  sha256("ext"))`; after a save of connection 1 (hash `h2`) both keys change.
- `session_name("assistant")` → `netmon-assistant`; with `NETMON_NODE_NAME=office 1` → `netmon-assistant-office-1`;
  a 70-character result is cut to 64.
- `source_identity`: CN `netmonitor.example.net` → `CN=netmonitor.example.net`; a CN of 62 characters → the CN
  itself; no CN, serial 291 → `ID=0123`; CN `NetMonitor Server` → `CN=NetMonitor Server` + warning
  `cn_not_source_identity_safe`.
- `map_sts` (HTTP 403, `<ErrorResponse><Error><Type>Sender</Type><Code>AccessDenied</Code><Message>User:
  arn:aws:sts::111111111111:assumed-role/netmon-base/1f71c5 is not authorized to perform: sts:SetSourceIdentity on
  resource: arn:aws:iam::222222222222:role/netmon-bedrock</Message></Error></ErrorResponse>`) →
  `aws_assume_role_denied`, `details[0] = {"hop": 1, "from_arn": "arn:aws:sts::111111111111:assumed-role/netmon-base/1f71c5",
  "role_arn": "arn:aws:iam::222222222222:role/netmon-bedrock", "action": "sts:SetSourceIdentity"}`.
- `hints_for`: action `sts:SetSourceIdentity` → `["set_source_identity"]`; `sts:TagSession` → `["tag_session"]`;
  `sts:AssumeRole` with a Roles Anywhere base → `["caller_policy", "trust_policy", "external_id",
  "set_source_identity", "scp"]`; the same with an access-key base → without `set_source_identity`;
  `RegionDisabledException` → `["sts_region"]`; `CreateSession` 403 "Unable to assume role" →
  `["ra_trust_policy", "ra_subject_cn", "ra_issuer_cn", "ra_profile_role"]` with `values` `{trust_anchor_arn,
  cert_cn, issuer_cn, profile_arn, role_arn}` taken from the connection and its certificate; "Untrusted signing
  certificate" → `["ra_untrusted_cert"]`; an `httpx.ConnectError` to `sts.il-central-1.amazonaws.com` →
  `["vpc_endpoint_or_proxy"]` with `values.host`.
- [1.10.0] network causes (`errors.network_cause` → `details[0].cause`, `errors.network_hints`; also on the flow-log
  Test's `describe_flow_logs` / `list` / `read` / `filter` steps with service `ec2` / `s3` / `logs`):
  `ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate")`
  → `tls_untrusted`, `["tls_corporate_ca", "vpc_endpoint_or_proxy"]`; `ProxyError("403 Forbidden")` → `proxy`,
  `["vpc_endpoint_or_proxy"]`; `ConnectError("[Errno 11001] getaddrinfo failed")` → `dns`, `["dns_resolve",
  "vpc_endpoint_or_proxy"]`; `ConnectError("[Errno 111] Connection refused")` → `refused`, `["vpc_endpoint_or_proxy"]`;
  `ConnectTimeout` → `timeout`, `["network_timeout", "vpc_endpoint_or_proxy"]`; an `aws_network` with an HTTP status
  (an AWS answer) → `[]`; a Bedrock host → `[]`. A full URL in the exception text becomes `scheme://host`.
- `awsxml` refuses `<!DOCTYPE` and `<!ENTITY` (→ `aws_network` "invalid response") and inputs over the size cap.

## [1.10.0] Migration `0043_aws_connections`
- `revision = "0043"`, `down_revision = "0042"` (1.9.0's `0042_operations`); placeholder `PLACEHOLDER = "P4-1"`
  (tests find it by placeholder). It was `0013_phase4_aws_connections` on `0012` on the phase4-0a branch.
- Upgrade: the table, the partial unique index, and — when the 1.9.0 `assistant` row holds authentication values —
  "Default" (`aad_scope = 'assistant'`, ciphertexts copied verbatim, `connection_id` / `access` set on the
  assistant). Plain SQL, idempotent, both database modes (a plain table; never a hypertable). No `secret.key` needed.
- Downgrade: refused while another connection exists or the assistant uses a hop / another connection, unless
  `NETMON_FORCE_DOWNGRADE=1`; removes `connection_id` / `access` and drops the table (the 1.9.0 keys hold the last
  mirrored state).
- Lineage (`netmon.db.migrate.LINEAGE_MARKERS`): `("aws_connections", "aws_connections", None)` — a database stamped
  by the phase4-0a numbering (`0013` with `aws_connections`) is refused unchanged.
- Secrets: `netmon secrets rekey` re-encrypts `settings.secret_access_key_enc`, `session_token_enc`, `ra_key_enc`,
  `ra_csr_key_enc` of every row (AAD `<aad_scope>.<field>`) in the same transaction as every other secret; a value
  shared byte-identically with the mirrored `assistant` keys stays identical after the re-key.
- Upgrade 1.9.0 → 1.10.0 with a configured assistant: no admin action; tested in both modes
  (`tests/test_aws_upgrade_19.py`, `tests/test_p4_aws_migration.py`).

---

# **[1.10.0]** Phase 4, part 2: VPC Flow Logs
<a id="aws-flowlogs-1-10"></a>

Design: [architecture § 15.2](architecture.md#aws-flowlogs-1-10). API: [api.md § 1.10.0 part 2](api.md#aws-flowlogs-1-10).
Ported from the phase-4 data model of `phase4-0a` (`aws_flowlog_sources`, `aws_flowlog_objects`, `aws_if_index`,
`flow_exporters` changes P4-3), trimmed to 1.10.0; the plan's `aws_flow_paths`, `aws_flow_rejects`,
`aws_flow_edges`, `aws_tgw_drops` are **not** created (architecture § 15.2.17). No new time-series table: flow-log
records are stored in the phase-3 `flow_*_1m` tables and hourly objects (§ [3] Flow collector).
**[1.10.0 search]** the opt-in record store `aws_flow_records` (§ [1.10.0 search] below) is the one time-series table
added later; it also lengthens the retention of `aws_flow_interfaces` / `aws_flow_addresses` / cloud exporters to
`max(flow_rollup_retention_days + 1 days, aws_flowlogs_raw_retention_hours + 24 h)`.

## [4] Enum changes (flow-log part)
| Name | Values |
|---|---|
| `flow_protocol` (`flow_exporters.protocols`) | + `vpc_flow_log` |
| **new** `flow_exporter_kind` | `device` (phase 3), `aws_vpc`, `aws_unresolved` |
| **new** `flow_exporter_action` | `accept`, `reject` (cloud exporters only) |
| **new** `flowlog_destination` | `s3`, `cwl` |
| **new** `flowlog_layout` | `auto`, `plain`, `hive` |
| **new** `flowlog_object_state` | `done`, `failed`, `skipped` |
| **new** `flowlog_object_reason` | `too_old`, `unsupported_format`, `too_large`, `format_unusable`, `read_error`, `gzip_error`, `aws_error` |
| **new** `flowlog_health` | `ok`, `warning`, `error`, `disabled` |
| **new** `flowlog_resolved_by` | `record`, `flow_log`, `lookup` |
| **new** `flowlog_address_origin` | `record`, `learned`, `lookup` |
| `feature` | + `aws_flow_logs` |
| test-id kind (`services.testids`) | + `aws_flowlog_source` |

## [4] Feature toggle `aws_flow_logs`
`feature_aws_flow_logs_enabled` (bool, default **false**; network line `FEATURES`, no `FEATURE_REQUIRES`).

| State | Effect |
|---|---|
| OFF | no collector task, **no AWS request of any kind**; `/api/aws/flowlogs/*` and `scope=cloud` → `409 feature_disabled`; the AWS tab card, the Features detail, the Flows cloud scope are hidden; sources, register, cursors, interfaces and stored aggregates are kept (phase-3 retention keeps running) |
| ON | the collector polls every `enabled` source; the cloud scope appears on the Flows page (which is shown when `flows` **or** `aws_flow_logs` is ON) |

Turning `flows` OFF does not affect flow logs (the UDP receivers close; the flows read endpoints stay for the cloud
scope while `aws_flow_logs` is ON).

## [4] `flow_exporters` changes
| Column | Change |
|---|---|
| `kind` | **new** `text NOT NULL DEFAULT 'device'`, `CONSTRAINT flow_exporters_kind_check CHECK (kind IN ('device','aws_vpc','aws_unresolved'))` |
| `address` | `DROP NOT NULL`; constraint `flow_exporters_address_key` dropped, replaced by `CREATE UNIQUE INDEX ux_flow_exporters_address ON flow_exporters (address) WHERE kind = 'device'`; `CONSTRAINT flow_exporters_address_kind_check CHECK ((kind = 'device') = (address IS NOT NULL))` |
| `ext_key` | **new** `varchar(160) NULL` — `<cloud_key>:<action>`; `CREATE UNIQUE INDEX ux_flow_exporters_ext_key ON flow_exporters (ext_key) WHERE ext_key IS NOT NULL`; `CHECK ((kind = 'device') = (ext_key IS NULL))` |
| `cloud_key` | **new** `varchar(128) NULL` — `aws:<account>:<region>:<vpc-id>` (`aws_vpc`) or `awsfl:<source id>` (`aws_unresolved`); index `ix_flow_exporters_cloud_key` |
| `action` | **new** `text NULL CHECK (action IN ('accept','reject'))`; `CHECK ((kind = 'device') = (action IS NULL))` |
| `account_id` | **new** `char(12) NULL` (`aws_vpc`) |
| `region` | **new** `varchar(32) NULL` (`aws_vpc`) |
| `vpc_id` | **new** `varchar(32) NULL` (`aws_vpc`), index `ix_flow_exporters_vpc_id` |
| `source_id` | **new** `integer NULL REFERENCES aws_flowlog_sources(id) ON DELETE SET NULL` (`aws_unresolved` only; the VPC exporters are shared by sources) |
| `protocols` | `flow_exporters_protocols_check` re-created with `vpc_flow_log` |

Cloud exporters: `state = 'accepted'`, `device_id` NULL, `sampling_seen = 1`, `sampling_override` NULL,
`protocols = '{vpc_flow_log}'`; created by the collector (`INSERT … ON CONFLICT (ext_key) WHERE ext_key IS NOT NULL
DO NOTHING`), always in pairs (accept, reject) per `cloud_key`. At most `aws_flowlogs_max_vpcs` `aws_vpc` cloud keys
(the 256 cap of phase 3 counts `kind = 'device'` only). Phase-3 code that loads or attributes exporters by address
filters `kind = 'device'`; `GET /api/flows/exporters` lists device exporters unless `kind` is given.

**Exporter key vectors** (pure `normalize.exporter_keys`): account `123456789010`, region `eu-west-1`, VPC
`vpc-0a1b2c3d4e5f67890`, action `ACCEPT` → `cloud_key = "aws:123456789010:eu-west-1:vpc-0a1b2c3d4e5f67890"`,
`ext_key = "aws:123456789010:eu-west-1:vpc-0a1b2c3d4e5f67890:accept"`; action `REJECT` → `…:reject`; action `-` →
`…:accept` (+ `action_unknown`); VPC unresolved, source 7 → `"awsfl:7"` / `"awsfl:7:accept"`.

## [4] `aws_flowlog_sources`
| Column | Type | Constraints / meaning |
|---|---|---|
| id | integer | PK `GENERATED ALWAYS AS IDENTITY` |
| name | varchar(128) | NOT NULL, `CONSTRAINT aws_flowlog_sources_name_key UNIQUE` |
| enabled | boolean | NOT NULL DEFAULT false |
| destination | text | NOT NULL CHECK in flowlog_destination |
| connection_id | integer | NULL `REFERENCES aws_connections(id) ON DELETE RESTRICT` (null = the default connection); index |
| access | jsonb | NOT NULL DEFAULT `'{"mode": "direct", "role_arn": null, "external_id": null}'` — consumer access (data-model § [4] "Consumer access") |
| region | varchar(32) | NOT NULL — region of the bucket / log group (`endpoints.REGION_RE`) |
| bucket | varchar(63) | NULL (s3) — `^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$`, no `..`, not an IPv4 literal |
| bucket_owner | char(12) | NULL (s3) — `^\d{12}$`, sent as `x-amz-expected-bucket-owner` |
| prefix | varchar(512) | NOT NULL DEFAULT `''` (s3) — the part before `AWSLogs/`; characters `[A-Za-z0-9!_.*'()=/-]`, no leading `/`, no `..`, stored with a trailing `/` when not empty; must not end with `AWSLogs/` |
| layout | text | NOT NULL DEFAULT `'auto'` CHECK in flowlog_layout |
| hourly | boolean | NULL (null = auto-detect) |
| log_accounts | text[] | NOT NULL DEFAULT `'{}'` — each `^\d{12}$`, ≤ 1000 (empty = all found) |
| log_regions | text[] | NOT NULL DEFAULT `'{}'` — each a region, ≤ 50 (empty = all found) |
| flow_log_ids | text[] | NOT NULL DEFAULT `'{}'` — each `^fl-[0-9a-f]{8,17}$`, ≤ 1000 (empty = all) |
| log_group | varchar(512) | NULL (cwl) — name `^[.\-_/#A-Za-z0-9]{1,512}$` or ARN `^arn:aws:logs:<region>:\d{12}:log-group:<name>(:\*)?$` |
| stream_prefix | varchar(512) | NULL (cwl) — no `:` or `*` |
| fields | text[] | NULL — admin field list (≤ 64 names `^[a-z0-9-]{1,64}$` after `normalize_field_name`; `${…}` format strings are parsed on input) |
| kms_key_arn | varchar(2048) | NULL — used only to render the policy (`^arn:aws:kms:<region>:\d{12}:(key\|alias)/[\w/-]{1,256}$`) |
| lookback_h | integer | NOT NULL DEFAULT 6, `CHECK (lookback_h BETWEEN 1 AND 168)`; the API also requires `≤ flow_minute_retention_hours − 2` |
| max_records_per_poll | integer | NOT NULL DEFAULT 2000000, `CHECK BETWEEN 10000 AND 100000000` |
| cwl_overlap_s | integer | NOT NULL DEFAULT 1200, `CHECK BETWEEN 120 AND 21600` |
| cwl_safety_s | integer | NOT NULL DEFAULT 60, `CHECK BETWEEN 10 AND 600` |
| cwl_tail_s | integer | NOT NULL DEFAULT 300, `CHECK BETWEEN 10 AND 3600`, `CHECK (cwl_tail_s >= cwl_safety_s)` |
| cwl_slice_s | integer | NOT NULL DEFAULT 300, `CHECK BETWEEN 10 AND 3600` |
| detected | jsonb | NOT NULL DEFAULT `'{}'` — last Test / poll findings: `{"layout", "hourly", "accounts": [...], "regions": [...], "flow_logs": [{"id", "resource_id", "level": "vpc"\|"subnet"\|"eni", "log_format", "destination"}], "fields": [...], "field_source": "header"\|"describe"\|"admin"\|"default", "describe": "ok"\|"denied"\|"error", "at"}` (≤ 64 KiB) |
| cursor | jsonb | NOT NULL DEFAULT `'{}'` — s3: `{"partitions": {"<partition prefix>": {"full_pages": n, "listed_at"}}, "discovered_at"}`; cwl: `{"log_group", "stream_prefix", "c_prev": ms, "c_cur": ms \| null, "scan_from": ms \| null}`. Written only by the commit transaction |
| stats | jsonb | NOT NULL DEFAULT `'{}'` — counters and gauges of architecture § 15.2.11 (`{"since", "counters": {...}, "last_poll": {...}, "lag_s", "newest_object_at", "delay_p99_s", "delay_max_s", "last_ok", "last_error": {"code", "at"}}`) |
| health | text | NOT NULL DEFAULT `'disabled'` CHECK in flowlog_health |
| health_reasons | text[] | NOT NULL DEFAULT `'{}'` — `falling_behind`, `late_risk`, `parse_errors`, `skipdata`, `stale`, `failed_objects:<code>` (architecture § 15.2.11), `describe_denied`, `limit:<setting>`, or the error code |
| dirty_hours | timestamptz[] | NOT NULL DEFAULT `'{}'` — hours whose hourly flow objects must be recomputed (naturally bounded: minutes older than the minute retention are never written) |
| last_test | jsonb | NULL — `{ok, at, by, error_code}` |
| created_at, updated_at | timestamptz | NOT NULL DEFAULT now() |

Table CHECK `aws_flowlog_sources_destination_check`: `(destination = 's3' AND bucket IS NOT NULL AND bucket_owner
IS NOT NULL AND log_group IS NULL) OR (destination = 'cwl' AND log_group IS NOT NULL AND bucket IS NULL)`.
A plain table in both database modes. ≤ `aws_flowlogs_max_sources` rows (API `409 conflict` beyond).
`source_hash` (test binding; pure `sources.source_hash`): SHA-256 of the canonical JSON of the resolved connection
id, that connection's `connection_hash`, `access.mode`, `access.role_arn`, SHA-256 of `access.external_id`,
`destination`, `region`, `bucket`, `bucket_owner`, `prefix`, `log_group`, `stream_prefix`, `fields`. Changing any of
them on an `enabled` source (or enabling it) needs a valid `aws_flowlog_source` `test_id` while
`aws_flowlogs_require_test` is true. `external_id` is not a secret (stored in clear, as the connections' consumers),
never in audit rows or logs.

## [4] `aws_flowlog_objects` (the S3 register)
| Column | Type | Constraints |
|---|---|---|
| source_id | integer | NOT NULL `REFERENCES aws_flowlog_sources(id) ON DELETE CASCADE` |
| key | varchar(1024) | NOT NULL |
| etag | varchar(80) | NOT NULL |
| size | bigint | NOT NULL |
| key_time | timestamptz | NOT NULL — from the file name (LastModified when the name has none) |
| state | text | NOT NULL CHECK in flowlog_object_state |
| reason | text | NULL CHECK in flowlog_object_reason |
| records | integer | NOT NULL DEFAULT 0 |
| attempts | smallint | NOT NULL DEFAULT 0 |
| retry_at | timestamptz | NULL (`failed` with retries left) |
| processed_at | timestamptz | NOT NULL |

PK `(source_id, key)`; index `ix_aws_flowlog_objects_time (source_id, key_time)`; partial index
`ix_aws_flowlog_objects_failed (source_id, retry_at) WHERE state = 'failed'`. A plain table in both modes. Rows
are written only by the commit transaction (`done` together with the object's aggregates; `skipped` / `failed`
without aggregates) and deleted when `key_time < now − lookback_h − 48 h` (maintenance, batches of 10 000).

## [4] `aws_flowlog_cwl_tail`
`source_id integer NOT NULL REFERENCES aws_flowlog_sources(id) ON DELETE CASCADE`, `event_hash bigint NOT NULL`
(first 8 bytes of SHA-256 of the `eventId`, signed), `ingestion_ms bigint NOT NULL`; PK `(source_id, event_hash)`;
index `(source_id, ingestion_ms)`. Holds the ids accepted with ingestion time in the last `cwl_tail_s` before
`c_prev`; ≤ `aws_flowlogs_cwl_tail_max` rows per source. A plain table in both modes.

## [4] `aws_flow_interfaces`
| Column | Type | Constraints |
|---|---|---|
| cloud_key | varchar(128) | NOT NULL — the VPC's (or unresolved source's) key, shared by its accept / reject exporters |
| eni_id | varchar(32) | NOT NULL — `^eni-[0-9a-f]{8,17}$` |
| if_index | integer | NOT NULL `CHECK (if_index >= 1)` — allocated per `cloud_key` as `max + 1` under `SELECT … FOR UPDATE` of the accept exporter row; never reused |
| vpc_id | varchar(32) | NULL |
| subnet_id | varchar(32) | NULL |
| instance_id | varchar(32) | NULL |
| account_id | char(12) | NULL |
| region | varchar(32) | NULL |
| resolved_by | text | NULL CHECK in flowlog_resolved_by |
| first_seen, last_seen | timestamptz | NOT NULL |

PK `(cloud_key, eni_id)`; `UNIQUE (cloud_key, if_index)`; indexes `(subnet_id)`, `(eni_id)`, `(vpc_id)`.
`if_index 0` is never stored: it means "no ENI in the record" or "ENI cap reached". Rows unseen for
`flow_rollup_retention_days + 1` days are deleted.

## [4] `aws_flow_addresses`
`cloud_key varchar(128) NOT NULL`, `ip inet NOT NULL`, `eni_id varchar(32) NOT NULL`, `origin text NOT NULL CHECK in
flowlog_address_origin`, `last_seen timestamptz NOT NULL`; PK `(cloud_key, ip)` (a reused address points at the ENI
that used it last); index `(cloud_key, eni_id)`. ≤ `aws_flowlogs_max_addresses_per_eni` per ENI. Same retention as
`aws_flow_interfaces`.

## [4] Flow-log settings keys (`GET/PUT /api/settings`, admin; read at each poll, no restart)
Every limit is a setting; reaching it is counted per source and reported as architecture § 15.2.11 (WARNING log, one
`system` event per process per setting / value / source, banner).

| Key | Type | Default | Range | Reason |
|---|---|---|---|---|
| `feature_aws_flow_logs_enabled` | bool | false | | feature toggle |
| `aws_flowlogs_require_test` | bool | true | | protection: an enabled source must pass a Test of its current values |
| `aws_flowlogs_poll_s` | int | 300 | 60–3600 | AWS delivers S3 objects every 1–10 min; polling faster costs LIST requests and (CWL) re-reads |
| `aws_flowlogs_max_sources` | int | 100 | 1–10 000 | bounds the poll tasks of one server |
| `aws_flowlogs_max_records_s` | int | 20 000 | 1 000–1 000 000 | CPU share of parsing; separate from the UDP collector's budget so flow logs never starve NetFlow |
| `aws_flowlogs_max_concurrent_reads` | int | 4 | 1–64 | memory and bandwidth of objects in flight |
| `aws_flowlogs_max_object_mb` | int | 256 | 1–10 240 | AWS writes objects of at most 75 MB; a larger one is not a flow-log file |
| `aws_flowlogs_max_decompressed_mb` | int | 4096 | 64–102 400 | decompression-bomb guard per object |
| `aws_flowlogs_batch_records` | int | 500 000 | 10 000–10 000 000 | memory of one in-flight batch and the size of one transaction |
| `aws_flowlogs_batch_objects` | int | 16 | 1–1000 | same, for many small objects |
| `aws_flowlogs_max_list_pages` | int | 50 | 1–100 000 | LIST requests per source and poll |
| `aws_flowlogs_full_list_pages` | int | 5 | 1–1000 | above this a partition is listed per flow-log id |
| `aws_flowlogs_max_partitions` | int | 500 | 1–100 000 | prefixes listed per source and poll (accounts × regions × days / hours) |
| `aws_flowlogs_discovery_min` | int | 60 | 5–1440 | how often accounts / regions under `AWSLogs/` are re-discovered and partitions fully re-listed |
| `aws_flowlogs_max_page_mb` | int | 16 | 1–256 | size of one AWS response page held in memory |
| `aws_flowlogs_cwl_max_pages` | int | 200 | 1–100 000 | FilterLogEvents pages per slice before the slice is split |
| `aws_flowlogs_cwl_tail_max` | int | 1 000 000 | 10 000–100 000 000 | rows of the CWL dedup tail per source |
| `aws_flowlogs_max_keys_per_batch` | int | 300 000 | 10 000–10 000 000 | aggregation keys per batch (memory); past it phase-3 "other" rows |
| `aws_flowlogs_max_vpcs` | int | 500 | 1–100 000 | cloud exporter pairs |
| `aws_flowlogs_max_enis_per_vpc` | int | 5000 | 10–1 000 000 | interface rows per VPC (per-minute interface rows grow with it) |
| `aws_flowlogs_max_addresses_per_eni` | int | 16 | 1–1000 | learned / looked-up addresses kept per ENI |
| `aws_flowlogs_retry_failed` | int | 3 | 0–100 | read attempts of a failed object |
| `aws_flowlogs_lookup_timeout_ms` | int | 300 | 50–10 000 | a name lookup never delays a view or ingest by more |
| `aws_flowlogs_group_prefix_v4` | int | 16 | 8–32 | flow-only CIDR grouping of unnamed private IPv4 addresses |
| `aws_flowlogs_group_prefix_v6` | int | 48 | 16–128 | the same for IPv6 unique-local addresses |
| `aws_flowlogs_cidr_blocks` | object[] | [] | ≤ 1000 `{name (1–64), cidr}` | named blocks for flow-only grouping (longest prefix wins; duplicate CIDR → 422) |

Per-source limits (`lookback_h`, `max_records_per_poll`, `cwl_*`) are columns of `aws_flowlog_sources`. The phase-3
keys `flow_top_*`, `flow_app_overrides` and the `flow_*_retention_*` keys apply to cloud exporters too.

## [4] Flow-log pure vectors
**Parsing** (`parse.parse_line`, default v2 fields):
- `2 123456789010 eni-1235b8ca123456789 172.31.16.139 172.31.16.21 20641 22 6 20 4249 1418530010 1418530070 ACCEPT OK`
  → account `123456789010`, ENI `eni-1235b8ca123456789`, 172.31.16.139:20641 → 172.31.16.21:22, tcp, 20 packets,
  4249 bytes, start 1418530010, end 1418530070, action accept.
- `2 123456789010 eni-1235b8ca123456789 172.31.9.69 172.31.9.12 49761 3389 6 20 4249 1418530010 1418530070 REJECT OK`
  → action reject.
- `2 123456789010 eni-1235b8ca123456789 - - - - - - - 1431280876 1431280934 - NODATA` → `nodata` (skipped).
- `2 123456789010 eni-11111111aaaaaaaaa - - - - - - - 1431280876 1431280934 - SKIPDATA` → `skipdata`.
- 13 fields against the 14-field header → `parse_errors`; `start` 1418530070 > `end` 1418530010 → `parse_errors`;
  bytes `-5` → `parse_errors`.
- Header `version vpc-id subnet-id instance-id interface-id account-id type srcaddr dstaddr srcport dstport pkt-srcaddr
  pkt-dstaddr protocol bytes packets start end action tcp-flags log-status flow-direction traffic-path` and line
  `5 vpc-0a1b2c3d4e5f67890 subnet-0123456789abcdef0 i-0123456789abcdef0 eni-0aaaaaaaaaaaaaaaa 123456789010 IPv4
  10.0.1.10 10.0.2.20 51000 443 10.0.1.10 10.0.2.20 6 1500 3 1700000000 1700000060 ACCEPT 2 OK egress 1` → VPC and
  subnet from the record, direction egress; `traffic-path` parsed and ignored.
- `parse_log_format("${version} ${vpc-id} ${interface-id}")` → `["version", "vpc-id", "interface-id"]`;
  `normalize_field_name("pkt_srcaddr")` → `"pkt-srcaddr"`; a format without `bytes` → `format_unusable`.

**Minute spreading** (`normalize.spread_minutes`): start 1418530010, end 1418530070, 4249 bytes, 20 packets →
minute 1418529960: 708 bytes, 3 packets, 1 flow; minute 1418530020: 3541 bytes, 17 packets, 0 flows. start = end =
1418530010 → minute 1418529960 with everything. A 3-minute record splits by seconds with `floor` and the remainder
in the last minute.

**Direction, twins, interfaces** (VPC `vpc-1`, ENI A = `eni-0aaaaaaaaaaaaaaaa` (if 1, address 10.0.1.10), ENI B =
`eni-0bbbbbbbbbbbbbbbb` (if 2, address 10.0.2.20), default v2 records without `flow-direction`):
- r1 at A: 10.0.1.10:51000 → 10.0.2.20:443 tcp ACCEPT 1000 bytes → egress, counted: accept exporter, in_if 1,
  out_if 2.
- r2 at B: the same flow, ACCEPT 1000 bytes → ingress, `srcaddr` is A's → `twin_skipped`.
- r3 at B: 198.51.100.7:40000 → 10.0.2.20:22 tcp REJECT 60 bytes → ingress, counted: reject exporter, in_if 0,
  out_if 2.
- r4 at B: 10.0.1.10:52000 → 10.0.2.20:5432 tcp REJECT 120 bytes → ingress REJECT (never a twin): reject exporter,
  in_if 1, out_if 2.
- Result: accept exporter `flow_if_1m` (1, in) 1000, (2, out) 1000; `flow_app_1m` (6, 443) 1000. Reject exporter
  `flow_if_1m` (1, in) 120, (2, out) 180; `flow_app_1m` (6, 22) 60, (6, 5432) 120.
- A record at A with neither address A's → `direction_unknown`, counted as egress (in_if 1, out_if 0).

**Address learning** (`normalize.learn_addresses`, min 10 records, 90 %): ENI A with 10 records each having
10.0.1.10 as `srcaddr` or `dstaddr` and 10 different peers → `{10.0.1.10}`; with 9 records → `{}`; with 10 records
of which 8 carry 10.0.1.10 → `{}`.

**VPC resolution** (`normalize.resolve_vpc`): record `vpc-id` = `vpc-1` → `vpc-1` (`record`); no `vpc-id`, key's
flow log `fl-0123456789abcdef0` has resource `vpc-2` → `vpc-2` (`flow_log`); flow log on `subnet-…`, interface row
with `vpc_id = vpc-3` → `vpc-3` (`lookup`); none → unresolved (`awsfl:<source>`).

**S3 layout** (`layout.parse_key`, `layout.partition_prefixes`):
- `central/AWSLogs/123456789010/vpcflowlogs/eu-west-1/2026/12/09/123456789010_vpcflowlogs_eu-west-1_fl-0123456789abcdef0_20261209T0255Z_ab12cd34.log.gz`
  → account `123456789010`, region `eu-west-1`, flow log `fl-0123456789abcdef0`, key time 2026-12-09T02:55Z,
  plain, daily.
- `central/AWSLogs/aws-account-id=123456789010/aws-service=vpcflowlogs/aws-region=eu-west-1/year=2026/month=12/day=09/hour=02/123456789010_vpcflowlogs_eu-west-1_fl-0123456789abcdef0_20261209T0255Z_ab12cd34.log.gz`
  → Hive, hourly.
- `…_20261209T0255Z_ab12cd34.log.parquet` → `unsupported_format`; `central/AWSLogs/123456789010/other.txt` →
  `foreign_keys`.
- now 2026-12-09T03:00Z, lookback 6 h, plain daily, account `123456789010`, region `eu-west-1`, prefix `central/` →
  `central/AWSLogs/123456789010/vpcflowlogs/eu-west-1/2026/12/08/`, `…/2026/12/09/`; hourly → the 7 hour prefixes
  `…/2026/12/08/21/` … `…/2026/12/09/03/`.
- Synthetic StartAfter for `fl-0123456789abcdef0` with newest registered key time 02:55 →
  `<partition>123456789010_vpcflowlogs_eu-west-1_fl-0123456789abcdef0_20261209T0240Z`.

**CloudWatch Logs cursor** (`cursor.*`; seconds instead of ms for readability; overlap 1200, safety 60, tail 300):
`c_prev = 10000`, tail = {c (ingestion 9980)}. Poll at now 10300 → `c_cur = 10240`, scan event time [8800, 10240],
accept ingestion in (9700, 10240]:
- a (event 9990, ingestion 10100) → accepted; b (event 9000, ingestion 10200) → accepted, `late_recovered` (event
  time < `c_prev`); c (event 9950, ingestion 9980) → in the tail, not accepted; d (event 9600, ingestion 9650) → not
  accepted (accepted by an earlier poll); e (event 10230, ingestion 10250) → not accepted (after `c_cur`).
- After the poll: `c_prev = 10240`; tail = ids with ingestion > 9940 = {c, a, b}.
- Next poll at 10600 → `c_cur = 10540`, accept ingestion in (9940, 10540]: e accepted; c, a, b in the tail.
- Restart after the slice [8800, 9100) committed: the poll resumes at `scan_from = 9100` with `c_prev = 10000`,
  `c_cur = 10240`; b (event 9000) is not read again.

**Expected IAM policy** (`policies.render`, S3, bucket `example-flow-logs`, prefix `central/`): the `s3:ListBucket`
statement on `arn:aws:s3:::example-flow-logs` with `"s3:prefix": ["central/AWSLogs/*"]` and `s3:GetObject` on
`arn:aws:s3:::example-flow-logs/central/AWSLogs/*`; empty prefix → `AWSLogs/*`. CWL, region `eu-west-1`, account
`123456789010`, group `/aws/vpc/flowlogs` → `arn:aws:logs:eu-west-1:123456789010:log-group:/aws/vpc/flowlogs:*`.

## [1.10.0] Migration `0045_aws_flow_logs` (provisional number)
- File `backend/netmon/migrations/versions/0045_aws_flow_logs.py`, `revision = "0045"`, `down_revision = "0044"`
  (the infrastructure line's `0044_aws_inventory`, landed first). Nothing in the code depends on the number — tests
  find it by `PLACEHOLDER = "P4-FL"`.
- **Upgrade** (plain SQL, idempotent: `IF NOT EXISTS`, `DROP CONSTRAINT IF EXISTS`, constraint checks through
  `pg_constraint`): create `aws_flowlog_sources`, `aws_flowlog_objects`, `aws_flowlog_cwl_tail`,
  `aws_flow_interfaces`, `aws_flow_addresses` with their indexes; alter `flow_exporters` (columns, constraints and
  indexes of § `flow_exporters` changes; existing rows get `kind = 'device'` from the default — a catalog-only
  change; the address uniqueness moves from the constraint to the partial unique index in the same transaction);
  re-create `flow_exporters_protocols_check`. No settings rows are written (defaults come from code); the feature is
  OFF. Every new table is a **plain table in both modes** (TimescaleDB and `NETMON_DISABLE_TIMESCALE=1`): none is
  time-series. The phase-3 hypertables / continuous aggregates are not touched (no new column on them).
- **Downgrade:** refused while `aws_flowlog_sources` has rows or cloud exporters (`kind <> 'device'`) exist, unless
  `NETMON_FORCE_DOWNGRADE=1` (the 0043 pattern): message *"0045 downgrade refused: N VPC flow-log sources and M cloud
  exporters with their flow data exist. Delete the sources in Settings → AWS (the data expires with the flow
  retention), or set NETMON_FORCE_DOWNGRADE=1 to delete the cloud flow data."*. With the override (or nothing to
  keep): delete the `flow_*_1m` rows and the fallback hourly rows of cloud exporters (continuous-aggregate rows are
  left to their retention: they reference exporter ids that no longer exist and no query reaches them), delete cloud
  exporters, drop the new columns / constraints / indexes, restore `address NOT NULL` and
  `flow_exporters_address_key UNIQUE`, restore the protocols check, drop the five tables. Settings rows
  `aws_flowlogs_*` / `feature_aws_flow_logs_enabled` stay (harmless, as earlier phases).
- **Lineage** (`netmon.db.migrate.LINEAGE_MARKERS`): `("aws_flow_logs", "aws_flowlog_sources", None)` — a database
  stamped by another numbering is refused unchanged.
- Upgrade 1.10.0-part-1 → part 2 with phase-3 flow data: device exporters, their rows and the flows views are
  unchanged (tested in both modes: `test_flowlogs_migration.py`, `test_3_flows.py`).

# **[1.10.0]** New-version check (owner item 8)
<a id="update-check"></a>

## [update-check] Settings keys (`GET/PUT /api/settings`, admin; applied at once, no restart)

| Key | Default | Range | Reason |
|---|---|---|---|
| `update_check_enabled` | `false` | — | OFF by default: while it is off the server makes no request of any kind to learn about new versions (no name lookup, nothing scheduled) |
| `update_check_interval_h` | `24` | 24–720 | hours between two checks; at least 24 (once a day) is polite to the release server and enough for releases that come weeks apart; at most 30 days so a security release is not missed for long |
| `update_check_url` | `https://api.github.com/repos/shacharyekutiel/networkmonitor/releases/latest` | https only, ≤ 512, no user name / password / fragment | where the latest release is read: the project's public release (the same GitHub release the native installers download from, `.github/workflows/release.yml`), or an internal mirror that serves the same JSON document for a network without Internet access |
| `update_check_notes_max_chars` | `4000` | 500–100 000 | **[1.10.0]** (was a constant) characters of the release notes kept for the banner; longer notes are cut and marked (`notes_truncated`), the full notes are one click away on the release page |
| `update_check_timeout_s` | `20` | 5–300 | **[1.10.0]** (was a constant) longest one check may take, the answer included; a server behind a slow proxy needs longer |
| `update_check_connect_timeout_s` | `10` | 1–120 | **[1.10.0]** (was a constant) longest wait to open the connection to the release server; a server behind a slow proxy needs longer |

Source of truth: `backend/netmon/services/update_check.py` (`SETTINGS_DEFAULTS`, `REASONS`,
`UpdateCheckSettingsMixin`, `LIMITS`). The rows are written by `ensure_defaults` like every other key.

## [update-check] Stored state (settings row `update_check_state`, not a setting)

A JSON object in the `settings` table under the key `update_check_state`, written only by the checker (never by
`PUT /api/settings`, never returned by `GET /api/settings`, not created while the check is OFF):
`last_check_at` (ISO time of the last **attempt**, written before the request goes out), `in_progress` (true while an
attempt runs), `last_success_at`, `cause`, `http_status`, `detail`, `latest` (the parsed release: `version`, `tag`,
`name`, `url`, `published_at`, `notes`, `notes_truncated`, `security`, `prerelease`). The next check is due at
`last_check_at + update_check_interval_h`, also across restarts. No migration: the `settings` table is a key/value
store.

## [update-check] Account preference `update.dismissed`
`users.preferences["update.dismissed"]`: the release version (`1.11.0`) whose banner this admin dismissed
(`backend/netmon/services/preferences.py`, a one-key family).

# **[1.10.0 search]** VPC Flow Logs: record store, search, requests vs replies
<a id="aws-flow-search-1-10"></a>

Design: [architecture § 15.2.21–15.2.33](architecture.md#aws-flow-search-1-10). API:
[api.md § 1.10.0 search](api.md#aws-flow-search-1-10). Owner scope: "Flow Logs search in 1.10.0" (rev 8). Everything
here is behind `aws_flow_logs` (OFF by default) **and** the per-source `raw_store` (OFF by default).

## [search] `aws_flowlog_sources` changes
| Column | Change |
|---|---|
| `raw_store` | **new** `boolean NOT NULL DEFAULT false` — keep this source's records in `aws_flow_records` for search. Not part of `source_hash` (no Test needed to toggle it); audited `aws_flowlog_source.raw_store_on` / `.raw_store_off` |
| `stats` | gains the object `raw` (written only by the commit transaction under the row lock): `{"day": "2026-12-10" (UTC), "stored_today", "dropped_today", "stored_total", "dropped_total", "too_old_total", "errors_total", "first_stored_at", "last_stored_at", "last_error_at", "days": {"2026-12-08": n, …}}` — `days` = rows stored per UTC day of the write, kept for the days inside `aws_flowlogs_raw_retention_hours` + 1 day; a new UTC day resets `stored_today` / `dropped_today` (the API shows 0 for them once `day` is not today); `last_error_at` = the last failed raw write (`raw_store_error` while it is within the last hour). The key is absent until a batch of a source with `raw_store` ON commits |
| `health_reasons` | new values `limit:aws_flowlogs_raw_max_records_day` (while `dropped_today > 0`), `raw_store_error` (a raw write failed in the last hour) |

## [search] `aws_flow_records`
One row per VPC flow-log record of a source with `raw_store` ON (both directions; also `NODATA` / `SKIPDATA` lines).
No primary key (append-only; see architecture § 15.2.22). Sequence `aws_flow_records_id_seq` (`AS bigint`).

| Column | Type | Constraints / meaning |
|---|---|---|
| id | bigint | NOT NULL DEFAULT `nextval('aws_flow_records_id_seq')` — the keyset tie-breaker (sent to clients as a string) |
| start_ts | timestamptz | NOT NULL — the record's `start` (partition / hypertable column) |
| end_ts | timestamptz | NOT NULL — the record's `end` (`start` when absent) |
| source_id | integer | NOT NULL — `aws_flowlog_sources.id` (no FK: a deleted source's records age out with the retention; answers show "(deleted source)") |
| exporter_id | integer | NOT NULL — the cloud exporter (`flow_exporters`, `kind <> 'device'`) of the record's VPC × action, as the aggregates use; `NODATA` / `SKIPDATA` rows: that VPC's accept exporter when it exists (this or an earlier batch; never created for a status row), else the source's unresolved accept exporter |
| if_index | integer | NOT NULL DEFAULT 0 — the capturing ENI in `aws_flow_interfaces (cloud_key of exporter_id, if_index)`; 0 = no `interface-id` / ENI cap |
| src_ip, dst_ip | inet | NULL only for `log_status <> 0` |
| src_port, dst_port | integer | NOT NULL DEFAULT 0, `CHECK (… BETWEEN 0 AND 65535)` |
| protocol | smallint | NOT NULL DEFAULT 0, `CHECK (protocol BETWEEN 0 AND 255)` |
| packets, bytes | bigint | NOT NULL DEFAULT 0 |
| action | smallint | NOT NULL — 0 none (`-`, status rows), 1 ACCEPT, 2 REJECT |
| direction | smallint | NOT NULL — 0 unknown, 1 in (ingress at the ENI), 2 out (egress); derived (architecture § 15.2.23) |
| counted | boolean | NOT NULL — the summaries counted this record (false: `twin_skipped`, `too_old`, status rows) |
| log_status | smallint | NOT NULL DEFAULT 0 — 0 OK (or absent), 1 NODATA, 2 SKIPDATA; `CHECK ((log_status = 0) = (src_ip IS NOT NULL AND dst_ip IS NOT NULL))` |
| tcp_flags | smallint | NULL — `tcp-flags` (0–255) when the format has it |
| flow_direction | smallint | NULL — `flow-direction`: 1 ingress, 2 egress |
| pkt_src_ip, pkt_dst_ip | inet | NULL — `pkt-srcaddr` / `pkt-dstaddr` when the format has them |

Indexes (created by the migration on the plain table; the plain-PostgreSQL bootstrap re-creates them on the
partitioned parent, so every partition has them; on a hypertable they are per chunk and replaced by the compressed
form after compression):
`ix_aws_flow_records_time (start_ts DESC, id DESC)`, `ix_aws_flow_records_eni (exporter_id, if_index, start_ts)`,
`ix_aws_flow_records_src_ip (src_ip, start_ts)`, `ix_aws_flow_records_dst_ip (dst_ip, start_ts)`,
`ix_aws_flow_records_src_port (src_port, start_ts)`, `ix_aws_flow_records_dst_port (dst_port, start_ts)`.

**Modes** (architecture § 15.2.22): `hypertable` (TimescaleDB: `create_hypertable('aws_flow_records', 'start_ts',
chunk_time_interval => INTERVAL '<aws_flowlogs_raw_chunk_minutes> minutes', create_default_indexes => FALSE)`;
`ALTER TABLE aws_flow_records SET (timescaledb.compress, timescaledb.compress_segmentby = 'exporter_id, if_index',
timescaledb.compress_orderby = 'start_ts DESC, id DESC')`; `add_compression_policy(…, INTERVAL '<compress_after>
hours')` (or `add_columnstore_policy` where only that name exists); `add_retention_policy(…, INTERVAL '<retention>
hours')`; each re-applied with `remove_…_policy(if_exists => TRUE)` first), `partitioned` (plain PostgreSQL:
`PARTITION BY RANGE (start_ts)`, children `aws_flow_records_pYYYYMMDD` `FOR VALUES FROM ('YYYY-MM-DD 00:00:00+00') TO
('YYYY-MM-DD+1 00:00:00+00')`, created ahead / on demand, dropped when the upper bound < `now − retention`),
`table` (a non-empty plain table that was never converted: batched DELETE). Conversion happens only while the table
is empty.

**Row size** (plain PostgreSQL, IPv4, no optional field present): tuple header 24 B + null bitmap → 32 B; data:
id 8, start 8, end 8, source 4, exporter 4, if_index 4, two inet 2 × 8, two ports 2 × 4, protocol / action /
direction / log_status 4 × 2, counted 1, packets 8, bytes 8, alignment ≈ 5 → ≈ 100 B; item pointer 4 B → **≈ 136 B
heap**. Each B-tree entry ≈ 28 B + line pointer, ≈ 31–36 B with page fill → six indexes **≈ 190–220 B**. Total
**≈ 340 B per record** (the estimate constant `ROW_BYTES_PLAIN = 340`; optional fields add ≈ 4 B (`tcp_flags`,
`flow_direction`) and ≈ 16 B heap + 0 index (packet addresses); IPv6 adds ≈ 24 B heap + ≈ 32 B index per row).
TimescaleDB compressed: **≈ 25 B per record** (`ROW_BYTES_COMPRESSED`, typical 8–15× on flow data). These constants
only feed estimates; the card shows measured numbers once rows exist.

## [search] Settings keys (`GET/PUT /api/settings`, admin; read per request / per batch, no restart)
| Key | Type | Default | Range | Reason |
|---|---|---|---|---|
| `aws_flowlogs_raw_retention_hours` | int | 72 | 1–87 600 | records are kept this long for search; space grows linearly (≈ 0.34 GB per 1M records/day per day kept, plain PostgreSQL); the summaries keep their own retention. Raising it keeps only what is not deleted yet |
| `aws_flowlogs_raw_max_records_day` | int | 0 | 0–10 000 000 000 | per source and UTC day; 0 = unlimited. A busy VPC writes 10–100M records a day; the budget caps the space one source can take; over it the records are counted, not stored (summaries complete) |
| `aws_flowlogs_raw_compress_after_hours` | int | 6 | 1–87 600 | TimescaleDB only: chunks older than this are compressed (8–15× smaller; searches on them decompress); newer chunks stay fast to write (late records still arrive within the lookback) |
| `aws_flowlogs_raw_chunk_minutes` | int | 60 | 15–1440 | TimescaleDB chunk length: the unit of retention and compression; applies to new chunks |
| `aws_flowlogs_raw_partitions_ahead_days` | int | 2 | 1–365 | plain PostgreSQL: day partitions created ahead so the ingest path never waits for DDL |
| `aws_flowlogs_search_timeout_ms` | int | 15 000 | 100–3 600 000 | longest one records query may run (a broad filter over a long range on a busy store); past it the query is cancelled and the page says how to narrow it |
| `aws_flowlogs_search_concurrency` | int | 4 | 1–256 | records queries running at once on this server (database CPU / IO share for the rest of NetworkMonitor) |
| `aws_flowlogs_search_page_max` | int | 1000 | 10–1 000 000 | rows of one records page (browser memory and response size) |
| `aws_flowlogs_filter_max_chars` | int | 2000 | 100–1 000 000 | length of one filter expression (it travels in URLs; parser time) |
| `aws_flowlogs_filter_max_terms` | int | 64 | 1–100 000 | comparisons in one expression (SQL size and planning time) |
| `aws_flowlogs_filter_max_depth` | int | 16 | 1–1000 | nesting of parentheses / NOT (parser recursion) |
| `aws_flowlogs_filter_max_in_values` | int | 256 | 1–1 000 000 | values in one `IN (…)` |
| `aws_flowlogs_filter_max_expansion` | int | 5000 | 10–10 000 000 | ENIs / ids one name or subnet may expand to (SQL size) |
| `aws_flowlogs_suggest_window_min` | int | 60 | 1–10 080 | addresses / ports suggested from the records of this recent window (a scan of that window per keystroke) |
| `aws_flowlogs_suggest_timeout_ms` | int | 2000 | 100–60 000 | autocomplete must stay interactive |
| `aws_flowlogs_rr_red_ratio_pct` | int | 80 | 1–100 | a bucket is red when answered request packets are below this share; healthy request / reply traffic is ≈ 100 %, timing noise between the two directions' windows a few % |
| `aws_flowlogs_rr_min_requests` | int | 10 | 1–1 000 000 | request packets a bucket needs before it can be red (a lone packet is not a failure) |
| `aws_flowlogs_rr_max_points` | int | 1500 | 60–100 000 | buckets of one requests-vs-replies chart (the bucket grows with the range) |
| `aws_flowlogs_export_direct_max_rows` | int | 100 000 | 1000–100 000 000 | rows of a direct CSV download (built while the browser waits); more: the background export |
| `aws_flowlogs_export_max_rows` | int | 10 000 000 | 1000–10 000 000 000 | rows of one background CSV (disk; the [ops] space limits also apply) |
| `aws_flowlogs_test_estimate_pages` | int | 5 | 1–10 000 | CloudWatch Logs pages the Test reads for the volume estimate (FilterLogEvents requests) |
| `aws_flowlogs_filter_errors_max` | int | 20 | 1–1000 | **[1.10.0]** (was a constant) errors one invalid filter reports at once; when there are more, the `filter_invalid` error object carries `details_total` (never a silent cut) |
| `aws_flowlogs_filter_candidates_max` | int | 10 | 1–1000 | **[1.10.0]** (was a constant) candidates listed for an ambiguous name (`FilterError.candidates`); when there are more, `candidates_total` says how many |
| `aws_flowlogs_lookup_max` | int | 100 | 1–10 000 | **[1.10.0]** (was the query bound 100) the highest `limit` of `GET /api/flows/cloud/suggest` and `GET /api/flows/device/suggest`; above it `422` naming the key |

## [search] Preference `flows_saved_filters`
`users.preferences.flows_saved_filters` (whitelisted in `netmon.services.preferences`): a list of ≤ 25 objects
`{"name": 1–64 characters, unique case-insensitively, "expr": 1–1000 characters}`; the whole preferences object keeps
its 32 KiB bound. **[1.10.0 search, on-prem]** an optional `"scope": "device" | "cloud"` (absent =
`cloud`) marks which scope's language the expression is in; names are unique within a scope (§ 1.10.0 search, on-prem). The URL, not a preference, carries the current filter (architecture § 15.2.27).

## [search] Operation kind, audit
- Operation kind `export.flow_records_csv` ([ops] registry; any role; feature `aws_flow_logs`; slot `exports`;
  params whitelist `filter`, `since`, `until`, `action`, `symmetric`; unit rows; counters `rows`, `truncated`; cancel
  between pages; no "Run again"; no own screen, like `export.audit_csv`, so the finish toast with
  Download also shows on `/flows`). File name `flow-records-<since>-<until>.csv` (UTC,
  `YYYYMMDDTHHMMZ`).
- Audit actions `aws_flowlog_source.raw_store_on`, `aws_flowlog_source.raw_store_off` (source id, name);
  `flow_records.export` (filter text, since, until, action, symmetric, rows, `direct` | `background`). Never record
  content.

## [search] Pure vectors
**Grammar / AST** (`filterlang.parse`; AST as S-expressions, `and` / `or` n-ary and flattened (a parenthesised group
stays one child), values typed):
- `instance = web-1` → `(= instance "web-1")`.
- `dst_ip = 10.0.3.15 AND dst_port = 5432` → `(and (= dst_ip 10.0.3.15) (= dst_port 5432))`.
- `subnet = web-a AND action = REJECT` → `(and (= subnet "web-a") (= action reject))`; `coarse = {subnet_id:
  <web-a's id>, action: "reject"}` → summaries.
- `src_ip = 192.168.0.0/16 AND direction = in` → `(and (= src_ip 192.168.0.0/16) (= direction in))`; coarse null.
- `dst_port IN (22, 3389) AND NOT src_ip = 10.0.0.0/8` → `(and (in dst_port 22 3389) (not (= src_ip 10.0.0.0/8)))`.
- `port = 3343` → `(= port 3343)`; `rr = {eligible: true, kind: "port", port: 3343, protocol: null}`.
- `instance = app-2 AND protocol = udp AND NOT port = 53` → `(and (= instance "app-2") (= protocol 17) (not (= port
  53)))`.
- Precedence: `port = 22 OR port = 3389 AND action = REJECT` → `(or (= port 22) (and (= port 3389) (= action
  reject)))`; `NOT port = 53 OR port = 54` → `(or (not (= port 53)) (= port 54))`.
- Sugar: `port != 53` → `(not (= port 53))`; `port NOT IN (53, 123)` → `(not (in port 53 123))`; `port = 1024-65535`
  → `(= port [1024, 65535])`; `instance = "and"` → name `and`; `tcp_flags = syn-ack` → contains mask 18;
  `tcp_flags = 18` → exact 18; `srcAddr = 10.0.0.1` → `(= src_ip 10.0.0.1)` (alias).
- Empty string or only spaces → no filter. `direction = in` → `(= direction in)` (`in` is a value in a value
  position).
- Audit `flow_records.export` details (as `[old, new]` pairs): `filter` (whole; **[1.10.0]** no longer cut at
  1000 characters: it is already bounded by `aws_flowlogs_filter_max_chars`), `since`, `until`,
  `action`, `symmetric`, `rows`, `mode` (`direct` | `background`), `truncated`.

**Errors** (`start`, `end` in code points):
- `dst_port = abc` → `bad_value` 11–14 ("port: 0–65535 or a range a-b").
- `src_ip = 10.0.0.300` → `bad_value` 9–19.
- `port = 70000-80` → `bad_value` 7–15.
- `instance = web-1 AND` → `syntax` 20–20, `expected ["(", "NOT", "<field>"]`.
- `port = 3343 AND (ip = 10.20.0.5` → `syntax` 31–31, `expected ["AND", "OR", ")"]`.
- `port = 22 port = 23` → `syntax` 10–14, `expected ["AND", "OR"]` (no implicit AND).
- `protocl = udp` → `unknown_field` 0–7, `suggestion "protocol"`.
- `instance = "a😀b" AND prt = 1` → `unknown_field` 21–24 (UTF-16 22–25), `suggestion "port"`.
- `port = 1 ! port = 2` → `syntax` 9–10.
- `instance = web-1` with two instances named `web-1` → `ambiguous_name` 11–16 with both candidates; with none →
  `unknown_name` 11–16; with the inventory unavailable → `unknown_name` with `hint: "inventory"`.
- 2001 characters (default limit) → `too_long` 2000–2001; 65 comparisons → `too_many_terms` at the 65th; 17 nested
  parentheses → `too_deep` at the 17th `(`.

**Compile** (`filtersql.compile(resolved_ast, alias="r")` → SQL fragment + params; parameter names `p1…` in order):
- `dst_ip = 10.0.3.15 AND dst_port = 5432` → `(r.dst_ip = CAST(:p1 AS inet) AND r.dst_port = :p2)`,
  `{p1: "10.0.3.15", p2: 5432}`; mirror → `(r.src_ip = CAST(:p1 AS inet) AND r.src_port = :p2)`.
- `ip = 10.0.0.0/8` → `(r.src_ip <<= CAST(:p1 AS cidr) OR r.dst_ip <<= CAST(:p1 AS cidr))`.
- `port = 1024-65535` → `((r.src_port BETWEEN :p1 AND :p2) OR (r.dst_port BETWEEN :p1 AND :p2))`.
- `tcp_flags = syn` → `((r.tcp_flags & :p1) = :p1)`, `{p1: 2}`; `action = REJECT` → `(r.action = :p1)`, `{p1: 2}`.
- `vpc = vpc-0a1b2c3d4e5f67890` (exporters 11, 12) → `(r.exporter_id = ANY(:p1))`, `{p1: [11, 12]}`.
- `eni = eni-0aaaaaaaaaaaaaaaa` (cloud key with exporters 11, 12, if_index 1) → `((r.exporter_id = ANY(:p1) AND
  r.if_index = ANY(:p2)))`, `{p1: [11, 12], p2: [1]}`.
- `NOT src_ip = 10.0.0.0/8` → `(NOT (r.src_ip <<= CAST(:p1 AS cidr)))`.

**Budget** (`rawrows.split_budget(n, stored_today, budget)`): (10, 95, 100) → store 5, drop 5; (10, 0, 0) → store 10;
(10, 100, 100) → store 0, drop 10; a batch on a new UTC day starts from `stored_today = 0`.

**Direction / counted** (the § "Flow-log pure vectors" records r1–r4, store ON): r1 → direction 2, counted; r2 →
direction 1, **counted false** (twin), stored; r3 → direction 1, counted, action 2; r4 → direction 1, counted, action 2;
the NODATA line at A → `log_status 1`, `action 0`, `counted false`, addresses NULL.

**Requests vs replies** (`rr.points`, bucket 60 s, threshold 80 %, min 10):
- One K: req 60, rep 37 → answered 37, ratio 0.617, `red`. req 60, rep 60 → `ok`. req 5, rep 0 → `idle`.
- Two K in one bucket: K1 60 / 60, K2 60 / 0 → req 120, rep 60, answered 60, ratio 0.5, `red`. K1 60 / 120, K2 60 / 0
  → req 120, rep 120, answered 60, ratio 0.5, `red` (plain sums would show 100 %: one conversation's surplus never
  hides another's deficit).
- Fifteen consecutive buckets of req 60 with rep `[37]*10 + [38]*5` → one span: req 900, rep 560, answered 560,
  "62%".
- A NODATA record of the scope's ENI overlapping a bucket → `missing: "nodata"`, never red; a bucket ending after
  `now − lag − window` → `pending`.
- Orientation auto: local 10.0.2.40:3343, remote 10.20.0.5:3343 → inbound requests; local 10.0.1.10:51000, remote
  10.0.3.15:5432 → outbound requests (lower port remote).
- SYN: request records with flags 2, 2, 3 and reply records with 18 in the same K and bucket → `syn 3`, `syn_ack 1`,
  `syn_unanswered 2`.

**Estimate** (`rawstore.estimate`): S3 object 2 000 000 B, 1 048 576 compressed bytes read → 25 000 records;
12 objects in the last hour → records/object 47 683, `records_per_day 13 732 704`; default format, IPv4, 72 h:
`plain 14 007 358 080` B (up to 18 676 477 440 before a day partition drops), `timescale 2 111 403 240` B
(66 h × 25 B + 6 h × 340 B). 1M/day → plain 1 020 000 000 B, timescale 153 750 000 B.

## [search] Migration `0048_aws_flow_records` (chain confirmed at landing)
- File `backend/netmon/migrations/versions/0048_aws_flow_records.py`, `revision = "0048"`, `down_revision = "0047"`
  (the infrastructure line's `0047_credential_accounts`; this migration was `0047` on `0046_aws_state_sensors` in the
  first draft); tests find it by `PLACEHOLDER = "AWS-RAW"` and never assert the number.
- **Upgrade** (plain DDL, idempotent, identical in both modes): `CREATE SEQUENCE IF NOT EXISTS aws_flow_records_id_seq
  AS bigint`; `CREATE TABLE IF NOT EXISTS aws_flow_records (…)` as a **plain table** with the CHECKs; the six indexes
  (`IF NOT EXISTS`); `ALTER TABLE aws_flowlog_sources ADD COLUMN IF NOT EXISTS raw_store boolean NOT NULL DEFAULT false`
  (catalog-only). No row, setting, hypertable or aggregate touched; every existing source has `raw_store = false`,
  so ingest and every view are unchanged. The run-time bootstrap (architecture § 15.2.22) converts the empty table to
  a hypertable or a partitioned table at the next start.
- **Downgrade:** refused while `aws_flow_records` holds a row (`SELECT EXISTS (SELECT 1 FROM aws_flow_records)`) or a
  source has `raw_store = true`, unless `NETMON_FORCE_DOWNGRADE=1` (the 0043 / 0045 / 0046 pattern): *"0048 downgrade
  refused: N flow-log sources store records and the record store is not empty. Turn record storage off in Settings →
  AWS and wait for the retention, or set NETMON_FORCE_DOWNGRADE=1 to delete the stored records."* With the override (or
  nothing to keep): `DROP TABLE IF EXISTS aws_flow_records CASCADE` (partitions / chunks and Timescale jobs with it),
  `DROP SEQUENCE IF EXISTS aws_flow_records_id_seq`, `ALTER TABLE aws_flowlog_sources DROP COLUMN IF EXISTS raw_store`.
  `stats.raw` keys and the settings rows stay (harmless, ignored by the older code).
- **Lineage** (`netmon.db.migrate.LINEAGE_MARKERS`): `("aws_flow_records", "aws_flowlog_sources", "raw_store")` — a
  column the migration creates and only its downgrade removes (the table itself is re-created by the bootstrap in
  plain-PostgreSQL mode, so the column is the stable marker).
- Upgrade to 0048 with flow-log data being ingested: sources, register, cursors, aggregates and every flows answer
  unchanged (tested in both modes: `test_flowlogs_raw_migration.py`, the `test_flowlogs_query.py` goldens, the E2E
  upgrade job).

# **[1.10.0 search, on-prem]** Search for on-prem flows (device scope)
<a id="device-flow-search-1-10"></a>

Design: [architecture § 15.2.34](architecture.md#device-flow-search-1-10); API:
[api.md § 1.10.0 search, On-prem flows](api.md#device-flow-search-1-10). **No migration, no new table.** One
settings key:

| Key | Type | Default | Reason |
|---|---|---|---|
| `flows_device_search_enabled` | bool | `false` | the on-prem flow search (filter on the device-scope endpoints, `/api/flows/device/*`, the kind `export.flow_conversations_csv`, the page's bar). OFF by default: `flows` exists since 1.9, and with this OFF its screens and APIs stay exactly as they were. A flow setting (`netmon.flows.settings`, Settings › Flows); `/api/settings/public` carries `flows_device_search: true` only while it is ON. |
 The search reads the existing per-minute conversation summaries `flow_conv_1m` (§ [3] "1-minute tables":
top `flow_top_conversations` per exporter and minute by bytes, then one `other = true` row with `0.0.0.0` addresses;
the client port stored as 0; kept `flow_raw_retention_hours`), `flow_exporters` (`kind = 'device'`), `devices.name`,
`switch_ports.name` / `alias`, `sensors.config` of `snmp_interface` sensors (`if_index`, `if_name`) and `dns_cache`.

## [on-prem search] What a filter can reach (the evidence of decision (a))
| Kept per exporter and minute | Not kept |
|---|---|
| top N conversations: `in_if`, `out_if`, `src_ip`, `dst_ip`, `protocol`, the service port (`src_port` or `dst_port`, the other 0), bytes, packets, flows (sampling-corrected) | conversations below the top N (summed into the `other` row), the client port, TCP flags, flow direction (`FlowRecord.egress` is used at decode time only), start / end of a flow, any accept / reject |

So a filter answers exactly for the conversations the summaries kept and never for the "other" rows: every
filtered answer reports `unsearched_bytes` = Σ `bytes` of the `other` rows of the window and exporters.

## [on-prem search] Preference, operation kind, audit
- `flows_saved_filters[]`: optional `scope` (above). The frontend writes `{"name", "expr", "scope": "device"}` for the
  device scope and keeps writing `{"name", "expr"}` for the AWS scope.
- Operation kind `export.flow_conversations_csv` ([ops] registry; any role; feature `flows`; slot `exports`; params
  whitelist `filter`, `since`, `until`, `exporter_id`; unit rows; counters `rows`, `truncated`; cancel between pages;
  no own screen). File name `flow-conversations-<since>-<until>.csv` (UTC, `YYYYMMDDTHHMMZ`).
- Audit action `flow_conversations.export` (as `[old, new]` pairs): `filter` (whole, bounded by
  `aws_flowlogs_filter_max_chars`; **[1.10.0]** no longer cut at 1000 characters), `since`, `until`,
  `exporter_id`, `rows`, `mode` (`direct` | `background`), `truncated`. Never row content.

## [on-prem search] Pure vectors (device grammar, `filterlang.DEVICE`; compile `filtersql.DEVICE`, alias `c`)
- `exporter = core AND in_if = 3 AND port = 443` → `(and (= exporter "core") (= in_if "3") (= port 443))`.
- `device = 10.0.0.1 OR input = Gi0/1 OR output = 2 OR if = te1` →
  `(or (= exporter "10.0.0.1") (= in_if "Gi0/1") (= out_if "2") (= interface "te1"))`.
- `tcp_flags = syn` → `field_unavailable` [0, 9); `vpc = x` → `field_unavailable`; `exportr = core` →
  `unknown_field`, suggestion `exporter`. In the AWS grammar `exporter = core` / `in_if = 1` → `unknown_field`.
- `mirror(in_if = 1 AND src_ip = 10.0.0.1 AND dst_port = 443)` → `(and (= out_if "1") (= dst_ip 10.0.0.1) (= src_port 443))`.
- Compile: `dst_ip = 10.0.0.9 AND port = 443` → `(c.dst_ip = CAST(:p1 AS inet) AND (c.src_port = :p2 OR
  c.dst_port = :p2))`, `{p1: "10.0.0.9", p2: 443}`; `exporter = core` (exporters 4, 5) → `(c.exporter_id =
  ANY(:p1))`; `interface = te1` (pairs `([4], [1, 2])`, `([7], [9])`) → `((c.exporter_id = ANY(:p1) AND (c.in_if =
  ANY(:p2) OR c.out_if = ANY(:p2))) OR (c.exporter_id = ANY(:p3) AND (c.in_if = ANY(:p4) OR c.out_if =
  ANY(:p4))))`; a name with no data → `(FALSE)`; the empty filter → `TRUE`.
- The full WHERE of a device query: `c.exporter_id = ANY(:ids) AND c.time >= :since AND c.time < :until AND NOT
  c.other AND <compiled filter>`.
- Coarse: `exporter = core` naming one exporter → `{"exporter_id": 4}`; naming a device with two exporters, any other
  term, `NOT`, or an interface → `null`; the empty filter → `{}`.

# **[1.10.0 search, exposure]** Internet exposure (Flows › AWS)
<a id="aws-flow-exposure-1-10"></a>

Design: [architecture § 15.2.36](architecture.md#aws-flow-exposure-1-10); API:
[api.md § 1.10.0 search, Internet exposure](api.md#aws-flow-exposure-1-10). **No migration, no new table.** The view
reads the record store `aws_flow_records` (§ [search]) joined to `flow_exporters` and `aws_flow_interfaces`
(`flow_exporters.cloud_key` + `if_index` → the ENI; `UNIQUE (cloud_key, if_index)`), and the existing setting
`aws_flowlogs_cidr_blocks` (the customer's named internal ranges). Settings are code defaults
(`netmon.aws.flowlogs.settings`), so a missing `settings` row means the default.

## [exposure] Settings keys (`GET/PUT /api/settings`, admin; read per request)
| Key | Type | Default | Range | Reason |
|---|---|---|---|---|
| `flows_exposure_enabled` | bool | `false` | — | the Internet exposure view of Flows › AWS (`GET /api/flows/cloud/exposure`, `exposure.csv`, the kind `export.flow_exposure_csv`, the page's tab). OFF by default: new features are opt-in, and with it OFF every screen and API stays as before. Shown on Settings › AWS › VPC Flow Logs › Limits ("Internet exposure"); `/api/settings/public` carries `flows_exposure: true` only while it is ON and `aws_flow_logs` is ON. |
| `aws_flowlogs_exposure_sensitive_ports` | int[] | `[22, 23, 135, 139, 445, 1433, 1521, 2375, 3306, 3389, 5432, 5900, 5985, 5986, 6379, 9200, 11211, 27017]` | 0–1024 ports, each 1–65535, no repeats (`422` otherwise) | rows on these ports (TCP / UDP / SCTP) are marked sensitive and listed first: remote administration (SSH, Telnet, RDP, VNC, WinRM), Windows file sharing / RPC, databases (SQL Server, Oracle, MySQL, PostgreSQL, MongoDB), caches (Redis, Memcached), Elasticsearch and the Docker API should not be reachable from the Internet. An empty list marks nothing sensitive. |
| `aws_flowlogs_exposure_top_sources` | int | 5 | 1–50 | public source addresses listed per exposure row (the rest are counted as `more_sources`, "and K more", never dropped silently); each is part of the answer and of the CSV row. |

The row cap of an answer is the existing `aws_flowlogs_search_page_max`; the CSV caps are the existing
`aws_flowlogs_export_direct_max_rows` (direct) and `aws_flowlogs_export_max_rows` (background); the statement
timeout and concurrency are the search guard's (`aws_flowlogs_search_timeout_ms`, `aws_flowlogs_search_concurrency`).

## [exposure] What counts
- **Rows**: `aws_flow_records` with `log_status = 0`, `start_ts` in `[max(since, now − aws_flowlogs_raw_retention_hours),
  until)`, `direction = 1` (ingress at the capturing ENI: `flow-direction = ingress` when the format has it, else the
  destination is one of the ENI's addresses — the rule applied at ingest, § [search]), and a public `src_ip`.
  Each flow is counted once: a record's twin (when both ends are ENIs of one VPC) is the egress record at the other
  ENI, which is not inbound. The `counted` flag is not used (it would also drop `too_old` records, which are real
  attempts, and the search language has no such field, so `search_q` could not reproduce it).
- **Public**: not in `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`, `fc00::/7`
  (`flowlogs.query.PRIVATE_NETS`), `169.254.0.0/16`, `127.0.0.0/8`, `224.0.0.0/4`, `0.0.0.0/32`, `fe80::/10`, `::1/128`,
  `ff00::/8`, `::/128`, nor in a block of `aws_flowlogs_cidr_blocks` (blocks inside the ranges above are left out of
  the expression: same meaning, shorter filter).
- **Group**: `(ENI id, protocol, dst_port)`; sums of `packets` / `bytes` by `action` (1 accept, 2 reject),
  `count(DISTINCT src_ip)`, `min(start_ts)`, `max(end_ts)`.
- **Order**: `sensitive` (protocol 6 / 17 / 132 and `dst_port` in the setting) first, then distinct public sources
  desc, bytes desc, then ENI, protocol, port (stable; the CSV pages on this key).

## [exposure] Operation kind, audit
- Operation kind `export.flow_exposure_csv` ([ops] registry; any role; feature `aws_flow_logs`, and the setting
  checked at start; slot `exports`; params whitelist `filter`, `since`, `until`, `action`; unit rows; counters `rows`,
  `truncated`; cancel between pages; no own screen). File name `flow-exposure-<since>-<until>.csv` (UTC,
  `YYYYMMDDTHHMMZ`). Columns: `eni, name, instance_id, subnet_id, vpc_id, protocol, port, sensitive, public_sources,
  records, packets, bytes, accept_packets, accept_bytes, reject_packets, reject_bytes, first_seen, last_seen,
  top_sources, more_sources, search_q` (`top_sources` as `ip packets=N bytes=N mix; …`).
- Audit action `flow_exposure.export` (as `[old, new]` pairs): `filter` (whole, bounded by
  `aws_flowlogs_filter_max_chars`; **[1.10.0]** no longer cut at 1000 characters), `since`, `until`,
  `action`, `rows`, `mode` (`direct` | `background`), `truncated`. Never row content.

## [1.11 exposure rollup] Blocked scans as one row
<a id="aws-flow-exposure-rollup-1-11"></a>

API: [api.md § 1.11 exposure rollup](api.md#aws-flow-exposure-rollup-1-11). **No migration, no new table**: two
settings keys (code defaults in `netmon.aws.flowlogs.settings`), read per request; the rows are computed from the same
matched records.

| Key | Type | Default | Range | Reason |
|---|---|---|---|---|
| `cloud_traffic_exposure_reject_rollup` | bool | `false` | — | the exposure view merges the rejected-only ports of one ENI and protocol into one row (port range and port count) once there are `cloud_traffic_exposure_rollup_min_ports` of them, so a blocked port scan does not fill the row cap (`cloud_traffic_search_page_max`); accepted traffic and sensitive ports stay per port. OFF by default: with it OFF the view, its API and its CSV stay as before. Shown on Settings › Cloud › VPC Flow Logs › Limits ("Internet exposure"). |
| `cloud_traffic_exposure_rollup_min_ports` | int | 10 | 2–65535 | rejected-only ports of one ENI and protocol before they are merged: a client that hits a few closed ports stays visible port by port, a port scan touches many ports. |

- **Rejected-only port**: a group `(ENI id, protocol, dst_port)` of § [exposure] What counts whose records are all
  `action = 2`, protocol 6 / 17 / 132, not sensitive. **Merge**: per `(ENI id, protocol)` with at least the minimum of
  them; one row with `port` = min, `port_to` = max, `ports` = count, sums of `packets` / `bytes` / records,
  `count(DISTINCT src_ip)` over the merged records, `min(start_ts)`, `max(end_ts)`. Other groups unchanged.
- **Order / keyset**: as § [exposure] (sensitive, sources desc, bytes desc, ENI, protocol, port); a merged row's key
  is its lowest port, which no other row has.
- **CSV** while ON: the columns of § [exposure] plus `rollup_ports` at the end; a merged row's `port` is `from-to`.

# **[1.10.0]** Poll robustness (owner item ש7)
<a id="poll-robustness-settings"></a>

Implementation: architecture § 20; API: api.md § [1.10.0] Poll robustness. **No migration**: no table or column
changes; the settings below are code defaults (`netmon.poller.guard.DEFAULTS`), so a missing `settings` row means the
default, as for every key. The "stuck" marker is computed at read time from `sensors.last_check_at`.

## [1.10.0] Poll robustness settings (`GET/PUT /api/settings`, admin)

Cached in memory and applied at once after a `PUT` (no restart); an out-of-range stored value reads as its default.
The protections are ON by default; with every key at its default a healthy system shows nothing new.

| key | value | default | reason |
|---|---|---|---|
| `poll_write_timeouts_enabled` | bool | `true` | A check's database write gives up instead of waiting without end on a lock another transaction holds (left idle in transaction, a stuck bulk delete); the sensor is released and the give-up counted. OFF = the write waits as before 1.10.0. |
| `poll_write_lock_timeout_ms` | int 100–600 000 | `5000` | Longest a check's write waits for a row lock. A write normally takes milliseconds; a lock held for seconds belongs to a stuck or very long transaction, and the sensor runs again at its next time. |
| `poll_write_statement_timeout_s` | int 1–3600 | `30` | Longest one statement of a check's write may run, the lock wait included; 30 s is the database pool's own wait for a connection. |
| `poll_stuck_watch_enabled` | bool | `true` | Log a warning once when a check runs much longer than its timeout, and list such checks in the monitoring load (`InfraLoad.stuck_runs`). OFF = DEBUG lines only, as before. |
| `poll_stuck_margin_s` | int 0–86 400 | `60` | Time beyond a check's own timeout (`min(interval_s, 120)`) before its run counts as not finishing; covers the result write (bounded by the two timeouts above) and a busy server. |
| `sensor_stuck_intervals` | int 0 or 2–1000 | `3` | A sensor not checked for this many of its intervals shows as stuck (`Sensor.stuck`); its status is kept. 0 = never shown. 1 is refused (`422`): every check a moment late would show. 3 = the deferred stale pass's three intervals. |
| `poll_write_failure_event_every_s` | int 60–86 400 | `3600` | **[1.10.0]** (was a constant) At most one "could not be saved" event per sensor per this many seconds, so a lock that comes and goes does not flood the event log; every give-up is still counted and shown. |

## [1.10.0] Former constants made settings (`GET/PUT /api/settings`, admin)
<a id="settings-110-former-constants"></a>

Owner rule: no hard-coded ceilings. Each was a constant in the 1.10.0 code; its default **is** that constant, so
nothing changes until an admin changes it. `422` outside the range. No migration (code defaults, like every key).
Applied without a restart: the assistant keys are read at the start of each tool call; the certificate days and
the AWS timeouts are kept in the process and re-applied after every `PUT` (`settings.apply_limits_110`); the
poll key `poll_write_failure_event_every_s` (in the poll table above) with the poll keys; the update-check keys at every check and after every `PUT`. A list cut by one of
them says so (a `*_total` count / `truncated`), never silently.

| key | value | default | reason |
|---|---|---|---|
| `assistant_flow_rows_max` | int 1–1000 | `25` | Rows of one assistant flow answer (`flow_search` items; the terms, names, sources, warnings listed). A tool `limit` above it is cut to it and the answer marked `truncated`. Each row is sent to the model: more rows cost more tokens. |
| `assistant_flow_windows_max` | int 1–1000 | `25` | Red / missing / SYN windows listed per list by `flow_requests_replies` (the `*_total` counts stay complete). |
| `assistant_flow_filter_errors_max` | int 1–100 | `10` | Errors of an invalid filter explained by `flow_filter_check` (`errors_total` always given). |
| `assistant_flow_candidates_max` | int 1–100 | `10` | Candidates listed per ambiguous name by `flow_filter_check` (`candidates_total` always given). |
| `assistant_flow_resolved_items_max` | int 1–1000 | `20` | Values, labels and ids listed per term / name by `flow_filter_check` (`values_total`, `labels_total`, `ids_total` always given). |
| `aws_cert_expiring_days` | int 1–365 | `30` | How many days before a Roles Anywhere certificate's end it is shown as expiring (the `cert_expiring` warning, the connection health page, the daily system event), so there is time to have a new one issued (was `certs.EXPIRING_DAYS`). |
| `aws_http_connect_timeout_s` | int 1–120 | `10` | Longest wait to open a connection to an AWS endpoint (and for a free pooled connection); a server behind a slow proxy or VPC endpoint needs longer. |
| `aws_http_timeout_s` | int 5–900 | `90` | Longest one AWS request that is not streamed may take (STS, EC2, S3 lists, Bedrock Converse); a server behind a slow proxy or VPC endpoint needs longer. |
| `aws_stream_first_event_timeout_s` | int 5–900 | `60` | Longest wait for the first part of a streamed assistant answer; a server behind a slow proxy or VPC endpoint needs longer. |
| `aws_stream_idle_timeout_s` | int 5–900 | `30` | Longest silence inside a streamed answer or an S3 flow-log download before it is given up; a server behind a slow proxy or VPC endpoint needs longer. |
| `aws_metadata_timeout_s` | int 1–30 | `2` | Longest wait for the instance / container credential endpoint (the default credential chain); it answers in milliseconds on AWS and is absent elsewhere. |

The flow-log keys `aws_flowlogs_filter_errors_max`, `aws_flowlogs_filter_candidates_max`, `aws_flowlogs_lookup_max`
are in § [search] Settings keys; `update_check_notes_max_chars`, `update_check_timeout_s`,
`update_check_connect_timeout_s` in § [update-check] Settings keys.

### "Stuck" (computed, not stored)

A sensor is stuck when all hold: `sensor_stuck_intervals` > 0; this process runs the poller; the sensor and its
device are enabled and the sensor's status is not `paused`; its type is scheduled by the poller (not passive, not
binding-only); `last_check_at` is set (a sensor never checked is *pending*, never stuck); and now ≥
`stuck_since` = max(`last_check_at`, the poller's start) + N × `interval_s`. Not an alert type, no event, no status
change.

### Lost check results (in memory, not stored)

`Sensor.last_write_failed_at` (`GET /api/sensors/{id}` only) is the sensor's last result-write give-up in this
process, kept until its next successful write (a restart forgets it). The `system` event of a give-up episode is an
ordinary `events` row (`kind = 'system'`), at most one per sensor per hour; its `sensor_id` / `device_id` /
`group_id` are null when the blocking lock also blocks their foreign-key check (`sensor_name` / `device_name` are
always set).

## [1.11 stage A] Template links, discovery rules (migration 0050, PLACEHOLDER `LINKS-BASE`)

- `template_bindings` is the link table for both template schemas: + `schema` smallint (1 | 2, default 2), `parent_link_id` (FK self, SET NULL), `discovery` jsonb; `template_id` widened to 64. 1.10 code keeps seeing `schema = 2` rows only (ORM criteria in `netmon/links/guard.py`, explicit filter in the raw-SQL binding lists).
- `sensors`: + `link_id` (FK `template_bindings`, SET NULL), `item_key` text, `overrides` jsonb object `{"<field>": true}` (fields the user changed); unique (`link_id`, `item_key`) where `link_id` is set. `origin` is still written.
- `sensor_channels`: + `follow` bool (default false). `true` = the thresholds follow the template prototype; a user edit of a bound clears it. Migrated channels are `false` (1.10 behaviour).
- New: `discovery_rules` (incl. `missing_days`, `legacy_source` for the 1:1 mapping), `discovered_objects`, `upgrade_reports`. In stage A they are a snapshot; `infra_instance_sets`, `infra_instances` and `device_template_sync` stay the runtime source (read-only in 1.11) until stage C.
- Backfill batch size: `NETMON_MIGRATION_BATCH_SIZE` (default 1000).
- Downgrade: refused while 1.11-only data exists (schema-1 links, rules that are not 1.10 copies, follow channels) unless `NETMON_FORCE_DOWNGRADE=1`; then only what 1.11 added is removed and every 1.10 table returns exactly.

## [1.11 stage B] Device kind (migration 0051, PLACEHOLDER `DEVICE-KIND`)

### New `devices` columns

`devices` gains three columns. Every 1.10 column is kept and still written.

| Column | Type | Content |
|---|---|---|
| `kind` | text NOT NULL, default `unknown`, CHECK in the 14 kinds | the one device kind (owner decision H8) |
| `kind_source` | text NOT NULL, default `discovery`, CHECK `discovery`, `infra` or `manual` | where the kind came from |
| `kind_detected` | text NULL, CHECK in the kinds | what discovery last found |

### How the kind is kept up to date

The code is in `netmon.links.kind`. An ORM hook runs on every flush of a `Device`, so every 1.10 writer stays in step without changes:

- **Identification** (`identity` written by identify, a discovery import or a re-identify) sets `kind_detected`. While the source is not `manual`, it also sets the kind.
- **A 1.10 write of `infra_kind`** sets the kind with source `infra`. Clearing `infra_kind` hands the kind back to discovery.
- **The port inventory's class detection** (a device with no identity) sets the kind with a SQL update, and only while the source is `discovery` and `infra_kind` is null.
- **A manual kind** (`PUT /api/devices/{id}/kind`) dual-writes `infra_kind` and `identity.device_class` (table in api.md § [1.11 stage B]). It is kept: a later identification refreshes only `kind_detected` and keeps the identity's class as the kind's.

### Mapping from the 1.10 fields (`derive`, used by the backfill and the hook)

The discovered kind is the identity's `device_class`, or, when the device has no identity, `port_inventory_status.detected_class`. Two changes are made to it:

- `router` from a firewall vendor (fortinet, paloalto, checkpoint, pfsense, opnsense) becomes `firewall`.
- A class outside the list becomes `unknown`.

| `infra_kind` | discovered class | kind | source |
|---|---|---|---|
| null | any | the discovered kind (or `unknown`) | discovery |
| server | server, workstation, unknown, none | server | infra |
| hypervisor | server, unknown, none | hypervisor | infra |
| vm | server, workstation, unknown, none | vm | infra |
| storage | nas, server, unknown, none | storage | infra |
| bmc, service | unknown, none | the infra_kind | infra |
| any | any other class (contradicts) | **unknown** (ambiguous) | discovery |

### Upgrade report

The ambiguous devices go into the upgrade report (`upgrade_reports`, version `1.11`) under two keys:

- `kind_ambiguous`: `[{device_id, device_name, infra_kind, device_class}]`.
- `kind_event_id`: one `system` event, with counts only.

If there is no report row yet, one is created. The 1.10 fields are only read.

### Downgrade

The downgrade drops only what 0051 added: the three columns, their CHECKs, its report keys and its event.

It is refused while a `manual` kind exists that the 1.10 fields cannot express, that is, one whose derived kind from its dual-written fields differs (e.g. `firewall` reads back as `router`). `NETMON_FORCE_DOWNGRADE=1` overrides the refusal.

After a downgrade, `devices` and the report are byte-for-byte as at 1.10 / 0050. This is tested on TimescaleDB and plain PostgreSQL with the stage A fixture.

### Sensors (stage A columns, now written)

`sensors.overrides` (jsonb) records the overridable fields that a user changed on a linked sensor. An unlink with keep or pause has these effects on each sensor:

- `link_id`, `item_key` and `overrides` are cleared.
- `origin` becomes `manual`.
- The channels' `follow` is set to false.
- Pause also disables the sensor and sets its status to `paused`.

An unlink with remove deletes the sensors but **not** their measurements, which the history retention removes. For a schema-1 link, the link row in `template_bindings` is deleted and `device_template_sync.enabled` is set to false.

No new settings key is added.

## [1.11 stage C] Discovery rules are the runtime record (migration 0052, PLACEHOLDER `DISCOVERY-RUNTIME`)

Code: `netmon.links.discovery` (`store`, `interfaces`, `runner`, `settings`); API: api.md § [1.11 stage C].

### What is read and written where

| Kind | Runtime record | The 1.10 table beside it |
|---|---|---|
| `snmp_table` (the keep-in-sync, ש5) | the rule (`auto_add` = on/off, `last_sync_at`, `last_result`, `capped`) and its objects: `known` = objects with `attributes.known = true`, `ignored` = objects with `monitor = 'ignored'`; the objects are exactly the keys of both lists, with what the last sync saw (`present`, `missing_since`, `sensor_id`, `label`) | `device_template_sync`: written in the same transaction exactly as 1.10 writes it (`enabled`, `known`, `ignored`, `last_sync_at`, `last_result`), so the 1.10 endpoints read it unchanged and a downgrade gets it back |
| `snmp_interfaces` | the rule and its objects (one per ifIndex, key `["snmp_interface",N]`; an unambiguous renumbering by the device, same ifName/ifDescr at a new ifIndex, moves the object and its sensor's `config.if_index` / `item_key` to the new N, api.md § Interface rules) | none (exists only in 1.11) |
| `instance_set` | the rule and its objects, kept in step by triggers | `infra_instance_sets` / `infra_instances`: still written by the collector's set sync, the bind / unbind and the 1.10 routes, and still read by the 1.10 readers |

- A keep-in-sync pair gets its rule (and, when missing, the device's schema-1 link of the template, as an apply creates it) the first time the 1.10 service writes it; the rule is seeded from the 1.10 row. A pair whose rule cannot exist (template unknown, or its id taken by a service-template binding on the device) keeps the 1.10 row as its only record, exactly as in 1.10; the runner still syncs it.
- The pairs due are read from the rules (`auto_add = 'rules'`, `last_sync_at` older than `template_sync_interval_min`) plus the 1.10 rows without a rule: the same pairs, in the same order (`last_sync_at` NULLS FIRST, page of 50), as the 1.10 query. Interface rules are due after their `sync_interval_s`, else the same setting, and run by the same runner after the pairs.
- [1.10.0 row identity, merged into 1.11] An `snmp_table` object's key is the row key of the 1.10 sync: `["row", walk_oid, percent column | null, label]` for a row whose plain label is unique in its column, else the index identity key; a row renumbered by the device keeps its object (and its sensor is re-pointed: `config.oid` / `percent_of_oid` and its `item_key`; a paused sensor still holding the new oid's item key gets a key of its own, `["snmp_custom_gone",<sensor id>]`, until its row returns). A label key is gone when its column was walked in full, answered labels, and no row has the label (it is not decided while its sensor is still held by its index). The 1.10 row-keys mark `["#row-keys", 1]` stays on the 1.10 row's `known` only (never an object; 0050 skips it). Until the 1.10 row carries the mark, the first sync maps the index keys of an earlier version to the rows' label keys once, on the 1.10 lists and on the objects alike: the objects are renamed in place (first seen, gone since, sensor and choice kept; two old keys of one row become one object), so 0052's `attributes.known` marks (set from the 1.10 `known` index keys) follow their keys.
- An unlink of a schema-1 link (stage B) deletes the link; its rules and objects go with it (`ON DELETE CASCADE`), and the 1.10 row is turned OFF as in stage B.

### Migration 0052

- **Triggers** (statement level, transition tables; one per table and event): `netmon_dr_sets_{ins,upd,del}` on `infra_instance_sets` and `netmon_dr_inst_{ins,upd,del}` on `infra_instances`, each with a function of the same name. They copy every write into `discovery_rules` (by `legacy_set_id`) / `discovered_objects` (by `legacy_instance_id`) in the same transaction, foreign-key actions included. An instance update that changes only `last_seen` is not copied (the attribute refresh of every collection would otherwise double the write load): an instance-set object's `last_seen` is the time of its last change.
- New unique index `ux_discovered_objects_legacy` on `discovered_objects (legacy_instance_id)` where set.
- A one-time resync of the instance-set copies (added, refreshed, or removed when their 1.10 row is gone).
- `attributes.known = true` on the keep-in-sync objects whose key is in the 1.10 `known` list.
- No 1.10 table is altered; no settings key is added.

**Downgrade** of 0052: drops the triggers, their functions and the index, and removes the `known` marks. Further down, 0050's refusal still applies to what exists only in 1.11 (e.g. an interface rule: a rule with `legacy_source` null; device-template links) unless `NETMON_FORCE_DOWNGRADE=1`. Every 1.10 table comes back exactly; tested from the head down to 1.10 with the stage A fixture on TimescaleDB and plain PostgreSQL.

### Gone objects

- `present = false`, `missing_since` set; the sensor is paused (SNMP rules: `status_message` "No longer present on the device", `state.template_sync_missing`; instance sets: the set's 1.10 `missing_policy`) and kept. Resumed when back (only a sensor the sync paused).
- `keep_days` `0` (the default): kept forever. `keep_days` N (1 – the setting `discovery_keep_days_max`, default 365; design D3, owner decision H3): an explicit per-rule opt-in, for all three kinds. A sync of the rule (never the PATCH) removes an object gone since more than N days that this sync confirmed gone, and our sensor of it (the one sensor-delete path, `sensor.delete` audited with reason `discovery_keep_days`; `measurements` are kept and age out with `retention_days`); for a table rule the key also leaves the 1.10 row's `known` (dual-write), for an instance set the 1.10 `infra_instances` row is deleted (the mirror removes the object). Never removed: `monitor` `ignored` / `off`, or anything of a rule that is OFF. One `infra_sync` event per sync that removed something, the removal listed in the sync's audit row. Instance sets: the removal runs in the keep-in-sync runner (`links/discovery/retention.py`), not in the collector's set sync, which is unchanged (`missing_policy` / `missing_days` keep their 1.10 meaning; a set with `keep_days` 0 behaves exactly as in 1.10). The 0050 downgrade (to 1.10) counts a rule copied from a 1.10 row with `keep_days > 0` as 1.11-only data and refuses unless `NETMON_FORCE_DOWNGRADE=1` (1.10 would silently keep those objects forever again).
- Settings key added: `discovery_keep_days_max` (integer, default 365, 1 – 3650), in the discovery settings group (`GET /api/settings/discovery-rules`).

### New audit actions

`discovery_rule.create`, `discovery_rule.update`, `discovery_rule.sync` (actor `system`), `discovery_object.monitor`; entity types `discovery_rule`, `discovery_object`. A change of an `snmp_table` rule made through the rule API is audited `discovery_rule.update` / `discovery_object.monitor` (through the 1.10 endpoint it stays `device.template_sync_set`); its syncs keep `device.template_sync`. Writes of instance sets keep theirs (`infra_set.update`, `infra_instance.monitor`).

## [1.11 stage D] Fewer toggles (migration 0053, PLACEHOLDER `FEWER-TOGGLES`)

Code: `netmon.services.features` (`RETIRED_FEATURES`), `netmon.services.settings` (`MERGED_PROTECTIONS`, `protection_exceptions`), `netmon.infra.holds`, `netmon.infra.exchange.acceptance`, `netmon.api.fewer_toggles`; API: api.md § [1.11 stage D].

### Settings keys

- **Added**: `infra_block_excess_privileges` (bool, default `true`), `infra_encrypted_transport_only` (bool, default `true`). No row until an admin writes one.
- **No longer API keys** (rows kept, never written, read only by a downgrade): `feature_infra_{servers,virtualization,storage,hardware,applications,mgmt_cmdlets}_enabled` and the 7 per-area protection keys. Inside the server the old protection keys are still read by the collectors; `settings.get` / `get_all` answer their **effective** value: the merged key AND no exception for the area (`MERGED_PROTECTIONS`: old key → (merged key, area)). A stored 1.10 row of an old key is ignored. The retired feature names read as available (`FeatureManager.enabled` → true; `require` never refuses them).

### New tables

| Table | Columns | Notes |
|---|---|---|
| `protection_exceptions` | `key` (CHECK one of the two merged keys), `area`, `from_key` (the 1.10 key), `created_at`; PK (`key`, `area`) | written only by 0053, deleted by `DELETE /api/infra/protections/{key}/exceptions/{area}` |
| `upgrade_records` | `kind` (CHECK `binding` \| `sensor` \| `accepted` \| `created`), `ref_id`, `reason`, `created_at`; PK (`kind`, `ref_id`) | what 0053 did, so a downgrade undoes exactly that: `binding` a link paused (reason `area_switch_removed`; deleted when an admin changes the link's state), `sensor` a detached sensor disabled, `accepted` an acceptance given by the upgrade, `created` a PowerShell collection sensor the upgrade created |
| `sensor_risk_acceptances` | `sensor_id` (FK sensors ON DELETE CASCADE), `risk` (CHECK `mgmt_cmdlets`), `accepted_by` (FK users ON DELETE SET NULL), `accepted_by_name`, `origin` (CHECK `upgrade` \| `user`), `accepted_at`; PK (`sensor_id`, `risk`) | the option-B gate of the collector |

`infra_exchange_orgs.cmdlets_opt_in{,_by,_at}` are no longer read or written (kept for a downgrade).

### Migration 0053 (nothing starts or stops)

1. **Exceptions**: each old protection key stored `false` → one `protection_exceptions` row (its merged key, its area). Old rows untouched; no merged-key row.
2. **Area holds**: an active schema-2 link whose template's area (`resolved.template.requires.feature`) was not ON collected nothing in 1.10 ("Feature off") → `state = 'paused'` + `upgrade_records ('binding')`. When no area was ON, the 1.10 collector did not run at all → each enabled detached sensor (`config.detached_snapshot`, no binding) is disabled + `upgrade_records ('sensor')`. Links of an area that was ON, and links already paused, are unchanged.
3. **Cmdlets**: when `infra_applications` and `infra_mgmt_cmdlets` were both ON, each organisation with `cmdlets_opt_in` gets the risk accepted (`origin 'upgrade'`) on its device's PowerShell collection sensor (created, with channels `ok` / `duration_ms`, when an admin had deleted it).
4. **Report and events**: the 1.11 `upgrade_reports` row gains `protection_exceptions` (`{key, area, from_key}`), `area_holds`, `cmdlets_accepted` and `stage_d_event_ids`; one `system` event for the exceptions, one per device for its holds.

**Downgrade** of 0053: refused (`RuntimeError`, "0053 downgrade refused …") unless `NETMON_FORCE_DOWNGRADE=1` while 1.11 changed something going back would lose or weaken: a merged key stored (any value but `true`), an exception an admin ended (1.10 would turn that area's protection off again), an acceptance an admin gave or withdrew. Then: held links still paused → `active`; held sensors still disabled → enabled; created sensors deleted; the stage D events deleted and the report keys removed (`protection_exceptions` back to `[]`); the merged keys' rows deleted; the three tables dropped. Every 1.10 table comes back exactly (tested byte for byte from the head down to 1.10 with the stage A fixture plus Exchange organisations, on TimescaleDB and plain PostgreSQL).

### New audit actions

`protection_exception.delete` (entity `setting`), `sensor.risk_accept`, `sensor.risk_withdraw` (entity `sensor`). A binding state change that ends a hold carries `paused_reason` in its changes.

### Supersedes

The "OFF is today" rules of [infra-F0]…[infra-S7] for the area toggles (409 `feature_disabled` while an area is OFF, hidden templates, refused credential kinds) and stage C's "instance-set rules follow the area toggles" no longer apply: there is no area toggle. `dashboards`, `user_teams`, `aws_inventory`, `aws_flow_logs` keep their OFF-is-today rules.

## [1.11] Port names beside the port settings (migration 0054, PLACEHOLDER `PORT-NAMES`)

Code: `netmon.ports.renumber` (`remembered_moves`, `_plan_slots`, `refresh_names`, `remembered`),
`netmon.ports.runner`, `netmon.api.ports`. Rule: § "[1.11] Port settings remembered by name".

### New columns (all NULL-able, no default)

| Table | Columns |
|---|---|
| `port_kind_overrides`, `port_importance_overrides` | `if_name varchar(255)`, `if_last_seen timestamptz` (a parked row: `if_index < 0`, `if_last_seen` set) |
| `topology_links` | `a_if_name`, `a_if_last_seen`, `b_if_name`, `b_if_last_seen` (same types); reset when a topology refresh moves the end to another ifIndex |
| `event_conditions` | `if_name`, `if_last_seen`: set only on the ifIndex-keyed conditions of a device's `port_flap` / `trap` sensor (`source = 'flap'`, or a rule with `key_varbind_oid` = ifIndex), NULL elsewhere |

### Migration 0054 (nothing starts or stops)

Adds the columns, then backfills `if_name` from the current inventory (`switch_ports.name` at the row's
ifIndex), devices in batches of `batch_size` (Alembic config attribute, else `NETMON_MIGRATION_BATCH_SIZE`,
default 1000: bounded memory and statement size on a large install). `if_last_seen` stays NULL; nothing is
moved, paused, enabled or deleted, and no event is written. A row whose ifIndex has no inventory row stays
unnamed (today's behaviour until the next run names it, if its port is there).

**Downgrade** of 0054: refused (`RuntimeError`, "0054 downgrade refused: N port settings …") unless
`NETMON_FORCE_DOWNGRADE=1` while a row is remembered (`if_last_seen` set) or parked (`if_index < 0`): 1.10
cannot read those and would apply a parked or remembered row to whatever port has that ifIndex. Forced: the
parked rows are deleted (they apply to no port), then the columns are dropped. Without such rows every 1.10
table comes back exactly (tested byte for byte, up / down / up, on TimescaleDB and plain PostgreSQL).

### Upgrade note

- After the upgrade, the first port inventory run of each device names the rows the backfill could not (and
  the rows of ports that were absent at upgrade time stay unnamed: those keep the 1.10 behaviour).
- A port that is absent now keeps what was set on it; the Ports tab lists it. Nothing to do to keep it. To
  drop a remembered setting, clear it on the port when it is back (or on the port that has that ifIndex).

## [1.11 NET-259] A table sensor finds its row by name when polled (no migration)

Code: `netmon.services.row_follow` (`guard_for`, `drifted`, `RowFollower`, `follow`), `netmon.poller.checks.snmp_custom`,
`netmon.poller.processor`, `netmon.services.sensors.build_context`. 1.10 followed table rows by label on an
apply and in the keep-in-sync (§ "[1.10 fix] Table rows on a re-apply are matched by label"); with the sync
OFF and no apply the poller kept reading the stored index, so after a row was inserted or deleted on the
device a sensor showed another row's numbers.

- **Per poll, no extra round trip:** an `snmp_custom` sensor of a device template (`origin = template:<id>`)
  whose `config.oid` is a row of one of the template's `snmp_table` entries with a `label_oid` (no
  `rename_from`; the same percent column), and whose `config.label` is a real label (not empty, not the
  index), adds the label column(s) at its index to the same GET (not on SNMPv1, where one missing varbind
  fails the request: v1 keeps the 1.10 behaviour).
- **Another row's label at the index:** that poll stores no number: status `unknown`, message "<label>: the
  device has another row at index … now; no value is shown until the row is found by its name (its table is
  read again at most every … s)" (no value, no counter baseline). **Value and
  label not answered:** today's result ("OID not found") and the table is looked at too. **No label at the
  index:** today's behaviour.
- **Re-walk:** one read-only walk of that column (`templates.apply.plan_table_rows`), at most once per
  `template_row_follow_s` per (device, template, column), at most `template_row_follow_concurrency` at once.
  The one rule `template_sync.follow_rows` decides; the apply's write path (`templates.apply._write_rows`)
  writes in one transaction: re-pointed (`template_sync.repoint`: same id, history and channels; the template
  link's item keys follow), gone → paused as the sync pauses (`pause_gone`, "No longer present on the
  device"; never deleted), back → resumed. One `infra_sync` event ("Template … on …, found by name when
  polled: …") and one audit entry `device.template_sync` (`found_when_polled`) per walk that changed
  something. No new sensor is created (that stays the sync's or the apply's).
- **Changes nothing:** a walk that fails, times out, is cut at `snmp_template_table_max_rows` or is partial;
  a missing or shared label (`follow_rows` keeps the index); a sensor changed meanwhile.
- **The race:** a poll that read the old index and finishes after the re-point is discarded by the
  processor (`polled_oid` differs from the sensor's `config.oid`): no value of another row is stored.

### Settings keys (no row until an admin writes one)

| Key | Default | Range | Reason |
|---|---|---|---|
| `template_row_follow_s` | 120 | 0 – 86400 | a protection of correct numbers (ON); bounds the SNMP walks a renumbering device can cause; 0 = off (1.10 behaviour) |
| `template_row_follow_concurrency` | 2 | 1 – 64 | walks of this kind at once, so many devices renumbering together do not crowd the poller's SNMP |

## [1.11 stage G] More unification (no migration)

Design: design-1.11.md §11; API: api.md § [1.11 stage G]. **No table, column or setting changes**; no migration
(the head stays 0054). Every part is a read path or UI over existing data:

- **Credentials in one list**: `connection_profiles` and `credential_accounts` stay two tables. Merging them would
  re-seal every shared-login secret under a new AAD owner (`credential_account:<id>` → `conn_profile:<id>`) and
  rewrite the `account_id` of every profile that uses one, for a UI-only gain; the list is joined in the UI.
- **LDAP connections in one list**: the AD import reads an `ldap` profile's sealed data
  (`infra.credentials.open_data(p.data, profile_owner(p.id))`) in memory for one request; nothing is copied or
  stored. The AD login settings (`settings` key `ldap`) are unchanged and are shown, never edited, in the list.
- **Connection health SNMP / SSH**: read from the SNMP sensors' stored state (`sensors.status`, `status_message`,
  `last_check_at`, `last_status_change_at`), `config_backup_status` and the credential resolution of `services/status.load_inventory`
  (`CredentialOrigin`: names only).

### Upgrade notes

Nothing to do and nothing changes on upgrade: no sensor, link or credential is paused, resumed, created, deleted or
re-encrypted. After the upgrade: Settings › Connection profiles shows the shared logins as rows (kind "Shared
login") instead of a separate card, and the sign-in directory as a read-only row while the LDAP kind is offered;
the "LDAP (Exchange)" kind reads "LDAP"; Discovery opens with an "Add devices" card (the AD import card moved into
it); the device form offers the infrastructure credential sections of its kind ("Show all connection types" for
the rest); the connection health page (where shown) gains SNMP and SSH tables. The AD import's typed domain
controller with a WinRM credential is deprecated but works unchanged. **Downgrade** to 1.10: nothing to undo.

## [1.11 stage I] Shared cloud layer (migration 0055, PLACEHOLDER `CLOUD-LAYER`)

Design: design-1.11.md §10, §12 (H10–H13). Code: `netmon.migrations.versions.0055_cloud_layer`,
`netmon.cloud.devices`, `netmon.flows.storage` / `worker` / `search`, `netmon.aws.policies`; API: api.md
§ "[1.11 stage I] Shared cloud layer".

### Renamed in place (rows, ids, values and ciphertext kept; nothing copied)

| 1.10 | 1.11 | Column changes |
|---|---|---|
| `aws_connections` | `cloud_connections` | + `provider text NOT NULL DEFAULT 'aws'` (CHECK `provider IN ('aws')`) |
| `aws_accounts` | `cloud_accounts` | + `provider`; `account_id` char(12) → varchar(64); the 12-digit check applies to `provider = 'aws'` |
| `aws_resources` | `cloud_resources` | + `provider`; `vpc_id` → `network`, `region` → `location`; `account_id` varchar(64) |
| `aws_resource_changes` | `cloud_resource_changes` | as `cloud_resources` |
| `aws_refresh_id_seq` | `cloud_refresh_id_seq` | — |
| `aws_flowlog_sources` | `cloud_traffic_sources` | + `provider` |
| `aws_flowlog_objects` | `cloud_traffic_objects` | — |
| `aws_flowlog_cwl_tail` | `cloud_traffic_tail` | — |
| `aws_flow_interfaces` | `cloud_traffic_interfaces` | — |
| `aws_flow_records` (+ `_id_seq`, day partitions `_pYYYYMMDD`) | `cloud_traffic_records` (+ `_id_seq`, `_pYYYYMMDD`) | — (hypertable or partitioned parent; every partition renamed) |

Constraints, indexes and sequences named after a renamed table follow it (`aws_` → `cloud_` prefix; the resources'
`…_vpc` index → `…_network`). A partition index whose new name would pass 63 bytes keeps its old name; its comment
then reads `netmon:name-before-0055:<name>` so the downgrade restores it exactly. Secrets are untouched: their AAD
is `aad_scope` + field name, not the table name.

### One address index: `cloud_addresses` (replaces `aws_ip_index` and `aws_flow_addresses`)

| Column | Type | Notes |
|---|---|---|
| `provider` | text NOT NULL DEFAULT `'aws'` | CHECK `IN ('aws')` |
| `ip` | inet NOT NULL | |
| `interface_id` | varchar(64) NOT NULL | 1.10 `eni_id` |
| `origin` | text NOT NULL | `inventory` (1.10 `aws_ip_index`) or `record` / `learned` / `lookup` (1.10 `aws_flow_addresses`) |
| `traffic_key` | varchar(128) NULL | 1.10 `cloud_key`; only for non-inventory rows |
| `account_id`, `location`, `network`, `subnet`, `name`, `kind` | | inventory rows only (`kind`: `private` / `secondary` / `public` / `ipv6`) |
| `last_seen` | timestamptz NULL | non-inventory rows only |

`cloud_addresses_shape_check` enforces the two row shapes. Unique: (`ip`, `interface_id`) for inventory rows,
(`traffic_key`, `ip`) for the others. Rows are moved in batches (`batch_size`, as 0050) and the two 1.10 tables are
dropped; the downgrade recreates them and moves the rows back.

### `flow_exporters`

Kinds `aws_vpc` / `aws_unresolved` → `cloud_network` / `cloud_unresolved` (`flow_exporters_kind_check`); new
`provider text NULL` (`'aws'` on cloud rows, NULL on device rows; CHECK `(kind = 'device') = (provider IS NULL)`).
`account_id`, `region` and `vpc_id` keep their names and values: they hold the provider's own identifiers of a
traffic source (the plan's rename to `location` / `network` was not done, so no index or query of the record
store changes).

### Sensors

Type `aws_tgw_attachment` → `cloud_resource_state`; config `attachment_id` → `resource_id`, `region` →
`location`, + `provider` (`aws`) and `resource_type` (`tgw_attachment`). `sensors_type_check` follows. State,
interval, thresholds, channels and history are unchanged.

### Settings keys (rows renamed: same value, same `updated_at`)

`feature_aws_inventory_enabled` → `feature_cloud_inventory_enabled`, `feature_aws_flow_logs_enabled` →
`feature_cloud_traffic_enabled`, `aws_inventory_*` → `cloud_inventory_*`, `aws_flowlogs_*` → `cloud_traffic_*`,
`aws_change_retention_days` → `cloud_change_retention_days`, `aws_deleted_keep_days` → `cloud_deleted_keep_days`.
The AWS-only keys (`aws_cert_expiring_days`, `aws_http_*`, `aws_stream_*`, `aws_metadata_timeout_s`) keep their
names. New keys (no row until an admin writes one): `cloud_inventory_devices_enabled` (bool, `false`),
`flow_records_enabled` (bool, `false`), `flow_records_retention_hours` (int, `24`, 1–720),
`flow_records_max_per_day` (int, `10000000`, 10 000–1 000 000 000).

### New tables

| Table | Columns | Notes |
|---|---|---|
| `cloud_devices` | `id` identity PK, `provider`, `account_id` varchar(64), `location` varchar(32), `type`, `resource_id` varchar(255), `name`, `ips` inet[], `device_id` (FK devices ON DELETE SET NULL), `link` (CHECK `created` \| `joined` \| `pending`), `reason` (CHECK `ip_only` \| `ambiguous`; set iff pending), `candidates` int[], `first_seen`, `last_seen`, `gone_at`, `decided_by`, `decided_at`; UNIQUE (`provider`, `account_id`, `location`, `type`, `resource_id`) | H12; written by `netmon.cloud.devices.sync_account` after an inventory refresh, only while `cloud_inventory_devices_enabled` is ON. The plan's `state` is `link` + `gone_at` (a gone resource keeps its link). Gone = deleted from the inventory, or still listed in a state of `GONE_STATES` (an instance `shutting-down` / `terminated`, a NAT gateway `deleting` / `deleted` / `failed`, a transit gateway `deleting` / `deleted`, a VPN connection `deleted`; a `stopped` instance is not gone): no device is created or joined for it; one event; [1.11 cloud fixes] A: its watching `cloud_resource_state` sensors are checked at once (down: deleted / not found) and a linked device is paused only when it has no enabled sensor |
| `flow_records` | `time`, `exporter_id`, `in_if`, `out_if`, `src_ip`, `dst_ip`, `protocol`, `src_port`, `dst_port`, `bytes`, `packets` (sampling-corrected), `tcp_flags` | H11; written by the flow collector only while `flow_records_enabled` is ON, bounded per UTC day by `flow_records_max_per_day`; a TimescaleDB hypertable (1-hour chunks) when the extension is there (made on the first maintenance run while the table is empty), else a plain table; retention `flow_records_retention_hours` by the flow maintenance (drop_chunks / batched DELETE) |

### Downgrade of 0055

Refused (`RuntimeError`, "0055 downgrade refused …") while `cloud_devices` or `flow_records` holds a row, unless
`NETMON_FORCE_DOWNGRADE=1`. Then every step is reversed exactly: the names, the column names and types, the
constraints and indexes, the two address tables with their rows, the exporter kinds, the sensors' type and config,
the settings keys; `provider`, `cloud_devices` and `flow_records` are dropped. Devices created for cloud resources
stay as ordinary devices. Tested byte for byte (rows, columns, constraints, indexes) from the head down to 0054 and
up again with seed data on TimescaleDB and plain PostgreSQL.

### New audit actions

`cloud_device.approve`, `cloud_device.reject` (entity `cloud_device`). The 1.10 entity names `aws_connection`,
`aws_flowlog_source` and `aws_account` are kept.

## [1.11 H7] Nested templates (no migration)

Design: design-1.11.md §1 item 6; API: api.md § [1.11 H7]. **No table or column changes and no migration** (the
head stays 0055): the tree is stored with what stage A added.

- `template_bindings.parent_link_id` (migration 0050, FK to `template_bindings.id`, `ON DELETE SET NULL`): set on
  the link of every included template to the link of the template that includes it (schema 1 and schema 2). A
  link without a parent (every link before H7, and every link of a template linked on its own) keeps `NULL`.
- `template_bindings.state` `paused` on a child link = its parent no longer includes its template (schema 1 and
  schema 2); the link and its sensors are kept. Its sensors carry `state.template_include_removed = true` and the
  status message "No longer included by its parent template: paused" while the pause is the include's; they are
  resumed (and the flag dropped) only when the parent includes the template again. A sensor the user paused
  is never resumed by it.
- Sensors stay linked to the link of the template that created them (`link_id`, `item_key`,
  `origin = template:<that template's id>`), so the row follow (NET-259), keep-in-sync (`device_template_sync`,
  one row per tree template) and the "from template" badge work per template as before.
- Setting `template_include_max_depth` (`settings`, default 3, range 1 – 10000, reason: a deeper tree is almost
  always a mistake and hard to follow; an installation that needs more raises it).
- The `template.apply` operation kind gains the result outcome `included` and the detail keys `template_id`,
  `parent_template_id`, `linked`, `created` (only written by a parent's apply).

### Upgrade notes

Nothing changes on upgrade: no template ships with `include:`, so no link gets a parent and nothing is paused,
resumed, created or deleted. **Downgrade** to an earlier 1.11 build: nothing to undo in the database; a user
template file with `include:` is refused there (unknown key `include`), so remove the key first; child links
already created stay as ordinary links (their `parent_link_id` is ignored).

### [1.11] VPN connections (no migration)

New `cloud_resources.type` value `vpn_connection` (the column is `text` without a CHECK; no schema change), read by
`ec2:DescribeVpnConnections` (`netmon.cloud.project` registry entry, not paginated). Row: `resource_id` `vpn-…`,
`parent_id` = the transit gateway id, else the virtual private gateway id; `network` NULL; `cidrs` empty; `state` the
connection's state; `data` = `vpn_type`, `category`, `customer_gateway_id`, `vpn_gateway_id`,
`transit_gateway_id`, `static_routes_only`, `outside_ip_type`, `tunnels` [`{outside_ip, status}`] (the change log
keys `tunnels` by `outside_ip`). The pre-shared keys and the customer gateway configuration of the answer are never
stored. `cloud_resource_changes` rows as for every type. `cloud_addresses` is unchanged: it indexes interface (ENI)
addresses, and a VPN connection has no ENI in the account (its outside addresses are AWS endpoints, never the
address of a flow-log record); the tunnels' outside addresses live in the row's `data` and, for a linked device,
in `cloud_devices.ips`. `cloud_devices` rows with `type` `vpn_connection` (kind `router`; state `deleted` counts as gone). Sensor config
`resource_type` may be `vpn_connection`. A downgrade to 1.10 keeps the VPN rows in `aws_resources` (the 1.10
collector leaves types it does not know alone; they go with their account), and refuses while a VPN connection is
linked to the device list, like any cloud device.

## [1.11 stage E] Server and hardware collectors (no migration)

Design: design-1.11.md §13; API: api.md § [1.11 stage E]. **No table or column changes; the head stays 0055.**

- **Settings keys** (`settings`, JSON): `feature_server_collectors_enabled`, `feature_hyperv_enabled`,
  `feature_linux_ssh_enabled`, `feature_redfish_enabled`, `feature_ipmi_enabled` (bool, absent = `false`); the
  bounds `infra_ssh_connect_timeout_s`, `infra_ssh_command_timeout_s`, `infra_redfish_timeout_s`,
  `infra_redfish_max_members`, `infra_ipmi_timeout_s`, `infra_ipmi_retries`, `infra_ipmi_max_processes` (int,
  absent = the default); [1.11] `infra_ipmi_backend` (string `auto` | `ipmitool` | `pyghmi`, absent = `auto`).
  Nothing is written on upgrade.
- **Credential kind `ipmi`** (node table `infra_node_credentials`, and `connection_profiles.kind = 'ipmi'`; the kind
  CHECK is the regex `^[a-z][a-z0-9_]{1,31}$`, so no constraint change): sealed JSON `{username, password, port,
  cipher_suite}` with owner AAD as every node kind; secret field `password` (`secretbox.NODE_TABLE_FIELDS`,
  `rekey.NODE_TABLE_FIELDS`), re-keyed with the others.
- **Linux** reuses the `ssh` credential (`connection_profiles` kind `ssh`, `devices.ssh_credentials`,
  `groups.ssh_credentials`) and the `ssh_host_keys` row of the device (shared with config backup). A collection's
  credential ref is `profile:<id>`, `sshdev:<device id>` or `sshgrp:<group id>` (`infra_collection_state.
  credential_ref`; never a secret).
- **Sources** `ssh`, `redfish`, `ipmi` and the binding-only sensor types exist since 0033 / 0046; Hyper-V is source
  `winrm`. Templates `hyperv_host`, `linux_server`, `redfish_bmc`, `ipmi_bmc` are shipped files (no rows until
  linked).

### Upgrade notes

Nothing runs on upgrade and nothing starts: every new switch is OFF. **Downgrade** to stage I: nothing to undo; an
`ipmi` profile or node credential, if any was made, stays stored (sealed) and is not listed by the older build.
