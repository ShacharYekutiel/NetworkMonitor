"""[infra-S6] NL-3 — the full option A + B flow with the run's passwords and literal markers; every
output listed by the network lead's condition is grepped (plan § NL-3, architecture § IT.11.12).

Flow (the real product paths, real collection cycles): the `exchange_org` binding (LDAP, a
password), its members, the `psrp` credential (Kerberos, a password), the option-B opt-in and
its privilege check, cmdlet runs whose answers carry properties the reduction drops (marked
`QA-LEAK-MARKER`), a cmdlet error text with quoted literals and a number, an excess-rights check,
the `exchange_server` binding (WinRM, a password), and `netmon infra-capture` of both bindings.

Outputs grepped: every log record (DEBUG), events, audit values (and the CSV export), sensor
messages, collection-state errors, stored instance attributes, the organisation rows, the API
answers of the organisation, its sets, bindings, sensors, events and credentials, the realtime
frames, and the capture files. None may hold a password, the leak marker or the literals.
"""

# ruff: noqa: F811  (fixtures imported by name)
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.harness import capture as cap
from tests import h1_cards as h1
from tests.conftest import requires_db
from tests.test_infra_exchange_e2e import (  # noqa: F401 - fixtures by name
    LEAK,
    Lab,
    _bound_org,
    col,
    lab,
    ldap_certs,
)
from tests.test_infra_windows_e2e import assert_no_secret, guard, server_device  # noqa: F401

pytest.importorskip("psrpcore")

LITERAL_DB = "QA-SECRET-DB-7"  # a quoted literal in a server error text
LITERAL_NUM = "7314159"  # a number in it
ERROR_TEXT = f"Couldn't find database '{LITERAL_DB}' with key {LITERAL_NUM} ({LEAK})."


@pytest.fixture
def frames(rt: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every realtime frame the hub would send, as JSON text."""
    out: list[str] = []
    hub = rt.hub
    for name in ("broadcast", "send_to_user", "send_to_users", "broadcast_topic"):
        real = getattr(hub, name)

        def rec(*a: Any, _real: Any = real, **kw: Any) -> Any:
            out.append(json.dumps([a, kw], default=str))
            return _real(*a, **kw)

        monkeypatch.setattr(hub, name, rec)
    return out


async def _rows(rt: Any, sql: str, **kw: Any) -> list[str]:
    async with rt.sessionmaker() as s:
        return [str(x) for x in (await s.execute(text(sql), kw)).scalars().all()]


@requires_db
async def test_full_option_a_and_b_flow_leaks_nothing(
    rt: Any,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    lab: Lab,
    col: Any,
    guard: Any,
    caplog: pytest.LogCaptureFixture,
    frames: list[str],
    winrm_sim_factory: Any,
) -> None:
    import logging

    caplog.set_level(logging.DEBUG)  # every logger at DEBUG: psrpcore would log decoded PSRP here

    # ---- option A + B on the organisation
    lab.stub.set_faults({"fault": "cmdlet_error", "cmdlet": "Get-Queue", "message": ERROR_TEXT})
    oid, bid = await _bound_org(rt, admin, lab, col, opt_in=True)
    await col.cycle(3)
    assert any(p["commands"][0]["name"] == "Get-Queue" for p in lab.stub.pipelines())
    # an excess-rights check (the excess list is shown to admins only)
    lab.stub.set_profile("excess")
    r = await admin.post(f"/api/infra/exchange/{bid}/privileges/check")
    assert r.status_code == 200 and r.json()["privileges"]["state"] == "excess", r.text
    lab.stub.set_profile("exact")
    # ---- the exchange_server binding (WinRM, its own password)
    sim = winrm_sim_factory(version="2025", exchange="QA-EXSE-01")
    sdev = await server_device(admin, sim, "QA-EXSE-01-winrm")
    r = await admin.post(f"/api/devices/{sdev}/bindings", json={"template_id": "exchange_server"})
    assert r.status_code == 201, r.text
    sbid = int(r.json()["id"])
    await col.cycle(2)
    # ---- infra-capture of both bindings
    org_doc = await cap.capture_binding(rt.sessionmaker, bid, today="2026-12-04")
    srv_doc = await cap.capture_binding(rt.sessionmaker, sbid, today="2026-12-04")
    assert org_doc["source"] == "ldap" and org_doc["cmdlets"]  # option B was captured too
    assert srv_doc["source"] == "winrm"

    # ---- every output
    secrets_ = [lab.kdc.password, lab.ad_password, sim.password]
    markers = [LEAK, LITERAL_DB, LITERAL_NUM]
    blobs: dict[str, str] = {}
    blobs["logs"] = "\n".join([*guard.lines, caplog.text])
    blobs["events"] = "\n".join(await _rows(rt, "SELECT message FROM events"))
    blobs["audit"] = "\n".join(await _rows(rt, "SELECT CAST(changes AS text) FROM audit_log"))
    blobs["sensors"] = "\n".join(
        await _rows(rt, "SELECT coalesce(status_message, '') FROM sensors")
    )
    blobs["collection"] = "\n".join(
        await _rows(rt, "SELECT coalesce(error, '') FROM infra_collection_state")
    )
    blobs["instances"] = "\n".join(
        await _rows(rt, "SELECT CAST(attributes AS text) FROM infra_instances")
    )
    blobs["orgs"] = "\n".join(
        await _rows(rt, "SELECT CAST(row_to_json(o) AS text) FROM infra_exchange_orgs o")
    )
    api: list[Any] = []
    for client in (admin, viewer):
        # [1.11 stage D] H1: the list and card reads are removed (404); their answer is still
        # built by the store (the kept PUT …/server-order answers it), read through h1_cards
        for path in ("/api/infra/exchange", f"/api/infra/exchange/{bid}"):
            r = await client.get(path)
            assert r.status_code == 404, (path, r.status_code)
            a = await h1.get(rt, path, admin=client is admin)
            api.append([path, client is admin, a.status_code, a.text])
        for path in (
            f"/api/infra/exchange/{bid}/members/preview",
            f"/api/devices/{oid}/bindings",
            f"/api/devices/{sdev}/bindings",
            f"/api/bindings/{bid}/sets",
            f"/api/devices/{oid}/node-credentials",
            f"/api/devices/{sdev}/node-credentials",
            "/api/sensors",
            "/api/events",
            "/api/audit",
        ):
            r = await client.get(path)
            api.append([path, client is admin, r.status_code, r.text])
    # admins read everything; viewers everything but the admin-only answers
    bad = [(p, a, c) for p, a, c, _t in api if c != 200 and (a or c != 403)]
    assert bad == [], bad
    blobs["api"] = json.dumps(api)
    blobs["audit_csv"] = (await admin.get("/api/audit/export.csv")).text
    blobs["frames"] = "\n".join(frames)
    blobs["captures"] = json.dumps([org_doc, srv_doc])
    for where, blob in blobs.items():
        for s in [*secrets_, *markers]:
            assert s not in blob, f"{s!r} in {where}"
    # the greps are not vacuous: frames were sent, and a netmon.infra DEBUG record does reach the
    # capture (the product logged nothing else here: quiet by design, psrpcore held at WARNING)
    logging.getLogger("netmon.infra.psrp").debug("QA capture probe")
    assert frames and "QA capture probe" in caplog.text
    await assert_no_secret(rt, guard, *secrets_)
    lab.assert_clean()
