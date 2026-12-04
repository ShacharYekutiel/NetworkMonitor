"""[infra-S5] `SqlSession` (one per (device, `db`)) and the executor of `sql_query`
(architecture § IT.10.3, IT.10.5, IT.10.6). Collector code: no database.

- **One connection per query** (IT.10.5 (4)): connect (NL-2: the egress-checked addresses,
  again at connect), TLS checked before LOGIN7, login with `ApplicationIntent=ReadOnly`; then
  our session settings as their own batch — `SET NOCOUNT ON; SET LOCK_TIMEOUT <ms>;
  SET DEADLOCK_PRIORITY LOW;` — and, for a query with a database, `USE [<db>];`; then the one
  catalog statement; then the connection is closed. The session object itself holds no
  connection between queries, only the target and the credential.
- **The checker runs again on the exact text sent** (IT.10.5 (2)), as the last step before the
  driver writes it; a refusal never reaches the socket.
- Caps: rows ≤ min(the query's `max_rows`, `infra_query_max_rows`) (`truncated`), cells
  ≤ 1 KiB; statement timeout `infra_sql_statement_timeout_s` (also the socket timeout).
- `prepare_job` opens the job's first connection, so a connect / TLS / login failure fails the
  whole job with its step (a login refusal counts for the F0 back-off: `auth_failed`) and is
  never repeated by the next query of the job.
- NL-3: messages name steps and server error numbers; server texts are sanitised (`sanitize`:
  quoted text and numbers cut, the login name kept, ≤ 300 characters); statements are named by
  their query id; the connection parameters are never formatted.

Blocking driver work runs in `client.in_thread` (bounded), never on the event loop."""

from __future__ import annotations

import asyncio
import datetime as dt
import re
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from netmon.infra import sqlcheck
from netmon.infra.collector.interface import (
    CollectFailure,
    DeviceRef,
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    clip_cell,
    clip_message,
)
from netmon.infra.kinds import sql_query
from netmon.infra.sql import browser, client, connect
from netmon.infra.sql.client import SqlError
from netmon.infra.sql.tls import TlsPolicy, TlsRefused, check_policy

DEFAULT_PORT = 1433
LOGIN_TIMEOUT_S = 15.0
SANITIZED_MAX = 300
SECRET_FIELDS = ("password",)

# server error numbers → query status
DENIED_NUMBERS = frozenset({229, 230, 262, 297, 300, 916, 15247, 15151})
NOT_PRESENT_NUMBERS = frozenset({207, 208, 911, 2812, 4060, 40515})
TIMEOUT_NUMBERS = frozenset({1222})  # lock request time out (our LOCK_TIMEOUT)


# ------------------------------------------------------------------ NL-3 sanitising
_QUOTED = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"|\[[^\]]*\]")
_NUMBER = re.compile(r"(?<![A-Za-z_])\d+(?:\.\d+)?")


def sanitize(text: str, login: str | None = None) -> str:
    """A server text without its literals: quoted text and numbers become `?` (the login name
    is kept where it is quoted), whitespace collapsed, ≤ 300 characters."""
    keep = (login or "").strip()

    def quoted(m: re.Match[str]) -> str:
        inner = m.group(0)[1:-1]
        return m.group(0) if keep and inner == keep else "?"

    out = _QUOTED.sub(quoted, str(text))
    out = _NUMBER.sub("?", out)
    return " ".join(out.split())[:SANITIZED_MAX]


def sanitizer(login: str | None) -> Callable[[str], str]:
    return lambda t: sanitize(t, login)


# ------------------------------------------------------------------ settings and target
@dataclass(frozen=True)
class SqlLimits:
    statement_timeout_s: float = 30.0
    lock_timeout_ms: int = 5000
    browser_timeout_ms: int = 2000
    max_rows: int = 5000
    cell_max_chars: int = 1024
    privilege_db_batch: int = 100
    ntlm_allowed: bool = False  # infra_ntlm_allowed (protection, default-deny)

    @classmethod
    def of(cls, ctx: ExecCtx | None) -> SqlLimits:
        if ctx is None:
            return cls()
        return cls(
            statement_timeout_s=float(getattr(ctx, "sql_statement_timeout_s", 30.0)),
            lock_timeout_ms=int(getattr(ctx, "sql_lock_timeout_ms", 5000)),
            browser_timeout_ms=int(getattr(ctx, "sql_browser_timeout_ms", 2000)),
            max_rows=int(ctx.query_max_rows),
            cell_max_chars=int(ctx.cell_max_chars),
            privilege_db_batch=int(getattr(ctx, "sql_privilege_db_batch", 100)),
            ntlm_allowed=bool(getattr(ctx, "winrm_ntlm_allowed", False)),
        )


