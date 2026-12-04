"""[infra-S3] PEM text is compared and stored one way (QA2 defect, i23): a CA certificate saved with
its final newline (read from a file) and the same certificate sent without it (pasted / trimmed by
a form) are the same certificate. Before the fix the WinRM device test answered `422
secret_required` naming `ca_pem` for an unchanged certificate, so the test could never run."""

from __future__ import annotations

import datetime as dt
import socket
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from netmon.infra import credentials as cr
from tests.conftest import make_device, requires_db


def _ca_pem(cn: str) -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


# ------------------------------------------------------------------ pure
def test_normalise_pem() -> None:
    pem = _ca_pem("qa-ca")
    assert pem.endswith("-----\n")
    one = cr.normalise_pem(pem)
    assert one == pem
    for spelling in (pem.rstrip("\n"), pem + "\n\n", "  " + pem, pem.replace("\n", "\r\n")):
        assert cr.normalise_pem(spelling) == one, repr(spelling[-6:])
    assert (
        cr.normalise_pem(None) is None and cr.normalise_pem("") == "" and cr.normalise_pem(5) == 5
    )


def test_prepare_winrm_stores_one_spelling() -> None:
    pem = _ca_pem("qa-ca")
    out = cr.prepare_winrm(
        cr.WinrmIn(
            auth="basic", username="u", password="p", ca_pem=pem.rstrip("\n").replace("\n", "\r\n")
        ),
        None,
        ("body", "credentials"),
    )
    assert out["ca_pem"] == pem


# ------------------------------------------------------------------ API (the defect's path)
@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])  # closed again on exit: a connect is refused at once


@requires_db
async def test_device_test_with_the_same_ca_pem_needs_no_secret(servers: httpx.AsyncClient) -> None:
    admin = servers
    pem, port = _ca_pem("qa-ca"), _closed_port()
    d = await make_device(admin, name="qa-pem", host="127.0.0.1", infra_kind="server")
    stored = {"auth": "basic", "username": "qa-user", "password": "qa-not-a-real-secret",
              "port": port, "verify_tls": True, "ca_pem": pem}  # fmt: skip
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/winrm", json={"credentials": stored}
    )
    assert r.status_code == 200, r.text
    form = {k: v for k, v in stored.items() if k != "password"}
    # the form's copy without the final newline (and with CRLF): the same certificate
    same = {**form, "ca_pem": pem.rstrip("\n").replace("\n", "\r\n"), "transport": "https"}
    body = {"kind": "winrm", "device_id": d["id"], "credentials": same}
    r = await admin.post("/api/connection-profiles/test", json=body)
    assert not (r.status_code == 422 and r.json()["error"]["code"] == "secret_required"), r.text
    # a different certificate still changes where the secret may go: the secret is asked for
    other = {**form, "ca_pem": _ca_pem("another-ca"), "transport": "https"}
    body = {"kind": "winrm", "device_id": d["id"], "credentials": other}
    r = await admin.post("/api/connection-profiles/test", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "secret_required", r.text
    assert "ca_pem" in r.json()["error"]["message"]
