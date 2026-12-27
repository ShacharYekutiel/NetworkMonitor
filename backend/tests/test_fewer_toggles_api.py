"""[1.11 stage D] api.md § [1.11 stage D]: the 8 protections and their exceptions
(`/api/infra/protections`), the merged keys in `/api/settings` (old keys gone from the API, read
as the effective value inside), the Exchange management cmdlets as a risk accepted on the
PowerShell collection sensor (`/api/sensors/{id}/risk-acceptance`), the device sections
(`/api/devices/{id}/sections`), and the hold of a link the upgrade paused (resume ends it)."""

from __future__ import annotations

import json
from typing import Any

import asyncpg
import httpx

from tests.conftest import _plain, make_device, requires_db
from tests.test_infra_bindings import _bind, appliance, infra, templates  # noqa: F401

pytestmark = requires_db

PROTECTION_KEYS = [
    "infra_user_sql_allowed",
    "templates_auto_upgrade",
    "infra_auth_backoff_enabled",
    "infra_unknown_on_collection_failure",
    "infra_maintenance_follows_host",
    "infra_block_excess_privileges",
    "infra_encrypted_transport_only",
    "infra_ntlm_allowed",
]
OLD_KEYS = (
    "infra_vsphere_block_excess_privileges",
    "infra_storage_block_excess_privileges",
    "infra_winrm_block_excess_privileges",
    "infra_sql_block_excess_privileges",
    "infra_mgmt_cmdlets_block_excess",
    "infra_winrm_https_only",
    "infra_exchange_psrp_https_only",
)
STATUS_CFG = {"binding_id": None, "query": "collector.status", "source": "psrp"}


async def sql(rt: Any, q: str, *args: Any) -> Any:
    c = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        return await c.fetch(q, *args)
    finally:
        await c.close()


async def _raw_link(rt: Any, device_id: int, template_id: str, state: str = "active") -> int:
    rows = await sql(
        rt,
        "INSERT INTO template_bindings (device_id, template_id, template_version, "
        "template_source, schema, state, resolved, resolved_digest) "
        "VALUES ($1, $2, 1, 'builtin', 2, $3, '{}', repeat('0', 64)) RETURNING id",
        device_id,
        template_id,
        state,
    )
    return int(rows[0][0])


async def _raw_sensor(rt: Any, device_id: int, cfg: dict[str, Any], name: str) -> int:
    rows = await sql(
        rt,
        "INSERT INTO sensors (device_id, name, type, config, enabled, status, status_message, "
        "state, origin, interval_s) VALUES ($1, $2, 'win_query', $3::jsonb, true, 'unknown', "
        "'', '{}', 'auto', 60) RETURNING id",
        device_id,
        name,
        json.dumps(cfg),
    )
    return int(rows[0][0])


