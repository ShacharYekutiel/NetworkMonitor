"""Test fixtures.

DB tests need TEST_DATABASE_URL (a PostgreSQL URL with rights to CREATE DATABASE); they are
skipped when it is unset. Each session creates fresh databases `netmon_test_<random>` (main,
Timescale used when available unless NETMON_DISABLE_TIMESCALE=1) and `netmon_test_<random>_fb`
(always fallback mode) and drops them at the end.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
from collections.abc import AsyncIterator, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import httpx
import pytest
from sqlalchemy import event

from netmon.app import create_app
from netmon.config import load_settings
from netmon.runtime import Runtime

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

# [2b-3] shared fixtures of the auth / audit / tokens / Teams / AD tests
pytest_plugins = [
    "tests.fixtures_2b3_auth",
    "tests.fixtures_3b_agent",  # [3b] agent / mock
    "tests.grouping_helpers",  # [grouping] clock / box of the alert grouping tests
    "tests.conftest_vcsim",  # [infra-S1] vcsim + privilege shim fixtures (tests/sim/vcsim)
    "tests.conftest_ontap",  # [infra-S2] ONTAP REST mock fixtures (tests/sim/ontap)
    "tests.conftest_winrm",  # [infra-S3] WS-Man (WinRM) simulator fixtures (tests/sim/winrm)
    "tests.conftest_mssql",  # [infra-S5] `mssql` marker: real SQL Server (nightly), else skip
    "tests.conftest_tds",  # [infra-S5] TDS stub fixtures (tests/sim/tds)
    "tests.conftest_psrp",  # [infra-S6] PSRP stub fixtures (tests/sim/psrp)
    "tests.conftest_sharepoint",  # [infra-S7] SharePoint HTTP mock + S7 sim data (tests/sim)
    "tests.flowlogs_helpers",  # [1.10.0] part 2: VPC flow-log AWS stubs (`mock`, `fl_env`)
]

# [2b-1] coalescing window of the dependency cascade (0.5 s in production)
__import__("netmon.services.dependencies", fromlist=["x"]).CASCADE_DEBOUNCE_S = 0.02


def migration_head() -> str:
    """[4] The migration head of this tree (phase-4 revision numbers are re-assigned at merge
    time, so no test writes a number down)."""
    from alembic.script import ScriptDirectory

    from netmon.db.migrate import _alembic_config

    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    assert head is not None
    return str(head)


def revision_of(placeholder: str) -> tuple[str, str]:
    """[4] `(revision, down_revision)` of the phase-4 migration whose module declares
    `PLACEHOLDER = placeholder` (e.g. "P4-1")."""
    from alembic.script import ScriptDirectory

    from netmon.db.migrate import _alembic_config

    for rev in ScriptDirectory.from_config(_alembic_config()).walk_revisions():
        if getattr(rev.module, "PLACEHOLDER", None) == placeholder:
            return str(rev.revision), str(rev.down_revision)
    raise LookupError(placeholder)


requires_db = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set")

TABLES = (
    "discovery_results, discovery_scans, discovery_profiles, discovery_known_hosts, "
    "alert_state, alert_rule_channels, alert_rules, notification_channels, events, "
    "device_incident_members, device_incidents, "  # [grouping]
    "alert_rule_existing_actions, "  # [existing]
    "notification_log, "  # [notif-log]
    "config_backup_runs, "  # [backup-report]
    "measurements, sensor_channels, sensors, devices, groups, users, settings, "
    "maintenance_windows, topology_links, topology_neighbors, topology_layout, "
    "topology_refreshes, dns_cache, "
    # [2b-3] (TRUNCATE does not fire the audit_log row trigger)
    "audit_log, api_tokens, "
    # [2b-3] ingestion (event_rules is re-seeded with the built-in rules in `clean`)
    "traps, syslog_messages, syslog_filters, event_conditions, event_rules, "
    "ingest_dropped_sources, "  # [1.8.1]
    # [3] flow collector (hourly fallback tables / continuous aggregates are not truncated
    # here: flow tests clean them themselves)
    "flow_exporters, flow_if_1m, flow_app_1m, flow_host_1m, flow_conv_1m, "
    # [3] config backup (ssh_host_keys, config_backup_status, config_versions cascade with
    # devices), new-device alerts, reports, kiosk, chat ack, flapping episodes
    "ssh_host_keys, config_backup_status, config_versions, known_macs, mac_allowlist, "
    "port_flap_episodes, reports, report_runs, kiosk_screens, chat_identities, "
    "chat_link_codes, telegram_poll_state, "
    # [3b] assistant and AI features (migration 0008)
    "assistant_conversations, assistant_messages, assistant_tool_calls, assistant_usage, "
    "assistant_artifacts, assistant_incidents, assistant_incident_members, "
    "assistant_note_targets, assistant_syslog_signatures, assistant_snmp_walks, "
    "revoked_sessions, "  # [1.4.1]
    "user_sessions, "  # [premium] signed-in browsers (migration 0014)
    # [profiles] connection profiles (assignments also cascade with groups / devices)
    "connection_profile_assignments, connection_profiles, "
    "credential_accounts, "  # [idea-S9] shared credential accounts
    "cloud_connections, "  # [4] PR 4-0a (1.10.0)
    "infra_credential_backoff, "  # a test leaving a backoff row broke a later one in another order
    # [1.10] the AWS inventory (a test leaving rows broke the next one in another order)
    "cloud_addresses, cloud_resource_changes, cloud_resources, cloud_accounts, "
    # [1.10.0] part 2: VPC flow logs
    "cloud_traffic_sources, cloud_traffic_objects, cloud_traffic_tail, cloud_traffic_interfaces, "
    "cloud_traffic_records, "  # [1.10.0 search] the record store (hypertable / partitioned / table)
    "cloud_devices, flow_records"  # [1.11 stage I] cloud machines / gateways; NetFlow raw records
)


def _plain(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://")


def db_url_for(name: str) -> str:
    assert TEST_DATABASE_URL
    parts = urlsplit(_plain(TEST_DATABASE_URL))
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", parts.query, ""))


@pytest.fixture(autouse=True)
def _loopback_targets_allowed() -> None:
    """[1.4.1] The suite's local test servers (webhook receivers, HTTP sensor targets) live on
    127.0.0.1: loopback targets are allowed by default; tests/test_141_*.py switch the SSRF
    egress filter back to its production default for their cases."""
    from netmon.util import egress

    egress.override_loopback(True)


@pytest.fixture(autouse=True)
def _db_mode_restored() -> Any:
    """[infra-F0] IT-X6 adaptive defaults follow a process-wide DB mode that every
    `Runtime.start` sets (`services.settings.set_db_mode`). A test that starts a second runtime
    in the other mode (e.g. a plain-mode fallback runtime in a TimescaleDB suite) must not leave
    that mode behind for the tests after it: restored after every test."""
    from netmon.services import settings as settings_svc

    saved = dict(settings_svc._DB_MODE)  # noqa: SLF001
    yield
    settings_svc._DB_MODE.clear()  # noqa: SLF001
    settings_svc._DB_MODE.update(saved)  # noqa: SLF001


@pytest.fixture(scope="session")
def db_names() -> dict[str, str]:
    tag = secrets.token_hex(4)
    return {"main": f"netmon_test_{tag}", "fallback": f"netmon_test_{tag}_fb"}


@pytest.fixture(scope="session")
async def databases(db_names: dict[str, str]) -> AsyncIterator[dict[str, str]]:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL not set")
    conn = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    try:
        for name in db_names.values():
            await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()
    yield {k: db_url_for(v) for k, v in db_names.items()}
    conn = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    try:
        for name in db_names.values():
            await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        await conn.close()


def make_settings(db_url: str, data_dir: Path, **extra: Any) -> Any:
    overrides = {
        "DATABASE_URL": db_url,
        "NETMON_DATA_DIR": str(data_dir),
        "NETMON_FRONTEND_DIST": str(data_dir / "no-dist"),
        # [1.8.1] the suite creates its admin with POST /api/setup in every test: no setup
        # token (tests/test_181_setup_token.py covers the token with it ON)
        "NETMON_SETUP_TOKEN_REQUIRED": "0",
        **extra,
    }
    s = load_settings(**overrides)
    s.data_dir = data_dir
    return s


def free_port(kind: int) -> int:
    import socket

    s = socket.socket(socket.AF_INET, kind)
    try:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def _ephemeral_range() -> tuple[int, int]:
    """The kernel's ephemeral port range (Linux); the IANA range elsewhere."""
    try:
        with open("/proc/sys/net/ipv4/ip_local_port_range") as f:
            lo, hi = (int(x) for x in f.read().split())
        return lo, hi
    except (OSError, ValueError):
        return 49152, 65535


