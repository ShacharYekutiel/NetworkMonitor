"""[infra-F0] Request bodies of the binding endpoints (api.md § [infra-F0] Endpoints).

`params` is taken as a JSON object and validated against the template's `params` by
`netmon.infra.bindings.resolve.validate_params` (errors at `loc: ["body", "params", "<key>"]`)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from netmon.schemas.dashboards import OwnerIn
from netmon.schemas.infra_clusters import ClusterBindIn

InfraKind = Literal["server", "hypervisor", "vm", "storage", "bmc", "service"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VsphereHostsIn(_In):
    """[infra-S1] S1-14 the bind body's host choice (api.md: as `hosts/confirm`)."""

    group_id: int
    auto_add: bool = True
    overrides: dict[str, Literal["link", "create", "skip"]] | None = None


class VsphereBindIn(_In):
    """[infra-S1] S1-14 `vsphere` of the bind body (vmware_vcenter / standalone ESXi)."""

    conditions: dict[str, bool] | None = None
    hosts: VsphereHostsIn | None = None
    accept_risk_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class StorageBindIn(_In):
    """[infra-S2] S2-09 `storage` of the bind body (netapp_ontap): omitted, `null` or `{}` mean
    "no acceptance"; the digest only after the dialog's explicit accept step."""

    accept_risk_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class WinrmBindIn(_In):
    """[infra-S3] S3-09 `winrm` of the bind body (templates of source winrm): omitted, `null` or
    `{}` mean "no acceptance"; the digest only after the dialog's explicit accept step."""

    accept_risk_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class SharePointBindIn(_In):
    """[infra-S7] S7-07 `sharepoint` of the bind body (sharepoint_farm): the seed server, typed
    DNS names (checked by `infra.sharepoint.farm.check_names`), and whether a dry run may send
    the web-application requests once."""

    seed_device_id: int | None = None
    add_by_name: list[str] | None = Field(default=None, max_length=50)
    probe: bool = False


class CompanionIn(_In):
    """[infra-S3] S3-12 a companion template bound beside the main one (api.md, IT.8.5a)."""

    template_id: str = Field(min_length=1, max_length=32)
    params: dict[str, Any] | None = None


class BindingCreate(_In):
    template_id: str = Field(min_length=1, max_length=32)
    params: dict[str, Any] | None = None
    dry_run: bool = False
    # the answer to BindingPreview.infra_kind_change; omitted = the device's kind unchanged
    infra_kind: InfraKind | None = None
    vsphere: VsphereBindIn | None = None  # [infra-S1] S1-14
    storage: StorageBindIn | None = None  # [infra-S2] S2-09
    winrm: WinrmBindIn | None = None  # [infra-S3] S3-09
    companions: list[CompanionIn] | None = Field(default=None, max_length=4)  # [infra-S3] S3-12
    cluster: ClusterBindIn | None = None  # [infra-S4] S4-07 (windows_failover_cluster)
    sql: WinrmBindIn | None = None  # [infra-S5] S5-08 (mssql_instance): same shape
    sharepoint: SharePointBindIn | None = None  # [infra-S7] S7-07 (sharepoint_farm)


class BindingPatch(_In):
    params: dict[str, Any] | None = None
    state: Literal["active", "paused"] | None = None
    dry_run: bool = False
    # [infra-S3] S3-12 what happens to the sensors of removed list items (IT.8.5a)
    removed_items: Literal["keep", "pause", "delete"] | None = None


class UpgradeApply(_In):
    to_version: int = Field(ge=1)
    digest: str = Field(min_length=64, max_length=64)
    take_new_defaults: bool = False
    params: dict[str, Any] | None = None  # IT-X8: values for params_added / params_changed


class UpgradeSkip(_In):
    version: int = Field(ge=1)


class TemplateDashboardCopy(_In):
    """`POST /api/device-templates/{id}/dashboards/{dash}/copy` (as `POST /api/dashboards`;
    `shared_all` only by admins afterwards)."""

    name: str | None = None
    owner: OwnerIn = Field(default_factory=lambda: OwnerIn(kind="personal"))
    team_can_edit: bool = False


class BindingListDevice(BaseModel):
    id: int
    name: str
    host: str


class BindingListItem(BaseModel):
    """[infra-F0] IT-X20: one item of `GET /api/bindings` (api.md `BindingListItem`)."""

    id: int
    device: BindingListDevice
    template_id: str
    template_name: dict[str, str]
    template_version: int
    instance_key: str
    state: Literal["active", "paused"]
    feature_on: bool
    version_status: str | None
    support: dict[str, Any] | None = None  # [infra-S1] S1-17 (api.md `Binding.support`)
    label: str
