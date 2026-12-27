"""[infra-F0] Localised server-written texts of the collection state (`CollectionState.error_l10n`
and `credential_l10n`, api.md). Pure: computed at read time (REST and the `infra.collection`
frame) from what is stored — the error step and class, the sanitised English message (only to
tell TLS sub-cases apart) and the pause end — so the remaining pause time is current and a
language added later needs no data migration. The stored English `error` / `credential` stay
as they are for older clients; a class without a text here gives `None` (the client shows
`error`). No text holds a secret or an address: only the source label, a span of time and a
credential's display name."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

L10n = dict[str, str]

# Hebrew source labels, written to follow "מול" / "עבור" (protocol names stay as they are)
SOURCE_LABELS_HE = {
    "synthetic": "המקור הסינתטי",
    "db": "מסד הנתונים",
    "storage_api": "ממשק האחסון",
}

# markers in the stored English message (http_get / tlspin wording, httpx / ssl wording)
_PIN_MISMATCH = "does not match the pinned certificate"
_UNTRUSTED = ("certificate_verify_failed", "certificate verify failed", "is not trusted")
_REFUSED = ("connection refused", "connectionrefused", "errno 111", "winerror 10061")

# [infra-S1] architecture § IT.6.1: a collector whose library is missing from the installation
VSPHERE_NOT_INSTALLED: L10n = {
    "en": "Collector not installed: the vSphere library (pyvmomi) is missing from this "
    "installation",
    "he": "רכיב האיסוף אינו מותקן: ספריית vSphere (pyvmomi) חסרה בהתקנה הזאת",
}
NOT_INSTALLED_BY_SOURCE: dict[str, L10n] = {"vsphere": VSPHERE_NOT_INSTALLED}
# [infra-S1] owner's test round: vCenter authenticated the account but refused the login
# (`vim.fault.NoPermission` from `SessionManager.Login`: no permission on the root folder)
VSPHERE_NO_PERMISSION: L10n = {
    "en": "The account logged in but has no permission on the vCenter: assign it the Read-only "
    "role on the vCenter object (top of Hosts and Clusters, or Global Permissions) with "
    "Propagate to children",
    "he": "החשבון התחבר אבל אין לו הרשאה ב-vCenter: יש לתת לו את התפקיד Read-only על האובייקט "
    "של ה-vCenter (בראש העץ Hosts and Clusters, או ב-Global Permissions) עם Propagate to "
    "children",
}
# [infra-S1] owner's round on vCenter 7.0.3: the account logs in and reads, but sees no host and
# no VM (the role was assigned on "This object" only). Bind-preview information, never a failure.
VSPHERE_NOTHING_VISIBLE: L10n = {
    "en": "The account sees no hosts and no VMs: check that its role is assigned on the vCenter "
    "object (top of Hosts and Clusters) with Propagate to children",
    "he": "החשבון לא רואה אף מארח ואף מכונה וירטואלית: יש לוודא שהתפקיד שלו הוקצה על האובייקט של "
    "ה-vCenter (בראש העץ Hosts and Clusters) עם Propagate to children",
}
# [infra-S1] a host device collected through its vCenter whose host object was removed there
# (owner decision 2: nothing paused or deleted)
HOST_REMOVED: L10n = {
    "en": "The host no longer exists in vCenter",
    "he": "המארח כבר לא קיים ב-vCenter",
}

EVERYWHERE_EN = " (this credential is paused on every device)"
EVERYWHERE_HE = " (פרטי ההתחברות האלה מושהים בכל ההתקנים)"


def _labels(source: str) -> tuple[str, str]:
    from netmon.infra.bindings.service import SOURCE_LABELS

    en = SOURCE_LABELS.get(source, source)
    return en, SOURCE_LABELS_HE.get(source, en)


def span_he(secs: int) -> str:
    """A remaining time in natural Hebrew, after "לעוד": שעה / שעתיים / 3 שעות / 1.5 שעות,
    דקה / 2 דקות, שנייה / 30 שניות (the same rounding as `credentials.paused_message`)."""
    if secs >= 3600:
        h = round(secs / 3600, 1)
        if h == 1:
            return "שעה"
        if h == 2:
            return "שעתיים"
        return f"{h:g} שעות"
    if secs >= 60:
        m = secs // 60
        return "דקה" if m == 1 else f"{m} דקות"
    return "שנייה" if secs == 1 else f"{secs} שניות"


def paused(source: str, until: datetime, now: datetime, everywhere: bool = False) -> L10n:
    from netmon.infra import credentials as cr

    en_label, he_label = _labels(source)
    secs = max(0, int((until - now).total_seconds()))
    en = cr.paused_message(en_label, until, now)
    he = (
        f"האימות מול {he_label} נכשל, ולכן האיסוף מושהה לעוד {span_he(secs)} כדי לא לנעול את החשבון"
    )
    if everywhere:
        en += EVERYWHERE_EN
        he += EVERYWHERE_HE
    return {"en": en, "he": he}


def collection_error(
    *,
    source: str,
    state: str | None,
    step: str | None,
    cls: str | None,
    error: str | None,
    pause_until: datetime | None,
    now: datetime,
    everywhere: bool = False,
) -> L10n | None:
    """`error_l10n` of one (device, source). `pause_until` = the pair's back-off end, or the
    credential's global pause end (`everywhere`) when that is the one in force."""
    if state == "backoff" and pause_until is not None and pause_until > now:
        return paused(source, pause_until, now, everywhere)
    if cls is None or state == "ok":
        return None
    en_label, he_label = _labels(source)
    low = (error or "").lower()
    if cls == "auth_failed":
        return {
            "en": f"{en_label} authentication failed — check the credentials",
            "he": f"האימות מול {he_label} נכשל — כדאי לבדוק את פרטי ההתחברות",
        }
    if cls == "no_credentials":
        return {
            "en": f"No {en_label} credentials are set for this device",
            "he": f"לא הוגדרו להתקן הזה פרטי התחברות עבור {he_label}",
        }
    if cls == "timeout":
        if step == "connect":
            return {
                "en": "The device did not answer in time (connecting timed out)",
                "he": "ההתקן לא ענה בזמן (תם הזמן להתחברות)",
            }
        return {"en": "The device did not answer in time", "he": "ההתקן לא ענה בזמן"}
    if cls in ("tls", "protocol", "refused"):
        if _PIN_MISMATCH in low:
            return {
                "en": "The device's certificate does not match the pinned certificate",
                "he": "האישור של ההתקן אינו תואם לאישור המוצמד",
            }
        if any(m in low for m in _UNTRUSTED):
            return {
                "en": "The device's certificate is not trusted "
                "(add its CA to the credential, or pin this certificate)",
                "he": "האישור של ההתקן אינו מהימן (אפשר להוסיף לפרטי ההתחברות את רשות "
                "האישורים שלו, או להצמיד את האישור)",
            }
        if any(m in low for m in _REFUSED):
            return {"en": "The device refused the connection", "he": "ההתקן דחה את החיבור"}
        if cls == "tls":
            return {
                "en": "The secure connection (TLS) to the device failed",
                "he": "החיבור המאובטח (TLS) להתקן נכשל",
            }
        if cls == "refused" or "connecterror" in low or "connection attempts failed" in low:
            return {"en": "Could not connect to the device", "he": "לא ניתן היה להתחבר להתקן"}
        return None  # protocol: free text, the client shows `error`
    if cls == "not_installed":  # [infra-S1]
        known = NOT_INSTALLED_BY_SOURCE.get(source)
        if known is not None:
            return dict(known)
        return {
            "en": f"Collector not installed: the {en_label} library is missing from this "
            "installation",
            "he": f"רכיב האיסוף אינו מותקן: הספרייה של {he_label} חסרה בהתקנה הזאת",
        }
    if cls == "access_denied" and source == "vsphere":  # [infra-S1] NoPermission at login
        return dict(VSPHERE_NO_PERMISSION)
    if cls == "access_denied":
        return {
            "en": "The device denied access with these credentials",
            "he": "ההתקן סירב לגישה עם פרטי ההתחברות האלה",
        }
    if cls == "not_present":
        return {
            "en": "The device does not have what this collection reads "
            "(not present, or an unsupported version)",
            "he": "בהתקן אין את מה שהאיסוף הזה קורא (הוא לא קיים, או שהגרסה אינה נתמכת)",
        }
    return None


