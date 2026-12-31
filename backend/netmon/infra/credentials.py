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
LDAP = "ldap"  # [infra-S6]
LDAP_FIELDS = ("password",)
PSRP = "psrp"  # [infra-S6]
PSRP_FIELDS = ("password", "keytab")
SSH = "ssh"  # [1.11 stage E] the [3] SSH credential (a column kind, not a node-table one)
IPMI = "ipmi"  # [1.11 stage E]
IPMI_FIELDS = ("password",)
IPMI_DEFAULT_PORT = 623
IPMI_CIPHER_SUITES = (3, 8, 12, 17)  # RAKP-HMAC-SHA1 / -SHA256 with AES-128; 0 (none) refused
IPMI_DEFAULT_CIPHER = 17
# [1.11 stage E] a manual SSH credential has no row of its own: its handle names the node
SSH_DEVICE_REF = "sshdev"
SSH_GROUP_REF = "sshgrp"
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
    "ldap": LDAP,  # [infra-S6]
    "psrp": PSRP,  # [infra-S6]
    # [1.11 stage E] the Linux collector signs in with the device's SSH credential (the config
    # backup's kind, sealed with its [3] form); Redfish with its HTTPS API credential (basic login)
    "ssh": SSH,
    "redfish": HTTP_API,
    "ipmi": IPMI,
}
# [infra-S2] lead ruling (QA S2-05 defect): a node-table kind gated on its own area (profiles and
# node credentials alike); a kind without an entry (F0's `http_api`) on any infra area
KIND_FEATURE: dict[str, str] = {
    VSPHERE: "infra_virtualization",
    STORAGE_API: "infra_storage",
    WINRM: "infra_servers",  # [infra-S3]
    DB: "infra_applications",  # [infra-S5]
    LDAP: "infra_applications",  # [infra-S6]
    PSRP: "infra_mgmt_cmdlets",  # [infra-S6] option B
    IPMI: "ipmi",  # [1.11 stage E] its collector switch (with "Server and hardware collectors")
}
PIN_RE = re.compile(r"^[0-9a-f]{64}$")
CA_PEM_MAX = 65_536


def require_kind(rt: Any, kind: str) -> None:
    """`409 feature_disabled` while the area owning a node-table kind is OFF (`details`: that
    feature); F0's generic kinds: while every infra area is OFF (`require_infra`). For writes
    and tests only: existing profiles stay readable and deletable."""
    from netmon.infra.bindings.service import require_feature, require_infra

    feature = KIND_FEATURE.get(kind)
    if kind == PSRP:  # [infra-S6] option B lives inside the applications area: both ON
        require_feature(rt, "infra_applications")
    if feature is None:
        require_infra(rt)
    else:
        require_feature(rt, feature)


def kind_listed(rt: Any, kind: str) -> bool:
    """[1.11 stage E] A kind that belongs to a collector switch (`ipmi`) is listed only while the
    switch is ON (with its parent), so the lists stay as they were with every switch OFF."""
    feature = KIND_FEATURE.get(kind)
    if feature not in ("hyperv", "linux_ssh", "redfish", "ipmi"):
        return True
    features = getattr(rt, "features", None)
    return bool(features is not None and features.enabled(feature))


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
    if isinstance(incoming, LdapIn):  # [infra-S6]
        return prepare_ldap(incoming, plain_stored, loc)
    if isinstance(incoming, PsrpIn):  # [infra-S6]
        return prepare_psrp(incoming, plain_stored, loc)
    if isinstance(incoming, IpmiIn):  # [1.11 stage E]
        return prepare_ipmi(incoming, plain_stored, loc)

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
    if kind == LDAP:  # [infra-S6] the login settings must be usable (LDAPS / StartTLS + bind)
        if plain.get("source") == "login_settings" and await login_settings_secret(session) is None:
            raise _login_settings_error()
        return
    if kind == PSRP:  # [infra-S6] owner item 28: HTTPS only while the protection is ON
        if plain.get("transport") == "http":
            from netmon.api.errors import ApiError
            from netmon.services import settings as settings_svc

            if bool(await settings_svc.get(session, "infra_exchange_psrp_https_only")):
                l10n = HTTPS_REQUIRED_L10N
                raise ApiError(
                    422,
                    "https_required",
                    l10n["en"],
                    [{"loc": ["body", "credentials", "transport"], "msg": l10n["en"],
                      "message_l10n": l10n, "setting": "infra_encrypted_transport_only"}],
                )  # fmt: skip
        return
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


