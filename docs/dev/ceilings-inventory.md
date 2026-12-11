# Hard-coded ceilings in `backend/netmon` — inventory

Owner rule: **any size, no hard-coded ceilings.** Every limit is a setting with a documented reason,
reaching it is visible, and data is never dropped silently.

This file lists the numeric limits found in `backend/netmon` (line numbers as of the `net-next` branch, December
2026) and classifies each one:

- **(a)** should become a setting (it can cut user data, or its right value depends on the installation size);
- **(b)** a protective bound whose effect is already visible (counter, error, `truncated` flag, `+N more`, 422);
- **(c)** fine as it is (protocol limit, security bound on untrusted input, display text length, …), with the reason.

How it was found: `grep` for module constants named `*MAX*`, `*LIMIT*`, `*CAP*`, `*KEEP*`, `*TOP*`, SQL `LIMIT n`,
`.limit(n)`, `maxlen=`, `Queue(n)`, `[:n]` slices of lists, and every `snmp_walk(..., max_rows=...)`. String
truncations of single text fields (`message[:300]`, names `[:128]`/`[:255]` matching the column widths) are
grouped in one row at the end: they are (c).

Completeness check (second pass, December 2026): every module-level constant matching
`^[A-Z_]*(MAX|LIMIT|CAP|KEEP|TOP|BUDGET)[A-Z_]* = <number>` in `backend/netmon` (182) and every SQL `LIMIT` /
`.limit()` / `maxlen=` / `Queue(maxsize=)` (87) was compared with this file. The first pass had missed several
user-data limits (configuration export, reports, port search, port-change events); they are added below, marked
*(2nd pass)*. Paged queries (`LIMIT :lim OFFSET :off` with `total`), `LIMIT 1` lookups and batched deletes
(`retention`, `syslog_cleanup`, `flows/storage`, `api/ingest` purge: `LIMIT :n` in a loop until done) are not limits
and are not listed.

## Still open (summary)

Ordered by impact (silent loss of user data first). Each becomes a setting with today's value as default and a
visible signal when reached, like the items under "Done".

1. Reports: `reports/data.py:37` `MAX_AVAIL_ROWS` (2000 availability rows per section) and `reports/render.py:380`
   (HTML / e-mail rows cut to 2000 → 500 → 100 → 20 to stay under `MAX_HTML_BYTES`), `reports/data.py:496` new
   devices `LIMIT 500` — a stored report silently lacks rows; `api/reports.py:255` lists only 100 reports.
2. `ports/runner.py:438` `MAX_PORT_CHANGES` — port up/down `port_change` events past 200 per run are not written.
3. `snmp_walk` default `max_rows=10000` callers, storage 500 (`snmp_enum`, `snmp_disk`).
4. Lists without a count: incident detail messages 500, unknown senders 200, rule test 5000, maintenance occurrences
   100, kiosk widgets, port / MAC search 200 (+ ARP 50), incident `other_problems` 50, notification-log sensor ids 50.
5. In-memory state that evicts: event-sensor conditions 256, flapping / LAG 10 000, v3 engine ids 1024, WebSocket queues
   (realtime hub and kiosk hub 10 000), assistant queues.
6. History retention counts: discovery scans / topology refreshes 20, assistant digests / walks (AI, OFF by default).

## Done in this batch ([next])

The mechanism: `netmon.services.ceilings` (setting keys + defaults, `value()`, `exceeded()`), and
`snmp_walk()` now returns a `WalkRows` list whose `truncated` flag says the subtree had **more** rows than
`max_rows` (it reads one row past the cap to know; the rows returned are unchanged). Reaching a ceiling logs a
WARNING every time and writes one `system` event per process for each (setting, value, device, table):
*"SNMP table 1.3.6.1.2.1.2.2.1.2 on core-sw has more than 1000 rows; only the first 1000 were read. Raise the
setting snmp_template_table_max_rows to read all of them."* The defaults are the old constants, so behaviour is
unchanged unless a ceiling is reached.

