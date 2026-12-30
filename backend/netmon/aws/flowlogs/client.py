"""[1.10.0] part 2: the shared plumbing of the flow-log AWS clients (architecture § 15.2.4).

`AwsCaller` signs (SigV4; service `s3` with a single-encoded path and `x-amz-content-sha256`),
sends through a `transport.make_client(cfg, operations=FLOWLOG_OPERATIONS)` client, caps each
response page (`cloud_traffic_max_page_mb`) and maps errors to the api.md codes. AWS error
**messages** are read in memory for classification only: the `AwsError` raised carries our
own text and the AWS error code (`aws_type`), never AWS's wording."""

from __future__ import annotations

import zlib
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

import httpx

from netmon.aws import awsxml, sigv4
from netmon.aws import transport as tp
from netmon.aws.errors import AssistantError, error_type, make, parse_body

AwsError = AssistantError

AUTH_CODES = {
    "InvalidAccessKeyId",
    "SignatureDoesNotMatch",
    "InvalidClientTokenId",
    "UnrecognizedClientException",
    "InvalidSignatureException",
    "IncompleteSignature",
    "IncompleteSignatureException",
    "MissingAuthenticationToken",
    "AuthFailure",
    "InvalidToken",
}
EXPIRED_CODES = {"ExpiredToken", "ExpiredTokenException", "TokenRefreshRequired"}
SKEW_CODES = {"RequestTimeTooSkewed", "RequestExpired", "SignatureExpired"}
THROTTLE_CODES = {
    "SlowDown",
    "Throttling",
    "ThrottlingException",
    "RequestLimitExceeded",
    "TooManyRequestsException",
    "LimitExceededException",
}


def _err(code: str, aws_type: str | None, status: int | None, **details: Any) -> AwsError:
    err = make(code, aws_type=aws_type, http_status=status)
    if details:
        err.details = [{k: v for k, v in details.items() if v is not None}]
    return err


def _common(code: str, status: int) -> str | None:
    if code in EXPIRED_CODES:
        return "aws_token_expired"
    if code in SKEW_CODES:
        return "aws_clock_skew"
    if code in AUTH_CODES:
        return "aws_auth_failed"
    if code in THROTTLE_CODES or status in (429, 503) or code.startswith("Throttling"):
        return "aws_throttled"
    return None


def _xml_error(body: bytes) -> tuple[str, str]:
    try:
        code, message = awsxml.parse_error(body)
    except awsxml.XmlError:
        return "", ""
    return code or "", message or ""


def map_s3(status: int, headers: Mapping[str, str], body: bytes) -> AwsError:
    code, message = _xml_error(body)
    low = message.lower()
    region = headers.get("x-amz-bucket-region")
    if status == 301 or code in ("PermanentRedirect", "AuthorizationHeaderMalformed"):
        return _err("aws_s3_wrong_region", code or None, status, bucket_region=region)
    if code == "NoSuchBucket":
        return _err("aws_s3_no_such_bucket", code, status)
    common = _common(code, status)
    if common:
        return _err(common, code or None, status)
    if code.startswith("KMS") or "kms" in low:
        return _err("aws_kms_denied", code or None, status)
    if status == 403 or code == "AccessDenied":
        if "bucket owner" in low or "expectedbucketowner" in low.replace(" ", ""):
            return _err("aws_s3_owner_mismatch", code or None, status)
        return _err("aws_s3_access_denied", code or None, status)
    return make(
        "aws_network",
        host="s3",
        aws=f"{code or 'HTTP'} {status}",
        aws_type=code or None,
        http_status=status,
    )


def map_logs(status: int, headers: Mapping[str, str], body: bytes) -> AwsError:
    parsed = parse_body(body)
    code = error_type(headers, parsed) or ""
    common = _common(code, status)
    if common:
        return _err(common, code or None, status)
    if code == "AccessDeniedException" or status == 403:
        return _err("aws_logs_access_denied", code or None, status)
    if code == "ResourceNotFoundException":
        return _err("aws_logs_not_found", code, status)
    return make(
        "aws_network",
        host="logs",
        aws=f"{code or 'HTTP'} {status}",
        aws_type=code or None,
        http_status=status,
    )


