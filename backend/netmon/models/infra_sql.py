"""[infra-S5] SQL Server: the source row of an `mssql_instance` binding (data-model § [infra-S5];
migration `0039_infra_sql`). The `db` relation source is in `infra_vmware.RELATION_SOURCES`."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import CHAR, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from netmon.models.base import Base

PRIVILEGE_STATES = ("not_checked", "read_only", "excess", "unknown")
TOPOLOGIES = ("standalone", "fci", "ag_replica", "fci_ag")
ENCRYPTIONS = ("mandatory", "strict")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class InfraSqlSource(Base):
    """One per `mssql_instance` binding (created in the bind transaction, deleted with the
    binding): the instance facts, the privilege state (S1 decision 4 applied to SQL logins) and
    the AG offers (owner item 22)."""

    __tablename__ = "infra_sql_sources"
    __table_args__ = (
        CheckConstraint(_in("topology", TOPOLOGIES), name="infra_sql_sources_topology_check"),
        CheckConstraint(_in("encryption", ENCRYPTIONS), name="infra_sql_sources_encryption_check"),
        CheckConstraint(
            _in("privilege_state", PRIVILEGE_STATES),
            name="infra_sql_sources_privilege_state_check",
        ),
    )

    binding_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE"), primary_key=True
    )
    product_version: Mapped[str | None] = mapped_column(String(64))
    product_level: Mapped[str | None] = mapped_column(String(32))
    edition: Mapped[str | None] = mapped_column(String(128))
    # 2 Standard, 3 Enterprise / Developer, 4 Express, 5 / 8 Azure
    engine_edition: Mapped[int | None] = mapped_column(SmallInteger)
    host_os: Mapped[str | None] = mapped_column(String(16))
    instance_name: Mapped[str | None] = mapped_column(String(128))
    # the FCI `cluster_role` match
    machine_name: Mapped[str | None] = mapped_column(String(256))
    topology: Mapped[str | None] = mapped_column(Text)
    # what was negotiated
    encryption: Mapped[str | None] = mapped_column(Text)
    privilege_state: Mapped[str] = mapped_column(
        Text, nullable=False, default="not_checked", server_default=text("'not_checked'")
    )
    privileges_excess: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    privilege_notes: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    privileges_digest: Mapped[str | None] = mapped_column(CHAR(64))
    privileges_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    privilege_method: Mapped[str | None] = mapped_column(Text)
    risk_accepted_digest: Mapped[str | None] = mapped_column(CHAR(64))
    risk_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    risk_accepted_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
    # AGs found on this replica and not yet a device: [{"ag": name, "listener": dns | null}]
    ag_offers: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
