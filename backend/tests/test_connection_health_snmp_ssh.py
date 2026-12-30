"""[1.11 stage G] Connection health for SNMP and SSH too (api.md § [1.11 stage G]; design-1.11 §11):
`snmp` / `ssh` rows of `GET /api/connection-health` from stored data only (nothing is sent to a
device), one `health` per row, the credential in effect by name only, the summary counts them, and
no secret (community, v3 keys, SSH password) anywhere in the answer."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.runtime import Runtime
from netmon.services import connhealth
from tests.conftest import make_device, requires_db

URL = "/api/connection-health"
# test values, never real ones
COMMUNITY = "stage-g-community-secret"
V3_AUTH = "stage-g-auth-key-1"
V3_PRIV = "stage-g-priv-key-1"
SSH_PW = "stage-g-ssh-password"
PROF_COMMUNITY = "stage-g-profile-community"


def _s(type_: str, status: str, enabled: bool = True) -> dict[str, Any]:
    return {"type": type_, "status": status, "enabled": enabled}


def test_snmp_health_rules() -> None:
    h = connhealth.snmp_health
    # the snmp_system sensor decides: a down interface is not a failed connection
    assert h([_s("snmp_system", "up"), _s("snmp_interface", "down")], True) == "ok"
    assert h([_s("snmp_system", "down"), _s("snmp_cpu", "up")], True) == "failing"
    assert h([_s("snmp_system", "unknown")], True) == "unknown"
    assert h([_s("snmp_system", "unreachable")], True) == "unknown"
    # without snmp_system: any answer is ok, all down is failing
    assert h([_s("snmp_interface", "down"), _s("snmp_cpu", "warning")], True) == "ok"
    assert h([_s("snmp_interface", "down"), _s("snmp_custom", "down")], True) == "failing"
    assert h([_s("snmp_custom", "unknown")], True) == "unknown"
    # paused / disabled sensors or device
    assert h([_s("snmp_system", "paused")], True) == "disabled"
    assert h([_s("snmp_system", "up", enabled=False)], True) == "disabled"
    assert h([_s("snmp_system", "up")], False) == "disabled"


@pytest.fixture
async def page_on(rt: Runtime) -> AsyncIterator[None]:
    rt.features.values["cloud_inventory"] = True  # one of the features that turn the page on
    try:
        yield
    finally:
        rt.features.values.pop("cloud_inventory", None)
        rt.features.values.pop("config_backup", None)


async def _snmp_sensor(rt: Runtime, device_id: int, type_: str, status: str, msg: str) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO sensors (device_id, name, type, config, status, status_message, "
                "last_check_at, last_status_change_at) VALUES (:d, :n, :t, '{}', :st, :m, "
                "now(), now() - interval '1 hour')"
            ),
            {"d": device_id, "n": f"{type_}-{device_id}", "t": type_, "st": status, "m": msg},
        )
        await s.commit()


@requires_db
async def test_snmp_and_ssh_rows(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, page_on: None
) -> None:
    p = await admin.post(
        "/api/connection-profiles",
        json={"kind": "snmp", "name": "Core v2c", "credentials": {"version": "v2c",
              "community": PROF_COMMUNITY}},
    )  # fmt: skip
    assert p.status_code == 201, p.text
    pid = p.json()["id"]
    d_prof = await make_device(admin, name="sw-profile", host="10.9.0.1")
    r = await admin.patch(
        f"/api/devices/{d_prof['id']}", json={"snmp_mode": "profile", "snmp_profile_id": pid}
    )
    assert r.status_code == 200, r.text
    d_v2 = await make_device(
        admin, name="rtr-own", host="10.9.0.2",
        snmp_credentials={"version": "v2c", "community": COMMUNITY},
        ssh_credentials={"username": "backup", "password": SSH_PW},
    )  # fmt: skip
    d_v3 = await make_device(
        admin, name="fw-v3", host="10.9.0.3",
        snmp_credentials={"version": "v3", "v3_username": "netmon",
                          "v3_security_level": "authPriv", "v3_auth_protocol": "SHA",
                          "v3_auth_key": V3_AUTH, "v3_priv_protocol": "AES128",
                          "v3_priv_key": V3_PRIV},
    )  # fmt: skip
    d_none = await make_device(admin, name="ping-only", host="10.9.0.4")
    await _snmp_sensor(rt, d_prof["id"], "snmp_system", "up", "")
    await _snmp_sensor(rt, d_prof["id"], "snmp_interface", "down", "Link down")
    await _snmp_sensor(rt, d_v2["id"], "snmp_system", "down", "No SNMP response (timeout)")
    await _snmp_sensor(rt, d_v3["id"], "snmp_cpu", "unknown", "")
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO config_backup_status (device_id, last_attempt_at, last_result, "
                "last_error, last_message, consecutive_failures) VALUES (:d, now(), 'failed', "
                "'auth_failed', 'Authentication failed', 3)"
            ),
            {"d": d_v2["id"]},
        )
        await s.commit()

    # config_backup OFF: no ssh part
    r = await viewer.get(URL)
    assert r.status_code == 200, r.text
    got = r.json()
    assert "ssh" not in got
    rows = {x["device_name"]: x for x in got["snmp"]}
    assert set(rows) == {"sw-profile", "rtr-own", "fw-v3"}  # ping-only: no SNMP sensor
    assert d_none["id"] not in {x["device_id"] for x in got["snmp"]}
    assert rows["sw-profile"]["health"] == "ok" and rows["sw-profile"]["error"] is None
    assert rows["sw-profile"]["credential"] == {"kind": "profile", "name": "Core v2c",
                                                "group_name": None}  # fmt: skip
    assert rows["sw-profile"]["sensors"] == 2 and rows["sw-profile"]["up_since"]
    assert rows["rtr-own"]["health"] == "failing"
    assert rows["rtr-own"]["error"] == "No SNMP response (timeout)"
    assert rows["rtr-own"]["credential"]["kind"] == "device"
    assert rows["fw-v3"]["health"] == "unknown"
    assert got["summary"]["ok"] >= 1 and got["summary"]["failing"] >= 1

    rt.features.values["config_backup"] = True
    r = await viewer.get(URL)
    got = r.json()
    assert [x["device_name"] for x in got["ssh"]] == ["rtr-own"]
    ssh = got["ssh"][0]
    assert ssh["health"] == "failing" and ssh["error_code"] == "auth_failed"
    assert ssh["consecutive_failures"] == 3 and ssh["last_result"] == "failed"
    assert ssh["credential"] == {"kind": "device", "name": None, "group_name": None}
    # no secret anywhere in the answer
    for secret in (COMMUNITY, V3_AUTH, V3_PRIV, SSH_PW, PROF_COMMUNITY, "backup"):
        assert secret not in r.text, secret
    # stored data only: the answer did not change anything
    async with rt.sessionmaker() as s:
        n = (await s.execute(text("SELECT count(*) FROM sensors WHERE device_id = :d"),
                             {"d": d_v2["id"]})).scalar_one()  # fmt: skip
    assert n == 1


@requires_db
async def test_ssh_disabled_and_untested(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, page_on: None
) -> None:
    rt.features.values["config_backup"] = True
    off = await make_device(admin, name="sw-off", host="10.9.1.1", config_backup="off")
    new = await make_device(admin, name="sw-new", host="10.9.1.2")
    async with rt.sessionmaker() as s:
        for did in (off["id"], new["id"]):
            await s.execute(
                text("INSERT INTO config_backup_status (device_id) VALUES (:d)"), {"d": did}
            )
        await s.commit()
    rows = {x["device_name"]: x for x in (await viewer.get(URL)).json()["ssh"]}
    assert rows["sw-off"]["health"] == "disabled"
    assert rows["sw-new"]["health"] == "unknown" and rows["sw-new"]["credential"]["kind"] == "none"
