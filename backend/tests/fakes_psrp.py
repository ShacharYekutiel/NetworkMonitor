"""[infra-S6] Test doubles of the PSRP server side (S6-07): psrpcore's own
`ServerRunspacePool` in-process, as a `ShellTransport` (`FakeShell`) and as a WS-Man shell
endpoint for httpx (`WsmanShellMock`: the real `transport.Transport` / `ShellClient` talk to it).
Every pipeline received is logged (command text, `is_script`, parameters), as the QA PSRP stub
(S6-Q5) does. Synthetic names only."""

from __future__ import annotations

import base64
import uuid
import xml.etree.ElementTree as ET  # noqa: S405 - our own test envelopes
from typing import Any

import httpx
import psrpcore


class FakeShell:
    """A ShellTransport answering with psrpcore's server runspace pool. `outputs`: per cmdlet,
    the objects to write ({property: value}); `missing`: cmdlets answered with
    CommandNotFoundException; `request_key`: the server asks for a session key on open."""

    def __init__(
        self,
        outputs: dict[str, list[dict[str, Any]]] | None = None,
        *,
        missing: tuple[str, ...] = (),
        request_key: bool = False,
    ) -> None:
        self.server = psrpcore.ServerRunspacePool()
        self.outputs = outputs or {}
        self.missing = missing
        self.request_key = request_key
        self.pipelines: list[list[tuple[str, bool, list[Any]]]] = []
        self.ops: list[str] = []
        self.pending: dict[Any, list[bytes]] = {}
        self.app_args: Any = None

    def _pump(self) -> None:
        while (ev := self.server.next_event()) is not None:
            if isinstance(ev, psrpcore.InitRunspacePoolEvent):
                self.app_args = ev._ps_object.ApplicationArguments  # noqa: SLF001
                if self.request_key:
                    self.server.request_key()
            if isinstance(ev, psrpcore.CreatePipelineEvent):
                pipe = self.server.pipeline_table[ev.pipeline_id]
                cmds = [(c.command_text, c.is_script, list(c.parameters))
                        for c in ev.pipeline.commands]  # fmt: skip
                self.pipelines.append(cmds)
                pipe.start()
                name = cmds[0][0]
                if name in self.missing:
                    pipe.write_error(
                        psrpcore.types.NETException(
                            f"The term '{name}' is not recognized as the name of a cmdlet"
                        ),
                        psrpcore.types.ErrorCategoryInfo(Reason="CommandNotFoundException"),
                    )
                for o in self.outputs.get(name, []):
                    obj = psrpcore.types.PSObject()
                    for k, v in o.items():
                        obj.PSObject.extended_properties.append(psrpcore.types.PSNoteProperty(k, v))
                    pipe.write_output(obj)
                pipe.complete()
        while (p := self.server.data_to_send()) is not None:
            self.pending.setdefault(p.pipeline_id, []).append(bytes(p.data))

    def _feed(self, data: bytes, cid: Any) -> None:
        self.server.receive_data(psrpcore.PSRPPayload(data, psrpcore.StreamType.default, cid))
        self._pump()

    async def create(self, creation: bytes) -> None:
        self.ops.append("create")
        self._feed(creation, None)

    async def command(self, command_id: uuid.UUID, arguments: bytes) -> None:
        self.ops.append("command")
        psrpcore.ServerPipeline(self.server, command_id)
        self._feed(arguments, command_id)

    async def send(self, data: bytes, command_id: uuid.UUID | None) -> None:
        self.ops.append("send")
        self._feed(data, command_id)

    async def receive(self, command_id: uuid.UUID | None) -> tuple[list[bytes], bool]:
        self.ops.append("receive")
        return self.pending.pop(command_id, []), False

    async def signal(self, command_id: uuid.UUID) -> None:
        self.ops.append("signal")

    async def delete(self) -> None:
        self.ops.append("delete")

    def finished(self, command_id: Any) -> bool:
        return command_id not in self.server.pipeline_table or (
            self.server.pipeline_table[command_id].state.name in ("Completed", "Failed", "Stopped")
        )


NS = {
    "s": "http://www.w3.org/2003/05/soap-envelope",
    "a": "http://schemas.xmlsoap.org/ws/2004/08/addressing",
    "w": "http://schemas.dmtf.org/wbem/wsman/1/wsman.xsd",
    "rsp": "http://schemas.microsoft.com/wbem/wsman/1/windows/shell",
}
SHELL = NS["rsp"]


