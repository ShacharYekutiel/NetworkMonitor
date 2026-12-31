# 1.11 design note — linked templates, discovery rules, fewer switches

Status: **approved by the owner on 2026-12-26 (whole 1.11, stages A–I below).** Open decisions (H1–H8, H10–H13) are not assumed: no part that depends on one is built before the owner answers.
Scope document (owner-facing, Hebrew): "תכולת 1.11" — this file is the engineering view of the same scope and must not contradict it.
Base: release-1.10 3c94f71b (alembic head `0049`). Concepts follow the usual "template / linked item / discovery rule / prototype" model of mature monitoring tools; nothing is copied from any product.

## 0. Where we are today (facts, with code refs)

| Area | Today |
|---|---|
| Sensor | `sensors` row (`models/inventory.py:123`). Link to its creator only as text: `origin = manual \| auto \| template:<id>` (NULL = before 0016). No link id, no item key, no overrides record. |
| Thresholds | Per channel: `sensor_channels.warning_min/max, down_min/max`. Schema‑2 channels may follow `bounds_from` (NULL = follow: sensor → binding param → setting → default, `infra/collector/bounds.py`). Schema‑1 thresholds are copied once at apply. |
| Classic (schema‑1) templates | YAML files only (no DB table). `apply_template` creates missing sensors, idempotent via `identity()`. After apply, sensors are ordinary rows; no unlink. 22 built‑ins. |
| Keep in sync (ש5, 1.10) | `device_template_sync(device_id, template_id)` PK, `known`/`ignored` jsonb; snmp_table rows only; new → created + flagged, gone → paused, never deleted. Built "simple and keyed" so 1.11 can map it. |
| Schema‑2 bindings | `template_bindings` (params jsonb = overrides, resolved snapshot, `via_binding_id`), `infra_instance_sets` (auto_add, rules, exclude, `missing_policy`, `missing_days`, `sync_interval_s`), `infra_instances` (present, first_seen, missing_since, monitor, sensor_id). Unbind = keep / pause / delete. 14 built‑ins. |
| Includes | None. Schema‑2 has `binding_list` params and `via_binding_id`, not template inclusion. |
| Area toggles | `INFRA_AREA_FEATURES` (`services/features.py:121`): infra_servers, infra_virtualization, infra_storage, infra_hardware (gates nothing), infra_applications. All default OFF. |
| Protections | 13 rows in `InfraProtections.tsx:12-37` (list in §5). |
| SQL / Exchange / SharePoint | Cards + pages + 20 routes + 3 tables (`infra_sql_sources`, `infra_exchange_orgs`, `infra_sharepoint_farms`), 7 templates, credential kinds DB/LDAP/PSRP. |
| Missing | No Linux SSH, no Hyper‑V template; hardware only via SNMP (dell_idrac, hpe_ilo). `ssh`, `redfish`, `ipmi` are reserved source names without a collector. |

## 1. Target concepts

