"""[win-preview] en / he of the bind preview's server-written texts (api.md `BindingPreview`):
`warnings` → `warnings_l10n` (aligned item by item, as `DashboardImportPreview.warnings_l10n`)
and a query's `message` → `queries[].message_l10n`.

The English lines stay what they were (`warnings: string[]`, `message`) for older clients; the
l10n is read back from them here (the `textfamily` pattern of `event_texts.py`), so the writers
in the per-source preview blocks (vSphere, ONTAP, Windows, cluster, SQL Server, Exchange) keep
their English and need no change. Values — versions, set names, counts, setting keys, a remote
error text — are data: inserted as they are, except a set's id (its Hebrew name from the
snapshot) and a block's own `{en, he}` detail (`about_error` / `org_error` / `seed_error`
`message_l10n`), whose Hebrew is used when the English detail is that text. A line no template
matches (a remote message, an older wording) → `None`: the client shows the English line."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from netmon.infra.textfamily import COUNT, Family, L10n, Slot, table

TIME_LIMIT_HE = "זמן התצוגה המקדימה הסתיים"

WARNINGS: dict[str, dict[str, str]] = {
    # bindings/preview.py
    "no_probe": {
        "en": "The template has no version probe: the product version is not detected.",
        "he": "לתבנית אין בדיקת גרסה: גרסת המוצר אינה מזוהה.",
    },
    "no_version": {
        "en": "The product version could not be detected.",
        "he": "לא ניתן לזהות את גרסת המוצר.",
    },
    "best_effort": {
        "en": "Version {version} is outside the vendor-supported versions of this template: "
        "best effort.",
        "he": "הגרסה {version} מחוץ לגרסאות שהיצרן תומך בהן בתבנית הזו: במאמץ סביר.",
    },
    "newer": {
        "en": "Version {version} is newer than this template: queries that fail are marked "
        '"not supported on this version yet".',
        "he": "הגרסה {version} חדשה מהתבנית הזו: שאילתות שנכשלות מסומנות "
        '"עדיין לא נתמך בגרסה הזו".',
    },
    "set_clamped": {
        "en": "Set {set}: at most {max} instances (setting infra_set_max_instances; the template "
        "allows {allowed}).",
        "he": "{set}: לכל היותר {max} פריטים (ההגדרה infra_set_max_instances; התבנית מאפשרת "
        "{allowed}).",
    },
    "set_capped": {
        "en": "Set {set}: {count} matching instances above the limit of {max} are kept as rows "
        "without sensors.",
        "he": "{set}: {count} פריטים תואמים מעבר למגבלה של {max} נשמרים כשורות בטבלה, ללא חיישנים.",
    },
    # the per-source blocks (vsphere_bind, storage/bind, servers/bind, sql/store)
    "privileges_failed": {
        "en": "The privileges could not be checked: {detail}",
        "he": "לא ניתן לבדוק את ההרשאות: {detail}",
    },
    "privileges_time": {
        "en": "The privileges were not checked: the preview's time limit was reached.",
        "he": "ההרשאות לא נבדקו: " + TIME_LIMIT_HE + ".",
    },
    "inventory_failed": {
        "en": "The inventory could not be read: {detail}",
        "he": "לא ניתן לקרוא את המלאי: {detail}",
    },
    "ontap_failed": {
        "en": "The ONTAP cluster could not be read: {detail}",
        "he": "לא ניתן לקרוא את אשכול ה-ONTAP: {detail}",
    },
    "windows_failed": {
        "en": "The Windows server could not be read: {detail}",
        "he": "לא ניתן לקרוא את שרת ה-Windows: {detail}",
    },
    "services_failed": {
        "en": "The list of services could not be read.",
        "he": "לא ניתן לקרוא את רשימת השירותים.",
    },
    "services_denied": {
        "en": "The list of services could not be read: access denied (the Service Control "
        "Manager; read-access guide, section 3.1).",
        "he": "לא ניתן לקרוא את רשימת השירותים: הגישה נדחתה (מנהל השירותים, Service Control "
        "Manager; מדריך הרשאות הקריאה, סעיף 3.1).",
    },
    "cluster_failed": {
        "en": "The cluster could not be read through the seed: {detail}",
        "he": "לא ניתן לקרוא את האשכול דרך צומת ההתחלה: {detail}",
    },
    # servers/cluster_bind.py (owner's DAG preview: read-only cluster access)
    "cluster_class_denied": {
        "en": "The cluster's own properties (MSCluster_Cluster) are not readable with read-only "
        "cluster access, as expected: the cluster's FQDN and functional level are not shown and "
        "the quorum type is derived from the witness resource. Monitoring does not need them.",
        "he": "המאפיינים של האשכול עצמו (MSCluster_Cluster) אינם קריאים בגישת קריאה לאשכול, "
        "כצפוי: ה-FQDN של האשכול והרמה הפונקציונלית אינם מוצגים, וסוג הקוורום נגזר ממשאב "
        "ה-Witness. הניטור אינו צריך אותם.",
    },
    "clussvc_hidden": {
        "en": "The cluster service (ClusSvc) is not listed for this account on the seed, although "
        "the node is a cluster member: Windows lists a service only when its own security "
        "descriptor lets the account read it. On every node, merge the read entry "
        "(A;;CCLCRC;;;<account SID>) into ClusSvc's descriptor (sc.exe sdshow ClusSvc, then "
        "sc.exe sdset ClusSvc; read-access guide, section 8; never the SCM entry: on a service "
        "RP and WP start and stop it); until then the cluster service is not monitored.",
        "he": "שירות האשכול (ClusSvc) אינו מופיע לחשבון הזה בצומת ההתחלה, אף שהצומת חבר באשכול: "
        "Windows מציג שירות רק כשמתאר האבטחה של השירות עצמו מתיר לחשבון לקרוא אותו. בכל צומת, "
        "ממזגים את רשומת הקריאה (A;;CCLCRC;;;<SID של החשבון>) לתוך המתאר של ClusSvc ‏(sc.exe "
        "sdshow ClusSvc, ואחר כך sc.exe sdset ClusSvc; מדריך הרשאות הקריאה, סעיף 8; לעולם לא "
        "את רשומת ה-SCM: בשירות RP ו-WP מפעילים ועוצרים אותו); עד אז שירות האשכול אינו מנוטר.",
    },
    "sql_failed": {
        "en": "The SQL Server instance could not be read: {detail}",
        "he": "לא ניתן לקרוא את מופע ה-SQL Server: {detail}",
    },
    "azure_sql": {
        "en": "Azure SQL is not in scope: the instance is read best effort",
        "he": "Azure SQL אינו בתחום התמיכה: המופע נקרא במאמץ סביר",
    },
    "exchange_failed": {
        "en": "The Exchange organisation could not be read: {detail}",
        "he": "לא ניתן לקרוא את ארגון ה-Exchange: {detail}",
    },
    # api/bindings.py: an item's note (`<query>: <note>`, resolve.item_warnings)
    "item_not_encrypted": {
        "en": "{query}: not encrypted: plain HTTP (no credentials are sent)",
        "he": "{query}: לא מוצפן: HTTP רגיל (לא נשלחים פרטי התחברות)",
    },
}

QUERY_MESSAGES: dict[str, dict[str, str]] = {
    "timeout": {"en": "timed out after {seconds} s", "he": "לא נענה תוך {seconds} שניות"},
    "not_run": {
        "en": "not run: the preview's {seconds} s limit was reached",
        "he": "לא הורץ: מגבלת {seconds} השניות של התצוגה המקדימה הסתיימה",
    },
    "unsupported_unknown": {  # first: "an unknown version" is not a version
        "en": "not supported on an unknown version",
        "he": "לא נתמך בגרסה לא ידועה",
    },
    "unsupported": {"en": "not supported on {version}", "he": "לא נתמך ב-{version}"},
    # kinds/event_log.py (a status note of an ok query)
    "log_cleared": {
        "en": "the {log} log was cleared or wrapped since the last collection; read again from "
        "the look-back",
        "he": "היומן {log} נוקה או התמלא מחדש מאז האיסוף הקודם; נקרא שוב מתחילת חלון הזמן",
    },
    # winrm/run.py: properties an older Windows version lacks
    "not_on_version": {"en": "not on this version: {names}", "he": "לא קיים בגרסה הזו: {names}"},
}

_NUMBER = Slot(r"\d+(?:\.\d+)?", None, "30")


def _set_names(snapshot: Mapping[str, Any] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for s in (snapshot or {}).get("instance_sets") or []:
        name = s.get("name")
        he = name.get("he") or name.get("en") if isinstance(name, Mapping) else None
        out[str(s["id"])] = str(he or s["id"])
    return out


def _details(blocks: Iterable[Mapping[str, Any] | None]) -> dict[str, str]:
    """English → Hebrew of the blocks' own error texts (`about_error`, `org_error`,
    `seed_error`: `{message_l10n: {en, he}}`)."""
    out: dict[str, str] = {}
    for b in blocks:
        for key in ("about_error", "org_error", "seed_error"):
            err = (b or {}).get(key)
            texts = err.get("message_l10n") if isinstance(err, Mapping) else None
            if isinstance(texts, Mapping) and texts.get("en") and texts.get("he"):
                out[str(texts["en"])] = str(texts["he"])
    return out


def warnings_family(
    snapshot: Mapping[str, Any] | None = None,
    blocks: Iterable[Mapping[str, Any] | None] = (),
) -> Family:
    names = _set_names(snapshot)
    details = _details(blocks)
    return Family(
        WARNINGS,
        {
            "set": table(names) if names else Slot(r"[A-Za-z0-9_.-]+"),
            "count": COUNT,
            "max": COUNT,
            "allowed": COUNT,
            "version": Slot(r"\S+"),
            # a remote / library text is data; the block's own error text has its Hebrew
            "detail": Slot(r".+", lambda v: details.get(v, v)),
            "query": Slot(r"[A-Za-z0-9_.-]+"),
        },
    )


QUERY_FAMILY = Family(
    QUERY_MESSAGES,
    {
        "seconds": _NUMBER,
        "version": Slot(r".+"),
        "log": Slot(r"[A-Za-z0-9 ._-]+"),
        "names": Slot(r".+"),
    },
)


def warnings_l10n(
    warnings: list[Any],
    snapshot: Mapping[str, Any] | None = None,
    blocks: Iterable[Mapping[str, Any] | None] = (),
) -> list[L10n | None]:
    """`BindingPreview.warnings_l10n`: one item per `warnings` item, `None` where no template
    matches (or the item is not a text, e.g. a warning code)."""
    fam = warnings_family(snapshot, blocks)
    return [fam.l10n(w) if isinstance(w, str) else None for w in warnings]


def message_l10n(message: str | None) -> L10n | None:
    """`BindingPreview.queries[].message_l10n`: the preview's own query texts in en / he;
    `None` for a message the server did not write itself (a remote or library text)."""
    if not message:
        return None
    return QUERY_FAMILY.l10n(message)
