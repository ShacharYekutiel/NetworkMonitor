"""[infra-F0] IT-X8: upgrades with new params (`params_added` / `removed` / `changed`, `params` on
apply, `needs_value` blocks auto-upgrade), `right_to_grant` as l10n (kind text en / he, a query's
`grant` override), a paused binding's sensors read `unknown` "Template binding paused"."""

from __future__ import annotations

import copy
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from sqlalchemy import text

from netmon.infra.bindings import preview as pv
from netmon.infra.bindings import service as svc
from netmon.infra.bindings import upgrade as up
from netmon.templates import registry
from tests.conftest import make_device, requires_db

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))
from harness import Appliance, fixture_template, start_appliance  # noqa: E402

TID = "qa_appliance"
NEEDS = {
    "key": "site_code",
    "type": "string",
    "required": True,
    "max_len": 8,
    "label": {"en": "Site code", "he": "קוד אתר"},
}
WITH_DEFAULT = {
    "key": "retries",
    "type": "integer",
    "default": 2,
    "min": 0,
    "max": 5,
    "unit": "x",
    "label": {"en": "Retries", "he": "ניסיונות"},
}


# ---------------------------------------------------------------- pure
def _spec(**kw: Any) -> dict[str, Any]:
    base = {
        "key": "k",
        "type": "integer",
        "required": False,
        "default": 5,
        "min": 1,
        "max": 10,
        "label": {"en": "K", "he": "K"},
        "help": None,
        "unit": "",
    }
    return {**base, **kw}


def test_param_changes_pure() -> None:
    old = {"params": [_spec(), _spec(key="gone", default=1)]}
    new = {"params": [_spec(max=3), _spec(key="new", required=True, default=None)]}
    ch = up.param_changes(old, new, {"k": 7, "gone": 4})
    assert [(p["key"], p["needs_value"]) for p in ch["params_added"]] == [("new", True)]
    assert ch["params_removed"] == [{"key": "gone", "value": 4}]
    (c,) = ch["params_changed"]
    assert c["key"] == "k" and "range 1-10 -> 1-3" in c["change"]
    assert "no longer valid" in c["change"]
    # a kept value still valid: listed, but no new value needed
    ch = up.param_changes(old, new, {"k": 2, "gone": 4})
    assert "no longer valid" not in ch["params_changed"][0]["change"]
    # unchanged definition (labels may change) -> not listed
    relabel = {"params": [_spec(label={"en": "Other", "he": "Other"})]}
    assert up.param_changes({"params": [_spec()]}, relabel, {"k": 5})["params_changed"] == []


def test_upgrade_params_strict() -> None:
    from netmon.infra.bindings.resolve import ParamError

    t = {
        "params": [
            _spec(max=3),
            _spec(
                key="new", type="string", required=True, default=None, max_len=4, min=None, max=None
            ),
        ]
    }
    with pytest.raises(ParamError) as e:
        up.upgrade_params(t, {"k": 2}, None)
    assert e.value.key == "new"
    with pytest.raises(ParamError) as e:
        up.upgrade_params(t, {"k": 7}, {"new": "ab"})  # kept value fails the new range
    assert e.value.key == "k"
    with pytest.raises(ParamError) as e:
        up.upgrade_params(t, {"k": 2}, {"new": "abcdef"})
    assert e.value.key == "new"
    with pytest.raises(ParamError) as e:
        up.upgrade_params(t, {"k": 2}, {"new": "ab", "nope": 1})
    assert e.value.key == "nope"
    assert up.upgrade_params(t, {"k": 7, "gone": 1}, {"new": "ab", "k": 3}) == {
        "k": 3,
        "new": "ab",
    }


def test_grant_text_l10n() -> None:
    g = pv.right_to_grant("http_get", {"path": "/api/x"})
    assert set(g) == {"en", "he"} and "/api/x" in g["en"] and "/api/x" in g["he"]
    assert g["en"] != g["he"]
    own = {"en": "Grant the role Reader", "he": "יש להעניק את התפקיד Reader"}
    assert pv.right_to_grant("http_get", {"path": "/api/x"}, own) == own
    g = pv.right_to_grant("unknown_kind", {})
    assert set(g) == {"en", "he"}


