"""[infra-F0] F0-04a part 2: `sensors` / `compute`, `instance_sets`, `rollups`, `views`,
`dashboards` (through the D1 definition validator) and the cross-references between them
(data-model § [infra-F0] Service template file format).

Table-driven: one broken input per error message, with the exact path and message."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from tests.schema2_cases import BASE, DROP, error_of, load, mut

CH = "sensors.0.channels.0"
SET = "instance_sets.0"
SCH = "instance_sets.0.sensor.channels.0"
RCH = "rollups.0.channels.0"


def _rule(**kw: Any) -> dict[str, Any]:
    r = {"field": "state", "op": "equals", "value": "x"}
    r.update(kw)
    return r


CASES: list[tuple[str, dict[str, Any], str, str]] = [
    # sensors
    (
        "too_many_sensors",
        {"sensors": [{**BASE["sensors"][0], "id": f"s{i:03d}"} for i in range(101)]},
        "sensors",
        "too many sensors (max 100)",
    ),
    ("sensor_id_dup", {"sensors.1": BASE["sensors"][0]}, "sensors[1].id", "duplicate id: health"),
    (
        "sensor_unknown_query",
        {"sensors.0.query": "nope"},
        "sensors[0].query",
        "unknown query: nope",
    ),
    (
        "sensor_missing_channels",
        {"sensors.0.channels": DROP},
        "sensors[0]",
        "missing key: channels",
    ),
    ("sensor_unknown_key", {"sensors.0.colour": 1}, "sensors[0]", "unknown key: colour"),
    (
        "sensor_interval",
        {"sensors.0.interval_s": 1},
        "sensors[0].interval_s",
        "invalid value: must be 10-86400",
    ),
    (
        "channels_empty",
        {"sensors.0.channels": []},
        "sensors[0].channels",
        "invalid value: must be a list of 1-64 items",
    ),
    (
        "channel_key_bad",
        {f"{CH}.key": "Up"},
        "sensors[0].channels[0].key",
        "invalid value: key must match ^[a-z][a-z0-9_]{0,31}$",
    ),
    (
        "channel_key_dup",
        {"sensors.0.channels.1": {"key": "version", "from": "edition"}},
        "sensors[0].channels[1].key",
        "duplicate key: version",
    ),
    (
        "channel_from_and_compute",
        {f"{CH}.compute": {"op": "first", "field": "version"}},
        "sensors[0].channels[0]",
        "invalid value: exactly one of from and compute",
    ),
    (
        "channel_neither",
        {f"{CH}.from": DROP},
        "sensors[0].channels[0]",
        "invalid value: exactly one of from and compute",
    ),
    (
        "channel_from_unknown",
        {f"{CH}.from": "uptime"},
        "sensors[0].channels[0].from",
        "unknown field: uptime (not in the query's fields)",
    ),
    (
        "channel_threshold",
        {f"{CH}.warning_max": "80"},
        "sensors[0].channels[0].warning_max",
        "invalid value: must be a number",
    ),
    (
        "channel_two_primary",
        {
            f"{CH}.primary": True,
            "sensors.0.channels.1": {"key": "ed", "from": "edition", "primary": True},
        },
        "sensors[0].channels",
        "invalid value: only one channel may be primary",
    ),
    (
        "value_map_value",
        {f"{CH}.value_map": {"ok": "fine"}},
        "sensors[0].channels[0].value_map.ok",
        "invalid value: must be up, warning, down, unknown or a number",
    ),
    (
        "value_map_empty",
        {f"{CH}.value_map": {}},
        "sensors[0].channels[0].value_map",
        "invalid value: must have 1-100 entries",
    ),
    (
        "value_map_default_alone",
        {f"{CH}.value_map_default": "down"},
        "sensors[0].channels[0].value_map_default",
        "invalid value: value_map_default needs value_map",
    ),
    (
        "value_map_default_value",
        {f"{CH}.value_map": {"ok": "up"}, f"{CH}.value_map_default": "red"},
        "sensors[0].channels[0].value_map_default",
        "invalid value: must be up, warning, down, unknown or a number",
    ),
    # compute
    (
        "compute_op_unknown",
        {CH: {"key": "x", "compute": {"op": "eval", "expr": "1"}}},
        "sensors[0].channels[0].compute.op",
        "unknown compute op: eval",
    ),
    (
        "compute_op_missing",
        {CH: {"key": "x", "compute": {"field": "version"}}},
        "sensors[0].channels[0].compute",
        "missing key: op",
    ),
    (
        "compute_missing_argument",
        {CH: {"key": "x", "compute": {"op": "pct", "part": "version"}}},
        "sensors[0].channels[0].compute",
        "missing argument total for op pct",
    ),
    (
        "compute_pct_used_free_or_used",
        {CH: {"key": "x", "compute": {"op": "pct_used", "total": "version"}}},
        "sensors[0].channels[0].compute",
        "missing argument free or used for op pct_used",
    ),
    (
        "compute_unknown_argument",
        {CH: {"key": "x", "compute": {"op": "rate", "field": "version", "scale": 8}}},
        "sensors[0].channels[0].compute",
        "unknown key: scale",
    ),
    (
        "compute_field_unknown",
        {CH: {"key": "x", "compute": {"op": "delta", "field": "bytes"}}},
        "sensors[0].channels[0].compute.field",
        "unknown field: bytes (not in the query's fields)",
    ),
    (
        "compute_age_format",
        {CH: {"key": "x", "compute": {"op": "age_s", "field": "version", "format": "rfc"}}},
        "sensors[0].channels[0].compute.format",
        "invalid value: must be one of iso, wmi_datetime, epoch",
    ),
    (
        "compute_count_where_needs_where",
        {CH: {"key": "x", "compute": {"op": "count_where"}}},
        "sensors[0].channels[0].compute",
        "missing argument where for op count_where",
    ),
    (
        "compute_value_map_default",
        {
            CH: {
                "key": "x",
                "compute": {
                    "op": "value_map",
                    "field": "version",
                    "map": {"a": "up"},
                    "default": "red",
                },
            }
        },
        "sensors[0].channels[0].compute.default",
        "invalid value: must be up, warning, down, unknown or a number",
    ),
    (
        "where_op_unknown",
        {
            CH: {
                "key": "x",
                "compute": {"op": "count_where", "where": [_rule(field="version", op="like")]},
            }
        },
        "sensors[0].channels[0].compute.where[0].op",
        "invalid value: must be one of equals, ne, in, not_in, regex, prefix, gt, lt",
    ),
    (
        "where_field_unknown",
        {CH: {"key": "x", "compute": {"op": "count_where", "where": _rule(field="zz")}}},
        "sensors[0].channels[0].compute.where.field",
        "unknown field: zz (not in the query's fields)",
    ),
    # instance sets
    (
        "too_many_sets",
        {"instance_sets": [{**BASE["instance_sets"][1], "id": f"s{i:02d}"} for i in range(21)]},
        "instance_sets",
        "too many instance_sets (max 20)",
    ),
    (
        "set_unknown_query",
        {f"{SET}.query": "nope"},
        "instance_sets[0].query",
        "unknown query: nope",
    ),
    ("set_missing_max", {f"{SET}.max": DROP}, "instance_sets[0]", "missing key: max"),
    (
        "set_key_field",
        {f"{SET}.key": "uuid"},
        "instance_sets[0].key",
        "unknown field: uuid (not in the query's fields)",
    ),
    (
        "set_label_field",
        {f"{SET}.label": "title"},
        "instance_sets[0].label",
        "unknown field: title (not in the query's fields)",
    ),
    (
        "set_attribute_field",
        {f"{SET}.attributes": ["state", "owner"]},
        "instance_sets[0].attributes[1]",
        "unknown field: owner (not in the query's fields)",
    ),
    (
        "set_attribute_dup",
        {f"{SET}.attributes": ["state", "state"]},
        "instance_sets[0].attributes[1]",
        "duplicate field: state",
    ),
    (
        "set_too_many_attributes",
        {f"{SET}.attributes": ["state"] * 17},
        "instance_sets[0].attributes",
        "invalid value: at most 16 attributes",
    ),
    (
        "set_track_not_attribute",
        {f"{SET}.track": ["name"]},
        "instance_sets[0].track[0]",
        "invalid value: name is not an attribute",
    ),
    ("set_max_high", {f"{SET}.max": 501}, "instance_sets[0].max", "invalid value: must be 1-500"),
    (
        "set_missing_policy",
        {f"{SET}.missing_policy": "delete"},
        "instance_sets[0].missing_policy",
        "invalid value: must be one of alert, warning, pause_after_days",
    ),
    (
        "set_missing_days",
        {f"{SET}.missing_days": 0},
        "instance_sets[0].missing_days",
        "invalid value: must be 1-365",
    ),
    (
        "set_sync_interval",
        {f"{SET}.sync_interval_s": 60},
        "instance_sets[0].sync_interval_s",
        "invalid value: must be 600-86400",
    ),
    (
        "set_auto_add_lists",
        {f"{SET}.auto_add": [[_rule()]] * 11},
        "instance_sets[0].auto_add",
        "invalid value: at most 10 rule lists",
    ),
    (
        "set_auto_add_not_lists",
        {f"{SET}.auto_add": [_rule()]},
        "instance_sets[0].auto_add[0]",
        "invalid value: must be a list of rules",
    ),
    (
        "set_rules_count",
        {f"{SET}.exclude": [_rule()] * 21},
        "instance_sets[0].exclude",
        "invalid value: at most 20 rules",
    ),
    (
        "set_rule_regex",
        {f"{SET}.exclude": [_rule(op="regex", value="(a")]},
        "instance_sets[0].exclude[0].value",
        None,  # "invalid regex: …" (RE2's text)
    ),
    (
        "set_rule_regex_long",
        {f"{SET}.exclude": [_rule(op="regex", value="a" * 201)]},
        "instance_sets[0].exclude[0].value",
        "invalid regex: at most 200 characters",
    ),
    (
        "set_rule_in_not_list",
        {f"{SET}.exclude": [_rule(op="in", value="a")]},
        "instance_sets[0].exclude[0].value",
        "invalid value: must be a list of at most 500 values",
    ),
    (
        "set_rule_gt_number",
        {f"{SET}.exclude": [_rule(op="gt", value="5")]},
        "instance_sets[0].exclude[0].value",
        "invalid value: must be a number",
    ),
    (
        "set_rule_value_type",
        {f"{SET}.exclude": [_rule(value={"a": 1})]},
        "instance_sets[0].exclude[0].value",
        "invalid value: must be a string, number or boolean",
    ),
    (
        "set_rule_param_unknown",
        {f"{SET}.exclude": [_rule(value={"param": "nope"})]},
        "instance_sets[0].exclude[0].value",
        "unknown param: nope",
    ),
    (
        "set_rule_param_type",
        {f"{SET}.exclude": [_rule(op="in", value={"param": "inst"})]},
        "instance_sets[0].exclude[0].value",
        "invalid value: param inst must be of type string_list",
    ),
    (
        "set_rule_missing_value",
        {f"{SET}.exclude": [{"field": "state", "op": "equals"}]},
        "instance_sets[0].exclude[0]",
        "missing key: value",
    ),
    (
        "set_sensor_label",
        {f"{SET}.sensor.name": {"en": "Item"}},
        "instance_sets[0].sensor.name.en",
        "invalid value: needs {label}",
    ),
    (
        "set_sensor_channel_field",
        {SCH: {"key": "s", "from": "owner"}},
        "instance_sets[0].sensor.channels[0].from",
        "unknown field: owner (not in the query's fields)",
    ),
    # rollups
    (
        "too_many_rollups",
        {"rollups": [{**BASE["rollups"][0], "id": f"r{i:02d}"} for i in range(41)]},
        "rollups",
        "too many rollups (max 40)",
    ),
    ("rollup_unknown_set", {"rollups.0.set": "nope"}, "rollups[0].set", "unknown set: nope"),
    ("rollup_id_is_sensor", {"rollups.0.id": "health"}, "rollups[0].id", "duplicate id: health"),
    (
        "rollup_op_not_allowed",
        {RCH: {"key": "n", "compute": {"op": "pct_used", "total": "size", "free": "free"}}},
        "rollups[0].channels[0].compute.op",
        "unknown compute op: pct_used",
    ),
    (
        "rollup_needs_compute",
        {RCH: {"key": "n"}},
        "rollups[0].channels[0]",
        "missing key: compute",
    ),
    (
        "rollup_no_from",
        {RCH: {"key": "n", "from": "state", "compute": {"op": "count"}}},
        "rollups[0].channels[0]",
        "unknown key: from",
    ),
    (
        "rollup_field_unknown",
        {RCH: {"key": "n", "compute": {"op": "max", "field": "speed"}}},
        "rollups[0].channels[0].compute.field",
        "unknown field: speed",
    ),
    (
        "rollup_sum_needs_field",
        {RCH: {"key": "n", "compute": {"op": "sum"}}},
        "rollups[0].channels[0].compute",
        "missing argument field for op sum",
    ),
    (
        "rollup_list_field",
        {"rollups.0.list_field": "owner"},
        "rollups[0].list_field",
        "unknown field: owner",
    ),
    # views
    (
        "too_many_views",
        {"views": [{**BASE["views"][0], "id": f"v{i:02d}"} for i in range(21)]},
        "views",
        "too many views (max 20)",
    ),
    ("view_unknown_set", {"views.0.set": "nope"}, "views[0].set", "unknown set: nope"),
    (
        "view_columns_empty",
        {"views.0.columns": []},
        "views[0].columns",
        "invalid value: must be a list of 1-24 items",
    ),
    (
        "view_column_field",
        {"views.0.columns.0.field": "attr.owner"},
        "views[0].columns[0].field",
        "unknown field: attr.owner",
    ),
    (
        "view_column_channel",
        {"views.0.columns.0.field": "channel.speed"},
        "views[0].columns[0].field",
        "unknown field: channel.speed",
    ),
    (
        "view_column_free",
        {"views.0.columns.0.field": "address"},
        "views[0].columns[0].field",
        "unknown field: address",
    ),
    (
        "view_lookup_without_lookup",
        {"views.0.columns.0.field": "lookup.label"},
        "views[0].columns[0].field",
        "unknown field: lookup.label",
    ),
    (
        "view_lookup_set",
        {"views.0.lookup": {"set": "nope", "key": "state", "on": "key"}},
        "views[0].lookup.set",
        "unknown set: nope",
    ),
    (
        "view_lookup_key",
        {"views.0.lookup": {"set": "others", "key": "owner", "on": "key"}},
        "views[0].lookup.key",
        "unknown field: owner",
    ),
    (
        "view_lookup_on",
        {"views.0.lookup": {"set": "others", "key": "state", "on": "size"}},
        "views[0].lookup.on",
        "unknown field: size",
    ),
    (
        "view_lookup_attr",
        {
            "views.0.lookup": {"set": "others", "key": "state", "on": "key"},
            "views.0.columns.0.field": "lookup.attr.size",
        },
        "views[0].columns[0].field",
        "unknown field: lookup.attr.size",
    ),
    (
        "view_sort_dir",
        {"views.0.default_sort": [{"field": "label", "dir": "up"}]},
        "views[0].default_sort[0].dir",
        "invalid value: must be asc or desc",
    ),
    (
        "view_sort_count",
        {"views.0.default_sort": [{"field": "label"}] * 4},
        "views[0].default_sort",
        "invalid value: must be a list of 0-3 items",
    ),
    (
        "view_card_fields",
        {"views.0.card_fields": ["label", "status", "since"]},
        "views[0].card_fields",
        "invalid value: must be a list of 1-2 items",
    ),
    (
        "view_title",
        {"views.0.columns.0.title": ""},
        "views[0].columns[0].title",
        "invalid value: must be 1-64 characters",
    ),
    # dashboards
    (
        "too_many_dashboards",
        {"dashboards": [{**BASE["dashboards"][0], "id": f"d{i}x"} for i in range(6)]},
        "dashboards",
        "too many dashboards (max 5)",
    ),
    (
        "dashboard_id_dup",
        {"dashboards.1": BASE["dashboards"][0]},
        "dashboards[1].id",
        "duplicate id: main",
    ),
    (
        "dashboard_missing_widgets",
        {"dashboards.0.widgets": DROP},
        "dashboards[0]",
        "missing key: widgets",
    ),
    (
        "dashboard_definition_issue",
        {"dashboards.0.widgets.0.type": "radar"},
        "dashboards[0].widgets[0].type",
        None,  # the D1 validator's own message
    ),
    (
        "dashboard_widget_limit",
        {
            "dashboards.0.widgets": [
                {**BASE["dashboards"][0]["widgets"][0], "id": f"w{i}", "x": 0, "y": i * 2}
                for i in range(61)
            ]
        },
        "dashboards[0].widgets",
        None,
    ),
    (
        "dashboard_other_template",
        {"dashboards.0.widgets.0.bind.template_sensor.template": "other_t"},
        "dashboards[0].widgets[0].bind.template_sensor.template",
        "dashboard widget w1 references template other_t (only this template is allowed)",
    ),
    (
        "dashboard_view_other_template",
        {"dashboards.0.widgets.1.bind.view.template": "other_t"},
        "dashboards[0].widgets[1].bind.view.template",
        "dashboard widget w2 references template other_t (only this template is allowed)",
    ),
    (
        "dashboard_variable_other_template",
        {"dashboards.0.variables.0.filter.template": "other_t"},
        "dashboards[0].variables[0].filter",
        "dashboard variable b references template other_t (only this template is allowed)",
    ),
    (
        "dashboard_sensor_binding",
        {"dashboards.0.widgets.0.bind": {"sensor": {"sensor_id": 1, "channel": "x"}}},
        "dashboards[0].widgets[0].bind",
        "dashboard widget w1 uses a sensor binding (template dashboards allow template_sensor, "
        "view and selector with template)",
    ),
    (
        "dashboard_selector_without_template",
        {"dashboards.0.widgets.1.bind": {"selector": {"of": "sensors"}}},
        "dashboards[0].widgets[1].bind",
        "dashboard widget w2 uses a selector without template binding (template dashboards allow "
        "template_sensor, view and selector with template)",
    ),
    (
        "dashboard_unknown_sensor",
        {"dashboards.0.widgets.0.bind.template_sensor.sensor": "cpu"},
        "dashboards[0].widgets[0].bind.template_sensor.sensor",
        "unknown sensor: cpu",
    ),
    (
        "dashboard_unknown_channel",
        {"dashboards.0.widgets.0.bind.template_sensor.channel": "cpu"},
        "dashboards[0].widgets[0].bind.template_sensor.channel",
        "unknown channel: cpu",
    ),
    (
        "dashboard_unknown_view",
        {"dashboards.0.widgets.1.bind.view.view": "disks"},
        "dashboards[0].widgets[1].bind.view.view",
        "unknown view: disks",
    ),
]


@pytest.mark.parametrize(
    ("edits", "path", "message"),
    [pytest.param(e, p, m, id=n) for n, e, p, m in CASES],
)
def test_error_cases(edits: dict[str, Any], path: str, message: str | None) -> None:
    got_path, got_msg = error_of(mut(edits))
    assert got_path == path
    if message is None:
        assert got_msg
    else:
        assert got_msg == message


def test_case_names_unique() -> None:
    names = [c[0] for c in CASES]
    assert len(names) == len(set(names))


def test_normalised_sections() -> None:
    t = load(copy.deepcopy(BASE))
    ch = t["sensors"][0]["channels"][0]
    assert ch["primary"] is True and ch["from"] == "version" and ch["compute"] is None
    s = t["instance_sets"][0]
    assert s["missing_days"] == 7 and s["sync_interval_s"] == 3600
    assert s["track"] == [] and s["auto_add"] is None and s["exclude"] is None
    assert s["sensor"]["name"] == {"en": "Item {label}", "he": "Item {label} (he)"}
    assert s["name"] == {"en": "Items", "he": "Items (he)"} and s["description"] is None
    assert s["sensor"]["channels"][0]["compute"] == {
        "op": "pct_used",
        "total": "size",
        "free": "free",
    }
    assert t["instance_sets"][1]["sensor"] is None  # attributes-only set
    r = t["rollups"][0]
    assert r["channels"][0]["compute"]["where"] == [
        {"field": "state", "op": "equals", "value": "stopped"}
    ]
    assert "value_map" not in r["channels"][0] and r["list_field"] is None
    v = t["views"][0]
    assert v["columns"] == [
        {"field": "label", "title": {"en": "Name", "he": "Name (he)"}, "address": False}
    ]
    assert v["lookup"] is None and v["default_sort"] == [] and v["card_fields"] == []
    d = t["dashboards"][0]
    assert d["id"] == "main" and d["schema"] == 1
    assert [w["id"] for w in d["widgets"]] == ["w1", "w2"]
    assert d["widgets"][1]["bind"]["view"]["view"] == "items"


def test_full_sections() -> None:
    t = load(
        mut(
            {
                CH: {
                    "key": "state",
                    "name": {"en": "State"},
                    "from": "version",
                    "value_map": {"ok": "up", True: "warning", 3: 1},
                    "warning_max": 80,
                },
                "sensors.0.channels.1": {
                    "key": "age",
                    "unit": "s",
                    "compute": {"op": "age_s", "field": "version", "format": "epoch"},
                    "primary": True,
                },
                f"{SET}.track": ["state"],
                f"{SET}.auto_add": [
                    [_rule(op="in", value={"param": "names"})],
                    [
                        _rule(op="regex", value="^a"),
                        _rule(field="size", op="gt", value={"param": "level"}),
                    ],
                ],
                f"{SET}.exclude": [_rule(op="prefix", value={"param": "inst"})],
                f"{SET}.missing_policy": "pause_after_days",
                f"{SET}.missing_days": 3,
                "rollups.0.list_field": "label",
                "rollups.0.channels.1": {
                    "key": "worst",
                    "compute": {"op": "max", "field": "channel.used"},
                    "warning_max": 85,
                },
                "views.0.lookup": {"set": "others", "key": "state", "on": "key"},
                "views.0.columns.1": {"field": "lookup.attr.state", "title": {"en": "Other"}},
                "views.0.columns.2": {
                    "field": "device",
                    "title": {"en": "Device"},
                    "address": True,
                },
                "views.0.default_sort": [{"field": "channel.used", "dir": "desc"}],
                "views.0.card_fields": ["status", "attr.size"],
                "dashboards.0.widgets.0.bind.template_sensor.channel": "state",
                "dashboards.0.widgets.1.bind": {"selector": {"of": "sensors", "template": "t_svc"}},
            }
        )
    )
    c0, c1 = t["sensors"][0]["channels"]
    assert c0["value_map"] == {"ok": "up", "true": "warning", "3": 1}
    assert c0["value_map_default"] == "warning" and c0["primary"] is False and c1["primary"] is True
    s = t["instance_sets"][0]
    assert s["track"] == ["state"] and len(s["auto_add"]) == 2
    assert s["auto_add"][0][0]["value"] == {"param": "names"}
    assert t["rollups"][0]["channels"][1]["compute"] == {"op": "max", "field": "channel.used"}
    assert t["views"][0]["lookup"] == {"set": "others", "key": "state", "on": "key"}
    assert t["views"][0]["columns"][2]["address"] is True


def test_query_with_undeclared_row_fields_skips_field_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A kind that cannot know its row fields (`row_fields: None`) leaves `from` / set fields
    unchecked: the binding's dry run shows what the target returns."""
    from netmon.infra import kinds
    from netmon.infra.kinds.base import KindSpec, ValidatedFields

    spec = KindSpec(
        kind="free_rows",
        source="http",
        safety_class="R1",
        user_authorable="yes",
        field_schema=lambda f, p: ValidatedFields(fields=dict(f), row_fields=None),
        deny_checks=(),
        executor=lambda *a: None,
        session_factory=object,
    )
    monkeypatch.setitem(kinds.REGISTRY, "free_rows", spec)
    data = mut({"queries.1": {"id": "items", "kind": "free_rows", "interval_s": 60}})
    data["instance_sets"][0]["attributes"] = ["anything", "state", "size", "free"]
    t = load(data)
    assert t["queries"][1]["row_fields"] is None


