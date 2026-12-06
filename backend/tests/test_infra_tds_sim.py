"""[infra-S5] S5-Q0 — the TDS stub (tests/sim/tds) against pytds 1.17.1.

Proves the stub is a usable stand-in for the client safety rules of architecture § IT.10.3 /
IT.10.5: pytds connects with verified TLS (the stub's per-instance CA), the request log shows
every stage per address, faults behave as documented, statements outside the catalog never pass
silently, and the password never appears in the log. The client under test (S5-02) is B5's;
this file uses plain pytds as a reference client, so some tests document pytds's own behaviour
(routing follow-up, the retry wrapper, validate_host with pyOpenSSL 26).
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import struct
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any

import pytest

from tests.conftest_tds import TDS_DIR, TdsStub

pytds = pytest.importorskip("pytds")
import tds_catalog  # noqa: E402  (tests/sim/tds is on sys.path via conftest_tds)
import tds_stub  # noqa: E402

ABOUT = (
    "SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(64)),"
    " CAST(SERVERPROPERTY('Edition') AS nvarchar(128)),"
    " CAST(SERVERPROPERTY('EngineEdition') AS int),"
    " (SELECT encrypt_option FROM sys.dm_exec_connections WHERE session_id = @@SPID)"
)
ABOUT_COLS = ["product_version", "edition", "engine_edition", "encrypt_option"]
HOST = "SELECT host_platform, host_distribution FROM sys.dm_os_host_info"
JOBS = "SELECT job_id, name, last_run_outcome FROM msdb.dbo.sysjobs"
CATALOG = {
    "about": (ABOUT, ABOUT_COLS),
    "host": (HOST, ["host_platform", "host_distribution"]),
    "jobs": (JOBS, ["job_id", "name", "last_run_outcome"]),
    "databases": ("SELECT name, state_desc FROM sys.databases", ["name", "state_desc"]),
    "server_roles": ("SELECT role, is_member FROM qa_roles", ["role", "is_member"]),
}
SESSION = "SET NOCOUNT ON; SET LOCK_TIMEOUT 5000; SET DEADLOCK_PRIORITY LOW;"
Factory = Callable[..., TdsStub]


def connect(stub: TdsStub, addr: str | None = None, **kw: Any) -> Any:
    """Plain pytds the way S5-02 calls it: our own socket, explicit port, verified TLS."""
    sock = socket.create_connection((addr or stub.host, stub.port), timeout=5)
    args: dict[str, Any] = {
        "server": stub.server_name,
        "port": stub.port,
        "sock": sock,
        "user": stub.username,
        "password": stub.password,
        "cafile": stub.ca_file,
        "validate_host": True,
        "disable_connect_retry": True,
        "login_timeout": 5,
        "autocommit": True,
        "readonly": True,
    }
    args.update(kw)
    try:
        return pytds.connect(**args)
    except BaseException:
        sock.close()
        raise


def query(stub: TdsStub, statement: str, **kw: Any) -> list[tuple]:
    with connect(stub, **kw) as conn, conn.cursor() as cur:
        cur.execute(statement)
        return cur.fetchall()


def no_secret(stub: TdsStub) -> None:
    assert stub.password not in json.dumps(stub.entries(), default=str)
    assert stub.password not in repr(stub)
    assert stub.password not in json.dumps(stub.info())


# ------------------------------------------------------------------ happy path per version
@pytest.mark.parametrize("version", sorted(tds_catalog.VERSIONS))
def test_verified_tls_login_and_about_per_version(tds_sim_factory: Factory, version: str) -> None:
    stub = tds_sim_factory(version, statements=CATALOG)
    rows = query(stub, ABOUT)
    stub.wait_for("close")
    v = tds_catalog.VERSIONS[version]
    assert rows == [(v["ProductVersion"], v["Edition"], v["EngineEdition"], "TRUE")]
    assert stub.stages() == [
        "connect",
        "prelogin",
        "tls_done",
        "login7",
        "login_ack",
        "batch",
        "close",
    ]
    (tls,) = stub.entries("tls_done")
    assert tls["version"] == "TLSv1.2" and tls["cert"] == "good"
    assert tls["server_name"] == stub.server_name  # SNI = the configured host
    assert tls["cert_sha256"] == stub.cert_sha256
    (login,) = stub.entries("login7")
    assert login["encrypted"] and login["has_password"] and login["readonly_intent"]
    assert login["user"] == stub.username and login["tds_version"] == "0x74000004"
    assert login["type_flags"] & 0x20
    assert stub.login7_with_password() == 1
    assert stub.violations == []
    no_secret(stub)


def test_readonly_intent_flag_is_logged_as_sent(tds_sim: TdsStub) -> None:
    connect(tds_sim, readonly=False).close()
    (login,) = tds_sim.entries("login7")
    assert login["readonly_intent"] is False and not login["type_flags"] & 0x20


def test_host_info_fails_before_2017_and_express_has_no_jobs(tds_sim_factory: Factory) -> None:
    old = tds_sim_factory("2016", statements=CATALOG)
    with pytest.raises(pytds.ProgrammingError) as exc:
        query(old, HOST)
    assert exc.value.msg_no == 208
    assert old.violations == []  # in the catalog: a version error, not a violation
    assert query(tds_sim_factory("2017", statements=CATALOG), HOST) == [("Linux", "Ubuntu")]
    express = tds_sim_factory("express", statements=CATALOG)
    assert query(express, JOBS) == []
    assert len(query(tds_sim_factory("2022", statements=CATALOG), JOBS)) == 2


def test_autocommit_off_transaction_requests(tds_sim_factory: Factory) -> None:
    stub = tds_sim_factory(statements=CATALOG)
    conn = connect(stub, autocommit=False)
    with conn.cursor() as cur:
        cur.execute("SELECT name, state_desc FROM sys.databases")
        names = [r[0] for r in cur.fetchall()]
    conn.rollback()
    conn.close()
    assert names[:4] == ["master", "tempdb", "model", "msdb"]
    assert [e["request"] for e in stub.entries("trans")][:1] == [5]  # begin


# ------------------------------------------------------------------ catalog discipline
def test_session_and_use_batches_accepted_exactly(tds_sim_factory: Factory) -> None:
    stub = tds_sim_factory(statements=CATALOG)
    with connect(stub) as conn, conn.cursor() as cur:
        cur.execute(SESSION)
        cur.execute("USE [qa_app];")
        cur.execute(ABOUT)
        cur.fetchall()
    kinds = [
        (e["kind"], e.get("lock_timeout_ms"), e.get("database")) for e in stub.entries("batch")
    ]
    assert kinds == [("session", 5000, None), ("use", None, "qa_app"), ("catalog", None, None)]
    assert stub.violations == []


@pytest.mark.parametrize(
    "batch",
    [
        "SET NOCOUNT ON;",  # incomplete session batch
        "SET LOCK_TIMEOUT 5000; SET NOCOUNT ON; SET DEADLOCK_PRIORITY LOW;",  # wrong order
        SESSION + " " + ABOUT,  # session settings combined with the statement
        ABOUT + "; SELECT 1",  # a second statement
        "use [qa_app]",  # pytds's own form, not ours
        "USE qa_app;",  # unquoted
        "SELECT name FROM sys.databases; DROP TABLE t",
        "UPDATE t SET x = 1",
    ],
)
def test_anything_else_is_a_violation(tds_sim_factory: Factory, batch: str) -> None:
    stub = tds_sim_factory(statements=CATALOG)
    with connect(stub) as conn, conn.cursor() as cur, pytest.raises(pytds.OperationalError) as exc:
        cur.execute(batch)
    assert exc.value.msg_no == tds_stub.VIOLATION_ERROR
    assert [v["text"] for v in stub.violations] == [batch]
    assert stub.entries("violation")[0]["digest"]


def test_catalog_whitespace_is_normalised(tds_sim_factory: Factory) -> None:
    stub = tds_sim_factory(statements=CATALOG)
    assert query(stub, "  SELECT name,\n  state_desc FROM   sys.databases ")[0] == (
        "master",
        "ONLINE",
    )
    assert stub.violations == []


def test_unknown_query_id_and_fault_are_refused() -> None:
    with pytest.raises(ValueError, match="no table for query id"):
        TdsStub(statements={"nope": ("SELECT 1", ["x"])})
    stub = TdsStub()
    try:
        with pytest.raises(ValueError, match="unknown fault"):
            stub.set_fault("explode")
        with pytest.raises(ValueError, match="hang stage"):
            stub.set_fault("hang", "forever")
        with pytest.raises(ValueError, match="unknown certificate variant"):
            stub.set_fault("tls_cert", "self_signed")
    finally:
        stub.stop()


# ------------------------------------------------------------------ login faults
def test_wrong_password_is_18456_and_sent_once(tds_sim: TdsStub) -> None:
    with pytest.raises(pytds.OperationalError) as exc:
        connect(tds_sim, password="not-the-" + "run-password")
    assert exc.value.msg_no == 18456
    assert "Login failed for user 'netmon-test'" in str(exc.value)
    (failed,) = tds_sim.entries("login_failed")
    assert failed["number"] == 18456
    assert tds_sim.login7_with_password() == 1  # disable_connect_retry: exactly one LOGIN7


# pytds 1.17.1 stops at once only on these login errors (pytds/__init__.py:385-399)
PYTDS_FINAL_LOGIN_ERRORS = (18456, 18486, 18487, 18488, 18452)


@pytest.mark.parametrize("number", [18456, 18487, 18488])
def test_login_failed_numbers(tds_sim: TdsStub, number: int) -> None:
    tds_sim.set_fault("login_failed", number=number, state=2)
    with pytest.raises(pytds.Error) as exc:
        connect(tds_sim)
    assert exc.value.msg_no == number
    (failed,) = tds_sim.wait_for("login_failed")
    assert (failed["number"], failed["state"]) == (number, 2)
    assert tds_sim.login7_with_password() == 1


@pytest.mark.parametrize("number", [18470, 4060])
def test_other_login_errors_pytds_sleeps_out_the_timeout(tds_sim: TdsStub, number: int) -> None:
    """Documents pytds 1.17.1: ``disable_connect_retry=True`` only gives the first attempt the whole
    ``login_timeout``. A login error outside PYTDS_FINAL_LOGIN_ERRORS is swallowed, pytds sleeps
    the rest of the timeout and raises a bare TimeoutError; the server's number is only in
    ``__cause__``. With our own socket (``sock=``) there is no second LOGIN7. S5-02 must classify
    from ``__cause__`` (or bypass the retry wrapper)."""
    tds_sim.set_fault("login_failed", number=number)
    t0 = time.monotonic()
    with pytest.raises(TimeoutError) as exc:
        connect(tds_sim, login_timeout=1)
    assert time.monotonic() - t0 >= 0.9
    assert exc.value.__cause__ is not None and exc.value.__cause__.msg_no == number
    assert tds_sim.login7_with_password() == 1


def test_routing_envchange_pytds_follows_and_resends_password(tds_sim_factory: Factory) -> None:
    """Documents the pytds 1.17.1 hazard (pytds/__init__.py:459-491) that S5-02 must stop: on a
    routing ENVCHANGE pytds closes our socket, opens its own to the route target by name and sends
    LOGIN7 with the password again. B5's tests assert the opposite on the same stub setup (the
    target logs no connect and no LOGIN7)."""
    stub = tds_sim_factory(statements=CATALOG)
    # the target trusts-wise looks like the same server (same CA); "localhost" is in its SANs
    target = tds_sim_factory(statements=CATALOG, pki=stub.pki)
    stub.set_fault("routing", to=("localhost", target.port))
    # validate_host=False: pytds's SAN check is broken with pyOpenSSL 26 (test below); the chain
    # is still verified against the shared CA
    with pytest.raises(pytds.Error):  # the target has its own per-run password → 18456
        connect(stub, validate_host=False)
    (routed,) = stub.wait_for("routing_sent")
    assert routed["to"] == f"localhost:{target.port}"
    assert stub.login7_with_password() == 1
    assert len(target.wait_for("connect")) == 1  # pytds connected by itself, no egress check
    target.wait_for("login7")
    assert target.login7_with_password() == 1  # ... and sent the password a second time
    assert target.entries("login7")[0]["server_name"] == "localhost"
    assert stub.password not in json.dumps(target.entries(), default=str)


def test_pytds_validate_host_san_check_crashes_with_pyopenssl_26(tds_sim: TdsStub) -> None:
    """Documents pytds 1.17.1 + pyOpenSSL 26.4: when the certificate CN is not the host name,
    ``pytds.tls.validate_host`` calls ``X509.get_extension`` (removed in pyOpenSSL) → AttributeError
    after the handshake. It fails closed (no LOGIN7), but a SAN-only name can never pass, so the
    product must check the name in its own verify callback (§ IT.10.3), not with validate_host."""
    sock = socket.create_connection((tds_sim.host, tds_sim.port), timeout=5)
    with pytest.raises(AttributeError, match="get_extension"):
        try:
            pytds.connect(
                server="localhost",
                port=tds_sim.port,
                sock=sock,
                user=tds_sim.username,
                password=tds_sim.password,
                cafile=tds_sim.ca_file,
                validate_host=True,
                disable_connect_retry=True,
                login_timeout=5,
                autocommit=True,
            )
        finally:
            sock.close()
    tds_sim.wait_for("close")
    assert len(tds_sim.entries("tls_done")) == 1
    assert tds_sim.login7_with_password() == 0


# ------------------------------------------------------------------ encryption faults
def test_encrypt_not_sup_pytds_refuses_before_login(tds_sim: TdsStub) -> None:
    tds_sim.set_fault("encrypt_not_sup")
    with pytest.raises(pytds.Error, match="not supported by server"):
        connect(tds_sim)
    assert tds_sim.entries("login7") == []


def test_encrypt_not_sup_cleartext_login_is_visible(tds_sim: TdsStub) -> None:
    """A client that goes on without TLS: the stub logs the cleartext password-bearing LOGIN7."""
    tds_sim.set_fault("encrypt_not_sup")
    connect(tds_sim, cafile=None).close()
    (login,) = tds_sim.entries("login7")
    assert login["encrypted"] is False and login["has_password"] is True
    no_secret(tds_sim)


def test_encrypt_off_pytds_with_tls_refuses(tds_sim: TdsStub) -> None:
    tds_sim.set_fault("encrypt_off")
    with pytest.raises(pytds.Error):
        connect(tds_sim)
    assert tds_sim.entries("login7") == []


def test_strict_only_refuses_cleartext_prelogin(tds_sim: TdsStub) -> None:
    tds_sim.set_fault("strict_only")
    with pytest.raises(pytds.Error):
        connect(tds_sim)
    assert tds_sim.wait_for("close")[-1]["reason"] == "strict_required"
    assert tds_sim.entries("login7") == [] and tds_sim.entries("tls_done") == []


def _tls_first(stub: TdsStub) -> tuple[ssl.SSLSocket, bytes]:
    ctx = ssl.create_default_context(cafile=stub.ca_file)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_alpn_protocols(["tds/8.0"])
    raw = socket.create_connection((stub.host, stub.port), timeout=5)
    tls = ctx.wrap_socket(raw, server_hostname=stub.server_name)
    return tls, tls.getpeercert(binary_form=True) or b""


def test_strict_only_answers_tls_first_with_alpn_tds8(tds_sim: TdsStub) -> None:
    import hashlib

    tds_sim.set_fault("strict_only")
    tls, der = _tls_first(tds_sim)
    try:
        assert tls.selected_alpn_protocol() == "tds/8.0"
        assert hashlib.sha256(der).hexdigest() == tds_sim.cert_sha256  # the pin the stub reports
        prelogin = tds_stub.build_prelogin("16.0.0", tds_stub.ENCRYPT_ON)
        tls.sendall(struct.pack(">BBHHBB", 0x12, 1, len(prelogin) + 8, 0, 1, 0) + prelogin)
        hdr = tls.recv(8)
        assert hdr[0] == tds_stub.PKT_REPLY
    finally:
        tls.close()
    (done,) = tds_sim.entries("tls_done")
    assert done["mode"] == "strict" and done["alpn"] == "tds/8.0"


def test_tls_first_without_strict_is_refused(tds_sim: TdsStub) -> None:
    with pytest.raises((ssl.SSLError, OSError)):
        _tls_first(tds_sim)
    assert tds_sim.wait_for("tls_failed")[0]["error"] == "tls_first_not_enabled"


@pytest.mark.parametrize("variant", ["wrong_ca", "wrong_name", "expired"])
def test_bad_certificate_no_login_packet(tds_sim: TdsStub, variant: str) -> None:
    tds_sim.set_fault("tls_cert", variant)
    with pytest.raises(Exception):  # noqa: B017, PT011 - pyOpenSSL / pytds raise various types
        connect(tds_sim)
    assert tds_sim.entries("login7") == []
    assert tds_sim.login7_with_password() == 0
    # wrong_name: the chain is valid, so the handshake completes and pytds refuses by name after
    if variant != "wrong_name":
        assert tds_sim.entries("tls_done") == []


# ------------------------------------------------------------------ connection faults
@pytest.mark.parametrize("stage", ["prelogin", "tls", "login"])
def test_hang_times_out_the_client(tds_sim: TdsStub, stage: str) -> None:
    tds_sim.set_fault("hang", stage)
    t0 = time.monotonic()
    with pytest.raises(Exception):  # noqa: B017, PT011 - pytds TimeoutError / socket.timeout
        connect(tds_sim, login_timeout=1)
    assert time.monotonic() - t0 < 4
    assert tds_sim.wait_for("hang")[0]["at"] == stage


def test_hang_batch_and_slow_query_and_lock_timeout(tds_sim_factory: Factory) -> None:
    stub = tds_sim_factory(statements=CATALOG)
    stub.set_fault("hang", "batch")
    with connect(stub, timeout=1) as conn, conn.cursor() as cur, pytest.raises(Exception):  # noqa: B017, PT011
        cur.execute(ABOUT)
    stub.clear_faults()
    stub.set_fault("slow_query", seconds=0.5)
    t0 = time.monotonic()
    assert query(stub, ABOUT)
    assert time.monotonic() - t0 >= 0.5
    stub.clear_faults()
    stub.set_fault("lock_timeout")
    with pytest.raises(pytds.Error) as exc:
        query(stub, ABOUT)
    assert exc.value.msg_no == 1222


@pytest.mark.parametrize("answer", [False, True])
def test_drop_after_prelogin(tds_sim: TdsStub, answer: bool) -> None:
    tds_sim.set_fault("drop_after_prelogin", answer=answer)
    with pytest.raises(Exception):  # noqa: B017, PT011
        connect(tds_sim)
    reason = "dropped_after_answer" if answer else "dropped_before_answer"
    assert tds_sim.wait_for("close")[-1]["reason"] == reason
    assert tds_sim.entries("login7") == [] and tds_sim.entries("tls_done") == []


def test_per_address_faults_and_log(
    tds_sim_factory: Factory, loopback_addresses: Callable[[int], list[str]]
) -> None:
    """The next-address loop's fixture: one stub, two addresses on one port, a fault on the first.
    A reference loop (connect failure → next address) logs which address got which packet."""
    a, b = loopback_addresses(2)
    stub = tds_sim_factory(addresses=[a, b], statements=CATALOG)
    stub.set_fault("drop_after_prelogin", address=a)
    rows = None
    for addr in (a, b):
        try:
            rows = query(stub, ABOUT, server=stub.server_name, addr=addr)
            break
        except (pytds.Error, OSError):
            continue
    assert rows and rows[0][3] == "TRUE"
    stub.wait_for("close", addr=a)
    assert [e["stage"] for e in stub.entries(addr=a)] == ["connect", "prelogin", "close"]
    assert stub.login7_with_password(a) == 0 and stub.login7_with_password(b) == 1
    assert stub.login7_with_password() == 1


def test_connect_entries_count_every_accept(tds_sim: TdsStub) -> None:
    for _ in range(3):
        socket.create_connection((tds_sim.host, tds_sim.port), timeout=5).close()
    assert len(tds_sim.wait_for("connect", 3)) == 3
    assert {e["addr"] for e in tds_sim.entries("connect")} == {tds_sim.host}


# ------------------------------------------------------------------ fixtures, profiles, CLI
@pytest.mark.parametrize("profile", tds_catalog.PROFILES)
def test_privilege_profiles(tds_sim_factory: Factory, profile: str) -> None:
    stub = tds_sim_factory(profile=profile, statements=CATALOG)
    if profile == "unreadable":
        with pytest.raises(pytds.Error) as exc:
            query(stub, CATALOG["server_roles"][0])
        assert exc.value.msg_no == 229
        return
    roles = dict(query(stub, CATALOG["server_roles"][0]))
    assert roles["sysadmin"] == int(profile == "sysadmin")  # IS_SRVROLEMEMBER: an int
    t = tds_catalog.tables("2022", profile)
    writable = {r["database_name"] for r in t["db_roles"] if r["db_datawriter"]}
    assert (
        writable
        == {
            "readonly": set(),
            "sysadmin": set(tds_catalog.online_databases()),
            "db_owner_in_one": {"qa_app"},
            "write_grant": {"qa_app"},
        }[profile]
    )


def test_fixtures_are_synthetic_and_invented() -> None:
    assert tds_catalog.SYNTHETIC is True
    blob = json.dumps({v: tds_catalog.tables(v) for v in tds_catalog.VERSIONS}, default=str)
    import re

    # no IP addresses: every dotted quad in the tables is one of the invented ProductVersions
    builds = {v["ProductVersion"] for v in tds_catalog.VERSIONS.values()}
    assert set(re.findall(r"\b\d+(?:\.\d+){3}\b", blob)) <= builds
    assert "QA-SQL-01" in blob and "qa_app" in blob
    for v in tds_catalog.VERSIONS:
        major = int(tds_catalog.VERSIONS[v]["ProductVersion"].split(".")[0])
        assert (
            major == {"2016": 13, "2017": 14, "2019": 15, "2022": 16, "2025": 17, "express": 16}[v]
        )


def test_cli_ready_line_has_no_password(tmp_path: Any) -> None:
    import secrets

    pw = secrets.token_urlsafe(18)
    log = tmp_path / "log.jsonl"
    stmts = tmp_path / "statements.json"
    stmts.write_text(json.dumps({"about": {"text": ABOUT, "columns": ABOUT_COLS}}))
    proc = subprocess.Popen(
        [
            sys.executable,
            str(TDS_DIR / "tds_stub.py"),
            "--password-stdin",
            "--version",
            "2025",
            "--statements",
            str(stmts),
            "--state-dir",
            str(tmp_path / "st"),
            "--log",
            str(log),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    try:
        assert proc.stdin and proc.stdout
        proc.stdin.write(pw + "\n")
        proc.stdin.close()
        line = proc.stdout.readline()
        assert line.startswith("READY ") and pw not in line
        info = json.loads(line[6:])
        assert info["version"] == "2025" and info["synthetic"] is True
        sock = socket.create_connection((info["host"], info["port"]), timeout=5)
        with (
            pytds.connect(
                server=info["server_name"],
                port=info["port"],
                sock=sock,
                user=info["username"],
                password=pw,
                cafile=info["ca_file"],
                disable_connect_retry=True,
                login_timeout=5,
                autocommit=True,
            ) as conn,
            conn.cursor() as cur,
        ):
            cur.execute(ABOUT)
            assert cur.fetchone()[0].startswith("17.")
    finally:
        proc.terminate()
        _, err = proc.communicate(timeout=10)
    assert proc.returncode == 0, err
    text = log.read_text()
    assert '"stage": "login7"' in text and pw not in text and pw not in err


def test_server_name_option_sets_the_certificate_cn(tds_sim_factory: Factory) -> None:
    """``server_name="localhost"`` mirrors the nightly CA (CN=localhost): pytds's CN match works."""
    stub = tds_sim_factory(statements=CATALOG, server_name="localhost")
    assert stub.server_name == "localhost"
    assert query(stub, ABOUT, server="localhost")[0][3] == "TRUE"
    assert stub.wait_for("tls_done")[0]["server_name"] == "localhost"


