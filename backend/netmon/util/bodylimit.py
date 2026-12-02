"""[1.8.1] Request body size limit (security hardening item 1).

A plain ASGI middleware, outermost of the application's own middleware, so it runs before the
setup / origin / content-type guard and before any authentication or database work:

* a request whose ``Content-Length`` is above the limit is answered ``413 payload_too_large``
  at once; its body is never read;
* a body without a length (chunked) is counted while the application reads it; the read that
  crosses the limit raises `BodyTooLarge`, so no more than the limit is ever buffered, and
  whatever response the application then starts is replaced by the same ``413`` answer.

The limit is ``NETMON_MAX_BODY_BYTES`` (default 2 MiB; ``0`` turns the limit off). It is a
process setting rather than an admin setting because it must hold before anyone has logged
in. No endpoint of this release takes more: the file uploads (Kerberos keytab, Roles Anywhere
certificate) have their own, lower caps, and the largest JSON bodies (layouts, bulk sensor
actions, user device templates) stay well below 1 MiB. `PATH_LIMITS` is where an endpoint
that legitimately needs more would get its own, higher limit.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from starlette.exceptions import HTTPException

DEFAULT_MAX_BODY_BYTES = 2 * 1024 * 1024
# exact path -> limit in bytes, for endpoints that legitimately take more than the default
PATH_LIMITS: dict[str, int] = {}

MESSAGE = "The request body is too large"


class BodyTooLarge(HTTPException):
    def __init__(self) -> None:
        super().__init__(status_code=413, detail=MESSAGE)


def _content_length(scope: dict[str, Any]) -> int | None:
    """The declared length; -1 when the header is present but not a number."""
    for name, value in scope.get("headers") or ():
        if name == b"content-length":
            try:
                n = int(value.decode("latin-1").strip())
            except ValueError:
                return -1
            return n if n >= 0 else -1
    return None


async def _answer(send: Any, status: int, code: str, message: str) -> None:
    body = json.dumps({"error": {"code": code, "message": message, "details": None}}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
                (b"x-content-type-options", b"nosniff"),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class BodySizeLimit:
    """`limit_of()` returns the default limit (read on every request, so a test or a future
    reload can change it); 0 or None = no limit."""

    def __init__(self, app: Any, limit_of: Callable[[], int | None]) -> None:
        self.app = app
        self.limit_of = limit_of

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        default = self.limit_of() or 0
        limit = PATH_LIMITS.get(scope.get("path") or "", default) if default else 0
        if limit <= 0:
            await self.app(scope, receive, send)
            return
        declared = _content_length(scope)
        if declared == -1:
            await _answer(send, 400, "bad_request", "Invalid Content-Length header")
            return
        if declared is not None and declared > limit:
            await _answer(send, 413, "payload_too_large", MESSAGE)
            return
        received = 0
        over = False  # the limit was crossed while the application read the body
        replaced = False

        async def limited_receive() -> Any:
            nonlocal received, over
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body") or b"")
                if received > limit:
                    over = True
                    raise BodyTooLarge
            return message

        async def guarded_send(message: Any) -> None:
            # whatever error the application made of the interrupted read (a middleware may
            # wrap the exception, a body parser may call it malformed): the answer is 413
            nonlocal replaced
            if replaced:
                return
            if over and message.get("type") == "http.response.start":
                replaced = True
                await _answer(send, 413, "payload_too_large", MESSAGE)
                return
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            if not over:
                raise
            if not replaced:
                replaced = True
                await _answer(send, 413, "payload_too_large", MESSAGE)
