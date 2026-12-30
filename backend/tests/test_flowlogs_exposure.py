"""[1.10.0 search, exposure] Internet exposure (architecture § 15.2.36, api.md "[exposure]"), in
the suite's database mode (CI runs both):

- pure: the public rule (RFC 1918, CGNAT, link-local, loopback, multicast, unspecified, IPv6 ULA
  and the customer's named CIDR blocks), the base expression and its chunks, `search_q` reasons;
- through ingest (the simulator's `public_inbound` scenario): the rows exactly as the scenario's
  `expect`, inbound only (egress replies, unknown direction and private / CGNAT / IPv6 non-public
  sources excluded), sensitive first, top sources with `more_sources`, the action choice, an
  extra `filter`, the customer's ranges;
- the `search_q` round trip: the records search with the row's filter and the same range returns
  exactly the row's records (count, packets, bytes);
- the guard (`503 search_timeout` / `search_busy`), retention clipping, `no_records_stored`;
- the toggle: OFF → `409 feature_disabled` naming the setting on every endpoint and the export
  kind, `/api/settings/public` byte-identical; the settings' validation;
- no secret in the answer or the CSV; the direct CSV = the background operation's bytes."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from netmon.api.errors import ApiError
from netmon.aws.flowlogs import exposure, search
from netmon.aws.flowlogs import settings as fls
from netmon.cloud.graph import Res
from netmon.cloud.lookup import MemoryLookup
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import (
    ACCT,
    AKID,
    BUCKET,
    FL,
    LOG_GROUP,
    REGION,
    SECRET,
    A,
    execute,
    feats,
    insert_source,
    poll,
    rows,
)

VPC = "vpc-0a1b2c3d4e5f67890"
SUB = "subnet-0123456789abcdef0"
INST = "i-0123456789abcdef0"
CFG: dict[str, Any] = {**fls.DEFAULTS}


# ================================================================ pure
@pytest.mark.parametrize(
    ("ip", "public"),
    [
        ("203.0.113.10", True),
        ("8.8.8.8", True),
        ("10.1.2.3", False),
        ("172.16.0.1", False),
        ("172.32.0.1", True),
        ("192.168.1.1", False),
        ("100.64.0.1", False),  # CGNAT
        ("100.127.255.254", False),
        ("100.128.0.1", True),
        ("169.254.169.254", False),  # link-local (the metadata service)
        ("127.0.0.1", False),
        ("224.0.0.251", False),  # multicast
        ("0.0.0.0", False),
        ("2a00:1450:4001::1", True),
        ("fd00::5", False),  # ULA
        ("fc00::1", False),
        ("fe80::1", False),
        ("::1", False),
        ("ff02::1", False),
        ("::", False),
    ],
)
def test_public_rule(ip: str, public: bool) -> None:
    assert exposure.is_public(ip, CFG) is public


def test_public_rule_customer_ranges() -> None:
    cfg = {
        **CFG,
        "cloud_traffic_cidr_blocks": [
            {"name": "office", "cidr": "198.51.100.0/24"},
            {"name": "inside", "cidr": "10.20.0.0/16"},  # inside RFC 1918: adds nothing
            {"name": "v6 office", "cidr": "2001:db8:1::/48"},
        ],
    }
    assert not exposure.is_public("198.51.100.20", cfg)
    assert exposure.is_public("198.51.101.1", cfg)
    assert not exposure.is_public("2001:db8:1::9", cfg)
    assert exposure.is_public("2001:db8:2::9", cfg)
    nets = [str(n) for n in exposure.non_public(cfg)]
    assert nets[-2:] == ["198.51.100.0/24", "2001:db8:1::/48"]
    assert "10.20.0.0/16" not in nets


def test_base_expression_and_chunks() -> None:
    assert exposure.base_expr(CFG, "all") == (
        "direction = in AND NOT src_ip IN (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, "
        "100.64.0.0/10, fc00::/7, 169.254.0.0/16, 127.0.0.0/8, 224.0.0.0/4, 0.0.0.0, "
        "fe80::/10, ::1, ff00::/8, ::)"
    )
    assert exposure.base_expr(CFG, "reject").endswith(" AND action = REJECT")
    small = {**CFG, "cloud_traffic_filter_max_in_values": 5}
    expr = exposure.base_expr(small, "all")
    assert expr.count("NOT src_ip IN (") == 3  # 13 ranges in chunks of 5
    base = exposure.base_expr(CFG, "accept")
    q, why = exposure.search_q(base, A, 6, 3389, None, CFG)
    assert why is None and q == f"eni = {A} AND protocol = tcp AND dst_port = 3389 AND {base}"
    q, why = exposure.search_q(base, A, 47, 0, "port = 1", CFG)
    assert q is not None and q.startswith(f"eni = {A} AND protocol = gre AND dst_port = 0 AND ")
    assert q.endswith(" AND (port = 1)")
    assert exposure.search_q(base, "eni-x", 6, 22, None, CFG) == (None, "eni_id")
    tight = {**CFG, "cloud_traffic_filter_max_chars": 100}
    assert exposure.search_q(base, A, 6, 22, None, tight) == (None, "too_long")
    assert exposure.is_sensitive(6, 3389, exposure.sensitive_ports(CFG))
    assert not exposure.is_sensitive(1, 22, exposure.sensitive_ports(CFG))  # no port in ICMP
    assert exposure.sensitive_ports(CFG) == fls.EXPOSURE_SENSITIVE_PORTS


# ================================================================ through ingest
def _scenario(rt: Runtime, mock: Any, **kw: Any) -> dict[str, Any]:
    import mock_flowlogs_control

    scenarios: list[dict[str, Any]] = []
    mock_flowlogs_control.apply(
        mock.state,
        {
            "scenarios": [
                {
                    "name": "public_inbound",
                    "bucket": BUCKET,
                    "prefix": "central/",
                    "account": ACCT,
                    "region": REGION,
                    "fl": FL,
                    "vpc": VPC,
                    "subnet": SUB,
                    "eni": A,
                    "end": int(rt.clock.now().timestamp()),
                    **kw,
                }
            ]
        },
        scenarios,
    )
    return scenarios[0]["expect"]  # type: ignore[no-any-return]


async def _on(admin: httpx.AsyncClient) -> None:
    await feats(admin, cloud_traffic=True, audit=True)
    r = await admin.put("/api/settings", json={"flows_exposure_enabled": True})
    assert r.status_code == 200 and r.json()["flows_exposure_enabled"] is True


async def _data(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> dict[str, Any]:
    await _on(admin)
    exp = _scenario(rt, fl_env["mock"])
    sid = await insert_source(rt, raw_store=True)
    assert (await poll(rt, sid))["ok"]
    t0 = datetime.fromtimestamp(exp["t0"], UTC)
    until = rt.clock.now().replace(microsecond=0) + timedelta(minutes=1)
    return {
        "exp": exp,
        "sid": sid,
        "rng": {"since": (t0 - timedelta(minutes=5)).isoformat(), "until": until.isoformat()},
    }


async def _exposure(c: httpx.AsyncClient, rng: dict[str, str], **kw: Any) -> dict[str, Any]:
    r = await c.get("/api/flows/cloud/exposure", params={**rng, **kw})
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def _row(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "eni": item["target"]["eni"],
        "protocol": item["protocol"],
        "port": item["port"],
        "sensitive": item["sensitive"],
        "public_sources": item["public_sources"],
        "records": item["records"],
        "accept": item["accept"],
        "reject": item["reject"],
    }


async def _records(
    c: httpx.AsyncClient, rng: dict[str, str], q: str, action: str = "all"
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cursor = None
    while True:
        params = {**rng, "filter": q, "action": action, "limit": 1000}
        if cursor:
            params["cursor"] = cursor
        r = await c.get("/api/flows/search/records", params={**params, "source": "cloud"})
        assert r.status_code == 200, r.text
        page = r.json()
        out += page["items"]
        cursor = page["next_cursor"]
        if not cursor:
            return out


async def _round_trip(c: httpx.AsyncClient, rng: dict[str, str], ans: dict[str, Any]) -> None:
    """Every row's `search_q` opened in the records search (same range): the same records."""
    assert ans["items"]
    for it in ans["items"]:
        assert it["search_q"] is not None and it["search_q_reason"] is None
        recs = await _records(c, rng, it["search_q"])
        assert len(recs) == it["records"], it["search_q"]
        assert sum(r["packets"] for r in recs) == it["packets"]
        assert sum(r["bytes"] for r in recs) == it["bytes"]
        acc = [r for r in recs if r["action"] == "accept"]
        rej = [r for r in recs if r["action"] == "reject"]
        assert {
            "packets": sum(r["packets"] for r in acc),
            "bytes": sum(r["bytes"] for r in acc),
        } == (it["accept"])
        assert {
            "packets": sum(r["packets"] for r in rej),
            "bytes": sum(r["bytes"] for r in rej),
        } == (it["reject"])
        assert {r["src_ip"] for r in recs} >= {t["ip"] for t in it["top_sources"]}
        assert len({r["src_ip"] for r in recs}) == it["public_sources"]
        assert all(r["direction"] == "in" and r["eni_id"] == it["target"]["eni"] for r in recs)
        assert all((r["dst_port"], r["protocol"]) == (it["port"], it["protocol"]) for r in recs)


