"""[infra-F0] F0-01: the schema-1 identity guarantee (data-model § [infra-F0] Service template file
format, "Schema-1 identity guarantee").

`tests/fixtures/templates_schema1_golden.json` was generated from the loader **before** any
schema-2 change and is committed. It holds:

- `builtin`: the normalised form of every shipped schema-1 template, as `load_dir` returns it;
- `user`: the same files loaded from a user folder through `registry.build` (source `user`,
  `overrides_builtin` true), and the merged registry order;
- `errors`: the `(path, message)` the loader reports for a table of broken schema-1 inputs;
- `constants`: the schema-1 key lists (`TOP_KEYS`, `ENTRY_KINDS`, …).

The test re-computes all of it with the current loader and requires deep equality. The fixture is
never regenerated to make a loader change pass: a difference is a schema-1 regression. (To create
it in the first place: `python -m tests.test_templates_schema1_golden --write`.)

[1.8.1 merge] main 1.8.1 shipped three new schema-1 templates (mellanox/mellanox_onyx.yaml,
nvidia_cumulus.yaml, sonic.yaml). Their entries (and the `user` section's counts / order that
follow from them) were computed with main's own loader on main's library, which has no schema-2
change; the 19 earlier entries, `errors` and `constants` were checked identical there and are
unchanged here. The fixture was not rewritten from this branch's loader.
"""

from __future__ import annotations

import copy
import json
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from netmon.templates import library, registry

FIXTURE = Path(__file__).parent / "fixtures" / "templates_schema1_golden.json"
LIB = registry.BUILTIN_DIR

_BASE: dict[str, Any] = {
    "schema": 1,
    "id": "golden_t",
    "name": {"en": "Golden", "he": "זהב"},
    "priority": 40,
    "match": [{"requires_snmp": True, "enterprises": [99999]}],
    "entries": [{"kind": "sensor", "type": "ping", "name": {"en": "Ping"}}],
}


_DROP = object()


def _mut(**kw: Any) -> dict[str, Any]:
    d = copy.deepcopy(_BASE)
    for k, v in kw.items():
        if v is _DROP:
            d.pop(k, None)
        else:
            d[k] = v
    return d


def _entry(**kw: Any) -> dict[str, Any]:
    return _mut(entries=[kw])


# Broken schema-1 inputs. Their (path, message) must never change (schema-1 messages are frozen).
ERROR_CASES: list[tuple[str, Any]] = [
    ("not_a_mapping", ["schema", 1]),
    ("missing_schema", _mut(schema=_DROP)),
    ("schema_zero", _mut(schema=0)),
    # (`schema: 2` is deliberately absent: F0-04a makes the loader accept it.)
    ("schema_bool", _mut(schema=True)),
    ("schema_string", _mut(schema="1")),
    ("unknown_top_key", _mut(requires={"source": "http"})),
    ("unknown_top_key_queries", _mut(queries=[])),
    ("missing_entries", _mut(entries=_DROP)),
    ("bad_id", _mut(id="Bad-Id")),
    ("id_not_stem", _mut(id="other_id")),
    ("name_not_map", _mut(name="x")),
    ("priority_high", _mut(priority=5000)),
    ("priority_bool", _mut(priority=True)),
    ("match_empty", _mut(match=[])),
    ("match_unknown_key", _mut(match=[{"requires_snmp": True, "colour": "red"}])),
    ("entries_empty", _mut(entries=[])),
    ("entry_unknown_kind", _entry(kind="query")),
    ("entry_unknown_key", _entry(kind="sensor", type="ping", name={"en": "P"}, when={})),
    ("sensor_unknown_type", _entry(kind="sensor", type="nope", name={"en": "P"})),
    (
        "sensor_bad_oid",
        _entry(kind="sensor", type="snmp_custom", name={"en": "C"}, config={"oid": "x"}),
    ),
    ("version_zero", _mut(version=0)),
    ("verified_str", _mut(verified="yes")),
    ("vendor_long", _mut(vendor="v" * 65)),
    ("replaces_bad", _mut(replaces="snmp_cpu")),
    ("description_long", _mut(description={"en": "d" * 501})),
]


def _error_of(data: Any) -> list[str]:
    try:
        library.validate_template(data, "golden_t")
    except library.TemplateError as exc:
        return [exc.path, exc.message]
    return ["", "<accepted>"]


def _constants() -> dict[str, Any]:
    names = (
        "SCHEMA_VERSION",
        "TOP_KEYS",
        "RULE_KEYS",
        "ENTRY_KINDS",
        "COMMON_ENTRY",
        "SENSOR_KEYS",
        "INTERFACES_KEYS",
        "TABLE_KEYS",
        "TABLE_FORBIDDEN_CONFIG",
        "BOUNDS",
        "REPLACEABLE_TYPES",
        "TEMPLATE_KEYS_2B2",
        "ENTRY_KEYS_2B2",
        "RULE_KEYS_2B2",
        "DEVICE_CLASSES",
        "CONFIDENCES",
        "OID_SENSOR_TYPES",
        "MAX_FILES",
        "MAX_FILE_BYTES",
        "MAX_NESTING",
        "EXTENSIONS",
    )
    out = {}
    for n in names:
        v = getattr(library, n)
        out[n] = sorted(v) if isinstance(v, dict) else v  # ENTRY_KINDS: kind -> validator
    return out


