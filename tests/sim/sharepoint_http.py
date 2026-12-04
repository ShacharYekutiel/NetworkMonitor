#!/usr/bin/env python3
"""[infra-S7] S7-Q1 — HTTP mock of a SharePoint farm's web applications (architecture § IT.12.7 / IT.12.13).

    python3 tests/sim/sharepoint_http.py --farm QA-SPFARM-SE [--base-address 127.0.0.170] [--port 0] [--http-port 0]
        [--state-dir DIR] [--sites FILE]

Run it with the backend's interpreter (`cryptography`, a main backend dependency, makes the per-run test PKI; the
rest is the standard library + `ssl`). Prints one line `READY {json}`; SIGTERM / SIGINT stop it.

**Listeners.** One per member server of the farm and one "load balancer" (the farm's published address; none for a
single-server farm), each on its own loopback address (`--base-address` = the load balancer, the servers the next
addresses) and all on the **same** HTTPS port and the same HTTP port — so a check sent to a member device's host
with the web application's port reaches that member, as `each_member` does (IT.12.7).

**Routing.** By SNI for the certificate and by `Host` for the answer (as IIS: SNI picks the binding's certificate,
the host header the site). Sites come from `tests/sim/winrm/sharepoint/http_sites.json` (`build_http.py`, from
the synthetic farms of `farm.py`). An unknown `Host`, or a site asked on the other scheme → 400 "Bad Request -
Invalid Hostname" (HTTP.sys). Without SNI or with an unknown one, a default certificate (`qa-sp-default.example.test`)
is served.

**Certificates per vhost** (one CA per run, `ca_file` in READY): `valid` (the vhost, 365 days), `expiring` (the
vhost, 10 days left), `wrong_name` (`www.example.test` only), `self_signed` (the vhost, no CA), and on demand by
fault `expired`.

**Answers.** 200 (a page with the site's keyword), 302 (`Location: /_layouts/15/Authenticate.aspx?Source=%2F`),
401 (`WWW-Authenticate: Negotiate` and `NTLM`), 503 — with `MicrosoftSharePointTeamServices` (per version),
`SPRequestDuration`, `SPIisLatency`, `X-SharePointHealthScore` (per site / server; 2016 only on 200), `SPRequestGuid`,
`request-id`, `X-MS-InvokeApp`, and always a `Set-Cookie` whose value carries `QA-LEAK-MARKER` (generated per run):
none of them but the allow-listed ones may ever be read (NL-3). The load balancer answers with a site's default
answer; a member with its `per_server` answer (QA-SPSE-02's intranet: 503, health 10).

**Log** (`GET /log` on the control port): `{seq, ts, listener, address, port, scheme, method, path, sni, host,
authorization, cookie, status, fault}` per request, `{…, stage: "tls_failed", error}` per failed handshake, `{…,
stage: "reset" | "refused"}` per fault. `authorization` / `cookie` are booleans: no header value is kept.
**Violations** (`GET /violations`): `authorization` (any `Authorization` header: S7 never sends a credential to a web
application, NL-1), `cookie` (a `Cookie` header: no cookie jar), `method` (other than GET / HEAD, NL-4),
`redirect_followed` (the 302 target requested).

**Faults** (`PUT /faults {"faults": [{fault, listener?, vhost?, times?, …}]}`, `DELETE /faults`):
`status` (`status`, `health`?: answer this instead), `slow` (`seconds`), `reset` (RST right after accept),
`refuse` (`listener`: its socket closed until the faults are cleared → connection refused), `cert` (`vhost`,
`variant`: valid | expiring | wrong_name | self_signed | expired).

`--ca-dir DIR` signs every certificate with `DIR/ca.pem` + `DIR/ca.key` (an existing test CA, e.g. the E2E
lab's `$CERTS_DIR`, which the backend trusts) instead of a new CA; `ca_file` is then `DIR/ca.pem`.

READY: `{"farm", "farm_id", "version", "port", "http_port", "listeners": {name: {"address", "fqdn"}}, "lb",
"ca_file", "vhosts": {host: {"scheme", "cert", "cert_sha256"}}, "control_url", "state_dir", "pid",
"synthetic": true}` (`lb` = the load balancer's address or null). No password exists anywhere in the mock.
"""

