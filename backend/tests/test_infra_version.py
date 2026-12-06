"""[infra-F0] F0-07b product-version detection and variant selection (data-model § Version
detection and variant selection; product rule (b)): parsing (dotted, semver, regex), range
matching, supported / best_effort / newer / unknown, variant choice; a detected version change
switches variants, keeps every sensor and writes one `infra_binding_version` event; the
collector re-detects daily and after a `not_present` answer."""

from __future__ import annotations

import shutil
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.bindings import version
from netmon.infra.collector.runtime import InfraCollector
from netmon.templates import registry
from tests.conftest import make_device, requires_db

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))
from harness import Appliance, fixture_template, start_appliance  # noqa: E402

TID = "qa_appliance"


@pytest.mark.parametrize(
    ("raw", "parse", "expected"),
    [
        ("2.4.1", "dotted", (2, 4, 1, 0)),
        ("16", "dotted", (16, 0, 0, 0)),
        ("v3.0.1", "dotted", (3, 0, 1, 0)),
        ("1.2.3.4.5", "dotted", (1, 2, 3, 4)),
        ("10.0.17763.1 (build)", "dotted", (10, 0, 17763, 1)),
        ("2.1.0-rc.1+abc", "semver", (2, 1, 0, 0)),
        ("2.1", "semver", None),
        ("Release 8.4 P2", {"regex": r"Release (\d+\.\d+)"}, (8, 4, 0, 0)),
        ("no digits", {"regex": r"(\d+)"}, None),
        ("", "dotted", None),
        (True, "dotted", None),
    ],
)
def test_parse(raw: Any, parse: Any, expected: Any) -> None:
    assert version.parse_detected(raw, parse)[0] == expected


@pytest.mark.parametrize(
    ("v", "status"),
    [
        ((16, 0, 1, 0), "supported"),
        ((17, 5, 0, 0), "supported"),
        ((15, 0, 0, 0), "best_effort"),  # below every range
        ((13, 9, 0, 0), "best_effort"),  # below best_effort_below
        ((19, 0, 0, 0), "newer"),
        (None, "unknown"),
    ],
)
def test_version_status(v: Any, status: str) -> None:
    meta = {"supported_versions": [">=16.0,<17.0", ">=17.0,<18.0"], "best_effort_below": "14.0"}
    assert version.version_status(meta, v) == status


def test_choose_variants_never_fail_whole() -> None:
    queries = [
        {"id": "a", "variants": [{"when": {"version": ">=2.0"}}, {"when": {"version": "<2.0"}}]},
        {"id": "b", "variants": [{"when": {"version": ">=2.0,<3.0"}}]},
        {"id": "c", "kind": "http_get", "variants": None},
    ]
    assert version.choose_variants(queries, (1, 5, 0, 0), None, "best_effort") == {
        "a": 1,
        "b": None,
    }
    assert version.choose_variants(queries, (9, 0, 0, 0), None, "newer") == {"a": 0, "b": 0}
    assert version.choose_variants(queries, None, None, "unknown") == {"a": 0, "b": 0}


# ---------------------------------------------------------------- with the database
@pytest.fixture(scope="module")
def appliance() -> Iterator[Appliance]:
    app = start_appliance(version="2.4.1")
    try:
        yield app
    finally:
        app.stop()


@pytest.fixture
async def bound(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, tmp_path: Path
) -> AsyncIterator[dict[str, Any]]:
    appliance.reset()
    shutil.copy(fixture_template("v1/qa_appliance.yaml"), tmp_path / "qa_appliance.yaml")
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    rt.features.values["infra_applications"] = True
    d = await make_device(admin)
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": TID, "params": {"port": appliance.port}},
    )
    assert r.status_code == 201, r.text
    try:
        yield r.json()
    finally:
        registry.install(before)
        rt.features.values.pop("infra_applications", None)


async def _q(rt: Any, sql: str) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        return [dict(r._mapping) for r in await session.execute(text(sql))]  # noqa: SLF001


