#!/usr/bin/env python3
"""[infra-S4] S4-Q0 — one failover-cluster node of the multi-node WS-Man simulator (architecture § IT.9.8;
tests/sim/winrm/cluster/README.md). Started by ``server.py`` (the launcher), one process per node:

    <password> | python3 tests/sim/winrm/cluster/node.py --password-stdin --state FILE --node QA-CL-N1 \
        --host 127.0.0.141 --https-port P --http-port Q --certs DIR --version 2022 [--os-version 2022] \
        [--state-dir DIR]

It is the S3 simulator (``tests/sim/winrm/server.py``: auth, operations, faults, request log, control API) with:

- ``root/MSCluster`` answered from the shared state file (``model.py``), re-read on every request, the cluster's
  security descriptor rendered as a byte array under the version's property name;
- ``root/cimv2`` of the node's own OS version, renamed to the node (``CSName``, ``ComputerName``), plus ``ClusSvc``
  (its state from the shared file), ``Win32_UserAccount`` (the profiles' accounts with their SIDs) and the node's
  own FailoverClustering records appended to its System log;
- the cluster profiles (``cluster_read`` / ``cluster_none`` / ``cluster_full``): ``cluster_none`` gets WMI
  ``0x80041003`` on ``root/MSCluster`` only; with ``readable_by: full`` an account without a full ACE gets
  ``0x80041003`` when it selects the descriptor property;
- node down (the shared file's ``nodes.<name>.down``): the WS-Man listeners are closed (connections refused) and
  reopened on the same ports when the node comes back; the control API is on its own listener
  (``127.0.0.1``, HTTPS, the same test CA) so it stays reachable;
- an evicted node answers ``root/MSCluster`` with "invalid namespace" (``0x8004100E``).

The certificates are the launcher's (one CA and one server certificate for every node address), so one pin and
one CA serve the whole cluster.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import signal
import socket
import ssl
import sys
import threading
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import model  # noqa: E402
import profiles  # noqa: E402

# the cluster accounts join the S3 profiles before server.py reads them (one dict object, shared by name)
profiles.PROFILES.update(model.CLUSTER_PROFILES)
import server as base  # noqa: E402
import wqlsim  # noqa: E402

WMI_INVALID_NAMESPACE = 0x8004100E


class ClusterClasses(dict):
    """`State.classes`: the node's static `root/cimv2` (changed by the S3 control API as before); `get()` — what the
    enumeration reads — merges in the shared model and the node's own cluster records."""

    def __init__(self, static: dict[str, Any], node: "NodeState") -> None:
        super().__init__(static)
        self.node = node

    def get(self, ns: str, default: Any = None) -> Any:  # type: ignore[override]
        st = self.node.shared()
        if ns.lower() == model.NAMESPACE.lower():
            return model.mscluster_classes(st)
        table = super().get(ns, default)
        if ns != "root/cimv2" or table is None:
            return table
        me = self.node.me(st)
        table = dict(table)
        if "Win32_NTLogEvent" in table:
            ev = copy.deepcopy(table["Win32_NTLogEvent"])
            ev["instances"] = ev["instances"] + [{p: r.get(p) for p in ev["properties"]} for r in me.get("events", [])]
            table["Win32_NTLogEvent"] = ev
        if "Win32_Service" in table:
            svc = copy.deepcopy(table["Win32_Service"])
            if st.get("clussvc_hidden") and not getattr(REQUEST, "admin", False):
                # the service's own descriptor hides it: no fault, the row is simply not there
                svc["instances"] = [r for r in svc["instances"] if str(r.get("Name")).lower() != "clussvc"]
            for r in svc["instances"]:
                if str(r.get("Name")).lower() == "clussvc":
                    r["State"] = me.get("clussvc", "Running")
                    if "ProcessId" in r:
                        r["ProcessId"] = 2210 if r["State"] == "Running" else 0
            table["Win32_Service"] = svc
        return table


