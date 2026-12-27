"""[infra-S1] S1-07 settings keys (data-model § [infra-S1] Settings keys): defaults, ranges and
strict parsing through `PUT /api/settings`, the automatic `infra_collect_threads_vsphere` in
`settings_automatic`, the two protections; the feature gate of [infra-S1] routes; the
`Device.infra_source` / `infra_warnings` keys (present only when set, feature ON) — a network
device's JSON is byte-identical."""

from __future__ import annotations

import os

import httpx
import pytest
from sqlalchemy import text

from netmon.api.errors import ApiError
from netmon.infra.inventory import sources
from netmon.runtime import Runtime
from tests.conftest import make_device, requires_db

LIMITS_CONTRACT = {  # key: (default (None = automatic), minimum, maximum)
    "infra_collect_threads_vsphere": (None, 1, 64),
    "infra_vsphere_update_interval_s": (15, 5, 300),
    "infra_vsphere_resync_interval_s": (86_400, 3600, 604_800),
    "infra_vsphere_perf_batch": (250, 10, 5000),
    "infra_vsphere_inventory_max_objects": (100_000, 1000, 5_000_000),
    "infra_vsphere_privilege_check_interval_s": (86_400, 3600, 604_800),
    "infra_vsphere_privilege_batch": (200, 10, 2000),
    "infra_vsphere_tags_interval_s": (600, 60, 86_400),
    "infra_vsphere_poweroff_lookback_s": (600, 60, 3600),
    "infra_vsphere_host_device_cap": (200, 0, 100_000),
    "infra_vm_autopromote_cap": (200, 0, 100_000),
    "infra_inventory_removed_retention_days": (30, 1, 3650),
    "infra_object_change_debounce_s": (60, 0, 3600),
    "infra_support_end_notice_days": (90, 0, 730),
    "infra_object_picker_max": (50, 10, 1000),
    "infra_maintenance_follow_horizon_s": (3600, 600, 86_400),
    "infra_forecast_window_days": (14, 7, 30),  # S1-15
    "infra_forecast_min_days": (3, 2, 30),
    "infra_forecast_min_r2_pct": (50, 0, 100),
    "infra_forecast_max_days": (3650, 30, 36_500),
}
# [1.11 stage D] infra_vsphere_block_excess_privileges is merged into
# infra_block_excess_privileges (area `vsphere`; tests/test_fewer_toggles_api.py)
FLAGS_CONTRACT = {
    "infra_maintenance_follows_host": True,
}


def _threads() -> int:
    return min(8, max(2, os.cpu_count() or 1))


def test_registry_matches_the_contract() -> None:
    from netmon.services import settings as s

    assert {k: v[1:] for k, v in s.VSPHERE_LIMITS.items()} == {
        k: v[1:] for k, v in LIMITS_CONTRACT.items()
    }
    assert {k: v[0] for k, v in s.VSPHERE_LIMITS.items() if LIMITS_CONTRACT[k][0] is not None} == {
        k: v[0] for k, v in LIMITS_CONTRACT.items() if v[0] is not None
    }
    assert s.VSPHERE_FLAGS == FLAGS_CONTRACT
    assert "infra_collect_threads_vsphere" in s.ADAPTIVE_KEYS
    assert s.ADAPTIVE["infra_collect_threads_vsphere"]() == _threads()
    assert set(s.VSPHERE_REASONS) == set(s.VSPHERE_LIMITS) | set(s.VSPHERE_FLAGS) | {
        "infra_vsphere_block_excess_privileges"
    }
    assert all(20 < len(r) <= 160 for r in s.VSPHERE_REASONS.values())
    assert not set(s.VSPHERE_LIMITS) & set(s.INFRA_LIMITS)  # the F0 registry is unchanged


@requires_db
async def test_defaults_and_automatic(rt: Runtime, admin: httpx.AsyncClient) -> None:
    s = (await admin.get("/api/settings")).json()
    for key, (default, _lo, _hi) in LIMITS_CONTRACT.items():
        assert s[key] == (_threads() if default is None else default), key
    for key, default in FLAGS_CONTRACT.items():
        assert s[key] is default, key
    auto = s["settings_automatic"]["infra_collect_threads_vsphere"]
    assert auto == {"value": _threads(), "active": True}
    from netmon.models import Setting

    async with rt.sessionmaker() as session:
        row = await session.get(Setting, "infra_collect_threads_vsphere")
    assert row is None  # automatic: never written at setup


@requires_db
@pytest.mark.parametrize("key", sorted(LIMITS_CONTRACT))
async def test_limit_ranges(rt: Runtime, admin: httpx.AsyncClient, key: str) -> None:
    default, lo, hi = LIMITS_CONTRACT[key]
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
        assert r.json()[key] == _threads()
        assert r.json()["settings_automatic"][key]["active"] is True
    else:  # null keeps
        assert r.json()[key] == hi
        await admin.put("/api/settings", json={key: default})


@requires_db
async def test_automatic_overridden_and_back(admin: httpx.AsyncClient) -> None:
    r = await admin.put("/api/settings", json={"infra_collect_threads_vsphere": 3})
    assert r.json()["settings_automatic"]["infra_collect_threads_vsphere"]["active"] is False
    r = await admin.put("/api/settings", json={"infra_collect_threads_vsphere": None})
    assert r.json()["settings_automatic"]["infra_collect_threads_vsphere"]["active"] is True


