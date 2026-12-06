"""[ops] Background exports of backend-2 (architecture § 18.7): `export.config_zip` (keyset
pages, streamed to the export store, same names and content as the direct ZIP, audited once)
and `export.ports_csv` (any role, same content as the direct CSV); the direct ZIP above its
setting now says `X-Netmon-Truncated`."""

from __future__ import annotations

import asyncio
import io
import uuid
import zipfile
from typing import Any

import httpx
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

pytestmark = requires_db


async def start(c: httpx.AsyncClient, kind: str, params: dict[str, Any]) -> httpx.Response:
    return await c.post(
        "/api/operations",
        json={"kind": kind, "request_id": str(uuid.uuid4()), "params": params},
    )


async def wait_done(c: httpx.AsyncClient, op_id: int, timeout: float = 30.0) -> dict[str, Any]:
    end = asyncio.get_running_loop().time() + timeout
    while True:
        op = (await c.get(f"/api/operations/{op_id}")).json()
        if op["state"] not in ("queued", "running"):
            return op
        assert asyncio.get_running_loop().time() < end, op
        await asyncio.sleep(0.05)


async def _configs(rt: Runtime, admin: httpx.AsyncClient, n: int) -> list[int]:
    ids = []
    for i in range(n):
        # two devices share a name: the second entry gets its id appended, as in the direct ZIP
        name = "sw" if i in (0, 1) else f"sw{i:03d}"
        ids.append((await make_device(admin, name=name, host=f"127.0.30.{i + 1}"))["id"])
    async with rt.sessionmaker() as s:
        for i, did in enumerate(ids):
            await s.execute(
                text(
                    "INSERT INTO config_versions (device_id, collected_at, trigger, driver, "
                    "sha256, content, masked, size_bytes, lines, initial, is_latest) VALUES "
                    "(:d, now(), 'manual', 'cisco_ios', :h, :c, false, 10, 1, true, true)"
                ),
                {"d": did, "c": f"hostname dev{i}\n", "h": f"{i:064d}"},
            )
        await s.commit()
    return ids


async def test_config_zip_background_equals_direct(
    rt: Runtime, admin: httpx.AsyncClient, feats: Any, monkeypatch: Any
) -> None:
    from netmon.operations.kinds import export_config

    feats(config_backup=True, audit=True)
    monkeypatch.setattr(export_config, "PAGE", 3)  # several keyset pages
    await _configs(rt, admin, 7)
    est = await admin.post(
        "/api/operations/estimate", json={"kind": "export.config_zip", "params": {}}
    )
    assert est.status_code == 200, est.text
    assert est.json() == {"rows": 7, "direct_max": 2000, "direct": True}
    r = await start(admin, "export.config_zip", {"group_id": None})
    assert r.status_code == 202, r.text
    op = await wait_done(admin, r.json()["operation"]["id"])
    assert op["state"] == "succeeded", op
    assert op["counters"] == {"devices": 7} and op["progress"]["total"] == 7
    assert op["file"]["state"] == "ready" and op["file"]["media_type"] == "application/zip"
    f = await admin.get(f"/api/operations/{op['id']}/file")
    assert f.status_code == 200
    direct = await admin.get("/api/config-backups/export.zip")
    assert direct.status_code == 200 and "x-netmon-truncated" not in direct.headers
    bg = zipfile.ZipFile(io.BytesIO(f.content))
    dz = zipfile.ZipFile(io.BytesIO(direct.content))
    assert bg.namelist() == dz.namelist()
    assert "sw.cfg" in bg.namelist() and len(bg.namelist()) == 7
    for n in bg.namelist():
        assert bg.read(n) == dz.read(n)
    assert op["file"]["name"].startswith("netmon-configs-") and op["file"]["name"].endswith(".zip")
    async with rt.sessionmaker() as s:
        n = (
            await s.execute(text("SELECT count(*) FROM audit_log WHERE action = 'config.export'"))
        ).scalar_one()
    assert n == 2  # one per file: the background one and the direct one


async def test_config_zip_direct_limit_header(
    rt: Runtime, admin: httpx.AsyncClient, feats: Any
) -> None:
    feats(config_backup=True)
    await _configs(rt, admin, 3)
    r = await admin.put("/api/settings", json={"config_export_direct_max_devices": 2})
    assert r.status_code == 200, r.text
    direct = await admin.get("/api/config-backups/export.zip")
    assert direct.headers.get("x-netmon-truncated") == "true"
    # [1.9.0 merge] plus [next]'s NETMON-EXPORT-INCOMPLETE.txt in a cut archive
    assert sorted(zipfile.ZipFile(io.BytesIO(direct.content)).namelist())[0] == (
        "NETMON-EXPORT-INCOMPLETE.txt"
    )
    assert len(zipfile.ZipFile(io.BytesIO(direct.content)).namelist()) == 3
    est = await admin.post(
        "/api/operations/estimate", json={"kind": "export.config_zip", "params": {}}
    )
    assert est.json() == {"rows": 3, "direct_max": 2, "direct": False}
    # [1.9.0] the direct ZIP is built in memory: the max is the measured safe size (10 000)
    r = await admin.put("/api/settings", json={"config_export_direct_max_devices": 10_001})
    assert r.status_code == 422, r.text
    r = await admin.put("/api/settings", json={"config_export_direct_max_devices": 10_000})
    assert r.status_code == 200, r.text
    assert r.json()["config_export_direct_max_devices"] == 10_000


async def test_ports_csv_background_any_role(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    d = await make_device(admin, name="edge 1", host="127.0.31.1")
    r = await start(viewer, "export.ports_csv", {"device_id": d["id"]})
    assert r.status_code == 202, r.text
    op = await wait_done(viewer, r.json()["operation"]["id"])
    assert op["state"] == "succeeded", op
    assert op["file"]["name"] == "ports-edge_1.csv"
    f = await viewer.get(f"/api/operations/{op['id']}/file")
    direct = await viewer.get(f"/api/devices/{d['id']}/ports.csv")
    assert f.status_code == 200 and f.content == direct.content
    assert f.content.startswith("﻿".encode())
    r = await start(viewer, "export.ports_csv", {"device_id": 999999})
    assert r.status_code == 404


@requires_db
async def test_file_download_releases_the_db_session_before_streaming(
    rt: Runtime, admin: httpx.AsyncClient, feats: Any, monkeypatch: Any
) -> None:
    """A slow GB-scale download must not hold a pooled connection for the whole transfer: the
    request's session is closed before the FileResponse starts sending."""
    from sqlalchemy.ext.asyncio import AsyncSession

    import netmon.api.operations as ops_api

    feats(config_backup=True, audit=True)
    await _configs(rt, admin, 2)
    r = await start(admin, "export.config_zip", {"group_id": None})
    assert r.status_code == 202, r.text
    op = await wait_done(admin, r.json()["operation"]["id"])
    assert op["state"] == "succeeded", op

    order: list[str] = []
    real_close = AsyncSession.close
    real_file = ops_api.FileResponse

    async def close(self: AsyncSession) -> None:
        order.append("close")
        await real_close(self)

    def file_response(*a: Any, **kw: Any) -> Any:
        order.append("file")
        return real_file(*a, **kw)

    monkeypatch.setattr(AsyncSession, "close", close)
    monkeypatch.setattr(ops_api, "FileResponse", file_response)
    f = await admin.get(f"/api/operations/{op['id']}/file")
    assert f.status_code == 200
    assert "file" in order and "close" in order[: order.index("file")], order
