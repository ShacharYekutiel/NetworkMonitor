"""[1.10.0] Upgrade 1.9.0 → 1.10.0 with a working assistant (lead decision 1): a database at
1.9.0's head (`0042_operations`) whose `assistant` row holds the AWS authentication written the
1.9 way (`assistant.config.merge`: the secret AES-GCM encrypted, AAD `assistant.<field>`) is
migrated by `0043_aws_connections`. Afterwards the assistant's credentials resolve through the
converted connection "Default" (the new code path: `connection_id` → connection view →
provider) and a Bedrock call (the mock stands in for the model) succeeds with zero admin action;
the 1.9 fields stay in the row only as the ciphertexts 1.9.0 needs after a rollback (no
plaintext copy anywhere: settings, connections, audit, logs). Both database modes."""

from __future__ import annotations

import copy
import json
import logging
import secrets
from typing import Any

import asyncpg
import pytest

from netmon.assistant import config as acfg
from netmon.aws import connections as conns
from netmon.runtime import Runtime
from tests.conftest import TEST_DATABASE_URL, _plain, db_url_for, requires_db, revision_of
from tests.p4_aws import AKID, MODEL, SECRET, start_mock

pytestmark = requires_db
SK = "upgrade-19-secret-key-0000000000000000"


@pytest.fixture(scope="module")
def mock(tmp_path_factory: pytest.TempPathFactory) -> Any:
    m = start_mock(tmp_path_factory)
    yield m
    m.stop()


def _assistant_19(mock: Any) -> dict[str, Any]:
    """The `assistant` row as 1.9.0 stores it (no `connection_id` / `access` yet)."""
    base = {
        k: v
        for k, v in copy.deepcopy(acfg.DEFAULT_ASSISTANT).items()
        if k not in ("connection_id", "access")
    }
    return acfg.merge(
        base,
        {
            "auth_mode": "access_key",
            "access_key_id": AKID,
            "secret_access_key": SECRET,
            "region": "us-east-1",
            "model_id": MODEL,
            "endpoint_url": mock.url,
            "control_endpoint_url": mock.url,
            "proxy_mode": "direct",
        },
        SK,
    )


@pytest.mark.parametrize("mode", ["timescale", "fallback"])
async def test_upgrade_from_1_9_keeps_the_assistant_working(
    mode: str, rt: Runtime, mock: Any, caplog: pytest.LogCaptureFixture
) -> None:
    from netmon.assistant.bedrock import BedrockClient
    from netmon.aws import transport as tp
    from netmon.aws.credentials import CachingProvider
    from netmon.db import timescale
    from netmon.db.engine import make_engine
    from netmon.db.migrate import migration_head, run_migrations

    assert TEST_DATABASE_URL
    if mode == "timescale" and rt.settings.netmon_disable_timescale:
        pytest.skip("suite runs in forced fallback mode")
    p41, before = revision_of("P4-1")
    assert (p41, before) == ("0043", "0042")  # [1.10] 0044_aws_inventory follows
    name = f"netmon_test_up19_{secrets.token_hex(3)}"
    adm = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await adm.execute(f'CREATE DATABASE "{name}"')
    url = db_url_for(name)
    engine = make_engine(url.replace("postgresql://", "postgresql+asyncpg://"))
    try:
        await run_migrations(engine, secret_key=SK, target=before)  # 1.9.0
        enabled = await timescale.bootstrap(engine, 90, disabled=(mode == "fallback"))
        if mode == "timescale" and not enabled:
            pytest.skip("TimescaleDB not available")
        legacy = _assistant_19(mock)
        c = await asyncpg.connect(url)
        try:
            await c.execute(
                "INSERT INTO settings (key, value) VALUES ('assistant', $1::jsonb) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                json.dumps(legacy),
            )
        finally:
            await c.close()
        with caplog.at_level(logging.DEBUG):
            await run_migrations(engine, secret_key=SK)  # → 1.10.0
        c = await asyncpg.connect(url)
        try:
            assert await c.fetchval("SELECT version_num FROM alembic_version") == migration_head()
            rows = [dict(r) for r in await c.fetch("SELECT * FROM cloud_connections")]
            asst = json.loads(await c.fetchval("SELECT value FROM settings WHERE key='assistant'"))
            dump = " ".join(
                [r["v"] for r in await c.fetch("SELECT value::text AS v FROM settings")]
                + [
                    r["v"]
                    for r in await c.fetch("SELECT settings::text AS v FROM cloud_connections")
                ]
                + [
                    r["v"]
                    for r in await c.fetch("SELECT row_to_json(a)::text AS v FROM audit_log a")
                ]
            )
        finally:
            await c.close()
        # one connection "Default", the assistant points at it, same region / model
        assert len(rows) == 1 and rows[0]["name"] == "Default" and rows[0]["is_default"]
        assert asst["connection_id"] == rows[0]["id"]
        assert asst["access"] == {"mode": "direct", "role_arn": None, "external_id": None}
        assert (asst["region"], asst["model_id"]) == ("us-east-1", MODEL)
        # nothing in plaintext anywhere; the 1.9 keys are ciphertext only (rollback to 1.9.0)
        assert SECRET not in dump and SECRET not in caplog.text
        assert "secret_access_key" not in asst and asst["secret_access_key_enc"]
        # the new code path: connection_id → view → provider → one Bedrock call
        row = {
            **rows[0],
            "settings": json.loads(rows[0]["settings"]),
            "endpoint_overrides": json.loads(rows[0]["endpoint_overrides"]),
        }
        v = conns.view(row)
        assert conns.configured(v) and v["access_key_id"] == AKID
        http = tp.make_client({"proxy_mode": "direct"})
        try:
            provider = CachingProvider(conns.make_provider(v, http, SK))
            cfg = {**copy.deepcopy(acfg.DEFAULT_ASSISTANT), **asst, "proxy_mode": "direct"}
            client = BedrockClient(cfg, provider, http)
            out = await client.converse(
                {
                    "messages": [{"role": "user", "content": [{"text": "x"}]}],
                    "inferenceConfig": {"maxTokens": 20},
                }
            )
        finally:
            await http.aclose()
        assert out["stopReason"]
        sig = mock.requests("converse")[-1]["sig"]
        assert sig["ok"] and sig["access_key_id"] == AKID
    finally:
        await engine.dispose()
        await adm.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await adm.close()
