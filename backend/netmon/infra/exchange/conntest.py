"""[infra-S6] S6-03 the `ldap` and `psrp` connection tests (api.md § [infra-S6] Endpoints).

Both receive the plaintext credential the NL-1 gate built (`credentials.device_form` /
`profile_test_form`: a stored secret only with every value that decides where or how it travels
unchanged); nothing here reads the database, stores anything, pins or accepts.

- **`ldap`**: the credential's own DCs (its `hosts`, or the DNS-SRV result of its `domain`; the
  login settings' servers for `source: login_settings`) through `infra/ldap` (egress-checked
  sockets, LDAPS / StartTLS, the TLS policy before the bind, the next address only after a
  failed connect). Steps `resolve` / `connect` / `tls` / `bind` / `read`; `read` is the
  organisation container of the configuration naming context (`no_exchange_org` without one).
  `502 ldap_error` `details[0] = {step, steps, certificate_sha256, reason, message_l10n}`.
- **`psrp`**: the member server the gate allowed; delegated to `infra/psrp/conntest.py`
  (S6-08) — until it exists (or psrpcore is not installed) `502 psrp_error` reason
  `not_installed`, nothing sent.

No answer carries a password, a filter value or a server text with literals (NL-3): reasons are
fixed names and messages are `clip_message`-sanitised."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

LDAP_STEPS = ("resolve", "connect", "tls", "bind", "read")
LDAP_REASONS = (
    "plain_ldap_refused", "login_settings_not_configured", "tls", "bind_failed", "no_exchange_org",
    "srv_not_found", "refused", "unreachable", "timeout",
)  # fmt: skip
ORG_BASE = "CN=Microsoft Exchange,CN=Services"
ORG_CLASS = "msExchOrganizationContainer"
TEST_TIMEOUT_S = 20.0

LDAP_L10N: dict[str, dict[str, str]] = {
    "plain_ldap_refused": {
        "en": "Plain LDAP is not allowed: use LDAPS or StartTLS",
        "he": "LDAP ללא הצפנה אינו מותר: יש להשתמש ב-LDAPS או StartTLS",
    },
    "login_settings_not_configured": {
        "en": "The AD login settings are not usable (LDAPS / StartTLS and a bind account)",
        "he": "הגדרות ההתחברות ל-AD אינן שמישות (LDAPS / StartTLS וחשבון התחברות)",
    },
    "tls": {
        "en": "The directory server's certificate was not accepted",
        "he": "האישור של שרת הספרייה לא התקבל",
    },
    "bind_failed": {
        "en": "The directory refused the user name or password",
        "he": "הספרייה דחתה את שם המשתמש או הסיסמה",
    },
    "no_exchange_org": {
        "en": "No Exchange organisation in the directory's configuration",
        "he": "לא נמצא ארגון Exchange בתצורת הספרייה",
    },
    "srv_not_found": {
        "en": "No domain controller was found in DNS for the domain",
        "he": "לא נמצא בקר תחום ב-DNS עבור התחום",
    },
    "refused": {
        "en": "The connection was refused (or blocked by the outbound rules)",
        "he": "החיבור נדחה (או נחסם על ידי כללי היציאה)",
    },
    "unreachable": {"en": "The directory server cannot be reached", "he": "לא ניתן להגיע לשרת"},
    "timeout": {"en": "The directory server did not answer in time", "he": "השרת לא ענה בזמן"},
}


def _steps_until(failed: str | None, detail: str | None, ms: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for s in LDAP_STEPS:
        if s == failed:
            out.append({"step": s, "ok": False, "detail": detail, "ms": ms})
            break
        out.append({"step": s, "ok": True, "detail": None, "ms": 0})
    return out


def ldap_failure(
    step: str, reason: str, message: str | None, cert: str | None, ms: int
) -> Exception:
    from netmon.api.errors import ApiError
    from netmon.infra.collector.interface import clip_message

    reason = reason if reason in LDAP_REASONS else "unreachable"
    step = step if step in LDAP_STEPS else "connect"
    l10n = LDAP_L10N[reason]
    detail = clip_message(message or "") or l10n["en"]
    return ApiError(
        502,
        "ldap_error",
        f"LDAP test failed at {step}: {reason}",
        [{"step": step, "steps": _steps_until(step, detail, ms), "certificate_sha256": cert,
          "reason": reason, "message_l10n": l10n}],
    )  # fmt: skip


def org_of(entries: list[Mapping[str, Any]]) -> dict[str, str] | None:
    """`{name, guid}` of the first organisation container entry (B1's `value_of` formats the
    GUID); None without one."""
    from netmon.infra.ldap import search as ls

    for e in entries:
        raw = {str(k).casefold(): v for k, v in (e.get("raw") or {}).items()}
        name = raw.get("name") or raw.get("cn")
        guid = raw.get("objectguid")
        if isinstance(name, list):
            name = name[0] if name else None
        if isinstance(guid, list):
            guid = guid[0] if guid else None
        if name is None:
            continue
        return {
            "name": str(ls.value_of("name", name))[:256],
            "guid": str(ls.value_of("objectGUID", guid)) if guid is not None else "",
        }
    return None


async def read_org(bound: Any, timeout_s: float) -> dict[str, str] | None:
    """The organisation container (scope one under `CN=Microsoft Exchange,CN=Services` of the
    configuration naming context; a search only, NL-4). None when absent."""
    from netmon.infra.ldap import connect as lc
    from netmon.infra.ldap import filter as lf
    from netmon.infra.ldap import search as ls

    nc = (bound.naming_contexts or {}).get("configurationNamingContext")
    if not nc:
        return None
    base = f"{ORG_BASE},{nc}"
    filt = lf.build(ORG_CLASS, [])
    out = await lc.in_thread(
        lambda: ls.paged_search(
            bound.conn,
            base,
            "one",
            filt,
            ["name", "objectGUID"],
            page_size=10,
            time_limit=int(timeout_s),
            max_rows=10,
        )  # fmt: skip
    )
    if out.status != "ok":
        return None
    return org_of(out.entries)


async def ldap_test(secret: Mapping[str, Any], timeout_s: float = TEST_TIMEOUT_S) -> dict[str, Any]:
    """The `ldap` connection test (200 shape of api.md); raises `502 ldap_error`."""
    from netmon.infra.ldap import connect as lc
    from netmon.infra.ldap import session as lsess

    t0 = time.monotonic()

    def ms() -> int:
        return int((time.monotonic() - t0) * 1000)

    if not secret:
        raise ldap_failure("bind", "login_settings_not_configured", None, None, ms())
    try:
        bound = await lsess.connect_secret(secret, timeout_s)
    except lc.LdapError as exc:
        raise ldap_failure(
            exc.step, exc.reason, exc.message, exc.certificate_sha256, ms()
        ) from None
    try:
        try:
            org = await read_org(bound, timeout_s)
        except Exception:  # noqa: BLE001 - the server's answer; named, never quoted
            org = None
        if org is None:
            raise ldap_failure("read", "no_exchange_org", None, bound.certificate_sha256, ms())
        total = ms()
        steps = [
            {"step": s, "ok": True, "detail": None, "ms": bound.connect_ms if s == "connect" else 0}
            for s in LDAP_STEPS
        ]
        steps[-1]["detail"] = "the Exchange organisation was read"
        return {
            "ok": True,
            "kind": "ldap",
            "server": bound.target.host,
            "ms": total,
            "steps": steps,
            "org": org,
            "certificate_sha256": bound.certificate_sha256,
            "address_tried": int(bound.tried or 1),
        }
    finally:
        await lc.in_thread(bound.close)


def _not_installed() -> Exception:
    from netmon.api.errors import ApiError

    l10n = {"en": "The management cmdlets client is not installed",
            "he": "רכיב פקודות הניהול אינו מותקן"}  # fmt: skip
    return ApiError(
        502,
        "psrp_error",
        l10n["en"],
        [{"step": "connect", "steps": [], "reason": "not_installed", "certificate_sha256": None,
          "message_l10n": l10n}],
    )  # fmt: skip


async def psrp_test(
    rt: Any, server: Mapping[str, Any], secret: Mapping[str, Any], limits: Mapping[str, Any]
) -> dict[str, Any]:
    """The `psrp` connection test on the member server the NL-1 gate allowed (`server`:
    `{device_id, name, host}`): `infra/psrp/conntest.run` (S6-08). `502 psrp_error` with its
    step and reason; `not_installed` when the PSRP client is absent (nothing sent)."""
    from netmon.api.errors import ApiError

    try:
        from netmon.infra.psrp import conntest as pc
        from netmon.infra.psrp.session import PsrpLimits, Server
    except ImportError:
        raise _not_installed() from None
    lim = PsrpLimits(
        operation_timeout_s=float(limits.get("operation_timeout_s") or 60),
        max_objects=int(limits.get("max_objects") or 5000),
        https_only=bool(limits.get("https_only", True)),
        response_max_bytes=int(limits.get("response_max_bytes") or 4_194_304),
    )
    srv = Server(int(server["device_id"]), str(server["name"]), str(server["host"]))
    try:
        out: dict[str, Any] = await pc.run(dict(secret), srv, lim)
    except pc.PsrpTestError as exc:
        raise ApiError(
            502, "psrp_error", f"PSRP test failed at {exc.step}: {exc.reason}", [exc.detail()]
        ) from None
    return out
