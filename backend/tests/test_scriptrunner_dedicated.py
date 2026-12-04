"""[infra-S8] `uid_dedicated` and the UID sweep at runner start (architecture § IT.13.5, IT.13.9;
network lead 2026-12-04: the sweep only for a dedicated identity; lookups through NSS; the
marker's file and folder root-owned, not group/other-writable, no symlink).

The pure check runs everywhere (the root-owned marker cases need root). The server cases start
the runner as a throwaway UID whose account comes from a test passwd file bind-mounted over
/etc/passwd in the runner's own mount namespace (the box's /etc/passwd is never touched).
"""

from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from netmon.scriptrunner import dedication as d
from netmon.scriptrunner.dedication import Account, service_sid, sid_dedicated, uid_dedicated
from netmon.scriptrunner.winapi import SID_SYSTEM, SID_TRUSTED_INSTALLER
from tests.conftest_scriptrunner import (
    IS_ROOT,
    alive,
    as_uid,
    force_kill,
    limits,
    needs_linux,
    package_copy,
    python_for,
    run_obj,
    scripts_tree,
    start_runner,
    term_ignoring_settled,
    unused_uid,
    world_dir,
)

needs_root = pytest.mark.skipif(not IS_ROOT, reason="needs root: root-owned markers, other UIDs")
SHELLS = ["/bin/sh", "/bin/bash", "/usr/bin/bash", "/bin/dash"]
RUNNER = Account("netmon-script-runner", 5000, "/usr/sbin/nologin")
ACCOUNTS = [
    Account("root", 0, "/bin/bash"),
    Account("alice", 1000, "/bin/bash"),
    Account("netmon", 10001, "/usr/sbin/nologin"),
    Account("postgres", 70, "/bin/bash"),
    RUNNER,
]


def check(uid: int = 5000, accounts: list[Account] | None = None, **kw: object) -> tuple[bool, str]:
    kw.setdefault("app_uid", 10001)
    kw.setdefault("db_uid", None)
    kw.setdefault("marker", "/nonexistent/script-runner.identity")
    return uid_dedicated(
        uid, accounts=ACCOUNTS if accounts is None else accounts, shells=SHELLS, **kw
    )  # type: ignore[arg-type]


# --- the pure check: identity conditions (no marker needed to fail) -----------------------------


@pytest.mark.parametrize(
    ("uid", "accounts", "kw", "reason"),
    [
        (0, None, {}, "UID 0"),
        (10001, None, {}, "is the app's"),
        (5000, None, {"db_uid": 5000}, "NETMON_RUNNER_DB_UID"),
        (70, None, {}, "postgres"),
        (
            5000,
            [*ACCOUNTS[:-1], Account("netmon-script-runner", 5000, "/bin/bash")],
            {},
            "login shell",
        ),
        (5000, [*ACCOUNTS[:-1], Account("netmon-script-runner", 5000, "")], {}, "login shell"),
        (5000, [*ACCOUNTS, Account("bob", 5000, "/bin/bash")], {}, "login shell"),
        (
            5000,
            [*ACCOUNTS, Account("svc2", 5000, "/usr/sbin/nologin")],
            {},
            "shared by the accounts",
        ),
        (5000, ACCOUNTS[:-1], {}, "has no account"),
    ],
)
def test_identity_conditions(
    uid: int, accounts: list[Account] | None, kw: dict, reason: str
) -> None:
    ok, why = check(uid, accounts, **kw)
    assert not ok and reason in why


@pytest.mark.parametrize(
    ("shell", "real"),
    [
        ("/usr/sbin/nologin", False),
        ("/sbin/nologin", False),
        ("/bin/false", False),
        ("/usr/bin/false", False),
        ("/bin/bash", True),
        ("", True),  # empty means /bin/sh
        ("/bin/sync", False),  # not in /etc/shells: not a login shell
    ],
)
def test_real_login_shell(shell: str, real: bool) -> None:
    assert d.real_login_shell(shell, SHELLS) is real


def test_runner_account_found_by_uid_even_when_not_enumerated() -> None:
    """DynamicUser=: nss-systemd may not enumerate the account; getpwuid finds it (`own`)."""
    ok, why = check(accounts=ACCOUNTS[:-1], own=RUNNER)
    assert not ok and "installer marker" in why  # got past the account checks


