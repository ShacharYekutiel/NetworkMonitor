"""[infra-F0] F0-08 credentials of the infrastructure collectors (architecture § IT.3.9; data-model
§ `node_credentials`, § `infra_collection_state` and `infra_credential_backoff`).

- **Kind `http_api`** (`{auth, username, password, token, verify_tls, ca_pem, pinned_sha256}`):
  a connection-profile kind whose manual data lives in `node_credentials` (registry flag
  `node_table` in `services/conn_profiles.py`). Secrets (`password`, `token`) are write-only
  and stored encrypted only: owner `conn_profile:<id>` in a profile, `node_credential:<id>` in a
  node row (AAD `netmon/secret/<owner>/<field>`). `verify_tls: false` needs `pinned_sha256`.
- **The resolver** (`resolve_device`): the ONE place that decides which credential a
  (device, source) uses — the [profiles] inheritance walk (device, its group, ... the root;
  profile reference, else manual row, else inherit). It returns a `CredentialHandle` (never a
  secret: `{kind, ref: "profile:5" | "node:9", version}`); `open_handle` turns a handle into the
  secret for the collector session (in one process; a remote collector later receives
  per-job secrets over its own channel instead).
- **Back-off** (`next_state`, pure): after `infra_auth_backoff_failures` consecutive
  authentication failures of one (credential, device) the pair backs off
  `infra_auth_backoff_initial_s`, doubling up to `infra_auth_backoff_max_s`; a credential
  failing on more than `infra_auth_backoff_targets` devices within
  `infra_auth_backoff_window_s` is paused everywhere. Only `auth_failed` counts; timeouts and
  `no_credentials` never back off. A profile / node-credential edit or "retry now" clears it.
- **Kind `vsphere`** ([infra-S1], data-model § Credential kind `vsphere`): `{username, password,
  port, verify_tls, ca_pem, pinned_sha256}`, registered exactly like `http_api` (node table,
  sealing, write-only secret, rekey) with the same TLS rules. The stored data of the two kinds
  differ by `port` (always present in `vsphere` data, never in `http_api` data), which is how the
  kind-free helpers (`out`, `prepare`) tell them apart where a caller does not name the kind.
- **Kind `storage_api`** ([infra-S2], data-model § Credential kind `storage_api`): `{auth: "basic",
  username, password, port, verify_tls, ca_pem, pinned_sha256}`, registered exactly like
  `vsphere` with the same TLS rules; `auth` has the single value `basic` in S2. Its stored data
  has both `auth` and `port` (vsphere: `port` only; http_api: `auth` only).
- **Kind `db`** ([infra-S5], data-model § Credential kind `db`, architecture § IT.10.4): `{auth,
  username, password, realm, kdc, spn_host, port, instance, use_browser, encrypt, verify_tls,
  ca_pem, pinned_sha256}`, registered like `winrm` (node table, sealed write-only `password`).
  Its stored data always has `encrypt` (no other kind has it). **NL-1:** `db_test_form` /
  `db_profile_test_form` are the stored-secret gate of the connection test: a stored password is
  used only with every value that decides where or how it travels unchanged
  (`DB_TEST_MAY_DIFFER` is empty), else `422 secret_required` before any connection.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from netmon.infra.collector.interface import CredentialHandle
from netmon.services import secretbox

HTTP_API = "http_api"
HTTP_API_FIELDS = ("password", "token")
VSPHERE = "vsphere"  # [infra-S1]
VSPHERE_FIELDS = ("password",)
VSPHERE_DEFAULT_PORT = 443
STORAGE_API = "storage_api"  # [infra-S2]
STORAGE_API_FIELDS = ("password",)
STORAGE_DEFAULT_PORT = 443
WINRM = "winrm"  # [infra-S3]
WINRM_FIELDS = ("password", "keytab", "client_key_pem")
DB = "db"  # [infra-S5]
DB_FIELDS = ("password",)
DB_DEFAULT_PORT = 1433
# every secret field of the node-table kinds: sealing / opening is kind-free (absent = skipped)
SECRET_FIELDS = ("password", "token", "keytab", "client_key_pem")
KEYTAB_B64_MAX = 87_400  # 64 KiB of keytab, base64
NODE_CREDENTIAL = "node_credential"
# collector source -> credential kind (sources without an entry need no credential)
SOURCE_KIND: dict[str, str] = {
    "http": HTTP_API,
    "vsphere": VSPHERE,
    "storage_api": STORAGE_API,  # [infra-S2]
    "winrm": WINRM,  # [infra-S3]
    "db": DB,  # [infra-S5]
}
# [infra-S2] lead ruling (QA S2-05 defect): a node-table kind gated on its own area (profiles and
# node credentials alike); a kind without an entry (F0's `http_api`) on any infra area
KIND_FEATURE: dict[str, str] = {
    VSPHERE: "infra_virtualization",
    STORAGE_API: "infra_storage",
    WINRM: "infra_servers",  # [infra-S3]
    DB: "infra_applications",  # [infra-S5]
}
PIN_RE = re.compile(r"^[0-9a-f]{64}$")
CA_PEM_MAX = 65_536


def require_kind(rt: Any, kind: str) -> None:
    """`409 feature_disabled` while the area owning a node-table kind is OFF (`details`: that
    feature); F0's generic kinds: while every infra area is OFF (`require_infra`). For writes
    and tests only: existing profiles stay readable and deletable."""
    from netmon.infra.bindings.service import require_feature, require_infra

    feature = KIND_FEATURE.get(kind)
    if feature is None:
        require_infra(rt)
    else:
        require_feature(rt, feature)


def node_owner(row_id: int | None) -> str:
    return f"{NODE_CREDENTIAL}:{row_id}"


def profile_owner(profile_id: int | None) -> str:
    return secretbox.conn_profile_owner(profile_id)


# ====================================================================== http_api data
class HttpApiIn(BaseModel):
    """API object of kind `http_api` (secrets write-only: omitted / null keep, "" clears)."""

    model_config = ConfigDict(extra="forbid")

    auth: Literal["none", "basic", "bearer"] = "none"
    username: str | None = Field(default=None, max_length=256)
    password: str | None = Field(default=None, max_length=1024)
    token: str | None = Field(default=None, max_length=8192)
    verify_tls: bool = Field(default=True, strict=True)
    ca_pem: str | None = Field(default=None, max_length=CA_PEM_MAX)
    pinned_sha256: str | None = Field(default=None, max_length=128)


def normalise_pin(value: Any) -> str | None:
    """`AB:CD:…` / `abcd…` (64 hex digits) -> lowercase hex; None when not a fingerprint."""
    if not isinstance(value, str):
        return None
    v = value.strip().lower().replace(":", "").replace(" ", "")
    return v if PIN_RE.match(v) else None


def _ca_ok(pem: str) -> bool:
    try:
        ctx = ssl.create_default_context()
        ctx.load_verify_locations(cadata=pem)
    except (ssl.SSLError, ValueError, TypeError):
        return False
    return True


def _err(loc: tuple[str, ...], field: str, msg: str) -> Exception:
    from netmon.api.errors import ApiError

    return ApiError(
        422, "validation_error", "Request validation failed", [{"loc": [*loc, field], "msg": msg}]
    )


def normalise_pem(text: Any) -> Any:
    """PEM text compared and stored one way: CRLF / CR as LF, surrounding whitespace stripped,
    exactly one final newline (a file read with its last newline and the same text pasted
    without it are the same certificate). Anything but a non-empty string is returned as is."""
    if not isinstance(text, str) or not text.strip():
        return text
    return text.replace("\r\n", "\n").replace("\r", "\n").strip() + "\n"


def _tls(out: dict[str, Any], loc: tuple[str, ...]) -> None:
    """The TLS rules shared by `http_api` and `vsphere` (normalises `ca_pem` / the pin)."""
    if out["ca_pem"] in ("", None):
        out["ca_pem"] = None
    elif not _ca_ok(out["ca_pem"]):
        raise _err(loc, "ca_pem", "not a PEM certificate")
    else:
        out["ca_pem"] = normalise_pem(out["ca_pem"])
    if out["pinned_sha256"] in ("", None):
        out["pinned_sha256"] = None
    else:
        pin = normalise_pin(out["pinned_sha256"])
        if pin is None:
            raise _err(loc, "pinned_sha256", "must be a SHA-256 fingerprint (64 hex digits)")
        out["pinned_sha256"] = pin
    if not out["verify_tls"] and out["pinned_sha256"] is None:
        raise _err(loc, "verify_tls", "turning certificate checks off needs a pinned certificate")


def prepare(
    incoming: Any, plain_stored: Mapping[str, Any] | None, loc: tuple[str, ...]
) -> dict[str, Any]:
    """The new plaintext data: the given keys over the stored ones (secrets: omitted / null
    keep, "" clears, a string replaces), checked as a whole (422 at `loc + field`)."""
    from netmon.api.common import merge_secret

    if isinstance(incoming, VsphereIn):  # [infra-S1]
        return prepare_vsphere(incoming, plain_stored, loc)
    if isinstance(incoming, StorageApiIn):  # [infra-S2]
        return prepare_storage(incoming, plain_stored, loc)
    if isinstance(incoming, WinrmIn):  # [infra-S3]
        return prepare_winrm(incoming, plain_stored, loc)
    if isinstance(incoming, DbIn):  # [infra-S5]
        return prepare_db(incoming, plain_stored, loc)

    stored = dict(plain_stored or {})
    given = incoming.model_fields_set
    out: dict[str, Any] = {
        k: (
            getattr(incoming, k) if k in given else stored.get(k, HttpApiIn.model_fields[k].default)
        )
        for k in ("auth", "username", "verify_tls", "ca_pem", "pinned_sha256")
    }
    for f in HTTP_API_FIELDS:
        out[f] = merge_secret(getattr(incoming, f) if f in given else None, stored.get(f))
    if out["username"] == "":
        out["username"] = None
    _tls(out, loc)
    if out["auth"] == "basic" and not out["username"]:
        raise _err(loc, "username", "basic authentication needs a username")
    if out["auth"] == "bearer" and not out["token"]:
        raise _err(loc, "token", "bearer authentication needs a token")
    return out


# ====================================================================== [infra-S1] vsphere data
class VsphereIn(BaseModel):
    """API object of kind `vsphere` (the password is write-only: omitted / null keep, "" clears)."""

    model_config = ConfigDict(extra="forbid")

    username: str | None = Field(default=None, max_length=256)
    password: str | None = Field(default=None, max_length=1024)
    port: int = Field(default=VSPHERE_DEFAULT_PORT, ge=1, le=65535, strict=True)
    verify_tls: bool = Field(default=True, strict=True)
    ca_pem: str | None = Field(default=None, max_length=CA_PEM_MAX)
    pinned_sha256: str | None = Field(default=None, max_length=128)


def prepare_vsphere(
    incoming: VsphereIn, plain_stored: Mapping[str, Any] | None, loc: tuple[str, ...]
) -> dict[str, Any]:
    """`prepare` of kind `vsphere`: TLS exactly as `http_api`; a username is required."""
    from netmon.api.common import merge_secret

    stored = dict(plain_stored or {})
    given = incoming.model_fields_set
    out: dict[str, Any] = {
        k: (
            getattr(incoming, k) if k in given else stored.get(k, VsphereIn.model_fields[k].default)
        )
        for k in ("username", "port", "verify_tls", "ca_pem", "pinned_sha256")
    }
    out["password"] = merge_secret(
        incoming.password if "password" in given else None, stored.get("password")
    )
    if not isinstance(out["port"], int) or not 1 <= out["port"] <= 65535:
        out["port"] = VSPHERE_DEFAULT_PORT  # an explicit null keeps the default
    if not out["username"]:
        raise _err(loc, "username", "a vSphere credential needs a username")
    _tls(out, loc)
    return out


def is_vsphere_data(plain: Mapping[str, Any]) -> bool:
    return "port" in plain and "auth" not in plain


# ====================================================================== [infra-S2] storage_api data
class StorageApiIn(BaseModel):
    """API object of kind `storage_api` (the password is write-only: omitted / null keep, ""
    clears). `auth` has the single value `basic` in S2 (another value → 422)."""

    model_config = ConfigDict(extra="forbid")

    auth: Literal["basic"] = "basic"
    username: str | None = Field(default=None, max_length=256)
    password: str | None = Field(default=None, max_length=1024)
    port: int = Field(default=STORAGE_DEFAULT_PORT, ge=1, le=65535, strict=True)
    verify_tls: bool = Field(default=True, strict=True)
    ca_pem: str | None = Field(default=None, max_length=CA_PEM_MAX)
    pinned_sha256: str | None = Field(default=None, max_length=128)


def prepare_storage(
    incoming: StorageApiIn, plain_stored: Mapping[str, Any] | None, loc: tuple[str, ...]
) -> dict[str, Any]:
    """`prepare` of kind `storage_api`: TLS exactly as `http_api` / `vsphere`; a username (1-256)
    is required."""
    from netmon.api.common import merge_secret

    stored = dict(plain_stored or {})
    given = incoming.model_fields_set
    out: dict[str, Any] = {
        k: (
            getattr(incoming, k)
            if k in given
            else stored.get(k, StorageApiIn.model_fields[k].default)
        )
        for k in ("auth", "username", "port", "verify_tls", "ca_pem", "pinned_sha256")
    }
    out["auth"] = "basic"
    out["password"] = merge_secret(
        incoming.password if "password" in given else None, stored.get("password")
    )
    if not isinstance(out["port"], int) or not 1 <= out["port"] <= 65535:
        out["port"] = STORAGE_DEFAULT_PORT  # an explicit null keeps the default
    if not out["username"]:
        raise _err(loc, "username", "a storage API credential needs a username")
    _tls(out, loc)
    return out


def is_storage_data(plain: Mapping[str, Any]) -> bool:
    # [infra-S5] `db` data has `auth` and `port` too; only it has `encrypt`
    return (
        "port" in plain and "auth" in plain and "transport" not in plain and "encrypt" not in plain
    )


# ====================================================================== [infra-S3] winrm data
class WinrmIn(BaseModel):
    """API object of kind `winrm` (architecture § IT.8.3; secrets `password`, `keytab`,
    `client_key_pem` write-only: omitted / null keep, "" clears)."""

    model_config = ConfigDict(extra="forbid")

    auth: Literal["kerberos", "ntlm", "basic", "certificate", "service_identity"] = "kerberos"
    username: str | None = Field(default=None, max_length=256)
    password: str | None = Field(default=None, max_length=1024)
    realm: str | None = Field(default=None, max_length=255)
    kdc: list[str] | None = Field(default=None, max_length=4)
    spn_host: str | None = Field(default=None, max_length=253)
    keytab: str | None = Field(default=None, max_length=KEYTAB_B64_MAX)
    client_cert_pem: str | None = Field(default=None, max_length=CA_PEM_MAX)
    client_key_pem: str | None = Field(default=None, max_length=CA_PEM_MAX)
    transport: Literal["https", "http"] = "https"
    port: int | None = Field(default=None, ge=1, le=65535, strict=True)
    verify_tls: bool = Field(default=True, strict=True)
    ca_pem: str | None = Field(default=None, max_length=CA_PEM_MAX)
    pinned_sha256: str | None = Field(default=None, max_length=128)


WINRM_PLAIN = (
    "auth", "username", "realm", "kdc", "spn_host", "client_cert_pem", "transport", "port",
    "verify_tls", "ca_pem", "pinned_sha256",
)  # fmt: skip


def keytab_principals(b64: str | None) -> list[str]:
    """Principal names of a base64 keytab (names only); [] when absent or unreadable."""
    if not b64:
        return []
    from netmon.auth.kerberos_pure import KeytabError, parse_keytab

    try:
        entries = parse_keytab(base64.b64decode(b64, validate=True))
    except (KeytabError, ValueError, TypeError):
        return []
    return sorted({str(e.principal) for e in entries})


def prepare_winrm(
    incoming: WinrmIn, plain_stored: Mapping[str, Any] | None, loc: tuple[str, ...]
) -> dict[str, Any]:
    """`prepare` of kind `winrm` (data-model § Credential kind `winrm`): every `422` with its
    `loc`; `basic_needs_https`; `not_available_here` for `service_identity` elsewhere than a
    native Windows install with a domain service account."""
    from netmon.api.common import merge_secret
    from netmon.api.errors import ApiError

    stored = dict(plain_stored or {})
    given = incoming.model_fields_set
    out: dict[str, Any] = {
        k: (getattr(incoming, k) if k in given else stored.get(k, WinrmIn.model_fields[k].default))
        for k in WINRM_PLAIN
    }
    for f in WINRM_FIELDS:
        out[f] = merge_secret(getattr(incoming, f) if f in given else None, stored.get(f))
    for k in ("username", "realm", "spn_host", "client_cert_pem"):
        if out[k] == "":
            out[k] = None
    out["client_cert_pem"] = normalise_pem(out["client_cert_pem"])
    out["kdc"] = [h.strip() for h in out["kdc"] or [] if str(h).strip()] or None
    auth = out["auth"]
    if auth in ("basic", "certificate") and out["transport"] == "http":
        raise ApiError(
            422,
            "basic_needs_https",
            f"{auth} authentication needs HTTPS",
            [{"loc": [*loc, "transport"], "msg": f"{auth} authentication needs HTTPS"}],
        )
    if auth == "service_identity":
        from netmon.infra.servers.capabilities import require_service_identity

        require_service_identity()
    elif auth == "certificate":
        if not out["client_cert_pem"]:
            raise _err(loc, "client_cert_pem", "certificate authentication needs a certificate")
        if not out["client_key_pem"]:
            raise _err(loc, "client_key_pem", "certificate authentication needs its key")
    else:
        if not out["username"]:
            raise _err(loc, "username", f"{auth} authentication needs a username")
        if auth == "kerberos" and not (out["password"] or out["keytab"]):
            raise _err(loc, "password", "kerberos authentication needs a password or a keytab")
        if auth in ("ntlm", "basic") and not out["password"]:
            raise _err(loc, "password", f"{auth} authentication needs a password")
    if out["keytab"]:
        _check_keytab(out["keytab"], loc)
    for i, host in enumerate(out["kdc"] or []):
        _check_kdc(host, [*loc, "kdc", i])
    _tls(out, loc)
    return out


def _check_keytab(b64: str, loc: tuple[str, ...]) -> None:
    from netmon.auth.kerberos_pure import KeytabError, parse_keytab

    try:
        data = base64.b64decode(b64, validate=True)
    except (ValueError, TypeError):
        raise _err(loc, "keytab", "not base64") from None
    if len(data) > 65_536:
        raise _err(loc, "keytab", "larger than 64 KiB")
    try:
        parse_keytab(data)
    except KeytabError as exc:
        raise _err(loc, "keytab", str(exc)) from None


def _check_kdc(host: str, loc: list[Any]) -> None:
    from netmon.api.errors import ApiError
    from netmon.util import egress

    try:
        egress.check_names(host.split(":", 1)[0] if host.count(":") == 1 else host)
    except egress.EgressBlocked as exc:
        raise ApiError(
            422, "validation_error", "Request validation failed", [{"loc": loc, "msg": str(exc)}]
        ) from None


def winrm_warnings(plain: Mapping[str, Any]) -> list[str]:
    """[infra-S3] The `warnings` of a winrm credential response: `kdc_required_with_sso`
    (Kerberos, no KDC, and SSO Kerberos's krb5.conf in force: DNS KDC lookup is off for the
    process). The save still succeeds."""
    from netmon import kerberos_conf

    return ["kdc_required_with_sso"] if kerberos_conf.kdc_required_with_sso(plain) else []


def is_winrm_data(plain: Mapping[str, Any]) -> bool:
    return "transport" in plain


def winrm_session_secret(plain: Mapping[str, Any]) -> dict[str, Any]:
    """[infra-S3] What the WinRM session receives (`infra.winrm.auth.plan`)."""
    return {k: plain.get(k) for k in (*WINRM_PLAIN, *WINRM_FIELDS)}


# ====================================================================== [infra-S5] db data
class DbIn(BaseModel):
    """API object of kind `db` (architecture § IT.10.4; the password is write-only: omitted /
    null keep, "" clears). `encrypt: "strict"` parses and is refused by `prepare_db`
    (`strict_not_supported`), so the answer names the reason, not a schema error."""

    model_config = ConfigDict(extra="forbid")

    auth: Literal["sql", "kerberos", "ntlm", "service_identity"] = "sql"
    username: str | None = Field(default=None, max_length=256)
    password: str | None = Field(default=None, max_length=1024)
    realm: str | None = Field(default=None, max_length=255)
    kdc: list[str] | None = Field(default=None, max_length=4)
    spn_host: str | None = Field(default=None, max_length=253)
    port: int | None = Field(default=None, ge=1, le=65535, strict=True)
    instance: str | None = Field(default=None, max_length=128)
    use_browser: bool = Field(default=False, strict=True)
    encrypt: Literal["mandatory", "strict"] = "mandatory"
    verify_tls: bool = Field(default=True, strict=True)
    ca_pem: str | None = Field(default=None, max_length=CA_PEM_MAX)
    pinned_sha256: str | None = Field(default=None, max_length=128)


# every plain (non-secret) field; each one decides where or how the password travels (NL-1)
DB_PLAIN = (
    "auth", "username", "realm", "kdc", "spn_host", "port", "instance", "use_browser", "encrypt",
    "verify_tls", "ca_pem", "pinned_sha256",
)  # fmt: skip
# NL-1: the fields a test may change while still sending the stored password (an allow-list:
# a new field defaults to "type the secret again"). Empty: every `db` field affects the target
# (host / port / instance / Browser), the method (auth, the account, realm / KDC / SPN) or the
# protection of the secret in transit (encryption, TLS check / CA / pin).
DB_TEST_MAY_DIFFER: frozenset[str] = frozenset()
# SQL Server instance names: letters, digits, `_`, `$`, `#`, `-` (first a letter or `_`), ≤ 16
# in SQL Server itself; ≤ 128 accepted here (the column width), never interpolated anywhere.
_INSTANCE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#-]{0,127}$")


def prepare_db(
    incoming: DbIn, plain_stored: Mapping[str, Any] | None, loc: tuple[str, ...]
) -> dict[str, Any]:
    """`prepare` of kind `db` (data-model § Credential kind `db`): every `422` with its `loc`
    (`strict_not_supported`, `not_available_here`, required fields per auth, the TLS rule, KDC
    hosts through the egress rules, the instance name). `ntlm` while `infra_ntlm_allowed` is OFF
    is refused by `check_policy` (it reads a setting; save time only: a credential saved while
    NTLM was allowed is kept, and its collection is refused with the named reason
    `ntlm_disabled` while the protection is OFF)."""
    from netmon.api.common import merge_secret
    from netmon.api.errors import ApiError

    stored = dict(plain_stored or {})
    given = incoming.model_fields_set
    out: dict[str, Any] = {
        k: (getattr(incoming, k) if k in given else stored.get(k, DbIn.model_fields[k].default))
        for k in DB_PLAIN
    }
    out["password"] = merge_secret(
        incoming.password if "password" in given else None, stored.get("password")
    )
    for k in ("username", "realm", "spn_host", "instance", "ca_pem", "pinned_sha256"):
        if isinstance(out[k], str):
            out[k] = out[k].strip() or None
    out["kdc"] = [h.strip() for h in out["kdc"] or [] if str(h).strip()] or None
    if not isinstance(out["port"], int) or not 1 <= out["port"] <= 65535:
        out["port"] = None  # null = 1433, or the SQL Browser's answer with `use_browser`
    out["use_browser"] = bool(out["use_browser"])
    out["verify_tls"] = bool(out["verify_tls"])
    if out["encrypt"] == "strict":
        msg = (
            "TDS 8 strict encryption is not supported by the SQL Server client library used "
            "by NetworkMonitor; use mandatory encryption"
        )
        raise ApiError(422, "strict_not_supported", msg, [{"loc": [*loc, "encrypt"], "msg": msg}])
    out["encrypt"] = "mandatory"
    if out["instance"] is not None and not _INSTANCE_RE.match(out["instance"]):
        raise _err(loc, "instance", "not a SQL Server instance name")
    auth = out["auth"]
    if auth == "service_identity":
        from netmon.infra.servers.capabilities import require_service_identity

        require_service_identity()
    else:
        if not out["username"]:
            raise _err(loc, "username", f"{auth} authentication needs a username")
        if not out["password"]:
            raise _err(loc, "password", f"{auth} authentication needs a password")
    for i, host in enumerate(out["kdc"] or []):
        _check_kdc(host, [*loc, "kdc", i])
    _tls(out, loc)
    return out


# [infra-S5] network lead (b): the refusal names the setting and where it is turned on
NTLM_DISABLED_L10N = {
    "en": "NTLM is turned off: allow it under Settings › Features › Protections (“Allow NTLM”, "
    "infra_ntlm_allowed), or use SQL or Kerberos authentication",
    "he": "‏NTLM כבוי: יש להפעיל אותו בהגדרות › תכונות › הגנות („אפשר NTLM”, "
    "infra_ntlm_allowed), או להשתמש באימות SQL או Kerberos",
}


async def check_policy(session: Any, kind: str, plain: Mapping[str, Any]) -> None:
    """[infra-S5] The save-time rules that read a setting (called after `prepare` by the profile
    and node-credential writes): a `db` or `winrm` credential with `auth: ntlm` while
    `infra_ntlm_allowed` is OFF → `422 ntlm_disabled` naming the setting (network lead: saving
    a credential that is certain to be refused at connect would be a silent trap). Both auth
    layers also refuse NTLM at connect while OFF (winrm since S3-02), so a credential saved
    while it was allowed is kept and fails visibly with the same reason."""
    if kind not in (DB, WINRM) or plain.get("auth") != "ntlm":
        return
    from netmon.api.errors import ApiError
    from netmon.services import settings as settings_svc

    if not bool(await settings_svc.get(session, "infra_ntlm_allowed")):
        l10n = NTLM_DISABLED_L10N
        raise ApiError(
            422,
            "ntlm_disabled",
            l10n["en"],
            [{"loc": ["body", "credentials", "auth"], "msg": l10n["en"], "message_l10n": l10n,
              "setting": "infra_ntlm_allowed"}],
        )  # fmt: skip


def is_db_data(plain: Mapping[str, Any]) -> bool:
    return "encrypt" in plain


def db_warnings(plain: Mapping[str, Any]) -> list[str]:
    """[infra-S5] `warnings` of a db credential: `kdc_required_with_sso` (Kerberos, as S3) and
    `browser_ignored` (`use_browser` with a port: the port wins)."""
    from netmon import kerberos_conf

    out = ["kdc_required_with_sso"] if kerberos_conf.kdc_required_with_sso(plain) else []
    if plain.get("use_browser") and plain.get("port"):
        out.append("browser_ignored")
    return out


def db_out(plain: Mapping[str, Any], bad: bool) -> dict[str, Any]:
    """API shape of a `db` credential (the password write-only)."""
    return {
        **{k: plain.get(k) for k in DB_PLAIN},
        "auth": plain.get("auth") or "sql",
        "kdc": list(plain.get("kdc") or []),
        "use_browser": bool(plain.get("use_browser", False)),
        "encrypt": "mandatory",
        "verify_tls": bool(plain.get("verify_tls", True)),
        "password": None,
        "password_set": bool(plain.get("password")),
        "credentials_unreadable": bad,
        "warnings": db_warnings(plain),
    }


def db_session_secret(plain: Mapping[str, Any]) -> dict[str, Any]:
    """[infra-S5] What the SQL session receives (`infra/sql`): every plain field and the
    password. `port` None = 1433, or the SQL Browser's answer when `use_browser` (a set port
    wins over the Browser)."""
    return {**{k: plain.get(k) for k in DB_PLAIN}, "password": plain.get("password")}


def db_port(plain: Mapping[str, Any]) -> int | None:
    """The TCP port a `db` credential connects to: its port; None = ask the SQL Browser
    (`use_browser` without a port); else 1433."""
    if plain.get("port"):
        return int(plain["port"])
    return None if plain.get("use_browser") else DB_DEFAULT_PORT


def _db_overrides(
    plain: Mapping[str, Any], port: int | None, instance: str | None
) -> dict[str, Any]:
    """The request's `port` / `instance` (connection test body) over the credential."""
    out = dict(plain)
    if port is not None:
        out["port"] = port
    if instance is not None:
        out["instance"] = instance.strip() or None
    return out


