"""[infra-S6] S6-07 CLIXML output reduced to the allow-listed properties (architecture § IT.11.6).

psrpcore deserialises each output object; `reduce` keeps **only** the catalog entry's
properties (`catalog.properties(ref)`) and renders each value by fixed code:
- null → None; bool / int / float as they are; strings cut to the cell size;
- date-times → ISO 8601 UTC text; time spans → seconds;
- enums → their name (a known .NET enum: the member name; an Exchange enum, a `PSInt`: its
  ToString text); `ByteQuantifiedSize` (`"1.5 GB (1,610,612,736 bytes)"`) → the byte count;
- lists → a JSON array text of the rendered items (≤ 64 items);
- any other object → its `ToString()` text.

Everything else of the object is dropped, so certificate key material, error texts with
addresses and any other property never exist in a row. `scan` refuses XML that declares a
DOCTYPE or an ENTITY before psrpcore parses it (no entity expansion, IT.8.2's rule).

Only this module and `client.py` import psrpcore (lazily)."""

from __future__ import annotations

import datetime as dt
import enum
import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from netmon.infra.collector.interface import clip_cell
from netmon.infra.psrp import catalog

LIST_MAX = 64
_DECL_RE = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
_BYTES_RE = re.compile(r"\(([\d,.\s  ']+)\s*bytes\)")


class ClixmlRefused(ValueError):
    pass


def scan(data: bytes) -> None:
    """Raises `ClixmlRefused` when `data` declares a DOCTYPE or an ENTITY."""
    if _DECL_RE.search(data):
        raise ClixmlRefused("the answer declares a DOCTYPE or an ENTITY")


def _props(obj: Any) -> dict[str, Any]:
    """Name (case-folded) → value of an object's adapted and extended properties."""
    out: dict[str, Any] = {}
    meta = getattr(obj, "PSObject", None)
    if meta is not None:
        for group in (
            getattr(meta, "adapted_properties", []),
            getattr(meta, "extended_properties", []),
        ):
            for p in group or []:
                name = getattr(p, "name", None)
                if isinstance(name, str):
                    try:
                        out.setdefault(name.casefold(), p.get_value(obj))
                    except Exception:  # noqa: BLE001 - a script property: never evaluated
                        continue
    elif isinstance(obj, Mapping):
        out = {str(k).casefold(): v for k, v in obj.items()}
    return out


def byte_count(text: str) -> int | None:
    m = _BYTES_RE.search(text)
    if not m:
        return None
    digits = re.sub(r"\D", "", m.group(1))
    return int(digits) if digits else None


def value(v: Any, depth: int = 0) -> Any:
    """One property value rendered by fixed code (see the module text)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return bool(v)
    if isinstance(v, enum.Enum):
        # a known .NET enum (e.g. CommandTypes): psrpcore shares one PSObject among its values,
        # so its ToString is unreliable; the member name is not (QA6's finding)
        return str(v.name)
    if isinstance(v, int):
        if type(v) is not int:
            # an Exchange enum (unknown to psrpcore) is a PSInt whose str() is its ToString
            text = str(v)
            if text and not text.lstrip("-").isdigit():
                return text
        return int(v)
    if isinstance(v, float):
        return float(v)
    if isinstance(v, dt.datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=dt.UTC)
        return v.astimezone(dt.UTC).isoformat().replace("+00:00", "Z")
    if isinstance(v, dt.timedelta):
        return v.total_seconds()
    if isinstance(v, str):
        n = byte_count(v) if v.endswith("bytes)") else None
        return n if n is not None else str(v)
    if isinstance(v, bytes | bytearray):
        return None  # binary is never kept (no raw certificate data)
    if isinstance(v, Iterable) and not isinstance(v, Mapping) and depth == 0:
        items = [value(x, 1) for x in list(v)[:LIST_MAX]]
        return json.dumps(items, ensure_ascii=False, default=str)
    meta = getattr(v, "PSObject", None)
    if meta is not None and hasattr(meta, "to_string"):
        text = meta.to_string
        if isinstance(text, str):
            n = byte_count(text)
            return n if n is not None else text
    text = str(v)
    n = byte_count(text)
    return n if n is not None else text


def reduce(obj: Any, ref: str, max_chars: int = 1024) -> dict[str, Any]:
    """One output object as a row of exactly the allow-listed properties."""
    keep = catalog.properties(ref)
    props = _props(obj)
    return {p: clip_cell(value(props.get(p.casefold())), max_chars) for p in keep}
