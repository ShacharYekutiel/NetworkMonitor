"""[profiles] Connection profiles (api.md "[profiles] Connection profiles"). Admin only: every
route depends on `require_admin` (a viewer or viewer token gets `403 forbidden`).

Secrets are write-only (responses carry null + `*_set`), never logged and never audited (the
audit masks them as "***"). A connection test is read-only probing: one SNMP GET of the system
group, or an SSH login (plus, with a known driver, its prompt / session-only setup commands);
no backup or other command, nothing stored, no host key pinned."""

from __future__ import annotations

import asyncio
import time
from typing import Any, cast

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import func, select, text

from netmon.api.common import commit_or_conflict, flush_or_conflict
from netmon.api.deps import DB, RT, Admin, Audit, Page, require_admin
from netmon.api.errors import ApiError, not_found, validation_error
from netmon.models import ConnectionProfile, Device
from netmon.schemas import (
    ConnectionProfileIn,
    ConnectionProfilePatch,
    ProfileTestIn,
    ProfileTestNewIn,
)
from netmon.services import audit, conn_profiles, secretbox
from netmon.services.serialize import page

router = APIRouter(dependencies=[Depends(require_admin)])

SNMP_TEST_OIDS = ("1.3.6.1.2.1.1.1.0", "1.3.6.1.2.1.1.2.0", "1.3.6.1.2.1.1.5.0")
SNMP_TEST_MAX_S = 30.0
SSH_TEST_MAX_S = 60.0
SYS_DESCR_MAX = 300


def _like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _check_kind(kind: str, loc: list[str | int], rt: Any = None) -> conn_profiles.KindSpec:
    sp = conn_profiles.ALL_KINDS.get(kind)
    if sp is None:
        raise validation_error(loc, f"unknown kind (one of {sorted(conn_profiles.ALL_KINDS)})")
    if sp.node_table and rt is not None:  # [infra-F0] / [infra-S2] the kind's own area ON
        from netmon.infra.credentials import require_kind

        require_kind(rt, kind)
    return sp


async def _unique_name(session: DB, kind: str, name: str, exclude: int | None) -> None:
    q = select(ConnectionProfile.id).where(
        ConnectionProfile.kind == kind, func.lower(ConnectionProfile.name) == name.lower()
    )
    if exclude is not None:
        q = q.where(ConnectionProfile.id != exclude)
    if (await session.execute(q)).first():
        raise ApiError(
            409,
            "conflict",
            "A connection profile of this kind already has this name",
            [{"field": "name"}],
        )


async def _check_policy(session: DB, kind: str, pending: Any) -> None:
    """[infra-S5] the save rules of a node-table kind that read a setting (db / winrm: NTLM)."""
    if kind in ("db", "winrm", "ldap", "psrp"):  # [infra-S6] ldap / psrp
        from netmon.infra.credentials import check_policy

        await check_policy(session, kind, pending)


async def _expand_account(
    session: DB, kind: str, raw: Any, p: ConnectionProfile | None
) -> tuple[Any, int | None]:
    """[idea-S9] `credentials.account_id`: the shared account's login in place of a typed one
    (kinds winrm / ldap / psrp / db). Other kinds: unchanged (an `account_id` is refused)."""
    from netmon.infra import accounts

    if kind not in accounts.ACCOUNT_KINDS and not (isinstance(raw, dict) and "account_id" in raw):
        return raw, None
    stored = None
    if p is not None:
        from netmon.infra import credentials as cr

        stored = cr.open_data(p.data, cr.profile_owner(p.id))[0]
    return await accounts.expand(session, kind, raw, stored)


async def _test_account(session: DB, kind: str, raw: Any) -> Any:
    """[idea-S9] A test of unsaved values that name a shared account: its login, typed (the
    stored-secret rules then see an entered secret, as when the user types it)."""
    if not (isinstance(raw, dict) and raw.get("account_id") is not None):
        if isinstance(raw, dict) and "account_id" in raw:
            raw = {k: v for k, v in raw.items() if k != "account_id"}
        return raw
    from netmon.infra import accounts

    return (await accounts.expand(session, kind, raw, None))[0]


def _mark_account(kind: str, pending: Any, account_id: int | None) -> Any:
    from netmon.infra import accounts

    if kind not in accounts.ACCOUNT_KINDS or not isinstance(pending, dict):
        return pending
    accounts.check_auth(kind, pending, account_id)
    return accounts.mark(pending, account_id)


def _entity(p: Any) -> audit.Entity:
    return audit.entity("connection_profile", p.id, p.name)


def _audit_values(p: ConnectionProfile) -> dict[str, Any]:
    sp = conn_profiles.ALL_KINDS[p.kind]
    # SNMP: plaintext (community / v3 keys masked as "***" by the audit); SSH: the stored
    # form (every `*_enc` is masked as "***")
    creds = (
        sp.audit_view(p.data, p.id)
        if p.kind == "snmp" or sp.node_table  # [infra-F0] http_api: password / token "***"
        else dict(p.data or {})
    )
    return {
        "kind": p.kind,
        "name": p.name,
        "description": p.description,
        "credentials": creds,
    }


async def _counts(session: DB) -> tuple[dict[int, dict[str, int]], dict[int, int]]:
    from netmon.services.status import load_inventory

    direct = await conn_profiles.direct_counts(session)
    eff = await conn_profiles.effective_counts(session, await load_inventory(session))
    return direct, eff


async def _out(session: DB, p: ConnectionProfile) -> dict[str, Any]:
    direct, eff = await _counts(session)
    return conn_profiles.profile_out(p, conn_profiles.usage_out(p.id, direct, eff))