def _secret_required(changed: list[str], from_store: list[str], why: str) -> Exception:
    from netmon.api.errors import ApiError

    detail = f" ({why}: {', '.join(changed)})" if changed else f" ({why})"
    return ApiError(
        422,
        "secret_required",
        "Enter the secret again to test with these values" + detail,
        [
            {"loc": ["body", "credentials", f], "msg": "required for these values"}
            for f in from_store
        ],
    )


def db_merge_gate(
    eff: Mapping[str, Any],
    credentials: Mapping[str, Any] | None,
    port: int | None,
    instance: str | None,
    loc: tuple[str, ...] = ("body", "credentials"),
) -> dict[str, Any]:
    """NL-1 (pure): the values to test with when `eff` (a stored `db` credential, plaintext) is
    the credential the target may use: the request's unsaved `credentials` and its `port` /
    `instance` over it. If the stored password would be sent (not typed in `credentials`) and
    any value of `DB_PLAIN` differs from the stored one (outside `DB_TEST_MAY_DIFFER`) →
    `422 secret_required` naming the secret. A typed password (or none stored) sends nothing
    stored, so any change is fine."""
    from netmon.services import conn_profiles as cp

    raw = dict(credentials or {})
    typed = {f for f in DB_FIELDS if raw.get(f) is not None}
    from_store = [f for f in DB_FIELDS if eff.get(f) and f not in typed]
    incoming = cp.validate_credentials(DB, raw, loc)
    merged = _db_overrides(prepare_db(incoming, eff, loc), port, instance)
    if from_store:
        changed = [
            k for k in DB_PLAIN if merged.get(k) != eff.get(k) and k not in DB_TEST_MAY_DIFFER
        ]
        if changed:
            raise _secret_required(changed, from_store, "they change how the stored secret is sent")
    return merged


