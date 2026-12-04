"""[infra-S5] S5-02 SQL session against the TDS stub (architecture § IT.10.3, IT.10.5, IT.10.6;
NL-2 / NL-3 / NL-4 parts of the session): TLS verified or pinned **before** LOGIN7 (the stub's
log shows no login packet otherwise), encryption always on, strict refused, one connection per
query with our session batch first, the checker again on the exact text sent, row cap and
cells, timeouts, login routing never followed, login failure not repeated, pytds missing →
not_installed, blocking work off the event loop."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from netmon.infra import sqlcheck
from netmon.infra.collector.interface import (
    CollectFailure,
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    ResolvedQuery,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.kinds import sql_query
from netmon.infra.sql import client, tls
from netmon.infra.sql import session as S
from netmon.infra.sql.client import SqlError
from netmon.util import egress

DBS = "SELECT name, state_desc FROM sys.databases"
COLUMNS = {"name": "name", "state": "state_desc"}
NAME = "sql.example.test"


# ------------------------------------------------------------------ fixtures
@pytest.fixture(autouse=True)
def loopback() -> Iterator[None]:
    egress.override_loopback(True)  # the stub listens on loopback
    yield
    egress.override_loopback(None)


@pytest.fixture(autouse=True)
def hooks() -> Iterator[S.Hooks]:
    saved = S.HOOKS
    S.HOOKS = S.Hooks()
    yield S.HOOKS
    S.HOOKS = saved


@pytest.fixture
def names(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Name → addresses for the egress resolver (the stub's certificate name)."""
    table: dict[str, list[str]] = {}
    real = egress._resolve

    async def fake(host: str, port: int) -> list[str]:
        if host in table:
            return list(table[host])
        return await real(host, port)

    monkeypatch.setattr(egress, "_resolve", fake)
    return table


@pytest.fixture
def stub(tds_sim_factory: Any, names: dict[str, list[str]]) -> Any:
    s = tds_sim_factory("2022", statements={"databases": (DBS, ["name", "state_desc"])})
    names[NAME] = list(s.addresses)
    return s


def secret(stub: Any, **kw: Any) -> dict[str, Any]:
    out = {
        "auth": "sql",
        "username": stub.username,
        "password": stub.password,
        "port": stub.port,
        "instance": None,
        "use_browser": False,
        "encrypt": "mandatory",
        "verify_tls": False,
        "pinned_sha256": stub.cert_sha256,
        "ca_pem": None,
    }
    out.update(kw)
    return out


def ca_pem(stub: Any) -> str:
    return Path(stub.ca_file).read_text(encoding="ascii")


def query(statement: str = DBS, **kw: Any) -> ResolvedQuery:
    f = sql_query.validate_fields(
        {"engine": "mssql", "statement": statement, "columns": COLUMNS, **kw}, "q"
    ).fields
    return ResolvedQuery(binding_id=7, query_id="databases", kind="sql_query", fields=f)


async def opened(stub: Any, host: str = NAME, **kw: Any) -> S.SqlSession:
    s = S.SqlSession()
    await s.open(DeviceRef(1, "sql1", host), secret(stub, **kw))
    return s


# ------------------------------------------------------------------ the normal path
async def test_query_one_connection_settings_first(stub: Any) -> None:
    s = await opened(stub)
    ctx = ExecCtx()
    await s.prepare_job([query()], ctx)
    r1 = await S.run_query(s, query(), ctx)
    r2 = await S.run_query(s, query(), ctx)
    await s.close()
    assert r1.status == "ok" and r2.status == "ok", (r1.message, r2.message)
    assert {"name": "master", "state": "ONLINE"} in r1.rows
    assert all(set(r) == {"name", "state"} for r in r1.rows)
    # one connection per query, each: prelogin → TLS → login7 → session batch → catalog
    stub.wait_for("close", 2)
    logins = stub.entries("login7")
    assert len(logins) == 2
    for e in logins:
        assert e["readonly_intent"] is True and e["encrypted"] is True
        assert e["user"] == stub.username and e["app_name"] == client.APP_NAME
        assert e["database"] == ""
    conns = sorted({e["conn"] for e in logins})
    for c in conns:
        st = [x for x in stub.stages(c) if x != "close"]
        assert st == ["connect", "prelogin", "tls_done", "login7", "login_ack", "batch", "batch"]
    kinds_ = [e["kind"] for e in stub.entries("batch")]
    assert kinds_ == ["session", "catalog", "session", "catalog"]
    assert stub.entries("batch")[0]["lock_timeout_ms"] == 5000
    assert stub.batches[0] == "SET NOCOUNT ON; SET LOCK_TIMEOUT 5000; SET DEADLOCK_PRIORITY LOW;"
    assert stub.violations == [] and stub.entries("trans") == []


