"""[1.11 stage E] The Redfish session: one HTTP method, GET (docs/design-1.11.md §13.2).

- `request(method, path)` refuses every method but GET (`MethodRefused`) before anything is sent;
  `get(path)` is the only call the resources make.
- A path must be under the service root `/redfish/v1` of the BMC itself: an `@odata.id` link is
  followed only when it is a path (no scheme, no host, no `..`, no query string).
- Login: the device's HTTPS API credential (`http_api`): basic (username + password) or a token
  sent as the standard `X-Auth-Token` header. TLS from the credential (verify / CA / pin; the pin
  is checked before any HTTP byte). No redirect is followed, no proxy from the environment.
- Answers are cut at `infra_response_max_bytes` (an answer over it fails the query)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

import httpx

from netmon import __version__
from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx
from netmon.infra.kinds import tlspin

ROOT = "/redfish/v1"
ALLOWED_METHODS = frozenset({"GET"})
_PATH_RE = re.compile(r"^/redfish/v1(/[A-Za-z0-9_.:%@!$'()*+,;=-]+)*/?(#[A-Za-z0-9/_.-]*)?$")
DEFAULT_PORT = 443


class MethodRefused(ValueError):  # noqa: N818 - a contract name
    """Any HTTP method but GET: never sent."""


class PathRefused(ValueError):  # noqa: N818
    """A link outside the BMC's own service root: never followed."""


class RedfishError(Exception):
    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status  # a QueryResult status: denied | not_present | error | timeout


def check_path(path: Any) -> str:
    """The path to GET, or PathRefused. Fragments (`#/Temperatures/0`) are dropped."""
    if not isinstance(path, str) or not _PATH_RE.match(path) or ".." in path:
        raise PathRefused(f"not a path of the service root: {str(path)[:120]}")
    return path.split("#", 1)[0].rstrip("/") or ROOT


def host_for_url(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


class RedfishSession:
    def __init__(self) -> None:
        self.device: DeviceRef | None = None
        self.client: httpx.AsyncClient | None = None
        self.auth_failed = False
        self.ctx = ExecCtx()
        self._auth: httpx.Auth | None = None
        self._headers: dict[str, str] = {}
        self.port = DEFAULT_PORT
        self.gets = 0  # GETs sent (tests)

    def apply_ctx(self, ctx: ExecCtx) -> None:
        self.ctx = ctx

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        s = dict(secret or {})
        self.device = device
        if s.get("username"):
            self._auth = httpx.BasicAuth(str(s["username"]), str(s.get("password") or ""))
        elif s.get("token"):
            self._headers["X-Auth-Token"] = str(s["token"])
        self.client = tlspin.client(
            s,
            follow_redirects=False,
            trust_env=False,
            headers={
                "User-Agent": f"NetworkMonitor/{__version__}",
                "Accept": "application/json",
                "OData-Version": "4.0",
            },
        )

    def url(self, path: str) -> str:
        assert self.device is not None
        host = self.device.host
        if ":" in host and not host.startswith("[") and host.count(":") == 1:
            return f"https://{host}{path}"  # "bmc:8443" as the device's host
        return f"https://{host_for_url(host)}:{self.port}{path}"

    async def request(self, method: str, path: str) -> dict[str, Any]:
        if method.upper() not in ALLOWED_METHODS or method != method.upper():
            raise MethodRefused(f"the Redfish collector sends GET only, never {method}")
        p = check_path(path)
        if self.client is None:
            raise CollectFailure("The Redfish session is not open", step="connect", cls="internal")
        limit = max(1024, int(self.ctx.response_max_bytes))
        timeout = float(self.ctx.redfish_timeout_s)
        try:
            async with self.client.stream(
                "GET", self.url(p), auth=self._auth, headers=self._headers, timeout=timeout
            ) as resp:
                self.gets += 1
                if resp.status_code == 401:
                    self.auth_failed = True
                    raise RedfishError("denied", "the BMC refused the login (401)")
                if resp.status_code == 403:
                    raise RedfishError("denied", "the BMC's account may not read this (403)")
                if resp.status_code == 404:
                    raise RedfishError("not_present", f"{p} is not on this BMC (404)")
                if resp.status_code >= 300:
                    raise RedfishError("error", f"{p}: HTTP {resp.status_code}")
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > limit:
                        raise RedfishError("error", f"the answer is larger than {limit} bytes")
        except httpx.TimeoutException:
            raise RedfishError("timeout", f"no answer within {timeout:g} s") from None
        except httpx.ConnectError as exc:
            msg = str(exc)
            if tlspin.PIN_MISMATCH in msg:
                raise CollectFailure(msg, step="connect", cls="tls") from None
            raise RedfishError("error", f"cannot connect: {msg[:200]}") from None
        except httpx.HTTPError as exc:
            raise RedfishError("error", f"{type(exc).__name__}") from None
        try:
            data = json.loads(bytes(body))
        except ValueError:
            raise RedfishError("error", f"{p}: not a JSON answer") from None
        if not isinstance(data, dict):
            raise RedfishError("error", f"{p}: not a JSON object")
        return data

    async def get(self, path: str) -> dict[str, Any]:
        return await self.request("GET", path)

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()
        self.client = None
        self._auth = None
        self._headers = {}