# ------------------------------------------------------------------ IT-X11: YAML without traps
# data-model § `views[]` "`lookup.on` and YAML": through the file paths (`check_import`, the
# loader's `load_dir`), which hand the file text to the strict second parse.
LOOKUP = {"set": "others", "key": "state", "on": "key"}
HINT_KEY = "YAML reads an unquoted on / off / yes / no as true / false; put the key in quotes"
HINT_VALUE = "YAML reads an unquoted on / off / yes / no as true / false; put the value in quotes"


def _yaml(data: dict[str, Any]) -> str:
    import yaml

    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def _lookup_yaml(lines: str) -> str:
    """BASE with `views[0].lookup` written as the given YAML lines (4-space indent)."""
    text = _yaml(mut({"views.0.lookup": LOOKUP}))
    quoted = "  lookup:\n    set: others\n    key: state\n    'on': key\n"
    assert quoted in text  # PyYAML's own writer quotes the key
    return text.replace(quoted, "  lookup:\n    set: others\n    key: state\n" + lines)


def _import(text: str, name: str = "t_svc.yaml") -> tuple[dict[str, Any] | None, tuple]:
    from netmon.templates import schema2

    t, errors = schema2.check_import(name, text)
    return t, tuple((e["path"], e["message"]) for e in errors)


