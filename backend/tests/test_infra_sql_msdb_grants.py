"""[infra-owner] The msdb grants agree with the msdb objects the shipped statements read.

Owner finding (real SQL Server): the `mssql_instance` "Agent jobs" set failed with error 229 on
`msdb.dbo.sysjobs` for a login with exactly the hint's grants — `SQLAgentReaderRole` does not
grant `SELECT` on the `sysjobs` / `sysjobhistory` base tables. These tests make every place that
lists the msdb grant set follow the statements themselves:

- every `msdb.<schema>.<object>` a shipped template statement names (read straight from the
  YAML text, so a future statement cannot drift silently) is in `sql_query.MSDB_SELECT_OBJECTS`,
  in the product hint (`grant_text`, en + he), in the read-only check script's required
  (`MISSING`) list and its `HAS_PERMS_BY_NAME` reads, and in the setup guide (en + he);
- a 229 keeps the object, database and schema names the server sends when the statement names
  them itself, and the query's message says which query failed and which msdb objects it reads.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import sql_query
from netmon.infra.sql import session as S
from netmon.util import egress

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
LIBRARY = BACKEND / "netmon" / "templates" / "library"
MSSQL = LIBRARY / "microsoft" / "mssql_instance.yaml"
SCRIPT = REPO / "deploy" / "sqlserver-read-access" / "check-netmon-login.sql"
GUIDES = (
    REPO / "docs" / "setup" / "sqlserver-read-access.md",
    REPO / "docs" / "setup" / "sqlserver-read-access.he.md",
)
# `msdb.dbo.x`, `[msdb].[dbo].[x]`, `msdb..x` — independent of `sql_query.objects`
MSDB_REF = re.compile(
    r"\[?\bmsdb\b\]?\s*\.\s*(?:\[?(\w+)\]?)?\s*\.\s*\[?(\w+)\]?", flags=re.IGNORECASE
)


def _statements(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        if node.get("kind") == "sql_query" and isinstance(node.get("statement"), str):
            yield node["statement"]
        for v in node.values():
            yield from _statements(v)
    elif isinstance(node, list):
        for v in node:
            yield from _statements(v)


def _msdb_refs(statement: str) -> set[str]:
    return {f"{(s or 'dbo').lower()}.{o.lower()}" for s, o in MSDB_REF.findall(statement)}


def _template_statements(path: Path) -> list[str]:
    return list(_statements(yaml.safe_load(path.read_text(encoding="utf-8"))))


def _all_msdb_refs() -> dict[str, set[str]]:
    """{template file: msdb objects its sql_query statements name}, every shipped template."""
    out: dict[str, set[str]] = {}
    for path in sorted(LIBRARY.rglob("*.yaml")):
        refs: set[str] = set()
        for st in _template_statements(path):
            refs |= _msdb_refs(st)
        if refs:
            out[str(path.relative_to(LIBRARY))] = refs
    return out


# ------------------------------------------------------------------ the statements
def test_mssql_instance_reads_these_msdb_objects() -> None:
    """The anchor: what the shipped statements read in msdb today (a new msdb object fails
    here first, and every test below then says where its grant is missing)."""
    refs = _all_msdb_refs()
    assert refs == {"microsoft/mssql_instance.yaml": {"dbo.backupset", "dbo.sysjobs",
                                                      "dbo.sysjobhistory"}}  # fmt: skip


def test_objects_parser_agrees_with_the_raw_scan() -> None:
    for st in _template_statements(MSSQL):
        got = {o.split(".", 1)[1] for o in sql_query.objects(st) if o.startswith("msdb.")}
        assert got == _msdb_refs(st), st[:80]


def test_objects_forms() -> None:
    st = (
        "SELECT a FROM msdb.dbo.sysjobs AS j JOIN [MSDB].[dbo].[SysJobHistory] h ON 1 = 1 "
        "JOIN msdb..backupset b ON 1 = 1, sys.databases d WHERE d.x = j.y"
    )
    assert sql_query.objects(st) == ["msdb.dbo.sysjobs", "msdb.dbo.sysjobhistory",
                                     "msdb.dbo.backupset"]  # fmt: skip
    assert sql_query.objects("SELECT name FROM sys.databases") == []
    assert sql_query.objects("SELECT 'msdb.dbo.x' AS t") == []  # a literal names nothing


# ------------------------------------------------------------------ the grant set everywhere
@pytest.fixture(scope="module")
def needed() -> set[str]:
    return set().union(*_all_msdb_refs().values())


def test_read_set_covers_every_msdb_object(needed: set[str]) -> None:
    assert needed <= set(sql_query.MSDB_SELECT_OBJECTS)
    assert set(sql_query.MSDB_SELECT_OBJECTS) <= needed  # nothing granted that nothing reads


def test_product_hint_covers_every_msdb_object(needed: set[str]) -> None:
    for st in _template_statements(MSSQL):
        if not _msdb_refs(st):
            continue
        hint = sql_query.grant_text({"engine": "mssql", "statement": st})
        for lang in ("en", "he"):
            for obj in needed:
                assert f"GRANT SELECT ON {obj} TO [<login>];" in hint[lang], (lang, obj)
            assert "CREATE USER [<login>] FOR LOGIN [<login>];" in hint[lang]
            assert "GRANT CONNECT ANY DATABASE TO [<login>];" in hint[lang]
            # owner item 58 (decided b): the role stays in the hint
            assert "ALTER ROLE SQLAgentReaderRole ADD MEMBER [<login>];" in hint[lang]


def test_check_script_requires_every_msdb_object(needed: set[str]) -> None:
    code = SCRIPT.read_text(encoding="utf-8")
    for obj in needed:
        assert f"HAS_PERMS_BY_NAME(N''{obj}'', N''OBJECT'', N''SELECT'')" in code, obj
        assert f"OBJECT_ID(N''{obj}'')" in code, obj  # part 3 lists the explicit grant
        assert f"N'SELECT on msdb.{obj}'" in code, obj  # the MISSING line
    # the Agent tables are not required on Express (no Agent; the jobs query is not sent)
    for obj in ("dbo.sysjobs", "dbo.sysjobhistory"):
        line = code[code.index(f"N'SELECT on msdb.{obj}'") :].split(";", 1)[0]
        assert "@express = 0" in line, obj


def test_setup_guides_grant_every_msdb_object(needed: set[str]) -> None:
    for guide in GUIDES:
        text = guide.read_text(encoding="utf-8")
        for obj in needed:
            schema, name = obj.split(".")
            assert f"GRANT SELECT ON [{schema}].[{name}] TO [netmon_ro];" in text, (guide, obj)
        assert "ALTER ROLE [SQLAgentReaderRole] ADD MEMBER [netmon_ro];" in text, guide


# ------------------------------------------------------------------ error 229's text
DENIED = "The SELECT permission was denied on the object 'sysjobs', database 'msdb', schema 'dbo'."
JOBS = next(st for st in _template_statements(MSSQL) if "sysjobs" in st)


def test_sanitize_keeps_the_names_the_statement_names() -> None:
    names = sql_query.identifiers(JOBS)
    assert S.sanitize(DENIED, "netmon", names) == DENIED
    # the old behaviour without the statement's names: every quoted name masked
    assert S.sanitize(DENIED, "netmon") == (
        "The SELECT permission was denied on the object ?, database ?, schema ?."
    )
    # a name the statement does not name stays masked (all three or none)
    other = DENIED.replace("'msdb'", "'payroll'")
    assert "payroll" not in S.sanitize(other, "netmon", names)
    assert "sysjobs" not in S.sanitize(other, "netmon", names)
    # any other server text keeps the NL-3 rule even when it quotes a statement word
    conv = "Conversion failed when converting the nvarchar value 'sysjobs' to data type int."
    assert "sysjobs" not in S.sanitize(conv, "netmon", names)


def test_denied_context() -> None:
    q = ResolvedQuery(1, "jobs", "sql_query", {"statement": JOBS})
    reads = "msdb.dbo.sysjobs, msdb.dbo.sysjobhistory"
    assert S.denied_context(q) == f" (query jobs, which reads {reads})"
    q2 = ResolvedQuery(1, "blocking", "sql_query", {"statement": "SELECT 1 AS x FROM sys.objects"})
    assert S.denied_context(q2) == " (query blocking)"


@pytest.fixture
def jobs_stub(tds_sim_factory: Any) -> Iterator[Any]:
    egress.override_loopback(True)
    stub = tds_sim_factory("2022")
    yield stub
    egress.override_loopback(None)


async def _run_jobs(stub: Any, message: str) -> Any:
    stub.add_statement("jobs", JOBS, ["job_id", "name", "enabled", "last_run_outcome",
                                      "last_run_at"])  # fmt: skip
    stub.tables["jobs"] = {"error": (229, 14, message)}
    s = S.SqlSession()
    await s.open(
        DeviceRef(1, "sql", stub.host),
        {"auth": "sql", "username": stub.username, "password": stub.password,
         "port": stub.port, "encrypt": "mandatory", "verify_tls": False,
         "pinned_sha256": stub.cert_sha256},
    )  # fmt: skip
    fields = sql_query.validate_fields(
        {"engine": "mssql", "statement": JOBS,
         "columns": {c: c for c in ("job_id", "name", "enabled")}},
        "jobs",
    ).fields  # fmt: skip
    try:
        return await S.run_query(s, ResolvedQuery(1, "jobs", "sql_query", fields), ExecCtx())
    finally:
        await s.close()


async def test_229_through_the_driver_shows_names_and_the_query(jobs_stub: Any) -> None:
    """pytds hands the server's message over as sent: the names reach us, and only our own
    NL-3 sanitiser used to turn them into `?`."""
    r = await _run_jobs(jobs_stub, DENIED)
    assert r.status == "denied"
    assert r.message == (
        "SQL error 229: " + DENIED
        + " (query jobs, which reads msdb.dbo.sysjobs, msdb.dbo.sysjobhistory)"
    )  # fmt: skip


async def test_229_with_names_we_did_not_send_stays_masked(jobs_stub: Any) -> None:
    r = await _run_jobs(jobs_stub, DENIED.replace("'sysjobs'", "'secret_tbl'"))
    assert r.status == "denied" and "secret_tbl" not in r.message
    assert r.message.endswith("(query jobs, which reads msdb.dbo.sysjobs, msdb.dbo.sysjobhistory)")
