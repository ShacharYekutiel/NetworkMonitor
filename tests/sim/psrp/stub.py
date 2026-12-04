#!/usr/bin/env python3
"""[infra-S6] S6-Q5 — PSRP stub: Exchange's `/PowerShell` endpoint (`Microsoft.Exchange`) for the S6b client
(architecture § IT.11.6 / IT.11.15; tests/sim/psrp/README.md).

    <password> | python3 tests/sim/psrp/stub.py --password-stdin --version se \
        [--server QA-EXSE-01=127.0.0.151 --server QA-EXSE-02=127.0.0.152] [--kdc-dir DIR] \
        [--kerberos-user svc-exch] [--allow-basic] [--profile exact] [--state-dir DIR]

Prints one line ``READY {json}`` (servers, ports, CA, pin, control URL — never a password). The WS-Man shell
operations (Create / Command / Send / Receive / Signal / Delete) of the `Microsoft.Exchange` resource URI only, PSRP
on psrpcore's server side (`ServerRunspacePool` / `ServerPipeline`), Kerberos via `tests/sim/kdc` (HTTP needs
message encryption). Every WS-Man operation, every PSRP message (both directions) and every pipeline is logged;
anything off the allow-list, any script, any AddScript, more than one command, a WinRS command line, a positional
or off-schema parameter → a recorded **violation** and a PowerShell error to the client. Faults: PublicKeyRequest,
hang, drop, auth refused, broken pool, cmdlet errors, a DOCTYPE in the output, oversized output, slow answers.
RBAC profiles `exact` / `excess` / `partial` / `missing` (Get-Command). Reuses the WS-Man sim's TLS, Kerberos,
message-encryption and safe-XML helpers (`tests/sim/winrm/server.py`). SIGTERM / SIGINT stop it.
"""

from __future__ import annotations

import argparse
import base64
import collections
import copy
import hmac
import json
import os
import re
import shutil
import signal
import socket
import ssl
import sys
import tempfile
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "winrm"))
import build_clixml as bf  # noqa: E402
import org as O  # noqa: E402
import server as ws  # noqa: E402  (tests/sim/winrm/server.py: certificates, Kerberos, encryption, safe XML)

RESOURCE_URI = "http://schemas.microsoft.com/powershell/Microsoft.Exchange"
NS_SHELL = "http://schemas.microsoft.com/wbem/wsman/1/windows/shell"
NS_TRANSFER = "http://schemas.xmlsoap.org/ws/2004/09/transfer"
NS_PS = "http://schemas.microsoft.com/powershell"
A_CREATE, A_DELETE = f"{NS_TRANSFER}/Create", f"{NS_TRANSFER}/Delete"
A_COMMAND, A_SEND, A_RECEIVE, A_SIGNAL = (
    f"{NS_SHELL}/{x}" for x in ("Command", "Send", "Receive", "Signal")
)
OPS = {A_CREATE: "create", A_DELETE: "delete", A_COMMAND: "command", A_SEND: "send", A_RECEIVE: "receive",
       A_SIGNAL: "signal"}  # fmt: skip
STATE_DONE = f"{NS_SHELL}/CommandState/Done"
STATE_RUNNING = f"{NS_SHELL}/CommandState/Running"
SIGNAL_TERMINATE = f"{NS_SHELL}/signal/terminate"
SIGNAL_STOP = "powershell/signal/crtl_c"  # sic: MS-PSRP's spelling
WSMAN_TIMED_OUT = 2150858793
WSMAN_SHELL_NOT_FOUND = 2150858843
PATH_RE = re.compile(r"^/powershell/?$", re.IGNORECASE)
SERVER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")
DATABASE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
GET_COMMAND = "Get-Command"
# typed parameter schema per allow-listed cmdlet (architecture § IT.11.6): name → kind; `required`, `exclusive`
SCHEMA: dict[str, dict[str, Any]] = {
    "Get-MailboxDatabaseCopyStatus": {
        "params": {"Server": "server", "Identity": "database"},
        "exclusive": True,
    },
    "Get-MailboxDatabase": {"params": {"Status": "switch"}, "required": ("Status",)},
    "Get-DatabaseAvailabilityGroup": {"params": {"Status": "switch"}, "required": ("Status",)},
    "Get-ExchangeServer": {"params": {}},
    "Get-ServerComponentState": {"params": {"Identity": "server"}, "required": ("Identity",)},
    "Get-Queue": {"params": {"Server": "server"}},
    "Get-ExchangeCertificate": {"params": {"Server": "server"}},
    GET_COMMAND: {"params": {}},
}
PROFILES = ("exact", "excess", "partial", "missing")
FAULTS = {"public_key_request", "hang", "drop", "auth_refused", "broken_pool", "cmdlet_error", "doctype",
          "oversized", "slow"}  # fmt: skip
BASIC_USER = "qa-exch-read"
DEFAULT_KERBEROS_USERS = ("svc-exch",)


def _psrp() -> Any:
    import psrpcore
    import psrpcore.types as t

    return psrpcore, t


# ------------------------------------------------------------------------------------------------ fixtures
def _strip_ns(el: ET.Element) -> ET.Element:
    for e in el.iter():
        if isinstance(e.tag, str) and e.tag.startswith("{"):
            e.tag = e.tag.split("}", 1)[1]
    return el


def fqdn_of(name: str) -> str:
    """An organisation server's DNS name; a captured placeholder (`HOST-1`) → `host-1.example.invalid`."""
    known = {s.name.lower(): s for s in O.ORGANISATION.servers}
    return known[name.lower()].fqdn if name.lower() in known else f"{name.lower()}.example.invalid"


def load_clixml(path: Path) -> list[ET.Element]:
    """A fixture `<Objs>` file → its top-level `<Obj>` elements (namespace stripped, as PSRP messages carry them).
    Parsed by the WS-Man sim's expat parser that refuses any DOCTYPE / entity."""
    root = _strip_ns(ws.parse_request(path.read_bytes()))
    if root.tag != "Objs":
        raise ValueError(f"{path.name}: not a CLIXML <Objs> document")
    return [c for c in root if c.tag == "Obj"]


def prop(obj: ET.Element, name: str) -> ET.Element | None:
    props = obj.find("Props")
    for el in props if props is not None else ():
        if el.get("N") == name:
            return el
    return None


def text_of(el: ET.Element | None) -> str | None:
    """A property's text: a primitive's text, or an object's `<ToString>`."""
    if el is None or el.tag == "Nil":
        return None
    if el.tag == "Obj":
        ts = el.find("ToString")
        return ts.text if ts is not None else None
    return el.text or ""


def set_text(el: ET.Element, value: Any) -> None:
    if el.tag == "Obj":
        ts = el.find("ToString")
        if ts is None:
            ts = ET.SubElement(el, "ToString")
        ts.text = str(value)
    elif el.tag == "B":
        el.text = "true" if value in (True, "true", "True") else "false"
    else:
        el.text = str(value)


def server_of(cmdlet: str, obj: ET.Element) -> str | None:
    """The member server an object belongs to (the filter of `-Server` / `-Identity` / the local server)."""
    member = text_of(prop(obj, "server"))  # a captured per-member row (`--capture`)
    if member:
        return member
    if cmdlet == "Get-MailboxDatabaseCopyStatus":
        return text_of(prop(obj, "MailboxServer"))
    if cmdlet == "Get-ServerComponentState":
        fq = text_of(prop(obj, "ServerFqdn")) or ""
        return fq.split(".", 1)[0]
    if cmdlet in ("Get-Queue", "Get-ExchangeCertificate"):
        ident = text_of(prop(obj, "Identity")) or ""
        return ident.split("\\", 1)[0]
    return None