@requires_db
async def test_rows_direction_order_top_sources(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, fl_env: Any
) -> None:
    d = await _data(rt, admin, fl_env)
    exp, rng = d["exp"], d["rng"]
    ans = await _exposure(viewer, rng)
    assert [_row(i) for i in ans["items"]] == [
        {k: v for k, v in r.items() if k != "not_public"} for r in exp["rows"]
    ]
    assert (ans["reason"], ans["truncated"], ans["action"]) == (None, False, "all")
    assert (ans["row_cap"], ans["row_cap_setting"]) == (1000, "cloud_traffic_search_page_max")
    assert ans["top_sources_n"] == 5 and ans["sensitive_ports"] == fls.EXPOSURE_SENSITIVE_PORTS
    assert ans["untrusted_fields"] == ["items.target.name"]
    assert ans["clipped"] is False and ans["retention_h"] == 72
    assert ans["sources"] == [
        {
            "id": d["sid"],
            "name": "central-logs",
            "raw_store": True,
            "records_from": ans["sources"][0]["records_from"],
            "deleted": False,
        }
    ]
    rdp, web = ans["items"]
    # the sensitive row first although it has fewer public sources
    assert (rdp["port"], rdp["sensitive"], web["port"], web["sensitive"]) == (
        3389,
        True,
        443,
        False,
    )
    assert rdp["target"] == {
        "eni": A,
        "instance_id": INST,
        "name": None,
        "subnet_id": SUB,
        "vpc_id": VPC,
    }
    assert rdp["protocol_name"] == "tcp"
    # top sources: packets first; each source once, its action mix; nothing cut silently
    tops = {t["ip"]: t for t in rdp["top_sources"]}
    assert set(tops) == {"203.0.113.10", "198.51.100.20", "192.0.2.30"}
    assert {ip: t["action_mix"] for ip, t in tops.items()} == {
        "203.0.113.10": "accept",
        "198.51.100.20": "reject",
        "192.0.2.30": "mixed",
    }
    assert all(t["packets"] == 20 and t["bytes"] == 1200 for t in tops.values())
    assert [t["ip"] for t in rdp["top_sources"]] == sorted(tops)  # ties: by address
    assert rdp["more_sources"] == 0
    for ip in exp["rows"][0]["not_public"]:
        assert ip not in tops
    # first / last seen: the scenario's minutes
    assert rdp["first_seen"] == datetime.fromtimestamp(exp["t0"], UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    assert rdp["last_seen"] == datetime.fromtimestamp(exp["end"] - 1, UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    # N top sources, the rest counted
    r = await admin.put("/api/settings", json={"cloud_traffic_exposure_top_sources": 2})
    assert r.status_code == 200
    ans2 = await _exposure(viewer, rng)
    rdp2, web2 = ans2["items"]
    assert (len(rdp2["top_sources"]), rdp2["more_sources"]) == (2, 1)
    assert (len(web2["top_sources"]), web2["more_sources"]) == (2, 2)
    assert ans2["top_sources_n"] == 2
    # the action choice: ACCEPT only / REJECT only
    acc = await _exposure(viewer, rng, action="accept")
    assert [(i["port"], i["public_sources"], i["reject"]["packets"]) for i in acc["items"]] == [
        (3389, 2, 0),
        (443, 4, 0),
    ]
    rej = await _exposure(viewer, rng, action="reject")
    assert [(i["port"], i["public_sources"], i["accept"]["packets"]) for i in rej["items"]] == [
        (3389, 2, 0)
    ]
    assert "action = REJECT" in rej["items"][0]["search_q"]
    # an extra narrowing in the search language
    nar = await _exposure(viewer, rng, filter="NOT src_ip = 203.0.113.10")
    assert [(i["port"], i["public_sources"]) for i in nar["items"]] == [(3389, 2), (443, 4)]
    assert nar["filter"]["normalized"] == "src_ip != 203.0.113.10"
    assert nar["items"][0]["search_q"].endswith(" AND (src_ip != 203.0.113.10)")
    bad = await viewer.get(
        "/api/flows/cloud/exposure", params={**rng, "filter": "dst_port = 1 AND prt = 2"}
    )
    assert bad.status_code == 422
    e = bad.json()["error"]["details"][0]
    assert (e["code"], e["start"], e["end"]) == ("unknown_field", 17, 20)  # the caller's text
    # the customer's internal ranges are not public
    r = await admin.put(
        "/api/settings",
        json={"cloud_traffic_cidr_blocks": [{"name": "office", "cidr": "203.0.113.0/24"}]},
    )
    assert r.status_code == 200
    cust = await _exposure(viewer, rng)
    assert [(i["port"], i["public_sources"]) for i in cust["items"]] == [(3389, 2)]
    assert "203.0.113.0/24)" in cust["items"][0]["search_q"]
    await _round_trip(viewer, rng, cust)


@requires_db
async def test_search_q_round_trip(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, fl_env: Any
) -> None:
    d = await _data(rt, admin, fl_env)
    rng = d["rng"]
    # IPv6 and edge rows copied from a stored inbound record: a public IPv6 source, a ULA and a
    # link-local one (not public), an unknown-direction and an egress record from a public
    # address (not inbound) and a twin-free inbound REJECT
    for src, direction, port, action in (
        ("2a00:1450:4001::1", 1, 5432, 1),
        ("2a00:1450:4001::2", 1, 5432, 2),
        ("fd00::5", 1, 5432, 1),
        ("fe80::1", 1, 5432, 1),
        ("8.8.4.4", 0, 5432, 1),
        ("8.8.4.4", 2, 5432, 1),
    ):
        await execute(
            rt,
            "INSERT INTO cloud_traffic_records (start_ts, end_ts, source_id, exporter_id, "
            "if_index, "
            "src_ip, dst_ip, src_port, dst_port, protocol, packets, bytes, action, direction, "
            "counted) SELECT start_ts, end_ts, source_id, exporter_id, if_index, "
            "CAST(:s AS inet), dst_ip, 50000, :p, protocol, 7, 700, :a, :d, true "
            "FROM cloud_traffic_records WHERE direction = 1 AND dst_port = 3389 "
            "ORDER BY start_ts, id LIMIT 1",
            s=src,
            p=port,
            a=action,
            d=direction,
        )
    ans = await _exposure(viewer, rng)
    assert [(i["port"], i["public_sources"], i["sensitive"]) for i in ans["items"]] == [
        (3389, 3, True),
        (5432, 2, True),  # sensitive, 2 sources: after 3389 (3 sources), before 443
        (443, 4, False),
    ]
    pg = ans["items"][1]
    assert pg["accept"] == {"packets": 7, "bytes": 700}
    assert pg["reject"] == {"packets": 7, "bytes": 700}
    assert {t["ip"] for t in pg["top_sources"]} == {"2a00:1450:4001::1", "2a00:1450:4001::2"}
    await _round_trip(viewer, rng, ans)
    for kw in ({"action": "accept"}, {"action": "reject"}, {"filter": "src_port = 40000-40209"}):
        await _round_trip(viewer, rng, await _exposure(viewer, rng, **kw))


@requires_db
async def test_reason_clipping_and_guard(
    rt: Runtime,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    fl_env: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _on(admin)
    now = rt.clock.now().replace(microsecond=0)
    rng = {"since": (now - timedelta(days=5)).isoformat(), "until": now.isoformat()}
    # no source stores records: said so (the page tells how to turn the store on)
    ans = await _exposure(viewer, rng)
    assert (ans["reason"], ans["items"], ans["sources"]) == ("no_records_stored", [], [])
    sid = await insert_source(rt, raw_store=False)
    ans = await _exposure(viewer, rng)
    assert ans["reason"] == "no_records_stored" and ans["sources"][0]["id"] == sid
    await execute(rt, "UPDATE cloud_traffic_sources SET raw_store = true WHERE id = :i", i=sid)
    ans = await _exposure(viewer, rng)
    assert ans["reason"] is None and ans["items"] == []
    # beyond the retention: clipped, with the boundary like the search
    assert ans["clipped"] is True
    boundary = now - timedelta(hours=72)
    assert abs(datetime.fromisoformat(ans["records_since"]).timestamp() - boundary.timestamp()) < 5
    # the range rules
    r = await viewer.get(
        "/api/flows/cloud/exposure", params={"since": rng["until"], "until": rng["since"]}
    )
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["query", "since"]
    far = {"since": (now - timedelta(days=40)).isoformat(), "until": now.isoformat()}
    assert (await viewer.get("/api/flows/cloud/exposure", params=far)).status_code == 422
    # the guard: no free slot → 503 search_busy (the slots are the records search's, shared)
    await admin.put(
        "/api/settings",
        json={"cloud_traffic_search_timeout_ms": 200, "cloud_traffic_search_concurrency": 1},
    )
    async with rt.sessionmaker() as s:
        cfg = await fls.load(s)
    held, done = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        async with search.guard(rt, cfg):
            held.set()
            await done.wait()

    task = asyncio.create_task(hold())
    await held.wait()
    try:
        r = await viewer.get("/api/flows/cloud/exposure", params=rng)
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "search_busy"
        assert r.json()["error"]["details"] == [{"setting": "cloud_traffic_search_concurrency"}]
    finally:
        done.set()
        await task
    assert (await viewer.get("/api/flows/cloud/exposure", params=rng)).status_code == 200


@requires_db
async def test_guard_timeout(
    rt: Runtime,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    fl_env: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = await _data(rt, admin, fl_env)
    rng = d["rng"]
    # a statement past the timeout → 503 search_timeout naming the setting (a slow plan stands
    # in for a long range on a busy store)
    await admin.put("/api/settings", json={"cloud_traffic_search_timeout_ms": 100})
    monkeypatch.setattr(
        exposure,
        "_GROUPS",
        exposure._GROUPS.replace("ORDER BY", "ORDER BY pg_sleep(0.2) IS NULL, "),  # noqa: SLF001
    )
    for path in ("/api/flows/cloud/exposure", "/api/flows/cloud/exposure.csv"):
        r = await viewer.get(path, params=rng)
        assert r.status_code == 503, path
        assert r.json()["error"] == {
            "code": "search_timeout",
            "message": "Narrow the time range or the filter, or raise "
            "cloud_traffic_search_timeout_ms.",
            "details": [{"timeout_ms": 100, "setting": "cloud_traffic_search_timeout_ms"}],
        }
    monkeypatch.undo()
    assert (await viewer.get("/api/flows/cloud/exposure", params=rng)).status_code == 200


@requires_db
async def test_read_only_transaction(rt: Runtime, admin: httpx.AsyncClient) -> None:
    """The exposure statements run in the guard's READ ONLY transaction."""
    from netmon.aws.flowlogs import rawstore

    async with rt.sessionmaker() as s:
        cfg = await fls.load(s)
    q = exposure.Query(
        exposure.base_expr(cfg, "all"),
        None,
        await _resolved(rt, cfg),
        search.window(rt, cfg, rt.clock.now() - timedelta(hours=1), rt.clock.now()),
        cfg,
        "all",
    )
    rows_, top, more = await exposure.groups(rt, q, limit=10)
    assert (rows_, top, more) == ([], {}, False)
    with pytest.raises(Exception) as w:  # noqa: PT011 - the driver's error
        async with search.guard(rt, cfg) as s:
            from sqlalchemy import text

            await s.execute(text("CREATE TEMP TABLE x (a int)"))
    assert rawstore.pg_code(w.value) == "25006"


async def _resolved(rt: Runtime, cfg: dict[str, Any]) -> Any:
    async with rt.sessionmaker() as s:
        return await search.check(rt, s, None, cfg)


# ================================================================ the toggle
@requires_db
async def test_off_is_today(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    pub_before = (await viewer.get("/api/settings/public")).content
    assert b"flows_exposure" not in pub_before
    st = (await admin.get("/api/settings")).json()
    assert st["flows_exposure_enabled"] is False
    assert st["cloud_traffic_exposure_sensitive_ports"] == fls.EXPOSURE_SENSITIVE_PORTS
    assert st["cloud_traffic_exposure_top_sources"] == 5
    rng = {"since": "2026-12-10T10:00:00Z", "until": "2026-12-10T11:00:00Z"}
    # the feature OFF: the router's gate (unchanged)
    r = await viewer.get("/api/flows/cloud/exposure", params=rng)
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    # the feature ON, the setting OFF: 409 naming the setting
    await feats(admin, cloud_traffic=True)
    pub_feature = (await viewer.get("/api/settings/public")).content
    assert b"flows_exposure" not in pub_feature
    want = {
        "code": "feature_disabled",
        "message": "The Internet exposure view is turned off (flows_exposure_enabled)",
        "details": [{"feature": "cloud_traffic", "setting": "flows_exposure_enabled"}],
    }
    for path in ("/api/flows/cloud/exposure", "/api/flows/cloud/exposure.csv"):
        r = await viewer.get(path, params=rng)
        assert r.status_code == 409 and r.json()["error"] == want, path
    kind = "export.flow_exposure_csv"
    for ep, body in (
        ("/api/operations/estimate", {"kind": kind, "params": rng}),
        ("/api/operations", {"kind": kind, "request_id": str(uuid.uuid4()), "params": rng}),
    ):
        r = await admin.post(ep, json=body)
        assert r.status_code == 409 and r.json()["error"] == want, ep
    # ON: the public settings carry the flag; the view answers
    r = await admin.put("/api/settings", json={"flows_exposure_enabled": True})
    assert r.status_code == 200
    assert (await viewer.get("/api/settings/public")).json()["flows_exposure"] is True
    assert (await viewer.get("/api/flows/cloud/exposure", params=rng)).status_code == 200
    # the setting ON but the feature OFF: not public, the router's gate
    await feats(admin, cloud_traffic=False)
    assert (await viewer.get("/api/settings/public")).content == pub_before
    # OFF again: byte-identical public settings, 409 again
    await feats(admin, cloud_traffic=True)
    await admin.put("/api/settings", json={"flows_exposure_enabled": False})
    assert (await viewer.get("/api/settings/public")).content == pub_feature
    r = await viewer.get("/api/flows/cloud/exposure", params=rng)
    assert r.status_code == 409 and r.json()["error"] == want


@requires_db
async def test_settings_validation(admin: httpx.AsyncClient) -> None:
    for body in (
        {"cloud_traffic_exposure_sensitive_ports": [0]},
        {"cloud_traffic_exposure_sensitive_ports": [65536]},
        {"cloud_traffic_exposure_sensitive_ports": [22, 22]},
        {"cloud_traffic_exposure_sensitive_ports": ["ssh"]},
        {"cloud_traffic_exposure_sensitive_ports": list(range(1, 1026))},
        {"cloud_traffic_exposure_top_sources": 0},
        {"cloud_traffic_exposure_top_sources": 51},
    ):
        r = await admin.put("/api/settings", json=body)
        assert r.status_code == 422, body
    r = await admin.put(
        "/api/settings",
        json={
            "cloud_traffic_exposure_sensitive_ports": [8443, 22],
            "cloud_traffic_exposure_top_sources": 50,
        },
    )
    assert r.status_code == 200
    assert r.json()["cloud_traffic_exposure_sensitive_ports"] == [8443, 22]
    assert r.json()["cloud_traffic_exposure_top_sources"] == 50
    r = await admin.put("/api/settings", json={"cloud_traffic_exposure_sensitive_ports": []})
    assert r.status_code == 200 and r.json()["cloud_traffic_exposure_sensitive_ports"] == []
    for k in ("flows_exposure_enabled", "cloud_traffic_exposure_sensitive_ports"):
        assert fls.reason(k)  # a reason for every key (data-model)
    assert fls.reason("cloud_traffic_exposure_top_sources")


# ================================================================ CSV, secrets
def _walk(doc: Any) -> tuple[set[str], set[str]]:
    keys: set[str] = set()
    values: set[str] = set()
    stack = [doc]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            keys |= set(x)
            stack += list(x.values())
        elif isinstance(x, list):
            stack += x
        elif isinstance(x, str):
            values.add(x)
    return keys, values


@requires_db
async def test_no_secret_names_untrusted(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, fl_env: Any
) -> None:
    d = await _data(rt, admin, fl_env)
    rt.cloud_lookup = MemoryLookup(
        [
            Res(
                None, ACCT, REGION, "instance", INST, SUB, VPC, "=rdp-host", "ok", {"eni_ids": [A]}
            ),
            Res(None, ACCT, REGION, "eni", A, SUB, VPC, None, "ok", {"instance_id": INST}),
        ]
    )
    try:
        ans = await _exposure(viewer, d["rng"])
        csv_ = await viewer.get("/api/flows/cloud/exposure.csv", params=d["rng"])
    finally:
        rt.cloud_lookup = None
    assert ans["names"] == "inventory"
    assert ans["items"][0]["target"]["name"] == "=rdp-host"  # from the inventory, untrusted
    keys, values = _walk(ans)
    for k in ("bucket", "prefix", "log_group", "connection", "connection_id", "access",
              "role_arn", "arn", "access_key_id", "secret_access_key", "flow_log_id"):  # fmt: skip
        assert k not in keys, k
    for v in (BUCKET, "central/", LOG_GROUP, FL, AKID, SECRET):
        assert v not in values, v
        assert v not in csv_.text, v
    assert not any(x.startswith("arn:") for x in values)
    assert "arn:" not in csv_.text
    rows_ = list(csv.reader(io.StringIO(csv_.content.decode("utf-8-sig"))))
    assert rows_[1][1] == "'=rdp-host"  # the formula guard on the untrusted name


@requires_db
async def test_csv_direct_and_background(
    rt: Runtime,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    fl_env: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_ops_api import wait_state

    d = await _data(rt, admin, fl_env)
    rng = d["rng"]
    r = await viewer.get("/api/flows/cloud/exposure.csv", params=rng)
    assert r.status_code == 200 and r.headers["content-type"] == "text/csv; charset=utf-8"
    assert "x-netmon-truncated" not in r.headers
    s = datetime.fromisoformat(rng["since"])
    u = datetime.fromisoformat(rng["until"])
    name = f"flow-exposure-{s.astimezone(UTC):%Y%m%dT%H%M}Z-{u.astimezone(UTC):%Y%m%dT%H%M}Z.csv"
    assert r.headers["content-disposition"] == f'attachment; filename="{name}"'
    assert r.content.startswith("﻿".encode())
    lines = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert lines[0] == list(exposure.CSV_HEADER)
    ans = await _exposure(viewer, rng)
    assert [x[0:9] for x in lines[1:]] == [
        [A, "", INST, SUB, VPC, "tcp", str(i["port"]), "yes" if i["sensitive"] else "no",
         str(i["public_sources"])]
        for i in ans["items"]
    ]  # fmt: skip
    assert [x[20] for x in lines[1:]] == [i["search_q"] for i in ans["items"]]
    assert lines[1][18].startswith("192.0.2.30 packets=20 bytes=1200 mixed; ")
    audit = await rows(
        rt,
        "SELECT changes::text AS c FROM audit_log WHERE action = 'flow_exposure.export' "
        "ORDER BY id",
    )
    assert len(audit) == 1
    j = json.loads(audit[0].c)
    assert j["mode"] == [None, "direct"] and j["rows"] == [None, 2]
    assert "203.0.113.10" not in audit[0].c  # never content
    # the background kind: same bytes and name (pages of one row: the keyset across pages)
    monkeypatch.setattr(exposure, "CSV_PAGE", 1)
    paged = await viewer.get("/api/flows/cloud/exposure.csv", params=rng)
    assert paged.content == r.content
    est = await viewer.post(
        "/api/operations/estimate", json={"kind": "export.flow_exposure_csv", "params": rng}
    )
    assert est.status_code == 200 and est.json() == {
        "rows": 2,
        "direct_max": 100000,
        "direct": True,
    }
    bad = await viewer.post(
        "/api/operations",
        json={"kind": "export.flow_exposure_csv", "request_id": str(uuid.uuid4()),
              "params": {**rng, "filter": "prt = 1"}},
    )  # fmt: skip
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "filter_invalid"
    rt.operations.flush_interval_s, rt.operations.frame_interval_s = 0.2, 0.05
    op = await viewer.post(
        "/api/operations",
        json={"kind": "export.flow_exposure_csv", "request_id": str(uuid.uuid4()),
              "params": rng},
    )  # fmt: skip
    assert op.status_code == 202, op.text
    done = await wait_state(viewer, op.json()["operation"]["id"], "succeeded", "failed")
    assert done["state"] == "succeeded", done
    assert done["counters"] == {"rows": 2, "truncated": 0}
    f = await viewer.get(f"/api/operations/{done['id']}/file")
    assert f.content == r.content
    assert f.headers["content-disposition"] == f'attachment; filename="{name}"'
    audit = await rows(
        rt,
        "SELECT changes::text AS c FROM audit_log WHERE action = 'flow_exposure.export' "
        "AND changes::text LIKE '%background%'",
    )
    assert len(audit) == 1 and '"rows": [null, 2]' in audit[0].c
    # truncation: the first N rows, then said so
    async with rt.sessionmaker() as sess:
        cfg = await fls.load(sess)
        q = await exposure.prepare(rt, sess, cfg, since=s, until=u, action="all", filter_=None)
    chunks = [c async for c in exposure.csv_chunks(rt, q, max_rows=1)]
    assert [(n, t) for _, n, t in chunks] == [(0, False), (1, True)]
    # cancel between pages
    calls = iter([False, True])
    got = [c async for c in exposure.csv_chunks(rt, q, max_rows=10, cancelled=lambda: next(calls))]
    assert [(n, t) for _, n, t in got] == [(0, False), (1, False)]


def test_api_error_type() -> None:
    e = exposure.disabled_error()
    assert isinstance(e, ApiError) and (e.status, e.code) == (409, "feature_disabled")