# ---------------------------------------------------------------- API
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
        self.n = 0

    def install(self, version: str, edit: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.n += 1
        d = self.base / f"{version}-{self.n}"
        d.mkdir()
        data = yaml.safe_load(fixture_template(f"{version}/qa_appliance.yaml").read_text("utf-8"))
        if edit is not None:
            edit(data)
        (d / "qa_appliance.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), "utf-8")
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


def _add_params(*specs: dict[str, Any]) -> Callable[[dict[str, Any]], None]:
    def edit(data: dict[str, Any]) -> None:
        data["params"] = [*data["params"], *(copy.deepcopy(s) for s in specs)]

    return edit


pytestmark = requires_db


async def test_upgrade_with_a_required_param(rt: Any, env: Any) -> None:
    c, v, b = env
    v.install("v2_adds", _add_params(NEEDS, WITH_DEFAULT))
    p = (await c.get(f"/api/bindings/{b['id']}/upgrade")).json()
    added = {x["key"]: x for x in p["params_added"]}
    assert set(added) == {"site_code", "retries"}
    assert added["site_code"]["needs_value"] is True and added["site_code"]["default"] is None
    assert added["site_code"]["label"] == NEEDS["label"]
    assert added["retries"]["needs_value"] is False
    assert (added["retries"]["min"], added["retries"]["max"], added["retries"]["unit"]) == (
        0,
        5,
        "x",
    )
    assert p["params_removed"] == [] and p["params_changed"] == []
    assert p["only_adds"] is False  # a value is needed: auto-upgrade never applies it
    url = f"/api/bindings/{b['id']}/upgrade"
    base = {"to_version": 2, "digest": p["digest"]}
    r = await c.post(url, json=base)
    assert r.status_code == 422, r.text
    assert r.json()["error"]["details"][0]["loc"] == ["body", "params", "site_code"]
    r = await c.post(url, json={**base, "params": {"site_code": "far-too-long"}})
    assert r.status_code == 422
    r = await c.post(url, json={**base, "params": {"site_code": "A1", "unknown": 1}})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "params", "unknown"]
    listed = (await c.get(f"/api/devices/{b['device_id']}/bindings")).json()["items"][0]
    assert listed["template_version"] == 1  # nothing applied
    r = await c.post(url, json={**base, "params": {"site_code": "A1"}})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["template_version"] == 2
    assert out["params"]["site_code"] == "A1" and out["params"]["retries"] == 2
    rows = await _q(
        rt, "SELECT changes FROM audit_log WHERE action = 'binding.upgrade' ORDER BY id DESC"
    )
    assert rows[0]["changes"]["params"][1]["site_code"] == "A1"


async def test_auto_upgrade_skips_needs_value(rt: Any, env: Any) -> None:
    c, v, b = env
    r = await c.put("/api/settings", json={"templates_auto_upgrade": True})
    assert r.status_code == 200
    v.install("v2_adds", _add_params(NEEDS))
    assert await svc.auto_upgrade(rt) == 0
    v.install("v2_adds", _add_params(WITH_DEFAULT))  # a param with a default only adds
    assert await svc.auto_upgrade(rt) == 1
    listed = (await c.get(f"/api/devices/{b['device_id']}/bindings")).json()["items"][0]
    assert listed["template_version"] == 2 and listed["params"]["retries"] == 2


async def test_removed_and_changed_params(env: Any) -> None:
    c, v, b = env

    def edit(data: dict[str, Any]) -> None:
        port = next(p for p in data["params"] if p["key"] == "port")
        port["max"], port["default"] = 1000, 80  # the bound port (> 1000) no longer fits
        data["params"] = [p for p in data["params"] if p["key"] != "service_prefix_excluded"]
        for s in data.get("instance_sets") or []:
            s.pop("exclude", None)

    v.install("v2_adds", edit)
    p = (await c.get(f"/api/bindings/{b['id']}/upgrade")).json()
    assert p["params_removed"] == [{"key": "service_prefix_excluded", "value": "test_"}]
    (ch,) = p["params_changed"]
    assert ch["key"] == "port" and "no longer valid" in ch["change"]
    assert p["only_adds"] is False
    url = f"/api/bindings/{b['id']}/upgrade"
    r = await c.post(url, json={"to_version": 2, "digest": p["digest"]})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "params", "port"]


