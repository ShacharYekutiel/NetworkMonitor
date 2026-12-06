"""[1.9] "Notify existing problems as new" (POST /api/alert-rules/{id}/existing-problems, action
`notify`, services.existing_problems.run_notify) while a device of those problems is deleted must
not deadlock.

Before 1.9 the action locked the rule's alert_state rows FOR UPDATE, then upserted the new rows
(their foreign key takes FOR KEY SHARE on the sensor) and wrote the held events (sensor, device,
group). `DELETE FROM devices` locks the device row, then its sensors and their alert_state rows
(ON DELETE CASCADE): rows -> sensor in the action, device -> sensor -> rows in the delete, a
cycle (40P01). The action now locks the candidates' groups, devices and sensors first
(services.sensors.lock_device_roots / lock_sensor_keys), then the rows.

Deterministic, in the style of test_next_delete_alert_lock_order.py: the action is held right
before its upserts (after the locks), the delete starts and is seen waiting for a lock, then the
action continues.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from netmon.clock import FakeClock
from netmon.runtime import Runtime
from netmon.services import existing_problems as ep
from tests.conftest import requires_db
from tests.grouping_helpers import DOWN, Box, all_up, channel, feed, lab, q, rule, settings, tick
from tests.test_alert_existing_problems import act
from tests.test_next_delete_alert_lock_order import Gate, race

pytestmark = requires_db


async def test_device_delete_while_existing_problems_are_notified(
    rt: Runtime,
    admin: httpx.AsyncClient,
    clock: FakeClock,
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Ping's problem was notified (its alert_state row exists and is locked by the action);
    Port1 and HTTP failed while the rule was disabled (no rows): enabled again, the action
    upserts their rows while the device is deleted."""
    await settings(admin, alert_grouping_enabled=False)
    mail = await channel(admin, "mail")
    dev, ids = await lab(admin)
    r = await rule(admin, [mail])
    await all_up(rt, clock, ids)
    await feed(rt, clock, ids["Ping"], DOWN)
    await tick(rt, clock, 1)
    assert box.stages() == ["problem"], box.log()
    box.clear()
    await admin.patch(f"/api/alert-rules/{r['id']}", json={"enabled": False})
    for n in ("Port1", "HTTP"):
        await feed(rt, clock, ids[n], DOWN)
    await admin.patch(f"/api/alert-rules/{r['id']}", json={"enabled": True})
    assert [x["sensor_id"] for x in await q(rt, "SELECT sensor_id FROM alert_state")] == [
        ids["Ping"]
    ]
    gate = Gate()
    real = ep._current  # noqa: SLF001

    async def held(*args: Any, **kw: Any) -> Any:
        if not gate.used:
            await gate.hold()
        return await real(*args, **kw)

    monkeypatch.setattr(ep, "_current", held)
    res = await race(rt, admin, dev["id"], gate, lambda: act(admin, r["id"], "notify"), caplog)
    assert not isinstance(res, BaseException), res
    # committed before the delete went on
    assert res.status_code == 200, res.text
    assert res.json()["notify"]["rows_created"] == 2
    assert await q(rt, "SELECT 1 FROM alert_state") == []
    await tick(rt, clock, 1)
    assert box.items == []
