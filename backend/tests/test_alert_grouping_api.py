"""[grouping] Per-device alert grouping, the API (release 1.8.0; alert-grouping.md § Backend
test list items 47, 48, 76): chat acknowledge with incident tokens, errors and permissions,
settings / override / rule validation, the incident endpoints, the new fields and filters,
audit rows and WebSocket messages."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from netmon.chatack import service, tokens
from netmon.chatack.telegram_poller import TelegramPollers, _Bot
from netmon.clock import FakeClock
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.grouping_helpers import (
    DOWN,
    UP,
    Box,
    all_up,
    channel,
    feed,
    incidents,
    lab,
    q,
    rule,
    settings,
    tick,
)
from tests.test_3_chatack import BOT_TOKEN, FakeBotApi, _msg, _press

pytestmark = requires_db

T3 = ("Ping", "Port1", "HTTP")


async def _grouped(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, **kw: Any
) -> tuple[dict[str, Any], dict[str, int], dict[str, Any]]:
    mail = await channel(admin, "mail")
    dev, ids = await lab(admin, **kw)
    await rule(admin, [mail])
    await all_up(rt, clock, ids)
    for n in T3:
        await feed(rt, clock, ids[n], DOWN)
    await tick(rt, clock, 30)
    [inc] = await incidents(rt)
    return dev, ids, inc


# ------------------------------------------------------------------ 47 chat acknowledge
@pytest.fixture
async def tbot(
    rt: Runtime, admin: httpx.AsyncClient, feats: Any
) -> AsyncIterator[tuple[TelegramPollers, _Bot, FakeBotApi]]:
    feats(chat_ack=True, audit=True)
    api = FakeBotApi()
    p = TelegramPollers(rt)
    p.transport = httpx.MockTransport(api.handler)
    b = _Bot(BOT_TOKEN, [1])
    b.username = "NetMonOpsBot"
    yield p, b, api
    await p.stop()


async def test_47_incident_token_and_chat_ack(
    rt: Runtime,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    tbot: Any,
) -> None:
    p, b, api = tbot
    await settings(admin, public_base_url="https://nm.example")
    _, ids, inc = await _grouped(rt, admin, clock)
    [(_, payload)] = box.items
    token = payload["ack_url"].split("#", 1)[1]
    assert payload["ack_url"].startswith("https://nm.example/ack#a1.")
    sid, eid, _ = tokens.decode(service.key_of(rt), token)
    assert (sid, eid) == (0, inc["id"])  # sensor_id 0, event_id = the incident
    assert len(token) == tokens.TOKEN_LEN
    # the ack page: resolve (viewer read-only, admin can acknowledge)
    r = await viewer.post("/api/chat-ack/resolve", json={"token": token})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "device_incident" and body["sensor"] is None
    assert body["device_incident"]["id"] == inc["id"] and body["device_incident"]["members"]
    assert body["active"] is True and body["can_acknowledge"] is False
    assert body["event_id"] == inc["id"] and body["device_name"] == "core-sw"
    r = await admin.post("/api/chat-ack/resolve", json={"token": token})
    assert r.json()["can_acknowledge"] is True
    # a sensor token still resolves as before, with kind "sensor"
    stok = service.make_token(rt, ids["Ping"], 1)
    r = await admin.post("/api/chat-ack/resolve", json={"token": stok})
    assert r.status_code == 200 and r.json()["kind"] == "sensor"
    # Telegram: a linked viewer is refused, a linked admin acknowledges the incident
    code = (await viewer.post("/api/chat-links/codes", json={})).json()["code"]
    await p.handle_message(b, _msg(f"/link {code}", uid=777, username="viewer"))
    await p.handle_press(b, _press(token, uid=777))
    assert api.of("answerCallbackQuery")[-1]["text"] == "Only administrators can acknowledge"
    code = (await admin.post("/api/chat-links/codes", json={})).json()["code"]
    await p.handle_message(b, _msg(f"/link {code}"))
    await p.handle_press(b, _press(token))
    assert api.of("answerCallbackQuery")[-1]["text"] == "Acknowledged"
    btn = api.of("editMessageReplyMarkup")[-1]["reply_markup"]["inline_keyboard"][0][0]
    assert btn["text"].startswith("✓ admin ")
    await rt.drain()
    detail = (await admin.get(f"/api/device-incidents/{inc['id']}")).json()
    assert detail["acknowledgement"]["comment"] == "Acknowledged from Telegram"
    assert all(m["acked_via_incident"] for m in detail["members"] if m["role"] == "grouped")
    press = await q(rt, "SELECT * FROM audit_log WHERE action = 'chatack.press' ORDER BY id")
    assert press[-1]["entity_type"] == "device_incident"
    acks = await q(rt, "SELECT * FROM audit_log WHERE action = 'device_incident.acknowledge'")
    assert acks[-1]["changes"]["via"] == [None, "telegram"]
    await p.handle_press(b, _press(token))  # already acknowledged
    assert api.of("answerCallbackQuery")[-1]["text"] == "Already acknowledged by admin"
    r = await admin.post("/api/chat-ack/acknowledge", json={"token": token})
    assert r.status_code == 200  # already acknowledged -> 200 unchanged
    # stale after the close
    for n in T3:
        await feed(rt, clock, ids[n], UP)
    await p.handle_press(b, _press(token))
    assert api.of("answerCallbackQuery")[-1]["text"] in (
        "This problem is no longer active",
        "Already acknowledged by admin",
    )
    r = await admin.post("/api/chat-ack/resolve", json={"token": token})
    assert r.json()["active"] is False and r.json()["can_acknowledge"] is False
    gone = service.make_token(rt, 0, 99999)
    r = await admin.post("/api/chat-ack/resolve", json={"token": gone})
    assert r.status_code == 400 and r.json()["error"]["code"] == "ack_invalid"


async def test_47_chat_link_acknowledge_and_stale(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, feats: Any
) -> None:
    feats(chat_ack=True, audit=True)
    _, ids, inc = await _grouped(rt, admin, clock)
    token = service.make_token(rt, 0, inc["id"])
    r = await admin.post("/api/chat-ack/acknowledge", json={"token": token, "comment": "x"})
    assert r.status_code == 200, r.text
    assert r.json()["acknowledgement"]["comment"] == "x"
    acks = await q(rt, "SELECT * FROM audit_log WHERE action = 'device_incident.acknowledge'")
    assert acks[-1]["changes"]["via"] == [None, "link"]
    await rt.drain()
    for n in T3:
        await feed(rt, clock, ids[n], UP)
    r = await admin.post("/api/chat-ack/acknowledge", json={"token": token})
    assert r.status_code == 409 and r.json()["error"]["code"] == "ack_stale"


# ------------------------------------------------------------------ 48 errors, permissions
async def test_48_errors_and_viewer(
    rt: Runtime,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
) -> None:
    dev, ids, inc = await _grouped(rt, admin, clock)
    url = f"/api/device-incidents/{inc['id']}/acknowledge"
    assert (await viewer.post(url, json={})).status_code == 403
    assert (await viewer.delete(url)).status_code == 403
    assert (await viewer.get(f"/api/device-incidents/{inc['id']}")).status_code == 200
    assert (await viewer.get("/api/device-incidents")).status_code == 200
    r = await viewer.patch(
        f"/api/devices/{dev['id']}", json={"alert_grouping": {"grouping": "off"}}
    )
    assert r.status_code == 403
    assert (
        await viewer.put("/api/settings", json={"alert_grouping_enabled": False})
    ).status_code == 403
    r = await admin.delete(url)  # idempotent: not acknowledged -> unchanged
    assert r.status_code == 200 and r.json()["acknowledgement"] is None
    assert (await admin.get("/api/device-incidents/99999")).status_code == 404
    # no member down / warning
    async with rt.sessionmaker() as session:
        from sqlalchemy import text

        await session.execute(text("UPDATE sensors SET status = 'unreachable'"))
        await session.commit()
    r = await admin.post(url, json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_acknowledgeable"
    async with rt.sessionmaker() as session:
        await session.execute(
            text("UPDATE device_incidents SET state = 'recovered', close_reason = 'recovered'")
        )
        await session.commit()
    r = await admin.post(url, json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "incident_closed"
    r = await admin.delete(url)
    assert r.status_code == 409 and r.json()["error"]["code"] == "incident_closed"


# ------------------------------------------------------------------ 76 validation and fields
async def test_76_settings_validation(rt: Runtime, admin: httpx.AsyncClient) -> None:
    await settings(
        admin,
        alert_grouping_window_s=0,
        alert_grouping_join_max_age_h=0,
        alert_grouping_min_sensors=2,
        alert_grouping_mode="immediate",
        alert_hold_events_enabled=False,
    )
    s = (await admin.get("/api/settings")).json()
    assert (s["alert_grouping_window_s"], s["alert_grouping_join_max_age_h"]) == (0, 0)
    for key, bad in (
        ("alert_grouping_min_sensors", 1),
        ("alert_grouping_min_sensors", 51),
        ("alert_grouping_window_s", 301),
        ("alert_grouping_join_max_age_h", 721),
        ("alert_grouping_mode", "later"),
        ("alert_grouping_enabled", "maybe"),
    ):
        r = await admin.put("/api/settings", json={key: bad})
        assert r.status_code == 422, (key, bad)
        assert r.json()["error"]["details"][0]["loc"] == ["body", key]
    audit = await q(rt, "SELECT changes FROM audit_log WHERE action = 'settings.update'")
    assert audit == [] or any("alert_grouping_window_s" in a["changes"] for a in audit)


async def test_76_override_and_rule_validation(rt: Runtime, admin: httpx.AsyncClient) -> None:
    d, _ = await lab(admin, names=("Ping",))
    for key, bad in (
        ("grouping", None),
        ("grouping", "maybe"),
        ("min_sensors", 1),
        ("window_s", 301),
        ("join_max_age_h", 721),
        ("other", 1),
    ):
        r = await admin.patch(f"/api/devices/{d['id']}", json={"alert_grouping": {key: bad}})
        assert r.status_code == 422, (key, bad)
        assert r.json()["error"]["details"][0]["loc"][:3] == ["body", "alert_grouping", key]
    r = await admin.patch(
        f"/api/devices/{d['id']}",
        json={"alert_grouping": {"grouping": "off", "window_s": 0, "join_max_age_h": 0}},
    )
    assert r.status_code == 200 and r.json()["alert_grouping"] == {
        "grouping": "off", "min_sensors": None, "window_s": 0, "join_max_age_h": 0
    }  # fmt: skip
    r = await admin.patch(f"/api/devices/{d['id']}", json={"alert_grouping": {"window_s": None}})
    assert r.json()["alert_grouping"]["window_s"] is None  # null = inherit; others kept
    assert r.json()["alert_grouping"]["grouping"] == "off"
    mail = await channel(admin, "mail")
    rr = await rule(admin, [mail])
    assert rr["grouping_mode"] is None
    r = await admin.patch(f"/api/alert-rules/{rr['id']}", json={"grouping_mode": "immediate"})
    assert r.status_code == 200 and r.json()["grouping_mode"] == "immediate"
    r = await admin.patch(f"/api/alert-rules/{rr['id']}", json={"grouping_mode": "soon"})
    assert r.status_code == 422
    r = await admin.patch(f"/api/alert-rules/{rr['id']}", json={"grouping_mode": None})
    assert r.json()["grouping_mode"] is None


async def test_76_audit_rows(rt: Runtime, admin: httpx.AsyncClient, feats: Any) -> None:
    feats(audit=True)
    d, _ = await lab(admin, names=("Ping",))
    await admin.patch(f"/api/devices/{d['id']}", json={"alert_grouping": {"min_sensors": 4}})
    rows = await q(rt, "SELECT changes FROM audit_log WHERE action = 'device.update'")
    assert rows[-1]["changes"]["alert_grouping_min_sensors"] == [None, 4]
    mail = await channel(admin, "mail")
    await rule(admin, [mail], grouping_mode="wait")
    rows = await q(rt, "SELECT changes FROM audit_log WHERE action = 'alert_rule.create'")
    assert rows[-1]["changes"]["grouping_mode"] == [None, "wait"]
    await admin.put("/api/settings", json={"alert_grouping_window_s": 10})
    rows = await q(rt, "SELECT changes FROM audit_log WHERE action = 'settings.update'")
    assert rows[-1]["changes"]["alert_grouping_window_s"] == [30, 10]


async def test_76_incident_endpoints_fields_filters_ws(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    root = (await admin.get("/api/groups", params={"parent_id": "root"})).json()["items"][0]
    sub = (await admin.post("/api/groups", json={"name": "Sub", "parent_id": root["id"]})).json()
    q_: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q_)
    try:
        dev, ids, inc = await _grouped(rt, admin, clock, group_id=sub["id"])
    finally:
        rt.hub.listeners.remove(q_)
    msgs = []
    while not q_.empty():
        msgs.append(q_.get_nowait())
    upd = [m["data"] for m in msgs if m["type"] == "device_incident.updated"]
    assert upd and {u["state"] for u in upd} >= {"open", "growing", "notified"}
    assert "members" not in upd[-1]
    # list: filters and order
    r = await admin.get("/api/device-incidents")
    body = r.json()
    assert body["total"] == 1 and body["page"] == 1
    item = body["items"][0]
    assert set(item) == {
        "id", "device_id", "device_name", "group_id", "group_name", "state", "active",
        "accepting", "joins_until", "kind", "close_reason", "min_sensors", "window_s",
        "join_max_age_h", "opened_at", "decide_at", "notified_at", "update_sent_at",
        "partial_sent_at", "closed_at", "problem_since", "member_count", "failing_count",
        "recovered_count", "acknowledgement", "severity", "notified_channel_ids",
    }  # fmt: skip
    assert item["state"] == "notified" and item["active"] and item["member_count"] == 3
    assert item["join_max_age_h"] == 24 and item["joins_until"] is not None
    assert item["group_name"] == "Sub" and item["failing_count"] == 3
    for params, n in (
        ({"state": "active"}, 1),
        ({"state": "closed"}, 0),
        ({"device_id": dev["id"]}, 1),
        ({"device_id": 99999}, 0),
        ({"group_id": root["id"]}, 1),  # the group and its subgroups
    ):
        assert (await admin.get("/api/device-incidents", params=params)).json()["total"] == n
    assert (await admin.get("/api/device-incidents", params={"state": "x"})).status_code == 422
    detail = (await admin.get(f"/api/device-incidents/{inc['id']}")).json()
    assert [m["role"] for m in detail["members"]] == ["grouped"] * 3
    assert {e["kind"] for e in detail["messages"]} >= {"notification_sent", "alert_grouped"}
    # device / sensor / tree fields
    d = (await admin.get(f"/api/devices/{dev['id']}")).json()
    assert d["active_device_incident"] == {
        "id": inc["id"], "state": "notified", "kind": "probably_down", "member_count": 3,
        "failing_count": 3,
    }  # fmt: skip
    s = (await admin.get(f"/api/sensors/{ids['Ping']}")).json()
    assert s["device_incident_id"] == inc["id"] and s["pending_notification"] is None
    assert s["pending_notifications"] == []
    items = (await admin.get("/api/sensors", params={"device_id": dev["id"]})).json()["items"]
    assert "pending_notifications" not in items[0]
    assert {x["device_incident_id"] for x in items} == {inc["id"], None}
    tree = (await admin.get("/api/tree")).json()
    node = tree["groups"][0]["children"][0]["devices"][0]
    assert node["incident"]["id"] == inc["id"]
    assert "pending_notification" in node["sensors"][0]
    dash = (await admin.get("/api/dashboard")).json()
    assert dash  # (the dashboard sensors carry the fields; shape checked by test_inventory)
    # events filters
    # (the held rows follow their status changes, still in the 1.7.0 debounce hold here)
    r = await admin.get("/api/events", params={"incident_id": inc["id"], "noise": "include"})
    kinds = {e["kind"] for e in r.json()["items"]}
    assert kinds >= {"alert_grouped", "notification_sent", "notification_held"}
    r = await admin.get(
        "/api/events", params={"hold_reason": "grouping_window", "noise": "include"}
    )
    assert r.json()["total"] == 3
    assert all(e["hold_until"] is not None for e in r.json()["items"])
    assert (await admin.get("/api/events", params={"hold_reason": "x"})).status_code == 422
    r = await admin.get("/api/events", params={"kind": "alert_grouped"})
    ev = r.json()["items"][0]
    assert ev["incident_id"] == inc["id"] and ev["cause_event_id"] is not None
    assert ev["hold_reason"] is None and ev["old_status"] is None
