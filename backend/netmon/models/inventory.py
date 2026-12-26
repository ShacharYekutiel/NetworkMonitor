from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from netmon.models.base import Base, TimestampMixin


class Group(TimestampMixin, Base):
    __tablename__ = "groups"

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("groups.id", ondelete="CASCADE"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    snmp_credentials: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dependency_mode: Mapped[str] = mapped_column(Text, nullable=False, default="inherit")
    dependency_device_id: Mapped[int | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL", use_alter=True), nullable=True
    )
    dependency_sensor_id: Mapped[int | None] = mapped_column(
        ForeignKey("sensors.id", ondelete="SET NULL", use_alter=True), nullable=True
    )
    # [3] config backup (secret fields AES-GCM encrypted, netmon.configbackup.credentials)
    ssh_credentials: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    # [if-noise] event noise overrides: inherit | on | off; values NULL = inherit (migration 0021)
    noise_debounce: Mapped[str] = mapped_column(
        Text, nullable=False, default="inherit", server_default="inherit"
    )
    noise_flap: Mapped[str] = mapped_column(
        Text, nullable=False, default="inherit", server_default="inherit"
    )
    noise_debounce_polls: Mapped[int | None] = mapped_column(Integer)
    noise_debounce_min_s: Mapped[int | None] = mapped_column(Integer)
    # [grouping] alert grouping overrides: inherit | on | off; values NULL = inherit (0023)
    alert_grouping: Mapped[str] = mapped_column(
        Text, nullable=False, default="inherit", server_default="inherit"
    )
    alert_grouping_min_sensors: Mapped[int | None] = mapped_column(Integer)
    alert_grouping_window_s: Mapped[int | None] = mapped_column(Integer)
    alert_grouping_join_max_age_h: Mapped[int | None] = mapped_column(Integer)


class Device(TimestampMixin, Base):
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    group_id: Mapped[int] = mapped_column(
        ForeignKey("groups.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    snmp_credentials: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    dependency_mode: Mapped[str] = mapped_column(Text, nullable=False, default="inherit")
    dependency_device_id: Mapped[int | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL", use_alter=True), nullable=True
    )
    dependency_sensor_id: Mapped[int | None] = mapped_column(
        ForeignKey("sensors.id", ondelete="SET NULL", use_alter=True), nullable=True
    )
    identity: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    lldp_chassis_id: Mapped[str | None] = mapped_column(String(255))
    lldp_sys_name: Mapped[str | None] = mapped_column(String(255))
    # [2b-2] auto | on | off
    port_inventory: Mapped[str] = mapped_column(Text, nullable=False, default="auto")
    arp_collect: Mapped[str] = mapped_column(Text, nullable=False, default="auto")
    # [2b-3] additional sender addresses (traps/syslog attribution) and deleted event sensors
    source_addresses: Mapped[list[Any]] = mapped_column(
        ARRAY(INET), nullable=False, default=list, server_default="{}"
    )
    event_sensor_optout: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default="{}"
    )
    # [3] config backup and new-device alerts
    ssh_credentials: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    config_backup: Mapped[str] = mapped_column(
        Text, nullable=False, default="auto", server_default="auto"
    )
    config_backup_driver: Mapped[str | None] = mapped_column(String(64))
    newdev_excluded_ports: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, default=list, server_default="{}"
    )
    # [if-noise] event noise overrides: inherit | on | off; values NULL = inherit (migration 0021)
    noise_debounce: Mapped[str] = mapped_column(
        Text, nullable=False, default="inherit", server_default="inherit"
    )
    noise_flap: Mapped[str] = mapped_column(
        Text, nullable=False, default="inherit", server_default="inherit"
    )
    noise_debounce_polls: Mapped[int | None] = mapped_column(Integer)
    noise_debounce_min_s: Mapped[int | None] = mapped_column(Integer)
    # [grouping] alert grouping overrides: inherit | on | off; values NULL = inherit (0023)
    alert_grouping: Mapped[str] = mapped_column(
        Text, nullable=False, default="inherit", server_default="inherit"
    )
    alert_grouping_min_sensors: Mapped[int | None] = mapped_column(Integer)
    alert_grouping_window_s: Mapped[int | None] = mapped_column(Integer)
    alert_grouping_join_max_age_h: Mapped[int | None] = mapped_column(Integer)
    infra_kind: Mapped[str | None] = mapped_column(Text)  # [infra-F0] NULL = network device (0033)
    # [1.11 stage B] the one device-kind field (netmon.links.kind; migration 0051): the kind,
    # who decided it (discovery | infra | manual) and what discovery itself last found
    kind: Mapped[str] = mapped_column(
        Text, nullable=False, default="unknown", server_default="unknown"
    )
    kind_source: Mapped[str] = mapped_column(
        Text, nullable=False, default="discovery", server_default="discovery"
    )
    kind_detected: Mapped[str | None] = mapped_column(Text)


class Sensor(TimestampMixin, Base):
    __tablename__ = "sensors"

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    interval_s: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="unknown")
    status_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status_change_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ack_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ack_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    ack_by: Mapped[str | None] = mapped_column(String(64))
    ack_comment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    ack_status: Mapped[str | None] = mapped_column(Text)
    # [1.3] contribution to the device status: critical | warning | none
    impact: Mapped[str] = mapped_column(
        Text, nullable=False, default="critical", server_default="critical"
    )
    # [severity] current problem severity (NULL = no problem / feature OFF) and the overrides
    severity: Mapped[str | None] = mapped_column(Text)
    severity_down: Mapped[str | None] = mapped_column(Text)
    severity_warning: Mapped[str | None] = mapped_column(Text)
    # [template-switch] manual | auto | template:<id>; NULL = created before migration 0016
    origin: Mapped[str | None] = mapped_column(Text, nullable=True)
    # [if-noise] event noise overrides: inherit | on | off; values NULL = inherit (migration 0021)
    noise_debounce: Mapped[str] = mapped_column(
        Text, nullable=False, default="inherit", server_default="inherit"
    )
    noise_flap: Mapped[str] = mapped_column(
        Text, nullable=False, default="inherit", server_default="inherit"
    )
    noise_debounce_polls: Mapped[int | None] = mapped_column(Integer)
    noise_debounce_min_s: Mapped[int | None] = mapped_column(Integer)
    # [1.11] (0050) the template link this sensor belongs to (NULL = standalone), the template
    # item it came from, and the fields the user owns (`{"<field>": true}`); `origin` is still
    # written beside them
    link_id: Mapped[int | None] = mapped_column(
        ForeignKey("template_bindings.id", ondelete="SET NULL"), nullable=True
    )
    item_key: Mapped[str | None] = mapped_column(Text)
    overrides: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'")
    )

    channels: Mapped[list[SensorChannel]] = relationship(
        back_populates="sensor",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
        order_by="SensorChannel.id",
    )


