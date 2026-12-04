# [infra-S5] SQL Server — task breakdown

Architect, 2026-12-04. This plan comes **before** the contract.

The contract itself is the first architect task, **S5-AR0**. It writes architecture § IT.10, data-model § [infra-S5]
and api.md § [infra-S5] from this plan, before any backend task starts.

Design basis:
- infra-monitoring.md § 2.7 (MS SQL Server row), § 4.4 (`sql_query`, safety class R2), § 4.5 ("collected once":
  FCI / AG and the cluster), § 4.7 (SQL Server row), § 4.7.5 (versions, topologies, queries, the minimum login),
  § 8.3 (SQL runs on a fresh connection, single statement, statement checker, caps), § 10.1 row S5, § 11 (SQL Server:
  version **unconfirmed**);
- the owner summary (`infra-monitoring-summary.he.md`): databases, log, backups, Always On, blocking, failed jobs;
  standalone, named instance, cluster and Always On;
- the F0 SQL checker `backend/netmon/infra/sqlcheck.py` (shipped, unit-tested, defence in depth only);
- the S1 decisions 4 (block excess rights until accepted), 6 and 7 (support phases; ESU not counted).

Owner items **19–23** in `docs/dev/infra-pending-owner.md`. Build behind their provisional defaults: each is a
template value, a param or a setting, so it is reversible without a migration.

Roles: **B1**, **B2** (backend), **FE**, **QA**, **DevOps**, **AR**. Sizes S / M / L.

## What S5 is (summary for the tasks; normative text = the S5-AR0 contract)

- **Feature toggle:** the existing area **`infra_applications`**, OFF by default. Design § 9.1 lists `sql_query`
  there. OFF = exactly today.
- **Source `db`, sensor type `db_query`, kind `sql_query`:**
  - Safety class R2 (read-only by account rights, not by protocol). **Shipped queries only**; user-written SQL stays
    behind `infra_user_sql_allowed`, OFF.
  - Every statement passes `sqlcheck.check(statement, dialect="mssql")` at load **and** again right before it is
    sent. A refusal is a load error, never a run.
  - Each query runs on its own connection: one statement, a row cap (`infra_query_max_rows`), cells ≤ 1 KiB, a
    statement timeout, `SET LOCK_TIMEOUT` and `SET DEADLOCK_PRIORITY LOW`. These are session settings our code sends,
    never template text. They protect the monitored server from our reads waiting on, or blocking, its own work.
  - Every connection sets `ApplicationIntent=ReadOnly`. This is defence in depth only; it does not make a primary
    read-only. Our code never sends a statement outside the shipped catalog.
- **Library:**
  - `python-tds` (pytds) **1.17.1** (PyPI, 2025-09-13), MIT, pure Python, no runtime dependencies.
  - TLS inside TDS may need `pyOpenSSL` (Apache-2.0). Whether 1.17.1 needs it, and which version, is S5-D1's first
    check — **unverified**.
  - Imported lazily by `infra/sql/client.py` only. Missing → "collector not installed" (the S1 pattern).
  - `pymssql` (LGPL) is not used.
- **Connection rules:**
  - The egress guard is applied to the configured host and its port. Named instances: the user gives the TCP port,
    or an optional SQL Browser read (UDP 1434, one request, OFF when a port is given, egress-checked).
  - TLS: verify (system store plus `ca_pem`) or a certificate pin, **checked before the login packet is sent**. The
    password must never reach an unpinned server; this is the S1 / S2 guarantee, re-implemented in the TDS TLS layer
    because pytds wraps the TLS handshake inside TDS pre-login packets.
  - TDS 8 / "strict" encryption (SQL Server 2022 and later): support **unverified** in pytds.
  - Encryption off is refused (protection, ON).
- **Authentication (credential kind `db`, node table):**
  - **SQL login** over TLS: the tested path.
  - **Windows / Kerberos** (SPN `MSSQLSvc/<host>:<port>`): through S3's raw-gssapi module, wrapped as a pytds auth
    plugin. pytds's own Kerberos path is not used.
  - NTLM only through pyspnego, and only while `infra_ntlm_allowed` is ON.
  - Native Windows: SSPI / gMSA as in S3.
  - Stored-secret rule, per-kind area gate (`db` → `infra_applications`) and lockout back-off exactly as S2 / S3.
