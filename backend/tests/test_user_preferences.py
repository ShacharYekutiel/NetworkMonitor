"""[prefs] Per-account UI preferences: `users.preferences`, `PATCH /api/auth/me`
merge semantics, whitelist validation, every role / source, isolation, no audit, migration 0022."""

from __future__ import annotations

import asyncio
import secrets
from typing import Any

import asyncpg
import httpx
import pytest
from sqlalchemy import text

from netmon.db import timescale
from netmon.db.engine import make_engine
from netmon.db.migrate import migration_head, run_migrations
from netmon.runtime import Runtime
from netmon.services import preferences as prefs
from tests.conftest import TEST_DATABASE_URL, _plain, db_url_for
from tests.conftest import requires_db as _requires_db


async def _patch(c: httpx.AsyncClient, p: Any) -> httpx.Response:
    return await c.patch("/api/auth/me", json={"preferences": p})


async def _prefs(c: httpx.AsyncClient) -> dict[str, Any]:
    r = await c.get("/api/auth/me")
    assert r.status_code == 200
    return r.json()["user"]["preferences"]


# ------------------------------------------------------------------ pure
def test_whitelist_validation() -> None:
    ok = {
        "topology.neighbors": True,
        "topology.stale": False,
        "topology.traffic": None,
        "topology.group": 7,
    }
    assert prefs.validate_patch(ok) == ok
    assert prefs.split_patch(ok) == (
        {"topology.neighbors": True, "topology.stale": False, "topology.group": 7},
        ["topology.traffic"],
    )
    for bad in (
        {"nope": True},
        {"topology.neighbors": 1},
        {"topology.neighbors": "true"},
        {"topology.group": True},
        {"topology.group": "3"},
        {"topology.group": 0},
        {"topology.group": 2**31},
        {"topology.group": 1.5},
        [],
        "x",
    ):
        with pytest.raises(ValueError):
            prefs.validate_patch(bad)
    # every key of the whitelist, valid values
    full = {
        "theme": "dark",
        "logs.live": True,
        "sensor.history_range": "7d",
        "menu.pinned": False,
        "menu.tab": "inventory",
        "tree.expanded": {"g1": False, "d22": True},
        "ports.columns": {"shown": ["status", "connIp"], "known": ["status", "connIp", "vlan"]},
        "assistant.chat_model": "anthropic.claude-sonnet-4-5:0",
        "notification_log.view": {"hidden": ["detail"], "sort": {"col": "time", "dir": "desc"}},
        "notifications.tab": "log",
        "report.button": False,
        "operations.toast": "failures",  # [ops]
        "operations.toast_own_screen": True,
        "exports.mode": "background",
        "operations.scheduled": True,
        "flows_cloud": {
            "scope": "cloud",
            "action": "reject",
            "group": "cidr",
            "breakdown_by": "eni",
        },
        "flows_saved_filters": [{"name": "heartbeat", "expr": "port = 3343"}],  # [1.10.0 search]
        "table.sensors": {"order": ["name", "status"], "widths": {"name": 240}},
        "table.syslog-top-talkers": {"widths": {}},
    }
    assert set(full) | set(ok) >= set(prefs.PREFERENCES)
    assert prefs.validate_patch(full) == full
    for bad in (
        {"theme": "blue"},
        {"sensor.history_range": "2h"},
        {"menu.tab": 1},
        {"tree.expanded": {"x1": True}},
        {"tree.expanded": {"g1": 1}},
        {"tree.expanded": {f"g{i}": True for i in range(1, 502)}},
        {"ports.columns": ["status"]},
        {"ports.columns": {"shown": ["status"]}},
        {"ports.columns": {"shown": ["a b"], "known": []}},
        {"ports.columns": {"shown": ["c"] * 41, "known": []}},
        {"assistant.chat_model": ""},
        {"assistant.chat_model": "x" * 201},
        {"assistant.chat_model": "a b"},
        {"notification_log.view": []},
        {"notifications.tab": "other"},
        {"notifications.tab": 1},
        {"report.button": "false"},
        {"report.button": 0},
        {"notification_log.view": {"other": 1}},
        {"notification_log.view": {"hidden": "time"}},
        {"notification_log.view": {"hidden": ["c"] * 41}},
        {"notification_log.view": {"hidden": ["a b"]}},
        {"notification_log.view": {"sort": {"col": "time"}}},
        {"notification_log.view": {"sort": {"col": "time", "dir": "up"}}},
        {"notification_log.view": {"sort": {"col": "1x", "dir": "asc"}}},
        {"notification_log.view": {"sort": {"col": "time", "dir": "asc", "x": 1}}},
        {"table.Sensors": {}},
        {"table.": {}},
        {"table.sensors": {"order": "name"}},
        {"table.sensors": {"widths": {"name": 10}}},
        {"table.sensors": {"widths": {"name": 240.5}}},
        {"table.sensors": {"widths": {"name": True}}},
        {"table.sensors": {"other": 1}},
        {"table.sensors": []},
    ):
        with pytest.raises(ValueError):
            prefs.validate_patch(bad)
    assert prefs.validate_stored({f"table.t{i}": {} for i in range(30)}) is None
    assert prefs.validate_stored({f"table.t{i}": {} for i in range(31)})
    assert prefs.clean(None) == {}
    assert prefs.clean({"topology.stale": False, "gone": 1, "topology.group": "x"}) == {
        "topology.stale": False
    }


