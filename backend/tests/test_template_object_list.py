"""[infra-S3] S3-11 list-of-objects params and per-item expansion; companion templates
(architecture § IT.8.5a; data-model § [infra-S3] Schema-2 additions; plan row S3-11):

- every loader message once (object_list, for_each, {item}, any_classic / Security, companions,
  events.source);
- the digest of every shipped template is unchanged by the new loader (golden, computed before);
- expansion in the snapshot: ids `<id>__<item id>`, `item: {param, id}`, item values in fields,
  units, thresholds and names; ids stable when the items are reordered; per-item kind checks;
  `source_template` stays the file's; a list longer than the setting → the message names it;
- `perf_counter` `counters: [{counter, field}]`; ten expanded counter queries of one object →
  one WS-Man `Enumerate` (the simulator's request count); expanded sensors carry
  `config.item = {param, id}`;
- companion widget references checked by the registry."""

# ruff: noqa: E501  (tables read best one case per line)
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

from netmon.infra import kinds
from netmon.infra.bindings import resolve
from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from netmon.templates import registry, schema2
from tests.schema2_cases import error_of, load

# computed at 3b12301 (before S3-11) — the new keys change no existing digest
GOLDEN_DIGESTS = {
    # S2-15: version 2, volumes + junction_path (a template change, not the loader's);
    # before: c30c32afbc7c988d0ac3a5611445a60c886c987442df146ccef2298caea193c1
    # owner round § 5: `applies_to` [service, storage] (a template change, no version bump: only
    # the bind preview reads applies_to, from the registry); before:
    # 45006b29cefee9172f0e77d78d261593e8e21516ffbfd46aec073f67231c37f2
    # owner's 9.12.1P5 round: version 3, takeover_check variants (>=9.14.1 takeover_check,
    # >=9.6 ha.takeover.state with `map`) (a template change); before:
    # 0940af3d88b2219d520b1a5cfb3d5d6279e26155c100727c41baeb3cb1c2991a
    # owner's 9.12.1P5 round: version 4, a cluster-scoped LIF (no svm) is labelled by its name
    # (lifs `full_name` format alternatives) (a template change); before:
    # da600ce0c0f0bbebbb8222125597c3a9ddeda00960c9e15ea5b42220e88c4903
    "netapp_ontap": "477524b2724158e667ed0eaf549c387d6ea4321ecb871896ec74b2b7d8f8ed5e",
    "vmware_esxi_host": "88f7c2c3d5df6870b8d365c3708a663e91d07e8f269a0be030e2d3d571d33461",
    # S2-15: version 3, datastores nas_host / nas_path / naa, backed_by views (a template
    # change); before: 8b602468f30c8a253b4e44f5935ffaaae79768a9e81565671d001dd7758de33f
    "vmware_vcenter": "c7db3fa3a1c43ce6c660825c39f2f1e55873011b807c52dad87c4265ab5cedf8",
    # S3-04 follow-up: the template itself declares `events.source` now (a template change,
    # not the loader's); before: f4345fd283913634879ed16d4b935123461e607f1e6901c70d216d1ee91150e8
    # S4-04: version 2 with the cluster_probe query and `facts` (a template change);
    # before: 22fb432ff27784c028ab5091334eff504912328931350f6c3c5d0e1414b459f6
    # [win-preview] finding 1: version 3, cpu / memory_perf timeout_s 30 → 60 (the WMI perf
    # provider's cold start; a template change); before:
    # f8a503ab9707e24b619f4ab6a75893577f1bfc81382610491ff595daae3d4f94
    # [win-preview] finding 4 (still version 3, unreleased): param include_volumes_without_letter,
    # the volumes set's gated exclude rule and label_alt (a template change); before:
    # 6e78be8cf165768751b0c2515499255bf5477b9282275ae47651f31c16261c58
    "windows_server": "42eb67bc287ed82c7db6a8d2e82b36c392eb9432aab32597f1687418bda1c74d",
    # owner's DAG preview (real 3-node cluster, read-only account): version 2 — resources read
    # CoreResource (not IsCoreResource), the quorum sensor reads MSCluster_Node (MSCluster_Cluster is
    # denied to read-only access; no sensor reads it), cluster_service_stopped gains `visible`
    # (a template change); before: 7acd0930e12c45e6e686fd30ff0d1c9e4065a87a53b41f44467fc4277b9f8460
    # owner's cluster recheck: version 3 — the views name the MSCluster_* enumerations (column
    # `map`) and show NodeHighestVersion as major.minor (`format: packed_version`) (a template
    # change); before (v2): 01e0d47a376ab96026cad439007219e2d050e47d97401b5e5b54ea549b9cf8df
    # (still version 3, unreleased) finding 3: the roles view shows the role's State, not the
    # sensor status that core groups lack; before:
    # d388a9407d896564b64d2e49b85bf0bd6ee0848177a5f31783f433086d54cb82
    # (still version 3) finding 4: param include_internal_roles (off) and the roles set's gated
    # exclude of GroupType 124; before:
    # 78a72bfffeb64cfb1d64b0116b9fc75d36192e45623b4e6c5fca169ff60528aa
    # (still version 3) finding 5: the networks query, set and view gain Address / AddressMask;
    # before: ee482085d488fcbc9b9b3f09c80b2b9037d42cbef1a12502e142f24f3a46aae3
    "windows_failover_cluster": "8adaeca6aff785797e9884ca44e89a9fff8709e5e6b93e6af502a76aff49e55f",
}

