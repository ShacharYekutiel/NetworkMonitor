"""[infra-F0] SQL statement checker (design § 4.4; data-model § [infra-F0] Deny-lists, "SQL").

Defence in depth for the R2 kind `sql_query` (slice S5): the real control is the least-privilege
login (and, for PostgreSQL, a read-only transaction). This module is a **tokeniser**, not a
regex: string literals, quoted identifiers and comments are recognised, and the rules of
data-model § [infra-F0] Deny-lists "SQL" apply to the other tokens, case-insensitively:

1. the statement starts with `SELECT` or `WITH`;
2. one statement: no `;` except one trailing, no `GO` batch-separator line, and at parenthesis
   depth 0 one `SELECT` plus one after each set operator (`UNION` / `INTERSECT` / `EXCEPT` /
   `MINUS`, optionally `ALL` / `DISTINCT`) — this catches T-SQL's `SELECT 1 SELECT 2`;
3. none of `FORBIDDEN_KEYWORDS` (`REPLACE` only as a statement keyword, i.e. not a function
   call); no identifier starting with `xp_` / `sp_` (quoted ones too); `pg_*`, `lo_*`,
   `dblink*` function calls only from `PG_READ_FUNCTIONS`;
4. what the tokeniser cannot classify (unterminated literal or comment) is refused;
5. locking clauses `FOR UPDATE`, `FOR NO KEY UPDATE`, `FOR SHARE`, `FOR KEY SHARE`,
   `LOCK IN SHARE MODE` and the T-SQL hints `UPDLOCK`, `XLOCK`, `TABLOCKX` are refused.

Every refusal reads `SQL statement refused: <rule>` naming the token (and, for a second
statement, its 0-based character position).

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
        "INSERT", "UPDATE", "DELETE", "MERGE", "UPSERT", "TRUNCATE", "DROP", "ALTER", "CREATE",
        "RENAME", "GRANT", "REVOKE", "DENY", "EXEC", "EXECUTE", "CALL", "DO", "DECLARE", "SET",
        "USE", "INTO", "OPENROWSET", "OPENQUERY", "OPENDATASOURCE", "OPENXML", "BULK", "BACKUP",
        "RESTORE", "SHUTDOWN", "KILL", "RECONFIGURE", "DBCC", "WAITFOR", "LOAD", "LOAD_FILE",
        "COPY", "VACUUM", "ANALYZE", "REINDEX", "CLUSTER", "LISTEN", "NOTIFY", "LOCK", "UNLOCK",
        "HANDLER", "PREPARE", "DEALLOCATE", "COMMENT", "SECURITY", "CHECKPOINT", "REFRESH",
        "UPDLOCK", "XLOCK", "TABLOCKX",
    }
)  # fmt: skip
STATEMENT_ONLY_KEYWORDS = frozenset({"REPLACE"})  # refused unless it is a function call
FORBIDDEN_PREFIXES = ("xp_", "sp_")
FUNCTION_PREFIXES = ("pg_", "lo_", "dblink")
SET_OPERATORS = frozenset({"UNION", "INTERSECT", "EXCEPT", "MINUS"})
LOCK_AFTER_FOR = (("UPDATE",), ("NO", "KEY", "UPDATE"), ("SHARE",), ("KEY", "SHARE"))

# the read allow-list of data-model § [infra-F0] Deny-lists (rule 3)
PG_READ_FUNCTIONS = frozenset(
    {
        "pg_database_size",
        "pg_relation_size",
        "pg_total_relation_size",
        "pg_size_pretty",
        "pg_is_in_recovery",
        "pg_last_xact_replay_timestamp",
        "pg_postmaster_start_time",
        "pg_current_wal_lsn",
        "pg_wal_lsn_diff",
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
                raise _refused("unterminated comment")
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
                raise _refused("unterminated string literal")
            out.append(Token("string", sql[i + 1 : j - 1], i))
            i = j
            continue
        if c == "$" and lx.dollar_quotes:  # (a `$` inside a word was consumed by the word)
            tag_end = _dollar_tag_end(sql, i)
            if tag_end > 0:
                tag = sql[i:tag_end]
                close = sql.find(tag, tag_end)
                if close < 0:
                    raise _refused("unterminated string literal")
                out.append(Token("string", sql[tag_end:close], i))
                i = close + len(tag)
                continue
        # -- quoted identifiers
        if c == '"' or (c == "[" and lx.brackets) or (c == "`" and lx.backticks):
            closing = {'"': '"', "[": "]", "`": "`"}[c]
            j = _end_of_quoted(sql, i, closing, False)
            if j < 0:
                raise _refused("unterminated quoted identifier")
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


def _refused(rule: str) -> SqlCheckError:
    return SqlCheckError(f"SQL statement refused: {rule}")


def _go_line(sql: str, t: Token) -> bool:
    """`GO` (optionally `GO <n>`) alone on its line: the SQL Server batch separator."""
    if t.text.upper() != "GO":
        return False
    start = sql.rfind("\n", 0, t.pos) + 1
    end = sql.find("\n", t.pos)
    line = sql[start : len(sql) if end < 0 else end].strip()
    parts = line.split()
    return parts[0].upper() == "GO" and (
        len(parts) == 1 or (len(parts) == 2 and parts[1].isdigit())
    )


def _word(t: Token | None) -> str:
    return t.text.upper() if t is not None and t.kind == "word" else ""


def _check_tokens(sql: str, tokens: list[Token]) -> None:
    if not tokens:
        raise _refused("empty statement")
    if _word(tokens[0]) not in ("SELECT", "WITH"):
        raise _refused(f"must start with SELECT or WITH (found {tokens[0].text})")
    depth = 0
    selects_allowed = 1  # at depth 0: one SELECT, one more after each set operator
    end = len(tokens)
    if tokens[-1].kind == "punct" and tokens[-1].text == ";":
        end -= 1  # one trailing semicolon
    for k in range(end):
        t = tokens[k]
        nxt = tokens[k + 1] if k + 1 < len(tokens) else None
        w = _word(t)
        if t.kind == "punct":
            if t.text == ";":
                raise _refused(f"more than one statement (';' at position {t.pos})")
            if t.text == "(":
                depth += 1
            elif t.text == ")":
                depth = max(0, depth - 1)
            continue
        if t.kind == "word" and _go_line(sql, t):
            raise _refused(f"more than one statement (GO batch separator at position {t.pos})")
        if w in FORBIDDEN_KEYWORDS:
            raise _refused(f"forbidden token {w}")
        is_call = nxt is not None and nxt.kind == "punct" and nxt.text == "("
        if w in STATEMENT_ONLY_KEYWORDS and not is_call:
            raise _refused(f"forbidden token {w}")
        if w == "FOR":
            after = tuple(_word(x) for x in tokens[k + 1 : k + 4])
            for seq in LOCK_AFTER_FOR:
                if after[: len(seq)] == seq:
                    raise _refused(f"locking clause FOR {' '.join(seq)}")
        if t.kind in ("word", "qident"):
            low = t.text.lower()
            if low.startswith(FORBIDDEN_PREFIXES):
                raise _refused(f"forbidden token {t.text}")
            if low.startswith(FUNCTION_PREFIXES) and is_call and low not in PG_READ_FUNCTIONS:
                raise _refused(f"function {t.text} is not on the read allow-list")
        if depth == 0 and w in SET_OPERATORS:
            selects_allowed += 1
        elif depth == 0 and w == "SELECT":
            if selects_allowed == 0:
                raise _refused(f"more than one statement (second SELECT at position {t.pos})")
            selects_allowed -= 1


def check_statement(sql: str, dialects: tuple[str, ...] | None = None) -> None:
    """Raise SqlCheckError (with the reason) unless `sql` is one statement free of the forbidden
    tokens under every given dialect (default: all) whose lexing succeeds."""
    if not isinstance(sql, str):
        raise _refused("not text")
    if len(sql) > MAX_STATEMENT_CHARS:
        raise _refused(f"longer than {MAX_STATEMENT_CHARS} characters")
    lexed = 0
    first_error: SqlCheckError | None = None
    for d in dialects or DIALECTS:
        try:
            tokens = tokenize(sql, d)
        except SqlCheckError as exc:
            first_error = first_error or exc
            continue
        lexed += 1
        _check_tokens(sql, tokens)
    if lexed == 0:
        assert first_error is not None
        raise first_error
