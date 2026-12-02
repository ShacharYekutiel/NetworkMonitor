"""[dash-D1] Visibility, edit and delete rights of dashboards (data-model § [dash-D1] Visibility
and edit rights): one definition, in Python (a single object) and in SQL (lists), tested for
equality (tests/test_dash_api.py).

- Overview: visible always; never edited or deleted.
- personal (owner O): visible when O = U or shared_all; edit / delete when O = U.
- team (team T): visible when T in T(U), shared_all, or U is admin; edit when U is admin, or
  T in T(U) and (created_by = U or team_can_edit); delete when U is admin, or T in T(U) and
  created_by = U.

`T(U)` = the teams with a `team_members` row for U, evaluated at request time (frozen as stored
while the `teams` feature is OFF). A dashboard never grants data: these rights are about the
definition only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class DashRow(Protocol):
    owner_user_id: int | None
    team_id: int | None
    builtin_key: str | None
    shared_all: bool
    team_can_edit: bool
    created_by: int | None


@dataclass(frozen=True)
class Viewer:
    """The user a right is evaluated for."""

    user_id: int
    is_admin: bool
    team_ids: frozenset[int]


async def viewer_of(session: AsyncSession, user: Any) -> Viewer:
    rows = await session.execute(
        text("SELECT team_id FROM team_members WHERE user_id = :u"), {"u": user.id}
    )
    return Viewer(user.id, user.role == "admin", frozenset(r[0] for r in rows))


def can_view(v: Viewer, d: DashRow) -> bool:
    if d.builtin_key is not None:
        return True
    if d.owner_user_id is not None:
        return d.owner_user_id == v.user_id or d.shared_all
    return d.shared_all or v.is_admin or d.team_id in v.team_ids


def can_edit(v: Viewer, d: DashRow) -> bool:
    if d.builtin_key is not None:
        return False
    if d.owner_user_id is not None:
        return d.owner_user_id == v.user_id
    return v.is_admin or (
        d.team_id in v.team_ids and (d.created_by == v.user_id or d.team_can_edit)
    )


def can_delete(v: Viewer, d: DashRow) -> bool:
    if d.builtin_key is not None:
        return False
    if d.owner_user_id is not None:
        return d.owner_user_id == v.user_id
    return v.is_admin or (d.team_id in v.team_ids and d.created_by == v.user_id)


def can_share(v: Viewer, d: DashRow) -> bool:
    """`shared_all` is set by admins, on any dashboard they can see except the Overview."""
    return v.is_admin and d.builtin_key is None


def can_set_team_edit(v: Viewer, d: DashRow) -> bool:
    """`team_can_edit`: team dashboards, by their creator (a member) or an admin."""
    return d.team_id is not None and (
        v.is_admin or (d.team_id in v.team_ids and d.created_by == v.user_id)
    )


def rights(v: Viewer, d: DashRow) -> dict[str, bool]:
    return {
        "can_edit": can_edit(v, d),
        "can_delete": can_delete(v, d),
        "can_share": can_share(v, d),
        "can_set_team_edit": can_set_team_edit(v, d),
    }


# ---------------------------------------------------------------- SQL (lists)
# The same predicates over a `dashboards` row aliased `d`; parameters :uid and :is_admin.
_MY_TEAMS = "(SELECT tm.team_id FROM team_members tm WHERE tm.user_id = :uid)"

VISIBLE_SQL = (
    "(d.builtin_key IS NOT NULL"
    " OR (d.owner_user_id IS NOT NULL AND (d.owner_user_id = :uid OR d.shared_all))"
    " OR (d.team_id IS NOT NULL AND (d.shared_all OR :is_admin"
    f" OR d.team_id IN {_MY_TEAMS})))"
)
EDIT_SQL = (
    "(d.builtin_key IS NULL AND ("
    "(d.owner_user_id IS NOT NULL AND d.owner_user_id = :uid)"
    " OR (d.team_id IS NOT NULL AND (:is_admin OR (d.team_id IN "
    f"{_MY_TEAMS} AND (d.created_by IS NOT DISTINCT FROM :uid OR d.team_can_edit))))))"
)
DELETE_SQL = (
    "(d.builtin_key IS NULL AND ("
    "(d.owner_user_id IS NOT NULL AND d.owner_user_id = :uid)"
    " OR (d.team_id IS NOT NULL AND (:is_admin OR (d.team_id IN "
    f"{_MY_TEAMS} AND d.created_by IS NOT DISTINCT FROM :uid)))))"
)


def sql_params(v: Viewer) -> dict[str, Any]:
    return {"uid": v.user_id, "is_admin": v.is_admin}


async def recipients(session: AsyncSession, d: DashRow) -> set[int]:
    """Active users who can see `d` (the `config.changed` entity `dashboard` audience)."""
    if d.builtin_key is not None or d.shared_all:
        sql, params = "SELECT id FROM users WHERE is_active", {}
    elif d.owner_user_id is not None:
        sql, params = "SELECT id FROM users WHERE is_active AND id = :o", {"o": d.owner_user_id}
    else:
        sql = (
            "SELECT id FROM users WHERE is_active AND (role = 'admin' OR id IN "
            "(SELECT user_id FROM team_members WHERE team_id = :t))"
        )
        params = {"t": d.team_id}
    return {r[0] for r in await session.execute(text(sql), params)}
