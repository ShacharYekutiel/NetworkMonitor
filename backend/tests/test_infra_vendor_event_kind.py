"""[infra-S2] Network-lead condition (3) on the event kind `infra_vendor_event` (migration 0033):
the network consumers handle it generically, no crash on a kind they do not know.

- `GET /api/events`: listed, `kind=infra_vendor_event` filters, other filters unaffected.
- Device timeline: an unknown event kind is skipped, the timeline answers.
- SIEM forwarder: it forwards ingested syslog / trap records only (events are never forwarded,
  of any kind); a record of an unknown kind is refused by `Target.accepts`, never an error.
- Exports: there is no per-event export; the reports (the export that reads events) build every
  section over a window holding the kind.
- Notification rules act on sensor status changes, not on event rows: a vendor event reaches
  them through its events sensor (S2-06 tests that path)."""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import text

from netmon.ingest.forward import Target
from tests.conftest import make_device, requires_db

MSG = "EMS warning disk.failed on node-01: a disk failed"


async def _vendor_event(rt: Any, device_id: int) -> int:
    async with rt.sessionmaker() as s:
        eid = (
            await s.execute(
                text(
                    "INSERT INTO events (time, device_id, device_name, kind, new_status, message) "
                    "VALUES (now(), :d, 'nas1', 'infra_vendor_event', 'warning', :m) RETURNING id"
                ),
                {"d": device_id, "m": MSG},
            )
        ).scalar_one()
        await s.commit()
    return int(eid)


@requires_db
async def test_event_list_and_filter(rt: Any, admin: httpx.AsyncClient) -> None:
    d = await make_device(admin, name="nas1")
    eid = await _vendor_event(rt, d["id"])
    items = (await admin.get("/api/events", params={"device_id": d["id"]})).json()["items"]
    got = next(e for e in items if e["id"] == eid)
    assert (got["kind"], got["message"], got["new_status"]) == (
        "infra_vendor_event",
        MSG,
        "warning",
    )
    only = (await admin.get("/api/events", params={"kind": "infra_vendor_event"})).json()
    assert [e["id"] for e in only["items"]] == [eid]
    other = (await admin.get("/api/events", params={"kind": "status_change"})).json()
    assert eid not in [e["id"] for e in other["items"]]


@requires_db
async def test_timeline_skips_an_unknown_kind(rt: Any, admin: httpx.AsyncClient) -> None:
    await admin.put("/api/settings", json={"feature_timeline_enabled": True})
    d = await make_device(admin, name="nas2")
    await _vendor_event(rt, d["id"])
    r = await admin.get(f"/api/devices/{d['id']}/timeline")
    assert r.status_code == 200, r.text
    assert all(i.get("kind") != "infra_vendor_event" for i in r.json()["items"])


def test_forwarder_refuses_an_unknown_record_kind() -> None:
    t = Target.from_dict({"id": "t", "name": "siem", "host": "192.0.2.10", "include_unknown": True})
    assert t.kinds == ["syslog", "trap"]
    rec = {
        "kind": "infra_vendor_event",
        "device_id": 1,
        "source_ip": ipaddress.ip_address("192.0.2.1"),
        "time": datetime.now(UTC),
        "message": MSG,
    }
    assert t.accepts(rec) is False
    t2 = Target.from_dict({"id": "t2", "host": "192.0.2.10", "kinds": ["infra_vendor_event"]})
    # even a target configured with the kind never raises on it (severity read generically)
    assert t2.accepts({**rec, "raised_status": "warning"}) in (True, False)


@requires_db
async def test_reports_build_with_the_kind(rt: Any, admin: httpx.AsyncClient) -> None:
    from datetime import timedelta

    from netmon.reports import data

    d = await make_device(admin, name="nas3")
    await _vendor_event(rt, d["id"])
    now = datetime.now(UTC)
    report = {"sections": list(data.SECTIONS), "scope_device_ids": [d["id"]]}
    features = dict.fromkeys(data.SECTION_FEATURE.values(), True)
    async with rt.sessionmaker() as s:
        out = await data.gather(
            s, report, now - timedelta(days=1), now + timedelta(minutes=1), "UTC", features, now, rt
        )
    assert out["sections"] == list(data.SECTIONS)
    assert not [n for n in out["notes"] if n.get("note") not in ("feature_off", "no_data")], out[
        "notes"
    ]
