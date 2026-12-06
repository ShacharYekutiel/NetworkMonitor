"""[dash-D1] D1-B5 golden: `GET /api/dashboard` is unchanged by moving its body into
`netmon.services.home_dashboard.build` (api.md § [dash-D1] Built-in blocks and the Overview).

The golden (`tests/fixtures/home_dashboard_golden.json`) was captured from the endpoint
**before** the move (commit 86b7884's `api/dashboard.py`), for the fixture inventory of
`tests/test_infra_off.py` plus a maintenance window and problem severities, as admin (sensor
secrets revealed) and viewer, with `alert_severity` OFF and ON. Ids and times are normalised
(stable labels), nothing else. It is regenerated only from a checkout whose endpoint is the
pre-move one: `HOME_GOLDEN_WRITE=1 betest.sh tests/test_dash_home_golden.py` — never to make a
red test green.

[1.8.1] merge of main into infra: `problem_count` (1.8.1, the exact number behind the capped
`problem_sensors`) was added to each case by hand, equal to its `problem_sensors` length (3 < 20,
so exact); the pre-move 1.8.1 endpoint returns the same key.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.test_infra_off import Labels, inventory, normalise, sql

pytestmark = requires_db

GOLDEN = Path(__file__).parent / "fixtures" / "home_dashboard_golden.json"
WRITE = os.environ.get("HOME_GOLDEN_WRITE") == "1"


def _z(t: datetime) -> str:
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


async def _fixture(rt: Runtime, admin: httpx.AsyncClient) -> Labels:
    lb = await inventory(rt, admin)
    for row in await sql(rt, "SELECT id, username FROM users"):
        lb.add("user", row["id"], row["username"])
    dev = next(k for k, v in lb.by_kind["device"].items() if v == "device:srv-db")
    now = rt.clock.now()
    r = await admin.post(
        "/api/maintenance-windows",
        json={
            "name": "DB patch",
            "scope": "device",
            "device_id": dev,
            "kind": "once",
            "starts_at": _z(now - timedelta(minutes=5)),
            "ends_at": _z(now + timedelta(hours=2)),
        },
    )
    assert r.status_code == 201, r.text
    lb.add("window", r.json()["id"], "DB patch")
    # problem severities (read only while alert_severity is ON)
    for label, sev in (
        ("sensor:core-sw/Ping", "major"),
        ("sensor:srv-db/Port 5432", "critical"),
        ("sensor:core-sw/Web UI", "minor"),
        ("sensor:srv-web/HTTPS", "warning"),
    ):
        sid = next(k for k, v in lb.by_kind["sensor"].items() if v == label)
        await sql(rt, "UPDATE sensors SET severity = $1 WHERE id = $2", sev, sid)
    return lb


# Additive `Sensor` keys of [infra-F0] (api.md § [infra-F0] Type changes): they arrive with task
# F0-M independently of this refactor, so they are not part of the golden.
F0_SENSOR_KEYS = ("binding", "stretched_interval_s")


def _norm(body: dict[str, Any], lb: Labels) -> dict[str, Any]:
    out = normalise(body, lb)
    for part in ("problem_sensors", "acknowledged_sensors"):
        for s in out[part]:
            for key in F0_SENSOR_KEYS:
                s.pop(key, None)
    windows = lb.by_kind.get("window", {})
    out["maintenance"]["active_window_ids"] = [
        windows.get(i, f"window:?{i}") for i in body["maintenance"]["active_window_ids"]
    ]
    return out


async def test_get_dashboard_identical_to_golden(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, feats: Any
) -> None:
    lb = await _fixture(rt, admin)
    got: dict[str, Any] = {}
    for sev in (False, True):
        feats(alert_severity=sev)
        for who, c in (("admin", admin), ("viewer", viewer)):
            r = await c.get("/api/dashboard")
            assert r.status_code == 200, r.text
            got[f"{who}_severity_{'on' if sev else 'off'}"] = _norm(r.json(), lb)
    # the fixture exercises every part (a golden of empty lists would prove little)
    sample = got["admin_severity_on"]
    assert sample["problem_sensors"] and sample["acknowledged_sensors"]
    assert sample["unreachable_devices"] and sample["recent_events"]
    assert sample["maintenance"]["device_count"] == 1 and sample["severity_counts"]
    if WRITE:
        GOLDEN.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n", "utf-8")
        pytest.skip("golden written")
    want = json.loads(GOLDEN.read_text("utf-8"))
    for key in want:
        assert got[key] == want[key], f"GET /api/dashboard ({key}) differs from the golden"
    assert set(got) == set(want)
