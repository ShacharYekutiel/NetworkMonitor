"""[infra-F0] F0-M API additions: `Device.infra_kind`, `SensorType.binding_only / source`,
`Sensor.binding / stretched_interval_s`, `422 binding_only_sensor_type`; a schema-1 template
still refuses binding-only types with the schema-1 message."""

from __future__ import annotations

from typing import Any

import asyncpg
import httpx
import pytest

from netmon.poller.sensor_types import BINDING_ONLY_SOURCES, FEATURE_TYPES, SENSOR_TYPES_ORDER
from netmon.templates.library import TemplateError, validate_template
from tests.conftest import _plain, make_device, requires_db

pytestmark = requires_db


async def _sql(rt: Any, sql: str, *args: Any) -> Any:
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def test_device_infra_kind(rt: Any, admin: httpx.AsyncClient) -> None:
    d = await make_device(admin)
    assert "infra_kind" not in d  # a network device's object is unchanged
    gid = d["group_id"]
    r = await admin.post(
        "/api/devices",
        json={"group_id": gid, "name": "srv", "host": "10.9.9.9", "infra_kind": "vm"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["infra_kind"] == "vm"
    r = await admin.patch(f"/api/devices/{d['id']}", json={"infra_kind": "server"})
    assert r.status_code == 200 and r.json()["infra_kind"] == "server"
    r = await admin.patch(f"/api/devices/{d['id']}", json={"name": "renamed"})
    assert r.json()["infra_kind"] == "server"  # omitted = unchanged
    assert (await admin.get(f"/api/devices/{d['id']}")).json()["infra_kind"] == "server"
    r = await admin.patch(f"/api/devices/{d['id']}", json={"infra_kind": None})
    assert r.status_code == 200 and "infra_kind" not in r.json()
    for bad in ("mainframe", "", 3, True):
        r = await admin.patch(f"/api/devices/{d['id']}", json={"infra_kind": bad})
        assert r.status_code == 422, bad
        r = await admin.post(
            "/api/devices",
            json={"group_id": gid, "name": "x", "host": "10.9.9.8", "infra_kind": bad},
        )
        assert r.status_code == 422, bad
    items = (await admin.get("/api/devices")).json()["items"]
    assert [i.get("infra_kind") for i in items if i["name"] == "srv"] == ["vm"]


async def test_device_infra_kind_audited(rt: Any, admin: httpx.AsyncClient) -> None:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    d = await make_device(admin)
    await admin.patch(f"/api/devices/{d['id']}", json={"infra_kind": "bmc"})
    rows = await _sql(
        rt, "SELECT changes FROM audit_log WHERE action = 'device.update' ORDER BY id DESC"
    )
    assert rows and "infra_kind" in rows[0]["changes"]


async def test_sensor_types_list(
    rt: Any, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.infra.bindings import service as svc

    items = (await admin.get("/api/sensor-types")).json()["items"]
    # no infrastructure in use ([1.11 stage D]: no area toggle): exactly today's list
    assert [i["type"] for i in items] == [
        t for t in SENSOR_TYPES_ORDER if t not in BINDING_ONLY_SOURCES and t not in FEATURE_TYPES
    ]
    assert all("binding_only" not in i and "source" not in i for i in items)
    # infrastructure in use lists them with the flag (the add-sensor UI hides them)
    monkeypatch.setattr(svc, "infra_in_use", lambda _rt: True)
    items = (await admin.get("/api/sensor-types")).json()["items"]
    by = {i["type"]: i for i in items}
    # [1.10] a feature-owned type stays hidden while its own feature is OFF
    assert [i["type"] for i in items] == [t for t in SENSOR_TYPES_ORDER if t not in FEATURE_TYPES]
    assert by["win_query"]["binding_only"] is True and by["win_query"]["source"] == "winrm"
    assert by["app_probe"]["source"] == "http" and by["db_query"]["source"] == "db"


@pytest.mark.parametrize("type_", sorted(BINDING_ONLY_SOURCES))
async def test_create_binding_only_refused(admin: httpx.AsyncClient, type_: str) -> None:
    d = await make_device(admin)
    r = await admin.post("/api/sensors", json={"device_id": d["id"], "type": type_})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "binding_only_sensor_type"
    r = await admin.post("/api/sensors/test", json={"type": type_, "config": {}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "binding_only_sensor_type"


async def test_patch_binding_sensor(rt: Any, admin: httpx.AsyncClient) -> None:
    d = await make_device(admin)
    rows = await _sql(
        rt,
        "INSERT INTO sensors (device_id, name, type, config, status, status_message, interval_s) "
        "VALUES ($1, 'Services', 'win_query', '{\"binding_id\": 1, \"query\": \"svc\"}', "
        "'unknown', '', 60) RETURNING id",
        d["id"],
    )
    sid = rows[0][0]
    s = (await admin.get(f"/api/sensors/{sid}")).json()
    assert s["binding"] is None and s["stretched_interval_s"] is None
    for body in (
        {"config": {"binding_id": 2, "query": "svc"}},
        {"type": "ping"},
    ):
        r = await admin.patch(f"/api/sensors/{sid}", json=body)
        assert r.status_code == 422, r.text
        assert r.json()["error"]["code"] == "binding_only_sensor_type"
    r = await admin.patch(
        f"/api/sensors/{sid}",
        json={
            "name": "Windows services",
            "interval_s": 120,
            "config": s["config"],
            "type": s["type"],
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Windows services" and r.json()["interval_s"] == 120
    # ordinary sensors keep today's answer for a type change
    p = (await admin.post("/api/sensors", json={"device_id": d["id"], "type": "ping"})).json()
    r = await admin.patch(f"/api/sensors/{p['id']}", json={"type": "http"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_sensor_type"
    assert "binding" not in p and "stretched_interval_s" not in p  # network sensor unchanged


@pytest.mark.parametrize("type_", sorted(BINDING_ONLY_SOURCES))
def test_schema1_template_refuses_binding_only_types(type_: str) -> None:
    data = {
        "schema": 1,
        "id": "acme_x",
        "name": {"en": "X"},
        "priority": 10,
        "match": [{"requires_snmp": True, "enterprises": [99999]}],
        "entries": [{"kind": "sensor", "type": type_, "name": {"en": "S"}}],
    }
    with pytest.raises(TemplateError) as e:
        validate_template(data, "acme_x")
    assert (e.value.path, e.value.message) == ("entries[0].type", f"unknown sensor type: {type_}")
