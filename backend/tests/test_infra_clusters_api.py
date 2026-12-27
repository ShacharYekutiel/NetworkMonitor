"""[infra-S4] S4-07 the failover-cluster API (api.md § [infra-S4]): feature OFF → 409 everywhere;
the bind body's `cluster` (required for the cluster template, refused elsewhere, the seed never
the cluster device), the dry run read through the seed only (`cluster` block; `cluster: null`
for other templates; nothing stored), apply (the cluster source row, node order from the seed,
the bind-time node choice), `seed_not_cluster_node`; `ClusterSource` list / one (404, 422
`not_cluster_binding`), nodes preview / confirm / unlink, the node order (a permutation, else
422), viewer limits, audit; unbind `devices` only for created nodes; `WinrmHost.cluster_member`
(relation, fact only, neither; filter and sort; statement count per page unchanged) and
`CollectionState.via_device_*`."""

# ruff: noqa: E501
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.api.errors import ApiError
from netmon.infra.collector.interface import QueryResult
from netmon.infra.servers import cluster_bind
from tests.conftest import default_group_id, make_device, requires_db
from tests.test_infra_cluster_nodes import _set_nodes

TPL = "windows_failover_cluster"


@pytest.fixture
async def servers(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_servers"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_servers", None)


async def _q(rt: Any, sql: str, **p: Any) -> list[Any]:
    async with rt.sessionmaker() as s:
        return list((await s.execute(text(sql), p)).all())


async def _exec(rt: Any, sql: str, **p: Any) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(text(sql), p)
        await s.commit()


async def _bind(admin: httpx.AsyncClient, dev: int, tid: str, **body: Any) -> httpx.Response:
    return await admin.post(f"/api/devices/{dev}/bindings", json={"template_id": tid, **body})


@requires_db
async def test_no_area_gate(rt: Any, admin: httpx.AsyncClient) -> None:
    """[1.11 stage D] no area toggle: the routes reach their own validation or lookup."""
    rt.features.values["infra_servers"] = False
    for method, url in (("get", "/api/infra/clusters"), ("get", "/api/infra/clusters/1"),
                        ("get", "/api/infra/clusters/1/nodes/preview"),
                        ("post", "/api/infra/clusters/1/nodes/confirm"),
                        ("post", "/api/infra/clusters/1/nodes/2/unlink"),
                        ("put", "/api/infra/clusters/1/node-order")):  # fmt: skip
        r = await getattr(admin, method)(url, **({} if method == "get" else {"json": {}}))
        assert r.status_code != 409 and r.status_code < 500, (url, r.text)
    rt.features.values.pop("infra_servers", None)


def test_about_and_not_member() -> None:
    ok = QueryResult("cluster", 0, "ok", rows=[{"Name": "CLU1", "Fqdn": "clu1.example.test",
                                                "ClusterFunctionalLevel": "11",
                                                "QuorumType": "NodeAndDiskMajority"}])  # fmt: skip
    os_res = QueryResult("os", 0, "ok", rows=[{"Version": "10.0.20348"}])
    about, err = cluster_bind.about_of(ok, os_res, 3)
    assert err is None and about == {"name": "CLU1", "fqdn": "clu1.example.test",
                                     "functional_level": 11, "quorum_type": "NodeAndDiskMajority",
                                     "os_version": "10.0.20348", "node_count": 3}  # fmt: skip
    for res in (QueryResult("cluster", 0, "ok", rows=[]),
                QueryResult("cluster", 0, "not_present", message="namespace")):  # fmt: skip
        with pytest.raises(ApiError) as e:
            cluster_bind.about_of(res, None, 0)
        assert (e.value.status, e.value.code) == (422, "seed_not_cluster_node")
    about, err = cluster_bind.about_of(QueryResult("cluster", 0, "denied", message="no"), None, 0)
    assert about is None and err["reason"] == "denied"  # type: ignore[index]