# ====================================================================== [infra-S6] ldap data
class LdapIn(BaseModel):
    """API object of kind `ldap` (architecture § IT.11.4; the password is write-only: omitted /
    null keep, "" clears). `security` parses any short text so a plain-LDAP value is refused by
    name (`plain_ldap_refused`), not as a schema error."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["credential", "login_settings"] = "credential"
    hosts: list[str] | None = Field(default=None, max_length=4)
    domain: str | None = Field(default=None, max_length=253)
    security: str = Field(default="ldaps", max_length=16)
    port: int | None = Field(default=None, ge=1, le=65535, strict=True)
    username: str | None = Field(default=None, max_length=256)
    password: str | None = Field(default=None, max_length=1024)
    verify_tls: bool = Field(default=True, strict=True)
    ca_pem: str | None = Field(default=None, max_length=CA_PEM_MAX)
    pinned_sha256: str | None = Field(default=None, max_length=128)


# every plain (non-secret) field; each one decides where or how the password travels (NL-1)
LDAP_PLAIN = (
    "source", "hosts", "domain", "security", "port", "username", "verify_tls", "ca_pem",
    "pinned_sha256",
)  # fmt: skip
LDAP_SECURITIES = ("ldaps", "starttls")
# NL-1: the fields a test may change while still sending the stored password (allow-list).
# Empty: every `ldap` field decides the target (hosts / domain / port), the account or the
# protection of the secret in transit (security, TLS check / CA / pin).
LDAP_TEST_MAY_DIFFER: frozenset[str] = frozenset()
_HOST_RE = re.compile(r"^[A-Za-z0-9._-]{1,253}$|^[0-9A-Fa-f:.]{2,45}$")
_DNS_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})+$")
UPN_RE = re.compile(r"^[^@\s\\/]{1,128}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})+$")
PLAIN_LDAP_L10N = {
    "en": "Plain LDAP is not allowed: use LDAPS or StartTLS",
    "he": "LDAP ללא הצפנה אינו מותר: יש להשתמש ב-LDAPS או StartTLS",
}


def _plain_ldap(loc: tuple[str, ...]) -> Exception:
    from netmon.api.errors import ApiError

    return ApiError(
        422,
        "plain_ldap_refused",
        PLAIN_LDAP_L10N["en"],
        [{"loc": [*loc, "security"], "msg": PLAIN_LDAP_L10N["en"],
          "message_l10n": PLAIN_LDAP_L10N}],
    )  # fmt: skip


def prepare_ldap(
    incoming: LdapIn, plain_stored: Mapping[str, Any] | None, loc: tuple[str, ...]
) -> dict[str, Any]:
    """`prepare` of kind `ldap` (data-model § Credential kind `ldap`): `credential` needs
    `hosts` (1-4) or `domain` (not both), a UPN and a password; `login_settings` takes no other
    field (its connection is the AD login settings', checked by `check_policy`); plain LDAP →
    `422 plain_ldap_refused`; the TLS rule (`verify_tls: false` only with a pin)."""
    from netmon.api.common import merge_secret

    stored = dict(plain_stored or {})
    given = incoming.model_fields_set
    out: dict[str, Any] = {
        k: (getattr(incoming, k) if k in given else stored.get(k, LdapIn.model_fields[k].default))
        for k in LDAP_PLAIN
    }
    out["password"] = merge_secret(
        incoming.password if "password" in given else None, stored.get("password")
    )
    if out["source"] == "login_settings":
        extra = [
            k
            for k in ("hosts", "domain", "port", "username", "password", "ca_pem", "pinned_sha256")
            if k in given and getattr(incoming, k) not in (None, "", [])
        ]
        if "security" in given and incoming.security != "ldaps":
            extra.append("security")
        if "verify_tls" in given and incoming.verify_tls is not True:
            extra.append("verify_tls")
        if extra:
            raise _err(loc, extra[0], "not allowed with source login_settings")
        return {
            "source": "login_settings", "hosts": None, "domain": None, "security": "ldaps",
            "port": None, "username": None, "password": None, "verify_tls": True,
            "ca_pem": None, "pinned_sha256": None,
        }  # fmt: skip
    sec = str(out["security"] or "").strip().lower()
    if sec not in LDAP_SECURITIES:
        raise _plain_ldap(loc)
    out["security"] = sec
    for k in ("domain", "username", "ca_pem", "pinned_sha256"):
        if isinstance(out[k], str):
            out[k] = out[k].strip() or None
    out["hosts"] = [str(h).strip() for h in out["hosts"] or [] if str(h).strip()] or None
    if out["hosts"] and out["domain"]:
        raise _err(loc, "domain", "name the directory servers or the domain, not both")
    if not out["hosts"] and not out["domain"]:
        raise _err(loc, "hosts", "name 1 to 4 directory servers, or the domain")
    if out["hosts"] and len(out["hosts"]) > 4:
        raise _err(loc, "hosts", "at most 4 directory servers")
    for i, host in enumerate(out["hosts"] or []):
        if not _HOST_RE.match(host):
            raise _loc_err(loc, ["hosts", i], "not a host name or address")
        _check_kdc(host, [*loc, "hosts", i])  # the egress rules on the name (NL-2 at save)
    if out["domain"] is not None:
        out["domain"] = out["domain"].rstrip(".").lower()
        if not _DNS_RE.match(out["domain"]):
            raise _err(loc, "domain", "not a DNS domain name")
    if not isinstance(out["port"], int) or not 1 <= out["port"] <= 65535:
        out["port"] = None  # null = 636 (LDAPS) / 389 (StartTLS)
    if not out["username"] or not UPN_RE.match(out["username"]):
        raise _err(loc, "username", "a user principal name (user@domain) is required")
    if not out["password"]:
        raise _err(loc, "password", "a password is required")
    out["verify_tls"] = bool(out["verify_tls"])
    _tls(out, loc)
    return out


def _loc_err(loc: tuple[str, ...], tail: list[Any], msg: str) -> Exception:
    from netmon.api.errors import ApiError

    return ApiError(
        422, "validation_error", "Request validation failed", [{"loc": [*loc, *tail], "msg": msg}]
    )


LOGIN_SETTINGS_NOT_CONFIGURED_L10N = {
    "en": "The AD login settings are not configured with LDAPS or StartTLS and a bind account "
    "(Settings › Active Directory)",
    "he": "הגדרות ההתחברות ל-AD אינן מוגדרות עם LDAPS או StartTLS וחשבון התחברות "
    "(הגדרות › Active Directory)",
}


def _login_settings_error(loc: tuple[str, ...] = ("body", "credentials")) -> Exception:
    from netmon.api.errors import ApiError

    l10n = LOGIN_SETTINGS_NOT_CONFIGURED_L10N
    return ApiError(
        422,
        "login_settings_not_configured",
        l10n["en"],
        [{"loc": [*loc, "source"], "msg": l10n["en"], "message_l10n": l10n}],
    )


async def login_settings_secret(session: Any) -> dict[str, Any] | None:
    """[infra-S6] The AD login settings' own connection in the `ldap` session fields (servers or
    domain, security, TLS check, the bind name and its stored password); None when they are
    absent, not LDAPS / StartTLS, or have no readable bind password. Read only, never changed;
    the stored password goes only to the login settings' own servers (NL-1)."""
    from netmon.auth import ldap_config, ldap_pure
    from netmon.services import settings as settings_svc

    key = secretbox.state()[0]
    stored = await settings_svc.get(session, "ldap")
    raw = ldap_config.normalize(stored)
    if str(raw.get("security") or "") not in LDAP_SECURITIES or not key:
        return None
    cfg = ldap_config.to_config(stored, key)
    if cfg.bind_password_unreadable or not cfg.bind_password or not cfg.bind_dn:
        return None
    hosts: list[str] = []
    port: int | None = None
    for srv in cfg.servers[:4]:
        try:
            host, p = ldap_pure.parse_server(srv, cfg.security)
        except ValueError:
            continue
        hosts.append(host)
        port = port or p  # one port for the list (the first server's)
    if not hosts and not cfg.domain:
        return None
    return {
        "source": "login_settings",
        "hosts": hosts or None,
        "domain": None if hosts else cfg.domain,
        "security": cfg.security,
        "port": port,
        "username": cfg.bind_dn,
        "password": cfg.bind_password,
        "verify_tls": bool(cfg.tls_verify),
        "ca_pem": None,
        "pinned_sha256": None,
    }


