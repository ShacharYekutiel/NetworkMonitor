"""[1.10] AWS accounts of the inventory (`cloud_accounts`; architecture § 15.2.3, api.md § [4]
"Cloud inventory"). Store, validation and the API shape.

An account names: its 12-digit id, a name, the shared AWS connection it uses (`connection_id`;
null = the default connection) and the consumer access on it (`direct`, `assume_role` with a
role in that account, or `ra_role`), its regions (typed in, or "all enabled regions"), whether
it is enabled, and an optional device its state sensors attach to.

Secrets: the ExternalId of an `assume_role` access is never returned or audited
(`external_id_set` only), as for every consumer of a shared connection."""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import text

from netmon.aws import connections as conns
from netmon.aws import endpoints
from netmon.aws.sts import account_of

ACCOUNT_ID_RE = re.compile(r"^\d{12}$")
COLUMNS = (
    "id, account_id, name, connection_id, access, regions, all_regions, enabled, device_id, "
    "status, last_test, created_at, updated_at"
)


def _json(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


def _row(m: Any) -> dict[str, Any]:
    d = dict(m)
    d["account_id"] = str(d["account_id"]).strip()
    d["access"] = conns.normalize_access(_json(d.get("access")) or {})
    d["regions"] = list(d.get("regions") or [])
    d["status"] = _json(d.get("status")) or {}
    d["last_test"] = _json(d.get("last_test"))
    return d


async def list_rows(session: Any) -> list[dict[str, Any]]:
    rows = await session.execute(text(f"SELECT {COLUMNS} FROM cloud_accounts ORDER BY name, id"))
    return [_row(r) for r in rows.mappings().all()]


async def get_row(session: Any, acct_id: int, *, lock: bool = False) -> dict[str, Any] | None:
    q = f"SELECT {COLUMNS} FROM cloud_accounts WHERE id = :i" + (" FOR UPDATE" if lock else "")
    m = (await session.execute(text(q), {"i": acct_id})).mappings().first()
    return _row(m) if m is not None else None


async def account_id_taken(session: Any, account_id: str, exclude: int | None = None) -> bool:
    q = (
        "SELECT 1 FROM cloud_accounts WHERE account_id = :a "
        "AND (CAST(:x AS integer) IS NULL OR id <> :x)"
    )
    return (await session.execute(text(q), {"a": account_id, "x": exclude})).first() is not None


def validate(fields: dict[str, Any]) -> list[dict[str, Any]]:
    """Field errors of a complete account (create, or the stored row merged with a patch)."""
    errs: list[dict[str, Any]] = []

    def bad(field: str, msg: str) -> None:
        errs.append({"loc": ["body", field], "msg": msg})

    if not ACCOUNT_ID_RE.match(str(fields.get("account_id") or "")):
        bad("account_id", "a 12-digit AWS account id")
    name = str(fields.get("name") or "").strip()
    if not 1 <= len(name) <= 128:
        bad("name", "1-128 characters")
    regions = fields.get("regions") or []
    if not isinstance(regions, list):
        bad("regions", "a list of region names")
    else:
        for i, r in enumerate(regions):
            if not isinstance(r, str) or not endpoints.REGION_RE.match(r):
                errs.append({"loc": ["body", "regions", i], "msg": "not an AWS region name"})
        if len(set(regions)) != len(regions):
            bad("regions", "each region once")
        if not fields.get("all_regions") and not regions:
            bad("regions", "at least one region, or all enabled regions")
    return errs


def access_errors(
    access: dict[str, Any], account_id: str, view: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """The connection's consumer-access rules (`view` = the connection used), plus: a hop's
    role lives in this account."""
    errs = conns.access_errors(access, view)
    role = access.get("role_arn")
    if not errs and role and account_of(role) not in (None, account_id):
        errs.append(
            {"loc": ["body", "access", "role_arn"], "msg": "the role must be in this account"}
        )
    return errs


def account_out(row: dict[str, Any]) -> dict[str, Any]:
    access = row.get("access") or {}
    return {
        "id": row["id"],
        "account_id": row["account_id"],
        "name": row["name"],
        "connection_id": row.get("connection_id"),
        "access": {
            "mode": access.get("mode", "direct"),
            "role_arn": access.get("role_arn"),
            "external_id_set": bool(access.get("external_id")),
        },
        "regions": row.get("regions") or [],
        "all_regions": bool(row.get("all_regions")),
        "enabled": bool(row.get("enabled")),
        "device_id": row.get("device_id"),
        "status": row.get("status") or {},
        "last_test": row.get("last_test"),
    }


def audit_view(row: dict[str, Any]) -> dict[str, Any]:
    """What the audit log may record of an account (never the ExternalId)."""
    out = account_out(row)
    out.pop("status", None)
    out.pop("last_test", None)
    return out


async def insert(session: Any, row: dict[str, Any]) -> dict[str, Any]:
    q = text(
        "INSERT INTO cloud_accounts (account_id, name, connection_id, access, regions, "
        "all_regions, "
        "enabled, device_id) VALUES (:account_id, :name, :connection_id, CAST(:access AS jsonb), "
        ":regions, :all_regions, :enabled, :device_id) RETURNING id"
    )
    new_id = (await session.execute(q, _params(row))).scalar_one()
    out = await get_row(session, int(new_id))
    assert out is not None
    return out


async def update(session: Any, row: dict[str, Any]) -> None:
    q = text(
        "UPDATE cloud_accounts SET account_id = :account_id, name = :name, "
        "connection_id = :connection_id, access = CAST(:access AS jsonb), regions = :regions, "
        "all_regions = :all_regions, enabled = :enabled, device_id = :device_id, "
        "updated_at = now() WHERE id = :id"
    )
    await session.execute(q, {**_params(row), "id": row["id"]})


async def reset_status(session: Any, acct_id: int) -> None:
    """Forget the refresh state (another AWS account: a new baseline)."""
    await session.execute(
        text("UPDATE cloud_accounts SET status = '{}'::jsonb WHERE id = :i"), {"i": acct_id}
    )


async def delete(session: Any, acct_id: int) -> None:
    await session.execute(text("DELETE FROM cloud_accounts WHERE id = :i"), {"i": acct_id})


def _params(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "account_id": row["account_id"],
        "name": str(row["name"]).strip(),
        "connection_id": row.get("connection_id"),
        "access": json.dumps(conns.normalize_access(row.get("access") or {})),
        "regions": list(row.get("regions") or []),
        "all_regions": bool(row.get("all_regions")),
        "enabled": bool(row.get("enabled", True)),
        "device_id": row.get("device_id"),
    }


async def using_connection(session: Any, conn_id: int) -> list[dict[str, Any]]:
    """The accounts that name this connection (for the connection's `used_by`)."""
    rows = await session.execute(
        text("SELECT id, name, access FROM cloud_accounts WHERE connection_id = :c ORDER BY id"),
        {"c": conn_id},
    )
    return [
        {"kind": "cloud_inventory", "id": int(r["id"]), "name": r["name"],
         "access_mode": conns.normalize_access(_json(r["access"]) or {})["mode"]}
        for r in rows.mappings().all()
    ]  # fmt: skip
