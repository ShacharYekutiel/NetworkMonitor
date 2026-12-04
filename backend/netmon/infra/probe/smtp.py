"""[infra-S6] S6-02 the SMTP probe (architecture § IT.11.3; NL-2, NL-3, NL-4).

**SMTP is never used to send mail.** This module can send exactly `EHLO`, `HELO`, `STARTTLS`
and `QUIT` (`COMMANDS`; `_send` refuses anything else before a byte is written) — never
`MAIL`, `RCPT`, `DATA`, `BDAT`, `AUTH`, `VRFY`, `EXPN`, `ETRN` or `RSET`. A static test asserts
the command set; the SMTP fake's log asserts it at run time.

Flow: read the 220 banner; `EHLO <our FQDN>` (`HELO` only after a 5xx to EHLO); when asked and
offered, `STARTTLS` + TLS (+ `EHLO` again for the capabilities over TLS); `QUIT`. The EHLO name
is this host's FQDN (`socket.getfqdn()`, never a user value). The banner and the replies are
**not stored** (NL-3): only `banner_ok`, `banner_ms`, `capabilities` (keywords only, ≤ 32),
`starttls_offered`, `tls_ok` and the certificate fields when TLS ran. Replies are read with a
line cap and a total cap (`infra_response_max_bytes`). Collector code: no database."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import re
import socket
import time
from dataclasses import dataclass, field
from typing import Any

from netmon.infra.probe import tcp, tls_cert
from netmon.infra.probe.tcp import Conn, ProbeError

COMMANDS = frozenset({"EHLO", "HELO", "STARTTLS", "QUIT"})  # NL-4: the complete set
NEVER = ("MAIL", "RCPT", "DATA", "BDAT", "AUTH", "VRFY", "EXPN", "ETRN", "RSET", "NOOP", "TURN")
LINE_MAX = 1000  # RFC 5321 reply line, with margin
LINES_MAX = 100
CAPS_MAX = 32
_HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,252})$")
_KEYWORD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")


@functools.lru_cache(maxsize=1)
def _fqdn_cached() -> str:
    name = socket.getfqdn()
    return name if _HOST_RE.match(name or "") else "localhost"


async def ehlo_name() -> str:
    """This host's FQDN (resolved once, off the event loop)."""
    return await asyncio.to_thread(_fqdn_cached)


@dataclass
class Reply:
    code: int
    lines: list[str] = field(default_factory=list)  # texts after the code (never stored)


class Dialog:
    """One SMTP client conversation limited to `COMMANDS`."""

    def __init__(self, conn: Conn, timeout: float, max_bytes: int) -> None:
        self.conn = conn
        self.timeout = timeout
        self.budget = max(1024, int(max_bytes))
        self.sent: list[str] = []  # verbs only (tests)

    async def send(self, verb: str, arg: str | None = None) -> None:
        if verb not in COMMANDS:  # NL-4: refused before a byte is written
            raise ProbeError("protocol", "refused", f"SMTP command {verb} is never sent")
        line = verb if arg is None else f"{verb} {arg}"
        if "\r" in line or "\n" in line:
            raise ProbeError("protocol", "refused", "invalid SMTP command")
        self.conn.writer.write(line.encode("ascii") + b"\r\n")
        self.sent.append(verb)
        try:
            await asyncio.wait_for(self.conn.writer.drain(), self.timeout)
        except TimeoutError:
            raise ProbeError("protocol", "timeout", "the SMTP server did not accept data") from None
        except (OSError, ConnectionError):
            raise ProbeError("protocol", "unreachable", "the connection was closed") from None

    async def reply(self) -> Reply:
        out = Reply(0)
        for _ in range(LINES_MAX):
            try:
                raw = await asyncio.wait_for(self.conn.reader.readline(), self.timeout)
            except TimeoutError:
                raise ProbeError("protocol", "timeout", "the SMTP server did not answer") from None
            except (OSError, ConnectionError, ValueError):
                raise ProbeError("protocol", "unreachable", "the connection was closed") from None
            if not raw:
                raise ProbeError("protocol", "unreachable", "the connection was closed")
            self.budget -= len(raw)
            if len(raw) > LINE_MAX + 2 or self.budget < 0:
                raise ProbeError("protocol", "too_large", "the SMTP reply is too large")
            text = raw.decode("ascii", "replace").rstrip("\r\n")
            if len(text) < 3 or not text[:3].isdigit():
                raise ProbeError("protocol", "protocol", "not an SMTP reply")
            out.code = int(text[:3])
            out.lines.append(text[4:])
            if len(text) == 3 or text[3] == " ":
                return out
            if text[3] != "-":
                raise ProbeError("protocol", "protocol", "not an SMTP reply")
        raise ProbeError("protocol", "too_large", "the SMTP reply is too long")

    async def command(self, verb: str, arg: str | None = None) -> Reply:
        await self.send(verb, arg)
        return await self.reply()

    async def quit(self) -> None:
        with contextlib.suppress(ProbeError):
            await self.command("QUIT")