# ---------------------------------------------------------------- protections
async def test_protections_list_and_settings(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    r = await admin.get("/api/infra/protections")
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [i["key"] for i in items] == PROTECTION_KEYS
    by = {i["key"]: i for i in items}
    assert all(i["value"] == i["default"] for i in items), items
    assert by["infra_block_excess_privileges"]["merged_from"] == list(OLD_KEYS[:5])
    assert by["infra_block_excess_privileges"]["areas"] == [
        "vsphere", "storage", "winrm", "sql", "exchange_cmdlets",
    ]  # fmt: skip
    assert by["infra_encrypted_transport_only"]["merged_from"] == list(OLD_KEYS[5:])
    assert all(i["exceptions"] == [] for i in items)
    assert (await viewer.get("/api/infra/protections")).status_code == 403
    s = (await admin.get("/api/settings")).json()
    assert s["infra_block_excess_privileges"] is True
    assert s["infra_encrypted_transport_only"] is True
    assert not set(OLD_KEYS) & set(s), sorted(set(OLD_KEYS) & set(s))
    assert not {k for k in s if k.startswith("feature_infra_")}, s
    # an old key (or a removed toggle) is an unknown key: ignored as every unknown key is,
    # nothing stored
    for k, v in (*((old, False) for old in OLD_KEYS), ("feature_infra_servers_enabled", True),
                 ("feature_infra_mgmt_cmdlets_enabled", True)):  # fmt: skip
        r = await admin.put("/api/settings", json={k: v})
        assert r.status_code == 200, (k, r.text)
        assert k not in r.json(), k
        assert await sql(rt, "SELECT 1 FROM settings WHERE key = $1", k) == [], k


async def test_merged_key_and_exception_read_by_the_old_keys(
    rt: Any, admin: httpx.AsyncClient
) -> None:
    """The collectors read the old keys: they get the merged value, OFF for an area with an
    exception; ending the exception turns the protection back ON for the area (audited, one
    event); an exception is never created by the API."""
    from netmon.services import settings as settings_svc
    from tests.test_2b3_ingest import features

    await features(admin, audit=True)

    async def old_values() -> dict[str, Any]:
        async with rt.sessionmaker() as s:
            return {k: await settings_svc.get(s, k) for k in OLD_KEYS}

    assert set((await old_values()).values()) == {True}
    await sql(
        rt,
        "INSERT INTO protection_exceptions (key, area, from_key) VALUES "
        "('infra_encrypted_transport_only', 'winrm', 'infra_winrm_https_only')",
    )
    try:
        vals = await old_values()
        assert vals["infra_winrm_https_only"] is False
        assert vals["infra_exchange_psrp_https_only"] is True
        async with rt.sessionmaker() as s:
            all_ = await settings_svc.get_all(s)
        assert all_["infra_winrm_https_only"] is False
        items = {i["key"]: i for i in (await admin.get("/api/infra/protections")).json()["items"]}
        exc = items["infra_encrypted_transport_only"]["exceptions"]
        assert [(e["area"], e["from_key"]) for e in exc] == [("winrm", "infra_winrm_https_only")]
        assert isinstance(exc[0]["since"], str)
        # the merged key OFF turns every area OFF; back ON keeps the exception
        r = await admin.put("/api/settings", json={"infra_block_excess_privileges": False})
        assert r.status_code == 200, r.text
        assert {k: v for k, v in (await old_values()).items() if "excess" in k} == dict.fromkeys(
            OLD_KEYS[:5], False
        )
        r = await admin.put("/api/settings", json={"infra_block_excess_privileges": True})
        assert r.status_code == 200, r.text
        # end the exception
        r = await admin.delete(
            "/api/infra/protections/infra_encrypted_transport_only/exceptions/winrm"
        )
        assert r.status_code == 200, r.text
        got = {i["key"]: i for i in r.json()["items"]}
        assert got["infra_encrypted_transport_only"]["exceptions"] == []
        assert (await old_values())["infra_winrm_https_only"] is True
        audit = await sql(
            rt, "SELECT changes::text FROM audit_log WHERE action = 'protection_exception.delete'"
        )
        assert len(audit) == 1 and "winrm" in audit[0][0]
        ev = await sql(rt, "SELECT message FROM events WHERE message LIKE 'Protection %'")
        assert len(ev) == 1 and "applies to winrm" in ev[0][0]
        r = await admin.delete(
            "/api/infra/protections/infra_encrypted_transport_only/exceptions/winrm"
        )
        assert r.status_code == 404, r.text
        r = await admin.delete("/api/infra/protections/infra_ntlm_allowed/exceptions/winrm")
        assert r.status_code == 404, r.text
    finally:
        await sql(rt, "DELETE FROM protection_exceptions")


# ---------------------------------------------------------------- risk acceptance
async def test_cmdlets_risk_acceptance(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    from netmon.infra.exchange import acceptance
    from tests.test_2b3_ingest import features

    await features(admin, audit=True)
    d = await make_device(admin, name="exorg-d", host="192.0.2.90")
    link = await _raw_link(rt, d["id"], "exchange_org")
    ps = await _raw_sensor(rt, d["id"], STATUS_CFG, "PowerShell collection")
    other = await _raw_sensor(rt, d["id"], {**STATUS_CFG, "source": "ldap"}, "LDAP collection")
    r = await viewer.get(f"/api/sensors/{ps}/risk-acceptance")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "sensor_id": ps, "risk": "mgmt_cmdlets", "applies": True, "accepted": False,
        "origin": None, "accepted_at": None, "accepted_by": None,
    }  # fmt: skip
    r = await viewer.put(f"/api/sensors/{ps}/risk-acceptance", json={"accepted": True})
    assert r.status_code == 403, r.text
    r = await admin.put(f"/api/sensors/{ps}/risk-acceptance", json={"accepted": True})
    assert r.status_code == 422 and r.json()["error"]["code"] == "confirm_required", r.text
    r = await admin.put(
        f"/api/sensors/{other}/risk-acceptance", json={"accepted": True, "confirm": "accept_risk"}
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "risk_not_applicable", r.text
    r = await admin.put(
        f"/api/sensors/{ps}/risk-acceptance", json={"accepted": True, "confirm": "accept_risk"}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] is True and body["origin"] == "user"
    assert body["accepted_by"] == "admin" and isinstance(body["accepted_at"], str)
    async with rt.sessionmaker() as s:
        assert await acceptance.accepted_bindings(s) == {link}
    # the device sections list the row
    sec = (await viewer.get(f"/api/devices/{d['id']}/sections")).json()
    assert [(x["sensor_id"], x["accepted"]) for x in sec["risk_acceptances"]] == [(ps, True)]
    # withdraw
    r = await admin.put(f"/api/sensors/{ps}/risk-acceptance", json={"accepted": False})
    assert r.status_code == 200 and r.json()["accepted"] is False, r.text
    async with rt.sessionmaker() as s:
        assert await acceptance.accepted_bindings(s) == set()
    actions = [
        r[0]
        for r in await sql(
            rt,
            "SELECT action FROM audit_log WHERE action LIKE 'sensor.risk_%' ORDER BY id",
        )
    ]
    assert actions == ["sensor.risk_accept", "sensor.risk_withdraw"]
    assert (await admin.get("/api/sensors/999999/risk-acceptance")).status_code == 404
    await admin.delete(f"/api/devices/{d['id']}")


# ---------------------------------------------------------------- device sections
async def test_device_sections(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    d = await make_device(admin, name="sec-d", host="192.0.2.91")
    r = await viewer.get(f"/api/devices/{d['id']}/sections")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "device_id": d["id"],
        "tabs": {"ports": False, "logs": False, "config": False, "templates": False,
                 "discovery": False, "views": False, "winlogs": False},
        "cards": [],
        "holds": [],
        "risk_acceptances": [],
    }  # fmt: skip
    win = await _raw_link(rt, d["id"], "windows_server", state="paused")
    sql_link = await _raw_link(rt, d["id"], "mssql_instance")
    await sql(
        rt,
        "INSERT INTO upgrade_records (kind, ref_id, reason) "
        "VALUES ('binding', $1, 'area_switch_removed')",
        win,
    )
    await sql(rt, "INSERT INTO syslog_messages (device_id, time, source_ip, transport, format, "
                  "facility, severity, message) VALUES ($1, now(), '192.0.2.91', 'udp', 'raw', "
                  "1, 5, 'x')", d["id"])  # fmt: skip
    out = (await viewer.get(f"/api/devices/{d['id']}/sections")).json()
    assert out["tabs"]["templates"] is True and out["tabs"]["logs"] is True
    assert out["tabs"]["ports"] is False
    # server cards by link: Windows yes; SQL Server none (owner H1)
    assert out["cards"] == [
        {"card": "windows", "link_id": win, "template_id": "windows_server", "state": "paused",
         "paused_reason": "area_switch_removed"},
    ]  # fmt: skip
    assert [(h["kind"], h["id"], h["reason"]) for h in out["holds"]] == [
        ("binding", win, "area_switch_removed")
    ]
    assert set(out["holds"][0]["message_l10n"]) == {"en", "he"}
    assert sql_link not in [c["link_id"] for c in out["cards"]]
    assert (await viewer.get("/api/devices/999999/sections")).status_code == 404
    await admin.delete(f"/api/devices/{d['id']}")


async def test_resume_ends_the_hold(rt: Any, infra: httpx.AsyncClient, appliance: Any) -> None:  # noqa: F811
    """A link the upgrade paused carries `paused_reason: area_switch_removed`; any state change
    by an admin ends the hold (audited as a change of `paused_reason`)."""
    from tests.test_2b3_ingest import features

    await features(infra, audit=True)
    d = await make_device(infra, name="held-d", host="127.0.0.1")
    b = await _bind(infra, d["id"], appliance)
    r = await infra.patch(f"/api/bindings/{b['id']}", json={"state": "paused"})
    assert r.status_code == 200 and r.json()["paused_reason"] is None, r.text
    await sql(
        rt,
        "INSERT INTO upgrade_records (kind, ref_id, reason) "
        "VALUES ('binding', $1, 'area_switch_removed')",
        b["id"],
    )
    r = await infra.get(f"/api/devices/{d['id']}/bindings")
    assert r.status_code == 200, r.text
    got = {x["id"]: x for x in r.json()["items"]}
    assert got[b["id"]]["paused_reason"] == "area_switch_removed", r.text
    r = await infra.patch(f"/api/bindings/{b['id']}", json={"state": "active"})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "active" and r.json()["paused_reason"] is None
    assert await sql(rt, "SELECT 1 FROM upgrade_records WHERE ref_id = $1", b["id"]) == []
    rows = await sql(
        rt,
        "SELECT changes::text FROM audit_log WHERE action LIKE 'binding.%' ORDER BY id DESC "
        "LIMIT 1",
    )
    assert "paused_reason" in rows[0][0], rows
