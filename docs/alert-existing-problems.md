# Existing problems when a rule is created or enabled (release 1.8.0)

Marker **[existing]** in [api.md](api.md#existing-existing-problems-on-rule-create--enable) and
[data-model.md](data-model.md#existing-existing-problems-on-rule-create--enable-release-180). Builds on per-device
alert grouping ([alert-grouping.md](alert-grouping.md)).

## Problem

An alert rule notifies on a status **change** (`apply_event` creates an `alert_state` row only when a sensor changes
into a status the rule matches). A rule created — or a disabled rule enabled — while sensors are already down sends
nothing for them, and the user never hears about problems that already exist. Seen in production: 758 sensors were
down for a day and no message was sent, because the default rule was created after they failed.

## Final behaviour (summary)

1. When a rule is **created** (rule form, the "create the default rule" offers) or a **disabled rule is enabled**
   (switch in the rules list), the UI shows how many sensors that the rule matches are already in a status the rule
   alerts on: "**X sensors on Y devices are already in a problem state this rule covers**", by status, with the
   devices.
2. The user chooses, **per action** (never stored on the rule):
   - **(a) Do nothing** — the default. Nothing is sent and nothing is recorded; the rule notifies future changes.
   - **(b) Send one summary** — one message per enabled channel of the rule: "N sensors on M devices are already in
     a problem state", the top 20 devices and a link to the problems view filtered to the rule. No per-sensor state
     is created (§ D4: no recovery messages follow for them).
   - **(c) Notify them as new problems** — they go through the normal engine path as if they had just changed:
     per-device grouping applies, the rule delay is not re-applied, maintenance / acknowledgement / dependency /
     port-flapping holds are respected, and escalations, reminders and recovery messages follow as usual.
3. Before (b) or (c) is executed a **confirmation step** shows the exact numbers the choice produces: messages per
   channel (incident messages and individual messages for (c)), what is deferred (maintenance, flapping) and what is
   never sent (acknowledged), escalations that will follow. When (c) would send **more than 20 messages to one
   channel** the confirmation additionally requires an explicit tick "Yes, send N messages to <channel>", and says
   why.
4. The result toast says what was sent (b) or queued (c). The event log and (when the `audit` feature is ON) the
   audit log record the action with the actor. Clicking twice never sends twice.
5. Viewers see nothing of this (the rules page is admin-only); every endpoint answers `403` to them.

## Decisions

**D1 — "Already in a problem state this rule covers" = exactly what the engine would match.** A sensor S is
*covered now* by rule R when R's matching for a `status_change` of S to its **current** status succeeds, i.e. the
`apply_event` query: `S.status ∈ R.on_statuses ∩ {down, warning}`, `R.sensor_id IS NULL OR R.sensor_id = S.id`
(**[scope]** since migration `0025`: R's scope matches S — api.md § [scope]; a scope change of an enabled rule offers
the same preview and choice, see api.md "[scope] Existing problems on a scope change"), and,
while `alert_severity` is ON, `cardinality(R.severities) = 0 OR S.severity IS NULL OR S.severity ∈ R.severities`
(the sensor's current problem severity is what a status change to that status would carry). The rule's own
`enabled` is ignored (the preview of a disabled rule answers "if it were enabled now"). Sensors of a disabled
device or disabled sensors are `paused`, never down / warning, so they are never counted; `unreachable` children of
a down parent are not counted (the dependency suppression — they would never alert).

**D2 — "Existing problem" excludes what the engine already handles.** Of the covered sensors, those that have a
*live* `alert_state` row of R are excluded and reported as `already_handled`: status down / warning and at least one
of — notified (`notified_channel_ids` non-empty or `primary_sent_at` set), due (`due_at` set), held
(`incident_hold`), suppressed (`maintenance_suppressed` / `flap_suppressed`), or in flight (`sending_since` younger
than 10 min). A *dead* row (problem status, never notified, nothing pending — left by a rule that was disabled while
the sensor changed) counts as no row. For a new rule there are no rows; for the create flow the action runs right
after the create, and a sensor that failed in between already has a live row (no double message).

**D3 — "Enabled again".** A rule PATCHed from `enabled: false` to `true`. While it was disabled `apply_event`
created no rows for it and deleted its never-notified rows when due; rows it had already notified stay (the
recovery of those problems still follows — 1.7.0 behaviour). So on enable: sensors that failed while the rule was
disabled are *existing problems*; sensors the rule notified before it was disabled and that are still in a problem
are `already_handled` (they were told; their recovery follows) — also when their status changed between down and
warning meanwhile (that change is not re-sent). The same preview and choice as for a new rule.

**D4 — Recovery after a summary (b): no recovery messages for summarised sensors.** The summary creates **no
per-sensor state** (no `alert_state` row, no incident). When a summarised sensor recovers nothing is sent; when it
fails again later (a real status change) the rule notifies it as any new problem, and that problem's recovery
follows as usual. A down ↔ warning change of a summarised sensor is a status change the rule matches and is
notified as a new problem (exactly as option (a) would). Justification:
- The owner rule "no *recovered* for something the user was never individually told about": a summary lists at
  most 20 devices, never the individual sensors, so per-sensor recoveries would name things the user never saw.
- One "recovered" per summarised sensor would be the very flood the summary avoids (758 recoveries).
- A follow-up "the existing problems are resolved" message would need the set of summarised sensors stored and a
  new message type with its own timing (partial / all) — that is what (c) gives, with the engine's proven
  incident semantics. The two options stay distinct: (b) = a one-off report, (c) = tracked problems.
- The summary itself says so ("No individual messages or recovery messages are sent for them; new failures are
  notified as usual. Open the list: <link>"), and the linked problems view always shows the live state.

**D5 — Option (c) leaves the engine exactly where a rule that existed all along would be.** For every existing
problem the action writes the `alert_state` row that `apply_event` would have written for the sensor's current
problem — same columns, same values — with these explicit choices:

| Column | Value | Why |
|---|---|---|
| `status`, `event_id`, `severity` | the sensor's current status, the `status_change` event that put it there, the sensor's current severity | as if this event had just been processed |
| `problem_since` | the start of the sensor's current problem: the time of its first status change into a status R matches after the last change into one R does not (down → warning keeps it, as `apply_event`) | same as a row that existed all along |
| `due_at` | now, raised to the dependency hold computed from `problem_since` (`parent_hold_until(device, problem_since)`; in practice long past) | the rule delay is **not** re-applied (owner rule: they are long past it) |
| `hold_reason` / `hold_since` / `hold_until` | `dependency` when the hold is still in the future, else NULL | pending-notification bookkeeping |
| `escalation_due_at` | now + `escalation_after_s` (when the rule escalates) | the timer restarts from the notification, exactly as when a problem leaves maintenance or flapping (`left_maintenance`); an escalation before (or seconds after) the first message would be a second flood |
| `primary_sent_at`, `notified_channel_ids`, `escalated_at`, `next_reminder_at`, `reminders_sent`, `incident_*`, `maintenance_suppressed`, `flap_suppressed` | NULL / empty / 0 / false | not notified yet |

The engine then does the rest in its next pass, unchanged: step 1 sends, suppresses (maintenance, port flapping:
held and re-armed when they end, then sent with "(after maintenance)" / "(after flapping)") or skips (acknowledged:
nothing is sent, the row waits; an unacknowledge sends it, 2b-1 rule); G1 groups per device (an incident opens,
held for W, one incident message when ≥ N sensors, else individual messages; a device with a notified accepting
incident covering the channel joins silently); results set `primary_sent_at`, `notified_channel_ids`, reminders.
Recovery, escalation, reminders, update and partial recovery afterwards are the normal flows. Equivalence (tested):
the rows, incidents, members and every later message equal those of a control run in which the rule existed when
the sensors failed and the device was in maintenance until the action time (the engine's existing "re-arm at
now" path), except the `after_maintenance` marker.

**D6 — Numbers before confirming; the flood threshold is 20 messages per channel.** The preview estimates, per
enabled channel of the rule, the messages each option sends now: (b) = 1 per channel; (c) = per device, using the
engine's own inputs (resolved grouping, N, W, mode, accepting incidents): a grouped device = 1 incident message (2
in IMMEDIATE mode: the first alert and the summary), a device joining a notified incident that covers the channel =
0, otherwise one individual message per sensor; acknowledged sensors (never sent) and sensors in maintenance /
flapping (sent when that ends) are listed apart; the escalation channels' estimate is given the same way ("if not
acknowledged within …"). It is an estimate in exactly one respect: a sensor that changes status between preview and
action. **Threshold 20 per channel** — the Telegram API limit for one group chat is 20 messages per minute (more are
delayed or refused), the incident lists already cap Telegram at 20 lines, and 20 messages is what a person still
reads one by one. Above it, the API refuses (c) without `confirm_flood: true` (`409 flood_confirmation_required`)
and the UI asks for the explicit tick. The action also refuses when its own estimate exceeds the total the user
confirmed (`expected_messages`): `409 preview_changed` and the UI shows the new numbers.

**D7 — Idempotent, recorded, one at a time.** Each confirmation dialog generates a `request_id` (UUID) that stays
the same however often the button is pressed. The action stores one row in `alert_rule_existing_actions`
(**migration `0024`**: state cannot live in existing tables — the audit log is off by default, `events` has no key
column, and (b) must not create `alert_state` rows). The same `request_id` again → the stored result with
`replayed: true`, nothing sent; while it is still running → `409 action_in_progress`. For (c), a second action with
another id finds every sensor `already_handled` (live rows) and sends nothing. Events: (b) one `notification_sent`
row (device NULL) `Sent EXISTING PROBLEMS SUMMARY (rule "All": 758 sensors on 40 devices) to Ops mail, Ops TG;
requested by admin` (failures: one `notification` row per channel as today); (c) one `system` row `Existing problems
of rule "All" queued as new problems by admin: 758 sensors on 40 devices` and the engine's usual
`notification_sent` / `alert_grouped` / `notification_held` rows. Audit (feature `audit`): `alert_rule.existing_problems`
with the actor, entity = the rule, `changes` = action, counts, channels, request id.

**D8 — Concurrency with the running engine.** Option (c) runs under the alert engine's lock (the lock
`apply_event`, the loop's claim and acknowledge take), in one transaction, locking in a fixed order: the rule row
(`FOR UPDATE`), then the rule's `alert_state` rows in ascending `sensor_id` (`FOR UPDATE`), then the upserts in
ascending `sensor_id`. The upsert never overwrites a live row (its `WHERE` repeats D2's condition). So: a status
change processed before the action leaves a live row → excluded; one arriving during the action waits for the lock
and is applied afterwards to the new row as a normal change (recovered → row deleted, never sent; down ↔ warning →
one message with the new status). Never two messages for one problem. Option (b) only reads (rule row locked
briefly to serialise actions of one rule; a second running summary of the same rule → `409 action_in_progress`).

**D9 — Limits.** Preview: counts are complete; the device list is paginated (`page`, `page_size` ≤ 100, sorted by
problem count desc, name); cheap — one query for the sensors plus the grouping resolution of their devices — and
called by the form with a 400 ms debounce. Summary: top **20** devices in every channel (`+N more devices`), the
webhook's `devices` likewise (with `devices_truncated`). Option (c) uses the engine's batch (500 rows per pass;
several passes for more); the action itself writes at most 10 000 rows (above: `422 too_many_problems`, never seen in
practice — use maintenance or a narrower rule).

**D10 — Not stored on the rule.** The choice applies to one action. There is no rule column and no setting; the
dialog defaults to (a) every time.

## Interaction with existing behaviour

| Mechanism | (b) summary | (c) notify as new |
|---|---|---|
| Rule delay `delay_s` | — | not re-applied (due now) |
| Dependency hold | unreachable children not counted | from `problem_since` (usually past) |
| Maintenance | counted, listed as "in maintenance" | held, sent with "(after maintenance)" when it ends |
| Port flapping (2b-3) | counted | held, sent with "(after flapping)" when it stops |
| Acknowledged sensors | counted, shown as acknowledged | nothing sent; sent if unacknowledged (2b-1) |
| Grouping | — | G1–G6 unchanged (device incident, window W, joins) |
| Escalation / reminders | none | normal; escalation timer from now |
| Recovery | none (D4) | normal (individual or incident) |
| Event log | `notification_sent` (device NULL) | `system` + the engine's rows |
| WebSocket | `event.created` | `event.created`, `sensor.pending`, `device_incident.updated` as usual |

## Message texts

Language = `settings.default_language`; times in `settings.timezone`. Status names from `STATUS_NAMES`.

| Key | en | he |
|---|---|---|
| subject | `[NetworkMonitor] ALREADY IN A PROBLEM: 758 sensors on 40 devices (rule "All")` | `[NetworkMonitor] כבר בתקלה: 758 חיישנים ב-40 התקנים (כלל "All")` |
| headline | `758 sensors on 40 devices are already in a problem state` | `758 חיישנים ב-40 התקנים כבר נמצאים בתקלה` |
| one sensor / device | `1 sensor` / `1 device` | `חיישן אחד` / `התקן אחד` |
| explanation | `The alert rule "All" was created or enabled while these problems already existed. No individual messages or recovery messages are sent for them; new failures are notified as usual.` | `כלל ההתראה "All" נוצר או הופעל כשהתקלות האלה כבר היו קיימות. לא יישלחו עליהן הודעות נפרדות או הודעות חזרה לתקינות; תקלות חדשות יודיעו כרגיל.` |
| by status | `By status: 700 DOWN, 58 WARNING` | `לפי סטטוס: 700 תקלה, 58 אזהרה` |
| held | `Of these: 12 acknowledged, 30 in maintenance` | `מתוכם: 12 אושר טיפול, 30 בתחזוקה` |
| devices title | `Devices with the most problems` | `ההתקנים עם הכי הרבה תקלות` |
| device line | `core-sw (10.0.0.2) — 12 sensors: 10 DOWN, 2 WARNING` | `core-sw (10.0.0.2) — 12 חיישנים: 10 תקלה, 2 אזהרה` |
| more | `+22 more devices` | `ועוד 22 התקנים` |
| rule / requested by / time | `Rule` / `Requested by` / `Time` | `כלל` / `לבקשת` / `זמן` |
| link | `Open the list in NetworkMonitor` | `פתיחת הרשימה ב-NetworkMonitor` |

- **Email**: subject above; text body = headline, explanation, by status, held (when non-zero), devices title and
  lines, more, `Rule: All`, `Requested by: admin`, `Time: 2026-11-26 10:00 (Asia/Jerusalem)`, link. HTML: the same
  as a heading, paragraphs and a table *Device / Sensors / DOWN / WARNING* (`dir="rtl"` for he).
- **Telegram** (HTML mode): `<b>subject</b>`, headline, explanation, by status, held, `<b>devices title:</b>`, one
  `• device line` per device (≤ 20), more, `<b>Rule:</b> All`, link; plain mode = subject + text body; truncated at
  4096 as every message.
- **Teams**: title = subject without `[NetworkMonitor] `, colour `Attention` (any down) else `Warning`; TextBlocks
  headline + explanation; FactSet (Rule, By status, Of these, Requested by, Time); FactSet one fact per device (title
  = device name, value = `12 sensors: 10 DOWN, 2 WARNING`), ≤ 20 then `+N more devices`; action "Open in
  NetworkMonitor" (the link). he: Hebrew texts, `version 1.5`, `rtl: true`.
- **Webhook**: `event: "rule.existing_problems"`, payload in api.md § [existing] Notification payload.

## UI texts (en / he)

| Key | en | he |
|---|---|---|
| headline | `{sensors} sensors on {devices} devices are already in a problem state this rule covers` | `{sensors} חיישנים ב-{devices} התקנים כבר נמצאים בתקלה שהכלל הזה מכסה` |
| none | `No sensor this rule covers is in a problem state now.` | `אין כרגע חיישן בתקלה שהכלל הזה מכסה.` |
| explain | `The rule only notifies about status changes, so it will not send anything about these unless you choose so.` | `הכלל מודיע רק על שינויי סטטוס, ולכן לא ישלח דבר על אלה אלא אם תבחר בכך.` |
| option a | `Do nothing (notify only new changes)` | `לא לעשות דבר (להודיע רק על שינויים חדשים)` |
| option b | `Send one summary message per channel` | `לשלוח הודעת סיכום אחת לכל ערוץ` |
| option b hint | `No recovery messages will follow for these sensors.` | `לא יישלחו הודעות חזרה לתקינות עבור חיישנים אלה.` |
| option c | `Notify them as new problems` | `להודיע עליהם כתקלות חדשות` |
| option c hint | `Device grouping applies; escalations, reminders and recovery messages follow as usual.` | `קיבוץ לפי התקן חל; הסלמות, תזכורות והודעות חזרה לתקינות יישלחו כרגיל.` |
| per channel | `{channel}: {n} messages ({incidents} device messages, {individual} individual)` | `{channel}: {n} הודעות ({incidents} הודעות התקן, {individual} נפרדות)` |
| deferred | `{n} in maintenance or flapping: sent when that ends` | `{n} בתחזוקה או בריפרוף: יישלחו כשזה יסתיים` |
| acked | `{n} acknowledged: not sent` | `{n} שאושר טיפול בהם: לא יישלחו` |
| escalation | `If not acknowledged within {duration}: {n} escalation messages` | `אם לא יאושר טיפול תוך {duration}: {n} הודעות הסלמה` |
| flood | `This sends {n} messages to {channel} (more than {max}). Telegram allows about 20 messages a minute per chat.` | `פעולה זו שולחת {n} הודעות ל-{channel} (יותר מ-{max}). טלגרם מאפשר כ-20 הודעות בדקה לצ'אט.` |
| flood tick | `Yes, send {n} messages` | `כן, לשלוח {n} הודעות` |
| confirm b | `Send the summary` | `שליחת הסיכום` |
| confirm c | `Notify {n} sensors` | `הודעה על {n} חיישנים` |
| toast b | `Summary sent to {channels}` / failed channels named | `הסיכום נשלח אל {channels}` |
| toast c | `{sensors} sensors queued: {messages} messages` | `{sensors} חיישנים בתור: {messages} הודעות` |
| replayed | `Already done earlier — nothing sent again.` | `כבר בוצע קודם — לא נשלח שוב.` |

## Tests

Backend (`backend/tests/test_alert_existing_problems.py`, FakeClock, both DB modes): preview = engine matching for
every rule filter (statuses, sensor scope, severities on/off, paused / unreachable excluded, live vs dead rows, enabled
again after notified-while-enabled); (b) one message per channel with the payload / texts, no `alert_state` row,
nothing on recovery, a re-failure notified normally; (c) equal to the maintenance control run (rows, incidents,
members, later recovery and escalation messages), grouping on and off, IMMEDIATE mode, delay not re-applied,
maintenance / acknowledgement / flapping / dependency holds; idempotency (same request id, second action); status
change during the action; flood confirmation and `preview_changed`; viewer `403`; events and audit rows; templates
en / he for every channel. Frontend vitest: preview text and numbers, option default, confirmation step, flood
tick, toast, language switch re-render. E2E `tests/e2e/specs/109-rule-existing-problems.spec.ts`: create a rule while
sensors are down, once per option, against the webhook sink.
