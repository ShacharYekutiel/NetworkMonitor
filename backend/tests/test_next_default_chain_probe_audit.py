"""[1.9] Owner decision 6 extension: in `auth_mode = default_chain` the connection test
(`POST /api/assistant/test`), the model list (`POST /api/assistant/models`) and the Knowledge
Base test (`POST /api/assistant/knowledge/test`) send requests signed with the server's own AWS
credentials to the endpoint overrides they use, draft (unsaved) or saved. Each such request
writes one `assistant.endpoint_probe` audit row (hosts only, `scheme://host[:port]`), committed
before the probe so it is kept whatever the probe's outcome. No row in other auth modes or when
the operation uses no override."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from netmon.assistant import config as acfg
from tests import test_3b_conn_api as base
from tests.aws_helpers import split
from tests.conftest import requires_db
from tests.test_3b_conn_api import AKID, SECRET, conn, enable, feats, put_conn

mock = base.mock
env = base.env

pytestmark = requires_db
ACTION = "assistant.endpoint_probe"
DEAD = "http://127.0.0.1:9"  # nothing listens: the probe fails


def asst(mock: Any, mode: str = "default_chain", **kw: Any) -> dict[str, Any]:
    """[1.10.0] The assistant part of the 1.9-shaped `conn()` (the auth part lives on the AWS
    connection, `put_conn`)."""
    return split(conn(mock, mode, **kw))[1]


async def dc_connection(c: httpx.AsyncClient, mock: Any) -> None:
    """A `default_chain` AWS connection; the assistant saved without endpoint overrides."""
    await put_conn(c, mock, "default_chain", endpoint_url=None, control_endpoint_url=None)


@pytest.fixture
def host_creds(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host's own credentials (`default_chain`, environment source)."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", AKID)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", SECRET)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")


async def rows(c: httpx.AsyncClient) -> list[dict[str, Any]]:
    r = await c.get("/api/audit", params={"action": ACTION, "page_size": 100})
    assert r.status_code == 200, r.text
    return r.json()["items"]


def host_of(url: str) -> str:
    return acfg.endpoint_host(url) or ""


def assert_host_only(row: dict[str, Any]) -> None:
    text = str(row)
    assert SECRET not in text and AKID not in text
    for key in ("endpoint_url", "control_endpoint_url", "ra_endpoint_url", "kb.endpoint_url"):
        if key in row["changes"]:
            old, new = row["changes"][key]
            assert old is None
            rest = new.split("://", 1)[1]
            assert "/" not in rest and "?" not in rest and "#" not in rest and "@" not in rest


async def test_test_and_models_with_draft_override(
    env: httpx.AsyncClient, mock: Any, host_creds: None
) -> None:
    c = env
    await feats(c, audit=True)
    await dc_connection(c, mock)
    assert await rows(c) == []
    draft = asst(mock, endpoint_url=mock.url.upper() + "/")
    res = (await c.post("/api/assistant/test", json={"settings": draft})).json()
    assert res["ok"], res
    got = await rows(c)
    assert len(got) == 1, got
    row = got[0]
    assert row["entity_type"] == "assistant" and row["entity_name"] == "connection"
    assert row["reason"] == acfg.DEFAULT_CHAIN_OVERRIDE_REASON
    ch = row["changes"]
    assert ch["endpoint_url"] == [None, host_of(mock.url)]
    assert ch["operation"] == [None, "test"] and ch["draft"] == [None, True]
    assert "control_endpoint_url" not in ch  # the test does not call the control endpoint
    assert "default_chain" in ch["note"][1]
    assert_host_only(row)
    # models: the control endpoint override only
    r = await c.post("/api/assistant/models", json={"settings": draft})
    assert r.status_code == 200 and r.json()["error"] is None, r.text
    got = await rows(c)
    assert len(got) == 2, got
    ch = got[0]["changes"]
    assert ch["control_endpoint_url"] == [None, host_of(mock.url)]
    assert ch["operation"] == [None, "models"] and "endpoint_url" not in ch
    assert_host_only(got[0])
    # a saved override is audited too (draft false)
    r = await c.put("/api/assistant/settings", json={"control_endpoint_url": mock.url})
    assert r.status_code == 200, r.text
    r = await c.post("/api/assistant/models", json={})
    assert r.status_code == 200 and r.json()["error"] is None, r.text
    got = await rows(c)
    assert len(got) == 3, got
    assert got[0]["changes"]["draft"] == [None, False]


async def test_no_row_without_override_or_in_other_modes(
    env: httpx.AsyncClient, mock: Any, host_creds: None
) -> None:
    c = env
    await feats(c, audit=True)
    # default_chain without any override: the requests go to AWS itself
    await dc_connection(c, mock)
    plain = asst(mock, endpoint_url=None, control_endpoint_url=None)
    await c.post("/api/assistant/test", json={"settings": plain})
    await c.post("/api/assistant/models", json={"settings": plain})
    # an override the operation does not use (models never calls the runtime endpoint)
    rt_only = asst(mock, control_endpoint_url=None)
    await c.post("/api/assistant/models", json={"settings": rt_only})
    assert await rows(c) == []
    # access_key with draft overrides: stored-secret rule (re-entry), no probe row
    settings = await put_conn(c, mock)
    res = (await c.post("/api/assistant/test", json={"settings": settings})).json()
    assert res["ok"], res
    r = await c.post("/api/assistant/models", json={"settings": settings})
    assert r.status_code == 200 and r.json()["error"] is None, r.text
    assert await rows(c) == []


async def test_row_written_when_probe_fails(
    env: httpx.AsyncClient, mock: Any, host_creds: None
) -> None:
    c = env
    await feats(c, audit=True)
    await dc_connection(c, mock)
    res = (
        await c.post("/api/assistant/test", json={"settings": asst(mock, endpoint_url=DEAD)})
    ).json()
    assert not res["ok"] and res["error"]["code"] == "aws_network", res
    r = await c.post(
        "/api/assistant/models",
        json={"settings": asst(mock, control_endpoint_url=DEAD)},
    )
    assert r.status_code == 200 and r.json()["error"] is not None, r.text
    got = await rows(c)
    assert len(got) == 2, got
    assert got[1]["changes"]["endpoint_url"] == [None, "http://127.0.0.1:9"]
    assert got[1]["changes"]["operation"] == [None, "test"]
    assert got[0]["changes"]["control_endpoint_url"] == [None, "http://127.0.0.1:9"]
    assert got[0]["changes"]["operation"] == [None, "models"]


async def test_knowledge_test_with_draft_override(
    env: httpx.AsyncClient, mock: Any, host_creds: None
) -> None:
    c = env
    await enable(c, await put_conn(c, mock, "default_chain"))
    r = await c.put("/api/assistant/knowledge", json={"knowledge_base_id": "QAKBTEST01"})
    assert r.status_code == 200, r.text
    n = len(await rows(c))  # enable() ran the connection test with overrides
    res = (await c.post("/api/assistant/knowledge/test", json={})).json()
    assert len(await rows(c)) == n  # no KB override: the request goes to AWS (fails here)
    res = (
        await c.post("/api/assistant/knowledge/test", json={"settings": {"endpoint_url": mock.url}})
    ).json()
    assert res["ok"], res
    got = await rows(c)
    assert len(got) == n + 1, got
    row = got[0]
    assert row["entity_name"] == "knowledge_base"
    assert row["changes"]["kb.endpoint_url"] == [None, host_of(mock.url)]
    assert row["changes"]["operation"] == [None, "knowledge_test"]
    assert row["changes"]["draft"] == [None, True]
    assert_host_only(row)


def test_probe_changes_pure() -> None:
    dc = {"auth_mode": "default_chain"}
    url = "https://user:pw@h.example:8443/p?X-Amz-Security-Token=tok#f"  # never valid, but…
    out = acfg.default_chain_probe_changes({**dc, "endpoint_url": url}, "test", saved=dc)
    assert out is not None and out["endpoint_url"] == [None, "https://h.example:8443"]
    assert "tok" not in str(out) and "pw" not in str(out) and "/p" not in str(out)
    assert out["draft"] == [None, True]
    assert acfg.default_chain_probe_changes({**dc, "endpoint_url": url}, "models") is None
    assert acfg.default_chain_probe_changes(dc, "test") is None
    for mode in ("access_key", "roles_anywhere"):
        m = {"auth_mode": mode, "endpoint_url": url, "control_endpoint_url": url}
        assert acfg.default_chain_probe_changes(m, "test") is None
        assert acfg.default_chain_probe_changes(m, "models") is None
    kb = {"endpoint_url": "https://kb.example"}
    out = acfg.default_chain_probe_changes(dc, "knowledge_test", kb=kb, saved=dc, saved_kb=kb)
    assert out is not None and out["kb.endpoint_url"] == [None, "https://kb.example"]
    assert out["draft"] == [None, False]
