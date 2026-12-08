"""[infra-S5] TLS inside TDS: our context, and our check of the peer **after the handshake and
before LOGIN7** (architecture § IT.10.3; the S1 / S2 guarantee re-implemented for TDS: the
password never reaches a server that is not verified or pinned).

pytds runs the handshake inside PRELOGIN packets with the pyOpenSSL context we give it
(`client.py`). That context does not decide anything (`VERIFY_NONE`, TLS 1.2 as pytds's own):
the decision is `check_peer`, ours, on the chain the server presented:
- `verify_tls: true` (default): the chain must verify against the installation's trust set
  (`tlsutil.trust_bundle_pem`: OS store, certifi, the extra CA files) plus the credential's
  `ca_pem`, and the certificate must name the configured host (DNS SAN, `*.` in the left-most
  label only; IP SAN for an address);
- `pinned_sha256`: the leaf certificate's SHA-256 must equal the pin (with `verify_tls: false`
  only the pin is checked; with both, both must pass).

Encryption cannot be turned off (protection); TDS 8 "strict" encryption is not supported by
python-tds 1.17.1 and is refused as such (`strict_not_supported`), never emulated.

Collector code: no database. pyOpenSSL / cryptography are imported inside the functions."""

from __future__ import annotations

import functools
import hashlib
import ipaddress
import warnings
from dataclasses import dataclass
from typing import Any

PIN_MISMATCH = "certificate fingerprint does not match the pinned certificate"
ENCRYPT_MODES = ("mandatory", "strict")


class TlsRefused(Exception):
    def __init__(self, reason: str, message: str, cert_sha256: str | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.cert_sha256 = cert_sha256  # the server's certificate (shown, so it can be pinned)


@dataclass(frozen=True)
class TlsPolicy:
    server_name: str
    verify: bool = True
    ca_pem: str | None = None
    pinned_sha256: str | None = None
    encrypt: str = "mandatory"

    @classmethod
    def from_secret(cls, host: str, secret: Any) -> TlsPolicy:
        s = dict(secret or {})
        verify = s.get("verify_tls", True) is not False
        pin = normalise_pin(s.get("pinned_sha256"))
        if not verify and not pin:
            verify = True  # never stored (422); never unverified without a pin
        return cls(
            server_name=host.strip().strip("[]").rstrip("."),
            verify=verify,
            ca_pem=s.get("ca_pem") or None,
            pinned_sha256=pin,
            encrypt=str(s.get("encrypt") or "mandatory"),
        )


def normalise_pin(v: Any) -> str | None:
    if not isinstance(v, str) or not v.strip():
        return None
    return v.replace(":", "").replace(" ", "").strip().lower()


def check_policy(policy: TlsPolicy) -> None:
    """Before any connection: the encryption mode this client can do."""
    if policy.encrypt == "strict":
        raise TlsRefused(
            "strict_not_supported",
            "strict (TDS 8) encryption is not supported by this collector yet; "
            "use mandatory encryption",
        )
    if policy.encrypt not in ENCRYPT_MODES:
        raise TlsRefused("encryption_required", "encryption cannot be turned off")


def context(policy: TlsPolicy) -> Any:
    """The pyOpenSSL context pytds runs the handshake with (the check is `check_peer`)."""
    from OpenSSL import SSL

    check_policy(policy)
    ctx = SSL.Context(SSL.TLS_CLIENT_METHOD)
    ctx.set_min_proto_version(SSL.TLS1_2_VERSION)
    # TDS 7.x wraps the handshake in PRELOGIN packets; TLS 1.3 belongs to TDS 8 (not
    # supported here), so the handshake stays on TLS 1.2 as in pytds's own context
    ctx.set_max_proto_version(SSL.TLS1_2_VERSION)
    ctx.set_verify(SSL.VERIFY_NONE, lambda *_a: True)
    return ctx


@functools.cache
def _system_certs() -> tuple[Any, ...]:
    from cryptography import x509

    from netmon.tlsutil import trust_bundle_pem

    pem = trust_bundle_pem().encode("ascii", "ignore")
    try:
        with warnings.catch_warnings():  # an OS store may hold old roots (negative serials)
            warnings.simplefilter("ignore")
            return tuple(x509.load_pem_x509_certificates(pem))
    except ValueError:
        return ()


def _pem_certs(pem: str | None) -> list[Any]:
    if not pem:
        return []
    from cryptography import x509

    try:
        return list(x509.load_pem_x509_certificates(pem.encode("ascii", "ignore")))
    except ValueError:
        raise TlsRefused("tls", "the credential's CA certificate cannot be read") from None


def _store(policy: TlsPolicy) -> Any:
    from OpenSSL import crypto

    store = crypto.X509Store()
    for c in (*_system_certs(), *_pem_certs(policy.ca_pem)):
        try:
            store.add_cert(crypto.X509.from_cryptography(c))
        except crypto.Error:  # a duplicate
            continue
    return store


def _name_matches(cert: Any, host: str) -> bool:
    from cryptography import x509

    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return False  # no CN fallback (RFC 6125)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        return ip in san.get_values_for_type(x509.IPAddress)
    h = host.lower().rstrip(".")
    for name in san.get_values_for_type(x509.DNSName):
        n = name.lower().rstrip(".")
        if n == h:
            return True
        if n.startswith("*.") and "." in h:
            head, _, rest = h.partition(".")
            if head and rest == n[2:] and "*" not in rest:
                return True
    return False


def leaf_sha256(cert: Any) -> str:
    from cryptography.hazmat.primitives.serialization import Encoding

    return hashlib.sha256(cert.public_bytes(Encoding.DER)).hexdigest()


def check_peer(tls_conn: Any, policy: TlsPolicy) -> str:
    """After the handshake, before LOGIN7: the pin and / or verification. Returns the leaf
    certificate's SHA-256 (hex); raises `TlsRefused`."""
    from OpenSSL import crypto

    chain = tls_conn.get_peer_cert_chain(as_cryptography=True) or []
    leaf = tls_conn.get_peer_certificate(as_cryptography=True)
    if leaf is None:
        raise TlsRefused("tls", "the server sent no certificate")
    digest = leaf_sha256(leaf)
    if policy.pinned_sha256 and digest != policy.pinned_sha256:
        raise TlsRefused("tls", PIN_MISMATCH, digest)
    if policy.verify:
        store = _store(policy)
        intermediates = [
            crypto.X509.from_cryptography(c) for c in chain if leaf_sha256(c) != digest
        ]
        try:
            crypto.X509StoreContext(
                store, crypto.X509.from_cryptography(leaf), intermediates
            ).verify_certificate()
        except crypto.X509StoreContextError as exc:
            detail = str(exc.args[0]) if exc.args else "verification failed"
            raise TlsRefused("tls", f"certificate verify failed: {detail}"[:200], digest) from None
        if not _name_matches(leaf, policy.server_name):
            raise TlsRefused(
                "tls", f"the certificate does not name {policy.server_name[:100]}", digest
            )
    return digest
