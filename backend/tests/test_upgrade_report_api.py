"""[1.11 stage A] `GET /api/upgrade-report`: admin only, read-only; the report migration 0050
wrote (links created, sensors left standalone, paused links, protection exceptions)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import requires_db

pytestmark = requires_db

REPORT = {
    "version": "1.11",
    "links_created": [
        {"link_id": 1, "schema": 1, "device_id": 3, "device_name": "sw1",
         "template_id": "cisco_ios", "sensors": 4},
        {"link_id": 2, "schema": 2, "device_id": 4, "device_name": "srv",
         "template_id": "windows_server", "sensors": 9},
    ],
    "standalone": [
        {"sensor_id": 7, "name": "Old ping", "device_id": 3, "device_name": "sw1", "schema": 1,
         "reason": "template_missing"},
    ],
    "paused_links": [
        {"link_id": 2, "device_id": 4, "device_name": "srv", "template_id": "windows_server",
         "reason": "feature_off:infra_servers"},
    ],
    "protection_exceptions": [],
    "discovery_rules": 2,
    "discovered_objects": 5,
    "sync_not_mapped": [],
}  # fmt: skip


@pytest.fixture
async def report_row(rt: Runtime) -> AsyncIterator[None]:
    async with rt.sessionmaker() as session:
        saved = (
            await session.execute(text("SELECT report, event_id FROM upgrade_reports"))
        ).first()
        await session.execute(
            text("UPDATE upgrade_reports SET report = CAST(:r AS jsonb), event_id = 77"),
            {"r": json.dumps(REPORT)},
        )
        await session.commit()
    yield
    async with rt.sessionmaker() as session:
        await session.execute(
            text("UPDATE upgrade_reports SET report = CAST(:r AS jsonb), event_id = :e"),
            {"r": json.dumps(saved.report), "e": saved.event_id},
        )
        await session.commit()


async def test_fresh_install_report(admin: httpx.AsyncClient) -> None:
    """A fresh install has its (empty) report and no upgrade event."""
    r = await admin.get("/api/upgrade-report")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["version"] == "1.11" and body["event_id"] is None
    assert body["links_created"] == {
        "count": 0, "device_templates": 0, "service_templates": 0, "items": [],
    }  # fmt: skip
    for part in ("standalone", "paused_links", "protection_exceptions"):
        assert body[part] == {"count": 0, "items": []}
    assert body["discovery"] == {
        "rules": 0, "objects": 0, "sync_not_mapped": {"count": 0, "items": []},
    }  # fmt: skip


async def test_report_content(admin: httpx.AsyncClient, report_row: None) -> None:
    body = (await admin.get("/api/upgrade-report")).json()
    assert body["event_id"] == 77
    assert body["links_created"]["count"] == 2
    assert (
        body["links_created"]["device_templates"],
        body["links_created"]["service_templates"],
    ) == (1, 1)
    assert body["standalone"] == {"count": 1, "items": REPORT["standalone"]}
    assert body["paused_links"]["items"][0]["reason"] == "feature_off:infra_servers"
    assert body["protection_exceptions"] == {"count": 0, "items": []}
    assert (body["discovery"]["rules"], body["discovery"]["objects"]) == (2, 5)
    assert isinstance(body["created_at"], str) and body["created_at"].endswith("Z")


async def test_admin_only(
    app: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, report_row: None
) -> None:
    assert (await viewer.get("/api/upgrade-report")).status_code == 403
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as anon:
        assert (await anon.get("/api/upgrade-report")).status_code == 401
    # read-only: no other method
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        r = await admin.request(method, "/api/upgrade-report")
        assert r.status_code == 405, (method, r.status_code)


async def test_no_secret_or_config_in_report(rt: Runtime, admin: httpx.AsyncClient) -> None:
    """The report carries names and ids only: never a sensor config (where credentials live)."""
    body = (await admin.get("/api/upgrade-report")).json()
    for part in ("standalone", "paused_links"):
        for item in body[part]["items"]:
            assert "config" not in item and "community" not in json.dumps(item)
