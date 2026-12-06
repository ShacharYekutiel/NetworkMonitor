# [infra-S7] SharePoint Server — task breakdown

Architect, 2026-12-04. Unlike S5 / S6, the contract is written **with** this plan so the team can start right after
S6: architecture § IT.12, data-model / api § [infra-S7] (**S7-AR0, done** in the same series of commits). The lead
confirms both; a correction goes into the contract first.

Design basis:
- infra-monitoring.md:
  - § 2.7 (services and applications), § 4.5 ("collected once"), § 4.7 (rows `sharepoint_server` / `sharepoint_farm`),
    **§ 4.7.7** (plain read paths; the configuration database is never read with SQL), § 8.3, § 8.4, § 9.1;
  - § 4.6 and the owner decision of 2026-12-02: **no cmdlets for SharePoint** (option B is not in S7);
  - § 10.1 row S7 (depends on S3 and S5), § 11 (SharePoint SE at the owner's site; 2016 / 2019 not on real
    equipment).
- The network lead's NL-1…NL-4 conditions, carried over from S5 / S6 and **binding** (table below).

Owner items **30–39** in `docs/dev/infra-pending-owner.md`. Build behind their provisional defaults: settings, param
defaults or display-only rules, all reversible without a migration.

Roles: **B1**, **B2**, **FE**, **QA**, **DevOps**, **AR**. Sizes S / M / L.

## What S7 is (summary; normative text = architecture § IT.12)

### Feature toggle

| Toggle | Default | What it gates |
|---|---|---|
| `infra_applications` (existing area) | OFF | everything in S7 |

**No new toggle**: S7 adds no connection type, no credential kind and no write or execution path. OFF = exactly today.

### Devices and templates

