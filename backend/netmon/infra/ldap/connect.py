"""[infra-S6] S6-01 egress-checked LDAP connections (architecture § IT.11.4, IT.11.5; NL-2).

- `check_targets(targets)` (**request time**): each target host resolved and **every** address
  checked by `util.egress`; a blocked host is dropped (all blocked → `connect` / `refused`), a
  name that does not resolve too (none left → `resolve` / `unreachable`).
- `connect(...)` (**connect time**): the addresses are checked **again**, then ldap3 is handed a
  checked address literal (never a name it would resolve itself); the TLS server name and the
  certificate's name check stay the target's host name. On a failed **connect** only
  (refused, unreachable, timeout before TLS) the next checked address — then the next target —
  is tried, in resolver order (the 09c9638 rule). A TLS failure or a bind answer is that
  server's answer (`LdapError.final`): nothing else is tried, so a password is never sent twice.
- LDAPS or StartTLS only when a password is sent (plain LDAP → `plain_ldap_refused`); the
  anonymous RootDSE probe (`probe` kind, no credential) may use `none`.
- TLS: `tlspin` semantics — the system store (+ `ca_pem`) with the host name checked, or, only
  with a pin, no chain check but the certificate's SHA-256 must equal the pin; checked right after
  the handshake, before the bind.
- After the bind the RootDSE's naming contexts are read (one base search).

Blocking ldap3 work runs in a bounded thread pool (`in_thread`), never on the event loop.
Messages are ours (step, reason, LDAP result code): no server text, no bind name, no password
(NL-3). Collector code: no database."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import socket
import ssl
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import httpx

from netmon.util import egress

MAX_ADDRESSES = egress.MAX_ADDRESSES
MAX_THREADS = 8
SECURITIES = ("ldaps", "starttls")
DEFAULT_PORT = {"ldaps": 636, "starttls": 389, "none": 389}
INVALID_CREDENTIALS = 49
ROOTDSE_CONTEXTS = (
    "defaultNamingContext",
    "configurationNamingContext",
    "schemaNamingContext",
)
# the RootDSE attributes the anonymous `probe` mode `ldap_rootdse` reports (IT.11.3)
ROOTDSE_PROBE = ("defaultNamingContext", "dnsHostName", "supportedLDAPVersion", "currentTime")
ROOTDSE_READ = tuple(dict.fromkeys((*ROOTDSE_CONTEXTS, *ROOTDSE_PROBE)))

_POOL = ThreadPoolExecutor(max_workers=MAX_THREADS, thread_name_prefix="netmon-ldap")


def installed() -> bool:
    try:
        import ldap3  # noqa: F401
    except ImportError:  # pragma: no cover - a main dependency
        return False
    return True


async def in_thread[T](fn: Callable[..., T], *args: Any) -> T:
    """`fn(*args)` in the LDAP thread pool (at most `MAX_THREADS` at once)."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_POOL, lambda: fn(*args))


class LdapError(Exception):
    """A failed step: `step` ∈ resolve / connect / tls / bind / read, `reason` per api.md
    (`refused`, `unreachable`, `timeout`, `tls`, `bind_failed`, `plain_ldap_refused`, …).
    `final`: the server answered (TLS, bind): no other address may be tried."""

    def __init__(
        self,
        step: str,
        reason: str,
        message: str,
        *,
        final: bool = True,
        certificate_sha256: str | None = None,
    ) -> None:
        super().__init__(message)
        self.step = step
        self.reason = reason
        self.message = message
        self.final = final
        self.certificate_sha256 = certificate_sha256
        self.tried = 0


@dataclass(frozen=True)
class Target:
    host: str
    port: int


@dataclass
class TlsPolicy:
    """The TLS fields of a credential (`verify_tls`, `ca_pem`, `pinned_sha256`)."""

    verify: bool = True
    ca_pem: str | None = None
    pin: str | None = None
    # the anonymous RootDSE probe sends no credential: it may skip the chain check without a pin
    anonymous: bool = False

    @classmethod
    def of(cls, secret: Mapping[str, Any] | None) -> TlsPolicy:
        s = dict(secret or {})
        pin = s.get("pinned_sha256")
        pin = str(pin).lower().replace(":", "") if pin else None
        return cls(verify=s.get("verify_tls", True) is not False, ca_pem=s.get("ca_pem"), pin=pin)

    def check(self) -> None:
        if not self.verify and not self.pin and not self.anonymous:
            raise LdapError("tls", "tls", "verify_tls false needs a pinned certificate")