async def test_query_grant_override(env: Any, appliance: Appliance) -> None:
    c, v, b = env
    own = {
        "en": "Give the monitoring user the Viewer role",
        "he": "יש לתת למשתמש הניטור תפקיד צופה",
    }

    def edit(data: dict[str, Any]) -> None:
        for q in data["queries"]:
            if q["id"] == "services":
                q["grant"] = own

    v.install("v1", edit)
    appliance.deny("/api/v2/services")
    try:
        p = (
            await c.post(
                f"/api/devices/{(await make_device(c))['id']}/bindings",
                json={
                    "template_id": TID,
                    "params": {"port": appliance.port, "service_prefix_excluded": "x"},
                    "dry_run": True,
                },
            )
        ).json()
    finally:
        appliance.deny()
    q = {x["id"]: x for x in p["queries"]}
    assert q["services"]["status"] == "denied"
    assert q["services"]["right_to_grant"] == own
    assert q["health"]["right_to_grant"] is None


async def test_paused_binding_sensors_unknown(rt: Any, env: Any) -> None:
    c, _v, b = env
    await _x(
        rt,
        "UPDATE sensors SET status = 'up', status_message = '' WHERE config->>'binding_id' = :b",
        b=str(b["id"]),
    )
    sensors = await _q(
        rt, "SELECT id FROM sensors WHERE config->>'binding_id' = :b ORDER BY id", b=str(b["id"])
    )
    solo = sensors[0]["id"]
    r = await c.patch(f"/api/sensors/{solo}", json={"enabled": False})
    assert r.status_code in (200, 204), r.text
    r = await c.patch(f"/api/bindings/{b['id']}", json={"state": "paused"})
    assert r.status_code == 200, r.text
    rows = await _q(
        rt,
        "SELECT id, status, status_message, enabled FROM sensors "
        "WHERE config->>'binding_id' = :b ORDER BY id",
        b=str(b["id"]),
    )
    others = [x for x in rows if x["id"] != solo]
    assert others and all(
        (x["status"], x["status_message"], x["enabled"])
        == ("unknown", "Template binding paused", True)
        for x in others
    )
    assert next(x for x in rows if x["id"] == solo)["status"] == "paused"  # left alone
    ev = await _q(rt, "SELECT count(*) AS n FROM alert_state")
    assert ev[0]["n"] == 0  # unknown never alerts
    r = await c.patch(f"/api/bindings/{b['id']}", json={"state": "active"})
    assert r.status_code == 200
    rows = await _q(
        rt,
        "SELECT enabled FROM sensors WHERE config->>'binding_id' = :b AND id <> :s",
        b=str(b["id"]),
        s=solo,
    )
    assert all(x["enabled"] for x in rows)  # resuming: never paused, collected again


async def test_collector_marks_paused_binding(rt: Any, env: Any) -> None:
    from netmon.infra.collector.runtime import InfraCollector

    c, _v, b = env
    await _x(rt, "UPDATE template_bindings SET state = 'paused' WHERE id = :b", b=b["id"])
    await _x(
        rt, "UPDATE sensors SET status = 'down' WHERE config->>'binding_id' = :b", b=str(b["id"])
    )
    coll = InfraCollector(rt)
    await coll.reload()
    assert not [u for u in coll.plan.units.values() if u.binding_id == b["id"]]
    rows = await _q(
        rt,
        "SELECT status, status_message FROM sensors WHERE config->>'binding_id' = :b",
        b=str(b["id"]),
    )
    assert rows and all(
        (x["status"], x["status_message"]) == ("unknown", "Template binding paused") for x in rows
    )


async def test_collection_status_sensor_follows_paused_bindings(rt: Any, env: Any) -> None:
    """Coordinator reading (until the architect writes it): when every binding using a
    collection source on the device is paused, its collection-status sensor reads unknown
    "Template binding paused" too; while one is active it reports that one's collections only
    (left alone here)."""
    from netmon.infra.collector.runtime import InfraCollector

    _c, _v, b = env
    stale = "Some queries failed: services"
    status_sql = (
        "SELECT status, status_message FROM sensors WHERE config->>'query' = 'collector.status'"
    )
    await _x(
        rt,
        "UPDATE sensors SET status = 'up', status_message = :m "
        "WHERE config->>'query' = 'collector.status'",
        m=stale,
    )
    # a second, active binding of the same source on the device (another instance)
    cols = [
        r["column_name"]
        for r in await _q(
            rt,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'template_bindings' AND column_name NOT IN ('id', 'instance_key')",
        )
    ]
    col_list = ", ".join(cols)
    await _x(
        rt,
        f"INSERT INTO template_bindings ({col_list}, instance_key) "
        f"SELECT {col_list}, 'second' FROM template_bindings WHERE id = :b",
        b=b["id"],
    )
    await _x(rt, "UPDATE template_bindings SET state = 'paused' WHERE id = :b", b=b["id"])
    coll = InfraCollector(rt)
    await coll.reload()
    [st] = await _q(rt, status_sql)
    assert (st["status"], st["status_message"]) == ("up", stale)  # one binding still active
    # every binding of the source paused -> the status sensor reads unknown with the reason
    await _x(
        rt, "UPDATE template_bindings SET state = 'paused' WHERE device_id = :d", d=b["device_id"]
    )
    await coll.reload()
    [st] = await _q(rt, status_sql)
    assert (st["status"], st["status_message"]) == ("unknown", "Template binding paused")
    ev = await _q(rt, "SELECT count(*) AS n FROM alert_state")
    assert ev[0]["n"] == 0  # unknown never alerts


