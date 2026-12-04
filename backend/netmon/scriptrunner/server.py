"""[infra-S8] S8-02: the runner's server (architecture § IT.13.2, IT.13.3).

POSIX: a Unix socket (or the one systemd passes, `LISTEN_FDS`). The accept loop is
single-threaded; each request is read and checked in it, then handled in a **forked process of
its own** (for `run` that process is the per-run supervisor), so `fork`/`execve` never happen in
a threaded process and runs never share a subreaper. The loop answers `busy` when a `run`
arrives while `limits.concurrency` runs are open (a second line of defence; the app's semaphore
is the first). Peer check before anything is read: `SO_PEERCRED` must be the app's UID
(`NETMON_RUNNER_CLIENT_UID`), never 0, 65534 or the runner's own; a refused peer gets no
answer, only a log line.

Supervisor death (IT.13.5, every layer): the server is a subreaper itself and keeps each
`run` connection until the supervisor ends. A supervisor that ends without delivering its reply
(a signal, or a non-zero exit) triggers `cgroup.kill` of its run's cgroup and the orphan sweep
(TERM, `kill_grace_s`, then SIGKILL over every server child that is not a live handler, until
none is left, bounded by `kill_deadline_s`); the server then answers `killed_reason:
"supervisor_lost"` with `orphans_killed` and the note `orphans_swept`. Each forked handler has
PR_SET_PDEATHSIG(SIGKILL) towards the server. At start, before accepting, run records left by an
earlier server are swept (`runstate`) and kept as `lost_runs` until a `hello` delivers them.

Windows: a named pipe whose DACL admits SYSTEM and Administrators (the app runs as LocalSystem)
plus `NETMON_RUNNER_CLIENT_SID`; the client's token SID is checked again per connection; one
thread per connection. Tested by the Windows CI job S8-D6.

Configuration comes only from the runner's own environment (IT.13.5: never an app secret) or
the command line: `NETMON_SCRIPTS_DIR`, `NETMON_SCRIPT_RUNNER_SOCKET`,
`NETMON_RUNNER_CLIENT_UID` / `_SID`, optional `NETMON_RUNNER_CGROUP` (a delegated cgroup v2
directory) and `NETMON_RUNNER_TMP` (the private temp directory for the runs).

Log (stderr): op, path, first 12 hex of the hash, duration, exit code, refusals, peer refusals.
Never argv, env, stdin, mask, stdout or stderr.
"""

from __future__ import annotations

import argparse
import os
import selectors
import signal
import socket
import stat
import struct
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from netmon.scriptrunner import listing
from netmon.scriptrunner.protocol import (
    MAX_REQUEST_BYTES,
    BadRequest,
    HelloRequest,
    ListRequest,
    ProtocolError,
    ReadRequest,
    RunRequest,
    encode_frame,
    error,
    parse_request,
    read_frame,
    refused,
    runner_peer_refusal,
)
from netmon.scriptrunner.selftest import Modes, hello

WINDOWS = sys.platform == "win32"
UCRED = struct.Struct("3i")  # struct ucred {pid_t pid; uid_t uid; gid_t gid;}
DEFAULT_SOCKET = r"\\.\pipe\netmon-script-runner" if WINDOWS else "/run/netmon-runner/runner.sock"
DEFAULT_SCRIPTS = (
    os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "NetworkMonitor", "scripts")
    if WINDOWS
    else "/etc/netmon/scripts"
)


def log(**fields: Any) -> None:
    """One line on stderr; values are reduced to one token (no spaces or line breaks)."""
    parts = []
    for k, v in fields.items():
        text = "-" if v is None else str(v)
        parts.append(
            f"{k}={''.join(c if c.isprintable() and not c.isspace() else '_' for c in text)[:200]}"
        )
    try:
        sys.stderr.write("netmon-script-runner: " + " ".join(parts) + "\n")
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


@dataclass(slots=True)
class ServerConfig:
    scripts_dir: Path
    socket_path: str
    client_uid: int | None
    client_sid: str | None
    tmp_dir: Path
    cgroup_dir: str | None
    request_timeout_s: float = 30.0
    state_dir: Path | None = None  # IT.13.5: run records and lost_runs (runner identity only)
    identity_file: str = ""  # the installer marker (uid_dedicated)
    db_uid: int | None = None  # NETMON_RUNNER_DB_UID
    kill_grace_s: float = 2.0  # the UID sweep at start (defaults of the IT.13.11 settings)
    kill_deadline_s: float = 10.0