def settings_batch(limits: SqlLimits) -> str:
    """IT.10.5 (4): our session settings, never template text."""
    ms = max(0, int(limits.lock_timeout_ms))
    return f"SET NOCOUNT ON; SET LOCK_TIMEOUT {ms}; SET DEADLOCK_PRIORITY LOW;"


def use_batch(database: str) -> str:
    name = sql_query.database_name(database)  # no brackets / quotes / ';' (raises ValueError)
    return f"USE [{name}];"


@dataclass
class Target:
    host: str
    port: int
    instance: str | None
    addresses: list[str]


async def resolve_target(host: str, secret: Mapping[str, Any], limits: SqlLimits) -> Target:
    """Request time (NL-2): the port (the credential's; else the SQL Browser's answer with
    `use_browser` and an instance; else 1433) and the checked addresses."""
    instance = secret.get("instance") or None
    port = secret.get("port")
    if not port:
        if secret.get("use_browser") and instance:
            port = await browser.lookup_port(host, str(instance), limits.browser_timeout_ms)
        else:
            port = DEFAULT_PORT
    addrs = await connect.addresses(host, int(port))
    return Target(host=host, port=int(port), instance=instance, addresses=addrs)


def login_params(
    host: str, secret: Mapping[str, Any], limits: SqlLimits, port: int
) -> client.LoginParams:
    auth = str(secret.get("auth") or "sql")
    plugin = None
    if auth != "sql":
        from netmon.infra.sql import auth as sql_auth  # S5-03

        plugin = sql_auth.plugin(host, secret, port=port, ntlm_allowed=limits.ntlm_allowed)
    return client.LoginParams(
        server_name=host.strip().strip("[]").rstrip("."),
        username=str(secret.get("username") or "") if auth == "sql" else "",
        password=str(secret.get("password") or "") if auth == "sql" else "",
        instance=secret.get("instance") or None,
        auth=plugin,
        login_timeout_s=LOGIN_TIMEOUT_S,
        query_timeout_s=max(1.0, float(limits.statement_timeout_s)),
    )


# ------------------------------------------------------------------ test hooks
@dataclass
class Hooks:
    """Tests only. `before_step(name)`: right before pytds writes a step ("prelogin",
    "login7"). `before_send(text) -> text`: the statement right before the final check."""

    before_step: Callable[[str], None] | None = None
    before_send: Callable[[str], str] | None = None
    opener: Callable[[str, int, float], Any] | None = None


HOOKS = Hooks()


# ------------------------------------------------------------------ one connection
class _Holder:
    def __init__(self) -> None:
        self.conn: client.Connection | None = None
        self.cancelled = False

    def abort(self) -> None:
        self.cancelled = True
        if self.conn is not None:
            self.conn.abort()


def _open_blocking(
    target: Target, params: client.LoginParams, policy: TlsPolicy, holder: _Holder
) -> tuple[client.Connection, str, int]:
    san = sanitizer(params.username)

    def attempt(sock: Any, _addr: str) -> client.Connection:
        conn = client.prelogin_and_login(sock, params, policy, san, HOOKS.before_step)
        holder.conn = conn
        if holder.cancelled:
            conn.close()
            raise SqlError("connect", "timeout", "cancelled")
        return conn

    return connect.connect_first(
        target.addresses,
        target.port,
        params.login_timeout_s,
        attempt,
        opener=HOOKS.opener or connect.open_socket,
    )