@requires_db
async def test_version_change_switches_variants_one_event(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, bound: dict[str, Any]
) -> None:
    b = bound
    assert (b["detected_version"], b["version_status"]) == ("2.4.1", "supported")
    sensors_before = (await admin.get("/api/sensors", params={"device_id": b["device_id"]})).json()
    r = await admin.post(f"/api/bindings/{b['id']}/probe-version")
    assert r.status_code == 200 and r.json()["detected_version"] == "2.4.1"
    assert await _q(rt, "SELECT id FROM events WHERE kind = 'infra_binding_version'") == []
    appliance.set_version("1.9.2")
    r = await admin.post(f"/api/bindings/{b['id']}/probe-version")
    out = r.json()
    assert (out["detected_version"], out["version_status"]) == ("1.9.2", "best_effort")
    q = {x["id"]: x for x in out["queries"]}
    assert (q["health"]["variant"], q["volumes"]["variant"]) == (1, 1)
    assert q["services"]["supported"] is False and q["services"]["variant"] is None
    ev = await _q(rt, "SELECT message, device_id FROM events WHERE kind = 'infra_binding_version'")
    assert len(ev) == 1 and ev[0]["device_id"] == b["device_id"]
    assert "is now 1.9.2 (was 2.4.1); 3 queries switched variant" in ev[0]["message"]
    sensors_after = (await admin.get("/api/sensors", params={"device_id": b["device_id"]})).json()
    assert [s["id"] for s in sensors_after["items"]] == [s["id"] for s in sensors_before["items"]]
    appliance.set_version("3.0.1")
    out = (await admin.post(f"/api/bindings/{b['id']}/probe-version")).json()
    assert out["version_status"] == "newer"
    assert {x["id"]: x["variant"] for x in out["queries"]}["services"] == 0


@requires_db
async def test_collector_probes_daily_and_after_not_present(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, bound: dict[str, Any]
) -> None:
    for f in ("infra_applications",):
        rt.features.values[f] = True
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = True
    c.writer.start()
    try:
        await c.reload()
        assert c._probe_due == {bound["id"]: 1000.0 + 86_400}  # noqa: SLF001
        appliance.set_version("1.9.2")
        # the v2 paths answer 404 now (not_present); IT-X27: a start spreads the first
        # collections over min(interval, 60 s)
        await c.run_due(now[0] + 60)
        await c.writer.flush()
        assert c._probe_due[bound["id"]] <= now[0] + 60  # noqa: SLF001
        now[0] += 61
        tasks = c._start_probes()  # noqa: SLF001
        assert len(tasks) == 1
        await c.idle()
        b = (await admin.get(f"/api/devices/{bound['device_id']}/bindings")).json()["items"][0]
        assert b["detected_version"] == "1.9.2"
        assert c._probe_due[bound["id"]] == now[0] + 86_400  # noqa: SLF001
    finally:
        await c.end()


# ---------------------------------------------------------------- [infra-S1] S1-17
from datetime import UTC, date, datetime  # noqa: E402

VC_PHASES = [
    {
        "range": ">=7.0,<8.0",
        "phases": [
            {"phase": "general", "ends": "2025-10-02"},
            {"phase": "technical_guidance", "ends": "2027-04-02"},
        ],
    },
    {"range": ">=8.0,<9.0", "phases": [{"phase": "general", "ends": "2027-10-11"}]},
    {"range": ">=9.0,<10.0", "phases": [{"phase": "general", "ends": None}]},  # open
    {"range": ">=6.7,<7.0", "phases": [{"phase": "paid_esu", "ends": "2030-01-01"}]},
]
VC_META = {
    "supported_versions": [">=6.7,<7.0", ">=7.0,<8.0", ">=8.0,<9.0", ">=9.0,<10.0", ">=10.0,<11.0"],
    "best_effort_below": "6.7",
    "version_probe": {"query": "about", "field": "version", "parse": "dotted"},
}


