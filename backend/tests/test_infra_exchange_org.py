"""[infra-S6] S6-06 / S6-09 / S6-10 the organisation side: the server rows and device matching
(DNS name, short name, ambiguous never linked), the `exchange` preview block, the members
preview from the **stored** `servers` set (no remote call) and the confirm (`member_of`,
source `ldap`; `422 unknown_server`), `ExchangeOrg` / `ExchangeCmdlets`, the option-B opt-in
(both toggles + confirm + a psrp credential; the privilege check first; audit
`infra_exchange.cmdlets_on` / `_off`), accept / withdraw, the gates, the runtime's option-B
gate and its member list (NL-1, retry pause), and NL-3 (no secret in answers or audit)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.exchange import conntest
from netmon.infra.exchange import org as xorg
from tests.conftest import default_group_id, make_device, requires_db

PW = "psrp-pw-for-tests-only"  # test credential, never a real one
PSRP = {"username": "svc@CORP.EXAMPLE", "password": PW, "realm": "CORP.EXAMPLE"}
DIGEST = "e" * 64


# ---------------------------------------------------------------- pure
def test_server_rows_and_versions() -> None:
    assert xorg.version_of_serial("Version 15.2 (Build 32562.17)") == "15.2.2562.17"
    assert xorg.version_of_serial(["Version 15.1 (Build 32507.6)"]) == "15.1.2507.6"
    assert xorg.version_of_serial("15.2.1748.10") == "15.2.1748.10"
    assert xorg.version_of_serial("garbage") is None
    assert (
        xorg.dns_of(["ncacn_vns_spp:EX1", "ncacn_ip_tcp:EX1.Corp.Example."]) == "ex1.corp.example"
    )
    assert xorg.dns_of('["ncacn_ip_tcp:ex2.corp.example"]') == "ex2.corp.example"
    assert xorg.roles_of(2 | 4) == ["Mailbox", "ClientAccess"]
    rows = xorg.server_rows([
        {"name": "EX2", "networkAddress": ["ncacn_ip_tcp:ex2.corp.example"],
         "serialNumber": "Version 15.2 (Build 32562.17)", "msExchCurrentServerRoles": 2},
        {"name": "EX1", "dns_name": "EX1.corp.example", "version": "15.2.2562.17",
         "roles": ["Mailbox"], "dag": "DAG1",
         "objectGUID": "0f8fad5b-d9cb-469f-a165-70867728950e"},
        {"cn": None},
    ])  # fmt: skip
    assert [r["name"] for r in rows] == ["EX1", "EX2"]
    assert rows[0]["dns_name"] == "ex1.corp.example" and rows[0]["dag"] == "DAG1"
    assert rows[1]["version"] == "15.2.2562.17" and rows[1]["roles"] == ["Mailbox"]
    assert xorg.versions_seen(rows) == [{"version": "15.2.2562.17", "servers": 2}]


def test_preview_dag_from_the_live_link() -> None:
    """[infra-S6] QA6's 64a7d4b defect (B11): a live `servers` read carries the DAG's DN in
    `msExchMDBAvailabilityGroupLink` (no `dag` key); the bind preview derives the DAG's name as
    the collection side does (`join.cn_of`), so each server names its DAG and each DAG counts
    its servers."""
    dag = "CN={},CN=Database Availability Groups,CN=QA-ExOrg,CN=Microsoft Exchange,CN=Services"
    servers = xorg.server_rows([
        {"name": "EX1", "msExchMDBAvailabilityGroupLink": dag.format("DAG-A")},
        {"name": "EX2", "msExchMDBAvailabilityGroupLink": [dag.format("DAG-A")]},
        {"name": "EX3", "msExchMDBAvailabilityGroupLink": None},
        {"name": "EX4", "dag": "DAG-B", "msExchMDBAvailabilityGroupLink": dag.format("DAG-A")},
    ])  # fmt: skip
    assert {s["name"]: s["dag"] for s in servers} == {
        "EX1": "DAG-A", "EX2": "DAG-A", "EX3": None, "EX4": "DAG-B",  # a stored `dag` is kept
    }  # fmt: skip
    dags = xorg.dag_rows([{"name": "DAG-A"}, {"name": "dag-b"}, {"name": "DAG-C"}], servers)
    assert dags == [
        {"name": "DAG-A", "servers": 2}, {"name": "dag-b", "servers": 1},
        {"name": "DAG-C", "servers": 0},
    ]  # fmt: skip


def test_match_rules() -> None:
    dev = SimpleNamespace
    devices = [
        dev(id=1, name="ex1", host="10.0.0.1"),
        dev(id=2, name="mail", host="ex2.corp.example"),
        dev(id=3, name="ex3.lab", host="10.0.0.3"),
        dev(id=4, name="ex3.prod", host="10.0.0.4"),
    ]
    servers = [
        {"name": "EX1", "dns_name": "ex1.corp.example"},
        {"name": "EX2", "dns_name": "ex2.corp.example"},
        {"name": "EX3", "dns_name": "ex3.corp.example"},
        {"name": "EX4", "dns_name": "ex4.corp.example"},
    ]
    out = {r["name"]: r for r in xorg.match(servers, devices)}
    assert (out["EX1"]["action"], out["EX1"]["device_id"]) == ("link", 1)  # short name
    assert (out["EX2"]["action"], out["EX2"]["device_id"]) == ("link", 2)  # DNS name
    assert out["EX3"]["action"] == "skip" and out["EX3"]["device_id"] is None  # ambiguous
    assert [c["device_id"] for c in out["EX3"]["candidates"]] == [3, 4]
    # no device: skipped by default (owner decision), never a guessed candidate or a warning
    assert out["EX4"]["action"] == "skip" and out["EX4"]["candidates"] == []
    assert out["EX4"]["device_id"] is None and out["EX4"]["warning_l10n"] is None


def test_preview_block_from_results() -> None:
    ok = SimpleNamespace
    guid = "0f8fad5b-d9cb-469f-a165-70867728950e"
    results = {
        "org": ok(status="ok", rows=[{"name": "Contoso", "objectGUID": guid}]),
        "servers": ok(status="ok", rows=[{"name": "EX1", "dns_name": "ex1.corp.example",
                                          "version": "15.2.2562.17", "dag": "DAG1"}]),
        "dags": ok(status="ok", rows=[{"name": "DAG1"}]),
        "databases": ok(status="ok", rows=[{"name": "DB1"}, {"name": "DB2"}]),
    }  # fmt: skip
    snap = {"template": {"id": "exchange_org", "version": 1}, "instance_sets": []}
    block = xorg.preview_block(snap, results, [], 100, 5000)
    assert block["org"] == {"name": "Contoso", "guid": guid} and block["org_error"] is None
    assert block["dags"] == [{"name": "DAG1", "servers": 1}] and block["databases"] == 2
    assert block["servers"][0]["action"] == "skip"  # no device: not added unless chosen
    assert block["versions"][0]["version"] == "15.2.2562.17"
    failed = xorg.preview_block(
        snap, {"org": ok(status="error", rows=[], message="bind: the directory refused it")},
        [], 100, 5000,
    )  # fmt: skip
    assert failed["org"] is None and failed["org_error"]["step"] == "bind"
    assert failed["warnings"]


# ---------------------------------------------------------------- API fixtures
@pytest.fixture
async def infra(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    rt.features.values["infra_mgmt_cmdlets"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)
        rt.features.values.pop("infra_mgmt_cmdlets", None)


@pytest.fixture
def no_wire(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every way out to a directory or a server is a recorder: a list that must stay empty."""
    calls: list[Any] = []

    async def fail(*a: Any, **k: Any) -> Any:
        calls.append(a)
        raise AssertionError("no remote call expected")

    from netmon.infra.ldap import session as lsess

    monkeypatch.setattr(lsess, "connect_secret", fail)
    monkeypatch.setattr(xorg, "read_queries", fail)
    return calls


