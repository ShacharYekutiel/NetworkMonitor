"""Samplers of the harness: this process (CPU, RSS), the PostgreSQL server (database size, WAL,
CPU of its processes), the event loop (lag probe), and latency series.

CPU and RSS come from `/proc` (Linux); elsewhere (native Windows) `os.times()` gives this
process's CPU and the rest is reported as `null` ("not measured on this platform"), never
guessed."""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

PROC = Path("/proc")


def pct(values: Iterable[float], p: float) -> float | None:
    """Nearest-rank percentile; None without values."""
    vals = sorted(values)
    if not vals:
        return None
    rank = max(1, math.ceil(p * len(vals)))
    return vals[rank - 1]


def summary(values: list[float], digits: int = 1) -> dict[str, Any]:
    def r(v: float | None) -> float | None:
        return None if v is None else round(v, digits)

    return {
        "n": len(values),
        "p50": r(pct(values, 0.5)),
        "p95": r(pct(values, 0.95)),
        "max": r(max(values) if values else None),
    }


def _ticks() -> float:
    try:
        return float(os.sysconf("SC_CLK_TCK"))
    except (AttributeError, ValueError, OSError):
        return 100.0


def proc_cpu_s(pid: int | str = "self") -> float | None:
    """utime + stime of a process in seconds (Linux /proc), None elsewhere."""
    try:
        fields = (PROC / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / _ticks()
    except (OSError, IndexError, ValueError):
        if pid == "self":
            t = os.times()
            return t.user + t.system
        return None


def proc_rss_bytes(pid: int | str = "self") -> int | None:
    try:
        for line in (PROC / str(pid) / "status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def postgres_pids() -> list[int]:
    """Processes named `postgres` on this host (the database is on the same host in the
    reference setup); empty where /proc is not available."""
    out = []
    try:
        for d in PROC.iterdir():
            if d.name.isdigit():
                with contextlib.suppress(OSError):
                    if (d / "comm").read_text().strip() in ("postgres", "postmaster"):
                        out.append(int(d.name))
    except OSError:
        return []
    return out


class PostgresCpu:
    """CPU seconds used by the PostgreSQL processes of this host since `start()`. Backends are
    per connection and come and go, so a plain sum would lose the time of exited ones (and
    can even go down): every `sample()` adds each live process's increase since the previous
    sample (a process first seen after the start counts from zero). Sample often (the
    harness samples every 10 s); the last interval of a backend that exits between two
    samples is the only time lost."""

    def __init__(self) -> None:
        self.available = bool(postgres_pids())
        self.used = 0.0
        self._last: dict[int, float] = {}
        if self.available:
            for p in postgres_pids():
                v = proc_cpu_s(p)
                if v is not None:
                    self._last[p] = v

    def sample(self) -> None:
        if not self.available:
            return
        now: dict[int, float] = {}
        for p in postgres_pids():
            v = proc_cpu_s(p)
            if v is None:
                continue
            now[p] = v
            self.used += max(0.0, v - self._last.get(p, 0.0))
        self._last = now

    def read(self) -> float | None:
        self.sample()
        return self.used if self.available else None


class CpuMeter:
    """CPU % (of one core) between `start()` and `read()`; None when not measurable."""

    def __init__(self, reader: Any) -> None:
        self.reader = reader
        self.t0 = time.monotonic()
        self.c0 = reader()

    def read(self) -> float | None:
        c1 = self.reader()
        dt = time.monotonic() - self.t0
        if c1 is None or self.c0 is None or dt <= 0:
            return None
        return round(100.0 * (c1 - self.c0) / dt, 1)


class LoopProbe:
    """Event-loop lag: a task sleeps `interval_s` and records how late it wakes up (ms)."""

    def __init__(self, interval_s: float = 0.1) -> None:
        self.interval_s = interval_s
        self.samples: list[float] = []
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="harness-loop-probe")

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            t = loop.time()
            await asyncio.sleep(self.interval_s)
            self.samples.append(max(0.0, (loop.time() - t - self.interval_s) * 1000.0))

    def reset(self) -> None:
        self.samples = []

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task


class RssPeak:
    def __init__(self) -> None:
        self.max = proc_rss_bytes() or 0

    def sample(self) -> None:
        v = proc_rss_bytes()
        if v is not None:
            self.max = max(self.max, v)


async def pg_stats(conn: Any) -> dict[str, Any]:
    """Database size and cumulative WAL bytes (PostgreSQL ≥ 14 `pg_stat_wal`)."""
    size = await conn.fetchval("SELECT pg_database_size(current_database())")
    wal = None
    with contextlib.suppress(Exception):
        wal = await conn.fetchval("SELECT wal_bytes FROM pg_stat_wal")
    return {"size": int(size), "wal": int(wal) if wal is not None else None}
