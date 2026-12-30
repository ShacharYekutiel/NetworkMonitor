"""[1.11 stage B] "Add sensor" by device kind with candidates from the device (api.md §
[1.11 stage B] Add sensor by kind): the types that fit each kind, the discovery read with the
existing read-only SNMP readers (replaced here: no network), the instances a set's sync found,
creation through the existing `POST /api/sensors`, auth, toggles OFF, no secrets."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import asyncpg
import httpx
import pytest

from netmon.links import sensor_kinds as sk
from tests import test_infra_bindings as _ib
from tests.conftest import _plain, make_device, make_sensor, requires_db

appliance = _ib.appliance
templates = _ib.templates
infra = _ib.infra
SECRET = "sc-very-secret-community"


def test_fit_table() -> None:
    from netmon.links.kind import KINDS
    from netmon.poller.sensor_types import SENSOR_TYPES

    assert set(sk.FITS) == set(KINDS) - {"unknown"}
    for kind, types in sk.FITS.items():
        for t in types:
            assert t in SENSOR_TYPES and not SENSOR_TYPES[t].binding_only, (kind, t)
    avail = ["ping", "snmp_interface", "snmp_disk", "http"]
    assert sk.fitting("switch", avail) == ["ping", "snmp_interface", "http"]
    assert sk.fitting("server", avail) == avail
    assert sk.fitting("service", avail) == ["ping", "http"]
    assert sk.fitting("unknown", avail) == avail


async def _catalog(c: httpx.AsyncClient, device_id: int, **params: str) -> dict[str, Any]:
    r = await c.get(f"/api/devices/{device_id}/sensor-catalog", params=params)
    assert r.status_code == 200, r.text
    return r.json()


@requires_db
async def test_catalog_by_kind(admin: httpx.AsyncClient) -> None:
    d = await make_device(admin, name="sw-c", snmp_credentials={"version": "v2c",
                                                                 "community": SECRET})  # fmt: skip
    await admin.put(f"/api/devices/{d['id']}/kind", json={"kind": "switch"})
    cat = await _catalog(admin, d["id"])
    types = {t["type"]: t for t in cat["types"]}
    assert cat["kind"] == "switch" and cat["instance_sets"] == []  # every area OFF
    assert types["snmp_interface"]["discovery"] == "snmp_interfaces"
    assert "snmp_disk" not in types and "cloud_resource_state" not in types
    assert all(t["fits"] for t in cat["types"])
    assert not any(t in types for t in ("win_query", "vsphere", "exporter"))  # binding-only
    every = await _catalog(admin, d["id"], all="true")
    disk = next(t for t in every["types"] if t["type"] == "snmp_disk")
    assert disk["fits"] is False and disk["discovery"] == "snmp_storage"
    assert "cloud_resource_state" not in {t["type"] for t in every["types"]}  # feature OFF
    await make_sensor(admin, d["id"], "trap")
    trap = next(t for t in (await _catalog(admin, d["id"]))["types"] if t["type"] == "trap")
    assert trap["exists"] is True  # an event sensor: one per device
    await admin.put(f"/api/devices/{d['id']}/kind", json={"kind": "printer"})
    ptypes = {t["type"] for t in (await _catalog(admin, d["id"]))["types"]}
    assert "snmp_interface" not in ptypes and "snmp_custom" in ptypes
    assert SECRET not in str(every)


@requires_db
async def test_snmp_candidates_and_create(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import netmon.services.snmp_enum as enum
    from netmon.poller.snmp_client import SnmpError

    d = await make_device(admin, name="sw-d", snmp_credentials={"version": "v2c",
                                                                 "community": SECRET})  # fmt: skip
    seen: list[tuple[str, dict[str, Any]]] = []

    async def interfaces(host: str, creds: dict[str, Any]) -> list[dict[str, Any]]:
        seen.append((host, creds))
        return [
            {"if_index": 1, "name": "ge-0/0/1", "descr": "uplink", "alias": "core",
             "type": 6, "speed_bps": 10**9, "admin_status": "up", "oper_status": "up"},
            {"if_index": 2, "name": "ge-0/0/2", "descr": "", "alias": "", "type": 6,
             "speed_bps": None, "admin_status": "down", "oper_status": "down"},
        ]  # fmt: skip

    async def storage(host: str, creds: dict[str, Any]) -> list[dict[str, Any]]:
        return [{"index": 1, "descr": "/", "type": "fixed_disk", "size_bytes": 10,
                 "used_bytes": 5}]  # fmt: skip

    monkeypatch.setattr(enum, "enumerate_interfaces", interfaces)
    monkeypatch.setattr(enum, "enumerate_storage", storage)
    existing = await make_sensor(admin, d["id"], "snmp_interface", {"if_index": 2})
    url = f"/api/devices/{d['id']}/sensor-catalog/candidates"
    r = await admin.get(url, params={"source": "snmp_interfaces"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert SECRET not in r.text  # the credentials are used, never returned
    assert seen and seen[0][1].get("community") == SECRET
    assert (body["source"], body["type"]) == ("snmp_interfaces", "snmp_interface")
    c1, c2 = body["items"]
    assert (c1["key"], c1["label"], c1["existing_sensor_id"]) == ("1", "ge-0/0/1", None)
    assert c2["existing_sensor_id"] == existing["id"]
    assert c1["create"]["via"] == "sensor"
    made = await admin.post("/api/sensors", json=c1["create"]["sensor"])
    assert made.status_code == 201, made.text
    assert made.json()["config"]["if_index"] == 1
    r = await admin.get(url, params={"source": "snmp_storage"})
    assert r.status_code == 200 and r.json()["items"][0]["create"]["sensor"]["type"] == "snmp_disk"

    async def fails(host: str, creds: dict[str, Any]) -> list[dict[str, Any]]:
        raise SnmpError("timeout")

    monkeypatch.setattr(enum, "enumerate_interfaces", fails)
    r = await admin.get(url, params={"source": "snmp_interfaces"})
    assert r.status_code == 502 and r.json()["error"]["code"] == "snmp_error"
    assert SECRET not in r.text
    assert (await admin.get(url, params={"source": "nope"})).status_code == 422
    r = await admin.get(url, params={"source": "instance_set"})
    assert r.status_code == 422  # set_id required
    r = await admin.get(url, params={"source": "instance_set", "set_id": 1})
    assert r.status_code == 404  # [1.11 stage D] no area gate first: no such set


@requires_db
async def test_instance_set_candidates(rt: Any, infra: httpx.AsyncClient, appliance: Any) -> None:
    d = await make_device(infra, name="app-c", infra_kind="service")
    r = await infra.post(
        f"/api/devices/{d['id']}/template-links",
        json={"template_id": _ib.TID, "bind": {"params": {"port": appliance.port}}},
    )
    assert r.status_code == 201, r.text
    cat = await _catalog(infra, d["id"])
    assert cat["kind"] == "service"
    assert {t["type"] for t in cat["types"]} == {"ping", "http", "tcp_port", "dns"}
    sets = cat["instance_sets"]
    assert sets and {x["link_id"] for x in sets} == {r.json()["link_id"]}
    assert {x["template_id"] for x in sets} == {_ib.TID}
    iset = sets[0]
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        now = datetime.now(UTC)
        iid = await conn.fetchval(
            "INSERT INTO infra_instances (set_id, key, label, attributes, present, first_seen, "
            "last_seen, monitor) VALUES ($1, 'spooler', 'Print Spooler', '{}', true, $2, $2, "
            "'off') RETURNING id",
            iset["set_id"],
            now,
        )
    finally:
        await conn.close()
    url = f"/api/devices/{d['id']}/sensor-catalog/candidates"
    r = await infra.get(url, params={"source": "instance_set", "set_id": iset["set_id"]})
    assert r.status_code == 200, r.text
    (item,) = [i for i in r.json()["items"] if i["key"] == "spooler"]
    assert item["create"] == {"via": "instance", "set_id": iset["set_id"], "instance_id": iid}
    assert item["details"]["monitor"] == "off"
    other = await make_device(infra, name="other-c")
    r = await infra.get(
        f"/api/devices/{other['id']}/sensor-catalog/candidates",
        params={"source": "instance_set", "set_id": iset["set_id"]},
    )
    assert r.status_code == 404  # a set of another device
    # [1.11 stage D] no area toggle: the set stays offered with no feature ON
    rt.features.values["infra_applications"] = False
    try:
        assert (await _catalog(infra, d["id"]))["instance_sets"] != []
        r = await infra.get(url, params={"source": "instance_set", "set_id": iset["set_id"]})
        assert r.status_code == 200
    finally:
        rt.features.values["infra_applications"] = True
