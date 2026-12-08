"""[infra-S6] S6-07 the PSRP client: a psrpcore runspace pool driven over our WS-Man shell
transport (architecture § IT.11.6; NL-3, NL-4).

**Command objects only.** Each run is one psrpcore pipeline of exactly one `Command(<cmdlet>)`
with named parameters, built from a `catalog.CommandSpec` that passed `catalog.check`; right
before the pipeline is sent `assert_pipeline` checks it again: one command, `is_script` false,
a cmdlet of the allow-list, the spec's parameters exactly. There is no script text anywhere
(static test).

The source review of psrpcore 0.3.1 (S6-D1) is binding here, each point with a test:
1. psrpcore logs every decoded PSRP message at DEBUG (cmdlet names, parameters, returned
   names): `pin_logging` holds the whole `psrpcore` logger tree at WARNING whatever the root
   level is (applied at import and before every pass).
2. No script: see above.
3. The runspace pool gets **no application arguments** (they would appear in
   `$PSSenderInfo`) and the default null host (no prompts).
4. A server `PublicKeyRequest` is unexpected (we never send a SecureString): it is refused
   with a logged reason and **no key is generated** (`_RefusingPool`).
5. psrpcore's `InformationRecord.create()`, `ClixmlOutput`, `SecureString` / DPAPI helpers are
   never called (they read the local user / host / pid).
6. Each answer is size-capped by the transport before any XML parsing; every decoded stream
   chunk is scanned for DOCTYPE / ENTITY (`clixml.scan`) before psrpcore parses it.

Only this module and `clixml.py` import psrpcore, lazily (`NotInstalled` otherwise)."""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

from netmon.infra.psrp import catalog, clixml

log = logging.getLogger("netmon.infra.psrp")

PSRPCORE_LOGGERS = ("psrpcore",)
FRAGMENT_MAX = 32_768  # bytes of one PSRP payload per WS-Man Send / Command
RECEIVE_ROUNDS_MAX = 10_000
SANITIZED_MAX = 300


class NotInstalled(Exception):  # noqa: N818 - the contract's name (`not_installed`)
    pass


class PsrpError(Exception):
    """A failed step (`connect`, `tls`, `auth`, `runspace`, `commands`, `query`) with a reason
    (api.md `psrp_error` reasons). Messages are ours or sanitised (NL-3)."""

    def __init__(self, step: str, reason: str, message: str, message_he: str | None = None) -> None:
        super().__init__(message)
        self.step, self.reason, self.message = step, reason, message
        self.message_he = message_he  # [infra-S6] a Kerberos failure's Hebrew (else conntest's)


# ------------------------------------------------------------------ 1. logging pin (NL-3)
def pin_logging() -> None:
    """Hold every psrpcore logger at WARNING, whatever the root level (DEBUG would log the
    full decoded PSRP XML)."""
    manager = logging.Logger.manager
    for name in list(manager.loggerDict):
        if any(name == p or name.startswith(p + ".") for p in PSRPCORE_LOGGERS):
            lg = logging.getLogger(name)
            if lg.level == logging.NOTSET or lg.level < logging.WARNING:
                lg.setLevel(logging.WARNING)
    for p in PSRPCORE_LOGGERS:
        lg = logging.getLogger(p)
        if lg.level == logging.NOTSET or lg.level < logging.WARNING:
            lg.setLevel(logging.WARNING)


pin_logging()


def _psrpcore() -> Any:
    try:
        import psrpcore
    except ImportError:
        raise NotInstalled("the PSRP library (psrpcore) is not installed") from None
    pin_logging()  # the submodule loggers exist now
    return psrpcore


def installed() -> bool:
    try:
        _psrpcore()
    except NotInstalled:
        return False
    return True


# ------------------------------------------------------------------ sanitising (NL-3)
_QUOTED = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"")
_NUMBER = re.compile(r"(?<![A-Za-z_])\d+(?:\.\d+)?")


def sanitize(text: str, keep: Iterable[str] = ()) -> str:
    """A server text without its literals (quoted text and numbers → `?`; the account name is
    kept), whitespace collapsed, ≤ 300 characters."""
    keeps = {k for k in keep if k}

    def quoted(m: re.Match[str]) -> str:
        return m.group(0) if m.group(0)[1:-1] in keeps else "?"

    out = _QUOTED.sub(quoted, str(text))
    out = _NUMBER.sub("?", out)
    return " ".join(out.split())[:SANITIZED_MAX]