def credential_label(kind: str, name: str | None) -> L10n:
    """`credential_l10n`: a profile's name stays a name (the same in both languages); manual
    credentials of the device or of a group are described."""
    if kind == "device":
        return {"en": "manual (device)", "he": "ידניים (בהתקן)"}
    if kind == "group":
        return {"en": f"manual (group {name})", "he": f"ידניים (בקבוצה {name})"}
    return {"en": name or "", "he": name or ""}


def state_out(
    row: Mapping[str, Any],
    labels: Mapping[str, L10n],
    *,
    now: datetime,
    pause_until: datetime | None = None,
    everywhere: bool = False,
) -> dict[str, Any]:
    """api.md `CollectionState` from an `infra_collection_state` row (a mapping), shared by the
    REST read and the `infra.collection` frame. `pause_until` overrides the row's
    `backoff_until` for the text only (the credential's global pause)."""
    from netmon.services.serialize import iso

    ref = row["credential_ref"]
    lab = labels.get(ref) if ref else None
    until = pause_until if pause_until is not None else row["backoff_until"]
    return {
        "device_id": int(row["device_id"]),
        "source": row["source"],
        "state": row["state"],
        "last_success_at": iso(row["last_success_at"]),
        "last_attempt_at": iso(row["last_attempt_at"]),
        "error_step": row["error_step"],
        "error_class": row["error_class"],
        "error": row["error"],
        "error_l10n": collection_error(
            source=row["source"],
            state=row["state"],
            step=row["error_step"],
            cls=row["error_class"],
            error=row["error"],
            pause_until=until,
            now=now,
            everywhere=everywhere,
        ),
        "backoff_until": iso(row["backoff_until"]),
        "credential": lab["en"] if lab else None,
        "credential_l10n": dict(lab) if lab else None,
        **collection_cause(row),
    }


