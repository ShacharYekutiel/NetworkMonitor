"""[infra-F0] SQL statement checker (design § 4.4; data-model § [infra-F0] Deny-lists, "SQL").

Defence in depth for the R2 kind `sql_query` (slice S5): the real control is the least-privilege
login (and, for PostgreSQL, a read-only transaction). This module is a **tokeniser**, not a
regex: string literals, quoted identifiers and comments are recognised, and the rules apply to
what is outside string literals:

- one statement only (a trailing `;` is allowed);
- none of the keyword tokens `FORBIDDEN_KEYWORDS`;
- no identifier starting with `xp_` or `sp_` (also when quoted: `[sp_x]`, `"xp_y"`);
- a `pg_…` function call only from the read allow-list `PG_READ_FUNCTIONS`.

The lexical rules differ between engines (backslash escapes and `"…"` strings in MySQL, `#` and
`/*! … */` in MySQL, `$tag$` quoting and nested comments in PostgreSQL, `[…]` in SQL Server). A
statement is therefore tokenised under every dialect it may run on (`DIALECTS` unless one is
named) and must pass under each lexing that succeeds; when none succeeds (an unterminated
literal or comment) it is rejected. A text an engine reads as code is thus never hidden from the
checker by another engine's string or comment rules. Callers that know the engine (S5: the
query's `engine` field) pass its dialect, so its own identifier quoting is honoured.

Pure module (no imports from the database layer or the runtime)."""

from __future__ import annotations

from dataclasses import dataclass

FORBIDDEN_KEYWORDS = frozenset(
    {
        "EXEC",
        "EXECUTE",
        "INTO",
        "INSERT",
        "UPDATE",
        "DELETE",
        "MERGE",
        "DROP",
        "ALTER",
        "CREATE",
        "GRANT",
        "REVOKE",
        "DENY",
        "DECLARE",
        "OPENROWSET",
        "OPENQUERY",
        "OPENDATASOURCE",
        "BULK",
        "COPY",
        "LOAD",
        "CALL",
        "DO",
    }
)
FORBIDDEN_PREFIXES = ("xp_", "sp_")

# pg_ functions that only read (monitoring); every other pg_… call is refused.
PG_READ_FUNCTIONS = frozenset(
    {
        "pg_backend_pid",
        "pg_blocking_pids",
        "pg_conf_load_time",
        "pg_current_wal_lsn",
        "pg_current_wal_insert_lsn",
        "pg_current_wal_flush_lsn",
        "pg_database_size",
        "pg_indexes_size",
        "pg_is_in_recovery",
        "pg_is_wal_replay_paused",
        "pg_last_wal_receive_lsn",
        "pg_last_wal_replay_lsn",
        "pg_last_xact_replay_timestamp",
        "pg_postmaster_start_time",
        "pg_relation_size",
        "pg_size_pretty",
        "pg_table_size",
        "pg_tablespace_size",
        "pg_total_relation_size",
        "pg_wal_lsn_diff",
        "pg_xact_commit_timestamp",
    }
)

DIALECTS = ("postgresql", "mssql", "mysql")
MAX_STATEMENT_CHARS = 65_536  # a template statement; far above any real monitoring query


class SqlCheckError(ValueError):
    pass


@dataclass(frozen=True)
class Token:
    kind: str  # "word", "qident" (quoted identifier), "string", "number", "punct"
    text: str  # words / identifiers: the name without quotes; punct: the character
    pos: int


@dataclass(frozen=True)
class _Lex:
    backslash_in_strings: bool  # MySQL: '\'' escapes
    double_quote_string: bool  # MySQL (default sql_mode): "…" is a string literal
    dollar_quotes: bool  # PostgreSQL $tag$…$tag$
    nested_comments: bool  # PostgreSQL, SQL Server
    dashdash_needs_space: bool  # MySQL: `--` starts a comment only before whitespace
    hash_comment: bool  # MySQL `#`
    bang_comment_is_code: bool  # MySQL `/*! … */` is executed
    brackets: bool  # SQL Server [ident]
    backticks: bool  # MySQL `ident`
    e_strings: bool  # PostgreSQL E'…' (backslash escapes)


_LEXERS: dict[str, _Lex] = {
    "postgresql": _Lex(False, False, True, True, False, False, False, False, False, True),
    "mssql": _Lex(False, False, False, True, False, False, False, True, False, False),
    "mysql": _Lex(True, True, False, False, True, True, True, False, True, False),
}


def _is_word_start(c: str) -> bool:
    return c.isalpha() or c == "_" or c == "@" or c == "#" or ord(c) > 127


def _is_word_char(c: str) -> bool:
    return c.isalnum() or c in "_$@#" or ord(c) > 127


