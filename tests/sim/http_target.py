#!/usr/bin/env python3
"""Toggleable HTTP target for E2E tests (stdlib only).

    python tests/sim/http_target.py --port 18081

Endpoints:
    GET  /          200 "NetworkMonitor sim OK" while healthy, 503 "sim failing" while failing
    GET  /health    always 200 (readiness probe for the test harness)
    GET  /state     {"healthy": bool, "hits": int}
    POST|GET /toggle   flip the state, returns the new state
    POST|GET /fail     force failing
    POST|GET /ok       force healthy

[infra-S6] S6-Q0, additive, with --exchange (the `exchange_endpoints` http_get checks; nothing changes without it):
    GET  /owa/                              302 to /owa/auth/logon.aspx (alive without authentication)
    GET  /owa/auth/logon.aspx               200, but reaching it is a violation ("redirect_followed")
    GET  /EWS/Exchange.asmx                 401 with WWW-Authenticate Negotiate, NTLM
    GET  /autodiscover/autodiscover.xml     401 likewise
    POST /exchange/status?path=/owa/&status=503    set one path's status (0 = back to the default)
    GET  /exchange/log | /exchange/violations      the hits {time, method, path, status, authorization (bool)}
    DELETE /exchange/log                    clear both
  Violations: a request carrying an Authorization header ("authenticated"), a redirect followed, a method other
  than GET / HEAD. --tls-cert / --tls-key serve HTTPS (TLS 1.2 floor). Paths are matched case-insensitively.
"""

from __future__ import annotations

import argparse
import json
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

STATE = {"healthy": True, "hits": 0}
LOCK = threading.Lock()
# [infra-S6] S6-Q0 Exchange endpoints (--exchange)
EXCHANGE = False
EX_DEFAULT = {"/owa/": 302, "/owa/auth/logon.aspx": 200, "/ews/exchange.asmx": 401,
              "/autodiscover/autodiscover.xml": 401}
EX_STATUS: dict[str, int] = {}
EX_LOG: list[dict] = []
EX_VIOLATIONS: list[dict] = []


class Handler(BaseHTTPRequestHandler):
    server_version = "netmon-sim-http/1.0"

    def log_message(self, fmt: str, *args: object) -> None:  # quiet
        pass

    def _send(self, code: int, body: str, ctype: str = "text/plain; charset=utf-8") -> None:
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, obj: object) -> None:
        self._send(200, json.dumps(obj), "application/json")

    def _exchange(self) -> bool:
        """[infra-S6] the Exchange endpoints and their control calls; False when the path is not one of them."""
        u = urlsplit(self.path)
        path = u.path.lower()
        if path == "/exchange/status" and self.command == "POST":
            q = parse_qs(u.query)
            target, status = q.get("path", [""])[0].lower(), int(q.get("status", ["0"])[0])
            with LOCK:
                if status:
                    EX_STATUS[target] = status
                else:
                    EX_STATUS.pop(target, None)
            self._json({"path": target, "status": status or EX_DEFAULT.get(target)})
            return True
        if path in ("/exchange/log", "/exchange/violations") and self.command == "GET":
            with LOCK:
                self._json(list(EX_LOG if path.endswith("log") else EX_VIOLATIONS))
            return True
        if path == "/exchange/log" and self.command == "DELETE":
            with LOCK:
                EX_LOG.clear()
                EX_VIOLATIONS.clear()
            self._json({"ok": True})
            return True
        if path not in EX_DEFAULT:
            return False
        with LOCK:
            status = EX_STATUS.get(path, EX_DEFAULT[path])
        rec = {"time": time.time(), "method": self.command, "path": u.path, "status": status,
               "authorization": bool(self.headers.get("Authorization"))}
        kinds = []
        if rec["authorization"]:
            kinds.append("authenticated")
        if path == "/owa/auth/logon.aspx":
            kinds.append("redirect_followed")
        if self.command not in ("GET", "HEAD"):
            kinds.append("method")
        with LOCK:
            EX_LOG.append(rec)
            EX_VIOLATIONS.extend({**rec, "kind": k} for k in kinds)
        headers: dict[str, str] = {}
        if status == 302:
            headers["Location"] = "/owa/auth/logon.aspx?url=%2fowa%2f&reason=0"
        if status == 401:
            headers["WWW-Authenticate"] = "Negotiate"
        body = "" if status in (302, 401) else "QA Exchange sim"
        data = body.encode()
        self.send_response(status)
        if status == 401:
            self.send_header("WWW-Authenticate", "NTLM")
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD" and data:
            self.wfile.write(data)
        return True

    def _control(self) -> bool:
        path = self.path.split("?", 1)[0]
        with LOCK:
            if path == "/toggle":
                STATE["healthy"] = not STATE["healthy"]
            elif path == "/fail":
                STATE["healthy"] = False
            elif path == "/ok":
                STATE["healthy"] = True
            elif path == "/state":
                pass
            else:
                return False
            snapshot = dict(STATE)
        self._json(snapshot)
        return True

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if EXCHANGE and self._exchange():
            return
        if path == "/health":
            self._send(200, "ok")
            return
        if self._control():
            return
        with LOCK:
            STATE["hits"] += 1
            healthy = STATE["healthy"]
        if healthy:
            self._send(200, "NetworkMonitor sim OK")
        else:
            self._send(503, "sim failing")

    do_HEAD = do_GET

    def do_POST(self) -> None:  # noqa: N802
        if EXCHANGE and self._exchange():
            return
        if not self._control():
            self._send(404, "not found")

    def do_DELETE(self) -> None:  # noqa: N802
        if not (EXCHANGE and self._exchange()):
            self._send(404, "not found")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=18081)
    p.add_argument("--exchange", action="store_true", help="[infra-S6] serve the Exchange endpoints")
    p.add_argument("--tls-cert", default="", help="[infra-S6] PEM certificate: serve HTTPS")
    p.add_argument("--tls-key", default="")
    a = p.parse_args()
    global EXCHANGE
    EXCHANGE = a.exchange
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    scheme = "http"
    if a.tls_cert:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(a.tls_cert, a.tls_key or None)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        scheme = "https"
    print(f"http_target listening on {scheme}://{a.host}:{srv.server_address[1]}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
