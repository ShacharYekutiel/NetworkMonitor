"""[2a] Device templates and apply-template; [2b-2] library status and reload.

[infra-F0] F0-04b: schema-2 list items (only while their `requires.feature` is ON), template
import (dry run with the safety summary, then apply with the digest) and export."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import re
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import func, select

from netmon.api.deps import DB, RT, Admin, Audit, Viewer, request_audit_ctx
from netmon.api.errors import ApiError, conflict, not_found, validation_error
from netmon.models import Device
from netmon.schemas import ApplyTemplateRequest
from netmon.schemas.infra_templates import TemplateImportIn
from netmon.templates import registry
from netmon.templates.apply import apply_template
from netmon.templates.builtin import get_template, list_templates
from netmon.templates.replaces import replace_candidates
from netmon.templates.selection import REFRESH_WAIT_S, interface_choices

router = APIRouter()


@router.get("/api/device-templates")
async def device_templates(user: Viewer, rt: RT) -> dict:
    reg = registry.current()
    items = list_templates()
    services = await _service_items(rt, reg)  # [infra-F0] empty while every area is OFF
    if services:
        items = sorted([*items, *services], key=registry.sort_key)
    return {
        "items": items,
        "library": registry.library_status(reg, user.role == "admin"),
    }


@router.post("/api/device-templates/reload")
async def reload_templates(_: Admin, rt: RT) -> dict:
    reg = await registry.reload(rt)
    return registry.library_status(reg, True)


@router.get("/api/device-templates/{template_id}")
async def device_template(template_id: str, _: Viewer, rt: RT) -> dict:
    t = get_template(template_id)
    if t is None:
        reg = registry.current()
        svc = reg.service_by_id.get(template_id)
        if svc is not None and _listed(rt, svc):  # [infra-F0]
            return (await _service_items(rt, reg, only=template_id))[0]
        raise not_found("Template")
    return t


@router.post("/api/devices/{device_id}/apply-template")
async def apply_device_template(
    device_id: int, body: ApplyTemplateRequest, user: Admin, rt: RT, session: DB, ctx: Audit
) -> dict:
    if await session.get(Device, device_id) is None:
        raise not_found("Device")
    template = get_template(body.template_id)
    if template is None:
        raise validation_error(["body", "template_id"], "unknown template")
    lang = user.language
    await session.close()
    return await apply_template(
        rt,
        device_id,
        template,
        lang,
        audit_ctx=ctx,
        interfaces=body.interfaces,
        remove_unselected=body.remove_unselected_interfaces,
        refresh_s=REFRESH_WAIT_S,
        remove_sensor_ids=body.remove_sensor_ids,
    )


@router.get("/api/devices/{device_id}/apply-template/replaces")
async def apply_template_replaces(
    device_id: int,
    _: Admin,
    session: DB,
    template_id: str = Query(..., max_length=64),
) -> dict:
    """[template-switch] The device's sensors this template supersedes (the apply dialog
    offers to delete them; `failing` ones are pre-ticked). No SNMP: database only."""
    if await session.get(Device, device_id) is None:
        raise not_found("Device")
    template = get_template(template_id)
    if template is None:
        raise validation_error(["query", "template_id"], "unknown template")
    return {"items": await replace_candidates(session, device_id, template)}


@router.get("/api/devices/{device_id}/apply-template/interfaces")
async def apply_template_interfaces(
    device_id: int,
    _: Admin,
    rt: RT,
    session: DB,
    template_id: str = Query(..., max_length=64),
    refresh: bool = True,
) -> dict:
    """[1.3] The interfaces the apply dialog offers, with their importance. [if-noise]
    `refresh=false` (the dialog's preview count): never starts a port inventory run."""
    if await session.get(Device, device_id) is None:
        raise not_found("Device")
    template = get_template(template_id)
    if template is None:
        raise validation_error(["query", "template_id"], "unknown template")
    await session.close()
    return await interface_choices(
        rt, device_id, template, refresh_s=REFRESH_WAIT_S if refresh else 0.0
    )


# ---------------------------------------------------------------- [infra-F0] F0-04b
def _listed(rt: Any, template: dict[str, Any]) -> bool:
    """A schema-2 template is visible only while its `requires.feature` is ON."""
    features = getattr(rt, "features", None)
    return features is not None and features.enabled(template["requires"]["feature"])


def _builtin_ids(reg: registry.Registry) -> set[str]:
    ids = set(reg.overridden)
    for t in (*reg.templates, *reg.service_templates):
        if t.get("source") == "builtin":
            ids.add(t["id"])
    return ids


async def _binding_counts(rt: Any, ids: list[str]) -> dict[str, list[tuple[int, int | None, int]]]:
    """template id -> [(template_version, skipped_version, count)] of its bindings."""
    from netmon.models.infra import TemplateBinding as B

    out: dict[str, list[tuple[int, int | None, int]]] = {}
    if not ids or getattr(rt, "sessionmaker", None) is None:
        return out
    stmt = (
        select(B.template_id, B.template_version, B.skipped_version, func.count())
        .where(B.template_id.in_(ids))
        .group_by(B.template_id, B.template_version, B.skipped_version)
    )
    async with rt.sessionmaker() as session:
        for tid, ver, skipped, n in (await session.execute(stmt)).all():
            out.setdefault(tid, []).append((int(ver), skipped, int(n)))
    return out


async def _service_items(
    rt: Any, reg: registry.Registry, only: str | None = None
) -> list[dict[str, Any]]:
    """Schema-2 list items (api.md § [infra-F0] Type changes): the normalised template plus
    `safety`, `bound_count`, `upgrade_available_count`, `maturity`."""
    from netmon.infra import safety

    shown = [
        t for t in reg.service_templates if (only is None or t["id"] == only) and _listed(rt, t)
    ]
    if not shown:
        return []
    counts = await _binding_counts(rt, [t["id"] for t in shown])
    items = []
    for t in shown:
        item = copy.deepcopy(t)
        rows = counts.get(t["id"], [])
        version = int(t["version"])
        item["safety"] = safety.summary(
            t, str(t.get("source")), overrides_builtin=bool(t.get("overrides_builtin"))
        )
        item["bound_count"] = sum(n for _v, _s, n in rows)
        item["upgrade_available_count"] = sum(
            n for v, skipped, n in rows if v < version and (skipped is None or skipped < version)
        )
        item["maturity"] = "shipped" if t.get("source") == "builtin" else "user"
        items.append(item)
    return items


async def _admin_session(request: Request, user: Admin) -> Any:
    """Admin with an interactive session: API tokens cannot import templates (as the
    user-template save, `POST /api/device-templates/user`)."""
    auth = getattr(request.state, "auth", None)
    if auth is not None and auth.kind == "token":
        raise ApiError(403, "forbidden", "API tokens cannot be used here")
    return user


AdminSession = Annotated[Any, Depends(_admin_session)]


def _require_infra(rt: Any) -> None:
    from netmon.services.features import INFRA_AREA_FEATURES, require

    require(rt, *INFRA_AREA_FEATURES)


def _user_files(udir: Path, tid: str) -> list[Path]:
    if not udir.is_dir():
        return []
    return [
        p
        for p in udir.rglob(f"{tid}.*")
        if p.is_file() and p.suffix.lower() in (".yaml", ".yml", ".json") and p.stem == tid
    ]


def _exists(reg: registry.Registry, tid: str | None, disk: list[Path]) -> str:
    if tid is None:
        return "none"
    t = reg.by_id.get(tid) or reg.service_by_id.get(tid)
    if disk or (t is not None and t.get("source") == "user"):
        return "user"
    return "builtin" if tid in _builtin_ids(reg) else "none"


@router.post("/api/device-templates/import")
async def import_template(
    body: TemplateImportIn, _: AdminSession, request: Request, rt: RT, response: Response
) -> dict:
    """[infra-F0] Dry run: validation, safety summary, digest, `exists`. Apply: written to the
    user directory, registry reloaded, audited (`template.import`)."""
    from netmon.infra import safety
    from netmon.services import audit
    from netmon.templates import schema2

    _require_infra(rt)
    sql = await registry.user_sql_allowed(rt)
    tpl, errors = schema2.check_import(body.file_name, body.content, user_sql_allowed=sql)
    digest = schema2.content_digest(body.content)
    reg = registry.current()
    udir = registry.user_dir(rt)
    tid = tpl["id"] if tpl is not None else (errors[0]["template_id"] if errors else None)
    disk = await asyncio.to_thread(_user_files, udir, tid) if tid else []
    exists = _exists(reg, tid, disk)
    overrides = tid is not None and tid in _builtin_ids(reg)
    summary = (
        safety.summary(tpl, "user", overrides_builtin=overrides)
        if tpl is not None and tpl.get("schema") == 2
        else None
    )
    if body.dry_run:
        return {
            "ok": tpl is not None,
            "summary": summary,
            "errors": errors,
            "digest": digest,
            "exists": exists,
        }
    if body.digest is None:
        raise validation_error(["body", "digest"], "the digest of the dry run is required")
    if body.digest != digest:
        raise ApiError(
            409,
            "import_digest_mismatch",
            "The file differs from the one that was previewed",
            [{"digest": digest}],
        )
    if tpl is None:
        raise ApiError(422, "invalid_template", "The template is not valid", errors)
    if exists != "none" and not body.replace:
        what = "A user template" if exists == "user" else "A built-in template"
        raise conflict("id", f"{what} {tpl['id']} already exists (replace: true overrides it)")
    vendor = (
        re.sub(r"[^a-z0-9_-]+", "_", str(tpl.get("vendor") or "custom").lower()).strip("_")
        or "custom"
    )
    suffix = "." + body.file_name.rsplit(".", 1)[1].lower()
    rel = f"{vendor}/{tpl['id']}{suffix}"
    target = (udir / vendor / f"{tpl['id']}{suffix}").resolve()
    if udir.resolve() not in target.parents:  # vendor and id are sanitised; belt and braces
        raise validation_error(["body", "content"], "invalid template location")

    def write() -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(body.content.removeprefix("\ufeff"), encoding="utf-8")
        tmp.replace(target)
        for p in disk:
            if p.resolve() != target:
                with contextlib.suppress(OSError):
                    p.unlink()

    await asyncio.to_thread(write)
    reg = await registry.reload(rt)
    loaded = reg.by_id.get(tpl["id"]) or reg.service_by_id.get(tpl["id"])
    file_errors = [e for e in reg.errors if e["source"] == "user" and e["file"] == rel]
    if loaded is None or file_errors:
        raise ApiError(422, "invalid_template", "The template did not load", file_errors)
    changes: dict[str, Any] = {
        "file": [None, rel],
        "template_id": [None, tpl["id"]],
        "version": [None, tpl["version"]],
        "replace": [None, bool(body.replace)],
    }
    if summary is not None:
        changes["summary"] = [None, summary]
    await audit.record_now(
        rt,
        request_audit_ctx(request, rt),
        "template.import",
        audit.entity("device_template", None, tpl["id"]),
        changes,
    )
    if loaded.get("schema") == 2:
        items = await _service_items(_AlwaysOn(rt), reg, only=tpl["id"])
        item = items[0]
    else:
        item = get_template(tpl["id"]) or copy.deepcopy(loaded)
    response.status_code = 201
    return {"template": item, "summary": summary}


class _AlwaysOn:
    """The import answer shows the saved template even while its own area toggle is OFF."""

    def __init__(self, rt: Any) -> None:
        self.sessionmaker = getattr(rt, "sessionmaker", None)
        self.features = self

    def enabled(self, _name: str) -> bool:
        return True


@router.get("/api/device-templates/{template_id}/export")
async def export_template(template_id: str, _: Admin, rt: RT) -> Response:
    """[infra-F0] The file as stored (a built-in template: the shipped file)."""
    _require_infra(rt)
    reg = registry.current()
    t = reg.by_id.get(template_id)
    if t is None:
        svc = reg.service_by_id.get(template_id)
        t = svc if svc is not None and _listed(rt, svc) else None
    if t is None:
        raise not_found("Template")
    root = registry.BUILTIN_DIR if t.get("source") == "builtin" else registry.user_dir(rt)
    path = (root / str(t["file"])).resolve()
    if root.resolve() not in path.parents:
        raise not_found("Template")
    try:
        data = await asyncio.to_thread(path.read_bytes)
    except OSError:
        raise not_found("Template") from None
    name = path.name
    media = "application/json" if path.suffix.lower() == ".json" else "text/yaml"
    return Response(
        content=data,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
