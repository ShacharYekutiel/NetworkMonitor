"""[infra-owner] en / he texts of every infra event kind (data-model § [infra-F0] Event kinds,
§ [infra-S1] `infra_object_change`, § [infra-S2] `infra_vendor_event`).

The stored `message` stays English (every event message is English); the writers render it
from the templates here (`render(kind, key, **values)["en"]`), and `Event.message_l10n` is read
back from it at read time (`message_l10n(kind, message)`, services/serialize.py `event_out`).
Names, users, versions, counts and setting keys are data: inserted as they are, never
translated. A message no template matches (an older wording, a text cut at 4000 characters, a
vendor's own event text, a collection error the server did not write) → None: the client shows
the stored English.

Kinds: `infra_object_change` (inventory/changes.py), `infra_sync` (instance sets, vSphere host
and promotion rules, SQL AGs, cluster nodes, Exchange / SharePoint members),
`infra_collection` (collector/writer.py), `infra_binding_version` (bindings/service.py),
`infra_vendor_event` (the "N more events" summary; a vendor's own event is its record, kept
as it is) and `infra_attr_change` (sets/attrs.py, its own table)."""

from __future__ import annotations

import re
from functools import cache
from itertools import product
from typing import Any

from netmon.infra.textfamily import COUNT, Family, L10n, Slot, table

# ------------------------------------------------------------------ infra_object_change
TYPE_HE = {
    "VM": "מכונה וירטואלית",
    "Host": "מארח",
    "Cluster": "אשכול",
    "Datastore": "מאגר נתונים",
    "Datacenter": "מרכז נתונים",
    "Folder": "תיקייה",
    "Resource pool": "מאגר משאבים",
}
POWER_HE = {"powered on": "פועל", "powered off": "כבוי", "suspended": "מושהה"}
POWER_OTHER_HE = {"standby": "המתנה", "unknown": "לא ידוע"}
CONNECTION_HE = {"connected": "מחובר", "disconnected": "מנותק", "not responding": "לא מגיב"}
CONDITION_STATE_HE = {"down": "תקלה", "warning": "אזהרה"}

# what changed (the part after the object's label), en / he
_WHAT: dict[str, tuple[str, str]] = {
    "power_detail": ("{power} ({pdetail})", "מצב ההפעלה: {power} ({pdetail})"),
    "power": ("{power}", "מצב ההפעלה: {power}"),
    "power_other_detail": ("power {pstate} ({pdetail})", "מצב ההפעלה: {pstate} ({pdetail})"),
    "power_other": ("power {pstate}", "מצב ההפעלה: {pstate}"),
    "maintenance_in": ("in maintenance mode", "במצב תחזוקה"),
    "maintenance_out": ("out of maintenance mode", "לא במצב תחזוקה"),
    "host": ("on host {host}", "במארח {host}"),
    "connection": ("{conn}", "מצב החיבור: {conn}"),
    "condition_cleared": ("{cond} cleared", "{cond}: הסתיים"),
    "condition_detail": ("{cond} {cstate} ({cdetail})", "{cond}: {cstate} ({cdetail})"),
    "condition": ("{cond} {cstate}", "{cond}: {cstate}"),
    "other": ("{field} {old} → {new}", "{field}: היה {old}, כעת {new}"),  # not a tracked field
}
# the sentence around it (collapse rule: IT-X15 wording, as `infra_attr_change`)
_AROUND: dict[str, tuple[str, str]] = {
    "opening": (
        "{type} {name}: changing often: {count} changes in the last hour, now {what}; "
        "further changes are summarised",
        "{type} {name}: משתנה לעתים קרובות: {count} שינויים בשעה האחרונה, כעת {what}; "
        "שינויים נוספים יסוכמו",
    ),
    "repeated": (
        "{type} {name}: changed {count} times in the last hour, now {what}",
        "{type} {name}: {count} שינויים בשעה האחרונה, כעת {what}",
    ),
    "single": ("{type} {name}: {what}", "{type} {name}: {what}"),
}
OBJECT_CHANGE_TEMPLATES: dict[str, dict[str, str]] = {
    "moved": {"en": "{type} {name} moved to host {host}", "he": "{type} {name}: כעת במארח {host}"},
    **{
        f"{a}.{w}": {
            "en": _AROUND[a][0].replace("{what}", _WHAT[w][0]),
            "he": _AROUND[a][1].replace("{what}", _WHAT[w][1]),
        }
        for a, w in product(_AROUND, _WHAT)
    },
}


