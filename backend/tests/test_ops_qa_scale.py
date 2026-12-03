"""[ops] QA (architecture § 18.12 "Scale"): measured end to end through the real API and the
real kinds, with the production intervals (flush 2 s, frames 500 ms).

- one bulk impact over 100 000 sensors is ONE operation: counts the `UPDATE operations`
  statements (flush + finish), the `operation.update` frames to the owner per second, the
  process RSS while it runs (flat: no per-item memory beyond the id list) and the wall time;
- a tree move of 20 000 devices as one operation (one transaction).

The numbers are printed with the `[ops-qa-perf]` prefix (run with `-s` to see them).
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, requires_db
from tests.test_ops_qa_permissions import needs

pytestmark = requires_db


def rss_kb() -> int:
    with open("/proc/self/statm") as f:
        pages = int(f.read().split()[1])
    import os

    return pages * os.sysconf("SC_PAGE_SIZE") // 1024


class Statements:
    """Counts statements on the runtime's engine whose text contains one of `needles`."""

    def __init__(self, rt: Runtime, *needles: str) -> None:
        self.engine = rt.engine.sync_engine  # type: ignore[union-attr]
        self.needles = needles
        self.counts = dict.fromkeys(needles, 0)
        self.times: dict[str, list[float]] = {n: [] for n in needles}

    def __enter__(self) -> Statements:
        event.listen(self.engine, "before_cursor_execute", self._on)
        return self

    def __exit__(self, *a: Any) -> None:
        event.remove(self.engine, "before_cursor_execute", self._on)

    def _on(self, conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        for n in self.needles:
            if n in statement:
                self.counts[n] += 1
                self.times[n].append(time.monotonic())


@pytest.fixture
async def prod_intervals(rt: Runtime) -> AsyncIterator[None]:
    svc = rt.operations
    saved = (svc.flush_interval_s, svc.frame_interval_s)
    svc.flush_interval_s, svc.frame_interval_s = 2.0, 0.5
    yield
    await rt.drain()
    svc.flush_interval_s, svc.frame_interval_s = saved


async def seed_sensors(rt: Runtime, device_id: int, n: int) -> list[int]:
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO sensors (device_id, type, name, config, interval_s, enabled) "
                "SELECT :d, 'ping', 's' || g, '{}', 60, false FROM generate_series(1, :n) g"
            ),
            {"d": device_id, "n": n},
        )
        await s.commit()
        return [
            r[0]
            for r in await s.execute(
                text("SELECT id FROM sensors WHERE device_id = :d ORDER BY id"), {"d": device_id}
            )
        ]


