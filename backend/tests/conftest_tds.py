"""[infra-S5] S5-Q0 — pytest fixtures for the TDS stub (tests/sim/tds; README.md there).

Loaded from ``tests/conftest.py`` (``pytest_plugins``). The stub runs in this process on threads
(standard library ``ssl`` + ``cryptography`` for the per-instance CA), so a test sets faults and
reads the request log directly. Not marked ``mssql``: these tests run in every shard.

Fixtures:
  ``tds_sim_factory``  ``start(version="2022", *, addresses=("127.0.0.1",), statements=None,
                       profile="readonly", port=0)`` → :class:`TdsStub`; every stub started is
                       stopped at teardown. ``statements``: ``{query_id: (text, [columns])}`` (the
                       shipped catalog texts come with ``mssql_instance.yaml``, S5-05).
  ``tds_sim``          one 2022 stub on 127.0.0.1, empty catalog
  ``loopback_addresses``  ``take(n)`` → n distinct 127.0.0.x addresses this host can bind (skips
                       where only 127.0.0.1 exists, e.g. macOS)
  ``tds_kdc``          (session) an MIT KDC (tests/sim/kdc, realm EXAMPLE.TEST) with the user
                       ``svc-read`` (per-run password ``.password``); ``.service_keytab(spn)`` adds
                       a service principal and returns its keytab. Skips without krb5kdc /
                       python-gssapi. A Kerberos client in the test process needs
                       ``KRB5_CONFIG=tds_kdc.krb5_conf`` (``tds_kdc.client_env(monkeypatch)``).
  ``mssql_catalog(stub)``  registers the shipped statements (every variant of every
                       ``mssql_instance`` query, the privilege reads, the connection test's own
                       ``about`` / ``host``) so the stub answers exactly the product's catalog
  ``tds_sim_factory(..., kdc=tds_kdc)`` also puts ``MSSQLSvc/<server_name>:<port>`` in the KDC
                       and gives the stub its keytab (the port is known only after start).

The login password is generated per stub (``secrets.token_urlsafe``) and handed to the test as
``stub.password``; it is never logged and never stored in the repository.
"""

from __future__ import annotations

import importlib.util
import os
import secrets
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
TDS_DIR = REPO / "tests" / "sim" / "tds"
if str(TDS_DIR) not in sys.path:
    sys.path.insert(0, str(TDS_DIR))

from tds_stub import TdsStub  # noqa: E402

KDC_SH = REPO / "tests" / "sim" / "kdc" / "setup_kdc.sh"
KDC_REALM = "EXAMPLE.TEST"
KDC_USER = "svc-read"


@dataclass
class TdsKdc:
    dir: Path
    _password: str = field(repr=False)
    user: str = KDC_USER
    realm: str = KDC_REALM

    @property
    def password(self) -> str:
        """svc-read's password, generated per run (piped to setup_kdc.sh, never stored)."""
        return self._password

    @property
    def krb5_conf(self) -> Path:
        return self.dir / "krb5.conf"

    @property
    def principal(self) -> str:
        return f"{self.user}@{self.realm}"

    def _env(self) -> dict[str, str]:
        return dict(
            os.environ, KRB5_CONFIG=str(self.krb5_conf), KRB5_KDC_PROFILE=str(self.dir / "kdc.conf")
        )

    def service_keytab(self, spn: str) -> Path:
        """Adds ``spn`` (random key) to the KDC and exports it to its own keytab (aes256)."""
        keytab = self.dir / ("svc-" + secrets.token_hex(6) + ".keytab")
        for q in (
            f"addprinc -randkey {spn}",
            f"ktadd -k {keytab} -e aes256-cts-hmac-sha1-96:normal {spn}",
        ):
            r = subprocess.run(
                ["/usr/sbin/kadmin.local", "-r", self.realm, "-q", q],
                capture_output=True,
                text=True,
                env=self._env(),
                check=False,
            )
            if r.returncode != 0 or "error" in r.stderr.lower():
                raise RuntimeError(f"kadmin.local {q.split()[0]} failed: {r.stderr[-300:]}")
        return keytab

    def client_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A Kerberos initiator in this process: the KDC's krb5.conf, an in-memory ccache."""
        monkeypatch.setenv("KRB5_CONFIG", str(self.krb5_conf))
        monkeypatch.setenv("KRB5CCNAME", "MEMORY:tds-" + secrets.token_hex(4))


