"""[infra-F0] QA D5 / D3: "sync now" after a monitored instance vanished (a volume WITH a sensor)
marks it missing — the forced sync runs on freshly collected rows, never on the binding's cached
results — against the HTTP appliance simulator and the `qa_sets` fixture template (the backend
counterpart of tests/e2e/specs/i09-infra-bind.spec.ts "a vanished instance is kept")."""

from __future__ import annotations

import shutil
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector.runtime import InfraCollector
from netmon.templates import registry
from tests.conftest import make_device, requires_db

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))
from harness import Appliance, fixture_template, start_appliance  # noqa: E402

pytestmark = requires_db


@pytest.fixture(scope="module")
def appliance() -> Iterator[Appliance]:
    app = start_appliance(version="2.4.1")
    try:
        yield app
    finally:
        app.stop()


@pytest.fixture
def sets_template(tmp_path: Path) -> Iterator[None]:
    shutil.copy(fixture_template("sets/qa_sets.yaml"), tmp_path / "qa_sets.yaml")
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    assert "qa_sets" in registry.current().service_by_id, registry.current().errors
    try:
        yield
    finally:
        registry.install(before)


@pytest.fixture
async def coll(rt: Any, admin: httpx.AsyncClient, sets_template: None) -> AsyncIterator[Any]:
    rt.features.values["infra_applications"] = True
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.now = now  # type: ignore[attr-defined]
    c.running = True  # driven by run_due, no background loop
    await c.load_settings()
    c.writer.start()
    old = rt.infra_collector
    rt.infra_collector = c
    try:
        yield c
    finally:
        rt.infra_collector = old
        await c.end()
        rt.features.values.pop("infra_applications", None)


async def _q(rt: Any, sql: str, **p: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        return [dict(r._mapping) for r in await session.execute(text(sql), p)]  # noqa: SLF001


async def _run(c: Any, rt: Any, advance: float = 0.0) -> int:
    await c.idle()  # the run-soon tasks of the API calls before
    c.now[0] += advance
    n = await c.run_due()
    await c.writer.flush()
    await rt.drain()
    return n


async def _volumes(rt: Any) -> dict[str, dict[str, Any]]:
    rows = await _q(
        rt,
        "SELECT i.key, i.present, i.sensor_id FROM infra_instances i "
        "JOIN infra_instance_sets s ON s.id = i.set_id WHERE s.set_key = 'volumes'",
    )
    return {r["key"]: r for r in rows}


async def test_sync_now_marks_a_vanished_monitored_instance(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, coll: Any
) -> None:
    appliance.reset()
    d = await make_device(admin, name="sets-dev", host="127.0.0.1")
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": "qa_sets", "params": {"port": appliance.port}},
    )
    assert r.status_code == 201, r.text
    b = r.json()
    await _run(coll, rt)  # the bind's first collection and sync (at once: a single bind)
    vols = await _volumes(rt)
    assert len(vols) == 4, vols
    gone = next(k for k, v in vols.items() if v["sensor_id"] is not None)
    # a few regular collections (the cache holds the volumes rows up to interval / 2)
    await _run(coll, rt, 60)
    appliance.volumes(remove=gone)
    r = await admin.post(f"/api/bindings/{b['id']}/sync")
    assert r.status_code == 202, r.text
    await _run(coll, rt)  # "sync now": due at once, collected fresh
    vols = await _volumes(rt)
    sets = await _q(
        rt,
        "SELECT last_sync_result FROM infra_instance_sets WHERE set_key = 'volumes'",
    )
    assert vols[gone]["present"] is False, (gone, vols, sets)
    [s] = await _q(
        rt, "SELECT status, status_message FROM sensors WHERE id = :i", i=vols[gone]["sensor_id"]
    )
    assert (s["status"], s["status_message"]) == ("down", "Instance no longer present")