@needs("sensors.bulk_impact")
async def test_bulk_impact_100k_sensors_is_one_operation(
    rt: Runtime, admin: httpx.AsyncClient, prod_intervals: None
) -> None:
    n = 100_000
    dev = await make_device(admin, name="sw-scale", host="127.0.70.1")
    ids = await seed_sensors(rt, dev["id"], n)
    assert len(ids) == n
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=10_000_000)
    rt.hub.listeners.append(q)
    rss: list[tuple[float, int, int]] = []
    try:
        with Statements(
            rt, "UPDATE operations AS o", "UPDATE operations SET state", "INSERT INTO operations"
        ) as st:
            t0 = time.monotonic()
            r = await admin.post(
                "/api/operations",
                json={
                    "kind": "sensors.bulk_impact",
                    "request_id": str(uuid.uuid4()),
                    "params": {"sensor_ids": ids, "impact": "warning"},
                },
            )
            t_start = time.monotonic() - t0
            assert r.status_code == 202, r.text
            op_id = r.json()["operation"]["id"]
            h = rt.operations.get(op_id)
            while True:
                op = (await admin.get(f"/api/operations/{op_id}")).json()
                rss.append((time.monotonic() - t0, op["progress"]["done"], rss_kb()))
                if op["state"] not in ("queued", "running"):
                    break
                await asyncio.sleep(0.25)
            wall = time.monotonic() - t0
        assert h is not None
        assert op["state"] == "succeeded", op
        assert op["counters"]["updated"] == n and op["progress"]["done"] == n
        async with rt.sessionmaker() as s:
            assert (await s.execute(text("SELECT count(*) FROM operations"))).scalar() == 1
            assert (
                await s.execute(text("SELECT count(*) FROM sensors WHERE impact = 'warning'"))
            ).scalar() == n
        frames = []
        while not q.empty():
            m = q.get_nowait()
            if m["type"] == "operation.update" and m["data"]["id"] == op_id:
                frames.append(m)
        flushes = st.counts["UPDATE operations AS o"]
        # memory: from 10 % done to the end (the id list itself is there from the start)
        mid = [x for x in rss if x[1] >= n // 10]
        growth_kb = (max(x[2] for x in mid) - mid[0][2]) if mid else 0
        print(
            f"\n[ops-qa-perf] bulk impact {n} sensors: one operation, {wall:.1f}s wall "
            f"(start request {t_start * 1000:.0f} ms), {flushes} batched progress UPDATEs "
            f"({flushes / wall:.2f}/s), {st.counts['UPDATE operations SET state']} finish "
            f"UPDATE, {st.counts['INSERT INTO operations']} INSERT, {len(frames)} "
            f"operation.update frames to the owner ({len(frames) / wall:.2f}/s), RSS "
            f"{rss[0][2] // 1024} MB at start, growth {growth_kb // 1024} MB from 10% to 100%"
        )
        assert st.counts["INSERT INTO operations"] == 1
        assert flushes <= wall / 2.0 + 2
        assert st.counts["UPDATE operations SET state"] == 1
        assert len(frames) <= wall / 0.5 + 3
        assert growth_kb < 64 * 1024  # flat: no per-item state
    finally:
        rt.hub.listeners.remove(q)


@needs("tree.move")
async def test_tree_move_20000_devices(
    rt: Runtime, admin: httpx.AsyncClient, prod_intervals: None
) -> None:
    root = await default_group_id(admin)
    r = await admin.post("/api/groups", json={"name": "Big target", "parent_id": root})
    target = r.json()["id"]
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO devices (group_id, name, host) SELECT :g, 'd' || g, "
                "'10.' || (g / 65536) || '.' || ((g / 256) % 256) || '.' || (g % 256) "
                "FROM generate_series(1, 20000) g"
            ),
            {"g": root},
        )
        await s.commit()
        ids = [
            x[0]
            for x in await s.execute(
                text("SELECT id FROM devices WHERE group_id = :g ORDER BY id"), {"g": root}
            )
        ]
    t0 = time.monotonic()
    r = await admin.post(
        "/api/operations",
        json={
            "kind": "tree.move",
            "request_id": str(uuid.uuid4()),
            "params": {"device_ids": ids, "target_group_id": target},
        },
    )
    assert r.status_code == 202, r.text
    op_id = r.json()["operation"]["id"]
    while True:
        op = (await admin.get(f"/api/operations/{op_id}")).json()
        if op["state"] not in ("queued", "running"):
            break
        await asyncio.sleep(0.25)
    wall = time.monotonic() - t0
    assert op["state"] == "succeeded", op
    assert op["counters"]["moved_devices"] == len(ids)
    assert op["params"]["devices"] == len(ids)
    async with rt.sessionmaker() as s:
        moved = (
            await s.execute(text("SELECT count(*) FROM devices WHERE group_id = :g"), {"g": target})
        ).scalar()
    assert moved == len(ids)
    print(f"\n[ops-qa-perf] tree move {len(ids)} devices: one operation, {wall:.1f}s wall")


@needs("export.audit_csv")
async def test_audit_export_three_million_rows(
    rt: Runtime, admin: httpx.AsyncClient, prod_intervals: None, feats: Any
) -> None:
    """A background audit export far above the direct limit: every row, constant memory; the
    direct download stays capped with `X-Netmon-Truncated`; the estimate's count is bounded."""
    import os

    n = int(os.environ.get("QA_AUDIT_ROWS", "3000000"))
    feats(audit=True)
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO audit_log (time, actor_type, actor_name, action, entity_type, "
                "entity_id, entity_name, changes) SELECT now() - make_interval(secs => g), "
                "'user', 'qa', 'device.update', 'device', g, 'dev-' || g, "
                '\'{"name": ["a", "b"]}\' FROM generate_series(1, :n) g'
            ),
            {"n": n},
        )
        await s.commit()
        total = (await s.execute(text("SELECT count(*) FROM audit_log"))).scalar()
    t0 = time.monotonic()
    est = await admin.post(
        "/api/operations/estimate", json={"kind": "export.audit_csv", "params": {}}
    )
    t_est = time.monotonic() - t0
    assert est.status_code == 200, est.text
    e = est.json()
    assert e["direct"] is False and e["direct_max"] == 100_000 and e["rows"] > 100_000, e
    d = await admin.get("/api/audit/export.csv")
    assert d.headers.get("x-netmon-truncated") == "true"
    assert d.content.count(b"\n") == 100_000 + 1
    rss0 = rss_kb()
    t0 = time.monotonic()
    r = await admin.post(
        "/api/operations",
        json={"kind": "export.audit_csv", "request_id": str(uuid.uuid4()), "params": {}},
    )
    assert r.status_code == 202, r.text
    op_id = r.json()["operation"]["id"]
    peak = rss0
    while True:
        op = (await admin.get(f"/api/operations/{op_id}")).json()
        peak = max(peak, rss_kb())
        if op["state"] not in ("queued", "running"):
            break
        await asyncio.sleep(0.25)
    wall = time.monotonic() - t0
    assert op["state"] == "succeeded", op
    assert op["counters"]["rows"] == total, (op["counters"], total)
    f = await admin.get(f"/api/operations/{op_id}/file")
    assert f.status_code == 200
    assert f.content.startswith(b"\xef\xbb\xbf")
    assert f.content.count(b"\n") == total + 1
    assert f.content[: 200 * 1024].split(b"\n")[0] == d.content.split(b"\n")[0]  # same header
    size_mb = len(f.content) / 1024 / 1024
    print(
        f"\n[ops-qa-perf] audit export {total} rows: {wall:.1f}s wall, {size_mb:.0f} MB file, "
        f"estimate {t_est * 1000:.0f} ms, RSS peak +{(peak - rss0) // 1024} MB during the export"
    )
    assert (peak - rss0) < 150 * 1024  # bounded: the file is not built in memory


