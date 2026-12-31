"""[1.11] The built-in IPMI client (pyghmi, `netmon.infra.ipmi.native`) for a server without
ipmitool (a native Windows install): the client choice (`infra_ipmi_backend`), the same parsed
answers as ipmitool's against OpenIPMI's ipmi_sim, the read-only allow-list of IPMI requests,
cipher suite and privilege, timeout and the thread cap, and no password anywhere."""

from __future__ import annotations

import asyncio
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx
from netmon.infra.ipmi import native, parse, runner
from netmon.infra.ipmi.runner import CommandRefused, IpmiFailed, IpmiSession
from netmon.infra.kinds import ipmi_read
from tests.conftest import requires_db
from tests.test_stage_e_ipmi import _q, ipmi_sim, start_sim  # noqa: F401 - the simulator fixture

needs_pyghmi = pytest.mark.skipif(not native.available(), reason="pyghmi not installed")

# the sim's two Full Sensor Records (tests/sim/ipmi/sim.emu, record id 0 / 1)
CPU_TEMP = bytes(
    [0x00, 0x00, 0x51, 0x01, 0x33, 0x20, 0x00, 0x01, 0x03, 0x01, 0x7F, 0x68, 0x01, 0x01, 0x95,
     0x0A, 0x95, 0x0A, 0x3F, 0x3F, 0x00, 0x01, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00,
     0x00, 0x2D, 0x00, 0x00, 0xFF, 0x00, 0x78, 0x64, 0x5A, 0x00, 0x00, 0x00, 0x02, 0x02, 0x00,
     0x00, 0x00, 0xC8]
) + b"CPU Temp"  # fmt: skip
WRITES = {  # IPMI requests that change something: never in the allow-list
    (0x00, 0x02): "Chassis Control",
    (0x00, 0x04): "Chassis Identify",
    (0x00, 0x06): "Set Power Restore Policy",
    (0x00, 0x08): "Set System Boot Options",
    (0x04, 0x26): "Set Sensor Thresholds",
    (0x06, 0x02): "Cold Reset",
    (0x06, 0x03): "Warm Reset",
    (0x06, 0x22): "Reset Watchdog Timer",
    (0x06, 0x24): "Set Watchdog Timer",
    (0x06, 0x40): "Set Channel Access",
    (0x06, 0x45): "Set User Access",
    (0x06, 0x47): "Set User Password",
    (0x06, 0x52): "Master Write-Read",
    (0x0A, 0x12): "Write FRU Data",
    (0x0A, 0x24): "Add SDR",
    (0x0A, 0x27): "Clear SDR Repository",
    (0x0A, 0x47): "Clear SEL",
    (0x0C, 0x01): "Set LAN Configuration Parameters",
}


# ------------------------------------------------------------------ the client choice (pure)
@pytest.mark.parametrize(
    ("setting", "ipmitool", "pyghmi", "want"),
    [
        ("auto", True, True, "ipmitool"),  # Docker / Linux: as before 1.11
        ("auto", False, True, "pyghmi"),  # a native Windows install
        ("auto", True, False, "ipmitool"),
        ("auto", False, False, None),
        ("ipmitool", True, True, "ipmitool"),
        ("ipmitool", False, True, None),
        ("pyghmi", True, True, "pyghmi"),
        ("pyghmi", True, False, None),
        ("something else", False, True, "pyghmi"),  # an unknown value is auto
        (None, True, True, "ipmitool"),
    ],
)
def test_backend_choice(
    monkeypatch: pytest.MonkeyPatch, setting: Any, ipmitool: bool, pyghmi: bool, want: Any
) -> None:
    monkeypatch.setattr(
        runner.shutil, "which", lambda _n: "/usr/bin/ipmitool" if ipmitool else None
    )
    monkeypatch.setattr(native, "available", lambda: pyghmi)
    assert runner.backend_for(setting) == want
    assert runner.installed() is (ipmitool or pyghmi)


async def test_a_forced_missing_client_is_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner.shutil, "which", lambda _n: None)
    monkeypatch.setattr(native, "available", lambda: True)
    s = IpmiSession()
    s.apply_ctx(ExecCtx(ipmi_backend="ipmitool"))
    with pytest.raises(CollectFailure) as e:
        await s.open(DeviceRef(1, "b", "h", "bmc"), {"username": "u", "password": "p"})
    assert e.value.error_class == "not_installed" and "ipmitool" in str(e.value)
    assert ipmi_read.installed() is True  # the kind is installed: the built-in client is there