def is_ldap_data(plain: Mapping[str, Any]) -> bool:
    return "security" in plain and "source" in plain


def ldap_out(plain: Mapping[str, Any], bad: bool) -> dict[str, Any]:
    """API shape of an `ldap` credential (the password write-only)."""
    return {
        **{k: plain.get(k) for k in LDAP_PLAIN},
        "source": plain.get("source") or "credential",
        "hosts": list(plain.get("hosts") or []) or None,
        "security": plain.get("security") or "ldaps",
        "verify_tls": bool(plain.get("verify_tls", True)),
        "password": None,
        "password_set": bool(plain.get("password")),
        "credentials_unreadable": bad,
    }


def ldap_session_secret(plain: Mapping[str, Any]) -> dict[str, Any]:
    """[infra-S6] What the `ldap` session receives (`infra/ldap/session.py`) for `source:
    credential`; `login_settings` is swapped for the login settings' connection by
    `open_handle`."""
    return {**{k: plain.get(k) for k in LDAP_PLAIN}, "password": plain.get("password")}


def ldap_merge_gate(
    eff: Mapping[str, Any],
    credentials: Mapping[str, Any] | None,
    loc: tuple[str, ...] = ("body", "credentials"),
) -> dict[str, Any]:
    """NL-1 (pure): the values to test with when `eff` (a stored `ldap` credential, plaintext)
    is the credential the target may use, with the request's unsaved `credentials` over it. If
    the stored password would be sent (not typed) and any value of `LDAP_PLAIN` differs from the
    stored one → `422 secret_required`. A typed password sends nothing stored."""
    from netmon.services import conn_profiles as cp

    raw = dict(credentials or {})
    typed = {f for f in LDAP_FIELDS if raw.get(f) is not None}
    from_store = [f for f in LDAP_FIELDS if eff.get(f) and f not in typed]
    if eff.get("source") == "login_settings" and raw.get("source", "login_settings") == (
        "login_settings"
    ):
        from_store = []  # the login settings' own secret: never in the credential
    incoming = cp.validate_credentials(LDAP, raw, loc)
    merged = prepare_ldap(incoming, eff, loc)  # type: ignore[arg-type]
    if from_store:
        changed = [
            k
            for k in LDAP_PLAIN
            if _norm_cmp(k, merged.get(k)) != _norm_cmp(k, eff.get(k))
            and k not in LDAP_TEST_MAY_DIFFER
        ]
        if changed:
            raise _secret_required(changed, from_store, "they change how the stored secret is sent")
    return merged