COUNTERS = {
    "key": "counters", "type": "object_list", "item_key": "id", "label": "Counters",
    "fields": [
        {"key": "id", "type": "string", "label": "Id"},
        {"key": "provider", "type": "string", "label": "Provider", "required": True},
        {"key": "object", "type": "string", "label": "Object", "required": True},
        {"key": "counter", "type": "string", "label": "Counter", "required": True},
        {"key": "instances", "type": "string", "label": "Instances", "default": "total"},
        {"key": "unit", "type": "string", "label": "Unit", "default": ""},
        {"key": "warning", "type": "number", "label": "Warning"},
        {"key": "label", "type": "string", "label": "Label", "default": ""},
    ],
}  # fmt: skip
LOGS = {
    "key": "logs", "type": "object_list", "item_key": "id", "label": "Logs",
    "fields": [
        {"key": "id", "type": "string", "label": "Id"},
        {"key": "log", "type": "string", "label": "Log", "required": True},
        {"key": "sources", "type": "string_list", "label": "Sources", "default": []},
    ],
}  # fmt: skip


def _t(**over: Any) -> dict[str, Any]:
    t: dict[str, Any] = {
        "schema": 2, "id": "qa_items", "name": "QA items", "priority": 1, "match": [],
        "requires": {"source": "winrm", "feature": "infra_servers"},
        "event_logs": ["any_classic"],
        "params": [copy.deepcopy(COUNTERS), copy.deepcopy(LOGS)],
        "queries": [
            {"id": "os", "kind": "wmi_class", "interval_s": 60, "class": "Win32_OperatingSystem", "properties": ["Version"]},
            {"id": "counter", "for_each": "counters", "kind": "perf_counter", "interval_s": 60,
             "provider": {"item": "provider"}, "object": {"item": "object"},
             "counters": [{"counter": {"item": "counter"}, "field": "value"}], "instances": {"item": "instances"}},
            {"id": "log", "for_each": "logs", "kind": "event_log", "interval_s": 300, "log": {"item": "log"},
             "sources": {"item": "sources"}},
        ],
        "sensors": [
            {"id": "counter", "for_each": "counters", "name": "Counter {item.counter}", "query": "counter",
             "channels": [{"key": "value", "name": "{item.label}", "compute": {"op": "first", "field": "value"},
                           "unit": {"item": "unit"}, "warning_max": {"item": "warning"}}]},
        ],
    }  # fmt: skip
    t.update(over)
    return t


def _err(data: dict[str, Any]) -> tuple[str, str]:
    return error_of(data, "user")


# ------------------------------------------------------------------ loader messages
def _with(path: list[Any], value: Any, base: dict[str, Any] | None = None) -> dict[str, Any]:
    d = copy.deepcopy(base or _t())
    cur: Any = d
    for k in path[:-1]:
        cur = cur[k]
    if value is _DEL:
        del cur[path[-1]]
    else:
        cur[path[-1]] = value
    return d


_DEL = object()

MESSAGES = [
    (["params", 0, "item_key"], "nope", "params[0].item_key", "unknown field: nope"),
    (
        ["params", 0, "item_key"],
        "warning",
        "params[0].item_key",
        "invalid value: item_key warning must be a string field",
    ),
    (
        ["params", 0, "fields"],
        [],
        "params[0].fields",
        "invalid value: must be a list of 1-12 fields",
    ),
    (
        ["params", 0, "fields", 1, "type"],
        "object_list",
        "params[0].fields[1].type",
        "invalid value: object_list fields cannot nest",
    ),
    (
        ["params", 0, "fields", 1, "type"],
        "map",
        "params[0].fields[1].type",
        "invalid value: must be one of string, integer, number, boolean, enum, string_list",
    ),
    (["params", 0, "fields", 1, "key"], "id", "params[0].fields[1].key", "duplicate key: id"),
    (
        ["params", 0, "max_len"],
        5,
        "params[0].max_len",
        "invalid value: max_len applies only to string / string_list",
    ),
    (["params", 1, "item_key"], _DEL, "params[1].item_key", "unknown field: None"),
    (["queries", 1, "for_each"], "nope", "queries[1].for_each", "unknown object_list param: nope"),
    (
        ["queries", 1, "provider"],
        {"item": "nope"},
        "queries[1].provider",
        "unknown item field: nope",
    ),
    (
        ["queries", 1, "provider"],
        {"item": "warning"},
        "queries[1].provider",
        "item field warning is a number, a string is required here",
    ),
    (
        ["queries", 0, "class"],
        {"item": "provider"},
        "queries[0].class",
        "invalid value: {item} is only allowed in a for_each entry",
    ),
    (
        ["sensors", 0, "for_each"],
        "logs",
        "sensors[0].query",
        "for_each sensor counter reads query counter of another list",
    ),
    (
        ["sensors", 0, "for_each"],
        _DEL,
        "sensors[0].query",
        "sensor counter reads query counter of another list",
    ),
    (
        ["sensors", 0, "channels", 0, "warning_max"],
        {"item": "unit"},
        "sensors[0].channels[0].warning_max",
        "item field unit is a string, an integer or a number is required here",
    ),
    (
        ["sensors", 0, "channels", 0, "unit"],
        {"item": "warning"},
        "sensors[0].channels[0].unit",
        "item field warning is a number, a string is required here",
    ),
    (
        ["sensors", 0, "name"],
        "Counter {item.nope}",
        "sensors[0].name.en",
        "unknown item field: nope",
    ),
    (["event_logs"], ["Security"], "event_logs[0]", "the Security log is never read"),
]


