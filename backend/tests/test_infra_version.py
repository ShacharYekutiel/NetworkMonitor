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
