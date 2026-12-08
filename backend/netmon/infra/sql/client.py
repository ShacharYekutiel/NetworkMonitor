"""[infra-S5] The ONLY module importing python-tds (`pytds`), lazily (architecture § IT.10.1).
Missing → `NotInstalled` (`connect` / `not_installed`, the S1 pattern), never an ImportError.

pytds's own `connect()` is **not** used: it retries the login (the password could be sent
twice), follows a login routing ENVCHANGE to a host nobody checked, queries the SQL Browser
itself and opens its own socket by name. This module drives pytds's login steps one by one on a
socket our `connect.py` opened to an egress-checked address (lead / DevOps review of pytds
1.17.1, points a–h):

1. PRELOGIN with encryption **on** (`ENCRYPT_ON`; never `ENCRYPT_NOT_SUP`, never
   `enc_login_only`): a server that does not encrypt is refused (`encryption_required`);
2. the TLS handshake inside PRELOGIN packets (pytds), with our pyOpenSSL context; then **our**
   check of the peer (`tls.check_peer`: verification and / or the pin) — before LOGIN7;
3. LOGIN7 (SQL login, or an auth plugin of `auth.py` through pytds's `AuthProtocol` seam) with
   `ApplicationIntent=ReadOnly`;
4. the login answer: a routing ENVCHANGE (type 20) is refused (no reconnect anywhere).

Nothing here formats the connection parameters (host, user, password) into a message; pytds's
own logger is kept at WARNING because it logs query texts at INFO (NL-3).

These functions are blocking: callers run them in the bounded thread pool (`in_thread`)."""

from __future__ import annotations

import asyncio
import functools
import importlib.util
import logging
import os
import socket
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from netmon.infra.collector.interface import CollectFailure

DRIVER = "pytds"
APP_NAME = "NetworkMonitor"
NOT_INSTALLED = (
    "The SQL Server collector is not installed in this installation (python-tds is missing)"
)
# pytds logs every query text at INFO ("Sending query …"): never below WARNING (NL-3)
_QUIET_LOGGERS = ("pytds", "pytds.tls", "pytds.login")


class NotInstalled(CollectFailure):
    step = "connect"
    error_class = "not_installed"


class SqlError(Exception):
    """A failure of one step: `step` ∈ resolve / connect / tls / login / about / query /
    privileges; `reason` the contract's reason code; `message` sanitised (no host address
    beyond the configured name, no password, no statement text). `number` = the server's
    error number when it sent one. `final`: false only for a connect failure (the next
    checked address may be tried, NL-2)."""

    def __init__(
        self,
        step: str,
        reason: str,
        message: str,
        *,
        number: int | None = None,
        final: bool = True,
    ) -> None:
        super().__init__(message)
        self.step = step
        self.reason = reason
        self.message = message
        self.number = number
        self.final = final
        self.cert_sha256: str | None = None  # set by a TLS refusal (the server's certificate)
        # [infra-owner §8] a Kerberos / SSPI login failure: api.md `KerberosFailure` (the cause,
        # MIT's own text sanitised, its en / he text)
        self.kerberos: dict[str, Any] | None = None


def installed() -> bool:
    """Whether the driver is present (without importing it)."""
    try:
        return importlib.util.find_spec(DRIVER) is not None
    except (ImportError, ValueError):
        return False


def _quiet() -> None:
    for name in _QUIET_LOGGERS:
        lg = logging.getLogger(name)
        if lg.level < logging.WARNING:
            lg.setLevel(logging.WARNING)


def load() -> Any:
    """The `pytds` package (raises `NotInstalled`)."""
    if not installed():
        raise NotInstalled(NOT_INSTALLED)
    try:
        import pytds  # noqa: PLC0415 - the only import of the driver
        from pytds import tds_base, tds_socket  # noqa: F401, PLC0415
    except ImportError:
        raise NotInstalled(NOT_INSTALLED) from None
    _quiet()
    return pytds


