"""[infra-S5] S5-01 kind `sql_query` (architecture § IT.10.2, IT.10.5, IT.10.6): field schema and
messages, the checker at load (every refusal is a load error), the switch for user files, the
check again on the rendered text before send, describe without literals (NL-3), grant text,
registry entry, and F0 template digests unchanged by the new kind."""

from __future__ import annotations

import copy
from typing import Any

import httpx
import pytest

from netmon.infra import denylist, kinds, sqlcheck
from netmon.infra.kinds import sql_query
from netmon.infra.kinds.base import KindFieldError
from netmon.templates import schema2
from tests.conftest import requires_db
from tests.schema2_cases import BASE, error_of, load

OK = {
    "engine": "mssql",
    "statement": "SELECT name, state_desc FROM sys.databases",
    "columns": {"name": "name", "state": "state_desc"},
}


def _v(**over: Any) -> Any:
    f = {**copy.deepcopy(OK), **over}
    return sql_query.validate_fields({k: v for k, v in f.items() if v is not _DROP}, "q")


_DROP = object()


# ------------------------------------------------------------------ fields
def test_valid_minimal() -> None:
    vf = _v()
    assert vf.fields == {
        "engine": "mssql",
        "database": None,
        "statement": OK["statement"],
        "numeric_params": {},
        "columns": {"name": "name", "state": "state_desc"},
        "max_rows": None,
        "instance": None,
        "port": None,
    }
    assert vf.row_fields == ("name", "state")
    assert vf.params_used == () and vf.param_fields == ()


def test_database_and_numeric_params() -> None:
    vf = _v(
        database={"param": "db"},
        statement="SELECT TOP ({param: n}) name FROM sys.objects WHERE object_id > {param:min_id}",
        columns={"name": "name"},
        max_rows=50,
    )
    assert vf.fields["database"] == {"param": "db"}
    assert vf.fields["numeric_params"] == {"n": {"param": "n"}, "min_id": {"param": "min_id"}}
    assert vf.params_used == ("db", "n", "min_id")
    assert vf.param_fields == (
        ("database", "db", ("string",)),
        ("numeric_params.n", "n", ("integer", "number")),
        ("numeric_params.min_id", "min_id", ("integer", "number")),
    )
    assert _v(database="msdb").fields["database"] == "msdb"
    assert _v(database="My DB-1").fields["database"] == "My DB-1"


DB_MSG = (
    "invalid value: a database name of 1-128 characters without brackets, quotes, ';' or "
    "control characters"
)


@pytest.mark.parametrize(
    ("over", "path", "message"),
    [
        ({"other": 1}, "q", "unknown key: other"),
        ({"cursor": {}}, "q.cursor", "invalid value: sql_query has no cursor yet"),
        ({"engine": _DROP}, "q", "missing key: engine"),
        ({"statement": _DROP}, "q", "missing key: statement"),
        ({"columns": _DROP}, "q", "missing key: columns"),
        ({"engine": "postgres"}, "q.engine", "invalid value: must be one of ('mssql',)"),
        ({"database": "x]; DROP"}, "q.database", DB_MSG),
        ({"database": "a'b"}, "q.database", DB_MSG),
        ({"database": ""}, "q.database", DB_MSG),
        ({"database": "x" * 129}, "q.database", DB_MSG),
        ({"database": " lead"}, "q.database", DB_MSG),
        ({"database": 5}, "q.database", DB_MSG),
        (
            {"database": {"param": "Bad"}},
            "q.database",
            "invalid value: invalid parameter name: Bad",
        ),
        ({"statement": 5}, "q.statement", "invalid value: must be a string"),
        ({"statement": "  "}, "q.statement", "invalid value: must not be empty"),
        ({"columns": {}}, "q.columns", "invalid value: must map 1-32 row fields"),
        (
            {"columns": {f"c{i}": "x" for i in range(33)}},
            "q.columns",
            "invalid value: must map 1-32 row fields",
        ),
        (
            {"columns": {"Bad": "x"}},
            "q.columns.Bad",
            "invalid value: field must match ^[a-z][a-z0-9_]{0,31}$",
        ),
        ({"columns": {"a": ""}}, "q.columns.a", "invalid value: must be 1-128 characters"),
        ({"columns": {"a": 3}}, "q.columns.a", "invalid value: must be a string"),
        ({"columns": []}, "q.columns", "invalid value: must be a mapping"),
        ({"max_rows": 0}, "q.max_rows", "invalid value: must be 1-1000000"),
        ({"max_rows": True}, "q.max_rows", "invalid value: must be an integer"),
        (
            {"statement": "SELECT {param: X} AS a"},
            "q.statement",
            "invalid value: invalid parameter name: X",
        ),
        (
            {"statement": "SELECT '{param: n}' AS a"},
            "q.statement",
            "invalid value: {param: key} only where a number stands in the statement",
        ),
        (
            {"statement": "SELECT 1 AS a -- {param: n}"},
            "q.statement",
            "invalid value: {param: key} only where a number stands in the statement",
        ),
    ],
)
def test_field_errors(over: dict[str, Any], path: str, message: str) -> None:
    with pytest.raises(KindFieldError) as e:
        _v(**over)
    assert (e.value.path, e.value.message) == (path, message)


