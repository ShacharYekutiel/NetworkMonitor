"""[1.11 stage D] Migration `FEWER-TOGGLES` (0053) on TimescaleDB and plain PostgreSQL:

- up / down / up from stage C: every table and the upgrade report come back exactly;
- with the stage A 1.10 fixture plus an Exchange organisation, protections turned off and the
  1.10 switches: up to the head (exceptions per area, the held link and detached sensor, the
  cmdlet acceptance where option B ran, one event each, the report), then down to 1.10 (forced
  for 0050's own links): every 1.10 table byte for byte, the Exchange table too;
- nothing starts or stops: what collected in 1.10 collects, what did not collect is held;
- the downgrade refusal (a merged protection stored, an exception ended, an acceptance changed)
  and the frozen copy of the merged keys."""

from __future__ import annotations

import json
from typing import Any

import asyncpg
import pytest

from tests import test_links_migration as _lm
from tests.conftest import _plain, migration_head, requires_db, revision_of
from tests.test_links_migration import (
    MODES,
    NEW_TABLES,
    RESOLVED_WIN,
    _dump,
    _migrate,
    _seed_110,
    _tables,
    _to_before,
)

pytestmark = requires_db

fdb = _lm.db  # an empty database of its own per DB mode (the stage A fixture)

STAGE_D_TABLES = {"protection_exceptions", "upgrade_records", "sensor_risk_acceptances"}
RESOLVED_EXORG = {
    "template": {
        "id": "exchange_org",
        "requires": {"source": "ldap", "feature": "infra_applications"},
    },
    "queries": [{"id": "org", "source": "ldap"}],
    "sensors": [{"id": "servers"}],
}


async def _dump_d(c: asyncpg.Connection) -> dict[str, Any]:
    out = await _dump(c)
    for table, order in (("infra_exchange_orgs", "binding_id"),):
        out[f"{table}.rows"] = [
            r[0]
            for r in await c.fetch(f"SELECT t::text FROM {table} t ORDER BY {order}")  # noqa: S608
        ]
    return out


async def _seed_exchange(c: asyncpg.Connection, ids: dict[str, int]) -> None:
    """Two Exchange organisations that opted in to option B: `exorg1` has its PowerShell
    collection sensor, `exorg2` lost it (deleted by an admin); `exorg3` did not opt in."""
    gid = await c.fetchval("SELECT min(id) FROM groups")
    for name in ("exorg1", "exorg2", "exorg3"):
        ids[name] = await c.fetchval(
            "INSERT INTO devices (group_id, name, host) VALUES ($1, $2, '192.0.2.7') RETURNING id",
            gid,
            name,
        )
        ids[f"b_{name}"] = await c.fetchval(
            "INSERT INTO template_bindings (device_id, template_id, template_version, "
            "template_source, params, resolved, resolved_digest, state) "
            "VALUES ($1, 'exchange_org', 2, 'builtin', '{}', $2::jsonb, $3, 'active') "
            "RETURNING id",
            ids[name],
            json.dumps(RESOLVED_EXORG),
            "b" * 64,
        )
        await c.execute(
            "INSERT INTO infra_exchange_orgs (binding_id, org_name, cmdlets_opt_in) "
            "VALUES ($1, $2, $3)",
            ids[f"b_{name}"],
            name.upper(),
            name != "exorg3",
        )
    ids["ps1"] = await c.fetchval(
        "INSERT INTO sensors (device_id, name, type, config, enabled, status, status_message, "
        "state, origin, interval_s) VALUES ($1, 'PowerShell collection', 'win_query', "
        '\'{"binding_id": null, "query": "collector.status", "source": "psrp"}\', '
        "true, 'up', '', '{}', 'auto', 60) RETURNING id",
        ids["exorg1"],
    )


async def _settings(c: asyncpg.Connection, **values: Any) -> None:
    for key, value in values.items():
        await c.execute(
            "INSERT INTO settings (key, value) VALUES ($1, $2::jsonb) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            key,
            json.dumps(value),
        )


