"""[infra-S8] S8-01: the result contract of a custom script sensor (infra-monitoring.md § 4.11 (3),
architecture § IT.13.7, docs/dev/infra-s8-plan.md "Results"). Pure: no database, no I/O,
standard library only.

`parse_output()` turns one run's stdout, exit code and signal into a `ContractResult`:

- **Nagios plugin** (https://nagios-plugins.org/doc/guidelines.html): exit 0 = up, 1 = warning,
  2 = down, 3 = unknown; the first line up to `|` is the message; performance data after `|` on
  the first line and, after the long text, on the line holding the next `|` and every line after
  it (`'label'=value[UOM];[warn];[crit];[min];[max]`, `''` = a quote inside a quoted label,
  `U` = no value). An item that does not parse is skipped and counted.
- **JSON**: `{"status": "up|warning|down|unknown", "message": "…", "channels": [{"key": "…",
  "value": 1.5, "unit": "ms", "warn": …, "crit": …}]}`; `warn` / `crit` are a Nagios range
  string or a number (read as the range `N`); other members are ignored; a member of the wrong
  type makes the whole output unparseable.
- **auto**: JSON when the trimmed output starts with `{` and parses as an object with a
  `status` member, else Nagios.
- **Default thresholds** come only from the simple ranges `N` / `0:N` / `~:N` (above N) and
  `N:` (below N); any other range is kept as text (`Range.raw`) and not applied.

A run that cannot be read is a *failure* (IT.13.7, owner item 48): a signal, an exit code
outside 0–3 (in every format), binary or empty output, an invalid JSON contract. It gets the
caller's `on_failure` status and a message naming the cause, followed by the first 200
characters of the (masked) output. Timeouts and resource limits are the runtime's (S8-08).

NL-3: the caller's `mask` runs over the whole decoded output **before** anything is parsed, so
the message, the long text, the labels and the excerpt are all masked. Nothing is dropped
silently: every value that is not stored is counted in a `Note` (en + he text) on the result.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any, Literal

L10n = dict[str, str]
Status = Literal["up", "warning", "down", "unknown"]
Format = Literal["auto", "nagios", "json"]
FailureCode = Literal["exit_code", "signal", "unparseable", "no_output"]

STATUSES: tuple[Status, ...] = ("up", "warning", "down", "unknown")
NAGIOS_STATUS: dict[int, Status] = {0: "up", 1: "warning", 2: "down", 3: "unknown"}

# The setting that caps the channels of a sensor (named in the overflow note)
MAX_CHANNELS_SETTING = "custom_scripts_max_channels"
EXCERPT_CHARS = 200  # § 4.11 (3): "first 200 characters shown"
MESSAGE_MAX_CHARS = 500  # IT.13.7
KEY_MAX = 64  # sensor_channels.key varchar(64)
UNIT_MAX = 16  # sensor_channels.unit varchar(16)
KEY_RE = re.compile(r"^[a-z0-9_]{1,64}$")

# Units of the Nagios plugin guidelines, keyed by their lower-case spelling; a counter (`c`)
# is stored as is with the unit `#` (IT.13.7)
KNOWN_UNITS: dict[str, str] = {
    "": "",
    "s": "s",
    "ms": "ms",
    "us": "us",
    "µs": "us",
    "%": "%",
    "b": "B",
    "kb": "KB",
    "mb": "MB",
    "gb": "GB",
    "tb": "TB",
    "c": "#",
}

_NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_NUM_RE = re.compile(_NUM)
_VALUE_RE = re.compile(rf"({_NUM})(.*)", re.S)
_NONFINITE_RE = re.compile(r"([-+]?(?:nan|inf(?:inity)?))(.*)", re.I | re.S)
_UNDEF_RE = re.compile(r"U(.*)", re.S)
_UNIT_RE = re.compile(r"[A-Za-z%°µ/#]{0,16}")
_RANGE_RE = re.compile(rf"(@)?(?:(~|{_NUM})?(:))?({_NUM})?")


# --- localised texts ---------------------------------------------------------------------------


def _plural(n: int, one: L10n, many: L10n) -> L10n:
    src = one if n == 1 else many
    return {lang: text.format(n=n) for lang, text in src.items()}


_NOTE_TEXTS: dict[str, tuple[L10n, L10n]] = {
    "channel_limit": (
        {
            "en": "1 value not stored: channel limit (" + MAX_CHANNELS_SETTING + ")",
            "he": "ערך אחד לא נשמר: מגבלת הערוצים (" + MAX_CHANNELS_SETTING + ")",
        },
        {
            "en": "{n} values not stored: channel limit (" + MAX_CHANNELS_SETTING + ")",
            "he": "{n} ערכים לא נשמרו: מגבלת הערוצים (" + MAX_CHANNELS_SETTING + ")",
        },
    ),
    "invalid_value": (
        {"en": "1 performance value not understood", "he": "ערך ביצועים אחד לא הובן"},
        {"en": "{n} performance values not understood", "he": "{n} ערכי ביצועים לא הובנו"},
    ),
    "duplicate_label": (
        {
            "en": "1 repeated label not stored (the first value of a label is kept)",
            "he": "תווית חוזרת אחת לא נשמרה (נשמר הערך הראשון של כל תווית)",
        },
        {
            "en": "{n} repeated labels not stored (the first value of a label is kept)",
            "he": "{n} תוויות חוזרות לא נשמרו (נשמר הערך הראשון של כל תווית)",
        },
    ),
    "non_finite": (
        {
            "en": "1 value was not a finite number (NaN or infinity) and is stored as no value",
            "he": "ערך אחד לא היה מספר סופי (NaN או אינסוף) ונשמר ללא ערך",
        },
        {
            "en": "{n} values were not finite numbers (NaN or infinity) and are stored as no value",
            "he": "{n} ערכים לא היו מספרים סופיים (NaN או אינסוף) ונשמרו ללא ערך",
        },
    ),
    "invalid_limit": (
        {
            "en": "1 warning / critical / min / max field not understood and ignored",
            "he": "שדה אחד של סף אזהרה / סף קריטי / מינימום / מקסימום לא הובן, והמערכת התעלמה ממנו",
        },
        {
            "en": "{n} warning / critical / min / max fields not understood and ignored",
            "he": "{n} שדות של סף אזהרה / סף קריטי / מינימום / מקסימום לא הובנו, והמערכת "
            "התעלמה מהם",
        },
    ),
    "not_utf8": (
        {
            "en": "The output is not valid UTF-8: 1 invalid byte was replaced",
            "he": "הפלט אינו UTF-8 תקין: בית לא תקין אחד הוחלף",
        },
        {
            "en": "The output is not valid UTF-8: {n} invalid bytes were replaced",
            "he": "הפלט אינו UTF-8 תקין: {n} בתים לא תקינים הוחלפו",
        },
    ),
    "message_truncated": (
        {"en": "The message was shortened to 1 character", "he": "ההודעה קוצרה לתו אחד"},
        {
            "en": "The message was shortened to {n} characters",
            "he": "ההודעה קוצרה ל-{n} תווים",
        },
    ),
}

NO_OUTPUT: L10n = {"en": "The script printed no output", "he": "הסקריפט לא הדפיס פלט"}
NO_EXIT_CODE: L10n = {
    "en": "The script ended without an exit code",
    "he": "הסקריפט הסתיים בלי קוד יציאה",
}

_DETAIL_TEXTS: dict[str, L10n] = {
    "binary": {"en": "binary output", "he": "פלט בינארי"},
    "not_json": {"en": "not a JSON document", "he": "אינו מסמך JSON"},
    "not_object": {"en": "the JSON document is not an object", "he": "מסמך ה-JSON אינו אובייקט"},
    "status_missing": {
        "en": 'the JSON object has no "status"',
        "he": 'לאובייקט ה-JSON אין "status"',
    },
    "status_invalid": {
        "en": '"status" must be one of up, warning, down, unknown',
        "he": 'הערך של "status" חייב להיות אחד מ-up, warning, down, unknown',
    },
    "message_invalid": {
        "en": '"message" must be a string',
        "he": 'הערך של "message" חייב להיות מחרוזת',
    },
    "channels_invalid": {
        "en": '"channels" must be a list',
        "he": 'הערך של "channels" חייב להיות רשימה',
    },
    "channel_not_object": {
        "en": "each channel must be an object",
        "he": "כל ערוץ חייב להיות אובייקט",
    },
    "channel_key_invalid": {
        "en": 'a channel\'s "key" must be a non-empty string',
        "he": 'הערך של "key" בערוץ חייב להיות מחרוזת לא ריקה',
    },
    "channel_value_invalid": {
        "en": 'a channel\'s "value" must be a number or null',
        "he": 'הערך של "value" בערוץ חייב להיות מספר או null',
    },
    "channel_unit_invalid": {
        "en": 'a channel\'s "unit" must be a string',
        "he": 'הערך של "unit" בערוץ חייב להיות מחרוזת',
    },
    "channel_limit_invalid": {
        "en": 'a channel\'s "warn" / "crit" must be a range string or a number',
        "he": 'הערכים של "warn" / "crit" בערוץ חייבים להיות טווח במחרוזת או מספר',
    },
}


def note_text(code: str, n: int) -> L10n:
    one, many = _NOTE_TEXTS[code]
    return _plural(n, one, many)


def _exit_code_text(code: int) -> str:
    """Large or negative codes also in hex (Windows NTSTATUS, e.g. 0xC0000005)."""
    if code > 255 or code < 0:
        return f"{code} (0x{code & 0xFFFFFFFF:08X})"
    return str(code)


def failure_text(
    code: str, *, exit_code: int | None, signal: int | None, detail: str | None, excerpt: str
) -> L10n:
    """The message of a failure: the cause, then the output's first characters (masked)."""
    if code == "signal":
        en = f"The script was ended by signal {signal}"
        he = f"הסקריפט הופסק על ידי האות {signal}"
    elif code == "exit_code" and exit_code is None:
        en, he = NO_EXIT_CODE["en"], NO_EXIT_CODE["he"]
    elif code == "exit_code":
        shown = _exit_code_text(exit_code or 0)
        en = f"Exit code {shown}: the script contract allows 0–3"
        he = f"קוד יציאה {shown}: חוזה הסקריפט מתיר 0–3"
    elif code == "no_output":
        en, he = NO_OUTPUT["en"], NO_OUTPUT["he"]
    else:  # unparseable
        d = _DETAIL_TEXTS.get(detail or "")
        en = "Unparseable output" + (f" ({d['en']})" if d else "")
        he = "פלט שלא ניתן לפענח" + (f" ({d['he']})" if d else "")
    if excerpt:
        en += f": {excerpt}"
        he += f": {excerpt}"
    return {"en": en, "he": he}


