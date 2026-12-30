"""[1.10.0] owner's first real-AWS run (Docker on Windows behind a TLS-inspecting proxy): the
flow-log source Test showed "Cannot reach AWS. — ListObjectsV2 <bucket>/AWSLogs/ was refused"
(reads like an IAM denial) and "warning: DescribeFlowLogs failed (aws_network)" while the STS step
of the same run named the cause (CERTIFICATE_VERIFY_FAILED).

Every network class (TLS not trusted, proxy refused, DNS, connection refused, timeout) on the
`describe_flow_logs`, `list` (S3) and `filter` (CloudWatch Logs) steps now keeps its cause in the
step detail and carries the connection Test's hints (`errors.network_hints`: `tls_corporate_ca` /
`dns_resolve` / `network_timeout`, then `vpc_endpoint_or_proxy` for the service's host) — never a
secret, a signed URL or a query string. Real paths: an HTTPS stub with an untrusted certificate
(the test PKI) and a proxy that refuses CONNECT; the other classes through an injected transport
that raises the exact httpx exception for one service only."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.aws import errors as awserr
from netmon.aws import transport as tp
from netmon.aws.flowlogs import testsrc
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import (
    AKID,
    CWL_SOURCE,
    REGION,
    S3_SOURCE,
    SECRET,
    feats,
    group,
)

pytestmark = requires_db

TLS_TEXT = (
    "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer "
    "certificate (_ssl.c:1006)"
)
# (exception, cause, the cause-specific hint before `vpc_endpoint_or_proxy`, a marker of the cause)
CLASSES: dict[str, tuple[Any, str, str | None, str]] = {
    "tls": (lambda: httpx.ConnectError(TLS_TEXT), "tls_untrusted", "tls_corporate_ca",
            "CERTIFICATE_VERIFY_FAILED"),
    "proxy": (lambda: httpx.ProxyError("403 Forbidden"), "proxy", None, "proxy error: 403"),
    "dns": (
        lambda: httpx.ConnectError("could not resolve s3.example: [Errno -2] Name or service not "
                                   "known"),
        "dns", "dns_resolve", "Name or service not known",
    ),
    "refused": (lambda: httpx.ConnectError("[Errno 111] Connection refused"), "refused", None,
                "Connection refused"),
    "timeout": (lambda: httpx.ConnectTimeout("timed out"), "timeout", "network_timeout",
                "timed out"),
}  # fmt: skip
SERVICE_OF_STEP = {"describe_flow_logs": "ec2", "list": "s3", "filter": "logs"}


def _no_secret(res: dict[str, Any]) -> None:
    raw = json.dumps(res)
    for bad in (SECRET, "X-Amz-Signature", "X-Amz-Credential", "Signature=", "list-type=",
                "?prefix", "&prefix", "Authorization"):  # fmt: skip
        assert bad not in raw, bad
    assert AKID not in raw


def _step(res: dict[str, Any], name: str) -> dict[str, Any]:
    return next(s for s in res["steps"] if s["step"] == name)


class FailOne(httpx.AsyncBaseTransport):
    """Forwards to the stub, but raises `exc()` for requests signed for `service`."""

    def __init__(self, service: str, exc: Any) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.service = service
        self.exc = exc
        self.hits = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if tp._scope_service(request.headers) == self.service:
            self.hits += 1
            raise self.exc()
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


@pytest.fixture
def fail_one() -> Iterator[Any]:
    made: list[FailOne] = []

    def install(service: str, exc: Any) -> list[FailOne]:
        def factory(cfg: dict[str, Any]) -> FailOne:
            t = FailOne(service, exc)
            made.append(t)
            return t

        tp.set_transport_factory(factory)
        return made

    yield install
    tp.set_transport_factory(None)


async def _test(admin: httpx.AsyncClient, source: dict[str, Any]) -> dict[str, Any]:
    r = await admin.post("/api/cloud/test", json={"target": "traffic_source", "source": source})
    assert r.status_code == 200, r.text
    res = r.json()
    _no_secret(res)
    return res  # type: ignore[no-any-return]


def _check_network_step(st: dict[str, Any], cls: str, *, warning: bool) -> None:
    _, cause, first, marker = CLASSES[cls]
    codes = [h["code"] for h in st["hints"]]
    assert codes == ([first] if first else []) + ["vpc_endpoint_or_proxy"], (cls, st)
    vpc = st["hints"][-1]["values"]
    assert vpc["service"] == SERVICE_OF_STEP[st["step"]] and vpc["region"] == REGION
    assert vpc["host"] == "127.0.0.1"
    assert marker.lower() in st["detail"].lower(), st["detail"]
    assert "was refused" not in st["detail"]
    if warning:
        assert st["ok"] and st["error_code"] is None
        assert st["detail"].startswith("warning: DescribeFlowLogs failed (Cannot reach")
    else:
        assert not st["ok"] and st["error_code"] == "aws_network"


# ---------------------------------------------------------------- every class on every step
@pytest.mark.parametrize("cls", list(CLASSES))
async def test_s3_list_network_classes(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, fail_one: Any, cls: str
) -> None:
    await feats(admin, cloud_traffic=True)
    made = fail_one("s3", CLASSES[cls][0])
    res = await _test(admin, S3_SOURCE)
    assert any(t.hits for t in made)
    assert not res["ok"] and res["error"]["code"] == "aws_network"
    st = res["steps"][-1]
    assert st["step"] == "list"
    _check_network_step(st, cls, warning=False)
    assert st["detail"].startswith(f"ListObjectsV2 {S3_SOURCE['bucket']}/central/AWSLogs/: ")
    # the chain and DescribeFlowLogs went through (only S3 failed)
    assert _step(res, "identity")["ok"] and "sts_unreachable" not in res["warnings"]
    assert _step(res, "describe_flow_logs")["ok"]


@pytest.mark.parametrize("cls", list(CLASSES))
async def test_cwl_filter_network_classes(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, fail_one: Any, cls: str
) -> None:
    await feats(admin, cloud_traffic=True)
    group(fl_env["mock"])
    fail_one("logs", CLASSES[cls][0])
    res = await _test(admin, CWL_SOURCE)
    assert not res["ok"] and res["error"]["code"] == "aws_network"
    st = res["steps"][-1]
    assert st["step"] == "filter"
    _check_network_step(st, cls, warning=False)
    assert st["detail"].startswith("FilterLogEvents /aws/vpc/flowlogs: Cannot reach 127.0.0.1")


@pytest.mark.parametrize("cls", list(CLASSES))
async def test_describe_network_classes_warning(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, fail_one: Any, cls: str
) -> None:
    await feats(admin, cloud_traffic=True)
    fail_one("ec2", CLASSES[cls][0])
    res = await _test(admin, S3_SOURCE)
    st = _step(res, "describe_flow_logs")
    _check_network_step(st, cls, warning=True)
    assert "describe_error" in res["warnings"]
    # the run went on to the list step (an optional step never ends the run)
    assert _step(res, "list")


# ---------------------------------------------------------------- real paths
@pytest.fixture(scope="module")
def tls_mock(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    """The stub over HTTPS with the test PKI's server certificate (not trusted here)."""
    from mock_bedrock import MockBedrock  # tests/sim/bedrock (on sys.path through p4_aws)

    m = MockBedrock(https=True, pki_dir=str(tmp_path_factory.mktemp("fl-tls-pki")))
    m.start()
    yield m
    m.stop()


