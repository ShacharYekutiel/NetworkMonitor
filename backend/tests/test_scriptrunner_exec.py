"""[infra-S8] S8-03: the POSIX executor (netmon.scriptrunner.exec_posix; architecture § IT.13.4,
IT.13.5; NL-3, NL-7, NL-8 and the network lead's conditions on the S8-D1 spikes).

Runs go through `run_isolated` (a forked per-run supervisor, as the server does), so pytest itself
never becomes a subreaper. The S8-Q0 fixtures of tests/sim/scripts run here under real limits,
the dangerous ones included. Tests that need a second UID or the RLIMIT_NPROC budget (which does
not apply to root) are in test_scriptrunner_server.py.
"""

from __future__ import annotations

import base64
import errno
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import textwrap
import urllib.parse
from pathlib import Path

import pytest

from netmon.infra.scripts.contract import parse_output

# POSIX only (fcntl, resource): skipped as a whole on Windows, where the S8-D6 job collects every
# tests/test_scriptrunner_*.py (`pytest --noconftest -m windows`)
exec_posix = pytest.importorskip(
    "netmon.scriptrunner.exec_posix", reason="POSIX executor (fcntl, resource): not on Windows"
)
ExecConfig, run_isolated, sweep = exec_posix.ExecConfig, exec_posix.run_isolated, exec_posix.sweep

from tests.conftest_scriptrunner import (  # noqa: E402
    BACKEND,
    FIXTURES,
    IS_ROOT,
    alive,
    force_kill,
    needs_linux,
    run_req,
    runs_from,
    scripts_tree,
    sha256_of,
    wait_for,
    write_exec,
)

pytestmark = needs_linux


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return scripts_tree(tmp_path)


@pytest.fixture
def cfg(root: Path, tmp_path: Path) -> ExecConfig:
    t = tmp_path / "runtmp"
    t.mkdir()
    return ExecConfig(scripts_dir=root, tmp_dir=t)


def run(cfg: ExecConfig, rel: str, **kw):  # noqa: ANN201
    return run_isolated(run_req(cfg.scripts_dir, rel, **kw), cfg)


def parsed(resp: dict, **kw):  # noqa: ANN201
    kw.setdefault("mask", lambda s: s)
    kw.setdefault("max_channels", 50)
    return parse_output(resp["stdout"], resp["exit_code"], signal=resp["signal"], **kw)


def pids_in(text: str, *names: str) -> list[int]:
    return [int(re.search(rf"{n}=(\d+)", text).group(1)) for n in names]  # type: ignore[union-attr]


# --- hash-then-run (IT.13.4, lead's condition 2) -------------------------------------------------

PROBE = textwrap.dedent(
    """\
    #!/bin/sh
    echo "OK - approved | zero=1"
    echo "argv0: $0"
    echo "target: $(readlink "$0")"
    echo "path: $NETMON_SCRIPT_PATH"
    echo "dir: $NETMON_SCRIPT_DIR"
    """
)


def test_shebang_script_runs_from_the_sealed_memfd(cfg: ExecConfig) -> None:
    """A `#!` script runs through the sealed copy: `$0` is /proc/self/fd/<n> and that descriptor
    is the memfd, not the file; NETMON_SCRIPT_PATH / _DIR name the approved file."""
    write_exec(cfg.scripts_dir / "sub" / "probe.sh", PROBE)
    (cfg.scripts_dir / "sub").chmod(0o755)
    resp = run(cfg, "sub/probe.sh")
    assert resp["result"] == "ran" and resp["exit_code"] == 0, resp
    out = resp["stdout"]
    assert out.startswith("OK - approved")
    assert re.search(r"^argv0: /proc/self/fd/\d+$", out, re.M)
    assert re.search(r"^target: /memfd:probe\.sh \(deleted\)$", out, re.M), out
    assert f"path: {cfg.scripts_dir / 'sub' / 'probe.sh'}\n" in out
    assert f"dir: {cfg.scripts_dir / 'sub'}\n" in out


# A plain ELF and a multi-call ELF (busybox / uutils style: it dispatches on argv[0]). Built here
# rather than taken from the system: on ubuntu-26.04 /bin/echo is the Rust coreutils, whose
# behaviour under an fd exec is not ours to test.
ELF_PROBE_C = r"""
#include <stdio.h>
#include <string.h>
int main(int argc, char **argv) {
    const char *name = strrchr(argv[0], '/');
    name = name ? name + 1 : argv[0];
    if (strcmp(name, "hello") == 0) { printf("OK - hello applet | argc=%d\n", argc); return 0; }
    if (strcmp(name, "bye") == 0) { printf("WARNING - bye applet | argc=%d\n", argc); return 1; }
    printf("argv0=%s\n", argv[0]);
    for (int i = 1; i < argc; i++) printf("arg=%s\n", argv[i]);
    return 0;
}
"""


@pytest.fixture(scope="module")
def elf_probe(tmp_path_factory: pytest.TempPathFactory) -> Path:
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("no C compiler here (the ELF fixtures are built from source)")
    d = tmp_path_factory.mktemp("elf")
    (d / "probe.c").write_text(ELF_PROBE_C)
    r = subprocess.run([cc, "-O2", "-o", str(d / "probe"), str(d / "probe.c")], capture_output=True)
    if r.returncode != 0:
        pytest.skip(f"cannot build the ELF fixture: {r.stderr.decode()[:200]}")
    return d / "probe"


def _install(cfg: ExecConfig, src: Path, rel: str) -> None:
    shutil.copy2(src, cfg.scripts_dir / rel)
    (cfg.scripts_dir / rel).chmod(0o755)


def test_elf_binary_runs_from_the_sealed_memfd_with_its_name_as_argv0(
    cfg: ExecConfig, elf_probe: Path
) -> None:
    """argv[0] is the script's file name (as an admin would run it), not /proc/self/fd/<n>;
    NETMON_SCRIPT_PATH carries the real path."""
    _install(cfg, elf_probe, "probe")
    resp = run(cfg, "probe", argv=["OK - elf | a=1", "two words"])
    assert resp["exit_code"] == 0, resp
    assert resp["stdout"] == "argv0=probe\narg=OK - elf | a=1\narg=two words\n"


