"""[3b] Stored credentials must be entered again when an endpoint URL they are used against
changes (owner decision, same rule as the AWS connections of 1.9.0): an admin without the key
must not be able to point `endpoint_url`, `control_endpoint_url`, `ra_endpoint_url` or the
Knowledge Base `endpoint_url` at their own host and receive requests signed with the stored
secret / uploaded key (or the session token). `evil` is a second mock that stands for that
host: it must never see a request unless the secret was entered in the same request."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from netmon.assistant import config as acfg
from netmon.runtime import Runtime
from tests import test_3b_conn_api as base
from tests.conftest import requires_db
from tests.test_3b_conn_api import (
    ASIA_ID,
    ASIA_SECRET,
    ASIA_TOKEN,
    SECRET,
    MockBedrock,
    _register_session,
    conn,
    enable,
    feats,
    pki_file,
    upload,
)

# the fixtures of the connection tests (Bedrock mock, settings reset)
mock = base.mock
env = base.env

pytestmark = requires_db
CODE = "credentials_required_for_endpoint_change"


@pytest.fixture(scope="module")
def evil(tmp_path_factory: pytest.TempPathFactory) -> Any:
    m = MockBedrock(pki_dir=str(tmp_path_factory.mktemp("evil-pki")))
    m.start()
    yield m
    m.stop()


@pytest.fixture
def clean_evil(evil: Any) -> Any:
    evil.reset()
    return evil


def fields_of(r: httpx.Response) -> list[str]:
    body = r.json()
    assert r.status_code == 422 and body["error"]["code"] == CODE, (
        r.status_code,
        body.get("error"),
    )
    return [d["loc"][-1] for d in body["error"]["details"]]


async def upload_leaf(c: httpx.AsyncClient, mock: Any) -> None:
    r = await upload(
        c,
        {
            "file": ("leaf.pem", pki_file(mock, "leaf-rsa.pem")),
            "key": ("leaf.key", pki_file(mock, "leaf-rsa.key")),
        },
    )
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- access key: save, then use
@pytest.mark.parametrize("field", ["endpoint_url", "control_endpoint_url"])
async def test_saved_endpoint_change_needs_secret(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any, field: str
) -> None:
    c, evil = env, clean_evil
    assert (await c.put("/api/assistant/settings", json=conn(mock))).status_code == 200
    r = await c.put("/api/assistant/settings", json={field: evil.url + "/"})
    # whatever the answer, the stored secret must not reach the new host afterwards
    await c.post("/api/assistant/test", json={})
    await c.post("/api/assistant/models", json={})
    assert evil.requests() == [], "requests signed with the stored secret reached the new host"
    assert fields_of(r) == ["secret_access_key"]
    assert SECRET not in r.text
    s = (await c.get("/api/assistant/settings")).json()
    assert s[field] == mock.url  # nothing saved
    # entered again in the same request: allowed; the same URL again (case, slash): free
    r = await c.put("/api/assistant/settings", json={field: evil.url, "secret_access_key": SECRET})
    assert r.status_code == 200, r.text
    r = await c.put("/api/assistant/settings", json={field: evil.url.upper() + "/"})
    assert r.status_code == 200, r.text
    # back to the AWS default needs nothing
    r = await c.put("/api/assistant/settings", json={field: None})
    assert r.status_code == 200 and r.json()[field] is None, r.text


async def test_session_token_must_be_entered_or_cleared(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    _register_session(mock)
    body = conn(
        mock, access_key_id=ASIA_ID, secret_access_key=ASIA_SECRET, session_token=ASIA_TOKEN
    )
    assert (await c.put("/api/assistant/settings", json=body)).status_code == 200
    r = await c.put("/api/assistant/settings", json={"endpoint_url": evil.url})
    assert sorted(fields_of(r)) == ["secret_access_key", "session_token"]
    r = await c.put(
        "/api/assistant/settings", json={"endpoint_url": evil.url, "secret_access_key": ASIA_SECRET}
    )
    assert fields_of(r) == ["session_token"] and ASIA_TOKEN not in r.text
    r = await c.post(
        "/api/assistant/test",
        json={"settings": {"endpoint_url": evil.url, "secret_access_key": ASIA_SECRET}},
    )
    assert fields_of(r) == ["session_token"]
    assert evil.requests() == []
    r = await c.put(
        "/api/assistant/settings",
        json={"endpoint_url": evil.url, "secret_access_key": ASIA_SECRET, "session_token": ""},
    )
    assert r.status_code == 200 and r.json()["session_token_set"] is False, r.text


# ---------------------------------------------------------------- draft URL in test / models
async def test_draft_url_in_test_and_models(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    assert (await c.put("/api/assistant/settings", json=conn(mock))).status_code == 200
    r1 = await c.post("/api/assistant/test", json={"settings": {"endpoint_url": evil.url}})
    r2 = await c.post(
        "/api/assistant/models", json={"settings": {"control_endpoint_url": evil.url}}
    )
    r3 = await c.post("/api/assistant/test", json={"settings": {"ra_endpoint_url": evil.url}})
    assert evil.requests() == [], "a draft URL received requests signed with the stored secret"
    assert fields_of(r1) == fields_of(r2) == fields_of(r3) == ["secret_access_key"]
    # a test that carries its own secret is fine (it is sent where the admin says)
    r = await c.post(
        "/api/assistant/test",
        json={"settings": {"endpoint_url": evil.url, "secret_access_key": SECRET}},
    )
    assert r.status_code == 200 and r.json()["ok"], r.text
    assert evil.requests("converse_stream")
    # a draft that only removes overrides is free
    r = await c.post("/api/assistant/models", json={"settings": {"control_endpoint_url": None}})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- switching mode away and back
async def test_mode_switch_away_and_back(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    assert (await c.put("/api/assistant/settings", json=conn(mock))).status_code == 200
    r = await c.put("/api/assistant/settings", json={"auth_mode": "default_chain"})
    assert r.status_code == 200
    # default_chain has no stored material: the URL change is free there
    r = await c.put("/api/assistant/settings", json={"endpoint_url": evil.url})
    assert r.status_code == 200, r.text
    r = await c.post("/api/assistant/test", json={"settings": {"auth_mode": "access_key"}})
    r2 = await c.put("/api/assistant/settings", json={"auth_mode": "access_key"})
    await c.post("/api/assistant/test", json={})
    assert evil.requests("converse_stream") == [], "the stored secret reached the new host"
    assert fields_of(r) == fields_of(r2) == ["secret_access_key"]
    r = await c.put(
        "/api/assistant/settings", json={"auth_mode": "access_key", "secret_access_key": SECRET}
    )
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- Roles Anywhere
async def test_roles_anywhere_uploaded_key(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    # the documented order: save the endpoints, then upload the certificate
    assert (
        await c.put("/api/assistant/settings", json=conn(mock, "roles_anywhere"))
    ).status_code == 200
    await upload_leaf(c, mock)
    res = (await c.post("/api/assistant/test", json={})).json()
    assert res["ok"], res
    r1 = await c.post("/api/assistant/test", json={"settings": {"ra_endpoint_url": evil.url}})
    r2 = await c.post("/api/assistant/test", json={"settings": {"endpoint_url": evil.url}})
    r3 = await c.put("/api/assistant/settings", json={"ra_endpoint_url": evil.url})
    await c.post("/api/assistant/test", json={})
    assert evil.requests() == [], "a CreateSession signed with the stored key reached the new host"
    assert fields_of(r1) == fields_of(r2) == fields_of(r3) == ["certificate"]
    assert "upload" in r3.json()["error"]["details"][0]["msg"]
    # delete, save, upload again
    assert (await c.delete("/api/assistant/cert")).status_code == 204
    r = await c.put("/api/assistant/settings", json={"ra_endpoint_url": mock.url + "/"})
    assert r.status_code == 200, r.text
    await upload_leaf(c, mock)
    assert (await c.post("/api/assistant/test", json={})).json()["ok"]


async def test_roles_anywhere_pending_csr(env: httpx.AsyncClient, mock: Any) -> None:
    c = env
    assert (
        await c.put("/api/assistant/settings", json=conn(mock, "roles_anywhere"))
    ).status_code == 200
    r = await c.post("/api/assistant/cert/csr", json={"common_name": "netmonitor.example.net"})
    assert r.status_code == 200, r.text
    r = await c.put("/api/assistant/settings", json={"endpoint_url": "http://127.0.0.1:9"})
    assert fields_of(r) == ["csr"]
    assert (await c.delete("/api/assistant/cert/csr")).status_code == 204
    r = await c.put("/api/assistant/settings", json={"endpoint_url": "http://127.0.0.1:9"})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- Knowledge Base endpoint
async def test_knowledge_base_endpoint(
    rt: Runtime, env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    # no stored credentials yet: setting the KB endpoint is free
    r = await c.put(
        "/api/assistant/knowledge",
        json={"knowledge_base_id": "QAKBTEST01", "endpoint_url": mock.url},
    )
    assert r.status_code == 200, r.text
    await enable(c, conn(mock))
    r1 = await c.post(
        "/api/assistant/knowledge/test", json={"settings": {"endpoint_url": evil.url}}
    )
    r2 = await c.put("/api/assistant/knowledge", json={"endpoint_url": evil.url})
    await c.post("/api/assistant/knowledge/test", json={})
    assert evil.requests() == [], "a Retrieve signed with the stored secret reached the new host"
    assert fields_of(r1) == fields_of(r2) == ["secret_access_key"]
    # entered again: it must be the stored secret (the KB has no credentials of its own)
    r = await c.put(
        "/api/assistant/knowledge",
        json={"endpoint_url": evil.url, "secret_access_key": "x" * 40},
    )
    assert fields_of(r) == ["secret_access_key"] and "x" * 40 not in r.text
    r = await c.post(
        "/api/assistant/knowledge/test",
        json={"settings": {"endpoint_url": evil.url, "secret_access_key": SECRET}},
    )
    assert r.status_code == 200 and evil.requests("retrieve"), r.text
    # back to the AWS default needs nothing
    r = await c.put("/api/assistant/knowledge", json={"endpoint_url": None})
    assert r.status_code == 200, r.text
    rows = (await c.get("/api/audit", params={"page_size": 500})).json()["items"]
    assert SECRET not in str(rows)
    await feats(c, assistant=False)


async def test_knowledge_endpoint_then_mode_switch(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    """KB endpoint changed while the connection had no stored material in use, then the mode
    switched back onto the stored secret: entered again."""
    c, evil = env, clean_evil
    plain = conn(mock, endpoint_url=None, control_endpoint_url=None)
    assert (await c.put("/api/assistant/settings", json=plain)).status_code == 200
    assert (
        await c.put("/api/assistant/settings", json={"auth_mode": "default_chain"})
    ).status_code == 200
    r = await c.put("/api/assistant/knowledge", json={"endpoint_url": evil.url})
    assert r.status_code == 200, r.text
    r = await c.put("/api/assistant/settings", json={"auth_mode": "access_key"})
    assert fields_of(r) == ["secret_access_key"]


# ---------------------------------------------------------------- pure rule
def test_reentry_rule_units() -> None:
    before = {"auth_mode": "access_key", "secret_access_key_enc": "x", "endpoint_url": None}
    after = {**before, "endpoint_url": "https://a.example"}
    assert acfg.reentry_required(before, after, {}) == ["secret_access_key"]
    assert acfg.reentry_required(before, after, {"secret_access_key": "s"}) == []
    assert acfg.reentry_required(after, before, {}) == []  # removed: free
    assert acfg.reentry_required(after, {**after, "endpoint_url": "HTTPS://A.example/"}, {}) == []
    ra = {"auth_mode": "roles_anywhere", "ra_key_enc": "k", "ra_csr_key_enc": "c"}
    ra2 = {**ra, "ra_endpoint_url": "https://ra.example"}
    assert acfg.reentry_required(ra, ra2, {}) == ["certificate", "csr"]
    assert acfg.reentry_required(ra, ra2, {}, host_files=True) == []  # host files: not stored
    dc = {**before, "auth_mode": "default_chain", "endpoint_url": "https://a.example"}
    assert acfg.reentry_required({**dc, "endpoint_url": None}, dc, {}) == []
    assert acfg.reentry_required(dc, {**dc, "auth_mode": "access_key"}, {}) == ["secret_access_key"]
    # the KB override counts as configured for a mode switch
    plain = {**before, "auth_mode": "default_chain"}
    kb = {"endpoint_url": "https://kb.example"}
    assert acfg.reentry_required(plain, {**plain, "auth_mode": "access_key"}, {}) == []
    assert acfg.reentry_required(plain, {**plain, "auth_mode": "access_key"}, {}, kb=kb) == [
        "secret_access_key"
    ]
