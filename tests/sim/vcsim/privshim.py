#!/usr/bin/env python3
"""[infra-S1] S1-Q0 — privilege shim in front of vcsim (architecture § IT.6.9). Python stdlib only.

vcsim (govmomi v0.56.2) does not model privileges: ``privilegeList`` is empty, ``HasPrivilegeOnEntities`` answers
"granted" for any id and ``FetchUserPrivilegeOnEntities`` returns the Admin role's 482 ids for any user. This HTTPS
reverse proxy answers those three from a fixture (``privileges/*.json``) and passes everything else through
unchanged, so tests can present a read-only account, an over-privileged account and an account whose privileges
cannot be read — without any hook in product code.

Intercepted (only while the profile has ``intercept`` != false):
  * ``Fetch`` of ``AuthorizationManager.privilegeList`` and the ``privilegeList`` property in
    ``RetrieveProperties`` / ``RetrievePropertiesEx`` / ``ContinueRetrievePropertiesEx`` responses → the fixture's
    ``privilege_list``;
  * ``HasPrivilegeOnEntities`` / ``FetchUserPrivilegeOnEntities`` → per ``methods``: ``answer`` (from ``granted``),
    ``method_not_found`` (MethodNotFound fault) or ``no_permission`` (NoPermission fault).
  The request is still forwarded first, so an unauthenticated call keeps vcsim's ``NotAuthenticated`` fault.
With ``--about VERSION`` every AboutInfo in every response is rewritten (aboutpatch.py) — the per-version strings for
generated models (``-vm 800 -host 20``, ``-esx``) that have no saved per-version model.

Control API (same port, path ``/__shim/``; JSON):
  GET    /__shim/health   → {"ok": true, "profile": name}
  GET    /__shim/profile  → the active profile (name + fixture)
  PUT    /__shim/profile  ← {"profile": "<name in privileges/>"} or {"fixture": {...inline fixture...}}
  GET    /__shim/calls    → {"calls": [{"seq", "t", "method", "this_type", "this", "host", "intercepted", "fault",
                              "status"}]}   (every request since start / the last DELETE; GETs as "GET <path>")
  DELETE /__shim/calls    → clears the call log
Every call is also appended as a JSON line to ``--log`` when given.

Fixture format (privileges/README in tests/sim/vcsim/README.md): ``privilege_list`` (file name in privileges/ or a
list of ids), ``granted`` ({"*": [ids on every entity], "<moref value>": [extra ids on that entity]}), ``methods``
({"HasPrivilegeOnEntities" | "FetchUserPrivilegeOnEntities": "answer" | "method_not_found" | "no_permission"}).
"""

from __future__ import annotations

import argparse
import http.client
import json
import re
import socket
import ssl
import sys
import threading
import time
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import aboutpatch  # noqa: E402

PRIV_DIR = HERE / "privileges"
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "content-length",
}
ENVELOPE_HEAD = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<soapenv:Envelope xmlns:soapenc="http://schemas.xmlsoap.org/soap/encoding/" '
    'xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><soapenv:Body>'
)
ENVELOPE_TAIL = "</soapenv:Body></soapenv:Envelope>"
METHOD_RE = re.compile(r"<(?:[\w.-]+:)?Body\b[^>]*>\s*<(?:[\w.-]+:)?(\w+)\b", re.S)
THIS_RE = re.compile(r'<_this\b[^>]*\btype="(\w+)"[^>]*>([^<]*)</_this>')
MOREF_RE = r'<{tag}\b[^>]*\btype="(\w+)"[^>]*>([^<]*)</{tag}>'
FAULT_RE = re.compile(r'<(\w+)Fault\b[^>]*xsi:type="(\w+)"')
PRIVLIST_PROP_RE = re.compile(
    r"(<propSet>\s*<name>privilegeList</name>\s*)(<val\b[^>]*?)(?:/>|>.*?</val>)(\s*</propSet>)",
    re.S,
)


# ------------------------------------------------------------------------------------------------ fixtures
def load_profile(spec: str | dict) -> tuple[str, dict]:
    if isinstance(spec, dict):
        return spec.get("name", "inline"), spec
    path = Path(spec)
    if not path.suffix:
        path = PRIV_DIR / f"{spec}.json"
    elif not path.is_absolute() and not path.exists():
        path = PRIV_DIR / spec
    data = json.loads(path.read_text(encoding="utf-8"))
    return path.stem, data


