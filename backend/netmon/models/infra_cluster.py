"""[infra-S4] Windows Server Failover Clustering: the cluster source of a
`windows_failover_cluster` binding (data-model § [infra-S4]; migration `0038_infra_cluster`).
The `winrm` relation source and the wider cursor id are in `infra_vmware` / `infra_netapp`."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from netmon.models.base import Base


class InfraClusterSource(Base):
    """One per `windows_failover_cluster` binding (created in the bind transaction, deleted
    with the binding)."""

    __tablename__ = "infra_cluster_sources"

    binding_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE"), primary_key=True
    )
    cluster_name: Mapped[str | None] = mapped_column(String(256))
    cluster_fqdn: Mapped[str | None] = mapped_column(String(256))
    functional_level: Mapped[int | None] = mapped_column(Integer)
    quorum_type: Mapped[str | None] = mapped_column(String(64))
    # device ids in the preferred collection order
    node_order: Mapped[list[int]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'")
    )
    # the node that served the last collection
    collection_device_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("devices.id", ondelete="SET NULL")
    )
    # {"<device id>": {"at": iso, "step": str, "class": str}} (sanitised, no secret)
    node_failures: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'")
    )
    nodes_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pending_nodes: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    last_update_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # [S4-06] node devices this cluster created (an unbind deletes / pauses only these)
    created_nodes: Mapped[list[int]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'")
    )
    # [S4-06] {"<node name>": "added" | "evicted"}: what was announced (once per change)
    node_notices: Mapped[dict[str, str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'")
    )
