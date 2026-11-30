"""[scope] Multi-sensor alert rule scope (release 1.8.0; api.md / data-model.md "[scope]"):
scope kinds and combinations, the empty scope, legacy `sensor_id` in and out, validation, the
two matching implementations against a reference, deletions, the engine (status change, scope
change, grouping), existing problems on a scope change, the preview endpoint, permissions, audit
and migration 0025 up / down with existing rows."""

from __future__ import annotations

import random
import secrets
import uuid
from typing import Any

import asyncpg
import httpx
import pytest
from sqlalchemy import text

from netmon.clock import FakeClock
from netmon.db import timescale
from netmon.db.engine import make_engine
from netmon.db.migrate import migration_head, run_migrations
from netmon.poller.types import CheckResult
from netmon.runtime import Runtime
from netmon.services import rule_scope
from netmon.services.rule_scope import Scope
from tests.conftest import (
    TEST_DATABASE_URL,
    _plain,
    db_url_for,
    make_device,
    make_sensor,
    requires_db,
)
from tests.grouping_helpers import (
    DOWN,
    UP,
    Box,
    all_up,
    channel,
    feed,
    lab,
    q,
    rule,
    settings,
    tick,
)

T3 = ("Ping", "Port1", "HTTP")
HTTP_UP = CheckResult(True, "", {})


def sc(mode: str = "selected", **kw: Any) -> dict[str, Any]:
    return {"mode": mode, **kw}


def full(mode: str = "selected", **kw: Any) -> dict[str, Any]:
    out = {"mode": mode, "sensor_ids": [], "sensor_types": [], "group_ids": [], "device_ids": []}
    out.update(kw)
    return out


async def group(c: httpx.AsyncClient, name: str, parent_id: int | None = None) -> int:
    r = await c.post("/api/groups", json={"name": name, "parent_id": parent_id})
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def preview(c: httpx.AsyncClient, scope: dict[str, Any], **kw: Any) -> httpx.Response:
    return await c.post("/api/alert-rules/scope-preview", json={"scope": scope, **kw})


async def matched(c: httpx.AsyncClient, scope: dict[str, Any]) -> list[int]:
    r = await preview(c, scope, limit=200)
    assert r.status_code == 200, r.text
    return sorted(x["sensor_id"] for x in r.json()["sensors"])


# ------------------------------------------------------------------ units (no DB)
def test_scope_units() -> None:
    assert Scope.of_legacy(None).mode == "all"
    s = Scope.of_legacy(7)
    assert (s.mode, s.sensor_ids, s.legacy_sensor_id, s.empty) == ("selected", [7], 7, False)
    assert Scope("selected").empty and not Scope("all").empty
    assert Scope("selected", sensor_ids=[1, 2]).legacy_sensor_id is None
    assert Scope("selected", sensor_ids=[1], sensor_types=["ping"]).legacy_sensor_id is None
    assert Scope("selected", sensor_ids=[1], group_ids=[3]).legacy_sensor_id is None
    assert Scope("all").legacy_sensor_id is None
    assert Scope("selected", sensor_ids=[3, 1, 3], sensor_types=["x", "a", "x"]).out() == {
        "mode": "selected",
        "sensor_ids": [1, 3],
        "sensor_types": ["a", "x"],
        "group_ids": [],
        "device_ids": [],
    }
    assert Scope("selected", device_ids=[1]).has_filter
    assert not Scope("selected", sensor_ids=[1]).has_filter


def reference(scope: Scope, sensors: dict[int, tuple[str, int]], devices: dict[int, int],
              parents: dict[int, int | None]) -> set[int]:  # fmt: skip
    """The api.md matching rule in plain Python (sensor -> (type, device), device -> group)."""
    if scope.mode == "all":
        return set(sensors)

    def chain(g: int | None) -> set[int]:
        out: set[int] = set()
        while g is not None and g not in out:
            out.add(g)
            g = parents.get(g)
        return out

    hit = {s for s in scope.sensor_ids if s in sensors}
    if scope.has_filter:
        for sid, (typ, did) in sensors.items():
            if scope.sensor_types and typ not in scope.sensor_types:
                continue
            if (scope.group_ids or scope.device_ids) and not (
                did in scope.device_ids or chain(devices[did]) & set(scope.group_ids)
            ):
                continue
            hit.add(sid)
    return hit