def _poweroff_he(v: str) -> str | None:
    t = _poweroff().l10n(v)
    return t["he"] if t else None


def _condition_detail_he(v: str) -> str | None:
    t = _poweroff().l10n(v) or _condition_details().l10n(v)
    return t["he"] if t else None


@cache
def _poweroff() -> Family:
    from netmon.infra.vsphere.poweroff import DETAIL_L10N

    # the fixed texts first: "powered off by a user" is `user_unnamed`, not a user "a user"
    fixed = sorted(DETAIL_L10N, key=lambda k: "{" in DETAIL_L10N[k]["en"])
    return Family({k: DETAIL_L10N[k] for k in fixed}, {"user": Slot(r".+", None, "ops1")})


@cache
def _condition_details() -> Family:
    from netmon.infra.vsphere.conditions import DETAILS

    return Family(DETAILS, {"days": COUNT, "pct": Slot(r"[\d.]+", None, "93.5")})


@cache
def _object_change() -> Family:
    from netmon.infra.vsphere.conditions import NAMES

    return Family(
        OBJECT_CHANGE_TEMPLATES,
        {
            "type": table(TYPE_HE, "VM"),
            "name": Slot(r".+?", None, "web: 01"),
            "count": COUNT,
            "host": Slot(r".+", None, "esx3.corp"),
            "power": table(POWER_HE, "powered off"),
            "pstate": table(POWER_OTHER_HE),
            "pdetail": Slot(r".+", _poweroff_he, "powered off by VSPHERE.LOCAL\\ops1"),
            "conn": table(CONNECTION_HE),
            "cond": table({t["en"]: t["he"] for t in NAMES.values()}, "Heartbeat lost"),
            "cstate": table(CONDITION_STATE_HE, "down"),
            "cdetail": Slot(r".+", _condition_detail_he, "oldest snapshot 31 days"),
            "field": Slot(r"[A-Za-z_][\w:]*", None, "tags"),
            "old": Slot(r".*?", None, "a"),
            "new": Slot(r".*", None, "b"),
        },
    )


def object_change_key(field: str, new: Any, detail: str, count: int, opening: bool) -> str:
    """The template of one `infra_object_change` (inventory/changes.py `Change`)."""
    if not opening and count <= 1 and field == "host_ref":
        return "moved"
    around = "opening" if opening else "repeated" if count > 1 else "single"
    if field == "power":
        what = "power" if str(new) in ("on", "off", "suspended") else "power_other"
        if detail:  # the power-off source (set for `off`)
            what += "_detail"
    elif field == "maintenance":
        what = "maintenance_in" if new is True else "maintenance_out"
    elif field == "host_ref":
        what = "host"
    elif field == "connection":
        what = "connection"
    elif field.startswith("condition:"):
        what = "condition_cleared" if new is None else "condition_detail" if detail else "condition"
    else:
        what = "other"
    return f"{around}.{what}"


