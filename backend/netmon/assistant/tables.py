"""[1.8.0] Assistant tables as files (Excel .xlsx or CSV).

Two kinds of table can be downloaded from an answer:

- **data tables** (``table/<message_id>/<seq>``): a tool result that holds rows. The agent adds
  ``table_ref`` to such a result (purpose ``ask``); the model writes ``[Download](nm:table/…)``
  under the Markdown table it built from it, or calls ``export_table``. The file is built from
  the *system's data*, never from the model's text: the export endpoint re-runs the same tool
  with the stored arguments, for the current user (same access rules), with the answer's time
  (so time windows match the answer), with the tool's row limit raised to `EXPORT_MAX_ROWS`,
  and passes the result through the assistant's secret redaction.
- **tables as shown** (Markdown tables in the stored answer text with no data behind them): the
  file holds the cells as shown in the chat and says so.

Pure helpers here (rows, columns, header labels, Markdown table parsing, metadata, file bytes);
the endpoints live in ``netmon.api.assistant_export``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from netmon.services import xlsx

# rows per file (data tables re-run their tool with this limit): the code default of the setting
# `assistant_export_direct_max_rows` ([ops]); background files use `exports_assistant_max_rows`
EXPORT_MAX_ROWS = 5000
MAX_COLUMNS = 60
FORMATS = ("xlsx", "csv")
TABLE_REF_RE = re.compile(r"table/(\d{1,19})/(\d{1,10})")
CSV_MEDIA_TYPE = "text/csv; charset=utf-8"


def table_ref(message_id: int, seq: int) -> str:
    return f"table/{int(message_id)}/{int(seq)}"


def parse_table_ref(ref: str) -> tuple[int, int] | None:
    m = TABLE_REF_RE.fullmatch(ref or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


# --------------------------------------------------------------------------- rows in tool data
def find_rows(data: Any) -> list[dict[str, Any]] | None:
    """The table of a tool result: its largest list of objects (searched one level deep, as
    the result cap does), or None."""
    best: list[dict[str, Any]] | None = None

    def consider(v: Any) -> None:
        nonlocal best
        if isinstance(v, list) and v and all(isinstance(x, Mapping) for x in v):
            if best is None or len(v) > len(best):
                best = v

    if isinstance(data, Mapping):
        for v in data.values():
            consider(v)
        if best is None:
            for v in data.values():
                if isinstance(v, Mapping):
                    for w in v.values():
                        consider(w)
    elif isinstance(data, list):
        consider(data)
    return best


def _is_ref_key(key: str) -> bool:
    return key == "ref" or key.endswith("_ref")


def _is_id_key(key: str) -> bool:
    last = key.rsplit(".", 1)[-1]
    return last == "id" or last.endswith("_id")


def flatten(row: Mapping[str, Any], prefix: str = "", depth: int = 0) -> dict[str, Any]:
    """One row → flat ``{column: scalar}``: nested objects as ``a.b`` (two levels), lists of
    scalars joined with ``, ``, other lists as their compact text; refs dropped."""
    out: dict[str, Any] = {}
    for k, v in row.items():
        key = f"{prefix}{k}"
        if _is_ref_key(str(k)):
            continue
        if isinstance(v, Mapping):
            if depth < 1:
                out.update(flatten(v, key + ".", depth + 1))
            else:
                out[key] = ", ".join(f"{a}={b}" for a, b in v.items() if not _is_ref_key(str(a)))
        elif isinstance(v, list | tuple):
            if all(not isinstance(x, Mapping | list | tuple) for x in v):
                out[key] = ", ".join("" if x is None else str(x) for x in v)
            else:
                parts = []
                for x in v:
                    if isinstance(x, Mapping):
                        name = next(
                            (x.get(n) for n in ("name", "title", "device_name") if x.get(n)), None
                        )
                        parts.append(str(name) if name else ", ".join(str(y) for y in x.values()))
                    else:
                        parts.append(str(x))
                out[key] = "; ".join(parts)
        else:
            out[key] = v
    return out


def columns_of(rows: Sequence[Mapping[str, Any]]) -> list[str]:
    """Columns in first-seen order; id columns last; at most `MAX_COLUMNS`."""
    seen: dict[str, None] = {}
    for r in rows:
        for k in r:
            seen.setdefault(k, None)
    keys = list(seen)
    ordered = [k for k in keys if not _is_id_key(k)] + [k for k in keys if _is_id_key(k)]
    return ordered[:MAX_COLUMNS]


# --------------------------------------------------------------------------- header labels
HEADERS: dict[str, tuple[str, str]] = {  # key: (en, he)
    "name": ("Name", "שם"),
    "device_name": ("Device", "התקן"),
    "device": ("Device", "התקן"),
    "sensor_name": ("Sensor", "חיישן"),
    "sensor": ("Sensor", "חיישן"),
    "status": ("Status", "מצב"),
    "message": ("Message", "הודעה"),
    "since": ("Since", "מאז"),
    "acknowledged": ("Acknowledged", "אושר"),
    "ack_comment": ("Acknowledgement note", "הערת אישור"),
    "severity": ("Severity", "חומרה"),
    "host": ("Address", "כתובת"),
    "type": ("Type", "סוג"),
    "kind": ("Kind", "סוג"),
    "group": ("Group", "קבוצה"),
    "group_path": ("Group", "קבוצה"),
    "vendor": ("Vendor", "יצרן"),
    "model": ("Model", "דגם"),
    "if_index": ("ifIndex", "ifIndex"),
    "alias": ("Description", "תיאור"),
    "description": ("Description", "תיאור"),
    "oper": ("Operational status", "מצב תפעולי"),
    "admin": ("Admin status", "מצב ניהולי"),
    "speed_mbps": ("Speed (Mbps)", "מהירות (Mbps)"),
    "vlan_untagged": ("Untagged VLAN", "VLAN לא מתויג"),
    "vlans_tagged": ("Tagged VLANs", "VLANs מתויגים"),
    "lag": ("LAG", "LAG"),
    "neighbor": ("Neighbor", "שכן"),
    "mac_count": ("MAC count", "מספר MAC"),
    "errors_24h": ("Errors (24 h)", "שגיאות (24 ש')"),
    "flap_episodes": ("Flaps", "קפיצות מצב"),
    "last_change": ("Last change", "שינוי אחרון"),
    "time": ("Time", "זמן"),
    "old_status": ("Previous status", "מצב קודם"),
    "new_status": ("New status", "מצב חדש"),
    "mac": ("MAC", "MAC"),
    "ip": ("IP", "IP"),
    "hostname": ("Host name", "שם מארח"),
    "port": ("Port", "פורט"),
    "port_name": ("Port", "פורט"),
    "vlan": ("VLAN", "VLAN"),
    "first_seen": ("First seen", "נראה לראשונה"),
    "last_seen": ("Last seen", "נראה לאחרונה"),
    "uptime_pct": ("Uptime %", "זמינות %"),
    "availability_pct": ("Availability %", "זמינות %"),
    "downtime_s": ("Downtime (s)", "זמן השבתה (שנ')"),
    "count": ("Count", "כמות"),
    "bytes": ("Bytes", "בתים"),
    "packets": ("Packets", "חבילות"),
    "protocol": ("Protocol", "פרוטוקול"),
    "facility": ("Facility", "Facility"),
    "trap_name": ("Trap", "Trap"),
    "source": ("Source", "מקור"),
    "value": ("Value", "ערך"),
    "unit": ("Unit", "יחידה"),
    "starts_at": ("Starts", "התחלה"),
    "ends_at": ("Ends", "סיום"),
    "created_at": ("Created", "נוצר"),
    "updated_at": ("Updated", "עודכן"),
    "title": ("Title", "כותרת"),
    "version": ("Version", "גרסה"),
    "id": ("ID", "מזהה"),
    "device_id": ("Device ID", "מזהה התקן"),
    "sensor_id": ("Sensor ID", "מזהה חיישן"),
    "group_id": ("Group ID", "מזהה קבוצה"),
    # [ש6 flows] requests vs replies (keys only flow_requests_replies uses)
    "received": ("Requests (packets)", "בקשות (מנות)"),
    "replied": ("Replies (packets)", "תשובות (מנות)"),
    "answered": ("Answered (packets)", "נענו (מנות)"),
    "pct": ("Answered %", "נענו %"),
    "text_en": ("Summary (English)", "סיכום (אנגלית)"),
    "text_he": ("Summary (Hebrew)", "סיכום (עברית)"),
    "syn_ack": ("SYN-ACK", "SYN-ACK"),
    "syn_unanswered": ("SYN without SYN-ACK", "SYN ללא SYN-ACK"),
}


def header_label(key: str, lang: str) -> str:
    """Readable column header (Hebrew / English); unknown keys: the key, humanized."""
    known = HEADERS.get(key)
    if known is not None:
        return known[1] if lang == "he" else known[0]
    last = key.rsplit(".", 1)
    base = HEADERS.get(last[-1])
    if base is not None and len(last) == 2:
        return f"{last[0].replace('_', ' ')}: {base[1] if lang == 'he' else base[0]}"
    text = key.replace("_", " ").replace(".", ": ").strip()
    return text[:1].upper() + text[1:] if text else key


TOOL_LABELS: dict[str, tuple[str, str]] = {
    "search_devices": ("Devices", "התקנים"),
    "get_device": ("Device details", "פרטי התקן"),
    "list_problems": ("Current problems", "תקלות נוכחיות"),
    "search_sensors": ("Sensors", "חיישנים"),
    "get_sensor_history": ("Sensor history", "היסטוריית חיישן"),
    "list_events": ("Events", "אירועים"),
    "list_maintenance": ("Maintenance windows", "חלונות תחזוקה"),
    "topology_neighbors": ("Topology neighbors", "שכנים בטופולוגיה"),
    "topology_path": ("Topology path", "מסלול בטופולוגיה"),
    "get_device_ports": ("Ports", "פורטים"),
    "find_mac_or_ip": ("MAC / IP search", "חיפוש MAC / IP"),
    "availability": ("Availability", "זמינות"),
    "list_groups": ("Groups", "קבוצות"),
    "get_timeline": ("Device timeline", "ציר זמן של התקן"),
    "search_syslog": ("Syslog messages", "הודעות Syslog"),
    "syslog_stats": ("Syslog statistics", "סטטיסטיקת Syslog"),
    "search_traps": ("SNMP traps", "SNMP traps"),
    "flow_top": ("Top flows", "תעבורה מובילה"),
    "flow_interface_series": ("Interface traffic", "תעבורת ממשק"),
    "list_new_devices": ("New devices", "התקנים חדשים"),
    "config_versions": ("Configuration versions", "גרסאות תצורה"),
    "config_diff": ("Configuration changes", "שינויי תצורה"),
    "config_search": ("Configuration search", "חיפוש בתצורות"),
    "list_notification_channels": ("Notification channels", "ערוצי התראה"),
    "search_knowledge": ("Knowledge base", "מאגר ידע"),
    # [ש6 flows]
    "flow_search": ("Flow search", "חיפוש תעבורה"),
    "flow_requests_replies": ("Requests vs replies", "בקשות מול תשובות"),
    "flow_filter_check": ("Flow filter check", "בדיקת סינון תעבורה"),
}


def tool_label(tool: str, lang: str) -> str:
    v = TOOL_LABELS.get(tool)
    if v is None:
        return tool
    return v[1] if lang == "he" else v[0]


# --------------------------------------------------------------------------- cell values
_ISO_DT = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:?\d{2})"
)
_PLAIN_NUMBER = re.compile(r"-?(?:0|[1-9]\d{0,14})(?:\.\d{1,10})?")


def zone(tz: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(tz or "UTC")
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def parse_iso(value: str) -> datetime | None:
    if not _ISO_DT.fullmatch(value):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def local_time(dt: datetime, tz: ZoneInfo) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(tz).replace(tzinfo=None)


def typed(value: Any, tz: ZoneInfo) -> Any:
    """A tool value for the XLSX writer: ISO times → local datetimes (real Excel dates),
    numbers and booleans as they are, everything else text."""
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, datetime):
        return local_time(value, tz)
    if isinstance(value, str):
        dt = parse_iso(value)
        if dt is not None:
            return local_time(dt, tz)
        return value
    return str(value)


def shown_typed(value: str) -> Any:
    """A cell of a table as shown: plain numbers become numbers (no leading zeros)."""
    v = value.strip()
    if _PLAIN_NUMBER.fullmatch(v):
        return float(v) if "." in v else int(v)
    return value


def csv_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


# --------------------------------------------------------------------------- Markdown tables
_FENCE_OPEN = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_DELIM_CELL = re.compile(r"^\s*:?-+:?\s*$")
_MD_LINK = re.compile(r"\[([^\]\n]*)\]\([^)\n]*\)")
_BOLD = re.compile(r"(\*\*|__)(.+?)\1")
_CODE = re.compile(r"`([^`]*)`")
_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>~])")


def split_row(line: str) -> list[str]:
    """Cells of a GFM table row (unescaped ``|`` separates; leading / trailing pipe optional)."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells: list[str] = []
    cur = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur.append("\\|")
            i += 2
            continue
        if ch == "|":
            cells.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    cells.append("".join(cur))
    return [c.strip() for c in cells]


