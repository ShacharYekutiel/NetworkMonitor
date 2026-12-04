"""[infra-F0] F0-08 TLS of `http_get` from the device's `http_api` credential (data-model
§ `node_credentials`, "TLS for `http_get`"). Collector code: no database.

- `verify_tls: true` (default): the system trust store (`netmon.tlsutil`) plus `ca_pem`.
- `verify_tls: false` is only ever stored with `pinned_sha256`: the chain and name are not
  checked, but the server's certificate must have that SHA-256 fingerprint — checked right
  after the TLS handshake, **before any HTTP byte (and so any credential) is sent**.
- A pin set together with `verify_tls: true` is checked as well (both must pass).

httpx has no public hook after the handshake; the pin check wraps httpcore's network backend
of the client's own transport (`_pool._network_backend`, stable since httpcore 1.0;
tests/test_infra_credentials.py fails loudly if it moves), the way `netmon.util.egress`
wraps the transport."""

from __future__ import annotations

import hashlib
import ssl
from collections.abc import Iterable, Mapping
from typing import Any

import httpcore
import httpx

from netmon.tlsutil import client_ssl_context
from netmon.util.egress import guard_client

PIN_MISMATCH = "certificate fingerprint does not match the pinned certificate"


def tls_context(secret: Mapping[str, Any] | None) -> ssl.SSLContext:
    s = dict(secret or {})
    if s.get("verify_tls", True) is False and s.get("pinned_sha256"):
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if not s.get("ca_pem"):
        return client_ssl_context()
    # with an own CA: a plain OpenSSL context (system store + certifi + the CA). Not the shared
    # truststore context: loading a CA into it leaks into every later context of the process
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2  # explicit floor (CodeQL; Python's default too)
    try:
        import certifi

        ctx.load_verify_locations(cafile=certifi.where())
    except (ImportError, OSError, ssl.SSLError):  # pragma: no cover - certifi comes with httpx
        pass
    ctx.load_verify_locations(cadata=str(s["ca_pem"]))
    return ctx


class _PinStream(httpcore.AsyncNetworkStream):
    def __init__(self, inner: httpcore.AsyncNetworkStream, pin: str) -> None:
        self.inner = inner
        self.pin = pin

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self.inner.read(max_bytes, timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self.inner.write(buffer, timeout)

    async def aclose(self) -> None:
        await self.inner.aclose()

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        stream = await self.inner.start_tls(ssl_context, server_hostname, timeout)
        obj = stream.get_extra_info("ssl_object")
        der = obj.getpeercert(binary_form=True) if obj is not None else None
        if not der or hashlib.sha256(der).hexdigest() != self.pin:
            await stream.aclose()
            raise httpcore.ConnectError(PIN_MISMATCH)
        return stream

    def get_extra_info(self, info: str) -> Any:
        return self.inner.get_extra_info(info)


class PinningBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, inner: httpcore.AsyncNetworkBackend, pin: str) -> None:
        self.inner = inner
        self.pin = pin

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        stream = await self.inner.connect_tcp(host, port, timeout, local_address, socket_options)
        return _PinStream(stream, self.pin)

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Iterable[Any] | None = None
    ) -> httpcore.AsyncNetworkStream:
        raise httpcore.ConnectError("unix sockets are not used here")

    async def sleep(self, seconds: float) -> None:
        await self.inner.sleep(seconds)


def load_client_cert(ctx: ssl.SSLContext, cert_pem: str, key_pem: str) -> None:
    """[infra-S3] A TLS client certificate from PEM text: OpenSSL loads files only, so both are
    written to a private temporary directory (0600) and removed right after loading; the key
    stays in the context's memory."""
    import os
    import tempfile

    with tempfile.TemporaryDirectory(prefix="netmon-cert-") as d:
        paths = []
        for name, text in (("c.pem", cert_pem), ("k.pem", key_pem)):
            path = os.path.join(d, name)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as f:
                f.write(text)
            paths.append(path)
        ctx.load_cert_chain(paths[0], paths[1])


def client(
    secret: Mapping[str, Any] | None,
    *,
    client_cert: tuple[str, str] | None = None,
    **kwargs: Any,
) -> httpx.AsyncClient:
    """An egress-guarded httpx client with the TLS of `secret` (verify / CA / pin) and, for
    [infra-S3] WinRM certificate authentication, a client certificate (PEM, key)."""
    s = dict(secret or {})
    tls = tls_context(s)
    if client_cert is not None:
        load_client_cert(tls, client_cert[0], client_cert[1])
    c = httpx.AsyncClient(verify=tls, **kwargs)
    pin = s.get("pinned_sha256")
    if pin:
        pool = c._transport._pool  # type: ignore[attr-defined]  # noqa: SLF001
        pool._network_backend = PinningBackend(pool._network_backend, str(pin))  # noqa: SLF001
    return guard_client(c)
