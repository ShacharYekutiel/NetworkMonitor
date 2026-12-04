"""[infra-S7] S7-D1: can `http_get.vhost` be built on what we ship, with no new dependency?
(architecture § IT.12.2; plan row NL-V points 2 and 3.)

A local TLS server (asyncio + `ssl`, certificates made with `cryptography`) records the SNI each
handshake carries and echoes the `Host` header. The client is the one `http_get` uses today:
`tlspin.client` (the credential's TLS: verify + `ca_pem`, or a pin) behind the egress guard
(`netmon.util.egress.GuardedTransport`, mode PIN). The vhost travels as httpcore's
`sni_hostname` request extension plus an explicit `Host` header; the URL host stays the device's
address.

- **NL-V (2) never resolved:** a resolver that fails on every name but the device's — the
  request still reaches the device address, and no lookup of the vhost is attempted.
- **NL-V (3) verification unchanged:** with `verify_tls` the certificate is checked against
  the vhost (a certificate for another name fails, a vhost-only certificate passes); with a pin
  (`verify_tls: false`) the name is not checked but the fingerprint still is, and a wrong pin
  still fails — the vhost never relaxes either.
- **Finding:** for a device whose host is a **name**, `GuardedTransport` overwrites
  `sni_hostname` with the device's host name (egress.py, the pinned request); the vhost then
  never reaches the handshake. Recorded as a strict xfail for S7-01 (B1) to turn green."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import ipaddress
import ssl
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from netmon.infra.kinds import tlspin
from netmon.util import egress

VHOST = "portal.farm.example.test"
OTHER = "other.example.test"
DEVICE_NAME = "sp-web1.example.test"


# ---------------------------------------------------------------- certificates
def _key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


@dataclass
class Pki:
    ca_pem: str
    certs: dict[str, tuple[bytes, bytes]] = field(default_factory=dict)  # dns -> (cert, key)

    def der(self, dns: str) -> bytes:
        return x509.load_pem_x509_certificate(self.certs[dns][0]).public_bytes(
            serialization.Encoding.DER
        )


def make_pki(*names: str) -> Pki:
    now = dt.datetime.now(dt.UTC)
    ca_key = _key()
    ca = (
        x509.CertificateBuilder()
        .subject_name(_name("S7-D1 test CA"))
        .issuer_name(_name("S7-D1 test CA"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(hours=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )  # fmt: skip
        .sign(ca_key, hashes.SHA256())
    )
    pki = Pki(ca.public_bytes(serialization.Encoding.PEM).decode())
    for dns in names:
        k = _key()
        cert = (
            x509.CertificateBuilder()
            .subject_name(_name(dns))
            .issuer_name(ca.subject)
            .public_key(k.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(hours=1))
            .not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(dns)]), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
            )
            .add_extension(
                x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
            )
            .sign(ca_key, hashes.SHA256())
        )
        pki.certs[dns] = (
            cert.public_bytes(serialization.Encoding.PEM),
            k.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ),
        )
    return pki


# ---------------------------------------------------------------- the local TLS server
@dataclass
class Server:
    port: int
    sni: list[str | None] = field(default_factory=list)
    hosts: list[str] = field(default_factory=list)


def _server_ctx(pki: Pki, dns: str, tmp: Path) -> ssl.SSLContext:
    cert, key = pki.certs[dns]
    (tmp / f"{dns}.crt").write_bytes(cert)
    (tmp / f"{dns}.key").write_bytes(key)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(tmp / f"{dns}.crt", tmp / f"{dns}.key")
    return ctx


async def _serve(ctx: ssl.SSLContext) -> tuple[asyncio.Server, Server]:
    rec = Server(0)

    def on_sni(_obj: Any, name: str | None, _ctx: ssl.SSLContext) -> None:
        rec.sni.append(name)

    ctx.sni_callback = on_sni

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            writer.close()
            return
        for line in head.decode("latin-1").split("\r\n")[1:]:
            if line.lower().startswith("host:"):
                rec.hosts.append(line.split(":", 1)[1].strip())
        body = b"ok"
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n" + body)
        await writer.drain()
        writer.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
    rec.port = srv.sockets[0].getsockname()[1]
    return srv, rec


@pytest.fixture
def lookups(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """NL-V (2): every name lookup is recorded; only the device's own name resolves (to the
    local server); any other name — the vhost above all — fails as if it did not exist."""
    seen: list[str] = []

    async def resolve(host: str, port: int) -> list[str]:
        seen.append(host)
        if host == DEVICE_NAME:
            return ["127.0.0.1"]
        raise OSError(f"no such host {host}")

    loop_lookup = asyncio.BaseEventLoop.getaddrinfo

    async def getaddrinfo(self: Any, host: Any, *a: Any, **k: Any) -> Any:
        seen.append(str(host))
        if host not in ("127.0.0.1", DEVICE_NAME):
            raise OSError(f"no such host {host}")
        return await loop_lookup(self, "127.0.0.1" if host == DEVICE_NAME else host, *a, **k)

    monkeypatch.setattr(egress, "_resolve", resolve)
    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", getaddrinfo)
    egress.override_loopback(True)  # the local server; production keeps its setting
    try:
        yield seen
    finally:
        egress.override_loopback(None)


@pytest.fixture
async def pki() -> Pki:
    return make_pki(VHOST, OTHER, DEVICE_NAME)


async def _get(secret: dict[str, Any], host: str, port: int, vhost: str | None) -> httpx.Response:
    """A GET the way `http_get` would send it with a vhost: URL = the device's host, `Host`
    header and `sni_hostname` = the vhost; the client is `tlspin.client` (egress-guarded) with
    the options `http_get` uses (no redirects, no proxy from the environment)."""
    async with tlspin.client(secret, timeout=5.0, follow_redirects=False, trust_env=False) as c:
        url = f"https://{host}:{port}/"
        if vhost is None:
            return await c.get(url)
        req = c.build_request("GET", url, headers={"Host": f"{vhost}:{port}"},
                              extensions={"sni_hostname": vhost})  # fmt: skip
        return await c.send(req)


# ---------------------------------------------------------------- the checks
async def test_versions_and_guard_shape() -> None:
    """What the note in IT.12.2 records; the attributes we lean on are still there."""
    assert httpx.__version__.startswith("0.") and httpcore.__version__.startswith("1.")
    async with tlspin.client({}, trust_env=False) as c:
        assert isinstance(c._transport, egress.GuardedTransport)  # noqa: SLF001
        assert c._transport.mode == egress.PIN  # noqa: SLF001


async def test_sni_host_and_name_check_against_vhost(
    pki: Pki, lookups: list[str], tmp_path: Path
) -> None:
    """Device by address (IP literal): the vhost is the SNI, the `Host` and the name the
    certificate is checked against (verify ON, the credential's CA); the vhost is never looked
    up (NL-V 2)."""
    srv, rec = await _serve(_server_ctx(pki, VHOST, tmp_path))
    try:
        r = await _get({"ca_pem": pki.ca_pem}, "127.0.0.1", rec.port, VHOST)
        assert r.status_code == 200 and r.text == "ok"
        assert rec.sni == [VHOST] and rec.hosts == [f"{VHOST}:{rec.port}"]
        assert VHOST not in lookups and lookups == []  # nothing resolved at all
        # without a vhost: no SNI for an address, and the vhost certificate does not match it
        with pytest.raises(httpx.ConnectError) as e:
            await _get({"ca_pem": pki.ca_pem}, "127.0.0.1", rec.port, None)
        assert "IP address mismatch" in str(e.value)
        assert rec.sni[-1] is None
    finally:
        srv.close()
        await srv.wait_closed()


async def test_verify_on_wrong_name_fails(pki: Pki, lookups: list[str], tmp_path: Path) -> None:
    """NL-V (3): verify ON and a certificate for another name → the handshake fails (the vhost
    is checked, not trusted)."""
    srv, rec = await _serve(_server_ctx(pki, OTHER, tmp_path))
    try:
        with pytest.raises(httpx.ConnectError) as e:
            await _get({"ca_pem": pki.ca_pem}, "127.0.0.1", rec.port, VHOST)
        assert "Hostname mismatch" in str(e.value)
        assert rec.sni == [VHOST] and rec.hosts == []  # no HTTP byte sent
        # and an untrusted chain (no ca_pem) still fails with the right name
        with pytest.raises(httpx.ConnectError) as e:
            await _get({}, "127.0.0.1", rec.port, OTHER)
        assert "unable to get local issuer" in str(e.value)
        assert rec.hosts == []
    finally:
        srv.close()
        await srv.wait_closed()


async def test_pin_keeps_its_meaning(pki: Pki, lookups: list[str], tmp_path: Path) -> None:
    """NL-V (3): `verify_tls: false` + pin — the name is not checked (as today), the pin is;
    a wrong pin fails before any HTTP byte, whatever the vhost."""
    srv, rec = await _serve(_server_ctx(pki, OTHER, tmp_path))
    try:
        pin = hashlib.sha256(pki.der(OTHER)).hexdigest()
        r = await _get({"verify_tls": False, "pinned_sha256": pin}, "127.0.0.1", rec.port, VHOST)
        assert r.status_code == 200 and rec.sni == [VHOST]
        wrong = hashlib.sha256(pki.der(VHOST)).hexdigest()
        with pytest.raises(httpx.ConnectError) as e:
            await _get({"verify_tls": False, "pinned_sha256": wrong}, "127.0.0.1", rec.port,
                       VHOST)  # fmt: skip
        assert tlspin.PIN_MISMATCH in str(e.value)
        assert len(rec.hosts) == 1  # only the first request reached HTTP
        # verify ON + a pin: both must pass (the vhost certificate's name check fails here)
        with pytest.raises(httpx.ConnectError) as e:
            await _get({"ca_pem": pki.ca_pem, "pinned_sha256": pin}, "127.0.0.1", rec.port,
                       VHOST)  # fmt: skip
        assert "Hostname mismatch" in str(e.value)
        assert len(rec.hosts) == 1
    finally:
        srv.close()
        await srv.wait_closed()
    assert lookups == []


async def test_device_by_name_pins_the_device_address(
    pki: Pki, lookups: list[str], tmp_path: Path
) -> None:
    """Device by **name**: the guard resolves the device's name (only it), checks the address
    and connects there; the vhost is never looked up (NL-V 2). Today the guard's pinned request
    sets `sni_hostname` to the device's name, so the SNI / name check are the device's."""
    srv, rec = await _serve(_server_ctx(pki, DEVICE_NAME, tmp_path))
    try:
        r = await _get({"ca_pem": pki.ca_pem}, DEVICE_NAME, rec.port, VHOST)
        assert r.status_code == 200
        assert lookups == [DEVICE_NAME]  # the vhost was never resolved
        assert rec.hosts == [f"{VHOST}:{rec.port}"]  # the Host header is the vhost
        assert rec.sni == [DEVICE_NAME]  # current egress.py: the vhost SNI is overwritten
    finally:
        srv.close()
        await srv.wait_closed()


@pytest.mark.xfail(
    strict=True,
    raises=httpx.ConnectError,  # the handshake checks the device's name against the vhost cert
    reason="S7-01: egress.GuardedTransport replaces a request's sni_hostname with the URL host "
    "on the pinned request; it must keep a given one (the vhost) for a device known by name",
)
async def test_device_by_name_vhost_sni(pki: Pki, lookups: list[str], tmp_path: Path) -> None:
    srv, rec = await _serve(_server_ctx(pki, VHOST, tmp_path))
    try:
        r = await _get({"ca_pem": pki.ca_pem}, DEVICE_NAME, rec.port, VHOST)
        assert r.status_code == 200 and rec.sni == [VHOST]
        assert lookups == [DEVICE_NAME]
    finally:
        srv.close()
        await srv.wait_closed()


def test_ip_literal_is_not_a_hostname() -> None:
    """Sanity of the fixture names (they are names, not addresses)."""
    for n in (VHOST, OTHER, DEVICE_NAME):
        with pytest.raises(ValueError):
            ipaddress.ip_address(n)
