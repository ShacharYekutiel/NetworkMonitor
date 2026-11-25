# Per-device alert grouping (release 1.8.0)

When several sensors of the same device fail close together, send **one** notification per channel saying the device
is probably down (or has multiple problems), instead of one notification per sensor.

- Normative semantics (tables, state machine, engine rules, timing, worked timelines, composition):
  [data-model.md § [grouping]](data-model.md#grouping-per-device-alert-grouping-release-180).
- API contract (settings, overrides, rule field, incident endpoints, chat ack, payload, WebSocket):
  [api.md § [grouping]](api.md#grouping-per-device-alert-grouping).
- This file: decisions, task split, tests, E2E scenarios, edge cases, message templates, open questions.

Branch `alert-grouping` (from `main` ad324f9). Migration `0022_alert_grouping`, `down_revision = "0018"` for now;
**re-point to `"0021"`** when 1.6.0 (`0019`, `0020`) and 1.7.0 (`0021`) are merged, and rebuild the events kind check
from the then-current list (keeps 1.6.0's `sensor_flapping`). E2E spec number `96` assumes 1.7.0 takes `95`; rename
at merge if needed.

## Owner requirements → where they are met

| Requirement | Where |
|---|---|
| Global toggle, OFF by default, OFF = byte-for-byte today | feature `alert_grouping`; data-model § OFF means exactly; api § Feature off |
| Single failing sensor = normal alert | G2.5 release: today's payload (WAIT: W later, see D3) |
| ≥ N sensors within a short window → one combined message; N default 3, global, per group / device, inherited, can turn off | data-model § Overrides, § Terms, G1 / G2 |
| Modes WAIT (default, 30 s) and IMMEDIATE, global default + per rule | settings `alert_grouping_mode`, `alert_grouping_window_s`; `alert_rules.grouping_mode`; G1.2 |
| Later failures join without a new message | G1.3 |
| One "device recovered"; one "partial recovery" defined exactly, no message per sensor | G5 |
| "Device probably down" only with the ping / reachability sensor down or all sensors down | data-model § Wording |
| Rules, delay_s, escalation, reminders, ack (incl. chat buttons), maintenance, dependencies, port flapping, 1.6.0 noise | data-model § Composition |
| Events page unchanged, visible "grouped into incident" trail | events kind `alert_grouped`, `events.incident_id`, incident `notification_sent` |
| No silent loss (restart mid-window, send failure) | data-model § Restart and at-least-once |
| Webhook backward compatible, new stage / type with the sensor list | api § Notification payload (`event: "device.incident"`, `incident_*` stages) |
| Hebrew and English | § Message templates |

## Decisions

**D1 — The incident is a layer on top of `alert_state`, not a replacement.** Rows are still created, changed and
deleted by `apply_event` exactly as today, so rule matching (statuses, severities, sensor rules), `delay_s`, the
dependency hold, acknowledgement, maintenance and flap suppression keep deciding *whether* a sensor's problem is
sendable. Grouping only changes *how a sendable problem is delivered*. This keeps the OFF path identical (no incident
code runs) and keeps every existing guarantee (persisted state, in-flight markers, re-arm on restart).

**D2 — One device incident; messages fan out per channel.** N counts distinct sensors of the device that have a
sendable row (not every failing sensor): a sensor no rule would notify about cannot cause noise, so it neither counts
nor is listed — it is shown as "also in a problem on this device". Each channel receives one message listing only the
members routed to it by its rules; a sensor matched by two rules on the same channel is listed once (today's
"same event, same channel → once").

**D3 — The window starts when the first row is due, after its rule delay.** `delay_s` keeps its meaning exactly (a
blip shorter than the delay never becomes a member), and grouping adds at most **W** to any problem message — never
more, because the window is fixed and does not extend when members join. The alternative (window overlapping the
delay) would either report sensors before their own delay elapsed or never group when `delay_s ≥ W` (the due times
of a device's sensors keep the stagger of their failures). The UI states the resulting time (`delay_s + W`) next to
the mode. Consequence: in WAIT mode a single failing sensor gets today's message W late — inherent in WAIT; IMMEDIATE
exists for that (open question Q5).

**D4 — The mode belongs to the rule; IMMEDIATE means "the rule's first alert of the incident at once".** At the
decision, a channel that already received an immediate alert gets an `incident_summary` (only if it has a member it
has not been told about); other channels get `incident_problem`. Below N, held rows are sent individually at the
decision. Both modes decide at the same moment, so one state machine serves both.

**D5 — A channel that never received an incident message stays on the individual flow.** Per member the incident
stores `incident_channel_ids`; on those channels the member's escalation / reminder / recovery are incident messages,
on its other channels everything is today's individual flow. This avoids odd one-sensor incident messages on a
channel that only ever saw an individual alert (timeline T6) and makes "join silently" precise: silent on channels
that know about the incident, today's alert on channels that do not.

**D6 — Partial recovery: at most one per incident**, after a sliding settle window (W after the latest recovery,
capped at 10 W after the trigger), triggered by the first of: the device is reachable again (it was "probably down"
and the reachability sensor is up) or fewer than N members still fail. If everything recovers within the settle
window, only "device recovered" is sent. Afterwards the incident takes no new sensors (a new failure is a new
situation and opens a new incident); its own members re-failing stay in it silently. Upper bound per channel and
incident: problem/summary + one partial + one final, plus the escalations and reminders the rules ask for.

**D7 — Escalations and reminders are combined, earliest wins.** The earliest member escalation escalates the incident
once per escalation channel and consumes the other members' escalation timers for that channel; reminders go per
channel at the shortest repeat interval among the rules routing members to it and realign all those rows.

**D8 — Acknowledge acknowledges the incident.** It sets the standard sensor acknowledgement on every member in a
problem (one `acknowledge` event each, with `incident_id`) and marks the incident acknowledged; members joining later
are covered (no messages, timers cleared) without being marked acknowledged themselves. Recoveries are still sent.
Incident messages carry an incident token in the existing `a1.` format with `sensor_id = 0` and `event_id =
incident id` — no new token version, the [3] vectors stay valid, and an old release treats it as stale.

**D9 — Wording is computed from facts at send time.** "Probably down" = the device's primary availability sensor
(the dependency definition: lowest `(sort_order, id)` enabled ping sensor) is `down`, or every enabled, non-paused
sensor is `down`. Otherwise "multiple problems". Warning never means down.

**D10 — Persistence and at-least-once mirror today's rows.** Held rows have `due_at = NULL` and `incident_hold = true`;
the incident's `decide_at` / `recovery_check_at` wake the loop; incident sends carry `sending_since` / `sending_stage`;
`recover_inflight` re-arms an interrupted grouped message *as a grouped message* (rows re-held). A failed channel is
not retried (today's guarantee: a visible `notification` event).

**D11 — Turning grouping off never loses or duplicates.** Collecting incidents are released at once (individual
messages); notified incidents finish under their own rules.

**D12 — Overrides reuse the 1.6.0 pattern.** `inherit` / `on` / `off` plus a nullable value per group and device,
first deciding level wins (device → group → parent groups → global), `Resolved<T>` with source in the API, one shared
resolver `netmon.services.inherited.resolve`. No sensor level (not requested).

**D13 — Naming.** "Device incident" (`device_incidents`, `/api/device-incidents`, `device.incident`) because
`/api/incidents` already exists for the 3b AI correlation. The two are independent: AI correlation groups events
across devices for analysis; device incidents change notifications for one device.

**D14 — Not in scope:** grouping across devices (dependencies and AI correlation cover that), AI notes on incident
messages (`ai_note` keeps working on individual messages), a sensor-level override, per-rule opt-out.

## Task split (parallel work)

The contract (this file, data-model, api) is fixed first; backend, frontend and QA work against it in parallel.
Backend B1–B3 land first (a day) so B4–B7 and the frontend's real API calls can start; the frontend starts at once
with mocked responses from the api.md examples.

### Backend

| Task | Files | Notes |
|---|---|---|
| B1 Migration and models | `backend/netmon/migrations/versions/0022_alert_grouping.py` (new); `backend/netmon/models/alerts.py` (`DeviceIncident`, `DeviceIncidentMember`, `AlertRule.grouping_mode`, alert_state columns where its model lives); `backend/netmon/models/inventory.py` (`Group` / `Device` override columns); events model (`incident_id`) | down_revision `"0018"` + merge note in the file docstring |
| B2 Feature and settings | `services/features.py` (`alert_grouping` in `FEATURES`), `services/settings.py` (4 keys, defaults, validation), `api/settings.py` | toggle change → `rt.alerts.grouping_changed()` (release collecting incidents when OFF) |
| B3 Resolution | `services/inherited.py` (new: generic `resolve(levels, keys)`), `services/alert_grouping.py` (new: `effective(session, device_ids)`, sensor counts, reachability sensor, `kind(...)`) | If 1.6.0 is merged first: move the generic part of `services/noise_override.py` into `inherited.py` and make both use it. If not: write `inherited.py` with the identical algorithm and switch `noise_override` to it at merge (QA keeps both test suites green). |
| B4 Engine | `alerts/incidents.py` (new: G1–G5 planning as functions over loaded rows / incidents / members, no I/O, unit-testable), `alerts/engine.py` (`_claim` loads due incidents with `FOR UPDATE SKIP LOCKED` and the devices' incident context; `_plan` calls the incident planner when grouping is effective; `_send_all` per-channel incident payloads and keys `("incident", id, stage, seq, channel)`; `_apply_results` for incidents and members; `_notification_sent_events` device-level rows; `_next_due` includes incident times; `recover_inflight` incidents first; `acknowledged` clears `incident_hold`; `apply_event` additions; `grouping_changed(device_ids \| None)`) | the only module with behaviour risk: OFF path must not touch new code (guard at the top of the incident hook) |
| B5 Templates | `alerts/templates.py` (incident subject / text / HTML / Telegram; labels § Message templates), `alerts/teams.py` (incident card), `chatack/service.py` (`ACK_STAGES` + incident stages, `decorate_payload` incident token) | individual templates untouched (golden tests) |
| B6 Chat ack | `chatack/service.py` (`incident_of`, `acknowledge_incident`), `api/chatack.py` (resolve / acknowledge variants), `chatack/telegram_poller.py` (`sensor_id == 0` branch) | token module unchanged |
| B7 API | `api/device_incidents.py` (new router: list, detail, ack, unack), `schemas/grouping.py` (new), `api/groups.py`, `api/devices.py`, `api/alert_rules.py`, `api/events.py` (`kind=alert_grouped`, `incident_id` filter), `api/tree.py`, `services/serialize.py` (`device_out`, `group_out`, `sensor_out`, `event_out`, tree), `services/audit.py` actions, WS `device_incident.updated` | device / group override change and tree moves call `rt.alerts.grouping_changed(device_ids)` |
| B8 Retention | `services/retention.py` | closed incidents older than `event_retention_days` |
| B9 Tests | `backend/tests/test_alert_grouping.py`, `test_alert_grouping_engine.py`, `test_alert_grouping_api.py`, `test_alert_grouping_templates.py` (new) | list below |

### Frontend

| Task | Files |
|---|---|
| F1 Types and endpoints | `src/api/types.ts`, `src/api/endpoints.ts` (types of api.md § [grouping]) |
| F2 Settings | Features page: `alert_grouping` toggle (name + description); `src/components/settings/AlertGroupingSettings.tsx` (N, W, default mode, the timing explanation of data-model § Timing rules); `src/lib/settingsIndex.ts` |
| F3 Overrides | Group and device forms (`src/components/EntityForms.tsx`): an inherit / on / off control plus "minimum sensors" with "inherited from <group> (3)" — reuse 1.6.0's `NoiseOverride` UI, generalised as `src/components/InheritedOverride.tsx` when 1.6.0 is merged, otherwise `src/components/grouping/AlertGroupingOverride.tsx` with the same look; `src/lib/groupingOverride.ts` (display helpers) |
| F4 Rule form | alert rule form: "Grouping" select — Default (global: Wait) / Wait / Immediate — with the computed sentence "First message about a device: after 90 s (delay 60 s + window 30 s)" |
| F5 Incidents UI | `src/pages/DeviceIncidentsPage.tsx` (list with state / kind badges, filters `state`, group), `src/components/grouping/DeviceIncidentDetail.tsx` (members with roles and statuses, messages timeline, ack / unack for admins), device page banner from `active_device_incident`, sensor page line "Covered by device incident #12" / "covered by the incident acknowledgement", tree badge, route and nav entry under Alerts |
| F6 Events | `EventList.tsx` / `EventsPage.tsx`: `alert_grouped` kind label and icon, `incident_id` link, `incident_id` filter |
| F7 Ack page | `/ack#token` page: `kind: "device_incident"` variant (device, members, acknowledge button) |
| F8 i18n and live updates | `src/i18n/locales/en.json`, `he.json` (all new strings, RTL rules of conventions.md, `<bdi>` for names / hosts); `src/api/ws.ts` / `src/lib/liveCache.ts`: `device_incident.updated` invalidates incident queries and the device |
| F9 Tests | Vitest: override control resolution display, rule form sentence, incident detail roles, ack page variant, events rendering |

### QA

| Task | Files |
|---|---|
| Q1 | Review B9 against the test list; add missing cases |
| Q2 | `tests/e2e/specs/96-alert-grouping.spec.ts` and `tests/e2e/lib/labGrouping.ts` (a lab device with ping + HTTP + TCP sensors on one killable target, and a second target for "HTTP only" partial recovery) |
| Q3 | RTL / mobile screenshots of the incidents page, settings card, override control, rule form |
| Q4 | Upgrade check: migrate a 1.5.0 database (both TimescaleDB and plain PostgreSQL), downgrade, and repeat after the re-point to `0021` |

## Backend test list

Use the test clock, the engine's `sender` test hook and `idle()`; every test runs in both DB modes via the existing
fixtures.

**OFF / compatibility**
1. Feature OFF: problem, recovery, escalation, reminder payloads and email / Telegram / Teams texts are byte-identical
   to golden copies taken from main; no `device_incidents` rows; `alert_state.incident_id` NULL; same send times.
2. Feature ON, device override `off` (and group `off` inherited) → identical to OFF for that device.
3. Feature ON, device with fewer enabled non-paused sensors than N → no hold, sent at `T_due`.
4. Webhook payload of an ungrouped alert with the feature ON is identical to OFF.

**Resolution**
5. `inherited.resolve`: device → group → parents → global; `on` under an `off` group; `min_sensors` from the nearest
   non-NULL level; sources and names; `too_few_sensors`.

**WAIT**
6. Three sensors due within W → one `incident_problem` per channel at `decide_at`; `alert_grouped` × 3; one
   `notification_sent` with `incident_id`; rows' `notified_channel_ids`, `primary_sent_at`, `next_reminder_at`;
   members' `incident_channel_ids` / `recovery_channel_ids`.
7. Two sensors (N = 3) → released at `decide_at`, each with today's payload; members `released`; incident
   `released / below_threshold`.
8. A held member recovers within W → row deleted, count drops, `growing → open`; only the rest counted.
9. `delay_s` 60, W 30 (timeline T5): message at first failure + 90 s; a blip shorter than the delay never a member.
10. Join after notified → no send, `alert_grouped`, covered channels added, `primary_sent_at` set.
11. Joiner whose rule has a channel that never received the incident → today's individual alert to that channel only.
12. Held row's escalation due inside the window is deferred to `decide_at` and never precedes the problem message.
13. A held row's down → warning change keeps it held; the message shows `warning`.

**IMMEDIATE**
14. First row per rule sent at once (today's payload), summary at `decide_at` with `already_notified`.
15. Below N: first at once, second individually at `decide_at`.
16. Summary not sent to a channel whose only routed members were already notified (timeline T6).
17. WAIT rule and IMMEDIATE rule in one incident.

**Routing and matching**
18. Two rules, two channels → per-channel member lists; global + sensor rule on the same channel → listed once.
19. Rule matching only Ping → one member → never grouped; the other failing sensors in `other_problems` of a
    grouped message of another rule.
20. `severities` filter (feature `alert_severity` ON): a warning sensor is not a member of a down-only rule;
    incident `severity` = highest listed; `severity_in_subject` on incident subjects.
21. Disabled channel skipped as today.

**Wording**
22. Ping down → `probably_down`; Ping up and three others down → `multiple_problems`; no ping sensor and every sensor
    down → `probably_down`; all failing but one warning → `multiple_problems`; reachability sensor not a member but
    down → `probably_down`.

**Recovery**
23. All members recover → one `incident_recovery` per recovery channel; no individual recovery on incident channels;
    rows deleted; incident `recovered`.
24. Partial trigger A (timeline T2): exactly one partial after the sliding settle; final later.
25. Partial trigger B (failing < N) on a `multiple_problems` incident.
26. Everything recovers within the settle window → only the final.
27. Settle cap: recoveries every W − 1 s keep sliding until 10 W, then the partial is sent.
28. A member re-fails after recovering → rejoins silently (also in `partially_recovered`); final waits.
29. A new sensor failing after the partial → new incident; the old one finishes separately.
30. Recovery `delay_s` respected for the final; rule without `up` → no recovery to its channels.
31. Member channels that only had individual alerts get today's individual recovery.

**Escalation and reminders**
32. Earliest member escalation → one `incident_escalation` per escalation channel; other rows consumed; a later
    joiner's escalation to an escalated channel consumed silently; to a new escalation channel → sent.
33. Reminders per channel at the shortest repeat, realigned; acknowledged and suppressed members left out;
    `reminders_sent` counts.

**Acknowledge**
34. Incident ack: sensor acks with `acked_via_incident`, `acknowledge` events with `incident_id`, `sensor.ack`; no
    escalation / reminder; joiners silent and timers cleared; recovery still sent; audit row.
35. Incident unack: removes only the acks it set and still in place; re-arms via `unacknowledged`.
36. Sensor ack of a held member → leaves the hold, not counted.
37. Chat ack: incident token encode / decode (`sensor_id` 0); Telegram press acks the incident; stale after close;
    already acknowledged; `/api/chat-ack/resolve` incident variant; sensor tokens and the [3] vectors unchanged.
38. `409 incident_closed`, `409 not_acknowledgeable`, viewer `403`.

**Maintenance, dependencies, flapping, noise**
39. Device enters maintenance during the window → at `decide_at` rows `maintenance_suppressed`, incident `released
    / maintenance`; leaving → a new incident, grouped message with `after_maintenance: true`.
40. Notified incident in maintenance → no escalation / reminder; recovery sent.
41. Maintenance tracker not initialized → decision waits (stays due).
42. Parent goes down during the window → child rows deleted (unreachable) → `released / no_members`, nothing sent.
43. Child hold (`parent_hold_until`) happens before the window opens.
44. Notified incident, parent goes down → members suspended, incident stays until they recover.
45. Flap-suppressed rows never members; `left_flapping` re-arm joins a notified incident silently / is held in a
    collecting one with `after_flapping`.
46. (after the 1.6.0 merge) Changes hidden by debounce / flap collapse still drive membership; `alert_grouped` and
    incident `notification_sent` rows have `noise` NULL and appear with the default `noise=hide`.

**Restart and at-least-once**
47. Restart mid-window (new engine on the same DB) → decided at the persisted `decide_at`, one message.
48. `decide_at` passed while stopped → decided right after start (after the maintenance tracker).
49. Crash after the claim, before results (`sending_since` set) → `recover_inflight` re-holds the rows and re-sends the
    grouped message once; never individual messages.
50. Crash during a partial / final recovery send → resent; incident state consistent.
51. One channel fails → `notification` event with `incident_id`, not in `notified_channel_ids`, no retry; joiners
    get individual alerts on it; no recovery to it.
52. Every channel fails → rows keep `primary_sent_at` NULL; behaviour as a never-notified problem.

**Toggles and lifecycle**
53. Feature OFF during the window → released at once (individual messages); notified incidents finish.
54. Override `off` / device moved under an `off` group (also `POST /api/tree/move`) → collecting incident released.
55. N or W changed during the window → snapshot used.
56. Rule deleted / sensor deleted / device deleted mid-incident → member dropped / `exists: false` / cascade; an
    incident with no members left closes `no_members` silently.
57. Two devices failing at once → two independent incidents; at most one active incident per device (unique index).
58. Migration up / down in both modes; downgrade releases held rows; head read from the scripts.
59. Templates: golden en / he for every stage × channel (email subject / text / HTML, Telegram HTML and plain,
    Teams card); Telegram truncation at 4096 with the list cap; Teams `rtl` / version 1.5 for he.
60. API: settings validation, override validation (`422` locs), rule `grouping_mode`, list / detail filters and
    order, `effective_alert_grouping`, `active_device_incident`, `Sensor.device_incident_id`, events filter, audit
    rows, WS `device_incident.updated`.
61. Retention deletes closed incidents and their members after `event_retention_days`.

## E2E scenarios (`96-alert-grouping.spec.ts`)

Lab: one device on a killable lab target with ping, HTTP and TCP sensors (+ a CPU sensor via snmpsim if available),
webhook sink and Telegram mock, `NETMON_TEST_MODE=1`, short intervals (`MIN_INTERVAL`).

1. **Off:** kill the target → one individual webhook per sensor, no `incident` key (golden fields).
2. **WAIT grouped:** feature ON (N 3, W 30) → kill → exactly one `device.incident` / `incident_problem` webhook listing
   the sensors, no individual problem webhooks; Events page shows each sensor's status change plus `alert_grouped`
   rows; device page banner; incidents page row `notified`, kind "probably down".
3. **Recovered:** revive → one `incident_recovery`, no individual recovery webhooks; incident `recovered`.
4. **Partial:** kill the target and break the HTTP check separately; revive the target → one
   `incident_partial_recovery` naming HTTP as still failing; fix HTTP → `incident_recovery`.
5. **Below threshold:** only two sensors fail → two individual webhooks about W after the failure.
6. **IMMEDIATE rule:** first individual webhook at once, then one `incident_summary`.
7. **Overrides:** device `off` → individual webhooks; group N = 2 inherited by a device — the device form shows
   "inherited from <group> (2)"; two failures group.
8. **Acknowledge from the UI:** incidents page → acknowledge → members show acknowledged; advance the test clock
   past `repeat_every_s` → no reminder; revive → recovery still sent.
9. **Telegram button:** incident message has an Acknowledge button; simulated press (mock) → incident acknowledged,
   button edited.
10. **Maintenance:** window covering the device → kill → nothing sent; window ends → one grouped message with
    `after_maintenance: true`.
11. **Restart mid-window:** kill, restart the backend within W → exactly one grouped message after restart
    (skipped when `BACKEND_RESTART` is unset, like spec 20).
12. **Viewer:** sees incidents and members, no acknowledge button; API `403`.
13. **Hebrew / RTL / mobile:** incidents page, detail, settings card, override control in `he` at 390 px; Hebrew
    Telegram text from the mock (`ההתקן כנראה מושבת`).

## Edge cases

| Case | Behaviour |
|---|---|
| Device with fewer enabled, non-paused sensors than N | never grouped, never held (`too_few_sensors`) |
| N reached, then members leave before the decision | back to `open`; decision on the final count (maybe released) |
| Every member recovers inside the window | `released / no_members`, nothing sent (as today: a problem recovered before it was sent sends nothing) |
| Sensor matched by two rules on one channel | listed once on that channel |
| Two sensors of a device fail W + 1 s apart, N = 2 | two incidents, each released (the window is fixed by design) |
| A switch with 48 ports down | one message; lists capped (Telegram 20 lines, Teams 25 facts, email and webhook 200) with "+N more" |
| Long-lasting problem (one sensor down for weeks) after a partial recovery | the incident stays `partially_recovered`; new failures of other sensors open a new incident (no silent join forever) |
| Long-lasting `notified` incident (no partial) | new sensors join silently while it lasts (requirement); reminders name them (open question Q3) |
| Member re-fails after the final recovery | the incident is closed; a new incident |
| IMMEDIATE first alert acknowledged via its own button | sensor token → that sensor only (as today) |
| Event sensors (trap / syslog / port_flap / config backup) | sensors like any other: members when a rule makes them sendable |
| Device disabled (all sensors paused) | rows suspended → members suspended; recover when resumed and up |
| Channel deleted mid-incident | ignored at send time (as today) |
| Test clock jumps (QA) | `decide_at` / `recovery_check_at` are absolute; the loop wakes on clock change |
| Device moved to another group mid-incident | override re-resolved; a collecting incident is released if now `off`; notified incidents finish |
| Two passes racing (background loop + `idle()`) | incident rows claimed `FOR UPDATE SKIP LOCKED`, in-flight marker, as rows |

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
| subject tag `escalation` / `reminder` | ESCALATION / REMINDER (existing) | הסלמה / תזכורת (existing) |
| subject tag `partial` | PARTIALLY RECOVERED | התאוששות חלקית |
| subject tag `recovered` | DEVICE RECOVERED | ההתקן חזר לתקינות |
| `in_problem` | {n} sensors of this device are in a problem | {n} חיישנים של ההתקן בתקלה |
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

`[NetworkMonitor] {severity prefix}{stage tag }{kind tag}{after maintenance}: {device} ({count})` — e.g.
`[NetworkMonitor] DEVICE PROBABLY DOWN: core-sw (3 sensors)`,
`[NetworkMonitor] SUMMARY MULTIPLE PROBLEMS: core-sw (4 sensors)`,
`[NetworkMonitor] ESCALATION DEVICE PROBABLY DOWN (after maintenance): core-sw (3 sensors)`,
`[NetworkMonitor] PARTIALLY RECOVERED: core-sw (1 of 4 sensors still failing)`,
`[NetworkMonitor] DEVICE RECOVERED: core-sw (4 sensors)`;
he: `[NetworkMonitor] ההתקן כנראה מושבת: core-sw (3 חיישנים)`, `[NetworkMonitor] סיכום מספר תקלות: core-sw (4 חיישנים)`,
`[NetworkMonitor] הסלמה ההתקן כנראה מושבת (לאחר תחזוקה): core-sw (3 חיישנים)`,
`[NetworkMonitor] התאוששות חלקית: core-sw (1 מתוך 4 חיישנים עדיין בתקלה)`,
`[NetworkMonitor] ההתקן חזר לתקינות: core-sw (4 חיישנים)`.
With `severity_in_subject`: `[NetworkMonitor] [Critical] DEVICE PROBABLY DOWN: …` / `[NetworkMonitor] [קריטית] ההתקן כנראה מושבת: …`.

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
| `incident_escalation` | `ESCALATION — Device probably down: core-sw (10.0.0.2)`; list = active, unacknowledged members | `הסלמה — ההתקן כנראה מושבת: core-sw (10.0.0.2)` |
| `incident_reminder` | `REMINDER — Multiple problems: core-sw (10.0.0.2)`; list as escalation | `תזכורת — מספר תקלות: core-sw (10.0.0.2)` |
| `incident_partial_recovery` | `Partially recovered: core-sw (10.0.0.2)` / (trigger A) `The device is reachable again.` / `1 of 4 sensors still failing` / `Still failing:` list (status, since) / `Recovered:` list (`recovered at 12:05`) | `התאוששות חלקית: core-sw (10.0.0.2)` / `ההתקן נגיש שוב.` / `1 מתוך 4 חיישנים עדיין בתקלה` / `עדיין בתקלה:` / `חזרו לתקינות:` (`חזר לתקינות ב-12:05`) |
| `incident_recovery` | `Device recovered: core-sw (10.0.0.2)` / `All 4 sensors recovered:` list (`recovered at …`) / `Problem since: …` | `ההתקן חזר לתקינות: core-sw (10.0.0.2)` / `כל 4 החיישנים חזרו לתקינות:` / `בעיה מאז: …` |

Acknowledged members are left out of escalation / reminder lists (they send nothing); in summary, partial and
final lists they carry the marker `(acknowledged)` / `(אושר טיפול)`.

### Email HTML

As today's HTML (`dir="rtl"` for he, the Acknowledge button, the link): a heading line with the headline, the facts
table (Device, Group, situation line, Problem since, Time, Rules, Incident), then a second table **Sensors** with
columns Sensor / Status / Message / Since (partial: two tables *Still failing* and *Recovered*, recovery: one table
*Recovered* with a "Recovered at" column), then *Also in a problem on this device* as one line.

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
`<b>תקלות נוספות בהתקן:</b>`, `<b>בעיה מאז:</b>`, `<b>כללים:</b>`, `פתיחה ב-NetworkMonitor`). At most 20 sensor lines,
then `+{n} more` / `ועוד {n}`; the whole text truncated at 4096 as today. Acknowledge button / link per channel
config, with the incident token.

### Microsoft Teams card

As the 2b-3 card: title TextBlock = the subject without `[NetworkMonitor] ` (e.g. `DEVICE PROBABLY DOWN: core-sw (3
sensors)`), colour `Attention` (problem / summary with a listed `down`), `Warning` (only warnings, escalation,
reminder, partial), `Good` (recovery). FactSet 1: Device, Group, Situation (`3 sensors of this device are in a
problem`), Since, Rules, Incident. FactSet 2 (one fact per listed sensor): title = sensor name, value = `DOWN — Host
unreachable` (partial / recovery: `UP — recovered at 12:05`); at most 25, then a fact `+{n} more`. Then a TextBlock
*Also in a problem on this device: CPU (WARNING)*. Actions: Acknowledge (incident token, `ack_link`), Open in
NetworkMonitor (device page). Hebrew: same texts in Hebrew, `"version": "1.5"`, `"rtl": true`.

### Webhook

The JSON of api.md § [grouping] Notification payload, `Content-Type: application/json`, unchanged headers.

## Open questions for the owner

| # | Question | Recommendation |
|---|---|---|
| Q1 | The WAIT window starts **after** a rule's `delay_s` (first message at `delay_s + W`). The alternative (window running during the delay) shortens other sensors' delays or stops grouping when `delay_s ≥ W`. OK? | Keep: after the delay (D3); the UI shows the total. |
| Q2 | An incident sent as "multiple problems" whose ping sensor fails later: the requirement says joiners send nothing, so nobody hears "probably down" until a reminder / escalation. Send one update message on that change? | Yes, one `incident_update` message at most once per incident, only for multiple → probably down. Not in this design until you confirm. |
| Q3 | Sensors join a `notified` incident silently for as long as it lasts (until a partial recovery). A device with 3 sensors down for weeks would swallow a new failure weeks later. Add a join age limit? | No limit in 1.8.0 (the partial-recovery cut-off and reminders cover most cases); revisit with feedback. If wanted: joins only within 24 h of the grouped message. |
| Q4 | Partial recovery = at most one per incident, when the device is reachable again or fewer than N still fail, after a settle window (W after the last recovery, capped at 10 W). Acceptable? | Yes (D6). |
| Q5 | In WAIT mode even a single failing sensor's alert is sent W (30 s) later than today (content unchanged). Acceptable as the price of WAIT? | Yes; rules that must alert instantly use IMMEDIATE (or `off` on the device / group). |
| Q6 | AI alert notes (`ai_note`) on incident messages? | Not in 1.8.0 (D14); individual messages keep them. |
