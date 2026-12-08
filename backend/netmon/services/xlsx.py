"""[1.8.0] A small XLSX (Office Open XML SpreadsheetML) writer on the standard library only
(`zipfile` + XML text), no third-party dependency.

What it writes (enough for data exports, nothing more):

- one or more sheets; each sheet a list of rows, the first row a **bold, frozen header** with an
  auto filter (optional),
- column widths (given, or estimated from the content),
- typed cells: ``int`` / ``float`` / ``Decimal`` → real numbers, ``bool`` → boolean,
  ``datetime`` / ``date`` → real Excel dates (serial numbers with a date format; an aware
  ``datetime`` is written with its own wall-clock time, so convert it to the display zone first),
  ``str`` → inline strings (XML-escaped, illegal XML characters removed, OOXML ``_xHHHH_``
  sequences escaped, ≤ 32 767 characters),
- a sheet can be **right-to-left** (`Sheet.rtl`, Hebrew),
- **formula-injection guard**: a text cell starting with ``=``, ``+``, ``-``, ``@``, tab or CR
  gets the ``quotePrefix`` text style, so Excel / LibreOffice show it as text and keep it text
  when the cell is edited (an inline string is never a formula by itself; the prefix also
  survives a re-save as CSV in Excel). Integers beyond 15 digits are written as text so they
  stay exact.

Usage::

    data = workbook([Sheet("Ports", [["Name", "Speed"], ["Gi1/0/1", 1000]], rtl=False)],
                    title="Ports", creator="admin")
"""

from __future__ import annotations

import io
import math
import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_CELL_CHARS = 32767
MAX_ROWS = 1_048_576
MAX_COLS = 16_384
INJECTION_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
MAX_EXACT_INT = 10**15  # Excel keeps 15 significant digits

# cellXfs indexes (see _STYLES)
S_DEFAULT = 0
S_BOLD = 1
S_DATETIME = 2
S_DATE = 3
S_TEXT_GUARD = 4
S_WRAP = 5
S_BOLD_GUARD = 6

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_PKG_R = "http://schemas.openxmlformats.org/package/2006/relationships"
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_EPOCH = datetime(1899, 12, 30)

# XML 1.0 forbids most C0 controls; also drop non-characters and lone surrogates.
_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿\ud800-\udfff]")
# OOXML reads `_xHHHH_` inside strings as an escaped character: escape the underscore itself.
_OOXML_ESC = re.compile(r"_(x[0-9A-Fa-f]{4}_)")
_SHEET_NAME_BAD = re.compile(r"[\[\]:*?/\\]")


@dataclass
class Sheet:
    name: str
    rows: Sequence[Sequence[Any]]
    header: bool = True  # first row bold, frozen, with an auto filter
    widths: Sequence[float] | None = None  # character widths; None = estimated
    rtl: bool = False
    wrap_columns: Sequence[int] = ()  # 0-based columns whose text cells wrap (metadata values)
    bold_columns: Sequence[int] = ()  # 0-based columns written bold (metadata keys)


# --------------------------------------------------------------------------- helpers
def col_letter(index: int) -> str:
    """0 → A, 25 → Z, 26 → AA …"""
    if index < 0 or index >= MAX_COLS:
        raise ValueError("column out of range")
    out = ""
    n = index + 1
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def xml_text(value: str) -> str:
    """Text for an element body: illegal characters removed, ``&<>`` escaped, CR kept as the
    OOXML escape ``_x000D_``, a literal ``_xHHHH_`` protected."""
    s = _ILLEGAL.sub("", value)
    s = _OOXML_ESC.sub(r"_x005F_\1", s)
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return s.replace("\r", "_x000D_")


def xml_attr(value: str) -> str:
    s = _ILLEGAL.sub("", value).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def needs_guard(value: str) -> bool:
    return value[:1] in INJECTION_PREFIXES


def excel_serial(value: datetime | date) -> float:
    """Days since 1899-12-30 (the 1900 date system; dates after 1900-03-01 are exact)."""
    if isinstance(value, datetime):
        naive = value.replace(tzinfo=None)
    else:
        naive = datetime.combine(value, time())
    delta: timedelta = naive - _EPOCH
    return delta.days + delta.seconds / 86400 + delta.microseconds / 86_400_000_000


