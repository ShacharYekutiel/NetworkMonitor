"""[ops] Settings keys of My operations, large actions and exports (data-model.md § [ops]
Settings keys: ranges and reasons). Re-exported by `netmon.schemas.operations`; kept outside the
`netmon.schemas` package so `netmon.services.settings` can import them without importing that
package (whose [dash-D1] `infra_settings` imports `netmon.services.settings`)."""

from __future__ import annotations

# key -> (default, minimum, maximum). The old hard-coded values are the defaults, so an upgrade
# changes nothing (`discovery_keep_scans`: owner decision, 200 — "Open result" links of the
# operations panel stay valid for about 30 days of typical scanning).
SETTINGS_RANGES: dict[str, tuple[int, int, int]] = {
    "operations_retention_days": (30, 1, 3650),
    "operations_flush_interval_s": (2, 1, 60),
    "operations_frame_interval_ms": (500, 100, 10_000),
    "operations_failure_details_max": (1000, 0, 1_000_000),
    "operations_result_details_max": (10_000, 0, 1_000_000),
    "operations_sensor_batch_size": (1000, 10, 10_000),
    # owner decision R5 (option A): queued + running user-started operations per user; 0 = off
    "operations_active_max_per_user": (20, 0, 100_000),
    "sensor_bulk_sync_max": (1000, 1, 100_000),
    "tree_move_sync_max_devices": (5000, 1, 1_000_000),
    "tree_move_sync_max_groups": (1000, 1, 1_000_000),
    "discovery_import_sync_max_items": (256, 1, 100_000),
    "discovery_keep_scans": (200, 1, 100_000),
    "existing_problems_notify_max": (10_000, 0, 1_000_000),
    "audit_export_direct_max_rows": (100_000, 1000, 10_000_000),
    # [1.9.0] the direct ZIP is built in memory before the first byte (api/configbackup.py
    # export_zip). Measured with the real server (75 KB Cisco-like configs, ~7:1 DEFLATE):
    # 2 000 devices +0.2 GB peak RSS / 2.4 s to first byte, 10 000 +0.9-1.0 GB / 11-12 s,
    # 50 000 +4.5 GB / 58 s. The max is the largest measured size under ~1.5 GB and ~60 s
    # (proxy header wait); above it the `export.config_zip` background kind streams to disk.
    # Memory grows with config size: 10 000 x 300 KB took +3.3 GB / 46 s, 2 000 x 300 KB
    # +0.7 GB / 9 s, so the default stays 2 000.
    "config_export_direct_max_devices": (2000, 1, 10_000),
    "assistant_export_direct_max_rows": (5000, 100, 100_000),
    "exports_assistant_max_rows": (100_000, 1000, 10_000_000),
    "exports_assistant_timeout_s": (300, 10, 3600),
    "exports_retention_hours": (72, 1, 8760),
    "exports_max_total_mb": (5120, 10, 10_000_000),
    "exports_min_free_mb": (1024, 0, 10_000_000),
    "exports_concurrency": (2, 1, 16),
}
SETTINGS_DEFAULTS: dict[str, int] = {k: v[0] for k, v in SETTINGS_RANGES.items()}
OPERATIONS_KEYS: tuple[str, ...] = tuple(SETTINGS_RANGES)
