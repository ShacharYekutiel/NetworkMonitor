"""[infra-S8] Run records and the runner-restart sweep (architecture § IT.13.5 "Runner server
restart", network lead 2026-12-04: supervisor death handled at every layer, never silently).

Each run is recorded **before its script starts** in the runner's own state directory (native
Linux `RuntimeDirectory=netmon-runner`, Docker `/tmp/runner-state` in the runner container's own
tmpfs; mode 0700, the runner's identity only; never the socket volume, never the scripts
directory): `run_id`, the supervisor's pid and start time, the script's session id and start
time, the cgroup path. The record is removed once the run's reply is sent.

At **server start**, before any connection is accepted, every record still there belongs to a
run the previous server never answered. Each is swept:
- `cgroup.kill` + `rmdir` of `run-<run_id>` if it exists;
- a scan of /proc for processes of the runner's UID in the recorded session, started no earlier
  than the script: a session whose leader is alive with **another** start time was reused, and
  nothing in it is touched (a recycled pid is never killed);
- the recorded supervisor, only if its pid still has the recorded start time.
SIGKILL is repeated until nothing is left, bounded by the run's `kill_deadline_s`. Stray
`run-*` cgroups without a record are killed and removed too. The results are kept in
`lost_runs` (a state file) until the next `hello` delivers them.

The only files written here are in the state directory.
"""

from __future__ import annotations

import json
import os
import re
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
LOST_FILE = "lost_runs.json"


@dataclass(frozen=True, slots=True)
class ProcStat:
    pid: int
    state: str
    ppid: int
    session: int
    start: int  # field 22: clock ticks after boot


def proc_stat(pid: int) -> ProcStat | None:
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            raw = f.read()
    except OSError:
        return None
    try:
        rest = raw.rsplit(b")", 1)[1].split()
        # rest[0] is field 3 (state): field n is rest[n - 3]
        return ProcStat(pid, rest[0].decode(), int(rest[1]), int(rest[3]), int(rest[19]))
    except (IndexError, ValueError):
        return None


def proc_uid(pid: int) -> int | None:
    try:
        return os.stat(f"/proc/{pid}").st_uid
    except OSError:
        return None


def live(st: ProcStat | None) -> bool:
    return st is not None and st.state not in ("Z", "X")


def all_pids() -> list[int]:
    return [int(p) for p in os.listdir("/proc") if p.isdigit()]


# --- the state directory -----------------------------------------------------------------------


class RunState:
    """The runner's state directory: one `run-<run_id>.json` per open run, `lost_runs.json`."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @classmethod
    def open(cls, path: Path) -> RunState:
        """Create (0700) or check the directory: it must be the runner's own and private."""
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = os.stat(path)
        if st.st_uid != os.getuid():
            raise PermissionError(f"state directory is owned by UID {st.st_uid}, not the runner")
        if st.st_mode & 0o077:
            os.chmod(path, 0o700)
        return cls(path)

    def _record_path(self, run_id: str) -> Path:
        if not RUN_ID_RE.match(run_id):
            raise ValueError("run_id must be 32 lower-case hex characters")
        return self.path / f"run-{run_id}.json"

    def _write_json(self, target: Path, obj: Any) -> None:
        tmp = target.with_name(target.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600)
        try:
            os.write(fd, json.dumps(obj).encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, target)

    def write_record(self, rec: dict[str, Any]) -> None:
        self._write_json(self._record_path(rec["run_id"]), rec)

    def remove_record(self, run_id: str) -> None:
        try:
            os.unlink(self._record_path(run_id))
        except FileNotFoundError:
            pass

    def records(self) -> list[dict[str, Any]]:
        out = []
        for p in sorted(self.path.glob("run-*.json")):
            try:
                rec = json.loads(p.read_text())
                if not isinstance(rec, dict):
                    raise ValueError("not an object")
            except (OSError, ValueError):
                rec = {"run_id": p.stem.removeprefix("run-"), "broken": True}
            rec["_file"] = str(p)
            out.append(rec)
        return out

    def lost(self) -> list[dict[str, Any]]:
        try:
            data = json.loads((self.path / LOST_FILE).read_text())
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def add_lost(self, entries: list[dict[str, Any]]) -> None:
        if entries:
            self._write_json(self.path / LOST_FILE, self.lost() + entries)

    def take_delivered(self, run_ids: set[str]) -> None:
        """After a `hello` reply carried them: keep only the others."""
        left = [e for e in self.lost() if e.get("run_id") not in run_ids]
        if left:
            self._write_json(self.path / LOST_FILE, left)
        else:
            try:
                os.unlink(self.path / LOST_FILE)
            except FileNotFoundError:
                pass