@pytest.mark.parametrize(("path", "value", "where", "message"), MESSAGES)
def test_loader_messages(path: list[Any], value: Any, where: str, message: str) -> None:
    assert _err(_with(path, value)) == (where, message)


def test_more_loader_messages() -> None:
    # a for_each entry that uses no item field
    d = _t()
    d["queries"][1] = {"id": "counter", "for_each": "counters", "kind": "perf_counter", "interval_s": 60,
                       "provider": "PerfOS", "object": "Processor", "counters": ["PercentProcessorTime"]}  # fmt: skip
    d["sensors"] = []
    assert _err(d) == ("queries[1].for_each", "for_each without an item reference")
    d = _t()
    d["sensors"][0]["name"] = "Counter"
    d["sensors"][0]["channels"][0] = {"key": "value", "compute": {"op": "first", "field": "value"}}
    assert _err(d) == ("sensors[0].for_each", "for_each without an item reference")
    # ids of a for_each entry are kept free
    d = _t()
    d["queries"].append(
        {
            "id": "counter__x",
            "kind": "wmi_class",
            "interval_s": 60,
            "class": "Win32_Service",
            "properties": ["Name"],
        }
    )
    assert _err(d) == (
        "queries[3].id",
        "invalid value: counter__x collides with the ids of for_each counter",
    )
    # [infra-S7] a set may read a for_each query (the union of the copies, rows gain `item`);
    # the version probe still cannot
    d = _t(
        instance_sets=[
            {
                "id": "cs",
                "name": "C",
                "query": "counter",
                "key": "Name",
                "label": "Name",
                "attributes": [],
                "max": 5,
                "missing_policy": "warning",
            }
        ]
    )
    cs = load(d, "user")["instance_sets"][0]
    assert cs["for_each"] == "counters" and cs["query"] == "counter"
    d["instance_sets"][0]["key"] = ["item", "Name"]
    assert load(d, "user")["instance_sets"][0]["key"] == ["item", "Name"]
    d = _t(version_probe={"query": "counter", "field": "Name", "parse": "dotted"})
    assert _err(d) == (
        "version_probe.query",
        "version_probe.query must be a query of this template",
    )
    # an event log outside the declared ones; any_classic lets every classic log but Security in
    d = _t(event_logs=["DNS Server"])
    d["queries"].append({"id": "sec", "kind": "event_log", "interval_s": 300, "log": "Security"})
    assert _err(d) == ("queries[3].log", "the Security log is never read")
    d = _t(event_logs=["DNS Server"])
    d["queries"].append(
        {"id": "ds", "kind": "event_log", "interval_s": 300, "log": "Directory Service"}
    )
    assert _err(d) == (
        "queries[3].log",
        "event log Directory Service is not declared in event_logs",
    )
    d["event_logs"] = ["any_classic"]
    assert load(d, "user")["event_logs"] == ["any_classic"]
    # events.source (0cb673a)
    d = _t()
    d["queries"][2]["events"] = {"time": "time", "level": "type", "level_map": {"error": "critical"}, "name": "event_id",
                                 "text": "message", "source": "nope"}  # fmt: skip
    assert _err(d) == (
        "queries[2].events.source",
        "unknown field: nope (not in the query's fields)",
    )
    d["queries"][2]["events"]["source"] = "source"
    assert (
        next(q for q in load(d, "user")["queries"] if q["id"] == "log")["events"]["source"]
        == "source"
    )


def test_normalised_form() -> None:
    t = load(_t(), "user")
    p = t["params"][0]
    assert (p["type"], p["item_key"], p["max_items"], p["default"]) == (
        "object_list",
        "id",
        None,
        [],
    )
    assert next(f for f in p["fields"] if f["key"] == "id")["required"] is True
    q = next(x for x in t["queries"] if x["id"] == "counter")
    assert q["for_each"] == "counters" and q["fields"]["provider"] == {"item": "provider"}
    assert q["fields"]["counters"] == [{"counter": {"item": "counter"}, "field": "value"}]
    assert q["row_fields"] == ["Name", "value"]
    s = t["sensors"][0]
    assert s["for_each"] == "counters" and s["channels"][0]["unit"] == {"item": "unit"}
    assert s["channels"][0]["warning_max"] == {"item": "warning"}


def test_shipped_digests_unchanged() -> None:
    reg = registry.build(registry.BUILTIN_DIR, None)
    got = {
        t["id"]: schema2.template_digest(t)
        for t in reg.service_templates
        if t["id"] in GOLDEN_DIGESTS
    }
    assert got == GOLDEN_DIGESTS


# ------------------------------------------------------------------ params and expansion
ITEMS = [
    {"id": "cpu", "provider": "PerfOS", "object": "Processor", "counter": "PercentProcessorTime", "unit": "%", "warning": 80, "label": "CPU"},
    {"id": "idle", "provider": "PerfOS", "object": "Processor", "counter": "PercentIdleTime"},
]  # fmt: skip


