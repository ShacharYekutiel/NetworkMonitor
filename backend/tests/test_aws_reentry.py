"""[1.10.0] 1.9's `credentials_required_for_endpoint_change` on the shared AWS connections
(`netmon.aws.reentry`, architecture § 15.1.17). An admin without the secret must not be able to
point an endpoint the stored material signs for (a connection's endpoint override or proxy, the
assistant's Bedrock / control / Knowledge Base endpoint, the default connection the assistant
uses, a copied certificate) at their own host. `evil` stands for that host: it must never see a
request unless the secret was entered in the same request. Replaces 1.9's
`test_3b_reentry.py` (the authentication moved off the assistant settings)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from netmon.aws import reentry
from tests import test_3b_conn_api as base
from tests.conftest import requires_db
from tests.test_3b_conn_api import (
    AKID,
    ASIA_ID,
    ASIA_SECRET,
    ASIA_TOKEN,
    SECRET,
    STATIC_KEYS,
    MockBedrock,
    _register_session,
    conn_id,
    feats,
    pki_file,
    put_conn,
    upload,
)

mock = base.mock
env = base.env

pytestmark = requires_db
CODE = "credentials_required_for_endpoint_change"
AKID2 = "AKIAMOCKSTATIC000002"
SECRET2 = STATIC_KEYS[AKID2]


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
    assert r.status_code == 422 and body["error"]["code"] == CODE, (r.status_code, body)
    return [d["loc"][-1] for d in body["error"]["details"]]


def sts(url: str) -> list[dict[str, str]]:
    return [{"service": "sts", "region": "us-east-1", "url": url}]


async def upload_leaf(c: httpx.AsyncClient, mock: Any) -> None:
    files = {
        "file": ("leaf.pem", pki_file(mock, "leaf-rsa.pem")),
        "key": ("leaf.key", pki_file(mock, "leaf-rsa.key")),
    }
    r = await upload(c, files)
    assert r.status_code == 200, r.text


async def audit_text(c: httpx.AsyncClient) -> str:
    return str((await c.get("/api/audit", params={"page_size": 500})).json()["items"])


# ---------------------------------------------------------------- connection level
async def test_connection_override_and_proxy_change_need_the_secret(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    await feats(c, audit=True)
    await put_conn(c, mock)
    cid = await conn_id(c)
    r1 = await c.patch(f"/api/aws/connections/{cid}", json={"endpoint_overrides": sts(evil.url)})
    r2 = await c.post(
        "/api/aws/connections/test",
        json={"connection_id": cid, "connection": {"endpoint_overrides": sts(evil.url)}},
    )
    r3 = await c.patch(
        f"/api/aws/connections/{cid}", json={"proxy_mode": "custom", "proxy_url": evil.url}
    )
    r4 = await c.post(
        "/api/aws/connections/test",
        json={"connection_id": cid, "connection": {"proxy_mode": "custom", "proxy_url": evil.url}},
    )
    await c.post("/api/aws/connections/test", json={"connection_id": cid})
    assert evil.requests() == [], "requests signed with the stored secret reached the new host"
    assert fields_of(r1) == fields_of(r2) == fields_of(r3) == fields_of(r4)
    assert fields_of(r1) == ["secret_access_key"] and SECRET not in r1.text
    s = (await c.get(f"/api/aws/connections/{cid}")).json()
    assert s["endpoint_overrides"] == sts(mock.url) and s["proxy_mode"] == "direct"
    # a draft test that carries the secret is fine (sent where the admin says)
    r = await c.post(
        "/api/aws/connections/test",
        json={
            "connection_id": cid,
            "connection": {"endpoint_overrides": sts(evil.url), "secret_access_key": SECRET},
        },
    )
    assert r.status_code == 200 and r.json()["ok"], r.text
    assert evil.requests("sts_get_caller_identity")
    # entered again: allowed; the same URL again (case): free; removal: free
    body = {"endpoint_overrides": sts(evil.url), "secret_access_key": SECRET}
    r = await c.patch(f"/api/aws/connections/{cid}", json=body)
    assert r.status_code == 200, r.text
    r = await c.patch(
        f"/api/aws/connections/{cid}", json={"endpoint_overrides": sts(evil.url.upper() + "/")}
    )
    assert r.status_code == 200, r.text
    r = await c.patch(f"/api/aws/connections/{cid}", json={"endpoint_overrides": []})
    assert r.status_code == 200, r.text
    assert SECRET not in await audit_text(c)


async def test_connection_session_token_entered_or_cleared(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    _register_session(mock)
    await put_conn(
        c, mock, access_key_id=ASIA_ID, secret_access_key=ASIA_SECRET, session_token=ASIA_TOKEN
    )
    cid = await conn_id(c)
    r = await c.patch(f"/api/aws/connections/{cid}", json={"endpoint_overrides": sts(evil.url)})
    assert fields_of(r) == ["secret_access_key", "session_token"]
    body = {"endpoint_overrides": sts(evil.url), "secret_access_key": ASIA_SECRET}
    r = await c.patch(f"/api/aws/connections/{cid}", json=body)
    assert fields_of(r) == ["session_token"] and ASIA_TOKEN not in r.text
    r = await c.patch(f"/api/aws/connections/{cid}", json={**body, "session_token": ""})
    assert r.status_code == 200 and r.json()["session_token_set"] is False, r.text
    assert evil.requests() == []


async def test_connection_mode_switch_back_onto_the_stored_secret(
    env: httpx.AsyncClient, mock: Any
) -> None:
    """The stored secret stays in the row while the connection is `default_chain`; switching
    back while an endpoint (the assistant's) is configured needs it entered again."""
    c = env
    await put_conn(c, mock)
    cid = await conn_id(c)
    r = await c.patch(f"/api/aws/connections/{cid}", json={"auth_mode": "default_chain"})
    assert r.status_code == 200, r.text
    r = await c.patch(f"/api/aws/connections/{cid}", json={"auth_mode": "access_key"})
    assert fields_of(r) == ["secret_access_key"]
    r = await c.patch(
        f"/api/aws/connections/{cid}",
        json={"auth_mode": "access_key", "secret_access_key": SECRET},
    )
    assert r.status_code == 200, r.text


async def test_roles_anywhere_certificate_and_csr(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    await put_conn(c, mock, "roles_anywhere")  # endpoints first, the certificate after
    await upload_leaf(c, mock)
    cid = await conn_id(c)
    assert (await c.post("/api/aws/connections/test", json={"connection_id": cid})).json()["ok"]
    bad = [{"service": "rolesanywhere", "region": "us-east-1", "url": evil.url}]
    r1 = await c.patch(f"/api/aws/connections/{cid}", json={"endpoint_overrides": bad})
    r2 = await c.post(
        "/api/aws/connections/test",
        json={"connection_id": cid, "connection": {"endpoint_overrides": bad}},
    )
    # the assistant's endpoint too (the session credentials derived from the key go there)
    r3 = await c.put("/api/assistant/settings", json={"endpoint_url": evil.url})
    assert evil.requests() == [], "a request signed with the stored key reached the new host"
    assert fields_of(r1) == fields_of(r2) == fields_of(r3) == ["certificate"]
    assert "upload" in r1.json()["error"]["details"][0]["msg"]
    assert "Settings → AWS" in r3.json()["error"]["details"][0]["msg"]
    r = await c.post(f"/api/aws/connections/{cid}/cert/csr", json={"common_name": "netmon-x"})
    assert r.status_code == 200, r.text
    r = await c.patch(f"/api/aws/connections/{cid}", json={"endpoint_overrides": bad})
    assert fields_of(r) == ["certificate", "csr"]
    # delete both, save, upload again
    assert (await c.delete(f"/api/aws/connections/{cid}/cert/csr")).status_code == 204
    assert (await c.delete(f"/api/aws/connections/{cid}/cert")).status_code == 204
    ok = [{"service": "rolesanywhere", "region": "us-east-1", "url": mock.url + "/"}]
    r = await c.patch(f"/api/aws/connections/{cid}", json={"endpoint_overrides": ok})
    assert r.status_code == 200, r.text
    await upload_leaf(c, mock)


async def test_certificate_copy_is_not_a_reentry(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    await put_conn(c, mock, "roles_anywhere")
    await upload_leaf(c, mock)
    src = await conn_id(c)
    body = {
        "name": "Elsewhere",
        "auth_mode": "roles_anywhere",
        "region": "us-east-1",
        "endpoint_overrides": [
            {"service": "rolesanywhere", "region": "us-east-1", "url": evil.url}
        ],
    }
    r = await c.post("/api/aws/connections", json=body)
    assert r.status_code == 201, r.text
    dst = r.json()["id"]
    r = await c.post(f"/api/aws/connections/{dst}/cert/copy", json={"from_connection_id": src})
    assert fields_of(r) == ["from_connection_id"]
    # same endpoints as the source: allowed
    r = await c.patch(
        f"/api/aws/connections/{dst}",
        json={"endpoint_overrides": [{"service": "sts", "region": "us-east-1", "url": mock.url}]},
    )
    assert r.status_code == 200, r.text
    r = await c.post(f"/api/aws/connections/{dst}/cert/copy", json={"from_connection_id": src})
    assert r.status_code == 200, r.text
    assert evil.requests() == []


# ---------------------------------------------------------------- consumer level (assistant)
@pytest.mark.parametrize("field", ["endpoint_url", "control_endpoint_url"])
async def test_assistant_endpoint_change_needs_the_connection_secret(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any, field: str
) -> None:
    c, evil = env, clean_evil
    await feats(c, audit=True)
    await put_conn(c, mock)
    r = await c.put("/api/assistant/settings", json={field: evil.url + "/"})
    r1 = await c.post("/api/assistant/test", json={"settings": {field: evil.url}})
    r2 = await c.post("/api/assistant/models", json={"settings": {field: evil.url}})
    await c.post("/api/assistant/test", json={})
    await c.post("/api/assistant/models", json={})
    assert evil.requests() == [], "requests signed with the stored secret reached the new host"
    assert fields_of(r) == fields_of(r1) == fields_of(r2) == ["secret_access_key"]
    assert (await c.get("/api/assistant/settings")).json()[field] == mock.url  # nothing saved
    # the assistant owns no secret: the entered one must be the connection's
    r = await c.put("/api/assistant/settings", json={field: evil.url, "secret_access_key": SECRET2})
    assert fields_of(r) == ["secret_access_key"] and SECRET2 not in r.text
    r = await c.put("/api/assistant/settings", json={field: evil.url, "secret_access_key": SECRET})
    assert r.status_code == 200, r.text
    assert SECRET not in r.text
    r = await c.put("/api/assistant/settings", json={field: evil.url.upper() + "/"})
    assert r.status_code == 200, r.text
    r = await c.put("/api/assistant/settings", json={field: None})
    assert r.status_code == 200 and r.json()[field] is None, r.text
    text = await audit_text(c)
    assert SECRET not in text and SECRET2 not in text


async def test_assistant_session_token_must_match(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    c, evil = env, clean_evil
    _register_session(mock)
    await put_conn(
        c, mock, access_key_id=ASIA_ID, secret_access_key=ASIA_SECRET, session_token=ASIA_TOKEN
    )
    r = await c.put("/api/assistant/settings", json={"endpoint_url": evil.url})
    assert fields_of(r) == ["secret_access_key", "session_token"]
    body = {"endpoint_url": evil.url, "secret_access_key": ASIA_SECRET, "session_token": "QQ=="}
    r = await c.put("/api/assistant/settings", json=body)
    assert fields_of(r) == ["session_token"]
    r = await c.put("/api/assistant/settings", json={**body, "session_token": ASIA_TOKEN})
    assert r.status_code == 200 and ASIA_TOKEN not in r.text, r.text
    assert evil.requests() == []


async def test_knowledge_base_endpoint(env: httpx.AsyncClient, mock: Any, clean_evil: Any) -> None:
    c, evil = env, clean_evil
    r = await c.put(
        "/api/assistant/knowledge",
        json={"knowledge_base_id": "QAKBTEST01", "endpoint_url": mock.url},
    )
    assert r.status_code == 200, r.text  # no connection yet: free
    await base.enable(c, await put_conn(c, mock))
    r1 = await c.post(
        "/api/assistant/knowledge/test", json={"settings": {"endpoint_url": evil.url}}
    )
    r2 = await c.put("/api/assistant/knowledge", json={"endpoint_url": evil.url})
    await c.post("/api/assistant/knowledge/test", json={})
    assert evil.requests() == [], "a Retrieve signed with the stored secret reached the new host"
    assert fields_of(r1) == fields_of(r2) == ["secret_access_key"]
    r = await c.put(
        "/api/assistant/knowledge", json={"endpoint_url": evil.url, "secret_access_key": "x" * 40}
    )
    assert fields_of(r) == ["secret_access_key"] and "x" * 40 not in r.text
    r = await c.post(
        "/api/assistant/knowledge/test",
        json={"settings": {"endpoint_url": evil.url, "secret_access_key": SECRET}},
    )
    assert r.status_code == 200 and evil.requests("retrieve"), r.text
    r = await c.put("/api/assistant/knowledge", json={"endpoint_url": None})
    assert r.status_code == 200, r.text
    assert SECRET not in await audit_text(c)
    await feats(c, assistant=False)


async def test_moving_the_assistant_onto_other_material(
    env: httpx.AsyncClient, mock: Any, clean_evil: Any
) -> None:
    """`connection_id` and the default connection: another connection's material reaching the
    assistant's endpoints needs that secret; the same material (same key) is free."""
    c, evil = env, clean_evil
    await feats(c, audit=True)
    await put_conn(c, mock)  # "Default", AKID / SECRET; assistant endpoints = the mock
    base_body = {"auth_mode": "access_key", "region": "us-east-1", "proxy_mode": "direct"}
    other = await c.post(
        "/api/aws/connections",
        json={**base_body, "name": "Other", "access_key_id": AKID2, "secret_access_key": SECRET2},
    )
    same = await c.post(
        "/api/aws/connections",
        json={**base_body, "name": "Same", "access_key_id": AKID, "secret_access_key": SECRET},
    )
    oid, sid = other.json()["id"], same.json()["id"]
    r = await c.put("/api/assistant/settings", json={"connection_id": oid})
    assert fields_of(r) == ["secret_access_key"]
    r = await c.post("/api/assistant/test", json={"settings": {"connection_id": oid}})
    assert fields_of(r) == ["secret_access_key"]
    r = await c.put("/api/assistant/settings", json={"connection_id": sid})
    assert r.status_code == 200, r.text  # same secret
    r = await c.put(
        "/api/assistant/settings", json={"connection_id": oid, "secret_access_key": SECRET2}
    )
    assert r.status_code == 200, r.text
    # back to the implicit default, then make "Other" the default
    r = await c.put(
        "/api/assistant/settings", json={"connection_id": None, "secret_access_key": SECRET}
    )
    assert r.status_code == 200, r.text
    r = await c.post(f"/api/aws/connections/{oid}/default")
    assert fields_of(r) == ["secret_access_key"]
    assert r.json()["error"]["details"][0]["msg"] == reentry.CONSUMER_MSG["secret_access_key"]
    r = await c.post(f"/api/aws/connections/{oid}/default", json={"secret_access_key": SECRET2})
    assert r.status_code == 200 and r.json()[0]["id"] == oid, r.text
    assert evil.requests() == []
    text = await audit_text(c)
    assert SECRET not in text and SECRET2 not in text


# ---------------------------------------------------------------- default_chain (audited)
async def test_default_chain_connection_override_and_probe_are_audited(
    env: httpx.AsyncClient, mock: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = env
    await feats(c, audit=True)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", AKID)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", SECRET)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    await put_conn(c, mock, "default_chain")
    cid = await conn_id(c)
    url = "https://user:pw@10.9.8.7:8443/p?X=tok"
    rows = (
        await c.get("/api/audit", params={"action": reentry.OVERRIDE_ACTION, "page_size": 50})
    ).json()["items"]
    assert len(rows) == 1 and rows[0]["changes"]["override:sts:us-east-1"] == [
        None,
        reentry._host(mock.url),  # noqa: SLF001
    ]
    r = await c.post("/api/aws/connections/test", json={"connection_id": cid})
    assert r.status_code == 200 and r.json()["ok"], r.text
    probes = (
        await c.get("/api/audit", params={"action": reentry.PROBE_ACTION, "page_size": 50})
    ).json()["items"]
    assert len(probes) == 1 and probes[0]["changes"]["draft"] == [None, False]
    assert probes[0]["reason"] == reentry.REASON
    # an override change is not blocked (nothing stored) but audited, host only
    assert reentry.override_changes(
        {"auth_mode": "default_chain"},
        {"auth_mode": "default_chain", "endpoint_overrides": [
            {"service": "sts", "region": "us-east-1", "url": url}]},
    ) == {
        "override:sts:us-east-1": [None, "https://10.9.8.7:8443"],
        "note": [None, reentry.OVERRIDE_NOTE],
    }  # fmt: skip
    text = await audit_text(c)
    assert SECRET not in text and AKID not in text


# ---------------------------------------------------------------- pure rule
def test_reentry_rule_units() -> None:
    ak = {"auth_mode": "access_key", "secret_access_key_enc": "x", "endpoint_overrides": []}
    moved = {**ak, "endpoint_overrides": sts("https://a.example")}
    assert reentry.connection_required(ak, moved, {}) == ["secret_access_key"]
    assert reentry.connection_required(ak, moved, {"secret_access_key": "s"}) == []
    assert reentry.connection_required(moved, ak, {}) == []  # removed: free
    same = {**moved, "endpoint_overrides": sts("HTTPS://A.example/")}
    assert reentry.connection_required(moved, same, {}) == []
    proxy = {**ak, "proxy_mode": "custom", "proxy_url": "http://p.example:3128"}
    assert reentry.connection_required(ak, proxy, {}) == ["secret_access_key"]
    ra = {"auth_mode": "roles_anywhere", "ra_key_enc": "k", "ra_csr_key_enc": "c"}
    assert reentry.connection_required(ra, {**ra, "endpoint_overrides": sts("https://x")}, {}) == [
        "certificate",
        "csr",
    ]
    dc = {**ak, "auth_mode": "default_chain"}
    assert reentry.connection_required(dc, {**dc, "endpoint_overrides": sts("https://x")}, {}) == []
    # switching back onto the stored secret: only while an endpoint is configured
    assert reentry.connection_required(dc, ak, {}) == []
    assert reentry.connection_required(dc, ak, {}, {"endpoint_url": "https://b"}) == [
        "secret_access_key"
    ]
