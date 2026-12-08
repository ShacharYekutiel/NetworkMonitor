"""[infra-S5] S5-01 kind `sql_query` (R2; user-authorable only behind `infra_user_sql_allowed`,
OFF; source `db`; architecture § IT.10.2, IT.10.5, IT.10.6).

Fields:
- `engine`: `"mssql"` (the only engine of S5);
- `database`: an identifier (1–128 characters; no brackets, quotes, `;` or control characters),
  `{param: key}` (a string param, checked the same way at run time) or null (the login's
  default database). Never interpolated into a statement: the session switches the context with
  its own quoted `USE [x]`;
- `statement`: plain SQL text (shipped files, or user files while the switch is ON). It passes
  `sqlcheck.check_statement(..., ("mssql",))` at load and **again right before it is sent**
  (`prepare`). The only substitution is a typed numeric param written `{param: key}` (an
  integer / number param, rendered by our code; never inside a literal, an identifier or a
  comment). Statements reading other sessions' SQL text (`sys.dm_exec_sql_text`,
  `sys.dm_exec_input_buffer`, `sql_handle` …) are refused in every file (NL-3);
- `columns`: `{<row field>: <result column name>}` (1–32) — the rows carry exactly these
  fields;
- `max_rows?`: 1–1 000 000, also capped by `infra_query_max_rows`.
- [S5-04] `instance?` / `port?`: the SQL Server instance this query reads (a name or a string
  `{param: key}`; a port 1–65535 or an integer `{param: key}`; null = the credential's). Several
  instances on one device are bound separately: each binding's queries name their own instance,
  and the session keeps one target (and one privilege report) per (instance, port).

`describe` never shows a literal (NL-3): literals and numbers become `?`.

Collector code: no database; the driver is imported only by `netmon.infra.sql.client`."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

from netmon.infra import sqlcheck
from netmon.infra.collector.interface import ExecCtx, QueryResult, ResolvedQuery
from netmon.infra.kinds.base import (
    PARAM_KEY_RE,
    KindFieldError,
    ValidatedFields,
    field_name,
    int_in,
    is_int,
    join,
    known_keys,
    mapping,
    param_ref,
    text,
)

SOURCE = "db"
ENGINES = ("mssql",)
DIALECT = {"mssql": "mssql"}
KEYS = ("engine", "database", "statement", "columns", "max_rows", "instance", "port", "cursor")
INSTANCE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#-]{0,127}$")  # never interpolated anywhere
MAX_COLUMNS = 32
MAX_ROWS = 1_000_000  # the range of infra_query_max_rows
DATABASE_MAX = 128  # sysname
COLUMN_NAME_MAX = 128
NUMERIC_TYPES = ("integer", "number")
DESCRIBE_CHARS = 60

# a typed numeric param in the statement text
PLACEHOLDER_RE = re.compile(r"\{\s*param\s*:\s*([^{}\s]*)\s*\}")
# anything an identifier we quote ourselves (`USE [x]`) must never contain
_DB_BAD = re.compile(r"[\[\]'\";\x00-\x1f\x7f]")
# NL-3 (architecture § IT.10.6): no shipped or user query reads another session's SQL text
SQL_TEXT_SOURCES = frozenset(
    {
        "dm_exec_sql_text",
        "dm_exec_input_buffer",
        "dm_exec_query_plan",
        "dm_exec_text_query_plan",
        "dm_exec_query_statistics_xml",
        "sql_handle",
        "plan_handle",
        "most_recent_sql_handle",
        "event_info",
        "fn_get_sql",
    }
)


# ------------------------------------------------------------------ statement checks
def _placeholders(statement: str) -> list[re.Match[str]]:
    return list(PLACEHOLDER_RE.finditer(statement))


def _neutral(statement: str) -> str:
    """The statement with each placeholder replaced by `0` (what the checker sees at load)."""
    return PLACEHOLDER_RE.sub("0", statement)


def _refuse_text_sources(tokens: list[sqlcheck.Token]) -> None:
    for t in tokens:
        if t.kind in ("word", "qident") and t.text.lower() in SQL_TEXT_SOURCES:
            raise sqlcheck.SqlCheckError(
                f"SQL statement refused: reads the SQL text of other sessions ({t.text})"
            )


def check(statement: str, engine: str = "mssql") -> None:
    """The checker of IT.10.5 (2) over a statement exactly as it is sent; raises
    `sqlcheck.SqlCheckError` with the checker's message."""
    dialect = DIALECT[engine]
    sqlcheck.check_statement(statement, (dialect,))
    _refuse_text_sources(sqlcheck.tokenize(statement, dialect))