# ------------------------------------------------------------------ infra_sync
SYNC_TEMPLATES: dict[str, dict[str, str]] = {
    # SQL Server availability groups (sql/ag.py)
    "ag_gone": {
        "en": "Availability group {ag} is no longer reported by any replica (the device is kept)",
        "he": "קבוצת הזמינות {ag} כבר לא מדווחת על ידי אף רפליקה (ההתקן נשמר)",
    },
    "ag_added_one": {
        "en": "Availability group {ag} added as a device ({count} replica)",
        "he": "קבוצת הזמינות {ag} נוספה כהתקן ({count} רפליקה)",
    },
    "ag_added": {
        "en": "Availability group {ag} added as a device ({count} replicas)",
        "he": "קבוצת הזמינות {ag} נוספה כהתקן ({count} רפליקות)",
    },
    # vSphere promotion rules (inventory/rules.py)
    "rule_disabled": {
        "en": 'Promotion rule "{rule}" of vCenter {vc} was disabled: its target group was deleted',
        "he": 'כלל הקידום "{rule}" של vCenter {vc} הושבת: קבוצת היעד שלו נמחקה',
    },
    "rule_capped": {
        "en": 'Promotion rule "{rule}" of vCenter {vc}: {count} matching VMs not promoted, '
        "limit of {cap} VM devices (setting {setting})",
        "he": 'כלל הקידום "{rule}" של vCenter {vc}: {count} מכונות וירטואליות תואמות לא קודמו, '
        "המגבלה היא {cap} התקנים של מכונות וירטואליות (הגדרה {setting})",
    },
    "rule_promoted_one": {
        "en": 'Promotion rule "{rule}" promoted {count} VM of vCenter {vc}',
        "he": 'כלל הקידום "{rule}" קידם {count} מכונה וירטואלית של vCenter {vc}',
    },
    "rule_promoted": {
        "en": 'Promotion rule "{rule}" promoted {count} VMs of vCenter {vc}',
        "he": 'כלל הקידום "{rule}" קידם {count} מכונות וירטואליות של vCenter {vc}',
    },
    # ESXi hosts from a vCenter (inventory/hosts.py)
    "hosts_added_one": {
        "en": "{count} ESXi host added from vCenter {vc}",
        "he": "{count} מארח ESXi נוסף מ-vCenter {vc}",
    },
    "hosts_added": {
        "en": "{count} ESXi hosts added from vCenter {vc}",
        "he": "{count} מארחי ESXi נוספו מ-vCenter {vc}",
    },
    "hosts_capped_one": {
        "en": "{count} ESXi host of vCenter {vc} not added: limit of {cap} host devices "
        "(setting {setting})",
        "he": "{count} מארח ESXi של vCenter {vc} לא נוסף: המגבלה היא {cap} התקני מארח "
        "(הגדרה {setting})",
    },
    "hosts_capped": {
        "en": "{count} ESXi hosts of vCenter {vc} not added: limit of {cap} host devices "
        "(setting {setting})",
        "he": "{count} מארחי ESXi של vCenter {vc} לא נוספו: המגבלה היא {cap} התקני מארח "
        "(הגדרה {setting})",
    },
    # failover cluster nodes (servers/cluster.py)
    "nodes_new_one": {
        "en": "{count} new node in cluster {cluster}: {nodes} (add or link them on the cluster "
        "card)",
        "he": "{count} צומת חדש באשכול {cluster}: {nodes} (אפשר להוסיף או לקשר אותו בכרטיס האשכול)",
    },
    "nodes_new": {
        "en": "{count} new nodes in cluster {cluster}: {nodes} (add or link them on the cluster "
        "card)",
        "he": "{count} צמתים חדשים באשכול {cluster}: {nodes} (אפשר להוסיף או לקשר אותם בכרטיס "
        "האשכול)",
    },
    # Exchange organisation members (exchange/org.py `notice_text`)
    "exchange_new": {
        "en": "New Exchange server in organisation {org}: {server} (add or link it on the "
        "organisation card)",
        "he": "שרת Exchange חדש בארגון {org}: {server} (אפשר להוסיף או לקשר אותו בכרטיס הארגון)",
    },
    "exchange_removed": {
        "en": "Exchange server {server} is no longer in organisation {org} (the device and its "
        "membership are kept)",
        "he": "שרת Exchange {server} כבר לא בארגון {org} (ההתקן והחברות שלו נשמרים)",
    },
    # SharePoint farm members (sharepoint/store.py `notice_text`)
    "sharepoint_new": {
        "en": "New SharePoint server in farm {farm}: {server} (add or link it on the farm card)",
        "he": "שרת SharePoint חדש בחווה {farm}: {server} (אפשר להוסיף או לקשר אותו בכרטיס החווה)",
    },
    "sharepoint_auto": {
        "en": "SharePoint server {server} was linked to farm {farm} automatically",
        "he": "שרת SharePoint {server} קושר לחווה {farm} באופן אוטומטי",
    },
    "sharepoint_removed": {
        "en": "SharePoint server {server} is no longer in farm {farm} (the device and its "
        "membership are kept)",
        "he": "שרת SharePoint {server} כבר לא בחווה {farm} (ההתקן והחברות שלו נשמרים)",
    },
    # [1.11 stage C, D3/H3] a discovery rule's `keep_days`: the gone objects it removed in one
    # sync (links/discovery/retention.py `message`), one event per sync
    "removed_table": {
        "en": "Template {template} on {device}: removed after {days} days gone: {count} "
        "(sensors deleted: {sensors}; their history is kept)",
        "he": "תבנית {template} ב-{device}: הוסרו אחרי {days} ימים שבהם לא נמצאו: {count} "
        "(חיישנים שנמחקו: {sensors}; ההיסטוריה שלהם נשמרת)",
    },
    "removed_interfaces": {
        "en": "Interfaces of template {template} on {device}: removed after {days} days gone: "
        "{count} (sensors deleted: {sensors}; their history is kept)",
        "he": "ממשקים של תבנית {template} ב-{device}: הוסרו אחרי {days} ימים שבהם לא נמצאו: "
        "{count} (חיישנים שנמחקו: {sensors}; ההיסטוריה שלהם נשמרת)",
    },
    "removed_set": {
        "en": "Instance set {set} on {device}: removed after {days} days gone: {count} "
        "(sensors deleted: {sensors}; their history is kept)",
        "he": "קבוצת המופעים {set} ב-{device}: הוסרו אחרי {days} ימים שבהם לא נמצאו: {count} "
        "(חיישנים שנמחקו: {sensors}; ההיסטוריה שלהם נשמרת)",
    },
}
# instance-set sync (sets/sync.py `_message`): the parts present, in this order, ", "-joined
SYNC_PARTS: dict[str, tuple[str, str]] = {
    "added": ("{added} added", "{added} נוספו"),
    "missing": ("{missing} no longer present", "{missing} כבר לא קיימים"),
    "paused": ("{paused} paused (missing for too long)", "{paused} הושהו (חסרים זמן רב מדי)"),
    "capped": (
        "{capped} not monitored (over the limit of {max})",
        "{capped} לא מנוטרים (מעבר למגבלה של {max})",
    ),
    "capped_setting": (
        "{capped} not monitored (over the limit of {max}, setting {setting})",
        "{capped} לא מנוטרים (מעבר למגבלה של {max}, הגדרה {setting})",
    ),
}
SET_SYNC = (
    "Instance sync on {device} ({set}): {parts}",
    "סנכרון מופעים ב-{device} ({set}): {parts}",
)


