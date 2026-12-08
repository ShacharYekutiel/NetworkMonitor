"""[infra-S3] S3-02 Kerberos initiator rules for WinRM (architecture § IT.8.3 / IT.8.12). Pure apart
from the keytab file; no GSS import here (that is `gss.py`). Collector code.

- **Principal**: `user@REALM` as given; `DOMAIN\\user` or `user` → `user@<realm>` with the realm
  from the credential, else the user's own `@REALM`, else the SSO realm (passed in), else none
  (MIT's `default_realm`).
- **SPN host**: the credential's `spn_host`, else the device's host; an IP literal there →
  `ip_address_kerberos` ("Kerberos needs the server's DNS name").
- **Keytab**: the sealed secret (base64, ≤ 64 KiB) written to `<data>/run/winrm-<id>.keytab`
  (0600) only while a ticket is obtained, then deleted — also on error.
- **Errors**: MIT minor codes → IT.8.7 reasons (`clock_skew`, `spn_unknown`, `auth_failed`,
  `kdc_unreachable`, `realm_unknown`); texts never carry a secret. [infra-S6] `spn_unknown` names
  the principal krb5 actually requested (parsed from MIT's "Server … not found in Kerberos
  database"; `HTTP/<host>` only when that cannot be parsed); every text has its Hebrew
  (`KerberosError.message_he`).
- [infra-owner §8] **Diagnosability**: every GSS failure keeps MIT's own major / minor text,
  sanitised (`gss_text`: no password, no ticket bytes; principal names and realms kept, as the
  login name is kept by the NL-3 sanitisers), in `KerberosError.gss`, and a finer cause
  (`KerberosError.cause`, `CAUSE_TEXTS` en / he: `kdc_unreachable`, `realm_unknown`,
  `client_unknown`, `preauth_failed`, `password_expired`, `keytab_no_key`, `spn_unknown`,
  `clock_skew`, `etype_unsupported`, `realm_mapping`, `unclassified`). `reason` keeps its IT.8.7
  value (`auth_failed` stays the back-off class); a `realm_mapping` failure (MIT: "does not
  specify default realm" for a full DNS name, "Cannot determine realm for host") is
  `realm_unknown` (was `auth_failed`: a configuration problem never counts for the back-off)."""

from __future__ import annotations

import base64
import binascii
import contextlib
import ipaddress
import os
import re
import secrets
from collections.abc import Iterator
from pathlib import Path

KEYTAB_MAX = 64 * 1024

# MIT krb5 com_err codes (krb5/krb5_err.h), as signed 32-bit
KRB5KDC_ERR_C_PRINCIPAL_UNKNOWN = -1765328378
KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN = -1765328377
KRB5KDC_ERR_KEY_EXP = -1765328361
KRB5KDC_ERR_PREAUTH_FAILED = -1765328360
KRB5KRB_AP_ERR_BAD_INTEGRITY = -1765328353
KRB5KRB_AP_ERR_SKEW = -1765328347
KRB5_KDC_UNREACH = -1765328228
KRB5_REALM_UNKNOWN = -1765328230
KRB5_REALM_CANT_RESOLVE = -1765328164
KRB5_KT_NOTFOUND = -1765328203
KRB5KDC_ERR_ETYPE_NOSUPP = -1765328370

# [infra-S6] `spn_unknown`: the principal krb5 asked for, and the hint (network lead): a KDC knows a
# server's SPN under its FQDN only, so the device is entered by its FQDN (the UI's `krb.fqdnHint`)
SPN_UNKNOWN = (
    "the KDC does not know the service principal {principal}. The KDC knows a server's service "
    "principal under its full DNS name (FQDN) only: register the device by its full DNS name "
    "(FQDN), e.g. {service}/<fqdn>"
)

