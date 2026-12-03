"""[1.8.0] Pure parts of the assistant table export (`netmon.assistant.tables`): rows of a tool
result, columns, labels, typed cells, Markdown table parsing (as the chat renders them), the
file's metadata (cap note, time zone, RTL) and the CSV formula guard."""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import UTC, datetime
from xml.etree import ElementTree as ET

from netmon.assistant import links, prompt, tables, tools
from netmon.services import xlsx

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
TZ = tables.zone("Asia/Jerusalem")
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def test_table_ref_grammar_and_links():
    assert tables.table_ref(12, 3) == "table/12/3"
    assert tables.parse_table_ref("table/12/3") == (12, 3)
    assert tables.parse_table_ref("table/x/3") is None
    assert links.is_ref("table/12/3") and links.route("table/12/3") is None
    san = links.sanitize_answer(
        "| a |\n|---|\n| 1 |\n\n[Download](nm:table/12/3) [sw](nm:device/1)",
        ["table/12/3", "device/1"],
    )
    assert "(nm:table/12/3)" in san.text  # the link survives (it becomes the download control)
    assert [s["ref"] for s in san.sources] == ["device/1"]  # no source chip for a table
    forged = links.sanitize_answer("[x](nm:table/99/1)", ["device/1"])
    assert "nm:table" not in forged.text  # a ref no tool issued is plain text


def test_find_rows_largest_list_of_objects():
    data = {"counts": {"down": 2}, "items": [{"a": 1}, {"a": 2}], "tags": ["x", "y", "z"]}
    assert tables.find_rows(data) == [{"a": 1}, {"a": 2}]
    assert tables.find_rows({"device": {"sensors": [{"n": 1}]}}) == [{"n": 1}]
    assert tables.find_rows({"text": "no rows"}) is None
    assert tables.find_rows({"items": []}) is None


def test_flatten_and_columns():
    row = {
        "ref": "sensor/1",
        "device_ref": "device/2",
        "sensor_id": 1,
        "name": "ping",
        "vlans": [10, 20],
        "neighbor": {"name": "sw2", "port": "Gi0/1", "ref": "device/3"},
        "macs": [{"name": "a"}, {"mac": "00:11"}],
    }
    flat = tables.flatten(row)
    assert "ref" not in flat and "device_ref" not in flat and "neighbor.ref" not in flat
    assert flat["vlans"] == "10, 20"
    assert flat["neighbor.name"] == "sw2" and flat["neighbor.port"] == "Gi0/1"
    assert flat["macs"] == "a; 00:11"
    cols = tables.columns_of([flat, {"extra": 1}])
    assert cols[-1] == "sensor_id" and cols[0] == "name" and "extra" in cols


def test_header_labels_he_en():
    assert tables.header_label("device_name", "en") == "Device"
    assert tables.header_label("device_name", "he") == "התקן"
    assert tables.header_label("neighbor.name", "en") == "neighbor: Name"
    assert tables.header_label("weird_key", "he") == "Weird key"


def test_typed_values_dates_numbers_text():
    v = tables.typed("2026-11-30T10:00:00Z", TZ)
    assert v == datetime(2026, 11, 30, 12, 0)  # local wall time (UTC+2), real date
    assert tables.typed(5, TZ) == 5 and tables.typed(2.5, TZ) == 2.5
    assert tables.typed(True, TZ) is True
    assert tables.typed("Gi1/0/1", TZ) == "Gi1/0/1"
    assert tables.typed("2026-11-30", TZ) == "2026-11-30"  # no time zone → text
    assert tables.shown_typed(" 1000 ") == 1000 and tables.shown_typed("2.5") == 2.5
    assert tables.shown_typed("007") == "007" and tables.shown_typed("1/0/1") == "1/0/1"


def test_markdown_tables_like_the_chat():
    text = (
        "Intro\n"
        "```\n| not | a |\n|---|---|\n| table | x |\n```\n"
        "| Device | Status |\n"
        "|:---|---:|\n"
        "| [core-sw](nm:device/1) | **down** |\n"
        "| a\\|b | `x` |\n"
        "\n[Download](nm:table/5/1)\n\n"
        "Count:\n"
        "Kind | N\n"
        "--- | ---\n"
        "down | 3\n"
    )
    found = tables.markdown_tables(text)
    assert len(found) == 2
    assert found[0].header == ["Device", "Status"]
    assert found[0].rows == [["core-sw", "down"], ["a|b", "x"]]
    assert found[1].header == ["Kind", "N"] and found[1].rows == [["down", "3"]]
    assert tables.markdown_tables("| a | b |\n|---|\n| 1 | 2 |") == []  # column count differs


