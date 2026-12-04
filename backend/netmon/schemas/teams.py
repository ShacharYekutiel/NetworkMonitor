"""[teams-T] Request bodies of `/api/teams*` (api.md § [teams-T] Endpoints)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

TeamSource = Literal["local", "ldap", "oidc"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _name(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    if not 1 <= len(v) <= 128:
        raise ValueError("must be 1-128 characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in v):
        raise ValueError("control characters are not allowed")
    return v


class TeamCreate(_In):
    name: str
    description: str = Field(default="", max_length=1000)
    source: TeamSource
    directory_ref: str | None = Field(default=None, max_length=1024)

    _n = field_validator("name")(lambda cls, v: _name(v))


class TeamPatch(_In):
    name: str | None = None
    description: str | None = Field(default=None, max_length=1000)
    source: TeamSource | None = None  # accepted only with the current value
    directory_ref: str | None = Field(default=None, max_length=1024)

    _n = field_validator("name")(lambda cls, v: _name(v))


class TeamMembersPut(_In):
    user_ids: list[StrictInt] = Field(max_length=10_000)


class DirectoryTestIn(_In):
    username: str = Field(min_length=1, max_length=256)