def set_sync_key(parts: list[str]) -> str:
    return "set_sync." + "+".join(parts)


def _set_sync_templates() -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for a, m, p, c in product((0, 1), (0, 1), (0, 1), (None, "capped", "capped_setting")):
        parts = [n for n, on in (("added", a), ("missing", m), ("paused", p)) if on]
        if c:
            parts.append(c)
        if not parts:
            continue
        out[set_sync_key(parts)] = {
            lang: SET_SYNC[i].replace("{parts}", ", ".join(SYNC_PARTS[n][i] for n in parts))
            for i, lang in enumerate(("en", "he"))
        }
    return out


@cache
def _sync() -> Family:
    return Family(
        {**SYNC_TEMPLATES, **_set_sync_templates()},
        {
            "count": COUNT,
            "cap": COUNT,
            "added": COUNT,
            "missing": COUNT,
            "paused": COUNT,
            "capped": COUNT,
            "max": COUNT,
            "days": COUNT,  # [1.11 stage C] removed_*
            "sensors": COUNT,
            "setting": Slot(r"[a-z][a-z0-9_]*", None, "infra_set_max_instances"),
            "rule": Slot(r".+?", None, "web VMs"),
            "set": Slot(r".+?", None, "Windows services"),
        },
    )


# ------------------------------------------------------------------ infra_collection
_EVERYWHERE = (
    " (this credential is paused on every device)",
    " (פרטי ההתחברות האלה מושהים בכל ההתקנים)",
)
COLLECTION_TEMPLATES: dict[str, dict[str, str]] = {
    "ok_again": {
        "en": "{source} collection on {device} works again",
        "he": "האיסוף מול {source} עובד שוב ב-{device}",
    },
    "failed": {
        "en": "{source} collection failed on {device}: {error}",
        "he": "האיסוף מול {source} נכשל ב-{device}: {error}",
    },
    "blocked": {
        "en": "{source} collection blocked on {device}: {error}",
        "he": "האיסוף מול {source} נחסם ב-{device}: {error}",
    },
    # back-off: credentials.paused_message, then " (<device>)"
    "paused_everywhere": {
        "en": "{source} authentication failed — paused {span} to avoid locking the account"
        f"{_EVERYWHERE[0]} ({{device}})",
        "he": "האימות מול {source} נכשל, ולכן האיסוף מושהה לעוד {span} כדי לא לנעול את החשבון"
        f"{_EVERYWHERE[1]} ({{device}})",
    },
    "paused": {
        "en": "{source} authentication failed — paused {span} to avoid locking the account "
        "({device})",
        "he": "האימות מול {source} נכשל, ולכן האיסוף מושהה לעוד {span} כדי לא לנעול את החשבון "
        "({device})",
    },
    "auth_failed_everywhere": {
        "en": f"{{source}} authentication failed{_EVERYWHERE[0]} ({{device}})",
        "he": f"האימות מול {{source}} נכשל{_EVERYWHERE[1]} ({{device}})",
    },
    "auth_failed": {
        "en": "{source} authentication failed ({device})",
        "he": "האימות מול {source} נכשל ({device})",
    },
}
# the error part of a failed / blocked collection: only texts the server writes itself
COLLECTION_ERRORS: dict[str, dict[str, str]] = {
    "none": {"en": "failed", "he": "ללא פרטים"},
    "vsphere_blocked_one": {
        "en": "Collection blocked: the vCenter account has more than read rights ({n} privilege) "
        "— accept the risk or use a read-only account",
        "he": "האיסוף נחסם: לחשבון ה-vCenter יש יותר מהרשאות קריאה ({n} הרשאה) — יש לאשר את "
        "הסיכון או להשתמש בחשבון לקריאה בלבד",
    },
    "vsphere_blocked": {
        "en": "Collection blocked: the vCenter account has more than read rights ({n} privileges) "
        "— accept the risk or use a read-only account",
        "he": "האיסוף נחסם: לחשבון ה-vCenter יש יותר מהרשאות קריאה ({n} הרשאות) — יש לאשר את "
        "הסיכון או להשתמש בחשבון לקריאה בלבד",
    },
    "blocked_one": {
        "en": "Collection blocked: the {system} account can change the system ({n} right beyond "
        "read) — accept the risk or use a read-only account",
        "he": "האיסוף נחסם: חשבון ה-{system} יכול לשנות את המערכת ({n} הרשאה מעבר לקריאה) — יש "
        "לאשר את הסיכון או להשתמש בחשבון לקריאה בלבד",
    },
    "blocked": {
        "en": "Collection blocked: the {system} account can change the system ({n} rights beyond "
        "read) — accept the risk or use a read-only account",
        "he": "האיסוף נחסם: חשבון ה-{system} יכול לשנות את המערכת ({n} הרשאות מעבר לקריאה) — יש "
        "לאשר את הסיכון או להשתמש בחשבון לקריאה בלבד",
    },
}
PRIVILEGE_SYSTEMS = ("vCenter", "ONTAP", "Windows", "SQL Server", "Exchange")


