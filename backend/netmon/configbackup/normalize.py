"""[3] Pure config-backup helpers (architecture § 13.2.5, data-model "Normalisation vectors",
"Retention selection", `ssh_host_keys` decisions): normalisation and secret masking, hashing,
unified diff, retention selection, host-key decision."""

from __future__ import annotations

import difflib
import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from netmon.configbackup import masking

MASK = masking.MASK
DIFF_CONTEXT = 3
DIFF_MAX_LINES = 20000
ANSI_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"  # CSI
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC
    r"|\x1b[()*+][0-9A-Za-z]"  # charset selection
    r"|\x1b[@-Z\\-_=>78]"  # other two-byte sequences
)
OVERSTRIKE_RE = re.compile(r"[^\x08\n]\x08")
CRLF_RE = re.compile(r"\r+\n")
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass(frozen=True)
class NormalizedConfig:
    text: str
    sha256: str
    lines: int
    size_bytes: int
    # [1.8.1] fixed texts (never content) when the masking had to fail closed somewhere
    notes: tuple[str, ...] = ()


def clean_terminal(raw: str, strip_ansi: bool = True) -> str:
    """CRLF/CR -> LF, ANSI escapes and backspace overstrikes removed, other control
    characters dropped (tabs kept)."""
    s = CRLF_RE.sub("\n", raw)
    if strip_ansi:
        s = ANSI_RE.sub("", s)
    while True:
        s2 = OVERSTRIKE_RE.sub("", s)
        if s2 == s:
            break
        s = s2
    s = s.replace("\r", "\n")
    return CTRL_RE.sub("", s)


def mask_line(line: str, patterns: list[Any]) -> str:
    """Replace every participating capture group of every match of every pattern with
    `<secret removed>`.

    Every pattern is matched against the ORIGINAL line and the union of the (non-empty) spans
    is replaced once. Matching the original (not the progressively masked) line keeps the
    rules independent of their order; a capture that touches an existing placeholder takes the
    whole placeholder, so masked text masks to itself (`secret (\\S+)` on
    `... <secret removed>`); a line may carry several secrets (SNMPv3 auth + priv keys), each
    found by `finditer`."""
    return masking.apply_spans(line, masking.rule_spans(line, patterns))


def _strip_echo(lines: list[str], command: str, prompt: re.Pattern[str] | None) -> list[str]:
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i < len(lines):
        first = lines[i].rstrip()
        if first.strip() == command:
            return lines[i + 1 :]
        if first.endswith(command):
            head = first[: -len(command)].rstrip()
            if not head or (prompt is not None and prompt.search(head)):
                return lines[i + 1 :]
    return lines[i:]


def _strip_prompt(lines: list[str], prompt: re.Pattern[str] | None) -> list[str]:
    j = len(lines)
    while j > 0 and not lines[j - 1].strip():
        j -= 1
    if j > 0 and prompt is not None and prompt.search(lines[j - 1].rstrip()):
        return lines[: j - 1]
    return lines[:j]


def normalize_output(
    raw: str,
    command: str,
    *,
    prompt: str | None = None,
    ignore_lines: list[str] | tuple[str, ...] = (),
    secrets: list[str] | tuple[str, ...] = (),
    mask: bool = True,
    strip_ansi: bool = True,
    masker: masking.Masker | None = None,
) -> list[str]:
    """One command's output -> cleaned lines (echo, trailing prompt and ignored lines removed,
    trailing white space stripped, secrets masked when `mask`)."""
    return normalize_output_ex(
        raw,
        command,
        prompt=prompt,
        ignore_lines=ignore_lines,
        secrets=secrets,
        mask=mask,
        strip_ansi=strip_ansi,
        masker=masker,
    )[0]


def normalize_output_ex(
    raw: str,
    command: str,
    *,
    prompt: str | None = None,
    ignore_lines: list[str] | tuple[str, ...] = (),
    secrets: list[str] | tuple[str, ...] = (),
    mask: bool = True,
    strip_ansi: bool = True,
    masker: masking.Masker | None = None,
) -> tuple[list[str], tuple[str, ...]]:
    """As `normalize_output`, plus the masking notes ([1.8.1] context-aware masking: line,
    block, multi-line and structure rules of the driver, see `masking`)."""
    prx = re.compile(prompt) if prompt else None
    ign = [re.compile(p) for p in ignore_lines]
    lines = clean_terminal(raw, strip_ansi).split("\n")
    lines = _strip_echo(lines, command, prx)
    lines = _strip_prompt(lines, prx)
    out = [line.rstrip() for line in lines]
    out = [line for line in out if not any(rx.match(line) for rx in ign)]
    notes: tuple[str, ...] = ()
    if mask:
        m = masker if masker is not None else masking.Masker(secrets)
        out, notes = m.mask(out)
    return _trim(out), notes


def _trim(out: list[str]) -> list[str]:
    a, b = 0, len(out)
    while a < b and not out[a]:
        a += 1
    while b > a and not out[b - 1]:
        b -= 1
    return out[a:b]