- **Excess rights (S1 decision 4, mirrored), per instance binding:**
  - The connection test, bind preview, first connect and daily recheck read:
    - `IS_SRVROLEMEMBER` for the fixed server roles;
    - `fn_my_permissions(NULL, 'SERVER')`;
    - per database, `IS_ROLEMEMBER('db_owner' | 'db_ddladmin' | 'db_datawriter')` and `fn_my_permissions(NULL,
      'DATABASE')`. Code switches the database context on the same connection, one database at a time;
      `infra_sql_privilege_db_batch` is a setting.
  - Excess = any server role but `public`, a server permission outside the read set (`CONNECT SQL`,
    `VIEW SERVER STATE`, `VIEW SERVER PERFORMANCE STATE`, `VIEW SERVER SECURITY STATE`, `VIEW ANY DEFINITION`,
    `VIEW ANY DATABASE`, `CONNECT ANY DATABASE`), or any database role / permission that can write.
  - Block until accepted on the shared `infra/privileges` state; protection `infra_sql_block_excess_privileges`, ON.
  - Unreadable → `unknown`, warning only.
- **Template `mssql_instance`** (`microsoft/mssql_instance.yaml`): the query table of design § 4.7.5, version
  variants, and:
  - instance set `databases`: state, recovery model, `log_reuse_wait_desc`, log used %, size, `days_to_full`, last
    full / differential / log backup age;
  - sets `ag_replicas` and `ag_databases` (from `sys.dm_hadr_*`);
  - rollups: databases not online, backups overdue, Agent jobs whose last run failed (skipped on Express), blocked
    sessions over a time, long transactions;
  - performance counters (page life expectancy, batch requests / s, buffer cache);
  - services from `sys.dm_server_services`;
  - the "SQL Server instance" dashboard.
  - Blocking rows carry the wait type, duration and session ids, **never the SQL text** (NL-3).
- **Topologies:**
  - Default and named instance: one binding per instance (`params.instance`).
  - **FCI:** bound to the instance's virtual network name. The current owner node is **not** read from SQL: it is
    the S4 `windows_failover_cluster` binding's role owner, joined by name through a cross-binding view lookup (the
    S2-15 matcher pattern, a new named matcher `cluster_role`).
  - **Always On AG:** each replica's binding reads its local `sys.dm_hadr_*` state. An optional AG service device
    (host = the listener) shows the AG-wide view **assembled from the member bindings**: nothing read twice, nothing
    read through the listener (owner item 22). The Windows cluster under an AG is the S4 template's, never re-read.
- **Versions (rule b; dates from the Microsoft Lifecycle pages, verified 2026-12-02 — design § 12).** Counted phases
  are mainstream and extended; paid ESU is not counted (S1 decision 7).

  | Version (major) | Mainstream ends | Extended ends | Status 2026-12-04 |
  |---|---|---|---|
  | SQL Server 2025 (17.x — major number **unverified**) | 2031-01-06 | 2036-01-06 | supported |
  | SQL Server 2022 (16.x) | 2028-01-11 | 2033-01-11 | supported |
  | SQL Server 2019 (15.x) | 2025-02-28 | 2030-01-08 | supported (extended) |
  | SQL Server 2017 (14.x) | 2022-10-11 (**recollection**) | **2027-10-12** | supported (extended) until 2027-10-12, then best effort by date |
  | SQL Server 2016 (13.x) | — | 2026-07-14 (paid ESU to 2029-07-17, not counted) | best effort |
  | 2014 (12.x), 2012 (11.x) | — | ended | best effort (`best_effort_below: "13.0"`) |

  - Linux SQL Server follows the same version table (`sys.dm_os_host_info`). It has no WinRM: services come from
    `sys.dm_server_services` only.
  - Azure SQL Database / Managed Instance (`EngineEdition` 5 / 8): not in scope. A binding to one reads best effort
    and is labelled so.
  - All dates are re-read at S5-AR0 (F0-14 practice).

## Network-lead conditions (binding; 2026-12-04)

Each condition is a requirement of the task named in the table, with its own test. A task is not done until its
condition test passes.