def map_ec2(status: int, headers: Mapping[str, str], body: bytes) -> AwsError:
    code, _ = _xml_error(body)
    common = _common(code, status)
    if common:
        return _err(common, code or None, status)
    if code in ("UnauthorizedOperation", "AccessDenied") or status == 403:
        return _err("aws_ec2_access_denied", code or None, status)
    return make(
        "aws_network",
        host="ec2",
        aws=f"{code or 'HTTP'} {status}",
        aws_type=code or None,
        http_status=status,
    )


def map_exc(exc: BaseException, url: str, cfg: dict[str, Any]) -> AwsError:
    """A transport failure → `aws_network` with its cause (`errors.network_cause`: TLS not
    trusted, proxy refused, DNS, refused, timeout) in the message and `details[0].cause`."""
    from netmon.aws.errors import map_exception, network_error

    host = tp.host_of(url)
    err = map_exception(exc, host=host, via=tp.via(url, cfg))
    if err.code == "assistant_timeout":
        err = network_error(host, tp.via(url, cfg), "timed out", "timeout")
    return err


class _Inflater:
    """gzip / deflate decoding bounded by an output cap (`max_length` per step)."""

    def __init__(self, encoding: str) -> None:
        self.deflate = encoding == "deflate"
        # gzip: wbits 16+MAX; deflate: a zlib stream, or (some servers) raw deflate
        self.obj = zlib.decompressobj(zlib.MAX_WBITS if self.deflate else 16 + zlib.MAX_WBITS)
        self.started = False

    def feed(self, data: bytes, out: bytearray, cap: int) -> None:
        if self.deflate and not self.started and data:
            self.started = True
            try:
                probe = zlib.decompressobj(zlib.MAX_WBITS)
                probe.decompress(data[:2])
            except zlib.error:
                self.obj = zlib.decompressobj(-zlib.MAX_WBITS)
        self.started = True
        while data:
            room = cap - len(out) + 1  # one byte over the cap is enough to know
            out += self.obj.decompress(data, room)
            if len(out) > cap:
                raise make("aws_response_too_large")
            data = self.obj.unconsumed_tail
            if self.obj.eof:
                return  # trailing bytes after the stream end are ignored, as httpx does

    def flush(self, out: bytearray, cap: int) -> None:
        out += self.obj.flush()
        if len(out) > cap:
            raise make("aws_response_too_large")
        if not self.obj.eof:
            raise zlib.error("truncated compressed body")


