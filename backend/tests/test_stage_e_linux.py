"""[1.11 stage E] Linux over SSH (docs/design-1.11.md §13): the read-only command catalog, the
parsers and the SSH session against a local asyncssh test server (key and password login, host
key pinned on first use, a changed key refused, a write refused before anything is sent)."""

from __future__ import annotations

import secrets
from typing import Any

import asyncssh
import pytest

from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import ssh_read
from netmon.infra.kinds.base import KindFieldError
from netmon.infra.linux import catalog
from netmon.infra.linux.session import LinuxSession, host_key_decision, key_info

PROC_STAT_1 = "cpu  100 0 100 700 50 0 0 50 0 0\ncpu0 100 0 100 700 50 0 0 50 0 0\n"
PROC_STAT_2 = "cpu  160 0 140 760 60 0 0 80 0 0\ncpu0 160 0 140 760 60 0 0 80 0 0\n"
OUTPUTS: dict[str, Any] = {
    "cat /proc/loadavg": "0.52 0.48 0.40 2/311 12345\n",
    "cat /proc/meminfo": (
        "MemTotal:        8000000 kB\nMemFree:         1000000 kB\nMemAvailable:    4000000 kB\n"
        "Buffers:          100000 kB\nCached:          2000000 kB\nSwapTotal:       2000000 kB\n"
        "SwapFree:        1500000 kB\n"
    ),
    "cat /proc/stat": [PROC_STAT_1, PROC_STAT_2],
    "cat /proc/uptime": "12345.67 23456.78\n",
    "cat /etc/os-release": (
        'NAME="Ubuntu"\nID=ubuntu\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04 LTS"\n'
    ),
    "cat /proc/sys/kernel/osrelease": "6.8.0-41-generic\n",
    "df -P -k": (
        "Filesystem     1024-blocks    Used Available Capacity Mounted on\n"
        "/dev/sda1         100000000 60000000  40000000      60% /\n"
        "tmpfs               1000000        0   1000000       0% /run\n"
        "/dev/sdb1          50000000 10000000  40000000      20% /data\n"
    ),
    "cat /proc/net/dev": (
        "Inter-|   Receive                                                |  Transmit\n"
        " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets "
        "errs drop fifo colls carrier compressed\n"
        "    lo: 1000 10 0 0 0 0 0 0 1000 10 0 0 0 0 0 0\n"
        "  eth0: 5000000 4000 1 2 0 0 0 0 3000000 3000 0 0 0 0 0 0\n"
    ),
    "systemctl list-units --state=failed --no-legend --plain --no-pager": (
        "nginx.service loaded failed failed A high performance web server\n"
    ),
}


# ------------------------------------------------------------------ catalog (pure)
def test_every_catalog_command_is_a_plain_read() -> None:
    for cmd in catalog.CATALOG.values():
        assert cmd.argv[0] in catalog.READ_ONLY_PROGRAMS
        assert catalog.command_line(cmd.argv) == " ".join(cmd.argv)


@pytest.mark.parametrize(
    "argv",
    [
        ("reboot",),
        ("shutdown", "-h", "now"),
        ("rm", "-rf", "/"),
        ("systemctl", "restart", "nginx"),
        ("systemctl", "stop", "sshd"),
        ("cat", "/proc/loadavg;", "reboot"),
        ("cat", "/proc/loadavg", "|", "sh"),
        ("cat", "$(reboot)"),
        ("cat", "/etc/shadow"),
        ("df", "-P", "-k", "&&", "reboot"),
        ("sudo", "cat", "/proc/loadavg"),
        ("tee", "/etc/hosts"),
    ],
)
def test_a_write_or_anything_outside_the_catalog_is_refused(argv: tuple[str, ...]) -> None:
    with pytest.raises(catalog.CommandRefused):
        catalog.command_line(argv)


def test_the_kind_takes_a_catalog_id_never_a_command_line() -> None:
    assert ssh_read.validate_fields({"command": "df"}, "q").fields == {"command": "df"}
    for bad in ("reboot", "cat /proc/loadavg", "df; reboot", 7):
        with pytest.raises(KindFieldError):
            ssh_read.validate_fields({"command": bad}, "q")
    with pytest.raises(KindFieldError):
        ssh_read.validate_fields({"command": "df", "argv": ["rm"]}, "q")
    with pytest.raises(KindFieldError):
        ssh_read.validate_fields({"command": "df", "sample_s": 1}, "q")