def _is_delim(line: str, ncols: int) -> bool:
    if "-" not in line:
        return False
    cells = split_row(line)
    return len(cells) == ncols and all(_DELIM_CELL.match(c) for c in cells)


def inline_text(cell: str) -> str:
    """Markdown cell → plain text: links to their label, bold / code markers and escapes off."""
    t = _MD_LINK.sub(lambda m: m.group(1), cell)
    t = _CODE.sub(lambda m: m.group(1), t)
    t = _BOLD.sub(lambda m: m.group(2), t)
    t = _ESCAPE.sub(lambda m: m.group(1), t)
    return t.replace("<br>", "\n").strip()


@dataclass
class MdTable:
    header: list[str]
    rows: list[list[str]] = field(default_factory=list)


def markdown_tables(text: str) -> list[MdTable]:
    """GFM tables of an answer, in document order (fenced code is skipped) — the same tables,
    and the same order, as the chat's markdown-it renderer shows."""
    lines = (text or "").split("\n")
    out: list[MdTable] = []
    fence: str | None = None
    i = 0
    while i < len(lines):
        line = lines[i]
        m = _FENCE_OPEN.match(line)
        if fence is not None:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = None
            i += 1
            continue
        if m:
            fence = m.group(1)
            i += 1
            continue
        if "|" in line and i + 1 < len(lines):
            header = split_row(line)
            if _is_delim(lines[i + 1], len(header)):
                tbl = MdTable([inline_text(c) for c in header])
                j = i + 2
                while j < len(lines) and lines[j].strip() and "|" in lines[j]:
                    if _FENCE_OPEN.match(lines[j]):
                        break
                    cells = [inline_text(c) for c in split_row(lines[j])]
                    cells = (cells + [""] * len(header))[: len(header)]
                    tbl.rows.append(cells)
                    j += 1
                out.append(tbl)
                i = j
                continue
        i += 1
    return out