# [1.10.0] owner item 3: the error classes that can be a connection failure
_NET_CLASSES = frozenset({"timeout", "tls", "refused", "unreachable", "protocol"})


def collection_cause(row: Mapping[str, Any]) -> dict[str, Any]:
    """`CollectionState.cause` / `hints` (additive): the plain cause of a connection failure
    (`netmon.util.netcause`) and its "What to check" hints; None / [] otherwise."""
    from netmon.util import netcause

    if row["state"] == "ok" or row["error_class"] not in _NET_CLASSES:
        return {"cause": None, "hints": []}
    return netcause.fields(str(row["error"] or ""), step=row["error_step"], cls=row["error_class"])


# ---------------------------------------------------------------- connection test steps
# `http_api` connection test (api.md `POST /api/connection-profiles[/{id}]/test`): each step's
# `detail_l10n` beside `detail`. Codes name what the product decided; `None` for a text it
# did not write (an exception text passed through).
_TLS_UNTRUSTED: L10n = {
    "en": "The device's certificate is not trusted "
    "(add its CA to the credential, or pin this certificate)",
    "he": "האישור של ההתקן אינו מהימן (אפשר להוסיף לפרטי ההתחברות את רשות "
    "האישורים שלו, או להצמיד את האישור)",
}
_TLS_PIN: L10n = {
    "en": "The device's certificate does not match the pinned certificate",
    "he": "האישור של ההתקן אינו תואם לאישור המוצמד",
}
_TLS_FAILED: L10n = {
    "en": "The secure connection (TLS) to the device failed",
    "he": "החיבור המאובטח (TLS) להתקן נכשל",
}


def connection_step(code: str, **v: Any) -> L10n | None:
    """`detail_l10n` of a connection-test step. Values: `fp` (certificate fingerprint, public),
    `status` (HTTP status). No host or address: the answer carries `host` / `port` itself."""
    if code == "connect_ok":
        return {"en": "Connected", "he": "החיבור הצליח"}
    if code == "connect_timeout":
        return {"en": "The device did not answer in time", "he": "ההתקן לא ענה בזמן"}
    if code == "connect_refused":
        return {"en": "The device refused the connection", "he": "ההתקן דחה את החיבור"}
    if code == "connect_failed":
        return {"en": "Could not connect to the device", "he": "לא ניתן היה להתחבר להתקן"}
    if code == "connect_blocked":
        return {
            "en": "This target is blocked (loopback, link-local or cloud metadata addresses "
            "are not allowed)",
            "he": "היעד הזה חסום (כתובות loopback,‏ link-local ו-cloud metadata אינן מותרות)",
        }
    if code == "tls_ok":
        return {
            "en": f"The certificate was accepted (SHA-256 {v['fp']})",
            "he": f"האישור התקבל (SHA-256 {v['fp']})",
        }
    if code == "tls_handshake":
        return dict(_TLS_FAILED)
    if code == "tls_untrusted":
        return dict(_TLS_UNTRUSTED)
    if code == "tls_pin":
        return dict(_TLS_PIN)
    if code == "auth_ok":
        return {
            "en": f"The device answered: HTTP {v['status']}",
            "he": f"ההתקן ענה: HTTP {v['status']}",
        }
    if code == "auth_rejected":
        return {
            "en": f"HTTP {v['status']}: the device rejected these credentials",
            "he": f"HTTP {v['status']}: ההתקן דחה את פרטי ההתחברות האלה",
        }
    if code == "auth_needed":
        return {
            "en": f"HTTP {v['status']}: the device needs credentials",
            "he": f"HTTP {v['status']}: ההתקן דורש פרטי התחברות",
        }
    return None


