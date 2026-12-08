"""[infra-S3] S3-09 the bind of a `winrm` template (`windows_server`, `windows_app_generic`;
api.md § [infra-S3] Endpoints, `WinrmPreview`; the bind body's `winrm`).

- **Dry run** (`preview_hook`): run on the preview's open `winrm` session after every query ran
  once — `about` from the `os` query's row (else `about_error`), the privilege check
  (`PrivilegeReport` with `notes`), for `windows_app_generic` the live services list for the
  picker (one unfiltered `service_state` read, at most `infra_query_max_rows`; a cut list is
  `counts.services.cap`, the S2 `SetCap` with `limit: "query_rows"`), and the per-set
  `counts` with `cap: SetCap | null`. Nothing stored.
- **Apply**: `check_body` (`winrm` on a template of another source → `422` at
  `["body","winrm"]`; omitted / `null` / `{}` mean "no acceptance"), `before_bind` (with
  `accept_risk_digest`: a fresh check on its own short session; another digest → `409
  privileges_changed`, nothing created), `after_bind` (in the bind's transaction, after the
  server's row exists: the report, the acceptance and audit `infra_servers.risk_accept`)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from netmon.infra.privileges import state as pstate
from netmon.infra.servers import hosts

SOURCE = "winrm"
ABOUT_QUERY = "os"
PICKER_TEMPLATES = ("windows_app_generic",)


def applies(template: Mapping[str, Any]) -> bool:
    return ((template.get("requires") or {}).get("source")) == SOURCE


def _not_checked() -> dict[str, Any]:
    from netmon.infra.storage.sources import privileges_out

    return privileges_out({"state": "not_checked"}, False, True)


# ------------------------------------------------------------------ dry run (pure parts)
def about_of(res: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(`about`, `about_error`) from the `os` query's result."""
    if res is not None and res.status == "ok" and res.rows:
        row = res.rows[0]
        pt = row.get("ProductType")
        try:
            pt = int(pt) if pt is not None else None
        except (TypeError, ValueError):
            pt = None
        return {
            "caption": str(row.get("Caption") or "")[:256],
            "version": str(row.get("Version") or "")[:64],
            "product_type": pt if pt in (1, 2, 3) else None,
        }, None
    reason = None if res is None else str(res.status)
    msg = (res.message if res is not None else None) or "The server did not answer"
    return None, {
        "step": "query" if res is not None else "connect",
        "reason": reason,
        "message_l10n": {"en": str(msg)[:300], "he": str(msg)[:300]},
    }


def services_of(res: Any, cap: int) -> tuple[list[dict[str, Any]] | None, bool]:
    """The picker's services (sorted by name) and whether the list was cut."""
    if res is None or res.status != "ok":
        return None, False
    rows = sorted(res.rows or [], key=lambda r: str(r.get("Name") or "").lower())
    out = [
        {
            "name": str(r.get("Name") or "")[:256],
            "display_name": str(r.get("DisplayName") or "")[:256],
            "start_mode": str(r.get("StartMode") or ""),
            "state": str(r.get("State") or ""),
        }
        for r in rows[:cap]
        if r.get("Name")
    ]
    return out, bool(res.truncated) or len(rows) > cap


# ------------------------------------------------------------------ dry run
@dataclass
class PreviewFacts:
    template_id: str
    protection: bool
    set_max: int
    snapshot: Mapping[str, Any]


async def preview_hook(
    session: Any, device: Any, snapshot: Mapping[str, Any]
) -> Callable[[Any, float, Mapping[str, Any]], Awaitable[dict[str, Any]]] | None:
    if not applies(snapshot["template"]):
        return None
    from netmon.services import settings as settings_svc

    facts = PreviewFacts(
        template_id=str(snapshot["template"]["id"]),
        protection=bool(await settings_svc.get(session, pstate.WINRM.protection_key)),
        set_max=int(await settings_svc.get(session, "infra_set_max_instances")),
        snapshot=snapshot,
    )

    async def block(runner: Any, deadline: float, results: Mapping[str, Any]) -> dict[str, Any]:
        return await preview_block(facts, runner, deadline, results)

    return block


