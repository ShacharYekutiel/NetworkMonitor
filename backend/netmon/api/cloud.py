"""[1.10] AWS inventory API (feature `aws_inventory`; api.md § [4] "Cloud inventory").

Every route answers `409 feature_disabled` while the feature is OFF (after authentication).
Reads are for every signed-in user; writes are admin and session only (API tokens refused),
audited as `aws_account.create / update / delete` without the ExternalId."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, SessionUser, Viewer
from netmon.api.errors import ApiError
from netmon.aws import connections as conns
from netmon.cloud import accounts as accts
from netmon.cloud import inventory
from netmon.models import Device
from netmon.schemas.cloud import AwsAccountIn, AwsAccountPatch
from netmon.services import audit
from netmon.services import settings as settings_svc
from netmon.services.features import feature_disabled
from netmon.services.serialize import iso

router = APIRouter(dependencies=[Depends(feature_disabled("aws_inventory"))])


def _entity(row: dict[str, Any]) -> Any:
    return audit.entity(
        "aws_account", row.get("id"), f"{row.get('name')} ({row.get('account_id')})"
    )


async def _or_404(session: Any, acct_id: int, *, lock: bool = False) -> dict[str, Any]:
    row = await accts.get_row(session, acct_id, lock=lock)
    if row is None:
        raise ApiError(404, "not_found", "AWS account not found")
    return row


async def _check(session: Any, row: dict[str, Any]) -> None:
    """Field rules, the connection (exists; the access rules on it) and the device."""
    errs = accts.validate(row)
    view = None
    if row.get("connection_id") is not None:
        conn = await conns.get_row(session, int(row["connection_id"]))
        if conn is None:
            errs.append({"loc": ["body", "connection_id"], "msg": "no such AWS connection"})
        else:
            view = conns.view(conn)
    else:
        default = await conns.default_row(session)
        view = conns.view(default) if default is not None else None
    if not errs:
        errs += accts.access_errors(row.get("access") or {}, row["account_id"], view)
    if (
        row.get("device_id") is not None
        and await session.get(Device, int(row["device_id"])) is None
    ):
        errs.append({"loc": ["body", "device_id"], "msg": "no such device"})
    if errs:
        raise ApiError(422, "validation_error", "Invalid AWS account", errs)
    if await accts.account_id_taken(session, row["account_id"], row.get("id")):
        raise ApiError(409, "conflict", "This AWS account is already listed",
                       [{"field": "account_id"}])  # fmt: skip


def _changes(before: dict[str, Any] | None, after: dict[str, Any]) -> dict[str, Any]:
    a = accts.audit_view(after)
    if before is None:
        return {k: [None, v] for k, v in a.items() if k != "id"}
    b = accts.audit_view(before)
    return {k: [b.get(k), v] for k, v in a.items() if k != "id" and b.get(k) != v}


@router.get("/api/cloud/accounts")
async def list_accounts(_: Viewer, session: DB) -> list[dict]:
    return [accts.account_out(r) for r in await accts.list_rows(session)]


@router.get("/api/cloud/accounts/{acct_id}")
async def get_account(acct_id: int, _: Viewer, session: DB) -> dict:
    return accts.account_out(await _or_404(session, acct_id))


@router.post("/api/cloud/accounts", status_code=201)
async def create_account(
    body: AwsAccountIn, _: Admin, __: SessionUser, session: DB, ctx: Audit
) -> dict:
    row = body.model_dump()
    row["account_id"] = row["account_id"].strip()
    row["access"] = conns.normalize_access(row["access"])
    row["id"] = None
    await _check(session, row)
    new = await accts.insert(session, row)
    await audit.record(session, ctx, "aws_account.create", _entity(new), _changes(None, new))
    await session.commit()
    return accts.account_out(new)


@router.patch("/api/cloud/accounts/{acct_id}")
async def patch_account(
    acct_id: int, body: AwsAccountPatch, _: Admin, __: SessionUser, session: DB, ctx: Audit
) -> dict:
    row = await _or_404(session, acct_id, lock=True)
    fields = body.changes()
    if "access" in fields:
        new_access = conns.normalize_access(fields["access"] or {})
        if (
            new_access["mode"] == "assume_role"
            and new_access["external_id"] is None
            and row["access"].get("mode") == "assume_role"
            and new_access["role_arn"] == row["access"].get("role_arn")
            and "external_id" not in (body.access.model_fields_set if body.access else set())
        ):
            new_access["external_id"] = row["access"].get("external_id")  # write-only: kept
        fields["access"] = new_access
    merged = {**row, **fields}
    await _check(session, merged)
    await accts.update(session, merged)
    if merged["account_id"] != row["account_id"]:
        # another AWS account: the old one's inventory and refresh state go
        await inventory.purge_account(session, row["account_id"])
        await accts.reset_status(session, acct_id)
    changes = _changes(row, merged)
    if changes:
        await audit.record(session, ctx, "aws_account.update", _entity(merged), changes)
    await session.commit()
    return accts.account_out(await _or_404(session, acct_id))


@router.delete("/api/cloud/accounts/{acct_id}", status_code=204)
async def delete_account(
    acct_id: int, _: Admin, __: SessionUser, session: DB, ctx: Audit
) -> Response:
    row = await _or_404(session, acct_id, lock=True)
    await accts.delete(session, acct_id)
    await inventory.purge_account(session, row["account_id"])
    await audit.record(session, ctx, "aws_account.delete", _entity(row))
    await session.commit()
    return Response(status_code=204)


@router.post("/api/cloud/accounts/{acct_id}/refresh", status_code=202)
async def refresh_account(acct_id: int, _: Admin, __: SessionUser, rt: RT, session: DB) -> dict:
    """An admin's "refresh now": queued for the collector's next pass (an account switched off
    is refreshed too — the admin asked)."""
    row = await _or_404(session, acct_id)
    rt.cloud.request(int(row["id"]))
    return {"queued": True, "running": rt.cloud.running == row["id"]}


@router.get("/api/cloud/status")
async def status(_: Viewer, rt: RT, session: DB) -> dict:
    """The inventory's state: live resources per type; per account its last refresh, its error
    code and per region the calls that failed or were truncated."""
    counts = {
        str(t): int(n)
        for t, n in (
            await session.execute(
                text(
                    "SELECT type, count(*) FROM aws_resources WHERE deleted_at IS NULL "
                    "GROUP BY type ORDER BY type"
                )
            )
        ).all()
    }
    rows = await accts.list_rows(session)
    interval = int(await settings_svc.get(session, "aws_inventory_interval_min"))
    out = []
    for r in rows:
        st = r.get("status") or {}
        last = st.get("last_refresh")
        nxt = None
        if r["enabled"] and last:
            nxt = iso(inventory._parse(last) + timedelta(minutes=interval))
        out.append(
            {"id": r["id"], "account_id": r["account_id"], "name": r["name"],
             "enabled": r["enabled"], "running": rt.cloud.running == r["id"],
             "queued": r["id"] in rt.cloud.requested, "last_refresh": last,
             "next_refresh": nxt, "status": st}
        )  # fmt: skip
    lasts = [a["last_refresh"] for a in out if a["last_refresh"]]
    return {
        "running": rt.cloud.running is not None,
        "last_refresh": max(lasts) if lasts else None,
        "counts": counts,
        "accounts": out,
    }
