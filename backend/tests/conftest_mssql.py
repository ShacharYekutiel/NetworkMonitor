"""[infra-S5] S5-Q0 / S5-D1 — the ``mssql`` pytest marker: tests against a real SQL Server.

Loaded from ``tests/conftest.py`` (``pytest_plugins``), the pattern of ``conftest_vcsim.py``: a test
marked ``mssql`` SKIPS, never fails, when no real SQL Server is configured, so the normal backend
shards are unaffected. The nightly workflow ``.github/workflows/mssql-nightly.yml`` sets the
environment below and fails on any such skip (it matches ``NETMON_TEST_MSSQL`` in the reason) and on
an empty selection.

Environment contract (set by the nightly job only; nothing secret is in the environment itself):
  ``NETMON_TEST_MSSQL_HOST``                 server host name (the TLS name, e.g. ``localhost``)
  ``NETMON_TEST_MSSQL_PORT``                 TCP port
  ``NETMON_TEST_MSSQL_ADMIN_USER``           admin login
  ``NETMON_TEST_MSSQL_ADMIN_PASSWORD_FILE``  0600 file holding the per-run random password
  ``NETMON_TEST_MSSQL_CA_FILE``              the per-run test CA that issued the server certificate
  ``NETMON_TEST_MSSQL_MAJOR``                expected major version ("14".."17"), optional
  ``NETMON_TEST_MSSQL_EDITION``              expected edition ("developer"), optional

Fixture ``mssql_server`` (session) → :class:`MssqlServer`. The password is read from its file on
each ``password()`` call and is never part of the object's repr.

Tests with the TDS stub (``tests/sim/tds``, no real server) are NOT marked ``mssql``: they run in
every shard (``conftest_tds.py``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import pytest

REQUIRED = (
    "NETMON_TEST_MSSQL_HOST",
    "NETMON_TEST_MSSQL_PORT",
    "NETMON_TEST_MSSQL_ADMIN_USER",
    "NETMON_TEST_MSSQL_ADMIN_PASSWORD_FILE",
    "NETMON_TEST_MSSQL_CA_FILE",
)
MARKER_LINE = "mssql: needs a real SQL Server (NETMON_TEST_MSSQL_*); skipped without it"


def missing_env() -> list[str]:
    return [k for k in REQUIRED if not os.environ.get(k)]


def missing_reason(missing: list[str]) -> str:
    # the nightly job's skip check matches "NETMON_TEST_MSSQL" in this text: keep it
    return (
        "no SQL Server configured (" + ", ".join(missing) + " unset): "
        "runs in the mssql-nightly workflow"
    )


@dataclass(frozen=True)
class MssqlServer:
    """Connection facts of the nightly SQL Server (no password field: see :meth:`password`)."""

    host: str
    port: int
    admin_user: str
    ca_file: str
    major: str
    edition: str
    password_file: str

    def password(self) -> str:
        """The per-run admin password, read from its file now (never stored on the object)."""
        return Path(self.password_file).read_text(encoding="utf-8").rstrip("\r\n")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", MARKER_LINE)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    missing = missing_env()
    if not missing:
        return
    skip = pytest.mark.skip(reason=missing_reason(missing))
    for item in items:
        if item.get_closest_marker("mssql"):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def mssql_server() -> MssqlServer:
    missing = missing_env()
    if missing:
        pytest.skip(missing_reason(missing))
    env = os.environ
    return MssqlServer(
        host=env["NETMON_TEST_MSSQL_HOST"],
        port=int(env["NETMON_TEST_MSSQL_PORT"]),
        admin_user=env["NETMON_TEST_MSSQL_ADMIN_USER"],
        ca_file=env["NETMON_TEST_MSSQL_CA_FILE"],
        major=env.get("NETMON_TEST_MSSQL_MAJOR", ""),
        edition=env.get("NETMON_TEST_MSSQL_EDITION", ""),
        password_file=env["NETMON_TEST_MSSQL_ADMIN_PASSWORD_FILE"],
    )
