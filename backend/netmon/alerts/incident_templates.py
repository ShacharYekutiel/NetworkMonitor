"""[grouping] Texts of device incident messages (`event: "device.incident"`): email subject /
text / HTML, Telegram (HTML and plain) and the Microsoft Teams card, en / he
(alert-grouping.md § Message templates). Individual messages are rendered by
`netmon.alerts.templates` / `netmon.alerts.teams` as before."""

from __future__ import annotations

import html
from typing import Any

from netmon.alerts import templates

TELEGRAM_LINES = 20
TEAMS_FACTS = 25

L = {
    "en": {
        "probably_down": "Device probably down",
        "multiple_problems": "Multiple problems",
        "tag_probably_down": "DEVICE PROBABLY DOWN",
        "tag_multiple_problems": "MULTIPLE PROBLEMS",
        "tag_summary": "SUMMARY",
        "tag_update": "UPDATE",
        "tag_escalation": "ESCALATION",
        "tag_reminder": "REMINDER",
        "tag_partial": "PARTIALLY RECOVERED",
        "tag_recovered": "DEVICE RECOVERED",
        "head_update": "UPDATE",
        "head_escalation": "ESCALATION",
        "head_reminder": "REMINDER",
        "head_partial": "Partially recovered",
        "head_recovered": "Device recovered",
        "after_maintenance": " (after maintenance)",
        "after_flapping": " (after flapping)",
        "sensors_n": "{n} sensors",
        "sensors_1": "1 sensor",
        "in_problem": "{n} sensors of this device are in a problem",
        "in_problem_1": "1 sensor of this device is in a problem",
        "no_longer_ping": "The device no longer answers at all ({ping} is down).",
        "no_longer_all": "The device no longer answers at all (every sensor is down).",
        "partial_count": "{f} of {n} sensors still failing",
        "partial_subject": "{f} of {n} sensors still failing",
        "all_recovered": "All {n} sensors recovered",
        "reachable_again": "The device is reachable again.",
        "still_failing": "Still failing",
        "recovered": "Recovered",
        "also": "Also in a problem on this device",
        "already": "already notified",
        "acked": "acknowledged",
        "since": "since",
        "recovered_at": "recovered at",
        "rules": "Rules",
        "incident": "Incident",
        "sensors": "Sensors",
        "sensor": "Sensor",
        "status": "Status",
        "message": "Message",
        "situation": "Situation",
        "device": "Device",
        "group": "Group",
        "problem_since": "Problem since",
        "time": "Time",
        "link": "Open in NetworkMonitor",
        "more": "+{n} more",
        "since_col": "Since",
        "recovered_col": "Recovered at",
    },
    "he": {
        "probably_down": "ההתקן כנראה מושבת",
        "multiple_problems": "מספר תקלות",
        "tag_probably_down": "ההתקן כנראה מושבת",
        "tag_multiple_problems": "מספר תקלות",
        "tag_summary": "סיכום",
        "tag_update": "עדכון",
        "tag_escalation": "הסלמה",
        "tag_reminder": "תזכורת",
        "tag_partial": "התאוששות חלקית",
        "tag_recovered": "ההתקן חזר לתקינות",
        "head_update": "עדכון",
        "head_escalation": "הסלמה",
        "head_reminder": "תזכורת",
        "head_partial": "התאוששות חלקית",
        "head_recovered": "ההתקן חזר לתקינות",
        "after_maintenance": " (לאחר תחזוקה)",
        "after_flapping": " (לאחר ריפרוף)",
        "sensors_n": "{n} חיישנים",
        "sensors_1": "חיישן אחד",
        "in_problem": "{n} חיישנים של ההתקן בתקלה",
        "in_problem_1": "חיישן אחד של ההתקן בתקלה",
        "no_longer_ping": "ההתקן כבר לא עונה כלל ({ping} בתקלה).",
        "no_longer_all": "ההתקן כבר לא עונה כלל (כל החיישנים בתקלה).",
        "partial_count": "{f} מתוך {n} חיישנים עדיין בתקלה",
        "partial_subject": "{f} מתוך {n} חיישנים עדיין בתקלה",
        "all_recovered": "כל {n} החיישנים חזרו לתקינות",
        "reachable_again": "ההתקן נגיש שוב.",
        "still_failing": "עדיין בתקלה",
        "recovered": "חזרו לתקינות",
        "also": "תקלות נוספות בהתקן",
        "already": "נשלחה הודעה קודם",
        "acked": "אושר טיפול",
        "since": "מאז",
        "recovered_at": "חזר לתקינות ב-",
        "rules": "כללים",
        "incident": "אירוע",
        "sensors": "חיישנים",
        "sensor": "חיישן",
        "status": "סטטוס",
        "message": "הודעה",
        "situation": "מצב",
        "device": "התקן",
        "group": "קבוצה",
        "problem_since": "בעיה מאז",
        "time": "זמן",
        "link": "פתיחה ב-NetworkMonitor",
        "more": "ועוד {n}",
        "since_col": "מאז",
        "recovered_col": "חזר לתקינות ב-",
    },
}