# ------------------------------------------------------------------ DB
@requires_db
async def test_matching_equals_reference_on_a_random_tree(rt: Runtime, admin: Any) -> None:
    """`alert_rule_covers` (engine), the stored and the draft `matches_cte` and the counts all
    equal the reference on a random tree, for random scopes of every kind and mix."""
    rnd = random.Random(1825)
    types = ["ping", "http", "dns", "snmp_cpu"]  # active types: no one-per-device rule
    async with rt.sessionmaker() as session:
        parents: dict[int, int | None] = {}
        gids: list[int] = []
        for i in range(10):
            parent = rnd.choice([None, *gids]) if gids else None
            g = (
                await session.execute(
                    text("INSERT INTO groups (name, parent_id) VALUES (:n, :p) RETURNING id"),
                    {"n": f"g{i}", "p": parent},
                )
            ).scalar_one()
            parents[int(g)] = parent
            gids.append(int(g))
        devices: dict[int, int] = {}
        for i in range(12):
            gid = rnd.choice(gids)
            d = (
                await session.execute(
                    text(
                        "INSERT INTO devices (group_id, name, host) VALUES (:g, :n, '10.9.0.1') "
                        "RETURNING id"
                    ),
                    {"g": gid, "n": f"d{i}"},
                )
            ).scalar_one()
            devices[int(d)] = gid
        sensors: dict[int, tuple[str, int]] = {}
        for i in range(60):
            did, typ = rnd.choice(list(devices)), rnd.choice(types)
            s = (
                await session.execute(
                    text(
                        "INSERT INTO sensors (device_id, name, type, config) "
                        "VALUES (:d, :n, :t, '{}') RETURNING id"
                    ),
                    {"d": did, "n": f"s{i}", "t": typ},
                )
            ).scalar_one()
            sensors[int(s)] = (typ, did)
        scopes: dict[int, Scope] = {}
        for i in range(120):
            mode = "all" if i % 15 == 0 else "selected"
            scope = Scope(mode)
            if mode == "selected":
                pick = rnd.random
                if pick() < 0.4:
                    scope.sensor_ids = rnd.sample(list(sensors), rnd.randint(1, 5))
                if pick() < 0.5:
                    scope.sensor_types = rnd.sample(types, rnd.randint(1, 2))
                if pick() < 0.4:
                    scope.group_ids = rnd.sample(gids, rnd.randint(1, 3))
                if pick() < 0.4:
                    scope.device_ids = rnd.sample(list(devices), rnd.randint(1, 3))
            rid = (
                await session.execute(
                    text(
                        "INSERT INTO alert_rules (name, on_statuses) VALUES (:n, '{down}') "
                        "RETURNING id"
                    ),
                    {"n": f"r{i}"},
                )
            ).scalar_one()
            await rule_scope.save(session, int(rid), scope)
            scopes[int(rid)] = scope.normalized()
        await session.commit()

        counts = await rule_scope.counts(session, scopes)
        stored = {}
        for r in await session.execute(
            text(rule_scope.matches_cte(stored=True) + " SELECT rule_id, sensor_id FROM sc_m"),
            {"sc_ids": list(scopes)},
        ):
            stored.setdefault(int(r.rule_id), set()).add(int(r.sensor_id))
        assert await rule_scope.load(session, list(scopes)) == scopes
        empties = 0
        for rid, scope in scopes.items():
            want = reference(scope, sensors, devices, parents)
            empties += not want
            covers = {
                int(x[0])
                for x in await session.execute(
                    text("SELECT id FROM sensors WHERE alert_rule_covers(:r, id)"), {"r": rid}
                )
            }
            assert covers == want, (scope, covers ^ want)
            if scope.mode == "selected":
                assert stored.get(rid, set()) == want, scope
            cte, cond, params = rule_scope.sensor_filter(scope)
            draft = {
                int(x[0])
                for x in await session.execute(
                    text(cte + f" SELECT se.id FROM sensors se WHERE {cond}"), params
                )
            }
            assert draft == want, scope
            assert counts[rid] == len(want), scope
        assert 0 < empties < len(scopes)  # some scopes match nothing, most match something
        # an unknown rule / sensor never matches
        assert (await session.execute(text("SELECT alert_rule_covers(0, 1)"))).scalar() is False


