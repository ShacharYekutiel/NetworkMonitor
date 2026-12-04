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
                                    measured specs only), OUT/meta-N.json (Playwright's counts,
                                    green or not, unmeasured specs and why), OUT/report-N.md
  e2e-infra-shards.py merge DIR     the combined report of every shard (markdown on stdout) and,
                                    only for a GREEN run, DIR/e2e-infra-durations.txt (refreshed)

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

Refreshing the durations: regenerate from a GREEN run only. Every shard uploads
e2e-infra-durations-<N>; the aggregator merges them into e2e-infra-durations.txt (artifact
e2e-infra-durations) only when every shard passed: a failed spec's time is its timeout and a
not-run spec's is zero. Specs whose tests were all skipped (e.g. i15-i17 without vcsim) or did not
run are "unmeasured" and keep their committed value (or the median). CI never commits the file:
copy it over the committed one in a reviewed commit.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import statistics
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Playwright wall time per shard the plan aims at (minutes). Not a cap on the suite: the shard count
# grows with it. Setup of a shard (checkout, installs, simulators) comes on top, ~3-5 min.
TARGET_MINUTES = 15

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SPECS = ROOT / "tests" / "e2e" / "specs"
DURATIONS = HERE / "e2e-infra-durations.txt"
SPEC_RE = re.compile(r"^i(\d+)-.+\.spec\.ts$")
# a Playwright list-reporter RESULT line, e.g.
#   "  ✓  12 [chromium] › specs/i03-dash-edit.spec.ts:40:5 › …"
# (✓ passed, ✘ failed, - skipped or did not run, ° flaky); the failure details and the final list
# ("  2) [chromium] › specs/…", "    [chromium] › specs/…") do not match
RESULT_RE = re.compile(
    r"^\s*(✓|✔|✘|×|-|°)\s+\d+\s+\[chromium\] › (specs/[^:\s]+\.spec\.ts):\d+:\d+ ›"
)
PASS_MARKS, FAIL_MARKS = {"✓", "✔", "°"}, {"✘", "×"}
# Playwright's final counts: "  2 failed", "  12 did not run", "  83 passed (15.6m)"
SUMMARY_RE = re.compile(r"^\s*(\d+) (passed|failed|flaky|skipped|did not run|interrupted)\b")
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


@dataclass
class SpecRun:
    """One spec in one shard's log: its list-reporter result lines and the wall time they span."""

    passed: int = 0
    failed: int = 0
    skipped: int = 0  # "-": skipped by the spec, or "did not run" after a failure
    seconds: float = 0.0
    bad_timing: bool = False

    def unmeasured_reason(self) -> str | None:
        """None when the wall time is a usable weight, else why it is not."""
        if self.failed:
            return "failed tests"
        if not self.passed:
            return "all tests skipped / did not run"
        if self.bad_timing or self.seconds <= 0:
            return "impossible timing"
        return None


@dataclass
class ShardRun:
    specs: dict[str, SpecRun] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)
    wall: float | None = None  # Playwright wall time: "Running …" to the last result line
    summary: dict[str, int] = field(default_factory=dict)  # Playwright's final counts
    complete: bool = False  # the final summary was printed (run not killed)


def _ts(raw: str) -> tuple[dt.datetime | None, str]:
    ts, _, text = raw.partition(" ")
    try:
        return dt.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S.%fZ"), text
    except ValueError:
        return None, raw


def measure(log_path: str) -> ShardRun:
    """Attribute the stamped log's time to specs. Only list-reporter RESULT lines count (a status
    mark, the test number, `[chromium] › specs/…`); the failure details and the summary after the
    run also name specs and are ignored (counted, they gave i36 a negative time after i35 failed).
    Each result line's time since the previous result line (or the "Running" line) belongs to its
    spec, so a spec's beforeAll / simulator start-up count, and out-of-order or re-printed lines
    can never make a time negative. A spec is a usable weight only if it passed tests and failed
    none."""
    run = ShardRun()
    prev: dt.datetime | None = None
    for raw in Path(log_path).read_text(encoding="utf-8", errors="replace").splitlines():
        t, text = _ts(raw)
        if t is None:
            continue
        if prev is None:
            if RUNNING_RE.search(text):
                prev = start = t
            continue
        m = SUMMARY_RE.match(text)
        if m:
            run.summary[m.group(2)] = int(m.group(1))
            run.complete = True
            continue
        if run.complete:
            continue  # failure details after the summary
        m = RESULT_RE.match(text)
        if not m:
            continue
        mark, spec = m.group(1), m.group(2)
        s = run.specs.get(spec)
        if s is None:
            s = run.specs[spec] = SpecRun()
            run.order.append(spec)
        delta = (t - prev).total_seconds()
        if delta < 0:
            s.bad_timing = True
        else:
            s.seconds += delta
            prev = t
        if mark in PASS_MARKS:
            s.passed += 1
        elif mark in FAIL_MARKS:
            s.failed += 1
        else:
            s.skipped += 1
    if prev is not None and run.order:
        run.wall = (prev - start).total_seconds()
    return run


