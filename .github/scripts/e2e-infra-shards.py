#!/usr/bin/env python3
"""The shard plan of the infrastructure line's E2E specs in CI (tests/e2e/specs/iNN-*.spec.ts;
.github/workflows/ci.yml jobs e2e-infra-plan / e2e-infra-shards / e2e-infra): which spec files run
together in one `tests/e2e/run.sh` process, and the per-shard duration report.

  e2e-infra-shards.py list N        the spec files of shard N (relative to tests/e2e, one per line)
  e2e-infra-shards.py matrix        the shard numbers as a JSON list (the workflow's matrix)
  e2e-infra-shards.py show          every shard with its specs and estimated minutes
  e2e-infra-shards.py check         every i-spec in exactly one shard, no shard empty, no spec path
                                    that, as Playwright's regex filter, also selects another spec
  e2e-infra-shards.py stamp FILE    copy stdin to stdout, and to FILE with a UTC timestamp per line
  e2e-infra-shards.py report N LOG OUT
                                    from a stamped run.sh log of shard N: OUT/durations-N.txt (the
                                    format of e2e-infra-durations.txt) and OUT/report-N.md
  e2e-infra-shards.py merge DIR     the combined report of every shard (markdown on stdout) and
                                    DIR/e2e-infra-durations.txt, a refreshed durations file

Reproduce one shard locally (one run.sh per box: fixed 127.0.0.x lab addresses):
  tests/e2e/run.sh $(python3 .github/scripts/e2e-infra-shards.py list 2) --trace off

How the plan is made (computed, not hand-kept): the specs keep their serial order (the order the
unsharded job ran them in) and are cut into CONTIGUOUS ranges, so every shard is a slice of the
serial run that passed. Each spec weighs its measured wall time in e2e-infra-durations.txt
(seconds; a spec not listed there, i.e. new, weighs the median of the listed ones). The number of
shards is ceil(total / TARGET_MINUTES), so new specs add shards instead of growing one job past its
timeout; the ranges minimise the longest shard (linear partition). Same specs + same durations
file = same plan on every runner. Every shard is one run.sh on its own runner: own database, own
data directory, own simulators and lab; the specs create their own fixtures (lib/helpers.ts
ensureSetup, uid() names), so a slice does not depend on the specs before it.

Refreshing the durations: every shard uploads e2e-infra-durations-<N> and the aggregator a merged
e2e-infra-durations.txt (artifact e2e-infra-durations); copy it over the committed file.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import statistics
import sys
from pathlib import Path

# Playwright wall time per shard the plan aims at (minutes). Not a cap on the suite: the shard count
# grows with it. Setup of a shard (checkout, installs, simulators) comes on top, ~3-5 min.
TARGET_MINUTES = 15

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SPECS = ROOT / "tests" / "e2e" / "specs"
DURATIONS = HERE / "e2e-infra-durations.txt"
SPEC_RE = re.compile(r"^i(\d+)-.+\.spec\.ts$")
# a Playwright list-reporter line: "  ✓   12 [chromium] › specs/i03-dash-edit.spec.ts:40:5 › …"
LINE_RE = re.compile(r"\[chromium\] › (specs/[^:\s]+\.spec\.ts):")
RUNNING_RE = re.compile(r"Running \d+ tests? using \d+ worker")


def specs() -> list[str]:
    """`specs/iNN-….spec.ts` paths (relative to tests/e2e) in serial order: number, then name."""
    out = []
    for f in SPECS.iterdir():
        m = SPEC_RE.match(f.name)
        if m and f.is_file():
            out.append((int(m.group(1)), f.name))
    return [f"specs/{name}" for _, name in sorted(out)]


def durations() -> dict[str, float]:
    d: dict[str, float] = {}
    if DURATIONS.exists():
        for line in DURATIONS.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                secs, path = line.split(None, 1)
                d[path] = float(secs)
    return d


def weights(files: list[str]) -> tuple[list[float], list[str]]:
    d = durations()
    known = [d[f] for f in files if f in d]
    median = statistics.median(known) if known else 60.0
    return [d.get(f, median) for f in files], [f for f in files if f not in d]


def partition(w: list[float], k: int) -> list[int]:
    """Start indices of k contiguous, non-empty parts of w minimising the largest part sum."""
    n = len(w)
    pre = [0.0]
    for x in w:
        pre.append(pre[-1] + x)
    inf = float("inf")
    # best[j][i]: the smallest possible maximum when the first i items form j parts
    best = [[inf] * (n + 1) for _ in range(k + 1)]
    cut = [[0] * (n + 1) for _ in range(k + 1)]
    best[0][0] = 0.0
    for j in range(1, k + 1):
        for i in range(j, n + 1):
            for m in range(j - 1, i):
                v = max(best[j - 1][m], pre[i] - pre[m])
                if v < best[j][i]:  # strict: the earliest cut wins ties (deterministic)
                    best[j][i], cut[j][i] = v, m
    starts, i = [], n
    for j in range(k, 0, -1):
        i = cut[j][i]
        starts.append(i)
    return starts[::-1]


def plan() -> tuple[list[list[str]], list[float], list[str]]:
    files = specs()
    if not files:
        return [], [], []
    w, unmeasured = weights(files)
    k = max(1, min(len(files), math.ceil(sum(w) / (TARGET_MINUTES * 60))))
    starts = partition(w, k) + [len(files)]
    shards = [files[starts[j] : starts[j + 1]] for j in range(k)]
    secs = [sum(w[starts[j] : starts[j + 1]]) for j in range(k)]
    return shards, secs, unmeasured


def stamp(out_file: str) -> int:
    with open(out_file, "a", encoding="utf-8") as log:
        for line in iter(sys.stdin.readline, ""):
            sys.stdout.write(line)
            sys.stdout.flush()
            now = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            log.write(f"{now} {line}")
            log.flush()
    return 0


def measure(log_path: str) -> tuple[list[tuple[str, float]], float | None]:
    """[(spec, wall seconds)] in run order, and the Playwright wall time of the whole shard.
    A spec's time runs from the previous spec's last line (or Playwright's "Running" line) to its
    own last line, so beforeAll / simulator start-up count; a spec cut off by a failure or the job
    timeout counts up to its last line."""
    start = None
    first_seen: list[str] = []
    last: dict[str, dt.datetime] = {}
    for raw in Path(log_path).read_text(encoding="utf-8", errors="replace").splitlines():
        ts, _, text = raw.partition(" ")
        try:
            t = dt.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ")
        except ValueError:
            continue
        if start is None and RUNNING_RE.search(text):
            start = t
        m = LINE_RE.search(text)
        if m and start is not None:
            f = m.group(1)
            if f not in last:
                first_seen.append(f)
            last[f] = t
    out, prev = [], start
    for f in first_seen:
        out.append((f, (last[f] - prev).total_seconds()))
        prev = last[f]
    total = (prev - start).total_seconds() if start and first_seen else None
    return out, total


def report(shard: int, log_path: str, out_dir: str) -> int:
    shards, secs, _ = plan()
    planned = shards[shard - 1] if 0 < shard <= len(shards) else []
    est = dict(zip(specs(), weights(specs())[0], strict=True))
    measured, total = measure(log_path)
    got = dict(measured)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"durations-{shard}.txt").write_text(
        "".join(f"{s:.1f} {f}\n" for f, s in measured), encoding="utf-8"
    )
    lines = [
        f"### e2e infra shard {shard}/{len(shards)}",
        "",
        f"Playwright wall time: **{(total or 0) / 60:.1f} min** "
        f"(plan estimate {(secs[shard - 1] if planned else 0) / 60:.1f} min)",
        "",
        "| spec | measured s | estimate s |",
        "|---|---:|---:|",
    ]
    for f in planned:
        m = f"{got[f]:.1f}" if f in got else "not run"
        lines.append(f"| `{f.removeprefix('specs/')}` | {m} | {est.get(f, 0):.0f} |")
    (out / f"report-{shard}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


def merge(dir_path: str) -> int:
    d = Path(dir_path)
    shards, secs, _ = plan()
    measured: dict[str, float] = {}
    for f in sorted(d.rglob("durations-*.txt")):
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                s, path = line.split(None, 1)
                measured[path] = float(s)
    rows = [
        "## e2e infra: duration per shard",
        "",
        "| shard | specs | measured min | estimate min |",
        "|---:|---:|---:|---:|",
    ]
    totals = []
    for i, files in enumerate(shards, 1):
        got = [measured[f] for f in files if f in measured]
        tot = sum(got) if len(got) == len(files) else None
        totals.append(tot)
        part = f"incomplete ({len(got)}/{len(files)} specs)"
        shown = f"{tot / 60:.1f}" if tot is not None else part
        rows.append(f"| {i} | {len(files)} | {shown} | {secs[i - 1] / 60:.1f} |")
    done = [t for t in totals if t is not None]
    if len(done) == len(shards) and done:
        spread = max(done) / max(min(done), 1)
        rows += ["", f"Longest / shortest shard: {spread:.2f}."]
        if max(done) > TARGET_MINUTES * 60 * 1.25 or spread > 1.6:
            rows.append(
                "**Rebalance suggested:** commit the merged `e2e-infra-durations.txt` "
                "(artifact e2e-infra-durations) over `.github/scripts/e2e-infra-durations.txt`."
            )
    header = (
        "# Wall seconds per infrastructure E2E spec in CI (Playwright list-reporter timestamps of\n"
        "# the e2e-infra shards): the weights of .github/scripts/e2e-infra-shards.py\n"
        "# (balance only). Regenerate: e2e-infra-shards.py merge <the e2e-infra-durations-*\n"
        "# artifacts of a green run>\n"
    )
    old = durations()
    body = "".join(
        f"{measured.get(f, old.get(f, 0)):.1f} {f}\n" for f in specs() if f in measured or f in old
    )
    (d / "e2e-infra-durations.txt").write_text(header + body, encoding="utf-8")
    print("\n".join(rows))
    return 0


def warn_stale() -> None:
    """Visible warning for durations lines whose spec is gone (renamed / deleted). They weigh
    nothing in the plan (only existing specs are weighed; the median is for new specs) and the
    aggregator's refreshed file drops them; not a failure."""
    existing = set(specs())
    stale = sorted(f for f in durations() if f not in existing)
    if stale:
        print(
            f"::warning::durations file lists {len(stale)} specs not in the repo "
            f"(drop them from {DURATIONS.name}): {' '.join(stale)}"
        )


def check() -> int:
    files = specs()
    shards, _, unmeasured = plan()
    seen = [f for s in shards for f in s]
    if any(not s for s in shards):
        print("::error::an e2e infra shard is empty")
        return 1
    if sorted(seen) != sorted(files) or len(seen) != len(set(seen)):
        print(f"::error::the shards cover {len(set(seen))} of {len(files)} i-specs (or twice)")
        return 1
    # run.sh hands the paths to Playwright as regex filters: a path must select its own spec only
    every = [f"tests/e2e/specs/{p.name}" for p in sorted(SPECS.glob("*.spec.ts"))]
    for f in files:
        hits = [p for p in every if re.search(f, p)]
        if len(hits) != 1:
            print(f"::error::{f} as a Playwright filter selects {len(hits)} spec files: {hits}")
            return 1
    print(f"all {len(files)} i-specs are in exactly one of {len(shards)} shards")
    warn_stale()
    if unmeasured:
        print(f"note: {len(unmeasured)} unmeasured (weighed as the median): {' '.join(unmeasured)}")
    return 0


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "list":
        shards, _, _ = plan()
        n = int(argv[2])
        if not 0 < n <= len(shards):
            print(f"no shard {n} (1..{len(shards)})", file=sys.stderr)
            return 2
        print("\n".join(shards[n - 1]))
        return 0
    if cmd == "matrix":
        print(json.dumps(list(range(1, len(plan()[0]) + 1))))
        return 0
    if cmd == "show":
        warn_stale()
        shards, secs, _ = plan()
        for i, (s, t) in enumerate(zip(shards, secs, strict=True), 1):
            print(f"shard {i}/{len(shards)}: {len(s)} specs, ~{t / 60:.1f} min: {s[0]} .. {s[-1]}")
        return 0
    if cmd == "check":
        return check()
    if cmd == "stamp" and len(argv) == 3:
        return stamp(argv[2])
    if cmd == "report" and len(argv) == 5:
        return report(int(argv[2]), argv[3], argv[4])
    if cmd == "merge" and len(argv) == 3:
        return merge(argv[2])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(main(sys.argv))
