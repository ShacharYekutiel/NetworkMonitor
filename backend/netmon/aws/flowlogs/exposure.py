"""[1.10.0 search, exposure] Internet exposure of the cloud side (architecture § 15.2.36).

Which ENIs received connection attempts from public addresses, on which protocol and port: one
row per (ENI, protocol, destination port) over the record store (`cloud_traffic_records`),
inside its retention, through the search guard (READ ONLY transaction, local statement timeout,
the shared semaphore). Nothing here calls AWS.

- **Inbound** = the record's `direction` is `in` (ingress at the capturing ENI: AWS's
  `flow-direction = ingress` when the format has it, else the destination is one of the ENI's
  addresses — the rule the record store applied at ingest and requests vs replies uses). Every
  row is the ingress copy at the target ENI, so each flow is counted once (the twin of an
  ingress record is the egress record at another ENI).
- **Public source** = the source address is outside RFC 1918, CGNAT 100.64.0.0/10, IPv6 ULA
  fc00::/7 (`query.PRIVATE_NETS`, the private ranges the AWS flow-log views already use), outside
  link-local, loopback, multicast and the unspecified address, and outside the customer's named
  CIDR blocks (`cloud_traffic_cidr_blocks`, the internal ranges of the AWS flow-log views).
- The query is **compiled from the search language** (`filterlang` / `filtersql`): the base
  expression `direction = in AND NOT src_ip IN (<non-public ranges>)`, the `action` choice and
  the caller's optional `filter`. Each row's `search_q` is that expression narrowed to the row
  (`eni = … AND protocol = … AND dst_port = …`), so opening it in the search with the same range
  returns exactly the row's records (count, packets, bytes).
- No secrets: ENI / instance / subnet / VPC ids, addresses, ports and counts only; the flow-log
  source by name (`sources`). Names come from the inventory lookup and are untrusted text."""

from __future__ import annotations

import ipaddress
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text

from netmon.api.errors import ApiError, validation_error
from netmon.aws.flowlogs import filterlang as fl
from netmon.aws.flowlogs import filterresolve as fr
from netmon.aws.flowlogs import filtersql as fs
from netmon.aws.flowlogs import names as nm
from netmon.aws.flowlogs import query as flq
from netmon.aws.flowlogs import search
from netmon.aws.flowlogs import settings as fls
from netmon.aws.flowlogs import sources as srcs
from netmon.flows import query as fq
from netmon.services.serialize import iso

SETTING = "flows_exposure_enabled"
PORTS_KEY = "cloud_traffic_exposure_sensitive_ports"
TOP_KEY = "cloud_traffic_exposure_top_sources"
# beyond the private ranges of `query.PRIVATE_NETS`: link-local, loopback, multicast and the
# unspecified address of both families (never "the Internet")
SPECIAL_NETS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "169.254.0.0/16",
        "127.0.0.0/8",
        "224.0.0.0/4",
        "0.0.0.0/32",
        "fe80::/10",
        "::1/128",
        "ff00::/8",
        "::/128",
    )
)
# a port means a service only for these protocols (ICMP & co. carry no port)
PORT_PROTOCOLS = (6, 17, 132)
PROTOCOL_WORDS = {v: k for k, v in fl.PROTOCOLS.items()}
# the base expression is written by the server: its own size never meets the user's limits
# (the user's filter and each row's search_q are checked against them)
INTERNAL_LIMITS = {
    "cloud_traffic_filter_max_chars": 1_000_000,
    "cloud_traffic_filter_max_terms": 100_000,
    "cloud_traffic_filter_max_depth": 1000,
    "cloud_traffic_filter_max_in_values": 1_000_000,
}
CSV_PAGE = 1000
CSV_HEADER = (
    "eni",
    "name",
    "instance_id",
    "subnet_id",
    "vpc_id",
    "protocol",
    "port",
    "sensitive",
    "public_sources",
    "records",
    "packets",
    "bytes",
    "accept_packets",
    "accept_bytes",
    "reject_packets",
    "reject_bytes",
    "first_seen",
    "last_seen",
    "top_sources",
    "more_sources",
    "search_q",
)
ACTION_WORD = {"accept": "ACCEPT", "reject": "REJECT"}


