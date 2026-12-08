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


# ---------------------------------------------- S2-08 follow-up: `format` and `{join: {key}}`
@pytest.mark.parametrize(
    ("conv", "value", "record", "want"),
    [
        ({"format": "{/svm/name}:{}"}, "vol1", {"svm": {"name": "svm1"}}, "svm1:vol1"),
        ({"format": "{/node/name}:{}"}, "e0a", {"node": {"name": "n1"}}, "n1:e0a"),
        ({"format": "{/a}-{/b}"}, None, {"a": 1, "b": True}, "1-true"),
        ({"format": "{/svm/name}:{}"}, "vol1", {}, None),  # a part absent
        ({"format": "{/svm/name}:{}"}, "vol1", {"svm": {"name": None}}, None),
        ({"format": "{/svm}:{}"}, "vol1", {"svm": {"name": "x"}}, None),  # not a scalar
        ({"format": "{/svm/name}:{}"}, None, {"svm": {"name": "svm1"}}, None),
        ({"join": {"key": "name"}}, [{"name": "a1"}, {"name": "a2"}], {}, "a1,a2"),
        ({"join": {"key": "name"}}, [{"name": "a1"}], {}, "a1"),
        (
            {"join": {"key": "name"}},
            [{"uuid": "u"}, {"name": {"x": 1}}, "s", {"name": "a"}],
            {},
            "a",
        ),
        (
            {"join": {"key": "name"}},
            [{"name": str(i)} for i in range(20)],
            {},
            ",".join(str(i) for i in range(16)),
        ),
        ({"join": {"key": "name"}}, "a1", {}, None),
        ({"join": {"key": "name"}}, None, {}, None),
    ],
)
def test_format_and_join_key(conv: Any, value: Any, record: Any, want: Any) -> None:
    assert convert.apply(conv, value, record) == want


def _extract_of(*items: dict[str, Any]) -> list[dict[str, Any]]:
    return rest_get.validate_fields(
        {
            "path": "/api/storage/volumes",
            "select": ["name", "svm.name", "aggregates.name"],
            "rows": "/records",
            "extract": list(items),
            "login": "basic",
        },
        "q",
    ).fields["extract"]


def test_svm_qualified_labels_and_flexgroup_tiers() -> None:
    """Two SVMs each with a `vol1` get two labels; a FlexGroup names all its local tiers; a
    record without its SVM gives a null label, counted (never silent)."""
    extract = _extract_of(
        {"field": "name", "json_pointer": "/name"},
        {"field": "full_name", "json_pointer": "/name", "convert": {"format": "{/svm/name}:{}"}},
        {
            "field": "aggregates",
            "json_pointer": "/aggregates",
            "convert": {"join": {"key": "name"}},
        },
    )
    recs = [
        {"name": "vol1", "svm": {"name": "svm1"}, "aggregates": [{"name": "aggr1"}]},
        {
            "name": "vol1",
            "svm": {"name": "svm2"},
            "aggregates": [{"name": "aggr1"}, {"name": "aggr2"}],
        },
        {"name": "vol9"},
    ]
    failed: dict[str, int] = {}
    rows = [rest_get.extract_row(r, extract, 1024, failed) for r in recs]
    assert [r["full_name"] for r in rows] == ["svm1:vol1", "svm2:vol1", None]
    assert [r["aggregates"] for r in rows] == ["aggr1", "aggr1,aggr2", None]
    assert failed == {"full_name": 1}
    assert rest_get.conversion_message(failed, extract) == (
        "1 value could not be converted: full_name (format) 1"
    )


@pytest.mark.parametrize(
    ("conv", "message"),
    [
        ({"format": "plain"}, "a format names {} or {/pointer}"),
        ({"format": ""}, None),
        ({"format": "{svm}:{}"}, "{ and } only around {} or {/pointer}"),
        ({"format": "{/a}{/b}{/c}{/d}{/e}"}, "at most 4 pointers"),
        ({"format": "{/a~2}:{}"}, "~ must be followed by 0 or 1"),
        ({"format": "{/svm/password}:{}"}, "password"),
        ({"format": "x" * 201 + "{}"}, None),
        ({"join": {}}, "missing key: key"),
        ({"join": {"key": "Name"}}, "field must match"),
        ({"join": {"key": "token"}}, "token"),
        ({"join": {"key": "name", "x": 1}}, "unknown key: x"),
        ({"format": "{}", "scale": 1}, "one conversion"),
    ],
)
def test_format_and_join_key_load_errors(conv: Any, message: str | None) -> None:
    from netmon.infra.kinds.base import KindFieldError

    with pytest.raises(KindFieldError) as e:
        _extract_of({"field": "n", "json_pointer": "/name", "convert": conv})
    assert e.value.path.startswith("q.extract[0].convert"), e.value.path
    if message is not None:
        assert message in e.value.message, e.value.message


