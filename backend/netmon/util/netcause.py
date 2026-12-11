"""[1.10.0] Plain-language causes of a connection failure, vendor-neutral (owner item 3).

Generalised from the AWS classifier (`netmon.aws.errors.network_cause`, which is now a thin
re-export of `classify` here). One pure classifier for every place that shows a connection
failure to a user: vCenter, WinRM / PSRP, ONTAP, SQL Server, LDAP, SMTP, the HTTP(S) / TCP / DNS
/ SNMP / ping sensors, every connection Test and the notification channel Tests.

* `classify(text, exc)`: always a cause (`NETWORK_CAUSES` of the AWS classifier, the default is
  `connect`) — the AWS semantics.
* `cause_of(text, exc, step=, cls=)`: the cause, or None when the failure is not recognisably a
  transport failure (an authentication error, a policy block, an HTTP status): the callers that
  annotate an existing error use this one, so nothing that is not a network problem gets a hint.
* `describe(...)`: `{"cause", "cause_text", "hints"}` (or None) — the additive API fields.
* `hints(cause, host=, port=)`: the "What to check" hints, `{code, text, values}` (the shape of
  the AWS Test hints, so the client renders both the same way). `values` carry the host name and
  the port only — never a URL, a path, a query string or a credential.
* `with_cause(message, ...)`: a raw exception text + " — " + the short plain cause (sensor
  status messages; only where the text is a raw exception).

The markers are the httpx / ssl / OS wordings on Linux, Windows (WinError / WSA, SChannel,
ODBC) and macOS (truststore, errno numbers), and the infra collectors' own texts. The client has
the en / he texts of every cause (`net.cause.<cause>`) and hint (`net.hint.<code>`); the English
texts here are the fallback (and the server-side status messages).
"""

from __future__ import annotations

import re
import socket
import ssl
from typing import Any

# the AWS classifier's classes (netmon.aws.errors.NETWORK_CAUSES), in that order
NETWORK_CAUSES = ("tls_untrusted", "tls", "proxy", "dns", "refused", "timeout", "connect")
# every cause of this module: the AWS ones plus two certificate problems that the corporate-CA
# hint does not fix (folded to `tls_untrusted` for AWS by `aws_cause`)
CAUSES = (
    "tls_untrusted",
    "tls_expired",
    "tls_name",
    "tls",
    "proxy",
    "dns",
    "refused",
    "timeout",
    "connect",
)

TLS_UNTRUSTED = (
    "certificate_verify_failed",
    "certificate verify failed",
    "sslcertverificationerror",
    "unable to get local issuer",
    "unable to get issuer certificate",
    "self signed certificate",
    "self-signed certificate",
    "is not trusted",  # macOS truststore; ODBC/SChannel "... issued by an authority that is not
    "not trusted by the trust provider",  # trusted"; Windows truststore
    "untrusted root",
    "certificate is not trusted",
    "the certificate could not be checked",  # infra storage reason text
)
TLS_EXPIRED = ("certificate has expired", "certificate is expired", "cert_has_expired")
TLS_NAME = (
    "hostname mismatch",
    "ip address mismatch",
    "doesn't match",
    "does not match the target host name",  # SChannel / ODBC
    "certificate is not valid for",
)
DNS = (
    "could not resolve",
    "name or service not known",
    "nodename nor servname",
    "temporary failure in name resolution",
    "no address associated",
    "getaddrinfo failed",
    "name resolution",
    "no such host is known",  # Windows WSAHOST_NOT_FOUND
    "does not resolve",  # infra collectors' own text
    "cannot resolve",
    "errno -2]",
    "errno -3]",
    "errno -5]",
    "errno 8]",  # macOS EAI_NONAME
    "errno 11001]",
    "errno 11002]",
    "errno 11004]",
)
REFUSED = (
    "connection refused",
    "connectionrefused",
    "connection was refused",
    "refused the connection",
    "actively refused",  # Windows WSAECONNREFUSED text
    "errno 111]",
    "winerror 10061",
    "errno 10061]",
    "errno 61]",
)
TIMEOUT = (
    "timed out",
    "timeout",
    "did not properly respond",  # Windows WSAETIMEDOUT text
    "winerror 10060",
    "errno 10060]",
    "errno 110]",
    "errno 60]",
    "did not answer in time",
    "no answer from",
    "no answer within",
)
PROXY = ("proxy error", "tunnel connection failed", "proxy authentication required")
UNREACHABLE = (
    "network is unreachable",
    "no route to host",
    "host is unreachable",
    "host unreachable",
    "not reachable",
    "could not be reached",
    "connection reset",
    "connection aborted",
    "connecterror",
    "all connection attempts failed",
    "connection failed",
    "could not connect",
    "cannot connect",
    "unable to connect",
    "errno 113]",
    "errno 101]",
    "winerror 10065",
    "winerror 10051",
    "winerror 10054",
)
TLS_ANY = ("ssl", "tls", "handshake")
# a policy block of the egress guard or a certificate pin decision: never a network cause
_BLOCKED = ("blocked target", "is not allowed (loopback", "does not match the pinned certificate")
# Test steps after the connection (authentication, queries, …): only a cause the text names
# plainly counts there (never the generic timeout / TLS / unreachable fallbacks)
LATER_STEPS = frozenset(
    {"auth", "login", "privileges", "query", "commands", "command", "converse", "prompt",
     "inventory", "config", "kerberos", "models", "kb"}
)  # fmt: skip
# a step detail that is one word, and the error classes / codes of the callers (infra
# `error_class`, the SSH test's `backup_error` codes, ONTAP / WinRM / SQL reasons)
_WORDS = {"refused": "refused", "timeout": "timeout", "timed out": "timeout",
          "unreachable": "connect", "dns": "dns"}  # fmt: skip
