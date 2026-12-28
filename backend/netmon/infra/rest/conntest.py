"""[infra-S2] S2-04 `storage_api` connection test (api.md § [infra-S2] Endpoints,
`POST /api/connection-profiles[/{id}]/test`). **Collector code** (no database, no runtime).

Steps `connect` → `tls` → `auth` → `about` → `privileges`, GETs only, nothing stored (a test
never pins and never accepts):
- `connect`: a TCP connection through the egress guard.
- `tls`: the server's certificate fingerprint (read without checking it, so the UI can offer a
  pin), then the credential's TLS rules (verify + CA, or the pin) with a GET that carries **no**
  credential — a failing certificate never receives one.
- `auth` / `about`: `GET /api/cluster?fields=name,uuid,version` with the Basic login: 401 →
  `auth_failed`, 403 → `denied`, 404 or a non-JSON answer → `rest_unavailable` (no ONTAP REST:
  below 9.6), JSON without `version.full` → `not_ontap`.
- `privileges`: the ONTAP role check (`ontap_privileges.check`); `ok` is true also with
  `state: "excess"` (the report says what would block).

Returns `(ok, body)`: the 200 body, or the 502 details `{step, steps, certificate_sha256,
reason, message_l10n, message}`. `classify()` is the reason classification the bind preview's
`about_error` reuses (B2, S2-09)."""

from __future__ import annotations

import asyncio
import hashlib
import re
import ssl
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from netmon.infra import texts
from netmon.infra.collector.interface import CollectFailure, DeviceRef
from netmon.infra.kinds import tlspin
from netmon.infra.kinds.http_get import host_for_url
from netmon.infra.kinds.rest_get import RestSession
from netmon.infra.rest import ontap_privileges
from netmon.util.egress import EgressBlocked, open_checked_connection

STEPS = ("connect", "tls", "auth", "about", "privileges")
STEP_TIMEOUT_S = 10.0
ABOUT_PATH = "/api/cluster?fields=name,uuid,version"
REASONS = tuple(texts.STORAGE_REASONS)
_VERSION = re.compile(r"(\d+\.\d+(?:\.\d+)?(?:P\d+)?)")


@dataclass(frozen=True)
class AboutOutcome:
    """What `GET /api/cluster` told: the facts, or the failing step and reason."""

    about: dict[str, Any] | None
    step: str | None = None
    reason: str | None = None
    message: str = ""


def classify(
    status: int | None, body: Any = None, exc: BaseException | None = None
) -> AboutOutcome:
    """The about outcome of one `GET /api/cluster` answer (status + parsed JSON or None), or of
    the exception it raised. Pure; shared with the bind preview's `about_error`."""
    if exc is not None:
        if isinstance(exc, httpx.TimeoutException | TimeoutError):
            return AboutOutcome(None, "connect", "timeout", "timed out")
        msg = str(exc)
        if (
            isinstance(exc, ssl.SSLError)
            or tlspin.PIN_MISMATCH in msg
            or "CERTIFICATE" in msg.upper()
        ):
            return AboutOutcome(None, "tls", "tls", "the certificate check failed")
        if isinstance(exc, EgressBlocked):
            return AboutOutcome(None, "connect", "unreachable", msg[:200])
        return AboutOutcome(None, "connect", "unreachable", f"{type(exc).__name__}")
    if status == 401:
        return AboutOutcome(None, "auth", "auth_failed", "HTTP 401: authentication failed")
    if status == 403:
        return AboutOutcome(
            None, "auth", "denied", "HTTP 403: the account may not read the cluster"
        )
    if status == 404 or (status == 200 and not isinstance(body, Mapping)):
        return AboutOutcome(
            None, "about", "rest_unavailable", "ONTAP REST is available from 9.6 (no /api/cluster)"
        )
    if status != 200 or not isinstance(body, Mapping):
        return AboutOutcome(None, "about", None, f"HTTP {status}")
    full = (
        (body.get("version") or {}).get("full")
        if isinstance(body.get("version"), Mapping)
        else None
    )
    if not full:
        return AboutOutcome(None, "about", "not_ontap", "the cluster document has no ONTAP version")
    m = _VERSION.search(str(full))
    return AboutOutcome(
        {
            "product": "ONTAP",
            "version": m.group(1) if m else str(full)[:64],
            "cluster_name": body.get("name"),
            "cluster_uuid": body.get("uuid"),
        }
    )


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