async def _connection(admin: httpx.AsyncClient, name: str, urls: dict[str, str],
                      **kw: Any) -> int:  # fmt: skip
    ov = [{"service": s, "region": "us-east-1", "url": urls[s]} for s in ("sts", "rolesanywhere")]
    ov += [{"service": s, "region": REGION, "url": urls[s]} for s in ("s3", "logs", "ec2")]
    r = await admin.post(
        "/api/cloud/connections",
        json={
            "name": name,
            "auth_mode": "access_key",
            "region": "us-east-1",
            "proxy_mode": "direct",
            "endpoint_overrides": ov,
            "access_key_id": AKID,
            "secret_access_key": SECRET,
            **kw,
        },
    )
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def test_real_untrusted_certificate(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, tls_mock: Any
) -> None:
    """The owner's case: STS answers (here: plain HTTP), S3 / EC2 / logs present a certificate of
    a CA the server does not trust."""
    await feats(admin, cloud_traffic=True)
    mock = fl_env["mock"]
    urls = {"sts": mock.url, "rolesanywhere": mock.url}
    urls |= {s: tls_mock.url for s in ("s3", "logs", "ec2")}
    cid = await _connection(admin, "Keys TLS", urls)
    res = await _test(admin, {**S3_SOURCE, "connection_id": cid})
    d = _step(res, "describe_flow_logs")
    assert d["ok"] and "describe_error" in res["warnings"]
    assert [h["code"] for h in d["hints"]] == ["tls_corporate_ca", "vpc_endpoint_or_proxy"]
    st = res["steps"][-1]
    assert st["step"] == "list" and st["error_code"] == "aws_network", st
    assert "certificate verify failed" in st["detail"].lower(), st["detail"]
    assert [h["code"] for h in st["hints"]] == ["tls_corporate_ca", "vpc_endpoint_or_proxy"]
    assert "deploy/certs" in st["hints"][0]["text"]
    assert st["hints"][0]["values"] == {"host": "127.0.0.1"}