_CODES = {"timeout": "timeout", "connect_timeout": "timeout", "connect_refused": "refused",
          "tls": "tls", "dns": "dns", "resolve": "dns"}  # fmt: skip
_STRICT = ("tls_untrusted", "tls_expired", "tls_name", "proxy", "dns", "refused")

_URL = re.compile(r"\b(https?|ldaps?|smtps?)://([^/\s'\"?#]+)[^\s'\"]*", re.IGNORECASE)


def scrub_urls(text: str) -> str:
    """Full URLs in an exception text → `scheme://host` (no user info, path, query string or
    signature)."""
    return _URL.sub(lambda m: f"{m.group(1)}://{m.group(2).rsplit('@', 1)[-1]}", text)


def _chain(exc: BaseException | None) -> list[BaseException]:
    out: list[BaseException] = []
    cur = exc
    while cur is not None and len(out) < 8 and cur not in out:
        out.append(cur)
        cur = cur.__cause__ or cur.__context__
    return out


def _text_of(text: str | None, exc: BaseException | None) -> str:
    parts = [text or ""]
    for e in _chain(exc):
        parts.append(f"{type(e).__name__}: {e}")
        vm = getattr(e, "verify_message", None)
        if vm:
            parts.append(str(vm))
    return " | ".join(p for p in parts if p).lower()


def _by_type(chain: list[BaseException]) -> str | None:
    import httpx

    for e in chain:
        if isinstance(e, ssl.SSLCertVerificationError):
            return "tls_untrusted"  # refined by the text (expired / name) by the caller
    for e in chain:
        if isinstance(e, httpx.ProxyError):
            return "proxy"
        if isinstance(e, socket.gaierror):
            return "dns"
        if isinstance(e, ConnectionRefusedError):
            return "refused"
        if isinstance(e, TimeoutError | socket.timeout | httpx.TimeoutException):
            return "timeout"
    for e in chain:
        if isinstance(e, ssl.SSLError):
            return "tls"
    return None


def _by_text(low: str) -> str | None:
    if any(m in low for m in TLS_EXPIRED):
        return "tls_expired"
    if any(m in low for m in TLS_NAME) and ("certificate" in low or "ssl" in low):
        return "tls_name"
    if any(m in low for m in TLS_UNTRUSTED):
        return "tls_untrusted"
    if any(m in low for m in PROXY):
        return "proxy"
    if any(m in low for m in DNS):
        return "dns"
    if any(m in low for m in REFUSED) or ("refused" in low and "connect" in low):
        return "refused"
    if any(m in low for m in TIMEOUT):
        return "timeout"
    if any(m in low for m in TLS_ANY):
        return "tls"
    return None