# --- the startup sweep -------------------------------------------------------------------------


def session_members(rec: dict[str, Any], uid: int) -> list[int]:
    """Live processes of `uid` that belong to the recorded run's session. Nothing when the
    session leader is alive with another start time (the pid, hence the session id, was
    reused)."""
    sid, start = rec.get("sid"), rec.get("script_start")
    if not isinstance(sid, int) or not isinstance(start, int):
        return []
    leader = proc_stat(sid)
    if live(leader) and leader.start != start:  # type: ignore[union-attr]
        return []
    out = []
    for pid in all_pids():
        st = proc_stat(pid)
        if live(st) and st.session == sid and st.start >= start and proc_uid(pid) == uid:  # type: ignore[union-attr]
            out.append(pid)
    return out


def recorded_supervisor(rec: dict[str, Any], uid: int) -> list[int]:
    pid, start = rec.get("supervisor_pid"), rec.get("supervisor_start")
    st = proc_stat(pid) if isinstance(pid, int) else None
    if live(st) and st.start == start and proc_uid(pid) == uid:  # type: ignore[union-attr,arg-type]
        return [pid]  # type: ignore[list-item]
    return []


def kill_until_gone(
    targets: Callable[[], list[int]],
    deadline_s: float,
    *,
    kill: Callable[[int, int], None] = os.kill,
) -> tuple[int, int]:
    """SIGKILL every target, repeat until none is alive, bounded. Returns (killed, survivors)."""
    seen: set[int] = set()
    end = time.monotonic() + deadline_s
    while True:
        now = targets()
        if not now:
            return len(seen), 0
        seen.update(now)
        for p in now:
            try:
                kill(p, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        _reap_any()
        if time.monotonic() >= end:
            return len(seen), len(targets())
        time.sleep(0.01)


def _reap_any() -> None:
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def startup_sweep(
    state: RunState, deleg: Any, uid: int, default_deadline_s: float = 10.0
) -> list[dict[str, Any]]:
    """Sweep every remaining record and stray `run-*` cgroup; returns the `lost_runs` entries."""
    from netmon.scriptrunner.cgroup import RunCgroup

    lost: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for rec in state.records():
        run_id = str(rec.get("run_id"))
        seen_ids.add(run_id)
        deadline = float(rec.get("kill_deadline_s") or default_deadline_s)
        swept = 0
        ok_id = bool(RUN_ID_RE.match(run_id))
        cg = RunCgroup.attach(deleg, f"run-{run_id}") if deleg is not None and ok_id else None
        if cg is not None:
            before = [p for p in cg.procs() if live(proc_stat(p))]
            try:
                cg.kill()
            except OSError:
                pass
            kill_until_gone(lambda c=cg: [p for p in c.procs() if live(proc_stat(p))], deadline)
            swept += len(before)
            cg.remove()

        def targets(r: dict[str, Any] = rec) -> list[int]:
            return session_members(r, uid) + recorded_supervisor(r, uid)

        k, survivors = kill_until_gone(targets, deadline)
        swept += k
        lost.append(
            {"run_id": run_id, "cause": "runner_restarted", "swept": swept, "survivors": survivors}
        )
        try:
            os.unlink(rec["_file"])
        except OSError:
            pass
    if deleg is not None:
        for cgdir in sorted(deleg.root.glob("run-*")):
            run_id = cgdir.name.removeprefix("run-")
            if run_id in seen_ids or not cgdir.is_dir() or not RUN_ID_RE.match(run_id):
                continue
            cg = RunCgroup.attach(deleg, cgdir.name)
            if cg is None:
                continue
            before = cg.procs()
            try:
                cg.kill()
            except OSError:
                pass
            _, survivors = kill_until_gone(
                lambda c=cg: [p for p in c.procs() if live(proc_stat(p))], default_deadline_s
            )
            cg.remove()
            lost.append(
                {
                    "run_id": run_id,
                    "cause": "runner_restarted",
                    "swept": len(before),
                    "survivors": survivors,
                }
            )
    state.add_lost(lost)
    return lost
