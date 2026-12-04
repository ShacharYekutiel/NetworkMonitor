#!/usr/bin/env python3
"""The shard plan of the backend pytest suite in CI (.github/workflows/ci.yml,
docs/conventions.md "CI"): which test files of backend/tests run together in one `pytest`
process ("shard").

  backend-shards.py list N              the test files of shard N (relative to backend/)
  backend-shards.py matrix              the shard numbers as a JSON list (the workflow's matrix)
  backend-shards.py show                every shard with its files and estimated duration
  backend-shards.py check [--collected F]
        every test file is in exactly one shard, no shard is empty; with --collected (output of
        `pytest --collect-only -q`, "-" = stdin) also every file pytest collects from is in one
  backend-shards.py durations JUNIT...  rewrite backend-durations.txt from the shards' JUnit XML

Reproduce one shard locally:
  cd backend && pytest -q $(python3 ../.github/scripts/backend-shards.py list 2)

The plan is computed, not hand-kept (unlike e2e-shards.sh: pytest files are independent, every
pytest session makes its own fresh databases). The test files are backend/tests/**/test_*.py and
*_test.py, pytest's default discovery under `testpaths = ["tests"]`; `check --collected` catches
any drift between the two. Each file weighs its TimescaleDB-mode duration in
backend-durations.txt (seconds; a file not listed there, i.e. new since the last refresh, weighs
the median of the listed ones). The files are dealt out longest first, each to the shard with the
least total so far (ties: lower shard number; equal weights: path order). Same files + same
durations file = same plan, on every runner. SHARDS is the number of shards (docs/conventions.md
"CI" says when to raise it); the postgres mode uses the same plan (it runs ~0.75x as long).

Refreshing the durations: every shard uploads its JUnit XML (artifact backend-junit-<db>-<n>);
download the TimescaleDB ones of a green push run, then
  backend-shards.py durations backend-junit-timescaledb-*/*.xml
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SHARDS = 4

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent.parent / "backend"
TESTS = BACKEND / "tests"
DURATIONS = HERE / "backend-durations.txt"

# pytest's default norecursedirs (plus __pycache__)
SKIP_DIRS = {"_darcs", "build", "CVS", "dist", "node_modules", "venv", "{arch}", "__pycache__"}


def test_files() -> list[str]:
    """Paths relative to backend/ (POSIX), sorted."""
    out = []
    for root, dirs, files in os.walk(TESTS):
        dirs[:] = [
            d
            for d in dirs
            if not d.startswith(".") and d not in SKIP_DIRS and not d.endswith(".egg")
        ]
        for f in files:
            if f.endswith(".py") and (f.startswith("test_") or f.endswith("_test.py")):
                out.append(Path(root, f).relative_to(BACKEND).as_posix())
    return sorted(out)


def durations() -> dict[str, float]:
    d: dict[str, float] = {}
    if DURATIONS.exists():
        for line in DURATIONS.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                secs, path = line.split(None, 1)
                d[path] = float(secs)
    return d


def plan() -> tuple[list[list[str]], list[float], list[str]]:
    """(files per shard sorted by path, estimated seconds per shard, unmeasured files)"""
    files = test_files()
    known = durations()
    default = statistics.median(known.values()) if known else 1.0
    weight = {f: known.get(f, default) for f in files}
    shards: list[list[str]] = [[] for _ in range(SHARDS)]
    totals = [0.0] * SHARDS
    for f in sorted(files, key=lambda f: (-weight[f], f)):
        i = min(range(SHARDS), key=lambda i: (totals[i], i))
        shards[i].append(f)
        totals[i] += weight[f]
    return [sorted(s) for s in shards], totals, [f for f in files if f not in known]


def collected_files(text: str) -> set[str]:
    """File paths (relative to backend/) of the node IDs in `pytest --collect-only -q` output."""
    return {line.split("::", 1)[0].strip() for line in text.splitlines() if "::" in line}


def check(collected: str | None) -> int:
    shards, totals, unmeasured = plan()
    files = test_files()
    errors = []
    for i, (s, t) in enumerate(zip(shards, totals, strict=True), 1):
        print(f"shard {i}/{SHARDS}: {len(s):3d} test files, ~{t / 60:4.1f} min (TimescaleDB est.)")
        if not s:
            errors.append(f"backend shard {i} is empty")
    seen: dict[str, int] = {}
    for i, s in enumerate(shards, 1):
        for f in s:
            if f in seen:
                errors.append(f"{f} is in shard {seen[f]} and shard {i}")
            seen[f] = i
    missing = [f for f in files if f not in seen]
    if missing:
        errors.append("test files in no shard: " + " ".join(missing))
    if collected is not None:
        text = sys.stdin.read() if collected == "-" else Path(collected).read_text()
        got = collected_files(text)
        if not got:
            errors.append("--collected: no node IDs in the pytest output")
        outside = sorted(got - seen.keys())
        if outside:
            errors.append("pytest collects from files outside every shard: " + " ".join(outside))
        empty = sorted(seen.keys() - got)
        if empty:
            print("note: in a shard, but no test collected from: " + " ".join(empty))
        if not outside:
            print(f"pytest collects from {len(got)} files, all in exactly one shard")
    if unmeasured:
        print(
            f"note: {len(unmeasured)} files without a measured duration (weighed as the median): "
            + " ".join(unmeasured)
        )
    stale = sorted(durations().keys() - set(files))
    if stale:
        print("note: durations file lists files that no longer exist: " + " ".join(stale))
    for e in errors:
        print(f"::error::{e}")
    if errors:
        return 1
    print(f"all {len(files)} test files are in exactly one of {SHARDS} shards")
    return 0


def write_durations(junit_files: list[str]) -> int:
    files = set(test_files())
    # classname "tests.test_x" or "tests.test_x.TestClass" -> "tests/test_x.py"
    by_module = {f[:-3].replace("/", "."): f for f in files}
    secs: dict[str, float] = {}
    unknown = set()
    for jf in junit_files:
        for case in ET.parse(jf).getroot().iter("testcase"):
            cls = case.get("classname") or ""
            parts = cls.split(".")
            path = next(
                (
                    by_module[m]
                    for k in range(len(parts), 0, -1)
                    if (m := ".".join(parts[:k])) in by_module
                ),
                None,
            )
            if path is None:
                unknown.add(cls)
                continue
            secs[path] = secs.get(path, 0.0) + float(case.get("time") or 0)
    if not secs:
        print("::error::no test case of a known test file in the JUnit files")
        return 1
    for u in sorted(unknown):
        print(f"note: no test file for classname {u}")
    header = (
        "# Seconds per backend test file in TimescaleDB mode on a GitHub-hosted runner: the\n"
        "# weights of .github/scripts/backend-shards.py (balance only; a missing or stale line\n"
        "# never breaks the plan). Regenerate: backend-shards.py durations <the\n"
        "# backend-junit-timescaledb-* XML files of a green run>\n"
    )
    body = "".join(f"{secs[p]:.1f} {p}\n" for p in sorted(secs))
    DURATIONS.write_text(header + body)
    print(f"{DURATIONS}: {len(secs)} files, {sum(secs.values()) / 60:.1f} min in total")
    return 0


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "list" and len(argv) == 3:
        n = int(argv[2])
        if not 1 <= n <= SHARDS:
            print(f"no shard {n} (1..{SHARDS})", file=sys.stderr)
            return 2
        print("\n".join(plan()[0][n - 1]))
        return 0
    if cmd == "matrix" and len(argv) == 2:
        print(json.dumps(list(range(1, SHARDS + 1)), separators=(",", ":")))
        return 0
    if cmd == "show" and len(argv) == 2:
        shards, totals, _ = plan()
        for i, (s, t) in enumerate(zip(shards, totals, strict=True), 1):
            print(f"# shard {i}/{SHARDS}: {len(s)} files, ~{t / 60:.1f} min")
            print("\n".join(s))
        return 0
    if cmd == "check" and len(argv) == 2:
        return check(None)
    if cmd == "check" and len(argv) == 4 and argv[2] == "--collected":
        return check(argv[3])
    if cmd == "durations" and len(argv) >= 3:
        return write_durations(argv[2:])
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
