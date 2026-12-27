"""ICMP ping: icmplib unprivileged -> privileged -> system `ping` binary."""

from __future__ import annotations

import asyncio
import errno
import ipaddress
import logging
import re
import shutil
import subprocess
import sys

from netmon.poller.types import CheckContext, CheckResult

log = logging.getLogger("netmon.poller.ping")

_mode: str | None = None  # remembered working mode: "unprivileged" | "privileged" | "binary"


async def run(ctx: CheckContext) -> CheckResult:
    count = int(ctx.config.get("count", 4))
    timeout_ms = int(ctx.config.get("timeout_ms", 1000))
    size = int(ctx.config.get("packet_size", 56))
    try:
        rtts, sent, address = await _ping_addr(ctx.host, count, timeout_ms, size)
    except _ResolveError as exc:
        return CheckResult(False, f"Cannot resolve host: {exc}")
    except Exception as exc:  # noqa: BLE001
        return CheckResult(False, f"Ping failed: {exc}")
    res = result_from_rtts(rtts, sent)
    res.new_state = resolved_state(ctx.host, address)
    return res


def literal_ip(host: str) -> str | None:
    """`host` as a normalized IP address when it is one (brackets and a zone kept out)."""
    try:
        return str(ipaddress.ip_address(host.strip().strip("[]")))
    except ValueError:
        return None


def resolved_state(host: str, address: str | None) -> dict[str, str] | None:
    """[1.10 NET-251] The ping sensor's `state` for a device monitored by NAME: the address the
    check itself resolved the name to (`resolved_address`, normalized) and the name it came from
    (`resolved_from`: a later host change makes it stale). No lookup of its own: icmplib's (or
    the system ping's) resolution of this check. None (state kept as it is) for an IP host or
    when no address is known (e.g. the name did not resolve: the last one stays)."""
    if literal_ip(host) is not None or not address:
        return None
    ip = literal_ip(address)
    if ip is None:
        return None
    return {"resolved_address": ip, "resolved_from": host}


def result_from_rtts(rtts: list[float], sent: int) -> CheckResult:
    if sent <= 0 or not rtts:
        return CheckResult(False, "Host unreachable")
    loss = (sent - len(rtts)) / sent * 100.0
    avg = sum(rtts) / len(rtts)
    return CheckResult(True, "", {"latency_ms": round(avg, 3), "packet_loss_pct": round(loss, 2)})


def is_fd_exhaustion(exc: BaseException) -> bool:
    """EMFILE / ENFILE, also when icmplib wraps it in ICMPSocketError (message only)."""
    if isinstance(exc, OSError) and exc.errno in (errno.EMFILE, errno.ENFILE):
        return True
    text = str(exc)
    return "Too many open files" in text or "[Errno 24]" in text or "[Errno 23]" in text


class _ResolveError(Exception):
    pass


async def _ping(host: str, count: int, timeout_ms: int, size: int) -> tuple[list[float], int]:
    rtts, sent, _ = await _ping_addr(host, count, timeout_ms, size)
    return rtts, sent


async def _ping_addr(
    host: str, count: int, timeout_ms: int, size: int
) -> tuple[list[float], int, str | None]:
    """(RTTs, packets sent, the address pinged: the resolved one for a name, or None)."""
    global _mode
    import icmplib

    timeout = timeout_ms / 1000.0
    modes = [_mode] if _mode else ["unprivileged", "privileged", "binary"]
    last_exc: Exception | None = None
    for mode in modes:
        try:
            if mode == "binary":
                result = await _ping_binary_addr(host, count, timeout_ms, size)
            else:
                h = await icmplib.async_ping(
                    host,
                    count=count,
                    interval=0.2,
                    timeout=timeout,
                    payload_size=size,
                    privileged=(mode == "privileged"),
                )
                result = (list(h.rtts), h.packets_sent, getattr(h, "address", None))
            if _mode != mode:
                log.info("Ping uses %s mode", mode)
                _mode = mode
            return result
        except icmplib.NameLookupError as exc:
            raise _ResolveError(str(exc)) from exc
        except (icmplib.ICMPSocketError, PermissionError, OSError) as exc:
            if is_fd_exhaustion(exc):
                # transient (too many open files): never switch / remember another mode
                raise
            last_exc = exc
            if _mode == mode:
                _mode = None  # re-probe next time
                return await _ping_addr(host, count, timeout_ms, size)
            continue
    raise RuntimeError(str(last_exc) if last_exc else "no ping method available")


