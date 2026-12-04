"""[dash-D1] D1-B2: the definition validator / normaliser (pure), table-driven.

Every error code of data-model § [dash-D1] Definition at least once, every default filled,
overlap detection, mobile order rules, size / nesting caps, the F0-only binding kinds refused
before [infra-F0] (and accepted with the F0 switch on)."""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from netmon.dashboards import builtin
from netmon.dashboards.definition import (
    MAX_ISSUES,
    Context,
    DefinitionInvalid,
    empty_definition,
    validate,
)

BASE = ("body", "definition")
F0 = Context(infra_bindings=True)
# [infra-F0] F0-06 turned INFRA_BINDINGS_AVAILABLE on; the main case table keeps checking the
# build without infrastructure bindings (the "before F0" cases) through an explicit context
PRE_F0 = Context(infra_bindings=False)


def W(wid: str, wtype: str, x: int = 0, y: int = 0, w: int = 3, h: int = 2, **kw: Any) -> dict:  # type: ignore[type-arg]
    bind: Any = {
        "value": {"sensor": {"sensor_id": 1}},
        "gauge": {"sensor": {"sensor_id": 1, "channel": "used_pct"}},
        "status_grid": {"selector": {"of": "devices"}},
        "status_list": {"selector": {"of": "sensors"}},
        "table": {"selector": {"of": "sensors"}},
        "chart": {"series": [{"sensor_id": 1, "channel": "in_bps"}]},
        "top_n": {"selector": {"of": "sensors", "channel": "latency_ms"}},
        "text": None,
        "builtin": {"builtin": {"block": "problems"}},
    }[wtype]
    out = {"id": wid, "type": wtype, "x": x, "y": y, "w": w, "h": h, "bind": bind}
    out.update(kw)
    return out


def doc(*widgets: dict, **kw: Any) -> dict:  # type: ignore[type-arg]
    return {"schema": 1, "widgets": list(widgets), **kw}


def errors(d: Any, ctx: Context | None = None) -> list[tuple[tuple, str]]:  # type: ignore[type-arg]
    with pytest.raises(DefinitionInvalid) as exc:
        validate(d, ctx)
    out = []
    for item in exc.value.details():
        loc = tuple(item["loc"])
        assert loc[:2] == BASE, loc
        assert item["msg"]
        out.append((loc[2:], item["code"]))
    return out


# ------------------------------------------------------------------ defaults / normal form
def test_minimal_document_is_filled() -> None:
    assert validate({"schema": 1}) == empty_definition()
    assert empty_definition() == {
        "schema": 1,
        "variables": [],
        "widgets": [],
        "mobile": {"order": None, "heights": {}},
    }


def test_every_default_filled_for_every_type() -> None:
    types = [
        "value",
        "gauge",
        "status_grid",
        "status_list",
        "table",
        "chart",
        "top_n",
        "text",
        "builtin",
    ]
    widgets = [W(f"w{i}", t, x=0, y=i * 2) for i, t in enumerate(types)]
    out = validate(doc(*widgets, variables=[{"key": "dev", "type": "device", "label": "Device"}]))
    by = {w["type"]: w for w in out["widgets"]}
    assert by["value"]["options"] == {"sparkline": True, "decimals": None}
    assert by["value"]["bind"] == {"sensor": {"sensor_id": 1, "channel": None}}
    assert by["value"]["title"] is None
    assert by["gauge"]["options"] == {"min": None, "max": None}
    assert by["status_grid"]["options"] == {"group_by": "none", "show_counts": True}
    assert by["status_grid"]["bind"] == {
        "selector": {
            "of": "devices",
            "scope": None,
            "sensor_types": [],
            "name_regex": None,
            "status": [],
            "channel": None,
            "template": None,
        }
    }
    assert by["status_list"]["options"] == {
        "limit": 50,
        "include_acknowledged": True,
        "sort": "problems_first",
        "show": "all",  # absent = all: stored / exported definitions keep their behaviour
    }
    assert by["table"]["options"] == {
        "columns": ["name", "device", "status", "value", "since"],
        "page_size": 25,
        "sort": {"col": "status", "dir": "desc"},
    }
    assert by["chart"]["options"] == {
        "range": "24h",
        "top": None,
        "order": "desc",
        "stacked": False,
    }
    assert by["chart"]["bind"] == {"series": [{"sensor_id": 1, "channel": "in_bps"}]}
    assert by["top_n"]["options"] == {"n": 10, "order": "desc"}
    assert by["text"]["options"] == {"markdown": ""} and by["text"]["bind"] is None
    assert by["builtin"]["options"] == {}
    assert by["builtin"]["bind"] == {"builtin": {"block": "problems", "scope": None}}
    assert out["variables"] == [
        {
            "key": "dev",
            "type": "device",
            "label": "Device",
            "default": None,
            "filter": {"group_id": None},
        }
    ]
    assert out["mobile"] == {"order": None, "heights": {}}
    # normalising is idempotent: the stored form validates to itself
    assert validate(out) == out


def test_widgets_sorted_by_reading_order() -> None:
    out = validate(
        doc(W("c", "text", x=0, y=5), W("b", "text", x=6, y=0), W("a", "text", x=0, y=0))
    )
    assert [w["id"] for w in out["widgets"]] == ["a", "b", "c"]


def test_overview_constant_is_normalised() -> None:
    assert validate(builtin.OVERVIEW) == builtin.OVERVIEW


def test_l10n_and_variable_defaults() -> None:
    out = validate(
        doc(
            W("t", "text", title={"en": "Hello"}),
            W("u", "text", x=3, title={"en": "A", "he": "ב"}),
            W("v", "text", x=6, title="plain"),
            variables=[
                {
                    "key": "g",
                    "type": "group",
                    "label": {"en": "Group"},
                    "default": 4,
                    "filter": {"parent_group_id": 2},
                },
                {
                    "key": "d2",
                    "type": "device",
                    "label": "D",
                    "default": 0,
                    "filter": {"group_id": None},
                },
            ],
        )
    )
    titles = {w["id"]: w["title"] for w in out["widgets"]}
    assert titles == {
        "t": {"en": "Hello", "he": "Hello"},
        "u": {"en": "A", "he": "ב"},
        "v": "plain",
    }
    assert out["variables"][0] == {
        "key": "g",
        "type": "group",
        "label": {"en": "Group", "he": "Group"},
        "default": 4,
        "filter": {"parent_group_id": 2},
    }
    assert out["variables"][1]["default"] == 0  # unresolved import reference