@pytest.mark.parametrize(
    ("value", "cap", "loc", "message"),
    [
        ([{**ITEMS[0], "id": "Bad"}], None, ["body", "params", "counters", 0, "id"], "invalid value: an item id must match ^[a-z][a-z0-9_]{0,23}$"),
        ([ITEMS[0], ITEMS[0]], None, ["body", "params", "counters", 1, "id"], "duplicate item id: cpu"),
        ([{"id": "x", "provider": "P", "object": "O"}], None, ["body", "params", "counters", 0, "counter"], "a value is required"),
        ([{**ITEMS[0], "warning": "high"}], None, ["body", "params", "counters", 0, "warning"], "invalid value: must be a number"),
        ([{**ITEMS[0], "extra": 1}], None, ["body", "params", "counters", 0, "extra"], "unknown field: extra"),
        ([ITEMS[0], ITEMS[1], {**ITEMS[1], "id": "c"}], 2, ["body", "params", "counters"], "at most 2 items (setting infra_param_list_max_items)"),
        ("cpu", None, ["body", "params", "counters"], "must be a list of items"),
    ],
)  # fmt: skip
def test_item_validation(value: Any, cap: int | None, loc: list[Any], message: str) -> None:
    t = load(_t(), "user")
    with pytest.raises(resolve.ParamError) as e:
        resolve.validate_params(t, {"counters": value}, list_max_items=cap)
    assert (e.value.loc, e.value.message) == (loc, message)


def test_the_file_max_items_and_the_setting() -> None:
    d = _t()
    d["params"][0]["max_items"] = 1
    t = load(d, "user")
    with pytest.raises(resolve.ParamError) as e:
        resolve.validate_params(t, {"counters": ITEMS}, list_max_items=64)
    assert e.value.message == "at most 1 items"


def test_expansion() -> None:
    t = load(_t(), "user")
    params = resolve.validate_params(
        t, {"counters": ITEMS, "logs": [{"id": "dns", "log": "DNS Server"}]}
    )
    snap = resolve.resolve(t, params)
    assert [q["id"] for q in snap["queries"]] == ["os", "counter__cpu", "counter__idle", "log__dns"]
    q = snap["queries"][1]
    assert q["item"] == {"param": "counters", "id": "cpu"} and "for_each" not in q
    assert q["fields"] == {"provider": "PerfOS", "object": "Processor", "counters": [{"counter": "PercentProcessorTime", "field": "value"}],
                           "instances": "total", "raw": False}  # fmt: skip
    assert snap["queries"][3]["fields"]["log"] == "DNS Server"
    s = {x["id"]: x for x in snap["sensors"]}
    assert set(s) == {"counter__cpu", "counter__idle"}
    assert s["counter__cpu"]["query"] == "counter__cpu" and s["counter__cpu"]["item"] == {
        "param": "counters",
        "id": "cpu",
    }
    assert s["counter__cpu"]["name"] == {
        "en": "Counter PercentProcessorTime",
        "he": "Counter PercentProcessorTime",
    }
    ch = s["counter__cpu"]["channels"][0]
    assert (ch["unit"], ch["warning_max"], ch["name"]) == ("%", 80, {"en": "CPU", "he": "CPU"})
    assert (
        s["counter__idle"]["channels"][0]["unit"],
        s["counter__idle"]["channels"][0]["warning_max"],
    ) == ("", None)
    # the source template stays the file's (a params change re-resolves from it)
    assert [x["id"] for x in snap["source_template"]["queries"]] == ["os", "counter", "log"]
    # stable ids: the same items in another order give the same copies
    again = resolve.resolve(
        t,
        resolve.validate_params(
            t, {"counters": ITEMS[::-1], "logs": [{"id": "dns", "log": "DNS Server"}]}
        ),
    )
    assert {x["id"]: x for x in again["queries"]} == {x["id"]: x for x in snap["queries"]}
    assert {x["id"]: x for x in again["sensors"]} == s
    # no items: no copies
    empty = resolve.resolve(t, resolve.validate_params(t, {}))
    assert [q["id"] for q in empty["queries"]] == ["os"] and empty["sensors"] == []


def test_per_item_kind_checks() -> None:
    t = load(_t(), "user")
    params = resolve.validate_params(
        t,
        {
            "counters": [{**ITEMS[0], "provider": "Perf OS"}],
            "logs": [{"id": "sec", "log": "Security"}],
        },
    )
    res = resolve.item_results(t, params)
    assert [(r["query"], r["ok"]) for r in res] == [("counter__cpu", False), ("log__sec", False)]
    assert res[0]["message"] == "invalid class name: Perf OS"
    assert res[1]["message"] == "the Security log is never read"
    with pytest.raises(resolve.ParamError) as e:
        resolve.resolve(t, params)
    assert e.value.loc == ["body", "params", "counters", 0]
    assert e.value.message == "counter__cpu: invalid class name: Perf OS"


def test_config_item_on_expanded_sensors() -> None:
    from types import SimpleNamespace

    from netmon.infra.bindings import service

    t = load(_t(), "user")
    snap = resolve.resolve(t, resolve.validate_params(t, {"counters": ITEMS}))
    b = SimpleNamespace(id=7, device_id=3)
    sensors = service.build_binding_sensors(b, snap, "en", True)  # type: ignore[arg-type]
    items = sorted((s.config.get("item") or {}).get("id", "") for s in sensors)
    assert items == ["cpu", "idle"]
    assert all(s.config["item"]["param"] == "counters" for s in sensors)