| # | Condition | Task(s) | Test |
|---|---|---|---|
| NL-1 | **Stored-secret gate.** Every `db` credential goes through the same gate as the other node-table kinds (`conn_profiles.device_may_use` / `resolve_device`). A saved credential's secret goes only to a device whose *effective* `db` credential it is; a typed host, another device, or a change in how the secret travels (host, port, instance / SQL Browser, auth method, encryption mode, TLS trust) needs the secret entered again: `422 secret_required`. This covers the connection test, the bind preview and the AG / Browser lookups. | S5-07 (gate wiring), S5-04 (connection test), S5-08 (bind preview) | `tests/test_infra_sql_secret_gate.py`: profile test against the device that uses it → stored secret used; against a typed host / another device / a changed port, instance, auth or encryption → `422 secret_required` and **no connection made** (stub log empty); node credential inherit / manual / profile resolution as F0 |
| NL-2 | **Egress filter on every connection.** Addresses are checked at request time and again at connect (`util.egress` checked addresses), for the TDS connection **and** the SQL Browser UDP request. When a connect fails, each checked address is tried in turn (the 09c9638 rule). Only a failed **connect** moves on: a TLS or login failure is that server's answer, so the password is never sent twice. A blocked or empty address list is the connect error. | S5-02 (session, Browser), S5-04 | `tests/test_infra_sql_egress.py`: blocked host refused before any packet; a name with a refusing first address → the second address is used; a TLS failure on the first address → **no** second attempt; the Browser request on a blocked address → refused; the stub log proves which address got which packet |
| NL-3 | **No SQL text with literals, and no connection string with a password, anywhere outside the request itself.** Covered places: logs, events, audit values, exports, capture files, API answers, WebSocket frames. Statements are referred to by their template query id (and the catalog digest); error texts from the server are sanitised, with literals cut and the login name kept; the pytds connection parameters are never formatted into a message. Blocked-session SQL texts (`sys.dm_exec_requests` / `sql_text`) are **not read** by the shipped queries; only the wait type, duration and session ids. | S5-02 (session errors), S5-04, S5-08, S5-Q4 (capture) | `tests/test_infra_sql_no_leak.py` (the leak test of S3 / S2, extended): run the full flow with a password and a literal marker, then grep captured logs, events, audit rows, API answers, frames, an export and a capture file — neither the password, nor the marker, nor a `Password=` / `PWD=` fragment appears |
| NL-4 | **Read-only by construction, defence in depth** (data-model § [infra-F0] Safety, "SQL"). (a) The **read-only login** is the real control: the excess-rights check blocks anything more (S1 decision 4). (b) The **`sqlcheck` tokeniser** (dialect `mssql`) runs at template load and again immediately before each send; a refusal never reaches the server. (c) Only shipped catalog statements; user SQL stays behind `infra_user_sql_allowed` (OFF). (d) One statement per connection, with session `LOCK_TIMEOUT` / `DEADLOCK_PRIORITY LOW`, `ApplicationIntent=ReadOnly` and a statement timeout. | S5-01, S5-02, S5-04, S5-05 | `tests/test_infra_sql_readonly.py`: every shipped statement passes `sqlcheck`; a statement mutated in memory between load and send (test hook) is refused before the socket write; a second statement or a forbidden token is refused; the stub logs a violation for any statement outside the catalog and the test asserts the violation list is empty after the full flow; an over-privileged login is blocked |

