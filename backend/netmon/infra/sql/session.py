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
DENIED_OBJECT_NUMBERS = frozenset({229, 230})  # a permission denied on an object / column


# ------------------------------------------------------------------ NL-3 sanitising
_QUOTED = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"|\[[^\]]*\]")
_NUMBER = re.compile(r"(?<![A-Za-z_])\d+(?:\.\d+)?")


# SQL Server's error 229 ("The SELECT permission was denied on the object 'sysjobs', database
# 'msdb', schema 'dbo'."): the server names the object. Only these three names may be kept, and
# only when the statement sent names each of them itself (`names`).
_DENIED_OBJECT = re.compile(
    r"^The (?P<perm>[A-Z][A-Z ]{0,40}) permission was denied on the object "
    r"'(?P<o>[^'\x00-\x1f]{1,128})', database '(?P<d>[^'\x00-\x1f]{1,128})', "
    r"schema '(?P<s>[^'\x00-\x1f]{1,128})'(?P<tail>\.?)$"
)


def _denied_object(text: str, names: frozenset[str]) -> str | None:
    m = _DENIED_OBJECT.match(" ".join(str(text).split()))
    if m is None or not all(m.group(g).lower() in names for g in ("o", "d", "s")):
        return None
    return (
        f"The {m.group('perm')} permission was denied on the object '{m.group('o')}', "
        f"database '{m.group('d')}', schema '{m.group('s')}'{m.group('tail')}"
    )


def sanitize(text: str, login: str | None = None, names: frozenset[str] = frozenset()) -> str:
    """A server text without its literals: quoted text and numbers become `?` (the login name
    is kept where it is quoted), whitespace collapsed, ≤ 300 characters. `names`: the
    identifiers of the statement sent (lower case); a permission-denied error (229) whose
    object, database and schema are all among them keeps those three names — the statement
    names them already, and the operator needs them to grant the right."""
    if names:
        denied = _denied_object(text, names)
        if denied is not None:
            return denied[:SANITIZED_MAX]
    keep = (login or "").strip()

    def quoted(m: re.Match[str]) -> str:
        inner = m.group(0)[1:-1]
        return m.group(0) if keep and inner == keep else "?"

    out = _QUOTED.sub(quoted, str(text))
    out = _NUMBER.sub("?", out)
    return " ".join(out.split())[:SANITIZED_MAX]


def sanitizer(login: str | None, names: frozenset[str] = frozenset()) -> Callable[[str], str]:
    return lambda t: sanitize(t, login, names)


# ------------------------------------------------------------------ settings and target
@dataclass(frozen=True)
class SqlLimits:
    statement_timeout_s: float = 30.0
    lock_timeout_ms: int = 5000
    browser_timeout_ms: int = 2000
    max_rows: int = 5000
    cell_max_chars: int = 1024
    privilege_db_batch: int = 100
    privilege_skip_dbs: str = ""  # owner item 40: RE2 name rule of databases not entered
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
            privilege_skip_dbs=str(getattr(ctx, "sql_privilege_skip_dbs", "") or ""),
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
    names = sql_query.identifiers(text) | ({database.lower()} if database else set())
    return conn.query(text, max_rows, sanitizer(login, names))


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


def denied_context(q: ResolvedQuery) -> str:
    """Appended to a query's permission-denied message (229 / 230): which query was refused and
    the objects of other databases it reads (the `msdb` grants of the read-access guide), so
    the operator knows what to grant even where the server masks the names."""
    reads = sql_query.objects(str(q.fields.get("statement") or ""))
    tail = f", which reads {', '.join(reads)}" if reads else ""
    return f" (query {q.query_id}{tail})"


def error_text(err: SqlError) -> str:
    """[infra-owner §8] a Kerberos login failure keeps MIT's own text (sanitised)."""
    head = f"SQL error {err.number}" if err.number else f"{err.step} failed"
    gss = (err.kerberos or {}).get("gss")
    msg = f"{err.message} (GSS: {gss})" if gss else err.message
    return clip_message(f"{head}: {msg}") or head