def config_from(argv: list[str], environ: dict[str, str]) -> ServerConfig:
    p = argparse.ArgumentParser(
        prog="netmon script-runner", description="NetworkMonitor script runner"
    )
    p.add_argument("--scripts-dir", default=environ.get("NETMON_SCRIPTS_DIR", DEFAULT_SCRIPTS))
    p.add_argument("--socket", default=environ.get("NETMON_SCRIPT_RUNNER_SOCKET", DEFAULT_SOCKET))
    p.add_argument("--client-uid", type=int, default=environ.get("NETMON_RUNNER_CLIENT_UID"))
    p.add_argument("--client-sid", default=environ.get("NETMON_RUNNER_CLIENT_SID"))
    p.add_argument("--cgroup", default=environ.get("NETMON_RUNNER_CGROUP"))
    p.add_argument("--tmp-dir", default=environ.get("NETMON_RUNNER_TMP", tempfile.gettempdir()))
    p.add_argument("--request-timeout", type=float, default=30.0)
    # native Linux: systemd's RuntimeDirectory=netmon-runner; Docker: the container's own tmpfs
    p.add_argument(
        "--state-dir",
        default=environ.get("NETMON_RUNNER_STATE")
        or (
            os.path.join(environ["RUNTIME_DIRECTORY"], "state")
            if environ.get("RUNTIME_DIRECTORY")
            else None
        )
        or "/tmp/runner-state",
    )
    from netmon.scriptrunner.dedication import DEFAULT_MARKER

    p.add_argument("--identity-file", default=DEFAULT_MARKER)
    p.add_argument("--kill-grace", type=float, default=2.0)
    p.add_argument("--kill-deadline", type=float, default=10.0)
    a = p.parse_args(argv)
    db_uid = environ.get("NETMON_RUNNER_DB_UID")
    return ServerConfig(
        scripts_dir=Path(os.path.abspath(a.scripts_dir)),
        socket_path=a.socket,
        client_uid=None if a.client_uid is None else int(a.client_uid),
        client_sid=a.client_sid,
        tmp_dir=Path(a.tmp_dir),
        cgroup_dir=a.cgroup,
        request_timeout_s=a.request_timeout,
        state_dir=Path(a.state_dir),
        identity_file=a.identity_file,
        db_uid=int(db_uid) if db_uid and db_uid.isdigit() else None,
        kill_grace_s=a.kill_grace,
        kill_deadline_s=a.kill_deadline,
    )


def main(argv: list[str] | None = None) -> int:
    cfg = config_from(sys.argv[1:] if argv is None else argv, dict(os.environ))
    if WINDOWS:  # pragma: no cover - Windows
        return serve_windows(cfg)
    return serve_posix(cfg)


# --- request handling (both platforms) ---------------------------------------------------------


def handle(
    req: Any,
    cfg: ServerConfig,
    modes: Modes,
    exec_cfg: Any,
    lost_runs: list[Any] | None = None,
    dedication: tuple[bool, str] = (False, "not checked"),
) -> dict[str, Any]:
    """The response to a checked request (runs in the per-request process / thread)."""
    if isinstance(req, HelloRequest):
        if WINDOWS:  # pragma: no cover - Windows
            sealed = (True, "")
        else:
            from netmon.scriptrunner.exec_posix import sealed_copy_available

            sealed = sealed_copy_available()
        now = Modes(
            exec_mode=modes.exec_mode if WINDOWS else ("sealed_copy" if sealed[0] else "open_fd"),
            kill_mode=modes.kill_mode,
            process_limit_mode=modes.process_limit_mode,
            memory_limit_mode=modes.memory_limit_mode,
        )
        return hello(req, cfg.scripts_dir, now, sealed, lost_runs=lost_runs, dedication=dedication)
    if isinstance(req, ListRequest):
        return listing.list_scripts(cfg.scripts_dir, req)
    if isinstance(req, ReadRequest):
        if WINDOWS:  # pragma: no cover - Windows
            from netmon.scriptrunner.exec_windows import read_script

            return read_script(cfg.scripts_dir, req)
        return listing.read_script(cfg.scripts_dir, req)
    if isinstance(req, RunRequest):
        if WINDOWS:  # pragma: no cover - Windows
            from netmon.scriptrunner.exec_windows import run_script

            return run_script(req, exec_cfg)
        from netmon.scriptrunner.exec_posix import run_script as run_posix

        return run_posix(req, exec_cfg)
    return error("unknown_op")