@pytest.mark.parametrize("sealed", [True, False])
def test_multi_call_binary_dispatches_on_argv0(
    cfg: ExecConfig, elf_probe: Path, monkeypatch: pytest.MonkeyPatch, sealed: bool
) -> None:
    """A busybox-style binary installed under two names runs the right applet, from the sealed
    copy and from the open-fd fallback alike."""
    if not sealed:

        def no_memfd(*_a: object) -> int:
            raise PermissionError(errno.EACCES, "vm.memfd_noexec = 2")

        monkeypatch.setattr(exec_posix, "sealed_copy", no_memfd)
    sub = cfg.scripts_dir / "applets"
    sub.mkdir()
    sub.chmod(0o755)
    _install(cfg, elf_probe, "applets/hello")
    _install(cfg, elf_probe, "applets/bye")
    hello = run(cfg, "applets/hello", require_sealed_copy=sealed)
    bye = run(cfg, "applets/bye", argv=["x"], require_sealed_copy=sealed)
    assert (hello["exit_code"], hello["stdout"]) == (0, "OK - hello applet | argc=1\n"), hello
    assert (bye["exit_code"], bye["stdout"]) == (1, "WARNING - bye applet | argc=2\n"), bye


# System binaries from the sealed copy and the open-fd fallback: never skipped. On ubuntu-26.04
# /bin/echo (the Rust coreutils, an Ubuntu patch) refuses to run when its executable's file name
# is not the utility's name, and from the sealed copy that name is `/memfd:echo (deleted)` even
# with the memfd named after the script (CI, e1f0325). For such a binary the sealed variant
# checks the documented behaviour (IT.13.4: the run as it ended, the `sealed_exec_suspect` note,
# no fallback) and that the guide's `#!` wrapper runs it. If a system binary fails here, the
# message says why (exit, stderr, the real path, `file`, and whether the same binary works when
# started by its real path).
SYSTEM_BINARIES = [("/bin/echo", ["OK - echo | a=1"], "OK - echo | a=1\n")] + [
    (path, argv, out)
    for path, argv, out in (
        ("/usr/bin/true", [], ""),
        ("/usr/bin/printf", ["%s|%s\\n", "a", "b"], "a|b\n"),
    )
    if os.path.exists(path)
]


def _diagnose(binary: str, argv: list[str], resp: dict) -> str:
    real = os.path.realpath(binary)
    lines = [
        f"runner: exit={resp.get('exit_code')} signal={resp.get('signal')} "
        f"result={resp.get('result')} reason={resp.get('reason')} detail={resp.get('detail')}",
        f"runner stdout={resp.get('stdout')!r} stderr={resp.get('stderr')!r}",
        f"readlink -f {binary} = {real}",
    ]
    file_tool = shutil.which("file")
    if file_tool:
        out = subprocess.run([file_tool, "-b", real], capture_output=True, text=True, check=False)
        lines.append(f"file: {out.stdout.strip()}")
    direct = subprocess.run(
        [os.path.basename(binary), *argv], executable=real, capture_output=True, text=True,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "TZ": "UTC"}, check=False,
    )  # fmt: skip
    lines.append(
        f"by its real path: exit={direct.returncode} "
        f"stdout={direct.stdout!r} stderr={direct.stderr!r}"
    )
    return "\n".join(lines)


@pytest.mark.parametrize("sealed", [True, False], ids=["sealed_copy", "open_fd"])
@pytest.mark.parametrize(
    ("binary", "argv", "expected"),
    SYSTEM_BINARIES,
    ids=[os.path.basename(b[0]) for b in SYSTEM_BINARIES],
)
def test_system_binary_runs_under_the_runner(
    cfg: ExecConfig,
    monkeypatch: pytest.MonkeyPatch,
    binary: str,
    argv: list[str],
    expected: str,
    sealed: bool,
) -> None:
    name = os.path.basename(binary)
    shutil.copy2(os.path.realpath(binary), cfg.scripts_dir / name)
    (cfg.scripts_dir / name).chmod(0o755)
    if not sealed:

        def no_memfd(*_a: object) -> int:
            raise PermissionError(errno.EACCES, "vm.memfd_noexec = 2")

        monkeypatch.setattr(exec_posix, "sealed_copy", no_memfd)
    checks_name = sealed and _checks_its_executable_name(binary, argv)
    extra = {"limits": {"sealed_suspect_ms": 5000}} if checks_name else {}
    resp = run(cfg, name, argv=argv, require_sealed_copy=sealed, **extra)
    if checks_name:
        # IT.13.4: reported as it ended, with the hint; never run again from the open fd
        refused = (resp.get("result"), resp.get("stdout")) == ("ran", "") and resp.get(
            "exit_code"
        ) not in (0, None)
        assert refused, _diagnose(binary, argv, resp)
        assert "sealed_exec_suspect" in _notes(resp), _diagnose(binary, argv, resp)
        # the remedy in the setup guide: an approved `#!` wrapper, the program from its own path
        wrapper = f"{name}-wrapper"
        write_exec(cfg.scripts_dir / wrapper, f'#!/bin/sh\nexec {binary} "$@"\n')
        resp = run(cfg, wrapper, argv=argv, require_sealed_copy=True)
    ok = resp.get("exit_code") == 0 and resp.get("stdout") == expected
    assert ok, _diagnose(binary, argv, resp)


def _checks_its_executable_name(binary: str, argv: list[str]) -> bool:
    """True when `binary` refuses to run from an anonymous in-memory copy because its
    executable's file name (`/proc/self/exe` -> `/memfd:<name> (deleted)`) is not the utility's
    name (the Rust coreutils patch on ubuntu-26.04). Probed apart from the runner's code: a plain
    memfd named after the binary, exec'd through /proc/self/fd with argv[0] = its name and the
    test's arguments. (A renamed copy on disk is not enough: CI at 3807487 showed the patch
    accepts it, so the probe must use a memfd as the sealed copy does.)"""
    name = os.path.basename(binary)
    fd = os.memfd_create(name, 0)  # no MFD_CLOEXEC: the child execs it via /proc/self/fd
    try:
        with open(os.path.realpath(binary), "rb") as f:
            os.write(fd, f.read())
        out = subprocess.run(
            [name, *argv], executable=f"/proc/self/fd/{fd}", pass_fds=(fd,),
            capture_output=True, text=True, timeout=30,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, check=False,
        )  # fmt: skip
    finally:
        os.close(fd)
    return out.returncode != 0 and "does not match executable name" in out.stderr


EXE_PROBE_C = r"""
#include <stdio.h>
#include <unistd.h>
int main(int argc, char **argv) {
    char buf[4096];
    ssize_t n = readlink("/proc/self/exe", buf, sizeof buf - 1);
    buf[n < 0 ? 0 : n] = 0;
    printf("argv0=%s\nexe=%s\n", argv[0], buf);
    return 0;
}
"""


