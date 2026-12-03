"""[existing] Existing problems when an alert rule is created or enabled (release 1.8.0;
docs/alert-existing-problems.md § Tests). A FakeClock drives the real alert engine."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest

from netmon.clock import FakeClock
from netmon.poller.processor import persist
from netmon.runtime import Runtime
from netmon.services import existing_problems as ep
from tests.conftest import make_device, make_sensor, requires_db
from tests.grouping_helpers import (
    DOWN,
    UP,
    WARN,
    Box,
    all_up,
    channel,
    events,
    feed,
    incidents,
    lab,
    members,
    q,
    rule,
    settings,
    tick,
)
from tests.test_alert_grouping import _window

pytestmark = requires_db

T3 = ("Ping", "Port1", "HTTP")


def rid() -> str:
    return str(uuid.uuid4())


async def act(admin: httpx.AsyncClient, rule_id: int, action: str, **kw: Any) -> httpx.Response:
    body = {"request_id": kw.pop("request_id", None) or rid(), "action": action, **kw}
    return await admin.post(f"/api/alert-rules/{rule_id}/existing-problems", json=body)


async def preview(admin: httpx.AsyncClient, rule_id: int, **params: Any) -> dict[str, Any]:
    r = await admin.get(f"/api/alert-rules/{rule_id}/existing-problems", params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def draft(admin: httpx.AsyncClient, **body: Any) -> dict[str, Any]:
    r = await admin.post("/api/alert-rules/existing-problems/preview", json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def fail(rt: Runtime, clock: FakeClock, ids: dict[str, int], names: tuple[str, ...]) -> None:
    for n in names:
        await feed(rt, clock, ids[n], DOWN)


async def rows_of(rt: Runtime, rule_id: int) -> list[dict[str, Any]]:
    return await q(rt, "SELECT * FROM alert_state WHERE rule_id = :r ORDER BY sensor_id", r=rule_id)


async def two_devices(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock
) -> tuple[dict[str, int], dict[str, int]]:
    """sw0: Ping, Port1, HTTP down (Port2, CPU up); sw1: Ping down, Port1 warning."""
    _, a = await lab(admin, name="sw0", host="10.0.0.2")
    _, b = await lab(admin, name="sw1", host="10.0.0.3")
    await all_up(rt, clock, a)
    await all_up(rt, clock, b)
    await fail(rt, clock, a, T3)
    await feed(rt, clock, b["Ping"], DOWN)
    await feed(rt, clock, b["Port1"], WARN)
    await tick(rt, clock, 3600)  # long past any delay
    return a, b


# ------------------------------------------------------------------ preview
async def test_preview_counts_devices_channels_and_estimates(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    off = await channel(admin, "off")
    await admin.patch(f"/api/notification-channels/{off}", json={"enabled": False})
    a, b = await two_devices(rt, admin, clock)
    p = await draft(admin, on_statuses=["down", "up"], channel_ids=[mail, tg, off])
    assert (p["rule_id"], p["sensor_count"], p["device_count"]) == (None, 4, 2)
    assert p["by_status"] == {"down": 4, "warning": 0} and p["already_handled"] == 0
    assert [d["device_name"] for d in p["devices"]["items"]] == ["sw0", "sw1"]
    assert p["devices"]["items"][0]["grouped"] is True  # 3 >= N on sw0
    assert p["devices"]["items"][1]["grouped"] is False
    assert [c["name"] for c in p["summary"]["channels"]] == ["mail", "tg"]  # enabled only
    assert p["summary"]["messages"] == 2 and p["flood_threshold"] == 20
    n = p["notify"]
    assert (n["messages"], n["max_per_channel"], n["incidents"], n["individual_sensors"]) == (
        4,
        2,
        1,
        1,
    )
    assert n["channels"][0] | {} == {
        "channel_id": mail,
        "name": "mail",
        "type": "webhook",
        "messages": 2,
        "incident_messages": 1,
        "individual_messages": 1,
        "silent_joins": 0,
        "already_notified": 0,
    }
    assert n["needs_flood_confirmation"] is False and n["escalation"] is None
    assert (await draft(admin, on_statuses=["down", "warning"], channel_ids=[mail]))[
        "sensor_count"
    ] == 5
    assert (await draft(admin, on_statuses=["warning"], channel_ids=[mail]))["sensor_count"] == 1
    scoped = await draft(admin, on_statuses=["down"], sensor_id=b["Port1"], channel_ids=[mail])
    assert scoped["sensor_count"] == 0
    scoped = await draft(admin, on_statuses=["warning"], sensor_id=b["Port1"], channel_ids=[mail])
    assert scoped["sensor_count"] == 1 and scoped["devices"]["items"][0]["device_name"] == "sw1"
    page2 = await admin.post(
        "/api/alert-rules/existing-problems/preview",
        params={"page": 2, "page_size": 1},
        json={"on_statuses": ["down"], "channel_ids": [mail]},
    )
    assert page2.json()["devices"]["items"][0]["device_name"] == "sw1"
    assert page2.json()["devices"]["total"] == 2
    # a disabled sensor is paused: never an existing problem
    r = await admin.patch(f"/api/sensors/{a['HTTP']}", json={"enabled": False})
    assert r.status_code == 200, r.text
    await rt.drain()
    assert (await draft(admin, on_statuses=["down"], channel_ids=[mail]))["sensor_count"] == 3
    # escalation estimate: one per grouped device, one per individual sensor
    esc = await draft(
        admin,
        on_statuses=["down"],
        channel_ids=[mail],
        escalation_after_s=600,
        escalation_channel_ids=[tg],
    )
    assert esc["notify"]["escalation"]["after_s"] == 600
    assert esc["notify"]["escalation"]["messages"] == 3  # sw0 now 2 < N: individual
    assert box.items == []  # previews never send


@pytest.mark.parametrize(
    "filters",
    [
        {"on_statuses": ["down", "up"]},
        {"on_statuses": ["warning"]},
        {"on_statuses": ["down", "warning", "up"]},
        {"on_statuses": ["down", "warning"], "sensor": ("sw1", "Port1")},
        {"on_statuses": ["down"], "sensor": ("sw0", "Ping")},
        {"on_statuses": ["down", "warning"], "severities": ["critical"], "severity": True},
        {"on_statuses": ["down", "warning"], "severities": ["warning"], "severity": True},
        {"on_statuses": ["down", "warning"], "severities": [], "severity": True},
    ],
)
async def test_preview_equals_engine_matching(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, filters: dict[str, Any]
) -> None:
    """The sensors the preview counts are exactly those the engine creates rows for when every
    sensor changes into its current status again."""
    filters = dict(filters)
    if filters.pop("severity", False):
        await settings(admin, feature_alert_severity_enabled=True)
    mail = await channel(admin, "mail")
    a, b = await two_devices(rt, admin, clock)
    devs = {"sw0": a, "sw1": b}
    sensor = filters.pop("sensor", None)
    body = {**filters, "delay_s": 86400}  # rows only, nothing sent
    if sensor:
        body["sensor_id"] = devs[sensor[0]][sensor[1]]
    p = await draft(admin, channel_ids=[mail], **body)
    created = await rule(admin, [mail], **body)
    listed = (
        await admin.get("/api/sensors", params={"alert_rule_id": created["id"], "page_size": 100})
    ).json()["items"]
    covered = {s["id"] for s in listed}
    assert len(covered) == p["sensor_count"]
    statuses = {s["id"]: s["status"] for s in listed}
    every = {sid: (await admin.get(f"/api/sensors/{sid}")).json()["status"] for d in devs.values()
             for sid in d.values()}  # fmt: skip
    for sid, st in every.items():  # back up and into the same status: the engine matches
        if st in ("down", "warning"):
            await feed(rt, clock, sid, UP)
            await feed(rt, clock, sid, DOWN if st == "down" else WARN)
    engine = {
        r["sensor_id"]
        for r in await rows_of(rt, created["id"])
        if r["status"] in ("down", "warning")
    }
    assert engine == covered, (engine, covered, statuses)
    assert box.items == []


async def test_enabled_again_counts_only_what_failed_while_disabled(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    await settings(admin, alert_grouping_enabled=False)
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    r = await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await feed(rt, clock, ids["Ping"], DOWN)
    await tick(rt, clock, 1)
    assert box.log() == [("mail", "problem", ids["Ping"])]
    box.clear()
    await admin.patch(f"/api/alert-rules/{r['id']}", json={"enabled": False})
    await fail(rt, clock, ids, ("Port1", "HTTP"))
    await feed(rt, clock, ids["Ping"], WARN)  # a change of a notified problem while disabled
    await tick(rt, clock, 600)
    assert box.items == []
    p = await preview(admin, r["id"])
    assert (p["sensor_count"], p["already_handled"]) == (2, 0)  # Ping: rule matches down only
    await feed(rt, clock, ids["Ping"], DOWN)
    p = await preview(admin, r["id"])
    assert (p["sensor_count"], p["already_handled"]) == (2, 1)  # Ping notified before: handled
    resp = await act(admin, r["id"], "summary")
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "rule_disabled"
    await admin.patch(f"/api/alert-rules/{r['id']}", json={"enabled": True})
    resp = await act(admin, r["id"], "notify")
    assert resp.status_code == 200, resp.text
    await tick(rt, clock, 1)
    assert sorted(box.log()) == [
        ("mail", "problem", ids["Port1"]),
        ("mail", "problem", ids["HTTP"]),
    ]
    box.clear()
    await all_up(rt, clock, ids)  # every problem then recovers as usual (Ping too)
    await tick(rt, clock, 1)
    assert sorted(x[2] for x in box.log() if x[1] == "recovery") == sorted(
        [ids["Ping"], ids["Port1"], ids["HTTP"]]
    )


# ------------------------------------------------------------------ (b) summary
async def test_summary_one_message_per_channel_no_state_no_recovery(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, feats: Any
) -> None:
    feats(audit=True)
    await settings(admin, public_base_url="http://netmon.local:8080")
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    a, b = await two_devices(rt, admin, clock)
    r = await rule(admin, [mail, tg], on_statuses=["down", "warning", "up"])
    req = rid()
    resp = await act(admin, r["id"], "summary", request_id=req)
    assert resp.status_code == 200, resp.text
    out = resp.json()
    assert (out["action"], out["state"], out["replayed"], out["actor"]) == (
        "summary",
        "done",
        False,
        "admin",
    )
    assert (out["sensor_count"], out["device_count"]) == (5, 2)
    assert [c["ok"] for c in out["summary"]["channels"]] == [True, True]
    assert sorted(c for c, _ in box.items) == ["mail", "tg"]
    p = box.items[0][1]
    assert p["event"] == "rule.existing_problems" and p["stage"] == "existing_problems_summary"
    assert p["url"] == f"http://netmon.local:8080/?rule={r['id']}#nm-problems"
    e = p["existing_problems"]
    assert (e["sensor_count"], e["device_count"], e["down"], e["warning"]) == (5, 2, 4, 1)
    assert [d["name"] for d in e["devices"]] == ["sw0", "sw1"] and e["devices_truncated"] == 0
    assert e["requested_by"] == "admin" and p["new_status"] == "down"
    assert await rows_of(rt, r["id"]) == []  # no per-sensor state
    [sent] = await events(rt, "notification_sent")
    assert sent["message"] == (
        'Sent EXISTING PROBLEMS SUMMARY (rule "All": 5 sensors on 2 devices) to mail, tg; '
        "requested by admin"
    )
    [aud] = await q(rt, "SELECT * FROM audit_log WHERE action = 'alert_rule.existing_problems'")
    assert aud["actor_name"] == "admin" and aud["entity_id"] == r["id"]
    assert aud["changes"]["action"] == [None, "summary"]
    # clicking twice: the same request id sends nothing again
    again = await act(admin, r["id"], "summary", request_id=req)
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["id"] == out["id"] and len(box.items) == 2
    assert (await preview(admin, r["id"]))["last_action"]["id"] == out["id"]
    box.clear()
    # recovery of a summarised sensor: nothing; a new failure: notified as usual
    await feed(rt, clock, b["Ping"], UP)
    await tick(rt, clock, 60)
    assert box.items == []
    await feed(rt, clock, b["Ping"], DOWN)
    await tick(rt, clock, 30)  # sw1 is grouped (5 sensors): its single failure waits W
    assert box.log() == [("mail", "problem", b["Ping"]), ("tg", "problem", b["Ping"])]


async def test_summary_failed_channel_and_nothing_to_send(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin)
    await all_up(rt, clock, ids)
    r = await rule(admin, [mail, tg])
    resp = await act(admin, r["id"], "summary")  # nothing in a problem
    assert resp.status_code == 200 and resp.json()["sensor_count"] == 0 and resp.json()["id"] == 0
    assert box.items == []
    await admin.patch(f"/api/alert-rules/{r['id']}", json={"enabled": False})
    await fail(rt, clock, ids, T3)
    await admin.patch(f"/api/alert-rules/{r['id']}", json={"enabled": True})
    box.fail = {"tg"}
    out = (await act(admin, r["id"], "summary")).json()
    assert [(c["name"], c["ok"]) for c in out["summary"]["channels"]] == [
        ("mail", True),
        ("tg", False),
    ]
    [failed] = await events(rt, "notification")
    assert failed["message"] == "Notification to tg failed (not delivered): boom"
    [sent] = await events(rt, "notification_sent")
    assert sent["message"].endswith("to mail; requested by admin")


# ------------------------------------------------------------------ (c) notify as new
async def _snapshot(rt: Runtime, rule_id: int, ids: dict[str, int], t0: datetime) -> dict[str, Any]:
    names = {v: k for k, v in ids.items()}

    def rel(v: Any) -> Any:
        return None if v is None else (v - t0).total_seconds()

    rows = [
        (
            names[r["sensor_id"]],
            r["status"],
            rel(r["problem_since"]),
            rel(r["due_at"]),
            rel(r["escalation_due_at"]),
            rel(r["next_reminder_at"]),
            rel(r["primary_sent_at"]),
            tuple(r["notified_channel_ids"]),
            r["reminders_sent"],
            r["incident_id"] is not None,
            r["incident_hold"],
            r["hold_reason"],
        )
        for r in await rows_of(rt, rule_id)
    ]
    incs = []
    for i in await incidents(rt):
        ms = await members(rt, i["id"])
        incs.append(
            (
                i["state"],
                i["kind"],
                tuple(i["notified_channel_ids"]),
                rel(i["opened_at"]),
                tuple(
                    sorted(
                        (names[s], m["role"], tuple(m["incident_channel_ids"]))
                        for s, m in ms.items()
                    )
                ),  # fmt: skip
            )
        )
    return {"rows": rows, "incidents": incs}


def _msgs(box: Box, ids: dict[str, int], t0: datetime) -> list[tuple[Any, ...]]:
    names = {v: k for k, v in ids.items()}
    out = []
    for (c, p), t in zip(box.items, box.times, strict=True):
        if p.get("event") == "device.incident":
            who: Any = tuple(sorted(names[s["id"]] for s in p["incident"]["sensors"]))
        else:
            who = names[p["sensor"]["id"]]
        out.append(((t - t0).total_seconds(), c, p["stage"], who, p["new_status"]))
    return sorted(out)


@pytest.mark.parametrize("grouping_on", [True, False])
async def test_notify_equals_rule_existed_all_along(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, grouping_on: bool
) -> None:
    """(c) leaves the engine where a rule that existed when the sensors failed would be: the
    control run is that rule with the device in maintenance until the action time (the
    engine's own "re-arm now" path)."""
    await settings(admin, alert_grouping_enabled=grouping_on)
    mail, tg, oncall = [await channel(admin, n) for n in ("mail", "tg", "oncall")]
    kw = {
        "on_statuses": ["down", "warning", "up"],
        "channel_ids": [mail, tg],
        "escalation_after_s": 900,
        "escalation_channel_ids": [oncall],
        "repeat_every_s": 1200,
    }

    async def run(control: bool) -> tuple[dict[str, Any], list[tuple[Any, ...]]]:
        dev, ids = await lab(admin)
        await all_up(rt, clock, ids)
        r = None
        if control:
            r = await rule(admin, [mail, tg], **{k: v for k, v in kw.items() if k != "channel_ids"})
            now = clock.now()
            await _window(admin, dev["id"], now - timedelta(seconds=1), now + timedelta(hours=1))
            await rt.maintenance.reload()
        t_fail = clock.now()
        await fail(rt, clock, ids, T3)
        await feed(rt, clock, ids["CPU"], WARN)
        for _ in range(59):  # the engine runs every minute (the escalation falls in the window)
            await tick(rt, clock, 60)
        assert box.items == []
        await tick(rt, clock, 3600 - (clock.now() - t_fail).total_seconds())
        t0 = clock.now()  # the window ended / the action happens
        if not control:
            r = await rule(admin, [mail, tg], **{k: v for k, v in kw.items() if k != "channel_ids"})
            resp = await act(admin, r["id"], "notify")
            assert resp.status_code == 200, resp.text
            assert resp.json()["notify"]["rows_created"] == 4
        assert r is not None
        await rt.drain()
        await tick(rt, clock, 30)
        snap = await _snapshot(rt, r["id"], ids, t0)
        snap["problem_since"] = sorted(
            (x[0], x[2] + (t0 - t_fail).total_seconds()) for x in snap["rows"]
        )
        await tick(rt, clock, 900)  # the escalation (nobody acknowledged)
        await tick(rt, clock, 300)  # a reminder (repeat 1200 after the problem message)
        await fail(rt, clock, ids, ("Port2",))  # a later failure, as usual
        await tick(rt, clock, 30)
        await all_up(rt, clock, ids)  # recovery
        await tick(rt, clock, 60)
        msgs = _msgs(box, ids, t0)
        # clean up for the second run
        await admin.delete(f"/api/alert-rules/{r['id']}")
        await admin.delete(f"/api/devices/{dev['id']}")
        await rt.drain()
        box.clear()
        return snap, msgs

    ctl_snap, ctl_msgs = await run(True)
    act_snap, act_msgs = await run(False)
    assert act_snap == ctl_snap
    assert act_msgs == ctl_msgs
    stages = {m[2] for m in act_msgs}
    if grouping_on:
        assert {"incident_problem", "incident_escalation", "incident_recovery"} <= stages
    else:
        assert {"problem", "escalation", "reminder", "recovery"} <= stages
    # the first messages: at once (no rule delay), after W when grouped
    first = min(m[0] for m in act_msgs)
    assert first == (30.0 if grouping_on else 0.0)


async def test_notify_holds_respected_and_delay_not_reapplied(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    await settings(admin, alert_grouping_enabled=False)
    mail = await channel(admin, "mail")
    _, a = await lab(admin, name="sw0", host="10.0.0.2")
    dev1, b = await lab(admin, name="sw1", host="10.0.0.3")
    for ids in (a, b):
        await all_up(rt, clock, ids)
    await fail(rt, clock, a, T3)
    await fail(rt, clock, b, ("Ping",))
    r = await admin.post(f"/api/sensors/{a['Ping']}/acknowledge", json={"comment": "known"})
    assert r.status_code == 200, r.text
    now = clock.now()
    await _window(admin, dev1["id"], now - timedelta(seconds=1), now + timedelta(minutes=10))
    await rt.maintenance.reload()
    flap = rt.flapping
    assert flap is not None
    flap.suppressed_sensors.add(a["HTTP"])
    try:
        await tick(rt, clock, 60)
        created = await rule(admin, [mail], delay_s=600)
        p = await preview(admin, created["id"])
        assert (p["sensor_count"], p["acknowledged"], p["in_maintenance"], p["flapping"]) == (
            4,
            1,
            1,
            1,
        )
        assert p["notify"]["messages"] == 1  # only Port1 of sw0 now
        resp = await act(admin, created["id"], "notify")
        assert resp.status_code == 200, resp.text
        await rt.drain()
        assert box.log() == [("mail", "problem", a["Port1"])]  # at once: delay not re-applied
        rows = {x["sensor_id"]: x for x in await rows_of(rt, created["id"])}
        assert rows[a["Ping"]]["primary_sent_at"] is None  # acknowledged: waits
        assert rows[b["Ping"]]["maintenance_suppressed"]
        assert rows[b["Ping"]]["hold_reason"] == "maintenance"
        assert rows[a["HTTP"]]["flap_suppressed"] and rows[a["HTTP"]]["hold_reason"] == "flapping"
        box.clear()
    finally:
        flap.suppressed_sensors.discard(a["HTTP"])
    await rt.alerts.left_flapping([a["HTTP"]])
    await rt.drain()
    [(c, x)] = box.items
    assert x["sensor"]["id"] == a["HTTP"] and x["after_flapping"] is True
    box.clear()
    await tick(rt, clock, 600)  # maintenance ends
    await tick(rt, clock, 1)
    [(c, x)] = box.items
    assert x["sensor"]["id"] == b["Ping"] and x["after_maintenance"] is True
    box.clear()
    await admin.delete(f"/api/sensors/{a['Ping']}/acknowledge")
    await rt.drain()
    await tick(rt, clock, 1)
    assert box.log() == [("mail", "problem", a["Ping"])]


async def test_notify_dependency_hold_counts_from_the_failure(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    from tests.test_2b_alerts import RecordingScheduler

    await settings(admin, alert_grouping_enabled=False)
    mail = await channel(admin, "mail")
    gw = await make_device(admin, name="gw", host="10.2.0.1")
    gp = await make_sensor(admin, gw["id"], "ping", name="Ping", interval_s=30)
    _, ids = await lab(admin, dependency={"mode": "device", "device_id": gw["id"]})
    rt.scheduler = RecordingScheduler()  # type: ignore[assignment]
    try:
        await feed(rt, clock, gp["id"], UP)
        await all_up(rt, clock, ids)
        clock.advance(5)
        t_fail = clock.now()
        await feed(rt, clock, ids["Ping"], DOWN)
        clock.advance(2)
        r = await rule(admin, [mail])
        assert (await act(admin, r["id"], "notify")).status_code == 200
        [row] = await rows_of(rt, r["id"])
        assert row["hold_reason"] == "dependency" and row["due_at"] > clock.now()
        assert row["problem_since"] == t_fail
        await rt.drain()
        assert box.items == []
        await tick(rt, clock, (row["due_at"] - clock.now()).total_seconds())
        assert box.log() == [("mail", "problem", ids["Ping"])]
        held = [e for e in await events(rt, "notification_held") if e["hold_reason"]]
        assert held and held[-1]["hold_reason"] == "dependency"
    finally:
        rt.scheduler = None


@pytest.mark.parametrize("case", ["wait", "immediate", "join", "off"])
async def test_notify_estimate_equals_what_is_sent(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, case: str
) -> None:
    await settings(admin, alert_grouping_enabled=case != "off")
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, a = await lab(admin, name="sw0", host="10.0.0.2")
    _, b = await lab(admin, name="sw1", host="10.0.0.3")
    for ids in (a, b):
        await all_up(rt, clock, ids)
    if case == "join":  # sw0 has a notified incident (another rule) that covers mail
        await rule(admin, [mail], name="Ping and more", on_statuses=["down"])
        await fail(rt, clock, a, T3)
        await tick(rt, clock, 30)
        box.clear()
        await fail(rt, clock, a, ("Port2",))  # (joins silently)
    else:
        await fail(rt, clock, a, T3)
    await fail(rt, clock, b, ("Ping", "Port1"))
    await tick(rt, clock, 120)
    if case == "join":
        box.clear()  # (the first rule's own messages about sw1)
    assert box.items == []
    mode = "immediate" if case == "immediate" else None
    r = await rule(admin, [mail, tg], name="New", on_statuses=["down"], grouping_mode=mode)
    p = await preview(admin, r["id"])
    resp = await act(admin, r["id"], "notify", expected_messages=p["notify"]["messages"])
    assert resp.status_code == 200, resp.text
    await rt.drain()
    await tick(rt, clock, 30)
    sent = {c["name"]: 0 for c in p["notify"]["channels"]}
    for c, _ in box.items:
        sent[c] += 1
    assert sent == {c["name"]: c["messages"] for c in p["notify"]["channels"]}, box.log()
    assert resp.json()["notify"]["messages"] == p["notify"]["messages"]
    if case == "join":
        assert p["notify"]["channels"][0]["silent_joins"] == 4
        assert p["notify"]["channels"][0]["already_notified"] == 2  # sw1, told by the first rule
        assert p["notify"]["channels"][1]["individual_messages"] == 4 + 2
    if case == "wait":
        assert [x[1] for x in box.log()].count("incident_problem") == 2  # sw0 on mail and tg


@pytest.mark.parametrize("grouping", [False, True])
async def test_already_notified_after_a_restart(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, grouping: bool
) -> None:
    """[rel-1.8.0 D] `already_notified` (a channel another rule already told about the sensor's
    current problem gets nothing) holds after a backend restart: the engine's "same event, same
    channel -> once" must come from persisted state (alert_state of the other rule), not from
    the sending process's memory, or the preview promises fewer messages than are sent."""
    await settings(admin, alert_grouping_enabled=grouping)
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin, names=("Ping", "Port1"))  # 2 sensors: never grouped (N = 3)
    await all_up(rt, clock, ids)
    await rule(admin, [mail], name="First", on_statuses=["down"])
    await fail(rt, clock, ids, ("Ping", "Port1"))
    await tick(rt, clock, 60)
    assert sorted(x[1] for x in box.log()) == ["problem", "problem"]
    box.clear()
    rt.alerts._sent.clear()  # noqa: SLF001 - a backend restart (new process, same database)
    r = await rule(admin, [mail, tg], name="New", on_statuses=["down"])
    p = await preview(admin, r["id"])
    by = {c["name"]: c for c in p["notify"]["channels"]}
    assert by["mail"]["already_notified"] == 2 and by["mail"]["messages"] == 0
    assert by["tg"]["already_notified"] == 0 and by["tg"]["messages"] == 2
    resp = await act(admin, r["id"], "notify", expected_messages=p["notify"]["messages"])
    assert resp.status_code == 200, resp.text
    await rt.drain()
    await tick(rt, clock, 30)
    sent = {c: 0 for c in by}
    for c, _ in box.items:
        sent[c] += 1
    assert sent == {c: x["messages"] for c, x in by.items()}, box.log()


async def test_two_rules_one_channel_once_across_a_restart(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    """The engine rule behind `already_notified` (data-model: a global and a sensor rule on the
    same channel for the same event -> sent once), also when the second rule's delay ends after a
    restart."""
    await settings(admin, alert_grouping_enabled=False)
    mail = await channel(admin, "mail")
    _, ids = await lab(admin, names=("Ping",))
    await all_up(rt, clock, ids)
    await rule(admin, [mail], name="Fast", on_statuses=["down"])
    await rule(admin, [mail], name="Slow", on_statuses=["down"], sensor_id=ids["Ping"], delay_s=120)
    await fail(rt, clock, ids, ("Ping",))
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "problem", ids["Ping"])]
    rt.alerts._sent.clear()  # noqa: SLF001 - restart before the slow rule is due
    await tick(rt, clock, 120)
    assert box.log() == [("mail", "problem", ids["Ping"])]


async def test_idempotent_and_second_action_sends_nothing(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    await settings(admin, alert_grouping_enabled=False)
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await all_up(rt, clock, ids)
    await fail(rt, clock, ids, T3)
    r = await rule(admin, [mail])
    req = rid()
    first, again = await asyncio.gather(
        act(admin, r["id"], "notify", request_id=req),
        act(admin, r["id"], "notify", request_id=req),
    )
    assert first.status_code == again.status_code == 200
    assert sorted([first.json()["replayed"], again.json()["replayed"]]) == [False, True]
    await rt.drain()
    assert len(box.items) == 3
    other = await act(admin, r["id"], "notify")  # another click, another id: all handled now
    assert other.status_code == 200 and other.json()["sensor_count"] == 0
    p = await preview(admin, r["id"])
    assert (p["sensor_count"], p["already_handled"]) == (0, 3)
    await rt.drain()
    assert len(box.items) == 3
    assert len(await events(rt, "system")) >= 1
    r2 = await rule(admin, [mail], name="Second")
    conflict = await act(admin, r2["id"], "notify", request_id=req)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "request_id_conflict"


async def test_status_change_during_the_action(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, monkeypatch: Any
) -> None:
    """A change arriving while the action holds the engine lock is applied afterwards to the new
    row: recovered -> never sent; down -> warning -> one message with the new status."""
    await settings(admin, alert_grouping_enabled=False)
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await all_up(rt, clock, ids)
    await fail(rt, clock, ids, T3)
    r = await rule(admin, [mail], on_statuses=["down", "warning", "up"])
    real = ep._current  # noqa: SLF001

    async def during(*args: Any, **kw: Any) -> Any:
        await persist(rt, ids["Ping"], UP, 1.0, clock.now())
        await persist(rt, ids["HTTP"], WARN, 1.0, clock.now())
        return await real(*args, **kw)

    monkeypatch.setattr(ep, "_current", during)
    resp = await act(admin, r["id"], "notify")
    assert resp.status_code == 200, resp.text
    assert resp.json()["notify"]["rows_created"] == 3
    await rt.drain()
    await tick(rt, clock, 1)
    log = sorted((x[2], p["new_status"]) for x, (_, p) in zip(box.log(), box.items, strict=True))
    assert log == sorted([(ids["Port1"], "down"), (ids["HTTP"], "warning")])
    assert {x["sensor_id"] for x in await rows_of(rt, r["id"])} == {ids["Port1"], ids["HTTP"]}


async def test_flood_confirmation_and_preview_changed(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    await settings(admin, alert_grouping_enabled=False)
    mail = await channel(admin, "mail")
    names = tuple(f"S{i:02d}" for i in range(22))
    _, ids = await lab(admin, names=names)
    await all_up(rt, clock, ids)
    await fail(rt, clock, ids, names[:21])
    r = await rule(admin, [mail])
    p = await preview(admin, r["id"])
    assert p["notify"]["max_per_channel"] == 21 and p["notify"]["needs_flood_confirmation"]
    resp = await act(admin, r["id"], "notify")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "flood_confirmation_required"
    assert resp.json()["error"]["details"] == [{"messages": 21, "max_per_channel": 21}]
    await feed(rt, clock, ids[names[21]], DOWN)  # one more failed since the preview ...
    await admin.patch(f"/api/alert-rules/{r['id']}", json={"enabled": False})
    await admin.patch(f"/api/alert-rules/{r['id']}", json={"enabled": True})
    await feed(rt, clock, ids[names[21]], UP)
    await feed(rt, clock, ids[names[21]], DOWN)  # (a status change the rule notifies itself)
    await rt.drain()
    box.clear()
    resp = await act(admin, r["id"], "notify", confirm_flood=True, expected_messages=20)
    assert resp.status_code == 409 and resp.json()["error"]["code"] == "preview_changed"
    resp = await act(admin, r["id"], "notify", confirm_flood=True, expected_messages=21)
    assert resp.status_code == 200, resp.text
    await rt.drain()
    assert len(box.items) == 21
    # the summary is never a flood: one per channel
    assert p["summary"]["messages"] == 1


async def test_viewer_forbidden(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    r = await rule(admin, [mail])
    for resp in (
        await viewer.get(f"/api/alert-rules/{r['id']}/existing-problems"),
        await viewer.post(
            "/api/alert-rules/existing-problems/preview",
            json={"on_statuses": ["down"], "channel_ids": [mail]},
        ),
        await viewer.post(
            f"/api/alert-rules/{r['id']}/existing-problems",
            json={"request_id": rid(), "action": "summary"},
        ),
    ):
        assert resp.status_code == 403, resp.text
    bad = await admin.post(
        f"/api/alert-rules/{r['id']}/existing-problems",
        json={"request_id": "not-a-uuid", "action": "summary"},
    )
    assert bad.status_code == 422
    missing = await act(admin, 999999, "summary")
    assert missing.status_code == 404


# ------------------------------------------------------------------ templates
def _payload(lang_devices: int = 2) -> dict[str, Any]:
    spec = ep.Spec(id=4, name="All", on_statuses=["down", "warning"])
    from types import SimpleNamespace

    ex = []
    for i in range(lang_devices):
        for j in range(2 if i == 0 else 1):
            ex.append(
                SimpleNamespace(
                    id=10 * i + j,
                    status="down" if j == 0 else "warning",
                    device_id=i + 1,
                    dname=f"dev{i}",
                    dhost=f"10.0.0.{i}",
                    gid=1,
                    gname="Default",
                    ack_at=None,
                    last_status_change_at=None,
                )
            )
    hl = ep.Holds({0}, set(), set())
    from datetime import UTC

    return ep.summary_payload(
        spec, ex, hl, {"public_base_url": "http://n"}, "admin", datetime(2026, 11, 26, tzinfo=UTC)
    )


def test_templates_en_he_every_channel() -> None:
    from netmon.alerts import teams, templates

    p = _payload()
    assert templates.subject(p, "en") == (
        '[NetworkMonitor] ALREADY IN A PROBLEM: 3 sensors on 2 devices (rule "All")'
    )
    assert (
        templates.subject(p, "he") == '[NetworkMonitor] כבר בתקלה: 3 חיישנים ב-2 התקנים (כלל "All")'
    )
    text = templates.text_body(p, "en")
    assert text.splitlines()[0] == "3 sensors on 2 devices are already in a problem state"
    assert "No individual messages or recovery messages are sent for them" in text
    assert "By status: 2 DOWN, 1 WARNING" in text and "Of these: 1 acknowledged" in text
    assert "- dev0 (10.0.0.0) — 2 sensors: 1 DOWN, 1 WARNING" in text
    assert "Open the list in NetworkMonitor: http://n/?rule=4#nm-problems" in text
    he = templates.text_body(p, "he")
    assert "3 חיישנים ב-2 התקנים כבר נמצאים בתקלה" in he and "לפי סטטוס: 2 תקלה, 1 אזהרה" in he
    html_ = templates.html_body(p, "he")
    assert 'dir="rtl"' in html_ and "ההתקנים עם הכי הרבה תקלות" in html_
    tg = templates.telegram_text(p, "en", "HTML")
    assert tg.startswith("<b>[NetworkMonitor] ALREADY IN A PROBLEM")
    assert "• dev1 (10.0.0.1) — 1 sensor: 1 DOWN" in tg
    assert templates.telegram_text(p, "he", None).startswith("[NetworkMonitor] כבר בתקלה")
    card = teams.build_card(p, "he")["attachments"][0]["content"]
    assert card["rtl"] is True and card["version"] == "1.5"
    assert card["body"][0]["text"].startswith("כבר בתקלה")
    en = teams.build_card(p, "en")["attachments"][0]["content"]
    assert en["body"][0]["color"] == "Attention"
    assert en["actions"][0]["url"] == "http://n/?rule=4#nm-problems"
    one = _payload(1)
    assert templates.subject(one, "he").endswith('2 חיישנים ב-התקן אחד (כלל "All")')
    many = _payload(25)
    assert many["existing_problems"]["devices_truncated"] == 5
    assert "+5 more devices" in templates.text_body(many, "en")
    assert "ועוד 5 התקנים" in templates.telegram_text(many, "he", "HTML")