def _norm_cmp(key: str, v: Any) -> Any:
    if key == "ca_pem":
        return normalise_pem(v)
    if key == "hosts":
        return [str(h).strip().lower() for h in v or []] or None
    if key == "domain" and isinstance(v, str):
        return v.rstrip(".").lower() or None
    return v


async def device_form(
    session: Any,
    kind: str,
    *,
    device_id: int | None,
    host: str | None,
    credentials: Mapping[str, Any] | None,
    port: int | None = None,
) -> dict[str, Any]:
    """NL-1: the plaintext `ldap` / `psrp` credential an unsaved-profile connection test uses.
    There is **no typed host** for these kinds (the `ldap` credential names its DCs; `psrp`
    goes to member servers only): a `host` → `422 secret_required` when a stored secret would
    be used, else a validation error. A device: its effective credential with the request's
    values over it through the merge gate (none and no `credentials` → `422 no_credentials`).
    `port` (the request's) counts as a change of how the secret travels. Raises before any
    connection."""
    from netmon.api.errors import ApiError, not_found, validation_error
    from netmon.models import Device

    loc = ("body", "credentials")
    if host is not None:
        raise validation_error(
            ["body", "host"], f"a {kind} test has no typed host: name the device"
        )
    if device_id is None:
        raise validation_error(["body", "device_id"], "Field required")
    d = await session.get(Device, device_id)
    if d is None:
        raise not_found("Device")
    res = await resolve_device(session, d, kind)
    eff = await open_handle_plain(session, res.handle) if res.handle is not None else None
    gate = ldap_merge_gate if kind == LDAP else psrp_merge_gate
    if eff is not None:
        raw = dict(credentials or {})
        if port is not None:
            raw["port"] = port
        return gate(eff, raw, loc)
    if credentials is None:
        raise ApiError(
            422, "no_credentials", f"No {kind} credentials: enter them, or assign a profile"
        )
    from netmon.services import conn_profiles as cp

    raw = dict(credentials)
    if port is not None:
        raw["port"] = port
    incoming = cp.validate_credentials(kind, raw, loc)
    prep = prepare_ldap if kind == LDAP else prepare_psrp
    return prep(incoming, None, loc)  # type: ignore[arg-type]


def profile_test_form(
    kind: str, stored_plain: Mapping[str, Any], credentials: Mapping[str, Any] | None,
    port: int | None = None,
) -> dict[str, Any]:  # fmt: skip
    """NL-1: a saved `ldap` / `psrp` profile's test (after the target check
    `_check_node_secret_target`): the request's values over the profile through the gate."""
    raw = dict(credentials or {})
    if port is not None:
        raw["port"] = port
    gate = ldap_merge_gate if kind == LDAP else psrp_merge_gate
    return gate(stored_plain, raw)


