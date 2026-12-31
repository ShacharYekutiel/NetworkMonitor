"""[1.11 stage E] IPMI (docs/design-1.11.md §13): only the read commands of the allow-list can
run (chassis power / bootdev / raw / set refused before a process starts), the password stays
out of the command line, the parsers, and real reads against OpenIPMI's ipmi_sim.

[1.11] Every read against the simulator runs through both clients (`backend`): `ipmitool` and
the built-in pyghmi client (`netmon.infra.ipmi.native`, RMCP+ like `ipmitool -I lanplus`);
test_stage_e_ipmi_native.py has the built-in client's own tests."""

from __future__ import annotations

import os
import secrets
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.ipmi import native, parse, runner
from netmon.infra.ipmi.runner import CommandRefused, IpmiSession
from netmon.infra.kinds import ipmi_read
from netmon.infra.kinds.base import KindFieldError
from tests.conftest import requires_db

SIM_DIR = Path(__file__).resolve().parents[2] / "tests" / "sim" / "ipmi"

SDR_TEXT = """CPU Temp         | 01h | ok  |  3.1 | 45 degrees C
FAN1             | 02h | ok  | 29.1 | 5400 RPM
PSU1 Status      | 30h | ok  | 10.1 | Presence detected
Inlet Temp       | 04h | ucr |  7.1 | 48 degrees C
12V              | 05h | ok  |  7.1 | 12.10 Volts
"""


# ------------------------------------------------------------------ allow-list (pure)
@pytest.mark.parametrize(
    "command",
    [
        "chassis power off",
        "power",
        "chassis power cycle",
        "bootdev",
        "raw",
        "sol",
        "user",
        "lan set",
        "sdr; reboot",
        "",
        None,
    ],
)
def test_anything_but_a_read_command_is_refused(command: Any) -> None:
    with pytest.raises(CommandRefused):
        runner.sub_command(command)


async def test_the_session_refuses_a_write_before_starting_a_process() -> None:
    s = IpmiSession()
    s.device = DeviceRef(1, "bmc", "127.0.0.1", "bmc")
    s._secret = {"username": "monitor", "password": "x"}  # noqa: SLF001
    for cmd in ("chassis power off", "bootdev", "raw"):
        with pytest.raises(CommandRefused):
            await s.run(cmd)
    assert s.runs == []


def test_argv_reads_only_and_never_carries_the_password() -> None:
    sec = {"username": "monitor", "password": "s3cret-pw", "port": 623, "cipher_suite": 17}
    argv = runner.argv_for("sdr", "10.0.0.5", sec, ExecCtx(ipmi_timeout_s=4, ipmi_retries=2))
    assert argv[-3:] == ["sdr", "elist", "full"]
    assert "s3cret-pw" not in " ".join(argv)
    assert argv[argv.index("-C") + 1] == "17" and argv[argv.index("-L") + 1] == "USER"
    assert argv[argv.index("-N") + 1] == "4" and argv[argv.index("-R") + 1] == "2"
    assert "-E" in argv and "-P" not in argv
    for bad in ({**sec, "cipher_suite": 0}, {**sec, "cipher_suite": 1}):
        with pytest.raises(CommandRefused):
            runner.argv_for("sdr", "10.0.0.5", bad, ExecCtx())
    with pytest.raises(CommandRefused):
        runner.argv_for("sdr", "-oProxyCommand=x", sec, ExecCtx())
    for sub in runner.READ_COMMANDS.values():
        assert sub[0] in ("sdr", "chassis", "fru", "mc")
        assert not {"power", "bootdev", "raw", "set", "reset", "identify"} & set(sub)


def test_the_kind_takes_a_read_command_name_only() -> None:
    assert ipmi_read.validate_fields({"command": "sdr"}, "q").fields == {"command": "sdr"}
    for bad in ({"command": "chassis power off"}, {"command": "raw"}, {"command": "mc", "x": 1}):
        with pytest.raises(KindFieldError):
            ipmi_read.validate_fields(bad, "q")
    with pytest.raises(KindFieldError):
        ipmi_read.validate_fields({"command": "mc", "sensor_kind": "fan"}, "q")


def test_parsers() -> None:
    rows = {r["name"]: r for r in parse.sdr(SDR_TEXT)}
    assert rows["CPU Temp"]["reading"] == 45 and rows["CPU Temp"]["kind"] == "temperature"
    assert rows["FAN1"]["kind"] == "fan" and rows["12V"]["kind"] == "voltage"
    assert rows["PSU1 Status"]["kind"] == "discrete" and rows["PSU1 Status"]["text"]
    assert rows["Inlet Temp"]["status"] == "ucr"
    ch = parse.chassis("System Power : on\nMain Power Fault : false\nCooling/Fan Fault : true\n")
    assert ch[0]["power_on"] is True and ch[0]["fan_fault"] is True
    assert parse.mc("Firmware Revision : 9.08\nIPMI Version : 2.0\n")[0]["firmware"] == "9.08"


