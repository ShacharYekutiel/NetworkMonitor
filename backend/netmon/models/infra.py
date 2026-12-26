"""[infra-F0] Bindings, instance sets, instances, node credentials, collection state and the
cross-target credential pause (data-model § [infra-F0]; migration `0033_infra_foundations`).

`devices.infra_kind` is mapped on `Device` (models/inventory.py)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import CHAR, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from netmon.models.base import Base, TimestampMixin

INFRA_KINDS = ("server", "hypervisor", "vm", "storage", "bmc", "service")
VERSION_STATUSES = ("supported", "best_effort", "newer", "unknown")
COLLECTION_STATES = ("ok", "failed", "backoff", "disabled", "blocked")  # blocked: [infra-S1]


class TemplateBinding(TimestampMixin, Base):
    """[infra-F0] A schema-2 binding; [1.11] the template **link** of both schemas (`schema`).
    ORM statements see schema-2 rows only unless they opt in (`netmon.links.guard`): every
    1.10 code path that reads bindings keeps seeing exactly the rows it saw in 1.10."""

    __tablename__ = "template_bindings"
    __table_args__ = (
        CheckConstraint(  # [1.11] widened 32 -> 64 (0050)
            "template_id ~ '^[a-z][a-z0-9_]{1,63}$'", name="template_bindings_template_id_check"
        ),
        CheckConstraint("schema IN (1, 2)", name="template_bindings_schema_check"),  # [1.11]
        CheckConstraint("template_version >= 1", name="template_bindings_template_version_check"),
        CheckConstraint(
            "template_source IN ('builtin','user')", name="template_bindings_template_source_check"
        ),
        CheckConstraint(
            "version_status IN ('supported','best_effort','newer','unknown')",
            name="template_bindings_version_status_check",
        ),
        CheckConstraint("state IN ('active','paused')", name="template_bindings_state_check"),
        CheckConstraint(  # [infra-S1] collection through a vCenter binding (0035)
            "(via_binding_id IS NULL) = (object_ref IS NULL)", name="template_bindings_via_check"
        ),
        Index("ux_template_bindings", "device_id", "template_id", "instance_key", unique=True),
        Index("ix_template_bindings_template", "template_id"),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    device_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    template_id: Mapped[str] = mapped_column(String(64), nullable=False)
    template_version: Mapped[int] = mapped_column(Integer, nullable=False)
    template_source: Mapped[str] = mapped_column(Text, nullable=False)
    instance_key: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default=text("''")
    )
    params: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'")
    )
    resolved: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    resolved_digest: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    detected_version: Mapped[str | None] = mapped_column(String(64))
    detected_facts: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    detected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version_status: Mapped[str | None] = mapped_column(Text)
    variant_choice: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'")
    )
    state: Mapped[str] = mapped_column(
        Text, nullable=False, default="active", server_default=text("'active'")
    )
    skipped_version: Mapped[int | None] = mapped_column(Integer)
    # [infra-S1] (0035): a host binding whose data comes through a vCenter binding
    via_binding_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE")
    )
    object_ref: Mapped[str | None] = mapped_column(String(64))
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
    # [1.11] (0050): 1 = device template (YAML schema 1), 2 = service template
    schema: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=2, server_default=text("2")
    )
    parent_link_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="SET NULL")
    )
    discovery: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))


class InfraInstanceSet(Base):
    __tablename__ = "infra_instance_sets"
    __table_args__ = (
        UniqueConstraint("binding_id", "set_key", name="ux_infra_instance_sets"),
        CheckConstraint("auto_add IN ('off','rules')", name="infra_instance_sets_auto_add_check"),
        CheckConstraint("max_instances >= 1", name="infra_instance_sets_max_instances_check"),
        CheckConstraint(
            "missing_policy IN ('alert','warning','pause_after_days')",
            name="infra_instance_sets_missing_policy_check",
        ),
        CheckConstraint(
            "missing_days BETWEEN 1 AND 365", name="infra_instance_sets_missing_days_check"
        ),
        CheckConstraint(
            "sync_interval_s BETWEEN 600 AND 86400",
            name="infra_instance_sets_sync_interval_s_check",
        ),
        Index("ix_infra_instance_sets_device", "device_id"),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    binding_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE"), nullable=False
    )
    device_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    set_key: Mapped[str] = mapped_column(String(32), nullable=False)
    auto_add: Mapped[str] = mapped_column(
        Text, nullable=False, default="rules", server_default=text("'rules'")
    )
    rules: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    exclude: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    max_instances: Mapped[int] = mapped_column(Integer, nullable=False)
    missing_policy: Mapped[str] = mapped_column(Text, nullable=False)
    missing_days: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=7, server_default=text("7")
    )
    sync_interval_s: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3600, server_default=text("3600")
    )
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sync_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    capped: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )


class InfraInstance(Base):
    __tablename__ = "infra_instances"
    __table_args__ = (
        UniqueConstraint("set_id", "key", name="ux_infra_instances"),
        CheckConstraint("monitor IN ('auto','on','off')", name="infra_instances_monitor_check"),
        Index(
            "ix_infra_instances_sensor",
            "sensor_id",
            postgresql_where=text("sensor_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    set_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("infra_instance_sets.id", ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(String(256), nullable=False)
    label: Mapped[str] = mapped_column(String(256), nullable=False)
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


class NodeCredential(TimestampMixin, Base):
    __tablename__ = "node_credentials"
    __table_args__ = (
        CheckConstraint("kind ~ '^[a-z][a-z0-9_]{1,31}$'", name="node_credentials_kind_check"),
        CheckConstraint("num_nonnulls(group_id, device_id) = 1", name="ck_node_credentials_owner"),
        UniqueConstraint("group_id", "kind", name="ux_node_credentials_group"),
        UniqueConstraint("device_id", "kind", name="ux_node_credentials_device"),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    group_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("groups.id", ondelete="CASCADE")
    )
    device_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("devices.id", ondelete="CASCADE")
    )
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class InfraCollectionState(Base):
    __tablename__ = "infra_collection_state"
    __table_args__ = (
        CheckConstraint(
            "state IN ('ok','failed','backoff','disabled','blocked')",
            name="infra_collection_state_state_check",
        ),
        CheckConstraint("char_length(error) <= 300", name="infra_collection_state_error_check"),
    )

    device_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True
    )
    source: Mapped[str] = mapped_column(Text, primary_key=True)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_step: Mapped[str | None] = mapped_column(Text)
    error_class: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    auth_failures: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=0, server_default=text("0")
    )
    backoff_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    credential_ref: Mapped[str | None] = mapped_column(String(64))


class InfraCredentialBackoff(Base):
    __tablename__ = "infra_credential_backoff"

    credential_ref: Mapped[str] = mapped_column(String(64), primary_key=True)
    paused_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    failed_targets: Mapped[int] = mapped_column(Integer, nullable=False)
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
