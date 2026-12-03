# My operations: design proposal (release after 1.8.1)

Status: **contract written** — the binding contract now lives in [api.md § [ops]](../api.md#ops-my-operations),
[data-model.md § [ops]](../data-model.md#ops-my-operations) and [architecture.md § 18](../architecture.md#18-my-operations-ops);
where this proposal differs, those win. Nothing implemented yet. Author: Architect. Code read (read-only) from the `rel-1.8.1`
worktree (`c8c44a9`) and, for the realtime rework, branch `fix-ws-burst` (`57c86f4`). Paths are relative to the
repository root. "(unverified)" marks things I did not check in code.

Owner's request: a permanent top-bar button, like the Azure portal bell. It opens a panel that lists every
long-running operation the current user started: what is running now with its progress, and what finished
recently (success or failure) with a link to the result. The button shows how many operations are running. The
goal: start a discovery scan, go to another screen, and still see that it is running and when it finished.

Already agreed: each user sees only their own operations (admins keep seeing everyone's actions in the audit log
as today). The list is stored on the server with the account, so it survives a refresh and is the same on another
computer.

---

## 1. Inventory: what the user can start today that outlives the request or takes more than a few seconds

Roles in this code are only `admin` and `viewer` (`backend/netmon/migrations/versions/0001_initial.py:24`).
`operator` exists only in the scoped-permissions *design* (`docs/scoped-permissions.md`, not scheduled). In
practice, every long operation below is admin-only, except the browser-native CSV downloads.

### 1a. Already asynchronous: start returns 202, the work runs in the background

| # | Operation (start endpoint) | Where it runs | Server state today | Progress | Cancel | How the user learns the result today |
|---|---|---|---|---|---|---|
| A1 | **Discovery scan**: `POST /api/discovery/scans`, `POST /api/discovery/profiles/{id}/run` (`api/discovery.py:351,319`) | `ScanRunner` task (`discovery/runner.py:285`), one scan at a time | `discovery_scans` row, `created_by` = user id. Counters are written every 1 s (`runner.py:614-640`). A restart sets the row to `failed` "Interrupted by restart" (`runner.py:111`). Only the newest 20 scans are kept (`KEEP_SCANS = 20`, `runner.py:36,714`) | Yes: total/scanned/found/new hosts. `discovery.progress` every 1 s (`runner.py:607`) | Yes: `POST …/scans/{id}/cancel` (`api/discovery.py:399`) | WS `discovery.progress/result/finished` goes to **all admins** (`admin_only`). The Scan page (`/discovery/scans/:id`, `frontend/src/pages/ScanPage.tsx:135`) shows it. A user who leaves the page sees nothing. Scheduled scans also notify channels |
| A2 | **Topology refresh**: `POST /api/topology/refresh` (`api/topology.py:245`) | `TopologyRefresher` task (`topology/refresh.py:181`) | `topology_refreshes` row, `created_by`. Interrupted rows are cleared on the next start (`refresh.py:130`) | Start and finish only. `devices_total/ok/failed`, `links_found` exist only at the end (`refresh.py:195-229`) | No (only shutdown) | `topology.refresh` (all admins). A status line on the Topology page (`frontend/src/pages/TopologyPage.tsx:97-118`) and a "started" toast (`:803`) |
| A3 | **Config backup, several devices**: `POST /api/config-backups/run` (`api/configbackup.py:134`) | `ConfigBackupRunner` queue and workers (`configbackup/runner.py:306,397,536`) | In-memory queue. A `config_backup_runs` row exists **only** with ≥2 devices **and** the run report setting ON (`runner.py:270-304`). The open run in memory has `pending/attempted/failed`. At startup, open runs are ended (`runner.py:358`). The queue is lost on restart | Implicit: `BackupRun.pending/attempted/failed` (`runner.py:315-326`); per-device `config_backup.update` frames | No | 202 with `{queued}`. Per-device status on the Config backups page (`frontend/src/pages/ConfigBackupsPage.tsx:387`). A "backup run report" goes to notification channels when enabled |
| A4 | **Config backup, one device**: `POST /api/devices/{id}/config/backup` (`api/configbackup.py:336`) | same runner, `run_now` | In memory only | `config_backup.update` with `running` (`runner.py:1033`) | No | The device's Config tab |
| A5 | **Port/ARP inventory refresh**: `POST /api/devices/{id}/ports/refresh` (`api/ports.py:273`) | `rt.ports.refresh` (ports scheduler) | In memory only | No. `ports.updated` at the end goes to **every** socket (`ports/runner.py:270`) | No | A spinner on the Ports tab "until ports.updated or 90 s" (`frontend/src/components/ports/PortsTab.tsx:129`). Leaving the tab loses it |
| A6 | **Report run / preview / resend**: `POST /api/reports/{id}/run`, `/api/reports/preview`, `/api/reports/runs/{id}/resend` (`api/reports.py:507,535,389`) | `ReportService` task (`reports/scheduler.py:354,535`) | `report_runs` row. `created_by` is a **username** string, not an id (`scheduler.py:327`) | No | No | `report.run` to **every** socket (`scheduler.py:353,503`). The Reports list and run page (`/reports/runs/:id`) |
| A7 | **Syslog filter cleanup**: `POST /api/syslog-filters/{id}/cleanup` (`api/syslog_filters.py:299`) | `rt.spawn(syslog_cleanup.run…)` (`ingest/syslog_cleanup.py:71`) | **A dict in memory** (`rt.ingest.cleanup`). Lost on restart, with no record that it was interrupted | Yes: `deleted` of `expected`, polled with `GET /api/syslog-filters/cleanup` | No | The filter screen polls |
| A8 | **AI template walk**: `POST /api/assistant/template-drafts/walks` (`api/assistant_features.py:326`) | `assistant/features/templates.py:347` | `assistant_snmp_walks` row, `requested_by`. Running rows are set to cancelled at start (`templates.py:237`) | Per subtree. Sent **only to the user** (`send_to_user`, `templates.py:823-825`) | Yes (`…/walks/{id}/cancel`) | The template-draft dialog |
| A9 | **AI syslog digest run**: `POST /api/assistant/digests/{day}/run` (`api/assistant_features.py:286`) | digest task (`assistant/features/digest.py:228`) | Digest row (unverified columns) | No | No | `digest.ready` (all admins, `digest.py:330`); Digest page |
| A10 | **AI incident summary**: `POST /api/incidents/{id}/summarize` (`api/assistant_features.py:154`) | correlation task (`correlate.py:568`) | `assistant_incidents.ai_summaries` | No | No | `incident.update` (all admins) |
| A11 | **Assistant chat question**: `POST /api/assistant/ask` (`api/assistant_chat.py:93`) | agent run (`assistant/agent.py:575`) | message row with a status | Streaming, per user | Yes (`…/messages/{id}/cancel`, `:128`) | Its own chat UI |

### 1b. Synchronous: the work runs inside the HTTP request and the answer carries the result

If the user navigates away, the server most likely still finishes (Starlette does not cancel a normal endpoint
when the client disconnects: **unverified** for our stack and proxies). But the result shown to the user is lost.

| # | Operation | Size / time today | Notes |
|---|---|---|---|
| S1 | **Discovery import** `POST /api/discovery/scans/{id}/import` (`api/discovery.py:489`) | Up to 256 items (`schemas/__init__.py:952`). 8 at a time, time budget 90 s (`NETMON_IMPORT_BUDGET_S`, `discovery/importer.py:27-30`) | The most likely "long and lost" case after the scan itself. Records `discovery.import` in the audit log |
| S2 | **Bulk sensor actions** `bulk-impact / bulk-severity / bulk-event-noise / bulk-delete` (`api/sensors.py:471,511,546,585`) | Up to **1000** ids, a hard-coded ceiling (`schemas/__init__.py:381-398`, `schemas/noise.py:75`). One transaction, one audit row per sensor | Fast at 1000. The ceiling breaks the any-size rule (see § 5) |
| S3 | **Tree move** `POST /api/tree/move` (`api/groups.py:397`) | Up to 5000 devices and 1000 groups (`schemas/__init__.py:205-206`). Advisory lock | Usually fast |
| S4 | **Apply template** `POST /api/devices/{id}/apply-template` (`api/templates.py:43`) | SNMP, waits up to `REFRESH_WAIT_S = 20` (`templates/selection.py:31`) | |
| S5 | **Run check now / test sensor** `POST /api/sensors/{id}/run`, `/api/sensors/test` (`api/sensors.py:806,755`) | One check; the test timeout is 60 s | Too short and too interactive for the panel |
| S6 | **Existing problems: summary/notify** `POST /api/alert-rules/{id}/existing-problems` (`api/alerting.py:718`) | Can send many messages. Idempotent by `request_id` | |
| S7 | **Client-side bulk loops**: add many SNMP interface or disk sensors (`frontend/src/components/SensorForms.tsx:311,702`, one `POST /api/sensors` per item with `Promise.allSettled`); enable several event rules one at a time (`frontend/src/components/features/FeatureToggle.tsx:137`) | N requests from the browser | Unmounting or leaving can lose the result toast. Closing the tab stops the loop part-way, and nothing records how far it got |

### 1c. Downloads and things that are not user operations in the app

| # | Item | Notes |
|---|---|---|
| D1 | Exports: audit CSV (`api/audit.py:59`, ≤ `EXPORT_MAX_ROWS = 100000`, `services/audit.py:42`); config ZIP (`api/configbackup.py:274`, ≤ `EXPORT_MAX_DEVICES = 2000` hard-coded, `:43`, built fully in memory); ports CSV (`api/ports.py:156`); assistant tables xlsx/csv (`api/assistant_export.py:138,226`, ≤ 5000 rows, `assistant/tables.py:30`) | All are native browser downloads (`<a download>`, e.g. `AuditPage.tsx:212`, `ConfigBackupsPage.tsx:440`). The browser's own download list already tracks them. **No Excel import exists** in the product |
| D2 | Re-masking stored config versions (1.8.1) | Started by the system at startup (`configbackup/runner.py:136`), not by a user |
| D3 | Database backup/restore | Ops shell scripts only (`deploy/production/ops/backup.sh`, `restore.sh`, systemd timer). Not in the UI |
| D4 | Secrets rekey | CLI only (`backend/netmon/cli.py:188`) |
| D5 | Scheduled work: scheduled discovery, nightly config backups, scheduled reports, topology schedule, digests | Not started by a user. See decision Q4 |
| D6 | Template library reload, new-device learning restart, sensor clear | Instant |

---

## 2. Proposed model

### 2.1 One generic record: `operations`

A plain PostgreSQL table, not a hypertable (it is small and works the same with or without TimescaleDB).

```
operations
  id              bigserial PK
  user_id         int NOT NULL REFERENCES users(id) ON DELETE CASCADE   -- owner (who started it)
  kind            text NOT NULL        -- 'discovery.scan', 'topology.refresh', 'config_backup.run', ...
  params          jsonb NOT NULL '{}'  -- whitelisted, non-secret values for the localized title/summary
                                       --   e.g. {"profile_name":"HQ","hosts":254}; never targets' credentials
  target_type     text NULL            -- 'device' | 'group' | 'discovery_profile' | 'report' | ...
  target_id       bigint NULL
  target_name     text NULL            -- name snapshot at start (the target may be renamed or deleted)
  state           text NOT NULL CHECK (state IN
                    ('queued','running','succeeded','partial','failed','cancelled','interrupted'))
  progress_done   bigint NOT NULL DEFAULT 0
  progress_total  bigint NULL          -- NULL = indeterminate (spinner, no %)
  progress_unit   text NULL            -- 'hosts' | 'devices' | 'rows' | 'items' | 'subtrees'
  counters        jsonb NOT NULL '{}'  -- kind-specific summary: {"found":34,"new":5}, {"failed":2}
  failures        jsonb NOT NULL '[]'  -- per-item failure details, bounded by a setting (§ 5)
  failures_total  bigint NOT NULL DEFAULT 0   -- exact count, even when `failures` is truncated
  result_type     text NULL            -- 'discovery_scan' | 'topology_refresh' | 'report_run' | 'device' | ...
  result_id       bigint NULL          -- the UI builds the link from (result_type, result_id)
  source_type     text NULL            -- the subsystem row this mirrors, e.g. 'discovery_scan'
  source_id       bigint NULL          --   (often the same as result_*)
  error           text NULL            -- sanitized, ≤ 1000 chars (§ 3.5)
  cancellable     boolean NOT NULL DEFAULT false
  cancel_requested_at timestamptz NULL
  created_at      timestamptz NOT NULL DEFAULT now()
  started_at      timestamptz NULL
  updated_at      timestamptz NOT NULL DEFAULT now()
  finished_at     timestamptz NULL     -- NULL while queued/running
  seen_at         timestamptz NULL     -- the owner saw it finished (clears the "unseen" dot)
  dismissed_at    timestamptz NULL     -- hidden from the panel by the owner (kept until retention)

  INDEX (user_id, finished_at DESC NULLS FIRST, id DESC)        -- panel and history pages
  INDEX (finished_at) WHERE finished_at IS NOT NULL             -- retention
  INDEX (id) WHERE finished_at IS NULL                          -- startup sweep, "running" counts
  UNIQUE (source_type, source_id, user_id) WHERE source_type IS NOT NULL
```

Why store `(result_type, result_id)` and not a URL: routes belong to the frontend, and the link text is
localized. The API adds `result.available` (see § 3.1) so a link to a pruned scan is shown as "result no longer
kept" and never leads to a 404.

`partial` means the work finished with some items failed (backup run 40/42, import 250/256). The panel shows it
as a warning, not as success. `interrupted` means the server restarted while the operation was running. It is
kept separate from `failed` so that "the server restarted" never reads as "your scan was bad".

### 2.2 Backend service: `netmon/services/operations.py` (`rt.operations`)

A small registry in memory, plus the table:

```python
op = await rt.operations.start(user_id, "discovery.scan", target=..., params={...},
                               total=len(hosts), unit="hosts",
                               cancel=lambda: runner.cancel(scan_id),   # None = not cancellable
                               source=("discovery_scan", scan_id))
op.progress(done, total=None, counters=None)   # sync, O(1): only marks the op dirty
op.fail_item(label, reason)                    # bounded detail + exact count (§ 5)
await op.finish("succeeded" | "partial" | "failed" | "cancelled", result=(...), error=None)
```

- `start` inserts the row (state `running`, or `queued` for the backup queue) and sends one `operation.update`.
- `progress` only changes memory. A **flush loop** writes all dirty operations in one batched
  `UPDATE … FROM (VALUES …)` every `operations_flush_interval_s`. A WS frame per operation goes out at most every
  `operations_frame_interval_ms`. A state change always flushes and sends at once.
- `finish` writes the final row at once (with retry, like `topology/refresh.py:210-215`). The final write is
  never cancelled.
- `rt.operations` is a component in the feature manager (`services/features.py`). When the feature is OFF,
  `start` returns a no-op handle, so call sites never branch.

### 2.3 How each existing operation reports, with minimal change

The route handler knows the user (`user.id`). It creates the operation right after the subsystem accepts the
work, and passes the handle into the subsystem, or registers it against the subsystem's id. Changes per
subsystem:

| Kind | Start (route) | Progress hook | Finish hook | Cancel | Change size |
|---|---|---|---|---|---|
| `discovery.scan` (A1) | `api/discovery.py:319,351` after `runner.start` | `ScanRunner._publish_progress` (`runner.py:607`): one extra line. The scan keeps an optional `op` field | `_finish` (`runner.py:643`) | maps to `runner.cancel` | S |
| `discovery.import` (S1) | wrap `import_results` in `api/discovery.py:489` | per item imported (importer loop) | end of handler. `partial` when `errors` ≠ ∅ | no (90 s budget) | S |
| `topology.refresh` (A2) | `api/topology.py:245` | **new**: `devices_ok+failed / devices_total` from `refresh()` (`refresh.py`). Indeterminate until the device list is known | `_run` end (`refresh.py:229`) | no (v1) | S–M |
| `config_backup.run` (A3, A4) | `api/configbackup.py:134,336` | **new** small tracker: the set of device ids for this op. `_attempted` (`runner.py:315`) already sees each attempt; it does not depend on `BackupRun`, which exists only with ≥2 devices and the report ON | when the set is empty, or when the runner stops (`_stop_tasks`: `interrupted`) | v1: no. Later: drop the op's devices that are still queued | M |
| `ports.refresh` (A5) | `api/ports.py:273` | indeterminate | where `ports.updated` is sent (`ports/runner.py:270`) | no | S |
| `report.run`, `report.preview`, `report.resend` (A6) | `api/reports.py:507,535,389` | indeterminate | `ReportService._finish` (`scheduler.py:414,503`). `partial` = some deliveries failed | no | S |
| `syslog.cleanup` (A7) | `api/syslog_filters.py:299` | `job["deleted"]` updates (`syslog_cleanup.py:108`): `progress(deleted, expected)` | end of `run` | no (v1) | S. As a side effect the job becomes visible after a restart (as `interrupted`) |
| `assistant.template_walk` (A8) | `api/assistant_features.py:326` | per subtree (already sent with `send_to_user`) | walk end | maps to `cancel_walk` | S |
| `assistant.digest`, `assistant.incident_summary` (A9, A10) | their routes | indeterminate | `digest.ready` / summary written | no | S |

An alternative I **reject**: an adapter that listens to `hub.listeners` and turns existing WS frames into
operation updates, with zero changes in the subsystems. It ties the feature to the wire format, which the
ws-burst rework is changing. Some frames carry no id to match (`ports.updated` per device, `report.run` for every
socket). And frames can be dropped under load. Explicit calls are a few lines per subsystem.

### 2.4 What survives a server restart

- **The rows survive.** At startup, before the subsystems start, one statement runs:
  `UPDATE operations SET state='interrupted', finished_at=now(), error=NULL WHERE finished_at IS NULL`.
  This matches the existing per-subsystem sweeps (`discovery/runner.py:111`, `topology/refresh.py:130`,
  `configbackup/runner.py:358`). The UI shows "Stopped by a server restart" (localized) and the same result
  link (a partial discovery scan is still viewable).
- **No automatic resume in v1.** None of the subsystems can resume today, and a silent resume would surprise the
  user. The finished card offers **"Run again"** only where re-running is idempotent and the start parameters
  are already stored (discovery profile run, topology refresh, report run). Decision Q2 covers the scope.
- Live progress between flushes (at most `operations_flush_interval_s`) is lost in a crash. The final state is
  never lost.

### 2.5 Retention (all settings, code defaults, no rows)

| Setting | Default | Range | Reason |
|---|---|---|---|
| `operations_retention_days` | 30 | 1–3650 | Finished operations are deleted after this many days, in the existing retention loop (`services/retention.py`), in batches. 30 matches `notification_log_retention_days` |
| `operations_flush_interval_s` | 2 | 1–60 | How often live progress is written to the database. It sets how much progress a crash loses |
| `operations_frame_interval_ms` | 500 | 100–10000 | The fastest rate of progress frames per operation |
| `operations_failure_details_max` | 1000 | 0–1 000 000 | How many per-item failures are stored with their text. The count is always exact. Above the limit the UI says "showing 1000 of 4210 failures" |

Running operations are never deleted by retention. **Dismiss** and **Clear finished** in the panel only set
`dismissed_at`; the row stays until retention removes it. The audit log is unaffected.

### 2.6 Migration

One migration, **provisionally `0031_operations`**: `main` ends at 0027, and `rel-1.8.1` uses 0028–0030
(`0028_security_181`, `0029_config_mask_rev`, `0030_dropped_sources`). `fix-ws-burst` adds no migration
(checked with `git diff --stat`). The migration creates the table and its indexes; it is idempotent and has a
`downgrade()` that drops the table, like the house style in `0022_user_preferences.py`. Settings and preferences
need no migration (code defaults, and the whitelist in `services/preferences.py`). Renumber at merge time.

---

## 3. API and realtime contract (sketch for `docs/api.md`)

All endpoints need an authenticated user (`Viewer` dependency: any role). They act **only on the caller's own
rows**. Another user's id returns **404** (not 403), so ids cannot be enumerated. A disabled feature returns
`409 feature_disabled` with `details: [{"feature":"operations"}]`, as every toggle does. API-token callers: an
operation started with a token belongs to the token's user, so it appears in that user's panel and the token can
read it.

### 3.1 Endpoints

```
GET  /api/operations?view=active|finished|all&cursor=<opaque>&limit=50
     -> {"items":[Operation], "next_cursor": str|null,
         "summary":{"running":2,"queued":0,"unseen_finished":1,"unseen_failed":1}}
     # active = queued+running (newest first); finished = not dismissed, by finished_at DESC.
     # limit is the page size (setting-free: paging, not a ceiling).
GET  /api/operations/summary            -> {"running":..,"queued":..,"unseen_finished":..,"unseen_failed":..}
GET  /api/operations/{id}               -> Operation (with failures[])
POST /api/operations/{id}/cancel        -> 202 Operation | 409 not_cancellable | 409 already_finished
     # also re-checks that the caller still has the permission needed to start this kind (admin for all today)
POST /api/operations/seen   {"up_to": <id>} | {"ids":[..]}      -> {"summary":{...}}
POST /api/operations/dismiss {"ids":[..]} | {"finished": true}   -> {"summary":{...}}
GET  /api/operations/history?state=&kind=&since=&until=&cursor= -> full own history incl. dismissed (history page)
```

`Operation`:

```json
{
  "id": 812, "kind": "discovery.scan",
  "params": {"profile_name": "HQ", "hosts": 254},
  "target": {"type": "discovery_profile", "id": 4, "name": "HQ"},
  "state": "running",
  "progress": {"done": 120, "total": 254, "unit": "hosts"},
  "counters": {"found": 31, "new": 4},
  "failures_total": 0,
  "result": {"type": "discovery_scan", "id": 57, "available": true},
  "error": null,
  "cancellable": true, "cancel_requested": false,
  "created_at": "...", "started_at": "...", "updated_at": "...", "finished_at": null,
  "seen": false
}
```

`result.available` is computed per page with one batched existence query per `result_type`, never per row
(scans are pruned to 20, report runs have their own retention, devices can be deleted). If the caller's
current role cannot open the result (for example an admin who was demoted to viewer), `available` is `false`
and `"reason":"forbidden"` is added. The row itself stays visible to its owner.

### 3.2 WebSocket frames (owner only, through `Hub.send_to_user`)

| type | data | When |
|---|---|---|
| `operation.update` | `{"operation": Operation (without failures), "summary": Summary \| null}` | On start, every state change (with `summary`), and progress throttled to `operations_frame_interval_ms` (with `summary: null`, so the server does not count on every tick) |
| `operation.removed` | `{"ids":[..], "summary": Summary}` | Dismiss, clear, seen, or retention, so the user's other browsers stay in sync |

- `send_to_user` already exists (`backend/netmon/realtime/hub.py:107`, kept on `fix-ws-burst`). It reaches every
  socket of that user, so two tabs and two computers both update.
- **Fit with `fix-ws-burst`:** add `"operation.update": "id"` to `COALESCE_KEYS` (the key is
  `data.operation.id`, so the coalescing key function needs that one nested lookup, or the frame carries a
  top-level `id`. I recommend the top-level `id` in the frame data: `{"id":812,"operation":{…}}`, so the
  existing `Frame` code works unchanged). State frames then replace each other in a slow socket's outbox. A
  finish frame never overtakes an earlier event (the branch already guarantees this). On `resync`, and after a
  reconnect, the client refetches `GET /api/operations?view=active` and `/summary`. Add both to the refetch
  list in `frontend/src/hooks/live.tsx` (and in `liveResync.ts` on the branch).
- The existing frames (`discovery.progress`, `topology.refresh`, …) are **unchanged**. Screens keep using them.

### 3.3 Permissions

- Read, dismiss, seen: owner only, any role.
- Cancel: owner **and** the permission the kind needs today (admin for every kind in § 1). With scoped
  permissions later, "the permission over the target", checked per kind by a function in the registry.
- Admins get **no** endpoint to see other users' operations (owner decision). Their view is the audit log.
- The feature toggle is admin-only (Settings → Features), like every toggle.

### 3.4 Relation to the audit log

- Operations are **not** audit records, and the audit log is **not** changed. The start actions keep the audit
  rows they write today (`discovery_scan.ssh`, `discovery.import`, `config.backup_all`, `report.run`,
  `report.resend`, `syslog_filter.cleanup`, …). The `audit` feature itself can be OFF; operations do not depend
  on it.
- A cancel from the panel calls the same code path as the existing cancel endpoint, so it audits exactly what
  that endpoint audits today (whether discovery cancel writes an audit row: **unverified**).
- Seen, dismiss and clear are UI state and are not audited.

### 3.5 No secrets

- `params` is a **whitelist per kind** (names, counts, a period), defined next to the kind. Never discovery
  targets' credentials, SNMP communities, SSH data, channel URLs, or e-mail addresses of report recipients
  (counts only).
- `error` passes a sanitizer (truncate to 1000 chars; drop anything that looks like `key=value` secrets or
  URLs with userinfo). The existing subsystem error strings are already shown in today's UI; the sanitizer is
  defence in depth. QA adds a test that every kind's `params` keys are in its whitelist.
- Logs: one INFO line per finish (`operation 812 discovery.scan succeeded`), with no params.

---

## 4. UI sketch

### 4.1 Top-bar button

- In `frontend/src/components/shell/TopBar.tsx`, between `QuickSearch` and `LanguageSwitcher` (about line 210),
  the same `ROUND` 36 px style. Shown only when the feature is ON.
- **Icon:** not a bell (decision Q5). In a monitoring product a bell reads as "alerts". I propose an
  "activity / stacked progress" glyph. Name: **"My operations" / "הפעולות שלי"**.
- **Badge:** the number of running and queued operations (a `num` span, LTR digits, "99+" only visually; the
  accessible name carries the exact number). With 0 running but unseen finished operations: a small dot, red if
  any of them failed, neutral otherwise. While something runs, a thin ring animates around the icon (static
  under `prefers-reduced-motion`).
- Accessible name: "My operations, 2 running, 1 finished not seen". `aria-haspopup="dialog"`, `aria-expanded`,
  `aria-controls`.

### 4.2 Panel

A popover anchored at the inline end, like `QuickSearch` (380 px). Below `sm` it is a full-width sheet under
the top bar, with a close button and at most the full height. Sections:

1. **Running** (newest first): localized title from `kind` + `params` ("Discovery scan: HQ"), target name, a
   progress bar (`role="progressbar"`, `aria-valuenow/max`; indeterminate when `total` is null), "120 of 254
   hosts", elapsed time, **Cancel** (only if `cancellable`; asks for confirmation; disabled after it is pressed,
   showing "Cancelling…"), **Open** (link to the live screen, e.g. the scan page).
2. **Finished** (not dismissed, newest first, paged with "Load more"): state icon plus text (Succeeded /
   Finished with problems / Failed / Cancelled / Stopped by a server restart), finish time (relative, absolute
   in `title`), a summary line from `counters` ("31 found, 4 new"), the error (expandable, `dir="auto"`, since
   device texts are often English in a Hebrew UI), **Open result**, or "Result no longer kept" when
   `available: false`, **Run again** where offered, and **Dismiss (×)**.
3. **Footer:** "Clear finished" and "Show all" → a new page `/operations` (own full history: paged table,
   filters by state and kind and time, including dismissed rows, and the failure details of an operation).

- **Seen:** opening the panel marks the visible finished rows as seen (`POST /seen {up_to}`), which clears the dot.
- **Empty state:** "Nothing here yet. Long tasks you start, such as discovery scans, config backups, topology
  refreshes and reports, appear here, so you can keep working on other screens." With the panel open, a
  disconnected socket shows "Live updates paused, reconnecting…" (from `useLiveState`) and the last known values.
- **Loading and error:** a skeleton for 2 rows. A failed fetch shows an inline retry.
- **RTL:** logical properties only (`start/end`, `ps/pe`). The progress bar fills from the inline start. Numbers,
  IPs and host names are LTR spans. The sheet slides from the inline end (same remount-on-direction trick as
  `MenuPanel` in `Layout.tsx:187-200`). All strings go under `operations.*` in `en.json` and `he.json`, with
  plural forms.
- **Keyboard and focus:** Esc closes and returns focus to the button. Tab order: sections, then footer. The
  phone sheet traps focus while open. An `aria-live="polite"` region announces finishes ("Discovery scan
  finished: 4 new hosts"), at most one announcement per 2 s, merged.

### 4.3 Completion toast (user preference)

- Preference `operations.toast`: `"all" | "failures" | "off"`, default `"all"` (decision Q6). It uses the
  existing `ToastProvider` (`frontend/src/components/toast.tsx`) with an "Open result" action.
- It is not shown when the user is already on that operation's own screen (the scan page of that scan, the
  run page of that report), because that screen already shows the result. Preference
  `operations.toast_on_own_screen`: `false` by default, for users who want it anyway.
- Preference `operations.button` (`true`): a user may hide the button and keep only toasts. The `/operations`
  page stays reachable from the account menu.
- All of these are account preferences (`services/preferences.py` whitelist, `useAccountPref`), so they follow
  the user to every computer.

### 4.4 Existing per-screen indicators

They are **kept unchanged** in v1: the Scan page progress, the Topology status line and its "started" toast,
the Ports tab spinner, the Reports run list, the Config backups statuses, and the syslog cleanup progress. The
panel adds to them and replaces nothing. A later cleanup could feed some of them from the operation record, for
example the Ports tab "90 s timeout" spinner, which becomes exact with the operation's state. That is not part
of this feature.

---

## 5. Scale

- **One operation per user action, never per item.** "Back up 4000 devices" is one row with
  `progress_total = 4000`, and `counters.failed` is an exact count. Per-item failure text is stored up to
  `operations_failure_details_max`, with `failures_total` always exact. The UI states the truncation, so data is
  never dropped silently.
- **Cost per progress update:** setting an integer in memory, O(1). Database: one batched UPDATE for **all**
  dirty operations every `operations_flush_interval_s`, whatever the item rate. WebSocket: at most one frame per
  operation per `operations_frame_interval_ms`, only to the owner's sockets. `send_to_user` scans the socket set,
  O(sockets), as it already does for the assistant. On `fix-ws-burst` the frames coalesce in a slow socket's
  outbox, so a burst of updates costs one slot per operation. The discovery runner already flushes every 1 s,
  so its cost does not grow.
- **Summary counts** are computed only on state changes (one indexed count per change), not on progress ticks.
- **Many users:** cost grows with the number of active operations, not with users or items. Retention deletes
  in batches inside the existing retention loop.
- **Future process roles** (`docs/roadmap.md:352-357`: a separate background-jobs role later): the table is the
  source of truth and the API reads it, so the panel works when the work runs in another process. Live frames
  across processes would then need `LISTEN/NOTIFY` or similar. That is out of scope; the design does not block it.
- **Related any-size debts this feature exposes** (reported, not part of this change): the hard-coded
  `KEEP_SCANS = 20` (`discovery/runner.py:36`) makes "Open result" go stale quickly;
  `EXPORT_MAX_DEVICES = 2000` (`api/configbackup.py:43`), the bulk sensor cap of 1000
  (`schemas/__init__.py:381-398`) and the import cap of 256 (`:952`) are ceilings that are not settings. Moving
  bulk actions onto operations (Q2 option c) is the natural way to lift them.

---

## 6. Open decisions for the owner (by importance)

1. **Q1. Toggle.** This is a **new separate feature** (a new button, panel, page, table and API), not an
   improvement to an existing screen. Options: (a) behind a new toggle `operations`, **OFF by default**, and
   nothing is recorded while it is OFF; (b) the same toggle, but always record (so turning it ON shows recent
   history at once); (c) no toggle. **Recommend (a)**, per the standing rule. "OFF means nothing changes" is the
   simplest promise.
2. **Q2. Which operations in the first version?** (a) only the already-asynchronous ones (A1–A10); (b) (a) plus
   the discovery import as a tracked operation (S1); (c) (b) plus moving the synchronous bulk actions and the
   browser loops (S2, S3, S7) to server-side operations and turning their caps into settings. **Recommend (b)
   now and (c) as the next item.** (c) changes the behaviour of several screens and deserves its own review.
3. **Q3. Assistant chat questions (A11) in the panel?** (a) no, the chat has its own live UI and cancel; (b)
   yes. **Recommend (a).** Template walks, digests and incident summaries are included.
4. **Q4. Scheduled and automatic runs** (scheduled discovery, nightly backups, scheduled reports, re-mask).
   (a) never: the panel is "what I started"; (b) an optional per-user preference for admins, "also show
   scheduled runs". **Recommend (a) in v1.** It matches the owner's wording; (b) can come later.
5. **Q5. Button icon and name.** (a) a bell, as in Azure; (b) a distinct "activity" icon named "My operations".
   **Recommend (b).** In a monitoring tool a bell means alerts, and a later alerts bell would collide with it.
6. **Q6. Completion toast default.** (a) all; (b) failures only; (c) off. In every case it is a per-user
   preference, and it is suppressed on the operation's own screen. **Recommend (a).**
7. **Q7. Retention default** for finished operations: 7, 30 or 90 days (a setting in any case). **Recommend
   30.**
8. **Q8. Exports.** (a) keep the native browser downloads outside the panel; (b) a new "background export" that
   builds the file on the server, stores it, and links it from the panel (needs file storage and its own
   retention, and lifts the 100 000 / 2000 / 5000 caps). **Recommend (a) now and (b) as a separate later
   feature.**

Smaller decisions, where I will use my recommendation unless told otherwise: restart → `interrupted` with no
auto-resume; "Run again" only for profile scans, topology and reports; no cancel added to kinds that lack it
today (topology, reports, backup queue, syslog cleanup) in v1.

---

## 7. Work breakdown and risks

### Backend (about 9–10 days)

- Migration, `services/operations.py` (registry, flush loop, throttled frames, startup sweep, retention hook,
  sanitizer, per-kind whitelist and permission table), the feature toggle and the settings: 3 d.
- API (`api/operations.py`), WS frames, `result.available` batch checks: 1.5 d.
- Integrations: discovery scan and import 1 d; topology (with new mid-run progress) 0.5 d; config backup tracker
  1 d; ports 0.5 d; reports (run, preview, resend) 0.5 d; syslog cleanup 0.5 d; assistant walk, digest and
  summary 0.5 d.
- On `fix-ws-burst`: the coalescing key and adding the operations queries to the resync refetch (0.25 d, after
  that branch merges).
- Docs: `api.md`, `data-model.md`, an `architecture.md` section, and release notes (en + he summary): 1 d.

### Frontend (about 6–7 days)

- Button, badge, ring, panel (desktop popover and phone sheet), states, empty and error states, RTL, i18n en/he:
  3 d.
- `/operations` history page with filters and failure details: 1.5 d.
- Live cache (`liveCache.ts` handlers, reconnect/resync refetch), toast logic and preferences, the
  feature-toggle entry: 1 d.
- Unit and component tests (badge counts, coalesced updates, suppress-on-own-screen, a11y labels): 1.5 d.

### QA (about 4 days)

- Each kind end to end: start, leave the screen, watch the panel, finish, open the result.
- Restart in the middle (`interrupted`); two browsers and two users (isolation, 404 on another user's id);
  admin demoted (link hidden).
- Feature OFF → ON (nothing recorded while OFF); RTL Hebrew; 390 px phone; keyboard and screen reader.
- Scale: a 4000-device backup run as one operation; 200 concurrent operations; a slow-socket burst on
  `fix-ws-burst` (coalescing, resync).
- A security check that no secret appears in params, errors, frames or logs.

**Estimated size: M–L, about 4 person-weeks** (backend ~2, frontend ~1.5, QA ~1, some in parallel). Q2
option (c) adds about 1.5–2 weeks.

### Risks

| Risk | Mitigation |
|---|---|
| Two sources of truth (the subsystem row and the operation row) disagree (for example a final write fails) | The operation mirrors the source and is finished in the same code path. The startup sweep marks leftovers `interrupted`. A QA test per kind |
| Result links go stale (scans pruned at 20) | `result.available`, and the separate any-size fix for `KEEP_SCANS` |
| Secret leakage through params or error text | A per-kind whitelist, a sanitizer, a test over all kinds |
| WS volume or order problems | Throttling, owner-only frames, `fix-ws-burst` coalescing; merge after that branch |
| The config backup runner has no per-request identity (the queue merges devices from several triggers) | A dedicated per-operation device set, fed by `_attempted`. When two users queue the same device, both operations see the one attempt |
| Confusion with alerts | Not a bell icon, a clear name (Q5) |
| A later process split (the background-jobs role) | The table is the source of truth; cross-process realtime is a known follow-up |
| Synchronous imports (S1) still block the request; the tracked operation shows it, but "leaving the page" relies on the server finishing without the client (unverified) | Verify in QA. If not guaranteed, move the import to a background task (small: it already has its own transactions) |

---

## Owner decisions (binding; they override the recommendations above)

1. No toggle: the button is always on.
2. Everything ships in one release: (a) the operations that already run in the background plus the
   discovery import; (b) bulk sensor actions, tree move, apply template, existing-problems notify and
   the browser-side loops (add many interface/disk sensors, enable several event rules) move to
   server-side operations, and their hard-coded ceilings become settings with a stated reason;
   (c) exports become server-side background exports with a download link in the panel, their
   ceilings as settings.
3. Assistant chat questions are not shown. The AI template walk is.
4. Only operations the user started themselves. A per-user account preference "also show scheduled
   runs I configured", OFF by default, is included pending the owner's confirmation; design it so it
   can be dropped cleanly.
5. Activity icon (not a bell); name "הפעולות שלי" / "My operations".
6. Completion toast: per-user preference, default every completion; not shown on the operation's own
   screen.
7. Retention of finished operations: a setting, default 30 days.

Already agreed: each user sees only their own operations; state lives in the account; the audit log
is unchanged. The person-week estimates above are human-team sizes, not schedule.
