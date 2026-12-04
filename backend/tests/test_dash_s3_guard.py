"""[infra-S3] Interim D1 guard (until S3-14): a `template_sensor` list widget, the `aggregate` /
`copy_order` options and a `device_of` scope answer `unavailable` / `not_supported_yet` with
`reason_detail` naming what (never an error widget); every other widget is evaluated as before."""

from __future__ import annotations

import asyncio
from typing import Any

from netmon.dashboards.data import engine

TS = {"template_sensor": {"template": "windows_app_generic", "sensor": "counter",
                          "channel": None, "scope": {"var": "server"}}}  # fmt: skip


def _w(wtype: str, bind: dict[str, Any], options: dict[str, Any] | None = None) -> dict:
    return {"id": "w1", "type": wtype, "bind": bind, "options": options or {}}


def test_guard_cases() -> None:
    for wtype in ("status_grid", "status_list", "table"):
        assert engine.not_supported_yet(_w(wtype, TS)) == "template_sensor_list"
    assert engine.not_supported_yet(_w("value", TS, {"aggregate": "sum"})) == "aggregate"
    assert engine.not_supported_yet(_w("chart", TS, {"copy_order": "status"})) == "copy_order"
    dev_of = {"template_sensor": {**TS["template_sensor"], "scope": {"device_of": "app"}}}
    assert engine.not_supported_yet(_w("value", dev_of)) is None  # evaluated since S3-12
    sel = {"selector": {"scope": {"device_of": "app"}, "types": ["ping"]}}
    assert engine.not_supported_yet(_w("status_list", sel)) is None
    # unchanged: a plain value / chart over template_sensor, ordinary selectors
    assert engine.not_supported_yet(_w("value", TS)) is None
    assert engine.not_supported_yet(_w("chart", TS, {"top": 5})) is None
    assert (
        engine.not_supported_yet(_w("status_list", {"selector": {"scope": {"var": "g"}}})) is None
    )


def test_run_answers_unavailable() -> None:
    out = asyncio.run(engine._run(None, _w("table", TS), asyncio.Semaphore(1)))  # type: ignore[arg-type]  # noqa: SLF001
    assert out["state"] == "unavailable" and out["reason"] == "not_supported_yet"
    assert out["reason_detail"] == "template_sensor_list"
