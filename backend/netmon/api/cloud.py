"""[1.10] AWS inventory API (feature `cloud_inventory`; api.md § [4] "Cloud inventory").

Every route answers `409 feature_disabled` while the feature is OFF (after authentication).
Reads are for every signed-in user; writes are admin and session only (API tokens refused),
audited as `aws_account.create / update / delete` without the ExternalId."""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Page, SessionUser, Viewer
from netmon.api.errors import ApiError
from netmon.aws import connections as conns
from netmon.cloud import accounts as accts
from netmon.cloud import inventory, lookup, project, testacct
from netmon.cloud.graph import Res, structure_graph
from netmon.cloud.lookup import norm_ip
from netmon.models import Device
from netmon.schemas.cloud import (
    ACCOUNT_ID,
    AwsAccountIn,
    AwsAccountPatch,
    CloudDeviceApproveIn,
    CloudLookupIn,
    CloudRefreshIn,
    CloudTestIn,
)
from netmon.services import audit
from netmon.services import settings as settings_svc
from netmon.services.features import feature_disabled
from netmon.services.serialize import iso, page

router = APIRouter(dependencies=[Depends(feature_disabled("cloud_inventory"))])
ResourceType = Literal[tuple(project.RESOURCE_TYPES)]  # type: ignore[valid-type]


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


@router.post("/api/cloud/refresh", status_code=202)
async def refresh(body: CloudRefreshIn, _: Admin, __: SessionUser, rt: RT, session: DB) -> dict:
    """An admin's "refresh now" (api.md: `{"account_id": null}` = every enabled account; one
    account is refreshed even when switched off — the admin asked). Queued for the collector's
    next pass; `409 conflict` while a refresh runs."""
    if rt.cloud.running is not None:
        raise ApiError(409, "conflict", "An inventory refresh is running")
    rows = await accts.list_rows(session)
    if body.account_id is None:
        ids = [r["id"] for r in rows if r["enabled"]]
    else:
        ids = [r["id"] for r in rows if r["account_id"] == body.account_id]
        if not ids:
            raise ApiError(404, "not_found", "AWS account not found")
    for i in ids:
        rt.cloud.request(int(i))
    return {"started": bool(ids)}


@router.get("/api/cloud/status")
async def status(_: Viewer, rt: RT, session: DB) -> dict:
    """The inventory's state: live resources per type; per account its last refresh, its error
    code and per region the calls that failed or were truncated."""
    counts = {
        str(t): int(n)
        for t, n in (
            await session.execute(
                text(
                    "SELECT type, count(*) FROM cloud_resources WHERE deleted_at IS NULL "
                    "GROUP BY type ORDER BY type"
                )
            )
        ).all()
    }
    rows = await accts.list_rows(session)
    interval = int(await settings_svc.get(session, "cloud_inventory_interval_min"))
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


# ---------------------------------------------------------------- [1.10 M7] reads
_RES_SELECT = (  # [1.11 stage I] generic columns; the 1.10 names stay in the answer
    "SELECT id, provider, account_id, location AS region, type, resource_id, parent_id, "
    "network AS vpc_id, name, cidrs::text[] AS cidrs, state, data, first_seen, last_seen, "
    "deleted_at FROM cloud_resources"
)


def _resource_out(m: Any) -> dict[str, Any]:
    data = m["data"]
    return {
        "id": int(m["id"]),
        "provider": m["provider"],  # [1.11 stage I]
        "account_id": str(m["account_id"]),
        "location": m["region"],  # [1.11 stage I] the generic name of `region`
        "network": m["vpc_id"],  # [1.11 stage I] the generic name of `vpc_id`
        "region": m["region"],
        "type": m["type"],
        "resource_id": m["resource_id"],
        "parent_id": m["parent_id"],
        "vpc_id": m["vpc_id"],
        "name": m["name"],
        "cidrs": list(m["cidrs"] or []),
        "state": m["state"],
        "data": json.loads(data) if isinstance(data, str) else (data or {}),
        "first_seen": iso(m["first_seen"]),
        "last_seen": iso(m["last_seen"]),
        "deleted_at": iso(m["deleted_at"]) if m["deleted_at"] else None,
    }


