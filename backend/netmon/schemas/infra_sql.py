"""[infra-S5] S5-08 / S5-09 request bodies of `/api/infra/sql/...` (api.md § [infra-S5])."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SqlAcceptIn(BaseModel):
    """`POST /api/infra/sql/{binding_id}/privileges/accept`: the digest shown and the explicit
    confirmation literal (missing / other → 422)."""

    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: Literal["accept_risk"]


class SqlAgDeviceIn(BaseModel):
    """`POST /api/infra/sql/{binding_id}/ag/{ag}/device` (owner item 22, admin confirm):
    the group of the new device and its host (default: the AG listener's DNS name)."""

    model_config = ConfigDict(extra="forbid")
    group_id: int = Field(ge=1)
    host: str | None = Field(default=None, min_length=1, max_length=255)