def test_selector_normalisation() -> None:
    out = validate(
        doc(
            W(
                "s",
                "table",
                bind={
                    "selector": {
                        "of": "sensors",
                        "scope": {"group_id": 3},
                        "sensor_types": ["ping", "ping", "http"],
                        "name_regex": "^core-.*",
                        "status": ["down", "warning", "down"],
                        "channel": "latency_ms",
                    }
                },
                options={"columns": ["name", "address"], "page_size": 100, "sort": {"col": "name"}},
            )
        )
    )
    w = out["widgets"][0]
    sel = w["bind"]["selector"]
    assert sel["sensor_types"] == ["ping", "http"] and sel["status"] == ["down", "warning"]
    assert sel["scope"] == {"group_id": 3}
    assert w["options"]["sort"] == {"col": "name", "dir": "desc"}


def test_scopes_and_variables() -> None:
    variables = [
        {"key": "dev", "type": "device", "label": "D"},
        {"key": "grp", "type": "group", "label": "G"},
    ]
    out = validate(
        doc(
            W("a", "status_grid", bind={"selector": {"of": "sensors", "scope": {"var": "dev"}}}),
            W(
                "b",
                "status_grid",
                x=3,
                bind={"selector": {"of": "devices", "scope": {"var": "grp"}}},
            ),
            W(
                "c",
                "status_grid",
                x=6,
                bind={"selector": {"of": "groups", "scope": {"device_id": 9}}},
            ),
            W(
                "d",
                "builtin",
                x=9,
                bind={"builtin": {"block": "problems", "scope": {"group_id": 2}}},
            ),
            variables=variables,
        )
    )
    assert [w["bind"] for w in out["widgets"]][3] == {
        "builtin": {"block": "problems", "scope": {"group_id": 2}}
    }


def test_mobile_rules() -> None:
    d = doc(
        W("a", "text"),
        W("b", "text", x=3),
        mobile={"order": ["b"], "heights": {"a": 4, "gone": 7}},
    )
    out = validate(d)
    # order is a permutation of a subset (missing widgets are appended by the renderer);
    # heights of removed widgets are dropped on save
    assert out["mobile"] == {"order": ["b"], "heights": {"a": 4}}
    assert validate(doc(W("a", "text"), mobile=None))["mobile"] == {"order": None, "heights": {}}
    assert validate(doc(W("a", "text"), mobile={}))["mobile"] == {"order": None, "heights": {}}


def test_text_markdown_limit_is_bytes() -> None:
    ok = "א" * 2048  # 4096 bytes in UTF-8
    validate(doc(W("t", "text", options={"markdown": ok})))
    assert errors(doc(W("t", "text", options={"markdown": ok + "a"}))) == [
        (("widgets", 0, "options", "markdown"), "text_too_long")
    ]


def test_gauge_and_chart_valid_options() -> None:
    validate(doc(W("g", "gauge", options={"min": 0, "max": 99.5})))
    validate(doc(W("g", "gauge", options={"min": None, "max": 10})))
    validate(
        doc(
            W(
                "c",
                "chart",
                bind={"selector": {"of": "sensors", "channel": "in_bps"}},
                options={"range": "90d", "top": 8, "order": "asc", "stacked": True},
            )
        )
    )
    validate(doc(W("v", "value", options={"decimals": 6, "sparkline": False})))
    validate(
        doc(
            W(
                "s",
                "status_grid",
                bind={"selector": {"of": "sensors"}},
                options={"group_by": "device", "show_counts": False},
            )
        )
    )


# ------------------------------------------------------------------ errors, table-driven
def _var(**kw: Any) -> dict:  # type: ignore[type-arg]
    return {"key": "dev", "type": "device", "label": "Device", **kw}


