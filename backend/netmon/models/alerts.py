from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Identity, Integer, String, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from netmon.models.base import Base, TimestampMixin


class NotificationChannel(TimestampMixin, Base):
    __tablename__ = "notification_channels"

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class AlertRule(TimestampMixin, Base):
    __tablename__ = "alert_rules"

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # [scope] all | selected (migration 0025; the 1.7.0 `sensor_id` became alert_rule_sensors)
    scope_mode: Mapped[str] = mapped_column(
        Text, nullable=False, default="all", server_default="all"
    )
    scope_sensor_types: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default="{}"
    )
    on_statuses: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    delay_s: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    escalation_after_s: Mapped[int | None] = mapped_column(Integer)
    escalation_channel_ids: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, default=list
    )
    repeat_every_s: Mapped[int | None] = mapped_column(Integer)
    ai_note: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # [3b]
    # [severity] the severities this rule applies to ([] = all)
    severities: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, default=list, server_default="{}"
    )
    # [grouping] wait | immediate; NULL = the global `alert_grouping_mode`
    grouping_mode: Mapped[str | None] = mapped_column(Text)


class AlertRuleChannel(Base):
    __tablename__ = "alert_rule_channels"

    rule_id: Mapped[int] = mapped_column(
        ForeignKey("alert_rules.id", ondelete="CASCADE"), primary_key=True
    )
    channel_id: Mapped[int] = mapped_column(
        ForeignKey("notification_channels.id", ondelete="CASCADE"), primary_key=True
    )


class AlertRuleSensor(Base):
    """[scope] A sensor chosen in a rule's scope."""

    __tablename__ = "alert_rule_sensors"

    rule_id: Mapped[int] = mapped_column(
        ForeignKey("alert_rules.id", ondelete="CASCADE"), primary_key=True
    )
    sensor_id: Mapped[int] = mapped_column(
        ForeignKey("sensors.id", ondelete="CASCADE"), primary_key=True
    )


class AlertRuleGroup(Base):
    """[scope] A group (and everything below it) chosen in a rule's scope."""

    __tablename__ = "alert_rule_groups"

    rule_id: Mapped[int] = mapped_column(
        ForeignKey("alert_rules.id", ondelete="CASCADE"), primary_key=True
    )
    group_id: Mapped[int] = mapped_column(
        ForeignKey("groups.id", ondelete="CASCADE"), primary_key=True
    )


class AlertRuleDevice(Base):
    """[scope] A device (all its sensors) chosen in a rule's scope."""

    __tablename__ = "alert_rule_devices"

    rule_id: Mapped[int] = mapped_column(
        ForeignKey("alert_rules.id", ondelete="CASCADE"), primary_key=True
    )
    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True
    )


class DeviceIncident(TimestampMixin, Base):
    """[grouping] One device incident (data-model "[grouping] device_incidents")."""

    __tablename__ = "device_incidents"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    state: Mapped[str] = mapped_column(Text, nullable=False)
    close_reason: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str | None] = mapped_column(Text)
    accepting: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    min_sensors: Mapped[int] = mapped_column(Integer, nullable=False)
    window_s: Mapped[int] = mapped_column(Integer, nullable=False)
    join_max_age_s: Mapped[int] = mapped_column(Integer, nullable=False)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decide_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    problem_since: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    immediate_rule_ids: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, default=list, server_default="{}"
    )
    notified_channel_ids: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, default=list, server_default="{}"
    )
    escalated_channel_ids: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, default=list, server_default="{}"
    )
    update_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    update_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reminders_sent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    messages_sent: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    recovery_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    partial_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    partial_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ack_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ack_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    ack_by: Mapped[str | None] = mapped_column(String(64))
    ack_comment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sending_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sending_stage: Mapped[str | None] = mapped_column(Text)


class DeviceIncidentMember(Base):
    """[grouping] A sensor of a device incident (no FK on the sensor: history survives)."""

    __tablename__ = "device_incident_members"

    incident_id: Mapped[int] = mapped_column(
        ForeignKey("device_incidents.id", ondelete="CASCADE"), primary_key=True
    )
    sensor_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sensor_name: Mapped[str] = mapped_column(String(128), nullable=False)
    sensor_type: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    event_id: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    problem_since: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    incident_channel_ids: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, default=list, server_default="{}"
    )
    recovery_channel_ids: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, default=list, server_default="{}"
    )
    recovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recovery_event_id: Mapped[int | None] = mapped_column(BigInteger)
    handed_over_to: Mapped[int | None] = mapped_column(BigInteger)
    acked_via_incident: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