def cause_of(
    text: str | None = None,
    exc: BaseException | None = None,
    *,
    step: str | None = None,
    cls: str | None = None,
) -> str | None:
    """Pure: the cause of a connection failure, or None when it is not recognisably one. `step`
    / `cls`: an infra error's step (`resolve`, `connect`, `tls`, …) and class (`timeout`,
    `tls`, `refused`, `unreachable`) when the text alone says nothing."""
    low = _text_of(text, exc)
    if any(m in low for m in _BLOCKED):
        return None
    if step in LATER_STEPS and exc is None:
        texted = _by_text(low)
        return texted if texted in _STRICT else None
    chain = _chain(exc)
    import httpx

    if any(isinstance(e, httpx.TimeoutException | TimeoutError | socket.timeout) for e in chain):
        return "timeout"
    typed = _by_type(chain)
    texted = _by_text(low)
    if texted in ("tls_untrusted", "tls_expired", "tls_name"):
        return texted  # the certificate's own words first (a proxy may carry them too)
    if typed is not None:
        return typed
    if texted is not None:
        return texted
    if (text or "").strip().lower() in _WORDS:  # a one-word step detail ("refused", "timeout")
        return _WORDS[(text or "").strip().lower()]
    if cls in _CODES:
        return _CODES[cls]
    if cls in ("unreachable", "refused") or any(m in low for m in UNREACHABLE):
        return "connect"
    if any(isinstance(e, OSError | httpx.TransportError) for e in chain):
        return "connect"
    return None


def classify(text: str, exc: BaseException | None = None) -> str:
    """The AWS classifier's contract (`netmon.aws.errors.network_cause`): always one of
    `NETWORK_CAUSES` (the default is `connect`)."""
    return aws_cause(cause_of(text, exc) or "connect")


def aws_cause(cause: str) -> str:
    """A cause of this module as one of the AWS classes (`NETWORK_CAUSES`)."""
    return "tls_untrusted" if cause in ("tls_expired", "tls_name") else cause


# short plain causes (English; the client has en / he: net.cause.<cause>)
CAUSE_TEXTS: dict[str, str] = {
    "tls_untrusted": "the server's certificate is not trusted",
    "tls_expired": "the server's certificate has expired",
    "tls_name": "the server's certificate is for another name",
    "tls": "the secure connection (TLS) failed",
    "proxy": "the proxy refused or failed the connection",
    "dns": "the name does not resolve (DNS)",
    "refused": "the connection was refused",
    "timeout": "no answer in time (timeout)",
    "connect": "the server could not be reached",
}

# the "What to check" hint of each cause (net.hint.<code>)
CAUSE_HINTS: dict[str, str] = {
    "tls_untrusted": "net_tls_ca",
    "tls_expired": "net_tls_expired",
    "tls_name": "net_tls_name",
    "tls": "net_tls",
    "proxy": "net_proxy",
    "dns": "net_dns",
    "refused": "net_refused",
    "timeout": "net_timeout",
    "connect": "net_connect",
}

HINT_TEXTS: dict[str, str] = {
    "net_tls_ca": (
        "The server's certificate is not trusted by NetworkMonitor: it is self-signed, issued by "
        "your organization's own CA, or re-signed by a TLS-inspecting proxy or firewall. Put that "
        "root CA (PEM / .crt) in deploy/certs (the container reads it from /etc/netmon/certs) or "
        "name the file in NETMON_EXTRA_CA_FILE, then restart NetworkMonitor; on Windows without "
        "Docker, a CA in the Windows certificate store is trusted already. Where the connection "
        "has its own CA or certificate pin setting, that works too."
    ),
    "net_tls_expired": (
        "The server's certificate has expired, or the NetworkMonitor server's clock is wrong: "
        "renew the certificate on the server and check the clock (NTP)."
    ),
    "net_tls_name": (
        "The server's certificate is not issued for the address used: connect by the name the "
        "certificate names, or reissue the certificate with this name."
    ),
    "net_tls": (
        "The secure connection could not be set up: check that the port speaks TLS (not plain "
        "text), that the server allows TLS 1.2 or later, and that no proxy or firewall cuts the "
        "connection."
    ),
    "net_proxy": (
        "The proxy refused or could not open the connection: check the proxy address and that "
        "its allow-list includes this server."
    ),
    "net_dns": (
        "The name does not resolve on the NetworkMonitor server: check the spelling and the "
        "server's DNS servers (in Docker, the container's DNS), or use the IP address."
    ),
    "net_refused": (
        "The server answered, but nothing accepts connections on this port: check that the "
        "service is running and listening, and that the port is right."
    ),
    "net_timeout": (
        "The server did not answer in time: check that it is up and that firewalls between "
        "NetworkMonitor and it allow this port."
    ),
    "net_connect": (
        "The server could not be reached: check the address, the network route and the firewalls "
        "between NetworkMonitor and it."
    ),
}
HINT_CODES = tuple(HINT_TEXTS)


