"""[3b] HTTP clients for AWS calls (architecture § 14.2.2): proxy mode, NO_PROXY, trust bundle.

- `env` (default): httpx `trust_env=True` → HTTPS_PROXY / NO_PROXY of the process;
- `direct`: never a proxy (VPC endpoint over Direct Connect);
- `custom`: `proxy_url` (no credentials).
TLS always verifies with `tlsutil.httpx_verify(True)` (OS store + certifi + NETMON_EXTRA_CA_*).
The instance-metadata / container-credential client is always direct (`metadata_client`).

Tests inject an `httpx` transport through `set_transport_factory` (e.g. `httpx.ASGITransport`
of the Bedrock mock).

[4] Moved from `netmon.assistant.transport` (PR 4-0a). Every client of `make_client` is behind
the 1.4.1 connect-time egress guard (`netmon.util.egress.guard_client`): a direct connection is
pinned to a checked address, proxy mounts are checked; private RFC 1918 targets (interface VPC
endpoints) stay allowed, link-local / metadata are refused. An injected test transport gets the
guard's `NAMES` mode. `metadata_client()` stays unguarded: it reaches only the fixed IMDS / ECS
addresses (never admin input, never a proxy).

[1.10.0] Read-only toward AWS (architecture § 15.1.18): NetworkMonitor never creates or changes
anything in AWS. Every `make_client` client carries a request hook (`read_only_hook`) that
refuses, before anything is sent, any request that is not on the read allowlist
(`classify`): GET / HEAD; the query / JSON protocols only for `Describe*`, `List*`, `Get*`,
`sts:AssumeRole` and `logs:FilterLogEvents`; and POST only for the fixed read paths the product
uses (Roles Anywhere `CreateSession` = `POST /sessions`, Bedrock `Converse[Stream]` /
`InvokeModel[WithResponseStream]` and Knowledge Base `Retrieve`: inference and search, which
create or change no AWS resource). A refusal raises `ReadOnlyViolation` (`aws_write_refused`)."""

from __future__ import annotations

import ipaddress
import re
import socket
import urllib.request
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from netmon import tlsutil
from netmon.util import egress

# [1.10.0] The timeouts toward AWS are settings (owner rule: no hard-coded ceilings); the
# defaults are the former constants. The process keeps the current values (`configure`: at
# startup and after `PUT /api/settings`), read where a client / request is built
# (`timeouts()`), so no restart is needed.
SETTINGS_DEFAULTS: dict[str, Any] = {
    "aws_http_connect_timeout_s": 10,  # was CONNECT_TIMEOUT_S
    "aws_http_timeout_s": 90,  # was NONSTREAM_TIMEOUT_S
    "aws_stream_first_event_timeout_s": 60,  # was FIRST_EVENT_TIMEOUT_S
    "aws_stream_idle_timeout_s": 30,  # was IDLE_TIMEOUT_S
    "aws_metadata_timeout_s": 2,  # was METADATA_TIMEOUT_S
}
SETTINGS_KEYS = tuple(SETTINGS_DEFAULTS)
LIMITS: dict[str, tuple[int, int]] = {
    "aws_http_connect_timeout_s": (1, 120),
    "aws_http_timeout_s": (5, 900),
    "aws_stream_first_event_timeout_s": (5, 900),
    "aws_stream_idle_timeout_s": (5, 900),
    "aws_metadata_timeout_s": (1, 30),
}
_SLOW = "; a server behind a slow proxy or VPC endpoint needs longer"
REASONS: dict[str, str] = {
    "aws_http_connect_timeout_s": "longest wait to open a connection to an AWS endpoint (and "
    "for a free connection of the pool)" + _SLOW,
    "aws_http_timeout_s": "longest one AWS request (not streamed) may take, the answer "
    "included" + _SLOW,
    "aws_stream_first_event_timeout_s": "longest wait for the first part of a streamed "
    "assistant answer (the model thinks before it writes)" + _SLOW,
    "aws_stream_idle_timeout_s": "longest silence inside a streamed answer or an S3 flow-log "
    "download before it is given up" + _SLOW,
    "aws_metadata_timeout_s": "longest wait for the instance / container credential endpoint "
    "(it answers in milliseconds on AWS; elsewhere it is absent, so a short wait keeps the "
    "default credential chain quick)",
}
_cfg: dict[str, float] = {k: float(v) for k, v in SETTINGS_DEFAULTS.items()}


def configure(values: dict[str, Any]) -> dict[str, float]:
    """Take the settings (a `settings.get_all` dict); an unreadable / out-of-range value reads
    as its default. Returns the values now in force."""
    for k, d in SETTINGS_DEFAULTS.items():
        lo, hi = LIMITS[k]
        try:
            v = int(values.get(k, d))
        except (TypeError, ValueError):
            v = d
        _cfg[k] = float(v if lo <= v <= hi else d)
    return dict(_cfg)


def timeouts() -> dict[str, float]:
    """The timeouts now in force (seconds)."""
    return dict(_cfg)


def reset() -> None:
    """Defaults (tests)."""
    configure({})


USER_AGENT = "NetworkMonitor-assistant"

