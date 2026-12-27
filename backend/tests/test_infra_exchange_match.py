"""[infra-S6] owner finding (Exchange duplicate members): applying the organisation created a
device for a mail server that already existed. Two candidate causes, each reproduced here:

- (a) the organisation bound **on one of its own servers' devices**: the preview left the
  organisation device out of the matching, so that server's row became `create` (a duplicate).
  Now the row links to the organisation device itself (`self: true`), and the members confirm
  writes no `member_of` to itself, keeps its `infra_kind`, creates nothing;
- (b) an existing device whose host / name differs from the server's DNS name (short name vs
  FQDN, case, trailing dot, an IP host with the server's name): matched by full or short name
  case-insensitively, host or name. A device known by an IP address only (and another name)
  cannot be matched without resolving it, which the preview does not do (no network call).
  Conflicting evidence (the short name agrees, the DNS domain does not) or several devices →
  `skip` + `candidates` + an en / he `warning_l10n`, never guessed."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.exchange import org as xorg
from netmon.models import Device
from tests.conftest import make_device, requires_db
from tests.test_infra_exchange_org import _org

dev = SimpleNamespace


@pytest.fixture
async def infra(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    """As `test_infra_exchange_org.infra`: the area ON, audit ON."""
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)


@pytest.fixture
def no_wire(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """No directory read: `read_queries` is a recorder that must stay empty."""
    calls: list[Any] = []

    async def fail(*a: Any, **k: Any) -> Any:
        calls.append(a)
        raise AssertionError("no remote call expected")

    monkeypatch.setattr(xorg, "read_queries", fail)
    return calls


# ---------------------------------------------------------------- (b) pure matching
@pytest.mark.parametrize(
    ("name", "host"),
    [
        ("Windows box", "ex1"),  # short host vs the server's FQDN
        ("Windows box", "EX1.CORP.EXAMPLE"),  # case
        ("Windows box", "ex1.corp.example."),  # trailing dot
        ("EX1", "10.0.0.5"),  # IP host, the server's name as the device's name
        ("ex1.corp.example", "10.0.0.5"),  # IP host, the FQDN as the device's name
        ("ex1.CORP", "10.0.0.5"),  # a partial FQDN of the same name
    ],
)
def test_match_host_or_name_forms(name: str, host: str) -> None:
    devices = [dev(id=7, name=name, host=host), dev(id=8, name="other", host="10.0.0.9")]
    [row] = xorg.match([{"name": "EX1", "dns_name": "ex1.corp.example"}], devices)
    assert (row["action"], row["device_id"]) == ("link", 7), row
    assert row["self"] is False and row["warning_l10n"] is None


def test_match_ip_only_device_is_not_resolved() -> None:
    """A device known by an IP and another name: nothing in the preview names it as the server
    (no DNS lookup there) → the unmatched default, no warning."""
    [row] = xorg.match(
        [{"name": "EX1", "dns_name": "ex1.corp.example"}],
        [dev(id=7, name="Mail server", host="10.0.0.5")],
    )
    assert row["action"] == xorg.UNMATCHED_ACTION and row["device_id"] is None


def test_unmatched_default_is_skip() -> None:
    """Owner decision: a server that matches no device is proposed `skip` (added only when the
    admin chooses `create`), with no candidate and no warning; the counts of a mixed read are
    link 1 · create 0 · skip 2 (one unmatched, one ambiguous)."""
    assert xorg.UNMATCHED_ACTION == "skip"
    rows = xorg.match(
        [
            {"name": "EX1", "dns_name": "ex1.corp.example"},
            {"name": "EX2", "dns_name": "ex2.corp.example"},
            {"name": "EX3", "dns_name": "ex3.corp.example"},
        ],
        [
            dev(id=7, name="ex1", host="ex1.corp.example"),
            dev(id=8, name="ex3", host="10.0.0.8"),
            dev(id=9, name="EX3", host="10.0.0.9"),
        ],
    )
    by = {r["name"]: r for r in rows}
    assert (by["EX2"]["action"], by["EX2"]["device_id"]) == ("skip", None)
    assert by["EX2"]["candidates"] == [] and by["EX2"]["warning_l10n"] is None
    counts = {a: [r["action"] for r in rows].count(a) for a in ("link", "create", "skip")}
    assert counts == {"link": 1, "create": 0, "skip": 2}


def test_match_ip_host_has_no_short_name() -> None:
    """An IP literal is not cut at its first dot: a server named `10` never matches 10.0.0.5."""
    [row] = xorg.match([{"name": "10", "dns_name": None}], [dev(id=7, name="x", host="10.0.0.5")])
    assert row["device_id"] is None and row["candidates"] == []


def test_match_conflicting_domain_is_ambiguous_with_warning() -> None:
    """The short name agrees but the device's DNS name is in another domain: not linked."""
    [row] = xorg.match(
        [{"name": "EX1", "dns_name": "ex1.corp.example"}],
        [dev(id=7, name="ex1", host="ex1.lab.example")],
    )
    assert row["action"] == "skip" and row["device_id"] is None
    assert [c["device_id"] for c in row["candidates"]] == [7]
    w = row["warning_l10n"]
    assert w and set(w) == {"en", "he"} and "ex1.lab.example" in w["en"] and w["he"] != w["en"]


