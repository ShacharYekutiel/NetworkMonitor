"""[1.10.0] No secret value of an AWS connection (secret access key, session token, private key,
CSR key) in API responses, logs, the audit log and its CSV export, events or the settings export;
the ExternalId (needed by admins in the trust policy, so shown on the assistant settings and the
rendered policies) never in the audit log, logs, events or a URL."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.p4_aws import (
    BEDROCK_ROLE,
    EXT_ID,
    SECRET,
    assistant_fields,
    create_ak,
    create_network,
    env_setup,
    feats,
    hop_access,
    pki_file,
    start_mock,
    trust_model,
)

pytestmark = requires_db
TOKEN = "IQoJb3JpZ2luX2VjEJr//////////wEaCXVzLWVhc3QtMSJHMEUCIQ" + "C" * 60
SECRET_NEW = "mockStaticSecretKey/000000000000000000002"


@pytest.fixture(scope="module")
def mock(tmp_path_factory: pytest.TempPathFactory) -> Any:
    m = start_mock(tmp_path_factory)
    yield m
    m.stop()


@pytest.fixture
async def env(rt: Runtime, admin: httpx.AsyncClient, mock: Any, monkeypatch: pytest.MonkeyPatch):
    await env_setup(rt, mock, monkeypatch)
    yield admin
    await feats(admin, assistant=False)


def _key_body(pem: bytes) -> str:
    """A distinctive line of a private key PEM."""
    lines = [x for x in pem.decode().splitlines() if x and not x.startswith("-----")]
    return lines[len(lines) // 2]


async def test_no_secret_anywhere(
    rt: Runtime, env: httpx.AsyncClient, mock: Any, caplog: pytest.LogCaptureFixture
) -> None:
    c = env
    caplog.set_level(logging.DEBUG)
    await feats(c, audit=True)
    seen: list[str] = []

    async def call(method: str, url: str, **kw: Any) -> httpx.Response:
        r = await c.request(method, url, **kw)
        seen.append(r.text)
        return r

    a = await create_ak(c, mock, "Keys", session_token=TOKEN)
    n = await create_network(c, mock)
    leaf_key = _key_body(pki_file(mock, "leaf-rsa.key"))
    await call("POST", f"/api/cloud/connections/{n['id']}/cert/csr", json={"common_name": "x"})
    await call("POST", "/api/cloud/test", json={"target": "connection", "connection_id": a["id"]})
    mock.mode("unable_to_assume", "sessions", times=1)
    await call("POST", "/api/cloud/test", json={"target": "connection", "connection_id": n["id"]})
    trust_model(mock)
    await call(
        "POST", "/api/cloud/test",
        json={"target": "connection", "connection_id": n["id"], "access": hop_access()},
    )  # fmt: skip
    await call("PATCH", f"/api/cloud/connections/{a['id']}", json={"secret_access_key": SECRET_NEW})
    await call(
        "POST", "/api/cloud/policy",
        json={"for": "connection", "connection_id": n["id"], "role_arn": BEDROCK_ROLE,
              "external_id": EXT_ID},
    )  # fmt: skip
    # the assistant onto the RA connection with a hop (its endpoint overrides removed first:
    # another key would sign for them, `credentials_required_for_endpoint_change`)
    await call("PUT", "/api/assistant/knowledge", json={"endpoint_url": None})
    body = {**assistant_fields(mock), "endpoint_url": None, "control_endpoint_url": None}
    r = await call(
        "PUT", "/api/assistant/settings",
        json={**body, "connection_id": n["id"], "access": hop_access()},
    )  # fmt: skip
    assert r.status_code == 200, r.text
    a_url, n_url = f"/api/cloud/connections/{a['id']}", f"/api/cloud/connections/{n['id']}"
    for url in ("/api/cloud/connections", a_url, n_url, "/api/assistant/settings", "/api/settings"):
        await call("GET", url)
    audit_json = (await c.get("/api/audit", params={"page_size": 500})).json()["items"]
    audit_csv = (await c.get("/api/audit/export.csv")).text
    async with rt.engine.connect() as conn:
        events = " ".join(
            r[0] for r in (await conn.execute(text("SELECT row_to_json(e)::text FROM events e")))
        )
    secrets_ = [SECRET, SECRET_NEW, TOKEN, leaf_key, "PRIVATE KEY"]
    everywhere = {
        "api": " ".join(seen),
        "audit": str(audit_json),
        "audit_csv": audit_csv,
        "events": events,
        "logs": caplog.text,
    }
    for where, blob in everywhere.items():
        for s in secrets_:
            assert s not in blob, (where, s[:12])
    for where in ("audit", "audit_csv", "events", "logs"):
        assert EXT_ID not in everywhere[where], where
    assert "aws_connection.update" in str(audit_json) and "secret_access_key_set" in str(audit_json)
