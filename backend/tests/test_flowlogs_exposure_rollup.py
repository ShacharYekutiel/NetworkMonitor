"""[1.11 exposure rollup] Blocked scans in the Internet exposure view (api.md "[exposure]",
data-model "[exposure] Settings keys"), in the suite's database mode (CI runs both):

- OFF (`cloud_traffic_exposure_reject_rollup`, the default): today's rows, answer and CSV — no
  new key, a scan fills the row cap as before, the bytes the same after an ON → OFF round trip;
- ON: the rejected-only, non-sensitive ports of one ENI and protocol (at least
  `cloud_traffic_exposure_rollup_min_ports` of them) are one row: the lowest port, the range, the
  port count, the sums, the distinct sources across them, first / last seen, the top sources;
  accepted / mixed ports and sensitive ports stay rows of their own; the cap is not filled;
- the rollup's `search_q` round trip: the records search returns exactly its records;
- the threshold, the action choice, the CSV (direct = background, the estimate), validation."""

from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime
from typing import Any

import httpx
import pytest

from netmon.aws.flowlogs import exposure
from netmon.aws.flowlogs import settings as fls
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import A, execute
from tests.test_flowlogs_exposure import _data, _exposure, _records

SCAN_IP = "203.0.113.99"
SCAN2_IP = "198.51.100.77"
SCAN_PORTS = range(1000, 1100)  # 100 ports; 1050 is accepted (stays a row of its own)
CFG: dict[str, Any] = {**fls.DEFAULTS}


# ================================================================ pure
def test_rollup_setting_and_expression() -> None:
    assert fls.DEFAULTS["cloud_traffic_exposure_reject_rollup"] is False
    assert fls.DEFAULTS["cloud_traffic_exposure_rollup_min_ports"] == 10
    assert fls.reason("cloud_traffic_exposure_reject_rollup")
    assert fls.reason("cloud_traffic_exposure_rollup_min_ports")
    assert exposure.rollup_min(CFG) is None  # OFF
    on = {**CFG, "cloud_traffic_exposure_reject_rollup": True}
    assert exposure.rollup_min(on) == 10
    assert exposure.rollup_min({**on, "cloud_traffic_exposure_rollup_min_ports": 1}) == 2
    assert exposure._port_runs([5, 1, 2, 3, 7, 8, 10]) == ["1-3", "5", "7-8", "10"]  # noqa: SLF001
    base = exposure.base_expr(CFG, "all")
    q, why = exposure.rollup_search_q(base, A, 6, 1, 65535, [22, 80, 81, 82], None, CFG)
    assert why is None
    assert q == (
        f"eni = {A} AND protocol = tcp AND dst_port = 1-65535 AND NOT dst_port IN (22, 80-82) "
        f"AND {base}"
    )
    q, _ = exposure.rollup_search_q(base, A, 17, 10, 20, [], "src_ip = 8.8.8.8", CFG)
    assert (
        q == f"eni = {A} AND protocol = udp AND dst_port = 10-20 AND {base} AND (src_ip = 8.8.8.8)"
    )
    small = {**CFG, "cloud_traffic_filter_max_in_values": 2}
    expr = exposure.rollup_expr(base, A, 6, 1, 100, [3, 5, 7], None, small)
    assert "NOT dst_port IN (3, 5) AND NOT dst_port IN (7)" in expr
    assert exposure.rollup_search_q(base, "eni-x", 6, 1, 9, [], None, CFG) == (None, "eni_id")
    many = [p for p in range(2, 2000, 2)]  # past the filter limits: no search_q, the reason
    assert exposure.rollup_search_q(base, A, 6, 1, 2000, many, None, CFG)[0] is None
    # the CSV: today's header while OFF
    assert exposure.csv_header(CFG) == list(exposure.CSV_HEADER)
    assert exposure.csv_header(on) == [*exposure.CSV_HEADER, "rollup_ports"]