def test_parsers() -> None:
    p = catalog.CATALOG
    assert p["loadavg"].parse(OUTPUTS["cat /proc/loadavg"])[0]["load1"] == 0.52
    mem = p["meminfo"].parse(OUTPUTS["cat /proc/meminfo"])[0]
    assert mem["mem_total"] == 8_000_000 * 1024
    assert mem["mem_used"] == (8_000_000 - 4_000_000) * 1024
    assert mem["swap_used"] == 500_000 * 1024
    cpu = p["cpu"].parse(PROC_STAT_1 + "\0" + PROC_STAT_2)[0]
    # deltas: user 60, system 40, idle 60, iowait 10, steal 30 → total 200
    assert cpu["cpu_pct"] == pytest.approx(65.0)
    assert cpu["iowait_pct"] == pytest.approx(5.0)
    assert cpu["steal_pct"] == pytest.approx(15.0)
    assert p["uptime"].parse(OUTPUTS["cat /proc/uptime"])[0]["uptime_s"] == pytest.approx(12345.67)
    assert p["os_release"].parse(OUTPUTS["cat /etc/os-release"])[0]["version_id"] == "24.04"
    df = p["df"].parse(OUTPUTS["df -P -k"])
    assert [r["mount"] for r in df] == ["/", "/data"]  # /run (tmpfs) is skipped
    assert df[0]["size_b"] == 100_000_000 * 1024
    nd = {r["name"]: r for r in p["netdev"].parse(OUTPUTS["cat /proc/net/dev"])}
    assert nd["eth0"]["rx_bytes"] == 5_000_000 and nd["eth0"]["rx_errors"] == 1
    units = p["failed_units"].parse(OUTPUTS[catalog.command_line(p["failed_units"].argv)])
    assert [u["unit"] for u in units] == ["nginx.service"]


def test_host_key_decision() -> None:
    k = {"algorithm": "ssh-ed25519", "fingerprint": "SHA256:x", "public_key": "ssh-ed25519 AAA"}
    assert host_key_decision(None, k) == (True, "first_use")
    assert host_key_decision({**k, "state": "pinned"}, k) == (True, "pinned")
    other = {**k, "public_key": "ssh-ed25519 BBB", "state": "pinned"}
    assert host_key_decision(other, k) == (False, "mismatch")
    assert host_key_decision({**k, "state": "changed"}, k) == (False, "changed")


# ------------------------------------------------------------------ asyncssh test server
class _Server(asyncssh.SSHServer):
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg

    def begin_auth(self, username: str) -> bool:
        return True

    def password_auth_supported(self) -> bool:
        return True

    def validate_password(self, username: str, password: str) -> bool:
        return username == "monitor" and password == self.cfg["password"]

    def public_key_auth_supported(self) -> bool:
        return True

    def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
        return username == "monitor" and key.export_public_key() == self.cfg["client_pub"]


async def _start(host_key: asyncssh.SSHKey, cfg: dict[str, Any]) -> Any:
    seen: list[str] = cfg.setdefault("seen", [])
    stat_calls = {"n": 0}

    async def handle(process: asyncssh.SSHServerProcess) -> None:
        cmd = process.command or ""
        seen.append(cmd)
        out = OUTPUTS.get(cmd)
        if isinstance(out, list):
            out = out[min(stat_calls["n"], len(out) - 1)]
            stat_calls["n"] += 1
        if out is None:
            process.stderr.write(f"sh: 1: {cmd.split()[0] if cmd else ''}: not found\n")
            process.exit(127)
            return
        process.stdout.write(out)
        process.exit(0)

    return await asyncssh.create_server(
        lambda: _Server(cfg),
        "127.0.0.1",
        0,
        server_host_keys=[host_key],
        process_factory=handle,
    )


@pytest.fixture
async def sshd() -> Any:
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    client_key = asyncssh.generate_private_key("ssh-ed25519")
    cfg = {
        "password": secrets.token_urlsafe(12),
        "client_pub": client_key.export_public_key(),
        "client_key": client_key.export_private_key().decode(),
    }
    server = await _start(host_key, cfg)
    cfg["port"] = server.sockets[0].getsockname()[1]
    cfg["host_key"] = host_key
    cfg["server"] = server
    yield cfg
    server.close()
    await server.wait_closed()


def _dev() -> DeviceRef:
    return DeviceRef(1, "linux-1", "127.0.0.1", "server")


def _q(command: str, **extra: Any) -> ResolvedQuery:
    return ResolvedQuery(
        binding_id=1, query_id=command, kind="ssh_read", fields={"command": command, **extra}
    )


async def _session(secret: dict[str, Any], pinned: Any) -> LinuxSession:
    s = LinuxSession()
    s.apply_ctx(ExecCtx(ssh_connect_timeout_s=5, ssh_command_timeout_s=5))
    s.bind_facts({"ssh_host_key": pinned})
    await s.open(_dev(), secret)
    return s