| Device | Template | Source | Reads |
|---|---|---|---|
| each SharePoint server | **`sharepoint_server`** (beside S3's `windows_server`) | `winrm` (S3 stack) | version / MinRole / farm id from the registry (catalog entry `registry.sharepoint_setup`), SharePoint and IIS services, IIS application pools and sites (**performance counters**, not `root\WebAdministration`), ASP.NET and SharePoint counters, Application-log errors |
| the farm (service device; host = the published address: load balancer / VIP, or the single server) | **`sharepoint_farm`** | `http` | web applications: unauthenticated GET with `vhost` through the published address **and on each member server** (`each_member`), certificates (`tls_cert` with `vhost`) |
| the farm's SQL instances | `mssql_instance` (S5, unchanged) | `db` | nothing new: the farm shows their **stored** `databases` rows as a read-time **foreign view** filtered to content databases |

- **No SQL from S7**; the SharePoint databases are never read.
- **Membership without the configuration database:** each server's registry `…\16.0\Secure\ConfigDb` value `Id`
  (the farm identity, never the `dsn` connection string) → servers with the same id are offered; the admin confirms
  (seed server + candidates + add by name), the S4 / S6 pattern. If the id is not readable: membership by hand.
- **Versions** (build ranges **verified** 2026-12-04): SE `>=16.0.14000` supported (one-year-per-build servicing shown
  only, owner item 37); 2019 / 2016 ended 2026-07-14 → best effort, full variants, `verified: false`.

### Schema-2 additions (small, additive; data-model § [infra-S7])
`http_get.vhost`, `http_get.extract[].header` (code allow-list of response headers), `expect_status: {item}`,
`probe.tls_cert.vhost`, `queries[].each_member`, `for_each_when`, sets over `for_each` queries, bounds `{setting,
item}`, param type `binding_list`, `views[].foreign` + `row_filter` + `cell_bounds`, catalog `registry.sharepoint_setup`,
deny-list `Win32_Product`.

**Every query feeds a sensor, a set or a fact, or it never runs** (QA4's S5 finding). S7-04 adds a test for both
templates.

## Network-lead conditions (binding; carried over from S5 / S6)

| # | Condition for S7 | Task(s) | Test |
|---|---|---|---|
| NL-1 | **Stored-secret gate.** `sharepoint_server` uses the S3 `winrm` credential under S3's gate, unchanged. The bind preview's seed read uses the **seed device's** effective `winrm` credential through `resolve_device`; a typed host / another device → `422 secret_required`, no connection. The farm's HTTP requests carry **no credential at all** (`vhost` forces `http_auth` false; a device's `http_api` credential contributes CA / pin trust only, never its secret). No SQL connection in S7. | S7-01, S7-07 | `tests/test_infra_sharepoint_secret_gate.py`: seed paths; the HTTP mock logs no `Authorization` header ever, also with an `http_api` credential on the farm device |
| NL-2 | **Egress filter on every connection**: the farm device's host and each member device's host resolved and checked at request time and again at connect; `vhost` changes only SNI / Host, never the destination; next checked address only after a failed **connect**; a blocked member → that row `refused`, the others still checked. WinRM: S3 rules. | S7-01, S7-06 | `tests/test_infra_sharepoint_egress.py`: a vhost naming a blocked address still connects only to the device's checked address; refusing first address → second used; TLS failure → no second attempt |
| NL-3 | **No secrets, no command text.** The registry `dsn` value is never read (the catalog cannot address it; static test). Only allow-listed response headers are read; bodies never stored (keyword flag only). Logs / events / audit / capture / API name requests by query id, vhost and path. Server error texts sanitised. | S7-01, S7-03, S7-08, S7-Q5 | `tests/test_infra_sharepoint_no_leak.py`: WS-Man sim with a `dsn` holding a marker password and the HTTP mock sending `Set-Cookie` with a marker; grep every output listed; the sim's log shows `dsn` never requested |
| NL-4 | **Read-only by construction.** WinRM R1 only (`StdRegProv` `Get*Value` of the catalog; no `root\WebAdministration`, no `Win32_Product`); HTTP GET only, unauthenticated, no redirects; TLS handshakes; no SQL. | S7-01, S7-03, S7-04 | static: no shipped template has a `sql_query` outside `master` / `msdb` / null and `sharepoint_*` has none; `Win32_Product` on the deny-list; the HTTP mock asserts only `GET`; the TDS stub logs zero statements during a farm pass |
| NL-V | **`http_get.vhost` (network lead, approved 2026-12-04, each tested):** (1) vhost is a DNS hostname only, no IP / scheme / port / path / userinfo / whitespace / CR-LF, anything else → 422 at save; (2) vhost is never resolved: the socket goes to the device's address, egress-checked as today, and no DNS query is made for the vhost (test with a resolver that fails on lookup); (3) TLS verification unchanged: the certificate is checked against vhost, the verify on/off option keeps its meaning, vhost never relaxes it; (4) a redirect to anything other than the same device address + vhost is not followed and is reported as the result (if the kind already follows redirects, every hop is egress-checked and no hop carries a credential); (5) no credential with vhost: a profile / stored secret attached to such a check → 422 at save, never silently dropped; (6) the UI explains vhost (en + he): "the Host / SNI name; the connection still goes to the device's address" | S7-01, S7-D1, S7-F1 | one test per point |

## Backend 1 (kinds, loader, templates, views)

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S7-01 | (**NL-1, NL-2, NL-3**) `http_get.vhost` (SNI, name check, Host; destination unchanged; `http_auth` forced false; TLS reported as `tls_ok` / `tls_error` instead of aborting), `extract[].header` with `HTTP_RESPONSE_HEADERS_READABLE`, `expect_status: {item}`; `probe.tls_cert.vhost` | S7-D1 (SNI check) | `infra/kinds/http_get.py`, `infra/kinds/probe.py`, `infra/denylist.py` (append), `tests/test_infra_http_vhost.py` | against the HTTP mock: SNI / Host / cert per vhost; no `Authorization`; header allow-list refusals; TLS failure reported and GET still sent | M |
| S7-02 | Loader: `each_member`, `for_each_when`, sets over `for_each` queries (union + `item`), bounds `{setting, item}`, `binding_list` param type, `views[].foreign` / `row_filter` / `cell_bounds`; every message of data-model § [infra-S7] | S7-AR0 | `templates/schema2.py`, `tests/test_template_schema2_s7.py` | table-driven, every message; schema-1 identity and the S3–S6 goldens unchanged | M |
| S7-03 | (**NL-3, NL-4**) Catalog `registry.sharepoint_setup` (three values, composite one row, `farm_id_unreadable` note), deny-list `Win32_Product`; static test: the catalog addresses no value under `…\Secure\…` other than `ConfigDb\Id` | S7-Q0 | `infra/kinds/wmi_method_read.py`, `infra/denylist.py` (append), `tests/test_infra_sharepoint_setup.py` | sim profiles: all readable; `Secure` denied → row with `farm_id: null`; `16.0` missing → `not_present`; the sim log never shows `dsn` | S |
| S7-04 | Templates `microsoft/sharepoint_server.yaml`, `microsoft/sharepoint_farm.yaml` ("SharePoint farm" dashboard), en + he, variants SE / 2019 / 2016, owner items 30–36 defaults (setting-backed bounds, `skip_when`, `status_from`, `max_from`); `infra/sharepoint/builds.py` (SE build → month, from Microsoft's update page as of 2026-11-10) | S7-01…03, S7-Q0, S7-Q1 | the two templates, `infra/sharepoint/builds.py`, `tests/test_infra_sharepoint_templates.py` | bind preview per fixture version (SE `supported`, 2019 / 2016 `best_effort`, 2013 `not_present`); **every query feeds a sensor, set or fact** (test over both files); no `sql_query` | M |
| S7-05 | Views: foreign views (`infra/views/foreign.py`: binding selection `members` / `{param}`, reader visibility joined, `hidden_rows`, `row_filter`, `cell_bounds`), wired into `engine.py` and the dashboard batch | S7-02 | `infra/views/foreign.py`, `infra/views/engine.py` (hook), `tests/test_infra_views_foreign.py` | statement count fixed at 50 / 5 000 rows; a SQL device outside a kiosk scope → `hidden_rows`, no names; feature of the target OFF → `feature_off` | M |

## Backend 2 (database, runtime, farm, API)

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S7-M | Migration `0038_infra_sharepoint` (provisional): `infra_sharepoint_farms` + partial unique index on `farm_id` | S7-AR0 | `migrations/versions/0038_infra_sharepoint.py`, `models/infra_sharepoint.py`, `tests/test_infra_migration_sharepoint.py` | up / down / up in both modes | S |
| S7-06 | (**NL-2**) Runtime: `each_member` planning (member devices through `infra_relations.binding_id`; one merged result per pass, rows gain `member`; sequential per member; cap `infra_each_member_requests_max` with the "not checked" status naming the setting); settings keys of IT.12.12 with the cross-key rules | S7-M, S7-02 | `infra/collector/runtime.py` (branch), `infra/sharepoint/checks.py`, `services/settings.py` (append), `schemas/infra_settings.py`, `tests/test_infra_each_member.py` | three members, one blocked by egress, one refusing; cap at 2 → status note; never a credential | M |
| S7-07 | (**NL-1**) Farm: bind preview `sharepoint` block (seed's stored `setup` row, else one live catalog read through the seed's credential), candidates by `farm_id`, add by name, confirm (link / create + bind), `member_of` (source `winrm`), notices after member collections, `farm_id` lock and `409 sharepoint_farm_bound`, `infra_sharepoint_member_auto` | S7-M, S7-04 | `infra/sharepoint/farm.py`, `infra/sharepoint/store.py`, `infra/bindings/preview.py` (hook), `tests/test_infra_sharepoint_farm.py` | nothing created before confirm; ambiguous never linked; one notice per change; unreadable id → manual only, no notices | M |
| S7-08 | (**NL-1, NL-3**) API: `GET /api/infra/sharepoint`, `/{binding}` (`SharePointFarm` computed with the reader's visibility, fixed statement count), members preview / confirm / remove, `binding_list` validation at bind / params change, audit, `config.changed`; no-leak test wiring | S7-07, S7-05 | `api/infra_sharepoint.py`, `schemas/infra_sharepoint.py`, `infra/bindings/params.py` (binding_list), `tests/test_infra_sharepoint_api.py`, `tests/test_infra_sharepoint_no_leak.py` | every error of api § [infra-S7]; NL-3 test green | M |

## DevOps

| ID | Task | Files | Done | Size |
|---|---|---|---|---|
| S7-D1 | Check (no new dependency): httpx / httpcore `sni_hostname` request extension on a request to a **pinned, egress-checked address**, and that `tlspin`'s name check can take the vhost; record versions and the result in architecture § IT.12.2 (a short note) | a test in `backend/tests/test_infra_http_sni.py` | SNI seen by a local TLS server; name check against the vhost | S |

## Frontend

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S7-F1 | Bind dialog `sharepoint` block: seed server picker, candidates / add by name, member confirm; `web_apps` list editor (paste a URL → host / scheme / port / path; `via_farm`, `via_members`, `cert`, per-URL bounds with "0 = the setting"); generic **`binding_list`** picker (S5 `GET /api/bindings?template=`) for `sql_instances`; content-database pattern with a live count | S7-AR0, contract-mocked | `components/infra/bindings/SharePointBindBlock.tsx`, `components/infra/params/BindingListField.tsx` (+ tests), `api/infraSharePoint.ts`, `infra.{en,he}.json` (`infra.s7.*`) | Vitest he / en, phone | M |
| S7-F2 | Farm card: version / support, SE build month and the 12-month note (item 37), mixed builds (item 38), members with notices, web applications (status, ms, health score, failing members), certificates, linked SQL instances ("binding missing"), content databases summary ("N hidden" for rows the viewer cannot see) | S7-F1 | `components/infra/sharepoint/FarmCard.tsx` (+ test) | Vitest | M |
| S7-F3 | Foreign views in the view table (`hidden_rows` line, `cell_bounds` colours); server page sections for `sharepoint_server` (setup, services, application pools, sites) | S7-F1 | `components/infra/views/*` (foreign parts), server page section | Vitest | S |
| S7-F4 | Settings rows (IT.12.12, items 30 / 32 / 34–36), event-list prefix `SharePoint` | S7-06 | `components/infra/settings/*` | Vitest | S |

## QA

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S7-Q0 | WS-Man sim overlays `tests/sim/winrm/sharepoint/{se,2019,2016}/`: registry (with a `dsn` marker value and a `Secure`-denied profile), services, APPPOOLWAS / W3SVC / ASPNET / a SharePoint counter class (guessed, marked synthetic), Application events, `CIM_DataFile`; a 3-server farm + 1 server of another farm; registry-read log | — (**start now**) | `tests/sim/winrm/sharepoint/*` | each answers the templates' reads | M |
| S7-Q1 | HTTP mock `tests/sim/sharepoint_http.py`: one listener per server + a "load balancer"; SNI / Host routing; certificates per vhost (valid / expiring / wrong name / self-signed); 200 / 302 / 401 / 503 with SharePoint headers per version, `Set-Cookie` / `WWW-Authenticate` markers; faults; log of method, SNI, Host, `Authorization` presence | — (**start now**) | `tests/sim/sharepoint_http.py`, `backend/tests/conftest_sharepoint.py` | the mock routes by vhost; log works | M |
| S7-Q2 | TDS stub fixtures: instance with `SharePoint_Config`, `WSS_Content_*`, `SP_Content_*`, service-application databases (S5 `mssql_instance` answers); the violation log covers any non-`master` / `msdb` context | — (**start now**) | `tests/sim/tds/fixtures/sharepoint_*.json` | the `content_dbs` view shows exactly the content databases | S |
| S7-Q3 | Backend end-to-end (both DB modes): servers bound, farm bound with seed, members confirmed, web apps through the LB and per member (one member 503), certificates, content-DB foreign view with a linked SQL binding, member notices; NL assertions at every step (no `Authorization`, no `dsn`, zero TDS statements in the farm pass) | S7-08, S7-06 | `backend/tests/test_infra_sharepoint_e2e.py` | green | L |
| S7-Q4 | OFF is today + E2E **i36–i39** (he / en, 1280 / 390): area off; server bind; farm bind (seed, members, web apps editor, SQL picker); farm card and dashboard | S7-F1…F4, S7-Q3 | `tests/e2e/specs/i36…i39`, `test_infra_off.py` (settings keys) | as listed | L |
| S7-Q5 | (**NL-3**) Capture for `sharepoint_server` / `sharepoint_farm`: WS-Man answers, HTTP status / allowed headers / TLS fields; server, farm, web-application host names, GUIDs and addresses replaced consistently | S7-04 | `backend/netmon/infra/harness/capture.py` (sharepoint part), `tests/test_infra_capture.py` | round trip; no original name | M |
| S7-Q6 | Owner test round: complete `docs/dev/infra-s7-stop.md` (AR's draft) against the build | S7-Q3 | `docs/dev/infra-s7-stop.md` | every unverified item has a step | S |

## Architect

| ID | Task |
|---|---|
| S7-AR0 | **Done with this plan:** architecture § IT.12, data-model / api § [infra-S7], owner items 30–39, stop draft. Re-read the lifecycle and the SE build list at the template version (`coverage_date`). |
| S7-AR | Setup guide `docs/setup/sharepoint-read-access.md` (+ `.he.md`): the S3 server account on SharePoint servers (no new account), the performance-counter and registry reads it needs, the `Secure\ConfigDb` read (an optional one-key read ACE, only if the stop shows it is needed — open question IT.12.15-1), the farm device's published address, firewall (HTTPS from NetworkMonitor to the LB and to each server), and the "no SQL into SharePoint databases" statement. After the stop: perf class names into the template, `verified` marks. Reviews; renumber `0038`. |

## Order, parallel start, collisions

**Start now (in parallel with the end of S6):** S7-Q0, S7-Q1, S7-Q2 (QA), S7-D1 (DevOps), S7-02 (B1: loader only,
no S6 file touched), S7-M (B2), S7-F1 (FE, contract-mocked).

**Sequence per role:**
- **B1:** S7-02 → S7-01 → S7-03 → S7-04 → S7-05.
- **B2:** S7-M → S7-06 → S7-07 → S7-08.
- **FE:** S7-F1 → S7-F2 → S7-F3 → S7-F4.
- **QA:** S7-Q0 / Q1 / Q2 → S7-Q5 → S7-Q3 → S7-Q4 → S7-Q6.

**Critical path:** S7-02 → S7-04 → S7-07 → S7-08 → S7-Q3 → S7-Q4. The farm's web-application checks (S7-01, S7-06)
and the server template (S7-03, S7-04 server half) can ship before the foreign views (S7-05).

**Ownership:**
- **B1:** `infra/kinds/{http_get,probe,wmi_method_read}.py` (S7 parts), `templates/schema2.py` (S7 parts), the two
  templates, `infra/sharepoint/builds.py`, `infra/views/foreign.py` + the `engine.py` hook.
- **B2:** `migrations/versions/0038_*`, `models/infra_sharepoint.py`, `infra/sharepoint/{farm,store,checks}.py`,
  `infra/collector/runtime.py` (each_member branch), `infra/bindings/{preview,params}.py` (hooks),
  `api/infra_sharepoint.py`.
- **Collisions with S6 still in flight:** `templates/schema2.py` (S6-07 `requires_opt_in`, `for_each_member`),
  `infra/collector/runtime.py` (S6-09 psrp branch), `infra/views/backed_by.py` (not touched by S7: foreign views are a
  separate module), `infra/kinds/probe.py` (S6-02). Rule: S7 edits in those files wait until the S6 task owning
  them is committed, and add separate functions (no edits inside S6 functions).
- **Shared append-only:** kinds registry, `infra/denylist.py`, `models/__init__.py`, `services/settings.py`, router,
  `infra.{en,he}.json`.
- **QA:** `tests/sim/winrm/sharepoint/*`, `tests/sim/sharepoint_http.py`, the TDS fixtures, specs i36–i39.

**Nothing in S7 touches a network-line shared file beyond the append-only lists above** (no sensor type, no event
kind, no connection-profile kind, no `util.egress` change).