async def ldap_test_secret(session: Any, form: Mapping[str, Any]) -> dict[str, Any]:
    """[infra-S6] The session secret of an `ldap` test form: `login_settings` → the login
    settings' own connection (`422 login_settings_not_configured` when unusable)."""
    if form.get("source") == "login_settings":
        sec = await login_settings_secret(session)
        if sec is None:
            raise _login_settings_error()
        return sec
    return ldap_session_secret(form)


# ====================================================================== [1.11 stage E] ipmi data
class IpmiIn(BaseModel):
    """API object of kind `ipmi` (docs/design-1.11.md §13.3; IPMI 2.0 over LAN, RMCP+ only):
    `password` write-only (omitted / null keep, "" clears — and is then refused: IPMI without a
    password is never stored). Cipher suite 0 (no authentication) is not offered."""

    model_config = ConfigDict(extra="forbid")

    username: str | None = Field(default=None, max_length=16)  # IPMI 2.0: 16 bytes
    password: str | None = Field(default=None, max_length=20)  # IPMI 2.0: 20 bytes
    port: int | None = Field(default=None, ge=1, le=65535, strict=True)
    cipher_suite: Literal[3, 8, 12, 17] | None = None


IPMI_PLAIN = ("username", "port", "cipher_suite")


def prepare_ipmi(
    incoming: IpmiIn, plain_stored: Mapping[str, Any] | None, loc: tuple[str, ...]
) -> dict[str, Any]:
    """`prepare` of kind `ipmi`: a user name and a password are required; port 623 and cipher
    suite 17 (HMAC-SHA256, AES-128) by default."""
    from netmon.api.common import merge_secret

    stored = dict(plain_stored or {})
    given = incoming.model_fields_set
    out: dict[str, Any] = {
        k: (getattr(incoming, k) if k in given else stored.get(k)) for k in IPMI_PLAIN
    }
    for f in IPMI_FIELDS:
        out[f] = merge_secret(getattr(incoming, f) if f in given else None, stored.get(f))
    if isinstance(out["username"], str):
        out["username"] = out["username"].strip() or None
    out["port"] = out["port"] if isinstance(out["port"], int) else IPMI_DEFAULT_PORT
    if out["cipher_suite"] not in IPMI_CIPHER_SUITES:
        out["cipher_suite"] = IPMI_DEFAULT_CIPHER
    if not out["username"]:
        raise _err(loc, "username", "a BMC user name is required")
    if not out["password"]:
        raise _err(loc, "password", "a BMC password is required")
    return out


def is_ipmi_data(plain: Mapping[str, Any]) -> bool:
    return "cipher_suite" in plain


def ipmi_out(plain: Mapping[str, Any], bad: bool) -> dict[str, Any]:
    """API shape of an `ipmi` credential (`password` write-only)."""
    suite = plain.get("cipher_suite")
    return {
        "username": plain.get("username"),
        "password": None,
        "password_set": bool(plain.get("password")),
        "port": int(plain.get("port") or IPMI_DEFAULT_PORT),
        "cipher_suite": int(suite) if suite in IPMI_CIPHER_SUITES else IPMI_DEFAULT_CIPHER,
        "credentials_unreadable": bad,
    }


def ipmi_session_secret(plain: Mapping[str, Any]) -> dict[str, Any]:
    """What the IPMI session receives (`infra/ipmi`): the login, port and cipher suite."""
    return {
        "username": plain.get("username") or "",
        "password": plain.get("password") or "",
        "port": int(plain.get("port") or IPMI_DEFAULT_PORT),
        "cipher_suite": int(plain.get("cipher_suite") or IPMI_DEFAULT_CIPHER),
    }


# ====================================================================== [infra-S6] psrp data
class PsrpIn(BaseModel):
    """API object of kind `psrp` (architecture § IT.11.4; Kerberos only, no `auth` field;
    `password` and `keytab` write-only: omitted / null keep, "" clears)."""

    model_config = ConfigDict(extra="forbid")

    username: str | None = Field(default=None, max_length=256)
    password: str | None = Field(default=None, max_length=1024)
    keytab: str | None = Field(default=None, max_length=KEYTAB_B64_MAX)
    realm: str | None = Field(default=None, max_length=255)
    kdc: list[str] | None = Field(default=None, max_length=4)
    transport: Literal["https", "http"] = "https"
    port: int | None = Field(default=None, ge=1, le=65535, strict=True)
    verify_tls: bool = Field(default=True, strict=True)
    ca_pem: str | None = Field(default=None, max_length=CA_PEM_MAX)
    pinned_sha256: str | None = Field(default=None, max_length=128)


