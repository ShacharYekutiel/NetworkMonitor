"""[1.11 stage E] The SSH session of the Linux collector (docs/design-1.11.md §13.2 / §13.3).

- **Login**: the device's `ssh` credential (the config backup's kind): a private key (default) or
  a password, both decrypted only inside the collector (`netmon.infra.credentials.open_handle`).
  No agent, no agent / X11 / port forwarding, no `~/.ssh/config`, no keyboard-interactive prompt
  beyond the password.
- **Host key**: checked during the key exchange, before authentication, against the device's
  pinned key (`ssh_host_keys`, the same pin config backup keeps). No pin yet: trust on first use —
  the key is accepted and reported in the job's facts (`ssh_host_key`, the runtime pins it). A
  different key, or a pin in state `changed`: refused (`host_key` / `host_key_changed`), nothing
  is sent; an admin accepts the new key on Config backups, as for the backup.
- **Commands**: exec channel only (no shell, no PTY), only argvs of the catalog
  (`netmon.infra.linux.catalog.command_line` refuses anything else before a byte is sent); the
  output is cut at `infra_response_max_bytes`; each command runs under
  `infra_ssh_command_timeout_s`.

Collector code: no database (import rule). Never logs a credential or an output."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx
from netmon.infra.linux import catalog

log = logging.getLogger("netmon.infra.linux")
logging.getLogger("asyncssh").setLevel(logging.WARNING)


class CommandFailed(Exception):
    """A catalog command ran but answered with an error (exit status, stderr's first line)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def key_info(key: Any) -> dict[str, str]:
    pub = key.export_public_key("openssh")
    if isinstance(pub, bytes):
        pub = pub.decode("ascii", "replace")
    return {
        "algorithm": str(key.get_algorithm()),
        "fingerprint": str(key.get_fingerprint("sha256")),
        "public_key": " ".join(pub.strip().split()[:2]),
    }


def host_key_decision(
    pinned: Mapping[str, Any] | None, presented: Mapping[str, str]
) -> tuple[bool, str]:
    """(accepted, why) — pure. `pinned`: `{algorithm, fingerprint, public_key, state}` or None."""
    if not pinned:
        return True, "first_use"
    if pinned.get("state") == "changed":
        return False, "changed"
    if str(pinned.get("public_key") or "") == presented["public_key"]:
        return True, "pinned"
    return False, "mismatch"


class LinuxSession:
    def __init__(self) -> None:
        self._conn: Any = None
        self._device: DeviceRef | None = None
        self._secret: dict[str, Any] = {}
        self._ctx = ExecCtx()
        self._facts: dict[str, Any] = {}
        self._pinned: Mapping[str, Any] | None = None
        self._bound = False  # the pinned key (or "none pinned") is known
        self.auth_failed = False

    def apply_ctx(self, ctx: ExecCtx) -> None:
        self._ctx = ctx

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        if not secret or not secret.get("username"):
            raise CollectFailure("No usable SSH credentials", step="auth", cls="no_credentials")
        if not secret.get("private_key") and not secret.get("password"):
            raise CollectFailure("No SSH key or password", step="auth", cls="no_credentials")
        self._device = device
        self._secret = dict(secret)

    async def prepare_job(self, queries: Sequence[Any], ctx: ExecCtx) -> None:
        """Connect once per pooled session (the facts of this job are registered by now)."""
        self._ctx = ctx
        if self._conn is None:
            await self._connect()

    def bind_job(self, job: Any) -> None:
        """The device's pinned host key travels in the job (plain data, no secret)."""
        self.bind_facts(job.previous_facts or {})

    def bind_facts(self, facts: Mapping[str, Any]) -> None:
        """`{"ssh_host_key": <pin> | None}` (a preview's runner passes the same). Without it the
        session never connects: a host key that cannot be checked is never trusted."""
        if "ssh_host_key" in facts:
            self._pinned = facts.get("ssh_host_key")
            self._bound = True

    def take_facts(self, finished: str) -> dict[str, Any]:
        out, self._facts = self._facts, {}
        return out

    async def _connect(self) -> None:
        import asyncssh

        assert self._device is not None
        s = self._secret
        seen: dict[str, Any] = {}
        if not self._bound:
            raise CollectFailure(
                "The SSH host key cannot be checked here (no pin context)",
                step="host_key",
                cls="host_key_unknown",
            )
        pinned = self._pinned

        class _Client(asyncssh.SSHClient):
            def validate_host_public_key(self, host: str, addr: str, port: int, key: Any) -> bool:
                info = key_info(key)
                ok, why = host_key_decision(pinned, info)
                seen.update(info=info, ok=ok, why=why)
                return ok

        client_keys: list[Any] = []
        if s.get("private_key"):
            try:
                client_keys = [asyncssh.import_private_key(s["private_key"], s.get("passphrase"))]
            except Exception:  # noqa: BLE001 - never the key material in a message
                raise CollectFailure(
                    "The SSH private key cannot be read", step="auth", cls="auth_failed"
                ) from None
        port = int(s.get("port") or 22)
        try:
            self._conn = await asyncio.wait_for(
                asyncssh.connect(
                    self._device.host,
                    port=port,
                    username=str(s["username"]),
                    password=s.get("password") or None,
                    client_keys=client_keys or None,
                    passphrase=None,
                    known_hosts=([], [], []),  # an empty trust list: every key reaches the check
                    agent_path=None,
                    agent_forwarding=False,
                    x11_forwarding=False,
                    config=None,
                    client_host_keysign=False,
                    connect_timeout=float(self._ctx.ssh_connect_timeout_s),
                    login_timeout=float(self._ctx.ssh_connect_timeout_s),
                    preferred_auth=("publickey,password" if client_keys else "password"),
                    client_factory=_Client,
                ),
                float(self._ctx.ssh_connect_timeout_s) + 5,
            )
        except asyncssh.HostKeyNotVerifiable:
            info = seen.get("info") or {}
            self._facts["ssh_host_key"] = {**info, "changed": True}
            raise CollectFailure(
                f"The SSH host key changed ({info.get('algorithm')} {info.get('fingerprint')}); "
                "accept the new key on the device page or on Config backups",
                step="host_key",
                cls="host_key_changed",
            ) from None
        except asyncssh.PermissionDenied:
            self.auth_failed = True
            raise CollectFailure("SSH login refused", step="auth", cls="auth_failed") from None
        except TimeoutError:
            raise CollectFailure(
                f"No SSH answer from {self._device.host}:{port}", step="connect", cls="timeout"
            ) from None
        except ConnectionRefusedError:
            raise CollectFailure(
                f"Connection refused by {self._device.host}:{port}",
                step="connect",
                cls="refused",
            ) from None
        except (OSError, asyncssh.Error) as exc:
            raise CollectFailure(
                f"Cannot connect over SSH: {type(exc).__name__}", step="connect", cls="unreachable"
            ) from None
        if seen.get("why") == "first_use":
            self._facts["ssh_host_key"] = {**seen["info"], "pin": True}

    async def run(self, argv: Sequence[str]) -> str:
        """The text output of one catalog command. Raises catalog.CommandRefused for any argv
        outside the catalog (nothing is sent), CommandFailed for a non-zero exit."""
        line = catalog.command_line(tuple(argv))  # the second check: before any channel opens
        if self._conn is None:
            await self._connect()
        limit = max(1024, int(self._ctx.response_max_bytes))
        proc = await self._conn.create_process(
            line, term_type=None, encoding="utf-8", errors="replace", stdin=None
        )
        chunks: list[str] = []
        size = 0
        try:
            async with asyncio.timeout(float(self._ctx.ssh_command_timeout_s)):
                while True:
                    part = await proc.stdout.read(65536)
                    if not part:
                        break
                    size += len(part)
                    if size > limit:
                        raise CommandFailed(-1, f"the output is larger than {limit} bytes")
                    chunks.append(part)
                err = await proc.stderr.read(4096)
                await proc.wait()
        finally:
            proc.close()
        status = proc.exit_status
        if status not in (0, None):
            first = (err or "").strip().splitlines()[:1]
            raise CommandFailed(int(status), first[0][:200] if first else f"exit status {status}")
        return "".join(chunks)

    async def close(self) -> None:
        if self._conn is not None:
            conn, self._conn = self._conn, None
            conn.close()
            try:
                await asyncio.wait_for(conn.wait_closed(), 5)
            except Exception:  # noqa: BLE001, S110 - closing never fails
                pass
