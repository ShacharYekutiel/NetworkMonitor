"""[infra-S6] S6-04 the schema-2 query keys of option B (architecture § IT.11.11; data-model
§ [infra-S6] Schema-2 additions):

- `requires_opt_in: mgmt_cmdlets` — required on, and only on, `mgmt_cmdlet` queries;
- `for_each_member: true` — only on `mgmt_cmdlet` queries of a `requires.source: ldap` template
  whose catalog entry has a member parameter (`mgmt_cmdlet.member_param`);
- both are query-level keys (never in a variant), kept in the normalised form only when used
  (every existing digest unchanged), and `for_each_member` reaches the resolved query's fields
  (the `psrp` session reads `fields["for_each_member"]`)."""

# ruff: noqa: E501
from __future__ import annotations

import copy
from typing import Any

import pytest

from netmon.infra import kinds
from netmon.infra.bindings import resolve
from netmon.infra.kinds import mgmt_cmdlet
from tests.schema2_cases import error_of, load

NEED = "mgmt_cmdlet queries need requires_opt_in: mgmt_cmdlets"
ONLY = "requires_opt_in is only for mgmt_cmdlet queries"
EACH = "for_each_member is only for mgmt_cmdlet queries of a template with requires.source: ldap"


def _t(**over: Any) -> dict[str, Any]:
    t: dict[str, Any] = {
        "schema": 2, "id": "qa_org", "name": {"en": "QA organisation", "he": "ארגון QA"}, "priority": 0, "match": [],
        "requires": {"source": "ldap", "feature": "infra_applications"},
        "applies_to": {"infra_kind": ["service"]},
        "queries": [
            {"id": "servers", "kind": "ldap_read", "interval_s": 600, "naming_context": "configuration",
             "object_class": "msExchExchangeServer", "attributes": ["name"]},
            {"id": "state", "kind": "mgmt_cmdlet", "interval_s": 300, "ref": "exchange.component_state",
             "requires_opt_in": "mgmt_cmdlets", "for_each_member": True},
        ],
        "instance_sets": [
            {"id": "servers", "name": {"en": "Servers", "he": "שרתים"}, "query": "servers", "key": "name", "label": "name",
             "attributes": [], "max": 10, "missing_policy": "warning"},
            {"id": "state", "name": {"en": "Components", "he": "רכיבים"}, "query": "state", "key": "Component", "label": "Component",
             "attributes": ["State", "server"], "max": 10, "missing_policy": "warning"},
        ],
    }  # fmt: skip
    t.update(over)
    return t


def _q(i: int, **edit: Any) -> dict[str, Any]:
    d = _t()
    for k, v in edit.items():
        if v is None:
            d["queries"][i].pop(k, None)
        else:
            d["queries"][i][k] = v
    return d


def test_normalised_form_and_resolved_fields() -> None:
    t = load(_t(), "shipped")
    q = {x["id"]: x for x in t["queries"]}
    assert q["state"]["requires_opt_in"] == "mgmt_cmdlets" and q["state"]["for_each_member"] is True
    assert q["state"]["source"] == "psrp" and "server" in q["state"]["row_fields"]
    assert "requires_opt_in" not in q["servers"] and "for_each_member" not in q["servers"]
    # the kind's own fields stay {ref, args}; the resolved query carries for_each_member
    assert q["state"]["fields"] == {"ref": "exchange.component_state", "args": {}}
    assert resolve.effective(q["state"], None)["fields"] == {
        "ref": "exchange.component_state", "args": {}, "for_each_member": True,
    }  # fmt: skip
    assert resolve.effective(q["servers"], None)["fields"] == q["servers"]["fields"]
    # for_each_member: false is the same as absent
    t = load(_q(1, for_each_member=False), "shipped")
    assert "for_each_member" not in t["queries"][1]
    assert "for_each_member" not in resolve.effective(t["queries"][1], None)["fields"]


