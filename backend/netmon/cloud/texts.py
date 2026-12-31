"""[1.11 cloud fixes] E: en / he of the cloud layer's own server texts — the events of the cloud
devices (`devices.sync_account`), the flow-log sources' state changes (`aws.flowlogs.service`)
and the detail lines of the cloud connection / account Tests (`aws.testconn`,
`cloud.testacct`).

The `netmon.infra.textfamily` pattern: the writer renders the English from a template here
(`render(key, **values)["en"]`, so what is stored is one of the templates) and the reader gets
`{en, he}` back from the stored English (`message_l10n(message)`; None = not one of ours: the
client shows the stored English). `parse(message)` gives the template key and its values: a
message code with its parameters, ready to fold into a product-wide message-code mechanism.

Ids, names, addresses, account numbers, AWS action / error codes and setting keys are data:
inserted as they are in both languages, never translated."""

from __future__ import annotations

from functools import cache
from typing import Any

from netmon.infra.textfamily import COUNT, Family, L10n, Slot, table

TYPE_HE = {
    "instance": "מופע",
    "nat_gateway": "שער NAT",
    "tgw": "Transit Gateway",
    "vpn_connection": "חיבור VPN",
}
_ID = Slot(r"\S+", None, "nat-0abc")

EVENTS: dict[str, dict[str, str]] = {
    # devices.sync_account (kind `system`)
    "gone_paused": {
        "en": "Cloud {type} {id} is no longer in the inventory; its device is paused",
        "he": "{type} {id} בענן כבר לא במלאי; ההתקן שלו מושהה",
    },
    "gone_kept": {
        "en": "Cloud {type} {id} is no longer in the inventory (deleted or not found in the "
        "cloud account); its device stays active so that its sensors show it",
        "he": "{type} {id} בענן כבר לא במלאי (נמחק או לא נמצא בחשבון הענן); ההתקן שלו נשאר "
        "פעיל כדי שהחיישנים שלו יראו זאת",
    },
    "gone": {
        "en": "Cloud {type} {id} is no longer in the inventory",
        "he": "{type} {id} בענן כבר לא במלאי",
    },
    "back_paused": {
        "en": "Cloud {type} {id} is back in the inventory; its device stays paused",
        "he": "{type} {id} בענן חזר למלאי; ההתקן שלו נשאר מושהה",
    },
    "back": {
        "en": "Cloud {type} {id} is back in the inventory",
        "he": "{type} {id} בענן חזר למלאי",
    },
    # aws.flowlogs.service._transition (kind `system`)
    "flow_source_ok": {
        "en": "Flow-log source '{name}' is ok again.",
        "he": "מקור יומני הזרימה '{name}' תקין שוב.",
    },
    "flow_source_error": {
        "en": "Flow-log source '{name}' is in error (error {code}).",
        "he": "מקור יומני הזרימה '{name}' בשגיאה (שגיאה {code}).",
    },
    "flow_source_warning": {
        "en": "Flow-log source '{name}' is in warning ({reasons}).",
        "he": "מקור יומני הזרימה '{name}' באזהרה ({reasons}).",
    },
    # [1.11 F] aws.flowlogs.service.report_raw (kind `system`)
    "flow_raw_budget": {
        "en": "Flow-log source '{name}' reached its daily record budget ({budget}): {n} records "
        "were not stored for search today; the summaries are complete. Raise "
        "cloud_traffic_raw_max_records_day or set 0 for no limit.",
        "he": "מקור יומני הזרימה '{name}' הגיע למכסת הרשומות היומית שלו ({budget}): {n} רשומות "
        "לא נשמרו היום לחיפוש; הסיכומים מלאים. כדאי להגדיל את cloud_traffic_raw_max_records_day "
        "או להגדיר 0 ללא מגבלה.",
    },
    "flow_raw_error": {
        "en": "Flow-log source '{name}': {n} records could not be stored for search (database "
        "error {code}); the summaries are complete.",
        "he": "מקור יומני הזרימה '{name}': לא ניתן היה לשמור {n} רשומות לחיפוש (שגיאת מסד "
        "נתונים {code}); הסיכומים מלאים.",
    },
}

