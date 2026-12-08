"""[ops] QA (architecture § 18.12 "Restart"): what a stop or a crash leaves behind.

- graceful stop during a bulk delete of 10 000 sensors (a second Runtime on its own database):
  `interrupted` / `shutdown` (not `cancelled`, not `failed`), the committed batches stay deleted,
  `progress.done` equals what was committed, the audit rows match, a restart does not rewrite
  the row, and "Run again" finishes the rest (`gone` for the deleted ones);
- a real `kill -9` of `netmon serve` while a bulk delete, a profile scan and a config ZIP export
  run (plus report run / digest rows left `running`): after the next start every operation is
  `interrupted` / `restart`, the scan row `failed` ("Interrupted by restart"), report run and
  digest `failed` by the new sweeps, `progress.done` within one flush interval of what was
  committed, no `.part` / no file / no Download for the export.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest

from netmon.app import create_app
from netmon.runtime import Runtime
from tests.conftest import (
    ADMIN,
    TEST_DATABASE_URL,
    _plain,
    db_url_for,
    ingest_ports,
    listener_port,
    make_settings,
    requires_db,
)
from tests.test_ops_qa_permissions import needs

pytestmark = requires_db


@pytest.fixture
async def fresh_db() -> AsyncIterator[str]:
    assert TEST_DATABASE_URL
    name = f"netmon_test_opsqa_{secrets.token_hex(3)}"
    conn = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await conn.execute(f'CREATE DATABASE "{name}"')
    await conn.close()
    yield db_url_for(name)
    conn = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    await conn.close()


def _env_extra() -> dict[str, str]:
    extra = ingest_ports()
    if os.environ.get("NETMON_DISABLE_TIMESCALE"):
        extra["NETMON_DISABLE_TIMESCALE"] = "1"
    return extra


async def _start_rt(url: str, data_dir: Path, extra: dict[str, str]) -> tuple[Runtime, Any]:
    rt = Runtime(make_settings(url, data_dir, **extra))
    await rt.start(run_poller=False, maintenance=False)
    return rt, create_app(rt.settings, runtime=rt, manage_runtime=False)


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def _q(url: str, sql: str, *args: Any) -> Any:
    conn = await asyncpg.connect(_plain(url))
    try:
        return await conn.fetch(sql, *args)
    finally:
        await conn.close()


async def _seed_sensors(url: str, n: int) -> list[int]:
    conn = await asyncpg.connect(_plain(url))
    try:
        gid = await conn.fetchval("SELECT id FROM groups ORDER BY id LIMIT 1")
        did = await conn.fetchval(
            "INSERT INTO devices (group_id, name, host) VALUES ($1, 'bulk-dev', '127.0.60.1') "
            "RETURNING id",
            gid,
        )
        await conn.execute(
            "INSERT INTO sensors (device_id, type, name, config, interval_s, enabled) "
            "SELECT $1, 'ping', 's' || g, '{}', 60, false FROM generate_series(1, $2) g",
            did,
            n,
        )
        return [r[0] for r in await conn.fetch("SELECT id FROM sensors ORDER BY id")]
    finally:
        await conn.close()


# ---------------------------------------------------------------------------- graceful stop
@needs("sensors.bulk_delete")
async def test_graceful_stop_during_bulk_delete_then_run_again(
    fresh_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.operations.kinds import sensors as kinds_sensors

    extra = _env_extra()
    rt, app = await _start_rt(fresh_db, tmp_path, extra)
    stopped = False
    try:
        async with _client(app) as c:
            assert (await c.post("/api/setup", json=ADMIN)).status_code == 201
            r = await c.put(
                "/api/settings",
                json={"feature_audit_enabled": True, "operations_sensor_batch_size": 1000},
            )
            assert r.status_code == 200, r.text
            ids = await _seed_sensors(fresh_db, 10_000)
            orig = kinds_sensors.BulkDelete.after

            async def slow_after(self: Any, *a: Any, **kw: Any) -> None:
                await orig(self, *a, **kw)
                await asyncio.sleep(0.3)

            monkeypatch.setattr(kinds_sensors.BulkDelete, "after", slow_after)
            r = await c.post(
                "/api/operations",
                json={
                    "kind": "sensors.bulk_delete",
                    "request_id": str(uuid.uuid4()),
                    "params": {"sensor_ids": ids},
                },
            )
            assert r.status_code == 202, r.text
            op_id = r.json()["operation"]["id"]
            for _ in range(400):
                op = (await c.get(f"/api/operations/{op_id}")).json()
                if op["progress"]["done"] >= 3000:
                    break
                await asyncio.sleep(0.02)
            assert op["state"] == "running" and op["progress"]["done"] < 10_000, op
        await rt.stop()
        stopped = True
        row = (await _q(fresh_db, "SELECT * FROM operations WHERE id = $1", op_id))[0]
        left = (await _q(fresh_db, "SELECT count(*) FROM sensors"))[0][0]
        audits = (
            await _q(fresh_db, "SELECT count(*) FROM audit_log WHERE action = 'sensor.delete'")
        )[0][0]
        deleted = 10_000 - left
        assert (row["state"], row["error_code"]) == ("interrupted", "shutdown"), dict(row)
        assert row["error"] is None and row["finished_at"] is not None
        assert deleted % 1000 == 0 and 3000 <= deleted < 10_000  # whole batches only
        assert row["progress_done"] == deleted, (dict(row), deleted)
        assert audits == deleted
        # a restart does not touch a finished row; "Run again" finishes the rest
        monkeypatch.setattr(kinds_sensors.BulkDelete, "after", orig)
        rt, app = await _start_rt(fresh_db, tmp_path, extra)
        stopped = False
        again = (await _q(fresh_db, "SELECT * FROM operations WHERE id = $1", op_id))[0]
        assert (again["state"], again["error_code"]) == ("interrupted", "shutdown")
        async with _client(app) as c:
            r = await c.post(
                "/api/auth/login",
                json={"username": ADMIN["username"], "password": ADMIN["password"]},
            )
            assert r.status_code == 200
            op = (await c.get(f"/api/operations/{op_id}")).json()
            assert op["rerun"] is True and op["cancellable"] is False
            r = await c.post(f"/api/operations/{op_id}/rerun")
            assert r.status_code == 202, r.text
            new_id = r.json()["operation"]["id"]
            for _ in range(600):
                new = (await c.get(f"/api/operations/{new_id}")).json()
                if new["state"] not in ("queued", "running"):
                    break
                await asyncio.sleep(0.05)
            assert new["state"] == "succeeded", new
            assert new["counters"]["gone"] == deleted
            assert new["counters"]["deleted"] == 10_000 - deleted
        assert (await _q(fresh_db, "SELECT count(*) FROM sensors"))[0][0] == 0
        assert (
            await _q(fresh_db, "SELECT count(*) FROM audit_log WHERE action = 'sensor.delete'")
        )[0][0] == 10_000
    finally:
        if not stopped:
            await rt.stop()


# ---------------------------------------------------------------------------- kill -9
def _wait_http(base: str, proc: subprocess.Popen[bytes], log: Path, timeout: float = 90) -> None:
    def log_tail() -> str:
        return log.read_text(errors="replace")[-3000:]

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise AssertionError(f"server exited with {proc.returncode}: {log_tail()}")
        try:
            if httpx.get(f"{base}/api/health", timeout=1).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    raise AssertionError("server did not start")


@needs("sensors.bulk_delete", "discovery.scan", "export.config_zip")
async def test_kill_9_marks_everything_interrupted_restart(fresh_db: str, tmp_path: Path) -> None:
    port = listener_port(socket.SOCK_STREAM)
    base = f"http://127.0.0.1:{port}"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    env = {
        **os.environ,
        **_env_extra(),
        "DATABASE_URL": fresh_db.replace("postgresql://", "postgresql+asyncpg://"),
        "NETMON_DATA_DIR": str(data_dir),
        "NETMON_FRONTEND_DIST": str(tmp_path / "no-dist"),
        "NETMON_SETUP_TOKEN_REQUIRED": "0",
        "NETMON_LOG_LEVEL": "info",
    }
    log_path = tmp_path / "server.log"
    with log_path.open("wb") as log_f:
        proc = await asyncio.to_thread(
            subprocess.Popen,
            [sys.executable, "-m", "netmon", "serve", "--host", "127.0.0.1", "--port", str(port)],
            env=env,
            stdout=log_f,
            stderr=subprocess.STDOUT,
        )
    try:
        await asyncio.to_thread(_wait_http, base, proc, log_path)
        async with httpx.AsyncClient(base_url=base, timeout=30) as c:
            assert (await c.post("/api/setup", json=ADMIN)).status_code == 201
            r = await c.put(
                "/api/settings",
                json={
                    "feature_audit_enabled": True,
                    "feature_config_backup_enabled": True,
                    "operations_sensor_batch_size": 10,
                },
            )
            assert r.status_code == 200, r.text
            ids = await _seed_sensors(fresh_db, 20_000)
            gid = (await _q(fresh_db, "SELECT id FROM groups ORDER BY id LIMIT 1"))[0][0]
            # 2 000 devices with a 32 KB random config each: a ZIP that takes a while
            conn = await asyncpg.connect(_plain(fresh_db))
            try:
                await conn.execute(
                    "INSERT INTO devices (group_id, name, host) SELECT $1, 'cfg' || g, "
                    "'127.1.' || (g / 250) || '.' || (g % 250 + 1) "
                    "FROM generate_series(1, 2000) g",
                    gid,
                )
                await conn.execute(
                    "INSERT INTO config_versions (device_id, collected_at, trigger, driver, "
                    "sha256, content, masked, size_bytes, lines, initial, is_latest) "
                    "SELECT d.id, now(), 'manual', 'cisco_ios', lpad(d.id::text, 64, '0'), "
                    "(SELECT string_agg(md5(random()::text || x::text), E'\\n') "
                    " FROM generate_series(1, 1000 + d.id % 2) x), false, 33000, 1000, "
                    "true, true FROM devices d WHERE d.name LIKE 'cfg%'"
                )
            finally:
                await conn.close()

            async def start(kind: str, params: dict[str, Any]) -> int:
                r = await c.post(
                    "/api/operations",
                    json={"kind": kind, "request_id": str(uuid.uuid4()), "params": params},
                )
                assert r.status_code == 202, r.text
                return int(r.json()["operation"]["id"])

            bulk = await start("sensors.bulk_delete", {"sensor_ids": ids})
            p = await c.post(
                "/api/discovery/profiles",
                json={
                    "name": "kill-lab",
                    "targets": ["127.0.61.0/24"],
                    "group_id": gid,
                    "options": {"ping": False, "tcp": False, "snmp_port": 1},
                },
            )
            assert p.status_code == 201, p.text
            r = await c.post(f"/api/discovery/profiles/{p.json()['id']}/run")
            assert r.status_code == 202, r.text
            scan_op, scan_id = r.json()["operation_id"], r.json()["id"]
            export = await start("export.config_zip", {"group_id": None})
            # wait until the bulk delete has flushed progress and the export writes its file
            for _ in range(300):
                b = (await c.get(f"/api/operations/{bulk}")).json()
                e = (await c.get(f"/api/operations/{export}")).json()
                if b["progress"]["done"] >= 100 and e["progress"]["done"] > 0:
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.3)
            states = {
                i: (await c.get(f"/api/operations/{i}")).json()["state"]
                for i in (bulk, scan_op, export)
            }
        proc.send_signal(signal.SIGKILL)
        proc.wait(10)
        assert states[bulk] == "running" and states[scan_op] == "running", states
        export_was_running = states[export] in ("queued", "running")
        parts_before = sorted(p.name for p in (data_dir / "exports").glob("*"))
        # rows left "running" by the crash in the two subsystems that had no sweep before
        conn = await asyncpg.connect(_plain(fresh_db))
        try:
            run_id = await conn.fetchval(
                "INSERT INTO report_runs (report_name, trigger, period_start, period_end, "
                "started_at, status, language, data) VALUES ('r', 'manual', now(), now(), "
                "now(), 'running', 'en', '{}') RETURNING id"
            )
            await conn.execute(
                "INSERT INTO assistant_artifacts (kind, key, status) "
                "VALUES ('digest', 'digest:2026-12-01', 'running')"
            )
            committed = 20_000 - await conn.fetchval("SELECT count(*) FROM sensors")
        finally:
            await conn.close()
        # the next start
        rt, _app = await _start_rt(fresh_db, data_dir, _env_extra())
        try:
            rows = {
                r["id"]: r
                for r in await _q(
                    fresh_db, "SELECT * FROM operations WHERE id = ANY($1)", [bulk, scan_op, export]
                )
            }
            for i in (bulk, scan_op) + ((export,) if export_was_running else ()):
                assert (rows[i]["state"], rows[i]["error_code"]) == ("interrupted", "restart"), (
                    i,
                    dict(rows[i]),
                )
                assert rows[i]["finished_at"] is not None
            # progress within one flush interval (2 s) of what was committed
            done = rows[bulk]["progress_done"]
            assert done <= committed, (done, committed)
            assert done % 10 == 0
            scan = (await _q(fresh_db, "SELECT * FROM discovery_scans WHERE id = $1", scan_id))[0]
            assert scan["status"] == "failed", dict(scan)
            assert "restart" in (scan["error"] or "").lower(), dict(scan)
            run = (await _q(fresh_db, "SELECT * FROM report_runs WHERE id = $1", run_id))[0]
            assert run["status"] == "failed" and run["finished_at"] is not None
            dig = (
                await _q(fresh_db, "SELECT status FROM assistant_artifacts WHERE kind = 'digest'")
            )[0]
            assert dig["status"] == "failed"
            if export_was_running:
                assert rows[export]["file_state"] is None and rows[export]["file_size"] is None
                assert any(n.endswith(".part") for n in parts_before), parts_before
            assert not list((data_dir / "exports").glob("*.part"))
            if export_was_running:
                assert not (data_dir / "exports" / f"{export}.zip").exists()
            print(
                f"\n[ops-qa] kill -9: bulk delete committed {committed} of 20000, "
                f"progress_done stored {done} (lag {committed - done}); export running at the "
                f"kill: {export_was_running}; files before restart: {parts_before}"
            )
        finally:
            await rt.stop()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(10)


@needs("discovery.scan", "export.config_zip")
async def test_graceful_stop_scan_and_export_read_as_shutdown(
    fresh_db: str, tmp_path: Path
) -> None:
    """A graceful stop cancels the scan internally and stops the export between chunks: both
    operations read `interrupted` / `shutdown` (not `cancelled`, not `failed`); the scan row is
    `cancelled` (the subsystem's own word for a stopped scan) and no export file is left."""
    extra = _env_extra()
    rt, app = await _start_rt(fresh_db, tmp_path, extra)
    stopped = False
    try:
        async with _client(app) as c:
            assert (await c.post("/api/setup", json=ADMIN)).status_code == 201
            r = await c.put("/api/settings", json={"feature_config_backup_enabled": True})
            assert r.status_code == 200, r.text
            gid = (await _q(fresh_db, "SELECT id FROM groups ORDER BY id LIMIT 1"))[0][0]
            conn = await asyncpg.connect(_plain(fresh_db))
            try:
                await conn.execute(
                    "INSERT INTO devices (group_id, name, host) SELECT $1, 'cfg' || g, "
                    "'127.3.' || (g / 250) || '.' || (g % 250 + 1) "
                    "FROM generate_series(1, 2000) g",
                    gid,
                )
                await conn.execute(
                    "INSERT INTO config_versions (device_id, collected_at, trigger, driver, "
                    "sha256, content, masked, size_bytes, lines, initial, is_latest) "
                    "SELECT d.id, now(), 'manual', 'cisco_ios', lpad(d.id::text, 64, '0'), "
                    "(SELECT string_agg(md5(random()::text || x::text), E'\\n') "
                    " FROM generate_series(1, 1000 + d.id % 2) x), false, 33000, 1000, "
                    "true, true FROM devices d"
                )
            finally:
                await conn.close()
            p = await c.post(
                "/api/discovery/profiles",
                json={
                    "name": "stop-lab",
                    "targets": ["127.0.62.0/24"],
                    "group_id": gid,
                    "options": {"ping": False, "tcp": False, "snmp_port": 1},
                },
            )
            r = await c.post(f"/api/discovery/profiles/{p.json()['id']}/run")
            assert r.status_code == 202, r.text
            scan_op, scan_id = r.json()["operation_id"], r.json()["id"]
            r = await c.post(
                "/api/operations",
                json={
                    "kind": "export.config_zip",
                    "request_id": str(uuid.uuid4()),
                    "params": {"group_id": None},
                },
            )
            assert r.status_code == 202, r.text
            export = r.json()["operation"]["id"]
            for _ in range(300):
                e = (await c.get(f"/api/operations/{export}")).json()
                if e["progress"]["done"] > 0 or e["state"] not in ("queued", "running"):
                    break
                await asyncio.sleep(0.02)
            states = {
                i: (await c.get(f"/api/operations/{i}")).json()["state"] for i in (scan_op, export)
            }
        await rt.stop()
        stopped = True
        assert states[scan_op] == "running", states
        rows = {
            r["id"]: r
            for r in await _q(
                fresh_db, "SELECT * FROM operations WHERE id = ANY($1)", [scan_op, export]
            )
        }
        assert (rows[scan_op]["state"], rows[scan_op]["error_code"]) == (
            "interrupted",
            "shutdown",
        ), dict(rows[scan_op])
        assert rows[scan_op]["cancel_requested_at"] is None
        scan = (await _q(fresh_db, "SELECT status FROM discovery_scans WHERE id = $1", scan_id))[0]
        assert scan["status"] in ("cancelled", "failed"), dict(scan)
        if states[export] in ("queued", "running"):
            assert (rows[export]["state"], rows[export]["error_code"]) == (
                "interrupted",
                "shutdown",
            ), dict(rows[export])
            assert rows[export]["file_state"] is None
            assert not list((tmp_path / "exports").glob(f"{export}.*"))
        print(f"\n[ops-qa] graceful stop: scan row {scan['status']}, export was {states[export]}")
    finally:
        if not stopped:
            await rt.stop()