@needs_linux
def test_system_lookups_go_through_nss() -> None:
    import pwd

    me = pwd.getpwuid(os.getuid())
    assert d.account_of_uid(os.getuid()) == Account(me.pw_name, me.pw_uid, me.pw_shell)
    assert d.account_named("no-such-account-netmon") is None
    assert any(a.uid == 0 for a in d.system_accounts())


# --- the marker (root-owned file and folder, no symlink) ----------------------------------------


@pytest.fixture
def marker_dir() -> Iterator[Path]:
    p = world_dir("nm-mk-")
    yield p
    import shutil

    shutil.rmtree(p, ignore_errors=True)


def _marker(folder: Path, text: str = "netmon-script-runner\n", mode: int = 0o644) -> Path:
    m = folder / "script-runner.identity"
    m.write_text(text)
    m.chmod(mode)
    return m


@needs_root
def test_marker_naming_the_account_is_dedicated(marker_dir: Path) -> None:
    assert check(marker=str(_marker(marker_dir))) == (True, "")


@needs_root
@pytest.mark.parametrize(
    ("setup", "reason"),
    [
        ("missing", "is missing"),
        ("symlink", "symbolic link"),
        ("file_group_writable", "writable by group or others"),
        ("file_other_writable", "writable by group or others"),
        ("file_not_root", "not owned by root"),
        ("parent_group_writable", "folder of the installer marker"),
        ("parent_not_root", "folder of the installer marker"),
        ("parent_symlink", "not a plain folder"),
        ("wrong_name", "does not name the runner's account"),
        ("two_lines", "does not name the runner's account"),
        ("directory", "is not a regular file"),
    ],
)
def test_marker_fails_closed(marker_dir: Path, setup: str, reason: str) -> None:
    path = marker_dir / "script-runner.identity"
    if setup == "symlink":
        target = _marker(marker_dir).rename(marker_dir / "real.identity")
        path.symlink_to(target)
    elif setup == "file_group_writable":
        _marker(marker_dir, mode=0o664)
    elif setup == "file_other_writable":
        _marker(marker_dir, mode=0o646)
    elif setup == "file_not_root":
        os.chown(_marker(marker_dir), 4321, 0)
    elif setup == "parent_group_writable":
        _marker(marker_dir)
        marker_dir.chmod(0o775)
    elif setup == "parent_not_root":
        _marker(marker_dir)
        os.chown(marker_dir, 4321, 0)
    elif setup == "parent_symlink":
        real = world_dir("nm-mkr-")
        _marker(real)
        (marker_dir / "link").symlink_to(real)
        path = marker_dir / "link" / "script-runner.identity"
    elif setup == "wrong_name":
        _marker(marker_dir, "someone-else\n")
    elif setup == "two_lines":
        _marker(marker_dir, "netmon-script-runner\nnetmon-script-runner\n")
    elif setup == "directory":
        path.mkdir()
    ok, why = check(marker=str(path))
    assert not ok and reason in why, why


# --- Windows (pure parts) -----------------------------------------------------------------------


def test_service_sid_derivation_matches_a_known_service() -> None:
    assert service_sid("TrustedInstaller") == SID_TRUSTED_INSTALLER
    assert service_sid("trustedinstaller") == SID_TRUSTED_INSTALLER  # case-insensitive name
    assert service_sid(d.SERVICE_NAME).startswith("S-1-5-80-")


@pytest.mark.parametrize(
    ("kw", "ok", "reason"),
    [
        ({}, True, ""),
        ({"sid": SID_SYSTEM}, False, "built-in"),
        ({"is_admin": True}, False, "Administrators"),
        ({"app_sid": "SVC"}, False, "the app's"),
        ({"sid": "S-1-5-80-1-2-3-4-5"}, False, "not the service SID"),
        ({"marker_text": None}, False, "missing"),
        ({"marker_ok": False}, False, "writable"),
        ({"marker_text": "NT SERVICE\\Other\n"}, False, "does not name"),
    ],
)
def test_windows_sid_dedicated(kw: dict, ok: bool, reason: str) -> None:
    sid = service_sid(d.SERVICE_NAME)
    args = {
        "sid": sid,
        "app_sid": "S-1-5-18-app",
        "is_admin": False,
        "marker_text": f"NT SERVICE\\{d.SERVICE_NAME}\r\n",
        "marker_ok": True,
    }
    args.update(kw)
    if args["app_sid"] == "SVC":
        args["app_sid"] = sid
    got = sid_dedicated(args.pop("sid"), **args)  # type: ignore[arg-type]
    assert got[0] is ok and reason in got[1]


