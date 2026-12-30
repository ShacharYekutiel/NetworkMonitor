"""[1.10.0 search, on-prem] Flow search in the device scope (architecture § 15.2.34, api.md
"[1.10.0 search] On-prem flows"), in the suite's database mode (CI runs both), over the NetFlow v9
end-to-end data of `test_3_flows` (A 10.0.0.1:51000→10.0.0.9:443 tcp 600 B if 1→2, B
10.0.0.2:52000→10.0.0.9:443 tcp 300 B if 1→2, C 10.0.0.1:53000→8.8.8.8:53 udp 100 B if 1→3):

- no / an empty filter → every device-scope endpoint answers BYTE FOR BYTE as without it;
- a coarse filter (`exporter = <one exporter>`) → today's answer plus `filter`;
- any other filter → the conversation summaries (`source: "conversations"`) with hand-computed
  sums, `unsearched_bytes` = the "other" rows, the retention clip;
- names: device name, exporter address, ifName / ifAlias / ifIndex, unknown / ambiguous;
- errors: AWS / unkept fields, `if_index` or `split` with a filter;
- `/device/records` paging (keyset cursor, a cursor of another query refused), the CSV (header,
  BOM, audit without content), `/device/suggest`, `/device/records/status`;
- the guard: the statement timeout → `503 search_timeout`, no slot → `503 search_busy`;
- saved filters with a scope marker;
- with `flows_device_search_enabled` OFF (the default): every device endpoint answers exactly as in
  1.9 (`filter` → 422, an empty one too), `/device/*` and the export kind → `409
  feature_disabled`, `/api/settings/public` unchanged."""

from __future__ import annotations

import asyncio
import csv
import io
import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.flows import search as dsearch
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db
from tests.ingest_helpers import send_udp, wait_for
from tests.test_3_flows import features, port, v9_packets

pytestmark = requires_db
PATHS = (
    "/api/flows/top/talkers",
    "/api/flows/top/applications",
    "/api/flows/top/conversations",
    "/api/flows/series",
)


async def _data(rt: Runtime, admin: httpx.AsyncClient, search: bool = True) -> dict[str, Any]:
    dev = await make_device(admin, name="core", host="127.0.0.1")
    await features(admin, flows=True)
    if search:
        r = await admin.put("/api/settings", json={"flows_device_search_enabled": True})
        assert r.status_code == 200, r.text
    tmpl, data = v9_packets()
    p = port(rt, "netflow")
    send_udp(p, tmpl, "127.0.0.1")
    send_udp(p, data, "127.0.0.1")

    async def got() -> bool:
        return rt.flows.received >= 2

    await wait_for(got)
    await rt.flows.sync()
    eid = (await admin.get("/api/flows/exporters")).json()["items"][0]["id"]
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO switch_ports (device_id, if_index, name, alias, kind, admin_status, "
                "oper_status, collected_at) VALUES "
                "(:d, 3, 'Gi0/3', 'internet uplink', 'physical', 'up', 'up', now()), "
                "(:d, 1, 'Gi0/1', 'lan', 'physical', 'up', 'up', now())"
            ),
            {"d": dev["id"]},
        )
        await s.commit()
    now = rt.clock.now().replace(second=0, microsecond=0)
    return {
        "dev": dev["id"],
        "eid": eid,
        "rng": {
            "since": (now - timedelta(minutes=30)).isoformat(),
            "until": (now + timedelta(minutes=2)).isoformat(),
        },
    }


