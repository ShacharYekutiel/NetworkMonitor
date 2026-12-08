"""[infra-S8] S8-02 / S8-03: the runner as a real separate process and UID (netmon.scriptrunner.
server; architecture § IT.13.2, IT.13.3, IT.13.9; NL-S, NL-7, NL-8, lead's condition 3).

The runner runs as a throwaway UID, the "app" client as another one (root on the dev box only;
CI's Docker isolation job S8-D5 covers 10002 / 10001). The user-namespace test starts the runner
inside `unshare -U`, where the app's UID is unmapped and reads 65534: it must be refused.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.conftest_scriptrunner import (
    IS_ROOT,
    Runner,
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
    unused_uid,
    wait_for,
    world_dir,
    write_exec,
)

pytestmark = [needs_linux, pytest.mark.skipif(not IS_ROOT, reason="needs root: two other UIDs")]


@pytest.fixture
def scripts() -> Iterator[Path]:
    base = world_dir("nm-scr-")
    root = scripts_tree(base)
    yield root
    shutil.rmtree(base, ignore_errors=True)


@pytest.fixture
def data_dir() -> Iterator[Path]:
    """Stands in for the app's data directory: root-only, with a secret.key."""
    d = Path(world_dir("nm-data-"))
    d.chmod(0o700)
    (d / "secret.key").write_bytes(b"not-a-real-key")
    (d / "secret.key").chmod(0o600)
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def runner(scripts: Path) -> Iterator[Runner]:
    with start_runner(scripts) as r:
        yield r


def hello_obj(r: Runner, data_dir: Path, app_uid: int | None = None) -> dict:
    return {
        "protocol": 1,
        "op": "hello",
        "app_identity": {"uid": r.app_uid if app_uid is None else app_uid},
        "data_dir": str(data_dir),
    }


def _children(pid: int) -> list[int]:
    out: list[int] = []
    try:
        for t in os.listdir(f"/proc/{pid}/task"):
            with open(f"/proc/{pid}/task/{t}/children") as f:
                out += [int(x) for x in f.read().split()]
    except OSError:
        pass
    return out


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


# --- hello (IT.13.9) ---------------------------------------------------------------------------


def test_hello_isolated(runner: Runner, data_dir: Path) -> None:
    resp = runner.call(hello_obj(runner, data_dir))
    assert resp["protocol"] == 1 and resp["platform"] == "linux"
    assert (
        resp["identity"]["uid"] == runner.uid
        and resp["identity"]["name"] == f"nm-runner-{runner.uid}"
    )
    assert resp["checks"] == {
        "separate_identity": True,
        "data_dir_unreadable": True,
        "scripts_dir_not_writable_by_runner": True,
        "scripts_dir_not_writable_by_app": True,
        "scripts_dir_present": True,
        "runner_env_clean": True,
        "sealed_copy_available": True,
        "uid_dedicated": True,
    }
    assert (resp["exec_mode"], resp["kill_mode"]) == ("sealed_copy", "subreaper")
    assert (resp["process_limit_mode"], resp["memory_limit_mode"]) == ("rlimit", "rlimit_data")
    assert resp["scripts_dir"] == str(runner.scripts)


def test_hello_reports_each_failed_check(scripts: Path, data_dir: Path) -> None:
    data_dir.chmod(0o755)
    (data_dir / "secret.key").chmod(0o644)  # readable by the runner
    secret = "db-" + secrets.token_hex(6)
    with start_runner(
        scripts,
        extra_env={"DATABASE_URL": f"postgresql://u:{secret}@db/x", "SMTP_PASSWORD": secret},
    ) as r:
        os.chown(scripts, r.uid, r.uid)  # the runner can write its scripts directory
        try:
            resp = r.call(hello_obj(r, data_dir, app_uid=r.uid))
        finally:
            os.chown(scripts, 0, 0)
    c = resp["checks"]
    assert c["separate_identity"] is False  # the app claims the runner's UID
    assert c["data_dir_unreadable"] is False
    assert c["scripts_dir_not_writable_by_runner"] is False
    assert c["scripts_dir_not_writable_by_app"] is False  # not owned by root
    assert c["runner_env_clean"] is False
    assert (
        resp["details"]["runner_env_clean"] == "app secret variables: DATABASE_URL, SMTP_PASSWORD"
    )
    assert secret not in json.dumps(resp)  # names only, never values
    assert not [p for p in scripts.iterdir() if p.name.startswith(".netmon-probe")]


# --- peer check (IT.13.3, lead's condition 3) ----------------------------------------------------


