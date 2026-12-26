"""Process configuration (env -> ${NETMON_DATA_DIR}/netmon.env -> defaults)."""

from __future__ import annotations

import logging
import os
import sys
import types
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin
from urllib.parse import quote, urlsplit, urlunsplit

from pydantic import Field, PrivateAttr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger("netmon.config")

PACKAGE_DIR = Path(__file__).resolve().parent


def _is_docker() -> bool:
    return Path("/.dockerenv").exists() or os.environ.get("NETMON_IN_DOCKER") == "1"


def default_data_dir() -> Path:
    if _is_docker():
        return Path("/data")
    if sys.platform.startswith("win"):
        base = os.environ.get("ProgramData", r"C:\ProgramData")
        return Path(base) / "NetworkMonitor"
    return Path("/var/lib/netmon")


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-test"
        probe.write_text("x")
        probe.unlink()
        return True
    except OSError:
        return False


def resolve_data_dir(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    candidate = default_data_dir()
    if _writable(candidate):
        return candidate
    fallback = Path("./data").resolve()
    log.warning("Data dir %s not writable, using %s", candidate, fallback)
    return fallback


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


# names of the fields whose environment value was empty in the Settings being built
_EMPTY_FIELDS: ContextVar[tuple[str, ...]] = ContextVar("netmon_config_empty_fields", default=())


def _is_text(annotation: Any) -> bool:
    """True for a str field (also `str | None`): there "" may be a meaningful value."""
    if annotation is str:
        return True
    if get_origin(annotation) in (Union, types.UnionType):
        args = [a for a in get_args(annotation) if a is not type(None)]
        return len(args) == 1 and _is_text(args[0])
    return False


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    # fields whose environment value was empty and fell back to the default (names only)
    _empty_fields: tuple[str, ...] = PrivateAttr(default=())

    @model_validator(mode="before")
    @classmethod
    def _empty_means_unset(cls, data: Any) -> Any:
        """An empty (or blank) value of a non-string field (bool, int, float, enum, and their
        Optional) means unset: the field keeps its default instead of failing to start
        (`NETMON_DISABLE_TIMESCALE=` used to stop the app with `bool_parsing`). String fields
        keep "" (it may be meaningful)."""
        if not isinstance(data, dict):
            return data
        names: dict[str, str] = {}
        for name, f in cls.model_fields.items():
            if _is_text(f.annotation):
                continue
            names[name.lower()] = f.alias or name
            if f.alias:
                names[f.alias.lower()] = f.alias
        out: dict[str, Any] = {}
        empty: list[str] = []
        for key, value in data.items():
            label = names.get(str(key).lower())
            if label is not None and isinstance(value, str) and not value.strip():
                if label not in empty:
                    empty.append(label)
                continue
            out[key] = value
        _EMPTY_FIELDS.set(tuple(empty))
        return out

    @model_validator(mode="after")
    def _keep_empty_names(self) -> Settings:
        self._empty_fields = _EMPTY_FIELDS.get()
        _EMPTY_FIELDS.set(())
        return self

    database_url: str = Field(
        default="postgresql://netmon:netmon@localhost:5432/netmon", alias="DATABASE_URL"
    )
    netmon_data_dir: str | None = Field(default=None, alias="NETMON_DATA_DIR")
    netmon_db_password_file: str | None = Field(default=None, alias="NETMON_DB_PASSWORD_FILE")
    netmon_host: str = Field(default="0.0.0.0", alias="NETMON_HOST")
    netmon_port: int = Field(default=8080, alias="NETMON_PORT")
    netmon_log_level: Literal["debug", "info", "warning", "error"] = Field(
        default="info", alias="NETMON_LOG_LEVEL"
    )
    netmon_max_concurrent_checks: int = Field(default=100, alias="NETMON_MAX_CONCURRENT_CHECKS")
    netmon_frontend_dist: str | None = Field(default=None, alias="NETMON_FRONTEND_DIST")
    netmon_cookie_secure: str = Field(default="auto", alias="NETMON_COOKIE_SECURE")
    netmon_trust_proxy: bool = Field(default=False, alias="NETMON_TRUST_PROXY")
    netmon_dev: bool = Field(default=False, alias="NETMON_DEV")
    netmon_disable_timescale: bool = Field(default=False, alias="NETMON_DISABLE_TIMESCALE")
    # [1.11] rows per batch of a data migration's backfill (0050 links the sensors in batches)
    netmon_migration_batch_size: int = Field(
        default=1000, ge=1, alias="NETMON_MIGRATION_BATCH_SIZE"
    )
    netmon_telegram_api_base: str = Field(
        default="https://api.telegram.org", alias="NETMON_TELEGRAM_API_BASE"
    )
    netmon_discovery_concurrency: int = Field(
        default=64, ge=1, le=256, alias="NETMON_DISCOVERY_CONCURRENCY"
    )
    netmon_discovery_rate: int = Field(default=100, ge=1, le=1000, alias="NETMON_DISCOVERY_RATE")
    # [2b-1] QA only: enables PUT /api/test/clock. Never set by installers or compose.
    netmon_test_mode: bool = Field(default=False, alias="NETMON_TEST_MODE")
    # [2b-3] trap / syslog listeners (0 disables that socket); set by installers / compose
    netmon_trap_port: int = Field(default=162, ge=0, le=65535, alias="NETMON_TRAP_PORT")
    netmon_syslog_port: int = Field(default=514, ge=0, le=65535, alias="NETMON_SYSLOG_PORT")
    netmon_syslog_tcp_port: int | None = Field(
        default=None, ge=0, le=65535, alias="NETMON_SYSLOG_TCP_PORT"
    )
    netmon_ingest_host: str = Field(default="0.0.0.0", alias="NETMON_INGEST_HOST")
    # [3] flow collector sockets (0 disables that socket; open only while `flows` is ON)
    netmon_netflow_port: int = Field(default=2055, ge=0, le=65535, alias="NETMON_NETFLOW_PORT")
    netmon_ipfix_port: int = Field(default=4739, ge=0, le=65535, alias="NETMON_IPFIX_PORT")
    netmon_sflow_port: int = Field(default=6343, ge=0, le=65535, alias="NETMON_SFLOW_PORT")
    netmon_flow_host: str = Field(default="0.0.0.0", alias="NETMON_FLOW_HOST")
    # [1.4.2] HSTS includeSubDomains (only when every host under the domain serves HTTPS)
    netmon_hsts_include_subdomains: bool = Field(
        default=False, alias="NETMON_HSTS_INCLUDE_SUBDOMAINS"
    )

    # [1.8.1] request body size limit in bytes (0 = no limit); a process setting because it
    # must hold before anyone has logged in (netmon.util.bodylimit)
    netmon_max_body_bytes: int = Field(default=2 * 1024 * 1024, ge=0, alias="NETMON_MAX_BODY_BYTES")

    # [1.8.1] the first-administrator setup needs the one-time setup token
    # (netmon.services.setup_token); 0 turns that off for automated installations, and
    # NETMON_SETUP_TOKEN presets the token
    netmon_setup_token_required: bool = Field(default=True, alias="NETMON_SETUP_TOKEN_REQUIRED")
    netmon_setup_token: str | None = Field(default=None, alias="NETMON_SETUP_TOKEN")

    @property
    def syslog_tcp_port(self) -> int:
        """NETMON_SYSLOG_TCP_PORT, default = NETMON_SYSLOG_PORT."""
        if self.netmon_syslog_tcp_port is None:
            return self.netmon_syslog_port
        return self.netmon_syslog_tcp_port

    # resolved values (filled by load_settings)
    data_dir: Path = Field(default=Path("./data"), exclude=True)

    @property
    def async_database_url(self) -> str:
        return normalize_db_url(self.database_url, self.netmon_db_password_file)

    @property
    def frontend_dist(self) -> Path:
        if self.netmon_frontend_dist:
            return Path(self.netmon_frontend_dist).expanduser().resolve()
        pkg_static = PACKAGE_DIR / "static"
        if (pkg_static / "index.html").is_file():
            return pkg_static
        return (PACKAGE_DIR.parent.parent / "frontend" / "dist").resolve()


def normalize_db_url(url: str, password_file: str | None = None) -> str:
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]
    elif url.startswith("postgresql+psycopg2://") or url.startswith("postgresql+psycopg://"):
        url = "postgresql+asyncpg://" + url.split("://", 1)[1]
    if password_file:
        try:
            password = Path(password_file).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError(f"Cannot read NETMON_DB_PASSWORD_FILE: {exc}") from exc
        parts = urlsplit(url)
        netloc = parts.netloc
        userinfo, _, hostinfo = netloc.rpartition("@")
        user = userinfo.split(":", 1)[0] if userinfo else "netmon"
        netloc = f"{user}:{quote(password, safe='')}@{hostinfo}"
        url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    return url


def load_settings(**overrides: object) -> Settings:
    """Load settings with precedence env -> netmon.env -> defaults."""
    explicit_dir = os.environ.get("NETMON_DATA_DIR") or overrides.get("NETMON_DATA_DIR")
    data_dir = resolve_data_dir(str(explicit_dir) if explicit_dir else None)
    file_values = _read_env_file(data_dir / "netmon.env")
    merged: dict[str, object] = {}
    for key, value in file_values.items():
        if key.upper() not in {k.upper() for k in os.environ}:
            merged[key.upper()] = value
    merged.update({k: v for k, v in overrides.items()})
    settings = Settings(**merged)  # type: ignore[arg-type]
    settings.data_dir = data_dir
    if settings._empty_fields:  # names only, never a value
        log.warning(
            "Empty configuration value(s) ignored, defaults used: %s",
            ", ".join(settings._empty_fields),
        )
    return settings
