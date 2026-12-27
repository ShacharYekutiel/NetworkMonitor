"""[1.11 stage C, D3/H3] Optional removal of gone objects (`keep_days`, opt-in per rule), with a
controllable clock (`netmon.links.discovery.retention.now`), never wall time:

- `keep_days` 0 stays the default (keep forever); N is 1 .. the setting `discovery_keep_days_max`
  (a new key of `GET /api/settings` and of the discovery settings group); out of range: `422`
  with `message_l10n` en / he; the PATCH removes nothing by itself;
- a gone object past N days, confirmed gone by the sync, is removed with our sensor (one
  sensor-delete path, audited, history kept), exactly one event per sync (en / he), for the
  three kinds; `due_for_removal` in the counts and the preview; a rule OFF removes nothing;
  the user's "never" choice (`ignored` / `off`) is kept; a removed object that comes back is new;
- the 0050 downgrade counts a 1.10-copied rule with `keep_days` > 0 as 1.11-only data."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
import pytest
from sqlalchemy import text

from netmon.infra import event_texts
from netmon.links.discovery import retention
from netmon.models import DeviceTemplateSync
from tests import test_discovery_rules_api as _api
from tests import test_infra_sets_sync_now as _ss
from tests import test_links_migration as _lm
from tests.conftest import _plain, make_device, migration_head, requires_db
from tests.test_discovery_rules_api import ETH, UP, _if_device, _if_rule, _ifs
from tests.test_infra_sets_sync_now import _q, _run, _volumes
from tests.test_template_sync import COL, TID, _psus

pytestmark = requires_db

# fixtures of the neighbouring tests (snmpsim boxes, templates, the HTTP appliance, a collector)
if_template, ifbox, psu_template, psubox = (
    _api.if_template, _api.ifbox, _api.psu_template, _api.psubox,
)  # fmt: skip
appliance, sets_template, coll = _ss.appliance, _ss.sets_template, _ss.coll
ddb = _lm.db


@pytest.fixture
def audit_on(rt: Any) -> Iterator[None]:
    before = rt.features.values.get("audit")
    rt.features.values["audit"] = True
    yield
    rt.features.values["audit"] = before


@pytest.fixture
async def no_background_sync(rt: Any) -> AsyncIterator[None]:
    """The runtime's sync loop (a tick every `TICK_S`) is paused: the clock below is in the past,
    so for the loop's wall-clock `due` query every pair synced here is due at once, and a tick
    landing between two steps of a test (more likely on a loaded host, where a test outlasts
    `TICK_S`) synced the pair first: the step's own sync then saw nothing to pause or remove.
    The tests run the syncs themselves (`run`, `rt.template_sync.tick()`)."""
    await rt.template_sync.stop()
    yield
    await rt.template_sync.start({})


@pytest.fixture
def clock(
    audit_on: None, no_background_sync: None, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[datetime]]:
    t = [datetime(2026, 12, 1, 12, 0, tzinfo=UTC)]
    monkeypatch.setattr(retention, "now", lambda: t[0])
    yield t


async def _sync_events(rt: Any, device_id: int) -> list[str]:
    rows = await _q(
        rt, "SELECT message FROM events WHERE device_id = :d AND kind = 'infra_sync' ORDER BY id",
        d=device_id,
    )  # fmt: skip
    return [r["message"] for r in rows]


async def _removal_events(rt: Any, device_id: int) -> list[str]:
    return [m for m in await _sync_events(rt, device_id) if ": removed after " in m]


async def _audit(rt: Any, action: str, **where: Any) -> list[dict[str, Any]]:
    cond = "".join(f" AND {k} = :{k}" for k in where)
    return await _q(
        rt, f"SELECT * FROM audit_log WHERE action = :a{cond} ORDER BY id",  # noqa: S608
        a=action, **where,
    )  # fmt: skip


# ---------------------------------------------------------------- pure / texts
def test_removable_and_event_texts() -> None:
    at = datetime(2026, 12, 10, tzinfo=UTC)

    class Obj:
        def __init__(self, present: bool, since: Any, monitor: str = "auto") -> None:
            self.present, self.missing_since, self.monitor = present, since, monitor

    old = at - timedelta(days=3, seconds=1)
    assert retention.removable(Obj(False, old), 3, at)
    assert not retention.removable(Obj(False, old), 0, at)  # keep forever
    assert not retention.removable(Obj(False, at - timedelta(days=2)), 3, at)
    assert not retention.removable(Obj(True, old), 3, at)
    assert not retention.removable(Obj(False, None), 3, at)
    assert not retention.removable(Obj(False, old, "ignored"), 3, at)
    assert not retention.removable(Obj(False, old, "off"), 3, at)
    for kind, name in (("snmp_table", "PSU"), ("snmp_interfaces", "IF"), ("instance_set", "V")):
        en = retention.message(kind, name, "dev 1", 4, 30, 3)
        l10n = event_texts.message_l10n("infra_sync", en)
        assert l10n is not None and l10n["en"] == en, en
        assert "30" in l10n["he"] and "dev 1" in l10n["he"] and "הוסרו" in l10n["he"]
    # the 1.10 texts are not mistaken for it
    assert event_texts.message_l10n("infra_sync", "Template X on d: 1 added") is None


# ---------------------------------------------------------------- the setting, the PATCH
async def test_setting_and_patch_validation(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, if_template: Any, ifbox: Any,
    clock: list[datetime],
) -> None:  # fmt: skip
    s = (await admin.get("/api/settings")).json()
    assert s["discovery_keep_days_max"] == 365
    g = (await admin.get("/api/settings/discovery-rules")).json()["items"]
    item = next(i for i in g if i["key"] == "discovery_keep_days_max")
    assert (item["default"], item["min"], item["max"], item["value"]) == (365, 1, 3650, 365)
    assert item["applies_to"] == ["snmp_table", "snmp_interfaces", "instance_set"]
    assert item["reason"]
    for bad in (0, 3651, True, "30"):
        r = await admin.put("/api/settings", json={"discovery_keep_days_max": bad})
        assert r.status_code == 422, (bad, r.text)
    await ifbox.serve([(1, "eth1", ETH, UP)])
    dev = await _if_device(admin, ifbox, "kd-validate")
    rid = await _if_rule(admin, dev)
    url = f"/api/discovery-rules/{rid}"
    assert (await viewer.get(url)).json()["keep_days"] == 0  # the default: keep forever
    for bad in (-1, 366, True, "3", 1.5):
        r = await admin.patch(url, json={"keep_days": bad})
        assert r.status_code == 422, (bad, r.text)
        assert r.json()["error"]["code"] == "validation_error"
    r = await admin.patch(url, json={"keep_days": 366})
    det = r.json()["error"]["details"][0]
    assert det["loc"] == ["body", "keep_days"] and (det["min"], det["max"]) == (0, 365)
    assert set(det["message_l10n"]) == {"en", "he"} and "365" in det["message_l10n"]["he"]
    assert det["setting"] == "discovery_keep_days_max"
    r = await admin.patch(url, json={"keep_days": None})
    assert r.status_code == 422
    assert (await viewer.patch(url, json={"keep_days": 3})).status_code == 403
    # the bound is the setting
    r = await admin.put("/api/settings", json={"discovery_keep_days_max": 30})
    assert r.status_code == 200, r.text
    r = await admin.patch(url, json={"keep_days": 31})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["max"] == 30
    r = await admin.patch(url, json={"keep_days": 30})
    assert r.status_code == 200, r.text
    assert r.json()["rule"]["keep_days"] == 30 and r.json()["result"] is None
    [a] = [a for a in await _audit(rt, "discovery_rule.update", entity_id=rid)
           if "keep_days" in a["changes"]]  # fmt: skip
    assert a["changes"]["keep_days"] == [0, 30]
    # lowering the setting keeps the rules' values (it bounds the next PATCH)
    r = await admin.put("/api/settings", json={"discovery_keep_days_max": 10})
    assert r.status_code == 200
    assert (await viewer.get(url)).json()["keep_days"] == 30
    r = await admin.patch(url, json={"keep_days": 0})
    assert r.status_code == 200 and r.json()["rule"]["keep_days"] == 0
    await admin.put("/api/settings", json={"discovery_keep_days_max": 365})


# ---------------------------------------------------------------- interfaces
async def test_interfaces_removed_after_keep_days(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, if_template: Any, ifbox: Any,
    clock: list[datetime],
) -> None:  # fmt: skip
    await ifbox.serve([(1, "eth1", ETH, UP), (2, "eth2", ETH, UP), (3, "eth3", ETH, UP)])
    dev = await _if_device(admin, ifbox, "kd-if")
    s1 = (await _ifs(rt, dev["id"]))[1]
    rid = await _if_rule(admin, dev)  # the baseline at T0
    url = f"/api/discovery-rules/{rid}"
    r = await admin.patch(url, json={"keep_days": 2})
    assert r.status_code == 200 and r.json()["rule"]["counts"]["due_for_removal"] == 0
    # eth2: the user's "never" choice
    objs = (await viewer.get(f"{url}/objects?q=eth2")).json()["items"]
    r = await admin.post(f"{url}/objects/{objs[0]['id']}/monitor", json={"monitor": "ignored"})
    assert r.status_code == 200, r.text
    async with rt.sessionmaker() as s:  # history of eth1's sensor
        await s.execute(
            text("INSERT INTO measurements (time, sensor_id, channel, value) VALUES "
                 "(now(), :i, 'in_bps', 1.0)"), {"i": s1.id},
        )  # fmt: skip
        await s.commit()
    # eth1 and eth2 gone at T0: paused and kept (nothing removed: just gone)
    await ifbox.serve([(3, "eth3", ETH, UP)])
    out = (await admin.post(f"{url}/run")).json()
    assert [m["sensor_id"] for m in out["missing"]] == [s1.id] and out["removed"] == []
    # a day later: still kept
    clock[0] += timedelta(days=1)
    out = (await admin.post(f"{url}/run")).json()
    assert out["removed"] == [] and (await _ifs(rt, dev["id"]))[1].id == s1.id
    # three days later: due (eth2 is ignored: not due); the preview says it
    clock[0] += timedelta(days=2)
    rule = (await viewer.get(url)).json()
    assert rule["counts"]["gone"] == 2 and rule["counts"]["due_for_removal"] == 1
    pv = (await admin.post(f"{url}/preview")).json()
    assert pv["due_for_removal"] == 1
    # a larger N: not due; back to 2: due, and the PATCH removed nothing
    r = await admin.patch(url, json={"keep_days": 30})
    assert r.json()["rule"]["counts"]["due_for_removal"] == 0
    r = await admin.patch(url, json={"keep_days": 2})
    assert r.json()["rule"]["counts"]["due_for_removal"] == 1
    assert 1 in await _ifs(rt, dev["id"])
    # turned OFF: nothing removed, nothing due
    r = await admin.patch(url, json={"auto_add": "off"})
    assert r.json()["rule"]["counts"]["due_for_removal"] == 0
    assert await rt.template_sync.tick() == 0
    assert 1 in await _ifs(rt, dev["id"]) and await _removal_events(rt, dev["id"]) == []
    # ON again: its first sync removes eth1 (object and sensor), keeps the ignored eth2
    r = await admin.patch(url, json={"auto_add": "rules"})
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    assert res["removed"] == [
        {"key": ["snmp_interface", 1], "name": "eth1", "sensor_id": s1.id}
    ]  # fmt: skip
    assert r.json()["rule"]["last_result"]["removed"] == 1
    assert 1 not in await _ifs(rt, dev["id"])
    objs = (await viewer.get(f"{url}/objects")).json()["items"]
    assert sorted((o["label"], o["present"], o["monitor"]) for o in objs) == [
        ("eth2", False, "ignored"), ("eth3", True, "auto"),
    ]  # fmt: skip
    assert r.json()["rule"]["counts"]["due_for_removal"] == 0
    # exactly one event (en, read back in he), the audits, the history kept
    [ev] = await _removal_events(rt, dev["id"])
    assert ev == retention.message("snmp_interfaces", "QA interfaces", "kd-if", 1, 2, 1)
    assert "הוסרו" in event_texts.message_l10n("infra_sync", ev)["he"]
    [d] = await _audit(rt, "sensor.delete", entity_id=s1.id)
    assert (d["actor_type"], d["reason"]) == ("system", "discovery_keep_days")
    sync = [a for a in await _audit(rt, "discovery_rule.sync", entity_id=rid)
            if "removed" in a["changes"]]  # fmt: skip
    assert len(sync) == 1 and sync[0]["changes"]["removed"][1] == [f"eth1 (#{s1.id})"]
    kept = await _q(rt, "SELECT count(*) AS n FROM measurements WHERE sensor_id = :i", i=s1.id)
    assert kept[0]["n"] == 1
    # the next sync removes nothing more (one event per removal)
    out = (await admin.post(f"{url}/run")).json()
    assert out["removed"] == [] and len(await _removal_events(rt, dev["id"])) == 1
    # eth1 back: a new object, a new sensor (the rule's auto-add, as any new interface)
    await ifbox.serve([(1, "eth1", ETH, UP), (3, "eth3", ETH, UP)])
    out = (await admin.post(f"{url}/run")).json()
    assert [a["name"] for a in out["added"]] == ["eth1"]
    assert (await _ifs(rt, dev["id"]))[1].id != s1.id
    # a failed read removes nothing
    clock[0] += timedelta(days=10)
    ifbox.stop()
    out = (await admin.post(f"{url}/run")).json()
    assert out["error"] == "no_answer" and out["removed"] == []


# ---------------------------------------------------------------- tables (ש5)
async def test_table_rows_removed_after_keep_days(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, psu_template: Any,
    psubox: Any, clock: list[datetime],
) -> None:  # fmt: skip
    await psubox.serve([1, 2, 3])
    # a failed walk removes nothing (by design): retries keep a slow agent from failing it
    creds = {"port": psubox.port, "timeout_s": 2, "retries": 2}
    dev = await make_device(admin, name="kd-psu", host=psubox.ip, snmp_credentials=creds)
    r = await admin.post(f"/api/devices/{dev['id']}/apply-template", json={"template_id": TID})
    assert r.status_code == 200, r.text
    r = await admin.put(f"/api/devices/{dev['id']}/template-sync/{TID}", json={"enabled": True})
    assert r.status_code == 200, r.text
    (rule,) = (await viewer.get(f"/api/devices/{dev['id']}/discovery-rules")).json()["rules"]
    url = f"/api/discovery-rules/{rule['rule_id']}"
    psus = await _psus(rt, dev["id"])
    r = await admin.patch(url, json={"keep_days": 1})
    assert r.status_code == 200 and r.json()["rule"]["keep_days"] == 1
    objs = (await viewer.get(f"{url}/objects?q=PSU 3")).json()["items"]
    r = await admin.post(f"{url}/objects/{objs[0]['id']}/monitor", json={"monitor": "ignored"})
    assert r.status_code == 200, r.text
    # PSU 2 and PSU 3 gone at T0: paused, kept
    await psubox.serve([1])
    out = (await admin.post(f"{url}/run")).json()
    assert sorted(m["sensor_id"] for m in out["missing"]) == sorted(
        [psus["PSU 2"].id, psus["PSU 3"].id]
    )
    assert out["removed"] == []
    clock[0] += timedelta(days=2)
    assert (await viewer.get(url)).json()["counts"]["due_for_removal"] == 1
    pv = (await admin.post(f"{url}/preview")).json()
    assert pv["due_for_removal"] == 1
    # the 1.10 preview and the 1.10 row are as in 1.10 (no new key in the 1.10 answer)
    pv110 = (await admin.post(f"/api/devices/{dev['id']}/template-sync/{TID}/preview")).json()
    assert "due_for_removal" not in pv110
    out = (await admin.post(f"{url}/run")).json()
    key2 = ["row", COL, None, "PSU 2"]  # [1.10.0] a row is keyed by its unique label
    assert out["removed"] == [{"key": key2, "name": "PSU 2", "sensor_id": psus["PSU 2"].id}]
    now_psus = await _psus(rt, dev["id"])
    assert "PSU 2" not in now_psus and "PSU 3" in now_psus  # the ignored row is kept
    async with rt.sessionmaker() as s:
        row = await s.get(DeviceTemplateSync, (dev["id"], TID))
        assert row is not None
        assert key2 not in row.known and ["row", COL, None, "PSU 3"] in row.ignored
        assert row.known[0] == ["#row-keys", 1]
        assert row.last_result["removed"] == 1
    [ev] = await _removal_events(rt, dev["id"])
    assert ev == retention.message("snmp_table", "QA power supplies", "kd-psu", 1, 1, 1)
    [a] = [a for a in await _audit(rt, "device.template_sync", device_id=dev["id"])
           if "removed" in a["changes"]]  # fmt: skip
    assert a["changes"]["removed"][1] == [f"PSU 2 (#{psus['PSU 2'].id})"]
    # PSU 2 back: a new row, a new sensor; the ignored PSU 3 resumed (as in 1.10)
    await psubox.serve([1, 2, 3])
    out = (await admin.post(f"{url}/run")).json()
    assert [a["name"] for a in out["added"]] == ["PSU 2"]
    assert [b["sensor_id"] for b in out["back"]] == [psus["PSU 3"].id]
    assert (await _psus(rt, dev["id"]))["PSU 2"].id != psus["PSU 2"].id


# ---------------------------------------------------------------- instance sets
async def test_instance_sets_removed_after_keep_days(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, appliance: Any, coll: Any,
    clock: list[datetime],
) -> None:  # fmt: skip
    appliance.reset()
    d = await make_device(admin, name="kd-sets", host="127.0.0.1")
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": "qa_sets", "params": {"port": appliance.port}},
    )
    assert r.status_code == 201, r.text
    b = r.json()
    await _run(coll, rt)
    vols = await _volumes(rt)
    listed = (await viewer.get(f"/api/devices/{d['id']}/discovery-rules")).json()["rules"]
    rules = {x["item_key"]: x for x in listed}
    rid = rules["volumes"]["rule_id"]
    url = f"/api/discovery-rules/{rid}"
    gone, off = [k for k, x in vols.items() if x["sensor_id"] is not None][:2]
    objs = {o["key"]: o for o in (await viewer.get(f"{url}/objects")).json()["items"]}
    r = await admin.post(f"{url}/objects/{objs[off]['id']}/monitor", json={"monitor": "off"})
    assert r.status_code == 200, r.text
    appliance.volumes(remove=gone)
    appliance.volumes(remove=off)
    assert (await admin.post(f"{url}/run")).status_code == 202
    await _run(coll, rt)
    v2 = await _volumes(rt)
    assert v2[gone]["present"] is False and v2[off]["present"] is False
    # opt in: the rule's own field (the 1.10 set has no such field and is unchanged)
    r = await admin.patch(url, json={"keep_days": 1})
    assert r.status_code == 200 and r.json()["rule"]["keep_days"] == 1
    st = next(s for s in (await viewer.get(f"/api/bindings/{b['id']}/sets")).json()["items"]
              if s["set_key"] == "volumes")  # fmt: skip
    assert "keep_days" not in st
    assert r.json()["rule"]["counts"]["due_for_removal"] == 0  # gone only now
    assert await retention.tick_sets(rt) == 0
    clock[0] = datetime.now(UTC) + timedelta(days=2)
    assert (await viewer.get(url)).json()["counts"]["due_for_removal"] == 1  # `off` is kept
    # [1.11 stage D] no area toggle any more: a paused link (here one the upgrade held,
    # `area_switch_removed`) removes nothing; auto-add OFF: nothing either
    async with rt.sessionmaker() as s:
        await s.execute(text("UPDATE template_bindings SET state = 'paused' WHERE id = :b"),
                        {"b": b["id"]})  # fmt: skip
        await s.execute(
            text("INSERT INTO upgrade_records (kind, ref_id, reason) "
                 "VALUES ('binding', :b, 'area_switch_removed')"),
            {"b": b["id"]},
        )  # fmt: skip
        await s.commit()
    assert await retention.tick_sets(rt) == 0
    assert gone in await _volumes(rt)
    r = await admin.patch(f"/api/bindings/{b['id']}", json={"state": "active"})  # ends the hold
    assert r.status_code == 200, r.text
    assert r.json()["paused_reason"] is None
    r = await admin.patch(url, json={"auto_add": "off"})
    assert r.status_code == 200, r.text
    assert r.json()["rule"]["counts"]["due_for_removal"] == 0
    assert await retention.tick_sets(rt) == 0
    assert gone in await _volumes(rt)
    r = await admin.patch(url, json={"auto_add": "rules"})
    assert r.status_code == 200, r.text
    # the runner's tick removes the gone instance and its sensor; the `off` one stays
    assert await rt.template_sync.tick() == 1
    v3 = await _volumes(rt)
    assert gone not in v3 and off in v3
    assert not await _q(rt, "SELECT id FROM sensors WHERE id = :i", i=vols[gone]["sensor_id"])
    assert await _q(rt, "SELECT id FROM sensors WHERE id = :i", i=vols[off]["sensor_id"])
    objs = {o["key"] for o in (await viewer.get(f"{url}/objects")).json()["items"]}
    assert gone not in objs and off in objs  # the mirror follows the 1.10 row
    [ev] = await _removal_events(rt, d["id"])
    assert ev.startswith("Instance set ") and ": removed after 1 days gone: 1 " in ev
    assert event_texts.message_l10n("infra_sync", ev) is not None
    [dl] = await _audit(rt, "sensor.delete", entity_id=vols[gone]["sensor_id"])
    assert dl["reason"] == "discovery_keep_days"
    [a] = await _audit(rt, "discovery_rule.sync", entity_id=rid)
    assert a["actor_type"] == "system" and len(a["changes"]["removed"][1]) == 1
    assert (await viewer.get(url)).json()["counts"]["due_for_removal"] == 0
    assert await rt.template_sync.tick() == 0  # nothing more
    # the collector's set sync still works on the set (1.10 behaviour)
    await _run(coll, rt, advance=10_000.0)
    assert len(await _removal_events(rt, d["id"])) == 1


# ---------------------------------------------------------------- downgrade
@pytest.mark.parametrize("ddb", _lm.MODES, indirect=True)
async def test_downgrade_counts_keep_days_as_111_data(
    ddb: tuple[str, Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, engine, mode = ddb
    _rev, before_links = await _lm._to_before(engine, mode)  # noqa: SLF001
    c = await asyncpg.connect(_plain(url))
    try:
        await _lm._seed_110(c)  # noqa: SLF001
        await _lm._migrate(engine, "upgrade", migration_head())  # noqa: SLF001
        n = await c.execute("UPDATE discovery_rules SET keep_days = 3 WHERE kind = 'instance_set'")
        assert n.endswith(" 1"), n
        monkeypatch.delenv("NETMON_FORCE_DOWNGRADE", raising=False)
        with pytest.raises(Exception) as exc:  # noqa: PT011 - alembic wraps it
            await _lm._migrate(engine, "downgrade", before_links)  # noqa: SLF001
        assert "1 discovery rules with automatic removal of gone objects (keep_days)" in str(
            exc.value
        )
        monkeypatch.setenv("NETMON_FORCE_DOWNGRADE", "1")
        await _lm._migrate(engine, "downgrade", before_links)  # noqa: SLF001
        assert not await c.fetchval("SELECT to_regclass('discovery_rules')")
    finally:
        await c.close()