@pytest.mark.parametrize("spelling", ["on", "On", "ON", "yes", "'on'", '"on"'])
def test_lookup_on_spellings_load(spelling: str) -> None:
    t, errors = _import(_lookup_yaml(f"    {spelling}: key\n"))
    assert errors == () and t is not None
    lookup = t["views"][0]["lookup"]
    assert lookup == LOOKUP and [type(k) for k in lookup] == [str, str, str]


def test_lookup_on_from_data_without_text() -> None:
    """The renaming is in the validator itself (a caller passing parsed data only)."""
    t = load(mut({"views.0.lookup": {"set": "others", "key": "state", True: "key"}}))
    assert t["views"][0]["lookup"] == LOOKUP
    data = mut({"views.0.lookup": {"set": "others", "key": "state", True: "key", "on": "key"}})
    assert error_of(data) == ("views[0].lookup", "duplicate key: on")


@pytest.mark.parametrize(
    ("lines", "path", "message"),
    [
        ("    on: key\n    'on': key\n", "views[0].lookup", "duplicate key: on"),
        ("    on: key\n    On: key\n", "views[0].lookup", "duplicate key: on"),
        ("    off: key\n", "views[0].lookup", f"unknown key: false ({HINT_KEY})"),
        ("    on: key\n    off: key\n", "views[0].lookup", f"unknown key: false ({HINT_KEY})"),
    ],
)
def test_lookup_errors(lines: str, path: str, message: str) -> None:
    assert _import(_lookup_yaml(lines)) == (None, ((path, message),))


