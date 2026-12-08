"""[infra-S8] S8-02 / S8-03, Windows side (netmon.scriptrunner.winapi, exec_windows, the pipe
server; architecture § IT.13.2–13.5, S8-D1 (6), (7)).

The pure parts run on every platform: struct layouts (x64), the MSVCRT command-line quoting,
the extension map, the environment block, the Job Object flags (never breakaway), the pipe DACL
and the client-SID check. The behaviour (Job Object tree kill and limits, the held file, the
named pipe) runs on Windows only: the Windows CI job S8-D6.
"""

from __future__ import annotations

import ctypes
import hashlib
import subprocess
import tempfile
import textwrap
from pathlib import Path

import pytest

from netmon.scriptrunner import winapi
from netmon.scriptrunner.exec_windows import (
    WinExecConfig,
    child_env,
    command_line,
    env_block,
    job_limits,
    quote_windows,
)
from netmon.scriptrunner.protocol import parse_request
from netmon.scriptrunner.server import pipe_sddl, windows_peer_refusal
from tests.conftest_scriptrunner import limits, needs_windows

# every test here runs in the Windows job S8-D6 (`-m windows`); the pure ones also elsewhere
pytestmark = pytest.mark.windows

x64 = pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason="64-bit layouts only")


@x64
def test_struct_layouts_match_x64_windows() -> None:
    assert ctypes.sizeof(winapi.JOBOBJECT_BASIC_LIMIT_INFORMATION) == 64
    assert ctypes.sizeof(winapi.IO_COUNTERS) == 48
    assert ctypes.sizeof(winapi.JOBOBJECT_EXTENDED_LIMIT_INFORMATION) == 144
    assert winapi.JOBOBJECT_EXTENDED_LIMIT_INFORMATION.ProcessMemoryLimit.offset == 112
    assert ctypes.sizeof(winapi.JOBOBJECT_BASIC_ACCOUNTING_INFORMATION) == 48
    assert winapi.JOBOBJECT_BASIC_ACCOUNTING_INFORMATION.ActiveProcesses.offset == 40
    assert ctypes.sizeof(winapi.STARTUPINFOW) == 104
    assert ctypes.sizeof(winapi.PROCESS_INFORMATION) == 24
    assert ctypes.sizeof(winapi.SECURITY_ATTRIBUTES) == 24
    assert ctypes.sizeof(winapi.ACCESS_ALLOWED_ACE) == 12
    assert winapi.ACCESS_ALLOWED_ACE.SidStart.offset == 8
    assert ctypes.sizeof(winapi.SID_AND_ATTRIBUTES) == 16


ARGS = [
    "plain",
    "with space",
    "",
    'quo"te',
    "back\\slash",
    "trailing\\",
    "trailing space\\",
    'end\\"q',
    "\\\\server\\share\\x y",
    "100%",
    "^caret",
    "a&b|c<d>e",
    "line\nbreak",
    "tab\there",
    "C:\\Program Files\\x\\",
    'mixed \\\\"\\ "',
]


@pytest.mark.parametrize("arg", ARGS)
def test_quoting_matches_the_msvcrt_rules(arg: str) -> None:
    """The reference implementation of the MSVCRT rules is CPython's subprocess.list2cmdline."""
    assert quote_windows([arg]) == subprocess.list2cmdline([arg])
    assert quote_windows(["x.exe", arg, "z"]) == subprocess.list2cmdline(["x.exe", arg, "z"])


