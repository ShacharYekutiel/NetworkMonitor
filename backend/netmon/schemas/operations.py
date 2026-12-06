"""[ops] Request models of `/api/operations` and the settings keys of this release
(`OperationsSettingsMixin`, data-model.md § [ops] Settings keys: ranges and reasons)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# [1.9.0 integration] the ranges live in netmon.services.settings_ops (no package import cycle:
# services.settings needs them, and netmon.schemas imports [dash-D1] infra_settings, which imports
# services.settings)
from netmon.services.settings_ops import (
    OPERATIONS_KEYS,
    SETTINGS_DEFAULTS,
    SETTINGS_RANGES,
)

__all__ = ["OPERATIONS_KEYS", "SETTINGS_DEFAULTS", "SETTINGS_RANGES"]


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
