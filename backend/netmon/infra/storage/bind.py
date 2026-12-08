"""[infra-S2] S2-09 the bind of a `netapp_ontap` binding (api.md § [infra-S2] Endpoints;
`StoragePreview`; the bind body's `storage`).

- **Dry run** (`preview_hook`): run on the preview's open `storage_api` session, after every
  query ran once — `about` from the `about` query's row (else `about_error` with the reason of the
  connection test, S2-04's `classify`, and one English warning line), the privilege check (the
  report: `PrivilegeReport` + `notes`; `account` with the SVM-account partial text), and the
  per-set `counts` with `cap: SetCap | null` (`set_id` null: nothing stored). Nothing stored.
- **Apply**: `check_body` (`storage` on another template → `422` at `["body","storage"]`;
  omitted / `null` / `{}` mean "no acceptance"), `before_bind` (with `accept_risk_digest`: a
  fresh check on its own short session; another digest → `409 privileges_changed`, nothing
  created), `after_bind` (in the bind's transaction: the `infra_storage_sources` row, and with an
  acceptance the report + acceptance + audit `infra_storage.risk_accept`), `frame` (after the
  commit: `config.changed` `infra_storage_source` created / deleted)."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from netmon.infra.privileges import state as pstate
from netmon.infra.storage import sources as st

TEMPLATES = st.TEMPLATES
SOURCE = "storage_api"
ABOUT_QUERY = "about"
PARTIAL_TEXT = {
    "en": "SVM account: nodes, aggregates, disks and ports are not visible",
    "he": "חשבון SVM: צמתים, אגרגטים, דיסקים ופורטים אינם גלויים",
}
_HTTP = re.compile(r"HTTP (\d{3})")


def applies(template_id: str) -> bool:
    return template_id in TEMPLATES


def _not_checked() -> dict[str, Any]:
    return st.privileges_out({"state": "not_checked"}, False, True)


# ------------------------------------------------------------------ dry run (pure parts)
def about_of(res: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(`about`, `about_error`) from the `about` query's result (S2-04's classification)."""
    from netmon.infra import texts
    from netmon.infra.rest import conntest

    if res is not None and res.status == "ok" and res.rows:
        row = res.rows[0]
        doc = {"name": row.get("name"), "uuid": row.get("uuid"),
               "version": {"full": row.get("version_full")}}  # fmt: skip
        out = conntest.classify(200, doc)
    elif res is None:
        out = conntest.classify(None, exc=ConnectionError("no answer"))
    elif res.status == "timeout":
        out = conntest.classify(None, exc=TimeoutError())
    else:
        m = _HTTP.search(res.message or "")
        if m:
            out = conntest.classify(int(m.group(1)), None)
        else:
            out = conntest.classify(None, exc=Exception(res.message or res.status))
    if out.about is not None:
        return out.about, None
    return None, {
        "step": out.step or "about",
        "reason": out.reason,
        "message_l10n": texts.storage_reason(out.reason)
        or {"en": out.message or "The cluster could not be read", "he": out.message or ""},
    }


def account_of(rep: Mapping[str, Any]) -> dict[str, Any]:
    acc = rep.get("account") if isinstance(rep.get("account"), Mapping) else {}
    scope = acc.get("scope") if acc.get("scope") in ("cluster", "svm") else None
    return {
        "scope": scope,
        "svm": acc.get("svm") if scope == "svm" else None,
        "partial_text": dict(PARTIAL_TEXT) if scope == "svm" else None,
    }


