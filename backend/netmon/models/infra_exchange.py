"""[infra-S6] Exchange Server: the organisation row of an `exchange_org` binding (data-model
§ [infra-S6]; migration `0040_infra_exchange`). The `ldap` relation source is in
`infra_vmware.RELATION_SOURCES`."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import CHAR, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from netmon.models.base import Base

PRIVILEGE_STATES = ("not_checked", "read_only", "excess", "unknown")
# `privilege_method` values (code, no CHECK; as the other source tables)
PRIVILEGE_METHODS = ("exchange_rbac", "none")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class InfraExchangeOrg(Base):
    """One per `exchange_org` binding (created in the bind transaction, deleted with the binding):
    the organisation, its members' bookkeeping, the option-B opt-in and the cmdlet account's
    privilege state (S1 decision 4 mirrored, `privilege_method = "exchange_rbac"`)."""

    __tablename__ = "infra_exchange_orgs"
    __table_args__ = (
        CheckConstraint(
            _in("privilege_state", PRIVILEGE_STATES),
            name="infra_exchange_orgs_privilege_state_check",
        ),
        Index("ux_infra_exchange_orgs_org_guid", "org_guid", unique=True),
    )

    binding_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE"), primary_key=True
    )
    org_name: Mapped[str | None] = mapped_column(String(256))
    # `objectGUID` of the organisation container; another GUID later -> error, no silent switch
    org_guid: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # [{"version": "15.2.2562.17", "servers": n}]
    versions_seen: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    # member device ids in PSRP serving order
    server_order: Mapped[list[int]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    # device ids this organisation's confirm created
    created_members: Mapped[list[int]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    # [{"server": name, "change": "new" | "removed", "at"}], one per change
    member_notices: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    # {device_id: {"reason", "at"}} for display only (the retry clock is in memory)
    server_failures: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'")
    )
    cmdlets_opt_in: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    cmdlets_opt_in_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
    cmdlets_opt_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    privilege_state: Mapped[str] = mapped_column(
        Text, nullable=False, default="not_checked", server_default=text("'not_checked'")
    )
    # cmdlet names only
    privileges_excess: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    # may hold "missing: <cmdlet>"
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