def test_duplicate_keys_refused_in_schema2_yaml() -> None:
    text = _yaml(copy.deepcopy(BASE))
    assert text.startswith("schema: 2\nid: t_svc\n")
    two_names = text.replace("id: t_svc\n", "id: t_svc\nname: Other\n", 1)
    assert _import(two_names) == (None, (("", "duplicate key: name"),))
    nested = text.replace("  interval_s: 60\n", "  interval_s: 60\n  interval_s: 90\n", 1)
    assert _import(nested) == (None, (("queries[0]", "duplicate key: interval_s"),))
    booleans = text.replace("  interval_s: 60\n", "  yes: 1\n  On: 2\n", 1)
    assert _import(booleans) == (None, (("queries[0]", "duplicate key: true"),))


def test_duplicate_keys_refused_in_schema2_json() -> None:
    import json

    text = json.dumps(BASE, ensure_ascii=False)
    t, errors = _import(text, "t_svc.json")
    assert errors == () and t == load(copy.deepcopy(BASE))
    dup = text.replace('"id": "t_svc"', '"id": "t_svc", "priority": 3', 1)
    assert _import(dup, "t_svc.json") == (None, (("", "duplicate key: priority"),))
    nested = text.replace('"interval_s": 60', '"interval_s": 60, "interval_s": 61', 1)
    assert _import(nested, "t_svc.json") == (None, (("queries[0]", "duplicate key: interval_s"),))


