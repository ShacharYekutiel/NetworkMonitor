"""[infra-S3] S3-01 WS-Man client, read-only by construction (architecture § IT.8.2).
Collector code: no database.

**Operations.** The builders below are the only way an envelope is made, and the client sends
nothing else: `Identify`, `Enumerate` (WQL filter, `OptimizeEnumeration`, `MaxElements`),
`Pull`, `Release`, and `Invoke` of a method held by `catalog.py`. There is no builder for the
WS-Transfer, WS-Eventing or remote-command actions; `tests/test_infra_wsman.py` scans this
module for their action URIs. Every envelope carries its operation (`Envelope.op`) and `send`
refuses any other.

**Values.** The resource URI is built from a validated namespace / class (identifier syntax),
never from row data; every text and attribute value is XML-escaped and characters XML 1.0
cannot carry are refused. The WQL text comes from `wql.select` (typed fields).

**Replies.** At most `infra_response_max_bytes` are read; a reply that declares a DOCTYPE or an
ENTITY is refused before parsing (no entity expansion, no external fetch), then
`xml.etree.ElementTree` parses it. Items per page ≤ `infra_winrm_max_elements` (the `MaxElements`
sent); rows ≤ `infra_query_max_rows`, then `truncated` and a `Release` of the enumeration.

**Faults** (IT.8.2): HTTP 401 / `AccessDenied` → `auth_failed`; WMI `0x80041003` → `denied`
(with the grant text); WMI `0x80041010` (invalid class) / `0x8004100E` (invalid namespace) →
`not_present`; `EncodingLimit` → "answer larger than the server allows; lower
infra_winrm_max_envelope_bytes"; `TimedOut` → `timeout`; anything else → `error` with the
fault's text, sanitised (≤ 300 characters; the session's own secrets redacted).

**Transport.** One httpx client from `tlspin.client` (verify / CA / pin checked after the
handshake and before any byte; the egress guard on every connect), redirects never followed,
`trust_env` off. Authentication is the session's `httpx.Auth` (S3-02 adds Negotiate / NTLM /
certificate and HTTP message encryption)."""

from __future__ import annotations

import re
import uuid
import xml.etree.ElementTree as ET  # noqa: S405 - DOCTYPE / ENTITY refused before parsing
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

from netmon.infra.winrm import catalog, wql

# ------------------------------------------------------------------ namespaces and URIs
NS_SOAP = "http://www.w3.org/2003/05/soap-envelope"
NS_ADDR = "http://schemas.xmlsoap.org/ws/2004/08/addressing"
NS_WSMAN = "http://schemas.dmtf.org/wbem/wsman/1/wsman.xsd"
NS_ENUM = "http://schemas.xmlsoap.org/ws/2004/09/enumeration"
NS_MSWSMAN = "http://schemas.microsoft.com/wbem/wsman/1/wsman.xsd"
NS_IDENTITY = "http://schemas.dmtf.org/wbem/wsman/identity/1/wsmanidentity.xsd"
NS_XSI = "http://www.w3.org/2001/XMLSchema-instance"
NS_FAULT = "http://schemas.microsoft.com/wbem/wsman/1/wsmanfault"
ANONYMOUS = "http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous"
WMI_BASE = "http://schemas.microsoft.com/wbem/wsman/1/wmi/"
WQL_DIALECT = "http://schemas.microsoft.com/wbem/wsman/1/WQL"

ACTION_ENUMERATE = NS_ENUM + "/Enumerate"
ACTION_PULL = NS_ENUM + "/Pull"
ACTION_RELEASE = NS_ENUM + "/Release"
OPERATIONS = ("identify", "enumerate", "pull", "release", "invoke")

DEFAULT_PORT = {"https": 5986, "http": 5985}
FAULT_TEXT_MAX = 300