def _clean_host(host: Any) -> str | None:
    """A host name only: a URL gives its host name (never user info, port, path or query)."""
    if host in (None, ""):
        return None
    h = str(host).strip()
    if "://" in h:
        h = host_of_url(h) or ""
    h = h.rsplit("@", 1)[-1].split("/", 1)[0].split("?", 1)[0]
    return h[:253] or None


def hints(cause: str | None, *, host: Any = None, port: Any = None) -> list[dict[str, Any]]:
    """The "What to check" hints of a cause (`[]` for None / an unknown cause)."""
    code = CAUSE_HINTS.get(cause or "")
    if code is None:
        return []
    values: dict[str, str] = {}
    h = _clean_host(host)
    if h:
        values["host"] = h
    if port not in (None, ""):
        values["port"] = str(port)
    return [{"code": code, "text": HINT_TEXTS[code], "values": values}]


def describe(
    text: str | None = None,
    exc: BaseException | None = None,
    *,
    host: Any = None,
    port: Any = None,
    step: str | None = None,
    cls: str | None = None,
) -> dict[str, Any] | None:
    """`{"cause", "cause_text", "hints"}` of a connection failure, or None."""
    cause = cause_of(text, exc, step=step, cls=cls)
    if cause is None:
        return None
    return {
        "cause": cause,
        "cause_text": CAUSE_TEXTS[cause],
        "hints": hints(cause, host=host, port=port),
    }


def fields(
    text: str | None = None,
    exc: BaseException | None = None,
    **kw: Any,
) -> dict[str, Any]:
    """The additive fields `cause` and `hints` (None and `[]` when it is no connection failure)."""
    d = describe(text, exc, **kw)
    return {"cause": d["cause"], "hints": d["hints"]} if d else {"cause": None, "hints": []}


# a message that already says the cause plainly gets nothing appended
_PLAIN = {"refused": ("refused",), "timeout": ("timed out", "timeout", "no answer")}


def with_cause(message: str, exc: BaseException | None = None, *, text: str | None = None) -> str:
    """A raw exception text + " — " + the short plain cause. Unchanged when no cause is known,
    when the message already says it plainly ("refused", "timed out"), or for the generic
    `connect` cause without an unreachable marker (a protocol error is no connection failure)."""
    src = text if text is not None else message
    cause = cause_of(src, exc)
    if cause is None:
        return message
    low = message.lower()
    if any(w in low for w in _PLAIN.get(cause, ())):
        return message
    if cause == "connect" and not any(m in _text_of(src, exc) for m in UNREACHABLE):
        return message
    suffix = CAUSE_TEXTS[cause]
    if message.endswith(suffix):
        return message
    return f"{message} — {suffix}"


def strip_cause(message: str) -> str:
    """`message` without a cause `with_cause` appended."""
    for s in CAUSE_TEXTS.values():
        if message.endswith(f" — {s}"):
            return message[: -len(s) - 3]
    return message


def annotate_step(step: dict[str, Any], *, host: Any = None, port: Any = None) -> str | None:
    """Adds `cause` and `hints` to a failed Test step (`{step, ok, detail, …}`) whose detail is a
    connection failure; returns the cause. A passed step, or one with a cause already, is left
    as it is."""
    if step.get("ok") or "cause" in step:
        return step.get("cause")
    d = describe(
        str(step.get("detail") or ""),
        host=host,
        port=port,
        step=str(step.get("step") or "") or None,
        cls=step.get("error_class") or step.get("reason"),
    )
    if d is None:
        return None
    step["cause"] = d["cause"]
    step["hints"] = d["hints"]
    return d["cause"]


def annotate_steps(steps: Any, *, host: Any = None, port: Any = None) -> dict[str, Any] | None:
    """`annotate_step` on the first failed step of a Test's steps (the later ones did not run);
    returns that step when it is a connection failure, else None."""
    for st in steps or []:
        if isinstance(st, dict) and not st.get("ok", True):
            return st if annotate_step(st, host=host, port=port) else None
    return None


def error_extra(
    exc: BaseException | None = None,
    text: str | None = None,
    *,
    host: Any = None,
    port: Any = None,
) -> dict[str, Any]:
    """`{"cause", "hints"}` for an API error object (`ApiError.extra`), or `{}` when the
    failure is not a connection failure."""
    d = describe(text, exc, host=host, port=port)
    return {"cause": d["cause"], "hints": d["hints"]} if d else {}


def host_of_url(url: Any) -> str | None:
    """The host name of a URL (never its user info, path or query)."""
    if not isinstance(url, str) or "://" not in url:
        return None
    from urllib.parse import urlsplit

    try:
        return urlsplit(url.strip()).hostname
    except ValueError:
        return None
