"""[1.9] Owner decision 6: in `auth_mode = default_chain` the server's own AWS credentials
(environment / container credentials / EC2 IMDSv2) sign the requests sent to the endpoint
overrides and nothing is stored, so an override change needs no re-entry. It is not blocked,
but every save that adds, changes or removes an override while the resulting mode is
`default_chain` (or switches INTO it with overrides configured) writes one
`assistant.endpoint_override_change` audit row: which keys changed, old -> new host
(`scheme://host[:port]` only) and an explanation; never a full URL, credential or key."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from netmon.assistant import config as acfg
from tests import test_3b_conn_api as base
from tests.conftest import requires_db
from tests.test_3b_conn_api import SECRET, conn_id, feats, put_conn

mock = base.mock
env = base.env

pytestmark = requires_db
ACTION = "assistant.endpoint_override_change"
CONN_ACTION = "aws_connection.endpoint_override_change"  # [1.10.0] the connection level
EVIL = "https://10.9.8.7:8443"  # private IPs: the SSRF guard resolves hostnames


async def rows(c: httpx.AsyncClient, action: str = ACTION) -> list[dict[str, Any]]:
    r = await c.get("/api/audit", params={"action": action, "page_size": 100})
    assert r.status_code == 200, r.text
    return r.json()["items"]


def host_of(mock: Any) -> str:
    return acfg.endpoint_host(mock.url) or ""


async def test_default_chain_override_change_is_audited(env: httpx.AsyncClient, mock: Any) -> None:
    c = env
    await feats(c, audit=True)
    await put_conn(c, mock, "default_chain", endpoint_url=None, control_endpoint_url=None)
    assert await rows(c) == []  # no override yet
    # add an override (with a trailing slash and upper case: hosts are normalised)
    r = await c.put("/api/assistant/settings", json={"endpoint_url": EVIL.upper() + "/"})
    assert r.status_code == 200, r.text  # no block, no re-entry
    got = await rows(c)
    assert len(got) == 1, got
    row = got[0]
    assert row["entity_type"] == "assistant" and row["entity_name"] == "connection"
    assert row["reason"] == acfg.DEFAULT_CHAIN_OVERRIDE_REASON
    ch = row["changes"]
    assert ch["endpoint_url"] == [None, EVIL]
    assert "control_endpoint_url" not in ch and "auth_mode" not in ch
    assert "default_chain" in ch["note"][1] and "credentials" in ch["note"][1]
    # change it, add another one, then remove both
    r = await c.put(
        "/api/assistant/settings",
        json={"endpoint_url": "https://10.1.1.1", "control_endpoint_url": mock.url},
    )
    assert r.status_code == 200, r.text
    r = await c.put(
        "/api/assistant/settings", json={"endpoint_url": None, "control_endpoint_url": None}
    )
    assert r.status_code == 200, r.text
    got = await rows(c)  # newest first
    assert len(got) == 3, got
    assert got[1]["changes"]["endpoint_url"] == [EVIL, "https://10.1.1.1"]
    assert got[1]["changes"]["control_endpoint_url"] == [None, host_of(mock)]
    assert got[0]["changes"]["endpoint_url"] == ["https://10.1.1.1", None]
    assert got[0]["changes"]["control_endpoint_url"] == [host_of(mock), None]


async def test_no_row_on_unrelated_or_same_saves(env: httpx.AsyncClient, mock: Any) -> None:
    c = env
    await feats(c, audit=True)
    await put_conn(c, mock, "default_chain", endpoint_url=EVIL, control_endpoint_url=None)
    n = len(await rows(c))
    assert n == 1  # the first save added the override
    for change in (
        {"prompt_caching": False},
        {"region": "us-west-2"},
        {"endpoint_url": EVIL.upper() + "/"},  # the same URL (case, slash)
        {"chat_models": [{"id": "us.anthropic.claude-haiku", "label": None}]},
    ):
        r = await c.put("/api/assistant/settings", json=change)
        assert r.status_code == 200, (change, r.text)
    assert len(await rows(c)) == n
    # other modes keep their behaviour: no row (access_key re-entry rule unchanged)
    # [1.10.0] the auth mode is the AWS connection's: switched there, the secret entered
    r = await c.patch(
        f"/api/cloud/connections/{await conn_id(c)}",
        json={"auth_mode": "access_key", "access_key_id": base.AKID, "secret_access_key": SECRET},
    )
    assert r.status_code == 200, r.text
    r = await c.put("/api/assistant/settings", json={"endpoint_url": "https://10.3.3.3"})
    assert r.status_code == 422 and r.json()["error"]["code"] == acfg.REENTRY_CODE
    r = await c.put(
        "/api/assistant/settings",
        json={"endpoint_url": "https://10.3.3.3", "secret_access_key": SECRET},
    )
    assert r.status_code == 200, r.text
    assert len(await rows(c)) == n


async def test_switch_into_default_chain_with_overrides(env: httpx.AsyncClient, mock: Any) -> None:
    c = env
    await feats(c, audit=True)
    await put_conn(c, mock, endpoint_url=EVIL + "/", control_endpoint_url=None)
    r = await c.put(
        "/api/assistant/knowledge",
        json={"endpoint_url": "https://10.2.2.2", "secret_access_key": SECRET},
    )
    assert r.status_code == 200, r.text
    assert await rows(c) == []  # access_key: the re-entry rule covers it
    # [1.10.0] the switch happens on the AWS connection: audited there, with the endpoints of
    # the assistant (its consumer) that now receive the host's credentials
    r = await c.patch(
        f"/api/cloud/connections/{await conn_id(c)}", json={"auth_mode": "default_chain"}
    )
    assert r.status_code == 200, r.text
    assert await rows(c) == []
    got = await rows(c, CONN_ACTION)
    assert len(got) == 1, got
    assert got[0]["entity_type"] == "aws_connection"
    ch = got[0]["changes"]
    assert ch["auth_mode"] == ["access_key", "default_chain"]
    assert ch["endpoint_url"] == [EVIL, EVIL]  # unchanged, but now gets the host's credentials
    assert ch["kb.endpoint_url"] == ["https://10.2.2.2", "https://10.2.2.2"]
    assert SECRET not in str(got) and base.AKID not in str(got)
    # Knowledge Base override changed while the connection is in default_chain
    r = await c.put("/api/assistant/knowledge", json={"endpoint_url": "https://10.2.2.3:444"})
    assert r.status_code == 200, r.text
    got = await rows(c)
    assert len(got) == 1, got
    assert got[0]["entity_name"] == "knowledge_base"
    assert got[0]["changes"]["kb.endpoint_url"] == ["https://10.2.2.2", "https://10.2.2.3:444"]
    assert set(got[0]["changes"]) == {"kb.endpoint_url", "note"}
    # unrelated KB save: no row
    r = await c.put("/api/assistant/knowledge", json={"description": "docs"})
    assert r.status_code == 200, r.text
    assert len(await rows(c)) == 1


async def test_switch_into_default_chain_without_overrides(
    env: httpx.AsyncClient, mock: Any
) -> None:
    c = env
    await feats(c, audit=True)
    await put_conn(c, mock, endpoint_url=None, control_endpoint_url=None)
    r = await c.patch(
        f"/api/cloud/connections/{await conn_id(c)}", json={"auth_mode": "default_chain"}
    )
    assert r.status_code == 200, r.text
    assert await rows(c) == []
    # the connection's own STS override (put_conn) is audited at the connection level only
    got = await rows(c, CONN_ACTION)
    assert [set(r["changes"]) for r in got] == [{"auth_mode", "override:sts:us-east-1", "note"}]


def test_override_changes_pure() -> None:
    dc = {"auth_mode": "default_chain"}
    ak = {"auth_mode": "access_key", "secret_access_key_enc": "x"}
    url = "https://user:pw@h.example:8443/p?X-Amz-Security-Token=tok#f"  # never stored, but…
    out = acfg.default_chain_override_changes(dc, {**dc, "endpoint_url": url})
    assert out is not None and out["endpoint_url"] == [None, "https://h.example:8443"]
    assert "tok" not in str(out) and "pw" not in str(out) and "/p" not in str(out)
    assert acfg.endpoint_host("https://[FD00::1]:443/") == "https://[fd00::1]:443"
    # resulting mode not default_chain: none (switching OUT included)
    assert acfg.default_chain_override_changes(ak, {**ak, "endpoint_url": url}) is None
    assert (
        acfg.default_chain_override_changes(
            {**dc, "endpoint_url": url}, {**ak, "endpoint_url": "https://x.example"}
        )
        is None
    )
    # removed while default_chain; switching in while also removing the last one
    out = acfg.default_chain_override_changes({**dc, "ra_endpoint_url": url}, dc)
    assert out is not None and out["ra_endpoint_url"] == ["https://h.example:8443", None]
    out = acfg.default_chain_override_changes({**ak, "endpoint_url": url}, dc)
    assert out is not None and out["auth_mode"] == ["access_key", "default_chain"]
    assert out["endpoint_url"] == ["https://h.example:8443", None]
    # nothing changed
    assert acfg.default_chain_override_changes(dc, dc) is None
    same = {**dc, "endpoint_url": "https://a.example"}
    assert (
        acfg.default_chain_override_changes(same, {**same, "endpoint_url": "HTTPS://A.example/"})
        is None
    )
    # KB only
    out = acfg.default_chain_override_changes(
        dc, dc, kb_before={}, kb_after={"endpoint_url": "https://kb.example"}
    )
    assert out is not None and set(out) == {"kb.endpoint_url", "note"}
    assert (
        acfg.default_chain_override_changes(dc, dc, kb_before={"endpoint_url": "https://k.x"})
        is None
    )


@pytest.mark.parametrize("mode", ["access_key", "roles_anywhere"])
def test_other_modes_never_audited_here(mode: str) -> None:
    m = {"auth_mode": mode}
    assert (
        acfg.default_chain_override_changes(m, {**m, "endpoint_url": "https://a.example"}) is None
    )
