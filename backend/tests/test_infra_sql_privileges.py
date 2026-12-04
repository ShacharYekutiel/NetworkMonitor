"""[infra-S5] S5-04 the SQL Server excess-rights check (architecture § IT.10.7; S1 decision 4):
pure classification per login profile (read-only, sysadmin, db_owner in one database, a write
grant, unreadable → unknown), the read sets including every `VIEW …` permission (SQL Server's
2016 `public` defaults and the 2022 split names: lead-accepted default), the digest, the
per-connection call plan in batches, the statements pass the checker, and the reader against a
connection that switches databases with our `USE` (and against the TDS stub for the server
reads)."""

from __future__ import annotations

from typing import Any

import pytest

from netmon.infra.kinds import sql_query
from netmon.infra.sql import privileges as P
from netmon.infra.sql import session as S
from netmon.infra.sql.client import SqlError
from netmon.util import egress

READ_SERVER = ["CONNECT SQL", "VIEW ANY DATABASE", "VIEW SERVER STATE", "VIEW ANY DEFINITION",
               "CONNECT ANY DATABASE"]  # fmt: skip
READ_DB = ["CONNECT", "SELECT", "VIEW DATABASE STATE", "VIEW DEFINITION", "SHOWPLAN"]
# SQL Server's defaults granted to `public` (2016+) and the 2022 split permissions: all reads
PUBLIC_2016 = ["VIEW ANY COLUMN ENCRYPTION KEY DEFINITION", "VIEW ANY COLUMN MASTER KEY DEFINITION"]
SPLIT_2022_SERVER = [
    "VIEW SERVER PERFORMANCE STATE", "VIEW SERVER SECURITY STATE",
    "VIEW ANY SECURITY DEFINITION", "VIEW ANY PERFORMANCE DEFINITION",
    "VIEW ANY ERROR LOG", "VIEW ANY CRYPTOGRAPHICALLY SECURED DEFINITION",
]  # fmt: skip
SPLIT_2022_DB = ["VIEW DATABASE PERFORMANCE STATE", "VIEW DATABASE SECURITY STATE",
                 "VIEW SECURITY DEFINITION", "VIEW PERFORMANCE DEFINITION",
                 "VIEW CRYPTOGRAPHICALLY SECURED DEFINITION"]  # fmt: skip
DBS = ["master", "msdb", "qa_app", "qa_hr"]


def _perms(names: list[str]) -> list[dict[str, Any]]:
    return [{"permission_name": n} for n in names]


def _roles(**on: bool) -> list[dict[str, Any]]:
    return [{"role": r, "is_member": int(on.get(r, False))} for r in P.SERVER_ROLES]


def _db_roles(db: str, **on: bool) -> dict[str, Any]:
    return {"database_name": db, **{r: int(on.get(r, False)) for r in P.DB_ROLES}}


# ------------------------------------------------------------------ pure
def test_read_sets_include_defaults_and_split_names() -> None:
    for p in [*READ_SERVER, *SPLIT_2022_SERVER]:
        assert P.is_read_permission(p, P.SERVER_READ_SET), p
    for p in [*READ_DB, *PUBLIC_2016, *SPLIT_2022_DB]:
        assert P.is_read_permission(p, P.DB_READ_SET), p
    for p in ("CONTROL SERVER", "ALTER ANY LOGIN", "ALTER ANY DATABASE", "SHUTDOWN",
              "ADMINISTER BULK OPERATIONS", "AUTHENTICATE SERVER"):  # fmt: skip
        assert not P.is_read_permission(p, P.SERVER_READ_SET), p
    for p in ("INSERT", "UPDATE", "DELETE", "ALTER", "CONTROL", "EXECUTE", "CREATE TABLE",
              "TAKE OWNERSHIP", "IMPERSONATE"):  # fmt: skip
        assert not P.is_read_permission(p, P.DB_READ_SET), p


def test_profiles_classified() -> None:
    # read-only: the setup guide's grants plus the defaults
    srv = P.server_entries(_roles(), _perms([*READ_SERVER, *SPLIT_2022_SERVER]))
    dbs = P.database_entries("qa_app", _db_roles("qa_app"), _perms([*READ_DB, *PUBLIC_2016]))
    assert srv == [] and dbs == []
    rep = P.report(srv + dbs)
    assert (rep["state"], rep["method"], rep["excess"], rep["digest"]) == (
        "read_only", "sql_permissions", [], None,
    )  # fmt: skip
    # sysadmin
    srv = P.server_entries(_roles(sysadmin=True), _perms([*READ_SERVER, "CONTROL SERVER"]))
    assert srv == ["server permission CONTROL SERVER", "server role sysadmin"]
    # db_owner in one database
    e = P.database_entries("qa_app", _db_roles("qa_app", db_owner=True), _perms(["CONTROL"]))
    assert e == ["qa_app: CONTROL", "qa_app: role db_owner"]
    # a write grant
    e = P.database_entries("qa_hr", _db_roles("qa_hr"), _perms(["SELECT", "insert", "UPDATE"]))
    assert e == ["qa_hr: INSERT", "qa_hr: UPDATE"]
    rep = P.report(e)
    assert rep["state"] == "excess" and [x["privilege"] for x in rep["excess"]] == e
    assert all(x["entities"] == [] and x["more"] == 0 for x in rep["excess"])
    # unreadable
    u = P.report(None)
    assert (u["state"], u["method"], u["digest"]) == ("unknown", "none", None)


