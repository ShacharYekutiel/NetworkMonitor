"""[infra-S1] Unexpected power-off — owner decision 3 (data-model § Inventory conditions).

Pure: how an `on → off` change of a VM is explained, from the tasks / events found within
`infra_vsphere_poweroff_lookback_s` before the change and the guest state seen before it:

(a) a power-off / shutdown / reset task or event of that VM with a non-empty user name →
    `user` ("powered off by <user>" / "כובה על ידי <user>": every detail has en and he,
    `DETAIL_L10N`, the user name kept as it is);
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


# The detail of each source in both languages (the condition's `detail` / `detail_l10n`, the
# `infra_object_change` power event). The user name is data: inserted as it is, never translated.
DETAIL_L10N: dict[str, dict[str, str]] = {
    "user": {"en": "powered off by {user}", "he": "כובה על ידי {user}"},
    "user_unnamed": {"en": "powered off by a user", "he": "כובה על ידי משתמש"},
    "guest": {"en": "shut down from the guest", "he": "כובה מתוך מערכת ההפעלה של המכונה"},
    "unknown": {"en": "power-off source unknown", "he": "מקור הכיבוי לא ידוע"},
    "maintenance": {"en": "powered off during maintenance", "he": "כובה במהלך תחזוקה"},
}
DETAIL = {k: v["en"] for k, v in DETAIL_L10N.items()}  # the English texts (older callers)
DETAIL_MAX = 200


def _kind(p: PowerOff, in_maintenance: bool) -> str:
    if p.source == "user":
        return "user" if p.user else "user_unnamed"
    if p.source == "unknown" and in_maintenance:
        return "maintenance"
    return p.source if p.source in DETAIL_L10N else "unknown"


def detail_l10n(p: PowerOff | None, in_maintenance: bool = False) -> dict[str, str]:
    """`{en, he}` of the power-off detail (the user name kept as it is)."""
    p = p or PowerOff("unknown")
    texts = DETAIL_L10N[_kind(p, in_maintenance)]
    return {lang: t.format(user=p.user or "")[:DETAIL_MAX] for lang, t in texts.items()}


def detail(p: PowerOff | None, in_maintenance: bool = False) -> str:
    return detail_l10n(p, in_maintenance)["en"]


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
