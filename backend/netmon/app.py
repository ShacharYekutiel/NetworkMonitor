"""FastAPI application factory: routers, error envelope, guards, SPA."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.datastructures import Headers
from starlette.routing import Match
from starlette.staticfiles import StaticFiles

from netmon import __version__
from netmon.api import (  # [3]
    alerting,
    assistant_chat,  # [3b] ask / conversations (developer B)
    assistant_export,  # [1.8.0] assistant tables as Excel / CSV files
    assistant_features,  # [3b] AI features (developer C)
    assistant_settings,  # [3b]
    audit,
    auth,
    chatack,
    cloud,  # [1.10] AWS inventory (feature cloud_inventory)
    cloud_common,  # [1.11 stage I] one stepped Test and one policy endpoint of the cloud layer
    cloud_connections,  # [4] shared AWS connections
    cloud_traffic,  # [1.10.0] part 2: VPC Flow Logs ([1.11 stage I] cloud traffic logs)
    configbackup,
    conn_profiles,  # [profiles]
    connhealth,  # [idea-S4] connection health (no toggle of its own)
    credential_accounts,  # [idea-S9] shared credential accounts
    dashboard,
    device_incidents,  # [grouping]
    device_kind,  # [1.11 stage B] the one device-kind field
    devices,
    discovery,
    discovery_rules,  # [1.11 stage C] discovery rules of template links
    events,
    find,  # [idea-S2] Find across the system
    flows,
    groups,
    health,
    ingest,
    kiosk,
    ldap,
    maintenance,
    newdev,
    overview,  # [premium]
    ports,
    reports,
    sensor_catalog,  # [1.11 stage B] add sensor by kind
    sensors,
    severity,  # [severity]
    sso,
    syslog_filters,  # [syslog-protection]
    template_links,  # [1.11 stage B] templates by kind, template links, unlink
    template_sync,  # [idea-S5] keep a device template in sync
    templates,
    testclock,
    timeline,
    tokens,
    topology,
    upgrade_report,  # [1.11] the report of the upgrade to 1.11
    ws,
)
from netmon.api import (
    bindings as bindings_api,  # [infra-F0] F0-07a
)
from netmon.api import (
    dashboards as dashboards_api,  # [dash-D1] D1-B9
)
from netmon.api import (
    fewer_toggles as fewer_toggles_api,  # [1.11 stage D]
)
from netmon.api import (
    infra as infra_api,  # [infra-F0] F0-08
)
from netmon.api import (
    infra_clusters as infra_clusters_api,  # [infra-S4]
)
from netmon.api import (
    infra_exchange as infra_exchange_api,  # [infra-S6]
)
from netmon.api import (
    infra_objects as infra_objects_api,  # [infra-S1] S1-05
)
from netmon.api import (
    infra_servers as infra_servers_api,  # [infra-S3]
)
from netmon.api import (
    infra_sets as infra_sets_api,  # [infra-F0] F0-05
)
from netmon.api import (
    infra_sharepoint as infra_sharepoint_api,  # [infra-S7]
)
from netmon.api import (
    infra_sql as infra_sql_api,  # [infra-S5]
)
from netmon.api import (
    infra_storage as infra_storage_api,  # [infra-S2]
)
from netmon.api import (
    infra_vsphere as infra_vsphere_api,  # [infra-S1]
)
from netmon.api import (
    notification_log as notification_log_api,  # [notif-log]
)
from netmon.api import operations as operations_api  # [ops]
from netmon.api import settings as settings_api
from netmon.api import (
    teams as teams_api,  # [teams-T] T-B2
)
from netmon.api import update_check as update_check_api  # [1.10.0] owner item 8
from netmon.api.errors import error_response, install_error_handlers
from netmon.auth.tokens import bearer_from_header, is_barred
from netmon.config import Settings, load_settings
from netmon.runtime import Runtime
from netmon.services import security as security_svc
from netmon.services.auth import (
    LoginLimiter,
    cookie_secure,
    request_is_https,
    set_session_cookie,
)

log = logging.getLogger("netmon.app")

MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
SETUP_EXEMPT_PREFIXES = ("/api/setup", "/api/auth/")
# [3] multipart/form-data uploads; [3b] Roles Anywhere certificate
UPLOAD_PATHS = {"/api/sso/kerberos/keytab"}


def is_upload_path(path: str) -> bool:
    """[4] multipart uploads: the keytab and the Roles Anywhere certificate of a connection
    (`/api/cloud/connections/{id}/cert`, [1.11 stage I]; `/api/aws/...` in 1.10)."""
    if path in UPLOAD_PATHS:
        return True
    parts = path.split("/")
    return (
        len(parts) == 6
        and parts[1:4] == ["api", "cloud", "connections"]
        and parts[4].isdigit()
        and parts[5] == "cert"
    )


SETUP_EXEMPT_PATHS = {"/api/health", "/api/settings/public", "/api/setup"}

PLACEHOLDER = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>NetworkMonitor</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="font-family:sans-serif;max-width:40rem;margin:3rem auto;padding:0 1rem">
<h1>NetworkMonitor</h1>
<p>Frontend not built &mdash; run <code>npm run build</code> in frontend/.</p>
<p>The API is available at <a href="/api/health">/api/health</a>.</p>
</body></html>
"""