# --- result types ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Range:
    """A Nagios threshold range `[@]start:end` (alert outside start..end, or inside with `@`).
    `simple`: one of `N`, `0:N`, `~:N` (`high` = N: above N) or `N:` (`low` = N: below N); these
    become default thresholds. Any other range is shown as text (`raw`) and not applied."""

    raw: str
    start: float  # -inf for "~"
    end: float  # +inf when empty
    inside: bool
    simple: bool
    low: float | None = None
    high: float | None = None


@dataclass(frozen=True, slots=True)
class Thresholds:
    """Default thresholds for a channel, in the shape of `sensor_channels` (data-model)."""

    warning_min: float | None = None
    warning_max: float | None = None
    down_min: float | None = None
    down_max: float | None = None


@dataclass(frozen=True, slots=True)
class Channel:
    key: str  # ^[a-z0-9_]{1,64}$
    label: str  # as the script wrote it (masked, control characters removed)
    value: float | None  # None: `U`, NaN / infinity, or JSON null
    unit: str  # canonical for the guideline units (`c` → `#`), else as written (≤ 16)
    unit_known: bool
    warn: Range | None = None
    crit: Range | None = None
    min: float | None = None
    max: float | None = None
    defaults: Thresholds | None = None  # None: no simple warn / crit range


