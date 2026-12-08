"""[infra-S2] S2-07 request bodies of `/api/infra/storage/...` (api.md § [infra-S2] Endpoints)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StorageAcceptIn(BaseModel):
    """`POST /api/infra/storage/{binding_id}/privileges/accept`: the digest shown and the
    explicit confirmation literal (missing / other → 422)."""

    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: Literal["accept_risk"]
