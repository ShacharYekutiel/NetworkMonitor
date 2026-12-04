"""[1.8.1] Senders of syslog / traps dropped by `ingest_unknown_sources = "drop"` are listed under
Unknown sources (netmon.ingest.dropped, migration 0030): counts and first / last seen only, no
content; bounded under a flood; expired; resolved by adding the device."""

from __future__ import annotations

import importlib.util
import json
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
from sqlalchemy import text

from netmon.db import timescale
from netmon.db.engine import make_engine
from netmon.db.migrate import migration_head, run_migrations
from netmon.ingest import dropped as dropped_mod
from netmon.ingest.dropped import DroppedSources, trackable
from netmon.runtime import Runtime
from netmon.services import retention
from tests.conftest import TEST_DATABASE_URL, _plain, db_url_for, make_device, requires_db
from tests.ingest_helpers import LOOPBACK_ALIASES, send_udp, v2c_trap, wait_for

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
LINK_DOWN = "1.3.6.1.6.3.1.1.5.3"


class _NoDB:
    """A runtime whose DB must not be touched (the receive path never writes)."""

    def sessionmaker(self) -> Any:
        raise AssertionError("the receive path wrote to the database")


# ================================================================ unit (no DB)
def test_trackable_ignores_bogus_addresses() -> None:
    for ip in ("10.0.0.1", "192.0.2.7", "127.0.0.99", "fe80::1", "2001:db8::1", "169.254.1.1"):
        assert trackable(ip), ip
    for ip in ("0.0.0.0", "::", "224.0.0.1", "239.1.2.3", "255.255.255.255", "240.0.0.1",
               "ff02::1", "not-an-ip"):  # fmt: skip
        assert not trackable(ip), ip


def test_note_aggregates_in_memory_without_content() -> None:
    d = DroppedSources(_NoDB())
    for i in range(5):
        d.note("syslog", "10.0.0.5", T0 + timedelta(seconds=i))
    d.note("trap", "10.0.0.5", T0 + timedelta(seconds=10))
    d.note("trap", "10.0.0.5", T0 - timedelta(seconds=1))  # out of order: last_seen kept
    d.note("syslog", "224.0.0.9", T0)  # multicast: ignored
    assert list(d.pending) == ["10.0.0.5"]
    assert d.pending["10.0.0.5"] == [T0, T0 + timedelta(seconds=10), 5, 2]


def test_flood_stays_within_the_cap_and_evicts_least_recently_seen() -> None:
    d = DroppedSources(_NoDB())
    d.configure(100)
    n = 0
    for rnd in range(20):  # 100 000 packets from 5 000 addresses
        for i in range(5000):
            d.note("syslog", f"10.{i // 250}.{i % 250}.{rnd % 2 + 1}", T0 + timedelta(seconds=n))
            n += 1
    assert len(d.pending) == 100
    assert d.evicted > 0
    # the 100 most recently seen addresses are the ones kept
    assert next(reversed(d.pending)) == "10.19.249.2"
    # configure() clamps and trims at once
    d.configure(10)
    assert len(d.pending) == 10
    d.configure(10**9)
    assert d.max_senders == dropped_mod.MAX_SENDERS_LIMIT
    d.configure(0)
    assert not d.pending
    d.note("syslog", "10.0.0.1", T0)
    assert not d.pending  # 0 = do not record


# ================================================================ DB helpers
async def _rows(rt: Runtime) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as s:
        res = await s.execute(text("SELECT * FROM ingest_dropped_sources ORDER BY source_ip"))
        return [dict(r) for r in res.mappings()]


async def _dropped(c: httpx.AsyncClient, kind: str) -> int:
    r = await c.get("/api/ingest/status")
    return int(r.json()["counters"][kind]["dropped"]["unknown_source"])


async def _items(c: httpx.AsyncClient) -> dict[str, dict[str, Any]]:
    r = await c.get("/api/ingest/unknown-sources")
    assert r.status_code == 200, r.text
    return {i["source_ip"]: i for i in r.json()["items"]}


async def _on(c: httpx.AsyncClient, policy: str, **extra: Any) -> None:
    r = await c.put(
        "/api/settings",
        json={
            "feature_syslog_enabled": True,
            "feature_traps_enabled": True,
            "ingest_unknown_sources": policy,
            **extra,
        },
    )
    assert r.status_code == 200, r.text
    st = (await c.get("/api/ingest/status")).json()["receivers"]
    bad = [x for x in st if x["state"] != "listening"]
    assert not bad, f"receivers not listening: {bad}; holders: {_udp_holders(bad)}"


