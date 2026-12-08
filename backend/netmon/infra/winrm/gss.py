"""[infra-S3] S3-02 the WinRM Kerberos initiator on raw `gssapi` — the ONLY module that imports it,
lazily (architecture § IT.8.1 / IT.8.12, QA finding, lead ruling option (b)). Collector code.

- A SPNEGO context restricted to the krb5 mech (`gssapi.raw.set_neg_mechs`; where that extension is
  missing, the bare krb5 mech under the same `Negotiate` scheme), flags mutual | sequence |
  integrity | confidentiality; the server's final token is checked (mutual authentication) before
  a reply is trusted (`complete`).
- Credentials (`kerberos.py` decides which): a password → `acquire_cred_with_password` (in memory,
  never a file); a keytab → `Credentials(store={"client_keytab", "ccache": "MEMORY:…"})` with the
  keytab materialised by `kerberos.materialised_keytab` only while the first token is made.
- WinRM message encryption: `wrap_iov` / `unwrap_iov` with HEADER, DATA, PADDING (MS-WSMV).
- Every call is synchronous: callers run them in a thread (`auth.py`).
- GSS failures become `kerberos.KerberosError(reason, text)` with IT.8.7's reasons."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from netmon.infra.winrm import kerberos

KRB5_MECH = "1.2.840.113554.1.2.2"
SPNEGO_MECH = "1.3.6.1.5.5.2"


def available() -> tuple[bool, str | None]:
    """(Kerberos usable, reason): api.md `capabilities.winrm_kerberos`."""
    try:
        import gssapi.raw as raw
    except ImportError:
        return False, "gssapi_missing"
    if not hasattr(raw, "acquire_cred_with_password"):
        return False, "password_extension_missing"
    return True, None


def password_supported() -> bool:
    try:
        import gssapi.raw as raw
    except ImportError:
        return False
    return hasattr(raw, "acquire_cred_with_password")


def _code(exc: Any) -> int | None:
    c = getattr(exc, "min_code", None)
    if not isinstance(c, int):
        return None
    return c - 2**32 if c >= 2**31 else c


class GssKerberos:
    """One initiator context per WinRM connection. `keytab` is a callable giving a context
    manager that yields the materialised keytab path (deleted afterwards)."""

    def __init__(
        self,
        principal: str,
        spn_host: str,
        *,
        password: str | None = None,
        keytab: Callable[[], Any] | None = None,
        spn: str | None = None,
    ) -> None:
        if (password is None) == (keytab is None):
            raise ValueError("a password or a keytab")
        self.principal = principal
        self.spn_host = spn_host
        # [infra-S5] a full service principal (`MSSQLSvc/<host>:<port>`) instead of the WinRM
        # `HTTP@<spn_host>`. [infra-owner §8] With its realm (`…@REALM`) it is imported as a
        # Kerberos principal name; without one as the host-based name `MSSQLSvc@<host>:<port>`,
        # whose realm krb5 finds as WinRM's (`[domain_realm]`, else the referral realm). A
        # realm-less principal name needs `default_realm`, which the product's krb5.conf does
        # not have: MIT failed "does not specify default realm" before asking for a ticket.
        self.spn = spn
        self._password = password
        self._keytab = keytab
        self._ctx: Any = None
        self.mech = "spnego"

    # ---- credentials and context
    def _mechs(self) -> tuple[Any, Any]:
        """(context mech, credential mechs): SPNEGO restricted to krb5 when `set_neg_mechs`
        exists (the credentials must then be SPNEGO ones), else the bare krb5 mech."""
        import gssapi
        import gssapi.raw as raw

        krb5 = gssapi.OID.from_int_seq(KRB5_MECH)
        if hasattr(raw, "set_neg_mechs"):
            spnego = gssapi.OID.from_int_seq(SPNEGO_MECH)
            self.mech = "spnego"
            return spnego, [spnego]
        self.mech = "krb5"
        return krb5, [krb5]

    def _context(self, creds: Any, mech: Any) -> Any:
        import gssapi
        import gssapi.raw as raw

        if self.mech == "spnego":
            raw.set_neg_mechs(creds, [gssapi.OID.from_int_seq(KRB5_MECH)])
        flags = (
            gssapi.RequirementFlag.mutual_authentication
            | gssapi.RequirementFlag.out_of_sequence_detection
            | gssapi.RequirementFlag.integrity
            | gssapi.RequirementFlag.confidentiality
        )
        if self.spn and "@" in self.spn:
            spn = gssapi.Name(self.spn, gssapi.NameType.kerberos_principal)
        elif self.spn:
            service, _, host_port = self.spn.partition("/")
            spn = gssapi.Name(f"{service}@{host_port}", gssapi.NameType.hostbased_service)
        else:
            spn = gssapi.Name(f"HTTP@{self.spn_host}", gssapi.NameType.hostbased_service)
        return gssapi.SecurityContext(
            name=spn, creds=creds, mech=mech, flags=flags, usage="initiate"
        )

    def _first_token(self) -> bytes:
        import gssapi
        import gssapi.raw as raw

        name = gssapi.Name(self.principal, gssapi.NameType.kerberos_principal)
        mech, mechs = self._mechs()
        if self._password is not None:
            if not hasattr(raw, "acquire_cred_with_password"):
                raise kerberos.KerberosError(
                    "password_extension_missing",
                    "this gssapi cannot use a password (use a keytab)",
                )
            creds = raw.acquire_cred_with_password(
                name, self._password.encode(), usage="initiate", mechs=mechs
            ).creds
            self._ctx = self._context(creds, mech)
            return bytes(self._ctx.step() or b"")
        assert self._keytab is not None
        with self._keytab() as path:  # the file exists only while the ticket is obtained
            creds = gssapi.Credentials(
                name=name,
                usage="initiate",
                mechs=mechs,
                store={"client_keytab": str(path), "ccache": kerberos.memory_ccache()},
            )
            self._ctx = self._context(creds, mech)
            return bytes(self._ctx.step() or b"")

    def step(self, in_token: bytes | None) -> bytes:
        """The next token (b"" when there is none to send)."""
        import gssapi.exceptions

        try:
            if self._ctx is None:
                return self._first_token()
            out = self._ctx.step(in_token)
            return bytes(out or b"")
        except kerberos.KerberosError:
            raise
        except gssapi.exceptions.GSSError as exc:
            raise kerberos.error_of(
                _code(exc), str(exc), self.spn_host, self.spn, secrets=self.secrets()
            ) from None

    def secrets(self) -> tuple[str, ...]:
        """[infra-owner §8] what is cut from MIT's text before it is kept (the password)."""
        return (self._password,) if self._password else ()

    @property
    def complete(self) -> bool:
        return bool(self._ctx is not None and self._ctx.complete)

    def reset(self) -> None:
        self._ctx = None

    # ---- MS-WSMV message encryption
    def wrap_winrm(self, data: bytes) -> tuple[bytes, bytes]:
        from gssapi.raw import IOV, IOVBufferType, wrap_iov

        iov = IOV(IOVBufferType.header, data, IOVBufferType.padding, std_layout=False)
        wrap_iov(self._ctx, iov, confidential=True)
        return iov[0].value or b"", (iov[1].value or b"") + (iov[2].value or b"")

    def unwrap_winrm(self, header: bytes, data: bytes) -> bytes:
        from gssapi.raw import IOV, IOVBufferType, unwrap_iov

        iov = IOV((IOVBufferType.header, False, header), data, IOVBufferType.data, std_layout=False)
        unwrap_iov(self._ctx, iov)
        return bytes(iov[1].value or b"")
