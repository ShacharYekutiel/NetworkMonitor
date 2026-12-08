"""[infra-S5] S5-Q0 — the skip contract of the ``mssql`` marker (``tests/conftest_mssql.py``).

A test marked ``mssql`` skips (never fails) when no SQL Server is configured, so the normal backend
shards are unaffected; with the full NETMON_TEST_MSSQL_* environment it runs. Proven with inner
pytest runs (pytester) that load only ``tests.conftest_mssql``. No server is contacted here.
"""

from __future__ import annotations

import secrets

import pytest

from tests.conftest_mssql import MARKER_LINE, REQUIRED

pytest_plugins = ["pytester"]

INNER_CONFTEST = "pytest_plugins = ['tests.conftest_mssql']\n"

INNER_TESTS = """
import pytest

@pytest.mark.mssql
def test_needs_server():
    raise AssertionError("must not run without a SQL Server")

def test_plain():
    pass
"""


def _run(pytester: pytest.Pytester, *args: str) -> pytest.RunResult:
    # the inner run has no ini: keep pytest-asyncio and the cache out of it
    return pytester.runpytest_inprocess(*args, "-p", "no:cacheprovider", "-p", "no:asyncio")


def _clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in (*REQUIRED, "NETMON_TEST_MSSQL_MAJOR", "NETMON_TEST_MSSQL_EDITION"):
        monkeypatch.delenv(k, raising=False)


def _full_env(monkeypatch: pytest.MonkeyPatch, pytester: pytest.Pytester) -> str:
    """Sets the whole contract with fake values (nothing listens); returns the password."""
    pw = secrets.token_urlsafe(18)
    pw_file = pytester.path / "admin.pw"
    pw_file.write_text(pw, encoding="utf-8")
    pw_file.chmod(0o600)
    monkeypatch.setenv("NETMON_TEST_MSSQL_HOST", "localhost")
    monkeypatch.setenv("NETMON_TEST_MSSQL_PORT", "1433")
    monkeypatch.setenv("NETMON_TEST_MSSQL_ADMIN_USER", "sa")
    monkeypatch.setenv("NETMON_TEST_MSSQL_ADMIN_PASSWORD_FILE", str(pw_file))
    monkeypatch.setenv("NETMON_TEST_MSSQL_CA_FILE", str(pytester.path / "ca.crt"))
    monkeypatch.setenv("NETMON_TEST_MSSQL_MAJOR", "16")
    monkeypatch.setenv("NETMON_TEST_MSSQL_EDITION", "developer")
    return pw


def test_marker_registered(pytestconfig: pytest.Config) -> None:
    assert MARKER_LINE in pytestconfig.getini("markers")
    assert any(line.startswith("mssql:") for line in pytestconfig.getini("markers"))


def test_marked_test_skips_without_env(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_env(monkeypatch)
    pytester.makeconftest(INNER_CONFTEST)
    pytester.makepyfile(INNER_TESTS)
    r = _run(pytester, "-rs", "--strict-markers")
    r.assert_outcomes(passed=1, skipped=1)
    assert r.ret == 0
    # the nightly job's JUnit check looks for "NETMON_TEST_MSSQL" in the skip reason
    r.stdout.fnmatch_lines(["*SKIPPED*NETMON_TEST_MSSQL_HOST*unset*mssql-nightly*"])


@pytest.mark.parametrize("unset", REQUIRED)
def test_any_missing_variable_skips(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, unset: str
) -> None:
    _clear_env(monkeypatch)
    _full_env(monkeypatch, pytester)
    monkeypatch.delenv(unset)
    pytester.makeconftest(INNER_CONFTEST)
    pytester.makepyfile(INNER_TESTS)
    r = _run(pytester, "-rs")
    r.assert_outcomes(passed=1, skipped=1)
    r.stdout.fnmatch_lines([f"*SKIPPED*{unset}*unset*"])


def test_marked_test_runs_with_full_env(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_env(monkeypatch)
    _full_env(monkeypatch, pytester)
    pytester.makeconftest(INNER_CONFTEST)
    pytester.makepyfile(INNER_TESTS)
    r = _run(pytester, "-rs")
    # configured → the marked test is NOT skipped (here it fails by design: it raises)
    r.assert_outcomes(passed=1, failed=1)


def test_selection_by_marker_without_env_is_all_skipped(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pytest -m mssql` (the nightly command) on a developer box: skipped, exit 0."""
    _clear_env(monkeypatch)
    pytester.makeconftest(INNER_CONFTEST)
    pytester.makepyfile(INNER_TESTS)
    r = _run(pytester, "-m", "mssql")
    r.assert_outcomes(skipped=1, deselected=1)
    assert r.ret == 0


def test_fixture_skips_without_env_and_hides_password(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_env(monkeypatch)
    pytester.makeconftest(INNER_CONFTEST)
    pytester.makepyfile(
        """
        def test_uses_fixture(mssql_server):
            raise AssertionError("must not run")
        """
    )
    r = _run(pytester, "-rs")
    r.assert_outcomes(skipped=1)
    r.stdout.fnmatch_lines(["*NETMON_TEST_MSSQL*mssql-nightly*"])


def test_fixture_with_env_reads_password_from_file_only(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_env(monkeypatch)
    pw = _full_env(monkeypatch, pytester)
    pytester.makeconftest(INNER_CONFTEST)
    pytester.makepyfile(
        f"""
        import os

        def test_uses_fixture(mssql_server):
            assert mssql_server.host == "localhost" and mssql_server.port == 1433
            assert mssql_server.major == "16" and mssql_server.edition == "developer"
            assert mssql_server.password() == {pw!r}
            assert {pw!r} not in repr(mssql_server)
            assert not any({pw!r} in v for v in os.environ.values())
        """
    )
    r = _run(pytester)
    r.assert_outcomes(passed=1)
    assert pw not in r.stdout.str()
