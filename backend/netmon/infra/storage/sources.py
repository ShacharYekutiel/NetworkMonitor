"""[infra-S2] S2-07 storage sources (data-model § `infra_storage_sources`; api.md `StorageSource`).

- `apply_result`: the F0 writer's hook for a `storage_api` result whose `facts["privileges"]`
  holds a check that ran now — the shared rules (`netmon.infra.privileges.store`), plus the
  account scope / SVM, the informational notes and the cluster facts the check reports.
- `storage_binding`: the binding of an `/api/infra/storage/{binding_id}` path (`404`, `422
  not_storage_binding`), taking the source's lock first (the S1 QA D1 rule).
- `source_out`: api.md `StorageSource` — cluster facts, version / support at read time, account
  (never the username or the password), `PrivilegeReport` (`excess` only for admins, `notes`),
  risk, per-set counts, `capped: SetCap[]`, `stale`, the collection state."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import text

from netmon.infra.privileges import state as pstate
from netmon.infra.privileges import store

TEMPLATES = ("netapp_ontap",)
VENDOR = {"netapp_ontap": "netapp"}
NOTES = ("broad_read",)


async def binding_of(session: Any, device_id: int) -> Any:
    """The device's storage source binding (one per device; the oldest when several)."""
    return (
        await session.execute(
            text(
                "SELECT id, template_id FROM template_bindings WHERE device_id = :d "
                "AND template_id = ANY(:t) ORDER BY id LIMIT 1"
            ),
            {"d": device_id, "t": list(TEMPLATES)},
        )
    ).first()


def extra_of(template_id: str, rep: Mapping[str, Any]) -> dict[str, Any]:
    """The storage columns a report carries (absent keys leave the stored value)."""
    out: dict[str, Any] = {
        "vendor": VENDOR.get(template_id, "netapp"),
        "privilege_notes": [n for n in rep.get("notes") or [] if n in NOTES],
    }
    acc = rep.get("account")
    if isinstance(acc, Mapping):
        scope = acc.get("scope")
        out["account_scope"] = scope if scope in ("cluster", "svm") else None
        out["account_svm"] = (str(acc.get("svm"))[:256] or None) if acc.get("svm") else None
    cl = rep.get("cluster")
    if isinstance(cl, Mapping):
        if cl.get("uuid"):
            out["cluster_uuid"] = str(cl["uuid"])[:64]
        if cl.get("name"):
            out["cluster_name"] = str(cl["name"])[:256]
    return out


async def apply_report(
    session: Any, rt: Any, binding_id: int, template_id: str, dev: Any, rep: Mapping[str, Any]
) -> dict[str, Any]:
    return await store.apply_report(
        session, rt, pstate.STORAGE, binding_id, dev, rep, extra_of(template_id, rep)
    )


async def apply_result(session: Any, rt: Any, dev: Any, res: Any) -> bool:
    """Returns whether the device's warning mark changed (→ `config.changed`)."""
    rep = dict(((res.facts or {}).get("privileges")) or {})
    if not rep.get("checked"):
        return False
    rep.pop("checked", None)
    b = await binding_of(session, dev.id)
    if b is None:
        return False
    out = await apply_report(session, rt, int(b.id), str(b.template_id), dev, rep)
    return bool(out["warnings_changed"])


async def storage_binding(session: Any, binding_id: int) -> Any:
    from netmon.api.errors import ApiError, not_found
    from netmon.infra.inventory import locks
    from netmon.models.infra import TemplateBinding

    await locks.share_binding(session, binding_id)  # a binding delete waits (S1 QA D1)
    b = await session.get(TemplateBinding, binding_id, populate_existing=True)
    if b is None:
        raise not_found("Binding")
    if b.template_id not in TEMPLATES:
        raise ApiError(
            422,
            "not_storage_binding",
            "Not a storage source binding",
            [{"loc": ["path", "binding_id"], "msg": "not a netapp_ontap binding"}],
        )
    return b


def entry_texts() -> tuple[Any, ...]:
    """The en / he texts of the entries of the reports shown through `privileges_out`: ONTAP
    (S2) and WinRM (S3, with the S4 cluster entry)."""
    from netmon.infra.rest.ontap_privileges import ENTRIES as ONTAP
    from netmon.infra.winrm.privileges import ENTRIES as WINRM

    return (ONTAP, WINRM)


def message_l10n(rep: Mapping[str, Any]) -> dict[str, str]:
    from netmon.infra.privileges import entries

    state = rep.get("state")
    if state == "excess":
        ex = list(rep.get("excess") or [])

        def shown(lang: str) -> str:
            ids = entries.shown(ex[:5], entry_texts(), lang)
            return ", ".join(ids) + ("…" if len(ex) > 5 else "")

        return {
            "en": f"The account has {len(ex)} rights beyond read: {shown('en')}",
            "he": f"לחשבון יש {len(ex)} הרשאות מעבר לקריאה: {shown('he')}",
        }
    if state == "unknown":
        return {
            "en": "The account's role could not be read",
            "he": "לא ניתן לקרוא את התפקיד של החשבון",
        }
    if state == "read_only":
        return {"en": "The account has read rights only", "he": "לחשבון הרשאות קריאה בלבד"}
    return {"en": "Privileges not checked yet", "he": "ההרשאות עוד לא נבדקו"}