def _udp_holders(bad: list[dict[str, Any]]) -> list[str]:
    """Diagnostics (Linux): which process holds the UDP port a receiver could not bind."""
    out: list[str] = []
    ports = {f"{x['port']:04X}" for x in bad}
    inodes: dict[str, str] = {}
    for table in ("/proc/net/udp", "/proc/net/udp6"):
        try:
            lines = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            f = line.split()
            if f[1].rsplit(":", 1)[1] in ports:
                inodes[f[9]] = f"{table} local={f[1]} remote={f[2]} uid={f[7]}"
    for pid in Path("/proc").iterdir():
        if not pid.name.isdigit():
            continue
        try:
            for fd in (pid / "fd").iterdir():
                link = os.readlink(fd)
                ino = link[8:-1] if link.startswith("socket:[") else ""
                if ino in inodes:
                    cmd = (pid / "cmdline").read_bytes().replace(b"\0", b" ")[:200]
                    out.append(
                        f"{inodes[ino]} pid={pid.name} self={pid.name == str(os.getpid())} "
                        f"cmd={cmd.decode(errors='replace')}"
                    )
        except OSError:
            continue
    return out or [f"no holder found; sockets: {list(inodes.values())}"]


def _ports(rt: Runtime) -> tuple[int, int]:
    return rt.ingest.trap_rx.port, rt.ingest.syslog_udp.port


needs_aliases = pytest.mark.skipif(not LOOPBACK_ALIASES, reason="needs 127.0.0.x sources")


