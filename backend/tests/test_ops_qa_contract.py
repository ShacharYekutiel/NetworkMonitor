"""[ops] QA (architecture § 18.12 "Contract"): the endpoints, error codes, paging and
validation of api.md § [ops] seen from a client, with the real kinds.

Covered here (backend-1's test_ops_api.py covers the basics with fake kinds):
- `Operation` shape: exactly the documented keys, millisecond timestamps, `params` ⊆ whitelist;
- paging bounds, `view=finished` order, history filters and their `422` locations, `q` escaping;
- seen / dismiss: validation, `finished_before` at the API's millisecond precision, running
  rows ignored, dismiss implies seen, no `updated_at` change;
- `request_id`: replay after finish, conflict, the same id of ANOTHER user is independent;
- `POST /api/operations` has no item ceiling (above `sensor_bulk_sync_max`), unknown ids are a
  `422` naming them before any row exists, the request body limit is the only bound (`413`);
- cancel / rerun error codes on real kinds; documented settings ranges = the code's.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.operations import registry
from netmon.runtime import Runtime
from tests.conftest import make_device, make_sensor, requires_db
from tests.test_ops_qa_permissions import (
    _client,
    _login,
    _user,
    needs,
    op_count,
    start,
    wait_done,
)

pytestmark = requires_db

OPERATION_KEYS = {
    "id",
    "kind",
    "origin",
    "params",
    "target",
    "state",
    "progress",
    "counters",
    "failures_total",
    "failures_stored",
    "results_total",
    "results_stored",
    "warnings",  # [ops] x [infra-S7] (1.9.0 integration)
    "warnings_total",
    "error_code",
    "error",
    "result",
    "file",
    "cancellable",
    "cancel_requested",
    "rerun",
    "created_at",
    "started_at",
    "updated_at",
    "finished_at",
    "seen",
    "dismissed",
}
MS = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
DOCS = Path(__file__).resolve().parents[2] / "docs"


@pytest.fixture
async def fast(rt: Runtime) -> AsyncIterator[None]:
    svc = rt.operations
    saved = (svc.flush_interval_s, svc.frame_interval_s)
    svc.flush_interval_s, svc.frame_interval_s = 0.2, 0.05
    yield
    await rt.drain()
    for h in svc.live_handles():
        await h.finish("failed")
    svc.flush_interval_s, svc.frame_interval_s = saved


@pytest.fixture
async def sensors(admin: httpx.AsyncClient) -> list[int]:
    dev = await make_device(admin, name="sw-contract", host="127.0.50.1")
    return [(await make_sensor(admin, dev["id"], "ping", name=f"p{i}"))["id"] for i in range(5)]


async def uid_of(rt: Runtime, name: str = "admin") -> int:
    async with rt.sessionmaker() as s:
        return int(
            (
                await s.execute(text("SELECT id FROM users WHERE username = :n"), {"n": name})
            ).scalar_one()
        )


async def finished_ops(rt: Runtime, n: int, kind: str = "sensors.bulk_delete") -> list[int]:
    """`n` finished operations of the admin, finished in distinct milliseconds."""
    uid = await uid_of(rt)
    ids = []
    for i in range(n):
        h = await rt.operations.start(
            user_id=uid,
            kind=kind,
            params={"sensors": i + 1},
            target=registry_target(f"Target_{i}%"),
        )
        await asyncio.sleep(0.003)
        await h.finish("succeeded" if i % 3 else "failed")
        ids.append(int(h.id))
    return ids


def registry_target(name: str) -> Any:
    from netmon.operations import Target

    return Target("device", None, name)


def check_shape(op: dict[str, Any]) -> None:
    assert set(op) == OPERATION_KEYS, set(op) ^ OPERATION_KEYS
    kind = registry.KINDS[op["kind"]]
    assert set(op["params"]) <= set(kind.params), (op["kind"], op["params"])
    assert set(op["counters"]) <= set(kind.counters), (op["kind"], op["counters"])
    assert all(isinstance(v, int) for v in op["counters"].values())
    assert op["progress"]["unit"] == kind.unit
    for k in ("created_at", "started_at", "updated_at", "finished_at"):
        assert op[k] is None or MS.match(op[k]), (k, op[k])
    assert (op["finished_at"] is None) == (op["state"] in ("queued", "running"))
    if op["state"] in ("queued", "running"):
        assert op["seen"] is False


# ---------------------------------------------------------------------------- shape, paging
@needs("sensors.bulk_impact")
async def test_operation_shape_and_paging(
    rt: Runtime, admin: httpx.AsyncClient, sensors: list[int], fast: None
) -> None:
    r = await start(admin, "sensors.bulk_impact", sensor_ids=sensors, impact="warning")
    assert r.status_code == 202, r.text
    assert set(r.json()) == {"operation", "replayed"}
    check_shape(r.json()["operation"])
    op = await wait_done(admin, r.json()["operation"]["id"])
    check_shape(op)
    assert op["origin"] == "user" and op["target"] is None and op["file"] is None
    ids = await finished_ops(rt, 25)
    for path in (
        "/api/operations?view=finished",
        "/api/operations/history",
        f"/api/operations/{ids[0]}",
    ):
        body = (await admin.get(path)).json()
        for item in body.get("items", [body]):
            check_shape(item)
    # page bounds (1-1000) and paging
    for bad in ("page_size=0", "page_size=1001", "page=0", "page=x"):
        r = await admin.get(f"/api/operations?{bad}")
        assert r.status_code == 422, bad
    assert (await admin.get("/api/operations?page_size=1000")).status_code == 200
    p1 = (await admin.get("/api/operations?view=finished&page_size=10")).json()
    p3 = (await admin.get("/api/operations?view=finished&page_size=10&page=3")).json()
    assert p1["total"] == 26 and len(p1["items"]) == 10 and len(p3["items"]) == 6
    keys = [(i["finished_at"], i["id"]) for i in p1["items"]]
    assert keys == sorted(keys, reverse=True)  # finished_at desc, id desc
    h = (await admin.get("/api/operations/history?page_size=7&page=2")).json()
    assert [i["id"] for i in h["items"]] == sorted([*ids, op["id"]], reverse=True)[7:14]
    # failures: paged, total = failures_stored
    f = (await admin.get(f"/api/operations/{ids[0]}/failures?page_size=1000")).json()
    assert f == {"items": [], "total": 0, "page": 1, "page_size": 1000}
    assert (await admin.get(f"/api/operations/{ids[0]}/failures?page_size=1001")).status_code == 422
    # item results: a kind without them answers an empty page; unknown outcome -> 422
    res = await admin.get(f"/api/operations/{ids[0]}/results")
    assert res.status_code == 200 and res.json()["items"] == [] and res.json()["total"] == 0
    r = await admin.get(f"/api/operations/{ids[0]}/results?outcome=nope")
    assert r.status_code == 200 and r.json()["items"] == []  # no outcomes: always empty
    assert op["results_total"] == 0 and op["results_stored"] == 0
    assert op["warnings"] == [] and op["warnings_total"] == 0  # a kind without warnings


async def test_history_filters(rt: Runtime, admin: httpx.AsyncClient, fast: None) -> None:
    ids = await finished_ops(rt, 6)

    async def hist(qs: str) -> httpx.Response:
        return await admin.get(f"/api/operations/history?{qs}")

    # unknown values -> 422 with loc ["query", <param>]
    for qs, loc in (
        ("state=succeeded,nope", "state"),
        ("kind=sensors.bulk_delete,x.y", "kind"),
        ("origin=robot", "origin"),
        ("from=yesterday", "from"),
        ("to=2026-13-01", "to"),
        ("dismissed=all", "dismissed"),
        ("q=" + "x" * 201, "q"),
    ):
        r = await hist(qs)
        assert r.status_code == 422, (qs, r.text)
        assert r.json()["error"]["details"][0]["loc"] == ["query", loc], (qs, r.text)
    r = await hist("from=2026-12-02T00:00:00Z&to=2026-12-01T00:00:00Z")
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"][0] == "query"
    assert (await hist("q=" + "x" * 200)).status_code == 200
    # state filter (csv), kind filter, origin
    failed = (await hist("state=failed")).json()
    assert {i["state"] for i in failed["items"]} == {"failed"} and failed["total"] == 2
    both = (await hist("state=failed,succeeded")).json()
    assert both["total"] == 6
    assert (await hist("kind=sensors.bulk_impact")).json()["total"] == 0
    assert (await hist("origin=schedule")).json()["total"] == 0
    assert (await hist("origin=user,schedule")).json()["total"] == 6
    # q: case-insensitive substring of target.name; % and _ are literal characters
    assert (await hist("q=target_3")).json()["total"] == 1
    assert (await hist("q=TARGET")).json()["total"] == 6
    assert (await hist("q=%25")).json()["total"] == 6  # every name ends with "%"
    assert (await hist("q=t_rget")).json()["total"] == 0  # "_" is not a wildcard
    assert (await hist("q=3%25")).json()["total"] == 1
    # time range on created_at (inclusive), with and without a zone
    one = (await admin.get(f"/api/operations/{ids[2]}")).json()
    r = (await hist(f"from={one['created_at']}&to={one['created_at']}")).json()
    assert [i["id"] for i in r["items"]] == [ids[2]]
    assert (await hist("from=2999-01-01T00:00:00")).json()["total"] == 0
    # dismissed include / only / exclude
    await admin.post("/api/operations/dismiss", json={"ids": ids[:2]})
    assert (await hist("dismissed=only")).json()["total"] == 2
    assert (await hist("dismissed=exclude")).json()["total"] == 4
    assert (await hist("dismissed=include")).json()["total"] == 6
    assert (await hist("")).json()["total"] == 6


# ---------------------------------------------------------------------------- seen / dismiss
async def test_seen_dismiss_semantics(rt: Runtime, admin: httpx.AsyncClient, fast: None) -> None:
    for body in (
        {},
        {"ids": []},
        {"ids": list(range(1, 1002))},
        {"ids": [1], "finished_before": "2026-12-01T00:00:00Z"},
        {"finished_before": "2026-12-01T00:00:00"},  # no zone
        {"finished_before": "soon"},
        {"ids": [1], "extra": 1},
    ):
        for path in ("/api/operations/seen", "/api/operations/dismiss"):
            r = await admin.post(path, json=body)
            assert r.status_code == 422, (path, body, r.text)
    assert (
        await admin.post("/api/operations/seen", json={"ids": list(range(1, 1001))})
    ).status_code == 200
    ids = await finished_ops(rt, 5)
    uid = await uid_of(rt)
    running = await rt.operations.start(user_id=uid, kind="sensors.bulk_delete", total=1)
    try:
        ops = {i: (await admin.get(f"/api/operations/{i}")).json() for i in ids}
        # finished_before = the 3rd finished_at exactly as the API showed it (ms precision)
        r = await admin.post(
            "/api/operations/seen", json={"finished_before": ops[ids[2]]["finished_at"]}
        )
        assert r.status_code == 200
        seen = {i: (await admin.get(f"/api/operations/{i}")).json()["seen"] for i in ids}
        assert seen == {ids[0]: True, ids[1]: True, ids[2]: True, ids[3]: False, ids[4]: False}
        assert r.json()["summary"]["unseen"] == 2
        # dismiss with ids: running row ignored; dismissed implies seen; updated_at unchanged
        r = await admin.post(
            "/api/operations/dismiss", json={"ids": [ids[3], int(running.id), 99999999]}
        )
        assert r.status_code == 200 and r.json()["dismissed"] == 1
        d = (await admin.get(f"/api/operations/{ids[3]}")).json()
        assert d["dismissed"] is True and d["seen"] is True
        assert d["updated_at"] == ops[ids[3]]["updated_at"]
        rr = (await admin.get(f"/api/operations/{running.id}")).json()
        assert rr["dismissed"] is False and rr["seen"] is False
        # again: nothing more
        r = await admin.post("/api/operations/dismiss", json={"ids": [ids[3]]})
        assert r.json()["dismissed"] == 0
        # Clear finished: every finished row up to a time, running ones never
        r = await admin.post(
            "/api/operations/dismiss", json={"finished_before": "2999-01-01T00:00:00Z"}
        )
        assert r.json()["dismissed"] == 4
        assert r.json()["summary"] == {
            "running": 1,
            "queued": 0,
            "unseen": 0,
            "unseen_failed": 0,
            "unseen_partial": 0,
        }
        fin = (await admin.get("/api/operations?view=finished")).json()
        assert fin["items"] == [] and fin["total"] == 0
        act = (await admin.get("/api/operations")).json()
        assert [i["id"] for i in act["items"]] == [running.id]
    finally:
        await running.finish("succeeded")


# ---------------------------------------------------------------------------- request_id
@needs("sensors.bulk_impact")
async def test_request_id_per_user(
    rt: Runtime, app: Any, admin: httpx.AsyncClient, sensors: list[int], fast: None
) -> None:
    rid = str(uuid.uuid4())
    body = {
        "kind": "sensors.bulk_impact",
        "request_id": rid,
        "params": {"sensor_ids": sensors, "impact": "warning"},
    }
    r = await admin.post("/api/operations", json=body)
    assert r.status_code == 202 and r.json()["replayed"] is False
    first = await wait_done(admin, r.json()["operation"]["id"])
    r = await admin.post("/api/operations", json=body)
    assert r.status_code == 202 and r.json()["replayed"] is True
    assert r.json()["operation"]["id"] == first["id"]
    assert r.json()["operation"]["state"] == "succeeded"
    # same request_id, another kind / other params -> conflict
    for other in (
        {**body, "kind": "sensors.bulk_delete", "params": {"sensor_ids": sensors}},
        {**body, "params": {"sensor_ids": sensors, "impact": "none"}},
        {**body, "params": {"sensor_ids": sensors[:1], "impact": "warning"}},
    ):
        r = await admin.post("/api/operations", json=other)
        assert r.status_code == 409 and r.json()["error"]["code"] == "request_id_conflict"
    # the same request_id of another user is independent (never a replay of a foreign row)
    await _user(admin, "admin3", "admin")
    async with _client(app) as c:
        await _login(c, "admin3")
        r = await c.post("/api/operations", json=body)
        assert r.status_code == 202, r.text
        assert r.json()["replayed"] is False and r.json()["operation"]["id"] != first["id"]
        await wait_done(c, r.json()["operation"]["id"])
    # malformed request ids
    for bad in ("", "not-a-uuid", None):
        r = await admin.post("/api/operations", json={**body, "request_id": bad})
        assert r.status_code == 422
    r = await admin.post("/api/operations", json={"kind": "sensors.bulk_impact", "params": {}})
    assert r.status_code == 422  # request_id is required


# ---------------------------------------------------------------------------- no ceiling
@needs("sensors.bulk_impact")
async def test_no_item_ceiling_unknown_ids_and_body_limit(
    rt: Runtime, admin: httpx.AsyncClient, fast: None
) -> None:
    dev = await make_device(admin, name="sw-many", host="127.0.51.1")
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO sensors (device_id, type, name, config, interval_s, enabled) "
                "SELECT :d, 'ping', 'bulk' || g, '{}', 60, false FROM generate_series(1, 1500) g"
            ),
            {"d": dev["id"]},
        )
        await s.commit()
        ids = [
            r[0]
            for r in await s.execute(
                text("SELECT id FROM sensors WHERE device_id = :d ORDER BY id"), {"d": dev["id"]}
            )
        ]
    assert len(ids) == 1500
    # the synchronous endpoint keeps its ceiling (1000) and names the kind
    r = await admin.post("/api/sensors/bulk-impact", json={"sensor_ids": ids, "impact": "warning"})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["use_kind"] == "sensors.bulk_impact"
    # unknown ids -> 422 naming them, before any row
    n0 = await op_count(rt)
    r = await start(
        admin, "sensors.bulk_impact", sensor_ids=[*ids, 99999991, 99999992], impact="warning"
    )
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert err["details"][0]["loc"] == ["body", "params", "sensor_ids"]
    assert "99999991" in str(err) and "99999992" in str(err)
    assert await op_count(rt) == n0
    # the operation kind takes all 1 500 as ONE operation
    r = await start(admin, "sensors.bulk_impact", sensor_ids=ids, impact="warning")
    assert r.status_code == 202, r.text
    op = await wait_done(admin, r.json()["operation"]["id"])
    assert op["state"] == "succeeded" and op["progress"] == {
        "done": 1500,
        "total": 1500,
        "unit": "sensors",
    }
    assert op["counters"]["updated"] == 1500
    assert await op_count(rt) == n0 + 1
    # the request body limit is the only bound
    limit = rt.settings.netmon_max_body_bytes
    huge = list(range(1_000_000, 1_000_000 + limit // 7))  # 8 bytes per id
    r = await start(admin, "sensors.bulk_delete", sensor_ids=huge)
    assert r.status_code == 413, r.status_code
    assert await op_count(rt) == n0 + 1


# ---------------------------------------------------------------------------- cancel / rerun
@needs("sensors.bulk_impact")
async def test_cancel_and_rerun_codes(
    rt: Runtime, admin: httpx.AsyncClient, sensors: list[int], fast: None
) -> None:
    r = await start(admin, "sensors.bulk_impact", sensor_ids=sensors, impact="warning")
    op = await wait_done(admin, r.json()["operation"]["id"])
    r = await admin.post(f"/api/operations/{op['id']}/cancel")
    assert r.status_code == 409 and r.json()["error"]["code"] == "operation_finished"
    assert r.json()["error"]["details"] == [{"state": "succeeded"}]
    # a kind without "Run again" / without cancel
    uid = await uid_of(rt)
    h = await rt.operations.start(user_id=uid, kind="report.preview")
    try:
        r = await admin.post(f"/api/operations/{h.id}/cancel")
        assert r.status_code == 409 and r.json()["error"]["code"] == "not_cancellable"
        r = await admin.post(f"/api/operations/{h.id}/rerun")
        assert r.status_code == 409 and r.json()["error"]["code"] == "not_rerunnable"
    finally:
        await h.finish("succeeded")
    r = await admin.post(f"/api/operations/{h.id}/rerun")
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_rerunnable"
    # a rerunnable kind while it still runs
    h2 = await rt.operations.start(
        user_id=uid, kind="sensors.bulk_impact", input={"sensor_ids": sensors, "impact": "none"}
    )
    try:
        r = await admin.post(f"/api/operations/{h2.id}/rerun")
        assert r.status_code == 409 and r.json()["error"]["code"] == "not_rerunnable"
    finally:
        await h2.finish("succeeded")
    # rerun: a new, independent operation from the stored input
    r = await admin.post(f"/api/operations/{op['id']}/rerun")
    assert r.status_code == 202 and set(r.json()) == {"operation"}
    new = await wait_done(admin, r.json()["operation"]["id"])
    assert new["id"] != op["id"] and new["counters"]["unchanged"] == len(sensors)
    # export file of a non-export kind: 404 (not an export)
    r = await admin.get(f"/api/operations/{op['id']}/file")
    assert r.status_code == 404


@needs("export.ports_csv")
async def test_estimate_and_start_validation(admin: httpx.AsyncClient, fast: None) -> None:
    for body in (
        {"kind": "sensors.bulk_delete", "params": {}},  # not an export kind
        {"kind": "nope", "params": {}},
        {"kind": "export.ports_csv", "params": {"device_id": "x"}},
        {"kind": "export.ports_csv", "params": {"device_id": 1, "extra": 1}},
    ):
        r = await admin.post("/api/operations/estimate", json=body)
        assert r.status_code == 422, (body, r.text)
    r = await admin.post(
        "/api/operations/estimate", json={"kind": "sensors.bulk_delete", "params": {}}
    )
    assert r.json()["error"]["details"][0]["loc"] == ["body", "kind"]
    r = await admin.post(
        "/api/operations/estimate", json={"kind": "export.ports_csv", "params": {"device_id": "x"}}
    )
    assert r.json()["error"]["details"][0]["loc"][:3] == ["body", "params", "device_id"]
    # every kind started by its own endpoint is refused here
    for name, k in registry.KINDS.items():
        if not k.api:
            r = await start(admin, name)
            assert r.status_code == 422, name
            assert r.json()["error"]["details"][0]["loc"] == ["body", "kind"]


# ---------------------------------------------------------------------------- docs = code
def test_documented_settings_ranges_match_the_code() -> None:
    from netmon.schemas.operations import SETTINGS_RANGES

    doc = (DOCS / "data-model.md").read_text(encoding="utf-8")
    row = re.compile(r"^\| `([a-z_]+)` \| int ([\d ]+)–([\d ]+) \| `(\d+)` \|", re.M)
    found = {
        m.group(1): (
            int(m.group(4)),
            int(m.group(2).replace(" ", "")),
            int(m.group(3).replace(" ", "")),
        )
        for m in row.finditer(doc)
        if m.group(1) in SETTINGS_RANGES
    }
    assert found == SETTINGS_RANGES


def test_documented_kinds_match_the_registry() -> None:
    api = (DOCS / "api.md").read_text(encoding="utf-8")
    sect = api[api.index("### [ops] Kinds") : api.index("### [ops] Starting a kind")]
    rows = re.findall(r"^\| `([a-z_.]+)` \| (.+)$", sect, re.M)
    doc_kinds = {k: rest for k, rest in rows}
    assert set(doc_kinds) == set(registry.KINDS)
    for name, rest in doc_kinds.items():
        k = registry.KINDS[name]
        cols = [c.strip() for c in rest.split(" | ")]
        params_col = cols[1]
        documented = set(re.findall(r"`([a-z_]+)`", params_col))
        # every whitelisted key of the registry is documented for the kind
        assert set(k.params) <= documented, (name, k.params, documented)


def test_iso_ms_roundtrip() -> None:
    from netmon.operations.service import iso_ms

    dt = datetime.fromisoformat("2026-12-03T10:00:00.123999+00:00")
    assert iso_ms(dt) == "2026-12-03T10:00:00.123Z"


@needs("export.config_zip")
async def test_config_zip_unknown_group_is_refused_before_start(
    rt: Runtime, admin: httpx.AsyncClient, feats: Any, fast: None
) -> None:
    feats(config_backup=True)
    n0 = await op_count(rt)
    r = await start(admin, "export.config_zip", group_id=99999999)
    assert r.status_code in (404, 422), r.text
    assert await op_count(rt) == n0