# ------------------------------------------------------------------ perf_counter
def test_counter_pairs_and_messages() -> None:
    v = kinds.validate_query_fields("perf_counter", {"provider": "PerfOS", "object": "Processor",
                                                     "counters": [{"counter": "PercentProcessorTime", "field": "value"}]}, "q")  # fmt: skip
    assert v.row_fields == ("Name", "value")
    for fields, msg in (
        ({"counters": [{"counter": "A"}]}, "missing key: field"),
        (
            {"counters": [{"counter": "A", "field": "v"}, {"counter": "B", "field": "v"}]},
            "duplicate field: v",
        ),
        (
            {"counters": [{"counter": "CommandLine", "field": "v"}]},
            "property CommandLine is on the deny-list",
        ),
    ):
        with pytest.raises(kinds.KindFieldError, match=msg):
            kinds.validate_query_fields(
                "perf_counter", {"provider": "PerfOS", "object": "Processor", **fields}, "q"
            )


async def test_ten_counters_of_one_object_are_one_enumerate(winrm_sim: Any) -> None:
    from netmon.infra.winrm.session import WinrmSession

    t = load(_t(), "user")
    items = [{"id": f"c{i}", "provider": "PerfOS", "object": "Processor",
              "counter": "PercentProcessorTime" if i % 2 else "PercentIdleTime"} for i in range(10)]  # fmt: skip
    snap = resolve.resolve(t, resolve.validate_params(t, {"counters": items}))
    queries = [
        ResolvedQuery(1, q["id"], q["kind"], q["fields"], timeout_s=20)
        for q in snap["queries"]
        if q["id"].startswith("counter__")
    ]
    assert len(queries) == 10
    s = WinrmSession()
    secret = {"auth": "basic", "username": winrm_sim.username(), "password": winrm_sim.password,
              "port": urlsplit(winrm_sim.https_url).port, "ca_pem": winrm_sim.ca_pem}  # fmt: skip
    await s.open(DeviceRef(1, "srv", winrm_sim.host), secret)
    winrm_sim.clear_log()
    try:
        ctx = ExecCtx()
        await s.prepare_job(queries, ctx)
        results = [await kinds.get("perf_counter").execute(s, q, ctx) for q in queries]  # type: ignore[union-attr]
    finally:
        await s.close()
    assert all(r.status == "ok" for r in results), [r.message for r in results]
    assert all(r.rows and set(r.rows[0]) == {"Name", "value"} for r in results)
    assert [e["op"] for e in winrm_sim.log() if e.get("op") in ("enumerate", "pull")].count(
        "enumerate"
    ) == 1


# ------------------------------------------------------------------ companions
def _companion_files(tmp: Path, widget_sensor: str = "processes") -> Path:
    lib = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library" / "microsoft"
    app = yaml.safe_load((lib / "windows_app_generic.yaml").read_text(encoding="utf-8"))
    helper = {
        "schema": 2, "id": "qa_helper", "version": 1, "name": "QA helper", "priority": 0, "match": [],
        "requires": {"source": "winrm", "feature": "infra_servers"},
        "queries": [{"id": "os", "kind": "wmi_class", "interval_s": 60, "class": "Win32_OperatingSystem", "properties": ["Version"]}],
        "sensors": [{"id": "os", "name": "OS", "query": "os", "channels": [{"key": "n", "compute": {"op": "count"}}]}],
    }  # fmt: skip
    app["id"] = "qa_app"
    app["dashboards"][0]["companions"] = ["qa_helper", "http_paths"]
    app["dashboards"][0]["variables"][0]["filter"] = {"template": "qa_app"}
    for w in app["dashboards"][0]["widgets"]:
        body = next(iter(w["bind"].values()))
        if body.get("template") == "windows_app_generic":
            body["template"] = "qa_app"
    w = copy.deepcopy(app["dashboards"][0]["widgets"][1])
    w["id"] = "helper"
    w["y"] = 30
    w["bind"] = {
        "template_sensor": {
            "template": "qa_helper",
            "sensor": widget_sensor,
            "channel": None,
            "scope": {"var": "app"},
        }
    }
    app["dashboards"][0]["widgets"].append(w)
    app["dashboards"][0]["mobile"]["order"].append("helper")
    d = tmp / "user"
    d.mkdir(parents=True)
    (d / "qa_app.yaml").write_text(yaml.safe_dump(app, allow_unicode=True), encoding="utf-8")
    (d / "qa_helper.yaml").write_text(yaml.safe_dump(helper), encoding="utf-8")
    return d


def test_companion_references_are_checked(tmp_path: Path) -> None:
    reg = registry.build(registry.BUILTIN_DIR, _companion_files(tmp_path / "a", "os"))
    assert "qa_app" in reg.service_by_id, reg.errors
    assert reg.service_by_id["qa_app"]["dashboards"][0]["companions"] == ["qa_helper", "http_paths"]
    reg = registry.build(registry.BUILTIN_DIR, _companion_files(tmp_path / "b", "nope"))
    assert "qa_app" not in reg.service_by_id
    err = next(e for e in reg.errors if e["template_id"] == "qa_app")
    assert err["message"] == "unknown sensor: nope (template qa_helper)"
    # a companion that is not a template
    d = _t()
    d["dashboards"] = [{"id": "dx", "title": "X", "companions": ["qa_items"], "widgets": []}]
    assert _err(d) == (
        "dashboards[0].companions[0]",
        "invalid value: a template is not its own companion",
    )


