"""[infra-F0] F0-08 connection test of an `http_api` credential (api.md `POST
/api/connection-profiles[/{id}]/test`, kind `http_api`): one `GET <path>` over HTTPS (port 443)
on the target, reported in the steps `connect`, `tls`, `auth` like the SSH test. Nothing is
stored. The server certificate's SHA-256 fingerprint is reported (`certificate_sha256`) so the
UI can offer "pin this certificate" for a self-signed server."""

from __future__ import annotations

import asyncio
import hashlib
import ssl
import time
from collections.abc import Mapping
from typing import Any

import httpx

from netmon.api.errors import ApiError
from netmon.infra.kinds import tlspin
from netmon.util.egress import EgressBlocked, open_checked_connection

PORT = 443
STEP_TIMEOUT_S = 10.0


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


def _fail(step: str, detail: str, steps: list[dict[str, Any]], fp: str | None) -> ApiError:
    steps.append({"step": step, "ok": False, "detail": detail[:300], "ms": 0})
    return ApiError(
        502,
        "http_error",
        f"{step}: {detail}"[:500],
        [{"step": step, "steps": steps, "certificate_sha256": fp}],
    )


async def _peer_certificate(host: str, port: int) -> bytes | None:
    """The server's certificate (DER), fetched without checking it (for the fingerprint)."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    reader, writer = await asyncio.wait_for(
        open_checked_connection(host, port, ssl=ctx, server_hostname=host), STEP_TIMEOUT_S
    )
    try:
        obj = writer.get_extra_info("ssl_object")
        return obj.getpeercert(binary_form=True) if obj is not None else None
    finally:
        writer.close()


async def http_api_test(
    host: str, secret: Mapping[str, Any], path: str, port: int | None = None
) -> dict[str, Any]:
    """IT-X16: `port` (1–65535; None = 443) is dialled over HTTPS and echoed in the answer."""
    port = int(port or PORT)
    if not path.startswith("/") or path.startswith("//"):
        path = "/" + path.lstrip("/")
    steps: list[dict[str, Any]] = []
    started = time.monotonic()
    fp: str | None = None
    # connect
    t0 = time.monotonic()
    try:
        _, writer = await asyncio.wait_for(open_checked_connection(host, port), STEP_TIMEOUT_S)
        writer.close()
    except EgressBlocked as exc:
        raise _fail("connect", str(exc), steps, fp) from None
    except (TimeoutError, OSError) as exc:
        raise _fail("connect", f"{type(exc).__name__}: {exc}" or "failed", steps, fp) from None
    steps.append({"step": "connect", "ok": True, "detail": f"{host}:{port}", "ms": _ms(t0)})
    # tls
    t0 = time.monotonic()
    try:
        der = await _peer_certificate(host, port)
        fp = hashlib.sha256(der).hexdigest() if der else None
    except (TimeoutError, OSError, ssl.SSLError, EgressBlocked) as exc:
        raise _fail("tls", f"TLS handshake failed: {type(exc).__name__}", steps, fp) from None
    url = f"https://{host if ':' not in host else f'[{host}]'}:{port}{path}"
    auth: httpx.Auth | None = None
    headers: dict[str, str] = {}
    if secret.get("username") is not None:
        auth = httpx.BasicAuth(str(secret["username"]), str(secret.get("password") or ""))
    elif secret.get("token"):
        headers["Authorization"] = f"Bearer {secret['token']}"
    # the TLS check of the credential (verify + CA, or the pin) without credentials first, so
    # a failing certificate never receives them
    try:
        async with tlspin.client(secret, follow_redirects=False, trust_env=False) as c:
            await c.request("HEAD", url, timeout=STEP_TIMEOUT_S)
    except httpx.ConnectError as exc:
        msg = str(exc) or "certificate check failed"
        if tlspin.PIN_MISMATCH in msg:
            msg = tlspin.PIN_MISMATCH
        elif "CERTIFICATE_VERIFY_FAILED" in msg or "certificate" in msg.lower():
            msg = "the certificate is not trusted (add its CA, or pin this certificate)"
        raise _fail("tls", msg, steps, fp) from None
    except httpx.HTTPError as exc:
        raise _fail("tls", f"{type(exc).__name__}", steps, fp) from None
    steps.append({"step": "tls", "ok": True, "detail": f"sha256 {fp}", "ms": _ms(t0)})
    # auth
    t0 = time.monotonic()
    try:
        async with tlspin.client(
            secret, follow_redirects=False, trust_env=False, auth=auth, headers=headers
        ) as c:
            resp = await c.get(url, timeout=STEP_TIMEOUT_S)
    except httpx.HTTPError as exc:
        raise _fail("auth", f"{type(exc).__name__}", steps, fp) from None
    if resp.status_code in (401, 403):
        detail = (
            f"HTTP {resp.status_code}: authentication failed"
            if auth is not None or headers
            else f"HTTP {resp.status_code}: the server needs credentials"
        )
        raise _fail("auth", detail, steps, fp)
    steps.append({"step": "auth", "ok": True, "detail": f"HTTP {resp.status_code}", "ms": _ms(t0)})
    return {
        "ok": True,
        "kind": "http_api",
        "host": host,
        "port": port,
        "ms": _ms(started),
        "steps": steps,
        "http_status": resp.status_code,
        "certificate_sha256": fp,
    }
