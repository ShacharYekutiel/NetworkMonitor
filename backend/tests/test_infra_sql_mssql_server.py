"""[infra-S5] S5-Q0 / S5-D1 — tests against a REAL SQL Server (marker ``mssql``).

Run by ``.github/workflows/mssql-nightly.yml`` (Developer containers 2017 / 2019 / 2022 / 2025,
forced encryption, a per-run test CA); skipped everywhere else (``tests/conftest_mssql.py``). They
anchor the TDS stub (``tests/sim/tds``) to real servers: verified TLS with pytds 1.17.1, the version
facts the ``about`` query reads, and a refusal by an unknown CA. Nothing but version facts is
printed; the password is read from its file and never formatted into a message.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from tests.conftest_mssql import MssqlServer

pytestmark = pytest.mark.mssql

ABOUT = (
    "SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(64)),"
    " CAST(SERVERPROPERTY('Edition') AS nvarchar(128)),"
    " CAST(SERVERPROPERTY('EngineEdition') AS int),"
    " (SELECT encrypt_option FROM sys.dm_exec_connections WHERE session_id = @@SPID)"
)


def _connect(srv: MssqlServer, cafile: str):
    import pytds

    return pytds.connect(
        server=srv.host,
        port=srv.port,
        user=srv.admin_user,
        password=srv.password(),
        cafile=cafile,
        validate_host=True,
        disable_connect_retry=True,
        login_timeout=20,
        autocommit=True,
    )


def _throwaway_ca(path: Path) -> str:
    """A self-signed CA that did not issue the server's certificate (public part only on disk)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "netmon-unrelated-test-ca")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(path)


def test_verified_tls_login_and_about_facts(mssql_server: MssqlServer) -> None:
    with _connect(mssql_server, mssql_server.ca_file) as conn, conn.cursor() as cur:
        cur.execute(ABOUT)
        version, edition, engine_edition, encrypted = cur.fetchone()
    print(f"SQL Server {version} / {edition} / engine edition {engine_edition}")
    if mssql_server.major:
        assert version.startswith(mssql_server.major + "."), version
    if mssql_server.edition:
        assert mssql_server.edition.lower() in edition.lower(), edition
    assert engine_edition == 3  # Developer reports as Enterprise (3)
    assert encrypted == "TRUE"


def test_catalog_views_the_stub_mirrors(mssql_server: MssqlServer) -> None:
    """The system databases the stub's `databases` fixture lists exist on every version."""
    with _connect(mssql_server, mssql_server.ca_file) as conn, conn.cursor() as cur:
        cur.execute("SELECT name, state_desc, recovery_model_desc FROM sys.databases")
        rows = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
    for name in ("master", "tempdb", "model", "msdb"):
        assert name in rows, sorted(rows)
        assert rows[name][0] == "ONLINE"


def test_unknown_ca_is_refused(mssql_server: MssqlServer, tmp_path: Path) -> None:
    """A CA that did not issue the server certificate → the handshake fails (no session)."""
    with pytest.raises(Exception) as exc:  # noqa: PT011 - pyOpenSSL / pytds raise various types
        _connect(mssql_server, _throwaway_ca(tmp_path / "other-ca.crt"))
    text = str(exc.value)
    assert "Login failed" not in text  # refused at TLS, not at login
    assert mssql_server.password() not in text