async def _org(rt: Any, infra: httpx.AsyncClient, name: str) -> dict[str, Any]:
    """An organisation device with an `exchange_org` binding, its row and a stored `servers`
    set (two servers; one matches an existing device by DNS name)."""
    org = await make_device(infra, name=f"org-{name}")
    ex1 = await make_device(infra, name=f"mail-{name}", host=f"ex1-{name}.corp.example")
    async with rt.sessionmaker() as s:
        bid = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'exchange_org', 1, "
                    "'builtin', CAST(:r AS jsonb), repeat('a', 64)) RETURNING id"
                ),
                {"d": org["id"], "r": json.dumps({"template": {"id": "exchange_org",
                                                                "version": 1}})},
            )
        ).scalar_one()  # fmt: skip
        await s.execute(
            text("INSERT INTO infra_exchange_orgs (binding_id, org_name) VALUES (:b, 'Contoso')"),
            {"b": bid},
        )
        sid = (
            await s.execute(
                text(
                    "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, "
                    "max_instances, missing_policy) VALUES (:b, :d, 'servers', 100, 'warning') "
                    "RETURNING id"
                ),
                {"b": bid, "d": org["id"]},
            )
        ).scalar_one()
        ver = "15.2.2562.17"
        for key, label, attrs in (
            ("g1", f"EX1-{name}", {"dns_name": f"ex1-{name}.corp.example", "version": ver}),
            ("g2", f"EX2-{name}", {"dns_name": f"ex2-{name}.corp.example", "version": ver}),
        ):
            await s.execute(
                text(
                    "INSERT INTO infra_instances (set_id, key, label, attributes, first_seen, "
                    "last_seen) VALUES (:s, :k, :l, CAST(:a AS jsonb), now(), now())"
                ),
                {"s": sid, "k": key, "l": label, "a": json.dumps(attrs)},
            )
        await s.commit()
    return {"org": org, "ex1": ex1, "binding": int(bid), "name": name}


