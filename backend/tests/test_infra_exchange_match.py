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

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.exchange import org as xorg
from netmon.models import Device
from tests.conftest import requires_db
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
    assert r.json() == {"linked": 2, "created": 0, "bound": 0, "skipped": 0}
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