def _summary(req: Any, resp: dict[str, Any], started: float) -> dict[str, Any]:
    out: dict[str, Any] = {"ms": int((time.monotonic() - started) * 1000)}
    if isinstance(req, RunRequest | ReadRequest):
        out.update(path=req.path, sha=req.sha256[:12])
    if resp.get("result") == "refused":
        out["refused"] = resp.get("reason")
    if resp.get("result") == "ran":
        out.update(
            exit=resp.get("exit_code"), signal=resp.get("signal"),
            timed_out=resp.get("timed_out"), survivors=resp.get("survivors"),
        )  # fmt: skip
    if "error" in resp:
        out["error"] = resp["error"]
    return out


# --- POSIX -------------------------------------------------------------------------------------


def _ensure_stdio() -> None:
    """fds 0-2 open, so no pipe or memfd of a run ever lands on them."""
    for fd in (0, 1, 2):
        try:
            os.fstat(fd)
        except OSError:
            null = os.open(os.devnull, os.O_RDWR)
            if null != fd:
                os.dup2(null, fd)
                os.close(null)


def _listen_posix(path: str) -> socket.socket:
    if os.environ.get("LISTEN_PID") == str(os.getpid()) and os.environ.get("LISTEN_FDS") == "1":
        return socket.socket(fileno=3)  # systemd socket activation (netmon-script-runner.socket)
    try:
        if stat.S_ISSOCK(os.lstat(path).st_mode):
            os.unlink(path)  # a stale socket of an earlier runner
    except FileNotFoundError:
        pass
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(path)
    os.chmod(path, 0o666)  # who may talk is decided by SO_PEERCRED, not by the file mode
    s.listen(64)
    return s


def peer_uid(conn: socket.socket) -> int:
    raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, UCRED.size)
    return UCRED.unpack(raw)[1]


def posix_modes(cg: Any) -> Modes:
    return Modes(
        exec_mode="sealed_copy",
        kill_mode="cgroup" if cg is not None and cg.kill else "subreaper",
        process_limit_mode="cgroup" if cg is not None and cg.pids else "rlimit",
        memory_limit_mode="cgroup" if cg is not None and cg.memory else "rlimit_data",
    )


@dataclass(slots=True)
class Handler:
    """A per-request process. For `run` the server keeps its own copy of the connection until
    the supervisor ends, so it can still answer when the supervisor dies (IT.13.5)."""

    pid: int
    op: str
    conn: socket.socket | None = None
    run_id: str | None = None
    grace_s: float = 2.0
    deadline_s: float = 10.0
    started: float = 0.0


