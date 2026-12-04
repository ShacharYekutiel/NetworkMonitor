"""[infra-S2] S2-07 collector side of a storage source's privilege check (pure of the database:
collector code). When a check runs: the first job of a session, every
`infra_storage_privilege_check_interval_s`, or forced (an admin's "check now", a blocked source's
check-only job) — S1's rule. The ONTAP reader itself is B1's S2-04
(`netmon.infra.rest.ontap_privileges.check(session) -> report`); until it is installed a check
reports `unknown` (warning only, never blocking)."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

DEFAULT_INTERVAL_S = 86_400.0
Checker = Callable[[Any], Awaitable[dict[str, Any]]]


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def unknown_report(reason: str = "the privilege reader is not available") -> dict[str, Any]:
    return {
        "state": "unknown",
        "method": "none",
        "excess": [],
        "digest": None,
        "checked_at": _now(),
        "notes": [],
        "detail": reason,
    }


def storage_checker() -> Checker:
    try:
        from netmon.infra.rest import ontap_privileges  # type: ignore[attr-defined]
    except ImportError:

        async def missing(_sess: Any) -> dict[str, Any]:
            return unknown_report()

        return missing
    return ontap_privileges.check  # type: ignore[no-any-return]


def winrm_checker() -> Checker:
    """[infra-S3] S3-08 the WinRM reader is B1's S3-04 (`netmon.infra.winrm.privileges.check(
    session) -> report`, CheckAccess + privileged groups); until it is installed a check reports
    `unknown` (warning only, never blocking)."""
    try:
        from netmon.infra.winrm import privileges as winrm_privileges  # type: ignore[attr-defined]
    except ImportError:

        async def missing(_sess: Any) -> dict[str, Any]:
            return unknown_report()

        return missing
    return winrm_privileges.check  # type: ignore[no-any-return]


def sql_checker() -> Checker:
    """[infra-S5] S5-08 the SQL Server reader is B1's S5-04 (`netmon.infra.sql.privileges.check(
    session) -> report`, IT.10.7); until it is installed a check reports `unknown` (warning
    only, never blocking)."""
    try:
        from netmon.infra.sql import privileges as sql_privileges  # type: ignore[attr-defined]

        reader = sql_privileges.check
    except (ImportError, AttributeError):

        async def missing(_sess: Any) -> dict[str, Any]:
            return unknown_report()

        return missing
    return reader  # type: ignore[no-any-return]


def psrp_checker() -> Checker:
    """[infra-S6] S6-08 the Exchange cmdlet account's excess check (`Get-Command` in the RBAC
    session, IT.11.7): `netmon.infra.psrp.privileges.check(session) -> report`."""
    from netmon.infra.psrp import privileges as psrp_privileges

    return psrp_privileges.check


def checker_for(source: str) -> Checker:
    """The collector-side reader of a source with a privilege state (not vSphere: S1's own)."""
    if source == "db":  # [infra-S5]
        return sql_checker()
    if source == "psrp":  # [infra-S6]
        return psrp_checker()
    return winrm_checker() if source == "winrm" else storage_checker()


async def maybe_check(
    sess: Any, force: bool, interval_s: float, checker: Checker | None = None
) -> tuple[dict[str, Any] | None, bool]:
    """(the session's latest report, whether a check ran now); the report is kept on the
    session object."""
    last = getattr(sess, "privilege_report", None)
    at = getattr(sess, "privilege_checked", None)
    now = time.monotonic()
    if not force and last is not None and at is not None and now - at < interval_s:
        return last, False
    rep = await (checker or storage_checker())(sess)
    sess.privilege_report = rep
    sess.privilege_checked = now
    return rep, True
