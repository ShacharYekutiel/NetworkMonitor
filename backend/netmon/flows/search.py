"""[1.10.0 search, on-prem] Flow search for the device scope (NetFlow v5 / v9, IPFIX, sFlow;
architecture § 15.2.34, api.md "[1.10.0 search] On-prem flows").

The same language, guard and FilterInfo as the AWS scope (`netmon.aws.flowlogs.filterlang`,
`filtersql`, `search.guard`), with the device grammar (`filterlang.DEVICE`) over the data the
flow collector already keeps: the per-minute conversation summaries `flow_conv_1m` (top
`flow_top_conversations` per exporter and minute + one "other" row, the client port collapsed to
0, kept `flow_raw_retention_hours`). No new table (decision (a) of the owner item, recorded in
§ 15.2.34).

[1.11 stage I] One engine, two sources (docs/design-1.11.md §10, H11): this module is the
`source=device` half of `/api/flows/search/*`. While `flow_records_enabled` is ON (default OFF)
the records list and its CSV read the NetFlow raw records `flow_records` inside
`flow_records_retention_hours` (`source: "records"`, nothing unsearchable); OFF, the
conversation summaries exactly as in 1.10.

- Basis rule: no / an empty filter → the existing handlers, byte for byte (the API module never
  calls this module then); `exporter = X` naming exactly one exporter (coarse) → the existing
  handlers with that `exporter_id` plus `filter`; any other filter → the conversation summaries
  inside their retention (`source: "conversations"`, `records_since`, `clipped`, `retention_h`,
  `unsearched_bytes` = the "other" rows' bytes of the window, which no filter can reach).
- Every query runs through `search.guard` (READ ONLY, local statement timeout, the shared
  concurrency limit); SQL is constant text from this module and `filtersql` (schema `DEVICE`,
  alias `c`), values are bind parameters.
- Names come from NetworkMonitor's own inventory: device names (`devices.name`), exporter
  addresses (`flow_exporters`), interface names (`switch_ports.name` / `alias`, the
  `snmp_interface` sensor's `if_name`) and reverse DNS from `dns_cache` (cache only)."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text

from netmon.api.errors import ApiError, validation_error
from netmon.aws.flowlogs import filterlang as fl
from netmon.aws.flowlogs import filterresolve as fr
from netmon.aws.flowlogs import filtersql as fs
from netmon.aws.flowlogs import search as aws_search
from netmon.aws.flowlogs import settings as fls
from netmon.flows import query as fq
from netmon.flows import storage
from netmon.flows.services import PROTO_NAMES, ServiceMap, proto_name
from netmon.services.serialize import iso

G = fl.DEVICE
SETTING = "flows_device_search_enabled"


async def enabled(session: Any) -> bool:
    """The on-prem search toggle (setting `flows_device_search_enabled`, OFF by default)."""
    from netmon.services import settings as settings_svc

    return bool(await settings_svc.get(session, SETTING))


def disabled_error() -> ApiError:
    """`409 feature_disabled`, the project's code for a feature that is turned off; the details
    name the switch (the `flows` feature itself is ON when this is raised)."""
    return ApiError(
        409,
        "feature_disabled",
        f"The search for on-prem flows is turned off ({SETTING})",
        [{"feature": "flows", "setting": SETTING}],
    )


async def require(session: Any) -> None:
    if not await enabled(session):
        raise disabled_error()


KEY_COLS = (
    "c.time",
    "c.exporter_id",
    "c.in_if",
    "c.out_if",
    "c.src_ip",
    "c.dst_ip",
    "c.protocol",
    "c.src_port",
    "c.dst_port",
)
# the keyset of the records page: the group key, compared as one row value
KEYSET = {
    "desc": f"({', '.join(KEY_COLS)}) < (:k0, :k1, :k2, :k3, CAST(:k4 AS inet), "
    "CAST(:k5 AS inet), :k6, :k7, :k8)",
    "asc": f"({', '.join(KEY_COLS)}) > (:k0, :k1, :k2, :k3, CAST(:k4 AS inet), "
    "CAST(:k5 AS inet), :k6, :k7, :k8)",
}
ORDER = {
    "desc": ", ".join(f"{c.split('.')[1]} DESC" for c in KEY_COLS),
    "asc": ", ".join(f"{c.split('.')[1]} ASC" for c in KEY_COLS),
}
CSV_HEADER = (
    "time",
    "exporter",
    "device",
    "in_if",
    "in_if_name",
    "out_if",
    "out_if_name",
    "src_ip",
    "src_name",
    "src_port",
    "dst_ip",
    "dst_name",
    "dst_port",
    "protocol",
    "service",
    "packets",
    "bytes",
    "flows",
)
EXPORT_PAGE = 2000
PORT_COLS = {"src_port": ["src_port"], "dst_port": ["dst_port"], "port": ["src_port", "dst_port"]}
IF_COLS = {"in_if": ("in_if",), "out_if": ("out_if",), "interface": ("in_if", "out_if")}


# ================================================================ parse + resolve
def _limits(cfg: dict[str, Any]) -> dict[str, int]:
    return {k: fls.num(cfg, k) for k in fl.DEFAULT_LIMITS}


async def _exporter_ids(
    session: Any, value: fl.Value, errors: list[fl.FilterError], max_cands: int
) -> Any:
    """(exporter ids, label) of an `exporter` value: an address (exact) or a device name (exact
    case first, else case-insensitive). None after recording an error."""
    raw = str(value.v).strip()
    try:
        addr = str(ipaddress.ip_address(raw))
    except ValueError:
        addr = None
    if addr is not None:
        rows = (
            await session.execute(
                text(
                    "SELECT e.id, d.name FROM flow_exporters e LEFT JOIN devices d "
                    "ON d.id = e.device_id WHERE e.kind = 'device' "
                    "AND e.address = CAST(:a AS inet) ORDER BY e.id"
                ),
                {"a": addr},
            )
        ).all()
        return [int(r.id) for r in rows], (rows[0].name if rows and rows[0].name else None)
    devs = (
        await session.execute(
            text("SELECT id, name FROM devices WHERE lower(name) = lower(:n) ORDER BY id"),
            {"n": raw},
        )
    ).all()
    exact = [d for d in devs if d.name == raw]
    hits = exact or list(devs)
    if not hits:
        errors.append(
            fl.FilterError(
                "unknown_name",
                f"No device or exporter address '{raw}'",
                value.start,
                value.end,
                field="exporter",
            )
        )
        return None
    if len(hits) > 1:
        cands, total = await _exporter_candidates(session, [int(d.id) for d in hits], max_cands)
        errors.append(
            fl.FilterError(
                "ambiguous_name",
                f"Several devices are named '{raw}': use the exporter address",
                value.start,
                value.end,
                field="exporter",
                candidates=cands,
                candidates_total=total if total > len(cands) else None,
            )
        )
        return None
    rows = (
        await session.execute(
            text(
                "SELECT id FROM flow_exporters WHERE kind = 'device' AND device_id = :d ORDER BY id"
            ),
            {"d": int(hits[0].id)},
        )
    ).all()
    return [int(r.id) for r in rows], str(hits[0].name)


async def _exporter_candidates(
    session: Any, device_ids: list[int], mx: int
) -> tuple[list[dict[str, Any]], int]:
    """The first `mx` exporters of the devices and how many there are."""
    rows = (
        await session.execute(
            text(
                "SELECT host(e.address) AS address, d.name, count(*) OVER () AS total "
                "FROM flow_exporters e JOIN devices d "
                "ON d.id = e.device_id WHERE e.kind = 'device' AND e.device_id = ANY(:d) "
                "ORDER BY d.name, e.address LIMIT :n"
            ),
            {"d": device_ids, "n": mx},
        )
    ).all()
    total = int(rows[0].total) if rows else 0
    return [
        {
            "kind": "exporter",
            "id": str(r.address),
            "name": r.name,
            "account_id": None,
            "region": None,
            "vpc_id": None,
            "subnet_id": None,
            "detail": None,
        }
        for r in rows
    ], total


# The interface names of the flow exporters' devices: ONE source for name resolution and for the
# suggestions (they cannot drift apart). One row per name: the ifName and the ifAlias of
# `switch_ports`, and the `if_name` of the `snmp_interface` sensors (with a numeric if_index).
# Constant SQL; the caller adds one condition from `IF_NAME_MATCH` with bind parameters only.
IF_NAMES_SQL = (
    "SELECT e.id AS eid, d.name AS device, p.if_index, p.name AS name FROM flow_exporters e "
    "JOIN devices d ON d.id = e.device_id JOIN switch_ports p ON p.device_id = e.device_id "
    "WHERE e.kind = 'device' AND p.name <> '' "
    "UNION ALL SELECT e.id, d.name, p.if_index, p.alias FROM flow_exporters e "
    "JOIN devices d ON d.id = e.device_id JOIN switch_ports p ON p.device_id = e.device_id "
    "WHERE e.kind = 'device' AND p.alias <> '' "
    "UNION ALL SELECT e.id, d.name, CAST(s.config->>'if_index' AS integer), "
    "s.config->>'if_name' FROM flow_exporters e JOIN devices d ON d.id = e.device_id "
    "JOIN sensors s ON s.device_id = e.device_id AND s.type = 'snmp_interface' "
    "WHERE e.kind = 'device' AND coalesce(s.config->>'if_name', '') <> '' "
    "AND s.config->>'if_index' ~ '^[0-9]{1,9}$'"
)
IF_NAME_MATCH = {
    "exact": "lower(n.name) = lower(:n)",  # resolution (then exact case first)
    "prefix": "lower(n.name) LIKE :p ESCAPE '\\'",  # suggestions (LIKE wildcards escaped)
}


async def interface_name_rows(session: Any, match: str, params: dict[str, Any]) -> list[Any]:
    """`(eid, device, if_index, name)` rows of the interface names matching `params` (`n`: a
    name, case-insensitive; `p`: an escaped lower-case LIKE prefix)."""
    rows = await session.execute(
        text(
            f"SELECT n.eid, n.device, n.if_index, n.name FROM ({IF_NAMES_SQL}) n "  # noqa: S608
            f"WHERE {IF_NAME_MATCH[match]} ORDER BY n.name, n.device, n.eid, n.if_index"
        ),
        params,
    )
    return list(rows.all())


async def interface_name_list(session: Any, prefix_like: str, limit: int) -> list[Any]:
    """The distinct names (with the first device in name order) of `interface_name_rows`'s
    source matching an escaped LIKE prefix: at most `limit` + 1 rows (the extra one says
    `truncated`)."""
    rows = await session.execute(
        text(
            f"SELECT n.name, min(n.device) AS device FROM ({IF_NAMES_SQL}) n "  # noqa: S608
            f"WHERE {IF_NAME_MATCH['prefix']} GROUP BY n.name ORDER BY n.name LIMIT :lim"
        ),
        {"p": prefix_like, "lim": int(limit) + 1},
    )
    return list(rows.all())


async def _interface_pairs(
    session: Any, value: fl.Value, errors: list[fl.FilterError], field: str
) -> list[tuple[list[int], list[int]]] | None:
    """`([exporter id], [if-indexes])` groups of an interface value: an ifIndex (every device
    exporter) or an interface name (ifName / ifAlias of `switch_ports`, else the `snmp_interface`
    sensor's if_name) of an exporter's device; exact case first, else case-insensitive. A name
    shared by several devices matches each of them (narrow with `exporter = …`)."""
    raw = str(value.v).strip()
    if raw.isdigit() and int(raw) <= 2_147_483_647:
        ids = [
            int(r.id)
            for r in await session.execute(
                text("SELECT id FROM flow_exporters WHERE kind = 'device' ORDER BY id")
            )
        ]
        return [(ids, [int(raw)])] if ids else []
    rows = await interface_name_rows(session, "exact", {"n": raw})
    exact = [r for r in rows if r.name == raw]
    hits = exact or rows
    if not hits:
        errors.append(
            fl.FilterError(
                "unknown_name",
                f"No interface named '{raw}' on a flow exporter's device (ifName, ifAlias or "
                "an ifIndex number)",
                value.start,
                value.end,
                field=field,
            )
        )
        return None
    acc: dict[int, set[int]] = {}
    for r in hits:
        acc.setdefault(int(r.eid), set()).add(int(r.if_index))
    return [([eid], sorted(ifs)) for eid, ifs in sorted(acc.items())]


async def resolve(session: Any, parsed: fl.Parsed, cfg: dict[str, Any]) -> fr.Resolved:
    """Fill `Cmp.resolved` of the device names (exporter, interfaces). Raises FilterInvalid."""
    out = fr.Resolved(parsed, lookup_state="inventory", grammar=G)
    errors: list[fl.FilterError] = []
    max_exp = fls.num(cfg, "cloud_traffic_filter_max_expansion")
    max_cands = fls.num(cfg, fr.CANDIDATES_KEY)
    for c in fl.comparisons(parsed.ast):
        if c.field not in G.named:
            continue
        c.resolved = []
        for v in c.values:
            exp = fr.Expansion(if_cols=IF_COLS.get(c.field or "", ("in_if",)))
            ids: list[str] = []
            if c.field == "exporter":
                got = await _exporter_ids(session, v, errors, max_cands)
                if got is None:
                    c.resolved.append(exp)
                    continue
                exp.exporters, exp.label = got[0], got[1]
                ids = [str(i) for i in got[0]]
            else:
                pairs = await _interface_pairs(session, v, errors, c.field or "interface")
                if pairs is None:
                    c.resolved.append(exp)
                    continue
                exp.pairs = pairs
                ids = sorted({str(i) for _, ifs in pairs for i in ifs})
            exp.ids = ids
            if exp.size() > max_exp:
                errors.append(
                    fl.FilterError(
                        "too_many_matches",
                        f"'{v.raw}' matches more than {max_exp} interfaces / ids "
                        "(cloud_traffic_filter_max_expansion)",
                        v.start,
                        v.end,
                        field=c.field,
                        setting="cloud_traffic_filter_max_expansion",
                    )
                )
            if exp.empty():
                out.warnings.append(
                    {
                        "code": "no_data",
                        "field": c.field,
                        "start": v.start,
                        "end": v.end,
                        "message": f"No flow data for {c.field} '{v.raw}'",
                    }
                )
            c.resolved.append(exp)
            out.resolved.append(
                {
                    "start": v.start,
                    "end": v.end,
                    "field": c.field,
                    "value": v.raw,
                    "ids": ids,
                    "label": exp.label,
                }
            )
    if errors:
        raise fl.FilterInvalid(errors)
    return out


async def check(session: Any, text_: str | None, cfg: dict[str, Any]) -> fr.Resolved:
    """Parse (device grammar) and resolve; `422 filter_invalid`. Missing = the empty filter."""
    try:
        parsed = fl.parse(text_ or "", _limits(cfg), G)
        return await resolve(session, parsed, cfg)
    except fl.FilterInvalid as e:
        raise aws_search.filter_invalid(e, cfg) from None


def info(res: fr.Resolved) -> dict[str, Any]:
    out = fr.info(res)
    out["rr"] = dict(out["rr"])
    return out


# ================================================================ window + WHERE
@dataclass
class Window:
    since: datetime
    until: datetime
    records_since: datetime  # max(since, now − flow_raw_retention_hours)
    clipped: bool
    retention_h: int
    raw: bool = False  # [1.11 stage I] the NetFlow raw records (`flow_records`)


def window(
    rt: Any, cfg: dict[str, Any], since: datetime, until: datetime, *, records: bool = False
) -> Window:
    """`records`: the records list / CSV (the raw records while `flow_records_enabled` is ON);
    every other view (top talkers, applications, series) keeps the summaries."""
    raw = records and storage.records_enabled(cfg)
    ret = storage.records_retention_h(cfg) if raw else storage.retention_values(cfg)[0]
    boundary = rt.clock.now() - timedelta(hours=ret)
    return Window(since, until, max(since, boundary), since < boundary, ret, raw)


# [1.11 stage I] the raw records with the summaries' columns (one flow each, never "other")
RAW_REL = (
    "(SELECT time, exporter_id, in_if, out_if, src_ip, dst_ip, protocol, src_port, dst_port, "
    "bytes, packets, 1 AS flows, false AS other FROM flow_records)"
)


def relation(w: Window) -> str:
    return RAW_REL if w.raw else "flow_conv_1m"


def where(res: fr.Resolved, w: Window, ids: list[int]) -> tuple[str, dict[str, Any]]:
    """The WHERE over `flow_conv_1m c` (the "other" rows never match a filter)."""
    cond, params = fs.compile(res.ast, alias="c", schema=fs.DEVICE)
    parts = [
        "c.exporter_id = ANY(:ids)",
        "c.time >= :since",
        "c.time < :until",
        "NOT c.other",
        cond,
    ]
    return " AND ".join(parts), {**params, "ids": ids, "since": w.records_since, "until": w.until}


async def meta(rt: Any, cfg: dict[str, Any], w: Window, ids: list[int]) -> dict[str, Any]:
    """The answer's window fields and the bytes of the "other" rows (not searchable)."""
    if w.raw:  # [1.11 stage I] every raw record is searchable
        return {
            "records_since": iso(w.records_since),
            "clipped": w.clipped,
            "retention_h": w.retention_h,
            "top_conversations": int(cfg.get("flow_top_conversations") or 500),
            "unsearched_bytes": 0,
        }
    async with aws_search.guard(rt, cfg) as s:
        other = (
            await s.execute(
                text(
                    "SELECT coalesce(sum(c.bytes), 0) FROM flow_conv_1m c WHERE "
                    "c.exporter_id = ANY(:ids) AND c.time >= :since AND c.time < :until "
                    "AND c.other"
                ),
                {"ids": ids, "since": w.records_since, "until": w.until},
            )
        ).scalar()
    return {
        "records_since": iso(w.records_since),
        "clipped": w.clipped,
        "retention_h": w.retention_h,
        "top_conversations": int(cfg.get("flow_top_conversations") or 500),
        "unsearched_bytes": int(other or 0),
    }


async def _answer(
    rt: Any, cfg: dict[str, Any], res: fr.Resolved, w: Window, ids: list[int], out: dict[str, Any]
) -> dict[str, Any]:
    out["source"] = "conversations"
    out.update(await meta(rt, cfg, w, ids))
    out["filter"] = info(res)
    return out


# ================================================================ summaries over the conversations
async def talkers(
    rt: Any,
    session: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    ids: list[int],
    *,
    side: str,
    limit: int,
) -> dict[str, Any]:
    cond, params = where(res, w, ids)
    cols = {"src": ["src_ip"], "dst": ["dst_ip"], "both": ["src_ip", "dst_ip"]}[side]
    rel = " UNION ALL ".join(
        f"SELECT c.{x} AS ip, c.bytes, c.packets, c.flows FROM flow_conv_1m c WHERE {cond}"  # noqa: S608
        for x in cols
    )
    async with aws_search.guard(rt, cfg) as s:
        total = (
            await s.execute(text(f"SELECT coalesce(sum(bytes), 0) FROM ({rel}) t"), params)
        ).scalar()  # noqa: S608
        rows = (
            await s.execute(
                text(
                    "SELECT ip, sum(bytes) AS b, sum(packets) AS p, sum(flows) AS f "  # noqa: S608
                    f"FROM ({rel}) t GROUP BY ip ORDER BY b DESC, p DESC, ip LIMIT :lim"
                ),
                {**params, "lim": limit},
            )
        ).all()
    ips = [fq._ip(r.ip) for r in rows]  # noqa: SLF001
    names, devices = await fq._names(session, ips)  # noqa: SLF001
    items = []
    for r, ip in zip(rows, ips, strict=True):
        host = names.get(ip)
        items.append(
            {
                "key": ip,
                "label": f"{ip} ({host})" if host else ip,
                "ip": ip,
                "hostname": host,
                "device_id": devices.get(ip),
                "bytes": int(r.b),
                "packets": int(r.p),
                "flows": int(r.f),
            }
        )
    out = fq._top_out(fq.Range(w.since, w.until, "minute"), int(total or 0), items)  # noqa: SLF001
    return await _answer(rt, cfg, res, w, ids, out)


async def applications(
    rt: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    ids: list[int],
    *,
    limit: int,
    services: ServiceMap,
) -> dict[str, Any]:
    cond, params = where(res, w, ids)
    rel = (
        "SELECT c.protocol, c.src_port + c.dst_port AS port, c.bytes, c.packets, c.flows "  # noqa: S608
        f"FROM flow_conv_1m c WHERE {cond}"
    )
    async with aws_search.guard(rt, cfg) as s:
        total = (
            await s.execute(text(f"SELECT coalesce(sum(bytes), 0) FROM ({rel}) a"), params)
        ).scalar()  # noqa: S608
        rows = (
            await s.execute(
                text(
                    "SELECT protocol, port, sum(bytes) AS b, sum(packets) AS p, sum(flows) AS f "  # noqa: S608
                    f"FROM ({rel}) a GROUP BY protocol, port "
                    "ORDER BY b DESC, p DESC, protocol, port LIMIT :lim"
                ),
                {**params, "lim": limit},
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
    out = fq._top_out(fq.Range(w.since, w.until, "minute"), int(total or 0), items)  # noqa: SLF001
    return await _answer(rt, cfg, res, w, ids, out)


async def conversations(
    rt: Any,
    session: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    ids: list[int],
    *,
    limit: int,
    services: ServiceMap,
) -> dict[str, Any]:
    cond, params = where(res, w, ids)
    async with aws_search.guard(rt, cfg) as s:
        total = (
            await s.execute(
                text(f"SELECT coalesce(sum(c.bytes), 0) FROM flow_conv_1m c WHERE {cond}"),  # noqa: S608
                params,
            )
        ).scalar()
        rows = (
            await s.execute(
                text(
                    "SELECT c.in_if, c.out_if, c.src_ip, c.dst_ip, c.protocol, c.src_port, "  # noqa: S608
                    "c.dst_port, sum(c.bytes) AS b, sum(c.packets) AS p, sum(c.flows) AS f "
                    f"FROM flow_conv_1m c WHERE {cond} GROUP BY c.in_if, c.out_if, c.src_ip, "
                    "c.dst_ip, c.protocol, c.src_port, c.dst_port "
                    "ORDER BY b DESC, p DESC, c.src_ip, c.dst_ip LIMIT :lim"
                ),
                {**params, "lim": limit},
            )
        ).all()
    ips = sorted({fq._ip(r.src_ip) for r in rows} | {fq._ip(r.dst_ip) for r in rows})  # noqa: SLF001
    names, _ = await fq._names(session, ips)  # noqa: SLF001
    items = []
    for r in rows:
        src, dst = fq._ip(r.src_ip), fq._ip(r.dst_ip)  # noqa: SLF001
        port = int(r.src_port) or int(r.dst_port)
        svc = (
            services.label(int(r.protocol), port)
            if port or r.protocol not in (6, 17, 132)
            else proto_name(int(r.protocol))
        )
        s_label = f"{src} ({names[src]})" if src in names else src
        d_label = f"{dst} ({names[dst]})" if dst in names else dst
        items.append(
            {
                "key": f"{r.in_if}|{r.out_if}|{src}|{dst}|{r.protocol}|{r.src_port}|{r.dst_port}",
                "label": f"{s_label} → {d_label} {svc}",
                "src_ip": src,
                "dst_ip": dst,
                "src_port": int(r.src_port),
                "dst_port": int(r.dst_port),
                "protocol": int(r.protocol),
                "in_if": int(r.in_if),
                "out_if": int(r.out_if),
                "bytes": int(r.b),
                "packets": int(r.p),
                "flows": int(r.f),
            }
        )
    out = fq._top_out(fq.Range(w.since, w.until, "minute"), int(total or 0), items)  # noqa: SLF001
    return await _answer(rt, cfg, res, w, ids, out)


async def series(
    rt: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    ids: list[int],
    *,
    rng: fq.Range,
    direction: str | None,
) -> dict[str, Any]:
    """`split=none`: one `total` series of the matching conversations (bits/s), on the buckets of
    today's rule for the requested range (zero before `records_since`)."""
    bs = fq.bucket_seconds(rng)
    buckets = fq._buckets(rng, bs)  # noqa: SLF001
    cond, params = where(res, w, ids)
    async with aws_search.guard(rt, cfg) as s:
        rows = await s.execute(
            text(
                "SELECT date_bin(make_interval(secs => :bs), c.time, TIMESTAMPTZ '2000-01-01') "  # noqa: S608
                f"AS b, sum(c.bytes) AS v FROM flow_conv_1m c WHERE {cond} GROUP BY 1"
            ),
            {**params, "bs": bs},
        )
        vals = {r.b: int(r.v) for r in rows}
    out = {
        "since": iso(rng.since),
        "until": iso(rng.until),
        "bucket_s": bs,
        "source": "conversations",
        "interface": None,
        "series": [
            {
                "key": "total",
                "label": "total",
                "direction": direction or "in",
                "points": fq._points(buckets, vals, bs),  # noqa: SLF001
            }
        ],
    }
    out.update(await meta(rt, cfg, w, ids))
    out["filter"] = info(res)
    return out


# ================================================================ records (conversation rows)
def _hash(res: fr.Resolved, w: Window, ids: list[int], order: str) -> str:
    blob = json.dumps(
        [fl.normalized(res.ast), w.since.isoformat(), w.until.isoformat(), sorted(ids), order]
        + (["records"] if w.raw else []),  # [1.11 stage I] a summaries cursor never pages raw
        separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _key(r: Any) -> list[Any]:
    return [
        r.time.isoformat(),
        int(r.exporter_id),
        int(r.in_if),
        int(r.out_if),
        fq._ip(r.src_ip),  # noqa: SLF001
        fq._ip(r.dst_ip),  # noqa: SLF001
        int(r.protocol),
        int(r.src_port),
        int(r.dst_port),
    ]


def after_params(k: list[Any]) -> dict[str, Any]:
    """The keyset parameters `k0`…`k8` of a row key (typed; ValueError when malformed)."""
    if len(k) != 9:
        raise ValueError("key")
    t = datetime.fromisoformat(k[0])
    if t.tzinfo is None:
        raise ValueError("time")
    out: dict[str, Any] = {"k0": t}
    for i in (1, 2, 3, 6, 7, 8):
        out[f"k{i}"] = int(k[i])
    out["k4"] = str(ipaddress.ip_address(k[4]))
    out["k5"] = str(ipaddress.ip_address(k[5]))
    return out


def encode_cursor(key: list[Any], order: str, h: str) -> str:
    raw = json.dumps({"k": key, "o": order, "h": h}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(c: str, order: str, h: str) -> dict[str, Any]:
    bad = validation_error(["query", "cursor"], "the cursor belongs to another query")
    try:
        doc = json.loads(base64.urlsafe_b64decode(c + "=" * (-len(c) % 4)))
        if doc.get("o") != order or doc.get("h") != h:
            raise bad
        return after_params(doc["k"])
    except ApiError:
        raise
    except Exception:  # noqa: BLE001 - any malformed cursor
        raise bad from None


async def page(
    rt: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    ids: list[int],
    *,
    order: str,
    limit: int,
    after: dict[str, Any] | None,
) -> tuple[list[Any], bool]:
    """(rows, has_more) of one keyset page: one row per exporter, minute and conversation."""
    cond, params = where(res, w, ids)
    if after is not None:
        cond += " AND " + KEYSET[order]
        params.update(after)
    params["lim"] = int(limit) + 1
    async with aws_search.guard(rt, cfg) as s:
        rows = (
            await s.execute(
                text(
                    "SELECT c.time, c.exporter_id, c.in_if, c.out_if, c.src_ip, c.dst_ip, "  # noqa: S608
                    "c.protocol, c.src_port, c.dst_port, sum(c.bytes) AS bytes, "
                    f"sum(c.packets) AS packets, sum(c.flows) AS flows FROM {relation(w)} c "
                    f"WHERE {cond} GROUP BY {', '.join(KEY_COLS)} ORDER BY {ORDER[order]} "
                    "LIMIT :lim"
                ),
                params,
            )
        ).all()
    return rows[:limit], len(rows) > limit


async def decorate(session: Any, rows: list[Any], services: ServiceMap) -> list[dict[str, Any]]:
    """API rows: device / exporter, interface names (inventory) and reverse-DNS names."""
    eids = sorted({int(r.exporter_id) for r in rows})
    ex: dict[int, Any] = {}
    if eids:
        for r in await session.execute(
            text(
                "SELECT e.id, host(e.address) AS address, e.device_id, d.name "
                "FROM flow_exporters e LEFT JOIN devices d ON d.id = e.device_id "
                "WHERE e.id = ANY(:i)"
            ),
            {"i": eids},
        ):
            ex[int(r.id)] = r
    ifn = await fq.interface_names(session, eids)
    ips = sorted({fq._ip(r.src_ip) for r in rows} | {fq._ip(r.dst_ip) for r in rows})  # noqa: SLF001
    names, _ = await fq._names(session, ips)  # noqa: SLF001
    out = []
    for r in rows:
        e = ex.get(int(r.exporter_id))
        src, dst = fq._ip(r.src_ip), fq._ip(r.dst_ip)  # noqa: SLF001
        proto = int(r.protocol)
        port = int(r.src_port) or int(r.dst_port)
        eid = int(r.exporter_id)
        out.append(
            {
                "id": "|".join(str(x) for x in _key(r)),
                "time": iso(r.time),
                "exporter_id": eid,
                "exporter_address": e.address if e is not None else None,
                "device_id": e.device_id if e is not None else None,
                "device_name": e.name if e is not None else None,
                "in_if": int(r.in_if),
                "in_if_name": fq.if_label(ifn, eid, int(r.in_if)),
                "out_if": int(r.out_if),
                "out_if_name": fq.if_label(ifn, eid, int(r.out_if)),
                "src_ip": src,
                "src_name": names.get(src),
                "src_port": int(r.src_port),
                "dst_ip": dst,
                "dst_name": names.get(dst),
                "dst_port": int(r.dst_port),
                "protocol": proto,
                "protocol_name": proto_name(proto) if proto in PROTO_NAMES else None,
                "service": services.app_name(proto, port) if port else None,
                "packets": int(r.packets),
                "bytes": int(r.bytes),
                "flows": int(r.flows),
            }
        )
    return out


async def records(
    rt: Any,
    session: Any,
    *,
    filter_: str | None,
    since: str | None,
    until: str | None,
    ids: list[int],
    order: str,
    limit: int,
    cursor: str | None,
    services: ServiceMap,
) -> dict[str, Any]:
    cfg = await fls.load(session)
    mx = fls.num(cfg, "cloud_traffic_search_page_max")
    if not 1 <= limit <= mx:
        raise validation_error(
            ["query", "limit"], f"must be 1-{mx} (cloud_traffic_search_page_max)"
        )
    s, u = aws_search.parse_range(since, until)
    res = await check(session, filter_, cfg)
    w = window(rt, cfg, s, u, records=True)
    h = _hash(res, w, ids, order)
    after = decode_cursor(cursor, order, h) if cursor else None
    rows, more = await page(rt, cfg, res, w, ids, order=order, limit=limit, after=after)
    items = await decorate(session, rows, services)
    nxt = encode_cursor(_key(rows[-1]), order, h) if more and rows else None
    return {
        "since": iso(s),
        "until": iso(u),
        **(await meta(rt, cfg, w, ids)),
        "source": "records" if w.raw else "conversations",
        "order": order,
        "items": items,
        "next_cursor": nxt,
        "has_more": bool(more),
        "filter": info(res),
    }


async def records_status(rt: Any, session: Any) -> dict[str, Any]:
    """What the device-scope search covers: the conversation retention and its boundary, the
    per-minute top-N and the rollup mode (the limits panel)."""
    cfg = await fls.load(session)
    ret = storage.retention_values(cfg)[0]
    out: dict[str, Any] = {
        "retention_h": ret,
        "boundary": iso(rt.clock.now() - timedelta(hours=ret)),
        "top_conversations": int(cfg.get("flow_top_conversations") or 500),
        "rollup": getattr(rt, "flows_rollup", None),
    }
    # [1.11 stage I] H11: the NetFlow raw records (OFF: `enabled` false, nothing stored)
    rh = storage.records_retention_h(cfg)
    flows = getattr(rt, "flows", None)
    live = flows.raw_records() if flows is not None else {}
    out["raw_records"] = {
        "enabled": storage.records_enabled(cfg),
        "retention_h": rh,
        "boundary": iso(rt.clock.now() - timedelta(hours=rh)),
        "max_per_day": int(cfg.get("flow_records_max_per_day") or 10_000_000),
        "stored_today": int(live.get("stored_today") or 0),
        "capped": int(live.get("capped") or 0),
    }
    return out


# ================================================================ CSV
def csv_name(since: datetime, until: datetime) -> str:
    f = "%Y%m%dT%H%MZ"
    a, b = since.astimezone(UTC).strftime(f), until.astimezone(UTC).strftime(f)
    return f"flow-conversations-{a}-{b}.csv"


def csv_rows(items: list[dict[str, Any]]) -> list[list[Any]]:
    return [
        [
            i["time"],
            i["exporter_address"],
            i["device_name"],
            i["in_if"],
            i["in_if_name"],
            i["out_if"],
            i["out_if_name"],
            i["src_ip"],
            i["src_name"],
            i["src_port"],
            i["dst_ip"],
            i["dst_name"],
            i["dst_port"],
            i["protocol_name"] or i["protocol"],
            i["service"],
            i["packets"],
            i["bytes"],
            i["flows"],
        ]
        for i in items
    ]


async def csv_chunks(
    rt: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    ids: list[int],
    *,
    max_rows: int,
    services: ServiceMap,
    cancelled: Any = None,
) -> AsyncIterator[tuple[str, int, bool]]:
    """(text, rows, truncated): the BOM + header, then pages oldest first through the guard."""
    from netmon.services.audit import BOM, csv_line

    yield BOM + csv_line(list(CSV_HEADER)), 0, False
    done = 0
    after: dict[str, Any] | None = None
    while done < max_rows:
        if cancelled is not None and cancelled():
            return
        n = min(EXPORT_PAGE, max_rows - done)
        rows, more = await page(rt, cfg, res, w, ids, order="asc", limit=n, after=after)
        if not rows:
            return
        async with rt.sessionmaker() as session:
            items = await decorate(session, rows, services)
        done += len(rows)
        after = after_params(_key(rows[-1]))
        trunc = more and done >= max_rows
        yield "".join(csv_line(x) for x in csv_rows(items)), len(rows), trunc
        if not more:
            return


def export_audit(
    filter_: str | None,
    since: datetime,
    until: datetime,
    exporter_id: int | None,
    rows: int,
    mode: str,
    truncated: bool,
) -> dict[str, Any]:
    """The `flow_conversations.export` audit details: the request and the row count only."""
    return {
        "filter": [None, filter_ or ""],  # bounded by cloud_traffic_filter_max_chars (parsed)
        "since": [None, iso(since)],
        "until": [None, iso(until)],
        "exporter_id": [None, exporter_id],
        "rows": [None, int(rows)],
        "mode": [None, mode],
        "truncated": [None, bool(truncated)],
    }


# ================================================================ suggestions
def _item(field: str, value: str, label: str, kind: str, id_: str | None, detail: str | None,
          match: str) -> dict[str, Any]:  # fmt: skip
    return {
        "field": field,
        "value": value,
        "label": label,
        "kind": kind,
        "id": id_,
        "detail": detail,
        "match": match,
    }


FIXED = {"protocol": [(str(v), f"{k} ({v})") for k, v in fl.PROTOCOLS.items()]}


async def suggest(
    rt: Any, session: Any, *, field: str, q: str, limit: int, services: ServiceMap
) -> dict[str, Any]:
    """Device-scope suggestions: exporters (device names, addresses), interfaces (ifName /
    ifAlias of the exporters' devices), addresses and ports of the recent conversations, the
    fixed protocols and the field list. Inventory only (local); no external call."""
    cfg = await fls.load(session)
    items: list[dict[str, Any]] = []
    truncated = False
    ql = q.lower()
    like = aws_search._like(ql)  # noqa: SLF001
    if field == "fields":
        for f in G.fields:
            if f.startswith(ql):
                items.append(_item(f, f, f, "enum", None, G.descriptions[f], "value"))
        return {"field": field, "items": items[:limit], "truncated": False, "names": "inventory"}
    if field in FIXED:
        for value, label in FIXED[field]:
            if value.lower().startswith(ql) or label.lower().startswith(ql):
                items.append(_item(field, value, label, "enum", None, None, "value"))
        return {"field": field, "items": items[:limit], "truncated": False, "names": "inventory"}
    if field in ("any", "exporter"):
        for r in await session.execute(
            text(
                "SELECT DISTINCT d.name, host(e.address) AS address FROM flow_exporters e "
                "LEFT JOIN devices d ON d.id = e.device_id WHERE e.kind = 'device' AND "
                "(lower(d.name) LIKE :p ESCAPE '\\' OR host(e.address) LIKE :p ESCAPE '\\') "
                "ORDER BY 1, 2 LIMIT :n"
            ),
            {"p": like, "n": limit},
        ):
            by_name = bool(r.name) and str(r.name).lower().startswith(ql)
            value = str(r.name) if by_name else str(r.address)
            label = str(r.name) if r.name else str(r.address)
            items.append(
                _item(
                    "exporter",
                    value,
                    label,
                    "exporter",
                    str(r.address),
                    None,
                    "name" if by_name else "id",
                )  # fmt: skip
            )
    if field in ("any", "interface", "in_if", "out_if"):
        # the same names as resolution (`IF_NAMES_SQL`): ifName, ifAlias, sensor if_name; one
        # item per name (the first device in name order as its detail)
        f = "interface" if field == "any" else field
        for r in await interface_name_list(session, like, limit):
            name = str(r.name)
            items.append(_item(f, name, name, "interface", None, str(r.device), "name"))
    if field in fl.IP_FIELDS:
        cols = {"src_ip": ["src_ip"], "dst_ip": ["dst_ip"], "ip": ["src_ip", "dst_ip"]}[field]
        sql = " UNION ALL ".join(
            f"SELECT c.{x} AS ip, c.bytes FROM flow_conv_1m c WHERE c.time >= :since AND "  # noqa: S608
            f"NOT c.other AND host(c.{x}) LIKE :p ESCAPE '\\'"
            for x in cols
        )
        got = await _window_query(
            rt, cfg,
            f"SELECT host(ip) AS v, sum(bytes) AS b FROM ({sql}) t GROUP BY 1 "
            "ORDER BY 2 DESC LIMIT :n",
            {"p": aws_search._like(q), "n": limit},  # noqa: SLF001
        )  # fmt: skip
        truncated = truncated or got is None
        ips = [str(r.v) for r in got or []]
        names, _ = await fq._names(session, ips)  # noqa: SLF001
        for ip in ips:
            items.append(_item(field, ip, ip, "ip", None, names.get(ip), "value"))
    if field in fl.PORT_FIELDS:
        cols = PORT_COLS[field]
        sql = " UNION ALL ".join(
            f"SELECT c.{x} AS port, c.protocol, c.bytes FROM flow_conv_1m c WHERE "  # noqa: S608
            f"c.time >= :since AND NOT c.other AND c.{x} > 0 AND CAST(c.{x} AS text) LIKE :p"
            for x in cols
        )
        got = await _window_query(
            rt, cfg,
            f"SELECT port AS v, min(protocol) AS proto, sum(bytes) AS b FROM ({sql}) t "
            "GROUP BY 1 ORDER BY 3 DESC LIMIT :n",
            {"p": (q if q.isdigit() else "") + "%", "n": limit},
        )  # fmt: skip
        truncated = truncated or got is None
        for r in got or []:
            name = services.app_name(int(r.proto), int(r.v))
            label = f"{r.v} ({name})" if name else str(r.v)
            items.append(_item(field, str(r.v), label, "port", None, None, "value"))
    return {
        "field": field,
        "items": items[:limit],
        "truncated": truncated or len(items) > limit,
        "names": "inventory",
    }


async def _window_query(
    rt: Any, cfg: dict[str, Any], sql: str, params: dict[str, Any]
) -> list[Any] | None:
    """A suggestion scan of the recent window (None: timed out / busy)."""
    since = rt.clock.now() - timedelta(minutes=fls.num(cfg, "cloud_traffic_suggest_window_min"))
    try:
        async with aws_search.guard(rt, cfg, suggest=True) as s:
            return list((await s.execute(text(sql), {**params, "since": since})).all())
    except ApiError as e:
        if e.code in ("search_timeout", "search_busy"):
            return None
        raise