WMI_ACCESS_DENIED = 0x80041003
# WS-Man's own code for "The WS-Management service cannot process the request. The WMI service
# returned an 'access denied' error." (ERROR_WSMAN_WMI_SVC_ACCESS_DENIED, 2150859012): how
# Windows answers a WMI read refused for the caller, e.g. Win32_Service when the Service Control
# Manager does not let the account enumerate (owner, Server 2025). Same meaning as 0x80041003.
WSMAN_WMI_SVC_ACCESS_DENIED = 0x80338104
DENIED_CODES = frozenset({WMI_ACCESS_DENIED, WSMAN_WMI_SVC_ACCESS_DENIED})
WMI_INVALID_CLASS = 0x80041010
WMI_INVALID_NAMESPACE = 0x8004100E
NOT_PRESENT_CODES = frozenset({WMI_INVALID_CLASS, WMI_INVALID_NAMESPACE})
DENIED_TEXT = (
    "access denied by WMI on this namespace or class (grant the account WMI namespace read "
    "with Remote Enable, see the read-access guide)"
)
ENCODING_LIMIT_TEXT = "answer larger than the server allows; lower infra_winrm_max_envelope_bytes"

# Not allowed in XML 1.0: C0 controls but tab / LF / CR, lone surrogates, U+FFFE / U+FFFF.
_XML_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_DECL_RE = re.compile(r"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
_XMLDECL_RE = re.compile(r"^\s*<\?xml[^>]*\?>")


class WsmanError(Exception):
    """A failed WS-Man exchange. `status` is the query status it maps to (`auth_failed`,
    `denied`, `not_present`, `timeout`, `error`); `message` is sanitised."""

    def __init__(self, status: str, message: str, *, code: str | None = None,
                 wmi_code: int | None = None, reason: str | None = None,
                 step: str | None = None, message_he: str | None = None,
                 kerberos: dict[str, Any] | None = None) -> None:  # fmt: skip
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code
        self.wmi_code = wmi_code
        self.reason = reason  # [S3-02] IT.8.7 reason when known (Kerberos)
        self.step = step  # [S3-02] IT.8.7 step of a refusal by the protections (`ensure`)
        self.message_he = message_he  # [infra-S6] a Kerberos failure's own Hebrew (kerberos.HE)
        self.kerberos = kerberos  # [infra-owner §8] api.md `KerberosFailure` (MIT's own text)


# ------------------------------------------------------------------ escaping
def xml_text(value: Any) -> str:
    """A value as XML character data (also safe inside a double-quoted attribute)."""
    s = value if isinstance(value, str) else str(value)
    if _XML_BAD.search(s):
        raise WsmanError("error", "a value contains a character XML cannot carry")
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def resource_uri(namespace: str, cls: str | None = None) -> str:
    """`…/wmi/<namespace>/*` (the class is in the WQL filter) or `…/wmi/<namespace>/<class>`."""
    ns = wql.namespace(namespace)
    tail = "*" if cls is None else wql.identifier(cls, "class")
    return f"{WMI_BASE}{ns}/{tail}"


def _timeout(seconds: float) -> str:
    return f"PT{max(1.0, float(seconds)):.3f}S"


# ------------------------------------------------------------------ builders
@dataclass(frozen=True)
class Envelope:
    op: str  # one of OPERATIONS
    xml: str
    action: str | None


@dataclass(frozen=True)
class Limits:
    """The limits of one exchange (settings, passed in by the caller)."""

    max_envelope_bytes: int = 512_000  # infra_winrm_max_envelope_bytes
    max_elements: int = 100  # infra_winrm_max_elements
    response_max_bytes: int = 4_194_304  # infra_response_max_bytes
    max_rows: int = 5000  # infra_query_max_rows
    timeout_s: float = 30.0  # the query's timeout (OperationTimeout)


def _header(to: str, ruri: str, action: str, limits: Limits, message_id: str) -> str:
    return (
        "<s:Header>"
        f"<a:To>{xml_text(to)}</a:To>"
        f'<w:ResourceURI s:mustUnderstand="true">{xml_text(ruri)}</w:ResourceURI>'
        f'<a:ReplyTo><a:Address s:mustUnderstand="true">{ANONYMOUS}</a:Address></a:ReplyTo>'
        f'<a:Action s:mustUnderstand="true">{xml_text(action)}</a:Action>'
        f'<w:MaxEnvelopeSize s:mustUnderstand="true">{int(limits.max_envelope_bytes)}'
        "</w:MaxEnvelopeSize>"
        f"<a:MessageID>uuid:{xml_text(message_id)}</a:MessageID>"
        '<w:Locale xml:lang="en-US" s:mustUnderstand="false"/>'
        '<p:DataLocale xml:lang="en-US" s:mustUnderstand="false"/>'
        f"<w:OperationTimeout>{_timeout(limits.timeout_s)}</w:OperationTimeout>"
        "</s:Header>"
    )


def _envelope(header: str, body: str, extra_ns: str = "") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<s:Envelope xmlns:s="{NS_SOAP}" xmlns:a="{NS_ADDR}" xmlns:w="{NS_WSMAN}" '
        f'xmlns:n="{NS_ENUM}" xmlns:p="{NS_MSWSMAN}"{extra_ns}>'
        f"{header}<s:Body>{body}</s:Body></s:Envelope>"
    )