def serve_posix(cfg: ServerConfig, *, ready: Any = None) -> int:
    from netmon.scriptrunner import cgroup, runstate
    from netmon.scriptrunner.exec_posix import ExecConfig, set_subreaper, stop_on_sigterm

    _ensure_stdio()
    own = os.getuid()
    if cfg.client_uid is None or runner_peer_refusal(cfg.client_uid, cfg.client_uid, own):
        log(
            event="config_refused",
            reason="NETMON_RUNNER_CLIENT_UID: the app's UID, never 0, 65534 or the runner's own",
        )
        return 2
    # the server is a subreaper too: an orphan of a dead supervisor re-parents to it (IT.13.5)
    if not set_subreaper():
        log(event="config_refused", reason="PR_SET_CHILD_SUBREAPER failed")
        return 2
    try:
        state = runstate.RunState.open(cfg.state_dir or Path("/tmp/runner-state"))
    except OSError as e:
        log(event="config_refused", reason=f"state directory: {type(e).__name__}")
        return 2
    from netmon.scriptrunner.dedication import uid_dedicated

    deleg = cgroup.detect(cfg.cgroup_dir)
    # before any connection (IT.13.5): 1. is the UID dedicated? Not dedicated: no sweep at all
    # (never kill a foreign process), every run refused, `hello` reports uid_not_dedicated.
    dedication = uid_dedicated(
        own, app_uid=cfg.client_uid, db_uid=cfg.db_uid, marker=cfg.identity_file
    )
    log(event="uid_dedicated", ok=dedication[0], reason=dedication[1] or None)
    if dedication[0]:
        # 2. the record sweep (attributes processes to their run_id), 3. the UID sweep
        records = state.records()
        deadline = max(
            [float(r.get("kill_deadline_s") or 0) for r in records] + [cfg.kill_deadline_s]
        )
        for lost in runstate.startup_sweep(state, deleg, own, cfg.kill_deadline_s):
            log(
                event="lost_run_swept",
                run_id=lost["run_id"],
                swept=lost["swept"],
                survivors=lost["survivors"],
            )
        swept = runstate.uid_sweep(own, cfg.kill_grace_s, deadline)
        if swept is not None:
            state.add_lost([swept])
            log(event="uid_sweep", swept=swept["swept"], survivors=swept["survivors"])
    else:
        log(event="sweep_skipped", reason="uid_not_dedicated")
    modes = posix_modes(deleg)
    exec_cfg = ExecConfig(
        scripts_dir=cfg.scripts_dir, tmp_dir=cfg.tmp_dir, cgroup=deleg, log=log, state=state
    )
    srv = _listen_posix(cfg.socket_path)
    stop = [False]

    def on_stop(_sig: int, _frame: Any) -> None:
        stop[0] = True

    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)
    active: dict[int, Handler] = {}
    sel = selectors.DefaultSelector()
    sel.register(srv, selectors.EVENT_READ)
    log(
        event="started", uid=own, scripts_dir=cfg.scripts_dir, kill_mode=modes.kill_mode,
        process_limit_mode=modes.process_limit_mode, memory_limit_mode=modes.memory_limit_mode,
    )  # fmt: skip
    if ready is not None:
        ready()
    try:
        while not stop[0]:
            _housekeeping(active, deleg, state)
            if not sel.select(timeout=0.2):
                continue
            try:
                conn, _ = srv.accept()
            except OSError:
                continue
            keep = _serve_one(
                conn, cfg, own, modes, exec_cfg, active, srv, stop_on_sigterm, state, dedication
            )
            if not keep:
                conn.close()
    finally:
        sel.close()
        srv.close()
        for pid in list(active):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        end = time.monotonic() + 30
        while active and time.monotonic() < end:
            _housekeeping(active, deleg, state)
            time.sleep(0.05)
        try:
            if not os.environ.get("LISTEN_FDS"):
                os.unlink(cfg.socket_path)
        except OSError:
            pass
        log(event="stopped")
    return 0


def _server_orphans(active: dict[int, Handler]) -> list[int]:
    """Live processes below the server that are not a live handler or below one: orphans of
    a dead supervisor (the server forks nothing else)."""
    from netmon.scriptrunner.exec_posix import _alive, _children_of, descendants

    out: list[int] = []
    for pid in _children_of(os.getpid()):
        if pid in active:
            continue
        for p in [pid, *descendants(pid)]:
            if _alive(p):
                out.append(p)
    return out


def _housekeeping(active: dict[int, Handler], deleg: Any, state: Any) -> None:
    """Reap ended handlers; a handler that ended without delivering its result (a signal or a
    non-zero exit) triggers the orphan sweep, and a lost `run` is answered by the server."""
    from netmon.scriptrunner.exec_posix import _alive

    lost: list[tuple[Handler, int | None]] = []
    ended = list(_pending_status.items())
    _pending_status.clear()
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if pid == 0:
            break
        ended.append((pid, status))
    for pid, status in ended:
        h = active.pop(pid, None)
        if h is None:
            continue  # an orphan that ended by itself (re-parented to the server)
        delivered = os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
        if delivered:
            if h.conn is not None:
                h.conn.close()
            continue
        sig = os.WTERMSIG(status) if os.WIFSIGNALED(status) else None
        lost.append((h, sig))
    orphans_now = [p for p in _server_orphans(active) if _alive(p)]
    if not lost and not orphans_now:
        return
    killed, survivors = _sweep_orphans(active, [h for h, _ in lost], deleg)
    for h, sig in lost:
        event = "supervisor_lost" if h.op == "run" else "handler_lost"
        log(event=event, op=h.op, run_id=h.run_id, signal=sig, orphans_killed=killed)
        if h.op == "run" and h.conn is not None:
            notes = [{"code": "orphans_swept", "n": killed, "run_id": h.run_id}]
            if survivors:
                notes.append({"code": "survivors", "n": survivors, "run_id": h.run_id})
            _send(
                h.conn,
                {
                    "result": "ran", "run_id": h.run_id, "exit_code": None, "signal": None,
                    "supervisor_signal": sig, "timed_out": False,
                    "killed_reason": "supervisor_lost", "survivors": survivors,
                    "leftover_killed": 0, "orphans_killed": killed, "notes": notes,
                    "duration_ms": int((time.monotonic() - h.started) * 1000),
                    "stdout": "", "stdout_truncated": False,
                    "stderr": "", "stderr_truncated": False,
                },
            )  # fmt: skip
            state.remove_record(h.run_id)
        if h.conn is not None:
            h.conn.close()
    if not lost:
        log(event="orphans_swept", n=killed, survivors=survivors)