def _check_placeholders(statement: str, path: str, engine: str) -> tuple[str, ...]:
    """Placeholder keys, each standing where a number may (not in a literal, a quoted
    identifier or a comment: the `{` must be a token of the statement)."""
    found = _placeholders(statement)
    if not found:
        return ()
    try:
        tokens = sqlcheck.tokenize(statement, DIALECT[engine])
    except sqlcheck.SqlCheckError as exc:
        raise KindFieldError(path, str(exc)) from None
    braces = {t.pos for t in tokens if t.kind == "punct" and t.text == "{"}
    keys: list[str] = []
    for m in found:
        key = m.group(1)
        if not PARAM_KEY_RE.match(key):
            raise KindFieldError(path, f"invalid value: invalid parameter name: {key}")
        if m.start() not in braces:
            raise KindFieldError(
                path, "invalid value: {param: key} only where a number stands in the statement"
            )
        keys.append(key)
    return tuple(dict.fromkeys(keys))


def _number_text(v: Any) -> str | None:
    if is_int(v):
        return str(int(v))
    if isinstance(v, float) and math.isfinite(v):
        return repr(v)
    return None


def render(fields: Mapping[str, Any]) -> str:
    """The statement with its numeric params rendered by our code. Raises
    `sqlcheck.SqlCheckError` for a value that is not a finite number (never sent)."""
    statement = str(fields.get("statement") or "")
    values = fields.get("numeric_params") or {}

    def one(m: re.Match[str]) -> str:
        key = m.group(1)
        out = _number_text(values.get(key)) if isinstance(values, Mapping) else None
        if out is None:
            raise sqlcheck.SqlCheckError(f"SQL statement refused: parameter {key} is not a number")
        return out

    return PLACEHOLDER_RE.sub(one, statement)


def target_of(fields: Mapping[str, Any]) -> tuple[str | None, int | None]:
    """(instance, port) a query names after its params are substituted (None: the
    credential's). An empty instance (a param left empty) is the default instance's."""
    inst = fields.get("instance")
    port = fields.get("port")
    i = inst if isinstance(inst, str) and INSTANCE_RE.match(inst) else None
    p = port if is_int(port) and 1 <= int(port) <= 65535 else None
    return i, (int(p) if p is not None else None)


def database_name(v: Any) -> str | None:
    """The database to switch to (None = the login's default); raises ValueError otherwise."""
    if v is None:
        return None
    if not isinstance(v, str) or not 1 <= len(v) <= DATABASE_MAX or _DB_BAD.search(v):
        raise ValueError("invalid database name")
    if v != v.strip():
        raise ValueError("invalid database name")
    return v


def prepare(fields: Mapping[str, Any]) -> str:
    """IT.10.5 (2): the exact text to send, checked now. Raises `sqlcheck.SqlCheckError`."""
    engine = str(fields.get("engine") or "mssql")
    if engine not in ENGINES:
        raise sqlcheck.SqlCheckError(f"SQL statement refused: unknown engine {engine}")
    statement = render(fields)
    check(statement, engine)
    return statement


