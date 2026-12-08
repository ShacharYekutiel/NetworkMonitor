"""[infra-S8] S8-03: secret masking of a run's captured output (architecture § IT.13.6, NL-3,
NL-7). The runner masks stdout and stderr **before they leave it**, so before any parse, store,
log, event or display; the perf data and the long text are part of stdout.

Every value of the run's `mask` list is replaced by `********`, and so is each encoded form:
- URL-encoded (`quote` with and without `/` kept, `quote_plus`);
- JSON-escaped (ASCII-only and not);
- base64 (standard and URL-safe, with and without padding), also **inside** a longer base64
  text at any of the three byte alignments (the characters fully determined by the value);
- the base64 of `a:b` for every ordered pair of values (HTTP Basic: the app also passes
  `user:password` as one value, IT.13.6).

The longest form is replaced first. A value shorter than 4 characters is masked too (the output
may become harder to read; never a leak); the derived base64 fragments are used only when at
least 4 characters long.

Output caps: the reader keeps `cap + longest form` bytes, so a value that starts before the cap
is masked whole before the text is cut at the cap.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Iterable
from urllib.parse import quote, quote_plus

REDACTED = "********"
_B64 = (base64.b64encode, base64.urlsafe_b64encode)


def _b64_forms(raw: bytes) -> set[str]:
    out: set[str] = set()
    for enc in _B64:
        full = enc(raw).decode("ascii")
        out.add(full)
        out.add(full.rstrip("="))
        for k in (0, 1, 2):  # the value starting at each byte alignment of a longer text
            e = enc(b"\0" * k + raw + b"\0\0").decode("ascii")
            start = -(-8 * k // 6)  # first character made only of the value's bits
            end = (8 * k + 8 * len(raw)) // 6  # last one, exclusive
            frag = e[start:end]
            if len(frag) >= 4:
                out.add(frag)
    return out


def forms(values: Iterable[str]) -> list[str]:
    """Every form to mask, longest first (empty values ignored)."""
    vals = sorted({v for v in values if v})
    out: set[str] = set()
    for v in vals:
        out.add(v)
        out.update((quote(v, safe=""), quote(v), quote_plus(v)))
        out.add(json.dumps(v)[1:-1])
        out.add(json.dumps(v, ensure_ascii=False)[1:-1])
        out |= _b64_forms(v.encode("utf-8"))
    for a in vals:  # HTTP Basic: base64("user:password")
        for b in vals:
            if a != b:
                out |= _b64_forms(f"{a}:{b}".encode())
    out.discard("")
    return sorted(out, key=lambda s: (-len(s), s))


class Masker:
    """Replaces every form of the given values (compiled once per run)."""

    def __init__(self, values: Iterable[str]) -> None:
        self.forms = forms(values)
        self._re = re.compile("|".join(map(re.escape, self.forms))) if self.forms else None
        # bytes a reader keeps beyond the cap so that a value crossing the cap is whole
        self.overlap = max((len(f.encode("utf-8")) for f in self.forms), default=0)

    def __call__(self, text: str) -> str:
        return self.mask_upto(text, len(text))

    def mask_upto(self, text: str, limit: int) -> str:
        """`text[:limit]` masked, where a value that starts before `limit` is masked whole even
        if it ends after it. Nothing after `limit` is returned (so a partial value at the end
        of a capture window never gets in)."""
        if self._re is None:
            return text[:limit]
        out: list[str] = []
        pos = 0
        for m in self._re.finditer(text):
            if m.start() >= limit:
                break
            out.append(text[pos : m.start()])
            out.append(REDACTED)
            pos = m.end()
        if pos < limit:
            out.append(text[pos:limit])
        return "".join(out)


def masked_output(captured: bytes, total: int, cap: int, masker: Masker) -> tuple[str, bool]:
    """The output as returned by the runner: decoded (UTF-8, invalid bytes replaced), masked,
    and cut at `cap` bytes of what the script wrote. `captured` holds at most
    `cap + masker.overlap` bytes of the `total` written. Returns (text, truncated).

    The cut is made at the position of byte `cap` in the script's own output (not in the masked
    text, which can be shorter): a value starting before it is masked whole, anything after it
    is dropped."""
    text = captured.decode("utf-8", errors="replace")
    truncated = total > cap
    limit = len(captured[:cap].decode("utf-8", errors="replace")) if truncated else len(text)
    return masker.mask_upto(text, limit), truncated


def fit_json(text: str, budget: int) -> tuple[str, bool]:
    """Cut `text` so that its JSON string is at most `budget` bytes (escapes count), so the
    `run` response stays within the frame limit of IT.13.3. Returns (text, cut)."""

    def size(t: str) -> int:
        return len(json.dumps(t, ensure_ascii=False).encode("utf-8"))

    if size(text) <= budget:
        return text, False
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if size(text[:mid]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo], True
