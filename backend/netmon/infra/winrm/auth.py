"""[infra-S3] S3-02 WinRM authentication: scheme selection, Basic, client certificate, and the
MS-WSMV `multipart/encrypted` framing (architecture § IT.8.3 / IT.8.12). Collector code.

**The credential's `auth` decides the mechanism, never the server's offer**; there is no fallback
from Kerberos to NTLM (a Kerberos failure is reported with its reason).

| auth | how | transport rules |
|---|---|---|
| `basic` | httpx Basic per request | HTTPS only (`basic_needs_https`) |
| `certificate` | TLS client certificate + the WS-Man mutual secprofile header | HTTPS only |
| `kerberos` | `gss.py` (raw gssapi); native Windows: SSPI (`ntlm.py`) | HTTP: encrypted |
| `ntlm` | `ntlm.py` (pyspnego, pure Python) | only while `infra_ntlm_allowed` (`ntlm_disabled`) |
| `service_identity` | SSPI on the native Windows install only (`not_available_here`) | |

HTTP (5985) only while `infra_winrm_https_only` is OFF (`http_not_allowed`), and then only with
Kerberos / NTLM message encryption. Negotiate / Kerberos / NTLM authenticate the TCP connection
(HTTP.sys): the client keeps one connection, authenticates with an empty POST, verifies the
server's final token, then sends (on HTTP: encrypted) bodies; a 401 later re-authenticates once.
GSS / SSPI calls are synchronous: they run in a bounded thread pool
(`infra_collect_threads_winrm`)."""

from __future__ import annotations

import asyncio
import base64
import os
import re
import struct
from dataclasses import dataclass, field
from typing import Any

import httpx

from netmon.infra.winrm import kerberos

CERT_AUTH = "http://schemas.dmtf.org/wbem/wsman/1/wsman/secprofile/https/mutual"
BOUNDARY = b"Encrypted Boundary"
ENC_PROTOCOL = "application/HTTP-SPNEGO-session-encrypted"
ENC_CTYPE = f'multipart/encrypted;protocol="{ENC_PROTOCOL}";boundary="{BOUNDARY.decode()}"'
AUTHS = ("kerberos", "ntlm", "basic", "certificate", "service_identity")
NOT_INSTALLED_TEXT = (
    "Kerberos is not available in this installation: the Python gssapi package (the kerberos "
    "extra) is missing"
)
PASSWORD_EXTENSION_TEXT = "this installation's gssapi cannot sign in with a password; use a keytab"


@dataclass(frozen=True)
class Policy:
    https_only: bool = True  # infra_winrm_https_only
    ntlm_allowed: bool = False  # infra_ntlm_allowed


class AuthRefused(Exception):
    """A credential this installation / policy refuses: `step`, `error_class` (the collection
    state), `reason` (IT.8.7, for the connection test)."""

    def __init__(
        self, step: str, error_class: str, reason: str, message: str, message_he: str | None = None
    ) -> None:
        super().__init__(message)
        self.step = step
        self.error_class = error_class
        self.reason = reason
        self.message = message
        self.message_he = message_he  # [infra-S6] a Kerberos text's own Hebrew, when it has one


# ------------------------------------------------------------------ the thread pool
_THREADS = max(2, min(8, os.cpu_count() or 2))
_sem: asyncio.Semaphore | None = None
_sem_loop: Any = None


def set_threads(n: int) -> None:
    """`infra_collect_threads_winrm` (the runtime sets it; automatic by default)."""
    global _THREADS, _sem
    _THREADS = max(1, int(n))
    _sem = None


async def in_thread(fn: Any, *args: Any) -> Any:
    global _sem, _sem_loop
    loop = asyncio.get_running_loop()
    if _sem is None or _sem_loop is not loop:
        _sem, _sem_loop = asyncio.Semaphore(_THREADS), loop
    async with _sem:
        return await asyncio.to_thread(fn, *args)


