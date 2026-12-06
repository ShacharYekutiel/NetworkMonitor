"""[infra-S6] S6-08 the `psrp` connection test (api.md § [infra-S6] `POST
/api/connection-profiles/test`, kind `psrp`). Collector code: no database — the API (B2) resolves
the organisation's credential and the member server under NL-1 and calls `run`.

Steps `resolve` (the member's DNS name, egress-checked), `connect` / `tls` / `auth` /
`runspace` (one runspace pool on that member, Kerberos only, HTTPS unless the protection is OFF),
`commands` (`Get-Command`: the excess check, detail "only the approved commands" / "more than
the approved commands" / "commands could not be listed"). The runspace is always closed
(`Delete` of our shell). Nothing is stored. Messages are ours or sanitised (NL-3)."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from netmon.infra.psrp import privileges
from netmon.infra.psrp.client import PsrpError
from netmon.infra.psrp.session import PsrpLimits, PsrpSession, Server, _psrp_error
from netmon.infra.winrm import kerberos

STEPS = ("resolve", "connect", "tls", "auth", "runspace", "commands")

# [infra-S6] `message_l10n.he` of the 502: a Kerberos failure brings its own Hebrew
# (`kerberos.HE`, kept through WsmanError / AuthRefused); our fixed texts below; else the reason's
# text (ours, or the Kerberos reason's own `kerberos.REASON_TEXTS`); else the step's, with the
# (sanitised) English detail after it
HE: dict[str, str] = {
    "the PSRP library is not installed": "ספריית PSRP אינה מותקנת",
    "the cmdlet connection must use HTTPS (setting infra_exchange_psrp_https_only)":
        "חיבור פקודות הניהול חייב להשתמש ב-HTTPS (ההגדרה infra_exchange_psrp_https_only)",
    "no member server to connect to": "אין שרת חבר שאפשר להתחבר אליו",
    "the server did not open a session in time": "השרת לא פתח סשן בזמן",
    "the server refused the session": "השרת דחה את הסשן",
    "the session did not open": "הסשן לא נפתח",
    "the session is not open": "הסשן אינו פתוח",
    "unexpected session-key request": "בקשה לא צפויה למפתח סשן",
    "a session key is never exchanged": "מפתח סשן לעולם אינו מוחלף",
}  # fmt: skip
REASON_HE: dict[str, str] = {
    "not_installed": "ספריית PSRP אינה מותקנת",
    "https_required": "חיבור פקודות הניהול חייב להשתמש ב-HTTPS",
    "refused": "השרת דחה את החיבור",
    "unreachable": "לא ניתן להגיע לשרת בכתובת ובפורט האלה",
    "timeout": "השרת לא ענה בזמן",
    "tls": "לא ניתן לבדוק את האישור של השרת",
    "endpoint_not_found": "נקודת הקצה \u200e/PowerShell/\u200e לא נמצאה בשרת",
    "runspace_refused": "השרת דחה את פתיחת ה-runspace",
    "auth_failed": "שם המשתמש, הסיסמה או קובץ ה-keytab לא התקבלו",
}
STEP_HE: dict[str, str] = {
    "resolve": "איתור השרת",
    "connect": "החיבור",
    "tls": "\u200fTLS",
    "auth": "האימות",
    "runspace": "פתיחת ה-runspace",
    "commands": "רשימת הפקודות",
}


def hebrew(step: str, reason: str, message: str) -> str:
    if message in HE:
        return HE[message]
    if reason in REASON_HE:
        return REASON_HE[reason]
    if (krb := kerberos.reason_he(reason)) is not None:
        return krb
    return f"שלב {STEP_HE.get(step, step)} נכשל: \u200e{message}"


class PsrpTestError(Exception):
    """`502 psrp_error`: `details[0] = {step, steps, certificate_sha256, reason, message_l10n}`."""

    def __init__(
        self,
        step: str,
        reason: str,
        message: str,
        steps: list[dict[str, Any]],
        message_he: str | None = None,
    ) -> None:
        super().__init__(message)
        self.step, self.reason, self.message, self.steps = step, reason, message, steps
        self.message_he = message_he or hebrew(step, reason, message)

    def detail(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "steps": self.steps,
            "certificate_sha256": None,
            "reason": self.reason,
            "message_l10n": {"en": self.message[:300], "he": self.message_he[:300]},
        }


def _step(name: str, ok: bool, detail: str, started: float) -> dict[str, Any]:
    return {
        "step": name,
        "ok": ok,
        "detail": detail,
        "ms": int((time.monotonic() - started) * 1000),
    }


async def run(
    secret: Mapping[str, Any], server: Server, limits: PsrpLimits | None = None
) -> dict[str, Any]:
    """The `200` body, or raises `PsrpTestError`."""
    from netmon.infra.probe import tcp
    from netmon.infra.psrp import client

    lim = limits or PsrpLimits()
    steps: list[dict[str, Any]] = []
    t0 = time.monotonic()
    if not client.installed():
        raise PsrpTestError("connect", "not_installed", "the PSRP library is not installed", steps)
    if str(secret.get("transport") or "https") == "http" and lim.https_only:
        raise PsrpTestError(
            "tls", "https_required",
            "the cmdlet connection must use HTTPS (setting infra_exchange_psrp_https_only)", steps,
        )  # fmt: skip
    t = time.monotonic()
    try:
        await tcp.addresses(server.host, int(secret.get("port") or 443))
    except tcp.ProbeError as exc:
        steps.append(_step("resolve", False, exc.message, t))
        raise PsrpTestError(exc.step, exc.reason, exc.message, steps) from None
    steps.append(_step("resolve", True, server.host, t))
    sess = PsrpSession()
    sess.limits = lim
    sess._secret = dict(secret)  # noqa: SLF001 - the test session is ours
    t = time.monotonic()
    try:
        await sess.open_pass([server])
    except PsrpError as exc:
        err = exc
    except Exception as exc:  # noqa: BLE001 - classified
        err = _psrp_error(exc)
    else:
        err = None
    if err is not None:
        await sess.end_pass()
        failed_at = err.step if err.step in STEPS else "connect"
        for name in ("connect", "tls", "auth", "runspace"):
            if name == failed_at:
                steps.append(_step(name, False, err.message, t))
                break
            steps.append(_step(name, True, "ok", t))
        raise PsrpTestError(failed_at, err.reason, err.message, steps, err.message_he)
    for name in ("connect", "tls", "auth", "runspace"):
        steps.append(_step(name, True, "ok", t))
    t = time.monotonic()
    sess.job_queries = 0  # the check closes the runspace
    try:
        rep = await privileges.check(sess)
    finally:
        await sess.end_pass()
    steps.append(_step("commands", rep.get("state") != "unknown", privileges.step_detail(rep), t))
    return {
        "ok": True,
        "kind": "psrp",
        "server": server.name,
        "ms": int((time.monotonic() - t0) * 1000),
        "steps": steps,
        "privileges": rep,
        "certificate_sha256": None,
        "address_tried": 1,
    }
