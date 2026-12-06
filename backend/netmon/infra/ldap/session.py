"""[infra-S6] S6-01 the collector session of source `ldap` and the executor of `ldap_read`
(architecture § IT.11.2, IT.11.4, IT.11.5).

The secret is the device's effective `ldap` credential as the runtime opens it (NL-1: the
runtime resolves it through `device_may_use` / `resolve_device`):
`{"source", "hosts" | "domain", "security", "port", "username", "password", "verify_tls",
"ca_pem", "pinned_sha256"}`. For `source: login_settings` the runtime hands the AD login
settings' own connection in the same fields (their servers or domain, security, TLS, the bind
name and password): this module never reads settings.

- **No connection to the device's own host** (the organisation device is for display): the
  connection goes only to the credential's `hosts`, or to the DNS-SRV result of its `domain`.
- `open` checks the credential (plain LDAP refused) and the targets' addresses (request time,
  NL-2); `prepare_job` connects (addresses checked again), binds and reads the RootDSE, so a
  connect / TLS / bind failure fails the whole job with its step (a refused bind counts for the
  F0 back-off: `auth_failed`); the queries of the job then run on that connection, which is
  unbound after the job's last query.
- A query never sends anything but a search (NL-4).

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
from netmon.infra.ldap import connect as lc
from netmon.infra.ldap import filter as lf
from netmon.infra.ldap import search as ls
from netmon.infra.ldap import srv

MAX_HOSTS = 4
NC_KEYS = {
    "domain": "defaultNamingContext",
    "configuration": "configurationNamingContext",
    "schema": "schemaNamingContext",
}


@dataclass(frozen=True)
class LdapLimits:
    page_size: int = 500
    timeout_s: float = 30.0
    max_rows: int = 5000
    cell_max_chars: int = 1024

    @classmethod
    def of(cls, ctx: ExecCtx | None) -> LdapLimits:
        if ctx is None:
            return cls()
        return cls(
            page_size=int(getattr(ctx, "ldap_page_size", 500)),
            timeout_s=float(getattr(ctx, "ldap_timeout_s", 30.0)),
            max_rows=int(ctx.query_max_rows),
            cell_max_chars=int(ctx.cell_max_chars),
        )


def _failure(err: lc.LdapError) -> CollectFailure:
    cls = "auth_failed" if err.reason == "bind_failed" else err.reason
    return CollectFailure(err.message, step=err.step, cls=cls)


def check_secret(secret: Mapping[str, Any]) -> tuple[str, lc.TlsPolicy]:
    """The credential's security and TLS policy (raises `LdapError`): LDAPS / StartTLS only,
    `verify_tls: false` only with a pin, a bind name and a password present."""
    security = str(secret.get("security") or "ldaps")
    if security not in lc.SECURITIES:
        raise lc.LdapError("tls", "plain_ldap_refused", "plain LDAP is not allowed")
    policy = lc.TlsPolicy.of(secret)
    policy.check()
    if not secret.get("username") or not secret.get("password"):
        raise lc.LdapError("bind", "no_credentials", "No directory credentials")
    hosts, domain = secret.get("hosts"), secret.get("domain")
    if not hosts and not domain:
        reason = (
            "login_settings_not_configured"
            if secret.get("source") == "login_settings"
            else "no_credentials"
        )
        raise lc.LdapError("connect", reason, "the credential names no directory server")
    if hosts and (not isinstance(hosts, list) or len(hosts) > MAX_HOSTS):
        raise lc.LdapError("connect", "no_credentials", "1-4 directory servers")
    return security, policy


async def targets_of(secret: Mapping[str, Any], timeout_s: float = 10.0) -> list[lc.Target]:
    """The credential's own servers (NL-1): its `hosts`, else the DNS-SRV result of its
    `domain`; port = the credential's, else 636 (LDAPS) / 389 (StartTLS)."""
    security = str(secret.get("security") or "ldaps")
    port = secret.get("port") or lc.DEFAULT_PORT.get(security, 636)
    hosts = [str(h).strip() for h in (secret.get("hosts") or []) if str(h).strip()]
    if not hosts and secret.get("domain"):
        try:
            hosts = await srv.lookup(str(secret["domain"]), timeout_s)
        except srv.SrvNotFound as exc:
            raise lc.LdapError("resolve", "srv_not_found", str(exc)) from None
    return [lc.Target(h, int(port)) for h in hosts[:MAX_HOSTS]]


async def connect_secret(secret: Mapping[str, Any], timeout_s: float) -> lc.Bound:
    """A bound connection for a credential (the connection test, the bind preview and the
    session). Raises `LdapError`."""
    security, policy = check_secret(secret)
    targets = await targets_of(secret, timeout_s)
    return await lc.connect(
        targets,
        security,
        policy,
        str(secret["username"]),
        str(secret["password"]),
        timeout_s,
    )


