# Infrastructure load harness — measured results (F0-10)

What the harness is and how its pass criterion works: architecture § IT.3.10. Product rule (a) and the
reference load: infra-monitoring.md § 3.9 (decision D20). This file holds **measured numbers only**, each with
the machine and the conditions it was measured under.

## How to run it

```
# an EMPTY database (the harness refuses one that has users); PostgreSQL on the same host
createdb netmon_harness
netmon infra-harness --database-url postgresql://USER:PASS@localhost:5432/netmon_harness \
    --profile large --out ./harness-report                 # TimescaleDB mode
netmon infra-harness ... --plain --out ./harness-report    # plain-PostgreSQL mode (new empty database)
```

- Profiles (every number is an option): `small` 2 000 template sensors / 5 sockets, `medium` 10 000 / 20,
  `large` 20 000 / 50 (the design target), `xlarge` 40 000 / 100; warm-up 300 s, measured 1 800 s by default.
  `--sensors`, `--sockets`, `--ping-sensors`, `--warmup-s`, `--measure-s`, `--latency-ms` (synthetic answer
  latency, default 50), `--fail-rate`, `--churn` override them; overrides are listed in the report's notes.
- Each device gets two synthetic bindings: `harness_avail` (availability: 3 sensors every 60 s, 2 every 120 s,
  2 channels each) and `harness_capacity` (capacity, stretched when degraded: 5 sensors every 300 s on a 10-row
  query) — 10 template sensors per device plus the collection-status sensor. Due: ≈ 0.0833 sensor runs/s and
  0.150 measurement rows/s per device (2 000 sensors ≈ 30 rows/s; 20 000 ≈ 300 rows/s, the order of the
  design target of ≈ 250 rows/s).
