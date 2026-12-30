"""[1.11 stage E] Linux over SSH against a real OpenSSH ``sshd`` (docs/design-1.11.md §13.6): a
throw-away server on 127.0.0.1 with its own host key and an authorized key, started by the test and
stopped by its PID. Every catalog command runs for real against this machine's /proc, /etc and
``df`` (reads only); the host key is pinned on first use and a server that comes back with another
key is refused before login. Skipped where no ``sshd`` binary (or, as root, no privilege-separation
directory) is available; the asyncssh-server tests (test_stage_e_linux.py) always run."""

from __future__ import annotations

import asyncio
import getpass
import os
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

import asyncssh
import pytest

from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import ssh_read
from netmon.infra.linux import catalog
from netmon.infra.linux.session import LinuxSession, key_info

SSHD = shutil.which("sshd") or ("/usr/sbin/sshd" if os.path.exists("/usr/sbin/sshd") else None)
pytestmark = pytest.mark.skipif(
    SSHD is None or (os.geteuid() == 0 and not os.path.isdir("/run/sshd")),
    reason="no OpenSSH sshd (or no /run/sshd for a root test run)",
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start(tmp: Path, host_key: asyncssh.SSHKey, client_pub: str, port: int) -> subprocess.Popen:
    hk = tmp / f"host_{port}"
    hk.write_bytes(host_key.export_private_key())
    hk.chmod(0o600)
    ak = tmp / "authorized_keys"
    ak.write_text(client_pub)
    ak.chmod(0o600)
    cfg = tmp / f"sshd_{port}.conf"
    cfg.write_text(
        "\n".join(
            [
                f"Port {port}",
                "ListenAddress 127.0.0.1",
                f"HostKey {hk}",
                f"AuthorizedKeysFile {ak}",
                "PasswordAuthentication no",
                "KbdInteractiveAuthentication no",
                "PermitRootLogin prohibit-password",
                "UsePAM no",
                "StrictModes no",
                "PidFile none",
                "AllowTcpForwarding no",
                "X11Forwarding no",
                "PermitTTY no",
                "",
            ]
        )
    )
    proc = subprocess.Popen(
        [SSHD, "-D", "-e", "-f", str(cfg)],  # type: ignore[list-item]
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    for _ in range(100):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return proc
        if proc.poll() is not None:
            raise RuntimeError((proc.stderr.read() if proc.stderr else b"").decode()[:500])
        import time

        time.sleep(0.05)
    proc.kill()
    raise RuntimeError("sshd did not start")


def _stop(proc: subprocess.Popen) -> None:
    proc.terminate()  # by its own PID only
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(5)


@pytest.fixture
def openssh(tmp_path: Path) -> Any:
    host_key = asyncssh.generate_private_key("ssh-ed25519")
    client = asyncssh.generate_private_key("ssh-ed25519")
    port = _free_port()
    proc = _start(tmp_path, host_key, client.export_public_key().decode(), port)
    state = {
        "tmp": tmp_path,
        "port": port,
        "proc": proc,
        "host_key": host_key,
        "client": client,
        "secret": {
            "username": getpass.getuser(),
            "port": port,
            "private_key": client.export_private_key().decode(),
        },
    }
    yield state
    _stop(state["proc"])


def _q(command: str, **extra: Any) -> ResolvedQuery:
    return ResolvedQuery(
        binding_id=1, query_id=command, kind="ssh_read", fields={"command": command, **extra}
    )


async def _session(secret: dict[str, Any], pinned: Any) -> LinuxSession:
    s = LinuxSession()
    s.apply_ctx(ExecCtx(ssh_connect_timeout_s=10, ssh_command_timeout_s=20))
    s.bind_facts({"ssh_host_key": pinned})
    await s.open(DeviceRef(1, "linux-1", "127.0.0.1", "server"), secret)
    return s


async def test_openssh_key_login_pin_and_every_catalog_read(openssh: dict[str, Any]) -> None:
    s = await _session(openssh["secret"], None)
    try:
        await s.prepare_job([], ExecCtx(ssh_connect_timeout_s=10))
        fact = s.take_facts("ok")["ssh_host_key"]
        assert fact["pin"] is True
        assert fact["public_key"] == key_info(openssh["host_key"])["public_key"]
        for cid in catalog.CATALOG:
            extra = {"sample_s": 0.2} if cid == "cpu" else {}
            r = await ssh_read.execute(s, _q(cid, **extra), ExecCtx())
            # systemd may be absent in a container: `not_present`, never an error
            assert r.status in ("ok", "not_present"), (cid, r.status, r.message)
            if cid in ("loadavg", "meminfo", "uptime", "df", "netdev", "cpu"):
                assert r.status == "ok" and r.rows, cid
    finally:
        await s.close()


async def test_openssh_a_changed_host_key_is_refused_before_login(openssh: dict[str, Any]) -> None:
    pin = {**key_info(openssh["host_key"]), "state": "pinned"}
    s = await _session(openssh["secret"], pin)
    try:
        r = await ssh_read.execute(s, _q("loadavg"), ExecCtx())
        assert r.status == "ok"
    finally:
        await s.close()
    # the same server comes back with another host key
    _stop(openssh["proc"])
    other = asyncssh.generate_private_key("ssh-ed25519")
    openssh["proc"] = await asyncio.to_thread(
        _start,
        openssh["tmp"],
        other,
        openssh["client"].export_public_key().decode(),
        openssh["port"],
    )
    s2 = await _session(openssh["secret"], pin)
    with pytest.raises(CollectFailure) as e:
        await s2.prepare_job([], ExecCtx(ssh_connect_timeout_s=10))
    assert e.value.error_class == "host_key_changed"
    fact = s2.take_facts("failed")["ssh_host_key"]
    assert fact["changed"] is True and fact["public_key"] == key_info(other)["public_key"]
    await s2.close()


async def test_openssh_wrong_key_is_auth_failed(openssh: dict[str, Any]) -> None:
    stranger = asyncssh.generate_private_key("ssh-ed25519").export_private_key().decode()
    s = await _session({**openssh["secret"], "private_key": stranger}, None)
    with pytest.raises(CollectFailure) as e:
        await s.prepare_job([], ExecCtx(ssh_connect_timeout_s=10))
    assert s.auth_failed is True or e.value.error_class in ("auth", "denied")
    await s.close()