def test_match_several_devices_warns() -> None:
    [row] = xorg.match(
        [{"name": "EX1", "dns_name": "ex1.corp.example"}],
        [dev(id=7, name="EX1", host="10.0.0.5"), dev(id=8, name="ex1", host="10.0.0.6")],
    )
    assert row["action"] == "skip" and [c["device_id"] for c in row["candidates"]] == [7, 8]
    assert row["warning_l10n"] and "2" in row["warning_l10n"]["en"]


# ---------------------------------------------------------------- (a) the organisation's own device
def test_match_self_device_links_to_itself() -> None:
    org = dev(id=1, name="Contoso Exchange", host="ex1.corp.example")
    devices = [org, dev(id=2, name="ex2", host="10.0.0.2")]
    out = {r["name"]: r for r in xorg.match(
        [{"name": "EX1", "dns_name": "ex1.corp.example"},
         {"name": "EX2", "dns_name": "ex2.corp.example"}],
        devices, self_id=1,
    )}  # fmt: skip
    assert (out["EX1"]["action"], out["EX1"]["device_id"], out["EX1"]["self"]) == ("link", 1, True)
    assert (out["EX2"]["action"], out["EX2"]["device_id"], out["EX2"]["self"]) == ("link", 2, False)


def test_notices_never_call_the_org_device_new() -> None:
    """The organisation device that is itself a server is not a member (no `member_of` to
    itself): it is never announced as a `new` server."""
    servers = [{"name": "EX1", "dns_name": "ex1.corp.example"},
               {"name": "EX2", "dns_name": "ex2.corp.example"}]  # fmt: skip
    members = [dev(id=2, name="EX2", host="10.0.0.2")]
    org = dev(id=1, name="org", host="ex1.corp.example")
    _kept, added = xorg.plan_notices(servers, members, [], org)
    assert added == []


async def _org_on_server(rt: Any, infra: httpx.AsyncClient, name: str) -> dict[str, Any]:
    """`_org`, with the organisation device's host set to its first server's DNS name (the
    organisation bound on that server's own device)."""
    o = await _org(rt, infra, name)
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE devices SET host = :h, infra_kind = 'service' WHERE id = :d"),
            {"h": f"ex2-{name}.corp.example", "d": o["org"]["id"]},
        )
        await s.commit()
    return o


@requires_db
async def test_preview_hook_org_on_its_own_server(rt: Any, infra: httpx.AsyncClient) -> None:
    """The dry run's `exchange.servers`: the server whose device is the organisation device is
    linked to it, not created (the duplicate of the finding)."""
    o = await _org_on_server(rt, infra, "s1")
    async with rt.sessionmaker() as s:
        org_dev = await s.get(Device, o["org"]["id"])
        snap = {"template": {"id": "exchange_org", "version": 1}, "instance_sets": []}
        block = await xorg.preview_hook(s, org_dev, snap)
    assert block is not None
    ok = SimpleNamespace
    results = {"servers": ok(status="ok", rows=[
        {"name": "EX1-s1", "dns_name": "ex1-s1.corp.example"},
        {"name": "EX2-s1", "dns_name": "ex2-s1.corp.example"},
    ])}  # fmt: skip
    out = {r["name"]: r for r in (await block(None, 0.0, results))["servers"]}
    assert (out["EX2-s1"]["action"], out["EX2-s1"]["device_id"]) == ("link", o["org"]["id"])
    assert out["EX2-s1"]["self"] is True
    assert (out["EX1-s1"]["action"], out["EX1-s1"]["device_id"]) == ("link", o["ex1"]["id"])


