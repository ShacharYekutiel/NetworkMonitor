"""[infra-S1] VMware vCenter / ESXi: inventory objects, relations, vSphere sources, inventory
conditions and promotion rules (data-model § [infra-S1]; migration `0035_infra_vmware`).

The S1 columns of shared tables are mapped where those tables are: `TemplateBinding.via_binding_id`
/ `object_ref` (models/infra.py), `MaintenanceWindow.infra_follow` (models/phase2b.py)."""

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
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import CHAR, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from netmon.models.base import Base, TimestampMixin

OBJECT_TYPES = ("datacenter", "cluster", "host", "vm", "datastore", "resource_pool", "folder")
RELATION_KINDS = ("runs_on", "member_of", "uses_storage", "managed_by", "hosts_app", "backed_by")
# [infra-S4] 0038: + winrm (member_of); [infra-S5] 0039: + db (AG member_of);
# [infra-S6] 0040: + ldap (Exchange server member_of the organisation)
RELATION_SOURCES = ("vsphere", "manual", "winrm", "db", "ldap")
PRIVILEGE_STATES = ("not_checked", "read_only", "excess", "unknown")
CONDITIONS = (
    "power_off_unexpected",
    "snapshot_age",
    "tools_not_running",
    "heartbeat_lost",
    "guest_disk_full",
)
MAINTENANCE_FOLLOW = ("host",)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({','.join(repr(v) for v in values)})"


class InfraObject(Base):
    __tablename__ = "infra_objects"
    __mapper_args__ = {"eager_defaults": True}
    __table_args__ = (
        CheckConstraint(_in("type", OBJECT_TYPES), name="infra_objects_type_check"),
        UniqueConstraint("binding_id", "ref", name="ux_infra_objects_ref"),
        Index(
            "ux_infra_objects_device",
            "device_id",
            unique=True,
            postgresql_where=text("device_id IS NOT NULL"),
        ),
        Index(
            "ix_infra_objects_list",
            "binding_id",
            "type",
            text("lower(name)"),
            "id",
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_infra_objects_removed",
            "binding_id",
            "type",
            "deleted_at",
            postgresql_where=text("deleted_at IS NOT NULL"),
        ),
        Index("ix_infra_objects_uuid", "binding_id", "uuid"),
        Index("ix_infra_objects_source_device", "source_device_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    binding_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE"), nullable=False
    )
    source_device_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column(Text, nullable=False)
    ref: Mapped[str] = mapped_column(String(64), nullable=False)
    uuid: Mapped[str | None] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    parent_ref: Mapped[str | None] = mapped_column(String(64))
    attributes: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'")
    )
    conditions: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'")
    )
    device_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("devices.id", ondelete="SET NULL")
    )
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class InfraRelation(Base):
    __tablename__ = "infra_relations"
    __mapper_args__ = {"eager_defaults": True}
    __table_args__ = (
        CheckConstraint(_in("kind", RELATION_KINDS), name="infra_relations_kind_check"),
        CheckConstraint(_in("source", RELATION_SOURCES), name="infra_relations_source_check"),
        CheckConstraint(
            "num_nonnulls(to_device_id, to_object_id) >= 1", name="infra_relations_target_check"
        ),
        CheckConstraint(
            "to_device_id IS DISTINCT FROM from_device_id", name="infra_relations_self_check"
        ),
        Index(
            "ux_infra_relations",
            "from_device_id",
            "kind",
            text("COALESCE(to_device_id, 0)"),
            text("COALESCE(to_object_id, 0)"),
            unique=True,
        ),
        Index(
            "ux_infra_relations_runs_on",
            "from_device_id",
            unique=True,
            postgresql_where=text("kind = 'runs_on'"),
        ),
        Index("ix_infra_relations_to", "to_device_id"),
        Index(
            "ix_infra_relations_object",
            "to_object_id",
            postgresql_where=text("to_object_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    from_device_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    to_device_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("devices.id", ondelete="CASCADE")
    )
    to_object_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("infra_objects.id", ondelete="CASCADE")
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    binding_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class InfraVsphereSource(Base):
    __tablename__ = "infra_vsphere_sources"
    __table_args__ = (
        CheckConstraint(
            _in("privilege_state", PRIVILEGE_STATES),
            name="infra_vsphere_sources_privilege_state_check",
        ),
    )

    binding_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE"), primary_key=True
    )
    api_type: Mapped[str | None] = mapped_column(Text)
    hosts_group_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("groups.id", ondelete="SET NULL")
    )
    hosts_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hosts_auto_add: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    privilege_state: Mapped[str] = mapped_column(
        Text, nullable=False, default="not_checked", server_default=text("'not_checked'")
    )
    privileges_excess: Mapped[list[Any]] = mapped_column(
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
    last_update_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    inventory_counts: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'")
    )
    # [S1-14] the bind dialog's host choice until the first inventory write applies it
    pending_hosts: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class InfraInventoryCondition(Base):
    __tablename__ = "infra_inventory_conditions"
    __mapper_args__ = {"eager_defaults": True}
    __table_args__ = (
        CheckConstraint(
            _in("condition", CONDITIONS), name="infra_inventory_conditions_condition_check"
        ),
    )

    binding_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE"), primary_key=True
    )
    condition: Mapped[str] = mapped_column(Text, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    sensor_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("sensors.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class InfraPromotionRule(TimestampMixin, Base):
    __tablename__ = "infra_promotion_rules"
    __table_args__ = (
        Index("ux_infra_promotion_rules_name", "binding_id", text("lower(name)"), unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    binding_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("template_bindings.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    match: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    group_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("groups.id", ondelete="SET NULL")
    )
    templates: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    add_ping: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    definition_digest: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    previewed_digest: Mapped[str | None] = mapped_column(CHAR(64))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL")
    )