# ================================================================ through ingest
async def _scan(rt: Runtime) -> None:
    """A blocked port scan of the scenario's ENI (TCP 1000-1099 from one address, a second
    address on ten of them), an accepted 1050 inside the range, a mixed 8080 and a rejected
    sensitive 22: copies of a stored inbound record."""
    ins = (
        "INSERT INTO cloud_traffic_records (start_ts, end_ts, source_id, exporter_id, if_index, "
        "src_ip, dst_ip, src_port, dst_port, protocol, packets, bytes, action, direction, counted) "
        "SELECT start_ts, end_ts, source_id, exporter_id, if_index, CAST(:s AS inet), dst_ip, "
        "50000, p, protocol, 1, 40, :a, 1, true FROM (SELECT * FROM cloud_traffic_records "
        "WHERE direction = 1 AND dst_port = 3389 ORDER BY start_ts, id LIMIT 1) r, "
        "unnest(CAST(:ports AS integer[])) AS p"
    )
    scan = [p for p in SCAN_PORTS if p != 1050]
    await execute(rt, ins, s=SCAN_IP, a=2, ports=scan)
    await execute(rt, ins, s=SCAN2_IP, a=2, ports=scan[:10])
    await execute(rt, ins, s=SCAN_IP, a=1, ports=[1050])
    await execute(rt, ins, s=SCAN_IP, a=1, ports=[8080])
    await execute(rt, ins, s=SCAN2_IP, a=2, ports=[8080])
    await execute(rt, ins, s=SCAN_IP, a=2, ports=[22])


async def _put(admin: httpx.AsyncClient, **kw: Any) -> None:
    r = await admin.put("/api/settings", json=kw)
    assert r.status_code == 200, r.text


def _ports(ans: dict[str, Any]) -> list[Any]:
    return [
        (i["port"], i["rollup"]["port_to"], i["rollup"]["ports"]) if i.get("rollup") else i["port"]
        for i in ans["items"]
    ]


async def _rollup_round_trip(
    c: httpx.AsyncClient, rng: dict[str, str], it: dict[str, Any], ports: set[int]
) -> None:
    """The rollup row's `search_q` in the records search (same range): exactly its records."""
    assert it["search_q"] is not None and it["search_q_reason"] is None
    recs = await _records(c, rng, it["search_q"])
    assert len(recs) == it["records"]
    assert sum(r["packets"] for r in recs) == it["packets"]
    assert sum(r["bytes"] for r in recs) == it["bytes"]
    assert {r["dst_port"] for r in recs} == ports
    assert all(r["action"] == "reject" for r in recs)
    assert len({r["src_ip"] for r in recs}) == it["public_sources"]


@requires_db
async def test_off_is_today_and_cap(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, fl_env: Any
) -> None:
    d = await _data(rt, admin, fl_env)
    rng = d["rng"]
    await _scan(rt)
    st = (await admin.get("/api/settings")).json()
    assert st["cloud_traffic_exposure_reject_rollup"] is False
    assert st["cloud_traffic_exposure_rollup_min_ports"] == 10
    before = await viewer.get("/api/flows/cloud/exposure", params=rng)
    csv_before = await viewer.get("/api/flows/cloud/exposure.csv", params=rng)
    ans = before.json()
    # OFF: one row per port, as today; no rollup key anywhere
    assert "reject_rollup" not in ans
    assert all("rollup" not in i for i in ans["items"])
    assert len(ans["items"]) == 2 + 99 + 1 + 1 + 1  # 3389, 443, the scan, 1050, 8080, 22
    assert ans["truncated"] is False
    lines = list(csv.reader(io.StringIO(csv_before.content.decode("utf-8-sig"))))
    assert lines[0] == list(exposure.CSV_HEADER)
    # the scan fills the cap (the smallest cap: 10)
    await _put(admin, cloud_traffic_search_page_max=10)
    capped = await _exposure(viewer, rng)
    assert (len(capped["items"]), capped["truncated"]) == (10, True)
    # ON: the scan is one row, the cap is not reached
    await _put(admin, cloud_traffic_exposure_reject_rollup=True)
    on = await _exposure(viewer, rng)
    assert on["truncated"] is False
    assert on["reject_rollup"] == {
        "min_ports": 10,
        "setting": "cloud_traffic_exposure_reject_rollup",
        "min_ports_setting": "cloud_traffic_exposure_rollup_min_ports",
    }
    assert len(on["items"]) == 6
    # OFF again: the same bytes as before (the cap back to the default)
    await _put(
        admin, cloud_traffic_exposure_reject_rollup=False, cloud_traffic_search_page_max=1000
    )
    after = await viewer.get("/api/flows/cloud/exposure", params=rng)
    assert after.content == before.content
    csv_after = await viewer.get("/api/flows/cloud/exposure.csv", params=rng)
    assert csv_after.content == csv_before.content