ERROR_CASES: list[tuple[str, Any, list[tuple[tuple, str]]]] = [  # type: ignore[type-arg]
    # top level
    ("not an object", [], [((), "invalid_value")]),
    ("schema missing", {"widgets": []}, [(("schema",), "missing_key")]),
    ("schema 2", {"schema": 2}, [(("schema",), "schema_unsupported")]),
    ("schema bool", {"schema": True}, [(("schema",), "schema_unsupported")]),
    ("unknown top key", {"schema": 1, "title": "x"}, [(("title",), "unknown_key")]),
    ("variables not list", {"schema": 1, "variables": {}}, [(("variables",), "invalid_value")]),
    ("widgets not list", {"schema": 1, "widgets": "x"}, [(("widgets",), "invalid_value")]),
    # variables
    (
        "too many variables",
        doc(variables=[_var(key=f"v{i}") for i in range(4)]),
        [(("variables",), "too_many_variables")],
    ),
    ("variable not object", doc(variables=[3]), [(("variables", 0), "invalid_value")]),
    (
        "variable missing keys",
        doc(variables=[{}]),
        [
            (("variables", 0, "key"), "missing_key"),
            (("variables", 0, "type"), "missing_key"),
            (("variables", 0, "label"), "missing_key"),
        ],
    ),
    (
        "variable bad key",
        doc(variables=[_var(key="Dev")]),
        [(("variables", 0, "key"), "invalid_value")],
    ),
    (
        "variable key not str",
        doc(variables=[_var(key=5)]),
        [(("variables", 0, "key"), "invalid_value")],
    ),
    (
        "variable key duplicate",
        doc(variables=[_var(), _var(type="group")]),
        [(("variables", 1, "key"), "variable_key_duplicate")],
    ),
    (
        "variable type unknown",
        doc(variables=[_var(type="site")]),
        [(("variables", 0, "type"), "variable_type_unknown")],
    ),
    (
        "variable type binding before F0",
        doc(variables=[_var(type="binding", filter={"template": "t"})]),
        [(("variables", 0, "type"), "variable_type_unknown")],
    ),
    (
        "variable label empty",
        doc(variables=[_var(label="")]),
        [(("variables", 0, "label"), "invalid_value")],
    ),
    (
        "variable label too long",
        doc(variables=[_var(label="x" * 65)]),
        [(("variables", 0, "label"), "invalid_value")],
    ),
    (
        "variable label number",
        doc(variables=[_var(label=3)]),
        [(("variables", 0, "label"), "invalid_value")],
    ),
    (
        "variable label l10n without en",
        doc(variables=[_var(label={"he": "x"})]),
        [(("variables", 0, "label", "en"), "missing_key")],
    ),
    (
        "variable label l10n unknown key",
        doc(variables=[_var(label={"en": "x", "fr": "y"})]),
        [(("variables", 0, "label", "fr"), "unknown_key")],
    ),
    (
        "variable label l10n he empty",
        doc(variables=[_var(label={"en": "x", "he": ""})]),
        [(("variables", 0, "label", "he"), "invalid_value")],
    ),
    (
        "variable default negative",
        doc(variables=[_var(default=-1)]),
        [(("variables", 0, "default"), "invalid_value")],
    ),
    (
        "variable default bool",
        doc(variables=[_var(default=True)]),
        [(("variables", 0, "default"), "invalid_value")],
    ),
    (
        "device filter unknown key",
        doc(variables=[_var(filter={"parent_group_id": 1})]),
        [(("variables", 0, "filter", "parent_group_id"), "unknown_key")],
    ),
    (
        "device filter bad id",
        doc(variables=[_var(filter={"group_id": "x"})]),
        [(("variables", 0, "filter", "group_id"), "invalid_value")],
    ),
    (
        "group filter bad id",
        doc(variables=[_var(type="group", filter={"parent_group_id": 1.5})]),
        [(("variables", 0, "filter", "parent_group_id"), "invalid_value")],
    ),
    (
        "filter not object",
        doc(variables=[_var(filter=[])]),
        [(("variables", 0, "filter"), "invalid_value")],
    ),
    (
        "variable unknown key",
        doc(variables=[_var(scope=1)]),
        [(("variables", 0, "scope"), "unknown_key")],
    ),
    # widgets: common keys
    (
        "too many widgets",
        doc(*[W(f"w{i}", "text", x=0, y=i, h=1) for i in range(61)]),
        [(("widgets",), "too_many_widgets")],
    ),
    ("widget not object", doc(5), [(("widgets", 0), "invalid_value")]),
    (
        "widget missing keys",
        doc({"bind": None}),
        [
            (("widgets", 0, "id"), "missing_key"),
            (("widgets", 0, "type"), "missing_key"),
            (("widgets", 0, "x"), "missing_key"),
            (("widgets", 0, "y"), "missing_key"),
            (("widgets", 0, "w"), "missing_key"),
            (("widgets", 0, "h"), "missing_key"),
        ],
    ),
    (
        "widget unknown key",
        doc(W("a", "text", color="red")),
        [(("widgets", 0, "color"), "unknown_key")],
    ),
    ("widget bad id", doc(W("A", "text")), [(("widgets", 0, "id"), "invalid_value")]),
    ("widget id too long", doc(W("a" * 33, "text")), [(("widgets", 0, "id"), "invalid_value")]),
    (
        "widget id duplicate",
        doc(W("a", "text"), W("a", "text", x=3)),
        [(("widgets", 1, "id"), "widget_id_duplicate")],
    ),
    (
        "widget type unknown",
        doc({"id": "a", "type": "map", "x": 0, "y": 0, "w": 1, "h": 1}),
        [(("widgets", 0, "type"), "widget_type_unknown")],
    ),
    (
        "x out of grid",
        doc(W("a", "text", x=12, w=1)),
        [(("widgets", 0, "x"), "widget_out_of_grid")],
    ),
    ("x negative", doc(W("a", "text", x=-1)), [(("widgets", 0, "x"), "widget_out_of_grid")]),
    ("w zero", doc(W("a", "text", w=0)), [(("widgets", 0, "w"), "widget_out_of_grid")]),
    ("w 13", doc(W("a", "text", w=13)), [(("widgets", 0, "w"), "widget_out_of_grid")]),
    ("x + w > 12", doc(W("a", "text", x=10, w=3)), [(("widgets", 0, "w"), "widget_out_of_grid")]),
    ("y too big", doc(W("a", "text", y=10000)), [(("widgets", 0, "y"), "widget_out_of_grid")]),
    ("h 49", doc(W("a", "text", h=49)), [(("widgets", 0, "h"), "widget_out_of_grid")]),
    ("h 0", doc(W("a", "text", h=0)), [(("widgets", 0, "h"), "widget_out_of_grid")]),
    ("x not int", doc(W("a", "text", x="1")), [(("widgets", 0, "x"), "invalid_value")]),
    ("h bool", doc(W("a", "text", h=True)), [(("widgets", 0, "h"), "invalid_value")]),
    (
        "overlap",
        doc(W("a", "text", x=0, y=0, w=4, h=2), W("b", "text", x=3, y=1, w=2, h=2)),
        [(("widgets", 0), "widget_overlap"), (("widgets", 1), "widget_overlap")],
    ),
    ("title empty", doc(W("a", "text", title="")), [(("widgets", 0, "title"), "invalid_value")]),
    (
        "title too long",
        doc(W("a", "text", title="x" * 129)),
        [(("widgets", 0, "title"), "invalid_value")],
    ),
    (
        "title l10n not object",
        doc(W("a", "text", title=[])),
        [(("widgets", 0, "title"), "invalid_value")],
    ),
    # bindings
    (
        "value without bind",
        doc(W("a", "value", bind=None)),
        [(("widgets", 0, "bind"), "binding_missing")],
    ),
    (
        "value empty bind",
        doc(W("a", "value", bind={})),
        [(("widgets", 0, "bind"), "binding_missing")],
    ),
    (
        "value bind missing key",
        doc({"id": "a", "type": "value", "x": 0, "y": 0, "w": 1, "h": 1}),
        [(("widgets", 0, "bind"), "binding_missing")],
    ),
    (
        "bind not object",
        doc(W("a", "value", bind=[1])),
        [(("widgets", 0, "bind"), "invalid_value")],
    ),
    (
        "two binding kinds",
        doc(W("a", "value", bind={"sensor": {"sensor_id": 1}, "series": []})),
        [(("widgets", 0, "bind"), "invalid_value")],
    ),
    (
        "unknown binding kind",
        doc(W("a", "value", bind={"probe": {}})),
        [(("widgets", 0, "bind", "probe"), "unknown_key")],
    ),
    (
        "text with bind",
        doc(W("a", "text", bind={"sensor": {"sensor_id": 1}})),
        [(("widgets", 0, "bind", "sensor"), "binding_not_allowed")],
    ),
    (
        "selector on value",
        doc(W("a", "value", bind={"selector": {"of": "sensors"}})),
        [(("widgets", 0, "bind", "selector"), "binding_not_allowed")],
    ),
    (
        "view before F0",
        doc(
            W(
                "a",
                "table",
                bind={"view": {"template": "t", "view": "v", "scope": {"device_id": 1}}},
            )
        ),
        [(("widgets", 0, "bind", "view"), "binding_not_allowed")],
    ),
    (
        "template_sensor before F0",
        doc(
            W(
                "a",
                "value",
                bind={
                    "template_sensor": {"template": "t", "sensor": "s", "scope": {"device_id": 1}}
                },
            )
        ),
        [(("widgets", 0, "bind", "template_sensor"), "binding_not_allowed")],
    ),
    (
        "sensor missing id",
        doc(W("a", "value", bind={"sensor": {}})),
        [(("widgets", 0, "bind", "sensor", "sensor_id"), "missing_key")],
    ),
    (
        "sensor not object",
        doc(W("a", "value", bind={"sensor": 4})),
        [(("widgets", 0, "bind", "sensor"), "invalid_value")],
    ),
    (
        "sensor bad id",
        doc(W("a", "value", bind={"sensor": {"sensor_id": "x"}})),
        [(("widgets", 0, "bind", "sensor", "sensor_id"), "invalid_value")],
    ),
    (
        "sensor channel too long",
        doc(W("a", "value", bind={"sensor": {"sensor_id": 1, "channel": "c" * 65}})),
        [(("widgets", 0, "bind", "sensor", "channel"), "invalid_value")],
    ),
    (
        "sensor unknown key",
        doc(W("a", "value", bind={"sensor": {"sensor_id": 1, "unit": "ms"}})),
        [(("widgets", 0, "bind", "sensor", "unit"), "unknown_key")],
    ),
    (
        "series not list",
        doc(W("a", "chart", bind={"series": {}})),
        [(("widgets", 0, "bind", "series"), "invalid_value")],
    ),
    (
        "series empty",
        doc(W("a", "chart", bind={"series": []})),
        [(("widgets", 0, "bind", "series"), "invalid_value")],
    ),
    (
        "series too many",
        doc(W("a", "chart", bind={"series": [{"sensor_id": i} for i in range(1, 10)]})),
        [(("widgets", 0, "bind", "series"), "invalid_value")],
    ),
    (
        "series duplicate",
        doc(W("a", "chart", bind={"series": [{"sensor_id": 2, "channel": "c"}] * 2})),
        [(("widgets", 0, "bind", "series", 1), "invalid_value")],
    ),
    (
        "selector missing of",
        doc(W("a", "table", bind={"selector": {}})),
        [(("widgets", 0, "bind", "selector", "of"), "missing_key")],
    ),
    (
        "selector not object",
        doc(W("a", "table", bind={"selector": None})),
        [(("widgets", 0, "bind", "selector"), "invalid_value")],
    ),
    (
        "selector bad of",
        doc(W("a", "table", bind={"selector": {"of": "ports"}})),
        [(("widgets", 0, "bind", "selector", "of"), "invalid_value")],
    ),
    (
        "top_n of devices",
        doc(W("a", "top_n", bind={"selector": {"of": "devices", "channel": "x"}})),
        [
            (("widgets", 0, "bind", "selector", "of"), "invalid_value"),
            (("widgets", 0, "bind", "selector", "channel"), "invalid_value"),
        ],
    ),
    (
        "top_n without channel",
        doc(W("a", "top_n", bind={"selector": {"of": "sensors"}})),
        [(("widgets", 0, "bind", "selector", "channel"), "missing_key")],
    ),
    (
        "chart selector without channel and top",
        doc(W("a", "chart", bind={"selector": {"of": "sensors"}})),
        [
            (("widgets", 0, "bind", "selector", "channel"), "missing_key"),
            (("widgets", 0, "options", "top"), "missing_key"),
        ],
    ),
    (
        "sensor_types not list",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "sensor_types": "ping"}})),
        [(("widgets", 0, "bind", "selector", "sensor_types"), "invalid_value")],
    ),
    (
        "sensor_types unknown",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "sensor_types": ["warp"]}})),
        [(("widgets", 0, "bind", "selector", "sensor_types", 0), "invalid_value")],
    ),
    (
        "sensor_types on devices",
        doc(W("a", "table", bind={"selector": {"of": "devices", "sensor_types": ["ping"]}})),
        [(("widgets", 0, "bind", "selector", "sensor_types"), "invalid_value")],
    ),
    (
        "sensor_types more than 16",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "sensor_types": ["ping"] * 17}})),
        [(("widgets", 0, "bind", "selector", "sensor_types"), "invalid_value")],
    ),
    (
        "regex backreference",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "name_regex": r"(a)\1"}})),
        [(("widgets", 0, "bind", "selector", "name_regex"), "regex_invalid")],
    ),
    (
        "regex too long",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "name_regex": "a" * 201}})),
        [(("widgets", 0, "bind", "selector", "name_regex"), "regex_invalid")],
    ),
    (
        "regex empty",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "name_regex": ""}})),
        [(("widgets", 0, "bind", "selector", "name_regex"), "invalid_value")],
    ),
    (
        "status not list",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "status": "down"}})),
        [(("widgets", 0, "bind", "selector", "status"), "invalid_value")],
    ),
    (
        "status unknown",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "status": ["broken"]}})),
        [(("widgets", 0, "bind", "selector", "status", 0), "invalid_value")],
    ),
    (
        "selector template before F0",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "template": "t"}})),
        [(("widgets", 0, "bind", "selector", "template"), "binding_not_allowed")],
    ),
    (
        "scope not object",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "scope": 3}})),
        [(("widgets", 0, "bind", "selector", "scope"), "invalid_value")],
    ),
    (
        "scope two keys",
        doc(
            W(
                "a",
                "table",
                bind={"selector": {"of": "sensors", "scope": {"group_id": 1, "device_id": 2}}},
            )
        ),
        [(("widgets", 0, "bind", "selector", "scope"), "invalid_value")],
    ),
    (
        "scope unknown key",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "scope": {"site": 1}}})),
        [(("widgets", 0, "bind", "selector", "scope", "site"), "unknown_key")],
    ),
    (
        "scope bad id",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "scope": {"group_id": -2}}})),
        [(("widgets", 0, "bind", "selector", "scope", "group_id"), "invalid_value")],
    ),
    (
        "scope binding_id before F0",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "scope": {"binding_id": 1}}})),
        [(("widgets", 0, "bind", "selector", "scope", "binding_id"), "binding_not_allowed")],
    ),
    (
        "unknown variable",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "scope": {"var": "dev"}}})),
        [(("widgets", 0, "bind", "selector", "scope", "var"), "unknown_variable")],
    ),
    (
        "builtin unknown block",
        doc(W("a", "builtin", bind={"builtin": {"block": "weather"}})),
        [(("widgets", 0, "bind", "builtin", "block"), "invalid_value")],
    ),
    (
        "builtin missing block",
        doc(W("a", "builtin", bind={"builtin": {}})),
        [(("widgets", 0, "bind", "builtin", "block"), "missing_key")],
    ),
    (
        "builtin not object",
        doc(W("a", "builtin", bind={"builtin": "problems"})),
        [(("widgets", 0, "bind", "builtin"), "invalid_value")],
    ),
    (
        "builtin scope on unscoped block",
        doc(W("a", "builtin", bind={"builtin": {"block": "home_map", "scope": {"group_id": 1}}})),
        [(("widgets", 0, "bind", "builtin", "scope"), "invalid_value")],
    ),
    (
        "builtin scope device",
        doc(W("a", "builtin", bind={"builtin": {"block": "problems", "scope": {"device_id": 1}}})),
        [
            (("widgets", 0, "bind", "builtin", "scope", "device_id"), "unknown_key"),
            (("widgets", 0, "bind", "builtin", "scope", "group_id"), "missing_key"),
        ],
    ),
    (
        "builtin scope not object",
        doc(W("a", "builtin", bind={"builtin": {"block": "problems", "scope": 1}})),
        [(("widgets", 0, "bind", "builtin", "scope"), "invalid_value")],
    ),
    # options
    (
        "options not object",
        doc(W("a", "value", options=[])),
        [(("widgets", 0, "options"), "invalid_value")],
    ),
    (
        "value options unknown key",
        doc(W("a", "value", options={"color": 1})),
        [(("widgets", 0, "options", "color"), "unknown_key")],
    ),
    (
        "value decimals 7",
        doc(W("a", "value", options={"decimals": 7})),
        [(("widgets", 0, "options", "decimals"), "invalid_value")],
    ),
    (
        "value sparkline not bool",
        doc(W("a", "value", options={"sparkline": 1})),
        [(("widgets", 0, "options", "sparkline"), "invalid_value")],
    ),
    (
        "gauge min not number",
        doc(W("a", "gauge", options={"min": "0"})),
        [(("widgets", 0, "options", "min"), "invalid_value")],
    ),
    (
        "gauge min >= max",
        doc(W("a", "gauge", options={"min": 5, "max": 5})),
        [(("widgets", 0, "options", "max"), "invalid_value")],
    ),
    (
        "status_grid group_by",
        doc(W("a", "status_grid", options={"group_by": "site"})),
        [(("widgets", 0, "options", "group_by"), "invalid_value")],
    ),
    (
        "status_grid group_by device on devices",
        doc(W("a", "status_grid", options={"group_by": "device"})),
        [(("widgets", 0, "options", "group_by"), "invalid_value")],
    ),
    (
        "status_grid show_counts",
        doc(W("a", "status_grid", options={"show_counts": "yes"})),
        [(("widgets", 0, "options", "show_counts"), "invalid_value")],
    ),
    (
        "status_list limit 0",
        doc(W("a", "status_list", options={"limit": 0})),
        [(("widgets", 0, "options", "limit"), "invalid_value")],
    ),
    (
        "status_list limit 201",
        doc(W("a", "status_list", options={"limit": 201})),
        [(("widgets", 0, "options", "limit"), "invalid_value")],
    ),
    (
        "status_list sort",
        doc(W("a", "status_list", options={"sort": "random", "include_acknowledged": None})),
        [
            (("widgets", 0, "options", "include_acknowledged"), "invalid_value"),
            (("widgets", 0, "options", "sort"), "invalid_value"),
        ],
    ),
    (
        "status_list show",
        doc(W("a", "status_list", options={"show": "down"})),
        [(("widgets", 0, "options", "show"), "invalid_value")],
    ),
    (
        "table columns empty",
        doc(W("a", "table", options={"columns": []})),
        [(("widgets", 0, "options", "columns"), "invalid_value")],
    ),
    (
        "table columns not list",
        doc(W("a", "table", options={"columns": "name"})),
        [(("widgets", 0, "options", "columns"), "invalid_value")],
    ),
    (
        "table column unknown and duplicate",
        doc(W("a", "table", options={"columns": ["name", "ip", "name"]})),
        [
            (("widgets", 0, "options", "columns", 1), "invalid_value"),
            (("widgets", 0, "options", "columns", 2), "invalid_value"),
        ],
    ),
    (
        "table page_size",
        doc(W("a", "table", options={"page_size": 30})),
        [(("widgets", 0, "options", "page_size"), "invalid_value")],
    ),
    (
        "table sort",
        doc(W("a", "table", options={"sort": {"col": "ip", "dir": "up", "x": 1}})),
        [
            (("widgets", 0, "options", "sort", "x"), "unknown_key"),
            (("widgets", 0, "options", "sort", "col"), "invalid_value"),
            (("widgets", 0, "options", "sort", "dir"), "invalid_value"),
        ],
    ),
    (
        "chart options",
        doc(W("a", "chart", options={"range": "2y", "top": 9, "order": "up", "stacked": "no"})),
        [
            (("widgets", 0, "options", "range"), "invalid_value"),
            (("widgets", 0, "options", "top"), "invalid_value"),
            (("widgets", 0, "options", "order"), "invalid_value"),
            (("widgets", 0, "options", "stacked"), "invalid_value"),
        ],
    ),
    (
        "top_n options",
        doc(W("a", "top_n", options={"n": 26, "order": "asc"})),
        [(("widgets", 0, "options", "n"), "invalid_value")],
    ),
    (
        "text markdown not string",
        doc(W("a", "text", options={"markdown": 3})),
        [(("widgets", 0, "options", "markdown"), "invalid_value")],
    ),
    (
        "builtin options",
        doc(W("a", "builtin", options={"compact": True})),
        [(("widgets", 0, "options", "compact"), "unknown_key")],
    ),
    # mobile
    ("mobile not object", doc(mobile=[]), [(("mobile",), "invalid_value")]),
    ("mobile unknown key", doc(mobile={"columns": 1}), [(("mobile", "columns"), "unknown_key")]),
    (
        "mobile order not list",
        doc(W("a", "text"), mobile={"order": "a"}),
        [(("mobile", "order"), "invalid_value")],
    ),
    (
        "mobile order unknown id",
        doc(W("a", "text"), mobile={"order": ["a", "z"]}),
        [(("mobile", "order", 1), "invalid_value")],
    ),
    (
        "mobile order duplicate",
        doc(W("a", "text"), mobile={"order": ["a", "a"]}),
        [(("mobile", "order", 1), "invalid_value")],
    ),
    (
        "mobile heights not object",
        doc(W("a", "text"), mobile={"heights": []}),
        [(("mobile", "heights"), "invalid_value")],
    ),
    (
        "mobile height out of range",
        doc(W("a", "text"), mobile={"heights": {"a": 49}}),
        [(("mobile", "heights", "a"), "invalid_value")],
    ),
]