# ================================================================ API
@requires_db
@needs_aliases
async def test_dropped_sender_listed_without_content(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    tp, sp = _ports(rt)
    await _on(admin, "drop")
    flushes = rt.ingest.dropped.flushes
    for _ in range(3):
        send_udp(sp, b"<13>Nov  8 12:00:00 secret-host app: password=hunter2", "127.0.0.96")
    send_udp(tp, v2c_trap(LINK_DOWN, community="s3cret-comm"), "127.0.0.95")
    await wait_for(lambda: _dropped_at_least(admin, "syslog", 3))
    await wait_for(lambda: _dropped_at_least(admin, "trap", 1))
    assert await _rows(rt) == [] or rt.ingest.dropped.flushes > flushes  # nothing per packet
    await rt.ingest.dropped.flush()
    rows = await _rows(rt)
    assert {str(r["source_ip"]) for r in rows} == {"127.0.0.95", "127.0.0.96"}
    assert set(rows[0]) == {"source_ip", "first_seen", "last_seen", "syslog_count", "trap_count"}
    for c in (admin, viewer):  # same permission as before: viewer
        items = await _items(c)
        s, t = items["127.0.0.96"], items["127.0.0.95"]
        assert s["dropped"] is True and s["dropped_syslog_count"] == 3
        assert s["dropped_trap_count"] == 0 and s["syslog_count"] == 0 and s["trap_count"] == 0
        assert s["last_hostname"] == "" and s["first_seen"] <= s["last_seen"]
        assert t["dropped"] is True and t["dropped_trap_count"] == 1
        raw = json.dumps(items)
        for secret in ("secret-host", "hunter2", "s3cret-comm"):
            assert secret not in raw
    assert all(
        secret not in json.dumps(rows, default=str)
        for secret in ("secret-host", "hunter2", "s3cret")
    )
    st = (await viewer.get("/api/ingest/status")).json()["unknown_sources"]
    assert st["policy"] == "drop"
    assert st["dropped_senders"] == 2 and st["dropped_senders_24h"] == 2
    assert st["max_senders"] == 1000
    # assigning stays admin-only
    r = await viewer.post(
        "/api/ingest/unknown-sources/assign", json={"source_ip": "127.0.0.96", "device_id": 1}
    )
    assert r.status_code == 403
    # features off: 409 as before
    await admin.put(
        "/api/settings", json={"feature_syslog_enabled": False, "feature_traps_enabled": False}
    )
    assert (await admin.get("/api/ingest/unknown-sources")).status_code == 409


async def _dropped_at_least(c: httpx.AsyncClient, kind: str, n: int) -> bool:
    return await _dropped(c, kind) >= n


@requires_db
@needs_aliases
async def test_flood_of_source_addresses_is_capped(rt: Runtime, admin: httpx.AsyncClient) -> None:
    _, sp = _ports(rt)
    await _on(admin, "drop", ingest_dropped_sources_max=50)
    assert (await admin.get("/api/settings")).json()["ingest_dropped_sources_max"] == 50
    flushes = rt.ingest.dropped.flushes
    for i in range(300):
        send_udp(sp, b"<13>x", f"127.0.{1 + i // 200}.{1 + i % 200}")
    await wait_for(lambda: _dropped_at_least(admin, "syslog", 300))
    assert len(rt.ingest.dropped.pending) <= 50
    await rt.ingest.dropped.flush()
    # 300 packets: at most a couple of flushes (the periodic loop may run once), never 300
    assert rt.ingest.dropped.flushes - flushes <= 2
    rows = await _rows(rt)
    assert len(rows) <= 50
    assert "127.0.2.100" in {str(r["source_ip"]) for r in rows}  # the newest is kept
    items = await _items(admin)
    assert len(items) <= 50 and all(i["dropped"] for i in items.values())
    # a smaller cap trims the table at the next flush (oldest last_seen first)
    await admin.put("/api/settings", json={"ingest_dropped_sources_max": 5})
    send_udp(sp, b"<13>y", "127.0.3.1")
    await wait_for(lambda: _dropped_at_least(admin, "syslog", 301))
    await rt.ingest.dropped.flush()
    rows = await _rows(rt)
    assert len(rows) == 5 and "127.0.3.1" in {str(r["source_ip"]) for r in rows}
    r = await admin.put("/api/settings", json={"ingest_dropped_sources_max": 10001})
    assert r.status_code == 422


@requires_db
async def test_trim_expiry_and_restart_persistence(rt: Runtime, admin: httpx.AsyncClient) -> None:
    now = rt.clock.now()
    d = DroppedSources(rt)
    d.configure(3)
    for i in range(5):
        d.note("trap", f"192.0.2.{i + 1}", now - timedelta(minutes=10 - i))
    d.note("syslog", "192.0.2.9", now - timedelta(days=40))
    assert len(d.pending) == 3
    await d.flush()
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO ingest_dropped_sources VALUES "
                "('198.51.100.1', :t, :t, 1, 0), ('198.51.100.2', :o, :o, 2, 0)"
            ),
            {"t": now - timedelta(minutes=1), "o": now - timedelta(days=40)},
        )
        await s.commit()
    await d.flush()  # nothing pending: no-op
    d.note("syslog", "198.51.100.3", now)
    await d.flush()  # trims to 3 (oldest last_seen removed)
    rows = {str(r["source_ip"]) for r in await _rows(rt)}
    assert rows == {"198.51.100.3", "198.51.100.1", "192.0.2.5"}
    # a "restarted" process (fresh tracker) reads the same list
    fresh = DroppedSources(rt)
    await fresh.count()
    assert fresh.senders == 3 and fresh.senders_24h == 3
    # retention: older than the longer of trap / syslog retention
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE ingest_dropped_sources SET last_seen = :o WHERE source_ip = '192.0.2.5'"),
            {"o": now - timedelta(days=31)},
        )
        await s.commit()
    out = await retention._run_2b3_ingest(  # noqa: SLF001
        rt, {"trap_retention_days": 30, "syslog_retention_days": 7}
    )
    assert out["dropped_senders"] == 1
    assert {str(r["source_ip"]) for r in await _rows(rt)} == {"198.51.100.3", "198.51.100.1"}
    # the list honours `days`
    await admin.put("/api/settings", json={"feature_syslog_enabled": True})
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "UPDATE ingest_dropped_sources SET last_seen = :o WHERE source_ip = '198.51.100.1'"
            ),
            {"o": now - timedelta(days=3)},
        )
        await s.commit()
    one = (await admin.get("/api/ingest/unknown-sources", params={"days": 1})).json()["items"]
    assert [i["source_ip"] for i in one] == ["198.51.100.3"]
    assert len((await admin.get("/api/ingest/unknown-sources")).json()["items"]) == 2