def listener_port(*kinds: int) -> int:
    """A port free on 127.0.0.1 for every socket kind in `kinds`, chosen OUTSIDE the ephemeral
    range. The suite leaves client UDP sockets bound to 0.0.0.0:<ephemeral> open (SNMP / DNS
    clients); while a receiver is stopped between tests such a socket can take its port, and
    every later bind of the receiver then fails with "Address already in use" for the rest of
    the session (seen in CI: syslog_udp in state error). Ports below the ephemeral range are
    never handed out by the kernel for an unbound socket."""
    import random
    import socket

    lo, hi = _ephemeral_range()
    candidates = (
        range(20000, lo) if lo > 20500 else [p for p in range(10000, 32768) if not lo <= p <= hi]
    )
    rnd = random.SystemRandom()
    for _ in range(200):
        port = rnd.choice(candidates)
        ok = True
        for kind in kinds:
            s = socket.socket(socket.AF_INET, kind)
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                ok = False
            finally:
                s.close()
            if not ok:
                break
        if ok:
            return port
    return free_port(kinds[0])


def ingest_ports() -> dict[str, str]:
    """[2b-3] trap / syslog listeners on free loopback ports (UDP and TCP free for syslog), all
    outside the ephemeral range (`listener_port`)."""
    import socket

    udp, tcp = socket.SOCK_DGRAM, socket.SOCK_STREAM
    ports: set[int] = set()

    def pick(*kinds: int) -> str:
        while True:
            p = listener_port(*kinds)
            if p not in ports:
                ports.add(p)
                return str(p)

    return {
        "NETMON_SYSLOG_PORT": pick(udp, tcp),
        "NETMON_TRAP_PORT": pick(udp),
        "NETMON_INGEST_HOST": "127.0.0.1",
        # [3] flow sockets on free loopback ports
        "NETMON_NETFLOW_PORT": pick(udp),
        "NETMON_IPFIX_PORT": pick(udp),
        "NETMON_SFLOW_PORT": pick(udp),
        "NETMON_FLOW_HOST": "127.0.0.1",
    }


