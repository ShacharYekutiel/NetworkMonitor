"""[1.8.1] Senders whose syslog / traps are dropped by `ingest_unknown_sources = "drop"`.

A dropped message is recorded as its *sender* only: source address, first / last seen and the
number of dropped syslog messages and traps. Nothing of the content is kept (no payload, no
community, no hostname). The receive path is reachable by anyone who can send a UDP packet, so:

- `note()` is pure memory, O(1), no I/O: an `OrderedDict` of pending deltas keyed by address,
  capped at `max_senders` (the least recently seen address is evicted first);
- `flush()` writes all pending deltas in ONE upsert every `FLUSH_S` seconds, then trims the
  table to `max_senders` rows (oldest `last_seen` removed first): the table never grows past the
  cap whatever the number of (spoofed) source addresses;
- addresses that cannot be a real sender (unspecified, multicast, broadcast / reserved) are
  ignored; only messages that decoded as a valid trap / syslog reach this point (garbage is a
  `parse_error` / `unsupported` drop), and the per-source / global rate limits run before it;
- rows expire with the trap / syslog retention (`netmon.services.retention`), and the row of an
  address that becomes a device source is removed (`resolve`).
"""

from __future__ import annotations

import ipaddress
import logging
from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text

log = logging.getLogger("netmon.ingest.dropped")

FLUSH_S = 10.0
DEFAULT_MAX_SENDERS = 1000
MAX_SENDERS_LIMIT = 10000
TABLE = "ingest_dropped_sources"

_UPSERT = text(
    f"""
    INSERT INTO {TABLE} (source_ip, first_seen, last_seen, syslog_count, trap_count)
    SELECT CAST(x.ip AS inet), x.f, x.l, x.s, x.t
    FROM unnest(CAST(:ip AS text[]), CAST(:f AS timestamptz[]), CAST(:l AS timestamptz[]),
                CAST(:s AS bigint[]), CAST(:t AS bigint[])) AS x(ip, f, l, s, t)
    ON CONFLICT (source_ip) DO UPDATE SET
        first_seen = LEAST({TABLE}.first_seen, EXCLUDED.first_seen),
        last_seen = GREATEST({TABLE}.last_seen, EXCLUDED.last_seen),
        syslog_count = {TABLE}.syslog_count + EXCLUDED.syslog_count,
        trap_count = {TABLE}.trap_count + EXCLUDED.trap_count
    """  # noqa: S608 - constant table name
)
_TRIM = text(
    f"DELETE FROM {TABLE} WHERE source_ip IN (SELECT source_ip FROM {TABLE} "  # noqa: S608
    "ORDER BY last_seen DESC, source_ip OFFSET :cap)"
)
_COUNT = text(
    f"SELECT count(*) AS n, count(*) FILTER (WHERE last_seen >= :since) AS recent "  # noqa: S608
    f"FROM {TABLE}"
)
_RESOLVE = text(
    f"DELETE FROM {TABLE} WHERE source_ip = ANY(CAST(CAST(:ips AS text[]) AS inet[]))"  # noqa: S608
)


def trackable(ip: str) -> bool:
    """False for addresses that are never a real sender (spoofed / bogus noise)."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return not (a.is_unspecified or a.is_multicast or a.is_reserved)


class DroppedSources:
    def __init__(self, rt: Any) -> None:
        self.rt = rt
        self.max_senders = DEFAULT_MAX_SENDERS
        # ip -> [first_seen, last_seen, syslog_count, trap_count] (deltas since the last flush)
        self.pending: OrderedDict[str, list[Any]] = OrderedDict()
        self.evicted = 0  # pending senders evicted from memory before a flush (since boot)
        self.senders = 0  # rows in the table after the last flush / count
        self.senders_24h = 0
        self.flushes = 0  # flushes that wrote at least one row (tests: no per-packet write)

    def reset(self) -> None:
        self.pending.clear()
        self.evicted = 0
        self.senders = 0
        self.senders_24h = 0
        self.flushes = 0

    def configure(self, max_senders: int) -> None:
        self.max_senders = max(0, min(int(max_senders), MAX_SENDERS_LIMIT))
        while len(self.pending) > self.max_senders:
            self.pending.popitem(last=False)
            self.evicted += 1

    # ---------------------------------------------------------------- receive path (sync)
    def note(self, kind: str, ip: str, t: datetime) -> None:
        if self.max_senders <= 0:
            return
        e = self.pending.get(ip)
        if e is None:
            if not trackable(ip):
                return
            e = [t, t, 0, 0]
            self.pending[ip] = e
            if len(self.pending) > self.max_senders:
                self.pending.popitem(last=False)
                self.evicted += 1
        else:
            if t > e[1]:
                e[1] = t
            self.pending.move_to_end(ip)
        e[2 if kind == "syslog" else 3] += 1

    # ---------------------------------------------------------------- DB
    async def flush(self) -> int:
        """Write the pending deltas (one statement) and trim to the cap; returns the number of
        senders written."""
        if not self.pending:
            return 0
        batch, self.pending = self.pending, OrderedDict()
        try:
            async with self.rt.sessionmaker() as session:
                await session.execute(
                    _UPSERT,
                    {
                        "ip": list(batch),
                        "f": [v[0] for v in batch.values()],
                        "l": [v[1] for v in batch.values()],
                        "s": [v[2] for v in batch.values()],
                        "t": [v[3] for v in batch.values()],
                    },
                )
                await session.execute(_TRIM, {"cap": self.max_senders})
                await session.commit()
        except Exception:
            self._give_back(batch)
            raise
        self.flushes += 1
        await self.count()
        return len(batch)

    def _give_back(self, batch: OrderedDict[str, list[Any]]) -> None:
        for ip, v in batch.items():
            cur = self.pending.get(ip)
            if cur is None:
                self.pending[ip] = v
            else:
                cur[0] = min(cur[0], v[0])
                cur[1] = max(cur[1], v[1])
                cur[2] += v[2]
                cur[3] += v[3]
        self.configure(self.max_senders)

    async def count(self) -> None:
        since = self.rt.clock.now() - timedelta(hours=24)
        async with self.rt.sessionmaker() as session:
            r = (await session.execute(_COUNT, {"since": since})).one()
        self.senders, self.senders_24h = int(r.n), int(r.recent)

    async def resolve(self, ips: set[str] | list[str]) -> int:
        """Addresses that now belong to a device: their dropped-sender entries are removed (the
        stored case: their rows get a device and leave the Unknown sources list)."""
        ips = list(ips)
        if not ips:
            return 0
        for ip in ips:
            self.pending.pop(ip, None)
        async with self.rt.sessionmaker() as session:
            res = await session.execute(_RESOLVE, {"ips": ips})
            await session.commit()
        n = int(res.rowcount or 0)
        if n:
            await self.count()
        return n

    def status(self) -> dict[str, Any]:
        return {
            "dropped_senders": self.senders,
            "dropped_senders_24h": self.senders_24h,
            "pending": len(self.pending),
            "max_senders": self.max_senders,
            "evicted": self.evicted,
        }


async def delete_old(rt: Any, days: int) -> int:
    """Retention: entries not seen for `days` days."""
    async with rt.sessionmaker() as session:
        res = await session.execute(
            text(f"DELETE FROM {TABLE} WHERE last_seen < now() - make_interval(days => :d)"),  # noqa: S608
            {"d": int(days)},
        )
        await session.commit()
    return int(res.rowcount or 0)
