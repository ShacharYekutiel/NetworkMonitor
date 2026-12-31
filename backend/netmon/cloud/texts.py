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
    return Family(DETAILS, {"n": COUNT})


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