def _dash(
    wtype: str,
    sensor: str = "counter",
    options: dict[str, Any] | None = None,
    scope: Any = None,
    var_type: str = "binding",
) -> dict[str, Any]:
    d = _t()
    d["sensors"].append(
        {
            "id": "os",
            "name": "OS",
            "query": "os",
            "channels": [{"key": "n", "compute": {"op": "count"}}],
        }
    )
    var = {"key": "b", "type": var_type, "label": "B", "default": None}
    if var_type == "binding":
        var["filter"] = {"template": "qa_items"}
    d["dashboards"] = [{"id": "dx", "title": "X", "widgets": [
        {"id": "w1", "type": wtype, "x": 0, "y": 0, "w": 3, "h": 3, "title": None, "options": options or {},
         "bind": {"template_sensor": {"template": "qa_items", "sensor": sensor, "channel": None, "scope": scope or {"var": "b"}}}}],
        "variables": [var], "mobile": {"order": ["w1"], "heights": {}}}]  # fmt: skip
    return d


W = "dashboards[0].widgets[0]"
NEEDS_LIST = "dashboard widget w1: a for_each sensor needs a list widget or value with aggregate"


@pytest.mark.parametrize(
    ("d", "where", "message"),
    [
        (_dash("value"), f"{W}.bind.template_sensor.sensor", NEEDS_LIST),
        (_dash("gauge"), f"{W}.bind.template_sensor.sensor", NEEDS_LIST),
        (_dash("gauge", options={"aggregate": "sum"}), f"{W}.bind.template_sensor.sensor", NEEDS_LIST),
        (_dash("value", options={"aggregate": "avg"}), f"{W}.options.aggregate", "invalid value: must be one of sum, max, min, count_not_up"),
        (_dash("value", "os", {"aggregate": "sum"}), f"{W}.options.aggregate", "aggregate needs a for_each sensor"),
        (_dash("status_list", options={"copy_order": "name"}), f"{W}.options.copy_order", "must be one of: item, status"),
        (_dash("status_grid", scope={"device_of": "nope"}), f"{W}.bind.template_sensor.scope.device_of", "not a variable of this dashboard"),
        (_dash("status_grid", scope={"device_of": "b"}, var_type="device"), f"{W}.bind.template_sensor.scope.device_of", "a binding variable is needed"),
    ],
    ids=["value-no-aggregate", "gauge", "gauge-aggregate", "aggregate-bad", "aggregate-not-for-each", "copy-order-bad", "device-of-unknown", "device-of-not-binding"],
)  # fmt: skip
def test_for_each_widget_messages(d: dict[str, Any], where: str, message: str) -> None:
    got = _err(d)
    assert got[0] == where and message in got[1], got


@pytest.mark.parametrize("wtype", ["status_grid", "status_list", "table", "chart"])
def test_for_each_list_widgets_load(wtype: str) -> None:
    t = load(
        _dash(
            wtype, options={"copy_order": "status"} if wtype != "chart" else {"copy_order": "item"}
        ),
        "user",
    )
    w = t["dashboards"][0]["widgets"][0]
    assert w["bind"]["template_sensor"]["sensor"] == "counter"
    assert w["options"]["copy_order"] in ("item", "status")
    if wtype == "chart":
        assert w["options"]["order"] == "desc"  # chart's own order untouched
    plain = load(_dash(wtype), "user")["dashboards"][0]["widgets"][0]["options"]
    assert "copy_order" not in plain and "aggregate" not in plain  # only when given


def test_value_with_aggregate_and_device_of() -> None:
    t = load(_dash("value", options={"aggregate": "count_not_up"}), "user")
    assert t["dashboards"][0]["widgets"][0]["options"]["aggregate"] == "count_not_up"
    t = load(_dash("status_grid", scope={"device_of": "b"}), "user")
    assert t["dashboards"][0]["widgets"][0]["bind"]["template_sensor"]["scope"] == {
        "device_of": "b"
    }


def test_d1_copy_options_only_with_a_template_sensor() -> None:
    from netmon.dashboards import definition

    ctx = definition.Context(infra_bindings=True)
    doc = {"schema": definition.SCHEMA, "variables": [], "widgets": [
        {"id": "w1", "type": "status_list", "x": 0, "y": 0, "w": 3, "h": 3, "title": None,
         "bind": {"selector": {"of": "sensors"}}, "options": {"copy_order": "item"}}]}  # fmt: skip
    with pytest.raises(definition.DefinitionInvalid) as e:
        definition.validate(doc, ctx)
    assert e.value.issues[0].loc[-1] == "copy_order"
    doc["widgets"][0]["options"] = {}
    assert "copy_order" not in definition.validate(doc, ctx)["widgets"][0]["options"]
    off = definition.Context(infra_bindings=False)
    doc["widgets"][0]["bind"] = {"selector": {"of": "sensors", "scope": {"device_of": "b"}}}
    with pytest.raises(definition.DefinitionInvalid):
        definition.validate(doc, off)


