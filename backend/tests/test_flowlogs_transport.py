"""[1.10.0] part 2: the flow-log clients' exact operation allowlist (architecture § 15.2.4):
each allowed operation passes; every other S3 / logs / ec2 call is refused with
`aws_write_refused` and never sent."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from netmon.aws import sigv4
from netmon.aws import transport as tp


def _auth(service: str) -> str:
    return (
        f"AWS4-HMAC-SHA256 Credential=AKIAEXAMPLE/20261209/eu-west-1/{service}/aws4_request, "
        "SignedHeaders=host;x-amz-date, Signature=00"
    )


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    out: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        out.append(req)
        return httpx.Response(200, content=b"<ok/>")

    tp.set_transport_factory(lambda cfg: httpx.MockTransport(handler))
    yield out
    tp.set_transport_factory(None)


async def _send(
    method: str,
    url: str,
    service: str,
    *,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
    root: str | None = "/b",
) -> Any:
    client = tp.make_client({"proxy_mode": "direct"}, operations=tp.FLOWLOG_OPERATIONS)
    try:
        req = client.build_request(
            method,
            url,
            content=body or None,
            headers={"Authorization": _auth(service), **(headers or {})},
            extensions={tp.S3_ROOT_EXT: root} if root else {},
        )
        return await client.send(req)
    finally:
        await client.aclose()


ALLOWED = [
    ("GET", "http://127.0.0.1:9/b?list-type=2&prefix=AWSLogs%2F&delimiter=%2F", "s3", {}, b""),
    (
        "GET",
        "http://127.0.0.1:9/b?list-type=2&continuation-token=x&start-after=a&max-keys=5&encoding-type=url",
        "s3",
        {},
        b"",
    ),
    ("GET", "http://127.0.0.1:9/b/AWSLogs/123/x.log.gz", "s3", {"Range": "bytes=0-9"}, b""),
    (
        "POST",
        "http://127.0.0.1:9/",
        "logs",
        {
            "X-Amz-Target": "Logs_20140328.FilterLogEvents",
            "Content-Type": "application/x-amz-json-1.1",
        },
        b"{}",
    ),
    (
        "POST",
        "http://127.0.0.1:9/",
        "ec2",
        {"Content-Type": sigv4.FORM_CONTENT_TYPE},
        b"Action=DescribeFlowLogs&Version=2016-11-15",
    ),
    (
        "POST",
        "http://127.0.0.1:9/",
        "sts",
        {"Content-Type": sigv4.FORM_CONTENT_TYPE},
        b"Action=GetCallerIdentity&Version=2011-06-15",
    ),
    (
        "POST",
        "http://127.0.0.1:9/",
        "sts",
        {"Content-Type": sigv4.FORM_CONTENT_TYPE},
        b"Action=AssumeRole&Version=2011-06-15",
    ),
    (
        "POST",
        "http://127.0.0.1:9/sessions",
        "rolesanywhere",
        {"Content-Type": "application/json"},
        b"{}",
    ),
]
REFUSED = [
    ("GET", "http://127.0.0.1:9/b?acl", "s3", {}, b""),
    ("GET", "http://127.0.0.1:9/b?policy", "s3", {}, b""),
    ("GET", "http://127.0.0.1:9/b?versions", "s3", {}, b""),
    ("GET", "http://127.0.0.1:9/b", "s3", {}, b""),  # ListObjects v1
    ("GET", "http://127.0.0.1:9/b?list-type=2&fetch-owner=true", "s3", {}, b""),
    ("GET", "http://127.0.0.1:9/b/key?tagging", "s3", {}, b""),
    ("HEAD", "http://127.0.0.1:9/b/key", "s3", {}, b""),
    ("PUT", "http://127.0.0.1:9/b/key", "s3", {}, b"x"),
    ("DELETE", "http://127.0.0.1:9/b/key", "s3", {}, b""),
    ("POST", "http://127.0.0.1:9/b?delete", "s3", {}, b"x"),
    ("POST", "http://127.0.0.1:9/", "logs", {"X-Amz-Target": "Logs_20140328.GetLogEvents"}, b"{}"),
    (
        "POST",
        "http://127.0.0.1:9/",
        "logs",
        {"X-Amz-Target": "Logs_20140328.DescribeLogGroups"},
        b"{}",
    ),
    ("POST", "http://127.0.0.1:9/", "logs", {"X-Amz-Target": "Logs_20140328.PutLogEvents"}, b"{}"),
    (
        "POST",
        "http://127.0.0.1:9/",
        "ec2",
        {"Content-Type": sigv4.FORM_CONTENT_TYPE},
        b"Action=DescribeInstances&Version=2016-11-15",
    ),
    (
        "POST",
        "http://127.0.0.1:9/",
        "ec2",
        {"Content-Type": sigv4.FORM_CONTENT_TYPE},
        b"Action=CreateFlowLogs&Version=2016-11-15",
    ),
    (
        "POST",
        "http://127.0.0.1:9/",
        "ec2",
        {"Content-Type": sigv4.FORM_CONTENT_TYPE},
        b"Action=DeleteFlowLogs&Version=2016-11-15",
    ),
    (
        "POST",
        "http://127.0.0.1:9/",
        "monitoring",
        {"Content-Type": sigv4.FORM_CONTENT_TYPE},
        b"Action=ListMetrics",
    ),
]


@pytest.mark.parametrize(("method", "url", "service", "headers", "body"), ALLOWED)
async def test_allowed(
    sent: list[httpx.Request],
    method: str,
    url: str,
    service: str,
    headers: dict[str, str],
    body: bytes,
) -> None:
    r = await _send(method, url, service, body=body, headers=headers)
    assert r.status_code == 200 and len(sent) == 1


@pytest.mark.parametrize(("method", "url", "service", "headers", "body"), REFUSED)
async def test_refused_never_sent(
    sent: list[httpx.Request],
    method: str,
    url: str,
    service: str,
    headers: dict[str, str],
    body: bytes,
) -> None:
    with pytest.raises(tp.ReadOnlyViolation) as exc:
        await _send(method, url, service, body=body, headers=headers)
    assert exc.value.code == "aws_write_refused" and sent == []


async def test_s3_without_root_refused(sent: list[httpx.Request]) -> None:
    with pytest.raises(tp.ReadOnlyViolation):
        await _send("GET", "http://127.0.0.1:9/b/k", "s3", root=None)
    assert sent == []


async def test_assistant_clients_keep_the_class_rule(sent: list[httpx.Request]) -> None:
    client = tp.make_client({"proxy_mode": "direct"})  # no exact allowlist
    try:
        r = await client.post(
            "http://127.0.0.1:9/",
            content=b"{}",
            headers={
                "Authorization": _auth("logs"),
                "X-Amz-Target": "Logs_20140328.DescribeLogGroups",
            },
        )
        assert r.status_code == 200
    finally:
        await client.aclose()
