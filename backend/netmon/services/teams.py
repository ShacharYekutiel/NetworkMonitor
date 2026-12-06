"""[teams-T] Teams: CRUD, manual membership, the "my teams" predicate (data-model § [teams-T]).

Feature `user_teams` (OFF by default). While OFF the stored teams and members are kept and used
as they are (team dashboards stay readable by their stored members); the API answers
`409 feature_disabled` except `GET /api/teams/mine` (empty list).

A deactivated user keeps his rows but is not counted (`member_count`) and is greyed in lists.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from netmon.models.teams import Team, TeamMember
from netmon.models.users import User
from netmon.services.serialize import iso

FEATURE = "user_teams"
MAX_MEMBER_IDS = 10_000  # api.md § [teams-T] `PUT …/members` (contract value)
DIRECTORY_SOURCES = ("ldap", "oidc")


def team_out(t: Team, member_count: int, dashboard_count: int) -> dict[str, Any]:
    return {
        "id": t.id,
        "name": t.name,
        "description": t.description,
        "source": t.source,
        "directory_ref": t.directory_ref,
        "directory_sid": t.directory_sid,
        "directory_missing": bool(t.directory_missing),
        "last_directory_check_at": iso(t.last_directory_check_at),
        "member_count": member_count,
        "dashboard_count": dashboard_count,
        "created_at": iso(t.created_at),
        "updated_at": iso(t.updated_at),
    }


def audit_values(t: Team) -> dict[str, Any]:
    return {
        "name": t.name,
        "description": t.description,
        "source": t.source,
        "directory_ref": t.directory_ref,
    }


async def member_counts(session: AsyncSession, team_ids: list[int]) -> dict[int, int]:
    if not team_ids:
        return {}
    rows = await session.execute(
        select(TeamMember.team_id, func.count())
        .join(User, User.id == TeamMember.user_id)
        .where(TeamMember.team_id.in_(team_ids), User.is_active.is_(True))
        .group_by(TeamMember.team_id)
    )
    return {tid: int(n) for tid, n in rows}


async def dashboard_counts(session: AsyncSession, team_ids: list[int]) -> dict[int, int]:
    """[dash-D1] team dashboards (the table exists from `0032`)."""
    if not team_ids:
        return {}
    rows = await session.execute(
        text("SELECT team_id, count(*) FROM dashboards WHERE team_id = ANY(:ids) GROUP BY team_id"),
        {"ids": team_ids},
    )
    return {int(tid): int(n) for tid, n in rows}


async def teams_out(session: AsyncSession, teams: list[Team]) -> list[dict[str, Any]]:
    ids = [t.id for t in teams]
    members = await member_counts(session, ids)
    dashes = await dashboard_counts(session, ids)
    return [team_out(t, members.get(t.id, 0), dashes.get(t.id, 0)) for t in teams]


async def list_teams(
    session: AsyncSession, q: str | None = None, source: str | None = None
) -> list[Team]:
    stmt = select(Team)
    if q:
        pattern = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        stmt = stmt.where(Team.name.ilike(pattern, escape="\\"))
    if source:
        stmt = stmt.where(Team.source == source)
    stmt = stmt.order_by(func.lower(Team.name), Team.id)
    return list((await session.execute(stmt)).scalars())


async def name_taken(session: AsyncSession, name: str, exclude_id: int | None = None) -> bool:
    stmt = select(Team.id).where(func.lower(Team.name) == name.lower())
    if exclude_id is not None:
        stmt = stmt.where(Team.id != exclude_id)
    return (await session.execute(stmt)).first() is not None


async def members(session: AsyncSession, team_id: int) -> list[dict[str, Any]]:
    rows = await session.execute(
        select(TeamMember, User)
        .join(User, User.id == TeamMember.user_id)
        .where(TeamMember.team_id == team_id)
        .order_by(func.lower(User.username), User.id)
    )
    return [
        {
            "user_id": u.id,
            "username": u.username,
            "display_name": u.display_name,
            "source": u.source,
            "is_active": bool(u.is_active),
            "origin": m.origin,
            "synced_at": iso(m.synced_at),
        }
        for m, u in rows
    ]


async def manual_ids(session: AsyncSession, team_id: int) -> list[int]:
    rows = await session.execute(
        select(TeamMember.user_id)
        .where(TeamMember.team_id == team_id, TeamMember.origin == "manual")
        .order_by(TeamMember.user_id)
    )
    return [r[0] for r in rows]


async def set_manual_members(
    session: AsyncSession, team_id: int, user_ids: list[int]
) -> tuple[list[int], list[int]]:
    """Replace the manual list. Returns (added, removed) user ids."""
    old = set(await manual_ids(session, team_id))
    new = set(user_ids)
    added, removed = sorted(new - old), sorted(old - new)
    if removed:
        await session.execute(
            TeamMember.__table__.delete().where(
                TeamMember.team_id == team_id, TeamMember.user_id.in_(removed)
            )
        )
    for uid in added:
        session.add(TeamMember(team_id=team_id, user_id=uid, origin="manual"))
    await session.flush()
    return added, removed


async def unknown_users(session: AsyncSession, user_ids: list[int]) -> list[int]:
    """Indexes (in `user_ids`) of ids that are no user."""
    if not user_ids:
        return []
    found = set(
        (await session.execute(select(User.id).where(User.id.in_(set(user_ids))))).scalars()
    )
    return [i for i, uid in enumerate(user_ids) if uid not in found]


async def my_teams(session: AsyncSession, user_id: int) -> list[dict[str, Any]]:
    """The predicate "my teams" (any origin), sorted by name."""
    rows = await session.execute(
        select(Team.id, Team.name)
        .join(TeamMember, TeamMember.team_id == Team.id)
        .where(TeamMember.user_id == user_id)
        .order_by(func.lower(Team.name), Team.id)
    )
    return [{"id": tid, "name": name} for tid, name in rows]


async def team_dashboards(session: AsyncSession, team_id: int) -> list[Any]:
    rows = await session.execute(
        text(
            "SELECT d.id, d.name, d.created_by, u.is_active AS creator_active "
            "FROM dashboards d LEFT JOIN users u ON u.id = d.created_by "
            "WHERE d.team_id = :t ORDER BY d.id FOR UPDATE OF d"
        ),
        {"t": team_id},
    )
    return list(rows)
