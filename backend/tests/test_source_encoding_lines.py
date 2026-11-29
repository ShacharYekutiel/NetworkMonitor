"""[1.7.0] No backend source file may look like it carries a PEP 263 encoding declaration unless
it really does: CodeQL's Python extractor applies the `coding[:=]` pattern to the first two
lines without checking for a comment and skipped trap_decode.py, whose docstring read
"Trap decoding: v1 / v2c"."""

from __future__ import annotations

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
LOOKALIKE = re.compile(r"coding[:=]\s*[-\w.]+")
REAL = re.compile(r"^[ \t\f]*#.*?coding[:=][ \t]*[-\w.]+")  # PEP 263
SKIP = {".venv", "venv", "node_modules", "__pycache__", ".git", "build", "dist"}


def _sources() -> list[Path]:
    return [p for p in BACKEND.rglob("*.py") if not SKIP.intersection(p.relative_to(BACKEND).parts)]


def test_no_encoding_declaration_lookalike() -> None:
    files = _sources()
    assert len(files) > 50  # the walk found the sources
    bad = []
    for path in files:
        with path.open(encoding="utf-8", errors="replace") as fh:
            head = [fh.readline() for _ in range(2)]
        for n, line in enumerate(head, 1):
            if LOOKALIKE.search(line) and not REAL.match(line):
                bad.append(f"{path.relative_to(BACKEND)}:{n}: {line.strip()}")
    assert not bad, "first-two-line text that reads as an encoding declaration:\n" + "\n".join(bad)