def _lang(lang: str) -> str:
    return lang if lang in L else "en"


def _inc(p: dict[str, Any]) -> dict[str, Any]:
    return p.get("incident") or {}


def _status(value: str | None, lang: str) -> str:
    if not value:
        return ""
    return templates.STATUS_NAMES[lang].get(value, value)


def _count(n: int, lang: str) -> str:
    return L[lang]["sensors_1"] if n == 1 else L[lang]["sensors_n"].format(n=n)


def _kind(p: dict[str, Any]) -> str:
    k = _inc(p).get("kind") or "multiple_problems"
    return k if k in ("probably_down", "multiple_problems") else "multiple_problems"


def _hhmm(value: str | None) -> str:
    full = templates.format_local(value)
    # "YYYY-MM-DD HH:MM (Zone)" -> "HH:MM"
    parts = full.split(" ")
    return parts[1] if len(parts) >= 2 else full


def _still(p: dict[str, Any], s: dict[str, Any]) -> bool:
    """Still failing: on the recovery stages exactly the listed members without
    `recovered_at` (the payload's `failing_count`); otherwise by their current status."""
    if p.get("stage") in ("incident_partial_recovery", "incident_recovery"):
        return s.get("recovered_at") is None
    return s.get("status") in ("down", "warning")


def _failing(p: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in _inc(p).get("sensors") or [] if _still(p, s)]


def _recovered(p: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in _inc(p).get("sensors") or [] if not _still(p, s)]


def subject(p: dict[str, Any], lang: str) -> str:
    lang = _lang(lang)
    lb = L[lang]
    stage = p.get("stage")
    inc = _inc(p)
    n = int(inc.get("sensor_count") or 0)
    if stage == "incident_partial_recovery":
        tag = lb["tag_partial"]
        count = lb["partial_subject"].format(f=int(inc.get("failing_count") or 0), n=n)
    elif stage == "incident_recovery":
        tag = lb["tag_recovered"]
        count = _count(n, lang)
    else:
        kind_tag = lb[f"tag_{_kind(p)}"]
        prefix = {
            "incident_summary": lb["tag_summary"],
            "incident_update": lb["tag_update"],
            "incident_escalation": lb["tag_escalation"],
            "incident_reminder": lb["tag_reminder"],
        }.get(str(stage))
        tag = f"{prefix} {kind_tag}" if prefix else kind_tag
        count = _count(n, lang)
    suffix = ""
    if p.get("after_maintenance"):
        suffix += lb["after_maintenance"]
    if p.get("after_flapping"):
        suffix += lb["after_flapping"]
    sev = p.get("severity") if templates.SUBJECT_SEVERITY.get() else None
    level = f"[{templates.severity_name(sev, lang)}] " if sev else ""
    device = (p.get("device") or {}).get("name", "?")
    return f"[NetworkMonitor] {level}{tag}{suffix}: {device} ({count})"


