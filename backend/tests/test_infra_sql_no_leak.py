"""[infra-S5] NL-3 — no SQL text with literals, no connection string and no password outside
the request itself (architecture § IT.10.6). The flow runs with a password and a literal marker,
then every output is searched: logs (every logger at DEBUG, the driver's too), events, audit
rows, API answers, WebSocket frames, query results and the safety summary. Neither the
password, nor the marker, nor a `Password=` / `PWD=` fragment may appear.

Scope today (S5-02 / S5-04): the connection test (ok and failing), a collection job with a
statement that carries the marker in a literal (ok, refused before send, and a server error that
echoes it). Bind preview, exports and capture files join with S5-08 / S5-Q4."""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector.interface import (
    CollectJob,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    ResolvedQuery,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.kinds import sql_query
from netmon.util import egress
from tests.conftest import make_device, requires_db
from tests.test_infra_sql_conntest import sql_stub

MARKER = "LeakMark7Q"
FORBIDDEN_FRAGMENTS = re.compile(r"(?i)\b(password|pwd)\s*=")


def _assert_clean(where: str, blob: str, password: str) -> None:
    assert password not in blob, f"password in {where}"
    assert MARKER not in blob, f"literal marker in {where}"
    assert not FORBIDDEN_FRAGMENTS.search(blob), f"connection-string fragment in {where}"


def _statement() -> str:
    return f"SELECT name, state_desc FROM sys.databases WHERE name <> N'{MARKER}'"


def _query(statement: str) -> ResolvedQuery:
    f = sql_query.validate_fields(
        {"engine": "mssql", "statement": statement, "columns": {"name": "name"}}, "q"
    ).fields
    return ResolvedQuery(binding_id=9, query_id="databases", kind="sql_query", fields=f)


@requires_db
async def test_no_leak_connection_test_and_collection(
    rt: Any,
    admin: httpx.AsyncClient,
    tds_sim_factory: Any,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = sql_stub(tds_sim_factory)
    stub.add_statement("databases", _statement(), ["name", "state_desc"])
    pw = stub.password
    frames: list[str] = []
    real = rt.hub.broadcast

    def spy(kind: str, data: Any, *a: Any, **kw: Any) -> Any:
        frames.append(f"{kind} {data!r}")
        return real(kind, data, *a, **kw)

    monkeypatch.setattr(rt.hub, "broadcast", spy)
    answers: list[str] = []
    rt.features.values["infra_applications"] = True
    egress.override_loopback(True)
    caplog.set_level(logging.DEBUG)
    for name in ("pytds", "pytds.tls", "pytds.login"):  # our loader keeps them at WARNING
        logging.getLogger(name).setLevel(logging.WARNING)
    try:
        cred = {"username": stub.username, "password": pw, "port": stub.port,
                "verify_tls": False, "pinned_sha256": stub.cert_sha256}  # fmt: skip
        d = await make_device(admin, name="sql-leak", host=stub.host)
        r = await admin.put(f"/api/devices/{d['id']}/node-credentials/db",
                            json={"credentials": cred})  # fmt: skip
        answers.append(r.text)
        # the connection test: ok, then failing at login and at TLS
        for fault in (None, "login_failed", "tls"):
            stub.clear_faults()
            body: dict[str, Any] = {"kind": "db", "device_id": d["id"]}
            if fault == "login_failed":
                stub.set_fault("login_failed")
            if fault == "tls":
                body = {"kind": "db", "host": stub.host,
                        "credentials": {**cred, "pinned_sha256": "ab" * 32}}  # fmt: skip
            r = await admin.post("/api/connection-profiles/test", json=body)
            answers.append(r.text)
            assert r.status_code in (200, 502), r.text
        stub.clear_faults()
        # a collection job: ok, a statement refused before send, a server error echoing it
        stub.tables["databases"] = [{"name": "master", "state_desc": "ONLINE"}]
        pool = SessionPool()

        async def open_cred(_h: Any) -> dict[str, Any]:
            return {"auth": "sql", "username": stub.username, "password": pw,
                    "port": stub.port, "encrypt": "mandatory", "verify_tls": False,
                    "pinned_sha256": stub.cert_sha256}  # fmt: skip

        bad = _query(_statement())
        mutated = {**bad.fields, "statement": bad.fields["statement"] + "; DROP x"}
        bad = ResolvedQuery(bad.binding_id, "bad", bad.kind, mutated)
        echo = _query(_statement())
        results = []
        for qs in ([_query(_statement())], [bad]):
            job = CollectJob(CollectJob.new_id(), "db", DeviceRef(d["id"], "sql-leak", stub.host),
                             [9], qs, CredentialHandle("db", "node:1"), 20)  # fmt: skip
            results.append(await pool.run_job(job, ExecCtx(), open_cred))
        stub.tables["databases"] = {"error": (208, 16, f"Invalid object name '{MARKER}'.")}
        job = CollectJob(CollectJob.new_id(), "db", DeviceRef(d["id"], "sql-leak", stub.host),
                         [9], [echo], CredentialHandle("db", "node:1"), 20)  # fmt: skip
        results.append(await pool.run_job(job, ExecCtx(), open_cred))
        await pool.close()
        assert results[0].outcome == "ok"
        assert results[1].results[0].status == "error"
        assert results[2].results[0].status == "not_present"
        # the safety summary's line for the query
        answers.append(sql_query.describe(_query(_statement()).fields))
        # every output
        _assert_clean("API answers", "\n".join(answers), pw)
        _assert_clean("results", repr(results), pw)
        _assert_clean("logs", caplog.text, pw)
        _assert_clean("frames", "\n".join(frames), pw)
        async with rt.sessionmaker() as session:
            audit = (await session.execute(text("SELECT * FROM audit_log"))).all()
            events = (await session.execute(text("SELECT * FROM events"))).all()
        _assert_clean("audit", repr(audit), pw)
        _assert_clean("events", repr(events), pw)
        assert stub.violations == []
    finally:
        egress.override_loopback(None)
        rt.features.values.pop("infra_applications", None)