# --- the server: sweep at start, never for a shared UID -----------------------------------------


@pytest.fixture
def scripts() -> Iterator[Path]:
    base = world_dir("nm-ded-")
    yield scripts_tree(base, names=["term_ignoring.py", "nagios_ok.sh"])
    import shutil

    shutil.rmtree(base, ignore_errors=True)


def decoy(uid: int | None = None) -> subprocess.Popen[bytes]:
    """A setsid sleeper, as `uid` (default: the test's own)."""
    return subprocess.Popen(
        ["/bin/sleep", "60"],
        preexec_fn=as_uid(uid) if uid is not None else None,
        start_new_session=True,
        cwd="/",
    )


def hello(r) -> dict:  # noqa: ANN001
    obj = {
        "protocol": 1,
        "op": "hello",
        "app_identity": {"uid": r.app_uid},
        "data_dir": "/nonexistent",
    }
    return r.call(obj)


def wait(pred, timeout: float = 15.0):  # noqa: ANN001, ANN201
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = pred()
        if got:
            return got
        time.sleep(0.02)
    return pred()


def children(pid: int) -> list[int]:
    out: list[int] = []
    try:
        for t in os.listdir(f"/proc/{pid}/task"):
            with open(f"/proc/{pid}/task/{t}/children") as f:
                out += [int(x) for x in f.read().split()]
    except OSError:
        pass
    return out


def tree(pid: int) -> list[int]:
    out, todo = [], [pid]
    while todo:
        for c in children(todo.pop()):
            out.append(c)
            todo.append(c)
    return out


@needs_linux
@needs_root
def test_restart_sweeps_a_setsid_grandchild_by_uid_and_spares_other_uids(scripts: Path) -> None:
    """Subreaper mode: the server is SIGKILLed mid-run; PDEATHSIG ends the supervisor and the
    script, but the setsid grandchild (ignoring TERM, in no recorded session) survives. The
    restarted server sweeps it by UID before accept() and reports it in lost_runs (run_id null,
    pid and comm only). A decoy under another UID and one under root survive."""
    other = decoy(unused_uid(46000))
    root_decoy = decoy()
    with start_runner(scripts) as r:
        assert hello(r)["checks"]["uid_dedicated"] is True
        obj = run_obj(
            scripts,
            "term_ignoring.py",
            env={"NETMON_ARG_SECONDS": "60"},
            limits=limits(timeout_s=60),
        )
        out: dict = {}
        t = threading.Thread(
            target=lambda: out.update(r.call(obj, timeout=90) or {"no_answer": True})
        )
        t.start()
        server = r.server_pid()
        # the grandchild past its handshake (own session, asleep): see term_ignoring_settled
        sup = wait(lambda: next((p for p in children(server) if term_ignoring_settled(p)), None))
        assert sup
        run_pids = term_ignoring_settled(sup)
        assert run_pids
        try:
            os.kill(server, signal.SIGKILL)
            r.proc.wait(30)
            t.join(30)
            assert wait(lambda: not alive(sup) and len([p for p in run_pids if alive(p)]) == 1, 10)
            (grandchild,) = [p for p in run_pids if alive(p)]
            log_before = len(r.log())
            r.proc = r.restart_fn()  # type: ignore[misc]
            r.wait_ready()
            assert not alive(grandchild)  # swept before the first connection was accepted
            second = r.log()[log_before:]
            assert second.index("event=uid_sweep") < second.index("event=started")
            lost = hello(r)["lost_runs"]
            by_cause = {e["cause"]: e for e in lost}
            assert by_cause["runner_restarted"]["run_id"] == obj["run_id"]
            sweep = by_cause["uid_sweep"]
            assert sweep["run_id"] is None and sweep["swept"] >= 1 and sweep["survivors"] == 0
            assert {"pid", "comm"} == set().union(*(p.keys() for p in sweep["processes"]))
            assert grandchild in [p["pid"] for p in sweep["processes"]]
            assert all(
                isinstance(p["comm"], str) and len(p["comm"]) <= 15 for p in sweep["processes"]
            )
            # each entry is exactly an int pid and the comm, never the command line or arguments
            # (a JSON-wide search for the argument "60" also matched pids such as 16095)
            assert all(
                set(p) == {"pid", "comm"} and isinstance(p["pid"], int) for p in sweep["processes"]
            )
            assert hello(r)["lost_runs"] == []  # delivered once
            assert alive(other.pid) and alive(root_decoy.pid)
        finally:
            force_kill(*run_pids, scripts=scripts)
    force_kill(other.pid, root_decoy.pid)


