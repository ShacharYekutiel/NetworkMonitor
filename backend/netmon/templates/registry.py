"""[2b-2] The current template registry: built-in library + user directory, swapped atomically
on reload (docs/data-model.md "Locations, precedence")."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from netmon.templates import includes
from netmon.templates.library import load_dir

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.templates")

BUILTIN_DIR = Path(__file__).resolve().parent / "library"

# module-level views kept for compatibility: updated IN PLACE on every (re)load
TEMPLATES: list[dict[str, Any]] = []
BY_ID: dict[str, dict[str, Any]] = {}


@dataclass(frozen=True)
class Registry:
    templates: list[dict[str, Any]] = field(default_factory=list)  # priority desc, id asc
    by_id: dict[str, dict[str, Any]] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)
    loaded_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    builtin_count: int = 0
    user_count: int = 0
    overridden: list[str] = field(default_factory=list)
    user_dir: str = ""
    # [infra-F0] schema-2 service templates (priority desc, id asc). Kept apart from
    # `templates` / `by_id`, which every schema-1 consumer (suggest, apply, list) reads, so a
    # schema-2 file is never suggested or applied as a device template; listed / bound only
    # through the infra code paths, while its `requires.feature` is ON.
    service_templates: list[dict[str, Any]] = field(default_factory=list)
    service_by_id: dict[str, dict[str, Any]] = field(default_factory=dict)


def sort_key(t: dict[str, Any]) -> tuple[int, str]:
    return (-int(t["priority"]), str(t["id"]))


def build(
    builtin_root: Path,
    user_root: Path | None,
    *,
    user_sql_allowed: bool = False,
    include_max_depth: int = includes.DEFAULT_MAX_DEPTH,
) -> Registry:
    """Synchronous file I/O: load both sources and merge (a valid user template replaces the
    built-in template with the same id). [infra-F0] `user_sql_allowed` = the setting
    `infra_user_sql_allowed` at load time (user `sql_query` queries). [1.11 H7]
    `include_max_depth` = the setting `template_include_max_depth`: a template whose include tree
    does not resolve is refused (`netmon.templates.includes.check`)."""
    builtin, errors = load_dir(builtin_root, "builtin")
    for e in errors:
        log.error("Built-in template error in %s (%s): %s", e["file"], e["path"], e["message"])
    user: list[dict[str, Any]] = []
    if user_root is not None:
        user, user_errors = load_dir(user_root, "user", user_sql_allowed=user_sql_allowed)
        for e in user_errors:
            log.warning("User template error in %s (%s): %s", e["file"], e["path"], e["message"])
        errors = errors + user_errors
    merged = {t["id"]: t for t in builtin}
    builtin_ids = set(merged)
    overridden = []
    for t in user:
        if t["id"] in builtin_ids:
            t["overrides_builtin"] = True
            overridden.append(t["id"])
        merged[t["id"]] = t
    templates = sorted((t for t in merged.values() if t.get("schema") != 2), key=sort_key)
    services = sorted((t for t in merged.values() if t.get("schema") == 2), key=sort_key)
    services, errors = _check_companions(services, errors)
    fallback = {t["id"]: t for t in builtin}
    templates, errors = _check_includes(templates, services, errors, include_max_depth, fallback)
    services, errors = _check_includes(services, templates, errors, include_max_depth, fallback)
    templates.sort(key=sort_key)
    services.sort(key=sort_key)
    return Registry(
        templates=templates,
        by_id={t["id"]: t for t in templates},
        service_templates=services,
        service_by_id={t["id"]: t for t in services},
        errors=errors,
        loaded_at=datetime.now(UTC),
        # [infra-S1] the shipped service templates (schema 2, library/vmware) are listed as their
        # own items; `builtin_count` stays the device-template library's, so the network
        # screen is unchanged by them (OFF is today)
        builtin_count=sum(1 for t in builtin if t.get("schema") != 2),
        user_count=len(user),
        overridden=sorted(overridden),
        user_dir=str(user_root.resolve()) if user_root is not None else "",
    )


def _check_companions(
    services: list[dict[str, Any]], errors: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """[infra-S3] A template whose dashboard companions do not resolve is refused like a file
    that does not load (the error names the path)."""
    from netmon.templates import schema2

    by_id = {t["id"]: t for t in services}
    keep, errs = [], list(errors)
    for t in services:
        problems = schema2.companion_problems(t, by_id)
        if problems:
            path, msg = problems[0]
            source = "user" if t.get("source") == "user" else "builtin"
            errs.append({"source": source, "file": t.get("file") or "", "template_id": t["id"],
                         "path": path, "message": msg})  # fmt: skip
            log.error("Template %s: %s (%s)", t["id"], msg, path)
            continue
        keep.append(t)
    return keep, errs


def _check_includes(
    mine: list[dict[str, Any]],
    other: list[dict[str, Any]],
    errors: list[dict[str, Any]],
    max_depth: int,
    fallback: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """[1.11 H7] A template whose include tree has a cycle, a duplicate item, a missing template
    or is too deep is refused like a file that does not load (the error names the problem). A
    refused user file that overrides a built-in template leaves the built-in one in place (as a
    user file that does not load does)."""
    if not any(includes.includes(t) for t in mine):
        return mine, errors
    other_ids = {str(t["id"]): t for t in other}
    errs = list(errors)
    current = list(mine)
    for _ in range(len(current) + 1):
        keep, problems = includes.check(current, other_ids, max_depth)
        back = [
            fallback[tid]
            for tid in problems
            if tid in fallback
            and fallback[tid] not in current
            and fallback[tid].get("schema", 1)
            == next(t for t in current if t["id"] == tid).get("schema", 1)
        ]
        if not back:
            break
        ids = {t["id"] for t in back}
        for t in current:
            if t["id"] in ids:
                p = problems[str(t["id"])]
                errs.append(includes.error("user", t, p))
                log.warning("User template %s: %s (%s)", t["id"], p.en, p.path)
        current = [t for t in current if t["id"] not in ids] + back
    for t in current:
        p = problems.get(str(t["id"]))
        if p is None:
            continue
        source = "user" if t.get("source") == "user" else "builtin"
        errs.append(includes.error(source, t, p))
        log.error("Template %s: %s (%s)", t["id"], p.en, p.path)
    return keep, errs


_current: Registry = Registry()


def current() -> Registry:
    return _current


def install(reg: Registry) -> None:
    """Swap the registry atomically (one assignment) and refresh the module-level views."""
    global _current
    _current = reg
    TEMPLATES[:] = reg.templates
    BY_ID.clear()
    BY_ID.update(reg.by_id)


def load_builtin() -> Registry:
    reg = build(BUILTIN_DIR, None)
    install(reg)
    return reg


def user_dir(rt: Runtime) -> Path:
    return Path(rt.settings.data_dir) / "templates"


def _ensure_dir(path: Path) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log.warning("Cannot create the user template directory %s: %s", path, exc)


async def reload(rt: Runtime, *, broadcast: bool = True) -> Registry:
    """Re-read the built-in library and the user directory and swap the registry. Never raises
    for bad user files (they are reported in `errors`)."""
    udir = user_dir(rt)
    await asyncio.to_thread(_ensure_dir, udir)
    sql = await user_sql_allowed(rt)
    depth = await include_max_depth(rt)
    reg = await asyncio.to_thread(
        build, BUILTIN_DIR, udir, user_sql_allowed=sql, include_max_depth=depth
    )
    install(reg)
    log.info(
        "Loaded %d templates (%d built-in, %d user, %d errors)",
        len(reg.templates),
        reg.builtin_count,
        reg.user_count,
        len(reg.errors),
    )
    await _after_reload(rt)  # [infra-F0] F0-07b
    if broadcast:
        rt.hub.broadcast(
            "templates.reloaded",
            {
                "loaded_at": _iso(reg.loaded_at),
                "count": len(reg.templates),
                "error_count": len(reg.errors),
            },
        )
    return reg


async def _after_reload(rt: Runtime) -> None:
    """[infra-F0] `templates_auto_upgrade` (OFF by default): bindings whose new template
    version only adds things are upgraded now (actor system); never fails a reload."""
    if getattr(rt, "sessionmaker", None) is None:
        return
    try:
        from netmon.infra.bindings.service import auto_upgrade, infra_on

        if infra_on(rt):
            await auto_upgrade(rt)
    except Exception:  # noqa: BLE001
        log.exception("Automatic template upgrades failed")
    try:  # [1.11] device-template channels that follow their template take its thresholds
        from netmon.links.schema1 import refresh_followed

        n = await refresh_followed(rt)
        if n:
            log.info("Template thresholds updated on %d followed sensor channels", n)
    except Exception:  # noqa: BLE001
        log.exception("Updating the followed template thresholds failed")


async def user_sql_allowed(rt: Runtime) -> bool:
    """[infra-F0] The setting `infra_user_sql_allowed` (False when it cannot be read)."""
    maker = getattr(rt, "sessionmaker", None)
    if maker is None:
        return False
    try:
        from netmon.services import settings as settings_svc

        async with maker() as session:
            return bool(await settings_svc.get(session, "infra_user_sql_allowed"))
    except Exception:  # noqa: BLE001 - a reload never fails for this
        log.warning("Cannot read infra_user_sql_allowed; user SQL stays off for this load")
        return False


async def include_max_depth(rt: Runtime) -> int:
    """[1.11 H7] The setting `template_include_max_depth` (its default when it cannot be read)."""
    maker = getattr(rt, "sessionmaker", None)
    if maker is None:
        return includes.DEFAULT_MAX_DEPTH
    try:
        from netmon.services import settings as settings_svc

        async with maker() as session:
            return int(await settings_svc.get(session, includes.SETTING))
    except Exception:  # noqa: BLE001 - a reload never fails for this
        log.warning("Cannot read %s; the default is used for this load", includes.SETTING)
        return includes.DEFAULT_MAX_DEPTH


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def library_status(reg: Registry, is_admin: bool) -> dict[str, Any]:
    """TemplateLibraryStatus (errors and user_dir for admins only)."""
    return {
        "loaded_at": _iso(reg.loaded_at),
        "builtin_count": reg.builtin_count,
        "user_count": reg.user_count,
        "overridden": list(reg.overridden),
        "user_dir": reg.user_dir if is_admin else "",
        "errors": [dict(e) for e in reg.errors] if is_admin else [],
    }
