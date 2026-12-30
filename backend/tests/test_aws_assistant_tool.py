"""[1.10.0] The assistant's read-only AWS tool `list_cloud_connections`
(netmon.assistant.tools_aws):
admins only, an explicit projection without any secret, key, certificate body, ExternalId or
full URL, and gated on the assistant feature."""

from __future__ import annotations

import json
from typing import Any

from netmon.assistant import redact, tools
from tests.aws_helpers import store_connection
from tests.conftest import requires_db
from tests.test_3b_tools import ALL_ON, call, gate

pytestmark = requires_db
SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
TOKEN = "FwoGZXIvYXdzEXAMPLETOKENFwoGZXIvYXdzEXAMPLETOKEN"


async def test_list_cloud_connections(rt: Any, clean: Any) -> None:
    await store_connection(
        rt,
        {
            "auth_mode": "access_key",
            "region": "eu-west-1",
            "access_key_id": "AKIAEXAMPLE000000001",
            "secret_access_key": SECRET,
            "session_token": TOKEN,
            "endpoint_overrides": [
                {"service": "sts", "region": "eu-west-1",
                 "url": "https://vpce-0a1.sts.eu-west-1.vpce.amazonaws.com/x?y=1"}
            ],
        },
        name="Network account",
    )  # fmt: skip
    res = await call(rt, "list_cloud_connections", {})
    assert res.ok, res.envelope
    item = res.envelope["data"]["items"][0]
    assert item["name"] == "Network account" and item["is_default"] is True
    assert item["auth_mode"] == "access_key" and item["region"] == "eu-west-1"
    assert item["endpoint_overrides"] == [
        {"service": "sts", "region": "eu-west-1",
         "host": "https://vpce-0a1.sts.eu-west-1.vpce.amazonaws.com"}
    ]  # fmt: skip
    blob = json.dumps(res.envelope)
    for s in (SECRET, TOKEN, "AKIAEXAMPLE000000001", "_enc", "?y=1"):
        assert s not in blob, s
    # not an administrator: refused, nothing read
    viewer = await tools.run_tool(
        rt, name="list_cloud_connections", raw_args={}, offered=list(tools.ORDER), user_id=2,
        username="v", role="viewer", gate=gate(**ALL_ON), policy=redact.Policy.make(),
        now=rt.clock.now(), timezone="UTC", kb_sources={},
    )  # fmt: skip
    assert viewer.error == "feature_disabled"
    # the assistant OFF: not offered
    off = await call(rt, "list_cloud_connections", {}, g=gate(**{**ALL_ON, "assistant": False}))
    assert off.error == "feature_disabled"