# ------------------------------------------------------------------ connection authentication
@dataclass
class ConnAuth:
    """A connection-bound context (`gss.GssKerberos` / `ntlm.SpnegoAuth`) and its scheme."""

    ctx: Any
    scheme: str = "Negotiate"
    mechanism: str = "kerberos"  # kerberos | ntlm | service_identity
    offered: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return bool(self.ctx.complete)

    async def step(self, token: bytes | None) -> bytes:
        try:
            return await in_thread(self.ctx.step, token)
        except kerberos.KerberosError:
            raise
        except Exception as exc:  # pyspnego / SSPI failures: no secret in the text
            # [infra-owner §8] the library's own text kept, sanitised (`kerberos.gss_text`)
            gss = kerberos.gss_text(f"{type(exc).__name__}: {exc}", _secrets_of(self.ctx))
            text = f"{self.mechanism} failed: {type(exc).__name__}"
            if self.mechanism == "ntlm":  # not Kerberos: the text in the message only
                raise kerberos.KerberosError("auth_failed", kerberos.with_gss(text, gss)) from None
            err = kerberos.error_of(None, str(exc), secrets=_secrets_of(self.ctx))
            if err.cause is not None:  # Kerberos through SSPI: classified as MIT's text
                err.gss = gss
                raise err from None
            raise kerberos.KerberosError("auth_failed", text, gss=gss) from None

    def reset(self) -> None:
        self.ctx.reset()

    def header(self, token: bytes) -> str:
        return f"{self.scheme} {base64.b64encode(token).decode()}"

    def choose_scheme(self, www_authenticate: list[str]) -> bool:
        """The server's offer on a 401: Negotiate when offered (the WinRM default with Kerberos
        too); else `Kerberos` for a Kerberos credential when that is all it offers. True when the
        scheme changed (the handshake starts again)."""
        offered = [h.split(" ", 1)[0].strip().lower() for h in www_authenticate]
        self.offered = offered
        if "negotiate" in offered or self.scheme.lower() in offered:
            return False
        if self.mechanism == "kerberos" and "kerberos" in offered:
            self.scheme = "Kerberos"
            return True
        return False


def _secrets_of(ctx: Any) -> tuple[str, ...]:
    """The secrets a context holds, cut from a library's text (`gss.GssKerberos.secrets`,
    `ntlm.SpnegoAuth.secrets`)."""
    fn = getattr(ctx, "secrets", None)
    return tuple(str(x) for x in fn() if x) if callable(fn) else ()


def token_of(www_authenticate: list[str], scheme: str) -> bytes | None:
    for h in www_authenticate:
        name, _, tok = h.strip().partition(" ")
        if name.lower() == scheme.lower() and tok.strip():
            try:
                return base64.b64decode(tok.strip(), validate=True)
            except ValueError:
                return None
    return None


# ------------------------------------------------------------------ MS-WSMV framing
def encrypt_body(conn: ConnAuth, plain: bytes) -> bytes:
    header, data = conn.ctx.wrap_winrm(plain)
    return (
        b"--" + BOUNDARY + b"\r\n\tContent-Type: " + ENC_PROTOCOL.encode() + b"\r\n"
        b"\tOriginalContent: type=application/soap+xml;charset=UTF-8;Length="
        + str(len(plain)).encode()
        + b"\r\n--" + BOUNDARY + b"\r\n\tContent-Type: application/octet-stream\r\n"
        + struct.pack("<I", len(header)) + header + data
        + b"--" + BOUNDARY + b"--\r\n"
    )  # fmt: skip


class FramingError(ValueError):
    pass


def decrypt_body(conn: ConnAuth, body: bytes) -> bytes:
    """An encrypted reply → its SOAP bytes. The payload is cut exactly: from the octet-stream
    part's header to the final `--Encrypted Boundary--` (found from the end, so encrypted bytes
    that happen to contain the boundary text cannot cut it); the stated Length must match."""
    m = re.search(rb"OriginalContent:[^\r\n]*Length=(\d+)", body)
    marker = b"application/octet-stream\r\n"
    start = body.find(marker)
    end = body.rfind(b"--" + BOUNDARY + b"--")
    if m is None or start < 0 or end < start + len(marker) + 4:
        raise FramingError("the encrypted answer is not MS-WSMV framed")
    length = int(m.group(1))
    payload = body[start + len(marker) : end]
    hlen = struct.unpack("<I", payload[:4])[0]
    if hlen > len(payload) - 4:
        raise FramingError("the encrypted answer's header length is wrong")
    try:
        plain = conn.ctx.unwrap_winrm(payload[4 : 4 + hlen], payload[4 + hlen :])
    except Exception:  # noqa: BLE001 - any unwrap failure: the answer is not trusted
        raise FramingError("the encrypted answer could not be decrypted") from None
    if len(plain) < length:  # longer: cipher padding (RC4), cut to the stated length
        raise FramingError(f"the encrypted answer is shorter than its stated length {length}")
    return plain[:length]


# ------------------------------------------------------------------ the plan of one credential
@dataclass
class Plan:
    transport: str
    port: int
    basic: httpx.Auth | None = None
    conn: ConnAuth | None = None
    cert: tuple[str, str] | None = None  # client certificate and key (PEM)
    encrypt: bool = False
    headers: dict[str, str] = field(default_factory=dict)
    secrets: list[str] = field(default_factory=list)


