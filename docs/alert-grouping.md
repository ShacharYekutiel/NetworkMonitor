# Per-device alert grouping (release 1.8.0)

When several sensors of the same device fail together, send **one** notification per channel saying the device
probably went down (or has multiple problems), instead of one notification per sensor. Release 1.8.0 also shows
**pending notifications**: that a notification is being held, why, and until when.

- Normative semantics (tables, state machine, engine rules G1–G6, hold reasons, timing, worked timelines,
  composition, migration): [data-model.md § [grouping]](data-model.md#grouping-per-device-alert-grouping-release-180).
- API contract (settings, overrides, rule field, incident endpoints, pending-notification fields, events, chat ack,
  webhook payload, permissions, WebSocket): [api.md § [grouping]](api.md#grouping-per-device-alert-grouping).
- This file: the owner's decisions, the final behaviour, upgrade behaviour, task split, tests, acceptance tests,
  edge cases, message and UI texts. **There are no open questions**; everything below is final for 1.8.0.

Release 1.8.0 (branch `rel-1.8.0`: `alert-grouping` + `rule-existing-problems` + release 1.7.0 merged). Migration
`0023_alert_grouping`, `down_revision = "0022"` (1.7.0's `0022_user_preferences`); its events kind check keeps every
kind of `0022` (including 1.7.0's `sensor_flapping`) plus `alert_grouped`, `notification_held`. Existing problems on
rule create / enable follow as `0024_rule_existing_problems`. E2E specs `101`–`108` (grouping) and `109` (existing
problems).

## Owner decisions → where they are met

| # | Decision | Where |
|---|---|---|
| — | Threshold N: at least **3** problem sensors on the device; overridable per device, inheritable device ← group ← global with a per-level override, shared resolver `services/inherited.py` | data-model § Overrides; api § Types |
| — | Protections ON by default with an off switch (project rule) | settings key `alert_grouping_enabled` = true, overrides `off`, rule mode, W = 0 (§ Upgrade behaviour) |
| — | Modes WAIT (default) and IMMEDIATE, global default + per rule | settings `alert_grouping_mode`, `alert_rules.grouping_mode`; data-model G1.2 |
| Q1 | The collection window W (30 s) starts **after** the rule's `delay_s`: first message at `delay_s + W`; a single-sensor alert is held for W too. The cost is stated; W configurable with the same inheritance, 0 = no wait | data-model § Timing rules (cost paragraph), G1.1 (W = 0); D3 |
| Q2 | "Multiple problems" incident whose ping sensor fails later → **one** update "the device no longer answers at all"; never a second | data-model G6; stage `incident_update`; D7 |
| Q3 | Silent join limited to **24 h** from the incident's start (setting, same inheritance); afterwards a new failure starts a new incident with its own message | data-model G1.0, `accepting`, `join_max_age_s`; D6 |
| Q4 | At most **one** "partially recovered, still failing: …" per incident; after it no per-sensor recovery messages, only the final "all recovered" | data-model G5; D8 |
| Q5 | AI notes on incident messages are **not** in 1.8.0 | § Later |
| Q6 | Pending-notification visibility: UI "notification will be sent in X s"; event log records each hold and why (rule delay, parent dependency, collection window, flapping, maintenance); sending unchanged; label for a message after a flapping hold | data-model § Pending notification visibility; api `PendingNotification`, `notification_held`, `sensor.pending`; § Labels |

## Final behaviour (summary)

1. **Who is grouped.** A device is grouped when its resolved switch is on (default: on) and it has at least N
   (default 3) enabled, non-paused sensors. Others behave exactly as in 1.7.0.
2. **Collecting.** When the first problem notification of such a device is due (after its rule delay and the
   dependency hold), a device incident opens and holds it for W (default 30 s). Every other sensor of the device whose
   notification becomes due within W is held too. **Even a lone failing sensor waits W**, because nobody knows yet
   whether others will follow.
3. **Decision at the window end.** At least N sensors → one message per channel: "DEVICE PROBABLY DOWN" (the ping
   sensor is down, or every sensor is down) or "MULTIPLE PROBLEMS", listing the sensors routed to that channel.
   Fewer → each held sensor gets its normal individual message at that moment.
4. **Afterwards (24 h).** Sensors that fail later on the same device join the incident **silently** on the channels
   that received the incident message (an `alert_grouped` event records it), for 24 h from the incident's start.
   After 24 h a new failure opens a new incident with its own message.
5. **One update.** If the incident was announced as "multiple problems" and the ping sensor fails later (or every
   sensor ends up down), **one** "UPDATE — device probably down: it no longer answers at all" goes out (after the
   ping sensor's own delay + W). Never a second one for that incident.
6. **Recovery.** At most **one** "PARTIALLY RECOVERED — still failing: …" per incident (when the device is reachable
   again, or fewer than N sensors still fail, after a short settle time); after it no per-sensor recovery
   messages; then one final "DEVICE RECOVERED — all N sensors recovered". If everything recovers together, only the
   final message.
7. **Escalations and reminders** are combined per incident and channel; **acknowledge** acknowledges the whole
   incident (also from the Telegram button / chat link); **maintenance**, the **dependency hold** and **port
   flapping** keep working and are applied before grouping.
8. **Visibility.** Every sensor whose notification is held shows "Notification held (reason) — will be sent in X s",
   and the event log has a `notification_held` line per hold with the reason. Messages sent after a flapping hold
   carry "(after flapping)" / "(לאחר ריפרוף)" in every channel.
9. **Bound per channel and incident:** problem (or summary) + at most one update + at most one partial + one final,
   plus the escalations and reminders the rules ask for.

## Decisions

**D1 — The incident is a layer on top of `alert_state`, not a replacement.** Rows are still created, changed and
deleted by `apply_event` exactly as today, so rule matching (`on_statuses`, severities, sensor rules), `delay_s`, the
dependency hold, acknowledgement, maintenance and flap suppression keep deciding *whether* a sensor's problem is
sendable. Grouping only changes *how a sendable problem is delivered*. A device whose grouping is off runs no
incident code (guard at the top of the incident hook), so its path is 1.7.0's.

**D2 — One device incident; messages fan out per channel.** N counts distinct sensors of the device that have a
sendable row (not every failing sensor): a sensor no rule would notify about cannot cause noise, so it neither counts
nor is listed — it is shown as "also in a problem on this device". Each channel receives one message listing only the
members routed to it by its rules; a sensor matched by two rules on the same channel is listed once.

**D3 — The window starts when the first row is due, after its rule delay (Q1).** `delay_s` keeps its meaning exactly
(a blip shorter than the delay never becomes a member), and grouping adds at most **W** to any problem message,
because the window is fixed and does not extend. The price, stated in the docs and the UI: on a grouped device every
first problem message, also a single sensor's, is W later than in 1.7.0. W is configurable per device / group /
global (0–300 s); **W = 0 means no wait**: grouping then happens only when N sensors are due in the same engine pass,
and silent joins into an already notified incident still apply. IMMEDIATE mode keeps grouping without delaying the
first alert of a rule.

**D4 — The mode belongs to the rule; IMMEDIATE means "the rule's first alert of the incident at once".** At the
decision, a channel that already received an immediate alert gets an `incident_summary` (only if it has a member it
has not been told about); other channels get `incident_problem`. Below N, held rows are sent individually at the
decision.

**D5 — A channel that never received an incident message stays on the individual flow.** Per member the incident
stores `incident_channel_ids`; on those channels the member's escalation / reminder / recovery are incident
messages, on its other channels everything is today's individual flow (timeline T6). "Join silently" therefore means
silent on channels that know about the incident, today's alert on channels that do not.

**D6 — Silent joins are limited by age (Q3).** An incident accepts new failures (`accepting`) from opening until its
partial recovery, its close, or the first new failure arriving `A` hours (default 24, 0 = no limit, same
inheritance) after `opened_at`. That failure, and every later one, goes to a new incident with its own message; a
member whose problem merely continues (down ↔ warning) stays where it is; a member that recovered and re-fails after
A is *handed over* to the new incident and counts as recovered in the old one. The unique index is on `accepting`,
so a device has at most one accepting incident and may have older active ones finishing on their own.

**D7 — One update, only "multiple problems → probably down" (Q2).** Triggered by the reachability (ping) sensor's
`down` (or the last sensor going down) on a notified, accepting "multiple problems" incident; evaluated at that
sensor's own due time + W so it respects its delay and the dependency hold and lists what failed with it. Not sent
while acknowledged, in maintenance, after the partial recovery, or when the device answers again by then; a skipped
update is not used up, a sent one is final. No other wording change sends a message.

**D8 — Partial recovery: at most one per incident (Q4)**, after a sliding settle window (W after the latest
recovery, capped at 10 W after the trigger), triggered by the first of: the device is reachable again (it was
"probably down" and the ping sensor is up) or fewer than N members still fail. If everything recovers within the
settle window, only "device recovered" is sent. After the partial: no per-sensor recovery messages on incident
channels, no new sensors; members re-failing within A stay silently. A channel that only ever got a sensor's
individual alert (D5) still gets that sensor's individual recovery — it was never told about the incident.

**D9 — Escalations and reminders are combined, earliest wins.** The earliest member escalation escalates the incident
once per escalation channel and consumes the other members' escalation timers for that channel; reminders go per
channel at the shortest repeat interval among the rules routing members to it and realign all those rows. An
escalation is never sent before the grouped message.

**D10 — Acknowledge acknowledges the incident.** It sets the standard sensor acknowledgement on every member in a
problem (one `acknowledge` event each, with `incident_id`) and marks the incident acknowledged; members joining later
are covered (no messages, timers cleared). Recoveries are still sent. Incident messages carry an incident token in
the existing `a1.` format with `sensor_id = 0` and `event_id = incident id` — no new token version.

**D11 — Wording is computed from facts at send time.** "Probably down" = the device's reachability sensor (the
dependency definition: lowest `(sort_order, id)` enabled ping sensor) is `down`, or every enabled, non-paused sensor
is `down`. Otherwise "multiple problems". Warning never means down.

**D12 — Persistence and at-least-once mirror today's rows.** Held rows have `due_at = NULL` and `incident_hold =
true`; the incident's `decide_at` / `update_due_at` / `recovery_check_at` wake the loop; incident sends carry
`sending_since` / `sending_stage`; `recover_inflight` re-arms an interrupted grouped message *as a grouped message*.
A failed channel is not retried (today's guarantee: a visible `notification` event).

**D13 — ON by default as a plain setting, not a feature toggle.** The 2b-3 feature framework treats every feature
as OFF by default (`FeatureManager.load`, `reset()`), so grouping uses the settings key `alert_grouping_enabled`
(default true) as the global level of the inherited on / off, like the 1.7.0 protections. Turning it off (or an
override `off`) releases collecting incidents at once (individual messages) and lets notified incidents finish.

**D14 — Overrides reuse the 1.7.0 pattern** for four keys (on / off, N, W, A): `inherit` / `on` / `off` plus a
nullable value per key, group and device; first deciding level wins (device → group → parent groups → global);
`Resolved<T>` with source in the API; one shared resolver `netmon.services.inherited.resolve`. No sensor level.

**D15 — Hold visibility is bookkeeping only (Q6).** The engine records on each `alert_state` row why its problem
notification is not sent yet (`hold_reason`, `hold_since`, `hold_until`) at the exact places where it already
decides that, and writes one `notification_held` event per sensor and hold start (switch
`alert_hold_events_enabled`, default on). The API derives `PendingNotification` (with an *estimated* send time that
includes the collection window that will follow a delay). "Flapping" is the 2b-3 port flap suppression — the only
flapping that holds a notification; 1.7.0's sensor-flapping collapse hides log rows only. Held-event rows follow
the 1.7.0 visibility of the status change they belong to, so a hidden blip does not reappear through them.

**D16 — Naming.** "Device incident" (`device_incidents`, `/api/device-incidents`, `device.incident`) because
`/api/incidents` already exists for the 3b AI correlation. The two are independent.

**D17 — Not in scope:** grouping across devices (dependencies and AI correlation cover that), a sensor-level
override, per-rule opt-out beyond IMMEDIATE, pending visibility for escalations / reminders / recovery delays (see
§ Later).

## Upgrade behaviour (existing installs)

Migration `0023` adds columns and tables only and writes **no settings rows**, so an upgraded install reads the code
defaults: `alert_grouping_enabled = true`, N = 3, W = 30 s, A = 24 h, mode `wait`, `alert_hold_events_enabled =
true`; every group / device override is `inherit`; every rule's `grouping_mode` is NULL. Exactly this changes after
the upgrade:

1. **Devices with at least 3 enabled, non-paused sensors** (all others: no change in sending):
   - every **first problem message** of a sensor is sent **30 s later** than in 1.7.0 (after the rule's `delay_s`),
     also when only one sensor fails;
   - when 3 or more sensors of the device have their notification due within those 30 s, each channel gets **one**
     device message instead of one per sensor; webhooks receive `event: "device.incident"` (a new event type) instead
     of several `sensor.status_changed` — an integration that only understands the old types must be adapted or the
     device / group set to `off`;
   - sensors failing later on the device (within 24 h) are **not** announced separately on channels that got the
     device message; at most one update "no longer answers at all";
   - recovery: at most one "partially recovered" and one "device recovered" message instead of one per sensor;
     escalations and reminders become one per channel for the device;
   - an incident acknowledge (new button on device messages) acknowledges all its sensors.
2. **Problems already in progress at upgrade time:** rows already notified (sent before the upgrade) are not members
   of any incident and finish individually (escalation, reminders, recovery as in 1.7.0); they do not count towards
   N. Rows still waiting for their rule delay are grouped normally when due.
3. **All devices:** sensors with a held notification show "Notification held …" in the UI; the event log gains
   `notification_held` lines (and `alert_grouped` lines on grouped devices); email and Telegram messages sent after
   a flapping hold carry "(after flapping)" as Teams already did.
4. **Nothing else changes:** rules, channels, delays, maintenance windows, dependencies, chat-ack links of earlier
   messages and existing webhook types keep working; 1.7.0 can run on the upgraded database (downgrade releases held
   rows).

The upgrade page of the release notes and the Settings → Alerts → Alert grouping card state items 1–3 in one
paragraph with a link to the card.

**How to turn it off**

| Goal | Where |
|---|---|
| Exactly 1.7.0 sending everywhere | Settings → Alerts → Alert grouping → "Group alerts per device" off (`alert_grouping_enabled: false`). With no `on` override (none exist after an upgrade) every device sends as in 1.7.0. |
| Off for some devices only | group or device form → Alert grouping → Off (`alert_grouping.grouping: "off"`); inherited by everything below a group |
| Grouping but no extra wait for a rule's first alert | alert rule form → Grouping: Immediate (`grouping_mode: "immediate"`) |
| No wait at all (accepting much less grouping) | collection window 0 (global, group or device) |
| No `notification_held` lines in the event log | "Record held notifications in the event log" off (`alert_hold_events_enabled: false`); the UI indicator stays |

## Task split (parallel work)

The contract (this file, data-model, api) is fixed first; backend, frontend and QA work against it in parallel.
Backend B1–B3 land first (a day) so B4–B8 and the frontend's real API calls can start; the frontend starts at once
with mocked responses from the api.md examples.

### Backend

| Task | Files | Notes |
|---|---|---|
| B1 Migration and models | `backend/netmon/migrations/versions/0023_alert_grouping.py` (new); `backend/netmon/models/alerts.py` (`DeviceIncident`, `DeviceIncidentMember`, `AlertRule.grouping_mode`, `AlertState` incident / hold columns); `backend/netmon/models/inventory.py` (`Group` / `Device` override columns); events model (`incident_id`, `hold_reason`, `hold_until`, `cause_event_id`) | down_revision `"0022"` (1.7.0 head; planned as `0022` on `"0020"`, renumbered at the 1.8.0 integration) |
| B2 Settings | `services/settings.py` (6 keys, defaults, validation), `api/settings.py` | **not** in `services/features.py`; a change of `alert_grouping_enabled` → `rt.alerts.grouping_changed(None)` |
| B3 Resolution | `services/inherited.py` (new: generic `resolve(levels, keys)`), `services/alert_grouping.py` (new: `effective(session, device_ids)` for the four keys, sensor counts, reachability sensor, `kind(...)`) | If 1.7.0 is merged first: move the generic part of `services/noise_override.py` into `inherited.py` and make both use it. If not: write `inherited.py` with the identical algorithm and switch `noise_override` to it at merge (QA keeps both suites green). |
| B4 Engine | `alerts/incidents.py` (new: G1–G6 planning as functions over loaded rows / incidents / members, no I/O, unit-testable), `alerts/engine.py` (`_claim` loads due incidents `FOR UPDATE SKIP LOCKED` and the devices' incident context; `_plan` calls the incident planner when grouping is effective; `_send_all` per-channel incident payloads and keys `("incident", id, stage, seq, channel)`; `_apply_results`; `_notification_sent_events` device-level rows; `_next_due` includes `decide_at`, `update_due_at`, `recovery_check_at`; `recover_inflight` incidents first; `acknowledged` clears `incident_hold` and hold columns; `apply_event` additions incl. the update trigger; `grouping_changed(device_ids \| None)`) | the only module with behaviour risk: a device with grouping off must not touch new code except the hold bookkeeping |
| B5 Hold visibility | `alerts/holds.py` (new: hold column values per step, `notification_held` event rows and messages, `pending_for(session, sensor_ids, now)` → `PendingNotification` incl. `next` / `expected_send_at`, maintenance end from `MaintenanceTracker.window_for`, flapping earliest end from the 2b-3 tracker); calls from `apply_event`, `_plan` (maintenance / flap branches), G1.2, G2, acknowledge; WS `sensor.pending` | never changes `due_at`, `sending_*` or any send decision (tests compare send times with B5 on and off) |
| B6 Templates | `alerts/templates.py` (incident subject / text / HTML / Telegram incl. `incident_update`; **"(after flapping)" label for individual and incident email / Telegram**), `alerts/teams.py` (incident card), `chatack/service.py` (`ACK_STAGES` + incident stages, `decorate_payload` incident token) | individual templates otherwise untouched (golden tests) |
| B7 Chat ack | `chatack/service.py` (`incident_of`, `acknowledge_incident`), `api/chatack.py` (resolve / acknowledge variants), `chatack/telegram_poller.py` (`sensor_id == 0` branch) | token module unchanged |
| B8 API | `api/device_incidents.py` (new router), `schemas/grouping.py` (new), `api/groups.py`, `api/devices.py`, `api/alert_rules.py`, `api/events.py` (`kind`, `incident_id`, `hold_reason` filters), `api/sensors.py` (`pending_notification(s)`), `api/tree.py`, `services/serialize.py` (`device_out`, `group_out`, `sensor_out`, `event_out`, tree), `services/audit.py` actions, WS `device_incident.updated` | device / group override change and tree moves call `rt.alerts.grouping_changed(device_ids)`; `pending_for` is one query for a page of sensors |
| B9 Retention | `services/retention.py` | closed incidents older than `event_retention_days` |
| B10 Tests | `backend/tests/test_alert_grouping.py`, `test_alert_grouping_engine.py`, `test_alert_grouping_api.py`, `test_alert_grouping_templates.py`, `test_alert_holds.py` (new); **existing engine tests** that put ≥ 3 sensors on one device and assert 1.7.0 send times set `alert_grouping_enabled = false` in their setup (they test the off path) | list below |

### Frontend

| Task | Files |
|---|---|
| F1 Types and endpoints | `src/api/types.ts`, `src/api/endpoints.ts` (types of api.md § [grouping]) |
| F2 Settings | `src/components/settings/AlertGroupingSettings.tsx` under Settings → Alerts: switch, N, W (0 allowed, with the cost sentence), A, default mode, "Record held notifications" switch, the upgrade notice; `src/lib/settingsIndex.ts` |
| F3 Overrides | Group and device forms (`src/components/EntityForms.tsx`): on / off / inherit plus N, W, A each with "inherited from <group> (3)" — reuse 1.7.0's `NoiseOverride` UI generalised as `src/components/InheritedOverride.tsx` when 1.7.0 is merged, otherwise `src/components/grouping/AlertGroupingOverride.tsx` with the same look; `src/lib/groupingOverride.ts` |
| F4 Rule form | alert rule form: "Grouping" select — Default (global: Wait) / Wait / Immediate — with the computed sentence "First message about a device: after 90 s (delay 60 s + window 30 s)" using the global W (and "may differ per device") |
| F5 Incidents UI | `src/pages/DeviceIncidentsPage.tsx` (list with state / kind badges, filters `state`, group), `src/components/grouping/DeviceIncidentDetail.tsx` (members with roles and statuses, "joins until", messages timeline, ack / unack for admins only), device page banner from `active_device_incident`, sensor page line "Covered by device incident #12" / "covered by the incident acknowledgement", tree badge, route and nav entry under Alerts |
| F6 Pending indicator | `src/components/alerts/PendingNotification.tsx`: sensor rows (device page, sensor page, dashboard problem list, tree tooltip) show the line of § UI texts with a live countdown from `expected_send_at`; sensor page lists `pending_notifications` per rule; `sensor.pending` WS patches caches |
| F7 Events | `EventList.tsx` / `EventsPage.tsx`: `alert_grouped` and `notification_held` kind labels and icons (translated line from `hold_reason` / `hold_until` / `incident_id`), `incident_id` link, filters `incident_id`, `hold_reason` |
| F8 Ack page | `/ack#token` page: `kind: "device_incident"` variant (device, members, acknowledge button; read-only for viewers) |
| F9 i18n and live updates | `src/i18n/locales/en.json`, `he.json` (all new strings, RTL rules of conventions.md, `<bdi>` for names / hosts); `src/api/ws.ts` / `src/lib/liveCache.ts`: `device_incident.updated`, `sensor.pending` |
| F10 Tests | Vitest: override control resolution display (four keys), rule form sentence, incident detail roles, ack page variant, pending line for every reason / `next`, events rendering |

### QA

| Task | Files |
|---|---|
| Q1 | Review B10 against the test list; add missing cases |
| Q2 | `tests/e2e/specs/101-grouping-defaults.spec.ts` … `108-grouping-restart-upgrade.spec.ts` (incl. `106-pending-notifications.spec.ts`) and `tests/e2e/lib/labGrouping.ts` (a lab device with ping + HTTP + TCP sensors on one killable target, a second target for "HTTP only" partial recovery) — from § Acceptance tests |
| Q3 | Audit existing E2E specs that assert individual alert webhooks for a device with ≥ 3 sensors: set that device's override `off` in the spec setup (not globally, so the default stays exercised elsewhere) |
| Q4 | RTL / mobile screenshots of the incidents page, settings card, override control, rule form, pending indicator |
| Q5 | Upgrade check: migrate a 1.5.0 database (TimescaleDB and plain PostgreSQL), verify § Upgrade behaviour, downgrade (to `0022`, the 1.7.0 head) |

## Backend test list

Use the test clock, the engine's `sender` test hook and `idle()`; every test runs in both DB modes via the existing
fixtures.

**Off / compatibility**
1. `alert_grouping_enabled` false (no overrides): problem, recovery, escalation, reminder payloads and email /
   Telegram / Teams texts are byte-identical to golden copies taken from main (except the after-flapping label
   case, own golden); no `device_incidents` rows; `alert_state.incident_id` NULL; same send times.
2. Global on, device override `off` (and group `off` inherited) → identical to off for that device; global off,
   device `on` → grouped.
3. Device with fewer enabled non-paused sensors than N → no hold, sent at `T_due`.
4. Webhook payload of an ungrouped alert with grouping on is identical to off.
5. Defaults on a database with no settings rows: grouping on, N 3, W 30, A 24, hold events on.

**Resolution**
6. `inherited.resolve`: device → group → parents → global for each of the four keys independently; `on` under an
   `off` group; values from the nearest non-NULL level; sources and names; `too_few_sensors`; `effective`.

**WAIT / window**
7. Three sensors due within W → one `incident_problem` per channel at `decide_at`; `alert_grouped` × 3; one
   `notification_sent` with `incident_id`; rows' `notified_channel_ids`, `primary_sent_at`, `next_reminder_at`;
   members' `incident_channel_ids` / `recovery_channel_ids`.
8. Two sensors (N = 3) → released at `decide_at`, each with today's payload; members `released`; incident
   `released / below_threshold`.
9. One sensor → today's payload exactly W after `T_due`.
10. A held member recovers within W → row deleted, count drops, `growing → open`.
11. `delay_s` 60, W 30 (timeline T5): message at first failure + 90 s; a blip shorter than the delay never a member.
12. W = 0: three sensors due in one pass → grouped at once; three sensors due in three passes → three individual
    messages at `T_due`, no incident rows; a later failure on a device with a notified incident joins silently.
13. Held row's escalation due inside the window is deferred to `decide_at` and never precedes the problem message.
14. A held row's down → warning change keeps it held; the message shows `warning`.

**IMMEDIATE**
15. First row per rule sent at once (today's payload), summary at `decide_at` with `already_notified`.
16. Below N: first at once, second individually at `decide_at`.
17. Summary not sent to a channel whose only routed members were already notified (timeline T6).
18. WAIT rule and IMMEDIATE rule in one incident.

**Joins and age limit**
19. Join after notified → no send, `alert_grouped`, covered channels added, `primary_sent_at` set.
20. Joiner whose rule has a channel that never received the incident → today's individual alert to that channel
    only.
21. Join at `opened_at + A − 1 s` → silent; new failure at `opened_at + A` → old incident `accepting = false`, a new
    incident opens and is decided after W (timeline T8); A = 0 → joins at any age.
22. Member down → warning after A → stays in the old incident (not a new failure); member recovered and re-failing
    after A → `handed_over_to` set, counted recovered in the old incident, new incident.
23. Unique index: never two accepting incidents per device (concurrent passes).

**Routing and matching**
24. Two rules, two channels → per-channel member lists; global + sensor rule on the same channel → listed once.
25. Rule matching only Ping → one member → never grouped; the other failing sensors in `other_problems`.
26. `severities` filter (`alert_severity` ON): a warning sensor is not a member of a down-only rule; incident
    `severity` = highest listed; `severity_in_subject` on incident subjects.
27. Rule without `up` → no recovery recipients for its channels; rule with `on_statuses` `[warning]` only → only
    warning sensors are members.
28. Disabled channel skipped as today.

**Wording and update**
29. Ping down → `probably_down`; Ping up and three others down → `multiple_problems`; no ping sensor and every
    sensor down → `probably_down`; all failing but one warning → `multiple_problems`; reachability sensor not a
    member but down → `probably_down`.
30. Update (timeline T7): exactly one `incident_update` at Ping's `T_due` + W listing members incl. silent joiners;
    `previous_kind`; Ping flapping down / up / down → still one.
31. Update skipped (not used up) when Ping is up again at `update_due_at`, the incident is acknowledged, or in
    maintenance; sent at a later trigger. Never after the partial; never on a non-accepting (older than A)
    incident unless Ping is already a member.
32. Ping rule `delay_s` 60 and a dependency hold → `update_due_at` respects both.

**Recovery**
33. All members recover → one `incident_recovery` per recovery channel; no individual recovery on incident channels;
    rows deleted; incident `recovered`.
34. Partial trigger A (timeline T2): exactly one partial after the sliding settle; final later; no per-sensor
    recovery message in between (members recovering after the partial are silent).
35. Partial trigger B (failing < N) on a `multiple_problems` incident.
36. Everything recovers within the settle window → only the final.
37. Settle cap: recoveries every W − 1 s keep sliding until 10 W, then the partial is sent.
38. A member re-fails after recovering (within A) → rejoins silently (also in `partially_recovered`); final waits.
39. A new sensor failing after the partial → new incident; the old one finishes separately.
40. Recovery `delay_s` respected for the final.
41. Member channels that only had individual alerts get today's individual recovery, also after the partial.

**Escalation and reminders**
42. Earliest member escalation → one `incident_escalation` per escalation channel; other rows consumed; a later
    joiner's escalation to an escalated channel consumed silently; to a new escalation channel → sent.
43. Reminders per channel at the shortest repeat, realigned; acknowledged and suppressed members left out;
    `reminders_sent` counts.

**Acknowledge**
44. Incident ack: sensor acks with `acked_via_incident`, `acknowledge` events with `incident_id`, `sensor.ack`; no
    escalation / reminder / update; joiners silent and timers cleared; recoveries still sent; audit row.
45. Incident unack: removes only the acks it set and still in place; re-arms via `unacknowledged`.
46. Sensor ack of a held member → leaves the hold, not counted, pending cleared.
47. Chat ack: incident token encode / decode (`sensor_id` 0); Telegram press acks the incident; viewer press refused;
    stale after close; already acknowledged; `/api/chat-ack/resolve` incident variant; sensor tokens and the [3]
    vectors unchanged.
48. `409 incident_closed`, `409 not_acknowledgeable`, viewer `403` on every admin endpoint.

**Maintenance, dependencies, flapping, noise**
49. Device enters maintenance during the window → at `decide_at` rows `maintenance_suppressed`, incident `released
    / maintenance`; leaving → a new incident, grouped message with `after_maintenance: true` (timeline T9).
50. Notified incident in maintenance → no escalation / reminder / update; recovery sent.
51. Maintenance tracker not initialized → decision waits (stays due).
52. Parent goes down during the window → child rows deleted (unreachable) → `released / no_members`, nothing sent.
53. Child hold (`parent_hold_until`) happens before the window opens.
54. Notified incident, parent goes down → members suspended, incident stays until they recover.
55. Flap-suppressed rows never members; `left_flapping` re-arm joins a notified incident silently / is held in a
    collecting one; individual and incident messages after flapping carry "(after flapping)" in email, Telegram and
    Teams (en / he).
56. (after the 1.7.0 merge) Changes hidden by debounce / flap collapse still drive membership; `alert_grouped` and
    incident `notification_sent` rows are shown with the default `noise=hide`; a `notification_held` row of a
    debounced blip is hidden with it, of a shown change is shown.

**Hold visibility (Q6)**
57. Each reason sets `hold_reason` / `hold_since` / `hold_until` at its step and writes one `notification_held`
    event with the right message and columns: `rule_delay` (delay 60), `dependency` (child with up parent),
    `grouping_window` (`incident_id`), `maintenance` (until = occurrence end), `flapping` (until NULL).
58. Sequence delay → window → sent: two held events, then `notification_sent`; columns cleared after the send, after
    an ack, after recovery within the hold, after a silent join.
59. `PendingNotification`: `next` / `expected_send_at` for delay on a grouped device (`until + W`, or the
    collecting incident's later `decide_at`), on an ungrouped device (`until`), with a notified accepting incident
    covering every channel (`join_incident`, null), IMMEDIATE rule (`send`); flapping earliest end from the tracker;
    sensor summary = earliest expected send; detail lists every rule.
60. No held event for delay 0 / W = 0; no repeat for a down → warning change inside the delay; several rules merged
    into one event; `alert_hold_events_enabled` false → no events, API fields unchanged.
61. **Send times identical** with hold bookkeeping on and off (B5 must not change sending): replay the T1–T9
    timelines and compare the sender log.
62. `sensor.pending` broadcast on start, change and end of a hold.

**Restart and at-least-once**
63. Restart mid-window (new engine on the same DB) → decided at the persisted `decide_at`, one message.
64. `decide_at` passed while stopped → decided right after start (after the maintenance tracker).
65. Crash after the claim, before results (`sending_since` set) → `recover_inflight` re-holds the rows and re-sends
    the grouped message once; never individual messages.
66. Crash during an update / partial / final send → resent once; incident state consistent.
67. One channel fails → `notification` event with `incident_id`, not in `notified_channel_ids`, no retry; joiners
    get individual alerts on it; no recovery to it.
68. Every channel fails → rows keep `primary_sent_at` NULL; behaviour as a never-notified problem.

**Toggles and lifecycle**
69. Global switch off during the window → released at once (individual messages); notified incidents finish.
70. Override `off` / device moved under an `off` group (also `POST /api/tree/move`) → collecting incident released.
71. N, W or A changed during an incident → snapshot used.
72. Rule deleted / sensor deleted / device deleted mid-incident → member dropped / `exists: false` / cascade; an
    incident with no members left closes `no_members` silently.
73. Two devices failing at once → two independent incidents.
74. Migration up / down in both modes; downgrade releases held rows; events kind check keeps every existing kind;
    head read from the scripts.
75. Templates: golden en / he for every stage × channel (email subject / text / HTML, Telegram HTML and plain,
    Teams card) incl. `incident_update`; Telegram truncation at 4096 with the list cap; Teams `rtl` / version 1.5
    for he.
76. API: settings validation (W 0 allowed, A 0 allowed, ranges), override validation (`422` locs for the four
    keys), rule `grouping_mode`, list / detail filters and order, `effective_alert_grouping`,
    `active_device_incident`, `Sensor.device_incident_id`, `pending_notification(s)`, events filters, audit rows,
    WS `device_incident.updated`.
77. Retention deletes closed incidents and their members after `event_retention_days`.

## Acceptance tests (E2E)

Numbered for QA to turn into Playwright specs (now `tests/e2e/specs/101-…` to `108-…`; each test title starts with its number).
Lab: device *lab-sw* on a killable lab target with Ping, HTTP and TCP sensors (+ a CPU sensor via snmpsim if
available; ≥ 3 sensors), a second device *lab-two* with only Ping and HTTP, webhook sink, Telegram mock,
`NETMON_TEST_MODE=1` (test clock), short intervals (`MIN_INTERVAL`). One global rule "All" (`down`, `warning`, `up`,
`delay_s` 0, webhook + Telegram) unless a test says otherwise. "Kill" = stop the lab target; "revive" = start it.
Each test starts from defaults (fresh settings, overrides `inherit`).

**Defaults and off switches**
1. *Default on.* Fresh install → Settings → Alerts → Alert grouping shows the switch on, N 3, W 30, A 24, mode
   Wait, "Record held notifications" on.
2. *Grouped message.* Kill lab-sw → exactly one webhook `event: "device.incident"`, `stage: "incident_problem"`,
   `incident.kind: "probably_down"`, `incident.sensors` = the failed sensors; no `sensor.status_changed` problem
   webhook for those sensors; Telegram mock gets one message starting `[NetworkMonitor] DEVICE PROBABLY DOWN:
   lab-sw`.
3. *Timing.* In test 2 the webhook arrives 30 s (± one loop tick) after the first sensor's failure was due, not
   before.
4. *Single sensor waits.* Break only HTTP of lab-sw → one individual `sensor.status_changed` webhook, 30 s after the
   failure was due (the stated cost); no incident message.
5. *Small device unaffected.* Kill lab-two (2 sensors < N) → two individual webhooks without the 30 s wait.
6. *Global off.* Switch off grouping in Settings → kill lab-sw → one individual webhook per sensor at once, no
   `incident` key, no 30 s wait.
7. *Device off.* Device form of lab-sw → Alert grouping Off → kill → individual webhooks at once.
8. *Group inheritance.* Group of lab-two sets N = 2 → lab-two's device form shows "Minimum sensors: 2 (inherited
   from <group>)" → kill lab-two → one grouped message listing 2 sensors.
9. *Device on under an off group.* Group Off, lab-sw device On → kill → grouped.
10. *Window configurable.* Device W = 10 → grouped message 10 s after the first due; W = 0 → no wait: messages at
    once (individual unless the sensors fail in the same pass).
11. *Immediate rule.* Rule "All" Grouping: Immediate → kill → first sensor's individual webhook at once, then one
    `incident_summary` with `already_notified: true` for it.
12. *Rule delay before the window.* Rule `delay_s` 60 → kill → grouped message 90 s after the failure; the rule form
    shows "First message about a device: after 90 s (delay 60 s + window 30 s)".

**After the grouped message**
13. *Silent join.* After test 2, break the TCP sensor (if it was still up) or add a failing sensor → no webhook;
    events page shows an `alert_grouped` line "Grouped into device incident #…".
14. *Join age limit.* Set A = 1 h on lab-sw; after the grouped message advance the test clock 61 min; break another
    sensor → after W a new message about that sensor (individual, since 1 < N); the incidents page shows two
    incidents, the first with "no longer accepts new sensors".
15. *Update once.* Make HTTP and TCP fail with Ping up (target reachable, services stopped) plus a third sensor →
    `incident_problem` kind `multiple_problems`; then kill the target (Ping down) → after W exactly one
    `incident_update` (`previous_kind: "multiple_problems"`, Telegram text "The device no longer answers at all");
    revive Ping briefly and kill again → no second update.
16. *Update suppressed by acknowledge.* As 15 but acknowledge the incident before Ping fails → no update.

**Recovery**
17. *Full recovery.* Revive after test 2 → one `incident_recovery` ("DEVICE RECOVERED", all sensors listed), no
    individual recovery webhooks; incident `recovered`.
18. *Partial recovery once.* Kill lab-sw and break HTTP separately; revive the target → exactly one
    `incident_partial_recovery` naming HTTP as still failing; then make TCP fail and recover again (within A) → no
    message; fix HTTP → `incident_recovery`. No per-sensor recovery webhook at any point.
19. *All recover together.* Revive everything at once → only the final message, no partial.

**Escalation, reminders, acknowledge**
20. *Combined escalation.* Rule with `escalation_after_s` 120 to a second webhook → kill → one
    `incident_escalation` on the escalation channel after 120 s (test clock), not one per sensor.
21. *Combined reminder.* `repeat_every_s` 300 → one `incident_reminder` per channel per interval.
22. *Acknowledge from the UI.* Incidents page → acknowledge with a comment → members show acknowledged; advance past
    `repeat_every_s` → no reminder; revive → recovery still sent.
23. *Unacknowledge.* Unacknowledge → reminders resume.
24. *Telegram button.* The incident message has an Acknowledge button; simulated press by a linked admin → incident
    acknowledged, button edited `✓ <user> HH:MM`; press by a linked viewer → "Only administrators can acknowledge".
25. *Ack link page.* Open the email's acknowledge link → `/ack` page shows the device incident with its members and
    an Acknowledge button.

**Interaction with existing mechanisms**
26. *Maintenance.* Window covering lab-sw → kill → nothing sent; the sensor shows "Notification held — maintenance
    window until HH:MM"; window ends → one grouped message with "(after maintenance)".
27. *Dependency.* lab-sw child of a parent device that is up → kill lab-sw → sensors show "Notification held —
    waiting for the parent device" until the parent's re-check, then the window, then one grouped message.
28. *Parent down.* Kill the parent too → children unreachable → no message about lab-sw.
29. *Port flapping (feature `flapping` ON, snmpsim port lab).* A flapping interface sensor shows "Notification held —
    port flapping"; when it settles in a problem, its message carries "(after flapping)" (email, Telegram, Teams;
    he "(לאחר ריפרוף)").
30. *Rule on_statuses.* Rule with `on_statuses` `[down]` only and a sensor in `warning` → that sensor is listed under
    "Also in a problem on this device", not as a member; a rule without `up` → no recovery message to its channel.
31. *Two rules, two channels.* Global rule to webhook (Wait) + sensor rule on Ping to Telegram (Immediate) → Telegram
    gets Ping at once and nothing more; webhook gets one `incident_problem`; on recovery Telegram gets Ping's
    individual RECOVERED.

**Pending notification visibility**
32. *Rule delay countdown.* Rule `delay_s` 60 → break HTTP → the sensor shows "Notification held (rule delay) — will
    be sent in ~90 s" (delay 60 + window 30 on lab-sw) and counts down; events page shows `notification_held`
    "rule delay of 60 s".
33. *Window line.* When the delay ends the line becomes "collecting other failing sensors … will be sent in 30 s" and
    a second `notification_held` line (collection window, incident link) appears.
34. *Cleared.* After the send the indicator disappears; acknowledge during a hold also clears it; recovery inside the
    delay clears it and nothing is sent.
35. *Covered.* A sensor failing after a grouped message (within A) shows "covered by device incident #…, no separate
    message" during its rule delay.
36. *Events filter.* Events page filter "Held notifications" lists only `notification_held`; filter by reason works.
37. *Switch off held events.* "Record held notifications" off → new holds write no events; the indicator still shows.
38. *Sending unchanged.* With held events on and off, the webhook times of test 32 are identical.

**Permissions, languages, restart, upgrade**
39. *Viewer.* A viewer sees incidents, members, pending indicators and the new events; no acknowledge / unacknowledge
    buttons, settings and override controls read-only; API acknowledge → `403`.
40. *Hebrew / RTL / mobile.* `default_language` he → Telegram text from the mock starts `ההתקן כנראה מושבת`; the UI
    in he at 390 px: incidents page, detail, settings card, override control, pending line without horizontal
    scroll.
41. *Restart mid-window.* Kill, restart the backend within W → exactly one grouped message after restart (skipped
    when `BACKEND_RESTART` is unset, like spec 20).
42. *Restart during a hold.* Restart during a rule delay → indicator and send time unchanged after restart.
43. *Upgrade.* (Q5 job) A 1.7.0-era database with a sensor already notified and one waiting for its delay → after
    upgrade: the notified one finishes individually (its recovery individual), the waiting one is held and grouped
    normally; grouping on without any settings row.
44. *Downgrade.* Downgrade during a window → held rows are sent by the old release.
45. *Webhook compatibility.* Ungrouped webhooks (test 4) are byte-identical to 1.7.0's golden payload.

## Edge cases

| Case | Behaviour |
|---|---|
| Device with fewer enabled, non-paused sensors than N | never grouped, never held for a window (`too_few_sensors`); pending visibility still works |
| N reached, then members leave before the decision | back to `open`; decision on the final count (maybe released) |
| Every member recovers inside the window | `released / no_members`, nothing sent (as today: a problem recovered before it was sent sends nothing) |
| Sensor matched by two rules on one channel | listed once on that channel |
| Two sensors fail W + 1 s apart, N = 2 | two incidents, each released (the window is fixed by design) |
| W = 0 | no incident unless N rows are due in one pass; silent joins into a notified incident still apply |
| A switch with 48 ports down | one message; lists capped (Telegram 20 lines, Teams 25 facts, email and webhook 200) with "+N more" |
| Long-lasting incident (problem for weeks) | joins silently only for A (24 h); later failures open new incidents with their own messages; reminders keep naming what fails |
| Member re-fails after the final recovery | the incident is closed; a new incident |
| Member re-fails after A | handed over to a new incident; counted recovered in the old one |
| Ping fails, recovers, fails again on a "multiple problems" incident | at most one update |
| IMMEDIATE first alert acknowledged via its own button | sensor token → that sensor only (as today) |
| Event sensors (trap / syslog / port_flap / config backup) | sensors like any other: members when a rule makes them sendable |
| Device disabled (all sensors paused) | rows suspended → members suspended; recover when resumed and up |
| Channel deleted mid-incident | ignored at send time (as today) |
| Test clock jumps (QA) | `decide_at` / `update_due_at` / `recovery_check_at` are absolute; the loop wakes on clock change |
| Device moved to another group mid-incident | overrides re-resolved; a collecting incident is released if now `off`; notified incidents finish |
| Two passes racing (background loop + `idle()`) | incident rows claimed `FOR UPDATE SKIP LOCKED`, in-flight marker, as rows; unique `accepting` index |
| Maintenance window without a known end | pending `until` null → "until the maintenance window ends" |
| Port flapping with the `flapping` feature OFF | never a hold reason (nothing is flap-suppressed) |

## Message templates

Language: `settings.default_language` (as every notification). Times in `settings.timezone` via `format_local`.
`{n} sensors` / `{n} חיישנים`; one: `1 sensor` / `חיישן אחד`. Status names from `STATUS_NAMES` (en `DOWN` /
`WARNING` / `UP` / `UNREACHABLE` …, he `תקלה` / `אזהרה` / `תקין` / `לא נגיש` …).

### Labels

| Key | en | he |
|---|---|---|
| `probably_down` | Device probably down | ההתקן כנראה מושבת |
| `multiple_problems` | Multiple problems | מספר תקלות |
| subject tag `probably_down` | DEVICE PROBABLY DOWN | ההתקן כנראה מושבת |
| subject tag `multiple_problems` | MULTIPLE PROBLEMS | מספר תקלות |
| subject tag `summary` | SUMMARY | סיכום |
| subject tag `update` | UPDATE | עדכון |
| subject tag `escalation` / `reminder` | ESCALATION / REMINDER (existing) | הסלמה / תזכורת (existing) |
| subject tag `partial` | PARTIALLY RECOVERED | התאוששות חלקית |
| subject tag `recovered` | DEVICE RECOVERED | ההתקן חזר לתקינות |
| suffix `after_maintenance` (existing) | (after maintenance) | (לאחר תחזוקה) |
| suffix `after_flapping` — **every channel, individual and incident messages** (Teams had it; 1.8.0 adds it to email subject / bodies and Telegram) | (after flapping) | (לאחר ריפרוף) |
| `in_problem` | {n} sensors of this device are in a problem | {n} חיישנים של ההתקן בתקלה |
| `no_longer_answers` (update) | The device no longer answers at all ({ping} is down). / The device no longer answers at all (every sensor is down). | ההתקן כבר לא עונה כלל ({ping} בתקלה). / ההתקן כבר לא עונה כלל (כל החיישנים בתקלה). |
| `partial_count` | {f} of {n} sensors still failing | {f} מתוך {n} חיישנים עדיין בתקלה |
| `all_recovered` | All {n} sensors recovered | כל {n} החיישנים חזרו לתקינות |
| `reachable_again` | The device is reachable again. | ההתקן נגיש שוב. |
| `still_failing` | Still failing | עדיין בתקלה |
| `recovered` | Recovered | חזרו לתקינות |
| `also` | Also in a problem on this device | תקלות נוספות בהתקן |
| `already` | already notified | נשלחה הודעה קודם |
| `acked` | acknowledged | אושר טיפול |
| `since` | since | מאז |
| `recovered_at` | recovered at | חזר לתקינות ב- |
| `rules` | Rules | כללים |
| `incident` | Incident | אירוע |
| `sensors` | Sensors | חיישנים |
| existing | Device, Group, Problem since, Time, Open in NetworkMonitor, Acknowledge, +{n} more | התקן, קבוצה, בעיה מאז, זמן, פתיחה ב-NetworkMonitor, אישור טיפול, ועוד {n} |

### Email subject

`[NetworkMonitor] {severity prefix}{stage tag }{kind tag}{after maintenance}{after flapping}: {device} ({count})`
— e.g. `[NetworkMonitor] DEVICE PROBABLY DOWN: core-sw (3 sensors)`,
`[NetworkMonitor] SUMMARY MULTIPLE PROBLEMS: core-sw (4 sensors)`,
`[NetworkMonitor] UPDATE DEVICE PROBABLY DOWN: core-sw (5 sensors)`,
`[NetworkMonitor] ESCALATION DEVICE PROBABLY DOWN (after maintenance): core-sw (3 sensors)`,
`[NetworkMonitor] MULTIPLE PROBLEMS (after flapping): core-sw (3 sensors)`,
`[NetworkMonitor] PARTIALLY RECOVERED: core-sw (1 of 4 sensors still failing)`,
`[NetworkMonitor] DEVICE RECOVERED: core-sw (4 sensors)`;
he: `[NetworkMonitor] ההתקן כנראה מושבת: core-sw (3 חיישנים)`, `[NetworkMonitor] סיכום מספר תקלות: core-sw (4 חיישנים)`,
`[NetworkMonitor] עדכון ההתקן כנראה מושבת: core-sw (5 חיישנים)`,
`[NetworkMonitor] הסלמה ההתקן כנראה מושבת (לאחר תחזוקה): core-sw (3 חיישנים)`,
`[NetworkMonitor] מספר תקלות (לאחר ריפרוף): core-sw (3 חיישנים)`,
`[NetworkMonitor] התאוששות חלקית: core-sw (1 מתוך 4 חיישנים עדיין בתקלה)`,
`[NetworkMonitor] ההתקן חזר לתקינות: core-sw (4 חיישנים)`.
With `severity_in_subject`: `[NetworkMonitor] [Critical] DEVICE PROBABLY DOWN: …` / `[NetworkMonitor] [קריטית] ההתקן כנראה מושבת: …`.
Individual messages after a flapping hold: the existing individual subject plus ` (after flapping)` /
` (לאחר ריפרוף)` in the same position as ` (after maintenance)`.

### Email text body — `incident_problem` (en)

```
Device probably down: core-sw (10.0.0.2)
Group: Default
3 sensors of this device are in a problem:
- Ping (ping): DOWN, Host unreachable, since 2026-11-25 12:00 (Asia/Jerusalem)
- Port1 (snmp_interface): DOWN, ifOperStatus down, since 2026-11-25 12:00 (Asia/Jerusalem)
- HTTP (http): DOWN, Connection refused, since 2026-11-25 12:00 (Asia/Jerusalem)
Also in a problem on this device: CPU (WARNING)
Problem since: 2026-11-25 12:00 (Asia/Jerusalem)
Time: 2026-11-25T10:00:30Z
Rules: All down
Incident: #12
Open in NetworkMonitor: http://netmon.local:8080/devices/3?incident=12
Acknowledge: http://netmon.local:8080/ack#a1.…
```

### Email text body — `incident_problem` (he)

```
ההתקן כנראה מושבת: core-sw (10.0.0.2)
קבוצה: Default
3 חיישנים של ההתקן בתקלה:
- Ping (ping): תקלה, Host unreachable, מאז 2026-11-25 12:00 (Asia/Jerusalem)
- Port1 (snmp_interface): תקלה, ifOperStatus down, מאז 2026-11-25 12:00 (Asia/Jerusalem)
- HTTP (http): תקלה, Connection refused, מאז 2026-11-25 12:00 (Asia/Jerusalem)
תקלות נוספות בהתקן: CPU (אזהרה)
בעיה מאז: 2026-11-25 12:00 (Asia/Jerusalem)
זמן: 2026-11-25T10:00:30Z
כללים: All down
אירוע: #12
פתיחה ב-NetworkMonitor: http://netmon.local:8080/devices/3?incident=12
אישור טיפול: http://netmon.local:8080/ack#a1.…
```

(The sensor's own `message` comes from the check and is not translated, as today.)

### Variations by stage (first lines; the rest as above)

| Stage | en | he |
|---|---|---|
| `incident_problem` (multiple) | `Multiple problems: core-sw (10.0.0.2)` | `מספר תקלות: core-sw (10.0.0.2)` |
| `incident_summary` | headline as problem; list items of sensors already sent end with `(already notified)` | `(נשלחה הודעה קודם)` |
| `incident_update` | `UPDATE — Device probably down: core-sw (10.0.0.2)` / `The device no longer answers at all (Ping is down).` / `5 sensors of this device are in a problem:` list (as problem) | `עדכון — ההתקן כנראה מושבת: core-sw (10.0.0.2)` / `ההתקן כבר לא עונה כלל (Ping בתקלה).` / `5 חיישנים של ההתקן בתקלה:` |
| `incident_escalation` | `ESCALATION — Device probably down: core-sw (10.0.0.2)`; list = active, unacknowledged members | `הסלמה — ההתקן כנראה מושבת: core-sw (10.0.0.2)` |
| `incident_reminder` | `REMINDER — Multiple problems: core-sw (10.0.0.2)`; list as escalation | `תזכורת — מספר תקלות: core-sw (10.0.0.2)` |
| `incident_partial_recovery` | `Partially recovered: core-sw (10.0.0.2)` / (trigger A) `The device is reachable again.` / `1 of 4 sensors still failing` / `Still failing:` list (status, since) / `Recovered:` list (`recovered at 12:05`) | `התאוששות חלקית: core-sw (10.0.0.2)` / `ההתקן נגיש שוב.` / `1 מתוך 4 חיישנים עדיין בתקלה` / `עדיין בתקלה:` / `חזרו לתקינות:` (`חזר לתקינות ב-12:05`) |
| `incident_recovery` | `Device recovered: core-sw (10.0.0.2)` / `All 4 sensors recovered:` list (`recovered at …`) / `Problem since: …` | `ההתקן חזר לתקינות: core-sw (10.0.0.2)` / `כל 4 החיישנים חזרו לתקינות:` / `בעיה מאז: …` |

Acknowledged members are left out of escalation / reminder lists (they send nothing); in summary, update, partial
and final lists they carry the marker `(acknowledged)` / `(אושר טיפול)`.

### Email HTML

As today's HTML (`dir="rtl"` for he, the Acknowledge button, the link): a heading line with the headline (and for
the update the "no longer answers" line), the facts table (Device, Group, situation line, Problem since, Time,
Rules, Incident), then a second table **Sensors** with columns Sensor / Status / Message / Since (partial: two
tables *Still failing* and *Recovered*, recovery: one table *Recovered* with a "Recovered at" column), then *Also in
a problem on this device* as one line.

### Telegram (HTML parse mode; plain mode = the text body)

```
<b>[NetworkMonitor] DEVICE PROBABLY DOWN: core-sw (3 sensors)</b>
<b>Device:</b> core-sw (10.0.0.2)
<b>Group:</b> Default
3 sensors of this device are in a problem:
• Ping — DOWN — Host unreachable
• Port1 — DOWN — ifOperStatus down
• HTTP — DOWN — Connection refused
<b>Also in a problem on this device:</b> CPU (WARNING)
<b>Problem since:</b> 2026-11-25 12:00 (Asia/Jerusalem)
<b>Rules:</b> All down
<a href="http://netmon.local:8080/devices/3?incident=12">Open in NetworkMonitor</a>
```

he: the same structure with the Hebrew labels (`<b>התקן:</b>`, `3 חיישנים של ההתקן בתקלה:`, `• Ping — תקלה — Host unreachable`,
`<b>תקלות נוספות בהתקן:</b>`, `<b>בעיה מאז:</b>`, `<b>כללים:</b>`, `פתיחה ב-NetworkMonitor`). Update: the line
`The device no longer answers at all (Ping is down).` / `ההתקן כבר לא עונה כלל (Ping בתקלה).` after the title. At
most 20 sensor lines, then `+{n} more` / `ועוד {n}`; the whole text truncated at 4096 as today. Acknowledge button /
link per channel config, with the incident token.

### Microsoft Teams card

As the 2b-3 card: title TextBlock = the subject without `[NetworkMonitor] ` (e.g. `DEVICE PROBABLY DOWN: core-sw (3
sensors)`), colour `Attention` (problem / summary / update with a listed `down`), `Warning` (only warnings,
escalation, reminder, partial), `Good` (recovery). FactSet 1: Device, Group, Situation (`3 sensors of this device are
in a problem`; update: the "no longer answers" line), Since, Rules, Incident. FactSet 2 (one fact per listed sensor):
title = sensor name, value = `DOWN — Host unreachable` (partial / recovery: `UP — recovered at 12:05`); at most 25,
then a fact `+{n} more`. Then a TextBlock *Also in a problem on this device: CPU (WARNING)*. Actions: Acknowledge
(incident token, `ack_link`), Open in NetworkMonitor (device page). Hebrew: same texts in Hebrew, `"version": "1.5"`,
`"rtl": true`.

### Webhook

The JSON of api.md § [grouping] Notification payload (`event: "device.incident"`), `Content-Type:
application/json`, unchanged headers.

## UI texts (en / he)

### Pending notification line (sensor rows, sensor page)

| Key | en | he |
|---|---|---|
| `held` | Notification held | ההודעה מושהית |
| `reason.rule_delay` | rule delay | השהיית הכלל |
| `reason.dependency` | waiting for the parent device | ממתין לבדיקת התקן האב |
| `reason.grouping_window` | collecting other failing sensors of this device | איסוף חיישנים נוספים בתקלה בהתקן |
| `reason.maintenance` | maintenance window | חלון תחזוקה |
| `reason.flapping` | port flapping | ריפרוף פורט |
| `in` | will be sent in {duration} | תישלח בעוד {duration} |
| `incl_window` | (including a {w} s collection window) | (כולל חלון איסוף של {w} שניות) |
| `join` | covered by device incident #{id}, no separate message | מכוסה באירוע התקן #{id}, ללא הודעה נפרדת |
| `until_maintenance` | until the maintenance window ends ({time}) | עד סוף חלון התחזוקה ({time}) |
| `until_flapping` | until the port stops flapping (at the earliest {time}) | עד שהפורט יפסיק לרפרף (לכל המוקדם {time}) |
| `overdue` | sending now… | נשלחת כעת… |

Composition: `{held} ({reason}) — {in}`, plus `{incl_window}` when `next = grouping_window` (the countdown
uses `expected_send_at`, which already includes W); `join` replaces `{in}` when `next = join_incident`;
`until_maintenance` / `until_flapping` replace it when `expected_send_at` is null. E.g. "Notification held (rule
delay) — will be sent in 75 s (including a 30 s collection window)" / "ההודעה מושהית (השהיית הכלל) — תישלח בעוד 75
שניות (כולל חלון איסוף של 30 שניות)".

### Event log lines (`notification_held`, rendered from the columns)

| Reason | en | he |
|---|---|---|
| `rule_delay` | Notification held: rule delay ({rules}), due {time} | ההודעה הושהתה: השהיית הכלל ({rules}), מועד שליחה {time} |
| `dependency` | Notification held: waiting for the parent device to be re-checked, due {time} | ההודעה הושהתה: ממתין לבדיקה חוזרת של התקן האב, מועד שליחה {time} |
| `grouping_window` | Notification held: collecting other failing sensors of this device (incident #{id}), due {time} | ההודעה הושהתה: איסוף חיישנים נוספים בתקלה בהתקן (אירוע #{id}), מועד שליחה {time} |
| `maintenance` | Notification held: device in maintenance, until {time} | ההודעה הושהתה: ההתקן בתחזוקה, עד {time} |
| `flapping` | Notification held: port flapping; sent when it stops | ההודעה הושהתה: ריפרוף פורט; תישלח כשייפסק |
| `alert_grouped` | Grouped into device incident #{id}: no separate notification | צורף לאירוע התקן #{id}: ללא הודעה נפרדת |

### Settings card and overrides

| Key | en | he |
|---|---|---|
| card title | Alert grouping | קיבוץ התראות |
| switch | Group alerts per device | קיבוץ התראות לפי התקן |
| N | Minimum failing sensors | מספר מינימלי של חיישנים בתקלה |
| W | Collection window (seconds, 0 = no wait) | חלון איסוף (שניות, 0 = ללא המתנה) |
| W help | Every first message about a grouped device — also when only one sensor fails — is sent this many seconds after the rule's delay. | כל הודעה ראשונה על התקן מקובץ — גם כשרק חיישן אחד בתקלה — נשלחת מספר שניות זה לאחר השהיית הכלל. |
| A | Silent join limit (hours, 0 = no limit) | מגבלת הצטרפות שקטה (שעות, 0 = ללא מגבלה) |
| mode | Default grouping mode: Wait / Immediate | מצב קיבוץ ברירת מחדל: המתנה / מיידי |
| hold events | Record held notifications in the event log | רישום הודעות מושהות ביומן האירועים |
| inherited | inherited from {source} ({value}) | בירושה מ-{source} ({value}) |
| upgrade notice | Since 1.8.0 alerts are grouped per device by default: the first message about a device with 3 or more sensors is sent 30 s after the rule delay. | החל מגרסה 1.8.0 התראות מקובצות לפי התקן כברירת מחדל: ההודעה הראשונה על התקן עם 3 חיישנים או יותר נשלחת 30 שניות לאחר השהיית הכלל. |

## Existing problems on rule create / enable

A rule created (or enabled) while sensors are already down sends nothing for them (rules notify on changes). Release
1.8.0 shows those problems in the rule form / enable dialog and lets the admin do nothing (default), send one summary
per channel, or notify them as new problems — the last goes through G1–G6 unchanged (device incidents, window W,
joins), without re-applying the rule delay. Design, decisions and texts:
[alert-existing-problems.md](alert-existing-problems.md).

## Later (not in 1.8.0)

- AI alert notes (`ai_note`) on incident messages (individual messages keep them).
- Pending visibility for escalations, reminders and recovery delays.
- Grouping across devices.
