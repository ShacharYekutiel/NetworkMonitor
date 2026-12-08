"""[dash-D1] Dashboard storage: the start-up re-sync of the Overview row from the code
constant (D1-B1); limits, reads, writes, revisions (write + prune) and duplicates (D1-B3).

Rights are decided by `netmon.dashboards.access`; HTTP concerns (status codes, audit,
`config.changed`) live in `netmon.api.dashboards`. Callers commit.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from netmon.dashboards.builtin import OVERVIEW, OVERVIEW_KEY, OVERVIEW_NAME

log = logging.getLogger("netmon.dashboards")


async def sync_overview(session: AsyncSession) -> str:
    """Make the Overview row follow `builtin.OVERVIEW`: only `definition` and `revision` change
    (`revision` + 1, only when the definition differs). The row is inserted when absent (the
    migration inserts it; an absent row means it was removed outside the API).
    Returns "inserted", "updated" or "unchanged". The caller commits."""
    row = (
        await session.execute(
            text("SELECT id, definition FROM dashboards WHERE builtin_key = :k FOR UPDATE"),
            {"k": OVERVIEW_KEY},
        )
    ).first()
    payload = json.dumps(OVERVIEW)
    if row is None:
        await session.execute(
            text(
                "INSERT INTO dashboards (name, builtin_key, definition) "
                "VALUES (:n, :k, CAST(:d AS jsonb)) ON CONFLICT (builtin_key) DO NOTHING"
            ),
            {"n": OVERVIEW_NAME, "k": OVERVIEW_KEY, "d": payload},
        )
        return "inserted"
    stored: Any = row.definition
    if stored == OVERVIEW:
        return "unchanged"
    await session.execute(
        text(
            "UPDATE dashboards SET definition = CAST(:d AS jsonb), revision = revision + 1, "
            "updated_at = now() WHERE id = :id"
        ),
        {"d": payload, "id": row.id},
    )
    return "updated"


async def sync_overview_at_start(rt: Any) -> None:
    """Runtime start: re-sync the Overview (never fails the start)."""
    try:
        async with rt.sessionmaker() as session:
            result = await sync_overview(session)
            await session.commit()
        if result != "unchanged":
            log.info("Overview dashboard %s from the code definition", result)
    except Exception:  # noqa: BLE001 - the server always starts
        log.exception("Re-syncing the Overview dashboard failed")


# ---------------------------------------------------------------- limits (settings)
async def load_limits(session: AsyncSession) -> dict[str, int]:
    """The dashboard limit settings (code defaults unless stored)."""
    from netmon.services.settings import DASHBOARD_LIMITS

    out = {k: v[0] for k, v in DASHBOARD_LIMITS.items()}
    rows = await session.execute(
        text("SELECT key, value FROM settings WHERE key = ANY(:keys)"),
        {"keys": list(DASHBOARD_LIMITS)},
    )
    for key, value in rows:
        try:
            lo, hi = DASHBOARD_LIMITS[key][1:]
            out[key] = min(max(int(value), lo), hi)
        except (TypeError, ValueError):
            pass  # a damaged row: keep the default
    return out


def definition_context(limits: dict[str, int]) -> Any:
    from netmon.dashboards.definition import Context

    return Context(
        max_widgets=limits["dashboards_max_widgets"],
        max_variables=limits["dashboards_max_variables"],
        max_chart_series=limits["dashboards_max_chart_series"],
        definition_max_bytes=limits["dashboards_definition_max_bytes"],
    )


# ---------------------------------------------------------------- reads
_COLUMNS = (
    "d.id, d.name, d.owner_user_id, d.team_id, d.builtin_key, d.shared_all, d.team_can_edit, "
    "d.revision, d.source, d.created_by, d.updated_by, d.created_at, d.updated_at, "
    "t.name AS team_name, cu.username AS created_by_name, uu.username AS updated_by_name"
)
_FROM = (
    "FROM dashboards d LEFT JOIN teams t ON t.id = d.team_id "
    "LEFT JOIN users cu ON cu.id = d.created_by LEFT JOIN users uu ON uu.id = d.updated_by"
)


async def get_row(session: AsyncSession, dashboard_id: int, *, lock: bool = False) -> Any:
    """The dashboard row (with team / user names and the definition), or None."""
    sql = f"SELECT {_COLUMNS}, d.definition {_FROM} WHERE d.id = :id"
    if lock:
        sql += " FOR UPDATE OF d"
    return (await session.execute(text(sql), {"id": dashboard_id})).first()


async def list_rows(session: AsyncSession, visible_sql: str, params: dict[str, Any]) -> list[Any]:
    sql = (
        f"SELECT {_COLUMNS}, "
        "COALESCE(jsonb_array_length(d.definition -> 'widgets'), 0) AS widget_count, "
        "EXISTS (SELECT 1 FROM kiosk_screen_dashboards k WHERE k.dashboard_id = d.id) "
        f"AS on_kiosk {_FROM} WHERE {visible_sql}"
    )
    return list((await session.execute(text(sql), params)).all())


async def kiosk_screens(session: AsyncSession, dashboard_id: int) -> list[dict[str, Any]]:
    rows = await session.execute(
        text(
            "SELECT DISTINCT k.id, k.name, k.display, k.viewport_w, k.viewport_h "
            "FROM kiosk_screen_dashboards r JOIN kiosk_screens k ON k.id = r.screen_id "
            "WHERE r.dashboard_id = :d ORDER BY k.name"
        ),
        {"d": dashboard_id},
    )
    from netmon.kiosk.rotation import viewport_out

    # [dash-D1] 2026-12-03: how each screen shows a tall dashboard, and its reported size (the
    # editor's "taller than the screen" warning)
    return [
        {"id": r.id, "name": r.name, "display": r.display, "viewport": viewport_out(r)}
        for r in rows
    ]


def owner_of(row: Any) -> dict[str, Any]:
    if row.builtin_key is not None:
        return {"kind": "builtin", "key": row.builtin_key}
    if row.team_id is not None:
        return {"kind": "team", "team_id": row.team_id, "team_name": row.team_name}
    return {"kind": "personal", "user_id": row.owner_user_id}


def source_out(source: Any) -> Any:
    if isinstance(source, dict) and source.get("kind") == "template":
        return {**source, "newer_version": newer_template_version(source)}  # [infra-F0] F0-11
    return source


def newer_template_version(source: dict[str, Any]) -> int | None:
    """[infra-F0] "the template has a newer dashboard": the registry's version of the template
    when it is above the copied one and still ships that dashboard; else None. A copy is never
    live-linked: this only tells the user (a new copy is a new dashboard)."""
    from netmon.templates import registry

    t = registry.current().service_by_id.get(str(source.get("template")))
    if t is None:
        return None
    try:
        copied = int(source.get("template_version") or 0)
    except (TypeError, ValueError):
        return None
    if int(t["version"]) <= copied:
        return None
    if not any(d.get("id") == source.get("dashboard") for d in t.get("dashboards") or []):
        return None
    return int(t["version"])


def item_out(row: Any, rights: dict[str, bool]) -> dict[str, Any]:
    """`DashboardListItem` (and the common part of `Dashboard`)."""
    return {
        "id": row.id,
        "name": row.name,
        "owner": owner_of(row),
        "shared_all": row.shared_all,
        "team_can_edit": row.team_can_edit,
        "revision": row.revision,
        "source": source_out(row.source),
        "rights": rights,
        "created_by_name": row.created_by_name,
        "updated_by_name": row.updated_by_name,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


# ---------------------------------------------------------------- writes
async def lock_owner(session: AsyncSession, kind: str, owner_id: int) -> None:
    """Serialise creations per owner, so a limit cannot be overrun by parallel requests."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"netmon.dash.{kind}.{owner_id}"}
    )