REASONS: dict[int, tuple[str, str]] = {
    KRB5KRB_AP_ERR_SKEW: (
        "clock_skew", "the clocks of this server and the KDC differ by more than 5 minutes"
    ),
    KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN: ("spn_unknown", SPN_UNKNOWN),
    KRB5KDC_ERR_C_PRINCIPAL_UNKNOWN: ("auth_failed", "the KDC does not know this user"),
    KRB5KDC_ERR_PREAUTH_FAILED: ("auth_failed", "the password or keytab was not accepted"),
    KRB5KRB_AP_ERR_BAD_INTEGRITY: ("auth_failed", "the password or keytab was not accepted"),
    KRB5KDC_ERR_KEY_EXP: ("auth_failed", "the account's password has expired"),
    KRB5_KT_NOTFOUND: ("auth_failed", "the keytab holds no key for this user"),
    KRB5_KDC_UNREACH: ("kdc_unreachable", "no KDC of the realm answered"),
    KRB5_REALM_UNKNOWN: ("realm_unknown", "no KDC is known for the realm"),
    KRB5_REALM_CANT_RESOLVE: ("realm_unknown", "no KDC is known for the realm"),
}  # fmt: skip

# [infra-S6] the Hebrew of every text of this module (REASONS and the fixed ones), same format keys
HE: dict[str, str] = {
    "the clocks of this server and the KDC differ by more than 5 minutes":
        "השעונים של השרת הזה ושל ה-KDC שונים ביותר מ-5 דקות",
    SPN_UNKNOWN:
        "ה-KDC אינו מכיר את שם השירות \u200e{principal}\u200e. ה-KDC מכיר את שם השירות של שרת "
        "לפי שם ה-DNS המלא שלו (FQDN) בלבד: רשמו את ההתקן לפי שם ה-DNS המלא שלו (FQDN), "
        "לדוגמה \u200e{service}/<fqdn>\u200e",
    "the KDC does not know this user": "ה-KDC אינו מכיר את המשתמש הזה",
    "the password or keytab was not accepted": "הסיסמה או קובץ ה-keytab לא התקבלו",
    "the account's password has expired": "תוקף הסיסמה של החשבון פג",
    "the keytab holds no key for this user": "בקובץ ה-keytab אין מפתח עבור המשתמש הזה",
    "no KDC of the realm answered": "אף KDC של התחום לא ענה",
    "no KDC is known for the realm": "לא ידוע KDC עבור התחום",
    "Kerberos authentication failed": "\u200fאימות Kerberos נכשל",
    "Kerberos needs the server's DNS name": "\u200fKerberos צריך את שם ה-DNS של השרת",
    "the stored keytab is not valid base64": "קובץ ה-keytab השמור אינו base64 תקין",
    "the stored keytab is empty or larger than 64 KiB": "קובץ ה-keytab השמור ריק או גדול מ-64 KiB",
    "this gssapi cannot use a password (use a keytab)":
        "ספריית gssapi זו אינה יכולה להשתמש בסיסמה (יש להשתמש בקובץ keytab)",
}  # fmt: skip

# [infra-S6] every Kerberos reason's own text (en / he), for a failure whose message has no Hebrew
# of its own (e.g. a refusal before any ticket is asked for): never the step's text with English
REASON_TEXTS: dict[str, dict[str, str]] = {
    "clock_skew": {
        "en": "The clocks of this server and the KDC differ by more than 5 minutes: "
        "synchronise them (NTP)",
        "he": "השעונים של השרת הזה ושל ה-KDC שונים ביותר מ-5 דקות: יש לסנכרן אותם (NTP)",
    },
    "spn_unknown": {
        "en": "The KDC does not know the server's service principal. The KDC knows a server's "
        "service principal under its full DNS name (FQDN) only: register the device by its "
        "full DNS name (FQDN), e.g. HTTP/<fqdn>",
        "he": "ה-KDC אינו מכיר את שם השירות של השרת. ה-KDC מכיר את שם השירות של שרת לפי שם "
        "ה-DNS המלא שלו (FQDN) בלבד: רשמו את ההתקן לפי שם ה-DNS המלא שלו (FQDN), לדוגמה "
        "\u200eHTTP/<fqdn>\u200e",
    },
    "auth_failed": {
        "en": "The user name, password or keytab was not accepted",
        "he": "שם המשתמש, הסיסמה או קובץ ה-keytab לא התקבלו",
    },
    "kdc_unreachable": {
        "en": "No Kerberos KDC of the realm answered: check the KDC names in the credential "
        "and the network path to them",
        "he": "אף KDC של Kerberos בתחום לא ענה: יש לבדוק את שמות ה-KDC בפרטי הגישה ואת "
        "הדרך ברשת אליהם",
    },
    "realm_unknown": {
        "en": "No KDC is known for the realm: enter the realm's KDC in the credential",
        "he": "לא ידוע KDC לתחום: יש להזין את ה-KDC של התחום בפרטי הגישה",
    },
    "ip_address_kerberos": {
        "en": "Kerberos needs the server's DNS name: enter the host name, not an IP address",
        "he": "\u200fKerberos צריך את שם ה-DNS של השרת: יש להזין שם מארח ולא כתובת IP",
    },
    "kdc_required_with_sso": {
        "en": "SSO Kerberos is on, so no KDC is looked up in DNS: enter the KDC in the credential",
        "he": "\u200fKerberos של SSO פעיל, ולכן KDC לא מחופש ב-DNS: יש להזין את ה-KDC בפרטי הגישה",
    },
    "kerberos_not_installed": {
        "en": "Kerberos is not available in this installation",
        "he": "\u200fKerberos אינו זמין בהתקנה זו",
    },
    "password_extension_missing": {
        "en": "This installation's Kerberos library cannot sign in with a password: use a keytab",
        "he": "ספריית Kerberos בהתקנה זו אינה יכולה להיכנס עם סיסמה: יש להשתמש בקובץ keytab",
    },
}


