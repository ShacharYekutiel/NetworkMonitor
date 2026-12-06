"""[infra-F0] F0-08 authentication back-off and collection status (data-model § Collection state,
§ Collection status sensor): 2 failures -> 1 h, doubling, cap; a credential failing on more than
5 devices in 10 minutes is paused everywhere; an edit or "retry now" clears it; timeouts and
missing credentials never back off; the off switch; members unknown without grouping and down
(one grouped message) with grouping; the retry / collection API."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra import credentials as cr
from netmon.infra.collector.runtime import InfraCollector
from netmon.templates import registry
from tests.conftest import make_device, requires_db

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "sim" / "httpapp"))
from harness import Appliance, fixture_template, start_appliance  # noqa: E402

PW = "right-pw-for-tests"  # test credential, never a real one
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


# ---------------------------------------------------------------- pure
def test_next_state_rules() -> None:
    s = cr.BackoffSettings()
    st = cr.PairState()
    st = cr.next_state(st, "failed", "auth_failed", NOW, s)
    assert (st.auth_failures, st.backoff_until) == (1, None)
    lengths = []
    for _ in range(8):
        st = cr.next_state(st, "failed", "auth_failed", NOW, s)
        lengths.append(int((st.backoff_until - NOW).total_seconds()))
    assert lengths == [3600, 7200, 14_400, 28_800, 57_600, 86_400, 86_400, 86_400]
    # only authentication failures count; a success clears
    for cls in ("timeout", "no_credentials", "refused", "protocol"):
        assert cr.next_state(st, "failed", cls, NOW, s) == st
    assert cr.next_state(st, "ok", None, NOW, s) == cr.PairState(0, None)
    assert cr.next_state(st, "partial", None, NOW, s) == cr.PairState(0, None)
    # the off switch: counted, never paused
    off = cr.BackoffSettings(enabled=False)
    st = cr.next_state(cr.PairState(5), "failed", "auth_failed", NOW, off)
    assert st == cr.PairState(6, None)
    # settings shape the rule
    s3 = cr.BackoffSettings(failures=3, initial_s=60, max_s=100)
    assert cr.backoff_length(2, s3) == 0 and cr.backoff_length(3, s3) == 60
    assert cr.backoff_length(4, s3) == 100
    assert cr.global_pause(6, s) and not cr.global_pause(5, s) and not cr.global_pause(9, off)


def test_paused_message() -> None:
    m = cr.paused_message("HTTP", NOW + timedelta(hours=1), NOW)
    assert m == "HTTP authentication failed — paused 1 h to avoid locking the account"
    assert "10 min" in cr.paused_message("HTTP", NOW + timedelta(minutes=10), NOW)


# ---------------------------------------------------------------- collector
@pytest.fixture(scope="module")
def appliance() -> Iterator[Appliance]:
    app = start_appliance(version="2.4.1")
    try:
        yield app
    finally:
        app.stop()


@pytest.fixture
def templates(tmp_path: Path) -> Iterator[None]:
    import shutil

    shutil.copy(fixture_template("v1/qa_appliance.yaml"), tmp_path / "qa_appliance.yaml")
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    try:
        yield
    finally:
        registry.install(before)


@pytest.fixture
async def coll(rt: Any, admin: httpx.AsyncClient, templates: None) -> AsyncIterator[Any]:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.now = now  # type: ignore[attr-defined]
    c.running = True
    await c.load_settings()
    c.writer.start()
    old = rt.infra_collector
    rt.infra_collector = c
    try:
        yield c
    finally:
        rt.infra_collector = old
        await c.end()
        rt.features.values.pop("infra_applications", None)


async def _collect(c: Any, rt: Any) -> None:
    # the run-soon tasks of binds / edits made just before (their plan reload) finish first:
    # one interleaving with the reload below otherwise leaves a unit not due yet (IT-X27)
    await c.idle()
    c.now[0] += 4000
    await c.reload()
    await c.run_due()
    await c.writer.flush()
    await rt.drain()


async def _q(rt: Any, sql: str, **p: Any) -> list[dict[str, Any]]:
    async with rt.sessionmaker() as session:
        return [dict(r._mapping) for r in await session.execute(text(sql), p)]  # noqa: SLF001


async def _bound(admin: httpx.AsyncClient, app: Appliance, name: str, profile_id: int) -> int:
    d = await make_device(admin, name=name, host="127.0.0.1")
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/http_api", json={"profile_id": profile_id}
    )
    assert r.status_code == 200, r.text
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": "qa_appliance", "params": {"port": app.port}},
    )
    assert r.status_code == 201, r.text
    return int(d["id"])


async def _profile(admin: httpx.AsyncClient, pw: str, name: str = "API") -> int:
    r = await admin.post(
        "/api/connection-profiles",
        json={
            "kind": "http_api",
            "name": name,
            "credentials": {"auth": "basic", "username": "mon", "password": pw},
        },
    )
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def _authed(app: Appliance) -> int:
    return sum(1 for e in app.log() if e["auth"] == "basic")


@requires_db
async def test_backoff_retry_and_edit(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, coll: Any
) -> None:
    appliance.reset()
    appliance.auth("basic", username="mon", password=PW)
    await admin.put("/api/settings", json={"alert_grouping_enabled": False})
    pid = await _profile(admin, "wrong-pw")
    did = await _bound(admin, appliance, "bo1", pid)
    await _collect(coll, rt)
    st = (await admin.get(f"/api/devices/{did}/infra/collection")).json()["items"]
    assert [(s["source"], s["state"], s["error_class"]) for s in st] == [
        ("http", "failed", "auth_failed")
    ]
    assert st[0]["credential"] == "API" and st[0]["backoff_until"] is None
    await _collect(coll, rt)  # 2nd consecutive failure: back off 1 h
    st = (await admin.get(f"/api/devices/{did}/infra/collection")).json()["items"][0]
    assert st["state"] == "backoff" and st["backoff_until"] is not None
    assert "paused 1 h to avoid locking the account" in st["error"]
    sensors = await _q(
        rt, "SELECT status, status_message, config FROM sensors WHERE device_id = :d", d=did
    )
    status = [s for s in sensors if s["config"].get("query") == "collector.status"]
    members = [s for s in sensors if s["config"].get("binding_id")]
    assert status and status[0]["status"] == "down"
    assert "paused 1 h to avoid locking the account" in status[0]["status_message"]
    # without grouping, members read unknown (only the collection-status sensor alerts)
    assert members and all(m["status"] == "unknown" for m in members), members
    # paused: no further attempt reaches the target
    before = _authed(appliance)
    await _collect(coll, rt)
    assert _authed(appliance) == before
    # "retry now" clears the pair: the next collection tries again (and fails again)
    r = await admin.post(f"/api/devices/{did}/infra/collection/http/retry")
    assert r.status_code == 202
    rows = await _q(rt, "SELECT state, auth_failures, backoff_until FROM infra_collection_state")
    assert rows[0]["auth_failures"] == 0 and rows[0]["backoff_until"] is None
    await _collect(coll, rt)
    assert _authed(appliance) > before
    audit_rows = await _q(
        rt, "SELECT action FROM audit_log WHERE action = 'infra_collection.retry'"
    )
    assert len(audit_rows) == 1
    # fixing the profile clears the back-off and collection works again
    await _collect(coll, rt)  # 2nd failure after the retry: backoff again
    assert (await _q(rt, "SELECT state FROM infra_collection_state"))[0]["state"] == "backoff"
    r = await admin.patch(f"/api/connection-profiles/{pid}", json={"credentials": {"password": PW}})
    assert r.status_code == 200
    rows = await _q(rt, "SELECT state, backoff_until FROM infra_collection_state")
    assert rows[0]["backoff_until"] is None and rows[0]["state"] == "failed"
    coll.credentials_changed()
    await _collect(coll, rt)
    st = (await admin.get(f"/api/devices/{did}/infra/collection")).json()["items"][0]
    assert st["state"] == "ok" and st["error"] is None


@requires_db
async def test_grouping_on_members_down(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, coll: Any
) -> None:
    appliance.reset()
    appliance.auth("basic", username="mon", password=PW)
    await admin.put(
        "/api/settings", json={"alert_grouping_enabled": True, "alert_grouping_min_sensors": 1}
    )
    pid = await _profile(admin, "wrong-pw")
    did = await _bound(admin, appliance, "bo-g", pid)
    await _collect(coll, rt)
    sensors = await _q(
        rt, "SELECT status, status_message, config FROM sensors WHERE device_id = :d", d=did
    )
    members = [s for s in sensors if s["config"].get("binding_id")]
    assert members and all(m["status"] == "down" for m in members)
    assert all("authentication failed" in m["status_message"] for m in members)


@requires_db
async def test_switch_off_and_unknown_setting(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, coll: Any
) -> None:
    appliance.reset()
    appliance.auth("basic", username="mon", password=PW)
    await admin.put(
        "/api/settings",
        json={
            "alert_grouping_enabled": False,
            "infra_auth_backoff_enabled": False,
            "infra_unknown_on_collection_failure": False,
        },
    )
    try:
        pid = await _profile(admin, "wrong-pw")
        did = await _bound(admin, appliance, "bo-off", pid)
        for _ in range(3):
            await _collect(coll, rt)
        rows = await _q(
            rt, "SELECT state, auth_failures, backoff_until FROM infra_collection_state"
        )
        assert rows[0]["state"] == "failed" and rows[0]["auth_failures"] == 3
        assert rows[0]["backoff_until"] is None  # protection switched off: keeps trying
        sensors = await _q(rt, "SELECT status, config FROM sensors WHERE device_id = :d", d=did)
        members = [s for s in sensors if s["config"].get("binding_id")]
        assert members and all(m["status"] == "down" for m in members)  # setting OFF
    finally:
        await admin.put(
            "/api/settings",
            json={"infra_auth_backoff_enabled": True, "infra_unknown_on_collection_failure": True},
        )


@requires_db
async def test_credential_paused_everywhere(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, coll: Any
) -> None:
    appliance.reset()
    appliance.auth("basic", username="mon", password=PW)
    await admin.put("/api/settings", json={"alert_grouping_enabled": False})
    pid = await _profile(admin, "wrong-pw")
    ids = [await _bound(admin, appliance, f"bo-x{i}", pid) for i in range(6)]
    await _collect(coll, rt)  # one failure on 6 devices (> 5 within 10 minutes)
    paused = await _q(rt, "SELECT * FROM infra_credential_backoff")
    assert [(p["credential_ref"], p["failed_targets"]) for p in paused] == [(f"profile:{pid}", 6)]
    audit_rows = await _q(
        rt, "SELECT actor_type, changes FROM audit_log WHERE action = 'infra_credential.pause'"
    )
    assert audit_rows and audit_rows[0]["actor_type"] == "system"
    # a 7th device with the same credential is not tried at all
    before = _authed(appliance)
    seventh = await _bound(admin, appliance, "bo-x7", pid)
    await _collect(coll, rt)
    assert _authed(appliance) == before
    st = (await admin.get(f"/api/devices/{seventh}/infra/collection")).json()["items"][0]
    assert "paused" in st["error"] and "every device" in st["error"]
    # retry on one device clears the credential's global pause
    r = await admin.post(f"/api/devices/{ids[0]}/infra/collection/http/retry")
    assert r.status_code == 202
    assert await _q(rt, "SELECT * FROM infra_credential_backoff") == []


@requires_db
async def test_no_credentials_never_back_off(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, coll: Any
) -> None:
    """http_get runs without a credential when none resolves: a 401 is `denied`, never an
    authentication failure that backs off."""
    appliance.reset()
    appliance.auth("basic", username="mon", password=PW)
    d = await make_device(admin, name="bo-none", host="127.0.0.1")
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": "qa_appliance", "params": {"port": appliance.port}},
    )
    assert r.status_code == 201, r.text
    for _ in range(3):
        await _collect(coll, rt)
    rows = await _q(rt, "SELECT state, auth_failures, backoff_until FROM infra_collection_state")
    assert rows and rows[0]["auth_failures"] == 0 and rows[0]["backoff_until"] is None


@requires_db
async def test_preview_and_probe_use_the_credential_and_honour_backoff(
    rt: Any, admin: httpx.AsyncClient, appliance: Appliance, coll: Any
) -> None:
    """QA D2: the dry-run preview (and the bind-time version probe) authenticate with the
    device's resolved credential, like the collector; a credential paused by the back-off is
    not tried (its queries read `denied` with the paused message, no login attempt)."""
    appliance.reset()
    appliance.auth("basic", username="mon", password=PW)
    await admin.put("/api/settings", json={"alert_grouping_enabled": False})
    good = await _profile(admin, PW, "good")
    d = await make_device(admin, name="pv1", host="127.0.0.1")
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/http_api", json={"profile_id": good}
    )
    assert r.status_code == 200, r.text
    before = _authed(appliance)
    r = await admin.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": "qa_appliance", "params": {"port": appliance.port}, "dry_run": True},
    )
    assert r.status_code == 200, r.text
    pv = r.json()
    assert pv["queries"] and all(q["status"] != "denied" for q in pv["queries"]), pv["queries"]
    assert pv["detected_version"] == "2.4.1"  # the probe ran with the credential too
    assert _authed(appliance) > before  # the preview sent the credential
    assert PW not in r.text
    # a wrong credential on another device, collected twice -> backed off
    bad = await _profile(admin, "wrong-pw", "bad")
    did = await _bound(admin, appliance, "pv2", bad)
    await _collect(coll, rt)
    await _collect(coll, rt)
    st = (await admin.get(f"/api/devices/{did}/infra/collection")).json()["items"][0]
    assert st["state"] == "backoff"
    b = (await admin.get(f"/api/devices/{did}/bindings")).json()["items"][0]
    tries = len(appliance.log())
    r = await admin.patch(
        f"/api/bindings/{b['id']}",
        json={"params": {"port": appliance.port}, "dry_run": True},
    )
    assert r.status_code == 200, r.text
    qs = r.json()["queries"]
    assert qs and all(q["status"] == "denied" for q in qs), qs
    assert all("paused" in (q["message"] or "") for q in qs)
    assert len(appliance.log()) == tries  # nothing was sent to the target
