"""[1.10.0] part 2: the cloud scope of the flows query layer (architecture § 15.2.10, api.md
"[4] Flows API: cloud scope").

`scope_of` turns the cloud filters into exporter ids and, for `subnet_id` / `eni_id`, a set of
(exporter, if_index) codes (`exporter_id × 2^32 + if_index`, since if-indexes are per VPC).
With such a set the tops come from `flow_conv_1m` (≤ 24 h, as the phase-3 interface rule) and
series / interface totals from `flow_if_1m`; otherwise the phase-3 functions run unchanged on
the cloud exporter ids. Device and cloud scopes are never mixed in one answer."""

from __future__ import annotations

import ipaddress
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text

from netmon.aws.flowlogs import settings as fls
from netmon.aws.flowlogs import sources as srcs
from netmon.flows import query as fq
from netmon.services.serialize import iso

CODE = 4294967296  # exporter_id * CODE + if_index


# RFC 1918, shared address space (RFC 6598) and IPv6 unique-local: grouped by prefix length;
# everything else (documentation ranges included) is "Internet"
PRIVATE_NETS = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")
)
UNRESOLVED_PREFIX = "unresolved:"  # `vpc_id` / breakdown key of a source's "VPC unknown"


def unresolved_label(source_name: str | None) -> str:
    return f"VPC unknown (source {source_name or '(deleted source)'})"


class ScopeError(ValueError):
    def __init__(self, loc: str, msg: str) -> None:
        super().__init__(msg)
        self.loc = loc
        self.msg = msg


@dataclass
class Scope:
    ids: list[int] = field(default_factory=list)
    codes: list[int] | None = None  # None: no interface restriction
    exporters: dict[int, dict[str, Any]] = field(default_factory=dict)
    source_ids: list[int] | None = None  # sources whose degradation applies (None: all)
    iface: dict[str, Any] | None = None  # the ENI of an `eni_id` filter


async def exporter_rows(
    session: Any, where: str = "TRUE", params: dict[str, Any] | None = None
) -> dict[int, dict[str, Any]]:
    rows = await session.execute(
        text(
            "SELECT id, kind, ext_key, cloud_key, action, account_id, region, vpc_id, source_id, "
            f"last_seen FROM flow_exporters WHERE kind <> 'device' AND {where}"  # noqa: S608
        ),
        params or {},
    )
    return {int(r.id): dict(r._mapping) for r in rows}