@requires_db
async def test_stop_flushes_pending(
    rt: Runtime, admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last counts are written when the ingest stops (a restart keeps them)."""
    ing = rt.ingest

    async def noop(*_: Any, **__: Any) -> None:
        return None

    # keep the session runtime's receivers / pipelines / loops: only the final flush runs
    stubs = (
        (ing, "_stop_receivers"),
        (ing, "_stop_pipeline"),
        (ing, "set_forwarding"),
        (ing.events, "stop"),
        (ing.flapping, "stop"),
    )
    for obj, name in stubs:
        monkeypatch.setattr(obj, name, noop)
    monkeypatch.setattr(ing, "_bg", [])
    ing.dropped.note("syslog", "203.0.113.7", rt.clock.now())
    await ing.stop()
    assert [str(r["source_ip"]) for r in await _rows(rt)] == ["203.0.113.7"]


@requires_db
@needs_aliases
async def test_switch_policy_both_ways(rt: Runtime, admin: httpx.AsyncClient) -> None:
    _, sp = _ports(rt)
    await _on(admin, "drop")
    send_udp(sp, b"<13>Nov  8 12:00:00 h app: first", "127.0.0.93")
    await wait_for(lambda: _dropped_at_least(admin, "syslog", 1))
    await rt.ingest.dropped.flush()
    # drop -> store: the recorded sender stays visible; its new messages are stored
    await _on(admin, "store")
    assert (await _items(admin))["127.0.0.93"]["dropped"] is True
    send_udp(sp, b"<13>Nov  8 12:00:01 h app: second", "127.0.0.93")

    async def stored() -> bool:
        r = await admin.get("/api/syslog", params={"unknown": True})
        return len(r.json()["items"]) == 1

    await wait_for(stored)
    it = (await _items(admin))["127.0.0.93"]
    assert it["syslog_count"] == 1 and it["dropped_syslog_count"] == 1 and it["dropped"] is True
    assert it["last_hostname"] == "h"  # from the stored message
    # store -> drop: stored messages are kept
    await _on(admin, "drop")
    send_udp(sp, b"<13>Nov  8 12:00:02 h app: third", "127.0.0.93")
    await wait_for(lambda: _dropped_at_least(admin, "syslog", 2))
    await rt.ingest.dropped.flush()
    assert await stored()
    it = (await _items(admin))["127.0.0.93"]
    assert it["syslog_count"] == 1 and it["dropped_syslog_count"] == 2


@requires_db
@needs_aliases
async def test_upgraded_installation_store_unchanged(rt: Runtime, admin: httpx.AsyncClient) -> None:
    """Policy `store` (an upgraded installation): nothing recorded as dropped, the list is the
    1.8.0 one (the new fields are additive: dropped false, dropped counts 0)."""
    tp, sp = _ports(rt)
    await _on(admin, "store")
    send_udp(sp, b"<13>Nov  8 12:00:00 strange app: one", "127.0.0.92")
    send_udp(tp, v2c_trap(LINK_DOWN), "127.0.0.92")

    async def both() -> bool:
        a = await admin.get("/api/syslog", params={"unknown": True})
        b = await admin.get("/api/traps", params={"unknown": True})
        return len(a.json()["items"]) == 1 and len(b.json()["items"]) == 1

    await wait_for(both)
    await rt.ingest.dropped.flush()
    assert await _rows(rt) == [] and not rt.ingest.dropped.pending
    assert await _dropped(admin, "syslog") == 0 and await _dropped(admin, "trap") == 0
    it = (await _items(admin))["127.0.0.92"]
    assert it["syslog_count"] == 1 and it["trap_count"] == 1
    assert it["last_hostname"] == "strange" and it["ignored"] is False
    assert it["dropped"] is False
    assert it["dropped_syslog_count"] == 0 and it["dropped_trap_count"] == 0
    st = (await admin.get("/api/ingest/status")).json()["unknown_sources"]
    assert st["policy"] == "store" and st["dropped_senders"] == 0


@requires_db
@needs_aliases
async def test_adding_the_device_resolves_the_dropped_sender(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    _, sp = _ports(rt)
    d = await make_device(admin, name="target", host="10.77.0.1")
    await _on(admin, "drop")
    for ip in ("127.0.0.91", "127.0.0.90"):
        send_udp(sp, b"<13>Nov  8 12:00:00 h app: x", ip)
    await wait_for(lambda: _dropped_at_least(admin, "syslog", 2))
    await rt.ingest.dropped.flush()
    assert {"127.0.0.91", "127.0.0.90"} <= set(await _items(admin))
    # 1) "Assign to device" on a dropped sender
    r = await admin.post(
        "/api/ingest/unknown-sources/assign", json={"source_ip": "127.0.0.91", "device_id": d["id"]}
    )
    assert r.status_code == 200, r.text
    assert "127.0.0.91" not in await _items(admin)
    assert "127.0.0.91" not in {str(x["source_ip"]) for x in await _rows(rt)}
    send_udp(sp, b"<13>Nov  8 12:00:00 h app: now stored", "127.0.0.91")

    async def stored() -> bool:
        r = await admin.get("/api/syslog", params={"device_id": d["id"]})
        return len(r.json()["items"]) == 1

    await wait_for(stored)
    await rt.ingest.dropped.flush()
    assert "127.0.0.91" not in await _items(admin)
    # 2) a device added with that address as its host
    await make_device(admin, name="other", host="127.0.0.90")

    async def gone() -> bool:
        return "127.0.0.90" not in await _items(admin)

    await wait_for(gone)
    await wait_for(lambda: _no_row(rt, "127.0.0.90"))


async def _no_row(rt: Runtime, ip: str) -> bool:
    return ip not in {str(x["source_ip"]) for x in await _rows(rt)}


# ================================================================ migration 0030
def _alembic(engine_conn: Any, action: str, rev: str) -> None:
    from alembic import command

    from netmon.db.migrate import _alembic_config

    cfg = _alembic_config()
    cfg.attributes["connection"] = engine_conn
    getattr(command, action)(cfg, rev)


@requires_db
@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_migration_0030_up_down_up(mode: str, rt: Runtime) -> None:
    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    name = f"netmon_test_m30_{secrets.token_hex(3)}"
    admin = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await admin.execute(f'CREATE DATABASE "{name}"')
    engine = make_engine(db_url_for(name).replace("postgresql://", "postgresql+asyncpg://"))
    url = _plain(db_url_for(name))

    async def has_table() -> bool:
        conn = await asyncpg.connect(url)
        try:
            return bool(await conn.fetchval("SELECT to_regclass('ingest_dropped_sources')"))
        finally:
            await conn.close()

    try:
        await run_migrations(engine)
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        assert await has_table()
        conn = await asyncpg.connect(url)
        try:
            await conn.execute(
                "INSERT INTO ingest_dropped_sources VALUES ('10.0.0.1', now(), now(), 1, 2)"
            )
        finally:
            await conn.close()
        async with engine.connect() as c:
            await c.run_sync(lambda sc: _alembic(sc, "downgrade", "0029"))
            await c.commit()
        assert not await has_table()
        await run_migrations(engine)  # up again
        assert await has_table()
        spec = importlib.util.spec_from_file_location(
            "m0030",
            Path(dropped_mod.__file__).parents[1] / "migrations/versions/0030_dropped_sources.py",
        )
        assert spec is not None and spec.loader is not None
        mig = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mig)
        conn = await asyncpg.connect(url)
        try:  # idempotent: the upgrade statements again over the existing table
            for stmt in mig.UPGRADE:
                await conn.execute(stmt)
        finally:
            await conn.close()
        conn = await asyncpg.connect(url)
        try:
            assert await conn.fetchval("SELECT version_num FROM alembic_version") == (
                migration_head()
            )
            assert await conn.fetchval("SELECT count(*) FROM ingest_dropped_sources") == 0
        finally:
            await conn.close()
    finally:
        await engine.dispose()
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


def test_test_listener_ports_are_outside_the_ephemeral_range() -> None:
    """CI (plain mode, 39510d6): a client UDP socket the suite leaves bound to
    0.0.0.0:<ephemeral> took the syslog port while the receiver was stopped, and every later
    bind failed. The listener ports of the suite are chosen below the ephemeral range."""
    from tests.conftest import _ephemeral_range, ingest_ports

    lo, hi = _ephemeral_range()
    ports = [int(v) for k, v in ingest_ports().items() if k.endswith("_PORT")]
    assert len(set(ports)) == len(ports) == 5
    assert all(not lo <= p <= hi for p in ports), (ports, lo, hi)
