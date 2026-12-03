from __future__ import annotations

from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import Any

import aiosmtplib
import httpx

from netmon.services.notification_log import note_transport
from netmon.tlsutil import client_ssl_context
from netmon.util import egress
from netmon.util.egress import EgressBlocked


class SmtpError(Exception):
    pass


async def send_email(
    smtp: dict[str, Any],
    to: list[str],
    subject: str,
    text: str,
    html: str | None = None,
    headers: dict[str, str] | None = None,
) -> str:
    """Send one message; returns its Message-ID. [3b] `headers`: extra headers (the AI note
    reply's In-Reply-To / References)."""
    if not smtp.get("host"):
        raise SmtpError("SMTP server is not configured")
    if not smtp.get("from_address"):
        raise SmtpError("SMTP from address is not configured")
    msg = EmailMessage()
    msg["From"] = formataddr((smtp.get("from_name") or "NetworkMonitor", smtp["from_address"]))
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=smtp["from_address"].split("@")[-1] or None)
    for name, value in (headers or {}).items():
        msg[name] = value
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    security = smtp.get("security", "starttls")
    host = str(smtp["host"]).strip()
    port = int(smtp.get("port") or 587)
    try:
        # [1.8.1] egress filter: the server name is resolved once, every address checked and
        # the connection made to the checked address (TLS still verifies `host`)
        sock = await egress.connect_checked_socket(host, port, timeout=20)
    except EgressBlocked as exc:
        raise SmtpError(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise SmtpError(str(exc) or type(exc).__name__) from exc
    except (OSError, TimeoutError) as exc:
        raise SmtpError(str(exc) or type(exc).__name__) from exc
    try:
        await aiosmtplib.send(
            msg,
            hostname=host,
            port=None,
            sock=sock,
            username=smtp.get("username") or None,
            password=smtp.get("password") or None,
            use_tls=security == "ssl",
            start_tls=True if security == "starttls" else False,
            tls_context=client_ssl_context() if security in ("ssl", "starttls") else None,
            timeout=20,
        )
    except (aiosmtplib.SMTPException, OSError, TimeoutError) as exc:
        sock.close()
        raise SmtpError(_describe_failure(exc, port, security)) from exc
    note_transport("250")  # [notif-log] the server accepted the message (2xx after DATA)
    return str(msg["Message-ID"])


def _describe_failure(exc: BaseException, port: int, security: str) -> str:
    """[1.8.1] The socket is connected before aiosmtplib sees it (egress filter), so its
    messages say "port None"; name the real port, and explain a TLS mode mismatch."""
    text = (str(exc) or type(exc).__name__).replace("port None", f"port {port}")
    if "WRONG_VERSION_NUMBER" in text or "wrong version number" in text:
        if security == "ssl":
            hint = (
                "the server does not speak SSL/TLS on this port; use STARTTLS or None "
                "for ports 25/587, or SSL/TLS with port 465"
            )
        else:
            hint = "unexpected TLS mode on this port; check the security setting"
        text = f"{text} ({hint})"
    return text