from __future__ import annotations

import argparse
import datetime as dt
import errno
import hashlib
import ipaddress
import json
import os
import secrets
import shutil
import signal
import socket
import ssl
import struct
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
SITES = HERE / "winrm" / "sharepoint" / "http_sites.json"
DEFAULT_NAME = "qa-sp-default.example.test"
WRONG_NAME = "www.example.test"
REDIRECT = "/_layouts/15/Authenticate.aspx"
VARIANTS = ("valid", "expiring", "wrong_name", "self_signed", "expired")
FAULTS = {"status", "slow", "reset", "refuse", "cert"}


# ------------------------------------------------------------------ PKI (one CA per run)
class Pki:
    def __init__(self, d: Path, ca_dir: Path | None = None) -> None:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID

        self.x509, self.ec, self.NameOID = x509, ec, NameOID
        self.dir = d
        d.mkdir(parents=True, exist_ok=True)
        self.now = dt.datetime.now(dt.UTC)
        if ca_dir is not None:
            # an existing test CA (e.g. tests/e2e/run.sh's $CERTS_DIR, which the backend already
            # trusts): the leaves are signed with it and `ca_file` is its certificate
            self.ca_cert = x509.load_pem_x509_certificate((ca_dir / "ca.pem").read_bytes())
            self.ca_key = serialization.load_pem_private_key((ca_dir / "ca.key").read_bytes(), None)
            self.ca_file = str(ca_dir / "ca.pem")
        else:
            self.ca_key = ec.generate_private_key(ec.SECP256R1())
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "QA SharePoint Test CA")])
            self.ca_cert = self._build(name, name, self.ca_key.public_key(), self.ca_key, ca=True, days=(-1, 3650))
            self.ca_file = str(d / "ca.pem")
            self._write(self.ca_file, self._pem(self.ca_cert))
        self._cache: dict[tuple[str, str], tuple[str, str, str]] = {}
        self._lock = threading.Lock()

    def _pem(self, cert: Any) -> bytes:
        from cryptography.hazmat.primitives import serialization

        return cert.public_bytes(serialization.Encoding.PEM)

    def _write(self, path: str, data: bytes) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)

    def _build(self, subject: Any, issuer: Any, pub: Any, sign_key: Any, *, ca: bool = False,
               days: tuple[int, int] = (-1, 365), sans: list[str] | None = None) -> Any:  # fmt: skip
        from cryptography.hazmat.primitives import hashes

        x509 = self.x509
        b = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(pub)
             .serial_number(x509.random_serial_number())
             .not_valid_before(self.now + dt.timedelta(days=days[0]))
             .not_valid_after(self.now + dt.timedelta(days=days[1]))
             .add_extension(x509.BasicConstraints(ca=ca, path_length=0 if ca else None), critical=True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(pub), critical=False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(sign_key.public_key()),
                            critical=False))  # fmt: skip
        if ca:
            b = b.add_extension(x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False, data_encipherment=False,
                key_agreement=False, key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False),
                critical=True)  # fmt: skip
        else:
            from cryptography.x509.oid import ExtendedKeyUsageOID

            b = b.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        if sans:
            alt: list[Any] = []
            for n in sans:
                try:
                    alt.append(x509.IPAddress(ipaddress.ip_address(n)))
                except ValueError:
                    alt.append(x509.DNSName(n))
            b = b.add_extension(x509.SubjectAlternativeName(alt), critical=False)
        return b.sign(sign_key, hashes.SHA256())

    def leaf(self, name: str, variant: str) -> tuple[str, str, str]:
        """(cert_file, key_file, sha256 of the DER leaf) of `name` in `variant`; made once per run."""
        from cryptography.hazmat.primitives import serialization

        with self._lock:
            hit = self._cache.get((name, variant))
            if hit:
                return hit
            key = self.ec.generate_private_key(self.ec.SECP256R1())
            cn = WRONG_NAME if variant == "wrong_name" else name
            subject = self.x509.Name([self.x509.NameAttribute(self.NameOID.COMMON_NAME, cn)])
            days = {"expiring": (-355, 10), "expired": (-400, -1)}.get(variant, (-1, 365))
            if variant == "self_signed":
                cert = self._build(subject, subject, key.public_key(), key, days=days, sans=[cn])
            else:
                cert = self._build(subject, self.ca_cert.subject, key.public_key(), self.ca_key, days=days,
                                   sans=[cn] if name != DEFAULT_NAME else [cn, *self.default_sans])  # fmt: skip
            stem = hashlib.sha256(f"{name}/{variant}".encode()).hexdigest()[:12]
            cf, kf = str(self.dir / f"{stem}.crt"), str(self.dir / f"{stem}.key")
            self._write(cf, self._pem(cert))
            self._write(kf, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))  # fmt: skip
            sha = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
            self._cache[(name, variant)] = (cf, kf, sha)
            return cf, kf, sha

    default_sans: ClassVar[list[str]] = []


