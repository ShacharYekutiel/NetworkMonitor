"""[infra-S5] Optional SQL Server Browser lookup (UDP 1434) of a named instance's TCP port
(architecture § IT.10.3; MS-SQLR `CLNT_UCAST_INST`).

Used only when the credential sets `use_browser` and gives no port (a port wins). Exactly one
request, to the first **checked** address of the host (NL-2: the same egress check as the TDS
connection, `connect.addresses`), timeout `infra_sql_browser_timeout_ms`. python-tds's own
Browser client is never used. No answer → `connect` / `browser_no_answer`; an answer without
the instance or without a TCP port → `connect` / `instance_not_found`.

Collector code: no database."""

from __future__ import annotations

import asyncio
from typing import Any

from netmon.infra.sql import connect
from netmon.infra.sql.client import SqlError

PORT = 1434
CLNT_UCAST_INST = 0x04
SVR_RESP = 0x05
MAX_INSTANCE = 32  # SQL Server instance names are at most 16 characters


def request(instance: str) -> bytes:
    name = instance.encode("ascii")
    return bytes([CLNT_UCAST_INST]) + name + b"\x00"


def parse(data: bytes, instance: str) -> int:
    """The TCP port of `instance` in a `SVR_RESP` datagram (raises `SqlError`)."""
    if len(data) < 3 or data[0] != SVR_RESP:
        raise SqlError("connect", "instance_not_found", "the SQL Browser's answer is not valid")
    size = int.from_bytes(data[1:3], "little")
    text = data[3 : 3 + size].decode("ascii", "replace")
    for block in text.split(";;"):
        parts = block.split(";")
        info = {parts[i].lower(): parts[i + 1] for i in range(0, len(parts) - 1, 2)}
        if info.get("instancename", "").lower() != instance.lower():
            continue
        tcp = info.get("tcp")
        if tcp and tcp.isdigit() and 1 <= int(tcp) <= 65535:
            return int(tcp)
        raise SqlError(
            "connect", "instance_not_found", "the instance has no TCP port (TCP/IP disabled?)"
        )
    raise SqlError("connect", "instance_not_found", "the SQL Browser does not know the instance")


class _Proto(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.answer: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()

    def datagram_received(self, data: bytes, addr: Any) -> None:
        if not self.answer.done():
            self.answer.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self.answer.done():
            self.answer.set_exception(exc)


async def send(addr: str, port: int, payload: bytes, timeout_s: float) -> bytes:
    loop = asyncio.get_running_loop()
    transport, proto = await loop.create_datagram_endpoint(
        _Proto, remote_addr=(addr.split("%", 1)[0], port)
    )
    try:
        transport.sendto(payload)
        return await asyncio.wait_for(proto.answer, timeout_s)
    finally:
        transport.close()


async def lookup_port(
    host: str, instance: str, timeout_ms: int, *, port: int | None = None, sender: Any = None
) -> int:
    """The instance's TCP port, from one request to the first checked address of `host`."""
    if not instance or len(instance) > MAX_INSTANCE or not instance.isascii():
        raise SqlError("connect", "instance_not_found", "invalid instance name")
    port = port or PORT
    addrs = await connect.addresses(host, port)
    try:
        data = await (sender or send)(addrs[0], port, request(instance), timeout_ms / 1000)
    except (TimeoutError, OSError):
        raise SqlError("connect", "browser_no_answer", "the SQL Browser did not answer") from None
    return parse(data, instance)
