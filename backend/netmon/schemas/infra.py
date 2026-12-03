"""[infra-F0] Request bodies of the binding endpoints (api.md § [infra-F0] Endpoints).

`params` is taken as a JSON object and validated against the template's `params` by
`netmon.infra.bindings.resolve.validate_params` (errors at `loc: ["body", "params", "<key>"]`)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from netmon.schemas.dashboards import OwnerIn

InfraKind = Literal["server", "hypervisor", "vm", "storage", "bmc", "service"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BindingCreate(_In):
    template_id: str = Field(min_length=1, max_length=32)
    params: dict[str, Any] | None = None
    dry_run: bool = False
    # the answer to BindingPreview.infra_kind_change; omitted = the device's kind unchanged
    infra_kind: InfraKind | None = None


class BindingPatch(_In):
    params: dict[str, Any] | None = None
    state: Literal["active", "paused"] | None = None
    dry_run: bool = False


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
