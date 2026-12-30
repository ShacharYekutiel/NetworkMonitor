"""[1.10.0 search] Rows of the record store (`cloud_traffic_records`, architecture § 15.2.23). Pure.

`rows(...)` turns a batch's classified items (the records AND the status records of a source
with `raw_store` ON) into the COPY tuples of `COLUMNS`, in batch order (data records, then the
NODATA / SKIPDATA records). The aggregates' decisions are reused, never re-made:
`counted_ids` are the indices `normalize.to_flow_records` counted, the exporter is the one the
aggregate went to, `if_index` the captured ENI's interface index. Unlike the aggregates an
unknown direction stays unknown (0)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from netmon.aws.flowlogs import normalize as nz
from netmon.aws.flowlogs.parse import NODATA, SKIPDATA

COLUMNS = (
    "start_ts",
    "end_ts",
    "source_id",
    "exporter_id",
    "if_index",
    "src_ip",
    "dst_ip",
    "src_port",
    "dst_port",
    "protocol",
    "packets",
    "bytes",
    "action",
    "direction",
    "counted",
    "log_status",
    "tcp_flags",
    "flow_direction",
    "pkt_src_ip",
    "pkt_dst_ip",
)
ACTION = {None: 0, "accept": 1, "reject": 2}
DIRECTION = {None: 0, "ingress": 1, "egress": 2}  # 1 = in (ingress at the ENI), 2 = out
FLOW_DIRECTION = {None: None, "ingress": 1, "egress": 2}
LOG_STATUS = {None: 0, NODATA: 1, SKIPDATA: 2}


def split_budget(n: int, stored_today: int, budget: int) -> tuple[int, int]:
    """(store, drop) of `n` rows with `stored_today` already stored; budget 0 = unlimited."""
    if budget <= 0:
        return n, 0
    store = max(0, min(n, budget - stored_today))
    return store, n - store


def tcp_flag_names(flags: int | None) -> list[str]:
    """`syn-ack` (18) is named instead of `syn` when both SYN and ACK are set."""
    if flags is None:
        return []
    out = []
    if flags & 18 == 18:
        out.append("syn-ack")
    elif flags & 2:
        out.append("syn")
    if flags & 1:
        out.append("fin")
    if flags & 4:
        out.append("rst")
    return out


_TS: dict[int, datetime] = {}


def ts(t: int) -> datetime:
    d = _TS.get(t)
    if d is None:
        if len(_TS) > 50_000:
            _TS.clear()
        d = _TS[t] = datetime.fromtimestamp(t, UTC)
    return d


def own_addresses(addresses: dict[str, dict[str, str]]) -> dict[tuple[str, str], set[str]]:
    """`{cloud key: {ip: eni}}` → `{(cloud key, eni): {ip}}` (as `to_flow_records` builds it)."""
    own: dict[tuple[str, str], set[str]] = {}
    for ck, amap in addresses.items():
        for ip, eni in amap.items():
            own.setdefault((ck, eni), set()).add(ip)
    return own


def rows(
    items: list[nz.Item],
    *,
    source_id: int,
    exporter_ids: dict[str, int],
    unresolved_id: int,
    if_index: dict[tuple[str, str], int],
    addresses: dict[str, dict[str, str]],
    counted_ids: set[int],
) -> Iterator[tuple[Any, ...]]:
    """COPY tuples (`COLUMNS`) of `items`. `exporter_ids`: `ext_key -> id` of every exporter
    the rows may use (a status item whose cloud key has none goes to `unresolved_id`)."""
    own = own_addresses(addresses)
    empty: frozenset[str] = frozenset()
    for i, it in enumerate(items):
        r = it.rec
        ck = it.ck.cloud_key
        x = r.eni
        xi = if_index.get((ck, x), 0) if x else 0
        if r.status is not None:
            eid = exporter_ids.get(f"{ck}:accept")
            if eid is None:
                eid, xi = (
                    unresolved_id,
                    if_index.get((nz.unresolved_key(source_id), x), 0) if x else 0,
                )
            yield (
                ts(r.start),
                ts(r.end),
                source_id,
                eid,
                xi,
                None,
                None,
                0,
                0,
                0,
                0,
                0,
                0,
                0,
                False,
                LOG_STATUS.get(r.status, 0),
                None,
                None,
                None,
                None,
            )
            continue
        d = nz.direction(r, own.get((ck, x), empty) if x else empty)
        act = "reject" if r.action == "reject" else "accept"
        eid = exporter_ids.get(f"{ck}:{act}", unresolved_id)
        yield (
            ts(r.start),
            ts(r.end),
            source_id,
            eid,
            xi,
            r.src,
            r.dst,
            r.sport,
            r.dport,
            r.proto,
            r.packets,
            r.nbytes,
            ACTION.get(r.action, 0),
            DIRECTION.get(d, 0),
            i in counted_ids,
            0,
            r.tcp_flags,
            FLOW_DIRECTION.get(r.flow_dir),
            r.pkt_src,
            r.pkt_dst,
        )