# ------------------------------------------------------------------ http_get additions
def test_http_get_contains_and_expect_status() -> None:
    from netmon.infra.kinds import http_get

    base = {"path": "/health", "extract": [{"field": "k", "contains": "OK"}]}
    v = kinds.validate_query_fields("http_get", base, "q")
    assert v.fields["extract"] == [{"field": "k", "contains": "OK"}] and v.fields[
        "expect_status"
    ] == [200]
    assert http_get._row(None, "all OK here", v.fields["extract"], 100) == {"k": 1}
    assert http_get._row(None, "nothing", v.fields["extract"], 100) == {"k": 0}
    assert http_get._row(None, "x", [{"field": "k", "contains": ""}], 100) == {"k": None}
    v = kinds.validate_query_fields("http_get", {**base, "expect_status": {"param": "st"},
                                                 "extract": [{"field": "k", "contains": {"param": "kw"}}]}, "q")  # fmt: skip
    assert v.fields["expect_status"] == {"param": "st"}
    # [infra-S7] S7-01: an integer param (one status, as before) or a string_list item field
    # (`{item: f}`, a list of status codes); a param of any other type is still refused
    assert ("expect_status", "st", ("integer", "string_list")) in v.param_fields
    assert ("extract[0].contains", "kw", ("string",)) in v.param_fields
    # substituted values (an optional item left empty → None)
    for given, want in ((302, [302]), (None, [200]), ([200, 204], [200, 204])):
        f = {**base, "expect_status": given, "extract": [{"field": "k", "contains": None}]}
        v = kinds.validate_query_fields("http_get", f, "q")
        assert v.fields["expect_status"] == want and v.fields["extract"][0]["contains"] == ""
    with pytest.raises(
        kinds.KindFieldError, match="exactly one of json_pointer, regex, contains and header"
    ):
        kinds.validate_query_fields(
            "http_get", {**base, "extract": [{"field": "k", "contains": "a", "regex": "a"}]}, "q"
        )


def test_perf_counter_one_instance_name() -> None:
    v = kinds.validate_query_fields("perf_counter", {"provider": "PerfProc", "object": "Process", "counters": ["IDProcess"], "instances": "sqlservr"}, "q")  # fmt: skip
    assert v.fields["instances"] == ["sqlservr"]


# ------------------------------------------------------------------ shipped: http_paths, windows_app_generic
def _shipped(tid: str) -> dict[str, Any]:
    reg = registry.build(registry.BUILTIN_DIR, None)
    assert not [e for e in reg.errors if e["template_id"] == tid]
    return reg.service_by_id[tid]


def test_http_paths() -> None:
    t = _shipped("http_paths")
    assert t["requires"] == {"source": "http", "feature": "infra_servers"}
    params = resolve.validate_params(t, {"paths": [{"id": "health", "path": "/health", "keyword": "OK"},
                                                   {"id": "login", "path": "/app/login?x=1", "port": 8443, "expect_status": 302}]})  # fmt: skip
    snap = resolve.resolve(t, params)
    q = {x["id"]: x["fields"] for x in snap["queries"]}
    assert q["path__health"]["port"] is None and q["path__health"]["expect_status"] == 200
    assert q["path__health"]["extract"] == [{"field": "keyword", "contains": "OK"}]
    assert (
        q["path__login"]["port"],
        q["path__login"]["path"],
        q["path__login"]["expect_status"],
    ) == (8443, "/app/login?x=1", 302)
    assert [s["item"] for s in snap["sensors"]] == [
        {"param": "paths", "id": "health"},
        {"param": "paths", "id": "login"},
    ]
    for bad, msg in (("//evil.example", "invalid value: the path must start with a single /"),
                     ("/a b", "invalid value: the path contains characters not allowed in a URL")):  # fmt: skip
        with pytest.raises(resolve.ParamError) as e:
            resolve.resolve(t, resolve.validate_params(t, {"paths": [{"id": "x", "path": bad}]}))
        assert (e.value.loc, e.value.message) == (["body", "params", "paths", 0], f"path__x: {msg}")


def test_windows_app_generic_full() -> None:
    t = _shipped("windows_app_generic")
    assert t["event_logs"] == ["any_classic"] and t["dashboards"][0]["companions"] == ["http_paths"]
    assert {p["key"]: p["type"] for p in t["params"]}["counters"] == "object_list"
    # the default reads the Application log, as the S3-05 form did
    snap = resolve.resolve(t, resolve.validate_params(t, {}))
    assert [q["id"] for q in snap["queries"]] == [
        "os",
        "services",
        "processes",
        "eventlog__application",
    ]
    params = resolve.validate_params(t, {
        "counters": [{"id": "cpu", "label": "CPU", "provider": "PerfProc", "object": "Process", "counter": "PercentProcessorTime",
                      "instances": "sqlservr", "unit": "%", "warning_max": 80}],
        "event_logs": [{"id": "dns", "log": "DNS Server", "types": ["error"]}]})  # fmt: skip
    snap = resolve.resolve(t, params)
    s = {x["id"]: x for x in snap["sensors"]}
    ch = s["counter__cpu"]["channels"][0]
    assert (ch["unit"], ch["warning_max"], ch["down_max"], ch["name"]["en"]) == (
        "%",
        80,
        None,
        "PercentProcessorTime",
    )
    assert s["eventlog__dns"]["item"] == {"param": "event_logs", "id": "dns"}
    q = next(x for x in snap["queries"] if x["id"] == "eventlog__dns")["variants"][0]["fields"]
    assert (q["log"], q["types"]) == ("DNS Server", ["error"])
    res = resolve.item_results(
        t, resolve.validate_params(t, {"event_logs": [{"id": "sec", "log": "Security"}]})
    )
    assert res == [{"param": "event_logs", "id": "sec", "index": 0, "query": "eventlog__sec", "ok": False,
                    "message": "the Security log is never read", "note": None}]  # fmt: skip