def test_the_setting_is_declared_like_the_other_infra_settings() -> None:
    from netmon.services import settings as s

    assert s.SERVERS_OTHER == {"infra_ipmi_backend": "auto"}
    assert s.defaults()["infra_ipmi_backend"] == "auto"
    assert s.IPMI_BACKENDS == runner.BACKENDS
    assert 20 < len(s.SERVERS_REASONS["infra_ipmi_backend"]) <= 160
    from netmon.infra.collector.runtime import SOURCE_CTX_KEYS

    assert SOURCE_CTX_KEYS["ipmi_backend"] == "infra_ipmi_backend"
    assert ExecCtx().ipmi_backend == "auto"


@requires_db
async def test_the_setting_through_the_api(admin: httpx.AsyncClient) -> None:
    try:
        for good in ("pyghmi", "ipmitool", "auto"):
            r = await admin.put("/api/settings", json={"infra_ipmi_backend": good})
            assert r.status_code == 200 and r.json()["infra_ipmi_backend"] == good, r.text
        for bad in ("IPMITOOL", "native", "", 1, True):
            r = await admin.put("/api/settings", json={"infra_ipmi_backend": bad})
            assert r.status_code == 422, (bad, r.text)
            assert r.json()["error"]["details"][0]["loc"][:2] == ["body", "infra_ipmi_backend"]
        assert (await admin.get("/api/settings")).json()["infra_ipmi_backend"] == "auto"
    finally:
        await admin.put("/api/settings", json={"infra_ipmi_backend": "auto"})


# ------------------------------------------------------------------ read-only (pure)
def test_the_allow_list_has_only_reads() -> None:
    assert set(native.IPMI_REQUESTS) == set(runner.READ_COMMANDS) == set(native.READERS)
    every = set().union(*native.IPMI_REQUESTS.values())
    assert not every & set(WRITES)
    assert every == {(0x06, 0x01), (0x00, 0x01), (0x0A, 0x10), (0x0A, 0x11), (0x0A, 0x20),
                     (0x0A, 0x22), (0x0A, 0x23), (0x04, 0x2D)}  # fmt: skip


class _FakeSession:
    """A logged-in pyghmi session that answers Get Device ID (and records what it was sent)."""

    instances: list[_FakeSession] = []
    initting_sessions: dict[Any, Any] = {}

    def __init__(self, **kw: Any) -> None:
        self.kw = kw
        self.sent: list[tuple[int, int]] = []
        self.logged = 1
        self.logged_out = False
        import hashlib

        self.currhashlib = hashlib.sha256
        _FakeSession.instances.append(self)

    def raw_command(self, netfn: int, command: int, data: Any = (), rslun: int = 0) -> Any:
        self.sent.append((netfn, command))
        return {"code": 0, "data": [0x20, 0x81, 0x02, 0x10, 0x02, 0xBF, 0xA2, 0x02, 0, 1, 2]}

    def logout(self) -> None:
        self.logged = 0
        self.logged_out = True


@needs_pyghmi
def test_the_guard_refuses_anything_outside_the_read(monkeypatch: pytest.MonkeyPatch) -> None:
    sess = _FakeSession()
    g = native._Guard(sess, "mc")  # noqa: SLF001
    for netfn, cmd in [*WRITES, (0x00, 0x01), (0x0A, 0x23), (0x30, 0x01)]:
        with pytest.raises(native.RequestRefused):
            g.request(netfn, cmd)
    assert sess.sent == [] and g.sent == []
    assert g.request(0x06, 0x01)[0] == 0 and sess.sent == [(0x06, 0x01)]


