#!/usr/bin/env python3
"""HTTP JSON "appliance" simulator for the infrastructure line (architecture § IT.4.3 F0-Q1).

A generic web-managed appliance whose REST API changes with its firmware version, so the `http_get` kind
(data-model § [infra-F0] Service template file format), query variants, version detection and
`version_status` can be exercised end to end, plus instance-set churn, access denial, absent paths,
redirects, oversized and slow responses. Vendor-neutral, stdlib only, deterministic.

    python tests/sim/httpapp/appliance.py --port 18300 --control-port 18301 [--version 2.4.1]
        [--host 127.0.0.1] [--cert cert.pem --key key.pem] [--log requests.jsonl]

Prints ``READY <port> <control port>`` on stdout once both listen.

Appliance API (the monitored target; every path answers JSON unless stated):

    GET /api/about           {"product", "version", "edition", "platform", "serial"}  (every version)
    -- firmware 1.x ("v1" API) --
    GET /api/v1/status       {"state": "ok"|"degraded"|"failed", "uptime_s", "load": {"cpu_pct", "mem_pct"}}
    GET /api/v1/disks        {"disks": [{"name", "size_gb", "free_gb", "state": "online"|"offline"}]}
    -- firmware 2.x and later ("v2" API) --
    GET /api/v2/health       {"status": {"state"}, "uptime_s", "cpu": {"pct"}, "memory": {"pct"}}
    GET /api/v2/volumes      {"items": [{"id", "label", "capacity_bytes", "free_bytes", "mounted_on",
                              "online"}], "total"}
    GET /api/v2/services     {"items": [{"name", "state": "running"|"stopped", "start_mode":
                              "auto"|"manual"|"disabled"}]}
    -- firmware 3.x and later ("newer than the template": v2 health and volumes kept, services moved) --
    GET /api/v3/services     as v2 services, under "services" instead of "items"
    -- every version --
    GET /metrics             text/plain Prometheus-style lines ("appliance_cpu_pct 12.5", ...) for regex
    GET /redirect            302 to /api/about (a collector must not follow it)
    GET /big?kb=N            a JSON document of about N KiB (response-size cap)
    GET /slow?ms=N           waits N ms (≤ 120 000), then answers {"slept_ms": N}
    GET /status/<code>       answers that HTTP status with {"status": <code>}

A path of another API generation answers 404 {"error": "not_found"} ("not_present"). With authentication
configured (control `/auth`), every appliance path except `/api/about` needs it (`/api/about` too with
`"protect_about": true`, so a wrong credential fails a whole collection): missing or wrong credentials → 401 with
`WWW-Authenticate`; a path in the control `/deny` list → 403 ("denied").

Control API (``--control-port``; for tests only, never reachable through the appliance port):

    GET  /health                 200 {"ok": true}
    GET  /state                  the whole simulator state (secrets shown as "***")
    POST /reset                  back to the start state (version from --version)
    POST /version   {"version": "1.9.2", "edition"?: "...", "platform"?: "..."}
    POST /auth      {"mode": "none"|"basic"|"bearer", "username"?, "password"?, "token"?, "protect_about"?: bool}
    POST /deny      {"paths": ["/api/v2/services", ...]}           ([] clears)
    POST /down      {"status": 503}  every appliance path answers that status;  POST /up  clears it
    POST /latency   {"ms": 0}        added to every appliance response
    POST /health    {"state": "ok"|"degraded"|"failed", "cpu_pct"?: n, "mem_pct"?: n}
    POST /volumes   {"set": [...] } replaces the list (v2 field names), or {"add": {...}} / {"remove": "<id>"}
                    / {"patch": {"id": "...", ...fields}}
    POST /services  same verbs as /volumes (key "name")
    GET  /log       the request log: [{"t", "method", "path", "status", "auth": "none"|"basic"|"bearer",
                    "auth_ok": bool}] — header values are never logged
    DELETE /log     clears it
"""

from __future__ import annotations

import argparse
import base64
import copy
import hmac
import json
import signal
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

LOCK = threading.Lock()

