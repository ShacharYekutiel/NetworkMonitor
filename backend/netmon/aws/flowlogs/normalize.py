"""[1.10.0] part 2: flow-log records → phase-3 flow records (architecture § 15.2.9). Pure.

Exporter = (VPC, action): `cloud_key = aws:<account>:<region>:<vpc>` (or `awsfl:<source>` when
the VPC is unresolved), `ext_key = <cloud_key>:<accept|reject>`. Interface = ENI (a stable
`if_index` per cloud key, allocated by the caller). Direction from `flow-direction` or the ENI's
addresses; a flow between two logged ENIs of one VPC is counted once (the egress record); a
record is spread over the minutes of its `[start, end]` window.

Steps of one batch (the DB steps between them belong to `commit.py`):
`classify` → (exporters) → `remap_unresolved` → `learn_addresses` → (interfaces, addresses) →
`to_flow_records`."""

from __future__ import annotations

import ipaddress
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from netmon.aws.flowlogs.parse import RawRecord
from netmon.flows.records import FlowRecord

LEARN_MIN_RECORDS = 10
LEARN_SHARE = 0.9


@dataclass(frozen=True)
class FlowLogInfo:
    id: str
    resource_id: str
    level: str  # vpc | subnet | eni | other


@dataclass(frozen=True)
class CloudKey:
    cloud_key: str
    account: str | None
    region: str | None
    vpc: str | None  # None = unresolved exporter of the source


@dataclass
class Item:
    rec: RawRecord
    ck: CloudKey
    subnet: str | None
    resolved_by: str | None


@dataclass
class Counters:
    values: Counter[str] = field(default_factory=Counter)

    def add(self, key: str, n: int = 1) -> None:
        if n:
            self.values[key] += n


def exporter_keys(
    account: str | None, region: str | None, vpc: str | None, action: str | None, source_id: int
) -> tuple[str, str]:
    """(cloud_key, ext_key) — data-model "Exporter key vectors"; action `-` → accept."""
    if vpc and account and region:
        ck = f"aws:{account}:{region}:{vpc}"
    else:
        ck = unresolved_key(source_id)
    act = "reject" if action in ("reject", "REJECT") else "accept"
    return ck, f"{ck}:{act}"


def unresolved_key(source_id: int) -> str:
    return f"awsfl:{source_id}"


def resolve_vpc(
    rec: RawRecord,
    flow_logs: dict[str, FlowLogInfo],
    iface_vpc: dict[str, str],
    single: FlowLogInfo | None = None,
) -> tuple[str | None, str | None]:
    """(vpc, resolved_by): the record's `vpc-id` → the flow log's resource when it is a VPC
    → the interface row's VPC (lookup) → (None, None)."""
    if rec.vpc:
        return rec.vpc, "record"
    fl = flow_logs.get(rec.flow_log or "") if rec.flow_log else single
    if fl is not None and fl.level == "vpc" and fl.resource_id.startswith("vpc-"):
        return fl.resource_id, "flow_log"
    if rec.eni and iface_vpc.get(rec.eni):
        return iface_vpc[rec.eni], "lookup"
    return None, None


def resolve_subnet(
    rec: RawRecord,
    flow_logs: dict[str, FlowLogInfo],
    iface_subnet: dict[str, str],
    single: FlowLogInfo | None = None,
) -> str | None:
    if rec.subnet:
        return rec.subnet
    fl = flow_logs.get(rec.flow_log or "") if rec.flow_log else single
    if fl is not None and fl.level == "subnet" and fl.resource_id.startswith("subnet-"):
        return fl.resource_id
    if rec.eni:
        return iface_subnet.get(rec.eni)
    return None


def classify(
    records: Iterable[RawRecord],
    *,
    source_id: int,
    default_account: str | None,
    default_region: str,
    flow_logs: dict[str, FlowLogInfo],
    iface_vpc: dict[str, str] | None = None,
    iface_subnet: dict[str, str] | None = None,
    single: FlowLogInfo | None = None,
) -> list[Item]:
    """Account / region / VPC / subnet of every record (the record's own values first). The
    caller has already filled `rec.account` / `rec.region` / `rec.flow_log` from the S3 key."""
    iface_vpc = iface_vpc or {}
    iface_subnet = iface_subnet or {}
    out = []
    cache: dict[tuple[str | None, str | None, str | None], CloudKey] = {}
    for r in records:
        acct = r.account or default_account
        region = r.region or default_region
        vpc, how = resolve_vpc(r, flow_logs, iface_vpc, single)
        if not (vpc and acct and region):
            vpc, how = None, None
        k = (acct, region, vpc)
        ck = cache.get(k)
        if ck is None:
            key, _ = exporter_keys(acct, region, vpc, None, source_id)
            ck = cache[k] = CloudKey(key, acct, region, vpc)
        out.append(Item(r, ck, resolve_subnet(r, flow_logs, iface_subnet, single), how))
    return out


def remap_unresolved(items: list[Item], allowed: set[str], source_id: int) -> int:
    """Items of cloud keys over the VPC cap move to the source's unresolved exporters; returns
    how many records moved (`vpc_limit`)."""
    unresolved = CloudKey(unresolved_key(source_id), None, None, None)
    n = 0
    for it in items:
        if it.ck.vpc is not None and it.ck.cloud_key not in allowed:
            it.ck = unresolved
            n += 1
    return n