## Backend 1 (collector, kind, templates)

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S5-01 | (**NL-4**) Kind `sql_query`: field schema (`engine: mssql`, `database` (identifier or `{param}`), `statement` (shipped catalog text; user only with the switch), `columns` map, `max_rows`), `sqlcheck` at load and before send, `describe` / `grant_text` (the GRANT a DBA runs), registry entry (R2, `user_authorable: switch`) | S5-AR0 | `infra/kinds/sql_query.py`, `infra/kinds/__init__.py` (one entry), `tests/test_infra_sql_kind.py` | every field message; every `sqlcheck` refusal surfaces at load; a statement edited in a user file with the switch OFF → refused; F0 digests unchanged | M |
| S5-02 | (**NL-2, NL-3, NL-4**) `infra/sql/client.py` (lazy pytds), `session.py` (one connection per query, session settings, ApplicationIntent, timeouts, row / cell caps), egress-checked connect, **TLS verify / pin before the login packet**, strict encryption where available, SQL Browser read (UDP 1434, optional) | S5-01, S5-D1, S5-Q0 | `infra/sql/__init__.py`, `client.py`, `session.py`, `tls.py`, `browser.py`, `tests/test_infra_sql_session.py` | against the TDS stub: wrong pin → **no login packet** in the stub's log; verify with the test CA; encryption off refused; timeout; row cap → `truncated`; pytds hidden → `not_installed`, no ImportError | L |
| S5-03 | Auth plugins: SQL login; Kerberos through S3's `infra/winrm/gss.py` (SPN `MSSQLSvc/host:port`, `MEMORY:` ccache); NTLM through pyspnego behind `infra_ntlm_allowed`; SSPI on native Windows | S5-02, S3-02 | `infra/sql/auth.py`, `tests/test_infra_sql_auth.py` | the stub's auth answers per method; Kerberos against `tests/sim/kdc` (skip without); NTLM refused while OFF | M |
| S5-04 | (**NL-1, NL-2, NL-3**) Privilege reader (pure classification + the per-database call plan) and the connection test `db` (steps resolve / connect / tls / login / about / privileges, reason codes en / he) | S5-02 | `infra/sql/privileges.py`, `infra/sql/conntest.py`, `api/conn_profiles.py` (one branch, shared), `tests/test_infra_sql_privileges.py` | stub profiles: read-only login, sysadmin, db_owner in one database, a write grant, unreadable → `unknown`; digest stable; the test stores nothing | M |
| S5-05 | Template `mssql_instance` (+ "SQL Server instance" dashboard), en + he, support phases above, variants per design § 4.7.5 (log stats `>=13.0.5026` vs perf counters; `sys.dm_os_host_info` `>=14.0`); owner items 19–21 defaults as params / auto-add rules; Express detection skips Agent queries | S5-01, S5-Q0 | `templates/library/microsoft/mssql_instance.yaml`, `tests/test_infra_mssql_template.py` | bind preview per stub version (2016 / 2017 / 2019 / 2022 / 2025): every query `ok` or `not_present`; clock 2027-10-13 → a 2017 binding `best_effort` + one event; backups-overdue rollup per item 19 defaults | M |
| S5-06 | FCI owner node: named matcher `cluster_role` for cross-binding view lookups (an FCI binding's virtual name ↔ the S4 cluster's `roles` set row; owner node shown, never read from SQL) | S5-05, S2-15 engine | `infra/views/backed_by.py` (one matcher), `templates/schema2.py`, `tests/test_infra_backed_by.py` (extend) | owner node follows a role move on the cluster binding; no SQL query for it; principal visibility as S2-15 | S |

## Backend 2 (database, credentials, API, AG device)

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S5-M | Migration `0036_infra_sql` (provisional) + ORM: `infra_sql_sources` (per binding: instance facts, edition, engine edition, topology, privilege columns as `infra_storage_sources`, risk acceptance); relation source `db` (AG members → AG device) | S5-AR0 | `migrations/versions/0036_infra_sql.py`, `models/infra_sql.py`, `models/__init__.py` (one line), `tests/test_infra_migration_sql.py` | up / down / up in both modes; populated `0035` DB unchanged | S |
| S5-07 | (**NL-1**) Credential kind `db` (`auth: sql \| kerberos \| ntlm \| service_identity`, username, password, realm / kdc / spn, port, instance name, `use_browser`, `encrypt: mandatory \| strict`, `verify_tls` / `ca_pem` / `pinned_sha256`), `KIND_FEATURE["db"] = "infra_applications"`, stored-secret rule, settings keys (protection `infra_sql_block_excess_privileges`; limits `infra_sql_statement_timeout_s`, `infra_sql_lock_timeout_ms`, `infra_sql_privilege_check_interval_s`, `infra_sql_privilege_db_batch`, `infra_sql_browser_timeout_ms` — each with a reason) | S5-M | `services/conn_profiles.py` (one entry), `infra/credentials.py`, `services/settings.py` (append), `schemas/infra_settings.py`, `tests/test_infra_sql_credentials.py` | every 422; per-kind gate; secrets write-only; OFF golden updated | M |
| S5-08 | (**NL-1, NL-3**) Privilege store (`PrivilegeSource` for `infra_sql_sources`), runtime "blocked → check-only", marks; `api/infra_sql.py` (list / one / check / accept / withdraw), bind preview `sql` block (about: version, edition, engine edition, host OS, clustered, HADR; topology; privileges; set counts) + apply body | S5-07, S5-04 | `infra/sql/store.py`, `infra/collector/runtime.py` (branch), `infra/bindings/preview.py` (hook), `api/infra_sql.py`, `schemas/infra_sql.py`, `tests/test_infra_sql_api.py` | S1 / S2 / S3 privilege tests unmodified; blocked instance runs only the privilege reads (stub log); dry run stores nothing | M |
| S5-09 | AG service device (owner item 22): the preview lists AGs found on a bound replica (`sys.availability_groups`, listener names); "create AG device" with listener host → `member_of` relations from the replica devices (source `db`); AG-wide views assembled from member bindings (`scope=service`), no query of its own; a replica bound later joins automatically | S5-08, S5-05 | `infra/sql/ag.py`, `api/infra_sql.py` (AG block), `tests/test_infra_sql_ag.py` | AG device only on confirm (item 22 default); views show every replica's rows once; no TDS connection to the listener (stub log) | M |

