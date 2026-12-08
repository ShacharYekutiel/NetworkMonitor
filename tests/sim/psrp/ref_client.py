#!/usr/bin/env python3
"""[infra-S6] S6-Q5 — a small reference PSRP client for the stub's own tests (tests/sim/psrp/README.md). Not the
product's client (`backend/netmon/infra/psrp/`): it exists so the stub can be tested on its own, including the
things the product must **never** do (scripts, AddScript, a second command, answering a PublicKeyRequest).

    <password> | KRB5_CONFIG=DIR/krb5.conf python3 tests/sim/psrp/ref_client.py --url https://127.0.0.1:P/PowerShell/ \
        --auth kerberos --user svc-exch --spn-host qa-exse-01.example.test --ca-file CA --plan '[...]'

Plan: a JSON list of pipelines `{"commands": [{"name", "params": [[name, value]], "script": false}],
"input": false}`. Output: one JSON line `{"opened", "pool_state", "pipelines": [{"state", "objects", "errors",
"error"}], "key_request", "error"}`. Synchronous: http.client on one keep-alive connection (Kerberos authenticates
the connection, as HTTP.sys), MS-WSMV encryption on HTTP, psrpcore's client side. `on_key_request`: `refuse`
(stop, as the product must) or `answer` (send a key: only to test the stub's violation).
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import re
import ssl
import struct
import sys
import uuid
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "winrm"))
import server as ws  # noqa: E402  (safe XML parser)

RESOURCE_URI = "http://schemas.microsoft.com/powershell/Microsoft.Exchange"
NS_SHELL = "http://schemas.microsoft.com/wbem/wsman/1/windows/shell"
NS_TRANSFER = "http://schemas.xmlsoap.org/ws/2004/09/transfer"
NS_PS = "http://schemas.microsoft.com/powershell"
BOUNDARY = b"Encrypted Boundary"
ENC = "application/HTTP-SPNEGO-session-encrypted"
MAX_ENV = 153600
FRAGMENT = 32768


class Refused(Exception):
    pass


class Conn:
    def __init__(self, url: str, auth: str, user: str, password: str, spn_host: str = "", ca_file: str = "",
                 timeout: float = 30.0) -> None:  # fmt: skip
        m = re.match(r"^(https?)://([^/:]+|\[[^\]]+\]):(\d+)(/.*)$", url)
        if not m:
            raise ValueError("bad url")
        self.scheme, host, port, self.path = (
            m.group(1),
            m.group(2).strip("[]"),
            int(m.group(3)),
            m.group(4),
        )
        if self.scheme == "https":
            ctx = ssl.create_default_context(cafile=ca_file or None)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.check_hostname = (
                False  # the tests connect by address; the CA still verifies the chain
            )
            self.conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                host, port, context=ctx, timeout=timeout
            )
        else:
            self.conn = http.client.HTTPConnection(host, port, timeout=timeout)
        self.auth, self.user, self.password, self.spn_host = auth, user, password, spn_host
        self.ctx: Any = None
        self.encrypt = auth == "kerberos" and self.scheme == "http"

    def authenticate(self) -> int:
        if self.auth != "kerberos":
            return 200
        import gssapi
        from gssapi.raw import acquire_cred_with_password

        name = gssapi.Name(self.user, gssapi.NameType.user)
        try:
            creds = acquire_cred_with_password(name, self.password.encode(), usage="initiate").creds
        except gssapi.exceptions.GSSError as exc:
            raise Refused(f"no Kerberos ticket: {type(exc).__name__}") from None
        spn = gssapi.Name(f"HTTP@{self.spn_host}", gssapi.NameType.hostbased_service)
        f = gssapi.RequirementFlag
        self.ctx = gssapi.SecurityContext(name=spn, creds=creds, usage="initiate",
                                          flags=f.mutual_authentication | f.integrity | f.confidentiality)  # fmt: skip
        tok = self.ctx.step()
        self.conn.request("POST", self.path, body=b"", headers={
            "Authorization": "Kerberos " + base64.b64encode(tok).decode(), "Content-Length": "0"})  # fmt: skip
        r = self.conn.getresponse()
        r.read()
        hdr = r.getheader("WWW-Authenticate") or ""
        if hdr.startswith("Kerberos "):
            self.ctx.step(base64.b64decode(hdr.split(" ", 1)[1]))
        if r.status != 200 or not self.ctx.complete:
            raise Refused(f"auth {r.status}")
        return r.status

    def post(self, xml: str) -> tuple[int, bytes]:
        body = xml.encode()
        headers = {"Content-Type": "application/soap+xml;charset=UTF-8"}
        if self.auth == "basic":
            headers["Authorization"] = (
                "Basic " + base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
            )
        if self.encrypt:
            from gssapi.raw import IOV, IOVBufferType, wrap_iov

            iov = IOV(IOVBufferType.header, body, IOVBufferType.padding, std_layout=False)
            wrap_iov(self.ctx, iov, confidential=True)
            header, data = iov[0].value or b"", (iov[1].value or b"") + (iov[2].value or b"")
            body = (b"--" + BOUNDARY + b"\r\n\tContent-Type: " + ENC.encode() + b"\r\n\tOriginalContent: "
                    b"type=application/soap+xml;charset=UTF-8;Length=" + str(len(xml.encode())).encode() + b"\r\n--"
                    + BOUNDARY + b"\r\n\tContent-Type: application/octet-stream\r\n" + struct.pack("<I", len(header))
                    + header + data + b"--" + BOUNDARY + b"--\r\n")  # fmt: skip
            headers["Content-Type"] = (
                f'multipart/encrypted;protocol="{ENC}";boundary="{BOUNDARY.decode()}"'
            )
        self.conn.request("POST", self.path, body=body, headers=headers)
        r = self.conn.getresponse()
        data = r.read()
        if (
            self.encrypt
            and data
            and (r.getheader("Content-Type") or "").startswith("multipart/encrypted")
        ):
            from gssapi.raw import IOV, IOVBufferType, unwrap_iov

            payload = data.split(b"application/octet-stream\r\n", 1)[1].split(
                b"--" + BOUNDARY + b"--", 1
            )[0]
            n = struct.unpack("<I", payload[:4])[0]
            length = int(re.search(rb"Length=(\d+)", data).group(1))  # type: ignore[union-attr]
            iov = IOV((IOVBufferType.header, False, payload[4:4 + n]), payload[4 + n:], IOVBufferType.data,
                      std_layout=False)  # fmt: skip
            unwrap_iov(self.ctx, iov)
            data = (iov[1].value or b"")[:length]
        return r.status, data


def envelope(
    action: str, body: str, shell_id: str | None = None, timeout_s: float = 5.0, options: str = ""
) -> str:
    sel = (
        f'<w:SelectorSet><w:Selector Name="ShellId">{shell_id}</w:Selector></w:SelectorSet>'
        if shell_id
        else ""
    )
    return (
        f'<s:Envelope xmlns:s="{ws.NS_SOAP}" xmlns:a="{ws.NS_ADDR}" xmlns:w="{ws.NS_WSMAN}" xmlns:rsp="{NS_SHELL}">'
        f'<s:Header><a:To>http://localhost/PowerShell</a:To><w:ResourceURI s:mustUnderstand="true">{RESOURCE_URI}'
        f'</w:ResourceURI><a:ReplyTo><a:Address s:mustUnderstand="true">{ws.NS_ADDR}/role/anonymous</a:Address>'
        f'</a:ReplyTo><a:Action s:mustUnderstand="true">{action}</a:Action><w:MaxEnvelopeSize s:mustUnderstand='
        f'"true">{MAX_ENV}</w:MaxEnvelopeSize><a:MessageID>uuid:{uuid.uuid4()}</a:MessageID>'
        f"<w:OperationTimeout>PT{timeout_s:.3f}S</w:OperationTimeout>{sel}{options}</s:Header><s:Body>{body}</s:Body>"
        "</s:Envelope>"
    )


class ShellClient:
    def __init__(self, conn: Conn, receive_timeout_s: float = 5.0) -> None:
        self.c = conn
        self.shell_id: str | None = None
        self.rt = receive_timeout_s

    def _call(self, action: str, body: str, options: str = "", timeout_s: float = 5.0) -> Any:
        status, data = self.c.post(envelope(action, body, self.shell_id, timeout_s, options))
        root = ws.parse_request(data) if data else None
        if status != 200:
            sub = (
                root.find(f".//{{{ws.NS_SOAP}}}Subcode/{{{ws.NS_SOAP}}}Value")
                if root is not None
                else None
            )
            raise Refused(f"{status} {(sub.text or '') if sub is not None else ''}".strip())
        return root

    def create(self, shell_id: str, creation: bytes) -> None:
        opts = '<w:OptionSet><w:Option Name="protocolversion" MustComply="true">2.3</w:Option></w:OptionSet>'
        body = (f'<rsp:Shell ShellId="{shell_id}"><rsp:InputStreams>stdin pr</rsp:InputStreams><rsp:OutputStreams>'
                f'stdout</rsp:OutputStreams><creationXml xmlns="{NS_PS}">{base64.b64encode(creation).decode()}'
                "</creationXml></rsp:Shell>")  # fmt: skip
        root = self._call(f"{NS_TRANSFER}/Create", body, opts)
        sid = root.find(f".//{{{NS_SHELL}}}ShellId")
        self.shell_id = (sid.text or "").strip() if sid is not None else shell_id

    def command(self, cid: uuid.UUID, args: bytes, command_line: str = "") -> None:
        body = (f'<rsp:CommandLine CommandId="{str(cid).upper()}"><rsp:Command>{command_line}</rsp:Command>'
                f"<rsp:Arguments>{base64.b64encode(args).decode()}</rsp:Arguments></rsp:CommandLine>")  # fmt: skip
        self._call(f"{NS_SHELL}/Command", body)

    def send(self, data: bytes, cid: uuid.UUID | None) -> None:
        attr = f' CommandId="{str(cid).upper()}"' if cid else ""
        self._call(f"{NS_SHELL}/Send", f'<rsp:Send><rsp:Stream Name="stdin"{attr}>{base64.b64encode(data).decode()}'
                   "</rsp:Stream></rsp:Send>")  # fmt: skip

    def receive(self, cid: uuid.UUID | None) -> tuple[list[bytes], bool]:
        attr = f' CommandId="{str(cid).upper()}"' if cid else ""
        root = self._call(f"{NS_SHELL}/Receive", f'<rsp:Receive><rsp:DesiredStream{attr}>stdout</rsp:DesiredStream>'
                          "</rsp:Receive>", timeout_s=self.rt)  # fmt: skip
        chunks = [
            base64.b64decode((s.text or "").strip()) for s in root.iter(f"{{{NS_SHELL}}}Stream")
        ]
        done = any(
            (s.get("State") or "").endswith("/Done")
            for s in root.iter(f"{{{NS_SHELL}}}CommandState")
        )
        return chunks, done

    def signal(self, cid: uuid.UUID, code: str) -> None:
        self._call(f"{NS_SHELL}/Signal", f'<rsp:Signal CommandId="{str(cid).upper()}"><rsp:Code>{code}</rsp:Code>'
                   "</rsp:Signal>")  # fmt: skip

    def delete(self) -> None:
        self._call(f"{NS_TRANSFER}/Delete", "")


def plain(v: Any) -> Any:
    import datetime

    import enum

    if isinstance(
        v, enum.Enum
    ):  # an enum psrpcore knows (CommandTypes): its PSObject is shared by all values,
        return v.name  # so its to_string is the last one deserialised; the member name is right
    ps = getattr(v, "PSObject", None)
    if ps is not None and any(str(t).endswith("System.Enum") for t in ps.type_names):
        return str(
            getattr(ps, "_to_string", None) or v
        )  # an Exchange enum: its ToString ("Inactive")
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, datetime.datetime):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return [plain(x) for x in v]
    if isinstance(v, (bytes, bytearray)):
        return base64.b64encode(bytes(v)).decode()
    return str(v)


def describe(obj: Any) -> dict[str, Any]:
    ps = getattr(obj, "PSObject", None)
    props: dict[str, Any] = {}
    if ps is not None:
        for p in [*ps.adapted_properties, *ps.extended_properties]:
            props[p.name] = plain(obj[p.name])
    return {"types": list(ps.type_names) if ps is not None else [type(obj).__name__], "to_string": str(obj),
            "props": props}  # fmt: skip


def run_plan(conn: Conn, plan: list[dict[str, Any]], on_key_request: str = "refuse",
             receive_timeout_s: float = 5.0, delete: bool = True) -> dict[str, Any]:  # fmt: skip
    import psrpcore
    import psrpcore.types as t

    out: dict[str, Any] = {"opened": False, "pipelines": [], "key_request": False, "error": None}
    sc = ShellClient(conn, receive_timeout_s)
    pool = psrpcore.ClientRunspacePool()

    def events(chunks: list[bytes], pid: uuid.UUID | None) -> list[Any]:
        evs = []
        for c in chunks:
            pool.receive_data(psrpcore.PSRPPayload(c, psrpcore.StreamType.default, pid))
            while (ev := pool.next_event()) is not None:
                if isinstance(ev, psrpcore.PublicKeyRequestEvent):
                    out["key_request"] = True
                    if on_key_request == "refuse":
                        raise Refused("PublicKeyRequest refused")
                    pool.exchange_key()
                    while (p := pool.data_to_send(FRAGMENT)) is not None:
                        sc.send(p.data, None)
                evs.append(ev)
        return evs

    try:
        conn.authenticate()
        pool.open()
        first = pool.data_to_send()
        sc.create(str(pool.runspace_pool_id).upper(), first.data)
        while pool.state != t.RunspacePoolState.Opened:
            chunks, _ = sc.receive(None)
            events(chunks, None)
            if pool.state == t.RunspacePoolState.Broken:
                raise Refused("pool broken")
        out["opened"] = True
        for step in plan:
            ps = psrpcore.ClientPowerShell(pool, no_input=not step.get("input"))
            for c in step["commands"]:
                cmd = psrpcore.Command(c["name"], is_script=bool(c.get("script")))
                for name, value in c.get("params", []):
                    cmd.parameters.append((name, value))
                ps.add_command(cmd)
            ps.start()
            if step.get("input"):
                ps.send_eof()
            payloads = []
            while (p := pool.data_to_send(FRAGMENT)) is not None:
                payloads.append(p)
            sc.command(ps.pipeline_id, payloads[0].data, step.get("command_line", ""))
            for p in payloads[1:]:
                sc.send(p.data, p.pipeline_id)
            res: dict[str, Any] = {"state": None, "objects": [], "errors": [], "error": None}
            done = False
            while not done:
                chunks, done = sc.receive(ps.pipeline_id)
                for ev in events(chunks, ps.pipeline_id):
                    if isinstance(ev, psrpcore.PipelineOutputEvent):
                        res["objects"].append(describe(ev.data))
                    elif isinstance(ev, psrpcore.ErrorRecordEvent):
                        res["errors"].append(str(ev.record))
                    elif isinstance(ev, psrpcore.PipelineStateEvent):
                        res["state"] = ev.state.name
                        if ev.reason is not None:
                            res["error"] = str(ev.reason)
            out["pipelines"].append(res)
            ps.close()
    except Refused as exc:
        out["error"] = str(exc)
    except (OSError, http.client.HTTPException) as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        out["pool_state"] = pool.state.name
        if delete and sc.shell_id:
            try:
                sc.delete()
            except (Refused, OSError, http.client.HTTPException):
                pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--url", required=True)
    ap.add_argument("--auth", choices=["kerberos", "basic"], default="kerberos")
    ap.add_argument("--user", required=True)
    ap.add_argument("--spn-host", default="")
    ap.add_argument("--ca-file", default="")
    ap.add_argument("--plan", required=True)
    ap.add_argument("--on-key-request", choices=["refuse", "answer"], default="refuse")
    ap.add_argument("--timeout", type=float, default=30.0, help="socket timeout (s)")
    ap.add_argument(
        "--receive-timeout",
        type=float,
        default=5.0,
        help="WS-Man OperationTimeout of a Receive (s)",
    )
    ap.add_argument(
        "--no-delete",
        action="store_true",
        help="leave the shell open (tests of the stub's shell list)",
    )
    a = ap.parse_args()
    password = sys.stdin.readline().rstrip("\r\n")
    conn = Conn(a.url, a.auth, a.user, password, a.spn_host, a.ca_file, a.timeout)
    print(
        json.dumps(
            run_plan(conn, json.loads(a.plan), a.on_key_request, a.receive_timeout, not a.no_delete)
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
