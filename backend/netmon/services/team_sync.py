"""[teams-T] Directory membership refresh at sign-in (data-model § [teams-T] Membership refresh).

Only while feature `user_teams` is ON (one lookup: `ldap_teams_for_login` returns None while OFF,
and the directory code then issues no team search at all).

- LDAP / Kerberos: `refresh_ldap(conn, user_dn, teams, deadline)` runs inside
  `auth/ldap.py` `authenticate_sync` / `lookup_sync` on the **already open** service connection,
  within the sign-in deadline, after the role decision; its result rides on the
  `DirectoryUser` (`team_refresh`) and `write_ldap` stores it in the sign-in transaction
  (`api/auth.py` `_upsert_ldap_user`).
- OIDC: `write_oidc` after the claims were validated, in the same transaction as the user row.
- Directory test (`POST /api/teams/{id}/directory-test`) and the group resolution at save:
  `directory_test_sync` / `resolve_group_sync` (blocking; run through `Directory._run`).

A refresh never fails a sign-in: errors are logged (no secrets), the teams keep their members and
`last_directory_check_at` is not advanced.
"""

from __future__ import annotations

import logging
import struct
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger("netmon.teams")

FEATURE = "user_teams"


# ------------------------------------------------------------------ pure
@dataclass(frozen=True)
class LdapTeam:
    id: int
    dn: str
    sid: str | None = None


@dataclass
class LdapRefresh:
    """What one sign-in learned. `checked`: teams whose group resolved and was tested;
    `member`: ⊆ checked; `missing`: DN not found or SID changed; `sids`: SIDs read."""

    checked: set[int] = field(default_factory=set)
    member: set[int] = field(default_factory=set)
    missing: set[int] = field(default_factory=set)
    sids: dict[int, str] = field(default_factory=dict)
    error: str | None = None


def plan_sync(
    current: set[int], member: set[int], checked: set[int]
) -> tuple[set[int], set[int], set[int]]:
    """(add, remove, keep) of directory memberships. Only `checked` teams change: a team that was
    not tested in this sign-in (cap, rotation, suspended, deadline) keeps its members."""
    member = member & checked
    add = member - current
    remove = (current & checked) - member
    keep = current & member
    return add, remove, keep


def rotation(teams: list[LdapTeam], user_key: int, minute: int, cap: int) -> list[LdapTeam]:
    """At most `cap` teams in id order, starting at (user_key + minute) mod n, wrapping, so all
    teams are reached over successive sign-ins."""
    ordered = sorted(teams, key=lambda t: t.id)
    n = len(ordered)
    if n <= cap:
        return ordered
    start = (user_key + minute) % n
    return [ordered[(start + i) % n] for i in range(cap)]


def sid_to_str(raw: bytes | None) -> str | None:
    """Binary objectSid → `S-1-5-21-…`."""
    if not raw or len(raw) < 8:
        return None
    revision, count = raw[0], raw[1]
    if len(raw) < 8 + 4 * count:
        return None
    authority = int.from_bytes(raw[2:8], "big")
    subs = struct.unpack("<" + "I" * count, raw[8 : 8 + 4 * count])
    return "S-" + "-".join(str(x) for x in (revision, authority, *subs))


def oidc_members(
    teams: list[tuple[int, str]], claims: dict[str, Any], role_source: str
) -> tuple[set[int] | None, bool]:
    """(team ids the claims make the user a member of, overage). `groups`: case-insensitive;
    `roles` (app roles): exact. Group overage → (None, True): no change."""
    if role_source == "groups":
        names = claims.get("_claim_names")
        if isinstance(names, dict) and "groups" in names:
            return None, True
        values = claims.get("groups")
        have = {str(v).lower() for v in values} if isinstance(values, list) else set()
        return {tid for tid, ref in teams if ref.lower() in have}, False
    values = claims.get("roles")
    have = {str(v) for v in values} if isinstance(values, list) else set()
    return {tid for tid, ref in teams if ref in have}, False