def capabilities(reply: Reply) -> list[str]:
    """EHLO keywords only (the first word of each line after the greeting line), ≤ 32."""
    out: list[str] = []
    for line in reply.lines[1:]:
        word = line.split(" ", 1)[0].split("=", 1)[0].upper()
        if _KEYWORD_RE.match(word) and word not in out:
            out.append(word)
    return out[:CAPS_MAX]


async def _hello(d: Dialog) -> tuple[Reply, bool]:
    """EHLO, else HELO after a 5xx. (reply, extended)"""
    name = await ehlo_name()
    r = await d.command("EHLO", name)
    if 500 <= r.code < 600:
        return await d.command("HELO", name), False
    return r, True


async def probe(
    host: str, port: int, *, starttls: bool, timeout: float, max_bytes: int
) -> dict[str, Any]:
    """The `smtp` mode's row. Raises `ProbeError` when no connection could be made."""
    conn = await tcp.connect(host, port, timeout)
    d = Dialog(conn, timeout, max_bytes)
    row: dict[str, Any] = {
        "banner_ok": False,
        "banner_ms": None,
        "capabilities": None,
        "starttls_offered": False,
        "tls_ok": None,
    }
    try:
        started = time.monotonic()
        banner = await d.reply()
        row["banner_ms"] = int((time.monotonic() - started) * 1000)
        row["banner_ok"] = banner.code == 220
        if banner.code != 220:
            await d.quit()
            return row
        r, extended = await _hello(d)
        if r.code != 250:
            await d.quit()
            return row
        caps = capabilities(r) if extended else []
        row["starttls_offered"] = "STARTTLS" in caps
        if starttls and row["starttls_offered"]:
            r = await d.command("STARTTLS")
            if r.code != 220:
                row["tls_ok"] = False
                await d.quit()
                row["capabilities"] = ",".join(caps)
                return row
            try:
                chain = await tls_cert.handshake(conn, host, timeout)
            except ProbeError:
                row["tls_ok"] = False
                row["capabilities"] = ",".join(caps)
                return row
            row["tls_ok"] = True
            row.update(await tls_cert.fields_async(chain, host))
            r, extended = await _hello(d)
            if r.code == 250 and extended:
                caps = capabilities(r)
        row["capabilities"] = ",".join(caps) if caps else None
        await d.quit()
        return row
    finally:
        await conn.close()


async def starttls_chain(host: str, port: int, *, timeout: float, max_bytes: int) -> list[bytes]:
    """`tls_cert` with `starttls: smtp`: banner, EHLO, STARTTLS, the handshake, then QUIT.
    Raises `ProbeError` (`tls` / `starttls_not_offered` when the server does not offer it)."""
    conn = await tcp.connect(host, port, timeout)
    d = Dialog(conn, timeout, max_bytes)
    try:
        banner = await d.reply()
        if banner.code != 220:
            await d.quit()
            raise ProbeError("protocol", "protocol", f"SMTP banner code {banner.code}")
        r, extended = await _hello(d)
        if r.code != 250 or not extended or "STARTTLS" not in capabilities(r):
            await d.quit()
            raise ProbeError("tls", "starttls_not_offered", "the server does not offer STARTTLS")
        r = await d.command("STARTTLS")
        if r.code != 220:
            await d.quit()
            raise ProbeError("tls", "tls", f"STARTTLS refused (code {r.code})")
        chain = await tls_cert.handshake(conn, host, timeout)
        await d.quit()
        return chain
    finally:
        await conn.close()