CONNECTION_STEP_CODES = (
    "connect_ok",
    "connect_timeout",
    "connect_refused",
    "connect_failed",
    "connect_blocked",
    "tls_ok",
    "tls_handshake",
    "tls_untrusted",
    "tls_pin",
    "auth_ok",
    "auth_rejected",
    "auth_needed",
)


# [infra-S2] S2-04 the `storage_api` connection test's `details[0].reason` (api.md § [infra-S2]
# Endpoints, reading S2-F1); the bind preview's `StoragePreview.about_error` uses the same codes
STORAGE_REASONS: dict[str, L10n] = {
    "rest_unavailable": {
        "en": "ONTAP REST is available from ONTAP 9.6; "
        "this system cannot be read by NetworkMonitor",
        "he": "ממשק REST של ONTAP קיים מגרסה 9.6; לא ניתן לקרוא מערכת זו ב-NetworkMonitor",
    },
    "not_ontap": {
        "en": "The system answered, but not as ONTAP: its cluster document has no ONTAP version",
        "he": "המערכת ענתה, אך לא כמערכת ONTAP: במסמך האשכול שלה אין גרסת ONTAP",
    },
    "auth_failed": {
        "en": "The user name or password was rejected",
        "he": "שם המשתמש או הסיסמה נדחו",
    },
    "denied": {
        "en": "The account may not read the cluster (HTTP 403)",
        "he": "לחשבון אין הרשאה לקרוא את האשכול (HTTP 403)",
    },
    "tls": {
        "en": "The certificate could not be checked: add its CA, or pin this certificate",
        "he": "לא ניתן לבדוק את האישור: יש להוסיף את רשות האישורים שלו, או להצמיד את האישור",
    },
    "unreachable": {
        "en": "The system could not be reached at this address and port",
        "he": "לא ניתן להגיע למערכת בכתובת ובפורט האלה",
    },
    "timeout": {
        "en": "The system did not answer in time",
        "he": "המערכת לא ענתה בזמן",
    },
}


def storage_reason(reason: str | None) -> L10n | None:
    """`message_l10n` of a `storage_api` test / preview reason (None: no reason applies)."""
    return dict(STORAGE_REASONS[reason]) if reason in STORAGE_REASONS else None