# [1.11 F] aws.flowlogs.service.limit_hit (kind `system`): one sentence around what the limit did
# (`FLOW_LIMIT_WHAT`); its message code carries that part as a code of its own
FLOW_LIMIT: dict[str, str] = {
    "en": "Flow-log source '{name}' {what}. Raise {key} ({value}).",
    "he": "מקור יומני הזרימה '{name}' {what}. כדאי להגדיל את {key} ({value}).",
}
FLOW_LIMIT_WHAT: dict[str, dict[str, str]] = {
    "vpcs": {
        "en": "sent {n} records to its unresolved exporter (too many VPCs)",
        "he": "שלח {n} רשומות למייצא הלא מזוהה שלו (יותר מדי VPC)",
    },
    "enis": {
        "en": "stored {n} ENIs without an interface (too many ENIs in a VPC)",
        "he": "שמר {n} ממשקי ENI בלי ממשק (יותר מדי ENI ב-VPC אחד)",
    },
    "keys": {
        "en": 'merged {n} records into "other" rows (too many aggregation keys)',
        "he": 'מיזג {n} רשומות לשורות "other" (יותר מדי מפתחות צבירה)',
    },
    "partitions": {
        "en": "listed only the newest {cap} of {total} partitions",
        "he": "רשם רק את {cap} המחיצות החדשות מתוך {total}",
    },
    "list_pages": {
        "en": "reached the list pages per poll; the rest is listed next poll",
        "he": "הגיע למספר דפי הרשימה לכל דגימה; השאר יירשם בדגימה הבאה",
    },
    "object_mb": {
        "en": "object {object} is larger than the limit",
        "he": "האובייקט {object} גדול מהמגבלה",
    },
    "lookback": {
        "en": "skipped {n} objects older than its lookback ({hours} h); raise the lookback or "
        "cloud_traffic_max_records_s",
        "he": "דילג על {n} אובייקטים ישנים מטווח ההסתכלות לאחור שלו ({hours} שע׳); כדאי להגדיל "
        "את טווח ההסתכלות לאחור או את cloud_traffic_max_records_s",
    },
    "decompressed_mb": {
        "en": "object {object} decompresses beyond the limit",
        "he": "האובייקט {object} נפרס מעבר למגבלה",
    },
    "cwl_pages": {
        "en": "a 10-second slice needs more pages",
        "he": "פרוסה של 10 שניות צריכה יותר דפים",
    },
    "cwl_tail": {
        "en": "dropped {n} ids from the CloudWatch Logs tail",
        "he": "השמיט {n} מזהים מהזנב של CloudWatch Logs",
    },
}

# [1.11 F] the field source of the flow-log Test's parse step (`{how} fields`)
HOW_HE = {
    "header": "מכותרת הקובץ",
    "describe": "מ-DescribeFlowLogs",
    "admin": "שהוגדרו",
    "default": "ברירת המחדל",
}

# the detail line of a successful Test step (`detail` stays English; `detail_l10n` = {en, he})
DETAILS: dict[str, dict[str, str]] = {
    # aws.testconn
    "config": {"en": "auth {auth}, region {region}", "he": "אימות {auth}, אזור {region}"},
    "identity": {"en": "account {account}, arn {arn}", "he": "חשבון {account}, arn {arn}"},
    "sts_unreachable": {
        "en": "warning: STS unreachable ({error}); not needed for direct access",
        "he": "אזהרה: אין גישה ל-STS ({error}); לא נדרש לגישה ישירה",
    },
    # parts of a credentials / hop line, joined with ", "
    "part_source": {"en": "source {v}", "he": "מקור {v}"},
    "part_expires": {"en": "expires {v}", "he": "תוקף עד {v}"},
    "part_expires_min": {"en": "expires {v} ({n} min)", "he": "תוקף עד {v} ({n} דק׳)"},
    "part_subject": {"en": "subject {v}", "he": "נושא {v}"},
    "part_role": {"en": "role {v}", "he": "תפקיד {v}"},
    "part_source_identity": {"en": "source identity {v}", "he": "זהות מקור {v}"},
    # cloud.testacct
    "account": {"en": "account {account}", "he": "חשבון {account}"},
    "regions": {"en": "{n} regions: {list}", "he": "אזורים ({n}): {list}"},
    "vpcs_answered": {"en": "DescribeVpcs answered", "he": "DescribeVpcs ענה"},
    "all_allowed": {
        "en": "all {n} inventory calls allowed",
        "he": "כל קריאות המלאי מותרות ({n})",
    },
    "some_refused": {
        "en": "warning: {n} calls refused",
        "he": "אזהרה: נדחו קריאות ({n})",
    },
    # [1.11 F] aws.flowlogs.testsrc (the flow-log source Test; failed steps keep AWS's English)
    "fl_config": {
        "en": "{destination} source in {region}",
        "he": "מקור {destination} באזור {region}",
    },
    "fl_describe_refused": {
        "en": "warning: DescribeFlowLogs was refused",
        "he": "אזהרה: DescribeFlowLogs נדחתה",
    },
    "fl_describe_failed": {
        "en": "warning: DescribeFlowLogs failed ({error})",
        "he": "אזהרה: DescribeFlowLogs נכשלה ({error})",
    },
    "fl_describe": {"en": "{n} flow logs", "he": "יומני זרימה ({n})"},
    "fl_list": {
        "en": "layout {layout}, {n} accounts, newest {newest}",
        "he": "פריסה {layout}, חשבונות ({n}), החדש ביותר {newest}",
    },
    "fl_read_bytes": {"en": "{n} bytes read", "he": "נקראו בתים ({n})"},
    "fl_filter": {"en": "{n} events", "he": "אירועים ({n})"},
    "fl_read_events": {"en": "{n} events read", "he": "נקראו אירועים ({n})"},
    "fl_parse": {
        "en": "{n} records, {errors} errors ({how} fields)",
        "he": "רשומות ({n}), שגיאות ({errors}), שדות {how}",
    },
}


