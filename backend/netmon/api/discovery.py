"""[2a] Discovery: profiles, scans, results, import (all admin)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Query, Response
from sqlalchemy import func, select, text

from netmon.api.common import commit_or_conflict, csv_list, flush_or_conflict
from netmon.api.deps import DB, RT, Admin, Audit, Page
from netmon.api.errors import ApiError, conflict, not_found, validation_error
from netmon.discovery import options as opts_mod
from netmon.discovery.importer import import_results, inheritance
from netmon.discovery.runner import EXISTING_DEVICE_SQL, ScanRunningError
from netmon.discovery.serialize import profile_out, result_out, scan_out
from netmon.discovery.targets import TargetError, TooManyHostsError, validate_targets
from netmon.models import DiscoveryProfile, DiscoveryScan, Group, NotificationChannel, User
from netmon.operations.kinds import existing as ops_hooks
from netmon.schemas import (
    DiscoveryProfileCreate,
    DiscoveryProfilePatch,
    DiscoveryScanCreate,
    ImportRequest,
    ScanOptionsIn,
)
from netmon.services import audit, secretbox
from netmon.services import settings as settings_svc
from netmon.services.serialize import now_utc, page
from netmon.templates import registry as template_registry

router = APIRouter()


def like_escape(value: str) -> str:
    """Escape LIKE wildcards so `q` matches literally (used with ESCAPE '\\')."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


DEVICE_CLASSES = (
    "router",
    "switch",
    "access_point",
    "printer",
    "nas",
    "server",
    "workstation",
    "unknown",
)


def _check_targets(targets: list[str]) -> None:
    try:
        validate_targets(targets)
    except TargetError as exc:
        raise validation_error(["body", "targets", exc.index], exc.message) from None
    except TooManyHostsError as exc:
        raise ApiError(
            422,
            "too_many_hosts",
            f"The targets expand to {exc.count} hosts (max {exc.max})",
            [{"count": exc.count, "max": exc.max}],
        ) from None


