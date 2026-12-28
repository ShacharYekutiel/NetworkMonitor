"""1.10.0 real-AWS test: EC2 answers `DescribeFlowLogs` gzip-compressed, because httpx asks
for gzip by default.

The flow-log caller read the RAW body, so the XML parser got gzip bytes: discovery failed with
502 "malformed XML". The simulators never compressed. (Header names are spelled out below the
first two lines on purpose: see test_source_encoding_lines.)"""

from __future__ import annotations

import gzip
import zlib
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from netmon.aws.errors import AssistantError
from netmon.aws.flowlogs.client import AwsCaller, map_ec2, map_s3
from netmon.aws.flowlogs.ec2api import Ec2Api

# a real EC2 DescribeFlowLogs answer (shape as AWS sends it, ids made up)
EC2_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<DescribeFlowLogsResponse xmlns="http://ec2.amazonaws.com/doc/2016-11-15/">
    <requestId>2b5e1d1a-0000-4000-8000-000000000000</requestId>
    <flowLogSet>
        <item>
            <creationTime>2026-12-20T10:00:00.000Z</creationTime>
            <deliverLogsStatus>SUCCESS</deliverLogsStatus>
            <flowLogId>fl-0123456789abcdef0</flowLogId>
            <flowLogStatus>ACTIVE</flowLogStatus>
            <resourceId>vpc-0a1b2c3d4e5f60718</resourceId>
            <trafficType>ALL</trafficType>
            <logDestinationType>s3</logDestinationType>
            <logDestination>arn:aws:s3:::example-flow-logs</logDestination>
            <logFormat>${version} ${account-id} ${interface-id} ${srcaddr} ${dstaddr}</logFormat>
            <tagSet/>
            <maxAggregationInterval>600</maxAggregationInterval>
            <destinationOptions>
                <fileFormat>plain-text</fileFormat>
                <hiveCompatiblePartitions>false</hiveCompatiblePartitions>
                <perHourPartition>false</perHourPartition>
            </destinationOptions>
        </item>
    </flowLogSet>
</DescribeFlowLogsResponse>"""


class _Creds:
    async def get(self) -> Any:
        return SimpleNamespace(
            access_key_id="AKIAEXAMPLE", secret_access_key="example-secret", session_token=None
        )


def _caller(body: bytes, encoding: str | None, *, cap: int = 16 * 1024 * 1024) -> AwsCaller:
    def handler(req: httpx.Request) -> httpx.Response:
        assert "gzip" in req.headers.get("accept-encoding", "")
        headers = {"Content-Type": "text/xml;charset=UTF-8"}
        if encoding:
            headers["Content-Encoding"] = encoding
        return httpx.Response(200, headers=headers, stream=httpx.ByteStream(body))

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AwsCaller(http, _Creds(), {}, max_page_bytes=cap)


def _deflate_raw(data: bytes) -> bytes:
    c = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return c.compress(data) + c.flush()


@pytest.mark.parametrize(
    ("body", "encoding"),
    [
        (gzip.compress(EC2_XML), "gzip"),
        (gzip.compress(EC2_XML), "x-gzip"),
        (zlib.compress(EC2_XML), "deflate"),
        (_deflate_raw(EC2_XML), "deflate"),
        (EC2_XML, None),
        (EC2_XML, "identity"),
    ],
)
async def test_describe_flow_logs_reads_a_compressed_answer(body: bytes, encoding: str) -> None:
    api = Ec2Api(_caller(body, encoding), region="eu-west-1")
    logs, truncated = await api.describe()
    assert truncated is False
    assert [(f.flow_log_id, f.resource_id, f.destination_type) for f in logs] == [
        ("fl-0123456789abcdef0", "vpc-0a1b2c3d4e5f60718", "s3")
    ]
    assert logs[0].max_aggregation_s == 600


async def test_the_cap_counts_decoded_bytes_a_decompression_bomb_is_refused() -> None:
    bomb = gzip.compress(b"<a>" + b" " * (8 * 1024 * 1024) + b"</a>")
    assert len(bomb) < 64 * 1024  # small on the wire
    caller = _caller(bomb, "gzip", cap=1024 * 1024)
    with pytest.raises(AssistantError) as ei:
        await caller.call(
            "POST",
            "https://ec2.eu-west-1.amazonaws.com/",
            service="ec2",
            region="eu-west-1",
            mapper=map_ec2,
        )
    assert ei.value.code == "aws_response_too_large"


async def test_the_cap_counts_received_bytes_too() -> None:
    caller = _caller(gzip.compress(EC2_XML), "gzip", cap=64)
    with pytest.raises(AssistantError) as ei:
        await caller.call(
            "POST",
            "https://ec2.eu-west-1.amazonaws.com/",
            service="ec2",
            region="eu-west-1",
            mapper=map_ec2,
        )
    assert ei.value.code == "aws_response_too_large"


async def test_a_broken_gzip_body_is_a_network_error_not_a_crash() -> None:
    caller = _caller(b"\x1f\x8b\x08\x00garbage", "gzip")
    with pytest.raises(AssistantError) as ei:
        await caller.call(
            "GET",
            "https://b.s3.eu-west-1.amazonaws.com/?list-type=2",
            service="s3",
            region="eu-west-1",
            mapper=map_s3,
        )
    assert ei.value.code == "aws_network"


async def test_a_compressed_error_answer_is_still_classified() -> None:
    err = (
        b"<Response><Errors><Error><Code>UnauthorizedOperation</Code>"
        b"<Message>no</Message></Error></Errors></Response>"
    )

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(gzip.compress(err))
        )

    caller = AwsCaller(httpx.AsyncClient(transport=httpx.MockTransport(handler)), _Creds(), {})
    with pytest.raises(AssistantError) as ei:
        await Ec2Api(caller, region="eu-west-1").describe()
    assert ei.value.code == "aws_ec2_access_denied"


async def test_the_s3_object_stream_stays_raw() -> None:
    """GetObject returns the stored .gz object itself; the reader gunzips it (unchanged)."""
    obj = gzip.compress(b"version account-id\n")
    caller = _caller(obj, None)
    resp = await caller.stream(
        "https://b.s3.eu-west-1.amazonaws.com/k.log.gz",
        region="eu-west-1",
        headers={},
        extensions={},
    )
    raw = b"".join([c async for c in resp.aiter_raw()])
    await resp.aclose()
    assert raw == obj
