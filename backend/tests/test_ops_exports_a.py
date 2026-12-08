"""[ops] Background exports, part A (backend-1): the export file store (modes, `.part`, disk
limits while writing) and the streaming XLSX writer (same cells as the in-memory writer, sheet
rollover with the header repeated, bounded memory)."""

from __future__ import annotations

import io
import re
import tracemalloc
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from netmon.operations import files as files_mod
from netmon.operations.files import ExportSpaceError, ExportStore
from netmon.services import xlsx


def _sheet_data(z: zipfile.ZipFile, n: int) -> str:
    xml = z.read(f"xl/worksheets/sheet{n}.xml").decode()
    return re.search(r"<sheetData>(.*)</sheetData>", xml, re.S).group(1)  # type: ignore[union-attr]


ROWS = [
    ["Gi1/0/1", 1000, 2.5, True, datetime(2026, 12, 3, 10, 0), "=cmd()", None, "a\nb", 10**16],
    ["פורט", -1, 0.0, False, None, "+1", "", "_x0041_", "<&>"],
]
HEADER = ["Name", "Speed", "Load", "Up", "Seen", "Note", "Empty", "Text", "Big"]


def test_stream_matches_in_memory_cells() -> None:
    mem = xlsx.workbook([xlsx.Sheet("Ports", [HEADER, *ROWS], rtl=True)])
    buf = io.BytesIO()
    n = xlsx.stream_workbook(buf, "Ports", iter(ROWS), header=HEADER, rtl=True)
    assert n == 2
    a, b = zipfile.ZipFile(io.BytesIO(mem)), zipfile.ZipFile(buf)
    assert _sheet_data(a, 1) == _sheet_data(b, 1)
    sheet = b.read("xl/worksheets/sheet1.xml").decode()
    assert 'rightToLeft="1"' in sheet and 'state="frozen"' in sheet
    assert '<autoFilter ref="A1:I3"/>' in sheet
    assert b.read("xl/styles.xml") == a.read("xl/styles.xml")
    assert set(a.namelist()) == set(b.namelist())


def test_stream_rolls_over_to_new_sheets_with_the_header() -> None:
    buf = io.BytesIO()
    rows = [[f"r{i}", i] for i in range(12)]
    n = xlsx.stream_workbook(buf, "Data", rows, header=["Name", "N"], max_rows=5, chunk=5)
    assert n == 12
    z = zipfile.ZipFile(buf)
    wb = z.read("xl/workbook.xml").decode()
    assert re.findall(r'<sheet name="([^"]+)"', wb) == ["Data", "Data 2", "Data 3"]
    seen = []
    for i in (1, 2, 3):
        data = _sheet_data(z, i)
        cells = re.findall(r"<t xml:space=\"preserve\">([^<]*)</t>", data)
        assert cells[0] == "Name"  # the header repeated on every sheet
        seen += [c for c in cells[1:] if c.startswith("r")]
        assert data.count("<row ") <= 5
    assert seen == [f"r{i}" for i in range(12)]  # nothing dropped, in order
    with pytest.raises(ValueError):
        xlsx.StreamWorkbook(io.BytesIO(), "x", max_rows=1)


def test_stream_empty_and_bounded_memory(tmp_path: Path) -> None:
    buf = io.BytesIO()
    assert xlsx.stream_workbook(buf, "Empty", [], header=["A"]) == 0
    assert "<row " in _sheet_data(zipfile.ZipFile(buf), 1)
    path = tmp_path / "big.xlsx"
    tracemalloc.start()
    with path.open("wb") as f:
        wb = xlsx.StreamWorkbook(f, "Big", header=["Id", "Text"])
        before = tracemalloc.get_traced_memory()[0]
        for c in range(50):
            wb.write_rows([[c * 2000 + i, f"row {i} " + "x" * 40] for i in range(2000)])
        peak = tracemalloc.get_traced_memory()[1]
        wb.close()
    tracemalloc.stop()
    assert wb.rows == 100_000
    assert peak - before < 20 * 1024 * 1024  # chunks only, not the whole sheet
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None