# every API router, in matching order (the SPA catch-all is mounted after them)
ROUTERS = (
    health.router,
    auth.router,
    ldap.router,  # [2b-3]
    audit.router,  # [2b-3]
    tokens.router,  # [2b-3]
    groups.router,
    devices.router,
    sensors.router,
    events.router,
    device_incidents.router,  # [grouping]
    dashboard.router,
    dashboards_api.router,  # [dash-D1] 409 feature_disabled while OFF
    teams_api.router,  # [teams-T] 409 feature_disabled while OFF (except /mine)
    # [infra-F0] .. [infra-S6]; [1.11 stage D] no area toggle gates them any more
    bindings_api.router,
    infra_sets_api.router,  # [infra-F0] F0-05 sets and instances
    infra_api.router,  # [infra-F0] F0-08 node credentials, collection state
    infra_vsphere_api.router,  # [infra-S1]
    infra_storage_api.router,  # [infra-S2]
    infra_servers_api.router,  # [infra-S3]
    infra_clusters_api.router,  # [infra-S4]
    # [1.11 stage D] owner H1: no card / page (list, detail) routes; the actions that set up
    # collection (privileges, members, server order, AG device) stay
    infra_sql_api.router,  # [infra-S5]
    infra_exchange_api.router,  # [infra-S6]
    infra_sharepoint_api.router,  # [infra-S7]
    fewer_toggles_api.router,  # [1.11 stage D] protections, risk acceptance, device sections
    infra_objects_api.router,  # [infra-S1] S1-05 the inventory object list (same rule)
    alerting.router,
    notification_log_api.router,  # [notif-log]
    settings_api.router,
    update_check_api.router,  # [1.10.0] owner item 8 (admin; reads stored state only)
    discovery.router,
    conn_profiles.router,  # [profiles] admin only
    credential_accounts.router,  # [idea-S9] admin only
    templates.router,
    maintenance.router,
    topology.router,
    ports.router,
    overview.router,  # [premium] home map
    severity.router,  # [severity] mapping
    syslog_filters.router,  # [syslog-protection] before ingest: /api/syslog/top-talkers
    ingest.router,  # [2b-3]
    flows.router,  # [3]
    configbackup.router,  # [3]
    newdev.router,  # [3]
    sso.router,  # [3]
    reports.router,  # [3]
    kiosk.router,  # [3]
    chatack.router,  # [3]
    assistant_chat.router,  # [3b]
    assistant_export.router,  # [1.8.0]
    assistant_settings.router,  # [3b] connection, test, usage, knowledge
    cloud_connections.router,  # [4] shared AWS connections (PR 4-0a; 1.10.0)
    cloud_traffic.router,  # [1.10.0] part 2: VPC Flow Logs configuration
    cloud.router,  # [1.10] AWS inventory (feature cloud_inventory)
    cloud_common.router,  # [1.11 stage I] POST /api/cloud/test, POST /api/cloud/policy
    find.router,  # [idea-S2] viewer; on while an infra area or cloud_inventory is ON
    connhealth.router,  # [idea-S4] viewer; on while an infra area or cloud_inventory is ON
    template_sync.router,  # [idea-S5] admin only
    upgrade_report.router,  # [1.11] admin only, read-only
    device_kind.router,  # [1.11 stage B] the one device-kind field
    template_links.router,  # [1.11 stage B] viewer reads, admin writes
    sensor_catalog.router,  # [1.11 stage B] admin: add sensor by kind
    discovery_rules.router,  # [1.11 stage C] viewer reads, admin writes
    assistant_features.router,  # [3b] explain, incidents, diffs, digests, drafts
    timeline.router,
    operations_api.router,  # [ops] My operations
    testclock.router,
    ws.router,
)


