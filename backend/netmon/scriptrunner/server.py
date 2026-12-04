"""[infra-S8] S8-02: the runner's server (architecture § IT.13.2, IT.13.3).

POSIX: a Unix socket (or the one systemd passes, `LISTEN_FDS`). The accept loop is
single-threaded; each request is read and checked in it, then handled in a **forked process of
its own** (for `run` that process is the per-run supervisor), so `fork`/`execve` never happen in
a threaded process and runs never share a subreaper. The loop answers `busy` when a `run`
arrives while `limits.concurrency` runs are open (a second line of defence; the app's semaphore
is the first). Peer check before anything is read: `SO_PEERCRED` must be the app's UID
(`NETMON_RUNNER_CLIENT_UID`), never 0, 65534 or the runner's own; a refused peer gets no
answer, only a log line.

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
    a = p.parse_args(argv)
    return ServerConfig(
        scripts_dir=Path(os.path.abspath(a.scripts_dir)),
        socket_path=a.socket,
        client_uid=None if a.client_uid is None else int(a.client_uid),
        client_sid=a.client_sid,
        tmp_dir=Path(a.tmp_dir),
        cgroup_dir=a.cgroup,
        request_timeout_s=a.request_timeout,
    )


def main(argv: list[str] | None = None) -> int:
    cfg = config_from(sys.argv[1:] if argv is None else argv, dict(os.environ))
    if WINDOWS:  # pragma: no cover - Windows
        return serve_windows(cfg)
    return serve_posix(cfg)


# --- request handling (both platforms) ---------------------------------------------------------


def handle(req: Any, cfg: ServerConfig, modes: Modes, exec_cfg: Any) -> dict[str, Any]:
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
        return hello(req, cfg.scripts_dir, now, sealed)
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


def serve_posix(cfg: ServerConfig, *, ready: Any = None) -> int:
    from netmon.scriptrunner import cgroup
    from netmon.scriptrunner.exec_posix import ExecConfig, stop_on_sigterm

    _ensure_stdio()
    own = os.getuid()
    if cfg.client_uid is None or runner_peer_refusal(cfg.client_uid, cfg.client_uid, own):
        log(
            event="config_refused",
            reason="NETMON_RUNNER_CLIENT_UID: the app's UID, never 0, 65534 or the runner's own",
        )
        return 2
    deleg = cgroup.detect(cfg.cgroup_dir)
    modes = posix_modes(deleg)
    exec_cfg = ExecConfig(scripts_dir=cfg.scripts_dir, tmp_dir=cfg.tmp_dir, cgroup=deleg, log=log)
    srv = _listen_posix(cfg.socket_path)
    stop = [False]

    def on_stop(_sig: int, _frame: Any) -> None:
        stop[0] = True

    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)
    active: dict[int, str] = {}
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
            _reap(active)
            if not sel.select(timeout=0.2):
                continue
            try:
                conn, _ = srv.accept()
            except OSError:
                continue
            with conn:
                _serve_one(conn, cfg, own, modes, exec_cfg, active, srv, stop_on_sigterm)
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
            _reap(active)
            time.sleep(0.05)
        try:
            if not os.environ.get("LISTEN_FDS"):
                os.unlink(cfg.socket_path)
        except OSError:
            pass
        log(event="stopped")
    return 0


def _reap(active: dict[int, str]) -> None:
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return
        active.pop(pid, None)


def _serve_one(
    conn: socket.socket,
    cfg: ServerConfig,
    own: int,
    modes: Modes,
    exec_cfg: Any,
    active: dict[int, str],
    srv: socket.socket,
    stop_on_sigterm: Any,
) -> None:
    try:
        uid = peer_uid(conn)
    except OSError:
        return
    refusal = runner_peer_refusal(uid, cfg.client_uid or 0, own)
    if refusal:
        log(event=refusal.replace(" ", "_"), uid=uid)
        return  # closed without an answer (IT.13.3)
    conn.settimeout(cfg.request_timeout_s)
    started = time.monotonic()
    try:
        obj = read_frame(conn.recv, MAX_REQUEST_BYTES)
    except (ProtocolError, OSError) as e:
        log(event="protocol_error", detail=type(e).__name__)
        return
    try:
        req = parse_request(obj)
    except BadRequest as b:
        _send(conn, error(b.code, b.detail))
        log(op=obj.get("op"), error=b.code)
        return
    op = obj["op"]
    if (
        isinstance(req, RunRequest)
        and sum(1 for o in active.values() if o == "run") >= req.limits.concurrency
    ):
        _send(conn, refused("busy", "runs open at once: custom_scripts_concurrency"))
        log(op=op, path=req.path, sha=req.sha256[:12], refused="busy")
        return
    pid = os.fork()
    if pid == 0:  # pragma: no cover - the per-request process
        code = 0
        try:
            srv.close()
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            stop_on_sigterm()
            try:
                resp = handle(req, cfg, modes, exec_cfg)
            except Exception as e:  # noqa: BLE001
                resp = error("internal", type(e).__name__)
            _send(conn, resp)
            log(op=op, **_summary(req, resp, started))
        except BaseException:  # noqa: BLE001
            code = 1
        finally:
            os._exit(code)
    active[pid] = op


def _send(conn: Any, obj: dict[str, Any]) -> None:
    try:
        conn.sendall(encode_frame(obj))
    except OSError:
        pass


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
            target=_serve_pipe, args=(h, cfg, own_sid, modes, exec_cfg, lock, runs), daemon=True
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


def _serve_pipe(
    h: Any, cfg: ServerConfig, own_sid: str, modes: Modes, exec_cfg: Any, lock: Any, runs: list[int]
) -> None:  # pragma: no cover - Windows  # noqa: E501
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
            resp = handle(req, cfg, modes, exec_cfg)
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