def test_quoting_round_trips_through_the_parser() -> None:
    """CommandLineToArgvW's rules, implemented here, give the list back."""

    def parse(cmd: str) -> list[str]:
        out, cur, i, inq, have = [], [], 0, False, False
        while i < len(cmd):
            c = cmd[i]
            if c == "\\":
                j = i
                while j < len(cmd) and cmd[j] == "\\":
                    j += 1
                n = j - i
                if j < len(cmd) and cmd[j] == '"':
                    cur.append("\\" * (n // 2))
                    if n % 2:
                        cur.append('"')
                        j += 1
                    i = j
                else:
                    cur.append("\\" * n)
                    i = j
                have = True
                continue
            if c == '"':
                inq = not inq
                have = True
            elif c in " \t" and not inq:
                if have:
                    out.append("".join(cur))
                cur, have = [], False
            else:
                cur.append(c)
                have = True
            i += 1
        if have:
            out.append("".join(cur))
        return out

    assert parse(quote_windows(ARGS)) == ARGS


def test_command_lines_per_kind() -> None:
    py = r"C:\Program Files\NetworkMonitor\python\python.exe"
    app, cmd = command_line("exec", r"C:\scripts\tool.exe", ("a b",), py)
    assert app == r"C:\scripts\tool.exe" and cmd == r'C:\scripts\tool.exe "a b"'
    app, cmd = command_line("py", r"C:\scripts\check.py", ("--x",), py)
    assert app == py and cmd == f'"{py}" -I -B C:\\scripts\\check.py --x'
    app, cmd = command_line("ps1", r"C:\scripts\c.ps1", (), py)
    assert app.endswith("powershell.exe")
    assert cmd.endswith(
        "-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File C:\\scripts\\c.ps1"
    )
    with pytest.raises(ValueError):
        command_line("bat", "x.bat", (), py)


def run_req(**over: object):  # noqa: ANN201
    obj = {
        "protocol": 1,
        "op": "run",
        "run_id": "f" * 32,
        "path": "sub/check.py",
        "sha256": "a" * 64,
        "limits": limits(),
    }
    obj.update(over)
    return parse_request(obj)


def test_child_env_is_the_allow_list() -> None:
    cfg = WinExecConfig(
        scripts_dir=Path("C:/nm/scripts"), tmp_dir=Path("C:/tmp"), python="C:/py/python.exe"
    )
    env = child_env(run_req(env={"NETMON_SECRET_PW": "s", "NETMON_HOST": "h"}), cfg, "C:/tmp/run1")
    assert set(env) == {
        "PATH", "LANG", "TZ", "SystemRoot", "TEMP", "TMP", "NETMON_SECRET_PW", "NETMON_HOST",
        "NETMON_SCRIPT_PATH", "NETMON_SCRIPT_DIR",
    }  # fmt: skip
    assert env["TEMP"] == env["TMP"] == "C:/tmp/run1"


def test_env_block_is_sorted_and_double_nul_terminated() -> None:
    block = env_block({"b": "2", "A": "1", "c": "3"})
    assert block == "A=1\0b=2\0c=3\0\0"


def test_job_limits_never_allow_breakaway() -> None:
    flags, info = job_limits(run_req(limits=limits(cpu_s=7, memory_mb=300, max_processes=9)))
    assert not flags & (
        winapi.JOB_OBJECT_LIMIT_BREAKAWAY_OK | winapi.JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK
    )
    for f in (
        winapi.JOB_OBJECT_LIMIT_PROCESS_MEMORY,
        winapi.JOB_OBJECT_LIMIT_JOB_TIME,
        winapi.JOB_OBJECT_LIMIT_ACTIVE_PROCESS,
        winapi.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        winapi.JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION,
    ):
        assert flags & f
    assert info.BasicLimitInformation.LimitFlags == flags
    assert info.BasicLimitInformation.PerJobUserTimeLimit == 7 * 10_000_000
    assert info.BasicLimitInformation.ActiveProcessLimit == 9
    assert info.ProcessMemoryLimit == 300 << 20


def test_pipe_dacl() -> None:
    assert pipe_sddl(None) == "D:P(A;;GA;;;SY)(A;;GA;;;BA)"
    assert pipe_sddl("S-1-5-21-1-2-3-1001").endswith("(A;;GRGW;;;S-1-5-21-1-2-3-1001)")


@pytest.mark.parametrize(
    ("client", "allowed", "ok"),
    [
        (winapi.SID_SYSTEM, None, True),
        ("S-1-5-21-9-9-9-500", "S-1-5-21-9-9-9-500", True),
        ("S-1-5-21-9-9-9-501", "S-1-5-21-9-9-9-500", False),
        ("S-1-5-80-111", None, False),  # the runner's own virtual account
    ],
)
def test_windows_peer_check(client: str, allowed: str | None, ok: bool) -> None:
    refusal = windows_peer_refusal(client, allowed, own_sid="S-1-5-80-111")
    assert (refusal is None) == ok


# --- behaviour: Windows CI (S8-D6) ---------------------------------------------------------------

DETACH = textwrap.dedent(
    """
    import subprocess, sys, time
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                         creationflags=0x00000008 | 0x00000200)  # DETACHED_PROCESS | NEW_GROUP
    print(f"OK | grandchild_pid={p.pid}", flush=True)
    time.sleep(60)
    """
)


@needs_windows
def test_windows_job_kills_a_detached_grandchild(tmp_path: Path) -> None:  # pragma: no cover
    from netmon.scriptrunner.exec_windows import run_script

    root = tmp_path / "scripts"
    root.mkdir()
    (root / "detach.py").write_text(DETACH)
    sha = hashlib.sha256((root / "detach.py").read_bytes()).hexdigest()
    cfg = WinExecConfig(scripts_dir=root, tmp_dir=Path(tempfile.gettempdir()))
    req = run_req(
        path="detach.py", sha256=sha, require_admin_owned=False, limits=limits(timeout_s=2)
    )
    resp = run_script(req, cfg)
    assert resp["timed_out"] and resp["survivors"] == 0
    pid = int(resp["stdout"].split("grandchild_pid=")[1])
    cmd = ["tasklist", "/FI", f"PID eq {pid}"]
    try:
        # tasklist answers in about a second and starts nothing: 30 s means it hung, and the
        # S8-D6 job must fail on that, not sit until its 20-minute cancel
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout
    except subprocess.TimeoutExpired:
        pytest.fail(f"`{subprocess.list2cmdline(cmd)}` did not finish within 30 s", pytrace=False)
    assert str(pid) not in out


@needs_windows
def test_windows_held_file_cannot_be_written_during_a_run(
    tmp_path: Path,
) -> None:  # pragma: no cover
    from netmon.scriptrunner.exec_windows import HeldFile

    f = tmp_path / "x.py"
    f.write_text("print('x')\n")
    held = HeldFile(str(f), follow=False)
    try:
        with pytest.raises(PermissionError):
            f.write_text("print('changed')\n")
    finally:
        held.close()
    f.write_text("print('after')\n")  # writable again once the run is over


@needs_windows
def test_windows_batch_files_are_never_run(tmp_path: Path) -> None:  # pragma: no cover
    from netmon.scriptrunner.exec_windows import run_script

    root = tmp_path / "scripts"
    root.mkdir()
    (root / "x.bat").write_text("@echo hi\r\n")
    sha = hashlib.sha256((root / "x.bat").read_bytes()).hexdigest()
    resp = run_script(run_req(path="x.bat", sha256=sha, require_admin_owned=False),
                      WinExecConfig(root, Path(tempfile.gettempdir())))  # fmt: skip
    assert resp["reason"] == "not_runnable" and "never" in resp["detail"]


@needs_windows
def test_windows_job_memory_and_process_limits(tmp_path: Path) -> None:  # pragma: no cover
    from netmon.scriptrunner.exec_windows import run_script

    root = tmp_path / "scripts"
    root.mkdir()
    (root / "hog.py").write_text("b = bytearray(1 << 30)\nprint('OK')\n")
    (root / "many.py").write_text(
        "import subprocess, sys\nps = []\nfor _ in range(20):\n"
        "    try:\n"
        "        cmd = [sys.executable, '-c', 'import time; time.sleep(5)']\n"
        "        ps.append(subprocess.Popen(cmd))\n"
        "    except OSError:\n"
        "        print('CRITICAL - refused'); sys.exit(2)\n"
        "print('OK')\n"
    )
    cfg = WinExecConfig(scripts_dir=root, tmp_dir=Path(tempfile.gettempdir()))
    for name, lim, expect in (
        ("hog.py", limits(memory_mb=256), 1),
        ("many.py", limits(max_processes=4), 2),
    ):
        sha = hashlib.sha256((root / name).read_bytes()).hexdigest()
        resp = run_script(
            run_req(path=name, sha256=sha, require_admin_owned=False, limits=lim), cfg
        )
        assert resp["exit_code"] == expect, resp
