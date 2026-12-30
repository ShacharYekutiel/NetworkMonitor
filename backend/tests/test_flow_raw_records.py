"""[1.11 stage I] H11: NetFlow / IPFIX / sFlow raw records (`flow_records`), the device source of
the one search engine (`/api/flows/search/*?source=device`). Over the NetFlow v9 data of
`test_3_flows` (A 10.0.0.1:51000→10.0.0.9:443 tcp 600 B, B 10.0.0.2:52000→10.0.0.9:443 tcp
300 B, C 10.0.0.1:53000→8.8.8.8:53 udp 100 B):

- OFF (the default): nothing is stored, the device records are the conversation summaries
  exactly as in 1.10 (`source: "conversations"`), the status says `enabled: false`;
- ON: every decoded record is stored once (client ports kept, unlike the summaries), the records
  list / CSV read them (`source: "records"`, `unsearched_bytes` 0), the top views keep the
  summaries; a summaries cursor is refused on the raw source;
- the daily cap: over `flow_records_max_per_day` a record is still summarised, its raw row is
  counted as capped and not stored;
- the retention deletes raw records older than `flow_records_retention_hours`."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import text

from netmon.flows import storage
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db
from tests.ingest_helpers import send_udp, wait_for
from tests.test_3_flows import features, port, v9_packets

pytestmark = requires_db


async def _count(rt: Runtime) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text("SELECT count(*) FROM flow_records"))).scalar() or 0)


async def _send(rt: Runtime, admin: httpx.AsyncClient, settings: dict[str, Any]) -> dict:
    await make_device(admin, name="core", host="127.0.0.1")
    await features(admin, flows=True)
    r = await admin.put("/api/settings", json={"flows_device_search_enabled": True, **settings})
    assert r.status_code == 200, r.text
    tmpl, data = v9_packets()
    p = port(rt, "netflow")
    before = rt.flows.received
    send_udp(p, tmpl, "127.0.0.1")
    send_udp(p, data, "127.0.0.1")

    async def got() -> bool:
        return rt.flows.received >= before + 2

    await wait_for(got)
    await rt.flows.sync()
    now = rt.clock.now().replace(second=0, microsecond=0)
    return {
        "since": (now - timedelta(minutes=30)).isoformat(),
        "until": (now + timedelta(minutes=2)).isoformat(),
    }


async def _records(c: httpx.AsyncClient, rng: dict[str, str], **kw: Any) -> dict[str, Any]:
    r = await c.get(
        "/api/flows/search/records",
        params={"source": "device", **rng, "filter": "port = 443", **kw},
    )
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


async def test_off_stores_nothing_and_answers_as_110(rt: Runtime, admin: httpx.AsyncClient) -> None:
    rng = await _send(rt, admin, {})
    assert await _count(rt) == 0
    out = await _records(admin, rng)
    assert out["source"] == "conversations"
    # the summaries collapse the client port to 0 (1.10 behaviour)
    assert {(i["src_ip"], i["src_port"]) for i in out["items"]} == {
        ("10.0.0.1", 0), ("10.0.0.2", 0)
    }  # fmt: skip
    st = (await admin.get("/api/flows/search/records/status", params={"source": "device"})).json()
    assert st["raw_records"]["enabled"] is False and st["raw_records"]["stored_today"] == 0
    assert st["raw_records"]["retention_h"] == 24
    assert st["raw_records"]["max_per_day"] == 10_000_000


async def test_on_stores_each_record_and_the_search_reads_them(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    rng = await _send(rt, admin, {"flow_records_enabled": True})
    assert await _count(rt) == 3
    out = await _records(admin, rng)
    assert out["source"] == "records" and out["unsearched_bytes"] == 0
    assert sorted((i["src_ip"], i["src_port"], i["bytes"]) for i in out["items"]) == [
        ("10.0.0.1", 51000, 600), ("10.0.0.2", 52000, 300)
    ]  # fmt: skip
    # paging over the raw records, a summaries cursor refused
    p1 = await _records(admin, rng, limit=1)
    assert p1["has_more"] is True and len(p1["items"]) == 1
    p2 = await _records(admin, rng, limit=1, cursor=p1["next_cursor"])
    assert p2["has_more"] is False and p2["items"][0]["id"] != p1["items"][0]["id"]
    r = await admin.put("/api/settings", json={"flow_records_enabled": False})
    assert r.status_code == 200
    r = await admin.get(
        "/api/flows/search/records",
        params={"source": "device", **rng, "filter": "port = 443", "limit": 1,
                "cursor": p1["next_cursor"]},
    )  # fmt: skip
    assert r.status_code == 422, r.text
    await admin.put("/api/settings", json={"flow_records_enabled": True})
    # the CSV reads the same records
    csv = await admin.get(
        "/api/flows/search/records.csv", params={"source": "device", **rng, "filter": "port = 443"}
    )
    assert csv.status_code == 200 and "51000" in csv.text and "52000" in csv.text
    # the top views keep the summaries
    apps = (
        await admin.get("/api/flows/top/applications", params={**rng, "filter": "port = 443"})
    ).json()
    assert apps["source"] == "conversations"
    assert [(i["key"], i["bytes"]) for i in apps["items"]] == [("tcp/443", 900)]
    st = (await admin.get("/api/flows/search/records/status", params={"source": "device"})).json()
    assert st["raw_records"]["enabled"] is True and st["raw_records"]["stored_today"] == 3


async def test_daily_cap_counts_and_drops_only_the_raw_rows(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    rng = await _send(rt, admin, {"flow_records_enabled": True, "flow_records_max_per_day": 10_000})
    assert await _count(rt) == 3
    rt.flows.worker.raw_gate.max_per_day = 4  # the setting's floor is 10 000: lowered here only
    rt.flows.worker.raw_gate.count = rt.flows.worker.raw_gate.count  # same day
    tmpl, data = v9_packets()
    send_udp(port(rt, "netflow"), data, "127.0.0.1")
    before = rt.flows.received

    async def got() -> bool:
        return rt.flows.received >= before + 1

    await wait_for(got)
    await rt.flows.sync()
    assert await _count(rt) == 4  # one more stored, two capped
    st = (await admin.get("/api/flows/search/records/status", params={"source": "device"})).json()
    assert st["raw_records"]["capped"] == 2 and st["raw_records"]["stored_today"] == 4
    # the summaries still count every record
    apps = (await admin.get("/api/flows/top/applications", params=rng)).json()
    assert sum(i["bytes"] for i in apps["items"]) == 2000


async def test_retention_deletes_old_raw_records(rt: Runtime, admin: httpx.AsyncClient) -> None:
    await _send(rt, admin, {"flow_records_enabled": True, "flow_records_retention_hours": 2})
    async with rt.sessionmaker() as s:  # one record 3 h old (a chunk of its own)
        await s.execute(
            text(
                "INSERT INTO flow_records (time, exporter_id, in_if, out_if, src_ip, dst_ip, "
                "protocol, src_port, dst_port, bytes, packets) SELECT time - interval '3 hours', "
                "exporter_id, in_if, out_if, src_ip, dst_ip, protocol, 51001, dst_port, bytes, "
                "packets FROM flow_records WHERE src_port = 51000"
            )
        )
        await s.execute(text("DELETE FROM flow_records WHERE src_port = 51000"))
        await s.commit()
    n = await storage.delete_older(
        rt, "flow_records", rt.clock.now() - timedelta(hours=storage.records_retention_h(
            {"flow_records_retention_hours": 2}))
    )  # fmt: skip
    assert n == 1 and await _count(rt) == 2


def test_settings_defaults_and_bounds() -> None:
    from netmon.flows import settings as fs

    assert fs.DEFAULTS["flow_records_enabled"] is False
    assert fs.DEFAULTS["flow_records_retention_hours"] == 24
    assert fs.DEFAULTS["flow_records_max_per_day"] == 10_000_000
    assert storage.records_retention_h({"flow_records_retention_hours": 0}) == 1
    assert storage.records_retention_h({"flow_records_retention_hours": 9999}) == 720
