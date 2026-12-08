"""[infra-S8] .github/scripts/e2e-infra-shards.py: the e2e infra shard plan and its duration report
(ci.yml jobs e2e-infra-plan / e2e-infra-shards / e2e-infra). Pure file work, no database.

Cases from the first sharded run (cc55186, run 47380606627): a failed test whose siblings did not
run must not give the next spec a negative time; specs whose tests were all skipped (i15-i17
without vcsim) or did not run are unmeasured, never 0; merge refuses to refresh the weights from a
run with failures.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import math
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / ".github" / "scripts" / "e2e-infra-shards.py"


@pytest.fixture
def shards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ModuleType]:
    """The script as a module, pointed at a throwaway specs dir and durations file."""
    spec = importlib.util.spec_from_file_location("e2e_infra_shards", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["e2e_infra_shards"] = mod
    spec.loader.exec_module(mod)
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    monkeypatch.setattr(mod, "SPECS", specs_dir)
    monkeypatch.setattr(mod, "DURATIONS", tmp_path / "durations.txt")
    yield mod
    sys.modules.pop("e2e_infra_shards", None)


def _specs(mod: ModuleType, *names: str) -> None:
    for n in names:
        (mod.SPECS / n).write_text("// spec\n")


def _durations(mod: ModuleType, rows: dict[str, float]) -> None:
    mod.DURATIONS.write_text("# header\n" + "".join(f"{s} specs/{n}\n" for n, s in rows.items()))


class _Log:
    """A stamped run.sh log as `stamp` writes it: one UTC timestamp per line."""

    def __init__(self) -> None:
        self.t = dt.datetime(2026, 12, 4, 17, 0, 0)
        self.lines: list[str] = []

    def at(self, seconds: float, text: str) -> _Log:
        self.t += dt.timedelta(seconds=seconds)
        self.lines.append(f"{self.t.strftime('%Y-%m-%dT%H:%M:%S.%fZ')} {text}")
        return self

    def write(self, path: Path) -> str:
        path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")
        return str(path)


def _result(mark: str, n: int, spec: str, title: str = "t", dur: str = "(1.0s)") -> str:
    return f"  {mark}  {n} [chromium] › specs/{spec}:10:5 › {title} {dur}".rstrip()


# ------------------------------------------------------------------ plan / check


def test_partition_is_contiguous_and_minimises_the_longest_part(shards: ModuleType) -> None:
    w = [5, 1, 1, 1, 5, 1, 1, 1]
    starts = shards.partition(w, 2)
    assert starts == [0, 4]  # [5,1,1,1] / [5,1,1,1]: 8 and 8
    starts = shards.partition([10, 1, 1, 1], 2)
    assert starts == [0, 1]  # the big one alone
    assert shards.partition([1, 1, 1], 3) == [0, 1, 2]


def test_plan_covers_every_spec_once_in_serial_order_and_scales_with_the_total(
    shards: ModuleType,
) -> None:
    names = [f"i{n:02d}-s.spec.ts" for n in range(1, 13)]
    _specs(shards, *names, "05-network.spec.ts", "zz-explore.spec.ts")  # not i-specs
    _durations(shards, {n: 300.0 for n in names})  # 60 min in all
    plan, secs, unmeasured = shards.plan()
    assert len(plan) == math.ceil(3600 / (shards.TARGET_MINUTES * 60))
    assert [f for s in plan for f in s] == [f"specs/{n}" for n in names]
    assert unmeasured == []
    _specs(shards, *[f"i{n:02d}-s.spec.ts" for n in range(13, 19)])  # +6 new ones: the median
    plan2, _, unmeasured2 = shards.plan()
    assert len(unmeasured2) == 6
    assert len(plan2) > len(plan)  # more specs, more shards: no fixed ceiling
    assert shards.check() == 0


def test_numeric_order_not_text_order(shards: ModuleType) -> None:
    _specs(shards, "i100-late.spec.ts", "i09-a.spec.ts", "i10-b.spec.ts")
    assert shards.specs() == [
        "specs/i09-a.spec.ts",
        "specs/i10-b.spec.ts",
        "specs/i100-late.spec.ts",
    ]


def test_check_rejects_a_path_that_selects_two_spec_files(
    shards: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    # Playwright takes run.sh's arguments as regexes: "specs/i01-a.spec.ts" also finds this one
    _specs(shards, "i01-a.spec.ts", "i01-a1spec.ts.spec.ts")
    assert shards.check() == 1
    assert "selects 2 spec files" in capsys.readouterr().out


def test_check_and_show_warn_about_stale_durations_lines(
    shards: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    _specs(shards, "i01-a.spec.ts")
    _durations(shards, {"i01-a.spec.ts": 10.0, "i99-gone.spec.ts": 12.0})
    assert shards.check() == 0
    out = capsys.readouterr().out
    assert "::warning::durations file lists 1 specs not in the repo" in out
    assert "specs/i99-gone.spec.ts" in out
    assert shards.main(["x", "show"]) == 0
    assert "::warning::" in capsys.readouterr().out


# ------------------------------------------------------------------ report


def _i34_i35_i36_log(tmp_path: Path) -> str:
    """Shard 3 of cc55186 in miniature: i35's first test fails at 0 ms (its beforeAll), the rest of
    i35 did not run ("-"), i36 passes; then Playwright's summary and failure list name i35 again."""
    log = _Log()
    log.at(0, "e2e: running playwright against http://127.0.0.1:20001")
    log.at(1, "Running 7 tests using 1 worker")
    log.at(30, _result("✓", 1, "i34-a.spec.ts"))
    log.at(10, _result("✓", 2, "i34-a.spec.ts"))
    log.at(50, _result("✘", 3, "i35-b.spec.ts", dur="(0ms)"))
    log.at(0, _result("-", 4, "i35-b.spec.ts", dur=""))
    log.at(0, _result("-", 5, "i35-b.spec.ts", dur=""))
    log.at(20, _result("✓", 6, "i36-c.spec.ts"))
    log.at(5, _result("✓", 7, "i36-c.spec.ts"))
    log.at(1, "  1) [chromium] › specs/i35-b.spec.ts:10:5 › t ──────")
    log.at(1, "  1 failed")
    log.at(0, "    [chromium] › specs/i35-b.spec.ts:10:5 › t")
    log.at(0, "  2 did not run")
    log.at(0, "  4 passed (2.0m)")
    log.at(300, "  2) [chromium] › specs/i35-b.spec.ts:10:5 › t (re-printed much later)")
    return log.write(tmp_path / "s3.log")


