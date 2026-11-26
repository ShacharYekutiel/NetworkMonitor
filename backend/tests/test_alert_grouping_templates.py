"""[grouping] Incident message texts (release 1.8.0; alert-grouping.md § Backend test list item
75 and the label part of 55): goldens of every stage x channel (email subject / text / HTML,
Telegram HTML and plain, Teams card; en / he), the literal examples of § Message templates,
Telegram truncation with the list cap, Teams rtl / 1.5 for he, and "(after flapping)" on
individual email / Telegram messages."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from netmon.alerts import teams, templates
from netmon.alerts.engine import build_payload as individual_payload
from netmon.alerts.incidents import Member
from tests.grouping_template_cases import T0, payload, render_all

GOLDEN = Path(__file__).parent / "fixtures" / "grouping_golden_incident.json"


@pytest.fixture(autouse=True)
def _tz() -> object:
    tok = templates.DISPLAY_TZ.set("Asia/Jerusalem")
    yield
    templates.DISPLAY_TZ.reset(tok)


def test_75_goldens_every_stage_and_channel() -> None:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    out = json.loads(json.dumps(render_all(), ensure_ascii=False))
    assert sorted(out) == sorted(golden) and len(golden) == 14
    for key in golden:
        for part in ("subject", "text", "html", "tg_html", "tg_plain", "teams"):
            assert out[key][part] == golden[key][part], (key, part)


EN_PROBLEM = """Device probably down: core-sw (10.0.0.2)
Group: Default
3 sensors of this device are in a problem:
- Ping (ping): DOWN, Host unreachable, since 2026-11-25 12:00 (Asia/Jerusalem)
- Port1 (snmp_interface): DOWN, ifOperStatus down, since 2026-11-25 12:00 (Asia/Jerusalem)
- HTTP (http): DOWN, Connection refused, since 2026-11-25 12:00 (Asia/Jerusalem)
Also in a problem on this device: CPU (WARNING)
Problem since: 2026-11-25 12:00 (Asia/Jerusalem)
Time: 2026-11-25T10:00:30Z
Rules: All down
Incident: #12
Open in NetworkMonitor: http://netmon.local:8080/devices/3?incident=12
Acknowledge: http://netmon.local:8080/ack#a1.…
"""
HE_PROBLEM = """ההתקן כנראה מושבת: core-sw (10.0.0.2)
קבוצה: Default
3 חיישנים של ההתקן בתקלה:
- Ping (ping): תקלה, Host unreachable, מאז 2026-11-25 12:00 (Asia/Jerusalem)
- Port1 (snmp_interface): תקלה, ifOperStatus down, מאז 2026-11-25 12:00 (Asia/Jerusalem)
- HTTP (http): תקלה, Connection refused, מאז 2026-11-25 12:00 (Asia/Jerusalem)
תקלות נוספות בהתקן: CPU (אזהרה)
בעיה מאז: 2026-11-25 12:00 (Asia/Jerusalem)
זמן: 2026-11-25T10:00:30Z
כללים: All down
אירוע: #12
פתיחה ב-NetworkMonitor: http://netmon.local:8080/devices/3?incident=12
אישור טיפול: http://netmon.local:8080/ack#a1.…
"""
TG_PROBLEM = """<b>[NetworkMonitor] DEVICE PROBABLY DOWN: core-sw (3 sensors)</b>
<b>Device:</b> core-sw (10.0.0.2)
<b>Group:</b> Default
3 sensors of this device are in a problem:
• Ping — DOWN — Host unreachable
• Port1 — DOWN — ifOperStatus down
• HTTP — DOWN — Connection refused
<b>Also in a problem on this device:</b> CPU (WARNING)
<b>Problem since:</b> 2026-11-25 12:00 (Asia/Jerusalem)
<b>Rules:</b> All down
<a href="http://netmon.local:8080/devices/3?incident=12">Open in NetworkMonitor</a>"""


def test_75_literal_examples_of_the_design() -> None:
    p = payload("incident_problem")
    assert templates.text_body(p, "en") == EN_PROBLEM
    assert templates.text_body(p, "he") == HE_PROBLEM
    assert templates.telegram_text(p, "en", "HTML") == TG_PROBLEM
    assert (
        templates.subject(p, "en") == "[NetworkMonitor] DEVICE PROBABLY DOWN: core-sw (3 sensors)"
    )
    assert templates.subject(p, "he") == "[NetworkMonitor] ההתקן כנראה מושבת: core-sw (3 חיישנים)"
    subjects = {
        "incident_summary": "[NetworkMonitor] SUMMARY DEVICE PROBABLY DOWN: core-sw (3 sensors)",
        "incident_update": "[NetworkMonitor] UPDATE DEVICE PROBABLY DOWN: core-sw (3 sensors)",
        "incident_escalation": (
            "[NetworkMonitor] ESCALATION DEVICE PROBABLY DOWN: core-sw (3 sensors)"
        ),
        "incident_reminder": "[NetworkMonitor] REMINDER MULTIPLE PROBLEMS: core-sw (3 sensors)",
        "incident_partial_recovery": (
            "[NetworkMonitor] PARTIALLY RECOVERED: core-sw (1 of 3 sensors still failing)"
        ),
        "incident_recovery": "[NetworkMonitor] DEVICE RECOVERED: core-sw (3 sensors)",
    }
    for stage, want in subjects.items():
        assert templates.subject(payload(stage), "en") == want, stage
    assert templates.subject(payload("incident_partial_recovery"), "he") == (
        "[NetworkMonitor] התאוששות חלקית: core-sw (1 מתוך 3 חיישנים עדיין בתקלה)"
    )
    upd = templates.text_body(payload("incident_update"), "he")
    assert upd.startswith("עדכון — ההתקן כנראה מושבת: core-sw (10.0.0.2)\n")
    assert "ההתקן כבר לא עונה כלל (Ping בתקלה)." in upd
    tg = templates.telegram_text(payload("incident_update"), "en", "HTML")
    assert "\nThe device no longer answers at all (Ping is down).\n" in tg
    summary = templates.text_body(payload("incident_summary"), "en")
    assert "Host unreachable, since 2026-11-25 12:00 (Asia/Jerusalem) (already notified)" in summary
    # one sensor / maintenance / flapping / severity
    one = payload("incident_problem", listed=[Member(12, 7, "Ping", "ping", "grouped", T0, 1,
                                                     "down", T0)])  # fmt: skip
    assert templates.subject(one, "he").endswith("core-sw (חיישן אחד)")
    assert templates.subject(one, "en").endswith("core-sw (1 sensor)")
    p2 = {**p, "after_maintenance": True, "after_flapping": True}
    assert templates.subject(p2, "en") == (
        "[NetworkMonitor] DEVICE PROBABLY DOWN (after maintenance) (after flapping): "
        "core-sw (3 sensors)"
    )
    assert templates.subject(p2, "he") == (
        "[NetworkMonitor] ההתקן כנראה מושבת (לאחר תחזוקה) (לאחר ריפרוף): core-sw (3 חיישנים)"
    )
    tok = templates.SUBJECT_SEVERITY.set(True)
    try:
        p3 = {**p, "severity": "critical"}
        assert templates.subject(p3, "en").startswith("[NetworkMonitor] [Critical] DEVICE PROBABLY")
        assert templates.subject(p3, "he").startswith("[NetworkMonitor] [קריטית] ההתקן כנראה")
    finally:
        templates.SUBJECT_SEVERITY.reset(tok)


def _many(n: int) -> dict[str, object]:
    t = datetime(2026, 11, 25, 10, 0, tzinfo=UTC)
    members = [
        Member(
            12,
            100 + i,
            f"Gi1/0/{i}" + "x" * 60,
            "snmp_interface",
            "grouped",
            t,
            None,
            "down",
            t + timedelta(seconds=i),
        )  # fmt: skip
        for i in range(n)
    ]
    sensors = {
        m.sensor_id: {
            "id": m.sensor_id,
            "name": m.sensor_name,
            "type": m.sensor_type,
            "status": "down",
            "enabled": True,
            "sort_order": i,
            "status_message": "ifOperStatus down " + "y" * 80,
            "ack_at": None,
            "severity": None,
        }  # fmt: skip
        for i, m in enumerate(members)
    }
    return payload("incident_problem", listed=members, sensors=sensors)


def test_75_telegram_list_cap_and_truncation() -> None:
    p = _many(48)  # "a switch with 48 ports down"
    tg = templates.telegram_text(p, "en", "HTML")
    assert tg.count("\n• ") == 20 and "+28 more" in tg
    assert templates.telegram_text(_many(48), "he", "HTML").count("ועוד 28") == 1
    big = _many(300)
    assert big["incident"]["sensors_truncated"] == 100 and len(big["incident"]["sensors"]) == 200
    plain = templates.telegram_text(big, "en", None)
    assert len(plain) <= templates.TELEGRAM_LIMIT and plain.endswith("…")


def test_75_teams_card() -> None:
    card = teams.build_card(payload("incident_problem"), "he")["attachments"][0]["content"]
    assert card["version"] == "1.5" and card["rtl"] is True
    assert card["body"][0]["text"] == "ההתקן כנראה מושבת: core-sw (3 חיישנים)"
    en = teams.build_card(payload("incident_problem"), "en")["attachments"][0]["content"]
    assert en["version"] == "1.4" and "rtl" not in en
    assert en["body"][0]["text"] == "DEVICE PROBABLY DOWN: core-sw (3 sensors)"
    assert en["body"][0]["color"] == "Attention"
    facts = en["body"][2]["facts"]
    assert facts[0] == {"title": "Ping", "value": "DOWN — Host unreachable"}
    assert en["body"][3]["text"] == "Also in a problem on this device: CPU (WARNING)"
    assert [a["title"] for a in en["actions"]] == ["Acknowledge", "Open in NetworkMonitor"]
    rec = teams.build_card(payload("incident_recovery"), "en")["attachments"][0]["content"]
    assert rec["body"][0]["color"] == "Good"
    assert rec["body"][2]["facts"][0]["value"].startswith("UP — recovered at 12:05")
    many = teams.build_card(_many(48), "en")["attachments"][0]["content"]
    sensor_facts = many["body"][2]["facts"]
    assert len(sensor_facts) == 26 and sensor_facts[-1]["title"] == "+23 more"


# ------------------------------------------------------------------ 55 (labels)
def _individual(flap: bool) -> dict[str, object]:
    ev = {"id": 991, "time": "2026-11-25T10:00:00Z", "sensor_id": 7, "old_status": "up",
          "new_status": "down", "message": "Host unreachable"}  # fmt: skip
    return individual_payload(
        ev,
        {"id": 7, "name": "Ping", "type": "ping"},
        {"id": 3, "name": "core-sw", "host": "10.0.0.2"},
        {"id": 1, "name": "Default"},
        {"id": 2, "name": "All down"},
        None,
        stage="problem",
        problem_since="2026-11-25T10:00:00Z",
        after_flapping=flap,
    )


def test_55_after_flapping_label_on_individual_messages() -> None:
    p = _individual(True)
    assert templates.subject(p, "en") == "[NetworkMonitor] DOWN (after flapping): core-sw / Ping"
    assert templates.subject(p, "he") == "[NetworkMonitor] תקלה (לאחר ריפרוף): core-sw / Ping"
    assert "Status: DOWN (after flapping)\n" in templates.text_body(p, "en")
    assert "(לאחר ריפרוף)" in templates.html_body(p, "he")
    tg = templates.telegram_text(p, "en", "HTML")
    assert tg.startswith("<b>[NetworkMonitor] DOWN (after flapping): core-sw / Ping</b>")
    title = teams.build_card(p, "en")["attachments"][0]["content"]["body"][0]["text"]
    assert title == "DOWN (after flapping): core-sw / Ping"  # Teams already had it
    # without the flag: unchanged (main's goldens: test_alert_grouping test_01)
    assert "(after flapping)" not in templates.subject(_individual(False), "en")