@router.get("/api/cloud/resources")
async def resources(
    _: Viewer,
    session: DB,
    pg: Page,
    type: Annotated[ResourceType | None, Query()] = None,  # noqa: A002 — the contract's name
    account_id: Annotated[str | None, Query(pattern=ACCOUNT_ID)] = None,
    region: Annotated[str | None, Query(max_length=32)] = None,
    vpc_id: Annotated[str | None, Query(max_length=32)] = None,
    q: Annotated[str | None, Query(max_length=256)] = None,
    include_deleted: bool = False,
    location: Annotated[str | None, Query(max_length=32)] = None,  # [1.11 stage I] = region
    network: Annotated[str | None, Query(max_length=64)] = None,  # [1.11 stage I] = vpc_id
) -> dict[str, Any]:
    """A page of inventory rows (api.md `AwsResource`), by type, account, region, name."""
    where = ["TRUE"]
    params: dict[str, Any] = {}
    for col, val in (("type", type), ("account_id", account_id),
                     ("location", location or region), ("network", network or vpc_id)):  # fmt: skip
        if val is not None:
            where.append(f"{col} = :{col}")
            params[col] = val
    if not include_deleted:
        where.append("deleted_at IS NULL")
    if q:
        where.append(
            "(name ILIKE :q ESCAPE '\\' OR resource_id ILIKE :q ESCAPE '\\' "
            "OR array_to_string(cidrs::text[], ' ') ILIKE :q ESCAPE '\\')"
        )
        params["q"] = "%" + _like(q.strip()) + "%"
    cond = " AND ".join(where)
    total = int(
        (await session.execute(text(f"SELECT count(*) FROM cloud_resources WHERE {cond}"), params))
        .scalar_one()
    )  # fmt: skip
    rows = await session.execute(
        text(
            f"{_RES_SELECT} WHERE {cond} ORDER BY type, account_id, location, "
            "name NULLS LAST, resource_id LIMIT :lim OFFSET :off"
        ),
        {**params, "lim": pg.page_size, "off": pg.offset},
    )
    items = [_resource_out(m) for m in rows.mappings()]
    return page(items, total, pg.page, pg.page_size)


def _like(v: str) -> str:
    return v.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.get("/api/cloud/resources/{res_id}")
async def resource(res_id: int, _: Viewer, session: DB) -> dict[str, Any]:
    """One row, its live children (same account and region) and its last 20 changes. `flows`
    is null: the traffic of a resource belongs to the flow views (`/api/flows`, scope cloud)."""
    m = (
        (await session.execute(text(f"{_RES_SELECT} WHERE id = :i"), {"i": res_id}))
        .mappings()
        .first()
    )
    if m is None:
        raise ApiError(404, "not_found", "AWS resource not found")
    out = _resource_out(m)
    key = {"a": out["account_id"], "r": out["region"], "rid": out["resource_id"]}
    kids = await session.execute(
        text(
            f"{_RES_SELECT} WHERE account_id = :a AND location = :r AND parent_id = :rid "
            "AND deleted_at IS NULL ORDER BY type, name NULLS LAST, resource_id"
        ),
        key,
    )
    changes = await session.execute(
        text(
            "SELECT time, kind, change FROM cloud_resource_changes WHERE account_id = :a "
            "AND location = :r AND type = :t AND resource_id = :rid ORDER BY time DESC, id DESC "
            "LIMIT 20"
        ),
        {**key, "t": out["type"]},
    )
    out["children"] = [_resource_out(k) for k in kids.mappings()]
    out["changes"] = [
        {"time": iso(c["time"]), "kind": c["kind"], "change": _json(c["change"])}
        for c in changes.mappings()
    ]
    out["flows"] = None
    return out