class RefusingProxy:
    """An HTTP proxy that answers every CONNECT with 403 (a corporate allow-list refusal)."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.port = 0
        self.connects: list[str] = []
        ready = threading.Event()

        async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            head = await r.readuntil(b"\r\n\r\n")
            self.connects.append(head.split(b"\r\n", 1)[0].decode())
            w.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await w.drain()
            w.close()

        async def main() -> None:
            server = await asyncio.start_server(handle, "127.0.0.1", 0)
            self.port = server.sockets[0].getsockname()[1]
            ready.set()
            async with server:
                await server.serve_forever()

        self.thread = threading.Thread(target=self.loop.run_until_complete, args=(main(),))
        self.thread.daemon = True
        self.thread.start()
        ready.wait(5)


async def test_real_proxy_refuses_connect(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any, tls_mock: Any
) -> None:
    await feats(admin, cloud_traffic=True)
    proxy = RefusingProxy()
    urls = {s: tls_mock.url for s in ("sts", "rolesanywhere", "s3", "logs", "ec2")}
    cid = await _connection(
        admin, "Keys proxy", urls, proxy_mode="custom", proxy_url=f"http://127.0.0.1:{proxy.port}"
    )
    res = await _test(admin, {**S3_SOURCE, "connection_id": cid})
    assert proxy.connects and all(c.startswith("CONNECT ") for c in proxy.connects)
    # STS: the connection Test's warning with its cause; then the same cause on EC2 and S3
    assert "sts_unreachable" in res["warnings"]
    ident = _step(res, "identity")
    assert "proxy error" in ident["detail"]
    assert ident["hints"][-1]["code"] == "vpc_endpoint_or_proxy"
    d = _step(res, "describe_flow_logs")
    assert "proxy error: 403" in d["detail"]
    assert [h["code"] for h in d["hints"]] == ["vpc_endpoint_or_proxy"]
    st = res["steps"][-1]
    assert st["step"] == "list" and st["error_code"] == "aws_network"
    assert "proxy error: 403" in st["detail"] and "was refused" not in st["detail"]
    assert st["hints"][0]["values"]["service"] == "s3"


# ---------------------------------------------------------------- pure parts
@pytest.mark.parametrize(
    ("text", "cause"),
    [
        ("ConnectError: " + TLS_TEXT, "tls_untrusted"),
        ("ConnectError: certificate verify failed: self-signed certificate in certificate chain",
         "tls_untrusted"),
        ("ConnectError: A certificate chain processed, but terminated in a root certificate which "
         "is not trusted by the trust provider", "tls_untrusted"),
        ("proxy error: 407 Proxy Authentication Required", "proxy"),
        ("ConnectError: [Errno 11001] getaddrinfo failed", "dns"),
        ("ConnectError: [Errno -3] Temporary failure in name resolution", "dns"),
        ("ConnectError: could not resolve s3.il-central-1.amazonaws.com", "dns"),
        ("ConnectError: [WinError 10061] No connection could be made", "refused"),
        ("ConnectError: [Errno 111] Connection refused", "refused"),
        ("timed out", "timeout"),
        ("ConnectError: [SSL: WRONG_VERSION_NUMBER] wrong version number", "tls"),
        ("ConnectError", "connect"),
    ],
)  # fmt: skip
def test_network_cause(text: str, cause: str) -> None:
    assert awserr.network_cause(text) == cause


def test_map_exception_keeps_cause_without_urls() -> None:
    exc = httpx.ConnectError(
        "failed for https://b.s3.il-central-1.amazonaws.com/?list-type=2&prefix=AWSLogs%2F&"
        "X-Amz-Signature=abc123 " + TLS_TEXT
    )
    err = awserr.map_exception(exc, host="b.s3.il-central-1.amazonaws.com", via="proxy")
    assert err.code == "aws_network" and err.details[0]["cause"] == "tls_untrusted"
    # the whole message: the URL is cut to scheme://host — nothing (no path, query or signature)
    # follows the host
    assert err.message == (
        "Cannot reach b.s3.il-central-1.amazonaws.com: ConnectError: failed for "
        "https://b.s3.il-central-1.amazonaws.com " + TLS_TEXT
    )
    for bad in ("list-type", "prefix=", "X-Amz-Signature", "abc123"):
        assert bad not in err.message
    proxied = awserr.map_exception(httpx.ProxyError("403 Forbidden"), host="h", via="p")
    assert proxied.details[0]["cause"] == "proxy"


def test_network_hints_only_for_transport_failures() -> None:
    ctx = {"service": "s3", "region": REGION}
    # an AWS answer that reached the `aws_network` fallback (HTTP 500) is not a network cause
    answered = awserr.make("aws_network", host="s3", aws="InternalError 500", http_status=500)
    assert awserr.network_hints(answered, ctx) == []
    # Bedrock (the assistant's converse step) keeps its own (no) network hints
    bedrock = awserr.map_exception(httpx.ConnectError(TLS_TEXT), host="bedrock-runtime.x", via="d")
    assert awserr.hints_for("converse", bedrock, {}) == []


def test_every_flowlog_test_code_has_en_and_he_text() -> None:
    """Every warning, hint and error code the flow-log Test can emit has its UI text in en and he
    (the UI renders `aws.warning.*` / `awsFlow.warning.*`, `aws.hint.*` / `awsFlow.hint.*` and
    `errors.*`; a missing key showed the raw code, e.g. "describe_error")."""
    root = Path(__file__).resolve().parents[2] / "frontend" / "src" / "i18n" / "locales"
    loc = {lang: json.loads((root / f"{lang}.json").read_text("utf-8")) for lang in ("en", "he")}
    # the chain's warnings (aws.testconn: static_warnings + run_chain)
    chain_warnings = {"sts_unreachable", "account_mismatch", "arn_accounts_differ",
                      "cn_not_source_identity_safe", "cert_expiring", "temporary_credentials",
                      "vpce_via_proxy"}  # fmt: skip
    hints = set(testsrc.HINTS) | set(awserr.HINT_TEXTS)
    error_codes = set(awserr.CODES) | {"validation_error"}
    for lang, d in loc.items():
        for w in set(testsrc.WARNINGS) | chain_warnings:
            assert w in d["aws"]["warning"] or w in d["awsFlow"]["warning"], (lang, w)
        for h in hints:
            assert h in d["aws"]["hint"] or h in d["awsFlow"]["hint"], (lang, h)
        for c in error_codes:
            assert c in d["errors"], (lang, c)