# ------------------------------------------------------------------ state
class State:
    def __init__(self, farm: dict[str, Any], name: str, pki: Pki, marker: str) -> None:
        self.farm, self.name, self.pki = farm, name, pki
        self.cookie_secret = f"{marker}-cookie-{secrets.token_urlsafe(12)}"  # per run
        self.lock = threading.Lock()
        self.seq = 0
        self.log: list[dict[str, Any]] = []
        self.violations: list[dict[str, Any]] = []
        self.faults: list[dict[str, Any]] = []
        self.contexts: dict[tuple[str, str], ssl.SSLContext] = {}
        self.sni: dict[int, str | None] = {}

    def record(self, **kw: Any) -> dict[str, Any]:
        with self.lock:
            self.seq += 1
            e = {"seq": self.seq, "ts": time.time(), **kw}
            self.log.append(e)
            return e

    def violate(self, kind: str, e: dict[str, Any]) -> None:
        with self.lock:
            self.violations.append({"kind": kind, **{k: e.get(k) for k in
                                    ("seq", "listener", "method", "path", "sni", "host", "status")}})  # fmt: skip

    def take_fault(self, kind: str, listener: str | None = None, vhost: str | None = None,
                   consume: bool = True) -> dict[str, Any] | None:  # fmt: skip
        with self.lock:
            for f in self.faults:
                if f["fault"] != kind:
                    continue
                if f.get("listener") not in (None, listener) or f.get("vhost") not in (None, vhost):
                    continue
                if f.get("times") is not None:
                    if f["times"] <= 0:
                        continue
                    if consume:
                        f["times"] -= 1
                return dict(f)
        return None

    def context(self, vhost: str, variant: str) -> ssl.SSLContext:
        with self.lock:
            ctx = self.contexts.get((vhost, variant))
        if ctx is None:
            cf, kf, _ = self.pki.leaf(vhost, variant)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(cf, kf)
            with self.lock:
                self.contexts[(vhost, variant)] = ctx
        return ctx

    def variant_of(self, vhost: str) -> str | None:
        site = self.farm["vhosts"].get(vhost)
        if site is None or site["scheme"] != "https":
            return None
        f = self.take_fault("cert", vhost=vhost, consume=False)
        return str(f["variant"]) if f else str(site["cert"])