# ------------------------------------------------------------------ LDAP (blocking)
def resolve_group(conn: Any, dn: str) -> tuple[bool, str | None]:
    """(found, SID) of a group DN on an open service connection (raises the connection's
    unavailable error)."""
    from netmon.auth.ldap import _raw_first_bytes

    entries, code = conn.search(dn, "(objectClass=*)", "base", ["objectSid"])
    if not entries or code == 32:
        return False, None
    return True, sid_to_str(_raw_first_bytes(entries[0]["raw"], "objectSid"))


def refresh_ldap(conn: Any, user_dn: str, teams: list[LdapTeam], deadline: float) -> LdapRefresh:
    """The nested-membership test of each team on the sign-in's own connection and deadline.
    Any directory error discards the whole result (`error` set)."""
    from netmon.auth.ldap import _in_group

    out = LdapRefresh()
    try:
        for t in teams:
            if time.monotonic() >= deadline:
                break
            found, sid = resolve_group(conn, t.dn)
            if not found or (t.sid and sid and sid != t.sid):
                out.missing.add(t.id)
                continue
            if sid:
                out.sids[t.id] = sid
            out.checked.add(t.id)
            if _in_group(conn, user_dn, t.dn):
                out.member.add(t.id)
    except Exception as exc:  # noqa: BLE001 - a refresh never fails a sign-in
        log.warning("Team membership refresh failed: %s", type(exc).__name__)
        return LdapRefresh(error=type(exc).__name__)
    return out


def resolve_group_sync(cfg: Any, dn: str, deadline: float, last_good: Any = None) -> dict:
    """Group resolution at save: {"available", "found", "sid"}."""
    from netmon.auth.ldap import _connect_service, _Unavailable, resolve_targets

    targets, _ = resolve_targets(cfg)
    try:
        conn = _connect_service(cfg, targets, deadline, [], last_good)
    except _Unavailable:
        return {"available": False, "found": False, "sid": None}
    try:
        found, sid = resolve_group(conn, dn)
        return {"available": True, "found": found, "sid": sid}
    except _Unavailable:
        return {"available": False, "found": False, "sid": None}
    finally:
        conn.close()


def directory_test_sync(cfg: Any, username: str, team: LdapTeam, deadline: float) -> dict:
    """`POST /api/teams/{id}/directory-test` for an LDAP team: the same nested test as at login,
    with the bind account."""
    from netmon.auth import ldap_pure
    from netmon.auth.ldap import (
        _connect_service,
        _find_user,
        _in_group,
        _Unavailable,
        resolve_targets,
    )

    out: dict[str, Any] = {
        "member": False,
        "user_found": False,
        "group_found": False,
        "detail": "",
        "available": True,
        "sid": None,
    }
    name = ldap_pure.parse_login(username, cfg.domain, cfg.netbios_domain)
    targets, _ = resolve_targets(cfg)
    try:
        conn = _connect_service(cfg, targets, deadline, [], None)
    except _Unavailable as exc:
        return {**out, "available": False, "detail": f"directory not available: {exc}"[:300]}
    try:
        found, sid = resolve_group(conn, team.dn)
        out["group_found"], out["sid"] = found, sid
        if found and team.sid and sid and sid != team.sid:
            out["group_found"] = False
            out["detail"] = "the group was replaced (its SID changed): re-save the team"
        user = _find_user(conn, cfg, name, []) if name is not None else "unknown_user"
        if not isinstance(user, str):
            out["user_found"] = True
            if out["group_found"]:
                out["member"] = _in_group(conn, user.dn, team.dn)
        if not out["detail"]:
            if not out["group_found"]:
                out["detail"] = "group not found"
            elif not out["user_found"]:
                out["detail"] = "user not found"
            elif out["member"]:
                out["detail"] = f"member of {team.dn} (direct or nested)"
            else:
                out["detail"] = f"not a member of {team.dn}"
        return out
    except _Unavailable as exc:
        return {**out, "available": False, "detail": f"directory not available: {exc}"[:300]}
    finally:
        conn.close()


