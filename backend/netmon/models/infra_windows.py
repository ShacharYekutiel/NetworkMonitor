"""[infra-S3] Windows servers: WinRM host facts / privilege state and the structured fields of
vendor events (data-model § [infra-S3]; migration `0034_infra_windows`)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import CHAR, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from netmon.models.base import Base

PRIVILEGE_STATES = ("not_checked", "read_only", "excess", "unknown")
PRODUCT_TYPES = (1, 2, 3)
ACCOUNT_KINDS = ("domain", "local", "service")
LEVELS = ("info", "warning", "critical")


def _in(column: str, values: tuple[Any, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class InfraWinrmHost(Base):
    """One per device with a `winrm` binding (keyed by device: one account and session)."""

    __tablename__ = "infra_winrm_hosts"
    __table_args__ = (
        CheckConstraint(
            _in("product_type", PRODUCT_TYPES), name="infra_winrm_hosts_product_type_check"
        ),
        CheckConstraint(
            _in("account_kind", ACCOUNT_KINDS), name="infra_winrm_hosts_account_kind_check"
        ),
        CheckConstraint(
            _in("privilege_state", PRIVILEGE_STATES), name="infra_winrm_hosts_privilege_state_check"
        ),
    )

    device_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True
    )
    os_caption: Mapped[str | None] = mapped_column(String(256))
    os_version: Mapped[str | None] = mapped_column(String(64))
    product_type: Mapped[int | None] = mapped_column(SmallInteger)
    account_kind: Mapped[str | None] = mapped_column(Text)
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


class InfraVendorEventFields(Base):
    """The structured fields of one `infra_vendor_event` (cascaded with the event)."""

    __tablename__ = "infra_vendor_event_fields"
    __table_args__ = (
        CheckConstraint(_in("level", LEVELS), name="infra_vendor_event_fields_level_check"),
        Index(
            "ix_ivef_device_channel_time",
            "device_id",
            func.lower(text("channel")),
            text("time DESC"),
            text("event_id DESC"),
        ),
        Index(
            "ix_ivef_device_source_time",
            "device_id",
            func.lower(text("source")),
            text("time DESC"),
            text("event_id DESC"),
        ),
    )

    event_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("events.id", ondelete="CASCADE"), primary_key=True
    )
    device_id: Mapped[int] = mapped_column(Integer, nullable=False)
    time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    channel: Mapped[str | None] = mapped_column(String(128))
    source: Mapped[str | None] = mapped_column(String(256))
    name: Mapped[str | None] = mapped_column(String(128))
    subject: Mapped[str | None] = mapped_column(String(256))
    level: Mapped[str] = mapped_column(Text, nullable=False)
