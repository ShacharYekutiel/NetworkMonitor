"""[1.11 stage E] The read-only command catalog of the Linux collector (docs/design-1.11.md
§13.2; architecture § [1.11 stage E] Linux over SSH).

A query never carries a command line: it names a catalog id, and the catalog maps it to one
fixed argv. `ALLOWED_ARGV` is the complete set of argvs the SSH session may send (a second check
at the wire, `netmon.infra.linux.session.LinuxSession.run`). Every program here only reads:
`cat` of a `/proc` / `/etc` file, `df -P -k` and `systemctl list-units` (a list). No shell, no
pipes, no sudo.

Each entry has a parser from the command's text output to rows (`Row` dicts; numbers as numbers,
byte counts in bytes). Pure module."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

Row = dict[str, Any]

# file systems that hold no data of their own (memory, kernel views, container layers)
PSEUDO_FS = frozenset(
    {"tmpfs", "devtmpfs", "udev", "overlay", "squashfs", "none", "shm", "efivarfs", "proc",
     "sysfs", "cgroup", "cgroup2", "devpts", "mqueue", "debugfs", "tracefs", "securityfs",
     "pstore", "bpf", "configfs", "fusectl", "hugetlbfs", "autofs", "ramfs", "nsfs"}
)  # fmt: skip
PSEUDO_MOUNT_PREFIXES = ("/proc", "/sys", "/dev", "/run", "/snap/")


class CommandRefused(ValueError):  # noqa: N818 - a contract name
    """An argv that is not in the catalog: never sent."""


@dataclass(frozen=True)
class Command:
    id: str
    argv: tuple[str, ...]
    parse: Callable[[str], list[Row]]
    what: str  # one line for the safety summary
    # read twice, `sample_s` apart (CPU counters): the parser gets both outputs joined by "\0"
    twice: bool = False


def _num(v: str) -> int | float | None:
    try:
        return int(v)
    except ValueError:
        try:
            return float(v)
        except ValueError:
            return None


def parse_loadavg(text: str) -> list[Row]:
    parts = text.split()
    if len(parts) < 4 or "/" not in parts[3]:
        return []
    running, _, total = parts[3].partition("/")
    return [
        {
            "load1": _num(parts[0]),
            "load5": _num(parts[1]),
            "load15": _num(parts[2]),
            "running": _num(running),
            "processes": _num(total),
        }
    ]


MEMINFO_FIELDS = {
    "MemTotal": "mem_total",
    "MemFree": "mem_free",
    "MemAvailable": "mem_available",
    "Buffers": "buffers",
    "Cached": "cached",
    "SwapTotal": "swap_total",
    "SwapFree": "swap_free",
}


def parse_meminfo(text: str) -> list[Row]:
    row: Row = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        key = MEMINFO_FIELDS.get(name.strip())
        if key is None:
            continue
        parts = rest.split()
        if not parts or _num(parts[0]) is None:
            continue
        value = int(parts[0])
        row[key] = value * 1024 if len(parts) > 1 and parts[1].lower() == "kb" else value
    if "mem_total" not in row:
        return []
    if "mem_available" not in row:  # kernels before 3.14: free + buffers + page cache
        row["mem_available"] = sum(int(row.get(k) or 0) for k in ("mem_free", "buffers", "cached"))
    row["mem_used"] = int(row["mem_total"]) - int(row["mem_available"])
    row["swap_used"] = int(row.get("swap_total") or 0) - int(row.get("swap_free") or 0)
    return [row]


def _cpu_line(text: str) -> tuple[list[int], int] | None:
    first, cpus = None, 0
    for line in text.splitlines():
        if line.startswith("cpu "):
            first = [int(x) for x in line.split()[1:] if x.isdigit()]
        elif line.startswith("cpu") and line[3:4].isdigit():
            cpus += 1
    return (first, cpus) if first and len(first) >= 4 else None


def parse_cpu(text: str) -> list[Row]:
    """Two `/proc/stat` reads joined by NUL: the busy share between them (user nice system idle
    iowait irq softirq steal ...; guest time is already inside user)."""
    a_text, _, b_text = text.partition("\0")
    a, b = _cpu_line(a_text), _cpu_line(b_text)
    if a is None or b is None:
        return []
    va, vb = a[0], b[0]
    n = min(len(va), len(vb), 8)
    delta = [vb[i] - va[i] for i in range(n)]
    total = sum(delta)
    if total <= 0:
        return [{"cpu_pct": 0.0, "iowait_pct": 0.0, "steal_pct": 0.0, "cpus": b[1]}]
    idle = delta[3] + (delta[4] if n > 4 else 0)

    def pct(i: int) -> float:
        return round(100.0 * delta[i] / total, 2) if n > i else 0.0

    return [
        {
            "cpu_pct": round(100.0 * (total - idle) / total, 2),
            "iowait_pct": pct(4),
            "steal_pct": pct(7),
            "cpus": b[1],
        }
    ]


def parse_uptime(text: str) -> list[Row]:
    parts = text.split()
    if not parts or _num(parts[0]) is None:
        return []
    return [{"uptime_s": _num(parts[0]), "idle_s": _num(parts[1]) if len(parts) > 1 else None}]


def parse_os_release(text: str) -> list[Row]:
    row: Row = {}
    for line in text.splitlines():
        k, sep, v = line.partition("=")
        if not sep or not k.strip().isidentifier():
            continue
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if k in ("ID", "NAME", "VERSION_ID", "PRETTY_NAME", "VERSION"):
            row[k.lower()] = v
    return [row] if row else []


def parse_kernel(text: str) -> list[Row]:
    v = text.strip()
    return [{"kernel": v}] if v else []


def parse_df(text: str) -> list[Row]:
    """`df -P -k`: Filesystem 1024-blocks Used Available Capacity Mounted-on (POSIX format: one
    line per file system; the mount point may hold spaces, it is the rest of the line)."""
    out: list[Row] = []
    for line in text.splitlines()[1:]:
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        fs, size, used, avail, _cap, mount = parts
        if not (size.isdigit() and used.isdigit() and avail.isdigit()):
            continue
        if fs in PSEUDO_FS or mount.startswith(PSEUDO_MOUNT_PREFIXES) or int(size) == 0:
            continue
        out.append(
            {
                "mount": mount,
                "filesystem": fs,
                "size_b": int(size) * 1024,
                "used_b": int(used) * 1024,
                "avail_b": int(avail) * 1024,
            }
        )
    return out


NETDEV_COLUMNS = (
    "rx_bytes", "rx_packets", "rx_errors", "rx_drop", "rx_fifo", "rx_frame", "rx_compressed",
    "rx_multicast", "tx_bytes", "tx_packets", "tx_errors", "tx_drop",
)  # fmt: skip


def parse_netdev(text: str) -> list[Row]:
    out: list[Row] = []
    for line in text.splitlines()[2:]:
        name, sep, rest = line.partition(":")
        if not sep:
            continue
        values = rest.split()
        if len(values) < len(NETDEV_COLUMNS) or not all(v.isdigit() for v in values[:12]):
            continue
        row: Row = {"name": name.strip()}
        for col, v in zip(NETDEV_COLUMNS, values, strict=False):
            if col in ("rx_bytes", "rx_errors", "rx_drop", "tx_bytes", "tx_errors", "tx_drop"):
                row[col] = int(v)
        out.append(row)
    return out


def parse_failed_units(text: str) -> list[Row]:
    out: list[Row] = []
    for line in text.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4 or "." not in parts[0]:
            continue
        out.append(
            {
                "unit": parts[0].lstrip("●* "),
                "load": parts[1],
                "active": parts[2],
                "sub": parts[3],
                "description": parts[4] if len(parts) > 4 else "",
            }
        )
    return out


CATALOG: dict[str, Command] = {
    c.id: c
    for c in (
        Command("loadavg", ("cat", "/proc/loadavg"), parse_loadavg, "load average"),
        Command("meminfo", ("cat", "/proc/meminfo"), parse_meminfo, "memory and swap"),
        Command("cpu", ("cat", "/proc/stat"), parse_cpu, "CPU time counters", twice=True),
        Command("uptime", ("cat", "/proc/uptime"), parse_uptime, "uptime"),
        Command("os_release", ("cat", "/etc/os-release"), parse_os_release, "OS release"),
        Command("kernel", ("cat", "/proc/sys/kernel/osrelease"), parse_kernel, "kernel version"),
        Command("df", ("df", "-P", "-k"), parse_df, "file system usage"),
        Command("netdev", ("cat", "/proc/net/dev"), parse_netdev, "network interface counters"),
        Command(
            "failed_units",
            ("systemctl", "list-units", "--state=failed", "--no-legend", "--plain", "--no-pager"),
            parse_failed_units,
            "failed systemd units",
        ),
    )
}
ALLOWED_ARGV: frozenset[tuple[str, ...]] = frozenset(c.argv for c in CATALOG.values())
# the programs of the catalog (a test asserts every argv starts with one of them)
READ_ONLY_PROGRAMS = ("cat", "df", "systemctl")
SAFE_ARG_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/-_.=")


def command_line(argv: tuple[str, ...] | list[str]) -> str:
    """The exec request's command text of a catalog argv; anything else raises CommandRefused
    (the argv must be one of the catalog's, and every argument plain: no shell syntax)."""
    t = tuple(argv)
    if t not in ALLOWED_ARGV:
        raise CommandRefused(f"not a catalog command: {' '.join(t)[:80]}")
    for a in t:
        if not a or not set(a) <= SAFE_ARG_CHARS:
            raise CommandRefused("a catalog argument holds a character the collector never sends")
    if t[0] == "systemctl" and t[1] != "list-units":
        raise CommandRefused("only systemctl list-units is read")
    return " ".join(t)