# ------------------------------------------------------------------ the session
TargetKey = tuple[str | None, int | None]  # a query's (instance, port); (None, None) = credential's
CREDENTIAL: TargetKey = (None, None)


def key_str(key: TargetKey) -> str:
    """A target key as JSON text (facts, store): `<instance>|<port>`, empty parts = the
    credential's."""
    inst, port = key
    return f"{inst or ''}|{port or ''}"


def binding_key(params: Mapping[str, Any]) -> TargetKey:
    """The target of an `mssql_instance` binding from its params (`instance`, `port`; ""/0 =
    the credential's), as its queries name it after substitution."""
    return sql_query.target_of({"instance": params.get("instance"), "port": params.get("port")})


def binding_key_str(params: Mapping[str, Any]) -> str:
    return key_str(binding_key(params))


def secret_for(secret: Mapping[str, Any], key: TargetKey) -> dict[str, Any]:
    """The credential pointed at one instance of its device (S5-04: several instances on one
    device, each binding naming its own): the query's port wins; a named instance without a port
    needs the SQL Browser (`use_browser`) unless it is the credential's own instance."""
    inst, port = key
    s = dict(secret)
    if port is not None:
        s["port"] = port
        if inst is not None:
            s["instance"] = inst
    elif inst is not None and inst.lower() != str(s.get("instance") or "").lower():
        if not s.get("use_browser"):
            raise SqlError(
                "resolve", "instance_not_found",
                "this instance needs a port (the binding's port, or the SQL Browser)",
            )  # fmt: skip
        s["instance"], s["port"] = inst, None
    return s