def _xlsx_sheets(data: bytes) -> list[ET.Element]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = sorted(n for n in z.namelist() if n.startswith("xl/worksheets/"))
        return [ET.fromstring(z.read(n)) for n in names]


def _strings(sheet: ET.Element) -> list[str]:
    return [t.text or "" for t in sheet.iter(f"{{{NS['m']}}}t")]


def _export(lang: str, capped: bool = False, n: int = 2) -> tables.Export:
    rows = [
        {"device_name": f"sw{i}", "status": "down", "since": "2026-11-30T10:00:00Z",
         "message": "=cmd|' /C calc'!A0", "errors_24h": i}
        for i in range(n)
    ]  # fmt: skip
    return tables.data_export(
        rows,
        tool="list_problems",
        capped=capped,
        lang=lang,
        tz=TZ,
        question="ports down? password=<secret removed>",
        username="admin",
        generated_at=NOW,
        answered_at=NOW,
    )


def test_data_export_xlsx_metadata_and_rtl():
    exp = _export("he")
    data_sheet, about = _xlsx_sheets(exp.xlsx())
    view = data_sheet.find("m:sheetViews/m:sheetView", NS)
    assert view.get("rightToLeft") == "1"
    assert "התקן" in _strings(data_sheet) and "sw1" in _strings(data_sheet)
    meta = _strings(about)
    assert "השאלה" in meta and "ports down? password=<secret removed>" in meta
    assert any("2026-11-30 14:00:00 (Asia/Jerusalem, UTC+02:00)" in s for s in meta)
    assert "כל השורות כלולות." in meta and "admin" in meta
    assert any("נתוני המערכת: תקלות נוכחיות" in s for s in meta)
    # the dangerous message is text with the quotePrefix style, never a formula
    guarded = [
        c for c in data_sheet.iter(f"{{{NS['m']}}}c") if c.get("s") == str(xlsx.S_TEXT_GUARD)
    ]
    assert len(guarded) == 2 and data_sheet.find(".//m:f", NS) is None
    en = _export("en")
    assert (
        _xlsx_sheets(en.xlsx())[0].find("m:sheetViews/m:sheetView", NS).get("rightToLeft") is None
    )


def test_cap_note():
    exp = _export("en", capped=True)
    assert exp.capped
    meta = dict((k, v) for k, v in exp.meta_rows())
    assert meta["Row limit"].startswith("Capped at 2 rows")
    many = tables.data_export(
        [{"a": i} for i in range(tables.EXPORT_MAX_ROWS + 5)],
        tool="x", capped=False, lang="en", tz=TZ, question="", username="u",
        generated_at=NOW, answered_at=None,
    )  # fmt: skip
    assert len(many.rows) == tables.EXPORT_MAX_ROWS and many.capped


def test_csv_bom_guard_and_metadata():
    raw = _export("en").csv()
    assert raw.startswith("﻿".encode())
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    assert rows[0][:3] == ["Device", "Status", "Since"]
    assert rows[1][2] == "2026-11-30 12:00:00"  # local time, not UTC
    assert rows[1][3].startswith("'=cmd")  # the audit CSV formula guard
    assert ["# Rows", "2"] in rows and ["# Generated by", "admin"] in rows


def test_shown_export_is_labelled():
    tbl = tables.MdTable(["Kind", "N"], [["down", "3"]])
    exp = tables.shown_export(
        tbl, lang="en", tz=TZ, question="q", username="u", generated_at=NOW, answered_at=NOW
    )
    assert exp.rows == [["down", 3]]
    meta = dict((k, v) for k, v in exp.meta_rows())
    assert meta["Source"].startswith("As shown in the chat")


def test_filename_ascii():
    assert tables.filename("data", "list_problems", NOW, TZ, "xlsx") == (
        "netmon-list_problems-20261130-1400.xlsx"
    )
    assert tables.filename("shown", None, NOW, TZ, "csv").startswith("netmon-chat-table-")


def test_export_tool_offered_for_ask_only_and_prompt():
    g = tools.GateInfo(features={}, purpose="ask")
    assert "export_table" in [t.name for t in tools.available(g)]
    g2 = tools.GateInfo(features={}, purpose="chat_ask")
    assert "export_table" not in [t.name for t in tools.available(g2)]
    desc = tools.REGISTRY["export_table"].description
    assert "Excel" in desc and "אקסל" in desc and "CSV" in desc
    ctx = prompt.PromptCtx(now=NOW)
    assert "export_table" in prompt.system_prompt("ask", ctx)
    assert "export_table" not in prompt.system_prompt("chat_ask", ctx)
    assert "export_table" not in prompt.system_prompt("explain", ctx)
