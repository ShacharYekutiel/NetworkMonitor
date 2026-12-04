"""[infra-S8] S8-03: the Windows executor (architecture § IT.13.4, IT.13.5; S8-D1 (6), (7)).

- The file is opened with `FILE_SHARE_READ` only (no write or delete sharing), hashed through
  that handle, and the handle is **held through the whole run**: nobody can write the file
  between the hash and the end of the run. `CreateProcessW` then starts it by path.
- Runnable by extension (IT.13.4): `.exe` directly; `.py` with the runner's own Python
  (`-I -B`); `.ps1` only while `custom_scripts_windows_powershell` is ON; `.bat` / `.cmd` never.
- No shell: the command line is built from the argument list with the MSVCRT quoting rules
  (`subprocess.list2cmdline`), tested with quotes, backslashes, spaces, `%`, `^`, `&`, newlines.
- **One Job Object per run**, never `BREAKAWAY_OK` / `SILENT_BREAKAWAY_OK`, with
  `PROCESS_MEMORY` (`custom_scripts_memory_mb`), `JOB_TIME` (`custom_scripts_cpu_seconds`),
  `ACTIVE_PROCESS` (`custom_scripts_max_processes`), `KILL_ON_JOB_CLOSE`,
  `DIE_ON_UNHANDLED_EXCEPTION`. The process is created suspended, assigned, then resumed; on
  timeout `TerminateJobObject` ends the whole tree (grandchildren are in the job).
- The environment is the IT.13.5 allow-list; the working directory a fresh private folder.

Behaviour is tested by the Windows CI job S8-D6; the pure parts (command lines, extension map,
environment block, limit flags) are tested on every platform.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from netmon.scriptrunner import winapi
from netmon.scriptrunner.listing import windows_kind, windows_owner_state
from netmon.scriptrunner.masking import Masker, fit_json, masked_output
from netmon.scriptrunner.protocol import RESPONSE_SLACK_BYTES, ReadRequest, RunRequest, refused

MIB = 1 << 20
TICKS_PER_S = 10_000_000  # Job Object times are in 100 ns units


@dataclass(slots=True)
class WinExecConfig:
    scripts_dir: Path
    tmp_dir: Path
    python: str = field(default_factory=lambda: getattr(sys, "_base_executable", sys.executable))
    log: Callable[..., None] = field(default=lambda **_: None)


def quote_windows(args: list[str]) -> str:
    """One command line from an argument list by the MSVCRT parsing rules (what CommandLineToArgvW
    and the C runtime undo): an argument with a space or tab, or an empty one, is quoted;
    backslashes are doubled only before a quote; a quote is escaped. `%`, `^`, `&` and line
    breaks are plain characters here: no shell ever reads this line (cmd.exe is never used)."""
    out = []
    for arg in args:
        buf: list[str] = []
        backslashes: list[str] = []
        quote = (" " in arg) or ("\t" in arg) or not arg
        if quote:
            buf.append('"')
        for c in arg:
            if c == "\\":
                backslashes.append(c)
            elif c == '"':
                buf.append("\\" * len(backslashes) * 2)
                backslashes = []
                buf.append('\\"')
            else:
                if backslashes:
                    buf.extend(backslashes)
                    backslashes = []
                buf.append(c)
        if backslashes:
            buf.extend(backslashes)
        if quote:
            buf.extend(backslashes)
            buf.append('"')
        out.append("".join(buf))
    return " ".join(out)


def command_line(kind: str, path: str, args: tuple[str, ...], python: str) -> tuple[str, str]:
    """(application name, command line) for CreateProcessW (no shell; MSVCRT quoting)."""
    if kind == "exec":
        return path, quote_windows([path, *args])
    if kind == "py":
        return python, quote_windows([python, "-I", "-B", path, *args])
    if kind == "ps1":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        ps = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        argv = [
            ps,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            path,
            *args,
        ]
        return ps, quote_windows(argv)
    raise ValueError(f"not runnable: {kind}")


def child_env(req: RunRequest, cfg: WinExecConfig, workdir: str) -> dict[str, str]:
    """IT.13.5 (Windows): exactly the allow-list."""
    root = os.environ.get("SystemRoot", r"C:\Windows")
    env = {
        "PATH": ";".join([os.path.join(root, "System32"), root, os.path.dirname(cfg.python)]),
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "SystemRoot": root,
        "TEMP": workdir,
        "TMP": workdir,
    }
    env.update(req.env)
    path = cfg.scripts_dir / req.path.replace("/", "\\")
    env["NETMON_SCRIPT_PATH"] = str(path)
    env["NETMON_SCRIPT_DIR"] = str(path.parent)
    return env


def env_block(env: dict[str, str]) -> str:
    """A CREATE_UNICODE_ENVIRONMENT block: sorted (case-insensitively) NAME=value\\0 ... \\0."""
    return (
        "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
    )


def job_limits(req: RunRequest) -> tuple[int, winapi.JOBOBJECT_EXTENDED_LIMIT_INFORMATION]:
    lim = req.limits
    info = winapi.JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    flags = (
        winapi.JOB_OBJECT_LIMIT_PROCESS_MEMORY
        | winapi.JOB_OBJECT_LIMIT_JOB_TIME
        | winapi.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        | winapi.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        | winapi.JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
    )
    assert not flags & (
        winapi.JOB_OBJECT_LIMIT_BREAKAWAY_OK | winapi.JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK
    )
    info.BasicLimitInformation.LimitFlags = flags
    info.BasicLimitInformation.PerJobUserTimeLimit = lim.cpu_s * TICKS_PER_S
    info.BasicLimitInformation.ActiveProcessLimit = lim.max_processes
    info.ProcessMemoryLimit = lim.memory_mb * MIB
    return flags, info


# --- the held file -----------------------------------------------------------------------------


class HeldFile:  # pragma: no cover - Windows
    """The script opened with FILE_SHARE_READ only: held until close()."""

    def __init__(self, path: str, follow: bool) -> None:
        k = winapi.kernel32()
        flags = winapi.FILE_ATTRIBUTE_NORMAL | (
            0 if follow else winapi.FILE_FLAG_OPEN_REPARSE_POINT
        )
        self.h = k.CreateFileW(
            path,
            winapi.GENERIC_READ,
            winapi.FILE_SHARE_READ,
            None,
            winapi.OPEN_EXISTING,
            flags,
            None,
        )
        if self.h in (None, winapi.INVALID_HANDLE_VALUE):
            raise ctypes.WinError(ctypes.get_last_error())

    def sha256(self, max_bytes: int) -> tuple[str, int] | None:
        k = winapi.kernel32()
        winapi.check(k.SetFilePointerEx(self.h, 0, None, 0))
        h = hashlib.sha256()
        total = 0
        buf = ctypes.create_string_buffer(1 << 20)
        got = ctypes.c_uint32()
        while True:
            winapi.check(k.ReadFile(self.h, buf, len(buf), ctypes.byref(got), None))
            if got.value == 0:
                return h.hexdigest(), total
            total += got.value
            if total > max_bytes:
                return None
            h.update(buf.raw[: got.value])

    def close(self) -> None:
        winapi.kernel32().CloseHandle(self.h)


def _open_checked(
    root: Path, rel: str, follow: bool, admin_owned: bool
) -> tuple[HeldFile, str]:  # pragma: no cover
    path = str(root / rel.replace("/", "\\"))
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    if not follow and os.path.islink(path):
        raise IsADirectoryError("symlink")
    if admin_owned:
        dirs = [str(root)]
        for part in rel.split("/")[:-1]:
            dirs.append(os.path.join(dirs[-1], part))
        owner = windows_owner_state([*dirs, path])
        if owner:
            raise PermissionError(owner[1])
    return HeldFile(path, follow), path


def read_script(root: Path, req: ReadRequest) -> dict[str, Any]:  # pragma: no cover - Windows
    try:
        held, _ = _open_checked(root, req.path, req.follow_symlinks, req.require_admin_owned)
    except FileNotFoundError:
        return refused("script_missing", "the file does not exist")
    except OSError as e:
        return refused("not_runnable", str(e)[:200])
    try:
        hashed = held.sha256(1 << 62)
        if hashed is None or hashed[0] != req.sha256:
            return refused("script_changed", "the file's hash is not the approved one")
        k = winapi.kernel32()
        winapi.check(k.SetFilePointerEx(held.h, 0, None, 0))
        buf = ctypes.create_string_buffer(req.max_bytes + 1)
        got = ctypes.c_uint32()
        winapi.check(k.ReadFile(held.h, buf, req.max_bytes + 1, ctypes.byref(got), None))
        data = buf.raw[: got.value]
    finally:
        held.close()
    truncated = len(data) > req.max_bytes
    data = data[: req.max_bytes]
    if b"\x00" in data:
        return {"text": None, "truncated": truncated, "binary": True}
    try:
        return {"text": data.decode("utf-8"), "truncated": truncated, "binary": False}
    except UnicodeDecodeError:
        return {"text": None, "truncated": truncated, "binary": True}


# --- the run -----------------------------------------------------------------------------------


def _pipe(inherit_read: bool) -> tuple[Any, Any]:  # pragma: no cover - Windows
    k = winapi.kernel32()
    sa = winapi.SECURITY_ATTRIBUTES(ctypes.sizeof(winapi.SECURITY_ATTRIBUTES), None, 1)
    r, w = winapi.H(), winapi.H()
    winapi.check(k.CreatePipe(ctypes.byref(r), ctypes.byref(w), ctypes.byref(sa), 0))
    # only the child's end stays inheritable
    winapi.check(k.SetHandleInformation(w if inherit_read else r, winapi.HANDLE_FLAG_INHERIT, 0))
    return r, w


def _reader(h: Any, cap: int, out: dict[str, Any]) -> None:  # pragma: no cover - Windows
    k = winapi.kernel32()
    buf = ctypes.create_string_buffer(1 << 16)
    got = ctypes.c_uint32()
    data = bytearray()
    total = 0
    while k.ReadFile(h, buf, len(buf), ctypes.byref(got), None) and got.value:
        total += got.value
        room = cap - len(data)
        if room > 0:
            data += buf.raw[: min(room, got.value)]
    out["data"], out["total"] = bytes(data), total


def run_script(req: RunRequest, cfg: WinExecConfig) -> dict[str, Any]:  # pragma: no cover
    kind, unsupported, _ = windows_kind(req.path, req.windows_powershell)
    if unsupported:
        return refused("not_runnable", unsupported)
    try:
        held, path = _open_checked(
            cfg.scripts_dir, req.path, req.follow_symlinks, req.require_admin_owned
        )
    except FileNotFoundError:
        return refused("script_missing", "the file does not exist")
    except OSError as e:
        return refused("not_runnable", str(e)[:200])
    workdir = tempfile.mkdtemp(prefix="netmon-run-", dir=cfg.tmp_dir)
    try:
        hashed = held.sha256(req.limits.max_file_bytes)
        if hashed is None:
            return refused("not_runnable", "larger than custom_scripts_max_file_mb")
        if hashed[0] != req.sha256:
            return refused("script_changed", "the file's hash is not the approved one")
        return _execute(req, cfg, kind, path, workdir)
    finally:
        held.close()  # only now: the file stayed unwritable through the whole run
        shutil.rmtree(workdir, ignore_errors=True)


def _execute(
    req: RunRequest, cfg: WinExecConfig, kind: str, path: str, workdir: str
) -> dict[str, Any]:  # pragma: no cover  # noqa: E501
    k = winapi.kernel32()
    lim = req.limits
    masker = Masker(req.mask)
    job = k.CreateJobObjectW(None, None)
    winapi.check(job)
    _, info = job_limits(req)
    winapi.check(
        k.SetInformationJobObject(
            job, winapi.JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)
        )
    )
    in_r, in_w = _pipe(inherit_read=True)
    out_r, out_w = _pipe(inherit_read=False)
    err_r, err_w = _pipe(inherit_read=False)
    si = winapi.STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    si.dwFlags = winapi.STARTF_USESTDHANDLES
    si.hStdInput, si.hStdOutput, si.hStdError = in_r, out_w, err_w
    pi = winapi.PROCESS_INFORMATION()
    app, cmd = command_line(kind, path, req.argv, cfg.python)
    cmdbuf = ctypes.create_unicode_buffer(cmd)
    envbuf = ctypes.create_unicode_buffer(env_block(child_env(req, cfg, workdir)))
    flags = winapi.CREATE_SUSPENDED | winapi.CREATE_NO_WINDOW | winapi.CREATE_UNICODE_ENVIRONMENT
    start = time.monotonic()
    try:
        winapi.check(
            k.CreateProcessW(
                app,
                cmdbuf,
                None,
                None,
                1,
                flags,
                envbuf,
                workdir,
                ctypes.byref(si),
                ctypes.byref(pi),
            )
        )
    except OSError as e:
        for h in (in_r, in_w, out_r, out_w, err_r, err_w, job):
            k.CloseHandle(h)
        return refused("not_runnable", f"the script could not be started ({e.winerror})")
    for h in (in_r, out_w, err_w):
        k.CloseHandle(h)
    try:
        winapi.check(k.AssignProcessToJobObject(job, pi.hProcess))
    except OSError:
        k.TerminateProcess(pi.hProcess, 1)
        raise
    k.ResumeThread(pi.hThread)
    k.CloseHandle(pi.hThread)
    outs: dict[str, Any] = {}
    errs: dict[str, Any] = {}
    readers = [
        threading.Thread(
            target=_reader, args=(out_r, lim.stdout_max + masker.overlap, outs), daemon=True
        ),
        threading.Thread(
            target=_reader, args=(err_r, lim.stderr_max + masker.overlap, errs), daemon=True
        ),
    ]
    for t in readers:
        t.start()
    if req.stdin is not None:
        data = req.stdin.encode("utf-8")
        n = ctypes.c_uint32()
        k.WriteFile(in_w, data, len(data), ctypes.byref(n), None)
    k.CloseHandle(in_w)
    ms = max(1, int(lim.timeout_s * 1000))
    timed_out = k.WaitForSingleObject(pi.hProcess, ms) == winapi.WAIT_TIMEOUT
    acct = winapi.JOBOBJECT_BASIC_ACCOUNTING_INFORMATION()
    leftover = 0
    if not timed_out:  # what the script left running after its normal end (IT.13.5)
        k.QueryInformationJobObject(
            job,
            winapi.JobObjectBasicAccountingInformation,
            ctypes.byref(acct),
            ctypes.sizeof(acct),
            None,
        )
        leftover = int(acct.ActiveProcesses)
    # always end the job: also a grandchild left behind after a normal end
    k.TerminateJobObject(job, 1)
    deadline = time.monotonic() + lim.kill_deadline_s
    while True:
        k.QueryInformationJobObject(
            job,
            winapi.JobObjectBasicAccountingInformation,
            ctypes.byref(acct),
            ctypes.sizeof(acct),
            None,
        )
        if acct.ActiveProcesses == 0 or time.monotonic() >= deadline:
            break
        time.sleep(0.01)
    survivors = acct.ActiveProcesses
    code = ctypes.c_uint32()
    k.WaitForSingleObject(pi.hProcess, 5000)
    k.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
    k.CloseHandle(pi.hProcess)
    for t in readers:
        t.join(5)
    for h in (out_r, err_r):
        k.CloseHandle(h)
    k.CloseHandle(job)
    stdout, so_cut = masked_output(
        outs.get("data", b""), outs.get("total", 0), lim.stdout_max, masker
    )
    stderr, se_cut = masked_output(
        errs.get("data", b""), errs.get("total", 0), lim.stderr_max, masker
    )
    stdout, a = fit_json(stdout, lim.stdout_max + RESPONSE_SLACK_BYTES // 4)
    stderr, b = fit_json(stderr, lim.stderr_max + RESPONSE_SLACK_BYTES // 4)
    cfg.log(op="run", path=req.path, sha=req.sha256[:12], exit=code.value)
    notes = []
    if leftover:
        notes.append({"code": "leftover_killed", "n": leftover, "run_id": req.run_id})
    if survivors:
        notes.append({"code": "survivors", "n": int(survivors), "run_id": req.run_id})
    return {
        "result": "ran",
        "run_id": req.run_id,
        "leftover_killed": leftover,
        "orphans_killed": 0,
        "supervisor_signal": None,  # no supervisor process on Windows (the Job Object)
        "notes": notes,
        "exit_code": None if timed_out else int(code.value),
        "signal": None,
        "timed_out": timed_out,
        "killed_reason": "timeout" if timed_out else None,
        "survivors": int(survivors),
        "duration_ms": int((time.monotonic() - start) * 1000),
        "stdout": stdout,
        "stdout_truncated": so_cut or a,
        "stderr": stderr,
        "stderr_truncated": se_cut or b,
    }
