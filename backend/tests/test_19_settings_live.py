"""[1.9] Owner decision 8: a saved settings change is announced (`config.changed`, entity
`settings`), so the Settings pages of other admins refetch and show "another admin saved" while
their unsaved edits are kept; a partial PUT keeps the keys another admin changed meanwhile."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from netmon.runtime import Runtime
from tests.conftest import requires_db


def _drain(q: asyncio.Queue) -> list[dict[str, Any]]:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def _settings_msgs(msgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        m
        for m in msgs
        if m.get("type") == "config.changed" and (m.get("data") or {}).get("entity") == "settings"
    ]


@requires_db
async def test_put_settings_announces_a_change(rt: Runtime, admin: httpx.AsyncClient) -> None:
    q: asyncio.Queue = asyncio.Queue()
    rt.hub.listeners.append(q)
    try:
        r = await admin.put("/api/settings", json={"retention_days": 45})
        assert r.status_code == 200, r.text
        msgs = _settings_msgs(_drain(q))
        assert [m["data"] for m in msgs] == [{"entity": "settings", "id": 0, "action": "updated"}]
        # the same value again changes nothing: nothing is announced
        r = await admin.put("/api/settings", json={"retention_days": 45})
        assert r.status_code == 200
        assert _settings_msgs(_drain(q)) == []
    finally:
        rt.hub.listeners.remove(q)


@requires_db
async def test_two_admins_partial_saves_keep_each_others_fields(admin: httpx.AsyncClient) -> None:
    # admin A's form sends only the field A changed; admin B saved another field of the same card
    # in between: both changes survive
    r = await admin.put("/api/settings", json={"timezone": "Asia/Jerusalem"})  # B
    assert r.status_code == 200, r.text
    r = await admin.put("/api/settings", json={"retention_days": 60})  # A
    assert r.status_code == 200, r.text
    s = r.json()
    assert (s["timezone"], s["retention_days"]) == ("Asia/Jerusalem", 60)
    r = await admin.put("/api/settings", json={"smtp": {"from_name": "NOC"}})  # B
    r = await admin.put("/api/settings", json={"smtp": {"host": "mail.example.net"}})  # A
    smtp = r.json()["smtp"]
    assert (smtp["host"], smtp["from_name"]) == ("mail.example.net", "NOC")