# ------------------------------------------------------------------ API
@_requires_db
async def test_default_empty_and_merge_semantics(admin: httpx.AsyncClient) -> None:
    r = await admin.get("/api/auth/me")
    assert r.json()["user"]["preferences"] == {}
    r = await _patch(admin, {"topology.neighbors": True, "topology.group": 5})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["preferences"] == {"topology.neighbors": True, "topology.group": 5}
    # a partial object only touches its own keys
    r = await _patch(admin, {"topology.stale": False})
    assert r.json()["user"]["preferences"] == {
        "topology.neighbors": True,
        "topology.group": 5,
        "topology.stale": False,
    }
    # overwrite one key, remove another with null (removing an absent key is a no-op)
    r = await _patch(admin, {"topology.neighbors": False, "topology.group": None})
    assert r.json()["user"]["preferences"] == {
        "topology.neighbors": False,
        "topology.stale": False,
    }
    r = await _patch(admin, {"topology.traffic": None})
    assert r.status_code == 200
    # empty object / null / absent = no change; language alone keeps the preferences
    assert (await _patch(admin, {})).status_code == 200
    assert (await _patch(admin, None)).status_code == 200
    r = await admin.patch("/api/auth/me", json={"language": "he"})
    assert r.json()["user"]["language"] == "he"
    assert await _prefs(admin) == {"topology.neighbors": False, "topology.stale": False}
    # language and preferences together
    r = await admin.patch(
        "/api/auth/me", json={"language": "en", "preferences": {"topology.traffic": True}}
    )
    u = r.json()["user"]
    assert u["language"] == "en" and u["preferences"]["topology.traffic"] is True
    # the login response carries the caller's own preferences
    r = await admin.post("/api/auth/login", json={"username": "admin", "password": "S3cret-pass"})
    assert r.json()["user"]["preferences"]["topology.traffic"] is True


@_requires_db
async def test_whitelist_422_changes_nothing(admin: httpx.AsyncClient) -> None:
    await _patch(admin, {"topology.stale": True})
    for bad in (
        {"topology.unknown": True},
        {"colour": "dark"},
        {"topology.neighbors": "yes"},
        {"topology.neighbors": 0},
        {"topology.group": "12"},
        {"topology.group": False},
        {"topology.group": -1},
        {"topology.group": {"id": 1}},
        # one bad key rejects the whole patch
        {"topology.stale": False, "topology.bogus": 1},
        [1, 2],
        "topology.stale",
    ):
        r = await _patch(admin, bad)
        assert r.status_code == 422, (bad, r.text)
        err = r.json()["error"]
        assert err["code"] == "validation_error"
        assert err["details"][0]["loc"][:2] == ["body", "preferences"]
    # an email error in the same request also leaves the preferences untouched
    r = await admin.patch(
        "/api/auth/me", json={"email": "bad", "preferences": {"topology.stale": False}}
    )
    assert r.status_code == 422
    assert await _prefs(admin) == {"topology.stale": True}