| Setting (default) | Was | Location | What happened when exceeded | Visible now |
|---|---|---|---|---|
| `snmp_template_table_max_rows` (1000) | `MAX_TABLE_ROWS` | `templates/apply.py:45`, `_walk_column` | rows of an `snmp_table` entry (and its label / scale columns, entity tables) past row 1000 were silently not considered: their sensors were never created and did not appear in `skipped` | `ApplyTemplateResult.truncated_tables[]` + WARNING + `system` event |
| `snmp_topology_max_rows` (5000) | `MAX_ROWS` | `topology/collect.py:27` | LLDP local/remote/management-address, CDP cache, ifName, ifDescr walks silently cut at 5000 rows: links of a big chassis / many-neighbour device were missing | WARNING + `system` event per device and table |
| `snmp_port_table_max_rows` (5000) | `TABLE_CAP` | `ports/collect.py:60` (ifTable/ifXTable/dot1d/dot1q/PoE/LAG/ifStack columns) | ports past row 5000 of a column were silently missing from the port inventory (big chassis / many VLAN interfaces) | WARNING + `system` event per device and column |
| `config_export_direct_max_devices` (2000; [1.9.0] folded: was `config_export_max_devices` on this line, see below) *(2nd pass)* | `EXPORT_MAX_DEVICES` | `api/configbackup.py`, `export_zip` | `GET /api/config-backups/export.zip` silently left out every device after the 2000th by name: an "export all" backup was incomplete with no sign (not even in api.md) | header `X-Netmon-Truncated: true`, `NETMON-EXPORT-INCOMPLETE.txt` in the archive ("contains N of M devices"), `devices_total` in the `config.export` audit entry, WARNING + `system` event |
| `assistant_infra_cloud_max` (100) *([1.10.0] [idea-S6])* | `CLOUD_MAX` | `assistant/tools_infra.py`, `list_cloud_resources` | the model's `limit` was refused above 100 | a larger `limit` is cut to the setting; the answer is marked truncated |
| `assistant_infra_changes_max` (200) *([1.10.0] [idea-S6])* | `CHANGES_MAX` | `assistant/tools_infra.py`, `list_cloud_changes` | the model's `limit` was refused above 200 | as above |
| `assistant_infra_changes_days` (31) *([1.10.0] [idea-S6])* | `CHANGES_DAYS` | `assistant/tools_infra.py`, `list_cloud_changes` | a range over 31 days was refused (`range_too_large`) | the same error, at the setting |
| `assistant_infra_objects_max` (100) *([1.10.0] [idea-S6])* | `OBJECTS_MAX` | `assistant/tools_infra.py`, `list_infra_objects` | the model's `limit` was refused above 100 | a larger `limit` is cut; the answer is marked truncated |

Tests: `backend/tests/test_next_ceilings.py`.

