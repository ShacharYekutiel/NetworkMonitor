"""[infra-S1] S1-09 `vsphere` connection test (api.md § [infra-S1] Endpoints,
`POST /api/connection-profiles[/{id}]/test`). **Collector code** (no database, no runtime).

Steps `connect` → `tls` → `auth` → `about` → `privileges` on a fresh `VsphereSession` (the
egress guard, the name-bound TLS and the own pin check after the handshake — the credential is
never sent to an unpinned server), then logout. Nothing is stored: a test never pins and never
accepts. `ok` is true also with `state: "excess"` (the connection works; the report says what
would block). Returns `(ok, body)`: the 200 body, or the 502 details `{step, steps,
certificate_sha256, message, message_l10n}` (`message_l10n`: a known cause with its fix, e.g. an
account without permission on the vCenter; else None).
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from netmon.infra import texts
from netmon.infra.collector.interface import CollectFailure, DeviceRef
from netmon.infra.vsphere import privileges

STEPS = ("connect", "tls", "auth", "about", "privileges")
# a failure's step (CollectFailure.step) → the test step it ends at
_STEP_OF = {"connect": "connect", "tls": "tls", "auth": "auth", "about": "about"}


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


async def run(
    host: str,
    secret: Mapping[str, Any],
    *,
    protection_on: bool = True,
    batch: int = privileges.DEFAULT_BATCH,
    session_factory: Any = None,
) -> tuple[bool, dict[str, Any]]:
    from netmon.infra.vsphere.session import VsphereSession

    sess = (session_factory or VsphereSession)()
    steps: list[dict[str, Any]] = []
    t_all = time.monotonic()
    port = int(secret.get("port") or 443)

    def fail(
        step: str, message: str, l10n: Mapping[str, str] | None = None
    ) -> tuple[bool, dict[str, Any]]:
        done = {s["step"] for s in steps}
        steps.append({"step": step, "ok": False, "detail": message, "ms": 0})
        for s in STEPS[STEPS.index(step) + 1 :]:
            if s not in done:
                steps.append({"step": s, "ok": False, "detail": "not run", "ms": 0})
        return False, {
            "step": step,
            "steps": steps,
            "certificate_sha256": getattr(sess, "certificate_sha256", None),
            "message": f"vSphere test failed at {step}: {message}"[:500],
            "message_l10n": dict(l10n) if l10n else None,  # a known cause, with its fix
        }

    t0 = time.monotonic()
    try:
        await sess.open(DeviceRef(0, host, host), dict(secret))
    except CollectFailure as exc:
        step = _STEP_OF.get(exc.step, "connect")
        if exc.error_class == "tls":
            step = "tls"
        for s in STEPS[: STEPS.index(step)]:
            steps.append({"step": s, "ok": True, "detail": "", "ms": 0})
        known = texts.VSPHERE_NO_PERMISSION if exc.error_class == "access_denied" else None
        return fail(step, str(exc), known)
    except Exception as exc:  # noqa: BLE001 - reported, never raised
        return fail("connect", f"{type(exc).__name__}: {exc}")
    opened = _ms(t0)
    about = dict(getattr(sess, "about", None) or {})
    for s, detail in (
        ("connect", f"{getattr(sess, 'address', host)}:{port}"),
        ("tls", "certificate checked"),
        ("auth", "logged in"),
        ("about", " ".join(str(about.get(k) or "") for k in ("fullName",)).strip()),
    ):
        steps.append({"step": s, "ok": True, "detail": detail, "ms": opened if s == "auth" else 0})
    t1 = time.monotonic()
    try:
        rep = await privileges.check(sess, batch)
    except Exception as exc:  # noqa: BLE001
        await sess.close()
        return fail("privileges", f"{type(exc).__name__}: {exc}")
    await sess.close()
    steps.append(
        {
            "step": "privileges",
            "ok": True,
            "detail": rep["state"],
            "ms": _ms(t1),
        }
    )
    return True, {
        "ok": True,
        "kind": "vsphere",
        "host": host,
        "port": port,
        "ms": _ms(t_all),
        "steps": steps,
        "about": about or None,
        "privileges": {**rep, "blocking": privileges.blocking(rep, None, protection_on)},
        "certificate_sha256": getattr(sess, "certificate_sha256", None),
    }