def test_schema1_duplicate_keys_load_as_today(tmp_path: Any) -> None:
    from pathlib import Path

    from netmon.templates import library

    src = Path(library.__file__).parent / "library" / "apc" / "apc_ups.yaml"
    text = src.read_text(encoding="utf-8")
    assert text.count("\npriority: 50\n") == 1
    (tmp_path / "apc_ups.yaml").write_text(text + "priority: 7\n", encoding="utf-8")
    templates, errors = library.load_dir(tmp_path, "user")
    assert errors == [] and templates[0]["priority"] == 7  # PyYAML keeps the last, as before


def test_boolean_key_elsewhere_gets_the_hint() -> None:
    text = _yaml(copy.deepcopy(BASE)).replace(
        "  interval_s: 60\n", "  interval_s: 60\n  on: 1\n", 1
    )
    assert _import(text) == (None, (("queries[0]", f"unknown key: true ({HINT_KEY})"),))
    # the data path (no file text) gives the same hint
    data = mut({"sensors.0.no": 1})
    data["sensors"][0][False] = data["sensors"][0].pop("no")
    assert error_of(data) == ("sensors[0]", f"unknown key: false ({HINT_KEY})")


def test_boolean_value_where_a_string_is_required_gets_the_hint() -> None:
    enum = {"key": "mode", "type": "enum", "default": "on", "label": {"en": "Mode"}}
    text = _yaml(mut({"params.4": {**enum, "values": ["on", "off"]}}))
    text = text.replace("  - 'on'\n  - 'off'\n", "  - on\n  - off\n", 1)
    assert _import(text) == (
        None,
        (("params[4].values[0]", f"invalid value: must be a mapping ({HINT_VALUE})"),),
    )
    data = mut({"views.0.columns.0.field": True})
    assert error_of(data) == (
        "views[0].columns[0].field",
        f"unknown field: True ({HINT_VALUE})",
    )
    # a boolean where a boolean is allowed / required: no hint
    assert error_of(mut({"queries.0.interval_s": True})) == (
        "queries[0].interval_s",
        f"invalid value: must be an integer ({HINT_VALUE})",
    )
    assert error_of(mut({"params.0.required": "yes"}))[1] == "invalid value: must be true or false"