# ---------------------------------------------------------------- pure
def test_frozen_merged_protections() -> None:
    from alembic.script import ScriptDirectory

    from netmon.db.migrate import _alembic_config
    from netmon.infra.holds import HELD_REASON
    from netmon.services import settings as settings_svc
    from netmon.services.features import RETIRED_FEATURES

    rev, _ = revision_of("FEWER-TOGGLES")
    mod = ScriptDirectory.from_config(_alembic_config()).get_revision(rev).module
    assert mod.MERGED == settings_svc.MERGED_PROTECTIONS
    assert set(mod.MERGED_KEYS) == {m for m, _a in settings_svc.MERGED_PROTECTIONS.values()}
    assert set(mod.MERGED_KEYS) <= set(settings_svc.INFRA_FLAGS)
    assert mod.AREAS == RETIRED_FEATURES[:5]
    assert mod.HELD == HELD_REASON


# ---------------------------------------------------------------- up / down / up
@pytest.mark.parametrize("fdb", MODES, indirect=True)
async def test_up_down_up(fdb: tuple[str, Any, str]) -> None:
    url, engine, mode = fdb
    await _to_before(engine, mode)
    rev, before = revision_of("FEWER-TOGGLES")
    c = await asyncpg.connect(_plain(url))
    try:
        await _seed_110(c)
        await _migrate(engine, "upgrade", before)
        dump = await _dump_d(c)
        report = await c.fetchval("SELECT report::text FROM upgrade_reports")
        await _migrate(engine, "upgrade", rev)
        assert STAGE_D_TABLES <= await _tables(c)
        # the 1.10 fixture: infra_servers OFF -> the active Windows link and the detached sensor
        # (no area ON: the 1.10 collector did not run) are held, nothing else
        assert await c.fetchval("SELECT count(*) FROM upgrade_records") == 2
        await _migrate(engine, "downgrade", before)  # nothing 1.11-only: no refusal
        assert await _dump_d(c) == dump
        assert await c.fetchval("SELECT report::text FROM upgrade_reports") == report
        assert not STAGE_D_TABLES & await _tables(c)
        await _migrate(engine, "upgrade", rev)
        from tests.test_template_sync_migration import _lineage

        assert rev in _lineage(migration_head())
    finally:
        await c.close()


