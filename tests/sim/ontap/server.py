#!/usr/bin/env python3
"""[infra-S2] S2-Q0 — ONTAP REST mock (architecture § IT.7.10; tests/sim/ontap/README.md). Standard library only.

    python3 tests/sim/ontap/server.py --password-stdin --release 9.12.1 [--scale] [--host 127.0.0.1] [--port 0] [--state-dir DIR]

Prints one line ``READY {json}`` when it listens (url, host, port, ca_file, cert_sha256, release, profiles, control_url,
state_dir, pid — never a password). The accounts' password is read from stdin (``--password-stdin``, one line):
the caller generates it per run; none is stored in the repository. SIGTERM / SIGINT stop it.

ONTAP side (``/api/...``): HTTPS with a per-run test CA, HTTP Basic against the profile accounts, GET only (any other
method → 405, logged), ``fields`` reduction (unknown field → ONTAP-style 400), field filters (``a|b``, ``!x``, ``>v``,
``>=v``, ``<v``, ``<=v``, ``*`` wildcards), ``order_by``, ``max_records`` paging with ``start.<key>`` next links,
``return_records``, ``return_timeout``. Control side (``/__mock/...``, no auth, never in the request log): the request
log, faults, EMS events and record changes — see README.md.
"""

from __future__ import annotations

import argparse
import base64
import copy
import fnmatch
import hashlib
import hmac
import html
import json
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from build_fixtures import ENDPOINTS, RELEASES, leaf_paths, uid
from profiles import PROFILES

SERVER_NAME = "ontap.netmon.test"  # extra DNS name in the test certificate
OTHER_HOST = "other-host.test"  # where the redirect / foreign-next-link faults point (never resolved by a test)
SVM_PROFILE_SVM = "svm1"  # the svm_ro account's SVM

# collection → the key used for paging (`start.<key>`) and always returned
KEYS = {p: "uuid" for p in ENDPOINTS}
KEYS.update({"/api/storage/disks": "name", "/api/support/ems/events": "index", "/api/security/accounts": "name", "/api/security/roles": "name"})
CONTROL_PARAMS = {"fields", "max_records", "return_records", "return_timeout", "order_by"}
EXTRA_PARAMS = {"/api/snapmirror/relationships": {"list_destinations_only"}}
# paths an SVM-scoped account cannot read (403); IT.7.4 "Account scope"
CLUSTER_ONLY = {
    "/api/cluster/nodes",
    "/api/storage/aggregates",
    "/api/storage/disks",
    "/api/network/ethernet/ports",
    "/api/support/ems/events",
}
FAULTS = {"redirect", "unauthorized", "unavailable", "slow", "oversized", "foreign_next", "next_other_path", "next_loop", "empty_page"}


def err(message: str, code: str, target: str | None = None) -> dict[str, Any]:
    """ONTAP's error body shape (synthetic codes)."""
    e: dict[str, Any] = {"message": message, "code": code}
    if target:
        e["target"] = target
    return {"error": e}


