#!/usr/bin/env python3
"""[infra-S4] S4-Q0 — the multi-node failover-cluster WS-Man simulator's launcher (architecture § IT.9.8;
tests/sim/winrm/cluster/README.md).

    PW=$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')
    printf '%s\n' "$PW" | backend/.venv/bin/python tests/sim/winrm/cluster/cluster_sim.py --password-stdin \
        [--nodes 3] [--version 2022] [--node-versions 2019,2022,2022] [--base-address 127.0.0.140] [--state-dir DIR]

- writes the shared state file (``model.build``) and one test CA + server certificate for every address;
- picks one HTTPS and one HTTP port free on every address, so one `winrm` credential (port, CA, pin) serves all
  the nodes;
- starts one ``node.py`` process per node on ``<base + 1 + i>`` (``QA-CL-N1`` … on 127.0.0.141 …) and, on the
  **cluster's own address** (``<base>``, the address a cluster device would have), a **violation listener** on the
  same ports: any connection there is logged as a violation (the product never connects to the cluster name,
  IT.9.1);
- prints one ``READY {json}`` line (never a password) and serves a plain-HTTP control API on 127.0.0.1:
  ``GET health``, ``GET state``, ``POST scenario`` ``{"op": <model.SCENARIOS>, ...}``, ``GET violations`` /
  ``DELETE violations``.

SIGTERM / SIGINT stop it and every node.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import queue
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import model  # noqa: E402
import profiles  # noqa: E402

profiles.PROFILES.update(model.CLUSTER_PROFILES)
import server as base  # noqa: E402

NODE = HERE / "node.py"
START_TIMEOUT_S = 20.0


def free_ports(addresses: list[str], count: int = 2, lo: int = 20000, hi: int = 32000) -> list[int]:
    """`count` TCP ports free on every address right now (below the ephemeral range)."""
    import random

    out: list[int] = []
    for _ in range(2000):
        p = random.randrange(lo, hi)
        if p in out:
            continue
        socks = []
        try:
            for a in addresses:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                socks.append(s)
                s.bind((a, p))
        except OSError:
            continue
        finally:
            for s in socks:
                s.close()
        out.append(p)
        if len(out) == count:
            return out
    raise RuntimeError("no free ports on the cluster's addresses")


class Violations:
    """Listeners on an address the product must never connect to; every connection is one entry."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.items: list[dict[str, Any]] = []
        self.socks: list[socket.socket] = []

    def listen(self, host: str, port: int, what: str) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
        s.listen(16)
        self.socks.append(s)
        threading.Thread(target=self._accept, args=(s, host, port, what), daemon=True).start()

    def _accept(self, s: socket.socket, host: str, port: int, what: str) -> None:
        while True:
            try:
                conn, peer = s.accept()
            except OSError:
                return
            conn.settimeout(0.5)
            first = b""
            try:
                first = conn.recv(16)
            except OSError:
                pass
            with self.lock:
                self.items.append({"ts": time.time(), "address": host, "port": port, "what": what,
                                   "peer": f"{peer[0]}:{peer[1]}",
                                   "tls": first[:1] == b"\x16", "bytes": len(first)})  # fmt: skip
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        for s in self.socks:
            try:
                s.close()
            except OSError:
                pass


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--password-stdin", action="store_true")
    ap.add_argument("--nodes", type=int, default=3)
    ap.add_argument("--version", default="2022", choices=list(model.VERSIONS))
    ap.add_argument("--node-versions", default="", help="comma list, one OS version per node (rolling upgrade)")
    ap.add_argument("--base-address", default="127.0.0.140", help="the cluster's address; node i is base + 1 + i")
    ap.add_argument("--state-dir", type=Path, default=None)
    ap.add_argument("--name-prefix", default=model.PREFIX, help="cluster <prefix>-01, nodes <prefix>-N1 … (default QA-CL)")
    ap.add_argument("--full-ace", action="store_true", help="the descriptor grants qa-cl-full (cluster_full) full access")
    ap.add_argument("--capture", type=Path, default=None,
                    help="serve a `netmon infra-capture` file of a cluster binding (one node per captured node)")  # fmt: skip
    a = ap.parse_args()
    capture = None
    if a.capture is not None:
        capture = json.loads(a.capture.read_text(encoding="utf-8"))
        try:
            initial = model.from_capture(capture)
        except (ValueError, KeyError) as exc:
            ap.error(f"--capture: {exc}")
        a.nodes = len(capture["nodes"])
    if not a.password_stdin:
        ap.error("--password-stdin is required (generate a password per run and pipe it in)")
    password = sys.stdin.readline().rstrip("\r\n")
    if len(password) < 12:
        ap.error("the password from stdin must have at least 12 characters")
    versions = [v.strip() for v in a.node_versions.split(",") if v.strip()] or [a.version] * a.nodes
    if len(versions) != a.nodes or any(v not in model.VERSIONS for v in versions):
        ap.error(f"--node-versions: {a.nodes} values from {sorted(model.VERSIONS)}")
    base_ip = ipaddress.IPv4Address(a.base_address)
    if not model.PREFIX_RE.match(a.name_prefix):
        ap.error(f"--name-prefix must match {model.PREFIX_RE.pattern}")
    names = [n["name"] for n in capture["nodes"]] if capture is not None else model.node_names(a.nodes, a.name_prefix)
    if not all(model.NODE_NAME_RE.match(n) for n in names):  # each is a directory name of this run
        ap.error(f"node names must match {model.NODE_NAME_RE.pattern}")
    hosts = [str(base_ip + 1 + i) for i in range(a.nodes)]
    cluster_addr = str(base_ip)

    created = a.state_dir is None
    try:  # inside the temporary directory, plain names only (model.state_path)
        state_file = model.state_path(Path(a.state_dir or tempfile.mkdtemp(prefix="netmon-winrm-cluster-"))
                                      / model.STATE_NAME)
    except ValueError as exc:
        ap.error(f"--state-dir: {exc}")
    state_dir = state_file.parent
    state_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    suffix = model.DNS_SUFFIX if capture is None else "example.invalid"
    fqdns = [f"{n.lower()}.{suffix}" for n in names] + [f"{model.cluster_name(a.name_prefix).lower()}.{model.DNS_SUFFIX}"]
    certs = base.make_certs(state_dir / "certs", [cluster_addr, *hosts, *fqdns])
    certs_file = state_dir / "certs.json"
    certs_file.write_text(json.dumps(certs))
    model.save(state_file, initial if capture is not None else model.build(a.version, a.nodes, full_ace=a.full_ace, prefix=a.name_prefix))
    https_port, http_port = free_ports([cluster_addr, *hosts])
    viol = Violations()
    viol.listen(cluster_addr, https_port, "cluster address (https port)")
    viol.listen(cluster_addr, http_port, "cluster address (http port)")

    procs: list[subprocess.Popen[str]] = []
    errs = []
    for name, host, ver in zip(names, hosts, versions, strict=True):
        ndir = state_dir / name
        ndir.mkdir(exist_ok=True)
        err = open(ndir / "node.err", "wb")  # noqa: SIM115 - closed at exit
        errs.append(err)
        cmd = [sys.executable, str(NODE), "--password-stdin", "--state", str(state_file), "--node", name,
               "--host", host, "--https-port", str(https_port), "--http-port", str(http_port),
               "--certs", str(certs_file), "--version", a.version, "--os-version", ver, "--state-dir", str(ndir)]  # fmt: skip
        if capture is not None:
            part = ndir / "capture.json"
            part.write_text(json.dumps(next(n for n in capture["nodes"] if n["name"] == name)), encoding="utf-8")
            cmd += ["--capture-node", str(part)]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, text=True)
        assert p.stdin is not None
        p.stdin.write(password + "\n")
        p.stdin.close()
        procs.append(p)

    def stop_all() -> None:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
        viol.close()
        for e in errs:
            e.close()

    lines: queue.Queue[tuple[int, str | None]] = queue.Queue()

    def reader(i: int, p: subprocess.Popen[str]) -> None:
        assert p.stdout is not None
        for line in p.stdout:
            lines.put((i, line))
        lines.put((i, None))

    for i, p in enumerate(procs):
        threading.Thread(target=reader, args=(i, p), daemon=True).start()
    ready: dict[int, dict[str, Any]] = {}
    deadline = time.monotonic() + START_TIMEOUT_S
    while len(ready) < len(procs):
        try:
            i, line = lines.get(timeout=max(0.05, deadline - time.monotonic()))
        except queue.Empty:
            i, line = -1, None
        if line and line.startswith("READY "):
            ready[i] = json.loads(line[6:])
            continue
        if line is None or time.monotonic() > deadline:
            stop_all()
            tails = [(state_dir / n / "node.err").read_text(errors="replace")[-1500:] for n in names]
            print("node failed to start:\n" + "\n---\n".join(tails), file=sys.stderr, flush=True)
            if created:
                shutil.rmtree(state_dir, ignore_errors=True)
            return 1

    class Control(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: object) -> None:
            pass

        def _send(self, code: int, doc: Any) -> None:
            body = json.dumps(doc).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _route(self) -> None:
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n)) if n else {}
            except json.JSONDecodeError:
                self._send(400, {"error": "body is not JSON"})
                return
            cmd = self.path.split("?", 1)[0].strip("/")
            if cmd == "health":
                self._send(200, {"ok": True, "nodes": [p.poll() is None for p in procs]})
            elif cmd == "state" and self.command == "GET":
                self._send(200, model.load(state_file))
            elif cmd == "scenario" and self.command == "POST":
                kw = dict(body)
                op = kw.pop("op", "")
                try:
                    self._send(200, {"ok": True, "result": model.run(state_file, op, **kw)})
                except (KeyError, ValueError, TypeError) as exc:
                    self._send(400, {"error": f"{type(exc).__name__}: {exc}"})
            elif cmd == "violations" and self.command == "GET":
                with viol.lock:
                    self._send(200, {"items": list(viol.items)})
            elif cmd == "violations" and self.command == "DELETE":
                with viol.lock:
                    viol.items.clear()
                self._send(200, {"ok": True})
            else:
                self._send(404, {"error": f"unknown control call {self.command} {self.path}"})

        do_GET = do_POST = do_DELETE = _route

    control = ThreadingHTTPServer(("127.0.0.1", 0), Control)
    control.daemon_threads = True
    threading.Thread(target=control.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    nodes = []
    for i, (name, host) in enumerate(zip(names, hosts, strict=True)):
        r = ready[i]
        nodes.append({
            "name": name, "fqdn": f"{name.lower()}.{suffix}", "host": host,
            "https_url": f"https://{host}:{https_port}/wsman", "http_url": f"http://{host}:{http_port}/wsman",
            "https_port": https_port, "http_port": http_port, "os_version": r["os_version"],
            "control_url": f"https://127.0.0.1:{r['control_port']}/__sim/", "pid": r["pid"],
            "state_dir": str(state_dir / name),
        })  # fmt: skip
    info = {
        "cluster": model.load(state_file)["cluster"], "fqdn": f"{model.load(state_file)['cluster']}.{model.DNS_SUFFIX}",
        "address": cluster_addr, "version": "capture" if capture is not None else a.version, "https_port": https_port, "http_port": http_port, "server_name": base.SERVER_NAME,
        "ca_file": certs["ca_file"], "cert_sha256": certs["cert_sha256"], "client_certs": certs["clients"],
        "profiles": base.PROFILES, "domain": base.DOMAIN, "login": "per_run", "synthetic": capture is None,
        "nodes": nodes, "control_url": f"http://127.0.0.1:{control.server_address[1]}/",
        "state_file": str(state_file), "state_dir": str(state_dir), "pid": os.getpid(),
        "start_s": round(time.monotonic() - t0, 3),
    }  # fmt: skip
    print("READY " + json.dumps(info), flush=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    try:
        while not stop.wait(0.2):
            pass
    finally:
        control.shutdown()
        control.server_close()
        stop_all()
        if created:
            shutil.rmtree(state_dir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