def _sweep_orphans(active: dict[int, Handler], lost: list[Handler], deleg: Any) -> tuple[int, int]:
    """cgroup.kill of each lost run's cgroup, then TERM, the grace time, and the SIGKILL loop
    over the server's orphans (live handlers excluded) until none is left, bounded by the
    lost runs' kill_deadline_s. Returns (killed, survivors)."""
    from netmon.scriptrunner.cgroup import RunCgroup
    from netmon.scriptrunner.exec_posix import _alive, _signal, sweep

    cgs = []
    for h in lost:
        if deleg is not None and h.run_id:
            cg = RunCgroup.attach(deleg, f"run-{h.run_id}")
            if cg is not None:
                cgs.append(cg)
    grace = max([h.grace_s for h in lost], default=2.0)
    deadline = max([h.deadline_s for h in lost], default=10.0)
    seen: set[int] = set()

    def targets() -> list[int]:
        found = set(_server_orphans(active))
        for cg in cgs:
            found.update(cg.procs())
        seen.update(p for p in found if _alive(p))
        return sorted(found)

    def reap() -> None:
        while True:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return
            if pid in active:  # a handler ended meanwhile: handled by the next housekeeping
                _pending_status[pid] = status

    for p in targets():
        _signal(p, signal.SIGTERM)
    for cg in cgs:
        try:
            cg.kill()
        except OSError:
            pass
    end = time.monotonic() + grace
    while time.monotonic() < end and [p for p in targets() if _alive(p)]:
        reap()
        time.sleep(0.01)
    survivors = sweep(targets, lambda p: _signal(p, signal.SIGKILL), reap, _alive, deadline)
    for cg in cgs:
        cg.remove()
    return len(seen) - survivors, survivors


# statuses of handlers reaped during a sweep (re-checked by the next housekeeping round)
_pending_status: dict[int, int] = {}


def _serve_one(
    conn: socket.socket,
    cfg: ServerConfig,
    own: int,
    modes: Modes,
    exec_cfg: Any,
    active: dict[int, Handler],
    srv: socket.socket,
    stop_on_sigterm: Any,
    state: Any,
    dedication: tuple[bool, str] = (False, "not checked"),
) -> bool:
    """Check and dispatch one connection. True when the server keeps the connection (a run:
    answered by the supervisor, or by the server if the supervisor dies)."""
    from netmon.scriptrunner.exec_posix import die_with_parent

    try:
        uid = peer_uid(conn)
    except OSError:
        return False
    refusal = runner_peer_refusal(uid, cfg.client_uid or 0, own)
    if refusal:
        log(event=refusal.replace(" ", "_"), uid=uid)
        return False  # closed without an answer (IT.13.3)
    conn.settimeout(cfg.request_timeout_s)
    started = time.monotonic()
    try:
        obj = read_frame(conn.recv, MAX_REQUEST_BYTES)
    except (ProtocolError, OSError) as e:
        log(event="protocol_error", detail=type(e).__name__)
        return False
    try:
        req = parse_request(obj)
    except BadRequest as b:
        _send(conn, error(b.code, b.detail))
        log(op=obj.get("op"), error=b.code)
        return False
    op = obj["op"]
    is_run = isinstance(req, RunRequest)
    if is_run and not dedication[0]:
        _send(
            conn,
            refused(
                "not_runnable", f"script runner not isolated: uid_not_dedicated ({dedication[1]})"
            ),
        )
        log(op=op, path=req.path, sha=req.sha256[:12], refused="uid_not_dedicated")
        return False
    if is_run and sum(1 for h in active.values() if h.op == "run") >= req.limits.concurrency:
        _send(conn, refused("busy", "runs open at once: custom_scripts_concurrency"))
        log(op=op, path=req.path, sha=req.sha256[:12], refused="busy")
        return False
    lost_runs = state.lost() if isinstance(req, HelloRequest) else None
    server = os.getpid()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - the per-request process (for `run`: the supervisor)
        code = 1
        try:
            die_with_parent(server)
            srv.close()
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            stop_on_sigterm()
            try:
                resp = handle(req, cfg, modes, exec_cfg, lost_runs=lost_runs, dedication=dedication)
            except Exception as e:  # noqa: BLE001
                resp = error("internal", type(e).__name__)
            if _send(conn, resp):
                code = 0
                if is_run:
                    state.remove_record(req.run_id)  # the record goes once the reply is out
                elif lost_runs:
                    state.take_delivered({e.get("run_id") for e in lost_runs})
            log(op=op, **_summary(req, resp, started))
        except BaseException:  # noqa: BLE001
            code = 1
        finally:
            os._exit(code)
    h = Handler(pid, op, started=started)
    if is_run:
        h.conn, h.run_id = conn, req.run_id
        h.grace_s, h.deadline_s = req.limits.kill_grace_s, req.limits.kill_deadline_s
    active[pid] = h
    return is_run


