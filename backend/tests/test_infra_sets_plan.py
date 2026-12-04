"""[infra-F0] F0-04c: the bind preview's per-set counts (`netmon.infra.sets.plan.preview_counts`,
api.md § [infra-F0] `BindingPreview.sets[]`): rows, dropped by reason, instances, with_sensor,
capped, rows_only, max / max_clamped_from, the invariants — pure cases and against the HTTP
appliance simulator (tests/sim/httpapp) with the QA fixture template."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.infra.kinds import http_get
from netmon.infra.sets.plan import SAMPLE_ROWS, effective_max, preview_counts
from netmon.infra.sets.rules import auto_add_matches, is_excluded, rule_matches
from netmon.templates import library, schema2

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))
from harness import fixture_template, running_appliance  # noqa: E402

SET: dict[str, Any] = {
    "id": "svc",
    "name": {"en": "Services", "he": "שירותים"},
    "query": "services",
    "key": "name",
    "label": "label",
    "auto_add": [[{"field": "mode", "op": "equals", "value": "auto"}]],
    "exclude": [{"field": "name", "op": "prefix", "value": "test_"}],
    "max": 2,
    "sensor": {"name": {"en": "S {label}"}, "channels": []},
}


def _row(name: Any, label: Any = "L", mode: str = "auto") -> dict[str, Any]:
    return {"name": name, "label": label if label != "L" else name, "mode": mode}


def _invariants(c: dict[str, Any]) -> None:
    assert c["instances"] == c["with_sensor"] + c["capped"] + c["rows_only"]
    assert c["rows"] == c["instances"] + sum(c["dropped"].values())


CASES = [
    # (name, set overrides, rows, max_setting, expected subset)
    ("empty", {}, [], 500, {"rows": 0, "instances": 0, "with_sensor": 0}),
    (
        "every_reason",
        {},
        [
            _row("a"),
            _row("a"),  # duplicate (first kept)
            _row(None),  # missing key
            _row(""),  # empty key
            _row("b", label=""),  # empty label
            _row("test_x"),  # excluded
            _row("c", mode="manual"),  # no auto_add match -> rows only
            _row("d"),
            _row("e"),  # beyond max 2 -> capped
        ],
        500,
        {
            "rows": 9,
            "dropped": {"duplicate_key": 1, "missing_key": 3, "excluded": 1},
            "instances": 4,
            "with_sensor": 2,
            "capped": 1,
            "rows_only": 1,
            "max": 2,
            "max_clamped_from": None,
        },
    ),
    (
        "attributes_only",
        {"sensor": None},
        [_row("a"), _row("b"), _row("c", mode="manual")],
        500,
        {"instances": 3, "with_sensor": 0, "capped": 0, "rows_only": 3},
    ),
    (
        "no_auto_add_monitors_all",
        {"auto_add": None, "max": 10},
        [_row("a", mode="x"), _row("b", mode="y")],
        500,
        {"with_sensor": 2, "rows_only": 0},
    ),
    (
        "clamped_by_setting",
        {"max": 100},
        [_row(f"s{i}") for i in range(5)],
        3,
        {"with_sensor": 3, "capped": 2, "max": 3, "max_clamped_from": 100},
    ),
    (
        "excluded_duplicate_is_duplicate",
        {},
        [_row("test_a"), _row("test_a")],
        500,
        {"dropped": {"duplicate_key": 1, "missing_key": 0, "excluded": 1}, "instances": 0},
    ),
    (
        "numeric_and_bool_keys",
        {"key": "id", "label": "id", "auto_add": None, "exclude": None, "max": 5},
        [{"id": 1}, {"id": 1.0}, {"id": True}, {"id": 0}, {"id": None}],
        500,
        {
            "rows": 5,
            "instances": 4,
            "dropped": {"duplicate_key": 0, "missing_key": 1, "excluded": 0},
        },
    ),
]


@pytest.mark.parametrize(
    ("over", "rows", "max_setting", "expected"),
    [pytest.param(o, r, m, e, id=n) for n, o, r, m, e in CASES],
)
def test_counts(over: dict, rows: list, max_setting: int, expected: dict) -> None:
    c = preview_counts({**SET, **over}, rows, max_setting=max_setting)
    _invariants(c)
    for k, v in expected.items():
        assert c[k] == v, k
    assert c["set"] == "svc" and c["query"] == "services" and c["name"]["he"] == "שירותים"
    assert set(c) == {
        "set",
        "name",
        "query",
        "rows",
        "dropped",
        "instances",
        "with_sensor",
        "capped",
        "rows_only",
        "max",
        "max_clamped_from",
        "sample",
    }


def test_capping_in_label_order_and_sample() -> None:
    rows = [_row(f"k{i:02d}", label=f"Label {50 - i:02d}") for i in range(30)]
    c = preview_counts({**SET, "exclude": None, "max": 2}, rows, max_setting=500)
    assert len(c["sample"]) == SAMPLE_ROWS
    assert [s["label"] for s in c["sample"][:3]] == ["Label 21", "Label 22", "Label 23"]
    assert [s["will_monitor"] for s in c["sample"][:3]] == [True, True, False]


def test_rules_and_helpers() -> None:
    assert effective_max(64, 500) == (64, None) and effective_max(600, 500) == (500, 600)
    row = {"state": "Running", "n": "12", "flag": True}
    assert rule_matches({"field": "state", "op": "equals", "value": "running"}, row)
    assert rule_matches({"field": "missing", "op": "ne", "value": "x"}, row)
    assert not rule_matches({"field": "flag", "op": "equals", "value": "true"}, row)
    assert rule_matches({"field": "n", "op": "gt", "value": 5}, row)
    assert rule_matches({"field": "state", "op": "regex", "value": "^Run"}, row)
    assert rule_matches({"field": "state", "op": "in", "value": ["stopped", "RUNNING"]}, row)
    assert is_excluded([{"field": "state", "op": "prefix", "value": "run"}], row)
    assert not is_excluded(None, row)
    assert auto_add_matches(None, None, row)
    assert not auto_add_matches(None, [{"field": "state", "op": "ne", "value": "x"}], row)


# IT-X11 extension: a rule value written as a bare on / off / yes / no keeps the author's text
# (`value_text`); against a string attribute it is compared as that text, against a boolean
# attribute as the boolean; a boolean without a spelling (written true / false) matches the
# texts "true" / "false". Shared by the bind preview (plan.py) and the sync.
ON = {"value": True, "value_text": "On"}
OFF = {"value": False, "value_text": "off"}
TRUE = {"value": True}
BOOL_CASES: list[tuple[str, str, dict[str, Any], Any, bool]] = [
    # attribute is a string
    ("str_on_equals", "equals", ON, "On", True),
    ("str_on_case", "equals", ON, " on ", True),
    ("str_on_vs_true_text", "equals", ON, "true", False),
    ("str_on_vs_off", "equals", ON, "Off", False),
    ("str_off_equals", "equals", OFF, "OFF", True),
    ("str_true_text", "equals", TRUE, "True", True),
    ("str_true_vs_on", "equals", TRUE, "on", False),
    ("str_on_ne", "ne", ON, "Off", True),
    ("str_on_ne_same", "ne", ON, "ON", False),
    ("str_on_prefix", "prefix", {"value": True, "value_text": "yes"}, "Yes, enabled", True),
    ("str_in", "in", {"value": [True, "x"], "value_text": ["Yes", None]}, "YES", True),
    ("str_in_other", "in", {"value": [True, "x"], "value_text": ["Yes", None]}, "x", True),
    ("str_not_in", "not_in", {"value": [False], "value_text": ["No"]}, "no", False),
    # attribute is a boolean
    ("bool_on", "equals", ON, True, True),
    ("bool_on_vs_false", "equals", ON, False, False),
    ("bool_off", "equals", OFF, False, True),
    ("bool_true", "equals", TRUE, True, True),
    ("bool_ne", "ne", ON, False, True),
    ("bool_in", "in", {"value": [True, "x"], "value_text": ["Yes", None]}, True, True),
    ("bool_vs_string_rule", "equals", {"value": "on"}, True, False),  # as before
    # booleans never equal numbers (the documented reading)
    ("number_vs_bool_rule", "equals", TRUE, 1, False),
    ("bool_vs_number_rule", "equals", {"value": 1}, True, False),
    ("number_in_bool_list", "in", {"value": [True]}, 1, False),
    # attribute is missing
    ("missing_equals", "equals", ON, None, False),
    ("missing_ne", "ne", ON, None, True),
    ("missing_in", "in", {"value": [True], "value_text": ["on"]}, None, False),
    ("missing_not_in", "not_in", {"value": [True], "value_text": ["on"]}, None, True),
    ("missing_prefix", "prefix", ON, None, False),
]


@pytest.mark.parametrize(
    ("op", "rule", "cell", "want"),
    [pytest.param(o, r, c, w, id=n) for n, o, r, c, w in BOOL_CASES],
)
def test_boolean_rule_values(op: str, rule: dict[str, Any], cell: Any, want: bool) -> None:
    row = {} if cell is None else {"attr": cell}
    assert rule_matches({"field": "attr", "op": op, **rule}, row) is want


def test_boolean_rule_values_in_the_preview_counts() -> None:
    rows = [
        {**_row("a"), "start_mode": "On"},
        {**_row("b"), "start_mode": "Off"},
        {**_row("c"), "start_mode": True},
        _row("d"),
    ]
    rule = {"field": "start_mode", "op": "equals", "value": True, "value_text": "on"}
    c = preview_counts(
        {**SET, "exclude": None, "auto_add": [[rule]], "max": 10}, rows, max_setting=500
    )
    assert c["with_sensor"] == 2 and c["rows_only"] == 2


# ------------------------------------------------------------------ against the simulator
def _template(tmp_path: Path) -> dict[str, Any]:
    shutil.copy(fixture_template("v1/qa_appliance.yaml"), tmp_path / "qa_appliance.yaml")
    templates, errors = library.load_dir(tmp_path, "user")
    assert not errors
    return templates[0]


async def _rows(port: int, query: dict[str, Any], variant: int, params: dict) -> list[dict]:
    fields = dict(query["variants"][variant]["fields"])
    fields = schema2.substitute_refs(fields, params)
    fields["path"] = http_get.substitute_path(fields["path"], params)
    session = http_get.HttpSession()
    await session.open(DeviceRef(1, "sim", "127.0.0.1"), None)
    try:
        q = ResolvedQuery(1, query["id"], "http_get", fields, variant, 10.0, None)
        res = await http_get.execute(session, q, ExecCtx())
    finally:
        await session.close()
    assert res.status == "ok", res.message
    return list(res.rows)


async def test_counts_on_the_simulator(tmp_path: Path) -> None:
    t = _template(tmp_path)
    queries = {q["id"]: q for q in t["queries"]}
    sets = {s["id"]: s for s in t["instance_sets"]}
    with running_appliance(version="2.4.1") as app:
        params = {"port": app.port, "service_prefix_excluded": "test_"}
        vol_rows = await _rows(app.port, queries["volumes"], 0, params)
        svc_rows = await _rows(app.port, queries["services"], 1, params)
    vol = preview_counts(
        schema2.substitute_refs(sets["volumes"], params), vol_rows, max_setting=500
    )
    svc = preview_counts(
        schema2.substitute_refs(sets["services"], params), svc_rows, max_setting=500
    )
    for c in (vol, svc):
        _invariants(c)
    # cases.json (F0-Q1): volumes 4 rows, 3 monitored (online); services 6 rows, test_probe
    # excluded by prefix, 3 of the others start automatically
    assert (vol["rows"], vol["instances"], vol["with_sensor"], vol["rows_only"]) == (4, 4, 3, 1)
    assert vol["name"] == {"en": "Volumes", "he": "כרכים"}
    assert (svc["rows"], svc["dropped"]["excluded"], svc["instances"]) == (6, 1, 5)
    assert (svc["with_sensor"], svc["capped"], svc["rows_only"]) == (3, 0, 2)
    # a lower installation limit clamps the template's max (with the note value)
    clamped = preview_counts(
        schema2.substitute_refs(sets["volumes"], params), vol_rows, max_setting=2
    )
    _invariants(clamped)
    assert (clamped["max"], clamped["max_clamped_from"], clamped["capped"]) == (2, 50, 1)
