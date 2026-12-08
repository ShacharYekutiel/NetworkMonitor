"""[infra-S1] S1-04: unexpected power-off — owner decision 3 (data-model § Inventory
conditions). The classification table (pure), and on vcsim: a power-off by a vCenter user is
classified `user` in the inventory delta."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.collector.interface import DeviceRef, ExecCtx, PowerOff
from netmon.infra.vsphere import poweroff, session
from netmon.infra.vsphere.poweroff import Evidence

T = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

CLASSIFY = [
    # (case, evidence, guest state before, expected)
    (
        "user_task",
        [Evidence("task", "VirtualMachine.powerOff", "ops", T)],
        None,
        PowerOff("user", "ops"),
    ),
    (
        "user_event",
        [Evidence("event", "VmPoweredOffEvent", "VSPHERE.LOCAL\\admin", T)],
        None,
        PowerOff("user", "VSPHERE.LOCAL\\admin"),
    ),
    (
        "user_shutdown_task",
        [Evidence("task", "VirtualMachine.shutdownGuest", "ops", T)],
        None,
        PowerOff("user", "ops"),
    ),
    (
        "user_reset_event",
        [Evidence("event", "VmResettingEvent", "ops", T)],
        None,
        PowerOff("user", "ops"),
    ),
    (
        "event_without_user",
        [Evidence("event", "VmPoweredOffEvent", "", T)],
        None,
        PowerOff("unknown"),
    ),
    (
        "other_task_with_user",
        [Evidence("task", "VirtualMachine.rename", "ops", T)],
        None,
        PowerOff("unknown"),
    ),
    ("guest_event", [Evidence("event", "VmGuestShutdownEvent", None, T)], None, PowerOff("guest")),
    ("guest_state", [], "shuttingDown", PowerOff("guest")),
    ("nothing", [], None, PowerOff("unknown")),
    ("nothing_running_before", [], "running", PowerOff("unknown")),
    (
        "newest_wins",
        [
            Evidence("task", "VirtualMachine.powerOff", "older", T - timedelta(minutes=5)),
            Evidence("event", "VmPoweredOffEvent", "newer", T),
        ],
        None,
        PowerOff("user", "newer"),
    ),
    (
        "user_before_guest",
        [Evidence("event", "VmGuestShutdownEvent", "ops", T)],
        "shuttingDown",
        PowerOff("user", "ops"),
    ),
]


@pytest.mark.parametrize(
    ("evidence", "guest", "expected"), [c[1:] for c in CLASSIFY], ids=[c[0] for c in CLASSIFY]
)
def test_classification_table(
    evidence: list[Evidence], guest: str | None, expected: PowerOff
) -> None:
    assert poweroff.classify(evidence, guest) == expected


CONDITION = [
    # (source, in maintenance, alert every power-off) -> (down, detail)
    (PowerOff("user", "ops"), False, False, (False, "powered off by ops")),
    (PowerOff("guest"), False, False, (False, "shut down from the guest")),
    (
        PowerOff("unknown"),
        True,
        False,
        (False, "powered off during maintenance"),
    ),  # host in maintenance
    (PowerOff("unknown"), False, False, (True, "power-off source unknown")),
    (PowerOff("user", "ops"), False, True, (True, "powered off by ops")),  # alert_every_power_off
    (PowerOff("guest"), False, True, (True, "shut down from the guest")),
    (PowerOff("unknown"), False, True, (True, "power-off source unknown")),
    (PowerOff("unknown"), True, True, (True, "powered off during maintenance")),
]


@pytest.mark.parametrize(("p", "maint", "every", "expected"), CONDITION)
def test_condition_table(p: PowerOff, maint: bool, every: bool, expected: tuple[bool, str]) -> None:
    assert poweroff.condition(p, in_maintenance=maint, alert_every_power_off=every) == expected


def _secret(vc: Any) -> dict[str, Any]:
    return {
        "username": vc.username,
        "password": vc.password,
        "port": int(vc.port),
        "ca_pem": Path(vc.ca_file).read_text(encoding="ascii"),
    }


@pytest.mark.vcsim
async def test_vcsim_power_off_by_user(vcsim_factory: Any) -> None:
    vc = vcsim_factory()
    s = session.VsphereSession()
    await s.open(DeviceRef(1, "vc", vc.host), _secret(vc))
    ctx = ExecCtx(vsphere_update_interval_s=0, vsphere_tags_interval_s=3600)
    await s.refresh_inventory(ctx)
    d = s.take_inventory()
    assert d is not None and d.poweroff == {}
    vm = next(o.ref for o in d.added if o.type == "vm" and o.attributes["power"] == "on")

    def off(content: Any) -> str:
        task = s._pv.vim.VirtualMachine(vm, content.rootFolder._stub).PowerOffVM_Task()  # noqa: SLF001
        for _ in range(200):
            if task.info.state in ("success", "error"):
                return str(task.info.state)
            time.sleep(0.05)
        return "timeout"

    assert await s.call(off) == "success"
    await s.refresh_inventory(ctx)
    d = s.take_inventory()
    assert d is not None and [c.attrs for c in d.changed if c.ref == vm] == [{"power": "off"}]
    p = d.poweroff[vm]
    assert p.source == "user" and p.user in (vc.username, "vcsim")
    assert poweroff.condition(p) == (False, f"powered off by {p.user}")
    await s.close()
