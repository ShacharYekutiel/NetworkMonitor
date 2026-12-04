"""[infra-S2] S2-02 `rest_get` field conversions (architecture § IT.7.2): pure tables for
`duration_s`, `scale`, `present`, `join`, `first` and `pct_of`, and the executor applying them."""

from __future__ import annotations

from typing import Any

import pytest

from netmon.infra.kinds import rest_get
from netmon.infra.rest import convert


@pytest.mark.parametrize(
    ("value", "want"),
    [
        ("PT0S", 0),
        ("PT15S", 15),
        ("PT1H30M", 5400),
        ("P1DT2H", 93600),
        ("P3D", 259200),
        ("PT0.5S", 0.5),
        ("PT1M1.5S", 61.5),
        ("P", None),
        ("PT", None),
        ("P1D T2H", None),
        ("1H", None),
        ("P1W", 604800),
        ("P2W1D", 1296000),
        ("P1M", None),
        ("P1Y", None),
        ("-PT1S", None),
        ("", None),
        (None, None),
        (60, None),
    ],
)
def test_duration_s(value: Any, want: Any) -> None:
    assert convert.duration_s(value) == want


@pytest.mark.parametrize(
    ("conv", "value", "record", "want"),
    [
        ({"scale": 0.001}, 2500, {}, 2.5),
        ({"scale": 0.001}, "2500", {}, 2.5),
        ({"scale": 2}, None, {}, None),
        ({"scale": 2}, "x", {}, None),
        ({"scale": 2}, True, {}, None),
        ("present", "x", {}, True),
        ("present", 0, {}, True),
        ("present", None, {}, False),
        ("join", ["a", "b", None, 3], {}, "a,b,3"),
        ("join", [str(i) for i in range(20)], {}, ",".join(str(i) for i in range(16))),
        ("join", "already", {}, "already"),
        ("first", ["x", "y"], {}, "x"),
        ("first", [], {}, None),
        ("first", "x", {}, None),
        ({"pct_of": {"whole": "/s/size"}}, 25, {"s": {"size": 200}}, 12.5),
        ({"pct_of": {"whole": "/s/size"}}, 25, {"s": {"size": 0}}, None),
        ({"pct_of": {"whole": "/s/size"}}, 25, {"s": {"size": -5}}, None),
        ({"pct_of": {"whole": "/s/size"}}, 25, {"s": {}}, None),
        ({"pct_of": {"whole": "/s/size"}}, None, {"s": {"size": 10}}, None),
        ("duration_s", "PT2M", {}, 120),
    ],
)
def test_apply(conv: Any, value: Any, record: Any, want: Any) -> None:
    assert convert.apply(conv, value, record) == want


def test_extract_row_applies_conversions() -> None:
    extract = rest_get.validate_fields(
        {
            "path": "/api/snapmirror/relationships",
            "select": ["lag_time", "healthy", "source.path"],
            "rows": "/records",
            "extract": [
                {"field": "lag_s", "json_pointer": "/lag_time", "convert": "duration_s"},
                {"field": "healthy", "json_pointer": "/healthy"},
                {"field": "has_reason", "json_pointer": "/unhealthy_reason", "convert": "present"},
                {"field": "reasons", "json_pointer": "/reasons", "convert": "join"},
                {"field": "agg", "json_pointer": "/aggregates", "convert": "first"},
                {"field": "lat_ms", "json_pointer": "/latency", "convert": {"scale": 0.001}},
            ],
            "login": "basic",
        },
        "q",
    ).fields["extract"]
    rec = {
        "lag_time": "P3DT1H",
        "healthy": False,
        "reasons": ["a", "b"],
        "aggregates": [{"name": "aggr1"}],
        "latency": 1500,
    }
    row = rest_get.extract_row(rec, extract, 1024)
    assert row == {
        "lag_s": 262800,
        "healthy": False,
        "has_reason": False,
        "reasons": "a,b",
        "agg": '{"name":"aggr1"}',
        "lat_ms": 1.5,
    }


def test_unconvertible_values_are_counted_never_silent() -> None:
    """Lead ruling on S2-02 reading 1: a value present but not convertible (a month / year /
    negative duration, a non-number to scale) is null **and** counted in the result's note."""
    assert convert.failed("duration_s", "P1Y", None)
    assert not convert.failed("duration_s", None, None)  # absent: not a conversion failure
    assert not convert.failed({"pct_of": {"whole": "/w"}}, 5, None)  # a zero whole: defined null
    assert convert.failed({"scale": 2}, "x", None)
    extract = rest_get.validate_fields(
        {
            "path": "/api/snapmirror/relationships",
            "select": ["lag_time"],
            "rows": "/records",
            "extract": [
                {"field": "lag_s", "json_pointer": "/lag_time", "convert": "duration_s"},
                {"field": "lat_ms", "json_pointer": "/latency", "convert": {"scale": 0.001}},
            ],
            "login": "basic",
        },
        "q",
    ).fields["extract"]
    failed: dict[str, int] = {}
    recs = [{"lag_time": "P1Y"}, {"lag_time": "-PT5S", "latency": "n/a"}, {"lag_time": "PT5S"}, {}]
    rows = [rest_get.extract_row(r, extract, 1024, failed) for r in recs]
    assert [r["lag_s"] for r in rows] == [None, None, 5, None]
    assert failed == {"lag_s": 2, "lat_ms": 1}
    assert rest_get.conversion_message(failed, extract) == (
        "3 values could not be converted: lag_s (duration_s) 2, lat_ms (scale) 1"
    )
    assert rest_get.conversion_message({}, extract) is None


async def test_the_result_carries_the_note() -> None:
    import httpx

    from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery

    def h(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"records": [{"lag_time": "P1M"}, {"lag_time": "PT1M"}]})

    s = rest_get.RestSession()
    await s.open(DeviceRef(1, "c", "h.test", None), {"username": "u", "password": "p"})
    assert s.client is not None
    await s.client.aclose()
    s.client = httpx.AsyncClient(transport=httpx.MockTransport(h))
    f = rest_get.validate_fields(
        {
            "path": "/api/snapmirror/relationships",
            "select": ["lag_time"],
            "rows": "/records",
            "extract": [{"field": "lag_s", "json_pointer": "/lag_time", "convert": "duration_s"}],
            "login": "basic",
        },
        "q",
    ).fields
    r = await rest_get.execute(s, ResolvedQuery(1, "sm", "rest_get", f), ExecCtx())
    await s.close()
    assert r.status == "ok" and [x["lag_s"] for x in r.rows] == [None, 60]
    assert r.message == "1 value could not be converted: lag_s (duration_s) 1"