async def open_connection(
    host: str,
    secret: Mapping[str, Any],
    limits: SqlLimits,
    *,
    target: Target | None = None,
) -> tuple[client.Connection, Target, str, int]:
    """A logged-in connection (raises `SqlError` / `NotInstalled`). The addresses are checked
    again here (connect time, NL-2)."""
    client.load()
    policy = TlsPolicy.from_secret(host, secret)
    try:
        check_policy(policy)
    except TlsRefused as exc:
        raise SqlError("tls", exc.reason, exc.message) from None
    if target is None:
        target = await resolve_target(host, secret, limits)
    else:
        target = Target(
            target.host, target.port, target.instance,
            await connect.addresses(host, target.port),
        )  # fmt: skip
    params = login_params(host, secret, limits, target.port)  # raises SqlError (auth)
    holder = _Holder()
    try:
        conn, addr, tried = await client.in_thread(_open_blocking, target, params, policy, holder)
    except asyncio.CancelledError:
        holder.abort()
        raise
    return conn, target, addr, tried


def _run_blocking(
    conn: client.Connection,
    statement: str,
    database: str | None,
    limits: SqlLimits,
    max_rows: int,
    login: str | None,
) -> tuple[list[str], list[list[Any]], bool]:
    san = sanitizer(login)
    conn.batch(settings_batch(limits), san)
    if database is not None:
        conn.batch(use_batch(database), san)
    text = statement
    if HOOKS.before_send is not None:
        text = HOOKS.before_send(text)
    sql_query.check(text)  # IT.10.5 (2): on the exact text the driver writes next
    return conn.query(text, max_rows, san)


async def run_on(
    conn: client.Connection,
    statement: str,
    database: str | None,
    limits: SqlLimits,
    max_rows: int,
    login: str | None,
) -> tuple[list[str], list[list[Any]], bool]:
    """Settings, `USE`, the checked statement, on one connection (closed by the caller)."""
    try:
        return await client.in_thread(
            _run_blocking, conn, statement, database, limits, max_rows, login
        )
    except asyncio.CancelledError:
        conn.abort()
        raise


# ------------------------------------------------------------------ cells and rows
def cell(v: Any, max_chars: int) -> Any:
    if isinstance(v, dt.datetime | dt.date | dt.time):
        v = v.isoformat()
    elif isinstance(v, Decimal):
        v = int(v) if v == v.to_integral_value() and abs(v) < 2**63 else float(v)
    elif isinstance(v, bytes | bytearray | memoryview):
        v = "0x" + bytes(v).hex()
    elif isinstance(v, uuid.UUID):
        v = str(v)
    elif isinstance(v, dt.timedelta):
        v = v.total_seconds()
    return clip_cell(v, max_chars)


def map_rows(
    columns: Mapping[str, str], names: list[str], rows: list[list[Any]], max_chars: int
) -> list[dict[str, Any]]:
    """Rows with exactly the query's row fields (raises KeyError naming a missing column)."""
    exact = {n: i for i, n in enumerate(names)}
    folded = {n.lower(): i for i, n in enumerate(names)}
    index: dict[str, int] = {}
    for f, col in columns.items():
        i = exact.get(col, folded.get(col.lower()))
        if i is None:
            raise KeyError(col)
        index[f] = i
    return [{f: cell(r[i], max_chars) for f, i in index.items()} for r in rows]


def status_of(err: SqlError) -> str:
    if err.reason == "timeout" or err.number in TIMEOUT_NUMBERS:
        return "timeout"
    if err.number in DENIED_NUMBERS:
        return "denied"
    if err.number in NOT_PRESENT_NUMBERS:
        return "not_present"
    return "error"


def error_text(err: SqlError) -> str:
    head = f"SQL error {err.number}" if err.number else f"{err.step} failed"
    return clip_message(f"{head}: {err.message}") or head


