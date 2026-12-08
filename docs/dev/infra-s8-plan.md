# [infra-S8] Custom script sensor — task breakdown

Architect, 2026-12-04. The contract is written (**S8-AR0, done**): architecture § IT.13, data-model / api §
[infra-S8]. The network lead approved this plan (OFF by default) on 2026-12-04 with seven conditions, folded in below
as **NL-5…NL-10** and into the contract (IT.13.10). A correction goes into the contract first.

Design basis:
- infra-monitoring.md:
  - **§ 4.11** (variants L / R, trust boundary, contract, limits, sandbox, integrity, controls);
  - **D11 (Q11)**, the binding decision of 2026-12-02 (below, not widened by anything in this plan);
  - § 8.8 row "Custom script sensors" (OFF; a changed file stops until re-approved), § 9.1 row
    `feature_custom_scripts_enabled` (OFF = script sensors `unknown` "feature off"; files and approvals kept);
  - roadmap S8 row (depends on F0; tests: Nagios / JSON parsing, limits, masking, runner isolation; stop: the owner's
    engineer tries his scripts).
- The network lead's NL conditions (table below): NL-1…NL-3 carried over from S5–S7 and adapted; **NL-4 cannot be
  carried over** (see "The one exception") and is replaced by **NL-4′**; **NL-S** is new; both **accepted** by the lead
  on 2026-12-04, together with the conditions NL-5…NL-10 of the plan approval.
- The existing code: sensor types and the poller's unscheduled list (`poller/sensor_types.py`, `poller/scheduler.py`),
  the binding-only guards in `api/sensors.py`, the infra writer (`infra/collector/writer.py`), features
  (`services/features.py`: `FEATURES`, `INFRA_FEATURES`, `NON_AREA_FEATURES`, `FEATURE_REQUIRES`), audit
  (`services/audit.py`, a no-op while the `audit` feature is OFF), sealing (`infra/credentials.py`), and the three
  installers in `deploy/`.

