"""[dash-D1] Request bodies of /api/dashboards* (api.md § [dash-D1] Endpoints).

The definition document is taken as raw JSON (`Any`) and validated by
`netmon.dashboards.definition.validate`, which reports every problem with the contract's reason
codes; names are checked by `check_name` (trimmed, 1-128, no control characters).
"""

from __future__ import annotations

import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from netmon.api.errors import ApiError


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OwnerIn(_In):
    kind: Literal["personal", "team"]
    team_id: int | None = Field(default=None, ge=1)


class DashboardCreate(_In):
    name: str
    owner: OwnerIn = Field(default_factory=lambda: OwnerIn(kind="personal"))
    definition: Any = None  # None = an empty dashboard
    team_can_edit: bool = False


class DashboardPut(_In):
    name: str
    definition: Any


class DashboardPatch(_In):
    shared_all: bool | None = None
    team_can_edit: bool | None = None
    owner: OwnerIn | None = None


class DashboardDuplicate(_In):
    name: str | None = None
    owner: OwnerIn = Field(default_factory=lambda: OwnerIn(kind="personal"))


DashKind = Literal["all", "personal", "team", "shared", "builtin"]


def check_name(value: str, loc: tuple[str | int, ...] = ("body", "name")) -> str:
    """Dashboard names: trimmed, 1-128 characters, no control characters."""
    name = value.strip()
    if not 1 <= len(name) <= 128:
        raise _invalid(loc, "must be 1 to 128 characters")
    if any(unicodedata.category(ch) == "Cc" for ch in name):
        raise _invalid(loc, "must not contain control characters")
    return name


def _invalid(loc: tuple[str | int, ...], msg: str) -> ApiError:
    return ApiError(
        422, "validation_error", msg, [{"loc": list(loc), "msg": msg, "code": "invalid_value"}]
    )