async def test_use_database_and_lock_timeout_setting(stub: Any) -> None:
    s = await opened(stub)
    ctx = ExecCtx(sql_lock_timeout_ms=1234)
    r = await S.run_query(s, query(database="msdb"), ctx)
    assert r.status == "ok", r.message
    assert [e["kind"] for e in stub.entries("batch")] == ["session", "use", "catalog"]
    assert stub.entries("batch")[0]["lock_timeout_ms"] == 1234
    assert stub.batches[1] == "USE [msdb];"
    assert stub.violations == []


async def test_row_cap_truncated(stub: Any) -> None:
    s = await opened(stub)
    r = await S.run_query(s, query(max_rows=1), ExecCtx())
    assert r.status == "ok" and len(r.rows) == 1 and r.truncated is True
    r2 = await S.run_query(s, query(), ExecCtx(query_max_rows=2))
    assert len(r2.rows) == 2 and r2.truncated is True


def test_cells() -> None:
    import datetime as dt
    import uuid
    from decimal import Decimal

    assert S.cell(dt.datetime(2026, 1, 2, 3, 4, 5), 1024) == "2026-01-02T03:04:05"
    assert S.cell(Decimal("12"), 1024) == 12 and S.cell(Decimal("1.5"), 1024) == 1.5
    assert S.cell(b"\x01\x02", 1024) == "0x0102"
    u = uuid.uuid4()
    assert S.cell(u, 1024) == str(u)
    assert S.cell("x" * 2000, 1024) == "x" * 1024
    with pytest.raises(KeyError):
        S.map_rows({"a": "missing"}, ["b"], [[1]], 1024)
    assert S.map_rows({"a": "NAME"}, ["name"], [[1]], 1024) == [{"a": 1}]


# ------------------------------------------------------------------ TLS before LOGIN7
async def test_wrong_pin_no_login_packet(stub: Any) -> None:
    s = await opened(stub, pinned_sha256="00" * 32)
    with pytest.raises(CollectFailure) as e:
        await s.prepare_job([query()], ExecCtx())
    assert (e.value.step, e.value.error_class) == ("tls", "tls")
    assert tls.PIN_MISMATCH in str(e.value)
    stub.wait_for("close")
    assert stub.entries("tls_done") and stub.entries("login7") == []
    assert stub.login7_with_password() == 0
    # the next query of the job is not tried again
    r = await S.run_query(s, query(), ExecCtx())
    assert r.status == "error" and r.message.startswith("not run:")
    assert len(stub.entries("connect")) == 1


async def test_verify_with_the_ca(stub: Any) -> None:
    s = await opened(stub, verify_tls=True, pinned_sha256=None, ca_pem=ca_pem(stub))
    r = await S.run_query(s, query(), ExecCtx())
    assert r.status == "ok", r.message
    assert s.cert_sha256 == stub.cert_sha256
    # verify and pin together: both must pass
    s2 = await opened(stub, verify_tls=True, ca_pem=ca_pem(stub))
    assert (await S.run_query(s2, query(), ExecCtx())).status == "ok"


@pytest.mark.parametrize("variant", ["wrong_ca", "wrong_name", "expired"])
async def test_verify_refusals_no_login(stub: Any, variant: str) -> None:
    stub.set_fault("tls_cert", variant)
    s = await opened(stub, verify_tls=True, pinned_sha256=None, ca_pem=ca_pem(stub))
    with pytest.raises(SqlError) as e:
        await s.connect(ExecCtx())
    assert (e.value.step, e.value.reason) == ("tls", "tls")
    stub.wait_for("close")
    assert stub.entries("login7") == []


async def test_verify_without_the_ca_refused(stub: Any) -> None:
    s = await opened(stub, verify_tls=True, pinned_sha256=None)
    with pytest.raises(SqlError) as e:
        await s.connect(ExecCtx())
    assert e.value.step == "tls" and "verify failed" in e.value.message
    stub.wait_for("close")
    assert stub.entries("login7") == []


async def test_name_check_by_address(stub: Any) -> None:
    """Verification by an IP address: the certificate's IP SAN (the stub's cert has one)."""
    s = await opened(stub, host=stub.host, verify_tls=True, pinned_sha256=None,
                     ca_pem=ca_pem(stub))  # fmt: skip
    assert (await S.run_query(s, query(), ExecCtx())).status == "ok"


