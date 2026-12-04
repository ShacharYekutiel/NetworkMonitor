"""[infra-S6] S6-07 the WS-Man **shell** transport of the PSRP collector (architecture § IT.11.6;
NL-2, NL-4).

- Exactly **one resource URI**, `RESOURCE_URI` (`…/powershell/Microsoft.Exchange`), at
  `<transport>://<server DNS name>:<port>/PowerShell/`.
- Exactly the operations `Create` (the shell / runspace pool, with psrpcore's creation XML),
  `Command`, `Send`, `Receive`, `Signal` (terminate) and `Delete` (**of our shell only**:
  closing our own session). They create and delete only our session object on the server,
  never a configuration item. Any other resource URI or action is a code error (`send` refuses
  it; static test).
- S3's `infra/winrm/wsman.py` is **not** touched and stays read-only by construction: this
  module subclasses its client for the shared parts — the egress-guarded, size-capped POST
  (`infra_response_max_bytes` before any XML parsing), the connection-bound Kerberos handshake
  via `gss.py`, the MS-WSMV encryption framing (HTTP only, item 28), the DOCTYPE / ENTITY scan and
  the fault mapping.
- **Kerberos only** (`auth.plan` with `auth: kerberos`): HTTPS by default; HTTP only while
  `infra_exchange_psrp_https_only` is OFF, and then every body is Kerberos-encrypted.
  Redirects are never followed.

Collector code: no database."""

from __future__ import annotations

import base64
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from netmon.infra.winrm import wsman
from netmon.infra.winrm.wsman import NS_ADDR, NS_MSWSMAN, NS_SOAP, NS_WSMAN, WsmanError, xml_text

RESOURCE_URI = "http://schemas.microsoft.com/powershell/Microsoft.Exchange"
NS_SHELL = "http://schemas.microsoft.com/wbem/wsman/1/windows/shell"
NS_PS = "http://schemas.microsoft.com/powershell"
ACTION_CREATE = "http://schemas.xmlsoap.org/ws/2004/09/transfer/Create"
ACTION_DELETE = "http://schemas.xmlsoap.org/ws/2004/09/transfer/Delete"
ACTION_COMMAND = NS_SHELL + "/Command"
ACTION_SEND = NS_SHELL + "/Send"
ACTION_RECEIVE = NS_SHELL + "/Receive"
ACTION_SIGNAL = NS_SHELL + "/Signal"
SIGNAL_TERMINATE = NS_SHELL + "/signal/terminate"
STATE_DONE = NS_SHELL + "/CommandState/Done"
ACTIONS: dict[str, str] = {
    "create": ACTION_CREATE,
    "command": ACTION_COMMAND,
    "send": ACTION_SEND,
    "receive": ACTION_RECEIVE,
    "signal": ACTION_SIGNAL,
    "delete": ACTION_DELETE,
}
PATH = "/PowerShell/"
DEFAULT_PORT = {"https": 443, "http": 80}
PROTOCOL_VERSION = "2.3"
_UUID_RE = re.compile(r"^[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}$")


@dataclass(frozen=True)
class ShellEnvelope:
    op: str  # a key of ACTIONS
    xml: str
    action: str


def _uid(v: uuid.UUID | str) -> str:
    s = str(v).upper()
    if not _UUID_RE.match(s):
        raise WsmanError("error", "invalid shell or command id")
    return s


def _header(
    to: str,
    action: str,
    limits: wsman.Limits,
    *,
    shell_id: str | None = None,
    options: Mapping[str, str] | None = None,
) -> str:
    sel = (
        f'<w:SelectorSet><w:Selector Name="ShellId">{_uid(shell_id)}</w:Selector></w:SelectorSet>'
        if shell_id
        else ""
    )
    opts = ""
    if options:
        opts = (
            '<w:OptionSet s:mustUnderstand="true">'
            + "".join(
                f'<w:Option Name="{xml_text(k)}" MustComply="true">{xml_text(v)}</w:Option>'
                for k, v in options.items()
            )
            + "</w:OptionSet>"
        )
    return (
        "<s:Header>"
        f"<a:To>{xml_text(to)}</a:To>"
        f'<w:ResourceURI s:mustUnderstand="true">{RESOURCE_URI}</w:ResourceURI>'
        f'<a:ReplyTo><a:Address s:mustUnderstand="true">{wsman.ANONYMOUS}</a:Address></a:ReplyTo>'
        f'<a:Action s:mustUnderstand="true">{action}</a:Action>'
        f'<w:MaxEnvelopeSize s:mustUnderstand="true">{int(limits.max_envelope_bytes)}'
        "</w:MaxEnvelopeSize>"
        f"<a:MessageID>uuid:{uuid.uuid4()}</a:MessageID>"
        '<w:Locale xml:lang="en-US" s:mustUnderstand="false"/>'
        '<p:DataLocale xml:lang="en-US" s:mustUnderstand="false"/>'
        f"<w:OperationTimeout>PT{max(1.0, float(limits.timeout_s)):.3f}S</w:OperationTimeout>"
        f"{sel}{opts}"
        "</s:Header>"
    )