_transport_factory: Callable[[dict[str, Any]], Any] | None = None


def set_transport_factory(factory: Callable[[dict[str, Any]], Any] | None) -> None:
    """Tests: `factory(cfg) -> httpx.AsyncBaseTransport` used instead of the network."""
    global _transport_factory
    _transport_factory = factory


# ---------------------------------------------------------------- [1.10.0] read-only allowlist
READ_PREFIXES = ("Describe", "List", "Get")
READ_ACTIONS = frozenset({"AssumeRole", "FilterLogEvents"})  # sts:AssumeRole, logs:Filter…
READ_POST_PATHS = (
    re.compile(r"/sessions$"),  # rolesanywhere:CreateSession (temporary credentials only)
    re.compile(r"/model/[^/]+/(converse|converse-stream|invoke|invoke-with-response-stream)$"),
    re.compile(r"/knowledgebases/[^/]+/retrieve$"),  # bedrock-agent-runtime:Retrieve
)


class ReadOnlyViolation(httpx.RequestError):
    """A request that is not on the read allowlist (never sent)."""

    code = "aws_write_refused"


def read_action(name: str | None) -> bool:
    return bool(name) and (str(name).startswith(READ_PREFIXES) or str(name) in READ_ACTIONS)


def classify(method: str, path: str, headers: Any, body: bytes) -> str | None:
    """None when the request is a read; otherwise why it is refused (no secret in the text)."""
    method = method.upper()
    target = headers.get("x-amz-target") if headers is not None else None
    if target:  # JSON protocol: `<Service_Version>.<Operation>`
        op = str(target).rsplit(".", 1)[-1]
        return None if read_action(op) else f"operation {op} is not a read action"
    ctype = str((headers.get("content-type") if headers is not None else "") or "").lower()
    if method in ("GET", "HEAD"):
        return None
    if ctype.startswith("application/x-www-form-urlencoded"):  # query protocol
        action = (parse_qs(body.decode("utf-8", "replace")).get("Action") or [None])[0]
        return None if read_action(action) else f"action {action} is not a read action"
    if method == "POST" and any(rx.search(path) for rx in READ_POST_PATHS):
        return None
    return f"{method} {path} is not a read request"


async def read_only_hook(request: httpx.Request) -> None:
    body = request.content if isinstance(request.stream, httpx.ByteStream) else b""
    why = classify(request.method, request.url.path, request.headers, body)
    if why is not None:
        raise ReadOnlyViolation(f"NetworkMonitor is read-only toward AWS: {why}", request=request)


# ---------------------------------------------------------------- [1.10.0] part 2: exact ops
# The flow-log clients' exact operation allowlist (architecture § 15.2.4), on top of the class
# rule above: anything else is refused before it is sent, even a read.
FLOWLOG_OPERATIONS = frozenset(
    {
        "s3:ListObjectsV2",
        "s3:GetObject",
        "logs:FilterLogEvents",
        "ec2:DescribeFlowLogs",
        "sts:GetCallerIdentity",
        "sts:AssumeRole",
        "rolesanywhere:CreateSession",
    }
)
CREDENTIAL_OPERATIONS = frozenset(
    {"sts:GetCallerIdentity", "sts:AssumeRole", "rolesanywhere:CreateSession"}
)
LIST_V2_KEYS = frozenset(
    {"list-type", "prefix", "delimiter", "start-after", "continuation-token", "max-keys",
     "encoding-type"}
)  # fmt: skip
S3_ROOT_EXT = "netmon_s3_root"  # request extension: the bucket root path ("/" or "/<bucket>")


def _scope_service(headers: Any) -> str | None:
    auth = str(headers.get("authorization") or "") if headers is not None else ""
    i = auth.find("Credential=")
    if i < 0:
        return None
    parts = auth[i + len("Credential=") :].split(",", 1)[0].split("/")
    return parts[3] if len(parts) == 5 else None


def operation(
    method: str, path: str, query: str, headers: Any, body: bytes, s3_root: str | None = None
) -> str | None:
    """`<service>:<Operation>` of a signed request, or None when it is none of the operations
    the flow-log clients may send (the service comes from the SigV4 credential scope)."""
    method = method.upper()
    service = _scope_service(headers)
    if service == "s3":
        if method != "GET" or s3_root is None:
            return None
        root = s3_root.rstrip("/") or ""
        q = parse_qs(query, keep_blank_values=True)
        if path in (root or "/", root + "/"):
            if q.get("list-type") == ["2"] and set(q) <= LIST_V2_KEYS:
                return "s3:ListObjectsV2"
            return None
        if path.startswith(root + "/") and len(path) > len(root) + 1 and not query:
            return "s3:GetObject"
        return None
    if service == "logs":
        target = str(headers.get("x-amz-target") or "")
        if method == "POST" and path == "/" and target == "Logs_20140328.FilterLogEvents":
            return "logs:FilterLogEvents"
        return None
    if service in ("ec2", "sts"):
        if method != "POST" or path != "/":
            return None
        action = (parse_qs(body.decode("utf-8", "replace")).get("Action") or [None])[0]
        return f"{service}:{action}" if action else None
    if service == "rolesanywhere":
        return "rolesanywhere:CreateSession" if method == "POST" and path == "/sessions" else None
    return None