@pytest.mark.parametrize(("name", "d", "want"), ERROR_CASES, ids=[c[0] for c in ERROR_CASES])
def test_errors(name: str, d: Any, want: list[tuple[tuple, str]]) -> None:  # type: ignore[type-arg]
    assert errors(d, PRE_F0) == want


def test_every_contract_code_is_covered() -> None:
    codes = {code for _, _, want in ERROR_CASES for _, code in want}
    codes |= {"definition_too_large", "variable_type_mismatch", "text_too_long"}  # tests below
    assert codes == {
        "schema_unsupported",
        "too_many_variables",
        "too_many_widgets",
        "widget_id_duplicate",
        "invalid_value",
        "definition_too_large",
        "variable_key_duplicate",
        "variable_type_unknown",
        "widget_type_unknown",
        "widget_out_of_grid",
        "widget_overlap",
        "binding_missing",
        "binding_not_allowed",
        "unknown_variable",
        "variable_type_mismatch",
        "text_too_long",
        "unknown_key",
        "missing_key",
        "regex_invalid",
    }


def test_overlap_details_name_both_widgets() -> None:
    with pytest.raises(DefinitionInvalid) as exc:
        validate(doc(W("left", "text", x=0, w=6), W("right", "text", x=5, w=6)))
    msgs = [d["msg"] for d in exc.value.details()]
    assert msgs == ["overlaps widget right", "overlaps widget left"]
    # touching edges do not overlap
    validate(doc(W("a", "text", x=0, w=6), W("b", "text", x=6, w=6), W("c", "text", y=2, w=12)))


