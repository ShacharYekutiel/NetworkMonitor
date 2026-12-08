"""[infra-S7] S7-02 loader: `each_member`, `for_each_when`, sets over `for_each` queries (union +
`item`), bounds `{setting, item}`, param type `binding_list`, `views[].foreign` / `row_filter` /
`cell_bounds` (data-model § [infra-S7] Schema-2 additions; architecture § IT.12.11).

Table-driven: one broken input per message, with its exact path. Plus the normalised form
(keys present only when used), the for_each expansion with `for_each_when` and item bounds,
and the pure union helpers the runtime uses for a set over a `for_each` query."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from netmon.infra.bindings import resolve
from netmon.infra.collector import bounds
from netmon.infra.sets import plan
from netmon.templates import schema2
from tests.schema2_cases import DROP, error_of, load, mut

WEB_APPS = {
    "key": "web_apps", "type": "object_list", "item_key": "id",
    "label": {"en": "Web applications", "he": "יישומי אינטרנט"},
    "fields": [
        {"key": "id", "type": "string", "label": {"en": "Id", "he": "מזהה"}},
        {"key": "path", "type": "string", "label": {"en": "Path", "he": "נתיב"}, "default": "/"},
        {"key": "via_farm", "type": "boolean", "label": {"en": "Farm", "he": "חווה"},
         "default": True},
        {"key": "via_members", "type": "boolean", "label": {"en": "Members", "he": "שרתים"},
         "default": True},
        {"key": "warning_ms", "type": "integer", "label": {"en": "Warn", "he": "אזהרה"}},
        {"key": "note", "type": "string", "label": {"en": "Note", "he": "הערה"}, "default": ""},
    ],
}  # fmt: skip
SQL = {
    "key": "sql_instances", "type": "binding_list", "template": "mssql_instance",
    "label": {"en": "SQL instances", "he": "מופעי SQL"},
}  # fmt: skip
PATTERN = {
    "key": "content_db_pattern", "type": "string", "default": "(?i)content",
    "label": {"en": "Pattern", "he": "תבנית"},
}  # fmt: skip
EN_HE = {"en": "x", "he": "x"}


def _get(path: str, **kw: Any) -> dict[str, Any]:
    q = {"kind": "http_get", "path": path, "extract": [{"field": "ok", "contains": "ok"}]}
    q.update(kw)
    return q


FARM: dict[str, Any] = {
    "schema": 2,
    "id": "t_farm",
    "version": 1,
    "name": {"en": "Farm", "he": "חווה"},
    "priority": 0,
    "match": [],
    "requires": {"source": "http", "feature": "infra_applications"},
    "applies_to": {"infra_kind": ["service"]},
    "params": [WEB_APPS, SQL, PATTERN],
    "queries": [
        {
            "id": "web_app",
            "interval_s": 60,
            "for_each": "web_apps",
            "for_each_when": "via_farm",
            **_get("/x/{item: id}"),
        },
        {
            "id": "web_app_members",
            "interval_s": 120,
            "for_each": "web_apps",
            "for_each_when": "via_members",
            "each_member": True,
            **_get("/x/{item: id}"),
        },
        {"id": "plain", "interval_s": 60, **_get("/")},
    ],  # fmt: skip
    "sensors": [
        {
            "id": "web_app",
            "name": {"en": "Web app {item.id}", "he": "יישום {item.id}"},
            "query": "web_app",
            "for_each": "web_apps",
            "channels": [
                {
                    "key": "ok",
                    "from": "ok",
                    "down_max": 0,
                    "warning_max": {
                        "setting": "infra_sharepoint_web_app_warning_ms",
                        "item": "warning_ms",
                    },
                },
            ],  # fmt: skip
        },
        {"id": "plain", "name": EN_HE, "query": "plain", "channels": [{"key": "ok", "from": "ok"}]},
    ],
    "instance_sets": [
        {
            "id": "web_app_servers",
            "name": {"en": "Servers", "he": "שרתים"},
            "query": "web_app_members",
            "key": ["item", "member"],
            "label": ["item", "member"],
            "attributes": ["ok", "item", "member"],
            "max": 100,
            "missing_policy": "warning",
        }
    ],
    "views": [
        {
            "id": "content_dbs",
            "title": {"en": "Content databases", "he": "מסדי תוכן"},
            "foreign": {
                "template": "mssql_instance",
                "set": "databases",
                "bindings": {"param": "sql_instances"},
            },
            "row_filter": {"field": "label", "regex": {"param": "content_db_pattern"}},
            "cell_bounds": [
                {
                    "field": "attr.size_mb",
                    "divide_by": 1024,
                    "warning_max": {"setting": "infra_sharepoint_content_db_warning_gb"},
                    "down_max": {"setting": "infra_sharepoint_content_db_down_gb"},
                },
            ],
            "columns": [
                {"field": "label", "title": EN_HE},
                {"field": "attr.size_mb", "title": EN_HE},
            ],
            "default_sort": [{"field": "attr.size_mb", "dir": "desc"}],
        },
        {
            "id": "servers",
            "title": {"en": "Servers", "he": "שרתים"},
            "foreign": {"template": "sharepoint_server", "set": "setup", "bindings": "members"},
            "columns": [
                {"field": "device", "title": EN_HE},
                {"field": "attr.version", "title": EN_HE},
            ],
        },
        {
            "id": "own",
            "title": {"en": "Own", "he": "שלי"},
            "set": "web_app_servers",
            "columns": [{"field": "label", "title": EN_HE}],
        },
    ],  # fmt: skip
}


def farm(edits: dict[str, Any] | None = None) -> dict[str, Any]:
    return mut(edits or {}, FARM)


def test_farm_loads_normalised() -> None:
    t = load(farm(), "shipped")
    q = {x["id"]: x for x in t["queries"]}
    assert q["web_app"]["for_each_when"] == "via_farm" and "each_member" not in q["web_app"]
    assert q["web_app_members"]["each_member"] is True
    assert q["web_app_members"]["row_fields"] == ["ok", "member"]
    assert "for_each_when" not in q["plain"] and "each_member" not in q["plain"]
    s = t["instance_sets"][0]
    assert s["for_each"] == "web_apps" and s["key"] == ["item", "member"]
    sensor = t["sensors"][0]
    assert sensor["for_each_when"] == "via_farm"  # follows the query's items
    assert sensor["channels"][0]["bounds_from"] == {
        "warning_max": {"setting": "infra_sharepoint_web_app_warning_ms", "param": None,
                        "item": "warning_ms"}
    }  # fmt: skip
    assert "for_each_when" not in t["sensors"][1]
    p = {x["key"]: x for x in t["params"]}
    assert p["sql_instances"] == {
        "key": "sql_instances", "type": "binding_list", "label": SQL["label"], "help": None,
        "required": False, "template": "mssql_instance", "max_items": 16, "default": [],
    }  # fmt: skip
    v = {x["id"]: x for x in t["views"]}
    assert v["content_dbs"]["set"] is None
    assert v["content_dbs"]["foreign"] == {
        "template": "mssql_instance",
        "set": "databases",
        "bindings": {"param": "sql_instances"},
    }
    assert v["content_dbs"]["row_filter"] == {
        "field": "label",
        "regex": {"param": "content_db_pattern"},
    }
    assert v["content_dbs"]["cell_bounds"] == [
        {"field": "attr.size_mb", "divide_by": 1024,
         "warning_max": {"setting": "infra_sharepoint_content_db_warning_gb"},
         "down_max": {"setting": "infra_sharepoint_content_db_down_gb"}}
    ]  # fmt: skip
    assert v["servers"]["foreign"]["bindings"] == "members"
    assert "row_filter" not in v["servers"] and "cell_bounds" not in v["servers"]
    assert "foreign" not in v["own"] and "row_filter" not in v["own"]


def test_keys_absent_when_unused_digest_stable() -> None:
    """A template without the S7 keys normalises exactly as before (no new key appears)."""
    from tests.schema2_cases import BASE

    t = load(copy.deepcopy(BASE))
    for q in t["queries"]:
        assert "each_member" not in q and "for_each_when" not in q
    for s in t["instance_sets"]:
        assert "for_each" not in s and isinstance(s["key"], str)
    for v in t["views"]:
        assert not {"foreign", "row_filter", "cell_bounds"} & set(v)


def test_each_member_kept_on_for_each_copies() -> None:
    t = load(farm(), "shipped")
    params = resolve.validate_params(
        t,
        {"web_apps": [{"id": "a", "via_members": True}, {"id": "b", "via_members": False},
                      {"id": "c", "via_farm": False, "warning_ms": 1500}]},
    )  # fmt: skip
    snap = resolve.resolve(t, params)
    ids = [q["id"] for q in snap["queries"]]
    # for_each_when: web_app for a, b (via_farm), web_app_members for a, c (via_members)
    assert ids == ["web_app__a", "web_app__b", "web_app_members__a", "web_app_members__c", "plain"]
    copies = {q["id"]: q for q in snap["queries"]}
    assert copies["web_app_members__a"]["each_member"] is True
    assert copies["web_app_members__c"]["item"] == {"param": "web_apps", "id": "c"}
    assert "each_member" not in copies["web_app__a"]
    sensors = [s["id"] for s in snap["sensors"]]
    assert sensors == ["web_app__a", "web_app__b", "plain"]
    # the snapshot's set: the base query; its copies through set_queries
    sd = resolve.set_of(snap, "web_app_servers")
    assert sd["query"] == "web_app_members"
    assert resolve.set_queries(snap, sd) == ["web_app_members__a", "web_app_members__c"]
    assert resolve.set_queries(snap, {"query": "plain"}) == ["plain"]


def test_item_bounds_value_and_resolution() -> None:
    t = load(farm(), "shipped")
    params = resolve.validate_params(
        t,
        {"web_apps": [{"id": "a", "warning_ms": 1500}, {"id": "b"}, {"id": "z", "warning_ms": 0}]},
    )
    snap = resolve.resolve(t, params)
    refs = {
        s["id"]: s["channels"][0]["bounds_from"]["warning_max"]
        for s in snap["sensors"]
        if s.get("item")
    }
    assert refs["web_app__a"]["value"] == 1500 and refs["web_app__b"]["value"] is None
    settings = {"infra_sharepoint_web_app_warning_ms": 2000}
    assert bounds.resolve_ref(refs["web_app__a"], params, settings) == 1500.0
    assert bounds.resolve_ref(refs["web_app__b"], params, settings) == 2000.0  # null: setting
    assert bounds.resolve_ref(refs["web_app__z"], params, settings) == 2000.0  # 0: setting
    defs = next(s for s in snap["sensors"] if s["id"] == "web_app__a")["channels"]
    eff = bounds.effective(defs, {}, params, settings)
    assert (
        eff["ok"]["warning_max"]["value"] == 1500 and eff["ok"]["warning_max"]["source"] == "item"
    )
    defs = next(s for s in snap["sensors"] if s["id"] == "web_app__b")["channels"]
    assert bounds.effective(defs, {}, params, settings)["ok"]["warning_max"]["source"] == "setting"


class _Res:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows


def test_union_rows_and_joined_key() -> None:
    t = load(farm(), "shipped")
    params = resolve.validate_params(t, {"web_apps": [{"id": "a"}, {"id": "c"}]})
    snap = resolve.resolve(t, params)
    rows = resolve.union_rows(
        snap,
        {
            "web_app_members__c": _Res([{"ok": 1, "member": "SP2"}]),
            "web_app_members__a": [{"ok": 1, "member": "SP1"},
                                   {"member": "SP2", "alive": 0, "status": "refused"}],
            "plain": _Res([{"ok": 1}]),  # not a copy: ignored
        },
    )  # fmt: skip
    assert rows == [
        {"ok": 1, "member": "SP1", "item": "a"},
        {"member": "SP2", "alive": 0, "status": "refused", "item": "a"},
        {"ok": 1, "member": "SP2", "item": "c"},
    ]
    sd = resolve.set_of(snap, "web_app_servers")
    dropped, kept = plan.classify(sd, rows)
    assert [(c.key, c.label) for c in kept] == [
        ("a/SP1", "a / SP1"),
        ("a/SP2", "a / SP2"),
        ("c/SP2", "c / SP2"),
    ]
    assert dropped["missing_key"] == 0
    _, kept = plan.classify(sd, [{"ok": 1, "item": "a"}])  # no member: no key
    assert kept == []
    assert schema2.row_value({"a": 1}, "a") == 1


def test_binding_list_param_values() -> None:
    t = load(farm(), "shipped")
    spec = next(p for p in t["params"] if p["key"] == "sql_instances")
    assert schema2.validate_param_value(spec, [3, 7])
    for bad in ([0], [True], ["3"], [3, 3], list(range(1, 18)), "3"):
        assert not schema2.validate_param_value(spec, bad), bad
    with pytest.raises(resolve.ParamError) as exc:
        resolve.validate_params(t, {"sql_instances": [1, 1]})
    assert exc.value.message == "invalid value: must be a list of at most 16 binding ids"


S = "sensors[0]"
Q1 = "queries[1]"
V0 = "views[0]"
CASES: list[tuple[str, dict[str, Any], str, str]] = [
    # each_member
    ("each_member_not_service", {"applies_to": {"infra_kind": ["server"]}},
     f"{Q1}.each_member", "each_member needs a service template over http"),
    ("each_member_no_applies_to", {"applies_to": DROP, "views": [FARM["views"][2]]},
     f"{Q1}.each_member", "each_member needs a service template over http"),
    ("each_member_bad_bool", {"queries.1.each_member": "yes"},
     f"{Q1}.each_member", "invalid value: must be true or false"),
    ("each_member_in_variant",
     {"queries.2": {"id": "plain", "interval_s": 60,
                    "variants": [{"when": {}, "each_member": True, **_get("/")}]}},
     "queries[2].variants[0]", "unknown key: each_member"),
    ("each_member_read_by_sensor", {"sensors.0.query": "web_app_members"},
     f"{S}.query", "each_member queries feed sets"),
    ("each_member_fact",
     {"queries.2.each_member": True,
      "facts": [{"fact": "cluster_member", "query": "plain", "op": "rows"}],
      "sensors": [FARM["sensors"][0]]},
     "facts[0].query", "each_member queries feed sets"),
    # for_each_when
    ("for_each_when_no_for_each", {"queries.2.for_each_when": "via_farm"},
     "queries[2].for_each_when", "for_each_when needs for_each"),
    ("for_each_when_unknown", {"queries.0.for_each_when": "nope"},
     "queries[0].for_each_when", "unknown item field: nope"),
    ("for_each_when_not_bool", {"queries.0.for_each_when": "path"},
     "queries[0].for_each_when", "item field path is not a boolean"),
    ("for_each_when_sensor_differs", {"sensors.0.for_each_when": "via_members"},
     f"{S}.for_each_when", "for_each_when must match query web_app (via_farm)"),
    ("for_each_when_sensor_query_has_none",
     {"queries.0.for_each_when": DROP, "sensors.0.for_each_when": "via_farm"},
     f"{S}.for_each_when", "query web_app has no for_each_when"),
    ("for_each_when_sensor_no_for_each",
     {"sensors.1.for_each_when": "via_farm"},
     "sensors[1].for_each_when", "for_each_when needs for_each"),
    # sets over for_each queries
    ("set_key_unknown", {"instance_sets.0.key": "nope"},
     "instance_sets[0].key", "unknown field: nope (not in the query's fields)"),
    ("set_key_list_short", {"instance_sets.0.key": ["item"]},
     "instance_sets[0].key", "invalid value: must be a field or a list of 2-4"),
    ("set_key_list_twice", {"instance_sets.0.key": ["item", "item"]},
     "instance_sets[0].key", "invalid value: a field is named twice"),
    ("set_label_list_unknown", {"instance_sets.0.label": ["item", "nope"]},
     "instance_sets[0].label[1]", "unknown field: nope (not in the query's fields)"),
    # bounds {setting, item}
    ("item_bound_unknown_field",
     {"sensors.0.channels.0.warning_max": {"setting": "infra_sharepoint_web_app_warning_ms",
                                           "item": "nope"}},
     f"{S}.channels[0].warning_max.item", "unknown item field: nope"),
    ("item_bound_not_numeric",
     {"sensors.0.channels.0.warning_max": {"setting": "infra_sharepoint_web_app_warning_ms",
                                           "item": "note"}},
     f"{S}.channels[0].warning_max.item", "item field note is not numeric"),
    ("item_bound_and_param",
     {"sensors.0.channels.0.warning_max": {"setting": "infra_sharepoint_web_app_warning_ms",
                                           "item": "warning_ms", "param": "content_db_pattern"}},
     f"{S}.channels[0].warning_max", "invalid value: exactly one of param and item"),
    ("item_bound_outside_for_each",
     {"sensors.1.channels.0.warning_max": {"setting": "infra_sharepoint_web_app_warning_ms",
                                           "item": "warning_ms"}},
     "sensors[1].channels[0].warning_max.item",
     "invalid value: {item} is only allowed in a for_each entry"),
    ("item_bound_unknown_setting",
     {"sensors.0.channels.0.warning_max": {"setting": "nope", "item": "warning_ms"}},
     f"{S}.channels[0].warning_max.setting", "unknown setting: nope"),
    # binding_list
    ("binding_list_no_template", {"params.1.template": DROP},
     "params[1].template", schema2.ID_MESSAGE),
    ("binding_list_bad_template", {"params.1.template": "Bad-Id"},
     "params[1].template", schema2.ID_MESSAGE),
    ("binding_list_max_items", {"params.1.max_items": 65},
     "params[1].max_items", "invalid value: must be 1-64"),
    ("binding_list_bad_default", {"params.1.default": [0]},
     "params[1].default", "invalid default for param sql_instances"),
    ("template_on_other_type", {"params.2.template": "x_y"},
     "params[2].template", "invalid value: template applies only to binding_list"),
    # foreign views
    ("foreign_not_service",
     {"applies_to": {"infra_kind": ["server"]}, "queries.1.each_member": DROP,
      "instance_sets": DROP, "views": FARM["views"][:2]},
     f"{V0}.foreign", "foreign views are for service templates"),
    ("foreign_and_set", {"views.0.set": "web_app_servers"},
     f"{V0}.set", "foreign views name their set in foreign"),
    ("foreign_and_objects", {"views.0.objects": "vm"},
     f"{V0}.objects", "foreign views name their set in foreign"),
    ("foreign_lookup", {"views.0.lookup": {"set": "x", "key": "y", "on": "key"}},
     f"{V0}.lookup", "foreign views take no lookup or backed_by"),
    ("foreign_backed_by", {"views.0.backed_by": {"template": "x_y", "match": "name"}},
     f"{V0}.backed_by", "foreign views take no lookup or backed_by"),
    ("foreign_missing_bindings", {"views.0.foreign.bindings": DROP},
     f"{V0}.foreign", "missing key: bindings"),
    ("foreign_bad_template", {"views.0.foreign.template": "No"},
     f"{V0}.foreign.template", schema2.ID_MESSAGE),
    ("foreign_bad_set", {"views.0.foreign.set": 3},
     f"{V0}.foreign.set", schema2.ID_MESSAGE),
    ("foreign_bad_bindings", {"views.0.foreign.bindings": "all"},
     f"{V0}.foreign.bindings", "invalid value: must be members or {param: <key>}"),
    ("foreign_unknown_param", {"views.0.foreign.bindings": {"param": "nope"}},
     f"{V0}.foreign.bindings", "unknown param: nope"),
    ("foreign_param_not_binding_list",
     {"views.0.foreign.bindings": {"param": "content_db_pattern"}},
     f"{V0}.foreign.bindings",
     "invalid value: param content_db_pattern must be of type binding_list"),
    ("foreign_param_other_template", {"views.0.foreign.template": "exchange_server"},
     f"{V0}.foreign.bindings",
     "param sql_instances is not a binding_list of exchange_server bindings"),
    ("foreign_column_bad", {"views.0.columns.0.field": "lookup.label"},
     f"{V0}.columns[0].field", "unknown field: lookup.label"),
    ("foreign_sort_bad", {"views.0.default_sort.0.field": "attr."},
     f"{V0}.default_sort[0].field", "unknown field: attr."),
    # row_filter / cell_bounds
    ("row_filter_on_own_view", {"views.2.row_filter": {"field": "label", "regex": "x"}},
     "views[2].row_filter", "row_filter is only for foreign views"),
    ("cell_bounds_on_own_view", {"views.2.cell_bounds": [{"field": "attr.ok", "down_max": 1}]},
     "views[2].cell_bounds", "cell_bounds is only for foreign views"),
    ("row_filter_field", {"views.0.row_filter.field": "status"},
     f"{V0}.row_filter.field", "unknown field: status"),
    ("row_filter_param_type", {"views.0.row_filter.regex": {"param": "sql_instances"}},
     f"{V0}.row_filter.regex", "invalid value: param sql_instances must be of type string"),
    ("row_filter_bad_regex", {"views.0.row_filter.regex": "(a"},
     f"{V0}.row_filter.regex", None),
    ("row_filter_bad_default", {"params.2.default": "(a"},
     f"{V0}.row_filter.regex", None),
    ("cell_bounds_empty", {"views.0.cell_bounds": []},
     f"{V0}.cell_bounds", "invalid value: must be a list of 1-8 items"),
    ("cell_bounds_too_many", {"views.0.cell_bounds": [{"field": "attr.a", "down_max": 1}] * 9},
     f"{V0}.cell_bounds", "invalid value: must be a list of 1-8 items"),
    ("cell_bounds_field", {"views.0.cell_bounds.0.field": "label"},
     f"{V0}.cell_bounds[0].field", "unknown field: label"),
    ("cell_bounds_divide", {"views.0.cell_bounds.0.divide_by": 0},
     f"{V0}.cell_bounds[0].divide_by", "invalid value: must be 1-1048576"),
    ("cell_bounds_no_bound", {"views.0.cell_bounds.0": {"field": "attr.size_mb"}},
     f"{V0}.cell_bounds[0]", "invalid value: needs at least one bound"),
    ("cell_bounds_setting", {"views.0.cell_bounds.0.down_max": {"setting": "nope"}},
     f"{V0}.cell_bounds[0].down_max.setting", "unknown setting: nope"),
    ("cell_bounds_setting_not_number",
     {"views.0.cell_bounds.0.down_max": {"setting": "infra_sharepoint_app_pools_ignore"}},
     f"{V0}.cell_bounds[0].down_max.setting",
     "invalid value: setting infra_sharepoint_app_pools_ignore is not a number setting"),
    ("cell_bounds_value", {"views.0.cell_bounds.0.down_max": "big"},
     f"{V0}.cell_bounds[0].down_max", "invalid value: must be a number"),
]  # fmt: skip


@pytest.mark.parametrize(
    ("edits", "path", "message"), [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_messages(edits: dict[str, Any], path: str, message: str | None) -> None:
    got = error_of(farm(edits), "shipped")
    assert got[0] == path
    if message is None:
        assert got[1].startswith("invalid regex: "), got
    else:  # a `true` given without the file text gets the loader's YAML hint appended
        assert got[1] == message or got[1].startswith(f"{message} (YAML reads"), got


def test_case_names_unique() -> None:
    names = [c[0] for c in CASES]
    assert len(names) == len(set(names))


def test_each_member_with_each_node_refused() -> None:
    """`each_node` needs a WinRM cluster template and `each_member` an http service template, so
    the two can never stand together: whichever is checked first refuses the query."""
    d = farm({"queries.1.each_node": True})
    path, message = error_of(d, "shipped")
    assert path == f"{Q1}.each_node" and message.startswith("each_node needs a cluster template")


def test_version_probe_on_each_member_refused() -> None:
    d = farm({"version_probe": {"query": "web_app_members", "field": "ok", "parse": "dotted"}})
    assert error_of(d, "shipped") == (
        "version_probe.query",
        "version_probe.query must be a query of this template",
    )
