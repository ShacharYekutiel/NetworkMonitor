"""[infra-S5] S5-04 the SQL Server excess-rights check (architecture § IT.10.7; S1 decision 4).
Collector code: no database. `check(session) -> report` is the reader of B2's session hook
(`infra/privileges/check.sql_checker`); the connection test and the bind preview call it too.

Reads only, statements fixed in code (each passes the checker before it is sent, like a catalog
statement):
1. `IS_SRVROLEMEMBER` for the fixed server roles → excess `server role <role>`;
2. `fn_my_permissions(NULL, 'SERVER')` → excess `server permission <name>` outside the read set;
3. the online databases the login can open (`HAS_DBACCESS`), then per database, in batches of
   `infra_sql_privilege_db_batch` (one connection per batch, our `USE [db]` between databases):
   `IS_ROLEMEMBER` of the writing database roles → `<db>: role <role>`, and
   `fn_my_permissions(NULL, 'DATABASE')` outside the read set → `<db>: <permission>`; in
   `msdb`, `IS_ROLEMEMBER` of the SQL Agent roles → the information note `agent_own_jobs` (owner
   item 58, provisional default b: such a login can also create its own Agent jobs, which run
   with its own rights; never an excess, never a block; msdb skipped by item 40 → no note).
Server reads refused → `unknown` (method `none`; a warning, never a block). A database whose
reads are refused (or whose name cannot be quoted by our `USE`) gets a note, never an excess.
Databases matched by the owner item 40 rule `infra_sql_privilege_skip_dbs` (RE2, "" = none) are
not entered at all; the report notes only their count (`databases_skipped: N`).

**Read sets** (IT.10.7 plus every `VIEW …` permission: they grant visibility only, and SQL
Server grants some to `public` by default — `VIEW ANY COLUMN ENCRYPTION KEY DEFINITION` /
`VIEW ANY COLUMN MASTER KEY DEFINITION` in every database since 2016 — and splits others in 2022
(`VIEW SERVER PERFORMANCE STATE`, `VIEW ANY SECURITY DEFINITION`, `VIEW DATABASE PERFORMANCE
STATE` …). Without that, every login would show excess rights.)

Report: `{state: read_only | excess | unknown, method: sql_permissions | none, excess:
[{privilege, entities: [], more: 0}], digest, notes, checked_at, detail?}`; digest = SHA-256 of
the sorted entries, newline-joined (the S1 / S2 / S3 rule)."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from netmon.infra.kinds import sql_query
from netmon.infra.privileges.entries import EntryTexts
from netmon.infra.sql.client import SqlError

METHOD = "sql_permissions"
SERVER_ROLES = (
    "sysadmin", "serveradmin", "securityadmin", "setupadmin", "processadmin", "diskadmin",
    "dbcreator", "bulkadmin",
)  # fmt: skip
SERVER_READ_SET = frozenset(
    {
        "CONNECT SQL", "VIEW SERVER STATE", "VIEW SERVER PERFORMANCE STATE",
        "VIEW SERVER SECURITY STATE", "VIEW ANY DEFINITION", "VIEW ANY DATABASE",
        "CONNECT ANY DATABASE",
    }
)  # fmt: skip
DB_ROLES = ("db_owner", "db_ddladmin", "db_datawriter", "db_securityadmin", "db_accessadmin")
DB_READ_SET = frozenset({"CONNECT", "SELECT", "VIEW DATABASE STATE", "VIEW DEFINITION", "SHOWPLAN"})
DEFAULT_DB_BATCH = 100
# owner item 58: msdb's SQL Agent roles. Each includes SQLAgentUserRole, which lets the login
# create and run its own Agent jobs (they run with the login's own rights). Never an excess
# entry, never blocking: the information note `NOTE_AGENT_JOBS`.
AGENT_ROLES = ("SQLAgentUserRole", "SQLAgentReaderRole", "SQLAgentOperatorRole")
AGENT_DB = "msdb"
NOTE_AGENT_JOBS = "agent_own_jobs"
# every excess entry this check writes, en / he (role, permission and database names are data).
# Role / permission slots are SQL Server identifiers in upper / lower case words: a database
# whose name looks like "server role x" still reads as a database entry.
ENTRIES = EntryTexts(
    {
        "server_role": {"en": "server role {role}", "he": "תפקיד שרת {role}"},
        "server_permission": {
            "en": "server permission {permission}",
            "he": "הרשאת שרת {permission}",
        },
        "db_role": {"en": "{db}: role {role}", "he": "{db}: תפקיד מסד נתונים {role}"},
        "db_permission": {"en": "{db}: {permission}", "he": "{db}: הרשאה {permission}"},
    },
    slots={"role": r"\w+", "permission": r"[A-Z][A-Z0-9_ ]*", "db": r".+"},
)
DEFAULT_INTERVAL_S = 86_400.0  # infra_sql_privilege_check_interval_s

# the statements (fixed in code; the stub's catalog keys them by these ids)
STATEMENTS: dict[str, str] = {
    "server_roles": (
        "SELECT r.role AS role, IS_SRVROLEMEMBER(r.role) AS is_member FROM (VALUES "
        + ", ".join(f"('{r}')" for r in SERVER_ROLES)
        + ") AS r(role)"
    ),
    "server_permissions": "SELECT permission_name FROM fn_my_permissions(NULL, 'SERVER')",
    "privilege_databases": (
        "SELECT name FROM sys.databases WHERE state_desc = 'ONLINE' AND HAS_DBACCESS(name) = 1 "
        "ORDER BY database_id"
    ),
    "db_roles": (
        "SELECT DB_NAME() AS database_name, "
        + ", ".join(f"IS_ROLEMEMBER('{r}') AS {r}" for r in DB_ROLES)
    ),
    "db_permissions": (
        "SELECT DB_NAME() AS database_name, permission_name "
        "FROM fn_my_permissions(NULL, 'DATABASE')"
    ),
    # owner item 58 (provisional default b): in msdb only, the SQL Agent roles (IS_ROLEMEMBER
    # follows nesting: SQLAgentOperatorRole ⊃ SQLAgentReaderRole ⊃ SQLAgentUserRole)
    "agent_roles": (
        "SELECT DB_NAME() AS database_name, "
        + ", ".join(f"IS_ROLEMEMBER('{r}') AS {r}" for r in AGENT_ROLES)
    ),
}
# error numbers that mean "not allowed to read this"
UNREADABLE_NUMBERS = frozenset({229, 230, 262, 297, 300, 916, 15247, 4060, 911})


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def digest(entries: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(sorted(entries)).encode()).hexdigest()


def is_read_permission(name: str, read_set: frozenset[str]) -> bool:
    n = " ".join(str(name).upper().split())
    return n in read_set or n.startswith("VIEW ")


def _true(v: Any) -> bool:
    return v is True or (isinstance(v, int) and not isinstance(v, bool) and v == 1)


# ------------------------------------------------------------------ pure classification
def server_entries(
    roles: Iterable[Mapping[str, Any]], permissions: Iterable[Mapping[str, Any]]
) -> list[str]:
    out = [
        ENTRIES.make("server_role", role=str(r.get("role")))
        for r in roles
        if _true(r.get("is_member"))
    ]
    out += [
        ENTRIES.make(
            "server_permission", permission=" ".join(str(p.get("permission_name")).upper().split())
        )
        for p in permissions
        if not is_read_permission(str(p.get("permission_name") or ""), SERVER_READ_SET)
    ]
    return sorted(set(out))


def database_entries(
    db: str, roles: Mapping[str, Any] | None, permissions: Iterable[Mapping[str, Any]]
) -> list[str]:
    out = [
        ENTRIES.make("db_role", db=db, role=r)
        for r in DB_ROLES
        if roles is not None and _true(roles.get(r))
    ]
    out += [
        ENTRIES.make(
            "db_permission",
            db=db,
            permission=" ".join(str(p.get("permission_name")).upper().split()),
        )
        for p in permissions
        if not is_read_permission(str(p.get("permission_name") or ""), DB_READ_SET)
    ]
    return sorted(set(out))


def batches(databases: list[str], size: int) -> list[list[str]]:
    """The per-connection call plan: databases in order, `size` per connection."""
    n = max(1, int(size or DEFAULT_DB_BATCH))
    return [databases[i : i + n] for i in range(0, len(databases), n)]


def quotable(db: str) -> bool:
    try:
        sql_query.database_name(db)
    except ValueError:
        return False
    return True


def report(
    entries: list[str] | None, notes: Iterable[str] = (), detail: str | None = None
) -> dict[str, Any]:
    """`entries` None = the server reads were refused (unknown)."""
    if entries is None:
        return {"state": "unknown", "method": "none", "excess": [], "digest": None,
                "checked_at": _now(), "notes": sorted(set(notes)),
                "detail": detail or "the login's rights could not be read"}  # fmt: skip
    unique = sorted(set(entries))
    excess = [{"privilege": e, "entities": [], "more": 0} for e in unique]
    rep: dict[str, Any] = {
        "state": "excess" if excess else "read_only",
        "method": METHOD,
        "excess": excess,
        "digest": digest(unique) if excess else None,
        "checked_at": _now(),
        "notes": sorted(set(notes)),
    }
    if detail:
        rep["detail"] = detail
    return rep


# ------------------------------------------------------------------ reading
def _rows(conn: Any, qid: str, login: str | None) -> list[dict[str, Any]]:
    from netmon.infra.sql import session as S

    text = STATEMENTS[qid]
    sql_query.check(text)  # as every statement: checked right before it is sent
    names, rows, _ = conn.query(text, 100_000, S.sanitizer(login))
    return [dict(zip(names, r, strict=False)) for r in rows]


def _unreadable(exc: SqlError) -> bool:
    return exc.number in UNREADABLE_NUMBERS


def _read_server(conn: Any, login: str | None, limits: Any) -> dict[str, Any]:
    from netmon.infra.sql import session as S

    conn.batch(S.settings_batch(limits), S.sanitizer(login))
    out: dict[str, Any] = {}
    try:
        out["roles"] = _rows(conn, "server_roles", login)
        out["permissions"] = _rows(conn, "server_permissions", login)
    except SqlError as exc:
        if not _unreadable(exc):
            raise
        out["roles"] = None
        return out
    try:
        out["databases"] = [str(r["name"]) for r in _rows(conn, "privilege_databases", login)]
    except SqlError as exc:
        if not _unreadable(exc):
            raise
        out["databases"] = None
    return out


def skip_databases(dbs: list[str], rule: str | None) -> tuple[list[str], int]:
    """Owner item 40 (`infra_sql_privilege_skip_dbs`): the databases the per-database rights
    check enters — those the RE2 rule (case-insensitive, searched in the name) does not match —
    and how many it skips. An empty rule (the default) skips none; a rule RE2 cannot compile
    (refused at save) skips none either. A skipped database gets no `USE` and no statement:
    excess rights inside it are not found."""
    from netmon.util import saferegex

    rx = saferegex.compile_safe(rule or None, ignorecase=True)
    if rx is None:
        return list(dbs), 0
    kept = [d for d in dbs if rx.search(d) is None]
    return kept, len(dbs) - len(kept)


def _read_databases(
    conn: Any, dbs: list[str], login: str | None, limits: Any, first: bool
) -> tuple[list[str], list[str]]:
    from netmon.infra.sql import session as S

    san = S.sanitizer(login)
    if not first:
        conn.batch(S.settings_batch(limits), san)
    entries: list[str] = []
    notes: list[str] = []
    for db in dbs:
        try:
            conn.batch(S.use_batch(db), san)
            roles = _rows(conn, "db_roles", login)
            perms = _rows(conn, "db_permissions", login)
        except SqlError as exc:
            if not _unreadable(exc):
                raise
            notes.append(f"database_unreadable: {db}")
            continue
        entries += database_entries(db, roles[0] if roles else None, perms)
        if db.lower() == AGENT_DB and _agent_member(conn, login):
            notes.append(NOTE_AGENT_JOBS)
    return entries, notes


def agent_note(rows: Iterable[Mapping[str, Any]]) -> bool:
    """Whether the `agent_roles` answer shows a SQL Agent role (any of `AGENT_ROLES`)."""
    return any(_true(r.get(role)) for r in rows for role in AGENT_ROLES)


def _agent_member(conn: Any, login: str | None) -> bool:
    """Owner item 58 (in msdb, after our `USE`): the login is in a SQL Agent role. A refused or
    failed read says nothing (no note): it is information only."""
    try:
        return agent_note(_rows(conn, "agent_roles", login))
    except SqlError:
        return False


async def check(sess: Any, key: Any = None) -> dict[str, Any]:
    """The report of the session's login on one target (`key`: a `session.TargetKey`, None = the
    credential's own instance); new connections, nothing stored. Kept on the session per target
    (`privilege_reports`): several instances on one device can grant the login differently."""
    from netmon.infra.sql import session as S

    key = S.CREDENTIAL if key is None else key
    rep = await _check(sess, key)
    reports = getattr(sess, "privilege_reports", None)
    if isinstance(reports, dict):
        reports[key] = rep
    return rep


async def check_targets(sess: Any, keys: list[Any]) -> dict[Any, dict[str, Any]]:
    """One report per target of a job (`SqlSession.target_keys(queries)`)."""
    return {k: await check(sess, k) for k in dict.fromkeys(keys)}


async def run_checker(sess: Any, key: Any = None) -> dict[str, Any]:
    """The registered `db` reader (`privileges.check.checker_for("db")`: this module's `check`,
    or a stand-in a test injects there) on one target; a stand-in takes the session only."""
    from netmon.infra.privileges import check as pcheck

    fn = pcheck.checker_for("db")
    if fn is check:
        return await check(sess, key)
    rep = await fn(sess)
    reports = getattr(sess, "privilege_reports", None)
    if isinstance(reports, dict):
        from netmon.infra.sql import session as S

        reports[S.CREDENTIAL if key is None else key] = rep
    return rep


async def maybe_check_targets(
    sess: Any, keys: list[Any], force: bool, interval_s: float
) -> dict[Any, tuple[dict[str, Any], bool]]:
    """Per target: (its latest report, whether a check ran now) — a check runs when forced,
    never done, or older than `interval_s` (the S1 rule, per instance)."""
    import time

    reports = getattr(sess, "privilege_reports", None)
    if not isinstance(reports, dict):  # a session without per-target state (a stand-in)
        reports = {}
        try:
            sess.privilege_reports = reports
        except AttributeError:
            pass
    at = getattr(sess, "privilege_checked", None)
    if not isinstance(at, dict):
        at = {}
        try:
            sess.privilege_checked = at
        except AttributeError:
            pass
    out: dict[Any, tuple[dict[str, Any], bool]] = {}
    for k in dict.fromkeys(keys):
        last, when = reports.get(k), at.get(k)
        now = time.monotonic()
        if not force and last is not None and when is not None and now - when < interval_s:
            out[k] = (last, False)
            continue
        rep = await run_checker(sess, k)
        reports[k] = rep
        at[k] = now
        out[k] = (rep, True)
    return out


async def _check(sess: Any, key: Any) -> dict[str, Any]:
    from netmon.infra.sql import client
    from netmon.infra.sql import session as S

    limits = getattr(sess, "limits", None) or S.SqlLimits()
    login = getattr(sess, "login", None)
    take = getattr(sess, "take_connection", None)  # a connection already open (the test's)

    async def new_conn() -> Any:
        return await sess.connect(None, key)

    try:
        conn = await (take(None, key) if take is not None else new_conn())
    except SqlError as exc:
        return report(None, detail=f"not checked: {S.error_text(exc)}")
    try:
        server = await client.in_thread(_read_server, conn, login, limits)
        if server.get("roles") is None:
            return report(None, detail="the server's role and permission views were refused")
        entries = server_entries(server["roles"], server["permissions"])
        notes: list[str] = []
        dbs = server.get("databases")
        if dbs is None:
            return report(entries, ["databases_unreadable"])
        dbs, skipped = skip_databases(dbs, getattr(limits, "privilege_skip_dbs", ""))
        if skipped:  # owner item 40: a count only, never the names
            notes.append(f"databases_skipped: {skipped}")
        notes += [f"database_not_checked: {d}" for d in dbs if not quotable(d)]
        plan = batches([d for d in dbs if quotable(d)], getattr(limits, "privilege_db_batch", 0))
        for i, part in enumerate(plan):
            c = conn if i == 0 else await new_conn()
            try:
                e, n = await client.in_thread(_read_databases, c, part, login, limits, i == 0)
            finally:
                if c is not conn:
                    await client.in_thread(c.close)
            entries += e
            notes += n
        return report(entries, notes)
    except SqlError as exc:
        return report(None, detail=f"not checked: {S.error_text(exc)}")
    finally:
        await client.in_thread(conn.close)
