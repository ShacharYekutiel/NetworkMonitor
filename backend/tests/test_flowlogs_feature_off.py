"""[1.10.0] part 2: feature `cloud_traffic` OFF by default — no collector task, no AWS request
of any kind (even with an enabled source stored), endpoints 409, the device flows scope
untouched; ON starts the scheduler (which polls), OFF cancels it again."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import httpx

from netmon.runtime import Runtime
from netmon.services.features import FEATURES
from tests.conftest import requires_db
from tests.flowlogs_helpers import ACCT, FL, REGION, build, feats, insert_source, put, scalar

pytestmark = requires_db


async def test_off_by_default_no_task_no_request(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    assert "cloud_traffic" in FEATURES
    pub = (await admin.get("/api/settings/public")).json()["features"]
    assert pub["cloud_traffic"] is False
    svc = rt.flowlogs
    assert not svc.on and svc._loop_task is None  # noqa: SLF001
    t = rt.clock.now() - timedelta(minutes=20)
    put(mock, build.key("central/", ACCT, REGION, FL, t), build.obj([]))
    await insert_source(rt)
    rt.flowlogs.autopoll = True
    n = len(mock.state.log)
    await asyncio.sleep(0.2)
    assert len(mock.state.log) == n
    for path in (
        "/api/cloud/traffic/sources",
        "/api/flows/cloud/status",
        "/api/flows/cloud/entities?kind=vpc",
    ):
        assert (await admin.get(path)).status_code == 409
    # ON: the scheduler starts and polls the enabled source
    await feats(admin, cloud_traffic=True)
    assert svc.on and svc._loop_task is not None  # noqa: SLF001

    async def polled() -> bool:
        return any(e.get("op", "").startswith("s3_") for e in mock.state.log[n:])

    for _ in range(100):
        if await polled():
            break
        await asyncio.sleep(0.05)
    assert await polled()
    for _ in range(100):  # let the poll finish before switching OFF
        if not any(not t.done() for t in svc.running.values()):
            break
        await asyncio.sleep(0.05)
    await feats(admin, cloud_traffic=False)
    assert not svc.on and svc._loop_task is None and svc.running == {}  # noqa: SLF001
    m = len(mock.state.log)
    await asyncio.sleep(0.2)
    assert len(mock.state.log) == m
    # data and configuration are kept
    assert await scalar(rt, "SELECT count(*) FROM cloud_traffic_sources") == 1
