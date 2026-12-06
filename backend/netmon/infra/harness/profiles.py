"""Harness profiles (architecture § IT.3.10; every number is a CLI option) and the synthetic
service templates the harness binds.

Each harness device gets two bindings:

- `harness_avail` (priority class `availability`): query `fast` every 60 s (3 sensors × 2
  channels) and `mid` every 120 s (2 sensors × 2 channels);
- `harness_capacity` (priority class `capacity`, stretched while degraded): query `slow`
  every 300 s, 10 rows (5 sensors: count / sum / max / min / one value).

That is 10 template sensors per device (+ the collection-status sensor F0-07a adds per
(device, source)), ≈ 0.150 measurement rows / s per device — 2 000 template sensors ≈ 30 rows / s,
20 000 ≈ 300 rows / s, the order of the design target (≈ 250 rows / s for 20 000 sensors).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import yaml

TEMPLATE_SENSORS_PER_DEVICE = 10


@dataclass(frozen=True)
class Profile:
    name: str
    sensors: int  # template sensors (binding sensors), the unit of the design target
    sockets: int  # WebSocket clients: half filtered (20-sensor subscription), half unfiltered
    ping_sensors: int = 0  # ordinary network ping sensors against 127.0.0.1
    warmup_s: int = 300
    measure_s: int = 1800  # "holds" = 30 minutes (pass criterion)

    @property
    def devices(self) -> int:
        return max(1, math.ceil(self.sensors / TEMPLATE_SENSORS_PER_DEVICE))


PROFILES: dict[str, Profile] = {
    "small": Profile("small", 2_000, 5),
    "medium": Profile("medium", 10_000, 20),
    "large": Profile("large", 20_000, 50),  # the design target
    "xlarge": Profile("xlarge", 40_000, 100),
}

# measurement rows per second one device produces when everything runs on time
ROWS_PER_DEVICE_S = 3 * 2 / 60 + 2 * 2 / 120 + 5 * 1 / 300
# sensor runs due per second per device (one run per sensor per interval)
RUNS_PER_DEVICE_S = 3 / 60 + 2 / 120 + 5 / 300


def _sensor(sid: str, name: str, query: str, channels: list[dict[str, Any]]) -> dict[str, Any]:
    return {"id": sid, "name": {"en": name}, "query": query, "channels": channels}


def _template(
    tid: str, name: str, pclass: str, queries: list[dict[str, Any]], sensors: list[Any]
) -> str:
    data = {
        "schema": 2,
        "id": tid,
        "version": 1,
        "name": {"en": name},
        "priority": 0,
        "priority_class": pclass,
        "match": [],
        "requires": {"source": "synthetic", "feature": "infra_applications"},
        "queries": queries,
        "sensors": sensors,
    }
    return str(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


def template_yaml(latency_ms: int, fail_rate: float, churn: float) -> dict[str, str]:
    """File name -> content of the two synthetic templates (schema 2)."""
    syn = {"latency_ms": int(latency_ms), "fail_rate": float(fail_rate), "churn": float(churn)}

    def q(qid: str, interval: int, rows: int) -> dict[str, Any]:
        return {
            "id": qid,
            "kind": "synthetic",
            "interval_s": interval,
            "rows": rows,
            "fields": 5,  # key, label, f1, f2, f3
            **syn,
        }

    def two(a: str, b: str) -> list[dict[str, Any]]:
        return [{"key": "v1", "from": a}, {"key": "v2", "from": b}]

    avail = _template(
        "harness_avail",
        "Load harness: availability",
        "availability",
        [q("fast", 60, 1), q("mid", 120, 1)],
        [
            _sensor("a1", "Fast 1", "fast", two("f1", "f2")),
            _sensor("a2", "Fast 2", "fast", two("f2", "f3")),
            _sensor("a3", "Fast 3", "fast", two("f3", "f1")),
            _sensor("m1", "Mid 1", "mid", two("f1", "f2")),
            _sensor("m2", "Mid 2", "mid", two("f2", "f3")),
        ],
    )
    cap = _template(
        "harness_capacity",
        "Load harness: capacity",
        "capacity",
        [q("slow", 300, 10)],
        [
            _sensor("c1", "Rows", "slow", [{"key": "n", "compute": {"op": "count"}}]),
            _sensor("c2", "Sum", "slow", [{"key": "s", "compute": {"op": "sum", "field": "f1"}}]),
            _sensor("c3", "Max", "slow", [{"key": "x", "compute": {"op": "max", "field": "f2"}}]),
            _sensor("c4", "Min", "slow", [{"key": "y", "compute": {"op": "min", "field": "f3"}}]),
            _sensor("c5", "First", "slow", [{"key": "v", "from": "f1"}]),
        ],
    )
    return {"harness_avail.yaml": avail, "harness_capacity.yaml": cap}