# every rule of the checker surfaces unchanged as the load error of `statement`
REFUSED = [
    ("UPDATE t SET a = 1", "SQL statement refused: must start with SELECT or WITH (found UPDATE)"),
    ("SELECT 1; SELECT 2", "SQL statement refused: more than one statement (';' at position 8)"),
    (
        "SELECT 1 SELECT 2",
        "SQL statement refused: more than one statement (second SELECT at position 9)",
    ),
    (
        "SELECT 1\nGO\n",
        "SQL statement refused: more than one statement (GO batch separator at position 9)",
    ),  # noqa: E501
    ("SELECT a INTO t2 FROM t", "SQL statement refused: forbidden token INTO"),
    ("SELECT * FROM t WITH (UPDLOCK)", "SQL statement refused: forbidden token UPDLOCK"),
    ("SELECT * FROM sp_who", "SQL statement refused: forbidden token sp_who"),
    ("SELECT * FROM [xp_cmdshell]", "SQL statement refused: forbidden token xp_cmdshell"),
    ("SELECT 'abc", "SQL statement refused: unterminated string literal"),
    ("SELECT [abc", "SQL statement refused: unterminated quoted identifier"),
    ("SELECT 1 /* x", "SQL statement refused: unterminated comment"),
    ("SELECT * FROM OPENROWSET(x)", "SQL statement refused: forbidden token OPENROWSET"),
    (
        "SELECT t.text FROM sys.dm_exec_requests r "
        "CROSS APPLY sys.dm_exec_sql_text(r.sql_handle) t",
        "SQL statement refused: reads the SQL text of other sessions (dm_exec_sql_text)",
    ),
    (
        "SELECT r.sql_handle FROM sys.dm_exec_requests r",
        "SQL statement refused: reads the SQL text of other sessions (sql_handle)",
    ),
    (
        "SELECT event_info FROM sys.dm_exec_input_buffer(52, 0)",
        "SQL statement refused: reads the SQL text of other sessions (event_info)",
    ),
]


@pytest.mark.parametrize(("statement", "message"), REFUSED)
def test_checker_refusal_is_the_load_error(statement: str, message: str) -> None:
    with pytest.raises(KindFieldError) as e:
        _v(statement=statement)
    assert (e.value.path, e.value.message) == ("q.statement", message)


def test_bracket_identifier_is_mssql() -> None:
    """The query's engine decides the lexing: `[x;y]` is one identifier in SQL Server."""
    vf = _v(statement="SELECT [a;b] FROM sys.databases", columns={"a": "a;b"})
    assert vf.fields["statement"] == "SELECT [a;b] FROM sys.databases"