# --------------------------------------------------------------------------- metadata
META_LABELS: dict[str, tuple[str, str]] = {
    "sheet_data": ("Data", "נתונים"),
    "sheet_about": ("About", "פרטים"),
    "title": ("Report", "דוח"),
    "title_value": ("NetworkMonitor assistant: table export", "NetworkMonitor עוזר: ייצוא טבלה"),
    "question": ("Question", "השאלה"),
    "source": ("Source", "מקור"),
    "source_data": ("System data: {tool}", "נתוני המערכת: {tool}"),
    "source_shown": (
        "As shown in the chat (the table the assistant wrote; not checked against system data)",
        "כפי שמוצג בצ'אט (הטבלה שהעוזר כתב; לא נבדקה מול נתוני המערכת)",
    ),
    "answered_at": ("Answer time", "זמן התשובה"),
    "generated_at": ("Generated at", "נוצר ב"),
    "generated_by": ("Generated by", "נוצר על ידי"),
    "rows": ("Rows", "שורות"),
    "cap": ("Row limit", "הגבלת שורות"),
    "cap_no": ("All rows are included.", "כל השורות כלולות."),
    "cap_yes": (
        "Capped at {n} rows: the full result has more rows. Narrow the question to get the rest.",
        "הוגבל ל-{n} שורות: בתוצאה המלאה יש שורות נוספות. צמצמו את השאלה כדי לקבל את השאר.",
    ),
    "time_zone": ("Time zone", "אזור זמן"),
    "time_zone_value": ("Times are shown in {tz}.", "הזמנים מוצגים לפי {tz}."),
    "data_note": ("Note", "הערה"),
    "data_note_value": (
        "Built from the system's data, not from the assistant's text. Time ranges are those of "
        "the answer; current states (for example statuses) are read when the file is generated.",
        "נבנה מנתוני המערכת ולא מהטקסט של העוזר. טווחי הזמן הם של התשובה; מצבים נוכחיים "
        "(למשל סטטוסים) נקראים בזמן יצירת הקובץ.",
    ),
    "shown_note_value": (
        "Built from the table as shown in the chat. It may be shortened; numbers are as written.",
        "נבנה מהטבלה כפי שהיא מוצגת בצ'אט. ייתכן שהיא מקוצרת; המספרים כפי שנכתבו.",
    ),
}