# ------------------------------------------------------------------ the bounded thread pool
def default_threads() -> int:
    """The automatic value of the setting `infra_collect_concurrency` (8 per CPU, at most 64):
    the size until the collector passes the installation's value (`set_threads`)."""
    return min(64, 8 * max(1, os.cpu_count() or 1))


_threads = default_threads()
_pool: ThreadPoolExecutor | None = None
_sem: asyncio.Semaphore | None = None
_sem_loop: Any = None
_sem_size = 0


def set_threads(n: int) -> None:
    """[infra-S5] Size the SQL driver's thread pool from the setting `infra_collect_concurrency`
    (the collector calls this whenever it loads the settings, so a change applies at once):
    no hidden ceiling of its own. The pool is this module's own `ThreadPoolExecutor` (never
    asyncio's default executor, whose size would be another hidden cap); a resize starts a new
    pool and lets the old one finish its running calls."""
    global _threads, _pool
    n = max(1, int(n))
    if n == _threads:
        return
    _threads = n
    old, _pool = _pool, None
    if old is not None:
        old.shutdown(wait=False)


def threads() -> int:
    return _threads


async def in_thread(fn: Callable[..., Any], *args: Any) -> Any:
    """Blocking driver work, never on the event loop; at most `threads()` at once, on this
    module's own pool."""
    global _sem, _sem_loop, _sem_size, _pool
    loop = asyncio.get_running_loop()
    if _sem is None or _sem_loop is not loop or _sem_size != _threads:
        _sem, _sem_loop, _sem_size = asyncio.Semaphore(_threads), loop, _threads
    async with _sem:
        if _pool is None:  # (re)built after a resize; never asyncio's default executor
            _pool = ThreadPoolExecutor(max_workers=_threads, thread_name_prefix="netmon-sql")
        pool = _pool
        return await loop.run_in_executor(pool, functools.partial(fn, *args))


# ------------------------------------------------------------------ login parameters
@dataclass
class LoginParams:
    """What LOGIN7 carries. Never formatted into a message (`repr` hides the password)."""

    server_name: str  # the configured host: SNI, certificate name, LOGIN7 ServerName
    username: str = ""
    password: str = field(default="", repr=False)
    instance: str | None = None
    auth: Any = None  # an `AuthProtocol` (auth.py) for Kerberos / NTLM / SSPI; None = SQL login
    login_timeout_s: float = 15.0
    query_timeout_s: float = 30.0


# Hooks (tests only): called with the step name right before pytds is asked to write it.
BeforeStep = Callable[[str], None]


def _err(step: str, reason: str, message: str, **kw: Any) -> SqlError:
    return SqlError(step, reason, message, **kw)


def _db_error(exc: Any, step: str, sanitize: Callable[[str], str]) -> SqlError:
    number = int(getattr(exc, "msg_no", 0) or getattr(exc, "number", 0) or 0) or None
    text = getattr(exc, "text", None) or str(exc)
    return SqlError(step, "", sanitize(str(text)), number=number)