@needs_linux
@needs_root
@pytest.mark.parametrize(
    ("identity", "reason"),
    [
        ("no_marker", "is missing"),
        ("login_shell", "login shell"),
        ("wrong_marker", "does not name the runner's account"),
        ("db_uid", "NETMON_RUNNER_DB_UID"),
        ("none", "has no account"),
    ],
)
def test_shared_uid_no_sweep_not_isolated_runs_refused(
    scripts: Path, identity: str, reason: str
) -> None:
    """A UID that is not dedicated: no sweep at all (a process of that UID started before the
    runner survives), `hello` reports uid_dedicated false with the reason, every run is refused."""
    uid = unused_uid(47000)
    same_uid = decoy(uid)
    try:
        assert wait(lambda: alive(same_uid.pid))
        with start_runner(scripts, identity=identity, uid=uid) as r:
            h = hello(r)
            assert h["checks"]["uid_dedicated"] is False
            assert reason in h["details"]["uid_dedicated"]
            run = r.call(run_obj(scripts, "nagios_ok.sh"))
            assert run["result"] == "refused" and run["reason"] == "not_runnable"
            assert "uid_not_dedicated" in run["detail"]
            assert "event=sweep_skipped" in r.log() and "event=uid_sweep" not in r.log()
            assert alive(same_uid.pid)
    finally:
        force_kill(same_uid.pid)


@needs_linux
@needs_root
def test_app_uid_as_runner_uid_is_refused_before_any_sweep(scripts: Path) -> None:
    uid = unused_uid(48000)
    same_uid = decoy(uid)
    py = python_for(uid)
    pkg = package_copy()
    sock_dir = world_dir("nm-app-")
    try:
        code = (
            f"import sys; sys.path.insert(0, {str(pkg)!r}); "
            "from netmon.scriptrunner.server import main; "
            f"sys.exit(main(['--scripts-dir', {str(scripts)!r}, '--socket', "
            f"{str(sock_dir / 's')!r}, '--client-uid', '{uid}']))"
        )
        r = subprocess.run(
            [py, "-I", "-c", code], preexec_fn=as_uid(uid), capture_output=True, cwd="/", timeout=30
        )
        assert r.returncode == 2 and b"event=config_refused" in r.stderr
        assert alive(same_uid.pid)
    finally:
        force_kill(same_uid.pid)
        import shutil

        shutil.rmtree(pkg, ignore_errors=True)
        shutil.rmtree(sock_dir, ignore_errors=True)


@needs_linux
@needs_root
def test_uid_0_is_refused(scripts: Path) -> None:
    """A runner started as root is never dedicated: no sweep (root's own processes, e.g. this
    test's decoy, survive), uid_dedicated false, runs refused."""
    root_decoy = decoy()
    try:
        with start_runner(scripts, as_root=True) as r:
            h = hello(r)
            assert h["identity"]["uid"] == 0
            assert (
                h["checks"]["uid_dedicated"] is False and "UID 0" in h["details"]["uid_dedicated"]
            )
            assert h["checks"]["separate_identity"] is False
            assert r.call(run_obj(scripts, "nagios_ok.sh"))["reason"] == "not_runnable"
            assert "event=sweep_skipped" in r.log()
            assert alive(root_decoy.pid)
    finally:
        force_kill(root_decoy.pid)


@needs_linux
def test_module_imports_without_posix_modules() -> None:
    """The S8-D6 rule: this module imports on Windows (no fcntl / resource / pwd at import)."""
    code = (
        "import sys\n"
        "for b in ('fcntl', 'resource', 'pwd', 'grp', 'termios'): sys.modules[b] = None\n"
        "import netmon.scriptrunner.dedication, netmon.scriptrunner.server\n"
        "import tests.test_scriptrunner_dedicated\n"
    )
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    r = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=False
    )
    assert r.returncode == 0, r.stderr


# --- the UID sweep's check -> kill interleaving (network lead, 2026-12-04) ---------------------


