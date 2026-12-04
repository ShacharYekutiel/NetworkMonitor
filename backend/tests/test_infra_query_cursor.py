"""[infra-S2] S2-06 stored query cursors (data-model § `infra_query_cursors`; architecture
§ IT.7.2 Cursor): only an `ok`, not truncated result advances the cursor (one upsert per
batch); an oversized cursor is not stored; the runtime puts the stored cursor into the next
job's `ResolvedQuery.cursor` (survives a restart: a new collector reads it back), with no
statement for a job without a cursor query; nothing is stored while `infra_storage` is OFF."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import (
    CollectJob,
    CollectResult,
    DeviceRef,
    QueryResult,
    ResolvedQuery,
)
from netmon.infra.collector.runtime import InfraCollector
from netmon.infra.storage import events as st_events
from tests.conftest import make_device, requires_db

CUR = {"param": "time", "field": "time", "op": ">", "format": "iso8601"}


def _r(bid: int, status: str = "ok", cursor: Any = None, truncated: bool = False) -> QueryResult:
    return QueryResult("ems", bid, status, rows=[], truncated=truncated, cursor=cursor)  # type: ignore[arg-type]


def test_advancing_rules() -> None:
    v = {"value": "2026-12-04T10:00:00Z"}
    assert st_events.advancing([_r(1, cursor=v)]) == [
        (1, "ems", '{"value":"2026-12-04T10:00:00Z"}')
    ]
    for r in (
        _r(1, "error", v),
        _r(1, "timeout", v),
        _r(1, cursor=v, truncated=True),
        _r(1, cursor=None),
        _r(0, cursor=v),
        _r(1, cursor={"value": "x" * 2000}),  # over 1 KiB: not stored
        _r(1, cursor="not a document"),
    ):
        assert st_events.advancing([r]) == [], r


@pytest.fixture
async def storage(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_storage"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_storage", None)


def _snapshot() -> dict[str, Any]:
    """The real `netapp_ontap` snapshot (`resolve.resolve`), never hand-built."""
    from netmon.infra.bindings import resolve
    from netmon.infra.bindings import service as svc
    from netmon.templates import registry

    t = registry.current().service_by_id["netapp_ontap"]
    return svc.snapshot_or_error(t, resolve.validate_params(t, {}), 10_000_000)


async def _binding(rt: Any, device_id: int) -> int:
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'netapp_ontap', 1, "
                    "'builtin', CAST(:r AS jsonb), repeat('a', 64)) RETURNING id"
                ),
                {"d": device_id, "r": json.dumps(_snapshot())},
            )
        ).scalar_one()
        await s.commit()
    return int(b)


async def _feed(rt: Any, device_id: int, *results: QueryResult) -> None:
    at = datetime.now(UTC).isoformat()
    res = CollectResult("j", "storage_api", device_id, at, at, "ok", results=list(results))
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])


async def _stored(rt: Any, bid: int) -> Any:
    async with rt.sessionmaker() as s:
        return (
            await s.execute(
                text("SELECT cursor FROM infra_query_cursors WHERE binding_id = :b"), {"b": bid}
            )
        ).scalar_one_or_none()


@requires_db
async def test_only_ok_untruncated_advances_and_restart(
    rt: Any, storage: httpx.AsyncClient
) -> None:
    d = await make_device(storage, name="nas1")
    bid = await _binding(rt, d["id"])
    await _feed(rt, d["id"], _r(bid, cursor={"value": "t1"}))
    assert await _stored(rt, bid) == {"value": "t1"}
    await _feed(rt, d["id"], _r(bid, "error", {"value": "t2"}))
    await _feed(rt, d["id"], _r(bid, cursor={"value": "t3"}, truncated=True))
    await _feed(rt, d["id"], _r(bid, cursor={"value": "x" * 2000}))
    assert await _stored(rt, bid) == {"value": "t1"}  # unchanged
    await _feed(rt, d["id"], _r(bid, cursor={"value": "t4"}))
    assert await _stored(rt, bid) == {"value": "t4"}
    # a "restarted" collector reads it back into the next job
    c = InfraCollector(rt, clock=lambda: 1000.0)
    dev = DeviceRef(d["id"], "nas1", "10.0.0.1")
    q = ResolvedQuery(bid, "ems", "rest_get", {"path": "/api/x", "cursor": CUR})
    plain = ResolvedQuery(bid, "about", "rest_get", {"path": "/api/cluster"})
    job = CollectJob("j", "storage_api", dev, [bid], [q, plain], None, 30.0)
    got = await c._with_cursors(job)  # noqa: SLF001
    assert got.queries[0].cursor == {"value": "t4"} and got.queries[1].cursor is None
    # a job without a cursor query costs no statement
    stmts: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        stmts.append(statement)

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", count)
    try:
        same = await c._with_cursors(  # noqa: SLF001
            CollectJob("j", "storage_api", dev, [bid], [plain], None, 30.0)
        )
    finally:
        event.remove(eng, "before_cursor_execute", count)
    assert stmts == [] and same.queries[0].cursor is None
    # the binding deleted: its cursor goes with it
    async with rt.sessionmaker() as s:
        await s.execute(text("DELETE FROM template_bindings WHERE id = :b"), {"b": bid})
        await s.commit()
    assert await _stored(rt, bid) is None
    await _feed(rt, d["id"], _r(bid, cursor={"value": "t5"}))  # a late result: no row, no error
    assert await _stored(rt, bid) is None


@requires_db
async def test_nothing_stored_while_off(rt: Any, admin: httpx.AsyncClient) -> None:
    d = await make_device(admin, name="nas2")
    bid = await _binding(rt, d["id"])
    await _feed(rt, d["id"], _r(bid, cursor={"value": "t1"}))
    assert await _stored(rt, bid) is None