def privileges_out(rep: Mapping[str, Any], blocking_now: bool, admin: bool) -> dict[str, Any]:
    """api.md `PrivilegeReport` with `notes` ([infra-S2]); each `excess` entry with its
    `privilege_l10n` (read time, `privileges.entries`)."""
    from netmon.infra.privileges import entries

    return {
        "state": rep.get("state") or "not_checked",
        "method": rep.get("method"),
        "excess": entries.with_l10n(rep.get("excess") or [], entry_texts()) if admin else [],
        "digest": rep.get("digest"),
        "checked_at": rep.get("checked_at"),
        "blocking": bool(blocking_now),
        "message_l10n": message_l10n(rep),
        "notes": list(rep.get("notes") or []),
    }


async def set_caps(session: Any, binding_id: int) -> tuple[dict[str, int], list[dict[str, Any]]]:
    """(per-set instance counts, `SetCap[]`) — one statement; the two settings read once."""
    from netmon.services import settings as settings_svc

    rows = (
        await session.execute(
            text(
                "SELECT s.id, s.set_key, s.max_instances, s.capped, s.last_sync_result, "
                "count(i.id) FILTER (WHERE i.missing_since IS NULL) AS present, "
                "count(i.id) FILTER (WHERE i.sensor_id IS NOT NULL) AS with_sensor "
                "FROM infra_instance_sets s LEFT JOIN infra_instances i ON i.set_id = s.id "
                "WHERE s.binding_id = :b GROUP BY s.id ORDER BY s.set_key"
            ),
            {"b": binding_id},
        )
    ).all()
    counts = {str(r.set_key): int(r.present) for r in rows}
    caps: list[dict[str, Any]] = []
    if not rows:
        return counts, caps
    set_max = int(await settings_svc.get(session, "infra_set_max_instances"))
    query_rows = int(await settings_svc.get(session, "infra_query_max_rows"))
    for r in rows:
        last = dict(r.last_sync_result or {})
        if r.capped:
            caps.append(
                {
                    "set": str(r.set_key),
                    "set_id": int(r.id),
                    "limit": "set_max",
                    "matching": int(r.with_sensor) + int(last.get("capped") or 0),
                    "max_instances": int(r.max_instances),
                    "ceiling": set_max,
                    "setting": "infra_set_max_instances",
                }
            )
        if "infra_query_max_rows" in str(last.get("error") or ""):
            caps.append(
                {
                    "set": str(r.set_key),
                    "set_id": int(r.id),
                    "limit": "query_rows",
                    "matching": None,
                    "max_instances": query_rows,
                    "ceiling": query_rows,
                    "setting": "infra_query_max_rows",
                }
            )
    return counts, caps


async def source_out(session: Any, rt: Any, b: Any, *, admin: bool = True) -> dict[str, Any]:
    from netmon.infra import credentials as cr
    from netmon.infra import texts
    from netmon.infra.bindings import version as ver
    from netmon.infra.storage import storage_on
    from netmon.models import Device
    from netmon.services import settings as settings_svc
    from netmon.services.serialize import iso

    src = await store.source_row(session, pstate.STORAGE, b.id)
    dev = await session.get(Device, b.device_id)
    protection = bool(await settings_svc.get(session, pstate.STORAGE.protection_key))
    st = (
        await session.execute(
            text(
                "SELECT * FROM infra_collection_state WHERE device_id = :d "
                "AND source = 'storage_api'"
            ),
            {"d": b.device_id},
        )
    ).first()
    rep: dict[str, Any] = (
        {
            "state": src.privilege_state,
            "method": src.privilege_method,
            "excess": src.privileges_excess or [],
            "digest": src.privileges_digest,
            "checked_at": iso(src.privileges_checked_at),
            "notes": src.privilege_notes or [],
        }
        if src is not None
        else {"state": "not_checked", "method": None, "excess": [], "digest": None, "notes": []}
    )
    accepted = src.risk_accepted_digest if src is not None else None
    by = None
    if src is not None and src.risk_accepted_by is not None:
        by = (
            await session.execute(
                text("SELECT username FROM users WHERE id = :u"), {"u": src.risk_accepted_by}
            )
        ).scalar_one_or_none()
    collection = None
    if st is not None:
        labels = await cr.credential_labels(session, {st.credential_ref} - {None})
        collection = texts.state_out(st._mapping, labels, now=rt.clock.now())  # noqa: SLF001
    blocking_now = pstate.blocking(rep, accepted, protection)
    sctx = await ver.support_ctx(session, rt.clock.now())
    status, support = ver.support_view(
        b.resolved or {}, b.detected_version, b.version_status, sctx, facts=b.detected_facts
    )
    counts, caps = await set_caps(session, b.id)
    return {
        "binding_id": b.id,
        "device_id": b.device_id,
        "device_name": dev.name if dev is not None else "",
        "vendor": src.vendor if src is not None else VENDOR.get(b.template_id, "netapp"),
        "cluster": {
            "name": src.cluster_name if src is not None else None,
            "uuid": src.cluster_uuid if src is not None else None,
            "version": b.detected_version,
        },
        "version_status": status,
        "support": support,
        "account": {
            "scope": src.account_scope if src is not None else None,
            "svm": src.account_svm if src is not None else None,
        },
        "privileges": privileges_out(rep, blocking_now, admin),
        "risk": {
            "accepted": accepted is not None,
            "accepted_at": iso(src.risk_accepted_at) if src is not None else None,
            "accepted_by": by,
            "digest": accepted,
            "current": accepted is not None and accepted == rep.get("digest"),
        },
        "counts": counts,
        "capped": caps,
        "stale": not storage_on(rt) or st is None or st.state != "ok" or blocking_now,
        "collection": collection,
    }
