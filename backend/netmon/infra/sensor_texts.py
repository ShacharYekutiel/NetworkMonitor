"""Owner's ONTAP 9.12.1P5 round, finding 8: the en / he texts of an infra sensor's status message.

The writer (`infra.collector.writer`) stores a sensor's message in English (notifications and
events use it as it is); `Sensor.status_message_l10n` (api.md) is read back from the stored
message at read time by `status_message_l10n`, as `Event.message_l10n` is (`event_texts`).
A server's detail in parentheses — "Not present on the target (HTTP 400: …)" — stays verbatim in
both languages: it is the target's own (already sanitised) text, never re-worded. A message that
is not one of these reads None (the client shows `status_message`)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Reason:
    en: str
    he: str
    detail: bool = False  # may be followed by " (<detail>)"


REASONS: dict[str, Reason] = {
    # a query's own status (writer.QUERY_PROBLEM)
    "denied": Reason("Access denied", "הגישה נדחתה", True),
    "not_present": Reason("Not present on the target", "לא קיים ביעד — ההתקן לא מציע את זה", True),
    "timeout": Reason("Timed out", "תם הזמן", True),
    "error": Reason("Query failed", "השאילתה נכשלה", True),
    "unsupported_version": Reason("not supported on {version}", "לא נתמך בגרסה {version}"),
    # the collection / the result
    "collection_failed": Reason("No data: collection failed", "אין נתונים: האיסוף נכשל", True),
    "did_not_run": Reason("No data: the query did not run", "אין נתונים: השאילתה לא רצה"),
    "no_rows": Reason("No data: the query returned no rows", "אין נתונים: השאילתה לא החזירה שורות"),
    "instance_not_in_last": Reason(
        "No data: the instance was not in the last collection",
        "אין נתונים: הפריט לא הופיע באיסוף האחרון",
    ),
    "instance_missing": Reason("Instance no longer present", "הפריט כבר לא קיים"),
    # the collection-status sensor
    "some_failed": Reason("Some queries failed: {queries}", "חלק מהשאילתות נכשלו: {queries}"),
}
# [1.11 F] the own texts of the stage E collectors (SSH, Redfish, IPMI) inside the parentheses:
# translated too (a target's own answer, e.g. a command's first output line, stays verbatim)
DETAILS: tuple[tuple[str, str], ...] = (
    ("No IPMI credentials", "אין פרטי התחברות ל-IPMI"),
    ("Collector not installed: ipmitool", "רכיב האיסוף לא מותקן: ipmitool"),
    ("the BMC refused the login", "בקר ה-BMC דחה את ההתחברות"),
    (
        "the BMC does not offer this cipher suite (choose another one)",
        "בקר ה-BMC לא מציע את חבילת ההצפנה הזאת (יש לבחור אחרת)",
    ),
    (
        "the BMC account may not run this read command",
        "לחשבון ב-BMC אין הרשאה להריץ את פקודת הקריאה הזאת",
    ),
    (
        "no RMCP+ session (a wrong user name or password, a cipher suite the BMC does not offer, "
        "IPMI over LAN off, or no answer)",
        "אין חיבור RMCP+‎ (שם משתמש או סיסמה שגויים, חבילת הצפנה שה-BMC לא מציע, IPMI over LAN "
        "כבוי, או שאין תשובה)",
    ),
    ("the BMC does not support this command", "בקר ה-BMC לא תומך בפקודה הזאת"),
    ("no answer from the BMC", "אין תשובה מבקר ה-BMC"),
    ("ipmitool failed", "ipmitool נכשל"),
    ("no answer within {seconds} s", "אין תשובה בתוך {seconds} שניות"),
    ("the answer is larger than {bytes} bytes", "התשובה גדולה מ-{bytes} בתים"),
    ("the output is larger than {bytes} bytes", "הפלט גדול מ-{bytes} בתים"),
    ("No usable SSH credentials", "אין פרטי התחברות SSH שאפשר להשתמש בהם"),
    ("No SSH key or password", "אין מפתח SSH או סיסמה"),
    (
        "The SSH host key cannot be checked here (no pin context)",
        "אי אפשר לבדוק כאן את מפתח המארח של SSH (אין מפתח מוצמד לבדיקה)",
    ),
    ("The SSH private key cannot be read", "אי אפשר לקרוא את המפתח הפרטי של SSH"),
    (
        "The SSH host key changed ({key}); accept the new key on the device page or on Config "
        "backups",
        "מפתח המארח של SSH השתנה ({key}); אפשר לאשר את המפתח החדש בדף ההתקן או בגיבויי התצורה",
    ),
    ("SSH login refused", "ההתחברות ב-SSH נדחתה"),
    ("No SSH answer from {address}", "אין תשובת SSH מ-{address}"),
    ("Connection refused by {address}", "החיבור נדחה על ידי {address}"),
    ("Cannot connect over SSH: {error}", "אי אפשר להתחבר ב-SSH: {error}"),
    ("The Redfish session is not open", "חיבור ה-Redfish לא פתוח"),
    ("the BMC refused the login (401)", "בקר ה-BMC דחה את ההתחברות (401)"),
    ("the BMC's account may not read this (403)", "לחשבון ב-BMC אין הרשאה לקרוא את זה (403)"),
    ("{path} is not on this BMC (404)", "{path} לא קיים בבקר ה-BMC הזה (404)"),
    ("{path}: not a JSON answer", "{path}: התשובה אינה JSON"),
    ("{path}: not a JSON object", "{path}: התשובה אינה אובייקט JSON"),
    ("cannot connect: {error}", "אי אפשר להתחבר: {error}"),
)


def _detail_rx(en: str) -> re.Pattern[str]:
    parts = re.split(r"\{(\w+)\}", en)
    rx = "".join(re.escape(p) if i % 2 == 0 else f"(?P<{p}>.+?)" for i, p in enumerate(parts))
    return re.compile(f"^{rx}$", re.S)


_DETAILS = [(_detail_rx(en), he) for en, he in DETAILS]


def detail_he(detail: str) -> str:
    """[1.11 F] a stage E collector's own text in Hebrew, else the detail as it is."""
    for rx, he in _DETAILS:
        m = rx.match(detail)
        if m is not None:
            return he.format(**m.groupdict())
    return detail


