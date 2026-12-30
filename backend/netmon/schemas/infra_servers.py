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


# ---------------------------------------------------------------- [infra-S3] S3-10 AD import
class AdFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server_os_only: bool = Field(default=True, strict=True)
    skip_disabled: bool = Field(default=True, strict=True)
    stale_days: int | None = Field(default=90, ge=1, le=3650, strict=True)
    name_regex: str | None = Field(default=None, max_length=256)


class AdConnectionIn(BaseModel):
    """`AdImportRequest` without `filter` (api.md): the source and its connection fields."""

    model_config = ConfigDict(extra="forbid")
    # [1.11 stage G] `ldap_profile`: an LDAP connection of the one list (`credential:
    # {profile_id}`); `winrm_credential` (a typed DC + a WinRM login) is deprecated, still served
    source: Literal["winrm_credential", "login_settings", "ldap_profile"] = "winrm_credential"
    dc_host: str | None = Field(default=None, min_length=1, max_length=253)
    port: int | None = Field(default=None, ge=1, le=65535, strict=True)
    tls: Literal["ldaps", "starttls"] | None = None
    credential: dict[str, int] | None = None
    password: str | None = Field(default=None, min_length=1, max_length=1024)
    base_dn: str | None = Field(default=None, max_length=1024)
    verify_tls: bool | None = Field(default=None, strict=True)
    ca_pem: str | None = Field(default=None, max_length=65_536)
    pinned_sha256: str | None = Field(default=None, max_length=128)


class AdOuTreeIn(AdConnectionIn):
    parent_dn: str | None = Field(default=None, max_length=1024)


class AdPreviewIn(AdConnectionIn):
    filter: AdFilter


class AdImportIn(AdPreviewIn):
    group_id: int = Field(ge=1, strict=True)
    templates: list[str] = Field(default_factory=list, max_length=10)
    overrides: dict[str, Literal["create", "link", "skip"]] | None = None