async def db_test_form(
    session: Any,
    *,
    device_id: int | None,
    host: str | None,
    credentials: Mapping[str, Any] | None,
    port: int | None,
    instance: str | None,
) -> dict[str, Any]:
    """NL-1: the plaintext `db` credential an unsaved-profile connection test uses
    (`POST /api/connection-profiles/test`, kind `db`). A device target: the device's effective
    `db` credential (`resolve_device`) with the request's values over it through
    `db_merge_gate` (none and no `credentials` → `422 no_credentials`). A typed host never gets
    a stored secret: the unsaved values only (the password typed). Raises before any
    connection."""
    from netmon.api.errors import ApiError, not_found, validation_error
    from netmon.models import Device

    loc = ("body", "credentials")
    if device_id is not None and host is None:
        d = await session.get(Device, device_id)
        if d is None:
            raise not_found("Device")
        res = await resolve_device(session, d, DB)
        eff = await open_handle(session, res.handle) if res.handle is not None else None
        if eff is not None:
            return db_merge_gate(eff, credentials, port, instance, loc)
        if credentials is None:
            raise ApiError(
                422, "no_credentials", "No database credentials: enter them, or assign a profile"
            )
    if credentials is None:
        raise validation_error(list(loc), "Field required")
    from netmon.services import conn_profiles as cp

    incoming = cp.validate_credentials(DB, dict(credentials), loc)
    return _db_overrides(prepare_db(incoming, None, loc), port, instance)


