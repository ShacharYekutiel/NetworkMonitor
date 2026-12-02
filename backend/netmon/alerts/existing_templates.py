"""[existing] Texts of the "already in a problem" summary (`event: "rule.existing_problems"`):
email subject / text / HTML, Telegram, Teams card, en / he (docs/alert-existing-problems.md
"Message texts"). Pure functions of the payload."""

from __future__ import annotations

import html
from typing import Any

from netmon.alerts import templates

L: dict[str, dict[str, str]] = {
    "en": {
        "tag": "ALREADY IN A PROBLEM",
        "sensors": "{n} sensors",
        "sensor1": "1 sensor",
        "devices": "{n} devices",
        "device1": "1 device",
        "subject": '{tag}: {sensors} on {devices} (rule "{rule}")',
        "headline": "{sensors} on {devices} are already in a problem state",
        "headline1": "{sensors} on {devices} is already in a problem state",
        "explain": (
            'The alert rule "{rule}" was created or enabled while these problems already existed. '
            "No individual messages or recovery messages are sent for them; new failures are "
            "notified as usual."
        ),
        "by_status": "By status",
        "of_these": "Of these",
        "acked": "{n} acknowledged",
        "maint": "{n} in maintenance",
        "devices_title": "Devices with the most problems",
        "more": "+{n} more devices",
        "rule": "Rule",
        "requested_by": "Requested by",
        "time": "Time",
        "device": "Device",
        "col_sensors": "Sensors",
        "link": "Open the list in NetworkMonitor",
        "teams_link": "Open in NetworkMonitor",
    },
    "he": {
        "tag": "כבר בתקלה",
        "sensors": "{n} חיישנים",
        "sensor1": "חיישן אחד",
        "devices": "{n} התקנים",
        "device1": "התקן אחד",
        "subject": '{tag}: {sensors} ב-{devices} (כלל "{rule}")',
        "headline": "{sensors} ב-{devices} כבר נמצאים בתקלה",
        "headline1": "{sensors} ב-{devices} כבר נמצא בתקלה",
        "explain": (
            'כלל ההתראה "{rule}" נוצר או הופעל כשהתקלות האלה כבר היו קיימות. לא יישלחו עליהן '
            "הודעות נפרדות או הודעות חזרה לתקינות; תקלות חדשות יודיעו כרגיל."
        ),
        "by_status": "לפי סטטוס",
        "of_these": "מתוכם",
        "acked": "{n} אושר טיפול",
        "maint": "{n} בתחזוקה",
        "devices_title": "ההתקנים עם הכי הרבה תקלות",
        "more": "ועוד {n} התקנים",
        "rule": "כלל",
        "requested_by": "לבקשת",
        "time": "זמן",
        "device": "התקן",
        "col_sensors": "חיישנים",
        "link": "פתיחת הרשימה ב-NetworkMonitor",
        "teams_link": "פתיחה ב-NetworkMonitor",
    },
}
TELEGRAM_DEVICES = 20
TEAMS_FACTS = 20


def _lang(lang: str) -> str:
    return lang if lang in L else "en"


def _ep(p: dict[str, Any]) -> dict[str, Any]:
    return p.get("existing_problems") or {}


def _st(status: str, lang: str) -> str:
    return templates.STATUS_NAMES[lang].get(status, status)


def _count(n: int, key: str, lang: str) -> str:
    lb = L[lang]
    if n == 1:
        return lb[f"{key}1"]
    return lb[f"{key}s"].format(n=n)


def _rule(p: dict[str, Any]) -> str:
    return str((p.get("rule") or {}).get("name") or "")


def subject(p: dict[str, Any], lang: str) -> str:
    lang = _lang(lang)
    ep, lb = _ep(p), L[lang]
    return "[NetworkMonitor] " + lb["subject"].format(
        tag=lb["tag"],
        sensors=_count(int(ep.get("sensor_count") or 0), "sensor", lang),
        devices=_count(int(ep.get("device_count") or 0), "device", lang),
        rule=_rule(p),
    )