_TTL_RE = re.compile(r"ttl=", re.IGNORECASE)
_MS_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*ms", re.IGNORECASE)


def parse_ping_output(output: str) -> list[float]:
    """Parse RTTs from Linux / Windows ping output, independent of the UI language.

    A reply line is any line containing "TTL=" (Windows: "TTL=64", Linux: "ttl=64"); its RTT is
    the number in front of "ms" ("time=0.045 ms", "Zeit=3ms", "זמן<1ms" -> 1)."""
    rtts = []
    for line in output.splitlines():
        if not _TTL_RE.search(line):
            continue
        m = _MS_RE.search(line)
        if m is None:
            continue
        try:
            rtts.append(float(m.group(1).replace(",", ".")))
        except ValueError:
            continue
    return rtts


# the address the system ping resolved a name to: Linux / macOS "PING name (192.0.2.1) ...",
# "PING name(2001:db8::1 (2001:db8::1)) ..."; Windows "Pinging name [192.0.2.1] with ..."
_ADDR_RE = re.compile(r"^\s*PING\S*\s+\S+?\s*[(\[]([0-9A-Fa-f:.]+)", re.IGNORECASE | re.MULTILINE)


def parse_ping_address(output: str) -> str | None:
    m = _ADDR_RE.search(output)
    return literal_ip(m.group(1)) if m else None


async def _ping_binary(
    host: str, count: int, timeout_ms: int, size: int
) -> tuple[list[float], int]:
    rtts, sent, _ = await _ping_binary_addr(host, count, timeout_ms, size)
    return rtts, sent


async def _ping_binary_addr(
    host: str, count: int, timeout_ms: int, size: int
) -> tuple[list[float], int, str | None]:
    exe = shutil.which("ping")
    if not exe:
        raise OSError("system ping binary not found")
    if host.startswith("-"):
        raise _ResolveError("invalid host")
    if sys.platform.startswith("win"):
        args = [exe, "-n", str(count), "-w", str(timeout_ms), "-l", str(size), host]
    else:
        wait_s = max(1, round(timeout_ms / 1000))
        args = [exe, "-n", "-c", str(count), "-W", str(wait_s), "-i", "0.2", "-s", str(size), host]
    limit = count * (timeout_ms / 1000 + 0.3) + 5
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
    except NotImplementedError:
        # e.g. a SelectorEventLoop on Windows (uvicorn --reload): run it in a worker thread
        out = await asyncio.to_thread(_run_blocking, args, limit)
    else:
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=limit)
        except TimeoutError:
            proc.kill()
            raise
    text = out.decode(errors="replace")
    rtts = parse_ping_output(text)
    if not rtts and ("unknown host" in text.lower() or "could not find host" in text.lower()):
        raise _ResolveError(host)
    return rtts, count, parse_ping_address(text)


def _run_blocking(args: list[str], timeout: float) -> bytes:
    try:
        res = subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("ping timed out") from exc
    return res.stdout or b""


async def ping_once(host: str, timeout_ms: int) -> float | None:
    """One echo request with the same privileged/unprivileged/binary fallback as the sensor.
    Returns the RTT in ms, or None when there was no reply (or ping is unavailable)."""
    try:
        rtts, _ = await _ping(host, 1, timeout_ms, 56)
    except Exception:  # noqa: BLE001
        return None
    return round(rtts[0], 3) if rtts else None