# ------------------------------------------------------------------ before send (IT.10.5 (2))
def test_prepare_renders_numbers_and_checks_again() -> None:
    f = _v(
        statement="SELECT TOP ({param: n}) name FROM sys.databases", columns={"n": "name"}
    ).fields
    f = {**f, "numeric_params": {"n": 10}}
    assert sql_query.prepare(f) == "SELECT TOP (10) name FROM sys.databases"
    assert sql_query.prepare({**f, "numeric_params": {"n": 2.5}}).endswith("(2.5) name FROM sys.databases")  # fmt: skip # noqa: E501
    for bad in ("1; DROP TABLE t", True, None, float("nan"), float("inf"), [1]):
        with pytest.raises(sqlcheck.SqlCheckError, match="is not a number"):
            sql_query.prepare({**f, "numeric_params": {"n": bad}})


def test_prepare_refuses_a_statement_changed_after_load() -> None:
    f = _v().fields
    for mutated in (
        "SELECT name FROM sys.databases; DROP TABLE t",
        "DELETE FROM t",
        "SELECT name FROM sys.databases WAITFOR DELAY '0:0:5'",
        "SELECT x FROM sys.dm_exec_sql_text(0x01)",
    ):
        with pytest.raises(sqlcheck.SqlCheckError):
            sql_query.prepare({**f, "statement": mutated})
    with pytest.raises(sqlcheck.SqlCheckError, match="unknown engine"):
        sql_query.prepare({**f, "engine": "mysql"})


def test_database_name_at_run_time() -> None:
    assert sql_query.database_name(None) is None
    assert sql_query.database_name("msdb") == "msdb"
    for bad in ("a]b", "a;b", "", "x" * 129, 3, "a\nb"):
        with pytest.raises(ValueError):
            sql_query.database_name(bad)


# ------------------------------------------------------------------ describe / grant (NL-3)
def test_describe_never_shows_literals() -> None:
    marker = "LEAKMARK_7f3"
    f = _v(
        statement=f"SELECT name FROM sys.databases WHERE name = N'{marker}' AND database_id > 4",
        columns={"name": "name"},
    ).fields
    d = sql_query.describe(f)
    assert marker not in d and "4" not in d.split("—", 1)[1]
    assert d.startswith("SQL (mssql) — SELECT name FROM sys.databases WHERE name = ?")
    assert len(d.split("— ", 1)[1]) <= sql_query.DESCRIBE_CHARS + 2
    assert sql_query.describe({**f, "database": "msdb"}).startswith("SQL (mssql) [msdb] — ")
    assert sql_query.describe({**f, "database": {"param": "db"}}).startswith(
        "SQL (mssql) [{param: db}] — "
    )
    # comments are dropped
    f2 = {**f, "statement": "SELECT 1 AS a -- secret 'x'\n"}
    assert "secret" not in sql_query.describe(f2)
    assert sql_query.masked("SELECT [a]]b] FROM t") == "SELECT [a]]b] FROM t"


def test_grant_text() -> None:
    g = sql_query.grant_text(_v().fields)
    assert set(g) == {"en", "he"}
    assert "GRANT VIEW SERVER STATE TO [<login>];" in g["en"]
    assert "msdb" not in g["en"] and "CONNECT ANY DATABASE" not in g["en"]
    g2 = sql_query.grant_text(
        _v(
            statement="SELECT database_name FROM msdb.dbo.backupset", columns={"d": "database_name"}
        ).fields
    )
    assert "SQLAgentReaderRole" in g2["en"] and "SQLAgentReaderRole" in g2["he"]
    # owner finding (error 229): the Agent role does not grant SELECT on the job tables
    for obj in ("backupset", "sysjobs", "sysjobhistory"):
        assert f"GRANT SELECT ON dbo.{obj} TO [<login>];" in g2["en"], obj
        assert f"GRANT SELECT ON dbo.{obj} TO [<login>];" in g2["he"], obj
    assert "GRANT CONNECT ANY DATABASE TO [<login>];" in g2["en"]


