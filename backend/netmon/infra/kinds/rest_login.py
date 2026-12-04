"""[infra-S2] Login styles of the `rest_get` kind (architecture § IT.7.2, design § 4.4.1).

The one place a new style is added later. S2 knows only `basic`: HTTP Basic on every request of
the session's keep-alive connection (httpx `BasicAuth`) — no session token, no login or logout
call, so nothing to leak or leave open on the target. Collector code: no database."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

from netmon.infra.collector.interface import CollectFailure

STYLES = ("basic",)


def unknown_message(style: Any) -> str:
    return f"unknown login style: {style}"


def auth_for(style: str, secret: Mapping[str, Any] | None) -> httpx.Auth:
    """The httpx auth of `style` from the device's `storage_api` credential. No credential →
    `CollectFailure(step=auth, cls=no_credentials)` (no back-off)."""
    s = dict(secret or {})
    if style not in STYLES:
        raise CollectFailure(unknown_message(style), step="auth", cls="protocol")
    if not s.get("username"):
        raise CollectFailure("No storage API credentials", step="auth", cls="no_credentials")
    return httpx.BasicAuth(str(s["username"]), str(s.get("password") or ""))