def test_failed_test_with_not_run_siblings_gives_no_negative_time(
    shards: ModuleType, tmp_path: Path
) -> None:
    run = shards.measure(_i34_i35_i36_log(tmp_path))
    assert run.order == ["specs/i34-a.spec.ts", "specs/i35-b.spec.ts", "specs/i36-c.spec.ts"]
    assert all(s.seconds >= 0 for s in run.specs.values())
    assert run.specs["specs/i34-a.spec.ts"].seconds == 40
    assert run.specs["specs/i36-c.spec.ts"].seconds == 25  # not minus i35's re-printed lines
    assert run.specs["specs/i35-b.spec.ts"].unmeasured_reason() == "failed tests"
    assert run.specs["specs/i36-c.spec.ts"].unmeasured_reason() is None
    assert run.wall == 115
    assert run.summary == {"failed": 1, "did not run": 2, "passed": 4}
    assert shards.run_is_green(run) == (False, "1 failed, 2 did not run")


def test_all_skipped_spec_is_unmeasured_not_zero(shards: ModuleType, tmp_path: Path) -> None:
    _specs(shards, "i14-a.spec.ts", "i15-vm.spec.ts", "i16-c.spec.ts")
    log = _Log()
    log.at(0, "Running 5 tests using 1 worker")
    log.at(20, _result("✓", 1, "i14-a.spec.ts"))
    log.at(0.1, _result("-", 2, "i15-vm.spec.ts", dur=""))  # vcsim missing: test.skip
    log.at(0, _result("-", 3, "i15-vm.spec.ts", dur=""))
    log.at(15, _result("✓", 4, "i16-c.spec.ts"))
    log.at(0, "  2 skipped")
    log.at(0, "  2 passed (35.1s)")
    out = tmp_path / "out"
    assert shards.report(1, log.write(tmp_path / "s1.log"), str(out)) == 0
    durations = (out / "durations-1.txt").read_text()
    assert "i15-vm" not in durations  # no "0.0 specs/i15-vm.spec.ts"
    assert "20.0 specs/i14-a.spec.ts" in durations
    meta = json.loads((out / "meta-1.json").read_text())
    assert meta["green"] is True  # skips are not failures
    assert meta["unmeasured"] == {"specs/i15-vm.spec.ts": "all tests skipped / did not run"}
    assert "unmeasured: all tests skipped" in (out / "report-1.md").read_text()