# ------------------------------------------------------------------ registry
def test_registry_entry() -> None:
    spec = kinds.REGISTRY["sql_query"]
    assert (spec.source, spec.safety_class, spec.user_authorable) == ("db", "R2", "switch")
    assert spec.deny_checks == (denylist.SQL,)
    assert spec.describe is sql_query.describe and spec.grant_text is sql_query.grant_text
    assert [f["name"] for f in spec.field_info] == [
        "engine", "database", "statement", "columns", "max_rows",
    ]  # fmt: skip
    assert all(set(f["help"]) == {"en", "he"} for f in spec.field_info)
    assert isinstance(spec.is_installed(), bool)
    assert "db" in kinds.SOURCES and "db" in schema2.SOURCES


def test_installed_follows_the_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib.util

    from netmon.infra.sql import client

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda n, *a: None if n == "pytds" else real(n, *a)
    )
    assert client.installed() is False
    assert kinds.REGISTRY["sql_query"].is_installed() is False


# ------------------------------------------------------------------ through the loader
def _sql_template(statement: str = OK["statement"]) -> dict[str, Any]:
    t = copy.deepcopy(BASE)
    t["requires"] = {"source": "db", "feature": "infra_applications"}
    t["queries"] = [
        {
            "id": "databases",
            "kind": "sql_query",
            "interval_s": 300,
            "engine": "mssql",
            "statement": statement,
            "columns": {"name": "name", "state": "state_desc"},
        }
    ]
    t["sensors"] = [
        {
            "id": "health",
            "name": {"en": "Health", "he": "Health (he)"},
            "query": "databases",
            "channels": [{"key": "state", "from": "state"}],
        }
    ]
    for k in ("instance_sets", "rollups", "views", "dashboards"):
        t[k] = []
    return t


def test_loader_shipped_user_switch() -> None:
    t = _sql_template()
    out = load(t, "shipped")
    q = out["queries"][0]
    assert (q["kind"], q["source"], q["row_fields"]) == ("sql_query", "db", ["name", "state"])
    # a user file: refused while the switch is OFF, loads while it is ON
    assert error_of(t, "user") == (
        "queries[0].kind",
        "user SQL is turned off (setting infra_user_sql_allowed)",
    )
    assert load(t, "user", user_sql_allowed=True)["queries"][0]["kind"] == "sql_query"
    # an edited statement in a user file with the switch OFF: still the switch refusal first
    edited = _sql_template("SELECT name, state_desc FROM sys.databases WHERE 1 = 1")
    assert error_of(edited, "user")[1] == "user SQL is turned off (setting infra_user_sql_allowed)"


@pytest.mark.parametrize(("statement", "message"), REFUSED)
def test_loader_reports_the_checker(statement: str, message: str) -> None:
    for source, kw in (("shipped", {}), ("user", {"user_sql_allowed": True})):
        assert error_of(_sql_template(statement), source, **kw) == (
            "queries[0].statement",
            message,
        )


def test_loader_numeric_param_types() -> None:
    t = _sql_template(
        "SELECT name, state_desc FROM sys.databases WHERE database_id > {param: inst}"
    )
    path, msg = error_of(t, "shipped")  # `inst` is a string param in BASE
    assert path == "queries[0].numeric_params.inst" and "number" in msg
    t2 = _sql_template(
        "SELECT name, state_desc FROM sys.databases WHERE database_id > {param: port}"
    )
    q = load(t2, "shipped")["queries"][0]
    assert q["fields"]["numeric_params"] == {"port": {"param": "port"}}


def test_safety_summary_line() -> None:
    from netmon.infra import safety

    s = safety.summary(load(_sql_template(), "shipped"), "builtin")
    assert s["kinds"] == [{"kind": "sql_query", "safety_class": "R2", "queries": 1}]
    assert s["reads"][0]["query_id"] == "databases"
    assert s["reads"][0]["what"].startswith("SQL (mssql) — SELECT name, state_desc")
    assert s["user_sql"] == 1


