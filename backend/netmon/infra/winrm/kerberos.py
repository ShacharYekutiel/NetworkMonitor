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
  `kdc_unreachable`, `realm_unknown`); texts never carry a secret."""

from __future__ import annotations

import base64
import binascii
import contextlib
import ipaddress
import os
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

REASONS: dict[int, tuple[str, str]] = {
    KRB5KRB_AP_ERR_SKEW: (
        "clock_skew", "the clocks of this server and the KDC differ by more than 5 minutes"
    ),
    KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN: (
        "spn_unknown", "the KDC does not know the service principal HTTP/{host}"
    ),
    KRB5KDC_ERR_C_PRINCIPAL_UNKNOWN: ("auth_failed", "the KDC does not know this user"),
    KRB5KDC_ERR_PREAUTH_FAILED: ("auth_failed", "the password or keytab was not accepted"),
    KRB5KRB_AP_ERR_BAD_INTEGRITY: ("auth_failed", "the password or keytab was not accepted"),
    KRB5KDC_ERR_KEY_EXP: ("auth_failed", "the account's password has expired"),
    KRB5_KT_NOTFOUND: ("auth_failed", "the keytab holds no key for this user"),
    KRB5_KDC_UNREACH: ("kdc_unreachable", "no KDC of the realm answered"),
    KRB5_REALM_UNKNOWN: ("realm_unknown", "no KDC is known for the realm"),
    KRB5_REALM_CANT_RESOLVE: ("realm_unknown", "no KDC is known for the realm"),
}  # fmt: skip


class KerberosError(Exception):
    """A Kerberos failure with its IT.8.7 reason (`auth_failed` is the back-off class)."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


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


def error_of(code: int | None, text: str, spn_host: str = "") -> KerberosError:
    if code is not None and code in REASONS:
        reason, msg = REASONS[code]
        return KerberosError(reason, msg.format(host=spn_host))
    low = text.lower()
    if "not found in kerberos database" in low:
        # "Server HTTP/x@R not found …" (the SPN) or "Client u@R not found …" (the user)
        which = (
            KRB5KDC_ERR_S_PRINCIPAL_UNKNOWN if "server " in low else KRB5KDC_ERR_C_PRINCIPAL_UNKNOWN
        )
        return error_of(which, "", spn_host)
    for needle, c in TEXT_RULES:
        if needle in low:
            return error_of(c, "", spn_host)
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