def reason_he(reason: str | None) -> str | None:
    """The Hebrew of a Kerberos reason's own text (None: not a Kerberos reason)."""
    t = REASON_TEXTS.get(reason or "")
    return t["he"] if t else None


# MIT's text of KDC_ERR_S_PRINCIPAL_UNKNOWN: "Server HTTP/exch01.corp.test@EXAMPLE.TEST not found
# in Kerberos database" (the name after qualify_shortname / domain_realm, as the KDC was asked)
SERVER_NOT_FOUND = re.compile(
    r"\bServer ([A-Za-z0-9._:/@$-]{1,255}) not found in Kerberos database", re.IGNORECASE
)


def requested_principal(text: str) -> str | None:
    """The service principal krb5 asked the KDC for, from MIT's message (None: not in it)."""
    m = SERVER_NOT_FOUND.search(text or "")
    return m.group(1) if m else None


class KerberosError(Exception):
    """A Kerberos failure with its IT.8.7 reason (`auth_failed` is the back-off class).
    `message_he`: its Hebrew (from `HE` when not given; None when the text has none)."""

    def __init__(
        self,
        reason: str,
        message: str,
        message_he: str | None = None,
        *,
        gss: str | None = None,
        cause: str | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.message_he = message_he if message_he is not None else HE.get(message)
        self.gss = gss  # [infra-owner §8] MIT's own text, sanitised (`gss_text`)
        self.cause = cause  # [infra-owner §8] the finer cause (`CAUSE_TEXTS`)

    def l10n(self) -> dict[str, str]:
        """`message_l10n` (`he`: the text's own Hebrew, else the reason's, else the English)."""
        return {"en": self.message, "he": self.message_he or reason_he(self.reason) or self.message}

    def details(self) -> dict[str, object] | None:
        """[infra-owner §8] api.md `KerberosFailure` (None: no GSS failure behind it)."""
        return failure(self.cause, self.gss, self.l10n())

    def detail_text(self) -> str:
        """The step detail / log text: the message and MIT's own text."""
        return with_gss(self.message, self.gss)


# MIT's message texts (a SPNEGO context reports mech-local minor codes, so the text decides)
TEXT_RULES: tuple[tuple[str, int], ...] = (
    ("clock skew too great", KRB5KRB_AP_ERR_SKEW),
    ("cannot contact any kdc", KRB5_KDC_UNREACH),
    ("cannot find kdc for realm", KRB5_REALM_UNKNOWN),
    ("cannot resolve network address for kdc", KRB5_REALM_CANT_RESOLVE),
    ("preauthentication failed", KRB5KDC_ERR_PREAUTH_FAILED),
    ("decrypt integrity check failed", KRB5KRB_AP_ERR_BAD_INTEGRITY),
    ("password has expired", KRB5KDC_ERR_KEY_EXP),
)

# ---------------------------------------------------------------- [infra-owner §8] the finer cause
# MIT code → cause (the codes of REASONS, plus the encryption type one)
CODE_CAUSES: dict[int, str] = {
    KRB5KRB_AP_ERR_SKEW: "clock_skew",
    KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN: "spn_unknown",
    KRB5KDC_ERR_C_PRINCIPAL_UNKNOWN: "client_unknown",
    KRB5KDC_ERR_PREAUTH_FAILED: "preauth_failed",
    KRB5KRB_AP_ERR_BAD_INTEGRITY: "preauth_failed",
    KRB5KDC_ERR_KEY_EXP: "password_expired",
    KRB5_KT_NOTFOUND: "keytab_no_key",
    KRB5_KDC_UNREACH: "kdc_unreachable",
    KRB5_REALM_UNKNOWN: "realm_unknown",
    KRB5_REALM_CANT_RESOLVE: "realm_unknown",
    KRB5KDC_ERR_ETYPE_NOSUPP: "etype_unsupported",
}
# MIT's texts (lower case) → cause, in this order (the first match wins)
CAUSE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"clock skew too great"), "clock_skew"),
    (re.compile(r"cannot contact any kdc"), "kdc_unreachable"),
    (re.compile(r"cannot find kdc for (?:requested )?realm"), "realm_unknown"),
    (re.compile(r"cannot resolve network address for kdc"), "realm_unknown"),
    # "Server HTTP/x@R not found …" (the SPN), else "Client u@R not found …" (the user)
    (re.compile(r"\bserver\b.*not found in kerberos database", re.S), "spn_unknown"),
    (re.compile(r"not found in kerberos database"), "client_unknown"),
    (re.compile(r"preauthentication failed|decrypt integrity check failed"), "preauth_failed"),
    (re.compile(r"password has expired"), "password_expired"),
    (re.compile(r"key table entry not found"), "keytab_no_key"),
    (re.compile(r"encryption type|\benctype\b"), "etype_unsupported"),
    (re.compile(r"does not specify default realm|cannot determine realm for host"),
     "realm_mapping"),
)  # fmt: skip

