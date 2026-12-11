"""[1.10.0] Owner item 8: "a new version is available" (architecture § 20, api.md § [update-check],
data-model § [update-check]).

OFF by default. While OFF nothing in this module reaches out: no task is scheduled
(`UpdateChecker.task` is None), no client is built, no name is resolved.

While ON, at most once per `update_check_interval_h` (24 h minimum) one GET of
`update_check_url` (default: the GitHub "latest release" of the public repository, the same
release the native installers download from; deploy/README.md, .github/workflows/release.yml).
The request:

* goes through the shared outbound path of every server-side HTTP client (Teams, webhooks,
  Telegram): `egress.guard_client` (SSRF filter, checked at connection time), the environment's
  proxy settings (`HTTPS_PROXY` / `NO_PROXY`, `trust_env`) and the shared trust store
  (`tlsutil.httpx_verify`: OS store, certifi, `NETMON_EXTRA_CA_FILE`, `deploy/certs`);
* carries exactly `REQUEST_HEADERS` (a generic User-Agent; no version, instance id, host name,
  cookie or credential) and no query string of its own; redirects are not followed;
* is compared with the installed version locally.

The time of every attempt is stored (settings row `update_check_state`, not a setting) BEFORE
the request goes out, so a restart never adds a check inside the interval. A failure is quiet:
it is shown on the settings card (`cause`), and never written as an event, an alert or a
notification.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from netmon import __version__, tlsutil
from netmon.util import egress, netcause  # owner item 3: the shared classifier

log = logging.getLogger("netmon.update_check")

# ---------------------------------------------------------------- settings keys (data-model)
DEFAULT_URL = "https://api.github.com/repos/shacharyekutiel/networkmonitor/releases/latest"
INTERVAL_MIN_H = 24  # once a day at most: polite to the release server, and releases are rare
INTERVAL_MAX_H = 720  # 30 days: a longer gap would leave a security release unseen too long
URL_MAX = 512

SETTINGS_DEFAULTS: dict[str, Any] = {
    "update_check_enabled": False,
    "update_check_interval_h": 24,
    "update_check_url": DEFAULT_URL,
    # [1.10.0] former constants (NOTES_MAX, TIMEOUT_S, CONNECT_TIMEOUT_S): the defaults are their
    # values; applied by `apply_limits` (start, every check, PUT /api/settings)
    "update_check_notes_max_chars": 4000,
    "update_check_timeout_s": 20,
    "update_check_connect_timeout_s": 10,
}
KEYS: tuple[str, ...] = tuple(SETTINGS_DEFAULTS)
# integer key -> (minimum, maximum) (and the schema, UpdateCheckSettingsMixin)
LIMITS: dict[str, tuple[int, int]] = {
    "update_check_notes_max_chars": (500, 100_000),
    "update_check_timeout_s": (5, 300),
    "update_check_connect_timeout_s": (1, 120),
}
REASONS: dict[str, str] = {
    "update_check_enabled": "OFF by default: while it is off the server makes no request of any "
    "kind to learn about new versions",
    "update_check_interval_h": "hours between two checks; at least 24 (once a day), which is "
    "polite to the release server and enough for releases that come weeks apart",
    "update_check_url": "where the latest release is read; the project's public release page by "
    "default, or an internal mirror for a network without Internet access",
    "update_check_notes_max_chars": "characters of the release notes kept for the banner; "
    "longer notes are cut and marked as cut (`notes_truncated`), the full notes are one click "
    "away on the release page",
    "update_check_timeout_s": "longest one check may take, the answer included; a server behind "
    "a slow proxy needs longer",
    "update_check_connect_timeout_s": "longest wait to open the connection to the release "
    "server; a server behind a slow proxy needs longer",
}

STATE_KEY = "update_check_state"  # settings row written by the checker (not a setting)
USER_AGENT = "netmon-update-check"
REQUEST_HEADERS: dict[str, str] = {
    "Accept": "application/json",
    "Accept-Encoding": "gzip, deflate",
    "User-Agent": USER_AGENT,
}
MAX_RESPONSE_BYTES = 1_048_576  # a release document is a few KB; anything this big is not one
NAME_MAX = 200
MAX_SLEEP_S = 3600.0  # the schedule is re-read at least hourly (clock changes, settings)
DB_RETRY_S = 300.0

# The plain-language causes the settings card shows (frontend updateCheck.cause.*).
CAUSES = (
    "blocked",  # the egress filter refused the address
    "dns",
    "tls_untrusted",
    "tls",
    "proxy",
    "refused",
    "timeout",
    "connect",
    "http",  # an answer other than 200 (`http_status`)
    "invalid_response",  # not a release document (JSON, tag, size)
    "interrupted",  # the server stopped during the check (shown until the next one)
)
IN_PROGRESS_MAX_S = 120  # a check older than this that never finished was interrupted

# Tests only: a transport for the update client (None: the real one).
_transport_factory: Callable[[], httpx.AsyncBaseTransport] | None = None

# Whether the check is ON in this process (set by `UpdateChecker.configure` / `stop`). Read by
# `serialize.me_out`, so an admin's shell learns it from the user object it already loads and asks
# for `GET /api/update-check` only while ON (nothing extra in any response while OFF).
_ACTIVE: dict[str, bool] = {"on": False}
# [1.10.0] the limit settings now in force in this process (`apply_limits`)
_LIMITS: dict[str, int] = {k: int(SETTINGS_DEFAULTS[k]) for k in LIMITS}


def apply_limits(values: dict[str, Any]) -> dict[str, int]:
    """Take the limit settings (an unreadable / out-of-range value reads as its default)."""
    for k, (lo, hi) in LIMITS.items():
        d = int(SETTINGS_DEFAULTS[k])
        try:
            v = int(values.get(k, d))
        except (TypeError, ValueError):
            v = d
        _LIMITS[k] = v if lo <= v <= hi else d
    return dict(_LIMITS)


def limits() -> dict[str, int]:
    return dict(_LIMITS)


def is_on() -> bool:
    return _ACTIVE["on"]


class UpdateCheckSettingsMixin(BaseModel):
    """Fields of `PUT /api/settings` (all optional; null / omitted keeps the stored value)."""

    update_check_enabled: bool | None = None
    update_check_interval_h: int | None = Field(default=None, ge=24, le=720)
    update_check_url: str | None = Field(default=None, max_length=URL_MAX)
    update_check_notes_max_chars: int | None = Field(default=None, ge=500, le=100_000)
    update_check_timeout_s: int | None = Field(default=None, ge=5, le=300)
    update_check_connect_timeout_s: int | None = Field(default=None, ge=1, le=120)

    @field_validator("update_check_url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return validate_url(v)


def validate_url(v: str) -> str:
    """https only (the banner links to what this answer names), a host, no user name or
    password (the request carries no credential), no fragment. Raises ValueError."""
    v = v.strip()
    if not v:
        raise ValueError("must not be empty")
    if any(c.isspace() or ord(c) < 32 for c in v):
        raise ValueError("must not contain spaces or control characters")
    try:
        parts = urlsplit(v)
        port = parts.port  # raises on a bad port
    except ValueError as exc:
        raise ValueError(f"is not a valid URL: {exc}") from None
    del port
    if parts.scheme.lower() != "https":
        raise ValueError("must be an https:// URL")
    if not parts.hostname:
        raise ValueError("must name a host")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise ValueError("must not contain a user name or password")
    if parts.fragment:
        raise ValueError("must not contain a #fragment")
    return v


def values_of(stored: dict[str, Any]) -> dict[str, Any]:
    return {k: stored.get(k, d) for k, d in SETTINGS_DEFAULTS.items()}


def interval_h(values: dict[str, Any]) -> int:
    try:
        v = int(values.get("update_check_interval_h") or INTERVAL_MIN_H)
    except (TypeError, ValueError):
        v = INTERVAL_MIN_H
    return max(INTERVAL_MIN_H, min(INTERVAL_MAX_H, v))


# ---------------------------------------------------------------- versions and the document
_REMOTE_VERSION = re.compile(r"^[vV]?(\d{1,6})\.(\d{1,6})(?:\.(\d{1,6}))?$")
_LOCAL_VERSION = re.compile(r"^[vV]?(\d{1,6})\.(\d{1,6})(?:\.(\d{1,6}))?")
_SECURITY = re.compile(r"\bsecurity\b|אבטחה", re.IGNORECASE)
_CVE = re.compile(r"\bCVE-\d{4}-\d{4,7}\b", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def parse_version(text: Any, *, local: bool = False) -> tuple[int, int, int] | None:
    """`v1.10.0` / `1.10` -> (1, 10, 0). A remote tag must be exactly a release version (a
    pre-release such as `1.11.0-rc1` is not one); the local version may carry a suffix."""
    if not isinstance(text, str):
        return None
    m = (_LOCAL_VERSION if local else _REMOTE_VERSION).match(text.strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def version_text(v: tuple[int, int, int]) -> str:
    return f"{v[0]}.{v[1]}.{v[2]}"


def is_security_release(name: str, notes: str) -> bool:
    """Whether the release metadata says it includes a security fix: the release title names
    security, a heading of the notes does (`## Security`, `### אבטחה`), or the notes name a
    CVE id."""
    if _SECURITY.search(name):
        return True
    for line in notes.splitlines():
        if line.lstrip().startswith("#") and _SECURITY.search(line):
            return True
    return bool(_CVE.search(notes))


def _clean_text(v: Any, limit: int) -> tuple[str, bool]:
    if not isinstance(v, str):
        return "", False
    text = _CONTROL.sub("", v.replace("\r\n", "\n")).strip()
    return (text[:limit], True) if len(text) > limit else (text, False)


def _https_link(v: Any) -> str | None:
    """The release-notes link, only when it is a plain https URL (never javascript: etc.)."""
    if not isinstance(v, str) or len(v) > 2048:
        return None
    try:
        return validate_url(v)
    except ValueError:
        return None


def parse_release(doc: Any) -> dict[str, Any]:
    """A release document (GitHub `releases/latest` shape: `tag_name`, `name`, `body`,
    `html_url`, `published_at`, `draft`, `prerelease`) -> the stored `latest`. Raises
    ValueError when it is not one."""
    if not isinstance(doc, dict):
        raise ValueError("the answer is not a JSON object")
    tag = doc.get("tag_name")
    if not isinstance(tag, str) or len(tag) > 64:
        raise ValueError("the answer has no tag_name")
    version = parse_version(tag)
    pre = bool(doc.get("prerelease")) or bool(doc.get("draft"))
    if version is None and not pre:
        raise ValueError("the tag is not a version")
    name, _ = _clean_text(doc.get("name"), NAME_MAX)
    notes, cut = _clean_text(doc.get("body"), _LIMITS["update_check_notes_max_chars"])
    published, _ = _clean_text(doc.get("published_at"), 40)
    return {
        "version": version_text(version) if version else None,
        "tag": tag,
        "name": name or tag,
        "url": _https_link(doc.get("html_url")),
        "published_at": published or None,
        "notes": notes,
        "notes_truncated": cut,
        "security": is_security_release(name, notes),
        "prerelease": pre,
    }


def newer_than_installed(latest: dict[str, Any] | None, installed: str = __version__) -> bool:
    if not latest or latest.get("prerelease"):
        return False
    remote = parse_version(latest.get("version"))
    local = parse_version(installed, local=True)
    return remote is not None and local is not None and remote > local


# ---------------------------------------------------------------- the request
def make_client() -> httpx.AsyncClient:
    """The update client: the shared outbound path (egress guard, environment proxy, shared
    trust store), a generic User-Agent, no redirects, no cookies (a fresh client per check)."""
    kwargs: dict[str, Any] = {
        "verify": tlsutil.httpx_verify(True),
        "trust_env": True,
        "timeout": httpx.Timeout(
            float(_LIMITS["update_check_timeout_s"]),
            connect=float(_LIMITS["update_check_connect_timeout_s"]),
        ),
        "headers": dict(REQUEST_HEADERS),
        "follow_redirects": False,
    }
    if _transport_factory is not None:
        kwargs["transport"] = _transport_factory()
        kwargs["trust_env"] = False  # the test transport, not a proxy mount from the env
    return egress.guard_client(httpx.AsyncClient(**kwargs))


class CheckFailed(Exception):
    def __init__(self, cause: str, detail: str = "", http_status: int | None = None) -> None:
        super().__init__(detail or cause)
        self.cause = cause
        self.detail = detail
        self.http_status = http_status


def classify(exc: BaseException) -> CheckFailed:
    """A transport failure -> its plain-language cause."""
    if isinstance(exc, CheckFailed):
        return exc
    text = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
    detail = netcause.scrub_urls(text)[:300]
    if isinstance(exc, egress.EgressBlocked):
        return CheckFailed("blocked", detail)
    if isinstance(exc, httpx.ProxyError):
        return CheckFailed("proxy", detail)
    cause = netcause.classify(text, exc)
    # the card's causes: an expired / wrong-name certificate reads as the TLS failure it is
    # (not "untrusted", whose advice is to add a CA)
    return CheckFailed("tls" if cause in ("tls_expired", "tls_name") else cause, detail)


async def fetch_latest(url: str) -> dict[str, Any]:
    """One GET of `url`; the parsed release, else `CheckFailed`."""
    try:
        async with make_client() as client, client.stream("GET", url) as resp:
            if resp.status_code != 200:
                raise CheckFailed("http", f"HTTP {resp.status_code}", resp.status_code)
            body = bytearray()
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > MAX_RESPONSE_BYTES:
                    raise CheckFailed("invalid_response", "the answer is too large")
    except CheckFailed:
        raise
    except (httpx.HTTPError, OSError, TimeoutError, ValueError) as exc:
        raise classify(exc) from None
    try:
        doc = json.loads(bytes(body).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise CheckFailed("invalid_response", "the answer is not JSON") from None
    try:
        return parse_release(doc)
    except ValueError as exc:
        raise CheckFailed("invalid_response", str(exc)) from None


# ---------------------------------------------------------------- stored state
def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _parse_dt(v: Any) -> datetime | None:
    if not isinstance(v, str):
        return None
    try:
        return datetime.fromisoformat(v)
    except ValueError:
        return None


async def load_state(session: AsyncSession) -> dict[str, Any]:
    from netmon.models import Setting

    row = await session.get(Setting, STATE_KEY)
    return dict(row.value) if row is not None and isinstance(row.value, dict) else {}


async def save_state(session: AsyncSession, state: dict[str, Any]) -> None:
    from netmon.services import settings as settings_svc

    await settings_svc.put(session, STATE_KEY, state)


async def load_values(session: AsyncSession) -> dict[str, Any]:
    from sqlalchemy import select

    from netmon.models import Setting

    rows = (await session.execute(select(Setting).where(Setting.key.in_(KEYS)))).scalars()
    return values_of({r.key: r.value for r in rows})


def next_check_at(values: dict[str, Any], state: dict[str, Any]) -> datetime | None:
    """When the next check is due (None: OFF). No attempt yet: now."""
    if not values.get("update_check_enabled"):
        return None
    last = _parse_dt(state.get("last_check_at"))
    if last is None:
        return None  # due at once
    return last + timedelta(hours=interval_h(values))


def status_out(
    values: dict[str, Any],
    state: dict[str, Any],
    dismissed: str | None,
    now: datetime,
    installed: str = __version__,
) -> dict[str, Any]:
    """`GET /api/update-check` (api.md § [update-check])."""
    enabled = bool(values.get("update_check_enabled"))
    latest = state.get("latest") if isinstance(state.get("latest"), dict) else None
    available = enabled and newer_than_installed(latest, installed)
    nxt = next_check_at(values, state)
    if enabled and nxt is None:
        nxt = now
    cause = state.get("cause")
    last = _parse_dt(state.get("last_check_at"))
    if not enabled:
        status = "off"
    elif last is None:
        status = "never"
    elif state.get("in_progress"):
        if (now - last).total_seconds() <= IN_PROGRESS_MAX_S:
            status, cause = "checking", None
        else:
            status, cause = "failed", "interrupted"
    else:
        status = "failed" if cause else "ok"
    version = latest.get("version") if latest else None
    return {
        "enabled": enabled,
        "interval_h": interval_h(values),
        "url": values.get("update_check_url") or DEFAULT_URL,
        "current_version": installed,
        "status": status,
        "last_check_at": state.get("last_check_at"),
        "last_success_at": state.get("last_success_at"),
        "next_check_at": _iso(nxt),
        "cause": cause if enabled else None,
        "http_status": state.get("http_status") if enabled else None,
        "detail": state.get("detail") if enabled else None,
        "latest": latest if enabled else None,
        "update_available": available,
        "dismissed_version": dismissed,
        "show_banner": bool(available and version and dismissed != version),
    }


# ---------------------------------------------------------------- the scheduled check
class UpdateChecker:
    """`rt.update_check`. `task` exists only while the setting is ON."""

    def __init__(self, rt: Any) -> None:
        self.rt = rt
        self.task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()

    @property
    def scheduled(self) -> bool:
        return self.task is not None and not self.task.done()

    def configure(self, values: dict[str, Any]) -> None:
        """At start and after `PUT /api/settings`: start or cancel the loop."""
        apply_limits(values)  # [1.10.0]
        on = bool(values.get("update_check_enabled"))
        _ACTIVE["on"] = on
        if on and not self.scheduled:
            self._wake = asyncio.Event()
            self.task = asyncio.create_task(self._loop(), name="netmon-update-check")
        elif not on and self.task is not None:
            self.task.cancel()
            self.task = None
        elif on:
            self._wake.set()  # interval or URL changed: re-read the schedule

    async def start(self) -> None:
        async with self.rt.sessionmaker() as session:
            values = await load_values(session)
        self.configure(values)

    async def stop(self) -> None:
        _ACTIVE["on"] = False
        task, self.task = self.task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    def _now(self) -> datetime:
        return self.rt.clock.now()

    async def _due_in(self) -> float | None:
        async with self.rt.sessionmaker() as session:
            values = await load_values(session)
            state = await load_state(session)
        if not values.get("update_check_enabled"):
            return None
        nxt = next_check_at(values, state)
        now = self._now()
        if nxt is None:
            return 0.0
        last = _parse_dt(state.get("last_check_at"))
        if last is not None and last > now + timedelta(minutes=5):
            return 0.0  # a stored time in the future (the clock was set back): not trusted
        return max(0.0, (nxt - now).total_seconds())

    async def _loop(self) -> None:
        while True:
            self._wake.clear()
            try:
                delay = await self._due_in()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the database is back later
                log.info("Update check: schedule not readable (%s)", type(exc).__name__)
                delay = DB_RETRY_S
            if delay is None:
                return
            if delay > 0:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=min(delay, MAX_SLEEP_S))
                continue
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - never ends the loop
                log.exception("Update check failed unexpectedly")
                await asyncio.sleep(DB_RETRY_S)

    async def run_once(self) -> dict[str, Any] | None:
        """One check when ON and due. Returns the stored state, None when nothing was done."""
        async with self._lock:
            async with self.rt.sessionmaker() as session:
                values = await load_values(session)
                state = await load_state(session)
                apply_limits(values)  # [1.10.0] the limits of this check
                if not values.get("update_check_enabled"):
                    return None
                nxt = next_check_at(values, state)
                now = self._now()
                last = _parse_dt(state.get("last_check_at"))
                future = last is not None and last > now + timedelta(minutes=5)
                if nxt is not None and nxt > now and not future:
                    return None  # at most once per interval, also across restarts
                # the attempt is recorded before anything goes out
                state["last_check_at"] = now.isoformat()
                state["in_progress"] = True
                await save_state(session, state)
                await session.commit()
            url = str(values.get("update_check_url") or DEFAULT_URL)
            state["in_progress"] = False
            try:
                latest = await fetch_latest(url)
            except CheckFailed as exc:
                state.update(cause=exc.cause, http_status=exc.http_status, detail=exc.detail)
                log.info("Update check failed: %s %s", exc.cause, exc.detail)
            else:
                state.update(
                    cause=None,
                    http_status=None,
                    detail=None,
                    latest=latest,
                    last_success_at=self._now().isoformat(),
                )
            async with self.rt.sessionmaker() as session:
                await save_state(session, state)
                await session.commit()
            return state
