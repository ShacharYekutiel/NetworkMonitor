"""[infra-F0] F0-07b template upgrades of a binding: preview (added / changed / removed, user-edited
thresholds), apply (thresholds kept unless take_new_defaults, unfed sensors paused, new sensors
created), 409 upgrade_stale, skip, auto-upgrade of add-only previews (QA fixtures v1 -> v2 / v3,
backend/tests/fixtures/templates_infra/cases.json)."""

from __future__ import annotations

import shutil
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.bindings import service as svc
from netmon.infra.bindings import upgrade as up
from netmon.templates import registry
from tests.conftest import make_device, requires_db

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))
from harness import Appliance, fixture_template, start_appliance  # noqa: E402

pytestmark = requires_db
TID = "qa_appliance"


def test_superset() -> None:
    assert up.superset({"a": [1, 2]}, {"a": [1, 2, 3], "b": 1})
    assert not up.superset({"a": [1, 2]}, {"a": [2, 1]})
    assert not up.superset({"a": 1}, {})
    assert up.superset("x", "x") and not up.superset(1, 2)


@pytest.fixture(scope="module")
def appliance() -> Iterator[Appliance]:
    app = start_appliance(version="2.4.1")
    try:
        yield app
    finally:
        app.stop()


class Versions:
    def __init__(self, base: Path) -> None:
        self.base = base

    def install(self, version: str) -> None:
        d = self.base / version
        d.mkdir(exist_ok=True)
        shutil.copy(fixture_template(f"{version}/qa_appliance.yaml"), d / "qa_appliance.yaml")
        reg = registry.build(registry.BUILTIN_DIR, d)
        assert TID in reg.service_by_id, reg.errors
        registry.install(reg)


@pytest.fixture
async def env(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, tmp_path: Path
) -> AsyncIterator[tuple[httpx.AsyncClient, Versions, dict[str, Any]]]:
    appliance.reset()
    before = registry.current()
    v = Versions(tmp_path)
    v.install("v1")
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    d = await make_device(admin)
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": TID, "params": {"port": appliance.port}},
    )
    assert r.status_code == 201, r.text
    try:
        yield admin, v, r.json()
    finally:
        registry.install(before)
        rt.features.values.pop("infra_applications", None)