PSRP_PLAIN = (
    "username", "realm", "kdc", "transport", "port", "verify_tls", "ca_pem", "pinned_sha256",
)  # fmt: skip
# NL-1: empty — the account / realm / KDC, the transport and port, and the TLS trust all decide
# where or how the stored secret travels
PSRP_TEST_MAY_DIFFER: frozenset[str] = frozenset()


def prepare_psrp(
    incoming: PsrpIn, plain_stored: Mapping[str, Any] | None, loc: tuple[str, ...]
) -> dict[str, Any]:
    """`prepare` of kind `psrp` (data-model § Credential kind `psrp`): a UPN, a password or a
    keytab (S3 keytab rules), KDC hosts through the egress rules, the TLS rule. `transport:
    http` while `infra_exchange_psrp_https_only` is ON is refused by `check_policy` (it reads
    a setting)."""
    from netmon.api.common import merge_secret

    stored = dict(plain_stored or {})
    given = incoming.model_fields_set
    out: dict[str, Any] = {
        k: (getattr(incoming, k) if k in given else stored.get(k, PsrpIn.model_fields[k].default))
        for k in PSRP_PLAIN
    }
    for f in PSRP_FIELDS:
        out[f] = merge_secret(getattr(incoming, f) if f in given else None, stored.get(f))
    for k in ("username", "realm", "ca_pem", "pinned_sha256"):
        if isinstance(out[k], str):
            out[k] = out[k].strip() or None
    out["kdc"] = [h.strip() for h in out["kdc"] or [] if str(h).strip()] or None
    if not isinstance(out["port"], int) or not 1 <= out["port"] <= 65535:
        out["port"] = None  # null = 443 (https) / 80 (http)
    if not out["username"] or not UPN_RE.match(out["username"]):
        raise _err(loc, "username", "a user principal name (user@domain) is required")
    if not (out["password"] or out["keytab"]):
        raise _err(loc, "password", "kerberos authentication needs a password or a keytab")
    if out["keytab"]:
        _check_keytab(out["keytab"], loc)
    for i, host in enumerate(out["kdc"] or []):
        _check_kdc(host, [*loc, "kdc", i])
    out["verify_tls"] = bool(out["verify_tls"])
    _tls(out, loc)
    return out


HTTPS_REQUIRED_L10N = {
    "en": "The management cmdlets connection must use HTTPS: allow HTTP with Kerberos message "
    "encryption under Settings › Features › Protections (infra_encrypted_transport_only)",
    "he": "חיבור פקודות הניהול חייב להשתמש ב-HTTPS: ניתן לאפשר HTTP עם הצפנת Kerberos בהגדרות "
    "› תכונות › הגנות (infra_encrypted_transport_only)",
}


def is_psrp_data(plain: Mapping[str, Any]) -> bool:
    # winrm data always has `auth`; psrp is Kerberos only and has none
    return "transport" in plain and "auth" not in plain


def psrp_warnings(plain: Mapping[str, Any]) -> list[str]:
    from netmon import kerberos_conf

    return ["kdc_required_with_sso"] if kerberos_conf.kdc_required_with_sso(plain) else []


def psrp_out(plain: Mapping[str, Any], bad: bool) -> dict[str, Any]:
    """API shape of a `psrp` credential (`password`, `keytab` write-only)."""
    return {
        **{k: plain.get(k) for k in PSRP_PLAIN},
        "kdc": list(plain.get("kdc") or []),
        "transport": plain.get("transport") or "https",
        "verify_tls": bool(plain.get("verify_tls", True)),
        "password": None,
        "password_set": bool(plain.get("password")),
        "keytab": None,
        "keytab_set": bool(plain.get("keytab")),
        "keytab_principals": keytab_principals(plain.get("keytab")),
        "credentials_unreadable": bad,
        "warnings": psrp_warnings(plain),
    }


def psrp_session_secret(plain: Mapping[str, Any]) -> dict[str, Any]:
    """[infra-S6] What the PSRP session receives (`infra/psrp`): every plain field and the
    secrets, with `auth: kerberos` (the S3 Kerberos code reads it)."""
    return {
        **{k: plain.get(k) for k in PSRP_PLAIN},
        "auth": "kerberos",
        **{f: plain.get(f) for f in PSRP_FIELDS},
    }