def _sweep_as(uid: int, foreign: int, lies: int) -> dict:
    """uid_sweep run as `uid` in a forked child, with the interleaving forced: proc_uid()
    reports the foreign pid as `uid` for its first `lies` checks, as if that pid had been a
    runner process at the check and was re-used by another UID's process right after it.
    lies=1: the check in targets() only (signal_uid's own check sees the new owner);
    lies=2: that check too, so the signal reaches the kernel, which answers EPERM.
    Returns {"out": the lost_runs entry or None, "errors": errnos the kernel returned for
    the foreign pid, "lies": checks answered falsely}."""
    from netmon.scriptrunner import runstate

    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - runs in the child
        os.close(r)
        result: dict = {}
        try:
            real_uid_of = runstate.proc_uid
            real_send = runstate.signal.pidfd_send_signal
            real_kill = runstate.os.kill
            lied = [0]
            errors: list[int] = []

            def proc_uid(p: int) -> int | None:
                if p == foreign and lied[0] < lies:
                    lied[0] += 1
                    return uid
                return real_uid_of(p)

            def record(call, target: int):  # noqa: ANN001, ANN202
                def wrapped(*a):  # noqa: ANN002, ANN202
                    try:
                        return call(*a)
                    except OSError as e:
                        if target == foreign:
                            errors.append(e.errno)
                        raise

                return wrapped

            runstate.proc_uid = proc_uid  # type: ignore[assignment]
            fd_target: dict[int, int] = {}
            real_open = runstate.os.pidfd_open

            def pidfd_open(p: int, *a: int) -> int:
                fd = real_open(p, *a)
                fd_target[fd] = p
                return fd

            runstate.os.pidfd_open = pidfd_open  # type: ignore[attr-defined]
            runstate.signal.pidfd_send_signal = lambda fd, sig, *a: record(  # type: ignore[attr-defined]
                real_send, fd_target.get(fd, -1)
            )(fd, sig, *a)
            runstate.os.kill = lambda p, sig: record(real_kill, p)(p, sig)  # type: ignore[assignment]
            os.setgroups([])
            os.setgid(uid)
            os.setuid(uid)
            out = runstate.uid_sweep(uid, 0.5, 3.0)
            result = {"out": out, "errors": errors, "lies": lied[0]}
        except BaseException as e:  # noqa: BLE001
            result = {"crash": repr(e)}
        finally:
            os.write(w, json.dumps(result).encode())
            os._exit(0)
    os.close(w)
    chunks = []
    while chunk := os.read(r, 65536):
        chunks.append(chunk)
    os.close(r)
    os.waitpid(pid, 0)
    return json.loads(b"".join(chunks))


@needs_linux
@needs_root
@pytest.mark.parametrize("ours", [True, False], ids=["with_an_orphan", "foreign_only"])
@pytest.mark.parametrize("lies", [1, 2], ids=["refused_by_the_check", "kernel_eperm"])
def test_uid_sweep_leaves_a_pid_reused_by_another_uid_alone(ours: bool, lies: int) -> None:
    """A target pid becomes another UID's process between the check and the kill. The sweep
    neither crashes nor touches it, and it is neither counted as swept nor listed: with only
    that pid there is no lost_runs entry at all; with a real orphan of the runner UID, only
    the orphan is swept."""
    uid = unused_uid()
    other = unused_uid(avoid={uid})
    foreign = decoy(other)
    orphan = decoy(uid) if ours else None
    try:
        assert wait(lambda: alive(foreign.pid) and (orphan is None or alive(orphan.pid)))
        got = _sweep_as(uid, foreign.pid, lies)
        assert "crash" not in got, got
        assert got["lies"] == lies
        if lies == 2:  # the signal went out and the kernel refused it
            assert got["errors"] and set(got["errors"]) == {errno.EPERM}, got
        else:  # refused before any signal: signal_uid saw the new owner
            assert got["errors"] == [], got
        assert foreign.poll() is None and alive(foreign.pid)  # the foreign process survives
        if orphan is None:
            assert got["out"] is None, got  # no false swept count, no note
        else:
            assert got["out"] == {
                "run_id": None,
                "cause": "uid_sweep",
                "swept": 1,
                "survivors": 0,
                "processes": [{"pid": orphan.pid, "comm": "sleep"}],
            }, got
            assert orphan.wait(5) is not None
    finally:
        for p in (foreign, orphan):
            if p is not None:
                p.kill()
                p.wait()