@dataclass(frozen=True, slots=True)
class Note:
    """A visible status note: `count` values were cut, replaced or ignored."""

    code: str
    count: int
    message_l10n: L10n


@dataclass(frozen=True, slots=True)
class Failure:
    code: FailureCode
    detail: str | None = None  # unparseable: binary, not_json, not_object, status_missing, ...


@dataclass(frozen=True, slots=True)
class ContractResult:
    status: Status  # the script's status, or `on_failure`; before NetworkMonitor's thresholds
    script_status: Status | None  # what the script reported; None on a failure
    format: Literal["nagios", "json"] | None  # the format used; None on a failure
    message: str  # the script's own text (masked), or the English failure text
    message_l10n: L10n
    long_text: str = ""  # Nagios lines 2..n / JSON message lines 2..n (admins only, item 49)
    exit_code: int | None = None
    signal: int | None = None
    failure: Failure | None = None
    excerpt: str | None = None  # failures: the first 200 characters of the masked output
    channels: tuple[Channel, ...] = ()
    channels_dropped: int = 0  # over the channel cap (also a `channel_limit` note)
    notes: tuple[Note, ...] = field(default=())

    @property
    def ok(self) -> bool:
        return self.failure is None

    @property
    def perf_skipped(self) -> int:
        """Values not understood (api `ScriptLastRun.perf_skipped`)."""
        return sum(n.count for n in self.notes if n.code == "invalid_value")


