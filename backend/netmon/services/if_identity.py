"""[1.10 fix] An `snmp_interface` sensor follows its port by name.

The sensor stores `config.if_index` and `config.if_name` (ifName, else ifDescr, as the picker
showed it). A device can renumber its interfaces (a stack member or module added, a reboot, a
stack re-election): the stored ifIndex then belongs to another port. The rules, shared by the
poller (`poller.checks.snmp_interface`) and the "already has a sensor" marks of the interface
pickers (`GET /api/devices/{id}/snmp/interfaces`, the apply-template interface list):

- A sensor **follows the port at its ifIndex** when it has no stored name, or the port's ifName
  or ifDescr equals the stored name.
- Otherwise, when exactly one interface of the device answers the stored name (by ifName; when
  no ifName matches, by ifDescr), the sensor belongs to **that** interface: the poller re-points
  `config.if_index` to it (our database only; the device is only read) and starts a new counter
  baseline; the pickers mark that interface, not the old index.
- A stored name that no interface answers, or that several answer: today's behaviour (the
  stored ifIndex).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

# ifIndex -> (ifName, ifDescr) as text ("" when not answered)
Names = Mapping[int, tuple[str, str]]


def stored_name(config: Mapping[str, Any] | None) -> str:
    v = (config or {}).get("if_name")
    return v.strip() if isinstance(v, str) else ""


def stored_index(config: Mapping[str, Any] | None) -> int | None:
    try:
        return int((config or {}).get("if_index"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def matches(wanted: str, name: str, descr: str) -> bool:
    """The port (ifName, ifDescr) carries the stored name (no stored name: always)."""
    return not wanted or wanted in ((name or "").strip(), (descr or "").strip())


def resolve(wanted: str, names: Names) -> int | None:
    """The one ifIndex that answers `wanted` (ifName first, then ifDescr); None when no
    interface or several answer it."""
    if not wanted:
        return None
    for col in (0, 1):
        hits = [idx for idx, row in names.items() if (row[col] or "").strip() == wanted]
        if len(hits) == 1:
            return hits[0]
        if hits:
            return None  # ambiguous: ifIndex identity
    return None


def target_index(config: Mapping[str, Any] | None, names: Names) -> int | None:
    """The ifIndex an interface sensor belongs to on a device answering `names` (see the
    module docstring); None without a stored ifIndex."""
    idx = stored_index(config)
    if idx is None:
        return None
    wanted = stored_name(config)
    row = names.get(idx)
    if row is not None and matches(wanted, *row):
        return idx
    found = resolve(wanted, names)
    return found if found is not None else idx


def sensors_by_port(
    sensors: Iterable[tuple[int, Mapping[str, Any] | None]], names: Names
) -> dict[int, int]:
    """ifIndex -> the id of the (lowest-id) interface sensor that really follows that port.
    `sensors`: (sensor id, config) pairs, any order."""
    out: dict[int, int] = {}
    for sid, config in sorted(sensors, key=lambda x: x[0]):
        idx = target_index(config, names)
        if idx is not None:
            out.setdefault(idx, sid)
    return out
