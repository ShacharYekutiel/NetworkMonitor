"""[1.10.0 search] Search over the record store (architecture § 15.2.26 / § 15.2.27, api.md
"[1.10.0 search]"), in the suite's database mode (CI runs both):

- `/filter`: FilterInfo, `422 filter_invalid` exactly as the api.md example;
- `/records`: since / until required, keyset paging, a cursor of another query refused, order,
  action, symmetric, retention clipping, the record shape, no location field for viewers;
- the basis rule: no / empty filter → today's answer BYTE FOR BYTE; a coarse filter → the
  summaries plus `filter`; any other filter → the records (`source: "records"`) with sums that
  match hand-computed values (counted rows only; the series from every row); legacy parameters
  with `filter` → 422;
- the guard: a statement past `cloud_traffic_search_timeout_ms` → `503 search_timeout` and the
  next query on the pool has the default timeout; a write in the read-only transaction is
  refused; no free slot → `503 search_busy`;
- names through the inventory lookup (exact / case-insensitive / ambiguous / unknown / timeout);
- `/suggest`; the CSV (direct: header, BOM, name, truncation, formula guard, audit; background:
  the same bytes); the `flows_saved_filters` preference under the 32 KiB cap."""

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
from sqlalchemy import text

from netmon.api.errors import ApiError
from netmon.aws.flowlogs import rawstore, search
from netmon.aws.flowlogs import settings as fls
from netmon.cloud.graph import Res
from netmon.cloud.lookup import MemoryLookup
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import ACCT, A, B, execute, feats, insert_source, poll, put, rows
from tests.test_flowlogs_raw_ingest import _addresses, _object

pytestmark = requires_db
VPC = "vpc-0a1b2c3d4e5f67890"
SUB = "subnet-0123456789abcdef0"
INST = "i-0123456789abcdef0"
RECORD_KEYS = {
    "id", "start", "end", "source_id", "source_name", "account_id", "region", "vpc_id",
    "subnet_id", "eni_id", "instance_id", "eni_name", "instance_name", "subnet_name", "vpc_name",
    "src_ip", "src_port", "src_name", "dst_ip", "dst_port", "dst_name", "protocol",
    "protocol_name", "action", "direction", "flow_direction", "tcp_flags", "tcp_flag_names",
    "pkt_src_ip", "pkt_dst_ip", "packets", "bytes", "log_status", "counted",
}  # fmt: skip


