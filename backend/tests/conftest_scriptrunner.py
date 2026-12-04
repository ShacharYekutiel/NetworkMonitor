"""[infra-S8] Helpers for the script-runner tests (S8-02 / S8-03): fixture trees, run requests,
throwaway UIDs, and a real runner process started as a separate UID.

Running the runner as another UID needs root (the dev box). There the runner gets a throwaway
numeric UID (no /etc/passwd entry; `setuid` takes any number), as DevOps did in the S8-D1 spikes
(b5f1cd3). The runner's package is copied into a world-readable folder (the test venv lives under
/root), and it runs on a system Python 3 it can execute: it is standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from netmon.scriptrunner.protocol import parse_request

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
FIXTURES = REPO / "tests" / "sim" / "scripts"
PACKAGE = BACKEND / "netmon" / "scriptrunner"
LINUX = sys.platform.startswith("linux")
WINDOWS = sys.platform == "win32"
IS_ROOT = LINUX and os.geteuid() == 0
MIB = 1 << 20

needs_linux = pytest.mark.skipif(not LINUX, reason="POSIX runner: Linux only")
needs_root = pytest.mark.skipif(
    not IS_ROOT,
    reason="needs root to run the runner and the app as two other UIDs (dev box); "
    "CI's isolation job S8-D5 covers it in Docker",
)
needs_windows = pytest.mark.skipif(
    not WINDOWS, reason="Windows runner behaviour: run by the Windows CI job S8-D6"
)


def limits(**over: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "timeout_s": 10,
        "stdout_max": 65536,
        "stderr_max": 8192,
        "cpu_s": 30,
        "memory_mb": 512,
        "max_processes": 64,
        "concurrency": 4,
        "kill_grace_s": 0.3,
        "kill_deadline_s": 5,
        "max_file_bytes": 64 * MIB,
    }
    out.update(over)
    return out


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_obj(root: Path, rel: str, **kw: Any) -> dict[str, Any]:
    """A `run` request object (protocol 1) for `root/rel`, with its current hash."""
    obj: dict[str, Any] = {
        "protocol": 1,
        "op": "run",
        "run_id": kw.pop("run_id", None) or uuid.uuid4().hex,
        "path": rel,
        "sha256": kw.pop("sha256", None) or sha256_of(root / rel),
        "argv": kw.pop("argv", []),
        "env": kw.pop("env", {}),
        "stdin": kw.pop("stdin", None),
        "limits": limits(**kw.pop("limits", {})),
        "mask": kw.pop("mask", []),
        "require_admin_owned": kw.pop("require_admin_owned", IS_ROOT),
    }
    obj.update(kw)
    return obj


def run_req(root: Path, rel: str, **kw: Any):  # noqa: ANN201
    return parse_request(run_obj(root, rel, **kw))


def write_exec(path: Path, text: str | bytes, mode: int = 0o755) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, str):
        text = text.encode()
    path.write_bytes(text)
    path.chmod(mode)
    return path


def scripts_tree(base: Path, names: list[str] | None = None) -> Path:
    """A scripts directory with copies of the S8-Q0 fixtures: 0755 folders, 0755 files, owned
    by the test user (root on the dev box: admin-owned as IT.13.4 requires)."""
    root = base / "scripts"
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o755)
    for p in sorted(FIXTURES.iterdir()):
        if names is None or p.name in names:
            shutil.copy2(p, root / p.name)
            (root / p.name).chmod(0o755)
    return root


def world_dir(prefix: str) -> Path:
    """A 0755 folder under /tmp (short path: sun_path holds 108 bytes; pytest's tmp_path is
    root-only 0700, so a runner UID could not traverse it)."""
    d = Path(tempfile.mkdtemp(prefix=prefix, dir="/tmp"))
    d.chmod(0o755)
    return d


def alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            return f.read().rsplit(b")", 1)[1].split()[0] != b"Z"
    except (OSError, IndexError):
        return False


def runs_from(pid: int, scripts: Path) -> bool:
    """True when `pid` is a process of a run from `scripts` (a per-test temp folder): every run
    process inherits NETMON_SCRIPT_PATH, so its environment names that folder."""
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            env = f.read()
    except OSError:
        return False
    return any(
        f"NETMON_SCRIPT_PATH={d}/".encode() in env
        for d in {str(scripts), os.path.realpath(scripts)}
    )


def _proc_children(pid: int) -> list[int]:
    out: list[int] = []
    try:
        for t in os.listdir(f"/proc/{pid}/task"):
            with open(f"/proc/{pid}/task/{t}/children") as f:
                out += [int(x) for x in f.read().split()]
    except (OSError, ValueError):
        pass
    return out


def _state_and_session(pid: int) -> tuple[str, int] | None:
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            rest = f.read().rsplit(b")", 1)[1].split()
        return rest[0].decode(), int(rest[3])  # fields 3 (state) and 6 (session)
    except (OSError, IndexError, ValueError):
        return None


def term_ignoring_settled(supervisor: int) -> list[int] | None:
    """[script, grandchild] of a term_ignoring.py run under `supervisor`, once the grandchild is
    past its handshake: in its own session and asleep. Before that, a test that kills the
    supervisor or the server races the fixture: PDEATHSIG ends the script, the grandchild's
    write to the ready pipe then fails (EPIPE) and it exits on its own, so nothing is left for
    the sweep under test (seen as orphans_killed 0 / no uid_sweep)."""
    kids = _proc_children(supervisor)
    if len(kids) != 1:
        return None
    script = kids[0]
    grand = _proc_children(script)
    if len(grand) != 1:
        return None
    st = _state_and_session(grand[0])
    if st is None or st != ("S", grand[0]):
        return None
    return [script, grand[0]]


def force_kill(*pids: int, scripts: Path | None = None) -> None:
    """SIGKILL what a test left behind. Pids read from a run's output or found earlier may have
    ended and been reused by another test's process (pid_max is 32768 here, and other test runs
    share the box): with `scripts`, only a process of a run from that folder is killed. Without
    it, only for pids that cannot be reused yet (an unreaped Popen child) or found just now."""
    folder = None if scripts is None else Path(scripts)  # TypeError for anything but a path
    for pid in pids:
        if folder is not None and not runs_from(pid, folder):
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def unused_uid(start: int = 0, avoid: set[int] | None = None) -> int:
    """A throwaway UID no process runs as: random in a wide range, so two test runs in parallel
    (two worktrees on one box) never pick the same one (a fixed start did: each run then saw
    the other's processes and shared its RLIMIT_NPROC budget). `start` is kept for callers."""
    import secrets

    used = set(avoid or ())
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


def wait_for(pred, timeout: float = 15.0, step: float = 0.02):  # noqa: ANN001, ANN201
    """A bounded wait (no fixed sleeps in the tests): the first truthy value of `pred()`."""
    end = time.monotonic() + timeout
    while True:
        got = pred()
        if got or time.monotonic() >= end:
            return got
        time.sleep(step)


def as_uid(uid: int):  # noqa: ANN201
    def pre() -> None:
        os.setgroups([])
        os.setgid(uid)
        os.setuid(uid)

    return pre


def python_for(uid: int) -> str:
    """A Python 3.12+ interpreter `uid` can execute (the test venv may live under /root)."""
    for exe in (sys.executable, "/usr/bin/python3", "/usr/local/bin/python3"):
        try:
            r = subprocess.run(
                [exe, "-I", "-c", "import sys; assert sys.version_info >= (3, 12)"],
                preexec_fn=as_uid(uid),
                cwd="/",
                check=False,
                capture_output=True,
            )
        except OSError:
            continue
        if r.returncode == 0:
            return exe
    pytest.skip(f"no Python >= 3.12 executable by UID {uid}")


def package_copy() -> Path:
    """The runner package copied to a world-readable folder (netmon/__init__.py is trivial)."""
    d = world_dir("nm-pkg-")
    (d / "netmon" / "scriptrunner").mkdir(parents=True)
    shutil.copy2(BACKEND / "netmon" / "__init__.py", d / "netmon" / "__init__.py")
    for p in PACKAGE.glob("*.py"):
        shutil.copy2(p, d / "netmon" / "scriptrunner" / p.name)
    for p in d.rglob("*"):
        p.chmod(0o755 if p.is_dir() else 0o644)
    return d


CLIENT = r"""
import json, socket, struct, sys
req = sys.stdin.buffer.read()
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(float(sys.argv[2]))
s.connect(sys.argv[1])
s.sendall(struct.pack(">I", len(req)) + req)
head = b""
try:
    while len(head) < 4:
        c = s.recv(4 - len(head))
        if not c:
            break
        head += c
except OSError:
    head = b""
if len(head) < 4:
    print("NOANSWER")
    sys.exit(0)
(n,) = struct.unpack(">I", head)
body = b""
while len(body) < n:
    c = s.recv(min(65536, n - len(body)))
    if not c:
        break
    body += c
sys.stdout.write(body.decode())
"""


# cgroup mode (kill_mode "cgroup"): the runner in its own mount namespace with cgroup2 mounted
# privately and a delegated subtree chowned to the runner UID, as systemd's Delegate=yes gives
# it. The cgroup hierarchy itself is global: the wrapper removes its subtree when the runner ends.
# uid_dedicated (IT.13.5): the runner's account comes from a test passwd file bind-mounted over
# /etc/passwd inside the runner's own mount namespace (the shared box's /etc/passwd is never
# touched); the installer marker is a root-owned file passed with --identity-file.
IDENTITY_WRAPPER = r"""
mount --bind "$NM_PASSWD" /etc/passwd || exit 78
if [ -n "$NM_UID" ]; then
  exec setpriv --reuid="$NM_UID" --regid="$NM_UID" --clear-groups -- "$@"
fi
exec "$@"
"""

CGROUP_WRAPPER = r"""
mount --bind "$NM_PASSWD" /etc/passwd || exit 78
mount -t cgroup2 none "$NM_MNT" || exit 77
D="$NM_MNT/$NM_DELEG"
mkdir -p "$D"
chown "$NM_UID:$NM_UID" "$D" "$D/cgroup.procs" "$D/cgroup.subtree_control" "$D/cgroup.threads"
echo $$ > "$D/cgroup.procs"
setpriv --reuid="$NM_UID" --regid="$NM_UID" --clear-groups -- "$@" &
child=$!
trap 'kill -TERM $child 2>/dev/null' TERM INT
wait $child
wait $child
echo $$ > "$NM_MNT/cgroup.procs"
for d in "$D"/*/; do [ -d "$d" ] && rmdir "$d" 2>/dev/null; done
rmdir "$D" 2>/dev/null
exit 0
"""

CGROUP_CLEANUP = r"""
mount -t cgroup2 none "$NM_MNT" || exit 0
D="$NM_MNT/$NM_DELEG"
[ -d "$D" ] || exit 0
for d in "$D"/*/; do [ -d "$d" ] && { echo 1 > "$d/cgroup.kill"; sleep 0.2; rmdir "$d"; }; done
rmdir "$D"
exit 0
"""


def cgroup_mode_available() -> bool:
    if not IS_ROOT or not shutil.which("unshare") or not shutil.which("setpriv"):
        return False
    d = tempfile.mkdtemp(prefix="nm-cgp-", dir="/tmp")
    try:
        r = subprocess.run(
            ["unshare", "-m", "sh", "-c", f"mount -t cgroup2 none {d} && test -e {d}/cgroup.procs"],
            capture_output=True,
            check=False,
        )
        return r.returncode == 0
    finally:
        os.rmdir(d)


@dataclass
class Runner:
    proc: subprocess.Popen[bytes]
    socket: Path
    scripts: Path
    uid: int
    app_uid: int
    python: str
    log_path: Path
    restart_fn: Callable[[], subprocess.Popen[bytes]] | None = None
    wrapped: bool = False
    state_dir: Path = Path("/nonexistent")

    def server_pid(self) -> int:
        """The runner's own process (under a wrapper: its child with the runner UID)."""
        if not self.wrapped:
            return self.proc.pid
        end = time.monotonic() + 10
        while time.monotonic() < end:
            for p in os.listdir("/proc"):
                if p.isdigit():
                    try:
                        ppid = int(Path(f"/proc/{p}/stat").read_text().rsplit(")", 1)[1].split()[1])
                        if ppid == self.proc.pid and os.stat(f"/proc/{p}").st_uid == self.uid:
                            return int(p)
                    except (OSError, IndexError, ValueError):
                        pass
            time.sleep(0.02)
        raise AssertionError("runner process not found")

    def restart(self) -> None:
        """SIGKILL the runner (no clean stop), wait for it, start it again with the same UID,
        socket, state directory and scripts."""
        pid = self.server_pid()
        os.kill(pid, signal.SIGKILL)
        self.proc.wait(30)
        assert self.restart_fn is not None
        self.proc = self.restart_fn()
        self.wait_ready()

    def wait_ready(self) -> None:
        end = time.monotonic() + 15
        while True:
            if self.socket.exists() and self.call({"protocol": 2, "op": "hello"}, timeout=5):
                return
            if self.proc.poll() is not None or time.monotonic() > end:
                raise AssertionError(f"runner did not start: {self.log()}")
            time.sleep(0.05)

    def call(
        self, obj: dict[str, Any] | bytes, *, as_uid_: int | None = None, timeout: float = 60
    ) -> Any:
        """One request as the app (or `as_uid_`); the decoded response, or None (no answer)."""
        uid = self.app_uid if as_uid_ is None else as_uid_
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        r = subprocess.run(
            [self.python, "-I", "-c", CLIENT, str(self.socket), str(timeout)],
            input=data,
            capture_output=True,
            preexec_fn=as_uid(uid),
            cwd="/",
            timeout=timeout + 10,
            check=False,
        )
        out = r.stdout.decode().strip()
        if out == "NOANSWER" or not out:
            return None
        return json.loads(out)

    def log(self) -> str:
        return self.log_path.read_text(errors="replace")


@contextmanager
def start_runner(
    scripts: Path,
    *,
    extra_env: dict[str, str] | None = None,
    client_uid: int | None = None,
    wrap: list[str] | None = None,
    cgroup: str | None = None,
    cgroup_mode: bool = False,
    identity: str = "dedicated",
    as_root: bool = False,
    uid: int | None = None,
) -> Iterator[Runner]:
    """The runner as a throwaway UID on a socket in a fresh 0755 folder (root only). With
    `cgroup_mode` it runs in a private cgroup2 mount with a delegated subtree (kill_mode
    "cgroup"). `identity`: "dedicated" (its own nologin account and the marker naming it),
    "no_marker", "login_shell", "wrong_marker", "db_uid" (NETMON_RUNNER_DB_UID = its UID), or
    "none" (no passwd entry). `as_root`: the runner as UID 0. A caller's `wrap` gets no
    identity set-up."""
    if cgroup_mode and not cgroup_mode_available():
        pytest.skip("cgroup mode needs root, unshare(1), setpriv(1) and a cgroup2 mount")
    if not IS_ROOT:
        pytest.skip("needs root to start the runner as a separate UID")
    runner_uid = uid if uid is not None else unused_uid(41000)
    app_uid = unused_uid(42000, {runner_uid})
    py = python_for(runner_uid)
    pkg = package_copy()
    # wrapped in `unshare -U` the runner is host root mapped to another UID: it owns host-root files
    owner = 0 if wrap and not cgroup_mode else runner_uid
    sock_dir = world_dir("nm-sock-")
    os.chown(sock_dir, owner, owner)
    run_tmp = Path(tempfile.mkdtemp(prefix="nm-rtmp-", dir="/tmp"))
    os.chown(run_tmp, owner, owner)
    state_dir = Path(tempfile.mkdtemp(prefix="nm-state-", dir="/tmp"))
    os.chown(state_dir, owner, owner)
    if as_root:
        for d in (sock_dir, run_tmp, state_dir):
            os.chown(d, 0, 0)
    account = f"nm-runner-{runner_uid}"
    id_dir = world_dir("nm-id-")
    marker = id_dir / "script-runner.identity"
    if identity != "no_marker":
        marker.write_text(("someone-else" if identity == "wrong_marker" else account) + "\n")
        marker.chmod(0o644)
    shell = "/bin/bash" if identity == "login_shell" else "/usr/sbin/nologin"
    passwd = id_dir / "passwd"
    real = Path("/etc/passwd").read_text()
    entry = (
        f"{account}:x:{runner_uid}:{runner_uid}:NetworkMonitor test runner:/nonexistent:{shell}\n"
    )
    passwd.write_text(real + ("" if identity == "none" else entry))
    passwd.chmod(0o644)
    id_env = {"NM_PASSWD": str(passwd), "NM_UID": "" if as_root else str(runner_uid)}
    if identity == "db_uid":
        extra_env = {**(extra_env or {}), "NETMON_RUNNER_DB_UID": str(runner_uid)}
    sock = sock_dir / "runner.sock"
    log_path = sock_dir.parent / f"{sock_dir.name}.log"
    args = [
        "--scripts-dir", str(scripts), "--socket", str(sock),
        "--client-uid", str(app_uid if client_uid is None else client_uid),
        "--tmp-dir", str(run_tmp), "--state-dir", str(state_dir),
        "--identity-file", str(marker), "--kill-grace", "0.3", "--kill-deadline", "5",
    ]  # fmt: skip
    cg_env: dict[str, str] = {}
    mnt = None
    if cgroup_mode:
        mnt = Path(tempfile.mkdtemp(prefix="nm-cgm-", dir="/tmp"))
        cg_env = {
            "NM_MNT": str(mnt),
            "NM_DELEG": f"netmon-test-{uuid.uuid4().hex[:12]}",
            "NM_UID": str(runner_uid),
        }
        cgroup = f"{mnt}/{cg_env['NM_DELEG']}"
        wrap = ["unshare", "-m", "sh", "-c", CGROUP_WRAPPER, "sh"]
        cg_env.update(id_env)
    elif wrap is None:
        wrap = ["unshare", "-m", "sh", "-c", IDENTITY_WRAPPER, "sh"]
        cg_env.update(id_env)
    if cgroup:
        args += ["--cgroup", cgroup]
    code = (
        f"import sys; sys.path.insert(0, {str(pkg)!r}); "
        "from netmon.scriptrunner.server import main; "
        f"sys.exit(main({args!r}))"
    )
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", **(extra_env or {})}
    cmd = [*(wrap or []), py, "-I", "-B", "-c", code]

    def launch() -> subprocess.Popen[bytes]:
        with open(log_path, "ab") as logf:
            return subprocess.Popen(
                cmd,
                env={**env, **cg_env},
                stdout=logf,
                stderr=logf,
                preexec_fn=None,
                cwd="/",
            )

    runner = Runner(
        launch(),
        sock,
        scripts,
        0 if as_root else runner_uid,
        app_uid,
        py,
        log_path,
        launch,
        wrapped=cgroup_mode,
        state_dir=state_dir,
    )
    try:
        end = time.monotonic() + 15
        while not sock.exists():
            if runner.proc.poll() is not None or time.monotonic() > end:
                raise AssertionError(f"runner did not start: {runner.log()}")
            time.sleep(0.02)
        yield runner
    finally:
        runner.proc.send_signal(signal.SIGTERM)
        try:
            runner.proc.wait(20)
        except subprocess.TimeoutExpired:
            runner.proc.kill()
            runner.proc.wait()
        shutil.rmtree(id_dir, ignore_errors=True)
        if mnt is not None:
            subprocess.run(
                ["unshare", "-m", "sh", "-c", CGROUP_CLEANUP],
                env={**os.environ, **cg_env},
                capture_output=True,
                check=False,
            )
            os.rmdir(mnt)
        shutil.rmtree(pkg, ignore_errors=True)
        shutil.rmtree(sock_dir, ignore_errors=True)
        shutil.rmtree(run_tmp, ignore_errors=True)
        shutil.rmtree(state_dir, ignore_errors=True)
        log_path.unlink(missing_ok=True)
