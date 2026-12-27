"""[infra-S2] S2-05 settings keys (data-model § [infra-S2] Settings keys): registry = contract,
reasons, defaults through `GET /api/settings`, ranges and strict parsing through
`PUT /api/settings` (nothing applied on a 422, null keeps), the protection; the [infra-S2]
feature gate."""

from __future__ import annotations

import httpx
import pytest

from netmon.api.errors import ApiError
from netmon.infra import storage
from tests.conftest import requires_db

LIMITS_CONTRACT = {  # key: (default, minimum, maximum)
    "infra_storage_privilege_check_interval_s": (86_400, 3600, 604_800),
    "infra_rest_page_size": (1000, 50, 10_000),
    "infra_rest_server_timeout_s": (15, 1, 120),
    "infra_rest_cursor_lookback_s": (900, 60, 86_400),
    "infra_vendor_events_max_per_poll": (100, 0, 10_000),
}
# [1.11 stage D] infra_storage_block_excess_privileges is merged into
# infra_block_excess_privileges (area `storage`; tests/test_fewer_toggles_api.py)
FLAGS_CONTRACT: dict[str, bool] = {}
MERGED = "infra_storage_block_excess_privileges"


def test_registry_matches_the_contract() -> None:
    from netmon.services import settings as s

    assert s.STORAGE_LIMITS == LIMITS_CONTRACT
    assert s.STORAGE_FLAGS == FLAGS_CONTRACT
    assert set(s.STORAGE_REASONS) == set(LIMITS_CONTRACT) | set(FLAGS_CONTRACT) | {MERGED}
    assert all(20 < len(r) <= 160 for r in s.STORAGE_REASONS.values())
    # the F0 / S1 registries are unchanged by S2
    for other in (s.INFRA_LIMITS, s.VSPHERE_LIMITS, s.INFRA_FLAGS, s.VSPHERE_FLAGS):
        assert not set(other) & (set(LIMITS_CONTRACT) | set(FLAGS_CONTRACT))
    for k, (default, _lo, _hi) in LIMITS_CONTRACT.items():
        assert s.DEFAULTS[k] == default
    assert s.DEFAULTS[MERGED] is True  # read-only: the effective value of the merged key


@requires_db
async def test_defaults(admin: httpx.AsyncClient) -> None:
    got = (await admin.get("/api/settings")).json()
    for key, (default, _lo, _hi) in LIMITS_CONTRACT.items():
        assert got[key] == default, key
    assert MERGED not in got and got["infra_block_excess_privileges"] is True


@requires_db
@pytest.mark.parametrize("key", sorted(LIMITS_CONTRACT))
async def test_limit_ranges(admin: httpx.AsyncClient, key: str) -> None:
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
    r = await admin.put("/api/settings", json={key: None})  # null keeps
    assert r.status_code == 200 and r.json()[key] == hi
    await admin.put("/api/settings", json={key: default})


@requires_db
async def test_protection_strict(admin: httpx.AsyncClient) -> None:
    key = "infra_block_excess_privileges"
    for bad in (1, 0, "true", "no"):
        r = await admin.put("/api/settings", json={key: bad})
        assert r.status_code == 422, (key, bad)
    r = await admin.put("/api/settings", json={key: False})
    assert r.status_code == 200 and r.json()[key] is False
    r = await admin.put("/api/settings", json={key: None})
    assert r.json()[key] is False
    r = await admin.put("/api/settings", json={key: True})
    assert r.json()[key] is True


class _Features:
    def __init__(self, on: set[str]) -> None:
        self.on = on

    def enabled(self, name: str) -> bool:
        return name in self.on


class _Rt:
    def __init__(self, on: set[str]) -> None:
        self.features = _Features(on)


def test_feature_gate() -> None:
    storage.require_storage(_Rt({"infra_storage"}))
    for on in (set(), {"infra_servers", "infra_virtualization"}):
        with pytest.raises(ApiError) as e:
            storage.require_storage(_Rt(on))
        assert e.value.status == 409 and e.value.code == "feature_disabled"
        assert e.value.details == [{"feature": "infra_storage"}]
    assert storage.storage_on(object()) is False
    assert storage.SOURCE == "storage_api"
