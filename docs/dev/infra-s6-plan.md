# [infra-S6] Exchange Server — task breakdown (S6 option A, S6b management cmdlets)

Architect, 2026-12-04. This plan comes **before** the contract. The contract itself is **S6-AR0** (architecture
§ IT.11, data-model / api § [infra-S6]); it is written when the lead confirms this plan.

Design basis:
- infra-monitoring.md:
  - § 2.7 (Exchange / mail flow), § 4.4 (`ldap_read`, `probe`, `mgmt_cmdlet`);
  - § 4.5 ("collected once": the DAG's cluster is the S4 template's);
  - **§ 4.6** (management cmdlets; owner decision D9: option A always, plus option B for Exchange only, OFF by default,
    opted in per device);
  - § 4.7 (Exchange rows), § 4.7.6 (versions and the data table), § 8.3, § 8.10;
  - § 10.1 rows S6 / S6b, § 11 (Exchange SE at the owner's site).
- The owner summary: services, queues, DAG, databases, copies, where each database is mounted; copy health from the
  approved cmdlets.
- The network lead's NL-1…NL-4 conditions, carried over from S5 and **binding** (table below).

Owner items **24–29** in `docs/dev/infra-pending-owner.md`. Build behind their provisional defaults: settings, params
or not-yet-built options, all reversible.

Roles: **B1**, **B2**, **FE**, **QA**, **DevOps**, **AR**. Sizes S / M / L.

## What S6 is (summary; normative text = S6-AR0)

### Feature toggles

| Toggle | Default | What it gates |
|---|---|---|
| `infra_applications` (existing area) | OFF | option A: templates, `ldap_read`, `probe` |
| `infra_mgmt_cmdlets` (existing, design § 9.1) | OFF | option B, plus a per-device opt-in on the Exchange organisation device; both must be ON |

OFF = exactly today.

### Option A (S6): no cmdlets
- **`exchange_server`** (bound to each Exchange server device; source `winrm`, S3's stack, read-only):
  - Exchange services (`service_state`; names per version **unverified**);
  - transport queue counters (`MSExchangeTransport Queues`);
  - replication counters (`MSExchange Replication` CopyQueueLength / ReplayQueueLength);
  - mounted databases (`MSExchange Active Manager` / `MSExchangeIS Store` instances);
  - Application event-log errors from MSExchange* sources (vendor events);
  - all **unverified** per version (design § 4.7.6).
- **Probes** of the same server, through a companion `generic/exchange_endpoints.yaml` (source `probe`):
  - SMTP banner + EHLO + STARTTLS on 25 / 587: QUIT after EHLO; **never** `MAIL FROM`, so no mail is ever sent;
  - certificates on 443 / 25 / 587;
  - OWA / EWS / autodiscover reachability with `http_get`: an unauthenticated GET, where `200` / `401` / `302` count
    as alive and redirects are never followed.
- **`exchange_org`** (bound to an organisation service device; source `ldap`):
  - `ldap_read` of the configuration naming context: Exchange servers (version from `serialNumber` —
    **unverified**), DAGs (`msExchMDBAvailabilityGroup`: class verified, attributes **unverified**), mailbox
    databases and their configured copies with activation preference (**unverified**);
  - "mounted on" and queues are joined from the `exchange_server` bindings through cross-binding view matchers
    (S2-15 engine): nothing is read twice;
  - the DAG's cluster (when it has an administrative access point) comes from S4's cluster binding, never re-read.
- **New kinds:**

  | Kind | Source | Class | What it reads | Notes |
  |---|---|---|---|---|
  | `ldap_read` | `ldap`, sensor type `app_probe` | R1 | paged search; base = a named naming context plus a relative DN; scope; typed filter terms escaped by RFC 4515 in our code; attributes checked against the F0 LDAP deny-list; size ≤ `infra_query_max_rows` | user-authorable |
  | `probe` | `probe`, sensor type `app_probe` | R1 | `tcp`, `tls_cert` (subject / issuer / not-after / SAN / SHA-256 only), `smtp` (banner, EHLO capabilities, STARTTLS), `ldap_rootdse` (anonymous RootDSE read), `dns` | to the bound device's own host only; user-authorable |

  `ldap_read` uses ldap3, already a dependency. `probe`'s DNS mode uses dnspython 2.9.2, ISC, already a dependency.
  The end-to-end **mail-flow** probe (sends mail; design § 2.7) is **not** in S6: it is a later task, opt-in per
  check.
- **Credential kind `ldap`** (node table, for the organisation device):
  - `source`:
    - `credential`: DC hosts or DNS SRV of the domain, LDAPS / StartTLS only, verify / CA / pin, a simple bind with a
      UPN and a password;
    - `login_settings`: the AD login settings' connection, exactly as S3's AD import second source.
  - Plain LDAP is refused (protection).

### Option B (S6b): management cmdlets, approved by D9
- **Collector `psrp`** (kind `mgmt_cmdlet`, sensor type `win_query`, R2, **never user-authorable**).
- **Library:** **`psrpcore`** 0.3.1 (MIT, PyPI 2024-11-11; depends only on `cryptography`, which is present). It is a
  sans-IO PSRP implementation, driven over a **separate** async WS-Man shell client `infra/psrp/transport.py` on
  httpx. It reuses S3's auth, TLS and egress code.
  - S3's `infra/winrm/wsman.py` **stays read-only by construction**: it never gains Create / Command / Send.
  - `pypsrp` (IT.5 row) is **not** used: it is synchronous on `requests`. The IT.5 row is corrected by S6-AR0.
- **Endpoint:** Exchange's own `/PowerShell` virtual directory, configuration `Microsoft.Exchange`, **Kerberos
  only**. HTTPS by default; HTTP with Kerberos message encryption only per owner item 28.
- **Allow-list** (code; design § 4.6, each with typed parameters):

  | Cmdlet | Parameters |
  |---|---|
  | `Get-MailboxDatabaseCopyStatus` | `-Server` / `-Identity` |
  | `Get-MailboxDatabase` | `-Status` |
  | `Get-DatabaseAvailabilityGroup` | `-Status` |
  | `Get-ExchangeServer` | — |
  | `Get-ServerComponentState` | — |
  | `Get-Queue` | — |
  | `Get-ExchangeCertificate` | (metadata properties only) |

  - Each is sent as a **PSRP pipeline of `Command` objects** (a cmdlet name plus named parameters), **never script
    text**: `AddScript` / `Invoke-Expression` are never used, which a static test asserts.
  - Parameter values are only identifiers from our own LDAP reads, matching a strict name syntax.
  - Output: deserialised CLIXML reduced to the allow-listed properties per cmdlet. Anything else is dropped, and
    certificate key material never exists in the output.
- **Excess rights (S1 decision 4, mirrored):**
  - In the opened RBAC session, `Get-Command` (a session proxy command — **unverified** that it is always present)
    lists the cmdlets the account can actually run.
  - Excess = anything outside the allow-list and the session's built-in proxy commands (`Get-Command`, `Get-Help`,
    `Select-Object`, `Measure-Object`, `Exit-PSSession`, `Out-Default` — the exact set **unverified**).
  - Excess blocks until accepted, on the shared privilege state, with protection `infra_mgmt_cmdlets_block_excess`
    ON. If the list cannot be read → `unknown`, warning only.
- **Role setup:** a dedicated user in a custom role group whose custom role is derived from **View-Only
  Configuration** and reduced to the allow-list (design § 4.6; the reduction **unverified**). Owner item 29 decides
  whether we ship a script that creates it (run by the customer's admin) or only documented steps plus a read-only
  check.

### Versions (rule b; Microsoft Lifecycle, verified 2026-12-02 — design § 4.7.6 / § 12)

| Version | Support | Status 2026-12-04 |
|---|---|---|
| Exchange Server **Subscription Edition** (15.2, builds ≥ 15.2.2562 — build floor **unverified**) | in support since 2025-07-01, Modern Lifecycle, no fixed end (`phases: [{phase: mainstream, ends: null}]`) | **supported** — the only supported on-premises version |
| Exchange 2019 (15.2) | extended support ended **2025-10-14** (Microsoft's paid "Period 1" ESU into 2026: **unverified**, not counted, S1 decision 7) | best effort, full variants kept (widely deployed; design § 4.7.6) |
| Exchange 2016 (15.1) | ended 2025-10-14 | best effort, full variants kept |
| 2013 and older | ended | best effort, no dedicated variants |

- SE and 2019 share major / minor 15.2, so they are told apart by build. The version probe is `serialNumber` of the
  server object, or the `Setup` registry key through `wmi_method_read` — both **unverified**. The SE build floor is
  checked at S6-AR0.
- Only SE can be verified on real equipment (§ 11). 2016 / 2019 ship `verified: false`.

## Network-lead conditions (binding; carried over from S5)

| # | Condition for S6 | Task(s) | Test |
|---|---|---|---|
| NL-1 | **Stored-secret gate** for every S6 credential use. `winrm` (servers, PSRP) and `ldap` (organisation) go through `device_may_use` / `resolve_device`. A stored `ldap` secret goes only to that credential's own DC list or the DNS SRV result of its domain, never a typed host. The `login_settings` source reaches only the login settings' own servers (S3 rule). A PSRP credential goes only to Exchange server devices that are `member_of` the organisation **and** whose effective `winrm` credential it is. A changed host, port, transport, auth or TLS trust → `422 secret_required`, no connection. | S6-03, S6-06, S6-08, S6-10 | `tests/test_infra_exchange_secret_gate.py`: every path above; the simulators' logs empty on refusal |
| NL-2 | **Egress filter on every connection** — LDAP, the probe TCP / UDP / SMTP / TLS connects, HTTP checks, the PSRP shell. Addresses are checked at request time and again at connect. On a failed **connect** only, the next checked address is tried (09c9638); a TLS / bind / auth answer stops, so a password is never sent twice. Probes reach the bound device's own host only. | S6-01, S6-02, S6-07 | `tests/test_infra_exchange_egress.py`: blocked host refused before any packet; refusing first address → second used; TLS failure → no second attempt |
| NL-3 | **No secrets, and no command text with literals**, in logs, events, audit values, exports, capture files, API answers or frames. Cmdlet runs are recorded by **allow-list id** and a parameter count, never values. LDAP filters are recorded by query id. SMTP transcripts are never stored (capabilities only). Server error texts are sanitised (literals cut, user names kept). | S6-01, S6-07, S6-08, S6-Q4 | `tests/test_infra_exchange_no_leak.py`: full A + B flow with a password and a literal marker; grep every output listed |
| NL-4 | **Read-only by construction.** Option A: R1 kinds only (LDAP search, WMI enumerate, protocol probes that never send mail). Option B: the code allow-list; `Command` objects only (no `AddScript`, no `Invoke-Expression`, no script blocks — static test); parameters only identifiers from our reads (strict syntax); the custom Exchange role (the real control); the `Get-Command` excess check; OFF by default plus a per-device opt-in. | S6-01, S6-07, S6-08, S6-09 | `tests/test_infra_psrp_readonly.py`: a static scan of `infra/psrp/` for `AddScript` / script text; the PSRP stub logs every pipeline and the test asserts only allow-listed commands with typed parameters; a non-allow-listed cmdlet request from a template → refused at load; excess role → blocked |

## Backend 1 (kinds, collectors, templates)

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S6-01 | (**NL-2, NL-3, NL-4**) Kind `ldap_read`: field schema (naming context ∈ `configuration` / `domain` / `schema` / `rootdse` + relative DN; scope; filter terms; attributes with deny-list; paging), our RFC 4515 builder, executor over ldap3 with egress-checked sockets, LDAPS / StartTLS with `tlspin` semantics | S6-AR0 | `infra/kinds/ldap_read.py`, `infra/ldap/*`, `infra/kinds/__init__.py` (entry), `tests/test_infra_ldap_kind.py` | escaping table; deny-listed attribute refused and stripped; paging; plain LDAP refused; NL-2 cases | M |
| S6-02 | (**NL-2**) Kind `probe`: modes `tcp`, `tls_cert`, `smtp` (banner, EHLO, STARTTLS, QUIT — a test asserts no `MAIL` / `RCPT` / `DATA` ever), `ldap_rootdse`, `dns`; own host only | S6-AR0 | `infra/kinds/probe.py`, `infra/probe/*`, `tests/test_infra_probe_kind.py` | against `tests/sim/smtp_sink.py` (extended by QA), `tcp_listener.py`, `http_target.py`: every mode; the SMTP sink log shows no mail commands | M |
| S6-04 | Templates `microsoft/exchange_server.yaml`, `generic/exchange_endpoints.yaml` (companion), `microsoft/exchange_org.yaml` ("Exchange organisation" dashboard), en + he, version variants SE / 2019 / 2016, owner items 24–27 defaults (settings-bound thresholds, the S5 `{setting, param}` mechanism) | S6-01, S6-02, S6-Q0 | `templates/library/microsoft/exchange_*.yaml`, `templates/library/generic/exchange_endpoints.yaml`, `tests/test_infra_exchange_templates.py` | bind preview per fixture version; SE `supported`, 2019 / 2016 `best_effort`; rollups; companion widgets with `device_of` | M |
| S6-05 | Cross-binding matchers for `exchange_org` views: `exchange_db_mount` (database ↔ the `exchange_server` binding mounting it), `exchange_queue` (server ↔ its queue rows), `dag_cluster` (DAG ↔ the S4 cluster binding by name) | S6-04, S2-15 engine | `infra/views/backed_by.py` (matchers), `tests/test_infra_backed_by.py` (extend) | statement counts per page unchanged; principal visibility; no re-read | M |
| S6-07 | (**NL-2, NL-3, NL-4**) **S6b** PSRP collector: `infra/psrp/transport.py` (WS-Man shell / command / send / receive / signal **only** for the Exchange endpoint URI, Kerberos via S3's `gss.py`, HTTP message encryption via S3's framing only per item 28), `infra/psrp/client.py` (psrpcore runspace, `Command` objects only), `catalog.py` (the allow-list with typed parameter schemas and the property allow-list per cmdlet), kind `mgmt_cmdlet` (reference-only: `ref` + `args`) | S6-AR0, S6-D1, S6-Q5 | `infra/psrp/*`, `infra/kinds/mgmt_cmdlet.py`, `tests/test_infra_psrp.py`, `tests/test_infra_psrp_readonly.py` | the PSRP stub: each allow-listed cmdlet; a script request impossible (static scan); property reduction; Kerberos with the KDC sim (skip without); runspace closed after each job | L |
| S6-08 | (**NL-1, NL-4**) S6b excess check (`Get-Command` in the session vs the allow-list + proxy set) and the connection test `psrp` (steps connect / tls / auth / runspace / commands); the `exchange_org` option-B queries (copy status, database status, DAG status, component state, queues, certificates) | S6-07 | `infra/psrp/privileges.py`, `infra/psrp/conntest.py`, `templates/library/microsoft/exchange_org.yaml` (option-B variants), `tests/test_infra_psrp_privileges.py` | stub profiles: exact allow-list → `read_only`; extra `Set-*` → excess, blocked; `Get-Command` missing → `unknown`; per-device opt-in OFF → no PSRP connection at all | M |

## Backend 2 (database, credentials, API)

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S6-M | Migration `0037_infra_exchange` (provisional): `infra_exchange_orgs` (per `exchange_org` binding: org name, versions seen, `cmdlets_opt_in` + `cmdlets_opt_in_by` / `_at`, PSRP privilege columns as the other source tables); relation source `ldap` (server devices `member_of` the organisation device) | S6-AR0 | `migrations/versions/0037_infra_exchange.py`, `models/infra_exchange.py`, `tests/test_infra_migration_exchange.py` | up / down / up in both modes | S |
| S6-03 | (**NL-1**) Credential kind `ldap` (sources `credential` / `login_settings`, DC list, TLS, UPN, password; per-kind gate `infra_applications`); the NL-1 gate for `ldap` and for PSRP's use of `winrm`; settings keys (items 24–28 defaults, `infra_mgmt_cmdlets_block_excess`, PSRP timeouts) | S6-M | `services/conn_profiles.py` (entry), `infra/credentials.py`, `services/settings.py`, `schemas/infra_settings.py`, `tests/test_infra_ldap_credentials.py` | every 422; NL-1 cases; OFF golden | M |
| S6-06 | Organisation device and members: bind preview `exchange` block (servers found in the configuration NC, matched to devices by DNS name — the S1 rules; DAGs; databases count; versions), member confirm (link / create with `exchange_server` bound), `member_of` relations, new / removed server notices (the S4 pattern) | S6-03, S6-04 | `infra/exchange/org.py`, `infra/bindings/preview.py` (hook), `api/infra_exchange.py`, `schemas/infra_exchange.py`, `tests/test_infra_exchange_org.py` | nothing created before confirm; ambiguous never linked; one notice per change | M |
| S6-09 | (**NL-1, NL-4**) S6b opt-in and gating: `PUT /api/infra/exchange/{binding}/cmdlets` (opt-in, audited, needs `infra_mgmt_cmdlets` ON), runtime builds `psrp` jobs only when both are ON, privilege store / block / accept / withdraw (`PrivilegeSource` for `infra_exchange_orgs`), marks | S6-08, S6-06 | `infra/exchange/store.py`, `infra/collector/runtime.py` (branch), `api/infra_exchange.py` (cmdlets block), `tests/test_infra_exchange_cmdlets_api.py` | toggle OFF or opt-in OFF → zero PSRP traffic (stub log); excess → blocked; accept / withdraw; audit rows | M |
| S6-10 | (**NL-1, NL-3**) API remainder: `GET /api/infra/exchange`, `/{binding}`; `config.changed`; audit; the no-leak test wiring for every endpoint | S6-09 | `api/infra_exchange.py`, `tests/test_infra_exchange_no_leak.py` | NL-3 test green | S |

## DevOps

| ID | Task | Files | Done | Size |
|---|---|---|---|---|
| S6-D1 | `psrpcore>=0.3.1` as a main dependency (pure Python; `cryptography` present) + licence list; source review like S5-D1: does psrpcore send anything implicit (it is sans-IO, so it should not); version and date recorded | `backend/pyproject.toml`, licence file | import smoke | S |

## Frontend

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S6-F1 | `ldap` credential form (two sources, DC list, TLS, `secret_required` handling) + connection test; PSRP connection test view | S6-AR0, contract-mocked | `components/infra/credentials/*` (ldap / psrp parts), `api/infraExchange.ts`, `infra.{en,he}.json` (`infra.s6.*`) | Vitest he / en, phone | M |
| S6-F2 | Bind dialog `exchange` block (servers, DAGs, versions, member confirm); companion `exchange_endpoints` offer on `exchange_server` | S6-F1 | `components/infra/bindings/ExchangeBindBlock.tsx` (+ test) | Vitest | M |
| S6-F3 | Organisation card: versions / support, DAGs, databases mounted on non-preferred servers (item 26), queues summary, certificates expiring (item 25), **management cmdlets** section (opt-in switch with an explanation and confirm, privilege report, accept / withdraw, "OFF" state text) | S6-F2 | `components/infra/exchange/OrgCard.tsx` (+ test) | Vitest: opt-in confirm, toggle-off text, blocked state | M |
| S6-F4 | Settings rows (items 24–28), event-list prefix labels | S6-03 | `components/infra/settings/*` | Vitest | S |

## QA

| ID | Task | Depends on | Files (owned) | Tests / done | Size |
|---|---|---|---|---|---|
| S6-Q0 | Fixtures: WS-Man sim Exchange-server classes / counters / event logs (SE, 2019, 2016); **LDAP sim** configuration-NC Exchange objects (`tests/sim/ldap`: servers, DAGs, databases, copies); SMTP sink with EHLO / STARTTLS and a "no mail" log; HTTP targets for OWA / EWS / autodiscover status codes | — (**start now**) | `tests/sim/winrm/exchange/*`, `tests/sim/ldap/exchange.yaml`, `tests/sim/smtp_sink.py` (additive), fixtures marked synthetic | each simulator answers the templates' reads | M |
| S6-Q5 | **PSRP stub** (psrpcore server side over the WS-Man sim's shell resource): `Microsoft.Exchange` configuration, Kerberos via `tests/sim/kdc`, allow-listed cmdlets answering recorded CLIXML per version, `Get-Command` per profile (exact / excess / missing), **every pipeline logged; any script text → violation**; faults | — (**start now**) | `tests/sim/psrp/*`, `backend/tests/conftest_psrp.py` | the stub refuses and logs a script; profile switch works | L |
| S6-Q1 | Backend end-to-end (both DB modes): option A (servers, endpoints, organisation, DAG via a simulated S4 cluster) and option B (opt-in, copy status, excess block) | S6-10, S6-09 | `backend/tests/test_infra_exchange_e2e.py` | green; NL assertions at every step | L |
| S6-Q2 | OFF is today + E2E i32–i35 (he / en, 1280 / 390): option A off, bind and organisation, cmdlets opt-in flow, card | S6-F1…F4, S6-Q1 | `tests/e2e/specs/i32…i35`, `test_infra_off.py` | as listed | L |
| S6-Q3 | Owner test round: complete `docs/dev/infra-s6-stop.md` (AR's draft) against the build | S6-Q1 | `docs/dev/infra-s6-stop.md` | every unverified item has a step | S |
| S6-Q4 | (**NL-3**) Capture for `exchange_server` / `exchange_org` / PSRP bindings: LDAP entries, WS-Man answers and CLIXML reduced and sanitised (organisation, server, database, DAG and user names; addresses; certificate subjects) | S6-07 | `backend/netmon/infra/harness/capture.py` (exchange part), `tests/test_infra_capture.py` | round trip; no original name | M |

## Architect

| ID | Task |
|---|---|
| S6-AR0 | Contract (after the lead confirms this plan): architecture § IT.11, data-model / api § [infra-S6], with NL-1…NL-4 normative; correct the IT.5 `pypsrp` row to `psrpcore`; re-read the Exchange SE lifecycle and the SE build floor; mark every § 4.7.6 item. |
| S6-AR | Setup guide `docs/setup/exchange-read-access.md` (+ `.he.md`): the server read account (S3 guide reused), the LDAP read access to the configuration NC (any authenticated user — **unverified** per hardening), firewall, and for S6b the custom role group (per owner item 29: steps, and a script only if the owner says so). A read-only check script for the cmdlet account (`Get-ManagementRoleAssignment` / `Get-ManagementRoleEntry` for itself, run by the admin) with the static no-write test of S3. Reviews; renumber `0037`. |

## Order, parallel start, collisions

**Start now:** S6-Q0, S6-Q5 (QA), S6-D1 (DevOps).

**After S6-AR0:** S6-01, S6-02 (B1), S6-M (B2), S6-F1 (FE).

**Sequence per role:**
- **B1:** S6-01 → S6-02 → S6-04 → S6-05 → S6-07 → S6-08.
- **B2:** S6-M → S6-03 → S6-06 → S6-09 → S6-10.
- **FE:** S6-F1 → S6-F2 → S6-F3 → S6-F4.
- **QA:** S6-Q0 / S6-Q5 → S6-Q4 → S6-Q1 → S6-Q2 → S6-Q3.

**Critical path:** S6-AR0 → S6-Q5 → S6-07 → S6-08 → S6-09 → S6-Q1 → S6-Q2. Option A (S6-01 … S6-06) can ship before
S6b.

**Ownership:**
- **B1:** `infra/kinds/{ldap_read,probe,mgmt_cmdlet}.py`, `infra/ldap/*`, `infra/probe/*`, `infra/psrp/*`, the
  Exchange templates, `infra/views/backed_by.py` (matchers).
- **B2:** `migrations/versions/0037_*`, `models/infra_exchange.py`, `infra/exchange/*`, `infra/credentials.py`,
  `infra/collector/runtime.py`, `infra/bindings/preview.py`, `api/infra_exchange.py`.
- **Crossings:**
  - S6-07 imports S3's `infra/winrm/gss.py`, auth and framing code (no edit).
  - `infra/winrm/wsman.py` is **not** touched (it stays read-only).
- **Shared append-only:** kinds registry, `models/__init__.py`, `services/settings.py`, `services/conn_profiles.py`,
  router, `infra.{en,he}.json`.
- **QA:** `tests/sim/psrp/*`, `tests/sim/winrm/exchange/*`, the LDAP / SMTP fixture additions, specs i32–i35.
