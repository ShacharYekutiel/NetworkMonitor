"""[infra-S3] S3-04 `winrm` connection test (api.md § [infra-S3], `POST /api/connection-profiles
[/{id}]/test` kind `winrm`; architecture § IT.8.7). **Collector code** (no database, no runtime:
the API branch reads the settings, refreshes the Kerberos configuration and passes the policy).

Steps `resolve` → `connect` → `tls` (HTTPS only; skipped and ok over HTTP) → `auth` →
`identify` (an authenticated WS-Man `Identify`) → `query` (one `Win32_OperatingSystem`
enumerate: `about`) → `privileges` (`winrm/privileges.check`; `ok` also with `excess`). Reads
only; nothing stored (a test never pins and never accepts).

Returns `(ok, body)`: the 200 body, or the 502 details `{step, steps, certificate_sha256, reason,
message_l10n, message}` with an IT.8.7 reason (`texts.WINRM_REASONS`) or None. `reason_of()` is
the classification of a `WsmanError` the collection status may reuse."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import socket
import ssl
import time
from collections.abc import Mapping
from typing import Any

from netmon.infra import texts
from netmon.infra.collector.interface import CollectFailure, DeviceRef
from netmon.infra.kinds import tlspin
from netmon.infra.winrm import auth, kerberos, privileges, session, wql, wsman
from netmon.util.egress import EgressBlocked, open_checked_connection

log = logging.getLogger("netmon.infra.winrm")

STEPS = ("resolve", "connect", "tls", "auth", "identify", "query", "privileges")
STEP_TIMEOUT_S = 15.0


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


def reason_of(exc: wsman.WsmanError) -> str | None:
    """The IT.8.7 reason of a WS-Man failure (None: none of the listed ones)."""
    if exc.reason and exc.reason in texts.WINRM_REASONS:
        return exc.reason
    if exc.wmi_code == privileges.WMI_ACCESS_DENIED:
        return "wmi_access_denied"
    if exc.code == "AccessDenied":
        return "access_denied"  # WinRM refused the account (not in Remote Management Users)
    if exc.code == "EncodingLimit":
        return "envelope_too_large"
    if exc.status == "auth_failed":
        return "auth_failed"
    if exc.status == "timeout":
        return "timeout"
    msg = exc.message
    if tlspin.PIN_MISMATCH in msg or "SSL" in msg or "CERTIFICATE" in msg.upper():
        return "tls"
    if "Timeout" in msg:
        return "timeout"
    if any(w in msg for w in ("ConnectError", "ConnectTimeout", "EgressBlocked", "Network")):
        return "unreachable"
    return None


def about_of_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """The test's `about` from one `Win32_OperatingSystem` row, in the api.md shape
    `{caption, version, product_type}` (the bind preview's and the privilege report's names).
    Owner finding (Server 2025, 10.0.26100): the test sent the WMI names (`Caption`, `Version`,
    `ProductType`), so the UI read `product_type` as undefined. `ProductType` may come as text
    ("3") or a number; only 1 (workstation), 2 (domain controller), 3 (server) are kept."""
    pt = row.get("ProductType")
    try:
        n = int(str(pt).strip()) if pt is not None and str(pt).strip() else None
    except ValueError:
        n = None
    cap, ver = row.get("Caption"), row.get("Version")
    return {
        "caption": str(cap).strip()[:256] if cap else None,
        "version": str(ver).strip()[:64] if ver else None,
        "product_type": n if n in (1, 2, 3) else None,
    }


async def _peer_certificate(host: str, port: int) -> bytes | None:
    """The server's certificate (DER), read without checking it (for the fingerprint)."""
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
    host: str,
    secret: Mapping[str, Any],
    policy: auth.Policy,
    *,
    protection_on: bool = True,
    port: int | None = None,
    kdc_required_with_sso: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """`policy`: the installation's protections (`infra_winrm_https_only`,
    `infra_ntlm_allowed`); `kdc_required_with_sso`: the composer's verdict for this credential
    (`netmon.kerberos_conf.kdc_required_with_sso`)."""
    from netmon.infra.privileges import state as pstate

    s = dict(secret)
    if port is not None:
        s["port"] = port
    https = str(s.get("transport") or "https") == "https"
    port = int(s.get("port") or (5986 if https else 5985))
    steps: list[dict[str, Any]] = []
    t_all = time.monotonic()
    fp: str | None = None

    def ok(step: str, detail: str, t0: float) -> None:
        steps.append({"step": step, "ok": True, "detail": detail[:300], "ms": _ms(t0)})

    def fail(
        step: str,
        reason: str | None,
        message: str,
        *,
        t0: float | None = None,
        krb: dict[str, Any] | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        """Every step in order: those run, the failing one, the rest "not run" (a refusal
        before any network step leaves the earlier ones "not run" too). [infra-owner §8] `t0`:
        the failing step's start (its `ms`; 0 for a refusal before any network step); `krb`:
        api.md `KerberosFailure` — MIT's own text in the step's detail, its cause's text in
        `message_l10n`; the failure is logged (sanitised)."""
        detail = kerberos.with_gss(message, (krb or {}).get("gss"))  # type: ignore[arg-type]
        done = {x["step"]: x for x in steps}
        done[step] = {
            "step": step, "ok": False, "detail": detail[: 500 if krb else 300],
            "ms": _ms(t0) if t0 is not None else 0,
        }  # fmt: skip
        out = [done.get(x) or {"step": x, "ok": False, "detail": "not run", "ms": 0} for x in STEPS]
        l10n = krb["message_l10n"] if krb else texts.winrm_reason(reason)
        log.warning(
            "WinRM connection test of %s:%s failed at %s (reason %s%s): %s",
            host, port, step, reason,
            f", Kerberos cause {krb['cause']}" if krb else "", detail[:500],
        )  # fmt: skip
        return False, {
            "step": step,
            "steps": out,
            "certificate_sha256": fp,
            "reason": reason,
            "message_l10n": l10n,
            "kerberos": krb,
            "message": f"WinRM test failed at {step}: {detail}"[:500],
        }

    # the credential against the protections and the Kerberos rules (no network yet)
    try:
        auth.plan(s, host, policy, ident="test")
    except auth.AuthRefused as exc:
        step = "resolve" if exc.reason == "ip_address_kerberos" else exc.step
        step = step if step in STEPS else "auth"
        return fail(step, exc.reason if exc.reason in texts.WINRM_REASONS else None, exc.message)
    except kerberos.KerberosError as exc:
        step = "resolve" if exc.reason == "ip_address_kerberos" else "auth"
        return fail(step, exc.reason if exc.reason in texts.WINRM_REASONS else None, exc.message)
    if kdc_required_with_sso:
        return fail(
            "auth",
            "kdc_required_with_sso",
            "SSO Kerberos is on, so no KDC is looked up in DNS: enter the KDC in the credential",
        )
    # resolve
    t0 = time.monotonic()
    try:
        infos = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM),
            STEP_TIMEOUT_S,
        )
    except TimeoutError:
        return fail("resolve", "timeout", "name resolution timed out")
    except OSError as exc:
        return fail("resolve", "unreachable", f"cannot resolve {host}: {type(exc).__name__}")
    ok("resolve", ", ".join(sorted({str(i[4][0]) for i in infos}))[:200], t0)
    # connect
    t0 = time.monotonic()
    try:
        _r, writer = await asyncio.wait_for(open_checked_connection(host, port), STEP_TIMEOUT_S)
        writer.close()
    except TimeoutError:
        return fail("connect", "timeout", "timed out")
    except (OSError, EgressBlocked) as exc:
        return fail("connect", "unreachable", f"{type(exc).__name__}: {exc}"[:200])
    ok("connect", f"{host}:{port}", t0)
    # tls
    t0 = time.monotonic()
    if https:
        try:
            der = await _peer_certificate(host, port)
            fp = hashlib.sha256(der).hexdigest() if der else None
        except (TimeoutError, OSError, ssl.SSLError, EgressBlocked) as exc:
            return fail("tls", "tls", f"TLS handshake failed: {type(exc).__name__}")
        ok("tls", f"sha256 {fp}", t0)
    else:
        ok("tls", "not used (HTTP with message encryption)", t0)
    sess = session.WinrmSession(policy)
    limits = wsman.Limits(timeout_s=STEP_TIMEOUT_S)
    try:
        # auth + identify: the authenticated Identify is the first exchange
        t0 = time.monotonic()
        try:
            await sess.open(DeviceRef(0, host, host), s)
        except CollectFailure as exc:
            return fail("auth", None, str(exc))
        assert sess.client is not None
        try:
            ident = await sess.client.identify(limits)
        except wsman.WsmanError as exc:
            r = reason_of(exc)
            step = "tls" if r == "tls" else "connect" if r in ("unreachable",) else "auth"
            return fail(step, r, exc.message, t0=t0, krb=exc.kerberos)
        ok("auth", sess.mechanism or str(s.get("auth") or ""), t0)
        vendor = " ".join(str(ident.get(k) or "") for k in ("ProductVendor", "ProductVersion"))
        ok("identify", vendor.strip() or "WS-Man", t0)
        # query
        t0 = time.monotonic()
        try:
            rows, _ = await sess.client.enumerate(
                "root/cimv2",
                wql.select("Win32_OperatingSystem", ["Caption", "Version", "ProductType"]),
                limits,
            )
        except wsman.WsmanError as exc:
            return fail("query", reason_of(exc), exc.message)
        about = about_of_row(rows[0] if rows else {})
        ok("query", f"{about['caption'] or ''} {about['version'] or ''}".strip(), t0)
        # privileges
        t0 = time.monotonic()
        try:
            rep = await privileges.check(sess, STEP_TIMEOUT_S)
        except wsman.WsmanError as exc:
            return fail("privileges", reason_of(exc), exc.message)
        ok("privileges", rep["state"], t0)
    finally:
        await sess.close()
    rep.pop("about", None)
    return True, {
        "ok": True,
        "kind": "winrm",
        "host": host,
        "port": port,
        "ms": _ms(t_all),
        "steps": steps,
        "about": about,
        "privileges": {**rep, "blocking": pstate.blocking(rep, None, protection_on)},
        "certificate_sha256": fp,
    }