def _st(v: tuple[int, ...] | None, day: str) -> str:
    return version.version_status(VC_META, v, date.fromisoformat(day), VC_PHASES)


def test_support_phases_by_date() -> None:
    v7 = (7, 0, 3, 0)
    assert version.COUNTED_PHASES is version.schema2.COUNTED_PHASES  # re-exported, not redefined
    assert _st(v7, "2027-04-02") == "supported"  # the last day of technical guidance
    assert _st(v7, "2027-04-03") == "best_effort"
    assert _st((8, 0, 3, 0), "2027-04-03") == "supported"
    assert _st((9, 1, 0, 0), "2099-01-01") == "supported"  # an open last phase never ends
    assert _st((6, 7, 0, 0), "2026-12-03") == "best_effort"  # paid ESU only: never "open"
    assert _st((10, 0, 0, 0), "2099-01-01") == "supported"  # a string range: as before
    assert _st((11, 0, 0, 0), "2026-12-03") == "newer"
    assert _st((6, 5, 0, 0), "2026-12-03") == "best_effort"
    assert _st(None, "2026-12-03") == "unknown"
    # without a date: the F0 rule exactly
    assert version.version_status(VC_META, v7) == "supported"
    s = version.support(VC_PHASES, v7, date(2027, 1, 1), 90)
    assert s == {
        "range": ">=7.0,<8.0",
        "phase": "technical_guidance",
        "phase_ends": "2027-04-02",
        "support_ends": "2027-04-02",
        "ended": False,
        "days_left": 91,
        "notice": False,
    }
    assert version.support(VC_PHASES, v7, date(2027, 1, 2), 90)["notice"] is True
    assert version.support(VC_PHASES, v7, date(2027, 1, 2), 0)["notice"] is False  # 0 = none
    s = version.support(VC_PHASES, (7, 0, 3, 0), date(2027, 4, 3), 90)
    assert (s["ended"], s["phase"], s["days_left"], s["support_ends"]) == (
        True, None, None, "2027-04-02",
    )  # fmt: skip
    s = version.support(VC_PHASES, (9, 1, 0, 0), date(2027, 1, 1), 90)
    assert (s["support_ends"], s["days_left"], s["notice"], s["phase"]) == (
        None, None, False, "general",
    )  # fmt: skip
    s = version.support(VC_PHASES, (6, 7, 0, 0), date(2027, 1, 1), 90)
    assert s["ended"] is True and s["support_ends"] is None
    assert version.support(VC_PHASES, (10, 0, 0, 0), date(2027, 1, 1), 90) is None
    assert version.support(VC_PHASES, None, date(2027, 1, 1), 90) is None


def test_time_zone_day_boundary() -> None:
    at = datetime(2027, 4, 2, 22, 30, tzinfo=UTC)  # 2027-04-03 01:30 in Jerusalem
    assert version.today_in("UTC", at) == date(2027, 4, 2)
    assert version.today_in("Asia/Jerusalem", at) == date(2027, 4, 3)
    assert version.today_in("Not/AZone", at) == date(2027, 4, 2)
    nxt = version.next_support_pass("Asia/Jerusalem", at)
    assert nxt.isoformat() == "2027-04-04T00:05:00+03:00"
    assert version.next_support_pass("UTC", datetime(2027, 4, 2, 0, 1, tzinfo=UTC)).isoformat() == (
        "2027-04-02T00:05:00+00:00"
    )


async def _vc_binding(
    rt: Any, admin: httpx.AsyncClient, detected: str, phases: list[Any] | None = None
) -> tuple[int, int]:
    import json

    d = await make_device(admin, name=f"VC-{detected}")
    snap = {
        "template": {
            "id": "vmware_vcenter",
            "name": {"en": "vCenter"},
            "requires": {"source": "vsphere", "feature": "infra_virtualization"},
            **VC_META,
        },
        "source_template": {"support_phases": VC_PHASES if phases is None else phases},
        "params": {},
        "queries": [],
    }
    async with rt.sessionmaker() as s:
        bid = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest, detected_version, "
                    "version_status) VALUES (:d, 'vmware_vcenter', 1, 'builtin', "
                    "CAST(:r AS jsonb), repeat('a', 64), :v, 'supported') RETURNING id"
                ),
                {"d": d["id"], "r": json.dumps(snap), "v": detected},
            )
        ).scalar_one()
        await s.commit()
    return int(bid), int(d["id"])