ETYPE_TEXT = "the KDC and this server have no encryption type in common for this account"
REALM_MAPPING = (
    "the realm of the service principal {principal} cannot be determined: the Kerberos "
    "configuration has no default realm and no domain-to-realm entry for it"
)
HE[ETYPE_TEXT] = "ל-KDC ולשרת הזה אין סוג הצפנה משותף עבור החשבון הזה"
HE[REALM_MAPPING] = (
    "לא ניתן לקבוע את התחום של שם השירות \u200e{principal}\u200e: בתצורת Kerberos אין "
    "תחום ברירת מחדל ואין עבורו מיפוי של דומיין לתחום"
)

# cause → (IT.8.7 reason, message): the REASONS entries, and the two causes that have none
CAUSES: dict[str, tuple[str, str]] = {
    **{c: REASONS[code] for code, c in CODE_CAUSES.items() if code in REASONS},
    "preauth_failed": REASONS[KRB5KDC_ERR_PREAUTH_FAILED],
    "realm_unknown": REASONS[KRB5_REALM_UNKNOWN],
    "etype_unsupported": ("auth_failed", ETYPE_TEXT),
    "realm_mapping": ("realm_unknown", REALM_MAPPING),
}

# every cause's own text with its fix (en / he): `KerberosFailure.message_l10n`
CAUSE_TEXTS: dict[str, dict[str, str]] = {
    "kdc_unreachable": REASON_TEXTS["kdc_unreachable"],
    "realm_unknown": {
        "en": "No KDC can be found for the realm (MIT: \u201ccannot find KDC for realm\u201d): "
        "enter the realm's KDC in the credential, or check the DNS SRV records "
        "_kerberos._tcp.<realm>",
        "he": "לא נמצא KDC לתחום (MIT: \u200e\u201ccannot find KDC for realm\u201d\u200e): יש "
        "להזין את ה-KDC של התחום בפרטי הגישה, או לבדוק את רשומות ה-DNS SRV "
        "\u200e_kerberos._tcp.<realm>\u200e",
    },
    "client_unknown": {
        "en": "The KDC does not know this user (MIT: \u201cclient not found in Kerberos "
        "database\u201d): check the user name and the realm (user@REALM)",
        "he": "ה-KDC אינו מכיר את המשתמש הזה (MIT: \u200e\u201cclient not found in Kerberos "
        "database\u201d\u200e): יש לבדוק את שם המשתמש ואת התחום (\u200euser@REALM\u200e)",
    },
    "preauth_failed": {
        "en": "The KDC did not accept the password (pre-authentication failed): check the "
        "password stored in the credential",
        "he": "ה-KDC לא קיבל את הסיסמה (האימות המקדים נכשל): יש לבדוק את הסיסמה השמורה בפרטי הגישה",
    },
    "password_expired": {
        "en": "The account's password has expired: set a new password and store it in the "
        "credential",
        "he": "תוקף הסיסמה של החשבון פג: יש להגדיר סיסמה חדשה ולשמור אותה בפרטי הגישה",
    },
    "keytab_no_key": {
        "en": "The keytab holds no key for this user: export a keytab for this principal",
        "he": "בקובץ ה-keytab אין מפתח עבור המשתמש הזה: יש לייצא קובץ keytab עבור שם זה",
    },
    "spn_unknown": REASON_TEXTS["spn_unknown"],
    "clock_skew": REASON_TEXTS["clock_skew"],
    "etype_unsupported": {
        "en": "The KDC and this server have no encryption type in common for this account "
        "(MIT: \u201cencryption type\u201d): allow AES for the account "
        "(msDS-SupportedEncryptionTypes) and set its password again so that AES keys exist",
        "he": "ל-KDC ולשרת הזה אין סוג הצפנה משותף עבור החשבון (MIT: \u200e\u201cencryption "
        "type\u201d\u200e): יש לאפשר AES לחשבון (\u200emsDS-SupportedEncryptionTypes\u200e) "
        "ולהגדיר את סיסמתו מחדש כדי שייווצרו מפתחות AES",
    },
    "realm_mapping": {
        "en": "The realm of the server cannot be determined (MIT: \u201cdoes not specify default "
        "realm\u201d): enter the user as user@REALM or the realm in the credential",
        "he": "לא ניתן לקבוע את התחום של השרת (MIT: \u200e\u201cdoes not specify default "
        "realm\u201d\u200e): יש להזין את המשתמש בצורה \u200euser@REALM\u200e או את התחום "
        "בפרטי הגישה",
    },
    "unclassified": {
        "en": "Kerberos authentication failed; the Kerberos library's own message is in the "
        "step's detail",
        "he": "\u200fאימות Kerberos נכשל; ההודעה של ספריית Kerberos עצמה מופיעה בפירוט השלב",
    },
}