CAPTURE_FORMAT = "netmon-capture/1"


def _clixml_value(name: str | None, v: object, ref: list[int]) -> ET.Element:
    """One captured cell as the CLIXML element the client reduces back to the same value: str →
    `<S>`, int → `<I64>`, float → `<Db>`, bool → `<B>`, None → `<Nil>`, a JSON list → `<LST>`."""
    attrs = {"N": name} if name is not None else {}
    if isinstance(v, str) and v.startswith("[") and v.endswith("]"):
        try:
            items = json.loads(v)
        except ValueError:
            items = None
        if isinstance(items, list):
            ref[0] += 1
            o = ET.Element("Obj", {**attrs, "RefId": str(ref[0])})
            tn = ET.SubElement(o, "TN", {"RefId": str(ref[0])})
            ET.SubElement(tn, "T").text = "System.Collections.ArrayList"
            ET.SubElement(tn, "T").text = "System.Object"
            lst = ET.SubElement(o, "LST")
            for x in items:
                lst.append(_clixml_value(None, x, ref))
            return o
    if v is None:
        return ET.Element("Nil", attrs)
    if isinstance(v, bool):
        e = ET.Element("B", attrs)
        e.text = "true" if v else "false"
    elif isinstance(v, int):
        e = ET.Element("I64", attrs)
        e.text = str(v)
    elif isinstance(v, float):
        e = ET.Element("Db", attrs)
        e.text = repr(v)
    else:
        e = ET.Element("S", attrs)
        e.text = str(v)
    return e


def capture_objects(doc: dict[str, Any]) -> dict[str, list[ET.Element]]:
    """[infra-S6] S6-Q4 the cmdlet rows of a `netmon infra-capture` file of an `ldap` binding as
    CLIXML objects per cmdlet (a per-member query's rows keep their `server` for the filter)."""
    if doc.get("format") != CAPTURE_FORMAT or doc.get("source") != "ldap":
        raise ValueError("not a netmon-capture/1 file of an ldap binding")
    out: dict[str, list[ET.Element]] = {c: [] for c in bf.ALLOWED}
    for t in (doc.get("cmdlets") or {}).values():
        cmdlet = t.get("cmdlet")
        if cmdlet not in out:
            continue
        for row in t.get("rows") or []:
            ref = [0]
            o = ET.Element("Obj", {"RefId": "0"})
            tn = ET.SubElement(o, "TN", {"RefId": "0"})
            ET.SubElement(tn, "T").text = f"QA.Capture.{cmdlet.replace('-', '')}"
            ET.SubElement(tn, "T").text = "System.Object"
            ET.SubElement(o, "ToString").text = str(row.get("Name") or row.get("Identity") or cmdlet)
            props = ET.SubElement(o, "Props")
            for k, v in row.items():
                props.append(_clixml_value(k, v, ref))
            out[cmdlet].append(o)
    return out


# ------------------------------------------------------------------------------------------------ state
class Shell:
    def __init__(self, shell_id: str, server: str, user: str, pool: Any, max_env: int) -> None:
        self.id = shell_id
        self.server = server
        self.user = user
        self.pool = pool
        self.max_env = max_env
        self.out: dict[uuid.UUID | None, collections.deque[bytes]] = collections.defaultdict(
            collections.deque
        )
        self.pipelines: dict[uuid.UUID, dict[str, Any]] = {}
        self.route_pool_to: uuid.UUID | None = (
            None  # pool-level messages delivered on this pipeline's stream
        )
        self.key_request_armed = (
            False  # fault public_key_request (on: pipeline): sent with the next pipeline
        )
        self.created = time.time()


class State:
    def __init__(self, version: str, fixtures: Path, password: str, profile: str, kerberos_users: list[str],
                 allow_basic: bool, servers: list[tuple[str, str]],
                 capture: dict[str, Any] | None = None) -> None:  # fmt: skip
        self.version = version
        self.objects: dict[str, list[ET.Element]] = (
            capture_objects(capture) if capture is not None
            else {c: load_clixml(fixtures / version / f"{c}.xml") for c in bf.ALLOWED}
        )  # fmt: skip
        self.get_command = {
            p: load_clixml(fixtures / "get-command" / f"{p}.xml") for p in bf.PROFILES
        }
        self.password = password
        self.profile = profile
        self.kerberos_users = {u.lower() for u in kerberos_users}
        self.allow_basic = allow_basic
        self.servers = servers
        self.lock = threading.RLock()
        self.log: list[dict[str, Any]] = []
        self.violations: list[dict[str, Any]] = []
        self.seq = 0
        self.faults: list[dict[str, Any]] = []
        self.shells: dict[str, Shell] = {}
        self.stop = threading.Event()

    def record(self, **kw: Any) -> dict[str, Any]:
        with self.lock:
            self.seq += 1
            e = {"seq": self.seq, "ts": time.time(), **kw}
            self.log.append(e)
            return e

    def violation(self, kind: str, detail: str, **kw: Any) -> None:
        with self.lock:
            self.seq += 1
            v = {"seq": self.seq, "ts": time.time(), "kind": kind, "detail": detail, **kw}
            self.violations.append(v)
            self.log.append(
                {
                    "seq": self.seq,
                    "ts": v["ts"],
                    "op": "violation",
                    "kind": kind,
                    "detail": detail,
                    **kw,
                }
            )

    def take_fault(self, kind: str, server: str | None = None, op: str | None = None,
                   cmdlet: str | None = None) -> dict[str, Any] | None:  # fmt: skip
        with self.lock:
            for f in self.faults:
                if f["fault"] != kind:
                    continue
                if server and f.get("server") not in (None, server):
                    continue
                if op and f.get("op") not in (None, "any", op):
                    continue
                if cmdlet and f.get("cmdlet") not in (None, cmdlet):
                    continue
                if f.get("times") is not None:
                    if f["times"] <= 0:
                        continue
                    f["times"] -= 1
                return dict(f)
        return None


# ------------------------------------------------------------------------------------------------ PSRP
def make_pool(st: State, shell_box: list[Shell]) -> Any:
    psrpcore, _t = _psrp()

    class StubPool(psrpcore.ServerRunspacePool):  # type: ignore[misc, name-defined]
        """Logs the type of every message it queues for the client."""

        def prepare_message(self, message: Any, message_type: Any = None, pipeline_id: Any = None,
                            stream_type: Any = None) -> None:  # fmt: skip
            kw = {} if stream_type is None else {"stream_type": stream_type}
            super().prepare_message(message, message_type, pipeline_id, **kw)
            m = self._send_buffer[-1]
            sh = shell_box[0] if shell_box else None
            st.record(op="psrp_out", message_type=m.message_type.name, pipeline_id=_sid(m.pipeline_id),
                      shell_id=sh.id if sh else None, server=sh.server if sh else None)  # fmt: skip

    return StubPool(application_private_data={"ExchangeServerVersion": O.build_string(st.version)})


def _sid(u: uuid.UUID | None) -> str | None:
    return str(u).upper() if u else None


