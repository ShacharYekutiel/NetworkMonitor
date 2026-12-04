"""[1.8.1] Context-aware secret masking for config backups (data-model § [3] Config backup
drivers, "Masking engine").

One engine, driven only by driver data, masks one command's output (a list of lines, already
cleaned and without ignored lines):

- `secrets`: per-line rules (every participating capture group of every match is a secret).
- `blocks`: line rules that apply only inside a named block. `nested` style follows
  `open` / `close` lines (FortiOS `config <path>` ... `end`); `section` style switches the
  current section at every `open` line (RouterOS `/export` headers). Lines inside a quoted
  string that spans lines are never taken as structure.
- `multiline_secrets`: a value from a start marker to an end marker, masked as ONE token
  (PEM private keys, FortiOS quoted multi-line `set private-key "..."`). Built-in for every
  driver: PEM `-----BEGIN ... PRIVATE KEY-----` blocks.
- `structure`: indented JSON / YAML. The keys directly below a `keys_under` parent are secrets
  (SONiC `SNMP_COMMUNITY`, NVUE `readonly-community`); the scalar values of `values_of` keys
  (optionally only below given parents) are secrets.

Fail closed: when the structure cannot be followed (compact one-line JSON, inline YAML maps,
an `end` without a block, a block, string or multi-line value that never closes, mixed tab /
space indentation inside a secret region) more is masked, never less, and a note (fixed text,
never content) records that the output was only partially understood.

Deterministic: a fixed placeholder (`<secret removed>`), no per-run state, so the same output
always masks to the same text (stable change-detection hash). Idempotent: masking masked text
returns it unchanged (a capture that touches an existing placeholder takes the whole
placeholder), which is what lets stored versions be re-masked with newer rules.

New rule types are compiled with RE2 (`netmon.util.saferegex`, linear time); legacy per-line
`secrets` use RE2 when they compile there, else Python `re` (the shipped ones are linear)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from netmon.util import saferegex

MASK = "<secret removed>"
MAX_INPUT = 1 << 25  # RE2 input cap per line: far above the 8 MiB session output cap
# [1.8.1] bump when the masking of any shipped driver changes: stored versions with a lower
# `config_versions.mask_rev` are re-masked at start-up (netmon.configbackup.remask)
MASK_REV = 1

NOTE_MULTILINE = "a multi-line secret value was not terminated"
NOTE_UNBALANCED = "a block end without a matching block start"
NOTE_UNCLOSED = "a block was not closed"
NOTE_STRING = "a quoted string was not closed"
NOTE_INLINE = "a compact or inline structure under a secret key"
NOTE_INDENT = "indentation mixes tabs and spaces"

EMPTY_VALUES = frozenset({"{}", "{},", "[]", "[],", "null", "null,", "~", "''", '""', '"",'})
BLOCK_SCALAR = re.compile(r"^[|>][-+0-9]*$")
CLOSERS = frozenset({"}", "},", "]", "],"})


# ------------------------------------------------------------------ data (driver schema)
@dataclass(frozen=True)
class BlockRule:
    inside: tuple[str, ...]
    pattern: str


@dataclass(frozen=True)
class BlockSpec:
    style: str  # nested | section
    open: str
    close: str | None
    quote: str | None
    rules: tuple[BlockRule, ...]


@dataclass(frozen=True)
class MultilineRule:
    start: str  # group 1 marks where the secret begins (it may be empty)
    end: str  # the secret ends where group 1 (if any) or the match begins


@dataclass(frozen=True)
class ValuesRule:
    keys: tuple[str, ...]
    under: tuple[str, ...] = ()


@dataclass(frozen=True)
class StructureSpec:
    keys_under: tuple[str, ...] = ()
    values_of: tuple[ValuesRule, ...] = ()


DEFAULT_MULTILINE: tuple[MultilineRule, ...] = (
    MultilineRule(
        start=r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY[A-Z ]*-----()",
        end=r"-----END [A-Z0-9 ]*PRIVATE KEY[A-Z ]*-----",
    ),
)


def compile_re2(pattern: str) -> Any:
    """RE2 pattern or None (backtracking-only feature or syntax error)."""
    return saferegex.compile_safe(pattern, ignorecase=False, max_input=MAX_INPUT)


def compile_line_rule(pattern: str) -> Any:
    """Per-line `secrets` rule: RE2 when it compiles there, else Python `re`."""
    return compile_re2(pattern) or re.compile(pattern)


def _group_spans(m: Any, ngroups: int) -> Iterable[tuple[int, int]]:
    for g in range(1, ngroups + 1):
        a, b = m.span(g)
        if a is not None and a >= 0 and b > a:
            yield a, b


def _ngroups(rx: Any) -> int:
    return int(rx.groups)


# ------------------------------------------------------------------ span application
def _mask_occurrences(line: str) -> list[tuple[int, int]]:
    out = []
    i = line.find(MASK)
    while i >= 0:
        out.append((i, i + len(MASK)))
        i = line.find(MASK, i + len(MASK))
    return out


def apply_spans(line: str, spans: Sequence[tuple[int, int]]) -> str:
    """Replace the union of `spans` by MASK once. A span that touches an existing MASK takes the
    whole placeholder (idempotence: masked text masks to itself)."""
    spans = [(a, b) for a, b in spans if b > a]
    if not spans:
        return line
    occ = _mask_occurrences(line) if MASK in line else []
    if occ:
        grown = []
        for a, b in spans:
            for s, e in occ:
                if s < b and a < e:
                    a, b = min(a, s), max(b, e)
            grown.append((a, b))
        spans = grown
    spans.sort()
    out: list[str] = []
    pos = 0
    cur_a, cur_b = spans[0]
    for a, b in spans[1:]:
        if a <= cur_b:
            cur_b = max(cur_b, b)
            continue
        out.append(line[pos:cur_a])
        out.append(MASK)
        pos = cur_b
        cur_a, cur_b = a, b
    out.append(line[pos:cur_a])
    out.append(MASK)
    out.append(line[cur_b:])
    return "".join(out)


def rule_spans(line: str, rules: Sequence[Any]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for rx in rules:
        n = _ngroups(rx)
        if not n:
            continue
        for m in rx.finditer(line):
            spans.extend(_group_spans(m, n))
    return spans


def _unescaped_quotes(text: str, quote: str) -> list[int]:
    """Positions of the quote characters not escaped by a backslash."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == quote:
            out.append(i)
        i += 1
    return out


