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
from collections.abc import Iterator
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


def force_kill(*pids: int) -> None:
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def unused_uid(start: int, avoid: set[int] | None = None) -> int:
    used = set(avoid or ())
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                used.add(os.stat(f"/proc/{p}").st_uid)
            except OSError:
                pass
    uid = start
    while uid in used:
        uid += 1
    return uid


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


@dataclass
class Runner:
    proc: subprocess.Popen[bytes]
    socket: Path
    scripts: Path
    uid: int
    app_uid: int
    python: str
    log_path: Path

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
) -> Iterator[Runner]:
    """The runner as a throwaway UID on a socket in a fresh 0755 folder (root only)."""
    if not IS_ROOT:
        pytest.skip("needs root to start the runner as a separate UID")
    runner_uid = unused_uid(41000)
    app_uid = unused_uid(42000, {runner_uid})
    py = python_for(runner_uid)
    pkg = package_copy()
    # wrapped in `unshare -U` the runner is host root mapped to another UID: it owns host-root files
    owner = 0 if wrap else runner_uid
    sock_dir = world_dir("nm-sock-")
    os.chown(sock_dir, owner, owner)
    run_tmp = Path(tempfile.mkdtemp(prefix="nm-rtmp-", dir="/tmp"))
    os.chown(run_tmp, owner, owner)
    sock = sock_dir / "runner.sock"
    log_path = sock_dir.parent / f"{sock_dir.name}.log"
    args = [
        "--scripts-dir", str(scripts), "--socket", str(sock),
        "--client-uid", str(app_uid if client_uid is None else client_uid),
        "--tmp-dir", str(run_tmp),
    ]  # fmt: skip
    if cgroup:
        args += ["--cgroup", cgroup]
    code = (
        f"import sys; sys.path.insert(0, {str(pkg)!r}); "
        "from netmon.scriptrunner.server import main; "
        f"sys.exit(main({args!r}))"
    )
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", **(extra_env or {})}
    cmd = [*(wrap or []), py, "-I", "-B", "-c", code]
    with open(log_path, "wb") as logf:
        proc = subprocess.Popen(
            cmd,
            env=env,
            stdout=logf,
            stderr=logf,
            preexec_fn=None if wrap else as_uid(runner_uid),
            cwd="/",
        )
    runner = Runner(proc, sock, scripts, runner_uid, app_uid, py, log_path)
    try:
        end = time.monotonic() + 15
        while not sock.exists():
            if proc.poll() is not None or time.monotonic() > end:
                raise AssertionError(f"runner did not start: {runner.log()}")
            time.sleep(0.02)
        yield runner
    finally:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        shutil.rmtree(pkg, ignore_errors=True)
        shutil.rmtree(sock_dir, ignore_errors=True)
        shutil.rmtree(run_tmp, ignore_errors=True)
        log_path.unlink(missing_ok=True)
