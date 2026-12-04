"""[infra-S3] S3-01 `WinrmSession`: one per (device, `winrm`) (architecture § IT.8.1 / IT.8.2).
Collector code: no database.

- Transport: one httpx client from `tlspin.client` (the credential's TLS rules, the pin checked
  after the handshake and before any byte, the egress guard on every connect),
  `follow_redirects=False`, `trust_env=False`; endpoint `https://<host>:<port>/wsman` (port from
  the credential, default 5986).
- HTTP (5985) needs Kerberos / NTLM with message encryption (S3-02); until then, and always for
  Basic / certificate, a credential with `transport: http` fails at `connect`.
- Authentication: Basic here (HTTPS only); Negotiate (Kerberos), NTLM, client certificate and
  the service identity arrive with S3-02 (`auth.py`, the only module importing pyspnego) and
  fail at `auth` with `not_installed` until then.
- No command or remote-console resource is ever addressed: the session exposes only the
  read-only `WsmanClient` (`wsman.py`)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

from netmon import __version__
from netmon.infra.collector.interface import CollectFailure, DeviceRef, ExecCtx
from netmon.infra.kinds import tlspin
from netmon.infra.kinds.http_get import host_for_url
from netmon.infra.winrm import wsman

SECRET_FIELDS = ("password", "keytab", "client_key_pem")  # IT.8.3: write-only, sealed


def limits(ctx: ExecCtx, timeout_s: float) -> wsman.Limits:
    """The exchange limits of one query from the installation's settings."""
    return wsman.Limits(
        max_envelope_bytes=int(ctx.winrm_max_envelope_bytes),
        max_elements=int(ctx.winrm_max_elements),
        response_max_bytes=int(ctx.response_max_bytes),
        max_rows=int(ctx.query_max_rows),
        timeout_s=float(timeout_s),
    )


def _auth(secret: Mapping[str, Any]) -> httpx.Auth:
    method = str(secret.get("auth") or "kerberos")
    if method == "basic":
        if not secret.get("username"):
            raise CollectFailure("No WinRM credentials", step="auth", cls="no_credentials")
        return httpx.BasicAuth(str(secret["username"]), str(secret.get("password") or ""))
    raise CollectFailure(
        f"WinRM authentication {method} is not available in this build yet",
        step="auth",
        cls="not_installed",
    )


class WinrmSession:
    def __init__(self) -> None:
        self.device: DeviceRef | None = None
        self.http: httpx.AsyncClient | None = None
        self.client: wsman.WsmanClient | None = None
        self.auth_failed = False  # a 401 / AccessDenied with credentials (F0 back-off)

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        s = dict(secret or {})
        if not s:
            raise CollectFailure("No WinRM credentials", step="auth", cls="no_credentials")
        transport = str(s.get("transport") or "https")
        if transport != "https":
            raise CollectFailure(
                "WinRM over HTTP needs Kerberos or NTLM with message encryption",
                step="connect",
                cls="protocol",
            )
        auth = _auth(s)
        port = int(s.get("port") or wsman.DEFAULT_PORT[transport])
        self.device = device
        self.auth_failed = False
        self.http = tlspin.client(
            s,
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": f"NetworkMonitor/{__version__}"},
        )
        url = f"https://{host_for_url(device.host)}:{port}/wsman"
        self.client = wsman.WsmanClient(
            self.http, url, auth, [str(s[k]) for k in SECRET_FIELDS if s.get(k)]
        )

    async def close(self) -> None:
        if self.http is not None:
            await self.http.aclose()
        self.http = None
        self.client = None