def fingerprint(der: bytes | None) -> str | None:
    return hashlib.sha256(der).hexdigest() if der else None


def _context(policy: TlsPolicy) -> ssl.SSLContext:
    from netmon.infra.kinds import tlspin

    if not policy.verify:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return ctx
    # the system store (+ the credential's CA); the shared context is never changed here
    return tlspin.tls_context({"verify_tls": True, "ca_pem": policy.ca_pem})


def _peer_der(address: str, port: int, host: str, timeout: float, ldaps: bool) -> bytes | None:
    """The server's certificate after a failed verification (offered for pinning): one more
    handshake to the same checked address, no chain check, nothing sent after it. StartTLS
    servers are not probed (that needs an LDAP exchange first)."""
    if not ldaps:
        return None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((address, port), timeout=timeout) as s:
            with ctx.wrap_socket(s, server_hostname=host) as w:
                return w.getpeercert(binary_form=True)
    except (OSError, ssl.SSLError):
        return None


def make_tls(policy: TlsPolicy, host: str, address: str, port: int, timeout: float, ldaps: bool):  # noqa: ANN201
    """An ldap3 `Tls` whose `wrap_socket` is ours (stdlib context, host-name check, pin)."""
    from ldap3 import Tls

    class PinTls(Tls):  # type: ignore[misc]
        def __init__(self) -> None:
            super().__init__(validate=ssl.CERT_REQUIRED if policy.verify else ssl.CERT_NONE)
            self.peer_der: bytes | None = None
            self.error: str | None = None

        def wrap_socket(self, connection: Any, do_handshake: bool = False) -> None:
            ctx = _context(policy)
            try:
                wrapped = ctx.wrap_socket(
                    connection.socket,
                    server_hostname=host.rstrip("."),
                    do_handshake_on_connect=True,
                )
            except ssl.SSLCertVerificationError as exc:
                self.error = f"certificate verify failed: {exc.verify_message or 'untrusted'}"
                self.peer_der = _peer_der(address, port, host, timeout, ldaps)
                raise
            except (ssl.SSLError, OSError) as exc:
                self.error = f"TLS handshake failed ({type(exc).__name__})"
                raise
            self.peer_der = wrapped.getpeercert(binary_form=True)
            if policy.pin and fingerprint(self.peer_der) != policy.pin:
                self.error = "the certificate does not match the pinned fingerprint"
                with contextlib.suppress(OSError):
                    wrapped.close()
                raise ssl.SSLError(self.error)
            connection.socket = wrapped

    return PinTls()


@dataclass
class Bound:
    """An open (bound, unless anonymous) read-only ldap3 connection."""

    conn: Any
    target: Target
    address: str
    tried: int
    certificate_sha256: str | None = None
    connect_ms: int = 0
    naming_contexts: dict[str, str] = field(default_factory=dict)
    rootdse: dict[str, Any] = field(default_factory=dict)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.conn.unbind()