def db_profile_test_form(
    stored_plain: Mapping[str, Any],
    credentials: Mapping[str, Any] | None,
    port: int | None,
    instance: str | None,
) -> dict[str, Any]:
    """NL-1: the plaintext `db` credential a saved profile's test uses (`POST
    /api/connection-profiles/{id}/test`), after the target check (`_check_node_secret_target`:
    the stored secret only to a device whose effective `db` credential the profile is): the
    request's values over the profile through `db_merge_gate`."""
    return db_merge_gate(stored_plain, credentials, port, instance)


def seal(plain: Mapping[str, Any], owner: str) -> dict[str, Any]:
    """Stored form: encrypted copies only (no older release reads these rows)."""
    key = secretbox.state()[0]
    if not key:
        raise RuntimeError("secret.key is not configured")
    out: dict[str, Any] = secretbox.seal_with(
        key, dict(plain), SECRET_FIELDS, owner, keep_plaintext=False
    )
    return out


def open_data(stored: Any, owner: str) -> tuple[dict[str, Any], bool]:
    """(plaintext, unreadable)."""
    if not isinstance(stored, dict):
        return {}, False
    plain, bad = secretbox.open_ex(stored, SECRET_FIELDS, owner)
    return dict(plain), bad


def out(stored: Any, owner: str) -> dict[str, Any] | None:
    """API shape: secrets null with `<field>_set`; `credentials_unreadable` as SNMP."""
    if not isinstance(stored, dict):
        return None
    plain, bad = open_data(stored, owner)
    if is_db_data(stored):  # [infra-S5] `encrypt` stored in clear
        return db_out(plain, bad)
    if is_winrm_data(stored):  # [infra-S3] `transport` stored in clear
        return {
            **{k: plain.get(k) for k in WINRM_PLAIN},
            "auth": plain.get("auth") or "kerberos",
            "kdc": list(plain.get("kdc") or []),
            "verify_tls": bool(plain.get("verify_tls", True)),
            "password": None,
            "password_set": bool(plain.get("password")),
            "keytab": None,
            "keytab_set": bool(plain.get("keytab")),
            "keytab_principals": keytab_principals(plain.get("keytab")),
            "client_key_pem": None,
            "client_key_set": bool(plain.get("client_key_pem")),
            "credentials_unreadable": bad,
            "warnings": winrm_warnings(plain),  # [infra-S3] api.md (b7346f3)
        }
    if is_storage_data(stored):  # [infra-S2] `auth` / `port` stored in clear
        return {
            "auth": "basic",
            "username": plain.get("username"),
            "password": None,
            "password_set": bool(plain.get("password")),
            "port": int(plain.get("port") or STORAGE_DEFAULT_PORT),
            "verify_tls": bool(plain.get("verify_tls", True)),
            "ca_pem": plain.get("ca_pem"),
            "pinned_sha256": plain.get("pinned_sha256"),
            "credentials_unreadable": bad,
        }
    if is_vsphere_data(stored):  # [infra-S1] `port` is stored in clear
        return {
            "username": plain.get("username"),
            "password": None,
            "password_set": bool(plain.get("password")),
            "port": int(plain.get("port") or VSPHERE_DEFAULT_PORT),
            "verify_tls": bool(plain.get("verify_tls", True)),
            "ca_pem": plain.get("ca_pem"),
            "pinned_sha256": plain.get("pinned_sha256"),
            "credentials_unreadable": bad,
        }
    res: dict[str, Any] = {
        "auth": plain.get("auth", "none"),
        "username": plain.get("username"),
        "verify_tls": bool(plain.get("verify_tls", True)),
        "ca_pem": plain.get("ca_pem"),
        "pinned_sha256": plain.get("pinned_sha256"),
    }
    for f in HTTP_API_FIELDS:
        res[f] = None
        res[f"{f}_set"] = bool(plain.get(f))
    res["credentials_unreadable"] = bad
    return res