@pytest.mark.parametrize("fault", ["encrypt_not_sup", "encrypt_off"])
async def test_encryption_required(stub: Any, fault: str) -> None:
    stub.set_fault(fault)
    s = await opened(stub)
    with pytest.raises(SqlError) as e:
        await s.connect(ExecCtx())
    assert (e.value.step, e.value.reason) == ("tls", "encryption_required")
    stub.wait_for("close")
    assert stub.entries("login7") == []
    pre = stub.entries("prelogin")
    assert pre and pre[0]["client_encryption"] == "on"


async def test_strict_refused_before_any_packet(stub: Any) -> None:
    with pytest.raises(CollectFailure) as e:
        await opened(stub, encrypt="strict")
    assert (e.value.step, e.value.error_class) == ("tls", "strict_not_supported")
    with pytest.raises(SqlError) as e2:
        await S.open_connection(NAME, secret(stub, encrypt="strict"), S.SqlLimits())
    assert e2.value.reason == "strict_not_supported"
    assert stub.entries("connect") == []


def test_tls_context_and_policy() -> None:
    from OpenSSL import SSL

    p = tls.TlsPolicy.from_secret("h", {"verify_tls": False, "pinned_sha256": "AA:BB"})
    assert (p.verify, p.pinned_sha256) == (False, "aabb")
    # never unverified without a pin
    assert tls.TlsPolicy.from_secret("h", {"verify_tls": False}).verify is True
    with pytest.raises(tls.TlsRefused):
        tls.check_policy(tls.TlsPolicy("h", encrypt="off"))
    ctx = tls.context(tls.TlsPolicy("h"))
    assert isinstance(ctx, SSL.Context)


# ------------------------------------------------------------------ login
async def test_login_failed_counts_and_is_not_repeated(stub: Any) -> None:
    stub.set_fault("login_failed", number=18456, state=8)
    pool = SessionPool()
    job = CollectJob(
        job_id="j1",
        source="db",
        device=DeviceRef(1, "sql1", NAME),
        binding_ids=[7],
        queries=[query(), query()],
        credential=CredentialHandle("db", "node:1"),
        deadline_s=20,
    )

    async def open_cred(_h: Any) -> dict[str, Any]:
        return secret(stub)

    res = await pool.run_job(job, ExecCtx(), open_cred)
    await pool.close()
    assert res.outcome == "failed" and res.auth_failed is True
    assert (res.error.step, res.error.cls) == ("login", "auth_failed")
    assert "18456" in res.error.message and stub.password not in res.error.message
    assert stub.login7_with_password() == 1  # the password went once


async def test_wrong_password_session(stub: Any) -> None:
    s = await opened(stub, password="not-the-password")
    with pytest.raises(SqlError) as e:
        await s.connect(ExecCtx())
    assert (e.value.step, e.value.reason, e.value.number) == ("login", "login_failed", 18456)
    assert s.auth_failed is True
    assert "not-the-password" not in e.value.message
    assert stub.username in e.value.message  # the login name is kept
    r = await S.run_query(s, query(), ExecCtx())
    assert r.message == "not run: the login was refused"
    assert len(stub.entries("login7")) == 1


async def test_routing_never_followed(tds_sim_factory: Any, stub: Any) -> None:
    other = tds_sim_factory("2022")
    stub.set_fault("routing", to=(other.host, other.port))
    s = await opened(stub)
    with pytest.raises(SqlError) as e:
        await s.connect(ExecCtx())
    assert (e.value.step, e.value.reason) == ("login", "routing_refused")
    stub.wait_for("routing_sent")
    await asyncio.sleep(0.2)
    assert other.entries() == []  # no TCP connect, so certainly no LOGIN7 to the route target
    assert stub.login7_with_password() == 1


# ------------------------------------------------------------------ NL-4: check before send
async def test_statement_changed_before_send_is_refused(stub: Any, hooks: S.Hooks) -> None:
    hooks.before_send = lambda text: text + "; DROP TABLE t"
    s = await opened(stub)
    r = await S.run_query(s, query(), ExecCtx())
    assert r.status == "error" and r.message.startswith("not sent: SQL statement refused")
    assert "DROP" not in r.message
    stub.wait_for("close")
    assert [e["kind"] for e in stub.entries("batch")] == ["session"]  # never written
    assert stub.violations == []