def _device_line(p: dict[str, Any]) -> str:
    d = p.get("device") or {}
    host = d.get("host")
    return f"{d.get('name', '?')} ({host})" if host else str(d.get("name", "?"))


def headline(p: dict[str, Any], lang: str) -> str:
    lb = L[_lang(lang)]
    stage = p.get("stage")
    dev = _device_line(p)
    kind_text = lb[_kind(p)]
    if stage == "incident_partial_recovery":
        return f"{lb['head_partial']}: {dev}"
    if stage == "incident_recovery":
        return f"{lb['head_recovered']}: {dev}"
    head = {
        "incident_update": lb["head_update"],
        "incident_escalation": lb["head_escalation"],
        "incident_reminder": lb["head_reminder"],
    }.get(str(stage))
    if head:
        return f"{head} — {kind_text}: {dev}"
    return f"{kind_text}: {dev}"


def no_longer_line(p: dict[str, Any], lang: str) -> str:
    lb = L[_lang(lang)]
    inc = _inc(p)
    pings = [
        s
        for s in [*(inc.get("sensors") or []), *(inc.get("other_problems") or [])]
        if s.get("type") == "ping" and s.get("status") == "down"
    ]
    if pings:
        return lb["no_longer_ping"].format(ping=pings[0]["name"])
    return lb["no_longer_all"]


def situation(p: dict[str, Any], lang: str) -> str:
    lb = L[_lang(lang)]
    stage = p.get("stage")
    inc = _inc(p)
    n = int(inc.get("sensor_count") or 0)
    if stage == "incident_update":
        return no_longer_line(p, lang)
    if stage == "incident_partial_recovery":
        return lb["partial_count"].format(f=int(inc.get("failing_count") or 0), n=n)
    if stage == "incident_recovery":
        return lb["all_recovered"].format(n=n)
    return lb["in_problem_1"] if n == 1 else lb["in_problem"].format(n=n)


def _marks(s: dict[str, Any], p: dict[str, Any], lang: str) -> str:
    lb = L[_lang(lang)]
    out = ""
    if s.get("already_notified") and p.get("stage") == "incident_summary":
        out += f" ({lb['already']})"
    if s.get("acknowledged") and p.get("stage") in (
        "incident_summary",
        "incident_update",
        "incident_partial_recovery",
        "incident_recovery",
    ):
        out += f" ({lb['acked']})"
    return out


def _item_text(s: dict[str, Any], p: dict[str, Any], lang: str) -> str:
    lb = L[_lang(lang)]
    if s.get("status") in ("down", "warning"):
        parts = [_status(s.get("status"), lang)]
        if s.get("message"):
            parts.append(str(s["message"]))
        parts.append(f"{lb['since']} {templates.format_local(s.get('problem_since'))}")
        body = ", ".join(parts)
    else:
        at = s.get("recovered_at")
        rec = lb["recovered_at"]
        sep = "" if rec.endswith("-") else " "
        body = f"{_status(s.get('status') or 'up', lang)}" + (
            f", {rec}{sep}{_hhmm(at)}" if at else ""
        )
    return f"- {s.get('name')} ({s.get('type')}): {body}{_marks(s, p, lang)}"


def _more(p: dict[str, Any], shown: int, lang: str) -> str | None:
    inc = _inc(p)
    total = len(inc.get("sensors") or []) + int(inc.get("sensors_truncated") or 0)
    extra = total - shown
    return L[_lang(lang)]["more"].format(n=extra) if extra > 0 else None


def _also(p: dict[str, Any], lang: str) -> str | None:
    other = _inc(p).get("other_problems") or []
    if not other:
        return None
    return ", ".join(f"{o['name']} ({_status(o.get('status'), lang)})" for o in other)


