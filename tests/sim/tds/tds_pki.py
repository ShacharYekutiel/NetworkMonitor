"""[infra-S5] S5-Q0 — throwaway PKI of the TDS stub (one CA per stub instance, made on start).

Uses ``cryptography`` (a main dependency of the backend). Private keys exist only in the stub's
state directory (0600) and die with it; nothing is stored in the repository.

Variants (``TdsStub.set_fault("tls_cert", variant)``):
  ``good``        issued by the run's CA, CN = the stub's server name (``sql.example.test``
                  unless set), SANs that name, ``localhost`` and the listen IPs
  ``wrong_ca``    same names, issued by an unrelated CA
  ``wrong_name``  issued by the run's CA, only ``other.example.test``
  ``expired``     issued by the run's CA, valid until yesterday
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

SERVER_NAME = "sql.example.test"
VARIANTS = ("good", "wrong_ca", "wrong_name", "expired")


@dataclass(frozen=True)
class LeafFiles:
    cert_file: str
    key_file: str
    cert_sha256: str  # lowercase hex of the DER leaf (the format of the other simulators' pins)


def _key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def _write_key(path: Path, key: ec.EllipticCurvePrivateKey) -> None:
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)


def _ca(cn: str) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = _key()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(hours=1))
        .not_valid_after(now + dt.timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    return cert, key


class StubPki:
    """The run's CA (public part in ``ca_file``) and lazily generated leaf variants."""

    def __init__(self, state_dir: Path, ip_addresses: list[str], name: str = SERVER_NAME) -> None:
        self.name = name
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._ips = ip_addresses
        self._ca_cert, self._ca_key = _ca("netmon-tds-stub-test-ca")
        self.ca_file = str(self.dir / "ca.crt")
        Path(self.ca_file).write_bytes(self._ca_cert.public_bytes(serialization.Encoding.PEM))
        self._leaves: dict[str, LeafFiles] = {}

    def leaf(self, variant: str = "good") -> LeafFiles:
        if variant not in VARIANTS:
            raise ValueError(f"unknown certificate variant {variant!r}; known: {VARIANTS}")
        if variant not in self._leaves:
            self._leaves[variant] = self._make(variant)
        return self._leaves[variant]

    def _make(self, variant: str) -> LeafFiles:
        if variant == "wrong_ca":
            issuer_cert, issuer_key = _ca("netmon-tds-stub-unrelated-ca")
        else:
            issuer_cert, issuer_key = self._ca_cert, self._ca_key
        if variant == "wrong_name":
            sans: list[x509.GeneralName] = [x509.DNSName("other.example.test")]
            cn = "other.example.test"
        else:
            names = dict.fromkeys([self.name, "localhost"])  # CN first, no duplicates
            sans = [x509.DNSName(n) for n in names]
            sans += [x509.IPAddress(ipaddress.ip_address(ip)) for ip in self._ips]
            cn = self.name
        now = dt.datetime.now(dt.UTC)
        if variant == "expired":
            not_before, not_after = now - dt.timedelta(days=10), now - dt.timedelta(days=1)
        else:
            not_before, not_after = now - dt.timedelta(hours=1), now + dt.timedelta(days=1)
        key = _key()
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
            .issuer_name(issuer_cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(not_before)
            .not_valid_after(not_after)
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
                critical=False,
            )
            .sign(issuer_key, hashes.SHA256())
        )
        cert_file = self.dir / f"server-{variant}.crt"
        key_file = self.dir / f"server-{variant}.key"
        cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        _write_key(key_file, key)
        der = cert.public_bytes(serialization.Encoding.DER)
        return LeafFiles(str(cert_file), str(key_file), hashlib.sha256(der).hexdigest())