# ------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Microsoft-IIS/10.0"
    sys_version = ""

    def log_message(self, fmt: str, *args: object) -> None:  # quiet; the request log is the record
        pass

    def version_string(self) -> str:
        return "Microsoft-IIS/10.0"

    def do_GET(self) -> None:
        self._answer()

    def do_HEAD(self) -> None:
        self._answer()

    def do_POST(self) -> None:
        self._answer()

    do_PUT = do_DELETE = do_OPTIONS = do_PATCH = do_POST

    def _answer(self) -> None:
        srv: Listener = self.server  # type: ignore[assignment]
        st = srv.st
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(min(n, 1 << 20))
        host = (self.headers.get("Host") or "").strip().lower()
        if host.startswith("["):
            vhost = host.split("]")[0] + "]"
        else:
            vhost = host.rsplit(":", 1)[0] if ":" in host else host
        u = urlsplit(self.path)
        sni = st.sni.get(id(self.connection)) if srv.scheme == "https" else None
        e = st.record(listener=srv.name, address=srv.server_address[0], port=srv.server_address[1],
                      scheme=srv.scheme, method=self.command, path=u.path, sni=sni, host=vhost,
                      authorization="Authorization" in self.headers, cookie="Cookie" in self.headers,
                      status=None, fault=None)  # fmt: skip
        if e["authorization"]:
            st.violate("authorization", e)
        if e["cookie"]:
            st.violate("cookie", e)
        if self.command not in ("GET", "HEAD"):
            st.violate("method", e)
        if u.path.lower().startswith(REDIRECT.lower()):
            st.violate("redirect_followed", e)
        site = st.farm["vhosts"].get(vhost)
        if site is None or site["scheme"] != srv.scheme:
            e["status"] = 400
            self._send(400, {"Content-Type": "text/html; charset=us-ascii"},
                       b"<h2>Bad Request - Invalid Hostname</h2><hr><p>HTTP Error 400. The request hostname is invalid.</p>")  # fmt: skip
            return
        ans = dict(site)
        ans.update((site.get("per_server") or {}).get(srv.name, {}) if srv.name != "lb" else {})
        f = st.take_fault("status", srv.name, vhost)
        if f:
            ans["status"] = int(f["status"])
            ans["health"] = f.get("health", ans.get("health"))
            e["fault"] = "status"
        slow = st.take_fault("slow", srv.name, vhost)
        if slow:
            e["fault"] = "slow"
            time.sleep(float(slow.get("seconds", 5)))
        status = int(ans["status"])
        e["status"] = status
        h = dict(st.farm["headers"])
        h.update({
            "SPRequestDuration": str(ans.get("duration_ms", 12)),
            "SPIisLatency": "0",
            "SPRequestGuid": str(uuid.uuid4()),
            "request-id": str(uuid.uuid4()),
            "X-MS-InvokeApp": "1; RequireReadOnly",
            "Set-Cookie": f"SPSessionQA={st.cookie_secret}; path=/; secure; HttpOnly",
        })
        if ans.get("health") is not None and status in st.farm["health_on"]:
            h["X-SharePointHealthScore"] = str(ans["health"])
        extra: list[tuple[str, str]] = []
        if status == 200:
            body = (f"<html><head><title>{site['id']}</title></head><body>{site.get('keyword') or 'QA site'}"
                    "</body></html>").encode()  # fmt: skip
        elif status == 302:
            h["Location"] = f"{REDIRECT}?Source=%2F"
            body = b"<html><body>Object moved</body></html>"
        elif status == 401:
            extra = [("WWW-Authenticate", "Negotiate"), ("WWW-Authenticate", "NTLM")]
            body = b"401 UNAUTHORIZED"
        elif status == 503:
            h["Retry-After"] = "120"
            body = b"<h2>Service Unavailable</h2>"
        else:
            body = b""
        h["Content-Type"] = "text/html; charset=utf-8"
        self._send(status, h, body, extra)

    def _send(self, status: int, headers: dict[str, str], body: bytes,
              extra: list[tuple[str, str]] | None = None) -> None:  # fmt: skip
        self.send_response(status)  # sends `Server` (version_string)
        for k, v in headers.items():
            if k.lower() != "server":
                self.send_header(k, v)
        for k, v in extra or []:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