def test_limits_come_from_the_context() -> None:
    ctx = Context(max_widgets=2, max_variables=0, max_chart_series=1)
    assert errors(doc(W("a", "text"), W("b", "text", x=3), W("c", "text", x=6)), ctx) == [
        (("widgets",), "too_many_widgets")
    ]
    assert errors(doc(variables=[_var()]), ctx) == [(("variables",), "too_many_variables")]
    assert errors(
        doc(W("c", "chart", bind={"series": [{"sensor_id": 1}, {"sensor_id": 2}]})), ctx
    ) == [(("widgets", 0, "bind", "series"), "invalid_value")]
    # the message names the setting
    with pytest.raises(DefinitionInvalid) as exc:
        validate(doc(W("a", "text"), W("b", "text", x=3), W("c", "text", x=6)), ctx)
    assert "dashboards_max_widgets" in exc.value.details()[0]["msg"]


def test_size_and_nesting_caps() -> None:
    big = doc(W("t", "text", options={"markdown": "x" * 4000}))
    size = len(json.dumps(big, separators=(",", ":")))
    validate(big, Context(definition_max_bytes=size))
    assert errors(big, Context(definition_max_bytes=size - 1)) == [((), "definition_too_large")]
    deep: Any = 1
    for _ in range(40):
        deep = [deep]
    assert errors({"schema": 1, "x": deep}) == [((), "definition_too_large")]
    very_deep: Any = {}
    for _ in range(100_000):  # no recursion: the depth walk is iterative and stops early
        very_deep = {"a": very_deep}
    assert errors(very_deep) == [((), "definition_too_large")]
    # 32 levels are fine (then the unknown key is reported, not the size)
    ok: Any = 1
    for _ in range(30):
        ok = [ok]
    assert errors({"schema": 1, "x": ok}) == [(("x",), "unknown_key")]


