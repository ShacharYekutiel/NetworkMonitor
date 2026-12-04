"""[infra-S3] S3-08 request bodies of `/api/infra/servers/...` (api.md § [infra-S3] Endpoints)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

DIGEST = r"^[0-9a-f]{64}$"


class ServerAcceptIn(BaseModel):
    """`POST /api/infra/servers/{device_id}/privileges/accept`: the digest shown and the
    explicit confirmation literal (missing / other → 422)."""

    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern=DIGEST)
    confirm: Literal["accept_risk"]


class BulkItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: int = Field(ge=1, strict=True)
    digest: str = Field(pattern=DIGEST)


class ServerAcceptBulkIn(BaseModel):
    """`POST /api/infra/servers/privileges/accept-bulk`: 1-500 items, each exactly a single
    acceptance; nothing beyond the list."""

    model_config = ConfigDict(extra="forbid")
    items: list[BulkItem] = Field(min_length=1, max_length=500)
    confirm: Literal["accept_risk"]
