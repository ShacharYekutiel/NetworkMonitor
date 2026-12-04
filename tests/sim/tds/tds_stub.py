#!/usr/bin/env python3
"""[infra-S5] S5-Q0 — TDS stub server (architecture § IT.10.12; tests/sim/tds/README.md).

A SQL Server stand-in for the client safety rules of § IT.10.3 / § IT.10.5 (S5-02 … S5-05). It
speaks just enough TDS 7.4 for pytds 1.17.1: PRELOGIN, TLS inside PRELOGIN packets (a per-instance
test CA, TLS 1.2 floor), LOGIN7 (SQL login, or SSPI: Kerberos / NTLM, ``tds_sspi.py``), SQL
batches answered from the synthetic tables of ``tds_catalog.py``, transaction-manager requests and
ATTENTION. It also accepts a TLS ClientHello
as the first bytes (TDS 8 / strict, ALPN ``tds/8.0``).

In process (the pytest fixtures in ``backend/tests/conftest_tds.py``)::

    stub = TdsStub(version="2022", statements={"about": (text, ["ProductVersion", ...])})
    stub.start(); ...; stub.stop()

Or as a process (prints ``READY {json}``, never the password; SIGTERM / SIGINT stop it)::

    <password> | python tests/sim/tds/tds_stub.py --password-stdin [--version 2022] \
        [--host 127.0.0.1]... [--server-name NAME] [--statements FILE] [--fault NAME=JSON]...

Faults (``set_fault(name, address=None, **kw)``; ``address`` limits it to one listen address):
  ``routing(to=(host, port))``      LOGINACK + a routing ENVCHANGE (type 20) to ``to``
  ``encrypt_not_sup``               PRELOGIN answer ENCRYPT_NOT_SUP
  ``encrypt_off``                   PRELOGIN answer ENCRYPT_OFF (login-only TLS if the client asks)
  ``strict_only``                   a cleartext PRELOGIN is closed unanswered; TLS-first works
  ``login_failed(number=18456, state=1, message=None)``
  ``hang(stage, seconds=None)``     ``prelogin`` | ``tls`` | ``login`` | ``batch``; until stop
  ``drop_after_prelogin(answer=False)``  close after the PRELOGIN (False: without answering it)
  ``tls_cert(variant)``             ``wrong_ca`` | ``wrong_name`` | ``expired`` (tds_pki.py)
  ``slow_query(seconds)``           catalog statements answer late
  ``lock_timeout``                  catalog statements fail with 1222

Log (``stub.log``, list of dicts; never the password): stages ``connect`` (per TCP accept and
listen address), ``prelogin``, ``tls_done``, ``tls_failed``, ``login7``, ``login_ack``,
``login_failed``, ``routing_sent``, ``sspi``, ``sspi_done``, ``sspi_failed``, ``batch``,
``trans``, ``attention``, ``violation``, ``hang``, ``stub_error``, ``close``. ``violations``
lists every batch that is neither an accepted session batch nor exactly one catalog statement;
each is answered with error 50000.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import itertools
import json
import re
import secrets
import signal
import socket
import ssl
import struct
import sys
import tempfile
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import tds_catalog  # noqa: E402
import tds_pki  # noqa: E402
import tds_sspi  # noqa: E402

# packet types
PKT_SQL_BATCH, PKT_RPC, PKT_REPLY, PKT_ATTENTION = 0x01, 0x03, 0x04, 0x06
PKT_TRANS, PKT_LOGIN7, PKT_SSPI, PKT_PRELOGIN = 0x0E, 0x10, 0x11, 0x12
PACKET_NAMES = {
    0x01: "sql_batch",
    0x03: "rpc",
    0x06: "attention",
    0x0E: "trans",
    0x10: "login7",
    0x11: "sspi",
    0x12: "prelogin",
}
# PRELOGIN options / encryption values
PL_VERSION, PL_ENCRYPTION, PL_INSTOPT, PL_THREADID, PL_MARS, PL_TERMINATOR = 0, 1, 2, 3, 4, 0xFF
ENCRYPT_OFF, ENCRYPT_ON, ENCRYPT_NOT_SUP, ENCRYPT_REQ = 0, 1, 2, 3
ENC_NAMES = {0: "off", 1: "on", 2: "not_sup", 3: "req"}
# tokens
TOK_COLMETADATA, TOK_ERROR, TOK_INFO, TOK_LOGINACK = 0x81, 0xAA, 0xAB, 0xAD
TOK_ROW, TOK_ENVCHANGE, TOK_SSPI, TOK_DONE = 0xD1, 0xE3, 0xED, 0xFD
DONE_MORE, DONE_ERROR, DONE_COUNT, DONE_ATTN = 0x01, 0x02, 0x10, 0x20
TDS74 = 0x74000004
FREADONLY_INTENT = 0x20  # LOGIN7 TypeFlags bit 5 (ApplicationIntent=ReadOnly)
COLLATION = bytes([0x09, 0x04, 0xD0, 0x00, 0x34])  # Latin1_General_CI_AS
PAYLOAD_MAX = 4096 - 8
VIOLATION_ERROR = 50000

# the client's session batch, exactly (B5 / lead 2026-12-04), and the optional USE batch
SESSION_BATCH = re.compile(
    r"\s*SET NOCOUNT ON;\s*SET LOCK_TIMEOUT (?P<ms>\d+);\s*SET DEADLOCK_PRIORITY LOW;\s*"
)
USE_BATCH = re.compile(r"\s*USE \[(?P<db>(?:[^\]]|\]\]){1,128})\];\s*")
FAULTS = (
    "routing",
    "encrypt_not_sup",
    "encrypt_off",
    "strict_only",
    "login_failed",
    "hang",
    "drop_after_prelogin",
    "tls_cert",
    "slow_query",
    "lock_timeout",
)
HANG_STAGES = ("prelogin", "tls", "login", "batch")
LOGIN_FAILED_TEXT = "Login failed for user '{user}'."
UNTRUSTED_DOMAIN_TEXT = (
    "Login failed. The login is from an untrusted domain and cannot be used with Integrated "
    "authentication."
)
DOMAIN = "EXAMPLE"  # NTLM accounts: <username> and EXAMPLE\<username> (one backslash)


def normalise_statement(text: str) -> str:
    return " ".join(text.split())


class Closed(Exception):
    """The peer closed the connection (or the stub is stopping)."""


# ------------------------------------------------------------------ transports
class Plain:
    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.encrypted = False

    def recv(self, n: int) -> bytes:
        return self.sock.recv(n)

    def sendall(self, data: bytes) -> None:
        self.sock.sendall(data)


class Tls:
    """TLS over the raw socket after the handshake (TDS 7.x: records go directly on the wire)."""

    def __init__(
        self, sock: socket.socket, obj: ssl.SSLObject, inc: ssl.MemoryBIO, out: ssl.MemoryBIO
    ) -> None:
        self.sock, self.obj, self.inc, self.out = sock, obj, inc, out
        self.encrypted = True

    def recv(self, n: int) -> bytes:
        while True:
            try:
                return self.obj.read(n)
            except ssl.SSLWantReadError:
                data = self.sock.recv(65536)
                if not data:
                    return b""
                self.inc.write(data)
            except (ssl.SSLZeroReturnError, ssl.SSLEOFError):
                return b""

    def sendall(self, data: bytes) -> None:
        self.obj.write(data)
        self.sock.sendall(self.out.read())


def _recv_exact(t: Plain | Tls, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = t.recv(n - len(buf))
        if not chunk:
            raise Closed()
        buf += chunk
    return bytes(buf)


def read_message(t: Plain | Tls) -> tuple[int, bytes]:
    """One TDS message (packets up to the EOM status bit) → (type, payload)."""
    payload = bytearray()
    while True:
        hdr = _recv_exact(t, 8)
        typ, status, length = hdr[0], hdr[1], struct.unpack(">H", hdr[2:4])[0]
        if length < 8:
            raise Closed()
        payload += _recv_exact(t, length - 8)
        if status & 0x01:
            return typ, bytes(payload)


def send_message(t: Plain | Tls, typ: int, payload: bytes) -> None:
    chunks = [payload[i : i + PAYLOAD_MAX] for i in range(0, len(payload), PAYLOAD_MAX)] or [b""]
    out = bytearray()
    for i, c in enumerate(chunks):
        status = 0x01 if i == len(chunks) - 1 else 0x00
        out += struct.pack(">BBHHBB", typ, status, len(c) + 8, 0, (i + 1) & 0xFF, 0) + c
    t.sendall(bytes(out))


# ------------------------------------------------------------------ token encoders
def _bvarchar(s: str) -> bytes:
    return bytes([len(s)]) + s.encode("utf-16-le")


def _usvarchar(s: str) -> bytes:
    return struct.pack("<H", len(s)) + s.encode("utf-16-le")


def tok_done(status: int = 0, rowcount: int = 0, curcmd: int = 0xC1) -> bytes:
    return struct.pack("<BHHQ", TOK_DONE, status, curcmd, rowcount)


def tok_error(
    number: int,
    message: str,
    cls: int = 16,
    state: int = 1,
    token: int = TOK_ERROR,
    server: str = tds_catalog.MACHINE,
) -> bytes:
    body = (
        struct.pack("<iBB", number, state, cls)
        + _usvarchar(message)
        + _bvarchar(server)
        + _bvarchar("")
        + struct.pack("<i", 1)
    )
    return struct.pack("<BH", token, len(body)) + body


def tok_envchange(typ: int, new: str, old: str) -> bytes:
    body = bytes([typ]) + _bvarchar(new) + _bvarchar(old)
    return struct.pack("<BH", TOK_ENVCHANGE, len(body)) + body


def tok_envchange_bytes(typ: int, new: bytes, old: bytes) -> bytes:
    body = bytes([typ, len(new)]) + new + bytes([len(old)]) + old
    return struct.pack("<BH", TOK_ENVCHANGE, len(body)) + body


def tok_routing(host: str, port: int) -> bytes:
    value = struct.pack("<BH", 0, port) + _usvarchar(host)  # protocol 0 = TCP
    body = bytes([20]) + struct.pack("<H", len(value)) + value + b"\x00\x00"
    return struct.pack("<BH", TOK_ENVCHANGE, len(body)) + body


def tok_sspi(data: bytes) -> bytes:
    return struct.pack("<BH", TOK_SSPI, len(data)) + data


def tok_loginack(version: str) -> bytes:
    major, minor, build = (int(x) for x in version.split(".")[:3])
    body = (
        bytes([1])
        + struct.pack(">I", TDS74)
        + _bvarchar("Microsoft SQL Server")
        + bytes([major, minor, build >> 8, build & 0xFF])
    )
    return struct.pack("<BH", TOK_LOGINACK, len(body)) + body


def _col_type(values: list[Any]) -> str:
    for v in values:
        if v is None:
            continue
        if isinstance(v, bool):
            return "bit"
        if isinstance(v, int):
            return "bigint"
        if isinstance(v, float):
            return "float"
        if isinstance(v, datetime):
            return "datetime"
        return "nvarchar"
    return "nvarchar"


def _typeinfo(kind: str) -> bytes:
    return {
        "bit": bytes([0x68, 1]),
        "bigint": bytes([0x26, 8]),
        "float": bytes([0x6D, 8]),
        "datetime": bytes([0x6F, 8]),
        "nvarchar": bytes([0xE7]) + struct.pack("<H", 8000) + COLLATION,
    }[kind]


def _value(kind: str, v: Any) -> bytes:
    if kind == "nvarchar":
        if v is None:
            return b"\xff\xff"
        raw = str(v).encode("utf-16-le")
        return struct.pack("<H", len(raw)) + raw
    if v is None:
        return b"\x00"
    if kind == "bit":
        return bytes([1, 1 if v else 0])
    if kind == "bigint":
        return bytes([8]) + struct.pack("<q", int(v))
    if kind == "float":
        return bytes([8]) + struct.pack("<d", float(v))
    days = (v.date() - date(1900, 1, 1)).days
    secs = v.hour * 3600 + v.minute * 60 + v.second + v.microsecond / 1e6
    return bytes([8]) + struct.pack("<iI", days, round(secs * 300))


def result_set(columns: list[str], rows: list[dict[str, Any]]) -> bytes:
    kinds = [_col_type([r.get(c) for r in rows]) for c in columns]
    out = bytearray(struct.pack("<BH", TOK_COLMETADATA, len(columns)))
    for c, k in zip(columns, kinds, strict=True):
        out += struct.pack("<IH", 0, 0x0001) + _typeinfo(k) + _bvarchar(c)  # nullable
    for r in rows:
        out.append(TOK_ROW)
        for c, k in zip(columns, kinds, strict=True):
            out += _value(k, r.get(c))
    out += tok_done(DONE_COUNT, len(rows))
    return bytes(out)


# ------------------------------------------------------------------ parsers
def parse_prelogin(p: bytes) -> dict[int, bytes]:
    opts, i = {}, 0
    while i < len(p) and p[i] != PL_TERMINATOR:
        tok, off, ln = p[i], *struct.unpack(">HH", p[i + 1 : i + 5])
        opts[tok] = p[off : off + ln]
        i += 5
    return opts


def build_prelogin(version: str, enc: int) -> bytes:
    major, minor, build = (int(x) for x in version.split(".")[:3])
    fields = [
        (PL_VERSION, struct.pack(">BBHH", major, minor, build, 0)),
        (PL_ENCRYPTION, bytes([enc])),
        (PL_INSTOPT, b"\x00"),
        (PL_THREADID, b""),
        (PL_MARS, b"\x00"),
    ]
    pos = 5 * len(fields) + 1
    head, data = bytearray(), bytearray()
    for tok, val in fields:
        head += struct.pack(">BHH", tok, pos, len(val))
        pos += len(val)
        data += val
    return bytes(head) + bytes([PL_TERMINATOR]) + bytes(data)


def _decode_password(raw: bytes) -> str:
    return bytes(((b ^ 0xA5) << 4 & 0xF0) | ((b ^ 0xA5) >> 4) for b in raw).decode("utf-16-le")


def parse_login7(p: bytes) -> dict[str, Any]:
    (_, tds_version, packet_size, _, _, _, of1, of2, type_flags, of3, _, _) = struct.unpack_from(
        "<IIIIIIBBBBiI", p, 0
    )

    def field(idx: int) -> tuple[int, int]:
        return struct.unpack_from("<HH", p, 36 + 4 * idx)

    def text(idx: int) -> str:
        off, cch = field(idx)
        return p[off : off + 2 * cch].decode("utf-16-le")

    pw_off, pw_cch = field(2)
    sspi_off, sspi_len = struct.unpack_from("<HH", p, 78) if len(p) >= 82 else (0, 0)
    if sspi_len == 0xFFFF and len(p) >= 94:  # cbSSPILong (TDS 7.2+)
        sspi_len = struct.unpack_from("<I", p, 90)[0]
    return {
        "tds_version": f"0x{tds_version:08x}",
        "packet_size": packet_size,
        "option_flags1": of1,
        "option_flags2": of2,
        "type_flags": type_flags,
        "option_flags3": of3,
        "readonly_intent": bool(type_flags & FREADONLY_INTENT),
        "integrated_security": bool(of2 & 0x80),
        "host_name": text(0),
        "user": text(1),
        "_password": _decode_password(p[pw_off : pw_off + 2 * pw_cch]),  # never logged
        "has_password": pw_cch > 0,
        "app_name": text(3),
        "server_name": text(4),
        "language": text(7),
        "database": text(8),
        "sspi_len": sspi_len,
        "_sspi": p[sspi_off : sspi_off + sspi_len],  # the first SSPI token (not logged)
    }


def parse_batch(p: bytes) -> str:
    total = struct.unpack_from("<I", p, 0)[0] if len(p) >= 4 else 0
    body = p[total:] if 4 <= total <= len(p) else p  # ALL_HEADERS (TDS 7.2+)
    return body.decode("utf-16-le", errors="replace")


# ------------------------------------------------------------------ the stub
class TdsStub:
    def __init__(
        self,
        version: str = "2022",
        *,
        addresses: tuple[str, ...] | list[str] = ("127.0.0.1",),
        port: int = 0,
        statements: dict[str, tuple[str, list[str]]] | None = None,
        profile: str = "readonly",
        topology: str = "standalone",
        username: str = "netmon-test",
        password: str | None = None,
        state_dir: str | Path | None = None,
        pki: tds_pki.StubPki | None = None,
        server_name: str = tds_pki.SERVER_NAME,
        keytab: str | Path | None = None,
        kerberos_users: list[str] | None = None,
        capture: dict[str, Any] | None = None,
        allowed_contexts: tuple[str, ...] | list[str] | None = None,
    ) -> None:
        self.version = version
        # [infra-S7] S7-Q2: with a list, a database context outside it (LOGIN7's database, a `USE [x];`, a catalog
        # statement run there) is a violation (logged, recorded, still answered). None = no such rule (as before).
        # A capture file may carry it (`allowed_contexts`, the SharePoint fixtures: ["master", "msdb"]).
        if allowed_contexts is None and capture is not None:
            allowed_contexts = capture.get("allowed_contexts")
        self.allowed_contexts = (
            None if allowed_contexts is None else tuple(str(d).lower() for d in allowed_contexts)
        )
        self.profile = profile
        self.topology = topology
        self.tables = tds_catalog.tables(version, profile, topology)
        self._product: str | None = None
        if capture is not None:  # a `netmon infra-capture` file of a db binding (S5-Q4)
            self.tables, self._product, self.version = tds_catalog.tables_from_capture(
                capture, profile
            )
        self._table_of: dict[str, str] = {}  # query id → table (default: the same name)
        self.addresses = list(addresses)
        self._want_port = port
        self.port = 0
        self.username = username
        self._password = password or secrets.token_urlsafe(18)
        self._tmp = None
        if state_dir is None:
            self._tmp = tempfile.TemporaryDirectory(prefix="tds-stub-")
            state_dir = self._tmp.name
        self.state_dir = Path(state_dir)
        # pki: share another stub's CA (e.g. a routing target the client would trust)
        self.pki = pki or tds_pki.StubPki(self.state_dir, self.addresses, server_name)
        self.ca_file = self.pki.ca_file
        self.server_name = self.pki.name  # the certificate CN
        self.cert_sha256 = self.pki.leaf("good").cert_sha256
        self.statements: dict[str, tuple[str, list[str]]] = {}
        for qid, (text, cols) in (statements or {}).items():
            self.add_statement(qid, text, cols)
        # SSPI: Kerberos needs a keytab with MSSQLSvc/<name>:<port> (set_keytab once the port is
        # known); NTLM accepts <username> / EXAMPLE\\<username> with the run's password
        self.keytab = str(keytab) if keytab else None
        self.kerberos_users = list(kerberos_users) if kerberos_users is not None else None
        self._ntlm_store: str | None = None
        self.log: list[dict[str, Any]] = []
        self.violations: list[dict[str, Any]] = []
        self.batches: list[str] = []
        self._faults: dict[str | None, dict[str, dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._listeners: list[socket.socket] = []
        self._conns: set[socket.socket] = set()
        self._threads: list[threading.Thread] = []
        self._ids = itertools.count(1)

    def __repr__(self) -> str:
        return (
            f"TdsStub(version={self.version!r}, profile={self.profile!r}, "
            f"addresses={self.addresses!r}, port={self.port})"
        )

    # ---------------------------------------------------------------- public API
    @property
    def password(self) -> str:
        """The run's login password, generated per instance; never logged."""
        return self._password

    @property
    def host(self) -> str:
        return self.addresses[0]

    def add_statement(
        self, query_id: str, text: str, columns: list[str], table: str | None = None
    ) -> None:
        """A catalog statement answered from ``table`` (default: the table named like the query
        id), so several texts can read one table (e.g. the connection test's own ``about``)."""
        table = table or query_id
        if table not in self.tables:
            raise ValueError(f"no table for query id {table!r}; known: {sorted(self.tables)}")
        self.statements[query_id] = (text, list(columns))
        self._table_of[query_id] = table

    def set_keytab(self, keytab: str | Path, kerberos_users: list[str] | None = None) -> None:
        """The Kerberos acceptor's keytab (``MSSQLSvc/<name>:<port>``); ``kerberos_users``:
        the initiator principals allowed to log in (None: any principal the keytab accepts)."""
        self.keytab = str(keytab)
        if kerberos_users is not None:
            self.kerberos_users = list(kerberos_users)

    @property
    def kerberos_spn(self) -> str:
        """The SPN a client should ask for: ``MSSQLSvc/<server_name>:<port>``."""
        return f"MSSQLSvc/{self.server_name}:{self.port}"

    def set_fault(self, name: str, *args: Any, address: str | None = None, **kw: Any) -> None:
        if name not in FAULTS:
            raise ValueError(f"unknown fault {name!r}; known: {FAULTS}")
        if name == "tls_cert":
            kw["variant"] = args[0] if args else kw.get("variant", "")
            self.pki.leaf(kw["variant"])  # validates and generates now
        elif name == "hang":
            kw["stage"] = args[0] if args else kw.get("stage", "")
            if kw["stage"] not in HANG_STAGES:
                raise ValueError(f"hang stage must be one of {HANG_STAGES}")
        elif name == "routing" and "to" not in kw:
            raise ValueError("routing needs to=(host, port)")
        elif args:
            raise TypeError(f"fault {name!r} takes keyword arguments only")
        with self._lock:
            self._faults.setdefault(address, {})[name] = kw

    def clear_faults(self) -> None:
        with self._lock:
            self._faults.clear()

    def entries(self, stage: str | None = None, addr: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            return [
                e
                for e in self.log
                if (stage is None or e["stage"] == stage) and (addr is None or e["addr"] == addr)
            ]

    def wait_for(
        self, stage: str, count: int = 1, timeout: float = 5.0, addr: str | None = None
    ) -> list[dict[str, Any]]:
        """The log entries of ``stage`` once there are ``count`` of them (the server threads log
        after the client returns, e.g. ``close``); AssertionError after ``timeout``."""
        deadline = time.monotonic() + timeout
        while True:
            found = self.entries(stage, addr)
            if len(found) >= count:
                return found
            if time.monotonic() > deadline:
                raise AssertionError(f"tds stub: {len(found)} of {count} {stage!r} log entries")
            time.sleep(0.01)

    def stages(self, conn: int | None = None) -> list[str]:
        return [e["stage"] for e in self.entries() if conn is None or e["conn"] == conn]

    def login7_with_password(self, addr: str | None = None) -> int:
        return sum(1 for e in self.entries("login7", addr) if e["has_password"])

    def catalog_query_ids(self) -> list[str]:
        """The query ids of the catalog statements received, in order (the read-only proof)."""
        return [e["query_id"] for e in self.entries("batch") if e["kind"] == "catalog"]

    def info(self) -> dict[str, Any]:
        """The READY facts (never the password)."""
        return {
            "host": self.host,
            "addresses": self.addresses,
            "port": self.port,
            "server_name": self.server_name,
            "ca_file": self.ca_file,
            "cert_sha256": self.cert_sha256,
            "version": self.version,
            "profile": self.profile,
            "topology": self.topology,
            "username": self.username,
            "login": "per_run",
            "synthetic": tds_catalog.SYNTHETIC,
            "product_version": self._product_version(),
            "capture": self._product is not None,
            "allowed_contexts": None
            if self.allowed_contexts is None
            else list(self.allowed_contexts),
            "state_dir": str(self.state_dir),
        }

    def start(self) -> TdsStub:
        for attempt in range(20):
            port = self._want_port
            socks: list[socket.socket] = []
            try:
                for addr in self.addresses:
                    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    socks.append(s)
                    s.bind((addr, port))
                    port = s.getsockname()[1]
                    s.listen(16)
            except OSError:
                for s in socks:
                    s.close()
                if self._want_port or attempt == 19:
                    raise
                continue
            self._listeners, self.port = socks, port
            break
        for s in self._listeners:
            s.settimeout(0.2)
            t = threading.Thread(target=self._accept_loop, args=(s,), daemon=True)
            t.start()
            self._threads.append(t)
        return self

    def stop(self) -> None:
        self._stopping.set()
        for s in self._listeners:
            s.close()
        with self._lock:
            conns = list(self._conns)
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()
        for t in self._threads:
            t.join(timeout=5)
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None

    def __enter__(self) -> TdsStub:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # ---------------------------------------------------------------- internals
    def _log(self, conn: int, addr: str, stage: str, **kw: Any) -> None:
        with self._lock:
            self.log.append(
                {"t": time.monotonic(), "conn": conn, "addr": addr, "stage": stage, **kw}
            )

    def _fault(self, addr: str, name: str) -> dict[str, Any] | None:
        with self._lock:
            for key in (addr, None):
                f = self._faults.get(key, {}).get(name)
                if f is not None:
                    return dict(f)
        return None

    def _hang(self, conn: int, addr: str, stage: str) -> bool:
        f = self._fault(addr, "hang")
        if not f or f["stage"] != stage:
            return False
        self._log(conn, addr, "hang", at=stage)
        self._stopping.wait(f.get("seconds"))
        return True

    def _accept_loop(self, lsock: socket.socket) -> None:
        try:
            addr = lsock.getsockname()[0]
        except OSError:  # stop() closed the listener before this thread ran (EBADF)
            return
        while not self._stopping.is_set():
            try:
                c, peer = lsock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            cid = next(self._ids)
            with self._lock:
                self._conns.add(c)
            self._log(cid, addr, "connect", peer=f"{peer[0]}:{peer[1]}")
            t = threading.Thread(target=self._serve, args=(c, cid, addr), daemon=True)
            t.start()
            self._threads.append(t)

    def _serve(self, c: socket.socket, cid: int, addr: str) -> None:
        reason = "done"
        try:
            c.settimeout(None)
            reason = self._session(c, cid, addr) or "done"
        except Closed:
            reason = "peer_closed"
        except (OSError, ssl.SSLError) as e:
            reason = "stopped" if self._stopping.is_set() else f"error: {e.__class__.__name__}"
        except Exception as e:  # noqa: BLE001 - a stub bug: logged, never a crashed thread
            reason = f"stub_error: {e.__class__.__name__}"
            self._log(cid, addr, "stub_error", error=e.__class__.__name__)
        finally:
            with self._lock:
                self._conns.discard(c)
            try:
                c.close()
            except OSError:
                pass
            self._log(cid, addr, "close", reason=reason)

    def _ctx(self, addr: str, sni: list[str], strict: bool = False) -> ssl.SSLContext:
        f = self._fault(addr, "tls_cert")
        leaf = self.pki.leaf(f["variant"] if f else "good")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(leaf.cert_file, leaf.key_file)
        ctx.sni_callback = lambda _obj, name, _ctx: sni.append(name or "") and None
        if strict:
            ctx.set_alpn_protocols(["tds/8.0"])
        return ctx

    def _session(self, c: socket.socket, cid: int, addr: str) -> str | None:
        plain = Plain(c)
        first = c.recv(1, socket.MSG_PEEK)
        if not first:
            return "peer_closed"
        strict = self._fault(addr, "strict_only") is not None
        t: Plain | Tls
        if first[0] == 0x16:  # a TLS record first: TDS 8 (strict)
            if not strict:
                self._log(cid, addr, "tls_failed", mode="strict", error="tls_first_not_enabled")
                return "tls_first_refused"
            t = self._strict_handshake(c, cid, addr)
            if t is None:
                return "tls_failed"
            typ, payload = read_message(t)
            if typ != PKT_PRELOGIN:
                self._log(cid, addr, "violation", what="expected prelogin", packet=typ)
                return "protocol"
            self._log(cid, addr, "prelogin", encrypted=True, client_encryption=None)
            send_message(t, PKT_REPLY, build_prelogin(self._product_version(), ENCRYPT_NOT_SUP))
            return self._after_prelogin(t, cid, addr, login_only=False)

        typ, payload = read_message(plain)
        if typ != PKT_PRELOGIN:
            self._log(cid, addr, "violation", what="expected prelogin", packet=typ)
            return "protocol"
        opts = parse_prelogin(payload)
        client_enc = opts.get(PL_ENCRYPTION, b"\x02")[0]
        self._log(
            cid,
            addr,
            "prelogin",
            encrypted=False,
            client_encryption=ENC_NAMES.get(client_enc, str(client_enc)),
        )
        if strict:
            return "strict_required"
        if self._hang(cid, addr, "prelogin"):
            return "hang"
        drop = self._fault(addr, "drop_after_prelogin")
        if drop is not None and not drop.get("answer", False):
            return "dropped_before_answer"
        if self._fault(addr, "encrypt_not_sup") is not None:
            answer = ENCRYPT_NOT_SUP
        elif self._fault(addr, "encrypt_off") is not None:
            answer = ENCRYPT_OFF
        else:
            answer = ENCRYPT_ON if client_enc == ENCRYPT_ON else ENCRYPT_REQ
        send_message(plain, PKT_REPLY, build_prelogin(self._product_version(), answer))
        if drop is not None:
            return "dropped_after_answer"
        if answer == ENCRYPT_REQ and client_enc == ENCRYPT_NOT_SUP:
            return "client_cannot_encrypt"
        tls_needed = answer != ENCRYPT_NOT_SUP and client_enc != ENCRYPT_NOT_SUP
        login_only = answer == ENCRYPT_OFF and client_enc == ENCRYPT_OFF
        t = plain
        if tls_needed:
            if self._hang(cid, addr, "tls"):
                return "hang"
            tt = self._tds_handshake(c, plain, cid, addr)
            if tt is None:
                return "tls_failed"
            t = tt
        return self._after_prelogin(t, cid, addr, login_only=login_only, plain=plain)

    def _product_version(self) -> str:
        return self._product or tds_catalog.VERSIONS[self.version]["ProductVersion"]

    def _tls_done(self, cid: int, addr: str, obj: ssl.SSLObject, mode: str, sni: list[str]) -> None:
        f = self._fault(addr, "tls_cert")
        variant = f["variant"] if f else "good"
        self._log(
            cid,
            addr,
            "tls_done",
            mode=mode,
            version=obj.version(),
            cert=variant,
            cert_sha256=self.pki.leaf(variant).cert_sha256,
            alpn=obj.selected_alpn_protocol(),
            server_name=sni[0] if sni else None,
        )

    def _tds_handshake(self, c: socket.socket, plain: Plain, cid: int, addr: str) -> Tls | None:
        """TLS whose handshake records travel inside PRELOGIN packets (TDS 7.x)."""
        inc, out = ssl.MemoryBIO(), ssl.MemoryBIO()
        sni: list[str] = []
        obj = self._ctx(addr, sni).wrap_bio(inc, out, server_side=True)
        try:
            while True:
                try:
                    typ, payload = read_message(plain)
                except Closed:
                    self._log(cid, addr, "tls_failed", mode="tds7", error="peer_closed")
                    return None
                if typ != PKT_PRELOGIN:
                    self._log(cid, addr, "tls_failed", mode="tds7", error=f"packet {typ}")
                    return None
                inc.write(payload)
                done = True
                try:
                    obj.do_handshake()
                except ssl.SSLWantReadError:
                    done = False
                data = out.read()
                if data:
                    send_message(plain, PKT_PRELOGIN, data)
                if done:
                    break
        except ssl.SSLError as e:
            data = out.read()
            if data:
                try:
                    send_message(plain, PKT_PRELOGIN, data)
                except OSError:
                    pass
            self._log(cid, addr, "tls_failed", mode="tds7", error=e.reason or e.__class__.__name__)
            return None
        self._tls_done(cid, addr, obj, "tds7", sni)
        return Tls(c, obj, inc, out)

    def _strict_handshake(self, c: socket.socket, cid: int, addr: str) -> Tls | None:
        """TDS 8: TLS directly on the socket before any TDS packet (ALPN tds/8.0)."""
        inc, out = ssl.MemoryBIO(), ssl.MemoryBIO()
        sni: list[str] = []
        obj = self._ctx(addr, sni, strict=True).wrap_bio(inc, out, server_side=True)
        try:
            while True:
                try:
                    obj.do_handshake()
                    c.sendall(out.read())
                    break
                except ssl.SSLWantReadError:
                    data = out.read()
                    if data:
                        c.sendall(data)
                    raw = c.recv(65536)
                    if not raw:
                        self._log(cid, addr, "tls_failed", mode="strict", error="peer_closed")
                        return None
                    inc.write(raw)
        except ssl.SSLError as e:
            self._log(
                cid, addr, "tls_failed", mode="strict", error=e.reason or e.__class__.__name__
            )
            return None
        self._tls_done(cid, addr, obj, "strict", sni)
        return Tls(c, obj, inc, out)

    def _after_prelogin(
        self, t: Plain | Tls, cid: int, addr: str, *, login_only: bool, plain: Plain | None = None
    ) -> str | None:
        typ, payload = read_message(t)
        if typ != PKT_LOGIN7:
            self._log(cid, addr, "violation", what="expected login7", packet=typ)
            return "protocol"
        login = parse_login7(payload)
        given = login.pop("_password")
        first_token = login.pop("_sspi")
        self._log(cid, addr, "login7", encrypted=t.encrypted, **login)
        if login_only and plain is not None:
            t = plain  # ENCRYPT_OFF on both sides: TLS for LOGIN7 only
        if self._hang(cid, addr, "login"):
            return "hang"
        failed = self._fault(addr, "login_failed")
        reply = b""
        if login["integrated_security"]:
            del given
            done = self._sspi_login(t, cid, addr, first_token)
            if done is None:
                return "login_failed"
            who, final_token = done
            ok = True
            if final_token:  # e.g. the Kerberos AP-REP (mutual authentication)
                reply += tok_sspi(final_token)
        else:
            who = login["user"]
            user_ok = hmac.compare_digest(login["user"].encode(), self.username.encode())
            pw_ok = hmac.compare_digest(given.encode(), self._password.encode())
            del given
            ok = user_ok and pw_ok
        if failed is not None or not ok:
            f = failed or {}
            number = f.get("number", 18456)
            state = f.get("state", 1 if failed is not None else 8)
            message = f.get("message") or LOGIN_FAILED_TEXT.format(user=who)
            self._log(cid, addr, "login_failed", number=number, state=state)
            send_message(
                t, PKT_REPLY, tok_error(number, message, cls=14, state=state) + tok_done(DONE_ERROR)
            )
            return "login_failed"
        db = login["database"] or "master"
        reply += (
            tok_envchange(1, db, "master")
            + tok_envchange(4, "4096", "4096")
            + tok_loginack(self._product_version())
        )
        route = self._fault(addr, "routing")
        self._log(cid, addr, "login_ack", database=db)
        if route is not None:
            host, port = route["to"]
            reply += tok_routing(host, int(port))
            self._log(cid, addr, "routing_sent", to=f"{host}:{port}")
        send_message(t, PKT_REPLY, reply + tok_done())
        return self._requests(t, cid, addr, encrypted=t.encrypted, database=db)

    def _acceptor(self, mech: str) -> Any:
        if mech in ("krb5", "spnego-krb5"):
            if not self.keytab:
                raise tds_sspi.SspiError("kerberos: the stub has no keytab")
            return tds_sspi.KerberosAcceptor(self.keytab)
        if mech == "ntlm":
            with self._lock:
                if self._ntlm_store is None:
                    store = self.state_dir / "ntlm.users"
                    users = [self.username, f"{DOMAIN}\\{self.username}"]
                    tds_sspi.write_ntlm_store(store, users, self._password)
                    self._ntlm_store = str(store)
            return tds_sspi.NtlmAcceptor(self._ntlm_store, self.server_name)
        raise tds_sspi.SspiError(f"unsupported mechanism {mech}")

    def _sspi_login(
        self, t: Plain | Tls, cid: int, addr: str, token: bytes
    ) -> tuple[str, bytes] | None:
        """Integrated authentication: the first token came in LOGIN7, continuations arrive as
        packet type 0x10 (LOGIN7) or 0x11 (SSPI), whichever the client uses (logged). Returns
        (initiator, final server token) or None after sending the login error."""
        mech = tds_sspi.mechanism(token)
        spn = tds_sspi.kerberos_spn(token) if "krb5" in mech else None
        facts: dict[str, Any] = {}
        self._log(
            cid,
            addr,
            "sspi",
            seq=0,
            packet_type=PKT_LOGIN7,
            mechanism=mech,
            length=len(token),
            spn=spn,
        )
        acc: Any = None
        seq = 0
        try:
            acc = self._acceptor(mech)
            while True:
                out = acc.step(token)
                if acc.complete:
                    break
                if not out:
                    raise tds_sspi.SspiError("the acceptor has no token to send")
                send_message(t, PKT_REPLY, tok_sspi(out))
                typ, token = read_message(t)
                seq += 1
                if typ not in (PKT_LOGIN7, PKT_SSPI):
                    self._log(cid, addr, "violation", what="expected an SSPI token", packet=typ)
                    raise tds_sspi.SspiError(f"packet type {typ} during SSPI")
                if "ntlm" in mech:
                    facts = tds_sspi.ntlm_facts(token)
                    spn = facts.get("target", spn)
                self._log(
                    cid,
                    addr,
                    "sspi",
                    seq=seq,
                    packet_type=typ,
                    packet=PACKET_NAMES.get(typ, str(typ)),
                    mechanism=mech,
                    length=len(token),
                    spn=spn,
                    **{k: facts[k] for k in ("user", "domain") if k in facts},
                )
        except tds_sspi.SspiError as e:
            self._log(cid, addr, "sspi_failed", mechanism=mech, error=e.reason, spn=spn, rounds=seq)
            if "ntlm" in mech:
                who = "\\".join(x for x in (facts.get("domain"), facts.get("user")) if x)
                number, text = 18456, LOGIN_FAILED_TEXT.format(user=who)
            else:
                number, text = 18452, UNTRUSTED_DOMAIN_TEXT
            send_message(
                t, PKT_REPLY, tok_error(number, text, cls=14, state=1) + tok_done(DONE_ERROR)
            )
            return None
        initiator = acc.initiator
        target = acc.target or spn
        self._log(
            cid,
            addr,
            "sspi_done",
            mechanism=mech,
            initiator=initiator,
            spn=target,
            rounds=seq + 1,
            final_token=bool(out),
        )
        if (
            self.kerberos_users is not None
            and "krb5" in mech
            and initiator not in self.kerberos_users
        ):
            self._log(cid, addr, "login_failed", number=18456, state=5)
            send_message(
                t,
                PKT_REPLY,
                tok_error(18456, LOGIN_FAILED_TEXT.format(user=initiator), cls=14, state=5)
                + tok_done(DONE_ERROR),
            )
            return None
        return initiator, out

    def _requests(
        self, t: Plain | Tls, cid: int, addr: str, *, encrypted: bool, database: str = "master"
    ) -> str | None:
        current = {"database": database}  # DB_NAME() of this connection
        self._context_check(cid, addr, database, "login database")
        tran = 0
        while True:
            typ, payload = read_message(t)
            if typ == PKT_SQL_BATCH:
                self._batch(t, cid, addr, parse_batch(payload), encrypted, current)
            elif typ == PKT_TRANS:
                req = struct.unpack_from("<H", payload, struct.unpack_from("<I", payload, 0)[0])[0]
                self._log(cid, addr, "trans", request=req)
                if req == 5:  # begin
                    tran += 1
                    reply = tok_envchange_bytes(8, struct.pack("<Q", tran), b"")
                elif req in (7, 8):  # commit / rollback
                    reply = tok_envchange_bytes(9 if req == 7 else 10, b"", struct.pack("<Q", tran))
                else:
                    reply = b""
                send_message(t, PKT_REPLY, reply + tok_done())
            elif typ == PKT_ATTENTION:
                self._log(cid, addr, "attention")
                send_message(t, PKT_REPLY, tok_done(DONE_ATTN))
            else:
                self._log(cid, addr, "violation", what=f"packet {PACKET_NAMES.get(typ, typ)}")
                with self._lock:
                    self.violations.append({"conn": cid, "addr": addr, "packet": typ})
                send_message(
                    t,
                    PKT_REPLY,
                    tok_error(VIOLATION_ERROR, "tds stub: request type not supported")
                    + tok_done(DONE_ERROR),
                )

    def _batch(
        self,
        t: Plain | Tls,
        cid: int,
        addr: str,
        text: str,
        encrypted: bool,
        current: dict[str, str] | None = None,
    ) -> None:
        current = current if current is not None else {"database": "master"}
        with self._lock:
            self.batches.append(text)
        norm = normalise_statement(text)
        digest = hashlib.sha256(norm.encode()).hexdigest()[:16]
        m = SESSION_BATCH.fullmatch(text)
        if m:
            self._log(
                cid, addr, "batch", kind="session", lock_timeout_ms=int(m["ms"]), digest=digest
            )
            send_message(t, PKT_REPLY, tok_done())
            return
        m = USE_BATCH.fullmatch(text)
        if m:
            db = m["db"].replace("]]", "]")
            old, current["database"] = current["database"], db
            self._log(cid, addr, "batch", kind="use", database=db, digest=digest)
            self._context_check(cid, addr, db, "use")
            send_message(t, PKT_REPLY, tok_envchange(1, db, old) + tok_done())
            return
        qid = next(
            (q for q, (s, _) in self.statements.items() if normalise_statement(s) == norm), None
        )
        if qid is None:
            self._log(cid, addr, "violation", what="statement outside the catalog", digest=digest)
            with self._lock:
                self.violations.append({"conn": cid, "addr": addr, "digest": digest, "text": text})
            send_message(
                t,
                PKT_REPLY,
                tok_error(VIOLATION_ERROR, "tds stub: statement outside the catalog")
                + tok_done(DONE_ERROR),
            )
            return
        self._log(cid, addr, "batch", kind="catalog", query_id=qid, digest=digest)
        self._context_check(cid, addr, current["database"], "statement", query_id=qid)
        if self._hang(cid, addr, "batch"):
            raise Closed()
        slow = self._fault(addr, "slow_query")
        if slow is not None:
            self._stopping.wait(float(slow.get("seconds", 5)))
        if self._fault(addr, "lock_timeout") is not None:
            send_message(
                t,
                PKT_REPLY,
                tok_error(1222, "Lock request time out period exceeded.") + tok_done(DONE_ERROR),
            )
            return
        name = self._table_of.get(qid, qid)
        table = self.tables[name]
        if isinstance(table, dict) and "error" in table:
            number, cls, message = table["error"]
            send_message(t, PKT_REPLY, tok_error(number, message, cls=cls) + tok_done(DONE_ERROR))
            return
        _, columns = self.statements[qid]
        if name in tds_catalog.PER_DATABASE:  # DB_NAME(): the current database's rows only
            table = [r for r in table if r.get("database_name") == current["database"]]
        rows = [
            {**r, "encrypt_option": "TRUE" if encrypted else "FALSE"}
            if "encrypt_option" in r
            else r
            for r in table
        ]
        send_message(t, PKT_REPLY, result_set(columns, rows))

    def _context_check(self, cid: int, addr: str, db: str, how: str, **kw: Any) -> None:
        """[infra-S7] S7-Q2 a database context outside ``allowed_contexts`` → a ``violation``
        (``what: "database context"``, ``via``: login database | use | statement)."""
        if self.allowed_contexts is None or db.lower() in self.allowed_contexts:
            return
        self._log(cid, addr, "violation", what="database context", via=how, database=db, **kw)
        with self._lock:
            self.violations.append(
                {"conn": cid, "addr": addr, "what": "database context", "via": how, "database": db, **kw}
            )


# ------------------------------------------------------------------ CLI
def serve_control(stub: TdsStub) -> tuple[Any, str]:
    """The CLI's control API on 127.0.0.1 (plain HTTP, never the TDS port; nothing secret in it):
    ``GET /log`` → ``{"entries", "violations", "catalog_query_ids"}``; ``POST /tables``
    ``{"name", "rows"}`` replaces a table; ``POST /fault`` ``{"name", "address"?, "kw"?}``;
    ``DELETE /fault`` clears the faults."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None:  # quiet
            return

        def _send(self, code: int, body: Any) -> None:
            data = json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> Any:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self) -> None:  # noqa: N802
            if self.path.rstrip("/") == "/log":
                self._send(
                    200,
                    {
                        "entries": stub.entries(),
                        "violations": stub.violations,
                        "catalog_query_ids": stub.catalog_query_ids(),
                    },
                )
            else:
                self._send(404, {"error": "unknown path"})

        def do_POST(self) -> None:  # noqa: N802
            try:
                b = self._body()
                if self.path.rstrip("/") == "/tables":
                    if b.get("name") not in stub.tables:
                        raise ValueError(f"unknown table {b.get('name')!r}")
                    stub.tables[b["name"]] = b["rows"]
                elif self.path.rstrip("/") == "/fault":
                    kw = dict(b.get("kw") or {})
                    if "to" in kw:
                        kw["to"] = tuple(kw["to"])
                    stub.set_fault(b["name"], address=b.get("address"), **kw)
                else:
                    self._send(404, {"error": "unknown path"})
                    return
            except (ValueError, KeyError, TypeError) as exc:
                self._send(400, {"error": str(exc)})
                return
            self._send(200, {"ok": True})

        def do_DELETE(self) -> None:  # noqa: N802
            if self.path.rstrip("/") == "/fault":
                stub.clear_faults()
                self._send(200, {"ok": True})
            else:
                self._send(404, {"error": "unknown path"})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _parse_fault(spec: str) -> tuple[str, dict[str, Any]]:
    name, _, arg = spec.partition("=")
    kw = json.loads(arg) if arg else {}
    if not isinstance(kw, dict):
        raise SystemExit(f"--fault {name}: the value must be a JSON object")
    return name, kw


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--password-stdin", action="store_true", required=True)
    ap.add_argument("--version", default="2022", choices=sorted(tds_catalog.VERSIONS))
    ap.add_argument("--profile", default="readonly", choices=tds_catalog.PROFILES)
    ap.add_argument("--topology", default="standalone", choices=tds_catalog.TOPOLOGIES)
    ap.add_argument(
        "--mssql-catalog",
        action="store_true",
        help="answer the product's shipped statements (tds_mssql.py; backend interpreter)",
    )
    ap.add_argument("--instance-name", help="the about row's instance_name (a named instance)")
    ap.add_argument("--capture", help="serve a `netmon infra-capture` file of a db binding")
    ap.add_argument(
        "--control", action="store_true", help="serve the control API (READY control_url)"
    )
    ap.add_argument("--user", default="netmon-test")
    ap.add_argument("--host", action="append", help="listen address (repeatable)")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--server-name", default=tds_pki.SERVER_NAME, help="certificate CN")
    ap.add_argument("--state-dir")
    ap.add_argument("--statements", help='JSON file {query_id: {"text": ..., "columns": [...]}}')
    ap.add_argument("--fault", action="append", default=[], help='NAME or NAME={"kw": ...}')
    ap.add_argument("--log", help="write the request log here (JSON lines) on exit")
    ap.add_argument(
        "--allowed-context",
        action="append",
        default=None,
        help="[infra-S7] a database context allowed (repeatable); others are violations",
    )
    a = ap.parse_args(argv)
    password = sys.stdin.readline().rstrip("\r\n")
    if len(password) < 12:
        print("the password on stdin must have at least 12 characters", file=sys.stderr)
        return 2
    statements = {}
    if a.statements:
        raw = json.loads(Path(a.statements).read_text(encoding="utf-8"))
        statements = {q: (v["text"], v["columns"]) for q, v in raw.items()}
    stub = TdsStub(
        a.version,
        addresses=a.host or ["127.0.0.1"],
        port=a.port,
        profile=a.profile,
        topology=a.topology,
        statements=statements,
        username=a.user,
        password=password,
        state_dir=a.state_dir,
        server_name=a.server_name,
        capture=json.loads(Path(a.capture).read_text(encoding="utf-8")) if a.capture else None,
        allowed_contexts=a.allowed_context,
    )
    del password
    if a.mssql_catalog:
        import tds_mssql

        tds_mssql.register(stub)
    if a.instance_name:
        stub.tables["about"][0]["instance_name"] = a.instance_name
    for spec in a.fault:
        name, kw = _parse_fault(spec)
        if name == "routing" and "to" in kw:
            kw["to"] = tuple(kw["to"])
        stub.set_fault(name, **kw)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    stub.start()
    info = stub.info()
    srv = None
    if a.control:
        srv, info["control_url"] = serve_control(stub)
    print("READY " + json.dumps(info), flush=True)
    stop.wait()
    if srv is not None:
        srv.shutdown()
    log = stub.entries()
    stub.stop()
    if a.log:
        with open(a.log, "w", encoding="utf-8") as f:
            for e in log:
                f.write(json.dumps(e, default=str) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
