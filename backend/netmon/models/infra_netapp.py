"""[infra-S2] NetApp ONTAP: storage sources and stored query cursors (data-model § [infra-S2];
migration `0036_infra_netapp`)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import CHAR, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from netmon.models.base import Base

PRIVILEGE_STATES = ("not_checked", "read_only", "excess", "unknown")
ACCOUNT_SCOPES = ("cluster", "svm")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class InfraStorageSource(Base):
    """One per `netapp_ontap` binding: the cluster facts and the privilege state (S1 decision 4
    applied to storage)."""

    __tablename__ = "infra_storage_sources"
    __table_args__ = (
        CheckConstraint(
            _in("account_scope", ACCOUNT_SCOPES),
            name="infra_storage_sources_account_scope_check",
        ),
        CheckConstraint(
            _in("privilege_state", PRIVILEGE_STATES),
            name="infra_storage_sources_privilege_state_check",
        ),
    )

    binding_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE"), primary_key=True
    )
    vendor: Mapped[str] = mapped_column(Text, nullable=False)
    cluster_uuid: Mapped[str | None] = mapped_column(String(64))
    cluster_name: Mapped[str | None] = mapped_column(String(256))
    account_scope: Mapped[str | None] = mapped_column(Text)
    account_svm: Mapped[str | None] = mapped_column(String(256))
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


class InfraQueryCursor(Base):
    """The F0 `cursor` of a query, stored (advanced only by an `ok`, not truncated result)."""

    __tablename__ = "infra_query_cursors"

    binding_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE"), primary_key=True
    )
    # [infra-S4] 0038: 64 (per-node cursors `<query id>@<device id>`)
    query_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    cursor: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