def span_he(span: str) -> str | None:
    """ "1.5 h" / "5 min" / "30 s" (credentials.paused_message) in Hebrew, as texts.span_he."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?) (h|min|s)", span)
    if m is None:
        return None
    n, unit = m.group(1), m.group(2)
    one, two, many = {
        "h": ("שעה", "שעתיים", "שעות"),
        "min": ("דקה", "2 דקות", "דקות"),
        "s": ("שנייה", "2 שניות", "שניות"),
    }[unit]
    return one if n == "1" else two if n == "2" else f"{n} {many}"


def _fixed_errors() -> dict[str, dict[str, str]]:
    from netmon.infra import texts

    return {
        "host_removed": dict(texts.HOST_REMOVED),
        "vsphere_no_permission": dict(texts.VSPHERE_NO_PERMISSION),
        "vsphere_not_installed": dict(texts.VSPHERE_NOT_INSTALLED),
    }


@cache
def _collection_errors() -> Family:
    return Family(
        {**COLLECTION_ERRORS, **_fixed_errors()},
        {"n": COUNT, "system": table({s: s for s in PRIVILEGE_SYSTEMS}, "SQL Server")},
    )


def _error_he(v: str) -> str | None:
    t = _collection_errors().l10n(v)
    return t["he"] if t else None


def source_labels() -> dict[str, str]:
    """The collection sources' English labels → Hebrew (protocol names stay as they are)."""
    from netmon.infra.bindings.service import SOURCE_LABELS
    from netmon.infra.texts import SOURCE_LABELS_HE

    return {en: SOURCE_LABELS_HE.get(k, en) for k, en in SOURCE_LABELS.items()}