def _json(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


@router.get("/api/cloud/graph")
async def graph(
    _: Viewer,
    session: DB,
    level: Annotated[Literal["structure", "overlay", "flow_only"], Query()] = "structure",
    account_id: Annotated[str | None, Query(pattern=ACCOUNT_ID)] = None,
    region: Annotated[str | None, Query(max_length=32)] = None,
    vpc_id: Annotated[str | None, Query(max_length=32)] = None,
    expand: Annotated[list[str] | None, Query()] = None,
) -> dict[str, Any]:
    """The level-1 cloud map (architecture § 15.2.5; docs/dev/aws-inventory-1.10.md deviation
    3). The traffic levels belong to the flow-log part: `422 unsupported_option` here."""
    if level != "structure":
        raise ApiError(
            422, "unsupported_option", "Only the structure level is served by the inventory",
            [{"loc": ["query", "level"], "msg": "structure"}],
        )  # fmt: skip
    where = ["deleted_at IS NULL"]
    params: dict[str, Any] = {}
    for col, val in (("account_id", account_id), ("location", region)):
        if val is not None:
            where.append(f"{col} = :{col}")
            params[col] = val
    if vpc_id is not None:
        # the VPC, its contents and the account-level objects attached to it (TGW, peering)
        where.append("(network = :vpc OR resource_id = :vpc OR network IS NULL)")
        params["vpc"] = vpc_id
    rows = await session.execute(
        text(f"{_RES_SELECT} WHERE {' AND '.join(where)} ORDER BY id"), params
    )
    res = [
        Res(int(m["id"]), str(m["account_id"]), m["region"], m["type"], m["resource_id"],
            m["parent_id"], m["vpc_id"], m["name"], m["state"], _json(m["data"]) or {})
        for m in rows.mappings()
    ]  # fmt: skip
    acct_rows = await accts.list_rows(session)
    names = {str(r["account_id"]): r["name"] for r in acct_rows}
    g = structure_graph(res, expand=expand or (), account_names=names)
    stale = []
    for r in acct_rows:
        for reg, st in ((r.get("status") or {}).get("regions") or {}).items():
            if not st.get("ok", True):
                stale.append(f"{r['account_id']}:{reg}")
    return {**g, "level": "structure", "stale_regions": sorted(stale)}


@router.get("/api/cloud/changes")
async def changes(
    _: Viewer,
    session: DB,
    since: datetime | None = None,
    type: Annotated[ResourceType | None, Query()] = None,  # noqa: A002 — the contract's name
    resource_id: Annotated[str | None, Query(max_length=255)] = None,
    account_id: Annotated[str | None, Query(pattern=ACCOUNT_ID)] = None,
    kind: Annotated[Literal["created", "updated", "deleted"] | None, Query()] = None,
    cursor: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> dict[str, Any]:
    """Change records, newest first, cursor-paged (`next_cursor` = the last id read)."""
    where = ["TRUE"]
    params: dict[str, Any] = {"lim": limit + 1}
    if since is not None:
        where.append("time >= :since")
        params["since"] = since
    for col, val in (("type", type), ("resource_id", resource_id), ("account_id", account_id),
                     ("kind", kind)):  # fmt: skip
        if val is not None:
            where.append(f"{col} = :{col}")
            params[col] = val
    if cursor:
        if not cursor.isdigit():
            raise ApiError(422, "validation_error", "Invalid cursor",
                           [{"loc": ["query", "cursor"], "msg": "invalid"}])  # fmt: skip
        where.append("id < :cur")
        params["cur"] = int(cursor)
    rows = (
        (
            await session.execute(
                text(
                    "SELECT id, time, provider, account_id, location AS region, type, "
                    "resource_id, network AS vpc_id, name, kind, change FROM "
                    f"cloud_resource_changes WHERE {' AND '.join(where)} "
                    "ORDER BY id DESC LIMIT :lim"
                ),
                params,
            )
        )
        .mappings()
        .all()
    )
    more = len(rows) > limit
    rows = rows[:limit]
    items = [
        {"id": int(r["id"]), "time": iso(r["time"]), "account_id": str(r["account_id"]),
         "provider": r["provider"], "location": r["region"], "network": r["vpc_id"],
         "region": r["region"], "type": r["type"], "resource_id": r["resource_id"],
         "vpc_id": r["vpc_id"], "name": r["name"], "kind": r["kind"],
         "change": _json(r["change"])}
        for r in rows
    ]  # fmt: skip
    return {"items": items, "next_cursor": str(items[-1]["id"]) if more and items else None}


def _ref_out(ref: Any) -> dict[str, Any]:
    d = dataclasses.asdict(ref)
    d["deleted_at"] = iso(ref.deleted_at) if ref.deleted_at else None
    return d


@router.get("/api/cloud/ip/{ip}")
async def ip_lookup(ip: str, _: Viewer, rt: RT) -> dict[str, Any]:
    """What the inventory knows of one address (live ENIs first, then the deleted ones still
    kept). `404` when nothing is known."""
    addr = norm_ip(ip)
    if not addr:
        raise ApiError(422, "validation_error", "Not an IP address",
                       [{"loc": ["path", "ip"], "msg": "not an IP address"}])  # fmt: skip
    got = await lookup.DbLookup(rt).resolve_ips([addr])
    ref = got.get(addr)
    if ref is None:
        raise ApiError(404, "not_found", "No AWS resource has this address")
    return {**_ref_out(ref), "kind": ref.ip_kind, "site": None, "named_cidr": None}


@router.post("/api/cloud/lookup")
async def batch_lookup(body: CloudLookupIn, _: Viewer, rt: RT) -> dict[str, Any]:
    """The flow views' batch lookup: addresses → CloudRef, resource or account ids → names.
    Unknown keys are absent; a bad address is simply unknown."""
    lk = lookup.DbLookup(rt)
    ips = [a for a in (norm_ip(i) for i in body.ips) if a]
    refs = await lk.resolve_ips(ips, vpc_id=body.vpc_id, account_id=body.account_id)
    names = await lk.names(body.ids) if body.ids else {}
    return {"ips": {str(k): _ref_out(v) for k, v in refs.items()}, "names": names}


# ---------------------------------------------------------------- [1.10] Test, expected policy
async def test_account(
    body: CloudTestIn, user: Admin, __: SessionUser, rt: RT, session: DB
) -> dict[str, Any]:
    """The account Test (read-only). A saved account's last result is kept in `last_test`
    (`ok`, time, user, error code, identity account, refused actions — never a secret)."""
    if not rt.aws.tests.allow(user.id):
        raise ApiError(429, "rate_limited", "Too many tests; try again in a few minutes")
    row = await _or_404(session, body.account_id) if body.account_id is not None else None
    if row is None and body.account is None:
        raise ApiError(422, "validation_error", "account_id or account is required",
                       [{"loc": ["body", "account"], "msg": "required"}])  # fmt: skip
    fields = body.account.changes() if body.account is not None else {}
    base: dict[str, Any] = dict(row) if row else {
        "account_id": "", "name": "", "connection_id": None, "access": {"mode": "direct"},
        "regions": [], "all_regions": False, "enabled": True, "device_id": None,
    }  # fmt: skip
    if "access" in fields:
        new_access = conns.normalize_access(fields["access"] or {})
        old = (row or {}).get("access") or {}
        sent = (
            body.account.access.model_fields_set if body.account and body.account.access else set()
        )
        if (new_access["mode"] == "assume_role" and new_access["external_id"] is None
                and old.get("mode") == "assume_role"
                and new_access["role_arn"] == old.get("role_arn")
                and "external_id" not in sent):  # fmt: skip
            new_access["external_id"] = old.get("external_id")  # write-only: kept
        fields["access"] = new_access
    acct = {**base, **fields}
    acct["account_id"] = str(acct.get("account_id") or "").strip()
    conn_row = await conns.resolve(session, acct.get("connection_id"))
    result = await testacct.run_test(
        rt, acct, conn_row, test_mode=bool(getattr(rt.settings, "netmon_test_mode", False))
    )
    if row is not None and not fields:
        ident = result.get("hop_identity") or result.get("identity") or {}
        last = {
            "ok": bool(result["ok"]),
            "at": iso(rt.clock.now()),
            "by": user.username,
            "error_code": (result.get("error") or {}).get("code"),
            "account": ident.get("account"),
            "missing": result.get("missing") or [],
        }
        await session.execute(
            text("UPDATE cloud_accounts SET last_test = CAST(:t AS jsonb) WHERE id = :i"),
            {"t": json.dumps(last), "i": row["id"]},
        )
        await session.commit()
    return result


@router.get("/api/cloud/policy")
async def expected_policy(_: Viewer) -> dict[str, Any]:
    """The identity policy the inventory needs (exactly the actions it calls)."""
    return {"actions": project.required_actions(), "policy": testacct.expected_policy()}


# ---------------------------------------------------------------- [1.11 stage I] H12 devices
async def _cloud_device(session: Any, cid: int, *, lock: bool = False) -> dict[str, Any]:
    row = (
        (
            await session.execute(
                text("SELECT * FROM cloud_devices WHERE id = :i" + (" FOR UPDATE" if lock else "")),
                {"i": cid},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ApiError(404, "not_found", "Cloud device not found")
    return dict(row)


async def _device_names(session: Any, rows: list[Any]) -> dict[int, str]:
    ids = {int(r["device_id"]) for r in rows if r["device_id"] is not None}
    for r in rows:
        ids |= {int(c) for c in (r["candidates"] or [])}
    if not ids:
        return {}
    res = await session.execute(
        text("SELECT id, name FROM devices WHERE id = ANY(:i)"), {"i": sorted(ids)}
    )
    return {int(i): n for i, n in res}


def _cd_out(r: Any, names: dict[int, str]) -> dict[str, Any]:
    from netmon.cloud import devices as cdev

    out = cdev.row_out(r, names)
    for k in ("first_seen", "last_seen", "decided_at"):
        out[k] = iso(out[k]) if out[k] is not None else None
    return out


@router.get("/api/cloud/devices")
async def cloud_devices(
    _: Admin,
    session: DB,
    pg: Page,
    link: Literal["created", "joined", "pending"] | None = None,
) -> dict[str, Any]:
    """The cloud machines / gateways in the device list (H12) and the matches to approve
    (`link=pending`). `enabled` is the setting `cloud_inventory_devices_enabled`."""
    from netmon.cloud import devices as cdev

    where, params = ("WHERE link = :k", {"k": link}) if link else ("", {})
    total = int(
        (await session.execute(text(f"SELECT count(*) FROM cloud_devices {where}"), params))  # noqa: S608
        .scalar_one()
    )
    rows = (
        (
            await session.execute(
                text(
                    f"SELECT * FROM cloud_devices {where} ORDER BY (link = 'pending') DESC, "  # noqa: S608
                    "provider, account_id, location, type, resource_id LIMIT :lim OFFSET :off"
                ),
                {**params, "lim": pg.page_size, "off": pg.offset},
            )
        )
        .mappings()
        .all()
    )
    names = await _device_names(session, rows)
    pending = int(
        (
            await session.execute(text("SELECT count(*) FROM cloud_devices WHERE link = 'pending'"))
        ).scalar_one()
    )
    return {
        "enabled": await cdev.enabled(session),
        "pending": pending,
        **page([_cd_out(r, names) for r in rows], total, pg.page, pg.page_size),
    }


@router.get("/api/cloud/device-links/{device_id}")
async def cloud_device_links(device_id: int, _: Viewer, session: DB) -> dict[str, Any]:
    """[1.11 cloud fixes] D: the cloud resources linked to one device (H12 `created` / `joined`
    rows) for the device page: provider, type, id, name, account (with the name typed on the
    Accounts form), location, last seen, gone. Empty `items` when the device has none."""
    rows = (
        (
            await session.execute(
                text(
                    "SELECT c.provider, c.account_id, a.name AS account_name, c.location, c.type, "
                    "c.resource_id, c.name, c.link, c.gone_at, c.first_seen, c.last_seen "
                    "FROM cloud_devices c LEFT JOIN cloud_accounts a ON a.provider = c.provider "
                    "AND a.account_id = c.account_id WHERE c.device_id = :d "
                    "ORDER BY c.provider, c.account_id, c.location, c.type, c.resource_id"
                ),
                {"d": device_id},
            )
        )
        .mappings()
        .all()
    )
    return {
        "items": [
            {
                "provider": r["provider"],
                "account_id": r["account_id"],
                "account_name": r["account_name"],
                "location": r["location"],
                "type": r["type"],
                "resource_id": r["resource_id"],
                "name": r["name"],
                "link": r["link"],
                "gone": r["gone_at"] is not None,
                "first_seen": iso(r["first_seen"]),
                "last_seen": iso(r["last_seen"]),
            }
            for r in rows
        ]
    }


@router.post("/api/cloud/devices/{cid}/approve")
async def approve_cloud_device(
    cid: int, body: CloudDeviceApproveIn, user: Admin, __: SessionUser, session: DB, ctx: Audit
) -> dict[str, Any]:
    """A pending match joins the chosen candidate device (no sensor is created or changed)."""
    row = await _cloud_device(session, cid, lock=True)
    if row["link"] != "pending":
        raise ApiError(409, "conflict", "This cloud device is not waiting for a decision")
    if body.device_id not in (row["candidates"] or []):
        raise ApiError(
            422, "validation_error", "Request validation failed",
            [{"loc": ["body", "device_id"], "msg": "not one of the candidates"}],
        )  # fmt: skip
    if await session.get(Device, body.device_id) is None:
        raise ApiError(409, "conflict", "The candidate device no longer exists")
    await session.execute(
        text(
            "UPDATE cloud_devices SET link = 'joined', reason = NULL, device_id = :d, "
            "candidates = '{}', decided_by = :u, decided_at = now() WHERE id = :i"
        ),
        {"d": body.device_id, "u": user.username, "i": cid},
    )
    await audit.record(
        session, ctx, "cloud_device.approve",
        audit.entity("cloud_device", cid, row["resource_id"]),
        {"device_id": [None, body.device_id], "link": ["pending", "joined"]},
    )  # fmt: skip
    await session.commit()
    row = await _cloud_device(session, cid)
    return _cd_out(row, await _device_names(session, [row]))


@router.post("/api/cloud/devices/{cid}/reject")
async def reject_cloud_device(
    cid: int, user: Admin, __: SessionUser, session: DB, ctx: Audit
) -> dict[str, Any]:
    """A pending match is refused: the resource gets a device of its own (no sensor)."""
    from netmon.cloud import devices as cdev

    row = await _cloud_device(session, cid, lock=True)
    if row["link"] != "pending":
        raise ApiError(409, "conflict", "This cloud device is not waiting for a decision")
    dev = await cdev.new_device(session, {**row, "ips": [str(x) for x in row["ips"] or []]})
    await session.execute(
        text(
            "UPDATE cloud_devices SET link = 'created', reason = NULL, device_id = :d, "
            "candidates = '{}', decided_by = :u, decided_at = now() WHERE id = :i"
        ),
        {"d": dev, "u": user.username, "i": cid},
    )
    await audit.record(
        session, ctx, "cloud_device.reject",
        audit.entity("cloud_device", cid, row["resource_id"]),
        {"device_id": [None, dev], "link": ["pending", "created"]},
    )  # fmt: skip
    await session.commit()
    row = await _cloud_device(session, cid)
    return _cd_out(row, await _device_names(session, [row]))
