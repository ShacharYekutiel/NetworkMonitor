#!/usr/bin/env python3
"""[infra-S1] QA — make the changes a vCenter user would make, on a running vcsim (needs pyVmomi).

    vimctl.py READY_JSON ACTION NAME [TARGET] [--user U] --password-stdin

ACTION: poweroff | poweron | destroy | maint-enter | maint-exit (NAME = host) | migrate (NAME = VM, TARGET = host)
| mark-template (NAME = a powered-off VM; MarkAsTemplate, no task) | list (prints {"vms": {name: {power, host}}, "hosts": {name: maintenance}}).
Connects straight to vcsim (`vcsim_url` of the READY JSON, not the privilege shim), verifying with the
test CA. Login: --user (default netmon-test) and the run's password on stdin. Prints one JSON
line; exit 0 on success, 1 on a failed task.
"""

from __future__ import annotations

import argparse
import json
import ssl
import sys
import time
from pathlib import Path



def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ready")
    ap.add_argument("action", choices=["poweroff", "poweron", "destroy", "mark-template", "maint-enter", "maint-exit", "migrate", "list"])
    ap.add_argument("name", nargs="?")
    ap.add_argument("target", nargs="?")
    ap.add_argument("--user", default="netmon-test")
    ap.add_argument("--password-stdin", action="store_true", help="read the password (one line) from stdin")
    a = ap.parse_args()
    if not a.password_stdin:
        ap.error("--password-stdin is required")
    a.password = sys.stdin.readline().rstrip("\r\n")
    text = a.ready if a.ready.lstrip().startswith("{") else Path(a.ready).read_text(encoding="utf-8")
    ready = json.loads(text)

    from pyVim.connect import Disconnect, SmartConnect
    from pyVmomi import vim

    si = SmartConnect(
        host=ready["host"],
        port=int(ready["vcsim_port"]),
        user=a.user,
        pwd=a.password,
        sslContext=ssl.create_default_context(cafile=ready["ca_file"]),
    )
    try:
        content = si.RetrieveContent()

        def objs(t: type) -> list:
            v = content.viewManager.CreateContainerView(content.rootFolder, [t], True)
            try:
                return list(v.view)
            finally:
                v.Destroy()

        def find(t: type, name: str):  # noqa: ANN202
            return next(o for o in objs(t) if o.name == name)

        if a.action == "list":
            out = {
                "vms": {v.name: {"host": v.runtime.host.name} for v in objs(vim.VirtualMachine)},
                "hosts": {h.name: bool(h.runtime.inMaintenanceMode) for h in objs(vim.HostSystem)},
            }
            print(json.dumps(out))
            return 0
        if a.action == "mark-template":  # [1.9] owner round §4: a VM template in vCenter
            find(vim.VirtualMachine, a.name).MarkAsTemplate()
            print(json.dumps({"ok": True, "action": a.action, "name": a.name, "error": None}))
            return 0
        if a.action in ("poweroff", "poweron"):
            vm = find(vim.VirtualMachine, a.name)
            task = vm.PowerOffVM_Task() if a.action == "poweroff" else vm.PowerOnVM_Task()
        elif a.action == "destroy":
            vm = find(vim.VirtualMachine, a.name)
            if vm.runtime.powerState == "poweredOn":
                t = vm.PowerOffVM_Task()
                for _ in range(200):
                    if t.info.state in ("success", "error"):
                        break
                    time.sleep(0.05)
            task = vm.Destroy_Task()
        elif a.action == "migrate":
            vm = find(vim.VirtualMachine, a.name)
            task = vm.RelocateVM_Task(spec=vim.vm.RelocateSpec(host=find(vim.HostSystem, a.target)))
        else:
            h = find(vim.HostSystem, a.name)
            task = h.EnterMaintenanceMode_Task(timeout=0) if a.action == "maint-enter" else h.ExitMaintenanceMode_Task(timeout=0)
        for _ in range(200):
            if task.info.state in ("success", "error"):
                break
            time.sleep(0.05)
        ok = task.info.state == "success"
        print(json.dumps({"ok": ok, "action": a.action, "name": a.name, "error": None if ok else str(task.info.error)}))
        return 0 if ok else 1
    finally:
        Disconnect(si)


if __name__ == "__main__":
    sys.exit(main())