async def _q(rt: Any, sql: str, **p: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        return [dict(r._mapping) for r in await session.execute(text(sql), p)]  # noqa: SLF001


async def _sensor(c: httpx.AsyncClient, device_id: int, key: str) -> dict[str, Any]:
    items = (await c.get("/api/sensors", params={"device_id": device_id})).json()["items"]
    return next(s for s in items if (s["config"].get("sensor") or s["config"].get("rollup")) == key)


async def test_no_newer_version_404(env: Any) -> None:
    c, _, b = env
    r = await c.get(f"/api/bindings/{b['id']}/upgrade")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert b["upgrade_available"] is None


async def test_add_only_upgrade(rt: Any, env: Any) -> None:
    c, v, b = env
    v.install("v2_adds")
    listed = (await c.get(f"/api/devices/{b['device_id']}/bindings")).json()["items"][0]
    assert listed["upgrade_available"] == 2
    p = (await c.get(f"/api/bindings/{b['id']}/upgrade")).json()
    assert p["binding_id"] == b["id"] and (p["from_version"], p["to_version"]) == (1, 2)
    assert p["only_adds"] is True
    assert p["sensors_added"] == ["cpu_metric"] and p["sensors_unfed"] == []
    assert p["thresholds_changed"] == []
    assert p["queries_changed"] == [{"id": "metrics", "change": "changed"}]
    assert p["sets_added"] == [] and p["sets_changed"] == [] and p["views_changed"] == []
    assert len(p["digest"]) == 64
    r = await c.post(
        f"/api/bindings/{b['id']}/upgrade",
        json={"to_version": 2, "digest": p["digest"], "take_new_defaults": False},
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["template_version"] == 2 and out["upgrade_available"] is None
    assert out["sensor_count"] == b["sensor_count"] + 1
    s = await _sensor(c, b["device_id"], "cpu_metric")
    assert s["binding"]["id"] == b["id"] and s["channels"][0]["warning_max"] == 80
    audit = await _q(rt, "SELECT changes FROM audit_log WHERE action = 'binding.upgrade'")
    assert audit[0]["changes"]["template_version"] == [1, 2]
    assert (await c.get(f"/api/bindings/{b['id']}/upgrade")).status_code == 404


async def test_changing_upgrade_keeps_user_thresholds(rt: Any, env: Any) -> None:
    c, v, b = env
    health = await _sensor(c, b["device_id"], "health")
    r = await c.patch(
        f"/api/sensors/{health['id']}", json={"channels": [{"key": "cpu_pct", "warning_max": 85}]}
    )
    assert r.status_code == 200, r.text
    v.install("v3_changes")
    p = (await c.get(f"/api/bindings/{b['id']}/upgrade")).json()
    assert p["only_adds"] is False
    assert p["sensors_unfed"] == ["uptime"] and p["sensors_added"] == []
    assert p["thresholds_changed"] == [
        {
            "sensor": "health",
            "channel": "cpu_pct",
            "from": {"warning_max": 80},
            "to": {"warning_max": 70},
            "user_edited": True,
        }
    ]
    # stale: another digest / version than the registry's now
    for body in (
        {"to_version": 3, "digest": "0" * 64},
        {"to_version": 4, "digest": p["digest"]},
    ):
        r = await c.post(f"/api/bindings/{b['id']}/upgrade", json=body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "upgrade_stale"
    r = await c.post(
        f"/api/bindings/{b['id']}/upgrade", json={"to_version": 3, "digest": p["digest"]}
    )
    assert r.status_code == 200, r.text
    assert r.json()["template_version"] == 3
    health = await _sensor(c, b["device_id"], "health")
    assert {ch["key"]: ch["warning_max"] for ch in health["channels"]}["cpu_pct"] == 85
    uptime = await _sensor(c, b["device_id"], "uptime")  # kept, paused, never deleted
    assert uptime["enabled"] is False and uptime["status"] == "paused"


async def test_take_new_defaults(env: Any) -> None:
    c, v, b = env
    health = await _sensor(c, b["device_id"], "health")
    await c.patch(
        f"/api/sensors/{health['id']}", json={"channels": [{"key": "cpu_pct", "warning_max": 85}]}
    )
    v.install("v3_changes")
    p = (await c.get(f"/api/bindings/{b['id']}/upgrade")).json()
    r = await c.post(
        f"/api/bindings/{b['id']}/upgrade",
        json={"to_version": 3, "digest": p["digest"], "take_new_defaults": True},
    )
    assert r.status_code == 200
    health = await _sensor(c, b["device_id"], "health")
    assert {ch["key"]: ch["warning_max"] for ch in health["channels"]}["cpu_pct"] == 70


async def test_skip(env: Any) -> None:
    c, v, b = env
    v.install("v2_adds")
    r = await c.post(f"/api/bindings/{b['id']}/upgrade/skip", json={"version": 2})
    assert r.status_code == 200 and r.json()["upgrade_available"] is None
    r = await c.post(f"/api/bindings/{b['id']}/upgrade/skip", json={"version": 1})
    assert r.status_code == 422
    v.install("v3_changes")  # a still newer version shows the badge again
    listed = (await c.get(f"/api/devices/{b['device_id']}/bindings")).json()["items"][0]
    assert listed["upgrade_available"] == 3


async def test_auto_upgrade_only_adds(rt: Any, env: Any) -> None:
    c, v, b = env
    v.install("v2_adds")
    assert await svc.auto_upgrade(rt) == 0  # the setting is OFF by default
    r = await c.put("/api/settings", json={"templates_auto_upgrade": True})  # IT-X6: registered
    assert r.status_code == 200, r.text
    v.install("v3_changes")
    assert await svc.auto_upgrade(rt) == 0  # changes and removals wait for the user
    v.install("v2_adds")
    assert await svc.auto_upgrade(rt) == 1
    listed = (await c.get(f"/api/devices/{b['device_id']}/bindings")).json()["items"][0]
    assert listed["template_version"] == 2
    rows = await _q(
        rt, "SELECT actor_type, changes FROM audit_log WHERE action = 'binding.upgrade'"
    )
    assert rows[0]["actor_type"] == "system" and rows[0]["changes"]["auto"] == [None, True]
