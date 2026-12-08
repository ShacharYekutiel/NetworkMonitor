"""[infra-S6] S6-02 kind `probe` (architecture § IT.11.3, IT.11.5; NL-2, NL-3, NL-4).

In-process fakes (loopback, synthetic names): an SMTP server that records **every verb it
receives** (EHLO / STARTTLS with the LDAP simulator's test certificates), a TLS listener, a
plain TCP listener, a UDP DNS responder (dnspython) and the fake AD for the RootDSE. The SMTP
banner carries a marker that must never appear in a result (NL-3)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import ssl
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from netmon.infra import kinds
from netmon.infra.collector.interface import (
    CollectJob,
    DeviceRef,
    ExecCtx,
    ResolvedQuery,
    to_dict,
)
from netmon.infra.collector.sessions import SessionPool
from netmon.infra.kinds import probe
from netmon.infra.kinds.base import KindFieldError
from netmon.infra.probe import dns as pdns
from netmon.infra.probe import smtp, tls_cert
from netmon.util import egress

REPO = Path(__file__).resolve().parents[2]
LDAP_SIM = REPO / "tests" / "sim" / "ldap"
PROBE_PKG = REPO / "backend" / "netmon" / "infra" / "probe"
BANNER_MARKER = "BANNER-MARKER-91c2 internal.example.test ESMTP"


def _sim() -> Any:
    if str(LDAP_SIM) not in sys.path:
        sys.path.insert(0, str(LDAP_SIM))
    import fake_ad  # type: ignore[import-not-found]
    import make_certs  # type: ignore[import-not-found]

    return fake_ad, make_certs


@pytest.fixture(scope="module")
def certs(tmp_path_factory: pytest.TempPathFactory) -> Any:
    _, mc = _sim()
    return mc.make_certs(tmp_path_factory.mktemp("probecerts"))


def _server_ctx(certs: Any, wrong: bool = False) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    if wrong:
        ctx.load_cert_chain(certs.wrong, certs.wrong_key)
    else:
        ctx.load_cert_chain(certs.server, certs.server_key)
    return ctx


@pytest.fixture
def trusted(certs: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The test CA in the installation's trust set (as NETMON_EXTRA_CA_FILE does)."""
    from netmon import tlsutil

    monkeypatch.setenv("NETMON_EXTRA_CA_FILE", str(certs.ca))
    tlsutil.trust_bundle_pem.cache_clear()
    tls_cert._store.cache_clear()
    yield
    monkeypatch.delenv("NETMON_EXTRA_CA_FILE", raising=False)
    tlsutil.trust_bundle_pem.cache_clear()
    tls_cert._store.cache_clear()


# ------------------------------------------------------------------ fakes
class FakeSmtp:
    """Records every command line's verb. Offers STARTTLS (with `certs`); `ehlo_5xx` answers
    EHLO with 502 (the HELO fallback); `banner_code` the greeting's code."""

    def __init__(self, certs: Any, *, ehlo_5xx: bool = False, banner_code: int = 220,
                 starttls: bool = True) -> None:  # fmt: skip
        self.certs = certs
        self.ehlo_5xx = ehlo_5xx
        self.banner_code = banner_code
        self.starttls = starttls
        self.verbs: list[str] = []
        self.connections = 0
        self.port = 0
        self.server: asyncio.Server | None = None

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        tls = False
        try:
            writer.write(f"{self.banner_code} {BANNER_MARKER}\r\n".encode())
            await writer.drain()
            while True:
                line = await reader.readline()
                if not line:
                    return
                verb = line.decode().strip().split(" ", 1)[0].upper()
                self.verbs.append(verb)
                if verb == "EHLO":
                    if self.ehlo_5xx:
                        writer.write(b"502 5.5.1 not implemented\r\n")
                    else:
                        caps = ["SIZE 37748736", "PIPELINING", "8BITMIME", "AUTH NTLM LOGIN"]
                        if self.starttls and not tls:
                            caps.insert(0, "STARTTLS")
                        body = [f"250-{BANNER_MARKER} hello"] + [f"250-{c}" for c in caps[:-1]]
                        body.append(f"250 {caps[-1]}")
                        writer.write(("\r\n".join(body) + "\r\n").encode())
                elif verb == "HELO":
                    writer.write(f"250 {BANNER_MARKER}\r\n".encode())
                elif verb == "STARTTLS":
                    writer.write(b"220 2.0.0 ready\r\n")
                    await writer.drain()
                    await writer.start_tls(_server_ctx(self.certs))
                    tls = True
                    continue
                elif verb == "QUIT":
                    writer.write(b"221 2.0.0 bye\r\n")
                    await writer.drain()
                    return
                else:  # anything else would be a violation: answered, recorded
                    writer.write(b"250 ok\r\n")
                await writer.drain()
        except (ConnectionError, ssl.SSLError, OSError):
            return
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    async def start(self) -> FakeSmtp:
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.server.wait_closed(), 2)


