"""[infra-F0] SQL statement tokeniser and checker (netmon.infra.sqlcheck): every forbidden token
outside / inside string literals and comments, under each dialect's lexical rules."""

from __future__ import annotations

import pytest

from netmon.infra.sqlcheck import (
    DIALECTS,
    FORBIDDEN_KEYWORDS,
    PG_READ_FUNCTIONS,
    SqlCheckError,
    check_statement,
    tokenize,
)

R = "SQL statement refused: "


def _bad(sql: str, dialects: tuple[str, ...] | None = None) -> str:
    with pytest.raises(SqlCheckError) as e:
        check_statement(sql, dialects)
    msg = str(e.value)
    assert msg.startswith(R), msg
    return msg[len(R) :]


# ------------------------------------------------------------------ accepted
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "SELECT 1;",
        "  select name, state from sys.databases ;  -- trailing comment",
        "SELECT count(*) FROM pg_stat_activity WHERE state = 'active'",
        "SELECT pg_database_size(current_database())",
        "SELECT pg_catalog.pg_is_in_recovery()",
        "SELECT datname FROM pg_database",  # pg_ relation, not a call
        "SELECT 'DELETE FROM t; DROP TABLE x' AS s",
        'SELECT "update" FROM t',  # a quoted identifier is not the keyword
        "SELECT 1 /* DROP TABLE t */",
        "SELECT 1 -- ; DELETE FROM t",
        "SELECT name FROM sys.dm_os_performance_counters"
        " WHERE counter_name = N'Batch Requests/sec'",
        "SELECT 'it''s'",
        "SELECT updated_at, created_by, into_count, do_not FROM t",  # prefixes of keywords
        "WITH x AS (SELECT 1 AS a) SELECT a FROM x",
        "SELECT @@VERSION",
        "SELECT * FROM #tmp",  # T-SQL temp table (# is not a comment there)
        "SELECT 1.5e3, 0x1F",
    ],
)
def test_accepted(sql: str) -> None:
    check_statement(sql)


# ------------------------------------------------------------------ every forbidden keyword
@pytest.mark.parametrize("kw", sorted(FORBIDDEN_KEYWORDS))
def test_forbidden_keyword_outside_strings(kw: str) -> None:
    assert _bad(f"SELECT 1 {kw} x") == f"forbidden token {kw}"
    assert _bad(f"select 1 {kw.lower()} x") == f"forbidden token {kw}"


@pytest.mark.parametrize("kw", sorted(FORBIDDEN_KEYWORDS))
def test_forbidden_keyword_inside_string_or_comment_is_fine(kw: str) -> None:
    check_statement(f"SELECT '{kw} x' AS a")
    check_statement(f"SELECT 1 /* {kw} x */")
    check_statement(f"SELECT 1 -- {kw} x")
    check_statement(f"SELECT $${kw} x$$", ("postgresql",))
    check_statement(f'SELECT "{kw} x"', ("mysql",))  # MySQL: a string literal


@pytest.mark.parametrize("prefix", ["xp_", "sp_", "XP_", "Sp_"])
def test_forbidden_prefixes(prefix: str) -> None:
    assert _bad(f"SELECT * FROM {prefix}cmdshell").startswith("forbidden token ")
    assert _bad(f"SELECT * FROM master..{prefix}x").startswith("forbidden token ")
    assert _bad(f"SELECT [{prefix}x]()").startswith("forbidden token ")  # quoted identifier
    assert _bad(f'SELECT "{prefix}x"()', ("postgresql",)).startswith("forbidden token ")
    check_statement(f"SELECT '{prefix}x'")  # inside a string literal
    check_statement(f"SELECT 1 -- {prefix}x")


def test_pg_functions() -> None:
    assert _bad("SELECT pg_read_file('/etc/passwd')") == (
        "function pg_read_file is not on the read allow-list"
    )
    assert "pg_sleep" in _bad("SELECT pg_sleep (10)")
    assert "pg_terminate_backend" in _bad("SELECT pg_catalog.pg_terminate_backend(1)")
    assert "pg_ls_dir" in _bad("SELECT \"pg_ls_dir\"('.')", ("postgresql",))
    check_statement("SELECT pg_size_pretty(pg_total_relation_size('t'))")
    check_statement("SELECT 'pg_read_file(1)'")


