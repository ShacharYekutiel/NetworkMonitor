"""[infra-S1] TLS of the vSphere collector (architecture § IT.6.3): the credential's verify / CA /
pin with exactly the guarantee of `netmon.infra.kinds.tlspin`, and the name binding that lets the
socket go to the egress-checked IP while SNI and the hostname check use the configured name.

`NameBoundContext` wraps an `ssl.SSLContext` (by delegation: the verifying context may be the
process-wide shared one, which must not be copied or changed) and overrides `wrap_socket`:

- `server_hostname` is always the configured name (pyVmomi / http.client pass the address);
- right after the handshake, the SHA-256 of the peer's DER certificate is compared with the
  credential's `pinned_sha256`; on a mismatch the socket is closed and `PinMismatch` raised —
  **before the first request byte**, so no SOAP body and no credential reaches that server.

pyVmomi's own `thumbprint` argument is never used (it is only a fallback after a failed chain
verification and is not checked on the first request). Pure: no pyVmomi, no database."""

from __future__ import annotations

import hashlib
import ssl
from collections.abc import Mapping
from typing import Any

from netmon.infra.kinds import tlspin

PIN_MISMATCH = tlspin.PIN_MISMATCH  # "certificate fingerprint does not match the pinned …"


class PinMismatch(ssl.SSLError):
    """The server's certificate is not the pinned one (the connection was closed unused)."""

    def __init__(self, got: str | None) -> None:
        super().__init__(PIN_MISMATCH)
        self.got = got

    def __str__(self) -> str:
        return PIN_MISMATCH


def base_context(secret: Mapping[str, Any] | None) -> ssl.SSLContext:
    """The credential's context: verify (system store + `ca_pem`), or — `verify_tls: false`,
    only ever stored with a pin — no chain / name check (the pin is then the only check)."""
    return tlspin.tls_context(secret)


def cert_sha256(sock: Any) -> str | None:
    try:
        der = sock.getpeercert(binary_form=True)
    except (OSError, ValueError, AttributeError):
        return None
    return hashlib.sha256(der).hexdigest() if der else None


class NameBoundContext:
    """An `ssl.SSLContext` stand-in for http.client / pyVmomi (see the module docstring).
    `last_sha256`: the fingerprint of the last certificate seen (the connection test offers
    it as a pin)."""

    def __init__(
        self, base: ssl.SSLContext, server_name: str, pinned_sha256: str | None = None
    ) -> None:
        self._base = base
        self.server_name = server_name.strip().strip("[]").rstrip(".")
        self.pinned_sha256 = (pinned_sha256 or "").strip().lower() or None
        self.last_sha256: str | None = None

    def __getattr__(self, name: str) -> Any:  # check_hostname, verify_mode, … of the base
        return getattr(self._base, name)

    def wrap_socket(
        self,
        sock: Any,
        server_side: bool = False,
        do_handshake_on_connect: bool = True,
        suppress_ragged_eofs: bool = True,
        server_hostname: str | None = None,
        session: Any = None,
    ) -> ssl.SSLSocket:
        ss = self._base.wrap_socket(
            sock,
            server_side=server_side,
            do_handshake_on_connect=True,  # the pin is checked before anything is written
            suppress_ragged_eofs=suppress_ragged_eofs,
            server_hostname=self.server_name,
            session=session,
        )
        got = cert_sha256(ss)
        self.last_sha256 = got
        if self.pinned_sha256 is not None and got != self.pinned_sha256:
            try:
                ss.close()
            except OSError:  # closing an unused socket: nothing else to do
                pass
            raise PinMismatch(got)
        return ss


def context_for(secret: Mapping[str, Any] | None, server_name: str) -> NameBoundContext:
    s = dict(secret or {})
    return NameBoundContext(base_context(s), server_name, s.get("pinned_sha256"))