def test_digest_stable() -> None:
    a = P.report(["b: INSERT", "server role sysadmin", "a: role db_owner"])
    b = P.report(["a: role db_owner", "server role sysadmin", "b: INSERT", "b: INSERT"])
    assert (
        a["digest"]
        == b["digest"]
        == P.digest(["a: role db_owner", "b: INSERT", "server role sysadmin"])
    )
    assert len(a["digest"]) == 64
    assert P.report(["b: UPDATE"])["digest"] != a["digest"]


def test_call_plan_batches() -> None:
    assert P.batches(DBS, 3) == [["master", "msdb", "qa_app"], ["qa_hr"]]
    assert P.batches(DBS, 100) == [DBS]
    assert P.batches([], 5) == []
    assert P.batches(DBS, 0) == [DBS]  # unset: the default batch


def test_statements_pass_the_checker() -> None:
    for qid, text in P.STATEMENTS.items():
        sql_query.check(text)  # raises on a refusal
        assert "sql_text" not in text.lower(), qid


# ------------------------------------------------------------------ the reader (adapter boundary)
class FakeConn:
    """A connection at the adapter boundary: answers our statements per current database (the
    `USE` batch), refuses what is configured, records every batch."""

    def __init__(
        self,
        server_roles: list[dict[str, Any]],
        server_perms: list[str],
        per_db: dict[str, tuple[dict[str, Any], list[str]]],
        refuse: set[str] = frozenset(),  # type: ignore[assignment]
    ) -> None:
        self.server_roles = server_roles
        self.server_perms = server_perms
        self.per_db = per_db
        self.refuse = set(refuse)
        self.db = "master"
        self.sent: list[str] = []
        self.closed = False
        self.cert_sha256 = "00" * 32

    def batch(self, sql: str, _san: Any) -> None:
        self.sent.append(sql)
        if sql.startswith("USE ["):
            self.db = sql[5:-2]

    def query(self, sql: str, _max: int, _san: Any) -> tuple[list[str], list[list[Any]], bool]:
        self.sent.append(sql)
        qid = next(k for k, v in P.STATEMENTS.items() if v == sql)
        if qid in self.refuse or f"{self.db}:{qid}" in self.refuse:
            raise SqlError("query", "", "permission denied", number=297 if "server" in qid else 229)
        if qid == "server_roles":
            return (
                ["role", "is_member"],
                [[r["role"], r["is_member"]] for r in self.server_roles],
                False,
            )  # noqa: E501
        if qid == "server_permissions":
            return ["permission_name"], [[p] for p in self.server_perms], False
        if qid == "privilege_databases":
            return ["name"], [[d] for d in self.per_db], False
        roles, perms = self.per_db[self.db]
        if qid == "db_roles":
            cols = list(roles)
            return cols, [[roles[c] for c in cols]], False
        return ["database_name", "permission_name"], [[self.db, p] for p in perms], False

    def close(self) -> None:
        self.closed = True

    def abort(self) -> None:  # pragma: no cover
        pass


class FakeSession:
    def __init__(self, make: Any, batch: int = 100) -> None:
        self.make = make
        self.opened: list[FakeConn] = []
        self.limits = S.SqlLimits(privilege_db_batch=batch)
        self.login = "netmon_reader"

    async def connect(self, _ctx: Any = None, _key: Any = None) -> FakeConn:
        c = self.make()
        self.opened.append(c)
        return c


def _db_owner_in_one() -> FakeConn:
    per_db = {d: (_db_roles(d), [*READ_DB, *PUBLIC_2016]) for d in DBS}
    per_db["qa_app"] = (_db_roles("qa_app", db_owner=True, db_datawriter=True),
                        [*READ_DB, "INSERT", "ALTER"])  # fmt: skip
    return FakeConn(_roles(), READ_SERVER, per_db)