def psrp_merge_gate(
    eff: Mapping[str, Any],
    credentials: Mapping[str, Any] | None,
    loc: tuple[str, ...] = ("body", "credentials"),
) -> dict[str, Any]:
    """NL-1 (pure) for `psrp`: as `ldap_merge_gate` (a changed realm / KDC / transport / port /
    TLS trust / account while a stored secret would be sent → `422 secret_required`)."""
    from netmon.services import conn_profiles as cp

    raw = dict(credentials or {})
    typed = {f for f in PSRP_FIELDS if raw.get(f) is not None}
    from_store = [f for f in PSRP_FIELDS if eff.get(f) and f not in typed]
    incoming = cp.validate_credentials(PSRP, raw, loc)
    merged = prepare_psrp(incoming, eff, loc)  # type: ignore[arg-type]
    if from_store:
        changed = [
            k
            for k in PSRP_PLAIN
            if _norm_cmp(k, merged.get(k)) != _norm_cmp(k, eff.get(k))
            and k not in PSRP_TEST_MAY_DIFFER
        ]
        if changed:
            raise _secret_required(changed, from_store, "they change how the stored secret is sent")
    return merged


async def psrp_members(session: Any, org_device_id: int) -> list[Any]:
    """[infra-S6] The organisation's member servers (`member_of`, source `ldap`), in the
    organisation's server order (then device id): rows `(id, name, host)`. The organisation
    device itself is one when it is one of its own servers (`org.MEMBERS_SQL`)."""
    from sqlalchemy import text

    from netmon.infra.exchange.org import MEMBERS_SQL

    order = (
        await session.execute(
            text(
                "SELECT o.server_order FROM infra_exchange_orgs o JOIN template_bindings b "
                "ON b.id = o.binding_id WHERE b.device_id = :o ORDER BY b.id LIMIT 1"
            ),
            {"o": org_device_id},
        )
    ).scalar_one_or_none() or []
    rows = (
        await session.execute(
            text(
                f"SELECT d.id, d.name, d.host FROM {MEMBERS_SQL} m JOIN devices d "
                "ON d.id = m.member_id WHERE m.org_id = :o ORDER BY d.id"
            ),
            {"o": org_device_id},
        )
    ).all()
    pos = {int(d): i for i, d in enumerate(order) if isinstance(d, int)}
    return sorted(rows, key=lambda r: (pos.get(int(r.id), len(pos)), int(r.id)))


async def psrp_server_allowed(session: Any, org_device: Any, server_device_id: int) -> bool:
    """NL-1: a stored `psrp` secret goes only to an Exchange server device that is `member_of`
    (source `ldap`) the organisation device whose effective `psrp` credential it is (the
    caller resolved that credential on `org_device`); the organisation device itself when it is
    one of its own servers (`org.MEMBERS_SQL`)."""
    from sqlalchemy import text

    from netmon.infra.exchange.org import MEMBERS_SQL

    row = (
        await session.execute(
            text(f"SELECT 1 FROM {MEMBERS_SQL} m WHERE m.member_id = :s AND m.org_id = :o"),
            {"s": server_device_id, "o": int(org_device.id)},
        )
    ).first()
    return row is not None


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
    if is_ipmi_data(stored):  # [1.11 stage E] before vSphere: both have `port` without `auth`
        return ipmi_out(plain, bad)
    if is_db_data(stored):  # [infra-S5] `encrypt` stored in clear
        return db_out(plain, bad)
    if is_ldap_data(stored):  # [infra-S6] `source` / `security` stored in clear
        return ldap_out(plain, bad)
    if is_psrp_data(stored):  # [infra-S6] `transport` without `auth` (winrm always has it)
        return psrp_out(plain, bad)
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
        or is_ldap_data(plain)  # [infra-S6]
        or is_ipmi_data(plain)  # [1.11 stage E]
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
    if kind == SSH and res.mode == "manual" and isinstance(res.stored, dict):
        # [1.11 stage E] the node column itself (device or group) holds the [3] form
        node = res.node
        if node is not None:
            ref = f"{SSH_DEVICE_REF if node.type == 'device' else SSH_GROUP_REF}:{node.id}"
            h = CredentialHandle(kind, ref, version_of(res.stored))
            name = "manual (device)" if node.type == "device" else f"manual (group {node.name})"
            return Resolved(h, name, origin)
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
    if handle.kind == SSH:  # [1.11 stage E]
        return await ssh_session_secret(session, kind, int(sid))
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
    if handle.kind == LDAP:  # [infra-S6] login_settings: the login settings' own connection
        if plain.get("source") == "login_settings":
            return await login_settings_secret(session)
        return ldap_session_secret(plain)
    if handle.kind == PSRP:  # [infra-S6]
        return psrp_session_secret(plain)
    if handle.kind == IPMI:  # [1.11 stage E]
        return ipmi_session_secret(plain)
    return session_secret(plain)