@pytest.fixture(scope="session")
async def rt(
    databases: dict[str, str], tmp_path_factory: pytest.TempPathFactory
) -> AsyncIterator[Runtime]:
    data_dir = tmp_path_factory.mktemp("data")
    settings = make_settings(databases["main"], data_dir, **ingest_ports())
    runtime = Runtime(settings)
    await runtime.start(run_poller=False, maintenance=False)
    _SESSION_INFRA_COLLECTOR[id(runtime)] = getattr(runtime, "infra_collector", None)
    yield runtime
    _SESSION_INFRA_COLLECTOR.pop(id(runtime), None)
    await runtime.stop()


@pytest.fixture(scope="session")
async def app(rt: Runtime) -> Any:
    return create_app(rt.settings, runtime=rt, manage_runtime=False)


@pytest.fixture
async def clean(rt: Runtime, app: Any) -> AsyncIterator[None]:
    await reset_between_tests(rt, app)
    yield


# the runtime's own infrastructure collector as the `rt` fixture started it (None: the suite's
# runtime runs without the poller), put back between tests
_SESSION_INFRA_COLLECTOR: dict[int, Any] = {}


async def _restore_infra_collector(rt: Runtime) -> None:
    if id(rt) not in _SESSION_INFRA_COLLECTOR:
        return
    own = _SESSION_INFRA_COLLECTOR[id(rt)]
    stray = getattr(rt, "infra_collector", None)
    if stray is not own:
        rt.infra_collector = own
        end = getattr(stray, "end", None)
        if end is not None and getattr(stray, "running", False):
            await end()
    if own is not None:
        await own.reload()


