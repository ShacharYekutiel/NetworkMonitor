"""[infra-S5] S5-03 authentication plugins for the TDS login (architecture § IT.10.4). Collector
code: no database.

The credential's `auth` decides; there is no fallback to another method:
- `sql`: a SQL login (user name and password in LOGIN7, inside TLS) — no plugin;
- `kerberos`: SPN `MSSQLSvc/<spn_host or host>:<port>`; a ticket from the password through S3's
  raw-gssapi initiator (`infra/winrm/gss.py`, in-memory credentials, mutual authentication
  required) — or SSPI on native Windows; an IP address as the SPN host is refused
  (`ip_address_kerberos`). pytds's own Kerberos / NTLM classes are never used;
- `ntlm`: pyspnego (`infra/winrm/ntlm.py`), only while `infra_ntlm_allowed` is ON
  (`ntlm_disabled`, nothing sent);
- `service_identity`: SSPI with the service's own account, native Windows only
  (`not_available_here`).

The plugin is pytds's `AuthProtocol` seam (`create_packet` / `handle_next` / `close`): the
first token goes in LOGIN7, the server's SSPI tokens are answered by `handle_next`. Failures
become `SqlError("login", reason)`: `login_failed` (counts for the F0 back-off) for a refused
account, else the IT.8.7 Kerberos reason (`clock_skew`, `spn_unknown`, `kdc_unreachable`,
`realm_unknown`, …). No message carries the password.

[infra-owner §8] The SPN carries the realm (`spn_name`): `MSSQLSvc/<host>:<port>@<REALM>` when the
SPN host is in the client realm's DNS domain, else the host-based name (`gss.py`: krb5 finds the
realm through `[domain_realm]` / referrals, as for WinRM). A realm-less principal name needed
`default_realm`, which the product's krb5.conf never has: every SQL Server Kerberos login failed
locally ("does not specify default realm") while WinRM with the same user worked. A failure keeps
MIT's own text and its finer cause (`SqlError.kerberos`, api.md `KerberosFailure`)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netmon.infra.sql.client import SqlError
from netmon.infra.winrm import gss, kerberos, ntlm

AUTHS = ("sql", "kerberos", "ntlm", "service_identity")
SERVICE = "MSSQLSvc"
NTLM_DISABLED = "NTLM is turned off (setting infra_ntlm_allowed)"
NOT_AVAILABLE_HERE = "the service identity is available only on the native Windows install"


def spn(host: str, port: int) -> str:
    return f"{SERVICE}/{host}:{int(port)}"


def spn_name(spn_host: str, port: int, client_principal: str) -> str:
    """The service principal asked for: with the client's realm when the SPN host is in that
    realm's DNS domain (`sql1.corp.example` and `user@CORP.EXAMPLE`), else without a realm (then
    imported as a host-based name, `gss.py`)."""
    base = spn(spn_host, port)
    realm = client_principal.rpartition("@")[2] if "@" in client_principal else ""
    domain = realm.lower()
    if domain and (spn_host == domain or spn_host.endswith("." + domain)):
        return f"{base}@{realm.upper()}"
    return base


def _login_error(exc: kerberos.KerberosError) -> SqlError:
    reason = "login_failed" if exc.reason == "auth_failed" else exc.reason
    err = SqlError("login", reason, exc.message)
    err.kerberos = exc.details()
    return err


class TdsAuth:
    """pytds `AuthProtocol` over a `gss.GssKerberos` / `ntlm.SpnegoAuth` context."""

    def __init__(self, ctx: Any, mechanism: str, *, mutual: bool) -> None:
        self._ctx = ctx  # its `secrets()` (the password) are cut from a library's error text
        self.mechanism = mechanism
        self.mutual = mutual  # Kerberos: the server must prove its identity
        # recorded when the context completes: pytds calls close() (which resets the context)
        # as soon as LOGINACK arrives, before our verify() runs (QA4 finding on S5-03)
        self.completed = False

    def _step(self, token: bytes | None) -> bytes:
        try:
            out = bytes(self._ctx.step(token) or b"")
            if getattr(self._ctx, "complete", False):
                self.completed = True
            return out
        except kerberos.KerberosError as exc:
            raise _login_error(exc) from None
        except SqlError:
            raise
        except Exception as exc:  # noqa: BLE001 - a pyspnego / gssapi failure
            # [infra-owner §8] the library's own text kept, sanitised (the password cut)
            fn = getattr(self._ctx, "secrets", None)
            cut = tuple(str(x) for x in fn() if x) if callable(fn) else ()
            gss = kerberos.gss_text(f"{type(exc).__name__}: {exc}", cut)
            if self.mechanism != "ntlm":  # Kerberos through SSPI: classified as MIT's text
                kerr = kerberos.error_of(None, str(exc), secrets=cut)
                if kerr.cause is not None:
                    kerr.gss = gss
                    raise _login_error(kerr) from None
            err = SqlError(
                "login", "login_failed", f"{self.mechanism} authentication failed "
                f"({type(exc).__name__})",
            )  # fmt: skip
            if self.mechanism == "ntlm":  # not Kerberos: the text in the message only
                err.message = kerberos.with_gss(err.message, gss)
            else:
                err.kerberos = kerberos.failure(None, gss)
            raise err from None

    def create_packet(self) -> bytes:
        return self._step(None)

    def handle_next(self, packet: bytes) -> bytes | None:
        out = self._step(bytes(packet))
        return out or None

    def close(self) -> None:
        reset = getattr(self._ctx, "reset", None)
        if reset is not None:
            reset()

    @property
    def complete(self) -> bool:
        return self.completed or bool(getattr(self._ctx, "complete", False))

    def verify(self) -> None:
        """After LOGINACK: mutual authentication done (Kerberos)."""
        if self.mutual and not self.complete:
            raise SqlError(
                "login", "login_failed",
                "the server did not complete Kerberos mutual authentication",
            )  # fmt: skip


def plugin(
    host: str,
    secret: Mapping[str, Any],
    *,
    port: int,
    ntlm_allowed: bool = False,
    sso_realm: str | None = None,
) -> TdsAuth | None:
    """The plugin of the credential's method (None for a SQL login); raises `SqlError`."""
    method = str(secret.get("auth") or "sql")
    if method not in AUTHS:
        raise SqlError("login", "login", f"unknown authentication {method}")
    if method == "sql":
        return None
    user = str(secret.get("username") or "")
    password = secret.get("password")
    if method == "ntlm":
        if not ntlm_allowed:
            raise SqlError("login", "ntlm_disabled", NTLM_DISABLED)
        if not ntlm.available():
            raise SqlError("login", "not_installed", "NTLM is not available (pyspnego missing)")
        if not user or not password:
            raise SqlError("login", "no_credentials", "No database credentials")
        ctx = ntlm.ntlm(user, str(password), host, service=SERVICE)
        return TdsAuth(ctx, "ntlm", mutual=False)
    try:
        spn_host = kerberos.spn_host(host, secret.get("spn_host"))
    except kerberos.KerberosError as exc:
        raise SqlError("login", exc.reason, exc.message) from None
    target = f"{spn_host}:{int(port)}"
    if method == "service_identity":
        if not ntlm.sspi_available():
            raise SqlError("login", "not_available_here", NOT_AVAILABLE_HERE)
        return TdsAuth(ntlm.sspi(target, service=SERVICE), "service_identity", mutual=False)
    # kerberos
    if not user or not password:
        raise SqlError("login", "no_credentials", "No database credentials")
    if ntlm.sspi_available():  # native Windows: SSPI, never gssapi
        ctx = ntlm.sspi(target, user, str(password), service=SERVICE)
        return TdsAuth(ctx, "kerberos", mutual=False)
    ok, why = gss.available()
    if not ok:
        reason = why or "kerberos_not_installed"
        if reason == "gssapi_missing":
            reason = "kerberos_not_installed"
        raise SqlError("login", reason, "Kerberos is not available in this installation")
    name = kerberos.principal(user, secret.get("realm"), sso_realm)
    ctx = gss.GssKerberos(
        name, spn_host, password=str(password), spn=spn_name(spn_host, port, name)
    )
    return TdsAuth(ctx, "kerberos", mutual=True)