@pytest.mark.parametrize("who", ["other", "root", "unmapped", "runner"])
def test_foreign_peers_get_no_answer(runner: Runner, data_dir: Path, who: str) -> None:
    uid = {
        "other": unused_uid(43000, {runner.uid, runner.app_uid}),
        "root": 0,
        "unmapped": 65534,
        "runner": runner.uid,
    }[who]
    assert runner.call(hello_obj(runner, data_dir), as_uid_=uid) is None
    expect = {
        "other": f"peer_refused:_uid_{uid}",
        "root": "peer_refused:_uid_0",
        "unmapped": "peer_refused:_unmapped_uid",
        "runner": f"peer_refused:_uid_{uid}_is_the_runner's_own",
    }[who]
    assert wait_for(lambda: f"event={expect}" in runner.log(), 5)
    assert runner.call(hello_obj(runner, data_dir)) is not None  # the app still gets answers


@pytest.mark.skipif(not shutil.which("unshare"), reason="needs unshare(1)")
def test_unmapped_peer_seen_from_a_user_namespace_is_refused(scripts: Path, data_dir: Path) -> None:
    """The runner inside its own user namespace sees the (unmapped) app UID as 65534 through
    SO_PEERCRED and refuses it, whatever the app claims (identity from the kernel only)."""
    probe = subprocess.run(
        ["unshare", "-U", "--map-user=41999", "--map-group=41999", "true"], capture_output=True
    )
    if probe.returncode != 0:
        pytest.skip(f"user namespaces not available: {probe.stderr.decode().strip()}")
    wrap = ["unshare", "-U", "--map-user=41999", "--map-group=41999"]
    with start_runner(scripts, wrap=wrap) as r:
        assert r.call(hello_obj(r, data_dir)) is None
        assert wait_for(lambda: "event=peer_refused:_unmapped_uid uid=65534" in r.log(), 5)


def test_runner_refuses_a_bad_client_uid_setting(scripts: Path) -> None:
    uid = unused_uid(44000)
    py = python_for(uid)
    pkg = package_copy()
    never = world_dir("nm-never-") / "runner.sock"  # never created: the runner stops first
    try:
        for client in ("0", "65534", str(uid)):
            code = (
                f"import sys; sys.path.insert(0, {str(pkg)!r}); "
                "from netmon.scriptrunner.server import main; "
                f"sys.exit(main(['--scripts-dir', {str(scripts)!r}, "
                f"'--socket', {str(never)!r}, '--client-uid', {client!r}]))"
            )
            r = subprocess.run(
                [py, "-I", "-c", code],
                preexec_fn=as_uid(uid),
                capture_output=True,
                cwd="/",
                timeout=30,
            )
            assert r.returncode == 2 and b"event=config_refused" in r.stderr
            assert not never.exists()
    finally:
        shutil.rmtree(pkg, ignore_errors=True)
        shutil.rmtree(never.parent, ignore_errors=True)


# --- protocol errors -----------------------------------------------------------------------------


def test_protocol_errors(runner: Runner) -> None:
    assert runner.call({"protocol": 2, "op": "hello"}) == {
        "error": "protocol_mismatch",
        "protocol": 1,
    }
    assert runner.call({"protocol": 1, "op": "shell"})["error"] == "unknown_op"
    bad = runner.call(
        {"protocol": 1, "op": "run", "path": "../x", "sha256": "0" * 64, "limits": limits()}
    )
    assert bad["error"] == "bad_request"
    assert runner.call(b"not json at all") is None  # protocol_error: closed
    assert wait_for(lambda: "event=protocol_error" in runner.log(), 5)


# --- list and run over the socket ---------------------------------------------------------------


def test_list_over_the_socket(runner: Runner) -> None:
    resp = runner.call(
        {"protocol": 1, "op": "list", "max_files": 5, "max_depth": 4, "max_file_bytes": 1 << 26}
    )
    assert len(resp["files"]) == 5 and resp["more"] == len(list(runner.scripts.iterdir())) - 5
    for f in resp["files"]:
        assert f["state"] == "ok"
        assert f["sha256"] == hashlib.sha256((runner.scripts / f["path"]).read_bytes()).hexdigest()


def test_run_as_the_runner_uid(runner: Runner, data_dir: Path) -> None:
    write_exec(
        runner.scripts / "whoami.sh",
        '#!/bin/sh\necho "OK | uid=$(id -u)"\n'
        'if touch "$NETMON_SCRIPT_DIR/x" 2>/dev/null; then\n'
        '  echo dir_writable; rm -f "$NETMON_SCRIPT_DIR/x"\nfi\n',
    )
    resp = runner.call(run_obj(runner.scripts, "whoami.sh"))
    assert resp["stdout"] == f"OK | uid={runner.uid}\n"  # not writable: no second line
    key = runner.call(
        run_obj(
            runner.scripts,
            "read_secret_key.py",
            env={"NETMON_ARG_PATH": str(data_dir / "secret.key")},
        )
    )
    assert key["exit_code"] == 0 and "is not readable (EACCES)" in key["stdout"]


