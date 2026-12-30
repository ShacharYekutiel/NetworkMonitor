"""[infra-S3] S3-08 `/api/infra/servers/...` (api.md § [infra-S3] Endpoints): the Windows servers
(`WinrmHost`, viewer) and their privilege state (check / accept / withdraw / accept-bulk, admin).
Every route answers `409 feature_disabled` (`details: [{"feature": "infra_servers"}]`) while the
feature is OFF, before any validation (router dependency, the S1 gate lesson); a device without a
`winrm` binding (no `infra_winrm_hosts` row) is `404`. One `config.changed`
`{"entity": "infra_winrm_host", "id": <device id>}` frame per changed device."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, not_found
from netmon.infra.privileges import state as pstate
from netmon.infra.servers import hosts, require_servers
from netmon.schemas.infra_servers import (
    AdImportIn,
    AdOuTreeIn,
    AdPreviewIn,
    ServerAcceptBulkIn,
    ServerAcceptIn,
)

SRC = pstate.WINRM


async def servers_gate(_: Viewer, rt: RT) -> None:
    require_servers(rt)


router = APIRouter(dependencies=[Depends(servers_gate)])


def _changed(rt: Any, device_id: int, mark: bool = True, run: bool = False) -> None:
    """After the commit: the device frame when its warning mark may have changed, the host
    frame (admins), and the collection at once when asked."""
    coll = getattr(rt, "infra_collector", None)
    if run and coll is not None:
        coll.force_privilege_check(device_id, SRC.source)
    if mark:
        rt.config_changed("device", device_id, "updated")
    rt.hub.broadcast(
        "config.changed",
        {"entity": "infra_winrm_host", "id": device_id, "action": "updated"},
        admin_only=True,
    )


async def _host_row(session: Any, device_id: int, lock: bool = False) -> Any:
    """The device's row with its name (`FOR UPDATE` of the row when `lock`)."""
    return (
        await session.execute(
            text(
                "SELECT h.*, d.name AS device_name FROM infra_winrm_hosts h "
                "JOIN devices d ON d.id = h.device_id WHERE h.device_id = :d"
                + (" FOR UPDATE OF h" if lock else "")
            ),
            {"d": device_id},
        )
    ).first()


async def _one(session: Any, rt: Any, device_id: int, admin: bool = True) -> dict[str, Any]:
    out = await hosts.one(session, rt, device_id, admin=admin)
    if out is None:
        raise not_found("Server")
    return out


def _entity(device_id: int, name: str) -> Any:
    from netmon.services import audit

    return audit.entity("device", device_id, name, device_id=device_id)


