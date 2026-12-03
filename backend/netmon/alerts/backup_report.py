"""[backup-report] One report per configuration backup run (`event: "config_backup.run_report"`):
the payload (also the generic webhook body) and its texts for email (subject / text / HTML),
Telegram and Teams, en / he. Pure functions (data-model "[backup-report]")."""

from __future__ import annotations

import html
from datetime import datetime
from typing import Any

from netmon.services.serialize import iso

EVENT = "config_backup.run_report"
STAGES = ("backup_run_report", "backup_run_recovery")
LIST_CAP = 200  # devices listed in the payload
NAMES_PER_REASON = 20  # device names per reason line in the texts ("and N more")
TELEGRAM_NAMES = 15
TEAMS_REASONS = 15

REASON_CODES = (
    "auth_failed",
    "connect_timeout",
    "connect_refused",
    "host_key_changed",
    "prompt_timeout",
    "command_error",
    "too_large",
    "no_credentials",
    "no_driver",
    "internal",
    "cancelled",
)
REASONS: dict[str, dict[str, str]] = {
    "en": {
        "auth_failed": "Authentication failed",
        "connect_timeout": "No answer from the device",
        "connect_refused": "Connection refused",
        "host_key_changed": "Host key changed",
        "prompt_timeout": "The device stopped answering during the backup",
        "command_error": "The device rejected a backup command",
        "too_large": "The configuration is too large",
        "no_credentials": "No SSH credentials",
        "no_driver": "No backup driver for this device type",
        "internal": "Internal error",
        "cancelled": "Cancelled",
        "other": "Other error",
    },
    "he": {
        "auth_failed": "האימות נכשל",
        "connect_timeout": "אין מענה מההתקן",
        "connect_refused": "החיבור נדחה",
        "host_key_changed": "מפתח המארח השתנה",
        "prompt_timeout": "ההתקן הפסיק לענות במהלך הגיבוי",
        "command_error": "ההתקן דחה פקודת גיבוי",
        "too_large": "התצורה גדולה מדי",
        "no_credentials": "אין פרטי התחברות SSH",
        "no_driver": "אין מנהל גיבוי לסוג ההתקן",
        "internal": "שגיאה פנימית",
        "cancelled": "בוטל",
        "other": "שגיאה אחרת",
    },
}
L: dict[str, dict[str, str]] = {
    "en": {
        "tag_failed": "BACKUP FAILED",
        "tag_ok": "BACKUP OK AGAIN",
        "failed": "Configuration backup failed on {n} of {total} devices",
        "ok": "Configuration backup is OK again on {n} devices",
        "more": "and {n} more",
        "rule": "Rule",
        "run": "Run",
        "kind_schedule": "scheduled",
        "kind_manual": "manual",
        "devices": "Devices",
        "link": "Open the configuration backups in NetworkMonitor",
        "teams_link": "Open in NetworkMonitor",
        "subject_failed": '{tag}: {n} of {total} devices (rule "{rule}")',
        "subject_ok": '{tag}: {n} devices (rule "{rule}")',
    },
    "he": {
        "tag_failed": "גיבוי נכשל",
        "tag_ok": "הגיבוי תקין שוב",
        "failed": "גיבוי התצורה נכשל ב-{n} מתוך {total} התקנים",
        "ok": "גיבוי התצורה תקין שוב ב-{n} התקנים",
        "more": "ועוד {n}",
        "rule": "כלל",
        "run": "ריצה",
        "kind_schedule": "מתוזמנת",
        "kind_manual": "ידנית",
        "devices": "התקנים",
        "link": "פתיחת גיבויי התצורה ב-NetworkMonitor",
        "teams_link": "פתיחה ב-NetworkMonitor",
        "subject_failed": '{tag}: {n} מתוך {total} התקנים (כלל "{rule}")',
        "subject_ok": '{tag}: {n} התקנים (כלל "{rule}")',
    },
}


def _lang(lang: str) -> str:
    return lang if lang in L else "en"


def reason_text(code: str | None, lang: str = "en") -> str:
    t = REASONS[_lang(lang)]
    return t.get(str(code or ""), t["other"])