async def _options(
    session: DB,
    secret_key: str,
    incoming: ScanOptionsIn | None,
    base: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merged options. [profiles] `snmp_profile_ids` / `ssh_profile_ids`: existing profiles
    of the right kind (`FOR SHARE`: a saved discovery profile adds uses); `ssh_credentials`:
    omitted keeps, null removes, an object is merged with the [3] rules (stored encrypted)."""
    from netmon.configbackup.credentials import merge as ssh_merge
    from netmon.services import conn_profiles

    given = incoming.given() if incoming is not None else None
    if given is not None and "ssh_credentials" in given:
        model = given["ssh_credentials"]
        stored = (base or {}).get("ssh_credentials")
        given["ssh_credentials"] = (
            None
            if model is None
            else ssh_merge(
                model,
                stored if isinstance(stored, dict) else None,
                secret_key,
                loc=("body", "options", "ssh_credentials"),
            )
        )
    out = opts_mod.merge_options(given, base)
    if not (out["ping"] or out["snmp"] or out["tcp"]):
        raise validation_error(["body", "options"], "at least one of ping, snmp, tcp must be on")
    for key, kind in (("snmp_profile_ids", "snmp"), ("ssh_profile_ids", "ssh")):
        ids = [int(i) for i in out.get(key) or []]
        await conn_profiles.lock_discovery_ids(session, ids, ["body", "options", key], kind)
    return out


async def _check_group(session: DB, group_id: int) -> None:
    if await session.get(Group, group_id) is None:
        raise validation_error(["body", "group_id"], "group does not exist")


async def _check_channels(session: DB, ids: list[int]) -> None:
    if not ids:
        return
    found = set(
        (
            await session.execute(
                select(NotificationChannel.id).where(NotificationChannel.id.in_(ids))
            )
        ).scalars()
    )
    missing = [i for i in ids if i not in found]
    if missing:
        raise validation_error(["body", "notify_channel_ids"], f"unknown channel id(s): {missing}")


async def _unique_profile_name(session: DB, name: str, exclude: int | None = None) -> None:
    q = select(DiscoveryProfile.id).where(func.lower(DiscoveryProfile.name) == name.lower())
    if exclude is not None:
        q = q.where(DiscoveryProfile.id != exclude)
    if (await session.execute(q)).first():
        raise conflict("name")


def _scan_running(scan_id: int | None) -> ApiError:
    return ApiError(
        409,
        "scan_running",
        "A discovery scan is already running",
        [{"scan_id": scan_id}] if scan_id is not None else None,
    )


async def _scan_json(session: DB, scan: Any) -> dict:
    username = None
    if scan.created_by is not None:
        username = (
            await session.execute(select(User.username).where(User.id == scan.created_by))
        ).scalar_one_or_none()
    return scan_out(scan, username)


async def _started_json(session: DB, runner: Any, scan_id: int) -> dict:
    """The 202 response: the scan as created (it may already have finished meanwhile)."""
    row = runner.last_started
    if row is not None and row.id == scan_id:
        return await _scan_json(session, row)
    return await _scan_json(session, await _get_scan(session, scan_id))


async def _get_scan(session: DB, scan_id: int) -> DiscoveryScan:
    scan = await session.get(DiscoveryScan, scan_id)
    if scan is None:
        raise not_found("Scan")
    await session.refresh(scan)
    return scan


def _host_count(targets: list[str]) -> int | None:
    """[ops] The scan's host count for the operation (None when the targets are invalid: the
    runner then refuses them and the operation is discarded)."""
    try:
        return validate_targets(targets)
    except (TargetError, TooManyHostsError):
        return None


def _runner(rt: RT) -> Any:
    if getattr(rt, "discovery", None) is None:
        raise ApiError(500, "internal_error", "Discovery is not available")
    return rt.discovery


# ---------------------------------------------------------------- profiles
@router.get("/api/discovery/profiles")
async def list_profiles(_: Admin, session: DB, pg: Page) -> dict:
    total = (await session.execute(select(func.count()).select_from(DiscoveryProfile))).scalar_one()
    rows = (
        await session.execute(
            select(DiscoveryProfile)
            .order_by(func.lower(DiscoveryProfile.name), DiscoveryProfile.id)
            .offset(pg.offset)
            .limit(pg.page_size)
        )
    ).scalars()
    return page([profile_out(p) for p in rows], total, pg.page, pg.page_size)


PROFILE_AUDIT_FIELDS = (
    "name",
    "targets",
    "group_id",
    "options",
    "schedule_enabled",
    "schedule_every_hours",
    "notify_new_hosts",
    "notify_channel_ids",
)


def _profile_values(p: DiscoveryProfile) -> dict[str, Any]:
    """[2b-3] Audited fields (credentials inside `options` are redacted by the audit;
    [1.4.2] compared in plaintext, the stored options may be encrypted)."""
    out = {k: getattr(p, k) for k in PROFILE_AUDIT_FIELDS}
    out["options"] = secretbox.open_profile_options(p.id, out["options"])
    return out


def _profile_entity(p: DiscoveryProfile) -> audit.Entity:
    return audit.entity("discovery_profile", p.id, p.name)


@router.post("/api/discovery/profiles", status_code=201)
async def create_profile(
    body: DiscoveryProfileCreate, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    _check_targets(body.targets)
    await _check_group(session, body.group_id)
    channel_ids = list(dict.fromkeys(body.notify_channel_ids))
    await _check_channels(session, channel_ids)
    options = await _options(session, rt.secret_key, body.options, None)
    name = body.name.strip()
    await _unique_profile_name(session, name)
    p = DiscoveryProfile(
        name=name,
        targets=[t.strip() for t in body.targets],
        group_id=body.group_id,
        options=secretbox.strip_fields(options, secretbox.DISCOVERY_OPTION_FIELDS),
        schedule_enabled=body.schedule_enabled,
        schedule_every_hours=body.schedule_every_hours,
        notify_new_hosts=body.notify_new_hosts,
        notify_channel_ids=channel_ids,
        next_run_at=now_utc() + timedelta(minutes=1) if body.schedule_enabled else None,
    )
    session.add(p)
    await flush_or_conflict(session)
    p.options = secretbox.seal_profile_options(p.id, options)  # [1.4.2] id is in the AAD
    # [ops-sched] who saved the schedule (internal, not returned)
    await ops_hooks.set_configured_by(session, "discovery_profiles", p.id, user.id)
    await audit.record(
        session,
        ctx,
        "discovery_profile.create",
        _profile_entity(p),
        audit.created(_profile_values(p)),
    )
    await commit_or_conflict(session)
    await session.refresh(p)
    rt.config_changed("discovery_profile", p.id, "created")
    return profile_out(p)


@router.get("/api/discovery/profiles/{profile_id}")
async def get_profile(profile_id: int, _: Admin, session: DB) -> dict:
    p = await session.get(DiscoveryProfile, profile_id)
    if p is None:
        raise not_found("Discovery profile")
    return profile_out(p)


@router.patch("/api/discovery/profiles/{profile_id}")
async def patch_profile(
    profile_id: int, body: DiscoveryProfilePatch, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    p = await session.get(DiscoveryProfile, profile_id)
    if p is None:
        raise not_found("Discovery profile")
    before = _profile_values(p)
    fields = body.model_fields_set
    if "name" in fields and body.name:
        name = body.name.strip()
        await _unique_profile_name(session, name, p.id)
        p.name = name
    if "targets" in fields and body.targets is not None:
        _check_targets(body.targets)
        p.targets = [t.strip() for t in body.targets]
    if "group_id" in fields and body.group_id is not None:
        await _check_group(session, body.group_id)
        p.group_id = body.group_id
    if "notify_channel_ids" in fields and body.notify_channel_ids is not None:
        ids = list(dict.fromkeys(body.notify_channel_ids))
        await _check_channels(session, ids)
        p.notify_channel_ids = ids
    if "notify_new_hosts" in fields and body.notify_new_hosts is not None:
        p.notify_new_hosts = body.notify_new_hosts
    if "options" in fields and body.options is not None:
        stored = secretbox.open_profile_options(p.id, p.options)
        new_options = await _options(session, rt.secret_key, body.options, stored)
        if new_options != stored:
            p.options = secretbox.seal_profile_options(p.id, new_options)
    was_enabled, old_every = p.schedule_enabled, p.schedule_every_hours
    if "schedule_every_hours" in fields and body.schedule_every_hours is not None:
        p.schedule_every_hours = body.schedule_every_hours
    if "schedule_enabled" in fields and body.schedule_enabled is not None:
        p.schedule_enabled = body.schedule_enabled
    if not p.schedule_enabled:
        p.next_run_at = None
    elif not was_enabled or p.schedule_every_hours != old_every or p.next_run_at is None:
        p.next_run_at = now_utc() + timedelta(minutes=1)
    changes = audit.diff(before, _profile_values(p))
    if changes:
        await audit.record(session, ctx, "discovery_profile.update", _profile_entity(p), changes)
    if fields & {"schedule_enabled", "schedule_every_hours"}:  # [ops-sched]
        await session.flush()
        await ops_hooks.set_configured_by(session, "discovery_profiles", p.id, user.id)
    await commit_or_conflict(session)
    await session.refresh(p)
    rt.config_changed("discovery_profile", p.id, "updated")
    return profile_out(p)


@router.delete("/api/discovery/profiles/{profile_id}", status_code=204)
async def delete_profile(profile_id: int, _: Admin, rt: RT, session: DB, ctx: Audit) -> Response:
    p = await session.get(DiscoveryProfile, profile_id)
    if p is None:
        raise not_found("Discovery profile")
    await audit.record(
        session,
        ctx,
        "discovery_profile.delete",
        _profile_entity(p),
        audit.deleted(_profile_values(p)),
    )
    await session.delete(p)
    await session.commit()
    rt.config_changed("discovery_profile", profile_id, "deleted")
    return Response(status_code=204)


@router.post("/api/discovery/profiles/{profile_id}/run", status_code=202)
async def run_profile(profile_id: int, user: Admin, rt: RT, session: DB, ctx: Audit) -> dict:
    out, _op = await start_profile_scan(rt, session, user, ctx, profile_id)
    return out


async def start_profile_scan(
    rt: Any, session: Any, user: Any, ctx: Any, profile_id: int, *, strict: bool = False
) -> tuple[dict, Any]:
    """[ops] The profile run (route and "Run again"): (the 202 body, the operation handle)."""
    p = await session.get(DiscoveryProfile, profile_id)
    if p is None:
        raise not_found("Discovery profile")
    runner = _runner(rt)
    targets, group_id, name = list(p.targets), p.group_id, p.name
    options = secretbox.open_profile_options(p.id, p.options)
    await session.commit()
    hosts = _host_count(targets)
    op = await ops_hooks.start_op(
        rt,
        user_id=user.id,
        kind="discovery.scan",
        params={"profile_name": name, "hosts": hosts},
        target=ops_hooks.target("discovery_profile", profile_id, name),
        total=hosts,
        input={"profile_id": profile_id},
        strict=strict,
    )
    try:
        scan_id = await runner.start(
            targets=targets,
            group_id=group_id,
            options=options,
            trigger="manual",
            profile_id=profile_id,
            profile_name=name,
            created_by=user.id,
            audit_ctx=ctx,
            op=op,
        )
    except ScanRunningError as exc:
        await ops_hooks.discard(op)
        raise _scan_running(exc.scan_id) from None
    except TargetError as exc:
        await ops_hooks.discard(op)
        raise validation_error(["body", "targets", exc.index], exc.message) from None
    except TooManyHostsError as exc:
        await ops_hooks.discard(op)
        raise ApiError(
            422, "too_many_hosts", str(exc), [{"count": exc.count, "max": exc.max}]
        ) from None
    except BaseException:
        await ops_hooks.discard(op)
        raise
    out = await _started_json(session, runner, scan_id)
    return {**out, "operation_id": ops_hooks.op_id(op)}, op


# ---------------------------------------------------------------- scans
@router.post("/api/discovery/scans", status_code=202)
async def create_scan(
    body: DiscoveryScanCreate, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    runner = _runner(rt)
    if runner.busy:
        raise _scan_running(runner.running_scan_id)
    _check_targets(body.targets)
    await _check_group(session, body.group_id)
    options = await _options(session, rt.secret_key, body.options, None)
    await session.commit()
    targets = [t.strip() for t in body.targets]
    # an ad-hoc scan keeps no input: its typed credentials are not kept for a rerun
    op = await ops_hooks.start_op(
        rt,
        user_id=user.id,
        kind="discovery.scan",
        params={"profile_name": None, "hosts": _host_count(targets)},
        total=_host_count(targets),
    )
    try:
        scan_id = await runner.start(
            targets=targets,
            group_id=body.group_id,
            options=options,
            trigger="manual",
            created_by=user.id,
            audit_ctx=ctx,
            op=op,
        )
    except ScanRunningError as exc:
        await ops_hooks.discard(op)
        raise _scan_running(exc.scan_id) from None
    except BaseException:
        await ops_hooks.discard(op)
        raise
    return {**await _started_json(session, runner, scan_id), "operation_id": ops_hooks.op_id(op)}


@router.get("/api/discovery/scans")
async def list_scans(_: Admin, session: DB, pg: Page, profile_id: int | None = None) -> dict:
    stmt = select(DiscoveryScan)
    if profile_id is not None:
        stmt = stmt.where(DiscoveryScan.profile_id == profile_id)
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (
        (
            await session.execute(
                stmt.order_by(DiscoveryScan.id.desc()).offset(pg.offset).limit(pg.page_size)
            )
        )
        .scalars()
        .all()
    )
    return page([await _scan_json(session, s) for s in rows], total, pg.page, pg.page_size)


@router.get("/api/discovery/scans/{scan_id}")
async def get_scan(scan_id: int, _: Admin, session: DB) -> dict:
    return await _scan_json(session, await _get_scan(session, scan_id))


@router.post("/api/discovery/scans/{scan_id}/cancel")
async def cancel_scan(scan_id: int, _: Admin, rt: RT, session: DB) -> dict:
    scan = await _get_scan(session, scan_id)
    runner = _runner(rt)
    if scan.status != "running":
        raise ApiError(409, "scan_not_running", "The scan is not running")
    await session.commit()
    if not await runner.cancel(scan_id):
        raise ApiError(409, "scan_not_running", "The scan is not running")
    return await _scan_json(session, await _get_scan(session, scan_id))


@router.delete("/api/discovery/scans/{scan_id}", status_code=204)
async def delete_scan(scan_id: int, _: Admin, session: DB) -> Response:
    scan = await _get_scan(session, scan_id)
    if scan.status == "running":
        raise _scan_running(scan.id)
    await session.delete(scan)
    await session.commit()
    return Response(status_code=204)


@router.get("/api/discovery/scans/{scan_id}/results")
async def list_results(
    scan_id: int,
    _: Admin,
    session: DB,
    pg: Page,
    only_new: bool = False,
    hide_existing: bool = False,
    device_class: str | None = None,
    q: str | None = Query(default=None, max_length=255),
) -> dict:
    await _get_scan(session, scan_id)
    existing = EXISTING_DEVICE_SQL.format(ip="r.ip", hn="r.hostname")
    where = ["r.scan_id = :sid"]
    params: dict[str, Any] = {"sid": scan_id}
    if only_new:
        where.append("r.is_new")
    if hide_existing:
        where.append(f"{existing} IS NULL")
    classes = csv_list(device_class)
    if classes:
        bad = [c for c in classes if c not in DEVICE_CLASSES]
        if bad:
            raise validation_error(["query", "device_class"], f"unknown device class(es): {bad}")
        where.append("r.device_class = ANY(:classes)")
        params["classes"] = classes
    if q:
        where.append(
            "(host(r.ip) ILIKE :q ESCAPE '\\' OR r.hostname ILIKE :q ESCAPE '\\' "
            "OR r.sys_name ILIKE :q ESCAPE '\\')"
        )
        params["q"] = f"%{like_escape(q)}%"
    cond = " AND ".join(where)
    total = (
        await session.execute(
            text(f"SELECT count(*) FROM discovery_results r WHERE {cond}"), params
        )
    ).scalar_one()
    rows = (
        await session.execute(
            text(
                f"SELECT r.*, {existing} AS existing_device_id FROM discovery_results r "
                f"WHERE {cond} ORDER BY r.ip LIMIT :limit OFFSET :offset"
            ),
            {**params, "limit": pg.page_size, "offset": pg.offset},
        )
    ).all()
    from netmon.discovery.serialize import result_profile_ids
    from netmon.services import conn_profiles

    names = {
        pid: p.name
        for pid, p in (await conn_profiles.load_profiles(session, result_profile_ids(rows))).items()
    }
    return page([result_out(r, None, names) for r in rows], total, pg.page, pg.page_size)


@router.get("/api/discovery/scans/{scan_id}/inheritance")
async def scan_inheritance(scan_id: int, group_id: int, _: Admin, rt: RT, session: DB) -> dict:
    """[profiles] Per result: would the device get the working SNMP / SSH credential by
    inheritance from `group_id` (import without saving)?"""
    scan = await _get_scan(session, scan_id)
    if await session.get(Group, group_id) is None:
        raise validation_error(["query", "group_id"], "group does not exist")
    await session.commit()
    return await inheritance(rt, scan, group_id)


@router.post("/api/discovery/scans/{scan_id}/import")
async def import_scan(
    scan_id: int, body: ImportRequest, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    # [ops] the former fixed max_length=256, now a setting; the operation kind has none
    limit = int(await settings_svc.get(session, "discovery_import_sync_max_items"))
    if len(body.items) > limit:
        raise ops_hooks.too_many(["body", "items"], limit, "discovery.import", "items")
    scan, group_id = await import_checks(session, scan_id, body)
    lang = user.language
    await session.commit()
    items = [i.model_dump() for i in body.items]
    result = await import_results(rt, scan, group_id, items, lang, audit_ctx=ctx)
    from netmon.infra.bindings import vhost_guard  # [infra-S7] NL-V 5, as for the moves

    created = [c.get("device_id") for c in result.get("created", []) if isinstance(c, dict)]
    result["warnings"] = await vhost_guard.vhost_move_warnings(
        session, device_ids=[int(i) for i in created if i is not None]
    )
    await audit_import(rt, ctx, scan.id, group_id, result)
    return result


async def import_checks(session: Any, scan_id: int, body: ImportRequest) -> tuple[Any, int]:
    """The import's checks before any work (endpoint and `discovery.import`): the scan, not
    running, known templates, the group. Returns (scan, group id)."""
    scan = await _get_scan(session, scan_id)
    if scan.status == "running":
        raise _scan_running(scan.id)
    bad = [
        {"loc": ["body", "items", i, "template_id"], "msg": "unknown template"}
        for i, it in enumerate(body.items)
        if it.template_id not in template_registry.current().by_id
    ]
    if bad:
        raise ApiError(422, "validation_error", "Unknown template", bad)
    group_id = body.group_id if body.group_id is not None else scan.group_id
    if group_id is None or await session.get(Group, group_id) is None:
        raise validation_error(["body", "group_id"], "group does not exist")
    return scan, int(group_id)


async def audit_import(
    rt: Any, ctx: Any, scan_id: int, group_id: int, result: dict[str, Any]
) -> None:
    """[2b-3] the import creates devices in its own transactions: one summary record after it."""
    await audit.record_now(
        rt,
        ctx,
        "discovery.import",
        audit.entity("discovery_scan", scan_id, None),
        {
            "group_id": [None, group_id],
            "created_device_ids": [
                None,
                [c.get("device_id") for c in result.get("created", []) if isinstance(c, dict)],
            ],
            "errors": [None, len(result.get("errors", []))],
        },
    )
