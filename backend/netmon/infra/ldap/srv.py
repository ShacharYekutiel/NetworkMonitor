"""[infra-S6] S6-01 DNS SRV of a domain's domain controllers (architecture § IT.11.4).

`_ldap._tcp.dc._msdcs.<domain>` asked by our code (dnspython) — the only way a stored `ldap`
secret with a `domain` (instead of `hosts`) finds its servers (NL-1). Each target is then
egress-checked like any host (`connect.check_targets`). The SRV port is the DC's LDAP port: the
credential's own port (or 636 for LDAPS) is used with each target, as AD serves LDAPS on the
same DCs. Collector code: no database."""

from __future__ import annotations

import re
from typing import Any

DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}\.?$"
)
MAX_TARGETS = 4


class SrvNotFound(Exception):  # noqa: N818 - a contract reason (`srv_not_found`)
    pass


def srv_name(domain: str) -> str:
    if not DOMAIN_RE.match(domain):
        raise SrvNotFound("not a DNS domain name")
    return f"_ldap._tcp.dc._msdcs.{domain.rstrip('.')}"


def lookup_sync(domain: str, timeout_s: float, resolver: Any = None) -> list[str]:
    """Target host names by priority, then weight (highest first); at most `MAX_TARGETS`.
    Raises `SrvNotFound`."""
    import dns.exception
    import dns.resolver

    name = srv_name(domain)
    r = resolver or dns.resolver.Resolver()
    try:
        ans = r.resolve(name, "SRV", lifetime=max(1.0, float(timeout_s)))
    except (dns.exception.DNSException, OSError):
        raise SrvNotFound("no domain controller found in DNS") from None
    recs = sorted(ans, key=lambda x: (x.priority, -x.weight))
    out: list[str] = []
    for rec in recs:
        host = str(rec.target).rstrip(".")
        if host and host != "." and host.lower() not in (h.lower() for h in out):
            out.append(host)
    if not out:
        raise SrvNotFound("no domain controller found in DNS")
    return out[:MAX_TARGETS]


async def lookup(domain: str, timeout_s: float) -> list[str]:
    from netmon.infra.ldap.connect import in_thread

    return await in_thread(lookup_sync, domain, timeout_s)