def audit_view(stored: Any, owner: str) -> dict[str, Any] | None:
    """For the audit diff only: every declared secret field of the kind is written as "***"."""
    if not isinstance(stored, dict):
        return None
    plain = open_data(stored, owner)[0]
    if (
        is_vsphere_data(plain)
        or is_storage_data(plain)
        or is_winrm_data(plain)
        or is_db_data(plain)  # [infra-S5]
    ) and "username" in plain:
        # [infra-S1] api.md § Audit actions: the vSphere account's username is not logged
        # either; under an `_enc` name the audit still sees a change but writes "***"
        plain["username_enc"] = plain.pop("username")
    # [infra-S3] the kind's declared secret fields (keytab, client_key_pem, ...) are masked by
    # the audit itself (KindSpec.secret_fields -> audit.register_secret_fields / secret_keys)
    return plain


def version_of(stored: Any) -> int:
    """A change counter of the stored data (sessions reopen when the credential changes)."""
    raw = json.dumps(stored, sort_keys=True, default=str).encode()
    return int.from_bytes(hashlib.sha256(raw).digest()[:4], "big")


# ====================================================================== resolver
@dataclass(frozen=True)
class Resolved:
    """The effective credential of a (device, kind): `handle` None = none resolves."""

    handle: CredentialHandle | None
    name: str | None  # profile name, or "device" / "group <name>" for manual data
    origin: dict[str, Any]