async def count_owned(session: AsyncSession, *, user_id: int | None, team_id: int | None) -> int:
    if team_id is not None:
        sql, params = "SELECT count(*) FROM dashboards WHERE team_id = :t", {"t": team_id}
    else:
        sql, params = "SELECT count(*) FROM dashboards WHERE owner_user_id = :u", {"u": user_id}
    return int((await session.execute(text(sql), params)).scalar_one())


async def insert(
    session: AsyncSession,
    *,
    name: str,
    owner_user_id: int | None,
    team_id: int | None,
    team_can_edit: bool,
    definition: dict[str, Any],
    source: dict[str, Any] | None,
    actor_id: int | None,
) -> int:
    """A new dashboard at revision 1, with its first revision row."""
    did = (
        await session.execute(
            text(
                "INSERT INTO dashboards (name, owner_user_id, team_id, team_can_edit, definition, "
                "source, created_by, updated_by) VALUES (:n, :o, :t, :e, CAST(:d AS jsonb), "
                "CAST(:s AS jsonb), :a, :a) RETURNING id"
            ),
            {
                "n": name,
                "o": owner_user_id,
                "t": team_id,
                "e": team_can_edit,
                "d": json.dumps(definition),
                "s": None if source is None else json.dumps(source),
                "a": actor_id,
            },
        )
    ).scalar_one()
    await write_revision(session, did, 1, name, definition, actor_id, keep=None)
    return int(did)