async def test_empty_filter_byte_identity_and_coarse(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    d = await _data(rt, admin)
    for path in PATHS:
        for base in ({}, {"exporter_id": d["eid"]}, {"device_id": d["dev"]}):
            q = {**base, **d["rng"]}
            today = await viewer.get(path, params=q)
            assert today.status_code == 200, (path, today.text)
            for extra in ({"filter": ""}, {"filter": "   "}, {"scope": "device", "filter": ""}):
                again = await viewer.get(path, params={**q, **extra})
                assert again.content == today.content, (path, base, extra)  # byte for byte
        # a coarse filter: today's answer with exporter_id, plus `filter`
        legacy = (await viewer.get(path, params={"exporter_id": d["eid"], **d["rng"]})).json()
        co = (await viewer.get(path, params={"filter": "exporter = core", **d["rng"]})).json()
        assert co.pop("filter")["coarse"] == {"exporter_id": d["eid"]}
        assert co == legacy, path
        co = (await viewer.get(path, params={"filter": "exporter = 127.0.0.1", **d["rng"]})).json()
        assert co["filter"]["coarse"] == {"exporter_id": d["eid"]}
    # the interfaces view and the split / interface parameters keep their own rules
    q = {"exporter_id": d["eid"], **d["rng"]}
    for extra in ({}, {"filter": ""}):
        r = await viewer.get("/api/flows/interfaces", params={**q, **extra})
        assert r.status_code == (200 if not extra else 422)
    for split in ("app", "host"):
        a = await viewer.get("/api/flows/series", params={**q, "split": split})
        b = await viewer.get("/api/flows/series", params={**q, "split": split, "filter": " "})
        assert a.content == b.content


async def test_conversation_basis_sums(rt: Runtime, admin: httpx.AsyncClient) -> None:
    d = await _data(rt, admin)
    q = d["rng"]

    async def get(path: str, flt: str, **kw: Any) -> dict[str, Any]:
        r = await admin.get(path, params={**q, "filter": flt, **kw})
        assert r.status_code == 200, (flt, r.text)
        return r.json()

    apps = await get("/api/flows/top/applications", "port = 443")
    assert [(i["key"], i["bytes"]) for i in apps["items"]] == [("tcp/443", 900)]
    assert apps["total_bytes"] == 900 and apps["other_bytes"] == 0
    assert apps["source"] == "conversations" and apps["filter"]["coarse"] is None
    assert {"records_since", "clipped", "retention_h", "unsearched_bytes"} <= set(apps)
    assert apps["unsearched_bytes"] == 0 and apps["clipped"] is False
    assert apps["retention_h"] == 24 and apps["top_conversations"] == 500
    tk = await get("/api/flows/top/talkers", "port = 443", side="src")
    assert [(i["ip"], i["bytes"]) for i in tk["items"]] == [("10.0.0.1", 600), ("10.0.0.2", 300)]
    tk = await get("/api/flows/top/talkers", "NOT protocol = udp")  # side both: twice
    assert tk["total_bytes"] == 1800
    one = await get("/api/flows/top/talkers", "ip = 10.0.0.0/24", limit=1)
    assert one["total_bytes"] == 2000 and one["other_bytes"] == 2000 - one["items"][0]["bytes"]
    conv = await get("/api/flows/top/conversations", "in_if = 1 AND out_if = 3")
    assert [(i["dst_ip"], i["dst_port"], i["bytes"]) for i in conv["items"]] == [
        ("8.8.8.8", 53, 100)
    ]
    for flt in (
        "interface = Gi0/3",
        "out_if = 'internet uplink'",
        "out_if = gi0/3",
        "out_if = 3",
        "exporter = core AND dst_ip = 8.8.8.8",
        "device = CORE AND port = 53",
    ):
        conv = await get("/api/flows/top/conversations", flt)
        assert [i["bytes"] for i in conv["items"]] == [100], flt
    none = await get("/api/flows/top/conversations", "in_if = 3")
    assert none["items"] == [] and none["total_bytes"] == 0
    s = await get("/api/flows/series", "dst_ip = 10.0.0.9")
    assert s["source"] == "conversations" and s["bucket_s"] == 60
    (tot,) = s["series"]
    assert tot["key"] == "total"
    assert sum(v for _, v in tot["points"]) * 60 / 8 == pytest.approx(900, abs=0.1)
    # the "other" rows: unsearchable, counted in unsearched_bytes
    async with rt.sessionmaker() as ss:
        await ss.execute(
            text(
                "INSERT INTO flow_conv_1m (time, exporter_id, in_if, out_if, src_ip, dst_ip, "
                "protocol, src_port, dst_port, other, bytes, packets, flows) VALUES "
                "(date_trunc('minute', now()), :e, 0, 0, '0.0.0.0', '0.0.0.0', 0, 0, 0, true, "
                "4321, 1, 1)"
            ),
            {"e": d["eid"]},
        )
        await ss.commit()
    apps = await get("/api/flows/top/applications", "NOT port = 1")
    assert apps["unsearched_bytes"] == 4321 and apps["total_bytes"] == 1000
    # the exporter / device parameters are ANDed with the expression
    other = await get("/api/flows/top/applications", "port = 443", exporter_id=d["eid"] + 999)
    assert other["items"] == []
    # a range starting before the conversation retention is clipped
    long = {
        "since": (rt.clock.now() - timedelta(days=3)).isoformat(),
        "until": rt.clock.now().isoformat(),
    }
    r = (await admin.get("/api/flows/top/talkers", params={**long, "filter": "port = 443"})).json()
    assert r["clipped"] is True and r["total_bytes"] == 1800


async def test_names_errors_and_check(rt: Runtime, admin: httpx.AsyncClient) -> None:
    d = await _data(rt, admin)
    q = d["rng"]
    ok = (
        await admin.get(
            "/api/flows/search/filter", params={"source": "device", "filter": "exporter = core"}
        )
    ).json()
    assert ok["coarse"] == {"exporter_id": d["eid"]} and ok["rr"]["eligible"] is False
    assert ok["resolved"] == [
        {"start": 11, "end": 15, "field": "exporter", "value": "core",
         "ids": [str(d["eid"])], "label": "core"}
    ]  # fmt: skip
    assert ok["conjuncts"][0]["labels"] == ["core"]

    async def err(flt: str, path: str = "/api/flows/search/filter", **kw: Any) -> list[dict]:
        r = await admin.get(path, params={"source": "device", "filter": flt, **kw})
        assert r.status_code == 422, (flt, r.text)
        return r.json()["error"]["details"]

    e = await err("exporter = nosuch")
    assert (e[0]["code"], e[0]["start"], e[0]["end"]) == ("unknown_name", 11, 17)
    e = await err("interface = Te9/9")
    assert e[0]["code"] == "unknown_name" and e[0]["field"] == "interface"
    e = await err("vpc = vpc-0a1b2c3d4e5f67890 AND tcp_flags = syn")
    assert [x["code"] for x in e] == ["field_unavailable", "field_unavailable"]
    # two devices whose names differ only in case: ambiguous, the addresses offered
    await make_device(admin, name="edge", host="127.0.0.2")
    await make_device(admin, name="EDGE", host="127.0.0.3")
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO flow_exporters (address, device_id, state, first_seen, last_seen) "
                "SELECT CAST(host AS inet), id, 'accepted', now(), now() FROM devices "
                "WHERE lower(name) = 'edge'"
            )
        )
        await s.commit()
    e = await err("exporter = Edge")
    assert e[0]["code"] == "ambiguous_name"
    assert sorted(c["id"] for c in e[0]["candidates"]) == ["127.0.0.2", "127.0.0.3"]
    r = await admin.get(
        "/api/flows/search/filter", params={"source": "device", "filter": "exporter = edge"}
    )
    ids = r.json()["resolved"][0]["ids"]  # the exact-case name wins
    assert len(ids) == 1 and r.json()["coarse"] == {"exporter_id": int(ids[0])}
    # a device without exporter: no data, a warning, matches nothing
    await make_device(admin, name="quiet", host="127.0.0.4")
    w = (
        await admin.get(
            "/api/flows/search/filter", params={"source": "device", "filter": "exporter = quiet"}
        )
    ).json()
    assert w["warnings"][0]["code"] == "no_data" and w["coarse"] is None
    # parameters the expression replaces
    e = await err("port = 443", "/api/flows/top/talkers", exporter_id=d["eid"], if_index=1, **q)
    assert e[0]["loc"] == ["query", "filter"]
    e = await err("port = 443", "/api/flows/series", split="app", **q)
    assert e[0]["loc"] == ["query", "split"]
    r = await admin.get("/api/flows/top/talkers", params={**q, "filter": "port = 443 AND"})
    assert r.json()["error"]["code"] == "filter_invalid"
    # the AWS scope's filter check is not the device one
    r = await admin.get(
        "/api/flows/search/filter", params={"source": "device", "filter": "port = 3343"}
    )
    assert r.status_code == 200 and r.json()["rr"]["reason"] == "scope"