def _reply(body: str) -> httpx.Response:
    xml = (
        f'<s:Envelope xmlns:s="{NS["s"]}" xmlns:a="{NS["a"]}" xmlns:w="{NS["w"]}" '
        f'xmlns:rsp="{SHELL}"><s:Header/><s:Body>{body}</s:Body></s:Envelope>'
    )
    ctype = {"Content-Type": "application/soap+xml;charset=UTF-8"}
    return httpx.Response(200, content=xml.encode(), headers=ctype)


class WsmanShellMock:
    """An httpx handler emulating Exchange's `/PowerShell/` WS-Man shell endpoint over a
    `FakeShell`. `refuse_hosts`: connections to these hosts fail (ConnectError) before any byte;
    `log`: (host, operation, resource URI) of every request."""

    def __init__(self, shell_factory: Any, refuse_hosts: tuple[str, ...] = ()) -> None:
        self.shell_factory = shell_factory
        self.refuse_hosts = refuse_hosts
        self.shells: dict[str, FakeShell] = {}
        self.log: list[tuple[str, str, str]] = []
        self.done: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host in self.refuse_hosts:
            raise httpx.ConnectError("connection refused", request=request)
        root = ET.fromstring(request.content)  # noqa: S314 - our own client's envelope
        action = root.findtext("s:Header/a:Action", namespaces=NS) or ""
        ruri = root.findtext("s:Header/w:ResourceURI", namespaces=NS) or ""
        op = action.rsplit("/", 1)[-1]
        self.log.append((host, op, ruri))
        sid = root.findtext("s:Header/w:SelectorSet/w:Selector", namespaces=NS)
        body = root.find("s:Body", NS)
        if op == "Create":
            shell_el = body.find("rsp:Shell", NS)
            sid = shell_el.get("ShellId")
            creation = next(e for e in shell_el if e.tag.endswith("creationXml"))
            shell = self.shell_factory()
            self.shells[sid] = shell
            _run(shell.create(base64.b64decode(creation.text)))
            return _reply(f"<rsp:Shell><rsp:ShellId>{sid}</rsp:ShellId></rsp:Shell>")
        shell = self.shells[sid]
        if op == "Command":
            cl = body.find("rsp:CommandLine", NS)
            cid = uuid.UUID(cl.get("CommandId"))
            assert (cl.findtext("rsp:Command", namespaces=NS) or "") == ""  # never a command line
            _run(shell.command(cid, base64.b64decode(cl.findtext("rsp:Arguments", namespaces=NS))))
            return _reply(f'<rsp:CommandResponse><rsp:CommandId>{cid}</rsp:CommandId>'
                          "</rsp:CommandResponse>")  # fmt: skip
        if op == "Send":
            st = body.find("rsp:Send/rsp:Stream", NS)
            cid = st.get("CommandId")
            _run(shell.send(base64.b64decode(st.text), uuid.UUID(cid) if cid else None))
            return _reply("<rsp:SendResponse/>")
        if op == "Receive":
            ds = body.find("rsp:Receive/rsp:DesiredStream", NS)
            cid = ds.get("CommandId")
            key = uuid.UUID(cid) if cid else None
            chunks, _ = _run(shell.receive(key))
            streams = "".join(
                f'<rsp:Stream Name="stdout"{f" CommandId={chr(34)}{cid}{chr(34)}" if cid else ""}>'
                f"{base64.b64encode(c).decode()}</rsp:Stream>"
                for c in chunks
            )
            state = ""
            if cid and shell.finished(key):
                state = (f'<rsp:CommandState CommandId="{cid}" '
                         f'State="{SHELL}/CommandState/Done"/>')  # fmt: skip
            return _reply(f"<rsp:ReceiveResponse>{streams}{state}</rsp:ReceiveResponse>")
        if op == "Signal":
            _run(shell.signal(uuid.UUID(body.find("rsp:Signal", NS).get("CommandId"))))
            return _reply("<rsp:SignalResponse/>")
        if op == "Delete":
            _run(shell.delete())
            self.done.add(sid)
            return _reply("")
        return httpx.Response(400)


def _run(coro: Any) -> Any:
    """Drive a FakeShell coroutine that never awaits anything real."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    raise AssertionError("the fake awaited something")