class Connection:
    """One logged-in TDS connection (one query's). Blocking; owned by one thread at a time."""

    def __init__(self, pytds: Any, ts: Any, sock: socket.socket, cert_sha256: str) -> None:
        self._pytds = pytds
        self._ts = ts
        self._sock = sock
        self.cert_sha256 = cert_sha256
        self.tds_version = int(getattr(ts, "tds_version", 0) or 0)

    @property
    def session(self) -> Any:
        return self._ts.main_session

    def batch(self, sql: str, sanitize: Callable[[str], str]) -> None:
        """A batch whose results are not read (our session settings / `USE`)."""
        tds_base = self._pytds.tds_base
        try:
            s = self.session
            s.submit_plain_query(sql)
            s.process_simple_request()
        except tds_base.TimeoutError:
            raise _err("query", "timeout", "the server did not answer in time") from None
        except tds_base.DatabaseError as exc:
            raise _db_error(exc, "query", sanitize) from None
        except (tds_base.Error, OSError) as exc:
            raise _err("query", "error", sanitize(type(exc).__name__)) from None

    def query(
        self, sql: str, max_rows: int, sanitize: Callable[[str], str]
    ) -> tuple[list[str], list[list[Any]], bool]:
        """The first result set: column names, at most `max_rows` rows, and whether more
        rows were there (`truncated`; the rest is never read — the connection is closed)."""
        tds_base = self._pytds.tds_base
        try:
            s = self.session
            s.execute(sql)
            info = s.res_info
            if info is None:
                return [], [], False
            cols = [str(c[0]) for c in info.description]
            rows: list[list[Any]] = []
            while True:
                row = s._fetchone()  # noqa: SLF001 - the plain row, no row strategy
                if row is None:
                    return cols, rows, False
                if len(rows) >= max_rows:
                    return cols, rows, True
                rows.append(list(row))
        except tds_base.TimeoutError:
            raise _err("query", "timeout", "the query did not finish in time") from None
        except tds_base.DatabaseError as exc:
            raise _db_error(exc, "query", sanitize) from None
        except (tds_base.Error, OSError) as exc:
            raise _err("query", "error", sanitize(type(exc).__name__)) from None

    def close(self) -> None:
        try:
            self._ts.close()
        except Exception:  # noqa: BLE001, S110 - closing never fails
            pass
        try:
            self._sock.close()
        except OSError:
            pass

    def abort(self) -> None:
        """From another thread: unblock a read in progress (the query was cancelled)."""
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def _login_object(pytds: Any, p: LoginParams, tls_ctx: Any) -> Any:
    from pytds import lcid, tds_base  # noqa: PLC0415

    login = tds_base._TdsLogin()  # noqa: SLF001 - see the module docstring
    login.client_host_name = socket.gethostname()[:128]
    login.library = "Python TDS Library"
    login.server_name = p.server_name
    login.instance_name = p.instance or ""
    login.user_name = p.username or ""
    login.password = p.password or ""
    login.app_name = APP_NAME
    login.port = None
    login.language = ""
    login.attach_db_file = ""
    login.tds_version = tds_base.TDS74
    login.database = ""  # the session sends its own `USE [x]`
    login.bulk_copy = False
    login.client_lcid = lcid.LANGID_ENGLISH_US
    login.use_mars = False
    login.pid = os.getpid()
    login.change_password = ""
    login.client_id = 0
    login.cafile = None  # pytds's own TLS context is never built (no system store, no pin)
    login.validate_host = False  # our tls.check_peer does it, with the pin rules
    login.enc_login_only = False
    login.enc_flag = tds_base.PreLoginEnc.ENCRYPT_ON
    login.tls_ctx = tls_ctx
    login.access_token_callable = None
    login.client_tz = pytds.tz.local
    login.option_flag2 = tds_base.TDS_ODBC_ON
    login.connect_timeout = p.login_timeout_s
    login.query_timeout = p.query_timeout_s
    login.blocksize = 4096
    login.readonly = True  # ApplicationIntent=ReadOnly (defence in depth, IT.10.5)
    login.load_balancer = None
    login.bytes_to_unicode = True
    login.auth = p.auth
    return login