def base_of(fields: Mapping[str, Any], contexts: Mapping[str, str]) -> tuple[str, str]:
    """(absolute base DN, naming context) of a query (raises `LdapError` `read`)."""
    nc_name = str(fields.get("naming_context") or "")
    if nc_name == "rootdse":
        return "", ""
    key = NC_KEYS.get(nc_name)
    nc = contexts.get(key or "")
    if not nc:
        raise lc.LdapError("read", "not_present", f"the RootDSE names no {nc_name} naming context")
    return lf.absolute_base(fields.get("base") or [], nc), nc


class LdapSession:
    """One per (device, `ldap`): the credential and, during a job, one bound connection."""

    def __init__(self) -> None:
        self.device: DeviceRef | None = None
        self._secret: dict[str, Any] = {}
        self.limits = LdapLimits()
        self.bound: lc.Bound | None = None
        self.remaining = 0  # queries of the current job still to run on `bound`
        self.auth_failed = False
        self.transport_failure: tuple[str, str, str] | None = None
        self.security = "ldaps"
        self.policy = lc.TlsPolicy()

    def apply_ctx(self, ctx: ExecCtx) -> None:
        self.limits = LdapLimits.of(ctx)

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        s = dict(secret or {})
        if not s:
            raise CollectFailure("No directory credentials", step="bind", cls="no_credentials")
        self.device = device
        self._secret = s
        self.auth_failed = False
        try:
            self.security, self.policy = check_secret(s)
            targets = await targets_of(s, min(10.0, self.limits.timeout_s))
            await lc.check_targets(targets)  # request time (NL-2)
        except lc.LdapError as exc:
            raise _failure(exc) from None

    async def connect(self) -> lc.Bound:
        self.drop()
        try:
            targets = await targets_of(self._secret, min(10.0, self.limits.timeout_s))
            b = await lc.connect(
                targets,
                self.security,
                self.policy,
                str(self._secret["username"]),
                str(self._secret["password"]),
                self.limits.timeout_s,
            )
        except lc.LdapError as exc:
            if exc.reason == "bind_failed":
                self.auth_failed = True
            self.transport_failure = (exc.step, exc.reason, exc.message)
            raise
        self.transport_failure = None
        self.bound = b
        return b

    async def prepare_job(self, queries: list[ResolvedQuery], ctx: ExecCtx) -> None:
        self.apply_ctx(ctx)
        if not queries:
            return
        try:
            await self.connect()
        except lc.LdapError as exc:
            raise _failure(exc) from None
        self.remaining = len(queries)

    def drop(self) -> None:
        if self.bound is not None:
            self.bound.close()
        self.bound = None
        self.remaining = 0

    async def close(self) -> None:
        if self.bound is not None:
            await lc.in_thread(self.bound.close)
        self.bound = None


def _result(
    q: ResolvedQuery, started: float, status: str, rows: list | None = None, **kw: Any
) -> QueryResult:
    return QueryResult(
        q.query_id,
        q.binding_id,
        status,  # type: ignore[arg-type]
        rows=rows or [],
        duration_ms=int((time.perf_counter() - started) * 1000),
        **kw,
    )


async def run_query(session: LdapSession, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    started = time.perf_counter()
    limits = LdapLimits.of(ctx)
    f = q.fields
    try:
        attributes = [lf.check_name(a) for a in f.get("attributes") or []]
        filt = lf.build(
            None if f.get("naming_context") == "rootdse" else f.get("object_class"),
            list(f.get("filter") or []),
        )
    except lf.FilterError as exc:
        return _result(q, started, "error", message=f"the search cannot be built: {exc}")
    scope = "base" if f.get("naming_context") == "rootdse" else str(f.get("scope") or "sub")
    max_rows = max(1, min(int(f.get("max_rows") or limits.max_rows), limits.max_rows))
    try:
        b = session.bound or await session.connect()
    except lc.LdapError as exc:
        return _result(q, started, "error", message=clip_message(f"{exc.step}: {exc.message}"))
    try:
        base, nc = base_of(f, b.naming_contexts)
    except lc.LdapError as exc:
        _done(session)
        return _result(q, started, "not_present", message=exc.message)
    holder = lc.Holder()
    holder.set(b.conn)
    try:
        out = await lc.in_thread(
            lambda: ls.paged_search(
                b.conn,
                base,
                scope,
                filt,
                attributes,
                page_size=limits.page_size,
                time_limit=int(limits.timeout_s),
                max_rows=max_rows,
            )
        )
    except asyncio.CancelledError:
        holder.abort()
        session.bound = None
        raise
    if out.status == "error":
        session.drop()  # the connection is not trusted any more; the next job reconnects
        session.transport_failure = ("read", "unreachable", out.message or "the search failed")
        return _result(q, started, "error", message=out.message)
    _done(session)
    rows = [ls.row_of(e, attributes, nc, limits.cell_max_chars) for e in out.entries]
    return _result(
        q,
        started,
        out.status,
        rows=rows if out.status == "ok" else [],
        truncated=out.truncated,
        message=out.message,
    )


def _done(session: LdapSession) -> None:
    """After the job's last query the connection is unbound."""
    if session.remaining > 0:
        session.remaining -= 1
        if session.remaining == 0:
            session.drop()