@needs("sensors.bulk_impact")
async def test_200_concurrent_operations_of_20_users(
    rt: Runtime, app: Any, admin: httpx.AsyncClient, prod_intervals: None
) -> None:
    """20 admins start 10 bulk actions each at once: 200 operations, one batched progress UPDATE
    per flush for all of them, frames per operation throttled, every frame to its owner only."""
    from tests.test_ops_qa_permissions import _client, _login, _user

    dev = await make_device(admin, name="sw-200", host="127.0.72.1")
    ids = await seed_sensors(rt, dev["id"], 500)
    await admin.put("/api/settings", json={"operations_sensor_batch_size": 10})
    users = {}
    for i in range(20):
        users[f"conc{i:02d}"] = await _user(admin, f"conc{i:02d}", "admin")
    clients = []
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=10_000_000)
    rt.hub.listeners.append(q)
    try:
        for name in users:
            c = _client(app)
            await _login(c, name)
            clients.append((name, c))
        with Statements(rt, "UPDATE operations AS o", "UPDATE operations SET state") as st:
            t0 = time.monotonic()

            async def start_ten(name: str, c: httpx.AsyncClient) -> list[int]:
                out = []
                for k in range(10):
                    chunk = ids[(k * 50) % 500 : (k * 50) % 500 + 50]
                    r = await c.post(
                        "/api/operations",
                        json={
                            "kind": "sensors.bulk_impact",
                            "request_id": str(uuid.uuid4()),
                            "params": {
                                "sensor_ids": chunk,
                                "impact": "warning" if k % 2 else "none",
                            },
                        },
                    )
                    assert r.status_code == 202, r.text
                    out.append(r.json()["operation"]["id"])
                return out

            started = await asyncio.gather(*(start_ten(n, c) for n, c in clients))
            owner = {
                op: users[n] for (n, _), ops in zip(clients, started, strict=True) for op in ops
            }
            end = time.monotonic() + 300
            while True:  # every finish written (the rows, not the in-memory handles)
                async with rt.sessionmaker() as s:
                    left = (
                        await s.execute(
                            text("SELECT count(*) FROM operations WHERE finished_at IS NULL")
                        )
                    ).scalar()
                if not left or time.monotonic() > end:
                    break
                await asyncio.sleep(0.1)  # noqa: ASYNC110 - polling the database
            wall = time.monotonic() - t0
        async with rt.sessionmaker() as s:
            states = dict(
                (
                    await s.execute(text("SELECT state, count(*) FROM operations GROUP BY state"))
                ).all()
            )
        assert states == {"succeeded": 200}, states
        frames: dict[int, int] = {}
        wrong = 0
        while not q.empty():
            m = q.get_nowait()
            if m["type"] == "operation.update" and m["data"]["id"] in owner:
                frames[m["data"]["id"]] = frames.get(m["data"]["id"], 0) + 1
                wrong += m.get("user_id") != owner[m["data"]["id"]]
        flushes = st.counts["UPDATE operations AS o"]
        print(
            f"\n[ops-qa-perf] 200 concurrent bulk impacts of 20 users: {wall:.1f}s wall, "
            f"{flushes} batched progress UPDATEs, "
            f"{st.counts['UPDATE operations SET state']} finish UPDATEs, "
            f"{sum(frames.values())} frames (max {max(frames.values())} per operation)"
        )
        assert wrong == 0
        assert st.counts["UPDATE operations SET state"] == 200
        assert flushes <= wall / 2.0 + 3
        assert max(frames.values()) <= wall / 0.5 + 3
    finally:
        rt.hub.listeners.remove(q)
        for _, c in clients:
            await c.aclose()
        await admin.put("/api/settings", json={"operations_sensor_batch_size": 1000})