def sheet_name(name: str, used: set[str]) -> str:
    base = _SHEET_NAME_BAD.sub(" ", _ILLEGAL.sub("", name or "")).strip().strip("'")[:31]
    base = base or "Sheet"
    out = base
    n = 2
    while out.lower() in used:
        suffix = f" ({n})"
        out = base[: 31 - len(suffix)] + suffix
        n += 1
    used.add(out.lower())
    return out


def _display_len(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, datetime):
        return 19
    if isinstance(value, date):
        return 10
    s = str(value)
    return max((len(line) for line in s.split("\n")), default=0)


def estimate_widths(rows: Sequence[Sequence[Any]], sample: int = 500) -> list[float]:
    ncols = max((len(r) for r in rows), default=0)
    out: list[float] = []
    for c in range(ncols):
        longest = 0
        for r in rows[:sample]:
            if c < len(r):
                longest = max(longest, _display_len(r[c]))
        out.append(float(min(60, max(8, longest + 2))))
    return out


def _number(value: Any) -> str | None:
    """The `<v>` text of a numeric value, or None when it must be written as text."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value) if abs(value) < MAX_EXACT_INT else None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return repr(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        return format(value, "f")
    return None


def _cell(ref: str, value: Any, *, bold: bool, wrap: bool) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        style = f' s="{S_BOLD}"' if bold else ""
        return f'<c r="{ref}" t="b"{style}><v>{1 if value else 0}</v></c>'
    num = _number(value)
    if num is not None:
        style = f' s="{S_BOLD}"' if bold else ""
        return f'<c r="{ref}"{style}><v>{num}</v></c>'
    if isinstance(value, datetime):
        return f'<c r="{ref}" s="{S_DATETIME}"><v>{excel_serial(value)!r}</v></c>'
    if isinstance(value, date):
        return f'<c r="{ref}" s="{S_DATE}"><v>{int(excel_serial(value))}</v></c>'
    text = value if isinstance(value, str) else str(value)
    text = text[:MAX_CELL_CHARS]
    if needs_guard(text):
        style = S_BOLD_GUARD if bold else S_TEXT_GUARD
    elif bold:
        style = S_BOLD
    elif wrap:
        style = S_WRAP
    else:
        style = S_DEFAULT
    s = f' s="{style}"' if style else ""
    return (
        f'<c r="{ref}" t="inlineStr"{s}><is><t xml:space="preserve">{xml_text(text)}</t></is></c>'
    )


# --------------------------------------------------------------------------- parts
def _sheet_xml(sheet: Sheet, selected: bool) -> tuple[str, str | None]:
    rows = list(sheet.rows)[:MAX_ROWS]
    ncols = min(MAX_COLS, max((len(r) for r in rows), default=0))
    widths = list(sheet.widths) if sheet.widths is not None else estimate_widths(rows)
    last = f"{col_letter(max(ncols, 1) - 1)}{max(len(rows), 1)}"
    dim = f"A1:{last}"
    view_attrs = ' workbookViewId="0"'
    if sheet.rtl:
        view_attrs += ' rightToLeft="1"'
    if selected:
        view_attrs += ' tabSelected="1"'
    if sheet.header and len(rows) >= 1:
        pane = (
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
            '<selection pane="bottomLeft" activeCell="A2" sqref="A2"/>'
        )
    else:
        pane = '<selection activeCell="A1" sqref="A1"/>'
    parts = [
        _XML,
        f'<worksheet xmlns="{_NS}" xmlns:r="{_NS_R}">',
        f'<dimension ref="{dim}"/>',
        f"<sheetViews><sheetView{view_attrs}>{pane}</sheetView></sheetViews>",
        '<sheetFormatPr defaultRowHeight="15"/>',
    ]
    if ncols:
        parts.append("<cols>")
        for i in range(ncols):
            w = widths[i] if i < len(widths) else 10.0
            parts.append(
                f'<col min="{i + 1}" max="{i + 1}" width="{float(w):.2f}" customWidth="1"/>'
            )
        parts.append("</cols>")
    parts.append("<sheetData>")
    bold_cols = set(sheet.bold_columns)
    wrap_cols = set(sheet.wrap_columns)
    for r_i, row in enumerate(rows):
        header = sheet.header and r_i == 0
        cells = "".join(
            _cell(
                f"{col_letter(c_i)}{r_i + 1}",
                v,
                bold=header or c_i in bold_cols,
                wrap=c_i in wrap_cols,
            )
            for c_i, v in enumerate(list(row)[:ncols])
        )
        parts.append(f'<row r="{r_i + 1}">{cells}</row>')
    parts.append("</sheetData>")
    filter_ref = None
    if sheet.header and ncols and len(rows) >= 1:
        filter_ref = dim
        parts.append(f'<autoFilter ref="{dim}"/>')
    parts.append(
        '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/>'
    )
    parts.append("</worksheet>")
    return "".join(parts), filter_ref


_STYLES = (
    _XML + f'<styleSheet xmlns="{_NS}">'
    '<numFmts count="2"><numFmt numFmtId="164" formatCode="yyyy-mm-dd hh:mm:ss"/>'
    '<numFmt numFmtId="165" formatCode="yyyy-mm-dd"/></numFmts>'
    '<fonts count="2"><font><sz val="11"/><name val="Calibri"/><family val="2"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/><family val="2"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="7">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
    '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="165" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
    '<xf numFmtId="49" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" '
    'quotePrefix="1"/>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1">'
    '<alignment wrapText="1" vertical="top"/></xf>'
    '<xf numFmtId="49" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1" '
    'applyNumberFormat="1" quotePrefix="1"/>'
    "</cellXfs>"
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    "</styleSheet>"
)


def _iso_utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def workbook(
    sheets: Sequence[Sheet],
    *,
    title: str | None = None,
    creator: str | None = None,
    created: datetime | None = None,
) -> bytes:
    """The bytes of an .xlsx file with `sheets` (the first one is selected)."""
    if not sheets:
        raise ValueError("a workbook needs at least one sheet")
    used: set[str] = set()
    names = [sheet_name(s.name, used) for s in sheets]
    sheet_parts: list[tuple[str, str | None]] = [
        _sheet_xml(s, i == 0) for i, s in enumerate(sheets)
    ]
    n = len(sheets)
    ct = [
        _XML,
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
        '<Override PartName="/xl/workbook.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
    ]
    for i in range(n):
        ct.append(
            f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" ContentType="application/'
            'vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
    ct += [
        '<Override PartName="/xl/styles.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
        '<Override PartName="/docProps/core.xml" '
        'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>',
        '<Override PartName="/docProps/app.xml" ContentType="application/'
        'vnd.openxmlformats-officedocument.extended-properties+xml"/>',
        "</Types>",
    ]
    root_rels = (
        _XML + f'<Relationships xmlns="{_NS_PKG_R}">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/officeDocument" Target="xl/workbook.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/'
        'relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/extended-properties" Target="docProps/app.xml"/>'
        "</Relationships>"
    )
    wb_rels = [_XML, f'<Relationships xmlns="{_NS_PKG_R}">']
    for i in range(n):
        wb_rels.append(
            f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/'
            f'officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i + 1}.xml"/>'
        )
    wb_rels.append(
        f'<Relationship Id="rId{n + 1}" Type="http://schemas.openxmlformats.org/officeDocument/'
        '2006/relationships/styles" Target="styles.xml"/>'
    )
    wb_rels.append("</Relationships>")
    wb = [
        _XML,
        f'<workbook xmlns="{_NS}" xmlns:r="{_NS_R}">',
        '<bookViews><workbookView activeTab="0"/></bookViews><sheets>',
    ]
    for i, name in enumerate(names):
        wb.append(f'<sheet name="{xml_attr(name)}" sheetId="{i + 1}" r:id="rId{i + 1}"/>')
    wb.append("</sheets>")
    defined = []
    for i, (_, fref) in enumerate(sheet_parts):
        if fref:
            a, b = fref.split(":")
            quoted = names[i].replace("'", "''")
            abs_ref = f"$A${a[1:]}:${re.sub(r'\d', '', b)}${re.sub(r'\D', '', b)}"
            defined.append(
                f'<definedName name="_xlnm._FilterDatabase" localSheetId="{i}" hidden="1">'
                f"{xml_text(chr(39) + quoted + chr(39))}!{abs_ref}</definedName>"
            )
    if defined:
        wb.append("<definedNames>" + "".join(defined) + "</definedNames>")
    wb.append("</workbook>")
    stamp = _iso_utc(created or datetime.now(UTC))
    core = (
        _XML + '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/'
        'metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f"<dc:title>{xml_text(title or '')}</dc:title>"
        f"<dc:creator>{xml_text(creator or '')}</dc:creator>"
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{stamp}</dcterms:created>'
        f'<dcterms:modified xsi:type="dcterms:W3CDTF">{stamp}</dcterms:modified>'
        "</cp:coreProperties>"
    )
    app = (
        _XML + '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/'
        'extended-properties"><Application>NetworkMonitor</Application></Properties>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "".join(ct))
        z.writestr("_rels/.rels", root_rels)
        z.writestr("docProps/core.xml", core)
        z.writestr("docProps/app.xml", app)
        z.writestr("xl/workbook.xml", "".join(wb))
        z.writestr("xl/_rels/workbook.xml.rels", "".join(wb_rels))
        z.writestr("xl/styles.xml", _STYLES)
        for i, (xml, _) in enumerate(sheet_parts):
            z.writestr(f"xl/worksheets/sheet{i + 1}.xml", xml)
    return buf.getvalue()


# --------------------------------------------------------------------------- streaming
class StreamWorkbook:
    """[ops] A workbook written row by row into a file (bounded memory, any number of rows):
    the sheet XML goes straight into its ZIP entry (`ZIP_DEFLATED`, ZIP64). A sheet holds at
    most `max_rows` rows (Excel: 1 048 576) including its header; more rows continue on
    "<name> 2", "<name> 3", … with the header repeated (visible, nothing dropped).

    The cells are written exactly as by `workbook` (types, formula guard, RTL, frozen bold
    header with an auto filter). Column widths are given or estimated from the first rows
    written. Blocking file I/O: call `write_rows` / `close` through ``asyncio.to_thread`` for
    large chunks::

        wb = StreamWorkbook(f, "Audit", header=["Time", "Actor"], rtl=False)
        for chunk in chunks:
            wb.write_rows(chunk)
        wb.close()
    """

    def __init__(
        self,
        target: Any,
        sheet: str,
        *,
        header: Sequence[Any] | None = None,
        widths: Sequence[float] | None = None,
        rtl: bool = False,
        wrap_columns: Sequence[int] = (),
        title: str | None = None,
        creator: str | None = None,
        created: datetime | None = None,
        max_rows: int = MAX_ROWS,
    ) -> None:
        if max_rows < 2:
            raise ValueError("a sheet needs room for the header and one row")
        self._zip = zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, allowZip64=True)
        self.base = sheet or "Sheet"
        self.header = list(header) if header is not None else None
        self.widths = list(widths) if widths is not None else None
        self.rtl = rtl
        self.wrap = set(wrap_columns)
        self.title, self.creator, self.created = title, creator, created
        self.max_rows = min(max_rows, MAX_ROWS)
        self.ncols = min(MAX_COLS, len(self.header)) if self.header else 0
        self.names: list[str] = []
        self.filters: list[str | None] = []
        self._used: set[str] = set()
        self._entry: Any = None
        self._row = 0  # rows written in the open sheet
        self.rows = 0  # data rows written (without headers)
        self.closed = False

    # ------------------------------------------------------------ sheets
    def _open_sheet(self, sample: Sequence[Sequence[Any]]) -> None:
        n = len(self.names) + 1
        self.names.append(sheet_name(self.base if n == 1 else f"{self.base} {n}", self._used))
        if not self.ncols:
            self.ncols = min(MAX_COLS, max((len(r) for r in sample), default=0))
        if self.widths is None:
            rows = ([self.header] if self.header else []) + list(sample[:500])
            self.widths = estimate_widths(rows) if rows else []
        self._entry = self._zip.open(f"xl/worksheets/sheet{n}.xml", "w", force_zip64=True)
        view = ' workbookViewId="0"' + (' rightToLeft="1"' if self.rtl else "")
        if n == 1:
            view += ' tabSelected="1"'
        if self.header:
            pane = (
                '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
                '<selection pane="bottomLeft" activeCell="A2" sqref="A2"/>'
            )
        else:
            pane = '<selection activeCell="A1" sqref="A1"/>'
        parts = [
            _XML,
            f'<worksheet xmlns="{_NS}" xmlns:r="{_NS_R}">',
            f"<sheetViews><sheetView{view}>{pane}</sheetView></sheetViews>",
            '<sheetFormatPr defaultRowHeight="15"/>',
        ]
        if self.ncols:
            parts.append("<cols>")
            for i in range(self.ncols):
                w = self.widths[i] if i < len(self.widths) else 10.0
                parts.append(
                    f'<col min="{i + 1}" max="{i + 1}" width="{float(w):.2f}" customWidth="1"/>'
                )
            parts.append("</cols>")
        parts.append("<sheetData>")
        self._row = 0
        self._entry.write("".join(parts).encode("utf-8"))
        if self.header:
            self._entry.write(self._row_xml(self.header, header=True).encode("utf-8"))

    def _row_xml(self, row: Sequence[Any], header: bool = False) -> str:
        self._row += 1
        r = self._row
        cells = "".join(
            _cell(f"{col_letter(c)}{r}", v, bold=header, wrap=c in self.wrap)
            for c, v in enumerate(list(row)[: self.ncols])
        )
        return f'<row r="{r}">{cells}</row>'

    def _close_sheet(self) -> None:
        if self._entry is None:
            return
        tail = ["</sheetData>"]
        ref = None
        if self.header and self.ncols:
            ref = f"A1:{col_letter(self.ncols - 1)}{max(self._row, 1)}"
            tail.append(f'<autoFilter ref="{ref}"/>')
        tail.append(
            '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" '
            'footer="0.3"/></worksheet>'
        )
        self._entry.write("".join(tail).encode("utf-8"))
        self._entry.close()
        self._entry = None
        self.filters.append(ref)

    # ------------------------------------------------------------ rows
    def write_rows(self, rows: Sequence[Sequence[Any]] | Any) -> int:
        """Append data rows; returns how many were written."""
        rows = list(rows)
        if self.closed:
            raise ValueError("the workbook is closed")
        n = 0
        buf: list[str] = []
        for row in rows:
            if self._entry is None:
                self._open_sheet(rows[n:])
            elif self._row >= self.max_rows:
                self._entry.write("".join(buf).encode("utf-8"))
                buf = []
                self._close_sheet()
                self._open_sheet(rows[n:])
            buf.append(self._row_xml(row))
            n += 1
            if len(buf) >= 1000:
                self._entry.write("".join(buf).encode("utf-8"))
                buf = []
        if buf:
            self._entry.write("".join(buf).encode("utf-8"))
        self.rows += n
        return n

    def add_sheet(self, sheet: Sheet) -> None:
        """A further, small sheet given in memory (e.g. "About"), after the streamed rows."""
        if self._entry is None and not self.names:
            self._open_sheet([])
        self._close_sheet()
        n = len(self.names) + 1
        self.names.append(sheet_name(sheet.name, self._used))
        xml, ref = _sheet_xml(sheet, False)
        self._zip.writestr(f"xl/worksheets/sheet{n}.xml", xml)
        self.filters.append(ref)

    def close(self) -> int:
        """Finish the file (an empty export still has one sheet with its header); returns the
        number of data rows."""
        if self.closed:
            return self.rows
        if self._entry is None and not self.names:
            self._open_sheet([])
        self._close_sheet()
        self._write_parts()
        self._zip.close()
        self.closed = True
        return self.rows

    def _write_parts(self) -> None:
        n = len(self.names)
        ct = [
            _XML,
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
            '<Default Extension="xml" ContentType="application/xml"/>',
            '<Override PartName="/xl/workbook.xml" ContentType="application/'
            'vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        ]
        for i in range(n):
            ct.append(
                f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" ContentType="application/'
                'vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            )
        ct += [
            '<Override PartName="/xl/styles.xml" ContentType="application/'
            'vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
            '<Override PartName="/docProps/core.xml" '
            'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>',
            '<Override PartName="/docProps/app.xml" ContentType="application/'
            'vnd.openxmlformats-officedocument.extended-properties+xml"/>',
            "</Types>",
        ]
        root_rels = (
            _XML + f'<Relationships xmlns="{_NS_PKG_R}">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/'
            '2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/'
            'relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/'
            '2006/relationships/extended-properties" Target="docProps/app.xml"/>'
            "</Relationships>"
        )
        wb_rels = [_XML, f'<Relationships xmlns="{_NS_PKG_R}">']
        for i in range(n):
            wb_rels.append(
                f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/'
                f'officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{i + 1}.xml"/>'
            )
        wb_rels.append(
            f'<Relationship Id="rId{n + 1}" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>'
        )
        wb = [
            _XML,
            f'<workbook xmlns="{_NS}" xmlns:r="{_NS_R}">',
            '<bookViews><workbookView activeTab="0"/></bookViews><sheets>',
        ]
        for i, name in enumerate(self.names):
            wb.append(f'<sheet name="{xml_attr(name)}" sheetId="{i + 1}" r:id="rId{i + 1}"/>')
        wb.append("</sheets>")
        defined = []
        for i, fref in enumerate(self.filters):
            if fref:
                a, b = fref.split(":")
                quoted = self.names[i].replace("'", "''")
                abs_ref = f"$A${a[1:]}:${re.sub(r'\d', '', b)}${re.sub(r'\D', '', b)}"
                defined.append(
                    f'<definedName name="_xlnm._FilterDatabase" localSheetId="{i}" hidden="1">'
                    f"{xml_text(chr(39) + quoted + chr(39))}!{abs_ref}</definedName>"
                )
        if defined:
            wb.append("<definedNames>" + "".join(defined) + "</definedNames>")
        wb.append("</workbook>")
        stamp = _iso_utc(self.created or datetime.now(UTC))
        core = (
            _XML + '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/'
            'metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f"<dc:title>{xml_text(self.title or '')}</dc:title>"
            f"<dc:creator>{xml_text(self.creator or '')}</dc:creator>"
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{stamp}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{stamp}</dcterms:modified>'
            "</cp:coreProperties>"
        )
        app = (
            _XML + '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/'
            'extended-properties"><Application>NetworkMonitor</Application></Properties>'
        )
        z = self._zip
        z.writestr("[Content_Types].xml", "".join(ct))
        z.writestr("_rels/.rels", root_rels)
        z.writestr("docProps/core.xml", core)
        z.writestr("docProps/app.xml", app)
        z.writestr("xl/workbook.xml", "".join(wb))
        z.writestr("xl/_rels/workbook.xml.rels", "".join(wb_rels))
        z.writestr("xl/styles.xml", _STYLES)


def stream_workbook(
    target: Any,
    sheet: str,
    rows_iter: Any,
    *,
    header: Sequence[Any] | None = None,
    chunk: int = 2000,
    **kw: Any,
) -> int:
    """Write `rows_iter` (any iterable of rows) into an .xlsx at `target` (a path or a binary
    file object) in chunks; returns the number of data rows."""
    wb = StreamWorkbook(target, sheet, header=header, **kw)
    batch: list[Sequence[Any]] = []
    for row in rows_iter:
        batch.append(row)
        if len(batch) >= chunk:
            wb.write_rows(batch)
            batch = []
    if batch:
        wb.write_rows(batch)
    return wb.close()
