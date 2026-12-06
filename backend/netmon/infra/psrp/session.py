"""[infra-S6] S6-07 the collector session of source `psrp` and the executor of `mgmt_cmdlet`
(architecture § IT.11.6, IT.11.7; NL-1, NL-2, NL-3, NL-4).

A `psrp` job belongs to the **organisation device**; its credential is the organisation's
effective `psrp` credential (Kerberos only). No connection is ever made to the organisation
device's own host: the runspace is opened on **one member server**.

**The member servers** come with the job, built by the runtime from the `member_of` (source
`ldap`) relations — the NL-1 gate: the stored secret goes only to Exchange server devices that
are members of this organisation. Each `mgmt_cmdlet` query's fields carry
`servers: [{"device_id", "name", "host"}]` in the organisation's server order (servers in
their retry pause already left out) and `for_each_member: bool`.

**Session discipline** (one pass = one job): `prepare_job` opens one runspace pool on the
first member that answers — a connect / TLS / auth / timeout failure moves to the next at once
and is recorded in `server_failures` (the runtime pauses that server for
`infra_exchange_psrp_server_retry_s`); every query of the job runs in it; after the job's last
query (also on any error) the pool is closed with `Delete` of our shell.

Runs are recorded by allow-list ref and parameter count only (`runs`), never values (NL-3).
Collector code: no database."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from netmon.infra.collector.interface import (
    CollectFailure,
    DeviceRef,
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    clip_message,
)
from netmon.infra.psrp import catalog
from netmon.infra.psrp.client import NotInstalled, PsrpError, Runspace

SERVER_FIELDS = ("device_id", "name", "host")
MOVE_ON_REASONS = frozenset(
    {
        "refused",
        "unreachable",
        "timeout",
        "tls",
        "auth_failed",
        "endpoint_not_found",
        "clock_skew",
        "runspace_refused",
    }  # fmt: skip
)


@dataclass(frozen=True)
class PsrpLimits:
    operation_timeout_s: float = 60.0
    max_objects: int = 5000
    max_chars: int = 1024
    https_only: bool = True
    response_max_bytes: int = 4_194_304
    max_envelope_bytes: int = 512_000

    @classmethod
    def of(cls, ctx: ExecCtx | None) -> PsrpLimits:
        if ctx is None:
            return cls()
        return cls(
            operation_timeout_s=float(getattr(ctx, "psrp_operation_timeout_s", 60.0)),
            max_objects=max(
                1, min(int(getattr(ctx, "psrp_max_objects", 5000)), int(ctx.query_max_rows))
            ),  # fmt: skip
            max_chars=int(ctx.cell_max_chars),
            https_only=bool(getattr(ctx, "exchange_psrp_https_only", True)),
            response_max_bytes=int(ctx.response_max_bytes),
            max_envelope_bytes=int(getattr(ctx, "winrm_max_envelope_bytes", 512_000)),
        )


@dataclass(frozen=True)
class Server:
    device_id: int
    name: str
    host: str


def servers_of(fields: Mapping[str, Any]) -> list[Server]:
    out: list[Server] = []
    for s in fields.get("servers") or []:
        try:
            out.append(Server(int(s["device_id"]), str(s["name"]), str(s["host"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _psrp_error(exc: Exception) -> PsrpError:
    """A transport / auth / client failure as `PsrpError(step, reason)`."""
    from netmon.infra.winrm import auth as wauth
    from netmon.infra.winrm import kerberos
    from netmon.infra.winrm.wsman import WsmanError

    if isinstance(exc, PsrpError):
        return exc
    if isinstance(exc, wauth.AuthRefused):
        return PsrpError(exc.step, exc.reason, str(exc), exc.message_he)
    if isinstance(exc, kerberos.KerberosError):
        return PsrpError("auth", exc.reason, exc.message, exc.message_he)
    if isinstance(exc, WsmanError):
        if exc.step == "connect" or exc.reason in ("refused", "unreachable"):
            return PsrpError("connect", exc.reason or "unreachable", exc.message)
        if exc.status == "auth_failed" or exc.reason == "auth_failed":
            return PsrpError("auth", "auth_failed", exc.message, exc.message_he)
        if exc.reason == "endpoint_not_found":
            return PsrpError("connect", "endpoint_not_found", exc.message)
        if exc.reason:  # a Kerberos reason keeps its own Hebrew ([infra-S6])
            return PsrpError("auth", exc.reason, exc.message, exc.message_he)
        if exc.status == "timeout":
            return PsrpError("connect", "timeout", exc.message)
        if "certificate" in exc.message.lower() or "tls" in exc.message.lower():
            return PsrpError("tls", "tls", exc.message)
        return PsrpError("runspace", "runspace_refused", exc.message)
    return PsrpError("connect", "unreachable", f"{type(exc).__name__}")


async def open_transport(server: Server, secret: Mapping[str, Any], limits: PsrpLimits) -> Any:
    """The shell transport to one member server's `/PowerShell/` endpoint: Kerberos only, HTTPS
    unless the protection is OFF (then HTTP with Kerberos message encryption)."""
    import httpx

    from netmon import __version__
    from netmon.infra.kinds import tlspin
    from netmon.infra.psrp import transport as tr
    from netmon.infra.winrm import auth as wauth
    from netmon.infra.winrm import wsman

    s = dict(secret)
    transport = str(s.get("transport") or "https")
    if transport == "http" and limits.https_only:
        raise PsrpError("tls", "https_required",
                        "the cmdlet connection must use HTTPS (setting "
                        "infra_exchange_psrp_https_only)")  # fmt: skip
    s["auth"] = "kerberos"  # Kerberos only (no NTLM, Basic or certificate)
    s["port"] = int(s.get("port") or tr.DEFAULT_PORT.get(transport, 443))
    s.pop("spn_host", None)
    policy = wauth.Policy(https_only=limits.https_only, ntlm_allowed=False)
    plan = wauth.plan(s, server.host, policy, ident=f"psrp-{server.device_id}")

    http = tlspin.client(
        s,
        follow_redirects=False,
        trust_env=False,
        headers={"User-Agent": f"NetworkMonitor/{__version__}"},
        limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
    )
    url = tr.endpoint_url(server.host, transport, s["port"])
    client = tr.ShellClient(http, url, None, plan.secrets, conn=plan.conn, encrypt=plan.encrypt,
                            headers=plan.headers)  # fmt: skip
    wl = wsman.Limits(
        max_envelope_bytes=limits.max_envelope_bytes,
        response_max_bytes=limits.response_max_bytes,
        timeout_s=limits.operation_timeout_s,
    )
    return tr.Transport(client, wl), http


# ------------------------------------------------------------------ the session
class PsrpSession:
    """One per (organisation device, `psrp`)."""

    # tests: replaces `open_transport` (an in-process server side)
    transport_factory: Any = None

    def __init__(self) -> None:
        self.device: DeviceRef | None = None
        self._secret: dict[str, Any] = {}
        self.limits = PsrpLimits()
        self.runspace: Runspace | None = None
        self.http: Any = None
        self.serving: Server | None = None
        self.remaining = 0
        self.auth_failed = False
        self.transport_failure: tuple[str, str, str] | None = None
        self.server_failures: dict[int, dict[str, str]] = {}  # device id -> {reason, step}
        self.runs: list[str] = []
        self.servers: list[Server] = []  # the job's member servers, in serving order
        # this job's failed servers: codes only (step, reason), never a message (NL-3)
        self.job_failures: list[dict[str, Any]] = []
        self.job_queries = 0
        self.privilege_report: dict[str, Any] | None = None
        self.privilege_checked: float | None = None

    def bind_job(self, job: Any) -> None:
        """The F0 sessions hook (before the privilege check): the job's member servers —
        `previous_facts["psrp"]["servers"]`, else the first query's `servers` — and its size."""
        facts = dict((job.previous_facts or {}).get("psrp") or {})
        servers = servers_of(facts) if facts.get("servers") else []
        if not servers and job.queries:
            servers = servers_of(job.queries[0].fields)
        self.servers = servers
        self.job_queries = len(job.queries)
        self.job_failures = []

    def apply_ctx(self, ctx: ExecCtx) -> None:
        self.limits = PsrpLimits.of(ctx)

    @property
    def account(self) -> str | None:
        return self._secret.get("username") or None

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        from netmon.infra.psrp import client

        if not client.installed():
            raise CollectFailure("the PSRP library is not installed", step="connect",
                                 cls="not_installed")  # fmt: skip
        s = dict(secret or {})
        if not s or not s.get("username") or not (s.get("password") or s.get("keytab")):
            raise CollectFailure("No cmdlet credentials", step="auth", cls="no_credentials")
        if s.get("transport") == "http" and self.limits.https_only:
            raise CollectFailure("the cmdlet connection must use HTTPS", step="tls",
                                 cls="https_required")  # fmt: skip
        self.device = device
        self._secret = s
        self.auth_failed = False

    async def _open_on(self, server: Server) -> Runspace:
        factory = type(self).transport_factory or open_transport
        made = await factory(server, self._secret, self.limits)
        transport, http = made if isinstance(made, tuple) else (made, None)
        self.http = http
        rs = Runspace(transport, account=self.account)
        try:
            await asyncio.wait_for(rs.open(), self.limits.operation_timeout_s)
        except BaseException:
            await self._close_runspace(rs)
            raise
        return rs

    async def open_pass(self, servers: list[Server]) -> Runspace:
        """The runspace on the first member that answers (raises `PsrpError` of the last)."""
        await self.end_pass()
        if not servers:
            raise PsrpError("connect", "refused", "no member server to connect to")
        last: PsrpError | None = None
        for server in servers:
            try:
                rs = await self._open_on(server)
            except NotInstalled as exc:
                raise PsrpError("connect", "not_installed", str(exc)) from None
            except TimeoutError:
                last = PsrpError("connect", "timeout", "the server did not open a session in time")
            except Exception as exc:  # noqa: BLE001 - classified below
                last = _psrp_error(exc)
                if last.reason not in MOVE_ON_REASONS:
                    self._fail(server, last)
                    raise last from None
            else:
                self.runspace, self.serving = rs, server
                self.server_failures.pop(server.device_id, None)
                return rs
            assert last is not None
            self._fail(server, last)
        assert last is not None
        if last.reason == "auth_failed":
            self.auth_failed = True
        self.transport_failure = (last.step, last.reason, last.message)
        raise last

    def _fail(self, server: Server, err: PsrpError) -> None:
        self.server_failures[server.device_id] = {"step": err.step, "reason": err.reason}
        self.job_failures.append(
            {"device_id": server.device_id, "name": server.name, "step": err.step,
             "reason": err.reason}
        )  # fmt: skip

    def take_facts(self, finished_at: str | None = None) -> dict[str, Any]:
        """`facts["psrp"]["server_failures"]`: `[{device_id, name, step, reason, at}]` of this
        job (`at` = the job's finish time); the runtime shows them and starts each server's
        retry pause (`infra_exchange_psrp_server_retry_s`)."""
        from datetime import UTC, datetime

        at = finished_at or datetime.now(UTC).isoformat().replace("+00:00", "Z")
        return {"psrp": {"server_failures": [{**f, "at": at} for f in self.job_failures]}}

    async def _close_runspace(self, rs: Runspace | None) -> None:
        if rs is not None:
            try:
                await asyncio.wait_for(rs.close(), 10)
            except Exception:  # noqa: BLE001, S110 - closing never fails a job
                pass
        if self.http is not None:
            try:
                await self.http.aclose()
            except Exception:  # noqa: BLE001, S110
                pass
            self.http = None

    async def end_pass(self) -> None:
        """Close the pass's runspace (Delete of our shell) — always."""
        rs, self.runspace = self.runspace, None
        if rs is not None:
            self.runs.extend(rs.runs)
        await self._close_runspace(rs)
        self.remaining = 0

    async def prepare_job(self, queries: list[ResolvedQuery], ctx: ExecCtx) -> None:
        self.apply_ctx(ctx)
        if not queries:
            return
        if self.runspace is not None:  # opened by this job's privilege check: one pass
            self.remaining = len(queries)
            return
        servers = self.servers or servers_of(queries[0].fields)
        try:
            await self.open_pass(servers)
        except PsrpError as exc:
            cls = "auth_failed" if exc.reason == "auth_failed" else exc.reason
            raise CollectFailure(exc.message, step=exc.step, cls=cls) from None
        self.remaining = len(queries)

    async def close(self) -> None:
        await self.end_pass()
        self._secret = {}