async def test_reader_switches_databases_in_batches() -> None:
    sess = FakeSession(_db_owner_in_one, batch=3)
    rep = await P.check(sess)
    assert rep["state"] == "excess"
    assert [e["privilege"] for e in rep["excess"]] == [
        "qa_app: ALTER", "qa_app: INSERT", "qa_app: role db_datawriter", "qa_app: role db_owner",
    ]  # fmt: skip
    # two connections (batches of 3 of 4 databases), each closed; our USE between databases
    assert len(sess.opened) == 2 and all(c.closed for c in sess.opened)
    first, second = sess.opened
    assert first.sent[0] == S.settings_batch(sess.limits)
    assert [s for s in first.sent if s.startswith("USE")] == [
        "USE [master];", "USE [msdb];", "USE [qa_app];",
    ]  # fmt: skip
    assert [s for s in second.sent if s.startswith("USE")] == ["USE [qa_hr];"]
    assert second.sent[0] == S.settings_batch(sess.limits)
    # nothing but the fixed statements and our own batches
    ours = set(P.STATEMENTS.values())
    for c in sess.opened:
        for s in c.sent:
            assert s in ours or s.startswith(("USE [", "SET NOCOUNT ON;")), s


async def test_reader_read_only_and_sysadmin() -> None:
    def ro() -> FakeConn:
        return FakeConn(_roles(), [*READ_SERVER, *SPLIT_2022_SERVER],
                        {d: (_db_roles(d), [*READ_DB, *PUBLIC_2016, *SPLIT_2022_DB])
                         for d in DBS})  # fmt: skip

    rep = await P.check(FakeSession(ro))
    assert rep["state"] == "read_only" and rep["excess"] == []

    def sa() -> FakeConn:
        per_db = {d: (_db_roles(d, db_owner=True), [*READ_DB, "CONTROL"]) for d in DBS}
        return FakeConn(_roles(sysadmin=True), [*READ_SERVER, "CONTROL SERVER"], per_db)

    rep = await P.check(FakeSession(sa))
    priv = [e["privilege"] for e in rep["excess"]]
    assert "server role sysadmin" in priv and "msdb: role db_owner" in priv


async def test_reader_unreadable_is_unknown_and_partial_notes() -> None:
    def denied() -> FakeConn:
        c = _db_owner_in_one()
        c.refuse = {"server_roles"}
        return c

    rep = await P.check(FakeSession(denied))
    assert (rep["state"], rep["method"]) == ("unknown", "none")

    # one database refused: a note, never an excess, the rest classified
    def one_db() -> FakeConn:
        c = _db_owner_in_one()
        c.refuse = {"qa_hr:db_roles"}
        return c

    rep = await P.check(FakeSession(one_db))
    assert rep["state"] == "excess" and "database_unreadable: qa_hr" in rep["notes"]

    # a database name our USE cannot quote is noted, never sent
    def odd() -> FakeConn:
        c = _db_owner_in_one()
        c.per_db["we]ird"] = (_db_roles("we]ird"), READ_DB)
        return c

    sess = FakeSession(odd)
    rep = await P.check(sess)
    assert "database_not_checked: we]ird" in rep["notes"]
    assert not any("we]ird" in s for c in sess.opened for s in c.sent)


async def test_reader_connect_failure_is_unknown() -> None:
    class Down(FakeSession):
        async def connect(self, _ctx: Any = None, _key: Any = None) -> FakeConn:
            raise SqlError("connect", "refused", "the connection was refused")

    rep = await P.check(Down(_db_owner_in_one))
    assert rep["state"] == "unknown" and "connect failed" in rep["detail"]


# ------------------------------------------------------------------ against the TDS stub
@pytest.mark.parametrize(
    ("profile", "state", "has"),
    [("readonly", "read_only", None), ("sysadmin", "excess", "server role sysadmin"),
     ("unreadable", "unknown", None)],
)  # fmt: skip
async def test_server_reads_against_the_stub(
    tds_sim_factory: Any, profile: str, state: str, has: str | None
) -> None:
    stub = tds_sim_factory("2022", profile=profile)
    from tests.test_infra_sql_conntest import register_privileges

    register_privileges(stub)
    egress.override_loopback(True)
    try:
        sess = S.SqlSession()
        from netmon.infra.collector.interface import DeviceRef

        await sess.open(
            DeviceRef(1, "x", stub.host),
            {"auth": "sql", "username": stub.username, "password": stub.password,
             "port": stub.port, "encrypt": "mandatory", "verify_tls": False,
             "pinned_sha256": stub.cert_sha256},
        )  # fmt: skip
        rep = await P.check(sess)
    finally:
        egress.override_loopback(None)
    assert rep["state"] == state, rep
    if has:
        assert has in [e["privilege"] for e in rep["excess"]]
    assert stub.violations == []