def _send(conn: Any, obj: dict[str, Any]) -> bool:
    try:
        conn.sendall(encode_frame(obj))
        return True
    except OSError:
        return False


# --- Windows -----------------------------------------------------------------------------------


def pipe_sddl(client_sid: str | None) -> str:
    """The pipe's DACL (IT.13.2): SYSTEM and Administrators, plus the configured client SID;
    protected (no inherited entries). Remote clients are rejected by the pipe mode."""
    sddl = "D:P(A;;GA;;;SY)(A;;GA;;;BA)"
    if client_sid:
        sddl += f"(A;;GRGW;;;{client_sid})"
    return sddl


def windows_peer_refusal(client_sid: str, allowed: str | None, own_sid: str) -> str | None:
    from netmon.scriptrunner import winapi

    if client_sid == own_sid:
        return "peer refused: the runner's own SID"
    if client_sid == winapi.SID_SYSTEM or (allowed and client_sid == allowed):
        return None
    return f"peer refused: sid {client_sid}"


def serve_windows(cfg: ServerConfig) -> int:  # pragma: no cover - Windows (S8-D6)
    import ctypes

    from netmon.scriptrunner import winapi
    from netmon.scriptrunner.exec_windows import WinExecConfig

    k32, adv = winapi.kernel32(), winapi.advapi32()
    own_sid = winapi.current_sid()
    sd = winapi.H()
    winapi.check(
        adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            pipe_sddl(cfg.client_sid), winapi.SDDL_REVISION_1, ctypes.byref(sd), None
        )
    )
    sa = winapi.SECURITY_ATTRIBUTES(ctypes.sizeof(winapi.SECURITY_ATTRIBUTES), sd, 0)
    modes = Modes("sealed_copy", "job_object", "job_object", "job_object")
    exec_cfg = WinExecConfig(scripts_dir=cfg.scripts_dir, tmp_dir=cfg.tmp_dir, log=log)
    lock = threading.Lock()
    runs = [0]
    first = True
    dedication = windows_dedication(cfg)
    log(event="uid_dedicated", ok=dedication[0], reason=dedication[1] or None)
    # no UID sweep on Windows: each run's Job Object (KILL_ON_JOB_CLOSE, handle held by the
    # server) ends with the server (IT.13.5)
    log(event="started", sid=own_sid, scripts_dir=cfg.scripts_dir)
    while True:
        flags = winapi.PIPE_ACCESS_DUPLEX | (winapi.FILE_FLAG_FIRST_PIPE_INSTANCE if first else 0)
        h = k32.CreateNamedPipeW(
            cfg.socket_path, flags,
            winapi.PIPE_TYPE_BYTE | winapi.PIPE_READMODE_BYTE | winapi.PIPE_WAIT
            | winapi.PIPE_REJECT_REMOTE_CLIENTS,
            winapi.PIPE_UNLIMITED_INSTANCES, 1 << 16, 1 << 16, 0, ctypes.byref(sa),
        )  # fmt: skip
        if h == winapi.INVALID_HANDLE_VALUE:
            raise ctypes.WinError(ctypes.get_last_error())
        first = False
        ok = k32.ConnectNamedPipe(h, None)
        if not ok and ctypes.get_last_error() != winapi.ERROR_PIPE_CONNECTED:
            k32.CloseHandle(h)
            continue
        threading.Thread(
            target=_serve_pipe,
            args=(h, cfg, own_sid, modes, exec_cfg, lock, runs, dedication),
            daemon=True,
        ).start()