## DevOps

| ID | Task | Files | Done | Size |
|---|---|---|---|---|
| S5-D1 | `python-tds>=1.17.1` as a main dependency (+ `pyOpenSSL` only if pytds's TLS needs it; a version ≥ 2 weeks old) with the licence list. **Nightly CI job** `mssql-containers`: SQL Server **Developer** edition Linux images 2017 / 2019 / 2022 / 2025 (Microsoft's free dev / test edition; EULA accepted in CI only, never shipped, never in the product image), pinned by digest; runs the `mssql`-marked tests in both DB modes | `backend/pyproject.toml`, `.github/workflows/nightly.yml`, licence file | nightly green; the image smoke imports `pytds` | M |

## Frontend

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S5-F1 | `db` credential form (auth choice incl. Kerberos KDC warning reused from S3, instance / port / browser, encryption mode, TLS verify / CA / pin) + connection test (steps, reasons, privilege report) | — (**start after S5-AR0**, contract-mocked) | `components/infra/credentials/*` (db parts), `api/infraSql.ts`, `infra.{en,he}.json` (`infra.s5.*`) | Vitest: required fields per auth, pin rules, reasons he / en, phone | M |
| S5-F2 | Bind dialog `sql` block: about (version, edition, support badge, host OS), topology line (standalone / named / FCI → "owner node from the cluster" / AG replica), privilege report with accept, set counts and caps; instance param | S5-F1 | `components/infra/bindings/SqlBindBlock.tsx` (+ test) | Vitest: each topology text, accept body, caps | M |
| S5-F3 | Instance card on the server page (one per instance binding): version and support, privileges accept / withdraw, backups overdue / failed jobs / blocked summary, FCI owner node (from the lookup), AG membership with link to the AG device | S5-F2 | `components/infra/sql/InstanceCard.tsx` (+ test) | Vitest: Express (no Agent) text; FCI owner; he / en, phone | M |
| S5-F4 | AG device confirm dialog (item 22), settings rows for the S5 keys | S5-F3 | `components/infra/sql/AgDialog.tsx`, `components/infra/settings/*` | Vitest | S |

