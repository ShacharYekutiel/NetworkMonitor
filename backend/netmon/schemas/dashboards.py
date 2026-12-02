"""[dash-D1] Request bodies of /api/dashboards* (api.md § [dash-D1] Endpoints).

The definition document is taken as raw JSON (`Any`) and validated by
`netmon.dashboards.definition.validate`, which reports every problem with the contract's reason
codes; names are checked by `check_name` (trimmed, 1-128, no control characters).
"""

from __future__ import annotations

import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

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


class PageSort(_In):
    col: str = Field(max_length=64)
    dir: Literal["asc", "desc"]


class PageIn(_In):
    cursor: str | None = Field(default=None, max_length=1024)
    sort: PageSort | None = None
    q: str | None = Field(default=None, max_length=200)


class DashboardDataRequest(_In):
    """api.md `DashboardDataRequest` (`pages` keys are checked against the widget ids)."""

    revision: int | None = Field(default=None, ge=1)
    variables: dict[str, StrictInt] = Field(default_factory=dict)
    widgets: list[str] | None = Field(default=None, max_length=500)
    pages: dict[str, PageIn] = Field(default_factory=dict)


class DashboardPreviewRequest(_In):
    """`POST /api/dashboards/data-preview`: an unsaved definition (validated like PUT)."""

    definition: Any
    variables: dict[str, StrictInt] = Field(default_factory=dict)
    widgets: list[str] | None = Field(default=None, max_length=500)
    pages: dict[str, PageIn] = Field(default_factory=dict)


class DashboardImport(_In):
    """`POST /api/dashboards/import`: a dry run (preview) or the apply with the preview's
    digest and the user's mapping (ref -> id, or null = leave unresolved)."""

    file_name: str = Field(min_length=1, max_length=255)
    file: Any
    owner: OwnerIn = Field(default_factory=lambda: OwnerIn(kind="personal"))
    name: str | None = None
    dry_run: bool = True
    digest: str | None = Field(default=None, max_length=128)
    mapping: dict[str, StrictInt | None] = Field(default_factory=dict)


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
