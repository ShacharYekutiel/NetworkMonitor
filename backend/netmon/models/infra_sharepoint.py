"""[infra-S7] SharePoint Server: the farm row of a `sharepoint_farm` binding (data-model
§ [infra-S7]; migration `0041_infra_sharepoint`). Farm members are `member_of` relations of
source `winrm` (no relation-source change)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ForeignKey, Index, Integer, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from netmon.models.base import Base


class InfraSharepointFarm(Base):
    """One per `sharepoint_farm` binding (created in the bind transaction, deleted with the
    binding): the farm GUID, the seed device, the members' bookkeeping and the builds seen."""

    __tablename__ = "infra_sharepoint_farms"
    __table_args__ = (
        Index(
            "ux_infra_sharepoint_farms_farm_id",
            "farm_id",
            unique=True,
            postgresql_where=text("farm_id IS NOT NULL"),
        ),
    )

    binding_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE"), primary_key=True
    )
    # the seed's `…\Secure\ConfigDb` `Id` at bind; another GUID later -> notice, no silent switch
    farm_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # display only
    seed_device_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("devices.id", ondelete="SET NULL")
    )
    # device ids this farm's confirm created (an unbind's delete / pause touches only these)
    created_members: Mapped[list[int]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    # [{"server": name, "device_id": int | null, "change": "new" | "removed", "at"}]
    member_notices: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    # [{"build": "16.0.20326.20278", "servers": n}]
    builds_seen: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
