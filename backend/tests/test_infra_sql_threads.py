"""[infra-S5] The SQL driver's thread pool has no ceiling of its own: it follows the setting
`infra_collect_concurrency` (its automatic value until the collector loads the settings), runs
on the module's own pool (never asyncio's default executor, another hidden cap), and a settings
change resizes it at once."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from netmon.infra.sql import client
from tests.conftest import requires_db


@pytest.fixture
def restore() -> Iterator[None]:
    before = client.threads()
    try:
        yield
    finally:
        client.set_threads(before)


def test_default_is_the_settings_automatic_value() -> None:
    from netmon.services import settings as settings_svc

    assert client.default_threads() == settings_svc.ADAPTIVE["infra_collect_concurrency"]()


def _peak(n_calls: int) -> tuple[int, set[str]]:
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}
    names: set[str] = set()

    def work() -> None:
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
            names.add(threading.current_thread().name.split("_")[0])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1

    async def go() -> None:
        await asyncio.gather(*(client.in_thread(work) for _ in range(n_calls)))

    asyncio.run(go())
    return state["peak"], names


def test_bound_follows_set_threads(restore: None) -> None:
    client.set_threads(3)
    peak, names = _peak(12)
    assert peak == 3 and names == {"netmon-sql"}  # its own pool, never the default executor
    client.set_threads(10)  # above the old fixed 8: no hidden ceiling
    peak, _ = _peak(30)
    assert peak == 10
    client.set_threads(0)
    assert client.threads() == 1  # at least one


@requires_db
async def test_settings_change_resizes(rt: Any, admin: httpx.AsyncClient, restore: None) -> None:
    from netmon.infra.collector.runtime import InfraCollector

    r = await admin.put("/api/settings", json={"infra_collect_concurrency": 13})
    assert r.status_code == 200, r.text
    c = InfraCollector(rt, clock=lambda: 1000.0)
    try:
        await c.load_settings()
        assert client.threads() == 13
        r = await admin.put("/api/settings", json={"infra_collect_concurrency": 21})
        assert r.status_code == 200
        await c.load_settings()
        assert client.threads() == 21
    finally:
        await c.end()
        await admin.put("/api/settings", json={"infra_collect_concurrency": None})  # automatic