# [infra-S3] S3-04 the `winrm` connection test's `details[0].reason` (architecture § IT.8.7); the
# collection status may name the same reasons
WINRM_REASONS: dict[str, L10n] = {
    "ip_address_kerberos": {
        "en": "Kerberos needs the server's DNS name: enter the host name, not an IP address "
        "(or set the SPN host in the credential)",
        "he": "‏Kerberos צריך את שם ה-DNS של השרת: יש להזין שם מארח ולא כתובת IP "
        "(או להגדיר את מארח ה-SPN בפרטי הגישה)",
    },
    "kdc_unreachable": {
        "en": "No Kerberos KDC of the realm answered: check the KDC names in the credential "
        "and the network path to them",
        "he": "אף KDC של Kerberos בתחום לא ענה: יש לבדוק את שמות ה-KDC בפרטי הגישה ואת "
        "הדרך ברשת אליהם",
    },
    "clock_skew": {
        "en": "The clocks of this server and the KDC differ by more than 5 minutes: "
        "synchronise them (NTP)",
        "he": "השעונים של השרת הזה ושל ה-KDC שונים ביותר מ-5 דקות: יש לסנכרן אותם (NTP)",
    },
    "kdc_required_with_sso": {
        "en": "SSO Kerberos is on, so no KDC is looked up in DNS: enter the KDC in the credential",
        "he": "‏Kerberos של SSO פעיל, ולכן KDC לא מחופש ב-DNS: יש להזין את ה-KDC בפרטי הגישה",
    },
    "spn_unknown": {
        "en": "The KDC does not know the server's service name (HTTP/<host>). The KDC knows a "
        "server's service principal under its full DNS name (FQDN) only: register the device by "
        "its full DNS name (FQDN), or set the SPN host in the credential",
        "he": "ה-KDC לא מכיר את שם השירות של השרת (HTTP/<host>). ה-KDC מכיר את שם השירות של "
        "שרת לפי שם ה-DNS המלא שלו (FQDN) בלבד: רשמו את ההתקן לפי שם ה-DNS המלא שלו (FQDN), "
        "או הגדירו את מארח ה-SPN בפרטי הגישה",
    },
    "realm_unknown": {
        "en": "No KDC is known for the realm: enter the realm's KDC in the credential",
        "he": "לא ידוע KDC לתחום: יש להזין את ה-KDC של התחום בפרטי הגישה",
    },
    "ntlm_disabled": {
        "en": "NTLM is turned off in the settings (infra_ntlm_allowed): use Kerberos, or turn "
        "NTLM on",
        "he": "‏NTLM כבוי בהגדרות (infra_ntlm_allowed): יש להשתמש ב-Kerberos, או להפעיל את NTLM",
    },
    "http_not_allowed": {
        "en": "WinRM over HTTP is turned off in the settings (infra_encrypted_transport_only): use "
        "HTTPS (port 5986)",
        "he": "‏WinRM על גבי HTTP כבוי בהגדרות (infra_encrypted_transport_only): יש להשתמש ב-HTTPS "
        "(פורט 5986)",
    },
    "basic_needs_https": {
        "en": "Basic and certificate authentication need HTTPS: there is no message "
        "encryption without Kerberos or NTLM",
        "he": "אימות Basic ואימות באישור דורשים HTTPS: אין הצפנת הודעות בלי Kerberos או NTLM",
    },
    "auth_failed": {
        "en": "The user name, password or keytab was not accepted",
        "he": "שם המשתמש, הסיסמה או קובץ ה-keytab לא התקבלו",
    },
    "access_denied": {
        "en": "WinRM refused the account: add it to the server's Remote Management Users group",
        "he": "‏WinRM דחה את החשבון: יש להוסיף אותו לקבוצה Remote Management Users של השרת",
    },
    "wmi_access_denied": {
        "en": "The account may not read WMI (root\\cimv2): grant it Enable Account and Remote "
        "Enable on the namespace",
        "he": "לחשבון אין הרשאה לקרוא WMI ‏(root\\cimv2): יש להעניק לו Enable Account ו-Remote "
        "Enable במרחב השמות",
    },
    "envelope_too_large": {
        "en": "An answer was larger than the server allows (MaxEnvelopeSizekb): lower "
        "infra_winrm_max_elements or raise the server's limit",
        "he": "תשובה הייתה גדולה מהמותר בשרת (MaxEnvelopeSizekb): יש להקטין את "
        "infra_winrm_max_elements או להגדיל את המגבלה בשרת",
    },
    "tls": {
        "en": "The certificate could not be checked: add its CA, or pin this certificate",
        "he": "לא ניתן לבדוק את האישור: יש להוסיף את רשות האישורים שלו, או להצמיד את האישור",
    },
    "unreachable": {
        "en": "The server could not be reached at this address and port",
        "he": "לא ניתן להגיע לשרת בכתובת ובפורט האלה",
    },
    "timeout": {
        "en": "The server did not answer in time",
        "he": "השרת לא ענה בזמן",
    },
}


def winrm_reason(reason: str | None) -> L10n | None:
    """`message_l10n` of a `winrm` test reason (None: no reason applies)."""
    return dict(WINRM_REASONS[reason]) if reason in WINRM_REASONS else None


# owner BLOCKER follow-up (Server 2025): the 502 of the bind's / "check now"'s own privilege check
# says the step and the cause in words, en / he (the step names as the UI's f0.test.step.*)
WINRM_STEP_NAMES: dict[str, L10n] = {
    "resolve": {"en": "name lookup", "he": "איתור השם"},
    "connect": {"en": "connection", "he": "חיבור"},
    "tls": {"en": "certificate (TLS)", "he": "אישור (TLS)"},
    "auth": {"en": "sign-in", "he": "כניסה"},
    "identify": {"en": "WS-Management identify", "he": "זיהוי WS-Management"},
    "query": {"en": "request", "he": "בקשה"},
    "privileges": {"en": "privileges", "he": "הרשאות"},
}


def winrm_privilege_check_failed(step: str, reason: str | None, message: str) -> L10n:
    """`message_l10n` of `502 winrm_error` "Privilege check failed at {step}": the step in words
    and the IT.8.7 reason's text (else the session's own sanitised message)."""
    st = WINRM_STEP_NAMES.get(step, {"en": step, "he": step})
    why = WINRM_REASONS.get(reason or "")
    en_why = why["en"] if why else message
    he_why = why["he"] if why else message
    return {
        "en": f"The privilege check failed at the step “{st['en']}”: {en_why}"[:500],
        "he": f"בדיקת ההרשאות נכשלה בשלב „{st['he']}”: {he_why}"[:500],
    }


def winrm_check_reason(exc: Any) -> str | None:
    """The IT.8.7 reason of a WinRM session's `CollectFailure` (its own, else its class)."""
    for r in (getattr(exc, "reason", None), getattr(exc, "error_class", None)):
        if r in WINRM_REASONS:
            return str(r)
    return None