1. **Standalone sensor** — any sensor on any device, no template (today's manual/auto sensors). Unchanged.
2. **Template link** — one row per (device, template, instance). Both schemas use it. A linked sensor carries `link_id` + `item_key` (the template item it came from). The template owns the definition; the sensor stores only **overrides** (fields the user changed). Template upgrade updates everything not overridden.
3. **Unlink** — per link: *keep* (sensors become standalone with their current values) or *remove* (sensors deleted, history kept per the history retention). Always with a preview that lists every sensor and what happens to it. Today's "pause" choice stays as a third option.
4. **Discovery rule** — a template item that finds objects (SNMP table rows, interfaces, disks, schema‑2 instance sets, VMs/datastores) and creates sensors from **prototypes**. Objects no longer found are marked **gone** and their sensors are paused — **never silently deleted**. Default `keep_days = 0` = keep forever. Automatic removal after N days is an explicit per‑rule opt‑in (bounded by a setting), and every removal writes one event.
5. **Thresholds** on the prototype (template) and on the sensor. Sensor value NULL = "follow the template"; any set value is an override and survives upgrades. Same rule for both schemas.
6. **Nested templates** — a template may `include:` other templates. Linking the parent creates child links (`parent_link_id`). Cycles and duplicate items are refused at load and in preview. Built (H7): no migration and no toggle (nothing changes until a file uses `include:`; no shipped template does); depth limit = setting `template_include_max_depth` (default 3); an include removed = the child link paused and kept; an include added is linked by the next apply, never by a sync. Contract: api.md § [1.11 H7], data-model.md § [1.11 H7].

## 2. Data model change

Evolve, don't replace: `template_bindings` already has most of what a link needs.

| Change | Detail |
|---|---|
| `template_bindings` → serves as **link** table for both schemas | add `schema` smallint (1\|2), `parent_link_id` (FK self, SET NULL), `discovery` jsonb (per‑rule state for schema‑1). Keep table name in 1.11 (renaming buys nothing and breaks downgrade). `template_id` widened 32→64 to fit schema‑1 ids. |
| `sensors` | add `link_id` (FK template_bindings ON DELETE SET NULL), `item_key` text, `overrides` jsonb object `{"<field>": true}` (user‑changed fields). Index (link_id, item_key) unique where link_id not null. **`origin` stays and is still written** (dual‑write) so a downgrade is exact. |
| `sensor_channels` | thresholds become nullable "follow" for schema‑1 too: add `follow` bool default false; migrated rows keep their values and `follow=false` (nothing changes silently). |
| `discovery_rules` (new) | `id, link_id, item_key, kind (snmp_table\|snmp_interfaces\|instance_set\|inventory), auto_add, rules, exclude, max_objects, keep_days (default 0 = forever; >0 only by opt‑in), missing_policy, sync_interval_s, last_sync_at, last_result, capped`. Schema‑2 `infra_instance_sets` rows map 1:1 (`set_id` kept as `legacy_set_id`). |
| `discovered_objects` (new) | `id, rule_id, key, label, attributes, present, first_seen, last_seen, missing_since, monitor (auto\|on\|off\|ignored), sensor_id`. Maps 1:1 from `infra_instances`; ש5 `known`/`ignored` arrays become rows. |
| Template YAML | schema‑1 gains optional `include:`, `prototypes:` (= today's snmp_table entries), `thresholds:` per item; schema‑2 gains `include:`. Old files load unchanged. |
| `device_template_sync`, `infra_instance_sets`, `infra_instances` | **kept read‑only in 1.11** (source for downgrade and audit), dropped no earlier than 1.12. |

## 3. Migration (0050…) — rules: nothing stops or starts silently; downgrade exact

1. **Schema‑2 bindings**: `schema=2`; each set → `discovery_rules` + instances → `discovered_objects`; sensors get `link_id` from `config.binding_id`, `item_key` from `config.query/sensor/set/instance`. Detached sensors (`binding_id: null`) stay standalone.
2. **Schema‑1 sensors with `origin=template:<id>`**: group by (device, template) → one link per group. `item_key` = today's `identity()`; sensors whose identity is None, or whose template no longer exists, stay **standalone** and are listed in the upgrade report (count + names). Their current config, interval and thresholds are recorded as **overrides** → upgrade changes no value.
3. **ש5 rows**: `device_template_sync` → the link's snmp_table rules; `enabled` → `auto_add`, `known` → objects present, `ignored` → `monitor=ignored`. Paused‑as‑missing sensors stay paused.
4. **Area toggles**: removed from the UI and the API gate. Existing data is unchanged: an area that was OFF had no links (binding was refused), so nothing starts; links whose area was OFF later (sensors "Feature off") stay **paused** with reason "area switch removed in 1.11 — resume?" and one event per device. The `feature_infra_*_enabled` rows stay in `settings` for downgrade.
5. **Protections 13 → 8**: merged keys (§5). If any old key of a merged group was not at its protective default, the merged key keeps the **old behaviour per area** as a recorded exception (shown in the UI, one event), so no collection stops or starts on upgrade. Old keys kept.
6. **SQL / Exchange / SharePoint**: see decision D1 in §6. In the recommended option their bindings stay as ordinary links; their sensors keep running; only the dedicated cards/pages go.
7. **Upgrade report**: one admin event + a page listing links created, sensors left standalone, paused links, protection exceptions. Same in the upgrade notes.
8. **Downgrade to 1.10**: refused while 1.11-only data exists unless `NETMON_FORCE_DOWNGRADE=1` (house rule of 0043–0049). Every 1.10 table and setting comes back **exactly**. Most are never altered in 1.11, only read. Two reversible exceptions: (a) added columns (stage A: `template_bindings`, `sensors`, `sensor_channels`) are dropped; (b) stage I renames the `aws_*` tables to the cloud layer in place and adds `provider='aws'` — the downgrade renames them back and drops `provider`, so the rows (incl. the high-volume flow records, hypertable or partitioned) are never copied. Secrets are untouched by the rename: their AAD is `aad_scope` + field name, not the table name (`aws/connections.py:137`). `origin` is still written. **Documented in advance** (upgrade notes and the refusal text): links, rules and overrides created only in 1.11 are lost on downgrade; those sensors remain ordinary 1.10 sensors with `origin` set.
9. **Tests for 0050** (both DB modes): up/down/up; an **up → down test with a 1.10 data fixture** that dumps every 1.10 table (bindings, sets, instances, template sync, settings, sensors, channels, and from stage I on every `aws_*` table and `flow_exporters`) before upgrade and after downgrade and compares them **byte for byte**; a test that after upgrade no sensor that was paused / "Feature off" / disabled in 1.10 starts collecting (area toggles removed → those links stay paused with the resume prompt), and no sensor that was running stops.

## 4. Behaviour rules (unchanged principles)

- Read‑only towards monitored systems (new SSH/Hyper‑V/Redfish collectors: read commands / GET only; excess‑privilege check stays).
- New things OFF by default: discovery auto‑add OFF on existing links; new templates not linked automatically; template upgrade still previews first.
- Every bound (keep‑days max, max objects, include depth, sync interval) is a setting.

## 5. Protections 13 → 8 (proposal)

| Keep / merge | New key | From |
|---|---|---|
| keep | infra_user_sql_allowed (OFF) | #1 |
| keep | templates_auto_upgrade (OFF) | #2 |
| keep | infra_auth_backoff_enabled (ON) | #3 |
| keep | infra_unknown_on_collection_failure (ON) | #4 |
| keep | infra_maintenance_follows_host (ON) | #5 |
| **merge** | infra_block_excess_privileges (ON) | #6 vSphere, #7 storage, #10 WinRM, #11 SQL, #12 cmdlets |
| **merge** | infra_encrypted_transport_only (ON) | #8 WinRM HTTPS, #13 PSRP HTTPS |
| keep | infra_ntlm_allowed (OFF) | #9 |

No protection is weakened; per‑area exceptions exist only where a customer had already turned one off.

## 6. Decisions for the owner (one at a time, each with a recommendation)

The owner-facing numbering is H1–H13 in the scope document (H1–H5 = D1–D5 below; H6, H7 template sync/include; H8 one device-kind field; H9 closed: stage G is in 1.11; H10–H13 cloud layer, §10). Decided 2026-12-26: whole 1.11 approved; H4 key + password; H5 Redfish + IPMI; H7 in 1.11; H8 one device-kind field; H10 old `/api/aws/*` removed in 1.11, no redirect (upgrade notes); H11 one search engine + NetFlow raw records (OFF by default, retention and size cap are settings); H12 cloud resources in the device list (below); H13 two cloud toggles. H1, H2, H3, H6 were confirmed by the owner on 2026-12-27: H1 yes, remove (D1 as recommended); H2 yes, merge (§5); H3 keep forever by default, optional per-rule retention; H6 dashboards and teams stay two toggles (`dashboards`, `user_teams`).

- **D1 SQL/Exchange/SharePoint** — *Recommended:* remove the cards, pages and their settings sections; keep the 7 templates as ordinary linked templates (generic device page shows their sensors), keep collection. *Alternative:* remove the whole feature (needs a migration that pauses and then deletes those sensors — more risk, breaks "nothing stops silently").
- D2 protections merge as in §5.
- D3 gone objects: default keep forever (paused + "gone"); optional per‑rule automatic removal after N days (opt‑in, N bounded by a setting, one event per removal). *Recommended:* as stated.
- D4 Linux SSH auth: key‑based only (recommended) or also password.
- D5 Hardware: Redfish first (recommended, GET only); IPMI later.

## 7. Stages (approved order A, B, C, D, G, I, E, F; relative size, 100 = the original slice plan)

Each stage = its own commits with tests in both DB modes, one SHA per stage when green. A–C only add and can ship alone; I changes what exists in AWS and ships only with the whole 1.11.

| Stage | Content | Size | Depends | Old slices |
|---|---|---|---|---|
| A. Base | Data model + migration 0050 (sensor → link, user overrides, discovery rules), upgrade report, thresholds on the sensor with "follow template"; no UI change except the upgrade report; dual‑write `origin` | 20 | — | 1, 3 |
| B. Sensor per service, one binding | "Add sensor" per kind with discovery from the server; one device-kind field (H8); one "Templates" button by kind (dups 1–2); templates tab, "from template" badge, unlink with preview; one tab bar for all devices | 37 | A | 2 |
| C. Discovery | One mechanism for SNMP tables, interfaces and instances, one settings group (dup 3); gone = paused + kept; ש5 folded in | 15 | A, B | 4 |
| D. Fewer toggles, only what the device needs | Protections 13 → 8 (§5), the 5 area toggles removed, Exchange cmdlets as a per-sensor risk acceptance, app cards removed (H1); tabs/rows only when the device has matching data; fewer header buttons; server cards by binding, not by kind (dups 7, 9); 26 → 10 toggles | 34 | A, B | 6, 7, 8 |
| G. More unification | Credentials in one mechanism, LDAP connections in one list, "Add devices" in one place, connection health for SNMP/SSH too (dups 4, 5, 6, 8); add-device form shows only the credentials for the kind | 22 | A, B | — |
| I. Shared cloud layer | One provider-neutral layer (connection, account, resources, relationships, traffic logs, state sensors, permissions); AWS moves onto it with no old AWS path beside it; one traffic search for network and cloud plus NetFlow raw records (H11); cloud resources in the device list (H12). See §10 | 61 | A, B, G | — |
| E. New coverage | Hyper‑V (WinRM, read-only), Linux over SSH with key (default) or encrypted password (H4), hardware via Redfish (GET only) and IPMI (read-only) (H5) | 34 | B, C | 9, 10, 11 |
| F. Names, messages, closing | Errors that say what to do (he/en), guided empty states, one name per thing, no internal ids, docs, full e2e incl. upgrade from 1.10 with data (also AWS) | 18 | all | 12 |
| (in 1.11, H7) | Nested templates (`include:`) | 7 | B | 5 |

Total 248 (after the owner's decisions of 2026-12-26: I 45 → 61, E 27 → 34).

## 8. Risks

- Schema‑1 sensors without a stable identity → stay standalone (reported, not hidden).
- Merged protections could hide a per‑area difference → exceptions are visible and audited.
- Large sites: migration backfill batched (setting for batch size), runs under the migration lock; measured on a 10k‑sensor fixture before release.

## 9. Not part of the slices (backlog for 1.11)

- `/api/flows/top*` and the other older flow screens: `limit` is capped by a fixed `LimitQ` (`le=100`, `backend/netmon/api/flows.py`) — becomes a setting (default 100) under the no-hard-ceilings rule; pre-1.10, found in the 1.10 ceilings audit.

## 10. Shared cloud layer (stage I)

Facts (release-1.10): no provider abstraction anywhere; `netmon/cloud`, `/api/cloud/*` and `/cloud` are AWS-only. About 20k backend lines, 28 frontend files; 83 backend, 45 frontend and 19 e2e test files touch AWS.

- **Moves to the layer:** `aws_connections` → cloud connection (+ provider); `aws_accounts` → cloud account (account id as text, 12-digit check in the AWS provider); `aws_resources`/`aws_resource_changes` → resources/changes (`vpc_id` → network, region → location); `aws_ip_index` + `aws_flow_addresses` → one address index (dup); graph → generic account/network/subnet/interface/gateway; `aws_tgw_attachment` → one cloud resource-state sensor (uses stage B's sensor model); three test chains → one stepped test on `run_chain` (dup); two IAM policy generators → one per provider (dup); flow-log sources/records/interfaces → cloud traffic source/records/interfaces (rename in place); `/api/flows/device/*` + `/api/flows/cloud/*` → one search engine, two data sources (dup; H11); AWS columns on `flow_exporters` → generic cloud kind; `aws_inventory`/`aws_flow_logs` → two cloud toggles inside the 10 (H13); `aws_*` settings → cloud settings (values kept); settings tab `aws` → "Cloud" with a part per provider, `?tab=aws` redirects.
- **Stays AWS-only (one provider inside the layer):** SigV4, STS, Roles Anywhere and certificates, credential chain, endpoints, AWS errors/XML; EC2, S3, CloudWatch Logs readers; VPC Flow Log parsing; IAM policy text; Bedrock for the assistant (uses a cloud connection of provider aws, behaviour unchanged).
- **Upgrade:** migration renames in place and adds `provider='aws'`; no data copy; toggles/settings state carried over; automatic backup before upgrade. Downgrade: §3.8.
- **Decisions:** H10 old `/api/aws/*` removed in 1.11 without a redirect (upgrade notes); H11 one engine + NetFlow raw records (a setting, OFF by default, retention + size cap); H13 two cloud toggles (11 toggles in all with H6).
- **H12 (approved with one change):** only machines and gateways enter the device list — EC2 instance = VM; NAT / Transit Gateway / VPN = router; networks, subnets, ENIs, security groups stay in the map and search. No new device kind. One device per resource, keyed by the resource id. A resource joins an existing device **automatically only when both an interface IP and the server name match**; IP only, or anything ambiguous, goes to "Matches to approve". A resource deleted in the cloud = device "gone" and paused, never deleted. Nothing starts monitoring by itself. All under "Cloud inventory" (OFF by default).
- **New risks:** IPMI 2.0 auth is weak — read-only, cipher suite 0 and empty passwords refused, a warning in the form; NetFlow raw volume — OFF by default, bounded by settings, measured before release; device list size with thousands of instances — check paging and filters.
- **Not in 1.11:** another provider (Azure = out-of-scope item 6); office-to-cloud link monitoring (item 2).

## 11. Stage G — more unification (plan, 2026-12-30)

Scope (§7 row G, owner-approved): credentials in one mechanism, LDAP connections in one list, "Add devices" in one place, connection health for SNMP/SSH too (dups 4, 5, 6, 8); the add-device form shows only the credentials for the kind. The duplicate numbering comes from the owner-facing scope document, which is not in the repository; the row lists the four items in the order of "dups 4, 5, 6, 8", read here as 4 = credentials, 5 = LDAP, 6 = add devices, 8 = connection health.

**No migration, no data change.** Every part is read paths and UI over the existing tables. Nothing stops or starts on upgrade; every credential keeps working unchanged; no secret is re-sealed, moved or read by anything new.

### 11.1 Today (duplicates, with code refs)

| Dup | Today |
|---|---|
| 4 credentials | Two lists and two forms for reusable credentials on Settings › Connection profiles: the profiles table (`connection_profiles`, kinds snmp, ssh, http_api, vsphere, storage_api, winrm, db, ldap, psrp — `frontend/src/components/profiles/ConnectionProfilesTab.tsx`) and below it a separate "Shared accounts" card with its own table, form and API (`credential_accounts`; `CredentialAccountsCard.tsx`, `ConnectionProfilesTab.tsx:311`, `backend/netmon/api/credential_accounts.py`), a login that winrm / ldap / psrp / db profiles reference (`credentials.account_id`, `backend/netmon/infra/accounts.py`). |
| 5 LDAP | An LDAP connection is typed in three places: Settings › Active Directory (the sign-in directory, settings key `ldap`, `backend/netmon/auth/ldap_config.py`); connection profiles of kind `ldap` (`backend/netmon/infra/credentials.py:766`, with `source: login_settings` pointing at the sign-in one); and the AD computer import dialog, which takes its own domain controller, port, TLS, CA, pin and the login of a WinRM credential (`backend/netmon/schemas/infra_servers.py:44`, `backend/netmon/infra/servers/adimport.py:378`). |
| 6 add devices | One device form opened from several places (home quick action, tree menu, group page, topology "add as device"); a network scan + import on Discovery; the AD import as its own card at the bottom of Discovery (`frontend/src/pages/DiscoveryPage.tsx:727`); VMs promoted from the VM list (`/infra/vms`); devices seen on the network on New devices (`/new-devices`). No screen says which ways exist. |
| 8 connection health | `/connection-health` covers AWS connections / accounts and the infrastructure collectors only (`backend/netmon/services/connhealth.py`). Whether a device answers SNMP shows only on its sensors; whether the SSH login of the config backup works shows only on Config backups (`config_backup_status`). |
| form by kind | While infrastructure is in use the device form shows SNMP, SSH and all seven infrastructure credential sections (http_api, vsphere, storage_api, winrm, db, ldap, psrp) whatever the device is (`frontend/src/components/EntityForms.tsx:315`, `frontend/src/components/infra/credentials/NodeHttpApiSection.tsx:76`). |

### 11.2 Target

1. **Credentials (dup 4): one list, one form entry.** Shared logins are rows of the connection-profiles table with the kind "Shared login" (filter, search, used-by, edit, delete as every row); "Add profile" offers it as a kind; the separate card is gone. The mechanism behind both was already one (sealed write-only secrets, the resolver, audit masking, back-off); the tables stay as they are. Merging the two tables would re-seal every shared password under a new owner in a migration (lost if `secret.key` is missing, and the downgrade must undo it) for no visible gain, so it is not done. `/api/credential-accounts` and `/api/connection-profiles` are unchanged.
2. **LDAP (dup 5): one list.** The LDAP connections are the connection profiles of kind LDAP; the sign-in directory is shown in the same list as a read-only row ("Sign-in directory", edited in Settings › Active Directory as today, since it guards sign-in; only while it is configured). The AD import picks its connection from that list: new source `ldap_profile` (`credential: {profile_id}` of an `ldap` profile with `source: credential`; its stored password goes only to the profile's own servers, exactly as the collector's; the request carries no connection field) or the sign-in directory (`login_settings`, as before). The 1.10 source `winrm_credential` (a domain controller typed in the dialog plus a WinRM login) keeps working in the API and stays in the dialog under "Other"; documented as deprecated, removal is a later decision.
3. **Add devices (dup 6): one place.** The Discovery page (menu label unchanged) opens with one "Add devices" card listing every way with one line on when to use it: one device (the device form), scan a network (the scan form on the same page), import from Active Directory (the AD import dialog; while infrastructure is in use, as today), vCenter virtual machines (the VM list; while in use), devices seen on the network (New devices; while that feature is ON). The separate AD import card goes. The contextual shortcuts (home, tree, group page, topology) stay: they open the same form, and the home page, the ☰ menu and the Settings tab bar stay 1.10's (i01 OFF-is-today).
4. **Connection health (dup 8): SNMP and SSH too.** `GET /api/connection-health` gains `snmp` (one row per device with an enabled SNMP sensor: health from the stored status of its SNMP sensors, last check, the stored message of a failing one, the credential in effect as a profile name / device / group / default — never a value) and `ssh` (one row per device with a config backup status, while `config_backup` is ON: last result, error code, last success, consecutive failures, the SSH credential in effect). From stored data only: nothing is sent to a device. The page and its gate are unchanged (shown while infrastructure is in use or `aws_inventory` is ON); see owner question G-Q1.
5. **Form by kind.** The device form shows the credential sections of the device's kind (table below); a section whose credential is set on this device (own value or profile) is always shown; "Show all connection types" shows the rest. Kind = the form's kind field (shown while infrastructure is in use; empty = network device), else the device's stored `kind`; `unknown` shows all. Groups have no kind: all. A network-only installation sees exactly today's form (SNMP and SSH).

| Kind | Credential sections |
|---|---|
| router, switch, access_point, firewall, printer, nas, workstation, network device | SNMP, SSH, HTTPS API |
| server, vm | SNMP, SSH, WinRM, SQL Server, LDAP, PowerShell, HTTPS API |
| hypervisor | SNMP, SSH, vSphere, HTTPS API |
| storage | SNMP, SSH, storage API, HTTPS API |
| bmc | SNMP, HTTPS API |
| service | HTTPS API, vSphere, storage API, WinRM, SQL Server, LDAP, PowerShell |
| unknown | all |

As built (2026-12-30): the filter applies to the infrastructure sections (`frontend/src/lib/credentialKinds.ts`,
`credentialKindsFor`). SNMP and SSH stay on every kind, `bmc` and `service` included: they are the network form's
own sections, inherited by default, and hiding them would change the network form (and the stored SNMP/SSH
choice of a device would vanish from view when its kind changes). The device's stored stage-B `kind` is not in
the device answer, so the kind is the form's kind field (empty = a network device: the HTTPS API section only).

### 11.3 API changes (all additive; nothing removed)

- `POST /api/discovery/ad-import/{ou-tree,preview}`, `POST /api/discovery/ad-import`: `source: "ldap_profile"` with `credential: {profile_id}`; no other connection field (`422` per field, as `login_settings`). `GET /api/discovery/ad-import/sources` gains `ldap_profiles: [{id, name, hosts, domain, security}]` (no username, no password, no `*_set`). `winrm_credential` deprecated.
- `GET /api/connection-health` gains `snmp` and `ssh`; `summary` counts them.

### 11.4 Upgrade behaviour

No migration (the head stays 0054, port names). Nothing is paused, resumed, created or deleted. Shared logins, profiles, the sign-in settings and every manual credential are untouched; the API answers stay masked (`null` + `*_set`). The new connection-health rows carry codes, times, stored status texts (clipped, never a credential) and profile names only.

### 11.5 Tests

Backend (both DB modes): connection health `snmp` / `ssh` rows and summary, no secret in the answer (a v2c community, v3 keys and an SSH password set on the device and a profile are absent from the body), stored data only; AD import `ldap_profile` against the fake AD (the stored password reaches only the profile's server, connection fields refused, `sources.ldap_profiles` without the login), the old sources unchanged. Frontend (vitest): credential kinds by device kind; the merged profiles list (shared logins as rows, the add flow, no separate card); the sign-in directory row; the Add devices card; the connection-health SNMP / SSH tables; the AD import source picker. E2E: connection profiles (96), AD import (i25), discovery (10, 17, 18), the device form by kind, connection health; i01 / i08 OFF-is-today unchanged with no new allowance. Screenshots before (dev-1.11 0135f567) and after.

### 11.6 Owner question

- **G-Q1 Connection health on a network-only installation.** Today the page exists only while infrastructure is in use or the AWS inventory is ON; with SNMP / SSH in it, a network-only installation would also benefit, but showing it adds a ☰ entry to every installation (the 1.10 menu that i01 keeps). *Recommended:* show it on every installation where at least one device has an SNMP sensor or a config-backup status (no toggle), and update i01's menu expectation as a 1.11 decision. Until decided the gate is unchanged.
  **Decided (owner, 2026-12-30): keep as today.** The connection health page keeps its gate (shown while infrastructure is in use or the cloud inventory is ON); no menu change, so i01's 1.10 menu stays as it is.

## 12. Stage I — shared cloud layer (plan, 2026-12-30)

Scope (§7 row I, §10, owner decisions H10–H13). Base: stage G with migration 0054. One migration, **0055 `cloud_layer`** (`PLACEHOLDER = "CLOUD-LAYER"`, down_revision `0054`).

### 12.1 Data model (0055: rename in place, no copy of high-volume rows)

| 1.10 | 1.11 | Change |
|---|---|---|
| `aws_connections` | `cloud_connections` | + `provider` (`'aws'`) |
| `aws_accounts` | `cloud_accounts` | + `provider`; `account_id` char(12) → varchar(64), the 12-digit check only where `provider = 'aws'` |
| `aws_resources` | `cloud_resources` | + `provider`; `vpc_id` → `network`, `region` → `location`; `account_id` varchar(64) |
| `aws_resource_changes` | `cloud_resource_changes` | same as resources |
| `aws_refresh_id_seq` | `cloud_refresh_id_seq` | rename |
| `aws_ip_index` + `aws_flow_addresses` | `cloud_addresses` | **one address index** (dup): the two tables' rows moved (batched, `NETMON_MIGRATION_BATCH_SIZE`), `origin` = `inventory` for the inventory's rows, else the flow-log origin (`record` / `learned` / `lookup`) |
| `aws_flowlog_sources` / `_objects` / `_cwl_tail` | `cloud_traffic_sources` (+ `provider`) / `cloud_traffic_objects` / `cloud_traffic_tail` | rename |
| `aws_flow_interfaces` | `cloud_traffic_interfaces` | rename |
| `aws_flow_records` (+ `_id_seq`, day partitions `_pYYYYMMDD`) | `cloud_traffic_records` (+ `_id_seq`, `_pYYYYMMDD`) | rename (hypertable or partitioned parent, partitions renamed one by one; never copied) |
| `flow_exporters` kind `aws_vpc` / `aws_unresolved`, `account_id` / `region` / `vpc_id` | kind `cloud_network` / `cloud_unresolved`, + `provider`; `account_id` / `region` / `vpc_id` **kept** (as built: they are the traffic source's own identifiers; renaming them would touch every record-store query for no behaviour change) | generic cloud kind |
| sensor type `aws_tgw_attachment` (config `attachment_id`, `region`) | `cloud_resource_state` (config `provider`, `resource_type`, `resource_id`, `location`) | one cloud resource-state sensor on stage B's sensor model |
| toggles `feature_aws_inventory_enabled`, `feature_aws_flow_logs_enabled` | `feature_cloud_inventory_enabled`, `feature_cloud_traffic_enabled` | the two cloud toggles (H13); value carried |
| settings `aws_inventory_*`, `aws_flowlogs_*`, `aws_change_retention_days`, `aws_deleted_keep_days` | `cloud_inventory_*`, `cloud_traffic_*`, `cloud_change_retention_days`, `cloud_deleted_keep_days` | rows renamed, values kept. AWS-only settings (SigV4/HTTP timeouts, certificate days) keep their `aws_` names |
| — | `cloud_devices` (new) | H12: one row per machine / gateway resource: `device_id`, `link` (`created` / `joined` / `pending`) + `gone_at` (as built: a gone resource keeps its link, so it comes back to the same device), `reason`, the match candidates |
| — | `flow_records` (new, empty) | H11: NetFlow / IPFIX / sFlow raw records, written only while `flow_records_enabled` is ON (default OFF), `flow_records_retention_hours`, `flow_records_max_per_day` |

Every index and constraint named after an old table is renamed with it; secrets are untouched (their AAD is `aad_scope` + field, not the table, §3.8). **Downgrade exact**: the renames reversed, `provider` dropped, columns and types restored, the address rows moved back to the two 1.10 tables (byte for byte), the sensor config and toggle / setting rows restored. Refused while 1.11-only data exists (`cloud_devices` rows, `flow_records` rows) unless `NETMON_FORCE_DOWNGRADE=1`; the devices created by H12 then stay as ordinary devices.

### 12.2 API before → after (H10: `/api/aws/*` removed, **no redirect**; upgrade notes)

| 1.10 | 1.11 |
|---|---|
| `/api/aws/connections[/{id}[/default\|/cert\|/cert/csr\|/cert/copy]]` | `/api/cloud/connections[...]` (same bodies; answers add `provider`) |
| `/api/aws/external-id` | `/api/cloud/external-id` |
| `/api/aws/flowlogs/sources[/{id}[/poll]]`, `/api/aws/flowlogs/discover` | `/api/cloud/traffic/sources[...]`, `/api/cloud/traffic/discover` |
| three tests: `POST /api/aws/connections/test`, `POST /api/aws/flowlogs/test`, `POST /api/cloud/test` | **one stepped test** `POST /api/cloud/test` with `target` = `connection` \| `account` (default, the 1.10 body) \| `traffic_source`; one step runner on `run_chain`, the same step / hint shapes |
| two generators: `POST /api/aws/connections/{id}/policies`, `POST /api/aws/flowlogs/policies` (+ `GET /api/cloud/policy`) | **one per provider** `POST /api/cloud/policy` with `for` = `connection` \| `inventory` \| `traffic_source`; `GET /api/cloud/policy` (inventory) unchanged |
| `/api/flows/device/{filter,records,records.csv,suggest,records/status}` + `/api/flows/cloud/{same}` | **one engine** `/api/flows/search/{same}?source=device\|cloud`; the other `/api/flows/cloud/*` views (status, rr, exposure, entities, breakdown) unchanged |
| `/api/cloud/resources`, `/changes`, `/graph`, `/ip`, `/lookup` | unchanged paths; rows add `provider`, `network`, `location` (the 1.10 `vpc_id` / `region` fields stay in the answer as aliases in 1.11); graph nodes add the generic `kind` (`account` / `network` / `subnet` / `interface` / `instance` / `gateway` / `internet` / `external`) |
| — | `GET /api/cloud/devices`, `POST /api/cloud/devices/{id}/approve`, `POST /api/cloud/devices/{id}/reject` (H12, admin; gate `cloud_inventory`) |
| feature names `aws_inventory`, `aws_flow_logs` | `cloud_inventory`, `cloud_traffic` (`409 feature_disabled` details name the new key) |

### 12.3 Behaviour

- **Device list (H12)**, setting `cloud_inventory_devices_enabled` (OFF by default, under Cloud inventory; with the toggle OFF nothing runs). After each inventory refresh: an EC2 instance → kind `vm`; a NAT gateway, a transit gateway or a site-to-site VPN connection → kind `router` (the VPN connection by its tunnels' outside addresses; owner decision 2026-12-30, §12.6); networks, subnets, ENIs, security groups stay in the map and search only. One device per resource, keyed by (provider, account, location, type, resource id). A resource joins an existing device **automatically only when both an interface IP and the name match one device**; IP only, name only with an IP clash, or two candidates → "Matches to approve" (approve = join that device, reject = a device of its own). A resource deleted in the cloud → its device "gone" and paused (one event), never deleted. As built: a resource the cloud still lists in a going-away state counts as gone too (`GONE_STATES`, values from the AWS API reference: an instance `shutting-down` / `terminated`, a NAT gateway `deleting` / `deleted` / `failed`, a transit gateway `deleting` / `deleted`, a VPN connection `deleted`; a `stopped` instance is not gone); it creates or joins no device, and a linked device is paused with one event. No sensor is created: nothing starts monitoring by itself.
- **NetFlow raw records (H11)**: `flow_records_enabled` OFF → ingest and every view exactly as 1.10. ON → the collector also stores each decoded record (bounded by `flow_records_max_per_day`, over the cap the record is still summarised, its raw row is counted and dropped: `raw_records.capped` in `GET /api/flows/search/records/status?source=device`); the device source of the search reads the raw records inside their retention, the conversation summaries before.
- **Settings › Cloud** (tab id `cloud`): one part per provider; the AWS part holds 1.10's AWS tab content (connections, inventory, traffic logs); the device-list card is shared by every provider and follows the provider parts. `?tab=aws` redirects to `?tab=cloud`. The Features rows read "Cloud inventory" and "Cloud traffic logs".

### 12.4 Upgrade behaviour

Nothing stops or starts: every connection, account, source, sensor and exporter keeps its id, state and values; toggles and settings keep their values under the new names; credentials stay sealed exactly as they were (same ciphertext, same AAD). The flow-record store is renamed, not copied (hypertable / partitions kept). `cloud_inventory_devices_enabled` and `flow_records_enabled` are new and OFF. Clients of `/api/aws/*` must move to the new paths (upgrade notes list each).

### 12.5 Tests

Backend, both DB modes: 0055 up / down / up with every renamed table, the two address tables, `flow_exporters`, the sensors and the settings rows dumped before upgrade and after downgrade and compared byte for byte (rows, columns, constraints, indexes), with realistic seed data (connections with sealed secrets, accounts, resources, changes, address rows of both kinds, sources with objects and tail rows, interfaces, records in the hypertable / partitions, cloud exporters with minute rows, a state sensor, toggles ON); refusal and forced downgrade; the renamed record store still writes and is searched; the one test / policy endpoints per target; the search engine with both sources; NetFlow raw records OFF = nothing stored, ON = stored, capped, retention; H12 sync (create, auto-join on IP + name, IP only → pending, approve / reject, gone → paused, nothing monitored, 2 000 instances). Full backend on ts. Frontend: vitest (Cloud tab, `?tab=aws` redirect, search source, device-list card, matches, the new settings with HelpTips, he / en). E2E: the AWS / flow specs on the new paths; i01 with the allowance `AWS_ADDITIONS settings-tab:aws` adapted to the Cloud tab label and `features-row:aws_flow_logs` to the renamed row (no new allowance). Screenshots before (0135f567) and after. No real AWS: the repo's fake AWS / fixtures only.

### 12.6 VPN connections (owner decision 2026-12-30, per H12)

VPN connections are in 1.11: they enter the cloud device list behind the same `cloud_inventory_devices_enabled` setting (OFF by default), kind `router`, as the NAT and transit gateways. **No migration** (`cloud_resources.type` is free text; the head stays 0055).

- **Inventory:** one registry entry, `vpn_connection` ← `ec2:DescribeVpnConnections` (read-only). AWS does not paginate this call (no `MaxResults` / `NextToken`): it is sent once per region, never truncated by the page cap, and the account Test probes it without `MaxResults`. Errors, throttling back-off, storage in `cloud_resources` / `cloud_resource_changes`, the two-miss deletion rule and per-call error codes are the registry's, as for the NAT and transit gateways; the call refused alone shows by its name (en / he, the inventory card's region errors and the Test's "Missing permission") and changes nothing else. Kept: ids, type, category, routing options, each tunnel's outside address and UP / DOWN. The answer's pre-shared keys and customer gateway configuration are dropped while reading.
- **Cloud devices:** addresses = the tunnels' outside addresses; auto-join unchanged (address AND name of exactly one device, else pending). A VPN connection gone from the inventory, or still listed as `deleted`, pauses its device with one event (the same `GONE_STATES` rule covers instances, NAT and transit gateways, §12.3). The address index `cloud_addresses` is unchanged: it indexes ENI addresses for the flow views, and a VPN connection has no ENI (its outside addresses never appear in a VPC flow-log record).
- **Resource-state sensor:** offered for `vpn_connection` the way the transit gateway attachment is (a `resource_type` of the one `cloud_resource_state` sensor; never created automatically). Its status follows the connection's own state (`available` = up), a natural fit. The tunnels' UP / DOWN is shown in the message only ("tunnels up: 1 of 2"): turning two tunnel states into one status (all up? at least one?) is a policy choice, and the telemetry is only as fresh as the last refresh.
- **Policy:** `netmon/aws/policies.py` renders the inventory policy from the registry, so it lists `ec2:DescribeVpnConnections`; the setup guide (en / he) and the upgrade notes carry the same list. Still read-only (tested: every action is `Describe*` / `Get*`, no wildcard).
- **Not done:** VPN connections are not drawn on the map (listed and searched); customer gateways and virtual private gateways are not read.
- **Tests:** backend `test_cloud_vpn.py` (projection without keys, present / none / refused alone / not paginated, change log, devices join / pending / gone / `deleted`, the sensor, the policy) on both DB modes; vitest (the devices card with a VPN row, en / he); e2e i60 (a VPN in Resources, a refused `DescribeVpnConnections`, the action list).

## 13. Stage E — new coverage (plan, 2026-12-30)

Scope (§7 row E, owner decisions H4 and H5): Hyper-V over WinRM (read-only), Linux over SSH (a key by default, or an encrypted password), hardware through Redfish (HTTP GET only) and IPMI (read commands only). Base: stage I (head `0055`). **No migration**: the credential tables take any kind name (`^[a-z][a-z0-9_]{1,31}$`), the binding-only sensor types `ssh_query`, `redfish`, `ipmi` and the sources `ssh`, `redfish`, `ipmi` exist since `0033` / `0046`, and the SSH host keys already have their table (`ssh_host_keys`, config backup).

### 13.1 One model: four schema-2 templates on stage B's sensor-per-service model

Each collector is a shipped schema-2 template, linked like every other template (one link per device, sensors per service, instance sets as discovery rules). Nothing is linked by itself.

| Template | Source / query kind | Device kind (`applies_to`) | Sensors | Discovery rules (instance sets) |
|---|---|---|---|---|
| `hyperv_host` | `winrm`: `wmi_class` (namespace `root/virtualization/v2`), `perf_counter`, `service_state` (existing kinds) | hypervisor | VMM service (`vmms`), hypervisor CPU (`Hyper-V Hypervisor Logical Processor` `_Total`), running VMs, VM health summary | virtual machines (`Msvm_ComputerSystem` with `Caption = 'Virtual Machine'`: state, health, uptime) |
| `linux_server` | `ssh`: new kind `ssh_read` | server, vm | uptime, load, CPU, memory, swap, failed systemd units | file systems (`df -P`), network interfaces (`/proc/net/dev`) |
| `redfish_bmc` | `redfish`: new kind `redfish_get` | bmc | systems (power, health, processors, memory), managers (BMC firmware, health), power supplies, power control (watts) | temperatures, fans |
| `ipmi_bmc` | `ipmi`: new kind `ipmi_read` | bmc | chassis status (power, faults, intrusion), FRU (product, serial — attributes) | SDR sensors (temperature, fan, voltage, power … with the BMC's own status) |

### 13.2 Read-only, enforced in code

- **WinRM (Hyper-V)**: the existing WS-Man client (Identify / Enumerate / Pull / Release only; WQL built from typed fields; the WMI deny-list). The template uses only `wmi_class`, `perf_counter`, `service_state`; no method call.
- **SSH (`ssh_read`)**: a query names a **catalog command id** (`loadavg`, `meminfo`, `cpu`, `uptime`, `os_release`, `df`, `netdev`, `failed_units`), never a command line. The catalog maps each id to a fixed argv; the session sends only an argv that is in the catalog (a second check at the wire; anything else raises before a byte is sent). Exec channel, no shell, no PTY, no sudo, no environment, no agent / X11 / port forwarding. Every catalog program is `cat` of a `/proc` or `/etc` file, `df`, or `systemctl list-units` — none changes state. Tests prove a write (`reboot`, `rm`, `systemctl restart`, a `;` / `|` / `$(`) is refused.
- **Redfish (`redfish_get`)**: a query names a **resource** of the DMTF schema (`systems`, `managers`, `temperatures`, `fans`, `power_supplies`, `power_control`); the collector walks the standard paths from `/redfish/v1` (`Systems`, `Chassis`, `Managers`, members, then `Thermal` / `Power`, with the newer `ThermalSubsystem` / `PowerSubsystem` and `Sensors` as generic fallbacks). The HTTP client has one method, GET; it refuses any other method and any path outside `/redfish/v1` or a link that leaves the BMC's own origin. No vendor code.
- **IPMI (`ipmi_read`)**: `ipmitool` (`lanplus`, privilege level **USER**) with an allow-list of exact sub-commands: `sdr elist full`, `chassis status`, `fru print 0`, `mc info`. The argv is built from the list only; `chassis power`, `chassis bootdev`, `raw`, `set`, `user`, `lan set`, `sol` … are refused before anything runs (tests). The password reaches ipmitool through its environment (`-E`, `IPMI_PASSWORD`), never the command line. Cipher suite 0 and an empty password are refused (§10 risk); the form warns that IPMI 2.0 authentication is weak.

### 13.3 Credentials: stage G's one list

| Collector | Credential kind | Notes |
|---|---|---|
| Hyper-V | `winrm` (existing) | the hypervisor kind's form gains the WinRM section |
| Linux | `ssh` (existing, the config backup's) | key (default) or password, both sealed; the device's pinned host key in `ssh_host_keys` is the same one config backup pins (TOFU, refused on change; "accept the new key" as on Config backups) |
| Redfish | `http_api` (existing, the BMC's HTTPS API) | basic login; TLS verify or a pin (checked before any request) |
| IPMI | **`ipmi` (new kind)** `{username, password, port (623), cipher_suite (3, 8, 12, 17; default 17)}` | node table, sealed write-only password; in the profiles list and on the BMC kind's form |

Connection health: every collector writes `infra_collection_state` per (device, source), so `ssh`, `redfish`, `ipmi` and the Hyper-V `winrm` rows appear on the connection-health page without new code; SSH manual credentials show as "manual".

### 13.4 Toggles (§5 / H13 count)

The count of §7 row D / H13 (11 with H6) cannot take four more top-level toggles. **As built (owner question E-Q1):** one toggle `server_collectors` ("Server and hardware collectors", OFF) in the Infrastructure card of Settings › Features, with four switches nested under it (`hyperv`, `linux_ssh`, `redfish`, `ipmi`, each OFF; disabled while the parent is OFF — the existing nested-toggle pattern). A collector is ON only when both are ON. While OFF: its template is not listed and cannot be linked (`409 feature_disabled`), the `ipmi` credential kind is not offered for new profiles (existing ones stay readable and deletable), its sources are not collected and an existing link's sensors read unknown "<collector> is off" (nothing deleted; ON again resumes). With every new switch OFF the product is exactly stage I's.

### 13.5 Settings (bounds, no fixed ceilings)

`infra_ssh_connect_timeout_s` (15), `infra_ssh_command_timeout_s` (30), `infra_redfish_timeout_s` (15), `infra_redfish_max_members` (256 members followed per collection), `infra_ipmi_timeout_s` (10, ipmitool `-N`), `infra_ipmi_retries` (1, `-R`), `infra_ipmi_max_processes` (4 ipmitool processes at a time). Concurrency per device stays `infra_sessions_per_target`; intervals are each query's `interval_s` (per sensor as today); the answer size is `infra_response_max_bytes`.

### 13.6 Tests

Simulators: WinRM — the WS-Man simulator with a Hyper-V capture (namespace `root/virtualization/v2`, synthetic); SSH — a local OpenSSH `sshd` (key and password, host-key pin and change) plus an asyncssh test server; Redfish — an HTTP mock of the DMTF mockup shape (both Thermal/Power and the newer subsystems); IPMI — OpenIPMI's `ipmi_sim` (lanplus) with `ipmitool`. Backend both DB modes: kinds, catalogs and allow-lists (writes refused), templates load, link + collect per collector, toggle gate (list, link, collection), credential kind `ipmi` (sealed, never returned, audit masked), connection health rows; full backend on ts. Frontend vitest: toggles nested, form by kind (hypervisor + WinRM, bmc + IPMI), IPMI fields with HelpTips (he / en). E2E: i01 unchanged (the new switches are in the Infrastructure card, OFF), form by kind, IPMI profile. Screenshots before (c8bc7a6d) and after.

### 13.7 As built (differences from the plan above)

- **Templates**: `redfish_bmc` reads the BMC (Managers) as a discovery rule `managers` (health; firmware, model as
  attributes) instead of one scalar sensor; its power sensor adds a non-rollup channel so a BMC without
  PowerControl reads "no data", not 0 W. `ipmi_bmc` adds the FRU read (`fru print 0`) and the BMC (`mc info`) as
  one-row discovery rules whose attributes are the identity (product, serial, part; firmware, IPMI version), and a
  chassis-intrusion channel.
- **Linux host key**: the pin is the config backup's `ssh_host_keys` row; its read / accept / reset endpoints work
  while config backup **or** the Linux collector is ON, plus `GET /api/devices/{id}/ssh-host-key`; the device page
  shows the card while Linux is ON and config backup is OFF. `systemctl` on a host without systemd reads
  `not_present` (found against a real sshd in a container).
- **Form by kind**: a hypervisor offers WinRM only while Hyper-V is ON (OFF: the stage G form unchanged); a BMC
  lists IPMI, whose section exists only while the IPMI collector is ON.
- **Packaging**: `ipmitool` in the image and in `deploy/linux/install.sh` (best effort).
