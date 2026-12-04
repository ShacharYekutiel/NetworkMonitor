"""[infra-S4] S4-01 the schema-2 additions for failover clusters (architecture § IT.9.3; data-model
§ [infra-S4] Schema-2 additions): `queries[].each_node` (only in an `applies_to: [service]` +
`winrm` template; rows gain `node`) and `template.members: {query, key, match: name}`; every new
message once; present in the normalised form only when used, so every existing digest is
unchanged."""

# ruff: noqa: E501
from __future__ import annotations

import copy
from typing import Any

import pytest

from netmon.templates import registry, schema2
from tests.schema2_cases import error_of, load
from tests.test_template_object_list import GOLDEN_DIGESTS


def _t(**over: Any) -> dict[str, Any]:
    t: dict[str, Any] = {
        "schema": 2, "id": "qa_cluster", "name": "QA cluster", "priority": 0, "match": [],
        "requires": {"source": "winrm", "feature": "infra_servers"},
        "applies_to": {"infra_kind": ["service"]},
        "members": {"query": "nodes", "key": "Name", "match": "name"},
        "queries": [
            {"id": "nodes", "kind": "wmi_class", "interval_s": 60, "namespace": "root/MSCluster", "class": "MSCluster_Node", "properties": ["Name", "State"]},
            {"id": "svc", "each_node": True, "kind": "service_state", "interval_s": 120, "names": ["ClusSvc"]},
        ],
        "sensors": [
            {"id": "svc", "name": "Cluster service", "query": "svc",
             "channels": [{"key": "stopped", "compute": {"op": "count_where", "where": {"field": "State", "op": "ne", "value": "Running"}}}]},
        ],
    }  # fmt: skip
    t.update(over)
    return t


def _with(path: list[Any], value: Any, base: dict[str, Any] | None = None) -> dict[str, Any]:
    d = copy.deepcopy(base or _t())
    cur: Any = d
    for k in path[:-1]:
        cur = cur[k]
    cur[path[-1]] = value
    return d


def test_normalised_form() -> None:
    t = load(_t(), "user")
    q = {x["id"]: x for x in t["queries"]}
    assert q["svc"]["each_node"] is True and "node" in q["svc"]["row_fields"]
    assert "each_node" not in q["nodes"]
    assert t["members"] == {"query": "nodes", "key": "Name", "match": "name"}
    # `match` defaults to name
    d = _t(members={"query": "nodes", "key": "Name"})
    assert load(d, "user")["members"]["match"] == "name"
    # each_node: false is the same as absent; no members key when not declared
    d = _t()
    del d["members"]
    d["queries"][1]["each_node"] = False
    t = load(d, "user")
    assert "members" not in t and "each_node" not in t["queries"][1]


def test_rows_gain_node_for_sensors_and_events() -> None:
    d = _t()
    d["sensors"][0]["channels"][0]["compute"] = {
        "op": "count_where",
        "where": {"field": "node", "op": "ne", "value": ""},
    }
    assert load(d, "user")["sensors"][0]["channels"][0]["compute"]["where"][0]["field"] == "node"
    d = _t()
    d["queries"].append({"id": "ev", "each_node": True, "kind": "event_log", "interval_s": 300, "log": "System",
                         "sources": ["Microsoft-Windows-FailoverClustering"],
                         "events": {"time": "time", "level": "type", "level_map": {"error": "critical"}, "name": "event_id",
                                    "text": "message", "subject": "node", "source": "source", "prefix": "Cluster"}})  # fmt: skip
    ev = next(q for q in load(d, "user")["queries"] if q["id"] == "ev")
    assert ev["events"]["subject"] == "node" and ev["each_node"] is True


MESSAGES = [
    (_t(applies_to={"infra_kind": ["server"]}), "queries[1].each_node", "each_node needs a cluster template"),
    (_t(applies_to=None), "queries[1].each_node", "each_node needs a cluster template"),
    (_t(applies_to={"infra_kind": ["service", "server"]}), "queries[1].each_node", "each_node needs a cluster template"),
    (_t(requires={"source": "http", "feature": "infra_servers"}), "queries[1].each_node", "each_node needs a cluster template"),
    (_with(["queries", 1, "each_node"], "yes"), "queries[1].each_node", "invalid value: must be true or false"),
    (_with(["members", "query"], "nope"), "members.query", "members.query must be a query of this template"),
    (_with(["members", "query"], "svc"), "members.query", "members needs exactly one row-set query"),
    (_with(["members", "key"], "Nope"), "members.key", "unknown field: Nope (not in the query's fields)"),
    (_with(["members", "match"], "address"), "members.match", "invalid value: must be one of name"),
    (_with(["members"], {"query": "nodes", "key": "Name", "extra": 1}), "members", "unknown key: extra"),
    (_with(["members"], {"key": "Name"}), "members", "missing key: query"),
    (_t(version_probe={"query": "svc", "field": "State", "parse": "dotted"}), "version_probe.query", "version_probe.query must be a query of this template"),
]  # fmt: skip


@pytest.mark.parametrize(
    ("data", "where", "message"), MESSAGES, ids=[f"m{i}" for i in range(len(MESSAGES))]
)
def test_messages(data: dict[str, Any], where: str, message: str) -> None:
    got = error_of(data, "user")
    assert got[0] == where and got[1].startswith(message), got


def test_in_a_variant_each_node_is_unknown() -> None:
    d = _t()
    q = d["queries"][1]
    d["queries"][1] = {
        "id": "svc",
        "interval_s": 120,
        "variants": [
            {
                "when": {"version": ">=6.3"},
                "kind": q["kind"],
                "names": q["names"],
                "each_node": True,
            }
        ],
    }
    assert error_of(d, "user") == ("queries[1].variants[0]", "unknown key: each_node")


def test_shipped_digests_unchanged() -> None:
    reg = registry.build(registry.BUILTIN_DIR, None)
    got = {
        t["id"]: schema2.template_digest(t)
        for t in reg.service_templates
        if t["id"] in GOLDEN_DIGESTS
    }
    assert got == GOLDEN_DIGESTS
    others = [t for t in reg.service_templates if t["id"] != "windows_failover_cluster"]  # S4-03
    assert not any("members" in t or any(q.get("each_node") for q in t["queries"]) for t in others)


def test_node_cursor_id() -> None:
    assert schema2.node_cursor_id("cluster_events", 42) == "cluster_events@42"
    assert len(schema2.node_cursor_id("q" * 32, 2**31 - 1)) <= schema2.NODE_CURSOR_MAX
