"""[ops] QA (architecture § 18.7 / § 18.12 "Exports"): background export files.

- modes: the exports directory `0700`, every file `0600`, `.part` while writing;
- never `/tmp`: every `tempfile` entry point raises during the exports, and the code has no
  reference to it;
- disk limits: `409 export_space` at start (both limits, `details` as documented, no row) and
  mid-file (`exports_max_total_mb` passed while writing: `failed` / `export_space`, the `.part`
  removed, no Download);
- expiry: `410 export_expired` exactly at `file.expires_at` (before the hourly run), then the
  hourly run deletes the file; `410 export_missing` for a file deleted by hand; orphan cleanup;
- download headers, RFC 5987 file name, the content equals the direct download;
- estimate at the direct limit boundary; the direct ZIP above its limit says
  `X-Netmon-Truncated`; a queued export cancelled before it starts leaves no file.
"""

from __future__ import annotations

import asyncio
import io
import os
import stat
import tempfile
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db
from tests.test_ops_qa_permissions import needs, op_count, start, wait_done

pytestmark = requires_db


@pytest.fixture
async def fast(rt: Runtime) -> AsyncIterator[None]:
    svc = rt.operations
    saved = (svc.flush_interval_s, svc.frame_interval_s, svc.exports_concurrency)
    svc.flush_interval_s, svc.frame_interval_s = 0.2, 0.05
    svc.store.ensure()
    svc.store.sweep((), parts=True)  # files of earlier tests (their rows were truncated)
    yield
    await rt.drain()
    for h in svc.live_handles():
        await h.finish("failed")
    svc.flush_interval_s, svc.frame_interval_s, svc.exports_concurrency = saved
    svc.store.configure(5120, 1024)


