"""[1.10] The `send(action, params)` of `netmon.cloud.ec2api` over a shared AWS connection.

One sender per (connection view, access, region): the credentials come from the connection's
chain (`rt.aws.chain("aws_inventory:<account>", view, access)` — the caching provider of
architecture § 15.1.5), the request is an EC2 query-protocol POST signed with SigV4 (service
`ec2`), the endpoint is `https://ec2.<region>.amazonaws.com` unless the connection lists an
endpoint override for (`ec2`, region), and the HTTP client is the connection's
(`transport.make_client`: proxy mode, trust bundle, egress guard).

An answer of `ExpiredToken` / `RequestExpired` refreshes the credentials once and retries the
same call. Nothing here logs a request, a response body or a credential."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import Any

import httpx

from netmon.aws import endpoints, sigv4
from netmon.cloud import ec2api

EXPIRED_CODES = frozenset({"ExpiredToken", "RequestExpired", "ExpiredTokenException"})


def ec2_endpoint(view: Mapping[str, Any], region: str) -> str:
    return endpoints.endpoint("ec2", region, view.get("endpoint_overrides"))


def make_send(
    provider: Any,
    http: httpx.AsyncClient,
    region: str,
    endpoint: str,
    *,
    now: Callable[[], datetime] | None = None,
) -> Callable[[str, dict[str, str]], Awaitable[tuple[int, bytes]]]:
    """`send(action, params)` for `ec2api.call`: `params` as `ec2api.params_for` builds them
    (Action and Version included)."""
    url = endpoint.rstrip("/") + "/"
    clock = now or (lambda: datetime.now(UTC))

    async def send(action: str, params: dict[str, str]) -> tuple[int, bytes]:
        rest = {k: v for k, v in params.items() if k not in ("Action", "Version")}
        version = params.get("Version", ec2api.API_VERSION)
        body = sigv4.query_body(action, rest, version=version)
        for attempt in (0, 1):
            creds = await provider.get(force=attempt == 1)
            signed = sigv4.sign_v4(
                "POST",
                url,
                {"Content-Type": sigv4.FORM_CONTENT_TYPE},
                body,
                access_key=creds.access_key_id,
                secret_key=creds.secret_access_key,
                session_token=creds.session_token,
                region=region,
                service="ec2",
                amzdate=sigv4.amz_date(clock()),
            )
            resp = await http.post(url, content=body, headers=signed.headers)
            if attempt == 0 and resp.status_code in (400, 401, 403):
                try:
                    code = ec2api.error_code(ec2api.parse(resp.content))
                except ec2api.XmlError:
                    code = None
                if code in EXPIRED_CODES:
                    continue  # refresh the credentials once, same request
            return resp.status_code, resp.content
        return resp.status_code, resp.content

    return send