Owner items **41–56** in `docs/dev/infra-pending-owner.md` (56, the runner's network, added by the lead). Build behind
their provisional defaults: settings, a code constant or a deployment default, all reversible without a migration.

Roles: **B1**, **B2**, **FE**, **QA**, **DevOps**, **AR**. Sizes S / M / L.

## D11 — the approved form (binding; nothing below widens it)

| D11 says | How S8 holds it |
|---|---|
| files placed by an **OS administrator** in a directory the application **cannot write** | the directory path is **not** a web setting (only an environment variable of the runner, set by the installer); the app has no write path to it (Docker: not mounted in the app container; native: root / Administrators-owned); the runner's self-test refuses to serve when the directory is writable by the app's identity or by the runner itself |
| run **locally** under a **separate runner identity** | a separate process (`python -I -m netmon.scriptrunner`) with its own identity (Docker sidecar UID 10002; systemd `DynamicUser=`; Windows virtual account `NT SERVICE\NetMonScriptRunner`), no access to the data directory, `secret.key` or the database; the app checks the runner's identity over the socket and refuses a runner that is itself or can read the data directory |
| **OFF** by default | feature `custom_scripts` OFF, also after an upgrade; the runner is installed but not started on all three platforms (owner item 41) |
| **admin only** | every endpoint `Admin` (system administrator); scoped administrators (later) cannot create or approve |
| **audited** (file name, hash, parameters; never secret values) | audit actions below; enabling needs the `audit` feature ON (owner item 42), because `audit.record` is a no-op while it is OFF |
| **Nagios-plugin-compatible** contract (JSON also accepted, § 4.11 (3)) | `infra/scripts/contract.py` (S8-01) |
| a **changed file stops** until re-approved | the runner hashes the file immediately before each run and refuses a hash other than the approved one; no off switch in S8 (owner item 43) |
| a **"custom script" badge** everywhere | sensor JSON field `custom_script`, one shared badge component, report / export column, notification marker (owner item 50) |
| **not allowed:** scripts pasted in the web UI; scripts run on targets | no endpoint accepts script text; no upload; the runner executes only files listed from its own directory; no remote execution path exists (no SSH / WinRM / PSRP in `infra/scripts/`, static test) |

## The one exception to "never changes monitored systems"

Every native sensor and template query is read-only **by construction** (§ 4.4). A script is code: NetworkMonitor runs
it but **cannot know what it does**. S8 is therefore **the one place where "NetworkMonitor never changes the
configuration of monitored systems" cannot be guaranteed** (§ 4.11 (4)). The product's promise for S8, shown in the
approve dialog, the setup guide and the stop round: *"NetworkMonitor never sends a write by itself; custom scripts are
code that your OS administrator installed, run under his responsibility, and every script sensor is marked as such."*
**Egress (NL-6):** `util.egress` cannot cover a script — **a script can reach any host the runner's network allows**.
The docs say so; the UI never claims egress protection for scripts (the `{host}` check only stops a run whose
placeholder is blocked). In Docker the runner has its own documented network the admin can tighten (owner item 56).

## What S8 is (summary; normative text = architecture § IT.13, written in S8-AR0)

### Feature toggle

| Toggle | Default | What it gates | Requires |
|---|---|---|---|
| `custom_scripts` (new; `INFRA_FEATURES`, `NON_AREA_FEATURES`) | OFF | the runner client, scans, script sensors, the Custom scripts page | `audit` (`FEATURE_REQUIRES`, owner item 42) |

OFF = exactly today: no socket opened, no scan, `custom_script` absent from `GET /api/sensor-types`, existing script
sensors `unknown` "feature off", files / approvals / sensors / sealed secrets kept.

### Pieces

| Piece | Where | What |
|---|---|---|
| **Runner** | `backend/netmon/scriptrunner/` (stdlib only; **must not import** `netmon.db`, `netmon.models`, `netmon.secrets`, `netmon.infra.credentials`, `sqlalchemy`, `asyncpg`; AST test) | local socket server (Unix socket / named pipe), peer check, directory listing with SHA-256, hash-then-run, executors (POSIX / Windows), limits, secret masking, self-test |
| **App side** | `backend/netmon/infra/scripts/` | runner client, scan loop and approvals, contract parser, scheduler and runtime, secret resolution, result writer hook, API |
| **Sensor type** | `custom_script` (new, **not** binding-only, unscheduled by the poller, created only through `/api/custom-scripts/sensors`) | config `{script_id, args[], profile_id, timeout_s, on_timeout, format}`; channels created from the script's performance data |

### Runner protocol (sketch; normative in S8-AR0)

Length-prefixed JSON frames over the local socket; one request per connection.
- `hello` → `{protocol, version, platform, identity {uid | sid, name}, scripts_dir_ok, data_dir_readable,
  dir_writable_by_app, dir_writable_by_runner}`. The app passes its own data-directory path and identity; the runner
  probes and reports. **Isolated** = identity ≠ app's, data directory not readable, directory not writable by either.
- `list` → `[{path, sha256, size, mtime, executable, owner_ok, kind}]`, capped by `custom_scripts_max_files` with a
  `more` count (never silently cut).
- `run` `{path, sha256, argv[], env{}, stdin | null, limits{timeout_s, stdout_max, stderr_max, cpu_s, memory_mb,
  max_processes}, mask[]}` → `{exit_code, signal, timed_out, killed_reason, duration_ms, stdout, stdout_truncated,
  stderr, stderr_truncated}`; outputs already masked. `sha256` ≠ current → `{refused: "script_changed"}`, nothing run.
- The runner logs file path, hash prefix, duration, exit code — never argv values, env, stdin or output.

### Execution (§ 4.11 (3), unchanged)
No shell: `execve` / `CreateProcess` with an argument list. Linux: the file runs by its own `#!` line. Windows: by
extension — `.exe` direct, `.py` through the bundled Python; `.ps1` only per owner item 45 (provisional: not run);
**`.bat` / `.cmd` never** (cmd.exe re-parses arguments: argument injection; not an owner choice). Environment cleared
except `PATH`, `LANG`, `TZ` (Windows also `SystemRoot`, `TEMP`) and declared secret variables; fresh temporary working
directory removed after the run; process group / Job Object killed on timeout (TERM, 2 s grace, KILL).

### Arguments and secrets
- Arguments: ordered list of `{type: text | number | placeholder | secret, value, pass: argv | env | stdin, name}`.
  Placeholders `{host}`, `{device_name}`, `{device_id}`, `{sensor_id}` (substituted by the app; argv elements, never a
  shell string).
- **Secret** values: `type: secret` arguments typed on the sensor (sealed per sensor) and fields of a connection
  profile **granted** to custom scripts on the Custom scripts page (infra table, owner item 44). Passed as
  `NETMON_SECRET_<NAME>` environment variables or one JSON object on stdin, **never argv** (`422 secret_in_argv`).
  Masked in every output (exact value, URL-encoded, JSON-escaped, base64 of the value and of `user:password`) by the
  runner and again by the app before storing. Never in API responses (`{"set": true}`), logs, events, audit, WS
  frames, exports, reports, capture, test output.
- The approval records the script's secret mode (`none` / `env` / `stdin`); a sensor cannot hand secrets to a script
  approved with `none` (`422 script_takes_no_secrets`).

### Results
Nagios (exit 0 / 1 / 2 / 3, first line = message, perf data after `|` on the first and following lines, long text
kept for admins only, owner item 49) or JSON (§ 4.11 (3)); `format: auto | nagios | json`. Status = worst of the
script's status and the channel thresholds set in NetworkMonitor; script `warn` / `crit` become default thresholds only
for simple ranges (`N`, `N:`, `~:N`); other ranges are shown as text. Timeout, crash, exit > 3, signal, unparseable →
per owner item 48 (provisional `unknown`, per-sensor option `down`), message naming the cause and the setting.
New perf labels create channels (key sanitised, `custom_scripts_max_channels` cap; labels over the cap → status note
"N values not stored: channel limit (custom_scripts_max_channels)", never silent).

### Settings (each with a reason; normative table: architecture § IT.13.11)

The contract adds `custom_scripts_max_args`, `_max_depth`, `_content_view_max_bytes`, `_json_max_depth`, `_sealed_suspect_ms`, `_failure_status` and the
owner-item switches `_show_content`, `_two_admin_approval`, `_windows_powershell`, `_badge_in_notifications`; the
table below is the core set.

| Key | Default (range) | Reason |
|---|---|---|
| `custom_scripts_timeout_s` | 30 (1–`timeout_max`) | default run time; a hung script holds a runner slot |
| `custom_scripts_timeout_max_s` | 120 (1–3 600) | highest per-sensor timeout an admin may set |
| `custom_scripts_concurrency` | 4 (1–64) | runs at the same time; each is a process on the monitoring server |
| `custom_scripts_min_interval_s` | 60 (10–86 400) | interval floor; a sensor below it runs at the floor with a visible note |
| `custom_scripts_stdout_max_bytes` | 65 536 (1 024–4 194 304) | stored / parsed output; more is cut with a status note |
| `custom_scripts_stderr_max_bytes` | 8 192 (0–1 048 576) | kept in the debug log only, masked |
| `custom_scripts_cpu_seconds` | 60 (1–3 600) | CPU time per run (`RLIMIT_CPU` / Job Object) |
| `custom_scripts_memory_mb` | 512 (32–65 536) | data memory (heap) per run: `RLIMIT_DATA` (not `RLIMIT_AS`, which breaks Go / Java), cgroup `memory.max` where delegated, Job Object on Windows; the **hard total** is Docker `mem_limit` / systemd `MemoryMax=` |
| `custom_scripts_max_processes` | 64 (1–65 536) | tasks per run, **threads count** (a JVM on 4 CPUs needs ~32): cgroup `pids.max` where delegated, else `RLIMIT_NPROC = this × concurrency + the runner's own`, hard total `pids_limit` / `TasksMax=` |
| `custom_scripts_kill_grace_s` | 2 (0–60) | TERM → KILL wait on a timeout |
| `custom_scripts_kill_deadline_s` | 10 (1–600) | longest kill sweep; survivors past it → a visible run note |
| `custom_scripts_max_channels` | 50 (1–500) | channels created from perf data per sensor |
| `custom_scripts_scan_interval_s` | 300 (30–86 400) | how soon a changed / missing file shows before its next run |
| `custom_scripts_max_files` | 1 000 (1–100 000) | files listed; more → "N more not listed" |
| `custom_scripts_max_file_mb` | 64 (1–4 096) | largest file hashed; larger → `too_large`, not runnable |
| Protection `custom_scripts_check_host_egress` | **true** | a run whose `{host}` is blocked by the egress filter does not start |
| Protection `custom_scripts_require_sealed_copy` | **true** | run only from a sealed memfd copy (no window after the hash); OFF allows the open-fd fallback where `vm.memfd_noexec = 2` |
| Protection `custom_scripts_require_admin_owned` | **true** | file and its directories owned by root / Administrators and not writable by others |
| Protection `custom_scripts_follow_symlinks` | **false** | a link is not followed (owner item 53) |

Cross-key: `timeout_s ≤ timeout_max_s` (`422 settings_conflict`). Saturation: a run waiting longer than its interval is
**skipped and counted** ("3 runs skipped: concurrency limit (custom_scripts_concurrency)") on the sensor and the runner
card. **Not switchable in S8** (D11, owner item 43): the changed-file stop and the runner isolation check.

### Data model (`0042_infra_custom_scripts`, provisional)
`custom_script_files` (path unique, approved SHA-256 / size / by / at, secret mode, note, state `unapproved |
approved | changed | missing | revoked | too_large`, last seen hash / time), `custom_script_sensor_secrets` (sensor FK
cascade, name, sealed value), `custom_script_profile_grants` (profile FK cascade, granted by / at);
`sensors_type_check` rewritten with the **full** list + `custom_script`, and `events_kind_check` + `custom_script_runner`
(NL-5: the visible system event on an isolation / reachability change; kind approved), both `ADD CONSTRAINT … NOT VALID`
then `VALIDATE CONSTRAINT`; the downgrade is split as `0036`: **refused** with the count while `custom_script` sensors
exist (never deleted), `custom_script_runner` events (history) **deleted** with the exact count printed and logged
(NL-9). File state changes are audited with actor `system` and broadcast as `config.changed`.

### Audit actions (all with `audit` ON, owner item 42)
`custom_scripts.feature` (toggle, via the existing feature audit), `.file_approve` / `.file_revoke` (path, SHA-256,
size, secret mode), `.file_state` (actor `system`: changed / missing / back), `.sensor_create` / `_update` / `_delete`
(file, hash, argument list with secret values replaced by `***`, profile name), `.grant` / `.ungrant` (profile name),
`.test_run` (file, hash, outcome), `.settings`.

## Network-lead conditions (NL-1…NL-3 carried over and adapted; NL-4′ and NL-S accepted; NL-5…NL-10 = the lead's conditions of 2026-12-04)

| # | Condition for S8 | Task(s) | Test |
|---|---|---|---|
| NL-1 | **Stored-secret gate.** A stored secret (sensor secret, granted profile) is resolved only for a **saved** script sensor whose file approval allows secrets and whose profile is granted; a test run of an unsaved sensor takes typed secrets only (stored → `422 secret_required`); revoking a grant stops the hand-over at the next run (sensor `unknown` "profile no longer granted"). The runner receives secrets only inside one `run` frame, holds them only for that run, never writes them. | S8-08, S8-09 | `tests/test_infra_scripts_secret_gate.py`: unsaved test with a stored profile → 422; ungranted / revoked grant → no secret sent (fake-runner log); `none` approval → 422 |
| NL-2 | **Egress.** With `{host}` in the arguments the device's host is resolved and egress-checked like a native sensor before every run (protection ON); blocked → `unknown` "blocked by the egress filter", no run. **Stated plainly:** the script's own traffic is not filtered by NetworkMonitor (§ 4.11); in Docker the runner's network is the operator's choice (owner item 47). | S8-08, S8-AR | `tests/test_infra_scripts_egress.py`: blocked host → fake runner never called; protection OFF → runs |
| NL-3 | **No secrets, no command text in outputs.** Secrets never in argv (`422 secret_in_argv`, also for profile fields); masking in the runner and again in the app; logs / events / audit / WS / exports / reports / capture name runs by sensor id, file path and hash prefix; argv appears only in the audit and the sensor's admin view (it holds no secret by construction). | S8-03, S8-08, S8-09, S8-Q5 | `tests/test_infra_scripts_no_leak.py`: marker secret echoed by a fixture script as-is, base64, URL-encoded; grep every output listed; `ps` / process list during a run shows no marker (POSIX test reads `/proc/<pid>/cmdline`) |
| NL-4′ (accepted) | **No write path from NetworkMonitor itself** (replaces "read-only by construction", which cannot hold for a script). The app never writes the scripts directory (Docker: not mounted in the app container; static test: no `open(…, "w")` / `Path.write_*` / upload route under `infra/scripts/` or `scriptrunner/`); no endpoint accepts script text; no remote-execution import (`paramiko`, `pypsrp`, WinRM client) under `infra/scripts/` or `scriptrunner/`; the badge on every script sensor. | S8-02, S8-05, S8-09 | `tests/test_infra_scripts_static.py` (AST): the import and write rules; API test: no route takes a body field named like script content |
| NL-S (accepted) | **Runner isolation (new).** Separate identity on every platform; the runner cannot read the data directory, `secret.key`, `db_password`, the DB socket; the app refuses a runner whose `hello` reports the app's own identity, a readable data directory or a writable scripts directory (sensors `unknown` "script runner not isolated: <check>"); the runner accepts only the app's identity as a peer (`SO_PEERCRED` / named-pipe DACL + client SID check). | S8-02, S8-06, S8-D2…D5 | `tests/test_infra_scripts_runner_peer.py` (POSIX, two UIDs when root, else skipped with reason); the CI Docker job (S8-D5): runner cannot `open('/data/secret.key')`, `id -u` = 10002, a foreign-UID client refused; Windows: stop round step 3 |
| NL-5 | **Isolation failure is loud.** A failed peer check, or a runner reporting a bad identity, a readable data directory, a writable scripts directory (or app secrets in its own environment) → a visible system event `custom_script_runner` **and** every script sensor `unknown` with that reason; **never** a fallback to running in-process (the app has no executor) | S8-06, S8-08, S8-M | `tests/test_infra_scripts_isolation_failure.py`: fake runner reporting each bad check and a peer with the app's UID → one event per change, every sensor `unknown` with the reason, zero runs; static test: no `subprocess` / `os.exec*` / `os.system` / `create_subprocess_*` under `infra/scripts/` |
| NL-6 | **Egress honesty.** `util.egress` cannot cover a script: docs say "a script can reach any host the runner's network allows"; no UI text claims egress protection for scripts; Docker runner on its own network `netmon-scripts`, documented, tightenable (owner item 56) | S8-AR, S8-D2, S8-F1, S8-F4 | Vitest: no `infra.s8.*` string contains "egress protection"; the `{host}` setting's text says it does not limit the script; compose config test: the runner is on `netmon-scripts` |
| NL-7 | **Secrets.** Env / stdin only (`422 secret_in_argv`); (a) every secret value of a run redacted from stdout, stderr **and perf data** before anything is stored, logged, evented or shown; (b) the script's environment is an **allow-list**, not the runner's environment; (c) the runner's own environment carries **no app secret** (`hello` check `runner_env_clean`) | S8-03, S8-08, S8-D2…D4 | `tests/test_infra_scripts_redaction.py` (marker in message, perf label, long text, stderr, base64, URL-encoded → absent everywhere); `tests/test_scriptrunner_exec.py::test_env_allow_list` (a marker in the runner's env never reaches the child); compose / unit / service definitions checked for no `DATABASE_URL` / `env_file` on the runner |
| NL-8 | **Limits.** Every limit a setting with a reason, no hard-coded ceiling (timeout, output bytes, concurrency and the rest of IT.13.11); output over the cap **cut visibly** (flag + sensor note), never dropped silently; timeout kills the **whole process group / Job Object** | S8-03, S8-05, S8-08 | `tests/test_scriptrunner_exec.py::test_timeout_kills_grandchild` (POSIX; `windows` marker for the Job Object twin); cap test asserts the note names `custom_scripts_stdout_max_bytes` |
| NL-9 | **Migration 0042.** `sensors_type_check` / `events_kind_check` re-added `NOT VALID` then `VALIDATE CONSTRAINT`; downgrade split as `0036` (approved 2026-12-04): `custom_script` **sensors** → refused with a clear count, never deleted; `custom_script_runner` **events** → deleted, the exact count printed and logged | S8-M | `tests/test_infra_migration_scripts.py`: up / down / up both modes; downgrade with one sensor → refused, count in the message, sensor and events kept; no sensor + 3 runner events → succeeds, log says 3, none left |
| NL-11 | **Audit dependency** (approved 2026-12-04, `infra_mgmt_cmdlets` pattern): enabling with `audit` OFF → `422 feature_dependency`; `audit` OFF while scripts ON → confirm text on the Features page, row label "Inactive — requires the audit log", sensors `unknown` naming the cause, no run; audit rows `inactive` / `reactivated` | S8-05, S8-08, S8-F4 | `tests/test_infra_scripts_feature_dependency.py::test_custom_scripts_inactive_round_trip`; Vitest for the label and the confirm (he / en) |
| NL-10 | **Shared files and CI.** FE badge = one small shared component; each shared FE file changes **only by its usage line**, and that diff goes to the network lead **before committing**; each shared backend hunk (`sensor_types`, `scheduler`, `api/sensors`, `serialize`, `features`, `cli`, `settings`) goes to the lead for review **before pushing**; the CI job has no secrets, `permissions: contents: read`, and runs the runner as a distinct non-root UID | S8-05, S8-02, S8-F3, S8-D5 | review recorded in the commit body ("reviewed by the network lead: <date>"); CI job checked by `test_ci_workflow_scripts_job.py` (permissions block, no `secrets.`, `user: 10002`) |