class SensorChannel(Base):
    __tablename__ = "sensor_channels"

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    sensor_id: Mapped[int] = mapped_column(
        ForeignKey("sensors.id", ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    unit: Mapped[str] = mapped_column(String(16), nullable=False)
    warning_min: Mapped[float | None] = mapped_column(Float)
    warning_max: Mapped[float | None] = mapped_column(Float)
    down_min: Mapped[float | None] = mapped_column(Float)
    down_max: Mapped[float | None] = mapped_column(Float)
    last_value: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(Text, nullable=False, default="unknown")
    # [1.11] (0050) true: the thresholds follow the template prototype (a template upgrade
    # updates them); false: they are the sensor's own (every channel before 1.11)
    follow: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    sensor: Mapped[Sensor] = relationship(back_populates="channels")


class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    time: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    sensor_id: Mapped[int | None] = mapped_column(
        ForeignKey("sensors.id", ondelete="SET NULL"), nullable=True
    )
    device_id: Mapped[int | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL"), nullable=True
    )
    group_id: Mapped[int | None] = mapped_column(
        ForeignKey("groups.id", ondelete="SET NULL"), nullable=True
    )
    sensor_name: Mapped[str | None] = mapped_column(String(128))
    device_name: Mapped[str | None] = mapped_column(String(128))
    old_status: Mapped[str | None] = mapped_column(Text)
    new_status: Mapped[str | None] = mapped_column(Text)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    in_maintenance: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    severity: Mapped[str | None] = mapped_column(Text)  # [severity] resolved when written
    # [if-noise] NULL = shown; pending / debounced / flapping = hidden by the event log default
    noise: Mapped[str | None] = mapped_column(Text)
    noise_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    flap_count: Mapped[int | None] = mapped_column(Integer)  # kind sensor_flapping
    flap_last: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    flap_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # [grouping] incident messages / grouped / held rows (no FKs: history survives)
    incident_id: Mapped[int | None] = mapped_column(BigInteger)
    hold_reason: Mapped[str | None] = mapped_column(Text)
    hold_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cause_event_id: Mapped[int | None] = mapped_column(BigInteger)


class DeviceTemplateSync(Base):
    """[idea-S5] A device template kept in sync (netmon.services.template_sync). `known`: the
    identity keys the sync has seen (so a sensor the user deleted is never re-added); `ignored`:
    keys the user excluded."""

    __tablename__ = "device_template_sync"

    device_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True
    )
    template_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    known: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    ignored: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