@requires_db
async def test_rollup_rows(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, fl_env: Any
) -> None:
    d = await _data(rt, admin, fl_env)
    rng = d["rng"]
    await _scan(rt)
    per_port = await _exposure(viewer, rng)
    await _put(admin, cloud_traffic_exposure_reject_rollup=True)
    ans = await _exposure(viewer, rng)
    # sensitive first (3389 mixed, 22 rejected: a sensitive port is never merged), then by
    # distinct public sources: 443 (4), the rollup and 8080 (2 each, the rollup has more bytes),
    # 1050 (1)
    assert _ports(ans) == [3389, 22, 443, (1000, 1099, 99), 8080, 1050]
    roll = ans["items"][3]
    assert roll["rollup"] == {"port_from": 1000, "port_to": 1099, "ports": 99}
    assert roll["port"] == 1000 and roll["sensitive"] is False
    assert roll["target"]["eni"] == A and roll["protocol_name"] == "tcp"
    scanned = {int(i["port"]) for i in per_port["items"]} & set(SCAN_PORTS) - {1050}
    olds = [i for i in per_port["items"] if i["port"] in scanned]
    assert len(olds) == 99
    # the sums of the rows it merges; the sources are distinct across them (not added up)
    assert roll["records"] == sum(i["records"] for i in olds) == 99 + 10
    assert roll["packets"] == sum(i["packets"] for i in olds)
    assert roll["bytes"] == sum(i["bytes"] for i in olds)
    assert roll["reject"] == {"packets": roll["packets"], "bytes": roll["bytes"]}
    assert roll["accept"] == {"packets": 0, "bytes": 0}
    assert roll["public_sources"] == 2
    assert roll["first_seen"] == min(i["first_seen"] for i in olds)
    assert roll["last_seen"] == max(i["last_seen"] for i in olds)
    assert [t["ip"] for t in roll["top_sources"]] == [SCAN_IP, SCAN2_IP]
    assert roll["top_sources"][0] == {
        "ip": SCAN_IP,
        "packets": 99,
        "bytes": 99 * 40,
        "action_mix": "reject",
    }
    assert roll["more_sources"] == 0
    assert "NOT dst_port IN (1050)" in roll["search_q"]
    await _rollup_round_trip(viewer, rng, roll, scanned)
    # the other rows: today's, with `rollup: null`
    singles = [i for i in ans["items"] if i is not roll]
    assert all(i["rollup"] is None for i in singles)
    old_by_port = {i["port"]: i for i in per_port["items"]}
    for i in singles:
        assert {k: v for k, v in i.items() if k != "rollup"} == old_by_port[i["port"]]
    # the action choice: REJECT only — 3389's and 8080's rejected records are now rejected-only
    # ports: 8080 (not sensitive) joins the rollup, 3389 and 22 stay (sensitive)
    rej = await _exposure(viewer, rng, action="reject")
    assert _ports(rej) == [3389, 22, (1000, 8080, 100)]
    # 1050 has no rejected record here; 3389 (sensitive) is inside the range and stays a row
    assert "NOT dst_port IN (3389)" in rej["items"][2]["search_q"]
    await _rollup_round_trip(viewer, rng, rej["items"][2], scanned | {8080})
    acc = await _exposure(viewer, rng, action="accept")
    assert all(i["rollup"] is None for i in acc["items"])
    # the threshold: fewer rejected-only ports than the setting → no rollup
    await _put(admin, cloud_traffic_exposure_rollup_min_ports=100)
    assert _ports(await _exposure(viewer, rng)) == _ports(per_port)
    await _put(admin, cloud_traffic_exposure_rollup_min_ports=99)
    assert (1000, 1099, 99) in _ports(await _exposure(viewer, rng))
    # a narrowing filter applies before the rollup (the second scanner alone: 11 rejected-only
    # ports, 1000-1009 and 8080)
    nar = await _exposure(viewer, rng, filter=f"src_ip = {SCAN2_IP}")
    assert _ports(nar) == [*range(1000, 1010), 8080]
    await _put(admin, cloud_traffic_exposure_rollup_min_ports=11)
    nar = await _exposure(viewer, rng, filter=f"src_ip = {SCAN2_IP}")
    assert _ports(nar) == [(1000, 8080, 11)]
    assert nar["items"][0]["search_q"].endswith(f" AND (src_ip = {SCAN2_IP})")
    await _rollup_round_trip(viewer, rng, nar["items"][0], {*range(1000, 1010), 8080})