async def test_sync_now_with_the_running_collector(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, sets_template: None
) -> None:
    """The same with the collector's own loop on the real clock (as the server runs it)."""
    import asyncio

    appliance.reset()
    rt.features.values["infra_applications"] = True
    c = InfraCollector(rt)
    old = rt.infra_collector
    rt.infra_collector = c
    await c.begin()

    async def until(cond: Any, timeout: float = 60.0) -> Any:
        end = asyncio.get_running_loop().time() + timeout
        while True:
            v = await cond()
            if v or asyncio.get_running_loop().time() > end:
                return v
            await asyncio.sleep(0.2)

    try:
        d = await make_device(admin, name="sets-live", host="127.0.0.1")
        r = await admin.post(
            f"/api/devices/{d['id']}/bindings",
            json={"template_id": "qa_sets", "params": {"port": appliance.port}},
        )
        assert r.status_code == 201, r.text
        b = r.json()

        async def four() -> bool:
            v = await _volumes(rt)
            return len(v) == 4 and any(x["sensor_id"] for x in v.values())

        assert await until(four), await _volumes(rt)
        r = await admin.post(f"/api/bindings/{b['id']}/sync")
        assert r.status_code == 202
        await asyncio.sleep(2.0)
        vols = await _volumes(rt)
        gone = next(k for k, v in vols.items() if v["sensor_id"] is not None)
        appliance.volumes(remove=gone)
        r = await admin.post(f"/api/bindings/{b['id']}/sync")
        assert r.status_code == 202

        async def missing() -> bool:
            return (await _volumes(rt))[gone]["present"] is False

        ok = await until(missing, 30.0)
        sets = await _q(
            rt,
            "SELECT last_sync_at, last_sync_result FROM infra_instance_sets "
            "WHERE set_key = 'volumes'",
        )
        assert ok, (gone, await _volumes(rt), sets, appliance.log()[-6:])
    finally:
        rt.infra_collector = old
        await c.end()
        rt.features.values.pop("infra_applications", None)


async def test_sync_now_ignores_a_collection_in_flight(
    rt: Any,
    admin: httpx.AsyncClient,
    appliance: Appliance,
    coll: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """QA D5 (the cause of the i09 regression): a collection already running when "sync now"
    arrives fetched its rows before the instance vanished. Neither its result (the forced sync
    waits for a collection that starts after the request) nor its rows put back in the cache
    after the drop (cache generation) may satisfy the forced sync."""
    import asyncio

    appliance.reset()
    d = await make_device(admin, name="sets-race", host="127.0.0.1")
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": "qa_sets", "params": {"port": appliance.port}},
    )
    assert r.status_code == 201, r.text
    b = r.json()
    await _run(coll, rt)
    vols = await _volumes(rt)
    gone = next(k for k, v in vols.items() if v["sensor_id"] is not None)
    # a collection in flight: it has fetched (all 4 volumes) and waits before returning
    fetched, release = asyncio.Event(), asyncio.Event()
    real = coll.pool.run_job

    async def held(job: Any, ctx: Any, opener: Any) -> Any:
        res = await real(job, ctx, opener)
        fetched.set()
        await release.wait()
        return res

    monkeypatch.setattr(coll.pool, "run_job", held)
    coll.now[0] += 31  # past the cache's interval / 2: the job fetches
    coll.run_device_soon(d["id"], "http")
    inflight = asyncio.create_task(coll.run_due())
    await asyncio.wait_for(fetched.wait(), 30)
    monkeypatch.setattr(coll.pool, "run_job", real)
    appliance.volumes(remove=gone)
    r = await admin.post(f"/api/bindings/{b['id']}/sync")
    assert r.status_code == 202
    release.set()
    await inflight
    await coll.writer.flush()
    await rt.drain()
    # the stale result did not count as the forced sync
    sets = await _q(
        rt, "SELECT last_sync_at FROM infra_instance_sets WHERE binding_id = :b", b=b["id"]
    )
    assert all(s["last_sync_at"] is None for s in sets), sets
    assert (await _volumes(rt))[gone]["present"] is True
    # the next collection (started after the request, nothing reused from the cache) syncs
    before = len(appliance.log())
    await _run(coll, rt)
    assert any("/api/v2/volumes" in e["path"] for e in appliance.log()[before:])
    vols = await _volumes(rt)
    assert vols[gone]["present"] is False, vols
    [s] = await _q(
        rt, "SELECT status, status_message FROM sensors WHERE id = :i", i=vols[gone]["sensor_id"]
    )
    assert (s["status"], s["status_message"]) == ("down", "Instance no longer present")


def test_cache_generation_rejects_rows_from_before_a_drop() -> None:
    from netmon.infra.collector.cache import ResultCache
    from netmon.infra.collector.interface import QueryResult

    c = ResultCache(clock=lambda: 0.0)
    ok = QueryResult("q", 7, "ok", rows=[{"a": 1}])
    gen = c.generation(7)
    c.drop_binding(7)  # "sync now" while a job of binding 7 runs
    c.put((1, "http", 7, "q"), ok, 60, gen)
    assert c.get((1, "http", 7, "q")) is None
    c.put((1, "http", 7, "q"), ok, 60, c.generation(7))  # a job started after the drop
    assert c.get((1, "http", 7, "q")) is ok
    c.put((1, "http", 8, "q"), ok, 60)  # no generation given: as before
    assert c.get((1, "http", 8, "q")) is ok