async def test_refused_statement_never_connects(stub: Any) -> None:
    s = await opened(stub)
    q = query()
    bad = ResolvedQuery(
        q.binding_id, q.query_id, q.kind, {**q.fields, "statement": "DELETE FROM t"}
    )
    r = await S.run_query(s, bad, ExecCtx())
    assert r.status == "error" and "must start with SELECT" in r.message
    assert stub.entries("connect") == []

    class Fake:
        sent: list[str] = []

        def batch(self, sql: str, _san: Any) -> None:
            self.sent.append(sql)

        def query(self, sql: str, *_a: Any) -> Any:  # pragma: no cover - never reached
            self.sent.append(sql)

    fake = Fake()
    with pytest.raises(sqlcheck.SqlCheckError):
        S._run_blocking(fake, "SELECT 1; SELECT 2", None, S.SqlLimits(), 1, None)  # type: ignore[arg-type]
    assert fake.sent == [S.settings_batch(S.SqlLimits())]


def test_use_batch_quotes() -> None:
    assert S.use_batch("My DB") == "USE [My DB];"
    for bad in ("a]b", "x;y", "a'b"):
        with pytest.raises(ValueError):
            S.use_batch(bad)


# ------------------------------------------------------------------ timeouts, errors
async def test_statement_timeout(stub: Any) -> None:
    stub.set_fault("slow_query", seconds=5)
    s = await opened(stub)
    t0 = time.monotonic()
    r = await S.run_query(s, query(), ExecCtx(sql_statement_timeout_s=1))
    assert r.status == "timeout", r.message
    assert time.monotonic() - t0 < 4


async def test_lock_timeout_is_a_timeout(stub: Any) -> None:
    stub.set_fault("lock_timeout")
    s = await opened(stub)
    r = await S.run_query(s, query(), ExecCtx())
    assert r.status == "timeout" and r.message.startswith("SQL error 1222")


async def test_hang_does_not_block_the_loop(stub: Any) -> None:
    """A server that stops answering: the query is cancelled by the pool's deadline while the
    event loop keeps running (driver work is in the thread pool)."""
    stub.set_fault("hang", "batch")
    s = await opened(stub)
    ticks = 0

    async def ticker() -> None:
        nonlocal ticks
        while True:
            await asyncio.sleep(0.05)
            ticks += 1

    t = asyncio.create_task(ticker())
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(S.run_query(s, query(), ExecCtx()), 1.0)
    t.cancel()
    assert time.monotonic() - t0 < 3 and ticks >= 10


def test_status_and_sanitize() -> None:
    assert S.status_of(SqlError("query", "", "x", number=229)) == "denied"
    assert S.status_of(SqlError("query", "", "x", number=208)) == "not_present"
    assert S.status_of(SqlError("query", "", "x", number=1222)) == "timeout"
    assert S.status_of(SqlError("query", "timeout", "x")) == "timeout"
    assert S.status_of(SqlError("query", "", "x", number=50000)) == "error"
    msg = "Login failed for user 'netmon'. Reason: password 'Secr3t!' near 42 in [tbl]"
    out = S.sanitize(msg, "netmon")
    assert "'netmon'" in out and "Secr3t" not in out and "42" not in out and "tbl" not in out
    assert len(S.sanitize("x" * 1000)) == S.SANITIZED_MAX


# ------------------------------------------------------------------ not installed, logging
async def test_not_installed(monkeypatch: pytest.MonkeyPatch, stub: Any) -> None:
    monkeypatch.setattr(client, "installed", lambda: False)
    with pytest.raises(CollectFailure) as e:
        await opened(stub)
    assert (e.value.step, e.value.error_class) == ("connect", "not_installed")
    pool = SessionPool()
    job = CollectJob("j2", "db", DeviceRef(1, "sql1", NAME), [7], [query()],
                     CredentialHandle("db", "node:1"), 10)  # fmt: skip
    res = await pool.run_job(job, ExecCtx())
    assert (res.error.step, res.error.cls) == ("connect", "not_installed")
    assert stub.entries("connect") == []


def test_driver_logs_quiet(caplog: pytest.LogCaptureFixture) -> None:
    """pytds logs query texts at INFO: kept at WARNING by our loader (NL-3)."""
    client.load()
    for name in ("pytds", "pytds.tls", "pytds.login"):
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("pytds").info("Sending query SELECT 'marker'")
    assert "marker" not in caplog.text


def test_login_params_repr_hides_password() -> None:
    p = client.LoginParams(server_name="h", username="u", password="pw-secret-1")
    assert "pw-secret-1" not in repr(p)