@requires_db
@pytest.mark.parametrize("key", sorted(FLAGS_CONTRACT))
async def test_protections_strict(admin: httpx.AsyncClient, key: str) -> None:
    for bad in (1, 0, "true", "no"):
        r = await admin.put("/api/settings", json={key: bad})
        assert r.status_code == 422, (key, bad)
    r = await admin.put("/api/settings", json={key: False})
    assert r.status_code == 200 and r.json()[key] is False
    r = await admin.put("/api/settings", json={key: None})  # null keeps
    assert r.json()[key] is False
    r = await admin.put("/api/settings", json={key: True})
    assert r.json()[key] is True


# ---------------------------------------------------------------- feature gate
class _Features:
    def __init__(self, on: set[str]) -> None:
        self.on = on

    def enabled(self, name: str) -> bool:
        return name in self.on


class _Rt:
    def __init__(self, on: set[str]) -> None:
        self.features = _Features(on)


def test_feature_gate() -> None:
    sources.require_vsphere(_Rt({"infra_virtualization"}))
    for on in (set(), {"infra_servers", "infra_storage"}):
        with pytest.raises(ApiError) as e:
            sources.require_vsphere(_Rt(on))
        assert e.value.status == 409 and e.value.code == "feature_disabled"
        assert e.value.details == [{"feature": "infra_virtualization"}]
    assert sources.vsphere_on(object()) is False


def test_warning_marks() -> None:
    """Lead ruling 2026-12-03: the mark is visible whenever the account has excess privileges."""
    d = "a" * 64
    w = sources.warning_of
    assert w("excess", d, d) == "excess_privileges_accepted"
    assert w("excess", d, None) == "excess_privileges"  # blocked (protection ON) or collecting
    assert w("excess", d, "b" * 64) == "excess_privileges"  # an older acceptance
    assert w("unknown", None, None) == "privileges_unknown"
    for state in ("read_only", "not_checked", None):
        assert w(state, d, d) is None
    assert sources.sort_warnings({"privileges_unknown", "excess_privileges_accepted"}) == [
        "excess_privileges_accepted",
        "privileges_unknown",
    ]


# ---------------------------------------------------------------- Device keys
async def _seed(rt: Runtime, vc_id: int, vm_id: int, host_id: int) -> dict[str, int]:
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES "
                    "(:d, 'vmware_vcenter', 1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": vc_id},
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO infra_vsphere_sources (binding_id, privilege_state, "
                "privileges_digest) VALUES (:b, 'excess', repeat('d', 64))"
            ),
            {"b": b},
        )
        ids = {}
        for name, typ, ref, dev, deleted in (
            ("web01", "vm", "vm-62", vm_id, False),
            ("esx1", "host", "host-12", host_id, True),
        ):
            ids[name] = (
                await s.execute(
                    text(
                        "INSERT INTO infra_objects (binding_id, source_device_id, type, ref, "
                        "name, first_seen, last_seen, device_id, deleted_at) VALUES (:b, :s, "
                        ":t, :r, :n, now(), now(), :d, "
                        "CASE WHEN :del THEN timestamptz '2026-12-01T10:00:00Z' END) "
                        "RETURNING id"
                    ),
                    {"b": b, "s": vc_id, "t": typ, "r": ref, "n": name, "d": dev, "del": deleted},
                )
            ).scalar_one()
        await s.commit()
    return {"binding": b, **ids}


@requires_db
async def test_device_keys(rt: Runtime, admin: httpx.AsyncClient) -> None:
    vc = await make_device(admin, name="vc1")
    vm = await make_device(admin, name="web01")
    host = await make_device(admin, name="esx1")
    net = await make_device(admin, name="core-sw")
    urls = [f"/api/devices/{d['id']}" for d in (vc, vm, host, net)]
    before = [(await admin.get(u)).content for u in urls]
    before_list = (await admin.get("/api/devices")).json()["items"]
    ids = await _seed(rt, vc["id"], vm["id"], host["id"])

    # [1.11 stage D] no infra_virtualization toggle: the infra keys appear once the seed
    # exists; a network device stays byte-identical (below)
    assert before_list

    rt.features.values["infra_virtualization"] = True
    try:
        # a network device: byte-identical with the feature ON
        assert (await admin.get(urls[3])).content == before[3]
        got_vm = (await admin.get(urls[1])).json()
        assert got_vm["infra_source"] == {
            "binding_id": ids["binding"],
            "source_device_id": vc["id"],
            "source_name": "vc1",
            "object_id": ids["web01"],
            "type": "vm",
            "ref": "vm-62",
            "exists": True,
            "deleted_at": None,
        }
        assert "infra_warnings" not in got_vm
        got_host = (await admin.get(urls[2])).json()["infra_source"]
        assert got_host["exists"] is False and got_host["deleted_at"] == "2026-12-01T10:00:00Z"
        # excess, not accepted: the mark, whatever the protection switch
        for switch in (True, False):
            await admin.put("/api/settings", json={"infra_block_excess_privileges": switch})
            got_vc = (await admin.get(urls[0])).json()
            assert got_vc["infra_warnings"] == ["excess_privileges"]
            assert "infra_source" not in got_vc
        async with rt.sessionmaker() as s:
            await s.execute(
                text("UPDATE infra_vsphere_sources SET risk_accepted_digest = privileges_digest")
            )
            await s.commit()
        assert (await admin.get(urls[0])).json()["infra_warnings"] == ["excess_privileges_accepted"]
        items = {d["id"]: d for d in (await admin.get("/api/devices")).json()["items"]}
        assert items[vm["id"]]["infra_source"]["object_id"] == ids["web01"]
        assert items[vc["id"]]["infra_warnings"] == ["excess_privileges_accepted"]
        assert "infra_source" not in items[net["id"]]
        assert "infra_warnings" not in items[net["id"]]
    finally:
        rt.features.values.pop("infra_virtualization", None)
        await admin.put("/api/settings", json={"infra_block_excess_privileges": True})