# ---------------------------------------------------------------- members
@requires_db
async def test_members_preview_and_confirm(
    rt: Any, infra: httpx.AsyncClient, viewer: httpx.AsyncClient, no_wire: list[Any]
) -> None:
    o = await _org(rt, infra, "m1")
    url = f"/api/infra/exchange/{o['binding']}/members"
    r = await infra.get(f"{url}/preview")
    assert r.status_code == 200, r.text
    items = {i["name"]: i for i in r.json()["items"]}
    assert items["EX1-m1"]["action"] == "link" and items["EX1-m1"]["device_id"] == o["ex1"]["id"]
    # unmatched → proposed `skip` (owner decision); the admin chooses `create` explicitly below
    assert items["EX2-m1"]["action"] == "skip" and items["EX2-m1"]["version"] == "15.2.2562.17"
    assert (await viewer.get(f"{url}/preview")).status_code == 403
    # an item not in the current preview: nothing written
    r = await infra.post(url, json={"items": [{"server": "EX9", "action": "create"}]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_server"
    # never a device that is not one of the server's matches
    r = await infra.post(url, json={"items": [{"server": "EX1-m1", "action": "link",
                                               "device_id": o["org"]["id"]}]})  # fmt: skip
    assert r.status_code == 422
    r = await infra.post(
        url,
        json={"items": [{"server": "EX1-m1", "action": "link"},
                        {"server": "EX2-m1", "action": "create"}]},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json() == {"linked": 1, "created": 1, "bound": 0, "skipped": 0}
    async with rt.sessionmaker() as s:
        rel = (
            (
                await s.execute(
                    text(
                        "SELECT from_device_id FROM infra_relations WHERE to_device_id = :o "
                        "AND kind = 'member_of' AND source = 'ldap' ORDER BY from_device_id"
                    ),
                    {"o": o["org"]["id"]},
                )
            )
            .scalars()
            .all()
        )
        created = (
            await s.execute(
                text("SELECT created_members FROM infra_exchange_orgs WHERE binding_id = :b"),
                {"b": o["binding"]},
            )
        ).scalar_one()
        kinds = (
            (
                await s.execute(
                    text("SELECT infra_kind FROM devices WHERE id = ANY(:d)"), {"d": list(rel)}
                )
            )
            .scalars()
            .all()
        )
    assert len(rel) == 2 and o["ex1"]["id"] in rel and len(created) == 1
    assert set(kinds) == {"server"}
    org = (await infra.get(f"/api/infra/exchange/{o['binding']}")).json()
    assert {m["name"] for m in org["members"]} == {o["ex1"]["name"], "EX2-m1"}
    rows = (await infra.get("/api/audit", params={"page_size": 50})).json()
    assert "infra_exchange.members" in {i["action"] for i in rows["items"]}
    assert no_wire == []


@requires_db
async def test_members_unmatched_default_skip_creates_nothing(
    rt: Any, infra: httpx.AsyncClient, no_wire: list[Any]
) -> None:
    """Owner decision: an unmatched server is proposed `skip`. Sending the preview's own
    proposal back links the match and adds nothing (counts link 1 · create 0 · skip 1); only an
    explicit `create` on that row creates its device afterwards."""
    o = await _org(rt, infra, "k1")
    url = f"/api/infra/exchange/{o['binding']}/members"
    items = (await infra.get(f"{url}/preview")).json()["items"]
    proposed = {i["name"]: i["action"] for i in items}
    assert proposed == {"EX1-k1": "link", "EX2-k1": "skip"}
    acts = [{"server": i["name"], "action": i["action"]} for i in items]
    assert [a["action"] for a in acts].count("create") == 0
    r = await infra.post(url, json={"items": acts})
    assert r.status_code == 200, r.text
    assert r.json() == {"linked": 1, "created": 0, "bound": 0, "skipped": 1}
    assert await _member_ids(rt, o["org"]["id"]) == [o["ex1"]["id"]]
    async with rt.sessionmaker() as s:
        n = (
            await s.execute(text("SELECT count(*) FROM devices WHERE name = 'EX2-k1'"))
        ).scalar_one()
    assert n == 0
    # the skipped server is still offered (unmatched → skip again) and an explicit create adds it
    again = {i["name"]: i["action"] for i in (await infra.get(f"{url}/preview")).json()["items"]}
    assert again["EX2-k1"] == "skip"
    r = await infra.post(url, json={"items": [{"server": "EX2-k1", "action": "create"}]})
    assert r.status_code == 200, r.text
    assert r.json() == {"linked": 0, "created": 1, "bound": 0, "skipped": 0}
    assert len(await _member_ids(rt, o["org"]["id"])) == 2
    assert no_wire == []


async def _group_of(rt: Any, device_id: int) -> int:
    async with rt.sessionmaker() as s:
        return int(
            (
                await s.execute(
                    text("SELECT group_id FROM devices WHERE id = :d"), {"d": device_id}
                )
            ).scalar_one()
        )


async def _member_ids(rt: Any, org_id: int) -> list[int]:
    async with rt.sessionmaker() as s:
        rows = await s.execute(
            text(
                "SELECT from_device_id FROM infra_relations WHERE to_device_id = :o "
                "AND kind = 'member_of' ORDER BY from_device_id"
            ),
            {"o": org_id},
        )
        return [int(x) for x in rows.scalars().all()]


@requires_db
async def test_members_create_group_default_is_the_org_devices_group(
    rt: Any, infra: httpx.AsyncClient, no_wire: list[Any]
) -> None:
    """A `create` item without `group_id` goes to the organisation device's group (api.md S6
    members row), never to another group the server picks; with `group_id` → that group."""
    o = await _org(rt, infra, "g1")
    url = f"/api/infra/exchange/{o['binding']}/members"
    org_grp = (await infra.post("/api/groups", json={"name": "ex-org-grp-g1"})).json()["id"]
    other = (await infra.post("/api/groups", json={"name": "ex-other-grp-g1"})).json()["id"]
    r = await infra.patch(f"/api/devices/{o['org']['id']}", json={"group_id": org_grp})
    assert r.status_code == 200, r.text
    assert org_grp != await default_group_id(infra)
    # no group_id: the organisation device's group
    r = await infra.post(url, json={"items": [{"server": "EX2-g1", "action": "create"}]})
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 1
    (new,) = await _member_ids(rt, o["org"]["id"])
    assert await _group_of(rt, new) == org_grp
    # an explicit group_id is kept (a second organisation, same read)
    o2 = await _org(rt, infra, "g2")
    r = await infra.patch(f"/api/devices/{o2['org']['id']}", json={"group_id": org_grp})
    assert r.status_code == 200, r.text
    url2 = f"/api/infra/exchange/{o2['binding']}/members"
    r = await infra.post(
        url2, json={"items": [{"server": "EX2-g2", "action": "create", "group_id": other}]}
    )
    assert r.status_code == 200, r.text
    (new2,) = await _member_ids(rt, o2["org"]["id"])
    assert await _group_of(rt, new2) == other
    assert no_wire == []


@requires_db
async def test_members_create_unknown_group_is_422(
    rt: Any, infra: httpx.AsyncClient, no_wire: list[Any]
) -> None:
    """An unknown `group_id` on a `create` item → `422` at that item (was a 500 from the
    foreign key), nothing written."""
    o = await _org(rt, infra, "u1")
    url = f"/api/infra/exchange/{o['binding']}/members"
    r = await infra.post(
        url,
        json={"items": [{"server": "EX1-u1", "action": "link"},
                        {"server": "EX2-u1", "action": "create", "group_id": 999_999_999}]},
    )  # fmt: skip
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert err["details"][0]["loc"] == ["body", "items", 1, "group_id"]
    assert await _member_ids(rt, o["org"]["id"]) == []
    assert no_wire == []


@requires_db
async def test_gates_and_not_exchange(rt: Any, admin: httpx.AsyncClient) -> None:
    d = await make_device(admin, name="gate-x")
    for method, path in (("GET", "/api/infra/exchange"), ("GET", "/api/infra/exchange/1"),
                         ("GET", "/api/infra/exchange/1/members/preview"),
                         ("PUT", "/api/infra/exchange/1/cmdlets")):  # fmt: skip
        r = await admin.request(method, path, json={} if method == "PUT" else None)
        assert r.status_code == 409, (path, r.text)
        assert r.json()["error"]["details"] == [{"feature": "infra_applications"}]
    rt.features.values["infra_applications"] = True
    try:
        async with rt.sessionmaker() as s:
            bid = (
                await s.execute(
                    text(
                        "INSERT INTO template_bindings (device_id, template_id, "
                        "template_version, template_source, resolved, resolved_digest) "
                        "VALUES (:d, 'mssql_instance', 1, 'builtin', '{}', repeat('a', 64)) "
                        "RETURNING id"
                    ),
                    {"d": d["id"]},
                )
            ).scalar_one()
            await s.commit()
        for path in (f"/api/infra/exchange/{bid}", f"/api/infra/exchange/{bid}/members/preview"):
            r = await admin.get(path)
            assert r.status_code == 422 and r.json()["error"]["code"] == "not_exchange_binding"
        assert (await admin.get("/api/infra/exchange/999999")).status_code == 404
        # cmdlets toggle OFF: enabling names it
        r = await admin.put(f"/api/infra/exchange/{bid}/cmdlets", json={"enabled": True})
        assert r.status_code in (409, 422)
    finally:
        rt.features.values.pop("infra_applications", None)


# ---------------------------------------------------------------- option B
@requires_db
async def test_cmdlets_opt_in_flow(
    rt: Any, infra: httpx.AsyncClient, viewer: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    o = await _org(rt, infra, "c1")
    bid = o["binding"]
    url = f"/api/infra/exchange/{bid}/cmdlets"
    calls: list[Any] = []
    rep = {"state": "excess", "method": "exchange_rbac", "excess": [{"privilege": "Set-Mailbox"}],
           "digest": DIGEST, "notes": ["missing: Get-Queue"]}  # fmt: skip

    async def psrp_test(rt_: Any, server: Any, secret: Any, limits: Any) -> dict[str, Any]:
        calls.append(dict(server))
        return {"ok": True, "kind": "psrp", "privileges": dict(rep)}

    monkeypatch.setattr(conntest, "psrp_test", psrp_test)
    rt.features.values["infra_mgmt_cmdlets"] = False
    r = await infra.put(url, json={"enabled": True, "confirm": "enable_cmdlets"})
    assert r.status_code == 409 and r.json()["error"]["details"] == [
        {"feature": "infra_mgmt_cmdlets"}
    ]
    rt.features.values["infra_mgmt_cmdlets"] = True
    r = await infra.put(url, json={"enabled": True})
    assert r.status_code == 422 and r.json()["error"]["code"] == "confirm_required"
    r = await infra.put(url, json={"enabled": True, "confirm": "enable_cmdlets"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "no_psrp_credential"
    r = await infra.put(
        f"/api/devices/{o['org']['id']}/node-credentials/psrp", json={"credentials": PSRP}
    )
    assert r.status_code == 200, r.text
    async with rt.sessionmaker() as s:  # one member server
        await s.execute(
            text(
                "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source) "
                "VALUES (:s, 'member_of', :o, 'ldap')"
            ),
            {"s": o["ex1"]["id"], "o": o["org"]["id"]},
        )
        await s.commit()
    assert calls == []
    r = await infra.put(url, json={"enabled": True, "confirm": "enable_cmdlets"})
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["opt_in"] is True and c["feature_on"] is True and c["credential"] is True
    assert c["privileges"]["state"] == "excess" and c["privileges"]["blocking"] is True
    assert c["privileges"]["excess"] == [{"privilege": "Set-Mailbox"}]
    assert c["privileges"]["notes"] == ["missing: Get-Queue"]
    assert c["serving_server"] == {"device_id": o["ex1"]["id"], "name": o["ex1"]["name"]}
    assert [x["device_id"] for x in calls] == [o["ex1"]["id"]]  # the member only (NL-1)
    # viewers read without the excess list
    vo = (await viewer.get(f"/api/infra/exchange/{bid}")).json()
    assert vo["cmdlets"]["privileges"]["excess"] == []
    # accept: the digest shown
    acc = f"/api/infra/exchange/{bid}/privileges/accept"
    r = await infra.post(acc, json={"digest": "f" * 64, "confirm": "accept_risk"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "privileges_changed"
    r = await infra.post(acc, json={"digest": DIGEST, "confirm": "accept_risk"})
    assert r.status_code == 200 and r.json()["risk"]["current"] is True, r.text
    assert r.json()["privileges"]["blocking"] is False
    r = await infra.delete(acc)
    assert r.status_code == 200 and r.json()["risk"]["accepted"] is False
    # off: no confirm needed, stops at once
    r = await infra.put(url, json={"enabled": False})
    assert r.status_code == 200 and r.json()["opt_in"] is False
    assert r.json()["serving_server"] is None
    rows = (await infra.get("/api/audit", params={"page_size": 100})).json()
    actions = {i["action"] for i in rows["items"]}
    assert {"infra_exchange.cmdlets_on", "infra_exchange.cmdlets_off",
            "infra_exchange.risk_accept", "infra_exchange.risk_withdraw"} <= actions  # fmt: skip
    # NL-3: no secret anywhere we answered or audited
    blob = json.dumps([rows, c, vo, (await infra.get("/api/infra/exchange")).json()])
    assert PW not in blob and "svc@CORP.EXAMPLE" not in blob


@requires_db
async def test_runtime_option_b_gate_and_members(rt: Any, infra: httpx.AsyncClient) -> None:
    """The runtime plans PSRP only for opted-in organisations with both toggles ON; the job's
    members come in server order without those inside their retry pause; failures are stored
    for display and start the pause."""
    from netmon.infra.collector import runtime as rmod

    o = await _org(rt, infra, "r1")
    ex2 = await make_device(infra, name="ex2-r1")
    async with rt.sessionmaker() as s:
        for sid in (o["ex1"]["id"], ex2["id"]):
            await s.execute(
                text(
                    "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source) "
                    "VALUES (:s, 'member_of', :o, 'ldap')"
                ),
                {"s": sid, "o": o["org"]["id"]},
            )
        await s.execute(
            text("UPDATE infra_exchange_orgs SET server_order = CAST(:o AS jsonb) "
                 "WHERE binding_id = :b"),
            {"o": json.dumps([ex2["id"], o["ex1"]["id"]]), "b": o["binding"]},
        )  # fmt: skip
        await s.commit()
        assert await rmod._cmdlets_bindings(s, rt) == set()  # opt-in OFF
        await s.execute(
            text("UPDATE infra_exchange_orgs SET cmdlets_opt_in = true WHERE binding_id = :b"),
            {"b": o["binding"]},
        )
        await s.commit()
        assert o["binding"] in await rmod._cmdlets_bindings(s, rt)
        rt.features.values["infra_mgmt_cmdlets"] = False
        assert await rmod._cmdlets_bindings(s, rt) == set()  # toggle OFF
        rt.features.values["infra_mgmt_cmdlets"] = True
        rt.features.values["infra_applications"] = False
        assert await rmod._cmdlets_bindings(s, rt) == set()  # area OFF
        rt.features.values["infra_applications"] = True
    now = [1000.0]
    c = rmod.InfraCollector(rt, clock=lambda: now[0])
    try:
        servers = await c._psrp_servers(o["org"]["id"])  # noqa: SLF001
        assert [x["device_id"] for x in servers] == [ex2["id"], o["ex1"]["id"]]
        await c._psrp_failures(  # noqa: SLF001
            o["org"]["id"],
            {"server_failures": [{"device_id": ex2["id"], "name": "ex2-r1", "reason": "timeout",
                                  "at": "2026-12-04T10:00:00Z"}]},
        )  # fmt: skip
        servers = await c._psrp_servers(o["org"]["id"])  # noqa: SLF001
        assert [x["device_id"] for x in servers] == [o["ex1"]["id"]]
        now[0] += 301
        servers = await c._psrp_servers(o["org"]["id"])  # noqa: SLF001
        assert [x["device_id"] for x in servers] == [ex2["id"], o["ex1"]["id"]]
        org = (await infra.get(f"/api/infra/exchange/{o['binding']}")).json()
        assert org["cmdlets"]["server_failures"][0]["device_id"] == ex2["id"]
        assert org["cmdlets"]["server_failures"][0]["reason"] == "timeout"
    finally:
        await c.end()


@requires_db
async def test_cmdlets_inactive_round_trip(rt: Any, admin: httpx.AsyncClient) -> None:
    """Network lead's condition on 58d6ccb: `infra_applications` OFF while the cmdlets stay
    stored ON → `feature_state: "inactive"`, no PSRP planned, audit `inactive`; ON again →
    audit `reactivated`, `"on"`, PSRP planned again for the opted-in organisation."""
    from netmon.infra.collector import runtime as rmod
    from netmon.infra.exchange import store as xstore

    m, a = "feature_infra_mgmt_cmdlets_enabled", "feature_infra_applications_enabled"
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    try:
        assert xstore.feature_state(rt) == "off"
        r = await admin.put("/api/settings", json={a: True, m: True})
        assert r.status_code == 200, r.text
        o = await _org(rt, admin, "rt1")
        async with rt.sessionmaker() as s:
            await s.execute(
                text("UPDATE infra_exchange_orgs SET cmdlets_opt_in = true WHERE binding_id = :b"),
                {"b": o["binding"]},
            )
            await s.commit()
        org = (await admin.get(f"/api/infra/exchange/{o['binding']}")).json()
        assert org["cmdlets"]["feature_state"] == "on" and org["cmdlets"]["feature_on"] is True
        async with rt.sessionmaker() as s:
            assert o["binding"] in await rmod._cmdlets_bindings(s, rt)
        assert (await admin.put("/api/settings", json={a: False})).status_code == 200
        assert xstore.feature_state(rt) == "inactive"
        async with rt.sessionmaker() as s:
            assert await rmod._cmdlets_bindings(s, rt) == set()  # no cmdlet runs
        assert (await admin.put("/api/settings", json={a: True})).status_code == 200
        assert xstore.feature_state(rt) == "on"
        async with rt.sessionmaker() as s:
            assert o["binding"] in await rmod._cmdlets_bindings(s, rt)  # runs again
        rows = (
            await admin.get("/api/audit", params={"entity_type": "feature", "page_size": 50})
        ).json()
        mine = [i for i in rows["items"] if i.get("entity_name") == "infra_applications"]
        blob = json.dumps(mine)
        assert '"inactive"' in blob and '"reactivated"' in blob and "infra_mgmt_cmdlets" in blob
    finally:
        await admin.put("/api/settings", json={m: False, a: False})
