"""[infra-S3] S3-09 Windows event-log rows → vendor events (the S2 writer, now
`netmon.infra.vendor_events`; `infra/storage/events.py` still imports): cursor `{log, record}`,
`time` = `TimeWritten`, and every vendor event's `infra_vendor_event_fields` row written in the
same batch by one multi-row INSERT (channel = the query's `log`, source / name / subject / level
from the declaration; clipped, control characters stripped, secrets redacted). Cap, summary and
redaction exactly as S2; nothing while `infra_servers` is OFF."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra import vendor_events as ve
from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import CollectResult, QueryResult
from netmon.infra.storage import events as st_events
from tests.conftest import make_device, requires_db

T0 = (datetime.now(UTC) - timedelta(hours=1)).replace(microsecond=0)  # never in the future


def test_moved_module_is_the_same_object() -> None:
    assert st_events is ve and st_events.write_events is ve.write_events


def test_declaration_and_field_row() -> None:
    decl = ve.Declaration.of(
        "eventlog_system",
        {"time": "time", "level": "type", "level_map": {"error": "critical"}, "name": "event_id",
         "text": "message", "subject": "computer", "source": "source", "prefix": "System"},
        "System",
    )  # fmt: skip
    assert decl is not None and (decl.channel, decl.source) == ("System", "source")
    row = {"time": "2026-12-04T09:00:00Z", "type": "Error", "event_id": 7031,
           "message": "The service terminated", "computer": "srv1\x07.corp",
           "source": "Service Control Manager " + "x" * 400}  # fmt: skip
    f = ve.field_row(decl, row)
    assert f["channel"] == "System" and f["level"] == "critical" and f["name"] == "7031"
    assert f["subject"] == "srv1 .corp" and len(f["source"]) == 256
    assert ve.field_row(decl, {"type": "information"})["source"] is None
    # no `source` key in the declaration (S2 EMS): null source; no log: null channel
    ems = ve.Declaration.of("ems", {"time": "t", "level": "s", "name": "n", "text": "m"})
    assert (
        ems is not None and ems.channel is None and ve.field_row(ems, {"n": "a"})["source"] is None
    )


@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


async def _bind(rt: Any, admin: httpx.AsyncClient) -> dict[str, Any]:
    d = await make_device(admin, name="win-ev", host="192.0.2.30", infra_kind="server")
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": "windows_server"})
    assert r.status_code == 201, r.text
    bid = r.json()["id"]
    async with rt.sessionmaker() as s:
        resolved = (
            await s.execute(
                text("SELECT resolved FROM template_bindings WHERE id = :b"), {"b": bid}
            )
        ).scalar_one()
        sid = (
            await s.execute(
                text("SELECT id FROM sensors WHERE device_id = :d AND config->>'query' = "
                     "'eventlog_system' AND config->>'binding_id' = :b"),
                {"d": d["id"], "b": str(bid)},
            )
        ).scalar_one()  # fmt: skip
    sdef = next(x for x in resolved["sensors"] if x.get("query") == "eventlog_system")
    return {"device": d["id"], "binding": bid, "sensor": sid, "def": sdef}


def _ev(i: int, typ: str = "error", msg: str = "The Spooler service terminated") -> dict:
    return {"time": (T0 + timedelta(seconds=i)).isoformat().replace("+00:00", "Z"), "type": typ,
            "event_id": 7031 + i, "message": msg, "source": "Service Control Manager",
            "record": 1000 + i}  # fmt: skip


async def _feed(rt: Any, ids: dict[str, Any], rows: list[dict], record: int) -> None:
    at = datetime.now(UTC).isoformat()
    q = QueryResult("eventlog_system", ids["binding"], "ok", rows=rows,
                    cursor={"log": "System", "record": record})  # fmt: skip
    res = CollectResult("j", "winrm", ids["device"], at, at, "ok", results=[q])
    t = fw.Target(ids["sensor"], "sensor", "eventlog_system", binding_id=ids["binding"],
                  definition=ids["def"])  # fmt: skip
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[t])])
    await rt.drain()


async def _rows(rt: Any, dev: int) -> list[Any]:
    async with rt.sessionmaker() as s:
        return list(
            (
                await s.execute(
                    text(
                        "SELECT e.time, e.message, e.new_status, f.event_id, f.device_id, "
                        "f.time AS ftime, f.channel, f.source, f.name, f.subject, f.level "
                        "FROM events e LEFT JOIN infra_vendor_event_fields f ON f.event_id = e.id "
                        "WHERE e.kind = 'infra_vendor_event' AND e.device_id = :d "
                        "ORDER BY e.time, e.id"
                    ),
                    {"d": dev},
                )
            ).all()
        )


@requires_db
async def test_event_log_rows_and_fields_in_one_insert(rt: Any, servers: httpx.AsyncClient) -> None:
    ids = await _bind(rt, servers)
    inserts = 0

    def on(_c: Any, _cur: Any, stmt: str, *_a: Any) -> None:
        nonlocal inserts
        inserts += "INSERT INTO infra_vendor_event_fields" in stmt

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", on)
    try:
        await _feed(rt, ids, [_ev(0), _ev(1, "warning"), _ev(2, msg="token=abc123 failed")], 1002)
    finally:
        event.remove(eng, "before_cursor_execute", on)
    assert inserts == 1  # one multi-row INSERT for the batch's events
    got = await _rows(rt, ids["device"])
    assert len(got) == 3
    assert [g.time for g in got] == [T0, T0 + timedelta(seconds=1), T0 + timedelta(seconds=2)]
    assert all(g.ftime == g.time and g.device_id == ids["device"] for g in got)
    assert [(g.channel, g.name, g.level) for g in got] == [
        ("System", "7031", "critical"), ("System", "7032", "warning"),
        ("System", "7033", "critical")]  # fmt: skip
    assert got[0].subject == "Service Control Manager"  # the declaration's subject
    assert got[0].message.startswith("System critical 7031 on Service Control Manager:")
    assert "abc123" not in got[2].message
    # the same cursor again (e.g. served from the result cache): nothing new
    await _feed(rt, ids, [_ev(0)], 1002)
    assert len(await _rows(rt, ids["device"])) == 3
    # cap → the summary event also gets its field row (channel, level info)
    await servers.put("/api/settings", json={"infra_vendor_events_max_per_poll": 1})
    await _feed(rt, ids, [_ev(10 + i) for i in range(4)], 1013)
    got = await _rows(rt, ids["device"])
    summary = [g for g in got if "more events" in g.message]
    assert len(summary) == 1 and (summary[0].channel, summary[0].level) == ("System", "info")
    assert all(g.event_id is not None for g in got)


@requires_db
async def test_nothing_while_servers_off(rt: Any, servers: httpx.AsyncClient) -> None:
    ids = await _bind(rt, servers)
    rt.features.values["infra_servers"] = False
    await _feed(rt, ids, [_ev(0)], 1000)
    assert await _rows(rt, ids["device"]) == []
    async with rt.sessionmaker() as s:
        n = (await s.execute(text("SELECT count(*) FROM infra_query_cursors"))).scalar_one()
    assert n == 0  # the cursor never advanced while OFF
    rt.features.values["infra_servers"] = True
    await _feed(rt, ids, [_ev(0)], 1000)
    assert len(await _rows(rt, ids["device"])) == 1
