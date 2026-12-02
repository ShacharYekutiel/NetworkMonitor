"""[grouping] Fixed incident payloads of every stage for the template goldens (alert-grouping.md
§ Message templates: device core-sw, Ping / Port1 / HTTP failing, CPU warning, incident #12)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from netmon.alerts.incidents import Member, build_payload

T0 = datetime(2026, 11, 25, 10, 0, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 25, 10, 0, 30, tzinfo=UTC)
REC = datetime(2026, 11, 25, 10, 5, 0, tzinfo=UTC)

STAGES = (
    "incident_problem",
    "incident_summary",
    "incident_update",
    "incident_escalation",
    "incident_reminder",
    "incident_partial_recovery",
    "incident_recovery",
)


def _sensors(stage: str) -> dict[int, dict[str, Any]]:
    up = stage == "incident_recovery"
    partial = stage == "incident_partial_recovery"

    def s(i: int, name: str, typ: str, status: str, msg: str, order: int) -> dict[str, Any]:
        return {"id": i, "name": name, "type": typ, "status": status, "enabled": True,
                "sort_order": order, "status_message": msg, "ack_at": None,
                "severity": None}  # fmt: skip

    return {
        7: s(7, "Ping", "ping", "up" if up or partial else "down", "Host unreachable", 0),
        8: s(8, "CPU", "snmp_cpu", "up" if up else "warning", "", 1),
        9: s(
            9, "Port1", "snmp_interface", "up" if up or partial else "down", "ifOperStatus down", 2
        ),  # fmt: skip
        12: s(12, "HTTP", "http", "up" if up else "down", "Connection refused", 3),
    }


def payload(stage: str, **kw: Any) -> dict[str, Any]:
    members = [
        Member(12, 7, "Ping", "ping", "grouped", T0, 991, "down", T0),
        Member(12, 9, "Port1", "snmp_interface", "grouped", T0, 993, "down", T0),
        Member(12, 12, "HTTP", "http", "grouped", T0, 995, "down", T0),
    ]
    if stage in ("incident_recovery", "incident_partial_recovery"):
        for m in members:
            if stage == "incident_recovery" or m.sensor_id != 12:
                m.recovered_at = REC
    inc = SimpleNamespace(id=12, problem_since=T0, opened_at=T0, notified_at=NOW)
    kind = {
        "incident_update": "probably_down",
        "incident_reminder": "multiple_problems",
    }.get(stage, "probably_down")
    p = build_payload(
        inc=inc,
        stage=stage,
        listed=kw.pop("listed", members),
        sensors=kw.pop("sensors", _sensors(stage)),
        device={"id": 3, "name": "core-sw", "host": "10.0.0.2"},
        group={"id": 1, "name": "Default"},
        rules=[(2, "All down")],
        public_base_url="http://netmon.local:8080",
        now=NOW,
        kind=kind,
        previous_kind="multiple_problems" if stage == "incident_update" else None,
        already={7} if stage == "incident_summary" else set(),
        state_after="notified",
        sev_on=False,
        after_maintenance=False,
        after_flapping=False,
        **kw,
    )
    if stage == "incident_partial_recovery":
        p["incident"]["reachable_again"] = True
    p["ack_url"] = "http://netmon.local:8080/ack#a1.…" if stage not in (
        "incident_partial_recovery", "incident_recovery") else None  # fmt: skip
    return p


def render_all() -> dict[str, Any]:
    from netmon.alerts import teams, templates

    out: dict[str, Any] = {}
    tok = templates.DISPLAY_TZ.set("Asia/Jerusalem")
    try:
        for stage in STAGES:
            p = payload(stage)
            for lang in ("en", "he"):
                out[f"{stage}/{lang}"] = {
                    "subject": templates.subject(p, lang),
                    "text": templates.text_body(p, lang),
                    "html": templates.html_body(p, lang),
                    "tg_html": templates.telegram_text(p, lang, "HTML"),
                    "tg_plain": templates.telegram_text(p, lang, None),
                    "teams": teams.build_card(p, lang),
                }
    finally:
        templates.DISPLAY_TZ.reset(tok)
    return out