class NodeState(base.State):
    def __init__(self, args: argparse.Namespace, password: str) -> None:
        capture = None
        if args.capture_node is not None:  # one node of a cluster capture (S4-Q4): its own answers
            nd = json.loads(Path(args.capture_node).read_text(encoding="utf-8"))
            capture = {"about": nd.get("about") or {}, "classes": copy.deepcopy(nd["classes"]),
                       "registry": nd.get("registry") or {}}  # fmt: skip
            capture["classes"].pop(model.NAMESPACE, None)  # root/MSCluster: the shared model
            capture["classes"].setdefault("root/cimv2", {})
        super().__init__(args.os_version, args.fixtures, password, dict(base.DEFAULT_KERBEROS), capture)
        self.node = args.node
        self.state_file = model.state_path(args.state)  # inside the temporary directory, named cluster.json
        self.classes = ClusterClasses(self._node_cimv2(self.classes), self)

    def shared(self) -> dict[str, Any]:
        return model.load(self.state_file)

    def me(self, st: dict[str, Any]) -> dict[str, Any]:
        return next((v for k, v in st["nodes"].items() if k.lower() == self.node.lower()), {})

    def _node_cimv2(self, classes: dict[str, Any]) -> dict[str, Any]:
        cim = classes["root/cimv2"]
        if self.version != "capture":  # a capture: the node's answers as they are (+ the accounts below)
            for r in cim["Win32_OperatingSystem"]["instances"]:
                r["CSName"] = self.node
            for r in cim["Win32_NTLogEvent"]["instances"]:
                r["ComputerName"] = self.node
            svc = cim["Win32_Service"]
            row = {p: None for p in svc["properties"]}
            row.update(Name="ClusSvc", DisplayName="Cluster Service", State="Running", StartMode="Auto",
                       DelayedAutoStart=False, ProcessId=2210, StartName="LocalSystem")  # fmt: skip
            svc["instances"].append({p: row.get(p) for p in svc["properties"]})
        users = [{"Domain": base.DOMAIN, "Name": acct, "SID": model.account_sid(acct), "LocalAccount": False,
                  "Caption": f"{base.DOMAIN}\\{acct}", "Disabled": False}
                 for acct in base.PROFILES.values()]  # fmt: skip
        users.append({"Domain": self.node, "Name": "Administrator", "SID": f"S-1-5-21-9-9-{len(self.node)}-500",
                      "LocalAccount": True, "Caption": f"{self.node}\\Administrator", "Disabled": False})  # fmt: skip
        if "Win32_UserAccount" in cim:
            return classes
        cim["Win32_UserAccount"] = {"properties": ["Domain", "Name", "SID", "LocalAccount", "Caption", "Disabled"],
                                    "instances": users}  # fmt: skip
        return classes


_enumerate = base._enumerate
REQUEST = threading.local()  # the enumerating account: administrator or not (ClusSvc's own descriptor)

# WS-Man's code for "The WMI provider returned an 'access denied' error" (ERROR_WSMAN_WMI_PROVIDER_ACCESS_DENIED;
# the value is from memory, **unverified**) with the provider's own HRESULT E_ACCESSDENIED (0x80070005, what the
# owner's Get-CimInstance printed for MSCluster_Cluster): the real cluster's answer to a read-only account
WSMAN_WMI_PROVIDER_ACCESS_DENIED = 0x80338105
E_ACCESSDENIED = 0x80070005
PROVIDER_DENIED_TEXT = ("The WS-Management service cannot process the request. The WMI provider returned an "
                        "'access denied' error.")  # fmt: skip


def provider_access_denied() -> base.Fault:
    xml = base.fault("InternalError", PROVIDER_DENIED_TEXT, code=WSMAN_WMI_PROVIDER_ACCESS_DENIED,
                     wmi=E_ACCESSDENIED, sender=False)  # fmt: skip
    return base.Fault(xml, f"wmi:0x{E_ACCESSDENIED:08X}")


def cluster_enumerate(st: NodeState, body: Any, ruri: str, mid: str, profile: str, entry: dict[str, Any],
                      max_env: int) -> str:  # fmt: skip
    """The S3 enumeration, with the cluster profiles and the evicted node in front of it."""
    ns, _ = base._ns_of(ruri)
    REQUEST.admin = profile == "domain_admin"
    if ns.lower() == model.NAMESPACE.lower() and profile != "no_wmi_acl" and profile != "no_rmu":
        shared = st.shared()
        if st.me(shared).get("evicted"):
            raise base.wmi_fault(WMI_INVALID_NAMESPACE, "Invalid namespace")
        if profile == "cluster_none":
            raise base.wmi_fault(base.WMI_ACCESS_DENIED, "Access denied")
        restricted = shared.get("class_access") or {}
        if restricted:
            en = body.find(f"{{{base.NS_ENUM}}}Enumerate")
            flt = en.find(f"{{{base.NS_WSMAN}}}Filter") if en is not None else None
            try:
                cq = wqlsim.parse((flt.text or "").strip()) if flt is not None else None
            except wqlsim.WqlSyntax:
                cq = None
            cls = next((c for c in restricted if cq is not None and c.lower() == cq.cls.lower()), None)
            if cls is not None and not model.has_full_access(shared, base.PROFILES.get(profile),
                                                              admin=profile == "domain_admin"):  # fmt: skip
                entry["class"] = cq.cls  # type: ignore[union-attr]
                raise provider_access_denied()
        prop = shared["sd"]["property"]
        if prop and shared["sd"].get("readable_by") in ("full", "none"):
            en = body.find(f"{{{base.NS_ENUM}}}Enumerate")
            flt = en.find(f"{{{base.NS_WSMAN}}}Filter") if en is not None else None
            try:
                q = wqlsim.parse((flt.text or "").strip()) if flt is not None else None
            except wqlsim.WqlSyntax:
                q = None
            asks = q is not None and (q.properties is None or prop.lower() in {p.lower() for p in q.properties})
            account = base.PROFILES.get(profile)
            if asks and (shared["sd"]["readable_by"] == "none" or account is None or account not in model.RIDS
                         or not model.full_access(shared, model.account_sid(account))):  # fmt: skip
                entry["class"] = q.cls if q is not None else None
                raise base.wmi_fault(base.WMI_ACCESS_DENIED, "Access denied")
    return _enumerate(st, body, ruri, mid, profile, entry, max_env)