# ------------------------------------------------------------------ the transport interface
class ShellTransport(Protocol):
    """The WS-Man shell operations (transport.py): the shell is our session object, created and
    deleted by us; nothing else on the server is created or changed."""

    async def create(self, creation: bytes) -> None: ...

    async def command(self, command_id: uuid.UUID, arguments: bytes) -> None: ...

    async def send(self, data: bytes, command_id: uuid.UUID | None) -> None: ...

    async def receive(self, command_id: uuid.UUID | None) -> tuple[list[bytes], bool]: ...

    async def signal(self, command_id: uuid.UUID) -> None: ...

    async def delete(self) -> None: ...


# ------------------------------------------------------------------ 3. / 4. the pool
def make_pool() -> Any:
    """A client runspace pool with no application arguments and the default null host, which
    refuses a server's session-key request (finding 4)."""
    p = _psrpcore()

    class _RefusingPool(p.ClientRunspacePool):  # type: ignore[misc, name-defined]
        def _process_PublicKeyRequest(self, event: Any) -> None:  # noqa: N802 - psrpcore's name
            log.warning(
                "The Exchange server asked for a session key; refused (no secure string is "
                "ever sent, so no key is generated)"
            )
            raise PsrpError("runspace", "runspace_refused", "unexpected session-key request")

        def exchange_key(self) -> None:  # never: no key is generated
            raise PsrpError("runspace", "runspace_refused", "a session key is never exchanged")

    return _RefusingPool(application_arguments=None, host=None)


def _drain(pool: Any) -> list[tuple[bytes, Any]]:
    """Every pending outgoing payload: [(data, pipeline id)]."""
    out: list[tuple[bytes, Any]] = []
    while True:
        payload = pool.data_to_send(FRAGMENT_MAX)
        if payload is None:
            return out
        out.append((bytes(payload.data), payload.pipeline_id))


class _Feeder:
    """Scans and feeds received chunks into the pool (DOCTYPE / ENTITY refused first)."""

    def __init__(self, pool: Any) -> None:
        self.pool = pool
        self.tail = b""

    def feed(self, chunk: bytes, pipeline_id: Any) -> None:
        p = _psrpcore()
        try:
            clixml.scan(self.tail + chunk)
        except clixml.ClixmlRefused as exc:
            raise PsrpError("query", "error", str(exc)) from None
        self.tail = chunk[-32:]
        self.pool.receive_data(p.PSRPPayload(chunk, p.StreamType.default, pipeline_id))


# ------------------------------------------------------------------ 2. the send-time check
def assert_pipeline(ps: Any, spec: catalog.CommandSpec) -> None:
    """Right before a pipeline is sent: exactly one command, not a script, the allow-listed
    cmdlet, exactly the spec's parameters. Raises `catalog.CatalogError` (nothing is sent)."""
    catalog.check(spec)
    cmds = list(getattr(ps.metadata, "commands", []) or [])
    if len(cmds) != 1:
        raise catalog.CatalogError("a pipeline holds exactly one command")
    c = cmds[0]
    if getattr(c, "is_script", True) is not False:
        raise catalog.CatalogError("script text is never sent")
    if c.command_text != spec.cmdlet or c.command_text not in catalog.ALLOWED_CMDLETS:
        raise catalog.CatalogError("not an approved command")
    if list(c.parameters) != [(n, v) for n, v in spec.parameters]:
        raise catalog.CatalogError("the parameters differ from the approved spec")


def build_pipeline(pool: Any, spec: catalog.CommandSpec) -> Any:
    p = _psrpcore()
    ps = p.ClientPowerShell(pool)  # the default null host
    cmd = p.Command(spec.cmdlet, is_script=False)
    for name, value in spec.parameters:
        cmd.parameters.append((name, value))
    ps.add_command(cmd)
    assert_pipeline(ps, spec)
    return ps


# ------------------------------------------------------------------ runs
@dataclass
class RunResult:
    spec: catalog.CommandSpec
    rows: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False
    errors: list[str] = field(default_factory=list)  # sanitised
    missing: bool = False  # the cmdlet is not available to the account (RBAC)
    state: str = "Completed"


_NOT_FOUND = ("CommandNotFoundException", "is not recognized as the name of a cmdlet")


