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

Tests: `backend/tests/test_next_ceilings.py`.

### UI note for the frontend developer

- **Settings page:** three new integer keys in `GET/PUT /api/settings` (admin), range 1–10 000 000:
  `snmp_template_table_max_rows`, `snmp_topology_max_rows`, `snmp_port_table_max_rows` (docs/api.md, "[next]
  Configurable ceilings"). Suggested place: an "Advanced — limits" block on the system settings page, each with the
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
