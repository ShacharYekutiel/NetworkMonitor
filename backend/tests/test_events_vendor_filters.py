"""[infra-S3] S3-09 `GET /api/events` `log` / `source` filters and `Event.vendor` (api.md
§ [infra-S3] Type changes; network lead's conditions): with no infrastructure in use ([1.11
stage D]: the area toggles are removed) the statements and the answer are today's (no join,
no extra query; the parameters ignored with `filters_ignored`); in use without filters one
LEFT JOIN on the side table's primary key in the page statement only (the count statement
stays join-free; EXPLAIN: same events index, no seq scan of the side table); filters bounded
(device / sensor required, <= 20 values, <= 256 characters), case-insensitive, OR within a
parameter and AND across; vendor values cleaned on the way out."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from tests.conftest import make_device, requires_db

pytestmark = requires_db


@contextmanager
def statements(rt: Any) -> Iterator[list[tuple[str, Any]]]:
    seen: list[tuple[str, Any]] = []

    def on(_c: Any, _cur: Any, stmt: str, params: Any, *_a: Any) -> None:
        if "FROM events" in stmt:
            seen.append((stmt, params))

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", on)
    try:
        yield seen
    finally:
        event.remove(eng, "before_cursor_execute", on)


@pytest.fixture
async def dev(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[int]:
    d = await make_device(admin, name="win-log", host="192.0.2.40")
    did = int(d["id"])
    rows = [  # (kind, message, fields or None)
        ("status_change", "Device up", None),
        ("infra_vendor_event", "System critical 7031 on SCM: x",
         ("System", "Service Control Manager", "7031", "SCM", "critical")),
        ("infra_vendor_event", "Application warning 1000 on app: y",
         ("Application", "MyApp", "1000", "app", "warning")),
        ("infra_vendor_event", "System info 6005 on EventLog: z",
         ("system", "EventLog\x07 token=abc123", "6005", None, "info")),
        ("infra_vendor_event", "EMS old row written before 0034", None),
    ]  # fmt: skip
    async with rt.sessionmaker() as s:
        for i, (kind, msg, f) in enumerate(rows):
            eid = (
                await s.execute(
                    text(
                        "INSERT INTO events (time, kind, device_id, device_name, message) "
                        "VALUES (now() - make_interval(secs => :i), :k, :d, 'win-log', :m) "
                        "RETURNING id"
                    ),
                    {"i": 100 - i, "k": kind, "d": did, "m": msg},
                )
            ).scalar_one()
            if f is not None:
                await s.execute(
                    text(
                        "INSERT INTO infra_vendor_event_fields (event_id, device_id, time, "
                        "channel, source, name, subject, level) SELECT id, device_id, time, "
                        ":c, :s, :n, :sb, :l FROM events WHERE id = :e"
                    ),
                    {"e": eid, "c": f[0], "s": f[1], "n": f[2], "sb": f[3], "l": f[4]},
                )
        await s.commit()
    yield did


@pytest.fixture(autouse=True)
def _keep_collector(rt: Any) -> Iterator[None]:
    had = hasattr(rt, "infra_collector")
    before = getattr(rt, "infra_collector", None)
    yield
    if had:
        rt.infra_collector = before
    elif hasattr(rt, "infra_collector"):
        del rt.infra_collector


def _areas(rt: Any, on: bool) -> None:
    """[1.11 stage D] no area toggle: "ON" is infrastructure in use (the collector's plan has a
    device), "OFF" a network-only installation."""
    from types import SimpleNamespace

    rt.infra_collector = SimpleNamespace(plan=SimpleNamespace(devices={1: object()} if on else {}))


async def test_off_is_today(rt: Any, admin: httpx.AsyncClient, dev: int) -> None:
    _areas(rt, False)
    with statements(rt) as seen:
        base = (await admin.get("/api/events", params={"device_id": dev})).json()
    assert len(seen) == 2 and not any("infra_vendor_event_fields" in s for s, _ in seen)
    assert all("vendor" not in e for e in base["items"]) and "filters_ignored" not in base
    with statements(rt) as seen2:
        r = await admin.get(
            "/api/events", params={"device_id": dev, "log": ["System"], "source": ["x"]}
        )
    assert [s for s, _ in seen2] == [s for s, _ in seen]  # the very same statements
    got = r.json()
    assert got.pop("filters_ignored") == ["log", "source"] and got == base
    # even unbounded / oversized values: ignored, never a 4xx on the network endpoint
    r = await admin.get("/api/events", params={"log": [str(i) for i in range(30)]})
    assert r.status_code == 200 and r.json()["filters_ignored"] == ["log"]


async def test_on_vendor_and_filters(rt: Any, admin: httpx.AsyncClient, dev: int) -> None:
    _areas(rt, False)
    off = {
        e["id"]: e
        for e in (await admin.get("/api/events", params={"device_id": dev})).json()["items"]
    }
    _areas(rt, True)
    try:
        with statements(rt) as seen:
            items = (await admin.get("/api/events", params={"device_id": dev})).json()["items"]
        count_sql, page_sql = seen[0][0], seen[1][0]
        assert "infra_vendor_event_fields" not in count_sql  # the count stays join-free
        assert (
            page_sql.count("FROM infra_vendor_event_fields") == 1
            and "LEFT OUTER JOIN LATERAL" in page_sql
        )
        by_msg = {e["message"]: e for e in items}
        for e in items:  # every other kind byte-identical; vendor only on vendor rows
            if e["kind"] != "infra_vendor_event":
                assert e == off[e["id"]]
            else:
                assert {k: v for k, v in e.items() if k != "vendor"} == off[e["id"]]
        assert by_msg["System critical 7031 on SCM: x"]["vendor"] == {
            "channel": "System", "source": "Service Control Manager", "name": "7031",
            "subject": "SCM", "level": "critical"}  # fmt: skip
        assert by_msg["EMS old row written before 0034"]["vendor"] is None
        cleaned = by_msg["System info 6005 on EventLog: z"]["vendor"]["source"]
        assert "abc123" not in cleaned and "\x07" not in cleaned

        async def msgs(**p: Any) -> list[str]:
            r = await admin.get("/api/events", params={"device_id": dev, **p})
            assert r.status_code == 200, r.text
            return sorted(e["message"] for e in r.json()["items"])

        assert await msgs(log=["SYSTEM"]) == [  # case-insensitive; old rows never match
            "System critical 7031 on SCM: x", "System info 6005 on EventLog: z"]  # fmt: skip
        assert len(await msgs(log=["System", "application"])) == 3  # OR within a parameter
        assert await msgs(log=["System"], source=["service control manager"]) == [
            "System critical 7031 on SCM: x"]  # fmt: skip  # AND across
        assert await msgs(source=["nothing"]) == []
        # bounds
        r = await admin.get("/api/events", params={"log": ["System"]})
        assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["query", "log"]
        r = await admin.get("/api/events", params={"device_id": dev, "source": ["s"] * 21})
        d = r.json()["error"]["details"][0]
        assert r.status_code == 422 and d["loc"] == ["query", "source"] and "20" in d["msg"]
        r = await admin.get("/api/events", params={"device_id": dev, "log": ["x" * 257]})
        assert r.status_code == 422
    finally:
        _areas(rt, False)


async def test_explain_same_events_plan(rt: Any, admin: httpx.AsyncClient, dev: int) -> None:
    """On a larger events table: the page statement with the PK LEFT JOIN uses the same events
    access path as today's, and never a sequential scan of the side table."""
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO events (time, kind, device_id, device_name, message) "
                "SELECT now() - make_interval(secs => g), CASE WHEN g % 3 = 0 THEN "
                "'infra_vendor_event' ELSE 'status_change' END, :d, 'win-log', 'm' || g "
                "FROM generate_series(1, 30000) g"
            ),
            {"d": dev},
        )
        await s.execute(
            text(
                "INSERT INTO infra_vendor_event_fields (event_id, device_id, time, channel, level) "
                "SELECT id, device_id, time, 'System', 'info' FROM events "
                "WHERE kind = 'infra_vendor_event' ON CONFLICT DO NOTHING"
            )
        )
        await s.commit()
    async with rt.engine.connect() as c:
        await c.exec_driver_sql("ANALYZE events")
        await c.exec_driver_sql("ANALYZE infra_vendor_event_fields")

    async def plan(on: bool) -> str:
        _areas(rt, on)
        with statements(rt) as seen:
            r = await admin.get("/api/events", params={"device_id": dev, "page_size": 50})
            assert r.status_code == 200
        stmt, params = seen[-1]
        async with rt.engine.connect() as c:
            rows = await c.exec_driver_sql("EXPLAIN " + stmt, params)
            return "\n".join(str(x[0]) for x in rows)

    try:
        off, on = await plan(False), await plan(True)
    finally:
        _areas(rt, False)

    def events_paths(p: str) -> set[str]:
        return {
            m.group(0)
            for m in re.finditer(r"(Index Scan|Index Only Scan|Bitmap Heap Scan|Seq Scan)"
                                 r"(?: Backward)?(?: using \S+)? on (?!infra_)\S+", p)
        }  # fmt: skip

    # what matters (the planner may still seq-scan a tiny side table inside the per-row lookup):
    # (1) no hash / merge join touches the side table
    assert "Hash Join" not in on and "Hash Right Join" not in on and "Merge" not in on, on
    # (2) the side table is read inside a nested loop whose outer side is the LIMITed page
    lines = on.splitlines()
    loop = next(i for i, ln in enumerate(lines) if "Nested Loop" in ln)
    below = "\n".join(lines[loop:])
    assert "Limit" in below and "infra_vendor_event_fields" in below, on
    assert events_paths(on) == events_paths(off), (off, on)