def test_format_and_join_key_normalised() -> None:
    ex = _extract_of(
        {"field": "a", "json_pointer": "/name", "convert": {"format": "{/svm/name}:{}"}},
        {"field": "b", "json_pointer": "/aggregates", "convert": {"join": {"key": "name"}}},
    )
    assert ex[0]["convert"] == {"format": "{/svm/name}:{}"}
    assert ex[1]["convert"] == {"join": {"key": "name"}}


# ---------------------------------------------- owner finding 2026-12-07: `{map: {...}}`
@pytest.mark.parametrize(
    ("value", "want"),
    [
        ("not_possible", False),
        ("not_attempted", True),
        ("in_takeover", None),  # not listed: null (a defined null, not "unconvertible")
        (None, None),
        (True, "yes"),  # a boolean matches its text key
        (3, "three"),
        ({"x": 1}, None),  # not a scalar
    ],
)
def test_map(value: Any, want: Any) -> None:
    conv = {"map": {"not_possible": False, "not_attempted": True, "true": "yes", "3": "three"}}
    assert convert.apply(conv, value, {}) == want
    assert not convert.failed(conv, value, convert.apply(conv, value, {}))


def test_map_load_and_errors() -> None:
    from netmon.infra.kinds.base import KindFieldError

    ex = _extract_of(
        {"field": "p", "json_pointer": "/s", "convert": {"map": {"a": True, True: 1, 2: None}}}
    )
    assert ex[0]["convert"] == {"map": {"a": True, "true": 1, "2": None}}
    for bad, message in (
        ({"map": {}}, "1-32 entries"),
        ({"map": {f"k{i}": 1 for i in range(33)}}, "1-32 entries"),
        ({"map": {"a": [1]}}, "a boolean, a number, a text or null"),
        ({"map": {"a": "x" * 129}}, "a boolean, a number, a text or null"),
        ({"map": "a"}, "must be a mapping"),
    ):
        with pytest.raises(KindFieldError) as e:
            _extract_of({"field": "n", "json_pointer": "/name", "convert": bad})
        assert message in e.value.message, (bad, e.value.message)


# ---------------------------------------------- owner finding 2026-12-07: `format` alternatives
@pytest.mark.parametrize(
    ("value", "record", "want"),
    [
        ("data1", {"svm": {"name": "svm1"}}, "svm1:data1"),  # an SVM LIF: as before
        ("n1_clus1", {}, "n1_clus1"),  # a cluster-scoped LIF (no svm): the next alternative
        ("n1_clus1", {"svm": {"name": None}}, "n1_clus1"),
        (None, {}, None),  # every alternative needs the value
    ],
)
def test_format_alternatives(value: Any, record: Any, want: Any) -> None:
    conv = {"format": ["{/svm/name}:{}", "{}"]}
    got = convert.apply(conv, value, record)
    assert got == want
    assert convert.failed(conv, value, got) is (value is not None and want is None)


def test_format_alternatives_load() -> None:
    from netmon.infra.kinds.base import KindFieldError

    ex = _extract_of(
        {"field": "a", "json_pointer": "/name", "convert": {"format": ["{/svm/name}:{}", "{}"]}}
    )
    assert ex[0]["convert"] == {"format": ["{/svm/name}:{}", "{}"]}
    for bad, message in (
        ([], "1-3 formats"),
        (["{}", "{}", "{}", "{}"], "1-3 formats"),
        (["{}", "plain"], "a format names {} or {/pointer}"),
        (["{}", "{/svm/password}"], "password"),
    ):
        with pytest.raises(KindFieldError) as e:
            _extract_of({"field": "n", "json_pointer": "/name", "convert": {"format": bad}})
        assert message in e.value.message, (bad, e.value.message)