@_requires_db
async def test_viewer_sets_own_and_users_are_isolated(
    admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    r = await _patch(viewer, {"topology.neighbors": True, "topology.group": 3})
    assert r.status_code == 200, r.text
    await _patch(admin, {"topology.neighbors": False})
    assert await _prefs(viewer) == {"topology.neighbors": True, "topology.group": 3}
    assert await _prefs(admin) == {"topology.neighbors": False}
    # an admin cannot set another user's preferences through PATCH /api/users/{id} (ignored)
    users = {u["username"]: u for u in (await admin.get("/api/users")).json()["items"]}
    vid = users["viewer"]["id"]
    r = await admin.patch(f"/api/users/{vid}", json={"preferences": {"topology.stale": False}})
    assert r.status_code == 200
    assert await _prefs(viewer) == {"topology.neighbors": True, "topology.group": 3}


@_requires_db
async def test_never_returned_about_another_user(
    admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    await _patch(viewer, {"theme": "dark"})
    await _patch(admin, {"theme": "light"})
    users = (await admin.get("/api/users")).json()["items"]
    assert users and all("preferences" not in u for u in users)
    vid = next(u["id"] for u in users if u["username"] == "viewer")
    aid = next(u["id"] for u in users if u["username"] == "admin")
    for uid in (vid, aid):  # not even the admin's own row: the users API never carries them
        r = await admin.get(f"/api/users/{uid}")
        assert r.status_code == 200 and "preferences" not in r.json()
        r = await admin.patch(f"/api/users/{uid}", json={"language": "en"})
        assert r.status_code == 200 and "preferences" not in r.json()
    r = await admin.post(
        "/api/users", json={"username": "third", "password": "third-pass", "role": "viewer"}
    )
    assert r.status_code == 201 and "preferences" not in r.json()
    # the caller's own user object has them
    assert (await viewer.get("/api/auth/me")).json()["user"]["preferences"] == {"theme": "dark"}


def test_serializers() -> None:
    from types import SimpleNamespace

    from netmon.services.serialize import me_out, user_out

    u = SimpleNamespace(
        id=1,
        username="a",
        email=None,
        role="viewer",
        language="en",
        is_active=True,
        last_login_at=None,
        created_at=None,
        preferences={"theme": "dark", "gone": 1},
    )
    assert "preferences" not in user_out(u)
    assert me_out(u) == {**user_out(u), "preferences": {"theme": "dark"}}  # also the WS hello


@_requires_db
async def test_not_audited_language_still_is(admin: httpx.AsyncClient, feats: Any) -> None:
    feats(audit=True)
    for v in (True, False, True):
        assert (await _patch(admin, {"topology.neighbors": v})).status_code == 200
    rows = (await admin.get("/api/audit", params={"action": "user.update"})).json()["items"]
    assert rows == []
    await admin.patch("/api/auth/me", json={"language": "he"})
    rows = (await admin.get("/api/audit", params={"action": "user.update"})).json()["items"]
    assert len(rows) == 1


@_requires_db
async def test_directory_user_may_set_preferences(rt: Runtime, viewer: httpx.AsyncClient) -> None:
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE users SET source = 'ldap', password_hash = NULL WHERE username = 'viewer'")
        )
        await s.commit()
    assert (await viewer.patch("/api/auth/me", json={"email": "x@y.zz"})).status_code == 409
    r = await _patch(viewer, {"topology.traffic": True})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["source"] == "ldap"
    assert r.json()["user"]["preferences"] == {"topology.traffic": True}


@_requires_db
async def test_concurrent_patches_of_different_keys_both_land(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    keys = ["topology.neighbors", "topology.stale", "topology.traffic"]
    rs = await asyncio.gather(*(_patch(admin, {k: True}) for k in keys))
    assert all(r.status_code == 200 for r in rs)
    assert await _prefs(admin) == dict.fromkeys(keys, True)
    # a stored key no longer in the whitelist is not echoed (and a later patch keeps working)
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE users SET preferences = preferences || '{\"old.key\": 1}'::jsonb")
        )
        await s.commit()
    assert "old.key" not in await _prefs(admin)
    assert (await _patch(admin, {"topology.group": 9})).status_code == 200


@_requires_db
async def test_family_cap_and_size_limit(admin: httpx.AsyncClient) -> None:
    layout = {"order": ["a", "b"], "widths": {"a": 100}}
    r = await _patch(admin, {f"table.t{i}": layout for i in range(30)})
    assert r.status_code == 200, r.text
    assert len(r.json()["user"]["preferences"]) == 30
    # one more table: refused as a whole, nothing changes
    r = await _patch(admin, {"table.t30": layout, "theme": "dark"})
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["loc"] == ["body", "preferences"]
    assert "theme" not in await _prefs(admin)
    # removing one makes room again (null removes, in the same patch)
    r = await _patch(admin, {"table.t0": None, "table.t30": layout})
    assert r.status_code == 200
    # the total size cap: 29 tables with 40 long column ids each exceed MAX_BYTES
    long = [f"c{'x' * 44}{i:02d}" for i in range(40)]
    big = {"order": long, "widths": dict.fromkeys(long, 4000)}
    r = await _patch(admin, {f"table.t{i}": big for i in range(1, 30)})
    assert r.status_code == 422 and "bytes" in r.json()["error"]["message"]
    assert (await _prefs(admin))["table.t1"] == layout


@_requires_db
async def test_every_key_roundtrips(viewer: httpx.AsyncClient) -> None:
    full = {
        "theme": "light",
        "topology.neighbors": True,
        "topology.stale": False,
        "topology.traffic": True,
        "topology.group": 4,
        "logs.live": True,
        "sensor.history_range": "30d",
        "menu.pinned": True,
        "menu.tab": "inventory",
        "tree.expanded": {"g1": False, "d2": True},
        "ports.columns": {"shown": ["status"], "known": ["status", "vlan"]},
        "assistant.chat_model": "model-a",
        "notification_log.view": {"hidden": ["rule"], "sort": {"col": "channel", "dir": "asc"}},
        "notifications.tab": "grouping",
        "report.button": False,
        "table.events": {"order": ["time"], "widths": {"time": 180}},
    }
    r = await _patch(viewer, full)
    assert r.status_code == 200, r.text
    assert await _prefs(viewer) == full
    # a nested value is replaced as a whole, not deep-merged
    r = await _patch(viewer, {"tree.expanded": {"g9": False}})
    assert r.json()["user"]["preferences"]["tree.expanded"] == {"g9": False}
    r = await _patch(viewer, dict.fromkeys(full))
    assert r.json()["user"]["preferences"] == {}


# ------------------------------------------------------------------ migration 0022
@_requires_db
@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_migration_0022_up_down_up(mode: str, rt: Runtime) -> None:
    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    name = f"netmon_test_m22_{secrets.token_hex(3)}"
    admin = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await admin.execute(f'CREATE DATABASE "{name}"')
    engine = make_engine(db_url_for(name).replace("postgresql://", "postgresql+asyncpg://"))
    url = db_url_for(name)

    async def alembic(op: str, rev: str) -> None:
        from tests.test_migrations import _alembic

        async with engine.connect() as c:
            await c.run_sync(lambda sc: _alembic(sc, op, rev))
            await c.commit()

    async def has_col(conn: asyncpg.Connection) -> bool:
        return bool(
            await conn.fetchval(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'users' AND column_name = 'preferences'"
            )
        )

    try:
        await alembic("upgrade", "0021")
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        assert enabled is (mode == "timescale")
        conn = await asyncpg.connect(_plain(url))
        try:  # an existing user gets '{}'
            await conn.execute(
                "INSERT INTO users (username, password_hash, role) VALUES ('user1', 'x', 'viewer')"
            )
            assert not await has_col(conn)
        finally:
            await conn.close()
        await run_migrations(engine)
        conn = await asyncpg.connect(_plain(url))
        try:
            assert (
                await conn.fetchval("SELECT version_num FROM alembic_version") == migration_head()
            )
            assert await conn.fetchval("SELECT preferences::text FROM users") == "{}"
            row = await conn.fetchrow(
                "SELECT is_nullable, data_type, column_default FROM information_schema.columns "
                "WHERE table_name = 'users' AND column_name = 'preferences'"
            )
            assert row["is_nullable"] == "NO" and row["data_type"] == "jsonb"
            assert "'{}'" in row["column_default"]
            with pytest.raises(asyncpg.NotNullViolationError):
                await conn.execute("UPDATE users SET preferences = NULL")
            await conn.execute(
                "INSERT INTO users (username, password_hash, role) VALUES ('user2', 'x', 'viewer')"
            )
            await conn.execute(
                "UPDATE users SET preferences = '{\"topology.stale\": false}' "
                "WHERE username = 'user1'"
            )
        finally:
            await conn.close()
        await alembic("downgrade", "0021")
        conn = await asyncpg.connect(_plain(url))
        try:
            assert await conn.fetchval("SELECT version_num FROM alembic_version") == "0021"
            assert not await has_col(conn)
            assert await conn.fetchval("SELECT count(*) FROM users") == 2
        finally:
            await conn.close()
        await run_migrations(engine)  # up again
        conn = await asyncpg.connect(_plain(url))
        try:
            assert (
                await conn.fetchval("SELECT version_num FROM alembic_version") == migration_head()
            )
            assert {r[0] for r in await conn.fetch("SELECT preferences::text FROM users")} == {"{}"}
        finally:
            await conn.close()
    finally:
        await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()