async def reset_between_tests(rt: Runtime, app: Any) -> None:
    """The `clean` fixture: the shared runtime back to a fresh install between two tests."""
    await rt.drain()
    if getattr(rt, "update_check", None) is not None:  # [1.10.0] owner item 8: OFF again
        await rt.update_check.stop()
    if getattr(rt, "operations", None) is not None:
        # [ops] the throttled summaries / frames an earlier test scheduled go out NOW: after the
        # TRUNCATE below the user ids restart at 1, and a late summary of that test's user 2..n
        # reached the next test's hub listeners as another user's frame
        # (test_ops_qa_sched::test_scheduled_report_run, after test_ops_qa_scale's 20 users)
        await rt.operations.idle()
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        for attempt in range(5):
            try:
                await conn.execute(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE")
                break
            except asyncpg.exceptions.DeadlockDetectedError:
                if attempt == 4:
                    raise
                await asyncio.sleep(0.2)
    finally:
        await conn.close()
    rt._has_users = False  # noqa: SLF001
    # rt.aws outlives the TRUNCATE: an earlier test's chain on connection id N (ids restart at 1)
    # must not show in this test's GET /api/cloud/connections/{N} `chains`
    if getattr(rt, "aws", None) is not None:
        rt.aws.invalidate(None)
    # [ops] export files of earlier tests: operation ids restart with the TRUNCATE above
    exports = rt.settings.data_dir / "exports"
    if exports.is_dir():
        for p in exports.iterdir():
            if p.is_file():
                p.unlink(missing_ok=True)
    rt._rollup_snapshot = None  # noqa: SLF001
    app.state.login_limiter.clear()
    # [1.4.1] default security policy, no revoked sessions
    from netmon.services import security as security_svc

    security_svc.apply(rt, {})
    # [1.10.0] former constants kept in the process (cert days, AWS / update-check timeouts)
    from netmon.services import settings as _settings_svc
    from netmon.services import update_check as _update_check

    _settings_svc.apply_limits_110({})
    _update_check.apply_limits({})
    rt.revoked_sessions.clear()
    rt.session_touch.clear()  # [premium]
    # [2b-3] API tokens and Active Directory throttles / memory
    app.state.token_limiter.clear()
    app.state.token_stamper.clear()
    app.state.directory.guard.clear()
    app.state.directory.last_good.clear()
    rt.hub.listeners.clear()
    # [2b-3] every feature OFF (fresh install), built-in event rules back, caches empty
    await rt.features.reset()
    # [1.11 stage D] `infra_in_use` reads `rt.infra_collector.plan` in memory. A test that
    # installed its own collector as `rt.infra_collector` and failed before restoring it
    # (test_infra_vmware_e2e without pyVmomi) left that one in place, still `running`: the next
    # test's links filled its plan, which nothing re-read again, so every later test's fresh
    # install was "in use" (tree privilege marks, binding-only GET /api/sensor-types). The
    # runtime's own collector (None in the suite) is put back; a stray one is stopped.
    await _restore_infra_collector(rt)
    async with rt.sessionmaker() as session:
        from netmon.ingest.builtin import ensure_builtin_rules

        await ensure_builtin_rules(session)
        await session.commit()
    if getattr(rt, "flows", None) is not None:
        rt.flows.reset_state()  # [3]
    if rt.ingest is not None:
        rt.ingest.reset_state()
        await rt.ingest.rebuild_sources()
        await rt.event_sensors.reload()
    if rt.alerts is not None:
        rt.alerts.sender = __import__("netmon.alerts.engine", fromlist=["x"]).send_to_channel
        rt.alerts._sent.clear()  # noqa: SLF001
        rt.alerts._log_buf.clear()  # noqa: SLF001 - [notif-log]
    rt.cascade.invalidate()
    if getattr(rt, "event_noise", None) is not None:  # [if-noise] defaults (both ON)
        rt.event_noise.reset()
    if getattr(rt, "flowlogs", None) is not None:  # [1.10.0] part 2
        rt.flowlogs.reset_state()
    rt.aws.invalidate()  # [4] credential chains of the removed connections
    rt.aws.tests.clear()
    if rt.assistant is not None:
        rt.assistant.view = None
    rt.clock.set_offset(0)
    if rt.maintenance is not None:
        rt.maintenance.reset_state()
        await rt.maintenance.reload()


@pytest.fixture
async def client(app: Any, clean: None) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


ADMIN = {"username": "admin", "password": "S3cret-pass", "email": None, "language": "en"}


@pytest.fixture
async def admin(client: httpx.AsyncClient) -> httpx.AsyncClient:
    r = await client.post("/api/setup", json=ADMIN)
    assert r.status_code == 201, r.text
    return client


@pytest.fixture
async def viewer(app: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    r = await admin.post(
        "/api/users", json={"username": "viewer", "password": "viewer-pass", "role": "viewer"}
    )
    assert r.status_code == 201, r.text
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        r = await c.post("/api/auth/login", json={"username": "viewer", "password": "viewer-pass"})
        assert r.status_code == 200
        yield c


async def default_group_id(c: httpx.AsyncClient) -> int:
    r = await c.get("/api/groups", params={"parent_id": "root"})
    return int(r.json()["items"][0]["id"])


async def make_device(c: httpx.AsyncClient, **kw: Any) -> dict[str, Any]:
    body = {
        "group_id": kw.pop("group_id", None) or await default_group_id(c),
        "name": kw.pop("name", "dev1"),
        "host": kw.pop("host", "127.0.0.1"),
        **kw,
    }
    r = await c.post("/api/devices", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def make_sensor(
    c: httpx.AsyncClient, device_id: int, type_: str, config: dict | None = None, **kw: Any
) -> dict[str, Any]:
    r = await c.post(
        "/api/sensors", json={"device_id": device_id, "type": type_, "config": config or {}, **kw}
    )
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
async def fresh_db() -> AsyncIterator[tuple[str, Any]]:
    """[4] An empty database of its own (url, engine); migrate it to the revision a test needs."""
    from netmon.db.engine import make_engine

    assert TEST_DATABASE_URL
    name = f"netmon_test_gate_{secrets.token_hex(3)}"
    admin = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await admin.execute(f'CREATE DATABASE "{name}"')
    url = db_url_for(name)
    engine = make_engine(url.replace("postgresql://", "postgresql+asyncpg://"))
    try:
        yield url, engine
    finally:
        await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


# ---------------------------------------------------------------- own statements
# The statement-count tests used one listener on the whole engine and skipped two named
# background tasks; any other background work (a status inventory reload, a sync loop) still
# landed in the count, a flake (CI aws 7a43a2d2, test_tree_marks: 11 == 13). A statement counts
# only when it runs in the measuring context: this task, the request it awaits in-process
# and the greenlets SQLAlchemy runs it in (they carry the context), never a task started before.
_OWN_STATEMENTS: ContextVar[list[str] | None] = ContextVar(
    "netmon_test_own_statements", default=None
)


@contextlib.contextmanager
def own_statements(rt: Runtime) -> Iterator[list[str]]:
    """Collect the SQL statements run inside the `with` block by this context only."""
    stmts: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        if _OWN_STATEMENTS.get() is stmts:
            stmts.append(statement)

    token = _OWN_STATEMENTS.set(stmts)
    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", count)
    try:
        yield stmts
    finally:
        event.remove(eng, "before_cursor_execute", count)
        _OWN_STATEMENTS.reset(token)
