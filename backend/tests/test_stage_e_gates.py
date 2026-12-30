"""[1.11 stage E] The collector switches (docs/design-1.11.md §13.4, owner question E-Q1): one
parent `server_collectors` with `hyperv`, `linux_ssh`, `redfish`, `ipmi` nested under it, all OFF.
OFF: the four templates are not listed, cannot be linked (409 naming the switch), the `ipmi`
credential kind is not listed and cannot be saved; an existing link collects nothing (unknown,
"… collector is off"). ON (parent and child): listed, linkable, the kind is saved and never
returned."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from netmon.infra import collectors
from netmon.services.features import COLLECTOR_FEATURES, FEATURE_PARENT, FeatureManager
from tests.conftest import default_group_id, make_device, requires_db

TEMPLATES = {
    "hyperv_host": "hyperv",
    "linux_server": "linux_ssh",
    "redfish_bmc": "redfish",
    "ipmi_bmc": "ipmi",
}


def test_nesting_needs_both_switches() -> None:
    fm = FeatureManager(SimpleNamespace())
    assert COLLECTOR_FEATURES == ("hyperv", "linux_ssh", "redfish", "ipmi")
    assert set(FEATURE_PARENT.values()) == {"server_collectors"}
    assert not any(fm.enabled(c) for c in COLLECTOR_FEATURES)  # OFF by default
    fm.values["hyperv"] = True
    assert not fm.enabled("hyperv")  # the parent is OFF
    fm.values["server_collectors"] = True
    assert fm.enabled("hyperv") and not fm.enabled("ipmi")
    rt = SimpleNamespace(features=fm)
    collectors.require(rt, {"requires": {"collector": "hyperv"}})
    with pytest.raises(Exception) as e:
        collectors.require(rt, {"requires": {"collector": "ipmi"}})
    assert e.value.details == [{"feature": "ipmi"}]  # type: ignore[attr-defined]
    fm.values["server_collectors"] = False
    with pytest.raises(Exception) as e:
        collectors.require(rt, {"requires": {"collector": "hyperv"}})
    assert e.value.details == [  # type: ignore[attr-defined]
        {"feature": "server_collectors"}, {"feature": "hyperv"},
    ]  # fmt: skip
    assert collectors.template_on(rt, {"requires": {"feature": "infra_servers"}})


def _set(rt: Any, on: bool, *names: str) -> None:
    for n in names:
        if on:
            rt.features.values[n] = True
        else:
            rt.features.values.pop(n, None)


@pytest.fixture
def switches(rt: Any) -> Any:
    yield lambda on, *names: _set(rt, on, *names)
    _set(rt, False, "server_collectors", *COLLECTOR_FEATURES)


@requires_db
async def test_off_hides_and_refuses(rt: Any, admin: httpx.AsyncClient, switches: Any) -> None:
    ids = {t["id"] for t in (await admin.get("/api/device-templates")).json()["items"]}
    assert not set(TEMPLATES) & ids
    d = await make_device(admin, name="stage-e-off")
    for tid, feature in TEMPLATES.items():
        assert (await admin.get(f"/api/device-templates/{tid}")).status_code == 404
        r = await admin.post(
            f"/api/devices/{d['id']}/bindings", json={"template_id": tid, "dry_run": True}
        )
        assert r.status_code == 409, (tid, r.text)
        err = r.json()["error"]
        assert err["code"] == "feature_disabled"
        assert err["details"] == [{"feature": "server_collectors"}, {"feature": feature}]
    gid = await default_group_id(admin)
    kinds = [
        i["kind"] for i in (await admin.get(f"/api/groups/{gid}/node-credentials")).json()["items"]
    ]
    assert "ipmi" not in kinds
    r = await admin.post(
        "/api/connection-profiles",
        json={"kind": "ipmi", "name": "bmc", "credentials": {"username": "u", "password": "p"}},
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    # the parent alone is not enough
    switches(True, "server_collectors")
    ids = {t["id"] for t in (await admin.get("/api/device-templates")).json()["items"]}
    assert not set(TEMPLATES) & ids


@requires_db
async def test_on_lists_links_and_keeps_the_ipmi_secret(
    rt: Any, admin: httpx.AsyncClient, switches: Any
) -> None:
    switches(True, "server_collectors", *COLLECTOR_FEATURES)
    ids = {t["id"] for t in (await admin.get("/api/device-templates")).json()["items"]}
    assert set(TEMPLATES) <= ids
    pw = "Ipmi-" + "x7Q2"
    r = await admin.post(
        "/api/connection-profiles",
        json={
            "kind": "ipmi",
            "name": "bmc-ro",
            "credentials": {"username": "monitor", "password": pw},
        },
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["credentials"] == {
        "username": "monitor", "password": None, "password_set": True, "port": 623,
        "cipher_suite": 17, "credentials_unreadable": False,
    }  # fmt: skip
    pid = body["id"]
    for bad, field in (({"cipher_suite": 0}, "cipher_suite"), ({"password": ""}, "password")):
        r = await admin.patch(f"/api/connection-profiles/{pid}", json={"credentials": bad})
        assert r.status_code == 422, r.text
        assert r.json()["error"]["details"][0]["loc"][-1] == field
    gid = await default_group_id(admin)
    kinds = [
        i["kind"] for i in (await admin.get(f"/api/groups/{gid}/node-credentials")).json()["items"]
    ]
    assert kinds[-1] == "ipmi"
    audit = (await admin.get("/api/audit", params={"entity_type": "connection_profile"})).json()
    assert pw not in json.dumps(audit)
    from sqlalchemy import text

    async with rt.sessionmaker() as s:
        row = (
            await s.execute(text("SELECT data FROM connection_profiles WHERE id = :i"), {"i": pid})
        ).first()
    assert pw not in json.dumps(row.data) and "password_enc" in json.dumps(row.data)
    assert (await admin.delete(f"/api/connection-profiles/{pid}")).status_code in (200, 204)


@requires_db
async def test_an_existing_link_reads_unknown_while_off(
    rt: Any, admin: httpx.AsyncClient, switches: Any
) -> None:
    """Linked while ON; switched OFF: the plan skips it and its sensors read unknown with the
    switch's message (nothing deleted); ON again: planned again."""
    switches(True, "server_collectors", "redfish")
    d = await make_device(admin, name="stage-e-bmc", host="192.0.2.10")
    r = await admin.patch(f"/api/devices/{d['id']}", json={"infra_kind": "bmc"})
    assert r.status_code == 200, r.text
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings", json={"template_id": "redfish_bmc", "dry_run": False}
    )
    assert r.status_code == 201, r.text
    bid = r.json()["binding"]["id"] if "binding" in r.json() else r.json()["id"]
    from sqlalchemy import text

    from netmon.infra.collector.runtime import InfraCollector

    coll = InfraCollector(rt)
    try:
        await coll.reload()
        assert any(
            u.device_id == d["id"] and u.source == "redfish" for u in coll.plan.units.values()
        )
        switches(False, "redfish")
        await coll.reload()
        assert not any(u.device_id == d["id"] for u in coll.plan.units.values())
        async with rt.sessionmaker() as s:
            rows = (
                await s.execute(
                    text(
                        "SELECT status, status_message FROM sensors WHERE device_id = :d "
                        "AND config->>'binding_id' = :b"
                    ),
                    {"d": d["id"], "b": str(bid)},
                )
            ).all()
        assert rows and all(r.status == "unknown" for r in rows)
        assert all(
            r.status_message == "Redfish collector is off (Settings › Features)" for r in rows
        )
        switches(True, "redfish")
        await coll.reload()
        assert any(
            u.device_id == d["id"] and u.source == "redfish" for u in coll.plan.units.values()
        )
    finally:
        await admin.delete(f"/api/bindings/{bid}?sensors=delete")