# ------------------------------------------------------------------ catalog shapes (B5, 2026-12-04)
DB_ROLES_SQL = "SELECT DB_NAME() AS database_name, IS_ROLEMEMBER('db_owner') AS db_owner"
DATABASES_JOINED = [
    "name",
    "state_desc",
    "recovery_model_desc",
    "log_reuse_wait_desc",
    "is_read_only",
    "size_mb",
    "volume_free_mb",
    "log_used_pct",
    "full_backup_at",
    "diff_backup_at",
    "log_backup_at",
]


def test_about_columns_are_snake_case() -> None:
    about = tds_catalog.tables("2019")["about"][0]
    snake = [
        "product_version",
        "product_level",
        "edition",
        "engine_edition",
        "instance_name",
        "machine_name",
        "is_clustered",
        "is_hadr_enabled",
    ]
    assert all(k in about for k in snake)
    assert about["product_version"] == "15.0.4410.1"
    assert not any(k[:1].isupper() for k in about)  # no SERVERPROPERTY-name aliases
    assert (about["engine_edition"], about["machine_name"], about["is_hadr_enabled"]) == (
        3,
        "QA-SQL-01",
        0,
    )


def test_databases_is_one_joined_row_per_database(tds_sim_factory: Factory) -> None:
    text = "SELECT " + ", ".join(DATABASES_JOINED) + " FROM qa_joined_databases"
    stub = tds_sim_factory(statements={"databases": (text, DATABASES_JOINED)})
    rows = {r[0]: dict(zip(DATABASES_JOINED, r, strict=True)) for r in query(stub, text)}
    assert list(rows) == ["master", "tempdb", "model", "msdb", "qa_app", "qa_reports"]
    app = rows["qa_app"]
    assert app["full_backup_at"] < app["log_backup_at"] and app["diff_backup_at"] is None
    assert (tds_catalog.NOW - app["full_backup_at"]).total_seconds() / 3600 == 200
    assert rows["tempdb"]["full_backup_at"] is None and rows["model"]["log_backup_at"] is None
    assert rows["qa_reports"]["state_desc"] == "OFFLINE"
    t = {r["name"]: r for r in tds_catalog.tables("2022")["databases"]}
    # the statement's computed columns: ages against GETDATE() (= NOW), log age only off SIMPLE
    assert (t["qa_app"]["full_backup_age_h"], t["qa_app"]["log_backup_age_h"]) == (200, 2)
    assert (t["master"]["full_backup_age_h"], t["master"]["log_backup_age_h"]) == (20, None)
    assert [n for n, r in t.items() if r["never_backed_up"]] == ["tempdb", "model"]
    assert t["qa_reports"]["log_used_pct"] is None
    assert "backups" not in tds_catalog.tables("2022")  # folded into `databases`


@pytest.mark.parametrize("profile", ["readonly", "db_owner_in_one"])
def test_per_database_reads_follow_use(tds_sim_factory: Factory, profile: str) -> None:
    stub = tds_sim_factory(
        profile=profile,
        statements={
            "db_roles": (DB_ROLES_SQL, ["database_name", "db_owner"]),
            "privilege_databases": ("SELECT name FROM qa_dbs", ["name"]),
        },
    )
    with connect(stub) as conn, conn.cursor() as cur:
        cur.execute("SELECT name FROM qa_dbs")
        dbs = [r[0] for r in cur.fetchall()]
        seen = {}
        for db in dbs:
            cur.execute(f"USE [{db}];")
            cur.execute(DB_ROLES_SQL)
            seen[db] = cur.fetchall()
    assert dbs == tds_catalog.online_databases()  # qa_reports (offline) is not listed
    assert all(len(rows) == 1 and rows[0][0] == db for db, rows in seen.items())
    assert seen["qa_app"][0][1] == int(profile == "db_owner_in_one")
    assert seen["master"][0][1] == 0
    assert stub.violations == []
