"""[infra-S5] QA4 S5-Q1 defect: `mssql_instance` v2 declares the `host` and `ag_listeners` queries
as facts, so the collector runs them after the bind (no sensor or set reads them); the instance's
host OS comes from the `host` row (as the connection test reads it); v1 → v2 adds only the facts
(the upgrade only adds). The end-to-end proof is tests/test_infra_sql_e2e.py
(test_host_os_from_the_host_query, test_ag_offer_after_collection_and_ag_device)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml

from netmon.infra.collector.interface import QueryResult
from netmon.infra.sql import store
from netmon.templates import library, schema2

LIB = Path(__file__).resolve().parents[1] / "netmon/templates/library/microsoft"
PREV = Path(__file__).resolve().parent / "fixtures/templates_infra/previous"


def _load(path: Path) -> dict[str, Any]:
    return library.validate_template(
        yaml.safe_load(path.read_text(encoding="utf-8")),
        "mssql_instance",
        schema2.LoadContext(source="shipped"),
    )


def test_v2_declares_the_facts_and_only_adds() -> None:
    v1 = _load(PREV / "mssql_instance-v1.yaml")  # as shipped before (a fixture, never git show)
    v2 = _load(LIB / "mssql_instance.yaml")
    assert (v1["version"], v2["version"]) == (1, 2)
    assert v2["facts"] == [
        {"fact": "sql_host_info", "query": "host", "op": "rows"},
        {"fact": "sql_ag_listeners", "query": "ag_listeners", "op": "rows"},
    ]
    assert "facts" not in v1
    strip = {"version", "facts"}
    assert {k: v for k, v in v1.items() if k not in strip} == {
        k: v for k, v in v2.items() if k not in strip
    }  # nothing else changed: no new statement, the SQL catalog is the same


def test_the_planner_runs_the_fact_queries() -> None:
    from netmon.infra.collector.interface import DeviceRef
    from netmon.infra.collector.runtime import plan_binding

    snap = _load(LIB / "mssql_instance.yaml")
    from netmon.infra.bindings import resolve

    full = resolve.resolve(snap, resolve.validate_params(snap, {}))
    b = SimpleNamespace(
        id=1, resolved=full, variant_choice={"host": 0, "ag_listeners": 0}, device_id=1,
        object_ref=None, via_binding_id=None, detected_version="15.0.4385.2", detected_facts={},
        params={}, template_id="mssql_instance", state="active",
    )  # fmt: skip
    units = plan_binding(b, [], DeviceRef(1, "sql1", "192.0.2.80", "server"))
    ids = {u.query.query_id for u in units}
    assert {"host", "ag_listeners"} <= ids


def _row(**kw: Any) -> dict[str, Any]:
    return {"product_version": "15.0.4385.2", "edition": "Developer", "engine_edition": 3, **kw}


def test_host_os_merged_as_conntest_does() -> None:
    linux = QueryResult("host", 1, "ok", rows=[{"host_platform": "Linux"}])
    windows = QueryResult("host", 1, "ok", rows=[{"host_platform": "Windows"}])
    older = QueryResult("host", 1, "unsupported_version")
    failed = QueryResult("host", 1, "timeout")
    assert store.with_host(store.about_of(_row()), linux)["host_os"] == "Linux"
    assert store.with_host(store.about_of(_row()), windows)["host_os"] == "Windows"
    assert store.with_host(store.about_of(_row()), older)["host_os"] == "Windows"
    assert store.with_host(store.about_of(_row()), failed)["host_os"] is None  # stays as stored
    assert store.with_host(store.about_of(_row()), None)["host_os"] is None
    old = store.about_of(_row(product_version="13.0.5026.0"))
    assert store.with_host(old, None)["host_os"] == "Windows"  # 2016: the query never runs
    assert store.with_host(None, linux) is None
    cols = store.columns_of(store.with_host(store.about_of(_row()), linux), "standalone")
    assert cols["host_os"] == "Linux"
