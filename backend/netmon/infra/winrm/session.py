"""[infra-S3] S3-01 / S3-02 `WinrmSession`: one per (device, `winrm`) (architecture § IT.8.1 /
IT.8.2 / IT.8.3). Collector code: no database.

- Transport: one httpx client from `tlspin.client` (the credential's TLS rules, the pin checked
  after the handshake and before any byte, the egress guard on every connect, a client
  certificate for `certificate`), `follow_redirects=False`, `trust_env=False`; endpoint
  `<https|http>://<host>:<port>/wsman` (default 5986 / 5985).
- Authentication: `auth.plan` (the credential's `auth` decides; no fallback). A connection-bound
  scheme (Kerberos / NTLM / SSPI) keeps exactly one connection; HTTP bodies are encrypted.
- Protections: `infra_winrm_https_only` and `infra_ntlm_allowed` come from the installation's
  settings in `ExecCtx`: before `open` (`apply_ctx(ctx)`, called by the session pool and the bind
  preview; QA2 S3-02 defect: open used the defaults) and again with each query (`ensure(ctx)`: a
  changed setting rebuilds the client, a stricter one that refuses the credential closes it), or
  with the session (`policy`, the connection test). Nothing given = the defaults (default-deny:
  HTTPS only, no NTLM), never something more permissive.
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
from netmon.infra.winrm import auth, kerberos, wsman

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


def policy_of(ctx: ExecCtx) -> auth.Policy:
    return auth.Policy(
        https_only=bool(getattr(ctx, "winrm_https_only", True)),
        ntlm_allowed=bool(getattr(ctx, "winrm_ntlm_allowed", False)),
    )


class WinrmSession:
    """`policy`: the protections (`infra_winrm_https_only`, `infra_ntlm_allowed`); None = the
    defaults until a query brings the installation's settings (`ensure(ctx)`)."""

    def __init__(self, policy: auth.Policy | None = None) -> None:
        self.device: DeviceRef | None = None
        self.http: httpx.AsyncClient | None = None
        self.client: wsman.WsmanClient | None = None
        self.auth_failed = False  # a 401 / AccessDenied with credentials (F0 back-off)
        self.policy = policy
        self._secret: dict[str, Any] = {}
        self._built_for: auth.Policy | None = None
        self.mechanism: str | None = None
        self.perf_prefetched: dict[str, Any] = {}  # [S3-11] this job's coalesced perf reads
        self._ctx_policy: auth.Policy | None = None  # the installation's, from `apply_ctx`

    @property
    def transport_failure(self) -> tuple[str, str, str] | None:
        """(step, class, message) when the last request did not reach the server (see
        `WsmanClient.transport_failure`); the collector fails such a job at that step."""
        return self.client.transport_failure if self.client is not None else None

    def account_secret(self) -> dict[str, Any]:
        """[S3-04] The credential's account fields (no secret): for the privilege check."""
        return {k: self._secret.get(k) for k in ("auth", "username", "realm")}

    def apply_ctx(self, ctx: ExecCtx) -> None:
        """The installation's protections for the next `open` (session pool / bind preview)."""
        self._ctx_policy = policy_of(ctx)

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        s = dict(secret or {})
        if not s:
            raise CollectFailure("No WinRM credentials", step="auth", cls="no_credentials")
        from netmon import kerberos_conf

        if kerberos_conf.kdc_required_with_sso(s):  # [S3-04] DNS KDC lookup is off under SSO
            cf = CollectFailure(
                "SSO Kerberos is on, so no KDC is looked up in DNS: enter the KDC in the "
                "credential (kdc_required_with_sso)",
                step="auth",
                cls="protocol",
            )
            cf.reason = "kdc_required_with_sso"  # type: ignore[attr-defined]
            raise cf
        self.device = device
        self._secret = s
        self.auth_failed = False
        await self._build(self.policy or self._ctx_policy or auth.Policy())

    async def _build(self, policy: auth.Policy) -> None:
        assert self.device is not None
        try:
            p = auth.plan(self._secret, self.device.host, policy, ident=str(self.device.id))
        except auth.AuthRefused as exc:
            cf = CollectFailure(exc.message, step=exc.step, cls=exc.error_class)
            cf.reason = exc.reason  # type: ignore[attr-defined]  # IT.8.7, for the API's text
            raise cf from None
        except kerberos.KerberosError as exc:
            cf = CollectFailure(exc.message, step="auth", cls="protocol")
            cf.reason = exc.reason  # type: ignore[attr-defined]
            raise cf from None
        await self._close_http()
        kw: dict[str, Any] = {}
        if p.conn is not None:  # connection-bound authentication: keep exactly one connection
            kw["limits"] = httpx.Limits(max_connections=1, max_keepalive_connections=1)
        self.http = tlspin.client(
            self._secret,
            client_cert=p.cert,
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": f"NetworkMonitor/{__version__}"},
            **kw,
        )
        url = f"{p.transport}://{host_for_url(self.device.host)}:{p.port}/wsman"
        self.client = wsman.WsmanClient(
            self.http, url, p.basic, p.secrets, conn=p.conn, encrypt=p.encrypt, headers=p.headers
        )
        self.mechanism = p.conn.mechanism if p.conn is not None else str(self._secret.get("auth"))
        self._built_for = policy

    async def ensure(self, ctx: ExecCtx) -> wsman.WsmanClient:
        """The client under the installation's protections (rebuilt when they differ from the
        ones it was built with); refusals as `wsman.WsmanError` with the IT.8.7 reason."""
        if self.device is None:
            raise wsman.WsmanError("error", "the WinRM session is not open")
        want = self.policy or policy_of(ctx)
        if self.client is None or want != self._built_for:
            try:
                await self._build(want)
            except CollectFailure as exc:
                # a stricter setting that refuses this credential: the session is closed (no
                # client built under the old protections stays usable); the IT.8.7 reason kept
                self.client = None
                self._built_for = None
                await self._close_http()
                raise wsman.WsmanError(
                    "error", str(exc), reason=exc.error_class, step=exc.step
                ) from None
        assert self.client is not None
        return self.client

    async def prepare_job(self, queries: list[Any], ctx: ExecCtx) -> None:
        """Once per job before its queries (F0 sessions hook): [S3-11] perf queries reading the
        same class and instances are read in one enumeration."""
        from netmon.infra.kinds import perf_counter

        self.perf_prefetched = {}
        await perf_counter.prefetch(self, queries, ctx)

    async def _close_http(self) -> None:
        if self.http is not None:
            await self.http.aclose()
        self.http = None
        self.client = None

    async def close(self) -> None:
        await self._close_http()
        self._secret = {}