async def preview_block(
    facts: PreviewFacts, runner: Any, deadline: float, results: Mapping[str, Any]
) -> dict[str, Any]:
    import asyncio

    from netmon.infra.collector.interface import ResolvedQuery
    from netmon.infra.privileges import check
    from netmon.infra.sets.plan import preview_counts
    from netmon.infra.storage.bind import counts_of
    from netmon.infra.storage.sources import privileges_out

    loop = asyncio.get_running_loop()
    warnings: list[str] = []
    about, about_error = about_of(results.get(ABOUT_QUERY))
    if about_error is not None:
        text = about_error["message_l10n"]["en"]
        warnings.append(f"The Windows server could not be read: {text}"[:300])
    out: dict[str, Any] = {
        "about": about,
        "about_error": about_error,
        "privileges": _not_checked(),
        "services": None,
    }
    services_cut = False
    sess = runner.sessions.get(SOURCE)
    if sess is not None and about is not None:
        remaining = deadline - loop.time()
        if remaining > 1:
            try:
                rep, _ran = await asyncio.wait_for(
                    check.maybe_check(sess, True, 0.0, check.winrm_checker()), remaining
                )
            except Exception as exc:  # noqa: BLE001 - the block says what it could read
                warnings.append(f"The privileges could not be checked: {type(exc).__name__}")
                rep = check.unknown_report("the check failed")
            rep = rep or check.unknown_report()
            out["privileges"] = privileges_out(
                rep, pstate.blocking(rep, None, facts.protection), True
            )
        else:
            warnings.append(
                "The privileges were not checked: the preview's time limit was reached."
            )
    if facts.template_id in PICKER_TEMPLATES and about is not None:
        remaining = deadline - loop.time()
        if remaining > 1:
            q = ResolvedQuery(
                binding_id=0,
                query_id="__services",
                kind="service_state",
                fields={},
                variant=None,
                timeout_s=min(60.0, remaining),
            )
            res = await runner.run(q, min(60.0, remaining))
            cap = int(runner.ctx.query_max_rows)
            out["services"], services_cut = services_of(res, cap)
            if out["services"] is None:
                warnings.append(
                    "The list of services could not be read: access denied (the Service Control "
                    "Manager; read-access guide, section 3.1)."
                    if res.status == "denied"
                    else "The list of services could not be read."
                )
    sets = []
    for s in facts.snapshot.get("instance_sets") or []:
        res = results.get(s["query"])
        rows = res.rows if res is not None and res.status == "ok" else []
        sets.append(preview_counts(s, rows, max_setting=facts.set_max))
    query_rows = int(runner.ctx.query_max_rows)
    out["counts"] = counts_of(sets, results, facts.set_max, query_rows)
    # owner (Server 2025): a set whose query failed says so (`status`), never "nothing found"
    for s in facts.snapshot.get("instance_sets") or []:
        res = results.get(s["query"])
        if res is not None and res.status != "ok" and s["id"] in out["counts"]:
            out["counts"][s["id"]]["status"] = res.status
    if out["services"] is not None:  # the picker's cut: the S2 per-set shape (lead ruling)
        entry = out["counts"].setdefault(
            "services",
            {"rows": len(out["services"]), "with_sensor": 0, "capped": False, "cap": None},
        )
        if services_cut:
            entry["capped"] = True
            entry["cap"] = {"set": "services", "set_id": None, "limit": "query_rows",
                            "matching": None, "max_instances": len(out["services"]),
                            "ceiling": query_rows, "setting": "infra_query_max_rows"}  # fmt: skip
    if warnings:
        out["warnings"] = warnings  # moved into the preview's `warnings` by the caller
    return out


# ------------------------------------------------------------------ apply
def check_body(template: Mapping[str, Any], body: Any) -> None:
    from netmon.api.errors import validation_error

    if body is not None and not applies(template):
        raise validation_error(["body", "winrm"], "only for templates of source winrm")


def privilege_check_error(exc: Any) -> Any:
    """`502 winrm_error` of a privilege check on its own session (the bind's, "check now"):
    `details[0] = {step, reason, message_l10n}` — `reason` the session's error class (as before),
    `message_l10n` the step and the cause in words, en / he (never a raw key)."""
    from netmon.api.errors import ApiError
    from netmon.infra import texts

    l10n = texts.winrm_privilege_check_failed(exc.step, texts.winrm_check_reason(exc), str(exc))
    return ApiError(
        502,
        "winrm_error",
        f"Privilege check failed at {exc.step}",
        [{"step": exc.step, "reason": exc.error_class, "message_l10n": l10n}],
    )


async def before_bind(session: Any, device: Any, body: Any) -> dict[str, Any] | None:
    """With `accept_risk_digest`: a fresh privilege check (own short session) — another digest
    → `409 privileges_changed` (nothing created). Returns the report to store."""
    if body is None or not getattr(body, "accept_risk_digest", None):
        return None
    from netmon.api.bindings import _exec_ctx
    from netmon.api.errors import ApiError
    from netmon.infra import credentials as cr
    from netmon.infra import kinds
    from netmon.infra.bindings.preview import apply_ctx
    from netmon.infra.collector.interface import CollectFailure, DeviceRef
    from netmon.infra.privileges import check

    spec = kinds.get("wmi_class")
    if spec is None or spec.session_factory is None:
        raise ApiError(502, "winrm_error", "The WinRM collector is not available")
    res = await cr.resolve_device(session, device, cr.WINRM)
    secret = await cr.open_handle(session, res.handle) if res.handle is not None else None
    ref = DeviceRef(device.id, device.name, device.host, device.infra_kind)
    ctx = await _exec_ctx(session)  # the installation's protections, as the preview
    await session.rollback()  # no transaction open while the server answers
    sess = spec.session_factory()
    apply_ctx(sess, ctx)
    try:
        await sess.open(ref, secret)
        rep, _ran = await check.maybe_check(sess, True, 0.0, check.winrm_checker())
    except CollectFailure as exc:
        raise privilege_check_error(exc) from None
    finally:
        await sess.close()
    rep = rep or {}
    if rep.get("digest") != body.accept_risk_digest:
        raise ApiError(
            409,
            "privileges_changed",
            "The privileges changed since they were shown: review them again",
            [{"digest": rep.get("digest")}],
        )
    return rep


async def after_bind(
    session: Any, rt: Any, b: Any, device: Any, rep: Mapping[str, Any] | None, actx: Any
) -> None:
    """In the bind's transaction (after `hosts.binding_created`): with an acceptance, the
    report, the acceptance and its audit entry."""
    from sqlalchemy import text

    from netmon.services import audit

    if rep is None or not hosts.is_winrm(b.resolved):
        return
    await hosts.apply_report(session, rt, device, rep)
    await session.execute(
        text(
            "UPDATE infra_winrm_hosts SET risk_accepted_digest = :d, risk_accepted_at = now(), "
            "risk_accepted_by = :u WHERE device_id = :v"
        ),
        {"d": rep.get("digest"), "u": actx.actor_user_id, "v": device.id},
    )
    await audit.record(
        session,
        actx,
        "infra_servers.risk_accept",
        audit.entity("device", device.id, device.name, device_id=device.id),
        {"privileges": [None, pstate.excess_ids(rep)], "digest": [None, rep.get("digest")]},
    )