async def test_the_session_refuses_a_write_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_pyghmi() -> Any:
        raise AssertionError("pyghmi must not be reached")

    monkeypatch.setattr(native, "_session_classes", no_pyghmi)
    s = IpmiSession()
    s.device = DeviceRef(1, "bmc", "127.0.0.1", "bmc")
    s.backend = "pyghmi"
    s._secret = {"username": "monitor", "password": "x"}  # noqa: SLF001
    for cmd in ("chassis power off", "bootdev", "raw", "sol", "user", "lan set", "", None):
        with pytest.raises(CommandRefused):
            await s.run(cmd)  # type: ignore[arg-type]
    for bad in ({"cipher_suite": 0}, {"cipher_suite": 1}):
        s._secret = {"username": "monitor", "password": "x", **bad}  # noqa: SLF001
        with pytest.raises(CommandRefused):
            await s.run("mc")
    s._secret = {"username": "monitor", "password": "x"}  # noqa: SLF001
    s.device = DeviceRef(1, "bmc", "-oProxyCommand=x", "bmc")
    with pytest.raises(CommandRefused):
        await s.run("mc")
    assert s.runs == [] and s.requests == []
    with pytest.raises(native.RequestRefused):
        native.read_blocking("chassis power off", "h", 623, "u", "p", 17, attempts=1,
                             deadline=time.monotonic() + 5, limit=4096)  # fmt: skip


