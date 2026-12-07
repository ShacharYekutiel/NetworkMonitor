"""ESXi finding 3 (owner decision: red stays DOWN, no mapping change, no version bump): a host's
"Host state" sensor read "overall: down" with no reason; 8 hosts were red because of one sticky
triggered alarm ("Host storage connectivity"). The message now names the alarm(s) triggered on
that object — "overall: red — Host storage connectivity" — from the alarm data the job already
has (the mirrored `triggeredAlarmState` and the session's alarm-definition cache; definitions
not cached yet: one call for the whole job, as in the `alarms` mode)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from netmon.infra.bindings.service import _channels
from netmon.infra.collector.interface import WHY_SUFFIX, CollectResult, QueryResult
from netmon.infra.collector.writer import Target, WriteItem, evaluate_target, rollup_message
from netmon.infra.kinds import vsphere as vkind
from netmon.infra.vsphere import alarms, mirror

LIB = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library" / "vmware"
T0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
STORAGE = {"name": "Host storage connectivity", "system_name": None}
CPU = {"name": "Host CPU usage", "system_name": "alarm.HostCPUUsageAlarm"}


@dataclass
class _O:
    alarm: Any = None
    entity: Any = None
    overallStatus: str = "red"  # noqa: N815 - the vSphere property name
    time: Any = T0
    acknowledged: bool = False
    _moId: str | None = None  # noqa: N815


def _st(alarm: str, entity: str, status: str = "red") -> _O:
    return _O(alarm=_O(_moId=alarm), entity=_O(_moId=entity), overallStatus=status)


def _objects() -> dict[str, mirror.MObj]:
    return {
        "domain-c1": mirror.MObj(  # the cluster: the hosts' states propagate up to it
            "ClusterComputeResource",
            {"name": "c1", "triggeredAlarmState": [_st("alarm-7", "host-1")]},
        ),
        "host-1": mirror.MObj(
            "HostSystem",
            {
                "name": "esx1",
                "overallStatus": "red",
                "triggeredAlarmState": [
                    _st("alarm-9", "host-1", "yellow"),
                    _st("alarm-7", "host-1"),
                    _st("alarm-3", "host-1", "green"),  # not triggered
                ],
            },
        ),
        "host-2": mirror.MObj("HostSystem", {"name": "esx2", "overallStatus": "green"}),
    }


# ------------------------------------------------------------------ the names
def test_names_on_an_entity_red_first() -> None:
    found = alarms.states(_objects())
    defs = {"alarm-7": STORAGE, "alarm-9": CPU}
    assert alarms.names_on(found, defs, "host-1") == "Host storage connectivity, Host CPU usage"
    assert alarms.names_on(found, defs, "host-2") is None
    # a definition not read (yet): its system name, else the alarm's id
    assert alarms.names_on(found, {}, "host-1") == "alarm-7, alarm-9"


def test_names_on_are_capped() -> None:
    objs = {
        "host-1": mirror.MObj(
            "HostSystem",
            {"triggeredAlarmState": [_st(f"alarm-{i}", "host-1") for i in range(6)]},
        )
    }
    defs = {f"alarm-{i}": {"name": f"A{i}"} for i in range(6)}
    assert alarms.names_on(alarms.states(objs), defs, "host-1") == "A0, A1, A2, +3 more"


@dataclass
class _Session:
    objects: dict[str, mirror.MObj]
    alarm_defs: dict[str, dict[str, Any]] = field(default_factory=dict)
    asked: list[list[str]] = field(default_factory=list)

    @property
    def mirror(self) -> Any:
        return self

    async def alarm_definitions(self, refs: list[str], timeout: float) -> dict[str, Any]:
        self.asked.append(list(refs))
        self.alarm_defs.update({r: {"alarm-7": STORAGE, "alarm-9": CPU}[r] for r in refs})
        return self.alarm_defs


async def test_objects_rows_carry_the_alarm_names_of_overall_status() -> None:
    s = _Session(_objects(), alarm_defs={"alarm-9": CPU})
    rows = [
        {"moref": "host-1", "name": "esx1", "overall": "red"},
        {"moref": "host-2", "name": "esx2", "overall": "green"},
    ]
    out = await vkind.with_alarm_names(s, rows, {"overall": "overallStatus"}, 5.0, 1024)
    assert out[0]["overall" + WHY_SUFFIX] == "Host storage connectivity, Host CPU usage"
    assert out[1]["overall" + WHY_SUFFIX] is None
    assert s.asked == [["alarm-7"]]  # one call, only the definitions not cached


async def test_no_overall_field_no_lookup() -> None:
    s = _Session(_objects())
    rows = [{"moref": "host-1", "power": "poweredOn"}]
    out = await vkind.with_alarm_names(s, rows, {"power": "runtime.powerState"}, 5.0, 1024)
    assert out == [{"moref": "host-1", "power": "poweredOn"}] and s.asked == []


# ------------------------------------------------------------------ the host-state sensor
def _state_sensor() -> dict[str, Any]:
    t = yaml.safe_load((LIB / "vmware_esxi_host.yaml").read_text(encoding="utf-8"))
    return next(s for s in t["sensors"] if s["id"] == "state")


def _eval(row: dict[str, Any]) -> Any:
    d = _state_sensor()
    res = CollectResult(
        "j", "vsphere", 1, "2026-12-07T09:00:00+00:00", "2026-12-07T09:00:01+00:00", "ok",
        results=[QueryResult("state", 7, "ok", rows=[row])],
    )  # fmt: skip
    t = Target(42, "sensor", "state", 7, d)
    return evaluate_target(t, WriteItem(res, [t], None, None), _channels(d["channels"]), {})


BASE = {
    "moref": "host-1",
    "connection": "connected",
    "power": "poweredOn",
    "maintenance": "false",
    "overall": "green",
    "boot_time": "2026-12-01T00:00:00Z",
}


def test_red_stays_down_and_names_the_alarm() -> None:
    ev = _eval({**BASE, "overall": "red", "overall" + WHY_SUFFIX: "Host storage connectivity"})
    assert ev.status == "down"  # the owner's decision: red in vCenter is DOWN
    assert ev.message == "overall: red — Host storage connectivity"


def test_red_without_alarm_data_keeps_the_old_message() -> None:
    ev = _eval({**BASE, "overall": "red"})
    assert (ev.status, ev.message) == ("down", "overall: down")


def test_yellow_is_a_warning_with_its_alarm() -> None:
    ev = _eval({**BASE, "overall": "yellow", "overall" + WHY_SUFFIX: "Host CPU usage"})
    assert (ev.status, ev.message) == ("warning", "overall: yellow — Host CPU usage")


def test_green_is_up_and_disconnected_is_down() -> None:
    assert _eval(BASE).status == "up"
    ev = _eval({**BASE, "connection": "disconnected"})
    assert (ev.status, ev.message) == ("down", "connection: down")
    ev = _eval({**BASE, "connection": "notResponding"})
    assert ev.status == "down"


# ------------------------------------------------------------------ the vCenter alarms rollup
def test_alarms_rollup_names_the_alarm_and_each_entity() -> None:
    t = yaml.safe_load((LIB / "vmware_vcenter.yaml").read_text(encoding="utf-8"))
    r = next(x for x in t["rollups"] if x["id"] == "alarms")
    rows = [
        {
            "label": "Host storage connectivity",
            "status": "red",
            "excluded": False,
            "entity_name": f"esx{i}",
        }
        for i in range(1, 9)
    ]
    msg = rollup_message(r, rows, "label")
    assert msg == "Red: " + ", ".join(f"Host storage connectivity (esx{i})" for i in range(1, 9))
    rows.append({"label": "Old", "status": "red", "excluded": False})  # no entity: the label
    assert rollup_message(r, rows, "label").endswith("(esx8), Old")
