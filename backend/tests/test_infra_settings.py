"""[dash-D1] D1-B9: the dashboards toggle and the [dash-D1] limit keys through `PUT /api/settings`,
the dashboards router in `create_app`, `features.changed` on toggling."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from netmon.runtime import Runtime
from netmon.services.settings import DASHBOARD_LIMITS
from tests.conftest import requires_db

pytestmark = requires_db


async def test_defaults_off_and_router_wired(admin: httpx.AsyncClient) -> None:
    s = (await admin.get("/api/settings")).json()
    assert s["feature_dashboards_enabled"] is False
    for key, (default, _lo, _hi) in DASHBOARD_LIMITS.items():
        assert s[key] == default, key
    pub = (await admin.get("/api/settings/public")).json()["features"]
    assert pub["dashboards"] is False
    # the router is part of create_app: OFF -> 409 feature_disabled (not 404)
    r = await admin.get("/api/dashboards")
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"


async def test_toggle_dashboards_emits_features_changed(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    rt.hub.listeners.append(q)
    try:
        r = await admin.put("/api/settings", json={"feature_dashboards_enabled": True})
        assert r.status_code == 200, r.text
        assert r.json()["feature_dashboards_enabled"] is True
        assert rt.features.enabled("dashboards")
        msgs = []
        while not q.empty():
            msgs.append(q.get_nowait())
        changed = [m for m in msgs if m["type"] == "features.changed"]
        assert changed and changed[-1]["data"]["features"]["dashboards"] is True
        assert (await admin.get("/api/settings/public")).json()["features"]["dashboards"] is True
        r = await admin.get("/api/dashboards")
        assert r.status_code == 200, r.text
    finally:
        rt.hub.listeners.remove(q)
        r = await admin.put("/api/settings", json={"feature_dashboards_enabled": False})
        assert r.status_code == 200
    assert not rt.features.enabled("dashboards")
    assert (await admin.get("/api/dashboards")).status_code == 409


@pytest.mark.parametrize("key", sorted(DASHBOARD_LIMITS))
async def test_limit_keys_ranges(admin: httpx.AsyncClient, key: str) -> None:
    default, lo, hi = DASHBOARD_LIMITS[key]
    for good in (lo, hi):
        r = await admin.put("/api/settings", json={key: good})
        assert r.status_code == 200, (key, good, r.text)
        assert r.json()[key] == good
        assert (await admin.get("/api/settings")).json()[key] == good
    for bad in (lo - 1, hi + 1, "x", True, 1.5):
        r = await admin.put("/api/settings", json={key: bad})
        assert r.status_code == 422, (key, bad, r.text)
    assert (await admin.get("/api/settings")).json()[key] == hi  # nothing applied
    # null / omitted keeps
    r = await admin.put("/api/settings", json={key: None})
    assert r.status_code == 200 and r.json()[key] == hi
    r = await admin.put("/api/settings", json={key: default})
    assert r.json()[key] == default


async def test_ws_limit_reaches_the_socket_reader(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.api.ws import _max_ids

    assert await _max_ids(rt) == DASHBOARD_LIMITS["ws_subscription_max_ids"][0]
    r = await admin.put("/api/settings", json={"ws_subscription_max_ids": 100})
    assert r.status_code == 200
    assert await _max_ids(rt) == 100
    await admin.put("/api/settings", json={"ws_subscription_max_ids": 5000})


async def test_legacy_teams_key_is_ignored(admin: httpx.AsyncClient) -> None:
    """[teams-T] the 2b-3 Teams-channel toggle key is never the teams feature: accepted and
    ignored (not stored, not returned), whatever the registry holds."""
    r = await admin.put("/api/settings", json={"feature_teams_enabled": True})
    assert r.status_code == 200 and "feature_teams_enabled" not in r.json()
    assert r.json()["feature_user_teams_enabled"] is False


async def test_viewer_cannot_write(viewer: httpx.AsyncClient) -> None:
    r = await viewer.put("/api/settings", json={"feature_dashboards_enabled": True})
    assert r.status_code == 403


# ---------------------------------------------------------------- [infra-F0] IT-X6
INFRA_KEYS_CONTRACT = {  # data-model § [infra-F0] Settings keys: default (None = automatic), range
    "infra_auth_backoff_failures": (2, 1, 10),
    "infra_auth_backoff_initial_s": (3600, 60, 86_400),
    "infra_auth_backoff_max_s": (86_400, 3600, 604_800),
    "infra_auth_backoff_targets": (5, 1, 1000),
    "infra_auth_backoff_window_s": (600, 60, 86_400),
    "infra_collect_concurrency": (None, 1, 1024),
    "infra_sessions_per_target": (1, 1, 8),
    "infra_result_queue_max": (10_000, 100, 1_000_000),
    "infra_write_batch_max": (None, 10, 5000),
    "infra_response_max_bytes": (4_194_304, 65_536, 67_108_864),
    "infra_query_max_rows": (5000, 100, 1_000_000),
    "infra_set_max_instances": (500, 1, 100_000),
    "infra_view_max_rows": (5000, 100, 1_000_000),
    "infra_binding_snapshot_max_bytes": (262_144, 65_536, 4_194_304),
    "infra_version_probe_interval_s": (86_400, 3600, 604_800),
    "infra_instance_event_threshold": (5, 1, 1000),
    "infra_lag_warning_s": (30, 5, 3600),
    "infra_lag_critical_s": (120, 10, 86_400),
    "infra_first_collection_spread_s": (60, 0, 600),  # IT-X27
    "infra_first_collection_burst": (10, 1, 10_000),  # IT-X27
    "infra_unbind_max_rounds": (3, 1, 20),  # IT.3.14 the unbind's lock loop
    "infra_unbind_max_restarts": (3, 0, 5),
    "infra_unbind_backoff_ms": (50, 0, 1000),
}
INFRA_FLAGS_CONTRACT = {
    "infra_user_sql_allowed": False,
    "templates_auto_upgrade": False,
    "infra_auth_backoff_enabled": True,
    "infra_unknown_on_collection_failure": True,
    # [1.11 stage D] merged protections (design §5; tests/test_fewer_toggles_api.py)
    "infra_block_excess_privileges": True,
    "infra_encrypted_transport_only": True,
}


def _automatic(rt: Runtime, key: str) -> int:
    import os

    if key == "infra_collect_concurrency":
        return min(64, 8 * max(1, os.cpu_count() or 1))
    if key in ("infra_collect_threads_vsphere", "infra_collect_threads_winrm"):  # [infra-S1/S3]
        return min(8, max(2, os.cpu_count() or 1))
    return 500 if rt.timescale_enabled else 250


def test_registry_matches_the_contract() -> None:
    from netmon.services import settings as s

    assert {k: v[1:] for k, v in s.INFRA_LIMITS.items()} == {
        k: v[1:] for k, v in INFRA_KEYS_CONTRACT.items()
    }
    assert s.INFRA_FLAGS == INFRA_FLAGS_CONTRACT
    assert set(s.ADAPTIVE_KEYS) == {k for k, v in INFRA_KEYS_CONTRACT.items() if v[0] is None} | {
        "infra_collect_threads_vsphere",  # [infra-S1] (tests/test_infra_vsphere_settings.py)
        "infra_collect_threads_winrm",  # [infra-S3] (tests/test_infra_servers_settings.py)
    }
    # every key has its one-line reason
    assert set(s.INFRA_REASONS) == set(s.INFRA_LIMITS) | set(s.INFRA_FLAGS)
    assert all(20 < len(r) <= 160 for r in s.INFRA_REASONS.values())


async def test_infra_defaults(rt: Runtime, admin: httpx.AsyncClient) -> None:
    s = (await admin.get("/api/settings")).json()
    for key, (default, _lo, _hi) in INFRA_KEYS_CONTRACT.items():
        want = _automatic(rt, key) if default is None else default
        assert s[key] == want, key
    for key, default in INFRA_FLAGS_CONTRACT.items():
        assert s[key] is default, key
    # automatic defaults are never written as rows at setup (they keep following the host)
    from sqlalchemy import select

    from netmon.models import Setting

    async with rt.sessionmaker() as session:
        keys = set((await session.execute(select(Setting.key))).scalars())
    assert not keys & {"infra_collect_concurrency", "infra_write_batch_max"}


@pytest.mark.parametrize("key", sorted(INFRA_KEYS_CONTRACT))
async def test_infra_limit_ranges(rt: Runtime, admin: httpx.AsyncClient, key: str) -> None:
    default, lo, hi = INFRA_KEYS_CONTRACT[key]
    if key == "infra_lag_warning_s":
        await admin.put("/api/settings", json={"infra_lag_critical_s": 86_400})
    if key == "infra_lag_critical_s":
        await admin.put("/api/settings", json={"infra_lag_warning_s": 5})
    for good in (lo, hi):
        r = await admin.put("/api/settings", json={key: good})
        assert r.status_code == 200, (key, good, r.text)
        assert r.json()[key] == good
    for bad in (lo - 1, hi + 1, "5", True, 1.5, [1]):
        r = await admin.put("/api/settings", json={key: bad})
        assert r.status_code == 422, (key, bad, r.text)
        assert r.json()["error"]["details"][0]["loc"][:2] == ["body", key]
    assert (await admin.get("/api/settings")).json()[key] == hi  # nothing applied
    r = await admin.put("/api/settings", json={key: None})
    assert r.status_code == 200
    if default is None:  # null -> automatic again
        assert r.json()[key] == _automatic(rt, key)
    else:  # null keeps
        assert r.json()[key] == hi
        await admin.put("/api/settings", json={key: default})
    if key == "infra_lag_warning_s":
        await admin.put("/api/settings", json={"infra_lag_critical_s": 120})
    await admin.put("/api/settings", json={"infra_lag_critical_s": 120})
    await admin.put("/api/settings", json={"infra_lag_warning_s": 30})


@pytest.mark.parametrize("key", sorted(INFRA_FLAGS_CONTRACT))
async def test_infra_flags_strict(admin: httpx.AsyncClient, key: str) -> None:
    default = INFRA_FLAGS_CONTRACT[key]
    for bad in (1, 0, "true", "yes"):
        r = await admin.put("/api/settings", json={key: bad})
        assert r.status_code == 422, (key, bad, r.text)
    r = await admin.put("/api/settings", json={key: not default})
    assert r.status_code == 200 and r.json()[key] is (not default)
    r = await admin.put("/api/settings", json={key: default})
    assert r.json()[key] is default


async def test_lag_critical_above_warning(admin: httpx.AsyncClient) -> None:
    r = await admin.put("/api/settings", json={"infra_lag_critical_s": 30})
    assert r.status_code == 422, r.text
    assert r.json()["error"]["details"][0]["loc"] == ["body", "infra_lag_critical_s"]
    r = await admin.put("/api/settings", json={"infra_lag_warning_s": 120})
    assert r.status_code == 422
    r = await admin.put(
        "/api/settings", json={"infra_lag_warning_s": 200, "infra_lag_critical_s": 300}
    )
    assert r.status_code == 200
    s = (await admin.get("/api/settings")).json()
    assert (s["infra_lag_warning_s"], s["infra_lag_critical_s"]) == (200, 300)
    r = await admin.put(
        "/api/settings", json={"infra_lag_warning_s": 30, "infra_lag_critical_s": 120}
    )
    assert r.status_code == 200


async def test_viewer_does_not_see_infra_settings(viewer: httpx.AsyncClient) -> None:
    assert (await viewer.get("/api/settings")).status_code == 403
    pub = (await viewer.get("/api/settings/public")).json()
    assert not [k for k in pub if k.startswith("infra_")]


async def test_change_reaches_the_running_collector(rt: Runtime, admin: httpx.AsyncClient) -> None:
    from netmon.infra.collector.runtime import InfraCollector

    c = InfraCollector(rt)
    old = rt.infra_collector
    rt.infra_collector = c
    try:
        await c.load_settings()
        r = await admin.put(
            "/api/settings",
            json={
                "infra_collect_concurrency": 3,
                "infra_sessions_per_target": 2,
                "infra_write_batch_max": 77,
                "infra_result_queue_max": 500,
                "infra_query_max_rows": 123,
                "infra_unknown_on_collection_failure": False,
            },
        )
        assert r.status_code == 200, r.text
        assert c.settings["infra_collect_concurrency"] == 3
        assert c._sem._value == 3  # noqa: SLF001
        assert c.pool.sessions_per_target == 2
        assert c.writer.batch_max == 77
        assert c.writer.stats.queue_max == 500
        assert c.exec_ctx().query_max_rows == 123
        assert c.settings["infra_unknown_on_collection_failure"] is False
        # null -> automatic again, also in the collector
        r = await admin.put(
            "/api/settings",
            json={"infra_collect_concurrency": None, "infra_write_batch_max": None},
        )
        assert c.settings["infra_collect_concurrency"] == _automatic(
            rt, "infra_collect_concurrency"
        )
        assert c.writer.batch_max == _automatic(rt, "infra_write_batch_max")
    finally:
        rt.infra_collector = old
        await c.end()
        await admin.put(
            "/api/settings",
            json={
                "infra_sessions_per_target": 1,
                "infra_result_queue_max": 10_000,
                "infra_query_max_rows": 5000,
                "infra_unknown_on_collection_failure": True,
            },
        )


# ---------------------------------------------------------------- [infra-F0] IT-X9
async def test_settings_automatic_signal(rt: Runtime, admin: httpx.AsyncClient) -> None:
    s = (await admin.get("/api/settings")).json()
    auto = s["settings_automatic"]
    assert set(auto) == {
        "infra_collect_concurrency",
        "infra_write_batch_max",
        "infra_collect_threads_vsphere",  # [infra-S1]
        "infra_collect_threads_winrm",  # [infra-S3]
    }
    for key, e in auto.items():  # fresh database: automatic, value = the top-level key
        assert e == {"value": _automatic(rt, key), "active": True}
        assert type(e["value"]) is int and s[key] == e["value"]
    assert auto["infra_write_batch_max"]["value"] == (500 if rt.timescale_enabled else 250)
    try:
        r = await admin.put("/api/settings", json={"infra_write_batch_max": 100})
        put = r.json()
        assert put["infra_write_batch_max"] == 100
        assert put["settings_automatic"]["infra_write_batch_max"] == {
            "value": _automatic(rt, "infra_write_batch_max"),
            "active": False,
        }
        assert put["settings_automatic"]["infra_collect_concurrency"]["active"] is True
        assert (await admin.get("/api/settings")).json() == put  # PUT answer = following GET
        same = _automatic(rt, "infra_collect_concurrency")  # pinned at the same number
        r = await admin.put("/api/settings", json={"infra_collect_concurrency": same})
        assert r.json()["settings_automatic"]["infra_collect_concurrency"] == {
            "value": same,
            "active": False,
        }
        # read-only: ignored in a PUT body
        r = await admin.put(
            "/api/settings",
            json={"settings_automatic": {"infra_write_batch_max": {"value": 1, "active": True}}},
        )
        assert r.status_code == 200 and r.json() == put | {
            "infra_collect_concurrency": same,
            "settings_automatic": r.json()["settings_automatic"],
        }
        assert r.json()["settings_automatic"]["infra_write_batch_max"]["active"] is False
    finally:
        r = await admin.put(
            "/api/settings",
            json={"infra_write_batch_max": None, "infra_collect_concurrency": None},
        )
    assert all(e["active"] for e in r.json()["settings_automatic"].values())
    assert r.json()["infra_write_batch_max"] == _automatic(rt, "infra_write_batch_max")


async def test_settings_automatic_follows_the_registry(
    admin: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.services import settings as s

    before = (await admin.get("/api/settings")).json()
    monkeypatch.setitem(s.ADAPTIVE, "infra_dummy_auto", lambda: 7)
    after = (await admin.get("/api/settings")).json()
    assert after["settings_automatic"]["infra_dummy_auto"] == {"value": 7, "active": True}
    assert {k: v for k, v in after.items() if k != "settings_automatic"} == {
        k: v for k, v in before.items() if k != "settings_automatic"
    }


def test_no_automatic_key_is_a_secret() -> None:
    from netmon.services import audit, secretbox
    from netmon.services import settings as s

    for key in s.ADAPTIVE:
        assert key not in secretbox.SEALED_SETTINGS
        assert not any(key.endswith(n) for n in audit.SECRET_NAMES), key
