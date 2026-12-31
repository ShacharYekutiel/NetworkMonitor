"""[infra-F0] Bindings of service templates to devices (api.md § [infra-F0] Endpoints, the
bindings rows; F0-07a): list, dry-run preview, bind, params / state change, unbind with the
three choices.

"infra ON" = at least one area toggle ON, else `409 feature_disabled` naming all five; a
binding's own routes also need its template's `requires.feature` (else `409 feature_disabled`
naming it). A preview runs read-only queries against the device (at most 60 s) and stores
nothing; a bind runs the version probe once (the variants depend on the version), then stores
the binding with its snapshot and creates its sensors."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError

from netmon.api.deps import DB, RT, Admin, Audit, Viewer
from netmon.api.errors import ApiError, validation_error
from netmon.infra import collectors
from netmon.infra.bindings import kerberos_hosts, preview_texts, resolve, vhost_guard
from netmon.infra.bindings import params as binding_params  # [infra-S7] binding_list
from netmon.infra.bindings import preview as pv
from netmon.infra.bindings import service as svc
from netmon.infra.bindings import upgrade as up
from netmon.infra.collector.interface import DeviceRef, ExecCtx
from netmon.infra.exchange import org as exchange_org  # [infra-S6] S6-06
from netmon.infra.exchange import store as exchange_store  # [infra-S6] S6-10
from netmon.infra.inventory import vsphere_bind  # [infra-S1] S1-14
from netmon.infra.kinds import synthetic
from netmon.infra.servers import bind as server_bind  # [infra-S3] S3-09
from netmon.infra.servers import hosts as server_hosts  # [infra-S3] S3-08
from netmon.infra.sharepoint import farm as sharepoint_farm  # [infra-S7] S7-07
from netmon.infra.sharepoint import store as sharepoint_store  # [infra-S7] S7-07
from netmon.infra.sql import store as sql_store  # [infra-S5] S5-08
from netmon.infra.storage import bind as storage_bind  # [infra-S2] S2-09
from netmon.models import Device, Sensor
from netmon.models.infra import TemplateBinding
from netmon.schemas.infra import BindingCreate, BindingPatch, UpgradeApply, UpgradeSkip
from netmon.services import audit
from netmon.services import settings as settings_svc
from netmon.services.retention import delete_sensor_measurements
from netmon.services.sensors import set_sensor_status
from netmon.services.serialize import now_utc

router = APIRouter()
log = logging.getLogger("netmon.api.bindings")


# ---------------------------------------------------------------- helpers
async def _exec_ctx(session: Any) -> ExecCtx:
    from netmon.infra.collector.runtime import EXCH_CTX_KEYS, SOURCE_CTX_KEYS, SQL_CTX_KEYS
    from netmon.services import settings as settings_svc

    # [infra-S3] QA2 S3-02 defect: the preview collects under the installation's WinRM
    # protections and limits too (unset → the ExecCtx defaults: HTTPS only, no NTLM)
    keys = SOURCE_CTX_KEYS | SQL_CTX_KEYS | EXCH_CTX_KEYS  # [infra-S5] SQL, [infra-S6] LDAP
    vals = {f: await settings_svc.get(session, key) for f, key in keys.items()}
    return ExecCtx(
        response_max_bytes=await svc.setting(session, "infra_response_max_bytes"),
        query_max_rows=await svc.setting(session, "infra_query_max_rows"),
        load_harness=synthetic.harness_enabled(),
        **{f: v for f, v in vals.items() if v is not None},
    )


def _device_ref(d: Device) -> DeviceRef:
    return DeviceRef(id=d.id, name=d.name, host=d.host, infra_kind=d.infra_kind)


async def _runner(
    session: Any, device: Device, ctx: ExecCtx, snapshot: dict[str, Any]
) -> pv.Runner:
    """QA D2: the preview and the bind-time version probe use the device's credentials as the
    collector does (resolver handle per source; the secret is opened only inside the session;
    TLS verification / pin come from the credential). A source whose credential is paused by
    the back-off is not tried."""
    from netmon.infra import credentials as cr

    rt = session.info.get("rt")
    handles, blocked = await cr.runner_credentials(session, device, resolve.sources(snapshot))
    facts = await cr.runner_facts(session, device, resolve.sources(snapshot))  # [1.11 stage E]
    return pv.Runner(
        _device_ref(device),
        ctx,
        credentials=handles,
        open_credential=cr.opener(rt) if rt is not None else None,
        blocked=blocked,
        facts=facts,
    )


async def _new_status_sources(session: Any, device_id: int, snapshot: dict[str, Any]) -> list[str]:
    """Sources of the snapshot that have no collection-status sensor on the device yet."""
    out = []
    for src in resolve.sources(snapshot):
        if await svc.status_sensor(session, device_id, src) is None:
            out.append(src)
    return out


async def _preview(
    session: Any,
    device: Device,
    snapshot: dict[str, Any],
    lang: str,
    template: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    via: Device | None = None,
    sharepoint: Any = None,
) -> dict[str, Any]:
    """`via`: [infra-S4] the device the queries run on (a cluster's seed node), else `device`.
    `sharepoint`: [infra-S7] the bind body's `sharepoint` (a `sharepoint_farm` dry run)."""
    from netmon.infra.servers import cluster_bind

    sp_hook = (  # [infra-S7] S7-07 first: the seed's live read may end the transaction
        await sharepoint_farm.preview_hook(session, device, snapshot, params or {}, sharepoint)
        if sharepoint_farm.applies(str(snapshot["template"]["id"]))
        else None
    )
    if sp_hook is not None:
        device = await svc.device_or_404(session, device.id)
    ctx = await _exec_ctx(session)
    cap = await svc.setting(session, "infra_set_max_instances")
    new_sources = await _new_status_sources(session, device.id, snapshot)
    # [infra-S6] Kerberos to a short host name: a non-blocking warning code (kerberos_hosts.py)
    krb_warnings = await kerberos_hosts.short_host_warnings(session, via or device, snapshot)
    inp = pv.PreviewInput(
        snapshot=snapshot,
        device=_device_ref(device),
        device_infra_kind=device.infra_kind,
        lang=lang,
        set_max_instances=cap,
        collection_status_sensor=bool(new_sources),
        support=await _support_ctx(session, session.info.get("rt")),  # [infra-S1] S1-17
        vsphere=await vsphere_bind.preview_hook(session, device, snapshot),  # [infra-S1] S1-14
        storage=await storage_bind.preview_hook(session, device, snapshot),  # [infra-S2] S2-09
        winrm=await server_bind.preview_hook(session, device, snapshot),  # [infra-S3] S3-09
        sql=await sql_store.preview_hook(session, device, snapshot),  # [infra-S5] S5-08
        exchange=await exchange_org.preview_hook(session, device, snapshot),  # [infra-S6]
        sharepoint=sp_hook,  # [infra-S7] S7-07
        settings=await sql_store.preview_settings(session, snapshot),  # [infra-S5] set max
        cluster=(  # [infra-S4] S4-07
            await cluster_bind.preview_hook(session, device.id, via.id, snapshot)
            if via is not None
            else None
        ),
    )
    runner = await _runner(session, via or device, ctx, snapshot)
    if sp_hook is not None:  # [infra-S7] no web-application request unless asked
        runner = sharepoint_farm.preview_runner(runner, bool(getattr(sharepoint, "probe", False)))
    await session.rollback()  # no transaction stays open while the target answers
    out = await pv.run_preview(inp, runner)
    out["warnings"] = list(out.get("warnings") or []) + krb_warnings  # [infra-S6]
    out.setdefault("companions", [])  # [infra-S3] S3-12: always present
    if template is not None and params is not None:  # [infra-S3] the items' notes (B1 ed25a2b)
        out["warnings"] = list(out.get("warnings") or []) + resolve.item_warnings(template, params)
    # [win-preview] aligned item by item with the final `warnings` (the Kerberos code: null)
    blocks = [out.get(k) for k in ("vsphere", "storage", "winrm", "cluster", "sql", "exchange",
                                   "sharepoint")]  # fmt: skip
    out["warnings_l10n"] = preview_texts.warnings_l10n(out["warnings"], snapshot, blocks)
    return out


async def _probe(session: Any, device: Device, snapshot: dict[str, Any]) -> pv.ProbeOutcome:
    """`device`: where the queries run ([infra-S4] a cluster's seed node, never the cluster)."""
    ctx = await _exec_ctx(session)
    runner = await _runner(session, device, ctx, snapshot)
    await session.rollback()
    deadline = asyncio.get_running_loop().time() + pv.PREVIEW_DEADLINE_S
    try:
        return await pv.probe_version(snapshot, runner, deadline)
    finally:
        await runner.close()


def _apply_probe(b: TemplateBinding, probe: pv.ProbeOutcome | None) -> None:
    if probe is None:  # [1.11 H7] not probed (a child added by an upgrade): the support pass
        return
    b.detected_version = probe.text if probe.text else None
    b.detected_facts = svc.facts_of(probe, b.detected_facts)  # [infra-S1] + build
    b.detected_at = now_utc() if probe.result is not None else None
    b.version_status = probe.status
    b.variant_choice = dict(probe.variant_choice)


async def _binding(
    session: Any,
    rt: Any,
    binding_id: int,
    lock: str | None = None,
    *,
    dependents_of: list[int] | None = None,
) -> TemplateBinding:
    """`dependents_of` ([1.9], with `lock`): the sensors the caller deletes — the groups /
    devices that depend on them are locked with the roots (`locks.lock_binding_root`)."""
    svc.require_infra(rt)
    if lock is not None:  # [infra-S1] QA D1: the source lock before any write (locks.py)
        from netmon.infra.inventory import locks

        if not await locks.lock_binding_root(
            session, binding_id, updates_self=lock == "self", dependents_of=dependents_of or ()
        ):
            raise svc.not_found()
    b = await session.get(TemplateBinding, binding_id, populate_existing=lock is not None)
    if b is None:
        raise svc.not_found()
    svc.require_feature(rt, svc.feature_of(b.resolved))
    return b


def _entity(b: TemplateBinding, device_name: str | None) -> audit.Entity:
    name = f"{b.template_id} on {device_name}" if device_name else b.template_id
    if b.instance_key:
        name += f" ({b.instance_key})"
    return audit.entity("binding", b.id, name, device_id=b.device_id)


# ---------------------------------------------------------------- list / preview / bind
@router.get("/api/devices/{device_id}/bindings")
async def list_bindings(device_id: int, _: Viewer, rt: RT, session: DB) -> dict[str, Any]:
    svc.require_infra(rt)
    await svc.device_or_404(session, device_id)
    rows = (
        (
            await session.execute(
                select(TemplateBinding)
                .where(TemplateBinding.device_id == device_id)
                .order_by(TemplateBinding.id)
            )
        )
        .scalars()
        .all()
    )
    return {"items": [await svc.binding_out(session, rt, b) for b in rows]}


@router.post("/api/devices/{device_id}/bindings", response_model=None)
async def create_binding(
    device_id: int, body: BindingCreate, user: Admin, rt: RT, session: DB, actx: Audit
) -> Any:
    svc.require_infra(rt)
    uid = user.id
    lang = user.language if user.language in ("en", "he") else "en"
    device = await svc.device_or_404(session, device_id)
    template = svc.template_for_bind(body.template_id)
    svc.require_feature(rt, svc.feature_of(template))
    collectors.require(rt, template)  # [1.11 stage E] its collector switch
    list_cap = int(await svc.setting(session, "infra_param_list_max_items"))  # [infra-S3]
    try:
        params = resolve.validate_params(template, body.params, list_max_items=list_cap)
    except resolve.ParamError as exc:
        raise svc.params_error(exc, list_cap) from None
    await binding_params.check(session, template, params)  # [infra-S7] binding_list values
    ikey = resolve.instance_key(template, params)
    if await svc.find_binding(session, device.id, template["id"], ikey) is not None:
        raise svc.binding_exists()
    limit = await svc.setting(session, "infra_binding_snapshot_max_bytes")
    snapshot = svc.snapshot_or_error(template, params, limit)
    await vhost_guard.check_vhost_credential(session, device, snapshot)  # [infra-S7] NL-V 5
    # [infra-S3] S3-12 companions: validated (422 at ["body","companions",i,...]) before anything
    comps = await _companions(session, rt, device, template, ikey, body.companions or [], list_cap)
    # [1.11 H7] the templates it includes: one child binding each, with the bind's params
    kids = await _include_children(session, rt, device, template, params, list_cap)
    # [infra-S4] S4-07 a cluster is read through its seed node only (never its own host)
    from netmon.infra.servers import cluster_bind

    cluster_bind.check_body(template, body.cluster)
    seed = (
        await cluster_bind.seed_device(session, body.cluster, device.id)
        if body.cluster is not None
        else None
    )
    seed_id = seed.id if seed is not None else None  # (the device rows expire at a rollback)
    if body.dry_run:
        out = await _preview(
            session, device, snapshot, lang, template, params, via=seed, sharepoint=body.sharepoint
        )
        out["companions"] = []
        for ct, cparams, _ck, csnap in comps:
            device = await svc.device_or_404(session, device_id)
            cpv = await _preview(session, device, csnap, lang, ct, cparams)
            out["companions"].append({**cpv, "template_id": ct["id"]})
        if kids:  # [1.11 H7] each included template's own preview (only for a parent)
            out["includes"] = []
            for n, kt, kparams, _kk, ksnap, existing in kids:
                row: dict[str, Any] = {"template_id": n.template_id,
                                       "parent_template_id": n.parent_id,
                                       "linked": "own" if existing is not None else "child",
                                       "binding_id": existing}  # fmt: skip
                if ksnap is not None:
                    device = await svc.device_or_404(session, device_id)
                    row["preview"] = await _preview(session, device, ksnap, lang, kt, kparams)
                out["includes"].append(row)
        return out

    # [infra-S1] S1-14 the `vsphere` body: checked, and a risk acceptance compared with a fresh
    # privilege check, before anything is created
    await vsphere_bind.check_body(session, template["id"], body.vsphere)
    storage_bind.check_body(template["id"], body.storage)  # [infra-S2] S2-09
    server_bind.check_body(template, body.winrm)  # [infra-S3] S3-09
    sql_store.check_body(template["id"], body.sql)  # [infra-S5] S5-08
    await sql_store.check_instance_gate(session, device, params)  # [infra-S5] NL-1
    risk_report = await vsphere_bind.before_bind(session, device, body.vsphere)
    if risk_report is not None:  # its own transaction ended before the remote call
        device = await svc.device_or_404(session, device_id)
    storage_report = await storage_bind.before_bind(session, device, body.storage)
    if storage_report is not None:  # its own transaction ended before the remote call
        device = await svc.device_or_404(session, device_id)
    winrm_report = await server_bind.before_bind(session, device, body.winrm)  # [infra-S3]
    if winrm_report is not None:  # its own transaction ended before the remote call
        device = await svc.device_or_404(session, device_id)
    sql_report = await sql_store.before_bind(session, device, body.sql, params)  # [infra-S5]
    if sql_report is not None:  # its own transaction ended before the remote call
        device = await svc.device_or_404(session, device_id)
    exchange_read = None  # [infra-S6] S6-06 one exchange_org binding per organisation
    if exchange_org.applies(template["id"]):
        exchange_read = await exchange_org.read_queries(
            session, device, snapshot, [exchange_org.ORG_QUERY, exchange_org.SERVERS_QUERY]
        )
        device = await svc.device_or_404(session, device_id)
        await exchange_org.check_org(
            session, exchange_org.org_of_rows(exchange_org.rows_of(exchange_read, "org"))
        )
    sharepoint_ident = None  # [infra-S7] S7-07 one sharepoint_farm binding per farm id
    if sharepoint_farm.applies(template["id"]):
        sharepoint_ident = await sharepoint_farm.before_bind(session, device, body.sharepoint)
        device = await svc.device_or_404(session, device_id)
    probe = await _probe(session, seed or device, snapshot)
    about = None
    if seed is not None:  # [infra-S4] 422 seed_not_cluster_node before anything is created
        seed = await svc.device_or_404(session, seed_id)
        about = await cluster_bind.read_about(session, seed, snapshot, probe)
        seed = await svc.device_or_404(session, seed_id)
    comp_probes = []  # [infra-S3] S3-12 each companion's own probe, before anything is created
    for _ct, _cp, _ck, csnap in comps:
        device = await svc.device_or_404(session, device_id)
        comp_probes.append(await _probe(session, device, csnap))
    kid_probes = await _children_probes(session, device_id, kids)  # [1.11 H7]
    # the session's transaction ended before the remote call: read the device again
    device = await svc.device_or_404(session, device_id)
    if await svc.find_binding(session, device.id, template["id"], ikey) is not None:
        raise svc.binding_exists()
    b = TemplateBinding(
        device_id=device.id,
        template_id=template["id"],
        template_version=int(template["version"]),
        template_source="user" if template.get("source") == "user" else "builtin",
        instance_key=ikey,
        params=params,
        resolved=snapshot,
        resolved_digest=resolve.digest(template),
        state="active",
        created_by=uid,
    )
    _apply_probe(b, probe)
    session.add(b)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        raise svc.binding_exists() from None
    sensors = svc.build_binding_sensors(b, snapshot, lang, device.enabled)
    status_sources = await _new_status_sources(session, device.id, snapshot)
    sensors += [svc.build_status_sensor(device.id, src, device.enabled) for src in status_sources]
    session.add_all(sensors)
    cap = await svc.setting(session, "infra_set_max_instances")
    session.add_all(svc.set_rows(b, snapshot, cap))
    changes: dict[str, Any] = {
        "template_id": [None, b.template_id],
        "template_version": [None, b.template_version],
        "instance_key": [None, b.instance_key],
        "params": [None, params],
        "sensors": [None, len(sensors)],
    }
    if "infra_kind" in body.model_fields_set and body.infra_kind != device.infra_kind:
        changes["infra_kind"] = [device.infra_kind, body.infra_kind]
        device.infra_kind = body.infra_kind
    await session.flush()
    # [infra-S1] S1-14 conditions, privilege acceptance, host choice
    await vsphere_bind.after_bind(session, rt, b, device, body.vsphere, risk_report, actx, lang)
    await storage_bind.after_bind(session, rt, b, device, storage_report, actx)  # [infra-S2]
    await server_hosts.binding_created(session, b)  # [infra-S3] S3-08 the server's row
    await server_bind.after_bind(session, rt, b, device, winrm_report, actx)  # [infra-S3] S3-09
    await sql_store.after_bind(session, rt, b, device, sql_report, actx)  # [infra-S5] S5-08
    if exchange_read is not None:  # [infra-S6] the organisation row in this transaction
        await exchange_org.after_bind(
            session,
            b,
            exchange_org.org_of_rows(exchange_org.rows_of(exchange_read, exchange_org.ORG_QUERY)),
            exchange_org.server_rows(
                exchange_org.rows_of(exchange_read, exchange_org.SERVERS_QUERY)
            ),
            exchange_org.rows_of(exchange_read, exchange_org.SERVERS_QUERY),  # the set's seed
        )
    if seed is not None:  # [infra-S4] S4-07 the cluster source row, the bind-time node choice
        await cluster_bind.after_bind(session, b, seed, about, body.cluster, actx)
    if sharepoint_ident is not None:  # [infra-S7] the farm row in this transaction
        await sharepoint_farm.after_bind(session, b, sharepoint_ident)
    await audit.record(session, actx, "binding.create", _entity(b, device.name), changes)
    # [infra-S3] S3-12 companions in the same transaction (all or nothing)
    comp_ids = [
        await _create_companion(session, device, ct, cparams, ckey, csnap, cprobe, uid, lang, actx)
        for (ct, cparams, ckey, csnap), cprobe in zip(comps, comp_probes, strict=True)
    ]
    kid_rows = await _create_children(session, device, b, kids, kid_probes, uid, lang, actx)
    comp_ids += [r["binding_id"] for r in kid_rows if r["linked"] == "child"]
    out = await svc.binding_out(session, rt, b)
    if kid_rows:  # [1.11 H7] only for a parent
        out["includes"] = kid_rows
    # [infra-S6] the 201 also says it (non-blocking; `[]` when none)
    out["warnings"] = await kerberos_hosts.short_host_warnings(session, seed or device, snapshot)
    await session.commit()
    for bid in [b.id, *comp_ids]:
        rt.config_changed("binding", bid, "created")
        svc.run_soon(rt, bid)
    rt.config_changed("device", device.id, "updated")
    storage_bind.frame(rt, b.template_id, b.id, "created")  # [infra-S2] S2-09
    sql_store.frame(rt, b.template_id, b.id, "created")  # [infra-S5] S5-08
    exchange_store.frame(rt, b.template_id, b.id, "created")  # [infra-S6]
    sharepoint_store.frame(rt, b.template_id, b.id, "created")  # [infra-S7]
    return JSONResponse(out, status_code=201)


# ---------------------------------------------------------------- [1.11 H7] nested templates
async def _include_children(
    session: Any,
    rt: Any,
    device: Device,
    template: dict[str, Any],
    params: dict[str, Any],
    list_cap: int,
    skip: set[str] | None = None,
) -> list[tuple[Any, dict[str, Any], dict[str, Any], str, dict[str, Any] | None, int | None]]:
    """(node, template, params, instance key, snapshot | None, existing binding id | None) of
    every template the bind's template includes (depth-first). Each takes the bind's params it
    declares (the loader checked that the root declares every required one); a problem is a 422
    at `["body","params",<key>]` naming the included template. One already bound to the device
    with the same instance key keeps its own binding (no snapshot). `skip`: template ids that
    are already the binding's children (an upgrade adds only the others)."""
    from netmon.templates import includes, registry

    by_id = registry.current().service_by_id
    limit = await svc.setting(session, "infra_binding_snapshot_max_bytes")
    out = []
    for n in includes.tree(template, by_id):
        if skip is not None and n.template_id in skip:
            continue
        t = by_id[n.template_id]
        svc.require_feature(rt, svc.feature_of(t))
        names = {p["key"] for p in t.get("params") or []}
        try:
            p = resolve.validate_params(
                t, {k: v for k, v in params.items() if k in names}, list_max_items=list_cap
            )
        except resolve.ParamError as exc:
            err = svc.params_error(exc, list_cap)
            for d in err.details or []:
                d["msg"] = f'included template "{t["id"]}": {d.get("msg")}'
            raise err from None
        k = resolve.instance_key(t, p)
        existing = await svc.find_binding(session, device.id, t["id"], k)
        snap = None if existing is not None else svc.snapshot_or_error(t, p, limit)
        out.append((n, t, p, k, snap, int(existing.id) if existing is not None else None))
    return out


async def _create_children(
    session: Any,
    device: Device,
    root: TemplateBinding,
    children: list[Any],
    probes: list[Any],
    uid: int | None,
    lang: str,
    actx: Any,
    links: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """[1.11 H7] The child bindings in the caller's transaction (each as a companion is
    created, then `parent_link_id` = the binding of the template that includes it). `links`:
    template id -> binding id of the parent's existing children (an upgrade). Returns the
    `includes` of the answer: `[{template_id, parent_template_id, binding_id, linked}]`."""
    ids = {str(root.template_id): int(root.id), **(links or {})}
    out = []
    for (n, t, p, k, snap, existing), probe in zip(children, probes, strict=True):
        if existing is not None:
            ids[n.template_id] = existing
            out.append({"template_id": n.template_id, "parent_template_id": n.parent_id,
                        "binding_id": existing, "linked": "own"})  # fmt: skip
            continue
        bid = await _create_companion(session, device, t, p, k, snap, probe, uid, lang, actx)
        parent = ids.get(n.parent_id, int(root.id))
        await session.execute(
            text("UPDATE template_bindings SET parent_link_id = :p WHERE id = :c"),
            {"p": parent, "c": bid},
        )
        ids[n.template_id] = bid
        out.append({"template_id": n.template_id, "parent_template_id": n.parent_id,
                    "binding_id": bid, "linked": "child"})  # fmt: skip
    return out


async def _children_probes(session: Any, device_id: int, children: list[Any]) -> list[Any]:
    out = []
    for _n, _t, _p, _k, snap, existing in children:
        if existing is not None or snap is None:
            out.append(None)
            continue
        device = await svc.device_or_404(session, device_id)
        out.append(await _probe(session, device, snap))
    return out


async def _companions(
    session: Any,
    rt: Any,
    device: Device,
    main: dict[str, Any],
    main_ikey: str,
    given: list[Any],
    list_cap: int,
) -> list[tuple[dict[str, Any], dict[str, Any], str, dict[str, Any]]]:
    """[infra-S3] S3-12 (template, params, instance key, snapshot) of each companion; any
    problem is a 422 at `["body","companions",i,…]` (dry run and apply alike)."""
    from netmon.api.errors import ApiError

    def at(i: int, exc: ApiError) -> ApiError:
        details = []
        for d in exc.details or []:
            loc = list(d.get("loc") or ["body"])
            details.append({**d, "loc": ["body", "companions", i, *loc[1:]]})
        return ApiError(exc.status, exc.code, exc.message, details or None)

    out = []
    keys = {(main["id"], main_ikey)}
    limit = await svc.setting(session, "infra_binding_snapshot_max_bytes")
    for i, c in enumerate(given):
        try:
            t = svc.template_for_bind(c.template_id)
        except ApiError:
            raise validation_error(
                ["body", "companions", i, "template_id"], "unknown template"
            ) from None
        svc.require_feature(rt, svc.feature_of(t))
        collectors.require(rt, t)  # [1.11 stage E]
        try:
            p = resolve.validate_params(t, c.params, list_max_items=list_cap)
        except resolve.ParamError as exc:
            raise at(i, svc.params_error(exc, list_cap)) from None
        k = resolve.instance_key(t, p)
        if (t["id"], k) in keys or await svc.find_binding(session, device.id, t["id"], k):
            raise validation_error(["body", "companions", i, "template_id"], "already bound")
        keys.add((t["id"], k))
        try:
            snap = svc.snapshot_or_error(t, p, limit)
        except ApiError as exc:
            raise at(i, exc) from None
        out.append((t, p, k, snap))
    return out


async def _create_companion(
    session: Any,
    device: Device,
    template: dict[str, Any],
    params: dict[str, Any],
    ikey: str,
    snapshot: dict[str, Any],
    probe: Any,
    uid: int,
    lang: str,
    actx: Any,
) -> int:
    """One companion binding in the bind's transaction (its sensors, status sensors, sets, the
    server row, one `binding.create` audit row)."""
    b = TemplateBinding(
        device_id=device.id,
        template_id=template["id"],
        template_version=int(template["version"]),
        template_source="user" if template.get("source") == "user" else "builtin",
        instance_key=ikey,
        params=params,
        resolved=snapshot,
        resolved_digest=resolve.digest(template),
        state="active",
        created_by=uid,
    )
    _apply_probe(b, probe)
    session.add(b)
    await session.flush()
    sensors = svc.build_binding_sensors(b, snapshot, lang, device.enabled)
    status_sources = await _new_status_sources(session, device.id, snapshot)
    sensors += [svc.build_status_sensor(device.id, src, device.enabled) for src in status_sources]
    session.add_all(sensors)
    cap = await svc.setting(session, "infra_set_max_instances")
    session.add_all(svc.set_rows(b, snapshot, cap))
    await session.flush()
    await server_hosts.binding_created(session, b)
    await audit.record(
        session,
        actx,
        "binding.create",
        _entity(b, device.name),
        {
            "template_id": [None, b.template_id],
            "template_version": [None, b.template_version],
            "instance_key": [None, b.instance_key],
            "params": [None, params],
            "sensors": [None, len(sensors)],
        },
    )
    return int(b.id)


# ---------------------------------------------------------------- params / state
@router.patch("/api/bindings/{binding_id}", response_model=None)
async def patch_binding(
    binding_id: int, body: BindingPatch, user: Admin, rt: RT, session: DB, actx: Audit
) -> dict[str, Any]:
    b = await _binding(session, rt, binding_id, lock="self")
    device = await svc.device_or_404(session, b.device_id)
    lang = user.language if user.language in ("en", "he") else "en"
    source_template = b.resolved["source_template"]
    new_snapshot = None
    new_params = None
    new_ikey = b.instance_key
    item_diff: dict[str, tuple[list[str], list[str]]] = {}
    gone: list[Sensor] = []
    gone_pk: list[int] = []
    if body.params is not None:
        list_cap = int(await svc.setting(session, "infra_param_list_max_items"))  # [infra-S3]
        try:
            new_params = resolve.validate_params(
                source_template, body.params, base=b.params, list_max_items=list_cap
            )
        except resolve.ParamError as exc:
            raise svc.params_error(exc, list_cap) from None
        await binding_params.check(session, source_template, new_params)  # [infra-S7]
        # [infra-S3] S3-12 added / removed list items; removed items with sensors need a choice
        item_diff = _item_diff(source_template, b.params, new_params)
        removed = {(k, i) for k, (_a, r) in item_diff.items() for i in r}
        if removed:
            gone = [
                s
                for s in await svc.binding_sensors(session, b.id)
                if isinstance((s.config or {}).get("item"), dict)
                and (str(s.config["item"].get("param")), str(s.config["item"].get("id"))) in removed
            ]
        gone_pk = [int(s.id) for s in gone]  # the sensors are read again after the probe
        if gone and body.removed_items is None and not body.dry_run:
            raise validation_error(
                ["body", "removed_items"],
                f"{len(gone)} sensor(s) of removed items: keep, pause or delete (pause offered)",
            )
        new_ikey = resolve.instance_key(source_template, new_params)
        if new_ikey != b.instance_key:
            other = await svc.find_binding(session, b.device_id, b.template_id, new_ikey)
            if other is not None and other.id != b.id:
                raise svc.binding_exists()
        limit = await svc.setting(session, "infra_binding_snapshot_max_bytes")
        snap = svc.snapshot_or_error(source_template, new_params, limit)
        # the binding's sensors and sets stay what they are: keep the stored template meta
        snap["template"] = b.resolved["template"]
        await vhost_guard.check_vhost_credential(session, device, snap)  # [infra-S7] NL-V 5
        new_snapshot = snap
        if body.dry_run:
            return await _preview(session, device, new_snapshot, lang)
    elif body.dry_run:
        return await _preview(session, device, b.resolved, lang)

    probe = None
    if new_params is not None and new_params != b.params:
        probe = await _probe(session, device, new_snapshot)  # the params may move the target
        # [1.9] the probe rolled back (no lock held): root first again before any write, with
        # the groups / devices that depend on the sensors `removed_items=delete` deletes
        doomed = gone_pk if body.removed_items == "delete" else []
        b = await _binding(session, rt, binding_id, lock="self", dependents_of=doomed)
    before = {"params": b.params, "state": b.state, "instance_key": b.instance_key}
    old_owner = SimpleNamespace(  # [infra-S3] a kept item sensor is detached from the old one
        resolved=b.resolved, variant_choice=b.variant_choice, params=b.params
    )
    if new_params is not None and new_params != b.params:
        b.params = new_params
        b.instance_key = new_ikey
        b.resolved = new_snapshot
        if probe is not None:
            _apply_probe(b, probe)
    paused_events: list[Any] = []
    gone_ids: list[int] = []
    if item_diff and new_snapshot is not None and b.resolved is new_snapshot:
        device = await svc.device_or_404(session, b.device_id)  # read again after the probe
        gone = [s for s in [await session.get(Sensor, i) for i in gone_pk] if s is not None]
        gone_ids, paused_events = await _apply_items(
            session, b, old_owner, device, new_snapshot, item_diff, gone, body.removed_items,
            lang, rt,
        )  # fmt: skip
    if body.state is not None:
        if body.state == "paused" and b.state != "paused":
            paused_events += await svc.mark_paused(session, rt, b)  # IT-X8
        from netmon.infra import holds  # [1.11 stage D] an admin's choice ends the hold

        hold_ended = await holds.release_binding(session, b.id)
        b.state = body.state
    after = {"params": b.params, "state": b.state, "instance_key": b.instance_key}
    changes = {k: [before[k], after[k]] for k in before if before[k] != after[k]}
    if body.state is not None and hold_ended:  # [1.11 stage D] audited with the state
        changes["paused_reason"] = ["area_switch_removed", None]
    if item_diff:  # [infra-S3] S3-12 the audit lists the item ids
        changes["items_added"] = [None, {k: a for k, (a, _r) in item_diff.items() if a}]
        changes["items_removed"] = [None, {k: r for k, (_a, r) in item_diff.items() if r}]
        if gone:
            changes["removed_items"] = [None, body.removed_items]
    if changes:
        try:
            await session.flush()
        except IntegrityError:
            await session.rollback()
            raise svc.binding_exists() from None
        device = await svc.device_or_404(session, b.device_id)
        await audit.record(session, actx, "binding.update", _entity(b, device.name), changes)
    out = await svc.binding_out(session, rt, b)
    await session.commit()
    if paused_events:
        from netmon.services import events as events_svc

        events_svc.published(rt, paused_events)
    if changes:
        rt.config_changed("binding", b.id, "updated")
        svc.collector_changed(rt, b.id)
        if "state" in changes and b.state == "active":
            svc.run_soon(rt, b.id)
    if gone_ids:  # [infra-S3] S3-12 removed items' sensors deleted
        if rt.scheduler:
            rt.scheduler.remove_many(gone_ids)
        rt.spawn(delete_sensor_measurements(rt, gone_ids))
    return out


def _item_diff(
    template: dict[str, Any], old: dict[str, Any], new: dict[str, Any]
) -> dict[str, tuple[list[str], list[str]]]:
    """[infra-S3] per object_list param: (added item ids, removed item ids)."""
    out: dict[str, tuple[list[str], list[str]]] = {}
    for spec in template.get("params") or []:
        if spec.get("type") != "object_list":
            continue
        key, ik = spec["key"], spec.get("item_key") or "id"
        before = [str(x.get(ik)) for x in old.get(key) or [] if isinstance(x, dict)]
        after = [str(x.get(ik)) for x in new.get(key) or [] if isinstance(x, dict)]
        added = [i for i in after if i not in before]
        removed = [i for i in before if i not in after]
        if added or removed:
            out[key] = (added, removed)
    return out


async def _apply_items(
    session: Any,
    b: TemplateBinding,
    old: Any,
    device: Device,
    snapshot: dict[str, Any],
    diff: dict[str, tuple[list[str], list[str]]],
    gone: list[Sensor],
    choice: str | None,
    lang: str,
    rt: Any,
) -> tuple[list[int], list[Any]]:
    """[infra-S3] S3-12 the sensors of added items are created; those of removed items are
    kept (detached, as an unbind's "keep"), paused or deleted. Returns (deleted ids, events)."""
    added = {(k, i) for k, (a, _r) in diff.items() for i in a}
    new = [
        s
        for s in svc.build_binding_sensors(b, snapshot, lang, device.enabled)
        if isinstance(s.config.get("item"), dict)
        and (str(s.config["item"].get("param")), str(s.config["item"].get("id"))) in added
    ]
    session.add_all(new)
    deleted: list[int] = []
    evs: list[Any] = []
    in_maint = rt.maintenance is not None and rt.maintenance.in_maintenance(device.id)
    for s in gone:
        if choice == "delete":
            deleted.append(s.id)
            await session.delete(s)
            continue
        if choice == "keep":
            cfg = svc.detached_config(s.config, old)
            s.config = cfg if cfg is not None else {"binding_id": None, "detached_snapshot": None}
        elif choice == "pause" and s.enabled:
            s.enabled = False
            ev = await set_sensor_status(session, s, device, "paused", in_maintenance=in_maint)
            if ev is not None:
                evs.append(ev)
    return deleted, evs


# ---------------------------------------------------------------- unbind
async def _unbind_backoff(seconds: float) -> None:
    """The wait before an unbind restart (a seam for tests; module-level asyncio is shared)."""
    await asyncio.sleep(seconds)


async def _doomed_sensors(
    session: Any, b: TemplateBinding, via: Any, sensors: str | None
) -> list[int]:
    """[1.9] The sensors an unbind with `sensors=delete` deletes: the binding's and its
    via-bindings', and the collection-status sensors of its sources that no other binding of the
    device uses (`delete_binding` deletes those it finds unused after the binding is gone). Their
    dependents are locked with the roots (`locks`, `dependents_of`)."""
    if sensors != "delete":
        return []
    keys = [str(b.id), *(str(int(v)) for v in via or ())]
    ids = {
        int(x)
        for x in (
            await session.execute(select(Sensor.id).where(svc._binding_id_expr().in_(keys)))  # noqa: SLF001
        ).scalars()
    }
    for src in resolve.sources(b.resolved):
        if await svc.source_in_use(session, b.device_id, src, except_binding=b.id):
            continue
        st = await svc.status_sensor(session, b.device_id, src)
        if st is not None:
            ids.add(int(st.id))
    return sorted(ids)


async def _unbind_locked(
    session: Any,
    rt: Any,
    binding_id: int,
    devices: str | None,
    max_rounds: int,
    sensors: str | None = None,
) -> tuple[TemplateBinding, str, Device, Any]:
    """One attempt of the unbind's lock step (root first, infra.inventory.locks): the binding,
    its device and its plan read fresh, the devices and the binding locked. Raises
    `locks.UnbindRestart` (after a rollback) when the plan moved; `delete_binding` restarts.

    [1.9] Every branch locks, right after the roots, the groups / devices that depend on the
    sensors it deletes (`sensors=delete`, `_doomed_sensors`) and on the devices it deletes
    (`devices=delete`); after the binding lock `locks.seal_dependents` locks those sensors and
    checks that no dependent appeared meanwhile (else `UnbindRestart`)."""
    b = await _binding(session, rt, binding_id)
    template_id = b.template_id  # [infra-S2] S2-09 the frame after the commit
    device = await svc.device_or_404(session, b.device_id)

    async def doomed(plan: Any = None) -> list[int]:
        return await _doomed_sensors(session, b, getattr(plan, "via", ()), sensors)

    # [infra-S1] S1-10 a vCenter / standalone ESXi binding: its via-bindings and the devices it
    # created (host devices, promoted VMs) or linked
    from netmon.infra.inventory import hosts as inv_hosts
    from netmon.infra.inventory import locks  # lock order root first (locks.py)

    vs = inv_hosts.UnbindPlan()
    if b.template_id in ("vmware_vcenter", "vmware_esxi_host") and b.via_binding_id is None:
        # devices (those `devices=delete` removes: FOR UPDATE), then the binding row (QA D1):
        # a bounded loop until the plan holds still (locks.lock_unbind; else UnbindRestart)
        bid = b.id
        vs = await locks.lock_unbind(
            session,
            bid,
            lambda: inv_hosts.unbind_plan(session, bid),
            devices == "delete",
            max_rounds,
            doomed=doomed,
        )
        if vs is None:
            raise svc.not_found()
        if (vs.created or vs.linked) and devices is None:
            raise validation_error(
                ["query", "devices"],
                "required for a vCenter with host or promoted VM devices: keep (the devices stay "
                "as ordinary devices; they are no longer linked to vCenter), pause or delete",
            )
    elif (b.resolved or {}).get("members"):  # [infra-S4] a cluster: the node devices it created
        from netmon.infra.servers import cluster as cluster_nodes

        bid = b.id
        cp = await locks.lock_unbind(
            session,
            bid,
            lambda: cluster_nodes.unbind_plan(session, bid),
            devices == "delete",
            max_rounds,
            doomed=doomed,
        )
        if cp is None:
            raise svc.not_found()
        vs = inv_hosts.UnbindPlan(created=cp.created, linked=cp.linked)
        if (vs.created or vs.linked) and devices is None:
            raise validation_error(
                ["query", "devices"],
                "required for a cluster with node devices: keep (the devices stay as ordinary "
                "devices; they are no longer members), pause or delete (only the devices this "
                "cluster created)",
            )
    elif b.via_binding_id is not None:  # a host's via-binding: its vCenter's lock first
        if not await locks.lock_binding_root(session, b.id, dependents_of=await doomed()):
            raise svc.not_found()
    elif not await locks.lock_for_delete(  # any other binding (every template)
        session, b.id, dependents_of=await doomed()
    ):
        raise svc.not_found()
    gone = [d for d in vs.created if d != device.id] if devices == "delete" else []
    await locks.seal_dependents(session, b.id, await doomed(vs), gone)
    return b, template_id, device, vs


@router.delete("/api/bindings/{binding_id}", status_code=204)
async def delete_binding(
    binding_id: int,
    _: Admin,
    rt: RT,
    session: DB,
    actx: Audit,
    sensors: Annotated[Literal["keep", "pause", "delete"], Query()],
    devices: Annotated[Literal["keep", "pause", "delete"] | None, Query()] = None,
) -> Response:
    await unbind(session, rt, actx, binding_id, sensors, devices)
    return Response(status_code=204)


async def unbind(
    session: Any,
    rt: Any,
    actx: Any,
    binding_id: int,
    sensors: str,
    devices: str | None,
    *,
    keep_history: bool = False,
    children_ok: bool = False,
) -> dict[str, Any]:
    """The unbind of `DELETE /api/bindings/{id}` ([1.11 stage B] also the unlink of a schema-2
    link: `keep_history` leaves the measurements of deleted sensors to the history retention).
    Returns `{template_id, device_id, device_name, sensor_count, deleted}`. [1.11 H7] A binding
    with child links (its template includes others) is unbound only through the previewed
    unlink (`children_ok`, which unbinds its children first): otherwise `409 has_child_links`."""
    if not children_ok:
        child = (
            await session.execute(
                select(TemplateBinding.id)
                .where(TemplateBinding.parent_link_id == binding_id)
                .limit(1)
            )
        ).first()
        if child is not None:
            raise ApiError(
                409,
                "has_child_links",
                "This template includes other templates: unlink it from the device's Templates "
                "tab, which shows what happens to each included template",
                [{"field": "binding_id"}],
            )
    # lock order root first: a bounded loop of attempts (infra.inventory.locks.lock_unbind); a
    # plan that moved rolls back every lock and the whole read path restarts from scratch, with a
    # backoff; 409 unbind_plan_changed only once the restarts run out
    from netmon.infra.inventory import locks

    # plain values only across a restart: the bounds (settings), the binding id and the actor —
    # `actx` holds scalars (AuditCtx: actor id / name / ip from request.state.auth), never the
    # `User` row (`_`, loaded by current_user in this session: detached after a restart and not
    # used below). Everything else is re-read by `_unbind_locked`.
    max_rounds, max_restarts, backoff_ms = [
        int(await settings_svc.get(session, k)) for k in locks.UNBIND_SETTINGS
    ]
    restarts = 0
    while True:
        try:
            b, template_id, device, vs = await _unbind_locked(
                session, rt, binding_id, devices, max_rounds, sensors
            )
            break
        except locks.UnbindRestart:
            if restarts >= max_restarts:
                log.warning(
                    "Unbind of binding %s: its devices kept changing through %d restart(s) "
                    "(409 unbind_plan_changed, nothing deleted)",
                    binding_id,
                    restarts,
                )
                raise locks.unbind_plan_changed(binding_id) from None
            restarts += 1
            log.info("Unbind of binding %s: its devices changed, restart %d", binding_id, restarts)
            # after the rollback (lock_unbind rolled back): no lock, no transaction while waiting
            await _unbind_backoff(locks.unbind_backoff_s(backoff_ms, restarts))
            session.expire_all()  # nothing loaded before the rollback is reused
            session.expunge_all()
    via_members: list[tuple[TemplateBinding, list[Sensor]]] = []
    for vid in vs.via:
        vb = await session.get(TemplateBinding, vid)
        if vb is not None:
            via_members.append((vb, await svc.binding_sensors(session, vid)))
    members = await svc.binding_sensors(session, b.id)
    sources = resolve.sources(b.resolved)
    deleted_ids: list[int] = []
    evs = []
    in_maint = rt.maintenance is not None and rt.maintenance.in_maintenance(device.id)
    for owner, owner_dev, ss in [(b, device, members)] + [
        (vb, await session.get(Device, vb.device_id), vm) for vb, vm in via_members
    ]:  # the sensors choice applies to the via-bindings' sensors too
        if sensors == "delete":
            deleted_ids += [s.id for s in ss]
            continue
        for s in ss:
            cfg = svc.detached_config(s.config, owner)
            s.config = cfg if cfg is not None else {"binding_id": None, "detached_snapshot": None}
            if sensors == "pause" and s.enabled:
                s.enabled = False
                ev = await set_sensor_status(
                    session, s, owner_dev, "paused", in_maintenance=in_maint
                )
                if ev is not None:
                    evs.append(ev)
    entity = _entity(b, device.name)
    dev_name = device.name
    dev_gone: list[int] = []
    dev_sensor_ids: list[int] = []
    if devices in ("pause", "delete") and vs.created:  # linked devices are only unlinked
        from netmon.services import dependencies as deps_svc
        from netmon.services.sensors import sync_device_sensors_status

        for did in vs.created:
            d = await session.get(Device, did)
            if d is None or did == device.id:
                continue
            if devices == "pause" and d.enabled:
                d.enabled = False
                evs += await sync_device_sensors_status(session, d)
            elif devices == "delete":
                dev_sensor_ids += list(
                    (await session.execute(select(Sensor.id).where(Sensor.device_id == did)))
                    .scalars()
                    .all()
                )
                await deps_svc.reset_dependents(session, did)
                await session.delete(d)
                dev_gone.append(did)
    await session.execute(delete(TemplateBinding).where(TemplateBinding.id == b.id))
    if deleted_ids:
        await session.execute(delete(Sensor).where(Sensor.id.in_(deleted_ids)))
    status_deleted: list[int] = []
    if sensors == "delete":
        # the collection-status sensor goes with the last binding of its (device, source)
        await session.flush()
        for src in sources:
            if await svc.source_in_use(session, device.id, src):
                continue
            st = await svc.status_sensor(session, device.id, src)
            if st is not None:
                status_deleted.append(st.id)
        if status_deleted:
            await session.execute(delete(Sensor).where(Sensor.id.in_(status_deleted)))
    await audit.record(
        session,
        actx,
        "binding.delete",
        entity,
        {
            "sensors": [None, sensors],
            "sensor_count": [len(members), None],
            "collection_status_sensors_deleted": [None, len(status_deleted)],
            # [infra-S1] S1-10 (present for a vCenter binding with devices)
            **(
                {
                    "devices": [None, devices],
                    "devices_created": [len(vs.created), None],
                    "devices_linked": [len(vs.linked), None],
                    "devices_deleted": [None, len(dev_gone)],
                }
                if devices is not None
                else {}
            ),
        },
    )
    await server_hosts.binding_deleted(session, device.id, binding_id)  # [infra-S3] S3-08
    await session.commit()
    from netmon.services import events as events_svc

    events_svc.published(rt, evs)
    gone = deleted_ids + status_deleted + dev_sensor_ids
    for did in dev_gone:
        rt.config_changed("device", did, "deleted")
    if gone:
        if rt.alerts is not None:
            await rt.alerts.members_changed([device.id])
        if rt.scheduler:
            rt.scheduler.remove_many(gone)
        if not keep_history:
            rt.spawn(delete_sensor_measurements(rt, gone))
    svc.collector_changed(rt, binding_id)
    rt.config_changed("binding", binding_id, "deleted")
    rt.config_changed("device", device.id, "updated")
    storage_bind.frame(rt, template_id, binding_id, "deleted")  # [infra-S2] S2-09
    sql_store.frame(rt, template_id, binding_id, "deleted")  # [infra-S5] S5-08
    exchange_store.frame(rt, template_id, binding_id, "deleted")  # [infra-S6]
    sharepoint_store.frame(rt, template_id, binding_id, "deleted")  # [infra-S7]
    return {
        "template_id": template_id,
        "device_id": device.id,
        "device_name": dev_name,
        "sensor_count": len(members) + sum(len(vm) for _vb, vm in via_members),
        "deleted": gone,
    }


# ---------------------------------------------------------------- [F0-07b] upgrades
def _no_upgrade() -> ApiError:
    return ApiError(404, "not_found", "No newer version of this template")


async def _newer(b: TemplateBinding) -> dict[str, Any]:
    t = svc.registry_template(b.template_id)
    if t is None or int(t["version"]) <= b.template_version:
        raise _no_upgrade()
    return t


@router.get("/api/bindings/{binding_id}/upgrade")
async def upgrade_preview(binding_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    b = await _binding(session, rt, binding_id)
    t = await _newer(b)
    pv, _snap = up.preview(b, await svc.binding_sensors(session, b.id), t)
    return pv


@router.post("/api/bindings/{binding_id}/upgrade")
async def upgrade_apply(
    binding_id: int, body: UpgradeApply, user: Admin, rt: RT, session: DB, actx: Audit
) -> dict[str, Any]:
    lang = user.language if user.language in ("en", "he") else "en"
    uid = user.id  # read before a probe ends the transaction (that expires `user`)
    # [1.11 H7] the templates the new version includes that the binding has no child for yet:
    # prepared and probed before the binding is locked (a probe ends the transaction)
    kids, kid_probes, kid_links = await _upgrade_children(session, rt, binding_id)
    b = await _binding(session, rt, binding_id, lock="self")
    t = svc.registry_template(b.template_id)
    if (
        t is None
        or int(t["version"]) != body.to_version
        or up.schema2.template_digest(t) != body.digest
    ):
        raise svc.upgrade_stale()
    if int(t["version"]) <= b.template_version:
        raise _no_upgrade()
    frm = b.template_version
    before_params = dict(b.params or {})
    res = await svc.apply_upgrade(
        session, rt, b, t, body.take_new_defaults, lang, params=body.params
    )
    device = await svc.device_or_404(session, b.device_id)
    changes: dict[str, Any] = {
        "template_version": [frm, b.template_version],
        "take_new_defaults": [None, body.take_new_defaults],
    }
    if before_params != b.params:  # params hold no secrets (schema-2 refuses secret names)
        changes["params"] = [before_params, b.params]
    kid_rows = []
    if kids:  # [1.11 H7] the new includes, as a bind creates them (previewed: `includes_added`)
        kid_rows = await _create_children(session, device, b, kids, kid_probes, uid, lang, actx,
                                          kid_links)  # fmt: skip
        changes["includes_added"] = [None, [r["template_id"] for r in kid_rows]]
    if res.get("includes_paused"):
        changes["includes_paused"] = [None, res["includes_paused"]]
    await audit.record(session, actx, "binding.upgrade", _entity(b, device.name), changes)
    out = await svc.binding_out(session, rt, b)
    await session.commit()
    for r in kid_rows:
        if r["linked"] == "child":
            rt.config_changed("binding", r["binding_id"], "created")
            svc.run_soon(rt, r["binding_id"])
    for cid in res.get("includes_paused_ids") or []:
        rt.config_changed("binding", cid, "updated")
        svc.collector_changed(rt, cid)
    from netmon.services import events as events_svc

    events_svc.published(rt, res["events"])
    rt.config_changed("binding", b.id, "updated")
    rt.config_changed("device", b.device_id, "updated")
    svc.after_upgrade(rt, b.id)  # the sets sync with the new definitions at the next collection
    return out


async def _upgrade_children(session: Any, rt: Any, binding_id: int) -> tuple[list, list, dict]:
    """[1.11 H7] (children to create, their probes, template id -> binding id of the existing
    children) of an upgrade to the registry's version of the binding's template."""
    from netmon.links import nested

    b = await session.get(TemplateBinding, binding_id)
    t = svc.registry_template(b.template_id) if b is not None else None
    if b is None or t is None or not t.get("include"):
        return [], [], {}
    have = {
        str(c.template_id): int(c.id)
        for c in await nested.descendants(session, int(b.id))
        if int(c.schema) == 2 and str(c.state) != "paused"
    }
    device = await svc.device_or_404(session, b.device_id)
    cap = int(await svc.setting(session, "infra_param_list_max_items"))
    params = up.new_params(t, b.params)
    kids = await _include_children(session, rt, device, t, params, cap, skip=set(have))
    probes = await _children_probes(session, device.id, kids)
    return kids, probes, have


@router.post("/api/bindings/{binding_id}/upgrade/skip")
async def upgrade_skip(
    binding_id: int, body: UpgradeSkip, _: Admin, rt: RT, session: DB, actx: Audit
) -> dict[str, Any]:
    b = await _binding(session, rt, binding_id, lock="self")
    if body.version <= b.template_version:
        raise validation_error(["body", "version"], "must be newer than the bound version")
    before = b.skipped_version
    b.skipped_version = body.version
    device = await svc.device_or_404(session, b.device_id)
    await audit.record(
        session,
        actx,
        "binding.update",
        _entity(b, device.name),
        {"skipped_version": [before, body.version]},
    )
    await session.flush()
    out = await svc.binding_out(session, rt, b)
    await session.commit()
    rt.config_changed("binding", b.id, "updated")
    return out


@router.post("/api/bindings/{binding_id}/probe-version")
async def probe_version(binding_id: int, _: Admin, rt: RT, session: DB) -> dict[str, Any]:
    b = await _binding(session, rt, binding_id)
    device = await svc.device_or_404(session, b.device_id)
    snap = b.resolved
    probe = await _probe(session, device, snap)
    b = await _binding(session, rt, binding_id, lock="self")
    events = await svc.probe_and_store(session, rt, b, probe)
    await session.flush()
    out = await svc.binding_out(session, rt, b)
    await session.commit()
    from netmon.services import events as events_svc

    events_svc.published(rt, events)
    rt.config_changed("binding", b.id, "updated")
    svc.collector_changed(rt, b.id)
    return out


# ---------------------------------------------------------------- [IT-X20] bindings by template
LIST_LIMIT_DEFAULT = 50
LIST_IDS_MAX = 100

_LIST_SELECT = """
SELECT b.id, b.device_id, d.name AS device_name, d.host AS device_host, b.template_id,
       b.template_version, b.instance_key, b.state, b.version_status,
       b.resolved -> 'template' -> 'name' AS template_name,
       b.resolved #>> '{template,requires,feature}' AS feature, lower(d.name) AS sort_name,
       b.detected_version, b.resolved -> 'template' -> 'version_probe' AS version_probe,
       b.resolved -> 'template' -> 'supported_versions' AS supported_versions,
       b.resolved -> 'template' -> 'best_effort_below' AS best_effort_below,
       b.resolved -> 'source_template' -> 'support_phases' AS support_phases,
       b.detected_facts
FROM template_bindings b JOIN devices d ON d.id = b.device_id
"""


async def _support_ctx(session: Any, rt: Any) -> Any:
    """[infra-S1] S1-17: today in the installation's time zone and the notice setting."""
    from datetime import UTC, datetime

    from netmon.infra.bindings import version as ver

    now = rt.clock.now() if rt is not None else datetime.now(UTC)
    return await ver.support_ctx(session, now)


_SUBTREE = """
WITH RECURSIVE sub(id) AS (
    SELECT id FROM groups WHERE id = :group_id
    UNION ALL
    SELECT g.id FROM groups g JOIN sub ON g.parent_id = sub.id
)
"""


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _filters_digest(filters: dict[str, Any]) -> str:
    import hashlib
    import json

    raw = json.dumps(filters, sort_keys=True, default=str).encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def _encode_cursor(digest: str, row: Any) -> str:
    import base64
    import json

    key = [digest, row.sort_name, row.template_id, row.instance_key, int(row.id)]
    return base64.urlsafe_b64encode(json.dumps(key).encode()).decode().rstrip("=")


def _decode_cursor(cursor: str | None, digest: str) -> tuple[str, str, str, int] | None:
    """The keyset position, or None (first page) for a missing, malformed or other-filters
    cursor (api.md: "a cursor made for other filters -> the first page")."""
    import base64
    import json

    if not cursor:
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        d, name, tid, key, bid = json.loads(raw)
        if d != digest:
            return None
        return str(name), str(tid), str(key), int(bid)
    except (ValueError, TypeError):
        return None


def _parse_ids(raw: str | None) -> list[int] | None:
    if raw is None:
        return None
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if (
        not parts
        or len(parts) > LIST_IDS_MAX
        or not all(p.isdigit() and len(p) <= 18 for p in parts)
    ):
        raise validation_error(
            ["query", "ids"], f"comma-separated binding ids, at most {LIST_IDS_MAX}"
        )
    return sorted({int(p) for p in parts})


@router.get("/api/bindings")
async def list_all_bindings(
    user: Viewer,
    rt: RT,
    session: DB,
    template: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    group_id: Annotated[int | None, Query()] = None,
    device_id: Annotated[int | None, Query()] = None,
    ids: Annotated[str | None, Query(max_length=2000)] = None,
    state: Annotated[Literal["active", "paused"] | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    cursor: Annotated[str | None, Query(max_length=4096)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = LIST_LIMIT_DEFAULT,
) -> dict[str, Any]:
    """api.md "`GET /api/bindings` — bindings by template" (IT-X20): every binding whose device
    the caller can see, filtered (AND), ordered by device name (case-insensitive), template id,
    instance key, id; keyset paging; `total` under the filters. Two statements per page (the
    page and the count; one more to check a `group_id`), whatever the page size."""
    from sqlalchemy import text as sql_text

    from netmon.dashboards.data.principal import Principal
    from netmon.dashboards.transfer import Infra
    from netmon.schemas.infra import BindingListItem
    from netmon.templates import registry

    svc.require_infra(rt)
    id_list = _parse_ids(ids)
    if group_id is not None:
        found = (
            await session.execute(sql_text("SELECT 1 FROM groups WHERE id = :g"), {"g": group_id})
        ).first()
        if found is None:
            raise ApiError(404, "not_found", "Group not found")
    # [1.11] schema-2 bindings only: template_bindings also holds the device-template links
    where: list[str] = ["b.schema = 2"]
    params: dict[str, Any] = {}
    # visibility (the rule of GET /api/views): a signed-in user sees every device today; a
    # principal with a group scope narrows the list here, with no client change
    allowed = Principal.for_user(user).allowed_groups(None)
    if allowed is not None:
        where.append("d.group_id = ANY(:allowed)")
        params["allowed"] = sorted(allowed)
    if template is not None:
        where.append("b.template_id = :template")
        params["template"] = template
    if group_id is not None:
        where.append("d.group_id IN (SELECT id FROM sub)")
        params["group_id"] = group_id
    if device_id is not None:
        where.append("b.device_id = :device_id")
        params["device_id"] = device_id
    if id_list is not None:
        where.append("b.id = ANY(:ids)")
        params["ids"] = id_list
    if state is not None:
        where.append("b.state = :state")
        params["state"] = state
    if q:
        where.append(
            "(d.name ILIKE :q ESCAPE '\\' OR coalesce(d.host, '') ILIKE :q ESCAPE '\\' "
            "OR b.instance_key ILIKE :q ESCAPE '\\')"
        )
        params["q"] = _like(q)
    digest = _filters_digest(
        {"t": template, "g": group_id, "d": device_id, "i": id_list, "s": state, "q": q or ""}
    )
    prefix = _SUBTREE if group_id is not None else ""
    cond = " AND ".join(where) or "TRUE"
    total = int(
        await session.scalar(
            sql_text(
                f"{prefix}SELECT count(*) FROM template_bindings b "  # noqa: S608 - fixed clauses
                f"JOIN devices d ON d.id = b.device_id WHERE {cond}"
            ),
            params,
        )
        or 0
    )
    pos = _decode_cursor(cursor, digest)
    page_cond = cond
    page_params = {**params, "lim": limit + 1}
    if pos is not None:
        page_cond += (
            " AND (lower(d.name), b.template_id, b.instance_key, b.id) > (:c1, :c2, :c3, :c4)"
        )
        page_params.update(c1=pos[0], c2=pos[1], c3=pos[2], c4=pos[3])
    rows = (
        await session.execute(
            sql_text(
                f"{prefix}{_LIST_SELECT} WHERE {page_cond} "  # noqa: S608 - fixed clauses
                "ORDER BY lower(d.name), b.template_id, b.instance_key, b.id LIMIT :lim"
            ),
            page_params,
        )
    ).all()
    more = len(rows) > limit
    rows = rows[:limit]
    lang = user.language if user.language in ("en", "he") else "en"
    infra = Infra(templates=registry.current().service_by_id, lang=lang)
    items = []
    from netmon.infra.bindings import version as ver

    sctx = await _support_ctx(session, rt)  # [infra-S1] S1-17: computed at read time
    status_support = {
        r.id: ver.support_view(
            {
                "template": {
                    "version_probe": r.version_probe,
                    "supported_versions": r.supported_versions,
                    "best_effort_below": r.best_effort_below,
                },
                "source_template": {"support_phases": r.support_phases or []},
            },
            r.detected_version,
            r.version_status,
            sctx,
            facts=r.detected_facts,  # [infra-S3] the platform rule
        )
        for r in rows
    }
    for r in rows:
        tname = r.template_name if isinstance(r.template_name, dict) else {}
        label = f"{r.device_name} / {infra.template_name(r.template_id)}"
        if r.instance_key:
            label += f" ({r.instance_key})"
        items.append(
            BindingListItem(
                id=r.id,
                device={"id": r.device_id, "name": r.device_name, "host": r.device_host or ""},
                template_id=r.template_id,
                template_name={
                    "en": str(tname.get("en") or r.template_id),
                    "he": str(tname.get("he") or tname.get("en") or r.template_id),
                },
                template_version=r.template_version,
                instance_key=r.instance_key,
                state=r.state,
                feature_on=bool(r.feature) and bool(rt.features.enabled(r.feature)),
                version_status=status_support[r.id][0],
                support=status_support[r.id][1],
                label=label,
            ).model_dump()
        )
    return {
        "items": items,
        "total": total,
        "next_cursor": _encode_cursor(digest, rows[-1]) if more and rows else None,
    }
