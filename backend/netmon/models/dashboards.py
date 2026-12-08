"""[dash-D1] Dashboards, their revisions and kiosk rotation rows (data-model § [dash-D1]).

`kiosk_screens.rotation_s` (added by the same migration) is mapped by the kiosk model's owner
task (D1-B8); until then the column's server default (30) applies to new screens.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from netmon.models.base import Base, TimestampMixin


class Dashboard(TimestampMixin, Base):
    __tablename__ = "dashboards"
    __table_args__ = (
        CheckConstraint(
            "num_nonnulls(owner_user_id, team_id, builtin_key) = 1", name="ck_dashboards_owner"
        ),
        CheckConstraint("NOT team_can_edit OR team_id IS NOT NULL", name="ck_dashboards_team_edit"),
        CheckConstraint(
            "builtin_key IS NULL OR (NOT shared_all AND NOT team_can_edit)",
            name="ck_dashboards_builtin_flags",
        ),
        CheckConstraint("revision >= 1", name="dashboards_revision_check"),
        Index(
            "ix_dashboards_owner",
            "owner_user_id",
            postgresql_where=text("owner_user_id IS NOT NULL"),
        ),
        Index("ix_dashboards_team", "team_id", postgresql_where=text("team_id IS NOT NULL")),
        Index("ix_dashboards_shared", "id", postgresql_where=text("shared_all")),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    owner_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    team_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("teams.id", ondelete="CASCADE"), nullable=True
    )
    builtin_key: Mapped[str | None] = mapped_column(String(48), nullable=True, unique=True)
    shared_all: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    team_can_edit: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    source: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class DashboardRevision(Base):
    __tablename__ = "dashboard_revisions"

    dashboard_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dashboards.id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    saved_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class KioskScreenDashboard(Base):
    __tablename__ = "kiosk_screen_dashboards"
    __table_args__ = (
        CheckConstraint("position >= 0", name="kiosk_screen_dashboards_position_check"),
        CheckConstraint(
            "dwell_s BETWEEN 10 AND 3600", name="kiosk_screen_dashboards_dwell_s_check"
        ),
        Index("ix_ksd_dashboard", "dashboard_id"),
    )

    # FK kiosk_screens(id) ON DELETE CASCADE in the database; `kiosk_screens` has no ORM model
    # (the kiosk code uses SQL), so the ORM column carries no ForeignKey to resolve
    screen_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    position: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    dashboard_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("dashboards.id", ondelete="CASCADE"), nullable=True
    )
    dwell_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
