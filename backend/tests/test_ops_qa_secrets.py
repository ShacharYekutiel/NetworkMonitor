"""[ops] QA (architecture § 18.9 / § 18.12 "Secrets"): no seeded secret ever appears in an
operation's API responses, frames, stored row (`params`, `input`, `error`, failures), the log
lines of the operations service or an export file name.

Seeded (fake, test-only) secrets: an SNMP community (device credentials, discovery extra
communities, a profile), an SSH password (device credentials; the SSH simulator refuses it, so
the backup fails with an error), an SNMPv3 auth pass, a webhook URL token and an SMTP password
(a report run that sends to both and fails).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.operations import sanitize
from netmon.runtime import Runtime
from tests.conftest import default_group_id, make_device, requires_db
from tests.ssh_sim import Sim
from tests.test_ops_qa_permissions import landed, needs

pytestmark = requires_db

COMMUNITY = "public-test-community"
SSH_PW = "test-ssh-password"
V3_AUTH = "test-v3-authpass"
HOOK_TOKEN = "secret-webhook-token-123"
SMTP_PW = "test-smtp-password"
SECRETS = (COMMUNITY, SSH_PW, V3_AUTH, HOOK_TOKEN, SMTP_PW)


@pytest.fixture
async def sim() -> AsyncIterator[Sim]:
    s = await Sim().start()
    yield s
    s.stop()


async def wait_all(rt: Runtime, timeout: float = 60) -> None:
    end = asyncio.get_running_loop().time() + timeout
    while rt.operations.live_handles():
        assert asyncio.get_running_loop().time() < end, rt.operations.live_handles()
        await asyncio.sleep(0.1)


def leaks(blob: str) -> list[str]:
    return [s for s in SECRETS if s in blob]


def test_sanitizer_redacts_url_tokens_and_key_values() -> None:
    for raw in (
        f"POST https://hooks.example.test/services/T000/{HOOK_TOKEN} failed: 500",
        f"https://user:{SMTP_PW}@smtp.example.test:587/ refused",
        f"login failed: password={SMTP_PW}",
        f"token {HOOK_TOKEN}",
    ):
        out = sanitize.error_text(raw) or ""
        assert not leaks(out), (raw, out)
        assert len(out) <= 1000
    # the subsystem's known secrets are removed whatever the text around them
    out = sanitize.error_text(f"snmp community {COMMUNITY} rejected", secrets=[COMMUNITY])
    assert COMMUNITY not in (out or "")
    assert sanitize.message_text("x" * 2000) and len(sanitize.message_text("x" * 2000)) <= 500


@needs("discovery.scan", "config_backup.run", "report.run", "ports.refresh")
async def test_no_secret_leaves_an_operation(
    rt: Runtime,
    admin: httpx.AsyncClient,
    feats: Any,
    sim: Sim,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)
    feats(config_backup=True, reports=True, audit=True)
    await rt.configbackup.feature_changed("config_backup", True)
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1_000_000)
    rt.hub.listeners.append(q)
    responses: list[str] = []
    try:
        gid = await default_group_id(admin)
        # 1) a device with an SNMP community and an SSH password the simulator refuses
        dev = await make_device(
            admin,
            name="sw-secret",
            host="127.0.0.1",
            snmp_credentials={"version": "v2c", "community": COMMUNITY, "port": 1},
            ssh_credentials={"username": "netmon", "password": SSH_PW, "port": sim.port},
            config_backup_driver="hpe_comware",
        )
        r = await admin.post(f"/api/devices/{dev['id']}/config/backup")
        assert r.status_code == 202, r.text
        responses.append(r.text)
        # 2) ports refresh of that device (SNMP with the community, nothing listens)
        r = await admin.post(f"/api/devices/{dev['id']}/ports/refresh")
        responses.append(r.text)
        # 3) an ad-hoc scan and a profile scan with extra communities and an SNMPv3 pass
        opts = {
            "ping": False,
            "tcp": False,
            "snmp_port": 1,
            "extra_communities": [COMMUNITY],
            "extra_v3": [
                {
                    "v3_username": "u3",
                    "v3_security_level": "authNoPriv",
                    "v3_auth_protocol": "SHA",
                    "v3_auth_key": V3_AUTH,
                }
            ],
        }
        r = await admin.post(
            "/api/discovery/scans",
            json={"targets": ["127.0.80.1", "127.0.80.2"], "group_id": gid, "options": opts},
        )
        assert r.status_code == 202, r.text
        responses.append(r.text)
        await rt.discovery.wait()
        p = await admin.post(
            "/api/discovery/profiles",
            json={
                "name": "secret-lab",
                "targets": ["127.0.81.1"],
                "group_id": gid,
                "options": opts,
            },
        )
        assert p.status_code == 201, p.text
        r = await admin.post(f"/api/discovery/profiles/{p.json()['id']}/run")
        assert r.status_code == 202, r.text
        prof_op = r.json()["operation_id"]
        await rt.discovery.wait()
        await wait_all(rt)
        r = await admin.post(f"/api/operations/{prof_op}/rerun")
        assert r.status_code == 202, r.text
        responses.append(r.text)
        await rt.discovery.wait()
        # 4) a report run that sends to a webhook with a token in its URL and an e-mail
        #    through an SMTP server with a password (both fail)
        r = await admin.put(
            "/api/settings",
            json={
                "smtp": {
                    "host": "127.0.0.1",
                    "port": 9,
                    "username": "mailer",
                    "password": SMTP_PW,
                    "from_address": "nm@example.test",
                    "security": "none",
                }
            },
        )
        assert r.status_code == 200, r.text
        ch = await admin.post(
            "/api/notification-channels",
            json={
                "name": "hook",
                "type": "webhook",
                "config": {"url": f"http://127.0.0.1:9/services/T000/{HOOK_TOKEN}"},
            },
        )
        assert ch.status_code == 201, ch.text
        rep = await admin.post(
            "/api/reports",
            json={
                "name": "Secret report",
                "language": "en",
                "sections": ["availability"],
                "schedule": "none",
                "email_to": ["ops@example.test"],
                "channel_ids": [ch.json()["id"]],
            },
        )
        assert rep.status_code == 201, rep.text
        start = datetime.now(UTC) - timedelta(days=7)
        r = await admin.post(
            f"/api/reports/{rep.json()['id']}/run",
            json={
                "period_start": start.isoformat(),
                "period_end": (start + timedelta(days=7)).isoformat(),
                "send": True,
            },
        )
        assert r.status_code == 202, r.text
        responses.append(r.text)
        await rt.reports.idle()
        # 5) sensors.create_many refuses types whose config may hold a secret
        if landed("sensors.create_many"):
            r = await admin.post(
                "/api/operations",
                json={
                    "kind": "sensors.create_many",
                    "request_id": str(uuid.uuid4()),
                    "params": {
                        "device_id": dev["id"],
                        "items": [
                            {
                                "type": "http",
                                "name": "h",
                                "config": {"url": f"http://u:{SSH_PW}@127.0.0.1/"},
                            }
                        ],
                    },
                },
            )
            assert r.status_code == 422, r.text
            responses.append(r.text)
        await wait_all(rt)
        await rt.operations.flush()
        # every operation through every read endpoint
        hist = await admin.get("/api/operations/history?page_size=1000")
        responses.append(hist.text)
        ops = hist.json()["items"]
        kinds = {o["kind"] for o in ops}
        assert {"config_backup.run", "discovery.scan", "report.run"} <= kinds, kinds
        for o in ops:
            for path in ("", "/failures"):
                responses.append((await admin.get(f"/api/operations/{o['id']}{path}")).text)
        responses.append((await admin.get("/api/operations?view=finished")).text)
        # the backup really failed with an error (so its text was checked)
        cb = next(o for o in ops if o["kind"] == "config_backup.run")
        assert cb["state"] in ("failed", "partial"), cb
        failures = (await admin.get(f"/api/operations/{cb['id']}/failures")).json()["items"]
        assert failures or cb["error"], cb
        rep_op = next(o for o in ops if o["kind"] == "report.run")
        assert rep_op["counters"].get("deliveries_failed", 0) >= 1, rep_op
    finally:
        rt.hub.listeners.remove(q)
    frames = []
    while not q.empty():
        m = q.get_nowait()
        if m["type"].startswith("operation"):
            frames.append(json.dumps(m))
    assert frames
    async with rt.sessionmaker() as s:
        stored = json.dumps(
            [r[0] for r in await s.execute(text("SELECT row_to_json(o)::text FROM operations o"))]
            + [
                r[0]
                for r in await s.execute(
                    text("SELECT row_to_json(f)::text FROM operation_failures f")
                )
            ]
        )
    assert not leaks("\n".join(responses)), leaks("\n".join(responses))
    assert not leaks("\n".join(frames)), leaks("\n".join(frames))
    assert not leaks(stored), leaks(stored)  # params, input, error, failure messages
    ops_logs = "\n".join(
        r.getMessage()
        for r in caplog.records
        if r.name.startswith(("netmon.operations", "netmon.api.operations"))
    )
    assert not leaks(ops_logs), leaks(ops_logs)
    # the operation lines exist and carry only id, kind, state, error code
    lines = [r.getMessage() for r in caplog.records if r.name == "netmon.operations"]
    assert any(m.startswith("operation ") for m in lines)
    every_log = "\n".join(r.getMessage() for r in caplog.records)
    found = leaks(every_log)
    if found:  # outside the operations service: reported in .devenv/team/defects.md
        culprits = sorted(
            {r.name for r in caplog.records if any(s in r.getMessage() for s in found)}
        )
        pytest.fail(f"secrets {found} in log lines of {culprits}")
