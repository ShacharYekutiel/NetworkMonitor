"""[infra-S3] S3-Q1 — backend end to end against the WS-Man simulator (plan S3-Q1; architecture
§ IT.8; data-model / api.md § [infra-S3]).

One flow on the real collector, writer, API and database (both DB modes), tests/sim/winrm
(synthetic fixtures; Basic over HTTPS with the test CA unless a step says otherwise; the account
`nonadmin` unless a step names another profile) and tests/sim/kdc where it is installed:

1. credential `winrm` (write-only secret) → connection test → bind `windows_server` (dry run:
   every query ok, version and support detected, nothing stored; then for real) → the first
   collections: scalar sensors, sets (volumes keyed by the volume GUID path, auto-added
   automatic services, NICs), rollups (`auto_stopped` names the stopped automatic service,
   delayed / excluded ones are not counted), pending reboot with its reason channel;
2. forecast: a volume filling up over simulated days (the collector's wall clock moved) →
   `days_to_full`;
3. a service stopped and started on the server → its sensor and the rollup follow;
4. event-log errors: counted once each (the `{log, record}` cursor), also across a collector
   restart; a cleared log restarts from the look-back; as vendor events with their fields and
   the `log` / `source` filters (S3-09);
5. pending reboot appearing and clearing;
6. privileges: a domain admin account blocks collection (only the privilege calls reach the
   server), a local admin is excess with `uac_filtered`; bulk accept over a mixed list; withdraw
   (S3-04 / S3-08);
7. version status by date: a Server 2016 binding is best effort from 2027-01-13 with one event;
8. authentication: a wrong password twice → back-off (the server is not asked again); six
   servers sharing one failing credential → the credential paused everywhere, a seventh server
   not tried;
9. AD computer import from tests/sim/ldap (S3-10);
10. Kerberos (password) against tests/sim/kdc: bind and collect over HTTP with encryption.

Every step ends with the read-only proof: the simulator's request log holds only `Identify`,
`Enumerate`, `Pull`, `Release` and catalog `Invoke`s. No step finds the run's password in a log
record, an API answer, an event or an audit row.

Steps that need a piece not committed yet skip with the plan task that brings it ("pending
S3-xx: …"); they are written against the contract and turn on by themselves when it lands.
"""

# ruff: noqa: E501  (flow steps read best one assertion per line)
from __future__ import annotations

import importlib.util
import logging
import secrets
import types
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db
from tests.conftest_winrm import WinrmKdc, WinrmSim
from tests.test_infra_vmware_e2e import Lab, q, scalar

pytestmark = [requires_db]

ALLOWED_OPS = {"identify", "enumerate", "pull", "release", "invoke"}
CATALOG_METHODS = {
    "EnumKey",
    "GetDWORDValue",
    "GetStringValue",
    "GetMultiStringValue",
    "CheckAccess",
}
DAY = 86_400.0
SERVER_2022 = "10.0.20348"