async def _get(session: DB, profile_id: int) -> ConnectionProfile:
    p = await session.get(ConnectionProfile, profile_id)
    if p is None:
        raise not_found("Connection profile")
    return p


# ---------------------------------------------------------------- CRUD
@router.get("/api/connection-profiles")
async def list_profiles(
    _: Admin,
    session: DB,
    pg: Page,
    kind: str | None = Query(default=None, max_length=32),
    q: str | None = Query(default=None, max_length=128),
) -> dict[str, Any]:
    stmt = select(ConnectionProfile)
    if kind:
        _check_kind(kind, ["query", "kind"])
        stmt = stmt.where(ConnectionProfile.kind == kind)
    if q:
        stmt = stmt.where(ConnectionProfile.name.ilike(f"%{_like(q)}%", escape="\\"))
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (
        (
            await session.execute(
                stmt.order_by(
                    ConnectionProfile.kind,
                    func.lower(ConnectionProfile.name),
                    ConnectionProfile.id,
                )
                .offset(pg.offset)
                .limit(pg.page_size)
            )
        )
        .scalars()
        .all()
    )
    direct, eff = await _counts(session)
    items = [conn_profiles.profile_out(p, conn_profiles.usage_out(p.id, direct, eff)) for p in rows]
    return page(items, total, pg.page, pg.page_size)