# --- helpers -----------------------------------------------------------------------------------


def decode_output(raw: bytes | str) -> tuple[str, int]:
    """Bytes → text: UTF-8 (a BOM dropped), or UTF-16 with a BOM; invalid bytes replaced.
    Returns the text and the number of replacement characters produced."""
    if isinstance(raw, str):
        return raw, 0
    if raw.startswith(codecs.BOM_UTF8):
        raw = raw[len(codecs.BOM_UTF8) :]
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = raw.decode("utf-16", errors="replace")
        return text, text.count("�")
    try:
        return raw.decode("utf-8"), 0
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
        return text, text.count("�")


def _is_binary(text: str, replaced: int) -> bool:
    return "\x00" in text or (replaced > 0 and replaced * 4 > len(text))


def _clean(text: str) -> str:
    """One line for display: tabs / line breaks → space, other control characters removed."""
    out = []
    for ch in text:
        if ch in "\t\n\r\v\f":
            out.append(" ")
        elif unicodedata.category(ch) != "Cc":
            out.append(ch)
    return "".join(out)


def _clean_block(text: str) -> str:
    """Multi-line text: keeps the line breaks, drops other control characters."""
    return "\n".join(_clean(line).rstrip() for line in text.split("\n")).strip("\n")


def excerpt_of(text: str) -> str:
    """The first 200 characters (of already masked text), on one line."""
    return _clean(text.lstrip()[:EXCERPT_CHARS]).strip()


def channel_key(label: str) -> str:
    """The channel key of a perf label / JSON key: ASCII-folded, lower case, every run of other
    characters → `_`, trimmed, at most 64 characters. A label with no ASCII letter or digit
    (e.g. Hebrew) becomes `c_<first 8 hex of its SHA-256>`, stable across runs. Collisions within
    one run are resolved by the caller (`_2`, `_3`, …)."""
    folded = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode("ascii")
    key = re.sub(r"[^a-z0-9]+", "_", folded.lower()).strip("_")[:KEY_MAX].rstrip("_")
    if not key:
        digest = hashlib.sha256(label.encode("utf-8", errors="surrogatepass")).hexdigest()
        return "c_" + digest[:8]
    return key


def _suffixed(key: str, n: int) -> str:
    suffix = f"_{n}"
    return key[: KEY_MAX - len(suffix)].rstrip("_") + suffix


def parse_range(text: str) -> Range | None:
    """A Nagios range; None when absent (empty). Raises ValueError when it cannot be read."""
    raw = text.strip()
    if not raw:
        return None
    m = _RANGE_RE.fullmatch(raw)
    if not m:
        raise ValueError(f"invalid range {raw!r}")
    at, start_s, colon, end_s = m.groups()
    if not colon and end_s is None:  # "" or "@"
        raise ValueError(f"invalid range {raw!r}")
    if start_s == "~":
        start = -math.inf
    elif start_s:
        start = float(start_s)
    else:
        start = 0.0
    end = float(end_s) if end_s is not None else math.inf
    if (start_s not in (None, "~") and math.isinf(start)) or (
        end_s is not None and math.isinf(end)
    ):
        raise ValueError(f"invalid range {raw!r}")
    if start > end:
        raise ValueError(f"invalid range {raw!r}")
    inside = bool(at)
    low = high = None
    if not inside:
        if end_s is not None and (start_s == "~" or start == 0.0):  # N, 0:N, :N, ~:N: above N
            high = end
        elif colon and start_s not in (None, "~") and end_s is None:  # N:: below N
            low = start
    simple = low is not None or high is not None
    return Range(raw=raw, start=start, end=end, inside=inside, simple=simple, low=low, high=high)


def _defaults(warn: Range | None, crit: Range | None) -> Thresholds | None:
    w = warn if warn and warn.simple else None
    c = crit if crit and crit.simple else None
    if not w and not c:
        return None
    return Thresholds(
        warning_min=w.low if w else None,
        warning_max=w.high if w else None,
        down_min=c.low if c else None,
        down_max=c.high if c else None,
    )