async def test_key_login_first_use_pin_and_reads(sshd: dict[str, Any]) -> None:
    secret = {"username": "monitor", "port": sshd["port"], "private_key": sshd["client_key"]}
    s = await _session(secret, None)
    ctx = ExecCtx()
    try:
        await s.prepare_job([], ExecCtx(ssh_connect_timeout_s=5))
        facts = s.take_facts("ok")
        assert facts["ssh_host_key"]["pin"] is True
        assert facts["ssh_host_key"]["public_key"] == key_info(sshd["host_key"])["public_key"]
        r = await ssh_read.execute(s, _q("df"), ctx)
        assert r.status == "ok" and [x["mount"] for x in r.rows] == ["/", "/data"]
        r = await ssh_read.execute(s, _q("cpu", sample_s=0.2), ctx)
        assert r.status == "ok" and r.rows[0]["cpu_pct"] == pytest.approx(65.0)
    finally:
        await s.close()
    assert set(sshd["seen"]) <= {" ".join(c.argv) for c in catalog.CATALOG.values()}


async def test_password_login_and_a_pinned_key(sshd: dict[str, Any]) -> None:
    pin = {**key_info(sshd["host_key"]), "state": "pinned"}
    secret = {"username": "monitor", "port": sshd["port"], "password": sshd["password"]}
    s = await _session(secret, pin)
    try:
        r = await ssh_read.execute(s, _q("loadavg"), ExecCtx())
        assert r.status == "ok" and r.rows[0]["load5"] == 0.48
        assert "ssh_host_key" not in s.take_facts("ok")  # already pinned: nothing to store
    finally:
        await s.close()


async def test_a_changed_host_key_is_refused_before_login(sshd: dict[str, Any]) -> None:
    other = asyncssh.generate_private_key("ssh-ed25519")
    pin = {**key_info(other), "state": "pinned"}
    secret = {"username": "monitor", "port": sshd["port"], "password": sshd["password"]}
    s = await _session(secret, pin)
    with pytest.raises(CollectFailure) as e:
        await s.prepare_job([], ExecCtx(ssh_connect_timeout_s=5))
    assert e.value.error_class == "host_key_changed"
    fact = s.take_facts("failed")["ssh_host_key"]
    assert (
        fact["changed"] is True and fact["public_key"] == key_info(sshd["host_key"])["public_key"]
    )
    assert sshd["seen"] == []  # no command was ever sent
    # a pin in state `changed` stays refused even for the presented key
    s2 = await _session(secret, {**key_info(sshd["host_key"]), "state": "changed"})
    with pytest.raises(CollectFailure):
        await s2.prepare_job([], ExecCtx(ssh_connect_timeout_s=5))


async def test_no_pin_context_never_connects(sshd: dict[str, Any]) -> None:
    s = LinuxSession()
    await s.open(_dev(), {"username": "monitor", "port": sshd["port"], "password": "x"})
    with pytest.raises(CollectFailure) as e:
        await s.prepare_job([], ExecCtx())
    assert e.value.error_class == "host_key_unknown"


async def test_wrong_password_is_auth_failed(sshd: dict[str, Any]) -> None:
    secret = {"username": "monitor", "port": sshd["port"], "password": "wrong-" + sshd["password"]}
    s = await _session(secret, None)
    with pytest.raises(CollectFailure) as e:
        await s.prepare_job([], ExecCtx(ssh_connect_timeout_s=5))
    assert e.value.error_class == "auth_failed" and s.auth_failed
    assert sshd["password"] not in str(e.value)


async def test_a_write_is_refused_by_the_session_before_anything_is_sent(
    sshd: dict[str, Any],
) -> None:
    pin = {**key_info(sshd["host_key"]), "state": "pinned"}
    secret = {"username": "monitor", "port": sshd["port"], "password": sshd["password"]}
    s = await _session(secret, pin)
    try:
        await s.prepare_job([], ExecCtx(ssh_connect_timeout_s=5))
        for argv in (("reboot",), ("systemctl", "restart", "nginx"), ("cat", "x;reboot")):
            with pytest.raises(catalog.CommandRefused):
                await s.run(argv)
    finally:
        await s.close()
    assert sshd["seen"] == []


async def test_a_missing_program_reads_not_present(sshd: dict[str, Any]) -> None:
    pin = {**key_info(sshd["host_key"]), "state": "pinned"}
    secret = {"username": "monitor", "port": sshd["port"], "password": sshd["password"]}
    OUTPUTS.pop("systemctl list-units --state=failed --no-legend --plain --no-pager")
    s = await _session(secret, pin)
    try:
        r = await ssh_read.execute(s, _q("failed_units"), ExecCtx())
        assert r.status == "not_present"
    finally:
        await s.close()
        OUTPUTS["systemctl list-units --state=failed --no-legend --plain --no-pager"] = (
            "nginx.service loaded failed failed A high performance web server\n"
        )


