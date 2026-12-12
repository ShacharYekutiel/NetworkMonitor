"""[1.10.0] NetworkMonitor is read-only toward AWS: every AWS HTTP client refuses, before
sending, any request that is not on the read allowlist (`netmon.aws.transport.classify`)."""

from __future__ import annotations

import httpx
import pytest

from netmon.aws import errors, transport

FORM = {"content-type": "application/x-www-form-urlencoded; charset=utf-8"}


@pytest.mark.parametrize(
    ("method", "path", "headers", "body"),
    [
        ("POST", "/", FORM, b"Action=GetCallerIdentity&Version=2011-06-15"),
        ("POST", "/", FORM, b"Action=AssumeRole&RoleArn=x&ExternalId=y"),
        ("POST", "/", FORM, b"Action=DescribeVpcs&Version=2016-11-15"),
        ("POST", "/", {"x-amz-target": "Logs_20140328.FilterLogEvents"}, b"{}"),
        ("POST", "/", {"x-amz-target": "Logs_20140328.DescribeLogGroups"}, b"{}"),
        ("POST", "/", {"x-amz-target": "AmazonEC2.ListThings"}, b"{}"),
        ("GET", "/foundation-models", {}, b""),
        ("HEAD", "/bucket/key", {}, b""),
        ("POST", "/sessions", {"content-type": "application/json"}, b"{}"),
        ("POST", "/model/us.anthropic.x%3A0/converse-stream", {}, b"{}"),
        ("POST", "/model/m/converse", {}, b"{}"),
        ("POST", "/knowledgebases/QAKBTEST01/retrieve", {}, b"{}"),
    ],
)
def test_reads_are_allowed(method: str, path: str, headers: dict, body: bytes) -> None:
    assert transport.classify(method, path, httpx.Headers(headers), body) is None


@pytest.mark.parametrize(
    ("method", "path", "headers", "body"),
    [
        ("POST", "/", FORM, b"Action=CreateFlowLogs&Version=2016-11-15"),
        ("POST", "/", FORM, b"Action=TagSession"),
        ("POST", "/", FORM, b"Version=2011-06-15"),  # no action at all
        ("POST", "/", {"x-amz-target": "Logs_20140328.PutLogEvents"}, b"{}"),
        ("POST", "/", {"x-amz-target": "Logs_20140328.DeleteLogGroup"}, b"{}"),
        ("PUT", "/bucket/key", {}, b"data"),
        ("DELETE", "/bucket/key", {}, b""),
        ("POST", "/model/m/create-job", {}, b"{}"),
        ("POST", "/knowledgebases/QAKBTEST01/ingest", {}, b"{}"),
        ("PATCH", "/sessions", {}, b"{}"),
    ],
)
def test_writes_are_refused(method: str, path: str, headers: dict, body: bytes) -> None:
    assert transport.classify(method, path, httpx.Headers(headers), body)


async def test_the_client_refuses_before_sending() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, text="<ok/>")

    transport.set_transport_factory(lambda cfg: httpx.MockTransport(handler))
    try:
        async with transport.make_client({"proxy_mode": "direct"}) as http:
            ok = await http.post("http://127.0.0.1:9/", content=b"Action=GetCallerIdentity",
                                 headers=FORM)  # fmt: skip
            assert ok.status_code == 200
            with pytest.raises(transport.ReadOnlyViolation) as err:
                await http.post("http://127.0.0.1:9/", content=b"Action=CreateFlowLogs",
                                headers=FORM)  # fmt: skip
            with pytest.raises(transport.ReadOnlyViolation):
                await http.put("http://127.0.0.1:9/bucket/key", content=b"x")
    finally:
        transport.set_transport_factory(None)
    assert len(sent) == 1  # the refused requests never left
    mapped = errors.map_exception(err.value, host="127.0.0.1", via="direct")
    assert mapped.code == "aws_write_refused" and "read-only" in mapped.message
