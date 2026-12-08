# Backlog — 1.9.1

Fixes queued for the 1.9.1 patch release.

## § 1 Ports: `next_run_at` skewed against `last_run_at` in `GET /api/devices/{id}/ports`

- **Symptom.** `status.next_run_at - status.last_run_at` was not `port_inventory_min` when a port-inventory run
  of the device committed while the request was being served (the gap came out longer than the interval).
- **Not explained by this fix:** the E2E flake `31-ports-refresh:34` (558 s instead of 600 s, release-infra run job
  147426506556). With the current read order (status row first, flags second) this skew can only make the gap
  longer, not shorter; the 558 s case has another, still unknown, cause. Low priority: the job's artifact
  `e2e-network-shard-2` (test-results/logs) is the starting point.
- **Cause.** `last_run_at` / `last_ok_at` came from the `port_inventory_status` row read by the endpoint, while
  `next_run_at` was computed by `ports.scheduler.next_run_at` from `DeviceFlags.last_run_at`, which
  `eligibility.load_flags()` reads from the same table in another statement (`read.load_context`). Under READ
  COMMITTED a run committing between the two statements made the two values come from different runs.
- **Fix.** `ports.scheduler.next_run_at(flags, now, interval, last_run_at)` takes the run time explicitly and
  `ports.read.status_out` passes the shown row's `last_run_at`. Semantics unchanged (docs/api.md
  `PortInventoryStatus`): null when the interval is 0 or nothing is effective, `now` when never run.
  `status_out` is the only builder of `PortInventoryStatus` and the only caller of `next_run_at`.
- **Test.** `backend/tests/test_2b2_ports.py::test_ports_view_next_run_at_from_shown_row` commits a new
  `last_run_at` between the two reads (gate on `ports.read.load_flags`) and asserts
  `next_run_at - last_run_at == interval_min`.

## § 2 Help next to every setting (owner request; network / ops screens)

Every setting the user configures gets a short explanation next to it, saying what it is. Shared spec with the
infra line (one component, agreed with the infra lead):

- **Form (owner decision):** an (i) button next to every setting's label, showing the explanation in a popover; no
  inline hint line. Opens on click / tap and from the keyboard, closes on Esc and on an outside click;
  `aria-describedby`; RTL-aware placement; works at 390 px. One product-wide component, the same as the infra line's.
- he + en, 1–2 sentences: what it is, the default, the effect / when to change it, plus the unit and range where
  relevant. Never a secret value.
- A coverage test that fails CI when a field has no help key, or no he/en text.

Scope for this line: devices and sensors, SNMP/SSH credentials, alerting / notifications / grouping, ports / ARP
refresh, maps, maintenance windows, backups, system settings (including Settings → Operations and the account
preferences). Priority goes to the settings whose names are not self-explanatory.

Infra screens: docs/dev/infra-pending-owner.md §65.

## § 3 Device template: Lenovo switches running CNOS (ThinkSystem NE series) (owner request)

The owner's device reports sysDescr "Lenovo ThinkSystem NE2552E Flex Switch" (a Flex System chassis I/O module) and
today can only bind "Generic SNMP device". Wanted, in the usual vendor-neutral template structure:

- Classification by sysObjectID (the owner sends it; the coordinator forwards it) or, failing that, by a probe as
  `checkpoint_gaia` does.
- Version and model in the device identity.
- CPU, memory, temperature, fans / power supplies where the switch exposes them. As a chassis I/O module its fans
  and power supplies may live on the chassis management module (CMM) instead: the template says so rather than
  inventing data.
- Interfaces from the standard MIBs. Ports / LLDP are expected to work through BRIDGE-MIB / LLDP-MIB; evidence
  of the contrary comes from the coordinator.
- Every OID verified against Lenovo's published MIBs (CNOS / NE series); none guessed. A template test with a
  recorded walk of the device if the owner can provide one (no community string in the file).

## § 4 Flaky test: `test_2b_fixes.py::test_m4_cascade_coalesced_and_indexed` (network line)

- **Seen:** release-infra 1d1d0c9d, job 147495836178, backend shard 2/4 (postgres): `assert len(loads) == 1  # one
  load for the burst` got 2 (1761 other tests in the shard passed; the TimescaleDB shard passed).
- **Probable cause (from the test, not reproduced):** the test sets `dependencies.CASCADE_DEBOUNCE_S = 0.2` and then
  awaits three `persist()` calls one after another, each a DB write. On a slow runner the three writes can take more
  than 0.2 s, so the "burst" falls into two debounce windows and the cascade loads the inventory twice. The product
  behaviour (one load per debounce window) is correct; the test assumes three sequential DB writes fit in 0.2 s.
- **Fix (test only):** make it deterministic instead of widening the window blindly. Hold the cascade's debounce
  timer until the three persists are done (e.g. a gate on the debounce sleep, or persist the three within one
  awaited `asyncio.gather` and flush explicitly), then assert one load. Keep the second half (`lonely` → no load)
  unchanged.
