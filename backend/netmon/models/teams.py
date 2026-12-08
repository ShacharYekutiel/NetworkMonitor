"""[teams-T] Teams, membership only (data-model § [teams-T]).

`outside_visibility` and `allowed_cidrs` are dormant in this slice (created by the migration
with their scoped-permissions § 9.1 defaults, never read by code); they are mapped so the ORM
matches the table, and are not part of any API.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, CIDR
from sqlalchemy.orm import Mapped, mapped_column

from netmon.models.base import Base, TimestampMixin

TEAM_SOURCES = ("local", "ldap", "oidc")
MEMBER_ORIGINS = ("manual", "directory")


class Team(TimestampMixin, Base):
    __tablename__ = "teams"
    __table_args__ = (
        CheckConstraint("source IN ('local','ldap','oidc')", name="teams_source_check"),
        CheckConstraint(
            "outside_visibility IN ('inherit','hidden','read_only')",
            name="teams_outside_visibility_check",
        ),
        Index("ux_teams_name", func.lower(text("name")), unique=True),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(always=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    source: Mapped[str] = mapped_column(Text, nullable=False)
    directory_ref: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    directory_sid: Mapped[str | None] = mapped_column(String(184), nullable=True)
    # dormant (scoped permissions): never read or written by this slice's code
    outside_visibility: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'inherit'")
    )
    allowed_cidrs: Mapped[list[str]] = mapped_column(
        ARRAY(CIDR), nullable=False, server_default=text("'{}'")
    )
    last_directory_check_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    directory_missing: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )


class TeamMember(Base):
    __tablename__ = "team_members"
    __table_args__ = (
        CheckConstraint("origin IN ('manual','directory')", name="team_members_origin_check"),
        Index("ix_team_members_user", "user_id"),
    )

    team_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    origin: Mapped[str] = mapped_column(Text, nullable=False)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