GSS_MAX = 300
# what could be encoded ticket / key material (base64 / hex): a run of ≥ 64 such characters
# without a `/` (a DNS label is ≤ 63), or ≥ 128 with `/` (a principal has `.` / `@` / `:` in it)
_BLOB = re.compile(r"[A-Za-z0-9+=_-]{64,}|[A-Za-z0-9+/=_-]{128,}")
# MIT's fixed words of GSS_S_FAILURE: the minor text after them says what happened
_UNSPECIFIED = re.compile(
    r":\s*Unspecified GSS failure\.\s*Minor code may provide more information", re.IGNORECASE
)


def gss_text(text: object, secrets: tuple[str, ...] | list[str] = ()) -> str | None:
    """MIT's major / minor text, safe to show and log: each secret given (the password) cut,
    anything that could be encoded ticket or key bytes cut, control characters and runs of
    white space folded, ≤ 300 characters. Principal names and realms are kept (the account name
    is kept by the NL-3 sanitisers too). None when nothing is left."""
    t = str(text or "")
    for s in sorted({x for x in secrets if x}, key=len, reverse=True):
        t = t.replace(s, "***")
    t = _BLOB.sub("?", t)
    t = _UNSPECIFIED.sub("", t)
    t = "".join(c if c.isprintable() else " " for c in t)
    t = " ".join(t.split())[:GSS_MAX]
    return t or None