async def _data(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> dict[str, Any]:
    """The four records + NODATA / SKIPDATA of `test_flowlogs_raw_ingest` (store ON)."""
    await feats(admin, cloud_traffic=True)
    k, b = _object(rt)
    put(fl_env["mock"], k, b)
    await _addresses(rt)
    sid = await insert_source(rt, raw_store=True)
    assert (await poll(rt, sid))["ok"]
    until = rt.clock.now().replace(microsecond=0) + timedelta(minutes=1)
    return {
        "sid": sid,
        "since": (until - timedelta(hours=1)).isoformat(),
        "until": until.isoformat(),
    }


def _walk(doc: Any) -> tuple[set[str], set[str]]:
    """Every key and every string value of a JSON document (exact values, no substring)."""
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


def _rng(d: dict[str, Any]) -> dict[str, str]:
    return {"since": d["since"], "until": d["until"]}


# ================================================================ /filter
async def test_filter_check(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    await feats(admin, cloud_traffic=True)
    r = await admin.get(
        "/api/flows/search/filter",
        params={"source": "cloud", "filter": "instance = web-1 AND prt = 1"},
    )
    assert r.status_code == 422
    assert r.json() == {
        "error": {
            "code": "filter_invalid",
            "message": "Unknown field 'prt'",
            "details": [
                {
                    "code": "unknown_field",
                    "message": "Unknown field 'prt' (did you mean 'port'?)",
                    "start": 21,
                    "end": 24,
                    "field": None,
                    "expected": None,
                    "suggestion": "port",
                    "candidates": None,
                    "hint": None,
                    "setting": None,
                }
            ],
        }
    }
    # a name without the inventory: unknown, with the hint
    r = await admin.get(
        "/api/flows/search/filter", params={"source": "cloud", "filter": "instance = web-1"}
    )
    d = r.json()["error"]["details"][0]
    assert (r.status_code, d["code"], d["hint"], d["start"], d["end"]) == (
        422,
        "unknown_name",
        "inventory",
        11,
        16,
    )
    # an id with no data: a warning, not an error; missing filter = empty
    r = await admin.get(
        "/api/flows/search/filter", params={"source": "cloud", "filter": f"eni = {A}"}
    )
    assert r.status_code == 200 and r.json()["warnings"][0]["code"] == "no_data"
    r = await admin.get("/api/flows/search/filter?source=cloud")
    assert r.status_code == 200 and r.json()["empty"] is True and r.json()["coarse"] == {}
    # the limit is a setting
    await admin.put("/api/settings", json={"cloud_traffic_filter_max_chars": 100})
    r = await admin.get("/api/flows/search/filter", params={"source": "cloud", "filter": "x" * 101})
    d = r.json()["error"]["details"][0]
    assert (d["code"], d["setting"], d["start"]) == (
        "too_long",
        "cloud_traffic_filter_max_chars",
        100,
    )
    await feats(admin, cloud_traffic=False)
    r = await admin.get(
        "/api/flows/search/filter", params={"source": "cloud", "filter": "port = 1"}
    )
    assert r.status_code == 409


# ================================================================ /records
async def test_records_paging_cursor_and_shape(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, fl_env: Any
) -> None:
    d = await _data(rt, admin, fl_env)
    r = await viewer.get(
        "/api/flows/search/records", params={"source": "cloud", "filter": "port = 443"}
    )
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["query", "since"]
    r = await viewer.get(
        "/api/flows/search/records",
        params={"source": "cloud", **_rng(d), "filter": "port = 443", "limit": 1001},
    )
    assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == ["query", "limit"]
    r = await viewer.get(
        "/api/flows/search/records", params={"source": "cloud", **_rng(d), "filter": "port = 443"}
    )
    assert r.status_code == 200, r.text
    page = r.json()
    assert [(i["eni_id"], i["direction"], i["counted"]) for i in page["items"]] == [
        (B, "in", False),
        (A, "out", True),
    ]
    it = page["items"][1]
    assert set(it) == RECORD_KEYS
    assert (it["source_name"], it["vpc_id"], it["subnet_id"], it["instance_id"]) == (
        "central-logs",
        VPC,
        SUB,
        INST,
    )
    assert (it["protocol_name"], it["tcp_flags"], it["tcp_flag_names"], it["log_status"]) == (
        "tcp",
        2,
        ["syn"],
        "ok",
    )
    assert page["filter"]["normalized"] == "port = 443" and page["has_more"] is False
    assert page["clipped"] is False and page["retention_h"] == 72
    assert [s["name"] for s in page["sources"]] == ["central-logs"]
    keys, values = _walk(page)
    assert not keys & {"bucket", "bucket_owner", "prefix", "log_group", "connection", "access"}
    assert not values & {"example-flow-logs", "central/", "/aws/vpc/flowlogs"}
    # keyset paging through every record (status rows never listed)
    seen, cursor = [], None
    while True:
        q = {**_rng(d), "limit": 1, "order": "asc"} | ({"cursor": cursor} if cursor else {})
        p = (await viewer.get("/api/flows/search/records", params={**q, "source": "cloud"})).json()
        seen += [i["id"] for i in p["items"]]
        cursor = p["next_cursor"]
        if not p["has_more"]:
            assert cursor is None
            break
    assert len(seen) == 4 == len(set(seen)) and seen == sorted(seen, key=int)
    # a cursor of another query (filter, order, range) is refused
    first = (
        await viewer.get(
            "/api/flows/search/records", params={"source": "cloud", **_rng(d), "limit": 1}
        )
    ).json()
    for other in ({"filter": "port = 22"}, {"order": "asc"}, {"action": "reject"}):
        r = await viewer.get(
            "/api/flows/search/records",
            params={
                "source": "cloud",
                **_rng(d),
                "limit": 1,
                "cursor": first["next_cursor"],
                **other,
            },
        )
        assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
            "query",
            "cursor",
        ]
    r = await viewer.get(
        "/api/flows/search/records", params={"source": "cloud", **_rng(d), "cursor": "!!"}
    )
    assert r.status_code == 422
    # action, symmetric, mirror
    rej = (
        await viewer.get(
            "/api/flows/search/records", params={"source": "cloud", **_rng(d), "action": "reject"}
        )
    ).json()
    assert sorted(i["dst_port"] for i in rej["items"]) == [22, 5432]
    one = {**_rng(d), "filter": "src_ip = 10.0.2.20"}
    assert (
        await viewer.get("/api/flows/search/records", params={**one, "source": "cloud"})
    ).json()["items"] == []
    sym = (
        await viewer.get(
            "/api/flows/search/records", params={"source": "cloud", **one, "symmetric": "true"}
        )
    ).json()
    assert len(sym["items"]) == 4  # the mirror: dst_ip = 10.0.2.20 (every record here)
    # retention clipping: the answer starts at now − retention
    old = (rt.clock.now() - timedelta(hours=100)).isoformat()
    p = (
        await viewer.get(
            "/api/flows/search/records",
            params={"source": "cloud", "since": old, "until": d["until"]},
        )
    ).json()
    assert p["clipped"] is True and len(p["items"]) == 4
    want = rt.clock.now() - timedelta(hours=72)
    got = datetime.fromisoformat(p["records_since"].replace("Z", "+00:00"))
    assert abs((got - want).total_seconds()) < 5


async def test_basis_rule_and_byte_identity(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    d = await _data(rt, admin, fl_env)
    paths = [
        ("/api/flows/top/talkers", {"scope": "cloud"}),
        ("/api/flows/top/applications", {"scope": "cloud"}),
        ("/api/flows/top/conversations", {"scope": "cloud"}),
        ("/api/flows/series", {"scope": "cloud"}),
        ("/api/flows/cloud/breakdown", {"by": "vpc"}),
    ]
    for path, base in paths:
        q = {**base, **_rng(d)}
        today = await admin.get(path, params=q)
        assert today.status_code == 200, (path, today.text)
        for empty in ("", "   "):
            again = await admin.get(path, params={**q, "filter": empty})
            assert again.content == today.content, path  # byte for byte
        # a coarse filter: the summaries with those parameters, plus `filter`
        legacy = (await admin.get(path, params={**q, "action": "reject"})).json()
        co = (await admin.get(path, params={**q, "filter": "action = REJECT"})).json()
        assert co.pop("filter")["coarse"] == {"action": "reject"}
        assert co == legacy, path
        co = (await admin.get(path, params={**q, "filter": f"vpc = {VPC}"})).json()
        assert co["filter"]["coarse"] == {"vpc_id": VPC}
        assert co["source"] in ("minute", "hour")
        # a records filter
        rec = (await admin.get(path, params={**q, "filter": "port = 22", "action": "all"})).json()
        assert rec["source"] == "records" and rec["filter"]["coarse"] is None, path
        assert {"records_since", "clipped", "retention_h", "sources"} <= set(rec)
        # legacy parameters together with a filter
        r = await admin.get(path, params={**q, "filter": "port = 22", "vpc_id": VPC})
        assert r.status_code == 422 and r.json()["error"]["details"][0]["loc"] == [
            "query",
            "filter",
        ]
    await feats(admin, flows=True)
    r = await admin.get("/api/flows/top/talkers", params={**_rng(d), "filter": "port = 22"})
    assert r.status_code == 422  # device scope


async def test_records_basis_sums(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    d = await _data(rt, admin, fl_env)
    q = {"scope": "cloud", "action": "all", **_rng(d), "filter": "ip = 10.0.2.20"}
    apps = (await admin.get("/api/flows/top/applications", params=q)).json()
    # counted rows only: the twin of 443 is not counted twice
    assert [(i["port"], i["bytes"]) for i in apps["items"]] == [(443, 1000), (5432, 120), (22, 60)]
    assert apps["total_bytes"] == 1180 and apps["other_bytes"] == 0
    tk = (await admin.get("/api/flows/top/talkers", params={**q, "side": "dst"})).json()
    assert [(i["ip"], i["bytes"]) for i in tk["items"]] == [("10.0.2.20", 1180)]
    one = (await admin.get("/api/flows/top/talkers", params={**q, "limit": 1})).json()
    assert one["total_bytes"] == 2360 and one["other_bytes"] == 2360 - one["items"][0]["bytes"]
    conv = (await admin.get("/api/flows/top/conversations", params=q)).json()
    assert sorted((i["dst_port"], i["bytes"]) for i in conv["items"]) == [
        (22, 60),
        (443, 1000),
        (5432, 120),
    ]
    acc = (await admin.get("/api/flows/top/applications", params={**q, "action": "accept"})).json()
    assert [i["port"] for i in acc["items"]] == [443]
    # the series: every row (the twin too), `in` = sent by the ENI, `out` = received
    s = (await admin.get("/api/flows/series", params=q)).json()
    assert s["bucket_s"] == 60 and s["source"] == "records"
    tot = {x["key"]: sum(v for _, v in x["points"]) * s["bucket_s"] / 8 for x in s["series"]}
    assert tot == pytest.approx({"in": 1000.0, "out": 1000.0 + 60 + 120}, abs=0.1)
    bd = (
        await admin.get(
            "/api/flows/cloud/breakdown",
            params={"by": "eni", **_rng(d), "filter": "ip = 10.0.2.20"},
        )
    ).json()
    by = {i["key"]: (i["accept_bytes"], i["reject_bytes"], i["sent_bytes"], i["received_bytes"])
          for i in bd["items"]}  # fmt: skip
    assert by == {A: (1000, 0, 1000, 0), B: (0, 180, 0, 180)}
    bs = (
        await admin.get(
            "/api/flows/cloud/breakdown",
            params={"by": "source", **_rng(d), "filter": "port = 22"},
        )
    ).json()
    assert [(i["key"], i["label"], i["reject_bytes"]) for i in bs["items"]] == [
        (str(d["sid"]), "central-logs", 60)
    ]


# ================================================================ the guard
async def test_guard_timeout_readonly_busy(rt: Runtime, admin: httpx.AsyncClient) -> None:
    async with rt.sessionmaker() as s:
        cfg = await fls.load(s)
    fast = {**cfg, "cloud_traffic_search_timeout_ms": 100}
    with pytest.raises(ApiError) as e:
        async with search.guard(rt, fast) as s:
            await s.execute(text("SELECT pg_sleep(1)"))
    assert e.value.status == 503 and e.value.code == "search_timeout"
    assert e.value.details == [{"timeout_ms": 100, "setting": "cloud_traffic_search_timeout_ms"}]
    # SET LOCAL ended with the transaction: the pool's next query has the server default, the
    # next guarded one its own
    async with rt.sessionmaker() as s:
        assert (await s.execute(text("SHOW statement_timeout"))).scalar() == "0"
    async with search.guard(rt, cfg) as s:
        assert (await s.execute(text("SHOW statement_timeout"))).scalar() == "15s"
        assert (await s.execute(text("SHOW transaction_read_only"))).scalar() == "on"
    with pytest.raises(Exception) as w:  # noqa: PT011 - the driver's error
        async with search.guard(rt, cfg) as s:
            await s.execute(text("CREATE TEMP TABLE x (a int)"))
    assert rawstore.pg_code(w.value) == "25006"  # read_only_sql_transaction
    # no free slot within the timeout → search_busy
    one = {**cfg, "cloud_traffic_search_concurrency": 1, "cloud_traffic_search_timeout_ms": 200}
    held = asyncio.Event()
    done = asyncio.Event()

    async def hold() -> None:
        async with search.guard(rt, one):
            held.set()
            await done.wait()

    task = asyncio.create_task(hold())
    await held.wait()
    try:
        with pytest.raises(ApiError) as b:
            async with search.guard(rt, one):
                pass
        assert (b.value.status, b.value.code) == (503, "search_busy")
        assert b.value.details == [{"setting": "cloud_traffic_search_concurrency"}]
    finally:
        done.set()
        await task
    async with search.guard(rt, one):
        pass  # free again


async def test_timeout_answer_of_the_records_api(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = await _data(rt, admin, fl_env)
    await admin.put("/api/settings", json={"cloud_traffic_search_timeout_ms": 100})
    # a slow plan stands in for a broad filter over a long range on a busy store
    monkeypatch.setitem(search.ORDER, "desc", "pg_sleep(0.2) IS NULL, r.start_ts DESC, r.id DESC")
    r = await admin.get("/api/flows/search/records", params={**_rng(d), "source": "cloud"})
    assert r.status_code == 503
    assert r.json()["error"] == {
        "code": "search_timeout",
        "message": "Narrow the time range or the filter, or raise cloud_traffic_search_timeout_ms.",
        "details": [{"timeout_ms": 100, "setting": "cloud_traffic_search_timeout_ms"}],
    }


# ================================================================ names
def _inventory() -> MemoryLookup:
    def r(t: str, rid: str, name: str | None, data: dict | None = None) -> Res:
        parent = SUB if t in ("instance", "eni") else (VPC if t == "subnet" else None)
        return Res(None, ACCT, "eu-west-1", t, rid, parent, VPC, name, "ok", data or {})

    return MemoryLookup(
        [
            r("instance", INST, "web-1", {"private_ips": ["10.0.1.10"], "eni_ids": [A]}),
            r("instance", "i-0123456789abcdef1", "web-2", {"eni_ids": []}),
            r("instance", "i-0123456789abcdef2", "dup", {}),
            r("instance", "i-0123456789abcdef3", "dup", {}),
            r("eni", A, None, {"instance_id": INST,
                               "private_ips": [{"ip": "10.0.1.10", "primary": True}]}),
            r("subnet", SUB, "web-a", {"cidr": "10.0.1.0/24"}),
            r("vpc", VPC, "prod", {}),
        ],
        account_names={ACCT: "Prod"},
    )  # fmt: skip


async def test_names_resolution_and_suggest(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = await _data(rt, admin, fl_env)
    rt.cloud_lookup = _inventory()
    try:
        info = (
            await admin.get(
                "/api/flows/search/filter",
                params={"source": "cloud", "filter": "instance = WEB-1 AND port = 443"},
            )
        ).json()
        assert info["resolved"] == [
            {"start": 11, "end": 16, "field": "instance", "value": "WEB-1", "ids": [INST],
             "label": "web-1"}
        ]  # fmt: skip
        assert info["conjuncts"][0]["labels"] == ["web-1"]
        r = await admin.get(
            "/api/flows/search/filter", params={"source": "cloud", "filter": "instance = dup"}
        )
        e = r.json()["error"]["details"][0]
        assert e["code"] == "ambiguous_name" and len(e["candidates"]) == 2
        assert {c["id"] for c in e["candidates"]} == {"i-0123456789abcdef2", "i-0123456789abcdef3"}
        r = await admin.get(
            "/api/flows/search/filter", params={"source": "cloud", "filter": "instance = nope"}
        )
        e = r.json()["error"]["details"][0]
        assert (e["code"], e["hint"]) == ("unknown_name", None)
        # a coarse name resolves to its id: the summaries
        co = (
            await admin.get(
                "/api/flows/search/filter", params={"source": "cloud", "filter": "subnet = web-a"}
            )
        ).json()
        assert co["coarse"] == {"subnet_id": SUB}
        # the records of the instance (its ENI A from the inventory and the interface rows)
        recs = (
            await admin.get(
                "/api/flows/search/records",
                params={"source": "cloud", **_rng(d), "filter": "instance = web-1"},
            )
        ).json()
        assert {i["eni_id"] for i in recs["items"]} == {A, B}  # both captured with instance-id
        assert recs["names"] == "inventory"
        a = next(i for i in recs["items"] if i["eni_id"] == A)
        assert (a["instance_name"], a["subnet_name"], a["vpc_name"], a["src_name"]) == (
            "web-1",
            "web-a",
            "prod",
            "web-1",
        )
        # autocomplete: `web` → web-1, web-2 and Subnet web-a
        sg = (
            await admin.get("/api/flows/search/suggest", params={"source": "cloud", "q": "web"})
        ).json()
        assert [(i["field"], i["label"]) for i in sg["items"]] == [
            ("instance", "web-1"),
            ("instance", "web-2"),
            ("subnet", "web-a"),
        ]
        assert sg["items"][0]["value"] == INST and sg["items"][0]["match"] == "name"
        assert sg["items"][0]["detail"] == "10.0.1.10 · subnet web-a · eu-west-1"
        # a lookup that does not answer in time: an error on the value, never "no match"
        slow = _inventory()

        async def by_name(kind: str, name: str) -> list:
            await asyncio.sleep(5)
            return []

        monkeypatch.setattr(slow, "by_name", by_name)
        rt.cloud_lookup = slow
        await admin.put("/api/settings", json={"cloud_traffic_lookup_timeout_ms": 50})
        r = await admin.get(
            "/api/flows/search/filter", params={"source": "cloud", "filter": "instance = web-1"}
        )
        e = r.json()["error"]["details"][0]
        assert (e["code"], e["setting"]) == ("lookup_timeout", "cloud_traffic_lookup_timeout_ms")
    finally:
        rt.cloud_lookup = None


async def test_suggest_fixed_records_and_sources(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    d = await _data(rt, admin, fl_env)
    del d
    g = lambda **p: admin.get("/api/flows/search/suggest", params={**p, "source": "cloud"})  # noqa: E731
    r = (await g(field="protocol", q="u")).json()
    assert [(i["value"], i["label"]) for i in r["items"]] == [("17", "udp (17)")]
    r = (await g(field="port", q="44")).json()
    assert [(i["value"], i["label"]) for i in r["items"]] == [("443", "443 (https)")]
    r = (await g(field="dst_ip", q="10.0.2")).json()
    assert [i["value"] for i in r["items"]] == ["10.0.2.20"]
    r = (await g(field="source", q="CENT")).json()
    assert [(i["field"], i["value"]) for i in r["items"]] == [("source", "central-logs")]
    r = (await g(field="eni", q="eni-0b")).json()
    assert [i["value"] for i in r["items"]] == [B]  # flow-only ids without the inventory
    r = (await g(field="fields", q="tcp")).json()
    assert [i["value"] for i in r["items"]] == ["tcp_flags"]
    r = await g(field="nope")
    assert r.status_code == 422


# ================================================================ CSV
async def _bulk(rt: Runtime, n: int, source_id: int, start: datetime) -> None:
    if rawstore.state_of(rt).mode == "partitioned":
        await rawstore.ensure_partitions(rt, [start.date(), (start + timedelta(hours=1)).date()])
    await execute(
        rt,
        "INSERT INTO cloud_traffic_records (start_ts, end_ts, source_id, exporter_id, src_ip, "
        "dst_ip, "
        "src_port, dst_port, protocol, packets, bytes, action, direction, counted) "
        "SELECT CAST(:t AS timestamptz) + make_interval(secs => g), "
        "CAST(:t AS timestamptz) + make_interval(secs => g), :sid, 1, "
        "'10.9.0.1', '10.9.0.2', 1000 + g, 443, 6, 1, g, 1, 2, true "
        "FROM generate_series(1, :n) g",
        t=start,
        sid=source_id,
        n=n,
    )


async def test_csv_direct_and_background(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    from tests.test_ops_api import wait_state

    await feats(admin, cloud_traffic=True, audit=True)
    sid = await insert_source(rt, raw_store=True, name="=HYPERLINK(1)")
    start = rt.clock.now().replace(microsecond=0) - timedelta(minutes=40)
    await _bulk(rt, 1500, sid, start)
    rng = {"since": start.isoformat(), "until": (start + timedelta(hours=1)).isoformat()}
    await admin.put("/api/settings", json={"cloud_traffic_export_direct_max_rows": 1000})
    r = await admin.get(
        "/api/flows/search/records.csv",
        params={"source": "cloud", **rng, "filter": "dst_port = 443"},
    )
    assert r.status_code == 200 and r.headers["content-type"] == "text/csv; charset=utf-8"
    assert r.headers["x-netmon-truncated"] == "true"
    name = f"flow-records-{start.astimezone(UTC):%Y%m%dT%H%M}Z-" + (
        f"{(start + timedelta(hours=1)).astimezone(UTC):%Y%m%dT%H%M}Z.csv"
    )
    assert r.headers["content-disposition"] == f'attachment; filename="{name}"'
    assert r.content.startswith("﻿".encode())
    rows_ = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows_[0] == list(search.CSV_HEADER) and len(rows_) == 1001
    assert rows_[1][2] == "'=HYPERLINK(1)"  # the formula guard
    assert [int(x[21]) for x in rows_[1:4]] == [1, 2, 3]  # oldest first
    small = await admin.get(
        "/api/flows/search/records.csv",
        params={"source": "cloud", **rng, "filter": "src_port = 1001-1010"},
    )
    assert "x-netmon-truncated" not in small.headers
    assert len(small.content.decode("utf-8-sig").splitlines()) == 11
    audit = await rows(
        rt,
        "SELECT row_to_json(a)::text AS j FROM audit_log a WHERE action = 'flow_records.export' "
        "ORDER BY id",
    )
    assert len(audit) == 2
    j = json.loads(audit[0].j)
    assert j["changes"]["mode"] == [None, "direct"] and j["changes"]["rows"] == [None, 1000]
    assert j["changes"]["filter"] == [None, "dst_port = 443"]
    assert "10.9.0.1" not in audit[0].j and "10.9.0.1" not in audit[1].j  # never content
    # the background kind: complete, same bytes and name
    est = await admin.post(
        "/api/operations/estimate",
        json={"kind": "export.flow_records_csv", "params": {**rng, "filter": "dst_port = 443"}},
    )
    assert est.json() == {"rows": 1001, "direct_max": 1000, "direct": False}
    bad = await admin.post(
        "/api/operations",
        json={"kind": "export.flow_records_csv", "request_id": str(uuid.uuid4()),
              "params": {**rng, "filter": "prt = 1"}},
    )  # fmt: skip
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "filter_invalid"
    rt.operations.flush_interval_s, rt.operations.frame_interval_s = 0.2, 0.05
    r = await admin.post(
        "/api/operations",
        json={"kind": "export.flow_records_csv", "request_id": str(uuid.uuid4()),
              "params": {**rng, "filter": "dst_port = 443"}},
    )  # fmt: skip
    assert r.status_code == 202, r.text
    op = await wait_state(admin, r.json()["operation"]["id"], "succeeded", "failed")
    assert op["state"] == "succeeded", op
    assert op["counters"]["rows"] == 1500 and op["counters"]["truncated"] == 0
    f = await admin.get(f"/api/operations/{op['id']}/file")
    r_direct = (
        await admin.get(
            "/api/flows/search/records.csv",
            params={"source": "cloud", **rng, "filter": "dst_port = 443"},
        )
    ).content
    assert f.content[: len(r_direct)] == r_direct
    assert len(f.content.decode("utf-8-sig").splitlines()) == 1501
    assert f.headers["content-disposition"] == f'attachment; filename="{name}"'
    audit = await rows(
        rt,
        "SELECT changes::text AS c FROM audit_log WHERE action = 'flow_records.export' "
        "AND changes::text LIKE '%background%'",
    )
    assert len(audit) == 1 and '"rows": [null, 1500]' in audit[0].c


# ================================================================ saved filters
async def test_saved_filters_preference(admin: httpx.AsyncClient) -> None:
    p = lambda v: admin.patch("/api/auth/me/preferences", json={"preferences": v})  # noqa: E731
    ok = [{"name": "heartbeat of cluster-sql", "expr": "port = 3343"}]
    r = await p({"flows_saved_filters": ok})
    assert r.status_code == 200 and r.json()["user"]["preferences"]["flows_saved_filters"] == ok
    for bad in (
        [{"name": "a", "expr": "port = 1"}] * 2,  # same name twice
        [{"name": "A", "expr": "x"}, {"name": "a", "expr": "y"}],  # case-insensitive
        [{"name": f"n{i}", "expr": "x"} for i in range(26)],
        [{"name": "", "expr": "x"}],
        [{"name": "n" * 65, "expr": "x"}],
        [{"name": "n", "expr": "x" * 1001}],
        [{"name": "n", "expr": "x", "extra": 1}],
        {"name": "n", "expr": "x"},
    ):
        r = await p({"flows_saved_filters": bad})
        assert r.status_code == 422, bad
    # the whole object keeps its 32 KiB bound: a plain error, nothing dropped
    big = [{"name": f"f{i}", "expr": "x" * 1000} for i in range(25)]
    assert (await p({"flows_saved_filters": big})).status_code == 200
    tree = {f"g{1_000_000_000 + i}": True for i in range(1, 500)}
    r = await p({"tree.expanded": tree})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["msg"] == "the preferences may take at most 32768 bytes"
    me = (await admin.get("/api/auth/me")).json()["user"]["preferences"]
    assert me["flows_saved_filters"] == big and "tree.expanded" not in me


async def test_records_basis_conversation_keys_are_unique_per_exporter(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """Two VPC exporters with the same if_index and 5-tuple: two rows, two keys (records basis;
    the summaries' twin is in test_flowlogs_query.py)."""
    await feats(admin, cloud_traffic=True)
    sid = await insert_source(rt, raw_store=True)
    start = rt.clock.now().replace(microsecond=0) - timedelta(minutes=20)
    if rawstore.state_of(rt).mode == "partitioned":
        await rawstore.ensure_partitions(rt, [start.date(), rt.clock.now().date()])
    for vpc in ("vpc-0a0000000000000a1", "vpc-0a0000000000000a2"):
        ck = f"aws:{ACCT}:eu-west-1:{vpc}"
        await execute(
            rt,
            "INSERT INTO flow_exporters (address, provider, kind, ext_key, cloud_key, action, "
            "account_id, "
            "region, vpc_id, state, protocols, sampling_seen, first_seen, last_seen) VALUES "
            "(NULL, 'aws', 'cloud_network', :e, :ck, 'accept', :a, 'eu-west-1', :v, 'accepted', "
            "ARRAY['vpc_flow_log'], 1, now(), now())",
            e=f"{ck}:accept",
            ck=ck,
            a=ACCT,
            v=vpc,
        )
        await execute(
            rt,
            "INSERT INTO cloud_traffic_records (start_ts, end_ts, source_id, exporter_id, "
            "if_index, "
            "src_ip, dst_ip, src_port, dst_port, protocol, packets, bytes, action, direction, "
            "counted) SELECT :t, :t, :sid, id, 1, '10.0.1.10', '10.0.2.20', 51000, 443, 6, 10, "
            "1000, 1, 2, true FROM flow_exporters WHERE cloud_key = :ck",
            t=start,
            sid=sid,
            ck=ck,
        )
    q = {
        "scope": "cloud",
        "filter": "dst_port = 443",
        "since": (start - timedelta(minutes=5)).isoformat(),
        "until": rt.clock.now().isoformat(),
    }
    r = await admin.get("/api/flows/top/conversations", params=q)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["source"] == "records" and len(body["items"]) == 2
    assert len({i["key"] for i in body["items"]}) == 2