def _unit(raw: str) -> tuple[str, bool]:
    canon = KNOWN_UNITS.get(raw.lower())
    if canon is not None:
        return canon, True
    return _clean(raw).strip()[:UNIT_MAX], False


@dataclass(slots=True)
class _Counts:
    invalid_value: int = 0
    duplicate_label: int = 0
    non_finite: int = 0
    invalid_limit: int = 0


@dataclass(slots=True)
class _Item:
    label: str
    value: float | None
    unit: str
    unit_known: bool
    warn: Range | None
    crit: Range | None
    min: float | None = None
    max: float | None = None


def _limit_range(text: str, counts: _Counts) -> Range | None:
    try:
        return parse_range(text)
    except ValueError:
        counts.invalid_limit += 1
        return None


def _limit_number(text: str, counts: _Counts) -> float | None:
    t = text.strip()
    if not t:
        return None
    if _NUM_RE.fullmatch(t):
        v = float(t)
        if math.isfinite(v):
            return v
    counts.invalid_limit += 1
    return None


def _perf_item(label: str, data: str, counts: _Counts) -> _Item | None:
    fields = data.split(";")
    head = fields[0]
    value: float | None
    if m := _VALUE_RE.fullmatch(head):
        value, rest = float(m.group(1)), m.group(2)
        if not math.isfinite(value):
            counts.non_finite += 1
            value = None
    elif m := _NONFINITE_RE.fullmatch(head):
        counts.non_finite += 1
        value, rest = None, m.group(2)
    elif m := _UNDEF_RE.fullmatch(head):
        value, rest = None, m.group(1)
    else:
        counts.invalid_value += 1
        return None
    if not _UNIT_RE.fullmatch(rest):
        counts.invalid_value += 1
        return None
    unit, known = _unit(rest)
    fields += [""] * (5 - len(fields))
    return _Item(
        label=label,
        value=value,
        unit=unit,
        unit_known=known,
        warn=_limit_range(fields[1], counts),
        crit=_limit_range(fields[2], counts),
        min=_limit_number(fields[3], counts),
        max=_limit_number(fields[4], counts),
    )


def _perf_tokens(s: str) -> list[tuple[str, str] | None]:
    """`label=data` pairs of a perf string; None for a token that cannot be read."""
    out: list[tuple[str, str] | None] = []
    i, n = 0, len(s)
    while i < n:
        if s[i].isspace():
            i += 1
            continue
        if s[i] == "'":
            j, buf = i + 1, []
            while j < n:
                if s[j] == "'":
                    if j + 1 < n and s[j + 1] == "'":
                        buf.append("'")
                        j += 2
                        continue
                    break
                buf.append(s[j])
                j += 1
            if j >= n:  # unterminated quote: the rest is one bad token
                out.append(None)
                return out
            label = "".join(buf)
            j += 1
            k = j
            while k < n and not s[k].isspace():
                k += 1
            out.append((label, s[j + 1 : k]) if j < n and s[j] == "=" else None)
            i = k
            continue
        k = i
        while k < n and not s[k].isspace():
            k += 1
        label, eq, data = s[i:k].partition("=")
        out.append((label, data) if eq else None)
        i = k
    return out


def parse_perfdata(text: str) -> tuple[list[_Item], _Counts]:
    """The items of a perf-data string, and the counts of what was skipped."""
    counts = _Counts()
    items: list[_Item] = []
    for tok in _perf_tokens(text):
        if tok is None:
            counts.invalid_value += 1
            continue
        label = _clean(tok[0]).strip()
        if not label:
            counts.invalid_value += 1
            continue
        item = _perf_item(label, tok[1], counts)
        if item is not None:
            items.append(item)
    return items, counts


def _channels(
    items: list[_Item], counts: _Counts, max_channels: int, existing_keys: Collection[str]
) -> tuple[list[Channel], int]:
    existing = set(existing_keys)
    room = max(0, max_channels - len(existing))
    seen_labels: set[str] = set()
    used: set[str] = set()
    kept: list[Channel] = []
    created = dropped = 0
    for it in items:
        if it.label in seen_labels:
            counts.duplicate_label += 1
            continue
        seen_labels.add(it.label)
        base = key = channel_key(it.label)
        n = 1
        while key in used:
            n += 1
            key = _suffixed(base, n)
        used.add(key)
        if key not in existing:
            if created >= room:
                dropped += 1
                continue
            created += 1
        kept.append(
            Channel(
                key=key,
                label=it.label,
                value=it.value,
                unit=it.unit,
                unit_known=it.unit_known,
                warn=it.warn,
                crit=it.crit,
                min=it.min,
                max=it.max,
                defaults=_defaults(it.warn, it.crit),
            )
        )
    return kept, dropped