class Listener(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], name: str, scheme: str, st: State) -> None:
        self.name, self.scheme, self.st = name, scheme, st
        super().__init__(addr, Handler)

    def finish_request(self, request: Any, client_address: Any) -> None:
        st = self.st
        base = {"listener": self.name, "address": self.server_address[0], "port": self.server_address[1],
                "scheme": self.scheme}  # fmt: skip
        if st.take_fault("reset", self.name):
            st.record(**base, stage="reset")
            request.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            return
        if self.scheme == "http":
            Handler(request, client_address, self)
            return
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        cf, kf, _ = st.pki.leaf(DEFAULT_NAME, "valid")
        ctx.load_cert_chain(cf, kf)

        seen: dict[str, str | None] = {"sni": None}  # the handshake runs in this thread

        def pick(sock: Any, server_name: str | None, _ctx: Any) -> None:
            name = (server_name or "").lower() or None
            seen["sni"] = name
            variant = st.variant_of(name) if name else None
            if variant:
                sock.context = st.context(name, variant)

        ctx.sni_callback = pick
        try:
            tls = ctx.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError) as exc:  # e.g. the client refused the certificate
            st.record(**base, stage="tls_failed", sni=seen["sni"], error=type(exc).__name__)
            return
        st.sni[id(tls)] = seen["sni"]
        try:
            Handler(tls, client_address, self)
        finally:
            st.sni.pop(id(tls), None)
            try:
                tls.close()
            except OSError:
                pass


class Farm:
    """The listeners of one farm (start / stop per listener for the `refuse` fault)."""

    def __init__(self, st: State, addresses: dict[str, str], port: int, http_port: int) -> None:
        self.st, self.addresses = st, addresses
        self.port, self.http_port = port, http_port
        self.servers: dict[tuple[str, str], Listener] = {}

    def _bind_all(self, scheme: str, want: int) -> int:
        for _ in range(30):
            port = want
            made: list[Listener] = []
            try:
                for name, addr in self.addresses.items():
                    srv = Listener((addr, port), name, scheme, self.st)
                    port = srv.server_address[1]
                    made.append(srv)
            except OSError as exc:
                for s in made:
                    s.server_close()
                if exc.errno == errno.EADDRINUSE and want == 0:
                    continue
                raise
            for s in made:
                self.servers[(s.name, scheme)] = s
                threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
            return port
        raise OSError(errno.EADDRINUSE, "no common free port")

    def start(self) -> None:
        self.port = self._bind_all("https", self.port)
        self.http_port = self._bind_all("http", self.http_port)

    def stop_listener(self, name: str) -> None:
        for scheme in ("https", "http"):
            s = self.servers.pop((name, scheme), None)
            if s is not None:
                s.shutdown()
                s.server_close()
        self.st.record(listener=name, stage="refused")

    def restore(self) -> None:
        for name, addr in self.addresses.items():
            for scheme, port in (("https", self.port), ("http", self.http_port)):
                if (name, scheme) not in self.servers:
                    s = Listener((addr, port), name, scheme, self.st)
                    self.servers[(name, scheme)] = s
                    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()

    def stop(self) -> None:
        for s in list(self.servers.values()):
            s.shutdown()
            s.server_close()
        self.servers.clear()


# ------------------------------------------------------------------ control API (plain HTTP on 127.0.0.1)
def control_server(farm: Farm) -> ThreadingHTTPServer:
    st = farm.st

    class Control(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            pass

        def _ok(self, doc: Any, code: int = 200) -> None:
            data = json.dumps(doc).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            p = self.path.rstrip("/")
            with st.lock:
                if p == "/health":
                    doc: Any = {"ok": True, "farm": st.name}
                elif p == "/log":
                    doc = {"items": list(st.log)}
                elif p == "/violations":
                    doc = {"items": list(st.violations)}
                elif p == "/faults":
                    doc = {"faults": list(st.faults)}
                else:
                    doc = None
            self._ok(doc if doc is not None else {"error": "not found"}, 200 if doc is not None else 404)

        def do_DELETE(self) -> None:
            p = self.path.rstrip("/")
            if p == "/faults":
                with st.lock:
                    st.faults = []
                farm.restore()
            elif p in ("/log", "/violations"):
                with st.lock:
                    (st.log if p == "/log" else st.violations).clear()
            else:
                self._ok({"error": "not found"}, 404)
                return
            self._ok({"ok": True})

        def do_PUT(self) -> None:
            if self.path.rstrip("/") != "/faults":
                self._ok({"error": "not found"}, 404)
                return
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            faults = [dict(f) for f in body.get("faults", [])]
            bad = [f for f in faults if f.get("fault") not in FAULTS
                   or (f["fault"] == "cert" and f.get("variant") not in VARIANTS)
                   or (f["fault"] == "refuse" and f.get("listener") not in farm.addresses)]  # fmt: skip
            if bad:
                self._ok({"error": f"bad fault(s): {bad}", "known": sorted(FAULTS)}, 400)
                return
            with st.lock:
                st.faults = faults
            farm.restore()
            for f in faults:
                if f["fault"] == "refuse":
                    farm.stop_listener(f["listener"])
            self._ok({"faults": faults})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Control)
    srv.daemon_threads = True
    return srv


