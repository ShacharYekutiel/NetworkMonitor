#!/usr/bin/env python3
"""[infra-S1] S1-Q0 — pyVmomi smoke client for a running vcsim (needs an interpreter with pyVmomi).

    smoke.py READY_JSON [--pin | --wrong-pin] [--poweroff] [--privileges] [--user U] [--password X]

READY_JSON is the state dir's ready.json (or the JSON of the READY line). Prints one JSON object on stdout:
login / about / one WaitForUpdatesEx round (initial read, then — with --poweroff — one incremental round after a
VM power-off) / host product versions / session count / logout; with --privileges also what the privilege methods
answered. TLS: verify with the test CA by default; --pin connects with chain verification off and checks the
certificate's SHA-256 right after the handshake (PinnedContext below). Exit 0 when it ran, 3 on a connection /
login error (the error is in the JSON: {"ok": false, "error": ..., "error_type": ...}).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import ssl
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from credentials import VCSIM_TEST_ONLY_PASSWORD, VCSIM_TEST_ONLY_USERNAME  # noqa: E402


class PinnedContext(ssl.SSLContext):
    """Verification off, the leaf certificate's SHA-256 compared right after the handshake, before any request.

    pyVmomi's own ``thumbprint`` argument is NOT used: pyVmomi 9.1.2.0 checks it only as a fallback after a failed
    chain verification (SoapAdapter._Connect), and SmartConnect's first request (vimServiceVersions.xml) does not
    use it at all — with a non-verifying context the pin would never be checked."""

    pin_sha256 = ""

    def wrap_socket(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN201
        sock = super().wrap_socket(*args, **kwargs)
        der = sock.getpeercert(binary_form=True) or b""
        if hashlib.sha256(der).hexdigest() != self.pin_sha256:
            sock.close()
            raise ssl.SSLError("certificate pin mismatch")
        return sock


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ready")
    ap.add_argument("--pin", action="store_true")
    ap.add_argument("--wrong-pin", action="store_true")
    ap.add_argument("--poweroff", action="store_true")
    ap.add_argument("--privileges", action="store_true")
    ap.add_argument("--user", default=None, help="default: credentials.py (needed for login 'custom')")
    ap.add_argument("--password", default=None, help="default: credentials.py")
    a = ap.parse_args()
    text = a.ready
    if not text.lstrip().startswith("{"):
        with open(text, encoding="utf-8") as f:
            text = f.read()
    ready = json.loads(text)

    from pyVim.connect import Disconnect, SmartConnect
    from pyVmomi import vim, vmodl

    out: dict = {"ok": False}
    kw: dict = {"host": ready["host"], "port": ready["port"]}
    if a.pin or a.wrong_pin:
        ctx = PinnedContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.pin_sha256 = ("0" * 64) if a.wrong_pin else ready["cert_sha256"]
    else:
        ctx = ssl.create_default_context(cafile=ready["ca_file"])
    t0 = time.monotonic()
    try:
        si = SmartConnect(
            user=a.user if a.user is not None else VCSIM_TEST_ONLY_USERNAME,
            pwd=a.password if a.password is not None else VCSIM_TEST_ONLY_PASSWORD,
            sslContext=ctx,
            connectionPoolTimeout=-1,
            **kw,
        )
    except Exception as exc:  # noqa: BLE001 - reported to the caller
        out.update(error=str(getattr(exc, "msg", exc))[:500], error_type=type(exc).__name__)
        print(json.dumps(out))
        return 3
    out["login_ms"] = round((time.monotonic() - t0) * 1000)
    c = si.RetrieveContent()
    ab = c.about
    out["about"] = {
        "version": ab.version,
        "build": ab.build,
        "api_type": ab.apiType,
        "api_version": ab.apiVersion,
        "full_name": ab.fullName,
        "instance_uuid": ab.instanceUuid,
    }
    out["negotiated_version"] = si._stub.version  # noqa: SLF001 - which vim25 namespace pyVmomi chose

    # --- one WaitForUpdatesEx round on an own PropertyCollector (as IT.6.4)
    pcf = vmodl.query.PropertyCollector
    view = c.viewManager.CreateContainerView(
        c.rootFolder, [vim.VirtualMachine, vim.HostSystem], True
    )
    ts = pcf.TraversalSpec(name="view", path="view", skip=False, type=vim.view.ContainerView)
    spec = pcf.FilterSpec(
        objectSet=[pcf.ObjectSpec(obj=view, skip=True, selectSet=[ts])],
        propSet=[
            pcf.PropertySpec(
                type=vim.VirtualMachine, pathSet=["name", "runtime.powerState", "runtime.host"]
            ),
            pcf.PropertySpec(
                type=vim.HostSystem,
                pathSet=["name", "runtime.connectionState", "summary.config.product.version"],
            ),
        ],
    )
    pc = c.propertyCollector.CreatePropertyCollector()
    pc.CreateFilter(spec, partialUpdates=False)
    opts = pcf.WaitOptions(maxWaitSeconds=0, maxObjectUpdates=1000)
    objs: dict = {}
    upd = pc.WaitForUpdatesEx("", opts)
    rounds = 1
    while True:
        for fs in upd.filterSet if upd else []:
            for o in fs.objectSet:
                objs[o.obj._moId] = {
                    "type": type(o.obj).__name__,
                    **{ch.name: str(ch.val) for ch in o.changeSet},
                }
        if not (upd and upd.truncated):
            break
        upd = pc.WaitForUpdatesEx(upd.version, opts)
        rounds += 1
    version = upd.version if upd else ""
    out["initial"] = {
        "objects": len(objs),
        "vms": sum(1 for o in objs.values() if o["type"] == "vim.VirtualMachine"),
        "hosts": sum(1 for o in objs.values() if o["type"] == "vim.HostSystem"),
        "rounds": rounds,
        "version": version,
    }
    out["host_product_versions"] = sorted(
        {
            o.get("summary.config.product.version", "")
            for o in objs.values()
            if o["type"] == "vim.HostSystem"
        }
    )
    if a.poweroff:
        # (not vm.runtime: vcsim's generated VMs carry an empty faultToleranceState enum pyVmomi cannot parse)
        ref = next((k for k, o in objs.items() if o.get("runtime.powerState") == "poweredOn"), None)
        if ref is not None:
            vm = vim.VirtualMachine(ref, si._stub)  # noqa: SLF001
            task = vm.PowerOffVM_Task()
            for _ in range(100):
                if task.info.state in ("success", "error"):
                    break
                time.sleep(0.05)
            upd2 = pc.WaitForUpdatesEx(version, opts)
            changes = [
                {
                    "ref": o.obj._moId,
                    "kind": o.kind,
                    "changes": {ch.name: str(ch.val) for ch in o.changeSet},
                }
                for fs in (upd2.filterSet if upd2 else [])
                for o in fs.objectSet
            ]
            out["incremental"] = {"vm": vm._moId, "task_state": task.info.state, "changes": changes}
    pc.Destroy()
    view.Destroy()

    if a.privileges:
        am = c.authorizationManager
        root = c.rootFolder
        priv: dict = {}
        plist = [p.privId for p in am.privilegeList]
        priv["privilege_list"] = len(plist)
        r = c.propertyCollector.RetrievePropertiesEx(
            [
                pcf.FilterSpec(
                    objectSet=[pcf.ObjectSpec(obj=am, skip=False)],
                    propSet=[
                        pcf.PropertySpec(type=vim.AuthorizationManager, pathSet=["privilegeList"])
                    ],
                )
            ],
            pcf.RetrieveOptions(),
        )
        priv["privilege_list_via_pc"] = sum(len(p.val) for o in r.objects for p in o.propSet)
        ids = plist or ["System.Read", "VirtualMachine.Interact.PowerOff"]
        session = c.sessionManager.currentSession
        try:
            res = am.HasPrivilegeOnEntities(entity=[root], sessionId=session.key, privId=ids)
            priv["has"] = {
                "granted": sorted(p.privId for e in res for p in e.privAvailability if p.isGranted),
                "asked": len(ids),
            }
        except vmodl.MethodFault as exc:
            priv["has"] = {"fault": type(exc).__name__.rsplit(".", 1)[-1]}
        try:
            res = am.FetchUserPrivilegeOnEntities(entities=[root], userName=session.userName)
            priv["fetch"] = {"privileges": sorted(p for e in res for p in e.privileges)}
        except vmodl.MethodFault as exc:
            priv["fetch"] = {"fault": type(exc).__name__.rsplit(".", 1)[-1]}
        out["privileges"] = priv

    out["sessions_before_logout"] = len(c.sessionManager.sessionList)
    Disconnect(si)
    out["ok"] = True
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
