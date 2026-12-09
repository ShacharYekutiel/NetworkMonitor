"""[1.10] The EC2 sender over a shared AWS connection (netmon.cloud.aws_send): SigV4 for `ec2`,
the region endpoint or the connection's override, one refresh on an expired token."""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import parse_qs

import httpx

from netmon.aws.credentials import Credentials
from netmon.cloud import aws_send, ec2api
from netmon.cloud import project as P

NS = 'xmlns="http://ec2.amazonaws.com/doc/2016-11-15/"'
OK = (
    f"<DescribeVpcsResponse {NS}><vpcSet><item><vpcId>vpc-1</vpcId></item></vpcSet>"
    "</DescribeVpcsResponse>"
)
EXPIRED = (
    "<Response><Errors><Error><Code>RequestExpired</Code><Message>m</Message></Error></Errors>"
    "</Response>"
)


class Prov:
    def __init__(self) -> None:
        self.calls: list[bool] = []

    async def get(self, force: bool = False) -> Credentials:
        self.calls.append(force)
        n = len(self.calls)
        return Credentials(f"AKIDEXAMPLE{n}", f"secret{n}", f"token{n}")


def _client(answers: list[tuple[int, str]], seen: list[httpx.Request]) -> httpx.AsyncClient:
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        status, body = answers.pop(0)
        return httpx.Response(status, content=body.encode())

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _now() -> datetime:
    return datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


async def test_signed_query_post_to_the_region_endpoint() -> None:
    seen: list[httpx.Request] = []
    prov = Prov()
    async with _client([(200, OK)], seen) as http:
        send = aws_send.make_send(
            prov, http, "eu-west-1", "https://ec2.eu-west-1.amazonaws.com", now=_now
        )
        res = await ec2api.describe_all(send, P.BY_TYPE["vpc"])
    assert [i["vpcId"] for i in res.items] == ["vpc-1"]
    (req,) = seen
    assert req.method == "POST" and str(req.url) == "https://ec2.eu-west-1.amazonaws.com/"
    form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
    assert form == {"Action": "DescribeVpcs", "Version": "2016-11-15", "MaxResults": "1000"}
    auth = req.headers["authorization"]
    assert auth.startswith(
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE1/20261209/eu-west-1/ec2/aws4_request"
    )
    assert (
        req.headers["x-amz-security-token"] == "token1"
        and req.headers["x-amz-date"] == "20261209T120000Z"
    )
    assert "secret1" not in str(req.headers) and prov.calls == [False]


async def test_expired_token_refreshes_once() -> None:
    seen: list[httpx.Request] = []
    prov = Prov()
    async with _client([(400, EXPIRED), (200, OK)], seen) as http:
        send = aws_send.make_send(
            prov, http, "eu-west-1", "https://ec2.eu-west-1.amazonaws.com", now=_now
        )
        status, _ = await send("DescribeVpcs", ec2api.params_for("DescribeVpcs"))
    assert status == 200 and prov.calls == [False, True]
    assert "AKIDEXAMPLE2" in seen[1].headers["authorization"]
    # a second expiry is returned as it is (no loop)
    seen.clear()
    prov = Prov()
    async with _client([(400, EXPIRED), (400, EXPIRED)], seen) as http:
        send = aws_send.make_send(
            prov, http, "eu-west-1", "https://ec2.eu-west-1.amazonaws.com", now=_now
        )
        status, _ = await send("DescribeVpcs", ec2api.params_for("DescribeVpcs"))
    assert status == 400 and prov.calls == [False, True] and len(seen) == 2


def test_endpoint_override() -> None:
    view = {
        "endpoint_overrides": [
            {"service": "ec2", "region": "eu-west-1", "url": "https://vpce-1.ec2.example.test/"}
        ]
    }
    assert aws_send.ec2_endpoint(view, "eu-west-1") == "https://vpce-1.ec2.example.test"
    assert aws_send.ec2_endpoint(view, "us-east-1") == "https://ec2.us-east-1.amazonaws.com"