class _PipeIO:  # pragma: no cover - Windows
    def __init__(self, h: Any) -> None:
        from netmon.scriptrunner import winapi

        self.h, self.k32 = h, winapi.kernel32()

    def recv(self, n: int) -> bytes:
        import ctypes

        buf = ctypes.create_string_buffer(n)
        got = ctypes.c_uint32()
        if not self.k32.ReadFile(self.h, buf, n, ctypes.byref(got), None):
            return b""
        return buf.raw[: got.value]

    def sendall(self, data: bytes) -> None:
        import ctypes

        view = memoryview(data)
        while view:
            n = ctypes.c_uint32()
            chunk = bytes(view[: 1 << 16])
            if not self.k32.WriteFile(self.h, chunk, len(chunk), ctypes.byref(n), None):
                raise OSError("pipe write failed")
            view = view[n.value :]
        self.k32.FlushFileBuffers(self.h)


def windows_dedication(cfg: ServerConfig) -> tuple[bool, str]:  # pragma: no cover - Windows
    """IT.13.9 (Windows `uid_dedicated`): the token, the marker's text and its ACL."""
    from netmon.scriptrunner import winapi
    from netmon.scriptrunner.dedication import sid_dedicated

    try:
        with open(cfg.identity_file, encoding="utf-8") as f:
            text: str | None = f.read(4096)
        owner, writers = winapi.writers(cfg.identity_file)
        marker_ok = owner in winapi.ADMIN_SIDS and not (writers - winapi.ADMIN_SIDS)
    except OSError:
        text, marker_ok = None, False
    return sid_dedicated(
        winapi.current_sid(),
        app_sid=cfg.client_sid,
        is_admin=winapi.is_admin(),
        marker_text=text,
        marker_ok=marker_ok,
    )


def _serve_pipe(
    h: Any,
    cfg: ServerConfig,
    own_sid: str,
    modes: Modes,
    exec_cfg: Any,
    lock: Any,
    runs: list[int],
    dedication: tuple[bool, str] = (False, "not checked"),
) -> None:  # pragma: no cover - Windows
    import ctypes

    from netmon.scriptrunner import winapi

    k32 = winapi.kernel32()
    io = _PipeIO(h)
    counted = False
    try:
        pid = ctypes.c_uint32()
        winapi.check(k32.GetNamedPipeClientProcessId(h, ctypes.byref(pid)))
        hp = k32.OpenProcess(winapi.PROCESS_QUERY_LIMITED_INFORMATION, 0, pid.value)
        winapi.check(hp)
        try:
            sid = winapi.token_sid(hp)
        finally:
            k32.CloseHandle(hp)
        refusal = windows_peer_refusal(sid, cfg.client_sid, own_sid)
        if refusal:
            log(event=refusal.replace(" ", "_"))
            return
        started = time.monotonic()
        try:
            obj = read_frame(io.recv, MAX_REQUEST_BYTES)
            req = parse_request(obj)
        except ProtocolError as e:
            log(event="protocol_error", detail=type(e).__name__)
            return
        except BadRequest as b:
            io.sendall(encode_frame(error(b.code, b.detail)))
            return
        if isinstance(req, RunRequest) and not dedication[0]:
            reason = f"script runner not isolated: uid_not_dedicated ({dedication[1]})"
            io.sendall(encode_frame(refused("not_runnable", reason)))
            return
        if isinstance(req, RunRequest):
            with lock:
                if runs[0] >= req.limits.concurrency:
                    io.sendall(
                        encode_frame(
                            refused("busy", "runs open at once: custom_scripts_concurrency")
                        )
                    )
                    return
                runs[0] += 1
                counted = True
        try:
            resp = handle(req, cfg, modes, exec_cfg, dedication=dedication)
        except Exception as e:  # noqa: BLE001
            resp = error("internal", type(e).__name__)
        io.sendall(encode_frame(resp))
        log(op=obj.get("op"), **_summary(req, resp, started))
    except OSError as e:
        log(event="pipe_error", detail=type(e).__name__)
    finally:
        if counted:
            with lock:
                runs[0] -= 1
        k32.DisconnectNamedPipe(h)
        k32.CloseHandle(h)