# ------------------------------------------------------------------ the session
class SqlSession:
    def __init__(self) -> None:
        self.device: DeviceRef | None = None
        self._secret: dict[str, Any] = {}
        self.target: Target | None = None
        self.auth_failed = False
        self.down: SqlError | None = None  # the job's connect / TLS failure (not repeated)
        self.limits = SqlLimits()
        self._ready: client.Connection | None = None
        self.address: str | None = None
        self.addresses_tried = 0
        self.cert_sha256: str | None = None

    def apply_ctx(self, ctx: ExecCtx) -> None:
        self.limits = SqlLimits.of(ctx)

    def account_secret(self) -> dict[str, Any]:
        """The credential's account fields (no secret): for the privilege check."""
        return {k: self._secret.get(k) for k in ("auth", "username", "realm")}

    @property
    def login(self) -> str | None:
        return self._secret.get("username") or None

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        client.load()  # NotInstalled → connect / not_installed
        s = dict(secret or {})
        if not s:
            raise CollectFailure("No database credentials", step="auth", cls="no_credentials")
        self.device = device
        self._secret = s
        self.auth_failed = False
        self.down = None
        try:
            check_policy(TlsPolicy.from_secret(device.host, s))
            self.target = await resolve_target(device.host, s, self.limits)  # request time
        except TlsRefused as exc:
            raise CollectFailure(exc.message, step="tls", cls=exc.reason) from None
        except SqlError as exc:
            raise CollectFailure(exc.message, step=exc.step, cls=exc.reason) from None

    async def connect(self, ctx: ExecCtx | None = None) -> client.Connection:
        """A new logged-in connection (raises `SqlError`); marks the session on a failure."""
        if ctx is not None:
            self.limits = SqlLimits.of(ctx)
        assert self.device is not None
        try:
            conn, target, addr, tried = await open_connection(
                self.device.host, self._secret, self.limits, target=self.target
            )
        except SqlError as exc:
            if exc.reason == "login_failed":
                self.auth_failed = True
            elif exc.step in ("resolve", "connect", "tls"):
                self.down = exc
            raise
        self.target, self.address, self.addresses_tried = target, addr, tried
        self.cert_sha256 = conn.cert_sha256
        return conn

    async def take_connection(self, ctx: ExecCtx | None = None) -> client.Connection:
        """The job's pre-opened connection, else a new one."""
        if self._ready is not None:
            conn, self._ready = self._ready, None
            return conn
        return await self.connect(ctx)

    async def prepare_job(self, queries: list[ResolvedQuery], ctx: ExecCtx) -> None:
        """The first connection of the job: its failure fails the job with its step."""
        if not queries or self._ready is not None:
            return
        try:
            self._ready = await self.connect(ctx)
        except SqlError as exc:
            cls = "auth_failed" if exc.reason == "login_failed" else (exc.reason or "error")
            raise CollectFailure(error_text(exc), step=exc.step, cls=cls) from None

    async def close(self) -> None:
        if self._ready is not None:
            conn, self._ready = self._ready, None
            await client.in_thread(conn.close)


def _result(q: ResolvedQuery, started: float, status: str, **kw: Any) -> QueryResult:
    return QueryResult(
        query_id=q.query_id,
        binding_id=q.binding_id,
        status=status,  # type: ignore[arg-type]
        duration_ms=int((time.monotonic() - started) * 1000),
        **kw,
    )


async def run_query(session: SqlSession, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    """The executor of `sql_query`: one connection, one checked statement."""
    started = time.monotonic()
    if session.auth_failed:
        return _result(q, started, "error", message="not run: the login was refused")
    if session.down is not None:
        return _result(q, started, "error", message=f"not run: {error_text(session.down)}")
    f = q.fields
    try:
        statement = sql_query.prepare(f)
        database = sql_query.database_name(f.get("database"))
    except sqlcheck.SqlCheckError as exc:
        # the checker's rule, never the statement (NL-3)
        return _result(q, started, "error", message=clip_message(f"not sent: {exc}"))
    except ValueError:
        return _result(q, started, "error", message="not sent: invalid database name")
    limits = SqlLimits.of(ctx)
    wanted = f.get("max_rows")
    max_rows = min(int(wanted), limits.max_rows) if wanted else limits.max_rows
    try:
        conn = await session.take_connection(ctx)
    except SqlError as exc:
        return _result(q, started, "error", message=error_text(exc))
    try:
        names, rows, truncated = await run_on(
            conn, statement, database, limits, max_rows, session.login
        )
    except sqlcheck.SqlCheckError as exc:
        return _result(q, started, "error", message=clip_message(f"not sent: {exc}"))
    except SqlError as exc:
        return _result(q, started, status_of(exc), message=error_text(exc))
    finally:
        await client.in_thread(conn.close)
    try:
        out = map_rows(dict(f.get("columns") or {}), names, rows, limits.cell_max_chars)
    except KeyError as exc:
        return _result(q, started, "error", message=clip_message(f"result column missing: {exc}"))
    return _result(q, started, "ok", rows=out, truncated=truncated)
