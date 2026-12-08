"""[infra-S6] S6-01 the paged search and the row conversion (architecture § IT.11.2).

- **Search only** (`conn.search`): paged (`infra_ldap_page_size`, the simple paged results
  control), the server time limit `infra_ldap_timeout_s`, referrals never followed (result
  entries of type `searchResRef` are ignored; a `referral` result is `not_present`).
- Rows: one per entry, the requested attributes (case as written in the query) plus `dn`
  (relative to the naming context). A deny-listed attribute is never requested and is dropped
  again from every answer.
- Values: one value → a cell; several → a JSON array text (order kept). Binary values: a GUID
  attribute (`…guid`, 16 bytes) as its GUID text, a SID attribute (`…sid`) as `S-1-…`, other
  non-text as lower-case hex. Decimal integers become numbers, `TRUE` / `FALSE` booleans.
- Messages carry the LDAP result code and our words only (never the server's diagnostic text,
  never the filter, NL-3).

Blocking: called in the LDAP thread pool. Collector code: no database."""

from __future__ import annotations

import json
import re
import struct
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from netmon.infra import denylist
from netmon.infra.collector.interface import clip_cell

PAGED_OID = "1.2.840.113556.1.4.319"
_INT_RE = re.compile(r"^-?\d{1,18}$")

# result code → query status
STATUS_OF_RESULT = {
    0: "ok",
    3: "timeout",  # timeLimitExceeded
    4: "ok",  # sizeLimitExceeded (truncated)
    10: "not_present",  # referral (never followed)
    32: "not_present",  # noSuchObject
    50: "denied",  # insufficientAccessRights
    16: "not_present",  # noSuchAttribute
}
RESULT_NAMES = {
    1: "operationsError",
    2: "protocolError",
    3: "timeLimitExceeded",
    4: "sizeLimitExceeded",
    10: "referral",
    11: "adminLimitExceeded",
    12: "unavailableCriticalExtension",
    16: "noSuchAttribute",
    32: "noSuchObject",
    50: "insufficientAccessRights",
    51: "busy",
    52: "unavailable",
    53: "unwillingToPerform",
}


@dataclass
class SearchOutcome:
    status: str
    entries: list[dict[str, Any]] = field(default_factory=list)  # {"dn", "raw"}
    truncated: bool = False
    result: int | None = None
    message: str | None = None


def result_text(code: int | None) -> str:
    name = RESULT_NAMES.get(code or -1)
    return f"LDAP result {code}" + (f" {name}" if name else "")


def paged_search(
    conn: Any,
    base: str,
    scope: str,
    filt: str,
    attributes: Sequence[str],
    *,
    page_size: int,
    time_limit: int,
    max_rows: int,
) -> SearchOutcome:
    """At most `max_rows` entries (`truncated` when there were more)."""
    from ldap3 import BASE, LEVEL, SUBTREE

    sc = {"base": BASE, "one": LEVEL, "sub": SUBTREE}[scope]
    attrs = [a for a in attributes if not denylist.ldap_attribute_denied(a)] or ["1.1"]
    out: list[dict[str, Any]] = []
    cookie: Any = None
    paged = scope != "base"
    while True:
        kw: dict[str, Any] = {
            "search_scope": sc,
            "attributes": attrs,
            "time_limit": max(0, int(time_limit)),
            "size_limit": 0 if paged else max_rows + 1,
        }
        if paged:
            kw["paged_size"] = max(1, int(page_size))
            kw["paged_cookie"] = cookie
        try:
            conn.search(base, filt, **kw)
        except Exception as exc:  # noqa: BLE001 - ldap3 socket / protocol errors
            return SearchOutcome("error", out, message=f"the search failed ({type(exc).__name__})")
        res = conn.result or {}
        code = res.get("result")
        for e in conn.response or []:
            if e.get("type") != "searchResEntry":
                continue  # searchResRef: referrals are not followed
            out.append({"dn": str(e.get("dn") or ""), "raw": e.get("raw_attributes") or {}})
            if len(out) > max_rows:
                return SearchOutcome("ok", out[:max_rows], truncated=True, result=code)
        if code not in (0, None):
            status = STATUS_OF_RESULT.get(code, "error")
            if code == 4:
                return SearchOutcome("ok", out, truncated=True, result=code)
            return SearchOutcome(status, out, result=code, message=result_text(code))
        if code is None:
            return SearchOutcome("error", out, message="the search failed (no result)")
        ctrl = (res.get("controls") or {}).get(PAGED_OID) or {}
        cookie = (ctrl.get("value") or {}).get("cookie")
        if not paged or not cookie:
            return SearchOutcome("ok", out, result=code)


# ------------------------------------------------------------------ values
def sid_text(b: bytes) -> str | None:
    if len(b) < 8 or b[0] != 1 or len(b) != 8 + 4 * b[1]:
        return None
    auth = int.from_bytes(b[2:8], "big")
    subs = struct.unpack("<" + "I" * b[1], b[8:])
    return "S-1-" + str(auth) + "".join(f"-{s}" for s in subs)


def value_of(attribute: str, raw: Any) -> Any:
    name = attribute.casefold()
    if isinstance(raw, bytes | bytearray):
        b = bytes(raw)
        if name.endswith("guid") and len(b) == 16:
            return str(uuid.UUID(bytes_le=b))
        if name.endswith("sid"):
            s = sid_text(b)
            if s is not None:
                return s
        try:
            text = b.decode("utf-8")
        except UnicodeDecodeError:
            return b.hex()
        if any(ord(c) < 0x20 and c not in "\t\r\n" for c in text):
            return b.hex()
    else:
        text = str(raw)
    if _INT_RE.match(text):
        return int(text)
    if text in ("TRUE", "FALSE"):
        return text == "TRUE"
    return text


def row_of(
    entry: Mapping[str, Any],
    attributes: Sequence[str],
    naming_context: str,
    max_chars: int,
) -> dict[str, Any]:
    from netmon.infra.ldap.filter import relative_to

    raw = entry.get("raw") or {}
    folded = {str(k).split(";", 1)[0].casefold(): v for k, v in raw.items()}
    row: dict[str, Any] = {}
    for a in attributes:
        if denylist.ldap_attribute_denied(a):
            continue  # defence in depth: never in a row
        vals = folded.get(a.casefold())
        if vals is None or (isinstance(vals, list) and not vals):
            row[a] = None
            continue
        if not isinstance(vals, list):
            vals = [vals]
        conv = [value_of(a, v) for v in vals]
        cell = conv[0] if len(conv) == 1 else json.dumps(conv, ensure_ascii=False, default=str)
        row[a] = clip_cell(cell, max_chars)
    row["dn"] = clip_cell(relative_to(str(entry.get("dn") or ""), naming_context), max_chars)
    return denylist.filter_row(row, (denylist.LDAP,))