def counts_of(
    sets: list[Mapping[str, Any]], results: Mapping[str, Any], set_max: int, query_rows: int
) -> dict[str, dict[str, Any]]:
    """`StoragePreview.counts`: per set `{rows, with_sensor, capped, cap}` (`cap` non-null
    exactly when capped; `set_id` null in a dry run)."""
    out: dict[str, dict[str, Any]] = {}
    for item in sets:
        res = results.get(item["query"])
        cap: dict[str, Any] | None = None
        if res is not None and res.status == "ok" and res.truncated:
            cap = {"set": item["set"], "set_id": None, "limit": "query_rows", "matching": None,
                   "max_instances": len(res.rows), "ceiling": query_rows,
                   "setting": "infra_query_max_rows"}  # fmt: skip
        elif int(item.get("capped") or 0) > 0:
            cap = {"set": item["set"], "set_id": None, "limit": "set_max",
                   "matching": int(item["with_sensor"]) + int(item["capped"]),
                   "max_instances": int(item["max"]), "ceiling": set_max,
                   "setting": "infra_set_max_instances"}  # fmt: skip
        out[item["set"]] = {
            "rows": int(item["rows"]),
            "with_sensor": int(item["with_sensor"]),
            "capped": cap is not None,
            "cap": cap,
        }
    return out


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
    tid = str(snapshot["template"]["id"])
    if not applies(tid):
        return None
    from netmon.services import settings as settings_svc

    facts = PreviewFacts(
        template_id=tid,
        protection=bool(await settings_svc.get(session, pstate.STORAGE.protection_key)),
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

    from netmon.infra.privileges import check
    from netmon.infra.sets.plan import preview_counts

    loop = asyncio.get_running_loop()
    warnings: list[str] = []
    about, about_error = about_of(results.get(ABOUT_QUERY))
    if about_error is not None:
        text = about_error["message_l10n"].get("en") or "The cluster could not be read"
        warnings.append(f"The ONTAP cluster could not be read: {text}"[:300])
    out: dict[str, Any] = {
        "about": about,
        "about_error": about_error,
        "account": {"scope": None, "svm": None, "partial_text": None},
        "privileges": _not_checked(),
    }
    sess = runner.sessions.get(SOURCE)
    if sess is not None and about is not None:
        remaining = deadline - loop.time()
        if remaining > 1:
            try:
                rep, _ran = await asyncio.wait_for(check.maybe_check(sess, True, 0.0), remaining)
            except Exception as exc:  # noqa: BLE001 - the block says what it could read
                warnings.append(f"The privileges could not be checked: {type(exc).__name__}")
                rep = check.unknown_report("the check failed")
            rep = rep or check.unknown_report()
            out["privileges"] = st.privileges_out(
                rep, pstate.blocking(rep, None, facts.protection), True
            )
            out["account"] = account_of(rep)
        else:
            warnings.append(
                "The privileges were not checked: the preview's time limit was reached."
            )
    sets = []
    for s in facts.snapshot.get("instance_sets") or []:
        res = results.get(s["query"])
        rows = res.rows if res is not None and res.status == "ok" else []
        sets.append(preview_counts(s, rows, max_setting=facts.set_max))
    out["counts"] = counts_of(sets, results, facts.set_max, int(runner.ctx.query_max_rows))
    if warnings:
        out["warnings"] = warnings  # moved into the preview's `warnings` by the caller
    return out


# ------------------------------------------------------------------ apply
def check_body(template_id: str, body: Any) -> None:
    from netmon.api.errors import validation_error

    if body is not None and not applies(template_id):
        raise validation_error(["body", "storage"], "only for netapp_ontap")


async def before_bind(session: Any, device: Any, body: Any) -> dict[str, Any] | None:
    """With `accept_risk_digest`: a fresh privilege check (own short session) — another digest
    → `409 privileges_changed` (nothing created). Returns the report to store."""
    if body is None or not getattr(body, "accept_risk_digest", None):
        return None
    from netmon.api.errors import ApiError
    from netmon.infra import credentials as cr
    from netmon.infra import kinds
    from netmon.infra.collector.interface import CollectFailure, DeviceRef
    from netmon.infra.privileges import check

    spec = kinds.get("rest_get")
    if spec is None:
        raise ApiError(502, "storage_api_error", "The storage collector is not available")
    res = await cr.resolve_device(session, device, cr.STORAGE_API)
    secret = await cr.open_handle(session, res.handle) if res.handle is not None else None
    ref = DeviceRef(device.id, device.name, device.host, device.infra_kind)
    await session.rollback()  # no transaction open while the array answers
    sess = spec.session_factory()
    try:
        await sess.open(ref, secret)
        rep, _ran = await check.maybe_check(sess, True, 0.0)
    except CollectFailure as exc:
        raise ApiError(
            502, "storage_api_error", f"Storage check failed at {exc.step}: {exc}"
        ) from None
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
    """In the bind's transaction: the source row (data-model: created with the binding) and,
    with an acceptance, the report, the acceptance and its audit entry."""
    from sqlalchemy import text

    from netmon.services import audit

    if not applies(b.template_id):
        return
    await session.execute(
        text(
            "INSERT INTO infra_storage_sources (binding_id, vendor) VALUES (:b, :v) "
            "ON CONFLICT (binding_id) DO NOTHING"
        ),
        {"b": b.id, "v": st.VENDOR.get(b.template_id, "netapp")},
    )
    if rep is None:
        return
    await st.apply_report(session, rt, b.id, b.template_id, device, rep)
    await session.execute(
        text(
            "UPDATE infra_storage_sources SET risk_accepted_digest = :d, "
            "risk_accepted_at = now(), risk_accepted_by = :u WHERE binding_id = :b"
        ),
        {"d": rep.get("digest"), "u": actx.actor_user_id, "b": b.id},
    )
    await audit.record(
        session,
        actx,
        "infra_storage.risk_accept",
        audit.entity("device", device.id, device.name, device_id=device.id),
        {
            "privileges": [None, pstate.excess_ids(rep)],
            "digest": [None, rep.get("digest")],
            "binding_id": [None, b.id],
        },
    )


def frame(rt: Any, template_id: str, binding_id: int, action: str) -> None:
    """After the commit: one `config.changed` frame per binding (`created` / `deleted`)."""
    if applies(template_id):
        rt.hub.broadcast(
            "config.changed",
            {"entity": "infra_storage_source", "id": binding_id, "action": action},
            admin_only=True,
        )