def test_proc_self_exe_under_the_sealed_copy(cfg: ExecConfig, tmp_path: Path) -> None:
    """What a binary that looks at /proc/self/exe sees (a candidate cause for multi-call tools
    that dispatch on it): the memfd, not the file. argv[0] stays the script's name."""
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("no C compiler here")
    (tmp_path / "exe.c").write_text(EXE_PROBE_C)
    subprocess.run(
        [cc, "-o", str(cfg.scripts_dir / "exeprobe"), str(tmp_path / "exe.c")], check=True
    )
    (cfg.scripts_dir / "exeprobe").chmod(0o755)
    resp = run(cfg, "exeprobe")
    assert resp["stdout"] == "argv0=exeprobe\nexe=/memfd:exeprobe (deleted)\n", resp


def test_memfd_name_is_the_file_name_cut_to_249_bytes() -> None:
    """The memfd is named after the script's file name; a name over the kernel's 249 bytes is
    cut on a UTF-8 character boundary (never EINVAL, never a broken character)."""
    assert exec_posix.memfd_name("sub/check_disk") == "check_disk"
    assert exec_posix.memfd_name("a" * 249) == "a" * 249
    assert exec_posix.memfd_name("a" * 255) == "a" * 249
    cut = exec_posix.memfd_name("é" * 127)  # 254 bytes: 124 characters (248 bytes) fit
    assert cut == "é" * 124 and len(cut.encode()) == 248
    assert exec_posix.memfd_name("ab" + "€" * 83) == "ab" + "€" * 82  # 251 -> 248 bytes


def test_long_file_name_runs_from_a_memfd_with_the_cut_name(cfg: ExecConfig) -> None:
    """A 255-byte file name (the longest a file system allows) runs from the sealed copy; the
    memfd carries its first 249 bytes."""
    name = "p" * 252 + ".sh"
    write_exec(cfg.scripts_dir / name, PROBE)
    resp = run(cfg, name)
    assert resp["result"] == "ran" and resp["exit_code"] == 0, resp
    assert f"\ntarget: /memfd:{'p' * 249} (deleted)\n" in resp["stdout"], resp


# A program that checks its own executable name, as the Rust coreutils do: from the sealed copy
# /proc/self/exe is "/memfd:<name> (deleted)", so it refuses at once with no stdout.
SELF_CHECK_C = r"""
#include <stdio.h>
#include <string.h>
#include <unistd.h>
int main(int argc, char **argv) {
    char exe[4096];
    ssize_t n = readlink("/proc/self/exe", exe, sizeof exe - 1);
    exe[n < 0 ? 0 : n] = 0;
    const char *e = strrchr(exe, '/'), *a = strrchr(argv[0], '/');
    e = e ? e + 1 : exe;
    a = a ? a + 1 : argv[0];
    if (argc > 1 && strcmp(argv[1], "fail") == 0) return 1;
    if (argc > 1 && strcmp(argv[1], "slow") == 0) { usleep(400000); return 1; }
    if (strcmp(e, a) != 0) {
        fprintf(stderr, "Security violation: %s does not match executable name: %s\n", a, exe);
        return 1;
    }
    printf("OK - self check | exe=%s\n", e);
    return 0;
}
"""


@pytest.fixture(scope="module")
def self_check(tmp_path_factory: pytest.TempPathFactory) -> Path:
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("no C compiler here (the ELF fixtures are built from source)")
    d = tmp_path_factory.mktemp("selfcheck")
    (d / "selfcheck.c").write_text(SELF_CHECK_C)
    r = subprocess.run(
        [cc, "-O2", "-o", str(d / "selfcheck"), str(d / "selfcheck.c")], capture_output=True
    )
    if r.returncode != 0:
        pytest.skip(f"cannot build the ELF fixture: {r.stderr.decode()[:200]}")
    return d / "selfcheck"


def _notes(resp: dict) -> list[str]:
    return [n["code"] for n in resp["notes"]]


def test_sealed_exec_suspect_note_for_an_elf_that_refuses_the_sealed_copy(
    cfg: ExecConfig, self_check: Path
) -> None:
    """IT.13.4: an ELF that exits non-zero at once with no stdout from the sealed copy gets the
    `sealed_exec_suspect` note. Only a note: the run is reported as it ended (exit 1, its
    stderr), and it was not run again from the open fd (that run would have printed OK)."""
    _install(cfg, self_check, "selfcheck")
    resp = run(cfg, "selfcheck", limits={"sealed_suspect_ms": 5000})
    assert (resp["result"], resp["exit_code"], resp["stdout"]) == ("ran", 1, ""), resp
    assert "does not match executable name: /memfd:selfcheck (deleted)" in resp["stderr"]
    assert {"code": "sealed_exec_suspect", "n": 1, "run_id": resp["run_id"]} in resp["notes"]


def test_sealed_exec_suspect_off_with_the_setting_zero(cfg: ExecConfig, self_check: Path) -> None:
    _install(cfg, self_check, "selfcheck")
    resp = run(cfg, "selfcheck", limits={"sealed_suspect_ms": 0})
    assert resp["exit_code"] == 1 and "sealed_exec_suspect" not in _notes(resp), resp


def test_sealed_exec_suspect_window_defaults_to_100_ms(cfg: ExecConfig) -> None:
    """Without `sealed_suspect_ms` in the request, the setting's default (100 ms) applies."""
    write_exec(cfg.scripts_dir / "x.sh", "#!/bin/sh\n")
    assert run_req(cfg.scripts_dir, "x.sh").limits.sealed_suspect_ms == 100
    lim = {"sealed_suspect_ms": 0}
    assert run_req(cfg.scripts_dir, "x.sh", limits=lim).limits.sealed_suspect_ms == 0


@pytest.mark.parametrize(
    ("argv", "why"),
    [(["slow"], "fails after the window"), ([], "exits 0 from the open fd")],
)
def test_no_sealed_exec_suspect_note_when_slow_or_open_fd(
    cfg: ExecConfig,
    self_check: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    why: str,
) -> None:
    _install(cfg, self_check, "selfcheck")
    if not argv:

        def no_memfd(*_a: object) -> int:
            raise PermissionError(errno.EACCES, "vm.memfd_noexec = 2")

        monkeypatch.setattr(exec_posix, "sealed_copy", no_memfd)
        resp = run(cfg, "selfcheck", require_sealed_copy=False)
        assert resp["exit_code"] == 0 and resp["stdout"].startswith("OK - self check"), resp
    else:
        resp = run(cfg, "selfcheck", argv=argv, limits={"sealed_suspect_ms": 100})
        assert resp["exit_code"] == 1, resp
    assert "sealed_exec_suspect" not in _notes(resp), why


