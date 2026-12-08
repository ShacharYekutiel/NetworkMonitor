"""[infra-S6] S6-02 egress-checked TCP connects of the probes (architecture § IT.11.5; NL-2).

- `addresses(host, port)`: the host resolved and **every** address checked by `util.egress`
  (request time); a blocked host → `connect` / `refused` before any packet.
- `connect(host, port, timeout)`: checked **again** (connect time), then a TCP connection to
  each checked address in resolver order until one answers (the 09c9638 rule: only a failed
  connect moves on). Returns the asyncio streams on the checked address.

Collector code: no database."""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass
from typing import Any

import httpx

from netmon.util import egress

MAX_ADDRESSES = egress.MAX_ADDRESSES


class ProbeError(Exception):
    """A failed probe step (`connect`, `tls`, `protocol`, `resolve`) with a reason (`refused`,
    `unreachable`, `timeout`, `tls`, `too_large`, …). Our words only (NL-3)."""

    def __init__(self, step: str, reason: str, message: str) -> None:
        super().__init__(message)
        self.step, self.reason, self.message = step, reason, message

    @property
    def status(self) -> str:
        return "timeout" if self.reason == "timeout" else "error"


async def addresses(host: str, port: int, *, timeout: float = 10.0) -> list[str]:
    try:
        addrs = await egress.checked_addresses(host, port, timeout=timeout)
    except egress.EgressBlocked as exc:
        raise ProbeError("connect", "refused", str(exc)) from None
    except httpx.ConnectTimeout:
        raise ProbeError("resolve", "timeout", "resolving the host name timed out") from None
    except httpx.HTTPError:
        raise ProbeError("resolve", "unreachable", "the host name does not resolve") from None
    if not addrs:
        raise ProbeError("resolve", "unreachable", "the host name does not resolve")
    return list(addrs[:MAX_ADDRESSES])


@dataclass
class Conn:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    address: str
    tried: int
    connect_ms: int

    async def close(self) -> None:
        self.writer.close()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.writer.wait_closed(), 2)


def _error(exc: BaseException) -> ProbeError:
    if isinstance(exc, TimeoutError):
        return ProbeError("connect", "timeout", "the connection timed out")
    if isinstance(exc, ConnectionRefusedError):
        return ProbeError("connect", "refused", "the connection was refused")
    return ProbeError("connect", "unreachable", "the host is not reachable")


async def connect(host: str, port: int, timeout: float, **kw: Any) -> Conn:
    """A TCP connection to a checked address of `host` (raises `ProbeError`)."""
    addrs = await addresses(host, port, timeout=timeout)  # connect time: checked again
    last: ProbeError | None = None
    tried = 0
    for addr in addrs:
        tried += 1
        started = time.monotonic()
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(addr.split("%", 1)[0], port, **kw), timeout
            )
        except (OSError, TimeoutError) as exc:
            last = _error(exc)
            continue
        return Conn(reader, writer, addr, tried, int((time.monotonic() - started) * 1000))
    raise last or ProbeError("connect", "refused", "no address to connect to")
