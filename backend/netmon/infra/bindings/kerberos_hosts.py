"""[infra-S6] The network lead's Kerberos short-name decision, backend half: a non-blocking
warning at bind (dry-run preview and apply) when a Kerberos binding targets a short host name.

Kerberos asks the KDC for `HTTP/<host>` (WinRM, PSRP) or `MSSQLSvc/<host>:<port>` (SQL Server)
with the name as entered (`qualify_shortname = ""` in the product's krb5.conf), so a device
registered as `exch01` asks for `HTTP/exch01`, which a domain KDC does not know: the server's FQDN
is needed. The warning is the code `kerberos_short_hostname` in the answer's `warnings` (api.md
§ [infra-S6]); it never blocks the bind.

A binding is a Kerberos one when one of its sources is
- `winrm` with the device's effective `winrm` credential `auth: kerberos` (the default),
- `db` with the effective `db` credential `auth: kerberos`,
- `psrp` (Kerberos only) with an effective `psrp` credential.
The host checked: the credential's `spn_host` when set (winrm / db), else the device's host (the
queried device: a cluster's seed node); for `psrp` each member server's host (the organisation's
`member_of` servers, where the cmdlets run). Short = no dot and not an IP literal. Reads the
stored plaintext only for `auth` / `spn_host` (never a secret, never logged)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netmon.infra.bindings import resolve
from netmon.infra.winrm.kerberos import is_ip

SHORT_HOST = "kerberos_short_hostname"
KERBEROS_SOURCES = ("winrm", "db", "psrp")


def is_short_name(host: str | None) -> bool:
    """A host name without a dot that is not an IP literal (`exch01`; not `exch01.corp.example`,
    `10.0.0.5`, `::1`, `[fe80::1]`). Empty = no host to judge."""
    h = str(host or "").strip().rstrip(".")
    return bool(h) and "." not in h and not is_ip(h)


def uses_kerberos(source: str, plain: Mapping[str, Any]) -> bool:
    if source == "psrp":
        return True
    if source == "winrm":
        return (plain.get("auth") or "kerberos") == "kerberos"
    return source == "db" and plain.get("auth") == "kerberos"


async def short_host_warnings(session: Any, device: Any, snapshot: Mapping[str, Any]) -> list[str]:
    """`[SHORT_HOST]` when a Kerberos source of `snapshot` targets a short name on `device` (the
    device the queries run on), else `[]`."""
    from netmon.infra import credentials as cr

    for src in resolve.sources(snapshot):
        if src not in KERBEROS_SOURCES:
            continue
        handle = (await cr.resolve_device(session, device, cr.SOURCE_KIND[src])).handle
        plain = await cr.open_handle_plain(session, handle) if handle is not None else None
        if plain is None or not uses_kerberos(src, plain):
            continue
        if src == "psrp":
            hosts = [m.host for m in await cr.psrp_members(session, int(device.id)) if m]
        else:
            hosts = [str(plain.get("spn_host") or "").strip() or device.host]
        if any(is_short_name(h) for h in hosts):
            return [SHORT_HOST]
    return []