@router.post("/api/connection-profiles", status_code=201)
async def create_profile(
    body: ConnectionProfileIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    sp = _check_kind(body.kind, ["body", "kind"], rt)
    await _unique_name(session, body.kind, body.name, None)
    raw, account_id = await _expand_account(session, body.kind, body.credentials, None)
    incoming = conn_profiles.validate_credentials(body.kind, raw, ("body", "credentials"))
    pending = sp.prepare(incoming, None, None, rt.secret_key, ("body", "credentials"))
    pending = _mark_account(body.kind, pending, account_id)
    await _check_policy(session, body.kind, pending)  # [infra-S5] ntlm_disabled (db)
    p = ConnectionProfile(
        kind=body.kind,
        name=body.name,
        description=body.description,
        data=sp.strip(pending),  # secrets sealed after the flush (the id is in the AAD)
    )
    session.add(p)
    await flush_or_conflict(session)
    p.data = sp.store(pending, p.id)
    sk = conn_profiles.secret_keys(p.kind)  # [infra-S3] the kind's declared secret fields
    await audit.record(
        session,
        ctx,
        "connection_profile.create",
        _entity(p),
        audit.created(_audit_values(p), sk),
        secret_keys=sk,
    )
    await commit_or_conflict(session)
    await session.refresh(p)
    rt.config_changed("connection_profile", p.id, "created")
    return await _out(session, p)


@router.get("/api/connection-profiles/{profile_id}")
async def get_profile(profile_id: int, _: Admin, session: DB) -> dict[str, Any]:
    return await _out(session, await _get(session, profile_id))


@router.patch("/api/connection-profiles/{profile_id}")
async def patch_profile(
    profile_id: int, body: ConnectionProfilePatch, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    p = await _get(session, profile_id)
    fields = body.model_fields_set
    if "kind" in fields and body.kind != p.kind:
        raise validation_error(["body", "kind"], "the kind of a profile cannot be changed")
    sp = conn_profiles.ALL_KINDS[p.kind]
    if sp.node_table:  # [infra-S2] an edit needs the kind's area ON (reading / deleting: never)
        from netmon.infra.credentials import require_kind

        require_kind(rt, p.kind)
    before = _audit_values(p)
    if "name" in fields and body.name is not None and body.name != p.name:
        if body.name.lower() != p.name.lower():
            await _unique_name(session, p.kind, body.name, p.id)
        p.name = body.name
    if "description" in fields and body.description is not None:
        p.description = body.description
    if "credentials" in fields and body.credentials is not None:
        raw, account_id = await _expand_account(session, p.kind, body.credentials, p)
        incoming = conn_profiles.validate_credentials(p.kind, raw, ("body", "credentials"))
        pending = sp.prepare(incoming, p.data, p.id, rt.secret_key, ("body", "credentials"))
        pending = _mark_account(p.kind, pending, account_id)
        await _check_policy(session, p.kind, pending)  # [infra-S5] ntlm_disabled (db)
        new = sp.store(pending, p.id)
        if p.kind == "snmp":
            # [1.7.0] a secret that cannot be decrypted stays until the user enters one
            new = secretbox.keep_unreadable(
                new,
                p.data,
                secretbox.SNMP_FIELDS,
                secretbox.conn_profile_owner(p.id),
                lambda f: getattr(incoming, f, None),
            )
            old_plain = sp.audit_view(p.data, p.id)
            # an unreadable secret reads as None, so an explicit "" clear of it changes no
            # plain value: it still has to reach the stored data
            cleared = any(
                (p.data or {}).get(f + secretbox.ENC) and not new.get(f + secretbox.ENC)
                for f in secretbox.SNMP_FIELDS
            )
            if pending != old_plain or cleared:  # unchanged values re-sent: no rewrite
                p.data = new
        elif sp.node_table:  # [infra-F0] re-sealing gives new ciphertext: compare plaintext
            if pending != sp.audit_view(p.data, p.id):
                p.data = new
        elif new != p.data:
            p.data = new
    sk = conn_profiles.secret_keys(p.kind)  # [infra-S3] the kind's declared secret fields
    changes = audit.diff(before, _audit_values(p), sk)
    if changes:
        await audit.record(
            session, ctx, "connection_profile.update", _entity(p), changes, secret_keys=sk
        )
        if sp.node_table:  # [infra-F0] a profile edit clears its authentication back-off
            from netmon.infra import backoff

            await backoff.clear_credential(session, f"profile:{p.id}")
    if p.kind == "http_api":  # [infra-S7] NL-V 5: never a credential beside a vhost check
        from netmon.infra.bindings import vhost_guard

        await session.flush()
        name = await vhost_guard.vhost_credential_conflict(session, profile_id=p.id)
        if name is not None:
            raise validation_error(["body", "credentials"], vhost_guard.vhost_save_message(name))
    await commit_or_conflict(session)
    await session.refresh(p)
    rt.config_changed("connection_profile", p.id, "updated")
    return await _out(session, p)


@router.delete("/api/connection-profiles/{profile_id}", status_code=204)
async def delete_profile(profile_id: int, _: Admin, rt: RT, session: DB, ctx: Audit) -> Response:
    row, counts = await conn_profiles.lock_for_delete(session, profile_id)
    if row is None:
        raise not_found("Connection profile")
    if any(counts.values()):
        raise ApiError(409, "profile_in_use", "The connection profile is in use", [counts])
    p = await _get(session, profile_id)
    sk = conn_profiles.secret_keys(p.kind)  # [infra-S3] the kind's declared secret fields
    await audit.record(
        session,
        ctx,
        "connection_profile.delete",
        _entity(p),
        audit.deleted(_audit_values(p), sk),
        secret_keys=sk,
    )
    await session.execute(text("DELETE FROM connection_profiles WHERE id = :i"), {"i": profile_id})
    try:
        await session.commit()
    except Exception as exc:  # the FK (RESTRICT) is the last safety net
        await session.rollback()
        if "fk_cpa_profile_kind" in str(exc):
            raise ApiError(409, "profile_in_use", "The connection profile is in use") from None
        raise
    rt.config_changed("connection_profile", profile_id, "deleted")
    return Response(status_code=204)


@router.get("/api/connection-profiles/{profile_id}/usage")
async def profile_usage(profile_id: int, _: Admin, session: DB) -> dict[str, Any]:
    await _get(session, profile_id)
    return await conn_profiles.usage(session, profile_id)


# ---------------------------------------------------------------- tests (read-only)
def _single_host(host: str) -> str:
    from netmon.discovery.targets import TargetError, parse_target

    try:
        kind, value = parse_target(0, host)
    except TargetError as exc:
        raise validation_error(["body", "host"], exc.message) from None
    if kind == "v4":
        lo, hi = cast(tuple[int, int], value)
        if lo != hi or "/" in host:
            raise validation_error(["body", "host"], "a single address or host name is required")
        import ipaddress

        return str(ipaddress.IPv4Address(lo))
    return str(value)


async def _target(session: DB, body: ProfileTestIn) -> tuple[str, Device | None, str]:
    if (body.device_id is None) == (body.host is None):
        raise validation_error(["body", "device_id"], "give device_id or host (one of them)")
    if body.device_id is not None:
        d = await session.get(Device, body.device_id)
        if d is None:
            raise not_found("Device")
        return d.host, d, f"device:{d.id}"
    host = _single_host(body.host or "")
    return host, None, f"host:{host}"


async def _run_test(
    rt: RT,
    session: DB,
    ctx: Any,
    kind: str,
    stored: Any,
    profile_id: int | None,
    profile_name: str | None,
    body: ProfileTestIn,
    entity_id: int | None = None,
) -> dict[str, Any]:
    """`stored`: the profile's stored data (`profile_id` set) or, for unsaved values, the
    pending form (SNMP plaintext, `profile_id` None). `entity_id`: the audited profile."""
    host, device, target = await _target(session, body)
    driver: Any = None
    host_key: dict[str, Any] | None = None
    if (
        kind not in ("http_api", "vsphere", "storage_api", "winrm", "db", "ldap", "psrp", "ipmi")
        and body.port is not None
    ):  # [infra-S6] ldap / psrp: the port went through the NL-1 gate
        raise validation_error(  # IT-X16; [infra-S3] winrm too
            ["body", "port"],
            "port is only valid for http_api, vsphere, storage_api and winrm profiles",
        )
    if kind != "db" and body.instance is not None:  # [infra-S5]
        raise validation_error(["body", "instance"], "instance is only valid for db profiles")
    if kind != "psrp" and body.server_device_id is not None:  # [infra-S6]
        raise validation_error(
            ["body", "server_device_id"], "server_device_id is only valid for psrp profiles"
        )
    if kind == "ssh":
        driver, host_key = await _ssh_prepare(rt, session, device, body)
    elif kind != "http_api" and body.path is not None:
        raise validation_error(["body", "path"], "path is only valid for http_api profiles")
    elif body.driver is not None:
        raise validation_error(["body", "driver"], "driver is only valid for SSH profiles")
    await session.close()
    ok = False
    try:
        if kind == "snmp":
            out = await _snmp_test(rt, host, stored, profile_id)
        elif kind == "http_api":  # [infra-F0] F0-08
            from netmon.infra import credentials as cr
            from netmon.infra.http_test import http_api_test

            plain = (
                cr.open_data(stored, cr.profile_owner(profile_id))[0]
                if profile_id is not None
                else dict(stored or {})
            )
            out = await http_api_test(host, cr.session_secret(plain), body.path or "/", body.port)
        elif kind == "vsphere":  # [infra-S1] S1-07 shell; the steps are S1-09's
            out = await _vsphere_test(rt, host, stored, profile_id, body.port)
        elif kind == "storage_api":  # [infra-S2] S2-04
            out = await _storage_test(rt, host, stored, profile_id, body.port)
        elif kind == "winrm":  # [infra-S3] S3-04 (never the SSH test)
            out = await _winrm_test(rt, host, stored, profile_id, body.port)
        elif kind == "db":  # [infra-S5] S5-04 (never the SSH test; NL-1 gate already applied)
            out = await _db_test(rt, host, stored)
        elif kind == "ldap":  # [infra-S6] S6-03 (the credential's own DCs; NL-1 gate applied)
            from netmon.infra.exchange import conntest as exch_conntest

            out = await exch_conntest.ldap_test(stored)
        elif kind == "ipmi":  # [1.11 stage E] one `mc info` read (never the SSH test)
            from netmon.infra import credentials as cr
            from netmon.infra.ipmi import conntest as ipmi_conntest

            plain = (
                cr.open_data(stored, cr.profile_owner(profile_id))[0]
                if profile_id is not None
                else dict(stored or {})
            )
            sec = cr.ipmi_session_secret(plain)
            if body.port is not None:
                sec["port"] = body.port
            from netmon.api.bindings import _exec_ctx

            async with rt.sessionmaker() as s2:
                ectx = await _exec_ctx(s2)
            out = await ipmi_conntest.run(host, sec, ectx)
        elif kind == "psrp":  # [infra-S6] S6-03 (a member server; NL-1 gate applied)
            from netmon.infra.exchange import conntest as exch_conntest

            out = await exch_conntest.psrp_test(rt, stored["server"], stored["secret"],
                                                stored["limits"])  # fmt: skip
        else:
            out = await _ssh_test(host, stored, driver, host_key, rt.secret_key)
        ok = True
        return with_causes(out, host, body.port)
    except ApiError as exc:
        error_causes(exc, host, body.port)
        raise
    finally:
        await audit.record_now(
            rt,
            ctx,
            "connection_profile.test",
            audit.entity("connection_profile", entity_id, profile_name),
            {"target": [None, target], "ok": [None, ok]},
        )


def with_causes(out: dict[str, Any], host: Any, port: Any) -> dict[str, Any]:
    """[1.10.0] owner item 3: each failed step of a Test answer whose detail is a connection
    failure gains `cause` and `hints` (`netmon.util.netcause`); nothing else changes."""
    from netmon.util import netcause

    netcause.annotate_steps(out.get("steps"), host=host, port=port)
    return out


def error_causes(exc: ApiError, host: Any, port: Any) -> None:
    """[1.10.0] owner item 3: a failed Test (`502`): the failed steps in `details[0].steps`
    gain `cause` / `hints`, and the error object gains `cause` / `hints` (the first failed
    step's, else the message's) when it is a connection failure. Existing members unchanged."""
    from netmon.util import netcause

    if exc.status != 502:
        return
    d0 = exc.details[0] if exc.details and isinstance(exc.details[0], dict) else {}
    first = netcause.annotate_steps(d0.get("steps"), host=host, port=port)
    if first is not None:
        exc.extra.update(cause=first["cause"], hints=first["hints"])
        return
    step = d0.get("step") if isinstance(d0.get("step"), str) else None
    if d0.get("steps"):  # a failed step that is no connection failure (auth, query, …)
        return
    d = netcause.describe(
        exc.message, host=host, port=port, step=step, cls=d0.get("reason") or d0.get("error")
    )
    if d is not None:
        exc.extra.update(cause=d["cause"], hints=d["hints"])


async def _vsphere_test(
    rt: RT, host: str, stored: Any, profile_id: int | None, port: int | None
) -> dict[str, Any]:
    """[infra-S1] `vsphere` connection test (api.md § [infra-S1] Endpoints): the plaintext
    credential (unsaved values or the profile's) and the port (the request's, else the
    credential's, else 443) go to `netmon.infra.vsphere.conntest.run`; until that module exists
    (or pyVmomi is not installed) the test fails at the `connect` step. Never stores anything."""
    from netmon.infra import credentials as cr

    plain = (
        cr.open_data(stored, cr.profile_owner(profile_id))[0]
        if profile_id is not None
        else dict(stored or {})
    )
    secret = cr.vsphere_session_secret(plain)
    if port is not None:
        secret["port"] = port
    from netmon.infra.inventory import sources
    from netmon.infra.vsphere import client, conntest

    if not client.installed():
        step = {
            "step": "connect",
            "ok": False,
            "detail": "vSphere collector not installed",
            "ms": 0,
        }
        raise ApiError(
            502,
            "vsphere_error",
            "vSphere test failed at connect: vSphere collector not installed",
            [{"step": "connect", "steps": [step], "certificate_sha256": None}],
        )
    async with rt.sessionmaker() as session:
        from netmon.services import settings as settings_svc

        protection = bool(await settings_svc.get(session, "infra_vsphere_block_excess_privileges"))
        batch = int(await settings_svc.get(session, "infra_vsphere_privilege_batch"))
    ok, body = await conntest.run(host, secret, protection_on=protection, batch=batch)
    if not ok:
        raise ApiError(
            502,
            "vsphere_error",
            body["message"],
            [{k: body[k] for k in ("step", "steps", "certificate_sha256", "message_l10n")}],
        )
    body["privileges"] = sources.privileges_out(body["privileges"], body["privileges"]["blocking"])
    return body


async def _storage_test(
    rt: RT, host: str, stored: Any, profile_id: int | None, port: int | None
) -> dict[str, Any]:
    """[infra-S2] S2-04 `storage_api` connection test (api.md § [infra-S2] Endpoints): the
    plaintext credential (unsaved values or the profile's) goes to
    `netmon.infra.rest.conntest.run` (GETs only; nothing stored, never pins, never accepts).
    `502 storage_api_error` names the step; `message` carries no credential material."""
    from netmon.infra import credentials as cr
    from netmon.infra.rest import conntest
    from netmon.infra.storage import sources as st_sources
    from netmon.services import settings as settings_svc

    plain = (
        cr.open_data(stored, cr.profile_owner(profile_id))[0]
        if profile_id is not None
        else dict(stored or {})
    )
    secret = cr.storage_session_secret(plain)
    async with rt.sessionmaker() as session:
        protection = bool(await settings_svc.get(session, "infra_storage_block_excess_privileges"))
    ok, body = await conntest.run(host, secret, protection_on=protection, port=port)
    if not ok:
        keys = ("step", "steps", "certificate_sha256", "reason", "message_l10n")
        raise ApiError(502, "storage_api_error", body["message"], [{k: body[k] for k in keys}])
    rep = body["privileges"]
    body["privileges"] = st_sources.privileges_out(rep, rep["blocking"], True)
    return body


async def _winrm_test(
    rt: RT, host: str, stored: Any, profile_id: int | None, port: int | None
) -> dict[str, Any]:
    """[infra-S3] S3-04 `winrm` connection test (api.md § [infra-S3] Endpoints; architecture
    § IT.8.7): the plaintext credential (unsaved values or the profile's) goes to
    `netmon.infra.winrm.conntest.run` under the installation's protections, after the process
    krb5.conf is brought up to date (`kerberos_conf.refresh`: a credential / profile edit takes
    effect at once). Reads only; nothing stored, never pins, never accepts. `502 winrm_error`
    names the step and the reason; `message` carries no credential material."""
    from netmon import kerberos_conf
    from netmon.infra import credentials as cr
    from netmon.infra.storage.sources import privileges_out
    from netmon.infra.winrm import auth as winrm_auth
    from netmon.infra.winrm import conntest as winrm_conntest
    from netmon.services import settings as settings_svc

    plain = (
        cr.open_data(stored, cr.profile_owner(profile_id))[0]
        if profile_id is not None
        else dict(stored or {})
    )
    secret = cr.winrm_session_secret(plain)
    async with rt.sessionmaker() as session:
        protection = bool(await settings_svc.get(session, "infra_winrm_block_excess_privileges"))
        policy = winrm_auth.Policy(
            https_only=bool(await settings_svc.get(session, "infra_winrm_https_only")),
            ntlm_allowed=bool(await settings_svc.get(session, "infra_ntlm_allowed")),
        )
    if (plain.get("auth") or "kerberos") == "kerberos":
        await kerberos_conf.refresh(rt)
    ok, out = await winrm_conntest.run(
        host,
        secret,
        policy,
        protection_on=protection,
        port=port,
        kdc_required_with_sso=kerberos_conf.kdc_required_with_sso(plain),
    )
    if not ok:
        keys = ("step", "steps", "certificate_sha256", "reason", "message_l10n", "kerberos")
        raise ApiError(502, "winrm_error", out["message"], [{k: out[k] for k in keys}])
    rep = out["privileges"]
    out["privileges"] = privileges_out(rep, rep["blocking"], True)
    return out


async def _db_test(rt: RT, host: str, plain: Any) -> dict[str, Any]:
    """[infra-S5] S5-04 `db` connection test (api.md § [infra-S5] Endpoints; architecture
    § IT.10.3 / IT.10.4 / IT.10.7). `plain`: the plaintext credential the NL-1 gate built
    (`db_test_form` / `db_profile_test_form`: a stored secret only for the device whose effective
    `db` credential it is, with unchanged travel rules), the request's port / instance merged.
    The installation's limits and protections, krb5.conf brought up to date for Kerberos, then
    `netmon.infra.sql.conntest.run`. Reads only; nothing stored, never pins, never accepts.
    `502 db_error` names the step and the reason; no message carries credential material."""
    from netmon import kerberos_conf
    from netmon.infra import credentials as cr
    from netmon.infra.sql import conntest as sql_conntest
    from netmon.infra.sql.session import SqlLimits
    from netmon.infra.sql.store import privileges_out  # SQL Server's own entry and note texts
    from netmon.services import settings as settings_svc

    plain = dict(plain or {})
    secret = cr.db_session_secret(plain)
    async with rt.sessionmaker() as session:

        async def get(key: str) -> Any:
            return await settings_svc.get(session, key)

        protection = bool(await get("infra_sql_block_excess_privileges"))
        limits = SqlLimits(
            statement_timeout_s=float(await get("infra_sql_statement_timeout_s")),
            lock_timeout_ms=int(await get("infra_sql_lock_timeout_ms")),
            browser_timeout_ms=int(await get("infra_sql_browser_timeout_ms")),
            max_rows=int(await get("infra_query_max_rows")),
            privilege_db_batch=int(await get("infra_sql_privilege_db_batch")),
            privilege_skip_dbs=str(await get("infra_sql_privilege_skip_dbs") or ""),
            ntlm_allowed=bool(await get("infra_ntlm_allowed")),
        )
    if secret.get("auth") == "kerberos":
        await kerberos_conf.refresh(rt)
    ok, out = await sql_conntest.run(
        host,
        secret,
        limits,
        protection_on=protection,
        kdc_required_with_sso=secret.get("auth") == "kerberos"
        and kerberos_conf.kdc_required_with_sso(plain),
    )
    if not ok:
        keys = ("step", "steps", "certificate_sha256", "reason", "message_l10n", "kerberos")
        raise ApiError(502, "db_error", out["message"], [{k: out[k] for k in keys}])
    rep = out["privileges"]
    out["privileges"] = privileges_out(rep, rep["blocking"], True)
    return out


async def _snmp_test(rt: RT, host: str, stored: Any, profile_id: int | None) -> dict[str, Any]:
    from netmon.poller.snmp_client import DEFAULT_SNMP, SnmpError, as_text, snmp_get
    from netmon.services import secretbox

    plain = (
        secretbox.open_conn_profile_snmp(stored, profile_id)
        if profile_id is not None
        else dict(stored)
    )
    creds = {**DEFAULT_SNMP, **(plain or {})}
    t0 = time.monotonic()
    try:
        async with rt.semaphore:
            values = await asyncio.wait_for(
                snmp_get(host, creds, list(SNMP_TEST_OIDS)), SNMP_TEST_MAX_S
            )
    except TimeoutError:
        raise ApiError(502, "snmp_error", "SNMP test failed: timeout") from None
    except SnmpError as exc:
        raise ApiError(502, "snmp_error", f"SNMP test failed: {exc}"[:500]) from None
    descr, oid, name = (values.get(o) for o in SNMP_TEST_OIDS)
    return {
        "ok": True,
        "kind": "snmp",
        "host": host,
        "ms": int((time.monotonic() - t0) * 1000),
        "version": creds.get("version") or "v2c",
        "sys_name": as_text(name) or None if name is not None else None,
        "sys_descr": (as_text(descr)[:SYS_DESCR_MAX] or None) if descr is not None else None,
        "sys_object_id": str(oid) if oid is not None else None,
    }


async def _ssh_prepare(
    rt: RT, session: DB, device: Device | None, body: ProfileTestIn
) -> tuple[Any, dict[str, Any] | None]:
    """(driver or None, the device's host-key row or None)."""
    from netmon.configbackup import drivers, service

    if body.driver is not None and drivers.get(body.driver) is None:
        raise validation_error(["body", "driver"], "unknown driver")
    host_key = None
    driver_id = body.driver
    if device is not None:
        ctxs = await service.load_contexts(session, rt.secret_key, [device.id], with_status=False)
        if ctxs:
            host_key = ctxs[0].host_key
            driver_id = driver_id or ctxs[0].driver
    return (drivers.get(driver_id) if driver_id else None), host_key


def _ssh_error(
    code: str, message: str, step: str, steps: list[dict[str, Any]] | None = None
) -> ApiError:
    return ApiError(
        502,
        "ssh_error",
        f"{code}: {message}"[:500],
        [{"error": code, "step": step, "steps": steps or []}],
    )


async def _ssh_test(
    host: str, stored: Any, driver: Any, host_key: dict[str, Any] | None, secret_key: str
) -> dict[str, Any]:
    from netmon.configbackup import credentials, normalize
    from netmon.configbackup.session import HostKeyInfo, SessionError, run_session

    try:
        creds = credentials.decrypt(stored or {}, secret_key)
    except credentials.CredentialsUnreadable:
        raise _ssh_error(
            "no_credentials", "The SSH credentials cannot be decrypted", "auth"
        ) from None

    def check(info: HostKeyInfo) -> bool:
        # a device's pinned key is enforced; otherwise the key is only reported. Never pins.
        if host_key is None:
            return True
        return normalize.host_key_decision(host_key, info.fingerprint) == "accept"

    t0 = time.monotonic()
    try:
        result = await run_session(
            host, creds, driver, check, total_timeout=SSH_TEST_MAX_S, commands=False
        )
    except SessionError as exc:
        raise _ssh_error(exc.code, exc.message, exc.step, exc.steps) from None
    return {
        "ok": True,
        "kind": "ssh",
        "host": host,
        "ms": int((time.monotonic() - t0) * 1000),
        "steps": result.steps,
        "driver": driver.id if driver is not None else None,
    }


async def _check_secret_target(session: DB, p: ConnectionProfile, body: ProfileTestIn) -> None:
    """[1.8.1] A saved profile's stored secret goes only to a device that uses the profile:
    its effective credentials for the kind resolve to it (assigned directly, or inherited
    through its groups). Testing against a typed host, or a device outside the profile's
    use, needs every secret the test would send entered again in `credentials`: `422
    secret_required`, details name the fields. Nothing is sent before this check."""
    missing = conn_profiles.stored_secrets_used(p.kind, p.data, p.id, body.credentials)
    if not missing:
        return
    if body.device_id is not None and body.host is None:
        d = await session.get(Device, body.device_id)
        if d is None:
            raise not_found("Device")
        if await conn_profiles.device_may_use(session, p.kind, d, p.id):
            return
        why = "the device does not use this profile"
    else:
        why = "the target is not a device that uses this profile"
    raise ApiError(
        422,
        "secret_required",
        f"Enter the secret again to test the profile against this target ({why})",
        [{"loc": ["body", "credentials", f], "msg": "required for this target"} for f in missing],
    )


@router.post("/api/connection-profiles/test")
async def test_new_profile(
    body: ProfileTestNewIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    """A profile not saved yet (nothing is stored). [infra-S3] kind `winrm` without
    `credentials` and with `device_id`: the device's effective winrm credential (its stored
    secret goes only to that device: the 1.8.1 rule)."""
    sp = _check_kind(body.kind, ["body", "kind"], rt)
    body.credentials = await _test_account(session, body.kind, body.credentials)
    if body.kind == "db":  # [infra-S5] NL-1: the stored-secret gate, before any connection
        from netmon.infra.credentials import db_test_form

        form = await db_test_form(
            session,
            device_id=body.device_id,
            host=body.host,
            credentials=body.credentials,
            port=body.port,
            instance=body.instance,
        )
        await _check_policy(session, body.kind, form)
        return await _run_test(rt, session, ctx, body.kind, form, None, None, body)
    if body.kind in ("ldap", "psrp"):  # [infra-S6] NL-1: the stored-secret gate, no typed host
        from netmon.infra import credentials as cr

        form = await cr.device_form(
            session,
            body.kind,
            device_id=body.device_id,
            host=body.host,
            credentials=body.credentials,
            port=body.port,
        )
        await _check_policy(session, body.kind, form)
        stored = await _exchange_test_input(session, body.kind, body, form)
        return await _run_test(rt, session, ctx, body.kind, stored, None, None, body)
    if body.kind == "winrm" and body.device_id is not None and body.host is None:
        pending = await _winrm_device_form(session, body)
        if pending is not None:
            return await _run_test(rt, session, ctx, body.kind, pending, None, None, body)
    if body.credentials is None:
        raise validation_error(["body", "credentials"], "Field required")
    incoming = conn_profiles.validate_credentials(
        body.kind, body.credentials, ("body", "credentials")
    )
    pending = sp.prepare(incoming, None, None, rt.secret_key, ("body", "credentials"))
    return await _run_test(rt, session, ctx, body.kind, pending, None, None, body)


# [infra-S3] Network lead's condition on the device test (fae35fa): unsaved values merged over
# the device's stored winrm credential may differ from it only in fields that do not affect where
# or how the stored secret is sent. An allow-list, so a new field defaults to "type the secret":
# empty today — every winrm plain field does (auth, transport / encryption, port, TLS check / CA /
# pin, realm / KDC / SPN host, the username (a UPN names the realm, hence the KDC), the client
# certificate). Equal values always pass.
WINRM_TEST_MAY_DIFFER: frozenset[str] = frozenset()


async def _winrm_device_form(session: DB, body: ProfileTestNewIn) -> dict[str, Any] | None:
    """[infra-S3] S3-04 the winrm test of a device (`device_id`, no `host`): without
    `credentials`, the device's effective credential (`422 no_credentials` when none); with
    them, the unsaved values merged over it — a stored secret is used only when every value
    that affects where or how it travels is unchanged, else `422 secret_required` naming the
    secrets to type again. None: no stored credential to merge (the plain unsaved-form test)."""
    from netmon.infra import credentials as cr

    d = await session.get(Device, body.device_id)
    if d is None:
        raise not_found("Device")
    res = await cr.resolve_device(session, d, cr.WINRM)
    eff = await cr.open_handle(session, res.handle) if res.handle is not None else None
    if body.credentials is None:
        if eff is None:
            raise ApiError(
                422,
                "no_credentials",
                "The device has no WinRM credential: enter one, or assign a profile",
            )
        return eff
    if eff is None:
        return None
    loc = ("body", "credentials")
    incoming = conn_profiles.validate_credentials(cr.WINRM, body.credentials, loc)
    typed = {f for f in cr.WINRM_FIELDS if body.credentials.get(f) is not None}
    from_store = [f for f in cr.WINRM_FIELDS if eff.get(f) and f not in typed]
    if not from_store:
        return None  # every secret typed: the unsaved form alone, as any other target
    merged = cr.prepare_winrm(incoming, eff, loc)  # type: ignore[arg-type]

    def same(k: str) -> bool:  # PEM text: one spelling (a stored value may predate normalising)
        if k in ("ca_pem", "client_cert_pem"):
            return cr.normalise_pem(merged.get(k)) == cr.normalise_pem(eff.get(k))
        return merged.get(k) == eff.get(k)

    changed = [k for k in cr.WINRM_PLAIN if not same(k) and k not in WINRM_TEST_MAY_DIFFER]
    if changed:
        raise ApiError(
            422,
            "secret_required",
            "Enter the secret again to test with these values (they change how the stored "
            f"secret would be sent: {', '.join(changed)})",
            [{"loc": [*loc, f], "msg": "required for these values"} for f in from_store],
        )
    return merged


def _node_secrets_used(p: ConnectionProfile, given: Any) -> list[str]:
    """The secret fields of a saved node-table profile (`vsphere`, `storage_api`: password;
    `http_api`: password, token) a test would take from storage: set in the profile and not
    entered in the request's `credentials` (a value or "" counts as entered, as 1.8.1)."""
    from netmon.infra import credentials as cr

    fields = {
        cr.HTTP_API: cr.HTTP_API_FIELDS,
        cr.WINRM: cr.WINRM_FIELDS,  # [infra-S3]
        cr.PSRP: cr.PSRP_FIELDS,
    }.get(  # [infra-S6]
        p.kind, ("password",)
    )
    entered = {k for k, v in (given if isinstance(given, dict) else {}).items() if v is not None}
    plain = cr.open_data(p.data, cr.profile_owner(p.id))[0] if p.data else {}
    return [f for f in fields if plain.get(f) and f not in entered]


async def _exchange_test_input(
    session: DB, kind: str, body: ProfileTestIn, form: dict[str, Any]
) -> dict[str, Any]:
    """[infra-S6] What the `ldap` / `psrp` test runs with, read before `_run_test` closes the
    session. `ldap`: the session secret (`login_settings` → the login settings' connection).
    `psrp` (NL-1): the server is a member (`member_of`, source `ldap`) of the organisation
    device — `server_device_id`, else the first in the organisation's server order; a
    non-member → `422 secret_required`, no connection; the PSRP limits."""
    from netmon.infra import credentials as cr
    from netmon.services import settings as settings_svc

    if body.device_id is None:
        raise validation_error(["body", "device_id"], "Field required")
    if (
        body.server_device_id is not None
        and body.server_device_id == body.device_id
        and not (  # the organisation device that is itself one of its servers is a member
            kind == "psrp"
            and any(
                int(m.id) == body.device_id for m in await cr.psrp_members(session, body.device_id)
            )
        )
    ):
        raise validation_error(
            ["body", "server_device_id"], "a member server, not the organisation"
        )
    if kind == "ldap":
        return await cr.ldap_test_secret(session, form)
    members = await cr.psrp_members(session, body.device_id)
    if body.server_device_id is not None:
        server = next((m for m in members if int(m.id) == body.server_device_id), None)
        if server is None:
            raise ApiError(
                422,
                "secret_required",
                "The cmdlet credential is used only for member servers of this organisation",
                [{"loc": ["body", "server_device_id"], "msg": "not a member server of the "
                  "organisation"}],
            )  # fmt: skip
    elif members:
        server = members[0]
    else:
        raise validation_error(["body", "device_id"], "the organisation has no member servers yet")

    async def get(key: str) -> Any:
        return await settings_svc.get(session, key)

    limits = {
        "operation_timeout_s": int(await get("infra_psrp_operation_timeout_s")),
        "max_objects": min(
            int(await get("infra_psrp_max_objects")), int(await get("infra_query_max_rows"))
        ),
        "response_max_bytes": int(await get("infra_response_max_bytes")),
        "https_only": bool(await get("infra_exchange_psrp_https_only")),
        "block_excess": bool(await get("infra_mgmt_cmdlets_block_excess")),
    }
    return {
        "secret": cr.psrp_session_secret(form),
        "server": {"device_id": int(server.id), "name": server.name, "host": server.host},
        "limits": limits,
    }


async def _check_node_secret_target(session: DB, p: ConnectionProfile, body: ProfileTestIn) -> None:
    """[infra-S2] The 1.8.1 stored-secret rule (`_check_secret_target`, rel-1.8.1) for the
    node-table kinds: a saved profile's stored secret goes only to a device whose EFFECTIVE
    credential of the kind is this profile (assigned to the device, or inherited through its
    groups with nothing lower taking precedence). A typed host, or a device that does not use
    the profile, needs every stored secret the test would send entered again in `credentials`:
    `422 secret_required`, details name the fields. Nothing is sent before this check. Same
    shape and texts as `_check_secret_target`; only the stored-secret field list differs."""
    missing = _node_secrets_used(p, body.credentials)
    if not missing:
        return
    if body.device_id is not None and body.host is None:
        d = await session.get(Device, body.device_id)
        if d is None:
            raise not_found("Device")
        if await conn_profiles.device_may_use(session, p.kind, d, p.id):
            return
        why = "the device does not use this profile"
    else:
        why = "the target is not a device that uses this profile"
    raise ApiError(
        422,
        "secret_required",
        f"Enter the secret again to test the profile against this target ({why})",
        [{"loc": ["body", "credentials", f], "msg": "required for this target"} for f in missing],
    )


@router.post("/api/connection-profiles/{profile_id}/test")
async def test_profile(
    profile_id: int, body: ProfileTestIn, _: Admin, rt: RT, session: DB, ctx: Audit
) -> dict[str, Any]:
    p = await _get(session, profile_id)
    sp = _check_kind(p.kind, ["body", "kind"], rt)
    body.credentials = await _test_account(session, p.kind, body.credentials)
    if sp.node_table:  # [infra-S2] the 1.8.1 stored-secret rule for node-table kinds
        await _check_node_secret_target(session, p, body)
    else:
        await _check_secret_target(session, p, body)
    stored: Any = p.data
    pid: int | None = p.id
    if p.kind in ("ldap", "psrp"):  # [infra-S6] NL-1: a changed travel rule needs the secret
        from netmon.infra import credentials as cr

        if body.host is not None:
            raise validation_error(
                ["body", "host"], f"a {p.kind} test has no typed host: name the device"
            )
        form = cr.profile_test_form(
            p.kind, cr.open_data(p.data, cr.profile_owner(p.id))[0], body.credentials, body.port
        )
        await _check_policy(session, p.kind, form)
        stored = await _exchange_test_input(session, p.kind, body, form)
        return await _run_test(rt, session, ctx, p.kind, stored, None, p.name, body, profile_id)
    if p.kind == "db":  # [infra-S5] NL-1: a changed port / instance / ... needs the secret
        from netmon.infra import credentials as cr

        stored = cr.db_profile_test_form(
            cr.open_data(p.data, cr.profile_owner(p.id))[0],
            body.credentials,
            body.port,
            body.instance,
        )
        await _check_policy(session, p.kind, stored)
        return await _run_test(rt, session, ctx, p.kind, stored, None, p.name, body, profile_id)
    if body.credentials is not None:  # unsaved edits merged over the stored profile
        incoming = conn_profiles.validate_credentials(
            p.kind, body.credentials, ("body", "credentials")
        )
        stored = sp.prepare(incoming, p.data, p.id, rt.secret_key, ("body", "credentials"))
        if p.kind == "snmp" or sp.node_table:
            pid = None  # `stored` is now plaintext
    kind, name = p.kind, p.name
    return await _run_test(rt, session, ctx, kind, stored, pid, name, body, profile_id)