def ml(key: str, lang: str, **kw: Any) -> str:
    en, he = META_LABELS[key]
    return (he if lang == "he" else en).format(**kw)


def stamp(dt: datetime, tz: ZoneInfo) -> str:
    """``2026-11-30 14:05:06 (Asia/Jerusalem, UTC+02:00)``"""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    loc = dt.astimezone(tz)
    off = loc.strftime("%z")
    off = f"{off[:3]}:{off[3:]}" if off else "+00:00"
    return f"{loc.strftime('%Y-%m-%d %H:%M:%S')} ({tz.key}, UTC{off})"


@dataclass
class Export:
    """What goes into one file."""

    columns: list[str]  # header labels
    rows: list[list[Any]]  # typed values
    lang: str
    tz: ZoneInfo
    kind: str  # "data" | "shown"
    question: str
    username: str
    generated_at: datetime
    answered_at: datetime | None
    capped: bool
    tool: str | None = None
    widths: list[float] | None = None

    @property
    def rtl(self) -> bool:
        return self.lang == "he"

    def meta_rows(self) -> list[list[Any]]:
        lang = self.lang
        src = (
            ml("source_data", lang, tool=tool_label(self.tool or "", lang))
            if self.kind == "data"
            else ml("source_shown", lang)
        )
        rows: list[list[Any]] = [
            [ml("title", lang), ml("title_value", lang)],
            [ml("question", lang), self.question],
            [ml("source", lang), src],
        ]
        if self.answered_at is not None:
            rows.append([ml("answered_at", lang), stamp(self.answered_at, self.tz)])
        rows += [
            [ml("generated_at", lang), stamp(self.generated_at, self.tz)],
            [ml("generated_by", lang), self.username],
            [ml("rows", lang), len(self.rows)],
            [
                ml("cap", lang),
                ml("cap_yes", lang, n=f"{len(self.rows):,}") if self.capped else ml("cap_no", lang),
            ],
            [ml("time_zone", lang), ml("time_zone_value", lang, tz=self.tz.key)],
            [
                ml("data_note", lang),
                ml("data_note_value" if self.kind == "data" else "shown_note_value", lang),
            ],
        ]
        return rows

    def xlsx(self) -> bytes:
        data = xlsx.Sheet(ml("sheet_data", self.lang), [self.columns, *self.rows], rtl=self.rtl)
        about = xlsx.Sheet(
            ml("sheet_about", self.lang),
            self.meta_rows(),
            header=False,
            widths=[22, 90],
            rtl=self.rtl,
            wrap_columns=[1],
            bold_columns=[0],
        )
        return xlsx.workbook(
            [data, about],
            title=ml("title_value", self.lang),
            creator=self.username,
            created=self.generated_at,
        )

    def csv(self) -> bytes:
        """UTF-8 with BOM (Excel, Hebrew), the export's formula guard (`audit.csv_line`). The
        metadata follows the table after an empty line, as ``# key, value`` lines."""
        from netmon.services.audit import BOM, csv_line

        lines = [BOM + csv_line(list(self.columns))]
        lines += [csv_line([csv_value(v) for v in r]) for r in self.rows]
        lines.append("\r\n")
        lines += [csv_line([f"# {k}", v]) for k, v in self.meta_rows()]
        return "".join(lines).encode("utf-8")

    def build(self, fmt: str) -> tuple[bytes, str]:
        if fmt == "csv":
            return self.csv(), CSV_MEDIA_TYPE
        return self.xlsx(), xlsx.MEDIA_TYPE

    def write(self, f: Any, fmt: str, chunk: int = 2000, tick: Any = None) -> None:
        """[ops] The same file as `build`, written to the open binary file `f` in chunks
        (background exports: bounded extra memory; the XLSX data sheet continues on "Data 2",
        … past Excel's row limit). `tick()` is called after every chunk (disk checks).
        Blocking: run it in a thread."""
        if fmt == "csv":
            from netmon.services.audit import BOM, csv_line

            f.write((BOM + csv_line(list(self.columns))).encode("utf-8"))
            for i in range(0, len(self.rows), chunk):
                part = self.rows[i : i + chunk]
                f.write("".join(csv_line([csv_value(v) for v in r]) for r in part).encode("utf-8"))
                if tick is not None:
                    tick()
            tail = ["\r\n"] + [csv_line([f"# {k}", v]) for k, v in self.meta_rows()]
            f.write("".join(tail).encode("utf-8"))
            return
        wb = xlsx.StreamWorkbook(
            f,
            ml("sheet_data", self.lang),
            header=self.columns,
            rtl=self.rtl,
            title=ml("title_value", self.lang),
            creator=self.username,
            created=self.generated_at,
        )
        for i in range(0, len(self.rows), chunk):
            wb.write_rows(self.rows[i : i + chunk])
            if tick is not None:
                tick()
        wb.add_sheet(
            xlsx.Sheet(
                ml("sheet_about", self.lang),
                self.meta_rows(),
                header=False,
                widths=[22, 90],
                rtl=self.rtl,
                wrap_columns=[1],
                bold_columns=[0],
            )
        )
        wb.close()

    def media_type(self, fmt: str) -> str:
        return CSV_MEDIA_TYPE if fmt == "csv" else xlsx.MEDIA_TYPE


