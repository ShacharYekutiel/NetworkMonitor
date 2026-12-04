"""[infra-S8] S8-03: the POSIX executor (architecture § IT.13.4, IT.13.5).

`run_script()` runs in a **per-run supervisor**: a process of its own (the server forks one per
request; tests use `run_isolated()`), which
1. sets `PR_SET_CHILD_SUBREAPER`, so everything the run spawns re-parents to it, never to the
   runner or to init;
2. opens the script component by component (`listing.open_script`), checks owner / mode /
   size, copies it into a **sealed memfd** (`MFD_ALLOW_SEALING | MFD_EXEC`, not close-on-exec,
   `F_ADD_SEALS` 1033 with WRITE | GROW | SHRINK | SEAL), hashes the memfd and compares it with
   the approved hash; with `custom_scripts_require_sealed_copy` OFF and executable memfds
   blocked (`vm.memfd_noexec = 2`) it hashes the opened descriptor instead (`open_fd`, an
   in-place write after the hash can get in). The path is never re-opened;
3. forks the script: `setsid()`, the run's cgroup when delegated, rlimits (`RLIMIT_DATA`, never
   `RLIMIT_AS`; `RLIMIT_CPU`, `RLIMIT_CORE` 0, `RLIMIT_FSIZE`, `RLIMIT_NPROC` without a pids
   cgroup), stdin / stdout / stderr, a fresh 0700 working directory, the IT.13.5 environment
   allow-list, every other descriptor closed, then `execve("/proc/self/fd/<n>")`. No shell;
4. reads stdout / stderr up to the caps (and keeps draining), writes stdin, and stops at the
   timeout;
5. kills what is left — always, also after a normal end: TERM to every process of the run, the
   grace time (`custom_scripts_kill_grace_s`), then `cgroup.kill` when delegated, and the
   SIGKILL sweep over `/proc/self/task/*/children` (recursively) until no process is left,
   bounded by `custom_scripts_kill_deadline_s`; what is still alive is counted (`survivors`);
6. masks the output (`masking`) and cuts it at the caps visibly.

Every limit comes from the request (the app's settings, IT.13.11); there is no ceiling here.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import json
import os
import resource
import selectors
import shutil
import signal
import stat
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from netmon.scriptrunner.cgroup import Delegation, RunCgroup
from netmon.scriptrunner.listing import (
    CHUNK,
    Refused,
    errno_name,
    hash_fd,
    open_script,
    posix_owner_state,
)
from netmon.scriptrunner.masking import Masker, fit_json, masked_output
from netmon.scriptrunner.protocol import RESPONSE_SLACK_BYTES, RunRequest, refused

PR_SET_PDEATHSIG = 1
PR_SET_CHILD_SUBREAPER = 36
F_ADD_SEALS = getattr(fcntl, "F_ADD_SEALS", 1033)  # not in Python's fcntl on the dev box
F_GET_SEALS = getattr(fcntl, "F_GET_SEALS", 1034)
F_SEAL_SEAL, F_SEAL_SHRINK, F_SEAL_GROW, F_SEAL_WRITE = 1, 2, 4, 8
SEALS = F_SEAL_WRITE | F_SEAL_GROW | F_SEAL_SHRINK | F_SEAL_SEAL
MFD_ALLOW_SEALING = 0x0002
MFD_EXEC = 0x0010  # Linux >= 6.3; older kernels: memfds are executable without it
CHILD_PATH = "/usr/local/bin:/usr/bin:/bin"  # IT.13.5: fixed
MIB = 1 << 20
SEAL_TEST = b"#!/bin/sh\necho sealed-ok\n"

# the sweep's signal function; tests replace it to simulate a process that cannot be killed
_KILL: Callable[[int, int], None] = os.kill
# set by the supervisor's SIGTERM handler (the runner is stopping): the run ends as on a timeout
STOPPING = [False]


def stop_on_sigterm() -> None:
    """In a per-run supervisor: SIGTERM (the runner stopping) ends the run and kills its tree
    instead of killing the supervisor and orphaning the script."""

    def handler(_sig: int, _frame: Any) -> None:
        STOPPING[0] = True

    signal.signal(signal.SIGTERM, handler)


@dataclass(slots=True)
class ExecConfig:
    scripts_dir: Path
    tmp_dir: Path
    cgroup: Delegation | None = None
    own_tasks: int = 2  # the runner's own tasks in the RLIMIT_NPROC budget (server + supervisor)
    state: Any = None  # runstate.RunState: the run record is written before the script starts
    child_path: str = CHILD_PATH
    log: Callable[..., None] = field(default=lambda **_: None)


# --- kernel helpers ----------------------------------------------------------------------------


def set_subreaper() -> bool:
    libc = ctypes.CDLL(None, use_errno=True)
    return libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0


def die_with_parent(expected_parent: int) -> None:
    """PR_SET_PDEATHSIG(SIGKILL), then the getppid() check: a parent that died before the prctl
    is caught too. Called in each forked child (an extra layer, IT.13.5)."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl(PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0)
    if os.getppid() != expected_parent:
        os._exit(1)