@router.get("/api/infra/servers")
async def servers_list(
    user: Viewer,
    rt: RT,
    session: DB,
    q: Annotated[str | None, Query(max_length=256)] = None,
    cursor: Annotated[str | None, Query(max_length=1024)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    state: Annotated[Literal["blocked", "excess", "unknown"] | None, Query()] = None,
    cluster_member: Annotated[bool | None, Query()] = None,  # [infra-S4] reading S4-F1
    sort: Annotated[Literal["name", "cluster_member"] | None, Query()] = None,
) -> dict[str, Any]:
    """Every server with a `winrm` binding (every device is visible to every user today),
    ordered by device name (`sort=cluster_member`: cluster members first, then by name);
    `privileges.excess` only for admins."""
    by_member = sort == "cluster_member"
    after = member = None
    if cursor:
        name, did, member = hosts.decode_cursor_member(cursor)
        after = (name, did)
        if by_member and member is None:
            member = False
    items = await hosts.page(
        session,
        rt,
        admin=user.role == "admin",
        q=q or None,
        state=state,
        after=after,
        limit=limit + 1,
        cluster_member=cluster_member,
        sort=sort,
        after_member=member,
    )
    nxt = None
    if len(items) > limit:
        items = items[:limit]
        last = items[-1]
        nxt = hosts.encode_cursor(
            last["device_name"],
            last["device_id"],
            (last["cluster_member"] is not None) if by_member else None,
        )
    return {"items": items, "next_cursor": nxt}


@router.get("/api/infra/servers/{device_id}")
async def servers_get(device_id: int, user: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    return await _one(session, rt, device_id, admin=user.role == "admin")


@router.post("/api/infra/servers/{device_id}/privileges/check")
async def servers_check(device_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    """A fresh check now (its own short session: connect, the privilege reads, close); the
    acceptance is not changed; the result may block or unblock per the rules."""
    from netmon.api.bindings import _exec_ctx
    from netmon.infra import credentials as cr
    from netmon.infra import kinds
    from netmon.infra.bindings.preview import apply_ctx
    from netmon.infra.collector.interface import CollectFailure, DeviceRef
    from netmon.infra.privileges import check
    from netmon.models import Device

    if await _host_row(session, device_id) is None:
        raise not_found("Server")
    dev = await session.get(Device, device_id)
    spec = kinds.get("wmi_class")
    if dev is None or spec is None or spec.session_factory is None:
        raise ApiError(502, "winrm_error", "The WinRM collector is not available")
    res = await cr.resolve_device(session, dev, cr.WINRM)
    secret = await cr.open_handle(session, res.handle) if res.handle is not None else None
    ref = DeviceRef(dev.id, dev.name, dev.host, dev.infra_kind)
    who = SimpleNamespace(id=dev.id, name=dev.name)
    ctx = await _exec_ctx(session)  # the installation's protections, as the preview
    await session.rollback()  # no transaction open while the server answers
    sess = spec.session_factory()
    apply_ctx(sess, ctx)
    try:
        await sess.open(ref, secret)
        rep, _ran = await check.maybe_check(sess, True, 0.0, check.winrm_checker())
    except CollectFailure as exc:
        from netmon.infra.servers.bind import privilege_check_error

        raise privilege_check_error(exc) from None
    finally:
        await sess.close()
    out = await hosts.apply_report(session, rt, who, rep or {})
    await session.commit()
    _changed(rt, device_id, mark=bool(out["warnings_changed"]), run=True)
    return await _one(session, rt, device_id)


async def _accept(session: Any, ctx: Any, row: Any, digest: str) -> None:
    from netmon.services import audit

    await session.execute(
        text(
            "UPDATE infra_winrm_hosts SET risk_accepted_digest = :g, risk_accepted_at = :t, "
            "risk_accepted_by = :u WHERE device_id = :d"
        ),
        {"g": digest, "t": datetime.now(UTC), "u": ctx.actor_user_id, "d": row.device_id},
    )
    await audit.record(
        session,
        ctx,
        "infra_servers.risk_accept",
        _entity(row.device_id, row.device_name),
        {
            "privileges": [None, pstate.excess_ids({"excess": row.privileges_excess})],
            "digest": [None, digest],
        },
    )


def _refusal(row: Any, digest: str) -> str | None:
    if row is None:
        return "not_found"
    if row.privilege_state != "excess":
        return "not_excess"
    if digest != row.privileges_digest:
        return "privileges_changed"
    return None


@router.post("/api/infra/servers/{device_id}/privileges/accept")
async def servers_accept(
    device_id: int, body: ServerAcceptIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    row = await _host_row(session, device_id, lock=True)
    why = _refusal(row, body.digest)
    if why == "not_found":
        raise not_found("Server")
    if why == "not_excess":
        raise ApiError(409, "conflict", "The account has no rights beyond read to accept")
    if why == "privileges_changed":
        raise ApiError(
            409,
            "privileges_changed",
            "The privileges changed since they were shown: review them again",
            [{"digest": row.privileges_digest}],
        )
    await _accept(session, ctx, row, body.digest)
    await session.commit()
    _changed(rt, device_id, run=True)  # collection starts at once
    return await _one(session, rt, device_id)


@router.post("/api/infra/servers/privileges/accept-bulk")
async def servers_accept_bulk(
    body: ServerAcceptBulkIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    """Each item exactly a single acceptance (its own checks, its own audit row); a refused
    item changes nothing; nothing outside the list is touched. One transaction."""
    seen: set[int] = set()
    for i, it in enumerate(body.items):
        if it.device_id in seen:
            raise ApiError(
                422,
                "validation_error",
                "Request validation failed",
                [{"loc": ["body", "items", i, "device_id"], "msg": "listed twice"}],
            )
        seen.add(it.device_id)
    accepted: list[int] = []
    refused: list[dict[str, Any]] = []
    for it in sorted(body.items, key=lambda x: x.device_id):  # one lock order
        row = await _host_row(session, it.device_id, lock=True)
        why = _refusal(row, it.digest)
        if why is not None:
            refused.append({"device_id": it.device_id, "reason": why})
            continue
        await _accept(session, ctx, row, it.digest)
        accepted.append(it.device_id)
    await session.commit()
    for did in accepted:
        _changed(rt, did, run=True)
    order = {it.device_id: i for i, it in enumerate(body.items)}  # answer in request order
    return {
        "accepted": sorted(accepted, key=order.__getitem__),
        "refused": sorted(refused, key=lambda r: order[r["device_id"]]),
    }


@router.delete("/api/infra/servers/{device_id}/privileges/accept")
async def servers_withdraw(
    device_id: int, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.infra.privileges import store
    from netmon.services import audit
    from netmon.services import settings as settings_svc

    # lock order as the writer's: the collection state, then the source row (no deadlock)
    await store.lock_collection_state(session, device_id, SRC.source)
    row = await _host_row(session, device_id, lock=True)
    if row is None:
        raise not_found("Server")
    if row.risk_accepted_digest is not None:
        await session.execute(
            text(
                "UPDATE infra_winrm_hosts SET risk_accepted_digest = NULL, "
                "risk_accepted_at = NULL, risk_accepted_by = NULL WHERE device_id = :d"
            ),
            {"d": device_id},
        )
        await audit.record(
            session,
            ctx,
            "infra_servers.risk_withdraw",
            _entity(device_id, row.device_name),
            {"digest": [row.risk_accepted_digest, None]},
        )
        protection = bool(await settings_svc.get(session, SRC.protection_key))
        rep = {"state": row.privilege_state, "digest": row.privileges_digest,
               "excess": row.privileges_excess or []}  # fmt: skip
        if pstate.blocking(rep, None, protection):  # blocked again at once
            await session.execute(
                text(
                    "UPDATE infra_collection_state SET state = 'blocked', error_step = "
                    "'privileges', error_class = 'excess_privileges', error = :e "
                    "WHERE device_id = :d AND source = 'winrm'"
                ),
                {"e": pstate.blocked_message(SRC, rep)[:300], "d": device_id},
            )
        await session.commit()
        _changed(rt, device_id)
    return await _one(session, rt, device_id)


# ---------------------------------------------------------------- [infra-S3] S3-10 AD import
def _ldap_error(exc: Any) -> ApiError:
    return ApiError(502, "ldap_error", f"Directory read failed at {exc.step}", [exc.detail()])


def _check_connection(body: Any) -> None:
    """422s of the request itself (before any connection)."""
    from netmon.api.errors import validation_error
    from netmon.infra.servers import adimport as ad

    if body.source == "winrm_credential" and body.tls is None:
        raise validation_error(["body", "tls"], "ldaps or starttls (plain LDAP is refused)")
    if body.base_dn and not ad.valid_dn(body.base_dn):
        raise validation_error(["body", "base_dn"], "not a distinguished name")
    parent = getattr(body, "parent_dn", None)
    if parent and not ad.valid_dn(parent):
        raise validation_error(["body", "parent_dn"], "not a distinguished name")
    flt = getattr(body, "filter", None)
    if flt is not None and flt.name_regex:
        try:
            ad.compile_name(flt.name_regex)
        except Exception:  # noqa: BLE001 - re2.error
            raise validation_error(
                ["body", "filter", "name_regex"], "not a valid RE2 pattern"
            ) from None


@router.get("/api/discovery/ad-import/sources")
async def ad_sources(_: Admin, rt: RT, session: DB) -> dict[str, Any]:
    """What the wizard shows for "use the AD login settings' connection" — never `bind_dn`,
    the password or a `*_set` flag."""
    from netmon.infra.servers import adimport as ad

    cfg, why = await ad.login_settings(session, rt)
    return {
        "login_settings": {
            "available": why is None,
            "reason": why,
            "domain": cfg.domain or None,
            "servers": list(cfg.servers),
            "servers_from_dns": not cfg.servers and bool(cfg.domain),
            "security": cfg.security,
            "tls_verify": bool(cfg.tls_verify),
        },
        # [1.11 stage G] the LDAP connections of the one list (no bind name, no password)
        "ldap_profiles": await ad.ldap_profiles(session),
    }


@router.post("/api/discovery/ad-import/ou-tree")
async def ad_ou_tree(body: AdOuTreeIn, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    from netmon.infra.servers import adimport as ad

    _check_connection(body)
    try:
        src = await ad.source_of(session, rt, body)
        await session.rollback()  # no transaction open while the directory answers
        items, base, _server = await ad.with_conn(
            src, lambda c, b: ad.ou_tree(c, body.parent_dn or b)
        )
    except ad.LdapStepError as exc:
        raise _ldap_error(exc) from None
    return {"root_dn": base, "items": items}


async def _preview(session: Any, rt: Any, body: Any) -> tuple[dict[str, Any], Any, str | None]:
    from netmon.infra.servers import adimport as ad
    from netmon.services import settings as settings_svc

    _check_connection(body)
    max_items = int(await settings_svc.get(session, "infra_ad_import_max"))
    try:
        src = await ad.source_of(session, rt, body)
        devices, with_row = await ad.devices_and_rows(session)
        await session.rollback()
        computers, base, server = await ad.with_conn(src, ad.read_computers)
    except ad.LdapStepError as exc:
        raise _ldap_error(exc) from None
    out = ad.preview_items(computers, body.filter, devices, with_row, max_items, rt.clock.now())
    return {**out, "root_dn": base}, src, server


@router.post("/api/discovery/ad-import/preview")
async def ad_preview(body: AdPreviewIn, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    out, _src, _server = await _preview(session, rt, body)
    return out


@router.post("/api/discovery/ad-import", status_code=201)
async def ad_import(
    body: AdImportIn, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    from netmon.api.errors import validation_error
    from netmon.infra.bindings import service as svc
    from netmon.infra.servers import adimport as ad
    from netmon.models import Group
    from netmon.services import audit

    if await session.get(Group, body.group_id) is None:
        raise validation_error(["body", "group_id"], "no such group")
    for i, tid in enumerate(body.templates):
        t = svc.registry_template(tid)
        if t is None or ((t.get("requires") or {}).get("source")) != "winrm":
            raise validation_error(["body", "templates", i], "not a winrm template")
    lang = str(getattr(user, "language", None) or "en")  # read before the session ends
    out, src, server = await _preview(session, rt, body)
    known = {it["guid"] for it in out["items"]}
    over = dict(body.overrides or {})
    for guid in over:
        if guid not in known:
            raise validation_error(["body", "overrides", guid], "not in the preview")
    res = await ad.apply_import(rt, out["items"], over, body.group_id, body.templates, lang)
    async with rt.sessionmaker() as s2:
        await audit.record(
            s2,
            ctx,
            "infra_servers.ad_import",
            audit.entity("group", body.group_id, None),
            {
                "source": [None, src.kind],
                "dc_host": [None, server],  # the host only: never the bind identity
                "base_dn": [None, out["root_dn"]],
                "filter": [None, ad.filter_text(body.filter)],
                "templates": [None, list(body.templates)],
                "created": [None, len(res.created)],
                "linked": [None, len(res.linked)],
                "skipped": [None, res.skipped],
            },
        )
        await s2.commit()
    ids = res.created + res.linked
    if ids:
        rt.hub.broadcast(
            "config.changed", {"entity": "device", "id": ids[0], "ids": ids, "action": "created"}
        )
        rt.request_rollup()
        for bid in res.binding_ids:  # the collector reads the new bindings at once
            svc.collector_changed(rt, bid)
        svc.first_run(rt, res.binding_ids)  # [infra-S6] version probe, then run_soon
    return {
        "created": len(res.created),
        "linked": len(res.linked),
        "skipped": res.skipped,
        "bindings": {"ok": res.bindings_ok, "failed": res.bindings_failed},
    }
