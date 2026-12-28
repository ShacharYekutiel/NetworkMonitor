"""[infra-S8] S8-D1: spikes for the custom-script runner (docs/dev/infra-s8-plan.md row S8-D1,
NL-S; the results go into architecture § IT.13). Standard library only.

Each spike is one or more tests named ``test_spike<N>_…``. A test that cannot run on this
platform, without root, or without a tool (go, java, cgroup v2, …) is skipped with the reason,
so `pytest -rs` lists exactly what was and was not verified on the machine it ran on.

  1  hash-then-run without a window: hash the opened fd, exec /proc/self/fd/N (or a sealed memfd)
     instead of re-opening the path
  2  SO_PEERCRED between two processes / identities sharing a Unix socket
  3  RLIMIT_AS vs RLIMIT_DATA at 512 MiB with Python, Go and Java children
  4  per-run process count: RLIMIT_NPROC (per real UID) vs a cgroup `pids` limit
  5  Windows: a service as a virtual account (NT SERVICE\\<name>) through sc.exe / NSSM (opt-in)
  6  Windows: Job Object limits through ctypes
  7  timeout kill: a grandchild that ignores SIGTERM and setsid()s away; killpg vs cgroup.kill vs
     a per-run PR_SET_CHILD_SUBREAPER supervisor with a kill sweep

These are spikes, not product tests: they pin down kernel / runtime behaviour the runner design
(S8-02, S8-03, S8-D2…D4) relies on, so a CI image or kernel that behaves differently fails here
first.
"""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import locale
import os
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import textwrap
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

LINUX = sys.platform.startswith("linux")
WINDOWS = sys.platform == "win32"
IS_ROOT = LINUX and os.geteuid() == 0
MIB = 1 << 20

needs_linux = pytest.mark.skipif(not LINUX, reason="POSIX runner spike: Linux only")
needs_root = pytest.mark.skipif(
    not IS_ROOT,
    reason="needs root (setuid to a second UID / cgroup writes); tested on the dev box only, "
    "CI runs pytest as an unprivileged user",
)
needs_windows = pytest.mark.skipif(
    not WINDOWS, reason="Windows runner spike: runs in the S8-D6 job (windows-latest)"
)


def windows_test(f: Callable[..., None]) -> Callable[..., None]:
    """Marked `windows` (the S8-D6 job selects -m windows) and skipped off Windows."""
    return pytest.mark.windows(needs_windows(f))


# --------------------------------------------------------------------------------------------
# helpers (POSIX)


# A pid read from a test's output names that process only while it lives: once it is gone the
# number is reused (pid_max 32768, parallel runs), and a blind SIGKILL as root hits whatever got
# it. Processes a test may kill by pid are therefore tracked by identity: the pid, its start time
# (/proc/<pid>/stat field 22) and a random token the test put in the process's environment
# (inherited by every descendant). Kills go through a pidfd opened BEFORE the identity check, so
# the process checked is the process signalled.
SPIKE_TOKEN_ENV = "NETMON_SPIKE_TOKEN"


@dataclass(frozen=True)
class Tracked:
    pid: int
    start: int  # clock ticks since boot (stat field 22)
    token: str