def memfd_noexec() -> int:
    try:
        return int(Path("/proc/sys/vm/memfd_noexec").read_text().strip())
    except (OSError, ValueError):
        return 0  # kernels before 6.3 have no such switch


MEMFD_NAME_MAX = 249  # bytes: NAME_MAX (255) less the "memfd:" prefix the kernel adds
ELF_MAGIC = b"\x7fELF"


def memfd_name(path: str) -> str:
    """The memfd's name: the script's file name (the last path component), so /proc/self/exe
    reads `/memfd:<name> (deleted)`. Cut to MEMFD_NAME_MAX bytes on a UTF-8 character
    boundary (a longer name is EINVAL)."""
    name = os.path.basename(path).replace("\0", "") or "script"
    raw = name.encode("utf-8", "surrogateescape")
    if len(raw) <= MEMFD_NAME_MAX:
        return name
    return raw[:MEMFD_NAME_MAX].decode("utf-8", "ignore") or "script"


def sealed_copy(src: int, max_bytes: int, name: str = "script") -> int:
    """A sealed, executable, inheritable memfd named `name` (see memfd_name) holding the file's
    bytes. OSError when the kernel refuses an executable memfd; Refused when the file is over
    `max_bytes`."""
    try:
        m = os.memfd_create(name, MFD_ALLOW_SEALING | MFD_EXEC)
    except OSError as e:
        if e.errno != errno.EINVAL:  # EACCES: vm.memfd_noexec = 2
            raise
        m = os.memfd_create(name, MFD_ALLOW_SEALING)  # kernel < 6.3
    try:
        off = 0
        while True:
            chunk = os.pread(src, CHUNK, off)
            if not chunk:
                break
            off += len(chunk)
            if off > max_bytes:
                raise Refused(
                    "not_runnable", f"larger than {max_bytes} bytes (custom_scripts_max_file_mb)"
                )
            view = memoryview(chunk)
            while view:
                view = view[os.write(m, view) :]
        fcntl.fcntl(m, F_ADD_SEALS, SEALS)
    except BaseException:
        os.close(m)
        raise
    return m


def _alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            return f.read().rsplit(b")", 1)[1].split()[0] != b"Z"
    except (OSError, IndexError):
        return False


def _children_of(pid: int) -> list[int]:
    out: list[int] = []
    try:
        tasks = os.listdir(f"/proc/{pid}/task")
    except OSError:
        return out
    for t in tasks:
        try:
            with open(f"/proc/{pid}/task/{t}/children", "rb") as f:
                out.extend(int(x) for x in f.read().split())
        except (OSError, ValueError):
            pass
    return out


def descendants(root: int | None = None) -> list[int]:
    """Every process below `root` (default: this process), from /proc/<pid>/task/*/children."""
    root = os.getpid() if root is None else root
    out: list[int] = []
    seen = {root}
    stack = [root]
    while stack:
        for k in _children_of(stack.pop()):
            if k not in seen:
                seen.add(k)
                out.append(k)
                stack.append(k)
    return out


