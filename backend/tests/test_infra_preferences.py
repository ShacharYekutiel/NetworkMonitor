"""[dash-D1] D1-B10: the dashboard preference keys (data-model § [dash-D1] Preferences):
`dashboard.home`, `dashboard.order`, `dashvars.<dashboard id>` (family of at most 30 keys,
counted separately from `table.*`; the server never evicts, the UI evicts in the same PATCH),
inside the existing 32 KiB cap. Accepted whatever the feature state."""

from __future__ import annotations

import json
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
    # [infra-S1] S1-07b
    ("infra.vms.view", {}),
    ("infra.vms.view", {"filters": {}}),
    ("infra.vms.view", {"filters": {"source": 7}}),
    ("infra.vms.view", {"filters": {"power": ["on", "suspended"]}}),
    ("infra.vms.view", {"filters": {"power": []}}),
    ("infra.vms.view", {"filters": {"condition": "any"}}),
    ("infra.vms.view", {"filters": {"condition": "snapshot_age"}}),
    ("infra.vms.view", {"filters": {"status": "warning"}}),
    ("infra.vms.view", {"filters": {"promoted": False}}),
    ("infra.vms.view", {"filters": {"removed": "only"}}),
    ("infra.vms.view", {"filters": {"source": 3, "host": "host-12", "cluster": "domain-c7"}}),
    ("infra.vms.view", {"filters": {"folder": "Prod/Web", "tag": "backup-daily"}}),
    ("infra.vms.view", {"filters": {"folder": "f" * 256, "tag": "t" * 128}}),
    ("infra.vms.view", {"sort": {"field": "snapshot_oldest_age_d", "dir": "desc"}}),
    ("infra.vms.view", {"sort": {"field": "name", "dir": "asc"}}),
    ("infra.vms.view", {"hidden": []}),
    ("infra.vms.view", {"hidden": ["source", "folder", "tags", "first_seen", "deleted_at"]}),
    (
        "infra.vms.view",
        {
            "filters": {
                "source": 2**31 - 1,
                "power": ["on", "off", "suspended"],
                "condition": "guest_disk_full",
                "status": "down",
                "promoted": True,
                "removed": "include",
                "host": "h" * 64,
                "cluster": "c" * 64,
                "folder": "/a/b",
                "tag": "x",
            },
            "sort": {"field": "deleted_at", "dir": "asc"},
            "hidden": ["ip", "mem"],
        },
    ),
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
    # [infra-S1] S1-07b: wrong shapes, unknown keys, wrong types, out of range
    ("infra.vms.view", []),
    ("infra.vms.view", "view"),
    ("infra.vms.view", {"columns": ["a"]}),
    ("infra.vms.view", {"filters": [], "sort": {"field": "name", "dir": "asc"}}),
    ("infra.vms.view", {"filters": {"q": "web"}}),  # the search text is never stored
    ("infra.vms.view", {"filters": {"include_removed": True}}),  # renamed: `removed`
    ("infra.vms.view", {"filters": {"source": 0}}),
    ("infra.vms.view", {"filters": {"source": "7"}}),
    ("infra.vms.view", {"filters": {"source": True}}),
    ("infra.vms.view", {"filters": {"power": "on"}}),
    ("infra.vms.view", {"filters": {"power": ["on", "on"]}}),
    ("infra.vms.view", {"filters": {"power": ["standby"]}}),
    ("infra.vms.view", {"filters": {"condition": "cpu_high"}}),
    ("infra.vms.view", {"filters": {"condition": ["any"]}}),
    ("infra.vms.view", {"filters": {"status": "unknown"}}),
    ("infra.vms.view", {"filters": {"promoted": "true"}}),
    ("infra.vms.view", {"filters": {"promoted": None}}),
    ("infra.vms.view", {"filters": {"removed": True}}),
    ("infra.vms.view", {"filters": {"removed": "all"}}),
    ("infra.vms.view", {"filters": {"host": "host-12"}}),  # a ref needs its vCenter
    ("infra.vms.view", {"filters": {"cluster": "domain-c7"}}),
    ("infra.vms.view", {"filters": {"source": 1, "host": ""}}),
    ("infra.vms.view", {"filters": {"source": 1, "host": "h" * 65}}),
    ("infra.vms.view", {"filters": {"source": 1, "cluster": 7}}),
    ("infra.vms.view", {"filters": {"folder": ""}}),
    ("infra.vms.view", {"filters": {"folder": "f" * 257}}),
    ("infra.vms.view", {"filters": {"tag": "t" * 129}}),
    ("infra.vms.view", {"filters": {"tag": ["a"]}}),
    ("infra.vms.view", {"sort": "name"}),
    ("infra.vms.view", {"sort": {"field": "name"}}),
    ("infra.vms.view", {"sort": {"col": "name", "dir": "asc"}}),  # `field`, not `col`
    ("infra.vms.view", {"sort": {"field": "annotation", "dir": "asc"}}),
    ("infra.vms.view", {"sort": {"field": "name", "dir": "up"}}),
    ("infra.vms.view", {"sort": {"field": ["name"], "dir": "asc"}}),
    ("infra.vms.view", {"sort": {"field": "name", "dir": "asc", "x": 1}}),
    ("infra.vms.view", {"hidden": "ip"}),
    ("infra.vms.view", {"hidden": ["1ip"]}),
    ("infra.vms.view", {"hidden": [f"c{i}" for i in range(41)]}),
    ("infra.vms.view", {"hidden": [3]}),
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