def prepare_raw(st: State, sh: Shell, message_type: Any, data: bytes, pid: uuid.UUID) -> None:
    """Queue a message whose CLIXML is our fixture text exactly (no psrpcore re-serialisation: the wire form keeps
    the live type names and the enum `<ToString>`)."""
    from psrpcore._payload import PSRPMessage, create_message

    pool = sh.pool
    b_msg = create_message(False, message_type, data, pool.runspace_pool_id, pid)
    pool._send_buffer.append(PSRPMessage(message_type, bytearray(b_msg), pool.runspace_pool_id, pid,
                                         pool._fragment_counter))  # fmt: skip
    st.record(
        op="psrp_out",
        message_type=message_type.name,
        pipeline_id=_sid(pid),
        shell_id=sh.id,
        server=sh.server,
    )


def flush(sh: Shell) -> None:
    """Move every queued PSRP payload into the per-stream outgoing queues (key: pipeline id, None = the pool)."""
    amount = max(1024, (sh.max_env - 8192) * 3 // 4)
    while True:
        payload = sh.pool.data_to_send(amount)
        if payload is None:
            return
        key = payload.pipeline_id
        if key is None and sh.route_pool_to is not None:
            key = sh.route_pool_to
        sh.out[key].append(bytes(payload.data))


def error_record(t: Any, message: str, fqid: str, reason: str, category: Any) -> Any:
    exc = t.NETException(Message=message)
    return t.ErrorRecord(Exception=exc, CategoryInfo=t.ErrorCategoryInfo(Category=category, Reason=reason),
                         FullyQualifiedErrorId=fqid)  # fmt: skip


def fail_pipeline(
    sh: Shell, pipe: Any, message: str, fqid: str, reason: str, category: str
) -> None:
    _p, t = _psrp()
    rec = error_record(t, message, fqid, reason, getattr(t.ErrorCategory, category))
    pipe._change_state(t.PSInvocationState.Failed, error=rec)


def describe(cmd: Any) -> dict[str, Any]:
    params = []
    for name, value in cmd.parameters:
        if isinstance(value, bool) or value is None:
            kind, plain = "switch", (bool(value) if value is not None else None)
        elif isinstance(value, str):  # psrpcore hands back PSString (a str subclass)
            kind, plain = "string", str(value)
        elif isinstance(value, int):
            kind, plain = "int", int(value)
        else:  # anything else (an array, a script block, a hashtable, ...) is logged by its type
            kind, plain = type(value).__name__, str(value)[:200]
        params.append({"name": name, "type": kind, "value": plain})
    return {"name": str(cmd.command_text), "is_script": bool(cmd.is_script),
            "use_local_scope": cmd.use_local_scope, "parameters": params}  # fmt: skip


def check_pipeline(commands: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """The client's contract (IT.11.6): one Command object, an allow-listed cmdlet, exactly its typed parameters."""
    out: list[tuple[str, str]] = []
    if len(commands) != 1:
        out.append(("multiple_commands", f"{len(commands)} commands in one pipeline"))
    for c in commands:
        name = c["name"]
        if c["is_script"]:
            out.append(("script", "a script (AddScript / is_script) was sent"))
            continue
        if name not in SCHEMA:
            out.append(("not_allowed", f"{name} is not on the allow-list"))
            continue
        schema = SCHEMA[name]
        seen: list[str] = []
        for p in c["parameters"]:
            pname = p["name"]
            if pname is None:
                out.append(("positional_parameter", f"{name}: a positional argument"))
                continue
            kind = schema["params"].get(pname)
            if kind is None:
                out.append(("parameter", f"{name}: parameter {pname} is not in the schema"))
                continue
            seen.append(pname)
            v = p["value"]
            if kind == "switch":
                if v not in (True, None):
                    out.append(("parameter_value", f"{name}: switch {pname} with a value"))
            elif p["type"] != "string" or not (
                SERVER_RE if kind == "server" else DATABASE_RE
            ).match(v):
                out.append(("parameter_value", f"{name}: {pname} is not a {kind} name"))
        if len(set(seen)) != len(seen):
            out.append(("parameter", f"{name}: a parameter is repeated"))
        if schema.get("exclusive") and len(seen) > 1:
            out.append(("parameter", f"{name}: at most one of {', '.join(schema['params'])}"))
        for r in schema.get("required", ()):
            if r not in seen:
                out.append(("parameter_missing", f"{name}: {r} is required by the contract"))
    return out


def select_objects(st: State, sh: Shell, cmdlet: str, params: dict[str, Any]) -> list[ET.Element]:
    if cmdlet == GET_COMMAND:
        return list(st.get_command[st.profile])
    objs = st.objects[cmdlet]
    if cmdlet == "Get-MailboxDatabaseCopyStatus":
        if "Identity" in params:
            return [
                o
                for o in objs
                if (text_of(prop(o, "DatabaseName")) or "").lower() == params["Identity"].lower()
            ]
        target = params.get("Server", sh.server)
    elif cmdlet == "Get-ServerComponentState":
        target = params["Identity"]
    elif cmdlet in ("Get-Queue", "Get-ExchangeCertificate"):
        target = params.get("Server", sh.server)
    else:
        return list(objs)
    return [o for o in objs if (server_of(cmdlet, o) or "").lower() == str(target).lower()]


def run_pipeline(st: State, sh: Shell, pid: uuid.UUID) -> None:
    psrpcore, t = _psrp()
    info = sh.pipelines[pid]
    pipe = sh.pool.pipeline_table.get(pid)
    if pipe is None:
        return
    pipe._change_state(
        t.PSInvocationState.Running, emit=False
    )  # a server sends only the final state
    commands = info["commands"]
    found = check_pipeline(commands)
    if found:
        for kind, detail in found:
            st.violation(kind, detail, server=sh.server, shell_id=sh.id, pipeline_id=_sid(pid))
        info["verdict"] = "violation"
        kinds = {k for k, _d in found}
        if "script" in kinds or "multiple_commands" in kinds:
            fail_pipeline(sh, pipe, "The syntax is not supported by this runspace. This can occur if the runspace "
                          "is in no-language mode.", "ScriptsNotAllowed", "ParseException", "ParserError")  # fmt: skip
        elif "not_allowed" in kinds:
            name = commands[0]["name"]
            fail_pipeline(sh, pipe, f"The term '{name}' is not recognized as the name of a cmdlet, function, "
                          "script file, or operable program.", "CommandNotFoundException",
                          "CommandNotFoundException", "ObjectNotFound")  # fmt: skip
        else:
            fail_pipeline(sh, pipe, "A parameter cannot be found that matches the request.",
                          "NamedParameterNotFound", "ParameterBindingException", "InvalidArgument")  # fmt: skip
        return
    cmd = commands[0]
    name = cmd["name"]
    available = bf.PROFILES.get(st.profile, ()) if st.profile != "missing" else bf.ALLOWED
    if name not in available:
        info["verdict"] = "denied"
        fail_pipeline(sh, pipe, f"The term '{name}' is not recognized as the name of a cmdlet, function, script "
                      "file, or operable program.", "CommandNotFoundException", "CommandNotFoundException",
                      "ObjectNotFound")  # fmt: skip
        return
    params = {p["name"]: p["value"] for p in cmd["parameters"]}
    objs = select_objects(st, sh, name, params)
    if st.take_fault("doctype", sh.server, cmdlet=name):
        data = b'<!DOCTYPE Obj [<!ENTITY qa "QA-LEAK-MARKER">]><Obj RefId="0"><S>&qa;</S></Obj>'
        prepare_raw(st, sh, t.PSRPMessageType.PipelineOutput, data, pid)
    for o in objs:
        prepare_raw(st, sh, t.PSRPMessageType.PipelineOutput, ET.tostring(o, encoding="utf-8"), pid)
    big = st.take_fault("oversized", sh.server, cmdlet=name)
    if big:
        pad = "x" * int(big.get("bytes", 2_000_000))
        prepare_raw(st, sh, t.PSRPMessageType.PipelineOutput, f'<Obj RefId="0"><MS><S N="Pad">{pad}</S></MS></Obj>'
                    .encode(), pid)  # fmt: skip
    err = st.take_fault("cmdlet_error", sh.server, cmdlet=name)
    if err:
        msg = err.get("message") or (f"Couldn't find database 'DB-SE-02' on server 'QA-EXSE-02' "
                                     f"({O.LEAK_MARKER} 1234567).")  # fmt: skip
        rec = error_record(
            t,
            msg,
            "QA-CmdletError",
            "ManagementObjectNotFoundException",
            t.ErrorCategory.NotSpecified,
        )
        pipe.prepare_message(rec, message_type=t.PSRPMessageType.ErrorRecord)
    info["verdict"] = "ok"
    info["objects"] = len(objs)
    pipe.complete()


def handle_event(st: State, sh: Shell, ev: Any) -> None:
    psrpcore, t = _psrp()
    mtype = ev.message_type.name
    st.record(
        op="psrp_in",
        message_type=mtype,
        pipeline_id=_sid(ev.pipeline_id),
        shell_id=sh.id,
        server=sh.server,
    )
    if isinstance(ev, psrpcore.InitRunspacePoolEvent):
        args = ev.application_arguments
        if args:
            st.record(
                op="note", shell_id=sh.id, detail="application arguments sent", count=len(args)
            )
        if st.take_fault("broken_pool", sh.server):
            rec = error_record(t, "The runspace pool is broken (QA fault).", "QA-BrokenPool", "PSRemotingTransportException",
                               t.ErrorCategory.OpenError)  # fmt: skip
            sh.pool.set_broken(rec)
            return
        f = st.take_fault("public_key_request", sh.server)
        if f and f.get("on", "pipeline") == "open":
            sh.pool.request_key()
        elif f:
            sh.key_request_armed = True
    elif isinstance(ev, psrpcore.CreatePipelineEvent):
        meta = ev.pipeline
        commands = [describe(c) for c in meta.commands]
        info = {
            "commands": commands,
            "no_input": bool(meta.no_input),
            "is_nested": bool(meta.is_nested),
        }
        sh.pipelines[ev.pipeline_id] = info
        entry = st.record(op="pipeline", shell_id=sh.id, server=sh.server, pipeline_id=_sid(ev.pipeline_id),
                          **info)  # fmt: skip
        info["entry_seq"] = entry["seq"]
        if sh.key_request_armed:
            sh.key_request_armed = False
            sh.route_pool_to = ev.pipeline_id
            sh.pool.request_key()
            flush(sh)
            sh.route_pool_to = None
        if meta.no_input:
            run_pipeline(st, sh, ev.pipeline_id)
    elif isinstance(ev, psrpcore.EndOfPipelineInputEvent):
        if ev.pipeline_id in sh.pipelines and "verdict" not in sh.pipelines[ev.pipeline_id]:
            run_pipeline(st, sh, ev.pipeline_id)
    elif isinstance(ev, psrpcore.PipelineInputEvent):
        st.violation("pipeline_input", "the client sent pipeline input", server=sh.server, shell_id=sh.id,
                     pipeline_id=_sid(ev.pipeline_id))  # fmt: skip
    elif isinstance(ev, psrpcore.PublicKeyEvent):
        st.violation("public_key_sent", "the client answered a PublicKeyRequest with a key", server=sh.server,
                     shell_id=sh.id)  # fmt: skip
    elif isinstance(ev, psrpcore.GetCommandMetadataEvent):
        st.violation("not_a_command", "a GetCommandMetadata pipeline (not a Command object)", server=sh.server,
                     shell_id=sh.id, pipeline_id=_sid(ev.pipeline_id))  # fmt: skip
        pipe = sh.pool.pipeline_table.get(ev.pipeline_id)
        if pipe is not None:
            fail_pipeline(sh, pipe, "Not supported by this endpoint (QA stub).", "QA-NotACommand",
                          "NotSupportedException", "NotImplemented")  # fmt: skip
    elif isinstance(ev, (psrpcore.SetMaxRunspacesEvent, psrpcore.SetMinRunspacesEvent,
                         psrpcore.GetAvailableRunspacesEvent, psrpcore.ResetRunspaceStateEvent)):  # fmt: skip
        resp: Any = 1 if isinstance(ev, psrpcore.GetAvailableRunspacesEvent) else True
        sh.pool.runspace_availability_response(ev.ci, resp)


def feed(st: State, sh: Shell, data: bytes, pid: uuid.UUID | None) -> str | None:
    """Feed client PSRP bytes; process every complete message. Returns an error text when PSRP failed."""
    psrpcore, t = _psrp()
    sh.pool.receive_data(psrpcore.PSRPPayload(data, psrpcore.StreamType.default, pid))
    try:
        while True:
            ev = sh.pool.next_event()
            if ev is None:
                break
            handle_event(st, sh, ev)
    except Exception as exc:  # noqa: BLE001 - a malformed PSRP stream is logged and answered with a fault
        st.record(
            op="psrp_error",
            shell_id=sh.id,
            server=sh.server,
            error=f"{type(exc).__name__}: {exc}"[:300],
        )
        return f"{type(exc).__name__}"
    flush(sh)
    return None


# ------------------------------------------------------------------------------------------------ SOAP
def soap(action: str, body: str, relates: str | None = None) -> str:
    return ws.envelope(action, body, relates)


def shell_fault(code: int, subcode: str, text: str) -> ws.Fault:
    return ws.Fault(ws.fault(subcode, text, code=code), subcode, 500)


def _hdr(header: ET.Element | None, tag: str, ns: str) -> str:
    el = header.find(f"{{{ns}}}{tag}") if header is not None else None
    return (el.text or "").strip() if el is not None else ""


def _selector(header: ET.Element | None, name: str) -> str | None:
    if header is None:
        return None
    for s in header.iter(f"{{{ws.NS_WSMAN}}}Selector"):
        if s.get("Name") == name:
            return (s.text or "").strip()
    return None


def _timeout_s(header: ET.Element | None) -> float:
    m = re.match(r"^PT([0-9.]+)S$", _hdr(header, "OperationTimeout", ws.NS_WSMAN))
    return float(m.group(1)) if m else 20.0


def _uuid(text: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(text) if text else None
    except ValueError:
        return None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Microsoft-HTTPAPI/2.0"
    timeout = 120
    st: State
    kdc: bool = False

    def setup(self) -> None:
        super().setup()
        self.listener = getattr(self.server, "listener", "https")
        self.exch = getattr(self.server, "exch_server", "")
        self.sp: Any = None
        self.user: str | None = None
        self.auth_kind = "none"

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def _send(self, code: int, body: bytes, headers: dict[str, str] | None = None,
              ctype: str = "application/soap+xml;charset=UTF-8") -> None:  # fmt: skip
        self.send_response(code)
        if body:
            self.send_header("Content-Type", ws._crlf_free(ctype))
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(ws._crlf_free(k), ws._crlf_free(v))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _drop(self) -> None:
        self.close_connection = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _base(self) -> dict[str, Any]:
        return {
            "server": self.exch,
            "listener": self.listener,
            "auth": self.auth_kind,
            "user": self.user,
        }

    def do_GET(self) -> None:
        self._refuse_method()

    def do_PUT(self) -> None:
        self._refuse_method()

    def do_DELETE(self) -> None:
        self._refuse_method()

    def _refuse_method(self) -> None:
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)
        self.st.record(
            **self._base(),
            method=self.command,
            path=urlsplit(self.path).path,
            op="refused",
            status=405,
        )
        self._send(405, b"", {"Allow": "POST"})

    # ---- auth: Kerberos only (Exchange's /PowerShell); Basic only with --allow-basic over HTTPS (tests without a KDC)
    def _deny(self, entry: dict[str, Any], why: str, user: str | None = None) -> bool:
        entry.update(op="auth", status=401, reason=why, user=user)
        self.st.record(**entry)
        self.send_response(401)
        self.send_header("Content-Length", "0")
        self.send_header("WWW-Authenticate", "Negotiate")
        self.send_header("WWW-Authenticate", "Kerberos")
        self.end_headers()
        return False

    def _authenticate(self, entry: dict[str, Any]) -> tuple[bool, dict[str, str]]:
        h = self.headers.get("Authorization") or ""
        scheme, _, token = h.partition(" ")
        s = scheme.lower()
        out: dict[str, str] = {}
        if h and self.st.take_fault("auth_refused", self.exch):
            entry["auth"] = s or "none"
            return self._deny(entry, "fault auth_refused"), out
        if s == "basic":
            entry["auth"] = "basic"
            if not self.st.allow_basic or self.listener != "https":
                return self._deny(entry, "basic refused (kerberos only)"), out
            try:
                user, _, pw = base64.b64decode(token, validate=True).decode().partition(":")
            except (ValueError, UnicodeDecodeError):
                return self._deny(entry, "bad basic header"), out
            if user.split("\\")[-1].lower() != BASIC_USER or not hmac.compare_digest(
                pw.encode(), self.st.password.encode()
            ):
                return self._deny(entry, "basic: wrong user or password", user=user), out
            self.user, self.auth_kind = user, "basic"
            return True, out
        if s in ("negotiate", "kerberos"):
            entry["auth"] = s
            try:
                in_token = base64.b64decode(token, validate=True)
            except ValueError:
                return self._deny(entry, "bad token"), out
            if self.sp is None or self.sp.complete:
                if s == "negotiate" and ws.KRB5_OID not in in_token:
                    return self._deny(entry, "ntlm refused (kerberos only)"), out
                if not self.kdc:
                    return self._deny(entry, "kerberos: the stub runs without --kdc-dir"), out
                self.sp = ws.GssKerberos()
                self.user = None
            try:
                tok = self.sp.step(in_token)
            except Exception as exc:  # noqa: BLE001 - any acceptor failure is a 401
                self.sp = None
                return self._deny(entry, f"kerberos failed: {type(exc).__name__}"), out
            if tok:
                out["WWW-Authenticate"] = f"{scheme} {base64.b64encode(tok).decode()}"
            if not self.sp.complete:
                entry.update(op="auth", status=401)
                self.st.record(**entry)
                self._send(401, b"", out)
                return False, out
            principal = str(self.sp.client_principal or "")
            if principal.split("@", 1)[0].lower() not in self.st.kerberos_users:
                return self._deny(entry, f"not an Exchange user: {principal}"), out
            self.user, self.auth_kind = principal, "kerberos"
            entry["auth"] = "kerberos"
            return True, out
        if s == "ntlm":
            entry["auth"] = "ntlm"
            return self._deny(entry, "ntlm refused (kerberos only)"), out
        if not h and self.user is not None and self.auth_kind == "kerberos":
            entry["auth"] = "kerberos"  # the connection is authenticated (HTTP.sys)
            return True, out
        return self._deny(entry, "no credentials"), out

    def do_POST(self) -> None:
        st = self.st
        u = urlsplit(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        entry: dict[str, Any] = {"server": self.exch, "listener": self.listener, "method": "POST", "path": u.path,
                                 "query": u.query or None, "auth": "none", "encrypted": False, "op": None}  # fmt: skip
        if not PATH_RE.match(u.path):
            entry.update(op="refused", status=404, reason="not the /PowerShell endpoint")
            st.record(**entry)
            self._send(404, b"")
            return
        ok, extra = self._authenticate(entry)
        if not ok:
            return
        entry["user"] = self.user
        encrypted = self.headers.get("Content-Type", "").lower().startswith("multipart/encrypted")
        entry["encrypted"] = encrypted
        if not raw:
            entry.update(op="auth", status=200)
            st.record(**entry)
            self._send(200, b"", extra)
            return
        if encrypted:
            try:
                raw = ws.unwrap_body(self.sp, raw)
            except Exception:  # noqa: BLE001
                entry.update(op="refused", status=400, reason="encrypted body not readable")
                st.record(**entry)
                self._send(400, b"", extra)
                return
        elif self.listener == "http":
            entry.update(op="refused", status=401, reason="unencrypted body over http")
            st.record(**entry)
            self._send(401, b"", extra)
            return
        try:
            root = ws.parse_request(raw)
        except ws.DtdRefused:
            entry.update(op="refused", status=500, fault="doctype_request")
            st.violation("doctype_request", "a DOCTYPE / ENTITY in a request", server=self.exch)
            st.record(**entry)
            self._reply(500, ws.fault("InvalidMessageInformationHeader", "DOCTYPE / ENTITY refused", ns="a"),
                        encrypted, extra)  # fmt: skip
            return
        except ValueError:
            entry.update(op="refused", status=500, fault="bad_xml")
            st.record(**entry)
            self._reply(
                500,
                ws.fault("SchemaValidationError", "the request is not well-formed XML"),
                encrypted,
                extra,
            )
            return
        header = root.find(f"{{{ws.NS_SOAP}}}Header")
        body = root.find(f"{{{ws.NS_SOAP}}}Body")
        action = _hdr(header, "Action", ws.NS_ADDR)
        ruri = _hdr(header, "ResourceURI", ws.NS_WSMAN)
        op = OPS.get(action, "refused")
        entry.update(op=op, action=action or None, resource_uri=ruri or None,
                     shell_id=_selector(header, "ShellId"))  # fmt: skip
        slow = st.take_fault("slow", self.exch, op)
        if slow:
            time.sleep(float(slow.get("seconds", 1.0)))
        if st.take_fault("drop", self.exch, op):
            entry.update(status=None, fault="drop")
            st.record(**entry)
            self._drop()
            return
        hang = st.take_fault("hang", self.exch, op)
        if hang:
            entry.update(status=None, fault="hang")
            st.record(**entry)
            st.stop.wait(float(hang.get("seconds", 30.0)))
            self._drop()
            return
        try:
            if op == "refused":
                st.violation(
                    "action", f"WS-Man action not supported: {action or '(none)'}", server=self.exch
                )
                raise ws.Fault(ws.fault("ActionNotSupported", "The action is not supported by the service.", ns="a"),
                               "ActionNotSupported")  # fmt: skip
            if ruri != RESOURCE_URI:
                st.violation("resource_uri", f"resource URI {ruri or '(none)'}", server=self.exch)
                raise ws.Fault(ws.fault("AccessDenied", "Access is denied."), "AccessDenied")
            status, xml = self._operation(op, header, body, entry)
            entry["fault"] = None
        except ws.Fault as f:
            status, xml = f.status, f.xml
            entry["fault"] = f.name
        entry["status"] = status
        st.record(**entry)
        self._reply(status, xml, encrypted, extra)

    def _reply(self, status: int, xml: str, encrypted: bool, extra: dict[str, str]) -> None:
        body = xml.encode("utf-8")
        if encrypted:
            self._send(status, ws.wrap_body(self.sp, body), extra,
                       ctype=f'multipart/encrypted;protocol="{ws.ENC_PROTOCOL}";boundary="{ws.BOUNDARY.decode()}"')  # fmt: skip
        else:
            self._send(status, body, extra)

    # ---- the shell operations
    def _shell(self, header: ET.Element | None) -> Shell:
        sid = (_selector(header, "ShellId") or "").upper()
        sh = self.st.shells.get(sid)
        if sh is None or sh.server != self.exch:
            raise shell_fault(WSMAN_SHELL_NOT_FOUND, "InvalidSelectors",
                              f"The request for the Windows Remote Shell with ShellId {sid} failed because the shell "
                              "was not found on the server.")  # fmt: skip
        return sh

    def _operation(self, op: str, header: ET.Element | None, body: ET.Element | None,
                   entry: dict[str, Any]) -> tuple[int, str]:  # fmt: skip
        st = self.st
        mid = _hdr(header, "MessageID", ws.NS_ADDR)
        if body is None:
            raise ws.Fault(ws.fault("SchemaValidationError", "no SOAP body"), "bad_xml")
        with st.lock:
            if op == "create":
                return 200, self._create(header, body, entry, mid)
            sh = self._shell(header)
            if op == "command":
                return 200, self._command(sh, body, entry, mid)
            if op == "send":
                return 200, self._send_op(sh, body, entry, mid)
            if op == "signal":
                return 200, self._signal(sh, body, entry, mid)
            if op == "delete":
                st.shells.pop(sh.id, None)
                entry["pipelines_open"] = len(sh.pool.pipeline_table)
                return 200, soap(f"{NS_TRANSFER}/DeleteResponse", "", mid)
        return self._receive(header, body, entry, mid)  # outside the lock: it may wait

    def _create(
        self, header: ET.Element | None, body: ET.Element, entry: dict[str, Any], mid: str
    ) -> str:
        st = self.st
        shell_el = body.find(f"{{{NS_SHELL}}}Shell")
        cx = shell_el.find(f"{{{NS_PS}}}creationXml") if shell_el is not None else None
        if shell_el is None or cx is None or not (cx.text or "").strip():
            raise ws.Fault(
                ws.fault("SchemaValidationError", "a PowerShell shell needs creationXml"),
                "bad_create",
            )
        options = {}
        if header is not None:
            for o in header.iter(f"{{{ws.NS_WSMAN}}}Option"):
                options[o.get("Name") or ""] = (o.text or "").strip()
        sid = (shell_el.get("ShellId") or str(uuid.uuid4())).upper()
        try:
            max_env = int(_hdr(header, "MaxEnvelopeSize", ws.NS_WSMAN) or 153600)
        except ValueError:
            max_env = 153600
        box: list[Shell] = []
        sh = Shell(sid, self.exch, self.user or "", make_pool(st, box), max_env)
        box.append(sh)
        st.shells[sid] = sh
        entry.update(shell_id=sid, options=options)
        err = feed(st, sh, base64.b64decode(cx.text.strip()), None)
        if err:
            st.shells.pop(sid, None)
            raise ws.Fault(ws.fault("InternalError", f"PSRP: {err}", sender=False), "psrp_error")
        host = self.headers.get("Host", "")
        scheme = "https" if self.listener == "https" else "http"
        sel = f'<w:SelectorSet><w:Selector Name="ShellId">{ws._text(sid)}</w:Selector></w:SelectorSet>'
        body_xml = (
            f'<x:ResourceCreated xmlns:x="{NS_TRANSFER}"><a:Address>{ws._text(f"{scheme}://{host}/PowerShell")}'
            f"</a:Address><a:ReferenceParameters><w:ResourceURI>{RESOURCE_URI}</w:ResourceURI>{sel}"
            f"</a:ReferenceParameters></x:ResourceCreated>"
            f'<rsp:Shell xmlns:rsp="{NS_SHELL}"><rsp:ShellId>{ws._text(sid)}</rsp:ShellId>'
            f"<rsp:ResourceUri>{RESOURCE_URI}</rsp:ResourceUri><rsp:Owner>{ws._text(self.user or '')}</rsp:Owner>"
            f"<rsp:ClientIP>{ws._text(self.client_address[0])}</rsp:ClientIP><rsp:IdleTimeOut>PT7200.000S"
            f"</rsp:IdleTimeOut><rsp:InputStreams>stdin pr</rsp:InputStreams><rsp:OutputStreams>stdout"
            f"</rsp:OutputStreams><rsp:ShellRunTime>P0DT0H0M0S</rsp:ShellRunTime><rsp:ShellInactivity>P0DT0H0M0S"
            f"</rsp:ShellInactivity></rsp:Shell>"
        )
        return soap(f"{NS_TRANSFER}/CreateResponse", body_xml, mid)

    def _command(self, sh: Shell, body: ET.Element, entry: dict[str, Any], mid: str) -> str:
        st = self.st
        psrpcore, _t = _psrp()
        cl = body.find(f"{{{NS_SHELL}}}CommandLine")
        if cl is None:
            raise ws.Fault(ws.fault("SchemaValidationError", "no CommandLine"), "bad_command")
        cid = _uuid(cl.get("CommandId")) or uuid.uuid4()
        cmd_el = cl.find(f"{{{NS_SHELL}}}Command")
        text = (cmd_el.text or "").strip() if cmd_el is not None else ""
        entry.update(command_id=_sid(cid), command_line=text or None)
        if text:
            st.violation("command_line", "a WinRS command line on the PowerShell shell", server=sh.server,
                         shell_id=sh.id, pipeline_id=_sid(cid))  # fmt: skip
        psrpcore.ServerPipeline(sh.pool, cid)
        for a in cl.findall(f"{{{NS_SHELL}}}Arguments"):
            err = feed(st, sh, base64.b64decode((a.text or "").strip()), cid)
            if err:
                raise ws.Fault(
                    ws.fault("InternalError", f"PSRP: {err}", sender=False), "psrp_error"
                )
        return soap(f"{NS_SHELL}/CommandResponse",
                    f'<rsp:CommandResponse xmlns:rsp="{NS_SHELL}"><rsp:CommandId>{_sid(cid)}</rsp:CommandId>'
                    "</rsp:CommandResponse>", mid)  # fmt: skip

    def _send_op(self, sh: Shell, body: ET.Element, entry: dict[str, Any], mid: str) -> str:
        streams = []
        for s in body.iter(f"{{{NS_SHELL}}}Stream"):
            cid = _uuid(s.get("CommandId"))
            streams.append({"name": s.get("Name"), "command_id": _sid(cid)})
            err = feed(self.st, sh, base64.b64decode((s.text or "").strip()), cid)
            if err:
                raise ws.Fault(
                    ws.fault("InternalError", f"PSRP: {err}", sender=False), "psrp_error"
                )
        entry["streams"] = streams
        return soap(f"{NS_SHELL}/SendResponse", f'<rsp:SendResponse xmlns:rsp="{NS_SHELL}"/>', mid)

    def _signal(self, sh: Shell, body: ET.Element, entry: dict[str, Any], mid: str) -> str:
        sig = body.find(f"{{{NS_SHELL}}}Signal")
        cid = _uuid(sig.get("CommandId")) if sig is not None else None
        code_el = sig.find(f"{{{NS_SHELL}}}Code") if sig is not None else None
        code = (code_el.text or "").strip() if code_el is not None else ""
        entry.update(command_id=_sid(cid), signal=code)
        pipe = sh.pool.pipeline_table.get(cid) if cid else None
        if pipe is not None:
            _psrpcore, t = _psrp()
            if code.endswith(SIGNAL_STOP) and pipe.state == t.PSInvocationState.Running:
                pipe.stop()
                flush(sh)
            elif code == SIGNAL_TERMINATE:
                sh.out.pop(cid, None)
                if pipe.state != t.PSInvocationState.Running:
                    pipe.close()
        return soap(
            f"{NS_SHELL}/SignalResponse", f'<rsp:SignalResponse xmlns:rsp="{NS_SHELL}"/>', mid
        )

    def _receive(
        self, header: ET.Element | None, body: ET.Element, entry: dict[str, Any], mid: str
    ) -> tuple[int, str]:
        st = self.st
        ds = body.find(f"{{{NS_SHELL}}}Receive/{{{NS_SHELL}}}DesiredStream")
        cid = _uuid(ds.get("CommandId")) if ds is not None else None
        entry.update(
            command_id=_sid(cid), streams=(ds.text or "").split() if ds is not None else []
        )
        deadline = time.monotonic() + min(_timeout_s(header), 120.0)
        while True:
            with st.lock:
                sh = self._shell(header)
                q = sh.out.get(cid)
                chunks: list[bytes] = []
                size = 0
                while q:
                    nxt = len(q[0]) * 4 // 3 + 200
                    if chunks and size + nxt > sh.max_env - 4096:
                        break
                    chunks.append(q.popleft())
                    size += nxt
                done = False
                if cid is not None:
                    _p, t = _psrp()
                    pipe = sh.pool.pipeline_table.get(cid)
                    finished = pipe is None or pipe.state in (t.PSInvocationState.Completed, t.PSInvocationState.Failed,
                                                              t.PSInvocationState.Stopped)  # fmt: skip
                    done = finished and not sh.out.get(cid)
                if chunks or done:
                    attr = f' CommandId="{_sid(cid)}"' if cid else ""
                    streams = "".join(f'<rsp:Stream Name="stdout"{attr}>{base64.b64encode(c).decode()}</rsp:Stream>'
                                      for c in chunks)  # fmt: skip
                    state = ""
                    if cid is not None:
                        state = (f'<rsp:CommandState CommandId="{_sid(cid)}" '
                                 f'State="{STATE_DONE if done else STATE_RUNNING}">'
                                 + ("<rsp:ExitCode>0</rsp:ExitCode>" if done else "") + "</rsp:CommandState>")  # fmt: skip
                    entry.update(chunks=len(chunks), done=done)
                    return 200, soap(f"{NS_SHELL}/ReceiveResponse",
                                     f'<rsp:ReceiveResponse xmlns:rsp="{NS_SHELL}" SequenceID="0">{streams}{state}'
                                     "</rsp:ReceiveResponse>", mid)  # fmt: skip
            if time.monotonic() >= deadline or st.stop.is_set():
                raise ws.Fault(ws.fault("TimedOut", "The WS-Management service cannot complete the operation within "
                                        "the time specified in OperationTimeout.", code=WSMAN_TIMED_OUT, sender=False),
                               "TimedOut")  # fmt: skip
            time.sleep(0.05)


# ------------------------------------------------------------------------------------------------ control API
class ControlHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    st: State

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def _out(self, code: int, doc: Any) -> None:
        body = json.dumps(doc, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._handle()

    def do_PUT(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()

    def do_DELETE(self) -> None:
        self._handle()

    def _handle(self) -> None:
        st = self.st
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            b = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            self._out(400, {"error": "body is not JSON"})
            return
        cmd = urlsplit(self.path).path.strip("/").removeprefix("__sim/")
        m = self.command
        with st.lock:
            if cmd == "health":
                self._out(200, {"ok": True, "version": st.version, "profile": st.profile})
            elif cmd == "log" and m == "GET":
                self._out(200, {"items": list(st.log)})
            elif cmd == "log" and m == "DELETE":
                st.log.clear()
                self._out(200, {"ok": True})
            elif cmd == "violations" and m == "GET":
                self._out(200, {"items": list(st.violations)})
            elif cmd == "violations" and m == "DELETE":
                st.violations.clear()
                self._out(200, {"ok": True})
            elif cmd == "faults" and m == "PUT":
                faults = b.get("faults", [])
                bad = [f for f in faults if f.get("fault") not in FAULTS]
                if bad:
                    self._out(400, {"error": f"unknown fault(s): {bad}", "known": sorted(FAULTS)})
                    return
                st.faults = [dict(f) for f in faults]
                self._out(200, {"faults": st.faults})
            elif cmd == "faults" and m == "DELETE":
                st.faults = []
                self._out(200, {"ok": True})
            elif cmd == "profile" and m == "PUT":
                if b.get("profile") not in PROFILES:
                    self._out(400, {"error": "unknown profile", "known": list(PROFILES)})
                    return
                st.profile = b["profile"]
                self._out(200, {"profile": st.profile})
            elif cmd == "shells" and m == "GET":
                self._out(200, {"items": [{"shell_id": s.id, "server": s.server, "user": s.user,
                                           "pool_state": s.pool.state.name} for s in st.shells.values()]})  # fmt: skip
            elif cmd == "objects" and m == "POST":
                self._out(*self._objects(b))
            else:
                self._out(404, {"error": f"unknown control call {m} /{cmd}"})

    def _objects(self, b: dict[str, Any]) -> tuple[int, Any]:
        """{"cmdlet", "match": {prop: text}, "set": {prop: text}} | {"cmdlet", "match", "delete": true} |
        {"cmdlet", "copy": {prop: text}, "match"} (append a changed copy of the first match). Text compares with a
        primitive's text or an object's ToString."""
        st = self.st
        objs = st.objects.get(b.get("cmdlet", ""))
        if objs is None:
            return 400, {"error": "unknown cmdlet", "known": list(st.objects)}
        hits = [
            o
            for o in objs
            if all(text_of(prop(o, k)) == v for k, v in (b.get("match") or {}).items())
        ]
        if b.get("delete"):
            for o in hits:
                objs.remove(o)
            return 200, {"matched": len(hits)}
        if "copy" in b:
            if not hits:
                return 200, {"matched": 0}
            new = copy.deepcopy(hits[0])
            objs.append(new)
            hits = [new]
            changes = b["copy"]
        else:
            changes = b.get("set") or {}
        for o in hits:
            for k, v in changes.items():
                el = prop(o, k)
                if el is None:
                    return 400, {"error": f"no property {k}"}
                set_text(el, v)
        return 200, {"matched": len(hits)}


# ------------------------------------------------------------------------------------------------ listeners
class Listener(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, addr: tuple[str, int], ctx: ssl.SSLContext | None, exch_server: str) -> None:
        super().__init__(addr, Handler)
        self.ctx = ctx
        self.listener = "https" if ctx is not None else "http"
        self.exch_server = exch_server

    def finish_request(self, request: Any, client_address: Any) -> None:
        if self.ctx is None:
            Handler(request, client_address, self)
            return
        try:
            tls = self.ctx.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return
        try:
            Handler(tls, client_address, self)
        finally:
            try:
                tls.close()
            except OSError:
                pass


def bind_all(
    servers: list[tuple[str, str]], ctx: ssl.SSLContext
) -> tuple[list[Listener], int, int]:
    """HTTPS and HTTP listeners on every server address, the same two ports on each (a credential has one port)."""
    for _ in range(30):
        made: list[Listener] = []
        try:
            https0 = Listener((servers[0][1], 0), ctx, servers[0][0])
            http0 = Listener((servers[0][1], 0), None, servers[0][0])
            made += [https0, http0]
            hp, p = https0.server_address[1], http0.server_address[1]
            for name, addr in servers[1:]:
                made.append(Listener((addr, hp), ctx, name))
                made.append(Listener((addr, p), None, name))
            return made, hp, p
        except OSError:
            for s in made:
                s.server_close()
    raise RuntimeError("could not bind the same ports on every server address")


# ------------------------------------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--version", default="se", choices=list(bf.VERSIONS))
    ap.add_argument(
        "--password-stdin", action="store_true", help="the Basic test account's password (one line)"
    )
    ap.add_argument("--server", action="append", default=[], metavar="NAME[=ADDRESS]",
                    help="an Exchange server of the organisation (org.py) and its listen address")  # fmt: skip
    ap.add_argument(
        "--kdc-dir", type=Path, default=None, help="a tests/sim/kdc dir after `setup_kdc.sh psrp`"
    )
    ap.add_argument("--kerberos-user", action="append", default=[], metavar="PRINCIPAL")
    ap.add_argument("--allow-basic", action="store_true",
                    help=f"also accept Basic ({BASIC_USER} + the run's password) over HTTPS: tests without a KDC")  # fmt: skip
    ap.add_argument("--profile", default="exact", choices=PROFILES)
    ap.add_argument("--fixtures", type=Path, default=HERE / "fixtures")
    ap.add_argument("--control-host", default="127.0.0.1")
    ap.add_argument("--state-dir", type=Path, default=None)
    ap.add_argument("--capture", type=Path, default=None,
                    help="[infra-S6] serve the cmdlet rows of a `netmon infra-capture` file of an ldap binding; "
                         "--server then takes its placeholder names (HOST-n)")  # fmt: skip
    a = ap.parse_args()
    capture = None
    if a.capture is not None:
        capture = json.loads(a.capture.read_text(encoding="utf-8"))
        try:
            capture_objects(capture)
        except ValueError as exc:
            ap.error(f"--capture: {exc}")
    if not a.password_stdin:
        ap.error("--password-stdin is required (generate a password per run and pipe it in)")
    password = sys.stdin.readline().rstrip("\r\n")
    if len(password) < 12:
        ap.error("the password from stdin must have at least 12 characters")
    known = {s.name.lower(): s.name for s in O.ORGANISATION.servers}
    servers: list[tuple[str, str]] = []
    for spec in a.server or ["QA-EXSE-01" if a.version == "se" else "QA-EX19-01"]:
        name, _, addr = spec.partition("=")
        if capture is not None and SERVER_RE.match(name):
            known.setdefault(name.lower(), name)  # a captured organisation: its placeholder names
        if name.lower() not in known:
            ap.error(
                f"--server {spec}: not a server of the organisation ({', '.join(known.values())})"
            )
        addr = addr or "127.0.0.1"
        try:
            socket.inet_pton(socket.AF_INET6 if ":" in addr else socket.AF_INET, addr)
        except OSError:
            ap.error(f"--server {spec}: the address must be a literal IP address")
        servers.append((known[name.lower()], addr))
    created = a.state_dir is None
    state = Path(a.state_dir or tempfile.mkdtemp(prefix="netmon-psrp-"))
    state.mkdir(parents=True, exist_ok=True)
    fqdns = [fqdn_of(n) for n, _ in servers]
    certs = ws.make_certs(state / "certs", [*fqdns, *{addr for _, addr in servers}])
    if a.kdc_dir is not None:
        os.environ["KRB5_CONFIG"] = str(a.kdc_dir / "krb5.conf")
        os.environ["KRB5_KTNAME"] = f"FILE:{a.kdc_dir / 'psrp.keytab'}"
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certs["cert_file"], certs["key_file"])
    st = State(a.version, a.fixtures, password, a.profile, a.kerberos_user or list(DEFAULT_KERBEROS_USERS),
               a.allow_basic, servers, capture)  # fmt: skip
    Handler.st = st
    Handler.kdc = a.kdc_dir is not None
    ControlHandler.st = st
    listeners, hp, p = bind_all(servers, ctx)
    control = ThreadingHTTPServer((a.control_host, 0), ControlHandler)
    control.daemon_threads = True
    signal.signal(signal.SIGTERM, lambda *_: st.stop.set())
    signal.signal(signal.SIGINT, lambda *_: st.stop.set())
    for s in [*listeners, control]:
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()

    def url(scheme: str, addr: str, port: int) -> str:
        return f"{scheme}://{f'[{addr}]' if ':' in addr else addr}:{port}/PowerShell/"

    ready = {
        "servers": [
            {
                "name": n,
                "fqdn": fqdn_of(n),
                "host": addr,
                "https_url": url("https", addr, hp),
                "http_url": url("http", addr, p),
            }
            for n, addr in servers
        ],  # fmt: skip
        "https_port": hp,
        "http_port": p,
        "path": "/PowerShell/",
        "resource_uri": RESOURCE_URI,
        "ca_file": certs["ca_file"],
        "cert_sha256": certs["cert_sha256"],
        "version": a.version,
        "build": O.build_string(a.version),
        "profile": a.profile,
        "kerberos": {
            "enabled": a.kdc_dir is not None,
            "spns": [f"HTTP/{f}" for f in fqdns],
            "users": sorted(st.kerberos_users),
        },  # fmt: skip
        "basic": {"enabled": a.allow_basic, "user": BASIC_USER},
        "control_url": f"http://{a.control_host}:{control.server_address[1]}/__sim/",
        "state_dir": str(state),
        "pid": os.getpid(),
    }
    print("READY " + json.dumps(ready), flush=True)
    try:
        while not st.stop.wait(0.2):
            pass
    finally:
        for s in [*listeners, control]:
            s.shutdown()
            s.server_close()
        if created:
            shutil.rmtree(state, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