def tokenize(sql: str, dialect: str) -> list[Token]:
    """Tokens of `sql` under one dialect's lexical rules (comments dropped). Raises
    SqlCheckError on an unterminated string, quoted identifier or comment."""
    lx = _LEXERS[dialect]
    out: list[Token] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if c.isspace():
            i += 1
            continue
        # -- line comments
        if c == "-" and nxt == "-":
            after = sql[i + 2] if i + 2 < n else ""
            if not lx.dashdash_needs_space or after == "" or after.isspace():
                end = sql.find("\n", i)
                i = n if end < 0 else end + 1
                continue
        if c == "#" and lx.hash_comment:
            end = sql.find("\n", i)
            i = n if end < 0 else end + 1
            continue
        # -- block comments
        if c == "/" and nxt == "*":
            if lx.bang_comment_is_code and i + 2 < n and sql[i + 2] == "!":
                # MySQL executable comment: skip the marker and the optional version number;
                # the content is code. The closing */ is skipped where it appears.
                i += 3
                while i < n and sql[i].isdigit():
                    i += 1
                continue
            depth, j = 1, i + 2
            while j < n and depth:
                if sql.startswith("*/", j):
                    depth -= 1
                    j += 2
                elif lx.nested_comments and sql.startswith("/*", j):
                    depth += 1
                    j += 2
                else:
                    j += 1
            if depth:
                raise SqlCheckError("unterminated comment")
            i = j
            continue
        if c == "*" and nxt == "/" and lx.bang_comment_is_code:
            i += 2  # end of a MySQL executable comment
            continue
        # -- string literals
        if c == "'" or (c == '"' and lx.double_quote_string):
            backslash = lx.backslash_in_strings
            if (
                lx.e_strings
                and out
                and out[-1].kind == "word"
                and out[-1].text.upper() == "E"
                and out[-1].pos + 1 == i
            ):
                backslash = True
            j = _end_of_quoted(sql, i, c, backslash)
            if j < 0:
                raise SqlCheckError("unterminated string literal")
            out.append(Token("string", sql[i + 1 : j - 1], i))
            i = j
            continue
        if c == "$" and lx.dollar_quotes:  # (a `$` inside a word was consumed by the word)
            tag_end = _dollar_tag_end(sql, i)
            if tag_end > 0:
                tag = sql[i:tag_end]
                close = sql.find(tag, tag_end)
                if close < 0:
                    raise SqlCheckError("unterminated string literal")
                out.append(Token("string", sql[tag_end:close], i))
                i = close + len(tag)
                continue
        # -- quoted identifiers
        if c == '"' or (c == "[" and lx.brackets) or (c == "`" and lx.backticks):
            closing = {'"': '"', "[": "]", "`": "`"}[c]
            j = _end_of_quoted(sql, i, closing, False)
            if j < 0:
                raise SqlCheckError("unterminated quoted identifier")
            out.append(Token("qident", sql[i + 1 : j - 1], i))
            i = j
            continue
        # -- words, numbers, punctuation
        if c.isdigit():
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] in "._"):
                j += 1
            out.append(Token("number", sql[i:j], i))
            i = j
            continue
        if _is_word_start(c):
            j = i + 1
            while j < n and _is_word_char(sql[j]):
                j += 1
            out.append(Token("word", sql[i:j], i))
            i = j
            continue
        out.append(Token("punct", c, i))
        i += 1
    return out


def _end_of_quoted(sql: str, i: int, close: str, backslash: bool) -> int:
    """Index after the closing quote of the literal / identifier starting at `i` (a doubled
    closing quote is an escaped quote), or -1."""
    j, n = i + 1, len(sql)
    while j < n:
        ch = sql[j]
        if backslash and ch == "\\":
            j += 2
            continue
        if ch == close:
            if j + 1 < n and sql[j + 1] == close:
                j += 2
                continue
            return j + 1
        j += 1
    return -1


def _dollar_tag_end(sql: str, i: int) -> int:
    """`$$` or `$tag$` at `i` → the index after it; else -1 (e.g. `$1` parameter)."""
    j, n = i + 1, len(sql)
    while j < n and (sql[j].isalnum() or sql[j] == "_"):
        j += 1
    if j < n and sql[j] == "$":
        tag = sql[i + 1 : j]
        if tag == "" or not tag[0].isdigit():
            return j + 1
    return -1


def _check_tokens(tokens: list[Token]) -> None:
    if not tokens:
        raise SqlCheckError("empty statement")
    seen_semicolon = False
    for k, t in enumerate(tokens):
        if t.kind == "punct" and t.text == ";":
            seen_semicolon = True
            continue
        if seen_semicolon:
            raise SqlCheckError("more than one statement")
        if t.kind == "word" and t.text.upper() in FORBIDDEN_KEYWORDS:
            raise SqlCheckError(f"forbidden token: {t.text.upper()}")
        if t.kind in ("word", "qident"):
            low = t.text.lower()
            if low.startswith(FORBIDDEN_PREFIXES):
                raise SqlCheckError(f"forbidden token: {t.text}")
            if low.startswith("pg_"):
                after = tokens[k + 1] if k + 1 < len(tokens) else None
                is_call = after is not None and after.kind == "punct" and after.text == "("
                if is_call and low not in PG_READ_FUNCTIONS:
                    raise SqlCheckError(f"function {t.text} is not on the read allow-list")


def check_statement(sql: str, dialects: tuple[str, ...] | None = None) -> None:
    """Raise SqlCheckError (with the reason) unless `sql` is one statement free of the forbidden
    tokens under every given dialect (default: all) whose lexing succeeds."""
    if not isinstance(sql, str):
        raise SqlCheckError("statement must be text")
    if len(sql) > MAX_STATEMENT_CHARS:
        raise SqlCheckError(f"statement longer than {MAX_STATEMENT_CHARS} characters")
    lexed = 0
    first_error: SqlCheckError | None = None
    for d in dialects or DIALECTS:
        try:
            tokens = tokenize(sql, d)
        except SqlCheckError as exc:
            first_error = first_error or exc
            continue
        lexed += 1
        _check_tokens(tokens)
    if lexed == 0:
        assert first_error is not None
        raise first_error