# ------------------------------------------------------------------ http_paths `scheme` (lead 2026-12-04)
@pytest.mark.parametrize("auth", ["basic", "bearer"])
async def test_plain_http_sends_no_credentials(auth: str) -> None:
    import httpx

    from netmon.infra.kinds import http_get

    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, text="all OK")

    s = http_get.HttpSession()
    s.device = DeviceRef(1, "srv", "192.0.2.10")
    s.authenticated = True
    kw: dict[str, Any] = {"transport": httpx.MockTransport(handler)}
    if auth == "basic":
        kw["auth"] = httpx.BasicAuth("svc", "pw-not-logged")
    else:
        kw["headers"] = {"Authorization": "Bearer tok-not-logged"}
    s.client = httpx.AsyncClient(**kw)
    try:
        # http_auth false (forced by a user-chosen scheme): plain http never carries the
        # credential; a template's own http keeps the F0 behaviour (sent)
        cases: list[dict[str, Any]] = [{"scheme": "http", "http_auth": False}, {"scheme": "https", "http_auth": False}, {"scheme": "http"}]  # fmt: skip
        for extra in cases:
            v = kinds.validate_query_fields("http_get", {**extra, "path": "/health", "extract": [{"field": "k", "contains": "OK"}]}, "q")  # fmt: skip
            res = await http_get.execute(
                s, ResolvedQuery(1, "q", "http_get", v.fields, timeout_s=5), ExecCtx()
            )
            assert res.status == "ok" and res.rows == [{"k": 1}]
    finally:
        await s.client.aclose()
    assert [str(r.url) for r in seen] == ["http://192.0.2.10/health", "https://192.0.2.10/health", "http://192.0.2.10/health"]  # fmt: skip
    assert "authorization" not in seen[0].headers
    assert "authorization" in seen[1].headers and "authorization" in seen[2].headers


async def test_plain_http_401_is_denied_not_auth_failed() -> None:
    import httpx

    from netmon.infra.kinds import http_get

    s = http_get.HttpSession()
    s.device = DeviceRef(1, "srv", "192.0.2.10")
    s.authenticated = True
    s.client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(401)), auth=httpx.BasicAuth("u", "p")
    )
    try:
        v = kinds.validate_query_fields("http_get", {"scheme": "http", "http_auth": False, "path": "/", "extract": [{"field": "k", "contains": "x"}]}, "q")  # fmt: skip
        res = await http_get.execute(
            s, ResolvedQuery(1, "q", "http_get", v.fields, timeout_s=5), ExecCtx()
        )
    finally:
        await s.client.aclose()
    assert (res.status, res.message, s.auth_failed) == ("denied", "HTTP 401", False)


def test_http_paths_scheme_and_note() -> None:
    t = _shipped("http_paths")
    params = resolve.validate_params(
        t, {"paths": [{"id": "a", "path": "/x"}, {"id": "b", "path": "/y", "scheme": "http"}]}
    )
    snap = resolve.resolve(t, params)
    assert [(q["id"], q["fields"]["scheme"], q["fields"]["port"]) for q in snap["queries"]] == [
        ("path__a", "https", None),
        ("path__b", "http", None),
    ]
    assert [r["note"] for r in resolve.item_results(t, params)] == [None, resolve.NOT_ENCRYPTED]
    assert resolve.item_warnings(t, params) == [
        "path__b: not encrypted: plain HTTP (no credentials are sent)"
    ]
    with pytest.raises(resolve.ParamError) as e:
        resolve.validate_params(t, {"paths": [{"id": "b", "path": "/y", "scheme": "ftp"}]})
    assert (e.value.loc, e.value.message) == (
        ["body", "params", "paths", 0, "scheme"],
        "invalid value: must be one of https, http",
    )
    v = kinds.validate_query_fields("http_get", {"scheme": {"param": "s"}, "path": "/", "extract": [{"field": "k", "contains": "x"}]}, "q")  # fmt: skip
    assert (
        v.fields["scheme"] == {"param": "s"}
        and ("scheme", "s", ("enum", "string")) in v.param_fields
    )
    assert v.fields["http_auth"] is False  # a user-chosen scheme: never the credential on http
    plain = {"path": "/", "extract": [{"field": "k", "contains": "x"}]}
    assert "http_auth" not in kinds.validate_query_fields("http_get", plain, "q").fields
    with pytest.raises(kinds.KindFieldError, match="must be true or false"):
        kinds.validate_query_fields("http_get", {**plain, "http_auth": "no"}, "q")
    assert kinds.get("http_get").describe(v.fields) == "{PARAM: S} GET / (k)"  # type: ignore[union-attr]


def test_companion_for_each_widget_rule(tmp_path: Path) -> None:
    d = _companion_files(tmp_path / "c", "os")
    app = yaml.safe_load((d / "qa_app.yaml").read_text(encoding="utf-8"))
    web = next(w for w in app["dashboards"][0]["widgets"] if w["id"] == "web")
    assert web["bind"]["template_sensor"]["template"] == "http_paths"
    web["type"] = "gauge"  # one sensor by nature: refused over the http_paths copies
    (d / "qa_app.yaml").write_text(yaml.safe_dump(app, allow_unicode=True), encoding="utf-8")
    reg = registry.build(registry.BUILTIN_DIR, d)
    err = next(e for e in reg.errors if e["template_id"] == "qa_app")
    k = app["dashboards"][0]["widgets"].index(web)
    assert (err["path"], err["message"]) == (
        f"dashboards[0].widgets[{k}].bind.template_sensor.sensor",
        "dashboard widget web: a for_each sensor needs a list widget or value with aggregate",
    )