async def test_records_csv_suggest_status(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    d = await _data(rt, admin)
    await features(admin, audit=True)
    q = d["rng"]
    r = await viewer.get("/api/flows/search/records", params={"source": "device", **q, "limit": 2})
    assert r.status_code == 200, r.text
    p1 = r.json()
    assert p1["source"] == "conversations" and p1["has_more"] is True and len(p1["items"]) == 2
    assert set(p1["items"][0]) == {
        "id", "time", "exporter_id", "exporter_address", "device_id", "device_name", "in_if",
        "in_if_name", "out_if", "out_if_name", "src_ip", "src_name", "src_port", "dst_ip",
        "dst_name", "dst_port", "protocol", "protocol_name", "service", "packets", "bytes",
        "flows",
    }  # fmt: skip
    p2 = (
        await viewer.get(
            "/api/flows/search/records",
            params={"source": "device", **q, "limit": 2, "cursor": p1["next_cursor"]},
        )
    ).json()
    assert p2["has_more"] is False and len(p2["items"]) == 1
    seen = {i["id"] for i in p1["items"] + p2["items"]}
    assert len(seen) == 3
    names = {i["out_if"]: i["out_if_name"] for i in p1["items"] + p2["items"]}
    assert names[3] == "Gi0/3" and names[2] == "ifIndex 2"
    bad = await viewer.get(
        "/api/flows/search/records",
        params={
            "source": "device",
            **q,
            "limit": 2,
            "cursor": p1["next_cursor"],
            "filter": "port = 53",
        },
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["details"][0]["loc"] == ["query", "cursor"]
    asc = (
        await viewer.get("/api/flows/search/records", params={"source": "device", **q, "filter":
        "port = 443",
                                                              "order": "asc"})
    ).json()  # fmt: skip
    assert sorted(i["bytes"] for i in asc["items"]) == [300, 600]
    assert all(i["service"] == "https" and i["device_name"] == "core" for i in asc["items"])
    r = await viewer.get("/api/flows/search/records", params={"source": "device", **q, "limit": 0})
    assert r.status_code == 422
    assert (
        await viewer.get(
            "/api/flows/search/records",
            params={
                "source": "device",
            },
        )
    ).status_code == 422
    # the CSV
    r = await viewer.get(
        "/api/flows/search/records.csv", params={"source": "device", **q, "filter": "port = 443"}
    )
    assert r.status_code == 200 and r.headers["content-type"] == "text/csv; charset=utf-8"
    assert r.headers["content-disposition"].startswith('attachment; filename="flow-conversations-')
    assert r.content.startswith("﻿".encode())
    rows_ = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert rows_[0] == list(dsearch.CSV_HEADER) and len(rows_) == 3
    assert {x[2] for x in rows_[1:]} == {"core"} and {x[13] for x in rows_[1:]} == {"tcp"}
    async with rt.sessionmaker() as s:
        a = (
            await s.execute(
                text(
                    "SELECT row_to_json(a)::text FROM audit_log a "
                    "WHERE action = 'flow_conversations.export'"
                )
            )
        ).scalar_one()
    j = json.loads(a)
    assert j["changes"]["rows"] == [None, 2] and j["changes"]["mode"] == [None, "direct"]
    assert j["changes"]["filter"] == [None, "port = 443"]
    assert "10.0.0.1" not in a and "10.0.0.9" not in a  # never content
    # suggestions
    sg = (
        await viewer.get("/api/flows/search/suggest", params={"source": "device", "q": "co"})
    ).json()
    assert [(i["field"], i["value"], i["id"]) for i in sg["items"]] == [
        ("exporter", "core", "127.0.0.1")
    ]
    sg = (await viewer.get("/api/flows/search/suggest", params={"source": "device", "field":
    "interface",
                                                                "q": "gi0"})).json()  # fmt: skip
    assert [i["value"] for i in sg["items"]] == ["Gi0/1", "Gi0/3"]
    sg = (await viewer.get("/api/flows/search/suggest", params={"source": "device", "field":
    "out_if",
                                                                "q": "inter"})).json()  # fmt: skip
    assert [i["value"] for i in sg["items"]] == ["internet uplink"]
    sg = (
        await viewer.get(
            "/api/flows/search/suggest", params={"source": "device", "field": "port", "q": "4"}
        )
    ).json()
    assert [(i["value"], i["label"]) for i in sg["items"]] == [("443", "443 (https)")]
    sg = (
        await viewer.get(
            "/api/flows/search/suggest", params={"source": "device", "field": "dst_ip"}
        )
    ).json()
    assert [i["value"] for i in sg["items"]] == ["10.0.0.9", "8.8.8.8"]
    sg = (
        await viewer.get(
            "/api/flows/search/suggest", params={"source": "device", "field": "fields"}
        )
    ).json()
    assert [i["value"] for i in sg["items"]] == list(dsearch.G.fields)
    r = await viewer.get("/api/flows/search/suggest", params={"source": "device", "field": "vpc"})
    assert r.status_code == 422
    st = (await viewer.get("/api/flows/search/records/status?source=device")).json()
    assert st["retention_h"] == 24 and st["top_conversations"] == 500
    assert st["rollup"] in ("cagg", "table")


async def test_guard_timeout_and_busy(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    d = await _data(rt, admin)
    await admin.put("/api/settings", json={"cloud_traffic_search_timeout_ms": 100})
    monkeypatch.setitem(dsearch.ORDER, "desc", "pg_sleep(0.2) IS NULL, time DESC")
    r = await admin.get("/api/flows/search/records", params={**d["rng"], "source": "device"})
    assert r.status_code == 503
    assert r.json()["error"] == {
        "code": "search_timeout",
        "message": "Narrow the time range or the filter, or raise cloud_traffic_search_timeout_ms.",
        "details": [{"timeout_ms": 100, "setting": "cloud_traffic_search_timeout_ms"}],
    }
    monkeypatch.undo()
    await admin.put(
        "/api/settings",
        json={"cloud_traffic_search_timeout_ms": 300, "cloud_traffic_search_concurrency": 1},
    )
    from netmon.aws.flowlogs import search as aws_search
    from netmon.aws.flowlogs import settings as fls

    async with rt.sessionmaker() as s:
        cfg = await fls.load(s)
    held, done = asyncio.Event(), asyncio.Event()

    async def hold() -> None:
        async with aws_search.guard(rt, cfg):
            held.set()
            await done.wait()

    task = asyncio.create_task(hold())
    await held.wait()
    try:
        r = await admin.get("/api/flows/top/talkers", params={**d["rng"], "filter": "port = 443"})
        assert r.status_code == 503 and r.json()["error"]["code"] == "search_busy"
        # an empty filter never waits for a search slot: today's path
        r = await admin.get("/api/flows/top/talkers", params={**d["rng"], "filter": ""})
        assert r.status_code == 200
    finally:
        done.set()
        await task
    # the read-only transaction: the device search cannot write
    async with rt.sessionmaker() as s:
        cfg = await fls.load(s)
    with pytest.raises(Exception) as w:  # noqa: PT011 - the driver's error
        async with aws_search.guard(rt, cfg) as s:
            await s.execute(text("DELETE FROM flow_conv_1m"))
    from netmon.aws.flowlogs import rawstore

    assert rawstore.pg_code(w.value) == "25006"


async def test_saved_filters_scope_marker(admin: httpx.AsyncClient) -> None:
    p = lambda v: admin.patch("/api/auth/me/preferences", json={"preferences": v})  # noqa: E731
    both = [
        {"name": "web", "expr": "port = 443"},
        {"name": "web", "expr": "port = 443 AND exporter = core", "scope": "device"},
        {"name": "dns", "expr": "port = 53", "scope": "cloud"},
    ]
    r = await p({"flows_saved_filters": both})
    assert r.status_code == 200 and r.json()["user"]["preferences"]["flows_saved_filters"] == both
    for bad in (
        [
            {"name": "a", "expr": "x", "scope": "device"},
            {"name": "A", "expr": "y", "scope": "device"},
        ],
        [{"name": "a", "expr": "x"}, {"name": "A", "expr": "y", "scope": "cloud"}],
        [{"name": "a", "expr": "x", "scope": "onprem"}],
        [{"name": "a", "expr": "x", "scope": "device", "extra": 1}],
    ):
        assert (await p({"flows_saved_filters": bad})).status_code == 422, bad


async def test_background_csv_kind(rt: Runtime, admin: httpx.AsyncClient) -> None:
    import uuid

    from tests.test_ops_api import wait_state

    d = await _data(rt, admin)
    q = {**d["rng"], "filter": "ip = 10.0.0.1"}
    est = await admin.post(
        "/api/operations/estimate", json={"kind": "export.flow_conversations_csv", "params": q}
    )
    assert est.json() == {"rows": 2, "direct_max": 100000, "direct": True}
    bad = await admin.post(
        "/api/operations",
        json={"kind": "export.flow_conversations_csv", "request_id": str(uuid.uuid4()),
              "params": {**q, "filter": "vpc = x"}},
    )  # fmt: skip
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "filter_invalid"
    rt.operations.flush_interval_s, rt.operations.frame_interval_s = 0.2, 0.05
    r = await admin.post(
        "/api/operations",
        json={"kind": "export.flow_conversations_csv", "request_id": str(uuid.uuid4()),
              "params": q},
    )  # fmt: skip
    assert r.status_code == 202, r.text
    op = await wait_state(admin, r.json()["operation"]["id"], "succeeded", "failed")
    assert op["state"] == "succeeded", op
    assert op["counters"] == {"rows": 2, "truncated": 0}
    f = await admin.get(f"/api/operations/{op['id']}/file")
    direct = await admin.get("/api/flows/search/records.csv", params={**q, "source": "device"})
    assert f.content == direct.content  # the same bytes
    assert f.headers["content-disposition"] == direct.headers["content-disposition"]
    # the feature: `flows` (the device scope), not `cloud_traffic`
    await features(admin, flows=False)
    r = await admin.post(
        "/api/operations",
        json={"kind": "export.flow_conversations_csv", "request_id": str(uuid.uuid4()),
              "params": q},
    )  # fmt: skip
    assert r.status_code == 409


async def test_toggle_off_is_today(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    import uuid

    d = await _data(rt, admin, search=False)
    pub_off = (await viewer.get("/api/settings/public")).content
    assert b"flows_device_search" not in pub_off
    assert (await admin.get("/api/settings")).json()["flows_device_search_enabled"] is False
    # `filter` on the existing device endpoints: exactly 1.9 — 422 "cloud filters need
    # scope=cloud", for an empty `filter=` too
    old = {
        "error": {
            "code": "validation_error",
            "message": "Invalid request",
            "details": [{"loc": ["query", "filter"], "msg": "cloud filters need scope=cloud"}],
        }
    }
    for path in (*PATHS, "/api/flows/interfaces"):
        for flt in ("", "   ", "port = 443", "exporter = core"):
            r = await viewer.get(path, params={**d["rng"], "filter": flt})
            assert r.status_code == 422, (path, flt)
            body = r.json()
            assert body["error"]["code"] == "validation_error"
            assert body["error"]["details"] == old["error"]["details"], (path, flt)
        # no filter: today's answer (the toggle is not even read)
        a = await viewer.get(path, params=d["rng"])
        assert a.status_code == 200
    # every /api/flows/device/* endpoint: 409 feature_disabled
    want = {
        "code": "feature_disabled",
        "message": "The search for on-prem flows is turned off (flows_device_search_enabled)",
        "details": [{"feature": "flows", "setting": "flows_device_search_enabled"}],
    }
    for path, q in (
        ("/api/flows/search/filter", {"source": "device", "filter": "port = 443"}),
        ("/api/flows/search/records", {**d["rng"], "source": "device"}),
        ("/api/flows/search/records.csv", {**d["rng"], "source": "device"}),
        ("/api/flows/search/suggest", {"source": "device", "q": "co"}),
        ("/api/flows/search/records/status", {"source": "device"}),
    ):
        r = await viewer.get(path, params=q)
        assert r.status_code == 409, path
        assert r.json()["error"] == want, path
    kind = "export.flow_conversations_csv"
    for ep, body in (
        ("/api/operations/estimate", {"kind": kind, "params": d["rng"]}),
        ("/api/operations", {"kind": kind, "request_id": str(uuid.uuid4()), "params": d["rng"]}),
    ):
        r = await admin.post(ep, json=body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled", ep
    # turned ON: the same answers as without the toggle for no filter, and the search works
    before = {p: (await viewer.get(p, params=d["rng"])).content for p in PATHS}
    r = await admin.put("/api/settings", json={"flows_device_search_enabled": True})
    assert r.status_code == 200 and r.json()["flows_device_search_enabled"] is True
    assert (await viewer.get("/api/settings/public")).json()["flows_device_search"] is True
    for p in PATHS:
        assert (await viewer.get(p, params=d["rng"])).content == before[p]
        assert (await viewer.get(p, params={**d["rng"], "filter": ""})).content == before[p]
    r = await viewer.get("/api/flows/top/talkers", params={**d["rng"], "filter": "port = 443"})
    assert r.status_code == 200 and r.json()["source"] == "conversations"
    # OFF again: back to 1.9 at once
    await admin.put("/api/settings", json={"flows_device_search_enabled": False})
    r = await viewer.get("/api/flows/top/talkers", params={**d["rng"], "filter": "port = 443"})
    assert r.status_code == 422
    assert (await viewer.get("/api/settings/public")).content == pub_off


async def test_interface_names_one_source_for_suggest_and_resolve(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    """QA spec 122: the suggestions offer exactly the names resolution accepts — the ifName and
    ifAlias of `switch_ports` and the `if_name` of `snmp_interface` sensors — once each."""
    import json as _json

    d = await _data(rt, admin)
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO sensors (device_id, name, type, config) VALUES "
                "(:d, 'uplink', 'snmp_interface', CAST(:c AS jsonb)), "
                "(:d, 'dup of Gi0/1', 'snmp_interface', CAST(:c2 AS jsonb)), "
                "(:d, 'no index', 'snmp_interface', CAST(:c3 AS jsonb))"
            ),
            {
                "d": d["dev"],
                "c": _json.dumps({"if_index": 4, "if_name": "qa122-uplink"}),
                "c2": _json.dumps({"if_index": 1, "if_name": "Gi0/1"}),
                "c3": _json.dumps({"if_name": "qa122-noindex"}),
            },
        )
        await s.commit()

    async def sug(field: str, q: str, limit: int = 20) -> dict[str, Any]:
        r = await viewer.get(
            "/api/flows/search/suggest",
            params={"source": "device", "field": field, "q": q, "limit": limit},
        )
        assert r.status_code == 200, r.text
        return r.json()

    # a sensor's if_name (the QA repro), for each interface field and for `any`
    for field in ("interface", "in_if", "out_if"):
        got = await sug(field, "qa122")
        assert [(i["field"], i["value"], i["detail"]) for i in got["items"]] == [
            (field, "qa122-uplink", "core")
        ], field
    got = await sug("any", "QA122")
    assert [(i["field"], i["value"]) for i in got["items"]] == [("interface", "qa122-uplink")]
    # switch_ports ifName and ifAlias; a name both in switch_ports and a sensor is offered once
    got = await sug("interface", "gi0")
    assert [i["value"] for i in got["items"]] == ["Gi0/1", "Gi0/3"]
    got = await sug("any", "lan")
    assert [(i["field"], i["value"]) for i in got["items"]] == [("interface", "lan")]
    got = await sug("out_if", "internet")
    assert [i["value"] for i in got["items"]] == ["internet uplink"]
    # the limit: one item, `truncated`
    got = await sug("interface", "", limit=1)
    assert len(got["items"]) == 1 and got["truncated"] is True
    # LIKE wildcards are values, not patterns
    assert (await sug("interface", "%"))["items"] == []
    assert (await sug("interface", "qa122_"))["items"] == []
    # every suggested name resolves (the same source)
    for v in ("qa122-uplink", "Gi0/1", "lan", "internet uplink"):
        r = await viewer.get(
            "/api/flows/search/filter", params={"source": "device", "filter": f"interface = '{v}'"}
        )
        assert r.status_code == 200, (v, r.text)
        assert r.json()["resolved"][0]["ids"], v
    r = await viewer.get(
        "/api/flows/search/filter", params={"source": "device", "filter": "in_if = qa122-uplink"}
    )
    assert r.json()["resolved"][0]["ids"] == ["4"]
    r = await viewer.get(
        "/api/flows/search/filter",
        params={"source": "device", "filter": "interface = qa122-noindex"},
    )
    assert r.status_code == 422 and r.json()["error"]["details"][0]["code"] == "unknown_name"