# ------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--farm", default="QA-SPFARM-SE")
    ap.add_argument("--sites", type=Path, default=SITES)
    ap.add_argument("--base-address", default="127.0.0.170", help="the load balancer; servers take the next ones")
    ap.add_argument("--port", type=int, default=0, help="HTTPS port shared by every listener (0: a free one)")
    ap.add_argument("--http-port", type=int, default=0)
    ap.add_argument("--state-dir", type=Path, default=None)
    ap.add_argument("--ca-dir", type=Path, default=None,
                    help="sign with this directory's ca.pem / ca.key instead of a new CA (E2E: run.sh's test CA)")  # fmt: skip
    a = ap.parse_args()
    doc = json.loads(a.sites.read_text(encoding="utf-8"))
    farms = {k.lower(): (k, v) for k, v in doc["farms"].items()}
    if a.farm.lower() not in farms:
        ap.error(f"--farm: unknown farm (one of {', '.join(sorted(doc['farms']))})")
    name, farm = farms[a.farm.lower()]
    base = ipaddress.ip_address(a.base_address)
    addresses: dict[str, str] = {}
    fqdns: dict[str, str | None] = {}
    i = 0
    if farm["lb"]:
        addresses["lb"], fqdns["lb"] = str(base), farm["lb"]
        i = 1
    for j, (srv, fqdn) in enumerate(farm["servers"].items()):
        addresses[srv], fqdns[srv] = str(base + i + j), fqdn
    created = a.state_dir is None
    state = Path(a.state_dir or tempfile.mkdtemp(prefix="netmon-sp-http-"))
    state.mkdir(parents=True, exist_ok=True)
    pki = Pki(state / "certs", a.ca_dir)
    Pki.default_sans = ["localhost", *[f for f in fqdns.values() if f], *addresses.values()]
    st = State(farm, name, pki, doc.get("leak_marker", "QA-LEAK-MARKER"))
    fm = Farm(st, addresses, a.port, a.http_port)
    fm.start()
    ctl = control_server(fm)
    threading.Thread(target=ctl.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    vhosts = {}
    for host, site in farm["vhosts"].items():
        sha = pki.leaf(host, site["cert"])[2] if site["scheme"] == "https" else None
        vhosts[host] = {"scheme": site["scheme"], "cert": site["cert"], "cert_sha256": sha}
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    ready = {
        "farm": name,
        "farm_id": farm["farm_id"],
        "version": farm["version"],
        "port": fm.port,
        "http_port": fm.http_port,
        "listeners": {k: {"address": v, "fqdn": fqdns[k]} for k, v in addresses.items()},
        "lb": addresses.get("lb"),
        "ca_file": pki.ca_file,
        "vhosts": vhosts,
        "control_url": f"http://127.0.0.1:{ctl.server_address[1]}/",
        "state_dir": str(state),
        "pid": os.getpid(),
        "synthetic": True,
    }
    print("READY " + json.dumps(ready), flush=True)
    try:
        while not stop.wait(0.2):
            pass
    finally:
        fm.stop()
        ctl.shutdown()
        ctl.server_close()
        if created:
            shutil.rmtree(state, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
