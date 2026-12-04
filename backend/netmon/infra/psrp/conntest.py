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

STEPS = ("resolve", "connect", "tls", "auth", "runspace", "commands")


class PsrpTestError(Exception):
    """`502 psrp_error`: `details[0] = {step, steps, certificate_sha256, reason, message_l10n}`."""

    def __init__(self, step: str, reason: str, message: str, steps: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.step, self.reason, self.message, self.steps = step, reason, message, steps

    def detail(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "steps": self.steps,
            "certificate_sha256": None,
            "reason": self.reason,
            "message_l10n": {"en": self.message[:300], "he": self.message[:300]},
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
        raise PsrpTestError(failed_at, err.reason, err.message, steps)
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