START_VOLUMES = [
    {
        "id": "vol-0001",
        "label": "system",
        "capacity_bytes": 64 * 2**30,
        "free_bytes": 40 * 2**30,
        "mounted_on": "ctrl-a",
        "online": True,
    },
    {
        "id": "vol-0002",
        "label": "data",
        "capacity_bytes": 2048 * 2**30,
        "free_bytes": 256 * 2**30,
        "mounted_on": "ctrl-a",
        "online": True,
    },
    {
        "id": "vol-0003",
        "label": "archive",
        "capacity_bytes": 4096 * 2**30,
        "free_bytes": 3900 * 2**30,
        "mounted_on": "ctrl-b",
        "online": True,
    },
    {
        "id": "vol-0004",
        "label": "scratch",
        "capacity_bytes": 128 * 2**30,
        "free_bytes": 120 * 2**30,
        "mounted_on": "ctrl-b",
        "online": False,
    },
]
START_SERVICES = [
    {"name": "web_ui", "state": "running", "start_mode": "auto"},
    {"name": "replication", "state": "running", "start_mode": "auto"},
    {"name": "snapshot_scheduler", "state": "stopped", "start_mode": "auto"},
    {"name": "telemetry", "state": "stopped", "start_mode": "manual"},
    {"name": "legacy_ftp", "state": "stopped", "start_mode": "disabled"},
    {"name": "test_probe", "state": "running", "start_mode": "auto"},
]


def start_state(version: str) -> dict[str, Any]:
    return {
        "version": version,
        "edition": "standard",
        "platform": "linux",
        "serial": "QA-0000-0001",
        "auth": {"mode": "none", "username": None, "password": None, "token": None, "protect_about": False},
        "deny": [],
        "down": None,
        "latency_ms": 0,
        "health": {"state": "ok", "cpu_pct": 12.5, "mem_pct": 41.0},
        "volumes": copy.deepcopy(START_VOLUMES),
        "services": copy.deepcopy(START_SERVICES),
        "started": time.time(),
    }


STATE: dict[str, Any] = start_state("2.4.1")
LOG: list[dict[str, Any]] = []
START_VERSION = "2.4.1"


def major(version: str) -> int:
    try:
        return int(version.split(".")[0])
    except ValueError:
        return 0


def v1_disks(volumes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "name": v["label"],
            "size_gb": round(v["capacity_bytes"] / 2**30, 1),
            "free_gb": round(v["free_bytes"] / 2**30, 1),
            "state": "online" if v["online"] else "offline",
        }
        for v in volumes
    ]


