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
    assert sorted(p.name for p in store.root.iterdir()) == ["7.csv"]
    u = store.usage()
    assert u["used_mb"] == 0 and u["max_total_mb"] == 5120