async def test_last_area_off_marks_binding_sensors_feature_off(rt: Any, env: Any) -> None:
    """QA D1: when the last infra area goes OFF the collector marks the binding's sensors
    unknown "Feature off: <feature>" before stopping (no stale up / warning, no open alert)."""
    from netmon.infra.collector.runtime import InfraCollector

    _c, _v, b = env
    await _x(
        rt,
        "UPDATE sensors SET status = 'warning', status_message = 'stale' "
        "WHERE config->>'binding_id' = :b OR config->>'query' = 'collector.status'",
        b=str(b["id"]),
    )
    coll = InfraCollector(rt)
    await coll.begin()
    rt.features.values.pop("infra_applications", None)  # the last area goes OFF
    await coll.feature_changed("infra_applications", False)
    assert not coll.running
    rows = await _q(
        rt,
        "SELECT status, status_message FROM sensors "
        "WHERE config->>'binding_id' = :b OR config->>'query' = 'collector.status'",
        b=str(b["id"]),
    )
    assert len(rows) > 1 and all(
        (x["status"], x["status_message"]) == ("unknown", "Feature off: infra_applications")
        for x in rows
    ), rows
    rt.features.values["infra_applications"] = True  # the fixture's teardown expects it


async def test_sync_now_collects_fresh(rt: Any, env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """QA D3: "sync now" drops the collector's cached results of the binding (kept up to
    interval / 2), so the forced sync runs on freshly collected rows."""
    from netmon.infra.collector.interface import QueryResult
    from netmon.infra.collector.runtime import InfraCollector

    c, _v, b = env
    coll = InfraCollector(rt)
    monkeypatch.setattr(rt, "infra_collector", coll)
    cached = QueryResult("services", b["id"], "ok", rows=[{"name": "gone"}])
    other = QueryResult("services", b["id"] + 1000, "ok", rows=[])
    coll.cache.put((b["device_id"], "http", b["id"], "services"), cached, 600)
    coll.cache.put((b["device_id"], "http", b["id"] + 1000, "services"), other, 600)
    r = await c.post(f"/api/bindings/{b['id']}/sync")
    assert r.status_code == 202, r.text
    assert coll.cache.get((b["device_id"], "http", b["id"], "services")) is None
    assert coll.cache.get((b["device_id"], "http", b["id"] + 1000, "services")) is not None


STATUS_SQL = (
    "SELECT status, status_message FROM sensors WHERE config->>'query' = 'collector.status'"
)


async def _second_binding(rt: Any, b: dict[str, Any], feature: str | None = None) -> int:
    """A second binding of the same template and source on the device (another instance),
    optionally of another feature (its snapshot's `requires.feature`)."""
    cols = [
        r["column_name"]
        for r in await _q(
            rt,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'template_bindings' AND column_name NOT IN ('id', 'instance_key')",
        )
    ]
    col_list = ", ".join(cols)
    await _x(
        rt,
        f"INSERT INTO template_bindings ({col_list}, instance_key) "
        f"SELECT {col_list}, 'second' FROM template_bindings WHERE id = :b",
        b=b["id"],
    )
    [row] = await _q(rt, "SELECT id FROM template_bindings WHERE instance_key = 'second'")
    if feature is not None:
        await _x(
            rt,
            "UPDATE template_bindings SET resolved = jsonb_set(resolved, "
            "'{template,requires,feature}', to_jsonb(CAST(:f AS text))) WHERE id = :b",
            f=feature,
            b=row["id"],
        )
    return int(row["id"])


async def _stale_status(rt: Any) -> None:
    await _x(
        rt,
        "UPDATE sensors SET status = 'up', status_message = 'stale' "
        "WHERE config->>'query' = 'collector.status'",
    )


async def test_status_sensor_names_every_feature_off(rt: Any, env: Any) -> None:
    """IT-X23: two bindings of one source with different features, both OFF while a third
    area is ON -> one message naming both (sorted, ", "); no alert."""
    from netmon.infra.collector.runtime import InfraCollector

    _c, _v, b = env
    await _second_binding(rt, b, "infra_servers")
    await _stale_status(rt)
    rt.features.values.pop("infra_applications", None)
    rt.features.values["infra_storage"] = True
    try:
        coll = InfraCollector(rt)
        await coll.reload()
        [st] = await _q(rt, STATUS_SQL)
        assert (st["status"], st["status_message"]) == (
            "unknown",
            "Feature off: infra_applications, infra_servers",
        )
        assert (await _q(rt, "SELECT count(*) AS n FROM alert_state"))[0]["n"] == 0
    finally:
        rt.features.values.pop("infra_storage", None)
        rt.features.values["infra_applications"] = True


async def test_status_sensor_feature_off_versus_paused(rt: Any, env: Any) -> None:
    """IT-X23: an active binding whose feature is OFF + a paused binding -> "Feature off" when
    the paused one's feature is OFF too (no binding of the source has its feature ON), and
    "Template binding paused" when the paused one's feature is ON; resuming -> the real status
    at the next collection."""
    from netmon.infra.collector.runtime import InfraCollector

    _c, _v, b = env
    second = await _second_binding(rt, b, "infra_servers")  # active, feature OFF
    await _x(rt, "UPDATE template_bindings SET state = 'paused' WHERE id = :b", b=b["id"])
    rt.features.values.pop("infra_applications", None)
    rt.features.values["infra_storage"] = True  # another area ON
    try:
        await _stale_status(rt)
        coll = InfraCollector(rt)
        await coll.reload()
        [st] = await _q(rt, STATUS_SQL)
        assert (st["status"], st["status_message"]) == (
            "unknown",
            "Feature off: infra_applications, infra_servers",
        )
        # the paused binding's feature ON: features are ON, nothing active -> paused
        rt.features.values["infra_applications"] = True
        await coll.reload()
        [st] = await _q(rt, STATUS_SQL)
        assert (st["status"], st["status_message"]) == ("unknown", "Template binding paused")
        # resume: the next collection reports the real outcome
        await _x(rt, "UPDATE template_bindings SET state = 'active' WHERE id = :b", b=b["id"])
        coll.running = True
        coll.writer.start()
        try:
            await coll.reload()
            await coll.run_due(coll.clock() + 60)  # IT-X27: within the spread window
            await coll.writer.flush()
            await rt.drain()
        finally:
            await coll.end()
        [st] = await _q(rt, STATUS_SQL)
        assert st["status_message"] not in ("Template binding paused", "stale"), st
        assert st["status"] in ("up", "warning", "down"), st
        assert second  # the feature-off binding stays as it is
    finally:
        rt.features.values.pop("infra_storage", None)
        rt.features.values["infra_applications"] = True


async def test_status_sensor_reports_detached_collections(rt: Any, env: Any) -> None:
    """IT-X23: every binding of the source paused, but detached sensors of that source are
    collected -> the status sensor keeps reporting (not unknown)."""
    from netmon.infra.collector.runtime import InfraCollector

    c, _v, b = env
    second = await _second_binding(rt, b)
    await _x(rt, "UPDATE template_bindings SET state = 'paused' WHERE id = :b", b=second)
    r = await c.delete(f"/api/bindings/{b['id']}", params={"sensors": "keep"})
    assert r.status_code == 204, r.text
    detached = await _q(rt, "SELECT count(*) AS n FROM sensors WHERE config ? 'detached_snapshot'")
    assert detached[0]["n"] > 0
    await _stale_status(rt)
    coll = InfraCollector(rt)
    await coll.reload()
    [st] = await _q(rt, STATUS_SQL)
    assert (st["status"], st["status_message"]) == ("up", "stale")  # left to the collections


async def _q(rt: Any, sql: str, **p: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        return [dict(r._mapping) for r in await session.execute(text(sql), p)]  # noqa: SLF001


async def _x(rt: Any, sql: str, **p: Any) -> None:
    async with rt.sessionmaker() as session:
        await session.execute(text(sql), p)
        await session.commit()