def data_export(
    rows_raw: Sequence[Mapping[str, Any]],
    *,
    tool: str,
    capped: bool,
    max_rows: int = EXPORT_MAX_ROWS,
    **kw: Any,
) -> Export:
    """`max_rows`: [ops] the direct file's `assistant_export_direct_max_rows` or the background
    file's `exports_assistant_max_rows` (settings)."""
    flat = [flatten(r) for r in rows_raw[:max_rows]]
    keys = columns_of(flat)
    tz: ZoneInfo = kw["tz"]
    lang: str = kw["lang"]
    rows = [[typed(r.get(k), tz) for k in keys] for r in flat]
    return Export(
        columns=[header_label(k, lang) for k in keys],
        rows=rows,
        kind="data",
        tool=tool,
        capped=capped or len(rows_raw) > max_rows,
        **kw,
    )


def shown_export(tbl: MdTable, max_rows: int = EXPORT_MAX_ROWS, **kw: Any) -> Export:
    rows = [[shown_typed(c) for c in r] for r in tbl.rows[:max_rows]]
    return Export(
        columns=list(tbl.header),
        rows=rows,
        kind="shown",
        capped=len(tbl.rows) > max_rows,
        **kw,
    )


def filename(kind: str, tool: str | None, when: datetime, tz: ZoneInfo, fmt: str) -> str:
    base = (tool or "table") if kind == "data" else "chat-table"
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", base)[:40]
    return f"netmon-{safe}-{local_time(when, tz).strftime('%Y%m%d-%H%M')}.{fmt}"