@cache
def _collection() -> Family:
    return Family(
        COLLECTION_TEMPLATES,
        {
            "source": table(source_labels(), "WinRM"),
            "device": Slot(r".+?", None, "SRV1"),
            "span": Slot(r"\d+(?:\.\d+)? (?:h|min|s)", span_he, "1.5 h"),
            "error": Slot(r".+", _error_he, "failed"),
        },
    )


# ------------------------------------------------------------------ infra_binding_version
VERSION_TEMPLATES: dict[str, dict[str, str]] = {
    "version_switched_one": {
        "en": "{name} on {device} is now {version} (was {old}); {switched} query switched variant",
        "he": "{name} ב-{device}: כעת בגרסה {version} (קודם {old}); {switched} שאילתה עברה "
        "לחלופה אחרת",
    },
    "version_switched": {
        "en": "{name} on {device} is now {version} (was {old}); {switched} queries switched "
        "variant",
        "he": "{name} ב-{device}: כעת בגרסה {version} (קודם {old}); {switched} שאילתות עברו "
        "לחלופה אחרת",
    },
    "version": {
        "en": "{name} on {device} is now {version} (was {old})",
        "he": "{name} ב-{device}: כעת בגרסה {version} (קודם {old})",
    },
    "support_ended": {
        "en": "{name} {version} on {device} is now out of vendor support ({phase} ended {date}) "
        "— best effort",
        "he": "{name} {version} ב-{device}: כעת מחוץ לתמיכת היצרן ({phase} הסתיימה ב-{date}) — "
        "במאמץ סביר",
    },
    "support_none": {
        "en": "{name} {version} on {device} is now out of vendor support (no vendor support "
        "phase) — best effort",
        "he": "{name} {version} ב-{device}: כעת מחוץ לתמיכת היצרן (אין שלב תמיכה של היצרן) — "
        "במאמץ סביר",
    },
    "support_status": {
        "en": "{name} {version} on {device}: support status {old_status} → {status}",
        "he": "{name} {version} ב-{device}: מצב התמיכה היה {old_status}, כעת {status}",
    },
}
PHASE_HE = {  # frontend infra.he.json `support.phase`; the English as written: "_" → " "
    "full": "תמיכה מלאה",
    "general": "תמיכה כללית",
    "mainstream": "תמיכה ראשית",
    "extended": "תמיכה מורחבת",
    "technical guidance": "הנחיה טכנית",
    "limited": "תמיכה מוגבלת",
}
VERSION_STATUS_HE = {  # frontend infra.he.json `version.*`; None = never determined
    "supported": "נתמך על ידי היצרן",
    "best_effort": "מחוץ לתמיכת היצרן — במאמץ סביר",
    "newer": "חדש מהתבנית — חלקי",
    "unknown": "הגרסה לא זוהתה",
    "None": "לא נקבע",
}


