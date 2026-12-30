"""[1.10] Request models of the AWS inventory (api.md § [4] "Cloud inventory"). Syntax is checked
by `netmon.cloud.accounts.validate` / `access_errors` (each error with its `loc`); the models
bound types and sizes only."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from netmon.schemas.aws import AwsAccessIn


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AwsAccountIn(_Strict):
    account_id: str = Field(max_length=12)
    name: str = Field(max_length=128)
    connection_id: int | None = None
    access: AwsAccessIn = Field(default_factory=AwsAccessIn)
    regions: list[str] = Field(default_factory=list)
    all_regions: bool = False
    enabled: bool = True
    device_id: int | None = None


class AwsAccountPatch(_Strict):
    account_id: str | None = Field(default=None, max_length=12)
    name: str | None = Field(default=None, max_length=128)
    connection_id: int | None = None
    access: AwsAccessIn | None = None
    regions: list[str] | None = None
    all_regions: bool | None = None
    enabled: bool | None = None
    device_id: int | None = None

    def changes(self) -> dict:
        out: dict = {}
        for k in self.model_fields_set:
            v = getattr(self, k)
            if k == "access":
                out[k] = v.model_dump() if v is not None else None
            elif k in ("account_id", "name", "regions", "all_regions", "enabled") and v is None:
                continue  # not nullable: an explicit null is ignored, never stored
            else:
                out[k] = v
        return out


ACCOUNT_ID = r"^[0-9]{12}$"


class CloudRefreshIn(_Strict):
    account_id: str | None = Field(default=None, pattern=ACCOUNT_ID)


class CloudLookupIn(_Strict):
    """`POST /api/cloud/lookup` (docs/dev/aws-inventory-1.10.md "Lookup"): addresses and ids
    resolved in one batch. No fixed ceiling: the request body limit bounds it."""

    ips: list[str] = Field(default_factory=list)
    ids: list[str] = Field(default_factory=list)
    vpc_id: str | None = Field(default=None, max_length=32)
    account_id: str | None = Field(default=None, pattern=ACCOUNT_ID)


class CloudTestIn(_Strict):
    """`POST /api/cloud/test`: a saved account (`account_id`, the row id) with optional unsaved
    changes (`account`), or an unsaved account alone."""

    account_id: int | None = None
    account: AwsAccountPatch | None = None


class CloudDeviceApproveIn(_Strict):
    """[1.11 stage I] `POST /api/cloud/devices/{id}/approve`: the candidate device to join."""

    device_id: int = Field(ge=1)