@requires_db
async def test_rollup_csv_and_estimate(
    rt: Runtime,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    fl_env: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_ops_api import wait_state

    d = await _data(rt, admin, fl_env)
    rng = d["rng"]
    await _scan(rt)
    kind = "export.flow_exposure_csv"
    est = await viewer.post("/api/operations/estimate", json={"kind": kind, "params": rng})
    assert est.json()["rows"] == 104  # OFF: one row per port
    await _put(admin, cloud_traffic_exposure_reject_rollup=True)
    est = await viewer.post("/api/operations/estimate", json={"kind": kind, "params": rng})
    assert est.json() == {"rows": 6, "direct_max": 100000, "direct": True}
    r = await viewer.get("/api/flows/cloud/exposure.csv", params=rng)
    assert r.status_code == 200
    lines = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    assert lines[0] == [*exposure.CSV_HEADER, "rollup_ports"]
    ans = await _exposure(viewer, rng)
    assert [x[6] for x in lines[1:]] == ["3389", "22", "443", "1000-1099", "8080", "1050"]
    assert [x[-1] for x in lines[1:]] == ["", "", "", "99", "", ""]
    assert [x[20] for x in lines[1:]] == [i["search_q"] for i in ans["items"]]
    assert lines[4][18].startswith(f"{SCAN_IP} packets=99 bytes=3960 reject; ")
    # pages of one row (the keyset across a rollup) and the background kind: the same bytes
    monkeypatch.setattr(exposure, "CSV_PAGE", 1)
    paged = await viewer.get("/api/flows/cloud/exposure.csv", params=rng)
    assert paged.content == r.content
    rt.operations.flush_interval_s, rt.operations.frame_interval_s = 0.2, 0.05
    op = await viewer.post(
        "/api/operations",
        json={"kind": kind, "request_id": str(uuid.uuid4()), "params": rng},
    )
    assert op.status_code == 202, op.text
    done = await wait_state(viewer, op.json()["operation"]["id"], "succeeded", "failed")
    assert done["state"] == "succeeded" and done["counters"] == {"rows": 6, "truncated": 0}
    f = await viewer.get(f"/api/operations/{done['id']}/file")
    assert f.content == r.content
    # the time format of the answer is unchanged
    datetime.fromisoformat(ans["items"][3]["first_seen"])


@requires_db
async def test_rollup_settings_validation(admin: httpx.AsyncClient) -> None:
    for body in (
        {"cloud_traffic_exposure_rollup_min_ports": 1},
        {"cloud_traffic_exposure_rollup_min_ports": 65536},
        {"cloud_traffic_exposure_reject_rollup": "yes please"},
    ):
        r = await admin.put("/api/settings", json=body)
        assert r.status_code == 422, body
    r = await admin.put(
        "/api/settings",
        json={
            "cloud_traffic_exposure_reject_rollup": True,
            "cloud_traffic_exposure_rollup_min_ports": 2,
        },
    )
    assert r.status_code == 200
    assert r.json()["cloud_traffic_exposure_reject_rollup"] is True
    assert r.json()["cloud_traffic_exposure_rollup_min_ports"] == 2
