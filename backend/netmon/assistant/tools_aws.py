"""[1.10.0] Read-only assistant tool over the shared AWS connections (api.md § [3b] Tools,
architecture § 15.1.19): `list_cloud_connections`.

Admins only (the connections are admin configuration, `/api/aws/*` is admin-only): another role
gets `feature_disabled`. An explicit projection: name, default, auth mode, region, proxy mode,
the HOSTS of the endpoint overrides, the consumers, the last Test (ok / when / error code / AWS
account), the certificate's validity, the live credential chains. Never a secret, a key, a
certificate body, an ExternalId or a full URL; it calls nothing in AWS (it reads the database
and the in-memory chain status only)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text

from netmon.assistant.tools import (
    Args,
    ToolCtx,
    ToolDef,
    ToolError,
    ToolOutput,
    cap,
    feature_gate,
    register,
)

MAX_ROWS = 50


class NoArgs(Args):
    pass


def _host(url: Any) -> str | None:
    from netmon.assistant.config import endpoint_host

    return endpoint_host(str(url)) if url else None


def _cert(v: dict[str, Any]) -> dict[str, Any] | None:
    from netmon.aws import certs

    if not v.get("ra_cert_pem"):
        return None
    found = certs.load_pem_certs(str(v["ra_cert_pem"]).encode())
    if not found:
        return None
    leaf = found[0]
    return {
        "subject_cn": certs.subject_cn(leaf),
        "not_after": leaf.not_valid_after_utc.isoformat(),
    }


async def list_cloud_connections(ctx: ToolCtx, a: NoArgs) -> ToolOutput:
    from netmon.aws import connections as conns

    if ctx.role != "admin":
        raise ToolError("feature_disabled", "AWS connections are visible to administrators only")
    res = await ctx.session.execute(
        text(
            "SELECT id, name, is_default, auth_mode, region, proxy_mode, proxy_url, "
            "endpoint_overrides, settings, aad_scope, last_test, created_at, updated_at "
            "FROM cloud_connections ORDER BY is_default DESC, lower(name), id LIMIT :n"
        ),
        {"n": MAX_ROWS + 1},
    )
    rows = [conns._row(m) for m in res.mappings()]  # noqa: SLF001 - same row decoding
    aws = getattr(ctx.rt, "aws", None)
    on = bool(ctx.gate.on("assistant"))
    items = []
    for row in rows[:MAX_ROWS]:
        v = conns.view(row)
        last = row.get("last_test") or {}
        items.append(
            {
                "id": int(row["id"]),
                "name": cap(row["name"]),
                "is_default": bool(row["is_default"]),
                "auth_mode": row["auth_mode"],
                "region": row["region"],
                "proxy_mode": row["proxy_mode"],
                "endpoint_overrides": [
                    {
                        "service": o.get("service"),
                        "region": o.get("region"),
                        "host": _host(o.get("url")),
                    }
                    for o in row["endpoint_overrides"]
                    if isinstance(o, dict)
                ],  # fmt: skip
                "used_by": [
                    {"kind": u["kind"], "access_mode": u.get("access_mode")}
                    for u in await conns.used_by(ctx.session, row, assistant_on=on)
                ],
                "last_test": {
                    "ok": last.get("ok"),
                    "at": last.get("at"),
                    "error_code": last.get("error_code"),
                    "account": last.get("account"),
                }
                if last
                else None,
                "certificate": _cert(v) if row["auth_mode"] == "roles_anywhere" else None,
                "chains": [
                    {
                        "consumer": ch["consumer"],
                        "state": ch["state"],
                        "error_code": ch["error_code"],
                    }
                    for ch in (aws.cache.status_for(row["id"]) if aws is not None else [])
                ],  # fmt: skip
            }
        )
    return ToolOutput({"items": items}, len(items), truncated=len(rows) > MAX_ROWS)


register(
    ToolDef(
        "list_cloud_connections",
        "The shared AWS connections (admins only): name, default, auth mode, region, proxy mode, "
        "endpoint override hosts, consumers, last Test result and AWS account, certificate "
        "expiry, credential-chain state. Read-only; never secrets.",
        NoArgs,
        list_cloud_connections,
        gate=feature_gate("assistant"),
        untrusted=("name",),
    )
)
