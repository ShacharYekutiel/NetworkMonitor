"""[infra-S1] Unexpected power-off — owner decision 3 (data-model § Inventory conditions).

Pure: how an `on → off` change of a VM is explained, from the tasks / events found within
`infra_vsphere_poweroff_lookback_s` before the change and the guest state seen before it:

(a) a power-off / shutdown / reset task or event of that VM with a non-empty user name →
    `user` ("powered off by <user>");
(c) a guest shutdown event, or the guest state `shuttingDown` seen before `off` → `guest`
    ("shut down from the guest");
otherwise `unknown` ("power-off source unknown").

(b) maintenance (the VM's host in maintenance mode, or a maintenance window covering the VM's or
its host's device) is decided on the database side; `condition()` takes it as a flag. Which
tasks / events vCenter writes for each source is **unverified** (IT.6.12-3): vcsim records the
power-off task with `TaskReasonUser` and a `VmPoweredOffEvent` with the session's user."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from netmon.infra.collector.interface import PowerOff

USER_TASKS = frozenset(
    {"VirtualMachine.powerOff", "VirtualMachine.shutdownGuest", "VirtualMachine.reset"}
)
USER_EVENTS = frozenset({"VmPoweredOffEvent", "VmGuestShutdownEvent", "VmResettingEvent"})
GUEST_EVENTS = frozenset({"VmGuestShutdownEvent"})
EVENT_TYPES = tuple(sorted(USER_EVENTS | GUEST_EVENTS))  # what the lookup asks vCenter for


@dataclass(frozen=True)
class Evidence:
    kind: str  # "task" | "event"
    name: str  # task descriptionId (`VirtualMachine.powerOff`) or event type (`VmPoweredOffEvent`)
    user: str | None = None
    time: datetime | None = None


def classify(evidence: Iterable[Evidence], guest_state_before: str | None = None) -> PowerOff:
    items = sorted(
        evidence, key=lambda e: e.time.timestamp() if e.time else 0.0, reverse=True
    )  # newest first
    for e in items:
        named = (e.kind == "task" and e.name in USER_TASKS) or (
            e.kind == "event" and e.name in USER_EVENTS
        )
        if named and e.user and e.user.strip():
            return PowerOff("user", e.user.strip()[:256])
    if guest_state_before == "shuttingDown" or any(
        e.kind == "event" and e.name in GUEST_EVENTS for e in items
    ):
        return PowerOff("guest")
    return PowerOff("unknown")


DETAIL = {
    "user": "powered off by {user}",
    "guest": "shut down from the guest",
    "unknown": "power-off source unknown",
    "maintenance": "powered off during maintenance",
}


def detail(p: PowerOff, in_maintenance: bool = False) -> str:
    if p.source == "user":
        return DETAIL["user"].format(user=p.user or "?")[:200]
    if p.source == "unknown" and in_maintenance:
        return DETAIL["maintenance"]
    return DETAIL[p.source]


def condition(
    p: PowerOff, *, in_maintenance: bool = False, alert_every_power_off: bool = False
) -> tuple[bool, str]:
    """(down?, detail) of the `power_off_unexpected` condition for one `on → off` change."""
    text = detail(p, in_maintenance)
    if alert_every_power_off:
        return True, text
    if p.source in ("user", "guest") or in_maintenance:
        return False, text
    return True, text
