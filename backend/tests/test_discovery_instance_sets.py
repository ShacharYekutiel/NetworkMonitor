"""[1.11 stage C] Instance sets as discovery rules, against the HTTP appliance simulator and the
`qa_sets` fixture template: the collector's set sync (unchanged) is seen through the rule API
exactly as through the 1.10 set routes (migration 0052's mirror), a gone instance is gone in both,
the rule API's writes go through the 1.10 routes, and the area toggle hides the rules as it hides
the sets (`409 feature_disabled`)."""

from __future__ import annotations

from typing import Any

import httpx

from tests import test_infra_sets_sync_now as _ss
from tests.conftest import make_device, requires_db
from tests.test_infra_sets_sync_now import _q, _run, _volumes

pytestmark = requires_db

# the fixtures of the 1.10 sync-now test (appliance simulator, qa_sets, a driven collector)
appliance = _ss.appliance
sets_template = _ss.sets_template
coll = _ss.coll


async def test_instance_sets_through_the_rule_api(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, appliance: Any, coll: Any
) -> None:
    appliance.reset()
    d = await make_device(admin, name="sets-rules", host="127.0.0.1")
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": "qa_sets", "params": {"port": appliance.port}},
    )
    assert r.status_code == 201, r.text
    b = r.json()
    await _run(coll, rt)
    vols = await _volumes(rt)
    assert len(vols) == 4
    url = f"/api/devices/{d['id']}/discovery-rules"
    v = (await viewer.get(url)).json()
    rules = {x["item_key"]: x for x in v["rules"]}
    sets = {
        s["set_key"]: s for s in (await viewer.get(f"/api/bindings/{b['id']}/sets")).json()["items"]
    }
    assert set(rules) == set(sets)
    rule, st = rules["volumes"], sets["volumes"]
    assert (rule["kind"], rule["legacy"], rule["set_id"], rule["link_id"]) == (
        "instance_set", "instance_set", st["id"], b["id"],
    )  # fmt: skip
    assert (rule["auto_add"], rule["max_objects"], rule["missing_policy"]) == (
        st["auto_add"], st["max_instances"], st["missing_policy"],
    )  # fmt: skip
    assert rule["counts"]["present"] == st["counts"]["present"] == 4
    assert v["available"] == []
    rid = rule["rule_id"]
    objs = (await viewer.get(f"/api/discovery-rules/{rid}/objects")).json()["items"]
    inst = (await viewer.get(f"/api/infra/sets/{st['id']}/instances")).json()["items"]
    assert sorted((o["key"], o["sensor_id"], o["monitor"]) for o in objs) == sorted(
        (i["key"], i["sensor_id"], i["monitor"]) for i in inst
    )
    # a monitored volume vanishes: "sync now" from the rule API; gone in both views
    gone = next(k for k, x in vols.items() if x["sensor_id"] is not None)
    appliance.volumes(remove=gone)
    r = await admin.post(f"/api/discovery-rules/{rid}/run")
    assert r.status_code == 202, r.text
    await _run(coll, rt)
    assert (await _volumes(rt))[gone]["present"] is False
    gone_objs = (await viewer.get(f"/api/discovery-rules/{rid}/objects?state=gone")).json()
    assert [o["key"] for o in gone_objs["items"]] == [gone]
    assert gone_objs["items"][0]["sensor_id"] == vols[gone]["sensor_id"]  # kept
    # a change from the rule API is the 1.10 PATCH (audited there), seen by the 1.10 route
    r = await admin.patch(f"/api/discovery-rules/{rid}", json={"missing_policy": "warning"})
    assert r.status_code == 200, r.text
    assert r.json()["rule"]["missing_policy"] == "warning"
    st2 = next(
        s
        for s in (await viewer.get(f"/api/bindings/{b['id']}/sets")).json()["items"]
        if s["set_key"] == "volumes"
    )
    assert st2["missing_policy"] == "warning"
    # keep_days: the rule's own field (bounded by discovery_keep_days_max), not the set's
    r = await admin.patch(f"/api/discovery-rules/{rid}", json={"keep_days": 366})
    assert r.status_code == 422
    r = await admin.patch(f"/api/discovery-rules/{rid}", json={"keep_days": 3})
    assert r.status_code == 200 and r.json()["rule"]["keep_days"] == 3
    assert r.json()["rule"]["missing_policy"] == "warning"  # the 1.10 fields are unchanged
    # monitor off from the rule API: the 1.10 instance endpoint's effect
    keep = next(k for k, x in vols.items() if x["sensor_id"] is not None and k != gone)
    obj = next(o for o in objs if o["key"] == keep)
    r = await admin.post(
        f"/api/discovery-rules/{rid}/objects/{obj['id']}/monitor", json={"monitor": "off"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["monitor"] == "off" and r.json()["sensor_enabled"] is False
    [i] = await _q(rt, "SELECT monitor FROM infra_instances WHERE key = :k", k=keep)
    assert i["monitor"] == "off"
    r = await admin.post(
        f"/api/discovery-rules/{rid}/objects/{obj['id']}/monitor", json={"monitor": "ignored"}
    )
    assert r.status_code == 422
    # the area OFF: hidden from the device list, 409 on the rule (as the 1.10 set routes)
    rt.features.values["infra_applications"] = False
    try:
        v = (await viewer.get(url)).json()
        assert v["rules"] == [] and v["hidden_rules"] == len(rules)
        r = await viewer.get(f"/api/discovery-rules/{rid}")
        assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    finally:
        rt.features.values["infra_applications"] = True
