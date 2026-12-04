"""The harness report: JSON schema (validated before writing), the pass verdict and the
Markdown table (architecture § IT.3.10).

**Pass criterion ("holds" a profile):** over the measured period, lag p95 ≤
`infra_lag_warning_s`, no `write_failures`, event-loop lag p95 ≤ 200 ms and dashboard data p95
≤ `dashboards_data_budget_ms`. Only a measured period of ≥ 30 minutes can establish that a
profile holds (`full_duration`); a shorter run reports the same numbers as a smoke test."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SCHEMA = 1
HOLD_DURATION_S = 1800
LOOP_LAG_LIMIT_MS = 200.0

# key -> required sub-keys (the report's schema; `validate` checks it)
REPORT_SHAPE: dict[str, tuple[str, ...]] = {
    "schema": (),
    "tool": (),
    "version": (),
    "started_at": (),
    "finished_at": (),
    "profile": (
        "name",
        "sensors",
        "devices",
        "ping_sensors",
        "sockets",
        "warmup_s",
        "measure_s",
        "latency_ms",
        "fail_rate",
        "churn",
    ),
    "environment": ("db_mode", "cpus", "memory_bytes", "platform", "python", "postgres"),
    "settings": ("infra_lag_warning_s", "infra_lag_critical_s", "dashboards_data_budget_ms"),
    "results": (
        "sensors_total",
        "binding_sensors",
        "runs_due_per_s",
        "runs_per_s",
        "lag_s",
        "rows_due_per_s",
        "rows_per_s",
        "measurement_rows",
        "write_batch_latency_ms_p95",
        "result_queue_depth_max",
        "write_failures",
        "producer_waits",
        "db",
        "process",
        "websocket",
        "api",
        "degradation",
    ),
    "verdict": ("holds", "full_duration", "criteria", "note"),
}


class ReportError(ValueError):
    pass


def validate(report: dict[str, Any]) -> None:
    missing = [k for k in REPORT_SHAPE if k not in report]
    for key, subs in REPORT_SHAPE.items():
        if key in report and subs:
            if not isinstance(report[key], dict):
                raise ReportError(f"{key}: must be an object")
            missing += [f"{key}.{s}" for s in subs if s not in report[key]]
    if missing:
        raise ReportError(f"report is missing: {', '.join(missing)}")
    if report["schema"] != SCHEMA:
        raise ReportError(f"schema must be {SCHEMA}")
    json.dumps(report)  # JSON-serialisable


def verdict(results: dict[str, Any], settings: dict[str, Any], measured_s: float) -> dict[str, Any]:
    lag95 = results["lag_s"].get("p95_max")
    loop95 = results["process"].get("loop_lag_ms_p95")
    dash95 = (results["api"].get("dashboard_data_ms") or {}).get("p95")
    crit = [
        _crit("lag p95 (s)", lag95, settings["infra_lag_warning_s"]),
        _crit("write failures", results["write_failures"], 0),
        _crit("event-loop lag p95 (ms)", loop95, LOOP_LAG_LIMIT_MS),
        _crit("dashboard data p95 (ms)", dash95, settings["dashboards_data_budget_ms"]),
    ]
    holds = all(c["ok"] for c in crit)
    full = measured_s >= HOLD_DURATION_S
    if not full:
        note = (
            f"smoke run: measured {measured_s:.0f} s, shorter than the {HOLD_DURATION_S} s a "
            "profile must hold; the numbers are indicative, not a ceiling"
        )
    elif holds:
        note = "the profile holds on this machine"
    else:
        note = "the profile does NOT hold on this machine: see the failed criteria"
    return {"holds": holds and full, "full_duration": full, "criteria": crit, "note": note}


def _crit(name: str, value: Any, limit: Any) -> dict[str, Any]:
    ok = value is not None and limit is not None and float(value) <= float(limit)
    return {"name": name, "value": value, "limit": limit, "ok": ok}


def _fmt(v: Any) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        return f"{v:,.2f}".rstrip("0").rstrip(".") if abs(v) < 1000 else f"{v:,.0f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def markdown(report: dict[str, Any]) -> str:
    p, e, r, v = report["profile"], report["environment"], report["results"], report["verdict"]
    lines = [
        f"# Load harness report: profile `{p['name']}` ({e['db_mode']})",
        "",
        f"{report['started_at']} → {report['finished_at']} · NetworkMonitor {report['version']} · "
        f"{e['cpus']} CPUs · {_fmt(round((e['memory_bytes'] or 0) / 2**30, 1))} GiB · "
        f"{e['platform']} · PostgreSQL {e['postgres']}",
        "",
        f"**Verdict:** {'holds' if v['holds'] else 'does not hold'} — {v['note']}",
        "",
        "| Criterion | Value | Limit | OK |",
        "|---|---|---|---|",
    ]
    for c in v["criteria"]:
        lines.append(f"| {c['name']} | {_fmt(c['value'])} | {_fmt(c['limit'])} | {_fmt(c['ok'])} |")
    lag, db, pr, ws, api = r["lag_s"], r["db"], r["process"], r["websocket"], r["api"]
    dash = api.get("dashboard_data_ms") or {}
    tree = api.get("tree_ms") or {}
    deg = r["degradation"]
    rows = [
        (
            "Profile",
            f"{_fmt(p['sensors'])} template sensors on {_fmt(p['devices'])} devices, "
            f"{_fmt(p['ping_sensors'])} ping sensors, {p['sockets']} sockets; warm-up "
            f"{p['warmup_s']} s, measured {p['measure_s']} s",
        ),
        (
            "Sensors in the database",
            f"{_fmt(r['sensors_total'])} ({_fmt(r['binding_sensors'])} binding)",
        ),
        (
            "Sensor runs / s: due → achieved",
            f"{_fmt(r['runs_due_per_s'])} → {_fmt(r['runs_per_s'])}",
        ),
        (
            "Lag p50 / p95 / max (s), 5-min window, worst sample",
            f"{_fmt(lag.get('p50_max'))} / {_fmt(lag.get('p95_max'))} / {_fmt(lag.get('max'))}",
        ),
        (
            "Measurement rows / s: due → written",
            f"{_fmt(r['rows_due_per_s'])} → {_fmt(r['rows_per_s'])}",
        ),
        ("Measurement rows written (measured period)", _fmt(r["measurement_rows"])),
        ("Write batch latency p95 (ms)", _fmt(r["write_batch_latency_ms_p95"])),
        (
            "Result queue depth max · write failures · producer waits",
            " · ".join(
                _fmt(r[k]) for k in ("result_queue_depth_max", "write_failures", "producer_waits")
            ),
        ),
        (
            "DB size growth (MB / h) · WAL (kB / s) · PostgreSQL CPU %",
            " · ".join(
                _fmt(db.get(k)) for k in ("size_growth_mb_per_h", "wal_kb_per_s", "cpu_pct")
            ),
        ),
        (
            "NetworkMonitor process CPU % · RSS max (MB)",
            f"{_fmt(pr.get('cpu_pct'))} · {_fmt(pr.get('rss_mb_max'))}",
        ),
        (
            "Event-loop lag p95 / max (ms)",
            f"{_fmt(pr.get('loop_lag_ms_p95'))} / {_fmt(pr.get('loop_lag_ms_max'))}",
        ),
        (
            "WebSocket frames / s per socket: filtered · unfiltered",
            f"{_fmt(ws.get('filtered_frames_per_s'))} · {_fmt(ws.get('unfiltered_frames_per_s'))}",
        ),
        (
            "Slow-client drops · client reconnects",
            f"{_fmt(ws.get('drops'))} · {_fmt(ws.get('reconnects'))}",
        ),
        (
            "Dashboard data (20 widgets) p50 / p95 (ms), calls",
            f"{_fmt(dash.get('p50'))} / {_fmt(dash.get('p95'))}, {_fmt(dash.get('n'))}",
        ),
        ("GET /api/tree p50 / p95 (ms)", f"{_fmt(tree.get('p50'))} / {_fmt(tree.get('p95'))}"),
        (
            "Load states seen (s from start of measurement)",
            ", ".join(f"{s['state']} @ {s['at_s']}" for s in deg.get("states") or [])
            or "ok throughout",
        ),
        (
            "Stretched sensors max · time to degraded (s)",
            f"{_fmt(deg.get('stretched_sensors_max'))} · {_fmt(deg.get('time_to_degraded_s'))}",
        ),
    ]
    lines += ["", "| Measure | Value |", "|---|---|"]
    lines += [f"| {k} | {val} |" for k, val in rows]
    notes = report.get("notes") or []
    if notes:
        lines += ["", "Notes:", ""] + [f"- {n}" for n in notes]
    return "\n".join(lines) + "\n"


def write(report: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    validate(report)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"report-{report['profile']['name']}-{report['environment']['db_mode']}"
    j = out_dir / f"{stem}.json"
    m = out_dir / f"{stem}.md"
    j.write_text(json.dumps(report, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    m.write_text(markdown(report), encoding="utf-8")
    return j, m
