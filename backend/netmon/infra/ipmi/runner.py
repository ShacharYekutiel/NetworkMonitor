"""[1.11 stage E] The IPMI session: `ipmitool` over RMCP+ (`-I lanplus`), read commands only
(docs/design-1.11.md §13.2).

- `READ_COMMANDS` is the whole allow-list: `sdr elist full`, `chassis status`, `fru print 0`,
  `mc info`. `argv_for(command)` refuses anything else (`CommandRefused`) before a process
  starts — `chassis power …`, `chassis bootdev`, `raw`, `… set …`, `sol`, `user`, `lan set`
  can never be built, whatever a template or a request names.
- The password travels in the child's environment (`-E`, `IPMI_PASSWORD`), never on the command
  line or in a log; the privilege level asked for is `USER` (`-L USER`: an account with only
  the User privilege reads every command here).
- Cipher suite from the credential (3, 8, 12 or 17; 0 is refused at save); timeout, retries and
  the number of `ipmitool` processes at once are settings (`infra_ipmi_*`).
- Without `ipmitool` on the server the kind is "not installed" (the Docker image has it)."""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx

READ_COMMANDS: dict[str, tuple[str, ...]] = {
    "sdr": ("sdr", "elist", "full"),
    "chassis": ("chassis", "status"),
    "fru": ("fru", "print", "0"),
    "mc": ("mc", "info"),
}
ALLOWED_CIPHERS = (3, 8, 12, 17)
PROGRAM = "ipmitool"
_SEMAPHORE: asyncio.Semaphore | None = None
_SEMAPHORE_SIZE = 0


class CommandRefused(ValueError):  # noqa: N818 - a contract name
    """Not one of the read commands: never run."""


class IpmiFailed(Exception):
    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status


def installed() -> bool:
    return shutil.which(PROGRAM) is not None


# Windows: a child started without SYSTEMROOT cannot open sockets (Winsock), so these two are
# passed through there; nothing else of the server's environment reaches ipmitool.
_WINDOWS_PASS_THROUGH = ("SYSTEMROOT", "WINDIR")


def child_env(password: str, *, windows: bool | None = None) -> dict[str, str]:
    """The ipmitool child's whole environment: PATH, LANG=C and the password (`-E`)."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "C",
        "IPMI_PASSWORD": password,
    }
    if os.name == "nt" if windows is None else windows:
        for name in _WINDOWS_PASS_THROUGH:
            value = os.environ.get(name)
            if value:
                env[name] = value
    return env


def sub_command(command: str) -> tuple[str, ...]:
    sub = READ_COMMANDS.get(command) if isinstance(command, str) else None
    if sub is None:
        raise CommandRefused(f"not an IPMI read command: {str(command)[:60]}")
    return sub


def argv_for(command: str, host: str, secret: Mapping[str, Any], ctx: ExecCtx) -> list[str]:
    """The full `ipmitool` argument list (no password in it)."""
    sub = sub_command(command)
    raw = secret.get("cipher_suite")
    suite = 17 if raw is None else int(raw)
    if suite not in ALLOWED_CIPHERS:
        raise CommandRefused(f"cipher suite {suite} is not allowed")
    user = str(secret.get("username") or "")
    if not user or any(c in user for c in "\0\n\r"):
        raise CollectFailure("No IPMI credentials", step="auth", cls="no_credentials")
    host = host.strip("[]")
    if not host or host.startswith("-") or any(c.isspace() for c in host):
        raise CommandRefused(f"not a host name: {host[:60]}")
    return [
        PROGRAM, "-I", "lanplus", "-H", host, "-p", str(int(secret.get("port") or 623)),
        "-U", user, "-E", "-C", str(suite), "-L", "USER",
        "-N", str(max(1, int(ctx.ipmi_timeout_s))), "-R", str(max(0, int(ctx.ipmi_retries))),
        *sub,
    ]  # fmt: skip


def _semaphore(size: int) -> asyncio.Semaphore:
    global _SEMAPHORE, _SEMAPHORE_SIZE
    size = max(1, int(size))
    if _SEMAPHORE is None or _SEMAPHORE_SIZE != size:
        _SEMAPHORE = asyncio.Semaphore(size)
        _SEMAPHORE_SIZE = size
    return _SEMAPHORE


def _status_of(stderr: str) -> tuple[str, str]:
    """(QueryResult status, message) from ipmitool's error text (never the password: it is
    not on the command line and ipmitool does not print it)."""
    low = stderr.lower()
    if "unauthorized name" in low or "rakp 2 hmac is invalid" in low or "invalid user" in low:
        return "denied", "the BMC refused the login"
    if "invalid authentication algorithm" in low or "invalid integrity" in low:
        return "error", "the BMC does not offer this cipher suite (choose another one)"
    if "insufficient privilege" in low:
        return "denied", "the BMC account may not run this read command"
    if "unable to establish" in low:
        # ipmitool says no more for a wrong password, a wrong cipher suite or no answer:
        # not counted as a refused login (the back-off must not pause a BMC that is down)
        return "error", (
            "no RMCP+ session (a wrong user name or password, a cipher suite the BMC does not "
            "offer, IPMI over LAN off, or no answer)"
        )
    if "not supported" in low or "invalid command" in low:
        return "not_present", "the BMC does not support this command"
    if "no response" in low or "timeout" in low:
        return "timeout", "no answer from the BMC"
    lines = [x for x in stderr.strip().splitlines() if "hpm.x" not in x.lower()]
    return "error", lines[-1][:300] if lines else "ipmitool failed"


class IpmiSession:
    def __init__(self) -> None:
        self.device: DeviceRef | None = None
        self.ctx = ExecCtx()
        self._secret: dict[str, Any] = {}
        self.auth_failed = False
        self.runs: list[tuple[str, ...]] = []  # sub-commands run (tests; no secret)

    def apply_ctx(self, ctx: ExecCtx) -> None:
        self.ctx = ctx

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        if not installed():
            raise CollectFailure(
                "Collector not installed: ipmitool", step="connect", cls="not_installed"
            )
        s = dict(secret or {})
        if not s.get("username") or not s.get("password"):
            raise CollectFailure("No IPMI credentials", step="auth", cls="no_credentials")
        self.device = device
        self._secret = s

    async def run(self, command: str) -> str:
        assert self.device is not None
        argv = argv_for(command, self.device.host, self._secret, self.ctx)
        env = child_env(str(self._secret.get("password") or ""))
        budget = float(self.ctx.ipmi_timeout_s) * (int(self.ctx.ipmi_retries) + 1) + 5
        async with _semaphore(self.ctx.ipmi_max_processes):
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            self.runs.append(READ_COMMANDS[command])
            try:
                out, err = await asyncio.wait_for(proc.communicate(), budget)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                raise IpmiFailed("timeout", f"no answer within {budget:g} s") from None
        limit = max(1024, int(self.ctx.response_max_bytes))
        if len(out) > limit:
            raise IpmiFailed("error", f"the answer is larger than {limit} bytes")
        if proc.returncode != 0:
            status, msg = _status_of(err.decode("utf-8", "replace"))
            if status == "denied" and "login" in msg:
                self.auth_failed = True  # an explicit refusal only
            raise IpmiFailed(status, msg)
        return out.decode("utf-8", "replace")

    async def close(self) -> None:
        self._secret = {}