def _notes(counts: _Counts, dropped: int, replaced: int, truncated: bool) -> tuple[Note, ...]:
    out: list[Note] = []
    for code, n in (
        ("channel_limit", dropped),
        ("invalid_value", counts.invalid_value),
        ("duplicate_label", counts.duplicate_label),
        ("non_finite", counts.non_finite),
        ("invalid_limit", counts.invalid_limit),
        ("not_utf8", replaced),
    ):
        if n:
            out.append(Note(code, n, note_text(code, n)))
    if truncated:
        out.append(Note("message_truncated", 1, note_text("message_truncated", MESSAGE_MAX_CHARS)))
    return tuple(out)


def _message(first: str) -> tuple[str, bool]:
    msg = _clean(first).strip()
    if len(msg) > MESSAGE_MAX_CHARS:
        return msg[:MESSAGE_MAX_CHARS].rstrip() + "…", True
    return msg, False


# --- the two formats ---------------------------------------------------------------------------


def _load_json(text: str) -> tuple[Any, bool]:
    """(document, parsed). NaN / Infinity literals are read as NaN (then counted non-finite)."""
    try:
        return json.loads(text, parse_constant=lambda _c: math.nan), True
    except (ValueError, RecursionError):
        return None, False


def _json_number(v: Any) -> float | None:
    """A JSON number → float (NaN for one too large); the caller checked the type."""
    try:
        return float(v)
    except OverflowError:
        return math.nan


