"""[infra-S3] S3-10 AD computer import (architecture § IT.8.8; api.md § [infra-S3] Endpoints).

Read-only LDAP: LDAPS or StartTLS only, a simple bind, then base / one-level / paged subtree
searches of a fixed attribute list — nothing is ever written to the directory.

- **Two sources.** `winrm_credential`: a domain controller the admin names (`dc_host`, checked by
  the egress rules at request time and at connect; the connection goes to a checked address with
  the name kept for SNI / the certificate), TLS as `tlspin` (the request's `ca_pem`, else the
  credential's, else the system store; `verify_tls: false` only with a pin), bind = the winrm
  credential's UPN. **Stored-secret rule:** the credential's stored password goes only to a DC
  that is a device whose effective winrm credential is that credential; otherwise `password` must
  be typed (`422 secret_required`). `login_settings`: the AD login settings' connection through
  `auth/ldap.py`'s own server choice (`resolve_targets`: the configured servers, or DNS SRV of
  their domain) and connection class (called, never changed); the request carries no connection
  field, so the stored login password reaches only those servers; each server also passes the
  egress rules (`connect` / `refused`).
- **Never logged or returned:** a password, the bind identity (audit rows carry the DC host, the
  base DN, the filter and counts only).
- **Preview** (nothing stored): computers under the base, classified locally (disabled, stale,
  not a server — counted in `skipped`; the name RE2 applied locally), at most `infra_ad_import_max`
  (more → `capped` with the total), matched against the devices (DNS name, else name; ambiguous
  never linked).
- **Import:** into a group, ≤ 100 devices per transaction, the chosen templates bound with their
  defaults (S1's `bind_defaults`), audit `infra_servers.ad_import`."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
import ssl
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

ATTRS = [
    "name",
    "dNSHostName",
    "operatingSystem",
    "operatingSystemVersion",
    "userAccountControl",
    "lastLogonTimestamp",
    "distinguishedName",
    "objectGUID",
]
COMPUTERS = "(&(objectCategory=computer)(objectClass=computer))"
CONTAINERS = "(|(objectClass=organizationalUnit)(objectClass=container))"
UAC_DISABLED = 2
IMPORT_BATCH = 100
TIMEOUT_S = 10.0
DN_MAX = 1024
_DN_RE = re.compile(
    r"^(?:[A-Za-z][A-Za-z0-9-]*|[0-9]+(?:\.[0-9]+)*)=(?:[^,\\]|\\.)+(?:,\s*(?:[A-Za-z][A-Za-z0-9-]*|[0-9]+(?:\.[0-9]+)*)=(?:[^,\\]|\\.)+)*$"
)
FT_EPOCH = 11_644_473_600  # seconds between 1601-01-01 and 1970-01-01


class LdapStepError(Exception):
    """`502 ldap_error` with `details[0] = {step, reason, message_l10n, certificate_sha256}`."""

    def __init__(
        self, step: str, reason: str, message: str, certificate_sha256: str | None = None
    ) -> None:
        super().__init__(message)
        self.step, self.reason, self.cert = step, reason, certificate_sha256

    def detail(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "reason": self.reason,
            "message_l10n": {"en": str(self)[:300], "he": str(self)[:300]},
            "certificate_sha256": self.cert,
        }


# ---------------------------------------------------------------- pure
def escape(value: str) -> str:
    """RFC 4515 escaping of an assertion value (`\\`, `*`, `(`, `)`, NUL, and non-ASCII bytes
    as `\\xx`)."""
    out = []
    for b in value.encode("utf-8"):
        c = chr(b)
        if c in "\\*()\x00" or b > 0x7E or b < 0x20:
            out.append(f"\\{b:02x}")
        else:
            out.append(c)
    return "".join(out)


def valid_dn(dn: str) -> bool:
    return 0 < len(dn) <= DN_MAX and bool(_DN_RE.match(dn.strip()))


def filetime_to_dt(raw: Any) -> datetime | None:
    try:
        v = int(raw)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    return datetime.fromtimestamp(v / 10_000_000 - FT_EPOCH, UTC)


def guid_of(raw: Any) -> str:
    if isinstance(raw, bytes) and len(raw) == 16:
        return str(uuid.UUID(bytes_le=raw))
    return str(raw or "")


def first(raw: Mapping[str, Any], name: str) -> Any:
    for k, v in raw.items():
        if k.lower() == name.lower():
            if isinstance(v, list):
                return v[0] if v else None
            return v
    return None


def text_of(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    s = str(v).strip()
    return s or None


@dataclass(frozen=True)
class Computer:
    guid: str
    name: str
    dns: str | None
    os: str | None
    os_version: str | None
    dn: str
    uac: int
    last_logon: datetime | None


def computer_of(dn: str, raw: Mapping[str, Any]) -> Computer:
    try:
        uac = int(text_of(first(raw, "userAccountControl")) or 0)
    except ValueError:
        uac = 0
    return Computer(
        guid=guid_of(first(raw, "objectGUID")),
        name=(text_of(first(raw, "name")) or dn.split(",", 1)[0].split("=", 1)[-1])[:128],
        dns=(text_of(first(raw, "dNSHostName")) or None),
        os=text_of(first(raw, "operatingSystem")),
        os_version=text_of(first(raw, "operatingSystemVersion")),
        dn=dn,
        uac=uac,
        last_logon=filetime_to_dt(text_of(first(raw, "lastLogonTimestamp"))),
    )


def skip_reason(c: Computer, flt: Any, now: datetime, name_re: Any) -> str | None:
    """`disabled` / `stale` / `not_server` (counted), `name` (the RE2 does not match: not
    counted, simply outside the filter), or None."""
    if flt.skip_disabled and c.uac & UAC_DISABLED:
        return "disabled"
    if flt.stale_days is not None and (
        c.last_logon is None or c.last_logon < now - timedelta(days=int(flt.stale_days))
    ):
        return "stale"
    if flt.server_os_only and "server" not in (c.os or "").lower():
        return "not_server"
    if name_re is not None and not name_re.search(c.name):
        return "name"
    return None


def compile_name(regex: str | None) -> Any:
    if not regex:
        return None
    import re2

    return re2.compile(regex)


def match(c: Computer, devices: Sequence[Any]) -> tuple[list[Any], str | None]:
    """The S1 host-preview rules: by DNS name (a device host equal to `dNSHostName`), else by
    name (case-insensitive; also the DNS short name). Returns (matches, by)."""
    if c.dns:
        d = c.dns.lower().rstrip(".")
        hits = [x for x in devices if (x.host or "").lower().rstrip(".") == d]
        if hits:
            return hits, "dns"
    n = c.name.lower()
    hits = [
        x for x in devices if (x.name or "").lower() in (n, (c.dns or "").split(".")[0].lower())
    ]
    return hits, ("name" if hits else None)


# ---------------------------------------------------------------- connection
@dataclass
class Conn:
    """A bound, read-only ldap3 connection (sync; used in worker threads)."""

    conn: Any
    host: str
    port: int
    page_size: int
    extra: dict[str, Any] = field(default_factory=dict)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.conn.unbind()


def _fingerprint(der: bytes | None) -> str | None:
    return hashlib.sha256(der).hexdigest() if der else None


def _tls(host: str, ca_pem: str | None, verify: bool, pin: str | None) -> Any:
    """ldap3 Tls with `tlspin` semantics: CA (request / credential / system store) and the
    hostname checked, or — only with a pin — no chain check but the certificate's SHA-256 must
    equal the pin. Remembers the peer certificate (its fingerprint goes into a `tls` error)."""
    from ldap3 import Tls

    from netmon.tlsutil import trust_bundle_pem

    class PinTls(Tls):  # type: ignore[misc]
        def __init__(self) -> None:
            super().__init__(validate=ssl.CERT_REQUIRED if verify else ssl.CERT_NONE)
            self.peer_der: bytes | None = None
            self.error: str | None = None

        def wrap_socket(self, connection: Any, do_handshake: bool = False) -> None:
            if verify:
                ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
                ctx.load_verify_locations(cadata=ca_pem or trust_bundle_pem() or None)
                ctx.check_hostname = True
            else:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            raw = connection.socket
            peer = None
            with contextlib.suppress(OSError):
                peer = raw.getpeername()[:2]  # wrapping detaches the socket
            try:
                wrapped = ctx.wrap_socket(raw, server_hostname=host, do_handshake_on_connect=True)
            except ssl.SSLCertVerificationError as exc:
                self.error = f"certificate verify failed: {exc.verify_message or exc}"
                with contextlib.suppress(Exception):  # the DC's certificate, for the pin offer
                    probe = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                    probe.minimum_version = ssl.TLSVersion.TLSv1_2
                    probe.check_hostname = False
                    probe.verify_mode = ssl.CERT_NONE
                    import socket

                    with socket.create_connection(peer, timeout=5) as s2:  # type: ignore[arg-type]
                        with probe.wrap_socket(s2, server_hostname=host) as w2:
                            self.peer_der = w2.getpeercert(binary_form=True)
                raise
            except (ssl.SSLError, OSError) as exc:
                self.error = f"TLS error: {exc}"
                raise
            self.peer_der = wrapped.getpeercert(binary_form=True)
            if not verify and pin and _fingerprint(self.peer_der) != pin:
                self.error = "the certificate does not match the pinned fingerprint"
                wrapped.close()
                raise ssl.SSLError(self.error)
            connection.socket = wrapped

    return PinTls()


def open_direct(
    address: str,
    host: str,
    port: int,
    security: str,
    tls: Any,
    bind_name: str,
    password: str,
    page_size: int,
) -> Conn:
    """Connect (LDAPS / StartTLS), check TLS, simple bind. Raises LdapStepError."""
    from ldap3 import NONE, SIMPLE, SYNC, Connection, Server

    server = Server(
        address,
        port=port,
        use_ssl=security == "ldaps",
        tls=tls,
        get_info=NONE,
        connect_timeout=TIMEOUT_S,
    )
    conn = Connection(
        server,
        client_strategy=SYNC,
        auto_referrals=False,
        raise_exceptions=False,
        receive_timeout=int(TIMEOUT_S),
        read_only=True,
        check_names=False,
    )
    try:
        conn.open()
        if security == "starttls" and not conn.start_tls():
            raise LdapStepError("tls", "tls", tls.error or "StartTLS failed",
                                _fingerprint(tls.peer_der))  # fmt: skip
    except LdapStepError:
        raise
    except Exception as exc:  # noqa: BLE001 - ldap3 raises many socket / TLS types
        if tls.error:
            raise LdapStepError("tls", "tls", tls.error, _fingerprint(tls.peer_der)) from None
        raise LdapStepError("connect", "connect", type(exc).__name__) from None
    if conn.socket is None or not isinstance(conn.socket, ssl.SSLSocket):
        raise LdapStepError("tls", "tls", "TLS was not established")
    conn.user, conn.password, conn.authentication = bind_name, password, SIMPLE
    try:
        ok = bool(conn.bind())
    except Exception as exc:  # noqa: BLE001
        raise LdapStepError("bind", "bind_failed", type(exc).__name__) from None
    if not ok:
        res = conn.result or {}
        raise LdapStepError("bind", "bind_failed", f"bind refused (result {res.get('result')})")
    return Conn(conn, host, port, page_size)


def root_dn(c: Conn) -> str:
    c.conn.search("", "(objectClass=*)", search_scope="BASE",
                  attributes=["defaultNamingContext"])  # fmt: skip
    for e in c.conn.response or []:
        if e.get("type") == "searchResEntry":
            v = text_of(first(e.get("raw_attributes") or {}, "defaultNamingContext"))
            if v:
                return v
    raise LdapStepError("rootdse", "rootdse", "the RootDSE has no defaultNamingContext")


def paged(c: Conn, base: str, filt: str, scope: str, attrs: list[str], limit: int) -> list[dict]:
    """Entries (`{dn, raw}`) of a paged search, at most `limit` (+1 to know about more)."""
    from ldap3 import LEVEL, SUBTREE

    out: list[dict] = []
    cookie: Any = None
    while True:
        ok = c.conn.search(
            base, filt, search_scope=LEVEL if scope == "one" else SUBTREE,
            attributes=attrs, paged_size=c.page_size, paged_cookie=cookie,
        )  # fmt: skip
        res = c.conn.result or {}
        if not ok and res.get("result") not in (0, 4):  # 4 = sizeLimitExceeded
            raise LdapStepError("search", "search_failed", f"search failed (result "
                                f"{res.get('result')})")  # fmt: skip
        for e in c.conn.response or []:
            if e.get("type") == "searchResEntry":
                out.append({"dn": e.get("dn", ""), "raw": e.get("raw_attributes") or {}})
                if len(out) > limit:
                    return out
        ctrl = (res.get("controls") or {}).get("1.2.840.113556.1.4.319") or {}
        cookie = (ctrl.get("value") or {}).get("cookie")
        if not cookie:
            return out


# ---------------------------------------------------------------- sources
@dataclass
class Source:
    """How to open the connection (both sources) and what the audit may say."""

    kind: str  # "winrm_credential" | "login_settings"
    dc_host: str | None
    opener: Any  # () -> Conn (sync)
    base_dn: str | None


async def credential_source(session: Any, rt: Any, body: Any, page_size: int) -> Source:
    from netmon.api.errors import ApiError, not_found, validation_error
    from netmon.infra import credentials as cr
    from netmon.models import ConnectionProfile, Device
    from netmon.util import egress

    if body.dc_host is None:
        raise validation_error(["body", "dc_host"], "required")
    if body.verify_tls is False and not body.pinned_sha256:
        raise validation_error(["body", "verify_tls"], "verify_tls false needs pinned_sha256")
    pin = cr.normalise_pin(body.pinned_sha256) if body.pinned_sha256 else None
    if body.pinned_sha256 and pin is None:
        raise validation_error(["body", "pinned_sha256"], "64 hexadecimal digits")
    # the credential (a winrm profile, or a device's effective winrm credential)
    cred = body.credential or {}
    ref: str | None = None
    plain: dict[str, Any] | None = None
    if "profile_id" in cred:
        p = await session.get(ConnectionProfile, int(cred["profile_id"]))
        if p is None or p.kind != cr.WINRM:
            raise not_found("Connection profile")
        plain, _bad = cr.open_data(p.data, cr.profile_owner(p.id))
        ref = f"profile:{p.id}"
    elif "device_id" in cred:
        d = await session.get(Device, int(cred["device_id"]))
        if d is None:
            raise not_found("Device")
        res = await cr.resolve_device(session, d, cr.WINRM)
        if res.handle is None:
            raise validation_error(["body", "credential", "device_id"], "no winrm credential")
        plain = await cr.open_handle(session, res.handle)
        ref = res.handle.ref
    else:
        raise validation_error(["body", "credential"], "profile_id or device_id")
    plain = dict(plain or {})
    if plain.get("auth") not in ("kerberos", "ntlm", "basic", None):
        raise validation_error(["body", "credential"], "a kerberos, ntlm or basic credential")
    user = str(plain.get("username") or "")
    if "@" not in user and "\\" not in user and plain.get("realm"):
        user = f"{user}@{str(plain['realm']).lower()}"
    elif "\\" in user and plain.get("realm"):
        user = f"{user.split(chr(92), 1)[1]}@{str(plain['realm']).lower()}"
    if not user or "@" not in user:
        raise validation_error(["body", "credential"], "the credential needs a UPN (user@realm)")
    # the stored-secret rule
    password = body.password
    if password is None:
        if not await _dc_uses(session, body.dc_host, ref):
            raise ApiError(
                422,
                "secret_required",
                "Enter the password: the stored one is sent only to a domain controller that "
                "is a device using this credential",
                [{"loc": ["body", "password"], "msg": "required for this server",
                  "message_l10n": {"en": "Enter the password again for this server",
                                   "he": "הזינו שוב את הסיסמה עבור שרת זה"}}],
            )  # fmt: skip
        password = plain.get("password")
    if not password:
        raise validation_error(["body", "password"], "the credential has no password")
    port = body.port or (636 if body.tls == "ldaps" else 389)
    try:
        addrs = await egress.checked_addresses(body.dc_host, port)
    except egress.EgressBlocked as exc:
        raise LdapStepError("connect", "refused", str(exc)) from None
    except Exception:  # noqa: BLE001 - does not resolve
        raise LdapStepError("connect", "connect", "the server name does not resolve") from None
    ca = body.ca_pem or plain.get("ca_pem")
    verify = body.verify_tls is not False
    host = body.dc_host

    def opener() -> Conn:
        # Every checked address in order (a dual-stack name whose first address does not answer,
        # e.g. `localhost` -> ::1 then 127.0.0.1). Only a failed connect moves on: a TLS or bind
        # failure is the answer of that server, and the password is never sent twice.
        last = LdapStepError("connect", "connect", "the server name does not resolve")
        for addr in addrs:
            tls = _tls(host, ca, verify, pin)
            try:
                return open_direct(addr, host, port, body.tls, tls, user, password, page_size)
            except LdapStepError as exc:
                if exc.step != "connect":
                    raise
                last = exc
        raise last

    return Source("winrm_credential", host, opener, body.base_dn or None)


async def _dc_uses(session: Any, dc_host: str, ref: str | None) -> bool:
    """`dc_host` is a device whose effective winrm credential is `ref`."""
    from sqlalchemy import func, select

    from netmon.infra import credentials as cr
    from netmon.models import Device

    if ref is None:
        return False
    h = dc_host.strip().lower().rstrip(".")
    devs = (
        (await session.execute(select(Device).where(func.lower(Device.host) == h))).scalars().all()
    )
    for d in devs:
        res = await cr.resolve_device(session, d, cr.WINRM)
        if res.handle is not None and res.handle.ref == ref:
            return True
    return False


LOGIN_FIELDS = ("dc_host", "port", "tls", "credential", "password", "ca_pem", "verify_tls",
                "pinned_sha256")  # fmt: skip


async def login_settings(session: Any, rt: Any) -> tuple[Any, str | None]:
    """(LdapConfig, unavailable reason)."""
    from netmon.auth import ldap_config
    from netmon.services import settings as settings_svc

    stored = await settings_svc.get(session, "ldap")
    cfg = ldap_config.to_config(stored, rt.secret_key)
    if cfg.bind_password_unreadable:
        return cfg, "password_unreadable"
    if ldap_config.validation_errors(stored, rt.secret_key) or not cfg.bind_password:
        return cfg, "not_configured"
    return cfg, None


async def login_source(session: Any, rt: Any, body: Any, page_size: int) -> Source:
    from netmon.api.errors import ApiError, validation_error

    # TODO: switch to auth.ldap.LdapConn / LdapTarget / LdapUnavailable at the main merge
    from netmon.auth import ldap as auth_ldap
    from netmon.util import egress

    for f in LOGIN_FIELDS:
        if f in body.model_fields_set and getattr(body, f) is not None:
            raise validation_error(["body", f], "not allowed with source login_settings")
    cfg, why = await login_settings(session, rt)
    if why is not None:
        raise ApiError(409, "login_settings_unavailable",
                       "The AD login settings cannot be used", [{"reason": why}])  # fmt: skip
    targets, _dns = await asyncio.to_thread(auth_ldap.resolve_targets, cfg)
    if not targets:
        raise LdapStepError("connect", "connect", "no directory server configured or discovered")
    allowed: list[Any] = []
    refused = None
    for t in targets:
        try:
            await egress.checked_addresses(t.host, t.port)
            allowed.append(t)
        except egress.EgressBlocked as exc:
            refused = str(exc)
        except Exception:  # noqa: BLE001 - unresolvable: the login code's own failover
            allowed.append(t)
    if not allowed:
        raise LdapStepError("connect", "refused", refused or "every server is blocked")

    def opener() -> Conn:
        last: LdapStepError | None = None
        for t in allowed:  # the login code's order / failover
            c = auth_ldap._Conn(cfg, t)  # noqa: SLF001 - called, never changed (lead ruling)
            try:
                c.open()
            except auth_ldap._Unavailable as exc:  # noqa: SLF001
                c.close()
                if c.tls.error:
                    last = LdapStepError(
                        "tls", "login_settings_tls",
                        "fix the TLS settings of the AD login (Settings › Active Directory): "
                        f"{c.tls.error}"[:300],
                    )  # fmt: skip
                else:
                    last = LdapStepError("connect", "connect", str(exc)[:300])
                continue
            try:
                ok, code, _msg = c.bind(cfg.bind_dn, cfg.bind_password or "")
            except auth_ldap._Unavailable:  # noqa: SLF001
                ok, code = False, None
            if not ok:
                c.close()
                last = LdapStepError("bind", "bind_failed", f"bind refused (result {code})")
                continue
            return Conn(c.conn, t.host, t.port, page_size, {"server": t.host})
        raise last or LdapStepError("connect", "connect", "no server answered")

    return Source("login_settings", None, opener, body.base_dn or cfg.base_dn or None)


# [1.11 stage G] the AD import picks its connection from the one LDAP list: an `ldap`
# connection profile. The request names only the profile; the stored password goes only to the
# profile's own servers (its `hosts`, or the DNS-SRV result of its `domain`), exactly as the
# collector's LDAP session sends it — so no stored-secret rule of a typed server is needed.
PROFILE_FIELDS = ("dc_host", "port", "tls", "password", "ca_pem", "verify_tls", "pinned_sha256")


async def profile_source(session: Any, rt: Any, body: Any, page_size: int) -> Source:
    from netmon.api.errors import not_found, validation_error
    from netmon.infra import credentials as cr
    from netmon.infra.ldap import connect as lc
    from netmon.infra.ldap import session as lsess
    from netmon.models import ConnectionProfile

    for f in PROFILE_FIELDS:
        if f in body.model_fields_set and getattr(body, f) is not None:
            raise validation_error(["body", f], "not allowed with source ldap_profile")
    cred = body.credential or {}
    if set(cred) != {"profile_id"}:
        raise validation_error(["body", "credential"], "profile_id of an LDAP connection")
    p = await session.get(ConnectionProfile, int(cred["profile_id"]))
    if p is None or p.kind != cr.LDAP:
        raise not_found("Connection profile")
    plain, bad = cr.open_data(p.data, cr.profile_owner(p.id))
    if bad:
        raise validation_error(
            ["body", "credential", "profile_id"], "the stored password cannot be decrypted"
        )
    plain = dict(plain or {})
    if plain.get("source") == "login_settings":
        # the profile stands for the sign-in directory: the same connection as `login_settings`
        return await login_source(session, rt, _NoFields(body.base_dn), page_size)
    try:
        security, policy = lsess.check_secret(plain)
        targets = await lsess.targets_of(plain, TIMEOUT_S)
        checked = await lc.check_targets(targets, timeout=TIMEOUT_S)
    except lc.LdapError as exc:
        raise LdapStepError(exc.step, exc.reason, exc.message, exc.certificate_sha256) from None
    user, password = str(plain["username"]), str(plain["password"])

    def opener() -> Conn:
        try:
            b = lc.open_first(checked, security, policy, user, password, TIMEOUT_S)
        except lc.LdapError as exc:
            raise LdapStepError(exc.step, exc.reason, exc.message, exc.certificate_sha256) from None
        return Conn(b.conn, b.target.host, b.target.port, page_size, {"server": b.target.host})

    return Source("ldap_profile", None, opener, body.base_dn or None)


@dataclass
class _NoFields:
    """A request without connection fields (an `ldap` profile that names the sign-in one)."""

    base_dn: str | None
    model_fields_set: frozenset[str] = frozenset()


async def ldap_profiles(session: Any) -> list[dict[str, Any]]:
    """`sources.ldap_profiles`: the LDAP connections of the one list, without the bind name,
    the password or a `*_set` flag."""
    from sqlalchemy import func, select

    from netmon.infra import credentials as cr
    from netmon.models import ConnectionProfile

    rows = (
        (
            await session.execute(
                select(ConnectionProfile)
                .where(ConnectionProfile.kind == cr.LDAP)
                .order_by(func.lower(ConnectionProfile.name), ConnectionProfile.id)
            )
        )
        .scalars()
        .all()
    )
    out = []
    for p in rows:
        plain, _bad = cr.open_data(p.data, cr.profile_owner(p.id))
        plain = dict(plain or {})
        out.append(
            {
                "id": p.id,
                "name": p.name,
                "source": plain.get("source") or "credential",
                "hosts": list(plain.get("hosts") or []),
                "domain": plain.get("domain") or None,
                "security": plain.get("security") or "ldaps",
            }
        )
    return out


async def source_of(session: Any, rt: Any, body: Any) -> Source:
    from netmon.services import settings as settings_svc

    page_size = int(await settings_svc.get(session, "infra_ad_import_page_size"))
    if body.source == "login_settings":
        return await login_source(session, rt, body, page_size)
    if body.source == "ldap_profile":  # [1.11 stage G]
        return await profile_source(session, rt, body, page_size)
    return await credential_source(session, rt, body, page_size)


async def with_conn(src: Source, fn: Any) -> Any:
    """Open, resolve the base DN (RootDSE when not given), run `fn(conn, base)`, close — in
    a worker thread. Returns (fn's result, base, server)."""

    def run() -> Any:
        c = src.opener()
        try:
            base = src.base_dn or root_dn(c)
            return fn(c, base), base, c.extra.get("server") or src.dc_host
        finally:
            c.close()

    return await asyncio.to_thread(run)


# ---------------------------------------------------------------- operations
def ou_tree(c: Conn, parent: str) -> list[dict[str, Any]]:
    """One level of OUs / containers under `parent` with `children` (one subtree read)."""
    cap = c.page_size
    level = paged(c, parent, CONTAINERS, "one", ["name", "ou", "cn"], cap)[:cap]
    below = paged(c, parent, CONTAINERS, "sub", ["1.1"], 50_000)
    dns = [str(e["dn"]).lower() for e in below]
    out = []
    for e in level:
        dn = str(e["dn"])
        name = text_of(first(e["raw"], "name")) or text_of(first(e["raw"], "ou")) or dn
        low = dn.lower()
        out.append({"dn": dn, "name": name,
                    "children": any(d.endswith("," + low) for d in dns)})  # fmt: skip
    return sorted(out, key=lambda x: x["name"].lower())


READ_CEILING = 1_000_000  # computers read per request (the filter is applied locally)


def read_computers(c: Conn, base: str) -> list[Computer]:
    entries = paged(c, base, COMPUTERS, "sub", ATTRS, READ_CEILING)
    return [computer_of(str(e["dn"]), e["raw"]) for e in entries[:READ_CEILING]]


def preview_items(
    computers: Sequence[Computer], flt: Any, devices: Sequence[Any], hosts_with_row: set[int],
    max_items: int, now: datetime,
) -> dict[str, Any]:  # fmt: skip
    name_re = compile_name(flt.name_regex)
    skipped = {"disabled": 0, "stale": 0, "not_server": 0}
    chosen: list[Computer] = []
    for c in computers:
        why = skip_reason(c, flt, now, name_re)
        if why in skipped:
            skipped[why] += 1
        if why is None:
            chosen.append(c)
    chosen.sort(key=lambda x: x.name.lower())
    items = []
    for c in chosen[:max_items]:
        hits, by = match(c, devices)
        ambiguous = len(hits) > 1
        m = hits[0] if len(hits) == 1 else None
        if ambiguous:
            proposed = "skip"
        elif m is not None:
            proposed = "existing" if int(m.id) in hosts_with_row else "link"
        else:
            proposed = "create"
        items.append(
            {
                "guid": c.guid,
                "name": c.name,
                "dns_host_name": c.dns,
                "os": c.os,
                "os_version": c.os_version,
                "dn": c.dn,
                "last_logon": c.last_logon.isoformat().replace("+00:00", "Z")
                if c.last_logon
                else None,
                "match": {"device_id": int(m.id), "device_name": m.name, "by": by}
                if m is not None
                else None,
                "ambiguous": ambiguous,
                "proposed": proposed,
            }
        )
    return {
        "items": items,
        "total": len(chosen),
        "capped": len(chosen) > max_items,
        "cap": max_items,
        "setting": "infra_ad_import_max",
        "skipped": skipped,
    }


def filter_text(flt: Any) -> dict[str, Any]:
    return {"server_os_only": flt.server_os_only, "skip_disabled": flt.skip_disabled,
            "stale_days": flt.stale_days, "name_regex": flt.name_regex}  # fmt: skip


# ---------------------------------------------------------------- import (database)
async def devices_and_rows(session: Any) -> tuple[list[Any], set[int]]:
    """Every device (id, name, host) and the devices that already have a server row."""
    from sqlalchemy import text

    devs = list((await session.execute(text("SELECT id, name, host FROM devices"))).all())
    rows = {
        int(r.device_id)
        for r in await session.execute(text("SELECT device_id FROM infra_winrm_hosts"))
    }
    return devs, rows


@dataclass
class ImportResult:
    created: list[int] = field(default_factory=list)
    linked: list[int] = field(default_factory=list)
    skipped: int = 0
    bindings_ok: int = 0
    bindings_failed: int = 0
    binding_ids: list[int] = field(default_factory=list)


async def apply_import(
    rt: Any,
    items: Sequence[Mapping[str, Any]],
    overrides: Mapping[str, str],
    group_id: int,
    templates: Sequence[str],
    lang: str,
) -> ImportResult:
    """Create / link the previewed computers into `group_id` (≤ IMPORT_BATCH per transaction),
    `infra_kind = server`, the templates bound with their defaults (S1 `bind_defaults`) and the
    server row of each `winrm` binding. A link target linked meanwhile is skipped."""
    from sqlalchemy import select

    from netmon.infra.inventory.hosts import bind_defaults
    from netmon.infra.servers import hosts
    from netmon.models import Device
    from netmon.models.infra import TemplateBinding

    todo: list[tuple[Mapping[str, Any], str]] = []
    res = ImportResult()
    for it in items:
        how = overrides.get(str(it["guid"]), it["proposed"])
        if it["proposed"] == "existing" or how == "skip":
            res.skipped += 1
            continue
        if how == "link" and (it["match"] is None or it["ambiguous"]):
            res.skipped += 1
            continue
        todo.append((it, how))
    seen_links: set[int] = set()
    for start in range(0, len(todo), IMPORT_BATCH):
        async with rt.sessionmaker() as session:
            for it, how in todo[start : start + IMPORT_BATCH]:
                if how == "link":
                    did = int(it["match"]["device_id"])
                    dev = await session.get(Device, did)
                    if dev is None or did in seen_links:
                        res.skipped += 1
                        continue
                    seen_links.add(did)
                    dev.infra_kind = "server"
                    res.linked.append(did)
                else:
                    dev = Device(
                        group_id=group_id,
                        name=str(it["name"])[:255],
                        # no dNSHostName: the computer name (resolved by the search domain)
                        host=str(it["dns_host_name"] or it["name"])[:255],
                        infra_kind="server",
                        enabled=True,
                    )
                    session.add(dev)
                    await session.flush()
                    res.created.append(int(dev.id))
                for tid in templates:
                    err = await bind_defaults(session, dev, tid, lang)
                    if err is not None:
                        res.bindings_failed += 1
                        continue
                    res.bindings_ok += 1
                    await session.flush()
                    b = (
                        (
                            await session.execute(
                                select(TemplateBinding).where(
                                    TemplateBinding.device_id == dev.id,
                                    TemplateBinding.template_id == tid,
                                )
                            )
                        )
                        .scalars()
                        .first()
                    )
                    if b is not None:
                        await hosts.binding_created(session, b)
                        res.binding_ids.append(int(b.id))
            await session.commit()
    return res