@needs_pyghmi
async def test_a_reader_that_strays_is_stopped_at_the_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even a faulty reader cannot send a write: the guard refuses it, nothing reaches the BMC,
    the read fails as `CommandRefused` and the session is closed."""

    def chassis_control(g: Any, _limit: int) -> str:
        g.request(0x00, 0x02, (0x00,))  # Chassis Control: power down
        return ""

    _FakeSession.instances.clear()
    monkeypatch.setattr(native, "_session_classes", lambda: {17: _FakeSession, 3: _FakeSession})
    monkeypatch.setitem(native.READERS, "mc", chassis_control)
    s = IpmiSession()
    s.device = DeviceRef(1, "bmc", "127.0.0.1", "bmc")
    s.backend = "pyghmi"
    s._secret = {"username": "monitor", "password": "x"}  # noqa: SLF001
    with pytest.raises(CommandRefused):
        await s.run("mc")
    [sess] = _FakeSession.instances
    assert sess.sent == [] and s.requests == [] and sess.logged_out is True


@needs_pyghmi
def test_user_privilege_one_session_closed_and_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeSession.instances.clear()
    _FakeSession.initting_sessions[("h", "u", "pw-123", 623, None)] = object()
    monkeypatch.setattr(native, "_session_classes", lambda: {17: _FakeSession, 3: _FakeSession})
    sent: list[tuple[int, int]] = []
    text = native.read_blocking("mc", "h", 623, "u", "pw-123", 17, attempts=2,
                                deadline=time.monotonic() + 5, limit=4096, sent=sent)  # fmt: skip
    row = parse.mc(text)[0]
    assert row["firmware"] == "2.10" and row["ipmi_version"] == "2.0"
    assert row["manufacturer_id"] == "674" and row["manufacturer"] == "Dell Inc."
    assert row["product_id"] == "513 (0x0201)"
    [sess] = _FakeSession.instances
    assert sess.kw["privlevel"] == 2 and sess.kw["keepalive"] is False  # USER, no keepalive
    assert sess.kw["port"] == 623 and sess.kw["userid"] == "u"
    assert sess.logged_out is True and sent == [(0x06, 0x01)]
    assert _FakeSession.initting_sessions == {}  # pyghmi's table no longer holds the password


@needs_pyghmi
def test_suites_8_and_12_need_ipmitool_and_17_falls_back_never(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for suite in (8, 12):
        with pytest.raises(native.NativeFailed) as e:
            native.read_blocking("mc", "h", 623, "u", "p", suite, attempts=1,
                                 deadline=time.monotonic() + 5, limit=4096)  # fmt: skip
        assert e.value.status == "error" and "needs ipmitool" in str(e.value)

    class _Sha1(_FakeSession):
        def __init__(self, **kw: Any) -> None:
            super().__init__(**kw)
            import hashlib

            self.currhashlib = hashlib.sha1  # the BMC offered only suite 3

    monkeypatch.setattr(native, "_session_classes", lambda: {17: _Sha1, 3: _Sha1})
    with pytest.raises(native.NativeFailed) as e:
        native.read_blocking("mc", "h", 623, "u", "p", 17, attempts=1,
                             deadline=time.monotonic() + 5, limit=4096)  # fmt: skip
    assert "cipher suite" in str(e.value)


@needs_pyghmi
def test_suite_3_offers_sha1_only() -> None:
    import hashlib

    classes = native._session_classes()  # noqa: SLF001
    for suite, first_hash in ((3, 1), (17, 256)):  # pyghmi: 1 = SHA-1, 256 = SHA-256
        sess = object.__new__(classes[suite])
        sess.maxtimeout, sess.logontries = 2, 1  # set by __init__ before it logs in
        sess._initsession()  # noqa: SLF001 - no packet is sent
        assert sess.attemptedhash == first_hash
    for lib, suite in ((hashlib.sha1, 3), (hashlib.sha256, 17), (None, None)):
        assert native._negotiated_suite(type("S", (), {"currhashlib": lib})()) == suite  # noqa: SLF001


@needs_pyghmi
@pytest.mark.parametrize(
    "pyghmi_text",
    [
        "Incorrect password provided",
        "Unauthorized name",
        "Invalid integrity algorithm",
        "timeout",
        "Session no longer connected",
        "something new: s3cret-pw",
    ],
)
def test_login_errors_are_fixed_texts_without_the_password(
    monkeypatch: pytest.MonkeyPatch, pyghmi_text: str
) -> None:
    from pyghmi import exceptions as pyghmi_exc

    class _Refusing:
        initting_sessions: dict[Any, Any] = {}

        def __init__(self, **_kw: Any) -> None:
            raise pyghmi_exc.IpmiException(pyghmi_text + " s3cret-pw")

    monkeypatch.setattr(native, "_session_classes", lambda: {17: _Refusing, 3: _Refusing})
    with pytest.raises(native.NativeFailed) as e:
        native.read_blocking("mc", "h", 623, "u", "s3cret-pw", 17, attempts=1,
                             deadline=time.monotonic() + 5, limit=4096)  # fmt: skip
    assert "s3cret-pw" not in str(e.value) and "s3cret-pw" not in repr(e.value.args)
    assert e.value.__cause__ is None and e.value.__suppress_context__
    want = {
        "Incorrect password provided": "denied",
        "Unauthorized name": "denied",
        "Invalid integrity algorithm": "error",
        "timeout": "timeout",
        "Session no longer connected": "timeout",
        "something new: s3cret-pw": "error",
    }
    assert e.value.status == want[pyghmi_text]
    assert e.value.login_refused is (want[pyghmi_text] == "denied")


@needs_pyghmi
def test_an_unexpected_error_is_named_by_type_only(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Broken(_FakeSession):
        def raw_command(self, *a: Any, **k: Any) -> Any:
            raise ValueError("pw-in-text s3cret-pw")

    monkeypatch.setattr(native, "_session_classes", lambda: {17: _Broken, 3: _Broken})
    _FakeSession.instances.clear()
    with pytest.raises(native.NativeFailed) as e:
        native.read_blocking("mc", "h", 623, "u", "s3cret-pw", 17, attempts=1,
                             deadline=time.monotonic() + 5, limit=4096)  # fmt: skip
    assert str(e.value) == "the BMC's answer could not be read (ValueError)"
    assert _FakeSession.instances[-1].logged_out is True  # closed after the failure too


@needs_pyghmi
# ------------------------------------------------------------------ the answer text (pure)
def test_sdr_lines_parse_like_ipmitool() -> None:
    s = native.FullSensor(CPU_TEMP)
    assert (s.name, s.number, s.entity, s.unit, s.threshold) == ("CPU Temp", 1, "3.1",
                                                                 "degrees C", True)  # fmt: skip
    ok = native.render_sensor(s, bytes([45, 0xC0, 0x00]))
    assert ok == "CPU Temp         | 01h | ok  |  3.1 | 45 degrees C"
    crit = parse.sdr(native.render_sensor(s, bytes([101, 0xC0, 0x18])))[0]  # unc + ucr
    assert crit["status"] == "ucr" and crit["reading"] == 101 and crit["kind"] == "temperature"
    assert parse.sdr(native.render_sensor(s, bytes([1, 0xC0, 0x05])))[0]["status"] == "lnr"
    gone = parse.sdr(native.render_sensor(s, bytes([0, 0xE0, 0])))[0]  # reading unavailable
    assert gone["status"] == "ns" and gone["reading"] is None and gone["text"] == "No Reading"
    off = parse.sdr(native.render_sensor(s, bytes([0, 0x00, 0])))[0]  # scanning disabled
    assert off["status"] == "ns" and off["text"] == "Disabled"
    # a discrete sensor (PSU, sensor-specific 6Fh): its asserted states as text
    psu = bytearray(CPU_TEMP)
    psu[12], psu[13], psu[20] = 0x08, 0x6F, 0xC0
    row = parse.sdr(native.render_sensor(native.FullSensor(bytes(psu)), bytes([0, 0xC0, 0x01])))[0]
    assert row["kind"] == "discrete" and row["status"] == "ok" and row["text"]
    # formula: M=2, B=-5 x 10^1, R=-1 -> (2x - 50) / 10
    volt = bytearray(CPU_TEMP)
    volt[21], volt[24], volt[26], volt[27], volt[29] = 4, 2, 0xFB, 0xC0, 0xF1
    row = parse.sdr(native.render_sensor(native.FullSensor(bytes(volt)), bytes([85, 0xC0, 0])))[0]
    assert row["reading"] == 12 and row["unit"] == "Volts" and row["kind"] == "voltage"
    row = parse.sdr(native.render_sensor(native.FullSensor(bytes(volt)), bytes([86, 0xC0, 0])))[0]
    assert row["reading"] == 12.2


def test_units_as_ipmitool_names_them() -> None:
    assert native.unit_string(0x00, 18, 0) == "RPM"
    assert native.unit_string(0x01, 0, 0) == "percent"
    assert native.unit_string(0x01, 6, 0) == "% Watts"
    assert native.unit_string(0x02, 6, 24) == "Watts/hour"
    assert native.unit_string(0x00, 250, 0) == "unspecified"


def test_chassis_and_mc_text() -> None:
    row = parse.chassis(native.render_chassis(bytes([0x01 | 0x08 | 0x40, 0x01, 0x08])))[0]
    assert row == {"power_on": True, "overload": False, "interlock": False, "power_fault": True,
                   "control_fault": False, "drive_fault": False, "fan_fault": True,
                   "intrusion": False, "restore_policy": "always-on"}  # fmt: skip
    mc = parse.mc(native.render_mc(bytes([0, 0x03, 0x09, 0x08, 0x51, 0, 0x91, 0x12, 0, 2, 0x0F])))
    assert mc[0]["firmware"] == "9.08" and mc[0]["ipmi_version"] == "1.5"
    assert mc[0]["manufacturer_id"] == "4753" and mc[0]["product_id"] == "3842 (0x0f02)"


def test_manufacturer_names_without_the_registry_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows has no IANA registry file: the built-in names, else ipmitool's 'Unknown'."""
    monkeypatch.setattr(native, "_iana_file", dict)
    assert native.manufacturer_name(674) == "Dell Inc."
    assert native.manufacturer_name(10876) == "Super Micro Computer Inc."
    assert native.manufacturer_name(0xABCDE) == "Unknown (0xABCDE)"