def test_not_json() -> None:
    assert errors({"schema": 1, "x": {1, 2}}) == [((), "invalid_value")]
    assert errors({"schema": 1, "widgets": [W("g", "gauge", options={"max": float("nan")})]}) == [
        ((), "invalid_value")
    ]


def test_at_most_50_issues() -> None:
    d = doc(*[{"id": f"w{i}", "type": "nope", "x": 0, "y": i, "w": 1, "h": 1} for i in range(60)])
    with pytest.raises(DefinitionInvalid) as exc:
        validate(d, Context(max_widgets=100))
    assert len(exc.value.issues) == MAX_ISSUES
    assert exc.value.issues[0].loc == (*BASE, "widgets", 0, "type")


def test_custom_loc_prefix() -> None:
    with pytest.raises(DefinitionInvalid) as exc:
        validate({"schema": 3}, loc=("body", "file", "definition"))
    assert exc.value.details() == [
        {
            "loc": ["body", "file", "definition", "schema"],
            "msg": "unsupported schema (this version reads 1)",
            "code": "schema_unsupported",
        }
    ]


def test_sensor_types_from_context() -> None:
    ctx = Context(sensor_types=frozenset({"vm_cpu"}))
    validate(
        doc(W("a", "table", bind={"selector": {"of": "sensors", "sensor_types": ["vm_cpu"]}})), ctx
    )
    assert errors(
        doc(W("a", "table", bind={"selector": {"of": "sensors", "sensor_types": ["ping"]}})), ctx
    ) == [(("widgets", 0, "bind", "selector", "sensor_types", 0), "invalid_value")]