def learn_addresses(
    pairs: dict[Any, list[tuple[str, str]]],
    min_records: int = LEARN_MIN_RECORDS,
    share: float = LEARN_SHARE,
) -> dict[Any, set[str]]:
    """`{eni key: [(srcaddr, dstaddr)]}` → `{eni key: {address}}`: an address that appears in
    ≥ `share` of ≥ `min_records` records of the ENI (as source or destination) is its own."""
    out: dict[Any, set[str]] = {}
    for key, rows in pairs.items():
        n = len(rows)
        if n < min_records:
            continue
        cnt: Counter[str] = Counter()
        for s, d in rows:
            cnt[s] += 1
            if d != s:
                cnt[d] += 1
        found = {ip for ip, c in cnt.items() if c >= share * n}
        if found:
            out[key] = found
    return out


def eni_pairs(items: list[Item]) -> dict[tuple[str, str], list[tuple[str, str]]]:
    out: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for it in items:
        if it.rec.eni:
            out.setdefault((it.ck.cloud_key, it.rec.eni), []).append((it.rec.src, it.rec.dst))
    return out


def direction(rec: RawRecord, own: set[str] | frozenset[str]) -> str | None:
    """`egress` | `ingress` | None (unknown) of a record captured at its ENI."""
    if rec.flow_dir:
        return rec.flow_dir
    if rec.src in own:
        return "egress"
    if rec.dst in own:
        return "ingress"
    return None


def is_twin(rec: RawRecord, d: str, addr_owner: dict[str, str]) -> bool:
    """An ingress ACCEPT record whose source is a known address of another ENI of the same
    VPC: its egress twin is counted instead. A REJECT is never a twin."""
    if d != "ingress" or rec.action == "reject":
        return False
    owner = addr_owner.get(rec.src)
    return owner is not None and owner != rec.eni


def spread_minutes(
    start: int, end: int, nbytes: int, packets: int
) -> list[tuple[int, int, int, int]]:
    """[(minute, bytes, packets, flows)]: the record spread over the minutes of `[start, end]`
    in proportion to its seconds in each minute (floor; remainders to the last minute);
    `flows = 1` in the minute containing `start`."""
    m0 = start - start % 60
    if end <= start:
        return [(m0, nbytes, packets, 1)]
    dur = end - start
    out: list[list[int]] = []
    m = m0
    while m < end:
        seg = min(m + 60, end) - max(m, start)
        out.append([m, nbytes * seg // dur, packets * seg // dur, 0])
        m += 60
    out[0][3] = 1
    out[-1][1] += nbytes - sum(x[1] for x in out)
    out[-1][2] += packets - sum(x[2] for x in out)
    return [(a, b, c, d) for a, b, c, d in out]


_PACK: dict[str, bytes] = {}


def packed(ip: str) -> bytes:
    b = _PACK.get(ip)
    if b is None:
        b = ipaddress.ip_address(ip).packed
        if len(_PACK) > 100_000:
            _PACK.clear()
        _PACK[ip] = b
    return b


@dataclass
class Result:
    # ext_key -> minute -> records
    records: dict[str, dict[int, list[FlowRecord]]] = field(default_factory=dict)
    counters: Counter[str] = field(default_factory=Counter)
    newest_end: int | None = None
    minutes: set[int] = field(default_factory=set)
    # [1.10.0 search] indices into `items` the aggregates counted (only with `want_counted`):
    # the record store's `counted` flag, so the two can never disagree
    counted_ids: set[int] = field(default_factory=set)


def to_flow_records(
    items: list[Item],
    *,
    if_index: dict[tuple[str, str], int],
    addresses: dict[str, dict[str, str]],
    min_minute: int | None = None,
    want_counted: bool = False,
) -> Result:
    """`if_index[(cloud_key, eni)]` (0 / missing = no interface), `addresses[cloud_key]` =
    `{ip: eni}` of the VPC. Minutes before `min_minute` are not stored (`too_old`).
    `want_counted`: fill `Result.counted_ids` (not twin-skipped and not `too_old`)."""
    res = Result()
    own: dict[tuple[str, str], set[str]] = {}
    for ck, amap in addresses.items():
        for ip, eni in amap.items():
            own.setdefault((ck, eni), set()).add(ip)
    empty: frozenset[str] = frozenset()
    c = res.counters
    for idx, it in enumerate(items):
        r = it.rec
        ck = it.ck.cloud_key
        if res.newest_end is None or r.end > res.newest_end:
            res.newest_end = r.end
        if r.action is None:
            c["action_unknown"] += 1
        if r.invalid_ids:
            c["invalid_id"] += r.invalid_ids
        amap = addresses.get(ck) or {}
        x = r.eni
        d = direction(r, own.get((ck, x), empty) if x else empty)
        if d is None:
            c["direction_unknown"] += 1
            d = "egress"
        if is_twin(r, d, amap):
            c["twin_skipped"] += 1
            continue
        xi = if_index.get((ck, x), 0) if x else 0
        if d == "egress":
            peer = amap.get(r.dst)
            in_if, out_if = xi, (if_index.get((ck, peer), 0) if peer else 0)
        else:
            peer = amap.get(r.src)
            in_if, out_if = (if_index.get((ck, peer), 0) if peer else 0), xi
        ext = f"{ck}:{'reject' if r.action == 'reject' else 'accept'}"
        src = packed(r.pkt_src or r.src)
        dst = packed(r.pkt_dst or r.dst)
        per = res.records.setdefault(ext, {})
        dropped = False
        for minute, b, p, f in spread_minutes(r.start, r.end, r.nbytes, r.packets):
            if min_minute is not None and minute < min_minute:
                dropped = True
                continue
            fr = FlowRecord(src, dst, r.sport, r.dport, r.proto, b, p, in_if, out_if, 1)
            fr.flows = f
            per.setdefault(minute, []).append(fr)
            res.minutes.add(minute)
        if dropped:
            c["too_old"] += 1
        elif want_counted:
            res.counted_ids.add(idx)
    return res
