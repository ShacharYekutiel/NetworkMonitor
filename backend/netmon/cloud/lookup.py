"""[1.10] ENI / IP → cloud resource lookup: the interface between the inventory and the flow views.

Contract (agreed with the network lead; docs/dev/aws-inventory-1.10.md § Lookup):
- batch calls; an unknown IP or id is simply absent from the result; never raises for "not found";
- with the feature OFF or no inventory yet, `NullLookup` answers {} everywhere and
  `available()` is False, so flow-only mode works untouched;
- deleted ENIs stay resolvable while their rows are kept (30 days), so older flows keep names;
  `CloudRef.deleted_at` says when the ENI disappeared (None while it exists);
- a private IP can exist in several VPCs / accounts: `resolve_ips` takes an optional scope
  (`vpc_id=` / `account_id=` for the whole batch, or `(ip, vpc_id)` pairs per item); without a
  scope the live ENI wins, then a stable order. Callers resolve by ENI id first when they have it;
- `names` maps resource ids and account ids to the inventory's name;
- no secrets: a CloudRef holds ids, names and addresses only.

`MemoryLookup` is the pure implementation over inventory rows (tests, and the shape the
database-backed lookup over `aws_ip_index` / `aws_resources` must match)."""

from __future__ import annotations

import ipaddress
from collections.abc import Hashable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from netmon.cloud.graph import Res

IpKind = Literal["private", "secondary", "public", "ipv6"]
IpQuery = str | tuple[str, str | None]  # an address, or (address, vpc_id)


@dataclass(frozen=True)
class CloudRef:
    ip: str | None
    eni_id: str | None
    subnet_id: str | None
    vpc_id: str | None
    account_id: str
    region: str
    name: str | None  # instance Name tag, else the ENI's name / description
    owner_kind: str  # netmon.cloud.project.eni_owner kinds
    owner_id: str | None  # i-…, ELB name, Lambda function name, nat-…, vpce-…
    ip_kind: IpKind | None
    deleted_at: datetime | None = None  # set while a deleted ENI is still kept


class Lookup(Protocol):
    def available(self) -> bool: ...

    async def resolve_ips(
        self, ips: Iterable[IpQuery], *, vpc_id: str | None = None, account_id: str | None = None
    ) -> dict[Hashable, CloudRef]: ...

    async def resolve_enis(self, eni_ids: Iterable[str]) -> dict[str, CloudRef]: ...

    async def names(self, ids: Iterable[str]) -> dict[str, str]: ...


class NullLookup:
    """Feature OFF / no inventory: every answer is empty."""

    def available(self) -> bool:
        return False

    async def resolve_ips(
        self, ips: Iterable[IpQuery], *, vpc_id: str | None = None, account_id: str | None = None
    ) -> dict[Hashable, CloudRef]:
        return {}

    async def resolve_enis(self, eni_ids: Iterable[str]) -> dict[str, CloudRef]:
        return {}

    async def names(self, ids: Iterable[str]) -> dict[str, str]:
        return {}


def norm_ip(ip: str) -> str | None:
    """Canonical text of an address (IPv6 compressed); None when it is not an address."""
    try:
        return ipaddress.ip_address(str(ip).strip()).compressed
    except ValueError:
        return None


def ip_entries(rows: Iterable[Res]) -> list[tuple[str, str, IpKind]]:
    """(ip, eni_id, kind) of every ENI row: the rows of `aws_ip_index` for one refresh."""
    out: list[tuple[str, str, IpKind]] = []
    for r in rows:
        if r.type != "eni":
            continue
        for p in r.data.get("private_ips") or []:
            ip = norm_ip(p.get("ip", ""))
            if ip:
                out.append((ip, r.resource_id, "private" if p.get("primary") else "secondary"))
        for pub in r.data.get("public_ips") or []:
            ip = norm_ip(pub)
            if ip:
                out.append((ip, r.resource_id, "public"))
        for v6 in r.data.get("ipv6") or []:
            ip = norm_ip(v6)
            if ip:
                out.append((ip, r.resource_id, "ipv6"))
    return out


class MemoryLookup:
    """Pure lookup over inventory rows (live and, within retention, deleted ones).

    `deleted` maps a deleted ENI's id to its `deleted_at`; `account_names` maps account ids to
    the names typed on the Accounts form."""

    def __init__(
        self,
        rows: Iterable[Res],
        *,
        deleted: Mapping[str, datetime] | None = None,
        account_names: Mapping[str, str] | None = None,
    ):
        self._rows = list(rows)
        self._deleted = dict(deleted or {})
        self._accounts = dict(account_names or {})
        self._eni = {r.resource_id: r for r in self._rows if r.type == "eni"}
        self._inst = {r.resource_id: r for r in self._rows if r.type == "instance"}
        self._by_id = {r.resource_id: r for r in self._rows}
        self._ips: dict[str, list[tuple[str, IpKind]]] = {}
        for ip, eni, kind in ip_entries(self._rows):
            self._ips.setdefault(ip, []).append((eni, kind))
        for lst in self._ips.values():
            lst.sort(key=lambda t: (t[0] in self._deleted, t[0]))

    def available(self) -> bool:
        return bool(self._rows)

    def _ref(self, eni: Res, ip: str | None, kind: IpKind | None) -> CloudRef:
        inst = self._inst.get(eni.data.get("instance_id") or "")
        name = (inst.name if inst and inst.name else None) or eni.name
        return CloudRef(
            ip=ip,
            eni_id=eni.resource_id,
            subnet_id=eni.parent_id,
            vpc_id=eni.vpc_id,
            account_id=eni.account_id,
            region=eni.region,
            name=name,
            owner_kind=str(eni.data.get("owner_kind") or "unknown"),
            owner_id=eni.data.get("owner_id"),
            ip_kind=kind,
            deleted_at=self._deleted.get(eni.resource_id),
        )

    async def resolve_ips(
        self, ips: Iterable[IpQuery], *, vpc_id: str | None = None, account_id: str | None = None
    ) -> dict[Hashable, CloudRef]:
        """Keys of the result are the queries as given (a string, or an (ip, vpc_id) pair)."""
        out: dict[Hashable, CloudRef] = {}
        for q in ips:
            raw, vpc = (q[0], q[1]) if isinstance(q, tuple) else (q, None)
            vpc = vpc or vpc_id
            ip = norm_ip(raw)
            for eni_id, kind in self._ips.get(ip or "", []):
                eni = self._eni[eni_id]
                if vpc and eni.vpc_id != vpc:
                    continue
                if account_id and eni.account_id != account_id:
                    continue
                out[q] = self._ref(eni, ip, kind)
                break
        return out

    async def resolve_enis(self, eni_ids: Iterable[str]) -> dict[str, CloudRef]:
        out: dict[str, CloudRef] = {}
        for e in eni_ids:
            r = self._eni.get(str(e))
            if r is not None:
                prim = next(
                    (p.get("ip") for p in r.data.get("private_ips") or [] if p.get("primary")), None
                )
                out[str(e)] = self._ref(
                    r, norm_ip(prim) if prim else None, "private" if prim else None
                )
        return out

    async def names(self, ids: Iterable[str]) -> dict[str, str]:
        """Resource ids (vpc-, subnet-, tgw-, i-, eni- …) and 12-digit account ids → name."""
        out: dict[str, str] = {}
        for i in ids:
            key = str(i)
            if key in self._accounts and self._accounts[key]:
                out[key] = self._accounts[key]
                continue
            r = self._by_id.get(key)
            if r is not None and r.name:
                out[key] = r.name
        return out
