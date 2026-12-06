"""[1.9] Owner decision 9: display preferences save only the changed field.

`PATCH /api/auth/me/preferences` applies a JSON merge patch to the caller's preferences: an object
value merges field by field into the stored object, so two windows changing different keys, or
different fields of one key (sort vs hidden columns), both survive. `PATCH /api/auth/me` keeps
working as before (a value replaces the stored one as a whole)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from netmon.services import preferences as prefs
from tests.conftest import requires_db

URL = "/api/auth/me/preferences"


async def _merge(c: httpx.AsyncClient, p: Any) -> httpx.Response:
    return await c.patch(URL, json={"preferences": p})


async def _prefs(c: httpx.AsyncClient) -> dict[str, Any]:
    r = await c.get("/api/auth/me")
    assert r.status_code == 200
    return r.json()["user"]["preferences"]


# ------------------------------------------------------------------ pure
def test_merge_patch_semantics() -> None:
    stored = {
        "notification_log.view": {"sort": {"col": "time", "dir": "asc"}, "hidden": ["rule"]},
        "tree.expanded": {"g1": True, "d2": False},
        "theme": "dark",
    }
    # a field of an object key merges; other keys / fields are kept
    out = prefs.merge_patch(stored, {"notification_log.view": {"hidden": ["channel"]}})
    assert out["notification_log.view"] == {
        "sort": {"col": "time", "dir": "asc"},
        "hidden": ["channel"],
    }
    assert out["tree.expanded"] == {"g1": True, "d2": False} and out["theme"] == "dark"
    # a map entry is added / removed (null) without touching the others
    out = prefs.merge_patch(stored, {"tree.expanded": {"g7": True, "d2": None}})
    assert out["tree.expanded"] == {"g1": True, "g7": True}
    # null at the top removes the key; scalars and arrays replace
    out = prefs.merge_patch(stored, {"theme": None, "menu.pinned": True})
    assert "theme" not in out and out["menu.pinned"] is True
    # a sub-field null removes it; the merged value must still be valid
    out = prefs.merge_patch(stored, {"notification_log.view": {"sort": None}})
    assert out["notification_log.view"] == {"hidden": ["rule"]}
    assert stored["notification_log.view"]["sort"] == {"col": "time", "dir": "asc"}  # not mutated
    # a partial sub-object is valid once merged into the stored one
    out = prefs.merge_patch(stored, {"notification_log.view": {"sort": {"dir": "desc"}}})
    assert out["notification_log.view"]["sort"] == {"col": "time", "dir": "desc"}
    for bad in (
        {"nope": True},
        {"theme": "pink"},
        {"ports.columns": {"shown": ["a"]}},  # absent before: the merged value lacks "known"
        {"tree.expanded": {"x1": True}},
        {"notification_log.view": {"sort": {"col": "time", "dir": "asc", "x": 1}}},
        [],
        "x",
    ):
        with pytest.raises(ValueError):
            prefs.merge_patch(stored, bad)


# ------------------------------------------------------------------ API
@requires_db
async def test_merge_endpoint_keeps_other_fields(admin: httpx.AsyncClient) -> None:
    r = await _merge(admin, {"notification_log.view": {"sort": {"col": "time", "dir": "asc"}}})
    assert r.status_code == 200, r.text
    r = await _merge(admin, {"notification_log.view": {"hidden": ["rule"]}})
    assert r.json()["user"]["preferences"]["notification_log.view"] == {
        "sort": {"col": "time", "dir": "asc"},
        "hidden": ["rule"],
    }
    # the existing PATCH /api/auth/me still works (a value replaces the stored one as a whole)
    r = await admin.patch(
        "/api/auth/me", json={"preferences": {"notification_log.view": {"hidden": []}}}
    )
    assert r.status_code == 200
    assert (await _prefs(admin))["notification_log.view"] == {"hidden": []}
    # null / {} = no change; a bad patch is 422 and changes nothing
    assert (await _merge(admin, None)).status_code == 200
    assert (await _merge(admin, {})).status_code == 200
    before = await _prefs(admin)
    for bad in ({"nope": 1}, {"theme": "pink", "menu.pinned": True}, {"tree.expanded": {"x": 1}}):
        r = await _merge(admin, bad)
        assert r.status_code == 422, (bad, r.text)
        err = r.json()["error"]
        assert err["code"] == "validation_error"
        assert err["details"][0]["loc"][:2] == ["body", "preferences"]
    assert await _prefs(admin) == before
    # the family cap applies to the merged object
    many = {f"table.t{i}": {"order": ["a"]} for i in range(31)}
    assert (await _merge(admin, many)).status_code == 422


@requires_db
async def test_viewer_may_merge_own(viewer: httpx.AsyncClient) -> None:
    r = await _merge(viewer, {"tree.expanded": {"g1": True}})
    assert r.status_code == 200, r.text
    r = await _merge(viewer, {"tree.expanded": {"d5": True}})
    assert r.json()["user"]["preferences"]["tree.expanded"] == {"g1": True, "d5": True}


@requires_db
async def test_two_windows_change_different_keys_and_fields_concurrently(
    app: Any, admin: httpx.AsyncClient
) -> None:
    """Two windows (two sessions of the same user) save at the same time: window 1 the sort,
    window 2 the hidden columns of the same list, plus different top-level keys and tree nodes.
    Every change survives."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as w2:
        r = await w2.post("/api/auth/login", json={"username": "admin", "password": "S3cret-pass"})
        assert r.status_code == 200
        for i in range(5):
            rs = await asyncio.gather(
                _merge(admin, {"notification_log.view": {"sort": {"col": "c1", "dir": "desc"}}}),
                _merge(w2, {"notification_log.view": {"hidden": [f"h{i}"]}}),
                _merge(admin, {"menu.pinned": True, "tree.expanded": {f"g{i + 1}": True}}),
                _merge(w2, {"theme": "dark", "tree.expanded": {f"d{i + 1}": False}}),
            )
            assert all(r.status_code == 200 for r in rs), [r.text for r in rs]
        p = await _prefs(admin)
        assert p["notification_log.view"] == {
            "sort": {"col": "c1", "dir": "desc"},
            "hidden": ["h4"],
        }
        assert p["menu.pinned"] is True and p["theme"] == "dark"
        assert p["tree.expanded"] == {
            **{f"g{i + 1}": True for i in range(5)},
            **{f"d{i + 1}": False for i in range(5)},
        }