def test_status_texts() -> None:
    assert runner._status_of("Error: Unable to establish IPMI v2 / RMCP+ session")[0] == "error"  # noqa: SLF001
    assert runner._status_of("RAKP 2 HMAC is invalid")[0] == "denied"  # noqa: SLF001
    assert "cipher" in runner._status_of("invalid authentication algorithm")[1]  # noqa: SLF001


# ------------------------------------------------------------------ against ipmi_sim
def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def ipmi_sim(tmp_path: Path) -> Any:
    yield from start_sim(tmp_path)


def start_sim(tmp_path: Path) -> Any:
    """One ipmi_sim BMC on a free UDP port (a generator: yields its credential, then stops it)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    if not shutil.which("ipmi_sim") or not shutil.which("ipmitool"):
        pytest.skip("ipmi_sim (openipmi) or ipmitool not installed")
    password = secrets.token_hex(6)
    port = _free_udp_port()
    (tmp_path / "lan.conf").write_text(
        'name "netmonsim"\nset_working_mc 0x20\n  startlan 1\n'
        f"    addr 127.0.0.1 {port}\n    priv_limit admin\n"
        "    allowed_auths_callback none md2 md5 straight\n"
        "    allowed_auths_user none md2 md5 straight\n"
        "    allowed_auths_operator none md2 md5 straight\n"
        "    allowed_auths_admin none md2 md5 straight\n"
        "    guid a123456789abcdefa123456789abcdef\n  endlan\n"
        f'user 2 true  "monitor" "{password}" user 10 none md2 md5 straight\n'
    )
    proc = subprocess.Popen(  # noqa: S603
        [  # noqa: S607
            "ipmi_sim", "-c", str(tmp_path / "lan.conf"), "-f", str(SIM_DIR / "sim.emu"),
            "-n", "-s", str(tmp_path / "state"),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )  # fmt: skip
    sec = {"username": "monitor", "password": password, "port": port, "cipher_suite": 3}
    deadline = time.monotonic() + 15
    env = {**os.environ, "IPMI_PASSWORD": password}
    while time.monotonic() < deadline:
        r = subprocess.run(  # noqa: S603
            runner.argv_for("mc", "127.0.0.1", sec, ExecCtx(ipmi_timeout_s=1, ipmi_retries=0)),
            env=env,
            capture_output=True,
            check=False,
        )
        if r.returncode == 0:
            break
        time.sleep(0.3)
    else:
        proc.kill()
        pytest.skip("ipmi_sim did not answer")
    yield sec
    os.killpg(proc.pid, signal.SIGTERM)
    proc.wait(timeout=10)


def _q(command: str, **extra: Any) -> ResolvedQuery:
    return ResolvedQuery(1, command, "ipmi_read", {"command": command, **extra})


@pytest.fixture(params=["ipmitool", "pyghmi"])
def backend(request: pytest.FixtureRequest) -> str:
    """[1.11] the IPMI client (setting infra_ipmi_backend) a simulator test runs with."""
    if request.param == "pyghmi" and not native.available():
        pytest.skip("pyghmi not installed")
    return str(request.param)


async def _open(sec: dict[str, Any], backend: str = "ipmitool", **ctx: Any) -> IpmiSession:
    s = IpmiSession()
    s.apply_ctx(ExecCtx(**{"ipmi_timeout_s": 2, "ipmi_retries": 1, **ctx, "ipmi_backend": backend}))
    await s.open(DeviceRef(1, "bmc", "127.0.0.1", "bmc"), sec)
    assert s.backend == backend
    return s


async def test_reads_against_the_simulator(ipmi_sim: dict[str, Any], backend: str) -> None:
    s = await _open(ipmi_sim, backend)
    try:
        sdr = await ipmi_read.execute(s, _q("sdr"), s.ctx)
        chassis = await ipmi_read.execute(s, _q("chassis"), s.ctx)
        mc = await ipmi_read.execute(s, _q("mc"), s.ctx)
        temps = await ipmi_read.execute(s, _q("sdr", sensor_kind="temperature"), s.ctx)
    finally:
        await s.close()
    assert sdr.status == "ok", sdr.message
    by = {r["name"]: r for r in sdr.rows}
    assert by["CPU Temp"]["reading"] == 45 and by["CPU Temp"]["unit"] == "degrees C"
    assert by["FAN1"]["kind"] == "fan"
    assert [r["name"] for r in temps.rows] == ["CPU Temp"]
    assert chassis.status == "ok" and chassis.rows[0]["power_fault"] is False
    assert mc.status == "ok" and mc.rows[0]["ipmi_version"] == "2.0"
    assert s.runs == [("sdr", "elist", "full"), ("chassis", "status"), ("mc", "info"),
                      ("sdr", "elist", "full")]  # fmt: skip


async def test_a_wrong_password_fails_without_leaking_it(
    ipmi_sim: dict[str, Any], backend: str, caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:  # fmt: skip
    caplog.set_level("DEBUG")
    s = await _open({**ipmi_sim, "password": "wrong-pw-xyz"}, backend, ipmi_retries=0)
    try:
        r = await ipmi_read.execute(s, _q("mc"), s.ctx)
    finally:
        await s.close()
    if backend == "ipmitool":  # ipmitool cannot tell a wrong password from no answer
        assert r.status == "error" and "RMCP+" in (r.message or "")
    else:  # pyghmi checks the BMC's RAKP 2 HMAC: an explicit refusal (the back-off counts it)
        assert r.status == "denied" and r.message == "the BMC refused the login"
        assert s.auth_failed is True
    out, err = capfd.readouterr()
    for text in (r.message or "", caplog.text, out, err, repr(s.__dict__)):
        assert "wrong-pw-xyz" not in text


async def test_no_client_at_all_is_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """[1.11] "not installed" only when neither ipmitool nor the built-in client is there."""
    monkeypatch.setattr(runner.shutil, "which", lambda _n: None)
    monkeypatch.setattr(native, "available", lambda: False)
    assert ipmi_read.installed() is False
    with pytest.raises(CollectFailure) as e:
        await IpmiSession().open(DeviceRef(1, "b", "h", "bmc"), {"username": "u", "password": "p"})
    assert e.value.error_class == "not_installed"
    assert "ipmitool or pyghmi" in str(e.value)


async def test_no_ipmitool_uses_the_built_in_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner.shutil, "which", lambda _n: None)
    monkeypatch.setattr(native, "available", lambda: True)
    assert ipmi_read.installed() is True
    s = IpmiSession()
    await s.open(DeviceRef(1, "b", "h", "bmc"), {"username": "u", "password": "p"})
    assert s.backend == "pyghmi"


async def test_fru_read_against_the_simulator(ipmi_sim: dict[str, Any], backend: str) -> None:
    """`fru print 0` is a read of the allow-list; the simulator holds no FRU data, so the answer
    is either one identity row or `not_present` — never a write, never an error class of auth."""
    s = await _open(ipmi_sim, backend)
    try:
        fru = await ipmi_read.execute(s, _q("fru"), s.ctx)
    finally:
        await s.close()
    assert s.runs == [("fru", "print", "0")]
    assert fru.status in ("ok", "not_present", "error"), fru.message
    if fru.status == "ok":
        assert fru.rows[0]["key"] == "fru0"
    if backend == "pyghmi":  # the same words as ipmitool's " Device not present (...)"
        assert fru.status == "error"
        assert fru.message == "Device not present (Invalid data field in request)"


@requires_db
async def test_connection_test_api_against_the_simulator(
    rt: Any, admin: Any, ipmi_sim: dict[str, Any], backend: str
) -> None:
    """`POST /api/connection-profiles/test` kind `ipmi`: one `mc info`, the BMC's identity, the
    password never in the answer; a wrong one is `502 ipmi_error` without it either. [1.11] With
    each client (`infra_ipmi_backend`)."""
    rt.features.values.update({"server_collectors": True, "ipmi": True})
    r = await admin.put("/api/settings", json={"infra_ipmi_backend": backend})
    assert r.status_code == 200 and r.json()["infra_ipmi_backend"] == backend, r.text
    try:
        body = {
            "kind": "ipmi",
            "host": "127.0.0.1",
            "credentials": {k: ipmi_sim[k] for k in ("username", "password", "port")}
            | {"cipher_suite": 3},
        }
        r = await admin.post("/api/connection-profiles/test", json=body)
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["ok"] is True and out["kind"] == "ipmi" and out["port"] == ipmi_sim["port"]
        assert out["bmc"]["ipmi_version"] == "2.0" and "key" not in out["bmc"]
        assert ipmi_sim["password"] not in r.text
        bad = {**body, "credentials": {**body["credentials"], "password": "wrong-pw-xyz"}}
        r = await admin.post("/api/connection-profiles/test", json=bad)
        assert r.status_code == 502 and r.json()["error"]["code"] == "ipmi_error"
        assert "wrong-pw-xyz" not in r.text
        # OFF: the kind is refused like every gated kind
        rt.features.values["ipmi"] = False
        r = await admin.post("/api/connection-profiles/test", json=body)
        assert r.status_code == 409
    finally:
        rt.features.values.update({"server_collectors": False, "ipmi": False})
        await admin.put("/api/settings", json={"infra_ipmi_backend": "auto"})


def test_child_env_carries_only_what_ipmitool_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    from netmon.infra.ipmi.runner import child_env

    monkeypatch.setenv("SYSTEMROOT", r"C:\\Windows")
    monkeypatch.setenv("WINDIR", r"C:\\Windows")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:secret@db/netmon")
    posix = child_env("pw", windows=False)
    assert set(posix) == {"PATH", "LANG", "IPMI_PASSWORD"}
    win = child_env("pw", windows=True)
    assert set(win) == {"PATH", "LANG", "IPMI_PASSWORD", "SYSTEMROOT", "WINDIR"}
    assert "DATABASE_URL" not in win and win["IPMI_PASSWORD"] == "pw"