def _masker(driver: Any) -> masking.Masker:
    get = getattr(driver, "masker", None)
    if callable(get):
        return get()
    return masking.Masker(getattr(driver, "secrets", ()))


def normalize(
    outputs: list[tuple[str, str]],
    driver: Any,
    mask: bool = True,
) -> NormalizedConfig:
    """`outputs`: (command, raw output) per backup command. With more than one command the
    outputs are joined with a header line `# ==== <command> ====`."""
    parts: list[str] = []
    notes: set[str] = set()
    multi = len(outputs) > 1
    m = _masker(driver) if mask else None
    for command, raw in outputs:
        lines, n = normalize_output_ex(
            raw,
            command,
            prompt=getattr(driver, "prompt", None),
            ignore_lines=getattr(driver, "ignore_lines", ()),
            mask=mask,
            strip_ansi=getattr(driver, "strip_ansi", True),
            masker=m,
        )
        notes.update(n)
        if multi:
            parts.append(f"# ==== {command} ====")
        parts.extend(lines)
    text = "\n".join(parts) + "\n" if parts else ""
    return finish(text, tuple(sorted(notes)))


def remask(text: str, driver: Any) -> NormalizedConfig:
    """[1.8.1] Re-mask stored (already normalised and masked) content with the driver's current
    rules: the output of `normalize(outputs, driver)` for the same device output, as long as
    the current rules mask at least what the rules of the stored version masked. Idempotent.
    Several commands: split at the `# ==== <command> ====` headers `normalize` wrote."""
    cmds: set[str] = set()
    several = len(getattr(driver, "commands", ())) > 1
    for c in getattr(driver, "commands", ()):
        cmds.add(getattr(c, "command", c))
        fb = getattr(c, "fallback", None)
        if fb:
            cmds.add(fb)
    headers = {f"# ==== {c} ====" for c in cmds}
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    m = _masker(driver)
    out: list[str] = []
    notes: set[str] = set()
    chunk: list[str] = []

    def flush() -> None:
        masked, n = m.mask(chunk)
        notes.update(n)
        out.extend(_trim(masked))
        chunk.clear()

    for line in lines:
        if several and line in headers:
            flush()
            out.append(line)
            continue
        chunk.append(line)
    flush()
    new = "\n".join(out) + "\n" if out else ""
    return finish(new, tuple(sorted(notes)))


def finish(text: str, notes: tuple[str, ...] = ()) -> NormalizedConfig:
    data = text.encode("utf-8")
    return NormalizedConfig(
        text=text,
        sha256=hashlib.sha256(data).hexdigest(),
        lines=text.count("\n"),
        size_bytes=len(data),
        notes=notes,
    )


def diff(
    old: str,
    new: str,
    *,
    from_name: str = "a",
    to_name: str = "b",
    context: int = DIFF_CONTEXT,
    max_lines: int = DIFF_MAX_LINES,
) -> tuple[str, int, int, bool]:
    """Unified diff -> (text, added, removed, truncated). Counts cover the whole diff; the
    text is capped at `max_lines` lines."""
    lines = list(
        difflib.unified_diff(
            old.splitlines(),
            new.splitlines(),
            fromfile=from_name,
            tofile=to_name,
            n=context,
            lineterm="",
        )
    )
    added = sum(1 for x in lines if x.startswith("+") and not x.startswith("+++"))
    removed = sum(1 for x in lines if x.startswith("-") and not x.startswith("---"))
    truncated = len(lines) > max_lines
    if truncated:
        lines = lines[:max_lines]
    return ("\n".join(lines) + ("\n" if lines else "")), added, removed, truncated


def line_changes(old: str, new: str) -> tuple[int, int]:
    """(added, removed) lines of `new` vs `old`."""
    added = removed = 0
    sm = difflib.SequenceMatcher(None, old.splitlines(), new.splitlines(), autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "delete"):
            removed += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return added, removed


def select_expired(
    versions: list[tuple[int, datetime]],
    now: datetime,
    max_versions: int,
    retention_days: int,
    min_versions: int,
) -> list[int]:
    """`versions`: (id, collected_at) of one device. Newest first; keep index 0 and indexes
    < min_versions; of the rest delete index >= max_versions or older than retention_days."""
    ordered = sorted(versions, key=lambda v: (v[1], v[0]), reverse=True)
    cutoff = now - timedelta(days=retention_days)
    out = []
    for i, (vid, at) in enumerate(ordered):
        if i == 0 or i < min_versions:
            continue
        if i >= max_versions or at < cutoff:
            out.append(vid)
    return out


def host_key_decision(row: Any, presented_fingerprint: str) -> str:
    """`pin` (no row) | `accept` (pinned, same key) | `reject_changed`."""
    if row is None:
        return "pin"
    state = row["state"] if isinstance(row, dict) else row.state
    fp = row["fingerprint"] if isinstance(row, dict) else row.fingerprint
    if state == "pinned" and fp == presented_fingerprint:
        return "accept"
    return "reject_changed"