base._enumerate = cluster_enumerate


class NodeServer(base.TLSServer):
    """The S3 listener, keeping its open connections so a node going down also drops them (a
    stopped server keeps no keep-alive connection: the client sees resets, then refusals)."""

    def __init__(self, addr: tuple[str, int], ctx: ssl.SSLContext | None) -> None:
        super().__init__(addr, ctx)
        self.conns: set[Any] = set()
        self.conns_lock = threading.Lock()

    def finish_request(self, request: Any, client_address: Any) -> None:
        conn = request
        if self.ctx is not None:
            try:
                conn = self.ctx.wrap_socket(request, server_side=True)
            except (ssl.SSLError, OSError):
                return
        with self.conns_lock:
            self.conns.add(conn)
        try:
            base.Handler(conn, client_address, self)
        finally:
            with self.conns_lock:
                self.conns.discard(conn)
            if conn is not request:
                try:
                    conn.close()
                except OSError:
                    pass

    def drop_connections(self) -> None:
        with self.conns_lock:
            conns = list(self.conns)
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Listeners:
    """The node's two WS-Man listeners; closed while the node is down, reopened on the same ports."""

    def __init__(self, host: str, https_port: int, http_port: int, ctx: ssl.SSLContext) -> None:
        self.host, self.ports, self.ctx = host, (https_port, http_port), ctx
        self.servers: list[NodeServer] = []

    @property
    def up(self) -> bool:
        return bool(self.servers)

    def open(self) -> None:
        if self.servers:
            return
        servers = [NodeServer((self.host, self.ports[0]), self.ctx), NodeServer((self.host, self.ports[1]), None)]
        for s in servers:
            threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.servers = servers

    def close(self) -> None:
        for s in self.servers:
            s.shutdown()
            s.server_close()
            s.drop_connections()
        self.servers = []


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--password-stdin", action="store_true")
    ap.add_argument("--state", required=True, help="the shared cluster state file (model.py)")
    ap.add_argument("--node", required=True)
    ap.add_argument("--host", required=True)
    ap.add_argument("--https-port", type=int, required=True)
    ap.add_argument("--http-port", type=int, required=True)
    ap.add_argument("--certs", type=Path, required=True, help="the launcher's certs.json")
    ap.add_argument("--version", default="2022", choices=list(model.VERSIONS), help="the cluster's version")
    ap.add_argument("--os-version", default=None, choices=list(model.VERSIONS), help="this node's OS (rolling upgrade)")
    ap.add_argument("--fixtures", type=Path, default=HERE.parent / "fixtures")
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--capture-node", type=Path, default=None, help="this node's part of a cluster capture")
    a = ap.parse_args()
    a.os_version = "capture" if a.capture_node is not None else (a.os_version or a.version)
    if not a.password_stdin:
        ap.error("--password-stdin is required")
    password = sys.stdin.readline().rstrip("\r\n")
    if len(password) < 12:
        ap.error("the password from stdin must have at least 12 characters")
    certs = json.loads(a.certs.read_text())
    a.state_dir.mkdir(parents=True, exist_ok=True)
    from spnego._ntlm_raw.crypto import ntowfv1

    nt = ntowfv1(password).hex().upper()
    store = a.state_dir / "ntlm.users"
    fd = os.open(store, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        for user in base.PROFILES.values():
            for name in (user, f"{base.DOMAIN}\\{user}"):
                f.write(f"{name}:1000:{'0' * 32}:{nt}:[U]:LCT-00000000\n")
    os.environ["NTLM_USER_FILE"] = str(store)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certs["cert_file"], certs["key_file"])
    ctx.load_verify_locations(certs["ca_file"])
    ctx.verify_mode = ssl.CERT_OPTIONAL
    st = NodeState(a, password)
    base.Handler.st = st
    base.Handler.kdc = False
    control = base.TLSServer(("127.0.0.1", 0), ctx)  # the control API only (never a node address)
    threading.Thread(target=control.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    wsman = Listeners(a.host, a.https_port, a.http_port, ctx)
    if not st.me(st.shared()).get("down"):
        wsman.open()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    parent = os.getppid()
    print("READY " + json.dumps({"node": a.node, "host": a.host, "control_port": control.server_address[1],
                                 "os_version": a.os_version, "pid": os.getpid(), "up": wsman.up}), flush=True)  # fmt: skip
    seq = -1
    try:
        while not stop.wait(0.05):
            if os.getppid() != parent:  # the launcher is gone
                break
            try:
                shared = st.shared()
            except (OSError, ValueError):
                continue  # mid-replace on an odd filesystem: next tick
            if shared.get("seq") == seq:
                continue
            seq = shared.get("seq")
            down = bool(st.me(shared).get("down"))
            if down and wsman.up:
                wsman.close()
            elif not down and not wsman.up:
                wsman.open()
    finally:
        wsman.close()
        control.shutdown()
        control.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