# ------------------------------------------------------------------ statements
@pytest.mark.parametrize(
    ("sql", "msg"),
    [
        ("SELECT 1; SELECT 2", "more than one statement (';' at position 8)"),
        ("SELECT 1;SELECT 2;", "more than one statement (';' at position 8)"),
        ("SELECT 1 ; ;", "more than one statement (';' at position 9)"),
        ("SELECT 1; x", "more than one statement (';' at position 8)"),
        ("SELECT 1 SELECT 2", "more than one statement (second SELECT at position 9)"),
        ("select a from t select b from u",
         "more than one statement (second SELECT at position 16)"),
        ("SELECT 1\nGO\nSELECT 2", "more than one statement (GO batch separator at position 9)"),
        ("SELECT 1\n  go 5\n", "more than one statement (GO batch separator at position 11)"),
        ("WITH x AS (SELECT 1) SELECT * FROM x SELECT 2",
         "more than one statement (second SELECT at position 37)"),
        ("UPDATE t SET a = 1", "must start with SELECT or WITH (found UPDATE)"),
        ("VALUES (1)", "must start with SELECT or WITH (found VALUES)"),
        ("(SELECT 1)", "must start with SELECT or WITH (found ()"),
        ("SHOW TABLES", "must start with SELECT or WITH (found SHOW)"),
    ],
)  # fmt: skip
def test_one_statement_and_start(sql: str, msg: str) -> None:
    assert _bad(sql) == msg


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 UNION SELECT 2",
        "SELECT 1 UNION ALL SELECT 2 UNION DISTINCT SELECT 3",
        "SELECT a FROM t INTERSECT SELECT a FROM u EXCEPT SELECT a FROM v MINUS SELECT 1",
        "SELECT a FROM t WHERE a IN (SELECT b FROM u WHERE c = (SELECT 1))",
        "WITH a AS (SELECT 1 AS x), b AS (SELECT x FROM a) SELECT x FROM b",
        "SELECT 1 UNION (SELECT 2)",
        "SELECT go FROM t",  # a column named go is not a batch line
        "SELECT REPLACE(name, 'a', 'b') FROM t",  # the function, not the statement
        "SELECT 1;",
    ],
)
def test_one_statement_accepted(sql: str) -> None:
    check_statement(sql)


def test_semicolon_in_string_or_comment_is_not_a_separator() -> None:
    check_statement("SELECT ';' AS a")
    check_statement("SELECT 1 /* ; SELECT 2 */")
    check_statement("SELECT 1; -- SELECT 2")


@pytest.mark.parametrize(
    ("sql", "msg"),
    [
        ("SELECT * FROM t FOR UPDATE", "locking clause FOR UPDATE"),
        ("SELECT * FROM t FOR NO KEY UPDATE", "locking clause FOR NO KEY UPDATE"),
        ("SELECT * FROM t FOR SHARE", "locking clause FOR SHARE"),
        ("SELECT * FROM t FOR KEY SHARE", "locking clause FOR KEY SHARE"),
        ("SELECT * FROM t LOCK IN SHARE MODE", "forbidden token LOCK"),
        ("SELECT * FROM t WITH (UPDLOCK)", "forbidden token UPDLOCK"),
        ("SELECT * FROM t WITH (XLOCK)", "forbidden token XLOCK"),
        ("SELECT * FROM t WITH (TABLOCKX)", "forbidden token TABLOCKX"),
        ("REPLACE INTO t VALUES (1)", "must start with SELECT or WITH (found REPLACE)"),
        ("SELECT 1 REPLACE x", "forbidden token REPLACE"),
        ("SELECT LOAD_FILE('/etc/passwd')", "forbidden token LOAD_FILE"),
        ("SELECT lo_import('/etc/passwd')", "function lo_import is not on the read allow-list"),
        ("SELECT dblink('x', 'y')", "function dblink is not on the read allow-list"),
        ("SELECT dblink_exec('x', 'y')", "function dblink_exec is not on the read allow-list"),
    ],
)
def test_locking_and_functions(sql: str, msg: str) -> None:
    assert _bad(sql) == msg


def test_for_without_lock_is_fine() -> None:
    check_statement("SELECT * FROM t FOR XML PATH('x')", ("mssql",))
    check_statement("SELECT * FROM t FOR JSON AUTO", ("mssql",))


@pytest.mark.parametrize("fn", sorted(PG_READ_FUNCTIONS))
def test_pg_read_allow_list(fn: str) -> None:
    check_statement(f"SELECT {fn}(x)")


@pytest.mark.parametrize(
    ("sql", "msg"),
    [
        ("", "empty statement"),
        ("   -- nothing\n", "empty statement"),
        ("SELECT 'abc", "unterminated string literal"),
        ("SELECT 1 /* x", "unterminated comment"),
    ],
)
def test_malformed(sql: str, msg: str) -> None:
    assert _bad(sql) == msg