class Runspace:
    """One opened runspace pool on one server over one shell (`ShellTransport`)."""

    def __init__(self, transport: ShellTransport, *, account: str | None = None) -> None:
        self.transport = transport
        self.account = account
        self.pool: Any = None
        self.created = False
        self.runs: list[str] = []  # labels of the runs (ref + parameter count), NL-3

    async def open(self) -> None:
        p = _psrpcore()
        pool = make_pool()
        pool.open()
        creation = b"".join(d for d, _pid in _drain(pool))
        await self.transport.create(creation)
        self.created = True
        self.pool = pool
        feeder = _Feeder(pool)
        for _ in range(RECEIVE_ROUNDS_MAX):
            if pool.state == p.types.RunspacePoolState.Opened:
                return
            if pool.state in (p.types.RunspacePoolState.Broken, p.types.RunspacePoolState.Closed):
                raise PsrpError("runspace", "runspace_refused", "the server refused the session")
            chunks, _done = await self.transport.receive(None)
            for c in chunks:
                feeder.feed(c, None)
            while (ev := pool.next_event()) is not None:
                if isinstance(ev, p.RunspacePoolStateEvent) and ev.state in (
                    p.types.RunspacePoolState.Broken,
                    p.types.RunspacePoolState.Closed,
                ):
                    raise PsrpError(
                        "runspace", "runspace_refused", "the server refused the session"
                    )
            for data, _pid in _drain(pool):
                await self.transport.send(data, None)
        raise PsrpError("runspace", "timeout", "the session did not open")

    async def run(
        self, spec: catalog.CommandSpec, *, max_objects: int, max_chars: int
    ) -> RunResult:
        p = _psrpcore()
        if self.pool is None:
            raise PsrpError("runspace", "runspace_refused", "the session is not open")
        ps = build_pipeline(self.pool, spec)
        ps.start()
        out = _drain(self.pool)
        assert_pipeline(ps, spec)  # once more, right before the first byte of the pipeline
        if not out:
            raise PsrpError("query", "error", "nothing to send")
        self.runs.append(spec.label())
        pid = ps.pipeline_id
        await self.transport.command(pid, out[0][0])
        for data, _p in out[1:]:
            await self.transport.send(data, pid)
        res = RunResult(spec)
        feeder = _Feeder(self.pool)
        finished = False
        try:
            for _ in range(RECEIVE_ROUNDS_MAX):
                chunks, done = await self.transport.receive(pid)
                for c in chunks:
                    feeder.feed(c, pid)
                while (ev := self.pool.next_event()) is not None:
                    if isinstance(ev, p.PipelineOutputEvent):
                        if len(res.rows) >= max_objects:
                            res.truncated = True
                            continue
                        res.rows.append(clixml.reduce(ev.data, spec.ref, max_chars))
                    elif isinstance(ev, p.ErrorRecordEvent):
                        text = _error_text(ev)
                        if any(n in text for n in _NOT_FOUND):
                            res.missing = True
                        res.errors.append(sanitize(text, [self.account or ""]))
                    elif isinstance(ev, p.PipelineStateEvent):
                        res.state = str(getattr(ev.state, "name", ev.state))
                        if res.state in ("Completed", "Failed", "Stopped"):
                            finished = True
                        if res.state == "Failed":
                            reason = _state_reason(ev)
                            if any(n in reason for n in _NOT_FOUND):
                                res.missing = True
                            if reason:
                                res.errors.append(sanitize(reason, [self.account or ""]))
                for data, _p in _drain(self.pool):
                    await self.transport.send(data, pid)
                if finished or done:
                    break
            else:
                raise PsrpError("query", "timeout", "the command did not finish")
        finally:
            if not finished:
                try:
                    await self.transport.signal(pid)
                except Exception:  # noqa: BLE001, S110 - best effort; the shell is deleted anyway
                    pass
            self.pool.pipeline_table.pop(pid, None)
        return res

    async def close(self) -> None:
        """Always: our shell is deleted (closing our own session object)."""
        if self.created:
            self.created = False
            await self.transport.delete()


def _record_text(rec: Any) -> str:
    """An ErrorRecord's exception text, category reason and error id (sanitised by the caller)."""
    if rec is None:
        return ""
    parts: list[str] = []
    try:
        exc = getattr(rec, "Exception", None)
        msg = getattr(exc, "Message", None) if exc is not None else None
        parts.append(str(msg if msg is not None else exc or ""))
        parts.append(str(getattr(getattr(rec, "CategoryInfo", None), "Reason", "") or ""))
        parts.append(str(getattr(rec, "FullyQualifiedErrorId", "") or ""))
    except Exception:  # noqa: BLE001
        return "error record"
    return " ".join(x for x in parts if x and x != "None")


def _error_text(ev: Any) -> str:
    try:
        return _record_text(ev.record) or "error record"
    except Exception:  # noqa: BLE001
        return "error record"


def _state_reason(ev: Any) -> str:
    try:
        return _record_text(ev.reason)
    except Exception:  # noqa: BLE001
        return ""