# ------------------------------------------------------------------ database side
from tests.conftest import make_device, requires_db  # noqa: E402


@requires_db
async def test_credential_host_key_pin_and_change(rt: Any, admin: Any) -> None:
    """The device's [3] SSH credential resolves for source `ssh` (handle `sshdev:<id>`, no
    secret in it), opens to the decrypted login, the first-use fact pins the key in
    `ssh_host_keys`, a different key turns the pin `changed` with one system event."""
    from sqlalchemy import text

    from netmon.configbackup import credentials as ssh_credentials
    from netmon.infra import credentials as cr
    from netmon.infra import sshkeys
    from netmon.models import Device

    # the [3] SSH secrets are opened with the key the runtime configured at start (a module
    # global, one runtime per process in production); a runtime built by an earlier test in the
    # same process may have left its own key there, so this test's runtime configures it again
    ssh_credentials.configure(rt.secret_key)
    pw = secrets.token_urlsafe(10)
    d = await make_device(
        admin, name="linux-pin", ssh_credentials={"username": "monitor", "password": pw}
    )
    async with rt.sessionmaker() as s:
        dev = await s.get(Device, d["id"])
        res = await cr.resolve_device(s, dev, cr.SOURCE_KIND["ssh"])
        assert res.handle is not None and res.handle.ref == f"sshdev:{d['id']}"
        assert pw not in repr(res.handle)
        sec = await cr.open_handle(s, res.handle)
        assert sec is not None and sec["username"] == "monitor" and sec["password"] == pw
        assert await cr.runner_facts(s, dev, ["ssh"]) == {"ssh": {"ssh_host_key": None}}
        labels = await cr.credential_labels(s, {res.handle.ref})
        assert labels[res.handle.ref]["en"]
    k1 = key_info(asyncssh.generate_private_key("ssh-ed25519"))
    k2 = key_info(asyncssh.generate_private_key("ssh-ed25519"))
    await sshkeys.apply_fact(rt, d["id"], {**k1, "pin": True})
    async with rt.sessionmaker() as s:
        pinned = await cr.ssh_host_key(s, d["id"])
    assert pinned is not None and pinned["public_key"] == k1["public_key"]
    assert pinned["state"] == "pinned"
    await sshkeys.apply_fact(rt, d["id"], {**k2, "pin": True})  # a pin that exists wins
    await sshkeys.apply_fact(rt, d["id"], {**k2, "changed": True})
    await sshkeys.apply_fact(rt, d["id"], {**k2, "changed": True})  # one event only
    async with rt.sessionmaker() as s:
        row = (
            await s.execute(
                text("SELECT * FROM ssh_host_keys WHERE device_id = :d"), {"d": d["id"]}
            )
        ).one()
        n = (
            await s.execute(
                text(
                    "SELECT count(*) FROM events WHERE device_id = :d "
                    "AND message LIKE 'SSH host key of %'"
                ),
                {"d": d["id"]},
            )
        ).scalar_one()
    assert row.state == "changed" and row.public_key == k1["public_key"]
    assert row.presented_public_key == k2["public_key"] and n == 1
    # the shared host key is read, accepted and reset while only the Linux collector is ON
    # (config backup OFF); with both OFF the endpoints answer 409 as before
    url = f"/api/devices/{d['id']}"
    assert (await admin.get(f"{url}/ssh-host-key")).status_code == 409
    rt.features.values.update({"server_collectors": True, "linux_ssh": True})
    try:
        hk = (await admin.get(f"{url}/ssh-host-key")).json()["host_key"]
        assert hk["state"] == "changed" and hk["presented_fingerprint"] == k2["fingerprint"]
        r = await admin.post(
            f"{url}/config/host-key/accept", json={"fingerprint": hk["presented_fingerprint"]}
        )
        assert r.status_code == 200, r.text
        assert r.json()["state"] == "pinned" and r.json()["fingerprint"] == k2["fingerprint"]
        async with rt.sessionmaker() as s:
            pinned = await cr.ssh_host_key(s, d["id"])
        assert pinned is not None and pinned["public_key"] == k2["public_key"]
        assert (await admin.delete(f"{url}/config/host-key")).status_code == 204
        assert (await admin.get(f"{url}/ssh-host-key")).json() == {"host_key": None}
    finally:
        rt.features.values.update({"server_collectors": False, "linux_ssh": False})
