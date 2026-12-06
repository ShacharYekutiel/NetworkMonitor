"""[1.8.1] `egress_allow_loopback_auto`: why the upgrade (migration 0028) turned
`egress_allow_loopback` on, for the Settings notice. Written in the same branch, structured
(kind + host:port, no user info), read-only, cleared when an admin saves the setting, absent on
new installations and upgrades that did not need it; admin only."""

from __future__ import annotations

import importlib
import json
import re
import secrets
from typing import Any

import asyncpg
import httpx
import pytest

from netmon.db import timescale
from netmon.db.engine import make_engine
from netmon.db.migrate import run_migrations
from netmon.services import secretbox
from tests.conftest import TEST_DATABASE_URL, _plain, db_url_for, requires_db
from tests.test_migrations import _alembic

KEY = "egress_allow_loopback_auto"
m28 = importlib.import_module("netmon.migrations.versions.0028_security_181")


def test_loopback_targets_structured_without_user_info() -> None:
    got = m28.loopback_targets(
        {"host": "localhost", "port": 25},
        {
            "servers": ["admin:S3cret@127.0.0.1:389", "[::1]", "dc1.example.invalid"],
            "security": "ldaps",
        },
        [
            {"name": "siem", "host": "user:pw@127.0.0.2", "port": 514},
            {"name": "far", "host": "10.1.1.1", "port": 514},
        ],
    )
    assert [{k: t[k] for k in ("kind", "host")} for t in got] == [
        {"kind": "smtp", "host": "localhost:25"},
        {"kind": "ldap", "host": "127.0.0.1:389"},
        {"kind": "ldap", "host": "[::1]:636"},
        {"kind": "siem", "host": "127.0.0.2:514"},
    ]
    assert "S3cret" not in json.dumps(got) and "pw@" not in json.dumps(got)
    assert m28.loopback_targets({"host": "10.0.0.5", "port": 25}, None, None) == []


@requires_db
@pytest.mark.parametrize("mode", ["timescale", "fallback"])
@pytest.mark.parametrize("case", ["loopback", "remote", "new_install"])
async def test_migration_0028_writes_the_notice(mode: str, case: str, rt: Any) -> None:
    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    key = secrets.token_urlsafe(48)
    name = f"netmon_test_m28a_{secrets.token_hex(3)}"
    admin = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await admin.execute(f'CREATE DATABASE "{name}"')
    engine = make_engine(db_url_for(name).replace("postgresql://", "postgresql+asyncpg://"))
    url = _plain(db_url_for(name))
    saved = secretbox.state()
    try:
        await run_migrations(engine, secret_key=key, target="0027")
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        conn = await asyncpg.connect(url)
        try:
            smtp_host = "10.0.0.5" if case == "remote" else "localhost"
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES ('smtp', $1::jsonb)",
                json.dumps({"host": smtp_host, "port": 587}),
            )
            await conn.execute(
                "INSERT INTO settings (key, value) VALUES ('siem_targets', $1::jsonb)",
                json.dumps([{"name": "s", "host": "u:p@127.0.0.1", "port": 6514}]),
            )
            if case == "remote":  # no loopback target at all
                await conn.execute(
                    "UPDATE settings SET value = '[]'::jsonb WHERE key = 'siem_targets'"
                )
            if case != "new_install":
                await conn.execute(
                    "INSERT INTO users (username, password_hash, role, language, is_active, "
                    "token_version) VALUES ('admin', 'x', 'admin', 'en', true, 0)"
                )
        finally:
            await conn.close()

        async def rows() -> dict[str, Any]:
            c = await asyncpg.connect(url)
            try:
                return {
                    r["key"]: json.loads(r["value"])
                    for r in await c.fetch("SELECT key, value FROM settings")
                }
            finally:
                await c.close()

        await run_migrations(engine, secret_key=key)  # up
        s = await rows()
        if case == "loopback":
            assert s["egress_allow_loopback"] is True
            auto = s[KEY]
            assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", auto["at"])
            assert auto["targets"] == [
                {"kind": "smtp", "host": "localhost:587"},
                {"kind": "siem", "host": "127.0.0.1:6514"},
            ]
            assert "u:p" not in json.dumps(auto)
        else:
            assert KEY not in s and "egress_allow_loopback" not in s
        async with engine.connect() as c:  # down: nothing to undo
            await c.run_sync(lambda sc: _alembic(sc, "downgrade", "0027"))
            await c.commit()
        assert await rows() == s
        await run_migrations(engine, secret_key=key)  # up again: unchanged (same time too)
        assert await rows() == s
    finally:
        secretbox.restore(saved)
        await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


@requires_db
async def test_read_only_cleared_on_save_admin_only(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    from netmon.services import settings as settings_svc

    assert (await admin.get("/api/settings")).json()[KEY] is None  # new installation
    notice = {"at": "2026-12-02T10:00:00Z", "targets": [{"kind": "smtp", "host": "localhost:25"}]}
    async with rt.sessionmaker() as s:
        await settings_svc.put(s, KEY, notice)
        await settings_svc.put(s, "egress_allow_loopback", True)
        await s.commit()
    assert (await admin.get("/api/settings")).json()[KEY] == notice
    # viewers never see it (the settings endpoint is admin-only; the public one lacks it)
    assert (await viewer.get("/api/settings")).status_code == 403
    assert KEY not in (await viewer.get("/api/settings/public")).json()
    # read-only: a PUT of the key is ignored; saving other keys keeps it
    r = await admin.put("/api/settings", json={KEY: None, "retention_days": 30})
    assert r.status_code == 200 and r.json()[KEY] == notice
    # saving the setting (either value) clears it
    r = await admin.put("/api/settings", json={"egress_allow_loopback": True})
    assert r.status_code == 200 and r.json()[KEY] is None
    async with rt.sessionmaker() as s:
        await settings_svc.put(s, KEY, notice)
        await s.commit()
    r = await admin.put("/api/settings", json={"egress_allow_loopback": False})
    assert r.json()[KEY] is None and r.json()["egress_allow_loopback"] is False
