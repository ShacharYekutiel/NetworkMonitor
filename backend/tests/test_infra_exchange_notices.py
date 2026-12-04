"""[infra-S6] B10: the organisation's later member changes and the blocked organisation's
check-only job (architecture § IT.11.9 / IT.11.10; api.md § [infra-S6] `ExchangeOrg`).

- After an `exchange_org` collection (`ldap`, query `servers`): a server that matches no
  member → one `infra_sync` event + a `new` notice; a member that matches no server → one event
  + a `removed` notice (the device and its `member_of` row kept); an unchanged set → nothing;
  a repeated collection → no duplicate. Event texts name the server only.
- IT.11.9 (lead's ruling): a `blocked` organisation keeps its check-only job at the check
  interval — exactly one `Get-Command` per check and no other pipeline — and the job's report
  is stored, so the organisation unblocks once its rights are reduced."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.exchange import org as xorg
from tests.conftest import make_device, requires_db

GUIDS = {
    "EX1": "0f8fad5b-d9cb-469f-a165-70867728950e",
    "EX2": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
    "EX3": "1b4e28ba-2fa1-11d2-883f-0016d3cca427",
}


# ---------------------------------------------------------------- pure
def _m(name: str, host: str) -> Any:
    return SimpleNamespace(name=name, host=host)


def test_plan_notices_rules() -> None:
    servers = [{"name": "EX1", "dns_name": "ex1.corp.example"}, {"name": "EX2", "dns_name": None}]
    members = [_m("mail", "ex1.corp.example"), _m("ex9.lab", "10.0.0.9")]
    kept, added = xorg.plan_notices(servers, members, [])
    assert kept == [] and added == [("EX2", "new"), ("ex9.lab", "removed")]
    old = [{"server": "EX2", "change": "new", "at": "t0"},
           {"server": "ex9.lab", "change": "removed", "at": "t0"}]  # fmt: skip
    assert xorg.plan_notices(servers, members, old) == (old, [])  # announced once
    # the conditions end: the notices leave the list, nothing announced
    back = [*members, _m("EX2", "ex2.corp.example")]
    kept, added = xorg.plan_notices([*servers, {"name": "EX9"}], back, old)
    assert kept == [] and added == []
    # control characters never reach a text; the name is clipped
    kept, added = xorg.plan_notices([{"name": "EX\n7" + "x" * 300}], [_m("a", "b")], [])
    assert added[0][0].startswith("EX7") and len(added[0][0]) == xorg.NOTICE_NAME_MAX


def test_notice_texts_en_he() -> None:
    new = xorg.notice_text("EX2", "new", "Contoso")
    gone = xorg.notice_text("EX2", "removed", "Contoso")
    for t in (new, gone):
        assert set(t) == {"en", "he"} and "EX2" in t["en"] and "EX2" in t["he"]
    assert "add or link" in new["en"] and "kept" in gone["en"]


# ---------------------------------------------------------------- DB fixtures
@pytest.fixture
async def infra(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_applications"] = True
    rt.features.values["infra_mgmt_cmdlets"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)
        rt.features.values.pop("infra_mgmt_cmdlets", None)


async def _org(rt: Any, c: httpx.AsyncClient, name: str, members: int = 2) -> dict[str, Any]:
    """An organisation device with its `exchange_org` binding and row, and `members` member
    servers (`EX<n>-<name>`, host `ex<n>-<name>.corp.example`, `member_of` source `ldap`)."""
    org = await make_device(c, name=f"org-{name}")
    devs = [
        await make_device(c, name=f"EX{i}-{name}", host=f"ex{i}-{name}.corp.example")
        for i in range(1, members + 1)
    ]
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
        for d in devs:
            await s.execute(
                text(
                    "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                    "binding_id) VALUES (:s, 'member_of', :o, 'ldap', :b)"
                ),
                {"s": d["id"], "o": org["id"], "b": bid},
            )
        await s.commit()
    return {"org": org, "members": devs, "binding": int(bid), "name": name}


def _row(n: int, name: str) -> dict[str, Any]:
    return {
        "name": f"EX{n}-{name}",
        "networkAddress": [f"ncacn_ip_tcp:ex{n}-{name}.corp.example"],
        "serialNumber": "Version 15.2 (Build 32562.17)",
        "objectGUID": GUIDS[f"EX{n}"],
    }


async def _collect(rt: Any, o: dict[str, Any], numbers: list[int], **kw: Any) -> None:
    """One `ldap` collection of the organisation through the writer (its own transaction)."""
    from netmon.infra.collector import writer as fw
    from netmon.infra.collector.interface import CollectResult, QueryResult
    from netmon.services.serialize import iso

    at = iso(rt.clock.now())
    q = QueryResult("servers", o["binding"], kw.get("status", "ok"),
                    rows=[_row(n, o["name"]) for n in numbers],
                    truncated=kw.get("truncated", False))  # fmt: skip
    res = CollectResult("j", "ldap", o["org"]["id"], at, at, "ok", results=[q])
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])
    await rt.drain()


async def _events(rt: Any, device_id: int) -> list[str]:
    async with rt.sessionmaker() as s:
        return list(
            (
                await s.execute(
                    text(
                        "SELECT message FROM events WHERE device_id = :d AND kind = 'infra_sync' "
                        "ORDER BY id"
                    ),
                    {"d": device_id},
                )
            )
            .scalars()
            .all()
        )


async def _notices(rt: Any, bid: int) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as s:
        v = (
            await s.execute(
                text("SELECT member_notices FROM infra_exchange_orgs WHERE binding_id = :b"),
                {"b": bid},
            )
        ).scalar_one()
    return v if isinstance(v, list) else json.loads(v)


async def _relations(rt: Any, org_id: int) -> int:
    async with rt.sessionmaker() as s:
        return int(
            (
                await s.execute(
                    text(
                        "SELECT count(*) FROM infra_relations WHERE to_device_id = :o "
                        "AND kind = 'member_of' AND source = 'ldap'"
                    ),
                    {"o": org_id},
                )
            ).scalar_one()
        )


# ---------------------------------------------------------------- member notices
@requires_db
async def test_unchanged_set_no_event(rt: Any, infra: httpx.AsyncClient) -> None:
    o = await _org(rt, infra, "n0")
    await _collect(rt, o, [1, 2])
    await _collect(rt, o, [1, 2])
    assert await _events(rt, o["org"]["id"]) == []
    assert await _notices(rt, o["binding"]) == []


@requires_db
async def test_new_server_one_event_and_notice(rt: Any, infra: httpx.AsyncClient) -> None:
    o = await _org(rt, infra, "n1")
    await _collect(rt, o, [1, 2, 3])
    evs = await _events(rt, o["org"]["id"])
    assert len(evs) == 1 and "EX3-n1" in evs[0] and "new" in evs[0].lower()
    notes = await _notices(rt, o["binding"])
    assert [(n["server"], n["change"]) for n in notes] == [("EX3-n1", "new")]
    assert notes[0]["at"]
    # repeated: no duplicate event, the notice unchanged
    await _collect(rt, o, [1, 2, 3])
    assert len(await _events(rt, o["org"]["id"])) == 1
    assert await _notices(rt, o["binding"]) == notes
    # never created automatically
    async with rt.sessionmaker() as s:
        n = (await s.execute(text("SELECT count(*) FROM devices WHERE name = 'EX3-n1'"))).scalar()
    assert n == 0
    org = (await infra.get(f"/api/infra/exchange/{o['binding']}")).json()
    assert org["member_notices"] == notes


@requires_db
async def test_removed_server_one_event_and_mark(rt: Any, infra: httpx.AsyncClient) -> None:
    o = await _org(rt, infra, "n2")
    await _collect(rt, o, [1])
    evs = await _events(rt, o["org"]["id"])
    assert len(evs) == 1 and "EX2-n2" in evs[0] and "no longer" in evs[0]
    notes = await _notices(rt, o["binding"])
    assert [(n["server"], n["change"]) for n in notes] == [("EX2-n2", "removed")]
    org = (await infra.get(f"/api/infra/exchange/{o['binding']}")).json()
    removed = {m["name"]: m["removed"] for m in org["members"]}
    assert removed == {"EX1-n2": False, "EX2-n2": True}
    assert await _relations(rt, o["org"]["id"]) == 2  # nothing deleted
    async with rt.sessionmaker() as s:
        en = (
            await s.execute(
                text("SELECT enabled FROM devices WHERE id = :d"), {"d": o["members"][1]["id"]}
            )
        ).scalar_one()
    assert en is True  # nor paused
    # repeated: no duplicate
    await _collect(rt, o, [1])
    assert len(await _events(rt, o["org"]["id"])) == 1
    assert await _notices(rt, o["binding"]) == notes
    # a partial read (truncated / failed / empty) never marks anything
    o2 = await _org(rt, infra, "n2b")
    await _collect(rt, o2, [1], truncated=True)
    await _collect(rt, o2, [], status="ok")
    await _collect(rt, o2, [1], status="error")
    assert await _events(rt, o2["org"]["id"]) == []
    # back in the read: the mark leaves, no further event
    await _collect(rt, o, [1, 2])
    assert await _notices(rt, o["binding"]) == []
    assert len(await _events(rt, o["org"]["id"])) == 1


@requires_db
async def test_no_notice_before_members(rt: Any, infra: httpx.AsyncClient) -> None:
    """Before the first members confirm every server would be new: the members preview shows
    them, no event."""
    o = await _org(rt, infra, "n3", members=0)
    await _collect(rt, o, [1, 2])
    assert await _events(rt, o["org"]["id"]) == []
    assert await _notices(rt, o["binding"]) == []


# ---------------------------------------------------------------- IT.11.9 blocked org
@requires_db
async def test_blocked_org_check_only_get_command(
    rt: Any, infra: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A blocked organisation (excess, protection ON): the runtime's `psrp` job at each check
    interval sends exactly one `Get-Command` and no other pipeline; between checks nothing is
    sent; the stored report follows the check, so a narrowed account unblocks."""
    pytest.importorskip("psrpcore")
    from netmon.infra.collector import runtime as rmod
    from netmon.infra.collector import writer as fw
    from netmon.infra.collector.interface import DeviceRef, ResolvedQuery
    from netmon.infra.kinds import mgmt_cmdlet
    from netmon.infra.psrp import catalog
    from netmon.infra.psrp import privileges as pp
    from tests.fakes_psrp import FakeShell, WsmanShellMock
    from tests.test_infra_psrp import PASSWORD, _install

    exact = sorted({e.cmdlet for e in catalog.ENTRIES} | {"Get-Command", "Get-Help",
                                                           "Select-Object"})  # fmt: skip
    excess = [*exact, "Set-Mailbox"]
    profile = {"names": excess}

    def shell() -> Any:
        cmds = [{"Name": n, "CommandType": "Function"} for n in profile["names"]]
        return FakeShell({"Get-Command": cmds,
                          "Get-ExchangeServer": [{"Name": "EX1", "Fqdn": "ex1"}]})  # fmt: skip

    o = await _org(rt, infra, "b1", members=1)
    oid, bid = o["org"]["id"], o["binding"]
    cred = {"username": "svc-excmd@corp.example", "password": PASSWORD, "realm": "CORP.EXAMPLE",
            "transport": "https"}  # fmt: skip
    r = await infra.put(f"/api/devices/{oid}/node-credentials/psrp", json={"credentials": cred})
    assert r.status_code == 200, r.text
    rep = pp.classify(excess)
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "UPDATE infra_exchange_orgs SET cmdlets_opt_in = true, privilege_state = 'excess', "
                "privileges_excess = CAST(:e AS jsonb), privileges_digest = :g, "
                "privilege_method = 'exchange_rbac' WHERE binding_id = :b"
            ),
            {"b": bid, "e": json.dumps(rep["excess"]), "g": rep["digest"]},
        )
        await s.execute(
            text(
                "INSERT INTO infra_collection_state (device_id, source, state, error_class) "
                "VALUES (:d, 'psrp', 'blocked', 'excess_privileges') ON CONFLICT (device_id, "
                "source) DO UPDATE SET state = 'blocked', error_class = 'excess_privileges'"
            ),
            {"d": oid},
        )
        await s.commit()
    now = [5000.0]
    c = rmod.InfraCollector(rt, clock=lambda: now[0])
    c.plan.devices[oid] = DeviceRef(oid, o["org"]["name"], "org-display-only.example.test")
    fields = mgmt_cmdlet.validate_fields({"ref": "exchange.servers"}, "servers").fields
    unit = rmod.Unit(("u", bid, "servers"), oid, "psrp", bid,
                     ResolvedQuery(bid, "servers", "mgmt_cmdlet", dict(fields)), 300,
                     "availability", [])  # fmt: skip

    async def run() -> tuple[Any, WsmanShellMock]:
        m = _install(WsmanShellMock(shell), monkeypatch)
        res = await c._collect((oid, "psrp"), [unit])  # noqa: SLF001
        return res, m

    def pipelines(m: WsmanShellMock) -> list[str]:
        return [p[0][0] for sh in m.shells.values() for p in sh.pipelines]

    try:
        # 1. at the check interval: one Get-Command, nothing else; stays blocked
        res, m = await run()
        assert res.outcome == "failed" and res.error.cls == "excess_privileges"
        assert pipelines(m) == ["Get-Command"]
        assert {h for h, _op, _r in m.log} == {"ex1-b1.corp.example"}  # a member only (NL-1)
        await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])
        await rt.drain()
        # 2. between checks: no remote call at all
        res, m = await run()
        assert res.outcome == "failed" and res.error.cls == "excess_privileges"
        assert m.log == [] and pipelines(m) == []
        # 3. the next check, the account narrowed: one Get-Command again → read_only, unblocked
        now[0] += 86_400 + 1
        profile["names"] = exact
        res, m = await run()
        assert pipelines(m) == ["Get-Command"]
        assert res.outcome == "ok" and res.facts["privileges"]["state"] == "read_only"
        assert res.results == []  # the check-only job ran no query
        await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])
        await rt.drain()
    finally:
        await c.end()
    async with rt.sessionmaker() as s:
        st = (
            await s.execute(
                text(
                    "SELECT state FROM infra_collection_state WHERE device_id = :d "
                    "AND source = 'psrp'"
                ),
                {"d": oid},
            )
        ).scalar_one()
        ps = (
            await s.execute(
                text("SELECT privilege_state FROM infra_exchange_orgs WHERE binding_id = :b"),
                {"b": bid},
            )
        ).scalar_one()
    assert (st, ps) == ("ok", "read_only")
    org = (await infra.get(f"/api/infra/exchange/{bid}")).json()
    assert org["cmdlets"]["privileges"]["blocking"] is False
    assert PASSWORD not in json.dumps(org)