def prelogin_and_login(
    sock: socket.socket,
    p: LoginParams,
    tls_policy: Any,
    sanitize: Callable[[str], str],
    before: BeforeStep | None = None,
) -> Connection:
    """Steps 1–4 on an open socket. A failure before the PRELOGIN answer is a connect failure
    (`final=False`: the next checked address may be tried); anything after it is final."""
    pytds = load()
    from pytds import tds_base  # noqa: PLC0415
    from pytds.tds_socket import _TdsSocket  # noqa: PLC0415

    from netmon.infra.sql import tls as sql_tls

    ctx = sql_tls.context(tls_policy)
    login = _login_object(pytds, p, ctx)
    sock.settimeout(p.login_timeout_s)
    ts = _TdsSocket(
        sock=sock,
        login=login,
        tzinfo_factory=None,
        use_tz=None,
        row_strategy=pytds.tuple_row_strategy,
        autocommit=True,  # no transaction requests: plain read batches only
        isolation_level=0,
    )
    sess = ts.main_session
    # -- 1. PRELOGIN (a socket error before the answer = the server did not answer)
    login.server_enc_flag = tds_base.PreLoginEnc.ENCRYPT_NOT_SUP
    try:
        if before is not None:
            before("prelogin")
        sess.send_prelogin(login)
        header = sess.begin_response()
        packet = sess._reader.read_whole_packet()  # noqa: SLF001
    except (OSError, tds_base.TimeoutError, tds_base.ClosedConnectionError) as exc:
        ts.close()
        reason = "timeout" if isinstance(exc, TimeoutError | tds_base.TimeoutError) else "refused"
        raise _err(
            "connect", reason, "the server did not answer the pre-login", final=False
        ) from None
    except tds_base.Error:
        ts.close()
        raise _err(
            "connect", "refused", "the server did not answer the pre-login", final=False
        ) from None
    # -- 2. encryption and TLS (pytds's handshake inside PRELOGIN packets)
    try:
        if not packet or header.type != tds_base.PacketType.REPLY:
            raise _err("tls", "tls", "unexpected pre-login answer")
        sess.parse_prelogin(octets=packet, login=login)
        enc = getattr(ts, "sock", None)
        tls_conn = getattr(enc, "_tls_conn", None)
        if tls_conn is None:
            raise _err("tls", "encryption_required", "the server did not encrypt the connection")
        cert_sha256 = sql_tls.check_peer(tls_conn, tls_policy)
    except SqlError:
        ts.close()
        raise
    except sql_tls.TlsRefused as exc:
        ts.close()
        err = _err("tls", exc.reason, exc.message)
        err.cert_sha256 = exc.cert_sha256
        raise err from None
    except tds_base.Error as exc:
        ts.close()
        text = str(exc).lower()
        if "encryption" in text or "encrypt" in text:
            raise _err(
                "tls", "encryption_required", "the server does not support encryption"
            ) from None
        raise _err("tls", "tls", "the TLS handshake failed") from None
    except Exception as exc:  # noqa: BLE001 - pyOpenSSL errors: a TLS failure
        ts.close()
        raise _err("tls", "tls", f"the TLS handshake failed ({type(exc).__name__})") from None
    # -- 3. LOGIN7 (only now: the peer is checked)
    try:
        if before is not None:
            before("login7")
        sess.tds7_send_login(login)
        sess.begin_response()
        if not sess.process_login_tokens():
            sess.raise_db_exception()
        # -- 4. a routing ENVCHANGE is never followed (it names a host nobody checked)
        if getattr(ts, "route", None) is not None:
            raise _err("login", "routing_refused", "the server redirected the login; not followed")
        verify = getattr(p.auth, "verify", None)
        if verify is not None:  # Kerberos: the server proved its identity (mutual)
            verify()
        if sess._writer.bufsize != sess._reader.get_block_size():  # noqa: SLF001 - as pytds
            sess._reader.set_block_size(sess._writer.bufsize)  # noqa: SLF001
        ts._is_connected = True  # noqa: SLF001
    except SqlError:
        ts.close()
        raise
    except tds_base.LoginError as exc:
        ts.close()
        err = _db_error(exc, "login", sanitize)
        err.reason = "login_failed"
        raise err from None
    except tds_base.DatabaseError as exc:
        ts.close()
        err = _db_error(exc, "login", sanitize)
        err.reason = "login_failed" if err.number in LOGIN_FAILED_NUMBERS else "login"
        raise err from None
    except tds_base.TimeoutError:
        ts.close()
        raise _err("login", "timeout", "the login did not finish in time") from None
    except (tds_base.Error, OSError) as exc:
        ts.close()
        raise _err("login", "login", f"the login failed ({type(exc).__name__})") from None
    sock.settimeout(p.query_timeout_s)
    return Connection(pytds, ts, sock, cert_sha256)


# 18456 login failed, 18486 locked, 18487 / 18488 password expired / must change,
# 18452 untrusted domain: every one counts for the F0 back-off (auth_failed)
LOGIN_FAILED_NUMBERS = frozenset({18452, 18456, 18486, 18487, 18488})


def iter_rows(rows: list[list[Any]]) -> Iterator[list[Any]]:
    yield from rows
