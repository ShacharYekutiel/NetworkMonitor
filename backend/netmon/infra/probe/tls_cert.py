"""[infra-S6] S6-02 TLS handshake and certificate fields of the probes (architecture § IT.11.3).

The point of the probe is to **see** the certificate, so the handshake does not stop at a chain
or name failure: it is done without verification (no credential is ever sent by a probe) and
the certificate is then checked by our code — the chain against the installation's trust set
(`tlsutil.trust_bundle_pem`, the same set as every verifying client) and the name against the
device's host (`chain_ok` / `name_ok`).

Rows carry **only** `subject_cn`, `issuer_cn`, `not_after`, `days_left`, `san` (≤ 32, joined),
`sha256`, `chain_ok`, `name_ok` — nothing else of the certificate. Collector code: no
database."""

from __future__ import annotations

import asyncio
import datetime as dt
import functools
import hashlib
import ipaddress
import ssl
from typing import Any

from netmon.infra.probe.tcp import Conn, ProbeError

SAN_MAX = 32
FIELDS = ("subject_cn", "issuer_cn", "not_after", "days_left", "san", "sha256", "chain_ok",
          "name_ok")  # fmt: skip


def _context() -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # checked by our code after the handshake (see above)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


async def handshake(conn: Conn, host: str, timeout: float) -> list[bytes]:
    """TLS over an open connection; the peer's chain (leaf first, DER). Raises `ProbeError`."""
    sni = None if _is_ip(host) else host.rstrip(".")
    try:
        await asyncio.wait_for(
            conn.writer.start_tls(_context(), server_hostname=sni, ssl_handshake_timeout=timeout),
            timeout,
        )
    except TimeoutError:
        raise ProbeError("tls", "timeout", "the TLS handshake timed out") from None
    except (ssl.SSLError, OSError, ConnectionError) as exc:
        raise ProbeError("tls", "tls", f"the TLS handshake failed ({type(exc).__name__})") from None
    obj = conn.writer.get_extra_info("ssl_object")
    if obj is None:
        raise ProbeError("tls", "tls", "TLS was not established")
    chain = list(obj.get_unverified_chain() or [])
    leaf = obj.getpeercert(binary_form=True)
    if leaf and (not chain or chain[0] != leaf):
        chain.insert(0, leaf)
    if not chain:
        raise ProbeError("tls", "tls", "the server sent no certificate")
    return [bytes(c) for c in chain]


@functools.lru_cache(maxsize=2)
def _store(bundle: str) -> Any:
    import warnings

    from cryptography.x509.verification import Store

    with warnings.catch_warnings():  # some OS trust stores carry legacy (non-RFC 5280) roots
        warnings.simplefilter("ignore")
        certs = _load_blocks(bundle)
    return Store(certs) if certs else None


def _load_blocks(bundle: str) -> list[Any]:
    from cryptography import x509

    certs = []
    for block in bundle.split("-----END CERTIFICATE-----"):
        if "-----BEGIN CERTIFICATE-----" not in block:
            continue
        try:
            certs.append(
                x509.load_pem_x509_certificate((block + "-----END CERTIFICATE-----").encode())
            )
        except ValueError:
            continue
    return certs


def trust_store() -> Any:
    from netmon.tlsutil import trust_bundle_pem

    return _store(trust_bundle_pem() or "")


def _cn(name: Any) -> str | None:
    from cryptography.x509.oid import NameOID

    attrs = name.get_attributes_for_oid(NameOID.COMMON_NAME)
    return str(attrs[0].value) if attrs else None


def _sans(cert: Any) -> tuple[list[str], list[str]]:
    from cryptography import x509

    try:
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return [], []
    return (
        [str(d) for d in ext.get_values_for_type(x509.DNSName)],
        [str(i) for i in ext.get_values_for_type(x509.IPAddress)],
    )


def _dns_match(pattern: str, host: str) -> bool:
    p, h = pattern.lower().rstrip("."), host.lower().rstrip(".")
    if p == h:
        return True
    if p.startswith("*.") and "." in h:
        return h.split(".", 1)[1] == p[2:] and "*" not in p[2:]
    return False


def name_ok(cert: Any, host: str) -> bool:
    dns, ips = _sans(cert)
    h = host.strip("[]")
    if _is_ip(h):
        ip = ipaddress.ip_address(h)
        return any(ipaddress.ip_address(i) == ip for i in ips)
    if dns or ips:
        return any(_dns_match(d, h) for d in dns)
    cn = _cn(cert.subject)  # no SAN at all: the legacy common-name match
    return cn is not None and _dns_match(cn, h)


def chain_ok(chain: list[Any], store: Any, now: dt.datetime) -> bool:
    """The chain verifies against the trust set (checked for one of the certificate's own
    names, so only the chain and the validity dates decide here; the device's name is
    `name_ok`). A certificate without a SAN is not verifiable (as for every current client)."""
    from cryptography.x509 import verification as v

    if store is None:
        return False
    leaf = chain[0]
    dns, ips = _sans(leaf)
    if dns:
        name = dns[0].rstrip(".")
        subject: Any = v.DNSName("x." + name[2:] if name.startswith("*.") else name)
    elif ips:
        subject = v.IPAddress(ipaddress.ip_address(ips[0]))
    else:
        return False
    try:
        verifier = v.PolicyBuilder().store(store).time(now).build_server_verifier(subject)
        verifier.verify(leaf, chain[1:])
    except (v.VerificationError, ValueError):
        return False
    return True


def fields(chain_der: list[bytes], host: str, now: dt.datetime | None = None) -> dict[str, Any]:
    """The row fields of a certificate chain (leaf first). Blocking (verification)."""
    from cryptography import x509

    now = now or dt.datetime.now(dt.UTC)
    try:
        chain = [x509.load_der_x509_certificate(d) for d in chain_der]
    except ValueError:
        raise ProbeError("tls", "tls", "the server's certificate cannot be read") from None
    leaf = chain[0]
    not_after = leaf.not_valid_after_utc
    dns, ips = _sans(leaf)
    sans = (dns + ips)[:SAN_MAX]
    return {
        "subject_cn": _cn(leaf.subject),
        "issuer_cn": _cn(leaf.issuer),
        "not_after": not_after.isoformat().replace("+00:00", "Z"),
        "days_left": (not_after - now).days,
        "san": ", ".join(sans) if sans else None,
        "sha256": hashlib.sha256(chain_der[0]).hexdigest(),
        "chain_ok": chain_ok(chain, trust_store(), now),
        "name_ok": name_ok(leaf, host),
    }


async def fields_async(chain_der: list[bytes], host: str) -> dict[str, Any]:
    return await asyncio.to_thread(fields, chain_der, host)