async def write_revision(
    session: AsyncSession,
    dashboard_id: int,
    revision: int,
    name: str,
    definition: dict[str, Any],
    actor_id: int | None,
    *,
    keep: int | None,
) -> None:
    """Store the new state as a revision row (same transaction as the save), then keep only
    the newest `keep` rows (None = no pruning)."""
    await session.execute(
        text(
            "INSERT INTO dashboard_revisions (dashboard_id, revision, name, definition, saved_by, "
            "saved_at) VALUES (:d, :r, :n, CAST(:def AS jsonb), :a, now()) "
            "ON CONFLICT (dashboard_id, revision) DO UPDATE SET name = EXCLUDED.name, "
            "definition = EXCLUDED.definition, saved_by = EXCLUDED.saved_by, "
            "saved_at = EXCLUDED.saved_at"
        ),
        {"d": dashboard_id, "r": revision, "n": name, "def": json.dumps(definition), "a": actor_id},
    )
    if keep is not None:
        await session.execute(
            text(
                "DELETE FROM dashboard_revisions WHERE dashboard_id = :d AND revision NOT IN "
                "(SELECT revision FROM dashboard_revisions WHERE dashboard_id = :d "
                "ORDER BY revision DESC LIMIT :k)"
            ),
            {"d": dashboard_id, "k": keep},
        )


async def save(
    session: AsyncSession,
    row: Any,
    *,
    name: str,
    definition: dict[str, Any],
    actor_id: int | None,
    keep: int,
) -> bool:
    """Whole-document save of a locked row: revision + 1 and a revision row, unless nothing
    changed (then nothing is written). Returns True when saved."""
    if name == row.name and definition == row.definition:
        return False
    new_rev = row.revision + 1
    await session.execute(
        text(
            "UPDATE dashboards SET name = :n, definition = CAST(:d AS jsonb), revision = :r, "
            "updated_by = :a, updated_at = now() WHERE id = :id"
        ),
        {"n": name, "d": json.dumps(definition), "r": new_rev, "a": actor_id, "id": row.id},
    )
    await write_revision(session, row.id, new_rev, name, definition, actor_id, keep=keep)
    return True


async def set_flags(session: AsyncSession, dashboard_id: int, **values: Any) -> None:
    """Owner / sharing columns (no revision change)."""
    allowed = {"shared_all", "team_can_edit", "owner_user_id", "team_id"}
    assert values and set(values) <= allowed, values
    sets = ", ".join(f"{k} = :{k}" for k in values)
    await session.execute(
        text(f"UPDATE dashboards SET {sets}, updated_at = now() WHERE id = :id"),
        {**values, "id": dashboard_id},
    )


async def delete(session: AsyncSession, dashboard_id: int) -> None:
    await session.execute(text("DELETE FROM dashboards WHERE id = :id"), {"id": dashboard_id})


async def revisions(session: AsyncSession, dashboard_id: int) -> list[Any]:
    rows = await session.execute(
        text(
            "SELECT r.revision, r.name, u.username AS saved_by_name, r.saved_at, "
            "COALESCE(jsonb_array_length(r.definition -> 'widgets'), 0) AS widget_count "
            "FROM dashboard_revisions r LEFT JOIN users u ON u.id = r.saved_by "
            "WHERE r.dashboard_id = :d ORDER BY r.revision DESC"
        ),
        {"d": dashboard_id},
    )
    return list(rows.all())