def test_variant_query_and_resolved_variant() -> None:
    d = _q(1, kind=None, ref=None)
    d["queries"][1]["variants"] = [
        {"when": {"version": ">=15.2"}, "kind": "mgmt_cmdlet", "ref": "exchange.queues"},
        {"when": {"version": ">=15.1,<15.2"}, "kind": "mgmt_cmdlet", "ref": "exchange.queues"},
    ]
    d["instance_sets"][1].update(key="Identity", label="Identity", attributes=["Status", "server"])
    t = load(d, "shipped")
    q = t["queries"][1]
    assert q["for_each_member"] is True and q["requires_opt_in"] == "mgmt_cmdlets"
    assert resolve.effective(q, 1)["fields"]["for_each_member"] is True
    assert resolve.effective(q, None) is None
    # never inside a variant
    for key, value in (("requires_opt_in", "mgmt_cmdlets"), ("for_each_member", True)):
        bad = copy.deepcopy(d)
        bad["queries"][1]["variants"][0][key] = value
        assert error_of(bad, "shipped") == ("queries[1].variants[0]", f"unknown key: {key}")


@pytest.mark.parametrize(
    ("data", "path", "message"),
    [
        # required on a mgmt_cmdlet query
        (_q(1, requires_opt_in=None), "queries[1]", NEED),
        # only on mgmt_cmdlet queries
        (_q(0, requires_opt_in="mgmt_cmdlets"), "queries[0].requires_opt_in", ONLY),
        (_q(1, requires_opt_in="cmdlets"), "queries[1].requires_opt_in", "invalid value: must be one of mgmt_cmdlets"),
        (_q(1, for_each_member="yes"), "queries[1].for_each_member", "invalid value: must be true or false"),
        # for_each_member only on mgmt_cmdlet queries
        (_q(0, for_each_member=True), "queries[0].for_each_member", EACH),
        # … whose catalog entry has a member parameter
        (_q(1, ref="exchange.database_status"), "queries[1].for_each_member", "ref exchange.database_status takes no member parameter"),
        (_q(1, ref="exchange.dag_status"), "queries[1].for_each_member", "ref exchange.dag_status takes no member parameter"),
        (_q(1, ref="exchange.servers"), "queries[1].for_each_member", "ref exchange.servers takes no member parameter"),
    ],
)  # fmt: skip
def test_messages(data: dict[str, Any], path: str, message: str) -> None:
    got = error_of(data, "shipped")
    # a message at a key holding a YAML boolean gains the loader's on / off / yes / no hint
    assert got[0] == path and got[1].startswith(message), got


def test_for_each_member_needs_an_organisation_template() -> None:
    # a mgmt_cmdlet query outside a `requires.source: ldap` template may not fan out per member
    d = _t(requires={"source": "http", "feature": "infra_applications"})
    d["queries"] = [d["queries"][1]]
    d["instance_sets"] = [d["instance_sets"][1]]
    got = error_of(d, "shipped")
    assert got[0] == "queries[0].for_each_member" and got[1].startswith(EACH)
    del d["queries"][0]["for_each_member"]
    assert load(d, "shipped")["queries"][0]["requires_opt_in"] == "mgmt_cmdlets"


def test_member_param_decides() -> None:
    allowed = {r for r in mgmt_cmdlet.catalog.REFS if mgmt_cmdlet.member_param(r) is not None}
    assert allowed == {"exchange.copy_status", "exchange.component_state", "exchange.queues",
                       "exchange.certificates"}  # fmt: skip
    for ref in sorted(allowed):
        d = _q(1, ref=ref)
        d["instance_sets"][1].update(key="server", label="server", attributes=[])
        assert load(d, "shipped")["queries"][1]["for_each_member"] is True, ref


@pytest.mark.parametrize("source", ["user", "community"])
def test_user_files_never_hold_mgmt_cmdlet(source: str) -> None:
    assert error_of(_t(), source) == ("queries[1].kind", mgmt_cmdlet.USER_REFUSAL)
    # requires_opt_in on another kind is refused in any file
    assert error_of(_q(0, requires_opt_in="mgmt_cmdlets"), source)[1] in (
        ONLY,
        mgmt_cmdlet.USER_REFUSAL,
    )


def test_common_query_keys() -> None:
    assert {"requires_opt_in", "for_each_member"} <= set(kinds.COMMON_QUERY_KEYS)
    # the kind's field schema never sees them
    vf = kinds.validate_query_fields(
        "mgmt_cmdlet",
        {"ref": "exchange.queues", "requires_opt_in": "mgmt_cmdlets", "for_each_member": True},
        "q",
    )
    assert vf.fields == {"ref": "exchange.queues", "args": {}}