def privilege_ids(fixture: dict) -> list[str]:
    spec = fixture.get("privilege_list", "universe.txt")
    if isinstance(spec, list):
        return list(spec)
    lines = (PRIV_DIR / spec).read_text(encoding="utf-8").splitlines()
    return [x.strip() for x in lines if x.strip() and not x.startswith("#")]


def granted_on(fixture: dict, moref: str) -> set[str]:
    granted = fixture.get("granted", {})
    return set(granted.get("*", [])) | set(granted.get(moref, []))


# ------------------------------------------------------------------------------------------------ SOAP bodies
# RFC 7230 header field name (token) and a value without CR / LF / other control characters
# (HTAB allowed): an upstream header that is not both is dropped, never forwarded (no response
# splitting through the shim).
HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
HEADER_VALUE_RE = re.compile(r"^[\t\x20-\x7e\x80-\uffff]*$")


def safe_headers(headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The forwardable headers: hop-by-hop ones and any with an invalid name / value removed."""
    return [
        (_strip_line_breaks(k), _strip_line_breaks(v))
        for k, v in headers
        if k.lower() not in HOP_BY_HOP and HEADER_NAME_RE.match(k) and HEADER_VALUE_RE.match(v)
    ]


def _strip_line_breaks(text: str) -> str:
    """Belt and braces after the checks above: no CR / LF can reach the response head."""
    return text.replace("\r", "").replace("\n", "")


def safe_reason(reason: str) -> str:
    """A status reason phrase without control characters (else empty)."""
    return _strip_line_breaks(reason) if HEADER_VALUE_RE.match(reason or "") else ""


def _privilege_xml(priv_id: str) -> str:
    group, _, name = priv_id.rpartition(".")
    return (
        f"<AuthorizationPrivilege><privId>{escape(priv_id)}</privId><onParent>false</onParent>"
        f"<name>{escape(name)}</name><privGroupName>{escape(group)}</privGroupName></AuthorizationPrivilege>"
    )


def privilege_list_val(fixture: dict) -> str:
    return "".join(_privilege_xml(p) for p in privilege_ids(fixture))


def fetch_privilege_list_response(fixture: dict) -> str:
    return (
        ENVELOPE_HEAD
        + '<FetchResponse xmlns="urn:vim25"><returnval xsi:type="ArrayOfAuthorizationPrivilege">'
        + privilege_list_val(fixture)
        + "</returnval></FetchResponse>"
        + ENVELOPE_TAIL
    )


def has_privilege_response(fixture: dict, body: str) -> str:
    entities = re.findall(MOREF_RE.format(tag="entity"), body)
    priv_ids = re.findall(r"<privId\b[^>]*>([^<]*)</privId>", body)
    out = []
    for etype, eval_ in entities:
        granted = granted_on(fixture, eval_)
        avail = "".join(
            f"<privAvailability><privId>{escape(p)}</privId><isGranted>{'true' if p in granted else 'false'}"
            "</isGranted></privAvailability>"
            for p in priv_ids
        )
        out.append(f'<returnval><entity type="{etype}">{escape(eval_)}</entity>{avail}</returnval>')
    return (
        ENVELOPE_HEAD
        + '<HasPrivilegeOnEntitiesResponse xmlns="urn:vim25">'
        + "".join(out)
        + ("</HasPrivilegeOnEntitiesResponse>" + ENVELOPE_TAIL)
    )


def fetch_user_privilege_response(fixture: dict, body: str) -> str:
    entities = re.findall(MOREF_RE.format(tag="entities"), body)
    out = []
    for etype, eval_ in entities:
        privs = "".join(
            f"<privileges>{escape(p)}</privileges>" for p in sorted(granted_on(fixture, eval_))
        )
        out.append(f'<returnval><entity type="{etype}">{escape(eval_)}</entity>{privs}</returnval>')
    return (
        ENVELOPE_HEAD
        + '<FetchUserPrivilegeOnEntitiesResponse xmlns="urn:vim25">'
        + "".join(out)
        + ("</FetchUserPrivilegeOnEntitiesResponse>" + ENVELOPE_TAIL)
    )


def fault_response(kind: str, method: str, this_type: str, this: str) -> str:
    if kind == "method_not_found":
        msg = f"{this_type}:{this} does not implement: {method}"
        detail = (
            f'<MethodNotFoundFault xmlns="urn:vim25" xsi:type="MethodNotFound"><receiver type="{this_type}">'
            f"{escape(this)}</receiver><method>{escape(method)}</method></MethodNotFoundFault>"
        )
    elif kind == "no_permission":
        msg = "Permission to perform this operation was denied."
        detail = (
            f'<NoPermissionFault xmlns="urn:vim25" xsi:type="NoPermission"><object type="{this_type}">'
            f"{escape(this)}</object><privilegeId>System.View</privilegeId></NoPermissionFault>"
        )
    else:
        raise ValueError(f"unknown method behaviour {kind!r}")
    return (
        ENVELOPE_HEAD
        + f"<soapenv:Fault><faultcode>ServerFaultCode</faultcode><faultstring>{escape(msg)}"
        f"</faultstring><detail>{detail}</detail></soapenv:Fault>" + ENVELOPE_TAIL
    )


# ------------------------------------------------------------------------------------------------ server state
class ShimState:
    def __init__(self, profile: str | dict, about: dict | None, log_path: str | None) -> None:
        self.lock = threading.Lock()
        self.name, self.fixture = load_profile(profile)
        privilege_ids(self.fixture)  # validate early
        self.about = about
        self.calls: list[dict] = []
        self.seq = 0
        self.log_path = log_path

    def set_profile(self, spec: str | dict) -> None:
        name, fixture = load_profile(spec)
        privilege_ids(fixture)
        for kind in fixture.get("methods", {}).values():
            if kind not in ("answer", "method_not_found", "no_permission"):
                raise ValueError(f"unknown method behaviour {kind!r}")
        with self.lock:
            self.name, self.fixture = name, fixture

    def snapshot(self) -> tuple[str, dict]:
        with self.lock:
            return self.name, self.fixture

    def record(self, entry: dict) -> None:
        with self.lock:
            self.seq += 1
            entry = {"seq": self.seq, "t": round(time.time(), 3), **entry}
            self.calls.append(entry)
            if len(self.calls) > 200_000:
                del self.calls[:100_000]
            if self.log_path:
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry) + "\n")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: ShimServer

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - quiet; the call log is the record
        pass

    # ---------------------------------------------------------------- upstream
    def _upstream(self) -> http.client.HTTPSConnection:
        conn = getattr(self, "_up", None)
        if conn is None:
            u = self.server.upstream
            conn = http.client.HTTPSConnection(
                u.hostname, u.port, context=self.server.upstream_ctx, timeout=300
            )
            self._up = conn
        return conn

    def _forward(self, body: bytes) -> tuple[int, str, list[tuple[str, str]], bytes]:
        for attempt in (0, 1):
            conn = self._upstream()
            try:
                conn.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
                for k, v in safe_headers(list(self.headers.items())):
                    conn.putheader(k, v)
                conn.putheader("Content-Length", str(len(body)))
                conn.endheaders(body)
                resp = conn.getresponse()
                data = resp.read()
                return resp.status, resp.reason, resp.getheaders(), data
            except (http.client.HTTPException, OSError):
                conn.close()
                self._up = None
                if attempt:
                    raise
        raise RuntimeError("unreachable")

    def _send(self, status: int, reason: str, headers: list[tuple[str, str]], data: bytes) -> None:
        self.send_response(status, safe_reason(reason))
        for k, v in safe_headers(headers):
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    # ---------------------------------------------------------------- control API
    def _control(self, body: bytes) -> None:
        st = self.server.state
        path = self.path.split("?", 1)[0].rstrip("/")
        status, out = 200, {}
        try:
            if path == "/__shim/health" and self.command == "GET":
                out = {"ok": True, "profile": st.snapshot()[0], "about": st.about}
            elif path == "/__shim/profile" and self.command == "GET":
                name, fixture = st.snapshot()
                out = {"profile": name, "fixture": fixture}
            elif path == "/__shim/profile" and self.command in ("PUT", "POST"):
                req = json.loads(body or b"{}")
                st.set_profile(req["fixture"] if "fixture" in req else req["profile"])
                out = {"ok": True, "profile": st.snapshot()[0]}
            elif path == "/__shim/calls" and self.command == "GET":
                with st.lock:
                    out = {"calls": list(st.calls)}
            elif path == "/__shim/calls" and self.command == "DELETE":
                with st.lock:
                    st.calls.clear()
                out = {"ok": True}
            else:
                status, out = 404, {"error": "unknown control path"}
        except (KeyError, ValueError, OSError) as exc:
            status, out = 400, {"error": f"{type(exc).__name__}: {exc}"}
        data = json.dumps(out).encode()
        self._send(
            status, "OK" if status == 200 else "Error", [("Content-Type", "application/json")], data
        )

    # ---------------------------------------------------------------- SOAP
    def _handle(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        if self.path.startswith("/__shim/"):
            self._control(body)
            return
        st = self.server.state
        text = body.decode("utf-8", "replace")
        method = this_type = this = None
        m = METHOD_RE.search(text) if self.command == "POST" else None
        if m:
            method = m.group(1)
            t = THIS_RE.search(text)
            if t:
                this_type, this = t.group(1), t.group(2)
        name, fixture = st.snapshot()
        intercept = fixture.get("intercept", True) is not False
        status, reason, headers, data = self._forward(body)
        out = data
        intercepted = False
        upstream_fault = None
        fm = FAULT_RE.search(data[:4096].decode("utf-8", "replace")) if status >= 400 else None
        if fm:
            upstream_fault = fm.group(2)
        if intercept and method and upstream_fault != "NotAuthenticated":
            new = None
            if (
                method == "Fetch"
                and this_type == "AuthorizationManager"
                and "privilegeList</prop>" in text
            ):
                new = fetch_privilege_list_response(fixture)
            elif method in ("HasPrivilegeOnEntities", "FetchUserPrivilegeOnEntities"):
                kind = fixture.get("methods", {}).get(method, "answer")
                if kind == "answer":
                    new = (
                        has_privilege_response(fixture, text)
                        if method == "HasPrivilegeOnEntities"
                        else fetch_user_privilege_response(fixture, text)
                    )
                else:
                    new = fault_response(
                        kind, method, this_type or "AuthorizationManager", this or ""
                    )
                    status, reason = 500, "Internal Server Error"
                if kind == "answer":
                    status, reason = 200, "OK"
            elif method in (
                "RetrieveProperties",
                "RetrievePropertiesEx",
                "ContinueRetrievePropertiesEx",
            ) and (b"privilegeList" in data):
                vals = privilege_list_val(fixture)
                new = PRIVLIST_PROP_RE.sub(
                    lambda mm: mm.group(1) + mm.group(2) + ">" + vals + "</val>" + mm.group(3),
                    data.decode("utf-8"),
                )
            if new is not None:
                out = new.encode("utf-8")
                intercepted = True
                headers = [(k, v) for k, v in headers if k.lower() != "content-type"] + [
                    ("Content-Type", "text/xml; charset=utf-8")
                ]
        if st.about and self.path.endswith("/vimServiceVersions.xml") and status == 200:
            out = aboutpatch.patch_service_versions(out.decode("utf-8"), st.about).encode("utf-8")
        if st.about and (b"<apiType>" in out or b".product." in out):
            patched, n = aboutpatch.patch(out.decode("utf-8"), st.about)
            if n:
                out = patched.encode("utf-8")
        fault = None
        if status >= 400:
            fm2 = FAULT_RE.search(out[:4096].decode("utf-8", "replace"))
            fault = fm2.group(2) if fm2 else None
        st.record(
            {
                "method": method or f"{self.command} {self.path}",
                "this_type": this_type,
                "this": this,
                "host": self.headers.get("Host"),
                "intercepted": intercepted,
                "fault": fault,
                "status": status,
                "profile": name,
            }
        )
        self._send(status, reason, headers, out)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _handle  # noqa: N815


class ShimServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self, addr, state: ShimState, upstream: str, upstream_ca: str, cert: str, key: str
    ) -> None:
        super().__init__(addr, Handler)
        self.state = state
        self.upstream = urlsplit(upstream)
        self.upstream_ctx = ssl.create_default_context(cafile=upstream_ca)
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(cert, key)

    def get_request(self) -> tuple[socket.socket, object]:
        sock, addr = super().get_request()
        # handshake in the handler thread (a client that never handshakes must not block accept())
        return self.tls.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001 - aborted TLS clients are normal here
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--listen", required=True, help="HOST:PORT to listen on (HTTPS)")
    ap.add_argument(
        "--upstream", required=True, help="vcsim base URL, e.g. https://127.0.0.1:20001"
    )
    ap.add_argument(
        "--upstream-ca", required=True, help="CA file that verifies vcsim's certificate"
    )
    ap.add_argument("--cert", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument(
        "--profile", default="read_only", help="name in privileges/ or a JSON file path"
    )
    ap.add_argument(
        "--about", default=None, help="rewrite AboutInfo to this models/versions.json version"
    )
    ap.add_argument("--log", default=None, help="append every call as a JSON line")
    args = ap.parse_args(argv)
    about = aboutpatch.values_for(args.about) if args.about else None
    host, _, port = args.listen.rpartition(":")
    state = ShimState(args.profile, about, args.log)
    srv = ShimServer((host, int(port)), state, args.upstream, args.upstream_ca, args.cert, args.key)
    print(f"READY privshim https://{host}:{port} profile={state.name}", flush=True)
    try:
        srv.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