class Holder:
    """Lets a cancelled caller close the connection a worker thread is opening / using."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.conn: Any = None
        self.cancelled = False

    def set(self, conn: Any) -> None:
        with self.lock:
            self.conn = conn
            if self.cancelled:
                with contextlib.suppress(Exception):
                    conn.unbind()

    def abort(self) -> None:
        with self.lock:
            self.cancelled = True
            if self.conn is not None:
                with contextlib.suppress(Exception):
                    self.conn.unbind()


# ------------------------------------------------------------------ request / connect time
async def addresses(host: str, port: int, *, timeout: float = 10.0) -> list[str]:
    """The checked addresses of one host (raises `LdapError`)."""
    try:
        addrs = await egress.checked_addresses(host, port, timeout=timeout)
    except egress.EgressBlocked as exc:
        raise LdapError("connect", "refused", str(exc)) from None
    except httpx.ConnectTimeout:
        raise LdapError("resolve", "timeout", "resolving the server name timed out") from None
    except httpx.HTTPError:
        raise LdapError("resolve", "unreachable", "the server name does not resolve") from None
    if not addrs:
        raise LdapError("resolve", "unreachable", "the server name does not resolve")
    return list(addrs[:MAX_ADDRESSES])


async def check_targets(
    targets: Sequence[Target], *, timeout: float = 10.0
) -> list[tuple[Target, list[str]]]:
    """Request time (NL-2): the targets whose every address passes the egress rules, with
    their addresses. Raises the most telling `LdapError` when none is left."""
    out: list[tuple[Target, list[str]]] = []
    refused: LdapError | None = None
    other: LdapError | None = None
    for t in targets:
        try:
            out.append((t, await addresses(t.host, t.port, timeout=timeout)))
        except LdapError as exc:
            if exc.reason == "refused":
                refused = refused or exc
            else:
                other = other or exc
    if not out:
        raise refused or other or LdapError("connect", "refused", "no directory server to use")
    return out


def _connect_error(exc: BaseException) -> LdapError:
    text = " ".join(str(a) for a in getattr(exc, "args", ()) or (str(exc),)).lower()
    if "timed out" in text or "timeout" in text:
        return LdapError("connect", "timeout", "the connection timed out", final=False)
    if "refused" in text:
        return LdapError("connect", "refused", "the connection was refused", final=False)
    return LdapError("connect", "unreachable", "the server is not reachable", final=False)


def _ldap3_host(address: str) -> str:
    """The address as ldap3's `Server` takes it: bare (it brackets an IPv6 address itself and
    refuses a bracketed one with LDAPInvalidServerError), without an IPv6 zone id."""
    return address.split("%", 1)[0]


def open_one(
    target: Target,
    address: str,
    security: str,
    policy: TlsPolicy,
    bind_name: str | None,
    password: str | None,
    timeout: float,
    holder: Holder | None = None,
) -> Bound:
    """Connect to one checked address, TLS (checked before the bind), the simple bind, the
    RootDSE. Blocking. Raises `LdapError` (`final=False` only for a failed connect)."""
    from ldap3 import NONE, SIMPLE, SYNC, Connection, Server

    if security not in (*SECURITIES, "none"):
        raise LdapError("tls", "plain_ldap_refused", "plain LDAP is not allowed")
    if bind_name is not None and (security == "none" or policy.anonymous):
        raise LdapError("tls", "plain_ldap_refused", "plain LDAP is not allowed")
    ldaps = security == "ldaps"
    tls = make_tls(policy, target.host, address, target.port, timeout, ldaps)
    try:
        server = Server(
            _ldap3_host(address),
            port=target.port,
            use_ssl=ldaps,
            tls=tls if security != "none" else None,
            get_info=NONE,
            connect_timeout=timeout,
        )
        conn = Connection(
            server,
            client_strategy=SYNC,
            auto_bind=False,
            auto_referrals=False,
            raise_exceptions=False,
            receive_timeout=max(1, int(timeout)),  # ldap3 packs it into SO_RCVTIMEO: an int
            read_only=True,
            check_names=False,
        )
    except Exception:  # noqa: BLE001 - this address cannot be used: try the next (NL-2)
        raise LdapError(
            "connect", "unreachable", "the server address cannot be used", final=False
        ) from None
    if holder is not None:
        holder.set(conn)
    started = time.monotonic()
    try:
        conn.open()
    except Exception as exc:  # noqa: BLE001 - ldap3 raises many socket / TLS types
        with contextlib.suppress(Exception):
            conn.unbind()
        if tls.error:
            raise LdapError(
                "tls", "tls", tls.error, certificate_sha256=fingerprint(tls.peer_der)
            ) from None
        raise _connect_error(exc) from None
    connect_ms = int((time.monotonic() - started) * 1000)
    try:
        if security == "starttls":
            try:
                ok = bool(conn.start_tls())
            except Exception:  # noqa: BLE001
                ok = False
            if not ok:
                raise LdapError(
                    "tls",
                    "tls",
                    tls.error or "the server refused StartTLS",
                    certificate_sha256=fingerprint(tls.peer_der),
                )
        if security != "none" and not isinstance(conn.socket, ssl.SSLSocket):
            raise LdapError("tls", "tls", "TLS was not established")
        if bind_name is not None:
            conn.user, conn.password, conn.authentication = bind_name, password or "", SIMPLE
            try:
                ok = bool(conn.bind())
            except Exception:  # noqa: BLE001
                raise LdapError(
                    "bind", "bind_failed", "the bind failed (connection lost)"
                ) from None
            if not ok:
                code = (conn.result or {}).get("result")
                reason = "bind_failed"
                text = (
                    "the directory refused the bind (invalid credentials)"
                    if code == INVALID_CREDENTIALS
                    else f"the directory refused the bind (LDAP result {code})"
                )
                raise LdapError("bind", reason, text)
        rootdse = read_rootdse(conn, list(ROOTDSE_READ))
    except LdapError:
        with contextlib.suppress(Exception):
            conn.unbind()
        raise
    return Bound(
        conn=conn,
        target=target,
        address=address,
        tried=0,
        certificate_sha256=fingerprint(tls.peer_der) if security != "none" else None,
        connect_ms=connect_ms,
        naming_contexts={
            k: v for k, v in rootdse.items() if k in ROOTDSE_CONTEXTS and isinstance(v, str)
        },
        rootdse=rootdse,
    )


def read_rootdse(conn: Any, attributes: list[str]) -> dict[str, Any]:
    """One base search of the RootDSE: `{attribute: first value text}`."""
    from ldap3 import BASE

    try:
        conn.search("", "(objectClass=*)", search_scope=BASE, attributes=attributes)
    except Exception:  # noqa: BLE001
        raise LdapError("read", "unreachable", "reading the RootDSE failed") from None
    out: dict[str, Any] = {}
    for e in conn.response or []:
        if e.get("type") != "searchResEntry":
            continue
        raw = e.get("raw_attributes") or {}
        for want in attributes:
            for k, vals in raw.items():
                if k.lower() == want.lower() and vals:
                    vs = [
                        v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v)
                        for v in vals
                    ]
                    out[want] = vs[0] if len(vs) == 1 else vs
    return out


def open_first(
    checked: Sequence[tuple[Target, list[str]]],
    security: str,
    policy: TlsPolicy,
    bind_name: str | None,
    password: str | None,
    timeout: float,
    holder: Holder | None = None,
    opener: Callable[..., Bound] | None = None,
) -> Bound:
    """Every checked address of every target in order until one connects. Blocking."""
    fn = opener or open_one
    last: LdapError | None = None
    tried = 0
    for target, addrs in checked:
        for addr in addrs[:MAX_ADDRESSES]:
            if holder is not None and holder.cancelled:
                raise LdapError("connect", "timeout", "cancelled")
            tried += 1
            try:
                b = fn(target, addr, security, policy, bind_name, password, timeout, holder)
            except LdapError as exc:
                exc.tried = tried
                if exc.final:
                    raise
                last = exc
                continue
            b.tried = tried
            return b
    err = last or LdapError("connect", "refused", "no address to connect to")
    err.final = True
    err.tried = tried
    raise err


async def connect(
    targets: Sequence[Target],
    security: str,
    policy: TlsPolicy,
    bind_name: str | None,
    password: str | None,
    timeout: float,
    *,
    opener: Callable[..., Bound] | None = None,
) -> Bound:
    """Connect time: the targets' addresses checked again, then `open_first` in the pool."""
    if security not in (*SECURITIES, "none") or (
        bind_name is not None and (security == "none" or policy.anonymous)
    ):
        raise LdapError("tls", "plain_ldap_refused", "plain LDAP is not allowed")
    policy.check()
    checked = await check_targets(targets, timeout=min(10.0, max(1.0, timeout)))
    holder = Holder()
    try:
        return await in_thread(
            open_first, checked, security, policy, bind_name, password, timeout, holder, opener
        )
    except asyncio.CancelledError:
        holder.abort()
        raise