# ------------------------------------------------------------------------------------------------ certificates
def make_certs(cert_dir: Path, hosts: list[str]) -> dict[str, str]:
    """Test CA + server certificate (EC P-256, 2 days) for 127.0.0.1 / localhost / SERVER_NAME / the listen host."""
    cert_dir.mkdir(parents=True, exist_ok=True)
    ossl = shutil.which("openssl")
    if not ossl:
        raise RuntimeError("openssl CLI not found (needed for the test CA)")
    ca_key, ca_pem = cert_dir / "ca.key", cert_dir / "ca.pem"
    key, csr, pem, ext = (cert_dir / n for n in ("server.key", "server.csr", "server.pem", "server.ext"))
    sans = []
    for h in dict.fromkeys(["127.0.0.1", "localhost", SERVER_NAME, *hosts]):
        try:
            socket.inet_pton(socket.AF_INET6 if ":" in h else socket.AF_INET, h)
            sans.append(f"IP:{h}")
        except OSError:
            sans.append(f"DNS:{h}")
    ext.write_text(
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n"
        f"subjectAltName={','.join(sans)}\n"
    )

    def run(*args: str) -> None:
        subprocess.run([ossl, *args], check=True, capture_output=True)

    run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(ca_key))
    run(
        "req", "-x509", "-new", "-key", str(ca_key), "-sha256", "-days", "2", "-out", str(ca_pem),
        "-subj", "/CN=NetworkMonitor ONTAP mock test CA",
        "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        "-addext", "subjectKeyIdentifier=hash",
    )  # fmt: skip
    run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key))
    run("req", "-new", "-key", str(key), "-out", str(csr), "-subj", f"/CN={SERVER_NAME}")
    run(
        "x509", "-req", "-in", str(csr), "-CA", str(ca_pem), "-CAkey", str(ca_key), "-CAcreateserial",
        "-days", "2", "-sha256", "-extfile", str(ext), "-out", str(pem),
    )  # fmt: skip
    der = ssl.PEM_cert_to_DER_cert(pem.read_text())
    return {"ca_file": str(ca_pem), "cert_file": str(pem), "key_file": str(key), "cert_sha256": hashlib.sha256(der).hexdigest()}


# ------------------------------------------------------------------------------------------------ field paths
def get_path(rec: Any, path: str) -> list[Any]:
    """Every value at a dotted path (lists are transparent)."""
    cur = [rec]
    for seg in path.split("."):
        nxt: list[Any] = []
        for c in cur:
            if isinstance(c, list):
                nxt += [x[seg] for x in c if isinstance(x, dict) and seg in x]
            elif isinstance(c, dict) and seg in c:
                nxt.append(c[seg])
        cur = []
        for v in nxt:
            cur += v if isinstance(v, list) else [v]
    return cur


def reduce(rec: Any, paths: list[str]) -> Any:
    """The record with only `paths` (each a leaf or an object prefix); structure kept, lists element-wise."""
    if isinstance(rec, list):
        return [reduce(x, paths) for x in rec]
    if not isinstance(rec, dict):
        return rec
    out: dict[str, Any] = {}
    heads: dict[str, list[str]] = {}
    for p in paths:
        h, _, rest = p.partition(".")
        heads.setdefault(h, []).append(rest)
    for h, rests in heads.items():
        if h not in rec:
            continue
        out[h] = copy.deepcopy(rec[h]) if "" in rests else reduce(rec[h], rests)
    return out


def known(path: str, leaves: set[str]) -> bool:
    return path in leaves or any(lf.startswith(path + ".") for lf in leaves)


def _cmp_value(v: Any) -> Any:
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, int | float):
        return float(v)
    s = str(v)
    try:
        return float(s)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return s


# ONTAP date-time filter values: seconds precision only (9.12.1P5 answers 400 to a fractional second,
# owner finding 2026-12-07: `"&gt;2026-12-07T10:13:44.405435Z" is an invalid value for field "time" (...)`)
FRACTIONAL_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[.,]\d")
TIME_FORMAT_HINT = "(<<YYYY>-<MM>-<DD>T<hh>:<mm>:<ss>[Z|{+|-}<hh>:<mm>]>)"


def bad_time_filter(expr: str) -> bool:
    """A filter value that names a date-time with fractional seconds (any `|` alternative)."""
    return any(FRACTIONAL_TIME.search(alt) for alt in expr.split("|"))