def _stat_fields(pid: int) -> list[str] | None:
    """Fields after the command name: [0] state, [1] ppid, ..., [19] starttime."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None


def _has_token(pid: int, token: str) -> bool:
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            env = f.read().split(b"\0")
    except OSError:  # gone, or not ours to read: never ours to kill
        return False
    return f"{SPIKE_TOKEN_ENV}={token}".encode() in env


def _is_ours(t: Tracked) -> bool:
    st = _stat_fields(t.pid)
    return st is not None and int(st[19]) == t.start and _has_token(t.pid, t.token)


def _track(pid: int, token: str, seconds: float = 2.0) -> Tracked:
    """Identify a process the test started (it carries the test's token) right after its pid
    was read; fails if that pid is not, or no longer, the test's process. Bounded wait: right
    after Popen returns, /proc/<pid>/environ can still read empty (seen in ~1/3 of 300 tries on
    Linux 6.18 / Python 3.14) until the new image's environment is in place."""
    end = time.monotonic() + seconds
    while True:
        st = _stat_fields(pid)
        if st is not None and _has_token(pid, token):
            return Tracked(pid, int(st[19]), token)
        assert time.monotonic() < end, f"pid {pid} is not this test's process"
        time.sleep(0.01)


def _spike_env(token: str) -> dict[str, str]:
    return {**os.environ, SPIKE_TOKEN_ENV: token}


def _alive(t: Tracked) -> bool:
    """True while the tracked process exists (same start time, same token) and is no zombie
    (a zombie's environ is empty, so it fails the token check as well)."""
    st = _stat_fields(t.pid)
    return st is not None and st[0] != "Z" and _is_ours(t)


def _gone_within(t: Tracked, seconds: float = 3.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not _alive(t):
            return True
        time.sleep(0.02)
    return False


def _kill_if(pid: int, belongs: Callable[[], bool]) -> bool:
    """SIGKILL `pid` only if `belongs()` holds for the process a pidfd pins; True if signalled."""
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return False
    try:
        if not belongs():
            return False
        signal.pidfd_send_signal(fd, signal.SIGKILL)
        return True
    except ProcessLookupError:  # exited after the check: the pidfd does not follow a reused pid
        return False
    finally:
        os.close(fd)


def _force_kill(t: Tracked) -> bool:
    return _kill_if(t.pid, lambda: _is_ours(t))


def _unused_uid() -> int:
    """A throwaway UID no process runs as (no /etc/passwd entry is created: setuid takes any
    number). Random in a wide range, as conftest_scriptrunner.unused_uid (8ca640d): a fixed start
    let two runs in parallel pick the same UID and share its RLIMIT_NPROC budget."""
    used = set()
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                used.add(os.stat(f"/proc/{p}").st_uid)
            except OSError:
                pass
    while True:
        uid = 100_000 + secrets.randbelow(1_000_000_000)
        if uid not in used:
            return uid


def _as_uid(uid: int, nproc: int | None = None) -> Callable[[], None]:
    def pre() -> None:
        os.setgroups([])
        os.setgid(uid)
        os.setuid(uid)
        if nproc is not None:
            resource.setrlimit(resource.RLIMIT_NPROC, (nproc, nproc))

    return pre


def _python_for(uid: int) -> str:
    """An interpreter that `uid` can execute (the test venv may live under /root)."""
    for exe in (sys.executable, "/usr/bin/python3", "/usr/local/bin/python3"):
        try:
            r = subprocess.run(
                [exe, "-I", "-c", "pass"], preexec_fn=_as_uid(uid), cwd="/", check=False
            )
        except OSError:
            continue
        if r.returncode == 0:
            return exe
    pytest.skip(f"no Python interpreter executable by UID {uid}")


if LINUX:
    import fcntl
    import resource

    # Python's fcntl module may lack the sealing constants (3.14.6 on the dev box does):
    # values from <linux/fcntl.h>.
    F_ADD_SEALS = getattr(fcntl, "F_ADD_SEALS", 1033)
    F_GET_SEALS = getattr(fcntl, "F_GET_SEALS", 1034)
    F_SEAL_SEAL, F_SEAL_SHRINK, F_SEAL_GROW, F_SEAL_WRITE = 1, 2, 4, 8


@needs_linux
def test_cleanup_kill_spares_a_process_that_reused_a_tracked_pid() -> None:
    """The cleanup kill only signals the test's own process: a foreign process holding the pid
    (no token: reused by another run) or a process with the token but another start time (an
    earlier process of the same test, pid reused) survives; the tracked process itself dies."""
    sleeper = [sys.executable, "-I", "-c", "import time; time.sleep(60)"]
    token = secrets.token_hex(8)
    foreign = subprocess.Popen(sleeper)  # what a reused pid points at: someone else's process
    same_token = subprocess.Popen(sleeper, env=_spike_env(token))
    ours = subprocess.Popen(sleeper, env=_spike_env(token))
    try:
        st = _stat_fields(foreign.pid)
        assert st is not None
        stale = Tracked(foreign.pid, int(st[19]), token)  # same pid and start, but not ours
        assert _force_kill(stale) is False
        real = _track(same_token.pid, token)  # the token is visible: only the start differs
        earlier = Tracked(real.pid, real.start - 1, token)  # token right, start wrong
        assert _force_kill(earlier) is False
        with pytest.raises(AssertionError):
            _track(foreign.pid, token, seconds=0.3)
        tracked = _track(ours.pid, token)
        assert _force_kill(tracked) is True
        assert ours.wait(10) == -signal.SIGKILL
        time.sleep(0.2)
        assert foreign.poll() is None and same_token.poll() is None
        assert not _alive(stale) and not _alive(earlier)
    finally:
        for p in (foreign, same_token, ours):
            p.kill()
            p.wait()


@needs_linux
def test_cleanup_kill_of_a_cgroup_member_checks_membership() -> None:
    """The v1 cgroup cleanup only kills a pid whose /proc/<pid>/cgroup still names the
    throwaway cgroup; a foreign process is spared."""
    foreign = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"])
    try:
        cg = Path(f"/sys/fs/cgroup/pids/netmon-spike-{secrets.token_hex(6)}")  # never created
        assert _kill_if(foreign.pid, lambda: _in_cgroup(foreign.pid, cg)) is False
        assert foreign.poll() is None
    finally:
        foreign.kill()
        foreign.wait()


# --------------------------------------------------------------------------------------------
# Spike 1: hash-then-run without a window


def _write_exec(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


def _replace(path: Path, text: str) -> None:
    """What an admin's editor / `install` does: a new inode renamed over the old name."""
    tmp = path.with_suffix(".new")
    _write_exec(tmp, text)
    os.replace(tmp, path)


def _run_fd(fd: int, argv0: str = "probe") -> subprocess.CompletedProcess[str]:
    """exec /proc/self/fd/N with N inherited (not close-on-exec in the child)."""
    return subprocess.run(
        [argv0],
        executable=f"/proc/self/fd/{fd}",
        pass_fds=(fd,),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


@needs_linux
def test_spike1_reopening_the_path_runs_whatever_is_there_now(tmp_path: Path) -> None:
    """The window: hash, then the file is replaced, then exec(path) runs the new content."""
    script = tmp_path / "probe.sh"
    _write_exec(script, "#!/bin/sh\necho approved\n")
    approved = hashlib.sha256(script.read_bytes()).hexdigest()
    _replace(script, "#!/bin/sh\necho SWAPPED\n")
    r = subprocess.run([str(script)], capture_output=True, text=True, timeout=10, check=True)
    assert r.stdout.strip() == "SWAPPED"
    assert hashlib.sha256(script.read_bytes()).hexdigest() != approved


@needs_linux
def test_spike1_exec_of_the_hashed_fd_survives_a_rename(tmp_path: Path) -> None:
    """Hash the opened fd, keep it open across exec: the kernel and the shebang interpreter
    both open /proc/self/fd/N, i.e. the hashed inode, whatever the path names by then."""
    script = tmp_path / "probe.sh"
    _write_exec(script, "#!/bin/sh\necho approved\n")
    fd = os.open(script, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        hashed = hashlib.sha256(os.pread(fd, 1 << 20, 0)).hexdigest()
        _replace(script, "#!/bin/sh\necho SWAPPED\n")
        r = _run_fd(fd)
        assert (r.returncode, r.stdout.strip()) == (0, "approved")
        assert hashlib.sha256(os.pread(fd, 1 << 20, 0)).hexdigest() == hashed
    finally:
        os.close(fd)


@needs_linux
def test_spike1_python_shebang_sees_proc_fd_as_argv0(tmp_path: Path) -> None:
    """A `#!/usr/bin/env python3` plugin runs, with sys.argv[0] = /proc/self/fd/N (scripts
    that locate sibling files from $0 / argv[0] cannot: documented in the setup guide)."""
    script = tmp_path / "probe.py"
    _write_exec(script, "#!/usr/bin/env python3\nimport sys\nprint(sys.argv[0])\n")
    fd = os.open(script, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        r = _run_fd(fd)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == f"/proc/self/fd/{fd}"
    finally:
        os.close(fd)


FEXECVE = textwrap.dedent(
    """
    import os, sys
    fd = os.open(sys.argv[1], os.O_RDONLY | os.O_CLOEXEC)   # close-on-exec, as Python opens
    try:
        os.execve(fd, ["probe"], {"PATH": "/usr/bin:/bin"})  # fexecve(): execveat(AT_EMPTY_PATH)
    except OSError as e:
        print("errno", e.errno)
        sys.exit(9)
    """
)


@needs_linux
def test_spike1_close_on_exec_fd_works_for_elf_but_not_for_a_shebang_script(
    tmp_path: Path,
) -> None:
    """fexecve() of an O_CLOEXEC fd: an ELF binary runs; a shebang script fails with ENOENT,
    because the interpreter is handed /proc/self/fd/N after the fd was closed by exec.
    So the runner must pass the fd into the child without O_CLOEXEC (pass_fds)."""
    elf = shutil.which("true") or "/bin/true"
    r = subprocess.run([sys.executable, "-I", "-c", FEXECVE, elf], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    script = tmp_path / "probe.sh"
    _write_exec(script, "#!/bin/sh\necho hi\n")
    r = subprocess.run(
        [sys.executable, "-I", "-c", FEXECVE, str(script)], capture_output=True, text=True
    )
    assert (r.returncode, r.stdout.strip()) == (9, "errno 2")


@needs_linux
def test_spike1_fd_does_not_protect_against_an_in_place_write(tmp_path: Path) -> None:
    """The residual window of the fd approach: a write into the SAME inode (`>` redirect,
    `sed -i` does not, `cat new > old` does) between hash and exec is what runs."""
    script = tmp_path / "probe.sh"
    _write_exec(script, "#!/bin/sh\necho approved\n")
    fd = os.open(script, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        with open(script, "r+") as f:  # same inode, same length
            f.write("#!/bin/sh\necho INPLACE\n")
        assert _run_fd(fd).stdout.strip() == "INPLACE"
    finally:
        os.close(fd)


def _sealed_memfd_copy(path: Path, cap: int = 1 << 20) -> tuple[int, str]:
    """The no-window variant: copy the file once into a memfd, seal it, hash the memfd.
    What is hashed is exactly what is executed; nothing outside can change it afterwards."""
    src = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        data = os.pread(src, cap + 1, 0)
    finally:
        os.close(src)
    assert len(data) <= cap, "over the size cap"
    m = os.memfd_create("netmon-script", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    os.write(m, data)
    fcntl.fcntl(m, F_ADD_SEALS, F_SEAL_WRITE | F_SEAL_GROW | F_SEAL_SHRINK | F_SEAL_SEAL)
    return m, hashlib.sha256(os.pread(m, cap + 1, 0)).hexdigest()


def _memfd_exec_allowed() -> bool:
    try:
        return Path("/proc/sys/vm/memfd_noexec").read_text().strip() != "2"
    except OSError:
        return True  # kernels before 6.3 have no such switch


@needs_linux
@pytest.mark.skipif(
    LINUX and not _memfd_exec_allowed(), reason="vm.memfd_noexec=2: executable memfds disabled"
)
def test_spike1_sealed_memfd_closes_the_window_entirely(tmp_path: Path) -> None:
    script = tmp_path / "probe.sh"
    _write_exec(script, "#!/bin/sh\necho approved\n")
    approved = hashlib.sha256(script.read_bytes()).hexdigest()
    m, hashed = _sealed_memfd_copy(script)
    try:
        assert hashed == approved
        # the file changes in place AND is replaced: neither reaches the memfd
        with open(script, "r+") as f:
            f.write("#!/bin/sh\necho INPLACE\n")
        _replace(script, "#!/bin/sh\necho SWAPPED\n")
        with pytest.raises(PermissionError):  # F_SEAL_WRITE: EPERM, even for the owner
            os.pwrite(m, b"x", 0)
        seals = fcntl.fcntl(m, F_GET_SEALS)
        assert seals & F_SEAL_WRITE and seals & F_SEAL_SEAL
        r = _run_fd(m)
        assert (r.returncode, r.stdout.strip()) == (0, "approved")
    finally:
        os.close(m)


# --------------------------------------------------------------------------------------------
# Spike 2: SO_PEERCRED

_UCRED = struct.Struct("3i")  # struct ucred {pid_t pid; uid_t uid; gid_t gid;}


@pytest.fixture
def sock_dir() -> Iterator[Path]:
    """Stands in for the shared socket volume: a 0755 directory both identities can traverse
    (pytest's own tmp_path is root-only 0700). Short path: sun_path holds 108 bytes."""
    d = Path(tempfile.mkdtemp(prefix="nm-s8d1-"))
    d.chmod(0o755)
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _peercred(conn: socket.socket) -> tuple[int, int, int]:
    raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size)
    return _UCRED.unpack(raw)


def _server(path: Path) -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(str(path))
    os.chmod(path, 0o666)
    s.listen(4)
    s.settimeout(10)
    return s


CONNECT = textwrap.dedent(
    """
    import os, socket, sys
    if sys.argv[2] == "userns":
        os.unshare(os.CLONE_NEWUSER)        # a "container" with its own (unmapped) user ns
    c = socket.socket(socket.AF_UNIX)
    c.connect(sys.argv[1])
    c.settimeout(10)
    c.recv(1)
    """
)


def _client(python: str, path: Path, mode: str = "plain", **kw: object) -> subprocess.Popen:
    return subprocess.Popen([python, "-I", "-c", CONNECT, str(path), mode], cwd="/", **kw)


def _accept_one(srv: socket.socket) -> tuple[int, int, int]:
    conn, _ = srv.accept()
    with conn:
        cred = _peercred(conn)
        conn.send(b"k")
    return cred


@needs_linux
def test_spike2_peercred_reports_the_connecting_process(sock_dir: Path) -> None:
    with _server(sock_dir / "r.sock") as srv:
        p = _client(sys.executable, sock_dir / "r.sock")
        pid, uid, gid = _accept_one(srv)
        p.wait(10)
    assert (pid, uid, gid) == (p.pid, os.getuid(), os.getgid())


@needs_linux
@needs_root
def test_spike2_peercred_tells_two_uids_apart(sock_dir: Path) -> None:
    """App UID vs runner UID (10001 / 10002 in Docker): the server sees the client's real
    credentials, taken by the kernel at connect(); the client cannot choose them."""
    uid = _unused_uid()
    py = _python_for(uid)
    with _server(sock_dir / "r.sock") as srv:
        p = _client(py, sock_dir / "r.sock", preexec_fn=_as_uid(uid))
        cred = _accept_one(srv)
        p.wait(10)
    assert cred == (p.pid, uid, uid)


def _userns_allowed() -> bool:
    if not LINUX:
        return False
    r = subprocess.run(
        [sys.executable, "-I", "-c", "import os; os.unshare(os.CLONE_NEWUSER)"],
        capture_output=True,
        check=False,
    )
    return r.returncode == 0


@needs_linux
@pytest.mark.skipif(
    LINUX and not _userns_allowed(),
    reason="user namespaces not available to this user (e.g. Ubuntu's AppArmor userns "
    "restriction); the container case is covered by the S8-D5 Docker job",
)
def test_spike2_a_client_in_its_own_user_namespace_cannot_change_what_the_server_sees(
    sock_dir: Path,
) -> None:
    with _server(sock_dir / "r.sock") as srv:
        p = _client(sys.executable, sock_dir / "r.sock", "userns")
        _, uid, _ = _accept_one(srv)
        p.wait(10)
    assert uid == os.getuid()


USERNS_SERVER = textwrap.dedent(
    """
    import os, socket, struct, sys
    os.unshare(os.CLONE_NEWUSER)
    sys.stdout.write("ns\\n"); sys.stdout.flush()
    sys.stdin.readline()                    # the parent has written uid_map / gid_map
    s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); os.chmod(sys.argv[1], 0o666)
    s.listen(4); s.settimeout(10)
    sys.stdout.write("listening\\n"); sys.stdout.flush()
    for _ in range(2):
        c, _ = s.accept()
        pid, uid, gid = struct.unpack("3i", c.getsockopt(socket.SOL_SOCKET, 17, 12))
        sys.stdout.write(f"{uid}\\n"); sys.stdout.flush()
        c.send(b"k"); c.close()
    """
)


@needs_linux
@needs_root
def test_spike2_uids_are_translated_into_the_servers_user_namespace(sock_dir: Path) -> None:
    """A server in a user namespace (Docker userns-remap, rootless engines) sees peer UIDs
    mapped into ITS namespace; an unmapped UID reads as the overflow UID 65534. The app must
    therefore compare against the runner UID as its own namespace sees it, and fail closed on
    65534 (both containers of one compose project share the same mapping)."""
    sock = sock_dir / "ns.sock"
    srv = subprocess.Popen(
        [sys.executable, "-I", "-c", USERNS_SERVER, str(sock)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert srv.stdout is not None and srv.stdin is not None
        assert srv.stdout.readline().strip() == "ns"
        Path(f"/proc/{srv.pid}/uid_map").write_text("0 0 1\n")  # only root is mapped
        Path(f"/proc/{srv.pid}/setgroups").write_text("deny")
        Path(f"/proc/{srv.pid}/gid_map").write_text("0 0 1\n")
        srv.stdin.write("go\n")
        srv.stdin.flush()
        assert srv.stdout.readline().strip() == "listening"
        other = _unused_uid()
        seen = []
        for kw in ({}, {"preexec_fn": _as_uid(other)}):
            py = sys.executable if not kw else _python_for(other)
            c = _client(py, sock, **kw)
            seen.append(int(srv.stdout.readline()))
            c.wait(10)
        assert seen == [0, 65534]
    finally:
        srv.kill()
        srv.wait()


# --------------------------------------------------------------------------------------------
# Spike 3: RLIMIT_AS vs RLIMIT_DATA

GO_PROBE = textwrap.dedent(
    """
    package main

    import (
    \t"fmt"
    \t"os"
    \t"sync"
    )

    func main() {
    \tif len(os.Args) > 1 {
    \t\tb := make([]byte, 1<<30)
    \t\tfor i := range b {
    \t\t\tb[i] = 1
    \t\t}
    \t}
    \tvar wg sync.WaitGroup
    \tfor i := 0; i < 64; i++ {
    \t\twg.Add(1)
    \t\tgo func() { defer wg.Done(); b := make([]byte, 1<<20); b[0] = 1 }()
    \t}
    \twg.Wait()
    \tfmt.Println("OK")
    }
    """
)

JAVA_PROBE = textwrap.dedent(
    """
    public class Probe {
        public static void main(String[] a) {
            byte[] b = new byte[a.length > 0 ? 1 << 30 : 16 << 20];
            b[1] = 1;
            System.out.println("OK");
        }
    }
    """
)


@pytest.fixture(scope="module")
def probes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[str]]:
    """Command lines of a small Python / Go / Java plugin (`hog` variants allocate 1 GiB)."""
    d = tmp_path_factory.mktemp("probes")
    out: dict[str, list[str]] = {
        "python": [
            sys.executable,
            "-I",
            "-c",
            "import ssl, json; bytearray(64 << 20); print('OK')",
        ],
        "python-hog": [sys.executable, "-I", "-c", "bytearray(1 << 30); print('OK')"],
    }
    go = shutil.which("go")
    if go:
        (d / "probe.go").write_text(GO_PROBE)
        env = {**os.environ, "GOCACHE": str(d / "gocache"), "GO111MODULE": "off", "GOFLAGS": ""}
        r = subprocess.run(
            [go, "build", "-o", str(d / "goprobe"), str(d / "probe.go")],
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        if r.returncode == 0:
            out["go"] = [str(d / "goprobe")]
            out["go-hog"] = [str(d / "goprobe"), "hog"]
    javac, java = shutil.which("javac"), shutil.which("java")
    if javac and java:
        (d / "Probe.java").write_text(JAVA_PROBE)
        r = subprocess.run(
            [javac, "-d", str(d), str(d / "Probe.java")], capture_output=True, timeout=120
        )
        if r.returncode == 0:
            base = [java, f"-XX:ErrorFile={d}/hs_err_%p.log", "-cp", str(d), "Probe"]
            out["java"] = base
            out["java-hog"] = [*base, "hog"]
    return out


def _run_limited(cmd: list[str], which: int, mib: int, cwd: Path) -> tuple[bool, str]:
    lim = mib * MIB
    r = subprocess.run(
        cmd,
        preexec_fn=lambda: resource.setrlimit(which, (lim, lim)),
        capture_output=True,
        text=True,
        timeout=120,
        cwd=cwd,
        check=False,
    )
    lines = [ln for ln in (r.stdout + r.stderr).splitlines() if not ln.startswith("Picked up")]
    return r.returncode == 0 and "OK" in r.stdout, (lines[:1] or [""])[0]


def _probe(probes: dict[str, list[str]], name: str) -> list[str]:
    if name not in probes:
        tool = name.split("-")[0]
        pytest.skip(f"{tool} not available here (untested); CI ubuntu images ship go and java")
    return probes[name]


@needs_linux
@pytest.mark.parametrize("name", ["python", "go", "java"])
def test_spike3_rlimit_as_512mib(probes: dict[str, list[str]], name: str, tmp_path: Path) -> None:
    """RLIMIT_AS counts reserved address space, not memory. Python fits; the Go runtime
    reserves its page-summary arrays at start (`failed to reserve page summary memory`, needs
    ~1.7 GiB AS on go1.24/amd64) and the JVM reserves heap (RAM/4) + code cache + class
    space, so both die before main() at 512 MiB. RLIMIT_AS is NOT the memory limit to use."""
    ok, first = _run_limited(_probe(probes, name), resource.RLIMIT_AS, 512, tmp_path)
    if name == "python":
        assert ok, first
    elif name == "java" and os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") < 4 << 30:
        pytest.skip("JVM default heap reservation depends on RAM; < 4 GiB here")
    else:
        assert not ok, f"{name} now starts under RLIMIT_AS=512MiB: revisit S8-D1 (3)"


@needs_linux
@pytest.mark.parametrize("name", ["python", "go", "java"])
def test_spike3_rlimit_data_512mib_starts_and_contains(
    probes: dict[str, list[str]], name: str, tmp_path: Path
) -> None:
    """RLIMIT_DATA (since Linux 4.7: private writable mappings; PROT_NONE reservations do not
    count) lets every runtime start at 512 MiB and still stops a 1 GiB allocation."""
    ok, first = _run_limited(_probe(probes, name), resource.RLIMIT_DATA, 512, tmp_path)
    assert ok, first
    ok, first = _run_limited(_probe(probes, f"{name}-hog"), resource.RLIMIT_DATA, 512, tmp_path)
    assert not ok, f"{name} allocated 1 GiB under RLIMIT_DATA=512MiB"


# --------------------------------------------------------------------------------------------
# Spike 4: per-run process count

BOMB = textwrap.dedent(
    """
    import os, sys, time
    me = os.getuid()

    def tasks():  # RLIMIT_NPROC counts tasks (threads too) of the REAL uid, system-wide
        n = 0
        for p in os.listdir("/proc"):
            if not p.isdigit():
                continue
            try:
                with open(f"/proc/{p}/status") as f:
                    st = f.read()
            except OSError:
                continue
            if int(st.split("\\nUid:")[1].split()[0]) == me:
                n += int(st.split("\\nThreads:")[1].split()[0])
        return n

    base = tasks()
    kids = []
    for _ in range(int(sys.argv[1])):
        try:
            pid = os.fork()
        except OSError:
            break
        if pid == 0:
            time.sleep(30)
            os._exit(0)
        kids.append(pid)
    print(base, len(kids), flush=True)
    for k in kids:
        os.kill(k, 9)
        os.waitpid(k, 0)
    """
)


def _bomb(python: str, cap: int, pre: Callable[[], None]) -> tuple[int, int]:
    r = subprocess.run(
        [python, "-I", "-c", BOMB, str(cap)],
        preexec_fn=pre,
        capture_output=True,
        text=True,
        timeout=60,
        cwd="/",
        check=True,
    )
    base, forked = map(int, r.stdout.split())
    return base, forked


def _set_nproc(n: int) -> Callable[[], None]:
    return lambda: resource.setrlimit(resource.RLIMIT_NPROC, (n, n))


@needs_linux
def test_spike4_rlimit_nproc_is_a_per_uid_budget() -> None:
    """The limit is checked against ALL tasks of the real UID, not the run's own: a run gets
    `limit - (tasks the UID already has)`. Root (CAP_SYS_RESOURCE/ADMIN) ignores it."""
    if IS_ROOT:
        base, forked = _bomb(sys.executable, 50, _set_nproc(5))
        assert forked == 50, "root is not limited by RLIMIT_NPROC"
        uid = _unused_uid()
        py = _python_for(uid)
        base, forked = _bomb(py, 50, _as_uid(uid, nproc=10))
        assert (base, forked) == (1, 9)  # dedicated UID: exactly the limit (incl. itself)
        hold = [
            subprocess.Popen(["sleep", "30"], preexec_fn=_as_uid(uid), cwd="/") for _ in range(6)
        ]
        try:
            base, forked = _bomb(py, 50, _as_uid(uid, nproc=10))
            assert (base, forked) == (7, 3)  # another run's 6 processes use the same budget
        finally:
            for h in hold:
                h.kill()
                h.wait()
    else:
        # unprivileged (CI): our UID already runs the whole job; headroom is what counts
        probe_base, _ = _bomb(sys.executable, 0, lambda: None)
        base, forked = _bomb(sys.executable, 200, _set_nproc(probe_base + 5))
        assert abs(forked - (probe_base + 5 - base)) <= 3, (probe_base, base, forked)
        assert forked < 10


@needs_linux
@needs_root
def test_spike4_threads_count_java_needs_headroom(probes: dict[str, list[str]]) -> None:
    """Threads are tasks: a JVM needs ~20 tasks on 4 CPUs (more on bigger hosts: GC and JIT
    threads scale with CPUs), so a per-run limit of 16 kills Java while Go / Python fit."""
    java = _probe(probes, "java")
    uid = _unused_uid()
    # the probe directory lives under a root-only tmp: hand Java the class via a jar on an fd
    d = Path(java[java.index("-cp") + 1])
    jar = shutil.which("jar")
    if not jar:
        pytest.skip("jar tool not available")
    (d / "m.txt").write_text("Main-Class: Probe\n")
    subprocess.run(
        [jar, "cfm", str(d / "p.jar"), str(d / "m.txt"), "-C", str(d), "Probe.class"],
        check=True,
        capture_output=True,
    )
    fd = os.open(d / "p.jar", os.O_RDONLY)
    try:

        def run(n: int) -> int:
            return subprocess.run(
                [java[0], "-XX:ErrorFile=/dev/null", "-jar", f"/proc/self/fd/{fd}"],
                pass_fds=(fd,),
                preexec_fn=_as_uid(uid, nproc=n),
                capture_output=True,
                cwd="/",
                timeout=60,
                check=False,
            ).returncode

        assert run(8) != 0
        assert run(128) == 0
    finally:
        os.close(fd)


def _pids_cgroup_parent() -> Path | None:
    """A directory under which a child cgroup with `pids.max` can be created, or None."""
    lines = Path("/proc/self/cgroup").read_text().splitlines()
    mounts = [ln.split() for ln in Path("/proc/self/mountinfo").read_text().splitlines()]
    for ln in lines:  # cgroup v1: a `pids` hierarchy
        hid, ctrl, path = ln.split(":", 2)
        if "pids" in ctrl.split(","):
            for m in mounts:
                fs = m[m.index("-") + 1]
                if fs == "cgroup" and "pids" in m[-1].split(","):
                    return Path(m[4] + path)
    for ln in lines:  # cgroup v2: pids must be enabled for our children
        hid, ctrl, path = ln.split(":", 2)
        if hid == "0":
            for m in mounts:
                if m[m.index("-") + 1] == "cgroup2":
                    own = Path(m[4] + path)
                    if "pids" in (own / "cgroup.controllers").read_text().split():
                        try:
                            (own / "cgroup.subtree_control").write_text("+pids")
                        except OSError:
                            return None
                        return own
    return None


@pytest.fixture
def run_cgroup(request: pytest.FixtureRequest) -> Iterator[Callable[[str], Path]]:
    """Make a throwaway child cgroup (removed afterwards, killing what is left in it)."""
    made: list[Path] = []

    def make(kind: str) -> Path:
        parent = _pids_cgroup_parent() if kind == "pids" else _v2_own_cgroup()
        if parent is None:
            pytest.skip(f"no writable {kind} cgroup here (needs root and a delegated subtree)")
        cg = parent / f"netmon-spike-{secrets.token_hex(6)}"
        try:
            cg.mkdir()
        except OSError as e:
            pytest.skip(f"cannot create a {kind} cgroup: {e}")
        made.append(cg)
        return cg

    yield make
    for cg in made:
        for _ in range(100):
            if (cg / "cgroup.kill").exists():  # v2: the kernel kills the members, no pids
                (cg / "cgroup.kill").write_text("1")
            else:  # v1: a pid counts only while /proc/<pid>/cgroup still names this cgroup
                for p in (cg / "cgroup.procs").read_text().split():
                    _kill_if(int(p), lambda p=int(p), cg=cg: _in_cgroup(p, cg))
            try:
                cg.rmdir()
                break
            except OSError:
                time.sleep(0.05)


def _in_cgroup(pid: int, cg: Path) -> bool:
    try:
        lines = Path(f"/proc/{pid}/cgroup").read_text().splitlines()
    except OSError:
        return False
    return any(cg.as_posix().endswith(ln.split(":", 2)[2]) for ln in lines if ln.count(":") >= 2
               and ln.split(":", 2)[2] not in ("", "/"))  # fmt: skip


def _join(cg: Path) -> Callable[[], None]:
    return lambda: (cg / "cgroup.procs").write_text("0")


@needs_linux
@needs_root
def test_spike4_cgroup_pids_limits_one_run_whatever_its_uid(run_cgroup) -> None:  # noqa: ANN001
    """A per-run cgroup with pids.max is exact and per run (root included); it needs a
    delegated cgroup subtree (systemd Delegate=yes; not in a default Docker container)."""
    cg = run_cgroup("pids")
    (cg / "pids.max").write_text("10")

    base, forked = _bomb(sys.executable, 50, _join(cg))
    assert forked == 9  # 10 tasks: the bomb itself + 9 children; root is no exception
    assert (cg / "pids.events").read_text().split()[:2] == ["max", "1"]


# --------------------------------------------------------------------------------------------
# Spike 7: killing a run on timeout (grandchild ignoring SIGTERM, escaped with setsid)

ESCAPER = textwrap.dedent(
    """
    import os, signal, sys, time
    if os.fork() == 0:
        os.setsid()                                 # leaves the run's session / process group
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if os.fork() == 0:                          # double fork: orphaned at once
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            print(os.getpid(), flush=True)
            time.sleep(60)
            os._exit(0)
        os._exit(0)
    time.sleep(60)
    """
)


def _start_escaper(**kw: object) -> tuple[subprocess.Popen, Tracked]:
    token = secrets.token_hex(8)
    p = subprocess.Popen(
        [sys.executable, "-I", "-c", ESCAPER],
        stdout=subprocess.PIPE,
        text=True,
        env=_spike_env(token),
        **kw,
    )
    assert p.stdout is not None
    return p, _track(int(p.stdout.readline()), token)


@needs_linux
def test_spike7_killpg_of_the_runs_session_misses_a_setsid_grandchild() -> None:
    p, grandchild = _start_escaper(start_new_session=True)
    try:
        os.killpg(p.pid, signal.SIGTERM)
        time.sleep(0.1)
        os.killpg(p.pid, signal.SIGKILL)
        p.wait(10)
        assert not _gone_within(grandchild, 1.0), "killpg reaped it: escape did not work"
    finally:
        _force_kill(grandchild)


def _v2_own_cgroup() -> Path | None:
    for ln in Path("/proc/self/cgroup").read_text().splitlines():
        hid, _, path = ln.split(":", 2)
        if hid == "0":
            for m in (x.split() for x in Path("/proc/self/mountinfo").read_text().splitlines()):
                if m[m.index("-") + 1] == "cgroup2":
                    own = Path(m[4] + path)
                    return own if (own / "cgroup.procs").exists() else None
    return None


@needs_linux
@needs_root
def test_spike7_cgroup_kill_reaps_everything_in_the_runs_cgroup(run_cgroup) -> None:  # noqa: ANN001
    cg = run_cgroup("v2")
    if not (cg / "cgroup.kill").exists():
        pytest.skip("cgroup.kill needs Linux >= 5.14")
    p, grandchild = _start_escaper(start_new_session=True, preexec_fn=_join(cg))
    try:
        (cg / "cgroup.kill").write_text("1")
        p.wait(10)
        assert _gone_within(grandchild)
    finally:
        _force_kill(grandchild)


SUPERVISOR = textwrap.dedent(
    """
    # per-run supervisor: subreaper for everything the run spawns; on "kill" (the runner's
    # timeout) SIGKILL every descendant, reap, repeat until none is left
    import ctypes, os, signal, subprocess, sys, time
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:            # PR_SET_CHILD_SUBREAPER
        sys.exit(70)
    run = subprocess.Popen([sys.executable, "-I", "-c", sys.argv[1]], start_new_session=True)
    sys.stdin.readline()
    me = os.getpid()

    def children():
        out = set()
        for t in os.listdir(f"/proc/{me}/task"):
            with open(f"/proc/{me}/task/{t}/children") as f:
                out |= {int(x) for x in f.read().split()}
        return out

    for _ in range(1000):
        kids = children()
        if not kids:
            break
        for k in kids:
            try:
                os.kill(k, signal.SIGKILL)
            except ProcessLookupError:
                pass
        while True:
            try:
                if os.waitpid(-1, os.WNOHANG)[0] == 0:
                    break
            except ChildProcessError:
                break
        time.sleep(0.005)
    sys.exit(0 if not children() else 71)
    """
)


@needs_linux
def test_spike7_subreaper_supervisor_reaps_an_escaped_grandchild() -> None:
    """Unprivileged and container-friendly: orphans re-parent to the nearest subreaper, i.e.
    the run's own supervisor, so it can find (via /proc/<pid>/task/*/children) and kill them.
    The supervisor must be per run: a runner-wide subreaper could not tell runs apart."""
    token = secrets.token_hex(8)
    sup = subprocess.Popen(
        [sys.executable, "-I", "-c", SUPERVISOR, ESCAPER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=_spike_env(token),
    )
    assert sup.stdin is not None and sup.stdout is not None
    grandchild = _track(int(sup.stdout.readline()), token)
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:  # the middle process has exited: re-parented to sup
            st = _stat_fields(grandchild.pid)
            assert st is not None and _is_ours(grandchild)
            ppid = int(st[1])
            if ppid == sup.pid:
                break
            time.sleep(0.02)
        assert ppid == sup.pid
        sup.stdin.write("kill\n")
        sup.stdin.flush()
        assert sup.wait(10) == 0
        assert _gone_within(grandchild)
    finally:
        _force_kill(grandchild)
        sup.kill()
        sup.wait()


# --------------------------------------------------------------------------------------------
# Spike 6 (+ the Windows half of 7): Job Object through ctypes
#
# Layouts from winnt.h / processthreadsapi.h; fixed-width ctypes types so that the sizes can be
# checked on any 64-bit platform (the runner itself only uses them on Windows).


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class IO_COUNTERS(ctypes.Structure):  # noqa: N801
    _fields_ = [
        (n, ctypes.c_uint64)
        for n in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class STARTUPINFOW(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("cb", ctypes.c_uint32),
        ("lpReserved", ctypes.c_wchar_p),
        ("lpDesktop", ctypes.c_wchar_p),
        ("lpTitle", ctypes.c_wchar_p),
        ("dwX", ctypes.c_uint32),
        ("dwY", ctypes.c_uint32),
        ("dwXSize", ctypes.c_uint32),
        ("dwYSize", ctypes.c_uint32),
        ("dwXCountChars", ctypes.c_uint32),
        ("dwYCountChars", ctypes.c_uint32),
        ("dwFillAttribute", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("wShowWindow", ctypes.c_uint16),
        ("cbReserved2", ctypes.c_uint16),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", ctypes.c_void_p),
        ("hStdOutput", ctypes.c_void_p),
        ("hStdError", ctypes.c_void_p),
    ]


class PROCESS_INFORMATION(ctypes.Structure):  # noqa: N801
    _fields_ = [
        ("hProcess", ctypes.c_void_p),
        ("hThread", ctypes.c_void_p),
        ("dwProcessId", ctypes.c_uint32),
        ("dwThreadId", ctypes.c_uint32),
    ]


JobObjectExtendedLimitInformation = 9
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
CREATE_SUSPENDED = 0x00000004
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
SYNCHRONIZE = 0x00100000
PROCESS_QUERY_LIMITED_INFORMATION = 0x00001000
WAIT_OBJECT_0 = 0
JOB_OBJECT_LIMIT_PROCESS_TIME = 0x00000002
STATUS_QUOTA_EXCEEDED = 0xC0000044  # NTSTATUS, = 3221225540 as an exit code
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x00000080


@pytest.mark.windows
@pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason="64-bit layouts only")
def test_spike6_job_object_struct_layouts_match_x64_windows() -> None:
    """Runs everywhere: the sizes Windows x64 expects (winnt.h), so a wrong field type shows up
    on Linux CI already, not first at the stop round."""
    assert ctypes.sizeof(JOBOBJECT_BASIC_LIMIT_INFORMATION) == 64
    assert ctypes.sizeof(IO_COUNTERS) == 48
    assert ctypes.sizeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == 144
    assert JOBOBJECT_EXTENDED_LIMIT_INFORMATION.ProcessMemoryLimit.offset == 112
    assert ctypes.sizeof(STARTUPINFOW) == 104
    assert ctypes.sizeof(PROCESS_INFORMATION) == 24


def _k32():  # noqa: ANN202
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    h = ctypes.c_void_p
    k32.CreateJobObjectW.argtypes = [h, ctypes.c_wchar_p]
    k32.CreateJobObjectW.restype = h
    k32.SetInformationJobObject.argtypes = [h, ctypes.c_int, h, ctypes.c_uint32]
    k32.AssignProcessToJobObject.argtypes = [h, h]
    k32.TerminateJobObject.argtypes = [h, ctypes.c_uint32]
    k32.IsProcessInJob.argtypes = [h, h, ctypes.POINTER(ctypes.c_int)]
    k32.CreateProcessW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_wchar_p, h, h, ctypes.c_int, ctypes.c_uint32, h,
        ctypes.c_wchar_p, ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION),
    ]  # fmt: skip
    k32.ResumeThread.argtypes = [h]
    k32.ResumeThread.restype = ctypes.c_uint32
    k32.WaitForSingleObject.argtypes = [h, ctypes.c_uint32]
    k32.WaitForSingleObject.restype = ctypes.c_uint32
    k32.GetExitCodeProcess.argtypes = [h, ctypes.POINTER(ctypes.c_uint32)]
    k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    k32.OpenProcess.restype = h
    k32.TerminateProcess.argtypes = [h, ctypes.c_uint32]
    k32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        h,
        ctypes.c_uint32,
        ctypes.c_uint32,
        h,
    ]
    k32.CreateFileW.restype = h
    k32.CloseHandle.argtypes = [h]
    return k32


INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def _win_check(ok: object) -> None:
    if not ok or ok == INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]


def _win_job(  # noqa: ANN202
    k32,  # noqa: ANN001
    flags: int,
    *,
    active: int = 0,
    proc_mem: int = 0,
    proc_user_time_s: float = 0,
):
    job = k32.CreateJobObjectW(None, None)
    _win_check(job)
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = flags
    info.BasicLimitInformation.ActiveProcessLimit = active
    info.BasicLimitInformation.PerProcessUserTimeLimit = int(proc_user_time_s * 10_000_000)
    info.ProcessMemoryLimit = proc_mem
    _win_check(
        k32.SetInformationJobObject(
            job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)
        )
    )
    return job


def _win_spawn_in_job(k32, job, args: list[str], cwd: Path | None = None):  # noqa: ANN001, ANN202
    """CreateProcess suspended -> AssignProcessToJobObject -> ResumeThread: the child cannot
    run (or spawn) a single instruction outside the job. No shell: lpApplicationName is the
    executable itself and the command line is built with list2cmdline (the MSVCRT rules
    CommandLineToArgvW / the CRT parse back), so `&`, `|`, `%VAR%`, `^` stay literal."""
    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    pi = PROCESS_INFORMATION()
    cmd = ctypes.create_unicode_buffer(subprocess.list2cmdline(args))
    _win_check(
        k32.CreateProcessW(
            args[0], cmd, None, None, False, CREATE_SUSPENDED | CREATE_NO_WINDOW, None,
            str(cwd) if cwd else None, ctypes.byref(si), ctypes.byref(pi),
        )
    )  # fmt: skip
    try:
        _win_check(k32.AssignProcessToJobObject(job, pi.hProcess))
    except OSError:
        k32.TerminateProcess(pi.hProcess, 1)
        raise
    assert k32.ResumeThread(pi.hThread) != 0xFFFFFFFF
    k32.CloseHandle(pi.hThread)
    return pi.hProcess


def _win_exit_code(k32, hproc, ms: int = 60_000) -> int:  # noqa: ANN001
    assert k32.WaitForSingleObject(hproc, ms) == WAIT_OBJECT_0
    code = ctypes.c_uint32()
    _win_check(k32.GetExitCodeProcess(hproc, ctypes.byref(code)))
    k32.CloseHandle(hproc)
    return code.value


def _win_open_pid(k32, pid: int):  # noqa: ANN001, ANN202
    h = k32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    _win_check(h)
    return h


def _base_python() -> str:
    # a venv's python.exe is a redirector that starts a second process: use the real one
    return getattr(sys, "_base_executable", sys.executable)


def _wait_file(path: Path, seconds: float = 30.0) -> str:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if path.exists():
            try:
                text = path.read_text(encoding="utf-8")
            except PermissionError:
                # Windows: the service still holds the file open while writing it (sharing
                # violation); same as not written yet, read again until the timeout
                text = ""
            if text:
                return text
        time.sleep(0.05)
    raise AssertionError(f"{path} not written within {seconds} s")


# Every external command a Windows spike starts (nssm, sc.exe, icacls, secedit, schtasks, the
# interpreter) goes through _win_cmd with this bound. The S8-D6 job hung in 7 of 7 runs until its
# 20-minute cancel on one unbounded call (bare `nssm`: a usage MessageBox nobody can click, see
# the NSSM spike). These tools answer in well under a second on windows-latest (the nine Windows
# spikes before the NSSM one take about 7 s together; secedit /export a few seconds), so 30 s is
# a wide margin for a slow runner, while a hang costs one 30 s failure instead of the whole job.
WIN_CMD_TIMEOUT_S = 30.0
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100


def _win_cmd(
    args: list[str], *, text: bool = True, timeout: float = WIN_CMD_TIMEOUT_S
) -> subprocess.CompletedProcess:
    """Runs one command with a bound. A command still running after `timeout` is killed with
    everything it started, and the test FAILS naming the command (never a skip, never a hang).

    stdin is NUL (nothing can wait for input). stdout/stderr go to temporary files, not pipes:
    on Windows, subprocess.run(timeout=) kills the child and then waits for EOF on its pipes,
    which a grandchild that inherited them keeps open (a Chocolatey shim's nssm.exe, say), so the
    timeout itself would hang. On Windows the command runs in a Job Object
    (KILL_ON_JOB_CLOSE) that ends the tree on a timeout and anything left over when the call
    returns; elsewhere in its own session, ended with killpg. Runs anywhere, so the bound itself
    is tested on Linux too (test_win_cmd_bound_*)."""
    k32 = job = None
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        p = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=not WINDOWS
        )
        try:
            if WINDOWS:
                k32 = _k32()
                job = _win_job(k32, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
                h = k32.OpenProcess(PROCESS_TERMINATE | PROCESS_SET_QUOTA, False, p.pid)
                if h:  # this and the assignment fail only once it has ended: nothing to bound
                    k32.AssignProcessToJobObject(job, h)
                    k32.CloseHandle(h)
            try:
                rc = p.wait(timeout)
                timed_out = False
            except subprocess.TimeoutExpired:
                timed_out = True
                if job:
                    k32.TerminateJobObject(job, 1)
                elif not WINDOWS:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(p.pid, signal.SIGKILL)
                with contextlib.suppress(OSError):  # already ending through the job
                    p.kill()
                rc = p.wait(10)
        finally:
            if job:
                k32.CloseHandle(job)
            if p.poll() is None:
                with contextlib.suppress(OSError):
                    p.kill()
        out.seek(0)
        err.seek(0)
        stdout, stderr = out.read(), err.read()
    if timed_out:
        shown = (stdout + stderr).decode("utf-8", errors="replace").replace("\x00", "")[-2000:]
        pytest.fail(
            f"`{subprocess.list2cmdline(args)}` did not finish within {timeout:g} s and was "
            f"killed (a hang: a dialog or a prompt waiting for someone?); output so far: "
            f"{shown!r}",
            pytrace=False,
        )
    if text:
        enc = locale.getpreferredencoding(False)
        return subprocess.CompletedProcess(
            args,
            rc,
            stdout.decode(enc, errors="replace").replace("\r\n", "\n"),
            stderr.decode(enc, errors="replace").replace("\r\n", "\n"),
        )
    return subprocess.CompletedProcess(args, rc, stdout, stderr)


HANG_WITH_A_GRANDCHILD = (
    "import subprocess, sys, time\n"
    "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
    "print('started', flush=True)\n"
    "time.sleep(120)\n"
)


@pytest.mark.windows
def test_win_cmd_bound_fails_a_hang_and_names_the_command() -> None:
    """Runs everywhere: a command that never ends, with a grandchild holding its output, costs
    one bounded failure that names the command and keeps the output so far, not the job."""
    started = time.monotonic()
    with pytest.raises(pytest.fail.Exception) as e:
        _win_cmd([sys.executable, "-I", "-c", HANG_WITH_A_GRANDCHILD], timeout=2)
    assert time.monotonic() - started < 20
    msg = str(e.value)
    assert "did not finish within 2 s" in msg, msg
    assert "time.sleep(120)" in msg and "started" in msg, msg


@pytest.mark.windows
def test_win_cmd_bound_returns_output_and_exit_code() -> None:
    r = _win_cmd([sys.executable, "-I", "-c", "import sys; print('out'); sys.exit(3)"])
    assert (r.returncode, r.stdout, r.stderr) == (3, "out\n", "")
    r = _win_cmd([sys.executable, "-I", "-c", "print('b')"], text=False)
    assert r.stdout.strip() == b"b"


@windows_test
def test_spike6_job_process_memory_limit() -> None:
    k32 = _k32()
    job = _win_job(k32, JOB_OBJECT_LIMIT_PROCESS_MEMORY | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
                   proc_mem=128 * MIB)  # fmt: skip
    try:
        py = _base_python()
        ok = _win_spawn_in_job(k32, job, [py, "-c", "bytearray(16<<20)"])
        assert _win_exit_code(k32, ok) == 0
        hog = _win_spawn_in_job(k32, job, [py, "-c", "bytearray(512<<20)"])
        assert _win_exit_code(k32, hog) != 0  # MemoryError
    finally:
        k32.CloseHandle(job)


@windows_test
def test_spike6_job_cpu_time_limit(record_property) -> None:  # noqa: ANN001
    """PerProcessUserTimeLimit: the system ends a busy loop with STATUS_QUOTA_EXCEEDED.

    Sources (Microsoft Learn): JOBOBJECT_BASIC_LIMIT_INFORMATION, PerProcessUserTimeLimit:
    "If it has, the process is terminated" - no exit status given for the per-process limit
    (ERROR_NOT_ENOUGH_QUOTA, 1816, is documented only for the per-JOB limit,
    PerJobUserTimeLimit / EndOfJobTimeAction);
    https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_limit_information
    The value itself is the NTSTATUS defined in [MS-ERREF] 2.3.1, "0xC0000044
    STATUS_QUOTA_EXCEEDED: Insufficient quota exists to complete the operation";
    https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-erref/596a1078-e883-4972-9bbc-49e60bebca55
    Observed on windows-latest (S8-D6 job 145119808930). The exact code is asserted so that a
    change is noticed (the runner maps it to "CPU limit")."""
    k32 = _k32()
    job = _win_job(k32, JOB_OBJECT_LIMIT_PROCESS_TIME | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
                   proc_user_time_s=1.0)  # fmt: skip
    try:
        started = time.monotonic()
        h = _win_spawn_in_job(k32, job, [_base_python(), "-c", "while True: pass"])
        code = _win_exit_code(k32, h, 60_000)
        record_property("cpu_limit_exit_code", code)
        record_property("cpu_limit_exit_code_hex", f"0x{code:08X}")
        assert time.monotonic() - started < 30
        assert code == STATUS_QUOTA_EXCEEDED, f"ended with 0x{code:08X}, not 0xC0000044"
    finally:
        k32.CloseHandle(job)


SPAWN_MANY = (
    "import subprocess, sys\n"
    "ps = []\n"
    "try:\n"
    "    for _ in range(5):\n"
    "        ps.append(subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']))\n"
    "except OSError:\n"
    "    pass\n"
    "for p in ps:\n"
    "    p.kill()\n"
    "sys.exit(10 + len(ps))\n"
)


@windows_test
def test_spike6_job_active_process_limit() -> None:
    k32 = _k32()
    job = _win_job(k32, JOB_OBJECT_LIMIT_ACTIVE_PROCESS | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
                   active=3)  # fmt: skip
    try:
        h = _win_spawn_in_job(k32, job, [_base_python(), "-c", SPAWN_MANY])
        assert _win_exit_code(k32, h) == 12  # itself + 2 children; the 3rd Popen fails
    finally:
        k32.CloseHandle(job)


ARGV_TO_FILE = (
    "import json, sys\nopen(sys.argv[1], 'w', encoding='utf-8').write(json.dumps(sys.argv[2:]))\n"
)


@windows_test
def test_spike6_arguments_reach_the_script_verbatim_without_a_shell(tmp_path: Path) -> None:
    """Typed sensor arguments with spaces, quotes, trailing backslashes and cmd.exe
    metacharacters arrive unchanged; nothing is interpreted (no file `pwned` appears)."""
    args = [
        "plain",
        "with space",
        'quote"inside',
        "trailing\\",
        'back\\"slash',
        "a & echo x > pwned",
        "%PATH%",
        "^caret|pipe<in>out",
        "",
        "ünïcode ✓",
    ]
    out = tmp_path / "argv.json"
    k32 = _k32()
    job = _win_job(k32, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
    try:
        h = _win_spawn_in_job(
            k32, job, [_base_python(), "-c", ARGV_TO_FILE, str(out), *args], cwd=tmp_path
        )
        assert _win_exit_code(k32, h) == 0
        assert json.loads(out.read_text(encoding="utf-8")) == args
        assert not (tmp_path / "pwned").exists()
    finally:
        k32.CloseHandle(job)


TREE = textwrap.dedent(
    """
    import json, os, subprocess, sys, time
    out = sys.argv[1]
    DETACH = 0x00000008 | 0x00000200          # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    GRAND = (
        "import subprocess, sys, time\\n"
        "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],"
        " creationflags=0x00000008 | 0x00000200)\\n"
        "open(sys.argv[1], 'w').write(str(g.pid))\\n"
        "time.sleep(120)\\n"
    )
    res = {}
    gc = subprocess.Popen([sys.executable, "-c", GRAND, out + ".ggc"], creationflags=DETACH)
    res["grandchild"] = gc.pid
    try:
        b = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                             creationflags=0x01000000)  # CREATE_BREAKAWAY_FROM_JOB
        res["breakaway_pid"] = b.pid
    except OSError as e:
        res["breakaway_error"] = e.winerror
    with open(out + ".tmp", "w") as f:
        f.write(json.dumps(res))
    os.replace(out + ".tmp", out)
    time.sleep(120)
    """
)


@windows_test
@pytest.mark.parametrize("how", ["terminate", "close"])
def test_spike7_windows_job_kills_the_whole_tree_and_allows_no_breakaway(
    tmp_path: Path, how: str
) -> None:
    """One Job Object per run, no JOB_OBJECT_LIMIT_BREAKAWAY_OK: a detached grandchild and its
    detached great-grandchild stay in the job; a child asking CREATE_BREAKAWAY_FROM_JOB is
    refused (ERROR_ACCESS_DENIED) or, if it starts at all, is still in the job. TerminateJobObject
    (timeout) or closing the last handle with KILL_ON_JOB_CLOSE (runner crash) ends them all."""
    k32 = _k32()
    job = _win_job(k32, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
    out = tmp_path / "tree.json"
    h = _win_spawn_in_job(k32, job, [_base_python(), "-c", TREE, str(out)])
    handles = []
    try:
        res = json.loads(_wait_file(out))
        pids = [res["grandchild"], int(_wait_file(Path(f"{out}.ggc")))]
        if "breakaway_pid" in res:
            pids.append(res["breakaway_pid"])
        else:
            assert res["breakaway_error"] == 5, res  # ERROR_ACCESS_DENIED
        for pid in pids:
            ph = _win_open_pid(k32, pid)
            handles.append(ph)
            inside = ctypes.c_int()
            _win_check(k32.IsProcessInJob(ph, job, ctypes.byref(inside)))
            assert inside.value, f"pid {pid} is outside the run's job"
        if how == "terminate":
            _win_check(k32.TerminateJobObject(job, 1))
        else:
            k32.CloseHandle(job)
            job = None
        for ph in handles:
            assert k32.WaitForSingleObject(ph, 10_000) == WAIT_OBJECT_0
        assert k32.WaitForSingleObject(h, 10_000) == WAIT_OBJECT_0
    finally:
        for ph in handles:
            k32.CloseHandle(ph)
        k32.CloseHandle(h)
        if job:
            k32.CloseHandle(job)


@windows_test
def test_spike1_windows_handle_with_share_read_blocks_writes_during_the_run(
    tmp_path: Path,
) -> None:
    """Windows has no fd exec: the runner holds the file open with FILE_SHARE_READ only from
    the hash to the end of the run. Readers (the interpreter) still open it; writing, replacing
    and deleting fail with a sharing violation; after the run the file is writable again."""
    script = tmp_path / "probe.py"
    script.write_text("print('approved')\n")
    other = tmp_path / "other.py"
    other.write_text("print('SWAPPED')\n")
    k32 = _k32()
    hold = k32.CreateFileW(
        str(script), GENERIC_READ, FILE_SHARE_READ, None, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL,
        None,
    )  # fmt: skip
    _win_check(hold)
    try:
        with pytest.raises(PermissionError):
            open(script, "r+b").close()  # noqa: SIM115
        with pytest.raises(PermissionError):
            os.replace(other, script)
        with pytest.raises(PermissionError):
            os.remove(script)
        assert script.read_text() == "print('approved')\n"
        r = _win_cmd([_base_python(), str(script)])
        assert r.returncode == 0, r.stdout + r.stderr
        assert r.stdout.strip() == "approved"
    finally:
        k32.CloseHandle(hold)
    with open(script, "r+b") as f:
        f.write(b"#")


# --------------------------------------------------------------------------------------------
# Spike 5: Windows service as a virtual account (opt-in: it creates and deletes services)

windows_service_test = pytest.mark.skipif(
    os.environ.get("NETMON_SPIKE_WINDOWS_SERVICE") != "1",
    reason="creates and deletes throwaway services: set NETMON_SPIKE_WINDOWS_SERVICE=1 on a "
    "disposable Windows host (the S8-D6 job does; else the stop round)",
)


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return False


def _sc(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    r = _win_cmd(["sc.exe", *args])
    if check:
        assert r.returncode == 0, f"sc.exe {' '.join(args)}: {r.stdout}{r.stderr}"
    return r


# `sc.exe start` returns when StartService does: the SCM waits for the service process to
# connect its dispatcher for up to ServicesPipeTimeout (30 s by default), then fails it with
# 1053. Our command bound was the same 30 s, so a slow start (an interpreter's cold start plus a
# virtual account's first logon on a loaded runner) was killed by us before the SCM could say
# why. The bound is set above the SCM's own wait so the SCM reports the outcome itself.
SC_START_TIMEOUT_S = 45.0
SCM_EVENT_IDS = (7000, 7009, 7011, 7022, 7023, 7031, 7038, 7041)


def _scm_diag(name: str, res: Path) -> str:
    """What the SCM and the service left behind, for a failure message: `sc query` / `sc qc`,
    the System log's Service Control Manager events (7000 / 7009 / 7011 …, newest 10), and the
    service script's own markers. Read-only and bounded; a part that fails says so."""
    out: list[str] = []

    def part(title: str, args: list[str]) -> None:
        try:
            r = _win_cmd(args)
            out.append(f"--- {title} (rc {r.returncode})\n{r.stdout}{r.stderr}")
        except pytest.fail.Exception as e:  # its own bound: say so, keep the rest
            out.append(f"--- {title}: {e}")

    part("sc query", ["sc.exe", "query", name])
    part("sc qc", ["sc.exe", "qc", name])
    ids = " or ".join(f"EventID={i}" for i in SCM_EVENT_IDS)
    xpath = f"*[System[Provider[@Name='Service Control Manager'] and ({ids})]]"
    part("System log, SCM events", ["wevtutil", "qe", "System", f"/q:{xpath}", "/c:10",
                                     "/rd:true", "/f:text"])  # fmt: skip
    for marker in ("started", "dispatcher_error", "error", "whoami"):
        f = res / f"{marker}.json"
        out.append(f"--- {marker}.json: {f.read_text() if f.exists() else '(absent)'}")
    return "\n".join(out)


def _q(path: str) -> str:
    return f'"{path}"' if " " in path else path


@windows_test
@windows_service_test
def test_spike5_virtual_account_via_sc() -> None:
    """The product route (IT.13.2, S8-D4): sc.exe config obj= "NT SERVICE\\<name>" without
    password= (ChangeServiceConfigW: the password must be NULL for a virtual account)."""
    if not _is_admin():
        pytest.skip("needs an elevated shell")
    name = f"NetMonSpikeVA1-{secrets.token_hex(3)}"
    _sc("delete", name, check=False)
    _sc("create", name, "binPath=", f'{_q(_base_python())} -c "pass"', "start=", "demand")
    try:
        _sc("config", name, "obj=", f"NT SERVICE\\{name}")
        assert f"NT SERVICE\\{name}".lower() in _sc("qc", name).stdout.lower()
    finally:
        _sc("delete", name, check=False)


def _console_text(data: bytes) -> str:
    """NSSM writes UTF-16LE when its output is redirected; other tools write the ANSI page."""
    if b"\x00" in data:
        return data.decode("utf-16-le", errors="replace").replace("\ufeff", "")
    return data.decode("utf-8", errors="replace")


def _file_version(path: str) -> str:
    """The FileVersion string of an executable's version resource, read in this process through
    version.dll (no child process, nothing that can hang). "" when it has none."""
    ver = ctypes.WinDLL("version", use_last_error=True)  # type: ignore[attr-defined]
    vp, u32 = ctypes.c_void_p, ctypes.c_uint32
    ver.GetFileVersionInfoSizeW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(u32)]
    ver.GetFileVersionInfoSizeW.restype = u32
    ver.GetFileVersionInfoW.argtypes = [ctypes.c_wchar_p, u32, u32, vp]
    ver.VerQueryValueW.argtypes = [vp, ctypes.c_wchar_p, ctypes.POINTER(vp), ctypes.POINTER(u32)]
    size = ver.GetFileVersionInfoSizeW(path, None)
    if not size:
        return ""
    buf = ctypes.create_string_buffer(size)
    if not ver.GetFileVersionInfoW(path, 0, size, buf):
        return ""
    p, n = vp(), u32()
    if not ver.VerQueryValueW(buf, "\\VarFileInfo\\Translation", ctypes.byref(p), ctypes.byref(n)):
        return ""
    if n.value < 4:
        return ""
    lang, codepage = struct.unpack("<HH", ctypes.string_at(p.value, 4))
    key = f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\FileVersion"
    if not ver.VerQueryValueW(buf, key, ctypes.byref(p), ctypes.byref(n)) or not n.value:
        return ""
    return ctypes.wstring_at(p.value, n.value).rstrip("\x00")


def _real_nssm(found: str) -> str:
    """shutil.which finds Chocolatey's shim (<ChocolateyInstall>\\bin\\nssm.exe), a launcher that
    starts the real nssm.exe as its child and carries its own version resource. Use the real
    binary under <ChocolateyInstall>\\lib\\nssm (the 64-bit one when there are both) when it is
    there, else what PATH found."""
    choco = Path(os.environ.get("ChocolateyInstall", r"C:\ProgramData\chocolatey"))
    if Path(found).parent != choco / "bin":
        return found
    real = sorted((choco / "lib" / "nssm").rglob("nssm.exe"), key=lambda q: "win64" not in q.parts)
    return str(real[0]) if real else found


@windows_test
@windows_service_test
def test_spike5_nssm_cannot_set_a_virtual_account(record_property) -> None:  # noqa: ANN001
    """Known limitation, asserted (not skipped): NSSM 2.24 (Chocolatey on windows-latest) refuses
    `nssm set <svc> ObjectName "NT SERVICE\\<svc>" ""` with "ChangeServiceConfig(): The account
    name is invalid or does not exist" (it passes an empty password, not NULL). Hence sc.exe in
    install.ps1. If this test fails because NSSM now accepts it, revisit IT.13.2 / S8-D4.

    NSSM is never run without a command: it then shows its usage through usage(), which pops a
    MessageBox when the process has no console window (nssm.cpp usage(): `if
    (GetConsoleWindow()) print_message(stderr, ...) else popup_message(...)` in 2.24;
    `(! GetConsoleWindow() || ! GetStdHandle(STD_OUTPUT_HANDLE)) && GetProcessWindowStation()`
    in 2.24-101). A hosted runner's processes have none, so the box waited for a click until the
    job's 20-minute cancel (7 of 7 runs). A new console does not help: check_console()
    (console.cpp) FreeConsole()s a console the process owns itself "so that subsequent messages
    appear in a popup". The version comes from the file's version resource instead. The
    commands used here (install/set with all arguments, remove ... confirm) report through
    print_message(stderr/stdout) only; the GUI paths need fewer arguments."""
    if not _is_admin():
        pytest.skip("needs an elevated shell")
    found = shutil.which("nssm")
    if not found:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("nssm is expected on the hosted runner (Chocolatey) and is not on PATH")
        pytest.skip("nssm not on PATH (the S8-D6 job has it)")
    nssm = _real_nssm(found)
    record_property("nssm_path", nssm)
    record_property("nssm_version", _file_version(nssm))
    # own name per run: a deleted service name can stay "marked for deletion" for a while
    name = f"NetMonSpikeVA2-{secrets.token_hex(3)}"
    _win_cmd([nssm, "remove", name, "confirm"], text=False)
    inst = _win_cmd([nssm, "install", name, _base_python(), "-c", "pass"], text=False)
    assert inst.returncode == 0, _console_text(inst.stdout + inst.stderr)
    try:
        r = _win_cmd([nssm, "set", name, "ObjectName", f"NT SERVICE\\{name}", ""], text=False)
        out = _console_text(r.stdout + r.stderr).strip()
        record_property("nssm_set_objectname_rc", r.returncode)
        record_property("nssm_set_objectname_output", out)
        qc = _sc("qc", name).stdout
        record_property("nssm_service_start_name", next(
            (ln.strip() for ln in qc.splitlines() if "SERVICE_START_NAME" in ln), ""))  # fmt: skip
        accepted = r.returncode == 0 and f"NT SERVICE\\{name}".lower() in qc.lower()
        assert not accepted, (
            "NSSM now sets a virtual account: revisit IT.13.2 / S8-D4 (sc.exe route)"
        )
        assert r.returncode != 0, out
        assert "account name is invalid" in out.lower(), out
    finally:
        _win_cmd([nssm, "remove", name, "confirm"], text=False)


# A minimal service in pure Python (ctypes, no pywin32, no NSSM download): it reports RUNNING,
# records who it runs as, tries to read the data-directory file, and serves a named pipe whose
# DACL admits SYSTEM only (what the runner's pipe will admit: the app's identity, D:P(A;;GA;;;SY)
# here because NSSM runs the app as LocalSystem). Results go to <res>/<key>.json.
SERVICE_PY = textwrap.dedent(
    r"""
    import ctypes, json, os, subprocess, sys
    from ctypes import wintypes as w

    NAME, RES, DATA, PIPE = sys.argv[1:5]
    # first thing: when the interpreter got here (diagnoses a start that outlives the SCM's
    # wait: a slow first logon / interpreter start, or never started at all)
    with open(os.path.join(RES, "started.json"), "w", encoding="utf-8") as f:
        f.write(json.dumps(__import__("time").time()))
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    def save(key, value):
        tmp = os.path.join(RES, key + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(value))
        os.replace(tmp, os.path.join(RES, key + ".json"))

    class SERVICE_STATUS(ctypes.Structure):
        _fields_ = [(n, w.DWORD) for n in (
            "dwServiceType", "dwCurrentState", "dwControlsAccepted", "dwWin32ExitCode",
            "dwServiceSpecificExitCode", "dwCheckPoint", "dwWaitHint")]

    HANDLER_EX = ctypes.WINFUNCTYPE(w.DWORD, w.DWORD, w.DWORD, w.LPVOID, w.LPVOID)
    SERVICE_MAIN = ctypes.WINFUNCTYPE(None, w.DWORD, ctypes.POINTER(w.LPWSTR))

    class SERVICE_TABLE_ENTRYW(ctypes.Structure):
        _fields_ = [("lpServiceName", w.LPWSTR), ("lpServiceProc", SERVICE_MAIN)]

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("nLength", w.DWORD), ("lpSecurityDescriptor", w.LPVOID),
                    ("bInheritHandle", w.BOOL)]

    adv.RegisterServiceCtrlHandlerExW.argtypes = [w.LPCWSTR, HANDLER_EX, w.LPVOID]
    adv.RegisterServiceCtrlHandlerExW.restype = w.HANDLE
    adv.SetServiceStatus.argtypes = [w.HANDLE, ctypes.POINTER(SERVICE_STATUS)]
    adv.StartServiceCtrlDispatcherW.argtypes = [ctypes.POINTER(SERVICE_TABLE_ENTRYW)]
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        w.LPCWSTR, w.DWORD, ctypes.POINTER(w.LPVOID), w.LPVOID]
    k32.CreateNamedPipeW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD,
                                     w.DWORD, ctypes.POINTER(SECURITY_ATTRIBUTES)]
    k32.CreateNamedPipeW.restype = w.HANDLE
    k32.ConnectNamedPipe.argtypes = [w.HANDLE, w.LPVOID]
    k32.WriteFile.argtypes = [w.HANDLE, w.LPCVOID, w.DWORD, ctypes.POINTER(w.DWORD), w.LPVOID]
    k32.FlushFileBuffers.argtypes = [w.HANDLE]
    k32.DisconnectNamedPipe.argtypes = [w.HANDLE]

    status = SERVICE_STATUS(0x10, 2, 0, 0, 0, 0, 5000)  # OWN_PROCESS, START_PENDING
    handle = None

    def set_state(state, accept=0):
        status.dwCurrentState = state
        status.dwControlsAccepted = accept
        adv.SetServiceStatus(handle, ctypes.byref(status))

    @HANDLER_EX
    def handler(control, event_type, event_data, context):
        if control == 1:  # SERVICE_CONTROL_STOP
            set_state(1)  # STOPPED
            os._exit(0)
        return 0

    def work():
        who = subprocess.run(["whoami"], capture_output=True, text=True, timeout=30)
        save("whoami", who.stdout.strip())
        try:
            with open(DATA, "rb") as f:
                f.read()
            save("data_read", "read")
        except PermissionError:
            save("data_read", "denied")
        except OSError as e:
            save("data_read", f"error {getattr(e, 'winerror', e.errno)}")
        sd = w.LPVOID()
        if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                "D:P(A;;GA;;;SY)", 1, ctypes.byref(sd), None):
            save("pipe", f"sddl error {ctypes.get_last_error()}")
            return
        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), sd, False)
        # PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE; PIPE_REJECT_REMOTE_CLIENTS
        pipe = k32.CreateNamedPipeW("\\\\.\\pipe\\" + PIPE, 0x3 | 0x80000, 0x8, 1, 4096, 4096,
                                    0, ctypes.byref(sa))
        if pipe in (None, w.HANDLE(-1).value):
            save("pipe", f"create error {ctypes.get_last_error()}")
            return
        save("pipe", "listening")
        clients = 0
        while True:
            ok = k32.ConnectNamedPipe(pipe, None)
            if ok or ctypes.get_last_error() == 535:  # ERROR_PIPE_CONNECTED
                clients += 1
                n = w.DWORD()
                k32.WriteFile(pipe, b"ok", 2, ctypes.byref(n), None)
                k32.FlushFileBuffers(pipe)
                save("pipe_clients", clients)
            k32.DisconnectNamedPipe(pipe)

    @SERVICE_MAIN
    def service_main(argc, argv):
        global handle
        handle = adv.RegisterServiceCtrlHandlerExW(NAME, handler, None)
        set_state(4, 1)  # RUNNING, accepts STOP
        try:
            work()
        except Exception as e:  # noqa: BLE001
            save("error", repr(e))
        set_state(1)

    table = (SERVICE_TABLE_ENTRYW * 2)(
        SERVICE_TABLE_ENTRYW(NAME, service_main), SERVICE_TABLE_ENTRYW(None, SERVICE_MAIN()))
    if not adv.StartServiceCtrlDispatcherW(table):
        save("dispatcher_error", ctypes.get_last_error())
    """
)

# The SYSTEM-side client (started through a scheduled task running as SYSTEM): proves the pipe
# does admit the identity it is meant for, so the refusal of everyone else is not a broken pipe.
PIPE_CLIENT_PY = textwrap.dedent(
    r"""
    import json, os, sys
    res, pipe = sys.argv[1:3]
    try:
        with open("\\\\.\\pipe\\" + pipe, "r+b", buffering=0) as f:
            got = f.read(2).decode()
    except OSError as e:
        got = f"error {getattr(e, 'winerror', e.errno)}"
    with open(os.path.join(res, "system_client.tmp"), "w") as f:
        f.write(json.dumps(got))
    os.replace(os.path.join(res, "system_client.tmp"), os.path.join(res, "system_client.json"))
    """
)


def _icacls(*args: str) -> None:
    r = _win_cmd(["icacls", *args])
    assert r.returncode == 0, f"icacls {' '.join(args)}: {r.stdout}{r.stderr}"


@windows_test
@windows_service_test
def test_spike5_virtual_account_service_runs_isolated(record_property) -> None:  # noqa: ANN001
    """As far as a hosted runner allows (it runs elevated): a service configured as
    NT SERVICE\\<name> without a password starts, runs as that account, cannot read a data
    directory whose ACL is SYSTEM + Administrators only, and serves a pipe that refuses a
    non-SYSTEM client (this test, an elevated administrator) but admits SYSTEM."""
    if not _is_admin():
        pytest.skip("needs an elevated shell")
    tag = secrets.token_hex(3)  # nothing shared with a parallel run on the same host
    name, pipe, task = f"NetMonSpikeVA3-{tag}", f"netmon-spike-{tag}", f"NetMonSpikeSys-{tag}"
    base = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / f"NetMonSpike-{tag}"
    res, data = base / "res", base / "data"
    for d in (res, data):
        d.mkdir(parents=True)
    (base / "svc.py").write_text(SERVICE_PY, encoding="utf-8")
    (base / "cli.py").write_text(PIPE_CLIENT_PY, encoding="utf-8")
    (data / "secret.key").write_bytes(b"not for the runner")
    # SYSTEM + Administrators only, inheritance removed: what install.ps1 sets on the data dir
    _icacls(
        str(data), "/inheritance:r", "/grant:r", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F"
    )
    py = _base_python()
    binpath = " ".join(_q(x) for x in (py, str(base / "svc.py"), name, str(res),
                                        str(data / "secret.key"), pipe))  # fmt: skip
    _sc("delete", name, check=False)
    _sc("create", name, "binPath=", binpath, "start=", "demand")
    try:
        _sc("config", name, "obj=", f"NT SERVICE\\{name}")  # no password=: NULL
        qc = _sc("qc", name).stdout
        assert f"NT SERVICE\\{name}".lower() in qc.lower(), qc
        _icacls(str(res), "/grant", f"NT SERVICE\\{name}:(OI)(CI)M")
        rights = _win_cmd(
            ["secedit", "/export", "/areas", "USER_RIGHTS", "/cfg", str(base / "rights.inf")]
        )
        if rights.returncode == 0:
            for line in (base / "rights.inf").read_text(encoding="utf-16").splitlines():
                if line.startswith("SeServiceLogonRight"):
                    record_property("SeServiceLogonRight", line)
        try:
            r = _win_cmd(["sc.exe", "start", name], timeout=SC_START_TIMEOUT_S)
        except pytest.fail.Exception as e:
            pytest.fail(f"{e}\n{_scm_diag(name, res)}")
        assert r.returncode == 0, (
            f"sc.exe start {name}: {r.stdout}{r.stderr}\n{_scm_diag(name, res)}"
        )
        for _ in range(150):
            if "RUNNING" in _sc("query", name).stdout:
                break
            time.sleep(0.2)
        else:
            raise AssertionError(_scm_diag(name, res))
        assert json.loads(_wait_file(res / "whoami.json")) == f"nt service\\{name.lower()}"
        assert json.loads(_wait_file(res / "data_read.json")) == "denied"
        assert json.loads(_wait_file(res / "pipe.json")) == "listening"
        # this test: an elevated administrator, not SYSTEM -> refused by the pipe's DACL
        k32 = _k32()
        h = k32.CreateFileW(
            f"\\\\.\\pipe\\{pipe}", GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0,
            None,
        )  # fmt: skip
        err = ctypes.get_last_error()
        if h != INVALID_HANDLE_VALUE:
            k32.CloseHandle(h)
        assert h == INVALID_HANDLE_VALUE and err == 5, f"admin client not refused ({err})"
        # SYSTEM is admitted (scheduled task as SYSTEM)
        tr = " ".join(_q(x) for x in (py, str(base / "cli.py"), str(res), pipe))
        _win_cmd(["schtasks", "/delete", "/tn", task, "/f"])
        r = _win_cmd(["schtasks", "/create", "/tn", task, "/tr", tr, "/sc", "once",
                      "/st", "23:59", "/ru", "SYSTEM", "/rl", "HIGHEST", "/f"])  # fmt: skip
        assert r.returncode == 0, r.stdout + r.stderr
        try:
            r = _win_cmd(["schtasks", "/run", "/tn", task])
            assert r.returncode == 0, r.stdout + r.stderr
            assert json.loads(_wait_file(res / "system_client.json", 60)) == "ok"
        finally:
            _win_cmd(["schtasks", "/delete", "/tn", task, "/f"])
        assert not (res / "error.json").exists(), (res / "error.json").read_text()
    finally:
        _sc("stop", name, check=False)
        for _ in range(100):  # bounded: up to 20 s for STOPPED (or gone) before the delete
            q = _sc("query", name, check=False).stdout
            if "STOPPED" in q or "RUNNING" not in q and "PENDING" not in q:
                break
            time.sleep(0.2)
        _sc("delete", name, check=False)
        shutil.rmtree(base, ignore_errors=True)