# ------------------------------------------------------------------ key parsing (JSON / YAML)
def split_key(k: str) -> tuple[int, int, str, str] | None:
    """`k`: line content after the indentation and any YAML `- ` markers. Returns (start, end,
    name, rest) with [start, end) the key text to mask (inside the quotes when quoted), or None
    when the content is not `key: ...`."""
    if not k:
        return None
    q = k[0]
    if q in "\"'":
        i = 1
        n = len(k)
        while i < n:
            c = k[i]
            if q == '"' and c == "\\":
                i += 2
                continue
            if c == q:
                if q == "'" and i + 1 < n and k[i + 1] == "'":
                    i += 2
                    continue
                break
            i += 1
        else:
            return None
        j = i + 1
        while j < n and k[j] in " \t":
            j += 1
        if j < n and k[j] == ":" and (j + 1 == n or k[j + 1] in " \t"):
            return 1, i, k[1:i], k[j + 1 :]
        return None
    if q in "{}[],#&*!|>%@`":
        return None
    n = len(k)
    i = k.find(":")
    while i >= 0:
        if i + 1 == n or k[i + 1] in " \t":
            break
        i = k.find(":", i + 1)
    if i <= 0:
        return None
    head = k[:i]
    if " #" in head or "\t#" in head:
        return None
    name = head.rstrip()
    return 0, len(name), name, k[i + 1 :]


def _base_name(name: str) -> str:
    """`SNMP_COMMUNITY|public` (redis-dump form) -> `SNMP_COMMUNITY`."""
    return name.split("|", 1)[0]


def _scalar_span(rest_start: int, rest: str) -> tuple[int, int] | None:
    """Span of a scalar value in `rest` (offsets relative to the line via `rest_start`): inside
    the quotes when quoted, else up to a trailing JSON comma."""
    s = rest.strip()
    if not s:
        return None
    lead = len(rest) - len(rest.lstrip())
    a = rest_start + lead
    if s[0] in "\"'":
        q = s[0]
        close = None
        i = 1
        while i < len(s):
            if q == '"' and s[i] == "\\":
                i += 2
                continue
            if s[i] == q:
                close = i
                break
            i += 1
        if close is None:
            return a, a + len(s)
        return a + 1, a + close
    body = s[:-1] if s.endswith(",") else s
    return a, a + len(body.rstrip())