class Appliance(BaseHTTPRequestHandler):
    server_version = "qa-appliance/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def _send(
        self,
        code: int,
        body: Any,
        ctype: str = "application/json",
        extra: dict | None = None,
    ) -> None:
        data = (json.dumps(body) if ctype == "application/json" else str(body)).encode()
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _auth(self, st: dict[str, Any]) -> tuple[str, bool]:
        header = self.headers.get("Authorization") or ""
        kind = (
            "basic"
            if header.lower().startswith("basic ")
            else "bearer"
            if header.lower().startswith("bearer ")
            else "none"
        )
        cfg = st["auth"]
        if cfg["mode"] == "none":
            return kind, True
        if cfg["mode"] == "basic" and kind == "basic":
            try:
                user, _, pw = base64.b64decode(header[6:].strip()).decode().partition(":")
            except ValueError:
                return kind, False
            ok = hmac.compare_digest(user, cfg["username"] or "") and hmac.compare_digest(
                pw, cfg["password"] or ""
            )
            return kind, ok
        if cfg["mode"] == "bearer" and kind == "bearer":
            return kind, hmac.compare_digest(header[7:].strip(), cfg["token"] or "")
        return kind, False

    def do_GET(self) -> None:  # noqa: N802
        url = urlsplit(self.path)
        path, query = url.path, parse_qs(url.query)
        with LOCK:
            st = copy.deepcopy(STATE)
        auth_kind, auth_ok = self._auth(st)
        if st["latency_ms"]:
            time.sleep(st["latency_ms"] / 1000)
        code, body, ctype, extra = self._route(st, path, query, auth_ok)
        with LOCK:
            LOG.append(
                {
                    "t": round(time.time(), 3),
                    "method": "GET",
                    "path": path,
                    "status": code,
                    "auth": auth_kind,
                    "auth_ok": auth_ok,
                }
            )
        self._send(code, body, ctype, extra)

    do_HEAD = do_GET  # noqa: N815

    def _route(
        self, st: dict[str, Any], path: str, query: dict[str, list[str]], auth_ok: bool
    ) -> tuple[int, Any, str, dict | None]:
        if st["down"]:
            return st["down"], {"error": "unavailable"}, "application/json", None
        protected = path != "/api/about" or bool(st["auth"].get("protect_about"))
        if protected and st["auth"]["mode"] != "none" and not auth_ok:
            realm = (
                'Basic realm="appliance"'
                if st["auth"]["mode"] == "basic"
                else 'Bearer realm="appliance"'
            )
            return (
                401,
                {"error": "unauthorized"},
                "application/json",
                {"WWW-Authenticate": realm},
            )
        if path in st["deny"]:
            return 403, {"error": "forbidden"}, "application/json", None
        m = major(st["version"])
        h = st["health"]
        uptime = int(time.time() - st["started"])
        if path == "/api/about":
            return (
                200,
                {k: st[k] for k in ("version", "edition", "platform", "serial")}
                | {"product": "QA Appliance"},
                "application/json",
                None,
            )
        if m < 2 and path == "/api/v1/status":
            return (
                200,
                {
                    "state": h["state"],
                    "uptime_s": uptime,
                    "load": {"cpu_pct": h["cpu_pct"], "mem_pct": h["mem_pct"]},
                },
                "application/json",
                None,
            )
        if m < 2 and path == "/api/v1/disks":
            return 200, {"disks": v1_disks(st["volumes"])}, "application/json", None
        if m >= 2 and path == "/api/v2/health":
            body = {
                "status": {"state": h["state"]},
                "uptime_s": uptime,
                "cpu": {"pct": h["cpu_pct"]},
                "memory": {"pct": h["mem_pct"]},
            }
            return 200, body, "application/json", None
        if m >= 2 and path == "/api/v2/volumes":
            return (
                200,
                {"items": st["volumes"], "total": len(st["volumes"])},
                "application/json",
                None,
            )
        if m == 2 and path == "/api/v2/services":
            return 200, {"items": st["services"]}, "application/json", None
        if m >= 3 and path == "/api/v3/services":
            return 200, {"services": st["services"]}, "application/json", None
        if path == "/metrics":
            lines = [
                "# TYPE appliance_cpu_pct gauge",
                f"appliance_cpu_pct {h['cpu_pct']}",
                f"appliance_mem_pct {h['mem_pct']}",
                f"appliance_volumes_online {sum(1 for v in st['volumes'] if v['online'])}",
                f'appliance_info{{version="{st["version"]}"}} 1',
            ]
            return 200, "\n".join(lines) + "\n", "text/plain", None
        if path == "/redirect":
            return (
                302,
                {"redirect": "/api/about"},
                "application/json",
                {"Location": "/api/about"},
            )
        if path == "/big":
            kb = max(1, min(int((query.get("kb") or ["1024"])[0]), 1 << 20))
            return 200, {"pad": "x" * (kb * 1024)}, "application/json", None
        if path == "/slow":
            ms = max(0, min(int((query.get("ms") or ["1000"])[0]), 120_000))
            time.sleep(ms / 1000)
            return 200, {"slept_ms": ms}, "application/json", None
        if path.startswith("/status/"):
            try:
                code = int(path.rsplit("/", 1)[1])
            except ValueError:
                code = 400
            if not 200 <= code <= 599:
                code = 400
            return code, {"status": code}, "application/json", None
        return 404, {"error": "not_found"}, "application/json", None