def _rules(p: dict[str, Any]) -> str:
    return ", ".join(str(r["name"]) for r in _inc(p).get("rules") or [])


def _sections(p: dict[str, Any], lang: str) -> list[tuple[str | None, list[dict[str, Any]]]]:
    """(heading, sensors) blocks of the body: partial = still failing + recovered."""
    lb = L[_lang(lang)]
    sensors = list(_inc(p).get("sensors") or [])
    if p.get("stage") == "incident_partial_recovery":
        return [(lb["still_failing"], _failing(p)), (lb["recovered"], _recovered(p))]
    if p.get("stage") == "incident_recovery":
        return [(None, sensors)]
    return [(None, sensors)]


def text_body(p: dict[str, Any], lang: str) -> str:
    lang = _lang(lang)
    lb = L[lang]
    inc = _inc(p)
    lines = [headline(p, lang)]
    group = (p.get("group") or {}).get("name")
    if group:
        lines.append(f"{lb['group']}: {group}")
    stage = p.get("stage")
    if stage == "incident_update":
        lines.append(no_longer_line(p, lang))
        n = int(inc.get("sensor_count") or 0)
        lines.append((lb["in_problem_1"] if n == 1 else lb["in_problem"].format(n=n)) + ":")
    elif stage == "incident_partial_recovery":
        if inc.get("reachable_again"):
            lines.append(lb["reachable_again"])
        lines.append(situation(p, lang))
    else:
        lines.append(situation(p, lang) + ":")
    shown = 0
    for heading, items in _sections(p, lang):
        if heading:
            lines.append(f"{heading}:")
        for s in items:
            lines.append(_item_text(s, p, lang))
            shown += 1
    more = _more(p, shown, lang)
    if more:
        lines.append(more)
    also = _also(p, lang)
    if also:
        lines.append(f"{lb['also']}: {also}")
    lines.append(f"{lb['problem_since']}: {templates.format_local(p.get('problem_since'))}")
    lines.append(f"{lb['time']}: {p.get('time') or ''}")
    if _rules(p):
        lines.append(f"{lb['rules']}: {_rules(p)}")
    lines.append(f"{lb['incident']}: #{inc.get('id')}")
    if p.get("url"):
        lines.append(f"{lb['link']}: {p['url']}")
    if p.get("ack_url"):
        lines.append(f"{templates.ACK_LABEL[lang]}: {p['ack_url']}")
    return "\n".join(lines) + "\n"


