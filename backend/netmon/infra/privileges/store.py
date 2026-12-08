"""[infra-S2] S2-07 the database side of the shared privilege state: store a check's report on a
source row (`apply_report`, the S1 rules of `state.decide`, audited with the source's prefix) and
the warning marks of devices read from every source table in **one** statement (`warnings`;
the S1 statement count kept: one `UNION ALL` instead of one SELECT)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from sqlalchemy import text

from netmon.infra.privileges import state
from netmon.infra.privileges.state import PrivilegeSource

# columns a caller may store with the report (per table; never user input)
EXTRA_COLUMNS: dict[str, tuple[str, ...]] = {
    "infra_vsphere_sources": (),
    "infra_storage_sources": (
        "vendor",
        "privilege_notes",
        "account_scope",
        "account_svm",
        "cluster_uuid",
        "cluster_name",
    ),
    "infra_winrm_hosts": (  # [infra-S3] S3-08
        "privilege_notes",
        "account_kind",
        "os_caption",
        "os_version",
        "product_type",
    ),
    "infra_sql_sources": (  # [infra-S5] S5-08 (the instance facts read with the check)
        "privilege_notes",
        "product_version",
        "product_level",
        "edition",
        "engine_edition",
        "host_os",
        "instance_name",
        "machine_name",
        "topology",
        "encryption",
    ),
    "infra_exchange_orgs": ("privilege_notes",),  # [infra-S6] S6-09 (`missing: <cmdlet>`)
}
JSON_COLUMNS = ("privileges_excess", "privilege_notes")


def _features_on(rt: Any) -> list[PrivilegeSource]:
    features = getattr(rt, "features", None)
    if features is None:
        return []
    return [s for s in state.SOURCES.values() if features.enabled(s.feature)]


async def source_row(
    session: Any, src: PrivilegeSource, binding_id: int, *, lock: bool = False
) -> Any:
    """The source row by its key (`src.key_column`: the binding id, or the device id); `lock`:
    FOR UPDATE, for a read whose values are written back in the same transaction."""
    sql = f"SELECT * FROM {src.table} WHERE {src.key_column} = :b"  # noqa: S608
    return (
        await session.execute(text(sql + (" FOR UPDATE" if lock else "")), {"b": binding_id})
    ).first()


async def lock_collection_state(session: Any, device_id: int, source: str) -> None:
    """Lock the (device, source) `infra_collection_state` row (absent: nothing to lock).

    A withdrawal calls it first, before it touches the source row: the writer takes the
    collection state (`_collection_state`) and then the source row (`apply_report`, FOR
    UPDATE) in one transaction, and the same order here leaves no deadlock between them."""
    await session.execute(
        text(
            "SELECT 1 FROM infra_collection_state WHERE device_id = :d AND source = :s FOR UPDATE"
        ),
        {"d": device_id, "s": source},
    )


async def apply_report(
    session: Any,
    rt: Any,
    src: PrivilegeSource,
    binding_id: int,
    dev: Any,
    rep: Mapping[str, Any],
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Store a report (data-model § `infra_vsphere_sources` / `infra_storage_sources` "Privilege
    check and the block"; [infra-S3] `infra_winrm_hosts`: `binding_id` is then the device id,
    the table's key); `extra`: further columns of the table (`EXTRA_COLUMNS`). Returns
    `{"blocking", "warnings_changed"}` for the caller's after-commit work."""
    from netmon.services import audit
    from netmon.services import settings as settings_svc

    # the row is locked from this read to the commit: `risk_accepted_digest` is written back
    # from it, so an acceptance (or a withdrawal) committed in between must wait, never be
    # overwritten by the value read here (QA: e2e i19, an accept lost to the writer's report)
    old = await source_row(session, src, binding_id, lock=True)
    protection = bool(await settings_svc.get(session, src.protection_key))
    d = state.decide(old, rep, protection)
    ctx = audit.AuditCtx.system(rt)
    ent = audit.entity("device", dev.id, dev.name, device_id=dev.id)
    if d.subset_kept:
        await audit.record(
            session,
            ctx,
            f"{src.audit_prefix}.risk_accept",
            ent,
            {"privileges": [d.old_ids, d.new_ids], "digest": [None, rep.get("digest")]},
            reason="subset",
        )
    cols = {
        "privilege_state": rep.get("state", "unknown"),
        "privileges_excess": list(rep.get("excess") or []),
        "privileges_digest": rep.get("digest"),
        "privilege_method": rep.get("method"),
        "risk_accepted_digest": d.accepted,
    }
    allowed = EXTRA_COLUMNS.get(src.table, ())
    for k, v in (extra or {}).items():
        if k not in allowed:
            raise ValueError(f"not a column of {src.table}: {k}")
        cols[k] = v
    params = {k: (json.dumps(v) if k in JSON_COLUMNS else v) for k, v in cols.items()}
    names = list(cols)
    values = ", ".join(f"CAST(:{k} AS jsonb)" if k in JSON_COLUMNS else f":{k}" for k in names)
    sets = ", ".join(f"{k} = EXCLUDED.{k}" for k in names)
    await session.execute(
        text(
            f"INSERT INTO {src.table} AS s ({src.key_column}, privileges_checked_at, "  # noqa: S608
            f"{', '.join(names)}) VALUES (:b, now(), {values}) "
            f"ON CONFLICT ({src.key_column}) DO UPDATE SET privileges_checked_at = now(), {sets}"
        ),
        {"b": binding_id, **params},
    )
    if d.before_block != d.after_block:
        await audit.record(
            session,
            ctx,
            f"{src.audit_prefix}.{'blocked' if d.after_block else 'unblocked'}",
            ent,
            {"privileges": [None, d.new_ids]},
        )
    return {"blocking": d.after_block, "warnings_changed": d.old_mark != d.new_mark}


async def warnings(
    session: Any, sources: list[PrivilegeSource], device_ids: list[int] | None
) -> dict[int, list[str]]:
    """device id → its non-empty warning list from the given source tables (`device_ids` None:
    every device). One statement; only rows in `excess` / `unknown` are read."""
    if not sources:
        return {}

    def part(src: PrivilegeSource) -> str:
        per_device = src.key_column == "device_id"  # [infra-S3] keyed by device: no join
        dev = "s.device_id" if per_device else "b.device_id"
        join = "" if per_device else "JOIN template_bindings b ON b.id = s.binding_id "
        where = "" if device_ids is None else f"AND {dev} = ANY(:ids) "
        return (
            f"SELECT {dev} AS device_id, s.privilege_state, s.privileges_digest, "  # noqa: S608
            f"s.risk_accepted_digest FROM {src.table} s {join}"
            f"WHERE s.privilege_state IN ('excess', 'unknown') {where}"
        )

    parts = [part(src) for src in sources]
    marks = await session.execute(
        text(" UNION ALL ".join(parts)), {} if device_ids is None else {"ids": device_ids}
    )
    per: dict[int, set[str]] = {}
    for m in marks:
        w = state.warning_of(m.privilege_state, m.privileges_digest, m.risk_accepted_digest)
        if w is not None:
            per.setdefault(int(m.device_id), set()).add(w)
    return {did: state.sort_warnings(ws) for did, ws in per.items()}


async def device_warnings(
    session: Any, rt: Any, device_ids: list[int] | None
) -> dict[int, list[str]]:
    """The marks from every source table whose feature is ON (none ON: no statement)."""
    return await warnings(session, _features_on(rt), device_ids)