@requires_db
async def test_api_scope_kinds_legacy_and_validation(rt: Runtime, admin: httpx.AsyncClient) -> None:
    mail = await channel(admin, "mail")
    top = await group(admin, "Top")
    mid = await group(admin, "Mid", top)
    leaf = await group(admin, "Leaf", mid)
    other = await group(admin, "Other")
    d1 = await make_device(admin, name="d1", host="10.1.0.1", group_id=leaf)
    d2 = await make_device(admin, name="d2", host="10.1.0.2", group_id=other)
    p1 = (await make_sensor(admin, d1["id"], "ping", name="p1"))["id"]
    h1 = (await make_sensor(admin, d1["id"], "http", {"url": "http://127.0.0.1/"}, name="h1"))["id"]
    p2 = (await make_sensor(admin, d2["id"], "ping", name="p2"))["id"]
    h2 = (await make_sensor(admin, d2["id"], "http", {"url": "http://127.0.0.1/"}, name="h2"))["id"]

    # each kind and the mixes (preview = the read model's count)
    assert await matched(admin, sc(sensor_ids=[p1, h2])) == sorted([p1, h2])
    assert await matched(admin, sc(sensor_types=["http"])) == sorted([h1, h2])
    assert await matched(admin, sc(group_ids=[top])) == sorted([p1, h1])  # two levels below
    assert await matched(admin, sc(group_ids=[mid, other])) == sorted([p1, h1, p2, h2])
    assert await matched(admin, sc(device_ids=[d2["id"]])) == sorted([p2, h2])
    assert await matched(admin, sc(sensor_types=["http"], group_ids=[top])) == [h1]
    assert await matched(admin, sc(sensor_types=["ping"], device_ids=[d2["id"]])) == [p2]
    assert await matched(
        admin, sc(sensor_types=["ping"], group_ids=[top], device_ids=[d2["id"]])
    ) == sorted([p1, p2])
    # the explicit sensors are added to what the filter matches
    assert await matched(admin, sc(sensor_ids=[h2], sensor_types=["ping"])) == sorted([p1, p2, h2])
    assert await matched(admin, sc(mode="all")) == sorted([p1, h1, p2, h2])
    # selected with nothing in it: previews nothing (never all)
    r = await preview(admin, sc())
    assert r.status_code == 200 and r.json() == {
        "matched_sensor_count": 0,
        "scope_empty": True,
        "sensors": [],
        "truncated": False,
    }

    # create with a scope: read model
    r = await rule(admin, [mail], name="Backup", scope=sc(sensor_types=["http"], group_ids=[top]))
    assert r["scope"] == full(sensor_types=["http"], group_ids=[top])
    assert (r["scope_empty"], r["matched_sensor_count"], r["sensor_id"], r["sensor_name"]) == (
        False,
        1,
        None,
        None,
    )
    # legacy input: sensor_id N -> selected [N]; read: sensor_id N
    legacy = await rule(admin, [mail], name="Legacy", sensor_id=p2)
    assert legacy["scope"] == full(sensor_ids=[p2])
    assert (legacy["sensor_id"], legacy["sensor_name"], legacy["matched_sensor_count"]) == (
        p2,
        "p2",
        1,
    )
    glob = await rule(admin, [mail], name="Global", sensor_id=None)
    assert glob["scope"] == full("all") and glob["sensor_id"] is None
    assert glob["matched_sensor_count"] == 4
    # one sensor given as a scope reads as the legacy sensor_id too
    one = await rule(admin, [mail], name="One", scope=sc(sensor_ids=[h1]))
    assert one["sensor_id"] == h1
    # `scope` wins over `sensor_id`
    both = await rule(admin, [mail], name="Both", sensor_id=p1, scope=sc("all"))
    assert both["scope"]["mode"] == "all" and both["sensor_id"] is None

    # PATCH: legacy sensor_id, scope replace, nothing -> unchanged
    r = await admin.patch(f"/api/alert-rules/{glob['id']}", json={"sensor_id": h2})
    assert r.status_code == 200 and r.json()["scope"] == full(sensor_ids=[h2])
    r = await admin.patch(f"/api/alert-rules/{glob['id']}", json={"sensor_id": None})
    assert r.json()["scope"] == full("all")
    r = await admin.patch(
        f"/api/alert-rules/{glob['id']}", json={"scope": sc(device_ids=[d1["id"]])}
    )
    assert r.json()["scope"] == full(device_ids=[d1["id"]]) and r.json()["sensor_id"] is None
    r = await admin.patch(f"/api/alert-rules/{glob['id']}", json={"name": "Renamed"})
    assert r.json()["scope"] == full(device_ids=[d1["id"]])

    # list filter: global = mode all; N = selected rules matching N now
    r = await admin.get("/api/alert-rules", params={"sensor_id": "global"})
    assert [x["name"] for x in r.json()["items"]] == ["Both"]
    r = await admin.get("/api/alert-rules", params={"sensor_id": h1})
    assert [x["name"] for x in r.json()["items"]] == ["Backup", "One", "Renamed"]
    r = await admin.get("/api/alert-rules", params={"sensor_id": p2})
    assert [x["name"] for x in r.json()["items"]] == ["Legacy"]
    listed = {x["name"]: x for x in (await admin.get("/api/alert-rules")).json()["items"]}
    assert {k: v["matched_sensor_count"] for k, v in listed.items()} == {
        "Backup": 1,
        "Both": 4,
        "Legacy": 1,
        "One": 1,
        "Renamed": 2,
    }

    # validation (422, loc as in api.md); nothing is written
    base = {"name": "x", "on_statuses": ["down"], "channel_ids": [mail]}
    cases = [
        (sc("all", sensor_ids=[p1]), ["body", "scope"]),
        (sc(), ["body", "scope"]),
        (sc(sensor_ids=[999999]), ["body", "scope", "sensor_ids"]),
        (sc(group_ids=[999999]), ["body", "scope", "group_ids"]),
        (sc(device_ids=[999999]), ["body", "scope", "device_ids"]),
        (sc(sensor_types=["nope"]), ["body", "scope", "sensor_types"]),
    ]
    for scope, loc in cases:
        r = await admin.post("/api/alert-rules", json={**base, "scope": scope})
        assert r.status_code == 422, (scope, r.text)
        assert r.json()["error"]["details"][0]["loc"] == loc, r.text
        if scope["mode"] == "selected" and len(scope) == 1:
            continue  # the empty scope is allowed by the preview
        assert (await preview(admin, scope)).status_code == 422
    assert (
        await admin.post("/api/alert-rules", json={**base, "scope": {"mode": "some"}})
    ).status_code == 422
    r = await admin.post("/api/alert-rules", json={**base, "sensor_id": 999999})
    assert r.json()["error"]["details"][0]["loc"] == ["body", "sensor_id"]
    r = await admin.patch(f"/api/alert-rules/{one['id']}", json={"scope": None})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["body", "scope"]
    r = await admin.patch(f"/api/alert-rules/{one['id']}", json={"scope": sc()})
    assert r.status_code == 422
    assert (await admin.get(f"/api/alert-rules/{one['id']}")).json()["scope"] == full(
        sensor_ids=[h1]
    )
    assert len((await admin.get("/api/alert-rules")).json()["items"]) == 5