@pytest.fixture(scope="session")
def tds_kdc(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TdsKdc]:
    if (
        sys.platform == "win32"
        or importlib.util.find_spec("gssapi") is None
        or not KDC_SH.is_file()
    ):
        pytest.skip("needs Linux, python-gssapi and tests/sim/kdc")
    d = tmp_path_factory.mktemp("tds-kdc")
    r = subprocess.run(["bash", str(KDC_SH), "start", str(d)], capture_output=True, text=True)
    if r.returncode == 3:
        pytest.skip("krb5kdc / kdb5_util not installed (tests/sim/kdc/setup_kdc.sh)")
    assert r.returncode == 0, r.stderr[-2000:]
    pw = secrets.token_urlsafe(18)
    try:
        r = subprocess.run(
            ["bash", str(KDC_SH), "winrm", str(d), KDC_USER],
            input=pw + "\n",
            capture_output=True,
            text=True,
            check=False,
        )
        assert r.returncode == 0, r.stderr[-2000:]
        yield TdsKdc(d, pw)
    finally:
        subprocess.run(["bash", str(KDC_SH), "stop", str(d)], capture_output=True, check=False)


def mssql_catalog(stub: TdsStub, template: str = "mssql_instance") -> dict[str, str]:
    """Registers the product's shipped statements on ``stub``; returns {statement id: table}.
    Variants are ``<query id>``, ``<query id>#1``, …, all answered from the query's table."""
    import yaml

    from netmon.infra.sql import conntest, privileges
    from tests.schema2_cases import load

    lib = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library" / "microsoft"
    tpl = load(yaml.safe_load((lib / f"{template}.yaml").read_text(encoding="utf-8")), "shipped")
    out: dict[str, str] = {}

    def add(sid: str, text: str, cols: list[str], table: str) -> None:
        stub.add_statement(sid, text, cols, table=table)
        out[sid] = table

    for q in tpl["queries"]:
        for i, part in enumerate(q.get("variants") or [q]):
            f = part["fields"]
            add(
                q["id"] if i == 0 else f"{q['id']}#{i}",
                f["statement"],
                list(f["columns"].values()),
                q["id"],
            )
    cols = {
        "server_roles": ["role", "is_member"],
        "server_permissions": ["permission_name"],
        "privilege_databases": ["name"],
        "db_roles": ["database_name", *privileges.DB_ROLES],
        "db_permissions": ["database_name", "permission_name"],
    }
    for qid, text in privileges.STATEMENTS.items():
        add(qid, text, cols[qid], qid)
    about_cols = list(tpl["queries"][0]["fields"]["columns"].values())
    if " ".join(conntest.ABOUT.split()) != " ".join(stub.statements["about"][0].split()):
        add("about#conntest", conntest.ABOUT, about_cols, "about")
    add("host#conntest", conntest.HOST, ["host_platform"], "host")
    return out


@pytest.fixture
def tds_sim_factory(tmp_path: Path) -> Iterator[Callable[..., TdsStub]]:
    started: list[TdsStub] = []

    def start(version: str = "2022", *, kdc: TdsKdc | None = None, **kw: Any) -> TdsStub:
        kw.setdefault("state_dir", tmp_path / f"tds-{len(started)}")
        stub = TdsStub(version, **kw).start()
        started.append(stub)
        if kdc is not None:
            stub.set_keytab(kdc.service_keytab(stub.kerberos_spn))
        return stub

    yield start
    for stub in started:
        stub.stop()


@pytest.fixture
def tds_sim(tds_sim_factory: Callable[..., TdsStub]) -> TdsStub:
    return tds_sim_factory()


@pytest.fixture
def loopback_addresses() -> Callable[[int], list[str]]:
    def take(n: int) -> list[str]:
        out: list[str] = []
        for last in range(2, 250):
            addr = "127.0.0." + str(last)  # loopback only (never "" / all interfaces)
            s = socket.socket()
            try:
                s.bind((addr, 0))
            except OSError:
                pytest.skip("this host has no 127.0.0.x loopback addresses beyond 127.0.0.1")
            finally:
                s.close()
            out.append(addr)
            if len(out) == n:
                return out
        pytest.skip("not enough loopback addresses")

    return take