- Output: `report-<profile>-<mode>.json` (schema 1, validated before it is written) and `.md` (the table below
  is that file's content). A profile **holds** when, over a measured period of at least 1 800 s: lag p95 ≤
  `infra_lag_warning_s`, no write failures, event-loop lag p95 ≤ 200 ms, dashboard data p95 ≤
  `dashboards_data_budget_ms`. A shorter run is reported as a smoke run and never "holds".
- Runs on Linux (Docker or native) and natively on Windows; where `/proc` is missing (Windows), process CPU
  comes from `os.times()` and RSS / PostgreSQL CPU are reported as `null` ("not measured"), never estimated.

## Run 1 — smoke run of the small profile on the development container (2026-12-02)

**Machine:** the shared development container — 4 vCPUs, 15.7 GiB RAM, PostgreSQL 16.15 on the same host,
Linux 6.18. **Not the reference machine** (8 vCPU, 32 GB, SSD): the CPUs are shared with other developers'
processes (test suites, end-to-end runs and editors were active during the runs; the harness takes the shared
suite lock so no other full suite ran at the same time, but a few short targeted test runs of mine overlapped
the TimescaleDB measurement for about a minute). Profile `small` (2 000 template sensors, 200 devices, 5
sockets), warm-up 300 s, **measured 900 s** (not 1 800 s: a smoke run).

| Measure | TimescaleDB | Plain PostgreSQL |
|---|---|---|
| Sensor runs / s: due → achieved | 16.67 → 16.68 | 16.67 → 16.72 |
| Lag p50 / p95 / max (s), worst 5-min window | 0.01 / 0.19 / 0.69 | 0.01 / 0.11 / 0.65 |
| Measurement rows / s: due → written ¹ | 30 → 38.0 | 30 → 38.2 |
| Measurement rows written in 900 s | 34 281 | 34 397 |
| Write batch latency p95 (ms) | 140.5 | 127.1 |
| Result queue depth max · write failures · producer waits | 14 · 0 · 0 | 20 · 0 · 0 |
| Database size growth (MB / h) · WAL (kB / s) | 15.5 · 193.2 | 13.0 · 19.8 |
| PostgreSQL CPU (% of one core) ² | 2.3 | 1.6 |
| NetworkMonitor process CPU (% of one core) ³ · RSS max (MB) | 6.9 · 322 | 7.1 · 334 |
| Event-loop lag p95 / max (ms) | 1.8 / 476 | 1.9 / 460 |
| WebSocket frames / s per socket: filtered · unfiltered | 0.26 · 20.7 | 0.26 · 20.7 |
| Slow-client drops · reconnects (measured period) | 0 · 0 | 0 · 0 |
| Dashboard data, 20 widgets, every 10 s: p50 / p95 (ms) | 152 / 541 | 147 / 565 |
| `GET /api/tree` every 10 s: p50 / p95 (ms) | 173 / 536 | 178 / 567 |
| Load state | ok throughout (0 stretched) | ok throughout (0 stretched) |
| Criteria (lag, failures, loop, dashboard) | all met — smoke run, not "holds" | all met — smoke run, not "holds" |

¹ "Written" includes the collection-status sensors' rows (one per (device, source) job), which "due" does not
count. ² All `postgres` processes of the host, accumulated per process every 10 s (other databases included).
³ The harness's own clients (5 sockets, the dashboard and tree callers) run inside the server process and are
included.

### What this run shows

- At 2 000 binding sensors (≈ 38 rows/s) the collector keeps up exactly (runs achieved = due), the measured lag
  stays far below the 30 s warning delay (p95 ≤ 0.2 s), the bounded result queue never filled (no producer
  waits, no write failures) and the load state stayed `ok`.
- The whole server process used ≈ 7 % of one core and ≈ 320 MB RSS at this size on this container.
- The two database modes behave alike at this size (lag, write latency, CPU). The WAL rate of the TimescaleDB
  run (193 kB/s vs 20 kB/s) is not attributable to the mode from this data: short targeted test runs of mine
  overlapped that measurement, and 15 minutes is too short for compression to show; re-measure on the
  reference machine.
- Filtering works as designed at this size: a filtered socket (20-sensor subscription) received ≈ 0.26 frames/s,
  an unfiltered one ≈ 21 frames/s (every `sensor.update`).

### What it does not show

- **Not a ceiling, and not the D20 measurement.** One server's ceiling is the largest profile that holds for
  30 minutes on the reference machine; this run is 15 minutes of the smallest profile on a shared 4-vCPU
  container. Linear extrapolation of these figures to 20 000 sensors is not evidence and is not offered as such.
- **Synthetic collection only.** The `synthetic` kind makes no network call (a fixed 50 ms answer latency): no
  TLS, no HTTP parsing of real payloads, no WinRM / vSphere thread pools. Real collectors cost more per query.
- No network (ping / SNMP) sensors were in this run (`--ping-sensors 0`), so the network poller's share is not
  measured here.
- No load-drop phase: recovery time after `degraded` is not measured (the state never left `ok`).
- One run per mode, no repetitions: no variance figure.

### Observations to follow up

- **Event-loop lag spikes** of ≈ 0.5 s (max) with a p95 of ≈ 2 ms: rare single stalls of the event loop. The
  pass criterion uses p95, but a half-second stall delays every socket and request at that moment; worth a
  profile on the reference run (candidates: a large synchronous JSON encode, a garbage-collector pause on the
  shared container, the `GET /api/tree` build).
- **A burst of first collections drops the sockets once:** when many bindings' first collections run at the
  same moment (here: 400 bindings created within a minute, each collected at once on bind; the same happens
  when the collector starts with many bindings due), the burst of `sensor.update` frames overflowed the
  per-socket queues and the hub dropped all 5 sockets as slow clients (in-process clients make this worse:
  they share the server's event loop) (the harness clients reconnect, as the SPA does). In the measured period
  (steady state) there were no drops. Spreading the first collections (jitter, as the network poller does at
  start) would avoid it; not changed here (collector scheduling, a separate decision).
- Dashboard data p95 ≈ 0.5 s and tree p95 ≈ 0.5 s on this shared container are well inside the 3 s budget but
  should be re-measured on the reference machine.

## Run 2 — small profile after the first-collection spread (IT-X27), 2026-12-02

**Machine and conditions:** the same shared development container as Run 1 (4 vCPUs, 15.7 GiB, PostgreSQL 16.15
on the same host, Linux 6.18). Build: `infra` at 5873655 (IT-X27: first collections spread over
`min(interval, 60 s)`, a user's bind immediate for the first 10 within the window). Profile `small`, warm-up
300 s, **measured 600 s** (a smoke run, shorter than Run 1's 900 s). **Other load during the runs:** my own
targeted test runs (backend suites of 1–3 minutes) overlapped both measured periods several times, and other
developers' processes were active; the figures below are therefore noisier than Run 1's.

| Measure | TimescaleDB | Plain PostgreSQL |
|---|---|---|
| Sensor runs / s: due → achieved | 16.67 → 16.68 | 16.67 → 16.67 |
| Lag p50 / p95 / max (s), worst 5-min window | 0.01 / 0.05 / 0.63 | 0.01 / 0.05 / 0.67 |
| Measurement rows / s: due → written | 30 → 37.95 | 30 → 38.11 |
| Write batch latency p95 (ms) | 88.4 | 95.2 |
| Result queue depth max · write failures · producer waits | 5 · 0 · 0 | 9 · 0 · 0 |
| Database size growth (MB / h) · WAL (kB / s) | 14.9 · 435 | 12.7 · 19.7 |
| PostgreSQL CPU (% of one core) | 6.3 | 1.6 |
| NetworkMonitor process CPU (% of one core) · RSS max (MB) | 6.8 · 339 | 6.9 · 311 |
| Event-loop lag p95 / max (ms) | 2.1 / 476 | 1.9 / 447 |
| WebSocket frames / s per socket: filtered · unfiltered | 0.27 · 20.7 | 0.27 · 20.8 |
| Slow-client drops · reconnects (measured period) | 0 · 0 | 0 · 0 |
| Dashboard data p50 / p95 (ms) | 150 / 531 | 153 / 568 |
| `GET /api/tree` p50 / p95 (ms) | 166 / 589 | 177 / 579 |
| Load state | ok throughout | ok throughout |

**The burst drop is NOT gone.** In both modes every socket (5 of 5) was dropped once as a slow client, 4–5 s
after the harness finished creating the 400 bindings (setup 69 s / 87 s) — the same symptom as Run 1. The
steady state stays clean (0 drops in the measured periods). The measured lag p95 is lower than Run 1's
(0.05 s vs 0.11–0.19 s), consistent with spread first collections, but one run per mode gives no variance.

**What fills the sockets (a separate diagnostic run, small profile, warm-up 60 s, measured 60 s, with a
broadcast counter patched in from a scratch script, not product code):** in the second of the drop the hub was
asked for 2 255 broadcasts — **962 `sensor.update` frames with `status_changed: true`** (each with its
`event.created`), 153 plain `sensor.update`, 90 `device.status`, 87 `infra.collection`. A full socket queue held
872–962 status-changing updates. Status changes pass every socket filter (dash-D1 rule), so filtered sockets
fill as fast as unfiltered ones. The seconds before carried 204–520 broadcasts / s. ≈ 960 status changes within
one second is far above what the spread schedules (≈ 35 / s at this size), so the burst is a **backlog released
at once**, not the schedule. Not yet determined: which backlog (candidates, unverified: the collector loop or
the batch writer delayed while 400 binds each trigger a full plan reload — `run_binding_soon` re-reads every
binding per bind, O(N²) for a bulk bind — then one batch's frames broadcast synchronously, faster than any
socket queue of 1 000 can drain). Follow-up for the architect: decide between coalescing bind-time reloads,
chunking the writer's frames, and a hub-side rule for status-change floods (the hub is network-line code).

## Finding — what drops the sockets, and a proposed change (for decision; nothing changed yet)

**(1) The mechanism, with evidence.** `netmon/realtime/hub.py` (shared network-line code, the same on `main`)
gives each socket an `asyncio.Queue(maxsize=1000)` (`_Client.queue`, a constant — **not a setting**) drained by
one sender task per socket. `Hub.broadcast` (and `send_to_user(s)`, `broadcast_topic`) put each frame with
`put_nowait`; on the first `QueueFull` the hub logs "Dropping slow WebSocket client", removes the socket and closes
it with **1008**. Frames broadcast in one event-loop tick cannot be drained in between, so **1 001 frames in one
tick close every socket**, filtered ones too (status changes pass every filter, dash-D1). Pinned by
`backend/tests/test_ws_burst.py` (hub only, fake sockets): 1 001 status-changing frames in one tick -> all 3 sockets
closed 1008; 1 000 -> kept; 5 000 spread over ticks to fast clients -> all delivered; a client slower than the
frame rate -> dropped once 1 000 wait.
- In Run 2 the burst came from the infra batch writer: `collector/writer.py` `apply_batch` broadcasts every
  `sensor.update` of a committed batch (up to `infra_write_batch_max` = 500 results, several sensors each) in one
  synchronous loop, then the `event.created` frames. The diagnostic run's full queues held 872–962 status-changing
  updates: one batch's frames. Batches grow when writes slow down (setup of 400 binds), so the size of the burst
  follows the backlog, not the schedule — the first-collection spread cannot prevent it.
- **Not infra-only.** The network line has a synchronous producer of the same kind: the dependency cascade
  (`services/dependencies.py`, after its commit) broadcasts one status-changing `sensor.update` per child sensor it
  turns `unreachable`, in one loop, plus their events (`events_svc.published`). A down core switch with ≥ ~500
  dependent sensors (two frames each) closes every open screen at the moment it matters most. (By code reading;
  the hub test above reproduces the hub side; not reproduced end to end with the poller here.)

**(2) What the client does after a drop** (`frontend/src/api/ws.ts`, `hooks/live.tsx`, by code reading): the
indicator turns "closed" (red word), it reconnects after 1 s / 2 s / 5 s / 10 s, re-sends its subscriptions and
`onReconnect` invalidates the tree, home dashboard, sensors, sensor, device, maintenance, topology, discovery,
ports, templates, settings, rules / conditions, ingest, backups, flows, new devices and report runs. **Not**
invalidated: the event list (`['events', …]`), the dashboard builder's dashboards and their data
(`['dashboards', …]`) and every infra query (`['infra', …]`: collection state, bindings, views) — those stay as
they were until their own refetch. So: a visible blip, then correct state for the core screens; possibly stale
event / builder-dashboard / infra views (not verified in a browser).

**(3) Proposed change (shared hub; decision of the network architect).**
- Hub: never close a socket for overflow. Per socket, `sensor.update` frames still queued are **coalesced by
  sensor id** (latest wins; `status_changed` kept true if any coalesced frame had it). When the queue still reaches
  its bound, the hub drops the socket's queued coalescable frames (`sensor.update`, `device.status`,
  `infra.collection`), enqueues **one** `{"type": "resync", "data": {"reason": "overflow", "dropped": N}}` and logs
  a warning (rate-limited) — nothing silent: the client is told and refetches. A socket whose sender has not
  completed a send for a stated time is still closed (a dead client, not a slow burst). Memory per socket stays
  bounded by the queue bound.
- Setting `ws_queue_max_frames` (default 1 000, range 100–100 000, reason "frames waiting per open screen;
  above it the screen is told to refresh instead of receiving every change"), registered with the dash-D1 limits.
- Client: on `resync`, run the `onReconnect` invalidation (and add the missing keys of (2) to it); the indicator
  shows a short "refreshed" state so the gap is visible.
- Infra side (ours, independent of the hub): `apply_batch` yields to the loop every N frames (`await
  asyncio.sleep(0)`) so the senders drain between chunks — fewer resyncs, not a fix on its own.
- Behaviour with every infra area OFF: not "exactly today" — a deliberate improvement on the network line (no
  closed sockets on bursts); proposed as a network-line change with its own tests: one-tick burst of 5 000 ->
  sockets stay open, one `resync`, latest value per sensor delivered; coalescing order; the bound from the
  setting; a stuck sender still closed; filtered sockets; `send_to_user` frames never coalesced away
  (assistant messages); the dependency-cascade scenario end to end (poller + 600 dependent sensors).

## Open item — the reference run (D20)

The reference run (profiles `small` … `xlarge`, both modes, 30 minutes measured each, on 8 vCPU / 32 GB / SSD
with PostgreSQL 16 + TimescaleDB on the same host) needs a machine the owner provides. Until then the one-server
ceiling is **not measured**, and the design target (≈ 20 000 sensors / ≈ 250 rows/s) remains an estimate. When
the reference run is below the target, the architect reports to the owner before S1 starts (D20).
