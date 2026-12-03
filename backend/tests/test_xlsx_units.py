"""[1.8.0] The standard-library XLSX writer (`netmon.services.xlsx`): package structure, typed
cells, escaping, right-to-left sheets, frozen bold header, formula-injection guard."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from xml.etree import ElementTree as ET

import pytest

from netmon.services import xlsx

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def parts(data: bytes) -> dict[str, ET.Element]:
    """Every XML part of the package, parsed (fails on malformed XML)."""
    out = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.testzip() is None
        for name in z.namelist():
            out[name] = ET.fromstring(z.read(name))
    return out


def cells(sheet: ET.Element) -> dict[str, ET.Element]:
    return {c.get("r"): c for c in sheet.iter(f"{{{NS['m']}}}c")}


def text_of(c: ET.Element) -> str:
    t = c.find("m:is/m:t", NS)
    assert t is not None
    return t.text or ""


def test_package_parts_and_relationships():
    data = xlsx.workbook(
        [xlsx.Sheet("Data", [["a", "b"], [1, 2]]), xlsx.Sheet("About", [["k", "v"]])],
        title="T & <x>",
        creator="admin",
    )
    p = parts(data)
    for name in (
        "[Content_Types].xml",
        "_rels/.rels",
        "docProps/core.xml",
        "docProps/app.xml",
        "xl/workbook.xml",
        "xl/_rels/workbook.xml.rels",
        "xl/styles.xml",
        "xl/worksheets/sheet1.xml",
        "xl/worksheets/sheet2.xml",
    ):
        assert name in p, name
    sheets = p["xl/workbook.xml"].findall("m:sheets/m:sheet", NS)
    assert [s.get("name") for s in sheets] == ["Data", "About"]
    rels = {r.get("Target") for r in p["xl/_rels/workbook.xml.rels"]}
    assert {"worksheets/sheet1.xml", "worksheets/sheet2.xml", "styles.xml"} <= rels
    core = ET.tostring(p["docProps/core.xml"], encoding="unicode")
    assert "T &amp; &lt;x&gt;" in core


def test_typed_cells_numbers_dates_bools_strings():
    when = datetime(2026, 11, 30, 14, 5, 6)
    rows = [
        ["int", "float", "dec", "dt", "d", "bool", "str", "none", "bigint"],
        [42, 2.5, Decimal("1.25"), when, date(2026, 1, 2), True, "Gi1/0/1", None, 10**16],
    ]
    p = parts(xlsx.workbook([xlsx.Sheet("S", rows)]))
    c = cells(p["xl/worksheets/sheet1.xml"])
    assert c["A2"].get("t") is None and c["A2"].findtext("m:v", namespaces=NS) == "42"
    assert c["B2"].findtext("m:v", namespaces=NS) == "2.5"
    assert c["C2"].findtext("m:v", namespaces=NS) == "1.25"
    # real dates: a serial number with a date style, not text
    assert c["D2"].get("t") is None and c["D2"].get("s") == str(xlsx.S_DATETIME)
    serial = float(c["D2"].findtext("m:v", namespaces=NS))
    assert serial == pytest.approx(46356 + (14 * 3600 + 5 * 60 + 6) / 86400)
    assert c["E2"].get("s") == str(xlsx.S_DATE)
    assert c["E2"].findtext("m:v", namespaces=NS) == "46024"
    assert c["F2"].get("t") == "b" and c["F2"].findtext("m:v", namespaces=NS) == "1"
    assert c["G2"].get("t") == "inlineStr" and text_of(c["G2"]) == "Gi1/0/1"
    assert "H2" not in c  # None → empty cell
    # beyond 15 digits Excel would round: written as text, exact
    assert c["I2"].get("t") == "inlineStr" and text_of(c["I2"]) == str(10**16)


def test_aware_datetime_keeps_wall_clock():
    aware = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    assert xlsx.excel_serial(aware) == xlsx.excel_serial(datetime(2026, 1, 1, 12, 0))


def test_escaping_and_illegal_characters():
    nasty = 'a & b < c > d "q" \x00\x07bell _x0041_ line1\nline2 cr\r end'
    p = parts(xlsx.workbook([xlsx.Sheet("S", [["h"], [nasty]])]))
    t = text_of(cells(p["xl/worksheets/sheet1.xml"])["A2"])
    assert "\x00" not in t and "\x07" not in t
    assert 'a & b < c > d "q" ' in t  # parsed back to the original characters
    assert "_x005F_x0041_" in t  # a literal _xHHHH_ is protected from OOXML unescaping
    assert "line1\nline2" in t
    assert "cr_x000D_ end" in t  # CR kept as the OOXML escape


def test_long_text_is_capped():
    p = parts(xlsx.workbook([xlsx.Sheet("S", [["h"], ["x" * 40000]])]))
    assert len(text_of(cells(p["xl/worksheets/sheet1.xml"])["A2"])) == xlsx.MAX_CELL_CHARS


@pytest.mark.parametrize("value", ["=1+2", "+1", "-2+3", "@SUM(A1)", "\tx", "\rcmd"])
def test_formula_injection_guard(value: str):
    p = parts(xlsx.workbook([xlsx.Sheet("S", [["h"], [value]])]))
    c = cells(p["xl/worksheets/sheet1.xml"])["A2"]
    assert c.get("t") == "inlineStr" and c.find("m:f", NS) is None
    assert c.get("s") == str(xlsx.S_TEXT_GUARD)
    xf = p["xl/styles.xml"].findall("m:cellXfs/m:xf", NS)[xlsx.S_TEXT_GUARD]
    assert xf.get("quotePrefix") == "1" and xf.get("numFmtId") == "49"


def test_numbers_are_not_guarded():
    c = cells(parts(xlsx.workbook([xlsx.Sheet("S", [["h"], [-5]])]))["xl/worksheets/sheet1.xml"])
    assert c["A2"].get("t") is None and c["A2"].findtext("m:v", namespaces=NS) == "-5"


def test_header_bold_frozen_autofilter_and_widths():
    rows = [["Name", "Speed"], ["Gi1/0/1", 1000], ["TenGigabitEthernet1/1/1", 10000]]
    p = parts(xlsx.workbook([xlsx.Sheet("S", rows)]))
    sh = p["xl/worksheets/sheet1.xml"]
    c = cells(sh)
    assert c["A1"].get("s") == str(xlsx.S_BOLD) and c["B1"].get("s") == str(xlsx.S_BOLD)
    bold_xf = p["xl/styles.xml"].findall("m:cellXfs/m:xf", NS)[xlsx.S_BOLD]
    fonts = p["xl/styles.xml"].findall("m:fonts/m:font", NS)
    assert fonts[int(bold_xf.get("fontId"))].find("m:b", NS) is not None
    pane = sh.find("m:sheetViews/m:sheetView/m:pane", NS)
    assert pane is not None and pane.get("state") == "frozen" and pane.get("ySplit") == "1"
    assert sh.find("m:autoFilter", NS).get("ref") == "A1:B3"
    widths = [float(col.get("width")) for col in sh.findall("m:cols/m:col", NS)]
    assert widths[0] >= len("TenGigabitEthernet1/1/1") and widths[1] >= 8
    dn = p["xl/workbook.xml"].find("m:definedNames/m:definedName", NS)
    assert dn.get("name") == "_xlnm._FilterDatabase" and dn.text == "'S'!$A$1:$B$3"


def test_given_widths_and_rtl_flag():
    p = parts(
        xlsx.workbook(
            [xlsx.Sheet("נתונים", [["שם"], ["מתג"]], widths=[33], rtl=True)],
        )
    )
    view = p["xl/worksheets/sheet1.xml"].find("m:sheetViews/m:sheetView", NS)
    assert view.get("rightToLeft") == "1"
    col = p["xl/worksheets/sheet1.xml"].find("m:cols/m:col", NS)
    assert float(col.get("width")) == 33
    assert p["xl/workbook.xml"].find("m:sheets/m:sheet", NS).get("name") == "נתונים"
    ltr = parts(xlsx.workbook([xlsx.Sheet("S", [["a"]])]))
    assert (
        ltr["xl/worksheets/sheet1.xml"].find("m:sheetViews/m:sheetView", NS).get("rightToLeft")
        is None
    )


def test_sheet_names_sanitized_and_unique():
    used: set[str] = set()
    assert xlsx.sheet_name("a/b:c*?[x]", used) == "a b c   x"
    assert xlsx.sheet_name("x" * 40, used) == "x" * 31
    assert xlsx.sheet_name("X" * 40, used) == "X" * 27 + " (2)"  # case-insensitive clash
    assert xlsx.sheet_name("", set()) == "Sheet"


def test_col_letters():
    assert [xlsx.col_letter(i) for i in (0, 25, 26, 27, 701, 702)] == [
        "A", "Z", "AA", "AB", "ZZ", "AAA",
    ]  # fmt: skip
    with pytest.raises(ValueError):
        xlsx.col_letter(xlsx.MAX_COLS)


def test_empty_workbook_rejected_and_empty_sheet_ok():
    with pytest.raises(ValueError):
        xlsx.workbook([])
    p = parts(xlsx.workbook([xlsx.Sheet("S", [])]))
    assert p["xl/worksheets/sheet1.xml"].find("m:dimension", NS).get("ref") == "A1:A1"
