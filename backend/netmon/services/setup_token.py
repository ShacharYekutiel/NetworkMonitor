"""[1.8.1] One-time setup token (security hardening item 9: pre-setup takeover).

Before the first administrator exists, `POST /api/setup` creates one for whoever calls it
first. To stop someone else on the network from claiming a new installation before its
owner does, the setup needs a one-time token that only someone with access to the server can
read:

* at startup, while no user exists, the server creates a random token, stores it in the file
  ``setup-token`` in the data directory (owner-only permissions) and prints it once in the
  server log (``journalctl -u netmon``, ``docker logs``, the Windows service log);
* the setup page asks for it; a wrong or missing token answers ``403 setup_token_invalid``
  (failed attempts are throttled like logins);
* after the setup the file is deleted and the token is forgotten.

Off switch, for automated installations that create the first administrator themselves:
``NETMON_SETUP_TOKEN_REQUIRED=0``. Alternatively ``NETMON_SETUP_TOKEN=<value>`` sets the token
to a known value (it is then not printed). These are process settings, not admin settings,
because they must work before anyone can log in.
"""

from __future__ import annotations

import hmac
import logging
import os
import secrets
import sys
from pathlib import Path
from typing import Any

log = logging.getLogger("netmon.setup")

FILE_NAME = "setup-token"


def required(rt: Any) -> bool:
    return bool(getattr(rt.settings, "netmon_setup_token_required", True))


def token_path(rt: Any) -> Path:
    return Path(rt.settings.data_dir) / FILE_NAME


def _write(path: Path, value: str) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, (value + "\n").encode("ascii"))
        finally:
            os.close(fd)
        if sys.platform.startswith("win"):
            from netmon.secrets import restrict_windows_acl

            restrict_windows_acl(path)
        return True
    except OSError as exc:
        log.warning("Cannot write the setup token file %s: %s", path, exc)
        return False


def current(rt: Any, *, announce: bool = False) -> str | None:
    """The token the setup needs now (None = not required). Created on first use; `announce`
    prints it (once per process) in the server log."""
    if not required(rt):
        return None
    preset = (getattr(rt.settings, "netmon_setup_token", None) or "").strip()
    if preset:
        rt.setup_token = preset
        return preset
    token = getattr(rt, "setup_token", None)
    path = token_path(rt)
    if not token:
        try:
            token = path.read_text(encoding="utf-8").strip() or None
        except OSError:
            token = None
        if not token:
            token = secrets.token_urlsafe(18)
            _write(path, token)
        rt.setup_token = token
    if announce and not getattr(rt, "_setup_token_announced", False):
        rt._setup_token_announced = True  # noqa: SLF001
        log.warning(
            "Initial setup is waiting for its first administrator. The setup page asks for "
            "this one-time setup token: %s (also in %s; it is deleted after the setup). "
            "Automated installations can set NETMON_SETUP_TOKEN_REQUIRED=0.",
            token,
            path,
        )
    return token


def matches(rt: Any, given: str | None) -> bool:
    expected = current(rt)
    if expected is None:
        return True
    if not given:
        return False
    return hmac.compare_digest(given.strip().encode(), expected.encode())


def finished(rt: Any) -> None:
    """The first administrator exists: forget the token, delete the file."""
    rt.setup_token = None
    try:
        token_path(rt).unlink(missing_ok=True)
    except OSError as exc:
        log.warning("Cannot delete the setup token file: %s", exc)