`ceilings.exceeded()` takes `unit` / `done` for limits that are not SNMP rows (the export: "has more than 2000
devices; only the first 2000 were included. Raise the setting config_export_direct_max_devices to include all of them.").

**[1.9.0] Fold.** The ops line made the same cap the setting `config_export_direct_max_devices` (1–10 000, the
measured in-memory safe size: data-model.md § [ops] settings). The release keeps that one key for the direct ZIP and
drops this line's `config_export_max_devices` (it had no other use): no settings entry, schema field or range; a row
of it stored by an earlier build is ignored.

## [1.10.0] converted

The owner's rule applied to the 1.10.0 code: each constant below is now a setting whose default is the old value
(no behaviour change), `422` outside its range, and a cut list says so. Reasons: data-model.md § [1.10.0] Former
constants made settings, § [search] Settings keys, § [update-check] Settings keys, § Poll robustness settings.
Tests: `backend/tests/test_110_ceilings.py`.

| Setting (default, range) | Was | Location | Visible when reached |
|---|---|---|---|
| `aws_cert_expiring_days` (30, 1–365) | `EXPIRING_DAYS` | `aws/certs.py` (`expiring(cert, now, days)` stays pure), `aws/testconn.py`, `assistant/service.py`, `services/connhealth.py` | (a threshold, not a cut) |
| `assistant_flow_rows_max` (25, 1–1000) | `ROWS_MAX` (Pydantic `le=25`) | `assistant/tools_flowsearch.py` | a larger `limit` is cut to it: `truncated`, `data.limit`; lists `*_total` |
| `assistant_flow_windows_max` (25, 1–1000) | `WINDOWS_MAX` | same | `*_windows_total`, `truncated` |
| `assistant_flow_filter_errors_max` (10, 1–100) | `[:10]` | same | `errors_total`, `truncated` |
| `assistant_flow_candidates_max` (10, 1–100) | `[:10]` | same | `candidates_total`, `truncated` |
| `assistant_flow_resolved_items_max` (20, 1–1000) | `[:20]`, `RESOLVED_IDS_MAX` | same | `values_total`, `labels_total`, `ids_total`, `truncated` |
| — (the `filter` argument's bound) | `FILTER_ARG_MAX = 10 000` | same | now the code maximum of `aws_flowlogs_filter_max_chars` (1 000 000); the parser applies the setting |
| `aws_flowlogs_filter_errors_max` (20, 1–1000) | `FilterInvalid.errors[:20]` | `aws/flowlogs/filterlang.py`, `search.filter_invalid` | `details_total` in the `filter_invalid` error |
| `aws_flowlogs_filter_candidates_max` (10, 1–1000) | `MAX_CANDIDATES` | `aws/flowlogs/filterresolve.py`, `flows/search.py` | `FilterError.candidates_total` |
| `aws_flowlogs_lookup_max` (100, 1–10 000) | `Query(le=100)` | `api/flows.py` (cloud and device suggest) | `422` naming the key |
| `poll_write_failure_event_every_s` (3600, 60–86 400) | `WRITE_FAILURE_EVENT_EVERY_S` | `poller/guard.py` | (an event rate, not a cut; every give-up is counted) |
| `update_check_notes_max_chars` (4000, 500–100 000) | `NOTES_MAX` | `services/update_check.py` | `notes_truncated` |
| `update_check_timeout_s` (20, 5–300), `update_check_connect_timeout_s` (10, 1–120) | `TIMEOUT_S`, `CONNECT_TIMEOUT_S` | same | (timeouts) |
| `aws_http_connect_timeout_s` (10, 1–120), `aws_http_timeout_s` (90, 5–900), `aws_stream_first_event_timeout_s` (60, 5–900), `aws_stream_idle_timeout_s` (30, 5–900), `aws_metadata_timeout_s` (2, 1–30) | `CONNECT_TIMEOUT_S`, `NONSTREAM_TIMEOUT_S`, `FIRST_EVENT_TIMEOUT_S`, `IDLE_TIMEOUT_S`, `METADATA_TIMEOUT_S` | `aws/transport.py`, `aws/flowlogs/client.py`, `assistant/bedrock.py` | (timeouts) |

Two silent cuts fixed in the same batch (not settings): the `filter` of the `flow_records.export`,
`flow_conversations.export` and `flow_exposure.export` audit details is stored whole (it was cut at 1000 characters;
the filter is already bounded by `aws_flowlogs_filter_max_chars`), and the flow-log source form shows "+N more"
after its 50 chips (display only; every item was and is saved).

Left as they are on purpose: `GUARD_MARGIN_S`, the per-string `cap(…, 100)` of untrusted text in the prompt, the
`bucket_s` and time-string bounds of the flow tools, `update_check` `NAME_MAX` / `URL_MAX` / `MAX_RESPONSE_BYTES`,
`aws/connections.py` `HOST_CHECK_TIMEOUT_S`, `infra/harness/capture.py` `SP_EXPIRING_DAYS`.

### UI note for the frontend developer

- **Settings page:** three new integer keys in `GET/PUT /api/settings` (admin), range 1–10 000 000:
  `snmp_template_table_max_rows`, `snmp_topology_max_rows`, `snmp_port_table_max_rows` (docs/api.md, "[next]
  Configurable ceilings"). The config ZIP's cap is the ops key `config_export_direct_max_devices` (Settings →
  Operations already shows it). Suggested place: an "Advanced — limits" block on the system settings page, each with the
  one-line reason from api.md. No UI is required for the behaviour (the defaults keep 1.8.1 behaviour).
- **Apply template result:** `ApplyTemplateResult.truncated_tables: {oid, max_rows}[]` (always present, usually
  `[]`). When non-empty, show a warning in the apply dialog's result, e.g. "Some SNMP tables have more than
  {max_rows} rows; sensors for the rows after that were not considered. Raise *SNMP template table rows* in
  Settings and apply again."
- The `system` events need nothing new: they appear in the event log like every other system event.

## Inventory

### Truncation of user data — remaining (a), next batches

| Location | Value | When exceeded | Class | Note |
|---|---|---|---|---|
| `poller/snmp_client.py:283` `snmp_walk(max_rows=10000)` default | 10 000 | walks without an explicit cap (`snmp_cpu`, `snmp_memory`, `services/snmp_enum.enumerate_interfaces`) return the first 10 000 rows | (a) | the flag is now there (`WalkRows.truncated`); callers still ignore it. `enumerate_interfaces` feeds the "add interface sensor" list and template interface entries: a device with > 10 000 interfaces shows a cut list |
| `services/snmp_enum.py:97` `enumerate_storage` | 500 | storage list in the sensor dialog cut at 500 rows | (a) | same setting family (`snmp_storage_max_rows`) |
| `poller/checks/snmp_disk.py:20` `MAX_ROWS` | 500 | an `snmp_disk` sensor whose storage row is past row 500 fails with "Storage '…' not found" (the sensor goes down: visible, but misleading) | (a) | same setting as `enumerate_storage` |
| `services/device_incidents.py:183` incident detail messages `.limit(500)` | 500 | `GET /api/device-incidents/{id}` returns only the newest 500 messages, without a count or flag | (a) | add `messages_total` (or `messages_truncated`) and a setting / paging; UI must show "showing 500 of N" |
| `api/ingest.py:254` unknown senders `LIMIT 200` | 200 | `GET` of unknown syslog/trap senders lists the 200 most recent only, no flag | (a) | add `truncated` + setting, or page it |
| `api/ingest.py:663` rule test preview `LIMIT 5000` | 5 000 | a rule test over `hours` evaluates only the newest 5000 stored messages, no flag | (a) | say "evaluated the newest 5000 of N" in the response |
| `api/maintenance.py:314` occurrences `occ[:100]` | 100 | a window with > 100 occurrences in `days` (e.g. hourly over 90 days) lists only 100, no flag | (a) | documented (api.md "≤ 100") but silent in the response; add `truncated` |
| `kiosk/view.py:18-20` `MAX_DOWN` / `MAX_PROBLEMS` / `MAX_ALERTS` | 100 / 50 / 20 | kiosk widgets list at most this many rows, no "+N more" | (a) | a wall screen at a big site cuts problems silently; add counts + per-screen setting |
| `ingest/event_sensors.py:46` `MAX_CONDITIONS` | 256 | an event sensor keeps only its newest 256 active conditions (older are deleted) | (a) | deletes data; should be a setting and an event when it happens |
| `ingest/flapping.py:10-11` `MAX_TIMES` / `MAX_PORTS` | 64 / 10 000 | flap detection forgets the least recent port beyond 10 000 tracked ports | (a) | a large campus can exceed 10 000 ports; flap detection silently degrades |
| `ingest/lag_monitor.py:35` `MAX_LIVE` | 10 000 | LAG live state forgets the oldest entries | (a) | same as above |
| `ingest/trap_receiver.py:25` `MAX_REGISTERED` | 1 024 | SNMPv3 engine-id registrations beyond 1024 evict the oldest (a re-sent trap re-registers) | (a) | large v3 estates; log only today |
| `realtime/hub.py:22` `QUEUE_MAX_FRAMES` | 10 000 | a WebSocket client whose queue is full is dropped (`1008`); the browser reconnects and reloads | (a) | release notes 1.8.1 already promise a setting "in a later release"; another line (`fix-ws-burst`) works on it — coordinate before touching |
| `assistant/features/correlate.py:41` `QUEUE_MAX` | 2 000 | correlation input beyond 2000 queued changes is dropped | (a) | AI feature, OFF by default; check the drop is counted |
| `assistant/features/notes.py:30` `QUEUE_MAX` | 50 | alert notes beyond 50 queued are not written | (a) | AI feature, OFF by default |
| `flows/limits.py:25` `MAX_EXPORTERS` | 256 | flow records of the 257th exporter are dropped | (a) | counted (`exporter_limit` drop counter, visible on the flows page) — visible, but the number should be a setting for big installations |
| `flows/limits.py:31` `MAX_AGG_KEYS` | 300 000 | records past 300 000 distinct keys per minute go to "other" | (a) | counted (`aggregation_overflow`); setting candidate together with `MAX_EXPORTERS` |
| `discovery/runner.py:36` `KEEP_SCANS`, `topology/refresh.py:37` `KEEP_REFRESHES` | 20 / 20 | older scan / refresh history rows are deleted | (a) | history retention; a count setting (or days) is reasonable |
| `reports/data.py:37` `MAX_AVAIL_ROWS` *(2nd pass)* | 2 000 | the availability section of a report run keeps the 2000 worst rows (`devices`, `not_measured`); the rest are dropped from the stored run data, no count or flag (overall / group figures stay exact) | (a) | big installations: a report "for everything" silently lacks its best sensors; add `devices_total` + setting |
| `reports/render.py:19,380` `MAX_HTML_BYTES` + row steps 2000/500/100/20 *(2nd pass)* | 1 MB | the HTML / e-mail document is re-rendered with fewer rows per table until it fits; no "N more" line | (a) | the size bound is fine (mail limits); the cut must say "showing N of M" |
| `reports/data.py:496` new devices `LIMIT 500` *(2nd pass)* | 500 | the "new devices" section lists the newest 500 only, no count | (a) | same as above |
| `api/reports.py:255` `GET /api/reports` `LIMIT 100` *(2nd pass)* | 100 | documented "≤ 100, by name", but creating more is not refused: report 101+ (by name) is invisible in the list | (a) | page it, or refuse the 101st with 422 |
| `ports/runner.py:438` `MAX_PORT_CHANGES` *(2nd pass)* | 200 | a port-inventory run with more than 200 port up/down changes on one device writes only 200 `port_change` events (timeline); the rest are not recorded | (a) | e.g. a chassis reload; flap detection still sees all changes. Setting + one summary event "N more" |
| `ports/search.py:18-19,93` `MAX_ITEMS` / `MAX_ARP`, SQL `LIMIT 2000` *(2nd pass)* | 200 / 50 / 2 000 | MAC / IP search returns at most 200 locations and 50 ARP rows, no flag | (a) | add `truncated` (and a count); a MAC seen on many ports of a big site is cut silently |
| `alerts/incidents.py:45` `OTHER_CAP` *(2nd pass)* | 50 | `other_problems` of an incident notification lists 50, no count (`sensors` next to it has `sensors_truncated`) | (a) | add `other_problems_truncated` like `sensors_truncated` |
| `services/notification_log.py:106` `MAX_IDS` *(2nd pass)* | 50 | a grouped notification's log entry keeps 50 `sensor_ids` | (a) | low impact (the notification itself lists them); add a count |
| `kiosk/hub.py:67` `Queue(maxsize=10000)` *(2nd pass)* | 10 000 | kiosk WebSocket client queue; same behaviour as `realtime/hub.py` | (a) | together with `QUEUE_MAX_FRAMES` |
| `assistant/features/digest.py:36,39`, `assistant/features/component.py:33`, `assistant/features/templates.py:55`, `assistant/links.py:38` *(2nd pass)* | scan 500 000 (sampled above), 30 / 400 / 7 days, 5 000 refs | AI digests sample big tables; signature / digest / walk history kept 30 / 400 / 7 days; known refs keep the newest 5000 | (a) | AI features, OFF by default; retention settings candidates |
| `services/conn_profiles.py:39` `USAGE_LIST_LIMIT` | 1 000 | profile usage lists ≤ 1000 groups/devices | (b) | sets `truncated: true` in the response |

### Protective bounds that are already visible — (b)

| Location | Value | Visible how |
|---|---|---|
| `api/deps.py:250` `page_size ≤ 1000` (and the other paged lists) | 1 000 | paged with `total`; the client pages |
| `api/events.py`, `api/syslog_filters.py`, `api/timeline.py`, `api/ingest.py`, `api/flows.py` `limit` query `le=` | 100–500 | the caller asked for at most N; 422 beyond |
| `api/dashboard.py:34,49,90,108` recent events / problems / unreachable / acknowledged | 20 / 20 / 50 / 20 | `problem_count`, `acknowledged_count` give the exact numbers; recent events is a "latest N" widget (unreachable list: has no count → candidate for a count, (a)-light) |
| `ports/collect.py:61` `FDB_CAP` | 20 000 | a column that reaches the cap is treated as an error (`capped_is_error`): the source state is `error`, previous data kept, WARNING logged |
| `services/audit.py:42` `EXPORT_MAX_ROWS` | 100 000 | `X-Netmon-Truncated: true` header on the CSV |
| `assistant/tables.py:30` `EXPORT_MAX_ROWS` | 5 000 | `capped` flag in the export |
| `services/existing_problems.py:46` `MAX_NOTIFY` | 10 000 | `422 too_many_problems` |
| `discovery/targets.py:9-10` `MAX_HOSTS` / `MAX_TARGETS` | 4 096 / 64 | `422` on the scan request |
| `discovery/runner.py:41,771` notify host list / event text | 50 / 20 | "+N more" in the text; the full list is in the scan results |
| `newdev/detector.py:13` `FLOOD_LIMIT` | 20 | "+N more" summary event |
| `ingest/dropped.py` / setting `ingest_dropped_sources_max` | 1 000 | already a setting (1.8.1) |
| `templates/apply.py` entry `max` | per template | `skipped[]` row `max_reached` "N more rows not added" |
| `api/ingest.py:36,38`, `api/syslog_filters.py:27`, `api/newdev.py:26`, `flows/services.py:29`, `kiosk/__init__.py:19`, `chatack/linking.py:20` | 500 rules / 16 addresses / 200 filters / 5000 allowlist / 200 overrides / 20 screens / 3 link codes | `422` when creating one more |
| `ingest/syslog_protect.py:35` `DEDUP_MAX`, rate limit | 20 000 | deduplicated / rate-limited messages are counted and reported (syslog protection page) |
| `flows/decode_sflow.py:21-22` | 1 024 samples / 64 records per datagram | malformed/hostile datagrams counted as `parse_error` |
| `alerts/incidents.py:44` `LIST_CAP`, `alerts/backup_report.py:15` `LIST_CAP` *(2nd pass)* | 200 | `sensors_truncated` / `devices_truncated` (and `count` per reason) in the payload |
| `api/configbackup.py:38-40` `SEARCH_MAX_DEVICES` / `SEARCH_MAX_LINES` / `SEARCH_MAX_DAYS` *(2nd pass)* | 200 devices / 20 lines / 31 days | `truncated` on the result and per device; `422` for a longer range |
| `configbackup/normalize.py:18` `DIFF_MAX_LINES` *(2nd pass)* | 20 000 | the diff text says `truncated`; added / removed counts cover the whole diff |
| `configbackup/session.py:25` `MAX_OUTPUT` *(2nd pass)* | 8 MiB | the backup fails with `too_large` ("The output exceeds 8 MiB"), previous version kept |
| `reports/compute.py:17` `MAX_ON_DEMAND_DAYS`, `reports/data.py:38` `TOP_TALKERS_MAX_DAYS` *(2nd pass)* | 92 / 31 days | `422` for a longer on-demand period; the top-talkers section is `null` (not shown) for a longer period |
| `ingest/limits.py:32` `MAX_FORWARD_TARGETS`, `services/conn_profiles.py:40` `MAX_DISCOVERY_PROFILE_IDS` *(2nd pass)* | 4 / 8 | `422` when configuring one more |
| `api/syslog_filters.py:370`, `services/rule_scope.py:310`, `services/timeline.py`, `api/events.py:167` `LIMIT :lim` *(2nd pass)* | caller's `limit` | the caller asked for N; previews carry `truncated` / `total` |

### Fine as is — (c)

| Location | Value | Reason |
|---|---|---|
| `ingest/limits.py:15-22`, `flows/limits.py:23`, `ingest/forward.py:21` (datagram / frame / varbind sizes, TCP connections) | 64 KiB, 8 KiB, 128 varbinds, 512 / 32 connections | protocol maxima or DoS bounds on unauthenticated network input; anything larger is malformed or hostile |
| `util/bodylimit.py:28`, `cli.py:30` | 2 MiB body, 64 KiB WS frame | DoS bounds on HTTP input; the UI never sends more |
| `util/saferegex.py:31-37`, `ingest/rules.py:15-17`, `api/configbackup.py:41` | 200-char patterns, 8 KiB input | ReDoS protection |
| `auth/*` (`MAX_THREADS`, `GUARD_MAX`, `MAX_PARALLEL`, token / keytab sizes), `*_fails` dict pruning `[:5000]` | — | security bounds (brute-force state, untrusted tokens) |
| `util/egress.py:42` `MAX_ADDRESSES` | 4 | addresses tried per outgoing request; not data |
| `services/xlsx.py:40-44` | Excel limits | the file format's own limits |
| `discovery/probe.py:37,51`, `discovery/options.py:33-34` | 256 connects, 9 / 17 / 4 credential attempts | file descriptors and lock-out safety on foreign devices |
| `discovery/probe.py:121` ifDescr walk `max_rows=200` | 200 | only looks for `pflog0` to classify a FreeBSD box; no user data |
| `templates/library.py:25-27` | 200 files, 256 KiB, nesting 32 | template files on disk; a library this big is a mistake |
| `services/preferences.py:26-32` | 32 KiB, 40 columns, 500 tree entries | per-user UI preferences object |
| `poller/sensor_types.py:474` `VALUE_MAP_MAX` | 32 | value-map entries per sensor (validated, 422) |
| `assistant/*` (prompt / answer / diff / walk sizes, `MAX_EXCHANGES`, tool call caps) | various | LLM context and cost bounds; each is reported in the answer or validated |
| `services/home_map.py:27,29`, `services/timeline.py:31`, `services/notification_log.py:104-106` | text lengths | display text length |
| All `str(...)[:N]` message / name truncations (`poller/checks/*`, `auth/*`, `discovery/*`, `api/*`) | 40–4000 chars | single text fields cut to the column width or to a readable error length; never a list of data |
| `existing_problems.py:48`, `auth/kerberos.py:35`, `templates/apply.py:44` (`MAX_PARALLEL_SENDS`, `MAX_PARALLEL`, `PROBES_PER_DEVICE`) | 8 / 8 / 4 | concurrency, not a size limit |
| `ports/scheduler.py:26` `MAX_JOBS`, `ports/dns.py:27` `MAX_PER_PASS`, `alerts/engine.py:43` `LOG_FLUSH_N`, `alerts/engine.py:923` claim `BATCH` *(2nd pass)* | 4 / 256 / 500 / batch | concurrency and work batching: the rest is done in the next pass, nothing is lost |
| `reports/data.py:297,379,414,437`, `ingest/query.py:303,323,337`, `flows/query.py:30` `SERIES_SPLIT_TOP` *(2nd pass)* | top 20 / top 10 / 8 + other | "top N" sections and charts by design (the title says top N; flows add an "other" series) |
| `ingest/limits.py:30` `LIVE_MAX`, `ingest/pipeline.py:84,167`, `ingest/trap_receiver.py:189`, `flows/worker.py:81`, `flows/service.py:83` (`deque(maxlen=…)`) *(2nd pass)* | 200 / 6 / 200 / 20 / 64 | live-tail and rate / diagnostics windows in memory; the messages themselves are stored in the database |
| `services/auth.py:204` `USER_MAX_WAITING`, `kiosk/__init__.py:20` `FAIL_MAX`, `chatack/telegram_poller.py:35` `PRESS_LIMIT`, `assistant/testconn.py:30` `RATE_LIMIT` *(2nd pass)* | 20 / 30 / 10 / 10 | brute-force and rate limits (429) |
| `alerts/templates.py:125`, `reports/render.py:20`, `assistant/features/notes.py:34` (`TELEGRAM_*`), `alerts/teams.py:23` `MAX_CARD_BYTES` *(2nd pass)* | 4096 chars / 24 KiB | the chat service's own message size limit |
| `reports/scheduler.py:35` `RETRY_MAX`, `services/conn_profiles.py:38` `MAX_GROUP_DEPTH`, `services/security.py:48` `SESSION_MAX_AGE_H_MAX`, `ingest/dropped.py:33` `MAX_SENDERS_LIMIT`, `services/ceilings.py:35` `MAX_VALUE` *(2nd pass)* | 2 / 100 / 720 h / 10 000 / 10 000 000 | retry count, loop guard, upper bounds of settings (validated, 422) |
| `discovery/fingerprint.py:24-27`, `configbackup/drivers.py:90-92`, `configbackup/credentials.py:18`, `configbackup/masking.py:42`, `assistant/certs.py:26`, `api/notification_log.py:19` `MAX_Q`, `api/conn_profiles.py:36`, `services/sessions.py:34-35` *(2nd pass)* | various | untrusted input / text sizes and validation (as the rows above) |
| `ports/read.py:25` `UPLINK_MAC_CAP`, `services/home_map.py:27` `MAX_BACKBONE` *(2nd pass)* | 1 000 / 8 | unused constants (the uplink threshold is the setting `uplink_mac_threshold`); can be removed |