def run_is_green(run: ShardRun) -> tuple[bool, str]:
    if not run.complete:
        return False, "no Playwright summary (run killed or crashed)"
    bad = {k: v for k, v in run.summary.items() if k in ("failed", "interrupted", "did not run")}
    if any(bad.values()):
        return False, ", ".join(f"{v} {k}" for k, v in bad.items() if v)
    return True, ""


def report(shard: int, log_path: str, out_dir: str) -> int:
    shards, secs, _ = plan()
    planned = shards[shard - 1] if 0 < shard <= len(shards) else []
    est = dict(zip(specs(), weights(specs())[0], strict=True))
    run = measure(log_path)
    green, why = run_is_green(run)
    unmeasured: dict[str, str] = {}
    for f in planned:
        s = run.specs.get(f)
        reason = s.unmeasured_reason() if s else "not in the log"
        if reason:
            unmeasured[f] = reason
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"durations-{shard}.txt").write_text(
        "".join(
            f"{run.specs[f].seconds:.1f} {f}\n"
            for f in run.order
            if f in planned and f not in unmeasured
        ),
        encoding="utf-8",
    )
    meta = {
        "shard": shard,
        "planned": planned,
        "wall_seconds": run.wall,
        "complete": run.complete,
        "summary": run.summary,
        "green": green,
        "not_green_because": why,
        "unmeasured": unmeasured,
        # what the shard's "Fetch vcsim" step got (fetch.sh's vcsim.origin, via VCSIM_ORIGIN):
        # "release <asset> sha256=…", "build <tag> <toolchain>" (download failed), or None (no
        # spec of this shard needs vcsim)
        "vcsim_origin": os.environ.get("VCSIM_ORIGIN") or None,
    }
    (out / f"meta-{shard}.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    wall = f"{run.wall / 60:.1f} min" if run.wall is not None else "not measured"
    lines = [
        f"### e2e infra shard {shard}/{len(shards)}",
        "",
        *([vcsim_fallback_line(shard, meta["vcsim_origin"]), ""] if vcsim_fallback(meta) else []),
        f"Playwright wall time: **{wall}** "
        f"(plan estimate {(secs[shard - 1] if planned else 0) / 60:.1f} min)"
        + ("" if green else f" — **not a green run: {why}**"),
        "",
        "| spec | measured s | estimate s |",
        "|---|---:|---:|",
    ]
    for f in planned:
        m = f"unmeasured: {unmeasured[f]}" if f in unmeasured else f"{run.specs[f].seconds:.1f}"
        lines.append(f"| `{f.removeprefix('specs/')}` | {m} | {est.get(f, 0):.0f} |")
    (out / f"report-{shard}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


def vcsim_fallback(meta: dict) -> bool:
    """The shard needed vcsim and fetch.sh did not get the verified release tarball."""
    origin = meta.get("vcsim_origin")
    return bool(origin) and not str(origin).startswith("release")


def vcsim_fallback_line(shard: int, origin: str) -> str:
    return (
        f"⚠ vcsim built from the module proxy in shard {shard} (release download failed): "
        f"`{origin}`"
    )


def merge(dir_path: str) -> int:
    """Combined report (markdown on stdout) and, ONLY when every planned shard reported a green run,
    DIR/e2e-infra-durations.txt: measured specs get their new time, unmeasured ones (skipped, not
    run, failed) keep the committed value (or stay out, i.e. the median). A run with failures, a
    killed shard or a missing report gives a loud warning and no refreshed file: weights from such
    a run are wrong (a failed spec's time is its timeout, a not-run spec's is zero)."""
    d = Path(dir_path)
    shards, secs, _ = plan()
    metas: dict[int, dict] = {}
    measured: dict[str, float] = {}
    for f in sorted(d.rglob("meta-*.json")):
        m = json.loads(f.read_text(encoding="utf-8"))
        metas[int(m["shard"])] = m
        dur = f.with_name(f"durations-{m['shard']}.txt")
        if dur.exists():
            for line in dur.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    s, path = line.split(None, 1)
                    if float(s) > 0:
                        measured[path] = float(s)
    rows = [
        "## e2e infra: duration per shard",
        "",
        "| shard | specs | Playwright min | estimate min | unmeasured specs | run |",
        "|---:|---:|---:|---:|---:|---|",
    ]
    problems, totals, unmeasured = [], [], {}
    for i, files in enumerate(shards, 1):
        m = metas.get(i)
        if m is None:
            problems.append(f"shard {i}: no duration report")
            rows.append(f"| {i} | {len(files)} | no report | {secs[i - 1] / 60:.1f} | | |")
            continue
        unmeasured.update(m["unmeasured"])
        if not m["green"]:
            problems.append(f"shard {i}: {m['not_green_because']}")
        wall = m["wall_seconds"]
        if wall is not None and m["complete"]:
            totals.append(wall)
        shown = f"{wall / 60:.1f}" if wall is not None else "not measured"
        state = "green" if m["green"] else f"**{m['not_green_because']}**"
        rows.append(
            f"| {i} | {len(files)} | {shown} | {secs[i - 1] / 60:.1f} | "
            f"{len(m['unmeasured'])} | {state} |"
        )
    if len(totals) == len(shards) and totals:
        spread = max(totals) / max(min(totals), 1)
        rows += ["", f"Longest / shortest shard: {spread:.2f}."]
        if max(totals) > TARGET_MINUTES * 60 * 1.25 or spread > 1.6:
            rows.append(
                "**Rebalance suggested:** commit the merged `e2e-infra-durations.txt` "
                "(artifact e2e-infra-durations, from a green run) over "
                "`.github/scripts/e2e-infra-durations.txt`."
            )
    if unmeasured:
        rows += ["", "Unmeasured specs (they keep their committed weight, or the median):", ""]
        rows += [f"- `{f}`: {why}" for f, why in sorted(unmeasured.items())]
    # not a failure (the module-proxy build is verified against sum.golang.org and VERSION's h1:
    # hashes), but it must be seen here, not only in the shard's log (network lead)
    fallbacks = [(i, m["vcsim_origin"]) for i, m in sorted(metas.items()) if vcsim_fallback(m)]
    for i, origin in fallbacks:
        print(
            f"::warning::vcsim built from the module proxy in shard {i} "
            f"(release download failed): {origin}"
        )
    if fallbacks:
        rows += [""] + [f"**{vcsim_fallback_line(i, o)}**" for i, o in fallbacks]
    if problems:
        print(
            "::warning::e2e infra durations: not a green run, no refreshed durations file: "
            + "; ".join(problems)
        )
        rows += [
            "",
            "**Not a green run: no refreshed `e2e-infra-durations.txt` was written** (weights from "
            "failed or killed shards are wrong). " + "; ".join(problems) + ".",
        ]
        print("\n".join(rows))
        return 0
    header = (
        "# Wall seconds per infrastructure E2E spec in CI (Playwright list-reporter timestamps of\n"
        "# the e2e-infra shards): the weights of .github/scripts/e2e-infra-shards.py\n"
        "# (balance only). Regenerate: e2e-infra-shards.py merge <the e2e-infra-durations-*\n"
        "# artifacts of a GREEN run>; unmeasured specs keep their previous value.\n"
    )
    old = durations()
    body = "".join(
        f"{measured.get(f, old.get(f, 0)):.1f} {f}\n" for f in specs() if f in measured or f in old
    )
    (d / "e2e-infra-durations.txt").write_text(header + body, encoding="utf-8")
    rows += ["", "Refreshed durations file: artifact `e2e-infra-durations` (green run)."]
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