# ================================================================ the toggle
async def enabled(session: Any) -> bool:
    """The exposure view's toggle (setting `flows_exposure_enabled`, OFF by default)."""
    from netmon.services import settings as settings_svc

    return bool(await settings_svc.get(session, SETTING))


def disabled_error() -> ApiError:
    """`409 feature_disabled` naming the switch (the `cloud_traffic` feature is ON here)."""
    return ApiError(
        409,
        "feature_disabled",
        f"The Internet exposure view is turned off ({SETTING})",
        [{"feature": "cloud_traffic", "setting": SETTING}],
    )


async def require(session: Any) -> None:
    if not await enabled(session):
        raise disabled_error()


# ================================================================ public addresses
def _customer_nets(cfg: dict[str, Any]) -> list[Any]:
    out = []
    for b in cfg.get("cloud_traffic_cidr_blocks") or []:
        try:
            out.append(ipaddress.ip_network(str(b["cidr"]), strict=False))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def non_public(cfg: dict[str, Any]) -> list[Any]:
    """Every range whose sources are not "public", in a fixed order: the private ranges
    (`query.PRIVATE_NETS`), the special ranges, then the customer's named blocks that the first
    two do not already cover (fewer values in `search_q`, same meaning)."""
    base = [*flq.PRIVATE_NETS, *SPECIAL_NETS]
    out = list(base)
    seen = {str(n) for n in base}
    for n in _customer_nets(cfg):
        covered = any(n.version == b.version and n.subnet_of(b) for b in base)  # type: ignore[arg-type]
        if not covered and str(n) not in seen:
            out.append(n)
            seen.add(str(n))
    return out


def is_public(ip: str, cfg: dict[str, Any]) -> bool:
    """The same rule as the SQL of `base_expr`, for one address."""
    a = ipaddress.ip_address(ip)
    return not any(a.version == n.version and a in n for n in non_public(cfg))


def sensitive_ports(cfg: dict[str, Any]) -> list[int]:
    raw = cfg.get(PORTS_KEY, fls.DEFAULTS[PORTS_KEY])
    out: list[int] = []
    for p in raw if isinstance(raw, list) else []:
        try:
            v = int(p)
        except (TypeError, ValueError):
            continue
        if 1 <= v <= 65535 and v not in out:
            out.append(v)
    return out


def is_sensitive(protocol: int, port: int, ports: list[int]) -> bool:
    return protocol in PORT_PROTOCOLS and port in ports


# ================================================================ expressions
def _net_text(n: Any) -> str:
    return str(n.network_address) if n.prefixlen == n.max_prefixlen else str(n)


def base_expr(cfg: dict[str, Any], action: str | None) -> str:
    """`direction = in AND NOT src_ip IN (…)` (chunks of `cloud_traffic_filter_max_in_values`
    values) and the action term."""
    nets = [_net_text(n) for n in non_public(cfg)]
    per = max(1, fls.num(cfg, "cloud_traffic_filter_max_in_values"))
    parts = ["direction = in"]
    for i in range(0, len(nets), per):
        parts.append(f"NOT src_ip IN ({', '.join(nets[i : i + per])})")
    if action in ACTION_WORD:
        parts.append(f"action = {ACTION_WORD[action]}")
    return " AND ".join(parts)


def row_expr(base: str, eni: str, protocol: int, port: int, user: str | None) -> str:
    proto = PROTOCOL_WORDS.get(protocol, str(protocol))
    out = f"eni = {eni} AND protocol = {proto} AND dst_port = {port} AND {base}"
    return f"{out} AND ({user})" if user else out


