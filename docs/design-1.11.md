# 1.11 design note — linked templates, discovery rules, fewer switches

Status: **plan only, for the owner's approval of the slices. No code before that.**
Base: aws-infra c864310a (alembic head `0049`). Concepts follow the usual "template / linked item / discovery rule / prototype" model of mature monitoring tools; nothing is copied from any product.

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
6. **Nested templates** — a template may `include:` other templates. Linking the parent creates child links (`parent_link_id`). Cycles and duplicate items are refused at load and in preview.

## 2. Data model change

Evolve, don't replace: `template_bindings` already has most of what a link needs.

| Change | Detail |
|---|---|
| `template_bindings` → serves as **link** table for both schemas | add `schema` smallint (1\|2), `parent_link_id` (FK self, SET NULL), `discovery` jsonb (per‑rule state for schema‑1). Keep table name in 1.11 (renaming buys nothing and breaks downgrade). `template_id` widened 32→64 to fit schema‑1 ids. |
| `sensors` | add `link_id` (FK template_bindings ON DELETE SET NULL), `item_key` text, `overrides` jsonb `{}` (list of user‑changed fields). Index (link_id, item_key) unique where link_id not null. **`origin` stays and is still written** (dual‑write) so a downgrade is exact. |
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
8. **Downgrade 0050→0049**: refused unless `NETMON_FORCE_DOWNGRADE=1` (house rule). Everything that existed in 1.10 is restored **exactly**: `template_bindings` columns/values, `infra_instance_sets`, `infra_instances`, ש5 `device_template_sync` rows, the `feature_infra_*_enabled` settings and the 13 protection keys (old tables and keys are never altered in 1.11, only read; `origin` is still written). New tables and columns are dropped. **Documented in advance** (upgrade notes and the refusal text): links, rules and overrides created only in 1.11 for schema‑1 sensors are lost on downgrade; those sensors remain as ordinary 1.10 sensors with `origin` set.
9. **Tests for 0050** (both DB modes): up/down/up; an **up → down test with a 1.10 data fixture** that dumps every 1.10 table (bindings, sets, instances, template sync, settings, sensors, channels) before upgrade and after downgrade and compares them **byte for byte**; a test that after upgrade no sensor that was paused / "Feature off" / disabled in 1.10 starts collecting (area toggles removed → those links stay paused with the resume prompt), and no sensor that was running stops.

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

- **D1 SQL/Exchange/SharePoint** — *Recommended:* remove the cards, pages and their settings sections; keep the 7 templates as ordinary linked templates (generic device page shows their sensors), keep collection. *Alternative:* remove the whole feature (needs a migration that pauses and then deletes those sensors — more risk, breaks "nothing stops silently").
- D2 protections merge as in §5.
- D3 gone objects: default keep forever (paused + "gone"); optional per‑rule automatic removal after N days (opt‑in, N bounded by a setting, one event per removal). *Recommended:* as stated.
- D4 Linux SSH auth: key‑based only (recommended) or also password.
- D5 Hardware: Redfish first (recommended, GET only); IPMI later.

## 7. Slices (order, relative size; 100 = whole 1.11)

| # | Slice | Size | Depends |
|---|---|---|---|
| 1 | Data model + migration 0050 + upgrade report; no UI change; dual‑write `origin` | 14 (L) | — |
| 2 | Links for schema‑1: device "Templates" tab, linked badge, overrides, unlink keep/remove/pause with preview | 12 (L) | 1 |
| 3 | Thresholds: prototype + sensor "follow template" for both schemas | 6 (M) | 1 |
| 4 | Discovery rules: one model for snmp_table/interfaces/sets/inventory, prototypes, gone = paused + kept (removal opt‑in); ש5 folded in | 14 (L) | 1,2 |
| 5 | Nested templates (`include:`), cycle checks, preview | 7 (M) | 2 |
| 6 | Protections 13 → 8 with exceptions | 4 (S) | 1 |
| 7 | Remove the 5 area toggles (UI, gates, docs); nothing that was OFF starts (paused + resume prompt, covered by the 0050 test) | 6 (M) | 1,6 |
| 8 | SQL/Exchange/SharePoint cards removed (per D1) | 7 (M) | 2,7 |
| 9 | Hyper‑V template (WinRM, read‑only Get‑VM*/Get‑VMHost) | 7 (M) | 2,4 |
| 10 | Linux over SSH: collector (read commands) + template | 11 (L) | 2,4 |
| 11 | Hardware via Redfish: collector (GET) + template; SNMP iDRAC/iLO stay | 9 (M‑L) | 2,4 |
| 12 | Docs (en/he), help keys, upgrade notes, full e2e incl. upgrade from 1.10 with data | 3 (S) | all |

Each slice = its own commits with tests in both DB modes, one SHA per slice when green; 1–3 can ship alone without changing what a 1.10 user sees.

## 8. Risks

- Schema‑1 sensors without a stable identity → stay standalone (reported, not hidden).
- Merged protections could hide a per‑area difference → exceptions are visible and audited.
- Large sites: migration backfill batched (setting for batch size), runs under the migration lock; measured on a 10k‑sensor fixture before release.

## 9. Not part of the slices (backlog for 1.11)

- `/api/flows/top*` and the other older flow screens: `limit` is capped by a fixed `LimitQ` (`le=100`, `backend/netmon/api/flows.py`) — becomes a setting (default 100) under the no-hard-ceilings rule; pre-1.10, found in the 1.10 ceilings audit.