def test_about_when_the_cluster_class_is_denied() -> None:
    """Owner finding 1: MSCluster_Cluster is denied to a read-only cluster account. The seed is
    a member when it lists the nodes; `about` then has the cluster device's name, no FQDN or
    functional level, and the quorum type from the core witness resource."""
    denied = QueryResult(
        "cluster", 0, "denied", message="The WMI provider returned an 'access denied' error."
    )
    nodes = QueryResult("nodes", 0, "ok", rows=[{"Name": "N1"}, {"Name": "N2"}])
    res = QueryResult("resources", 0, "ok", rows=[
        {"Name": "Cluster Name", "Type": "Network Name", "CoreResource": True},
        {"Name": "File Share Witness", "Type": "File Share Witness", "CoreResource": True},
        {"Name": "Data", "Type": "Physical Disk", "CoreResource": False},
    ])  # fmt: skip
    os_res = QueryResult("os", 0, "ok", rows=[{"Version": "10.0.20348"}])
    about, err = cluster_bind.about_of(denied, os_res, 2, nodes_res=nodes, resources_res=res,
                                       fallback_name="DAG01")  # fmt: skip
    assert err is None and about == {"name": "DAG01", "fqdn": None, "functional_level": None,
                                     "quorum_type": "File Share Witness",
                                     "os_version": "10.0.20348", "node_count": 2}  # fmt: skip
    disk = QueryResult(
        "resources", 0, "ok", rows=[{"Type": "Physical Disk", "CoreResource": "true"}]
    )
    assert (
        cluster_bind.about_of(denied, None, 2, nodes_res=nodes, resources_res=disk)[0][
            "quorum_type"
        ]
        == "Disk Witness"
    )
    none = QueryResult("resources", 0, "ok", rows=[{"Type": "Network Name", "CoreResource": True}])
    assert (
        cluster_bind.about_of(denied, None, 2, nodes_res=nodes, resources_res=none)[0][
            "quorum_type"
        ]
        == cluster_bind.NO_WITNESS
    )
    assert cluster_bind.about_of(denied, None, 2, nodes_res=nodes)[0]["quorum_type"] is None
    for not_member in (
        QueryResult("nodes", 0, "not_present"),
        QueryResult("nodes", 0, "ok", rows=[]),
    ):
        with pytest.raises(ApiError):
            cluster_bind.about_of(denied, None, 0, nodes_res=not_member)
    about, err = cluster_bind.about_of(
        denied, None, 0, nodes_res=QueryResult("nodes", 0, "timeout")
    )
    assert about is None and err["reason"] == "denied"  # type: ignore[index]
    # a cluster readable with full access: its own QuorumType wins
    ok = QueryResult(
        "cluster", 0, "ok", rows=[{"Name": "C", "QuorumType": "Node and File Share Majority"}]
    )
    assert (
        cluster_bind.about_of(ok, None, 1, resources_res=res)[0]["quorum_type"]
        == "Node and File Share Majority"
    )


def test_preview_warns_when_clussvc_is_not_visible() -> None:
    """Owner finding 3: cluster_service answered ok with 0 rows on a cluster node — ClusSvc's
    own service descriptor hides it from the account. The preview says so (the fix in words)
    instead of a silent 0; nothing when it is listed or the query did not answer."""
    nodes = QueryResult("nodes", 0, "ok", rows=[{"Name": "N1"}])
    hidden = {"nodes": nodes, "cluster_service": QueryResult("cluster_service", 0, "ok", rows=[])}
    (w,) = cluster_bind.extra_warnings(hidden)
    assert "ClusSvc" in w and "sc.exe sdshow ClusSvc" in w and "(A;;CCLCRC;;;" in w
    seen = {
        "nodes": nodes,
        "cluster_service": QueryResult("cluster_service", 0, "ok", rows=[{"Name": "ClusSvc"}]),
    }
    assert cluster_bind.extra_warnings(seen) == []
    assert (
        cluster_bind.extra_warnings(
            {"nodes": nodes, "cluster_service": QueryResult("cluster_service", 0, "denied")}
        )
        == []
    )
    assert (
        cluster_bind.extra_warnings(
            {"cluster_service": QueryResult("cluster_service", 0, "ok", rows=[])}
        )
        == []
    )