def _mid(message_id: str | None) -> str:
    return message_id or str(uuid.uuid4())


def build_identify() -> Envelope:
    xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<s:Envelope xmlns:s="{NS_SOAP}" xmlns:wsmid="{NS_IDENTITY}">'
        "<s:Header/><s:Body><wsmid:Identify/></s:Body></s:Envelope>"
    )
    return Envelope("identify", xml, None)


def build_enumerate(
    to: str, namespace: str, query: str, limits: Limits, message_id: str | None = None
) -> Envelope:
    """`query`: WQL text from `wql.select`."""
    ruri = resource_uri(namespace)
    body = (
        "<n:Enumerate>"
        "<w:OptimizeEnumeration/>"
        f"<w:MaxElements>{int(limits.max_elements)}</w:MaxElements>"
        f'<w:Filter Dialect="{WQL_DIALECT}">{xml_text(query)}</w:Filter>'
        "</n:Enumerate>"
    )
    head = _header(to, ruri, ACTION_ENUMERATE, limits, _mid(message_id))
    return Envelope("enumerate", _envelope(head, body), ACTION_ENUMERATE)


def build_pull(
    to: str, namespace: str, context: str, limits: Limits, message_id: str | None = None
) -> Envelope:
    ruri = resource_uri(namespace)
    body = (
        "<n:Pull>"
        f"<n:EnumerationContext>{xml_text(context)}</n:EnumerationContext>"
        f"<n:MaxElements>{int(limits.max_elements)}</n:MaxElements>"
        "</n:Pull>"
    )
    head = _header(to, ruri, ACTION_PULL, limits, _mid(message_id))
    return Envelope("pull", _envelope(head, body), ACTION_PULL)


def build_release(
    to: str, namespace: str, context: str, limits: Limits, message_id: str | None = None
) -> Envelope:
    ruri = resource_uri(namespace)
    body = (
        f"<n:Release><n:EnumerationContext>{xml_text(context)}</n:EnumerationContext></n:Release>"
    )
    head = _header(to, ruri, ACTION_RELEASE, limits, _mid(message_id))
    return Envelope("release", _envelope(head, body), ACTION_RELEASE)


