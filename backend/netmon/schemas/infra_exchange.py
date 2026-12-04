"""[infra-S6] request bodies of `/api/infra/exchange/...` (api.md § [infra-S6] Endpoints)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ExchangeMemberItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server: str = Field(min_length=1, max_length=256)
    action: Literal["link", "create", "skip"]
    device_id: int | None = Field(default=None, ge=1)
    group_id: int | None = Field(default=None, ge=1)
    bind: list[Literal["exchange_server", "exchange_endpoints"]] = Field(
        default_factory=list, max_length=2
    )


class ExchangeMembersIn(BaseModel):
    """`POST /api/infra/exchange/{binding_id}/members` (≤ 100 items)."""

    model_config = ConfigDict(extra="forbid")
    items: list[ExchangeMemberItem] = Field(min_length=1, max_length=100)


class ExchangeServerOrderIn(BaseModel):
    """`PUT /api/infra/exchange/{binding_id}/server-order` (members only)."""

    model_config = ConfigDict(extra="forbid")
    device_ids: list[int] = Field(max_length=100)


class ExchangeCmdletsIn(BaseModel):
    """`PUT /api/infra/exchange/{binding_id}/cmdlets`: `{"enabled": true, "confirm":
    "enable_cmdlets"}` | `{"enabled": false}` (the confirm is checked by the route:
    `422 confirm_required`)."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(strict=True)
    confirm: str | None = Field(default=None, max_length=32)


class ExchangeAcceptIn(BaseModel):
    """`POST /api/infra/exchange/{binding_id}/privileges/accept` (as S2)."""

    model_config = ConfigDict(extra="forbid")
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: Literal["accept_risk"]
