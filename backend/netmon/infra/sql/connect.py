"""[infra-S5] Egress-checked connections (architecture § IT.10.3, NL-2, normative).

- `addresses(host, port)`: the host resolved and **every** address checked by `util.egress`
  (`checked_addresses`). Called at request time (session open, bind preview, connection test)
  and again at each connect, so a name re-pointed after the first check is checked again.
- `connect_first(addrs, port, timeout, attempt)`: the socket is opened by us, to a checked
  address, and handed to the TDS client (never a connect by name inside the library). When a
  connect **fails** (refused, unreachable, timeout, or no pre-login answer) the next checked
  address is tried, in resolver order (the 09c9638 rule). A TLS failure, a pre-login answer or a
  login failure is that server's answer (`SqlError.final`): no further address is tried, so the
  password is never sent twice.
- A blocked host → `connect` / `refused`; a name that does not resolve → `resolve` /
  `unreachable`; every address failed → the last connect error.

Collector code: no database."""

from __future__ import annotations

import socket
from collections.abc import Callable
from typing import Any

import httpx

from netmon.infra.sql.client import SqlError
from netmon.util import egress

MAX_ADDRESSES = egress.MAX_ADDRESSES


async def addresses(host: str, port: int, *, timeout: float = 10.0) -> list[str]:
    """The checked addresses of `host` (raises `SqlError`)."""
    try:
        addrs = await egress.checked_addresses(host, port, timeout=timeout)
    except egress.EgressBlocked as exc:
        raise SqlError("connect", "refused", str(exc)) from None
    except httpx.ConnectTimeout:
        raise SqlError("resolve", "timeout", "resolving the server name timed out") from None
    except httpx.HTTPError:
        raise SqlError("resolve", "unreachable", "the server name does not resolve") from None
    if not addrs:
        raise SqlError("resolve", "unreachable", "the server name does not resolve")
    return list(addrs[:MAX_ADDRESSES])


def _connect_error(exc: OSError) -> SqlError:
    if isinstance(exc, TimeoutError | socket.timeout):
        return SqlError("connect", "timeout", "the connection timed out", final=False)
    if isinstance(exc, ConnectionRefusedError):
        return SqlError("connect", "refused", "the connection was refused", final=False)
    return SqlError("connect", "unreachable", "the server is not reachable", final=False)


def open_socket(addr: str, port: int, timeout: float) -> socket.socket:
    """A TCP connection to one checked address (blocking)."""
    sock = socket.create_connection((addr.split("%", 1)[0], port), timeout=timeout)
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass
    return sock


def connect_first[T](
    addrs: list[str],
    port: int,
    timeout: float,
    attempt: Callable[[socket.socket, str], T],
    *,
    opener: Callable[[str, int, float], Any] = open_socket,
) -> tuple[T, str, int]:
    """`attempt(sock, addr)` on the first address that answers. Returns `(result, address,
    addresses tried)`. Blocking: run it in the collector's thread pool."""
    last: SqlError | None = None
    tried = 0
    for addr in addrs[:MAX_ADDRESSES]:
        tried += 1
        try:
            sock = opener(addr, port, timeout)
        except OSError as exc:
            last = _connect_error(exc)
            continue
        try:
            return attempt(sock, addr), addr, tried
        except SqlError as exc:
            if exc.final:
                exc.tried = tried  # type: ignore[attr-defined]
                raise
            last = exc
        finally:
            pass
    err = last or SqlError("connect", "refused", "no address to connect to")
    err.final = True
    err.tried = tried  # type: ignore[attr-defined]
    raise err