def test_f0_digests_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """A template without `sql_query` normalises (and digests) exactly as without the kind."""
    with_kind = schema2.template_digest(load(BASE))
    reg = {k: v for k, v in kinds.REGISTRY.items() if k != "sql_query"}
    monkeypatch.setattr(kinds, "REGISTRY", reg)
    assert schema2.template_digest(load(BASE)) == with_kind


# ------------------------------------------------------------------ capabilities (lead addition)
@pytest.fixture
def caps_stub(monkeypatch: pytest.MonkeyPatch) -> Any:
    from netmon.infra.servers import capabilities as caps

    def set_(windows: bool = True, ident: Any = None) -> None:
        caps.reset()
        monkeypatch.setattr(caps, "is_windows", lambda: windows)
        monkeypatch.setattr(caps, "in_container", lambda: False)
        monkeypatch.setattr(caps, "sspi_importable", lambda: True)
        monkeypatch.setattr(caps, "service_identity", lambda: ident)

    yield set_
    caps.reset()


@requires_db
async def test_kinds_db_service_identity(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, caps_stub: Any
) -> None:
    """`capabilities.db_service_identity` (same shape and condition as winrm's) while
    `infra_applications` is ON; absent while it is OFF."""
    from netmon.infra.servers import capabilities as caps

    rt.features.values["infra_storage"] = True  # some infra area ON, applications OFF
    try:
        caps_stub(ident=caps.Identity("CORP\\netmon$", "S-1-5-21-9", True))
        r = await admin.get("/api/infra/kinds")
        assert r.status_code == 200 and "db_service_identity" not in r.json()["capabilities"]
        rt.features.values["infra_applications"] = True
        body = (await admin.get("/api/infra/kinds")).json()
        assert body["capabilities"]["db_service_identity"] == {
            "available": True,
            "reason": None,
            "identity": "CORP\\netmon$",
        }
        assert "winrm_service_identity" not in body["capabilities"]  # servers OFF
        item = next(i for i in body["items"] if i["kind"] == "sql_query")
        assert (item["source"], item["safety_class"], item["user_authorable"]) == (
            "db", "R2", "switch",
        )  # fmt: skip
        v = (await viewer.get("/api/infra/kinds")).json()["capabilities"]
        assert v["db_service_identity"]["identity"] is None
        caps_stub(windows=False)
        got = (await admin.get("/api/infra/kinds")).json()["capabilities"]
        assert got["db_service_identity"] == {
            "available": False,
            "reason": "not_windows",
            "identity": None,
        }
    finally:
        rt.features.values.pop("infra_storage", None)
        rt.features.values.pop("infra_applications", None)


def test_instance_and_port_fields() -> None:
    """[S5-04] Several instances on one device: a query names its instance / port (typically
    from the binding's params); null = the credential's."""
    vf = _v(instance={"param": "instance"}, port={"param": "port"})
    assert (vf.fields["instance"], vf.fields["port"]) == ({"param": "instance"}, {"param": "port"})
    assert ("instance", "instance", ("string",)) in vf.param_fields
    assert ("port", "port", ("integer",)) in vf.param_fields
    vf = _v(instance="SQLEXPRESS", port=1500)
    assert sql_query.target_of(vf.fields) == ("SQLEXPRESS", 1500)
    assert sql_query.target_of(_v().fields) == (None, None)
    assert sql_query.target_of({"instance": "", "port": None}) == (None, None)  # param left empty
    for over, path in (
        ({"instance": "bad name"}, "q.instance"),
        ({"instance": "x;y"}, "q.instance"),
        ({"instance": 5}, "q.instance"),
        ({"port": 0}, "q.port"),
        ({"port": "1433"}, "q.port"),
        ({"port": {"param": "Bad"}}, "q.port"),
    ):
        with pytest.raises(KindFieldError) as e:
            _v(**over)
        assert e.value.path == path