def _envelope(op: str, header: str, body: str) -> ShellEnvelope:
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<s:Envelope xmlns:s="{NS_SOAP}" xmlns:a="{NS_ADDR}" xmlns:w="{NS_WSMAN}" '
        f'xmlns:p="{NS_MSWSMAN}" xmlns:rsp="{NS_SHELL}">'
        f"{header}<s:Body>{body}</s:Body></s:Envelope>"
    )
    return ShellEnvelope(op, xml, ACTIONS[op])


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


# ------------------------------------------------------------------ builders (the only ones)
def build_create(to: str, shell_id: str, creation: bytes, limits: wsman.Limits) -> ShellEnvelope:
    body = (
        f'<rsp:Shell ShellId="{_uid(shell_id)}">'
        "<rsp:InputStreams>stdin pr</rsp:InputStreams>"
        "<rsp:OutputStreams>stdout</rsp:OutputStreams>"
        f'<creationXml xmlns="{NS_PS}">{_b64(creation)}</creationXml>'
        "</rsp:Shell>"
    )
    head = _header(to, ACTION_CREATE, limits, options={"protocolversion": PROTOCOL_VERSION})
    return _envelope("create", head, body)


def build_command(
    to: str, shell_id: str, command_id: uuid.UUID, arguments: bytes, limits: wsman.Limits
) -> ShellEnvelope:
    """The PSRP CreatePipeline message as the command's argument: the command line itself is
    empty (the pipeline is psrpcore's Command objects, never script text)."""
    body = (
        f'<rsp:CommandLine CommandId="{_uid(command_id)}">'
        "<rsp:Command></rsp:Command>"
        f"<rsp:Arguments>{_b64(arguments)}</rsp:Arguments>"
        "</rsp:CommandLine>"
    )
    return _envelope("command", _header(to, ACTION_COMMAND, limits, shell_id=shell_id), body)


def build_send(
    to: str, shell_id: str, data: bytes, command_id: uuid.UUID | None, limits: wsman.Limits
) -> ShellEnvelope:
    cid = f' CommandId="{_uid(command_id)}"' if command_id is not None else ""
    body = f'<rsp:Send><rsp:Stream Name="stdin"{cid}>{_b64(data)}</rsp:Stream></rsp:Send>'
    return _envelope("send", _header(to, ACTION_SEND, limits, shell_id=shell_id), body)


def build_receive(
    to: str, shell_id: str, command_id: uuid.UUID | None, limits: wsman.Limits
) -> ShellEnvelope:
    cid = f' CommandId="{_uid(command_id)}"' if command_id is not None else ""
    body = f"<rsp:Receive><rsp:DesiredStream{cid}>stdout</rsp:DesiredStream></rsp:Receive>"
    head = _header(to, ACTION_RECEIVE, limits, shell_id=shell_id,
                   options={"WSMAN_CMDSHELL_OPTION_KEEPALIVE": "TRUE"})  # fmt: skip
    return _envelope("receive", head, body)


def build_signal(
    to: str, shell_id: str, command_id: uuid.UUID, limits: wsman.Limits
) -> ShellEnvelope:
    body = (
        f'<rsp:Signal CommandId="{_uid(command_id)}">'
        f"<rsp:Code>{SIGNAL_TERMINATE}</rsp:Code></rsp:Signal>"
    )
    return _envelope("signal", _header(to, ACTION_SIGNAL, limits, shell_id=shell_id), body)


def build_delete(to: str, shell_id: str, limits: wsman.Limits) -> ShellEnvelope:
    return _envelope("delete", _header(to, ACTION_DELETE, limits, shell_id=shell_id), "")


# ------------------------------------------------------------------ parsing
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_receive(root: Any, command_id: uuid.UUID | None) -> tuple[list[bytes], bool]:
    """(the stdout chunks for our command, command done)."""
    want = _uid(command_id) if command_id is not None else None
    chunks: list[bytes] = []
    done = False
    for el in root.iter():
        name = _local(el.tag)
        if name == "Stream" and el.get("Name") == "stdout":
            cid = (el.get("CommandId") or "").upper() or None
            if want is not None and cid not in (None, want):
                continue
            text = (el.text or "").strip()
            if text:
                try:
                    chunks.append(base64.b64decode(text, validate=True))
                except ValueError:
                    raise WsmanError("error", "an answer stream is not base64") from None
        elif name == "CommandState":
            if (el.get("State") or "") == STATE_DONE:
                done = True
    return chunks, done