def test_unresolved_reference_ids_are_accepted() -> None:
    out = validate(
        doc(
            W("a", "value", bind={"sensor": {"sensor_id": 0}}),
            W("b", "chart", x=3, bind={"series": [{"sensor_id": 0}, {"sensor_id": 0}]}),
        )
    )
    assert out["widgets"][0]["bind"]["sensor"]["sensor_id"] == 0


def test_input_is_not_mutated() -> None:
    d = doc(W("b", "text", x=3), W("a", "text"), mobile={"heights": {"gone": 3}})
    before = copy.deepcopy(d)
    validate(d)
    assert d == before


# ------------------------------------------------------------------ [infra-F0] kinds
def test_f0_kinds_accepted_with_the_switch() -> None:
    variables = [
        {"key": "b", "type": "binding", "label": "B", "filter": {"template": "exchange_org"}},
        {"key": "dev", "type": "device", "label": "D"},
    ]
    out = validate(
        doc(
            W(
                "v",
                "table",
                bind={"view": {"template": "t", "view": "db", "scope": {"var": "b"}}},
                options={"columns": ["attr.size", "label"], "sort": {"col": "attr.size"}},
            ),
            W(
                "s",
                "value",
                x=3,
                bind={
                    "template_sensor": {
                        "template": "t",
                        "sensor": "mem",
                        "scope": {"binding_id": 4},
                    }
                },
            ),
            W(
                "t",
                "status_grid",
                x=6,
                bind={"selector": {"of": "sensors", "template": "t", "scope": {"var": "dev"}}},
            ),
            variables=variables,
        ),
        F0,
    )
    binds = {w["id"]: w["bind"] for w in out["widgets"]}
    assert binds["s"] == {
        "template_sensor": {
            "template": "t",
            "sensor": "mem",
            "channel": None,
            "scope": {"binding_id": 4},
        }
    }
    assert binds["t"]["selector"]["template"] == "t"
    assert out["variables"][0]["filter"] == {"template": "exchange_org"}


F0_ERROR_CASES: list[tuple[str, Any, list[tuple[tuple, str]]]] = [  # type: ignore[type-arg]
    (
        "binding variable without template",
        doc(variables=[{"key": "b", "type": "binding", "label": "B"}]),
        [(("variables", 0, "filter"), "invalid_value")],
    ),
    (
        "binding variable filter missing template",
        doc(variables=[{"key": "b", "type": "binding", "label": "B", "filter": {}}]),
        [(("variables", 0, "filter", "template"), "missing_key")],
    ),
    (
        "binding variable where a device is needed",
        doc(
            W("a", "table", bind={"selector": {"of": "sensors", "scope": {"var": "b"}}}),
            variables=[{"key": "b", "type": "binding", "label": "B", "filter": {"template": "t"}}],
        ),
        [(("widgets", 0, "bind", "selector", "scope", "var"), "variable_type_mismatch")],
    ),
    (
        "view not object",
        doc(W("a", "table", bind={"view": 1})),
        [(("widgets", 0, "bind", "view"), "invalid_value")],
    ),
    (
        "view without scope",
        doc(W("a", "table", bind={"view": {"template": "t", "view": "v", "scope": None}})),
        [(("widgets", 0, "bind", "view", "scope"), "missing_key")],
    ),
    (
        "template_sensor not object",
        doc(W("a", "value", bind={"template_sensor": []})),
        [(("widgets", 0, "bind", "template_sensor"), "invalid_value")],
    ),
    (
        "template_sensor empty names",
        doc(
            W(
                "a",
                "value",
                bind={"template_sensor": {"template": "", "sensor": 1, "scope": {"device_id": 1}}},
            )
        ),
        [
            (("widgets", 0, "bind", "template_sensor", "template"), "invalid_value"),
            (("widgets", 0, "bind", "template_sensor", "sensor"), "invalid_value"),
        ],
    ),
    (
        "view on value",
        doc(
            W(
                "a",
                "value",
                bind={"view": {"template": "t", "view": "v", "scope": {"device_id": 1}}},
            )
        ),
        [(("widgets", 0, "bind", "view"), "binding_not_allowed")],
    ),
    (
        "view table columns",
        doc(
            W(
                "a",
                "table",
                bind={"view": {"template": "t", "view": "v", "scope": {"device_id": 1}}},
                options={"columns": [1], "sort": {"col": 2}},
            )
        ),
        [
            (("widgets", 0, "options", "columns", 0), "invalid_value"),
            (("widgets", 0, "options", "sort", "col"), "invalid_value"),
        ],
    ),
    (
        "selector template empty",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "template": ""}})),
        [(("widgets", 0, "bind", "selector", "template"), "invalid_value")],
    ),
    (
        "scope binding_id bad",
        doc(W("a", "table", bind={"selector": {"of": "sensors", "scope": {"binding_id": "x"}}})),
        [(("widgets", 0, "bind", "selector", "scope", "binding_id"), "invalid_value")],
    ),
]