async def ssh_session_secret(session: Any, ref_kind: str, ref_id: int) -> dict[str, Any] | None:
    """[1.11 stage E] What the Linux collector's SSH session receives: the decrypted [3] login
    of a profile / a device / a group, and the device's pinned host key (added by the runtime,
    `host_key`). None when gone or unreadable (`secret.key` replaced)."""
    from sqlalchemy import text

    from netmon.configbackup import credentials as ssh_cr

    if ref_kind == "profile":
        sql = "SELECT data FROM connection_profiles WHERE id = :i AND kind = 'ssh'"
    elif ref_kind == SSH_DEVICE_REF:
        sql = "SELECT ssh_credentials AS data FROM devices WHERE id = :i"
    elif ref_kind == SSH_GROUP_REF:
        sql = "SELECT ssh_credentials AS data FROM groups WHERE id = :i"
    else:
        return None
    row = (await session.execute(text(sql), {"i": ref_id})).first()
    key = ssh_cr._SECRET_KEY  # noqa: SLF001 - set once by the runtime ([3] configure)
    if row is None or not isinstance(row.data, dict) or not key:
        return None
    try:
        c = ssh_cr.decrypt(row.data, key)
    except ssh_cr.CredentialsUnreadable:
        return None
    return {
        "username": c.username,
        "port": c.port,
        "password": c.password,
        "private_key": c.private_key,
        "passphrase": c.passphrase,
    }


async def runner_facts(session: Any, device: Any, sources: list[str]) -> dict[str, dict[str, Any]]:
    """[1.11 stage E] The plain facts a preview's sessions need (`ssh`: the device's pinned host
    key, so a preview never trusts a key that changed)."""
    out: dict[str, dict[str, Any]] = {}
    if "ssh" in sources:
        out["ssh"] = {"ssh_host_key": await ssh_host_key(session, int(device.id))}
    return out


async def ssh_host_key(session: Any, device_id: int) -> dict[str, Any] | None:
    """[1.11 stage E] The device's pinned SSH host key (config backup's `ssh_host_keys` row)."""
    from sqlalchemy import text

    row = (
        await session.execute(
            text(
                "SELECT algorithm, fingerprint, public_key, state FROM ssh_host_keys "
                "WHERE device_id = :d"
            ),
            {"d": device_id},
        )
    ).first()
    if row is None:
        return None
    return {
        "algorithm": row.algorithm,
        "fingerprint": row.fingerprint,
        "public_key": row.public_key,
        "state": row.state,
    }


async def open_handle_plain(session: Any, handle: CredentialHandle) -> dict[str, Any] | None:
    """[infra-S6] The stored plaintext of a handle (no session-shape conversion: the NL-1 gates
    compare stored values). None when gone or unreadable."""
    from sqlalchemy import text

    kind, _, sid = handle.ref.partition(":")
    if not sid.isdigit():
        return None
    table, owner = (
        ("connection_profiles", profile_owner(int(sid)))
        if kind == "profile"
        else ("node_credentials", node_owner(int(sid)))
        if kind == "node"
        else (None, "")
    )
    if table is None:
        return None
    row = (
        await session.execute(
            text(f"SELECT data FROM {table} WHERE id = :i AND kind = :k"),  # noqa: S608
            {"i": int(sid), "k": handle.kind},
        )
    ).first()
    if row is None:
        return None
    plain, bad = open_data(row.data, owner)
    return None if bad else plain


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
    for r in refs:  # [1.11 stage E] a manual SSH credential of a device / a group
        k = handle_name_key(r)
        if k and k[0] == SSH_DEVICE_REF:
            out[r] = texts.credential_label("device", None)
    gids = [k[1] for r in refs if (k := handle_name_key(r)) and k[0] == SSH_GROUP_REF]
    if gids:
        for r in await session.execute(
            text("SELECT id, name FROM groups WHERE id = ANY(:i)"), {"i": gids}
        ):
            out[f"{SSH_GROUP_REF}:{r.id}"] = texts.credential_label("group", str(r.name))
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
