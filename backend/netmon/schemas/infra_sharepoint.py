"""[infra-S7] request bodies of `/api/infra/sharepoint/...` (api.md § [infra-S7] Endpoints)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SharePointMemberItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server: str = Field(min_length=1, max_length=256)
    action: Literal["link", "create", "skip"]
    device_id: int | None = Field(default=None, ge=1)
    group_id: int | None = Field(default=None, ge=1)
    bind: list[Literal["windows_server", "sharepoint_server"]] = Field(
        default_factory=list, max_length=2
    )


class SharePointMembersIn(BaseModel):
    """`POST /api/infra/sharepoint/{binding_id}/members` (≤ 100 items; typed names of the
    preview come back in `add_by_name`)."""

    model_config = ConfigDict(extra="forbid")
    items: list[SharePointMemberItem] = Field(min_length=1, max_length=100)
    add_by_name: list[str] | None = Field(default=None, max_length=50)
