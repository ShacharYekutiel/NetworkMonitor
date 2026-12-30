"""[infra-S3] S3-Q1 defect (QA2, 6e4dafd): a sensor whose channels all aggregate the rows (count /
count_where / sum: defined over no rows) is evaluated on an empty result (0 errors is data: up); a sensor
with any channel that reads a value from a row stays "No data: the query returned no rows". One
case per channel kind; rows present behave as before; the shipped schema-2 sensors that change
are exactly the aggregate-only ones listed here."""

# ruff: noqa: E501  (one case per line)
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from netmon.infra.collector import writer
from netmon.infra.collector.interface import CollectResult, QueryResult
from netmon.templates import registry

NO_ROWS = "No data: the query returned no rows"


def _row(key: str, **t: Any) -> Any:
    b = {"warning_min": None, "warning_max": None, "down_min": None, "down_max": None, **t}
    return SimpleNamespace(key=key, unit="", **b)


def _eval(channels: list[dict[str, Any]], rows: list[dict[str, Any]], **thr: Any) -> Any:
    res = CollectResult("j", "winrm", 1, "2026-12-04T10:00:00Z", "2026-12-04T10:00:01Z", "ok",
                        results=[QueryResult("q", 7, "ok", rows=rows)])  # fmt: skip
    t = writer.Target(1, "sensor", "q", 7, {"id": "s", "channels": channels})
    item = writer.WriteItem(res, [t])
    return writer.evaluate_target(t, item, [_row(c["key"], **thr) for c in channels], {})


AGGREGATE = [
    ({"key": "n", "compute": {"op": "count"}}, 0.0),
    ({"key": "n", "compute": {"op": "count_where", "where": [{"field": "type", "op": "equals", "value": "error"}]}}, 0.0),
    ({"key": "n", "compute": {"op": "sum", "field": "x"}}, 0.0),
]  # fmt: skip
ROW_READERS = [
    {"key": "v", "from": "x"},
    {"key": "v", "compute": {"op": "min", "field": "x"}},  # no value over no rows: "no rows"
    {"key": "v", "compute": {"op": "max", "field": "x"}},
    {"key": "v", "compute": {"op": "first", "field": "x"}},
    {"key": "v", "compute": {"op": "value_map", "field": "x", "map": {"a": "up"}, "default": "warning"}},
    {"key": "v", "compute": {"op": "pct_used", "total": "t", "free": "f"}},
    {"key": "v", "compute": {"op": "pct", "part": "p", "total": "t"}},
    {"key": "v", "compute": {"op": "age_s", "field": "x", "format": "iso"}},
    {"key": "v", "compute": {"op": "rate", "field": "x"}},
    {"key": "v", "compute": {"op": "delta", "field": "x"}},
    {"key": "v", "compute": {"op": "forecast_days", "total": "t", "free": "f"}},
]  # fmt: skip


@pytest.mark.parametrize(("channel", "value"), AGGREGATE, ids=["count", "count_where", "sum"])
def test_aggregates_read_zero_on_no_rows(channel: dict[str, Any], value: float) -> None:
    ev = _eval([channel], [], warning_max=0)
    assert (ev.status, ev.channels[0].value) == ("up", value), ev.message
    assert NO_ROWS not in (ev.message or "")


@pytest.mark.parametrize(
    "channel", ROW_READERS, ids=lambda c: c.get("from") and "from" or c["compute"]["op"]
)
def test_row_readers_stay_no_data(channel: dict[str, Any]) -> None:
    ev = _eval([channel], [])
    assert (ev.status, ev.message) == ("unknown", NO_ROWS)


def test_mixed_channels_stay_no_data() -> None:
    ev = _eval([AGGREGATE[0][0], {"key": "v", "from": "x"}], [])
    assert (ev.status, ev.message) == ("unknown", NO_ROWS)