@pytest.mark.parametrize(("name", "d", "want"), F0_ERROR_CASES, ids=[c[0] for c in F0_ERROR_CASES])
def test_f0_errors(name: str, d: Any, want: list[tuple[tuple, str]]) -> None:  # type: ignore[type-arg]
    assert errors(d, F0) == want


def test_s3_copy_options_and_device_of() -> None:
    """[infra-S3] S3-13 (B1): `template_sensor` on list widgets, `aggregate` / `copy_order` with a
    template_sensor bind only (in the normalised form only when given), scope `device_of`."""
    bvar = [{"key": "b", "type": "binding", "label": "B", "filter": {"template": "t"}}]
    ts = {"template": "t", "sensor": "s", "channel": None, "scope": {"var": "b"}}
    out = validate(
        doc(
            W(
                "v",
                "value",
                bind={"template_sensor": ts},
                options={"aggregate": "sum", "copy_order": "status"},
            ),
            W(
                "g",
                "status_grid",
                y=2,
                bind={"template_sensor": {**ts, "scope": {"device_of": "b"}}},
                options={"copy_order": "item"},
            ),
            W("l", "status_list", y=4, bind={"template_sensor": ts}),
            W("t", "table", y=6, bind={"template_sensor": ts}, options={"copy_order": "item"}),
            W("c", "chart", y=8, bind={"template_sensor": ts}, options={"copy_order": "status"}),
            variables=bvar,
        ),
        F0,
    )
    o = {w["id"]: w["options"] for w in out["widgets"]}
    assert (o["v"]["aggregate"], o["v"]["copy_order"], o["c"]["order"], o["c"]["copy_order"]) == (
        "sum",
        "status",
        "desc",
        "status",
    )
    assert "copy_order" not in o["l"] and "aggregate" not in o["l"]
    assert out["widgets"][1]["bind"]["template_sensor"]["scope"] == {"device_of": "b"}
    bad = doc(
        W(
            "v",
            "value",
            bind={"template_sensor": ts},
            options={"aggregate": "avg", "copy_order": "x"},
        ),
        W("s", "status_list", y=2, options={"copy_order": "item"}),
        W(
            "g",
            "status_grid",
            y=4,
            bind={"template_sensor": {**ts, "scope": {"device_of": "nope"}}},
        ),
        W("h", "status_grid", y=6, bind={"template_sensor": {**ts, "scope": {"device_of": "d"}}}),
        variables=[*bvar, {"key": "d", "type": "device", "label": "D"}],
    )
    assert errors(bad, F0) == [
        (("widgets", 0, "options", "aggregate"), "invalid_value"),
        (("widgets", 0, "options", "copy_order"), "invalid_value"),
        (("widgets", 1, "options", "copy_order"), "unknown_key"),
        (("widgets", 2, "bind", "template_sensor", "scope", "device_of"), "unknown_variable"),
        (("widgets", 3, "bind", "template_sensor", "scope", "device_of"), "variable_type_mismatch"),
    ]
    pre = doc(W("a", "table", bind={"selector": {"of": "sensors", "scope": {"device_of": "b"}}}))
    assert errors(pre, PRE_F0) == [
        (("widgets", 0, "bind", "selector", "scope", "device_of"), "binding_not_allowed")
    ]


def test_line_coverage_of_the_module() -> None:
    """Every line of the validator runs in this file's cases (stdlib `trace`; no coverage
    package is installed in this environment, so branch coverage is approximated by lines)."""
    import inspect
    import sys
    import trace

    from netmon.dashboards import definition as mod

    tracer = trace.Trace(count=True, trace=False)
    cases = [(d, PRE_F0) for _, d, _ in ERROR_CASES] + [(d, F0) for _, d, _ in F0_ERROR_CASES]

    def run_all() -> None:
        for d, ctx in cases:
            try:
                validate(d, ctx)
            except DefinitionInvalid:
                pass
        for fn in (
            test_minimal_document_is_filled,
            test_every_default_filled_for_every_type,
            test_l10n_and_variable_defaults,
            test_selector_normalisation,
            test_scopes_and_variables,
            test_mobile_rules,
            test_text_markdown_limit_is_bytes,
            test_gauge_and_chart_valid_options,
            test_f0_kinds_accepted_with_the_switch,
            test_size_and_nesting_caps,
            test_not_json,
            test_limits_come_from_the_context,
            test_sensor_types_from_context,
            test_s3_copy_options_and_device_of,  # [infra-S3] S3-13
        ):
            fn()

    old = sys.gettrace()
    try:
        tracer.runfunc(run_all)
    finally:
        sys.settrace(old)
    counts = tracer.results().counts
    path = inspect.getsourcefile(mod)
    hit = {line for (f, line), n in counts.items() if f == path and n}
    src, start = inspect.getsourcelines(mod)
    import ast

    tree = ast.parse("".join(src))
    executable = set()
    for node in ast.walk(tree):
        is_docstring = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        if (
            isinstance(node, ast.stmt)
            and not is_docstring
            and not isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom))
        ):
            executable.add(node.lineno)
    # module-level statements ran at import time (before tracing)
    module_level = {n.lineno for n in tree.body}
    class_level = {n.lineno for c in tree.body if isinstance(c, ast.ClassDef) for n in c.body}
    missed = sorted(executable - hit - module_level - class_level)
    assert missed == [], f"lines never executed: {missed}"