def build_payload(
    items: list[tuple[Any, dict[str, Any]]],
    *,
    stage: str,
    run: dict[str, Any] | None,
    status: dict[int, tuple[str | None, str | None]],
    rule: tuple[int, str],
    public_base_url: str | None,
    now: datetime,
    sev_on: bool,
) -> dict[str, Any]:
    """`items`: (alert_state row, its individual payload) of one (run, rule, stage, channel);
    `status`: device id -> (last_error code, last_message) of config_backup_status."""
    from netmon.services.severity import RANK

    failed = stage == "backup_run_report"
    devices: list[dict[str, Any]] = []
    for r, _p in sorted(items, key=lambda x: (str(x[0].dname).lower(), int(x[0].device_id))):
        code, msg = status.get(int(r.device_id), (None, None)) if failed else (None, None)
        if failed and code is None:
            code = "other"
        devices.append(
            {
                "id": int(r.device_id),
                "name": str(r.dname),
                "sensor_id": int(r.sensor_id),
                "status": str(r.status) if failed else "up",
                "reason": code,
                "message": (msg or "")[:300] if failed else "",
                **({"severity": r.sensor_severity} if sev_on and failed else {}),
            }
        )
    reasons: dict[str, list[dict[str, Any]]] = {}
    for d in devices:
        if d["reason"]:
            reasons.setdefault(d["reason"], []).append(d)
    by_reason = [
        {
            "code": code,
            "text": reason_text(code),
            "count": len(ds),
            "devices": [{"id": d["id"], "name": d["name"]} for d in ds[:LIST_CAP]],
        }
        for code, ds in sorted(reasons.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    ]
    n = len(devices)
    run = run or {}
    # the run's attempted devices once it ended (a run ended by a restart: its device count)
    attempted = int(run.get("attempted") or 0) if run.get("ended_at") else 0
    attempted = max(attempted or int(run.get("device_count") or 0), n)
    url = None
    if public_base_url:
        base = str(public_base_url).rstrip("/")
        url = f"{base}/config-backups" + ("?result=failed" if failed else "")
    worst = "up"
    if failed:
        worst = "down" if any(d["status"] == "down" for d in devices) else "warning"
    out: dict[str, Any] = {
        "event": EVENT,
        "stage": stage,
        "after_maintenance": False,
        "after_flapping": False,
        "problem_since": None,
        "event_id": None,
        "time": iso(now),
        "old_status": None,
        "new_status": worst,
        "message": (
            f"Configuration backup failed on {n} of {attempted} devices"
            if failed
            else f"Configuration backup is OK again on {n} devices"
        ),
        "sensor": None,
        "device": None,
        "group": None,
        "rule": {"id": int(rule[0]), "name": str(rule[1])},
        "url": url,
        "ack_url": None,
        "run": {
            "id": run.get("id"),
            "kind": run.get("kind"),
            "started_at": iso(run.get("started_at")),
            "ended_at": iso(run.get("ended_at")),
            "attempted": attempted,
            "failed": int(run.get("failed") or 0),
        },
        "count": n,
        "reasons": by_reason,
        "devices": devices[:LIST_CAP],
        "devices_truncated": max(0, n - LIST_CAP),
    }
    if sev_on:
        levels = [d.get("severity") for d in devices if d.get("severity")]
        out["severity"] = max(levels, key=lambda v: RANK.get(v, 0)) if levels else None
    return out


# ------------------------------------------------------------------ texts
def _failed(p: dict[str, Any]) -> bool:
    return p.get("stage") == "backup_run_report"


def headline(p: dict[str, Any], lang: str) -> str:
    lb = L[_lang(lang)]
    n = int(p.get("count") or 0)
    if _failed(p):
        return lb["failed"].format(n=n, total=int((p.get("run") or {}).get("attempted") or n))
    return lb["ok"].format(n=n)


def subject(p: dict[str, Any], lang: str) -> str:
    lang = _lang(lang)
    lb = L[lang]
    n = int(p.get("count") or 0)
    rule = str((p.get("rule") or {}).get("name") or "")
    if _failed(p):
        total = int((p.get("run") or {}).get("attempted") or n)
        s = lb["subject_failed"].format(tag=lb["tag_failed"], n=n, total=total, rule=rule)
    else:
        s = lb["subject_ok"].format(tag=lb["tag_ok"], n=n, rule=rule)
    return "[NetworkMonitor] " + s


def _names(devs: list[dict[str, Any]], count: int, cap: int, lang: str) -> str:
    shown = [str(d["name"]) for d in devs[:cap]]
    rest = count - len(shown)
    out = ", ".join(shown)
    if rest > 0:
        out += " " + L[_lang(lang)]["more"].format(n=rest)
    return out


def lines(p: dict[str, Any], lang: str, cap: int = NAMES_PER_REASON) -> list[str]:
    """The body lines after the headline: one per reason (failures) or the device list."""
    lang = _lang(lang)
    if _failed(p):
        return [
            f"{reason_text(r['code'], lang)} ({int(r['count'])}): "
            + _names(r["devices"], int(r["count"]), cap, lang)
            for r in p.get("reasons") or []
        ]
    devs = list(p.get("devices") or [])
    n = int(p.get("count") or len(devs))
    return [f"{L[lang]['devices']}: " + _names(devs, n, cap, lang)]


def _footer(p: dict[str, Any], lang: str) -> list[tuple[str, str]]:
    lb = L[_lang(lang)]
    run = p.get("run") or {}
    kind = lb.get(f"kind_{run.get('kind')}", str(run.get("kind") or ""))
    out = [(lb["rule"], str((p.get("rule") or {}).get("name") or ""))]
    if run.get("id") is not None:
        out.append((lb["run"], f"#{run['id']} ({kind})"))
    return out


def text_body(p: dict[str, Any], lang: str) -> str:
    lang = _lang(lang)
    out = [headline(p, lang), *lines(p, lang), ""]
    out += [f"{k}: {v}" for k, v in _footer(p, lang)]
    if p.get("url"):
        out.append(f"{L[lang]['link']}: {p['url']}")
    return "\n".join(out) + "\n"


def html_body(p: dict[str, Any], lang: str) -> str:
    lang = _lang(lang)
    e = html.escape
    direction = "rtl" if lang == "he" else "ltr"
    items = "".join(f"<li>{e(x)}</li>" for x in lines(p, lang))
    facts = "".join(
        f'<tr><th style="text-align:start;padding:4px 12px">{e(k)}</th>'
        f'<td style="padding:4px 12px">{e(v)}</td></tr>'
        for k, v in _footer(p, lang)
    )
    link = ""
    if p.get("url"):
        link = f'<p><a href="{e(p["url"])}">{e(L[lang]["link"])}</a></p>'
    return (
        f'<!doctype html><html lang="{lang}" dir="{direction}"><body style="font-family:'
        f'sans-serif"><h2>{e(headline(p, lang))}</h2><ul>{items}</ul><table>{facts}</table>'
        f"{link}</body></html>"
    )


def telegram_text(p: dict[str, Any], lang: str, parse_mode: str | None) -> str:
    from netmon.alerts import templates

    lang = _lang(lang)
    if parse_mode != "HTML":
        body = [subject(p, lang), "", headline(p, lang), *lines(p, lang, TELEGRAM_NAMES)]
        if p.get("url"):
            body.append(str(p["url"]))
        return templates.truncate_telegram("\n".join(body))

    def esc(v: Any) -> str:
        return html.escape(str(v), quote=False)

    out = [f"<b>{esc(subject(p, lang))}</b>", esc(headline(p, lang))]
    out += [f"• {esc(x)}" for x in lines(p, lang, TELEGRAM_NAMES)]
    out += [f"<b>{esc(k)}:</b> {esc(v)}" for k, v in _footer(p, lang)]
    if p.get("url"):
        out.append(f'<a href="{html.escape(p["url"], quote=True)}">{esc(L[lang]["link"])}</a>')
    return templates.truncate_telegram("\n".join(out))


def teams_card(p: dict[str, Any], lang: str) -> dict[str, Any]:
    from netmon.alerts import teams

    lang = _lang(lang)
    lb = L[lang]
    card: dict[str, Any] = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.5" if lang == "he" else "1.4",
        "msteams": {"width": "Full"},
    }
    if lang == "he":
        card["rtl"] = True
    failed = _failed(p)
    color = ("Attention" if p.get("new_status") == "down" else "Warning") if failed else "Good"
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
    ]
    reasons = list(p.get("reasons") or []) if failed else []
    if failed:
        facts = [
            {
                "title": f"{reason_text(r['code'], lang)} ({int(r['count'])})",
                "value": _names(r["devices"], int(r["count"]), NAMES_PER_REASON, lang),
            }
            for r in reasons[:TEAMS_REASONS]
        ]
    else:
        facts = [{"title": lb["devices"], "value": lines(p, lang)[0].split(": ", 1)[-1]}]
    body.append({"type": "FactSet", "facts": facts})
    body.append(
        {"type": "FactSet", "facts": [{"title": k, "value": v} for k, v in _footer(p, lang)]}
    )
    card["body"] = body
    if p.get("url"):
        card["actions"] = [{"type": "Action.OpenUrl", "title": lb["teams_link"], "url": p["url"]}]
    return teams._wrap(card)  # noqa: SLF001