@requires_db
async def test_preview_order_limit_and_permissions(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    b = await make_device(admin, name="b-sw", host="10.2.0.2")
    a = await make_device(admin, name="a-sw", host="10.2.0.1")
    ids = []
    for d in (b, a):
        for n in ("z", "m", "a"):
            ids.append((await make_sensor(admin, d["id"], "ping", name=n))["id"])
    r = await preview(admin, sc(sensor_types=["ping"]), limit=4)
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["matched_sensor_count"], out["truncated"], out["scope_empty"]) == (6, True, False)
    assert [(x["device_name"], x["sensor_name"]) for x in out["sensors"]] == [
        ("a-sw", "a"),
        ("a-sw", "m"),
        ("a-sw", "z"),
        ("b-sw", "a"),
    ]
    first = out["sensors"][0]
    assert set(first) == {
        "sensor_id",
        "sensor_name",
        "sensor_type",
        "status",
        "device_id",
        "device_name",
        "group_id",
        "group_name",
    }
    assert first["sensor_type"] == "ping" and first["group_name"] == "Default"
    assert (await preview(admin, sc(), limit=0)).status_code == 422
    assert (await preview(admin, sc(), limit=201)).status_code == 422
    # default limit 50; mode all
    r = await preview(admin, sc("all"))
    assert r.json()["matched_sensor_count"] == 6 and not r.json()["truncated"]
    # admin only, like rule editing
    r = await viewer.post("/api/alert-rules/scope-preview", json={"scope": sc("all")})
    assert r.status_code == 403
    r = await viewer.get("/api/alert-rules")
    assert r.status_code == 403
    r = await viewer.post(
        "/api/alert-rules",
        json={"name": "x", "on_statuses": ["down"], "channel_ids": [1], "scope": sc("all")},
    )
    assert r.status_code == 403


@requires_db
async def test_deletions_never_widen(rt: Runtime, admin: httpx.AsyncClient) -> None:
    mail = await channel(admin, "mail")
    g = await group(admin, "G")
    sub = await group(admin, "Sub", g)
    d1 = await make_device(admin, name="d1", host="10.3.0.1", group_id=sub)
    d2 = await make_device(admin, name="d2", host="10.3.0.2", group_id=await group(admin, "H"))
    await make_sensor(admin, d1["id"], "ping", name="s1")
    s2 = (await make_sensor(admin, d2["id"], "ping", name="s2"))["id"]
    s3 = (await make_sensor(admin, d2["id"], "ping", name="s3"))["id"]
    single = await rule(admin, [mail], name="Single", sensor_id=s3)
    mixed = await rule(
        admin,
        [mail],
        name="Mixed",
        scope=sc(sensor_ids=[s2], group_ids=[sub], device_ids=[d1["id"]]),
    )
    by_group = await rule(admin, [mail], name="ByGroup", scope=sc(group_ids=[g]))
    typed = await rule(admin, [mail], name="Typed", scope=sc(sensor_types=["ping"]))

    async def get(r: dict[str, Any]) -> dict[str, Any]:
        resp = await admin.get(f"/api/alert-rules/{r['id']}")
        assert resp.status_code == 200, resp.text
        return resp.json()

    # the one sensor of a single-sensor rule: the rule stays, matches nothing (1.7.0 deleted it)
    assert (await admin.delete(f"/api/sensors/{s3}")).status_code == 204
    x = await get(single)
    assert x["scope"] == full() and x["scope_empty"] is True
    assert (x["matched_sensor_count"], x["sensor_id"], x["enabled"]) == (0, None, True)
    assert (await get(typed))["matched_sensor_count"] == 2  # a filter match: nothing changes
    # partial: the sensor reference goes, the others stay
    assert (await admin.delete(f"/api/sensors/{s2}")).status_code == 204
    x = await get(mixed)
    assert x["scope"] == full(group_ids=[sub], device_ids=[d1["id"]]) and not x["scope_empty"]
    assert x["matched_sensor_count"] == 1
    # a device delete removes the device reference
    assert (await admin.delete(f"/api/devices/{d1['id']}")).status_code == 204
    x = await get(mixed)
    assert x["scope"] == full(group_ids=[sub]) and x["matched_sensor_count"] == 0
    # a group delete (with its subgroup) removes every reference below it
    assert (await admin.delete(f"/api/groups/{g}")).status_code == 204
    for r in (mixed, by_group):
        x = await get(r)
        assert x["scope"] == full() and x["scope_empty"] is True, x
        assert x["matched_sensor_count"] == 0
    # an empty rule never matches a new sensor and never fires
    d3 = await make_device(admin, name="d3", host="10.3.0.3")
    await make_sensor(admin, d3["id"], "ping", name="s4")
    for r in (single, mixed, by_group):
        assert (await get(r))["matched_sensor_count"] == 0
    assert (await get(typed))["matched_sensor_count"] == 1
    # the empty rule can still be edited without touching its scope
    r = await admin.patch(f"/api/alert-rules/{single['id']}", json={"delay_s": 30})
    assert r.status_code == 200 and r.json()["scope_empty"] is True