# ---------------------------------------------------------------- [infra-S1] S1-07b


def test_vms_view_2_kib_cap() -> None:
    def view(n: int) -> dict[str, Any]:
        return {"filters": {"source": 1, "folder": "f" * 256, "tag": "t" * 128}, "hidden": [
            f"c{i:0{n}d}" for i in range(40)]}  # fmt: skip

    fits = view(30)
    assert len(json.dumps(fits, separators=(",", ":"))) <= prefs.VMS_VIEW_MAX_BYTES
    assert prefs.validate_patch({"infra.vms.view": fits})
    big = view(40)
    assert len(json.dumps(big, separators=(",", ":"))) > prefs.VMS_VIEW_MAX_BYTES
    with pytest.raises(ValueError, match="2048 bytes"):
        prefs.validate_patch({"infra.vms.view": big})


def test_vms_view_lists_match_the_contract() -> None:
    from netmon.models.infra_vmware import CONDITIONS

    assert prefs._VM_CONDITIONS == CONDITIONS
    assert prefs.VM_SORT_FIELDS[0] == "name" and len(set(prefs.VM_SORT_FIELDS)) == 13


def test_vms_view_is_one_key() -> None:
    with pytest.raises(ValueError, match="unknown preference"):
        prefs.validate_patch({"infra.vms.view2": {}})
    with pytest.raises(ValueError, match="unknown preference"):
        prefs.validate_patch({"infra.vms": {}})
    assert prefs.validate_patch({"infra.vms.view": None}) == {"infra.vms.view": None}
    # `table.infra-vms` needs nothing new: the existing `table.` family
    layout = {"order": ["name", "power"], "widths": {"name": 240}}
    assert prefs.validate_patch({"table.infra-vms": layout})


@requires_db
async def test_vms_view_through_the_api(admin: httpx.AsyncClient) -> None:
    view = {
        "filters": {"source": 4, "host": "host-12", "removed": "include"},
        "sort": {"field": "power", "dir": "desc"},
        "hidden": ["tags"],
    }
    r = await _patch(admin, {"infra.vms.view": view, "table.infra-vms": {"order": ["name"]}})
    assert r.status_code == 200, r.text
    assert await _prefs(admin) == {"infra.vms.view": view, "table.infra-vms": {"order": ["name"]}}
    r = await _patch(admin, {"infra.vms.view": {"filters": {"q": "web"}}})
    assert r.status_code == 422
    assert "infra.vms.view" in r.json()["error"]["details"][0]["msg"]
    assert (await _prefs(admin))["infra.vms.view"] == view
    assert (await _patch(admin, {"infra.vms.view": None})).status_code == 200
    assert "infra.vms.view" not in await _prefs(admin)
