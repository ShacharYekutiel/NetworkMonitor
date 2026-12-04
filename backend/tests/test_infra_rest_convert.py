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
        ("P1W", None),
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