async def resolve_device(session: Any, device: Any, kind: str) -> Resolved:
    from netmon.services import conn_profiles as cp

    res = await cp.resolve_device(session, kind, device)
    origin = cp.origin_of(res, cp.ChainNode("device", int(device.id)))
    if res.mode == "profile" and res.profile is not None:
        h = CredentialHandle(kind, f"profile:{res.profile_id}", version_of(res.stored))
        return Resolved(h, res.profile.name, origin)
    if res.mode == "manual" and isinstance(res.stored, dict) and res.stored.get("row_id"):
        h = CredentialHandle(
            kind, f"node:{res.stored['row_id']}", version_of(res.stored.get("data"))
        )
        where = "device" if res.node is not None and res.node.type == "device" else "group"
        name = f"manual ({where})" if where == "device" else f"manual (group {res.node.name})"
        return Resolved(h, name, origin)
    return Resolved(None, None, origin)


async def open_handle(session: Any, handle: CredentialHandle) -> dict[str, Any] | None:
    """The secret of a handle (plaintext; never logged). None when it no longer exists or
    cannot be decrypted."""
    from sqlalchemy import text

    kind, _, sid = handle.ref.partition(":")
    if not sid.isdigit():
        return None
    if kind == "profile":
        row = (
            await session.execute(
                text("SELECT data FROM connection_profiles WHERE id = :i AND kind = :k"),
                {"i": int(sid), "k": handle.kind},
            )
        ).first()
        owner = profile_owner(int(sid))
    elif kind == "node":
        row = (
            await session.execute(
                text("SELECT data FROM node_credentials WHERE id = :i AND kind = :k"),
                {"i": int(sid), "k": handle.kind},
            )
        ).first()
        owner = node_owner(int(sid))
    else:
        return None
    if row is None:
        return None
    plain, bad = open_data(row.data, owner)
    if bad:
        return None
    if handle.kind == VSPHERE:  # [infra-S1]
        return vsphere_session_secret(plain)
    if handle.kind == STORAGE_API:  # [infra-S2]
        return storage_session_secret(plain)
    if handle.kind == WINRM:  # [infra-S3]
        return winrm_session_secret(plain)
    if handle.kind == DB:  # [infra-S5]
        return db_session_secret(plain)
    return session_secret(plain)


