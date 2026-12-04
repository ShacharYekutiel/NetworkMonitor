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
import json
import logging
import secrets
import types
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime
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
    app = getattr(rt, "app", None)
    routes = getattr(app, "routes", None)
    if routes is None:
        from netmon.app import create_app  # noqa: F401 - only to tell "no app" from "no route"

        return False
    return any(getattr(r, "path", None) == path for r in routes)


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
    assert t["about"]["Version"] == SERVER_2022 or t["about"].get("version") == SERVER_2022, t[
        "about"
    ]
    assert t["privileges"]["state"] == "read_only" and t["certificate_sha256"] == sim.cert_sha256
    # WinRM refused (not in Remote Management Users) → access_denied at auth / identify
    r = await admin.post(
        "/api/connection-profiles/test",
        json={"kind": "winrm", "device_id": dev, "credentials": basic_cred(sim, "no_rmu")},
    )
    assert r.status_code == 502 and r.json()["error"] == "winrm_error", r.text
    det = r.json()["details"][0]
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
    # `State` is a `track: event` attribute: F0 confirms a change at the next collection before
    # writing it, and the instance sensor reads the attribute, so the stop shows at the second
    # collection (a question to the lead; neither timing is asserted here)
    await lab.cycle(2)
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
    await lab.cycle(2)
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
    r = await admin.get(
        "/api/events", params={"device_id": dev, "kind": "infra_vendor_event", "log": "System"}
    )
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert len(items) == 3 and all(i["vendor"]["channel"] == "System" for i in items), items
    assert {i["vendor"]["source"] for i in items} == {
        "Service Control Manager",
        "Microsoft-Windows-Kernel-Power",
    }
    r = await admin.get("/api/events", params={"device_id": dev, "source": "application error"})
    assert [i["vendor"]["name"] for i in r.json()["items"]] == ["1000"], r.json()
    r = await admin.get("/api/events", params={"log": "System"})
    assert r.status_code == 422 and r.json()["details"][0]["loc"] == ["query", "log"], r.text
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
async def test_ad_import_from_the_fake_ad(rt: Runtime, servers: httpx.AsyncClient) -> None:
    need_credential_kind()
    need(
        _mod("netmon.infra.servers.adimport"),
        "S3-10",
        "AD computer import (infra/servers/adimport.py)",
    )
    need(
        False,
        "S3-10",
        "the computer objects in tests/sim/ldap are added with the import's first commit (QA, additive)",
    )


# ------------------------------------------------------------------ 10. Kerberos against the KDC sim
@pytest.mark.xfail(
    strict=True,
    reason="QA defect (S3-02 session, reported 2026-12-04): WinrmSession.open builds the client under "
    "the default protections (infra/winrm/session.py open → `_build(self.policy or auth.Policy())`), "
    "so HTTP with encryption is refused at open although infra_winrm_https_only is OFF",
)
async def test_kerberos_bind_and_collect_over_http_with_encryption(
    rt: Runtime, servers: httpx.AsyncClient, lab: WinLab, winrm_kdc: WinrmKdc,
    winrm_sim_factory: Callable[..., WinrmSim], monkeypatch: pytest.MonkeyPatch, guard: SecretGuard,
) -> None:  # fmt: skip
    need_credential_kind()
    need(
        _mod("netmon.kerberos_conf"),
        "S3-07",
        "the shared krb5.conf composer (netmon/kerberos_conf.py)",
    )
    admin = servers
    sim = winrm_sim_factory(kdc=winrm_kdc.dir, kerberos_users={winrm_kdc.user: "nonadmin"})
    await admin.put("/api/settings", json={"infra_winrm_https_only": False})
    monkeypatch.setenv("KRB5_CONFIG", str(winrm_kdc.krb5_conf))
    realm = winrm_kdc.krb5_conf.read_text().split("default_realm", 1)[1].split("=", 1)[1].split()[0]
    cred = {"auth": "kerberos", "username": f"{winrm_kdc.user}@{realm}", "password": winrm_kdc.password,
            "realm": realm, "spn_host": "winrm.example.test", "transport": "http",
            "port": urlsplit(sim.http_url).port}  # fmt: skip
    dev = await server_device(admin, sim, "win-krb", cred)
    await bind(admin, dev)
    await lab.cycle(2)
    assert (await collection(rt, dev)).state == "ok"
    assert (await sensors(rt, dev))["CPU"].status == "up"
    log = sim.log()
    assert any(e.get("auth") == "kerberos" and e.get("encrypted") for e in log), log[-3:]
    assert not any(e.get("auth") == "ntlm" for e in log)
    assert_read_only(sim)
    await assert_no_secret(rt, guard, winrm_kdc.password)
    json.dumps(cred)  # nothing else to do with it