@requires_db
async def test_members_self_link_creates_nothing(
    rt: Any,
    infra: httpx.AsyncClient,
    no_wire: list[Any],
) -> None:
    o = await _org_on_server(rt, infra, "s2")
    url = f"/api/infra/exchange/{o['binding']}/members"
    items = {i["name"]: i for i in (await infra.get(f"{url}/preview")).json()["items"]}
    assert (items["EX2-s2"]["action"], items["EX2-s2"]["device_id"]) == ("link", o["org"]["id"])
    assert items["EX2-s2"]["self"] is True
    r = await infra.post(url, json={"items": [{"server": "EX1-s2", "action": "link"},
                                              {"server": "EX2-s2", "action": "link"}]})  # fmt: skip
    assert r.status_code == 200, r.text
    # the self link binds `exchange_server` (what makes it a member, `org.MEMBERS_SQL`)
    assert r.json() == {"linked": 2, "created": 0, "bound": 1, "skipped": 0}
    async with rt.sessionmaker() as s:
        rel = (
            (
                await s.execute(
                    text(
                        "SELECT from_device_id FROM infra_relations WHERE to_device_id = :o "
                        "AND kind = 'member_of' ORDER BY from_device_id"
                    ),
                    {"o": o["org"]["id"]},
                )
            )
            .scalars()
            .all()
        )
        kind = (
            await s.execute(
                text("SELECT infra_kind FROM devices WHERE id = :d"), {"d": o["org"]["id"]}
            )  # fmt: skip
        ).scalar_one()
        created = (
            await s.execute(
                text("SELECT created_members FROM infra_exchange_orgs WHERE binding_id = :b"),
                {"b": o["binding"]},
            )
        ).scalar_one()
        n = (
            await s.execute(text("SELECT count(*) FROM devices WHERE lower(host) LIKE 'ex2-s2%'"))
        ).scalar_one()
    assert list(rel) == [o["ex1"]["id"]]  # no member_of to itself
    assert kind == "service" and created == [] and n == 1
    assert no_wire == []


@requires_db
async def test_members_self_link_only_for_its_own_row(
    rt: Any,
    infra: httpx.AsyncClient,
    no_wire: list[Any],
) -> None:
    """The organisation device is still never linked as another server's device."""
    o = await _org_on_server(rt, infra, "s3")
    url = f"/api/infra/exchange/{o['binding']}/members"
    r = await infra.post(url, json={"items": [{"server": "EX1-s3", "action": "link",
                                               "device_id": o["org"]["id"]}]})  # fmt: skip
    assert r.status_code == 422, r.text
    assert no_wire == []


# ---------------------------------------------------------------- (a) the self member everywhere
# Derived, nothing stored (`org.MEMBERS_SQL`): the organisation device is a member of its own
# organisation when it carries an `exchange_server` binding and matches a server of the
# organisation's `servers` set; never a `member_of` row to itself.
async def _self_org(rt: Any, admin: httpx.AsyncClient, name: str) -> dict[str, Any]:
    """An organisation bound on its own server `QA-<name>-01` (the device's host is that
    server's DNS name), a second server on its own device, both in the stored `servers` set.
    No server template bound yet."""
    from tests import test_infra_exchange_lists as tl

    dev = await make_device(admin, name=f"org-{name}", host=f"qa-{name}-01.example.test")
    org = await tl._bind(rt, dev["id"], "exchange_org")
    await tl._x(rt, "INSERT INTO infra_exchange_orgs (binding_id, org_name) VALUES (:b, 'QA')",
                b=org["id"])  # fmt: skip
    await _servers(rt, org["id"], name)
    other = await make_device(admin, name=f"QA-{name}-02", host=f"qa-{name}-02.example.test")
    return {"org": org, "dev": dev, "other": other, "name": name}


async def _servers(rt: Any, binding_id: int, name: str, which: tuple[int, ...] = (1, 2)) -> None:
    """The `servers` set's rows (what a collection stored)."""
    from tests import test_infra_exchange_lists as tl

    sid = (await tl._x(rt, "SELECT id FROM infra_instance_sets WHERE binding_id = :b "
                       "AND set_key = 'servers'", b=binding_id))[0].id  # fmt: skip
    await tl._x(rt, "DELETE FROM infra_instances WHERE set_id = :s", s=sid)
    for n in which:
        attrs = {"dns_name": f"qa-{name}-0{n}.example.test", "version": "15.2.2562.17"}
        await tl._x(rt, "INSERT INTO infra_instances (set_id, key, label, attributes, present, "
                    "first_seen, last_seen) VALUES (:s, :k, :l, CAST(:a AS jsonb), true, now(), "
                    "now())", s=sid, k=f"g{n}", l=f"QA-{name}-0{n}",
                    a=json.dumps(attrs))  # fmt: skip