# ------------------------------------------------------------------ the kind
def _columns(v: Any, path: str) -> dict[str, str]:
    d = mapping(v, path)
    if not 1 <= len(d) <= MAX_COLUMNS:
        raise KindFieldError(path, f"invalid value: must map 1-{MAX_COLUMNS} row fields")
    out: dict[str, str] = {}
    for k, col in d.items():
        p = join(path, str(k))
        name = field_name(k, p)
        out[name] = text(col, p, 1, COLUMN_NAME_MAX)
    return out


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    if "cursor" in d:
        raise KindFieldError(join(path, "cursor"), "invalid value: sql_query has no cursor yet")
    for k in ("engine", "statement", "columns"):
        if k not in d:
            raise KindFieldError(path, f"missing key: {k}")
    engine = d["engine"]
    if engine not in ENGINES:
        raise KindFieldError(join(path, "engine"), f"invalid value: must be one of {ENGINES}")
    param_fields: list[tuple[str, str, tuple[str, ...]]] = []
    # database
    db = d.get("database")
    ref = param_ref(db)
    if ref is not None:
        if not PARAM_KEY_RE.match(ref):
            raise KindFieldError(
                join(path, "database"), f"invalid value: invalid parameter name: {ref}"
            )
        param_fields.append(("database", ref, ("string",)))
        db = {"param": ref}
    elif db is not None:
        try:
            db = database_name(db)
        except ValueError:
            raise KindFieldError(
                join(path, "database"),
                f"invalid value: a database name of 1-{DATABASE_MAX} characters without "
                "brackets, quotes, ';' or control characters",
            ) from None
    # statement: the checker's message is the load error
    spath = join(path, "statement")
    if not isinstance(d["statement"], str):
        raise KindFieldError(spath, "invalid value: must be a string")
    statement = d["statement"].strip()
    if not statement:
        raise KindFieldError(spath, "invalid value: must not be empty")
    keys = _check_placeholders(statement, spath, engine)
    try:
        check(_neutral(statement), engine)
    except sqlcheck.SqlCheckError as exc:
        raise KindFieldError(spath, str(exc)) from None
    numeric = {k: {"param": k} for k in keys}
    param_fields.extend((f"numeric_params.{k}", k, NUMERIC_TYPES) for k in keys)
    instance = d.get("instance")
    iref = param_ref(instance)
    if iref is not None:
        if not PARAM_KEY_RE.match(iref):
            raise KindFieldError(
                join(path, "instance"), f"invalid value: invalid parameter name: {iref}"
            )
        param_fields.append(("instance", iref, ("string",)))
        instance = {"param": iref}
    elif instance is not None and (
        not isinstance(instance, str) or not INSTANCE_RE.match(instance)
    ):
        raise KindFieldError(
            join(path, "instance"), "invalid value: not a SQL Server instance name"
        )
    port = d.get("port")
    pref = param_ref(port)
    if pref is not None:
        if not PARAM_KEY_RE.match(pref):
            raise KindFieldError(
                join(path, "port"), f"invalid value: invalid parameter name: {pref}"
            )
        param_fields.append(("port", pref, ("integer",)))
        port = {"param": pref}
    elif port is not None:
        port = int_in(port, join(path, "port"), 1, 65535)
    columns = _columns(d["columns"], join(path, "columns"))
    max_rows = d.get("max_rows")
    if max_rows is not None:
        max_rows = int_in(max_rows, join(path, "max_rows"), 1, MAX_ROWS)
    return ValidatedFields(
        fields={
            "engine": engine,
            "database": db,
            "statement": statement,
            "numeric_params": numeric,
            "columns": columns,
            "max_rows": max_rows,
            "instance": instance,
            "port": port,
        },
        row_fields=tuple(columns),
        params_used=tuple(dict.fromkeys(k for _p, k, _t in param_fields)),
        param_fields=tuple(param_fields),
    )


