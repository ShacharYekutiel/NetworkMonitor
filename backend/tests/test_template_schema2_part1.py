"""[infra-F0] F0-04a part 1: schema-2 dispatch, top-level keys, `requires`, `applies_to`, versions
and ranges, `version_probe`, `params`, `queries` + variants + kind fields, safety classes per file
source, deny-lists (data-model § [infra-F0] Service template file format; § Safety classes).

Table-driven: one broken input per error message, with the exact path and message."""

from __future__ import annotations

import copy
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from netmon.infra import kinds
from netmon.infra.kinds.base import KindFieldError, KindSpec, ValidatedFields
from netmon.templates import library, registry, schema2
from tests.schema2_cases import BASE, DROP, error_of, load, mut

FIXTURES = Path(__file__).parent / "fixtures" / "templates_infra"
# [infra-S1] S1-06 / [infra-S2] S2-08, in registry order
SHIPPED_SCHEMA2 = (
    "exchange_endpoints",  # [infra-S6] S6-04
    "exchange_org",
    "exchange_server",
    "http_paths",  # [infra-S3] S3-11
    "hyperv_host",  # [1.11 stage E]
    "ipmi_bmc",  # [1.11 stage E]
    "linux_server",  # [1.11 stage E]
    "mssql_ag",  # [infra-S5] S5-05 (a non-collecting marker)
    "mssql_instance",  # [infra-S5] S5-05
    "netapp_ontap",
    "redfish_bmc",  # [1.11 stage E]
    # [infra-S7] S7-04 the SharePoint templates (deliberately added to the review list)
    "sharepoint_farm",
    "sharepoint_server",
    "vmware_esxi_host",
    "vmware_vcenter",
    "windows_app_generic",  # [infra-S3] S3-05
    "windows_failover_cluster",  # [infra-S4] S4-03
    "windows_server",
)


def _q(**fields: Any) -> dict[str, Any]:
    q = copy.deepcopy(BASE["queries"][0])
    q.update(fields)
    return {k: v for k, v in q.items() if v is not DROP}


def _variant(**fields: Any) -> dict[str, Any]:
    v = copy.deepcopy(BASE["queries"][1]["variants"][0])
    v.update(fields)
    return {k: v2 for k, v2 in v.items() if v2 is not DROP}


def _param(**kw: Any) -> dict[str, Any]:
    p = {"key": "pp", "type": "string", "default": "", "label": {"en": "P"}}
    p.update(kw)
    return {k: v for k, v in p.items() if v is not DROP}


