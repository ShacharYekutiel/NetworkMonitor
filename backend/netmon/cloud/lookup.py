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
- [1.10.0 search] (additive, the network line's flow search, architecture § 15.2.27):
  `find(kinds, prefix, limit)` (autocomplete: a case-insensitive prefix of the name or the id),
  `by_name(kind, name)` (every resource of that kind whose name equals `name` case-insensitively;
  the caller prefers exact-case matches) and `enis_of(instance_ids)`; they answer `NamedRef`
  objects. `NullLookup` answers `[]` / `{}`.

`MemoryLookup` is the pure implementation over inventory rows (tests, and the shape the
database-backed lookup over the inventory rows of `cloud_addresses` / `cloud_resources` must
match)."""

from __future__ import annotations

import ipaddress
from collections.abc import Hashable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal, Protocol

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


NamedKind = Literal["instance", "eni", "subnet", "vpc", "account"]
NAMED_KINDS: tuple[str, ...] = ("instance", "eni", "subnet", "vpc", "account")


@dataclass(frozen=True)
class NamedRef:
    """[1.10.0 search] A named resource for the flow search (ids, names, addresses only)."""

    kind: str  # instance | eni | subnet | vpc | account
    id: str
    name: str | None
    account_id: str | None
    region: str | None
    vpc_id: str | None
    subnet_id: str | None
    detail: str | None  # e.g. "10.0.1.10 · subnet web-a · eu-west-1"

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "id": self.id,
            "name": self.name,
            "account_id": self.account_id,
            "region": self.region,
            "vpc_id": self.vpc_id,
            "subnet_id": self.subnet_id,
            "detail": self.detail,
        }


class Lookup(Protocol):
    def available(self) -> bool: ...

    async def resolve_ips(
        self, ips: Iterable[IpQuery], *, vpc_id: str | None = None, account_id: str | None = None
    ) -> dict[Hashable, CloudRef]: ...

    async def resolve_enis(self, eni_ids: Iterable[str]) -> dict[str, CloudRef]: ...

    async def names(self, ids: Iterable[str]) -> dict[str, str]: ...

    async def find(
        self, kinds: Iterable[str], prefix: str, limit: int
    ) -> list[NamedRef]: ...  # [1.10.0 search]

    async def by_name(self, kind: str, name: str) -> list[NamedRef]: ...  # [1.10.0 search]

    async def enis_of(
        self, instance_ids: Iterable[str]
    ) -> dict[str, list[str]]: ...  # [1.10.0 search]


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

    async def find(self, kinds: Iterable[str], prefix: str, limit: int) -> list[NamedRef]:
        return []

    async def by_name(self, kind: str, name: str) -> list[NamedRef]:
        return []

    async def enis_of(self, instance_ids: Iterable[str]) -> dict[str, list[str]]:
        return {}


def norm_ip(ip: str) -> str | None:
    """Canonical text of an address (IPv6 compressed); None when it is not an address."""
    try:
        return ipaddress.ip_address(str(ip).strip()).compressed
    except ValueError:
        return None


def ip_entries(rows: Iterable[Res]) -> list[tuple[str, str, IpKind]]:
    """(ip, eni_id, kind) of every ENI row: the inventory rows of `cloud_addresses` for one
    refresh."""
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

    def label(self, eni: Res, *, instance: bool = True) -> str | None:
        """The name an ENI is shown by: its instance's name; else ([1.11 cloud fixes] E) the
        name of the resource that owns it (a NAT gateway, a VPC endpoint, a transit gateway …
        in the inventory) when the ENI has no Name tag of its own (its stored name is then AWS's
        description, e.g. "Interface for NAT Gateway nat-…"); else the ENI's own name.
        `instance=False` (`names`): an instance's ENI keeps its own name (the instance is named
        on its own)."""
        inst = self._inst.get(eni.data.get("instance_id") or "") if instance else None
        if inst is not None and inst.name:
            return inst.name
        owner = (
            self._by_id.get(str(eni.data.get("owner_id") or ""))
            if eni.data.get("owner_kind") != "ec2_instance"  # an instance: by `instance_id` above
            else None
        )
        own_tag = eni.name is not None and eni.name != eni.data.get("description")
        if owner is not None and owner is not eni and owner.name and not own_tag:
            return owner.name
        return eni.name

    def _ref(self, eni: Res, ip: str | None, kind: IpKind | None) -> CloudRef:
        name = self.label(eni)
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
            name = (
                self.label(r, instance=False)
                if r is not None and r.type == "eni"
                else (r.name if r is not None else None)
            )
            if name:
                out[key] = name
        return out

    # ------------------------------------------------------------ [1.10.0 search] named refs
    def _named(self, r: Res) -> NamedRef:
        """A resource row as a NamedRef with its one-line detail."""
        d = r.data or {}
        sub = self._by_id.get(r.parent_id or "") if r.type in ("instance", "eni") else None
        vpc = self._by_id.get(r.vpc_id or "")
        detail_parts: list[str] = []
        if r.type == "instance":
            ips = [str(x) for x in d.get("private_ips") or [] if x]
            detail_parts += ips[:1]
        elif r.type == "eni":
            prim = next((p.get("ip") for p in d.get("private_ips") or [] if p.get("primary")), None)
            detail_parts += [str(prim)] if prim else []
        elif r.type in ("subnet", "vpc"):
            cidr = d.get("cidr") or next(iter(d.get("cidrs") or []), None)
            detail_parts += [str(cidr)] if cidr else []
        if sub is not None:
            detail_parts.append(f"subnet {sub.name or sub.resource_id}")
        if r.type == "subnet" and vpc is not None:
            detail_parts.append(f"vpc {vpc.name or vpc.resource_id}")
        elif r.type == "subnet" and r.vpc_id:
            detail_parts.append(f"vpc {r.vpc_id}")
        detail_parts.append(r.region)
        return NamedRef(
            kind=r.type,
            id=r.resource_id,
            name=r.name,
            account_id=r.account_id,
            region=r.region,
            vpc_id=r.vpc_id,
            subnet_id=r.parent_id
            if r.type in ("instance", "eni")
            else (r.resource_id if r.type == "subnet" else None),
            detail=" · ".join(p for p in detail_parts if p) or None,
        )

    def _account_refs(self) -> list[NamedRef]:
        ids = sorted(set(self._accounts) | {r.account_id for r in self._rows})
        return [
            NamedRef("account", a, self._accounts.get(a) or None, a, None, None, None, None)
            for a in ids
        ]

    def _refs(self, kinds: Iterable[str]) -> list[tuple[NamedRef, bool]]:
        """(ref, deleted) of the rows of `kinds` (accounts: never deleted)."""
        want = {k for k in kinds if k in NAMED_KINDS}
        out: list[tuple[NamedRef, bool]] = []
        for r in self._rows:
            if r.type in want and r.type != "account":
                out.append((self._named(r), r.resource_id in self._deleted))
        if "account" in want:
            out += [(a, False) for a in self._account_refs()]
        return out

    async def find(self, kinds: Iterable[str], prefix: str, limit: int) -> list[NamedRef]:
        """Name or id starting with `prefix` (case-insensitive); name matches first, live
        before deleted, then by name / id."""
        p = str(prefix).lower()
        hits: list[tuple[int, bool, str, NamedRef]] = []
        for ref, deleted in self._refs(kinds):
            by_name = bool(ref.name) and str(ref.name).lower().startswith(p)
            if not by_name and not ref.id.lower().startswith(p):
                continue
            hits.append((0 if by_name else 1, deleted, (ref.name or ref.id).lower(), ref))
        hits.sort(key=lambda h: (h[0], h[1], h[2], h[3].kind, h[3].id))
        return [h[3] for h in hits[: max(0, int(limit))]]

    async def by_name(self, kind: str, name: str) -> list[NamedRef]:
        """Every resource of `kind` named `name` case-insensitively (live first)."""
        want = str(name).lower()
        hits = [
            (deleted, ref.id, ref)
            for ref, deleted in self._refs([kind])
            if ref.name is not None and str(ref.name).lower() == want
        ]
        hits.sort(key=lambda h: (h[0], h[1]))
        return [h[2] for h in hits]

    async def enis_of(self, instance_ids: Iterable[str]) -> dict[str, list[str]]:
        """Instance → its ENI ids (the instance row's `eni_ids` ∪ ENIs naming the instance).

        Deleted ENIs (still kept within the inventory retention) are included ON PURPOSE: an
        instance's old ENI still matches that instance's past flows in the flow search. Do not
        filter them out."""
        out: dict[str, list[str]] = {}
        for i in {str(x) for x in instance_ids}:
            enis = (
                set(str(e) for e in (self._inst.get(i).data.get("eni_ids") or []))
                if (i in self._inst)
                else set()
            )
            enis |= {e.resource_id for e in self._eni.values() if e.data.get("instance_id") == i}
            if enis:
                out[i] = sorted(enis)
        return out


# ---------------------------------------------------------------- the runtime's lookup
_RES_COLS = (  # [1.11 stage I] the generic columns read under the provider's (AWS) names
    "id, account_id, location AS region, type, resource_id, parent_id, network AS vpc_id, name, "
    "state, data, deleted_at"
)


def _res(row: Any) -> tuple[Res, datetime | None]:
    m = row._mapping
    data = m["data"] if isinstance(m["data"], dict) else {}
    r = Res(
        int(m["id"]),
        str(m["account_id"]).strip(),
        str(m["region"]),
        str(m["type"]),
        str(m["resource_id"]),
        m["parent_id"],
        m["vpc_id"],
        m["name"],
        m["state"],
        data,
    )
    return r, m["deleted_at"]


class DbLookup:
    """The lookup over the stored inventory (`cloud_addresses`, `cloud_resources`,
    `cloud_accounts`):
    per call, one batch read of the rows it needs, then MemoryLookup's rules on them, so the
    two never differ. While the feature is OFF every answer is empty (checked per call: one
    instance can be kept)."""

    def __init__(self, rt: Any) -> None:
        self.rt = rt

    def available(self) -> bool:
        features = getattr(self.rt, "features", None)
        return bool(features is not None and features.enabled("cloud_inventory"))

    async def _memory(
        self, session: Any, eni_ids: Iterable[str], other_ids: Iterable[str] = ()
    ) -> MemoryLookup:
        from sqlalchemy import text

        enis = sorted({str(e) for e in eni_ids})
        rows = (
            await session.execute(
                text(
                    f"SELECT {_RES_COLS} FROM cloud_resources WHERE type = 'eni' "
                    "AND resource_id = ANY(:e)"
                ),
                {"e": enis},
            )
        ).all()
        parsed = [_res(r) for r in rows]
        inst = sorted(
            {str(r.data.get("instance_id")) for r, _ in parsed if r.data.get("instance_id")}
            | _owner_ids(r for r, _ in parsed)
        )
        more = sorted(set(inst) | {str(i) for i in other_ids})
        if more:
            extra = (
                await session.execute(
                    text(
                        f"SELECT {_RES_COLS} FROM cloud_resources WHERE resource_id = ANY(:i) "
                        "AND type <> 'eni'"
                    ),
                    {"i": more},
                )
            ).all()
            parsed += [_res(r) for r in extra]
        deleted = {r.resource_id: d for r, d in parsed if d is not None and r.type == "eni"}
        return MemoryLookup([r for r, _ in parsed], deleted=deleted)

    async def resolve_ips(
        self, ips: Iterable[IpQuery], *, vpc_id: str | None = None, account_id: str | None = None
    ) -> dict[Hashable, CloudRef]:
        if not self.available():
            return {}
        from sqlalchemy import text

        queries = list(ips)
        addrs = sorted(
            {a for a in (norm_ip(q[0] if isinstance(q, tuple) else q) for q in queries) if a}
        )
        if not addrs:
            return {}
        async with self.rt.sessionmaker() as session:
            enis = (
                (
                    await session.execute(
                        text(
                            "SELECT DISTINCT interface_id FROM cloud_addresses WHERE origin = "
                            "'inventory' AND host(ip) = ANY(:a)"
                        ),
                        {"a": addrs},
                    )
                )
                .scalars()
                .all()
            )
            mem = await self._memory(session, enis)
        return await mem.resolve_ips(queries, vpc_id=vpc_id, account_id=account_id)

    async def resolve_enis(self, eni_ids: Iterable[str]) -> dict[str, CloudRef]:
        if not self.available():
            return {}
        ids = [str(e) for e in eni_ids]
        if not ids:
            return {}
        async with self.rt.sessionmaker() as session:
            mem = await self._memory(session, ids)
        return await mem.resolve_enis(ids)

    async def names(self, ids: Iterable[str]) -> dict[str, str]:
        if not self.available():
            return {}
        from sqlalchemy import text

        keys = sorted({str(i) for i in ids})
        if not keys:
            return {}
        async with self.rt.sessionmaker() as session:
            accts = {
                str(a).strip(): str(n)
                for a, n in (
                    await session.execute(
                        text(
                            "SELECT account_id, name FROM cloud_accounts WHERE account_id = ANY(:k)"
                        ),
                        {"k": keys},
                    )
                ).all()
            }
            rows = (
                await session.execute(
                    text(f"SELECT {_RES_COLS} FROM cloud_resources WHERE resource_id = ANY(:k)"),
                    {"k": keys},
                )
            ).all()
            parsed = [_res(r)[0] for r in rows]
            owners = sorted(_owner_ids(parsed) - set(keys))
            if owners:  # [1.11 cloud fixes] E: an ENI's owning resource names it
                parsed += [
                    _res(r)[0]
                    for r in (
                        await session.execute(
                            text(
                                f"SELECT {_RES_COLS} FROM cloud_resources "
                                "WHERE resource_id = ANY(:k) AND type <> 'eni'"
                            ),
                            {"k": owners},
                        )
                    ).all()
                ]
        mem = MemoryLookup(parsed, account_names=accts)
        return await mem.names(keys)

    # ------------------------------------------------------------ [1.10.0 search]
    _TYPES = ("instance", "eni", "subnet", "vpc")

    async def _named_mem(self, session: Any, where: str, params: dict[str, Any]) -> MemoryLookup:
        """The rows of `where` (+ their subnets / VPCs for the details) as a MemoryLookup;
        `cidrs` is copied into `data` for the details."""
        from sqlalchemy import text

        cols = _RES_COLS + ", cidrs"
        rows = (
            await session.execute(
                text(f"SELECT {cols} FROM cloud_resources WHERE {where}"),  # noqa: S608
                params,
            )
        ).all()
        parsed = []
        for row in rows:
            r, d = _res(row)
            cidrs = [str(c) for c in (row._mapping["cidrs"] or [])]
            parsed.append((replace(r, data={**r.data, "cidrs": cidrs}), d))
        parents = sorted(
            {x for r, _ in parsed for x in (r.parent_id, r.vpc_id) if x}
            - {r.resource_id for r, _ in parsed}
        )
        if parents:
            for row in (
                await session.execute(
                    text(
                        f"SELECT {cols} FROM cloud_resources WHERE resource_id = ANY(:p) "
                        "AND type IN ('subnet', 'vpc')"
                    ),
                    {"p": parents},
                )
            ).all():
                parsed.append(_res(row))
        deleted = {r.resource_id: d for r, d in parsed if d is not None}
        accts = {
            str(a).strip(): str(n)
            for a, n in (
                await session.execute(text("SELECT account_id, name FROM cloud_accounts"))
            ).all()
        }
        return MemoryLookup([r for r, _ in parsed], deleted=deleted, account_names=accts)

    @staticmethod
    def _like(prefix: str) -> str:
        return (
            str(prefix).lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        )

    async def find(self, kinds: Iterable[str], prefix: str, limit: int) -> list[NamedRef]:
        if not self.available():
            return []
        want = sorted({k for k in kinds if k in NAMED_KINDS})
        types = [k for k in want if k in self._TYPES]
        lim = max(0, int(limit))
        async with self.rt.sessionmaker() as session:
            mem = await self._named_mem(
                session,
                "type = ANY(:t) AND (lower(coalesce(name, '')) LIKE :p ESCAPE '\\' OR "
                "lower(resource_id) LIKE :p ESCAPE '\\') ORDER BY deleted_at NULLS FIRST, "
                "lower(coalesce(name, resource_id)) LIMIT :n",
                {"t": types, "p": self._like(prefix), "n": lim * 4 + 10},
            )
        # accounts: every row of `cloud_accounts` (MemoryLookup's account names)
        return await mem.find(want, prefix, lim)

    async def by_name(self, kind: str, name: str) -> list[NamedRef]:
        if not self.available() or kind not in NAMED_KINDS:
            return []
        async with self.rt.sessionmaker() as session:
            if kind == "account":
                mem = await self._named_mem(session, "FALSE", {})
            else:
                mem = await self._named_mem(
                    session,
                    "type = :t AND lower(name) = lower(:n)",
                    {"t": kind, "n": str(name)},
                )
        return await mem.by_name(kind, name)

    async def enis_of(self, instance_ids: Iterable[str]) -> dict[str, list[str]]:
        """MemoryLookup's rule over the stored rows. Deleted ENIs (`deleted_at` set, still kept)
        are included ON PURPOSE: an instance's old ENI still matches that instance's past flows
        in the flow search. Do not add a `deleted_at IS NULL` condition."""
        if not self.available():
            return {}
        ids = sorted({str(i) for i in instance_ids})
        if not ids:
            return {}
        from sqlalchemy import text

        async with self.rt.sessionmaker() as session:
            rows = (
                await session.execute(
                    text(
                        f"SELECT {_RES_COLS} FROM cloud_resources WHERE (type = 'instance' AND "
                        "resource_id = ANY(:i)) OR (type = 'eni' AND data->>'instance_id' = "
                        "ANY(:i))"
                    ),
                    {"i": ids},
                )
            ).all()
        return await MemoryLookup([_res(r)[0] for r in rows]).enis_of(ids)


def _owner_ids(rows: Iterable[Res]) -> set[str]:
    """The owner ids of the ENIs among `rows` that are not instances (those come by
    `instance_id`): a NAT gateway, an endpoint, a transit gateway …"""
    return {
        str(r.data.get("owner_id"))
        for r in rows
        if r.type == "eni"
        and r.data.get("owner_id")
        and r.data.get("owner_kind") not in (None, "ec2_instance")
    }


def for_runtime(rt: Any) -> Lookup:
    """The lookup the flow views use: NullLookup without a runtime database, else the stored
    inventory's (empty answers while `cloud_inventory` is OFF, checked per call)."""
    if rt is None or getattr(rt, "sessionmaker", None) is None:
        return NullLookup()
    return DbLookup(rt)