async def _confirm(
    admin: httpx.AsyncClient, bid: int, name: str, bind: list[str] | None = None
) -> dict[str, Any]:
    url = f"/api/infra/exchange/{bid}/members"
    items = {i["name"]: i for i in (await admin.get(f"{url}/preview")).json()["items"]}
    assert items[f"QA-{name}-01"]["self"] is True, items
    r = await admin.post(url, json={"items": [
        {"server": f"QA-{name}-01", "action": "link", "bind": bind or []},
        {"server": f"QA-{name}-02", "action": "link"},
    ]})  # fmt: skip
    assert r.status_code == 200, r.text
    return r.json()


class _Card:
    """[1.11 stage D] owner H1: the organisation card route is removed; the tests read what it
    answered (`store.one`, still the answer of `PUT …/server-order`) directly."""

    status_code = 200

    def __init__(self, body: dict[str, Any]) -> None:
        self._body, self.text = body, json.dumps(body, default=str)

    def json(self) -> dict[str, Any]:
        return self._body


async def _card(rt: Any, binding_id: int) -> _Card:
    from netmon.infra.exchange import store as xs

    async with rt.sessionmaker() as s:
        return _Card(await xs.one(s, rt, binding_id))


async def _psrp(rt: Any, org_device_id: int) -> tuple[list[int], bool]:
    from netmon.infra import credentials as cr

    async with rt.sessionmaker() as s:
        ids = [int(m.id) for m in await cr.psrp_members(s, org_device_id)]
        ok = await cr.psrp_server_allowed(s, SimpleNamespace(id=org_device_id), org_device_id)
    return ids, ok


async def _templates(rt: Any, device_id: int) -> list[str]:
    from tests import test_infra_exchange_lists as tl

    rows = await tl._x(rt, "SELECT template_id FROM template_bindings WHERE device_id = :d "
                       "ORDER BY template_id", d=device_id)  # fmt: skip
    return [r.template_id for r in rows]


@requires_db
async def test_self_link_binds_exchange_server_and_makes_a_member(
    rt: Any, infra: httpx.AsyncClient
) -> None:
    """The confirm's self link always binds `exchange_server` (asked or not): that binding is
    what makes the organisation device a member; no relation row to itself."""
    from tests import test_infra_exchange_lists as tl

    o = await _self_org(rt, infra, "sm0")
    oid, other = o["dev"]["id"], o["other"]["id"]
    assert await _psrp(rt, oid) == ([], False)  # before: not a member
    assert (await _confirm(infra, o["org"]["id"], "sm0"))["linked"] == 2
    assert await _templates(rt, oid) == ["exchange_org", "exchange_server"]
    assert sorted((await _psrp(rt, oid))[0]) == sorted([oid, other])
    rel = await tl._x(rt, "SELECT from_device_id, to_device_id FROM infra_relations "
                      "WHERE to_device_id = :o OR from_device_id = :o", o=oid)  # fmt: skip
    assert [(r.from_device_id, r.to_device_id) for r in rel] == [(other, oid)]


@requires_db
async def test_exchange_server_on_a_device_not_in_the_org_is_no_member(
    rt: Any, infra: httpx.AsyncClient
) -> None:
    """An `exchange_server` on the organisation device whose name / host is none of the
    organisation's servers (a server of another organisation) is not a member."""
    from tests import test_infra_exchange_lists as tl

    o = await _self_org(rt, infra, "sm9")
    oid = o["dev"]["id"]
    await tl._bind(rt, oid, "exchange_server")
    await _servers(rt, o["org"]["id"], "sm9", which=(2,))  # only the other server
    assert await _psrp(rt, oid) == ([], False)
    r = await _card(rt, o["org"]["id"])
    assert oid not in [m["device_id"] for m in r.json()["members"]]