def build_invoke(
    to: str,
    namespace: str,
    cls: str,
    method: str,
    args: Mapping[str, Any],
    limits: Limits,
    message_id: str | None = None,
) -> Envelope:
    """Only a method of `catalog.METHODS`, with exactly its typed arguments."""
    m = catalog.method(namespace, cls, method, dict(args))
    ruri = resource_uri(namespace, cls)
    action = f"{ruri}/{m.name}"
    params = "".join(f"<m:{a}>{xml_text(args[a])}</m:{a}>" for a, _t in m.args)
    body = f'<m:{m.name}_INPUT xmlns:m="{xml_text(ruri)}">{params}</m:{m.name}_INPUT>'
    head = _header(to, ruri, action, limits, _mid(message_id))
    return Envelope("invoke", _envelope(head, body), action)


# ------------------------------------------------------------------ parsing
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_xml(body: bytes) -> ET.Element:
    """The reply's root element. A DOCTYPE / ENTITY declaration is refused before any parse."""
    if body.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in body[:4]:
        try:
            text = body.decode("utf-16")
        except UnicodeDecodeError:
            raise WsmanError("error", "the answer is not valid UTF-16") from None
    else:
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise WsmanError("error", "the answer is not valid UTF-8") from None
    if _DECL_RE.search(text):
        raise WsmanError("error", "the answer declares a DOCTYPE or ENTITY (refused)")
    text = _XMLDECL_RE.sub("", text, count=1)
    try:
        return ET.fromstring(text)  # noqa: S314 - no DOCTYPE / ENTITY (checked above)
    except ET.ParseError:
        raise WsmanError("error", "the answer is not well-formed XML") from None


def sanitise(text: str, secrets_: Iterable[str] = ()) -> str:
    out = text
    for s in secrets_:
        if s and len(s) >= 3:
            out = out.replace(s, "***")
    out = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", out)).strip()
    return out[:FAULT_TEXT_MAX]


def _ints(text: str | None) -> list[int]:
    out = []
    for tok in re.findall(r"0x[0-9a-fA-F]+|\d+", text or ""):
        try:
            out.append(int(tok, 0) & 0xFFFFFFFF)
        except ValueError:
            continue
    return out


def distinct_texts(parts: Iterable[str]) -> list[str]:
    """The fault's texts without repeats: Windows puts the same sentence in the SOAP Reason and
    again in the detail's Message (WSManFault / MSFT_WmiError), and the joined text said it twice
    (owner, Server 2025). A part equal to, or contained in, one already kept is dropped (compared
    with whitespace collapsed, case-insensitive)."""

    def norm(t: str) -> str:
        return re.sub(r"\s+", " ", t).strip().casefold()

    kept: list[str] = []
    for p in parts:
        n = norm(p)
        if not n or any(n in norm(k) for k in kept):
            continue
        kept = [k for k in kept if norm(k) not in n]  # a longer part replaces one it contains
        kept.append(p.strip())
    return kept


def fault_of(root: ET.Element, secrets_: Iterable[str] = ()) -> WsmanError | None:
    """The mapped error of a SOAP fault reply (None when the reply holds no fault)."""
    f = root.find(f"{{{NS_SOAP}}}Body/{{{NS_SOAP}}}Fault")
    if f is None:
        return None
    subcode = None
    for v in f.iter(f"{{{NS_SOAP}}}Value"):
        subcode = (v.text or "").rsplit(":", 1)[-1].strip() or subcode
    reason = " ".join(
        (t.text or "").strip() for t in f.iter(f"{{{NS_SOAP}}}Text") if (t.text or "").strip()
    )
    codes: list[int] = []
    messages: list[str] = []
    for el in f.iter():
        name = _local(el.tag)
        if name == "WSManFault" and el.get("Code"):
            codes += _ints(el.get("Code"))
        elif name in ("error_Code", "Error", "HRESULT"):
            codes += _ints(el.text)
        elif name == "Message" and (el.text or "").strip():
            messages.append(el.text.strip())
    text = sanitise(" ".join(distinct_texts([reason, *messages])) or "WS-Man fault", secrets_)
    # a provider fault nests the WMI code (0x8004xxxx) inside the WS-Man one (0x8033xxxx)
    wmi = next((c for c in codes if c & 0xFFFF0000 == 0x80040000), None)
    if wmi is None:
        wmi = next((c for c in codes if c >= 0x80000000), None)
    if DENIED_CODES.intersection(codes):
        return WsmanError("denied", DENIED_TEXT, code=subcode, wmi_code=WMI_ACCESS_DENIED)
    hit = next((c for c in codes if c in NOT_PRESENT_CODES), None)
    if hit is not None:
        return WsmanError("not_present", text, code=subcode, wmi_code=hit)
    if subcode == "AccessDenied":
        return WsmanError("auth_failed", "access denied (WS-Man)", code=subcode, wmi_code=wmi)
    if subcode == "EncodingLimit":
        return WsmanError("error", ENCODING_LIMIT_TEXT, code=subcode, wmi_code=wmi)
    if subcode == "TimedOut":
        return WsmanError("timeout", "the server did not answer within the operation timeout",
                          code=subcode, wmi_code=wmi)  # fmt: skip
    return WsmanError("error", text, code=subcode, wmi_code=wmi)