def test_rows_present_unchanged() -> None:
    rows = [{"type": "error", "x": 3}, {"type": "warning", "x": 4}]
    ev = _eval([AGGREGATE[1][0]], rows, warning_max=0)
    assert (ev.status, ev.channels[0].value) == ("warning", 1.0)
    ev = _eval([{"key": "v", "from": "x"}], rows)
    assert ev.channels[0].value == 3.0


def test_which_shipped_sensors_change() -> None:
    """Only aggregate-only scalar sensors evaluate on no rows; the S1 / S2 templates' others are
    untouched (a review list: a new entry here is a deliberate change)."""
    reg = registry.build(registry.BUILTIN_DIR, None)
    changed = sorted(
        f"{t['id']}.{s['id']}"
        for t in reg.service_templates
        for s in t.get("sensors") or []
        if writer.aggregates_only(s["channels"])
    )
    assert changed == [
        # S6: an endpoint / organisation that answers no row is down; 0 Exchange events is data
        "exchange_endpoints.autodiscover",
        "exchange_endpoints.ews",
        "exchange_endpoints.owa",
        "exchange_org.organisation",
        "exchange_server.events",
        # [1.11 stage E] counts over rows: 0 running VMs / 0 failed units is data
        "hyperv_host.running",
        "linux_server.failed_units",
        "mssql_instance.instance",  # S5: an instance that answers no `about` row is down
        "netapp_ontap.ems",  # S2: the EMS error count, the same defect (0 events is data)
        "sharepoint_server.sp_events",  # S7: SharePoint error / warning counts, 0 events is data
        "windows_app_generic.eventlog",
        "windows_app_generic.processes",
        "windows_failover_cluster.cluster_events",  # S4: error / warning counts, 0 events is data
        # owner's DAG preview (v2): quorum counts the nodes (MSCluster_Node) — a node query that
        # answers no node is down (down_min 1); a failed query still says "no data"
        "windows_failover_cluster.quorum",
        "windows_server.eventlog_application",
        "windows_server.eventlog_system",
    ], changed


# owner finding 7 (ONTAP 9.12.1P5): one failing query never puts an unrelated sensor in error
def test_a_failed_job_does_not_hide_a_query_that_answered() -> None:
    from netmon.infra.collector.interface import CollectError

    res = CollectResult(
        "j", "storage_api", 1, "2026-12-04T10:00:00Z", "2026-12-04T10:00:01Z", "failed",
        results=[QueryResult("ems", 7, "error", message="HTTP 400: bad time"),
                 QueryResult("about", 7, "ok", rows=[{"name": "c1"}])],
        error=CollectError("query", "protocol", "HTTP 400: bad time"),
    )  # fmt: skip
    chans = [{"key": "reachable", "compute": {"op": "count"}, "down_min": 1}]
    t = writer.Target(1, "sensor", "about", 7, {"id": "cluster", "channels": chans})
    ev = writer.evaluate_target(t, writer.WriteItem(res, [t]), [_row("reachable")], {})
    assert ev.ok and ev.status == "up" and "bad time" not in ev.message, ev
    # the failed query's own sensor: "No data: collection failed (<why>)", as before
    t2 = writer.Target(2, "sensor", "ems", 7, {"id": "ems", "channels": chans})
    ev2 = writer.evaluate_target(t2, writer.WriteItem(res, [t2]), [_row("reachable")], {})
    assert (
        ev2.status == "unknown" and ev2.message == "No data: collection failed (HTTP 400: bad time)"
    )
    # a job that failed before any query (no result of this query): as before
    res3 = CollectResult(
        "j", "storage_api", 1, "2026-12-04T10:00:00Z", "2026-12-04T10:00:01Z", "failed",
        results=[], error=CollectError("connect", "timeout", "connect timed out"),
    )  # fmt: skip
    ev3 = writer.evaluate_target(t, writer.WriteItem(res3, [t]), [_row("reachable")], {})
    assert ev3.status == "unknown" and "connect timed out" in ev3.message, ev3