@cache
def events() -> Family:
    return Family(
        EVENTS,
        {
            "type": table(TYPE_HE, "nat_gateway"),
            "id": _ID,
            "name": Slot(r".+", None, "prod flow logs"),
            "code": Slot(r"\S+", None, "AccessDenied"),
            "reasons": Slot(r".+", None, "stale, describe_failed"),
        },
    )


@cache
def details() -> Family:
    return Family(DETAILS, {"n": COUNT, "errors": COUNT, "how": table(HOW_HE, "default")})


_NAME = Slot(r".+?", None, "prod flow logs")
_ANY = Slot(r"\S+", None, "5")


@cache
def flow_limit() -> Family:
    return Family(
        {"flow_limit": FLOW_LIMIT},
        {"name": _NAME, "what": Slot(r".+", None, "a 10-second slice needs more pages"),
         "key": Slot(r"[a-z0-9_]+", None, "cloud_traffic_max_vpcs"), "value": _ANY},
    )  # fmt: skip


@cache
def flow_limit_what() -> Family:
    return Family(
        FLOW_LIMIT_WHAT,
        {"n": COUNT, "cap": COUNT, "total": COUNT, "hours": COUNT,
         "object": Slot(r"\S+", None, "AWSLogs/1/x.gz")},
    )  # fmt: skip


def flow_limit_render(name: str, key: str, value: Any, what: str, **values: Any) -> L10n:
    """[1.11 F] `{en, he}` of a flow-log limit event: `what` = a `FLOW_LIMIT_WHAT` key."""
    part = flow_limit_what().render(what, **values)
    en = FLOW_LIMIT["en"].format(name=name, what=part["en"], key=key, value=value)
    he = FLOW_LIMIT["he"].format(name=name, what=part["he"], key=key, value=value)
    return {"en": en, "he": he}


def flow_limit_parse(
    message: str | None,
) -> tuple[dict[str, str], tuple[str, dict[str, str]]] | None:
    """[1.11 F] (name / key / value, (what key, its values)) of a stored flow-log limit event."""
    got = flow_limit().parse(message or "")
    if got is None:
        return None
    outer = dict(got[1])
    inner = flow_limit_what().parse(outer.pop("what"))
    return (outer, inner) if inner is not None else None


def render(key: str, **values: Any) -> L10n:
    """`{en, he}` of an event template (`EVENTS`)."""
    return events().render(key, **values)


def message_l10n(message: str | None) -> L10n | None:
    """`{en, he}` of a stored cloud event message; None when it is not one of `EVENTS`."""
    return events().l10n(message)


def parse(message: str | None) -> tuple[str, dict[str, str]] | None:
    """(template key, values) of a stored cloud event message: its message code."""
    return events().parse(message or "")


def detail(key: str, **values: Any) -> L10n:
    """`{en, he}` of one Test detail line (`DETAILS`)."""
    return details().render(key, **values)


def join(parts: list[L10n], sep: str = ", ") -> L10n:
    """Parts of a detail line joined in each language."""
    return {"en": sep.join(p["en"] for p in parts), "he": sep.join(p["he"] for p in parts)}