def _value(el: ET.Element) -> Any:
    if el.get(f"{{{NS_XSI}}}nil") == "true":
        return None
    kids = list(el)
    if kids:  # e.g. <cim:Datetime>…</cim:Datetime>
        return (kids[0].text or "").strip()
    return el.text or ""


def instance(el: ET.Element) -> dict[str, Any]:
    """One item (`<p:Class>` or `<w:XmlFragment>`) → {property: value | [values]}."""
    row: dict[str, Any] = {}
    for prop in el:
        name = _local(prop.tag)
        v = _value(prop)
        if name in row:
            prev = row[name]
            row[name] = [*prev, v] if isinstance(prev, list) else [prev, v]
        else:
            row[name] = v
    return row


@dataclass
class Page:
    rows: list[dict[str, Any]] = field(default_factory=list)
    context: str | None = None
    end: bool = False


def parse_page(root: ET.Element, limits: Limits) -> Page:
    """An EnumerateResponse (optimised: items included) or a PullResponse."""
    body = root.find(f"{{{NS_SOAP}}}Body")
    resp = None
    if body is not None:
        for name in ("EnumerateResponse", "PullResponse"):
            resp = body.find(f"{{{NS_ENUM}}}{name}")
            if resp is not None:
                break
    if resp is None:
        raise WsmanError("error", "unexpected answer (no enumeration response)")
    page = Page()
    ctx = resp.find(f"{{{NS_ENUM}}}EnumerationContext")
    if ctx is not None:
        page.context = (ctx.text or "").strip() or None
    items = resp.find(f"{{{NS_WSMAN}}}Items")
    if items is None:
        items = resp.find(f"{{{NS_ENUM}}}Items")
    if items is not None:
        elements = list(items)
        if len(elements) > limits.max_elements:
            raise WsmanError(
                "error",
                f"the server sent {len(elements)} items in one answer (MaxElements "
                f"{limits.max_elements})",
            )
        page.rows = [instance(e) for e in elements]
    page.end = (
        resp.find(f"{{{NS_WSMAN}}}EndOfSequence") is not None
        or resp.find(f"{{{NS_ENUM}}}EndOfSequence") is not None
    )
    return page


def parse_identify(root: ET.Element) -> dict[str, str]:
    r = root.find(f"{{{NS_SOAP}}}Body/{{{NS_IDENTITY}}}IdentifyResponse")
    if r is None:
        raise WsmanError("error", "unexpected answer (no IdentifyResponse)")
    return {_local(c.tag): (c.text or "").strip() for c in r}


def parse_invoke(root: ET.Element, method: str) -> dict[str, Any]:
    body = root.find(f"{{{NS_SOAP}}}Body")
    out = None
    if body is not None:
        out = next((c for c in body if _local(c.tag) == f"{method}_OUTPUT"), None)
    if out is None:
        raise WsmanError("error", f"unexpected answer (no {method}_OUTPUT)")
    return instance(out)


