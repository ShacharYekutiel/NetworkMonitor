"""[1.11 stage A] Discovery rules, the objects they found, and the upgrade report
(docs/design-1.11.md §2; migration `0050_template_links`). The link itself is
`TemplateBinding`."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Identity,
    Integer,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from netmon.models.base import Base

RULE_KINDS = ("snmp_table", "snmp_interfaces", "instance_set", "inventory")
MONITOR = ("auto", "on", "off", "ignored")


class DiscoveryRule(Base):
    __tablename__ = "discovery_rules"
    __table_args__ = (UniqueConstraint("link_id", "item_key", name="ux_discovery_rules"),)

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    link_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE"), nullable=False
    )
    item_key: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    auto_add: Mapped[str] = mapped_column(
        Text, nullable=False, default="off", server_default=text("'off'")
    )
    rules: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    exclude: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    max_objects: Mapped[int | None] = mapped_column(Integer)  # NULL: the setting applies
    keep_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )  # 0 = keep forever
    missing_policy: Mapped[str | None] = mapped_column(Text)
    missing_days: Mapped[int | None] = mapped_column(SmallInteger)
    sync_interval_s: Mapped[int | None] = mapped_column(Integer)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    capped: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    legacy_source: Mapped[str | None] = mapped_column(Text)
    legacy_set_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class DiscoveredObject(Base):
    __tablename__ = "discovered_objects"
    __table_args__ = (UniqueConstraint("rule_id", "key", name="ux_discovered_objects"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    rule_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("discovery_rules.id", ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False, default="", server_default="")
    attributes: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'")
    )
    present: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    missing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    monitor: Mapped[str] = mapped_column(
        Text, nullable=False, default="auto", server_default=text("'auto'")
    )
    sensor_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("sensors.id", ondelete="SET NULL")
    )
    legacy_instance_id: Mapped[int | None] = mapped_column(BigInteger)


class UpgradeReport(Base):
    __tablename__ = "upgrade_reports"

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    version: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    report: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    event_id: Mapped[int | None] = mapped_column(BigInteger)
