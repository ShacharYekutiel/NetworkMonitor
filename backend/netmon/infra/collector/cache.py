"""[infra-F0] Collector cache (architecture § IT.3.2): a query's result is reused within
`min(interval)/2` (clamped to 10–300 s) by every sensor of its binding, and a query runs at most
once at a time per (device, source, binding, query) — single flight: a second request for a
query in flight waits for that run instead of asking the target again.

Pure (no database, no runtime): keyed by plain ids, holding `QueryResult`s only."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from netmon.infra.collector.interface import QueryResult

TTL_MIN_S = 10.0  # contract: "min(interval)/2 (10–300 s)"
TTL_MAX_S = 300.0

Key = tuple[int, str, int, str]  # (device id, source, binding id, query id)


def ttl_for(interval_s: float) -> float:
    return max(TTL_MIN_S, min(TTL_MAX_S, float(interval_s) / 2.0))


class ResultCache:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._items: dict[Key, tuple[float, QueryResult]] = {}
        # QA D5: bumped by `drop_binding`; a job started before the drop ("sync now") must not
        # put its (possibly stale) rows back after it
        self._gen: dict[int, int] = {}
        self.hits = 0
        self.misses = 0

    def get(self, key: Key) -> QueryResult | None:
        item = self._items.get(key)
        if item is None or item[0] <= self._clock():
            if item is not None:
                del self._items[key]
            self.misses += 1
            return None
        self.hits += 1
        return item[1]

    def generation(self, binding_id: int) -> int:
        return self._gen.get(binding_id, 0)

    def put(
        self, key: Key, result: QueryResult, interval_s: float, generation: int | None = None
    ) -> None:
        if result.status != "ok":
            return  # a failure is not reused: the next run asks again
        if generation is not None and generation != self.generation(key[2]):
            return  # collected before the binding's results were dropped: not reused
        self._items[key] = (self._clock() + ttl_for(interval_s), result)

    def drop_binding(self, binding_id: int) -> None:
        self._gen[binding_id] = self.generation(binding_id) + 1
        for k in [k for k in self._items if k[2] == binding_id]:
            del self._items[k]

    def clear(self) -> None:
        self._items.clear()

    def __len__(self) -> int:
        return len(self._items)


class SingleFlight:
    """At most one run per key at a time; concurrent callers share its outcome."""

    def __init__(self) -> None:
        self._inflight: dict[Any, asyncio.Future[Any]] = {}

    def busy(self, key: Any) -> bool:
        return key in self._inflight

    async def run(self, key: Any, fn: Callable[[], Awaitable[Any]]) -> Any:
        fut = self._inflight.get(key)
        if fut is not None:
            return await asyncio.shield(fut)
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self._inflight[key] = fut
        try:
            value = await fn()
        except BaseException as exc:
            if not fut.done():
                fut.set_exception(exc)
                fut.exception()  # retrieved: no "never retrieved" warning
            raise
        else:
            if not fut.done():
                fut.set_result(value)
            return value
        finally:
            self._inflight.pop(key, None)