def _template_name_he(v: str) -> str:
    """A template's English name → its Hebrew one (the registry); else the name as it is."""
    try:
        from netmon.templates import registry

        for t in registry.current().service_by_id.values():
            name = t.get("name")
            if isinstance(name, dict) and name.get("en") == v and name.get("he"):
                return str(name["he"])
    except Exception:  # noqa: BLE001 - no registry loaded: the name as data
        pass
    return v


def _device_he(v: str) -> str:
    m = re.fullmatch(r"device (\d+)", v)  # a binding whose device row is gone
    return f"התקן {m.group(1)}" if m else v


@cache
def _binding_version() -> Family:
    return Family(
        VERSION_TEMPLATES,
        {
            "name": Slot(r".+?", _template_name_he, "SQL Server instance"),
            "device": Slot(r".+?", _device_he, "DB1"),
            "version": Slot(r"\S+", lambda v: "לא ידועה" if v == "unknown" else v, "16.0.4135"),
            "old": Slot(r".+?", None, "16.0.1000"),
            "switched": COUNT,
            "phase": table(PHASE_HE, "mainstream"),
            "date": Slot(r"\d{4}-\d{2}-\d{2}", None, "2025-07-08"),
            "old_status": table(VERSION_STATUS_HE, "supported"),
            "status": table(VERSION_STATUS_HE, "best_effort"),
        },
    )


# ------------------------------------------------------------------ infra_vendor_event
VENDOR_TEMPLATES: dict[str, dict[str, str]] = {
    "summary": {
        "en": "{prefix}: {count} more events in this collection, not stored individually",
        "he": "{prefix}: עוד {count} אירועים באיסוף הזה, שלא נשמרו כל אחד בנפרד",
    },
}


@cache
def _vendor() -> Family:
    return Family(VENDOR_TEMPLATES, {"prefix": Slot(r"[^:]{1,16}", None, "System"), "count": COUNT})


# ------------------------------------------------------------------ registry
FAMILIES = {
    "infra_object_change": _object_change,
    "infra_sync": _sync,
    "infra_collection": _collection,
    "infra_binding_version": _binding_version,
    "infra_vendor_event": _vendor,
}
KINDS = (*FAMILIES, "infra_attr_change")


def family(kind: str) -> Family:
    return FAMILIES[kind]()


def render(kind: str, key: str, **values: Any) -> L10n:
    """`{en, he}` of one event text (the writer stores `en`)."""
    return family(kind).render(key, **values)


def message_l10n(kind: str | None, message: str | None) -> L10n | None:
    """`Event.message_l10n` of a stored event: `{en, he}` with `en` = the stored message, or None
    (not an infra kind, or a message no template matches)."""
    if kind == "infra_attr_change":
        from netmon.infra.sets.attrs import message_l10n_of

        return message_l10n_of(message or "")
    if kind not in FAMILIES:
        return None
    return family(kind).l10n(message or "")