CASES: list[tuple[str, dict[str, Any], str, str]] = [
    # top level (same rules and messages as schema 1)
    ("unknown_top_key", {"colour": "red"}, "", "unknown key: colour"),
    ("schema1_only_key", {"requires_snmp": True}, "", "unknown key: requires_snmp"),
    ("missing_requires", {"requires": DROP}, "", "missing key: requires"),
    ("missing_queries", {"queries": DROP}, "", "missing key: queries"),
    ("missing_match", {"match": DROP}, "", "missing key: match"),
    ("bad_id", {"id": "Bad"}, "id", schema2.ID_MESSAGE),
    ("name_not_map", {"name": 5}, "name", "invalid value: must be a mapping"),
    ("priority_range", {"priority": 5000}, "priority", "invalid value: must be 0-1000"),
    ("version_zero", {"version": 0}, "version", "invalid value: must be >= 1"),
    ("verified_not_bool", {"verified": "yes"}, "verified", "invalid value: must be true or false"),
    (
        "match_too_many",
        {"match": [{}] * 21},
        "match",
        "invalid value: must be a list of 0-20 items",
    ),
    ("match_rule_key", {"match": [{"colour": 1}]}, "match[0]", "unknown key: colour"),
    (
        "entries_schema1_rules",
        {"entries": [{"kind": "sensor", "type": "nope", "name": {"en": "x"}}]},
        "entries[0].type",
        "unknown sensor type: nope",
    ),
    (
        "entries_binding_only_type",
        {"entries": [{"kind": "sensor", "type": "app_probe", "name": {"en": "x"}}]},
        "entries[0].type",
        "unknown sensor type: app_probe",
    ),
    ("replaces_bad", {"replaces": ["ping"]}, "replaces[0]", None),  # schema-1 message
    # requires / applies_to
    ("requires_not_map", {"requires": "http"}, "requires", "invalid value: must be a mapping"),
    (
        "requires_missing_feature",
        {"requires": {"source": "http"}},
        "requires",
        "missing key: feature",
    ),
    (
        "unknown_source",
        {"requires.source": "telnet"},
        "requires.source",
        "unknown source: telnet",
    ),
    (
        "feature_not_infra",
        {"requires.feature": "dashboards"},
        "requires.feature",
        "the requires.feature dashboards is not an infrastructure feature",
    ),
    (
        "unknown_infra_kind",
        {"applies_to": {"infra_kind": ["server", "router"]}},
        "applies_to.infra_kind[1]",
        "invalid value: unknown infra kind router",
    ),
    ("applies_to_key", {"applies_to": {"kind": ["server"]}}, "applies_to", "unknown key: kind"),
    # versions
    (
        "coverage_date_bad",
        {"coverage_date": "2026-13-01"},
        "coverage_date",
        "invalid value: must be a date YYYY-MM-DD",
    ),
    (
        "coverage_date_format",
        {"coverage_date": "1.12.2026"},
        "coverage_date",
        "invalid value: must be a date YYYY-MM-DD",
    ),
    (
        "coverage_date_required",
        {"supported_versions": [">=2.0,<3.0"]},
        "",
        "missing key: coverage_date",
    ),
    (
        "version_range_bad",
        {"coverage_date": "2026-12-01", "supported_versions": [">=2.0", "2.x"]},
        "supported_versions[1]",
        "invalid version range: 2.x",
    ),
    (
        "version_range_no_operator",
        {"coverage_date": "2026-12-01", "supported_versions": ["2.0"]},
        "supported_versions[0]",
        "invalid version range: 2.0",
    ),
    (
        "version_range_five_parts",
        {"coverage_date": "2026-12-01", "supported_versions": [">=1.2.3.4.5"]},
        "supported_versions[0]",
        "invalid version range: >=1.2.3.4.5",
    ),
    ("best_effort_bad", {"best_effort_below": "v2"}, "best_effort_below", "invalid version: v2"),
    (
        "probe_query_unknown",
        {"version_probe": {"query": "nope", "field": "version", "parse": "dotted"}},
        "version_probe.query",
        "version_probe.query must be a query of this template",
    ),
    (
        "probe_field_unknown",
        {"version_probe": {"query": "about", "field": "ver", "parse": "dotted"}},
        "version_probe.field",
        "unknown field: ver (not in the query's fields)",
    ),
    (
        "probe_edition_field_unknown",
        {
            "version_probe": {
                "query": "about",
                "field": "version",
                "parse": "semver",
                "edition_field": "ed",
            }
        },
        "version_probe.edition_field",
        "unknown field: ed (not in the query's fields)",
    ),
    (
        "probe_regex_invalid",
        {"version_probe": {"query": "about", "field": "version", "parse": {"regex": "(a"}}},
        "version_probe.parse.regex",
        None,  # "invalid regex: …" (RE2's text)
    ),
    (
        "probe_regex_groups",
        {"version_probe": {"query": "about", "field": "version", "parse": {"regex": "v\\d+"}}},
        "version_probe.parse.regex",
        "invalid regex: needs exactly one group",
    ),
    (
        "probe_parse_unknown",
        {"version_probe": {"query": "about", "field": "version", "parse": "calver"}},
        "version_probe.parse",
        "invalid value: must be dotted, semver or {regex: …}",
    ),
    (
        "probe_missing_field",
        {"version_probe": {"query": "about", "parse": "dotted"}},
        "version_probe",
        "missing key: field",
    ),
    ("instance_param_unknown", {"instance_param": "nope"}, "instance_param", "unknown param: nope"),
    (
        "instance_param_not_string",
        {"instance_param": "port"},
        "instance_param",
        "unknown param: port",
    ),
    (
        "priority_class_bad",
        {"priority_class": "urgent"},
        "priority_class",
        "invalid value: must be one of availability, performance, capacity, inventory, certificate",
    ),
    # params
    (
        "too_many_params",
        {"params": [_param(key=f"p{i:02d}") for i in range(31)]},
        "params",
        "too many params (max 30)",
    ),
    (
        "param_key_bad",
        {"params.4": _param(key="P")},
        "params[4].key",
        "invalid value: key must match ^[a-z][a-z0-9_]{1,31}$",
    ),
    ("param_key_dup", {"params.4": _param(key="port")}, "params[4].key", "duplicate key: port"),
    ("param_missing_label", {"params.4": _param(label=DROP)}, "params[4]", "missing key: label"),
    ("param_unknown_key", {"params.4": _param(colour=1)}, "params[4]", "unknown key: colour"),
    (
        "param_type_bad",
        {"params.4": _param(type="date")},
        "params[4].type",
        "invalid value: must be one of string, string_list, integer, number, boolean, enum, "
        "object_list, binding_list",
    ),
    (
        "param_default_type",
        {"params.0.default": "8080"},
        "params[0].default",
        "invalid default for param port",
    ),
    (
        "param_default_range",
        {"params.0.default": 0},
        "params[0].default",
        "invalid default for param port",
    ),
    (
        "param_default_too_long",
        {"params.4": _param(default="x" * 11, max_len=10)},
        "params[4].default",
        "invalid default for param pp",
    ),
    (
        "param_default_list_items",
        {"params.4": _param(type="string_list", default=["a", "b"], max_items=1)},
        "params[4].default",
        "invalid default for param pp",
    ),
    (
        "param_default_enum",
        {"params.4": _param(type="enum", default="c", values=["a", "b"])},
        "params[4].default",
        "invalid default for param pp",
    ),
    (
        "param_default_bool",
        {"params.4": _param(type="boolean", default=1)},
        "params[4].default",
        "invalid default for param pp",
    ),
    (
        "param_enum_values_missing",
        {"params.4": _param(type="enum", default="a")},
        "params[4].values",
        "invalid value: must be a list of 1-50 items",
    ),
    (
        "param_enum_too_many_values",
        {"params.4": _param(type="enum", default="v0", values=[f"v{i}" for i in range(51)])},
        "params[4].values",
        "invalid value: must be a list of 1-50 items",
    ),
    (
        "param_values_not_enum",
        {"params.4": _param(values=["a"])},
        "params[4].values",
        "invalid value: values applies only to enum",
    ),
    (
        "param_max_len_range",
        {"params.4": _param(max_len=2000)},
        "params[4].max_len",
        "invalid value: must be 1-1024",
    ),
    (
        "param_max_items_range",
        {"params.4": _param(type="string_list", default=[], max_items=501)},
        "params[4].max_items",
        "invalid value: must be 1-500",
    ),
    (
        "param_min_above_max",
        {"params.4": _param(type="integer", default=5, min=10, max=1)},
        "params[4].max",
        "invalid value: max is below min",
    ),
    # queries
    ("queries_empty", {"queries": []}, "queries", "invalid value: must be a list of 1-40 items"),
    (
        "too_many_queries",
        {"queries": [_q(id=f"q{i:02d}") for i in range(41)]},
        "queries",
        "too many queries (max 40)",
    ),
    ("query_id_bad", {"queries.0.id": "1q"}, "queries[0].id", schema2.ID_MESSAGE),
    ("query_id_dup", {"queries.1.id": "about"}, "queries[1].id", "duplicate id: about"),
    (
        "query_interval_low",
        {"queries.0.interval_s": 5},
        "queries[0].interval_s",
        "invalid value: must be 10-86400",
    ),
    (
        "query_interval_missing",
        {"queries.0": _q(interval_s=DROP)},
        "queries[0]",
        "missing key: interval_s",
    ),
    (
        "query_timeout_high",
        {"queries.0.timeout_s": 121},
        "queries[0].timeout_s",
        "invalid value: must be 1-120",
    ),
    ("query_kind_missing", {"queries.0": _q(kind=DROP)}, "queries[0]", "missing key: kind"),
    (
        "query_kind_unknown",
        {"queries.0.kind": "wmi_magic"},
        "queries[0].kind",
        "unknown query kind: wmi_magic",
    ),
    ("query_kind_field_missing", {"queries.0": _q(path=DROP)}, "queries[0]", "missing key: path"),
    (
        "query_kind_field_unknown",
        {"queries.0": _q(host="x.example")},
        "queries[0]",
        "unknown key: host",
    ),
    (
        "query_kind_field_value",
        {"queries.0.scheme": "ftp"},
        "queries[0].scheme",
        "invalid value: must be https or http",
    ),
    (
        "deny_list_header",
        {"queries.0.headers": {"Authorization": "Basic x"}},
        "queries[0].headers.Authorization",
        "header Authorization is not allowed (credentials come from the profile)",
    ),
    (
        "deny_list_header_token",
        {"queries.0.headers": {"X-Auth-Token": "t"}},
        "queries[0].headers.X-Auth-Token",
        "header X-Auth-Token is not allowed (credentials come from the profile)",
    ),
    (
        "synthetic_harness_only",
        {"queries.0": {"id": "about", "kind": "synthetic", "interval_s": 60}},
        "queries[0].kind",
        "kind synthetic is only available to the load harness",
    ),
    (
        "param_unknown_in_port",
        {"queries.0.port": {"param": "nope"}},
        "queries[0].port",
        "unknown param: nope",
    ),
    (
        "param_type_in_port",
        {"queries.0.port": {"param": "inst"}},
        "queries[0].port",
        "invalid value: param inst must be of type integer",
    ),
    (
        "param_unknown_in_path",
        {"queries.0.path": "/x/{param: nope}"},
        "queries[0].path",
        "unknown param: nope",
    ),
    (
        "param_list_in_path",
        {"queries.0.path": "/x/{param: names}"},
        "queries[0].path",
        "invalid value: param names must be of type string or integer or enum",
    ),
    ("query_when_without_variants", {"queries.0.when": {}}, "queries[0]", "unknown key: when"),
    (
        "query_verified_without_variants",
        {"queries.0.verified": True},
        "queries[0]",
        "unknown key: verified",
    ),
    ("query_kind_and_variants", {"queries.1.kind": "http_get"}, "queries[1]", "unknown key: kind"),
    (
        "variants_empty",
        {"queries.1.variants": []},
        "queries[1].variants",
        "invalid value: must be a list of 1-10 items",
    ),
    (
        "variants_too_many",
        {"queries.1.variants": [_variant()] * 11},
        "queries[1].variants",
        "invalid value: must be a list of 1-10 items",
    ),
    (
        "variant_missing_when",
        {"queries.1.variants.0": _variant(when=DROP)},
        "queries[1].variants[0]",
        "missing key: when",
    ),
    (
        "variant_interval",
        {"queries.1.variants.0": _variant(interval_s=60)},
        "queries[1].variants[0]",
        "unknown key: interval_s",
    ),
    (
        "variant_kind_unknown",
        {"queries.1.variants.1.kind": "nope"},
        "queries[1].variants[1].kind",
        "unknown query kind: nope",
    ),
    (
        "variant_kind_field",
        {"queries.1.variants.1.rows": "items"},
        "queries[1].variants[1].rows",
        "invalid value: a JSON pointer starts with /",
    ),
    (
        "when_range_bad",
        {"queries.1.variants.0.when": {"version": "two"}},
        "queries[1].variants[0].when.version",
        "invalid version range: two",
    ),
    (
        "when_never_matches",
        {"queries.1.variants.0.when": {"version": ">=3.0,<2.0"}},
        "queries[1].variants[0].when.version",
        "variant never matches: >=3.0,<2.0",
    ),
    (
        "when_never_matches_exclusive",
        {"queries.1.variants.0.when": {"version": ">2.0,<=2.0"}},
        "queries[1].variants[0].when.version",
        "variant never matches: >2.0,<=2.0",
    ),
    (
        "when_unknown_key",
        {"queries.1.variants.0.when": {"os": ["x"]}},
        "queries[1].variants[0].when",
        "unknown key: os",
    ),
    (
        "when_edition_empty",
        {"queries.1.variants.0.when": {"edition": []}},
        "queries[1].variants[0].when.edition",
        "invalid value: must be a list of 1-32 items",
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
        assert got_msg.startswith(("invalid regex: ", "invalid value: "))
    else:
        assert got_msg == message


def test_case_names_unique() -> None:
    names = [c[0] for c in CASES]
    assert len(names) == len(set(names))


def test_base_loads_and_normalises() -> None:
    t = load(copy.deepcopy(BASE))
    assert t["schema"] == 2 and t["id"] == "t_svc"
    assert t["entries"] == [] and t["match"] == [] and t["replaces"] == []
    assert t["requires"] == {"source": "http", "feature": "infra_applications"}
    assert t["applies_to"] is None and t["version_probe"] is None
    assert t["priority_class"] == "availability" and t["instance_param"] is None
    assert t["supported_versions"] == [] and t["coverage_date"] is None
    assert t["params"][0] == {
        "key": "port",
        "type": "integer",
        "label": {"en": "Port", "he": "Port (he)"},
        "help": None,
        "required": False,
        "min": 1,
        "max": 65535,
        "unit": "",
        "default": 8080,
    }
    assert t["params"][1]["max_len"] == 128 and t["params"][2]["max_items"] == 64
    about, items = t["queries"]
    assert about["kind"] == "http_get" and about["source"] == "http" and about["variants"] is None
    assert about["timeout_s"] == 30 and about["fields"]["port"] == {"param": "port"}
    assert about["row_fields"] == ["version", "edition"]
    assert items["kind"] is None and items["fields"] is None and items["source"] == "http"
    assert items["row_fields"] == ["name", "state", "size", "free"]  # union of the variants
    v0, v1 = items["variants"]
    assert v0["when"] == {"version": ">=2.0", "edition": None, "platform": None}
    assert v0["verified"] is True and v1["verified"] is False
    assert v1["fields"]["path"] == "/v1/items"


def test_top_level_full() -> None:
    t = load(
        mut(
            {
                "applies_to": {"infra_kind": ["service", "server", "service"]},
                "coverage_date": "2026-12-01",
                "supported_versions": [">=2.0,<3.0", "==1.9.2"],
                "best_effort_below": "2.0",
                "version_probe": {
                    "query": "about",
                    "field": "version",
                    "parse": {"regex": "v(\\d+\\.\\d+)"},
                    "edition_field": "edition",
                },
                "instance_param": "inst",
                "priority_class": "inventory",
                "entries": [{"kind": "sensor", "type": "ping", "name": {"en": "Ping"}}],
                "match": [{"any_open_ports": [443]}],
            }
        )
    )
    assert t["applies_to"] == {"infra_kind": ["service", "server"]}
    assert t["supported_versions"] == [">=2.0,<3.0", "==1.9.2"]
    assert t["version_probe"] == {
        "query": "about",
        "field": "version",
        "edition_field": "edition",
        "platform_field": None,
        "parse": {"regex": "v(\\d+\\.\\d+)"},
    }
    assert t["instance_param"] == "inst" and t["priority_class"] == "inventory"
    assert t["entries"][0]["type"] == "ping"


def test_yaml_unquoted_date() -> None:
    text = yaml.safe_dump(mut({"coverage_date": "X"})).replace(
        "coverage_date: X", "coverage_date: 2026-12-01"
    )
    data = library.parse_text(text, ".yaml")
    assert load(data)["coverage_date"] == "2026-12-01"


def test_id_must_match_stem() -> None:
    ctx = schema2.LoadContext()
    with pytest.raises(library.TemplateError) as exc:
        library.validate_template(copy.deepcopy(BASE), "other", ctx)
    assert (exc.value.path, exc.value.message) == (
        "id",
        'id must match the file name (expected "other")',
    )


def test_schema2_without_context_is_schema1_path() -> None:
    """Callers that pass no context (the assistant's `POST /api/device-templates/user` save)
    keep the schema-1 answer: a schema-2 file is only accepted by the library loader and the
    import endpoint (with its safety summary)."""
    with pytest.raises(library.TemplateError) as exc:
        library.validate_template(copy.deepcopy(BASE), "t_svc")
    assert (exc.value.path, exc.value.message) == ("schema", "unsupported schema version: 2")


@pytest.mark.parametrize("value", [2.0, True, "2", 3])
def test_other_schema_values_unchanged(value: Any) -> None:
    with pytest.raises(library.TemplateError) as exc:
        load(mut({"schema": value}))
    assert exc.value.path == "schema"
    assert exc.value.message == f"unsupported schema version: {value}"


def test_schema2_key_in_schema1_file_still_unknown() -> None:
    data = {
        "schema": 1,
        "id": "t_svc",
        "name": {"en": "x"},
        "priority": 0,
        "match": [{"requires_snmp": False}],
        "entries": [{"kind": "sensor", "type": "ping", "name": {"en": "Ping"}}],
        "queries": [],
    }
    with pytest.raises(library.TemplateError) as exc:
        load(data)
    assert (exc.value.path, exc.value.message) == ("", "unknown key: queries")


def test_synthetic_with_load_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    data = mut({"queries.0": {"id": "about", "kind": "synthetic", "interval_s": 60, "fields": 3}})
    data["sensors"][0]["channels"][0]["from"] = "label"
    data["version_probe"] = None
    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    t = load(data)
    assert t["queries"][0]["source"] == "synthetic"
    assert t["queries"][0]["row_fields"] == ["key", "label", "f1"]
    # an explicit context value wins over the environment, in every file source
    for source in ("shipped", "user", "community"):
        assert error_of(data, source, load_harness=False) == (
            "queries[0].kind",
            "kind synthetic is only available to the load harness",
        )


# ------------------------------------------------------------------ safety classes per file source
def _fields_any(fields: Any, path: str) -> ValidatedFields:
    from netmon.infra.kinds import sql_query  # [infra-S5] shipped mssql_* files load too

    for k in fields:
        if k not in ("statement", "ref", "args", *sql_query.KEYS):
            raise KindFieldError(path, f"unknown key: {k}")
    return ValidatedFields(fields=dict(fields), row_fields=None)


def _spec(kind: str, cls: str, authorable: str) -> KindSpec:
    return KindSpec(
        kind=kind,
        source="db" if kind == "sql_query" else "ssh",
        safety_class=cls,  # type: ignore[arg-type]
        user_authorable=authorable,  # type: ignore[arg-type]
        field_schema=_fields_any,
        deny_checks=(),
        executor=lambda *a: None,
        session_factory=object,
    )


@pytest.fixture
def fake_kinds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kinds of later slices with each class (R2 switch, X reference-only, R2 reference-only)."""
    monkeypatch.setitem(kinds.REGISTRY, "sql_query", _spec("sql_query", "R2", "switch"))
    monkeypatch.setitem(kinds.REGISTRY, "ssh_command", _spec("ssh_command", "X", "reference_only"))
    monkeypatch.setitem(kinds.REGISTRY, "mgmt_cmdlet", _spec("mgmt_cmdlet", "R2", "reference_only"))


def _with_query(q: dict[str, Any]) -> dict[str, Any]:
    d = mut({"queries.1": {"id": "extra", "interval_s": 60, **q}})
    d["instance_sets"] = []
    d["rollups"] = []
    d["views"] = []
    d["dashboards"][0]["widgets"] = d["dashboards"][0]["widgets"][:1]
    return d


SQL = {"kind": "sql_query", "statement": "SELECT 1"}
SSH_TEXT = {"kind": "ssh_command", "statement": "df -h"}
SSH_REF = {"kind": "ssh_command", "ref": "linux.df"}
# [infra-S6] IT.11.11: a mgmt_cmdlet query always carries requires_opt_in
CMDLET_REF = {
    "kind": "mgmt_cmdlet",
    "ref": "exchange.copy_status",
    "requires_opt_in": "mgmt_cmdlets",
}

SAFETY = [
    # (query, source, user_sql_allowed, expected message or None)
    (SQL, "shipped", False, None),
    (SQL, "user", False, "user SQL is turned off (setting infra_user_sql_allowed)"),
    (SQL, "community", False, "user SQL is turned off (setting infra_user_sql_allowed)"),
    (SQL, "user", True, None),
    (SSH_TEXT, "shipped", False, None),  # the kind's schema enforces the reference shape
    (SSH_TEXT, "user", False, "kind ssh_command can only be referenced by id (safety class X)"),
    (SSH_REF, "user", False, None),
    (SSH_REF, "community", False, None),
    (CMDLET_REF, "shipped", False, None),
    (
        CMDLET_REF,
        "user",
        True,
        "kind mgmt_cmdlet is not allowed in user templates (safety class R2)",
    ),
    (
        CMDLET_REF,
        "community",
        False,
        "kind mgmt_cmdlet is not allowed in user templates (safety class R2)",
    ),
]


@pytest.mark.parametrize(("query", "source", "sql", "message"), SAFETY)
@pytest.mark.usefixtures("fake_kinds")
def test_safety_classes(query: dict[str, Any], source: str, sql: bool, message: str | None) -> None:
    data = _with_query(query)
    if message is None:
        t = load(data, source, user_sql_allowed=sql)
        assert t["queries"][1]["kind"] == query["kind"]
    else:
        assert error_of(data, source, user_sql_allowed=sql) == ("queries[1].kind", message)


@pytest.mark.usefixtures("fake_kinds")
def test_safety_applies_to_variants() -> None:
    data = _with_query({"variants": [{"when": {"version": ">=1"}, **SQL}]})
    assert error_of(data, "user") == (
        "queries[1].variants[0].kind",
        "user SQL is turned off (setting infra_user_sql_allowed)",
    )


def test_load_context_sources() -> None:
    assert schema2.LoadContext(source="builtin").file_source == "shipped"
    assert schema2.LoadContext(source="user").file_source == "user"
    assert schema2.LoadContext(source="community").file_source == "community"
    assert schema2.LoadContext(source="other").file_source == "user"


# ------------------------------------------------------------------ versions (helpers for F0-07b)
def test_parse_version_and_ranges() -> None:
    assert schema2.parse_version("16.0.4135.4") == (16, 0, 4135, 4)
    assert schema2.parse_version("2") == (2, 0, 0, 0)
    assert schema2.parse_version("2.x") is None and schema2.parse_version(2) is None
    r = schema2.parse_range(">=16.0, <17.0")
    assert r == [(">=", (16, 0, 0, 0)), ("<", (17, 0, 0, 0))]
    assert schema2.range_matches(r, (16, 5, 0, 0))
    assert not schema2.range_matches(r, (17, 0, 0, 0))
    assert schema2.range_matches(schema2.parse_range("==1.9.2"), (1, 9, 2, 0))
    for bad in ("", ">=", "16", ">= a", ">=1,,<2", "~2"):
        with pytest.raises(ValueError):
            schema2.parse_range(bad)
    empty = {
        ">=3,<2": True,
        ">2,<2": True,
        ">=2,<=2": False,
        ">=2,<2.0.0.1": False,
        "==2,==3": True,
    }
    for text, expected in empty.items():
        assert schema2.range_empty(schema2.parse_range(text)) is expected, text
    assert not schema2.range_empty(schema2.parse_range(">=2"))


def test_validate_param_value_and_substitution() -> None:
    t = load(copy.deepcopy(BASE))
    port, inst, names, level = t["params"]
    assert schema2.validate_param_value(port, 443)
    assert not schema2.validate_param_value(port, 0)
    assert not schema2.validate_param_value(port, True)
    assert schema2.validate_param_value(level, 3)
    assert not schema2.validate_param_value(inst, "x" * 129)
    assert schema2.validate_param_value(names, ["a"])
    assert not schema2.validate_param_value(names, ["a", 1])
    fields = schema2.substitute_refs(t["queries"][0]["fields"], {"port": 8443})
    assert fields["port"] == 8443 and t["queries"][0]["fields"]["port"] == {"param": "port"}
    with pytest.raises(KeyError):
        schema2.substitute_refs({"param": "nope"}, {})


def test_template_digest_ignores_source_keys() -> None:
    t = load(copy.deepcopy(BASE))
    d1 = schema2.template_digest(t)
    t2 = {**t, "source": "user", "file": "x.yaml", "overrides_builtin": True}
    assert schema2.template_digest(t2) == d1 and len(d1) == 64
    t3 = copy.deepcopy(t)
    t3["version"] = 2
    assert schema2.template_digest(t3) != d1


# ------------------------------------------------------------------ files and registry
def test_qa_fixtures(tmp_path: Path) -> None:
    """The QA fixtures (F0-Q1, cases.json): v1 / v2 / v3 load; each broken file reports its
    contract path and message."""
    import json

    cases = json.loads((FIXTURES / "cases.json").read_text())["templates"]
    for rel, exp in cases.items():
        d = tmp_path / rel.replace("/", "_")
        d.mkdir()
        shutil.copy(FIXTURES / rel, d / Path(rel).name)
        templates, errors = library.load_dir(d, exp.get("load_as", "user"))
        if exp["ok"]:
            assert not errors, (rel, errors)
            if "version" in exp:
                assert templates[0]["version"] == exp["version"]
            if "name" in exp:
                assert templates[0]["name"] == exp["name"]
        else:
            assert len(errors) == 1, rel
            assert errors[0]["message"] == exp["message"], rel
            if exp["path"] is not None:
                assert errors[0]["path"] == exp["path"], rel


def test_registry_keeps_service_templates_apart(tmp_path: Path) -> None:
    """Schema-2 files load into `service_templates` / `service_by_id`, never into the schema-1
    views (`templates`, `by_id`) the suggestion / apply / list code reads."""
    shutil.copy(FIXTURES / "v1" / "qa_appliance.yaml", tmp_path / "qa_appliance.yaml")
    builtin_only = registry.build(registry.BUILTIN_DIR, None)
    reg = registry.build(registry.BUILTIN_DIR, tmp_path)
    assert "qa_appliance" in reg.service_by_id
    assert [t["id"] for t in reg.service_templates] == sorted(["qa_appliance", *SHIPPED_SCHEMA2])
    assert "qa_appliance" not in reg.by_id
    assert [t["id"] for t in reg.templates] == [t["id"] for t in builtin_only.templates]
    t = reg.service_by_id["qa_appliance"]
    assert (t["source"], t["file"], t["overrides_builtin"]) == ("user", "qa_appliance.yaml", False)
    assert reg.user_count == 1 and not reg.errors
    # [infra-S1] the first shipped schema-2 templates (S1-06)
    assert [t["id"] for t in builtin_only.service_templates] == list(SHIPPED_SCHEMA2)


def test_registry_reports_broken_schema2(tmp_path: Path) -> None:
    shutil.copy(FIXTURES / "broken" / "qa_bad_range.yaml", tmp_path / "qa_bad_range.yaml")
    reg = registry.build(registry.BUILTIN_DIR, tmp_path)
    assert reg.errors == [
        {
            "source": "user",
            "file": "qa_bad_range.yaml",
            "template_id": "qa_bad_range",
            "path": "supported_versions[0]",
            "message": "invalid version range: ~2",
        }
    ]
    assert [t["id"] for t in reg.service_templates] == list(SHIPPED_SCHEMA2)


def test_registry_user_sql_switch(tmp_path: Path, fake_kinds: None) -> None:
    data = _with_query(SQL)
    (tmp_path / "t_svc.yaml").write_text(yaml.safe_dump(data))
    off = registry.build(registry.BUILTIN_DIR, tmp_path)
    assert off.errors[0]["message"] == "user SQL is turned off (setting infra_user_sql_allowed)"
    on = registry.build(registry.BUILTIN_DIR, tmp_path, user_sql_allowed=True)
    assert not on.errors and "t_svc" in on.service_by_id


def test_area_features_match_the_registry() -> None:
    """[1.11 stage D] the areas are labels of `requires.feature` (the toggles are retired)."""
    from netmon.services.features import RETIRED_FEATURES

    assert tuple(schema2.INFRA_AREAS) == RETIRED_FEATURES[:5]


# ------------------------------------------------------------------ [infra-S1] S1-16 support phases
VC_PHASES = [
    {
        "range": ">=7.0,<8.0",
        "phases": [
            {"phase": "general", "ends": "2025-10-02"},
            {"phase": "technical_guidance", "ends": "2027-04-02"},
        ],
    },
    {"range": ">=8.0,<9.0", "phases": [{"phase": "general", "ends": "2027-10-11"}]},
    ">=9.0,<9.2",
]


def _sv(items: Any, **extra: Any) -> dict[str, Any]:
    return mut({"coverage_date": "2026-12-03", "supported_versions": items, **extra})


def _range_with(phases: Any) -> list[Any]:
    return [{"range": ">=7.0,<8.0", "phases": phases}]


SUPPORT_ERRORS: list[tuple[str, Any, str, str]] = [
    # (case id, supported_versions, path, message)
    (
        "map_missing_phases",
        [{"range": ">=7.0"}],
        "supported_versions[0]",
        "missing key: phases",
    ),
    (
        "map_unknown_key",
        [{"range": ">=7.0", "phases": [{"phase": "general", "ends": None}], "note": "x"}],
        "supported_versions[0]",
        "unknown key: note",
    ),
    (
        "map_bad_range",
        [{"range": "7.x", "phases": [{"phase": "general", "ends": None}]}],
        "supported_versions[0].range",
        "invalid version range: 7.x",
    ),
    (
        "phases_empty",
        _range_with([]),
        "supported_versions[0].phases",
        "invalid value: must be a list of 1-6 items",
    ),
    (
        "phases_too_many",
        _range_with([{"phase": "general", "ends": f"202{i}-01-01"} for i in range(7)]),
        "supported_versions[0].phases",
        "too many support phases (max 6)",
    ),
    (
        "phases_not_list",
        _range_with("general"),
        "supported_versions[0].phases",
        "invalid value: must be a list",
    ),
    (
        "phase_not_mapping",
        _range_with(["general"]),
        "supported_versions[0].phases[0]",
        "invalid value: must be a mapping",
    ),
    (
        "phase_missing_ends",
        _range_with([{"phase": "general"}]),
        "supported_versions[0].phases[0]",
        "missing key: ends",
    ),
    (
        "phase_unknown_key",
        _range_with([{"phase": "general", "ends": None, "since": "2020-01-01"}]),
        "supported_versions[0].phases[0]",
        "unknown key: since",
    ),
    (
        "phase_unknown",
        _range_with([{"phase": "premier", "ends": None}]),
        "supported_versions[0].phases[0].phase",
        "unknown support phase: premier",
    ),
    (
        "ends_bad_date",
        _range_with([{"phase": "general", "ends": "2027-02-30"}]),
        "supported_versions[0].phases[0].ends",
        "invalid value: must be a date YYYY-MM-DD or null",
    ),
    (
        "ends_not_text",
        _range_with([{"phase": "general", "ends": 2027}]),
        "supported_versions[0].phases[0].ends",
        "invalid value: must be a date YYYY-MM-DD or null",
    ),
    (
        "open_not_last",
        _range_with([{"phase": "general", "ends": None}, {"phase": "extended", "ends": None}]),
        "supported_versions[0].phases[0].ends",
        "only the last phase may have no end date",
    ),
    (
        "out_of_order",
        _range_with(
            [
                {"phase": "general", "ends": "2027-04-02"},
                {"phase": "technical_guidance", "ends": "2025-10-02"},
            ]
        ),
        "supported_versions[0].phases[1].ends",
        "support phases must end in time order",
    ),
    (
        "same_day",
        _range_with(
            [
                {"phase": "general", "ends": "2027-04-02"},
                {"phase": "extended", "ends": "2027-04-02"},
            ]
        ),
        "supported_versions[0].phases[1].ends",
        "support phases must end in time order",
    ),
]


@pytest.mark.parametrize(
    ("items", "path", "message"),
    [c[1:] for c in SUPPORT_ERRORS],
    ids=[c[0] for c in SUPPORT_ERRORS],
)
def test_support_phase_errors(items: Any, path: str, message: str) -> None:
    assert error_of(_sv(items)) == (path, message)


def test_support_phase_cases_unique() -> None:
    assert len({c[0] for c in SUPPORT_ERRORS}) == len(SUPPORT_ERRORS)


def test_support_phases_need_coverage_date_and_note_text() -> None:
    assert error_of(mut({"supported_versions": VC_PHASES})) == ("", "missing key: coverage_date")
    assert error_of(_sv(VC_PHASES, coverage_note="x"), "shipped")[0] == "coverage_note.he"
    assert error_of(_sv(VC_PHASES, coverage_note={"en": "x" * 301, "he": "y"}))[0] == (
        "coverage_note.en"
    )


def test_support_phases_normalised() -> None:
    note = {"en": "Dates from a secondary source", "he": "תאריכים ממקור משני"}
    t = load(_sv(VC_PHASES, coverage_note=note))
    assert t["supported_versions"] == [">=7.0,<8.0", ">=8.0,<9.0", ">=9.0,<9.2"]
    assert t["support_phases"] == [
        {
            "range": ">=7.0,<8.0",
            "phases": [
                {"phase": "general", "ends": "2025-10-02"},
                {"phase": "technical_guidance", "ends": "2027-04-02"},
            ],
        },
        {"range": ">=8.0,<9.0", "phases": [{"phase": "general", "ends": "2027-10-11"}]},
    ]
    assert t["coverage_note"] == note
    # YAML reads unquoted dates as dates; an open last phase; every phase name loads
    import datetime as dt

    t = load(
        _sv(
            [
                {
                    "range": ">=1.0",
                    "phases": [
                        {"phase": p, "ends": dt.date(2020 + i, 1, 1)}
                        for i, p in enumerate(schema2.SUPPORT_PHASES[:5])
                    ]
                    + [{"phase": "paid_esu", "ends": None}],
                }
            ]
        )
    )
    phases = t["support_phases"][0]["phases"]
    assert [p["phase"] for p in phases] == list(schema2.SUPPORT_PHASES[:5]) + ["paid_esu"]
    assert phases[0]["ends"] == "2020-01-01" and phases[-1]["ends"] is None
    out = schema2.support_phases_out(t)[0]
    assert out["support_ends"] == "2024-01-01"  # the last counted phase (`limited`)
    assert [p["counted"] for p in out["phases"]] == [True] * 5 + [False]


def test_support_ends_rules() -> None:
    assert schema2.support_ends([{"phase": "general", "ends": None}]) is None  # open
    assert (
        schema2.support_ends(
            [{"phase": "general", "ends": "2025-01-01"}, {"phase": "self_service", "ends": None}]
        )
        == "2025-01-01"
    )
    assert schema2.COUNTED_PHASES == {
        "full",  # [infra-S2] NetApp's "full support"
        "general",
        "mainstream",
        "extended",
        "technical_guidance",
        "limited",
    }
    assert set(schema2.SUPPORT_PHASES) - schema2.COUNTED_PHASES == {"paid_esu", "self_service"}


def test_string_items_unchanged_digest_and_keys() -> None:
    """A file without maps loads exactly as before: same ranges, no phases, no note, and the
    template digest of F0 (the new keys do not enter it while empty)."""
    t = load(_sv([">=2.0,<3.0", "==1.9.2"]))
    assert t["supported_versions"] == [">=2.0,<3.0", "==1.9.2"]
    assert t["support_phases"] == [] and t["coverage_note"] is None
    body = {
        k: v
        for k, v in t.items()
        if k not in (*schema2.SOURCE_KEYS, "support_phases", "coverage_note")
    }
    import hashlib
    import json

    f0 = hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    assert schema2.template_digest(t) == f0
    # used keys do enter the digest
    with_phases = load(_sv(VC_PHASES))
    assert schema2.template_digest(with_phases) != schema2.template_digest(
        {**with_phases, "support_phases": []}
    )


# ------------------------------------------------------------------ [infra-S2] S2-03 additions
def _ems(**over: Any) -> dict[str, Any]:
    q: dict[str, Any] = {
        "id": "ems",
        "kind": "rest_get",
        "interval_s": 300,
        "path": "/api/support/ems/events",
        "select": ["time", "message.name", "message.severity", "log_message", "node.name"],
        "rows": "/records",
        "extract": [
            {"field": "time", "json_pointer": "/time"},
            {"field": "name", "json_pointer": "/message/name"},
            {"field": "severity", "json_pointer": "/message/severity"},
            {"field": "text", "json_pointer": "/log_message"},
            {"field": "node", "json_pointer": "/node/name"},
        ],
        "login": "basic",
        "cursor": {"param": "time", "field": "time"},
        "events": {
            "time": "time",
            "level": "severity",
            "level_map": {"emergency": "critical", "error": "warning", "notice": "info"},
            "name": "name",
            "text": "text",
            "subject": "node",
        },
    }
    q.update(over)
    return {k: v for k, v in q.items() if v is not DROP}


def _storage(*queries: dict[str, Any], **top: Any) -> dict[str, Any]:
    vols = {
        "id": "vols",
        "kind": "rest_get",
        "interval_s": 300,
        "path": "/api/storage/volumes",
        "select": ["uuid", "name", "state"],
        "rows": "/records",
        "extract": [
            {"field": "uuid", "json_pointer": "/uuid"},
            {"field": "name", "json_pointer": "/name"},
            {"field": "state", "json_pointer": "/state"},
        ],
        "login": "basic",
    }
    t: dict[str, Any] = {
        "schema": 2,
        "id": "t_st",
        "version": 1,
        "name": {"en": "Storage", "he": "אחסון"},
        "priority": 0,
        "match": [],
        "requires": {"source": "storage_api", "feature": "infra_storage"},
        "queries": [*(queries or (_ems(),)), vols],
        "instance_sets": [
            {
                "id": "vols",
                "name": {"en": "Volumes", "he": "Volumes"},
                "query": "vols",
                "key": "uuid",
                "label": "name",
                "attributes": ["state"],
                "max": 100,
                "missing_policy": "warning",
            }
        ],
    }
    t.update(top)
    return t


def test_s2_loads_events_and_purge_missing() -> None:
    sets = _storage()["instance_sets"]
    sets[0]["purge_missing"] = True
    t = load(_storage(instance_sets=sets))
    ems, vols = t["queries"]
    assert ems["events"] == {
        "time": "time",
        "level": "severity",
        "name": "name",
        "text": "text",
        "subject": "node",
        "level_map": {"emergency": "critical", "error": "warning", "notice": "info"},
    }
    assert "events" not in vols  # present only when declared
    assert t["instance_sets"][0]["purge_missing"] is True
    ev = _ems()
    ev["events"] = {**ev["events"], "prefix": "EMS"}
    del ev["events"]["subject"]
    t = load(_storage(ev))
    assert t["queries"][0]["events"]["prefix"] == "EMS"
    assert "subject" not in t["queries"][0]["events"]
    # false / absent: not in the normalised form (existing digests unchanged)
    sets = _storage()["instance_sets"]
    sets[0]["purge_missing"] = False
    assert "purge_missing" not in load(_storage(instance_sets=sets))["instance_sets"][0]
    base = load(copy.deepcopy(BASE))
    assert all("events" not in q for q in base["queries"])
    assert all("purge_missing" not in s for s in base["instance_sets"])


def _ev(**changes: Any) -> dict[str, Any]:
    q = _ems()
    q["events"] = {k: v for k, v in {**q["events"], **changes}.items() if v is not DROP}
    return q


S2_CASES: list[tuple[str, dict[str, Any], str, str]] = [
    ("events_no_cursor", _ems(cursor=DROP), "queries[0].events",
     "events need a cursor on query ems"),
    ("events_missing_level", _ev(level=DROP), "queries[0].events", "missing key: level"),
    ("events_unknown_key", _ev(colour="x"), "queries[0].events", "unknown key: colour"),
    ("events_unknown_field", _ev(text="msg"), "queries[0].events.text",
     "unknown field: msg (not in the query's fields)"),
    ("events_subject_field", _ev(subject="svm"), "queries[0].events.subject",
     "unknown field: svm (not in the query's fields)"),
    ("events_level_map_empty", _ev(level_map={}), "queries[0].events.level_map",
     "invalid value: must have 1-16 entries"),
    ("events_level_map_big", _ev(level_map={f"v{i}": "info" for i in range(17)}),
     "queries[0].events.level_map", "invalid value: must have 1-16 entries"),
    ("events_level_value", _ev(level_map={"error": "major"}), "queries[0].events.level_map.error",
     "invalid value: must be one of info, warning, critical"),
    ("events_prefix_long", _ev(prefix="P" * 17), "queries[0].events.prefix",
     "invalid value: must be 1-16 characters"),
    ("events_not_map", _ems(events=["x"]), "queries[0].events", "invalid value: must be a mapping"),
]  # fmt: skip


@pytest.mark.parametrize(
    ("query", "path", "message"), [pytest.param(q, p, m, id=n) for n, q, p, m in S2_CASES]
)
def test_s2_events_errors(query: dict[str, Any], path: str, message: str) -> None:
    with pytest.raises(library.TemplateError) as e:
        load(_storage(query))
    assert (e.value.path, e.value.message) == (path, message)


def test_s2_events_in_a_variant_and_on_variants() -> None:
    # a query-level key: never inside a variant
    ems = _ems()
    var = {k: v for k, v in ems.items() if k not in ("id", "interval_s", "events")}
    q = {"id": "ems", "interval_s": 300, "variants": [{"when": {"version": ">=9.6"}, **var,
                                                         "events": ems["events"]}]}  # fmt: skip
    with pytest.raises(library.TemplateError) as e:
        load(_storage(q))
    assert (e.value.path, e.value.message) == ("queries[0].variants[0]", "unknown key: events")
    # declared on the query: every variant needs the cursor
    no_cur = {k: v for k, v in var.items() if k != "cursor"}
    q = {
        "id": "ems",
        "interval_s": 300,
        "events": ems["events"],
        "variants": [
            {"when": {"version": ">=9.8"}, **var},
            {"when": {"version": ">=9.6,<9.8"}, **no_cur},
        ],
    }
    with pytest.raises(library.TemplateError) as e:
        load(_storage(q))
    assert (e.value.path, e.value.message) == (
        "queries[0].events",
        "events need a cursor on query ems",
    )
    q["variants"][1] = {"when": {"version": ">=9.6,<9.8"}, **var}
    assert load(_storage(q))["queries"][0]["events"]["level"] == "severity"


def test_s2_purge_missing_must_be_bool() -> None:
    sets = _storage()["instance_sets"]
    sets[0]["purge_missing"] = "yes"
    with pytest.raises(library.TemplateError) as e:
        load(_storage(instance_sets=sets))
    assert (e.value.path, e.value.message) == (
        "instance_sets[0].purge_missing",
        "invalid value: must be true or false",
    )


def test_s2_phase_full_is_counted() -> None:
    """`full` is a known, counted phase: a range ending in `full` then `limited` is supported
    until the limited end."""
    from datetime import date

    from netmon.infra.bindings import version as ver

    assert "full" in schema2.SUPPORT_PHASES and "full" in schema2.COUNTED_PHASES
    assert ver.COUNTED_PHASES is schema2.COUNTED_PHASES
    t = load(
        _sv(
            [
                {
                    "range": ">=9.12,<9.13",
                    "phases": [
                        {"phase": "full", "ends": "2026-02-28"},
                        {"phase": "limited", "ends": "2028-02-28"},
                        {"phase": "self_service", "ends": None},
                    ],
                }
            ]
        )
    )
    phases = ver.phases_of(t)
    v = ver.parse_detected("9.12.1", "dotted")[0]
    assert ver.version_status(t, v, date(2027, 6, 1), phases) == "supported"
    assert ver.version_status(t, v, date(2028, 3, 1), phases) == "best_effort"
