"""[infra-S3] S3-06 what this installation can do for WinRM (api.md § [infra-S3] Type changes,
`GET /api/infra/kinds` `capabilities`).

- `winrm_service_identity`: `auth: "service_identity"` is offered only on the **native Windows
  install** whose service runs under a **domain account** (a gMSA `DOMAIN\\name$` or another
  domain service account) with SSPI usable (pyspnego + sspilib importable). Reasons:
  `not_windows`, `container`, `sspi_missing`, `builtin_account` (LocalSystem / NetworkService /
  LocalService: S-1-5-18 / 19 / 20), `not_domain_account`. Evaluated **once** at start-up (a
  change of the service account needs a restart). `identity` (the account name, not a secret)
  for admins only. The same check refuses the auth with `422 not_available_here`.
- [infra-S5] `db_service_identity`: the same process condition for the `db` credential's
  `auth: "service_identity"` (SSPI to SQL Server under the service account); listed while
  `infra_applications` is ON (`db_capabilities_out`); the same `422 not_available_here`.
- `winrm_kerberos`: B1's `infra.winrm.gss.available()` (`gssapi_missing` /
  `password_extension_missing`); always available on native Windows (SSPI).

The platform and identity look-ups are small functions so tests can stub them."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BUILTIN_SIDS = ("S-1-5-18", "S-1-5-19", "S-1-5-20")
REASON_TEXTS: dict[str, dict[str, str]] = {
    "not_windows": {
        "en": "Only available when NetworkMonitor is installed natively on Windows",
        "he": "זמין רק כש-NetworkMonitor מותקן ישירות על Windows",
    },
    "container": {
        "en": "Not available in the container image",
        "he": "לא זמין בתמונת הקונטיינר",
    },
    "sspi_missing": {
        "en": "Windows SSPI is not usable in this installation (pyspnego / sspilib missing)",
        "he": "SSPI של Windows אינו זמין בהתקנה זו (pyspnego / sspilib חסרים)",
    },
    "builtin_account": {
        "en": "The NetworkMonitor service runs as a built-in account; run it as a domain "
        "service account (a gMSA) and restart it",
        "he": "שירות NetworkMonitor רץ בחשבון מובנה; יש להריץ אותו בחשבון שירות של הדומיין "
        "(gMSA) ולהפעיל מחדש",
    },
    "not_domain_account": {
        "en": "The NetworkMonitor service runs as a local account; run it as a domain service "
        "account (a gMSA) and restart it",
        "he": "שירות NetworkMonitor רץ בחשבון מקומי; יש להריץ אותו בחשבון שירות של הדומיין "
        "(gMSA) ולהפעיל מחדש",
    },
}


@dataclass(frozen=True)
class Identity:
    name: str  # DOMAIN\name or name
    sid: str
    domain_account: bool


# ------------------------------------------------------------------ look-ups (stubbed in tests)
def is_windows() -> bool:
    return sys.platform == "win32"


def in_container() -> bool:
    return Path("/.dockerenv").exists() or os.environ.get("NETMON_CONTAINER") == "1"


def sspi_importable() -> bool:
    try:
        import spnego  # noqa: F401
        import sspilib  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        return False
    return True


def service_identity() -> Identity | None:  # pragma: no cover - native Windows only
    """The service process's account (`DOMAIN\\user`, via `GetUserNameExW` NameSamCompatible)
    and whether it is a domain account. A built-in account (LocalSystem / NetworkService /
    LocalService) reports the domain `NT AUTHORITY`."""
    import ctypes

    size = ctypes.c_ulong(512)
    buf = ctypes.create_unicode_buffer(size.value)
    if not ctypes.windll.secur32.GetUserNameExW(2, buf, ctypes.byref(size)):  # type: ignore[attr-defined]
        return None
    name = buf.value
    domain, _, _user = name.partition("\\")
    if domain.upper() in ("NT AUTHORITY", "AUTORITE NT"):
        return Identity(name=name, sid="S-1-5-18", domain_account=False)
    computer = os.environ.get("COMPUTERNAME", "")
    return Identity(
        name=name, sid="", domain_account=bool(domain) and domain.upper() != computer.upper()
    )


# ------------------------------------------------------------------ the checks
def evaluate_service_identity() -> dict[str, Any]:
    if not is_windows():
        return {"available": False, "reason": "container" if in_container() else "not_windows",
                "identity": None}  # fmt: skip
    if not sspi_importable():
        return {"available": False, "reason": "sspi_missing", "identity": None}
    ident = service_identity()
    if ident is None:
        return {"available": False, "reason": "not_domain_account", "identity": None}
    if ident.sid in BUILTIN_SIDS:
        return {"available": False, "reason": "builtin_account", "identity": ident.name}
    if not ident.domain_account:
        return {"available": False, "reason": "not_domain_account", "identity": ident.name}
    return {"available": True, "reason": None, "identity": ident.name}


def evaluate_kerberos() -> dict[str, Any]:
    if is_windows():
        return {"available": True, "reason": None}
    try:
        from netmon.infra.winrm import gss

        ok, reason = gss.available()
    except ImportError:
        return {"available": False, "reason": "gssapi_missing"}
    return {"available": bool(ok), "reason": None if ok else reason}


_CACHE: dict[str, dict[str, Any]] = {}


def service_identity_capability() -> dict[str, Any]:
    """Evaluated once per process (start-up)."""
    if "service_identity" not in _CACHE:
        _CACHE["service_identity"] = evaluate_service_identity()
    return dict(_CACHE["service_identity"])


def kerberos_capability() -> dict[str, Any]:
    if "kerberos" not in _CACHE:
        _CACHE["kerberos"] = evaluate_kerberos()
    return dict(_CACHE["kerberos"])


def reset() -> None:
    """Tests only: evaluate again."""
    _CACHE.clear()


def capabilities_out(admin: bool) -> dict[str, Any]:
    """`GET /api/infra/kinds` `capabilities` (while `infra_servers` is ON)."""
    si = service_identity_capability()
    if not admin:
        si["identity"] = None
    return {"winrm_service_identity": si, "winrm_kerberos": kerberos_capability()}


def db_capabilities_out(admin: bool) -> dict[str, Any]:
    """[infra-S5] `capabilities.db_service_identity` (while `infra_applications` is ON): the same
    shape and condition as `winrm_service_identity`."""
    si = service_identity_capability()
    if not admin:
        si["identity"] = None
    return {"db_service_identity": si}


def require_service_identity() -> None:
    """`422 not_available_here` (with `message_l10n`) unless `service_identity` is available."""
    cap = service_identity_capability()
    if cap["available"]:
        return
    from netmon.api.errors import ApiError

    reason = cap["reason"] or "not_windows"
    text = REASON_TEXTS.get(reason, REASON_TEXTS["not_windows"])
    raise ApiError(
        422,
        "not_available_here",
        text["en"],
        [
            {
                "loc": ["body", "credentials", "auth"],
                "msg": text["en"],
                "reason": reason,
                "message_l10n": dict(text),
            }
        ],  # fmt: skip
    )
