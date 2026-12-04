"""[infra-F0] F0-11 dashboards shipped inside service templates: list, copy to the user or a team
(owner chosen at copy time, never live-linked), `source.newer_version` when the registry's
template is newer and still ships that dashboard (api.md § [infra-F0] Endpoints)."""

from __future__ import annotations

import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.templates import registry
from tests.conftest import requires_db

pytestmark = requires_db
FIX = Path(__file__).resolve().parent / "fixtures" / "templates_infra"
URL = "/api/device-templates/qa_appliance/dashboards"


def _install(base: Path, version: str) -> None:
    d = base / version
    d.mkdir(exist_ok=True)
    shutil.copy(FIX / version / "qa_appliance.yaml", d / "qa_appliance.yaml")
    reg = registry.build(registry.BUILTIN_DIR, d)
    assert "qa_appliance" in reg.service_by_id, reg.errors
    registry.install(reg)


@pytest.fixture
async def env(rt: Any, admin: httpx.AsyncClient, tmp_path: Path) -> AsyncIterator[Path]:
    before = registry.current()
    _install(tmp_path, "v1")
    try:
        yield tmp_path
    finally:
        registry.install(before)
        for f in ("dashboards", "infra_applications"):
            rt.features.values.pop(f, None)


async def test_feature_gates(rt: Any, admin: httpx.AsyncClient, env: Path) -> None:
    r = await admin.get(URL)
    assert r.status_code == 409 and r.json()["error"]["details"] == [{"feature": "dashboards"}]
    r = await admin.post(f"{URL}/overview/copy", json={})
    assert r.status_code == 409
    rt.features.values["dashboards"] = True
    # the template's own feature OFF: not listed, not found
    assert (await admin.get(URL)).status_code == 404
    rt.features.values["infra_applications"] = True
    r = await admin.get(URL)
    assert r.status_code == 200
    assert r.json() == {
        "items": [
            {
                "id": "overview",
                "title": {"en": "QA appliance", "he": "מכשיר בדיקה"},
                "widget_count": 3,
            }
        ]
    }
    assert (await admin.get("/api/device-templates/nope/dashboards")).status_code == 404
    assert (await admin.post(f"{URL}/nope/copy", json={})).status_code == 404


async def test_copy_personal_and_newer_version(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, env: Path
) -> None:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["dashboards"] = True
    rt.features.values["infra_applications"] = True
    r = await viewer.post(f"{URL}/overview/copy", json={})  # a viewer copies for himself
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["name"] == "QA appliance" and d["owner"]["kind"] == "personal"
    assert d["shared_all"] is False
    assert d["source"] == {
        "kind": "template",
        "template": "qa_appliance",
        "template_version": 1,
        "dashboard": "overview",
        "newer_version": None,
    }
    assert [w["id"] for w in d["definition"]["widgets"]] == ["cpu", "state", "volumes"]
    assert d["definition"]["widgets"][2]["bind"]["view"]["view"] == "volumes"
    r = await admin.post(f"{URL}/overview/copy", json={"name": "  Mine  "})
    assert r.status_code == 201 and r.json()["name"] == "Mine"
    # a team owner needs the user_teams feature, as for a new dashboard
    r = await admin.post(f"{URL}/overview/copy", json={"owner": {"kind": "team", "team_id": 1}})
    assert r.status_code == 409 and r.json()["error"]["details"] == [{"feature": "user_teams"}]
    r = await admin.post(f"{URL}/overview/copy", json={"bogus": 1})
    assert r.status_code == 422
    # a newer template version: the copy says so, and stays as it is (never live-linked)
    _install(env, "v2_adds")
    got = (await viewer.get(f"/api/dashboards/{d['id']}")).json()
    assert got["source"]["newer_version"] == 2
    assert got["definition"] == d["definition"] and got["revision"] == d["revision"]
    async with rt.sessionmaker() as session:
        rows = (
            await session.execute(
                text("SELECT changes FROM audit_log WHERE action = 'dashboard.create' ORDER BY id")
            )
        ).all()
    assert [r[0]["via"] for r in rows] == [[None, "template"], [None, "template"]]
