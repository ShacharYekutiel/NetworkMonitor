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
  (`KerberosError.message_he`)."""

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

    def __init__(self, reason: str, message: str, message_he: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.message_he = message_he if message_he is not None else HE.get(message)

    def l10n(self) -> dict[str, str]:
        """`message_l10n` (`he`: the text's own Hebrew, else the reason's, else the English)."""
        return {"en": self.message, "he": self.message_he or reason_he(self.reason) or self.message}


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


def error_of(
    code: int | None, text: str, spn_host: str = "", spn: str | None = None
) -> KerberosError:
    """`spn`: the full service principal asked for when not `HTTP/<spn_host>` (SQL Server's
    `MSSQLSvc/<host>:<port>`); `spn_unknown` names the one in MIT's text before either."""
    if code is not None and code in REASONS:
        reason, msg = REASONS[code]
        asked = requested_principal(text) or spn or f"HTTP/{spn_host}"
        v = {"principal": asked, "service": asked.split("/", 1)[0] if "/" in asked else "HTTP"}
        return KerberosError(reason, msg.format(**v), HE[msg].format(**v))
    low = text.lower()
    if "not found in kerberos database" in low:
        # "Server HTTP/x@R not found …" (the SPN) or "Client u@R not found …" (the user)
        which = (
            KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN if "server " in low else KRB5KDC_ERR_C_PRINCIPAL_UNKNOWN
        )
        return error_of(which, text, spn_host, spn)
    if "does not specify default realm" in low and spn_host and "." not in spn_host:
        # [infra-S6] a short name kept as entered (qualify_shortname = ""): the client realm's KDC
        # did not know it (referral), and MIT's fallback needs a default realm the file lacks
        return error_of(KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN, "", spn_host, spn)
    for needle, c in TEXT_RULES:
        if needle in low:
            return error_of(c, "", spn_host, spn)
    return KerberosError("auth_failed", "Kerberos authentication failed")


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
