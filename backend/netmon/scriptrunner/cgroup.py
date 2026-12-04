"""[infra-S8] S8-03: per-run cgroups when a cgroup v2 subtree is delegated to the runner
(architecture § IT.13.5, S8-D1 (4) and (7)): systemd `Delegate=yes`, or an explicit directory in
`NETMON_RUNNER_CGROUP`.

Each capability is detected on its own, so the reported modes are exact:
- `kill`: the run's `cgroup.kill` (Linux >= 5.14) → `kill_mode: "cgroup"`;
- `pids`: the `pids` controller enabled for the runs → `pids.max = custom_scripts_max_processes`,
  exact per run → `process_limit_mode: "cgroup"`;
- `memory`: the `memory` controller → `memory.max` per run (RLIMIT_DATA is set as well) →
  `memory_limit_mode: "cgroup"`.
Without delegation (a default Docker container, this dev box's cgroup v1) the modes are
`subreaper`, `rlimit`, `rlimit_data`, shown on the runner card.

cgroup v2's "no internal processes" rule: controllers can only be enabled for the children of a
cgroup that holds no process itself, so when the runner sits in the delegated cgroup it first
moves itself into a `runner` leaf. The script child joins its run's cgroup itself, before
`execve`; the per-run supervisor stays outside, so `cgroup.kill` never kills it.

The only files this module writes are cgroup control files under the delegated directory.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Delegation:
    root: Path
    kill: bool
    pids: bool
    memory: bool


def _write(path: Path, text: str) -> None:
    """Write a cgroup control file (the only write path of this module; never the scripts dir)."""
    fd = os.open(path, os.O_WRONLY | os.O_CLOEXEC)
    try:
        os.write(fd, text.encode("ascii"))
    finally:
        os.close(fd)


def _own_v2_cgroup() -> Path | None:
    try:
        lines = Path("/proc/self/cgroup").read_text().splitlines()
        mounts = [ln.split() for ln in Path("/proc/self/mountinfo").read_text().splitlines()]
    except OSError:
        return None
    for ln in lines:
        hid, _, rel = ln.split(":", 2)
        if hid != "0":
            continue
        for m in mounts:
            if m[m.index("-") + 1] == "cgroup2":
                base = Path(m[4])
                own = base / rel.lstrip("/")
                if (own / "cgroup.procs").exists():
                    return own
    return None


def detect(explicit: str | None) -> Delegation | None:
    """The delegated subtree, or None. `explicit`: NETMON_RUNNER_CGROUP."""
    root = Path(explicit) if explicit else _own_v2_cgroup()
    if root is None or not (root / "cgroup.procs").exists():
        return None
    if not os.access(root / "cgroup.procs", os.W_OK) or not os.access(root, os.W_OK):
        return None
    me = str(os.getpid())
    try:
        if me in (root / "cgroup.procs").read_text().split():
            leaf = root / "runner"
            leaf.mkdir(exist_ok=True)
            _write(leaf / "cgroup.procs", "0")
    except OSError:
        return None
    enabled = set()
    available = set((root / "cgroup.controllers").read_text().split())
    for ctl in ("pids", "memory"):
        if ctl in available:
            try:
                _write(root / "cgroup.subtree_control", f"+{ctl}")
                enabled.add(ctl)
            except OSError:
                pass
    probe = root / f"probe-{os.getpid()}"
    try:
        probe.mkdir()
    except OSError:
        return None
    try:
        kill = (probe / "cgroup.kill").exists()
        pids = "pids" in enabled and (probe / "pids.max").exists()
        memory = "memory" in enabled and (probe / "memory.max").exists()
    finally:
        probe.rmdir()
    return Delegation(root, kill, pids, memory)


class RunCgroup:
    """One run's cgroup: created before the fork, joined by the script child, killed and
    removed after the run."""

    def __init__(self, deleg: Delegation, name: str, max_processes: int, memory_bytes: int):
        self.deleg = deleg
        self.path = deleg.root / name
        self.path.mkdir()
        if deleg.pids:
            _write(self.path / "pids.max", str(max_processes))
        if deleg.memory:
            _write(self.path / "memory.max", str(memory_bytes))
            if (self.path / "memory.swap.max").exists():
                try:
                    _write(self.path / "memory.swap.max", "0")
                except OSError:
                    pass

    @classmethod
    def attach(cls, deleg: Delegation, name: str) -> RunCgroup | None:
        """An existing run cgroup (the server's sweeps), or None."""
        path = deleg.root / name
        if not path.is_dir():
            return None
        obj = cls.__new__(cls)
        obj.deleg, obj.path = deleg, path
        return obj

    def join_self(self) -> None:
        """Called in the script child before execve."""
        _write(self.path / "cgroup.procs", "0")

    def procs(self) -> list[int]:
        try:
            return [int(p) for p in (self.path / "cgroup.procs").read_text().split()]
        except (OSError, ValueError):
            return []

    def kill(self) -> None:
        if self.deleg.kill:
            _write(self.path / "cgroup.kill", "1")

    def _events(self, name: str) -> dict[str, int]:
        try:
            out = {}
            for ln in (self.path / name).read_text().splitlines():
                k, v = ln.split()
                out[k] = int(v)
            return out
        except (OSError, ValueError):
            return {}

    def oom_killed(self) -> bool:
        return self.deleg.memory and self._events("memory.events").get("oom_kill", 0) > 0

    def pids_hit(self) -> bool:
        return self.deleg.pids and self._events("pids.events").get("max", 0) > 0

    def remove(self, deadline_s: float = 2.0) -> bool:
        end = time.monotonic() + deadline_s
        while True:
            try:
                self.path.rmdir()
                return True
            except FileNotFoundError:
                return True
            except OSError:
                if time.monotonic() >= end:
                    return False
                if self.procs():
                    try:
                        self.kill()
                    except OSError:
                        pass
                time.sleep(0.01)
