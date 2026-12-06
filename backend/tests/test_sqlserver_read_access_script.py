"""[infra-S5] S5-AR: `deploy/sqlserver-read-access/check-netmon-login.sql` must stay read-only.

A static check (no SQL Server needed), in the manner of test_windows_read_access_script.py: after
the comments are removed, the script (string literals included, since its dynamic SQL lives in
them) may contain no writing statement; INSERT only targets table variables; EXECUTE is only
`EXECUTE AS LOGIN` (undone by REVERT) or `EXEC (@sql)` of the script's own catalog reads; USE
switches only to master, msdb or a QUOTENAME'd database. It must also repeat the product's own
rights check (architecture § IT.10.7): the role lists and read sets of
`netmon.infra.sql.privileges` appear in it, so a change there fails this test until the script
follows."""

from __future__ import annotations

import re
from pathlib import Path

from netmon.infra.sql import privileges

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "deploy"
    / "sqlserver-read-access"
    / "check-netmon-login.sql"
)

FORBIDDEN = (
    r"\b(CREATE|ALTER|DROP|GRANT|REVOKE|DENY|UPDATE|DELETE|MERGE|TRUNCATE|BACKUP|RESTORE|DBCC|"
    r"SHUTDOWN|KILL|RECONFIGURE|BULK|OPENROWSET|OPENDATASOURCE|OPENQUERY|OPENXML|WRITETEXT|"
    r"UPDATETEXT|CHECKPOINT|PASSWORD|sp_executesql|sp_configure|sp_rename|"
    r"sp_(add|drop|grant|revoke|deny|change|set|update|delete|start|stop)\w*|xp_\w+)\b"
)


def _raw() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _code() -> str:
    text = re.sub(r"/\*.*?\*/", " ", _raw(), flags=re.S)  # block comments (the header)
    return "\n".join(line.split("--", 1)[0] for line in text.splitlines())  # line comments


def test_script_exists_and_says_it_changes_nothing() -> None:
    head = _raw()[:2500]
    assert "THIS SCRIPT CHANGES NOTHING" in head
    assert "DECLARE @login sysname = N'netmon_ro';" in _raw()


def test_one_batch_no_go() -> None:
    assert not re.search(r"^\s*GO\s*$", _code(), flags=re.M | re.I)


def test_no_writing_statement() -> None:
    m = re.search(FORBIDDEN, _code(), flags=re.I)
    assert m is None, f"writing statement: {m.group(0)!r}"


def test_insert_only_into_table_variables() -> None:
    code = _code()
    inserts = re.findall(r"\bINSERT\b\s+(?:INTO\s+)?(\S+)", code, flags=re.I)
    assert inserts, "no INSERT found: the parser is broken"
    assert all(t.startswith("@") for t in inserts), inserts
    # no SELECT ... INTO (a new table): every INTO follows INSERT
    for m in re.finditer(r"\bINTO\b", code, flags=re.I):
        before = code[: m.start()]
        assert re.search(r"\bINSERT\s+$", before, flags=re.I), code[m.start() - 40 : m.end()]
    assert "#" not in code, "temporary tables are not used"


def test_execute_only_impersonation_or_own_reads() -> None:
    code = _code()
    for m in re.finditer(r"\bEXEC(UTE)?\b(.{0,24})", code, flags=re.I | re.S):
        rest = m.group(2)
        assert re.match(r"\s+AS\s+LOGIN\s*=\s*@login\b", rest, flags=re.I) or re.match(
            r"\s*\(@sql\)", rest
        ), m.group(0)
    assert len(re.findall(r"\bEXECUTE\s+AS\b", code, flags=re.I)) == 1
    assert len(re.findall(r"\bREVERT\b", code, flags=re.I)) == 2  # after the reads, and in CATCH


def test_set_and_use_are_session_only() -> None:
    code = _code()
    for m in re.finditer(r"\bSET\s+(\S+)", code, flags=re.I):
        assert m.group(1).startswith("@") or m.group(1).upper() == "NOCOUNT", m.group(0)
    for m in re.finditer(r"\bUSE\s+(.{0,20})", code, flags=re.I):
        assert re.match(r"(\[master\]|\[msdb\]|'\s*\+\s*QUOTENAME\()", m.group(1)), m.group(0)


def test_repeats_the_products_rights_check() -> None:
    code = _code()
    for stmt in ("IS_SRVROLEMEMBER", "IS_ROLEMEMBER", "HAS_DBACCESS", "EXECUTE AS LOGIN"):
        assert stmt in code
    assert "fn_my_permissions(NULL, 'SERVER')" in code
    assert "fn_my_permissions(NULL, ''DATABASE'')" in code
    for role in privileges.SERVER_ROLES:
        assert f"(N'{role}')" in code, role
    for role in privileges.DB_ROLES:
        assert f"(N''{role}'')" in code, role
    # the read sets: the explicit names outside the VIEW prefix rule, and the prefix rule itself
    for p in privileges.SERVER_READ_SET:
        assert p.startswith("VIEW ") or f"N'{p}'" in code, p
    for p in privileges.DB_READ_SET:
        assert p.startswith("VIEW ") or f"N'{p}'" in code, p
    assert "NOT LIKE N'VIEW %'" in code and "LIKE N'VIEW %'" in code
    view_key = "VIEW ANY COLUMN MASTER KEY DEFINITION"
    assert privileges.is_read_permission(view_key, privileges.DB_READ_SET)