NEW_INSTANCE = Reason(
    "New instance, confirming at the next collection: ", "פריט חדש, יאומת באיסוף הבא: "
)


def _compile(r: Reason) -> re.Pattern[str]:
    parts = re.split(r"\{(\w+)\}", r.en)
    rx = "".join(re.escape(p) if i % 2 == 0 else f"(?P<{p}>.+?)" for i, p in enumerate(parts))
    if r.detail:
        rx += r"(?: \((?P<detail>.*)\))?"
    return re.compile(f"^{rx}$", re.S)


_PATTERNS = [(r, _compile(r)) for r in REASONS.values()]


def _he(message: str, depth: int = 0) -> str | None:
    if message.startswith(NEW_INSTANCE.en) and depth == 0:
        rest = message[len(NEW_INSTANCE.en) :]
        inner = _he(rest, 1)
        return NEW_INSTANCE.he + (inner if inner is not None else rest)
    for r, rx in _PATTERNS:
        m = rx.match(message)
        if m is None:
            continue
        g = {k: v for k, v in m.groupdict().items() if k != "detail"}
        out = r.he.format(**g)
        if m.groupdict().get("detail") is not None:
            out += f" ({detail_he(m.group('detail'))})"
        return out
    return None


def status_message_l10n(message: str | None) -> dict[str, str] | None:
    """`{en, he}` of a stored infra sensor message (`en` = the message itself), else None."""
    if not isinstance(message, str) or not message:
        return None
    he = _he(message)
    return None if he is None else {"en": message, "he": he}


def is_infra_sensor(config: Any) -> bool:
    """A binding sensor, a detached one or a collection-status sensor (data-model [infra-F0])."""
    return isinstance(config, dict) and (
        "binding_id" in config or bool(config.get("detached_snapshot"))
    )