def html_body(p: dict[str, Any], lang: str) -> str:
    lang = _lang(lang)
    lb = L[lang]
    inc = _inc(p)
    e = html.escape
    direction = "rtl" if lang == "he" else "ltr"
    facts = [
        (lb["device"], _device_line(p)),
        (lb["group"], (p.get("group") or {}).get("name") or ""),
        (lb["situation"], situation(p, lang)),
        (lb["problem_since"], templates.format_local(p.get("problem_since"))),
        (lb["time"], p.get("time") or ""),
        (lb["rules"], _rules(p)),
        (lb["incident"], f"#{inc.get('id')}"),
    ]
    th = 'style="text-align:start;padding:4px 12px"'
    td = 'style="padding:4px 12px"'
    rows = "".join(f"<tr><th {th}>{e(k)}</th><td {td}>{e(str(v))}</td></tr>" for k, v in facts)
    head = f"<h3>{e(headline(p, lang))}</h3>"
    if p.get("stage") == "incident_update":
        head += f"<p>{e(no_longer_line(p, lang))}</p>"
    if p.get("stage") == "incident_partial_recovery" and inc.get("reachable_again"):
        head += f"<p>{e(lb['reachable_again'])}</p>"
    tables = ""
    for heading, items in _sections(p, lang):
        recov = p.get("stage") == "incident_recovery" or heading == lb["recovered"]
        title = heading or (lb["recovered"] if recov else lb["sensors"])
        last = lb["recovered_col"] if recov else lb["since_col"]
        body = "".join(
            f"<tr><td {td}>{e(str(s.get('name')))}{e(_marks(s, p, lang))}</td>"
            f"<td {td}>{e(_status(s.get('status'), lang))}</td>"
            f"<td {td}>{e(str(s.get('message') or ''))}</td>"
            f"<td {td}>{e(templates.format_local(s.get('recovered_at' if recov else 'problem_since')))}</td></tr>"  # noqa: E501
            for s in items
        )
        tables += (
            f"<h4>{e(title)}</h4><table><tr><th {th}>{e(lb['sensor'])}</th>"
            f"<th {th}>{e(lb['status'])}</th><th {th}>{e(lb['message'])}</th>"
            f"<th {th}>{e(last)}</th></tr>{body}</table>"
        )
    shown = sum(len(items) for _, items in _sections(p, lang))
    more = _more(p, shown, lang)
    if more:
        tables += f"<p>{e(more)}</p>"
    also = _also(p, lang)
    if also:
        tables += f"<p>{e(lb['also'])}: {e(also)}</p>"
    link = ""
    if p.get("ack_url"):
        ack = e(p["ack_url"])
        link += (
            f'<p><a href="{ack}" style="display:inline-block;padding:8px 16px;'
            "background:#2563eb;color:#ffffff;text-decoration:none;border-radius:4px;"
            f'font-weight:bold">{e(templates.ACK_LABEL[lang])}</a></p>'
        )
    if p.get("url"):
        link += f'<p><a href="{e(p["url"])}">{e(lb["link"])}</a></p>'
    return (
        f'<!doctype html><html lang="{lang}" dir="{direction}"><body '
        f'style="font-family:sans-serif">{head}<table>{rows}</table>{tables}{link}</body></html>'
    )


def telegram_text(p: dict[str, Any], lang: str, parse_mode: str | None) -> str:
    lang = _lang(lang)
    lb = L[lang]
    subj = subject(p, lang)
    if parse_mode != "HTML":
        return templates.truncate_telegram(f"{subj}\n\n" + text_body(p, lang).rstrip("\n"))

    def esc(v: Any) -> str:
        return html.escape(str(v), quote=False)

    inc = _inc(p)
    lines = [f"<b>{esc(subj)}</b>", f"<b>{esc(lb['device'])}:</b> {esc(_device_line(p))}"]
    group = (p.get("group") or {}).get("name")
    if group:
        lines.append(f"<b>{esc(lb['group'])}:</b> {esc(group)}")
    stage = p.get("stage")
    if stage == "incident_update":
        lines.append(esc(no_longer_line(p, lang)))
        n = int(inc.get("sensor_count") or 0)
        lines.append(esc((lb["in_problem_1"] if n == 1 else lb["in_problem"].format(n=n)) + ":"))
    elif stage == "incident_partial_recovery":
        if inc.get("reachable_again"):
            lines.append(esc(lb["reachable_again"]))
        lines.append(esc(situation(p, lang)))
    else:
        lines.append(esc(situation(p, lang) + ":"))
    shown = 0
    for heading, items in _sections(p, lang):
        if heading:
            lines.append(f"<b>{esc(heading)}:</b>")
        for s in items:
            if shown >= TELEGRAM_LINES:
                break
            if s.get("status") in ("down", "warning"):
                parts = [str(s.get("name")), _status(s.get("status"), lang)]
                if s.get("message"):
                    parts.append(str(s["message"]))
            else:
                parts = [str(s.get("name")), _status(s.get("status") or "up", lang)]
                if s.get("recovered_at"):
                    rec = lb["recovered_at"]
                    sep = "" if rec.endswith("-") else " "
                    parts.append(f"{rec}{sep}{_hhmm(s['recovered_at'])}")
            lines.append("• " + esc(" — ".join(parts) + _marks(s, p, lang)))
            shown += 1
    more = _more(p, shown, lang)
    if more:
        lines.append(esc(more))
    also = _also(p, lang)
    if also:
        lines.append(f"<b>{esc(lb['also'])}:</b> {esc(also)}")
    lines.append(
        f"<b>{esc(lb['problem_since'])}:</b> {esc(templates.format_local(p.get('problem_since')))}"
    )
    if _rules(p):
        lines.append(f"<b>{esc(lb['rules'])}:</b> {esc(_rules(p))}")
    if p.get("url"):
        url = html.escape(p["url"], quote=True)
        lines.append(f'<a href="{url}">{esc(lb["link"])}</a>')
    return templates.truncate_telegram("\n".join(lines))