@needs_pyghmi
def test_fru_text() -> None:
    def field(t: str) -> bytes:
        return bytes([0xC0 | len(t)]) + t.encode()

    board = bytes([1, 0, 0, 0, 0, 0]) + field("Acme") + field("Board X") + field("BSN1")
    board += field("BPN-7") + field("") + b"\xc1"
    board += b"\0" * (-(len(board) + 1) % 8)
    board = board[:1] + bytes([(len(board) + 1) // 8]) + board[2:]
    board += bytes([(-sum(board)) & 0xFF])
    prod = bytes([1, 0, 0]) + field("Acme Corp") + field("Server 9") + field("PN-9")
    prod += field("A1") + field("SN-42") + field("") + field("") + b"\xc1"
    prod += b"\0" * (-(len(prod) + 1) % 8)
    prod = prod[:1] + bytes([(len(prod) + 1) // 8]) + prod[2:]
    prod += bytes([(-sum(prod)) & 0xFF])
    head = bytes([1, 0, 0, 1, 1 + len(board) // 8, 0, 0])
    image = head + bytes([(-sum(head)) & 0xFF]) + board + prod
    row = parse.fru(native.render_fru(image))[0]
    assert row == {"key": "fru0", "manufacturer": "Acme Corp", "product": "Server 9",
                   "serial": "SN-42", "part": "PN-9"}  # fmt: skip


# ------------------------------------------------------------------ timeout and the cap
async def test_the_budget_ends_a_read_and_the_slot_waits_for_the_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()

    def stuck(*_a: Any, **_k: Any) -> str:
        release.wait(10)
        return "late"

    monkeypatch.setattr(native, "read_blocking", stuck)
    monkeypatch.setattr(native, "BUDGET_MARGIN_S", 0.0)
    sem = asyncio.Semaphore(1)
    t0 = time.monotonic()
    with pytest.raises(native.NativeFailed) as e:
        await native.run("mc", "10.9.9.1", {"username": "u", "password": "p"}, timeout_s=0.3,
                         retries=0, max_threads=1, semaphore=sem, limit=4096)  # fmt: skip
    assert e.value.status == "timeout" and "0.3 s" in str(e.value)
    assert time.monotonic() - t0 < 2
    assert sem.locked()  # the thread still runs: its slot is not free yet
    release.set()
    for _ in range(100):
        if not sem.locked():
            break
        await asyncio.sleep(0.02)
    assert not sem.locked()


async def test_the_thread_cap_and_one_read_per_bmc(monkeypatch: pytest.MonkeyPatch) -> None:
    lock = threading.Lock()
    now = {"all": 0, "max": 0, "per": {}}  # type: dict[str, Any]

    def fake(command: str, host: str, *_a: Any, **_k: Any) -> str:
        with lock:
            now["all"] += 1
            now["max"] = max(now["max"], now["all"])
            now["per"][host] = now["per"].get(host, 0) + 1
            assert now["per"][host] == 1  # never two reads of one BMC at once
        time.sleep(0.05)
        with lock:
            now["all"] -= 1
            now["per"][host] -= 1
        return "System Power : on\n"

    monkeypatch.setattr(native, "read_blocking", fake)
    sem = asyncio.Semaphore(2)
    hosts = [f"10.0.0.{i % 4}" for i in range(12)]
    out = await asyncio.gather(*(
        native.run("chassis", h, {"username": "u", "password": "p"}, timeout_s=5, retries=0,
                   max_threads=2, semaphore=sem, limit=4096)
        for h in hosts
    ))  # fmt: skip
    assert len(out) == 12 and now["max"] <= 2


@needs_pyghmi
async def test_no_answer_is_a_timeout() -> None:
    """A UDP port that never answers: pyghmi gives up, the read is `timeout`."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as quiet:
        quiet.bind(("127.0.0.1", 0))
        port = quiet.getsockname()[1]
        s = IpmiSession()
        s.apply_ctx(ExecCtx(ipmi_timeout_s=1, ipmi_retries=0, ipmi_backend="pyghmi"))
        await s.open(DeviceRef(1, "bmc", "127.0.0.1", "bmc"),
                     {"username": "monitor", "password": "pw-quiet-1", "port": port})  # fmt: skip
        t0 = time.monotonic()
        r = await ipmi_read.execute(s, _q("mc"), s.ctx)
        took = time.monotonic() - t0
        await s.close()
    assert r.status == "timeout", r.message
    assert took <= 1 * 1 + native.BUDGET_MARGIN_S + 1
    assert "pw-quiet-1" not in (r.message or "")


# ------------------------------------------------------------------ against ipmi_sim
@needs_pyghmi
async def test_both_clients_give_the_same_rows(ipmi_sim: dict[str, Any]) -> None:  # noqa: F811
    """The same commands through ipmitool and the built-in client: equal parsed rows."""
    rows: dict[str, dict[str, Any]] = {}
    for backend in ("ipmitool", "pyghmi"):
        s = IpmiSession()
        s.apply_ctx(ExecCtx(ipmi_timeout_s=2, ipmi_retries=1, ipmi_backend=backend))
        await s.open(DeviceRef(1, "bmc", "127.0.0.1", "bmc"), ipmi_sim)
        try:
            rows[backend] = {c: parse.PARSERS[c](await s.run(c)) for c in ("sdr", "chassis", "mc")}
        finally:
            await s.close()
    assert rows["pyghmi"] == rows["ipmitool"]
    assert [r["name"] for r in rows["pyghmi"]["sdr"]] == ["CPU Temp", "FAN1"]


@needs_pyghmi
async def test_windows_like_server_reads_with_the_built_in_client(
    ipmi_sim: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simulated Windows (os.name 'nt', no ipmitool on the PATH, setting `auto`): the built-in
    client is chosen and reads the simulator. A real Windows run is the S8-D6 job's."""
    monkeypatch.setattr(runner.shutil, "which", lambda _n: None)
    monkeypatch.setattr(os, "name", "nt")
    s = IpmiSession()
    s.apply_ctx(ExecCtx(ipmi_timeout_s=2, ipmi_retries=1))  # infra_ipmi_backend = auto
    await s.open(DeviceRef(1, "bmc", "127.0.0.1", "bmc"), ipmi_sim)
    try:
        r = await ipmi_read.execute(s, _q("sdr"), s.ctx)
    finally:
        await s.close()
        monkeypatch.undo()
    assert s.backend == "pyghmi"
    assert r.status == "ok" and {x["name"] for x in r.rows} == {"CPU Temp", "FAN1"}
    assert set(s.requests) <= native.IPMI_REQUESTS["sdr"]


@needs_pyghmi
async def test_cipher_suite_17_on_a_suite_3_bmc_is_refused(
    ipmi_sim: dict[str, Any],  # noqa: F811
) -> None:
    s = IpmiSession()
    s.apply_ctx(ExecCtx(ipmi_timeout_s=2, ipmi_retries=0, ipmi_backend="pyghmi"))
    await s.open(DeviceRef(1, "bmc", "127.0.0.1", "bmc"), {**ipmi_sim, "cipher_suite": 17})
    try:
        with pytest.raises(IpmiFailed) as e:
            await s.run("mc")
    finally:
        await s.close()
    assert e.value.status == "error" and "cipher suite" in str(e.value)
    assert s.requests == []  # nothing read without the asked-for suite


@needs_pyghmi
async def test_parallel_reads_of_the_simulator(ipmi_sim: dict[str, Any]) -> None:  # noqa: F811
    async def one(cmd: str) -> str:
        s = IpmiSession()
        s.apply_ctx(ExecCtx(ipmi_timeout_s=2, ipmi_retries=1, ipmi_max_processes=2,
                            ipmi_backend="pyghmi"))  # fmt: skip
        await s.open(DeviceRef(1, "bmc", "127.0.0.1", "bmc"), ipmi_sim)
        try:
            return await s.run(cmd)
        finally:
            await s.close()

    out = await asyncio.gather(*(one(c) for c in ("mc", "chassis", "sdr") * 3))
    assert all(out)
    assert parse.mc(out[0])[0]["ipmi_version"] == "2.0"


@pytest.fixture
def ipmi_sim2(tmp_path: Path) -> Any:
    yield from start_sim(tmp_path / "second")


@needs_pyghmi
async def test_two_bmcs_read_at_once_and_quickly(
    ipmi_sim: dict[str, Any],  # noqa: F811
    ipmi_sim2: dict[str, Any],
) -> None:
    """Two BMCs, reads of both in parallel threads (pyghmi shares its I/O thread): every answer
    right, and a read takes milliseconds (no lost wake-up; see `_ReadSession.awaitresponse`)."""

    async def one(sec: dict[str, Any], cmd: str) -> tuple[int, str]:
        s = IpmiSession()
        s.apply_ctx(ExecCtx(ipmi_timeout_s=2, ipmi_retries=1, ipmi_max_processes=4,
                            ipmi_backend="pyghmi"))  # fmt: skip
        await s.open(DeviceRef(1, "bmc", "127.0.0.1", "bmc"), sec)
        try:
            return int(sec["port"]), await s.run(cmd)
        finally:
            await s.close()

    t0 = time.monotonic()
    out = await asyncio.gather(*(one(sec, c) for c in ("sdr", "mc", "chassis") * 4
                                 for sec in (ipmi_sim, ipmi_sim2)))  # fmt: skip
    took = time.monotonic() - t0
    assert {p for p, _ in out} == {ipmi_sim["port"], ipmi_sim2["port"]}
    for _p, text in out:
        assert text.strip()
    sdr = [parse.sdr(t) for _p, t in out if "|" in t]
    assert len(sdr) == 8 and all([r["name"] for r in rows] == ["CPU Temp", "FAN1"] for rows in sdr)
    assert took < 8, took  # 24 reads; before the wake-up fix about 0.7 s per SDR read