def headline(p: dict[str, Any], lang: str) -> str:
    lang = _lang(lang)
    ep, lb = _ep(p), L[lang]
    n = int(ep.get("sensor_count") or 0)
    return lb["headline1" if n == 1 else "headline"].format(
        sensors=_count(n, "sensor", lang),
        devices=_count(int(ep.get("device_count") or 0), "device", lang),
    )


def explanation(p: dict[str, Any], lang: str) -> str:
    return L[_lang(lang)]["explain"].format(rule=_rule(p))


def by_status(p: dict[str, Any], lang: str) -> str:
    lang = _lang(lang)
    ep = _ep(p)
    parts = [
        f"{int(ep.get(s) or 0)} {_st(s, lang)}" for s in ("down", "warning") if int(ep.get(s) or 0)
    ]
    return ", ".join(parts)


def held(p: dict[str, Any], lang: str) -> str | None:
    lang = _lang(lang)
    ep, lb = _ep(p), L[lang]
    parts = []
    if int(ep.get("acknowledged") or 0):
        parts.append(lb["acked"].format(n=int(ep["acknowledged"])))
    if int(ep.get("in_maintenance") or 0):
        parts.append(lb["maint"].format(n=int(ep["in_maintenance"])))
    return ", ".join(parts) or None


def _device_counts(d: dict[str, Any], lang: str) -> str:
    st = [f"{int(d.get(s) or 0)} {_st(s, lang)}" for s in ("down", "warning") if int(d.get(s) or 0)]
    return f"{_count(int(d.get('sensor_count') or 0), 'sensor', lang)}: {', '.join(st)}"


def device_line(d: dict[str, Any], lang: str) -> str:
    lang = _lang(lang)
    host = f" ({d['host']})" if d.get("host") else ""
    return f"{d.get('name')}{host} — {_device_counts(d, lang)}"


def _more(p: dict[str, Any], lang: str) -> str | None:
    n = int(_ep(p).get("devices_truncated") or 0)
    return L[_lang(lang)]["more"].format(n=n) if n > 0 else None


def _facts(p: dict[str, Any], lang: str) -> list[tuple[str, str]]:
    """The labelled lines before the device list: by status and (when non-zero) the held."""
    lang = _lang(lang)
    lb = L[lang]
    out = [(lb["by_status"], by_status(p, lang))]
    h = held(p, lang)
    if h:
        out.append((lb["of_these"], h))
    return out


def _footer(p: dict[str, Any], lang: str) -> list[tuple[str, str]]:
    lang = _lang(lang)
    lb = L[lang]
    return [
        (lb["rule"], _rule(p)),
        (lb["requested_by"], str(_ep(p).get("requested_by") or "")),
        (lb["time"], templates.format_local(p.get("time"))),
    ]


def text_body(p: dict[str, Any], lang: str) -> str:
    lang = _lang(lang)
    lb = L[lang]
    lines = [headline(p, lang), explanation(p, lang)]
    lines += [f"{k}: {v}" for k, v in _facts(p, lang)]
    devs = list(_ep(p).get("devices") or [])
    if devs:
        lines.append(f"{lb['devices_title']}:")
        lines += [f"- {device_line(d, lang)}" for d in devs]
        more = _more(p, lang)
        if more:
            lines.append(more)
    lines += [f"{k}: {v}" for k, v in _footer(p, lang)]
    if p.get("url"):
        lines.append(f"{lb['link']}: {p['url']}")
    return "\n".join(lines) + "\n"


