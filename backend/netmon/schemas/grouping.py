"""[grouping] Schemas of the per-device alert grouping (release 1.8.0, api.md "[grouping]")."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

GroupingOverrideMode = Literal["inherit", "on", "off"]


class GroupingSettingsMixin(BaseModel):
    """`PUT /api/settings` keys of the per-device alert grouping (data-model "[grouping]
    Settings keys"). null = unchanged."""

    alert_grouping_enabled: bool | None = None
    alert_grouping_min_sensors: int | None = Field(default=None, ge=2, le=50)
    alert_grouping_window_s: int | None = Field(default=None, ge=0, le=300)
    alert_grouping_join_max_age_h: int | None = Field(default=None, ge=0, le=720)
    alert_grouping_mode: Literal["wait", "immediate"] | None = None
    alert_hold_events_enabled: bool | None = None


class AlertGroupingIn(BaseModel):
    """`alert_grouping` of a group / device (create, PATCH). An omitted key keeps the stored
    value; `grouping`: `inherit` | `on` | `off` (null is invalid); the values: null = inherit."""

    model_config = ConfigDict(extra="forbid")
    grouping: GroupingOverrideMode | None = None
    min_sensors: int | None = Field(default=None, ge=2, le=50)
    window_s: int | None = Field(default=None, ge=0, le=300)
    join_max_age_h: int | None = Field(default=None, ge=0, le=720)

    @field_validator("grouping")
    @classmethod
    def _mode_not_null(cls, v: str | None) -> str | None:
        # runs only for a given value: an explicit null is invalid (loc ... "grouping")
        if v is None:
            raise ValueError("grouping must be one of 'inherit', 'on', 'off'")
        return v

    def changes(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.model_fields_set}


class IncidentAckIn(BaseModel):
    """POST /api/device-incidents/{id}/acknowledge"""

    model_config = ConfigDict(extra="forbid")
    comment: str = Field(default="", max_length=1000)
