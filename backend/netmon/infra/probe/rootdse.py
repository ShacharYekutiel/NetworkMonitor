"""[infra-S6] S6-02 the `ldap_rootdse` probe (architecture § IT.11.3).

An **anonymous** base search of the RootDSE — no bind, no credential — through the monitoring
LDAP client (`netmon.infra.ldap.connect`: egress-checked at request time and at connect, search
only). `security`: `ldaps`, `starttls` or `none` (plain LDAP is allowed here only because
nothing but the anonymous RootDSE read is sent). The certificate is not required to verify
(nothing secret travels); the `tls_cert` mode is the place to judge it.

Rows: `defaultNamingContext`, `dnsHostName`, `supportedLDAPVersion` (highest), `currentTime`
only. Collector code: no database."""

from __future__ import annotations

from typing import Any

from netmon.infra.ldap import connect as lc
from netmon.infra.probe.tcp import ProbeError

ATTRIBUTES = lc.ROOTDSE_PROBE
SECURITIES = ("ldaps", "starttls", "none")


def _version(v: Any) -> int | None:
    vals = v if isinstance(v, list) else [v]
    nums = [int(x) for x in vals if isinstance(x, str) and x.isdigit()]
    return max(nums) if nums else None


async def probe(host: str, port: int, security: str, timeout: float) -> dict[str, Any]:
    if security not in SECURITIES:
        raise ProbeError("connect", "refused", "unknown LDAP security")
    policy = lc.TlsPolicy(verify=False, anonymous=True)
    try:
        b = await lc.connect([lc.Target(host, port)], security, policy, None, None, timeout)
    except lc.LdapError as exc:
        reason = "unreachable" if exc.reason not in ("refused", "timeout", "tls") else exc.reason
        raise ProbeError(exc.step, reason, exc.message) from None
    try:
        r = b.rootdse
        return {
            "defaultNamingContext": r.get("defaultNamingContext")
            if isinstance(r.get("defaultNamingContext"), str)
            else None,
            "dnsHostName": r.get("dnsHostName") if isinstance(r.get("dnsHostName"), str) else None,
            "supportedLDAPVersion": _version(r.get("supportedLDAPVersion")),
            "currentTime": r.get("currentTime") if isinstance(r.get("currentTime"), str) else None,
        }
    finally:
        await lc.in_thread(b.close)