def with_gss(message: str, gss: str | None) -> str:
    return f"{message} (GSS: {gss})" if gss else message


def failure(
    cause: str | None, gss: str | None, own: dict[str, str] | None = None
) -> dict[str, object] | None:
    """api.md `KerberosFailure` `{cause, gss, message_l10n}` (None: no cause and no text).
    `own`: the error's own en / he (it names the principal: `spn_unknown`, `realm_mapping`)."""
    if cause is None and not gss:
        return None
    c = cause or "unclassified"
    texts = own if own is not None and c in ("spn_unknown", "realm_mapping") else CAUSE_TEXTS[c]
    return {"cause": c, "gss": gss, "message_l10n": dict(texts)}


def cause_of(code: int | None, text: str, spn_host: str = "") -> str | None:
    """The finer cause of a GSS failure: MIT's code, else its text (None: unclassified)."""
    if code is not None and code in CODE_CAUSES:
        return CODE_CAUSES[code]
    low = (text or "").lower()
    for rule, cause in CAUSE_RULES:
        if rule.search(low):
            if cause == "realm_mapping" and spn_host and "." not in spn_host:
                # [infra-S6] a short name kept as entered (qualify_shortname = ""): the client
                # realm's KDC did not know it (referral), and MIT's fallback needs a default
                # realm the file lacks
                return "spn_unknown"
            return cause
    return None


def error_of(
    code: int | None,
    text: str,
    spn_host: str = "",
    spn: str | None = None,
    *,
    secrets: tuple[str, ...] | list[str] = (),
) -> KerberosError:
    """`spn`: the full service principal asked for when not `HTTP/<spn_host>` (SQL Server's
    `MSSQLSvc/<host>:<port>`); `spn_unknown` names the one in MIT's text before either.
    [infra-owner §8] `secrets`: cut from MIT's text before it is kept (`gss`)."""
    gss = gss_text(text, secrets)
    cause = cause_of(code, text, spn_host)
    if cause is None:
        return KerberosError("auth_failed", "Kerberos authentication failed", gss=gss)
    reason, msg = CAUSES[cause]
    asked = requested_principal(text) or spn or f"HTTP/{spn_host}"
    v = {"principal": asked, "service": asked.split("/", 1)[0] if "/" in asked else "HTTP"}
    return KerberosError(reason, msg.format(**v), HE[msg].format(**v), gss=gss, cause=cause)


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def spn_host(device_host: str, configured: str | None) -> str:
    host = (configured or "").strip() or device_host.strip()
    if is_ip(host):
        raise KerberosError("ip_address_kerberos", "Kerberos needs the server's DNS name")
    return host.rstrip(".").lower()


def principal(username: str, realm: str | None = None, sso_realm: str | None = None) -> str:
    user = username.strip()
    if "@" in user:
        name, _, own = user.rpartition("@")
        return f"{name}@{(realm or own).upper()}"
    if "\\" in user:
        user = user.split("\\", 1)[1]
    r = realm or sso_realm
    return f"{user}@{r.upper()}" if r else user


def memory_ccache() -> str:
    return f"MEMORY:netmon-winrm-{secrets.token_hex(8)}"


def run_dir() -> Path:
    from netmon.config import resolve_data_dir

    return Path(resolve_data_dir(os.environ.get("NETMON_DATA_DIR"))) / "run"


def keytab_bytes(b64: str) -> bytes:
    try:
        data = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise KerberosError("auth_failed", "the stored keytab is not valid base64") from None
    if not data or len(data) > KEYTAB_MAX:
        raise KerberosError("auth_failed", "the stored keytab is empty or larger than 64 KiB")
    return data


@contextlib.contextmanager
def materialised_keytab(data: bytes, ident: str, directory: Path | None = None) -> Iterator[Path]:
    """`<data>/run/winrm-<ident>-<random>.keytab`, 0600, removed when the block ends."""
    d = directory or run_dir()
    d.mkdir(parents=True, exist_ok=True)
    safe = "".join(c for c in ident if c.isalnum() or c in "-_")[:40] or "x"
    path = d / f"winrm-{safe}-{secrets.token_hex(4)}.keytab"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        yield path
    finally:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