class AwsCaller:
    """One source's signed calls. `creds` is a provider with `async get()`."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        creds: Any,
        cfg: dict[str, Any],
        *,
        max_page_bytes: int = 16 * 1024 * 1024,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.http = http
        self.creds = creds
        self.cfg = cfg
        self.max_page_bytes = max_page_bytes
        self.now = now or (lambda: datetime.now(UTC))
        self.requests = 0
        self.stale_retries = 0  # stale keep-alive connections retried once (`_send`)

    async def _signed(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes,
        *,
        service: str,
        region: str,
    ) -> dict[str, str]:
        c = await self.creds.get()
        s3 = service == "s3"
        if s3:
            headers = {**headers, "x-amz-content-sha256": sigv4.sha256_hex(body)}
        signed = sigv4.sign_v4(
            method,
            url,
            headers,
            body,
            access_key=c.access_key_id,
            secret_key=c.secret_access_key,
            session_token=c.session_token,
            region=region,
            service=service,
            amzdate=sigv4.amz_date(self.now()),
            double_encode=not s3,
        )
        return signed.headers

    async def call(
        self,
        method: str,
        url: str,
        *,
        service: str,
        region: str,
        headers: dict[str, str] | None = None,
        body: bytes = b"",
        mapper: Callable[[int, Mapping[str, str], bytes], AwsError],
        extensions: dict[str, Any] | None = None,
    ) -> tuple[httpx.Response, bytes]:
        """A non-streamed call: (response, body ≤ the page cap); an error status raises."""

        async def build() -> httpx.Request:  # signed afresh for every send (a retry too)
            h = await self._signed(
                method, url, dict(headers or {}), body, service=service, region=region
            )
            return self.http.build_request(
                method, url, headers=h, content=body or None, extensions=extensions or {}
            )

        try:
            resp = await self._send(build)
        except httpx.HTTPError as exc:
            raise map_exc(exc, url, self.cfg) from None
        try:
            data = await self._read_capped(resp)
        except httpx.HTTPError as exc:
            raise map_exc(exc, url, self.cfg) from None
        finally:
            await resp.aclose()
        if resp.status_code >= 300:
            raise mapper(resp.status_code, resp.headers, data)
        return resp, data

    async def _send(self, build: Callable[[], Awaitable[httpx.Request]]) -> httpx.Response:
        """Send through `transport.send_retrying_stale`: a pooled keep-alive connection found
        already closed (no response at all) is retried ONCE on a new connection, with the request
        built and signed again. Every operation this caller sends is a read (the client's
        FLOWLOG_OPERATIONS allowlist refuses anything else before it is sent), so a repeat is
        safe. Each send counts in `requests`; a retry also in `stale_retries`."""

        async def counted() -> httpx.Request:
            self.requests += 1
            return await build()

        def retried() -> None:
            self.stale_retries += 1

        return await tp.send_retrying_stale(self.http, counted, on_retry=retried)

    async def _read_capped(self, resp: httpx.Response) -> bytes:
        """The response body, DECODED (`Content-Encoding`), capped at `max_page_bytes`.

        EC2 (and other AWS query APIs) answer `Content-Encoding: gzip` to httpx's default
        `Accept-Encoding`; the raw bytes are not XML (1.10.0 real-AWS test: discovery 502
        "malformed XML"). The cap applies to BOTH the bytes received and the bytes decoded, and
        decompression is bounded per chunk (`max_length`), so a decompression bomb never
        allocates more than the cap. An encoding we do not decode ourselves (br, zstd, when
        their packages are installed) goes through httpx's decoder with the decoded size
        capped."""
        cap = self.max_page_bytes
        enc = [
            e.strip().lower()
            for e in (resp.headers.get("content-encoding") or "").split(",")
            if e.strip() and e.strip().lower() != "identity"
        ]
        buf = bytearray()
        if not enc:
            async for chunk in resp.aiter_raw():
                buf += chunk
                if len(buf) > cap:
                    raise make("aws_response_too_large")
            return bytes(buf)
        if len(enc) == 1 and enc[0] in ("gzip", "x-gzip", "deflate"):
            dec = _Inflater(enc[0])
            received = 0
            try:
                async for chunk in resp.aiter_raw():
                    received += len(chunk)
                    if received > cap:
                        raise make("aws_response_too_large")
                    dec.feed(chunk, buf, cap)
                dec.flush(buf, cap)
            except zlib.error:
                raise make(
                    "aws_network", host=tp.host_of(str(resp.url)), aws="invalid compressed body"
                ) from None
            return bytes(buf)
        async for chunk in resp.aiter_bytes():
            buf += chunk
            if len(buf) > cap:
                raise make("aws_response_too_large")
        return bytes(buf)

    async def stream(
        self,
        url: str,
        *,
        region: str,
        headers: dict[str, str],
        extensions: dict[str, Any],
    ) -> httpx.Response:
        """A streamed S3 `GetObject`; the caller reads and closes the response. An error
        status raises (its body capped)."""

        async def build() -> httpx.Request:  # signed afresh for every send (a retry too)
            t = tp.timeouts()  # [1.10.0] settings
            h = await self._signed("GET", url, dict(headers), b"", service="s3", region=region)
            return self.http.build_request(
                "GET",
                url,
                headers=h,
                extensions={
                    **extensions,
                    "timeout": {
                        "connect": t["aws_http_connect_timeout_s"],
                        "read": t["aws_stream_idle_timeout_s"],
                        "write": t["aws_stream_idle_timeout_s"],
                        "pool": t["aws_http_connect_timeout_s"],
                    },
                },
            )

        try:
            resp = await self._send(build)
        except httpx.HTTPError as exc:
            raise map_exc(exc, url, self.cfg) from None
        if resp.status_code >= 300:
            try:
                data = await self._read_capped(resp)
            except (httpx.HTTPError, AwsError):
                data = b""
            finally:
                await resp.aclose()
            raise map_s3(resp.status_code, resp.headers, data)
        return resp
