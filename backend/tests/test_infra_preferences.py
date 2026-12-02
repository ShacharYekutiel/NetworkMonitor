"""[dash-D1] D1-B10: the dashboard preference keys (data-model § [dash-D1] Preferences):
`dashboard.home`, `dashboard.order`, `dashvars.<dashboard id>` (family of at most 30 keys,
counted separately from `table.*`; the server never evicts, the UI evicts in the same PATCH),
inside the existing 32 KiB cap. Accepted whatever the feature state."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from netmon.services import preferences as prefs
from tests.conftest import requires_db


async def _patch(c: httpx.AsyncClient, p: Any) -> httpx.Response:
    return await c.patch("/api/auth/me", json={"preferences": p})


async def _prefs(c: httpx.AsyncClient) -> dict[str, Any]:
    return (await c.get("/api/auth/me")).json()["user"]["preferences"]


VALID: list[tuple[str, Any]] = [
    ("dashboard.home", "overview"),
    ("dashboard.home", 1),
    ("dashboard.home", 2**31 - 1),
    ("dashboard.order", []),
    ("dashboard.order", [3, 1, 2]),
    ("dashboard.order", list(range(1, 201))),
    ("dashvars.1", {"dev": 4}),
    ("dashvars.9999999999", {f"v{i}": i + 1 for i in range(10)}),
    ("dashvars.7", {"a_1": 1, "z": 2}),
    # [infra-F0] IT-X3
    ("infra.server.tab", "overview"),
    ("infra.server.tab", "views"),
    ("infra.server.tab", "a"),
    ("infra.server.tab", "b-1_x" + "y" * 27),
]

INVALID: list[tuple[str, Any]] = [
    ("dashboard.home", "home"),
    ("dashboard.home", 0),
    ("dashboard.home", -1),
    ("dashboard.home", True),
    ("dashboard.home", 2**31),
    ("dashboard.home", "1"),
    ("dashboard.order", "1,2"),
    ("dashboard.order", [1, 1]),
    ("dashboard.order", [0]),
    ("dashboard.order", [True]),
    ("dashboard.order", list(range(1, 202))),
    ("dashvars.1", {}),
    ("dashvars.1", []),
    ("dashvars.1", {"Dev": 1}),
    ("dashvars.1", {"dev": 0}),
    ("dashvars.1", {"dev": "4"}),
    ("dashvars.1", {"dev": None}),
    ("dashvars.1", {"a" * 17: 1}),
    ("dashvars.1", {f"v{i}": 1 for i in range(11)}),
    ("dashvars.0", {"dev": 1}),  # key pattern: a dashboard id >= 1
    ("dashvars.01", {"dev": 1}),
    ("dashvars.x", {"dev": 1}),
    ("dashvars.12345678901", {"dev": 1}),
    ("dashvars", {"dev": 1}),
    # [infra-F0] IT-X3
    ("infra.server.tab", ""),
    ("infra.server.tab", "Views"),
    ("infra.server.tab", "1tab"),
    ("infra.server.tab", "-tab"),
    ("infra.server.tab", "tab id"),
    ("infra.server.tab", "a" * 33),
    ("infra.server.tab", 1),
    ("infra.server.tab", ["views"]),
    ("infra.server.tab", True),
]


@pytest.mark.parametrize(("key", "value"), VALID, ids=[f"{k}={v!r}"[:60] for k, v in VALID])
def test_valid(key: str, value: Any) -> None:
    assert prefs.validate_patch({key: value}) == {key: value}
    assert prefs.clean({key: value}) == {key: value}


@pytest.mark.parametrize(("key", "value"), INVALID, ids=[f"{k}={v!r}"[:60] for k, v in INVALID])
def test_invalid(key: str, value: Any) -> None:
    with pytest.raises(ValueError, match=key.split(".")[0]):
        prefs.validate_patch({key: value})
    assert prefs.clean({key: value}) == {}


def test_removal_with_null_is_accepted() -> None:
    p = {"dashboard.home": None, "dashboard.order": None, "dashvars.4": None}
    assert prefs.validate_patch(p) == p
    assert prefs.split_patch(p) == ({}, ["dashboard.home", "dashboard.order", "dashvars.4"])


def test_family_counted_separately_from_tables() -> None:
    merged = {f"table.t{i}": {"order": ["a"]} for i in range(30)}
    merged |= {f"dashvars.{i}": {"v": 1} for i in range(1, 31)}
    assert prefs.validate_stored(merged) is None
    assert "dashvars" in str(prefs.validate_stored({**merged, "dashvars.31": {"v": 1}}))
    assert "table" in str(prefs.validate_stored({**merged, "table.t30": {"order": ["a"]}}))
    # the worst case of the new keys fits the existing 32 KiB cap
    worst = {f"dashvars.{2**31 - 1 - i}": {f"v{j:015d}"[:16]: 2**31 - 1 for j in range(10)}
             for i in range(30)}  # fmt: skip
    worst |= {"dashboard.order": [2**31 - 1 - i for i in range(200)], "dashboard.home": 1}
    assert prefs.validate_patch(worst) == worst
    assert prefs.validate_stored(worst) is None


@requires_db
async def test_stored_through_the_api(admin: httpx.AsyncClient) -> None:
    r = await _patch(
        admin, {"dashboard.home": 5, "dashboard.order": [5, 2], "dashvars.5": {"dev": 9}}
    )
    assert r.status_code == 200, r.text
    assert await _prefs(admin) == {
        "dashboard.home": 5,
        "dashboard.order": [5, 2],
        "dashvars.5": {"dev": 9},
    }
    r = await _patch(admin, {"dashvars.5": {"dev": 0}})
    assert r.status_code == 422
    assert await _prefs(admin) == {
        "dashboard.home": 5,
        "dashboard.order": [5, 2],
        "dashvars.5": {"dev": 9},
    }
    r = await _patch(admin, {"dashboard.home": "overview", "dashvars.5": None})
    assert r.status_code == 200
    assert await _prefs(admin) == {"dashboard.home": "overview", "dashboard.order": [5, 2]}


@requires_db
async def test_family_cap_is_422_with_nothing_applied_and_eviction_in_one_patch(
    admin: httpx.AsyncClient,
) -> None:
    full = {f"dashvars.{i}": {"v": i} for i in range(1, 31)}
    full |= {f"table.t{i}": {"order": ["a"]} for i in range(30)}  # counted separately
    assert (await _patch(admin, full)).status_code == 200
    before = await _prefs(admin)
    assert len(before) == 60
    # a 31st key: 422, nothing of that PATCH applied (not even its other keys)
    r = await _patch(admin, {"dashvars.31": {"v": 31}, "dashboard.home": 3})
    assert r.status_code == 422
    assert "dashvars" in r.json()["error"]["details"][0]["msg"]
    assert await _prefs(admin) == before
    # the UI's eviction: add + null in the same PATCH succeeds at the cap
    r = await _patch(admin, {"dashvars.31": {"v": 31}, "dashvars.1": None})
    assert r.status_code == 200, r.text
    after = await _prefs(admin)
    assert "dashvars.1" not in after and after["dashvars.31"] == {"v": 31}
    assert sum(1 for k in after if k.startswith("dashvars.")) == 30


@requires_db
async def test_32_kib_cap_still_applies(admin: httpx.AsyncClient) -> None:
    big = {f"table.t{i}": {"order": [f"c{j:045d}" for j in range(40)]} for i in range(30)}
    r = await _patch(admin, big)
    assert r.status_code == 422
    assert "bytes" in r.json()["error"]["details"][0]["msg"]
    assert await _prefs(admin) == {}


@requires_db
async def test_accepted_with_the_feature_off(rt: Any, admin: httpx.AsyncClient) -> None:
    assert not rt.features.enabled("dashboards")
    r = await _patch(admin, {"dashboard.home": "overview"})
    assert r.status_code == 200