async def revision(session: AsyncSession, dashboard_id: int, number: int) -> Any:
    return (
        await session.execute(
            text(
                "SELECT r.revision, r.name, u.username AS saved_by_name, r.saved_at, r.definition, "
                "COALESCE(jsonb_array_length(r.definition -> 'widgets'), 0) AS widget_count "
                "FROM dashboard_revisions r LEFT JOIN users u ON u.id = r.saved_by "
                "WHERE r.dashboard_id = :d AND r.revision = :n"
            ),
            {"d": dashboard_id, "n": number},
        )
    ).first()


def revision_out(row: Any, *, with_definition: bool) -> dict[str, Any]:
    out = {
        "revision": row.revision,
        "name": row.name,
        "saved_by_name": row.saved_by_name,
        "saved_at": row.saved_at,
        "widget_count": row.widget_count,
    }
    if with_definition:
        out["definition"] = row.definition
    return out


# ---------------------------------------------------------------- user deletion
async def user_delete_dashboards(
    session: AsyncSession,
    rt: Any,
    actx: Any,
    user: Any,
    choice: str | None,
    to_user_id: int | None,
    to_team_id: int | None,
) -> None:
    """[dash-D1] The dashboards choice of `DELETE /api/users/{id}` (api.md § User and team
    deletion). A user without personal dashboards: nothing (the request is today's). Otherwise
    `choice` is required: `delete` (they go with the user, by cascade) or `transfer` to a user
    (his personal dashboards; his limit is not enforced) or a team (team dashboards, creator
    NULL; feature `user_teams` ON). Audit `dashboard.transfer` per dashboard. Raises ApiError."""
    from netmon.api.errors import ApiError
    from netmon.services import audit
    from netmon.services.features import feature_error

    rows = (
        await session.execute(
            text("SELECT id, name FROM dashboards WHERE owner_user_id = :u ORDER BY id FOR UPDATE"),
            {"u": user.id},
        )
    ).all()
    if not rows:
        return
    if choice is None:
        raise ApiError(
            409,
            "user_has_dashboards",
            f"The user owns {len(rows)} dashboards: delete them or give them to someone",
            [{"count": len(rows)}],
        )
    if choice == "delete":
        return

    def invalid(field: str, msg: str) -> ApiError:
        return ApiError(
            422,
            "validation_error",
            msg,
            [{"loc": ["query", field], "msg": msg, "code": "invalid_value"}],
        )

    if (to_user_id is None) == (to_team_id is None):
        raise invalid("to_user_id", "give exactly one of to_user_id and to_team_id")
    if to_user_id is not None:
        target = (
            await session.execute(
                text("SELECT id, username FROM users WHERE id = :i"), {"i": to_user_id}
            )
        ).first()
        if target is None or target.id == user.id:
            raise invalid("to_user_id", "no such user")
        await session.execute(
            text(
                "UPDATE dashboards SET owner_user_id = :t, updated_at = now() "
                "WHERE owner_user_id = :u"
            ),
            {"t": target.id, "u": user.id},
        )
        to = {"kind": "user", "id": target.id, "name": target.username}
    else:
        if not bool(rt.features.enabled("user_teams")):
            raise feature_error("user_teams")
        team = (
            await session.execute(
                text("SELECT id, name FROM teams WHERE id = :i"), {"i": to_team_id}
            )
        ).first()
        if team is None:
            raise invalid("to_team_id", "no such team")
        await session.execute(
            text(
                "UPDATE dashboards SET owner_user_id = NULL, team_id = :t, created_by = NULL, "
                "team_can_edit = false, updated_at = now() WHERE owner_user_id = :u"
            ),
            {"t": team.id, "u": user.id},
        )
        to = {"kind": "team", "id": team.id, "name": team.name}
    src = {"kind": "user", "id": user.id, "name": user.username}
    for r in rows:
        await audit.record(
            session,
            actx,
            "dashboard.transfer",
            audit.entity("dashboard", r.id, r.name),
            {"owner": [src, to]},
        )