def test_masking_and_the_log_hold_no_secret(runner: Runner) -> None:
    secret = "Mk" + secrets.token_hex(8)
    resp = runner.call(
        run_obj(
            runner.scripts, "secret_echoer.py", env={"NETMON_SECRET_MARKER": secret}, mask=[secret]
        )
    )
    assert resp["exit_code"] == 0 and secret not in json.dumps(resp)
    log = runner.log()
    assert secret not in log and "NETMON_SECRET_MARKER" not in log
    sha = hashlib.sha256((runner.scripts / "secret_echoer.py").read_bytes()).hexdigest()
    assert re.search(rf"op=run .*path=secret_echoer.py sha={sha[:12]} ", log)


def test_process_limit_rlimit_nproc_stops_a_fork_bomb(runner: Runner) -> None:
    """process_limit_mode `rlimit`: RLIMIT_NPROC = max_processes × concurrency + the runner's own
    tasks, for the runner UID (it does not apply to root; hence here)."""
    resp = runner.call(
        run_obj(runner.scripts, "fork_bomb.py", limits=limits(max_processes=6, concurrency=1))
    )
    assert resp["exit_code"] == 2 and resp["stdout"].startswith("CRITICAL - fork refused ("), resp
    # `processes` counts every process started over the tree's life (leaves end and free
    # slots); the budget bounds how many exist at once, so at least one fork was refused
    refused = int(re.search(r"refused=(\d+)", resp["stdout"]).group(1))  # type: ignore[union-attr]
    assert refused >= 1
    ok = runner.call(
        run_obj(
            runner.scripts,
            "fork_bomb.py",
            env={"NETMON_ARG_DEPTH": "3"},
            limits=limits(max_processes=64),
        )
    )
    assert ok["exit_code"] == 0 and ok["stdout"].startswith(
        "OK - fork tree of depth 3 finished (15 processes)"
    )


def test_timeout_kills_the_setsid_grandchild(runner: Runner) -> None:
    resp = runner.call(
        run_obj(
            runner.scripts,
            "term_ignoring.py",
            env={"NETMON_ARG_SECONDS": "30"},
            limits=limits(timeout_s=1.5),
        )
    )
    pids = [int(x) for x in re.findall(r"pid=(\d+)", resp["stdout"])]
    try:
        assert resp["timed_out"] and resp["survivors"] == 0 and len(pids) == 2
        assert not any(alive(p) for p in pids)
    finally:
        force_kill(*pids, scripts=runner.scripts)


def test_busy_beyond_concurrency(runner: Runner) -> None:
    first: dict = {}
    t = threading.Thread(
        target=lambda: first.update(
            runner.call(
                run_obj(
                    runner.scripts,
                    "sleeper.sh",
                    env={"NETMON_ARG_SECONDS": "60"},
                    limits=limits(concurrency=1, timeout_s=8),
                )
            )
        )
    )
    t.start()
    try:
        # the first run is open once its supervisor has the script below it (bounded wait)
        server = runner.server_pid()
        assert wait_for(lambda: any(_children(p) for p in _children(server)), 15)
        second = runner.call(run_obj(runner.scripts, "nagios_ok.sh", limits=limits(concurrency=1)))
        assert second == {"result": "refused", "reason": "busy", "detail": second["detail"]}
        assert "custom_scripts_concurrency" in second["detail"]
        third = runner.call(run_obj(runner.scripts, "nagios_ok.sh", limits=limits(concurrency=2)))
        assert third["result"] == "ran"
    finally:
        t.join(30)
    assert first["timed_out"] is True


def test_stopping_the_runner_ends_its_runs(scripts: Path) -> None:
    with start_runner(scripts) as r:
        out: dict = {}
        t = threading.Thread(
            target=lambda: out.update(
                r.call(
                    run_obj(
                        scripts,
                        "term_ignoring.py",
                        env={"NETMON_ARG_SECONDS": "60"},
                        limits=limits(timeout_s=60),
                    )
                )
                or {}
            )
        )
        t.start()
        uid = r.uid
        # runner, supervisor, script (+ grandchild): a bounded wait, not a fixed sleep
        assert wait_for(lambda: len(uid_processes(uid)) >= 3, 15)
        r.proc.terminate()
        r.proc.wait(30)
        t.join(30)
    wait_for(lambda: not uid_processes(uid), 10)
    left = uid_processes(uid)
    force_kill(*left)
    assert left == []
    assert out.get("timed_out") is True  # the run ended as on a timeout and still answered