@pytest.mark.parametrize("number", [18456, 18470, 18486, 4060, 18452])
async def test_login_error_number_kept(stub: Any, number: int) -> None:
    """QA4 finding (i): pytds's connect() hides non-18456 login numbers in a TimeoutError's
    `__cause__`; our own login step reports the server's number (connect() is never used)."""
    stub.set_fault("login_failed", number=number, state=1)
    s = await opened(stub)
    with pytest.raises(SqlError) as e:
        await s.connect(ExecCtx())
    assert (e.value.step, e.value.number) == ("login", number)
    want = "login_failed" if number in client.LOGIN_FAILED_NUMBERS else "login"
    assert e.value.reason == want
    assert s.auth_failed is (want == "login_failed")


def test_pytds_host_check_never_used() -> None:
    """QA4 finding (ii): pytds's validate_host breaks on SAN-only certificates with pyOpenSSL
    26; it is never set (and no pytds CA file / context): our tls.check_peer checks the name."""
    pytds = client.load()
    p = client.LoginParams(server_name="sql.example.test", username="u", password="p")
    login = client._login_object(pytds, p, tls.context(tls.TlsPolicy("sql.example.test")))
    assert login.validate_host is False and login.cafile is None
    assert login.enc_login_only is False and login.readonly is True
    from pytds import tds_base

    assert login.enc_flag == tds_base.PreLoginEnc.ENCRYPT_ON


# ------------------------------------------------------------------ S5-04 several instances
def test_secret_for_targets() -> None:
    base = {"port": 1433, "instance": None, "use_browser": False, "password": "x"}
    assert S.secret_for(base, S.CREDENTIAL) == base
    assert S.secret_for(base, (None, 1500))["port"] == 1500
    t = S.secret_for(base, ("INST2", 1501))
    assert (t["instance"], t["port"]) == ("INST2", 1501)
    with pytest.raises(SqlError) as e:  # a named instance without a port and no Browser
        S.secret_for(base, ("INST2", None))
    assert e.value.reason == "instance_not_found"
    t = S.secret_for({**base, "use_browser": True}, ("INST2", None))
    assert (t["instance"], t["port"]) == ("INST2", None)  # the Browser answers the port
    own = {**base, "instance": "INST1", "port": 1600}
    assert S.secret_for(own, ("inst1", None))["port"] == 1600  # its own instance: its port


async def test_two_instances_one_device(tds_sim_factory: Any, names: dict[str, list[str]]) -> None:
    """Two instances on one host (ports): each query reaches its own; a TLS failure of one
    marks only that one; privilege reports are kept per instance."""
    from netmon.infra.sql import privileges as P
    from tests.test_infra_sql_conntest import register_privileges

    a = tds_sim_factory("2022", statements={"databases": (DBS, ["name", "state_desc"])})
    b = tds_sim_factory("2019", statements={"databases": (DBS, ["name", "state_desc"])},
                        profile="sysadmin", password=a.password)  # fmt: skip
    b.pki, b.cert_sha256 = a.pki, a.cert_sha256  # one machine: one certificate
    for st in (a, b):
        register_privileges(st)
    names[NAME] = [a.host]
    s = await opened(a)
    qa, qb = query(port=a.port), query(instance="INST2", port=b.port)
    ctx = ExecCtx()
    await s.prepare_job([qa, qb], ctx)  # two targets: nothing pre-opened
    assert s._ready is None
    ra, rb = await S.run_query(s, qa, ctx), await S.run_query(s, qb, ctx)
    assert ra.status == "ok" and rb.status == "ok", (ra.message, rb.message)
    assert len(a.entries("login7")) == 1 and len(b.entries("login7")) == 1
    assert s.target_keys([qa, qb, qa]) == [(None, a.port), ("INST2", b.port)]
    reps = await P.check_targets(s, s.target_keys([qa, qb]))
    assert reps[(None, a.port)]["state"] == "read_only"
    assert reps[("INST2", b.port)]["state"] == "excess"
    assert s.privilege_reports == reps
    # a TLS failure of instance B: B is marked, A keeps working in the same job
    b.set_fault("tls_cert", "wrong_ca")
    s2 = await opened(a)
    rb2 = await S.run_query(s2, qb, ctx)
    assert rb2.status == "error"
    assert ("INST2", b.port) in s2.downs and (None, a.port) not in s2.downs
    assert (await S.run_query(s2, qa, ctx)).status == "ok"
    rb3 = await S.run_query(s2, qb, ctx)
    assert rb3.message.startswith("not run:")
    assert a.violations == [] and b.violations == []