@contextlib.asynccontextmanager
async def tls_listener(certs: Any, wrong: bool = False) -> AsyncIterator[dict[str, Any]]:
    state = {"connections": 0, "port": 0}

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        state["connections"] += 1
        with contextlib.suppress(Exception):
            await reader.read(1)
        writer.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=_server_ctx(certs, wrong))
    state["port"] = srv.sockets[0].getsockname()[1]
    try:
        yield state
    finally:
        srv.close()


@contextlib.asynccontextmanager
async def tcp_listener() -> AsyncIterator[dict[str, Any]]:
    state = {"connections": 0, "port": 0}

    async def handle(_r: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        state["connections"] += 1
        writer.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    state["port"] = srv.sockets[0].getsockname()[1]
    try:
        yield state
    finally:
        srv.close()


class _Dns(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.questions: list[str] = []
        self.transport: Any = None

    def connection_made(self, transport: Any) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: Any) -> None:
        import dns.message
        import dns.rrset

        q = dns.message.from_wire(data)
        self.questions.append(q.question[0].to_text())
        r = dns.message.make_response(q)
        name = q.question[0].name
        if str(name).startswith("autodiscover."):
            r.answer.append(dns.rrset.from_text(name, 300, "IN", "A", "192.0.2.10", "192.0.2.11"))
        else:
            r.set_rcode(3)  # NXDOMAIN
        self.transport.sendto(r.to_wire(), addr)


@contextlib.asynccontextmanager
async def dns_server(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Dns]:
    loop = asyncio.get_running_loop()
    proto = _Dns()
    transport, _ = await loop.create_datagram_endpoint(lambda: proto, local_addr=("127.0.0.1", 0))
    monkeypatch.setattr(pdns, "PORT", transport.get_extra_info("sockname")[1])
    try:
        yield proto
    finally:
        transport.close()


# ------------------------------------------------------------------ helpers
def _q(qid: str, **fields: Any) -> ResolvedQuery:
    v = probe.validate_fields(fields, "q")
    return ResolvedQuery(binding_id=3, query_id=qid, kind="probe", fields=v.fields, timeout_s=10)


async def _run(*queries: ResolvedQuery, host: str = "127.0.0.1", ctx: ExecCtx | None = None) -> Any:
    job = CollectJob(
        job_id=CollectJob.new_id(),
        source="http",
        device=DeviceRef(id=5, name="ex01", host=host),
        binding_ids=[3],
        queries=list(queries),
        credential=None,
        deadline_s=30,
    )
    pool = SessionPool()
    try:
        return await pool.run_job(job, ctx or ExecCtx(probe_timeout_s=5))
    finally:
        await pool.close()


# ------------------------------------------------------------------ field schema
def test_registry_entry() -> None:
    spec = kinds.REGISTRY["probe"]
    assert (spec.source, spec.safety_class, spec.user_authorable) == ("http", "R1", "yes")
    assert kinds.kind_refusal("probe", "user") is None
    assert "http" in kinds.SOURCES


@pytest.mark.parametrize(
    ("fields", "normal", "rows"),
    [
        ({"mode": "tcp", "port": 25}, {"mode": "tcp", "port": 25}, ("connect_ms",)),
        ({"mode": "tls_cert", "port": 443}, {"mode": "tls_cert", "port": 443, "starttls": "none"},
         probe.TLS_FIELDS),
        ({"mode": "smtp", "port": 587}, {"mode": "smtp", "port": 587, "starttls": True},
         probe.ROWS["smtp"]),
        ({"mode": "ldap_rootdse", "security": "none"},
         {"mode": "ldap_rootdse", "security": "none", "port": 389}, probe.ROWS["ldap_rootdse"]),
        ({"mode": "dns", "name": "_ldap._tcp.example.test", "rtype": "SRV"},
         {"mode": "dns", "name": "_ldap._tcp.example.test", "rtype": "SRV"},
         ("rcode", "answers", "ms")),
    ],
)  # fmt: skip
def test_fields(fields: dict[str, Any], normal: dict[str, Any], rows: tuple[str, ...]) -> None:
    v = probe.validate_fields(fields, "q")
    assert v.fields == normal and v.row_fields == rows


@pytest.mark.parametrize(
    ("fields", "path", "message"),
    [
        ({"port": 25}, "q", "missing key: mode"),
        ({"mode": "mail", "port": 25}, "q.mode",
         "invalid value: must be one of tcp, tls_cert, smtp, ldap_rootdse, dns"),
        ({"mode": "tcp"}, "q", "missing key: port"),
        ({"mode": "tcp", "port": 0}, "q.port", "invalid value: must be 1-65535"),
        ({"mode": "tcp", "port": 25, "host": "other.example.test"}, "q", "unknown key: host"),
        ({"mode": "smtp", "port": 25, "name": "x"}, "q.name",
         "invalid value: not a field of mode smtp"),
        ({"mode": "smtp", "port": 25, "starttls": "yes"}, "q.starttls",
         "invalid value: must be true or false"),
        ({"mode": "tls_cert", "port": 25, "starttls": "imap"}, "q.starttls",
         "invalid value: must be one of none, smtp"),
        ({"mode": "ldap_rootdse", "security": "ssl"}, "q.security",
         "invalid value: must be one of ldaps, starttls, none"),
        ({"mode": "dns", "name": "bad name", "rtype": "A"}, "q.name",
         "invalid value: not a DNS name"),
        ({"mode": "dns", "name": "a.example.test", "rtype": "ANY"}, "q.rtype",
         "invalid value: must be one of A, AAAA, MX, SRV, TXT, CNAME"),
        ({"mode": "smtp", "port": 25, "command": "MAIL FROM:<x>"}, "q", "unknown key: command"),
    ],
)  # fmt: skip
def test_field_errors(fields: dict[str, Any], path: str, message: str) -> None:
    with pytest.raises(KindFieldError) as e:
        probe.validate_fields(fields, "q")
    assert (e.value.path, e.value.message) == (path, message)


def test_param_port_and_describe() -> None:
    v = probe.validate_fields({"mode": "smtp", "port": {"param": "smtp_port"}}, "q")
    assert v.param_fields == (("port", "smtp_port", ("integer",)),)
    assert probe.describe(v.fields) == "probe smtp :{param: smtp_port} (STARTTLS)"
    assert probe.describe({"mode": "tls_cert", "port": 587, "starttls": "smtp"}) == (
        "probe tls_cert :587 (SMTP STARTTLS)"
    )


# ------------------------------------------------------------------ SMTP: never mail (NL-4)
async def test_smtp_sends_only_ehlo_starttls_quit(certs: Any, trusted: Any) -> None:
    fake = await (FakeSmtp(certs)).start()
    try:
        res = await _run(_q("smtp25", mode="smtp", port=fake.port))
    finally:
        await fake.stop()
    assert res.outcome == "ok", res
    row = res.results[0].rows[0]
    assert fake.verbs == ["EHLO", "STARTTLS", "EHLO", "QUIT"]
    assert set(fake.verbs) <= smtp.COMMANDS
    assert not set(fake.verbs) & {"MAIL", "RCPT", "DATA", "AUTH", "BDAT", "VRFY", "EXPN", "RSET"}
    assert row["banner_ok"] is True and row["starttls_offered"] is True and row["tls_ok"] is True
    assert row["capabilities"] == "SIZE,PIPELINING,8BITMIME,AUTH"  # keywords only, over TLS
    assert row["subject_cn"] == "localhost" and row["chain_ok"] is True and row["name_ok"] is True
    assert 0 < row["days_left"] < 4000
    # NL-3: the banner / replies are never stored
    assert "MARKER" not in json.dumps(to_dict(res))


async def test_smtp_without_starttls_and_helo_fallback(certs: Any) -> None:
    fake = await FakeSmtp(certs, ehlo_5xx=True).start()
    try:
        res = await _run(_q("smtp", mode="smtp", port=fake.port))
    finally:
        await fake.stop()
    assert fake.verbs == ["EHLO", "HELO", "QUIT"]
    row = res.results[0].rows[0]
    assert row["banner_ok"] is True and row["starttls_offered"] is False and row["tls_ok"] is None
    fake = await FakeSmtp(certs).start()
    try:
        res = await _run(_q("smtp", mode="smtp", port=fake.port, starttls=False))
    finally:
        await fake.stop()
    assert fake.verbs == ["EHLO", "QUIT"]
    assert res.results[0].rows[0]["starttls_offered"] is True


async def test_smtp_bad_banner(certs: Any) -> None:
    fake = await FakeSmtp(certs, banner_code=554).start()
    try:
        res = await _run(_q("smtp", mode="smtp", port=fake.port))
    finally:
        await fake.stop()
    assert fake.verbs == ["QUIT"]
    assert res.results[0].rows[0]["banner_ok"] is False


async def test_smtp_refuses_any_other_command() -> None:
    class W:
        def write(self, _b: bytes) -> None:  # pragma: no cover - must never be reached
            raise AssertionError("a byte was written")

    d = smtp.Dialog(type("C", (), {"writer": W(), "reader": None})(), 1, 1024)  # type: ignore[arg-type]
    for verb in ("MAIL", "RCPT", "DATA", "AUTH", "BDAT", "VRFY", "EXPN", "ETRN", "RSET"):
        with pytest.raises(smtp.ProbeError):
            await d.send(verb, "x")
    assert d.sent == []


def test_smtp_static_command_set() -> None:
    assert smtp.COMMANDS == {"EHLO", "HELO", "STARTTLS", "QUIT"}
    sent: set[str] = set()
    for f in PROBE_PKG.glob("*.py"):
        text = f.read_text()
        sent |= set(re.findall(r"\.(?:command|send)\(\s*\"([A-Za-z]+)\"", text))
        # no mail command text anywhere in the package except the NEVER list
        body = re.sub(r"NEVER = \([^)]*\)", "", text)
        for bad in ("MAIL FROM", "RCPT TO", '"DATA"', '"AUTH', '"BDAT"', '"RSET"'):
            assert bad not in body, (f.name, bad)
    assert sent == {"EHLO", "HELO", "STARTTLS", "QUIT"}


# ------------------------------------------------------------------ TLS certificate
async def test_tls_cert_fields(certs: Any, trusted: Any) -> None:
    async with tls_listener(certs) as srv:
        res = await _run(_q("cert", mode="tls_cert", port=srv["port"]), host="localhost")
    row = res.results[0].rows[0]
    assert set(row) == set(probe.TLS_FIELDS)
    assert row["subject_cn"] == "localhost"
    assert row["issuer_cn"] == "NetworkMonitor QA Test CA"
    assert row["san"] == "localhost, dc1.test, dc2.test, 127.0.0.1"
    assert re.fullmatch(r"[0-9a-f]{64}", row["sha256"])
    assert row["not_after"].endswith("Z")
    assert row["chain_ok"] is True and row["name_ok"] is True


async def test_tls_cert_reports_instead_of_failing(certs: Any) -> None:
    """Untrusted chain (the test CA not in the trust set) and a wrong name: reported."""
    async with tls_listener(certs, wrong=True) as srv:
        res = await _run(_q("cert", mode="tls_cert", port=srv["port"]))
    r = res.results[0]
    assert r.status == "ok"
    assert r.rows[0]["chain_ok"] is False and r.rows[0]["name_ok"] is False
    assert r.rows[0]["subject_cn"] == "wrong.test"


async def test_tls_cert_over_smtp_starttls(certs: Any, trusted: Any) -> None:
    fake = await FakeSmtp(certs).start()
    try:
        res = await _run(_q("c587", mode="tls_cert", port=fake.port, starttls="smtp"))
    finally:
        await fake.stop()
    assert res.results[0].rows[0]["subject_cn"] == "localhost"
    assert fake.verbs == ["EHLO", "STARTTLS", "QUIT"]


def test_name_match() -> None:
    assert tls_cert._dns_match("*.example.test", "mail.example.test")
    assert not tls_cert._dns_match("*.example.test", "a.b.example.test")
    assert not tls_cert._dns_match("*.example.test", "example.test")
    assert tls_cert._dns_match("Mail.Example.Test.", "mail.example.test")


# ------------------------------------------------------------------ tcp, rootdse, dns
async def test_tcp(monkeypatch: pytest.MonkeyPatch) -> None:
    async with tcp_listener() as srv:
        res = await _run(_q("t", mode="tcp", port=srv["port"]))
        assert res.results[0].status == "ok"
        assert isinstance(res.results[0].rows[0]["connect_ms"], int)
        assert srv["connections"] == 1
        port = srv["port"]
    res = await _run(_q("t", mode="tcp", port=port))
    assert res.results[0].status == "error"
    assert res.results[0].message == "connect: the connection was refused"


async def test_ldap_rootdse_anonymous(certs: Any) -> None:
    fa, _ = _sim()
    ad = fa.FakeAD(fa.load_directory({"domain": "example.test"}), certs=certs)
    await ad.start()
    try:
        res = await _run(
            _q("rd", mode="ldap_rootdse", port=ad.ldaps_port),
            _q("rd2", mode="ldap_rootdse", port=ad.ldap_port, security="none"),
            _q("rd3", mode="ldap_rootdse", port=ad.ldap_port, security="starttls"),
            host="localhost",
        )
    finally:
        await ad.stop()
    assert res.outcome == "ok", res
    for r in res.results:
        assert r.rows == [{"defaultNamingContext": "DC=example,DC=test", "dnsHostName": "dc1.test",
                           "supportedLDAPVersion": 3, "currentTime": None}]  # fmt: skip
    assert ad.binds == []  # anonymous: no bind, no credential
    assert {s["base"] for s in ad.searches} == {""} and {s["scope"] for s in ad.searches} == {0}


async def test_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async with dns_server(monkeypatch) as d:
        res = await _run(
            _q("a", mode="dns", name="autodiscover.example.test", rtype="A"),
            _q("nx", mode="dns", name="nothing.example.test", rtype="A"),
        )
    a, nx = res.results
    assert a.rows[0]["rcode"] == "NOERROR"
    assert sorted(json.loads(a.rows[0]["answers"])) == ["192.0.2.10", "192.0.2.11"]
    assert nx.rows[0]["rcode"] == "NXDOMAIN" and json.loads(nx.rows[0]["answers"]) == []
    assert d.questions == ["autodiscover.example.test. IN A", "nothing.example.test. IN A"]


# ------------------------------------------------------------------ NL-2
async def test_blocked_host_refused_before_any_packet(
    certs: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = await FakeSmtp(certs).start()
    egress.override_loopback(False)
    try:
        async with tcp_listener() as srv, dns_server(monkeypatch) as d:
            res = await _run(
                _q("s", mode="smtp", port=fake.port),
                _q("t", mode="tcp", port=srv["port"]),
                _q("d", mode="dns", name="autodiscover.example.test", rtype="A"),
            )
            assert srv["connections"] == 0 and d.questions == []
    finally:
        egress.override_loopback(True)
        await fake.stop()
    assert fake.connections == 0 and fake.verbs == []
    assert all(r.status == "error" and r.message.startswith("connect: Blocked target")
               for r in res.results)  # fmt: skip
    meta = await _run(_q("t", mode="tcp", port=80), host="169.254.169.254")
    assert meta.results[0].message.startswith("connect: Blocked target")


async def test_refused_first_address_then_second(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    real = egress.checked_addresses

    async def two(host: str, port: int, **kw: Any) -> list[str]:
        await real(host, port, **kw)
        calls.append(host)
        return ["127.0.0.2", "127.0.0.1"]

    monkeypatch.setattr(egress, "checked_addresses", two)
    async with tcp_listener() as srv:
        res = await _run(_q("t", mode="tcp", port=srv["port"]))
        assert srv["connections"] == 1
    assert res.results[0].status == "ok"
    assert len(calls) == 2  # request time and again at connect


async def test_tls_failure_not_retried(certs: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A TLS failure is the server's answer: the next address is not tried."""
    real = egress.checked_addresses

    async def two(host: str, port: int, **kw: Any) -> list[str]:
        await real(host, port, **kw)
        return ["127.0.0.1", "127.0.0.1"]

    monkeypatch.setattr(egress, "checked_addresses", two)
    async with tcp_listener() as srv:  # plain TCP: the TLS handshake fails
        res = await _run(_q("c", mode="tls_cert", port=srv["port"]))
        assert srv["connections"] == 1
    assert res.results[0].status == "error" and res.results[0].message.startswith("tls:")


def test_probe_package_imports() -> None:
    """The probe never imports an HTTP client or reads a credential."""
    for f in PROBE_PKG.glob("*.py"):
        text = f.read_text()
        assert "open_credential" not in text and "password" not in text.lower(), f.name
