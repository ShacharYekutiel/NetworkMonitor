"""[notif-log] Notification send log (release 1.8.0, api.md / data-model "[notif-log]"): every
outcome and skip reason at its real decision point, redaction, the API (filters, permissions,
snapshots, summary, channel last send / error), the test button, retention, the WebSocket and
batching on a mass outage. A FakeClock drives the real alert engine."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import socket
import ssl
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import aiosmtplib
import httpx
import pytest
from sqlalchemy import event, text

from netmon.alerts.email import SmtpError
from netmon.alerts.telegram import TelegramError
from netmon.alerts.webhook import WebhookError
from netmon.clock import FakeClock
from netmon.poller.processor import persist
from netmon.runtime import Runtime
from netmon.services import notification_log as nl
from netmon.util.egress import EgressBlocked
from tests.conftest import make_device, make_sensor, requires_db
from tests.grouping_helpers import (
    DOWN,
    UP,
    WARN,
    Box,
    channel,
    feed,
    lab,
    q,
    rule,
    settings,
    tick,
)

# ------------------------------------------------------------------ pure units


def test_redact_urls_tokens_and_channel_secrets() -> None:
    url = "https://hooks.example.com/services/T000/B000/XXXXSECRETXXXX?token=abc123def"
    msg = f"Client error '404 Not Found' for url '{url}'"
    out = nl.redact(msg, nl.channel_secrets({"url": url}))
    assert "SECRET" not in out and "abc123def" not in out and "/services/" not in out
    # the URL itself is a channel secret: replaced as a whole
    assert "<secret removed>" in out
    # without the channel secret: reduced to scheme://host/...
    out = nl.redact(f"failed for {url} and https://user:pw@other.example/p?q=1")
    assert "https://hooks.example.com/…" in out and "https://other.example/…" in out
    assert "user" not in out and "pw@" not in out and "XXXX" not in out
    # bot token, header values, SMTP password, generic secrets
    out = nl.redact(
        "bot123456:ABCDEF failed, header Bearer-xyz-verylongvalue, smtp pass s3cr3tpass, "
        "token=zzzzzz",
        nl.channel_secrets(
            {
                "bot_token": "123456:ABCDEF",
                "headers": {"Authorization": "Bearer-xyz-verylongvalue"},
            },
            {"password": "s3cr3tpass"},
        ),
    )
    for leak in ("123456:ABCDEF", "Bearer-xyz", "s3cr3tpass", "zzzzzz"):
        assert leak not in out
    assert len(nl.redact("x" * 1000)) <= nl.MAX_ERROR
    assert nl.redact("line\x00one\x1b[0m") == "lineone[0m"


def _raised(outer: type[Exception], inner: BaseException, msg: str = "") -> BaseException:
    try:
        try:
            raise inner
        except BaseException as exc:  # noqa: BLE001
            raise outer(msg or str(exc)) from exc
    except Exception as e:  # noqa: BLE001
        return e


def test_classify_error_classes() -> None:
    req = httpx.Request("POST", "https://x.example/")
    cases: list[tuple[BaseException, str, str | None]] = [
        (WebhookError("Webhook request timed out"), "timeout", None),
        (_raised(WebhookError, httpx.ReadTimeout("t", request=req)), "timeout", None),
        (WebhookError("Webhook returned HTTP 500"), "http_5xx", "HTTP 500"),
        (WebhookError("Webhook returned HTTP 404"), "http_4xx", "HTTP 404"),
        (WebhookError("Webhook returned HTTP 401"), "auth", "HTTP 401"),
        (WebhookError("Webhook returned HTTP 429"), "rate_limited", "HTTP 429"),
        (TelegramError("Unauthorized"), "auth", None),
        (TelegramError("Too Many Requests: retry after 5"), "rate_limited", None),
        (
            _raised(WebhookError, EgressBlocked("Blocked target: 10.0.0.1 is not allowed")),
            "egress_blocked",
            None,
        ),
        (_raised(WebhookError, socket.gaierror(-2, "Name or service not known")), "dns", None),
        (_raised(WebhookError, ssl.SSLError(1, "CERTIFICATE_VERIFY_FAILED")), "tls", None),
        (_raised(WebhookError, ConnectionRefusedError(111, "refused")), "connection_refused", None),
        (_raised(WebhookError, httpx.ConnectError("reset", request=req)), "connection", None),
        # asyncio says "Connect call failed" for every connect error: the errno decides
        (
            _raised(WebhookError, OSError(113, "Connect call failed ('10.0.0.9', 443)")),
            "unreachable",
            None,
        ),
        (
            _raised(WebhookError, OSError(101, "Connect call failed ('10.0.0.9', 443)")),
            "unreachable",
            None,
        ),
        (
            _raised(WebhookError, OSError(111, "Connect call failed ('10.0.0.9', 443)")),
            "connection_refused",
            None,
        ),
        (
            WebhookError("Multiple exceptions: [Errno 113] Connect call failed ('10.0.0.9', 443)"),
            "unreachable",
            None,
        ),
        (
            WebhookError("Multiple exceptions: [Errno 111] Connect call failed ('::1', 80)"),
            "connection_refused",
            None,
        ),
        (SmtpError("SMTP server is not configured"), "not_configured", None),
        (TelegramError("No bot token configured"), "not_configured", None),
        (WebhookError("Invalid webhook URL: bad"), "invalid_config", None),
        (
            _raised(SmtpError, aiosmtplib.SMTPAuthenticationError(535, "auth failed")),
            "auth",
            "535",
        ),
        (
            _raised(SmtpError, aiosmtplib.SMTPResponseException(550, "mailbox unavailable")),
            "smtp_rejected",
            "550",
        ),
        (RuntimeError("boom"), "other", None),
    ]
    for exc, cls, status in cases:
        assert nl.classify(exc) == (cls, status), exc
    assert set(nl.ERROR_CLASSES) >= {c for _, c, _ in cases}


# ------------------------------------------------------------------ engine helpers


async def rows(rt: Runtime, **where: Any) -> list[dict[str, Any]]:
    cond = " AND ".join(f"{k} = :{k}" for k in where) or "true"
    return await q(rt, f"SELECT * FROM notification_log WHERE {cond} ORDER BY id", **where)  # noqa: S608


def short(rs: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    return [(r["outcome"], r["stage"], r["reason"], r["channel_name"], r["rule_name"]) for r in rs]


@pytest.fixture
async def solo(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> AsyncIterator[dict[str, Any]]:
    """Grouping OFF, one device with one ping sensor (up), channels mail + tg."""
    await settings(admin, alert_grouping_enabled=False)
    d = await make_device(admin, name="edge-1", host="10.0.0.9")
    s = await make_sensor(admin, d["id"], "ping", name="Ping")
    await feed(rt, clock, int(s["id"]), UP)
    yield {
        "device": d,
        "sid": int(s["id"]),
        "mail": await channel(admin, "mail"),
        "tg": await channel(admin, "tg"),
    }


# ------------------------------------------------------------------ outcomes
@requires_db
async def test_sent_failed_and_recovery_rows(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, solo: dict[str, Any]
) -> None:
    await rule(admin, [solo["mail"], solo["tg"]], name="All down")
    box.fail = {"tg"}
    await feed(rt, clock, solo["sid"], DOWN)
    got = await rows(rt)
    assert short(got) == [
        ("sent", "problem", None, "mail", "All down"),
        ("failed", "problem", None, "tg", "All down"),
    ]
    sent, failed = got
    assert sent["sensor_name"] == "Ping" and sent["device_name"] == "edge-1"
    assert sent["old_status"] == "up" and sent["new_status"] == "down"
    assert sent["event_id"] is not None and sent["duration_ms"] is not None
    assert sent["channel_type"] == "webhook" and sent["attempt"] == 1
    assert failed["error_class"] == "other" and failed["error"] == "boom"
    assert failed["will_retry"] is False
    box.fail = set()
    await feed(rt, clock, solo["sid"], UP)
    # the recovery goes only to the channel that got the problem
    assert short((await rows(rt))[2:]) == [("sent", "recovery", None, "mail", "All down")]


@requires_db
async def test_real_webhook_failure_http_500_and_token_never_stored(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, solo: dict[str, Any]
) -> None:
    """The real sender against a local server answering 500; the URL carries a token."""
    from netmon.alerts.engine import send_to_channel

    rt.alerts.sender = send_to_channel

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(Exception):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 500 Internal\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    token = "Tok3nS3cretValue42"
    try:
        r = await admin.post(
            "/api/notification-channels",
            json={
                "name": "hook",
                "type": "webhook",
                "config": {"url": f"http://127.0.0.1:{port}/hooks/{token}?key={token}"},
            },
        )
        assert r.status_code == 201, r.text
        hook = r.json()["id"]
        # a second channel to a closed port: a connection error
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            closed = sock.getsockname()[1]
        r = await admin.post(
            "/api/notification-channels",
            json={
                "name": "closed",
                "type": "webhook",
                "config": {"url": f"http://127.0.0.1:{closed}/x/{token}"},
            },
        )
        dead = r.json()["id"]
        await rule(admin, [hook, dead])
        await feed(rt, clock, solo["sid"], DOWN)
    finally:
        server.close()
    got = {r["channel_name"]: r for r in await rows(rt)}
    assert got["hook"]["outcome"] == "failed"
    assert got["hook"]["error_class"] == "http_5xx"
    assert got["hook"]["transport_status"] == "HTTP 500"
    assert got["closed"]["error_class"] in ("connection_refused", "connection")
    dump = str(await q(rt, "SELECT * FROM notification_log"))
    assert token not in dump
    # the channel test: same redaction, the 502 message is the row's error
    r = await admin.post(f"/api/notification-channels/{dead}/test")
    assert r.status_code == 502 and token not in r.text
    [t] = await rows(rt, stage="test")
    assert t["outcome"] == "failed" and r.json()["error"]["message"] == t["error"]


@requires_db
async def test_test_button_writes_rows(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, solo: dict[str, Any]
) -> None:
    r = await admin.post(f"/api/notification-channels/{solo['mail']}/test")
    assert r.status_code == 200

    async def failing(*_: Any) -> None:
        raise WebhookError("boom")

    rt.alerts.sender = failing
    r = await admin.post(f"/api/notification-channels/{solo['tg']}/test")
    assert r.status_code == 502 and r.json()["error"]["code"] == "webhook_error"
    got = await rows(rt, stage="test")
    assert [(x["outcome"], x["channel_name"], x["rule_name"]) for x in got] == [
        ("sent", "mail", None),
        ("failed", "tg", None),
    ]
    chans = {c["name"]: c for c in (await admin.get("/api/notification-channels")).json()["items"]}
    assert chans["mail"]["last_sent_at"] is not None and chans["mail"]["last_failed_at"] is None
    assert chans["tg"]["last_failed_at"] is not None and chans["tg"]["last_error"] == "boom"
    assert chans["tg"]["last_sent_at"] is None
    one = (await admin.get(f"/api/notification-channels/{solo['tg']}")).json()
    assert one["last_error"] == "boom"


# ------------------------------------------------------------------ skip reasons
@requires_db
async def test_no_matching_rule_only_into_problem_and_back(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, solo: dict[str, Any]
) -> None:
    sid = solo["sid"]
    await feed(rt, clock, sid, DOWN)
    await feed(rt, clock, sid, WARN)  # within the problem: no row
    await feed(rt, clock, sid, UP)
    got = await rows(rt)
    assert [(r["stage"], r["reason"], r["new_status"]) for r in got] == [
        ("problem", "no_matching_rule", "down"),
        ("recovery", "no_matching_rule", "up"),
    ]
    assert got[0]["channel_id"] is None and got[0]["rule_id"] is None
    await settings(admin, notification_log_unmatched=False)
    await feed(rt, clock, sid, DOWN)
    await feed(rt, clock, sid, UP)
    assert len(await rows(rt)) == 2
    # a covering rule that does not match writes its own reason, not no_matching_rule
    await settings(admin, notification_log_unmatched=True)
    await rule(admin, [solo["mail"]], name="warn only", on_statuses=["warning"])
    await rule(admin, [solo["mail"]], name="off", enabled=False)
    await feed(rt, clock, sid, DOWN)
    got = await rows(rt)
    assert [(r["reason"], r["rule_name"]) for r in got[2:]] == [
        ("status_not_in_rule", "warn only"),
        ("rule_disabled", "off"),
    ]
    assert got[2]["detail"] == {"rule_statuses": ["warning"]}


@requires_db
async def test_severity_filtered(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, solo: dict[str, Any]
) -> None:
    await settings(admin, feature_alert_severity_enabled=True)
    await rule(admin, [solo["mail"]], name="minor only", severities=["minor"])
    await feed(rt, clock, solo["sid"], DOWN)
    [r] = await rows(rt)
    assert (r["reason"], r["rule_name"], r["severity"]) == (
        "severity_filtered",
        "minor only",
        "critical",
    )
    assert r["detail"] == {"rule_severities": ["minor"]}


@requires_db
async def test_delay_then_recovered_and_rule_disabled_at_due_time(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, solo: dict[str, Any]
) -> None:
    ru = await rule(admin, [solo["mail"]], name="slow", delay_s=60)
    await feed(rt, clock, solo["sid"], DOWN)
    await tick(rt, clock, 20)
    await feed(rt, clock, solo["sid"], UP)
    assert short(await rows(rt)) == [
        ("skipped", "recovery", "delay_not_elapsed_then_recovered", None, "slow")
    ]
    # disabled while the delay runs: decided at the due time
    await feed(rt, clock, solo["sid"], DOWN)
    r = await admin.patch(f"/api/alert-rules/{ru['id']}", json={"enabled": False})
    assert r.status_code == 200
    await tick(rt, clock, 61)
    assert short((await rows(rt))[1:]) == [("skipped", "problem", "rule_disabled", None, "slow")]
    assert box.items == []


@requires_db
async def test_acknowledged_maintenance_flapping(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, solo: dict[str, Any]
) -> None:
    sid = solo["sid"]
    await rule(admin, [solo["mail"]], name="r", delay_s=30)
    # acknowledged during the delay
    await feed(rt, clock, sid, DOWN)
    r = await admin.post(f"/api/sensors/{sid}/acknowledge", json={})
    assert r.status_code == 200, r.text
    await tick(rt, clock, 31)
    assert [x["reason"] for x in await rows(rt)] == ["acknowledged"]
    await feed(rt, clock, sid, UP)
    # flapping (port hold-down)
    from types import SimpleNamespace

    old_flap = rt.flapping
    rt.flapping = SimpleNamespace(suppressed_sensors={sid})
    try:
        await feed(rt, clock, sid, DOWN)
        await tick(rt, clock, 31)
    finally:
        rt.flapping = old_flap
    assert (await rows(rt))[-1]["reason"] == "flapping"
    await feed(rt, clock, sid, UP)
    # maintenance window
    now = clock.now()
    r = await admin.post(
        "/api/maintenance-windows",
        json={
            "name": "Night patch",
            "scope": "global",
            "kind": "once",
            "starts_at": (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
            "ends_at": (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
        },
    )
    assert r.status_code == 201, r.text
    await tick(rt, clock, 1)
    await feed(rt, clock, sid, DOWN)
    await tick(rt, clock, 31)
    last = (await rows(rt))[-1]
    assert last["reason"] == "maintenance" and last["detail"]["window"] == "Night patch"
    assert box.items == []


@requires_db
async def test_channel_disabled_and_dedupe_same_channel(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, solo: dict[str, Any]
) -> None:
    await rule(admin, [solo["mail"], solo["tg"]], name="A")
    await rule(admin, [solo["mail"]], name="B")
    r = await admin.patch(f"/api/notification-channels/{solo['tg']}", json={"enabled": False})
    assert r.status_code == 200
    await feed(rt, clock, solo["sid"], DOWN)
    got = short(await rows(rt))
    assert ("skipped", "problem", "channel_disabled", "tg", "A") in got
    assert ("sent", "problem", None, "mail", "A") in got
    dup = [g for g in await rows(rt) if g["reason"] == "dedupe_same_channel"]
    assert len(dup) == 1 and dup[0]["rule_name"] == "B" and dup[0]["channel_name"] == "mail"
    assert dup[0]["detail"]["other_rule_name"] == "A"
    assert [c for c, _ in box.items] == ["mail"]


@requires_db
async def test_dependency_parent_down(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, solo: dict[str, Any]
) -> None:
    sid = solo["sid"]
    await rule(admin, [solo["mail"]], name="r", delay_s=60)
    d = solo["device"]
    base = {
        "sensor_id": sid,
        "device_id": d["id"],
        "group_id": d["group_id"],
        "sensor_name": "Ping",
        "device_name": "edge-1",
        "message": "parent down",
        "severity": None,
    }
    # a pending (never sent) problem becomes unreachable
    await feed(rt, clock, sid, DOWN)
    rt.alerts.on_status_change(
        {**base, "id": None, "time": None, "old_status": "down", "new_status": "unreachable"},
        clock.now(),
    )
    await rt.drain()
    # no row at all: the sensor goes unreachable directly
    rt.alerts.on_status_change(
        {**base, "id": None, "time": None, "old_status": "up", "new_status": "unreachable"},
        clock.now(),
    )
    await rt.drain()
    got = await rows(rt)
    assert [(r["reason"], r["rule_name"], r["new_status"]) for r in got] == [
        ("dependency_parent_down", "r", "unreachable"),
        ("dependency_parent_down", "r", "unreachable"),
    ]


# ------------------------------------------------------------------ grouping
@requires_db
async def test_grouping_held_then_grouped_one_row_per_channel(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin)
    await rule(admin, [mail, tg])
    for sid in ids.values():
        await feed(rt, clock, sid, UP)
    for n in ("Ping", "Port1", "HTTP"):
        await feed(rt, clock, ids[n], DOWN)
    held = await rows(rt, reason="held_by_grouping")
    assert sorted(r["sensor_id"] for r in held) == sorted(ids[n] for n in ("Ping", "Port1", "HTTP"))
    [inc] = await q(rt, "SELECT id FROM device_incidents")
    assert {r["incident_id"] for r in held} == {inc["id"]}
    assert held[0]["detail"]["window_s"] == 30
    await tick(rt, clock, 30)
    sent = await rows(rt, outcome="sent")
    assert [(r["stage"], r["channel_name"], r["incident_id"]) for r in sent] == [
        ("incident_problem", "mail", inc["id"]),
        ("incident_problem", "tg", inc["id"]),
    ]
    assert sent[0]["rule_id"] is None and sent[0]["device_name"] == "core-sw"
    assert sorted(sent[0]["detail"]["sensor_ids"]) == sorted(
        ids[n] for n in ("Ping", "Port1", "HTTP")
    )
    assert sent[0]["detail"]["sensor_count"] == 3 and sent[0]["detail"]["rules"][0]["name"] == "All"


@requires_db
async def test_grouping_held_then_released(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail = await channel(admin, "mail")
    _, ids = await lab(admin)
    await rule(admin, [mail])
    for sid in ids.values():
        await feed(rt, clock, sid, UP)
    await feed(rt, clock, ids["Ping"], DOWN)
    [held] = await rows(rt, reason="held_by_grouping")
    await tick(rt, clock, 30)  # below the threshold (3): released, sent individually
    [sent] = await rows(rt, outcome="sent")
    assert sent["stage"] == "problem" and sent["sensor_id"] == ids["Ping"]
    assert sent["detail"]["released_from_incident"] == held["incident_id"]
    assert sent["detail"]["release_reason"] == "below_threshold"


# ------------------------------------------------------------------ batching
@requires_db
async def test_mass_outage_one_insert_for_many_sensors(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    await settings(admin, alert_grouping_enabled=False)
    d = await make_device(admin, name="big", host="10.0.0.50")
    sids = [int((await make_sensor(admin, d["id"], "ping", name=f"s{i}"))["id"]) for i in range(40)]
    for s in sids:
        await feed(rt, clock, s, UP)
    inserts: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        if "INSERT INTO notification_log" in statement:
            inserts.append(statement)

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", count)
    try:
        for s in sids:  # a burst (one poll cycle), then the engine catches up
            await persist(rt, s, DOWN, 1.0, clock.now())
        await rt.drain()
    finally:
        event.remove(eng, "before_cursor_execute", count)
    assert len(await rows(rt, reason="no_matching_rule")) == 40
    assert 1 <= len(inserts) <= 3, len(inserts)


# ------------------------------------------------------------------ API
@requires_db
async def test_api_filters_snapshots_permissions_summary_ws(
    rt: Runtime,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    solo: dict[str, Any],
) -> None:
    ws: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(ws)
    ru = await rule(admin, [solo["mail"], solo["tg"]], name="All down")
    box.fail = {"tg"}
    await feed(rt, clock, solo["sid"], DOWN)
    msgs = []
    while not ws.empty():
        msgs.append(ws.get_nowait())
    nmsg = [m for m in msgs if m["type"] == nl.WS_TYPE]
    assert nmsg and all(m["admin_only"] for m in nmsg)
    assert nmsg[-1]["data"]["outcomes"] == {"sent": 1, "failed": 1, "skipped": 0}

    r = await viewer.get("/api/notification-log")
    assert r.status_code == 403
    assert (await viewer.get("/api/notification-log/summary")).status_code == 403
    r = await admin.get("/api/notification-log")
    body = r.json()
    assert body["total"] == 2 and body["page"] == 1
    first = body["items"][0]
    assert set(first) == {
        "id", "time", "outcome", "stage", "reason", "channel", "rule", "sensor", "device",
        "old_status", "new_status", "severity", "duration_ms", "transport_status",
        "error_class", "error", "attempt", "will_retry", "incident_id", "detail",
    }  # fmt: skip
    assert body["items"][0]["id"] > body["items"][1]["id"]  # newest first
    one = (await admin.get("/api/notification-log", params={"outcome": "failed"})).json()
    assert [i["channel"]["name"] for i in one["items"]] == ["tg"]
    assert one["items"][0]["error_class"] == "other"
    for params, n in (
        ({"channel_id": solo["mail"]}, 1),
        ({"rule_id": ru["id"]}, 2),
        ({"sensor_id": solo["sid"]}, 2),
        ({"device_id": solo["device"]["id"]}, 2),
        ({"stage": "problem,recovery"}, 2),
        ({"stage": "test"}, 0),
        ({"outcome": "sent,skipped"}, 1),
        ({"q": "TG"}, 1),
        ({"q": "edge"}, 2),
        ({"q": "nomatch%"}, 0),
        ({"from": (clock.now() + timedelta(seconds=1)).isoformat()}, 0),
        ({"to": (clock.now() + timedelta(seconds=1)).isoformat()}, 2),
        ({"page_size": 1}, 2),
    ):
        got = (await admin.get("/api/notification-log", params=params)).json()
        assert got["total"] == n, (params, got)
    # a grouped message carries its rules in the detail, not in rule_id: the rule filter and the
    # free text must still find it
    grouped = json.dumps({"rules": [{"id": ru["id"], "name": "Grouped rule"}, {"id": 0}]})
    async with rt.sessionmaker() as session:
        await session.execute(
            text(
                "INSERT INTO notification_log "
                "(time, outcome, stage, channel_name, device_name, detail) VALUES "
                "(:t, 'sent', 'incident_problem', 'mail', 'edge-1', CAST(:d AS jsonb))"
            ),
            {"t": clock.now(), "d": grouped},
        )
        await session.commit()
    for params, n in (
        ({"rule_id": ru["id"]}, 3),
        ({"rule_id": 999999}, 0),
        ({"q": "grouped ru"}, 1),
    ):
        got = (await admin.get("/api/notification-log", params=params)).json()
        assert got["total"] == n, (params, got)
    async with rt.sessionmaker() as session:
        await session.execute(text("DELETE FROM notification_log WHERE stage = 'incident_problem'"))
        await session.commit()

    for params in (
        {"outcome": "lost"},
        {"stage": "nope"},
        {"reason": "why"},
        {"from": "yesterday"},
        {"from": "2026-12-02T00:00:00Z", "to": "2026-12-01T00:00:00Z"},
        {"channel_id": "x"},
        {"page_size": 0},
    ):
        r = await admin.get("/api/notification-log", params=params)
        assert r.status_code == 422, params

    s = (await admin.get("/api/notification-log/summary", params={"hours": 24})).json()
    assert s["counts"] == {"sent": 1, "failed": 1, "skipped": 0}
    by = {c["channel"]["name"]: c for c in s["channels"]}
    assert by["mail"]["sent"] == 1 and by["mail"]["last_failure"] is None
    assert by["tg"]["failed"] == 1 and by["tg"]["last_failure"]["error"] == "boom"
    assert (
        await admin.get("/api/notification-log/summary", params={"hours": 0})
    ).status_code == 422

    # snapshots survive the deletion of channel, rule and device; the ids read null
    assert (await admin.delete(f"/api/notification-channels/{solo['tg']}")).status_code == 204
    assert (await admin.delete(f"/api/alert-rules/{ru['id']}")).status_code == 204
    assert (await admin.delete(f"/api/devices/{solo['device']['id']}")).status_code == 204
    await rt.drain()
    items = (await admin.get("/api/notification-log")).json()["items"]
    tg = next(i for i in items if i["outcome"] == "failed")
    assert tg["channel"] == {"id": None, "name": "tg", "type": "webhook"}
    assert tg["rule"] == {"id": None, "name": "All down"}
    assert tg["sensor"] == {"id": None, "name": "Ping"}
    assert tg["device"] == {"id": None, "name": "edge-1"}
    mail = next(i for i in items if i["outcome"] == "sent")
    assert mail["channel"]["id"] == solo["mail"]
    # the filter still matches the stored id
    got = (await admin.get("/api/notification-log", params={"channel_id": solo["tg"]})).json()
    assert got["total"] == 1
    s = (await admin.get("/api/notification-log/summary")).json()
    deleted = [c for c in s["channels"] if c["channel"]["id"] is None]
    assert [c["channel"]["name"] for c in deleted] == ["tg"]


# ------------------------------------------------------------------ retention, settings
@requires_db
async def test_retention_and_settings(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.services import retention

    r = await admin.get("/api/settings")
    assert r.json()["notification_log_retention_days"] == 30
    assert r.json()["notification_log_unmatched"] is True
    for bad in (0, 366):
        r = await admin.put("/api/settings", json={"notification_log_retention_days": bad})
        assert r.status_code == 422
    await settings(admin, notification_log_retention_days=7)
    async with rt.sessionmaker() as session:
        await nl.write(
            session,
            [
                nl.Entry(
                    time=rt.clock.now() - timedelta(days=d),
                    outcome="skipped",
                    stage="problem",
                    reason="no_matching_rule",
                    sensor_name=f"d{d}",
                )
                for d in (1, 6, 8, 40)
            ],
        )
        await session.commit()
    out = await retention.run_once(rt)
    assert out["notification_log"] == 2
    left = await q(rt, "SELECT sensor_name FROM notification_log ORDER BY id")
    assert [x["sensor_name"] for x in left] == ["d1", "d6"]


# ------------------------------------------------------------------ other senders
@requires_db
async def test_discovery_sender_logs_rows(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    from netmon.discovery.runner import ScanRunner

    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    await admin.patch(f"/api/notification-channels/{tg}", json={"enabled": False})
    runner = ScanRunner(rt)
    async with rt.sessionmaker() as session:
        from netmon.services import settings as settings_svc

        cfg = await settings_svc.get_all(session)
    await runner.send_notifications(
        [mail, tg, 9999], {"scan_id": 5, "hosts": [{"ip": "10.0.0.1"}], "new_status": None}, cfg
    )
    got = sorted(
        (r["outcome"], r["reason"], r["channel_id"]) for r in await rows(rt, stage="discovery")
    )
    assert got == sorted(
        [
            ("sent", None, mail),
            ("skipped", "channel_disabled", tg),
            ("skipped", "channel_deleted", 9999),
        ]
    )
    [d] = await rows(rt, channel_id=9999)
    assert d["channel_name"] == "#9999" and d["detail"] == {"scan_id": 5, "host_count": 1}


# ------------------------------------------------------------------ migration 0026
@requires_db
@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_migration_0026_up_down_up(mode: str, rt: Runtime) -> None:
    import secrets

    import asyncpg

    from netmon.db import timescale
    from netmon.db.engine import make_engine
    from netmon.db.migrate import migration_head, run_migrations
    from tests.conftest import TEST_DATABASE_URL, _plain, db_url_for
    from tests.test_migrations import _alembic

    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    name = f"netmon_test_nl_{secrets.token_hex(3)}"
    adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await adm.execute(f'CREATE DATABASE "{name}"')
    url = db_url_for(name)
    engine = make_engine(url.replace("postgresql://", "postgresql+asyncpg://"))

    async def tables(conn: asyncpg.Connection) -> list[Any]:
        return [
            dict(r)
            for r in await conn.fetch(
                "SELECT table_name, column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'public' ORDER BY 1, 2"
            )
        ]

    try:
        async with engine.connect() as c:
            await c.run_sync(lambda s: _alembic(s, "upgrade", "0025"))
            await c.commit()
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        conn = await asyncpg.connect(_plain(url))
        try:
            before = await tables(conn)
        finally:
            await conn.close()
        await run_migrations(engine)
        conn = await asyncpg.connect(_plain(url))
        try:
            assert await conn.fetchval("SELECT version_num FROM alembic_version") == (
                migration_head()
            )
            await conn.execute(
                "INSERT INTO notification_log (time, outcome, stage, reason) "
                "VALUES (now(), 'skipped', 'problem', 'no_matching_rule')"
            )
            with pytest.raises(asyncpg.CheckViolationError):  # a skip needs its reason
                await conn.execute(
                    "INSERT INTO notification_log (time, outcome, stage) "
                    "VALUES (now(), 'skipped', 'problem')"
                )
            with pytest.raises(asyncpg.CheckViolationError):
                await conn.execute(
                    "INSERT INTO notification_log (time, outcome, stage) "
                    "VALUES (now(), 'lost', 'problem')"
                )
            # a plain table in both modes (not a hypertable)
            if mode == "timescale":
                assert not await conn.fetchval(
                    "SELECT count(*) FROM timescaledb_information.hypertables "
                    "WHERE hypertable_name = 'notification_log'"
                )
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES ('notification_log_retention_days', '7')"
            )
        finally:
            await conn.close()
        async with engine.connect() as c:
            await c.run_sync(lambda s: _alembic(s, "downgrade", "0025"))
            await c.commit()
        conn = await asyncpg.connect(_plain(url))
        try:
            assert await conn.fetchval("SELECT version_num FROM alembic_version") == "0025"
            assert await tables(conn) == before
            assert not await conn.fetchval(
                "SELECT count(*) FROM settings WHERE key LIKE 'notification_log%'"
            )
        finally:
            await conn.close()
        await run_migrations(engine)  # and up again
        conn = await asyncpg.connect(_plain(url))
        try:
            assert await conn.fetchval("SELECT count(*) FROM notification_log") == 0
        finally:
            await conn.close()
    finally:
        await engine.dispose()
        await adm.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await adm.close()


@requires_db
async def test_existing_problems_summary_rows(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box, solo: dict[str, Any]
) -> None:
    import uuid

    await feed(rt, clock, solo["sid"], DOWN)  # a problem before the rule exists
    r = await admin.post(
        "/api/alert-rules",
        json={
            "name": "new",
            "on_statuses": ["down"],
            "delay_s": 0,
            "channel_ids": [solo["mail"], solo["tg"]],
        },
    )
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    await admin.patch(f"/api/notification-channels/{solo['tg']}", json={"enabled": False})
    r = await admin.post(
        f"/api/alert-rules/{rid}/existing-problems",
        json={"action": "summary", "request_id": str(uuid.uuid4())},
    )
    assert r.status_code == 200, r.text
    got = await rows(rt, stage="existing_problems")
    assert sorted((g["outcome"], g["reason"], g["channel_name"], g["rule_name"]) for g in got) == [
        ("sent", None, "mail", "new"),
        ("skipped", "channel_disabled", "tg", "new"),
    ]
    assert got[0]["detail"]["sensor_count"] == 1


@requires_db
async def test_grouping_join_and_recovery_covered_by_incident(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    mail, tg = await channel(admin, "mail"), await channel(admin, "tg")
    _, ids = await lab(admin)
    await rule(admin, [mail, tg])
    for sid in ids.values():
        await feed(rt, clock, sid, UP)
    for n in ("Ping", "Port1", "HTTP"):
        await feed(rt, clock, ids[n], DOWN)
    await tick(rt, clock, 30)
    [inc] = await q(rt, "SELECT id FROM device_incidents")
    await tick(rt, clock, 20)
    await feed(rt, clock, ids["Port2"], DOWN)  # joins the notified incident silently
    joined = await rows(rt, reason="joined_incident")
    assert sorted((r["sensor_id"], r["channel_name"]) for r in joined) == [
        (ids["Port2"], "mail"),
        (ids["Port2"], "tg"),
    ]
    assert {r["incident_id"] for r in joined} == {inc["id"]}
    await tick(rt, clock, 60)
    for n in ("Ping", "Port1", "HTTP", "Port2"):
        await feed(rt, clock, ids[n], UP)
    covered = await rows(rt, reason="covered_by_incident")
    assert len(covered) == 8 and {r["stage"] for r in covered} == {"recovery"}
    sent = await rows(rt, stage="incident_recovery")
    assert sorted(r["channel_name"] for r in sent) == ["mail", "tg"]
    assert all(r["outcome"] == "sent" and r["incident_id"] == inc["id"] for r in sent)


@requires_db
async def test_failure_event_is_redacted_and_reads_as_failed(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, solo: dict[str, Any]
) -> None:
    """The `notification` event of a failed attempt (readable by viewers) never carries the
    webhook URL's token, and says the notification was not delivered."""
    token = "T0kenInTheUrl9876"
    url = f"https://hooks.example.com/services/{token}/x?sig={token}"
    r = await admin.post(
        "/api/notification-channels",
        json={"name": "slack-ish", "type": "webhook", "config": {"url": url}},
    )
    assert r.status_code == 201, r.text
    hook = r.json()["id"]

    async def failing(channel: dict[str, Any], *_: Any) -> None:
        # what an HTTP client error looks like: the full URL in the text
        raise WebhookError(f"Client error '403 Forbidden' for url '{channel['config']['url']}'")

    rt.alerts.sender = failing
    await rule(admin, [hook])
    await feed(rt, clock, solo["sid"], DOWN)
    [ev] = await q(rt, "SELECT * FROM events WHERE kind = 'notification'")
    assert token not in ev["message"] and "/services/" not in ev["message"]
    assert ev["message"].startswith("Notification to slack-ish failed (not delivered): ")
    hosts = {urlsplit(u).hostname for u in re.findall(r"https?://[^\s'\"]+", ev["message"])}
    assert hosts == {"hooks.example.com"} or "<secret removed>" in ev["message"]
    r = await admin.get("/api/events", params={"kind": "notification"})
    assert token not in r.text
    # the discovery sender writes the same text
    from netmon.discovery.runner import ScanRunner
    from netmon.services import settings as settings_svc

    async with rt.sessionmaker() as session:
        cfg = await settings_svc.get_all(session)
    await ScanRunner(rt).send_notifications([hook], {"scan_id": 1, "hosts": []}, cfg)
    evs = await q(rt, "SELECT message FROM events WHERE kind = 'notification'")
    assert len(evs) == 2 and all(token not in e["message"] for e in evs)
