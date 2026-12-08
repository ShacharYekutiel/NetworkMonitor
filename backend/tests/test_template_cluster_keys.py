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


# ------------------------------------------------------------------ S4-04 `facts`
def _fact_t(**facts: Any) -> dict[str, Any]:
    d = _t()
    d["facts"] = [{"fact": "cluster_member", "query": "nodes", "op": "rows", **facts}]
    return d


@pytest.mark.parametrize(
    ("data", "where", "message"),
    [
        (_fact_t(fact="owner"), "facts[0].fact", "unknown fact: owner"),
        (_fact_t(query="nope"), "facts[0].query", "unknown query: nope"),
        (_fact_t(query="svc"), "facts[0].query", "a fact reads one query of the binding (not for_each / each_node)"),
        (_fact_t(op="first"), "facts[0].op", "invalid value: must be one of rows"),
        (_with(["facts"], []), "facts", "invalid value"),
        (_with(["facts"], [{"fact": "cluster_member", "query": "nodes", "op": "rows"}] * (schema2.MAX_FACTS + 1)), "facts", f"too many facts (max {schema2.MAX_FACTS})"),
        (_with(["facts"], [{"fact": "cluster_member", "query": "nodes"}]), "facts[0]", "missing key: op"),
    ],
    ids=["unknown-fact", "unknown-query", "each-node", "op", "empty", "too-many", "missing-op"],
)  # fmt: skip
def test_fact_messages(data: dict[str, Any], where: str, message: str) -> None:
    got = error_of(data, "user")
    assert got[0] == where and got[1].startswith(message), got


def test_fact_normalised_only_when_used() -> None:
    assert load(_fact_t(), "user")["facts"] == [
        {"fact": "cluster_member", "query": "nodes", "op": "rows"}
    ]
    assert "facts" not in load(_t(), "user")


@pytest.mark.parametrize(
    ("result", "previous", "want"),
    [
        ({"status": "ok", "rows": [{"Name": "ClusSvc"}]}, {"platform": "3"}, {"platform": "3", "cluster_member": True}),
        ({"status": "ok", "rows": []}, {"cluster_member": True}, {"cluster_member": False}),
        ({"status": "ok", "rows": [{"Name": "ClusSvc"}]}, {"cluster_member": True}, None),  # unchanged
        ({"status": "error", "rows": []}, {"cluster_member": True}, None),  # an error never flips it
        ({"status": "timeout", "rows": []}, {"cluster_member": True}, None),
        ({"status": "denied", "rows": []}, {"cluster_member": True}, None),
        ({"status": "not_present", "rows": []}, None, None),  # absent stays absent
        ({"status": "unsupported_version", "rows": []}, {"cluster_member": True}, None),
        ({"status": "ok", "rows": [], "truncated": True}, {"cluster_member": True}, None),
        (None, {"cluster_member": True}, None),  # the query did not run in this collection
    ],
)  # fmt: skip
def test_facts_from(result: Any, previous: Any, want: Any) -> None:
    from netmon.infra.bindings import facts

    declared = [{"fact": "cluster_member", "query": "cluster_probe", "op": "rows"}]
    results = {} if result is None else {"cluster_probe": result}
    assert facts.facts_from(declared, results, previous) == want
    assert facts.facts_from(None, results, previous) is None