## Backend 1 (runner, contract)

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S8-01 | Contract parser (pure): Nagios exit codes, first line, perf data on first and following lines (quoted labels, units `s ms us % B KB MB GB TB c`, `U` = no value), simple ranges → default thresholds, JSON contract, `auto` detection, unparseable (first 200 characters, masked), channel-key sanitising, channel cap with the overflow note | — (**start now**: § 4.11 (3) is enough) | `infra/scripts/contract.py`, `tests/test_infra_scripts_contract.py` | table-driven over the Nagios plugin guidelines' examples and S8-Q0 outputs; every message | M |
| S8-02 | (**NL-4′, NL-S, NL-7 (c)**) Runner core: protocol frames, socket server (Unix socket with peer check; named pipe with DACL), `hello` self-test (incl. `runner_env_clean`, `sealed_copy_available` — reads `vm.memfd_noexec` and does one sealed `#!` test exec — and the reported `exec_mode` / `kill_mode` / `process_limit_mode` / `memory_limit_mode`), peer check comparing `SO_PEERCRED` in the own namespace and **failing closed on UID 65534 and 0** (lead's condition 3), `list` (walk ≤ 4 levels, skip hidden, regular files, owner / mode / ACL check, SHA-256, caps), entry point `python -I -m netmon.scriptrunner` (permanent: no `netmon` subcommand, cli.py unchanged; 2026-12-06); import rule test | S8-AR0, S8-D1 | `scriptrunner/{protocol,server,listing,selftest}.py`, `cli.py` (append: subcommand — **shared**), `tests/test_scriptrunner_{protocol,listing,import_rules}.py` | listing of the S8-Q0 tree; symlink / world-writable / too-large states; foreign peer refused; **peer UID 65534 refused** (test, both sides) | M |
| S8-03 | (**NL-3, NL-7, NL-8**) Executors and limits: POSIX (`fork`/`execve` without shell, `setsid`, rlimits, temp cwd, cleared env, stdin, capped readers, TERM → KILL of the group) and Windows (`CreateProcess` without shell, **one Job Object per run, never breakaway**: memory, CPU, process count, kill-on-close; extension map; `.bat` / `.cmd` refused; the file handle held with `FILE_SHARE_READ` through the run); **hash-then-run through a sealed memfd** (`MFD_ALLOW_SEALING | MFD_EXEC`, **not** `MFD_CLOEXEC`, `F_ADD_SEALS` = 1033 with `F_SEAL_WRITE \| F_SEAL_GROW \| F_SEAL_SHRINK \| F_SEAL_SEAL`, exec `/proc/self/fd/<memfd>` via `pass_fds`), the inherited-fd fallback only with `custom_scripts_require_sealed_copy` OFF, never a re-open; `NETMON_SCRIPT_PATH` / `_DIR`; **per-run supervisor** with `PR_SET_CHILD_SUBREAPER`; limits `RLIMIT_DATA` (not AS), per-run cgroup (`pids.max`, `memory.max`, `cgroup.kill`) when delegated, else `RLIMIT_NPROC = max_processes × concurrency + own`; kill: `cgroup.kill`, else TERM → grace → sweep `/proc/self/task/*/children` until none left, bounded by `custom_scripts_kill_deadline_s`, survivors → run note; masking of the `mask[]` values and their encodings before returning; child environment = the allow-list of IT.13.5 only | S8-02 | `scriptrunner/{exec_posix,exec_windows,masking}.py`, `tests/test_scriptrunner_exec.py`, `tests/test_scriptrunner_masking.py` | each S8-Q0 fixture: timeout kills grandchildren, output caps, memory / CPU / process limits, file changed between list and run → `script_changed`, marker masked in every encoding; grandchild killed on timeout — **a `setsid` grandchild ignoring TERM**, in both kill modes; a fork racing the sweep leaves no child; survivor note; a `#!` script through the sealed copy; **an in-place write after the hash** does not reach the run (sealed); Go / Java fixtures start under `RLIMIT_DATA` 512 MiB and a 1 GiB allocation fails; env allow-list with a marker in the runner's env; Windows tests marked `windows`, run by S8-D6 | L |

## Backend 2 (database, app side, API)

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S8-M | (**NL-9**) Migration `0042_infra_custom_scripts` (provisional): the three tables; `sensors_type_check` (full list + `custom_script`) and `events_kind_check` (+ `custom_script_runner`) as `ADD CONSTRAINT … NOT VALID` + `VALIDATE CONSTRAINT`; downgrade refuses (with the count) while script sensors exist and deletes runner events (count printed and logged), as `0036` | S8-AR0 | `migrations/versions/0042_infra_custom_scripts.py`, `models/infra_scripts.py`, `models/__init__.py` (append), `tests/test_infra_migration_scripts.py` | up / down / up in both modes; downgrade with a sensor refused, count in the message, sensor kept; runner events deleted with the count logged; `test_sensor_types_check.py` green | S |
| S8-05 | (**NL-4′, NL-10, NL-11**) Registration, **OFF is today**: feature `custom_scripts` (+ `FEATURE_REQUIRES` → `audit`), settings keys + reasons + cross-key rule, sensor type `custom_script` (unscheduled; `POST /api/sensors`, `/test` and `PATCH` of `config` / `type` → `422 custom_script_sensor_type`; listed in `GET /api/sensor-types` only while ON), serializer field `custom_script: {script_id, path, state}` | S8-M | `services/features.py`, `poller/sensor_types.py`, `poller/scheduler.py`, `api/sensors.py`, `services/serialize.py` (all **shared**, append / guard only), `services/settings.py` + `schemas/infra_settings.py` (append), `tests/test_infra_scripts_registration.py`, `test_infra_off.py` (keys) | toggle OFF → sensor-types list, serializer output and scheduler set identical to today; `tests/test_infra_features.py` count; **each shared hunk sent to the network lead for review before pushing** | M |
| S8-06 | (**NL-S, NL-5**) Runner client: connect, `hello` cached with the isolation verdict, `list`, `run`; runner card state (`not_installed`, `not_reachable`, `not_isolated: <check>`, `ok`); a verdict change writes one `custom_script_runner` event | S8-02 (protocol), S8-Q1 | `infra/scripts/client.py`, `tests/test_infra_scripts_client.py` | against the fake runner: each verdict; timeouts; a runner reporting the app's identity is refused | S |
| S8-07 | Approvals: scan loop (`scan_interval_s`, only while ON), file states, approve (the hash the admin saw must equal the current one → else `409 script_hash_mismatch`), revoke, state-change audit with actor `system` + `config.changed` | S8-M, S8-06 | `infra/scripts/approvals.py`, `tests/test_infra_scripts_approvals.py` | changed / missing / back / too-large transitions, one audit row each; approve race → 409 | M |
| S8-08 | (**NL-1, NL-2, NL-3, NL-5, NL-7 (a), NL-8**) Runtime: scheduler (due sensors, interval floor with note, `concurrency` semaphore, one run per sensor, skip counter), placeholders, `{host}` egress check, secret resolution under the gate, run → contract → channel upsert → `apply_script_result` in the infra writer (statuses incl. `unknown`, dependencies, maintenance, alert engine — the same entry as binding sensors); every failure mode with a message naming its setting; feature OFF → `unknown` "feature off" | S8-01, S8-06, S8-07 | `infra/scripts/{runtime,secrets}.py`, `infra/collector/writer.py` (new function only), `tests/test_infra_scripts_runtime.py`, `tests/test_infra_scripts_secret_gate.py`, `tests/test_infra_scripts_egress.py` | fake runner: 10 sensors / concurrency 2 → skips counted; changed file → `unknown` "script changed — approve again"; runner down → `unknown` "script runner not reachable"; not isolated → event + every sensor `unknown`, zero runs; redaction test green | L |
| S8-09 | (**NL-1, NL-3, NL-4′**) API (`/api/custom-scripts/…`): runner, files, approve / revoke, profile grants, sensors CRUD, test run (typed secrets only), run now, last run (admin; masked output; stderr never), all errors of api § [infra-S8]; audit rows; no-leak and static test wiring | S8-07, S8-08 | `api/custom_scripts.py`, `schemas/custom_scripts.py`, router (append — **shared**), `tests/test_infra_scripts_api.py`, `tests/test_infra_scripts_no_leak.py`, `tests/test_infra_scripts_static.py` | every error code; non-admin → 403; NL-3 test green | M |

## DevOps

| ID | Task | Files | Done | Size |
|---|---|---|---|---|
| S8-D1 | **Done** (`b5f1cd3`, accepted by the network lead; results in architecture § IT.13.13). Spikes (no new dependency): (1) hash-then-run without a window: hash the opened fd, then `execve("/proc/self/fd/N")` vs re-open (shebang scripts need the fd open across exec); (2) `SO_PEERCRED` between two containers sharing a socket volume; (3) `RLIMIT_AS` with Python / Go / Java plugins (does 512 MiB break them?); (4) process-count limit per run (`RLIMIT_NPROC` is per UID: fine for a dedicated UID, else cgroup `pids`); (5) NSSM with a virtual account (`ObjectName NT SERVICE\…`, empty password) or `sc.exe config obj=`; (6) Job Object limits through `ctypes` | `backend/tests/test_scriptrunner_spikes.py` (marked, skipped where not applicable) | each question answered with the version tested | M |
| S8-D2 | (**NL-6, NL-7 (c)**) Docker: service `script-runner` in `deploy/docker-compose.yml` under compose profile `scripts` (owner item 41): same image, `python -I -m netmon.scriptrunner` (entrypoint `env -u DATABASE_URL -u GPG_KEY …`: image variables the runner's `runner_env_clean` check refuses; Docker cannot unset an image ENV), `user: 10002:10002`, x-hardening, no `netmon-data` volume, no `env_file` / `DATABASE_URL`, own network `netmon-scripts` (owner item 56: same reach as the app by default; `deploy/README.md` shows `internal: true` / a customer network / `network_mode: none` to tighten it), scripts bind mount **read-only** from `${NETMON_SCRIPTS_DIR:-/etc/netmon/scripts}`, socket volume `netmon-runner` (also mounted in `netmon`), **`init: true`** (tini as PID 1, exits with the server: outer kill layer), the runner user and the root-owned marker `/etc/netmon/script-runner.identity` in the image (`useradd --system --uid 10002 --shell /usr/sbin/nologin`; `Dockerfile` change, **shared**, network lead's approval), `NETMON_RUNNER_DB_UID=70`, a build step / test asserting that UID 10002 collides neither with the app's UID (10001) nor with postgres's UID (70, the DB image) in the built image, `mem_limit` (the hard memory total for all runs) and `pids_limit` (the hard task total), both documented as such, ping sysctl, no `cap_add`; UID 10002 reserved for the runner on the host (the `RLIMIT_NPROC` count is per UID host-wide); `deploy/README.md` section; production stack untouched (owner item 55) | `deploy/docker-compose.yml`, `deploy/README.md` (**shared**) | `docker compose --profile scripts config -q`; the S8-D5 job | M |
| S8-D3 | Native Linux: `deploy/linux/netmon-script-runner.{service,socket}` (`DynamicUser=yes`, `ProtectSystem=strict`, `ReadOnlyPaths=/etc/netmon/scripts`, `InaccessiblePaths=/var/lib/netmon`, `PrivateTmp`, `NoNewPrivileges`, no capabilities, `MemoryMax` and `TasksMax` (the hard totals, documented), **`Delegate=yes`** so the runner makes one cgroup v2 per run (`pids.max`, `memory.max`, `cgroup.kill`) — the runner moves itself into a `runner` leaf first (no-internal-process rule) and creates `run-<run_id>` siblings; **`KillMode=control-group`** (outer layer: the whole unit cgroup dies with the server); `RuntimeDirectory=netmon-runner/state` + `RuntimeDirectoryPreserve=yes` (nested on purpose: systemd hands a RuntimeDirectory tree to the dynamic user when its owner differs, which would take the socket in `/run/netmon-runner`, root:netmon 0660 from the socket unit, away from the app's group; only `state/` is the runner's, `NETMON_RUNNER_STATE=/run/netmon-runner/state`) for the run records swept at start; `User=netmon-script-runner`; `install.sh` writes the root-owned marker `/etc/netmon/script-runner.identity` (`uid_dedicated`, IT.13.5); socket `SocketGroup=netmon`, `SocketMode=0660`); `install.sh` creates `/etc/netmon/scripts` (root:root 0755) and installs the units **disabled**; `uninstall.sh` removes the units, never the scripts directory | `deploy/linux/*` (**shared**) | shellcheck; a systemd-run check in S8-Q2 | M |
| S8-D4 | Native Windows: `install.ps1` registers `NetMonScriptRunner` (**NSSM for the process; `sc.exe` for the account** — NSSM 2.24 cannot set a virtual account, verified on `windows-latest` and pinned by `test_spike5_nssm_cannot_set_a_virtual_account`: `sc.exe config NetMonScriptRunner obj= "NT SERVICE\NetMonScriptRunner"` **without** `password=`, fallbacks `ChangeServiceConfigW` with a NULL password via `ctypes`, then CIM `Win32_Service.Change`; verified with `sc.exe qc`; `SeServiceLogonRight` checked; the Administrators-only marker `%ProgramFiles%\NetworkMonitor\script-runner.identity`; start **Disabled** — owner item 41), creates `%ProgramFiles%\NetworkMonitor\scripts` (Administrators + SYSTEM full, runner read / execute, no inheritance), verifies the data directory's ACL has no entry for the runner; pipe name and app SID passed as service environment; `uninstall.ps1` removes the service, keeps the scripts directory | `deploy/windows/*` (**shared**) | PSScriptAnalyzer clean; S8-D6 on a hosted runner; stop round step 2–3 on Windows | M |
| S8-D5 | (**NL-10**) CI: job `script-runner-isolation` (ubuntu; **no secrets**, `permissions: contents: read`; the runner as the distinct non-root UID 10002 beside the app's 10001): build the image, `compose --profile scripts up`, run `scriptrunner` checks inside both containers (runner cannot read `/data`, UID 10002, foreign UID refused, app cannot write the scripts mount, the app (10001) connects to the runner's socket, `hello` reports `kill_mode: subreaper` in Docker); **shellcheck** of `deploy/linux/*.sh` in the same job (the S8-D3 scripts were checked with `bash -n` only: no shellcheck on the dev box, no local install) | `.github/workflows/ci.yml` (**shared**: one new job) | green on push | S |
| S8-D6 | (**NL-8, NL-S**; lead's condition 5: full tests on every supported platform) CI: job `script-runner-windows` on **`windows-latest`** (**no secrets**, `permissions: contents: read`): the backend `windows`-marked tests — Job Object tree kill (a grandchild and a great-grandchild die on timeout), **no breakaway** (a child asking `CREATE_BREAKAWAY_FROM_JOB` stays in the job), memory / CPU / process limits, `FILE_SHARE_READ` hold (a write during the run fails), argument quoting without a shell; and, as far as a hosted runner allows (it runs as an administrator), the **virtual account**: `install.ps1`'s runner part creates the service, `sc.exe qc` shows `NT SERVICE\NetMonScriptRunner`, the service starts, its token cannot read a test data directory with the SYSTEM + Administrators ACL, the named pipe refuses a non-SYSTEM client. What a hosted runner cannot cover (Windows Server 2016 / 2019, the full installer with PostgreSQL on a real server) → owner item 57 | S8-03, S8-D4 | `.github/workflows/ci.yml` (**shared**: one new job) | green on push; the skipped parts listed in the job summary | M |

## Frontend

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S8-F1 | Custom scripts page (Settings › Custom scripts, admin): runner card (state and each isolation check, how to start it per platform), files list (state, short hash, size, approved by / at, sensors using it), approve dialog (full hash, size, secret mode, note, the "cannot know what a script does" text en + he), revoke, profile grants | S8-AR0, contract-mocked | `components/infra/scripts/{ScriptsPage,RunnerCard,FilesTable,ApproveDialog,GrantsPanel}.tsx` (+ tests), `api/customScripts.ts`, `infra.{en,he}.json` (`infra.s8.*`) | Vitest he / en, phone | M |
| S8-F2 | Script sensor form: device, approved file, argument editor (type, pass-by; a secret cannot pick argv), granted profile, interval with floor note, timeout ≤ max, on-timeout, format; "Test run" (typed secrets only); last-run panel (exit code, duration, message, masked output for admins, truncation / skip notes) | S8-F1 | `components/infra/scripts/{ScriptSensorForm,ArgsEditor,LastRunPanel}.tsx` (+ tests) | Vitest | M |
| S8-F3 | (**NL-10**) **Badge everywhere:** one small shared `CustomScriptBadge`, used in sensor lists, sensor page, device page, search results, alerts list, dashboard widgets, kiosk, report UI; sensor page of a `custom_script` sensor links to the script and its approval | S8-05 | `components/infra/scripts/CustomScriptBadge.tsx`; one usage line in each shared sensor / device / alert / report / kiosk component and nothing else (**shared**; the diff goes to the network lead **before committing**) | Vitest: the badge on each listed view; no badge on other sensors | M |
| S8-F4 | (**NL-6, NL-11**) Settings rows (limits with reasons, the protections — the `{host}` check worded as not limiting the script, the toggle with its `audit` dependency: "Inactive — requires the audit log" label and the audit-OFF confirm text, en + he), account preferences (`infra.scripts.view`: files-list filter, last-run panel expanded) through `useAccountPref` | S8-05 | `components/infra/settings/*`, `services/preferences.py` (append family — **shared**, B2 adds it) | Vitest | S |

## QA

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S8-Q0 | Fixture scripts `tests/sim/scripts/` (POSIX `sh` / Python; Windows `.py` + a tiny `.exe` built in CI or skipped): Nagios ok / warn / crit / unknown, perf data variants, multi-line long text, JSON, unparseable, non-UTF-8, 1 MiB output, sleeper, TERM-ignoring child, fork bomb, memory hog, CPU spin, secret echoer (plain, base64, URL-encoded, JSON-escaped), reader of `/data/secret.key`, writer into its cwd and into its own directory, exit 4 and signal | — (**start now**) | `tests/sim/scripts/*` | each fixture documents the expected result | M |
| S8-Q1 | Fake runner `tests/sim/script_runner.py` speaking the S8-AR0 protocol (scripted answers, request log without secrets except a marker check) for app-side tests before S8-02 / S8-03 land | S8-AR0 | `tests/sim/script_runner.py`, `backend/tests/conftest_scripts.py` | used by S8-06…S8-09 | S |
| S8-Q2 | (**NL-S**) Isolation tests with DevOps: the Docker job checks (S8-D5); native Linux via `systemd-run -p DynamicUser=yes …` where systemd is available (skipped with reason otherwise); Windows check list for the stop round | S8-D2, S8-D3 | `backend/tests/test_infra_scripts_isolation.py` | green in the CI job; skip reasons printed | M |
| S8-Q3 | Backend end-to-end (both DB modes) with the **real** runner in-process on POSIX: approve, sensor with `{host}` and an env secret, Nagios and JSON, thresholds, timeout, caps, changed file stops and resumes after re-approval, feature OFF / ON, runner stopped; NL assertions at every step | S8-09, S8-03 | `backend/tests/test_infra_scripts_e2e.py` | green | L |
| S8-Q4 | OFF is today + E2E **i40–i43** (he / en, 1280 / 390): toggle off (no page, no type, sensors unknown "feature off"); runner card and approve; sensor form and test run; badge on list / device / dashboard / report | S8-F1…F4, S8-Q3 | `tests/e2e/specs/i40…i43`, `test_infra_off.py` (settings keys) | as listed | L |
| S8-Q5 | (**NL-3**) No-leak sweep across API, logs, events, audit, WS frames, exports, reports, `netmon infra-capture` (script sensors excluded from capture: refusal message), test output | S8-09 | `tests/test_infra_scripts_no_leak.py` (with B2) | marker never found | S |
| S8-Q6 | Owner test round: complete `docs/dev/infra-s8-stop.md` (AR's draft) against the build | S8-Q3, S8-D2…D4 | `docs/dev/infra-s8-stop.md` | every unverified item has a step | S |

## Architect

| ID | Task |
|---|---|
| S8-AR0 | **Done** (this series of commits). Contract: architecture § IT.13 (runner, protocol, executors, isolation, results, the "one exception" text), data-model § [infra-S8] (tables, sensor config, settings with reasons, audit actions, migration), api § [infra-S8] (endpoints, errors: `custom_script_sensor_type`, `secret_in_argv`, `secret_required`, `script_takes_no_secrets`, `script_not_approved`, `script_hash_mismatch`, `script_runner_unavailable`, `interval_below_floor`, `settings_conflict`, …), NL-4′ / NL-S accepted, NL-5…NL-10 folded in, every shared-file point marked "[needs NL approval]". Owner items 41–56. Stop draft done. |
| S8-AR | Setup guide `docs/setup/custom-scripts.md` (+ `.he.md`): where files go per platform and who owns them, starting the runner (Docker profile / `systemctl enable --now netmon-script-runner.socket` / Windows service), the Nagios and JSON contracts with two vendor-neutral examples (owner item 54), secrets by env / stdin, limits, what is not allowed, the honest promise and the egress statement; **script-author notes from S8-D1**: `$0` is `/proc/self/fd/N` (use `NETMON_SCRIPT_PATH` / `NETMON_SCRIPT_DIR` to find sibling files), the interpreter binary and sibling files are not hashed, memory is a heap limit (`RLIMIT_DATA`) with the container / service limit as the hard total, threads count as tasks, `@` ranges and hand-set thresholds; **the `#!` wrapper route** (`#!/bin/sh` + `exec /usr/bin/<program> "$@"`) for programs that check their own executable name and refuse to run from the sealed copy (run note `sealed_exec_suspect`). Reviews; renumber `0042`. |

## Order, parallel start, collisions

**Start now (in parallel with the end of S7):** S8-AR0 (AR), S8-01 (B1: pure parser), S8-Q0 (QA), S8-D1 (DevOps
spikes). After S8-AR0: S8-M (B2), S8-Q1 (QA), S8-F1 (FE, contract-mocked).

**Sequence per role:**
- **B1:** S8-01 → S8-02 → S8-03.
- **B2:** S8-M → S8-05 → S8-06 → S8-07 → S8-08 → S8-09.
- **FE:** S8-F1 → S8-F2 → S8-F3 → S8-F4.
- **DevOps:** S8-D1 (done) → S8-D2 → S8-D3 → S8-D4 → S8-D5 → S8-D6.
- **QA:** S8-Q0 → S8-Q1 → S8-Q2 → S8-Q5 → S8-Q3 → S8-Q4 → S8-Q6.

**Critical path:** (S8-AR0 done) S8-02 → S8-03 → S8-Q3 → S8-Q4 → S8-Q6, with B2's S8-M → S8-05 → … → S8-09 running beside it
against the fake runner (S8-Q1) and joining at S8-Q3. The stop round also needs S8-D2…D4 (the runner on the owner's
platform). S8-D6 must be green before the stop round on Windows.

**Risks:**
1. **Windows** is verified only as far as `windows-latest` allows (S8-D6); older Server versions and the full installer
   rest on the stop round (owner item 57). The app runs as LocalSystem: the pipe's DACL and the client-SID check carry
   the peer rule.
2. **Hash-then-run:** no window with the sealed copy; on hosts with `vm.memfd_noexec = 2` the runner refuses unless the
   admin turns `custom_scripts_require_sealed_copy` OFF (then an in-place write after the hash can get in, shown on the
   card). `argv[0]` is the file name, but a `#!` script's `$0` is `/proc/self/fd/N`; the interpreter binary is not hashed (guide).
3. **Masking is best effort** against a script that transforms a secret (reverses, splits it): stated; full output is
   admin-only (owner item 49).
4. **Shared-file footprint** (list below) is the largest of any infra slice: the guards are small, but each hunk goes to
   the network lead before pushing (FE usage lines before committing, NL-10) and collides with network work in
   `api/sensors.py` / `serialize.py`.
5. **Zero-configuration tension:** starting the runner is an OS step (owner item 41); the runner card says exactly
   which command for the detected platform.
6. **Tools missing in the Docker runner** (the engineer's scripts may need `curl`, `snmpget`, …; owner item 46).
7. **Kill sweep survivors:** a process in an uninterruptible state can outlive the sweep deadline; reported per run,
   never silent; `cgroup.kill` where delegated (native Linux) avoids most cases.

**Ownership:**
- **B1:** `scriptrunner/*`, `infra/scripts/contract.py`, the `cli.py` subcommand.
- **B2:** `migrations/versions/0039_*`, `models/infra_scripts.py`, `infra/scripts/{client,approvals,runtime,secrets}.py`,
  the writer function, `api/custom_scripts.py`, the shared guards of S8-05.
- **QA:** `tests/sim/scripts/*`, `tests/sim/script_runner.py`, specs i40–i43.
- **DevOps:** the runner's compose service, systemd units, Windows service, the CI job.
- **Collisions with S7 still in flight:** `infra/collector/writer.py` (S7 none planned; S8 adds a separate function),
  `services/settings.py` / `schemas/infra_settings.py` / `infra.{en,he}.json` (append-only), `test_infra_off.py`.

**Shared (non-infra) files S8 touches — each needs the network lead's approval; backend hunks are reviewed by the lead
before pushing, the FE usage-line diff before committing (NL-10):**

| File | Change |
|---|---|
| `backend/netmon/poller/sensor_types.py` | append `custom_script` (type def, `source="script"`, a `SCRIPT_TYPES` tuple) |
| `backend/netmon/poller/scheduler.py` | `UNSCHEDULED_TYPES` += `SCRIPT_TYPES` |
| `backend/netmon/api/sensors.py` | create / test / config-change guard (`422 custom_script_sensor_type`); type listed only while ON |
| `backend/netmon/services/serialize.py` | `custom_script` field on script sensors only (other sensors' objects unchanged) |
| `backend/netmon/services/features.py` | append `custom_scripts` to `FEATURES`, `INFRA_FEATURES`, `NON_AREA_FEATURES`; `FEATURE_REQUIRES` entry → `audit` (a network feature) |
| `backend/netmon/services/preferences.py`, `services/settings.py`, router, `models/__init__.py`, `cli.py` | append-only |
| migration `0042` | rewrites `sensors_type_check` (the § 10.3 merge rule) and appends `custom_script_runner` to `events_kind_check`, both `NOT VALID` + `VALIDATE`; downgrade refuses on sensors, deletes runner events with the count logged (NL-9) |
| event kind `custom_script_runner` | the visible system event of NL-5 (no device) |
| notifications / reports / exports / kiosk | the badge marker (owner item 50): one text marker in notification texts, one column in report / CSV exports, the badge in kiosk widgets |
| shared frontend sensor / device / alert / report / kiosk components | one `CustomScriptBadge` use each |
| `deploy/docker-compose.yml`, `deploy/README.md`, `deploy/linux/*`, `deploy/windows/*`, `.github/workflows/ci.yml` (no secrets, `permissions: contents: read`, distinct non-root runner UID) | runner service / units / service, scripts directory, CI job |
| `Dockerfile` | only if S8-D1 shows the runner user must exist in the image (`useradd` UID 10002); otherwise untouched |

One new event kind (`custom_script_runner`, NL-5); no connection-profile kind or column (grants are an infra table), no
`util.egress` change.