## QA

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S5-Q0 | **TDS stub server** `tests/sim/tds/` (standard library): pre-login with encryption required, TLS (test CA) inside the TDS handshake, and where pytds supports it a strict / TDS 8 listener; LOGIN7 for SQL logins and a Kerberos / NTLM token path (KDC sim); SQL batch → recorded result sets for **exactly the shipped statements** (any other statement → error + a violation line in the log); fixtures per version 2016 / 2017 / 2019 / 2022 / 2025 (+ Express without Agent), marked synthetic; profiles read-only / sysadmin / db_owner-in-one / write grant / unreadable; faults: login failed, slow query, lock timeout, broken TLS. A pytest fixture `tds_sim` | — (**start with S5-AR0**) | `tests/sim/tds/*`, `backend/tests/conftest_tds.py` | pytds 1.17.1 connects with verify and with a pin; the request log is readable; no statement outside the catalog passes silently | L |
| S5-Q1 | Backend end-to-end against the stub (both DB modes): credential → test → bind → databases / backups / jobs / blocking / AG sets → forecast → privilege block / accept → version status by date (2017 on 2027-10-13) → database dropped → missing policy (owner item 20) → AG device (item 22) → FCI owner via a simulated cluster binding; plus the nightly container run of the same flow minus AG / FCI | S5-08, S5-09, S5-05 | `backend/tests/test_infra_sql_e2e.py` | green; the "only catalog statements" assertion at every step | L |
| S5-Q2 | OFF is today + E2E (he / en, 1280 / 390): `i29-sql-off.spec.ts`, `i30-sql-bind.spec.ts`, `i31-sql-instance-card.spec.ts`; `test_infra_off.py` entries | S5-F1…F4, S5-Q1 | `tests/e2e/specs/i29…i31`, `backend/tests/test_infra_off.py` | as listed; suite lock | L |
| S5-Q3 | Owner test round: the draft is `docs/dev/infra-s5-stop.md` (AR); QA completes it against the build | S5-Q1 | `docs/dev/infra-s5-stop.md` | every unverified item has a step | S |
| S5-Q4 | (**NL-3**) Capture for `db` bindings: result sets per shipped statement as stub fixtures; database, login, host and job names, paths and query texts of blocked sessions replaced; never a password | S5-02 | `backend/netmon/infra/harness/capture.py` (db part), `tests/test_infra_capture.py` | round trip through the stub; no original name | S |

## Architect

| ID | Task |
|---|---|
| S5-AR0 | **Contract first:** architecture § IT.10, data-model § [infra-S5], api.md § [infra-S5] from this plan. Re-read the Microsoft Lifecycle dates and the 2025 major number. pytds facts (TLS layer, strict encryption, auth plugin interface) are read from its source and marked. |
| S5-AR | Setup guide `docs/setup/sqlserver-read-access.md` (+ `.he.md`): the login and the GRANTs the DBA runs (`VIEW SERVER STATE`, `VIEW ANY DEFINITION`, `CONNECT ANY DATABASE`, msdb user + `SQLAgentReaderRole` + `SELECT` on `dbo.backupset`); TLS certificate; firewall. A **read-only check script** `deploy/sqlserver-read-access/check-netmon-login.sql`: only `SELECT`, `fn_my_permissions` under `EXECUTE AS LOGIN … REVERT`, with a static test like `test_windows_read_access_script.py`. Reviews; renumber `0036` at the next main merge. |

## Order, parallel start, collisions

**Start now:** S5-AR0 (AR, first), S5-Q0 (QA), S5-D1 (DevOps: dependency check and nightly job).

**After S5-AR0:** S5-01 (B1), S5-M (B2), S5-F1 (FE).

**Sequence per role:**
- **B1:** S5-01 → S5-02 → S5-03 → S5-04 → S5-05 → S5-06.
- **B2:** S5-M → S5-07 → S5-08 → S5-09.
- **FE:** S5-F1 → S5-F2 → S5-F3 → S5-F4.
- **QA:** S5-Q0 → S5-Q4 → S5-Q1 → S5-Q2 → S5-Q3.

**Critical path:** S5-AR0 → S5-Q0 → S5-02 → S5-04 → S5-08 → S5-09 → S5-Q1 → S5-Q2.

**Ownership:**
- **B1:** `infra/kinds/sql_query.py`, `infra/sql/*` except `store.py` and `ag.py`, `templates/schema2.py`,
  `infra/views/backed_by.py` (one matcher), `templates/library/microsoft/mssql_instance.yaml`.
- **B2:** `migrations/versions/0036_*`, `models/infra_sql.py`, `infra/sql/store.py`, `infra/sql/ag.py`,
  `infra/credentials.py`, `infra/collector/runtime.py`, `infra/bindings/preview.py`, `api/infra_sql.py`.
- **Crossings:**
  - S5-03 imports S3's `infra/winrm/gss.py` (read-only use, no edit).
  - S5-04 adds one branch to the network-shared `api/conn_profiles.py` (flagged).
- **Shared append-only:** `infra/kinds/__init__.py`, `models/__init__.py`, `services/settings.py`,
  `services/conn_profiles.py`, router, `infra.{en,he}.json`.
- **QA:** `tests/sim/tds/*`, specs i29–i31.