async def execute(session: Any, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    from netmon.infra.sql import session as sql_session

    return await sql_session.run_query(session, q, ctx)


def session_factory() -> Any:
    from netmon.infra.sql.session import SqlSession

    return SqlSession()


def installed() -> bool:
    from netmon.infra.sql import client

    return client.installed()


# ------------------------------------------------------------------ describe / grant (NL-3)
_TIGHT_BEFORE = frozenset(",.)")
_TIGHT_AFTER = frozenset(".(")


def masked(statement: str, engine: str = "mssql") -> str:
    """The statement as tokens, every string literal and number replaced by `?` and comments
    dropped (what a summary, a log or an audit value may show)."""
    try:
        tokens = sqlcheck.tokenize(_neutral(statement), DIALECT.get(engine, "mssql"))
    except sqlcheck.SqlCheckError:
        return "?"
    out: list[str] = []
    prev = ""
    for i, t in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if t.kind == "word" and t.text.upper() == "N" and nxt is not None and nxt.kind == "string":
            if nxt.pos == t.pos + 1:
                continue  # N'…' — the literal follows
        if t.kind in ("string", "number"):
            piece = "?"
        elif t.kind == "qident":
            piece = "[" + t.text + "]"  # the tokeniser keeps the inner text as written
        else:
            piece = t.text
        if out and not (piece in _TIGHT_BEFORE or prev in _TIGHT_AFTER):
            out.append(" ")
        out.append(piece)
        prev = piece
    return "".join(out)


def describe(fields: Mapping[str, Any]) -> str:
    """`SQL (mssql) [db] — SELECT name, state_desc FROM sys.databases WHERE x = ? …`. The query
    id is the summary line's own `query_id` (the kind sees only its fields)."""
    engine = str(fields.get("engine") or "mssql")
    db = fields.get("database")
    where = ""
    if isinstance(db, str):
        where = f" [{db}]"
    elif param_ref(db) is not None:
        where = f" [{{param: {param_ref(db)}}}]"
    m = masked(str(fields.get("statement") or ""), engine)
    short = m if len(m) <= DESCRIBE_CHARS else m[:DESCRIBE_CHARS].rstrip() + " …"
    return f"SQL ({engine}){where} — {short}"


def _words(statement: str) -> set[str]:
    try:
        toks = sqlcheck.tokenize(_neutral(statement), "mssql")
    except sqlcheck.SqlCheckError:
        return set()
    return {t.text.lower() for t in toks if t.kind in ("word", "qident")}


def identifiers(statement: str) -> frozenset[str]:
    """The names a statement itself writes (words and `[quoted]` identifiers, lower case): a
    server error naming one of these tells the reader nothing the catalog statement does not."""
    return frozenset(_words(statement))


def objects(statement: str) -> list[str]:
    """The three-part names `<database>.<schema>.<object>` a statement reads (lower case, in
    order, once each; `db..object` reads schema `dbo`): the objects of another database, whose
    rights a DBA grants there (the `msdb` objects of the shipped SQL Server statements)."""
    try:
        toks = sqlcheck.tokenize(_neutral(statement), "mssql")
    except sqlcheck.SqlCheckError:
        return []
    ident = ("word", "qident")
    dot = ("punct", ".")
    out: list[str] = []
    for i, t in enumerate(toks):
        if t.kind not in ident or (i and toks[i - 1].text == "."):
            continue
        r = [(x.kind, x.text) for x in toks[i + 1 : i + 5]]
        if len(r) >= 4 and r[0] == dot and r[1][0] in ident and r[2] == dot and r[3][0] in ident:
            name = (t.text, r[1][1], r[3][1])
        elif len(r) >= 3 and r[0] == dot and r[1] == dot and r[2][0] in ident:
            name = (t.text, "dbo", r[2][1])
        else:
            continue
        full = ".".join(n.lower() for n in name)
        if full not in out:
            out.append(full)
    return out


# [infra-owner] the msdb read set of the shipped SQL Server statements (mssql_instance.yaml):
# `databases` reads dbo.backupset, `jobs` dbo.sysjobs + dbo.sysjobhistory. SQL Agent's msdb
# roles do not grant SELECT on these base tables (they read through sysjobs_view and the
# sp_help_job* procedures), so each needs its own GRANT (owner finding: error 229 on sysjobs).
MSDB_SELECT_OBJECTS = ("dbo.backupset", "dbo.sysjobs", "dbo.sysjobhistory")
# kept in the read-access set (owner item 58, decided b); no shipped statement needs it now
MSDB_AGENT_ROLE = "SQLAgentReaderRole"


def grant_text(fields: Mapping[str, Any]) -> dict[str, str]:
    """[IT-X8] The GRANTs a DBA runs for this statement (the setup guide's read set). `<login>`
    stands for the login of the device's database credential."""
    words = _words(str(fields.get("statement") or ""))
    server = ["GRANT VIEW SERVER STATE TO [<login>];", "GRANT VIEW ANY DEFINITION TO [<login>];"]
    db = fields.get("database")
    if db is not None or "msdb" in words:
        server.append("GRANT CONNECT ANY DATABASE TO [<login>];")
    msdb = ""
    if "msdb" in words:
        msdb = (
            " In msdb: CREATE USER [<login>] FOR LOGIN [<login>]; "
            f"ALTER ROLE {MSDB_AGENT_ROLE} ADD MEMBER [<login>]; "
            + " ".join(f"GRANT SELECT ON {o} TO [<login>];" for o in MSDB_SELECT_OBJECTS)
        )
    grants = " ".join(server)
    return {
        "en": "For this SQL Server query the login of the device's database credential (db) "
        f"needs read rights only: {grants}{msdb} Never sysadmin, db_owner or a write "
        "permission (see the SQL Server read-access guide).",
        "he": "עבור שאילתת SQL Server זו, ה-login של פרטי הגישה למסד הנתונים של ההתקן (db) "
        f"צריך הרשאות קריאה בלבד: {grants}{msdb} לעולם לא sysadmin, db_owner או הרשאת "
        "כתיבה (ראו את מדריך הרשאות הקריאה של SQL Server).",
    }


FIELD_INFO: tuple[dict[str, Any], ...] = tuple(
    {"name": n, "type": t, "required": r, "help": {"en": h, "he": he}}
    for n, t, r, h, he in (
        ("engine", "enum", True, "database engine: mssql", "מנוע מסד הנתונים: mssql"),
        (
            "database",
            "string",
            False,
            "database to read in (empty: the login's default database)",
            "מסד הנתונים שבו קוראים (ריק: מסד ברירת המחדל של ה-login)",
        ),
        (
            "statement",
            "string",
            True,
            "one SELECT statement; checked when loaded and again before it is sent",
            "משפט SELECT אחד; נבדק בטעינה ושוב לפני השליחה",
        ),
        (
            "columns",
            "map",
            True,
            "1-32 row fields, each mapped to a result column",
            "1-32 שדות שורה, כל אחד ממופה לעמודת תוצאה",
        ),
        (
            "max_rows",
            "integer",
            False,
            "most rows kept (also capped by infra_query_max_rows)",
            "מספר השורות המרבי (מוגבל גם ב-infra_query_max_rows)",
        ),
    )
)
