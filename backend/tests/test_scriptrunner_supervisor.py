"""[infra-S8] Supervisor death and runner restart (architecture § IT.13.5; network lead
2026-12-04: every layer, never silently). Each scenario runs in both kill modes: `subreaper` and
`cgroup` (a delegated cgroup v2, mounted privately for the test as systemd's Delegate=yes would
give it).

Layers under test: the run's `cgroup.kill`; the runner server as a subreaper sweeping orphans of
a dead supervisor and answering `supervisor_lost`; PR_SET_PDEATHSIG(SIGKILL) + getppid() in every
forked child; run records swept at the next server start (cgroup, else session id + start time,
never a recycled pid) and reported once in `hello.lost_runs`.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

# POSIX only (fcntl, resource, /proc): skipped as a whole on Windows (S8-D6 collects every
# tests/test_scriptrunner_*.py with `--noconftest -m windows`)
exec_posix = pytest.importorskip(
    "netmon.scriptrunner.exec_posix", reason="POSIX runner (fcntl, resource): not on Windows"
)

from netmon.scriptrunner import runstate  # noqa: E402
from tests.conftest_scriptrunner import (  # noqa: E402
    BACKEND,
    IS_ROOT,
    alive,
    cgroup_mode_available,
    force_kill,
    limits,
    needs_linux,
    run_obj,
    scripts_tree,
    start_runner,
    term_ignoring_settled,
    world_dir,
    write_exec,
)

pytestmark = needs_linux

MODES = [pytest.param(False, id="subreaper"), pytest.param(True, id="cgroup")]
needs_root = pytest.mark.skipif(not IS_ROOT, reason="needs root: the runner as another UID")


def wait_for(pred: Callable[[], object], timeout: float = 15.0) -> object:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = pred()
        if got:
            return got
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


def uid_processes(uid: int) -> list[int]:
    out = []
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                if os.stat(f"/proc/{p}").st_uid == uid and alive(int(p)):
                    out.append(int(p))
            except OSError:
                pass
    return out


@pytest.fixture
def scripts() -> Iterator[Path]:
    base = world_dir("nm-sup-")
    root = scripts_tree(base, names=["term_ignoring.py"])
    write_exec(
        root / "daemon.sh",
        "#!/bin/sh\n(trap '' TERM; exec sleep 60) </dev/null >/dev/null 2>&1 &\n"
        'echo "OK - left one behind"\n',
    )
    # a TERM-ignoring child in the script's own session (no setsid): the startup sweep finds it
    # by session id when the server died with the run (subreaper mode)
    write_exec(
        root / "same_session.py",
        "#!/usr/bin/env python3\nimport os, signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "if os.fork() == 0:\n    time.sleep(60)\n    os._exit(0)\n"
        'print("OK", flush=True)\ntime.sleep(60)\n',
    )
    yield root
    import shutil

    shutil.rmtree(base, ignore_errors=True)


def mode_runner(scripts: Path, cgroup_mode: bool):  # noqa: ANN201
    if cgroup_mode and not cgroup_mode_available():
        pytest.skip("cgroup mode needs root, unshare(1), setpriv(1) and a cgroup2 mount")
    return start_runner(scripts, cgroup_mode=cgroup_mode)


def hello(r) -> dict:  # noqa: ANN001
    return r.call(
        {
            "protocol": 1,
            "op": "hello",
            "app_identity": {"uid": r.app_uid},
            "data_dir": "/nonexistent",
        }
    )


def in_background(r, obj: dict) -> tuple[threading.Thread, dict]:  # noqa: ANN001
    out: dict = {}
    t = threading.Thread(target=lambda: out.update(r.call(obj, timeout=90) or {"no_answer": True}))
    t.start()
    return t, out


def run_supervisor(r, server: int, want: int = 2, settled: bool = False) -> int:  # noqa: ANN001
    """The supervisor of the (only) run: the server's child with `want` processes below it;
    with `settled`, a term_ignoring.py run whose grandchild is past its handshake."""

    def find() -> int | None:
        for p in exec_posix._children_of(server):
            if settled:
                if term_ignoring_settled(p):
                    return p
            elif len([d for d in exec_posix.descendants(p) if alive(d)]) >= want:
                return p
        return None

    return wait_for(find)  # type: ignore[return-value]


# --- 1. SIGKILL the supervisor mid-run (setsid grandchild ignoring TERM) ------------------------


@needs_root
@pytest.mark.parametrize("cgroup_mode", MODES)
def test_supervisor_killed_mid_run(scripts: Path, cgroup_mode: bool) -> None:
    with mode_runner(scripts, cgroup_mode) as r:
        assert hello(r)["kill_mode"] == ("cgroup" if cgroup_mode else "subreaper")
        obj = run_obj(
            scripts,
            "term_ignoring.py",
            env={"NETMON_ARG_SECONDS": "60"},
            limits=limits(timeout_s=60),
        )
        t, out = in_background(r, obj)
        server = r.server_pid()
        sup = run_supervisor(r, server, settled=True)
        run_pids = exec_posix.descendants(sup)
        before = [runstate.proc_stat(p) for p in run_pids]
        os.kill(sup, signal.SIGKILL)
        t.join(60)
        try:
            why = f"run before the kill: {before}; reply: {out}; runner log:\n{r.log()}"
            assert out["result"] == "ran" and out["run_id"] == obj["run_id"], why
            assert (
                out["killed_reason"] == "supervisor_lost"
                and out["supervisor_signal"] == signal.SIGKILL
            )
            assert out["orphans_killed"] >= 1 and out["survivors"] == 0, why
            assert out["notes"][0] == {
                "code": "orphans_swept",
                "n": out["orphans_killed"],
                "run_id": obj["run_id"],
            }
            assert out["stdout"] == "" and out["leftover_killed"] == 0
            assert wait_for(lambda: uid_processes(r.uid) == [server], 5)
            assert not any(alive(p) for p in run_pids)
            assert f"event=supervisor_lost op=run run_id={obj['run_id']} signal=9" in r.log()
            # the server answered, removed the record (right after the reply) and keeps serving
            assert wait_for(lambda: not list(r.state_dir.glob("run-*.json")), 5)
            ok = r.call(run_obj(scripts, "daemon.sh"))
            assert ok["exit_code"] == 0
        finally:
            force_kill(*run_pids, scripts=scripts)


# --- 2. a process left after a normal end -------------------------------------------------------


@needs_root
@pytest.mark.parametrize("cgroup_mode", MODES)
def test_leftover_after_a_normal_end(scripts: Path, cgroup_mode: bool) -> None:
    with mode_runner(scripts, cgroup_mode) as r:
        obj = run_obj(scripts, "daemon.sh")
        resp = r.call(obj)
        assert resp["exit_code"] == 0 and not resp["timed_out"] and resp["killed_reason"] is None
        assert (
            resp["leftover_killed"] == 1 and resp["survivors"] == 0 and resp["orphans_killed"] == 0
        )
        assert resp["notes"] == [{"code": "leftover_killed", "n": 1, "run_id": obj["run_id"]}]
        # the supervisor removes the record and exits only once its reply is out: wait for both
        server = r.server_pid()
        assert wait_for(lambda: uid_processes(r.uid) == [server], 5), uid_processes(r.uid)
        assert wait_for(lambda: not list(r.state_dir.glob("run-*.json")), 5)


# --- 3. PDEATHSIG with no sweep at all ----------------------------------------------------------

PIDFILE_SCRIPT = textwrap.dedent(
    """\
    #!/usr/bin/env python3
    import os, signal, time
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    with open(os.environ["NETMON_ARG_PIDFILE"], "w") as f:
        f.write(str(os.getpid()))
    time.sleep(60)
    """
)

DRIVER = textwrap.dedent(
    """
    import json, sys
    from pathlib import Path
    from netmon.scriptrunner import cgroup, exec_posix
    from netmon.scriptrunner.protocol import parse_request
    obj = json.loads(sys.argv[1])
    deleg = cgroup.detect(sys.argv[2]) if sys.argv[2] != "-" else None
    cfg = exec_posix.ExecConfig(
        scripts_dir=Path(sys.argv[3]), tmp_dir=Path(sys.argv[4]), cgroup=deleg
    )
    resp = exec_posix.run_isolated(parse_request(obj), cfg)
    print(json.dumps({"deleg": deleg is not None, "resp": resp}))
    """
)


@pytest.mark.parametrize("cgroup_mode", MODES)
def test_pdeathsig_kills_the_direct_child_with_no_sweep(tmp_path: Path, cgroup_mode: bool) -> None:
    """The supervisor is SIGKILLed while nothing sweeps (no server, the caller is no subreaper,
    nobody writes cgroup.kill): the script, its direct child, still dies, by PR_SET_PDEATHSIG."""
    if cgroup_mode and not cgroup_mode_available():
        pytest.skip("cgroup mode needs root, unshare(1) and a cgroup2 mount")
    root = scripts_tree(tmp_path, names=[])
    write_exec(root / "pidfile.py", PIDFILE_SCRIPT)
    pidfile = world_dir("nm-pid-") / "pid"
    run_tmp = tmp_path / "rt"
    run_tmp.mkdir()
    obj = run_obj(
        root, "pidfile.py", env={"NETMON_ARG_PIDFILE": str(pidfile)}, limits=limits(timeout_s=60)
    )
    env = {
        **os.environ,
        "PYTHONPATH": str(BACKEND),
        "PY": sys.executable,
        "DRIVER": DRIVER,
        "OBJ": json.dumps(obj),
    }
    if cgroup_mode:
        mnt = tmp_path / "cg2"
        mnt.mkdir()
        deleg = mnt / f"netmon-test-{obj['run_id'][:12]}"
        script = (
            f"mount -t cgroup2 none {mnt} || exit 77; mkdir {deleg}; "
            f'"$PY" -c "$DRIVER" "$OBJ" {deleg} {root} {run_tmp}; '
            f'for d in {deleg}/*/; do [ -d "$d" ] && '
            '{ echo 1 > "$d/cgroup.kill"; sleep 0.2; rmdir "$d"; }; done; '
            f"rmdir {deleg}; umount {mnt}"
        )
        cmd = ["unshare", "-m", "sh", "-c", script]
    else:
        cmd = [sys.executable, "-c", DRIVER, json.dumps(obj), "-", str(root), str(run_tmp)]
    driver = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, text=True)
    script_pid = 0
    try:
        script_pid = int(wait_for(lambda: pidfile.exists() and pidfile.read_text().strip()))  # type: ignore[arg-type]
        supervisor = runstate.proc_stat(script_pid).ppid  # type: ignore[union-attr]
        os.kill(supervisor, signal.SIGKILL)
        assert wait_for(lambda: not alive(script_pid), 3)
        out, _ = driver.communicate(timeout=30)
        result = json.loads(out.strip().splitlines()[-1])
        assert result["deleg"] is cgroup_mode
        assert result["resp"] == {"error": "internal", "detail": "no answer"}
    finally:
        if script_pid:
            force_kill(script_pid, scripts=root)
        driver.kill()
        os.unlink(pidfile) if pidfile.exists() else None
        os.rmdir(pidfile.parent)


# --- 4. SIGKILL the server mid-run, start it again ----------------------------------------------


@needs_root
@pytest.mark.parametrize("cgroup_mode", MODES)
def test_server_killed_mid_run_is_swept_at_restart(scripts: Path, cgroup_mode: bool) -> None:
    """The server dies with a run open: PDEATHSIG ends the supervisor and the script, but a
    TERM-ignoring grandchild survives (in subreaper mode in the script's session, in cgroup mode
    escaped with setsid). The next server sweeps it before accepting a connection, and the next
    `hello` reports the run once in `lost_runs`."""
    name = "term_ignoring.py" if cgroup_mode else "same_session.py"
    with mode_runner(scripts, cgroup_mode) as r:
        obj = run_obj(scripts, name, env={"NETMON_ARG_SECONDS": "60"}, limits=limits(timeout_s=60))
        t, out = in_background(r, obj)
        server = r.server_pid()
        sup = run_supervisor(r, server, settled=cgroup_mode)  # term_ignoring.py in cgroup mode
        assert (r.state_dir / f"run-{obj['run_id']}.json").exists()  # recorded before it ran
        run_pids = exec_posix.descendants(sup)
        try:
            os.kill(server, signal.SIGKILL)
            r.proc.wait(30)
            t.join(30)
            assert out == {"no_answer": True}  # the app sees the connection break
            # PDEATHSIG ends the supervisor and the script; the grandchild outlives them
            wait_for(lambda: not alive(sup) and len([p for p in run_pids if alive(p)]) <= 1, 10)
            left = [p for p in run_pids if alive(p)]
            assert left, "nothing outlived the server: this test would prove nothing"
            r.proc = r.restart_fn()  # type: ignore[misc]
            r.wait_ready()
            assert not any(alive(p) for p in run_pids)  # swept before the first connection
            first = hello(r)["lost_runs"]
            assert first == [
                {
                    "run_id": obj["run_id"],
                    "cause": "runner_restarted",
                    "swept": first[0]["swept"],
                    "survivors": 0,
                    "processes": first[0]["processes"],
                }
            ]
            assert first[0]["swept"] >= len(left)
            # each process by pid and name only (never its arguments)
            assert set(left) <= {p["pid"] for p in first[0]["processes"]}
            assert all(set(p) == {"pid", "comm"} for p in first[0]["processes"])
            assert hello(r)["lost_runs"] == []  # delivered once
            assert not list(r.state_dir.glob("run-*.json"))
            assert "event=lost_run_swept" in r.log()
        finally:
            force_kill(*run_pids, scripts=scripts)


# --- 5. a recycled pid is never killed ----------------------------------------------------------


def test_reused_pid_with_another_start_time_is_not_killed(tmp_path: Path) -> None:
    state = runstate.RunState.open(tmp_path / "state")
    decoy = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True
    )
    try:
        st = wait_for(lambda: runstate.proc_stat(decoy.pid))
        rec = {
            "run_id": "a" * 32, "supervisor_pid": decoy.pid, "supervisor_start": st.start - 1,  # type: ignore[attr-defined]
            "sid": decoy.pid, "script_start": st.start - 1, "kill_deadline_s": 1,  # type: ignore[attr-defined]
        }  # fmt: skip
        state.write_record(rec)
        lost = runstate.startup_sweep(state, None, os.getuid())
        assert alive(decoy.pid)
        assert lost == [
            {
                "run_id": "a" * 32,
                "cause": "runner_restarted",
                "swept": 0,
                "survivors": 0,
                "processes": [],
            }
        ]
        # the same pid with the recorded start time is the run's: killed
        state.write_record(
            {**rec, "run_id": "b" * 32, "supervisor_start": st.start, "script_start": st.start}
        )  # type: ignore[attr-defined]
        comm = runstate.comm_of(decoy.pid)
        lost = runstate.startup_sweep(state, None, os.getuid())
        assert lost == [
            {
                "run_id": "b" * 32, "cause": "runner_restarted", "swept": 1, "survivors": 0,
                "processes": [{"pid": decoy.pid, "comm": comm}],
            }
        ]  # fmt: skip
        assert wait_for(lambda: not alive(decoy.pid), 3)
        assert state.records() == []
        assert [e["run_id"] for e in state.lost()] == ["a" * 32, "b" * 32]
    finally:
        force_kill(decoy.pid)


def test_member_of_a_reused_session_is_not_killed(tmp_path: Path) -> None:
    """The session leader is alive with another start time: nothing in that session is touched,
    even a member started after the recorded script."""
    state = runstate.RunState.open(tmp_path / "state")
    leader = subprocess.Popen(
        [sys.executable, "-c", "import os, subprocess, sys, time\n"
         "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\ntime.sleep(30)"],
        start_new_session=True,
    )  # fmt: skip
    try:
        st = wait_for(lambda: runstate.proc_stat(leader.pid))
        members = wait_for(lambda: exec_posix._children_of(leader.pid))
        state.write_record({"run_id": "c" * 32, "sid": leader.pid, "script_start": st.start - 5})  # type: ignore[attr-defined]
        assert runstate.startup_sweep(state, None, os.getuid())[0]["swept"] == 0
        assert alive(leader.pid) and all(alive(m) for m in members)  # type: ignore[union-attr]
    finally:
        force_kill(leader.pid, *exec_posix._children_of(leader.pid))


# --- 6. cgroups at startup: a recorded run's and a stray one --------------------------------------

CGROUP_SWEEP = textwrap.dedent(
    """
    set -e
    mount -t cgroup2 none "$MNT" || exit 77
    D="$MNT/$DELEG"
    mkdir "$D" "$D/run-$ID1" "$D/run-$ID2"
    sleep 60 & echo $! > "$D/run-$ID1/cgroup.procs"; P1=$!
    sleep 60 & echo $! > "$D/run-$ID2/cgroup.procs"; P2=$!
    "$PY" -c "$SWEEP" "$D" "$STATE"
    for p in $P1 $P2; do if kill -0 $p 2>/dev/null; then echo "ALIVE $p"; fi; done
    for d in "$D"/run-*; do [ -d "$d" ] && echo "LEFT $d"; done
    set +e
    for d in "$D"/*/; do [ -d "$d" ] && { echo 1 > "$d/cgroup.kill"; sleep 0.2; rmdir "$d"; }; done
    rmdir "$D"; umount "$MNT"
    """
)
SWEEP = textwrap.dedent(
    """
    import json, os, sys
    from pathlib import Path
    from netmon.scriptrunner import cgroup, runstate
    d = cgroup.Delegation(Path(sys.argv[1]), kill=True, pids=False, memory=False)
    state = runstate.RunState.open(Path(sys.argv[2]))
    print(json.dumps(runstate.startup_sweep(state, d, os.getuid())), flush=True)
    """
)


@pytest.mark.skipif(
    not cgroup_mode_available(), reason="needs root, unshare(1) and a cgroup2 mount"
)
def test_startup_sweep_kills_and_removes_run_cgroups(tmp_path: Path) -> None:
    id1, id2 = "1" * 32, "2" * 32
    state_dir = tmp_path / "state"
    runstate.RunState.open(state_dir).write_record({"run_id": id1, "kill_deadline_s": 2})
    mnt = Path(tempfile.mkdtemp(prefix="nm-cgs-", dir="/tmp"))
    env = {
        **os.environ, "MNT": str(mnt), "DELEG": f"netmon-test-{os.getpid()}",
        "ID1": id1, "ID2": id2,
        "PY": sys.executable, "SWEEP": SWEEP, "STATE": str(state_dir), "PYTHONPATH": str(BACKEND),
    }  # fmt: skip
    try:
        r = subprocess.run(
            ["unshare", "-m", "sh", "-c", CGROUP_SWEEP],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        mnt.rmdir()
    assert r.returncode == 0, r.stderr
    lines = r.stdout.strip().splitlines()
    lost = json.loads(lines[0])
    assert lost == [
        {
            "run_id": id1,
            "cause": "runner_restarted",
            "swept": 1,
            "survivors": 0,
            "processes": [{"pid": lost[0]["processes"][0]["pid"], "comm": "sleep"}],
        },  # recorded
        {
            "run_id": id2,
            "cause": "runner_restarted",
            "swept": 1,
            "survivors": 0,
            "processes": [{"pid": lost[1]["processes"][0]["pid"], "comm": "sleep"}],
        },  # stray
    ]
    assert not [ln for ln in lines if ln.startswith("ALIVE")]
    assert lines[1:] == []  # both run cgroups removed (ls prints nothing)


# --- 7. the state directory ---------------------------------------------------------------------


def test_state_directory_is_private_and_lost_runs_are_delivered_once(tmp_path: Path) -> None:
    d = tmp_path / "state"
    d.mkdir(mode=0o755)
    state = runstate.RunState.open(d)
    assert (d.stat().st_mode & 0o777) == 0o700
    state.add_lost([{"run_id": "a" * 32}, {"run_id": "b" * 32}])
    state.take_delivered({"a" * 32})
    assert state.lost() == [{"run_id": "b" * 32}]
    state.take_delivered({"b" * 32})
    assert state.lost() == [] and not (d / runstate.LOST_FILE).exists()
    with pytest.raises(ValueError):
        state.write_record({"run_id": "../../x"})


@pytest.mark.skipif(not IS_ROOT, reason="needs root to hand the folder to another owner")
def test_state_directory_owned_by_another_uid_is_refused(tmp_path: Path) -> None:
    d = tmp_path / "state"
    d.mkdir()
    os.chown(d, 4321, 4321)
    with pytest.raises(PermissionError):
        runstate.RunState.open(d)