# ------------------------------------------------------------------ database (async)
async def feature_on(rt: Any) -> bool:
    features = getattr(rt, "features", None)
    return bool(features is not None and features.enabled(FEATURE))


async def ldap_teams_for_login(
    rt: Any, session: AsyncSession, sam: str | None, now: datetime
) -> list[LdapTeam] | None:
    """The LDAP teams one sign-in tests (cap + rotation), or None while the feature is OFF (or
    when they cannot be read: the sign-in goes on without a refresh)."""
    if not await feature_on(rt):
        return None
    try:
        return await _ldap_teams(session, sam, now)
    except Exception:  # noqa: BLE001 - a refresh never fails a sign-in
        log.exception("Reading the LDAP teams for the sign-in failed")
        return None


async def _ldap_teams(session: AsyncSession, sam: str | None, now: datetime) -> list[LdapTeam]:
    from netmon.services import settings as settings_svc

    rows = await session.execute(
        text(
            "SELECT id, directory_ref, directory_sid FROM teams WHERE source = 'ldap' "
            "AND NOT directory_missing AND directory_ref IS NOT NULL ORDER BY id"
        )
    )
    teams = [LdapTeam(int(r[0]), str(r[1]), r[2]) for r in rows]
    if not teams:
        return []
    uid = 0
    if sam:
        found = await session.execute(
            text("SELECT id FROM users WHERE lower(username) = :s AND source = 'ldap'"),
            {"s": sam.lower()},
        )
        uid = int(found.scalar() or 0)
    cap = int(await settings_svc.get(session, "teams_ldap_max_groups_per_login"))
    return rotation(teams, uid, int(now.timestamp() // 60), cap)


async def _apply(
    session: AsyncSession,
    actor: Any,
    user: Any,
    source: str,
    member: set[int],
    checked: set[int],
    now: datetime,
) -> tuple[set[int], set[int]]:
    from netmon.services import audit

    current = {
        int(r[0])
        for r in await session.execute(
            text(
                "SELECT m.team_id FROM team_members m JOIN teams t ON t.id = m.team_id "
                "WHERE m.user_id = :u AND t.source = :s AND m.origin = 'directory'"
            ),
            {"u": user.id, "s": source},
        )
    }
    add, remove, keep = plan_sync(current, member, checked)
    for tid in sorted(add):
        await session.execute(
            text(
                "INSERT INTO team_members (team_id, user_id, origin, synced_at) "
                "VALUES (:t, :u, 'directory', :n) ON CONFLICT (team_id, user_id) "
                "DO UPDATE SET synced_at = EXCLUDED.synced_at"
            ),
            {"t": tid, "u": user.id, "n": now},
        )
    if remove:
        await session.execute(
            text(
                "DELETE FROM team_members WHERE user_id = :u AND origin = 'directory' "
                "AND team_id = ANY(:ids)"
            ),
            {"u": user.id, "ids": sorted(remove)},
        )
    if keep:
        await session.execute(
            text(
                "UPDATE team_members SET synced_at = :n WHERE user_id = :u AND team_id = ANY(:ids)"
            ),
            {"u": user.id, "ids": sorted(keep), "n": now},
        )
    if add or remove:
        await audit.record(
            session,
            actor,
            "team.member_sync",
            audit.entity("user", user.id, user.username),
            {"added": sorted(add), "removed": sorted(remove)},
            source=source,
        )
    return add, remove


async def write_ldap(session: AsyncSession, actor: Any, user: Any, du: Any, now: datetime) -> None:
    """Store an LDAP / Kerberos sign-in's refresh (no-op when none ran or it failed)."""
    r: LdapRefresh | None = getattr(du, "team_refresh", None)
    if r is None or r.error is not None:
        return
    try:
        async with session.begin_nested():
            await _apply(session, actor, user, "ldap", r.member, r.checked, now)
            for tid in sorted(r.checked):
                await session.execute(
                    text(
                        "UPDATE teams SET last_directory_check_at = :n, "
                        "directory_sid = COALESCE(directory_sid, :sid) WHERE id = :t"
                    ),
                    {"n": now, "sid": r.sids.get(tid), "t": tid},
                )
            if r.missing:
                await session.execute(
                    text(
                        "UPDATE teams SET directory_missing = true, last_directory_check_at = :n "
                        "WHERE id = ANY(:ids) AND NOT directory_missing"
                    ),
                    {"n": now, "ids": sorted(r.missing)},
                )
    except Exception:  # noqa: BLE001 - never fails the sign-in
        log.exception("Storing the team membership refresh failed")


async def write_oidc(
    session: AsyncSession, rt: Any, actor: Any, user: Any, claims: dict[str, Any], now: datetime
) -> None:
    """OIDC: `source = 'oidc'` teams whose `directory_ref` is in the configured claim."""
    if not await feature_on(rt):
        return
    from netmon.services import audit, settings_p3c

    try:
        async with session.begin_nested():
            cfg = await settings_p3c.get(session, "oidc")
            role_source = str(cfg.get("role_source") or "app_roles")
            rows = await session.execute(
                text(
                    "SELECT id, directory_ref FROM teams WHERE source = 'oidc' "
                    "AND directory_ref IS NOT NULL ORDER BY id"
                )
            )
            teams = [(int(r[0]), str(r[1])) for r in rows]
            member, overage = oidc_members(teams, claims, role_source)
            if overage or member is None:
                await audit.record(
                    session,
                    actor,
                    "team.member_sync",
                    audit.entity("user", user.id, user.username),
                    {"overage": True},
                    source="oidc",
                )
                return
            checked = {tid for tid, _ in teams}
            await _apply(session, actor, user, "oidc", member, checked, now)
            if checked:
                await session.execute(
                    text("UPDATE teams SET last_directory_check_at = :n WHERE id = ANY(:ids)"),
                    {"n": now, "ids": sorted(checked)},
                )
    except Exception:  # noqa: BLE001 - never fails the sign-in
        log.exception("Storing the OIDC team membership refresh failed")


# ------------------------------------------------------------------ API helpers (async)
async def _ldap_cfg(rt: Any, session: AsyncSession) -> Any:
    from netmon.auth import ldap_config
    from netmon.services import settings as settings_svc

    cfg = ldap_config.to_config(await settings_svc.get(session, "ldap"), rt.secret_key)
    if cfg.bind_password_unreadable or not cfg.bind_password:
        return None
    return cfg


async def resolve_on_save(directory: Any, rt: Any, session: AsyncSession, dn: str) -> dict:
    """Group resolution when an LDAP team is saved: {"available", "found", "sid"}. Without a
    usable directory configuration nothing is known (`available` false)."""
    cfg = await _ldap_cfg(rt, session)
    if cfg is None:
        return {"available": False, "found": False, "sid": None}
    try:
        return await directory._run(  # noqa: SLF001 - the process-wide AD thread pool
            cfg.budget_s, lambda dl: resolve_group_sync(cfg, dn, dl, directory.last_good)
        )
    except Exception:  # noqa: BLE001
        log.warning("Resolving a team's directory group failed")
        return {"available": False, "found": False, "sid": None}


async def directory_test(
    directory: Any, rt: Any, session: AsyncSession, team: LdapTeam, username: str
) -> dict | None:
    """None when no directory configuration is usable."""
    cfg = await _ldap_cfg(rt, session)
    if cfg is None:
        return None
    try:
        return await directory._run(  # noqa: SLF001
            cfg.budget_s, lambda dl: directory_test_sync(cfg, username, team, dl)
        )
    except TimeoutError:
        return {"available": False, "detail": "no answer in time"}
