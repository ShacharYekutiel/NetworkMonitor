"""[infra-F0] F0-08 connection test of an `http_api` credential (api.md `POST
/api/connection-profiles[/{id}]/test`, kind `http_api`): one `GET <path>` over HTTPS (port 443)
on the target, reported in the steps `connect`, `tls`, `auth` like the SSH test. Nothing is
stored. The server certificate's SHA-256 fingerprint is reported (`certificate_sha256`) so the
UI can offer "pin this certificate" for a self-signed server. Each step carries `detail_l10n`
({en, he} from `infra.texts.connection_step`, or null for a text the product did not
write) beside its English `detail` (api.md "Server-written texts")."""

from __future__ import annotations

import asyncio
import hashlib
import ssl
import time
from collections.abc import Mapping
from typing import Any

import httpx

from netmon.api.errors import ApiError
from netmon.infra import texts
from netmon.infra.kinds import tlspin
from netmon.util.egress import EgressBlocked, open_checked_connection

PORT = 443
STEP_TIMEOUT_S = 10.0


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


def _step(step: str, ok: bool, detail: str, ms: int, code: str | None, **v: Any) -> dict:
    l10n = texts.connection_step(code, **v) if code else None
    return {"step": step, "ok": ok, "detail": detail[:300], "ms": ms, "detail_l10n": l10n}


def _fail(
    step: str,
    detail: str,
    steps: list[dict[str, Any]],
    fp: str | None,
    code: str | None = None,
    **v: Any,
) -> ApiError:
    steps.append(_step(step, False, detail, 0, code, **v))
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
        raise _fail("connect", str(exc), steps, fp, "connect_blocked") from None
    except TimeoutError as exc:
        detail = f"{type(exc).__name__}: {exc}"
        raise _fail("connect", detail, steps, fp, "connect_timeout") from None
    except OSError as exc:
        code = "connect_refused" if isinstance(exc, ConnectionRefusedError) else "connect_failed"
        raise _fail("connect", f"{type(exc).__name__}: {exc}", steps, fp, code) from None
    except httpx.HTTPError as exc:  # [1.10.0] a name that does not resolve (was a 500)
        raise _fail(
            "connect", f"{type(exc).__name__}: {exc}", steps, fp, "connect_failed"
        ) from None
    steps.append(_step("connect", True, f"{host}:{port}", _ms(t0), "connect_ok"))
    # tls
    t0 = time.monotonic()
    try:
        der = await _peer_certificate(host, port)
        fp = hashlib.sha256(der).hexdigest() if der else None
    except (TimeoutError, OSError, ssl.SSLError, EgressBlocked) as exc:
        detail = f"TLS handshake failed: {type(exc).__name__}"
        raise _fail("tls", detail, steps, fp, "tls_handshake") from None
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
        code = None  # a text the product did not write: no translation
        if tlspin.PIN_MISMATCH in msg:
            msg, code = tlspin.PIN_MISMATCH, "tls_pin"
        elif "CERTIFICATE_VERIFY_FAILED" in msg or "certificate" in msg.lower():
            msg = "the certificate is not trusted (add its CA, or pin this certificate)"
            code = "tls_untrusted"
        raise _fail("tls", msg, steps, fp, code) from None
    except httpx.HTTPError as exc:
        raise _fail("tls", f"{type(exc).__name__}", steps, fp) from None
    steps.append(_step("tls", True, f"sha256 {fp}", _ms(t0), "tls_ok", fp=fp))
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
        sent = auth is not None or bool(headers)
        detail = (
            f"HTTP {resp.status_code}: authentication failed"
            if sent
            else f"HTTP {resp.status_code}: the server needs credentials"
        )
        code = "auth_rejected" if sent else "auth_needed"
        raise _fail("auth", detail, steps, fp, code, status=resp.status_code)
    detail = f"HTTP {resp.status_code}"
    steps.append(_step("auth", True, detail, _ms(t0), "auth_ok", status=resp.status_code))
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
