"""`netmon infra-harness` (the one sub-command F0-10 adds to `netmon/cli.py`)."""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import os
import sys
from pathlib import Path
from typing import Any

from netmon.infra.harness.profiles import PROFILES


def add_parser(sub: Any) -> None:
    p = sub.add_parser(
        "infra-harness",
        help="[infra-F0] load harness: measure lag, write rate, CPU and memory against a "
        "throw-away database",
        description="Runs NetworkMonitor in this process against a THROW-AWAY database (refused "
        "when it has users) with synthetic service templates, WebSocket and dashboard clients, "
        "and writes report-<profile>-<db mode>.json / .md. A profile holds only over a measured "
        "period of at least 1800 s.",
    )
    p.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    p.add_argument("--profile", choices=sorted(PROFILES), default="small")
    p.add_argument("--sensors", type=int, default=None, help="template sensors (profile value)")
    p.add_argument("--sockets", type=int, default=None, help="WebSocket clients (profile value)")
    p.add_argument("--ping-sensors", type=int, default=None, help="ping sensors to 127.0.0.1")
    p.add_argument("--warmup-s", type=int, default=None)
    p.add_argument("--measure-s", type=int, default=None)
    p.add_argument("--latency-ms", type=int, default=50, help="synthetic answer latency")
    p.add_argument("--fail-rate", type=float, default=0.0)
    p.add_argument("--churn", type=float, default=0.0)
    p.add_argument("--sample-s", type=float, default=10.0)
    p.add_argument("--plain", action="store_true", help="plain-PostgreSQL mode (no TimescaleDB)")
    p.add_argument("--out", default="harness-report", help="output directory")


def options(args: argparse.Namespace) -> Any:
    from netmon.infra.harness.run import Options

    prof = PROFILES[args.profile]
    changes = {
        k: getattr(args, k)
        for k in ("sensors", "sockets", "ping_sensors", "warmup_s", "measure_s")
        if getattr(args, k) is not None
    }
    for k, v in changes.items():
        if v < 0 or (k in ("sensors", "measure_s") and v < 1):
            raise SystemExit(f"error: --{k.replace('_', '-')} must be positive")
    prof = dataclasses.replace(prof, **changes)
    notes = [f"profile {args.profile} changed on the command line: {changes}"] if changes else []
    return Options(
        database_url=args.database_url,
        profile=prof,
        out_dir=Path(args.out),
        latency_ms=args.latency_ms,
        fail_rate=args.fail_rate,
        churn=args.churn,
        sample_s=args.sample_s,
        plain=bool(args.plain or os.environ.get("NETMON_DISABLE_TIMESCALE") == "1"),
        notes=notes,
    )


def main(args: argparse.Namespace) -> int:
    from netmon.infra.harness import report as rep
    from netmon.infra.harness.run import HarnessError, run

    if not args.database_url:
        print("error: --database-url (or DATABASE_URL) is required", file=sys.stderr)
        return 2
    opts = options(args)
    try:
        report = asyncio.run(run(opts))
    except HarnessError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    j, m = rep.write(report, opts.out_dir)
    print(rep.markdown(report))
    print(f"written: {j} {m}")
    return 0