def _is_number(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _json_items(raw_channels: list[Any], counts: _Counts) -> list[_Item] | str:
    items: list[_Item] = []
    for ch in raw_channels:
        if not isinstance(ch, dict):
            return "channel_not_object"
        key = ch.get("key")
        label = _clean(key).strip() if isinstance(key, str) else ""
        if not label:
            return "channel_key_invalid"
        if "value" not in ch or not (ch["value"] is None or _is_number(ch["value"])):
            return "channel_value_invalid"
        value = None if ch["value"] is None else _json_number(ch["value"])
        if value is not None and not math.isfinite(value):
            counts.non_finite += 1
            value = None
        unit_raw = ch.get("unit")
        if unit_raw is not None and not isinstance(unit_raw, str):
            return "channel_unit_invalid"
        unit, known = _unit(unit_raw or "")
        limits: list[Range | None] = []
        for name in ("warn", "crit"):
            v = ch.get(name)
            if v is None:
                limits.append(None)
            elif isinstance(v, str):
                limits.append(_limit_range(v, counts))
            elif _is_number(v):
                num = _json_number(v)
                if math.isfinite(num):
                    limits.append(_limit_range(repr(num), counts))
                else:
                    counts.invalid_limit += 1
                    limits.append(None)
            else:
                return "channel_limit_invalid"
        items.append(_Item(label, value, unit, known, limits[0], limits[1]))
    return items


def _from_json(
    doc: Any, *, max_channels: int, existing_keys: Collection[str], replaced: int, **base: Any
) -> ContractResult | str:
    """A result, or the detail code of why the document is not the JSON contract."""
    if not isinstance(doc, dict):
        return "not_object"
    if "status" not in doc:
        return "status_missing"
    status = doc["status"]
    if not isinstance(status, str) or status not in STATUSES:
        return "status_invalid"
    raw_msg = doc.get("message")
    if raw_msg is not None and not isinstance(raw_msg, str):
        return "message_invalid"
    raw_channels = doc.get("channels")
    if raw_channels is not None and not isinstance(raw_channels, list):
        return "channels_invalid"
    counts = _Counts()
    items = _json_items(raw_channels or [], counts)
    if isinstance(items, str):
        return items
    channels, dropped = _channels(items, counts, max_channels, existing_keys)
    text = (raw_msg or "").replace("\r\n", "\n").replace("\r", "\n")
    first, _, rest = text.partition("\n")
    message, truncated = _message(first)
    return ContractResult(
        status=status,
        script_status=status,
        format="json",
        message=message,
        message_l10n={"en": message, "he": message},
        long_text=_clean_block(rest),
        channels=tuple(channels),
        channels_dropped=dropped,
        notes=_notes(counts, dropped, replaced, truncated),
        **base,
    )


def _from_nagios(
    text: str,
    status: Status,
    *,
    max_channels: int,
    existing_keys: Collection[str],
    replaced: int,
    **base: Any,
) -> ContractResult:
    lines = text.split("\n")
    first, sep, perf_first = lines[0].partition("|")
    perf_parts = [perf_first] if sep else []
    long_lines: list[str] = []
    in_perf = False
    for line in lines[1:]:
        if in_perf:
            perf_parts.append(line)
            continue
        before, sep, after = line.partition("|")
        long_lines.append(before)
        if sep:
            perf_parts.append(after)
            in_perf = True
    items, counts = parse_perfdata(" ".join(perf_parts))
    channels, dropped = _channels(items, counts, max_channels, existing_keys)
    message, truncated = _message(first)
    return ContractResult(
        status=status,
        script_status=status,
        format="nagios",
        message=message,
        message_l10n={"en": message, "he": message},
        long_text=_clean_block("\n".join(long_lines)),
        channels=tuple(channels),
        channels_dropped=dropped,
        notes=_notes(counts, dropped, replaced, truncated),
        **base,
    )


def detect_format(text: str) -> Literal["nagios", "json"]:
    """`auto`: JSON when the trimmed output starts with `{` and parses as an object with a
    `status` member (a wrong `status` value then makes it unparseable), else Nagios."""
    s = text.strip()
    if s.startswith("{"):
        doc, parsed = _load_json(s)
        if parsed and isinstance(doc, dict) and "status" in doc:
            return "json"
    return "nagios"


# --- the parser --------------------------------------------------------------------------------


def parse_output(
    stdout: bytes | str,
    exit_code: int | None,
    *,
    mask: Callable[[str], str],
    max_channels: int,
    signal: int | None = None,
    fmt: Format = "auto",
    existing_keys: Collection[str] = (),
    on_failure: Status = "unknown",
) -> ContractResult:
    """Parse one run (the runner's `run` reply: `stdout`, `exit_code`, `signal`).

    - `mask`: masks secrets (NL-3); runs over the whole decoded output before anything else;
    - `max_channels`: setting `custom_scripts_max_channels`, the most channels a sensor has.
      A key in `existing_keys` (the sensor's current channels) is always kept; a new key only
      while the sensor has fewer than `max_channels`; every value over the cap is counted
      (`channels_dropped` and a `channel_limit` note);
    - `fmt`: the sensor's `format`; `on_failure`: the resolved failure status (owner item 48).
    """
    if max_channels < 0:
        raise ValueError("max_channels must be >= 0")
    if fmt not in ("auto", "nagios", "json"):
        raise ValueError(f"unknown format {fmt!r}")
    if on_failure not in STATUSES:
        raise ValueError(f"unknown status {on_failure!r}")

    text, replaced = decode_output(stdout)
    text = mask(text).replace("\r\n", "\n").replace("\r", "\n")
    base: dict[str, Any] = {"exit_code": exit_code, "signal": signal}

    def failure(code: FailureCode, detail: str | None = None) -> ContractResult:
        excerpt = excerpt_of(text)
        l10n = failure_text(
            code, exit_code=exit_code, signal=signal, detail=detail, excerpt=excerpt
        )
        return ContractResult(
            status=on_failure,
            script_status=None,
            format=None,
            message=l10n["en"],
            message_l10n=l10n,
            failure=Failure(code, detail),
            excerpt=excerpt,
            notes=_notes(_Counts(), 0, replaced, False),
            **base,
        )

    if signal is not None:
        return failure("signal")
    if exit_code is None or exit_code not in NAGIOS_STATUS:
        return failure("exit_code")
    if _is_binary(text, replaced):
        return failure("unparseable", "binary")
    if not text.strip():
        return failure("no_output")

    common: dict[str, Any] = {
        "max_channels": max_channels,
        "existing_keys": existing_keys,
        "replaced": replaced,
        **base,
    }
    if (fmt if fmt != "auto" else detect_format(text)) == "json":
        doc, parsed = _load_json(text.strip())
        res = _from_json(doc, **common) if parsed else "not_json"
        return failure("unparseable", res) if isinstance(res, str) else res
    while text.startswith("\n"):  # leading blank lines are not the message line
        text = text[1:]
    return _from_nagios(text, NAGIOS_STATUS[exit_code], **common)
