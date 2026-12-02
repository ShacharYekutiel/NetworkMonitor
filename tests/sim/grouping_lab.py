#!/usr/bin/env python3
"""[grouping] Killable lab targets for the 1.8.0 alert-grouping E2E specs (stdlib only).

    python3 tests/sim/grouping_lab.py --hosts 127.0.0.181,127.0.0.182 [--http-port 8080] [--tcp-ports 9000,9001]
                                      [--control-port N]

Per host: an HTTP server (GET / -> 200 "NetworkMonitor sim OK") and raw TCP listeners (accept + close). The
processes are never stopped by the specs; outages are made with iptables in the OUTPUT chain (see
tests/e2e/lib/labGrouping.ts), so "kill" takes ping, HTTP and TCP down at the same moment and "break HTTP" takes
one service down while the host still answers ping:

    ICMP DROP                       -> the ping sensor times out (down)
    TCP REJECT --reject-with tcp-reset on a port -> connection refused at once (down)

Every rule carries the comment "netmon-e2e-grp" so a spec (and run.sh teardown) can remove all of them.
Prints "READY" once every listener is bound. GET http://127.0.0.1:<control-port>/health answers 200 when given.
"""

from __future__ import annotations

import argparse
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Ok(BaseHTTPRequestHandler):
    server_version = "netmon-sim-grouping/1.0"

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        data = b"NetworkMonitor sim OK"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    do_HEAD = do_GET


def tcp_listener(host: str, port: int) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((host, port))
    s.listen(64)

    def loop() -> None:
        while True:
            try:
                c, _ = s.accept()
                c.close()
            except OSError:
                return

    threading.Thread(target=loop, daemon=True).start()
    return s


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--hosts", required=True)
    p.add_argument("--http-port", type=int, default=8080)
    p.add_argument("--tcp-ports", default="9000,9001")
    p.add_argument("--control-port", type=int, default=0)
    a = p.parse_args()
    keep: list[object] = []
    for host in [h for h in a.hosts.split(",") if h]:
        srv = ThreadingHTTPServer((host, a.http_port), Ok)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        keep.append(srv)
        for port in [int(x) for x in a.tcp_ports.split(",") if x]:
            keep.append(tcp_listener(host, port))
    if a.control_port:
        ctl = ThreadingHTTPServer(("127.0.0.1", a.control_port), Ok)
        threading.Thread(target=ctl.serve_forever, daemon=True).start()
        keep.append(ctl)
    print("READY", flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