def vsphere_session_secret(plain: Mapping[str, Any]) -> dict[str, Any]:
    """[infra-S1] What the vSphere session receives: login, port and the TLS settings."""
    return {
        "username": plain.get("username") or "",
        "password": plain.get("password") or "",
        "port": int(plain.get("port") or VSPHERE_DEFAULT_PORT),
        "verify_tls": bool(plain.get("verify_tls", True)),
        "ca_pem": plain.get("ca_pem"),
        "pinned_sha256": plain.get("pinned_sha256"),
    }


def storage_session_secret(plain: Mapping[str, Any]) -> dict[str, Any]:
    """[infra-S2] What a `storage_api` session receives: basic login, port and the TLS
    settings (the pin is checked before any HTTP byte, so the password never reaches an
    unpinned server)."""
    return {
        "auth": "basic",
        "username": plain.get("username") or "",
        "password": plain.get("password") or "",
        "port": int(plain.get("port") or STORAGE_DEFAULT_PORT),
        "verify_tls": bool(plain.get("verify_tls", True)),
        "ca_pem": plain.get("ca_pem"),
        "pinned_sha256": plain.get("pinned_sha256"),
    }


def session_secret(plain: Mapping[str, Any]) -> dict[str, Any]:
    """What `HttpSession.open` receives: auth fields by mode, plus TLS settings."""
    out: dict[str, Any] = {
        "verify_tls": bool(plain.get("verify_tls", True)),
        "ca_pem": plain.get("ca_pem"),
        "pinned_sha256": plain.get("pinned_sha256"),
    }
    auth = plain.get("auth", "none")
    if auth == "basic":
        out["username"] = plain.get("username") or ""
        out["password"] = plain.get("password") or ""
    elif auth == "bearer":
        out["token"] = plain.get("token") or ""
    return out


def handle_name_key(ref: str | None) -> tuple[str, int] | None:
    if not ref:
        return None
    kind, _, sid = ref.partition(":")
    return (kind, int(sid)) if sid.isdigit() else None