@requires_db
async def test_self_member_everywhere(rt: Any, infra: httpx.AsyncClient) -> None:
    """The organisation bound on its own server, its server templates bound earlier by hand: a
    member at once (`self: true`) in `ExchangeOrg`, the server order, the `psrp` member list
    and NL-1, its queues / certificates in the card's aggregates like any member's; a confirm
    adds no duplicate and no relation to itself."""
    from netmon.infra.collector import writer
    from tests import test_infra_exchange_lists as tl

    o = await _self_org(rt, infra, "sm1")
    oid, other = o["dev"]["id"], o["other"]["id"]
    srv = await tl._bind(rt, oid, "exchange_server")
    ep = await tl._bind(rt, oid, "exchange_endpoints")
    assert await _psrp(rt, oid) == ([oid], True)  # a server of this organisation: a member
    await _confirm(infra, o["org"]["id"], "sm1", ["exchange_server", "exchange_endpoints"])
    assert await _templates(rt, oid) == ["exchange_endpoints", "exchange_org", "exchange_server"]
    rel = await tl._x(rt, "SELECT from_device_id, to_device_id FROM infra_relations "
                      "WHERE to_device_id = :o OR from_device_id = :o", o=oid)  # fmt: skip
    assert [(r.from_device_id, r.to_device_id) for r in rel] == [(other, oid)]  # no self row
    await writer.apply_batch(rt, [
        tl._queues_item(srv, {"delivery": 5, "submission": 1, "unreachable": 0, "poison": 1}),
        tl._certs_item(ep, {"smtp_25": 9}),
    ])  # fmt: skip
    r = await _card(rt, o["org"]["id"])
    assert r.status_code == 200, r.text
    org = r.json()
    members = {m["device_id"]: m for m in org["members"]}
    assert set(members) == {oid, other} and len(org["members"]) == 2
    assert members[oid]["self"] is True and members[other]["self"] is False
    assert org["queues"] == [{"device_id": oid, "total": 7, "poison": 1}]
    assert [(c["device_id"], c["port"]) for c in org["certificates_expiring"]] == [(oid, 25)]
    r = await infra.put(f"/api/infra/exchange/{o['org']['id']}/server-order",
                        json={"device_ids": [other, oid]})  # fmt: skip
    assert r.status_code == 200, r.text
    assert await _psrp(rt, oid) == ([other, oid], True)
    await _confirm(infra, o["org"]["id"], "sm1")  # again: no duplicate
    r = await _card(rt, o["org"]["id"])
    assert sorted(m["device_id"] for m in r.json()["members"]) == sorted([oid, other])
    # member notices: matched like any member (never "new"); its server gone → removed (a row
    # kept with present = false keeps it a member, as the relation keeps any member)
    async with rt.sessionmaker() as s:
        dev = await s.get(Device, oid)
        rows = [{"name": "QA-sm1-01", "dns_name": "qa-sm1-01.example.test"},
                {"name": "QA-sm1-02", "dns_name": "qa-sm1-02.example.test"}]  # fmt: skip
        assert await xorg.after_collection(s, rt, o["org"]["id"], dev, rows) == []
        evs = await xorg.after_collection(s, rt, o["org"]["id"], dev, rows[1:])
        await s.commit()
    assert len(evs) == 1 and "org-sm1" in evs[0].message
    await tl._x(rt, "UPDATE infra_instances SET present = false WHERE label = 'QA-sm1-01'")
    assert oid in (await _psrp(rt, oid))[0]


@requires_db
async def test_self_member_unbind_and_rebind(rt: Any, infra: httpx.AsyncClient) -> None:
    """Unbinding the organisation ends the self membership (nothing stored to clean; the
    device, its server bindings and no relation to itself stay); bound again, the device is a
    member once the new binding's `servers` set holds it, exactly once. Unbinding its
    `exchange_server` ends it too, as removing a member's relation."""
    from tests import test_infra_exchange_lists as tl

    o = await _self_org(rt, infra, "sm2")
    oid = o["dev"]["id"]
    await _confirm(infra, o["org"]["id"], "sm2", ["exchange_server"])
    assert oid in (await _psrp(rt, oid))[0]
    r = await infra.delete(f"/api/bindings/{o['org']['id']}", params={"sensors": "delete"})
    assert r.status_code == 204, r.text
    assert await _psrp(rt, oid) == ([], False)
    assert await _templates(rt, oid) == ["exchange_server"]
    assert not await tl._x(rt, "SELECT 1 FROM infra_relations WHERE from_device_id = :d "
                           "AND to_device_id = :d", d=oid)  # fmt: skip
    org2 = await tl._bind(rt, oid, "exchange_org")
    await tl._x(rt, "INSERT INTO infra_exchange_orgs (binding_id, org_name) VALUES (:b, 'QA')",
                b=org2["id"])  # fmt: skip
    await _servers(rt, org2["id"], "sm2")
    r = await _card(rt, org2["id"])
    ms = [m for m in r.json()["members"] if m["device_id"] == oid]
    assert len(ms) == 1 and ms[0]["self"] is True
    assert (await _psrp(rt, oid))[0].count(oid) == 1
    srv_id = (await tl._x(rt, "SELECT id FROM template_bindings WHERE device_id = :d "
                          "AND template_id = 'exchange_server'", d=oid))[0].id  # fmt: skip
    r = await infra.delete(f"/api/bindings/{srv_id}", params={"sensors": "delete"})
    assert r.status_code == 204, r.text
    assert oid not in (await _psrp(rt, oid))[0]
