"""[infra-S3] S3-02 the ONLY module that imports `pyspnego`, lazily (architecture § IT.8.1 /
IT.8.12). Collector code.

- `ntlm`: pyspnego `protocol="ntlm"` (pure Python). It never reaches pyspnego's Kerberos provider,
  so neither `gssapi` nor `krb5` is needed (test: NTLM works with both hidden).
- Native Windows only: the SSPI provider for `kerberos` (`protocol="kerberos"`) and
  `service_identity` (the service's own account, no stored password).
- Message encryption through pyspnego's `wrap_winrm` / `unwrap_winrm` (MS-WSMV)."""

from __future__ import annotations

import sys
from typing import Any


def available() -> bool:
    try:
        import spnego  # noqa: F401
    except ImportError:
        return False
    return True


def sspi_available() -> bool:
    return sys.platform == "win32" and available()


class SpnegoAuth:
    """A pyspnego initiator context with the interface `auth.py` drives."""

    def __init__(self, ctx_factory: Any, secrets: tuple[str, ...] = ()) -> None:
        self._factory = ctx_factory
        self._ctx: Any = None
        self._secrets = tuple(x for x in secrets if x)  # [infra-owner §8] cut from error texts

    def secrets(self) -> tuple[str, ...]:
        return self._secrets

    def step(self, in_token: bytes | None) -> bytes:
        if self._ctx is None:
            self._ctx = self._factory()
        return bytes(self._ctx.step(in_token) or b"")

    @property
    def complete(self) -> bool:
        return bool(self._ctx is not None and self._ctx.complete)

    def reset(self) -> None:
        self._ctx = None

    def wrap_winrm(self, data: bytes) -> tuple[bytes, bytes]:
        res = self._ctx.wrap_winrm(data)
        return bytes(res.header), bytes(res.data)

    def unwrap_winrm(self, header: bytes, data: bytes) -> bytes:
        return bytes(self._ctx.unwrap_winrm(header, data))


def ntlm(username: str, password: str, host: str, service: str = "HTTP") -> SpnegoAuth:
    """[infra-S5] `service`: the target service class (`MSSQLSvc` for SQL Server)."""
    import spnego

    def make() -> Any:
        return spnego.client(username, password, hostname=host, service=service, protocol="ntlm")

    return SpnegoAuth(make, (password,))


def sspi(
    host: str, username: str | None = None, password: str | None = None, service: str = "HTTP"
) -> SpnegoAuth:
    """Native Windows: Kerberos through SSPI; without a username, the service's own identity.
    [infra-S5] `service`: the target service class (`MSSQLSvc` for SQL Server; with a port the
    host is `<host>:<port>`)."""
    import spnego

    def make() -> Any:
        return spnego.client(
            username, password, hostname=host, service=service,
            protocol="kerberos" if username else "negotiate",
        )  # fmt: skip

    return SpnegoAuth(make, (password or "",))
