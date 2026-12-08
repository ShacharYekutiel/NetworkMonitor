"""[infra-S5] S5-06 an SQL Server FCI's owner node from the S4 cluster binding (architecture
§ IT.10.9): the named cross-binding matcher `cluster_role` (S2-15 engine) — the instance's
virtual network name (`machine_name`) ↔ the cluster's `Network Name` resource — and the owner
node shown on `SqlSource.fci_owner_node`, never read from SQL Server. It follows a role move on
the cluster binding; principal visibility as S2-15 (a reader who sees no cluster group gets
null); the cluster feature OFF → null; no TDS connection is made for it."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.views import backed_by as bb
from netmon.infra.views import engine
from tests.conftest import default_group_id, make_device, requires_db
from tests.schema2_cases import error_of, load, mut


# ------------------------------------------------------------------ pure
@pytest.mark.parametrize(
    ("v", "want"),
    [("SQLVNN1", "sqlvnn1"), ("sqlvnn1.corp.example.", "sqlvnn1"), ("  ", None), (5, None)],
)
def test_normalise_name(v: Any, want: str | None) -> None:
    assert bb.normalise_name(v) == want


@pytest.mark.parametrize(
    ("name", "want"),
    [("SQL Network Name (SQLVNN1)", "sqlvnn1"), ("SQLVNN1", "sqlvnn1"),
     ("Cluster Name", "cluster name"), ("x (y.corp.example)", "y"), (None, None)],
)  # fmt: skip
def test_network_name_of(name: Any, want: str | None) -> None:
    assert bb.network_name_of(name) == want


def test_pick_cluster_role() -> None:
    res = [
        (3, "SQL Network Name (SQLVNN1)", "Network Name"),
        (1, "SQL Server (MSSQLSERVER)", "SQL Server"),  # another type: never
        (7, "Cluster Name", "Network Name"),
        (9, "sqlvnn1", "network name"),
    ]
    assert bb.pick_cluster_role("SQLVNN1", res) == bb.Pick(3, True)  # two carry it: first id
    assert bb.pick_cluster_role("sqlvnn2", res) == bb.Pick(None, False)
    assert bb.pick_cluster_role(None, res) == bb.Pick(None, False)
    assert bb.pick_cluster_role("SQLVNN1", res[:2]) == bb.Pick(3, False)


def test_loader_cluster_role_needs_machine_name() -> None:
    base = mut({"views.0.backed_by": {"template": "windows_failover_cluster",
                                      "match": "cluster_role"}})  # fmt: skip
    path, msg = error_of(base, "shipped")
    assert msg == "backed_by cluster_role needs attributes machine_name on set items"
    ok = mut(
        {
            "instance_sets.0.attributes": ["state", "size", "free", "machine_name"],
            "queries.1.variants.0.extract.4": {"field": "machine_name", "json_pointer": "/m"},
            "queries.1.variants.1.extract.2": {"field": "machine_name", "json_pointer": "/m"},
        },
        base,
    )
    t = load(ok, "shipped")
    assert t["views"][0]["backed_by"] == {
        "template": "windows_failover_cluster", "match": "cluster_role",
    }  # fmt: skip


# ------------------------------------------------------------------ the database lookup
async def _x(rt: Any, sql: str, **p: Any) -> Any:
    async with rt.sessionmaker() as session:
        res = await session.execute(text(sql), p)
        out = list(res) if res.returns_rows else None
        await session.commit()
        return out


async def _cluster(rt: Any, device_id: int, resources: list[dict[str, Any]]) -> list[int]:
    """A windows_failover_cluster binding with rows in its `resources` set (the engine reads
    rows only; the S4 collection that writes them is tested in S4)."""
    bid = (
        await _x(
            rt,
            "INSERT INTO template_bindings (device_id, template_id, template_version, "
            "template_source, instance_key, params, resolved, resolved_digest) VALUES "
            "(:d, 'windows_failover_cluster', 1, 'builtin', '', '{}', '{\"queries\": []}', "
            "repeat('c', 64)) RETURNING id",
            d=device_id,
        )
    )[0].id
    sid = (
        await _x(
            rt,
            "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, max_instances, "
            "missing_policy) VALUES (:b, :d, 'resources', 500, 'warning') RETURNING id",
            b=bid,
            d=device_id,
        )
    )[0].id
    ids = []
    for i, r in enumerate(resources):
        ids.append(
            (
                await _x(
                    rt,
                    "INSERT INTO infra_instances (set_id, key, label, attributes, present, "
                    "first_seen, last_seen) VALUES (:s, :k, :l, CAST(:a AS jsonb), true, now(), "
                    "now()) RETURNING id",
                    s=sid,
                    k=f"r{i}",
                    l=r["Name"],
                    a=json.dumps(r),
                )
            )[0].id
        )
    return ids


@requires_db
async def test_owner_node_follows_the_role(rt: Any, admin: httpx.AsyncClient) -> None:
    root = await default_group_id(admin)
    far = (await admin.post("/api/groups", json={"name": "FarC", "parent_id": root})).json()["id"]
    clu = await make_device(admin, name="clu-fci", host="192.0.2.80", infra_kind="service",
                            group_id=far)  # fmt: skip
    ids = await _cluster(
        rt,
        clu["id"],
        [
            {"Name": "SQL Network Name (SQLVNN1)", "Type": "Network Name", "OwnerNode": "node1",
             "OwnerGroup": "SQL Server (MSSQLSERVER)", "State": 2},
            {"Name": "Cluster Name", "Type": "Network Name", "OwnerNode": "node2",
             "OwnerGroup": "Cluster Group", "State": 2},
            {"Name": "SQL Server (MSSQLSERVER)", "Type": "SQL Server", "OwnerNode": "node1",
             "OwnerGroup": "SQL Server (MSSQLSERVER)", "State": 2},
        ],
    )  # fmt: skip
    rt.features.values["infra_servers"] = True
    try:
        everyone = engine.Reader.of(None, rt.features.enabled)
        async with rt.sessionmaker() as session:
            got = await engine.fci_owner_nodes(
                session, {11: "SQLVNN1", 12: "sqlvnn1.corp.example", 13: "OTHER"}, everyone
            )
        assert got == {11: "node1", 12: "node1"}
        # the role moves to node3 on the cluster binding: the next read follows it
        await _x(
            rt,
            "UPDATE infra_instances SET attributes = jsonb_set(attributes, '{OwnerNode}', "
            "'\"node3\"') WHERE id = :i",
            i=ids[0],
        )
        async with rt.sessionmaker() as session:
            assert await engine.fci_owner_nodes(session, {11: "SQLVNN1"}, everyone) == {11: "node3"}
            # visibility: a reader who sees only another group gets nothing
            narrow = engine.Reader.of([root], rt.features.enabled)
            assert await engine.fci_owner_nodes(session, {11: "SQLVNN1"}, narrow) == {}
            assert await engine.fci_owner_nodes(session, {}, everyone) == {}
        # the cluster feature OFF: null
        rt.features.values["infra_servers"] = False
        async with rt.sessionmaker() as session:
            assert await engine.fci_owner_nodes(session, {11: "SQLVNN1"}, everyone) == {}
    finally:
        rt.features.values.pop("infra_servers", None)


def test_mssql_instance_shows_the_owner_node() -> None:
    """The template's `instance` view links through `cluster_role` to the S4 cluster template
    and shows its `OwnerNode` (the set's `machine_name` is the source attribute)."""
    import yaml

    from netmon.templates import library, schema2
    from netmon.templates.registry import BUILTIN_DIR

    data = yaml.safe_load((BUILTIN_DIR / "microsoft" / "mssql_instance.yaml").read_text("utf-8"))
    t = library.validate_template(data, "mssql_instance", schema2.LoadContext(source="shipped"))
    sets = {s["id"]: s for s in t["instance_sets"]}
    assert sets["instance"]["query"] == "about" and "machine_name" in sets["instance"]["attributes"]
    view = next(v for v in t["views"] if v["id"] == "instance")
    assert view["backed_by"] == {"template": "windows_failover_cluster", "match": "cluster_role"}
    fields = [c["field"] for c in view["columns"]]
    assert "backed_by.attr.OwnerNode" in fields and "backed_by.device" in fields
    # never read from SQL Server: no query of the template names the cluster's owner node
    for q in t["queries"]:
        for part in q.get("variants") or [q]:
            assert "ownernode" not in part["fields"]["statement"].lower()