async def configs(rt: Runtime, admin: httpx.AsyncClient, n: int, kb: int = 1) -> None:
    """`n` devices with a stored config of about `kb` KB of random hex each."""
    root = (await admin.get("/api/groups", params={"parent_id": "root"})).json()["items"][0]
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO devices (group_id, name, host) SELECT :g, 'cfg' || lpad(g::text, 5, "
                "'0'), '127.2.' || (g / 250) || '.' || (g % 250 + 1) "
                "FROM generate_series(1, :n) g"
            ),
            {"g": root["id"], "n": n},
        )
        await s.execute(
            text(
                "INSERT INTO config_versions (device_id, collected_at, trigger, driver, sha256, "
                "content, masked, size_bytes, lines, initial, is_latest) "
                "SELECT d.id, now(), 'manual', 'cisco_ios', lpad(d.id::text, 64, '0'), "
                "(SELECT string_agg(md5(random()::text || x::text || d.id::text), E'\\n') "
                " FROM generate_series(1, :k) x), false, 33 * :k, :k, true, true "
                "FROM devices d WHERE d.name LIKE 'cfg%'"
            ),
            {"k": max(1, kb * 1024 // 33)},
        )
        await s.commit()


def exports_dir(rt: Runtime) -> Path:
    return Path(rt.operations.store.root)


async def file_row(rt: Runtime, op_id: int) -> Any:
    async with rt.sessionmaker() as s:
        return (await s.execute(text("SELECT * FROM operations WHERE id = :i"), {"i": op_id})).one()


# ---------------------------------------------------------------------------- modes, /tmp
def test_no_tempfile_in_the_export_code() -> None:
    root = Path(__file__).resolve().parents[1] / "netmon" / "operations"
    for p in root.rglob("*.py"):
        src = p.read_text(encoding="utf-8")
        assert "import tempfile" not in src and "from tempfile" not in src, p
        assert '"/tmp' not in src and "'/tmp" not in src, p


@needs("export.config_zip", "export.ports_csv")
async def test_modes_and_no_tmp(
    rt: Runtime,
    admin: httpx.AsyncClient,
    viewer: httpx.AsyncClient,
    feats: Any,
    fast: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    feats(config_backup=True)
    await configs(rt, admin, 30)
    dev = await make_device(admin, name="אדג׳-1 edge", host="127.0.90.1")
    ascii_dev = await make_device(admin, name="edge 2", host="127.0.90.2")

    def no_tmp(*a: Any, **kw: Any) -> Any:
        raise AssertionError("tempfile used by an export")

    for name in (
        "mkstemp",
        "mkdtemp",
        "NamedTemporaryFile",
        "TemporaryFile",
        "SpooledTemporaryFile",
        "TemporaryDirectory",
    ):
        monkeypatch.setattr(tempfile, name, no_tmp)
    r = await start(admin, "export.config_zip", group_id=None)
    assert r.status_code == 202, r.text
    z = await wait_done(admin, r.json()["operation"]["id"])
    r = await start(viewer, "export.ports_csv", device_id=dev["id"])
    assert r.status_code == 202, r.text
    p = await wait_done(viewer, r.json()["operation"]["id"])
    assert z["state"] == "succeeded" and p["state"] == "succeeded", (z, p)
    monkeypatch.undo()
    d = exports_dir(rt)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    files = sorted(d.iterdir())
    assert {f.name for f in files} >= {f"{z['id']}.zip", f"{p['id']}.csv"}
    for f in files:
        assert stat.S_IMODE(f.stat().st_mode) == 0o600, f
        assert not f.name.endswith(".part")
    assert z["file"]["size"] == (d / f"{z['id']}.zip").stat().st_size
    # headers of the download; non-ASCII names in RFC 5987 form; = the direct download
    r = await viewer.get(f"/api/operations/{p['id']}/file")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert int(r.headers["content-length"]) == len(r.content) == p["file"]["size"]
    assert r.headers["content-type"].startswith("text/csv")
    cd = r.headers["content-disposition"]
    assert cd.startswith('attachment; filename="') and "filename*=UTF-8''" in cd, cd
    # same content as the direct download (an ASCII name: see the xfail test below)
    r = await start(viewer, "export.ports_csv", device_id=ascii_dev["id"])
    pa = await wait_done(viewer, r.json()["operation"]["id"])
    bg = await viewer.get(f"/api/operations/{pa['id']}/file")
    direct = await viewer.get(f"/api/devices/{ascii_dev['id']}/ports.csv")
    assert direct.status_code == 200 and bg.content == direct.content
    assert bg.headers["content-disposition"] == direct.headers["content-disposition"]
    # any number of downloads until it expires
    assert (await viewer.get(f"/api/operations/{p['id']}/file")).status_code == 200


async def test_direct_ports_csv_non_ascii_device_name(admin: httpx.AsyncClient) -> None:
    dev = await make_device(admin, name="מתג-ראשי", host="127.0.90.3")
    r = await admin.get(f"/api/devices/{dev['id']}/ports.csv")
    assert r.status_code == 200
    assert "filename*=UTF-8''" in r.headers["content-disposition"]


# ---------------------------------------------------------------------------- disk limits
@needs("export.config_zip")
async def test_export_space_at_start(
    rt: Runtime, admin: httpx.AsyncClient, feats: Any, fast: None
) -> None:
    feats(config_backup=True)
    await configs(rt, admin, 3)
    n0 = await op_count(rt)
    r = await admin.put("/api/settings", json={"exports_min_free_mb": 10_000_000})
    assert r.status_code == 200, r.text
    try:
        r = await start(admin, "export.config_zip", group_id=None)
        assert r.status_code == 409, r.text
        err = r.json()["error"]
        assert err["code"] == "export_space"
        (det,) = err["details"]
        assert set(det) == {"limit", "used_mb", "free_mb", "limit_mb"}
        assert det["limit"] == "min_free_mb" and det["limit_mb"] == 10_000_000
        lim = (await admin.get("/api/operations/limits")).json()["exports"]["usage"]
        assert lim["min_free_mb"] == 10_000_000 and lim["free_mb"] >= 0
    finally:
        await admin.put("/api/settings", json={"exports_min_free_mb": 1024})
    # max total: a file already on disk (a ready export) uses up a 10 MB quota
    r = await start(admin, "export.config_zip", group_id=None)
    ok = await wait_done(admin, r.json()["operation"]["id"])
    big = exports_dir(rt) / f"{ok['id']}.zip"
    with big.open("ab") as f:
        f.write(os.urandom(11 * 1024 * 1024))
    r = await admin.put("/api/settings", json={"exports_max_total_mb": 10})
    try:
        r = await start(admin, "export.config_zip", group_id=None)
        assert r.status_code == 409 and r.json()["error"]["code"] == "export_space", r.text
        assert r.json()["error"]["details"][0]["limit"] == "max_total_mb"
        assert r.json()["error"]["details"][0]["used_mb"] >= 11
        assert "exports_max_total_mb" in r.json()["error"]["message"]
    finally:
        await admin.put("/api/settings", json={"exports_max_total_mb": 5120})
    assert await op_count(rt) == n0 + 1  # the refused starts left no row


@needs("export.config_zip")
async def test_export_space_mid_file(
    rt: Runtime, admin: httpx.AsyncClient, feats: Any, fast: None
) -> None:
    feats(config_backup=True)
    await configs(rt, admin, 1100, kb=40)  # ~44 MB of random hex: ~24 MB zipped
    r = await admin.put("/api/settings", json={"exports_max_total_mb": 10})
    assert r.status_code == 200
    try:
        r = await start(admin, "export.config_zip", group_id=None)
        assert r.status_code == 202, r.text  # nothing used yet: starts
        op = await wait_done(admin, r.json()["operation"]["id"], timeout=120)
    finally:
        await admin.put("/api/settings", json={"exports_max_total_mb": 5120})
    assert op["state"] == "failed" and op["error_code"] == "export_space", op
    assert "exports_max_total_mb" in (op["error"] or "")
    assert op["file"] is None, op["file"]  # no Download
    assert 0 < op["counters"].get("devices", 0) < 1100
    assert list(exports_dir(rt).iterdir()) == []  # the .part is gone
    r = await admin.get(f"/api/operations/{op['id']}/file")
    assert r.status_code == 410 and r.json()["error"]["code"] == "export_missing"


# ---------------------------------------------------------------------------- expiry
@needs("export.ports_csv")
async def test_expired_missing_and_orphans(
    rt: Runtime, admin: httpx.AsyncClient, fast: None
) -> None:
    dev = await make_device(admin, name="sw-exp", host="127.0.91.1")
    ops = []
    for _ in range(3):
        r = await start(admin, "export.ports_csv", device_id=dev["id"])
        ops.append(await wait_done(admin, r.json()["operation"]["id"]))
    a, b, c = ops
    for o in ops:
        assert o["file"]["state"] == "ready" and o["file"]["expires_at"]
    # default retention 72 h after it was ready
    row = await file_row(rt, a["id"])
    hours = (row.file_expires_at - row.finished_at).total_seconds() / 3600
    assert abs(hours - 72) < 0.01
    # a: expired (before the hourly run): 410 and file.state "expired" at once
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "UPDATE operations SET file_expires_at = now() - interval '1 second' WHERE id = :i"
            ),
            {"i": a["id"]},
        )
        await s.commit()
    r = await admin.get(f"/api/operations/{a['id']}/file")
    assert r.status_code == 410 and r.json()["error"]["code"] == "export_expired"
    assert (await admin.get(f"/api/operations/{a['id']}")).json()["file"]["state"] == "expired"
    assert (exports_dir(rt) / f"{a['id']}.csv").exists()  # until the hourly run
    # b: deleted by hand
    (exports_dir(rt) / f"{b['id']}.csv").unlink()
    r = await admin.get(f"/api/operations/{b['id']}/file")
    assert r.status_code == 410 and r.json()["error"]["code"] == "export_missing"
    # an orphan file and a stray .part of no operation
    (exports_dir(rt) / "999999.csv").write_bytes(b"orphan")
    (exports_dir(rt) / "999998.zip.part").write_bytes(b"orphan")
    out = await rt.operations.purge()
    assert out["files_expired"] == 1 and out["files_orphaned"] >= 2, out
    names = {p.name for p in exports_dir(rt).iterdir()}
    assert names == {f"{c['id']}.csv"}, names
    row = await file_row(rt, a["id"])
    assert row.file_state == "expired"
    r = await admin.get(f"/api/operations/{a['id']}/file")
    assert r.status_code == 410 and r.json()["error"]["code"] == "export_expired"
    assert (await admin.get(f"/api/operations/{c['id']}/file")).status_code == 200
    # the retention run of services/retention.py reports the operations keys
    from netmon.services import retention

    res = await retention.run_once(rt)
    for key in ("operations", "operation_files_expired", "operation_files_orphaned"):
        assert key in res and isinstance(res[key], int), (key, res)


# ---------------------------------------------------------------------------- estimate
@needs("export.config_zip")
async def test_estimate_boundary_and_direct_truncation(
    rt: Runtime, admin: httpx.AsyncClient, feats: Any, fast: None
) -> None:
    feats(config_backup=True)
    await configs(rt, admin, 5)

    async def est() -> dict[str, Any]:
        r = await admin.post(
            "/api/operations/estimate", json={"kind": "export.config_zip", "params": {}}
        )
        assert r.status_code == 200, r.text
        return r.json()

    for limit, direct in ((5, True), (4, False), (6, True)):
        await admin.put("/api/settings", json={"config_export_direct_max_devices": limit})
        assert await est() == {"rows": 5, "direct_max": limit, "direct": direct}
        d = await admin.get("/api/config-backups/export.zip")
        entries = zipfile.ZipFile(io.BytesIO(d.content)).namelist()
        n = len([e for e in entries if e.endswith(".cfg")])
        assert n == min(5, limit)
        # [1.9.0 merge] a cut archive also carries [next]'s note
        assert ("NETMON-EXPORT-INCOMPLETE.txt" in entries) == (not direct)
        assert (d.headers.get("x-netmon-truncated") == "true") == (not direct)
    await admin.put("/api/settings", json={"config_export_direct_max_devices": 2000})
    lim = (await admin.get("/api/operations/limits")).json()
    assert lim["exports"]["direct_max_devices"] == {"export.config_zip": 2000}
    assert lim["exports"]["retention_hours"] == 72


@needs("export.ports_csv")
async def test_queued_export_cancelled_leaves_no_file(
    rt: Runtime, admin: httpx.AsyncClient, fast: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.operations.kinds import export_ports

    dev = await make_device(admin, name="sw-q", host="127.0.92.1")
    rt.operations.exports_concurrency = 1
    gate = asyncio.Event()
    orig = export_ports.PortsCsvHandler.run

    async def slow(self: Any, ctx: Any, handle: Any, plan: Any) -> None:
        await gate.wait()
        await orig(self, ctx, handle, plan)

    monkeypatch.setattr(export_ports.PortsCsvHandler, "run", slow)
    r1 = await start(admin, "export.ports_csv", device_id=dev["id"])
    r2 = await start(admin, "export.ports_csv", device_id=dev["id"])
    a, b = r1.json()["operation"]["id"], r2.json()["operation"]["id"]
    for _ in range(100):
        if (await admin.get(f"/api/operations/{a}")).json()["state"] == "running":
            break
        await asyncio.sleep(0.02)
    q = (await admin.get(f"/api/operations/{b}")).json()
    assert q["state"] == "queued" and q["cancellable"] is True and q["file"]["state"] == "building"
    s = (await admin.get("/api/operations/summary")).json()
    assert s["running"] == 1 and s["queued"] == 1
    r = await admin.get(f"/api/operations/{b}/file")
    assert r.status_code == 409 and r.json()["error"]["code"] == "operation_not_finished"
    r = await admin.post(f"/api/operations/{b}/cancel")
    assert r.status_code == 202
    done_b = await wait_done(admin, b)
    assert done_b["state"] == "cancelled" and done_b["file"] is None
    gate.set()
    done_a = await wait_done(admin, a)
    assert done_a["state"] == "succeeded"
    names = {p.name for p in exports_dir(rt).iterdir()}
    assert names == {f"{a}.csv"}