def operations_hook(allowed: frozenset[str]) -> Callable[[httpx.Request], Any]:
    async def hook(request: httpx.Request) -> None:
        body = request.content if isinstance(request.stream, httpx.ByteStream) else b""
        op = operation(
            request.method,
            request.url.path,
            request.url.query.decode("ascii", "replace"),
            request.headers,
            body,
            request.extensions.get(S3_ROOT_EXT),
        )
        if op is None or op not in allowed:
            raise ReadOnlyViolation(
                "NetworkMonitor is read-only toward AWS: "
                f"{request.method} {request.url.path} is not an allowed flow-log operation",
                request=request,
            )

    return hook


def make_client(cfg: dict[str, Any], operations: frozenset[str] | None = None) -> httpx.AsyncClient:
    """`operations`: an exact allowlist (`FLOWLOG_OPERATIONS`) checked after the class rule."""
    mode = cfg.get("proxy_mode") or "env"
    hooks: list[Any] = [read_only_hook]  # [1.10.0] read-only toward AWS
    if operations is not None:
        hooks.append(operations_hook(frozenset(operations)))
    kwargs: dict[str, Any] = {
        "verify": tlsutil.httpx_verify(True),
        "trust_env": mode == "env",
        "timeout": httpx.Timeout(
            _cfg["aws_http_timeout_s"], connect=_cfg["aws_http_connect_timeout_s"]
        ),
        "headers": {"User-Agent": USER_AGENT},
        "follow_redirects": False,
        "event_hooks": {"request": hooks},
    }
    if mode == "custom" and cfg.get("proxy_url"):
        kwargs["proxy"] = cfg["proxy_url"]
    if _transport_factory is not None:
        kwargs["transport"] = _transport_factory(cfg)
    return egress.guard_client(httpx.AsyncClient(**kwargs))


def metadata_client() -> httpx.AsyncClient:
    kwargs: dict[str, Any] = {
        "trust_env": False,
        "timeout": httpx.Timeout(_cfg["aws_metadata_timeout_s"]),
        "headers": {"User-Agent": USER_AGENT},
    }
    if _transport_factory is not None:
        kwargs["transport"] = _transport_factory({"proxy_mode": "direct", "metadata": True})
    return httpx.AsyncClient(**kwargs)


def via(url: str, cfg: dict[str, Any]) -> str:
    """`"direct"` or `"proxy <url>"` for a request to `url` under the proxy mode."""
    mode = cfg.get("proxy_mode") or "env"
    if mode == "direct":
        return "direct"
    if mode == "custom":
        return f"proxy {cfg.get('proxy_url')}" if cfg.get("proxy_url") else "direct"
    host = urlsplit(url).hostname or ""
    scheme = urlsplit(url).scheme or "https"
    proxies = urllib.request.getproxies_environment()
    proxy = proxies.get(scheme) or proxies.get("all")
    if not proxy:
        return "direct"
    if urllib.request.proxy_bypass_environment(host, proxies):
        return "direct"
    return f"proxy {proxy}"


def is_vpce(url: str) -> bool:
    return (urlsplit(url).hostname or "").endswith(".vpce.amazonaws.com")


def host_of(url: str) -> str:
    return urlsplit(url).hostname or ""


def address_class(host: str) -> str | None:
    """`private` / `public` of the first resolved address (None when it does not resolve)."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return None
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        return "private" if (ip.is_private or ip.is_loopback or ip.is_link_local) else "public"
    return None


# ------------------------------------------------------------------ [1.10.0] stale keep-alive
STALE_CONNECTION_ERRORS = (httpx.RemoteProtocolError, httpx.ReadError)


async def send_retrying_stale(
    http: httpx.AsyncClient,
    build: Callable[[], Awaitable[httpx.Request]],
    *,
    on_retry: Callable[[], None] | None = None,
    stream: bool = True,
    allow_retry: bool = True,
) -> httpx.Response:
    """Send the request `build()` returns; when a pooled keep-alive connection turns out to be
    closed by the server or a middlebox at the moment it is reused, so the request got NO
    response (`RemoteProtocolError` "Server disconnected without sending a response", or a
    `ReadError` before the headers), build it again (signed afresh) and send it ONCE more on a
    new connection. Anything else, or a second failure, propagates as before.

    For read-only calls only: the caller decides that by its operation allowlist (the read-only
    hook and `operations` of `make_client` refuse anything else before it is sent), never by the
    HTTP method (EC2 / STS reads are POSTs). The request's own timeouts apply to each send. A 5 s
    idle close on the server side meets httpx's 5 s keep-alive expiry (QA 2026-12-11), and S3,
    proxies, NAT and VPC endpoints close idle connections the same way. `allow_retry=False`
    sends once (e.g. a caller that already retried, or a non-read action)."""
    try:
        return await http.send(await build(), stream=stream)
    except STALE_CONNECTION_ERRORS:
        if not allow_retry:
            raise
        if on_retry is not None:
            on_retry()
        return await http.send(await build(), stream=stream)
