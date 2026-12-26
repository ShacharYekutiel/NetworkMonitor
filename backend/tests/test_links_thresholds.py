"""[1.11 stage A] Thresholds that follow the template (docs/design-1.11.md §1.5): a channel with
`follow` takes the template prototype's bounds at every template upgrade / reload; any bound the
user sets is an override that survives it; the same rule for both schemas; channels from before
1.11 (`follow = false`) behave exactly as in 1.10."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import yaml
from sqlalchemy import select

from netmon.links import thresholds as th
from netmon.models import Sensor
from netmon.runtime import Runtime
from netmon.templates import registry
from tests.conftest import make_device, requires_db

P = {"warning_min": None, "warning_max": 100.0, "down_min": None, "down_max": 500.0}


# ------------------------------------------------------------------ pure rules
def test_same_and_bounds() -> None:
    assert th.same(P, {**P, "warning_max": 100})
    assert not th.same(P, {**P, "warning_max": 101})
    assert not th.same(P, {**P, "down_min": 0})
    assert th.same({}, {b: None for b in th.BOUNDS})


def test_follows_at_creation() -> None:
    assert th.follows_at_creation(P, P)
    assert not th.follows_at_creation({**P, "warning_max": 3.5}, P)  # e.g. expect_from_probe
    assert not th.follows_at_creation(P, None)  # no prototype found


def test_after_user_edit() -> None:
    assert th.after_user_edit(True, P, dict(P)) is True  # same values: still following
    assert th.after_user_edit(True, P, {**P, "warning_max": 1}) is False
    assert th.after_user_edit(True, P, {**P, "warning_max": None}) is False  # cleared = override
    assert th.after_user_edit(False, P, dict(P)) is False  # an override stays one


@pytest.mark.parametrize(
    ("follow", "edited", "take_new", "expected"),
    [
        (True, None, False, True),  # schema 1, follows -> takes the template
        (False, None, False, False),  # schema 1, migrated / override -> pinned (as 1.10)
        (False, None, True, True),
        (True, False, False, True),  # schema 2, follows
        (True, True, False, True),
        (False, False, False, True),  # schema 2, 1.10 rule: never edited -> new value
        (False, True, False, False),  # schema 2, 1.10 rule: edited -> kept
        (False, True, True, True),  # schema 2, "take new defaults"
    ],
)
def test_take_template(follow: bool, edited: bool | None, take_new: bool, expected: bool) -> None:
    assert th.take_template(follow, edited=edited, take_new_defaults=take_new) is expected


def test_upgraded() -> None:
    new = {**P, "warning_max": 200.0}
    row = {**P, "warning_max": 50.0}
    assert th.upgraded(row, True, new) == new
    assert th.upgraded(row, False, new) == row
    assert th.upgraded(row, False, new, edited=False) == new


def test_prototype_bounds_matching() -> None:
    from netmon.links.schema1 import entry_for, prototype_bounds

    t = {
        "id": "x",
        "entries": [
            {"kind": "sensor", "type": "ping",
             "channels": [{"key": "latency_ms", "warning_max": 7}]},
            {"kind": "snmp_interfaces", "channels": []},
            {"kind": "snmp_table", "walk_oid": "1.3.6.1.4", "channels": []},
            {"kind": "snmp_table", "walk_oid": "1.3.6.1.4.1.9", "config": {},
             "channels": [{"key": "value", "down_max": 9}]},
        ],
    }  # fmt: skip
    assert entry_for(t, "ping", {}) is t["entries"][0]
    assert entry_for(t, "snmp_interface", {"if_index": 2}) is t["entries"][1]
    assert entry_for(t, "snmp_custom", {"oid": "1.3.6.1.4.1.9.5"}) is t["entries"][3]
    assert entry_for(t, "snmp_custom", {"oid": "1.3.6.1.4.2.1"}) is t["entries"][2]
    assert entry_for(t, "snmp_custom", {"oid": "1.3.7"}) is None
    assert entry_for(t, "http", {"url": "x"}) is None
    proto = prototype_bounds(t, "ping", {})
    assert proto is not None
    assert proto["latency_ms"]["warning_max"] == 7
    assert proto["packet_loss_pct"]["warning_max"] == 10  # the type's default
    assert prototype_bounds(t, "snmp_custom", {"oid": "1.3.6.1.4.1.9.5"})["value"]["down_max"] == 9


# ------------------------------------------------------------------ through the API
def _template(latency_warn: float, loss_warn: float) -> dict[str, Any]:
    return {
        "schema": 1,
        "id": "acme_follow",
        "version": 1,
        "name": {"en": "ACME follow"},
        "priority": 1,
        "match": [{"requires_snmp": True, "enterprises": [99998]}],
        "entries": [
            {
                "kind": "sensor",
                "type": "ping",
                "name": {"en": "Ping"},
                "channels": [
                    {"key": "latency_ms", "warning_max": latency_warn},
                    {"key": "packet_loss_pct", "warning_max": loss_warn},
                ],
            }
        ],
    }


async def _channels(rt: Runtime, sensor_id: int) -> dict[str, tuple[Any, bool]]:
    async with rt.sessionmaker() as session:
        s = (await session.execute(select(Sensor).where(Sensor.id == sensor_id))).scalar_one()
        return {c.key: (c.warning_max, c.follow) for c in s.channels}


@requires_db
async def test_follow_override_and_reload(rt: Runtime, admin: httpx.AsyncClient) -> None:
    path = registry.user_dir(rt) / "acme_follow.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(yaml.safe_dump(_template(150, 15)), encoding="utf-8")
        assert (await admin.post("/api/device-templates/reload")).status_code == 200
        dev = await make_device(admin, name="f1", host="127.0.0.1")
        r = await admin.post(
            f"/api/devices/{dev['id']}/apply-template", json={"template_id": "acme_follow"}
        )
        assert r.status_code == 200, r.text
        sid = int(r.json()["created"][0]["sensor_id"])
        assert await _channels(rt, sid) == {
            "latency_ms": (150.0, True), "packet_loss_pct": (15.0, True),
        }  # fmt: skip
        # the user's value is an override; the same value as before is not
        r = await admin.patch(
            f"/api/sensors/{sid}",
            json={"channels": [{"key": "packet_loss_pct", "warning_max": 20},
                               {"key": "latency_ms", "warning_max": 150}]},
        )  # fmt: skip
        assert r.status_code == 200, r.text
        assert await _channels(rt, sid) == {
            "latency_ms": (150.0, True), "packet_loss_pct": (20.0, False),
        }  # fmt: skip
        # a template upgrade: the followed channel takes the new value, the override stays
        path.write_text(yaml.safe_dump({**_template(175, 30), "version": 2}), encoding="utf-8")
        assert (await admin.post("/api/device-templates/reload")).status_code == 200
        assert await _channels(rt, sid) == {
            "latency_ms": (175.0, True), "packet_loss_pct": (20.0, False),
        }  # fmt: skip
        # the API output of the sensor is unchanged in shape (no new keys in 1.11 stage A)
        body = (await admin.get(f"/api/sensors/{sid}")).json()
        assert "follow" not in str(body) and "link_id" not in body and "overrides" not in body
        # the template gone: nothing changes
        path.unlink()
        assert (await admin.post("/api/device-templates/reload")).status_code == 200
        assert await _channels(rt, sid) == {
            "latency_ms": (175.0, True), "packet_loss_pct": (20.0, False),
        }  # fmt: skip
    finally:
        path.unlink(missing_ok=True)
        await registry.reload(rt, broadcast=False)


@requires_db
async def test_unlinked_channels_never_follow(rt: Runtime, admin: httpx.AsyncClient) -> None:
    """A sensor from before 1.11 (no link, `follow = false`, like every migrated channel) keeps
    its thresholds through a template reload, as in 1.10."""
    from sqlalchemy import text

    dev = await make_device(admin, name="old", host="127.0.0.1")
    r = await admin.post(
        "/api/sensors",
        json={"device_id": dev["id"], "type": "ping", "config": {},
              "channels": [{"key": "latency_ms", "warning_max": 42}]},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    sid = int(r.json()["id"])
    async with rt.sessionmaker() as session:
        await session.execute(
            text("UPDATE sensors SET origin = 'template:generic_ping' WHERE id = :s"), {"s": sid}
        )
        await session.commit()
    before = await _channels(rt, sid)
    assert before["latency_ms"] == (42.0, False)
    await registry.reload(rt, broadcast=False)
    assert await _channels(rt, sid) == before