async def scope_of(session: Any, f: dict[str, Any]) -> Scope:
    """Filters: `action`, `account_id`, `region`, `vpc_id`, `source_id`, `subnet_id`,
    `eni_id`, `exporter_id` (a cloud exporter: its action wins), `if_index`."""
    where = ["TRUE"]
    p: dict[str, Any] = {}
    sc = Scope()
    if f.get("exporter_id") is not None:
        where.append("id = :eid")
        p["eid"] = int(f["exporter_id"])
    else:
        action = f.get("action") or "accept"
        if action != "all":
            where.append("action = :act")
            p["act"] = action
    vpc = f.get("vpc_id")
    if vpc and str(vpc).startswith(UNRESOLVED_PREFIX):  # a source's "VPC unknown" exporters
        tail = str(vpc)[len(UNRESOLVED_PREFIX) :]
        where.append("kind = 'cloud_unresolved' AND source_id = :usid")
        p["usid"] = int(tail) if tail.isdigit() else -1
        f = {**f, "vpc_id": None}
    for k in ("account_id", "region", "vpc_id"):
        if f.get(k):
            where.append(f"{k} = :{k}")
            p[k] = f[k]
    if f.get("source_id") is not None:
        sid = int(f["source_id"])
        row = await srcs.get_row(session, sid)
        keys = list(((row or {}).get("stats") or {}).get("cloud_keys") or [])
        where.append("((kind = 'cloud_unresolved' AND source_id = :sid) OR cloud_key = ANY(:sck))")
        p.update(sid=sid, sck=keys)
        sc.source_ids = [sid]
    sc.exporters = await exporter_rows(session, " AND ".join(where), p)
    if f.get("exporter_id") is not None and not sc.exporters:
        raise ScopeError("exporter_id", "not a cloud exporter")
    by_ck: dict[str, list[int]] = defaultdict(list)
    for eid, e in sc.exporters.items():
        by_ck[e["cloud_key"]].append(eid)
    sc.ids = sorted(sc.exporters)
    if f.get("subnet_id") or f.get("eni_id") or f.get("if_index") is not None:
        cond, q = [], {}
        if f.get("subnet_id"):
            cond.append("subnet_id = :sub")
            q["sub"] = f["subnet_id"]
        if f.get("eni_id"):
            cond.append("eni_id = :eni")
            q["eni"] = f["eni_id"]
        if f.get("if_index") is not None:
            cond.append("if_index = :ifx")
            q["ifx"] = int(f["if_index"])
        rows = (
            await session.execute(
                text(
                    "SELECT cloud_key, eni_id, if_index FROM cloud_traffic_interfaces WHERE "  # noqa: S608
                    + " AND ".join(cond)
                ),
                q,
            )
        ).all()
        codes = []
        for r in rows:
            for eid in by_ck.get(r.cloud_key, []):
                codes.append(eid * CODE + int(r.if_index))
        sc.codes = sorted(codes)
        sc.ids = sorted({c // CODE for c in codes})
        if f.get("eni_id") and rows:
            r = rows[0]
            eids = by_ck.get(r.cloud_key) or [0]
            sc.iface = {
                "exporter_id": eids[0],
                "if_index": int(r.if_index),
                "name": r.eni_id,
                "eni_id": r.eni_id,
                "speed_bps": None,
            }
    return sc


# ---------------------------------------------------------------- degradation / approximation
def _in_range(hour: str, since: datetime | None, until: datetime | None) -> bool:
    try:
        h = datetime.fromisoformat(hour.replace("Z", "+00:00"))
    except ValueError:
        return False
    from datetime import timedelta

    if since is not None and h + timedelta(hours=1) <= since:
        return False
    return not (until is not None and h >= until)


def degraded(
    rows: list[dict[str, Any]],
    since: datetime | None,
    until: datetime | None,
    source_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        if source_ids is not None and r["id"] not in source_ids:
            continue
        hourly = (r.get("stats") or {}).get("hourly") or {}
        acc: dict[str, list[Any]] = {}
        for hour in sorted(hourly):
            if not _in_range(hour, since, until):
                continue
            for code, n in (hourly[hour] or {}).items():
                if code in srcs.DEGRADING and n:
                    a = acc.setdefault(code, [0, hour])
                    a[0] += int(n)
        for code, (n, first) in sorted(acc.items()):
            out.append(
                {
                    "source_id": r["id"],
                    "source_name": r["name"],
                    "code": code,
                    "count": n,
                    "since": first,
                    "setting": srcs.DEGRADING[code],
                }
            )
        if r.get("enabled") and r.get("health") in ("warning", "error"):
            for reason in r.get("health_reasons") or []:
                if reason == "describe_denied":
                    continue
                setting = reason.split(":", 1)[1] if reason.startswith("limit:") else None
                out.append(
                    {
                        "source_id": r["id"],
                        "source_name": r["name"],
                        "code": reason,
                        "count": None,
                        "since": None,
                        "setting": setting,
                    }
                )
    return out


def approximate(
    rows: list[dict[str, Any]],
    since: datetime | None,
    until: datetime | None,
    source_ids: list[int] | None = None,
) -> bool:
    recs = unknown = 0
    for r in rows:
        if source_ids is not None and r["id"] not in source_ids:
            continue
        for hour, h in ((r.get("stats") or {}).get("hourly") or {}).items():
            if _in_range(hour, since, until):
                recs += int(h.get("records", 0))
                unknown += int(h.get("direction_unknown", 0))
    return bool(recs) and unknown > 0.01 * recs


async def decorate(
    rt: Any, session: Any, out: dict[str, Any], sc: Scope, rng: fq.Range, names_state: str
) -> dict[str, Any]:
    rows = await srcs.list_rows(session)
    out["scope"] = "cloud"
    out["approximate"] = approximate(rows, rng.since, rng.until, sc.source_ids)
    out["names"] = names_state
    out["degraded"] = degraded(rows, rng.since, rng.until, sc.source_ids)
    return out


# ---------------------------------------------------------------- talkers
async def _addr_info(session: Any, cks: list[str], ips: list[str]) -> dict[str, dict[str, Any]]:
    """ip → {eni_id, vpc_id, subnet_id} from the addresses of the scope's cloud keys."""
    if not ips or not cks:
        return {}
    rows = await session.execute(
        text(
            "SELECT host(a.ip) AS ip, a.interface_id AS eni_id, i.vpc_id, i.subnet_id FROM "
            "cloud_addresses a LEFT JOIN cloud_traffic_interfaces i ON i.cloud_key = "
            "a.traffic_key AND i.eni_id = a.interface_id WHERE a.origin <> 'inventory' AND "
            "a.traffic_key = ANY(:ck) AND a.ip = ANY(CAST(:ips AS inet[])) ORDER BY a.last_seen"
        ),
        {"ck": cks, "ips": ips},
    )
    return {r.ip: {"eni_id": r.eni_id, "vpc_id": r.vpc_id, "subnet_id": r.subnet_id} for r in rows}


def _codes_filter(direction: str | None) -> str:
    a = "(exporter_id::bigint * 4294967296 + in_if) = ANY(:codes)"
    b = "(exporter_id::bigint * 4294967296 + out_if) = ANY(:codes)"
    if direction == "in":
        return f" AND {a}"
    if direction == "out":
        return f" AND {b}"
    return f" AND ({a} OR {b})"


def cidr_group(ip: str, cfg: dict[str, Any]) -> tuple[str, str, str]:
    """(key, label, group_kind) of an address for `group=cidr`: the longest named block, else
    the private / unique-local address masked to the setting's prefix, else "Internet"."""
    addr = ipaddress.ip_address(ip)
    best = None
    for b in cfg.get("cloud_traffic_cidr_blocks") or []:
        try:
            net = ipaddress.ip_network(b["cidr"], strict=False)
        except (KeyError, ValueError):
            continue
        if (
            addr.version == net.version
            and addr in net
            and (best is None or net.prefixlen > best[0].prefixlen)
        ):
            best = (net, b.get("name") or str(net))
    if best is not None:
        return str(best[0]), f"{best[1]} ({best[0]})", "named_cidr"
    if any(addr in n for n in PRIVATE_NETS if n.version == addr.version):
        plen = fls.num(
            cfg,
            "cloud_traffic_group_prefix_v4"
            if addr.version == 4
            else "cloud_traffic_group_prefix_v6",
        )
        net = ipaddress.ip_network(f"{addr}/{plen}", strict=False)
        return str(net), str(net), "cidr"
    return "internet", "Internet", "internet"


async def top_talkers(
    rt: Any,
    session: Any,
    rng: fq.Range,
    sc: Scope,
    *,
    mode: str | None,
    now: datetime,
    side: str,
    limit: int,
    direction: str | None,
    group: str,
    cfg: dict[str, Any],
    names: Any,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "ids": sc.ids,
        "s": rng.since,
        "u": rng.until,
        "cut": fq._cut(now),
        "codes": sc.codes or [],
    }
    if sc.codes is not None:
        cols = {"src": ["src_ip"], "dst": ["dst_ip"], "both": ["src_ip", "dst_ip"]}[side]
        rel = (
            "("
            + " UNION ALL ".join(
                f"SELECT {c} AS ip, other, bytes, packets, flows FROM "
                "flow_conv_1m WHERE exporter_id = "
                "ANY(:ids) AND time >= :s AND time < :u" + _codes_filter(direction)
                for c in cols
            )
            + ")"
        )
        flt = ""
        rng = fq.Range(rng.since, rng.until, "minute")
    else:
        rel = fq.relation("host", rng, mode)
        params["dirs"] = ["src", "dst"] if side == "both" else [side]
        flt = (
            " WHERE exporter_id = ANY(:ids) AND time >= :s AND time < :u AND direction = ANY(:dirs)"
        )
    total = int(
        (
            await session.execute(text(f"SELECT coalesce(sum(bytes), 0) FROM {rel} h{flt}"), params)
        ).scalar()
        or 0
    )
    rows = (
        await session.execute(
            text(
                "SELECT host(ip) AS ip, sum(bytes) AS b, sum(packets) AS p, "
                f"sum(flows) AS f FROM {rel} h"
                + (flt + " AND NOT other" if flt else " WHERE NOT other")
                + " GROUP BY ip"
            ),
            params,
        )
    ).all()
    cks = sorted({e["cloud_key"] for e in sc.exporters.values()})
    items = await talker_items(session, rows, cks, group=group, cfg=cfg, names=names, limit=limit)
    return fq._top_out(rng, total, items)


async def talker_items(
    session: Any,
    rows: Any,
    cks: list[str],
    *,
    group: str,
    cfg: dict[str, Any],
    names: Any,
    limit: int,
) -> list[dict[str, Any]]:
    """The talker items of `(ip, b, p, f)` rows: grouped (`ip` / `cidr` / `eni` / `subnet` /
    `vpc`), the top `limit`, with host names and inventory names ([1.10.0 search]: shared by
    the summaries and the records basis)."""
    ips = [r.ip for r in rows]
    ainfo = await _addr_info(session, cks, ips)
    groups: dict[str, dict[str, Any]] = {}
    for r in rows:
        info = ainfo.get(r.ip) or {}
        if group == "ip":
            key, label, kind = r.ip, r.ip, "ip"
        elif group == "cidr":
            key, label, kind = cidr_group(r.ip, cfg)
        else:
            col = {"eni": "eni_id", "subnet": "subnet_id", "vpc": "vpc_id"}[group]
            v = info.get(col)
            key, label, kind = (
                (v, v, group) if v else ("outside", "outside the logged ENIs", "outside")
            )
        g = groups.setdefault(
            key,
            {
                "key": key,
                "label": label,
                "group_kind": kind,
                "bytes": 0,
                "packets": 0,
                "flows": 0,
                "_ip": r.ip if group == "ip" else None,
                "_info": info if group == "ip" else {},
            },
        )
        g["bytes"] += int(r.b)
        g["packets"] += int(r.p)
        g["flows"] += int(r.f)
        if group in ("eni", "subnet", "vpc") and kind != "outside":
            g["_info"] = {
                **info,
                "eni_id": info.get("eni_id") if group == "eni" else None,
                "subnet_id": info.get("subnet_id") if group in ("eni", "subnet") else None,
            }
    top = sorted(groups.values(), key=lambda g: (-g["bytes"], -g["packets"], str(g["key"])))[:limit]
    dns, devices = await fq._names(session, [g["_ip"] for g in top if g["_ip"]])
    nm = await names.names(
        [v for g in top for v in (g["_info"].get("vpc_id"), g["_info"].get("subnet_id")) if v]
    )
    enis = await names.resolve_enis(
        [g["_info"].get("eni_id") for g in top if g["_info"].get("eni_id")]
    )
    items = []
    for g in top:
        info, ip = g["_info"], g["_ip"]
        host = dns.get(ip) if ip else None
        name = None
        if info.get("eni_id") and info["eni_id"] in enis:
            name = getattr(enis[info["eni_id"]], "name", None)
        name = name or nm.get(g["key"]) if g["group_kind"] in ("vpc", "subnet") else name
        items.append(
            {
                "key": g["key"],
                "label": f"{ip} ({host})" if ip and host else g["label"],
                "ip": ip,
                "hostname": host,
                "device_id": devices.get(ip) if ip else None,
                "eni_id": info.get("eni_id"),
                "vpc_id": info.get("vpc_id"),
                "subnet_id": info.get("subnet_id"),
                "name": name,
                "group_kind": g["group_kind"],
                "bytes": g["bytes"],
                "packets": g["packets"],
                "flows": g["flows"],
            }
        )
    return items


# ---------------------------------------------------------------- applications / conversations
async def top_applications(
    session: Any,
    rng: fq.Range,
    sc: Scope,
    *,
    mode: str | None,
    now: datetime,
    limit: int,
    services: Any,
    direction: str | None,
) -> dict[str, Any]:
    if sc.codes is None:
        return await fq.top_applications(
            session, rng, sc.ids, mode=mode, now=now, limit=limit, services=services
        )
    params = {"ids": sc.ids, "s": rng.since, "u": rng.until, "lim": limit, "codes": sc.codes}
    rel = (
        "(SELECT protocol, CASE WHEN other THEN -1 ELSE src_port + dst_port END AS port, bytes, "
        "packets, flows FROM flow_conv_1m WHERE exporter_id = ANY(:ids) AND time >= :s AND "
        "time < :u" + _codes_filter(direction) + ")"
    )
    total = int(
        (
            await session.execute(text(f"SELECT coalesce(sum(bytes), 0) FROM {rel} a"), params)
        ).scalar()
        or 0
    )
    rows = (
        await session.execute(
            text(
                "SELECT protocol, port, sum(bytes) AS b, sum(packets) AS p, "
                f"sum(flows) AS f FROM {rel} a "
                "WHERE port >= 0 GROUP BY protocol, port ORDER BY b DESC, p "
                "DESC, protocol, port LIMIT :lim"
            ),
            params,
        )
    ).all()
    items = [
        {
            "key": services.key(int(r.protocol), int(r.port)),
            "label": services.label(int(r.protocol), int(r.port)),
            "protocol": int(r.protocol),
            "port": int(r.port),
            "app": services.app_name(int(r.protocol), int(r.port)),
            "bytes": int(r.b),
            "packets": int(r.p),
            "flows": int(r.f),
        }
        for r in rows
    ]
    return fq._top_out(fq.Range(rng.since, rng.until, "minute"), total, items)


async def _eni_names(session: Any, sc: Scope) -> dict[tuple[int, int], str]:
    cks = {e["cloud_key"]: eid for eid, e in sc.exporters.items()}
    out: dict[tuple[int, int], str] = {}
    if not cks:
        return out
    rows = await session.execute(
        text(
            "SELECT cloud_key, eni_id, if_index FROM cloud_traffic_interfaces WHERE cloud_key = "
            "ANY(:k)"
        ),
        {"k": sorted(cks)},
    )
    by_ck: dict[str, list[int]] = defaultdict(list)
    for eid, e in sc.exporters.items():
        by_ck[e["cloud_key"]].append(eid)
    for r in rows:
        for eid in by_ck[r.cloud_key]:
            out[(eid, int(r.if_index))] = r.eni_id
    return out


async def top_conversations(
    session: Any,
    rng: fq.Range,
    sc: Scope,
    *,
    limit: int,
    services: Any,
    direction: str | None,
) -> dict[str, Any]:
    params = {"ids": sc.ids, "s": rng.since, "u": rng.until, "lim": limit, "codes": sc.codes or []}
    flt = " WHERE exporter_id = ANY(:ids) AND time >= :s AND time < :u" + (
        _codes_filter(direction) if sc.codes is not None else ""
    )
    total = int(
        (
            await session.execute(
                text(f"SELECT coalesce(sum(bytes), 0) FROM flow_conv_1m{flt}"), params
            )
        ).scalar()
        or 0
    )
    rows = (
        await session.execute(
            text(
                "SELECT exporter_id, in_if, out_if, host(src_ip) AS src, "
                "host(dst_ip) AS dst, protocol, "
                "src_port, dst_port, sum(bytes) AS b, sum(packets) AS p, "
                "sum(flows) AS f FROM flow_conv_1m"
                + flt
                + " AND NOT other GROUP BY exporter_id, in_if, out_if, src_ip, dst_ip, protocol, "
                "src_port, dst_port ORDER BY b DESC, p DESC, src_ip, dst_ip LIMIT :lim"
            ),
            params,
        )
    ).all()
    enis = await _eni_names(session, sc)
    items = []
    for r in rows:
        port = int(r.src_port) or int(r.dst_port)
        svc = (
            services.label(int(r.protocol), port)
            if port or r.protocol not in (6, 17, 132)
            else (__import__("netmon.flows.services", fromlist=["x"]).proto_name(int(r.protocol)))
        )
        items.append(
            {
                # unique per row: the exporter is part of the GROUP BY (two VPCs can share an
                # if_index and a 5-tuple); opaque to the client
                "key": "|".join(
                    str(x)
                    for x in (
                        r.exporter_id,
                        r.in_if,
                        r.out_if,
                        r.src,
                        r.dst,
                        r.protocol,
                        r.src_port,
                        r.dst_port,
                    )
                ),
                "label": f"{r.src} → {r.dst} {svc}",
                "src_ip": r.src,
                "dst_ip": r.dst,
                "src_port": int(r.src_port),
                "dst_port": int(r.dst_port),
                "protocol": int(r.protocol),
                "in_if": int(r.in_if),
                "out_if": int(r.out_if),
                "in_eni": enis.get((int(r.exporter_id), int(r.in_if))) if r.in_if else None,
                "out_eni": enis.get((int(r.exporter_id), int(r.out_if))) if r.out_if else None,
                "bytes": int(r.b),
                "packets": int(r.p),
                "flows": int(r.f),
            }
        )
    return fq._top_out(fq.Range(rng.since, rng.until, "minute"), total, items)


# ---------------------------------------------------------------- interfaces / series
async def interfaces(
    session: Any, rng: fq.Range, sc: Scope, *, mode: str | None, now: datetime
) -> list[dict[str, Any]]:
    rel = fq.relation("if", rng, mode)
    rows = (
        await session.execute(
            text(
                "SELECT exporter_id, if_index, direction, sum(bytes) AS b FROM "
                f"{rel} i WHERE exporter_id "
                "= ANY(:ids) AND time >= :s AND time < :u GROUP BY exporter_id, if_index, direction"
            ),
            {"ids": sc.ids, "s": rng.since, "u": rng.until, "cut": fq._cut(now)},
        )
    ).all()
    enis = await _eni_names(session, sc)
    acc: dict[tuple[int, int], dict[str, int]] = {}
    for r in rows:
        code = int(r.exporter_id) * CODE + int(r.if_index)
        if sc.codes is not None and code not in sc.codes:
            continue
        acc.setdefault((int(r.exporter_id), int(r.if_index)), {"in": 0, "out": 0})[
            str(r.direction)
        ] += int(r.b)
    items = [
        {
            "exporter_id": eid,
            "if_index": idx,
            "name": enis.get((eid, idx)) or f"ifIndex {idx}",
            "eni_id": enis.get((eid, idx)),
            "in_bytes": v["in"],
            "out_bytes": v["out"],
            "speed_bps": None,
        }
        for (eid, idx), v in acc.items()
    ]
    items.sort(key=lambda i: (-(i["in_bytes"] + i["out_bytes"]), i["exporter_id"], i["if_index"]))
    return items


async def series(
    session: Any,
    rng: fq.Range,
    sc: Scope,
    *,
    mode: str | None,
    now: datetime,
    split: str,
    services: Any,
    direction: str | None,
) -> dict[str, Any]:
    if sc.codes is None or split != "none":
        eid = sc.ids[0] if len(sc.ids) == 1 else None
        out = await fq.series(
            session,
            rng,
            sc.ids,
            mode=mode,
            now=now,
            split=split,
            services=services,
            exporter_id=eid,
            if_index=None,
            direction=direction,
        )
        out["interface"] = sc.iface
        return out
    bs = fq.bucket_seconds(rng)
    buckets = fq._buckets(rng, bs)
    rel = fq.relation("if", rng, mode)
    dirs = [direction] if direction else ["in", "out"]
    rows = await session.execute(
        text(
            "SELECT date_bin(make_interval(secs => :bs), time, TIMESTAMPTZ "
            "'2000-01-01') AS b, direction, "
            f"sum(bytes) AS v FROM {rel} i WHERE exporter_id = ANY(:ids) AND time "
            ">= :s AND time < :u AND "
            "(exporter_id::bigint * 4294967296 + if_index) = ANY(:codes) AND "
            "direction = ANY(:dirs) "
            "GROUP BY 1, 2"
        ),
        {
            "ids": sc.ids,
            "s": rng.since,
            "u": rng.until,
            "cut": fq._cut(now),
            "bs": bs,
            "codes": sc.codes,
            "dirs": dirs,
        },
    )
    vals: dict[str, dict[datetime, int]] = {d: {} for d in dirs}
    for r in rows:
        vals[str(r.direction)][r.b] = int(r.v)
    label = {"in": "sent by the ENI", "out": "received by the ENI"}
    return {
        "since": iso(rng.since),
        "until": iso(rng.until),
        "bucket_s": bs,
        "source": rng.source,
        "interface": sc.iface,
        "series": [
            {
                "key": d,
                "label": label[d],
                "direction": d,
                "points": fq._points(buckets, vals[d], bs),
            }
            for d in dirs
        ],
    }


# ---------------------------------------------------------------- breakdown / entities
async def breakdown(
    session: Any,
    rng: fq.Range,
    sc: Scope,
    *,
    by: str,
    limit: int,
    mode: str | None,
    now: datetime,
    names: Any,
) -> dict[str, Any]:
    params = {"ids": sc.ids, "s": rng.since, "u": rng.until, "cut": fq._cut(now)}
    acc: dict[str, dict[str, Any]] = {}
    if by in ("subnet", "eni"):
        rel = fq.relation("if", rng, mode)
        rows = (
            await session.execute(
                text(
                    f"SELECT exporter_id, if_index, direction, sum(bytes) AS b, sum(packets) AS p, "
                    f"sum(flows) AS f FROM {rel} i WHERE exporter_id = ANY(:ids) "
                    "AND time >= :s AND "
                    "time < :u GROUP BY 1, 2, 3"
                ),
                params,
            )
        ).all()
        ifs = {}
        cks = sorted({e["cloud_key"] for e in sc.exporters.values()})
        if cks:
            for r in await session.execute(
                text(
                    "SELECT cloud_key, eni_id, if_index, subnet_id FROM cloud_traffic_interfaces "
                    "WHERE "
                    "cloud_key = ANY(:k)"
                ),
                {"k": cks},
            ):
                ifs[(r.cloud_key, int(r.if_index))] = (r.eni_id, r.subnet_id)
        for r in rows:
            e = sc.exporters.get(int(r.exporter_id))
            if e is None:
                continue
            if sc.codes is not None and int(r.exporter_id) * CODE + int(r.if_index) not in sc.codes:
                continue
            eni, sub = ifs.get((e["cloud_key"], int(r.if_index)), (None, None))
            key = eni if by == "eni" else sub
            if not key:
                continue
            a = acc.setdefault(
                key,
                {
                    "accept_bytes": 0,
                    "reject_bytes": 0,
                    "sent_bytes": 0,
                    "received_bytes": 0,
                    "packets": 0,
                    "flows": 0,
                },
            )
            b = int(r.b)
            a["sent_bytes" if r.direction == "in" else "received_bytes"] += b
            a[f"{e['action']}_bytes"] += b
            a["packets"] += int(r.p)
            a["flows"] += int(r.f)
    else:
        rel = fq.relation("app", rng, mode)
        rows = (
            await session.execute(
                text(
                    "SELECT exporter_id, sum(bytes) AS b, sum(packets) AS p, "
                    f"sum(flows) AS f FROM {rel} a "
                    "WHERE exporter_id = ANY(:ids) AND time >= :s AND time < :u GROUP BY 1"
                ),
                params,
            )
        ).all()
        srcnames = {r["id"]: r["name"] for r in await srcs.list_rows(session)}
        for r in rows:
            e = sc.exporters.get(int(r.exporter_id))
            if e is None:
                continue
            if by == "source":
                key = str(e["source_id"]) if e["kind"] == "cloud_unresolved" else None
                if key is None:
                    continue
            elif by == "vpc":
                key = e["vpc_id"] or f"unresolved:{e['source_id']}"
            else:
                key = (
                    e.get({"account": "account_id", "region": "region", "action": "action"}[by])
                    or "unknown"
                )
            a = acc.setdefault(
                key,
                {
                    "accept_bytes": 0,
                    "reject_bytes": 0,
                    "sent_bytes": None,
                    "received_bytes": None,
                    "packets": 0,
                    "flows": 0,
                },
            )
            a[f"{e['action']}_bytes"] += int(r.b)
            a["packets"] += int(r.p)
            a["flows"] += int(r.f)
        if by == "source":
            for k, a in acc.items():
                a["_label"] = srcnames.get(int(k)) or "(deleted source)"
    return await breakdown_out(session, rng, by=by, acc=acc, limit=limit, names=names)


async def breakdown_out(
    session: Any, rng: fq.Range, *, by: str, acc: dict[str, dict[str, Any]], limit: int, names: Any
) -> dict[str, Any]:
    """The breakdown answer of per-key sums ([1.10.0 search]: shared by the summaries and the
    records basis)."""
    total = sum(a["accept_bytes"] + a["reject_bytes"] for a in acc.values())
    ordered = sorted(
        acc.items(), key=lambda kv: (-(kv[1]["accept_bytes"] + kv[1]["reject_bytes"]), kv[0])
    )
    top, rest = ordered[:limit], ordered[limit:]
    nm = await names.names([k for k, _ in top]) if by in ("vpc", "subnet", "account") else {}
    srcnames = {r["id"]: r["name"] for r in await srcs.list_rows(session)}
    items = []
    for k, a in top:
        tb = a["accept_bytes"] + a["reject_bytes"]
        unresolved = k.startswith("unresolved:")
        usid = int(k.split(":", 1)[1]) if unresolved and k.split(":", 1)[1].isdigit() else None
        if unresolved:
            label = unresolved_label(srcnames.get(usid) if usid is not None else None)
            a.pop("_label", None)
        else:
            label = a.pop("_label", None) or k
        items.append(
            {
                "key": k,
                "label": label,
                "name": label if unresolved else nm.get(k),
                **a,
                "share": round(tb / total, 4) if total else 0.0,
                "unresolved": unresolved,
                "source_id": usid if unresolved else (int(k) if by == "source" else None),
            }
        )
    return {
        "since": iso(rng.since),
        "until": iso(rng.until),
        "source": rng.source,
        "by": by,
        "total_bytes": total,
        "items": items,
        "other": {
            "accept_bytes": sum(a["accept_bytes"] for _, a in rest),
            "reject_bytes": sum(a["reject_bytes"] for _, a in rest),
        },
    }


async def entities(session: Any, kind: str, f: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    q = (f.get("q") or "").lower()
    out: list[dict[str, Any]] = []
    if kind == "source":
        for r in await srcs.list_rows(session):
            if q and q not in r["name"].lower():
                continue
            out.append(
                {
                    "kind": "source",
                    "id": str(r["id"]),
                    "name": r["name"],
                    "account_id": None,
                    "region": r["region"],
                    "vpc_id": None,
                    "subnet_id": None,
                    "last_seen": None,
                    "deleted": False,
                    "unresolved": False,
                    "source_id": r["id"],
                }
            )
        return out[:limit]
    if kind in ("account", "region", "vpc"):
        col = {"account": "account_id", "region": "region", "vpc": "vpc_id"}[kind]
        where, p = [f"{col} IS NOT NULL", "kind = 'cloud_network'"], {}
        for k in ("account_id", "region", "vpc_id"):
            if f.get(k) and k != col:
                where.append(f"{k} = :{k}")
                p[k] = f[k]
        rows = await session.execute(
            text(
                f"SELECT {col} AS id, min(account_id) AS account_id, min(region) AS region, "
                f"min(vpc_id) AS vpc_id, max(last_seen) AS last_seen FROM flow_exporters WHERE "
                f"{' AND '.join(where)} GROUP BY {col} ORDER BY {col}"
            ),
            p,
        )  # noqa: S608
        for r in rows:
            if q and q not in str(r.id).lower():
                continue
            out.append(
                {
                    "kind": kind,
                    "id": str(r.id).strip(),
                    "name": None,
                    "account_id": (r.account_id or "").strip() or None
                    if kind != "region"
                    else None,
                    "region": r.region if kind != "account" else None,
                    "vpc_id": r.vpc_id if kind == "vpc" else None,
                    "subnet_id": None,
                    "last_seen": iso(r.last_seen),
                    "deleted": False,
                    "unresolved": False,
                    "source_id": None,
                }
            )
        if kind == "vpc" and not f.get("account_id") and not f.get("region"):
            # the per-source "VPC unknown" exporters (marker `unresolved`, id `unresolved:<id>`)
            names = {r["id"]: r["name"] for r in await srcs.list_rows(session)}
            urows = await session.execute(
                text(
                    "SELECT source_id, max(last_seen) AS last_seen FROM flow_exporters WHERE "
                    "kind = 'cloud_unresolved' GROUP BY source_id ORDER BY source_id"
                )
            )
            for r in urows:
                label = unresolved_label(names.get(r.source_id))
                if q and q not in label.lower():
                    continue
                out.append(
                    {
                        "kind": "vpc",
                        "id": f"{UNRESOLVED_PREFIX}{r.source_id}",
                        "name": label,
                        "account_id": None,
                        "region": None,
                        "vpc_id": None,
                        "subnet_id": None,
                        "last_seen": iso(r.last_seen),
                        "deleted": r.source_id is None or r.source_id not in names,
                        "unresolved": True,
                        "source_id": r.source_id,
                    }
                )
        return out[:limit]
    col = "subnet_id" if kind == "subnet" else "eni_id"
    where, p = [f"{col} IS NOT NULL"], {}
    for k in ("account_id", "region", "vpc_id", "subnet_id"):
        if f.get(k) and k != col:
            where.append(f"{k} = :{k}")
            p[k] = f[k]
    rows = await session.execute(
        text(
            f"SELECT {col} AS id, min(account_id) AS account_id, min(region) AS region, "
            f"min(vpc_id) AS vpc_id, min(subnet_id) AS subnet_id, max(last_seen) AS last_seen "
            f"FROM cloud_traffic_interfaces WHERE {' AND '.join(where)} GROUP BY {col} ORDER BY "
            f"{col}"
        ),
        p,
    )  # noqa: S608
    for r in rows:
        if q and q not in str(r.id).lower():
            continue
        out.append(
            {
                "kind": kind,
                "id": r.id,
                "name": None,
                "account_id": (r.account_id or "").strip() or None,
                "region": r.region,
                "vpc_id": r.vpc_id,
                "subnet_id": r.subnet_id if kind == "eni" else None,
                "last_seen": iso(r.last_seen),
                "deleted": False,
            }
        )
    return out[:limit]
