"""[infra-F0] F0-10 load harness: report schema, verdict, Markdown, profiles, the synthetic
templates (they load through the schema-2 loader), the throw-away-database guard, CLI options.
The measured run itself is the smoke run (docs/dev/infra-load-results.md), not a unit test."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.infra.harness import command, probes
from netmon.infra.harness import report as rep
from netmon.infra.harness.profiles import (
    PROFILES,
    ROWS_PER_DEVICE_S,
    RUNS_PER_DEVICE_S,
    template_yaml,
)
from netmon.infra.harness.run import HarnessError, device_host, refuse_used_database
from netmon.templates import registry
from tests.conftest import requires_db

SETTINGS = {
    "infra_lag_warning_s": 30,
    "infra_lag_critical_s": 120,
    "dashboards_data_budget_ms": 3000,
}


def _results(**over: Any) -> dict[str, Any]:
    r = {
        "sensors_total": 2200,
        "binding_sensors": 2000,
        "runs_due_per_s": 16.7,
        "runs_per_s": 16.5,
        "lag_s": {"p50_max": 0.1, "p95_max": 0.4, "max": 2.0, "p95_final": 0.3},
        "rows_due_per_s": 30.0,
        "rows_per_s": 29.8,
        "measurement_rows": 1000,
        "write_batch_latency_ms_p95": 12.0,
        "result_queue_depth_max": 40,
        "write_failures": 0,
        "producer_waits": 0,
        "db": {"size_growth_mb_per_h": 50.0, "wal_kb_per_s": 100.0, "cpu_pct": 20.0},
        "process": {
            "cpu_pct": 30.0,
            "rss_mb_max": 300.0,
            "loop_lag_ms_p95": 5.0,
            "loop_lag_ms_max": 40.0,
        },
        "websocket": {"filtered_frames_per_s": 0.5, "unfiltered_frames_per_s": 16.0, "drops": 0},
        "api": {
            "dashboard_data_ms": {"n": 30, "p50": 40.0, "p95": 80.0, "max": 90.0},
            "tree_ms": {},
        },
        "degradation": {"states": [], "time_to_degraded_s": None, "stretched_sensors_max": 0},
    }
    r.update(over)
    return r


def _report(measured: float = 1800, **over: Any) -> dict[str, Any]:
    res = _results(**over)
    return {
        "schema": 1,
        "tool": "netmon infra-harness",
        "version": "0.0.0",
        "started_at": "2026-12-02T10:00:00Z",
        "finished_at": "2026-12-02T10:40:00Z",
        "profile": {
            "name": "small",
            "sensors": 2000,
            "devices": 200,
            "ping_sensors": 0,
            "sockets": 5,
            "warmup_s": 300,
            "measure_s": 1800,
            "latency_ms": 50,
            "fail_rate": 0.0,
            "churn": 0.0,
        },
        "environment": {
            "db_mode": "plain",
            "cpus": 4,
            "memory_bytes": 16 * 2**30,
            "platform": "Linux",
            "python": "3.14",
            "postgres": "16.4",
        },
        "settings": dict(SETTINGS),
        "results": res,
        "verdict": rep.verdict(res, SETTINGS, measured),
    }


def test_report_schema_validates_and_rejects() -> None:
    good = _report()
    rep.validate(good)
    for path in (
        ("results",),
        ("results", "lag_s"),
        ("verdict", "holds"),
        ("environment", "db_mode"),
    ):
        bad = copy.deepcopy(good)
        d = bad
        for k in path[:-1]:
            d = d[k]
        del d[path[-1]]
        with pytest.raises(rep.ReportError, match=".".join(path)):
            rep.validate(bad)
    bad = copy.deepcopy(good)
    bad["schema"] = 2
    with pytest.raises(rep.ReportError):
        rep.validate(bad)


def test_verdict_criteria() -> None:
    v = _report()["verdict"]
    assert v["holds"] and v["full_duration"]
    assert [c["name"] for c in v["criteria"]] == [
        "lag p95 (s)",
        "write failures",
        "event-loop lag p95 (ms)",
        "dashboard data p95 (ms)",
    ]
    # each criterion alone fails the profile
    assert not _report(lag_s={"p95_max": 31.0})["verdict"]["holds"]
    assert not _report(write_failures=1)["verdict"]["holds"]
    r = _results()
    r["process"]["loop_lag_ms_p95"] = 250.0
    assert not rep.verdict(r, SETTINGS, 1800)["holds"]
    r = _results()
    r["api"]["dashboard_data_ms"]["p95"] = 3500.0
    assert not rep.verdict(r, SETTINGS, 1800)["holds"]
    # a missing measurement is not a pass
    r = _results()
    r["api"]["dashboard_data_ms"] = {"n": 0, "p95": None}
    assert not rep.verdict(r, SETTINGS, 1800)["holds"]
    # a short (smoke) run never "holds", whatever its numbers
    v = _report(measured=300)["verdict"]
    assert not v["holds"] and not v["full_duration"] and "smoke run" in v["note"]
    assert all(c["ok"] for c in v["criteria"])


def test_markdown_and_write(tmp_path: Path) -> None:
    r = _report()
    r["notes"] = ["a note"]
    md = rep.markdown(r)
    assert md.startswith("# Load harness report: profile `small` (plain)")
    assert "| lag p95 (s) | 0.4 | 30 | yes |" in md
    assert "- a note" in md
    j, m = rep.write(r, tmp_path / "out")
    assert j.name == "report-small-plain.json" and m.name == "report-small-plain.md"
    assert json.loads(j.read_text())["results"]["rows_per_s"] == 29.8
    with pytest.raises(rep.ReportError):
        rep.write({"schema": 1}, tmp_path / "bad")


def test_profiles_and_rates() -> None:
    assert [PROFILES[k].sensors for k in ("small", "medium", "large", "xlarge")] == [
        2_000,
        10_000,
        20_000,
        40_000,
    ]
    assert [PROFILES[k].sockets for k in ("small", "medium", "large", "xlarge")] == [5, 20, 50, 100]
    assert PROFILES["large"].devices == 2_000 and PROFILES["small"].measure_s == 1800
    # the large profile is the order of the design target (≈ 250 rows / s)
    assert 250 <= PROFILES["large"].devices * ROWS_PER_DEVICE_S <= 350
    assert RUNS_PER_DEVICE_S == pytest.approx(1 / 12)  # 10 sensors: 3 / 60 s, 2 / 120 s, 5 / 300 s
    assert device_host(0) == "198.18.0.0" and device_host(70_000) == "198.19.17.112"


def test_percentiles() -> None:
    assert probes.pct([], 0.95) is None
    assert probes.pct([5.0], 0.95) == 5.0
    vals = [float(i) for i in range(1, 101)]
    assert probes.pct(vals, 0.5) == 50.0 and probes.pct(vals, 0.95) == 95.0
    assert probes.summary(vals) == {"n": 100, "p50": 50.0, "p95": 95.0, "max": 100.0}
    assert probes.proc_cpu_s() is not None  # this process: /proc or os.times()


def test_synthetic_templates_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    for name, content in template_yaml(50, 0.01, 0.1).items():
        (tmp_path / name).write_text(content)
    reg = registry.build(registry.BUILTIN_DIR, tmp_path)
    assert {"harness_avail", "harness_capacity"} <= set(reg.service_by_id), reg.errors
    t = reg.service_by_id["harness_capacity"]
    assert t.get("priority_class") == "capacity"
    # without the harness switch the synthetic kind is refused in a template file
    monkeypatch.delenv("NETMON_LOAD_HARNESS")
    reg = registry.build(registry.BUILTIN_DIR, tmp_path)
    assert "harness_avail" not in reg.service_by_id


def test_cli_options() -> None:
    import argparse as ap

    parser = ap.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    command.add_parser(sub)
    args = parser.parse_args(
        [
            "infra-harness",
            "--database-url",
            "postgresql://x/y",
            "--sensors",
            "500",
            "--measure-s",
            "120",
        ]
    )
    o = command.options(args)
    assert o.profile.name == "small" and o.profile.sensors == 500 and o.profile.devices == 50
    assert o.profile.measure_s == 120 and o.profile.sockets == 5
    assert o.notes and "500" in o.notes[0]
    bad = parser.parse_args(["infra-harness", "--database-url", "u", "--sensors", "0"])
    with pytest.raises(SystemExit):
        command.options(bad)
    none = argparse.Namespace(**{**vars(args), "database_url": None})
    assert command.main(none) == 2


@requires_db
async def test_refuses_a_database_with_users(rt: Any, admin: httpx.AsyncClient) -> None:
    with pytest.raises(HarnessError, match="throw-away"):
        await refuse_used_database(rt.settings.database_url)


def test_postgres_cpu_survives_exiting_backends(monkeypatch: pytest.MonkeyPatch) -> None:
    """Backends come and go: the time of one that exits is kept, a new one counts from zero."""
    state = {"pids": [1, 2], "cpu": {1: 10.0, 2: 5.0}}
    monkeypatch.setattr(probes, "postgres_pids", lambda: list(state["pids"]))
    monkeypatch.setattr(probes, "proc_cpu_s", lambda pid="self": state["cpu"].get(pid))
    acc = probes.PostgresCpu()
    state["cpu"] = {1: 12.0, 2: 6.0}
    acc.sample()  # +2 +1
    state["pids"], state["cpu"] = [1, 3], {1: 13.0, 3: 0.5}  # 2 exited, 3 started
    assert acc.read() == pytest.approx(4.5)
    monkeypatch.setattr(probes, "postgres_pids", lambda: [])
    assert probes.PostgresCpu().read() is None  # not measurable here: null, never a guess
