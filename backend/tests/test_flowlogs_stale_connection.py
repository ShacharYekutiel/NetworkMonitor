"""A pooled keep-alive connection closed by the server at the moment it is reused: the flow-log
caller retries the request once on a new connection (QA hunt 2026-12-11: a 5 s idle close met
httpx's 5 s keep-alive expiry; the poll ended as `aws_network` without reaching the server)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from netmon.aws.errors import AssistantError
from netmon.aws.flowlogs.client import AwsCaller, map_s3

URL = "https://bucket-a.s3.eu-west-1.amazonaws.com/?list-type=2"


class _Creds:
    async def get(self) -> Any:
        return SimpleNamespace(
            access_key_id="AKIAEXAMPLE", secret_access_key="example-secret", session_token=None
        )


def _caller(fail: list[BaseException]) -> tuple[AwsCaller, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        if fail:
            raise fail.pop(0)
        return httpx.Response(200, stream=httpx.ByteStream(b"<ListBucketResult/>"))

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AwsCaller(http, _Creds(), {}), seen


@pytest.mark.parametrize(
    "exc",
    [
        httpx.RemoteProtocolError("Server disconnected without sending a response."),
        httpx.ReadError("connection reset"),
    ],
)
async def test_a_stale_connection_is_retried_once(exc: BaseException) -> None:
    caller, seen = _caller([exc])
    resp, data = await caller.call("GET", URL, service="s3", region="eu-west-1", mapper=map_s3)
    assert resp.status_code == 200 and data == b"<ListBucketResult/>"
    assert len(seen) == 2 and caller.stale_retries == 1
    assert str(seen[0].url) == URL and str(seen[1].url) == URL


async def test_the_streamed_get_is_retried_once_too() -> None:
    caller, seen = _caller([httpx.RemoteProtocolError("Server disconnected")])
    resp = await caller.stream(URL, region="eu-west-1", headers={}, extensions={})
    await resp.aclose()
    assert resp.status_code == 200 and len(seen) == 2 and caller.stale_retries == 1


async def test_a_second_failure_is_the_callers_network_error() -> None:
    caller, seen = _caller(
        [httpx.RemoteProtocolError("Server disconnected"), httpx.RemoteProtocolError("again")]
    )
    with pytest.raises(AssistantError) as ei:
        await caller.call("GET", URL, service="s3", region="eu-west-1", mapper=map_s3)
    assert ei.value.code == "aws_network" and len(seen) == 2 and caller.stale_retries == 1


async def test_other_errors_are_not_retried() -> None:
    caller, seen = _caller([httpx.ConnectError("refused")])
    with pytest.raises(AssistantError) as ei:
        await caller.call("GET", URL, service="s3", region="eu-west-1", mapper=map_s3)
    assert ei.value.code == "aws_network" and len(seen) == 1 and caller.stale_retries == 0