@requires_db
async def test_engine_follows_the_scope(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    await settings(admin, alert_grouping_enabled=False)
    mail = await channel(admin, "mail")
    g, h = await group(admin, "Branch"), await group(admin, "Head office")
    _, a = await lab(admin, ("Ping", "Port1"), name="sw-a", host="10.4.0.1", group_id=g)
    dev_b, b = await lab(admin, ("Ping", "Port1"), name="sw-b", host="10.4.0.2", group_id=h)
    http = (
        await make_sensor(admin, dev_b["id"], "http", {"url": "http://127.0.0.1/"}, name="Web")
    )["id"]
    await all_up(rt, clock, a)
    await all_up(rt, clock, b)
    await feed(rt, clock, http, HTTP_UP)
    # pings in the branch group, plus the web sensor of sw-b
    r = await rule(admin, [mail], scope=sc(sensor_ids=[http], sensor_types=["ping"], group_ids=[g]))
    for sid in (a["Ping"], a["Port1"], b["Ping"], b["Port1"], http):
        await feed(rt, clock, sid, DOWN)
    await tick(rt, clock, 1)
    assert sorted(x[2] for x in box.log()) == sorted([a["Ping"], a["Port1"], http])
    box.clear()
    for sid in (a["Ping"], a["Port1"], b["Ping"], b["Port1"]):
        await feed(rt, clock, sid, UP)
    await feed(rt, clock, http, HTTP_UP)
    await tick(rt, clock, 1)
    assert sorted(x[2] for x in box.log()) == sorted([a["Ping"], a["Port1"], http])
    assert {x[1] for x in box.log()} == {"recovery"}

    # scope change: sw-b only. A delayed problem of a sensor that left the scope is dropped
    box.clear()
    await admin.patch(f"/api/alert-rules/{r['id']}", json={"delay_s": 60})
    await feed(rt, clock, a["Ping"], DOWN)  # due in 60 s
    resp = await admin.patch(
        f"/api/alert-rules/{r['id']}", json={"scope": sc(device_ids=[dev_b["id"]])}
    )
    assert resp.json()["matched_sensor_count"] == 3
    await feed(rt, clock, b["Ping"], DOWN)
    await tick(rt, clock, 61)
    assert box.log() == [("mail", "problem", b["Ping"])]
    assert not await q(rt, "SELECT 1 FROM alert_state WHERE sensor_id = :s", s=a["Ping"])

    # the empty scope fires for nothing
    box.clear()
    await admin.patch(f"/api/alert-rules/{r['id']}", json={"delay_s": 0})
    resp = await admin.patch(
        f"/api/alert-rules/{r['id']}", json={"scope": sc(sensor_ids=[a["Port1"]])}
    )
    assert resp.status_code == 200
    assert (await admin.delete(f"/api/sensors/{a['Port1']}")).status_code == 204
    for sid in (b["Port1"], http):
        await feed(rt, clock, sid, DOWN)
    await tick(rt, clock, 5)
    assert box.items == []


@requires_db
async def test_grouping_with_a_multi_sensor_rule(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    """A device-scoped rule takes part in per-device grouping like a global rule: three
    sensors of one device fail -> one incident message; a sensor outside the scope is no
    member."""
    mail = await channel(admin, "mail")
    dev, ids = await lab(admin)
    _, other = await lab(admin, ("Ping",), name="other", host="10.0.0.9")
    await rule(admin, [mail], scope=sc(device_ids=[dev["id"]]))
    await all_up(rt, clock, ids)
    await all_up(rt, clock, other)
    for n in T3:
        await feed(rt, clock, ids[n], DOWN)
    await feed(rt, clock, other["Ping"], DOWN)
    await tick(rt, clock, 30)
    assert box.log() == [("mail", "incident_problem", tuple(sorted(ids[n] for n in T3)))]


@requires_db
async def test_existing_problems_on_scope_change(
    rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    await settings(admin, alert_grouping_enabled=False)
    mail = await channel(admin, "mail")
    _, ids = await lab(admin, ("Ping", "Port1", "HTTP"))
    await all_up(rt, clock, ids)
    r = await rule(admin, [mail], scope=sc(sensor_ids=[ids["Ping"]]))
    for n in ("Ping", "Port1"):
        await feed(rt, clock, ids[n], DOWN)
    await tick(rt, clock, 5)
    assert box.log() == [("mail", "problem", ids["Ping"])]
    box.clear()
    body = {
        "on_statuses": ["down", "up"],
        "channel_ids": [mail],
        "scope": sc(sensor_ids=[ids["Ping"], ids["Port1"]]),
    }
    # an edit: the rule's live row counts as already handled, the newly covered one is new
    resp = await admin.post(
        "/api/alert-rules/existing-problems/preview", json={**body, "rule_id": r["id"]}
    )
    assert resp.status_code == 200, resp.text
    out = resp.json()
    assert (out["rule_id"], out["sensor_count"], out["already_handled"]) == (r["id"], 1, 1)
    # a create form (no rule): both
    out = (await admin.post("/api/alert-rules/existing-problems/preview", json=body)).json()
    assert (out["sensor_count"], out["already_handled"]) == (2, 0)
    # by type: the same sensors
    typed = {**body, "scope": sc(sensor_types=["ping"])}
    out = (await admin.post("/api/alert-rules/existing-problems/preview", json=typed)).json()
    assert out["sensor_count"] == 2
    assert (
        await admin.post(
            "/api/alert-rules/existing-problems/preview", json={**body, "rule_id": 999999}
        )
    ).status_code == 404
    assert (
        await admin.post(
            "/api/alert-rules/existing-problems/preview",
            json={**body, "scope": sc(sensor_ids=[999999])},
        )
    ).status_code == 422
    out = (
        await admin.post("/api/alert-rules/existing-problems/preview", json={**body, "scope": sc()})
    ).json()
    assert out["sensor_count"] == 0
    # save, then the action exactly as after a create
    resp = await admin.patch(f"/api/alert-rules/{r['id']}", json={"scope": body["scope"]})
    assert resp.status_code == 200
    got = (await admin.get(f"/api/alert-rules/{r['id']}/existing-problems")).json()
    assert (got["sensor_count"], got["already_handled"]) == (1, 1)
    resp = await admin.post(
        f"/api/alert-rules/{r['id']}/existing-problems",
        json={"request_id": str(uuid.uuid4()), "action": "notify"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["sensor_count"] == 1
    await tick(rt, clock, 1)
    assert box.log() == [("mail", "problem", ids["Port1"])]  # Ping is not sent again
    # the problems view filter follows the scope
    page = (await admin.get("/api/sensors", params={"alert_rule_id": r["id"]})).json()
    assert sorted(x["id"] for x in page["items"]) == sorted([ids["Ping"], ids["Port1"]])


@requires_db
async def test_audit_carries_the_scope(rt: Runtime, admin: httpx.AsyncClient, feats: Any) -> None:
    feats(audit=True)
    mail = await channel(admin, "mail")
    d = await make_device(admin, name="d", host="10.5.0.1")
    s = (await make_sensor(admin, d["id"], "ping", name="p"))["id"]
    r = await rule(admin, [mail], sensor_id=s)
    await admin.patch(f"/api/alert-rules/{r['id']}", json={"scope": sc(device_ids=[d["id"]])})
    await admin.patch(f"/api/alert-rules/{r['id']}", json={"scope": sc(device_ids=[d["id"]])})
    await admin.delete(f"/api/alert-rules/{r['id']}")
    rows = await q(
        rt,
        "SELECT action, changes FROM audit_log WHERE action LIKE 'alert_rule.%' ORDER BY id",
    )
    assert [x["action"] for x in rows] == [
        "alert_rule.create",
        "alert_rule.update",  # the unchanged second PATCH is not audited
        "alert_rule.delete",
    ]
    # nested values are flattened by the audit log (`scope.mode`, `scope.sensor_ids`, ...)
    created = rows[0]["changes"]
    assert created["scope.mode"] == [None, "selected"]
    assert created["scope.sensor_ids"] == [None, [s]]
    assert "sensor_id" not in created
    assert rows[1]["changes"] == {
        "scope.sensor_ids": [[s], []],
        "scope.device_ids": [[], [d["id"]]],
    }
    assert rows[2]["changes"]["scope.device_ids"] == [[d["id"]], None]
    assert rows[2]["changes"]["scope.mode"] == ["selected", None]


@requires_db
async def test_assistant_draft_validates_the_scope(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.assistant.features import drafts

    mail = await channel(admin, "mail")
    schema = drafts.propose_tool("alert_rule")["inputSchema"]["json"]
    assert "scope" in schema["properties"]
    base = {"name": "x", "on_statuses": ["down"], "channel_ids": [mail]}
    async with rt.sessionmaker() as session:
        assert await drafts.validate(session, "alert_rule", {**base, "scope": sc("all")}) == []
        errs = await drafts.validate(session, "alert_rule", {**base, "scope": sc()})
        assert errs and errs[0]["loc"] == ["body", "scope"]
        errs = await drafts.validate(
            session, "alert_rule", {**base, "scope": sc(sensor_types=["nope"])}
        )
        assert errs and errs[0]["loc"] == ["body", "scope", "sensor_types"]


# ------------------------------------------------------------------ migration 0025
@requires_db
@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_migration_0025_up_down_with_rows(mode: str, rt: Runtime) -> None:
    from alembic.script import ScriptDirectory

    from netmon.db.migrate import _alembic_config
    from tests.test_migrations import _alembic

    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    down = str(ScriptDirectory.from_config(_alembic_config()).get_revision("0025").down_revision)
    name = f"netmon_test_sc_{secrets.token_hex(3)}"
    adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await adm.execute(f'CREATE DATABASE "{name}"')
    engine = make_engine(db_url_for(name).replace("postgresql://", "postgresql+asyncpg://"))
    url = db_url_for(name)

    async def snapshot(conn: asyncpg.Connection) -> list[Any]:
        cols = await conn.fetch(
            "SELECT table_name, column_name, data_type, column_default, is_nullable "
            "FROM information_schema.columns WHERE table_schema = 'public' ORDER BY 1, 2"
        )
        cons = await conn.fetch(
            "SELECT conrelid::regclass::text AS t, conname, pg_get_constraintdef(oid) AS d "
            "FROM pg_constraint WHERE connamespace = 'public'::regnamespace ORDER BY 1, 2"
        )
        idx = await conn.fetch(
            "SELECT tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' "
            "ORDER BY 1, 2"
        )
        fns = await conn.fetch(
            "SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace "
            "AND proname LIKE 'alert_rule%' ORDER BY 1"
        )
        return [list(map(dict, x)) for x in (cols, cons, idx, fns)]

    try:
        async with engine.connect() as c:
            await c.run_sync(lambda s: _alembic(s, "upgrade", down))
            await c.commit()
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        conn = await asyncpg.connect(_plain(url))
        try:
            before = await snapshot(conn)
            gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
            did = await conn.fetchval(
                "INSERT INTO devices (group_id, name, host) VALUES ($1, 'd', 'h') RETURNING id", gid
            )
            s1, s2 = [
                await conn.fetchval(
                    "INSERT INTO sensors (device_id, name, type, config) "
                    "VALUES ($1, $2, 'ping', '{}') RETURNING id",
                    did,
                    n,
                )
                for n in ("s1", "s2")
            ]
            r_all = await conn.fetchval(
                "INSERT INTO alert_rules (name, on_statuses) VALUES ('all', '{down}') RETURNING id"
            )
            r_one = await conn.fetchval(
                "INSERT INTO alert_rules (name, sensor_id, on_statuses, enabled) "
                "VALUES ('one', $1, '{down}', false) RETURNING id",
                s1,
            )
            await conn.execute(
                "INSERT INTO alert_state (rule_id, sensor_id, status, problem_since) "
                "VALUES ($1, $2, 'down', now())",
                r_one,
                s1,
            )
        finally:
            await conn.close()

        await run_migrations(engine)  # 0024 -> head
        conn = await asyncpg.connect(_plain(url))
        try:
            assert await conn.fetchval("SELECT version_num FROM alembic_version") == (
                migration_head()
            )
            rows = {
                r["name"]: r
                for r in await conn.fetch("SELECT id, name, scope_mode, enabled FROM alert_rules")
            }
            assert (rows["all"]["scope_mode"], rows["one"]["scope_mode"]) == ("all", "selected")
            assert rows["one"]["enabled"] is False  # unchanged
            assert await conn.fetch("SELECT rule_id, sensor_id FROM alert_rule_sensors") == [
                (r_one, s1)
            ]
            assert not await conn.fetchval(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'alert_rules' AND column_name = 'sensor_id'"
            )
            assert await conn.fetchval("SELECT alert_rule_covers($1, $2)", r_one, s1) is True
            assert await conn.fetchval("SELECT alert_rule_covers($1, $2)", r_one, s2) is False
            assert await conn.fetchval("SELECT alert_rule_covers($1, $2)", r_all, s2) is True
            assert await conn.fetchval("SELECT count(*) FROM alert_state") == 1
            # rules 1.7.0 cannot represent
            multi = await conn.fetchval(
                "INSERT INTO alert_rules (name, on_statuses, scope_mode) "
                "VALUES ($1, '{down}', 'selected') RETURNING id",
                "m" * 128,
            )
            await conn.execute(
                "INSERT INTO alert_rule_sensors VALUES ($1, $2), ($1, $3)", multi, s1, s2
            )
            typed = await conn.fetchval(
                "INSERT INTO alert_rules (name, on_statuses, scope_mode, scope_sensor_types) "
                "VALUES ('typed', '{down}', 'selected', '{ping}') RETURNING id"
            )
            grp = await conn.fetchval(
                "INSERT INTO alert_rules (name, on_statuses, scope_mode) "
                "VALUES ('grp', '{down}', 'selected') RETURNING id"
            )
            await conn.execute("INSERT INTO alert_rule_groups VALUES ($1, $2)", grp, gid)
            empty = await conn.fetchval(
                "INSERT INTO alert_rules (name, on_statuses, scope_mode) "
                "VALUES ('empty', '{down}', 'selected') RETURNING id"
            )
            one2 = await conn.fetchval(
                "INSERT INTO alert_rules (name, on_statuses, scope_mode) "
                "VALUES ('one2', '{down}', 'selected') RETURNING id"
            )
            await conn.execute("INSERT INTO alert_rule_sensors VALUES ($1, $2)", one2, s2)
            # a deleted group drops its reference, never the rule
            await conn.execute("DELETE FROM groups WHERE id = $1", gid)
            assert await conn.fetchval("SELECT count(*) FROM alert_rules") == 7
            assert await conn.fetchval("SELECT count(*) FROM alert_rule_sensors") == 0
        finally:
            await conn.close()
        # put the tree back for the downgrade checks
        conn = await asyncpg.connect(_plain(url))
        try:
            gid = await conn.fetchval("INSERT INTO groups (name) VALUES ('g') RETURNING id")
            did = await conn.fetchval(
                "INSERT INTO devices (group_id, name, host) VALUES ($1, 'd', 'h') RETURNING id", gid
            )
            s1, s2 = [
                await conn.fetchval(
                    "INSERT INTO sensors (device_id, name, type, config) "
                    "VALUES ($1, $2, 'ping', '{}') RETURNING id",
                    did,
                    n,
                )
                for n in ("s1", "s2")
            ]
            await conn.execute(
                "INSERT INTO alert_rule_sensors VALUES ($1, $3), ($2, $3), ($2, $4), ($5, $4)",
                r_one,
                multi,
                s1,
                s2,
                one2,
            )
            await conn.execute("INSERT INTO alert_rule_groups VALUES ($1, $2)", grp, gid)
        finally:
            await conn.close()

        async with engine.connect() as c:
            await c.run_sync(lambda s: _alembic(s, "downgrade", down))
            await c.commit()
        conn = await asyncpg.connect(_plain(url))
        try:
            assert await conn.fetchval("SELECT version_num FROM alembic_version") == down
            got = {
                r["id"]: (r["name"], r["sensor_id"], r["enabled"])
                for r in await conn.fetch("SELECT id, name, sensor_id, enabled FROM alert_rules")
            }
            suffix = " [scope lost in downgrade]"
            assert got[r_all] == ("all", None, True)
            assert got[r_one] == ("one", s1, False)
            assert got[one2] == ("one2", s2, True)
            assert got[multi] == ("m" * (128 - len(suffix)) + suffix, None, False)
            for rid, nm in ((typed, "typed"), (grp, "grp"), (empty, "empty")):
                assert got[rid] == (nm + suffix, None, False), nm
            # schema exactly as before the upgrade
            assert await snapshot(conn) == before
        finally:
            await conn.close()
        await run_migrations(engine)  # and up again
        conn = await asyncpg.connect(_plain(url))
        try:
            assert await conn.fetchval("SELECT version_num FROM alembic_version") == (
                migration_head()
            )
            modes = dict(await conn.fetch("SELECT name, scope_mode FROM alert_rules"))
            assert modes["one"] == "selected" and modes["all"] == "all"
            assert modes["typed" + " [scope lost in downgrade]"] == "all"  # disabled
        finally:
            await conn.close()
    finally:
        await engine.dispose()
        await adm.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await adm.close()


@requires_db
@pytest.mark.parametrize("grouped", [True, False])
async def test_selected_rule_wins_the_channel_dedupe(
    grouped: bool, rt: Runtime, admin: httpx.AsyncClient, clock: FakeClock, box: Box
) -> None:
    """A problem sent to a channel that a mode-all rule and a selected rule share is sent once,
    by the selected rule (its escalation follows), the same on the ungrouped path and when the
    row is released from a device incident (G2.5, `claim_key` = CLAIM_ORDER)."""
    from netmon.alerts.incidents import claim_key

    if not grouped:
        await settings(admin, alert_grouping_enabled=False)
    mail, esc = await channel(admin, "mail"), await channel(admin, "esc")
    _, ids = await lab(admin)  # five sensors: a device incident collects
    # the global rule has the lower id (rule id alone would let it win)
    await rule(admin, [mail], name="Everything")
    await rule(
        admin,
        [mail],
        name="Ports",
        scope=sc(sensor_ids=[ids["Port1"]]),
        escalation_after_s=60,
        escalation_channel_ids=[esc],
    )
    await all_up(rt, clock, ids)
    await feed(rt, clock, ids["Port1"], DOWN)
    if grouped:
        assert box.items == []  # held for the window
        [inc] = await q(rt, "SELECT * FROM device_incidents")
        await tick(rt, clock, 31)
        [inc] = await q(rt, "SELECT * FROM device_incidents WHERE id = :i", i=inc["id"])
        assert inc["close_reason"] == "below_threshold", inc
    else:
        await tick(rt, clock, 1)
    assert [(c, p["stage"], p["rule"]["name"]) for c, p in box.items] == [
        ("mail", "problem", "Ports")
    ]
    box.clear()
    await tick(rt, clock, 61)
    assert [(c, p["stage"], p["rule"]["name"]) for c, p in box.items] == [
        ("esc", "escalation", "Ports")
    ]
    # the Python order is the SQL order: selected scopes first, then rule id, then sensor id
    rows = [
        type("R", (), {"rule_all": a, "rule_id": rid, "sensor_id": sid})()
        for a, rid, sid in ((True, 1, 5), (False, 2, 9), (False, 2, 3), (True, 1, 2))
    ]
    assert [(r.rule_id, r.sensor_id) for r in sorted(rows, key=claim_key)] == [
        (2, 3),
        (2, 9),
        (1, 2),
        (1, 5),
    ]
