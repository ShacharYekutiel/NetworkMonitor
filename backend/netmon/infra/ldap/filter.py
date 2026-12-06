"""[infra-S6] S6-01 RFC 4515 filters and RFC 4514 DNs built by our code (architecture § IT.11.2).

A template never carries filter or DN text: it carries typed terms (`{attribute, op, value}`) and
a relative DN, both checked here at load and again when the search is built. Every assertion
value is escaped by `escape_value` (RFC 4515 § 3: `\\`, `*`, `(`, `)`, NUL, plus every byte
outside printable ASCII as `\\xx`), every RDN value by `escape_rdn_value` (RFC 4514 § 2.4).

Pure module."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

# an LDAP attribute description we accept: a descriptor (RFC 4512 `descr`), no options, no OID
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
OPS = ("eq", "present", "ge", "le", "bit_and")
BIT_AND_RULE = "1.2.840.113556.1.4.803"  # LDAP_MATCHING_RULE_BIT_AND (AD)
MAX_TERMS = 8
VALUE_MAX = 256
BASE_MAX = 512
INT_MAX = 2**63 - 1


class FilterError(ValueError):
    """A term, value or DN that cannot be sent (the message names what, never the value)."""


# ------------------------------------------------------------------ RFC 4515
def escape_value(value: str) -> str:
    """RFC 4515 assertion-value escaping."""
    out: list[str] = []
    for b in value.encode("utf-8"):
        c = chr(b)
        if c in "\\*()\x00" or b < 0x20 or b > 0x7E:
            out.append(f"\\{b:02x}")
        else:
            out.append(c)
    return "".join(out)


def check_name(name: Any, what: str = "attribute") -> str:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise FilterError(f"invalid {what} name")
    return name


def check_value(op: str, value: Any) -> str | int:
    """A term's value as it may be sent (a string ≤ 256 characters or an integer; `bit_and`
    takes a non-negative integer only)."""
    if op == "present":
        if value is not None:
            raise FilterError("present takes no value")
        return ""
    if isinstance(value, bool) or value is None:
        raise FilterError(f"{op} needs a string or integer value")
    if isinstance(value, int):
        if op == "bit_and" and not 0 <= value <= INT_MAX:
            raise FilterError("bit_and needs a non-negative integer")
        if abs(value) > INT_MAX:
            raise FilterError("integer out of range")
        return int(value)
    if op == "bit_and":
        raise FilterError("bit_and needs a non-negative integer")
    if not isinstance(value, str) or not 1 <= len(value) <= VALUE_MAX:
        raise FilterError(f"{op} needs a value of 1-{VALUE_MAX} characters")
    return value


def term(attribute: str, op: str, value: Any = None) -> str:
    """One filter item."""
    a = check_name(attribute)
    if op not in OPS:
        raise FilterError("unknown operator")
    v = check_value(op, value)
    if op == "present":
        return f"({a}=*)"
    text = str(v) if isinstance(v, int) else escape_value(v)
    if op == "eq":
        return f"({a}={text})"
    if op == "ge":
        return f"({a}>={text})"
    if op == "le":
        return f"({a}<={text})"
    return f"({a}:{BIT_AND_RULE}:={text})"


def build(object_class: str | None, terms: Sequence[Mapping[str, Any]]) -> str:
    """`(&(objectClass=<class>)(t1)…)`; `(objectClass=*)` when there is neither."""
    if len(terms) > MAX_TERMS:
        raise FilterError(f"at most {MAX_TERMS} filter terms")
    items: list[str] = []
    if object_class is not None:
        items.append(term("objectClass", "eq", check_name(object_class, "object class")))
    for t in terms:
        items.append(term(t.get("attribute"), t.get("op"), t.get("value")))  # type: ignore[arg-type]
    if not items:
        return "(objectClass=*)"
    if len(items) == 1:
        return items[0]
    return "(&" + "".join(items) + ")"


# ------------------------------------------------------------------ RFC 4514
_RDN_TYPE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
_HEX2 = re.compile(r"^[0-9A-Fa-f]{2}$")
_SPECIAL = ',+"\\<>;='


def escape_rdn_value(value: str) -> str:
    """RFC 4514 § 2.4: `,+"\\<>;` (and `=`) escaped; a leading space or `#`, a trailing space,
    NUL and control characters as `\\xx`."""
    out: list[str] = []
    n = len(value)
    for i, c in enumerate(value):
        if c in _SPECIAL:
            out.append("\\" + c)
        elif ord(c) < 0x20 or ord(c) == 0x7F:
            out.append(f"\\{ord(c):02x}")
        elif (i == 0 and c in " #") or (i == n - 1 and c == " "):
            out.append("\\" + c)
        else:
            out.append(c)
    return "".join(out)


def _split_unescaped(text: str, sep: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            cur.append(text[i : i + 2])
            i += 2
            continue
        if c == sep:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur))
    return parts


def _unescape(value: str) -> str:
    """An RDN value as written (RFC 4514 escapes resolved); raises FilterError."""
    raw = bytearray()
    i = 0
    while i < len(value):
        c = value[i]
        if c == "\\":
            nxt = value[i + 1 : i + 3]
            if _HEX2.match(nxt):
                raw.append(int(nxt, 16))
                i += 3
                continue
            if i + 1 < len(value) and value[i + 1] in _SPECIAL + " #":
                raw.extend(value[i + 1].encode())
                i += 2
                continue
            raise FilterError("invalid escape in the relative DN")
        if c in ',+"<>;=' or ord(c) < 0x20 or ord(c) == 0x7F:
            raise FilterError("unescaped special character in the relative DN")
        raw.extend(c.encode("utf-8"))
        i += 1
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise FilterError("the relative DN is not UTF-8") from None


def parse_relative_dn(text: Any) -> list[tuple[str, str]]:
    """A relative DN of the file (`CN=Microsoft Exchange,CN=Services`, ≤ 512 characters) as
    `[(type, value)]`; `""` → `[]`. Multi-valued RDNs (`+`) are refused."""
    if not isinstance(text, str) or len(text) > BASE_MAX:
        raise FilterError(f"base must be a relative DN of at most {BASE_MAX} characters")
    if text.strip() == "":
        if text:
            raise FilterError("base must be empty or a relative DN")
        return []
    out: list[tuple[str, str]] = []
    for rdn in _split_unescaped(text, ","):
        if len(_split_unescaped(rdn, "+")) > 1:
            raise FilterError("multi-valued RDNs are not supported")
        if "=" not in rdn:
            raise FilterError("each RDN must be type=value")
        typ, val = rdn.split("=", 1)
        typ = typ.strip()
        if not _RDN_TYPE_RE.match(typ):
            raise FilterError("invalid RDN attribute type")
        if val.strip() == "":
            raise FilterError("empty RDN value")
        out.append((typ, _unescape(val.strip())))
    return out


def render_dn(rdns: Sequence[tuple[str, str]] | Sequence[Sequence[str]]) -> str:
    return ",".join(f"{t}={escape_rdn_value(v)}" for t, v in rdns)


def absolute_base(rdns: Sequence[Sequence[str]], naming_context: str) -> str:
    """Our relative DN appended to the naming context read from the RootDSE."""
    rel = render_dn([(str(t), str(v)) for t, v in rdns])
    if not rel:
        return naming_context
    return f"{rel},{naming_context}" if naming_context else rel


def relative_to(dn: str, naming_context: str) -> str:
    """`dn` without its `,<naming context>` suffix (case-insensitive); the NC itself → ""."""
    if not naming_context:
        return dn
    low, nc = dn.lower(), naming_context.lower()
    if low == nc:
        return ""
    if low.endswith("," + nc):
        return dn[: len(dn) - len(nc) - 1]
    return dn