def match_one(value: Any, expr: str) -> bool:
    neg = expr.startswith("!")
    if neg:
        expr = expr[1:]
    for op in (">=", "<=", ">", "<"):
        if expr.startswith(op):
            a, b = _cmp_value(value), _cmp_value(expr[len(op) :])
            try:
                ok = {">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b}[op]
            except TypeError:
                ok = str(a) >= str(b) if op == ">=" else str(a) <= str(b) if op == "<=" else str(a) > str(b) if op == ">" else str(a) < str(b)
            return ok != neg
    sv = str(value).lower() if isinstance(value, bool) else str(value)
    ok = fnmatch.fnmatchcase(sv, expr) if "*" in expr else sv == expr
    return ok != neg


def matches(rec: dict[str, Any], field: str, expr: str) -> bool:
    values = get_path(rec, field)
    return any(any(match_one(v, alt) for alt in expr.split("|")) for v in values)


# ------------------------------------------------------------------------------------------------ state
class Store:
    def __init__(self, data_dir: Path, release: str, password: str) -> None:
        self.password = password
        self.release = release
        self.lock = threading.Lock()
        self.cluster: dict[str, Any] = json.loads((data_dir / "cluster.json").read_text(encoding="utf-8"))
        self.coll: dict[str, list[dict[str, Any]]] = {}
        for path, name in ENDPOINTS.items():
            if path != "/api/cluster":
                self.coll[path] = json.loads((data_dir / name).read_text(encoding="utf-8"))["records"]
        self.fields: dict[str, set[str]] = {k: set(v) for k, v in json.loads((data_dir / "_fields.json").read_text(encoding="utf-8")).items()}
        self.log: list[dict[str, Any]] = []
        self.seq = 0
        self.faults: list[dict[str, Any]] = []
        self.users = {r["name"]: r for r in self.coll["/api/security/accounts"]}
        self.profile_of = {u: p for p, u in PROFILES.items()}

    def overlay(self, endpoints: dict[str, Any]) -> None:
        """A capture (`netmon infra-capture`) replaces the endpoints it holds; the release's
        fixtures keep the rest (accounts and roles for the logins)."""
        for path, doc in endpoints.items():
            if path == "/api/cluster":
                self.cluster = doc
                self.fields[path] = leaf_paths(doc)
            elif isinstance(doc, dict) and isinstance(doc.get("records"), list):
                self.coll[path] = doc["records"]
                self.fields[path] = set().union(*(leaf_paths(r) for r in doc["records"])) if doc["records"] else set()

    def record_log(self, **kw: Any) -> None:
        with self.lock:
            self.seq += 1
            self.log.append({"seq": self.seq, "ts": time.time(), **kw})

    def take_fault(self, path: str, kinds: set[str]) -> dict[str, Any] | None:
        with self.lock:
            for f in self.faults:
                if f["fault"] in kinds and path.startswith(f.get("path", "/")) and (f.get("times") is None or f["times"] > 0):
                    if f.get("times") is not None:
                        f["times"] -= 1
                    return dict(f)
        return None


def _no_line_breaks(text: str) -> str:
    return str(text).replace("\r", "").replace("\n", "")


# ------------------------------------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "netmon-ontap-mock/1.0"
    timeout = 30
    store: Store

    def log_message(self, fmt: str, *args: object) -> None:  # quiet; the request log is the record
        pass

    # ---- plumbing
    def _send(self, code: int, doc: Any = None, headers: dict[str, str] | None = None) -> None:
        data = b"" if doc is None else json.dumps(doc).encode()
        self.send_response(code)
        if doc is not None:
            self.send_header("Content-Type", "application/hal+json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            # no CR / LF from a request value (e.g. a redirect target) can reach the response head
            self.send_header(_no_line_breaks(k), _no_line_breaks(v))
        self.end_headers()
        if self.command != "HEAD" and data:
            self.wfile.write(data)

    def _body(self) -> Any:
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        return json.loads(raw) if raw else None

    def _user(self) -> str | None:
        h = self.headers.get("Authorization") or ""
        if not h.startswith("Basic "):
            return None
        try:
            user, _, pw = base64.b64decode(h[6:], validate=True).decode().partition(":")
        except (ValueError, UnicodeDecodeError):
            return None
        return user if user in self.store.users and hmac.compare_digest(pw, self.store.password) else None

    def _dispatch(self) -> None:
        u = urlsplit(self.path)
        if u.path.startswith("/__mock/"):
            self._control(u.path, u.query)
            return
        status = self._api(u.path.rstrip("/") or "/", u.query)
        self.store.record_log(method=self.command, path=u.path, query=u.query, user=self._log_user, status=status)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _dispatch

    # ---- ONTAP side
    _log_user: str | None = None

    def _api(self, path: str, query: str) -> int:
        st = self.store
        self._log_user = None
        if self.command != "GET":
            self._log_user = self._user()
            self._body()
            self._send(405, err(f'The method "{self.command}" is not allowed on this mock (GET only).', "3"), {"Allow": "GET"})
            return 405
        f = st.take_fault(path, {"slow"})
        if f:
            time.sleep(float(f.get("seconds", 5)))
        if st.take_fault(path, {"unavailable"}):
            self._send(503, err("Service unavailable.", "1"), {"Retry-After": "5"})
            return 503
        user = self._user()
        self._log_user = user
        if user is None or st.take_fault(path, {"unauthorized"}):
            self._send(401, err("not authorized for that command", "6"), {"WWW-Authenticate": 'Basic realm="ONTAP"'})
            return 401
        f = st.take_fault(path, {"redirect"})
        if f:
            loc = f"https://{f.get('host', OTHER_HOST)}{path}" + (f"?{query}" if query else "")
            self._send(302, None, {"Location": loc})
            return 302
        profile = st.profile_of.get(user, "")
        if profile == "no_role_read" and path.startswith("/api/security"):
            self._send(403, err("not authorized for that command", "6"))
            return 403
        if profile == "svm_ro" and (path in CLUSTER_ONLY or (path.startswith("/api/security/roles") and uid("svm", SVM_PROFILE_SVM) not in path)):
            self._send(403, err("not authorized for that command", "6"))
            return 403
        try:
            params = parse_qsl(query, keep_blank_values=True, strict_parsing=False)
        except ValueError:
            params = []
        if path == "/api/cluster":
            return self._doc(path, st.cluster, params)
        if path in st.coll:
            return self._collection(path, query, params, profile)
        parts = path.split("/")
        if path.startswith("/api/security/roles/") and len(parts) == 6:
            owner, name = parts[4], parts[5]
            rec = next((r for r in st.coll["/api/security/roles"] if r["owner"]["uuid"] == owner and r["name"] == name), None)
            if rec is None:
                self._send(404, err("entry doesn't exist", "4", "name"))
                return 404
            return self._doc("/api/security/roles", rec, params)
        base, key = path.rsplit("/", 1)
        if base in st.coll:
            k = KEYS.get(base, "uuid")
            rec = next((r for r in self._visible(base, profile) if str(r.get(k)) == key), None)
            if rec is None:
                self._send(404, err("entry doesn't exist", "4", k))
                return 404
            return self._doc(base, rec, params)
        self._send(404, err("API not found", "4"))
        return 404

    def _visible(self, path: str, profile: str) -> list[dict[str, Any]]:
        recs = self.store.coll[path]
        if profile != "svm_ro":
            return recs
        svm = SVM_PROFILE_SVM

        def mine(r: dict[str, Any]) -> bool:
            if path == "/api/svm/svms":
                return r.get("name") == svm
            if path == "/api/security/accounts":
                return r.get("owner", {}).get("name") == svm
            if path == "/api/snapmirror/relationships":
                return svm in (r["source"]["svm"]["name"], r["destination"]["svm"]["name"])
            return r.get("svm", {}).get("name") == svm or r.get("owner", {}).get("name") == svm

        return [r for r in recs if mine(r)]

    def _fields_param(self, path: str, params: list[tuple[str, str]]) -> tuple[list[str] | None, str | None]:
        """(requested fields or None for the default, an unknown field)."""
        raw = [v for k, v in params if k == "fields"]
        if not raw:
            return None, None
        req = [x.strip() for v in raw for x in v.split(",") if x.strip()]
        if any(x in ("*", "**") for x in req):
            return ["*"], None
        leaves = self.store.fields.get(path, set())
        for x in req:
            if not known(x, leaves):
                return None, x
        return req, None

    def _doc(self, path: str, doc: dict[str, Any], params: list[tuple[str, str]]) -> int:
        fields, bad = self._fields_param(path, params)
        if bad:
            self._send(400, err(f'The value "{bad}" is invalid for field "fields"', "262197", "fields"))
            return 400
        for k, _ in params:
            if k not in CONTROL_PARAMS:
                self._send(400, err(f'Unexpected argument "{k}".', "262179", k))
                return 400
        out = doc if fields in (None, ["*"]) else reduce(doc, fields + [KEYS.get(path, "uuid"), "name"])
        self._send(200, out)
        return 200

    def _collection(self, path: str, query: str, params: list[tuple[str, str]], profile: str) -> int:
        st = self.store
        key = KEYS.get(path, "uuid")
        fields, bad = self._fields_param(path, params)
        if bad:
            self._send(400, err(f'The value "{bad}" is invalid for field "fields"', "262197", "fields"))
            return 400
        leaves = st.fields.get(path, set())
        extras = EXTRA_PARAMS.get(path, set())
        filters: list[tuple[str, str]] = []
        start: str | None = None
        max_records: int | None = None
        order: tuple[str, bool] = (key, False)
        return_records = True
        for k, v in params:
            if k == "max_records":
                if not v.isdigit() or int(v) < 1:
                    self._send(400, err(f'The value "{v}" is invalid for field "max_records"', "262196", "max_records"))
                    return 400
                max_records = int(v)
            elif k == "return_timeout":
                if not v.isdigit() or int(v) > 120:
                    self._send(400, err(f'The value "{v}" is invalid for field "return_timeout" (0-120)', "262196", "return_timeout"))
                    return 400
            elif k == "return_records":
                return_records = v.lower() != "false"
            elif k == "order_by":
                f, _, d = v.partition(" ")
                if not known(f, leaves):
                    self._send(400, err(f'The value "{f}" is invalid for field "order_by"', "262197", "order_by"))
                    return 400
                order = (f, d.strip().lower() == "desc")
            elif k == "fields":
                pass
            elif k == f"start.{key}":
                start = v
            elif k.startswith("start."):
                self._send(400, err(f'Unexpected argument "{k}".', "262179", k))
                return 400
            elif k in extras:
                if k == "list_destinations_only" and v.lower() not in ("true", "false"):
                    self._send(400, err(f'The value "{v}" is invalid for field "{k}"', "262196", k))
                    return 400
            elif known(k, leaves):
                if bad_time_filter(v):
                    self._send(400, err(f'"{html.escape(v, quote=False)}" is an invalid value for field "{k}" {TIME_FORMAT_HINT}', "262196", k))
                    return 400
                filters.append((k, v))
            else:
                self._send(400, err(f'Unexpected argument "{k}".', "262179", k))
                return 400
        with st.lock:
            recs = [r for r in self._visible(path, profile) if all(matches(r, f, e) for f, e in filters)]

        def sort_key(r: dict[str, Any]) -> tuple[int, Any]:
            vals = get_path(r, order[0])
            if not vals:
                return (1, "")
            v = _cmp_value(vals[0])
            return (0, v if isinstance(v, float) else str(v))

        recs.sort(key=sort_key, reverse=order[1])
        pos = 0
        if start is not None:
            idx = next((i for i, r in enumerate(recs) if str(r.get(key)) == start), None)
            pos = len(recs) if idx is None else idx + 1
        page = recs[pos : pos + max_records] if max_records else recs[pos:]
        more = max_records is not None and pos + len(page) < len(recs)
        f_empty = st.take_fault(path, {"empty_page"}) if pos > 0 else None
        if f_empty and pos >= int(f_empty.get("after_records", 0)):
            page, more = [], False
        self_href = path + (f"?{query}" if query else "")
        links: dict[str, Any] = {"self": {"href": self_href}}
        if more:
            keep = [(k, v) for k, v in params if not k.startswith("start.")]
            href = path + "?" + urlencode([*keep, (f"start.{key}", str(page[-1].get(key)))], quote_via=quote)
            if st.take_fault(path, {"foreign_next"}):
                href = f"https://{OTHER_HOST}{href}"
            elif st.take_fault(path, {"next_other_path"}):
                href = href.replace(path, "/api/storage/luns" if path != "/api/storage/luns" else "/api/storage/volumes", 1)
            elif st.take_fault(path, {"next_loop"}):
                href = self_href
            links["next"] = {"href": href}
        if fields is None:
            sel: list[str] | None = [key, "name"]
        elif fields == ["*"]:
            sel = None
        else:
            sel = [*fields, key]
        out: dict[str, Any] = {"num_records": len(page), "_links": links}
        if return_records:
            out["records"] = [reduce(r, sel) if sel else r for r in page]
        f = st.take_fault(path, {"oversized"})
        if f:
            out["_padding"] = "x" * int(f.get("bytes", 20_000_000))
        self._send(200, out)
        return 200

    # ---- control side
    def _control(self, path: str, query: str) -> None:
        st = self.store
        cmd = path[len("/__mock/") :].rstrip("/")
        try:
            body = self._body()
        except json.JSONDecodeError:
            self._send(400, {"error": "body is not JSON"})
            return
        if cmd == "health" and self.command == "GET":
            self._send(200, {"ok": True, "release": st.release})
        elif cmd == "log" and self.command == "GET":
            with st.lock:
                self._send(200, {"items": list(st.log)})
        elif cmd == "log" and self.command == "DELETE":
            with st.lock:
                st.log.clear()
            self._send(200, {"ok": True})
        elif cmd == "faults" and self.command == "PUT":
            faults = (body or {}).get("faults", [])
            bad = [f for f in faults if f.get("fault") not in FAULTS]
            if bad:
                self._send(400, {"error": f"unknown fault(s): {bad}", "known": sorted(FAULTS)})
                return
            with st.lock:
                st.faults = [dict(f) for f in faults]
            self._send(200, {"faults": st.faults})
        elif cmd == "faults" and self.command == "GET":
            with st.lock:
                self._send(200, {"faults": st.faults})
        elif cmd == "faults" and self.command == "DELETE":
            with st.lock:
                st.faults = []
            self._send(200, {"ok": True})
        elif cmd == "ems" and self.command == "POST":
            self._send(200, {"items": self._add_ems((body or {}).get("events", []))})
        elif cmd == "records" and self.command == "POST":
            code, doc = self._records(body or {})
            self._send(code, doc)
        else:
            self._send(404, {"error": f"unknown control call {self.command} {path}"})

    def _add_ems(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        st = self.store
        nodes = [n["name"] for n in st.coll["/api/cluster/nodes"]]
        out = []
        with st.lock:
            coll = st.coll["/api/support/ems/events"]
            for e in events:
                node = e.get("node", nodes[0])
                rec = {
                    "index": max((r["index"] for r in coll), default=999) + 1,
                    "time": e.get("time") or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "node": {"name": node, "uuid": uid("node", node)},
                    "message": {"name": e.get("name", "qa.test.event"), "severity": e.get("severity", "error")},
                    "log_message": e.get("log_message", "QA test event"),
                    "source": "qa",
                }
                coll.append(rec)
                out.append(rec)
        return out

    def _records(self, body: dict[str, Any]) -> tuple[int, Any]:
        """{"path", "key", "set": {dotted: value}} | {"path", "key", "delete": true} | {"path", "add": record}."""
        st = self.store
        path = body.get("path", "")
        if path == "/api/cluster":
            with st.lock:
                for dotted, v in (body.get("set") or {}).items():
                    _set(st.cluster, dotted, v)
                return 200, st.cluster
        if path not in st.coll:
            return 404, {"error": f"unknown collection {path}"}
        k = KEYS.get(path, "uuid")
        with st.lock:
            coll = st.coll[path]
            if "add" in body:
                coll.append(body["add"])
                return 200, body["add"]
            rec = next((r for r in coll if str(r.get(k)) == str(body.get("key"))), None)
            if rec is None:
                return 404, {"error": f"no record {k}={body.get('key')}"}
            if body.get("delete"):
                coll.remove(rec)
                return 200, {"deleted": body.get("key")}
            for dotted, v in (body.get("set") or {}).items():
                _set(rec, dotted, v)
            return 200, rec


def _set(doc: dict[str, Any], dotted: str, value: Any) -> None:
    *head, last = dotted.split(".")
    cur = doc
    for seg in head:
        cur = cur.setdefault(seg, {})
    cur[last] = value


class TLSServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], ctx: ssl.SSLContext) -> None:
        super().__init__(addr, Handler)
        self.ctx = ctx

    def finish_request(self, request: Any, client_address: Any) -> None:  # TLS handshake in the request thread
        try:
            tls = self.ctx.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return  # e.g. a client that rejects the certificate (pin mismatch): no HTTP request, nothing logged
        try:
            Handler(tls, client_address, self)
        finally:
            try:
                tls.close()
            except OSError:
                pass


# ------------------------------------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--release", default="9.12.1", choices=RELEASES)
    ap.add_argument("--capture", type=Path, default=None, help="serve a netmon infra-capture file over the release's fixtures")
    ap.add_argument("--scale", action="store_true", help="5 000 volumes / 2 000 LUNs (gen_scale.py) instead of the fixtures")
    ap.add_argument("--fixtures", type=Path, default=HERE / "fixtures", help="the fixtures root (release sub-directories)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--password-stdin", action="store_true", help="read the accounts' password (one line) from stdin")
    ap.add_argument("--state-dir", type=Path, default=None, help="certificates (and the scale data); a temp dir by default")
    a = ap.parse_args()
    if not a.password_stdin:
        ap.error("--password-stdin is required (generate a password per run and pipe it in)")
    password = sys.stdin.readline().rstrip("\r\n")
    if len(password) < 12:
        ap.error("the password from stdin must have at least 12 characters")

    created = a.state_dir is None
    state = Path(a.state_dir or tempfile.mkdtemp(prefix="netmon-ontap-"))
    state.mkdir(parents=True, exist_ok=True)
    data_dir = a.fixtures / a.release
    if a.scale:
        from gen_scale import scale

        data_dir = state / "scale"
        data_dir.mkdir(exist_ok=True)
        for name, doc in scale(a.release).items():
            (data_dir / name).write_text(json.dumps(doc), encoding="utf-8")
    certs = make_certs(state / "certs", [a.host])
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certs["cert_file"], certs["key_file"])

    Handler.store = Store(data_dir, a.release, password)
    if a.capture:
        cap = json.loads(a.capture.read_text(encoding="utf-8"))
        if cap.get("format") != "netmon-capture/1":
            ap.error(f"{a.capture}: not a netmon-capture/1 file")
        Handler.store.overlay(cap["endpoints"])
    srv = TLSServer((a.host, a.port), ctx)
    port = srv.server_address[1]
    stop = threading.Event()

    def on_signal(*_: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    th.start()
    host_url = f"[{a.host}]" if ":" in a.host else a.host
    ready = {
        "url": f"https://{host_url}:{port}",
        "host": a.host,
        "port": port,
        "server_name": SERVER_NAME,
        "ca_file": certs["ca_file"],
        "cert_sha256": certs["cert_sha256"],
        "release": a.release,
        "scale": a.scale,
        "profiles": PROFILES,
        "login": "per_run",
        "control_url": f"https://{host_url}:{port}/__mock/",
        "state_dir": str(state),
        "pid": __import__("os").getpid(),
    }
    print("READY " + json.dumps(ready), flush=True)
    try:
        while not stop.wait(0.2):
            pass
    finally:
        srv.shutdown()
        srv.server_close()
        if created:
            shutil.rmtree(state, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
