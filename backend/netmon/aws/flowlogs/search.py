"""[1.10.0 search] Searches over the record store (architecture § 15.2.26 / § 15.2.27).

- `guard`: every records query, suggestion and export page runs in its own READ ONLY transaction
  with `statement_timeout` set locally (`cloud_traffic_search_timeout_ms`, or the suggest timeout)
  under a process-wide semaphore of `cloud_traffic_search_concurrency`; a cancelled statement →
  `503 search_timeout`, no slot within the timeout → `503 search_busy`.
- SQL: fixed fragments from this module and `filtersql` only (columns, operators, `ORDER BY`
  from enums); every value is a bind parameter.
- The basis rule: a filter with `FilterInfo.coarse` is served by the existing summary handlers
  (`api_flows`); any other filter by the functions here, over the records inside the retention
  (`records_since`, `clipped`); summaries sum the `counted` rows only.
- Names in answers through one `Names` batch per answer (never a wait beyond the lookup
  timeout); the source NAME only (never bucket, prefix, log group, connection or access)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import hashlib
import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from netmon.api.errors import ApiError, validation_error
from netmon.aws.flowlogs import filterlang as fl
from netmon.aws.flowlogs import filterresolve as fr
from netmon.aws.flowlogs import filtersql as fs
from netmon.aws.flowlogs import names as nm
from netmon.aws.flowlogs import query as flq
from netmon.aws.flowlogs import rawrows, rawstore
from netmon.aws.flowlogs import settings as fls
from netmon.aws.flowlogs import sources as srcs
from netmon.flows import query as fq
from netmon.services.serialize import iso

LEGACY = ("account_id", "region", "vpc_id", "subnet_id", "eni_id", "source_id")
CANCELLED = "57014"  # query_canceled (statement_timeout)
ACTION_OUT = {1: "accept", 2: "reject"}
DIRECTION_OUT = {1: "in", 2: "out"}
FLOW_DIRECTION_OUT = {1: "ingress", 2: "egress"}
STATUS_OUT = {0: "ok", 1: "nodata", 2: "skipdata"}
RECORD_COLS = (
    "r.id, r.start_ts, r.end_ts, r.source_id, r.exporter_id, r.if_index, host(r.src_ip) AS src_ip, "
    "host(r.dst_ip) AS dst_ip, r.src_port, r.dst_port, r.protocol, r.packets, r.bytes, r.action, "
    "r.direction, r.counted, r.log_status, r.tcp_flags, r.flow_direction, "
    "host(r.pkt_src_ip) AS pkt_src_ip, host(r.pkt_dst_ip) AS pkt_dst_ip"
)
ORDER = {"desc": "r.start_ts DESC, r.id DESC", "asc": "r.start_ts ASC, r.id ASC"}
KEYSET = {"desc": "(r.start_ts, r.id) < (:ct, :ci)", "asc": "(r.start_ts, r.id) > (:ct, :ci)"}
CSV_HEADER = (
    "start",
    "end",
    "source",
    "account",
    "region",
    "vpc",
    "subnet",
    "eni",
    "instance",
    "src_ip",
    "src_name",
    "src_port",
    "dst_ip",
    "dst_name",
    "dst_port",
    "protocol",
    "action",
    "direction",
    "flow_direction",
    "tcp_flags",
    "packets",
    "bytes",
    "log_status",
    "pkt_src_ip",
    "pkt_dst_ip",
)
EXPORT_PAGE = 2000


# ================================================================ errors / filter checks
ERRORS_KEY = "cloud_traffic_filter_errors_max"  # [1.10.0] was FilterInvalid's own cut (20)


def filter_invalid(e: fl.FilterInvalid, cfg: dict[str, Any] | None = None) -> ApiError:
    """422 `filter_invalid`: at most `cloud_traffic_filter_errors_max` errors in `details`; when
    there were more, the error object says how many (`details_total`, additive)."""
    first = e.errors[0].message.split(" (did you mean")[0] if e.errors else "Invalid filter"
    mx = fls.num(cfg or {}, ERRORS_KEY)
    err = ApiError(422, "filter_invalid", first, [x.out() for x in e.errors[:mx]])
    if len(e.errors) > mx:
        err.extra["details_total"] = len(e.errors)
    return err


async def check(rt: Any, session: Any, text_: str | None, cfg: dict[str, Any]) -> fr.Resolved:
    """Parse and resolve (422 `filter_invalid`). A missing filter is the empty one."""
    lim = {k: fls.num(cfg, k) for k in fl.DEFAULT_LIMITS}
    try:
        parsed = fl.parse(text_ or "", lim)
        return await fr.resolve(rt, session, parsed, cfg)
    except fl.FilterInvalid as e:
        raise filter_invalid(e, cfg) from None


def is_empty(text_: str | None) -> bool:
    return not (text_ or "").strip()


def refuse_legacy(f: dict[str, Any]) -> None:
    """`filter` together with the legacy cloud filters → 422 (one way to say a filter)."""
    if any(f.get(k) not in (None, "") for k in LEGACY):
        raise validation_error(
            ["query", "filter"],
            "use either filter or account_id / region / vpc_id / subnet_id / eni_id / source_id",
        )


# ================================================================ the guard
# [ש6 flows] a deadline (time.monotonic()) for the guards opened in this context: each guard's
# statement timeout and slot wait are at most the time left until it. The assistant's tools set
# it to their own deadline minus a margin, so the database ends a long query first
# (`search_timeout`, slot and connection released) before the tool's timeout would cancel it.
# None (the default: every page / API request) = the setting alone, unchanged.
DEADLINE: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "flow_search_deadline", default=None
)
MIN_TIMEOUT_MS = 100  # a guard opened at (or past) the deadline still gets a short try


def _slots(rt: Any, n: int) -> asyncio.Semaphore:
    cur = getattr(rt, "flow_search_slots", None)
    if cur is None or cur[0] != n:
        cur = (n, asyncio.Semaphore(n))
        rt.flow_search_slots = cur
    return cur[1]


def timeout_error(ms: int, setting: str) -> ApiError:
    return ApiError(
        503,
        "search_timeout",
        f"Narrow the time range or the filter, or raise {setting}.",
        [{"timeout_ms": ms, "setting": setting}],
    )


@contextlib.asynccontextmanager
async def guard(rt: Any, cfg: dict[str, Any], *, suggest: bool = False) -> AsyncIterator[Any]:
    """A read-only session with a local statement timeout, under the concurrency limit."""
    setting = "cloud_traffic_suggest_timeout_ms" if suggest else "cloud_traffic_search_timeout_ms"
    ms = fls.num(cfg, setting)
    deadline = DEADLINE.get()
    if deadline is not None:
        left = int((deadline - time.monotonic()) * 1000)
        ms = min(ms, max(MIN_TIMEOUT_MS, left))
    sem = _slots(rt, fls.num(cfg, "cloud_traffic_search_concurrency"))
    try:
        await asyncio.wait_for(sem.acquire(), ms / 1000)
    except TimeoutError:
        raise ApiError(
            503,
            "search_busy",
            "Too many flow searches are running; try again, or raise "
            "cloud_traffic_search_concurrency.",
            [{"setting": "cloud_traffic_search_concurrency"}],
        ) from None
    try:
        async with rt.sessionmaker() as s:
            try:
                await s.execute(text("SET TRANSACTION READ ONLY"))
                await s.execute(
                    text("SELECT set_config('statement_timeout', :v, true)"), {"v": str(int(ms))}
                )
                yield s
            except DBAPIError as exc:
                if rawstore.pg_code(exc) == CANCELLED:
                    raise timeout_error(ms, setting) from None
                raise
            finally:
                with contextlib.suppress(Exception):
                    await s.rollback()
    finally:
        sem.release()


# ================================================================ scope of a records query
@dataclass
class Window:
    since: datetime  # requested
    until: datetime
    records_since: datetime  # max(since, now − retention)
    clipped: bool
    retention_h: int


def window(rt: Any, cfg: dict[str, Any], since: datetime, until: datetime) -> Window:
    ret = rawstore.retention_h(cfg)
    boundary = rt.clock.now() - timedelta(hours=ret)
    return Window(since, until, max(since, boundary), since < boundary, ret)


def where(
    res: fr.Resolved, w: Window, *, action: str | None, symmetric: bool
) -> tuple[str, dict[str, Any]]:
    """The WHERE of a records query (status rows excluded) and its parameters."""
    p = fs.Params()
    cond, _ = fs.compile(res.ast, params=p)
    if symmetric and res.ast is not None:
        mirrored, _ = fs.compile(fl.mirror(res.ast), params=p)
        cond = f"({cond} OR {mirrored})"
    parts = ["r.start_ts >= :since", "r.start_ts < :until", "r.log_status = 0", cond]
    params: dict[str, Any] = {**p.values, "since": w.records_since, "until": w.until}
    if action in ("accept", "reject"):
        parts.append("r.action = :act")
        params["act"] = fs.ACTION[action]
    return " AND ".join(parts), params


async def sources_meta(session: Any, cfg: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
    boundary = now - timedelta(hours=rawstore.retention_h(cfg))
    out = []
    for r in await srcs.list_rows(session):
        first = rawstore.parse_time(rawstore.raw_stats(r.get("stats")).get("first_stored_at"))
        out.append(
            {
                "id": r["id"],
                "name": r["name"],
                "raw_store": bool(r.get("raw_store")),
                "records_from": iso(max(first, boundary)) if first is not None else None,
                "deleted": False,
            }
        )
    return out


async def meta(session: Any, cfg: dict[str, Any], w: Window, now: datetime) -> dict[str, Any]:
    return {
        "records_since": iso(w.records_since),
        "clipped": w.clipped,
        "retention_h": w.retention_h,
        "sources": await sources_meta(session, cfg, now),
    }


# ================================================================ records → API rows
class Decorator:
    """Account / region / VPC / subnet / ENI / instance and names of a batch of record rows."""

    def __init__(self, rt: Any, session: Any, cfg: dict[str, Any]) -> None:
        self.rt = rt
        self.session = session
        self.names = nm.names_for(rt, cfg)
        self.services = None

    async def rows(self, rows: list[Any]) -> list[dict[str, Any]]:
        from netmon.flows.services import proto_name

        s = self.session
        eids = sorted({int(r.exporter_id) for r in rows})
        ex = await flq.exporter_rows(s, "id = ANY(:i)", {"i": eids}) if eids else {}
        cks = sorted({e["cloud_key"] for e in ex.values()})
        ifs: dict[tuple[str, int], Any] = {}
        if cks:
            for r in await s.execute(
                text(
                    "SELECT cloud_key, if_index, eni_id, subnet_id, instance_id, vpc_id, "
                    "account_id, region FROM cloud_traffic_interfaces WHERE cloud_key = ANY(:k)"
                ),
                {"k": cks},
            ):
                ifs[(str(r.cloud_key), int(r.if_index))] = r
        srcnames = {int(r["id"]): r["name"] for r in await srcs.list_rows(s)}
        base = []
        for r in rows:
            e = ex.get(int(r.exporter_id)) or {}
            i = ifs.get((e.get("cloud_key"), int(r.if_index))) if r.if_index else None
            vpc = e.get("vpc_id") or (i.vpc_id if i is not None else None)
            base.append(
                {
                    "r": r,
                    "account": (str(e.get("account_id") or "").strip() or None)
                    or (str(i.account_id).strip() if i is not None and i.account_id else None),
                    "region": e.get("region") or (i.region if i is not None else None),
                    "vpc": vpc,
                    "subnet": i.subnet_id if i is not None else None,
                    "eni": i.eni_id if i is not None else None,
                    "instance": i.instance_id if i is not None else None,
                }
            )
        enis = await self.names.resolve_enis([b["eni"] for b in base if b["eni"]])
        for b in base:
            ref = enis.get(b["eni"]) if b["eni"] else None
            if ref is not None:
                b["subnet"] = b["subnet"] or getattr(ref, "subnet_id", None)
                if getattr(ref, "owner_kind", None) == "ec2_instance":
                    b["instance"] = b["instance"] or getattr(ref, "owner_id", None)
        ids = [x for b in base for x in (b["vpc"], b["subnet"], b["instance"], b["eni"]) if x]
        names = await self.names.names(ids)
        pairs = [
            (ip, b["vpc"]) for b in base if b["vpc"] for ip in (b["r"].src_ip, b["r"].dst_ip) if ip
        ]
        ipref = await self.names.resolve_ips(pairs)
        out = []
        for b in base:
            r = b["r"]
            src = ipref.get((r.src_ip, b["vpc"])) if r.src_ip and b["vpc"] else None
            dst = ipref.get((r.dst_ip, b["vpc"])) if r.dst_ip and b["vpc"] else None
            proto = int(r.protocol)
            out.append(
                {
                    "id": str(r.id),
                    "start": iso(r.start_ts),
                    "end": iso(r.end_ts),
                    "source_id": int(r.source_id),
                    "source_name": srcnames.get(int(r.source_id)),
                    "account_id": b["account"],
                    "region": b["region"],
                    "vpc_id": b["vpc"],
                    "subnet_id": b["subnet"],
                    "eni_id": b["eni"],
                    "instance_id": b["instance"],
                    "eni_name": names.get(b["eni"]) if b["eni"] else None,
                    "instance_name": names.get(b["instance"]) if b["instance"] else None,
                    "subnet_name": names.get(b["subnet"]) if b["subnet"] else None,
                    "vpc_name": names.get(b["vpc"]) if b["vpc"] else None,
                    "src_ip": r.src_ip,
                    "src_port": int(r.src_port),
                    "src_name": getattr(src, "name", None),
                    "dst_ip": r.dst_ip,
                    "dst_port": int(r.dst_port),
                    "dst_name": getattr(dst, "name", None),
                    "protocol": proto,
                    "protocol_name": proto_name(proto) if proto in _NAMED_PROTOS else None,
                    "action": ACTION_OUT.get(int(r.action)),
                    "direction": DIRECTION_OUT.get(int(r.direction)),
                    "flow_direction": FLOW_DIRECTION_OUT.get(r.flow_direction),
                    "tcp_flags": r.tcp_flags,
                    "tcp_flag_names": rawrows.tcp_flag_names(r.tcp_flags),
                    "pkt_src_ip": r.pkt_src_ip,
                    "pkt_dst_ip": r.pkt_dst_ip,
                    "packets": int(r.packets),
                    "bytes": int(r.bytes),
                    "log_status": STATUS_OUT.get(int(r.log_status), "ok"),
                    "counted": bool(r.counted),
                }
            )
        return out


def _named_protos() -> set[int]:
    from netmon.flows.services import PROTO_NAMES

    return set(PROTO_NAMES)


_NAMED_PROTOS = _named_protos()


# ================================================================ records page + cursor
def _hash(res: fr.Resolved, w: Window, action: str | None, symmetric: bool, order: str) -> str:
    blob = json.dumps(
        [
            fl.normalized(res.ast),
            w.since.isoformat(),
            w.until.isoformat(),
            action or "all",
            bool(symmetric),
            order,
        ],
        separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def encode_cursor(t: datetime, i: int, order: str, h: str) -> str:
    raw = json.dumps({"t": t.isoformat(), "i": int(i), "o": order, "h": h}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(c: str, order: str, h: str) -> tuple[datetime, int]:
    bad = validation_error(["query", "cursor"], "the cursor belongs to another query")
    try:
        doc = json.loads(base64.urlsafe_b64decode(c + "=" * (-len(c) % 4)))
        t = datetime.fromisoformat(doc["t"])
        i = int(doc["i"])
        if doc.get("o") != order or doc.get("h") != h or t.tzinfo is None:
            raise bad
        return t, i
    except ApiError:
        raise
    except Exception:  # noqa: BLE001 - any malformed cursor
        raise bad from None


def parse_range(since: str | None, until: str | None) -> tuple[datetime, datetime]:
    """`since` and `until` both required (records, CSV)."""
    try:
        s = fq.parse_time(since, "since")
        u = fq.parse_time(until, "until")
    except fq.QueryError as exc:
        raise validation_error(["query", exc.loc], exc.msg) from None
    if s is None:
        raise validation_error(["query", "since"], "required")
    if u is None:
        raise validation_error(["query", "until"], "required")
    if s >= u:
        raise validation_error(["query", "since"], "must be before until")
    return s, u


async def page(
    rt: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    *,
    action: str | None,
    symmetric: bool,
    order: str,
    limit: int,
    after: tuple[datetime, int] | None,
) -> tuple[list[Any], bool]:
    """(record rows, has_more) of one keyset page, through the guard."""
    cond, params = where(res, w, action=action, symmetric=symmetric)
    if after is not None:
        cond += " AND " + KEYSET[order]
        params.update(ct=after[0], ci=after[1])
    params["lim"] = int(limit) + 1
    async with guard(rt, cfg) as s:
        rows = (
            await s.execute(
                text(
                    f"SELECT {RECORD_COLS} FROM cloud_traffic_records r WHERE {cond} "  # noqa: S608
                    f"ORDER BY {ORDER[order]} LIMIT :lim"
                ),
                params,
            )
        ).all()
    return rows[:limit], len(rows) > limit


async def records(
    rt: Any,
    session: Any,
    *,
    filter_: str | None,
    since: str | None,
    until: str | None,
    action: str,
    symmetric: bool,
    order: str,
    limit: int,
    cursor: str | None,
) -> dict[str, Any]:
    cfg = await fls.load(session)
    mx = fls.num(cfg, "cloud_traffic_search_page_max")
    if not 1 <= limit <= mx:
        raise validation_error(
            ["query", "limit"], f"must be 1-{mx} (cloud_traffic_search_page_max)"
        )
    s, u = parse_range(since, until)
    res = await check(rt, session, filter_, cfg)
    w = window(rt, cfg, s, u)
    act = None if action == "all" else action
    h = _hash(res, w, act, symmetric, order)
    after = decode_cursor(cursor, order, h) if cursor else None
    rows, more = await page(
        rt, cfg, res, w, action=act, symmetric=symmetric, order=order, limit=limit, after=after
    )
    dec = Decorator(rt, session, cfg)
    items = await dec.rows(rows)
    nxt = encode_cursor(rows[-1].start_ts, rows[-1].id, order, h) if more and rows else None
    now = rt.clock.now()
    src_rows = await srcs.list_rows(session)
    return {
        "since": iso(s),
        "until": iso(u),
        **(await meta(session, cfg, w, now)),
        "order": order,
        "items": items,
        "next_cursor": nxt,
        "has_more": bool(more),
        "filter": fr.info(res),
        "names": dec.names.state,
        "degraded": flq.degraded(src_rows, s, u),
    }


# ================================================================ records-basis summaries
async def _answer(
    rt: Any,
    session: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    out: dict[str, Any],
    names_state: str,
) -> dict[str, Any]:
    rng = fq.Range(w.since, w.until, "records")
    out = await flq.decorate(rt, session, out, flq.Scope(), rng, names_state)
    out.update(await meta(session, cfg, w, rt.clock.now()))
    out["filter"] = fr.info(res)
    return out


def _dir_cond(direction: str | None) -> str:
    """`in` = sent by the ENI (egress + unknown), `out` = received (ingress)."""
    if direction == "in":
        return " AND r.direction <> 1"
    if direction == "out":
        return " AND r.direction = 1"
    return ""


async def talkers(
    rt: Any,
    session: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    *,
    action: str | None,
    side: str,
    limit: int,
    group: str,
    direction: str | None,
) -> dict[str, Any]:
    cond, params = where(res, w, action=action, symmetric=False)
    cond += " AND r.counted" + _dir_cond(direction)
    sides = {"src": ["src"], "dst": ["dst"], "both": ["src", "dst"]}[side]
    rel = " UNION ALL ".join(
        f"SELECT COALESCE(r.pkt_{x}_ip, r.{x}_ip) AS ip, r.bytes, r.packets FROM "  # noqa: S608
        f"cloud_traffic_records r WHERE {cond}"
        for x in sides
    )
    lim = " ORDER BY b DESC, p DESC, ip LIMIT :lim" if group == "ip" else ""
    async with guard(rt, cfg) as s:
        total = int(
            (
                await s.execute(text(f"SELECT coalesce(sum(bytes), 0) FROM ({rel}) t"), params)
            ).scalar()
            or 0
        )
        rows = (
            await s.execute(
                text(
                    "SELECT host(ip) AS ip, sum(bytes) AS b, sum(packets) AS p, count(*) AS f "
                    f"FROM ({rel}) t GROUP BY ip{lim}"
                ),
                {**params, "lim": limit},
            )
        ).all()
    names = nm.names_for(rt, cfg)
    cks = sorted({e["cloud_key"] for e in (await flq.exporter_rows(session)).values()})
    items = await flq.talker_items(
        session, rows, cks, group=group, cfg=cfg, names=names, limit=limit
    )
    out = fq._top_out(fq.Range(w.since, w.until, "records"), total, items)  # noqa: SLF001
    return await _answer(rt, session, cfg, res, w, out, names.state)


async def applications(
    rt: Any,
    session: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    *,
    action: str | None,
    limit: int,
    services: Any,
    direction: str | None,
) -> dict[str, Any]:
    cond, params = where(res, w, action=action, symmetric=False)
    cond += " AND r.counted" + _dir_cond(direction)
    acc: dict[tuple[int, int], list[int]] = {}
    total = 0
    async with guard(rt, cfg) as s:
        stream = await s.stream(
            text(
                "SELECT r.protocol, r.src_port, r.dst_port, sum(r.bytes) AS b, "
                f"sum(r.packets) AS p, count(*) AS f FROM cloud_traffic_records r WHERE {cond} "  # noqa: S608
                "GROUP BY 1, 2, 3"
            ),
            params,
        )
        async for part in stream.partitions(10_000):
            for r in part:
                proto = int(r.protocol)
                port = services.service_port(proto, int(r.src_port), int(r.dst_port))
                a = acc.setdefault((proto, port), [0, 0, 0])
                a[0] += int(r.b)
                a[1] += int(r.p)
                a[2] += int(r.f)
                total += int(r.b)
    top = sorted(acc.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0][0], kv[0][1]))[:limit]
    items = [
        {
            "key": services.key(proto, port),
            "label": services.label(proto, port),
            "protocol": proto,
            "port": port,
            "app": services.app_name(proto, port),
            "bytes": v[0],
            "packets": v[1],
            "flows": v[2],
        }
        for (proto, port), v in top
    ]
    out = fq._top_out(fq.Range(w.since, w.until, "records"), total, items)  # noqa: SLF001
    return await _answer(rt, session, cfg, res, w, out, "ids")


async def conversations(
    rt: Any,
    session: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    *,
    action: str | None,
    limit: int,
    services: Any,
    direction: str | None,
) -> dict[str, Any]:
    from netmon.flows.services import proto_name

    cond, params = where(res, w, action=action, symmetric=False)
    cond += " AND r.counted" + _dir_cond(direction)
    async with guard(rt, cfg) as s:
        total = int(
            (
                await s.execute(
                    text(
                        "SELECT coalesce(sum(r.bytes), 0) FROM cloud_traffic_records r WHERE "
                        f"{cond}"
                    ),  # noqa: S608
                    params,
                )
            ).scalar()
            or 0
        )
        rows = (
            await s.execute(
                text(
                    "SELECT r.exporter_id, CASE WHEN r.direction = 1 THEN 0 ELSE r.if_index END "
                    "AS in_if, CASE WHEN r.direction = 1 THEN r.if_index ELSE 0 END AS out_if, "
                    "host(r.src_ip) AS src, host(r.dst_ip) AS dst, r.protocol, r.src_port, "
                    "r.dst_port, sum(r.bytes) AS b, sum(r.packets) AS p, count(*) AS f FROM "
                    f"cloud_traffic_records r WHERE {cond} GROUP BY 1, 2, 3, 4, 5, 6, 7, 8 "  # noqa: S608
                    "ORDER BY b DESC, p DESC, src, dst LIMIT :lim"
                ),
                {**params, "lim": limit},
            )
        ).all()
    sc = flq.Scope()
    eids = sorted({int(r.exporter_id) for r in rows})
    sc.exporters = await flq.exporter_rows(session, "id = ANY(:i)", {"i": eids}) if eids else {}
    enis = await flq._eni_names(session, sc)  # noqa: SLF001
    items = []
    for r in rows:
        port = int(r.src_port) or int(r.dst_port)
        svc = (
            services.label(int(r.protocol), port)
            if port or r.protocol not in (6, 17, 132)
            else proto_name(int(r.protocol))
        )
        items.append(
            {
                # unique per row: the exporter is part of the GROUP BY (as the summaries)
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
    out = fq._top_out(fq.Range(w.since, w.until, "records"), total, items)  # noqa: SLF001
    return await _answer(rt, session, cfg, res, w, out, "ids")


async def series(
    rt: Any,
    session: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    *,
    action: str | None,
    direction: str | None,
) -> dict[str, Any]:
    """`in` = sent by the ENI (egress + unknown direction), `out` = received (ingress), from all
    rows, each record in the bucket of its start; 10-minute windows → buckets ≥ 600 s."""
    rng = fq.Range(w.since, w.until, "minute" if w.until - w.since <= fq.MINUTE_MAX else "hour")
    cond, params = where(res, w, action=action, symmetric=False)
    dirs = [direction] if direction else ["in", "out"]
    async with guard(rt, cfg) as s:
        wide = bool(
            (
                await s.execute(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM cloud_traffic_records r WHERE "  # noqa: S608
                        f"{cond} AND r.end_ts - r.start_ts > interval '90 seconds')"
                    ),
                    params,
                )
            ).scalar()
        )
        bs = max(fq.bucket_seconds(rng), 600 if wide else 60)
        rows = (
            await s.execute(
                text(
                    "SELECT date_bin(make_interval(secs => :bs), r.start_ts, TIMESTAMPTZ "
                    "'2000-01-01') AS b, CASE WHEN r.direction = 1 THEN 'out' ELSE 'in' END AS d, "
                    f"sum(r.bytes) AS v FROM cloud_traffic_records r WHERE {cond} "  # noqa: S608
                    "GROUP BY 1, 2"
                ),
                {**params, "bs": bs},
            )
        ).all()
    vals: dict[str, dict[datetime, int]] = {d: {} for d in ("in", "out")}
    for r in rows:
        vals[str(r.d)][r.b] = int(r.v)
    buckets = fq._buckets(rng, bs)  # noqa: SLF001
    label = {"in": "sent by the ENI", "out": "received by the ENI"}
    out = {
        "since": iso(w.since),
        "until": iso(w.until),
        "bucket_s": bs,
        "source": "records",
        "interface": None,
        "series": [
            {
                "key": d,
                "label": label[d],
                "direction": d,
                "points": fq._points(buckets, vals[d], bs),  # noqa: SLF001
            }
            for d in dirs
        ],
    }
    return await _answer(rt, session, cfg, res, w, out, "ids")


async def breakdown(
    rt: Any,
    session: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    *,
    action: str | None,
    by: str,
    limit: int,
) -> dict[str, Any]:
    cond, params = where(res, w, action=action, symmetric=False)
    cond += " AND r.counted"
    keys = {
        "source": "r.source_id, r.action, 0, 0",
        "subnet": "r.exporter_id, r.action, r.if_index, r.direction",
        "eni": "r.exporter_id, r.action, r.if_index, r.direction",
    }.get(by, "r.exporter_id, r.action, 0, 0")
    async with guard(rt, cfg) as s:
        rows = (
            await s.execute(
                text(
                    f"SELECT {keys}, sum(r.bytes) AS b, sum(r.packets) AS p, count(*) AS f "  # noqa: S608
                    f"FROM cloud_traffic_records r WHERE {cond} GROUP BY 1, 2, 3, 4"
                ),
                params,
            )
        ).all()
    ex = await flq.exporter_rows(session)
    ifs: dict[tuple[str, int], tuple[str | None, str | None]] = {}
    if by in ("subnet", "eni"):
        for r in await session.execute(
            text("SELECT cloud_key, eni_id, if_index, subnet_id FROM cloud_traffic_interfaces")
        ):
            ifs[(str(r.cloud_key), int(r.if_index))] = (r.eni_id, r.subnet_id)
    srcnames = {r["id"]: r["name"] for r in await srcs.list_rows(session)}
    acc: dict[str, dict[str, Any]] = {}
    for r in rows:
        first, act, idx, d = r[0], int(r[1]), int(r[2]), int(r[3])
        e = ex.get(int(first)) if by != "source" else None
        if by == "source":
            key: str | None = str(int(first))
        elif e is None:
            continue
        elif by == "vpc":
            key = e["vpc_id"] or f"unresolved:{e['source_id']}"
        elif by in ("subnet", "eni"):
            eni, sub = ifs.get((e["cloud_key"], idx), (None, None))
            key = eni if by == "eni" else sub
        else:
            col = {"account": "account_id", "region": "region", "action": "action"}[by]
            key = (str(e.get(col)).strip() if e.get(col) else None) or "unknown"
            if by == "action":
                key = "reject" if act == 2 else "accept"
        if not key:
            continue
        sent = by in ("subnet", "eni")
        a = acc.setdefault(
            key,
            {
                "accept_bytes": 0,
                "reject_bytes": 0,
                "sent_bytes": 0 if sent else None,
                "received_bytes": 0 if sent else None,
                "packets": 0,
                "flows": 0,
            },
        )
        b = int(r.b)
        a["reject_bytes" if act == 2 else "accept_bytes"] += b
        if sent:
            a["received_bytes" if d == 1 else "sent_bytes"] += b
        a["packets"] += int(r.p)
        a["flows"] += int(r.f)
        if by == "source":
            a["_label"] = srcnames.get(int(first)) or "(deleted source)"
    names = nm.names_for(rt, cfg)
    out = await flq.breakdown_out(
        session, fq.Range(w.since, w.until, "records"), by=by, acc=acc, limit=limit, names=names
    )
    return await _answer(rt, session, cfg, res, w, out, names.state)


# ================================================================ CSV
def csv_name(since: datetime, until: datetime) -> str:
    f = "%Y%m%dT%H%MZ"
    return (
        f"flow-records-{since.astimezone(UTC).strftime(f)}-{until.astimezone(UTC).strftime(f)}.csv"
    )


def csv_rows(items: list[dict[str, Any]]) -> list[list[Any]]:
    return [
        [
            i["start"],
            i["end"],
            i["source_name"] or "(deleted source)",
            i["account_id"],
            i["region"],
            i["vpc_id"],
            i["subnet_id"],
            i["eni_id"],
            i["instance_id"],
            i["src_ip"],
            i["src_name"],
            i["src_port"],
            i["dst_ip"],
            i["dst_name"],
            i["dst_port"],
            i["protocol_name"] or i["protocol"],
            i["action"],
            i["direction"],
            i["flow_direction"],
            i["tcp_flags"],
            i["packets"],
            i["bytes"],
            i["log_status"],
            i["pkt_src_ip"],
            i["pkt_dst_ip"],
        ]
        for i in items
    ]


async def csv_chunks(
    rt: Any,
    cfg: dict[str, Any],
    res: fr.Resolved,
    w: Window,
    *,
    action: str | None,
    symmetric: bool,
    max_rows: int,
    cancelled: Any = None,
) -> AsyncIterator[tuple[str, int, bool]]:
    """(text, rows, truncated) chunks: the BOM + header first, then pages of `EXPORT_PAGE`
    oldest first, each page through the guard; stops at `max_rows` (truncated = more exist)."""
    from netmon.services.audit import BOM, csv_line

    yield BOM + csv_line(list(CSV_HEADER)), 0, False
    done = 0
    after: tuple[datetime, int] | None = None
    while done < max_rows:
        if cancelled is not None and cancelled():
            return
        n = min(EXPORT_PAGE, max_rows - done)
        rows, more = await page(
            rt, cfg, res, w, action=action, symmetric=symmetric, order="asc", limit=n, after=after
        )
        if not rows:
            return
        async with rt.sessionmaker() as session:
            items = await Decorator(rt, session, cfg).rows(rows)
        done += len(rows)
        after = (rows[-1].start_ts, int(rows[-1].id))
        last = not more
        trunc = more and done >= max_rows
        yield "".join(csv_line(x) for x in csv_rows(items)), len(rows), trunc
        if last:
            return


def export_audit(
    filter_: str | None,
    since: datetime,
    until: datetime,
    action: str | None,
    symmetric: bool,
    rows: int,
    mode: str,
    truncated: bool,
) -> dict[str, Any]:
    """The `flow_records.export` audit details: the request and the row count, never content."""
    return {
        "filter": [None, filter_ or ""],  # bounded by cloud_traffic_filter_max_chars (parsed)
        "since": [None, iso(since)],
        "until": [None, iso(until)],
        "action": [None, action or "all"],
        "symmetric": [None, bool(symmetric)],
        "rows": [None, int(rows)],
        "mode": [None, mode],
        "truncated": [None, bool(truncated)],
    }


# ================================================================ suggestions
def _item(
    field: str, value: str, label: str, kind: str, id_: str | None, detail: str | None, match: str
) -> dict[str, Any]:
    return {
        "field": field,
        "value": value,
        "label": label,
        "kind": kind,
        "id": id_,
        "detail": detail,
        "match": match,
    }


def _like(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


FIXED = {
    "protocol": [(str(v), f"{k} ({v})") for k, v in fl.PROTOCOLS.items()],
    "action": [("ACCEPT", "ACCEPT"), ("REJECT", "REJECT")],
    "direction": [("in", "in"), ("out", "out")],
    "flow_direction": [("ingress", "ingress"), ("egress", "egress")],
    "tcp_flags": [(k, f"{k} ({v})") for k, v in fl.TCP_FLAGS.items()],
}


async def suggest(
    rt: Any, session: Any, *, field: str, q: str, limit: int, services: Any
) -> dict[str, Any]:
    cfg = await fls.load(session)
    names = nm.names_for(rt, cfg)
    items: list[dict[str, Any]] = []
    truncated = False
    ql = q.lower()
    if field == "fields":
        for f in fl.FIELDS:
            if f.startswith(ql):
                items.append(_item(f, f, f, "enum", None, fl.DESCRIPTIONS[f], "value"))
        return {"field": field, "items": items[:limit], "truncated": False, "names": names.state}
    if field in FIXED:
        for value, label in FIXED[field]:
            if value.lower().startswith(ql) or label.lower().startswith(ql):
                items.append(_item(field, value, label, "enum", None, None, "value"))
        return {"field": field, "items": items[:limit], "truncated": False, "names": names.state}
    kinds = {"any": ["instance", "subnet", "vpc", "eni", "account"]}.get(field, [field])
    if field == "any" or field in ("instance", "eni", "subnet", "vpc", "account"):
        refs = []
        if names.available:
            fn = getattr(names.lookup, "find", None)
            if fn is not None:
                try:
                    refs = await asyncio.wait_for(fn(kinds, q, limit), names.timeout_s) or []
                except Exception:  # noqa: BLE001 - the inventory part is optional
                    truncated = True
        for r in refs:
            d = fr._ref(r)  # noqa: SLF001
            by_name = bool(d["name"]) and str(d["name"]).lower().startswith(ql)
            items.append(
                _item(
                    d["kind"],
                    d["id"],
                    d["name"] or d["id"],
                    d["kind"],
                    d["id"],
                    d["detail"],
                    "name" if by_name else "id",
                )
            )
        if field != "any":  # flow-only ids (records without the inventory)
            col = {
                "instance": "instance_id",
                "eni": "eni_id",
                "subnet": "subnet_id",
                "vpc": "vpc_id",
                "account": "account_id",
            }[field]
            table = (
                "cloud_traffic_interfaces"
                if field in ("instance", "eni", "subnet")
                else "flow_exporters"
            )
            seen = {i["value"] for i in items}
            for r in await session.execute(
                text(
                    f"SELECT DISTINCT {col} AS v FROM {table} WHERE {col} IS NOT NULL AND "  # noqa: S608
                    f"lower({col}) LIKE :p ESCAPE '\\' ORDER BY 1 LIMIT :n"
                ),
                {"p": _like(ql), "n": limit},
            ):
                v = str(r.v).strip()
                if v not in seen:
                    items.append(_item(field, v, v, field, v, None, "id"))
    if field in ("any", "source"):
        for r in await srcs.list_rows(session):
            if r["name"].lower().startswith(ql):
                items.append(
                    _item("source", r["name"], r["name"], "source", str(r["id"]), None, "name")
                )
    if field == "region":
        for r in await session.execute(
            text(
                "SELECT DISTINCT region FROM flow_exporters WHERE region IS NOT NULL AND "
                "lower(region) LIKE :p ESCAPE '\\' ORDER BY 1 LIMIT :n"
            ),
            {"p": _like(ql), "n": limit},
        ):
            items.append(_item("region", r.region, r.region, "region", r.region, None, "value"))
    if field in fl.IP_FIELDS:
        for r in await session.execute(
            text(
                "SELECT host(ip) AS ip, interface_id AS eni_id FROM cloud_addresses WHERE origin "
                "<> 'inventory' AND host(ip) LIKE :p ESCAPE '\\' ORDER BY last_seen DESC LIMIT :n"
            ),
            {"p": _like(q), "n": limit},
        ):
            items.append(_item(field, r.ip, r.ip, "ip", None, r.eni_id, "value"))
        cols = {"src_ip": ["src_ip"], "dst_ip": ["dst_ip"], "ip": ["src_ip", "dst_ip"]}[field]
        sql = " UNION ALL ".join(
            f"SELECT r.{c} AS ip, r.bytes FROM cloud_traffic_records r WHERE "  # noqa: S608
            f"r.start_ts >= :since AND r.log_status = 0 AND host(r.{c}) LIKE :p ESCAPE '\\'"
            for c in cols
        )
        got = await _window_query(
            rt,
            cfg,
            f"SELECT host(ip) AS v, sum(bytes) AS b FROM ({sql}) t GROUP BY 1 "
            "ORDER BY 2 DESC LIMIT :n",
            {"p": _like(q), "n": limit},
        )
        if got is None:
            truncated = True
        seen = {i["value"] for i in items}
        for r in got or []:
            if r.v not in seen:
                items.append(_item(field, r.v, r.v, "ip", None, None, "value"))
    if field in fl.PORT_FIELDS:
        cols = {
            "src_port": ["src_port"],
            "dst_port": ["dst_port"],
            "port": ["src_port", "dst_port"],
        }[field]
        sql = " UNION ALL ".join(
            f"SELECT r.{c} AS port, r.protocol, r.bytes FROM cloud_traffic_records r WHERE "  # noqa: S608
            f"r.start_ts >= :since AND r.log_status = 0 AND CAST(r.{c} AS text) LIKE :p"
            for c in cols
        )
        got = await _window_query(
            rt,
            cfg,
            f"SELECT port AS v, min(protocol) AS proto, sum(bytes) AS b FROM ({sql}) t "
            "GROUP BY 1 ORDER BY 3 DESC LIMIT :n",
            {"p": (q if q.isdigit() else "") + "%", "n": limit},
        )
        if got is None:
            truncated = True
        for r in got or []:
            name = services.app_name(int(r.proto), int(r.v))
            label = f"{r.v} ({name})" if name else str(r.v)
            items.append(_item(field, str(r.v), label, "port", None, None, "value"))
    return {
        "field": field,
        "items": items[:limit],
        "truncated": truncated or len(items) > limit,
        "names": names.state,
    }


async def _window_query(
    rt: Any, cfg: dict[str, Any], sql: str, params: dict[str, Any]
) -> list[Any] | None:
    """A suggestion scan of the recent window (None: timed out / busy: what we have so far)."""
    since = rt.clock.now() - timedelta(minutes=fls.num(cfg, "cloud_traffic_suggest_window_min"))
    try:
        async with guard(rt, cfg, suggest=True) as s:
            return list((await s.execute(text(sql), {**params, "since": since})).all())
    except ApiError as e:
        if e.code in ("search_timeout", "search_busy"):
            return None
        raise