async def credential_labels(session: Any, refs: set[str]) -> dict[str, dict[str, str]]:
    """ref -> display name in en / he (`infra.texts.credential_label`): a profile's name; manual
    credentials "manual (device)" / "manual (group X)" and their Hebrew."""
    from sqlalchemy import text

    from netmon.infra import texts

    out: dict[str, dict[str, str]] = {}
    pids = [k[1] for r in refs if (k := handle_name_key(r)) and k[0] == "profile"]
    nids = [k[1] for r in refs if (k := handle_name_key(r)) and k[0] == "node"]
    if pids:
        for r in await session.execute(
            text("SELECT id, name FROM connection_profiles WHERE id = ANY(:i)"), {"i": pids}
        ):
            out[f"profile:{r.id}"] = texts.credential_label("profile", str(r.name))
    if nids:
        for r in await session.execute(
            text(
                "SELECT n.id, n.device_id, g.name FROM node_credentials n "
                "LEFT JOIN groups g ON g.id = n.group_id WHERE n.id = ANY(:i)"
            ),
            {"i": nids},
        ):
            out[f"node:{r.id}"] = (
                texts.credential_label("device", None)
                if r.device_id is not None
                else texts.credential_label("group", r.name)
            )
    return out


async def credential_names(session: Any, refs: set[str]) -> dict[str, str]:
    """ref -> display name (profile name; "manual (device)" / "manual (group X)")."""
    return {k: v["en"] for k, v in (await credential_labels(session, refs)).items()}


# ====================================================================== back-off (pure)
@dataclass(frozen=True)
class BackoffSettings:
    enabled: bool = True
    failures: int = 2
    initial_s: int = 3600
    max_s: int = 86_400
    targets: int = 5
    window_s: int = 600

    @classmethod
    def from_values(cls, v: Mapping[str, Any]) -> BackoffSettings:
        return cls(
            enabled=bool(v.get("infra_auth_backoff_enabled", True)),
            failures=int(v.get("infra_auth_backoff_failures", 2)),
            initial_s=int(v.get("infra_auth_backoff_initial_s", 3600)),
            max_s=int(v.get("infra_auth_backoff_max_s", 86_400)),
            targets=int(v.get("infra_auth_backoff_targets", 5)),
            window_s=int(v.get("infra_auth_backoff_window_s", 600)),
        )


@dataclass(frozen=True)
class PairState:
    """The back-off part of one `infra_collection_state` row."""

    auth_failures: int = 0
    backoff_until: datetime | None = None


def backoff_length(failures: int, s: BackoffSettings) -> int:
    """Seconds of back-off after `failures` consecutive authentication failures (0 below the
    threshold): initial, doubling each further failure, capped at the maximum."""
    if failures < s.failures:
        return 0
    steps = min(failures - s.failures, 32)
    return int(min(s.max_s, s.initial_s * (2**steps)))


def next_state(
    state: PairState, outcome: str, error_class: str | None, now: datetime, s: BackoffSettings
) -> PairState:
    """The pair's state after one collection. `outcome`: "ok" | "partial" | "failed";
    only `error_class == "auth_failed"` counts (timeouts, `no_credentials`, … never do)."""
    if outcome != "failed":
        return PairState(0, None)
    if error_class != "auth_failed":
        return PairState(state.auth_failures, state.backoff_until)
    n = min(state.auth_failures + 1, 32767)
    if not s.enabled:
        return PairState(n, None)
    length = backoff_length(n, s)
    return PairState(n, now + timedelta(seconds=length) if length else None)


def global_pause(failed_targets: int, s: BackoffSettings) -> bool:
    """One credential failing on more devices than `targets` within the window."""
    return s.enabled and failed_targets > s.targets


def paused_message(source_label: str, until: datetime | None, now: datetime) -> str:
    """ "HTTP authentication failed — paused 1 h to avoid locking the account"."""
    if until is None:
        return f"{source_label} authentication failed"
    secs = max(0, int((until - now).total_seconds()))
    if secs >= 3600:
        span = f"{round(secs / 3600, 1):g} h"
    elif secs >= 60:
        span = f"{secs // 60} min"
    else:
        span = f"{secs} s"
    return f"{source_label} authentication failed — paused {span} to avoid locking the account"


def fingerprint(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()


def pem_to_der(pem: str) -> bytes:
    body = "".join(
        line for line in pem.strip().splitlines() if line and not line.startswith("-----")
    )
    return base64.b64decode(body)


async def runner_credentials(
    session: Any, device: Any, sources: list[str]
) -> tuple[dict[str, CredentialHandle | None], dict[str, str]]:
    """[F0-08 / QA D2] The credentials a dry-run preview or a version probe uses: per source,
    the resolver's handle (never a secret; the same `resolve_device` the collector uses), and
    the sources whose credential is paused by the authentication back-off, with the paused
    message. A paused source is NOT tried (a preview must not add failed logins against an
    account the back-off protects); its queries read `denied` with that message."""
    from datetime import UTC

    from netmon.infra import backoff
    from netmon.infra.bindings.service import SOURCE_LABELS

    handles: dict[str, CredentialHandle | None] = {}
    blocked: dict[str, str] = {}
    now = datetime.now(UTC)
    bs = None
    for src in sources:
        kind = SOURCE_KIND.get(src)
        if kind is None:
            continue
        handle = (await resolve_device(session, device, kind)).handle
        handles[src] = handle
        if handle is None:
            continue
        if bs is None:
            bs = await backoff.settings(session)
        block = await backoff.blocked(session, int(device.id), src, handle.ref, now, bs.enabled)
        if block is not None:
            blocked[src] = paused_message(SOURCE_LABELS.get(src, src), block.until, now)
    return handles, blocked


def opener(rt: Any) -> Any:
    """`open_credential` for a Runner: the secret of a handle, read in its own session (in this
    process; never logged, never in a job or a response)."""

    async def open_(handle: CredentialHandle) -> dict[str, Any] | None:
        async with rt.sessionmaker() as session:
            return await open_handle(session, handle)

    return open_