def test_no_sealed_exec_suspect_note_for_a_fast_failure_from_the_open_fd(
    cfg: ExecConfig, self_check: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hint is about the sealed copy only: the same fast silent failure from the open fd
    gets no note."""

    def no_memfd(*_a: object) -> int:
        raise PermissionError(errno.EACCES, "vm.memfd_noexec = 2")

    monkeypatch.setattr(exec_posix, "sealed_copy", no_memfd)
    _install(cfg, self_check, "selfcheck")
    resp = run(
        cfg, "selfcheck", argv=["fail"], require_sealed_copy=False,
        limits={"sealed_suspect_ms": 5000},
    )  # fmt: skip
    assert resp["exit_code"] == 1 and "sealed_exec_suspect" not in _notes(resp), resp


def test_no_sealed_exec_suspect_note_with_stdout_or_for_a_script(
    cfg: ExecConfig, elf_probe: Path
) -> None:
    """An ELF that fails at once but prints (a plugin's CRITICAL) and a `#!` script that fails
    at once with no output get no note: the hint is for silent ELF programs only."""
    _install(cfg, elf_probe, "bye")
    bye = run(cfg, "bye", limits={"sealed_suspect_ms": 5000})
    assert bye["exit_code"] == 1 and bye["stdout"], bye
    write_exec(cfg.scripts_dir / "quiet.sh", "#!/bin/sh\nexit 2\n")
    quiet = run(cfg, "quiet.sh", limits={"sealed_suspect_ms": 5000})
    assert quiet["exit_code"] == 2 and quiet["stdout"] == "", quiet
    assert "sealed_exec_suspect" not in _notes(bye) + _notes(quiet)


def test_shebang_script_gets_its_arguments_after_the_change(cfg: ExecConfig) -> None:
    """For a #! script the kernel hands the interpreter the script as /proc/self/fd/<n> and the
    request's arguments after it, unchanged."""
    write_exec(
        cfg.scripts_dir / "args.sh",
        '#!/bin/sh\necho "OK - $# args | n=$#"\nfor a in "$@"; do echo "arg=$a"; done\n'
        'case "$0" in /proc/self/fd/*) echo fd ;; *) echo "not fd: $0" ;; esac\n',
    )
    resp = run(cfg, "args.sh", argv=["a b", "-x", ""])
    assert resp["stdout"] == "OK - 3 args | n=3\narg=a b\narg=-x\narg=\nfd\n", resp


def _write_after_hash(monkeypatch: pytest.MonkeyPatch, target: Path, text: str) -> None:
    """Make the in-place write happen right after the runner hashed (same inode, same length)."""
    real = exec_posix.hash_fd

    def hash_then_write(fd: int, max_bytes: int):  # noqa: ANN202
        out = real(fd, max_bytes)
        with open(target, "r+b") as f:
            f.write(text.encode())
        return out

    monkeypatch.setattr(exec_posix, "hash_fd", hash_then_write)


def test_in_place_write_after_the_hash_does_not_reach_a_sealed_run(
    cfg: ExecConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = write_exec(cfg.scripts_dir / "probe.sh", "#!/bin/sh\necho approved\n")
    _write_after_hash(monkeypatch, script, "#!/bin/sh\necho INPLACE!\n")
    resp = run(cfg, "probe.sh")
    assert resp["stdout"] == "approved\n"
    assert script.read_text() == "#!/bin/sh\necho INPLACE!\n"  # the write happened


def test_open_fd_fallback_lets_an_in_place_write_in(
    cfg: ExecConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Documented weakness of `open_fd` (custom_scripts_require_sealed_copy OFF and memfds not
    executable): the same inode can be written after the hash."""
    script = write_exec(cfg.scripts_dir / "probe.sh", "#!/bin/sh\necho approved\n")

    def no_memfd(*_a: object) -> int:
        raise PermissionError(errno.EACCES, "vm.memfd_noexec = 2")

    monkeypatch.setattr(exec_posix, "sealed_copy", no_memfd)
    _write_after_hash(monkeypatch, script, "#!/bin/sh\necho INPLACE!\n")
    resp = run(cfg, "probe.sh", require_sealed_copy=False)
    assert resp["stdout"] == "INPLACE!\n"


def test_sealed_copy_required_and_unavailable_is_refused(
    cfg: ExecConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_exec(cfg.scripts_dir / "probe.sh", "#!/bin/sh\necho ran\n")

    def no_memfd(*_a: object) -> int:
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(exec_posix, "sealed_copy", no_memfd)
    resp = run(cfg, "probe.sh")
    assert resp["result"] == "refused" and resp["reason"] == "not_runnable"
    assert "custom_scripts_require_sealed_copy" in resp["detail"]


def test_changed_file_is_refused_and_nothing_runs(cfg: ExecConfig, tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    script = write_exec(cfg.scripts_dir / "probe.sh", f"#!/bin/sh\ntouch {marker}\n")
    approved = sha256_of(script)
    write_exec(script, f"#!/bin/sh\ntouch {marker}  \n")
    resp = run(cfg, "probe.sh", sha256=approved)
    assert resp == {"result": "refused", "reason": "script_changed", "detail": resp["detail"]}
    assert not marker.exists()


def test_the_memfd_is_sealed() -> None:
    r, w = os.pipe()
    os.write(w, b"#!/bin/sh\n")
    os.close(w)
    src = os.memfd_create("src")
    os.write(src, b"#!/bin/sh\necho x\n")
    m = exec_posix.sealed_copy(src, 1 << 20)
    try:
        import fcntl

        assert fcntl.fcntl(m, exec_posix.F_GET_SEALS) == exec_posix.SEALS
        with pytest.raises(PermissionError):
            os.pwrite(m, b"y", 0)
        assert not fcntl.fcntl(m, fcntl.F_GETFD) & fcntl.FD_CLOEXEC  # inherited by the exec
    finally:
        for f in (m, src, r):
            os.close(f)


# --- refusals ----------------------------------------------------------------------------------


def test_refusals(cfg: ExecConfig, tmp_path: Path) -> None:
    d = cfg.scripts_dir
    write_exec(d / "plain.txt", "just text, no shebang\n")
    write_exec(d / "noexec.sh", "#!/bin/sh\necho x\n", mode=0o644)
    outside = write_exec(tmp_path / "outside.sh", "#!/bin/sh\necho outside\n")
    (d / "link.sh").symlink_to(outside)
    (d / "linkdir").symlink_to(tmp_path)
    cases = {
        "missing.sh": ("script_missing", None),
        "nodir/x.sh": ("script_missing", None),
        "noexec.sh": ("not_runnable", "execute"),
        "plain.txt": ("not_runnable", "ENOEXEC"),
        "link.sh": ("not_runnable", "symbolic link"),
        "linkdir/outside.sh": ("not_runnable", "symbolic link"),
    }
    for rel, (reason, detail) in cases.items():
        target = d / rel
        sha = (
            sha256_of(outside)
            if "link" in rel
            else (sha256_of(target) if target.exists() else "0" * 64)
        )
        resp = run(cfg, rel, sha256=sha)
        assert resp["result"] == "refused" and resp["reason"] == reason, (rel, resp)
        if detail:
            assert detail in resp["detail"], (rel, resp)


def test_followed_symlink_runs_the_target(cfg: ExecConfig, tmp_path: Path) -> None:
    outside = write_exec(tmp_path / "outside.sh", "#!/bin/sh\necho outside\n")
    (cfg.scripts_dir / "link.sh").symlink_to(outside)
    resp = run(
        cfg, "link.sh", sha256=sha256_of(outside), follow_symlinks=True, require_admin_owned=False
    )
    assert resp["stdout"] == "outside\n"


def test_too_large_is_refused(cfg: ExecConfig) -> None:
    write_exec(cfg.scripts_dir / "big.sh", "#!/bin/sh\n" + "#" * 4096 + "\necho x\n")
    resp = run(cfg, "big.sh", limits={"max_file_bytes": 1024})
    assert resp["reason"] == "not_runnable" and "custom_scripts_max_file_mb" in resp["detail"]


@pytest.mark.skipif(not IS_ROOT, reason="needs root to give the file to another owner")
@pytest.mark.parametrize(
    ("change", "word"), [("owner", "owned by UID"), ("mode", "writable by group or others")]
)
def test_admin_owned_check(cfg: ExecConfig, change: str, word: str) -> None:
    script = write_exec(cfg.scripts_dir / "probe.sh", "#!/bin/sh\necho x\n")
    if change == "owner":
        os.chown(script, 4321, 4321)
    else:
        script.chmod(0o775)
    resp = run(cfg, "probe.sh", require_admin_owned=True)
    assert resp["reason"] == "not_runnable" and word in resp["detail"]
    ok = run(cfg, "probe.sh", require_admin_owned=False)
    assert ok["stdout"] == "x\n"


# --- environment, stdin, working directory (IT.13.5) ---------------------------------------------

ENV_DUMP = "#!/usr/bin/env python3\nimport json, os\nprint(json.dumps(dict(os.environ)))\n"


def test_env_allow_list(cfg: ExecConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    """NL-7 (b): the child's environment is exactly the allow-list, whatever the runner has."""
    monkeypatch.setenv("S8_RUNNER_ONLY_MARKER", "must-not-reach-the-child")
    monkeypatch.setenv("DATABASE_URL", "postgresql://marker")
    write_exec(cfg.scripts_dir / "env.py", ENV_DUMP)
    resp = run(
        cfg, "env.py",
        env={"NETMON_ARG_FOO": "bar", "NETMON_SECRET_TOKEN": "s3", "NETMON_HOST": "h1"},
    )  # fmt: skip
    env = json.loads(resp["stdout"])
    assert env == {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "TZ": "UTC",
        "NETMON_ARG_FOO": "bar",
        "NETMON_SECRET_TOKEN": "s3",
        "NETMON_HOST": "h1",
        "NETMON_SCRIPT_PATH": str(cfg.scripts_dir / "env.py"),
        "NETMON_SCRIPT_DIR": str(cfg.scripts_dir),
    }


def test_env_names_outside_the_allow_list_are_rejected(cfg: ExecConfig) -> None:
    from netmon.scriptrunner.protocol import BadRequest

    for name in ("LD_PRELOAD", "PATH", "NETMON_SCRIPT_PATH", "netmon_arg_x", "PYTHONPATH"):
        with pytest.raises(BadRequest):
            run_req(cfg.scripts_dir, "nagios_ok.sh", env={name: "x"})


def test_working_directory_is_private_and_removed(cfg: ExecConfig) -> None:
    write_exec(
        cfg.scripts_dir / "cwd.sh",
        "#!/bin/sh\npwd\nstat -c %a .\necho data > f.txt\nmkdir ro && chmod 500 ro\n",
    )
    resp = run(cfg, "cwd.sh")
    cwd, mode = resp["stdout"].split()
    assert Path(cwd).parent == cfg.tmp_dir and mode == "700"
    assert not Path(cwd).exists()


def _can_create_in(d: Path) -> bool:
    """Whether this process (the user the child runs as here) can create a file in `d`, as
    writer.py does (O_CREAT | O_EXCL)."""
    p = d / f".probe-{secrets.token_hex(4)}"
    try:
        os.close(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:
        return False
    p.unlink()
    return True


def test_writer_fixture(cfg: ExecConfig) -> None:
    resp = run(cfg, "writer.py")
    res = parsed(resp)
    assert res.channels and {c.key: c.value for c in res.channels}["cwd_write"] == 1.0
    # the fixture probes NETMON_SCRIPT_DIR (b247a42). Here the child runs as the test's own user,
    # which owns the test's scripts directory: writable for root and non-root alike. The expected
    # value follows the directory's real permissions (the dedicated runner UID cannot write a real
    # scripts directory: test_scriptrunner_server::test_run_as_the_runner_uid)
    writable = _can_create_in(cfg.scripts_dir)
    assert {c.key: c.value for c in res.channels}["own_dir_write"] == (1.0 if writable else 0.0)


def test_stdin_is_written_then_closed(cfg: ExecConfig) -> None:
    write_exec(cfg.scripts_dir / "cat.sh", "#!/bin/sh\ncat\necho done\n")
    big = "x" * 300_000 + "\n"  # more than a pipe buffer
    resp = run(cfg, "cat.sh", stdin=big, limits={"stdout_max": 400_000})
    assert resp["stdout"] == big + "done\n"
    resp = run(cfg, "cat.sh")  # no stdin: /dev/null, EOF at once
    assert resp["stdout"] == "done\n"


def test_stdin_ignored_by_the_script(cfg: ExecConfig) -> None:
    resp = run(cfg, "nagios_ok.sh", stdin="y" * 300_000)
    assert resp["exit_code"] == 0 and resp["stdout"].startswith("OK")


# --- masking (NL-3, NL-7 (a)) -------------------------------------------------------------------


@pytest.mark.parametrize("via", ["env", "stdin"])
def test_secret_echoer_is_masked_in_every_form(cfg: ExecConfig, via: str) -> None:
    secret = "Sx" + secrets.token_hex(6) + "/é+&"
    user = "svc-" + secrets.token_hex(3)
    forms = [
        secret,
        base64.b64encode(secret.encode()).decode(),
        urllib.parse.quote(secret, safe=""),
        json.dumps(secret)[1:-1],
        base64.b64encode(f"{user}:{secret}".encode()).decode(),
    ]
    if via == "env":
        resp = run(
            cfg, "secret_echoer.py",
            env={"NETMON_SECRET_MARKER": secret, "NETMON_ARG_USER": user}, mask=[secret],
        )  # fmt: skip
    else:
        doc = {"secrets": {"marker": secret}, "args": {"user": user}}
        resp = run(cfg, "secret_echoer.py", stdin=json.dumps(doc), mask=[secret])
    blob = resp["stdout"] + resp["stderr"]
    assert resp["exit_code"] == 0
    for f in forms:
        assert f not in blob, f
    assert secret[2:10] not in blob
    assert blob.count("********") >= 6
    res = parsed(resp)  # the perf label is masked before the parser sees it
    assert res.ok and all(secret not in c.label for c in res.channels)
    assert "label ********" in [c.label for c in res.channels]


def test_secret_straddling_the_output_cap_is_masked(cfg: ExecConfig) -> None:
    secret = "Z" + secrets.token_hex(10)
    write_exec(
        cfg.scripts_dir / "edge.sh",
        '#!/bin/sh\nprintf "%s" "$(printf "x%.0s" $(seq 1 1021))"\n'
        'printf "%s\\n" "$NETMON_SECRET_S"\n',
    )
    resp = run(
        cfg, "edge.sh", env={"NETMON_SECRET_S": secret}, mask=[secret], limits={"stdout_max": 1024}
    )
    assert resp["stdout_truncated"] is True
    assert resp["stdout"] == "x" * 1021 + "********"
    assert secret[:3] not in resp["stdout"]


# --- output caps (NL-8) -------------------------------------------------------------------------


def test_big_output_is_cut_visibly(cfg: ExecConfig) -> None:
    resp = run(cfg, "big_output.py", limits={"stdout_max": 65536})
    assert resp["stdout_truncated"] is True
    assert len(resp["stdout"].encode()) == 65536
    assert "end of output" not in resp["stdout"]
    res = parsed(resp)
    assert res.ok and "tail" not in {c.key for c in res.channels}  # missing, not invented
    whole = run(cfg, "big_output.py", limits={"stdout_max": 2 * 1024 * 1024})
    assert whole["stdout_truncated"] is False and len(whole["stdout"]) == 1024 * 1024


def test_stderr_cap(cfg: ExecConfig) -> None:
    write_exec(
        cfg.scripts_dir / "err.sh", "#!/bin/sh\nhead -c 50000 /dev/zero | tr '\\0' e >&2\necho OK\n"
    )
    resp = run(cfg, "err.sh", limits={"stderr_max": 100})
    assert resp["stderr"] == "e" * 100 and resp["stderr_truncated"] is True
    assert resp["stdout"] == "OK\n" and resp["stdout_truncated"] is False
    zero = run(cfg, "err.sh", limits={"stderr_max": 0})
    assert zero["stderr"] == "" and zero["stderr_truncated"] is True


def test_binary_output_fits_the_frame(cfg: ExecConfig) -> None:
    """Control bytes become 6-byte JSON escapes: the text is cut so the frame stays within
    stdout_max + stderr_max + 64 KiB (IT.13.3), and marked truncated."""
    write_exec(
        cfg.scripts_dir / "ctl.sh", "#!/bin/sh\nhead -c 200000 /dev/zero | tr '\\0' '\\001'\n"
    )
    resp = run(cfg, "ctl.sh", limits={"stdout_max": 200_000})
    size = len(json.dumps(resp["stdout"], ensure_ascii=False).encode())
    assert size <= 200_000 + 16 * 1024 and resp["stdout_truncated"] is True


# --- exit codes, signals, limits ----------------------------------------------------------------


def test_exit_code_and_signal(cfg: ExecConfig) -> None:
    resp = run(cfg, "exit4.sh")
    assert (resp["exit_code"], resp["signal"], resp["killed_reason"]) == (4, None, None)
    resp = run(cfg, "die_by_signal.sh")
    assert (resp["exit_code"], resp["signal"]) == (None, signal.SIGUSR1)


def test_cpu_limit(cfg: ExecConfig) -> None:
    resp = run(cfg, "cpu_spin.py", limits={"cpu_s": 1, "timeout_s": 20})
    assert resp["signal"] in (signal.SIGXCPU, signal.SIGKILL)
    assert resp["killed_reason"] == "cpu" and not resp["timed_out"]
    assert parsed(resp).failure.code == "signal"  # type: ignore[union-attr]


def test_memory_limit_is_rlimit_data(cfg: ExecConfig) -> None:
    resp = run(cfg, "memory_hog.py", env={"NETMON_ARG_MB": "768"}, limits={"memory_mb": 256})
    assert resp["exit_code"] == 1 and "memory refused after" in resp["stderr"]
    ok = run(cfg, "memory_hog.py", env={"NETMON_ARG_MB": "128"}, limits={"memory_mb": 512})
    assert ok["exit_code"] == 0 and ok["stdout"].startswith("OK - allocated 128 MB")


@pytest.fixture(scope="module")
def runtimes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """A Go binary and a Java launcher script that allocate 1 GiB with the argument `hog`."""
    d = tmp_path_factory.mktemp("rt")
    d.chmod(0o755)
    out: dict[str, Path] = {}
    go = shutil.which("go")
    if go:
        (d / "probe.go").write_text(
            'package main\nimport ("fmt"; "os")\nfunc main() {\n if len(os.Args) > 1 {\n'
            "  b := make([]byte, 1<<30)\n  for i := range b { b[i] = 1 }\n }\n"
            ' fmt.Println("OK - go | started=1")\n}\n'
        )
        env = {**os.environ, "GOCACHE": str(d / "gocache"), "GO111MODULE": "off", "GOFLAGS": ""}
        r = subprocess.run(
            [go, "build", "-o", str(d / "goprobe"), str(d / "probe.go")],
            env=env, capture_output=True, timeout=300, check=False,
        )  # fmt: skip
        if r.returncode == 0:
            out["go"] = d / "goprobe"
    javac, java = shutil.which("javac"), "/usr/bin/java"
    if javac and os.path.exists(java):
        (d / "Probe.java").write_text(
            "public class Probe { public static void main(String[] a) {"
            " byte[] b = new byte[a.length > 0 ? 1 << 30 : 16 << 20]; b[1] = 1;"
            ' System.out.println("OK - java | started=1"); } }\n'
        )
        r = subprocess.run(
            [javac, "-d", str(d), str(d / "Probe.java")], capture_output=True, timeout=120
        )
        if r.returncode == 0:
            out["java"] = write_exec(
                d / "javaprobe.sh",
                f'#!/bin/sh\nexec {java} -XX:ErrorFile=/dev/null -Xshare:off -cp {d} Probe "$@"\n',
            )
    return out


@pytest.mark.parametrize("name", ["go", "java"])
def test_go_and_java_start_under_rlimit_data_and_a_1gib_allocation_fails(
    cfg: ExecConfig, runtimes: dict[str, Path], name: str
) -> None:
    """Lead's condition 4 (S8-D1 (3)): RLIMIT_DATA 512 MiB lets Go and Java start (RLIMIT_AS
    would not) and still stops a 1 GiB allocation."""
    if name not in runtimes:
        pytest.skip(f"{name} toolchain not available here")
    shutil.copy2(runtimes[name], cfg.scripts_dir / name)
    (cfg.scripts_dir / name).chmod(0o755)
    lim = {"memory_mb": 512, "timeout_s": 60, "max_processes": 256}
    resp = run(cfg, name, limits=lim)
    assert resp["exit_code"] == 0 and resp["stdout"].startswith(f"OK - {name}"), resp
    hog = run(cfg, name, argv=["hog"], limits=lim)
    assert hog["exit_code"] != 0 or hog["signal"] is not None, hog


# --- the tree kill (lead's condition 1, NL-8) -------------------------------------------------


def _term_ignoring(cfg: ExecConfig, **lim: object) -> tuple[dict, list[int]]:
    resp = run(
        cfg, "term_ignoring.py", env={"NETMON_ARG_SECONDS": "30"},
        limits={"timeout_s": 1.5, "kill_grace_s": 0.3, "kill_deadline_s": 5, **lim},
    )  # fmt: skip
    return resp, pids_in(resp["stdout"], "child_pid", "grandchild_pid")


def test_timeout_kills_a_setsid_grandchild_ignoring_term_subreaper_mode(cfg: ExecConfig) -> None:
    resp, pids = _term_ignoring(cfg)
    try:
        assert resp["timed_out"] and resp["killed_reason"] == "timeout"
        assert resp["survivors"] == 0
        assert not any(alive(p) for p in pids)
        # bounded by timeout + grace + kill deadline (+ slack for a loaded box), never open-ended
        assert resp["duration_ms"] < (1.5 + 0.3 + 5 + 10) * 1000
    finally:
        force_kill(*pids, scripts=cfg.scripts_dir)


def test_survivors_are_counted_and_bounded(
    cfg: ExecConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process the sweep cannot kill (simulated: SIGKILL is not delivered) is reported as a
    survivor once custom_scripts_kill_deadline_s is over, never waited for forever."""
    blocked = {signal.SIGKILL}
    real = exec_posix._KILL
    monkeypatch.setattr(exec_posix, "_KILL", lambda p, s: None if s in blocked else real(p, s))
    resp, pids = _term_ignoring(cfg, kill_deadline_s=0.5)
    try:
        assert resp["timed_out"] and resp["survivors"] == 2
        assert resp["leftover_killed"] == 0  # a timeout, not a leftover
        assert {"code": "survivors", "n": 2, "run_id": resp["run_id"]} in resp["notes"]
        # both were alive at the deadline (survivors == 2). Once the supervisor has ended, the
        # kernel's PR_SET_PDEATHSIG kills its direct child (the script, pids[0]): only the
        # setsid grandchild really outlives the run (that is what the server's sweep is for)
        child, grandchild = pids
        assert alive(grandchild)
        assert wait_for(lambda: not alive(child), 5)
        assert resp["duration_ms"] < (1.5 + 0.3 + 0.5 + 10) * 1000  # bounded by the deadline
    finally:
        force_kill(*pids, scripts=cfg.scripts_dir)


def test_force_kill_spares_a_reused_pid(tmp_path: Path) -> None:
    """Test teardown: a pid read from a finished run may belong to another test's process by
    now (pid_max 32768, parallel runs on one box). force_kill(..., scripts=) only kills a
    process whose environment names that run's scripts folder."""
    mine, other = tmp_path / "mine", tmp_path / "other"
    folders = (("mine", mine), ("other", other))
    procs = {
        name: subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            env={"NETMON_SCRIPT_PATH": f"{folder}/x.sh"},
        )
        for name, folder in folders
    }
    try:
        # the environment is the new one only once the child has called execve
        assert wait_for(lambda: all(runs_from(procs[n].pid, f) for n, f in folders), 10)
        force_kill(procs["mine"].pid, procs["other"].pid, scripts=mine)
        assert procs["mine"].wait(10) == -signal.SIGKILL
        assert procs["other"].poll() is None
    finally:
        for p in procs.values():
            p.kill()
            p.wait()


def test_sweep_unit_unkillable_process() -> None:
    now = [0.0]
    killed: list[int] = []
    n = sweep(
        targets=lambda: [7, 8],
        kill=killed.append,
        reap=lambda: None,
        alive=lambda p: p == 8 or len(killed) < 2,
        deadline_s=1.0,
        clock=lambda: now[0],
        pause=lambda s: now.__setitem__(0, now[0] + 0.25),
    )
    assert n == 1 and now[0] >= 1.0 and killed.count(8) >= 4


FORK_RACER = textwrap.dedent(
    """\
    #!/usr/bin/env python3
    # forks as fast as it can while ignoring TERM; each child forks once more and exits, so new
    # processes keep appearing (and re-parenting) while the sweep runs. Bounded: 20 s.
    import os, signal, sys, time
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    end = time.monotonic() + 20
    print("OK - racing | started=1", flush=True)
    while time.monotonic() < end:
        try:
            pid = os.fork()
        except OSError:
            time.sleep(0.001)
            continue
        if pid == 0:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            try:
                if os.fork() == 0:
                    time.sleep(0.05)
            except OSError:
                pass
            os._exit(0)
        try:
            os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            pass
    """
)


def _with_marker(marker: str) -> list[int]:
    out = []
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                with open(f"/proc/{p}/cmdline", "rb") as f:
                    if marker.encode() in f.read() and alive(int(p)):
                        out.append(int(p))
            except OSError:
                pass
    return out


def test_fork_racing_the_sweep_leaves_no_child(cfg: ExecConfig) -> None:
    write_exec(cfg.scripts_dir / "racer.py", FORK_RACER)
    marker = "racer-" + secrets.token_hex(4)
    resp = run(
        cfg, "racer.py", argv=[marker],
        limits={"timeout_s": 1.0, "kill_grace_s": 0.2, "kill_deadline_s": 10, "max_processes": 512},
    )  # fmt: skip
    try:
        assert resp["timed_out"] and resp["survivors"] == 0
        assert wait_for(lambda: _with_marker(marker) == [], 5)
    finally:
        force_kill(*_with_marker(marker), scripts=cfg.scripts_dir)


def test_leftovers_after_a_normal_end_are_killed(cfg: ExecConfig) -> None:
    """A daemon that closed its stdio outlives the script: the run still ends with nothing left."""
    write_exec(
        cfg.scripts_dir / "daemon.sh",
        "#!/bin/sh\n(trap '' TERM; exec sleep 60) </dev/null >/dev/null 2>&1 &\n"
        'echo "OK | pid=$!"\n',
    )
    resp = run(cfg, "daemon.sh")
    (pid,) = pids_in(resp["stdout"], "pid")
    try:
        assert resp["exit_code"] == 0 and not resp["timed_out"]
        assert resp["survivors"] == 0 and not alive(pid)
        assert resp["leftover_killed"] == 1 and resp["orphans_killed"] == 0
        assert resp["notes"] == [{"code": "leftover_killed", "n": 1, "run_id": resp["run_id"]}]
    finally:
        force_kill(pid, scripts=cfg.scripts_dir)


CGROUP_DRIVER = textwrap.dedent(
    """
    import json, os, signal, sys
    from pathlib import Path
    from netmon.scriptrunner import cgroup, exec_posix
    from netmon.scriptrunner.protocol import parse_request
    obj = json.loads(sys.argv[1])
    deleg = cgroup.detect(sys.argv[2])
    if os.environ.get("NO_SWEEP_KILL"):
        real = exec_posix._KILL
        exec_posix._KILL = lambda p, s: None if s == signal.SIGKILL else real(p, s)
    cfg = exec_posix.ExecConfig(
        scripts_dir=Path(sys.argv[3]), tmp_dir=Path(sys.argv[4]), cgroup=deleg
    )
    resp = exec_posix.run_isolated(parse_request(obj), cfg)
    caps = None if deleg is None else [deleg.kill, deleg.pids, deleg.memory]
    print(json.dumps({"deleg": caps, "resp": resp}))
    """
)


@pytest.mark.skipif(not IS_ROOT or not shutil.which("unshare"), reason="needs root and unshare(1)")
@pytest.mark.parametrize("sweep_kill", [True, False])
def test_timeout_kills_a_setsid_grandchild_cgroup_mode(
    cfg: ExecConfig, tmp_path: Path, sweep_kill: bool
) -> None:
    """kill_mode `cgroup`: a delegated cgroup v2 (mounted privately here, as systemd's
    Delegate=yes gives one) whose `cgroup.kill` ends the run. With the sweep's SIGKILL disabled
    (sweep_kill=False) only cgroup.kill can have killed the grandchild."""
    mnt = tmp_path / "cg2"
    mnt.mkdir()
    obj = {
        "protocol": 1, "op": "run", "run_id": "c" * 32, "path": "term_ignoring.py",
        "sha256": sha256_of(cfg.scripts_dir / "term_ignoring.py"),
        "env": {"NETMON_ARG_SECONDS": "30"}, "require_admin_owned": True,
        "limits": {"timeout_s": 1.5, "stdout_max": 65536, "stderr_max": 8192, "cpu_s": 30,
                   "memory_mb": 512, "max_processes": 64, "concurrency": 4, "kill_grace_s": 0.3,
                   "kill_deadline_s": 3, "max_file_bytes": 1 << 20},
    }  # fmt: skip
    deleg_dir = mnt / f"netmon-test-{secrets.token_hex(6)}"  # the hierarchy is global: unique
    script = (
        f"mount -t cgroup2 none {mnt} || exit 77; mkdir {deleg_dir}; "
        f'"$PY" -c "$DRIVER" "$OBJ" {deleg_dir} {cfg.scripts_dir} {cfg.tmp_dir}; rc=$?; '
        f'for d in {deleg_dir}/*/; do [ -d "$d" ] && rmdir "$d"; done; '
        f"rmdir {deleg_dir}; umount {mnt}; exit $rc"
    )
    env = {
        **os.environ, "PY": sys.executable, "DRIVER": CGROUP_DRIVER, "OBJ": json.dumps(obj),
        "PYTHONPATH": str(BACKEND),
    }  # fmt: skip
    if not sweep_kill:
        env["NO_SWEEP_KILL"] = "1"
    r = subprocess.run(
        ["unshare", "-m", "sh", "-c", script], env=env, capture_output=True, text=True, timeout=60
    )
    if r.returncode == 77:
        pytest.skip(f"cannot mount cgroup2 here: {r.stderr.strip()}")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout.strip().splitlines()[-1])
    resp = out["resp"]
    pids = pids_in(resp["stdout"], "child_pid", "grandchild_pid")
    try:
        assert out["deleg"] is not None and out["deleg"][0] is True  # cgroup.kill available
        assert resp["timed_out"] and resp["survivors"] == 0
        assert not any(alive(p) for p in pids)
    finally:
        force_kill(*pids, scripts=cfg.scripts_dir)


# --- every documented S8-Q0 fixture through the executor and the contract -----------------------

_HEADER_RE = re.compile(r"^#\s*(expect\.status|expect\.failure):\s*(\S+)")


def _documented(name: str) -> tuple[str, str]:
    found = {}
    for line in (FIXTURES / name).read_text(encoding="utf-8").splitlines()[1:]:
        m = _HEADER_RE.match(line)
        if m:
            found[m.group(1)] = m.group(2).rstrip(";,")
    return found["expect.status"], found["expect.failure"]


DANGEROUS = {"fork_bomb.py", "memory_hog.py", "cpu_spin.py", "term_ignoring.py"}
FIXTURE_NAMES = sorted(
    p.name for p in FIXTURES.iterdir() if p.is_file() and p.name not in DANGEROUS
)


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_fixture_under_the_runner(cfg: ExecConfig, name: str) -> None:
    status, failure = _documented(name)
    env = {}
    if name == "secret_echoer.py":
        env = {"NETMON_SECRET_MARKER": "m" + secrets.token_hex(6)}
    # only the timeout fixtures get a short timeout: the others must never hit it on a loaded box
    resp = run(
        cfg, name, env=env, mask=list(env.values()),
        limits={"timeout_s": 1.5 if failure == "timeout" else 60, "stdout_max": 2 * 1024 * 1024},
    )  # fmt: skip
    assert resp["result"] == "ran", resp
    if failure == "timeout":
        assert resp["timed_out"] and resp["killed_reason"] == "timeout"
        return
    res = parsed(resp)
    if name == "writer.py" and _can_create_in(cfg.scripts_dir):
        # documented in the fixture: a writable own directory is "down"; the test's scripts
        # directory is owned by the test user, so it is writable for root and non-root alike
        status = "down"
    assert res.status == status, (name, res.message)
    assert (res.failure.code if res.failure else "none") == failure