def test_quoted_identifiers_per_engine() -> None:
    """With the engine known (S5 passes it), its own identifier quoting applies; without it,
    `[delete]` is also judged as PostgreSQL / MySQL read it (an operator and a keyword)."""
    check_statement("SELECT [delete] FROM t", ("mssql",))
    check_statement("SELECT `insert` FROM t", ("mysql",))
    assert _bad("SELECT [delete] FROM t") == "forbidden token DELETE"
    assert _bad("SELECT [abc", ("mssql",)) == "unterminated quoted identifier"


def test_not_text_and_too_long() -> None:
    with pytest.raises(SqlCheckError):
        check_statement(b"SELECT 1")  # type: ignore[arg-type]
    assert "longer than" in _bad("SELECT " + "1," * 40_000 + "1")


# ------------------------------------------------------------------ dialect tricks
def test_mysql_backslash_cannot_hide_code() -> None:
    # MySQL reads '\'' as an escaped quote: ' DELETE ' is code there, a string elsewhere.
    sql = "SELECT 'a\\' , ' DELETE FROM t WHERE 'x'='x'"
    assert _bad(sql) == "forbidden token DELETE"
    assert _bad(sql, ("mysql",)) == "forbidden token DELETE"


def test_mysql_executable_comment_is_code() -> None:
    assert _bad("SELECT 1 /*!50000 DROP TABLE t */") == "forbidden token DROP"
    check_statement("SELECT 1 /*!50000 DROP TABLE t */", ("postgresql", "mssql"))


def test_mysql_dashdash_without_space_is_not_a_comment() -> None:
    assert [t.text for t in tokenize("SELECT 1 --x", "mysql")] == ["SELECT", "1", "-", "-", "x"]
    assert [t.text for t in tokenize("SELECT 1 -- x", "mysql")] == ["SELECT", "1"]
    assert [t.text for t in tokenize("SELECT 1 --x", "postgresql")] == ["SELECT", "1"]


def test_dashdash_and_hash_comment_hiding() -> None:
    # PostgreSQL / SQL Server: `--x DELETE` is a comment; MySQL: `--x` is not a comment, so
    # DELETE is code there -> rejected overall
    assert _bad("SELECT 1 --x DELETE FROM t") == "forbidden token DELETE"
    check_statement("SELECT 1 --x DELETE FROM t", ("postgresql", "mssql"))
    # MySQL: `#` starts a comment; elsewhere it does not -> DROP visible elsewhere
    assert _bad("SELECT 1 # DROP TABLE t") == "forbidden token DROP"
    check_statement("SELECT 1 # DROP TABLE t", ("mysql",))


def test_nested_comments() -> None:
    # nested (PostgreSQL / SQL Server): all comment; MySQL: `DELETE */` is code
    sql = "SELECT 1 /* a /* b */ DELETE FROM t */"
    check_statement(sql, ("postgresql", "mssql"))
    assert _bad(sql) == "forbidden token DELETE"


def test_dollar_quotes_only_in_postgresql() -> None:
    sql = "SELECT $$ DELETE FROM t $$"
    check_statement(sql, ("postgresql",))
    assert _bad(sql) == "forbidden token DELETE"  # not a string for SQL Server / MySQL
    check_statement("SELECT $tag$ ; DROP $tag$", ("postgresql",))
    check_statement("SELECT $1", ("postgresql",))  # a parameter, not a quote


def test_postgresql_e_strings() -> None:
    sql = "SELECT E'a\\' DELETE'"
    # E'…' honours backslashes in PostgreSQL: the string is `a' DELETE`
    check_statement(sql, ("postgresql",))
    assert tokenize(sql, "postgresql")[-1].kind == "string"


def test_double_quotes_are_strings_in_mysql_identifiers_elsewhere() -> None:
    assert [t.kind for t in tokenize('SELECT "a"', "mysql")] == ["word", "string"]
    assert [t.kind for t in tokenize('SELECT "a"', "postgresql")] == ["word", "qident"]
    assert [t.kind for t in tokenize("SELECT `a`", "mysql")] == ["word", "qident"]
    assert [t.kind for t in tokenize("SELECT [a]", "mssql")] == ["word", "qident"]


def test_a_statement_no_dialect_can_lex_is_rejected() -> None:
    # unterminated in every dialect
    assert _bad("SELECT 'a") == "unterminated string literal"


def test_lexing_failure_in_one_dialect_only() -> None:
    # MySQL lexes it (backslash escape); the others see an unterminated literal and cannot run
    # it: the statement is judged under MySQL only
    check_statement("SELECT 'it\\'s'")


def test_every_dialect_known() -> None:
    assert set(DIALECTS) == {"postgresql", "mssql", "mysql"}
    for d in DIALECTS:
        assert [t.text for t in tokenize("SELECT a, b FROM t", d)] == [
            "SELECT",
            "a",
            ",",
            "b",
            "FROM",
            "t",
        ]
