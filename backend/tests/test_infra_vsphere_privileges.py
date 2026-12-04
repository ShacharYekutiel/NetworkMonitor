"""[infra-S1] S1-09 privilege state (data-model § `infra_vsphere_sources`, owner decision 4):
the check against vcsim through the S1-Q0 privilege shim (read-only, excess, a new privilege,
a subset, fetch-only, cannot read, empty privilege list), the block in a job (no query beyond
login / check / logout, the shim's call log), the database rules (acceptance, subset,
withdrawal, protection OFF, `unknown` warning only), the accept / withdraw / check endpoints,
the collection state `blocked` and the status sensor, and the connection test that stores
nothing. The vcsim-marked tests skip when the simulator binary is missing."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.collector import writer as fw
from netmon.infra.collector.interface import (
    CollectError,
    CollectJob,
    CollectResult,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    ResolvedQuery,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.inventory import sources
from netmon.infra.vsphere import privileges, session
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

EXCESS_4 = [
    "Authorization.ModifyPermissions",
    "Host.Config.Maintenance",
    "VirtualMachine.Interact.PowerOff",
    "VirtualMachine.Interact.PowerOn",
]


def _ca(vc: Any) -> str:
    return Path(vc.ca_file).read_text(encoding="ascii")


def _secret(vc: Any, **kw: Any) -> dict[str, Any]:
    s = {
        "username": vc.username,
        "password": vc.password,
        "port": int(vc.port),
        "verify_tls": True,
        "ca_pem": Path(vc.ca_file).read_text(encoding="ascii"),
        "pinned_sha256": None,
    }
    s.update(kw)
    return s


async def _check(vc: Any) -> dict[str, Any]:
    s = session.VsphereSession()
    await s.open(DeviceRef(1, "vc", vc.host), _secret(vc))
    try:
        return await privileges.check(s, batch=3)
    finally:
        await s.close()


# ---------------------------------------------------------------- pure
def test_pure_plan_digest_report() -> None:
    assert privileges.plan(list(range(7)), 3) == [[0, 1, 2], [3, 4, 5], [6]]
    assert privileges.digest(["b", "a", "a"]) == privileges.digest(["a", "b"])
    rep = privileges.report(
        {
            "group-d1": {"System.Read", "Authorization.ModifyPermissions"},
            **{f"host-{i}": {"System.View", "Host.Config.Maintenance"} for i in range(7)},
        },
        {"group-d1": "root folder", **{f"host-{i}": f"esx{i}" for i in range(7)}},
        "has_privilege_on_entities",
    )
    assert rep["state"] == "excess"
    assert [e["privilege"] for e in rep["excess"]] == [
        "Authorization.ModifyPermissions",
        "Host.Config.Maintenance",
    ]
    assert rep["excess"][1]["entities"] == ["esx0", "esx1", "esx2", "esx3", "esx4"]
    assert rep["excess"][1]["more"] == 2
    assert rep["digest"] == privileges.digest(
        ["Authorization.ModifyPermissions", "Host.Config.Maintenance"]
    )
    ro = privileges.report({"group-d1": {"System.Read"}}, {}, "fetch_user_privileges")
    assert (ro["state"], ro["digest"], ro["excess"]) == ("read_only", None, [])
    assert privileges.blocking(rep, None, True) and not privileges.blocking(rep, None, False)
    assert not privileges.blocking(rep, rep["digest"], True)
    assert not privileges.blocking(privileges.unknown(), None, True)  # warning only
    assert "(2 privileges)" in privileges.blocked_message(rep)


# ---------------------------------------------------------------- vcsim + shim
@pytest.mark.vcsim
async def test_check_profiles(vcsim_factory: Any) -> None:
    vc = vcsim_factory(shim="read_only")
    rep = await _check(vc)
    assert (rep["state"], rep["method"]) == ("read_only", "has_privilege_on_entities")
    vc.shim_set_profile("excess")
    rep = await _check(vc)
    assert rep["state"] == "excess" and privileges.excess_ids(rep) == EXCESS_4
    modify = next(e for e in rep["excess"] if e["privilege"] == "Authorization.ModifyPermissions")
    assert modify["entities"] == ["root folder"]  # only on the root folder
    first = rep["digest"]
    vc.shim_set_profile("excess_plus")  # a privilege added later: a new digest
    plus = await _check(vc)
    assert "Datastore.Delete" in privileges.excess_ids(plus) and plus["digest"] != first
    vc.shim_set_profile("fetch_only")
    rep = await _check(vc)
    assert (rep["state"], rep["method"]) == ("excess", "fetch_user_privileges")
    assert rep["digest"] == first
    for profile in ("cannot_read", "no_permission"):
        vc.shim_set_profile(profile)
        rep = await _check(vc)
        assert (rep["state"], rep["method"]) == ("unknown", "none"), profile
    vc.shim_set_profile("empty_list")  # must not read as read_only
    rep = await _check(vc)
    assert rep["state"] == "excess" and "VirtualMachine.Interact.PowerOff" in privileges.excess_ids(
        rep
    )


def _job(vc: Any, facts: dict[str, Any], queries: bool = True) -> CollectJob:
    q = ResolvedQuery(1, "about", "vsphere", {"mode": "about"}, timeout_s=30)
    return CollectJob(
        job_id=CollectJob.new_id(),
        source="vsphere",
        device=DeviceRef(1, "vc", vc.host),
        binding_ids=[1],
        queries=[q] if queries else [],
        credential=CredentialHandle("vsphere", "node:1", 1),
        deadline_s=120,
        previous_facts={"privileges": facts},
    )


@pytest.mark.vcsim
async def test_blocked_job_sends_nothing_beyond_login_check_logout(vcsim_factory: Any) -> None:
    vc = vcsim_factory(shim="excess")
    secret = _secret(vc)

    async def opener(_h: Any) -> dict[str, Any]:
        return secret

    pool = SessionPool()
    try:
        vc.shim_clear_calls()
        res = await pool.run_job(_job(vc, {"block": True}), ExecCtx(), opener)
        assert res.outcome == "failed" and res.error is not None
        assert (res.error.step, res.error.cls) == ("privileges", "excess_privileges")
        assert "more than read rights (4 privileges)" in res.error.message
        assert res.facts["privileges"]["checked"] is True and res.results == []
        assert res.inventory is None
        methods = {c["method"] for c in vc.shim_calls()}
        allowed = {
            "RetrieveServiceContent", "Login", "Logout", "RetrieveProperties",
            "RetrievePropertiesEx", "CreateContainerView", "DestroyView",
            "HasPrivilegeOnEntities", "CurrentTime", "Fetch",
            "GET /sdk/vimServiceVersions.xml", None, "",
        }  # fmt: skip
        assert not methods - allowed, methods - allowed
        assert "WaitForUpdatesEx" not in methods and "CreatePropertyCollector" not in methods
        # accepted (the right digest): the queries run
        digest = res.facts["privileges"]["digest"]
        res = await pool.run_job(
            _job(vc, {"block": True, "accepted_digest": digest}), ExecCtx(), opener
        )
        assert res.outcome in ("ok", "partial") and res.results
        # protection OFF: warning only, the queries run
        res = await pool.run_job(_job(vc, {"block": False}), ExecCtx(), opener)
        assert res.results
        # a check-only job of a blocked source: login, check, logout; read-only now -> ok
        vc.shim_set_profile("read_only")
        res = await pool.run_job(_job(vc, {"block": True, "force": True}, False), ExecCtx(), opener)
        assert res.outcome == "ok", res.error
        assert res.facts["privileges"]["state"] == "read_only"
    finally:
        await pool.close()


# ---------------------------------------------------------------- database side
async def _vc(rt: Runtime, admin: httpx.AsyncClient, name: str = "vc1") -> tuple[int, Any]:
    d = await make_device(admin, name=name)
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'vmware_vcenter', "
                    "1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"]},
            )
        ).scalar_one()
        await s.commit()
    return int(b), SimpleNamespace(id=d["id"], name=name)


def _rep(ids: list[str]) -> dict[str, Any]:
    return privileges.report({"group-d1": set(ids)}, {}, "has_privilege_on_entities")


async def _apply(rt: Runtime, bid: int, dev: Any, rep: dict[str, Any]) -> dict[str, Any]:
    async with rt.sessionmaker() as s:
        out = await sources.apply_report(s, rt, bid, dev, rep)
        await s.commit()
    return out


async def _row(rt: Runtime, bid: int) -> Any:
    async with rt.sessionmaker() as s:
        return await sources.source_row(s, bid)


@requires_db
async def test_acceptance_subset_new_privilege(rt: Runtime, admin: httpx.AsyncClient) -> None:
    bid, dev = await _vc(rt, admin)
    out = await _apply(rt, bid, dev, _rep(EXCESS_4))
    assert out["blocking"] is True
    row = await _row(rt, bid)
    assert row.privilege_state == "excess" and row.privileges_digest == privileges.digest(EXCESS_4)
    # accept (as the endpoint does), then a subset keeps the acceptance with the new digest
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE infra_vsphere_sources SET risk_accepted_digest = privileges_digest")
        )
        await s.commit()
    sub = EXCESS_4[2:3]
    out = await _apply(rt, bid, dev, _rep(sub))
    assert out["blocking"] is False
    assert (await _row(rt, bid)).risk_accepted_digest == privileges.digest(sub)
    # a privilege added beyond the accepted set: blocked again until accepted again
    out = await _apply(rt, bid, dev, _rep([*sub, "Datastore.Delete"]))
    assert out["blocking"] is True
    # protection OFF: warning only (still checked, still marked)
    await admin.put("/api/settings", json={"infra_vsphere_block_excess_privileges": False})
    try:
        out = await _apply(rt, bid, dev, _rep([*sub, "Datastore.Delete"]))
        assert out["blocking"] is False
    finally:
        await admin.put("/api/settings", json={"infra_vsphere_block_excess_privileges": True})
    # unknown: never blocks
    out = await _apply(rt, bid, dev, privileges.unknown())
    assert out["blocking"] is False and (await _row(rt, bid)).privilege_method == "none"


@requires_db
async def test_endpoints(rt: Runtime, admin: httpx.AsyncClient) -> None:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    bid, dev = await _vc(rt, admin, "vc-api")
    url = f"/api/infra/vsphere/{bid}/privileges/accept"
    r = await admin.post(url, json={"digest": "a" * 64, "confirm": "accept_risk"})
    assert r.status_code == 409 and r.json()["error"]["details"] == [
        {"feature": "infra_virtualization"}
    ]
    rt.features.values["infra_virtualization"] = True
    try:
        r = await admin.post(url, json={"digest": "a" * 64, "confirm": "accept_risk"})
        assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"  # not excess
        await _apply(rt, bid, dev, _rep(EXCESS_4))
        async with rt.sessionmaker() as s:  # the job's state for a blocked source
            await s.execute(
                text(
                    "INSERT INTO infra_collection_state (device_id, source, state, error_class) "
                    "VALUES (:d, 'vsphere', 'blocked', 'excess_privileges')"
                ),
                {"d": dev.id},
            )
            await s.commit()
        digest = privileges.digest(EXCESS_4)
        r = await admin.post(url, json={"digest": digest, "confirm": "yes"})
        assert r.status_code == 422
        r = await admin.post(url, json={"digest": "b" * 64, "confirm": "accept_risk"})
        assert r.status_code == 409 and r.json()["error"]["code"] == "privileges_changed"
        assert r.json()["error"]["details"] == [{"digest": digest}]
        r = await admin.post(url, json={"digest": digest, "confirm": "accept_risk"})
        assert r.status_code == 200, r.text
        src = r.json()
        assert src["risk"]["accepted"] and src["risk"]["current"]
        assert src["risk"]["accepted_by"] == "admin"
        assert src["privileges"]["blocking"] is False
        assert [e["privilege"] for e in src["privileges"]["excess"]] == EXCESS_4
        assert src["collection"]["state"] == "blocked"  # until the forced check-only job
        dev_json = (await admin.get(f"/api/devices/{dev.id}")).json()
        assert dev_json["infra_warnings"] == ["excess_privileges_accepted"]
        rows = (await admin.get("/api/audit", params={"entity_type": "device"})).json()
        assert any(i["action"] == "infra_vsphere.risk_accept" for i in rows["items"])
        # withdraw: blocked again at once
        async with rt.sessionmaker() as s:
            await s.execute(
                text("UPDATE infra_collection_state SET state = 'ok' WHERE device_id = :d"),
                {"d": dev.id},
            )
            await s.commit()
        r = await admin.delete(url)
        assert r.status_code == 200
        assert r.json()["privileges"]["blocking"] is True
        assert r.json()["collection"]["state"] == "blocked"
        assert (await admin.get(f"/api/devices/{dev.id}")).json()["infra_warnings"] == [
            "excess_privileges"
        ]
        # a binding of another template
        other = await make_device(admin, name="srv")
        async with rt.sessionmaker() as s:
            ob = (
                await s.execute(
                    text(
                        "INSERT INTO template_bindings (device_id, template_id, "
                        "template_version, template_source, resolved, resolved_digest) VALUES "
                        "(:d, 'linux_server', 1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
                    ),
                    {"d": other["id"]},
                )
            ).scalar_one()
            await s.commit()
        r = await admin.delete(f"/api/infra/vsphere/{ob}/privileges/accept")
        assert r.status_code == 422 and r.json()["error"]["code"] == "not_vsphere_binding"
    finally:
        rt.features.values.pop("infra_virtualization", None)


@requires_db
async def test_writer_blocked_state_and_status_texts(rt: Runtime, admin: httpx.AsyncClient) -> None:
    bid, dev = await _vc(rt, admin, "vc-w")
    async with rt.sessionmaker() as s:
        sid = (
            await s.execute(
                text(
                    "INSERT INTO sensors (device_id, name, type, config, status, status_message) "
                    "VALUES (:d, 'vSphere collection', 'vsphere', "
                    "'{\"query\": \"collector.status\"}', 'unknown', '') RETURNING id"
                ),
                {"d": dev.id},
            )
        ).scalar_one()
        await s.commit()
    rt.features.values["infra_virtualization"] = True
    try:
        rep = _rep(EXCESS_4)
        res = CollectResult(
            "j", "vsphere", dev.id, "2026-12-03T10:00:00Z", "2026-12-03T10:00:01Z", "failed",
            error=CollectError("privileges", "excess_privileges", privileges.blocked_message(rep)),
            facts={"privileges": {**rep, "checked": True}},
        )  # fmt: skip
        await fw.apply_batch(rt, [fw.WriteItem(res, [fw.Target(sid, "status", None)])])
        async with rt.sessionmaker() as s:
            st = (
                await s.execute(
                    text("SELECT * FROM infra_collection_state WHERE device_id = :d"),
                    {"d": dev.id},
                )
            ).one()
            sensor = (
                await s.execute(text("SELECT * FROM sensors WHERE id = :i"), {"i": sid})
            ).one()
        assert (st.state, st.error_class) == ("blocked", "excess_privileges")
        assert sensor.status == "down" and sensor.status_message.startswith("Collection blocked")
        assert (await _row(rt, bid)).privilege_state == "excess"
        # `unknown`: collection runs, the status stays up with the text appended
        ok = CollectResult(
            "j", "vsphere", dev.id, "2026-12-03T10:01:00Z", "2026-12-03T10:01:01Z", "ok",
            facts={"privileges": {**privileges.unknown(), "checked": True}},
        )  # fmt: skip
        await fw.apply_batch(rt, [fw.WriteItem(ok, [fw.Target(sid, "status", None)])])
        async with rt.sessionmaker() as s:
            sensor = (
                await s.execute(text("SELECT * FROM sensors WHERE id = :i"), {"i": sid})
            ).one()
            st = (
                await s.execute(
                    text("SELECT state FROM infra_collection_state WHERE device_id = :d"),
                    {"d": dev.id},
                )
            ).scalar_one()
        assert sensor.status != "down" and privileges.UNKNOWN_TEXT in sensor.status_message
        assert st == "ok"
        assert (await admin.get(f"/api/devices/{dev.id}")).json()["infra_warnings"] == [
            "privileges_unknown"
        ]
    finally:
        rt.features.values.pop("infra_virtualization", None)


@requires_db
@pytest.mark.vcsim
async def test_connection_test_reports_and_stores_nothing(
    rt: Runtime, admin: httpx.AsyncClient, vcsim_factory: Any
) -> None:
    vc = vcsim_factory(shim="excess")
    rt.features.values["infra_virtualization"] = True
    try:
        body = {
            "kind": "vsphere",
            "host": vc.host,
            "port": int(vc.port),
            "credentials": {
                "username": vc.username,
                "password": vc.password,
                "ca_pem": _ca(vc),
            },
        }
        r = await admin.post("/api/connection-profiles/test", json=body)
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["ok"] is True and out["kind"] == "vsphere"
        assert [s["step"] for s in out["steps"]] == [
            "connect",
            "tls",
            "auth",
            "about",
            "privileges",
        ]
        assert out["privileges"]["state"] == "excess" and out["privileges"]["blocking"] is True
        assert "4 privileges beyond read" in out["privileges"]["message_l10n"]["en"]
        assert out["certificate_sha256"] == vc.cert_sha256
        async with rt.sessionmaker() as s:
            n = (await s.execute(text("SELECT count(*) FROM infra_vsphere_sources"))).scalar_one()
        assert n == 0  # a test never stores
        r = await admin.post(
            "/api/connection-profiles/test",
            json={**body, "credentials": {**body["credentials"], "password": "wrong"}},
        )
        assert r.status_code == 502 and r.json()["error"]["details"][0]["step"] == "auth"
    finally:
        rt.features.values.pop("infra_virtualization", None)
