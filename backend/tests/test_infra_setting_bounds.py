"""[infra-S5] Setting-bound channel thresholds (owner item 19): a channel bound normalised as
`{"setting": <key>, "param": <key> | None}` (B1's loader, S5-05) is resolved at evaluation —
the sensor's own stored threshold (F0 override) first, then the binding's param when it is a
number > 0, else the setting's current value. A settings change gives a new status at the next
evaluation without a rebind; the settings and the params are read once per batch (the batch's
statement count does not grow with its sensors; counted on the writer's own connection only)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra.bindings import service as bsvc
from netmon.infra.collector import bounds, writer
from netmon.infra.collector.interface import CollectResult, QueryResult
from tests.conftest import make_device, requires_db
from tests.test_infra_sets import coll, sets_template  # noqa: F401 (fixtures)

WARN = {"setting": "infra_sql_backup_full_warning_h", "param": "backup_full_warning_h"}
DOWN = {"setting": "infra_sql_backup_full_down_h", "param": "backup_full_down_h"}
# B1's normalised shape: the numbers stay (the settings' defaults), `bounds_from` beside them
CHANNEL = {"key": "full_backup_age_h", "from": "age_h", "unit": "h", "warning_max": 168.0,
           "down_max": 336.0, "bounds_from": {"warning_max": WARN, "down_max": DOWN}}  # fmt: skip
SETTINGS = {"infra_sql_backup_full_warning_h": 168, "infra_sql_backup_full_down_h": 336}


# ---------------------------------------------------------------- pure
def test_resolve_order() -> None:
    assert bounds.resolve_ref(WARN, {}, SETTINGS) == 168
    assert bounds.resolve_ref(WARN, {"backup_full_warning_h": 0}, SETTINGS) == 168  # default
    assert bounds.resolve_ref(WARN, {"backup_full_warning_h": None}, SETTINGS) == 168
    assert bounds.resolve_ref(WARN, {"backup_full_warning_h": 24}, SETTINGS) == 24
    assert bounds.resolve_ref(WARN, {"backup_full_warning_h": -1}, SETTINGS) == 168
    assert bounds.resolve_ref({"setting": "infra_sql_backup_full_warning_h", "param": None},
                              {"backup_full_warning_h": 5}, SETTINGS) == 168  # fmt: skip
    assert bounds.stored_bound(CHANNEL, "warning_max") is None
    assert bounds.stored_bound({"key": "x", "warning_max": 3}, "warning_max") == 3.0
    assert bounds.resolve_ref(WARN, {}, {}, 168.0) == 168.0  # the number: only the fallback
    assert bounds.has_refs([CHANNEL]) and not bounds.has_refs([{"key": "x", "warning_max": 1}])
    # the bind stores NULL for a reference (never the dict)
    row = bsvc._channels([CHANNEL])[0]  # noqa: SLF001
    assert (row.warning_max, row.down_max) == (None, None)


def _row(**t: Any) -> Any:
    b = {"warning_min": None, "warning_max": None, "down_min": None, "down_max": None, **t}
    return SimpleNamespace(key="full_backup_age_h", unit="h", **b)


def _eval(age: float, params: dict[str, Any], settings: dict[str, Any], **override: Any) -> Any:
    res = CollectResult("j", "db", 1, "2026-12-04T10:00:00Z", "2026-12-04T10:00:01Z", "ok",
                        results=[QueryResult("q", 7, "ok", rows=[{"age_h": age}])])  # fmt: skip
    t = writer.Target(1, "sensor", "q", 7, {"id": "s", "channels": [CHANNEL]})
    return writer.evaluate_target(
        t, writer.WriteItem(res, [t]), [_row(**override)], {}, bound_values=(params, settings)
    )


def test_evaluation_order() -> None:
    assert _eval(100, {}, SETTINGS).status == "up"
    assert _eval(200, {}, SETTINGS).status == "warning"
    assert _eval(400, {}, SETTINGS).status == "down"
    # the setting changed: the next evaluation follows it
    assert _eval(100, {}, {**SETTINGS, "infra_sql_backup_full_warning_h": 50}).status == "warning"
    # the binding's param wins over the setting
    assert _eval(200, {"backup_full_warning_h": 300}, SETTINGS).status == "up"
    # the sensor's own threshold (F0 override) wins over both
    ev = _eval(200, {"backup_full_warning_h": 300}, SETTINGS, warning_max=150.0)
    assert ev.status == "warning" and ev.channels[0].thresholds["warning_max"] == 150.0
    # without bound values (no reference in the batch): the stored thresholds only
    res = CollectResult("j", "db", 1, "2026-12-04T10:00:00Z", "2026-12-04T10:00:01Z", "ok",
                        results=[QueryResult("q", 7, "ok", rows=[{"age_h": 999}])])  # fmt: skip
    t = writer.Target(1, "sensor", "q", 7, {"id": "s", "channels": [CHANNEL]})
    assert writer.evaluate_target(t, writer.WriteItem(res, [t]), [_row()], {}).status == "up"


# ---------------------------------------------------------------- through the writer
PLAIN = {k: v for k, v in CHANNEL.items() if k != "bounds_from"}


async def _setup(
    rt: Any, admin: httpx.AsyncClient, n: int, params: dict[str, Any], ch: dict[str, Any] = CHANNEL
) -> list[Any]:
    from netmon.models import Sensor

    d = await make_device(admin, name=f"sqlb{n}-{len(str(ch))}", host="192.0.2.70")
    snap = {"params": params, "sensors": [{"id": "s", "channels": [ch]}]}
    out = []
    async with rt.sessionmaker() as s:
        bid = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, instance_key, params, resolved, resolved_digest) VALUES "
                    "(:d, 'mssql_instance', 1, 'builtin', :k, CAST(:p AS jsonb), "
                    "CAST(:r AS jsonb), repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"], "k": f"i{n}", "p": json.dumps(params), "r": json.dumps(snap)},
            )
        ).scalar_one()
        for i in range(n):
            sen = Sensor(
                device_id=d["id"], name=f"db{i}", type="db_query",
                config={"binding_id": bid, "query": "q", "sensor": "s"}, interval_s=60,
                enabled=True, status="unknown", status_message="", state={}, sort_order=0,
                channels=bsvc._channels([ch]), origin="template:mssql_instance",  # noqa: SLF001
            )  # fmt: skip
            s.add(sen)
            await s.flush()
            out.append((int(sen.id), int(bid), d["id"], ch))
        await s.commit()
    return out


async def _feed(rt: Any, targets: list[Any], age: float) -> None:
    at = "2026-12-04T10:00:00Z"
    items = []
    for sid, bid, did, ch in targets:
        q = QueryResult("q", bid, "ok", rows=[{"age_h": age}])
        res = CollectResult("j", "db", did, at, at, "ok", results=[q])
        t = writer.Target(sid, "sensor", "q", bid, {"id": "s", "channels": [ch]})
        items.append(writer.WriteItem(res, [t]))
    await writer.apply_batch(rt, items)


async def _status(rt: Any, sid: int) -> str:
    async with rt.sessionmaker() as s:
        return str(
            (
                await s.execute(text("SELECT status FROM sensors WHERE id = :i"), {"i": sid})
            ).scalar_one()
        )


@requires_db
async def test_setting_change_param_and_override(rt: Any, admin: httpx.AsyncClient) -> None:
    try:
        tg = await _setup(rt, admin, 1, {"backup_full_warning_h": 0})
        sid, bid = tg[0][0], tg[0][1]
        await _feed(rt, tg, 200)
        assert await _status(rt, sid) == "warning"  # 200 h > 168 h (the setting)
        assert await _eff(admin, sid) == {
            "value": 168.0, "source": "setting",
            "setting": "infra_sql_backup_full_warning_h", "param": "backup_full_warning_h",
        }  # fmt: skip
        new = {"infra_sql_backup_full_warning_h": 300, "infra_sql_backup_full_down_h": 400}
        r = await admin.put("/api/settings", json=new)
        assert r.status_code == 200, r.text
        await _feed(rt, tg, 200)
        assert await _status(rt, sid) == "up"  # no rebind: the next evaluation follows
        got = await _eff(admin, sid)
        assert (got["value"], got["source"]) == (300.0, "setting")
        # the binding's param (> 0) wins over the setting
        async with rt.sessionmaker() as s:
            await s.execute(
                text("UPDATE template_bindings SET params = '{\"backup_full_warning_h\": 100}' "
                     "WHERE id = :b"), {"b": bid},
            )  # fmt: skip
            await s.commit()
        await _feed(rt, tg, 200)
        assert await _status(rt, sid) == "warning"
        got = await _eff(admin, sid)
        assert (got["value"], got["source"]) == (100.0, "param")
        # the sensor's own threshold wins over both
        async with rt.sessionmaker() as s:
            await s.execute(
                text("UPDATE sensor_channels SET warning_max = 250 WHERE sensor_id = :s"),
                {"s": sid},
            )
            await s.commit()
        await _feed(rt, tg, 200)
        assert await _status(rt, sid) == "up"
        got = await _eff(admin, sid)
        assert (got["value"], got["source"]) == (250.0, "sensor")
        # the stored threshold stays null while a channel follows the setting / param
        async with rt.sessionmaker() as s:
            assert (
                await s.execute(
                    text("SELECT down_max FROM sensor_channels WHERE sensor_id = :s"), {"s": sid}
                )
            ).scalar_one() is None
    finally:
        await admin.put("/api/settings", json={"infra_sql_backup_full_warning_h": 168,
                                               "infra_sql_backup_full_down_h": 336})  # fmt: skip


async def _eff(admin: httpx.AsyncClient, sid: int, bound: str = "warning_max") -> Any:
    r = await admin.get(f"/api/sensors/{sid}")
    assert r.status_code == 200, r.text
    ch = r.json()["channels"][0]
    assert ch["warning_max"] is None or bound != "warning_max" or "effective_thresholds" in ch
    return ch["effective_thresholds"][bound]


async def _count(rt: Any, targets: list[Any]) -> int:
    """Statements on the writer's own connection: the one that locks the batch's sensors
    (`FROM sensors … FOR UPDATE`, only the writer runs it here)."""
    conns: dict[int, int] = {}
    mine: set[int] = set()

    def on(conn: Any, _cur: Any, statement: str, *_a: Any) -> None:
        k = id(conn.connection)
        conns[k] = conns.get(k, 0) + 1
        if "FROM sensors" in statement and "FOR UPDATE" in statement:
            mine.add(k)

    eng = rt.engine.sync_engine
    event.listen(eng, "before_cursor_execute", on)
    try:
        await _feed(rt, targets, 200)
    finally:
        event.remove(eng, "before_cursor_execute", on)
    assert len(mine) == 1, mine
    return conns[next(iter(mine))]


@requires_db
async def test_reads_once_per_batch(rt: Any, admin: httpx.AsyncClient) -> None:
    """The settings and the params are read once per batch: the setting-bound batch costs a
    constant over the same batch with plain thresholds, whatever its number of sensors."""
    b1, b6 = await _setup(rt, admin, 1, {}), await _setup(rt, admin, 6, {})
    p1, p6 = await _setup(rt, admin, 1, {}, PLAIN), await _setup(rt, admin, 6, {}, PLAIN)
    for tg in (b1, b6, p1, p6):  # warm-up: first evaluations add status events
        await _feed(rt, tg, 200)
    nb1, nb6, np1, np6 = [await _count(rt, tg) for tg in (b1, b6, p1, p6)]
    assert nb6 - nb1 == np6 - np1, (nb1, nb6, np1, np6)
    # the settings, the params; [1.11 stage D] + the protection exceptions read with the
    # settings (`settings.get_all`: its table check and its rows), once per batch too
    assert 0 < nb1 - np1 <= 4, (nb1, np1)
    # plain thresholds: the channel shape is unchanged (no `effective_thresholds`)
    r = await admin.get(f"/api/sensors/{p1[0][0]}")
    assert "effective_thresholds" not in r.json()["channels"][0]


# ---------------------------------------------------------------- other setting-backed forms
def test_set_max_skip_when_status_from_pure() -> None:
    from netmon.infra.sets import plan as splan
    from netmon.infra.sets import sync as ssync

    ref = {"setting": "infra_sql_database_sensor_max"}
    spec = {
        "id": "databases",
        "query": "q",
        "key": "name",
        "label": "name",
        "max": 500,  # the setting's default (B1's normalised shape)
        "max_from": ref,
        "sensor": {"channels": []},
    }
    key = ref["setting"]
    assert bounds.set_max(spec, {key: 2}, 500) == (2, key)
    assert bounds.set_max(spec, {key: 900}, 300)[0] == 300  # clamped to infra_set_max_instances
    assert bounds.set_max(spec, None, 800)[0] == 500  # the default without the settings
    assert bounds.set_max({"max": 7}, None, 5) == (5, None)
    rows = [{"name": f"db{i}"} for i in range(5)]
    got = splan.preview_counts(
        spec, rows, max_setting=500, settings={"infra_sql_database_sensor_max": 2}
    )
    assert (got["max"], got["with_sensor"], got["capped"]) == (2, 2, 3)
    assert got["max_setting"] == "infra_sql_database_sensor_max"
    plan = ssync.SyncPlan()
    plan.capped = 3
    msg = ssync._message(plan, "sql1", "Databases", 2, "infra_sql_database_sensor_max")  # noqa: SLF001
    assert "over the limit of 2, setting infra_sql_database_sensor_max" in msg
    skip = {
        "key": "full_backup_age_h",
        "from": "age_h",
        "warning_max": 1,
        "skip_when": {"field": "name", "in_setting": "infra_sql_backup_skip_databases"},
    }
    s = {"infra_sql_backup_skip_databases": ["model", "TempDB"]}
    assert bounds.skipped(skip, [{"name": "tempdb"}], s)
    assert not bounds.skipped(skip, [{"name": "appdb"}], s)
    assert not bounds.skipped(skip, [{"name": "tempdb"}], {"infra_sql_backup_skip_databases": []})
    sf = {"key": "n", "status_from": {"setting": "infra_sql_job_failed_status"}}
    assert bounds.status_from(sf, {"infra_sql_job_failed_status": "down"}) == "down"
    assert bounds.status_from(sf, {"infra_sql_job_failed_status": "bogus"}) is None
    assert bounds.uses_settings([skip]) and bounds.uses_settings([sf])


def test_skip_and_status_from_in_evaluation() -> None:
    skip = {
        "key": "full_backup_age_h",
        "from": "age_h",
        "warning_max": 1,
        "skip_when": {"field": "name", "in_setting": "infra_sql_backup_skip_databases"},
    }
    res = CollectResult(
        "j",
        "db",
        1,
        "2026-12-04T10:00:00Z",
        "2026-12-04T10:00:01Z",
        "ok",
        results=[QueryResult("q", 7, "ok", rows=[{"name": "tempdb", "age_h": 99}])],
    )
    t = writer.Target(1, "sensor", "q", 7, {"id": "s", "channels": [skip]})
    row = SimpleNamespace(
        key="full_backup_age_h",
        unit="h",
        warning_min=None,
        warning_max=1.0,
        down_min=None,
        down_max=None,
    )
    on = {"infra_sql_backup_skip_databases": ["tempdb"]}
    ev = writer.evaluate_target(t, writer.WriteItem(res, [t]), [row], {}, bound_values=({}, on))
    assert ev.status == "unknown" and ev.channels[0].value is None  # never an alert
    off = {"infra_sql_backup_skip_databases": []}
    ev = writer.evaluate_target(t, writer.WriteItem(res, [t]), [row], {}, bound_values=({}, off))
    assert ev.status == "warning" and ev.channels[0].value == 99
    sf = {
        "key": "n",
        "compute": {"op": "count"},
        "warning_max": 0,
        "status_from": {"setting": "infra_sql_job_failed_status"},
    }
    t = writer.Target(1, "rollup", "q", 7, {"id": "jobs_failed", "channels": [sf]})
    nrow = SimpleNamespace(
        key="n", unit="", warning_min=None, warning_max=0.0, down_min=None, down_max=None
    )
    # a rollup channel with skip_when: the listed rows are left out of its computation
    two = CollectResult(
        "j",
        "db",
        1,
        "2026-12-04T10:00:00Z",
        "2026-12-04T10:00:01Z",
        "ok",
        results=[QueryResult("q", 7, "ok", rows=[{"name": "tempdb"}, {"name": "appdb"}])],
    )
    rc = {
        "key": "n",
        "compute": {"op": "count"},
        "warning_max": 0,
        "skip_when": {"field": "name", "in_setting": "infra_sql_backup_skip_databases"},
    }
    rt_ = writer.Target(1, "rollup", "q", 7, {"id": "overdue", "channels": [rc]})
    for listed, n in ((["TEMPDB"], 1.0), ([], 2.0), (["tempdb", "appdb"], 0.0)):
        ev = writer.evaluate_target(
            rt_,
            writer.WriteItem(two, [rt_]),
            [nrow],
            {},
            bound_values=({}, {"infra_sql_backup_skip_databases": listed}),
        )
        assert ev.channels[0].value == n, listed
    for st in ("warning", "down"):
        ev = writer.evaluate_target(
            t,
            writer.WriteItem(res, [t]),
            [nrow],
            {},
            bound_values=({}, {"infra_sql_job_failed_status": st}),
        )
        assert ev.status == st


@requires_db
async def test_setting_forms_through_sync_and_writer(
    rt: Any,
    admin: httpx.AsyncClient,
    sets_template: None,  # noqa: F811 (the fixture)
    coll: Any,  # noqa: F811 (the fixture)
) -> None:
    """Through the real sync and writer: a set `max` that follows infra_sql_database_sensor_max,
    an instance channel skipped by infra_sql_backup_skip_databases, a rollup whose crossed
    status is infra_sql_job_failed_status — each changed in the settings without a rebind."""
    from datetime import timedelta

    from tests.test_infra_sets import T0, _bind, _feed, _q, _rows, _sensors, _sets

    b = await _bind(admin, "sqlset1")
    snap = (await _q(rt, "SELECT resolved FROM template_bindings WHERE id = :b", b=b["id"]))[0][
        "resolved"
    ]
    svc = next(s for s in snap["instance_sets"] if s["id"] == "svc")
    svc["max_from"] = {"setting": "infra_sql_database_sensor_max"}  # `max` stays 3
    svc["sensor"]["channels"] = [
        {
            "key": "v",
            "from": "f1",
            "warning_max": 50,
            "skip_when": {"field": "key", "in_setting": "infra_sql_backup_skip_databases"},
        }
    ]
    hot = next(r for r in snap["rollups"] if r["id"] == "hot")
    hot["channels"][0]["status_from"] = {"setting": "infra_sql_job_failed_status"}
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE template_bindings SET resolved = CAST(:r AS jsonb) WHERE id = :b"),
            {"r": json.dumps(snap), "b": b["id"]},
        )
        await s.commit()
    new = {
        "infra_sql_database_sensor_max": 2,
        "infra_sql_backup_skip_databases": ["i0"],
        "infra_sql_job_failed_status": "warning",
    }
    assert (await admin.put("/api/settings", json=new)).status_code == 200
    try:
        rows = _rows(6)
        await _feed(rt, coll, b, rows, T0)
        sets = await _sets(admin, b)
        assert sets["svc"]["counts"]["monitored"] == 2 and sets["svc"]["max_instances"] == 2
        assert sets["svc"]["last_sync_result"]["limit_setting"] == "infra_sql_database_sensor_max"
        evs = await _q(rt, "SELECT message FROM events WHERE kind = 'infra_sync' ORDER BY id")
        assert any("setting infra_sql_database_sensor_max" in e["message"] for e in evs)
        await _feed(rt, coll, b, rows, T0 + timedelta(seconds=60))
        s = await _sensors(rt, b["device_id"])
        assert s["Svc Item i0000"]["status"] == "unknown"  # skipped: no value, no alert
        assert s["Svc Item i0001"]["status"] == "warning"  # 60 > 50
        assert s["Hot"]["status"] == "warning"
        # the settings change; no rebind
        new = {
            "infra_sql_database_sensor_max": 4,
            "infra_sql_backup_skip_databases": [],
            "infra_sql_job_failed_status": "down",
        }
        assert (await admin.put("/api/settings", json=new)).status_code == 200
        await _feed(rt, coll, b, rows, T0 + timedelta(hours=1, seconds=60))  # the next sync
        await _feed(rt, coll, b, rows, T0 + timedelta(hours=1, seconds=120))
        sets = await _sets(admin, b)
        assert sets["svc"]["counts"]["monitored"] == 4 and sets["svc"]["max_instances"] == 4
        s = await _sensors(rt, b["device_id"])
        assert s["Svc Item i0000"]["status"] == "warning"  # evaluated again
        assert s["Hot"]["status"] == "down"  # the crossed status follows the setting
    finally:
        back = {
            "infra_sql_database_sensor_max": 500,
            "infra_sql_backup_skip_databases": ["model", "tempdb"],
            "infra_sql_job_failed_status": "warning",
        }
        await admin.put("/api/settings", json=back)


@requires_db
async def test_patch_of_a_setting_backed_max_is_refused(
    rt: Any,
    admin: httpx.AsyncClient,
    sets_template: None,  # noqa: F811 (the fixture)
    coll: Any,  # noqa: F811 (the fixture)
) -> None:
    """A set whose max follows a setting refuses a PATCH of its max (422, nothing changed,
    the setting named); a set without `max_from` accepts it as before."""
    from tests.test_infra_sets import _bind, _q, _sets

    b = await _bind(admin, "sqlpatch1")
    snap = (await _q(rt, "SELECT resolved FROM template_bindings WHERE id = :b", b=b["id"]))[0][
        "resolved"
    ]
    svc = next(s for s in snap["instance_sets"] if s["id"] == "svc")
    svc["max_from"] = {"setting": "infra_sql_database_sensor_max"}
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE template_bindings SET resolved = CAST(:r AS jsonb) WHERE id = :b"),
            {"r": json.dumps(snap), "b": b["id"]},
        )
        await s.commit()
    sets = await _sets(admin, b)
    before = sets["svc"]["max_instances"]
    r = await admin.patch(f"/api/infra/sets/{sets['svc']['id']}",
                          json={"max_instances": 2, "sync_interval_s": 600})  # fmt: skip
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert err["code"] == "set_max_follows_setting"
    d = err["details"][0]
    assert d["loc"] == ["body", "max_instances"]
    assert d["setting"] == "infra_sql_database_sensor_max"
    assert "infra_sql_database_sensor_max" in d["message_l10n"]["en"]
    assert "infra_sql_database_sensor_max" in d["message_l10n"]["he"]
    after = (await _sets(admin, b))["svc"]
    assert (
        after["max_instances"] == before
        and after["sync_interval_s"] == sets["svc"]["sync_interval_s"]
    )  # nothing changed
    # other fields of that set still change; a set without max_from takes a max as today
    r = await admin.patch(f"/api/infra/sets/{sets['svc']['id']}", json={"sync_interval_s": 600})
    assert r.status_code == 200 and r.json()["sync_interval_s"] == 600
    r = await admin.patch(f"/api/infra/sets/{sets['inv']['id']}", json={"max_instances": 4})
    assert r.status_code == 200 and r.json()["max_instances"] == 4


# ------------------------------------------------------------------ [infra-S6] items 26 / 27: `off`
def _rollup_eval(status_setting: Any) -> Any:
    sf = {
        "key": "n",
        "compute": {"op": "count"},
        "warning_max": 0,
        "status_from": {"setting": "infra_exchange_db_not_preferred_status"},
    }
    res = CollectResult(
        "j", "ldap", 1, "2026-12-04T10:00:00Z", "2026-12-04T10:00:01Z", "ok",
        results=[QueryResult("q", 7, "ok", rows=[{"name": "DB-SE-02"}])],
    )  # fmt: skip
    t = writer.Target(1, "rollup", "q", 7, {"id": "databases_not_preferred", "channels": [sf]})
    nrow = SimpleNamespace(
        key="n", unit="", warning_min=None, warning_max=0.0, down_min=None, down_max=None
    )
    settings = {"infra_exchange_db_not_preferred_status": status_setting}
    ev = writer.evaluate_target(t, writer.WriteItem(res, [t]), [nrow], {},
                                bound_values=({}, settings))  # fmt: skip
    return ev, bounds.effective([sf], {"n": nrow}, {}, settings)


@pytest.mark.parametrize(("setting", "status"), [("off", "up"), ("warning", "warning"),
                                                 ("down", "down")])  # fmt: skip
def test_status_from_off_is_shown_only(setting: str, status: str) -> None:
    ev, eff = _rollup_eval(setting)
    assert ev.status == status and ev.channels[0].status == status
    assert ev.channels[0].value == 1.0  # collected and shown in every case
    assert eff["n"]["status"] == {
        "value": setting, "source": "setting",
        "setting": "infra_exchange_db_not_preferred_status", "param": None,
    }  # fmt: skip
    sf = {"status_from": {"setting": "infra_exchange_db_not_preferred_status"}}
    assert bounds.status_from(sf, {"infra_exchange_db_not_preferred_status": setting}) == setting


@requires_db
async def test_status_off_applies_at_the_next_collection(
    rt: Any,
    admin: httpx.AsyncClient,
    sets_template: None,  # noqa: F811 (the fixture)
    coll: Any,  # noqa: F811 (the fixture)
) -> None:
    """Item 26 through the real writer: warning → off (shown, `up`) → down, each a settings
    change applied at the next collection, never a rebind."""
    from datetime import timedelta

    from tests.test_infra_sets import T0, _bind, _feed, _q, _rows, _sensors

    b = await _bind(admin, "exoff1")
    snap = (await _q(rt, "SELECT resolved FROM template_bindings WHERE id = :b", b=b["id"]))[0][
        "resolved"
    ]
    hot = next(r for r in snap["rollups"] if r["id"] == "hot")
    hot["channels"][0]["status_from"] = {"setting": "infra_exchange_db_not_preferred_status"}
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE template_bindings SET resolved = CAST(:r AS jsonb) WHERE id = :b"),
            {"r": json.dumps(snap), "b": b["id"]},
        )
        await s.commit()
    rows = _rows(6)
    key = "infra_exchange_db_not_preferred_status"
    try:
        await _feed(rt, coll, b, rows, T0)  # the first collection creates the set's sensors
        seen = []
        for i, value in enumerate(("warning", "off", "down")):
            assert (await admin.put("/api/settings", json={key: value})).status_code == 200
            await _feed(rt, coll, b, rows, T0 + timedelta(seconds=60 * (i + 1)))
            hs = (await _sensors(rt, b["device_id"]))["Hot"]
            seen.append(hs["status"])
        assert seen == ["warning", "up", "down"]
        hid = (await _sensors(rt, b["device_id"]))["Hot"]["id"]
        r = await admin.get(f"/api/sensors/{hid}")
        assert r.status_code == 200, r.text
        ch = r.json()["channels"][0]
        assert ch["last_value"] is not None  # shown
        assert ch["effective_thresholds"]["status"] == {
            "value": "down", "source": "setting", "setting": key, "param": None,
        }  # fmt: skip
    finally:
        await admin.put("/api/settings", json={key: "warning"})