def snapshot() -> dict[str, Any]:
    """Everything the golden fixture pins, computed with the current loader (JSON-normalised)."""
    builtin, errors = library.load_dir(LIB, "builtin")
    assert errors == [], errors
    # [infra-S1] schema-1 only: the shipped schema-2 templates (library/vmware) have their own
    # tests; the registry keeps them apart (`service_templates`)
    builtin = [t for t in builtin if t.get("schema") != 2]
    with tempfile.TemporaryDirectory() as tmp:
        user_root = Path(tmp) / "templates"
        # schema-1 only: the schema-2 folders stay out
        # [infra-S3] S3-11 generic/http_paths.yaml is schema 2 too
        # [infra-S6] S6-04 generic/exchange_endpoints.yaml likewise
        # [1.11 stage E] library/linux and library/hardware are schema 2 only
        schema2_dirs = shutil.ignore_patterns(
            "vmware",
            "netapp",
            "microsoft",
            "linux",
            "hardware",
            "http_paths.yaml",
            "exchange_endpoints.yaml",
        )
        shutil.copytree(LIB, user_root, ignore=schema2_dirs)
        reg = registry.build(LIB, user_root)
    user = {
        "templates": reg.templates,
        "errors": reg.errors,
        "builtin_count": reg.builtin_count,
        "user_count": reg.user_count,
        "overridden": reg.overridden,
        "order": [t["id"] for t in reg.templates],
    }
    out = {
        "builtin": builtin,
        "user": user,
        "errors": {name: _error_of(data) for name, data in ERROR_CASES},
        "constants": _constants(),
    }
    return json.loads(json.dumps(out, ensure_ascii=False, sort_keys=True))


@pytest.fixture(scope="module")
def golden() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def current() -> dict[str, Any]:
    return snapshot()


def test_every_shipped_schema1_template_is_identical(
    golden: dict[str, Any], current: dict[str, Any]
) -> None:
    assert [t["id"] for t in current["builtin"]] == [t["id"] for t in golden["builtin"]]
    for now, then in zip(current["builtin"], golden["builtin"], strict=True):
        assert now == then, now["id"]


def test_user_source_load_is_identical(golden: dict[str, Any], current: dict[str, Any]) -> None:
    assert current["user"] == golden["user"]


def test_schema1_error_messages_unchanged(golden: dict[str, Any], current: dict[str, Any]) -> None:
    assert set(current["errors"]) == set(golden["errors"])
    for name, got in current["errors"].items():
        assert got == golden["errors"][name], name


def test_schema1_constants_unchanged(golden: dict[str, Any], current: dict[str, Any]) -> None:
    assert current["constants"] == golden["constants"]


def test_fixture_covers_every_shipped_file(golden: dict[str, Any]) -> None:
    files = {rel for rel, _ in library.template_files(LIB)}
    schema2_files = {  # [infra-S1] / [infra-S2] S2-08
        "vmware/vmware_vcenter.yaml",
        "vmware/vmware_esxi_host.yaml",
        "netapp/netapp_ontap.yaml",
        "microsoft/windows_server.yaml",  # [infra-S3] S3-05
        "microsoft/windows_app_generic.yaml",
        "generic/http_paths.yaml",  # [infra-S3] S3-11
        "microsoft/windows_failover_cluster.yaml",  # [infra-S4] S4-03
        "microsoft/mssql_instance.yaml",  # [infra-S5] S5-05
        "microsoft/mssql_ag.yaml",
        "microsoft/exchange_server.yaml",  # [infra-S6] S6-04
        "microsoft/exchange_org.yaml",
        "generic/exchange_endpoints.yaml",
        "microsoft/sharepoint_server.yaml",  # [infra-S7] S7-04
        "microsoft/sharepoint_farm.yaml",
        "microsoft/hyperv_host.yaml",  # [1.11 stage E]
        "linux/linux_server.yaml",
        "hardware/redfish_bmc.yaml",
        "hardware/ipmi_bmc.yaml",
    }
    assert {t["file"] for t in golden["builtin"]} == files - schema2_files
    assert all(t["source"] == "builtin" for t in golden["builtin"])


if __name__ == "__main__":  # pragma: no cover - fixture creation (F0-01 only)
    if "--write" not in sys.argv:
        raise SystemExit("usage: python -m tests.test_templates_schema1_golden --write")
    FIXTURE.write_text(
        json.dumps(snapshot(), ensure_ascii=False, sort_keys=True, indent=1) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {FIXTURE}")