async def _peer_certificate(host: str, port: int) -> bytes | None:
    """The server's certificate (DER), read without checking it (for the fingerprint); no HTTP
    byte is sent."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    _r, writer = await asyncio.wait_for(
        open_checked_connection(host, port, ssl=ctx, server_hostname=host), STEP_TIMEOUT_S
    )
    try:
        obj = writer.get_extra_info("ssl_object")
        return obj.getpeercert(binary_form=True) if obj is not None else None
    finally:
        writer.close()


async def run(
    host: str, secret: Mapping[str, Any], *, protection_on: bool = True, port: int | None = None
) -> tuple[bool, dict[str, Any]]:
    from netmon.infra.privileges import state as pstate

    port = int(port or secret.get("port") or 443)
    steps: list[dict[str, Any]] = []
    t_all = time.monotonic()
    fp: str | None = None

    def fail(step: str, reason: str | None, message: str) -> tuple[bool, dict[str, Any]]:
        done = {s["step"] for s in steps}
        steps.append({"step": step, "ok": False, "detail": message[:300], "ms": 0})
        for s in STEPS[STEPS.index(step) + 1 :]:
            if s not in done:
                steps.append({"step": s, "ok": False, "detail": "not run", "ms": 0})
        return False, {
            "step": step,
            "steps": steps,
            "certificate_sha256": fp,
            "reason": reason,
            "message_l10n": texts.storage_reason(reason),
            "message": f"Storage API test failed at {step}: {message}"[:500],
        }

    # connect
    t0 = time.monotonic()
    try:
        _r, writer = await asyncio.wait_for(open_checked_connection(host, port), STEP_TIMEOUT_S)
        writer.close()
    except TimeoutError:
        return fail("connect", "timeout", "timed out")
    # [1.10.0] + httpx.HTTPError: a name that does not resolve (was a 500)
    except (OSError, EgressBlocked, httpx.HTTPError) as exc:
        return fail("connect", "unreachable", f"{type(exc).__name__}: {exc}"[:200])
    steps.append({"step": "connect", "ok": True, "detail": f"{host}:{port}", "ms": _ms(t0)})
    # tls: the fingerprint, then the credential's rules without any credential
    t0 = time.monotonic()
    try:
        der = await _peer_certificate(host, port)
        fp = hashlib.sha256(der).hexdigest() if der else None
    except (TimeoutError, OSError, ssl.SSLError, EgressBlocked) as exc:
        return fail("tls", "tls", f"TLS handshake failed: {type(exc).__name__}")
    url = f"https://{host_for_url(host)}:{port}{ABOUT_PATH}"
    try:
        async with tlspin.client(secret, follow_redirects=False, trust_env=False) as c:
            await c.get(url, timeout=STEP_TIMEOUT_S)
    except httpx.TimeoutException:
        return fail("tls", "timeout", "timed out")
    except httpx.HTTPError as exc:
        msg = str(exc)
        text = (
            tlspin.PIN_MISMATCH
            if tlspin.PIN_MISMATCH in msg
            else "the certificate is not trusted (add its CA, or pin this certificate)"
        )
        return fail("tls", "tls", text)
    steps.append({"step": "tls", "ok": True, "detail": f"sha256 {fp}", "ms": _ms(t0)})
    # auth + about
    sess = RestSession()
    t0 = time.monotonic()
    try:
        await sess.open(DeviceRef(0, host, host), {**dict(secret), "port": port})
        try:
            st, body = await ontap_privileges.get_json(sess, ABOUT_PATH, STEP_TIMEOUT_S)
            out = classify(st, body)
        except httpx.HTTPError as exc:
            out = classify(None, exc=exc)
        if out.about is None:
            step = out.step or "about"
            if step == "about":
                steps.append({"step": "auth", "ok": True, "detail": f"HTTP {st}", "ms": _ms(t0)})
            return fail(step, out.reason, out.message)
        steps.append({"step": "auth", "ok": True, "detail": "HTTP 200", "ms": _ms(t0)})
        about = out.about
        steps.append({"step": "about", "ok": True, "detail": f"ONTAP {about['version']}", "ms": 0})
        # privileges
        t1 = time.monotonic()
        try:
            rep = await ontap_privileges.check(sess, STEP_TIMEOUT_S)
        except CollectFailure as exc:
            return fail("privileges", "auth_failed" if exc.error_class == "auth_failed" else None,
                        str(exc))  # fmt: skip
        except httpx.HTTPError as exc:
            return fail("privileges", classify(None, exc=exc).reason, type(exc).__name__)
    except CollectFailure as exc:
        return fail("auth", "auth_failed" if exc.error_class == "auth_failed" else None, str(exc))
    finally:
        await sess.close()
    steps.append({"step": "privileges", "ok": True, "detail": rep["state"], "ms": _ms(t1)})
    return True, {
        "ok": True,
        "kind": "storage_api",
        "host": host,
        "port": port,
        "ms": _ms(t_all),
        "steps": steps,
        "about": about,
        "account": rep.get("account") or {"scope": None, "svm": None},
        "privileges": {**rep, "blocking": pstate.blocking(rep, None, protection_on)},
        "certificate_sha256": fp,
    }
