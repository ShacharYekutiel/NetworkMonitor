# Backlog — 1.9.1

Fixes queued for the 1.9.1 patch release.

## Ports: `next_run_at` skewed against `last_run_at` in `GET /api/devices/{id}/ports`

- **Symptom.** `status.next_run_at - status.last_run_at` was not `port_inventory_min` when a port-inventory run
  of the device committed while the request was being served (E2E `31-ports-refresh:34`: 558 s instead of 600 s).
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
