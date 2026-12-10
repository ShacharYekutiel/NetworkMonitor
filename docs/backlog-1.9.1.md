# Backlog — 1.9.1

Fixes queued for the 1.9.1 patch release. 1.9.1 shipped without § 5 and § 6; both landed on `aws` for
1.10 (cherry-picks of fe34816f and 8cd5f3cc). § 2 (help next to settings) is 1.10 work on `aws` too.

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

- Classification by sysObjectID: the owner's NE2552E reports `1.3.6.1.4.1.19046.1.18.27` (read off the device). Match
  that exact OID; no wider 19046 prefix unless Lenovo's MIB documents it (CNOS and ENOS models share the enterprise
  number). Note: this device runs ENOS (the 1.10.0 config-backup driver is `lenovo_enos`), not CNOS.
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

## § 5 Completion toast over the operation's own open dialog (owner RC round 4.10; frontend)

- **Symptom.** With `operations.toast_own_screen` OFF (the default), device > Sensors > select all > "Set impact…" >
  Apply, dialog kept open: the dialog shows "succeeded 100%" and at the same moment the toast "Setting impact on
  18 sensors finished: 18 changed" appears. Same with a tree move ("Moving one item finished"). Both finish almost
  at once.
- **Cause (confirmed).** The toast decision (`OperationToasts`, the `operation.update` finish listener, 1.9.0
  `OperationToasts.tsx:93` `isOwnScreenDialog(op.id)`) only knew the dialog's operation once the progress body had
  registered it: `useOperationDialog.run` → `onSuccess` → `setOp(r.operation)` (`OperationDialog.tsx:56`) → a
  render → `DialogProgress` → `OperationProgress` → `useOwnScreen(id)` in a passive effect
  (`OperationProgress.tsx:425`). A finish frame arriving in that gap (several macrotasks) toasted. It could also
  arrive before the `POST /api/operations` response itself (the server finishes a small bulk action before its
  HTTP reply reaches the browser); the frame is still a live finish (`operationsCache.ts` `wasActive`: created
  after page load and finished just now), and frames carry no `request_id`, so the id cannot be matched before the
  response.
- **Fix.** Dialog starts are own-screen starts (`useStartOperation({ ownScreen: true })`, used by
  `useOperationDialog` and the existing-problems dialog). `beginOwnStart()` counts the start before the POST is
  sent; while one is in flight, finish decisions wait (`afterOwnStarts`, at most 10 s). When the response arrives
  the id is held as own screen (`holdOwnScreen`) before the start settles, so a held or later frame is decided as
  own; the hold ends when the progress body registers the id (`useOwnScreen` takes it over), the dialog closes
  (`releaseOwn`), the hook unmounts, or after 10 s. After the dialog closes, other operations (and this one after
  "Continue in background") toast as before. With `operations.toast_own_screen` ON the held finish toasts.
- **Tests.** `frontend/src/components/operations/Operations.test.tsx`, describe "[ops] 1.9.1 § 5: no toast over
  the own dialog when the finish beats it": "a finish frame before the POST response: no toast (preference off)",
  "… a toast with toast_own_screen on", "a finish frame after the response, before the dialog registered: no
  toast", "after the dialog closed, other operations toast as before". Before the fix three of them failed (a
  toast was shown / shown twice); the preference-ON case passed before and after.

## § 6 Export file expiry not shown (owner RC round 4.6; frontend)

- **Symptom.** `GET /api/operations/{id}` returns `file.expires_at` (and `file.state` ready / expired / removed;
  downloading an expired file answers 410 `export_expired`), but the panel card, the history list and detail and
  the finish toast showed only the file's name and size.
- **Cause.** `OperationResultActions` (`OperationProgress.tsx`) rendered the download and the expired / removed
  words but never `expires_at`; the history list's progress cell and the toast text ignored `file`.
- **Fix.** `OperationFileNote`: "Available until <date time> · in 23 hours" (`formatDateTime` + `formatRelative`,
  he + en) next to a ready file, used by `OperationResultActions` (panel card, dialog progress body, history
  detail) and the history list's progress cell; the finish toast of a ready export appends "Available until <date
  time>" (`fileUntilText`, `operations.finishWithFile`). Expired / removed: "File expired" / "File removed", no
  download, the reason in the title (`operations.fileExpiredHint` / `fileRemovedHint`). A ready file whose
  `expires_at` already passed shows as expired (`fileShownState`) before the frame that says so arrives.
- **Tests.** `frontend/src/components/operations/OperationFile.test.tsx` (ready / expired / removed / passed
  `expires_at` / toast text, each in en and he; `fileShownState`); `frontend/src/pages/OperationsPage.test.tsx`
  "1.9.1 § 6: … history list and detail" (list rows en + he, detail with and without download);
  `Operations.test.tsx` "1.9.1 § 6: a finished export's toast says until when it can be downloaded". i18n parity
  by the existing locale tests.

## § 7 E2E for cancel and restart in the UI (My operations) (owner RC round 4.7 / 4.8; frontend E2E)

Not written yet. The server side is covered (`test_ops_qa_restart`, the cancel tests); the UI path is not, and the
owner's round did not test it. In spec 116 or a new spec:

- **Cancel** on a running operation, from its dialog (progress body) and from the panel card: the confirm where the
  kind asks first, "Cancelling…", then the cancelled state with its counters.
- **Stopped by a server restart:** restart the server mid-operation; the operation shows the "Stopped by a server
  restart" label (panel, history detail) after the reconnect.
- **Run again** from the panel on such an operation: a new operation starts and runs to its end.