def _list_verb(items: list[dict[str, Any]], key: str, body: dict[str, Any]) -> list[dict[str, Any]]:
    if "set" in body:
        return list(body["set"])
    if "add" in body:
        return [i for i in items if i[key] != body["add"][key]] + [body["add"]]
    if "remove" in body:
        return [i for i in items if i[key] != body["remove"]]
    if "patch" in body:
        p = body["patch"]
        return [({**i, **p} if i[key] == p[key] else i) for i in items]
    raise ValueError("expected one of set / add / remove / patch")


class Control(BaseHTTPRequestHandler):
    server_version = "qa-appliance-control/1.0"

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def _json(self, code: int, body: Any) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw or b"{}")

    @staticmethod
    def _public() -> dict[str, Any]:
        st = copy.deepcopy(STATE)
        for k in ("password", "token"):
            if st["auth"][k]:
                st["auth"][k] = "***"
        return st

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            return self._json(200, {"ok": True})
        with LOCK:
            if self.path == "/state":
                return self._json(200, self._public())
            if self.path == "/log":
                return self._json(200, list(LOG))
        self._json(404, {"error": "not_found"})

    def do_DELETE(self) -> None:  # noqa: N802
        if self.path == "/log":
            with LOCK:
                LOG.clear()
            return self._json(200, {"ok": True})
        self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        global STATE
        try:
            body = self._body()
            with LOCK:
                if self.path == "/reset":
                    STATE = start_state(START_VERSION)
                elif self.path == "/version":
                    STATE["version"] = str(body["version"])
                    for k in ("edition", "platform"):
                        if k in body:
                            STATE[k] = str(body[k])
                elif self.path == "/auth":
                    mode = body.get("mode", "none")
                    if mode not in ("none", "basic", "bearer"):
                        raise ValueError("mode")
                    STATE["auth"] = {
                        "mode": mode,
                        "username": body.get("username"),
                        "password": body.get("password"),
                        "token": body.get("token"),
                        "protect_about": bool(body.get("protect_about", False)),
                    }
                elif self.path == "/deny":
                    STATE["deny"] = [str(p) for p in body.get("paths", [])]
                elif self.path == "/down":
                    STATE["down"] = int(body.get("status", 503))
                elif self.path == "/up":
                    STATE["down"] = None
                elif self.path == "/latency":
                    STATE["latency_ms"] = max(0, min(int(body.get("ms", 0)), 120_000))
                elif self.path == "/health":
                    for k in ("state", "cpu_pct", "mem_pct"):
                        if k in body:
                            STATE["health"][k] = body[k]
                elif self.path == "/volumes":
                    STATE["volumes"] = _list_verb(STATE["volumes"], "id", body)
                elif self.path == "/services":
                    STATE["services"] = _list_verb(STATE["services"], "name", body)
                else:
                    return self._json(404, {"error": "not_found"})
                return self._json(200, self._public())
        except (ValueError, KeyError, TypeError) as exc:
            return self._json(400, {"error": str(exc)})


def serve(server: ThreadingHTTPServer) -> threading.Thread:
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return t


def main(argv: list[str] | None = None) -> int:
    global START_VERSION, STATE
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--control-port", type=int, default=0)
    ap.add_argument("--version", default="2.4.1", help="firmware version at start")
    ap.add_argument("--cert", help="PEM certificate: serve the appliance API over TLS")
    ap.add_argument("--key", help="PEM key of --cert")
    ap.add_argument("--log", help="also append the request log to this JSON-lines file at exit")
    args = ap.parse_args(argv)
    START_VERSION = args.version
    STATE = start_state(args.version)
    app = ThreadingHTTPServer((args.host, args.port), Appliance)
    app.daemon_threads = True
    if args.cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2  # no TLS 1.0 / 1.1 (CodeQL)
        ctx.load_cert_chain(args.cert, args.key)
        app.socket = ctx.wrap_socket(app.socket, server_side=True)
    ctl = ThreadingHTTPServer(("127.0.0.1", args.control_port), Control)
    ctl.daemon_threads = True
    serve(app)
    serve(ctl)

    def _stop(*_: object) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)
    print(f"READY {app.server_address[1]} {ctl.server_address[1]}", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        if args.log:
            with open(args.log, "a", encoding="utf-8") as f, LOCK:
                for rec in LOG:
                    f.write(json.dumps(rec) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