def _split_host(netloc: str) -> tuple[str, int | None]:
    parts = urlsplit(f"//{netloc}")
    try:
        port = parts.port
    except ValueError:
        port = None
    return (parts.hostname or "").lower(), port


def origin_matches(origin: str, headers: Headers, scheme: str, trust_proxy: bool) -> bool:
    """True when Origin's host:port equals the request Host (or X-Forwarded-Host if trusted).

    A missing port means the default port of the Origin's scheme on both sides (browsers omit
    default ports in both headers)."""
    o = urlsplit(origin)
    if not o.scheme or not o.netloc:
        return False
    default = 443 if o.scheme.lower() in ("https", "wss") else 80
    o_host, o_port = _split_host(o.netloc)
    host_header = headers.get("host", "")
    if trust_proxy and headers.get("x-forwarded-host"):
        host_header = headers["x-forwarded-host"].split(",")[0].strip()
    if not host_header:
        return False
    h_host, h_port = _split_host(host_header)
    return o_host == h_host and (o_port or default) == (h_port or default)


def _setup_exempt(path: str) -> bool:
    return path in SETUP_EXEMPT_PATHS or path.startswith(SETUP_EXEMPT_PREFIXES)


def create_app(
    settings: Settings | None = None,
    *,
    runtime: Runtime | None = None,
    start_options: dict[str, Any] | None = None,
    manage_runtime: bool = True,
) -> FastAPI:
    settings = settings or load_settings()
    rt = runtime or Runtime(settings)
    opts = start_options or {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if manage_runtime:
            await rt.start(**opts)
        try:
            yield
        finally:
            if manage_runtime:
                await rt.stop()

    app = FastAPI(
        title="NetworkMonitor",
        version=__version__,
        lifespan=lifespan,
        # [1.8.1] /api/docs and /api/openapi.json are served by `_docs` (login required)
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.rt = rt
    # [1.4.1] the address-wide cap follows the setting `login_ip_max_failures`
    app.state.login_limiter = LoginLimiter(
        ip_max=lambda: security_svc.policy_of(rt).login_ip_max_failures,
        # [1.8.1] per user name across addresses: a slowdown, never a lockout
        user_after=lambda: security_svc.policy_of(rt).login_user_slowdown_after,
    )
    # [1.4.1] CSP hash sources of the SPA's own inline bootstrap script (theme before paint)
    try:
        index_html = (settings.frontend_dist / "index.html").read_text(encoding="utf-8")
    except OSError:
        index_html = PLACEHOLDER
    script_hashes = security_svc.inline_script_hashes(index_html)
    # [2b-3] API tokens and Active Directory
    from netmon.auth.ldap import Directory
    from netmon.auth.tokens import InvalidTokenLimiter, UseStamper

    app.state.token_limiter = InvalidTokenLimiter()
    app.state.token_stamper = UseStamper()
    app.state.directory = Directory()
    install_error_handlers(app)

    hsts = security_svc.hsts_value(bool(settings.netmon_hsts_include_subdomains))

    def harden(request: Request, response: Response) -> Response:
        """[1.4.1] Security headers on every response (also the guard's own error answers):
        CSP with `frame-ancestors`, X-Frame-Options, nosniff, Referrer-Policy, and HSTS when
        the request arrived over HTTPS. A header the handler set itself is kept."""
        pol = security_svc.policy_of(rt)
        https = request_is_https(request, rt.settings.netmon_trust_proxy)
        for name, value in security_svc.security_headers(
            pol,
            csp=security_svc.build_csp(pol, script_hashes),
            https=https,
            path=request.url.path,
            hsts=hsts,
        ).items():
            response.headers.setdefault(name, value)
        return response

    @app.middleware("http")
    async def guard(request: Request, call_next: Any) -> Response:
        return harden(request, await _guard(request, call_next))

    # [1.8.1] request body size limit: added last = outermost, before the guard above
    from netmon.util.bodylimit import BodySizeLimit

    app.add_middleware(BodySizeLimit, limit_of=lambda: rt.settings.netmon_max_body_bytes)

    async def _guard(request: Request, call_next: Any) -> Response:
        path = request.url.path
        trust = rt.settings.netmon_trust_proxy
        # [1.8.1] a NUL character in the path or query is never valid input (PostgreSQL text
        # cannot hold it): a clean 400 before any handler runs
        if "\x00" in path or b"%00" in request.scope.get("query_string", b"").lower():
            return error_response(400, "invalid_value", "The request contains a NUL character")
        # [2b-3] API tokens: never on auth/users/tokens; no ambient credential → no CSRF check
        bearer = bearer_from_header(request.headers.get("authorization")) is not None
        if bearer and path.startswith("/api/") and is_barred(path):
            return error_response(403, "forbidden", "API tokens cannot be used on this endpoint")
        if request.method in MUTATING:
            origin = request.headers.get("origin")
            if (
                origin
                and not bearer
                and not origin_matches(origin, request.headers, request.url.scheme, trust)
            ):
                return error_response(403, "forbidden", "Cross-origin request rejected")
            if path.startswith("/api/") and not is_upload_path(path):
                length = request.headers.get("content-length")
                has_body = (length is not None and length.strip() not in ("", "0")) or (
                    "transfer-encoding" in request.headers
                )
                if has_body:
                    ctype = request.headers.get("content-type", "")
                    if ctype.split(";")[0].strip().lower() != "application/json":
                        return error_response(
                            415, "unsupported_media_type", "Content-Type must be application/json"
                        )
        if path.startswith("/api/") and not _setup_exempt(path):
            try:
                if not await rt.has_users():
                    return error_response(403, "setup_required", "Initial setup is required")
            except Exception:  # noqa: BLE001
                log.exception("Setup check failed")
        response: Response = await call_next(request)
        token = getattr(request.state, "renew_token", None)
        if token:
            set_session_cookie(
                response, token, cookie_secure(request, rt.settings.netmon_cookie_secure, trust)
            )
        return response

    for r in ROUTERS:
        app.include_router(r)
    _docs(app)

    _mount_spa(app, settings.frontend_dist)
    return app


def _docs(app: FastAPI) -> None:
    """[1.8.1] The interactive API documentation and the OpenAPI description need a login
    (any role); before 1.8.1 they were public. ReDoc is not served."""
    from fastapi import Depends
    from fastapi.openapi.docs import get_swagger_ui_html

    from netmon.api.deps import current_user

    @app.get("/api/openapi.json", include_in_schema=False)
    async def openapi_json(_: Any = Depends(current_user)) -> JSONResponse:
        return JSONResponse(app.openapi())

    @app.get("/api/docs", include_in_schema=False)
    async def swagger_ui(_: Any = Depends(current_user)) -> HTMLResponse:
        return get_swagger_ui_html(openapi_url="/api/openapi.json", title="NetworkMonitor API")


def _mount_spa(app: FastAPI, dist: Path) -> None:
    index = dist / "index.html"
    has_spa = index.is_file()
    if has_spa and (dist / "assets").is_dir():

        class ImmutableStatic(StaticFiles):
            async def get_response(self, path: str, scope: Any) -> Response:
                resp = await super().get_response(path, scope)
                if resp.status_code == 200:
                    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
                return resp

        app.mount("/assets", ImmutableStatic(directory=dist / "assets"), name="assets")

    dist_resolved = dist.resolve()

    @app.api_route(
        "/{path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        include_in_schema=False,
    )
    async def spa(path: str, request: Request) -> Response:
        if path == "api" or path.startswith("api/"):
            for route in app.router.routes:
                if route is request.scope.get("route"):
                    continue
                match, _ = route.matches({**request.scope, "type": "http"})
                if match == Match.PARTIAL:
                    return error_response(405, "method_not_allowed", "Method not allowed")
            return error_response(404, "not_found", "Not found")
        if request.method not in ("GET", "HEAD"):
            return error_response(405, "method_not_allowed", "Method not allowed")
        if not has_spa:
            return HTMLResponse(PLACEHOLDER, headers={"Cache-Control": "no-cache"})
        if path:
            candidate = (dist / path).resolve()
            try:
                candidate.relative_to(dist_resolved)
                inside = True
            except ValueError:
                inside = False
            if inside and candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
