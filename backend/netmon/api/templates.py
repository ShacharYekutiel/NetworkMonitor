"""[2a] Device templates and apply-template; [2b-2] library status and reload.

[infra-F0] F0-04b: schema-2 list items (only while their `requires.feature` is ON), template
import (dry run with the safety summary, then apply with the digest) and export."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import os
import re
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Query, Request, Response
from sqlalchemy import func, select

from netmon.api.deps import DB, RT, Admin, Audit, Viewer, request_audit_ctx
from netmon.api.errors import ApiError, conflict, not_found, validation_error
from netmon.models import Device
from netmon.schemas import ApplyTemplateRequest
from netmon.schemas.infra import TemplateDashboardCopy  # [infra-F0] F0-11
from netmon.schemas.infra_templates import TemplateImportIn
from netmon.templates import registry
from netmon.templates.apply import apply_template
from netmon.templates.builtin import get_template, list_templates
from netmon.templates.replaces import replace_candidates
from netmon.templates.selection import REFRESH_WAIT_S, interface_choices

router = APIRouter()


def _with_includes(item: dict[str, Any], t: dict[str, Any], by_id: dict[str, Any]) -> None:
    """[1.11 H7] A template that includes others carries `include` (its file's list) and
    `includes` (the tree: `[{id, name, parent, depth, schema}]`); no other item changes."""
    from netmon.templates import includes

    if includes.includes(t):
        item["include"] = includes.includes(t)
        item["includes"] = includes.view(t, by_id)


@router.get("/api/device-templates")
async def device_templates(user: Viewer, rt: RT) -> dict:
    reg = registry.current()
    items = list_templates()
    for it in items:
        _with_includes(it, it, reg.by_id)
    services = await _service_items(rt, reg)  # [infra-F0] empty while every area is OFF
    if services:
        full = reg.service_by_id  # list items carry no priority: sort by the template's
        items = sorted(
            [*items, *services],
            key=lambda t: registry.sort_key(t if "priority" in t else full[t["id"]]),
        )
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
            return (await _service_items(rt, reg, only=template_id, detail=True))[0]
        raise not_found("Template")
    _with_includes(t, t, registry.current().by_id)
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
    from netmon.templates.includes import flat  # [1.11 H7] the interfaces of the whole tree

    return await interface_choices(
        rt, device_id, flat(template, registry.current().by_id),
        refresh_s=REFRESH_WAIT_S if refresh else 0.0,
    )  # fmt: skip


# ---------------------------------------------------------------- [infra-F0] F0-04b
def _listed(rt: Any, template: dict[str, Any]) -> bool:
    """A schema-2 template is visible only while its `requires.feature` is ON ([1.11 stage D]
    always: the area toggles are removed)."""
    from netmon.infra import collectors

    features = getattr(rt, "features", None)
    return (
        features is not None
        and features.enabled(template["requires"]["feature"])
        and collectors.template_on(rt, template)  # [1.11 stage E] its collector switch
    )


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


# [F0-04c] ServiceTemplateListItem: exactly these keys (a summary; the detail adds the template)
LIST_ITEM_KEYS = (
    "id",
    "schema",
    "version",
    "vendor",
    "name",
    "description",
    "verified",
    "verified_note",
    "source",
    "file",
    "overrides_builtin",
    "requires",
    "applies_to",
    "coverage_date",
    "supported_versions",
    "best_effort_below",
)
COUNTED = ("params", "queries", "sensors", "instance_sets", "rollups", "views", "dashboards")
COMMUNITY_DIR = registry.BUILTIN_DIR.parent / "community"
COMMUNITY_MARKER = ".community"  # `<id>.community` next to an imported community file


def _community_marker(rt: Any, t: dict[str, Any]) -> bool:
    """A user file imported from `templates/community` carries `<id>.community` beside it."""
    if t.get("source") != "user":
        return False
    parts = str(t.get("file") or "").split("/")
    marker = contained(registry.user_dir(rt), *parts[:-1], f"{t['id']}{COMMUNITY_MARKER}")
    return marker is not None and marker.is_file()


def _community_digests() -> set[str]:
    """Digests of the files in the package's community folder (loaded only on import)."""
    from netmon.templates import schema2

    out: set[str] = set()
    root = os.path.realpath(COMMUNITY_DIR)
    if not os.path.isdir(root):
        return out
    for dirpath, _dirs, files in os.walk(root, followlinks=False):
        for name in files:
            if os.path.splitext(name)[1].lower() not in TEMPLATE_SUFFIXES:
                continue
            path = contained(Path(root), os.path.relpath(os.path.join(dirpath, name), root))
            if path is None:
                continue
            try:
                text = path.read_bytes().decode("utf-8-sig")
            except (OSError, UnicodeDecodeError):
                continue
            out.add(schema2.content_digest(text))
    return out


async def _service_items(
    rt: Any, reg: registry.Registry, only: str | None = None, *, detail: bool = False
) -> list[dict[str, Any]]:
    """Schema-2 items (api.md § [infra-F0] `ServiceTemplateListItem`): the summary keys, the
    section counts, `maturity`, `safety`, `bound_count`, `upgrade_available_count`. `detail`:
    the full normalised template as well (`GET /api/device-templates/{id}`)."""
    from netmon.infra import safety
    from netmon.templates import schema2

    shown = [
        t for t in reg.service_templates if (only is None or t["id"] == only) and _listed(rt, t)
    ]
    if not shown:
        return []
    counts = await _binding_counts(rt, [t["id"] for t in shown])
    items = []
    for t in shown:
        rows = counts.get(t["id"], [])
        version = int(t["version"])
        if t.get("source") == "builtin":
            maturity = "shipped"
        elif await asyncio.to_thread(_community_marker, rt, t):
            maturity = "community"
        else:
            maturity = "user"
        item = copy.deepcopy(t) if detail else {k: copy.deepcopy(t.get(k)) for k in LIST_ITEM_KEYS}
        if not detail:  # [infra-S1] S1 decision 6 (the detail holds the normalised template)
            item["coverage_note"] = copy.deepcopy(t.get("coverage_note"))
            # [1.11 stage D] old-SPA compatibility (added fields, nothing removed): a schema-1
            # page of an older release (1.8.0's Templates page) reads `entries` / `match` of
            # every item; empty lists let it show the service template as a card without
            # crashing. This SPA tells the kinds apart by `schema` and reads neither here.
            item["entries"] = []
            item["match"] = []
        item["support_phases"] = schema2.support_phases_out(t)
        _with_includes(item, t, reg.service_by_id)  # [1.11 H7] only for a parent
        item["maturity"] = maturity
        item["counts"] = {k: len(t.get(k) or []) for k in COUNTED}
        item["safety"] = safety.summary(
            t,
            "community" if maturity == "community" else str(t.get("source")),
            overrides_builtin=bool(t.get("overrides_builtin")),
        )
        item["bound_count"] = sum(n for _v, _s, n in rows)
        item["upgrade_available_count"] = sum(
            n for v, skipped, n in rows if v < version and (skipped is None or skipped < version)
        )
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
    """[1.11 stage D] the area toggles are removed: nothing to check."""


# ---- paths built from request data: validated components only, then contained (realpath of the
# result inside the realpath of the base). Every user-controlled part is checked before use:
# the id against the loader's id rule, the suffix taken from a fixed table, the vendor folder
# from its own strict rule.
TEMPLATE_SUFFIXES = {".yaml": ".yaml", ".yml": ".yml", ".json": ".json"}
_ID_FULL = re.compile(r"[a-z][a-z0-9_]{1,31}")  # library.ID_RE, matched with fullmatch
_IMPORT_NAME = re.compile(r"([a-z][a-z0-9_]{1,31})(\.(?:yaml|yml|json))", re.IGNORECASE)
_VENDOR_DIR = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
# Windows device names: not usable as a file or folder name there (native installs)
WINDOWS_RESERVED = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


def safe_id(v: Any) -> str | None:
    """`v` when it is a valid template id (`^[a-z][a-z0-9_]{1,31}$`, whole string), else None."""
    return v if isinstance(v, str) and _ID_FULL.fullmatch(v) else None


def import_name(file_name: str) -> tuple[str, str] | None:
    """(id, suffix) of an import file name `<id>.yaml|.yml|.json`; the suffix is the constant
    of `TEMPLATE_SUFFIXES`, never the request's text. None for any other name."""
    m = _IMPORT_NAME.fullmatch(file_name)
    if m is None or safe_id(m.group(1)) is None or m.group(1) in WINDOWS_RESERVED:
        return None
    return m.group(1), TEMPLATE_SUFFIXES[m.group(2).lower()]


def vendor_dir(vendor: Any) -> str:
    v = re.sub(r"[^a-z0-9_-]+", "_", str(vendor or "custom").lower()).strip("_-")
    return v if _VENDOR_DIR.fullmatch(v) and v not in WINDOWS_RESERVED else "custom"


def contained(base: Path, *parts: str) -> Path | None:
    """The real path of `base/parts…` when it lies inside the real path of `base` (symlinks
    resolved), else None."""
    root = os.path.realpath(base)
    candidate = os.path.realpath(os.path.join(root, *parts))
    if not candidate.startswith(root + os.sep):
        return None
    path = Path(candidate)
    return path if path.is_relative_to(Path(root)) else None


def _user_files(udir: Path, tid: str) -> list[Path]:
    """The directory entries `<id>.yaml|.yml|.json` of template `tid` inside the user directory
    (no pattern is built from `tid`; symlinked directories are not followed; an entry that is
    itself a symlink is listed by its own location, so removing it removes only the link)."""
    if safe_id(tid) is None or not udir.is_dir():
        return []
    root = os.path.realpath(udir)
    out: list[Path] = []
    for dirpath, _dirs, files in os.walk(root, followlinks=False):
        real_dir = os.path.realpath(dirpath)
        if real_dir != root and not real_dir.startswith(root + os.sep):
            continue
        for name in files:
            stem, dot, ext = name.rpartition(".")
            if dot and stem == tid and f".{ext.lower()}" in TEMPLATE_SUFFIXES:
                out.append(Path(real_dir) / name)
    return sorted(out)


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
    if body.file_name.rsplit(".", 1)[0].lower() in WINDOWS_RESERVED:
        raise validation_error(
            ["body", "file_name"], "a Windows device name cannot be a template file name"
        )
    sql = await registry.user_sql_allowed(rt)
    tpl, errors = schema2.check_import(body.file_name, body.content, user_sql_allowed=sql)
    digest = schema2.content_digest(body.content)
    reg = registry.current()
    if tpl is not None:  # [1.11 H7] its include tree against the loaded templates (the preview)
        from netmon.templates import includes

        two = tpl.get("schema") == 2
        mine, other = (reg.service_by_id, reg.by_id) if two else (reg.by_id, reg.service_by_id)
        problem = includes.check_one(tpl, mine, other, await registry.include_max_depth(rt))
        if problem is not None:
            errors = [includes.error(schema2.IMPORT_SOURCE, {**tpl, "file": body.file_name},
                                     problem)]  # fmt: skip
            tpl = None
    udir = registry.user_dir(rt)
    raw_id = tpl["id"] if tpl is not None else (errors[0]["template_id"] if errors else None)
    tid = safe_id(raw_id)  # a rejected file's id may be anything: used only when valid
    disk = await asyncio.to_thread(_user_files, udir, tid) if tid else []
    exists = _exists(reg, tid, disk)
    overrides = tid is not None and tid in _builtin_ids(reg)
    community = digest in await asyncio.to_thread(_community_digests)
    summary = (
        safety.summary(tpl, "community" if community else "user", overrides_builtin=overrides)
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
    name = import_name(body.file_name)
    if name is None or name[0] != tpl["id"] or tid != tpl["id"]:
        raise validation_error(["body", "file_name"], "invalid file name")
    tid, suffix = name
    vendor = vendor_dir(tpl.get("vendor"))
    rel = f"{vendor}/{tid}{suffix}"
    target = await asyncio.to_thread(contained, udir, vendor, f"{tid}{suffix}")
    if target is None or target.parent != await asyncio.to_thread(contained, udir, vendor):
        raise validation_error(["body", "file_name"], "invalid template location")

    def write() -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(body.content.removeprefix("\ufeff"), encoding="utf-8")
        tmp.replace(target)
        for p in disk:  # entries of this id inside the user directory (see _user_files)
            if p != target:
                with contextlib.suppress(OSError):
                    p.unlink()
            with contextlib.suppress(OSError):  # its community marker, if any
                p.with_name(f"{tid}{COMMUNITY_MARKER}").unlink()
        marker = target.with_name(f"{tid}{COMMUNITY_MARKER}")
        if community:
            marker.write_text("imported from templates/community\n", encoding="utf-8")
        else:
            with contextlib.suppress(OSError):
                marker.unlink()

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
        self._rt = rt
        self.sessionmaker = getattr(rt, "sessionmaker", None)
        self.features = self

    def __getattr__(self, name: str) -> Any:  # settings, … of the runtime
        return getattr(self._rt, name)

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
    # `file` comes from the loader (a path it found under `root`), never from the request
    path = await asyncio.to_thread(contained, root, *str(t["file"]).split("/"))
    if path is None:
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


# ---------------------------------------------------------------- [infra-F0] F0-11
def _template_with_dashboards(rt: Any, template_id: str) -> dict[str, Any]:
    """A schema-2 template visible now (its `requires.feature` ON), else 404."""
    t = registry.current().service_by_id.get(template_id)
    if t is None or not _listed(rt, t):
        raise not_found("Template")
    return t


@router.get("/api/device-templates/{template_id}/dashboards")
async def template_dashboards(template_id: str, _: Viewer, rt: RT) -> dict[str, Any]:
    from netmon.services.features import require

    require(rt, "dashboards")
    t = _template_with_dashboards(rt, template_id)
    return {
        "items": [
            {"id": d["id"], "title": d["title"], "widget_count": len(d.get("widgets") or [])}
            for d in t.get("dashboards") or []
        ]
    }


@router.post("/api/device-templates/{template_id}/dashboards/{dashboard}/copy", status_code=201)
async def copy_template_dashboard(
    template_id: str,
    dashboard: str,
    user: Viewer,
    rt: RT,
    session: DB,
    actx: Audit,
    body: Annotated[TemplateDashboardCopy | None, Body()] = None,
) -> dict[str, Any]:
    """Copy a template's dashboard to the caller (or a team): a new, independent dashboard
    (never live-linked to the template); the owner is chosen now, as for a new dashboard."""
    from netmon.api import dashboards as dash_api
    from netmon.dashboards import access, store
    from netmon.dashboards.definition import Context, DefinitionInvalid, validate
    from netmon.schemas.dashboards import check_name
    from netmon.services import audit
    from netmon.services.features import require

    require(rt, "dashboards")
    req = body if body is not None else TemplateDashboardCopy()
    t = _template_with_dashboards(rt, template_id)
    d = next((x for x in t.get("dashboards") or [] if x["id"] == dashboard), None)
    if d is None:
        raise not_found("Template dashboard")
    viewer = await access.viewer_of(session, user)
    lang = user.language if user.language in ("en", "he") else "en"
    title = d["title"].get(lang) or d["title"].get("en") or d["id"]
    name = check_name(req.name if req.name is not None else title)
    limits = await store.load_limits(session)
    ctx = store.definition_context(limits)
    doc = {k: copy.deepcopy(d[k]) for k in ("schema", "variables", "widgets", "mobile") if k in d}
    try:  # the installation's limits apply; infra bindings are what a template dashboard holds
        definition = validate(doc, Context(**{**ctx.__dict__, "infra_bindings": True}))
    except DefinitionInvalid as exc:
        first = exc.issues[0]
        raise ApiError(422, "validation_error", first.msg, exc.details()) from None
    owner_user_id, team_id = await dash_api._target_owner(  # noqa: SLF001
        rt, session, viewer, req.owner, req.team_can_edit, limits
    )
    did = await store.insert(
        session,
        name=name,
        owner_user_id=owner_user_id,
        team_id=team_id,
        team_can_edit=req.team_can_edit,
        definition=definition,
        source={
            "kind": "template",
            "template": t["id"],
            "template_version": int(t["version"]),
            "dashboard": d["id"],
        },
        actor_id=user.id,
    )
    row = await store.get_row(session, did)
    await audit.record(
        session,
        actx,
        "dashboard.create",
        audit.entity("dashboard", did, name),
        {"via": [None, "template"]},
    )
    users = await access.recipients(session, row)
    out = await dash_api._dashboard_out(session, viewer, did)  # noqa: SLF001
    await session.commit()
    dash_api._notify(rt, users, did, "created")  # noqa: SLF001
    return out