# ------------------------------------------------------------------ what is committed (gates)
def _mod(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except ModuleNotFoundError:
        return False


def need_credential_kind() -> None:
    from netmon.services import conn_profiles

    if "winrm" not in getattr(conn_profiles, "NODE_KINDS", ()):
        pytest.skip("pending S3-06: credential kind winrm (NODE_KINDS)")


def need(cond: bool, task: str, what: str) -> None:
    if not cond:
        pytest.skip(f"pending {task}: {what}")


def has_route(rt: Runtime, path: str) -> bool:
    """Whether the servers API (api/infra_servers.py, S3-08) serves `path`. `rt` is unused: the
    runtime holds no app; the router module is the committed piece."""
    del rt
    try:
        from netmon.api import infra_servers
    except ImportError:
        return False
    return any(getattr(r, "path", None) == path for r in infra_servers.router.routes)


async def has_table(rt: Runtime, name: str) -> bool:
    return bool(await scalar(rt, "SELECT to_regclass(:t) IS NOT NULL", t=name))


# ------------------------------------------------------------------ read-only proof, no secrets
def assert_read_only(*sims: WinrmSim) -> None:
    """The plan's read-only proof: only Identify / Enumerate / Pull / Release / catalog Invoke
    ever reached the server (anything else is logged by the simulator as `refused`)."""
    for sim in sims:
        log = sim.log()
        ops = {e.get("op") for e in log}
        assert ops <= ALLOWED_OPS | {"auth", None}, ops
        assert not [e for e in log if e.get("op") == "refused"], [
            e for e in log if e.get("op") == "refused"
        ]
        methods = {e.get("wmi_method") for e in log if e.get("op") == "invoke"}
        assert methods <= CATALOG_METHODS, methods


class SecretGuard(logging.Handler):
    """Every log record of the test, to grep for the run's passwords at the end."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(record.getMessage())
        except Exception:  # noqa: BLE001 - a record that cannot format holds no text
            self.lines.append(str(record.msg))
        if record.exc_info:
            self.lines.append(logging.Formatter().formatException(record.exc_info))


@pytest.fixture
def guard() -> Iterator[SecretGuard]:
    h = SecretGuard()
    root = logging.getLogger()
    old = root.level
    root.addHandler(h)
    root.setLevel(logging.DEBUG)
    try:
        yield h
    finally:
        root.removeHandler(h)
        root.setLevel(old)


async def assert_no_secret(rt: Runtime, guard: SecretGuard, *secrets_: str) -> None:
    """The passwords are in no log record, event, audit row or sensor message."""
    blob = "\n".join(guard.lines)
    rows = await q(rt, "SELECT message FROM events")
    rows += await q(rt, "SELECT CAST(changes AS text) AS message FROM audit_log")
    rows += await q(rt, "SELECT status_message AS message FROM sensors")
    rows += await q(rt, "SELECT coalesce(error, '') AS message FROM infra_collection_state")
    blob += "\n".join(str(r.message) for r in rows)
    for s in secrets_:
        assert s and s not in blob, "a password reached a log record or a stored text"


# ------------------------------------------------------------------ the lab
class WinLab(Lab):
    """The collector driven by hand (S1-Q1's `Lab`; a cycle here also waits for its own jobs),
    plus a movable wall clock for the result timestamps (`collector.sessions.utc_iso` reads `time.time()` of that module): `days(n)`
    moves it n days ahead, so daily forecast points are written in seconds."""

    def __init__(self, rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(rt)
        from netmon.infra.collector import sessions as csessions

        self.offset = 0.0
        real = csessions.time
        clock = types.SimpleNamespace(
            **{k: getattr(real, k) for k in dir(real) if not k.startswith("_")}
        )
        clock.time = lambda: real.time() + self.offset
        monkeypatch.setattr(csessions, "time", clock)

    def days(self, n: float) -> None:
        self.offset += n * DAY

    async def cycle(self, n: int = 1) -> None:
        """One due round, and its jobs finished and written before returning (S1-Q1's cycle
        leaves the round's jobs running until the next one starts)."""
        for _ in range(n):
            await super().cycle()
            await self.c.idle()
            await self.c.writer.flush()
            await self.rt.drain()


@pytest.fixture
async def servers(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put(
        "/api/settings", json={"feature_audit_enabled": True, "alert_grouping_enabled": False}
    )
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


@pytest.fixture
async def lab(rt: Runtime, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[WinLab]:
    lb = WinLab(rt, monkeypatch)
    await lb.start()
    try:
        yield lb
    finally:
        await lb.end()


def basic_cred(
    sim: WinrmSim, profile: str = "nonadmin", password: str | None = None
) -> dict[str, Any]:
    return {"auth": "basic", "username": sim.username(profile), "password": password or sim.password,
            "port": urlsplit(sim.https_url).port, "verify_tls": True, "ca_pem": sim.ca_pem}  # fmt: skip


async def server_device(
    admin: httpx.AsyncClient, sim: WinrmSim, name: str, cred: dict[str, Any] | None = None, *,
    profile_id: int | None = None,
) -> int:  # fmt: skip
    d = await make_device(admin, name=name, host=sim.host, infra_kind="server")
    body: dict[str, Any] = (
        {"profile_id": profile_id} if profile_id else {"credentials": cred or basic_cred(sim)}
    )
    r = await admin.put(f"/api/devices/{d['id']}/node-credentials/winrm", json=body)
    assert r.status_code == 200, r.text
    return int(d["id"])


async def bind(
    admin: httpx.AsyncClient, dev: int, template: str = "windows_server", *, dry_run: bool = False,
    status: int | None = None, **extra: Any,
) -> dict[str, Any]:  # fmt: skip
    r = await admin.post(
        f"/api/devices/{dev}/bindings", json={"template_id": template, "dry_run": dry_run, **extra}
    )
    want = status or (200 if dry_run else 201)
    assert r.status_code == want, r.text
    return dict(r.json())


async def sensors(rt: Runtime, dev: int) -> dict[str, Any]:
    """The device's sensors by name: status, message, enabled, config, channels {key: last_value}."""
    rows = await q(
        rt,
        "SELECT s.id, s.name, s.status, s.status_message, s.enabled, s.config, "
        "(SELECT jsonb_object_agg(c.key, c.last_value) FROM sensor_channels c WHERE c.sensor_id = s.id) AS ch "
        "FROM sensors s WHERE s.device_id = :d",
        d=dev,
    )
    return {r.name: r for r in rows}


async def collection(rt: Runtime, dev: int, source: str = "winrm") -> Any:
    rows = await q(
        rt,
        "SELECT * FROM infra_collection_state WHERE device_id = :d AND source = :s",
        d=dev,
        s=source,
    )
    return rows[0] if rows else None


def auth_attempts(sim: WinrmSim) -> int:
    return sum(1 for e in sim.log() if e.get("auth") == "basic" or e.get("op") == "auth")


# ------------------------------------------------------------------ 1. credential, bind, first collections
async def test_credential_bind_and_first_collections(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_sim: WinrmSim, guard: SecretGuard
) -> None:
    need_credential_kind()
    admin, sim = servers, winrm_sim
    dev = await server_device(admin, sim, "win-e2e")
    # the secret is write-only
    r = await admin.get(f"/api/devices/{dev}/node-credentials")
    assert r.status_code == 200, r.text
    got = next(i for i in r.json()["items"] if i["kind"] == "winrm")["credentials"]
    assert (
        got.get("password_set") is True
        and got.get("password") is None
        and sim.password not in r.text
    ), got

    # the dry run: every query ok, version and support detected, nothing stored
    sim.clear_log()
    p = await bind(admin, dev, dry_run=True)
    assert [(x["id"], x["status"]) for x in p["queries"] if x["status"] != "ok"] == []
    assert (p["detected_version"], p["version_status"]) == (SERVER_2022, "supported")
    assert p["support"]["phase"] == "extended" and p["support"]["support_ends"] == "2031-10-14"
    assert await scalar(rt, "SELECT count(*) FROM template_bindings") == 0
    if await has_table(rt, "infra_winrm_hosts"):
        assert await scalar(rt, "SELECT count(*) FROM infra_winrm_hosts") == 0
    assert_read_only(sim)

    b = await bind(admin, dev)
    assert b["detected_facts"]["platform"] == "3", b["detected_facts"]
    sim.clear_log()
    await lab.cycle(3)
    st = await collection(rt, dev)
    assert st is not None and st.state == "ok", st
    s = await sensors(rt, dev)
    assert s["CPU"].status == "up" and s["CPU"].ch["cpu"] == 37.0, (
        s["CPU"].status_message,
        s["CPU"].ch,
    )
    assert s["Memory"].status == "up"
    up = s["Uptime"]
    boot = datetime(2026, 11, 28, 4, 45, tzinfo=UTC).timestamp()
    age = next(iter(v for v in up.ch.values() if v is not None))
    assert abs(age - (datetime.now(UTC).timestamp() - boot)) < 3600, up.ch
    # pending reboot on the 2022 fixture: a pending file rename, the reason in its own channel
    pr = s["Pending reboot"]
    assert pr.status == "warning", pr.status_message
    assert pr.ch == {
        "pending": 1.0,
        "component_servicing": 0.0,
        "windows_update": 0.0,
        "file_rename_operations": 1.0,
    }, pr.ch
    # the auto_stopped rollup: the stopped automatic service, not the delayed / excluded ones
    rs = s["Automatic services stopped"]
    assert rs.status == "warning" and "QA Application Service" in rs.status_message, (
        rs.status_message
    )
    for other in ("QA Batch Service", "Software Protection", "QA Updater", "Print Spooler"):
        assert other not in rs.status_message
    # sets: volumes by the volume GUID path (C:, D:, the mount point; never the CD-ROM)
    vols = (
        await q(
            rt,
            "SELECT i.key, i.label, i.attributes FROM infra_instances i JOIN infra_instance_sets st ON st.id = i.set_id "
            "WHERE st.binding_id = :b AND st.set_key = 'volumes' ORDER BY i.label",
            b=b["id"],
        )
        if await has_table(rt, "infra_instances")
        else []
    )
    vol_sensors = {n: v for n, v in s.items() if n.startswith("Volume ")}
    assert set(vol_sensors) == {"Volume C:\\", "Volume D:\\", "Volume E:\\Mount\\Logs\\"}, set(
        vol_sensors
    )
    if vols:
        assert all(v.key.startswith("\\\\?\\Volume{") for v in vols), [v.key for v in vols]
    d = vol_sensors["Volume D:\\"]
    assert d.status == "down" and round(d.ch["used_pct"], 1) == 95.0, (
        d.status,
        d.ch,
    )  # 95.02 % ≥ 95
    assert (
        vol_sensors["Volume C:\\"].status == "up"
        and vol_sensors["Volume E:\\Mount\\Logs\\"].status == "up"
    )
    assert "days_to_full" in d.ch
    assert s["Volumes nearly full"].status != "up"
    # services: the automatic, not delayed, not excluded ones (+ none critical by default)
    svc = {n[len("Service ") :]: v for n, v in s.items() if n.startswith("Service ")}
    assert set(svc) == {"Windows Time", "Windows Remote Management (WS-Management)", "Windows Event Log",
                        "DNS Client", "QA Application Service"}, set(svc)  # fmt: skip
    assert svc["QA Application Service"].status == "down" and svc["Windows Time"].status == "up"
    nics = [n for n in s if n.startswith("Interface ")]
    assert len(nics) == 2, nics
    assert s["WinRM collection"].status == "up"
    # Sensor.binding.sensor_key (S3-08): the header finds "uptime" without matching names
    r = await admin.get(f"/api/sensors/{up.id}")
    sb = r.json().get("binding") or {}
    if "sensor_key" in sb:
        assert (sb["kind"], sb["sensor_key"], sb["instance_key"], sb["item_id"]) == (
            "sensor",
            "uptime",
            None,
            None,
        ), sb
    assert_read_only(sim)
    await assert_no_secret(rt, guard, sim.password)


# ------------------------------------------------------------------ 1b. connection test (S3-04)
async def test_connection_test_steps_and_reasons(
    rt: Runtime, servers: httpx.AsyncClient, winrm_sim: WinrmSim, guard: SecretGuard
) -> None:
    need_credential_kind()
    need(
        _mod("netmon.infra.winrm.conntest"),
        "S3-04",
        "the winrm connection test (infra/winrm/conntest.py)",
    )
    admin, sim = servers, winrm_sim
    dev = await server_device(admin, sim, "win-test")
    sim.clear_log()
    r = await admin.post("/api/connection-profiles/test", json={"kind": "winrm", "device_id": dev})
    assert r.status_code == 200, r.text
    t = r.json()
    assert [x["step"] for x in t["steps"]] == [
        "resolve",
        "connect",
        "tls",
        "auth",
        "identify",
        "query",
        "privileges",
    ], t["steps"]
    assert all(x["ok"] for x in t["steps"])
    assert t["about"] == {  # api.md names (owner fix: the WMI names left product_type undefined)
        "caption": t["about"]["caption"],
        "version": SERVER_2022,
        "product_type": 3,
    }, t["about"]
    assert t["privileges"]["state"] == "read_only" and t["certificate_sha256"] == sim.cert_sha256
    # WinRM refused (not in Remote Management Users) → access_denied at auth / identify
    r = await admin.post(
        "/api/connection-profiles/test",
        json={"kind": "winrm", "device_id": dev, "credentials": basic_cred(sim, "no_rmu")},
    )
    assert r.status_code == 502 and r.json()["error"]["code"] == "winrm_error", r.text
    det = r.json()["error"]["details"][0]
    assert det["reason"] == "access_denied" and det["message_l10n"]["he"], det
    # nothing stored by a test
    assert await scalar(rt, "SELECT count(*) FROM template_bindings") == 0
    assert_read_only(sim)
    await assert_no_secret(rt, guard, sim.password)


# ------------------------------------------------------------------ 2. forecast over simulated days
async def test_volume_forecast_over_simulated_days(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_sim: WinrmSim
) -> None:
    need_credential_kind()
    admin, sim = servers, winrm_sim
    dev = await server_device(admin, sim, "win-fc")
    await bind(admin, dev)
    cap = 136365211648  # C: of the 2022 fixture
    free = 44023414784
    step = cap // 100  # one percent of the volume per day
    for day in range(6):
        sim.set_instances("Win32_Volume", {"Name": "C:\\"}, FreeSpace=free - day * step)
        await lab.cycle()
        lab.days(1)
    c = (await sensors(rt, dev))["Volume C:\\"]
    left = (free - 5 * step) / step  # days of one percent each
    assert c.ch["days_to_full"] is not None, (c.ch, c.status_message)
    assert abs(c.ch["days_to_full"] - left) <= 2, (c.ch, left)
    r = await admin.get(f"/api/sensors/{c.id}")
    fc = r.json().get("forecast")
    assert fc and fc["state"] == "ok" and fc["text"]["he"], fc
    assert_read_only(sim)


# ------------------------------------------------------------------ 3. a service stopped and started
async def test_service_stop_and_start(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_sim: WinrmSim
) -> None:
    need_credential_kind()
    admin, sim = servers, winrm_sim
    dev = await server_device(admin, sim, "win-svc")
    await bind(admin, dev)
    await lab.cycle(2)
    assert (await sensors(rt, dev))["Service Windows Time"].status == "up"
    assert (
        sim.set_instances("Win32_Service", {"Name": "W32Time"}, State="Stopped", ProcessId=0) == 1
    )
    # lead ruling 2ced62a: instance sensors and rollups read the value observed now (a `track:
    # event` attribute's confirmation delays only the attribute and its event)
    await lab.cycle()
    s = await sensors(rt, dev)
    assert s["Service Windows Time"].status == "down", s["Service Windows Time"].status_message
    roll = s["Automatic services stopped"]
    assert roll.ch["count"] == 2.0 and "Windows Time" in roll.status_message, (
        roll.ch,
        roll.status_message,
    )
    evs = await q(
        rt,
        "SELECT message FROM events WHERE device_id = :d AND kind = 'status_change' AND sensor_id = :s",
        d=dev,
        s=s["Service Windows Time"].id,
    )
    assert evs, "no status change event for the stopped service"
    sim.set_instances("Win32_Service", {"Name": "W32Time"}, State="Running", ProcessId=1312)
    await lab.cycle()
    s = await sensors(rt, dev)
    assert (
        s["Service Windows Time"].status == "up"
        and s["Automatic services stopped"].ch["count"] == 1.0
    )
    assert_read_only(sim)


# ------------------------------------------------------------------ 4. event log: cursor, restart, cleared log, vendor events
def assert_quiet(sensor: Any) -> None:
    """Nothing counted again. A quiet collection should read 0 / up; today it reads "no data"
    (QA defect, test_quiet_event_log_reads_zero_errors), so either is accepted here and the
    defect is asserted on its own."""
    assert sensor.ch["errors"] in (None, 0.0) and sensor.status != "warning", (
        sensor.status,
        sensor.ch,
        sensor.status_message,
    )


async def test_quiet_event_log_reads_zero_errors(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_sim: WinrmSim
) -> None:
    """architecture § IT.8.5: the event-log sensors count errors per collection, warning at ≥ 1;
    a collection with no new error is the normal case and must read 0 (up)."""
    need_credential_kind()
    admin, sim = servers, winrm_sim
    dev = await server_device(admin, sim, "win-quiet")
    await bind(admin, dev)
    await lab.cycle(2)  # the fixture's records are older than the look-back: nothing new
    s = await sensors(rt, dev)
    for name in ("System log errors", "Application log errors"):
        if s[name].status == "unknown" and "returned no rows" in (s[name].status_message or ""):
            pytest.xfail(
                "QA defect (S3-05 template on the F0 writer rule): a `count` channel over a query "
                "with no rows gives 'No data: the query returned no rows' (unknown), not 0 — "
                "collector/writer.py evaluate_target `if not rows and t.kind == 'sensor'`; the "
                "event-log sensors of windows_server are unknown whenever no new error arrived"
            )
        assert (s[name].status, s[name].ch["errors"]) == ("up", 0.0), (name, s[name].status_message)
    assert_read_only(sim)


def _err(code: int, source: str, message: str) -> dict[str, Any]:
    return {"type": 1, "code": code, "source": source, "message": message}


async def test_event_log_cursor_restart_cleared_and_vendor_events(
    rt: Runtime, servers: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, winrm_sim: WinrmSim
) -> None:
    need_credential_kind()
    admin, sim = servers, winrm_sim
    dev = await server_device(admin, sim, "win-ev")
    await bind(admin, dev)
    lab = WinLab(rt, monkeypatch)
    await lab.start()
    try:
        await lab.cycle()  # first run: the look-back (the fixture's records are older)
        sim.eventlog_add("System", _err(7031, "Service Control Manager", "QA service terminated"),
                         _err(7034, "Service Control Manager", "QA service terminated again"))  # fmt: skip
        sim.eventlog_add(
            "Application", _err(1000, "Application Error", "Faulting application qa-app.exe")
        )
        await lab.cycle()
        s = await sensors(rt, dev)
        assert s["System log errors"].ch["errors"] == 2.0, s["System log errors"].ch
        assert s["Application log errors"].ch["errors"] == 1.0, s["Application log errors"].ch
        await lab.cycle()
        s = await sensors(rt, dev)
        assert_quiet(s["System log errors"])
        cur = await q(
            rt,
            "SELECT query_id, cursor FROM infra_query_cursors c JOIN template_bindings b ON b.id = c.binding_id WHERE b.device_id = :d ORDER BY query_id",
            d=dev,
        )
        assert {c.query_id: c.cursor["log"] for c in cur} == {
            "eventlog_application": "Application",
            "eventlog_system": "System",
        }, cur
    finally:
        await lab.end()
    # a restart of the collector: the stored cursor goes on, nothing is counted twice
    lab = WinLab(rt, monkeypatch)
    await lab.start()
    try:
        await lab.cycle()
        assert_quiet((await sensors(rt, dev))["System log errors"])
        # the log cleared on the server (numbering restarts at 1) plus one new error: read again
        # from the look-back, once, with the note
        sim.eventlog_clear("System")
        sim.eventlog_add(
            "System", _err(41, "Microsoft-Windows-Kernel-Power", "QA unexpected reboot")
        )
        await lab.cycle()
        s = await sensors(rt, dev)
        assert s["System log errors"].ch["errors"] == 1.0, s["System log errors"].ch
        await lab.cycle()
        assert_quiet((await sensors(rt, dev))["System log errors"])
        notes = (
            await q(
                rt, "SELECT last_message FROM infra_query_status WHERE query_id = 'eventlog_system'"
            )
            if await has_table(rt, "infra_query_status")
            else []
        )
        del notes  # where the note is shown is F0's; the kind's text is asserted in test_infra_winrm_kinds_sim
    finally:
        await lab.end()

    # vendor events (S3-09): one per error, prefix System / Application, structured fields,
    # the log / source filters of GET /api/events
    vend = await q(
        rt,
        "SELECT id, message FROM events WHERE device_id = :d AND kind = 'infra_vendor_event' ORDER BY id",
        d=dev,
    )
    need(bool(vend), "S3-09", "event-log rows → vendor events (infra/vendor_events.py)")
    msgs = [v.message for v in vend]
    assert len(msgs) == 4, msgs  # 2 System + 1 Application + 1 after the clear, none twice
    assert (
        sum(m.startswith("System") for m in msgs) == 3
        and sum(m.startswith("Application") for m in msgs) == 1
    ), msgs
    assert all(len(m) <= 300 for m in msgs)
    # [1.11 stage D] the `log` / `source` filters (and `vendor`) are there while infrastructure
    # is in use: the running collector's plan has a device (`infra_in_use`, read in memory). In
    # production the collector always runs; here the read is made with the lab's collector
    # running (after `lab.end()` the suite's runtime has none: a network-only installation,
    # where the parameters are ignored as in 1.10)
    lab = WinLab(rt, monkeypatch)
    await lab.start()
    try:
        await lab.c.reload()  # the plan: the device's link (no collection round)
        r = await admin.get(
            "/api/events", params={"device_id": dev, "kind": "infra_vendor_event", "log": "System"}
        )
        assert r.status_code == 200, r.text
        assert "filters_ignored" not in r.json(), r.json()
        items = r.json()["items"]
        assert len(items) == 3 and all(i["vendor"]["channel"] == "System" for i in items), items
        assert {i["vendor"]["source"] for i in items} == {
            "Service Control Manager",
            "Microsoft-Windows-Kernel-Power",
        }
        r = await admin.get("/api/events", params={"device_id": dev, "source": "application error"})
        assert [i["vendor"]["name"] for i in r.json()["items"]] == ["1000"], r.json()
        r = await admin.get("/api/events", params={"log": "System"})
        assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
            "query",
            "log",
        ], r.text
    finally:
        await lab.end()
    assert_read_only(sim)


# ------------------------------------------------------------------ 5. pending reboot appears and clears
async def test_pending_reboot_appears_and_clears(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_sim_factory: Callable[..., WinrmSim]
) -> None:
    need_credential_kind()
    admin = servers
    sim = winrm_sim_factory(version="2016")  # no pending-reboot marker
    dev = await server_device(admin, sim, "win-2016")
    await bind(admin, dev)
    await lab.cycle(2)
    assert (await sensors(rt, dev))["Pending reboot"].status == "up"
    key = "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Component Based Servicing"
    sim.set_registry(key, {"subkeys": ["Packages", "RebootPending"], "values": {}})
    await lab.cycle()
    pr = (await sensors(rt, dev))["Pending reboot"]
    assert (
        pr.status == "warning"
        and pr.ch["component_servicing"] == 1.0
        and pr.ch["file_rename_operations"] == 0.0
    ), pr.ch
    if has_route(rt, "/api/infra/servers/{device_id}"):  # S3-08: the header's derived fields
        h = (await admin.get(f"/api/infra/servers/{dev}")).json()
        assert h["pending_reboot"]["pending"] is True and h["pending_reboot"]["reasons"] == [
            "component_servicing"
        ], h
        assert h["last_boot"] and h["uptime_s"] > 0 and h["os"]["version"] == "10.0.14393", h
    sim.set_registry(key, {"subkeys": ["Packages"], "values": {}})
    await lab.cycle()
    assert (await sensors(rt, dev))["Pending reboot"].status == "up"
    assert_read_only(sim)


# ------------------------------------------------------------------ 6. privileges: block, bulk accept, withdraw
async def test_privilege_block_bulk_accept_withdraw(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_sim: WinrmSim, guard: SecretGuard
) -> None:
    need_credential_kind()
    need(
        _mod("netmon.infra.winrm.privileges"),
        "S3-04",
        "the Windows privilege check (infra/winrm/privileges.py)",
    )
    need(
        has_route(rt, "/api/infra/servers/privileges/accept-bulk"),
        "S3-08",
        "the servers API (api/infra_servers.py)",
    )
    admin, sim = servers, winrm_sim
    da1 = await server_device(admin, sim, "win-da1", basic_cred(sim, "domain_admin"))
    da2 = await server_device(admin, sim, "win-da2", basic_cred(sim, "domain_admin"))
    la = await server_device(admin, sim, "win-la", basic_cred(sim, "local_admin"))
    ro = await server_device(admin, sim, "win-ro")
    for d in (da1, da2, la, ro):
        await bind(admin, d)
    await lab.cycle(2)
    hosts = {d: (await admin.get(f"/api/infra/servers/{d}")).json() for d in (da1, da2, la, ro)}
    assert hosts[ro]["privileges"]["state"] == "read_only", hosts[ro]
    for d in (da1, da2):
        pv = hosts[d]["privileges"]
        assert pv["state"] == "excess" and pv["method"] == "check_access", pv
        assert any(e["privilege"].startswith("registry write: ") for e in pv["excess"]), pv
        st = await collection(rt, d)
        assert st.state == "blocked" and st.error_class == "excess_privileges", st
    lp = hosts[la]["privileges"]
    assert lp["state"] == "excess" and "uac_filtered" in lp["notes"], lp
    assert any(e["privilege"] == "member of Administrators" for e in lp["excess"]), lp
    # a blocked server is asked only the privilege calls
    sim.clear_log()
    await lab.cycle()
    blocked_classes = {
        e.get("class")
        for e in sim.log()
        if e.get("user", "").endswith("qa-domain-admin") and e.get("op") == "enumerate"
    }
    assert blocked_classes <= {"Win32_Group", "Win32_GroupUser", None}, blocked_classes
    # the list of blocked servers, then a bulk accept over a mixed list
    r = await admin.get("/api/infra/servers", params={"state": "blocked"})
    assert {i["device_id"] for i in r.json()["items"]} >= {da1, da2}, r.json()
    body = {"items": [{"device_id": da1, "digest": hosts[da1]["privileges"]["digest"]},
                      {"device_id": da2, "digest": "0" * 64},
                      {"device_id": ro, "digest": "1" * 64},
                      {"device_id": 987654, "digest": "2" * 64}], "confirm": "accept_risk"}  # fmt: skip
    r = await admin.post("/api/infra/servers/privileges/accept-bulk", json=body)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["accepted"] == [da1], res
    assert {x["device_id"]: x["reason"] for x in res["refused"]} == {
        da2: "privileges_changed",
        ro: "not_excess",
        987654: "not_found",
    }, res
    audit = await q(rt, "SELECT changes FROM audit_log WHERE action = 'infra_servers.risk_accept'")
    assert len(audit) == 1, audit
    await lab.cycle()
    assert (await collection(rt, da1)).state == "ok" and (
        await collection(rt, da2)
    ).state == "blocked"
    # withdraw: blocked again at the next collection
    r = await admin.delete(f"/api/infra/servers/{da1}/privileges/accept")
    assert r.status_code == 200 and r.json()["risk"]["accepted"] is False, r.text
    await lab.cycle()
    assert (await collection(rt, da1)).state == "blocked"
    assert await q(rt, "SELECT 1 FROM audit_log WHERE action = 'infra_servers.risk_withdraw'")
    assert_read_only(sim)
    await assert_no_secret(rt, guard, sim.password)


# ------------------------------------------------------------------ 7. version status by date
async def test_version_status_by_date_server_2016(
    rt: Runtime, servers: httpx.AsyncClient, winrm_sim_factory: Callable[..., WinrmSim]
) -> None:
    need_credential_kind()
    from netmon.infra.bindings import service as svc

    admin = servers
    sim = winrm_sim_factory(version="2016")
    dev = await server_device(admin, sim, "win-2016-date")
    b = await bind(admin, dev)
    assert (b["detected_version"], b["version_status"]) == ("10.0.14393", "supported"), b
    assert b["support"]["support_ends"] == "2027-01-12"
    async with rt.sessionmaker() as s:
        assert await svc.support_pass(s, rt, datetime(2027, 1, 12, 12, tzinfo=UTC)) == []
        evs = await svc.support_pass(s, rt, datetime(2027, 1, 13, 12, tzinfo=UTC))
        await s.commit()
    assert len(evs) == 1 and "out of vendor support" in evs[0].message, [e.message for e in evs]
    assert (
        await scalar(rt, "SELECT version_status FROM template_bindings WHERE id = :b", b=b["id"])
        == "best_effort"
    )
    async with rt.sessionmaker() as s:  # the pass does not repeat the event
        assert await svc.support_pass(s, rt, datetime(2027, 1, 14, 12, tzinfo=UTC)) == []
    assert_read_only(sim)


# ------------------------------------------------------------------ 8. auth failures: back-off and the cross-target pause
async def test_auth_failure_backoff_and_cross_target_pause(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_sim: WinrmSim, guard: SecretGuard
) -> None:
    need_credential_kind()
    admin, sim = servers, winrm_sim
    wrong = secrets.token_urlsafe(18)  # per run, not the simulator's
    dev = await server_device(admin, sim, "win-bad", basic_cred(sim, password=wrong))
    await bind(admin, dev)
    sim.clear_log()
    await lab.cycle()
    st = await collection(rt, dev)
    assert st.state in ("failed", "error") and st.error_step == "auth", st
    await lab.cycle()
    st = await collection(rt, dev)
    assert st.state == "backoff" and st.auth_failures == 2, st
    asked = auth_attempts(sim)
    await lab.cycle()
    assert auth_attempts(sim) == asked, "the server was asked again during the back-off"

    # six servers sharing one failing credential (a connection profile) → paused everywhere
    r = await admin.post(
        "/api/connection-profiles",
        json={
            "kind": "winrm",
            "name": "Windows read",
            "credentials": basic_cred(sim, password=wrong),
        },
    )
    assert r.status_code == 201, r.text
    pid = int(r.json()["id"])
    ids = [await server_device(admin, sim, f"win-x{i}", profile_id=pid) for i in range(6)]
    for d in ids:
        await bind(admin, d)
    await lab.cycle()
    paused = await q(rt, "SELECT credential_ref, failed_targets FROM infra_credential_backoff")
    assert [(p.credential_ref, p.failed_targets) for p in paused] == [(f"profile:{pid}", 6)], paused
    assert await q(
        rt,
        "SELECT 1 FROM audit_log WHERE action = 'infra_credential.pause' AND actor_type = 'system'",
    )
    seventh = await server_device(admin, sim, "win-x7", profile_id=pid)
    await bind(admin, seventh)
    asked = auth_attempts(sim)
    await lab.cycle()
    assert auth_attempts(sim) == asked, "a server was asked while its credential is paused"
    st = await collection(rt, seventh)
    assert "every device" in (st.error or ""), st
    assert_read_only(sim)
    await assert_no_secret(rt, guard, sim.password, wrong)


# ------------------------------------------------------------------ 9. AD computer import (S3-10)
LDAP_SIM = Path(__file__).resolve().parents[2] / "tests" / "sim" / "ldap"


@pytest.fixture
def windows_ad(tmp_path: Path) -> Iterator[tuple[Any, str, str]]:
    """tests/sim/ldap with the Windows computers (windows.yaml): (server, CA PEM, the run's password)."""
    import sys

    sys.path.insert(0, str(LDAP_SIM))
    try:
        import yaml
        from fake_ad import FakeAD, FakeADThread, load_directory
        from make_certs import make_certs
    finally:
        sys.path.remove(str(LDAP_SIM))
    data = yaml.safe_load((LDAP_SIM / "windows.yaml").read_text(encoding="utf-8"))
    pw = secrets.token_urlsafe(18)  # per run: the fixture holds no password
    data["default_password"] = pw
    certs = make_certs(tmp_path / "ad-certs")
    with FakeADThread(FakeAD(load_directory(data), certs)) as ad:
        yield ad, certs.ca.read_text(encoding="ascii"), pw


def test_fake_ad_serves_the_windows_computers(windows_ad: tuple[Any, str, str]) -> None:
    """The additive computer objects (tests/sim/ldap/windows.yaml) over LDAPS, read the way the
    import reads them (architecture § IT.8.8): the filter, the eight attributes, the OU tree."""
    import ssl

    import ldap3

    ad, ca, pw = windows_ad
    tls = ldap3.Tls(validate=ssl.CERT_REQUIRED, ca_certs_data=ca, version=ssl.PROTOCOL_TLS_CLIENT)
    srv = ldap3.Server("localhost", port=ad.ldaps_port, use_ssl=True, tls=tls)
    with ldap3.Connection(srv, user="svc-read@example.test", password=pw, auto_bind=True) as c:
        attrs = ["name", "dNSHostName", "operatingSystem", "operatingSystemVersion", "userAccountControl",
                 "lastLogonTimestamp", "distinguishedName", "objectGUID"]  # fmt: skip
        c.search(
            "OU=Example,DC=example,DC=test",
            "(&(objectCategory=computer)(objectClass=computer))",
            attributes=attrs,
        )
        names = sorted(str(e.name) for e in c.entries)
        assert len(names) == 30 and names.count("qa-dup") == 2, (
            names
        )  # + qa-default-01 under CN=Computers
        by = {str(e.distinguishedName): e for e in c.entries}
        assert (
            int(str(by["CN=qa-srv-03,OU=Servers,OU=Example,DC=example,DC=test"].userAccountControl))
            & 2
        )
        assert not by["CN=qa-srv-05,OU=Servers,OU=Example,DC=example,DC=test"].dNSHostName.values
        c.search(
            "DC=example,DC=test",
            "(objectClass=organizationalUnit)",
            search_scope=ldap3.LEVEL,
            attributes=["ou"],
        )
        assert {str(e.ou) for e in c.entries} == {"Example", "Groups"}
    with pytest.raises(ldap3.core.exceptions.LDAPBindError):
        ldap3.Connection(srv, user="svc-read@example.test", password=pw + "x", auto_bind=True)


async def test_ad_import_from_the_fake_ad(
    rt: Runtime, servers: httpx.AsyncClient, windows_ad: tuple[Any, str, str], guard: SecretGuard
) -> None:
    need_credential_kind()
    need(
        _mod("netmon.infra.servers.adimport"),
        "S3-10",
        "AD computer import (infra/servers/adimport.py)",
    )
    admin = servers
    ad, ca, pw = windows_ad
    await admin.put("/api/settings", json={"infra_ad_import_max": 100})
    r = await admin.post("/api/connection-profiles", json={"kind": "winrm", "name": "AD read", "credentials": {
        "auth": "kerberos", "username": "svc-read@example.test", "password": pw, "realm": "EXAMPLE.TEST"}})  # fmt: skip
    assert r.status_code == 201, r.text
    pid = int(r.json()["id"])
    flt = {"server_os_only": True, "skip_disabled": True, "stale_days": 90, "name_regex": None}
    body = {"dc_host": "localhost", "port": ad.ldaps_port, "tls": "ldaps", "credential": {"profile_id": pid},
            "base_dn": "OU=Servers,OU=Example,DC=example,DC=test", "filter": flt, "ca_pem": ca}  # fmt: skip
    # the DC is not a device using the credential: the stored password is not sent → typed again
    r = await admin.post("/api/discovery/ad-import/preview", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required", r.text
    assert r.json()["error"]["details"][0]["loc"] == ["body", "password"]
    assert ad.binds == [] or all(b["password_empty"] for b in ad.binds), ad.binds
    body["password"] = pw
    # the OU tree, then the preview
    r = await admin.post(
        "/api/discovery/ad-import/ou-tree", json={k: v for k, v in body.items() if k != "filter"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["root_dn"] == "OU=Servers,OU=Example,DC=example,DC=test"
    assert [i["name"] for i in r.json()["items"]] == ["Branch"], r.json()
    existing = await make_device(admin, name="qa-srv-01", host="qa-srv-01.example.test")
    r = await admin.post("/api/discovery/ad-import/preview", json=body)
    assert r.status_code == 200, r.text
    pv = r.json()
    assert pv["skipped"] == {"disabled": 1, "stale": 1, "not_server": 0}, pv["skipped"]
    items = {(i["name"], i["dn"]): i for i in pv["items"]}
    assert (
        pv["total"] == len(pv["items"]) == 25 and pv["capped"] is False
    )  # 25 servers + branch + qa-dup − 2 skipped
    first = next(i for i in pv["items"] if i["name"] == "qa-srv-01")
    assert first["match"]["device_id"] == existing["id"] and first["proposed"] == "link", first
    dups = [i for i in pv["items"] if i["name"] == "qa-dup"]
    assert len(dups) == 1 and dups[0]["match"] is None  # only the Branch one is under the base
    assert all(i["guid"] for i in items.values())
    # the domain root (base DN omitted → defaultNamingContext): the desktops counted as not servers
    r = await admin.post("/api/discovery/ad-import/preview", json={**body, "base_dn": None})
    assert r.status_code == 200, r.text
    assert r.json()["root_dn"] == "DC=example,DC=test" and r.json()["skipped"]["not_server"] == 2, (
        r.json()["skipped"]
    )
    # a cap below the result names its setting (never a silent cut)
    await admin.put("/api/settings", json={"infra_ad_import_max": 10})
    r = await admin.post("/api/discovery/ad-import/preview", json=body)
    cp = r.json()
    assert (cp["capped"], cp["cap"], cp["setting"], len(cp["items"])) == (
        True,
        10,
        "infra_ad_import_max",
        10,
    ), cp
    assert cp["total"] == 25
    await admin.put("/api/settings", json={"infra_ad_import_max": 100})
    # import into a group, no template: created / linked / skipped counted, audited without the username
    g = (await admin.post("/api/groups", json={"name": "AD servers", "parent_id": None})).json()
    r = await admin.post(
        "/api/discovery/ad-import", json={**body, "group_id": g["id"], "templates": []}
    )
    assert r.status_code == 201, r.text
    res = r.json()
    assert res["created"] == 24 and res["linked"] == 1, res
    kinds = await q(rt, "SELECT DISTINCT infra_kind FROM devices WHERE group_id = :g", g=g["id"])
    assert [k.infra_kind for k in kinds] == ["server"]
    audit = await q(
        rt,
        "SELECT CAST(changes AS text) AS c FROM audit_log WHERE action = 'infra_servers.ad_import'",
    )
    assert len(audit) == 1 and "svc-read" not in audit[0].c and pw not in audit[0].c, audit
    # plain LDAP is refused
    r = await admin.post("/api/discovery/ad-import/preview", json={**body, "tls": "none"})
    assert r.status_code == 422, r.text
    assert all(b["tls"] for b in ad.binds), "a bind went over plain LDAP"
    await assert_no_secret(rt, guard, pw)


# ------------------------------------------------------------------ 10. Kerberos, NTLM, HTTP with encryption
def krb_cred(kdc: WinrmKdc, sim: WinrmSim, transport: str = "https") -> dict[str, Any]:
    """A `kerberos` credential for the KDC sim's svc-read (realm and KDC from its krb5.conf, the
    SPN host the simulator's acceptor has; the password generated per run by the fixture)."""
    import re

    conf = kdc.krb5_conf.read_text()
    realm = re.search(r"default_realm\s*=\s*(\S+)", conf).group(1)  # type: ignore[union-attr]
    kdc_host = re.search(r"^\s*kdc\s*=\s*(\S+)", conf, re.M).group(1)  # type: ignore[union-attr]
    port = urlsplit(sim.https_url if transport == "https" else sim.http_url).port
    out = {"auth": "kerberos", "username": f"{kdc.user}@{realm}", "password": kdc.password, "realm": realm,
           "kdc": [kdc_host], "spn_host": "winrm.example.test", "transport": transport, "port": port}  # fmt: skip
    if transport == "https":
        out.update(verify_tls=True, ca_pem=sim.ca_pem)
    return out


async def test_kerberos_bind_and_collect(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_kdc: WinrmKdc,
    winrm_sim_factory: Callable[..., WinrmSim], guard: SecretGuard,
) -> None:  # fmt: skip
    """The default auth (Kerberos, raw gssapi, password → MEMORY: ccache) over HTTPS against the
    KDC sim: bound and collected; never an NTLM attempt."""
    need_credential_kind()
    need(
        _mod("netmon.kerberos_conf"),
        "S3-07",
        "the shared krb5.conf composer (netmon/kerberos_conf.py)",
    )
    admin = servers
    winrm_kdc.ensure_up()  # the module's KDC still answers (restarted on its port if not)
    sim = winrm_sim_factory(kdc=winrm_kdc.dir, kerberos_users={winrm_kdc.user: "nonadmin"})
    dev = await server_device(admin, sim, "win-krb", krb_cred(winrm_kdc, sim))
    await bind(admin, dev)
    await lab.cycle(2)
    st = await collection(rt, dev)
    assert st.state == "ok", (st.state, st.error_step, st.error_class, st.error, sim.log()[-3:])
    assert (await sensors(rt, dev))["CPU"].status == "up"
    log = sim.log()
    assert any(e.get("auth") == "kerberos" for e in log), log[-3:]
    assert not any(e.get("auth") == "ntlm" for e in log)
    assert_read_only(sim)
    await assert_no_secret(rt, guard, winrm_kdc.password)


async def test_kerberos_over_http_with_encryption_when_https_only_is_off(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_kdc: WinrmKdc,
    winrm_sim_factory: Callable[..., WinrmSim], guard: SecretGuard,
) -> None:  # fmt: skip
    """HTTP with MS-WSMV encryption while infra_encrypted_transport_only is OFF (regression test of the QA
    defect of 2026-12-04: the session opened under the default protections; fixed in 6ee48d1)."""
    need_credential_kind()
    need(
        _mod("netmon.kerberos_conf"),
        "S3-07",
        "the shared krb5.conf composer (netmon/kerberos_conf.py)",
    )
    admin = servers
    winrm_kdc.ensure_up()  # the module's KDC still answers (restarted on its port if not)
    sim = winrm_sim_factory(kdc=winrm_kdc.dir, kerberos_users={winrm_kdc.user: "nonadmin"})
    r = await admin.put("/api/settings", json={"infra_encrypted_transport_only": False})
    assert r.status_code == 200 and r.json()["infra_encrypted_transport_only"] is False, r.text
    dev = await server_device(admin, sim, "win-krb-http", krb_cred(winrm_kdc, sim, "http"))
    await bind(admin, dev)
    await lab.cycle(2)
    st = await collection(rt, dev)
    assert st.state == "ok", (st.state, st.error_step, st.error_class, st.error)
    log = sim.log()
    assert any(e.get("auth") == "kerberos" and e.get("encrypted") for e in log), log[-3:]
    assert_read_only(sim)
    await assert_no_secret(rt, guard, winrm_kdc.password)


async def test_ntlm_collects_when_allowed(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_sim: WinrmSim, guard: SecretGuard
) -> None:
    """NTLM while infra_ntlm_allowed is ON (regression test of the same defect, fixed in 6ee48d1)."""
    need_credential_kind()
    admin, sim = servers, winrm_sim
    r = await admin.put("/api/settings", json={"infra_ntlm_allowed": True})
    assert r.status_code == 200 and r.json()["infra_ntlm_allowed"] is True, r.text
    cred = {**basic_cred(sim), "auth": "ntlm", "username": sim.username(domain=True)}
    dev = await server_device(admin, sim, "win-ntlm", cred)
    await bind(admin, dev)
    await lab.cycle(2)
    st = await collection(rt, dev)
    assert st.state == "ok", (st.state, st.error_step, st.error_class, st.error)
    assert any(e.get("auth") == "ntlm" for e in sim.log())
    assert_read_only(sim)
    await assert_no_secret(rt, guard, sim.password)


# ------------------------------------------------------------------ owner: Server 2025, a non-admin account
async def test_service_list_denied_said_up_front_and_on_the_sensor(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab,
    winrm_sim_factory: Callable[..., WinrmSim],
) -> None:  # fmt: skip
    """A dedicated non-admin account on Server 2025: CPU / memory / uptime work, the Service Control
    Manager refuses Win32_Service (WS-Man 0x80338104). The connection test and the bind preview say
    so before collection (the `services_denied` note, the services set's `status`, the query's
    grant text naming the guide's section 3.1); no preview reuses an earlier credential's result;
    the services sensors say "Access denied (…Service Control Manager…)" once, not the fault twice."""
    need_credential_kind()
    admin = servers
    sim = winrm_sim_factory(version="2025")
    dev = await server_device(admin, sim, "win-2025-scm", basic_cred(sim, "no_scm"))
    # the connection test: every step passes, the report warns
    r = await admin.post("/api/connection-profiles/test", json={"kind": "winrm", "device_id": dev})
    assert r.status_code == 200, r.text
    t = r.json()
    assert all(s["ok"] for s in t["steps"]), t["steps"]
    assert t["about"]["product_type"] == 3 and t["about"]["version"] == "10.0.26100"
    assert t["privileges"]["state"] == "read_only"
    assert "services_denied" in t["privileges"]["notes"], t["privileges"]

    def denied_preview(p: dict[str, Any]) -> None:
        assert "services_denied" in p["winrm"]["privileges"]["notes"], p["winrm"]["privileges"]
        assert p["winrm"]["counts"]["services"]["status"] == "denied", p["winrm"]["counts"]
        assert p["winrm"]["counts"]["services"]["rows"] == 0
        qs = {x["id"]: x for x in p["queries"]}
        assert qs["services"]["status"] == "denied", qs["services"]
        assert "section 3.1" in qs["services"]["right_to_grant"]["en"]
        assert "סעיף 3.1" in qs["services"]["right_to_grant"]["he"]
        assert qs["cpu"]["status"] == "ok" and qs["os"]["status"] == "ok"

    denied_preview(await bind(admin, dev, dry_run=True))
    # the same device with an account that may list the services: the preview reads them now …
    r = await admin.put(
        f"/api/devices/{dev}/node-credentials/winrm", json={"credentials": basic_cred(sim)}
    )
    assert r.status_code == 200, r.text
    p = await bind(admin, dev, dry_run=True)
    assert (
        "status" not in p["winrm"]["counts"]["services"]
        and p["winrm"]["counts"]["services"]["rows"] > 0
    )
    assert "services_denied" not in p["winrm"]["privileges"]["notes"]
    # … and back to the refused account: denied again, nothing kept from the run before
    r = await admin.put(
        f"/api/devices/{dev}/node-credentials/winrm",
        json={"credentials": basic_cred(sim, "no_scm")},
    )
    assert r.status_code == 200, r.text
    denied_preview(await bind(admin, dev, dry_run=True))
    # windows_app_generic's picker: the warning says why
    p = await bind(admin, dev, "windows_app_generic", dry_run=True)
    assert p["winrm"]["services"] is None
    assert any("Service Control Manager" in w for w in p["warnings"]), p["warnings"]
    # collection: the rest works, the services sensors say access denied once
    await bind(admin, dev)
    await lab.cycle(2)
    s = await sensors(rt, dev)
    assert s["CPU"].status == "up" and s["Memory"].status == "up", s["CPU"].status_message
    msg = s["Automatic services stopped"].status_message or ""
    assert msg.startswith("Access denied (the account may not list the Windows services"), msg
    assert "section 3.1" in msg
    assert msg.count("access denied") + msg.count("Access denied") == 1, msg
    assert "WS-Management service cannot process" not in msg
