"""[infra-S1] S1-11 inventory conditions (data-model § Inventory conditions): the pure
evaluation table, the exclusions (templates, removed objects, host maintenance mode, maintenance
windows), the condition sensors (counts, status, "<n> VMs: …" text ≤ 10 names, worst first),
the unexpected power-off rule (owner decision 3, sticky until power-on), switching a condition
off / on, a params change re-evaluating every object, the routes (422 locations, audit), and an
alert rule on a condition sensor firing once for two VMs. Fed with synthetic `InventoryDelta`s
through the F0 batch writer (no vcsim)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector.interface import InventoryChange, InventoryDelta, PowerOff
from netmon.infra.inventory import conditions as ic
from netmon.infra.inventory import writer as iw
from netmon.infra.vsphere import conditions as cd
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.test_infra_inventory_writer import (
    CLUSTER,
    _lab,
    _set,
    feed,
    full,
    host,
    rows,
    vm,
)

T0 = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


@pytest.fixture
async def virt(rt: Runtime, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_virtualization"] = True
    rt.infra_inventory_state = iw.InventoryState()
    rt.infra_condition_state = ic.CondState()
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_virtualization", None)
        for h in rt.infra_inventory_state.frame_timers.values():
            h.cancel()


ALL_ON = dict.fromkeys(cd.CONDITIONS, True)


def _ago(days: float, at: datetime = T0) -> str:
    return (at - timedelta(days=days)).isoformat().replace("+00:00", "Z")


# ------------------------------------------------------------------ pure
@pytest.mark.parametrize(
    ("attrs", "facts", "want"),
    [
        ({"power": "on", "snapshot_oldest": _ago(1)}, cd.Facts(), {}),
        ({"power": "on", "snapshot_oldest": _ago(3)}, cd.Facts(), {"snapshot_age": "warning"}),
        ({"power": "off", "snapshot_oldest": _ago(14)}, cd.Facts(), {"snapshot_age": "down"}),
        (
            {"power": "on", "tools": "not_running", "tools_version_status": "guestToolsCurrent"},
            cd.Facts(),
            {"tools_not_running": "warning"},
        ),  # fmt: skip
        (
            {
                "power": "on",
                "tools": "not_running",
                "tools_version_status": "guestToolsNotInstalled",
            },
            cd.Facts(),
            {},
        ),  # only_installed (default true)  # fmt: skip
        (
            {"power": "off", "tools": "not_running", "tools_version_status": "guestToolsCurrent"},
            cd.Facts(),
            {},
        ),  # fmt: skip
        (
            {"power": "on", "tools": "running", "heartbeat": "red"},
            cd.Facts(),
            {"heartbeat_lost": "down"},
        ),  # fmt: skip
        ({"power": "on", "tools": "not_installed", "heartbeat": "red"}, cd.Facts(), {}),
        ({"power": "on", "guest_disk_max_pct": 86}, cd.Facts(), {"guest_disk_full": "warning"}),
        ({"power": "on", "guest_disk_max_pct": 95.0}, cd.Facts(), {"guest_disk_full": "down"}),
        (
            {"power": "off"},
            cd.Facts(powered_off_now=True, poweroff=PowerOff("unknown")),
            {"power_off_unexpected": "down"},
        ),  # fmt: skip
        ({"power": "off"}, cd.Facts(powered_off_now=True), {"power_off_unexpected": "down"}),
        ({"power": "off"}, cd.Facts(powered_off_now=True, poweroff=PowerOff("user", "dana")), {}),
        ({"power": "off"}, cd.Facts(powered_off_now=True, poweroff=PowerOff("guest")), {}),
        ({"power": "off"}, cd.Facts(), {}),  # first seen off: never flagged
        # exclusions
        ({"power": "on", "template": True, "snapshot_oldest": _ago(30)}, cd.Facts(), {}),
        ({"power": "on", "snapshot_oldest": _ago(30)}, cd.Facts(removed=True), {}),
        ({"power": "on", "snapshot_oldest": _ago(30)}, cd.Facts(host_in_maintenance=True), {}),
        ({"power": "on", "snapshot_oldest": _ago(30)}, cd.Facts(in_window=True), {}),
    ],
)
def test_evaluate_table(attrs: dict[str, Any], facts: cd.Facts, want: dict[str, str]) -> None:
    got = cd.evaluate(attrs, {}, ALL_ON, {}, facts, T0)
    assert {k: v["state"] for k, v in got.items()} == want


def test_power_off_sticky_and_alert_every() -> None:
    first = cd.evaluate({"power": "off"}, {}, ALL_ON, {}, cd.Facts(powered_off_now=True), T0)
    assert first["power_off_unexpected"]["detail"] == "power-off source unknown"
    later = cd.evaluate({"power": "off"}, first, ALL_ON, {}, cd.Facts(), T0 + timedelta(days=9))
    assert later == first  # not "fixed" by time; `since` kept
    assert cd.evaluate({"power": "on"}, first, ALL_ON, {}, cd.Facts(), T0) == {}
    every = {"power_off_unexpected": {"alert_every_power_off": True}}
    got = cd.evaluate(
        {"power": "off"},
        {},
        ALL_ON,
        every,
        cd.Facts(powered_off_now=True, poweroff=PowerOff("user", "dana")),
        T0,
    )
    assert got["power_off_unexpected"]["detail"] == "powered off by dana"
    off = {**ALL_ON, "power_off_unexpected": False}
    assert cd.evaluate({"power": "off"}, {}, off, {}, cd.Facts(powered_off_now=True), T0) == {}


def test_maintenance_keeps_an_earlier_power_off() -> None:
    first = cd.evaluate({"power": "off"}, {}, ALL_ON, {}, cd.Facts(powered_off_now=True), T0)
    a = {"power": "off", "snapshot_oldest": _ago(30)}
    prev = {**first, "snapshot_age": {"state": "down", "since": "x", "detail": "d"}}
    for facts in (cd.Facts(host_in_maintenance=True), cd.Facts(in_window=True)):
        got = cd.evaluate(a, prev, ALL_ON, {}, facts, T0 + timedelta(hours=1))
        assert got == {"power_off_unexpected": first["power_off_unexpected"]}  # snapshot cleared
    # a power-off during maintenance raises nothing
    got = cd.evaluate(
        {"power": "off"}, {}, ALL_ON, {}, cd.Facts(powered_off_now=True, in_window=True), T0
    )
    assert got == {}


def test_since_kept_while_the_state_holds() -> None:
    a = {"power": "on", "snapshot_oldest": _ago(4)}
    first = cd.evaluate(a, {}, ALL_ON, {}, cd.Facts(), T0)
    again = cd.evaluate(a, first, ALL_ON, {}, cd.Facts(), T0 + timedelta(hours=1))
    assert again["snapshot_age"]["since"] == first["snapshot_age"]["since"]
    worse = cd.evaluate(a, first, ALL_ON, {}, cd.Facts(), T0 + timedelta(days=11))
    assert worse["snapshot_age"]["state"] == "down"
    assert worse["snapshot_age"]["since"] != first["snapshot_age"]["since"]


def test_params_validation() -> None:
    assert cd.validate_params("snapshot_age", {"down_days": 30}, {}) == {
        "warning_days": 3,
        "down_days": 30,
    }
    for given, key in (
        ({"nope": 1}, "nope"),
        ({"down_days": 0}, "down_days"),
        ({"down_days": 4000}, "down_days"),
        ({"down_days": True}, "down_days"),
        ({"warning_days": 20}, "down_days"),  # down 14 < warning 20
    ):
        with pytest.raises(cd.ParamError) as exc:
            cd.validate_params("snapshot_age", given, {})
        assert exc.value.key == key, given
    with pytest.raises(cd.ParamError):
        cd.validate_params("tools_not_running", {"only_installed": 1}, {})
    with pytest.raises(cd.ParamError):
        cd.validate_params("heartbeat_lost", {"x": 1}, {})
    assert cd.param_defs("guest_disk_full")[0]["label"]["he"]


def test_sensor_text_ten_names_worst_first() -> None:
    assert cd.sensor_text([]) == "No VMs"
    assert cd.sensor_text([("db1", "warning")]) == "1 VM: db1"
    flagged = [(f"vm{i:02d}", "warning") for i in range(12)] + [("zz", "down")]
    t = cd.sensor_text(flagged)
    assert t.startswith("13 VMs: zz, vm00, vm01")
    assert t.endswith(", +3 more")
    assert t.count(",") == 10  # ten names, then "+3 more"


# ------------------------------------------------------------------ database
async def _cond_sensors(rt: Runtime, bid: int) -> dict[str, dict[str, Any]]:
    async with rt.sessionmaker() as s:
        res = await s.execute(
            text(
                "SELECT s.id, s.config->>'condition' AS c, s.status, s.status_message, s.enabled, "
                "s.origin, s.type, (SELECT jsonb_object_agg(ch.key, ch.last_value) FROM "
                "sensor_channels ch WHERE ch.sensor_id = s.id) AS ch FROM sensors s "
                "WHERE s.config->>'binding_id' = :b AND s.config->>'query' = 'inventory.condition'"
            ),
            {"b": str(bid)},
        )
        return {r.c: dict(r._mapping) for r in res}  # noqa: SLF001


def _states(r: dict[str, Any]) -> dict[str, str]:
    return {k: v["state"] for k, v in (r["conditions"] or {}).items()}


@requires_db
async def test_sensors_states_and_exclusions(
    rt: Runtime, virt: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = await _lab(rt, virt)
    bid = lab["binding"]
    old = _ago(20)
    objs = [
        CLUSTER,
        host("host-1"),
        host("host-2", maintenance=True),
        vm("vm-1", name="web01", attrs={"snapshot_oldest": old}),
        vm("vm-2", name="web02", attrs={"snapshot_oldest": _ago(5)}),
        vm("vm-3", name="tmpl", attrs={"snapshot_oldest": old, "template": True}),
        vm("vm-4", host="host-2", name="in-maint", attrs={"snapshot_oldest": old}),
        vm(
            "vm-5",
            name="noguest",
            attrs={"tools": "not_running", "tools_version_status": "guestToolsCurrent"},
        ),  # fmt: skip
    ]
    await feed(rt, lab["vc"], full(*objs), T0)
    sensors = await _cond_sensors(rt, bid)
    assert set(sensors) == set(cd.CONDITIONS)  # created for a binding made before S1-11
    snap = sensors["snapshot_age"]
    assert snap["type"] == "vsphere" and snap["origin"] == "template:vmware_vcenter"
    assert snap["status"] == "down" and snap["status_message"] == "2 VMs: web01, web02"
    assert snap["ch"] == {"down_count": 1.0, "warning_count": 1.0}
    assert sensors["tools_not_running"]["status"] == "warning"
    assert sensors["heartbeat_lost"]["status"] == "up"
    assert sensors["heartbeat_lost"]["status_message"] == "No VMs"
    got = await rows(rt, bid)
    assert _states(got["vm-1"]) == {"snapshot_age": "down"}
    assert _states(got["vm-3"]) == {} and _states(got["vm-4"]) == {}  # template / host maint
    # the host leaves maintenance: every VM is re-evaluated
    await feed(
        rt,
        lab["vc"],
        InventoryDelta(full=False, changed=[InventoryChange("host-2", {"maintenance": False})]),
        T0 + timedelta(minutes=1),
    )
    assert _states((await rows(rt, bid))["vm-4"]) == {"snapshot_age": "down"}
    # a NetworkMonitor maintenance window covering the host's device excludes its VMs
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "UPDATE infra_objects SET device_id = :d WHERE binding_id = :b AND ref = 'host-2'"
            ),
            {"d": lab["vc"], "b": bid},
        )
        await s.commit()
    monkeypatch.setattr(rt.maintenance, "in_maintenance", lambda d: d == lab["vc"])
    ic.mark_dirty(rt, bid)
    await feed(rt, lab["vc"], InventoryDelta(full=False), T0 + timedelta(minutes=2))
    assert _states((await rows(rt, bid))["vm-4"]) == {}
    # removed: no state
    monkeypatch.undo()
    await feed(
        rt, lab["vc"], InventoryDelta(full=False, removed=["vm-1"]), T0 + timedelta(minutes=3)
    )
    assert _states((await rows(rt, bid))["vm-1"]) == {}
    snap = (await _cond_sensors(rt, bid))["snapshot_age"]
    assert snap["status"] == "warning" and snap["status_message"] == "1 VM: web02"


@requires_db
async def test_power_off_rule_and_events(rt: Runtime, virt: httpx.AsyncClient) -> None:
    lab = await _lab(rt, virt)
    bid = lab["binding"]
    await _set(rt, "infra_object_change_debounce_s", 0)
    await feed(
        rt,
        lab["vc"],
        full(
            CLUSTER,
            host("host-1"),
            vm("vm-1", name="a"),
            vm("vm-2", name="b"),
            vm("vm-3", name="c", power="off"),
        ),  # fmt: skip
        T0,
    )
    assert (await _cond_sensors(rt, bid))["power_off_unexpected"]["status"] == "up"
    changes = [
        InventoryChange("vm-1", {"power": "off"}),
        InventoryChange("vm-2", {"power": "off"}),
    ]
    d = InventoryDelta(
        full=False,
        changed=changes,
        poweroff={"vm-1": PowerOff("unknown"), "vm-2": PowerOff("user", "dana")},
    )
    await feed(rt, lab["vc"], d, T0 + timedelta(minutes=1))
    got = await rows(rt, bid)
    assert _states(got["vm-1"]) == {"power_off_unexpected": "down"}
    assert _states(got["vm-2"]) == {} and _states(got["vm-3"]) == {}
    po = (await _cond_sensors(rt, bid))["power_off_unexpected"]
    assert po["status"] == "down" and po["status_message"] == "1 VM: a"
    # sticky through further batches (hourly every-VM pass included)
    await feed(rt, lab["vc"], InventoryDelta(full=False), T0 + timedelta(hours=2))
    assert _states((await rows(rt, bid))["vm-1"]) == {"power_off_unexpected": "down"}
    await feed(
        rt,
        lab["vc"],
        InventoryDelta(full=False, changed=[InventoryChange("vm-1", {"power": "on"})]),
        T0 + timedelta(hours=3),
    )
    assert _states((await rows(rt, bid))["vm-1"]) == {}
    assert (await _cond_sensors(rt, bid))["power_off_unexpected"]["status"] == "up"
    async with rt.sessionmaker() as s:
        msgs = [
            r[0]
            for r in await s.execute(
                text(
                    "SELECT message FROM events WHERE kind = 'infra_object_change' "
                    "AND device_id = :d ORDER BY id"
                ),
                {"d": lab["vc"]},
            )
        ]
    assert "VM a: Unexpected power-off down (power-off source unknown)" in msgs
    assert "VM a: Unexpected power-off cleared" in msgs


@requires_db
async def test_routes_switch_off_on_and_params(rt: Runtime, virt: httpx.AsyncClient) -> None:
    r = await virt.put("/api/settings", json={"feature_audit_enabled": True})
    assert r.status_code == 200, r.text
    lab = await _lab(rt, virt)
    bid = lab["binding"]
    r = await virt.get(f"/api/infra/vsphere/{bid}/conditions")
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [i["condition"] for i in items] == list(cd.CONDITIONS)
    snap = items[1]
    assert snap["params"] == {"warning_days": 3, "down_days": 14} and snap["enabled"]
    assert snap["sensor_id"] and snap["objects"] == {"down": 0, "warning": 0}
    assert snap["param_defs"][0]["key"] == "warning_days" and snap["name"]["he"]
    await feed(
        rt,
        lab["vc"],
        full(
            CLUSTER, host("host-1"), vm("vm-1", name="web01", attrs={"snapshot_oldest": _ago(20)})
        ),
        T0,
    )
    url = f"/api/infra/vsphere/{bid}/conditions/snapshot_age"
    # 422 locations
    for body, loc in (
        ({"params": {"down_days": 0}}, ["body", "params", "down_days"]),
        ({"params": {"bogus": 1}}, ["body", "params", "bogus"]),
        ({"params": {"warning_days": 30}}, ["body", "params", "down_days"]),
    ):
        r = await virt.put(url, json=body)
        assert r.status_code == 422, r.text
        assert r.json()["error"]["details"][0]["loc"] == loc, r.text
    assert (await virt.put(f"/api/infra/vsphere/{bid}/conditions/nope", json={})).status_code == 404
    # params change: every object re-evaluated at the next batch
    r = await virt.put(url, json={"params": {"down_days": 30}})
    assert r.status_code == 200, r.text
    assert r.json()["params"] == {"warning_days": 3, "down_days": 30}
    await feed(rt, lab["vc"], InventoryDelta(full=False), T0 + timedelta(minutes=1))
    assert _states((await rows(rt, bid))["vm-1"]) == {"snapshot_age": "warning"}
    # off: sensor paused "Condition turned off", object states cleared
    r = await virt.put(url, json={"enabled": False})
    assert r.status_code == 200, r.text
    assert r.json()["enabled"] is False and r.json()["objects"] == {"down": 0, "warning": 0}
    s = (await _cond_sensors(rt, bid))["snapshot_age"]
    assert s["status"] == "paused" and s["status_message"] == ic.OFF_MESSAGE and not s["enabled"]
    assert _states((await rows(rt, bid))["vm-1"]) == {}
    await feed(rt, lab["vc"], InventoryDelta(full=False), T0 + timedelta(minutes=2))
    assert _states((await rows(rt, bid))["vm-1"]) == {}  # off: not evaluated
    assert (await _cond_sensors(rt, bid))["snapshot_age"]["status"] == "paused"
    # on: resumed, evaluated at the next batch
    r = await virt.put(url, json={"enabled": True})
    assert r.status_code == 200, r.text
    assert (await _cond_sensors(rt, bid))["snapshot_age"]["enabled"]
    await feed(rt, lab["vc"], InventoryDelta(full=False), T0 + timedelta(minutes=3))
    assert _states((await rows(rt, bid))["vm-1"]) == {"snapshot_age": "warning"}
    s = (await _cond_sensors(rt, bid))["snapshot_age"]
    assert s["status"] == "warning" and s["status_message"] == "1 VM: web01"
    r = await virt.get(f"/api/infra/vsphere/{bid}/conditions")
    assert r.json()["items"][1]["objects"] == {"down": 0, "warning": 1}
    async with rt.sessionmaker() as sess:
        n = (
            await sess.execute(
                text("SELECT count(*) FROM audit_log WHERE action = 'infra_condition.update'")
            )
        ).scalar_one()
    assert n == 3


@requires_db
async def test_alert_rule_fires_once_for_two_vms(rt: Runtime, virt: httpx.AsyncClient) -> None:
    from tests.test_2b_alerts import Outbox, channel

    box = Outbox()
    rt.alerts.sender = box
    lab = await _lab(rt, virt)
    bid = lab["binding"]
    await feed(
        rt,
        lab["vc"],
        full(CLUSTER, host("host-1"), vm("vm-1", name="a"), vm("vm-2", name="b")),
        T0,
    )
    ch = await channel(virt, "ops")
    r = await virt.post(
        "/api/alert-rules",
        json={
            "name": "VMware",
            "on_statuses": ["down"],
            "delay_s": 0,
            "channel_ids": [ch],
            "grouping_mode": "immediate",
        },
    )
    assert r.status_code == 201, r.text
    d = InventoryDelta(
        full=False,
        changed=[
            InventoryChange("vm-1", {"power": "off"}),
            InventoryChange("vm-2", {"power": "off"}),
        ],
    )
    await feed(rt, lab["vc"], d, T0 + timedelta(minutes=1))
    await rt.drain()
    sid = (await _cond_sensors(rt, bid))["power_off_unexpected"]["id"]
    s = (await _cond_sensors(rt, bid))["power_off_unexpected"]
    assert s["status"] == "down" and s["status_message"] == "2 VMs: a, b"
    problems = [p for _c, p in box.items if p.get("stage") == "problem"]
    assert len(problems) == 1 and problems[0]["sensor"]["id"] == sid, box.items
    await feed(rt, lab["vc"], InventoryDelta(full=False), T0 + timedelta(minutes=5))
    await rt.drain()
    assert len([p for _c, p in box.items if p.get("stage") == "problem"]) == 1