class SqlSession:
    """One per (device, `db`): the credential, and per target (instance, port) its resolved
    address list, its failure mark and its privilege report. No connection is kept between
    queries (one per query)."""

    def __init__(self) -> None:
        self.device: DeviceRef | None = None
        self._secret: dict[str, Any] = {}
        self.targets: dict[TargetKey, Target] = {}
        self.auth_failed = False
        self.downs: dict[TargetKey, SqlError] = {}  # connect / TLS failures (not repeated)
        self.limits = SqlLimits()
        self._ready: tuple[TargetKey, client.Connection] | None = None
        self.address: str | None = None
        self.addresses_tried = 0
        self.cert_sha256: str | None = None
        self.privilege_reports: dict[TargetKey, dict[str, Any]] = {}
        self.privilege_checked: dict[TargetKey, float] = {}  # monotonic time of each check
        self.blocked: set[TargetKey] = set()  # targets blocked by excess rights (this job)

    # the credential's own target (the connection test, the bind preview, one-instance devices)
    @property
    def target(self) -> Target | None:
        return self.targets.get(CREDENTIAL)

    @target.setter
    def target(self, t: Target | None) -> None:
        if t is None:
            self.targets.pop(CREDENTIAL, None)
        else:
            self.targets[CREDENTIAL] = t

    @property
    def down(self) -> SqlError | None:
        return self.downs.get(CREDENTIAL)

    def apply_ctx(self, ctx: ExecCtx) -> None:
        self.limits = SqlLimits.of(ctx)

    def account_secret(self) -> dict[str, Any]:
        """The credential's account fields (no secret): for the privilege check."""
        return {k: self._secret.get(k) for k in ("auth", "username", "realm")}

    @property
    def login(self) -> str | None:
        return self._secret.get("username") or None

    @staticmethod
    def key_of(q: ResolvedQuery) -> TargetKey:
        return sql_query.target_of(q.fields)

    def target_keys(self, queries: list[ResolvedQuery]) -> list[TargetKey]:
        """The distinct targets of a job's queries, in order (privilege check per target)."""
        return list(dict.fromkeys(self.key_of(q) for q in queries)) or [CREDENTIAL]

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        client.load()  # NotInstalled → connect / not_installed
        s = dict(secret or {})
        if not s:
            raise CollectFailure("No database credentials", step="auth", cls="no_credentials")
        self.device = device
        self._secret = s
        self.auth_failed = False
        self.downs = {}
        self.targets = {}
        try:
            check_policy(TlsPolicy.from_secret(device.host, s))
            self.target = await resolve_target(device.host, s, self.limits)  # request time
        except TlsRefused as exc:
            raise CollectFailure(exc.message, step="tls", cls=exc.reason) from None
        except SqlError as exc:
            raise CollectFailure(exc.message, step=exc.step, cls=exc.reason) from None

    async def connect(
        self, ctx: ExecCtx | None = None, key: TargetKey = CREDENTIAL
    ) -> client.Connection:
        """A new logged-in connection to one target (raises `SqlError`); marks the session on a
        failure (a refused login: every target; a connect / TLS failure: that target)."""
        if ctx is not None:
            self.limits = SqlLimits.of(ctx)
        assert self.device is not None
        try:
            sec = secret_for(self._secret, key)
            conn, target, addr, tried = await open_connection(
                self.device.host, sec, self.limits, target=self.targets.get(key)
            )
        except SqlError as exc:
            if exc.reason == "login_failed":
                self.auth_failed = True
            elif exc.step in ("resolve", "connect", "tls"):
                self.downs[key] = exc
            raise
        self.targets[key] = target
        self.address, self.addresses_tried = addr, tried
        self.cert_sha256 = conn.cert_sha256
        return conn

    async def take_connection(
        self, ctx: ExecCtx | None = None, key: TargetKey = CREDENTIAL
    ) -> client.Connection:
        """The job's pre-opened connection to that target, else a new one."""
        if self._ready is not None and self._ready[0] == key:
            conn = self._ready[1]
            self._ready = None
            return conn
        return await self.connect(ctx, key)

    async def prepare_job(self, queries: list[ResolvedQuery], ctx: ExecCtx) -> None:
        """The first connection of a job whose queries all read one instance: its failure fails
        the job with its step. With several instances each query reports its own."""
        if not queries or self._ready is not None:
            return
        keys = self.target_keys(queries)
        if len(keys) != 1:
            return
        try:
            self._ready = (keys[0], await self.connect(ctx, keys[0]))
        except SqlError as exc:
            cls = "auth_failed" if exc.reason == "login_failed" else (exc.reason or "error")
            raise CollectFailure(error_text(exc), step=exc.step, cls=cls) from None

    async def close(self) -> None:
        if self._ready is not None:
            conn = self._ready[1]
            self._ready = None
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
    key = session.key_of(q)
    if key in session.blocked:
        return _result(q, started, "error", message="not run: blocked by excess rights")
    if key in session.downs:
        return _result(q, started, "error", message=f"not run: {error_text(session.downs[key])}")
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
        conn = await session.take_connection(ctx, key)
    except SqlError as exc:
        return _result(q, started, "error", message=error_text(exc))
    try:
        names, rows, truncated = await run_on(
            conn, statement, database, limits, max_rows, session.login
        )
    except sqlcheck.SqlCheckError as exc:
        return _result(q, started, "error", message=clip_message(f"not sent: {exc}"))
    except SqlError as exc:
        text = error_text(exc)
        if exc.number in DENIED_OBJECT_NUMBERS:
            text = clip_message(text + denied_context(q)) or text
        return _result(q, started, status_of(exc), message=text)
    finally:
        await client.in_thread(conn.close)
    try:
        out = map_rows(dict(f.get("columns") or {}), names, rows, limits.cell_max_chars)
    except KeyError as exc:
        return _result(q, started, "error", message=clip_message(f"result column missing: {exc}"))
    return _result(q, started, "ok", rows=out, truncated=truncated)