def plan(
    secret: dict[str, Any], device_host: str, policy: Policy, *, sso_realm: str | None = None,
    ident: str = "",
) -> Plan:  # fmt: skip
    """The authentication of one credential, or `AuthRefused` with the stated reason."""
    from netmon.infra.winrm import gss, ntlm

    method = str(secret.get("auth") or "kerberos")
    if method not in AUTHS:
        raise AuthRefused("auth", "error", "auth_failed", f"unknown WinRM authentication {method}")
    transport = str(secret.get("transport") or "https")
    if transport not in ("https", "http"):
        raise AuthRefused(
            "connect", "protocol", "http_not_allowed", f"unknown transport {transport}"
        )
    port = int(secret.get("port") or (5986 if transport == "https" else 5985))
    if transport == "http":
        if policy.https_only:
            raise AuthRefused(
                "connect", "protocol", "http_not_allowed",
                "WinRM over HTTP is turned off (setting infra_encrypted_transport_only)",
            )  # fmt: skip
        if method in ("basic", "certificate"):
            raise AuthRefused(
                "connect", "protocol", "basic_needs_https",
                f"{method} authentication needs HTTPS "
                "(no message encryption without Kerberos / NTLM)",
            )  # fmt: skip
    p = Plan(transport=transport, port=port, encrypt=transport == "http")
    p.secrets = [str(secret[k]) for k in ("password", "keytab", "client_key_pem") if secret.get(k)]
    user = str(secret.get("username") or "")
    if method == "basic":
        if not user:
            raise AuthRefused("auth", "no_credentials", "auth_failed", "No WinRM credentials")
        p.basic = httpx.BasicAuth(user, str(secret.get("password") or ""))
        return p
    if method == "certificate":
        if not secret.get("client_cert_pem") or not secret.get("client_key_pem"):
            raise AuthRefused("auth", "no_credentials", "auth_failed", "No client certificate")
        p.cert = (str(secret["client_cert_pem"]), str(secret["client_key_pem"]))
        p.headers["Authorization"] = CERT_AUTH
        return p
    if method == "ntlm":
        if not policy.ntlm_allowed:
            raise AuthRefused(
                "auth", "protocol", "ntlm_disabled",
                "NTLM is turned off (setting infra_ntlm_allowed)",
            )  # fmt: skip
        if not ntlm.available():
            raise AuthRefused(
                "auth", "not_installed", "auth_failed", "NTLM is not available (pyspnego missing)"
            )
        if not user:
            raise AuthRefused("auth", "no_credentials", "auth_failed", "No WinRM credentials")
        p.conn = ConnAuth(
            ntlm.ntlm(user, str(secret.get("password") or ""), device_host), mechanism="ntlm"
        )
        return p
    if method == "service_identity":
        if not ntlm.sspi_available():
            raise AuthRefused(
                "auth", "not_installed", "not_available_here",
                "the service identity is available only on the native Windows install",
            )  # fmt: skip
        try:
            host = kerberos.spn_host(device_host, secret.get("spn_host"))
        except kerberos.KerberosError as exc:
            raise AuthRefused("auth", "protocol", exc.reason, exc.message, exc.message_he) from None
        p.conn = ConnAuth(ntlm.sspi(host), mechanism="service_identity")
        return p
    # kerberos
    if not user:
        raise AuthRefused("auth", "no_credentials", "auth_failed", "No WinRM credentials")
    try:
        host = kerberos.spn_host(device_host, secret.get("spn_host"))
    except kerberos.KerberosError as exc:
        raise AuthRefused("auth", "protocol", exc.reason, exc.message, exc.message_he) from None
    if ntlm.sspi_available():  # native Windows: SSPI, never gssapi
        p.conn = ConnAuth(ntlm.sspi(host, user, secret.get("password")), mechanism="kerberos")
        return p
    ok, why = gss.available()
    keytab = secret.get("keytab")
    if not ok and not (why == "password_extension_missing" and keytab):
        if why == "password_extension_missing":
            raise AuthRefused(
                "auth", "not_installed", "password_extension_missing", PASSWORD_EXTENSION_TEXT
            )
        raise AuthRefused("auth", "not_installed", "kerberos_not_installed", NOT_INSTALLED_TEXT)
    name = kerberos.principal(user, secret.get("realm"), sso_realm)
    if keytab:
        data = kerberos.keytab_bytes(str(keytab))

        def materialise() -> Any:
            return kerberos.materialised_keytab(data, ident or "cred")

        ctx = gss.GssKerberos(name, host, keytab=materialise)
    else:
        ctx = gss.GssKerberos(name, host, password=str(secret.get("password") or ""))
    p.conn = ConnAuth(ctx, mechanism="kerberos")
    return p