def test_report_of_a_killed_shard_is_not_green(shards: ModuleType, tmp_path: Path) -> None:
    _specs(shards, "i01-a.spec.ts", "i02-b.spec.ts")
    log = _Log().at(0, "Running 2 tests using 1 worker").at(9, _result("✓", 1, "i01-a.spec.ts"))
    out = tmp_path / "out"
    shards.report(1, log.write(tmp_path / "k.log"), str(out))
    meta = json.loads((out / "meta-1.json").read_text())
    assert meta["green"] is False and "no Playwright summary" in meta["not_green_because"]
    assert meta["unmeasured"] == {"specs/i02-b.spec.ts": "not in the log"}


# ------------------------------------------------------------------ merge


def _write_shard(shards, art: Path, n: int, entries, summary) -> None:  # noqa: ANN001
    log = _Log().at(0, "Running 9 tests using 1 worker")
    k = 0
    for spec, mark, secs in entries:
        k += 1
        log.at(secs, _result(mark, k, spec, dur="" if mark == "-" else "(1.0s)"))
    for name, count in summary.items():
        log.at(0, f"  {count} {name}")
    shards.report(n, log.write(art / f"log-{n}.txt"), str(art / f"e2e-infra-durations-{n}"))


def test_merge_refreshes_from_a_green_run_and_keeps_unmeasured_weights(
    shards: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    names = ["i01-a.spec.ts", "i02-skip.spec.ts", "i03-c.spec.ts", "i04-d.spec.ts"]
    _specs(shards, *names)
    _durations(shards, {n: 500.0 for n in names} | {"i99-gone.spec.ts": 5.0})
    plan, _, _ = shards.plan()
    flat = [f for s in plan for f in s]
    assert flat == [f"specs/{n}" for n in names]
    art = tmp_path / "art"
    art.mkdir()
    measured = {"i01-a.spec.ts": 410.0, "i03-c.spec.ts": 420.0, "i04-d.spec.ts": 430.0}
    for n, files in enumerate(plan, 1):
        entries = []
        for f in files:
            name = f.removeprefix("specs/")
            if name == "i02-skip.spec.ts":
                entries.append((name, "-", 0.1))
            else:
                entries.append((name, "✓", measured[name]))
        passed = sum(1 for e in entries if e[1] == "✓")
        summary = {"passed": passed} | ({"skipped": 1} if len(entries) > passed else {})
        _write_shard(shards, art, n, entries, summary)
    capsys.readouterr()
    assert shards.merge(str(art)) == 0
    out = capsys.readouterr().out
    assert "::warning::" not in out and "Not a green run" not in out
    assert "`specs/i02-skip.spec.ts`: all tests skipped / did not run" in out
    refreshed = (art / "e2e-infra-durations.txt").read_text()
    assert "410.0 specs/i01-a.spec.ts" in refreshed
    assert "500.0 specs/i02-skip.spec.ts" in refreshed  # kept, not 0
    assert "i99-gone" not in refreshed  # stale line dropped
    assert "GREEN run" in refreshed


def test_merge_refuses_a_run_with_failures(
    shards: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    names = ["i01-a.spec.ts", "i02-b.spec.ts"]
    _specs(shards, *names)
    _durations(shards, {n: 100.0 for n in names})
    plan, _, _ = shards.plan()
    assert len(plan) == 1
    art = tmp_path / "art"
    art.mkdir()
    _write_shard(
        shards, art, 1, [("i01-a.spec.ts", "✓", 50.0), ("i02-b.spec.ts", "✘", 120.0)],
        {"failed": 1, "passed": 1},
    )  # fmt: skip
    capsys.readouterr()
    assert shards.merge(str(art)) == 0  # the aggregator's verdict comes from the shard jobs
    out = capsys.readouterr().out
    assert "::warning::e2e infra durations: not a green run" in out
    assert "**Not a green run: no refreshed `e2e-infra-durations.txt` was written**" in out
    assert not (art / "e2e-infra-durations.txt").exists()


def test_merge_refuses_when_a_shard_report_is_missing(
    shards: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _specs(shards, "i01-a.spec.ts")
    _durations(shards, {"i01-a.spec.ts": 100.0})
    art = tmp_path / "art"
    art.mkdir()
    assert shards.merge(str(art)) == 0
    assert "shard 1: no duration report" in capsys.readouterr().out
    assert not (art / "e2e-infra-durations.txt").exists()


def test_rebalance_note_only_past_the_thresholds(
    shards: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """cc55186: 13.3 / 12.5 / 15.5 min -> spread 1.24, longest under 1.25 x 15: no note."""
    names = [f"i0{n}-x.spec.ts" for n in range(1, 4)]
    _specs(shards, *names)
    _durations(shards, {n: 800.0 for n in names})
    plan, _, _ = shards.plan()
    assert len(plan) == 3
    art = tmp_path / "art"
    art.mkdir()
    for n, secs in zip((1, 2, 3), (13.3 * 60, 12.5 * 60, 15.5 * 60), strict=True):
        _write_shard(shards, art, n, [(names[n - 1], "✓", secs)], {"passed": 1})
    capsys.readouterr()
    shards.merge(str(art))
    out = capsys.readouterr().out
    assert "Longest / shortest shard: 1.24" in out
    assert "Rebalance suggested" not in out


# ------------------------------------------------------------------ vcsim origin


def test_vcsim_module_proxy_fallback_is_visible_on_the_aggregator(
    shards: ModuleType,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shard records fetch.sh's vcsim.origin (VCSIM_ORIGIN) in meta-N.json; merge shows a
    module-proxy fallback as a ::warning:: and a summary line naming the shard. A green run still
    refreshes the weights (the build is verified, only not the release tarball)."""
    names = [f"i0{n}-x.spec.ts" for n in range(1, 4)]
    _specs(shards, *names)
    _durations(shards, {n: 800.0 for n in names})
    plan, _, _ = shards.plan()
    assert len(plan) == 3
    art = tmp_path / "art"
    art.mkdir()
    origins = {
        1: None,
        2: "build v0.56.2 go1.25.5",
        3: "release vcsim_Linux_x86_64.tar.gz sha256=4c",
    }
    for n in (1, 2, 3):
        if origins[n]:
            monkeypatch.setenv("VCSIM_ORIGIN", origins[n])
        else:
            monkeypatch.delenv("VCSIM_ORIGIN", raising=False)
        _write_shard(shards, art, n, [(names[n - 1], "✓", 700.0)], {"passed": 1})
        meta = json.loads((art / f"e2e-infra-durations-{n}" / f"meta-{n}.json").read_text())
        assert meta["vcsim_origin"] == origins[n]
    report2 = (art / "e2e-infra-durations-2" / "report-2.md").read_text()
    assert "⚠ vcsim built from the module proxy in shard 2 (release download failed)" in report2
    assert "⚠" not in (art / "e2e-infra-durations-3" / "report-3.md").read_text()
    capsys.readouterr()
    assert shards.merge(str(art)) == 0
    out = capsys.readouterr().out
    assert (
        "::warning::vcsim built from the module proxy in shard 2 (release download failed): "
        "build v0.56.2 go1.25.5" in out
    )
    assert "**⚠ vcsim built from the module proxy in shard 2 (release download failed)" in out
    assert "shard 1 (" not in out and "shard 3 (release" not in out
    assert out.count("::warning::") == 1
    assert (art / "e2e-infra-durations.txt").exists()  # warning only, not a refusal