def html_body(p: dict[str, Any], lang: str) -> str:
    lang = _lang(lang)
    lb = L[lang]
    e = html.escape
    direction = "rtl" if lang == "he" else "ltr"
    head = f"<h2>{e(headline(p, lang))}</h2><p>{e(explanation(p, lang))}</p>"
    facts = "".join(
        f'<tr><th style="text-align:start;padding:4px 12px">{e(k)}</th>'
        f'<td style="padding:4px 12px">{e(v)}</td></tr>'
        for k, v in [*_facts(p, lang), *_footer(p, lang)]
    )
    th = 'style="text-align:start;padding:4px 12px"'
    td = 'style="padding:4px 12px"'
    rows = "".join(
        f"<tr><td {td}>{e(str(d.get('name')))}"
        + (f" ({e(str(d['host']))})" if d.get("host") else "")
        + f"</td><td {td}>{int(d.get('sensor_count') or 0)}</td>"
        f"<td {td}>{int(d.get('down') or 0)}</td><td {td}>{int(d.get('warning') or 0)}</td></tr>"
        for d in _ep(p).get("devices") or []
    )
    table = ""
    if rows:
        table = (
            f"<h3>{e(lb['devices_title'])}</h3><table><tr><th {th}>{e(lb['device'])}</th>"
            f"<th {th}>{e(lb['col_sensors'])}</th><th {th}>{e(_st('down', lang))}</th>"
            f"<th {th}>{e(_st('warning', lang))}</th></tr>{rows}</table>"
        )
        more = _more(p, lang)
        if more:
            table += f"<p>{e(more)}</p>"
    link = ""
    if p.get("url"):
        link = f'<p><a href="{e(p["url"])}">{e(lb["link"])}</a></p>'
    return (
        f'<!doctype html><html lang="{lang}" dir="{direction}"><body '
        f'style="font-family:sans-serif">{head}<table>{facts}</table>{table}{link}</body></html>'
    )


def telegram_text(p: dict[str, Any], lang: str, parse_mode: str | None) -> str:
    lang = _lang(lang)
    lb = L[lang]
    subj = subject(p, lang)
    if parse_mode != "HTML":
        return templates.truncate_telegram(f"{subj}\n\n" + text_body(p, lang).rstrip("\n"))

    def esc(v: Any) -> str:
        return html.escape(str(v), quote=False)

    lines = [f"<b>{esc(subj)}</b>", esc(headline(p, lang)), esc(explanation(p, lang))]
    lines += [f"<b>{esc(k)}:</b> {esc(v)}" for k, v in _facts(p, lang)]
    devs = list(_ep(p).get("devices") or [])[:TELEGRAM_DEVICES]
    if devs:
        lines.append(f"<b>{esc(lb['devices_title'])}:</b>")
        lines += [f"• {esc(device_line(d, lang))}" for d in devs]
        more = _more(p, lang)
        if more:
            lines.append(esc(more))
    lines.append(f"<b>{esc(lb['rule'])}:</b> {esc(_rule(p))}")
    if p.get("url"):
        url = html.escape(p["url"], quote=True)
        lines.append(f'<a href="{url}">{esc(lb["link"])}</a>')
    return templates.truncate_telegram("\n".join(lines))


def teams_card(p: dict[str, Any], lang: str) -> dict[str, Any]:
    from netmon.alerts import teams

    lang = _lang(lang)
    lb = L[lang]
    facts1 = [{"title": k, "value": v} for k, v in [*_facts(p, lang), *_footer(p, lang)]]
    devs = list(_ep(p).get("devices") or [])
    facts2 = [
        {"title": str(d.get("name")), "value": _device_counts(d, lang)} for d in devs[:TEAMS_FACTS]
    ]
    more = _more(p, lang)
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
    color = "Attention" if int(_ep(p).get("down") or 0) else "Warning"
    body: list[dict[str, Any]] = [
        {
            "type": "TextBlock",
            "text": subject(p, lang).removeprefix("[NetworkMonitor] "),
            "weight": "Bolder",
            "size": "Medium",
            "color": color,
            "wrap": True,
        },
        {"type": "TextBlock", "text": headline(p, lang), "wrap": True},
        {"type": "TextBlock", "text": explanation(p, lang), "wrap": True, "isSubtle": True},
        {"type": "FactSet", "facts": facts1},
    ]
    if facts2:
        body.append({"type": "TextBlock", "text": lb["devices_title"], "weight": "Bolder"})
        body.append({"type": "FactSet", "facts": facts2})
    card["body"] = body
    if p.get("url"):
        card["actions"] = [{"type": "Action.OpenUrl", "title": lb["teams_link"], "url": p["url"]}]
    return teams._wrap(card)  # noqa: SLF001