# ---------------------------------------------------------------- the 1.10 fixture
@pytest.mark.parametrize("fdb", MODES, indirect=True)
async def test_upgrade_from_110_and_exact_downgrade(
    fdb: tuple[str, Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Areas: applications ON (and the cmdlets toggle), servers OFF. Protections: WinRM HTTPS
    and SQL excess-privilege block turned off in 1.10, the rest at their defaults."""
    url, engine, mode = fdb
    _rev, before_links = await _to_before(engine, mode)
    rev, _ = revision_of("FEWER-TOGGLES")
    c = await asyncpg.connect(_plain(url))
    try:
        ids = await _seed_110(c)
        await _seed_exchange(c, ids)
        await _settings(
            c,
            feature_infra_applications_enabled=True,
            feature_infra_mgmt_cmdlets_enabled=True,
            infra_winrm_https_only=False,
            infra_sql_block_excess_privileges=False,
            infra_vsphere_block_excess_privileges=True,
        )
        dump = await _dump_d(c)
        settings_before = {
            r[0]: r[1] for r in await c.fetch("SELECT key, value::text FROM settings")
        }
        await _migrate(engine, "upgrade", rev)
        # protections: one exception per area that had its protection off; old rows unchanged
        exc = {
            (r[0], r[1], r[2])
            for r in await c.fetch("SELECT key, area, from_key FROM protection_exceptions")
        }
        assert exc == {
            ("infra_encrypted_transport_only", "winrm", "infra_winrm_https_only"),
            ("infra_block_excess_privileges", "sql", "infra_sql_block_excess_privileges"),
        }
        after = {r[0]: r[1] for r in await c.fetch("SELECT key, value::text FROM settings")}
        assert {k: v for k, v in after.items() if k in settings_before} == settings_before
        assert not {"infra_block_excess_privileges", "infra_encrypted_transport_only"} & set(after)
        # areas: the Windows link (infra_servers OFF) is held; the Exchange links (applications
        # ON) stay active; a detached sensor is not held (an area was ON: the collector ran)
        states = {r[0]: r[1] for r in await c.fetch("SELECT id, state FROM template_bindings")}
        assert states[ids["b_active"]] == "paused" and states[ids["b_paused"]] == "paused"
        assert all(states[ids[f"b_exorg{i}"]] == "active" for i in (1, 2, 3))
        held = {(r[0], r[1]) for r in await c.fetch("SELECT kind, ref_id FROM upgrade_records")}
        ps2 = await c.fetchval(
            "SELECT id FROM sensors WHERE device_id = $1 AND config->>'query' = "
            "'collector.status' AND config->>'source' = 'psrp'",
            ids["exorg2"],
        )
        assert ps2 is not None
        assert held == {
            ("binding", ids["b_active"]),
            ("accepted", ids["ps1"]),
            ("accepted", ps2),
            ("created", ps2),
        }, held
        assert await c.fetchval("SELECT enabled FROM sensors WHERE id = $1", ids["detached"])
        # cmdlets: accepted on the PowerShell collection sensor where option B ran
        acc = {
            (r[0], r[1], r[2])
            for r in await c.fetch("SELECT sensor_id, risk, origin FROM sensor_risk_acceptances")
        }
        assert acc == {(ids["ps1"], "mgmt_cmdlets", "upgrade"), (ps2, "mgmt_cmdlets", "upgrade")}
        chans = await c.fetch(
            "SELECT key, down_min FROM sensor_channels WHERE sensor_id = $1 ORDER BY key", ps2
        )
        assert [(r[0], r[1]) for r in chans] == [("duration_ms", None), ("ok", 1)]
        # the report and one event each (exceptions; one per device for the holds)
        rep = json.loads(await c.fetchval("SELECT report FROM upgrade_reports"))
        assert {(x["key"], x["area"]) for x in rep["protection_exceptions"]} == {
            (k, a) for k, a, _f in exc
        }
        assert [h["link_id"] for h in rep["area_holds"]] == [ids["b_active"]]
        assert rep["area_holds"][0]["area"] == "infra_servers"
        assert sorted(x["device_id"] for x in rep["cmdlets_accepted"]) == sorted(
            [ids["exorg1"], ids["exorg2"]]
        )
        msgs = [
            (r[0], r[1])
            for r in await c.fetch(
                "SELECT device_id, message FROM events WHERE id = ANY($1::bigint[]) ORDER BY id",
                [int(x) for x in rep["stage_d_event_ids"]],
            )
        ]
        assert len(msgs) == 2
        assert msgs[0][0] is None and "13 -> 8" in msgs[0][1] and "winrm" in msgs[0][1]
        assert msgs[1][0] == ids["srv1"] and "Resume them to collect" in msgs[1][1]
        from netmon.links.report import out

        row = await c.fetchrow("SELECT version, created_at, report, event_id FROM upgrade_reports")

        class R:
            version, created_at, event_id = row["version"], row["created_at"], row["event_id"]
            report = json.loads(row["report"])

        view = out(R)
        assert view["area_holds"]["count"] == 1 and view["cmdlets_accepted"]["count"] == 2
        assert view["protection_exceptions"]["count"] == 2
        # down to 1.10 (0050's own refusal needs the force for its device-template links)
        monkeypatch.setenv("NETMON_FORCE_DOWNGRADE", "1")
        await _migrate(engine, "downgrade", before_links)
        got = await _dump_d(c)
        for key in dump:
            assert got[key] == dump[key], key
        assert not (NEW_TABLES | STAGE_D_TABLES) & await _tables(c)
    finally:
        await c.close()


@pytest.mark.parametrize("fdb", MODES, indirect=True)
async def test_no_area_on_holds_detached_sensors(fdb: tuple[str, Any, str]) -> None:
    """Every area OFF (the stage A fixture as is): the collector did not run in 1.10, so the
    detached sensor is disabled and held; the link is held; nothing else changes; resuming
    (enabling the sensor / activating the link) is the admin's."""
    url, engine, mode = fdb
    await _to_before(engine, mode)
    rev, _ = revision_of("FEWER-TOGGLES")
    c = await asyncpg.connect(_plain(url))
    try:
        ids = await _seed_110(c)
        enabled = {r[0]: r[1] for r in await c.fetch("SELECT id, enabled FROM sensors")}
        await _migrate(engine, "upgrade", rev)
        now = {r[0]: r[1] for r in await c.fetch("SELECT id, enabled FROM sensors")}
        assert {k for k in now if now[k] != enabled[k]} == {ids["detached"]}
        held = {(r[0], r[1]) for r in await c.fetch("SELECT kind, ref_id FROM upgrade_records")}
        assert held == {("binding", ids["b_active"]), ("sensor", ids["detached"])}
        rep = json.loads(await c.fetchval("SELECT report FROM upgrade_reports"))
        assert {h["kind"] for h in rep["area_holds"]} == {"link", "sensor"}
        assert rep["protection_exceptions"] == [] and rep["cmdlets_accepted"] == []
        # one event for the device (link and sensor together), none for the protections
        n = await c.fetchval(
            "SELECT count(*) FROM events WHERE id = ANY($1::bigint[])",
            [int(x) for x in rep["stage_d_event_ids"]],
        )
        assert n == 1
        assert RESOLVED_WIN["template"]["requires"]["feature"] == "infra_servers"
    finally:
        await c.close()


# ---------------------------------------------------------------- downgrade refusal
@pytest.mark.parametrize("fdb", MODES, indirect=True)
async def test_downgrade_refusal(
    fdb: tuple[str, Any, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    url, engine, mode = fdb
    await _to_before(engine, mode)
    rev, before = revision_of("FEWER-TOGGLES")
    c = await asyncpg.connect(_plain(url))
    monkeypatch.delenv("NETMON_FORCE_DOWNGRADE", raising=False)
    try:
        ids = await _seed_110(c)
        await _seed_exchange(c, ids)
        await _settings(
            c,
            feature_infra_applications_enabled=True,
            feature_infra_mgmt_cmdlets_enabled=True,
            infra_winrm_https_only=False,
        )
        await _migrate(engine, "upgrade", before)
        dump = await _dump_d(c)
        await _migrate(engine, "upgrade", rev)
        cases = (
            # a merged protection stored OFF
            (
                "INSERT INTO settings (key, value) VALUES "
                "('infra_block_excess_privileges', 'false')",
                "DELETE FROM settings WHERE key = 'infra_block_excess_privileges'",
                "merged protections",
            ),
            # an exception ended by an admin (1.10 would turn HTTPS-only off again for WinRM)
            (
                "DELETE FROM protection_exceptions WHERE area = 'winrm'",
                "INSERT INTO protection_exceptions (key, area, from_key) VALUES "
                "('infra_encrypted_transport_only', 'winrm', 'infra_winrm_https_only')",
                "exceptions ended",
            ),
            # an acceptance withdrawn
            (
                f"DELETE FROM sensor_risk_acceptances WHERE sensor_id = {ids['ps1']}",
                "INSERT INTO sensor_risk_acceptances (sensor_id, risk, origin) VALUES "
                f"({ids['ps1']}, 'mgmt_cmdlets', 'upgrade')",
                "1 withdrawn",
            ),
        )
        for change, undo, words in cases:
            await c.execute(change)
            with pytest.raises(RuntimeError, match="0053 downgrade refused") as e:
                await _migrate(engine, "downgrade", before)
            assert words in str(e.value), (words, str(e.value))
            assert "NETMON_FORCE_DOWNGRADE=1" in str(e.value)
            await c.execute(undo)
        # an acceptance given by an admin on the organisation that had not opted in
        ps3 = await c.fetchval(
            "INSERT INTO sensors (device_id, name, type, config, enabled, status, "
            "status_message, state, origin, interval_s) VALUES ($1, 'PowerShell collection', "
            '\'win_query\', \'{"binding_id": null, "query": "collector.status", '
            "\"source\": \"psrp\"}', true, 'up', '', '{}', 'auto', 60) RETURNING id",
            ids["exorg3"],
        )
        await c.execute(
            "INSERT INTO sensor_risk_acceptances (sensor_id, risk, origin) "
            "VALUES ($1, 'mgmt_cmdlets', 'user')",
            ps3,
        )
        with pytest.raises(RuntimeError, match="1 given"):
            await _migrate(engine, "downgrade", before)
        await c.execute("DELETE FROM sensors WHERE id = $1", ps3)
        # back as it was: exact, with no force
        await _migrate(engine, "downgrade", before)
        got = await _dump_d(c)
        for key in dump:
            assert got[key] == dump[key], key
        # forced: the changes are dropped and the 1.10 rows come back
        await _migrate(engine, "upgrade", rev)
        await c.execute(
            "INSERT INTO settings (key, value) VALUES ('infra_encrypted_transport_only', 'false')"
        )
        monkeypatch.setenv("NETMON_FORCE_DOWNGRADE", "1")
        await _migrate(engine, "downgrade", before)
        got = await _dump_d(c)
        for key in dump:
            assert got[key] == dump[key], key
    finally:
        await c.close()