def test_store_modes_part_and_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = ExportStore(tmp_path)
    store.ensure()
    assert store.root.stat().st_mode & 0o777 == 0o700
    with store.writer(7, "csv") as w:
        w.write(b"abc")
        assert w.part.exists() and w.part.stat().st_mode & 0o777 == 0o600
        size = w.commit()
    assert size == 3 and (store.root / "7.csv").read_bytes() == b"abc"
    with pytest.raises(RuntimeError), store.writer(8, "csv") as w:
        w.write(b"x")
        raise RuntimeError("stop")
    assert not (store.root / "8.csv.part").exists()
    for bad in ("../x.csv", "7.csv/..", "a.csv", "7.csv.part"):
        with pytest.raises(ValueError):
            store.path(bad)
    # quota reached while writing: the .part is deleted, the limit named
    monkeypatch.setattr(files_mod, "CHECK_EVERY", 1024)
    store.configure(max_total_mb=1, min_free_mb=0)
    with pytest.raises(ExportSpaceError) as exc, store.writer(9, "csv") as w:
        for _ in range(2000):
            w.write(b"y" * 1024)
    assert exc.value.limit == "max_total_mb"
    assert exc.value.details()[0]["limit_mb"] == 1
    assert not (store.root / "9.csv.part").exists()
    store.configure(max_total_mb=5120, min_free_mb=10**9)
    with pytest.raises(ExportSpaceError) as exc:
        store.check_space()
    assert exc.value.limit == "min_free_mb"
    # sweep: orphans and .part files
    (store.root / "10.csv.part").write_bytes(b"p")
    (store.root / "11.zip").write_bytes(b"o")
    assert store.sweep({"7.csv"}, parts=True) == 2
    # review R7: a .part written after the kept names were read is not an orphan
    import time as time_mod

    before = time_mod.time()
    (store.root / "12.csv.part").write_bytes(b"starting")
    assert store.sweep({"7.csv"}, parts=False, newer_than=before) == 0
    assert store.sweep({"7.csv"}, parts=False, newer_than=None) == 1
    assert sorted(p.name for p in store.root.iterdir()) == ["7.csv"]
    u = store.usage()
    assert u["used_mb"] == 0 and u["max_total_mb"] == 5120


# ---------------------------------------------------------------------------- with a database
import asyncio  # noqa: E402
import csv  # noqa: E402
import uuid  # noqa: E402
from typing import Any  # noqa: E402

import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402

from tests.conftest import requires_db  # noqa: E402
from tests.test_ops_api import wait_state  # noqa: E402


async def _start(c: httpx.AsyncClient, kind: str, **params: Any) -> httpx.Response:
    return await c.post(
        "/api/operations", json={"kind": kind, "request_id": str(uuid.uuid4()), "params": params}
    )


@requires_db
async def test_audit_csv_background_is_complete(rt: Any, admin: httpx.AsyncClient) -> None:
    r = await _start(admin, "export.audit_csv")
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    assert (
        await admin.put("/api/settings", json={"feature_audit_enabled": True})
    ).status_code == 200
    await admin.put("/api/settings", json={"audit_export_direct_max_rows": 1000})
    rt.operations.flush_interval_s, rt.operations.frame_interval_s = 0.2, 0.05
    try:
        async with rt.sessionmaker() as s:
            await s.execute(
                text(
                    "INSERT INTO audit_log (time, actor_type, actor_name, action, entity_name) "
                    "SELECT now() - make_interval(secs => g), 'system', 'qa', 'qa.row', "
                    "CASE WHEN g = 7 THEN '=cmd()' ELSE 'e' || g END "
                    "FROM generate_series(1, 2500) g"
                )
            )
            await s.commit()
        est = await admin.post(
            "/api/operations/estimate",
            json={"kind": "export.audit_csv", "params": {"action": "qa.row"}},
        )
        assert est.json() == {"rows": 1001, "direct_max": 1000, "direct": False}
        est = await admin.post(
            "/api/operations/estimate",
            json={"kind": "export.audit_csv", "params": {"action": "qa.row", "actor": "nobody"}},
        )
        assert est.json() == {"rows": 0, "direct_max": 1000, "direct": True}
        direct = await admin.get("/api/audit/export.csv", params={"action": "qa.row"})
        assert direct.headers["x-netmon-truncated"] == "true"
        assert len(list(csv.reader(io.StringIO(direct.content.decode("utf-8-sig"))))) == 1001
        r = await _start(admin, "export.audit_csv", action="qa.row")
        assert r.status_code == 202, r.text
        op = r.json()["operation"]
        assert op["state"] in ("queued", "running") and op["params"] == {"action": "qa.row"}
        assert op["file"]["state"] == "building" and op["file"]["name"].endswith(".csv")
        op = await wait_state(admin, op["id"], "succeeded", "failed")
        assert op["state"] == "succeeded", op
        assert op["counters"] == {"rows": 2500} and op["progress"]["total"] == 2500
        f = await admin.get(f"/api/operations/{op['id']}/file")
        assert f.status_code == 200
        rows = list(csv.reader(io.StringIO(f.content.decode("utf-8-sig"))))
        assert len(rows) == 2501 and "'=cmd()" in [x[7] for x in rows]
        # the same bytes as the direct download, only complete
        assert f.content[: len(direct.content)] == direct.content
        assert f.headers["content-disposition"] == direct.headers["content-disposition"]
        r = await _start(
            admin, "export.audit_csv", since="2026-12-02T00:00:00Z", until="2026-12-01T00:00:00Z"
        )
        assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
            "body",
            "params",
            "since",
        ]
        r = await admin.post(f"/api/operations/{op['id']}/rerun")
        assert r.status_code == 202
        await wait_state(admin, r.json()["operation"]["id"], "succeeded")
    finally:
        await rt.drain()
        await admin.put(
            "/api/settings",
            json={"feature_audit_enabled": False, "audit_export_direct_max_rows": 100000},
        )
        rt.operations.flush_interval_s, rt.operations.frame_interval_s = 2.0, 0.5