def test_value_map_boolean_keys_still_allowed() -> None:
    ch = {"key": "version", "from": "version", "value_map": {"ok": "up"}}
    ch["value_map_default"] = "down"
    text = _yaml(mut({CH: ch})).replace("      ok: up\n", "      ok: up\n      on: warning\n", 1)
    t, errors = _import(text)
    assert errors == () and t is not None
    assert t["sensors"][0]["channels"][0]["value_map"] == {"ok": "up", "true": "warning"}


def test_normalised_lookup_round_trips_through_safe_dump() -> None:
    import yaml

    t, errors = _import(_lookup_yaml("    on: key\n"))
    assert errors == () and t is not None
    assert yaml.safe_load(yaml.safe_dump(t)) == t
    assert "'on': key" in yaml.safe_dump(t["views"][0])


def test_rule_values_keep_the_authors_spelling() -> None:
    from netmon.infra.sets.rules import rule_matches

    rules = [
        _rule(value="on"),
        _rule(value="On"),
        _rule(value="true"),
        _rule(value="'on'"),
        _rule(op="in", value=["Yes", "x", "false"]),
    ]
    text = _yaml(mut({f"{SET}.auto_add": [rules]}))
    for word in ("on", "On", "true", "Yes", "false"):
        text = text.replace(f"value: '{word}'", f"value: {word}").replace(
            f"- '{word}'", f"- {word}"
        )
    text = text.replace("value: '''on'''", "value: 'on'")
    t, errors = _import(text)
    assert errors == () and t is not None
    got = t["instance_sets"][0]["auto_add"][0]
    assert got[0] == {"field": "state", "op": "equals", "value": True, "value_text": "on"}
    assert got[1] == {"field": "state", "op": "equals", "value": True, "value_text": "On"}
    assert got[2] == {"field": "state", "op": "equals", "value": True}  # spelled true: no text
    assert got[3] == {"field": "state", "op": "equals", "value": "on"}  # quoted: a string
    assert got[4]["value"] == [True, "x", False]
    assert got[4]["value_text"] == ["Yes", None, None]
    # the bind preview and the sync both match through infra/sets/rules.py
    assert rule_matches(got[0], {"state": "On"}) and rule_matches(got[0], {"state": True})
    assert not rule_matches(got[0], {"state": "true"})
    assert rule_matches(got[2], {"state": "TRUE"}) and not rule_matches(got[2], {"state": "on"})
    assert rule_matches(got[4], {"state": "yes"}) and rule_matches(got[4], {"state": False})
    # the data path (no file text) keeps booleans without a spelling
    assert load(mut({f"{SET}.auto_add": [[_rule(value=True)]]}))["instance_sets"][0]["auto_add"][
        0
    ] == [{"field": "state", "op": "equals", "value": True}]


def test_loader_reads_files_strictly(tmp_path: Any) -> None:
    from netmon.templates import library

    (tmp_path / "t_svc.yaml").write_text(_lookup_yaml("    on: key\n"), encoding="utf-8")
    text = _yaml(copy.deepcopy(BASE)).replace("id: t_svc\n", "id: t_dup\nname: Other\n", 1)
    (tmp_path / "t_dup.yaml").write_text(text, encoding="utf-8")
    templates, errors = library.load_dir(tmp_path, "user")
    assert [t["id"] for t in templates] == ["t_svc"]
    assert templates[0]["views"][0]["lookup"] == LOOKUP
    assert [(e["file"], e["path"], e["message"]) for e in errors] == [
        ("t_dup.yaml", "", "duplicate key: name")
    ]