# ------------------------------------------------------------------ the executor
def _result(q: ResolvedQuery, started: float, status: str, rows: list | None = None,
            **kw: Any) -> QueryResult:  # fmt: skip
    return QueryResult(q.query_id, q.binding_id, status, rows=rows or [],  # type: ignore[arg-type]
                       duration_ms=int((time.perf_counter() - started) * 1000), **kw)  # fmt: skip


def specs_of(
    fields: Mapping[str, Any], servers: list[Server] | None = None
) -> list[tuple[str | None, catalog.CommandSpec]]:
    """[(member name or None, spec)] of one query (raises `catalog.CatalogError`)."""
    ref = str(fields.get("ref") or "")
    args = dict(fields.get("args") or {})
    entry = catalog.CATALOG.get(ref)
    if entry is None:
        raise catalog.CatalogError(f"{ref} is not an approved command")
    if fields.get("for_each_member"):
        if entry.member_param is None:
            raise catalog.CatalogError(f"ref {ref} takes no member parameter")
        return [
            (s.name, catalog.build(ref, {**args, entry.member_param: s.name}))
            for s in (servers_of(fields) or list(servers or []))
        ]
    return [(None, catalog.build(ref, args))]


async def run_query(session: PsrpSession, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    started = time.perf_counter()
    limits = PsrpLimits.of(ctx)
    try:
        try:
            specs = specs_of(q.fields, session.servers)
        except catalog.CatalogError as exc:
            return _result(q, started, "error", message=f"refused: {exc}")
        rs = session.runspace
        if rs is None:
            try:
                rs = await session.open_pass(session.servers or servers_of(q.fields))
            except PsrpError as exc:
                return _result(
                    q, started, "error", message=clip_message(f"{exc.step}: {exc.message}")
                )
        rows: list[dict[str, Any]] = []
        truncated = False
        missing = False
        errors: list[str] = []
        for member, spec in specs:
            try:
                r = await rs.run(spec, max_objects=limits.max_objects - len(rows),
                                 max_chars=limits.max_chars)  # fmt: skip
            except catalog.CatalogError as exc:
                return _result(q, started, "error", message=f"refused: {exc}")
            except PsrpError as exc:
                await session.end_pass()
                session.transport_failure = (exc.step, exc.reason, exc.message)
                return _result(
                    q, started, "error", message=clip_message(f"{exc.step}: {exc.message}")
                )
            for row in r.rows:
                if member is not None:
                    row = {**row, "server": member}
                rows.append(row)
            truncated = truncated or r.truncated
            missing = missing or r.missing
            errors.extend(r.errors)
            if len(rows) >= limits.max_objects:
                truncated = truncated or member is not None
                break
        label = specs[0][1].ref
        if missing:
            return _result(
                q, started, "denied", message=f"{label}: the account may not run this cmdlet"
            )
        if errors and not rows:
            return _result(q, started, "error", message=clip_message(f"{label}: {errors[0]}"))
        return _result(q, started, "ok", rows=rows, truncated=truncated)
    finally:
        if session.remaining > 0:
            session.remaining -= 1
            if session.remaining == 0:
                await session.end_pass()