# ------------------------------------------------------------------ the client
class ShellClient(wsman.WsmanClient):
    """S3's WS-Man client (POST, Kerberos handshake, encryption, size cap) sending shell
    envelopes of this module only."""

    async def send_shell(self, env: ShellEnvelope, limits: wsman.Limits) -> Any:
        from netmon.infra.winrm import auth as wauth

        if env.op not in ACTIONS or env.action != ACTIONS[env.op]:
            raise WsmanError("error", f"operation {env.op} is not allowed")
        if f'<w:ResourceURI s:mustUnderstand="true">{RESOURCE_URI}</w:ResourceURI>' not in env.xml:
            raise WsmanError("error", "only the Exchange PowerShell resource is used")
        self.sent.append(env.op)
        plain = env.xml.encode("utf-8")
        status, ctype, body = 0, "", b""
        for attempt in range(2):
            if self.conn is not None and not self.conn.complete:
                await self._handshake(limits)
            headers = dict(self.headers)
            if self.encrypt:
                content = wauth.encrypt_body(self.conn, plain)
                headers["Content-Type"] = wauth.ENC_CTYPE
            else:
                content = plain
                headers["Content-Type"] = "application/soap+xml;charset=UTF-8"
            status, ctype, body, _www = await self._post(content, headers, limits)
            if status == 401 and self.conn is not None and attempt == 0:
                self.conn.reset()
                continue
            break
        if status == 401:
            raise WsmanError("auth_failed", "HTTP 401: authentication failed", reason="auth_failed")
        if ctype.startswith("multipart/encrypted"):
            if self.conn is None:
                raise WsmanError("error", "an encrypted answer to a request that was not encrypted")
            try:
                body = wauth.decrypt_body(self.conn, body)
            except wauth.FramingError as exc:
                raise WsmanError("error", str(exc)) from None
            ctype = "application/soap+xml"
        elif self.encrypt and body:
            raise WsmanError("error", "the server answered an encrypted request in plain text")
        if status == 404:
            raise WsmanError("error", "the Exchange PowerShell endpoint was not found",
                             reason="endpoint_not_found")  # fmt: skip
        soap = "xml" in ctype or (not ctype and status in (200, 400, 500))
        if body and not soap:
            raise WsmanError("error", f"HTTP {status}")
        root = wsman.parse_xml(body) if body else None
        if root is not None:
            fault = wsman.fault_of(root, self.secrets)
            if fault is not None:
                raise fault
        if status != 200 or root is None:
            raise WsmanError("error", f"HTTP {status}")
        return root


class Transport:
    """`client.ShellTransport` over one Exchange server's `/PowerShell/` endpoint."""

    def __init__(self, client: ShellClient, limits: wsman.Limits) -> None:
        self.client = client
        self.limits = limits
        self.shell_id: str | None = None

    @property
    def url(self) -> str:
        return self.client.url

    async def create(self, creation: bytes) -> None:
        sid = str(uuid.uuid4()).upper()
        await self.client.send_shell(
            build_create(self.url, sid, creation, self.limits), self.limits
        )
        self.shell_id = sid

    def _sid(self) -> str:
        if self.shell_id is None:
            raise WsmanError("error", "the shell is not open")
        return self.shell_id

    async def command(self, command_id: uuid.UUID, arguments: bytes) -> None:
        env = build_command(self.url, self._sid(), command_id, arguments, self.limits)
        await self.client.send_shell(env, self.limits)

    async def send(self, data: bytes, command_id: uuid.UUID | None) -> None:
        env = build_send(self.url, self._sid(), data, command_id, self.limits)
        await self.client.send_shell(env, self.limits)

    async def receive(self, command_id: uuid.UUID | None) -> tuple[list[bytes], bool]:
        env = build_receive(self.url, self._sid(), command_id, self.limits)
        try:
            root = await self.client.send_shell(env, self.limits)
        except WsmanError as exc:
            if exc.status == "timeout" and exc.code == "TimedOut":
                return [], False  # nothing to read yet: ask again
            raise
        return parse_receive(root, command_id)

    async def signal(self, command_id: uuid.UUID) -> None:
        env = build_signal(self.url, self._sid(), command_id, self.limits)
        await self.client.send_shell(env, self.limits)

    async def delete(self) -> None:
        if self.shell_id is None:
            return
        sid, self.shell_id = self.shell_id, None
        await self.client.send_shell(build_delete(self.url, sid, self.limits), self.limits)


def endpoint_url(host: str, transport: str, port: int | None) -> str:
    from netmon.infra.kinds.http_get import host_for_url

    if transport not in DEFAULT_PORT:
        raise WsmanError("error", "unknown transport", reason="https_required")
    p = int(port or DEFAULT_PORT[transport])
    return f"{transport}://{host_for_url(host)}:{p}{PATH}"