def search_q(
    base: str, eni: str, protocol: int, port: int, user: str | None, cfg: dict[str, Any]
) -> tuple[str | None, str | None]:
    """(the row's filter, None) or (None, why it cannot be one): an ENI id that is not
    id-shaped, or an expression past the filter limits of the search (it would not open)."""
    if not fr.ID_RE["eni"].match(eni or ""):
        return None, "eni_id"
    expr = row_expr(base, eni, protocol, port, user)
    lim = {k: fls.num(cfg, k) for k in fl.DEFAULT_LIMITS}
    try:
        fl.parse(expr, lim)
    except fl.FilterInvalid as e:
        return None, (e.errors[0].code if e.errors else "filter_invalid")
    return expr, None


# ================================================================ the query
@dataclass
class Query:
    base: str  # the base expression (non-public ranges, direction, action)
    user: str | None  # the caller's filter, normalized (None: none)
    res: fr.Resolved  # the caller's filter, resolved
    w: search.Window
    cfg: dict[str, Any]
    action: str  # all | accept | reject


def parse_range(rt: Any, since: str | None, until: str | None) -> tuple[datetime, datetime]:
    """The page's range (default the last hour, ≤ the Flows page's 31 days); never floored, so
    the records search with the same `since` / `until` sees the same records."""
    try:
        u = fq.parse_time(until, "until") or rt.clock.now()
        s = fq.parse_time(since, "since") or (u - fq.DEFAULT_RANGE)
    except fq.QueryError as exc:
        raise validation_error(["query", exc.loc], exc.msg) from None
    if s >= u:
        raise validation_error(["query", "since"], "must be before until")
    if u - s > fq.RANGE_MAX:
        hours = int(fq.RANGE_MAX.total_seconds() // 3600)
        raise validation_error(["query", "since"], f"the range is limited to {hours} hours")
    return s, u


async def prepare(
    rt: Any,
    session: Any,
    cfg: dict[str, Any],
    *,
    since: datetime,
    until: datetime,
    action: str,
    filter_: str | None,
) -> Query:
    res = await search.check(rt, session, filter_, cfg)  # the caller's positions in errors
    user = fl.normalized(res.ast) if res.ast is not None else None
    return Query(
        base_expr(cfg, action),
        user,
        res,
        search.window(rt, cfg, since, until),
        cfg,
        action,
    )


def where(q: Query) -> tuple[str, dict[str, Any]]:
    """The WHERE over `cloud_traffic_records r` of the base expression AND the caller's filter (as
    `search.where` builds the records search's: range, `log_status = 0`, the compiled filter)."""
    base = fl.parse(q.base, INTERNAL_LIMITS)
    p = fs.Params()
    cond, _ = fs.compile(base.ast, params=p)
    parts = ["r.start_ts >= :since", "r.start_ts < :until", "r.log_status = 0", cond]
    if q.res.ast is not None:
        user, _ = fs.compile(q.res.ast, params=p)
        parts.append(user)
    return " AND ".join(parts), {**p.values, "since": q.w.records_since, "until": q.w.until}


# the matched records with their target ENI (an exporter's cloud key + the capturing if-index
# name exactly one ENI: UNIQUE (cloud_key, if_index)); `eni = <id>` of the search language
# resolves to the same (exporter, if-index) pairs
MATCHED = (
    "SELECT i.eni_id AS eni, r.protocol, r.dst_port AS port, r.src_ip, r.action, r.packets, "
    "r.bytes, r.start_ts, r.end_ts FROM cloud_traffic_records r "
    "JOIN flow_exporters e ON e.id = r.exporter_id "
    "JOIN cloud_traffic_interfaces i ON i.cloud_key = e.cloud_key AND i.if_index = r.if_index "
    "WHERE {cond}"
)
_GROUPS = (
    "WITH m AS ({matched}), g AS ("
    "SELECT eni, protocol, port, (protocol = ANY(:pp) AND port = ANY(:sens)) AS sensitive, "
    "count(DISTINCT src_ip) AS srcs, count(*) AS n, sum(packets) AS pk, sum(bytes) AS byt, "
    "coalesce(sum(packets) FILTER (WHERE action = 1), 0) AS ap, "
    "coalesce(sum(bytes) FILTER (WHERE action = 1), 0) AS ab, "
    "coalesce(sum(packets) FILTER (WHERE action = 2), 0) AS rp, "
    "coalesce(sum(bytes) FILTER (WHERE action = 2), 0) AS rb, "
    "min(start_ts) AS first_ts, max(end_ts) AS last_ts FROM m GROUP BY eni, protocol, port) "
    "SELECT * FROM g{after} "
    "ORDER BY NOT sensitive, -srcs, -byt, eni, protocol, port LIMIT :lim"
)
_AFTER = (
    " WHERE (NOT sensitive, -srcs, -byt, eni, protocol, port) > "
    "(CAST(:k1 AS boolean), CAST(:k2 AS bigint), CAST(:k3 AS numeric), CAST(:k4 AS text), "
    "CAST(:k5 AS smallint), CAST(:k6 AS integer))"
)
_TOP = (
    "WITH m AS ({matched} AND (i.eni_id, r.protocol, r.dst_port) IN (SELECT * FROM "
    "unnest(CAST(:ke AS text[]), CAST(:kp AS smallint[]), CAST(:kq AS integer[])))) "
    "SELECT eni, protocol, port, ip, p, b, acc, rej FROM ("
    "SELECT eni, protocol, port, host(src_ip) AS ip, sum(packets) AS p, sum(bytes) AS b, "
    "bool_or(action = 1) AS acc, bool_or(action = 2) AS rej, row_number() OVER ("
    "PARTITION BY eni, protocol, port ORDER BY sum(packets) DESC, sum(bytes) DESC, src_ip) AS rn "
    "FROM m GROUP BY eni, protocol, port, src_ip) t WHERE rn <= :n "
    "ORDER BY eni, protocol, port, rn"
)


def _key(g: Any) -> dict[str, Any]:
    return {
        "k1": not bool(g.sensitive),
        "k2": -int(g.srcs),
        "k3": -int(g.byt),
        "k4": str(g.eni),
        "k5": int(g.protocol),
        "k6": int(g.port),
    }


async def groups(
    rt: Any, q: Query, *, limit: int, after: dict[str, Any] | None = None
) -> tuple[list[Any], dict[tuple[str, int, int], list[Any]], bool]:
    """(group rows, their top sources, more groups exist) of one page, through the guard: the
    groups in the answer's order (sensitive first, then distinct public sources, then bytes)."""
    cond, params = where(q)
    matched = MATCHED.format(cond=cond)
    sql = _GROUPS.format(matched=matched, after=_AFTER if after else "")
    ports = sensitive_ports(q.cfg)
    n = fls.num(q.cfg, TOP_KEY)
    async with search.guard(rt, q.cfg) as s:
        rows = (
            await s.execute(
                text(sql),
                {
                    **params,
                    **(after or {}),
                    "pp": list(PORT_PROTOCOLS),
                    "sens": ports,
                    "lim": int(limit) + 1,
                },
            )
        ).all()
        more = len(rows) > limit
        rows = rows[:limit]
        top: dict[tuple[str, int, int], list[Any]] = {}
        if rows:
            for t in await s.execute(
                text(_TOP.format(matched=matched)),
                {
                    **params,
                    "ke": [str(g.eni) for g in rows],
                    "kp": [int(g.protocol) for g in rows],
                    "kq": [int(g.port) for g in rows],
                    "n": n,
                },
            ):
                top.setdefault((str(t.eni), int(t.protocol), int(t.port)), []).append(t)
    return rows, top, more


# ================================================================ rows → API items
def _mix(acc: bool, rej: bool) -> str:
    if acc and rej:
        return "mixed"
    if acc:
        return "accept"
    return "reject" if rej else "none"


async def targets(session: Any, names: nm.Names, enis: list[str]) -> dict[str, dict[str, Any]]:
    """{eni: {eni, instance_id, name, subnet_id, vpc_id}} from the flow interfaces (the newest
    row of an ENI) and the inventory (names: untrusted text written by others)."""
    out: dict[str, dict[str, Any]] = {
        e: {"eni": e, "instance_id": None, "name": None, "subnet_id": None, "vpc_id": None}
        for e in enis
    }
    if not enis:
        return out
    for r in await session.execute(
        text(
            "SELECT i.eni_id, i.instance_id, i.subnet_id, coalesce(i.vpc_id, (SELECT "
            "max(e.vpc_id) FROM flow_exporters e WHERE e.cloud_key = i.cloud_key)) AS vpc_id "
            "FROM cloud_traffic_interfaces i WHERE i.eni_id = ANY(:e) ORDER BY i.last_seen, "
            "i.cloud_key"
        ),
        {"e": enis},
    ):
        t = out[str(r.eni_id)]
        t["instance_id"] = r.instance_id or t["instance_id"]
        t["subnet_id"] = r.subnet_id or t["subnet_id"]
        t["vpc_id"] = r.vpc_id or t["vpc_id"]
    refs = await names.resolve_enis(enis)
    for e, t in out.items():
        ref = refs.get(e)
        if ref is None:
            continue
        t["subnet_id"] = t["subnet_id"] or getattr(ref, "subnet_id", None)
        t["vpc_id"] = t["vpc_id"] or getattr(ref, "vpc_id", None)
        if getattr(ref, "owner_kind", None) == "ec2_instance":
            t["instance_id"] = t["instance_id"] or getattr(ref, "owner_id", None)
    found = await names.names([x for t in out.values() for x in (t["instance_id"], t["eni"]) if x])
    for t in out.values():
        t["name"] = (found.get(t["instance_id"]) if t["instance_id"] else None) or found.get(
            t["eni"]
        )
    return out


async def items(
    session: Any,
    q: Query,
    names: nm.Names,
    rows: list[Any],
    top: dict[tuple[str, int, int], list[Any]],
) -> list[dict[str, Any]]:
    from netmon.flows.services import PROTO_NAMES

    tg = await targets(session, names, sorted({str(g.eni) for g in rows}))
    out = []
    for g in rows:
        eni, proto, port = str(g.eni), int(g.protocol), int(g.port)
        tops = [
            {
                "ip": t.ip,
                "packets": int(t.p),
                "bytes": int(t.b),
                "action_mix": _mix(bool(t.acc), bool(t.rej)),
            }
            for t in top.get((eni, proto, port), [])
        ]
        sq, why = search_q(q.base, eni, proto, port, q.user, q.cfg)
        out.append(
            {
                "target": dict(tg[eni]),
                "protocol": proto,
                "protocol_name": PROTO_NAMES.get(proto),
                "port": port,
                "sensitive": bool(g.sensitive),
                "public_sources": int(g.srcs),
                "records": int(g.n),
                "packets": int(g.pk),
                "bytes": int(g.byt),
                "accept": {"packets": int(g.ap), "bytes": int(g.ab)},
                "reject": {"packets": int(g.rp), "bytes": int(g.rb)},
                "first_seen": iso(g.first_ts),
                "last_seen": iso(g.last_ts),
                "top_sources": tops,
                "more_sources": int(g.srcs) - len(tops),
                "search_q": sq,
                "search_q_reason": why,
            }
        )
    return out


def stored(sources: list[dict[str, Any]]) -> bool:
    """Any source stores records now, or stored some still inside the retention."""
    return any(s["raw_store"] or s["records_from"] for s in sources)


async def answer(
    rt: Any,
    session: Any,
    *,
    since: str | None,
    until: str | None,
    action: str,
    filter_: str | None,
) -> dict[str, Any]:
    """`GET /api/flows/cloud/exposure` (api.md § [exposure])."""
    cfg = await fls.load(session)
    s, u = parse_range(rt, since, until)
    q = await prepare(rt, session, cfg, since=s, until=u, action=action, filter_=filter_)
    now = rt.clock.now()
    meta = await search.meta(session, cfg, q.w, now)
    names = nm.names_for(rt, cfg)
    cap = fls.num(cfg, "cloud_traffic_search_page_max")
    reason = None if stored(meta["sources"]) else "no_records_stored"
    rows: list[Any] = []
    top: dict[tuple[str, int, int], list[Any]] = {}
    more = False
    if reason is None:
        rows, top, more = await groups(rt, q, limit=cap)
    src_rows = await srcs.list_rows(session)
    return {
        "since": iso(s),
        "until": iso(u),
        **meta,
        "action": action,
        "reason": reason,
        "items": await items(session, q, names, rows, top),
        "truncated": more,
        "row_cap": cap,
        "row_cap_setting": "cloud_traffic_search_page_max",
        "top_sources_n": fls.num(cfg, TOP_KEY),
        "sensitive_ports": sensitive_ports(cfg),
        "filter": fr.info(q.res),
        "names": names.state,
        "untrusted_fields": ["items.target.name"],
        "degraded": flq.degraded(src_rows, s, u),
    }


# ================================================================ CSV
def csv_name(since: datetime, until: datetime) -> str:
    f = "%Y%m%dT%H%MZ"
    return (
        f"flow-exposure-{since.astimezone(UTC).strftime(f)}-{until.astimezone(UTC).strftime(f)}.csv"
    )


def _tops_text(tops: list[dict[str, Any]]) -> str:
    return "; ".join(
        f"{t['ip']} packets={t['packets']} bytes={t['bytes']} {t['action_mix']}" for t in tops
    )


def csv_rows(its: list[dict[str, Any]]) -> list[list[Any]]:
    return [
        [
            i["target"]["eni"],
            i["target"]["name"],
            i["target"]["instance_id"],
            i["target"]["subnet_id"],
            i["target"]["vpc_id"],
            i["protocol_name"] or i["protocol"],
            i["port"],
            "yes" if i["sensitive"] else "no",
            i["public_sources"],
            i["records"],
            i["packets"],
            i["bytes"],
            i["accept"]["packets"],
            i["accept"]["bytes"],
            i["reject"]["packets"],
            i["reject"]["bytes"],
            i["first_seen"],
            i["last_seen"],
            _tops_text(i["top_sources"]),
            i["more_sources"],
            i["search_q"],
        ]
        for i in its
    ]


async def csv_chunks(
    rt: Any, q: Query, *, max_rows: int, cancelled: Any = None
) -> AsyncIterator[tuple[str, int, bool]]:
    """(text, rows, truncated) chunks: the BOM + header first, then pages of `CSV_PAGE` rows in
    the answer's order (keyset on it), each page through the guard; cancel between pages; stops
    at `max_rows` (truncated = more exist)."""
    from netmon.services.audit import BOM, csv_line

    yield BOM + csv_line(list(CSV_HEADER)), 0, False
    done = 0
    after: dict[str, Any] | None = None
    while done < max_rows:
        if cancelled is not None and cancelled():
            return
        n = min(CSV_PAGE, max_rows - done)
        rows, top, more = await groups(rt, q, limit=n, after=after)
        if not rows:
            return
        async with rt.sessionmaker() as session:
            its = await items(session, q, nm.names_for(rt, q.cfg), rows, top)
        done += len(rows)
        after = _key(rows[-1])
        trunc = more and done >= max_rows
        yield "".join(csv_line(x) for x in csv_rows(its)), len(rows), trunc
        if not more:
            return


def export_audit(
    filter_: str | None,
    since: datetime,
    until: datetime,
    action: str,
    rows: int,
    mode: str,
    truncated: bool,
) -> dict[str, Any]:
    """The `flow_exposure.export` audit details: the request and the row count, never content."""
    return {
        "filter": [None, filter_ or ""],  # bounded by cloud_traffic_filter_max_chars (parsed)
        "since": [None, iso(since)],
        "until": [None, iso(until)],
        "action": [None, action or "all"],
        "rows": [None, int(rows)],
        "mode": [None, mode],
        "truncated": [None, bool(truncated)],
    }