@requires_db
async def test_daily_support_pass_one_event_no_remote_call(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.infra.bindings import preview as pv
    from netmon.infra.bindings import service as svc

    async def no_probe(*a: Any, **k: Any) -> Any:
        raise AssertionError("the support pass made a remote call")

    monkeypatch.setattr(pv, "probe_version", no_probe)
    bid, did = await _vc_binding(rt, admin, "7.0.3")
    await admin.put("/api/settings", json={"timezone": "UTC"})

    async def run(at: datetime) -> list[Any]:
        async with rt.sessionmaker() as s:
            evs = await svc.support_pass(s, rt, at)
            await s.commit()
        return evs

    assert await run(datetime(2027, 4, 2, 0, 5, tzinfo=UTC)) == []
    evs = await run(datetime(2027, 4, 3, 0, 5, tzinfo=UTC))
    assert [e.message for e in evs] == [
        "vCenter 7.0.3 on VC-7.0.3 is now out of vendor support (technical guidance ended "
        "2027-04-02) — best effort"
    ]
    assert evs[0].kind == "infra_binding_version" and evs[0].device_id == did
    assert await run(datetime(2027, 4, 4, 0, 5, tzinfo=UTC)) == []  # one event per change
    async with rt.sessionmaker() as s:
        st = (
            await s.execute(
                text("SELECT version_status FROM template_bindings WHERE id = :b"), {"b": bid}
            )
        ).scalar_one()
    assert st == "best_effort"


@requires_db
async def test_binding_support_at_read_time(rt: Any, admin: httpx.AsyncClient) -> None:
    """`Binding.support` / `BindingListItem.support` and `version_status` are computed when
    read: a version whose support ended yesterday reads `best_effort` although the stored
    value (no pass has run) is still `supported`."""
    from datetime import timedelta

    today = version.today_in("UTC", datetime.now(UTC))
    soon, past = (today + timedelta(days=23)).isoformat(), (today - timedelta(days=1)).isoformat()
    phases = [
        {"range": ">=7.0,<8.0", "phases": [{"phase": "technical_guidance", "ends": soon}]},
        {"range": ">=8.0,<9.0", "phases": [{"phase": "general", "ends": past}]},
    ]
    await admin.put("/api/settings", json={"timezone": "UTC", "infra_support_end_notice_days": 30})
    rt.features.values["infra_virtualization"] = True
    try:
        b7, d7 = await _vc_binding(rt, admin, "7.0.3", phases)
        b8, d8 = await _vc_binding(rt, admin, "8.0.2", phases)

        async def get(did: int, bid: int) -> dict[str, Any]:
            r = await admin.get(f"/api/devices/{did}/bindings")
            assert r.status_code == 200, r.text
            return next(i for i in r.json()["items"] if i["id"] == bid)

        b = await get(d7, b7)
        assert b["version_status"] == "supported"
        assert b["support"] == {
            "range": ">=7.0,<8.0",
            "phase": "technical_guidance",
            "phase_ends": soon,
            "support_ends": soon,
            "ended": False,
            "days_left": 23,
            "notice": True,
        }
        b = await get(d8, b8)
        assert b["version_status"] == "best_effort" and b["support"]["ended"] is True
        items = (await admin.get("/api/bindings", params={"template_id": "vmware_vcenter"})).json()
        by_id = {i["id"]: i for i in items["items"]}
        assert by_id[b7]["support"]["days_left"] == 23
        assert by_id[b8]["version_status"] == "best_effort"
    finally:
        rt.features.values.pop("infra_virtualization", None)
        await admin.put("/api/settings", json={"infra_support_end_notice_days": 90})