# ------------------------------------------------------------------ compiled engine
@dataclass
class _Entry:
    col: int
    name: str
    keys: bool
    kind: str  # indentation kind of the key line: '', 's', 't'
    seen_child: bool = False


@dataclass
class _State:
    notes: set[str] = field(default_factory=set)
    # multi-line value
    ml_end: Any = None
    ml_head: str | None = None
    ml_open: bool = False
    ml_raw: str | None = None  # the raw text before the value (quote balance), None: no blocks
    # blocks
    stack: list[str] = field(default_factory=list)
    lost: bool = False
    in_string: bool = False
    string_secret: bool = False
    # structure
    tree: list[_Entry] = field(default_factory=list)
    deeper: int | None = None


class Masker:
    """Compiled masking spec of one driver. `mask(lines)` -> (lines, notes)."""

    def __init__(
        self,
        secrets: Sequence[str] = (),
        blocks: BlockSpec | None = None,
        multiline: Sequence[MultilineRule] = (),
        structure: StructureSpec | None = None,
    ) -> None:
        self.line_rules = [compile_line_rule(p) for p in secrets]
        self.blocks = blocks
        if blocks is not None:
            self.b_open = _re2(blocks.open)
            self.b_close = _re2(blocks.close) if blocks.close else None
            self.b_rules = [(tuple(r.inside), _re2(r.pattern)) for r in blocks.rules]
        self.ml = [(_re2(r.start), _re2(r.end)) for r in (*multiline, *DEFAULT_MULTILINE)]
        self.structure = structure
        if structure is not None:
            self.keys_under = frozenset(structure.keys_under)
            self.values = [(frozenset(v.keys), frozenset(v.under)) for v in structure.values_of]
            names = sorted(structure.keys_under)
            vnames = sorted({k for v in structure.values_of for k in v.keys})
            self.inline_keys = (
                _re2(
                    r"(?:^|[\s{,\[])[\"']?(?:"
                    + "|".join(map(re.escape, names))
                    + r")(?:\|[^\"':]*)?"
                    r"[\"']?\s*:"
                )
                if names
                else None
            )
            self.inline_values = (
                _re2(
                    r"(?:^|[\s{,\[])[\"']?(?:"
                    + "|".join(map(re.escape, vnames))
                    + r")[\"']?\s*:\s*"
                    r"(\"(?:[^\"\\]|\\.)*\"?|'[^']*'?|[^,}\]\s]+)"
                )
                if vnames
                else None
            )

    # -------------------------------------------------------------- public
    def mask(self, lines: Sequence[str]) -> tuple[list[str], tuple[str, ...]]:
        st = _State()
        out: list[str] = []
        for line in lines:
            if st.ml_open:
                self._ml_continue(st, line, out)
                continue
            self._line(st, line, out)
        if st.ml_open:
            out.append(MASK if st.ml_head is None else st.ml_head + MASK)
            st.notes.add(NOTE_MULTILINE)
        if self.blocks is not None:
            if st.stack and self.blocks.style == "nested" and not st.lost:
                st.notes.add(NOTE_UNCLOSED)
            if st.in_string:
                st.notes.add(NOTE_STRING)
        return out, tuple(sorted(st.notes))

    # -------------------------------------------------------------- one line
    def _line(self, st: _State, line: str, out: list[str]) -> None:
        spans: list[tuple[int, int]] = []
        eol_hit = False
        structural = True
        if self.blocks is not None:
            structural, cont = self._blocks_pre(st, line)
            if cont is not None:
                spans.append(cont)
            if structural:
                for inside, rx in self.b_rules:
                    if st.lost or tuple(st.stack[-len(inside) :]) == inside:
                        for m in rx.finditer(line):
                            spans.extend(_group_spans(m, _ngroups(rx)))
                            if m.end() == len(line):
                                eol_hit = True
        spans.extend(rule_spans(line, self.line_rules))
        if self.structure is not None:
            spans.extend(self._tree(st, line))
        # multi-line values: possibly several on one line, the last one may stay open
        pos = 0
        open_at: int | None = None
        while pos <= len(line):
            best: tuple[int, Any] | None = None
            seg = line[pos:]
            for start, end in self.ml:
                m = start.search(seg)
                if m is None:
                    continue
                a = m.start(1) if _ngroups(start) and m.start(1) >= 0 else m.end()
                a += pos
                if best is None or a < best[0]:
                    best = (a, end)
            if best is None:
                break
            a, end = best
            m2 = end.search(line[a:])
            if m2 is None:
                open_at = a
                st.ml_end = end
                break
            p = a + (m2.start(1) if _ngroups(end) and m2.start(1) >= 0 else m2.start())
            if p > a:
                spans.append((a, p))
            pos = max(p, a + 1, a + m2.end())
        if open_at is not None:
            head_spans = [(x, min(y, open_at)) for x, y in spans if x < open_at]
            if open_at >= len(line):
                out.append(apply_spans(line, head_spans))
                st.ml_head = None
            else:
                st.ml_head = apply_spans(line[:open_at], head_spans)
            st.ml_open = True
            st.ml_raw = line[:open_at] if self.blocks is not None and structural else None
            return
        masked = apply_spans(line, spans)
        out.append(masked)
        if self.blocks is not None and structural:
            self._quote_scan(st, line, spans, eol_hit)

    def _ml_continue(self, st: _State, line: str, out: list[str]) -> None:
        m = st.ml_end.search(line)
        if m is None:
            return
        p = m.start(1) if _ngroups(st.ml_end) and m.start(1) >= 0 else m.start()
        rest = line[p:]
        rest_masked = apply_spans(rest, rule_spans(rest, self.line_rules))
        if st.ml_head is not None:
            out.append(st.ml_head + MASK + rest_masked)
        elif not line[:p].strip():
            out.append(MASK)
            if line.strip():
                out.append(line[:p] + rest_masked)
        else:
            out.append(MASK + rest_masked)
        raw = st.ml_raw
        st.ml_open = False
        st.ml_head = None
        st.ml_end = None
        st.ml_raw = None
        if raw is not None:
            # the opening quote of a quoted multi-line value is on the start line, its closing
            # quote on this one: scan both parts as one line for the string state
            self._quote_scan(st, raw + rest, [], False)

    # -------------------------------------------------------------- blocks
    def _blocks_pre(self, st: _State, line: str) -> tuple[bool, tuple[int, int] | None]:
        """Update the block stack from `line`. Returns (structural, continuation span): a line
        that continues an open quoted string is not structure; when the string was opened by a
        secret its text up to the closing quote is a secret too."""
        b = self.blocks
        assert b is not None
        if st.in_string and b.quote:
            qs = _unescaped_quotes(line, b.quote)
            close = qs[0] if qs else None
            span = None
            if st.string_secret:
                span = (0, close if close is not None else len(line))
            if close is not None:
                st.in_string = False
                st.string_secret = False
                after = qs[1:]
                if len(after) % 2 == 1:  # a new string opens after the close
                    st.in_string = True
                    st.string_secret = False
            return False, span
        if st.lost:
            return True, None
        if b.style == "section":
            m = self.b_open.search(line)
            if m is not None and m.start() == 0:
                st.stack = [" ".join(m.group(1).split())]
            return True, None
        if self.b_close is not None and self.b_close.search(line) is not None:
            if st.stack:
                st.stack.pop()
            else:
                st.lost = True
                st.notes.add(NOTE_UNBALANCED)
            return True, None
        m = self.b_open.search(line)
        if m is not None:
            st.stack.append(" ".join(m.group(1).split()))
        return True, None

    def _quote_scan(
        self, st: _State, text: str, spans: Sequence[tuple[int, int]], eol_hit: bool
    ) -> None:
        b = self.blocks
        if b is None or not b.quote or st.in_string:
            return
        n = len(text)
        # a quote inside a masked value that ends before the end of the line belongs to that
        # value (e.g. the tail 1.8.0 left after an escaped quote): not string structure
        closed = [(a, y) for a, y in spans if y < n]
        qs = [q for q in _unescaped_quotes(text, b.quote) if not any(a <= q < y for a, y in closed)]
        if len(qs) % 2 == 0:
            return
        q = qs[-1]
        st.in_string = True
        st.string_secret = (
            eol_hit
            or any(a <= q + 1 <= y and y > a for a, y in spans)
            or any(y >= n and a <= q + 1 for a, y in spans)
        )

    # -------------------------------------------------------------- structure
    def _tree(self, st: _State, line: str) -> list[tuple[int, int]]:
        if not line.strip():
            return []
        stripped = line.lstrip(" \t")
        ind = line[: len(line) - len(stripped)]
        if "\t" in ind and " " in ind:
            st.notes.add(NOTE_INDENT)
        kind = "t" if "\t" in ind else ("s" if ind else "")
        col = len(ind.expandtabs(8))
        n0 = len(ind)
        if st.deeper is not None:
            if col > st.deeper:
                return [(n0, len(line))]
            st.deeper = None
        flagged = next((e for e in reversed(st.tree) if e.keys), None)
        if (
            flagged is not None
            and kind
            and flagged.kind
            and (kind != flagged.kind or ("\t" in ind and " " in ind))
        ):
            st.notes.add(NOTE_INDENT)
            return [(n0, len(line))]
        # YAML sequence markers
        k = stripped
        kstart = n0
        while k.startswith("- ") or k.startswith("-\t") or k == "-":
            nk = k[1:].lstrip(" \t")
            kstart += len(k) - len(nk)
            k = nk
        kcol = col + (kstart - n0)
        # leave the blocks this line is not inside
        while st.tree and st.tree[-1].col >= col:
            top = st.tree[-1]
            if top.keys and not top.seen_child and col == top.col and stripped.startswith("-"):
                break  # YAML block sequence at the indentation of its key
            st.tree.pop()
        parent = st.tree[-1] if st.tree else None
        spans: list[tuple[int, int]] = []
        parsed = split_key(k)
        if parent is not None and parent.keys and k not in CLOSERS:
            parent.seen_child = True
            if parsed is not None:
                a, b, _name, _rest = parsed
                spans.append((kstart + a, kstart + b))
            else:
                body = k[:-1] if k.endswith(",") else k
                spans.append((kstart, kstart + len(body.rstrip())))
        if parsed is None:
            spans.extend(self._inline(st, line, kstart))
            return spans
        a, b, name, rest = parsed
        rest_start = kstart + len(k) - len(rest)
        r = rest.strip()
        base = _base_name(name)
        child_secret = parent is not None and parent.keys
        if not child_secret and base in self.keys_under:
            if name != base:  # SNMP_COMMUNITY|<community>
                sep = kstart + a + len(base) + 1
                spans.append((sep, kstart + b))
            if r in EMPTY_VALUES:
                return spans
            if r in ("", "{", "["):
                st.tree.append(_Entry(kcol, base, True, kind))
                return spans
            spans.append((rest_start + (len(rest) - len(rest.lstrip())), len(line)))
            if r[0] in "{[":
                st.notes.add(NOTE_INLINE)
            return spans
        if not child_secret and self._is_value_key(st, base):
            if r in EMPTY_VALUES:
                return spans
            if r in ("", "{", "[") or BLOCK_SCALAR.match(r):
                st.deeper = kcol
                return spans
            if r[0] in "{[":
                spans.append((rest_start + (len(rest) - len(rest.lstrip())), len(line)))
                return spans
            sp = _scalar_span(rest_start, rest)
            if sp is not None:
                spans.append(sp)
            return spans
        if r in ("", "{", "["):
            st.tree.append(_Entry(kcol, "" if child_secret else base, False, kind))
            return spans
        if r[0] in "{[":
            spans.extend(self._inline(st, line, rest_start))
        return spans

    def _is_value_key(self, st: _State, base: str) -> bool:
        for keys, under in self.values:
            if base in keys:
                if not under or any(e.name in under for e in st.tree):
                    return True
        return False

    def _inline(self, st: _State, line: str, start: int) -> list[tuple[int, int]]:
        """Flow / compact content: a secret parent anywhere in it masks the rest of the line;
        secret value keys mask their value (whatever their parent: fail closed)."""
        seg = line[start:]
        spans: list[tuple[int, int]] = []
        if self.inline_keys is not None:
            m = self.inline_keys.search(seg)
            if m is not None:
                spans.append((start + m.end(), len(line)))
                st.notes.add(NOTE_INLINE)
        if self.inline_values is not None:
            for m in self.inline_values.finditer(seg):
                a, b = m.span(1)
                if b > a:
                    spans.append((start + a, start + b))
        return spans


def _re2(pattern: str) -> Any:
    rx = compile_re2(pattern)
    if rx is None:
        raise ValueError(f"not an RE2 pattern: {pattern!r}")
    return rx
