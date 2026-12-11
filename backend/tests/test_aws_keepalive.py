"""[1.10.0] A pooled keep-alive connection the server had already closed
(transport.send_retrying_stale): the inventory's EC2 sender (netmon.cloud.aws_send) and the STS
client send a read action once more on a new connection, re-signed; never a write, never after
the response started, at most once per call (next to the one credential refresh); the client's
read-only hooks see every send."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from netmon.aws import sts, transport
from netmon.aws.credentials import Credentials
from netmon.aws.errors import AssistantError
from netmon.cloud import aws_send, ec2api

NS = 'xmlns="http://ec2.amazonaws.com/doc/2016-11-15/"'
OK = f"<DescribeVpcsResponse {NS}><vpcSet/></DescribeVpcsResponse>"
EXPIRED = (
    "<Response><Errors><Error><Code>RequestExpired</Code><Message>m</Message></Error></Errors>"
    "</Response>"
)
IDENT = (
    '<GetCallerIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">'
    "<GetCallerIdentityResult><Arn>arn:aws:iam::123456789012:user/u</Arn>"
    "<UserId>AIDA</UserId><Account>123456789012</Account></GetCallerIdentityResult>"
    "</GetCallerIdentityResponse>"
)
EC2 = "https://ec2.eu-west-1.amazonaws.com"


def _stale() -> httpx.RemoteProtocolError:
    return httpx.RemoteProtocolError("Server disconnected without sending a response.")


class Prov:
    def __init__(self) -> None:
        self.calls: list[bool] = []

    async def get(self, force: bool = False) -> Credentials:
        self.calls.append(force)
        n = len(self.calls)
        return Credentials(f"AKIDEXAMPLE{n}", f"secret{n}", f"token{n}")


class Clock:
    """Each call one second later: a re-signed request has a new X-Amz-Date."""

    def __init__(self) -> None:
        self.t = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.t += timedelta(seconds=1)
        return self.t


def _client(script: list[object], seen: list[httpx.Request]) -> httpx.AsyncClient:
    """Each request takes the next script item: an exception is raised before any response,
    a (status, body) tuple is answered."""

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        item = script.pop(0)
        if isinstance(item, BaseException):
            raise item
        status, body = item  # type: ignore[misc]
        return httpx.Response(status, content=str(body).encode())

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def _vpcs(send) -> int:  # noqa: ANN001
    status, _ = await send("DescribeVpcs", ec2api.params_for("DescribeVpcs"))
    return status


@pytest.mark.parametrize("exc", [_stale(), httpx.ReadError("Connection reset by peer")])
async def test_ec2_read_retried_once_on_a_stale_connection(exc: Exception) -> None:
    seen: list[httpx.Request] = []
    prov, clock = Prov(), Clock()
    async with _client([exc, (200, OK)], seen) as http:
        assert await _vpcs(aws_send.make_send(prov, http, "eu-west-1", EC2, now=clock)) == 200
    assert len(seen) == 2
    # built again: a new date and signature, the credentials taken from the provider again
    assert seen[0].headers["x-amz-date"] != seen[1].headers["x-amz-date"]
    assert seen[0].headers["authorization"] != seen[1].headers["authorization"]
    assert prov.calls == [False, False]
    assert seen[0].content == seen[1].content


async def test_ec2_stale_twice_fails_after_one_retry() -> None:
    seen: list[httpx.Request] = []
    async with _client([_stale(), _stale(), (200, OK)], seen) as http:
        with pytest.raises(httpx.RemoteProtocolError):
            await _vpcs(aws_send.make_send(Prov(), http, "eu-west-1", EC2, now=Clock()))
    assert len(seen) == 2


async def test_ec2_one_network_retry_per_call_next_to_the_credential_refresh() -> None:
    # stale → (retry) expired → (refresh) stale: the network retry is used up → fails; 3 sends
    seen: list[httpx.Request] = []
    prov = Prov()
    async with _client([_stale(), (400, EXPIRED), _stale(), (200, OK)], seen) as http:
        with pytest.raises(httpx.RemoteProtocolError):
            await _vpcs(aws_send.make_send(prov, http, "eu-west-1", EC2, now=Clock()))
    assert len(seen) == 3 and prov.calls == [False, False, True]
    # expired → (refresh) stale → (retry) ok
    seen.clear()
    prov = Prov()
    async with _client([(400, EXPIRED), _stale(), (200, OK)], seen) as http:
        assert await _vpcs(aws_send.make_send(prov, http, "eu-west-1", EC2, now=Clock())) == 200
    assert len(seen) == 3 and prov.calls == [False, True, True]


async def test_a_write_action_is_never_retried() -> None:
    seen: list[httpx.Request] = []
    async with _client([_stale(), (200, OK)], seen) as http:
        send = aws_send.make_send(Prov(), http, "eu-west-1", EC2, now=Clock())
        with pytest.raises(httpx.RemoteProtocolError):
            await send("RunInstances", {"Action": "RunInstances", "Version": "2016-11-15"})
    assert len(seen) == 1


class _BrokenBody(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"<DescribeVpcsResponse"
        raise httpx.ReadError("Connection reset by peer")


async def test_a_failure_after_the_response_started_is_not_retried() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, stream=_BrokenBody())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(httpx.ReadError):
            await _vpcs(aws_send.make_send(Prov(), http, "eu-west-1", EC2, now=Clock()))
    assert len(seen) == 1


async def test_sts_read_retried_once_and_mapped_when_stale_twice() -> None:
    seen: list[httpx.Request] = []
    creds = Credentials("AKIDEXAMPLE", "secret", None)
    async with _client([_stale(), (200, IDENT)], seen) as http:
        c = sts.StsClient(http, "eu-west-1", "https://sts.eu-west-1.amazonaws.com", now=Clock())
        ident = await c.get_caller_identity(creds)
    assert ident["account"] == "123456789012" and len(seen) == 2
    assert seen[0].headers["x-amz-date"] != seen[1].headers["x-amz-date"]
    seen.clear()
    async with _client([_stale(), _stale()], seen) as http:
        c = sts.StsClient(http, "eu-west-1", "https://sts.eu-west-1.amazonaws.com", now=Clock())
        with pytest.raises(AssistantError) as ei:
            await c.get_caller_identity(creds)
    assert ei.value.code == "aws_network" and len(seen) == 2


async def test_make_client_hooks_see_every_send_and_a_write_is_refused_unsent() -> None:
    seen: list[httpx.Request] = []
    script: list[object] = [_stale(), (200, OK)]

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        item = script.pop(0)
        if isinstance(item, BaseException):
            raise item
        status, body = item  # type: ignore[misc]
        return httpx.Response(status, content=str(body).encode())

    transport.set_transport_factory(lambda _cfg: httpx.MockTransport(handler))
    try:
        async with transport.make_client({"region": "eu-west-1"}) as http:
            assert (
                await _vpcs(aws_send.make_send(Prov(), http, "eu-west-1", EC2, now=Clock())) == 200
            )
            assert len(seen) == 2
            send = aws_send.make_send(Prov(), http, "eu-west-1", EC2, now=Clock())
            with pytest.raises(transport.ReadOnlyViolation):
                await send("TerminateInstances", {"Action": "TerminateInstances"})
    finally:
        transport.set_transport_factory(None)
    assert len(seen) == 2  # the write never reached the transport, and was not retried


async def test_helper_allow_retry_false_sends_once() -> None:
    seen: list[httpx.Request] = []
    async with _client([_stale(), (200, OK)], seen) as http:

        async def build() -> httpx.Request:
            return http.build_request("POST", EC2 + "/", content=b"Action=DescribeVpcs")

        with pytest.raises(httpx.RemoteProtocolError):
            await transport.send_retrying_stale(http, build, allow_retry=False)
    assert len(seen) == 1