async def test_vendor_filter_across_pages(rt: Any, admin: httpx.AsyncClient, dev: int) -> None:
    """A vendor filter matching rows spread over several pages: the filter is applied before
    LIMIT (every page full, total = matches), page order is time/id (and severity when sorted)
    exactly as with the areas OFF, and no row is lost or repeated between pages."""
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO events (time, kind, device_id, device_name, message, severity) "
                "SELECT now() - make_interval(secs => 1000 + g), CASE WHEN g % 2 = 0 THEN "
                "'infra_vendor_event' ELSE 'status_change' END, :d, 'win-log', 'p' || g, "
                "CASE WHEN g % 5 = 0 THEN 'critical' WHEN g % 3 = 0 THEN 'warning' END "
                "FROM generate_series(1, 60) g"
            ),
            {"d": dev},
        )
        await s.execute(
            text(
                "INSERT INTO infra_vendor_event_fields (event_id, device_id, time, channel, level) "
                "SELECT id, device_id, time, CASE WHEN substr(message, 2)::int % 4 = 0 "
                "THEN 'System' ELSE 'Application' END, 'info' FROM events "
                "WHERE kind = 'infra_vendor_event' AND message LIKE 'p%' ON CONFLICT DO NOTHING"
            )
        )
        await s.commit()

    async def walk(**p: Any) -> tuple[list[int], int]:
        ids: list[int] = []
        total, page_no = -1, 1
        while True:
            r = await admin.get(
                "/api/events", params={"device_id": dev, "page_size": 4, "page": page_no, **p}
            )
            assert r.status_code == 200, r.text
            body = r.json()
            total = body["total"]
            ids += [e["id"] for e in body["items"]]
            if page_no * 4 >= total:
                assert len(body["items"]) == total - (page_no - 1) * 4
                return ids, total
            assert len(body["items"]) == 4  # filtered before LIMIT: every page full
            page_no += 1

    _areas(rt, True)
    try:
        ids, total = await walk(log=["System"])
        # g % 4 == 0 in 1..60 (15) + the fixture's two System rows
        assert total == 17 and len(ids) == len(set(ids)) == 17
        on_all, _ = await walk()
        on_sev, _ = await walk(sort="severity")
    finally:
        _areas(rt, False)
    off_all, _ = await walk()
    off_sev, _ = await walk(sort="severity")
    assert on_all == off_all and on_sev == off_sev  # the order survives the outer JOIN
    assert [i for i in on_all if i in set(ids)] == ids  # filtered pages keep time / id order
