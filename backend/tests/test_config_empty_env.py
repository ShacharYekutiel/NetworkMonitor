"""An empty environment value of a non-string setting means "unset" (netmon.config).

`NETMON_DISABLE_TIMESCALE=` used to stop the app at start-up (pydantic `bool_parsing`). Now an
empty or blank value of a bool / int / float / enum field (and their Optional) falls back to the
field's default, one log line names those fields (never a value), and string fields keep ""."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from pydantic import ValidationError

from netmon.config import load_settings

LOGGER = "netmon.config"
# every variable this file sets, cleared first so the runner's own environment cannot leak in
VARS = (
    "NETMON_DISABLE_TIMESCALE", "NETMON_TRUST_PROXY", "NETMON_PORT", "NETMON_SYSLOG_TCP_PORT",
    "NETMON_LOG_LEVEL", "NETMON_MAX_BODY_BYTES", "NETMON_TELEGRAM_API_BASE", "NETMON_SETUP_TOKEN",
    "NETMON_COOKIE_SECURE",
)  # fmt: skip


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NETMON_DATA_DIR", str(tmp_path))


def _empty_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == LOGGER and "Empty configuration value" in r.getMessage()
    ]


@pytest.mark.parametrize("value", ["", "   ", "\t"])
def test_empty_values_fall_back_to_the_defaults(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    for name in (
        "NETMON_DISABLE_TIMESCALE",  # bool
        "NETMON_TRUST_PROXY",  # bool
        "NETMON_PORT",  # int
        "NETMON_MAX_BODY_BYTES",  # int with a bound
        "NETMON_SYSLOG_TCP_PORT",  # int | None
        "NETMON_LOG_LEVEL",  # Literal (an enum)
    ):
        monkeypatch.setenv(name, value)
    s = load_settings()
    assert s.netmon_disable_timescale is False and s.netmon_trust_proxy is False
    assert s.netmon_port == 8080 and s.netmon_max_body_bytes == 2 * 1024 * 1024
    assert s.netmon_syslog_tcp_port is None and s.syslog_tcp_port == 514
    assert s.netmon_log_level == "info"


def test_an_empty_value_in_netmon_env_falls_back_too(tmp_path: Path) -> None:
    (tmp_path / "netmon.env").write_text("NETMON_DISABLE_TIMESCALE=\nNETMON_PORT=''\n")
    s = load_settings()
    assert s.netmon_disable_timescale is False and s.netmon_port == 8080


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0", False), ("1", True), ("true", True), ("false", False)],
)
def test_real_boolean_values_are_unchanged(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: bool
) -> None:
    monkeypatch.setenv("NETMON_DISABLE_TIMESCALE", value)
    assert load_settings().netmon_disable_timescale is expected


@pytest.mark.parametrize(
    ("name", "value"),
    [("NETMON_DISABLE_TIMESCALE", "maybe"), ("NETMON_PORT", "abc"), ("NETMON_LOG_LEVEL", "loud")],
)
def test_garbage_is_still_rejected_naming_the_field(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as err:
        load_settings()
    assert name in str(err.value)


def test_string_fields_keep_the_empty_string(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("NETMON_TELEGRAM_API_BASE", "")  # str
    monkeypatch.setenv("NETMON_SETUP_TOKEN", "")  # str | None
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        s = load_settings()
    assert s.netmon_telegram_api_base == "" and s.netmon_setup_token == ""
    assert _empty_lines(caplog) == []  # not a fallback: nothing to report


def test_one_log_line_with_the_names_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("NETMON_DISABLE_TIMESCALE", "")
    monkeypatch.setenv("NETMON_PORT", "  ")
    monkeypatch.setenv("NETMON_SETUP_TOKEN", "tok-6f1d0c")  # a value that must never be logged
    monkeypatch.setenv("NETMON_COOKIE_SECURE", "auto")
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        load_settings()
    lines = _empty_lines(caplog)
    assert len(lines) == 1, lines
    names = lines[0].split(": ", 1)[1].split(", ")
    assert sorted(names) == ["NETMON_DISABLE_TIMESCALE", "NETMON_PORT"]
    blob = "\n".join(r.getMessage() for r in caplog.records)
    assert "tok-6f1d0c" not in blob and "auto" not in blob


def test_no_log_line_when_nothing_was_empty(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("NETMON_DISABLE_TIMESCALE", "1")
    monkeypatch.setenv("NETMON_PORT", "8081")
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        s = load_settings()
    assert s.netmon_disable_timescale is True and s.netmon_port == 8081
    assert _empty_lines(caplog) == []