@requires_db
async def test_audit_csv_cancel_deletes_the_part(rt: Any, admin: httpx.AsyncClient) -> None:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    for p in rt.operations.store.root.iterdir():  # ids restart with every test's TRUNCATE
        p.unlink()
    try:
        async with rt.sessionmaker() as s:
            await s.execute(
                text(
                    "INSERT INTO audit_log (actor_type, action) "
                    "SELECT 'system', 'qa.row' FROM generate_series(1, 20000)"
                )
            )
            await s.commit()
        rt.operations.exports_concurrency = 1
        gate = asyncio.Event()

        async def hold(h: Any) -> None:
            await gate.wait()

        uid = (await admin.get("/api/auth/me")).json()["user"]["id"]
        blocker = await rt.operations.start(user_id=uid, kind="export.ports_csv", queued=True)
        await rt.operations.run(blocker, hold, slot="exports")
        r = await _start(admin, "export.audit_csv", action="qa.row")
        op_id = r.json()["operation"]["id"]
        await asyncio.sleep(0.1)
        assert (await admin.get(f"/api/operations/{op_id}")).json()["state"] == "queued"
        r = await admin.post(f"/api/operations/{op_id}/cancel")
        assert r.status_code == 202
        op = await wait_state(admin, op_id, "cancelled")
        assert op["file"] is None
        gate.set()
        await rt.drain()
        assert not [p for p in rt.operations.store.root.iterdir() if p.name.startswith(f"{op_id}.")]
    finally:
        rt.operations.exports_concurrency = 2
        await admin.put("/api/settings", json={"feature_audit_enabled": False})


@requires_db
async def test_assistant_table_background(rt: Any, admin: httpx.AsyncClient, asst: Any) -> None:
    from tests.test_assistant_export import export_audits, seed_down, table_answer

    await seed_down(admin, rt, 3)
    msg = await table_answer(admin, asst)
    est = await admin.post(
        "/api/operations/estimate",
        json={
            "kind": "export.assistant_table",
            "params": {"source": "shown", "message_id": msg["id"], "index": 0},
        },
    )
    assert est.status_code == 200 and est.json()["rows"] == 1 and est.json()["direct"] is True
    for fmt in ("csv", "xlsx"):
        r = await _start(
            admin, "export.assistant_table", source="data", message_id=msg["id"], seq=1, format=fmt
        )
        assert r.status_code == 202, r.text
        op = r.json()["operation"]
        assert op["params"] == {"source": "data", "format": fmt}
        assert op["target"] == {"type": "message", "id": msg["id"], "name": None}
        op = await wait_state(admin, op["id"], "succeeded", "failed")
        assert op["state"] == "succeeded", op
        assert op["counters"] == {"rows": 3, "capped": 0}
        f = await admin.get(f"/api/operations/{op['id']}/file")
        direct = await admin.get(f"/api/assistant/tables/{msg['id']}/1", params={"format": fmt})
        if fmt == "csv":
            data = f.content.decode("utf-8-sig")
            assert "Hunter" not in data and "public0" not in data  # redacted as the direct file
            assert (
                data.split("\r\n\r\n")[0] == direct.content.decode("utf-8-sig").split("\r\n\r\n")[0]
            )
        else:
            z, zd = (
                zipfile.ZipFile(io.BytesIO(f.content)),
                zipfile.ZipFile(io.BytesIO(direct.content)),
            )
            assert _sheet_data(z, 1) == _sheet_data(zd, 1)
            assert re.findall(
                r'<sheet name="([^"]+)"', z.read("xl/workbook.xml").decode()
            ) == re.findall(r'<sheet name="([^"]+)"', zd.read("xl/workbook.xml").decode())
    audits = [a for a in await export_audits(rt) if a["changes"].get("format")]
    assert len(audits) == 4  # two background files (once each) + two direct downloads
    r = await _start(admin, "export.assistant_table", source="data", message_id=987654, seq=1)
    assert r.status_code == 404
    r = await _start(admin, "export.assistant_table", source="data", message_id=msg["id"])
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"][:2] == ["body", "params"]