# ------------------------------------------------------------------ client
class WsmanClient:
    """One endpoint (`https://host:port/wsman`) over an httpx client made by the session
    (`tlspin.client`, redirects off). `secrets_` are redacted from every error text.

    [S3-02] `auth` is an `httpx.Auth` (Basic) or None; `conn` a connection-bound context
    (`auth.ConnAuth`: Kerberos / NTLM / SSPI) authenticated with an empty POST before the first
    body and once more after a later 401; `encrypt` (HTTP): every body MS-WSMV encrypted and
    every reply required encrypted; `headers`: fixed request headers (the certificate profile)."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        url: str,
        auth: httpx.Auth | None,
        secrets_: Iterable[str] = (),
        *,
        conn: Any = None,
        encrypt: bool = False,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.client = client
        self.url = url
        self.auth = auth
        self.secrets = tuple(s for s in secrets_ if s)
        self.conn = conn
        self.encrypt = bool(encrypt and conn is not None)
        self.headers = dict(headers or {})
        self.sent: list[str] = []  # the operations sent (tests, capture)
        # (step, class, message) of the last request that could not reach the server at all
        # (refused / dropped / unreachable); None after any request that got an answer. The
        # session reports it so a job whose every query failed this way fails at `connect`
        # (a cluster pass then moves on to the next node, IT.9.1), not as `query` / `protocol`.
        self.transport_failure: tuple[str, str, str] | None = None

    async def _post(
        self,
        content: bytes,
        headers: Mapping[str, str],
        limits: Limits,
        max_bytes: int | None = None,
    ) -> tuple[int, str, bytes, list[str]]:
        """(status, content type, body, WWW-Authenticate values) of one POST."""
        body = bytearray()
        cap = limits.response_max_bytes if max_bytes is None else max_bytes
        try:
            async with self.client.stream(
                "POST",
                self.url,
                content=content,
                headers=dict(headers),
                auth=self.auth,
                timeout=limits.timeout_s + 10.0,
            ) as resp:
                status = resp.status_code
                ctype = resp.headers.get("content-type", "").lower()
                www = resp.headers.get_list("www-authenticate")
                if 300 <= status < 400:
                    raise WsmanError("error", f"HTTP {status}: redirects are not followed")
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > cap:
                        raise WsmanError("error", f"response larger than {cap} bytes")
        except httpx.TimeoutException:
            raise WsmanError("timeout", "timed out") from None
        except httpx.NetworkError as exc:  # refused, reset, dropped: the server is not reached
            msg = sanitise(f"{type(exc).__name__}: {exc}", self.secrets)
            cls = "refused" if isinstance(exc, httpx.ConnectError) else "unreachable"
            self.transport_failure = ("connect", cls, msg)
            raise WsmanError("error", msg, reason=cls, step="connect") from None
        except httpx.HTTPError as exc:
            raise WsmanError(
                "error", sanitise(f"{type(exc).__name__}: {exc}", self.secrets)
            ) from None
        self.transport_failure = None
        return status, ctype, bytes(body), www

    async def _step(self, token: bytes | None) -> bytes:
        from netmon.infra.winrm import kerberos

        try:
            return bytes(await self.conn.step(token))
        except kerberos.KerberosError as exc:
            status = "auth_failed" if exc.reason == "auth_failed" else "error"
            raise WsmanError(
                status, exc.message, reason=exc.reason, message_he=exc.message_he,
                kerberos=exc.details(),
            ) from None  # fmt: skip

    async def _handshake(self, limits: Limits) -> None:
        """Authenticate the connection with empty POSTs; the server's final token (mutual
        authentication) must complete the context before any reply is trusted."""
        from netmon.infra.winrm import auth as wauth

        conn = self.conn
        token = await self._step(None)
        for _ in range(6):
            hdrs = {**self.headers, "Authorization": conn.header(token)}
            status, _ct, _b, www = await self._post(b"", hdrs, limits, 65_536)
            if status == 200:
                final = wauth.token_of(www, conn.scheme)
                if final:
                    await self._step(final)
                if not conn.complete:
                    raise WsmanError(
                        "auth_failed", "the server's authentication could not be verified",
                        reason="auth_failed",
                    )  # fmt: skip
                return
            if status != 401:
                raise WsmanError("error", f"HTTP {status} during authentication")
            if conn.choose_scheme(www):  # only Kerberos offered: the same mechanism under it
                conn.reset()
                token = await self._step(None)
                continue
            nxt = wauth.token_of(www, conn.scheme)
            if not nxt:
                raise WsmanError(
                    "auth_failed", "HTTP 401: authentication failed", reason="auth_failed"
                )
            token = await self._step(nxt)
        raise WsmanError("auth_failed", "authentication did not finish", reason="auth_failed")

    async def send(self, env: Envelope, limits: Limits) -> ET.Element:
        from netmon.infra.winrm import auth as wauth

        if env.op not in OPERATIONS:  # pragma: no cover - only the builders make envelopes
            raise WsmanError("error", f"operation {env.op} is not allowed")
        self.sent.append(env.op)
        plain = env.xml.encode("utf-8")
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
                self.conn.reset()  # the connection was dropped or its context expired: once more
                continue
            break
        if status == 401:
            raise WsmanError("auth_failed", "HTTP 401: authentication failed")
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
        # a SOAP answer (or one without a type) is parsed: faults come with 400 / 500; anything
        # else (an HTML error page of a proxy or another service) is reported by its status
        soap = "xml" in ctype or (not ctype and status in (200, 400, 500))
        if body and not soap:
            what = ctype.split(";", 1)[0].strip() or "no content type"
            raise WsmanError(
                "error", f"HTTP {status}" if status != 200 else f"unexpected answer ({what})"
            )
        root = parse_xml(body) if body else None
        if root is not None:
            fault = fault_of(root, self.secrets)
            if fault is not None:
                raise fault
        if status != 200 or root is None:
            raise WsmanError("error", f"HTTP {status}")
        return root

    async def identify(self, limits: Limits) -> dict[str, str]:
        return parse_identify(await self.send(build_identify(), limits))

    async def enumerate(
        self, namespace: str, query: str, limits: Limits
    ) -> tuple[list[dict[str, Any]], bool]:
        """(rows, truncated): Enumerate then Pull until the end or `max_rows`; a truncated
        enumeration is released (best effort)."""
        page = parse_page(
            await self.send(build_enumerate(self.url, namespace, query, limits), limits), limits
        )
        rows = list(page.rows)
        pulls = 0
        max_pulls = limits.max_rows // max(1, limits.max_elements) + 2
        while not page.end and page.context:
            if len(rows) >= limits.max_rows:
                break
            pulls += 1
            if pulls > max_pulls:
                await self._release(namespace, page.context, limits)
                raise WsmanError("error", "the enumeration did not end (too many empty answers)")
            page = parse_page(
                await self.send(build_pull(self.url, namespace, page.context, limits), limits),
                limits,
            )
            rows += page.rows
        truncated = len(rows) > limits.max_rows or (len(rows) >= limits.max_rows and not page.end)
        if truncated and not page.end and page.context:
            await self._release(namespace, page.context, limits)
        return rows[: limits.max_rows], truncated

    async def _release(self, namespace: str, context: str, limits: Limits) -> None:
        try:
            await self.send(build_release(self.url, namespace, context, limits), limits)
        except WsmanError:
            pass  # the server drops the context after its own timeout anyway

    async def invoke(
        self, namespace: str, cls: str, method: str, args: Mapping[str, Any], limits: Limits
    ) -> dict[str, Any]:
        env = build_invoke(self.url, namespace, cls, method, args, limits)
        return parse_invoke(await self.send(env, limits), method)