def test_created_nodes_dns_suffix() -> None:
    from netmon.infra.servers import cluster as cs

    assert cs._node_host("node2", "clu.corp.example") == "node2.corp.example"
    assert cs._is_dns_name("node1.corp.example") and not cs._is_dns_name("192.0.2.1")
    assert not cs._is_dns_name("node1") and not cs._is_dns_name("2001:db8::1")


@requires_db
async def test_bind_body_dry_run_apply_and_endpoints(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    clu = await make_device(admin, name="clu", host="clu.example.test", infra_kind="service")
    seed = await make_device(admin, name="node1", host="192.0.2.150", infra_kind="server")
    other = await make_device(admin, name="plain", host="192.0.2.151", infra_kind="server")
    # the body: required here, refused elsewhere, the seed never the cluster device
    r = await _bind(admin, clu["id"], TPL)
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "cluster"]
    r = await _bind(admin, other["id"], "windows_server", cluster={"seed_device_id": seed["id"]})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "cluster"]
    r = await _bind(admin, clu["id"], TPL, cluster={"seed_device_id": clu["id"]})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "cluster", "seed_device_id"]
    # dry run: read through the seed only (no credential here: about_error), nothing stored
    r = await _bind(admin, clu["id"], TPL, dry_run=True, cluster={"seed_device_id": seed["id"]})
    assert r.status_code == 200, r.text
    block = r.json()["cluster"]
    assert block["seed_device_id"] == seed["id"] and block["about"] is None
    assert block["about_error"] is not None and block["nodes"] == []
    assert not await _q(rt, "SELECT 1 FROM template_bindings WHERE device_id = :d", d=clu["id"])
    r = await _bind(admin, other["id"], "windows_server", dry_run=True)
    assert r.status_code == 200 and r.json()["cluster"] is None  # always present
    # apply: the source row, the order from the seed, the bind-time choice with its actor
    gid = await default_group_id(admin)
    choice = {"group_id": gid, "overrides": {"node9": "skip"}}
    r = await _bind(admin, clu["id"], TPL, cluster={"seed_device_id": seed["id"], "nodes": choice})
    assert r.status_code == 201, r.text
    bid = int(r.json()["id"])
    src = (await _q(rt, "SELECT * FROM infra_cluster_sources WHERE binding_id = :b", b=bid))[0]
    assert src.node_order == [seed["id"]]
    assert src.pending_nodes["group_id"] == gid and src.pending_nodes["actor"]["type"] == "user"
    # the cluster device is not a server: no WinRM host row for it
    assert not await _q(rt, "SELECT 1 FROM infra_winrm_hosts WHERE device_id = :d", d=clu["id"])
    # ClusterSource
    r = await admin.get("/api/infra/clusters")
    assert [c["binding_id"] for c in r.json()["items"]] == [bid]
    r = await admin.get(f"/api/infra/clusters/{bid}")
    one = r.json()
    assert one["device_id"] == clu["id"] and one["node_order"] == [seed["id"]]
    assert one["nodes"] == [] and one["new_nodes"] == 0 and one["collection"] is None
    assert (await admin.get("/api/infra/clusters/999999")).status_code == 404
    wb = int((await _bind(admin, other["id"], "windows_server")).json()["id"])
    r = await admin.get(f"/api/infra/clusters/{wb}")
    assert r.status_code == 422 and r.json()["error"]["code"] == "not_cluster_binding"
    # nodes: preview, confirm (a viewer may read but not change)
    await _set_nodes(rt, bid, clu["id"], {"node1": True, "node2": True})
    r = await admin.get(f"/api/infra/clusters/{bid}/nodes/preview")
    props = {i["name"]: i["proposed"] for i in r.json()["items"]}
    assert props == {"node1": "link", "node2": "create"}
    r = await admin.post(f"/api/infra/clusters/{bid}/nodes/confirm",
                         json={"group_id": gid, "overrides": {"node2": "link"}})  # fmt: skip
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "overrides", "node2"]
    r = await admin.post(f"/api/infra/clusters/{bid}/nodes/confirm", json={"group_id": gid})
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["created"], out["linked"], out["skipped"]) == (1, 1, 0)
    node2 = next(n["device_id"] for n in out["source"]["nodes"] if n["name"] == "node2")
    # no cluster FQDN was read (MSCluster_Cluster denied to read-only access): the created node
    # takes the DNS suffix of the seed (an address here), else of the cluster device
    host = (await _q(rt, "SELECT host FROM devices WHERE id = :d", d=node2))[0].host
    assert host == "node2.example.test", host
    assert out["source"]["node_order"] == [seed["id"], node2]
    await admin.post("/api/users", json={"username": "vic", "password": "pw-vic-secret",
                                         "role": "viewer"})  # fmt: skip
    async with httpx.AsyncClient(transport=admin._transport, base_url=str(admin.base_url)) as v:  # noqa: SLF001
        r = await v.post("/api/auth/login", json={"username": "vic", "password": "pw-vic-secret"})
        assert r.status_code == 200, r.text
        assert (await v.get(f"/api/infra/clusters/{bid}")).status_code == 200
        assert (await v.get(f"/api/infra/clusters/{bid}/nodes/preview")).status_code == 403
        r = await v.put(f"/api/infra/clusters/{bid}/node-order",
                        json={"device_ids": [node2, seed["id"]]})  # fmt: skip
        assert r.status_code == 403
    # node order: a permutation of the members, else 422
    for bad in ([seed["id"]], [seed["id"], seed["id"]], [seed["id"], node2, other["id"]]):
        r = await admin.put(f"/api/infra/clusters/{bid}/node-order", json={"device_ids": bad})
        assert r.status_code == 422, bad
    r = await admin.put(f"/api/infra/clusters/{bid}/node-order",
                        json={"device_ids": [node2, seed["id"]]})  # fmt: skip
    assert r.status_code == 200 and r.json()["node_order"] == [node2, seed["id"]]
    # WinrmHost.cluster_member and CollectionState.via_device_*
    assert (await _bind(admin, seed["id"], "windows_server")).status_code == 201
    r = await admin.get(f"/api/infra/servers/{seed['id']}")
    assert r.json()["cluster_member"] == {"cluster_device_id": clu["id"], "cluster_name": "clu"}
    await _exec(rt, "UPDATE infra_cluster_sources SET collection_device_id = :n, "
                    "cluster_name = 'CLU1' WHERE binding_id = :b", n=seed["id"], b=bid)  # fmt: skip
    await _exec(rt, "INSERT INTO infra_collection_state (device_id, source, state) "
                    "VALUES (:d, 'winrm', 'ok')", d=clu["id"])  # fmt: skip
    r = await admin.get(f"/api/devices/{clu['id']}/infra/collection")
    st = next(i for i in r.json()["items"] if i["source"] == "winrm")
    assert (st["via_device_id"], st["via_device_name"]) == (seed["id"], "node1")
    one = (await admin.get(f"/api/infra/clusters/{bid}")).json()
    assert one["collection"]["via_device_id"] == seed["id"] and one["cluster"]["name"] == "CLU1"
    assert one["collection_device"] == {"id": seed["id"], "name": "node1"}
    # unlink: only the relation
    r = await admin.post(f"/api/infra/clusters/{bid}/nodes/{seed['id']}/unlink")
    assert r.status_code == 200 and seed["id"] not in r.json()["node_order"]
    assert (
        await admin.post(f"/api/infra/clusters/{bid}/nodes/{seed['id']}/unlink")
    ).status_code == 404  # noqa: E501
    assert await _q(rt, "SELECT 1 FROM devices WHERE id = :d", d=seed["id"])
    rows = await _q(rt, "SELECT action FROM audit_log WHERE action IN "
                        "('infra_cluster.nodes_confirm', 'infra_cluster.node_order', "
                        "'infra_cluster.node_unlink') ORDER BY id")  # fmt: skip
    acts = [r.action for r in rows]
    assert acts == ["infra_cluster.nodes_confirm", "infra_cluster.node_order",
                    "infra_cluster.node_unlink"]  # fmt: skip
    # unbind: `devices` needed while it has node devices; delete removes only created ones
    r = await admin.delete(f"/api/bindings/{bid}", params={"sensors": "delete"})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["query", "devices"]
    r = await admin.delete(
        f"/api/bindings/{bid}", params={"sensors": "delete", "devices": "delete"}
    )
    assert r.status_code == 204, r.text
    assert not await _q(rt, "SELECT 1 FROM devices WHERE id = :d", d=node2)  # created: deleted
    assert await _q(rt, "SELECT 1 FROM devices WHERE id = :d", d=seed["id"])