def _signal(pid: int, sig: int) -> None:
    try:
        _KILL(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def sweep(
    targets: Callable[[], Iterable[int]],
    kill: Callable[[int], None],
    reap: Callable[[], None],
    alive: Callable[[int], bool],
    deadline_s: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    pause: Callable[[float], None] = time.sleep,
) -> int:
    """SIGKILL every live target, reap, repeat until none is left (a fork racing the sweep is
    caught by the next round), bounded by `deadline_s`. Returns the survivors."""
    end = clock() + deadline_s
    while True:
        live = [p for p in targets() if alive(p)]
        if not live:
            reap()
            if not [p for p in targets() if alive(p)]:
                return 0
            continue
        for p in live:
            kill(p)
        reap()
        if clock() >= end:
            return len([p for p in targets() if alive(p)])
        pause(0.005)


# --- the run -----------------------------------------------------------------------------------


@dataclass(slots=True)
class _Child:
    pid: int
    status: int | None = None
    rusage: Any = None
    ended: float | None = None  # time.monotonic() when the script was reaped

    def reap(self) -> None:
        """Reap every finished child (orphans re-parented to the supervisor included)."""
        while True:
            try:
                pid, status, ru = os.wait4(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return
            if pid == self.pid:
                self.status, self.rusage = status, ru
                self.ended = time.monotonic()


def build_env(req: RunRequest, cfg: ExecConfig) -> dict[str, str]:
    """IT.13.5: the child's environment is exactly this allow-list (never the runner's own)."""
    env = {"PATH": cfg.child_path, "LANG": "C.UTF-8", "TZ": "UTC"}
    env.update(req.env)  # NETMON_ARG_* / NETMON_SECRET_* / ... (names checked by protocol)
    path = cfg.scripts_dir / req.path
    env["NETMON_SCRIPT_PATH"] = str(path)
    env["NETMON_SCRIPT_DIR"] = str(path.parent)
    return env


def _setrlimit(which: int, soft: int, hard: int) -> None:
    cur_soft, cur_hard = resource.getrlimit(which)
    if cur_hard != resource.RLIM_INFINITY:
        hard = min(hard, cur_hard)
    resource.setrlimit(which, (min(soft, hard), hard))


def _child(
    exec_fd: int,
    argv: list[str],
    env: dict[str, str],
    workdir: str,
    stdio: tuple[int, int, int],
    req: RunRequest,
    nproc: int | None,
    cg: RunCgroup | None,
    errw: int,
    go: int,
    supervisor: int,
) -> None:
    """The forked script child: never returns."""
    stage = "pdeathsig"
    try:
        die_with_parent(supervisor)
        stage = "setsid"
        os.setsid()
        if cg is not None:
            stage = "cgroup"
            cg.join_self()
        stage = "signals"
        for sig in signal.valid_signals():
            if sig not in (signal.SIGKILL, signal.SIGSTOP):
                try:
                    signal.signal(sig, signal.SIG_DFL)
                except (OSError, ValueError):
                    pass
        signal.pthread_sigmask(signal.SIG_SETMASK, ())
        stage = "rlimits"
        lim = req.limits
        _setrlimit(resource.RLIMIT_DATA, lim.memory_mb * MIB, lim.memory_mb * MIB)
        _setrlimit(resource.RLIMIT_CPU, lim.cpu_s, lim.cpu_s + 1)  # SIGXCPU, then SIGKILL
        _setrlimit(resource.RLIMIT_CORE, 0, 0)
        _setrlimit(resource.RLIMIT_FSIZE, lim.stdout_max * 16, lim.stdout_max * 16)
        if nproc is not None:
            _setrlimit(resource.RLIMIT_NPROC, nproc, nproc)
        stage = "stdio"
        for target, fd in enumerate(stdio):
            os.dup2(fd, target)
        stage = "cwd"
        os.chdir(workdir)
        os.umask(0o077)
        os.set_inheritable(exec_fd, True)  # a #! interpreter opens /proc/self/fd/<n> after exec
        stage = "record"
        if os.read(go, 1) != b"1":  # the run record is written before the script starts
            os._exit(1)
        keep = sorted({exec_fd, errw})
        os.closerange(3, keep[0])
        os.closerange(keep[0] + 1, keep[1]) if len(keep) > 1 else None
        os.closerange(keep[-1] + 1, os.sysconf("SC_OPEN_MAX"))
        stage = "exec"
        os.execve(f"/proc/self/fd/{exec_fd}", argv, env)
    except BaseException as e:  # noqa: BLE001 - report the stage and errno to the supervisor
        code = getattr(e, "errno", 0) or 0
        try:
            os.write(errw, f"{stage}:{code}".encode())
        except OSError:
            pass
    os._exit(127)


def run_script(req: RunRequest, cfg: ExecConfig) -> dict[str, Any]:
    """One run, in a dedicated process (the per-run supervisor). Returns the `run` response."""
    set_subreaper()
    try:
        fd, chain = open_script(cfg.scripts_dir, req.path, follow=req.follow_symlinks)
    except Refused as r:
        return r.response()
    opened = [fd]
    try:
        st = chain[-1]
        if req.require_admin_owned:
            owner = posix_owner_state(chain)
            if owner:
                return refused("not_runnable", owner[1])
        if not st.st_mode & 0o111:
            return refused("not_runnable", "no execute permission bit")
        max_bytes = req.limits.max_file_bytes
        try:
            exec_fd = sealed_copy(fd, max_bytes, memfd_name(req.path))
            opened.append(exec_fd)
            mode = "sealed_copy"
        except Refused as r:
            return r.response()
        except OSError as e:
            if req.require_sealed_copy:
                return refused(
                    "not_runnable",
                    f"sealed copy unavailable ({errno_name(e)}, vm.memfd_noexec = "
                    f"{memfd_noexec()}); custom_scripts_require_sealed_copy is on",
                )
            exec_fd, mode = fd, "open_fd"
            os.set_inheritable(fd, True)
        hashed = hash_fd(exec_fd, max_bytes)
        if hashed is None:
            return refused(
                "not_runnable", f"larger than {max_bytes} bytes (custom_scripts_max_file_mb)"
            )
        if hashed[0] != req.sha256:
            return refused("script_changed", "the file's hash is not the approved one")
        return _execute(req, cfg, exec_fd, mode)
    finally:
        for f in opened:
            try:
                os.close(f)
            except OSError:
                pass


def _execute(req: RunRequest, cfg: ExecConfig, exec_fd: int, mode: str) -> dict[str, Any]:
    lim = req.limits
    masker = Masker(req.mask)
    workdir = tempfile.mkdtemp(prefix="netmon-run-", dir=cfg.tmp_dir)  # 0700
    cg: RunCgroup | None = None
    if cfg.cgroup is not None:
        cg = RunCgroup(cfg.cgroup, f"run-{req.run_id}", lim.max_processes, lim.memory_mb * MIB)
    nproc = (
        None
        if cg is not None and cg.deleg.pids
        else (lim.max_processes * lim.concurrency + cfg.own_tasks)
    )
    out_r, out_w = os.pipe()
    err_r, err_w = os.pipe()
    errp_r, errp_w = os.pipe()
    go_r, go_w = os.pipe()
    stdin_data = req.stdin.encode("utf-8") if req.stdin is not None else None
    if stdin_data is not None:
        in_r, in_w = os.pipe()
    else:
        in_r, in_w = os.open(os.devnull, os.O_RDONLY | os.O_CLOEXEC), -1
    argv = [os.path.basename(req.path), *req.argv]
    env = build_env(req, cfg)
    start = time.monotonic()
    me = os.getpid()
    pid = os.fork()
    if pid == 0:
        _child(exec_fd, argv, env, workdir, (in_r, out_w, err_w), req, nproc, cg, errp_w, go_r, me)
    for f in (out_w, err_w, errp_w, in_r, go_r):
        os.close(f)
    child = _Child(pid)
    try:
        try:
            _record(req, cfg, pid, cg)
        except OSError as e:  # never run a script without its record
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            return refused("not_runnable", f"the run record could not be written ({errno_name(e)})")
        os.write(go_w, b"1")
        went = time.monotonic()
        os.close(go_w)
        go_w = -1
        failed = os.read(errp_r, 64)  # EOF at a successful execve (close-on-exec)
        os.close(errp_r)
        if failed:
            if in_w >= 0:
                os.close(in_w)
            stage, _, code = failed.decode().partition(":")
            os.waitpid(pid, 0)
            name = errno.errorcode.get(int(code or 0), code)
            return refused("not_runnable", f"the script could not be started ({stage}: {name})")
        result = _supervise(req, child, out_r, err_r, in_w, stdin_data, start)
        killed, survivors = _kill_tree(child, cg, lim.kill_grace_s, lim.kill_deadline_s)
        _drain(result)
        result["survivors"] = survivors
        # after a normal end, what the script left running is a leftover (IT.13.5)
        result["leftover_killed"] = 0 if result["timed_out"] else killed
        duration_ms = int((time.monotonic() - start) * 1000)
        result["sealed_suspect"] = mode == "sealed_copy" and sealed_exec_suspect(
            exec_fd, child, result, went, lim.sealed_suspect_ms
        )
        return _response(req, cg, child, result, masker, duration_ms)
    finally:
        if go_w >= 0:
            os.close(go_w)
        for f in (out_r, err_r):  # in_w is closed by _supervise
            try:
                os.close(f)
            except OSError:
                pass
        if cg is not None:
            cg.remove()
        shutil.rmtree(workdir, onexc=_force_remove)
        cfg.log(
            op="run", path=req.path, sha=req.sha256[:12], exec_mode=mode,
            exit=None if child.status is None else os.waitstatus_to_exitcode(child.status),
        )  # fmt: skip


def sealed_exec_suspect(
    exec_fd: int, child: _Child, result: dict[str, Any], went: float, threshold_ms: int
) -> bool:
    """The `sealed_exec_suspect` hint (IT.13.4): an ELF program run from the sealed copy that
    exited non-zero within `threshold_ms` (custom_scripts_sealed_suspect_ms; 0 = off) of being
    let go, with no stdout. Some programs check their own executable name (/proc/self/exe is
    the memfd) and refuse at once. Only a note: the status is unchanged and there is never a
    fallback to the open-fd mode."""
    if threshold_ms <= 0 or result["timed_out"] or child.status is None or child.ended is None:
        return False
    if os.waitstatus_to_exitcode(child.status) <= 0:  # success, or ended by a signal
        return False
    if result["totals"][result["fds"][0]]:
        return False
    if (child.ended - went) * 1000 > threshold_ms:
        return False
    try:
        return os.pread(exec_fd, 4, 0) == ELF_MAGIC
    except OSError:
        return False


def _record(req: RunRequest, cfg: ExecConfig, pid: int, cg: RunCgroup | None) -> None:
    """The run record (runstate), written before the script is let go."""
    if cfg.state is None:
        return
    from netmon.scriptrunner.runstate import proc_stat

    me = proc_stat(os.getpid())
    st = proc_stat(pid)
    cfg.state.write_record(
        {
            "run_id": req.run_id,
            "supervisor_pid": os.getpid(),
            "supervisor_start": me.start if me else None,
            "sid": pid,  # the script calls setsid(): its pid is its session id
            "script_start": st.start if st else None,
            "cgroup": str(cg.path) if cg is not None else None,
            "kill_grace_s": req.limits.kill_grace_s,
            "kill_deadline_s": req.limits.kill_deadline_s,
            "uid": os.getuid(),
        }
    )


def _force_remove(func: Any, path: str, exc: BaseException) -> None:
    """A script may leave read-only folders in its working directory: make them writable."""
    try:
        os.chmod(os.path.dirname(path), 0o700)
        if os.path.isdir(path) and not os.path.islink(path):
            os.chmod(path, 0o700)
        func(path)
    except OSError:
        pass


def _supervise(
    req: RunRequest,
    child: _Child,
    out_r: int,
    err_r: int,
    in_w: int,
    stdin_data: bytes | None,
    start: float,
) -> dict[str, Any]:
    lim = req.limits
    sel = selectors.DefaultSelector()
    overlap = Masker(req.mask).overlap
    caps = {out_r: lim.stdout_max + overlap, err_r: lim.stderr_max + overlap}
    bufs = {out_r: bytearray(), err_r: bytearray()}
    totals = {out_r: 0, err_r: 0}
    for f in (out_r, err_r):
        os.set_blocking(f, False)
        sel.register(f, selectors.EVENT_READ)
    pending = memoryview(stdin_data or b"")
    if in_w >= 0:
        os.set_blocking(in_w, False)
        if pending:
            sel.register(in_w, selectors.EVENT_WRITE)
        else:
            os.close(in_w)
    deadline = start + lim.timeout_s
    timed_out = False
    reading = {out_r, err_r}
    while True:
        child.reap()
        if child.status is not None and not reading:
            break
        now = time.monotonic()
        if now >= deadline or STOPPING[0]:
            timed_out = True
            break
        for key, _ in sel.select(timeout=min(0.05, deadline - now)):
            f = key.fd
            if f == in_w:
                try:
                    pending = pending[os.write(f, pending[:65536]) :]
                except BlockingIOError:
                    continue
                except OSError:  # EPIPE: the script does not read its stdin
                    pending = memoryview(b"")
                if not pending:
                    sel.unregister(f)
                    os.close(f)
                continue
            try:
                data = os.read(f, 65536)
            except BlockingIOError:
                continue
            if not data:
                sel.unregister(f)
                reading.discard(f)
                continue
            totals[f] += len(data)
            room = caps[f] - len(bufs[f])
            if room > 0:
                bufs[f] += data[:room]
    sel.close()
    if in_w >= 0 and pending:
        os.close(in_w)  # still open (timeout before stdin was written): close it once, here
    return {
        "timed_out": timed_out,
        "bufs": bufs,
        "totals": totals,
        "caps": caps,
        "fds": (out_r, err_r),
    }


def _drain(result: dict[str, Any]) -> None:
    """After the kill: read what is still buffered in the pipes (writers are gone)."""
    out_r, err_r = result["fds"]
    for f in (out_r, err_r):
        while True:
            try:
                data = os.read(f, 65536)
            except (BlockingIOError, OSError):
                break
            if not data:
                break
            result["totals"][f] += len(data)
            room = result["caps"][f] - len(result["bufs"][f])
            if room > 0:
                result["bufs"][f] += data[:room]


def _kill_tree(
    child: _Child, cg: RunCgroup | None, grace_s: float, deadline_s: float
) -> tuple[int, int]:
    """TERM everything of the run, wait the grace time, then cgroup.kill (delegated) and the
    SIGKILL sweep. Returns (processes that were alive and stopped, processes still alive at
    the deadline)."""
    seen: set[int] = set()

    def targets() -> list[int]:
        found = set(descendants())
        if cg is not None:
            found.update(cg.procs())
        live = sorted(p for p in found if _alive(p))
        seen.update(live)
        return sorted(found)

    first = [p for p in targets() if _alive(p)]
    if not first:
        child.reap()
        return 0, 0
    for p in first:
        _signal(p, signal.SIGTERM)
    end = time.monotonic() + grace_s
    while time.monotonic() < end:
        child.reap()
        if not [p for p in targets() if _alive(p)]:
            break
        time.sleep(0.01)
    if cg is not None:
        try:
            cg.kill()
        except OSError:
            pass
    survivors = sweep(
        targets,
        lambda p: _signal(p, signal.SIGKILL),
        child.reap,
        _alive,
        deadline_s,
    )
    return len(seen) - survivors, survivors


def _response(
    req: RunRequest,
    cg: RunCgroup | None,
    child: _Child,
    result: dict[str, Any],
    masker: Masker,
    duration_ms: int,
) -> dict[str, Any]:
    lim = req.limits
    out_r, err_r = result["fds"]
    stdout, so_cut = masked_output(
        bytes(result["bufs"][out_r]), result["totals"][out_r], lim.stdout_max, masker
    )
    stderr, se_cut = masked_output(
        bytes(result["bufs"][err_r]), result["totals"][err_r], lim.stderr_max, masker
    )
    stdout, so_fit = fit_json(stdout, lim.stdout_max + RESPONSE_SLACK_BYTES // 4)
    stderr, se_fit = fit_json(stderr, lim.stderr_max + RESPONSE_SLACK_BYTES // 4)
    exit_code = sig = None
    if child.status is not None:
        code = os.waitstatus_to_exitcode(child.status)
        exit_code, sig = (code, None) if code >= 0 else (None, -code)
    killed = None
    if result["timed_out"]:
        killed = "timeout"
    elif sig is not None:
        cpu = 0.0
        if child.rusage is not None:
            cpu = child.rusage.ru_utime + child.rusage.ru_stime
        if sig == signal.SIGXCPU or (sig == signal.SIGKILL and cpu >= lim.cpu_s):
            killed = "cpu"
        elif cg is not None and cg.oom_killed():
            killed = "memory"
        elif cg is not None and cg.pids_hit():
            killed = "processes"
    survivors = result.get("survivors", 0)
    leftover = result.get("leftover_killed", 0)
    notes = []
    if leftover:
        notes.append({"code": "leftover_killed", "n": leftover, "run_id": req.run_id})
    if survivors:
        notes.append({"code": "survivors", "n": survivors, "run_id": req.run_id})
    if result.get("sealed_suspect"):
        notes.append({"code": "sealed_exec_suspect", "n": 1, "run_id": req.run_id})
    return {
        "result": "ran",
        "run_id": req.run_id,
        "exit_code": exit_code,
        "signal": sig,
        "timed_out": result["timed_out"],
        "killed_reason": killed,
        "survivors": survivors,
        "leftover_killed": leftover,
        "orphans_killed": 0,
        "supervisor_signal": None,  # the supervisor itself delivered this reply
        "notes": notes,
        "duration_ms": duration_ms,
        "stdout": stdout,
        "stdout_truncated": so_cut or so_fit,
        "stderr": stderr,
        "stderr_truncated": se_cut or se_fit,
    }


# --- helpers for hello and tests ---------------------------------------------------------------


def run_isolated(req: RunRequest, cfg: ExecConfig) -> dict[str, Any]:
    """`run_script` in a fresh child process (the supervisor), as the server does per request,
    so the caller never becomes a subreaper. Returns the response."""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the child
        os.close(r)
        try:
            out = run_script(req, cfg)
        except BaseException as e:  # noqa: BLE001
            out = {"error": "internal", "detail": type(e).__name__}
        if cfg.state is not None:  # the record goes once the reply is out (here: returned)
            cfg.state.remove_record(req.run_id)
        data = json.dumps(out).encode()
        view = memoryview(data)
        while view:
            view = view[os.write(w, view) :]
        os._exit(0)
    os.close(w)
    chunks = []
    while True:
        chunk = os.read(r, 1 << 16)
        if not chunk:
            break
        chunks.append(chunk)
    os.close(r)
    os.waitpid(pid, 0)
    return json.loads(b"".join(chunks) or b'{"error": "internal", "detail": "no answer"}')


def sealed_copy_available(timeout_s: float = 5.0) -> tuple[bool, str]:
    """IT.13.4 / IT.13.9: `vm.memfd_noexec` is not 2 and one sealed `#!/bin/sh` test script runs
    through `/proc/self/fd/<memfd>`. Returns (available, detail)."""
    if memfd_noexec() == 2:
        return False, "vm.memfd_noexec = 2"
    try:
        src_r, src_w = os.pipe()  # the test script's bytes come from memory, not from a file
        os.write(src_w, SEAL_TEST)
        os.close(src_w)
        m = os.memfd_create("netmon-sealtest", MFD_ALLOW_SEALING | MFD_EXEC)
    except OSError as e:
        if e.errno == errno.EINVAL:
            m = os.memfd_create("netmon-sealtest", MFD_ALLOW_SEALING)
        else:
            return False, f"memfd_create: {errno_name(e)}"
    try:
        os.write(m, os.read(src_r, 4096))
        os.close(src_r)
        fcntl.fcntl(m, F_ADD_SEALS, SEALS)
        out_r, out_w = os.pipe()
        pid = os.fork()
        if pid == 0:  # pragma: no cover - child
            try:
                os.dup2(out_w, 1)
                os.set_inheritable(m, True)
                os.execve(f"/proc/self/fd/{m}", ["sealtest"], {"PATH": CHILD_PATH})
            finally:
                os._exit(127)
        os.close(out_w)
        os.set_blocking(out_r, False)
        data = b""
        end = time.monotonic() + timeout_s
        status = None
        while time.monotonic() < end:
            try:
                chunk = os.read(out_r, 256)
                if chunk:
                    data += chunk
            except BlockingIOError:
                pass
            done, st = os.waitpid(pid, os.WNOHANG)
            if done:
                status = st
                break
            time.sleep(0.01)
        if status is None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            return False, "the sealed test script did not finish"
        try:
            data += os.read(out_r, 256)
        except BlockingIOError:
            pass
        os.close(out_r)
        ok = os.waitstatus_to_exitcode(status) == 0 and data.strip() == b"sealed-ok"
        return ok, "" if ok else "the sealed test script did not run"
    except OSError as e:
        return False, f"sealed exec: {errno_name(e)}"
    finally:
        os.close(m)


def is_regular_executable(st: os.stat_result) -> bool:
    return stat.S_ISREG(st.st_mode) and bool(st.st_mode & 0o111)
