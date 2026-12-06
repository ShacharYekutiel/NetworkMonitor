"""[ops] Request models of `/api/operations` and the settings keys of this release
(`OperationsSettingsMixin`, data-model.md § [ops] Settings keys: ranges and reasons)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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


def _field(key: str) -> Any:
    _, lo, hi = SETTINGS_RANGES[key]
    return Field(default=None, ge=lo, le=hi)


class OperationsSettingsMixin(BaseModel):
    operations_retention_days: int | None = _field("operations_retention_days")
    operations_flush_interval_s: int | None = _field("operations_flush_interval_s")
    operations_frame_interval_ms: int | None = _field("operations_frame_interval_ms")
    operations_failure_details_max: int | None = _field("operations_failure_details_max")
    operations_result_details_max: int | None = _field("operations_result_details_max")
    operations_sensor_batch_size: int | None = _field("operations_sensor_batch_size")
    operations_active_max_per_user: int | None = _field("operations_active_max_per_user")
    sensor_bulk_sync_max: int | None = _field("sensor_bulk_sync_max")
    tree_move_sync_max_devices: int | None = _field("tree_move_sync_max_devices")
    tree_move_sync_max_groups: int | None = _field("tree_move_sync_max_groups")
    discovery_import_sync_max_items: int | None = _field("discovery_import_sync_max_items")
    discovery_keep_scans: int | None = _field("discovery_keep_scans")
    existing_problems_notify_max: int | None = _field("existing_problems_notify_max")
    audit_export_direct_max_rows: int | None = _field("audit_export_direct_max_rows")
    config_export_direct_max_devices: int | None = _field("config_export_direct_max_devices")
    assistant_export_direct_max_rows: int | None = _field("assistant_export_direct_max_rows")
    exports_assistant_max_rows: int | None = _field("exports_assistant_max_rows")
    exports_assistant_timeout_s: int | None = _field("exports_assistant_timeout_s")
    exports_retention_hours: int | None = _field("exports_retention_hours")
    exports_max_total_mb: int | None = _field("exports_max_total_mb")
    exports_min_free_mb: int | None = _field("exports_min_free_mb")
    exports_concurrency: int | None = _field("exports_concurrency")


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OperationStart(_In):
    kind: str = Field(max_length=64)
    request_id: uuid.UUID
    params: dict[str, Any] = Field(default_factory=dict)


class EstimateIn(_In):
    kind: str = Field(max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)


class IdsOrBefore(_In):
    """`{"ids": [...]}` (1-1000) or `{"finished_before": ISO}`, exactly one."""

    ids: list[int] | None = Field(default=None, min_length=1, max_length=1000)
    finished_before: datetime | None = None

    @field_validator("finished_before")
    @classmethod
    def _aware(cls, v: datetime | None) -> datetime | None:
        if v is not None and v.tzinfo is None:
            raise ValueError("must include a time zone (e.g. Z)")
        return v

    @model_validator(mode="after")
    def _one(self) -> IdsOrBefore:
        if (self.ids is None) == (self.finished_before is None):
            raise ValueError("send either 'ids' or 'finished_before'")
        return self