# ------------------------------------------------------------------ Teams
def _color(p: dict[str, Any]) -> str:
    stage = p.get("stage")
    if stage == "incident_recovery":
        return "Good"
    if stage in ("incident_escalation", "incident_reminder", "incident_partial_recovery"):
        return "Warning"
    if any(s.get("status") == "down" for s in _failing(p)):
        return "Attention"
    return "Warning"


def teams_card(p: dict[str, Any], lang: str) -> dict[str, Any]:
    from netmon.alerts import teams

    lang = _lang(lang)
    lb = L[lang]
    inc = _inc(p)
    title = subject(p, lang).removeprefix("[NetworkMonitor] ")
    facts1 = [
        {"title": lb["device"], "value": _device_line(p)},
        {"title": lb["group"], "value": str((p.get("group") or {}).get("name") or "")},
        {"title": lb["situation"], "value": situation(p, lang)},
        {
            "title": lb["since"].capitalize() if lang == "en" else lb["since"],
            "value": templates.format_local(p.get("problem_since")),
        },
        {"title": lb["rules"], "value": _rules(p)},
        {"title": lb["incident"], "value": f"#{inc.get('id')}"},
    ]
    facts2: list[dict[str, str]] = []
    items = [s for _, xs in _sections(p, lang) for s in xs]
    for s in items[:TEAMS_FACTS]:
        if s.get("status") in ("down", "warning"):
            v = _status(s.get("status"), lang)
            if s.get("message"):
                v += f" — {s['message']}"
        else:
            v = _status(s.get("status") or "up", lang)
            if s.get("recovered_at"):
                v += f" — {lb['recovered_at']}{'' if lb['recovered_at'].endswith('-') else ' '}"
                v += _hhmm(s["recovered_at"])
        facts2.append({"title": str(s.get("name")) + _marks(s, p, lang), "value": v})
    more = _more(p, min(len(items), TEAMS_FACTS), lang)
    if more:
        facts2.append({"title": more, "value": ""})
    card: dict[str, Any] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.5" if lang == "he" else "1.4",
        "msteams": {"width": "Full"},
    }
    if lang == "he":
        card["rtl"] = True
    body: list[dict[str, Any]] = [
        {
            "type": "TextBlock",
            "text": title,
            "weight": "Bolder",
            "size": "Medium",
            "color": _color(p),
            "wrap": True,
        },
        {"type": "FactSet", "facts": facts1},
    ]
    if facts2:
        body.append({"type": "FactSet", "facts": facts2})
    also = _also(p, lang)
    if also:
        body.append({"type": "TextBlock", "text": f"{lb['also']}: {also}", "wrap": True})
    card["body"] = body
    actions: list[dict[str, Any]] = []
    if p.get("ack_url"):
        actions.append(
            {
                "type": "Action.OpenUrl",
                "title": teams.TEXTS[lang]["acknowledge"],
                "url": p["ack_url"],
            }
        )
    if p.get("url"):
        actions.append({"type": "Action.OpenUrl", "title": lb["link"], "url": p["url"]})
    if actions:
        card["actions"] = actions
    return teams._wrap(card)  # noqa: SLF001