@requires_db
async def test_winrm_host_cluster_member(rt: Any, servers: httpx.AsyncClient) -> None:
    admin = servers
    clu = await make_device(admin, name="clu2", host="clu2.example.test", infra_kind="service")
    a = await make_device(admin, name="a-node", host="192.0.2.161", infra_kind="server")
    b = await make_device(admin, name="b-fact", host="192.0.2.162", infra_kind="server")
    c = await make_device(admin, name="c-plain", host="192.0.2.163", infra_kind="server")
    for d in (a, b, c):
        assert (await _bind(admin, d["id"], "windows_server")).status_code == 201
    r = await _bind(admin, clu["id"], TPL, cluster={"seed_device_id": a["id"]})
    bid = int(r.json()["id"])
    await _exec(rt, "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                    "binding_id) VALUES (:n, 'member_of', :c, 'winrm', :b)",
                n=a["id"], c=clu["id"], b=bid)  # fmt: skip
    await _exec(rt, "UPDATE template_bindings SET detected_facts = CAST(:f AS jsonb) "
                    "WHERE device_id = :d AND template_id = 'windows_server'",
                f=json.dumps({"cluster_member": True}), d=b["id"])  # fmt: skip
    items = {i["device_name"]: i["cluster_member"]
             for i in (await admin.get("/api/infra/servers")).json()["items"]}  # fmt: skip
    assert items == {
        "a-node": {"cluster_device_id": clu["id"], "cluster_name": "clu2"},
        "b-fact": {"cluster_device_id": None, "cluster_name": None},
        "c-plain": None,
    }
    r = await admin.get("/api/infra/servers", params={"cluster_member": "true"})
    assert [i["device_name"] for i in r.json()["items"]] == ["a-node", "b-fact"]
    r = await admin.get("/api/infra/servers", params={"cluster_member": "false"})
    assert [i["device_name"] for i in r.json()["items"]] == ["c-plain"]
    await _exec(rt, "UPDATE devices SET name = '0-plain' WHERE id = :d", d=c["id"])
    names: list[str] = []
    cursor = None
    while True:  # sorted members first, then by name, across pages
        params: dict[str, Any] = {"sort": "cluster_member", "limit": 1}
        if cursor:
            params["cursor"] = cursor
        page = (await admin.get("/api/infra/servers", params=params)).json()
        names += [i["device_name"] for i in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert names == ["a-node", "b-fact", "0-plain"]
    # the page statement count does not grow with the rows. Counted on the request's own
    # connection only (the one that ran the page statement): the runtime's background work uses
    # other pooled connections and made an engine-wide count flaky (ENV test rule, 7e8f046).
    seen: list[list[tuple[int, str]]] = []

    def count(conn: Any, _cur: Any, stmt: str, *_a: Any) -> None:
        seen[-1].append((id(conn.connection.dbapi_connection), stmt))

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", count)
    try:
        for limit in (1, 1, 3):
            seen.append([])
            r = await admin.get("/api/infra/servers", params={"limit": limit})
            assert r.status_code == 200
    finally:
        event.remove(eng, "before_cursor_execute", count)
    counts: list[int] = []
    for call in seen:
        mine = {
            c
            for c, st in call
            if "FROM infra_winrm_hosts h" in st and st.lstrip().startswith("SELECT")
        }
        assert mine, "the page statement runs on the request's connection"
        counts.append(sum(1 for c, _ in call if c in mine))
    assert counts[1] == counts[2], counts
