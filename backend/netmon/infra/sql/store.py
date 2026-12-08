"""[infra-S5] S5-08 the database side of SQL Server instances (data-model § `infra_sql_sources`;
api.md § [infra-S5] `SqlSource`, `SqlPreview`; architecture § IT.10.7, IT.10.9).

- **Instance facts** (`about_of`, `topology_of`): the `about` query's row (`SERVERPROPERTY`) →
  `SqlAbout` and the columns of `infra_sql_sources`; the topology from `IsClustered`,
  `IsHadrEnabled` and whether the replica has AG rows. Column names of the row are read
  case-insensitively, with or without `_` (`ProductVersion` = `product_version`).
- **Privileges**: the shared rules (`netmon.infra.privileges`, `PrivilegeSource` `SQL`, one row
  per `mssql_instance` binding). `apply_result` is the F0 writer's hook for a `db` result: the
  facts of every `mssql_instance` binding of the job, and the check's report when one ran now.
- **API**: `sql_binding` (`404`, `422 not_sql_binding`, the binding's lock first), `source_out`
  / `page` (`SqlSource`: `privileges.excess` only for admins; never a username, a password or a
  statement — NL-3), `privileges_out` (`PrivilegeReport`, method `sql_permissions`).
- **Bind** (`preview_hook`, `check_body`, `before_bind`, `after_bind`, `frame`): the dry run's
  `sql` block (about, topology, privileges, AG offers, set counts; nothing stored) and the apply
  (the `infra_sql_sources` row in the bind's transaction, an acceptance compared with a fresh
  check: another digest → `409 privileges_changed`). **NL-1:** the preview and the check use
  only the device's own effective `db` credential (`resolve_device`); a binding `instance` that
  differs from an instance fixed in that credential → `422 secret_required` (the secret would
  travel to another instance than the one it was saved for)."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

from netmon.infra.privileges import state as pstate
from netmon.infra.privileges import store

SRC = pstate.SQL
TEMPLATES = ("mssql_instance",)
SOURCE = "db"
ABOUT_QUERY = "about"
HOST_QUERY = "host"
AG_REPLICAS_QUERY = "ag_replicas"
AG_LISTENERS_QUERY = "ag_listeners"
TOPOLOGIES = ("standalone", "fci", "ag_replica", "fci_ag")
AZURE_EDITIONS = (5, 8)  # Azure SQL Database / Managed Instance: best effort (IT.10.10)
# the notes stored with the report (`privilege_notes`, data-model § `infra_sql_sources`): every
# note the check writes (sql/privileges.py). [infra-owner] the information note `agent_own_jobs`
# (owner item 58) and the per-database notes, which carry data after ": " (a database name, or
# the item-40 count), were dropped here, so the instance card never showed them.
NOTES = ("broad_read", "view_state_implied", "agent_own_jobs", "databases_unreadable")
NOTE_PREFIXES = ("databases_skipped: ", "database_unreadable: ", "database_not_checked: ")
SETTINGS_STATES = ("blocked", "excess", "unknown")


def applies(template_id: str) -> bool:
    return template_id in TEMPLATES


# ------------------------------------------------------------------ facts (pure)
def _norm(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


def _get(row: Mapping[str, Any], *names: str) -> Any:
    by = {_norm(str(k)): v for k, v in row.items()}
    for n in names:
        v = by.get(_norm(n))
        if v is not None:
            return v
    return None


def _flag(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return str(v).strip().lower() in ("1", "true", "yes")


def _str(v: Any, n: int) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s[:n] or None


def about_of(row: Mapping[str, Any] | None, encryption: str = "mandatory") -> dict[str, Any] | None:
    """`SqlAbout` from the `about` query's first row; None without a version."""
    if not row:
        return None
    version = _str(_get(row, "product_version"), 64)
    if version is None:
        return None
    ee = _get(row, "engine_edition")
    try:
        engine = int(ee) if ee is not None else None
    except (TypeError, ValueError):
        engine = None
    host_os = _str(_get(row, "host_os", "host_platform"), 16)
    if host_os is not None:
        host_os = "Linux" if "linux" in host_os.lower() else "Windows"
    return {
        "product_version": version,
        "product_level": _str(_get(row, "product_level"), 32),
        "edition": _str(_get(row, "edition"), 128) or "",
        "engine_edition": engine if engine is not None else 0,
        "host_os": host_os,
        "instance_name": _str(_get(row, "instance_name"), 128),
        "clustered": _flag(_get(row, "is_clustered", "clustered")),
        "hadr": _flag(_get(row, "is_hadr_enabled", "hadr")),
        "encryption": encryption if encryption in ("mandatory", "strict") else "mandatory",
        # not part of SqlAbout: kept for the FCI `cluster_role` match (dropped by `about_out`)
        "_machine_name": _str(_get(row, "machine_name"), 256),
    }


def host_os_of(res: Any) -> str | None:
    """[QA4 S5-Q1] The host OS from the `host` query's result (`sys.dm_os_host_info`,
    `host_platform`), as the connection test reads it (conntest): rows → Windows / Linux; a
    query this version lacks (before 2017: `unsupported_version` / `not_present`) → Windows (only
    Windows existed); not run or failed → None (the stored value stays)."""
    if res is None:
        return None
    status = getattr(res, "status", None)
    if status == "ok" and res.rows:
        v = _str(_get(res.rows[0], "host_platform", "host_os"), 16)
        if v is None:
            return None
        return "Linux" if "linux" in v.lower() else "Windows"
    if status in ("unsupported_version", "not_present"):
        return "Windows"
    return None


def with_host(about: dict[str, Any] | None, host_res: Any) -> dict[str, Any] | None:
    """`about` with the `host` result's OS merged (conntest's rule); a version before 14.0
    without a `host` result reads Windows (the query has no variant there and never runs)."""
    if about is None:
        return None
    host = host_os_of(host_res)
    if host is not None:
        about["host_os"] = host
    elif about.get("host_os") is None:
        from netmon.templates import schema2

        v = schema2.parse_version(about.get("product_version"))
        if v is not None and v < (14,):
            about["host_os"] = "Windows"
    return about


def about_out(about: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if about is None:
        return None
    return {k: v for k, v in about.items() if not k.startswith("_")}


def topology_of(about: Mapping[str, Any] | None, ag_rows: Sequence[Any] | None) -> str | None:
    """standalone / fci / ag_replica / fci_ag (IT.10.9): an AG replica is an instance with HADR
    on and at least one availability-group row; a clustered instance is an FCI."""
    if about is None:
        return None
    ag = bool(about.get("hadr")) and bool(ag_rows)
    if about.get("clustered"):
        return "fci_ag" if ag else "fci"
    return "ag_replica" if ag else "standalone"


def ag_offers_of(rows: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """`[{"ag", "listener"}]` from the `ag_listeners` rows (one per AG; the first listener;
    AGs without a listener keep `listener: null`), sorted by AG name."""
    out: dict[str, str | None] = {}
    for r in rows or []:
        ag = _str(_get(r, "ag_name", "name", "group_name"), 128)
        if ag is None:
            continue
        lst = _str(_get(r, "dns_name", "listener"), 253)
        if ag not in out or (out[ag] is None and lst is not None):
            out[ag] = lst
    return [{"ag": k, "listener": out[k]} for k in sorted(out)]


def columns_of(about: Mapping[str, Any], topology: str | None) -> dict[str, Any]:
    """The `infra_sql_sources` columns of an `about` (store.EXTRA_COLUMNS)."""
    return {
        "product_version": about.get("product_version"),
        "product_level": about.get("product_level"),
        "edition": about.get("edition") or None,
        "engine_edition": about.get("engine_edition"),
        "host_os": about.get("host_os"),
        "instance_name": about.get("instance_name"),
        "machine_name": about.get("_machine_name"),
        "topology": topology,
        "encryption": about.get("encryption") or "mandatory",
    }


def about_from_row(src: Any) -> dict[str, Any] | None:
    """`SqlAbout` from a stored `infra_sql_sources` row (None before the first `about`)."""
    if src is None or not src.product_version:
        return None
    topo = src.topology
    return {
        "product_version": src.product_version,
        "product_level": src.product_level,
        "edition": src.edition or "",
        "engine_edition": int(src.engine_edition) if src.engine_edition is not None else 0,
        "host_os": src.host_os,
        "instance_name": src.instance_name,
        "clustered": topo in ("fci", "fci_ag"),
        "hadr": topo in ("ag_replica", "fci_ag"),
        "encryption": src.encryption or "mandatory",
    }


def message_l10n(rep: Mapping[str, Any]) -> dict[str, str]:
    from netmon.infra.privileges import entries
    from netmon.infra.sql.privileges import ENTRIES

    state = rep.get("state")
    if state == "excess":
        ex = list(rep.get("excess") or [])

        def shown(lang: str) -> str:
            ids = entries.shown(ex[:5], (ENTRIES,), lang)
            return ", ".join(ids) + ("…" if len(ex) > 5 else "")

        return {
            "en": f"The SQL login has {len(ex)} rights beyond read: {shown('en')}",
            "he": f"לחשבון ה-SQL יש {len(ex)} הרשאות מעבר לקריאה: {shown('he')}",
        }
    if state == "unknown":
        return {
            "en": "The SQL login's rights could not be read",
            "he": "לא ניתן לקרוא את ההרשאות של חשבון ה-SQL",
        }
    if state == "read_only":
        return {"en": "The SQL login has read rights only", "he": "לחשבון ה-SQL הרשאות קריאה בלבד"}
    return {"en": "Privileges not checked yet", "he": "ההרשאות עוד לא נבדקו"}


def privileges_out(rep: Mapping[str, Any], blocking_now: bool, admin: bool) -> dict[str, Any]:
    """api.md `PrivilegeReport` (method `sql_permissions` | `none`; `notes`); each `excess`
    entry with its `privilege_l10n`."""
    from netmon.infra.privileges import entries
    from netmon.infra.sql.privileges import ENTRIES

    return {
        "state": rep.get("state") or "not_checked",
        "method": rep.get("method"),
        "excess": entries.with_l10n(rep.get("excess") or [], (ENTRIES,)) if admin else [],
        "digest": rep.get("digest"),
        "checked_at": rep.get("checked_at"),
        "blocking": bool(blocking_now),
        "message_l10n": message_l10n(rep),
        "notes": [n for n in rep.get("notes") or [] if isinstance(n, str)],
    }


# ------------------------------------------------------------------ collector results
def _result(res: Any, binding_id: int, query_id: str) -> Any:
    for r in getattr(res, "results", None) or []:
        if r.binding_id == binding_id and r.query_id == query_id:
            return r
    return None


def _first_rows(res: Any, binding_id: int, query_id: str) -> list[Mapping[str, Any]] | None:
    """The rows of one query of one binding in a collection result (None: not run / failed)."""
    for r in getattr(res, "results", None) or []:
        if r.binding_id == binding_id and r.query_id == query_id:
            return list(r.rows or []) if r.status == "ok" else None
    return None


async def _bindings_of(session: Any, device_id: int) -> list[Any]:
    return list(
        (
            await session.execute(
                text(
                    "SELECT id, template_id, params FROM template_bindings WHERE device_id = :d "
                    "AND template_id = ANY(:t) ORDER BY id"
                ),
                {"d": device_id, "t": list(TEMPLATES)},
            )
        ).all()
    )


async def store_facts(session: Any, binding_id: int, cols: Mapping[str, Any]) -> None:
    """The instance facts on the binding's row (created when missing)."""
    names = [k for k in cols if k in store.EXTRA_COLUMNS[SRC.table] and k != "privilege_notes"]
    if not names:
        return
    vals = ", ".join(f":{k}" for k in names)
    sets = ", ".join(f"{k} = EXCLUDED.{k}" for k in names)
    await session.execute(
        text(
            f"INSERT INTO infra_sql_sources AS s (binding_id, {', '.join(names)}) "  # noqa: S608
            f"VALUES (:b, {vals}) ON CONFLICT (binding_id) DO UPDATE SET {sets}"
        ),
        {"b": binding_id, **{k: cols[k] for k in names}},
    )


async def store_offers(session: Any, binding_id: int, offers: list[dict[str, Any]]) -> None:
    """`ag_offers` = the replica's AGs that are not yet a device (S5-09 keeps it current)."""
    await session.execute(
        text(
            "INSERT INTO infra_sql_sources AS s (binding_id, ag_offers) "
            "VALUES (:b, CAST(:o AS jsonb)) ON CONFLICT (binding_id) DO UPDATE SET "
            "ag_offers = EXCLUDED.ag_offers"
        ),
        {"b": binding_id, "o": json.dumps(offers)},
    )


async def apply_report(
    session: Any, rt: Any, binding_id: int, dev: Any, rep: Mapping[str, Any]
) -> dict[str, Any]:
    return await store.apply_report(
        session, rt, SRC, binding_id, dev, rep, {"privilege_notes": stored_notes(rep)}
    )


def stored_notes(rep: Mapping[str, Any]) -> list[str]:
    """The report's notes kept on the source row (`NOTES`, and the notes with data)."""
    notes = rep.get("notes") or []
    return [n for n in notes if isinstance(n, str) and (n in NOTES or n.startswith(NOTE_PREFIXES))]


def report_for(params: Mapping[str, Any], facts: Mapping[str, Any]) -> dict[str, Any]:
    """[S5-04] The report of one instance binding from a job's facts: its own target's
    (`privileges_by_target`, keyed by `session.key_str`); a binding whose target was not in
    the job gets none; a job without per-target facts: the device's report."""
    from netmon.infra.sql.session import binding_key_str

    by_target = facts.get("privileges_by_target")
    if isinstance(by_target, Mapping):
        return dict(by_target.get(binding_key_str(params)) or {})
    return dict(facts.get("privileges") or {})


async def apply_result(session: Any, rt: Any, dev: Any, res: Any) -> bool:
    """The writer's hook for a `db` result. For each `mssql_instance` binding of the device:
    the instance facts of an `about` row of this job, the AG offers of its `ag_listeners` rows
    (S5-09), and the privilege report when the check ran now ([S5-04] each binding the report
    of its own target, `facts["privileges_by_target"]`).
    Returns whether the device's mark changed."""
    facts = res.facts or {}
    changed = False
    for b in await _bindings_of(session, dev.id):
        bid = int(b.id)
        rep = report_for(b.params or {}, facts)
        ran = bool(rep.pop("checked", False))
        about_rows = _first_rows(res, bid, ABOUT_QUERY)
        host_res = _result(res, bid, HOST_QUERY)
        about = with_host(about_of(about_rows[0] if about_rows else None), host_res)
        if about is not None:
            ag_rows = _first_rows(res, bid, AG_REPLICAS_QUERY)
            cols = columns_of(about, topology_of(about, ag_rows))
            if cols.get("host_os") is None:
                cols.pop("host_os", None)  # not read in this job: the stored value stays
            await store_facts(session, bid, cols)
        elif (host := host_os_of(host_res)) is not None:  # `host` ran without `about`
            await store_facts(session, bid, {"host_os": host})
        listeners = _first_rows(res, bid, AG_LISTENERS_QUERY)
        if listeners is not None:
            from netmon.infra.sql import ag

            await ag.after_collection(session, rt, bid, dev, ag_offers_of(listeners))
        if ran:
            out = await apply_report(session, rt, bid, dev, rep)
            changed = changed or bool(out["warnings_changed"])
    return changed


# ------------------------------------------------------------------ API side
async def sql_binding(session: Any, binding_id: int) -> Any:
    from netmon.api.errors import ApiError, not_found
    from netmon.infra.inventory import locks
    from netmon.models.infra import TemplateBinding

    await locks.share_binding(session, binding_id)  # a binding delete waits (S1 QA D1)
    b = await session.get(TemplateBinding, binding_id, populate_existing=True)
    if b is None:
        raise not_found("Binding")
    if not applies(b.template_id):
        raise ApiError(
            422,
            "not_sql_binding",
            "Not a SQL Server instance binding",
            [{"loc": ["path", "binding_id"], "msg": "not an mssql_instance binding"}],
        )
    return b


def encode_cursor(name: str, binding_id: int) -> str:
    raw = json.dumps([name, binding_id]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, int]:
    from netmon.api.errors import ApiError

    try:
        doc = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        return str(doc[0]), int(doc[1])
    except Exception:  # noqa: BLE001
        raise ApiError(400, "invalid_cursor", "Malformed cursor") from None


PAGE_SQL = """
SELECT b.id AS binding_id, b.device_id, b.template_id, b.resolved, b.detected_version,
       b.version_status, b.detected_facts, d.name AS device_name, s.binding_id AS s_id,
       s.product_version, s.product_level, s.edition, s.engine_edition, s.host_os,
       s.instance_name, s.machine_name, s.topology, s.encryption, s.privilege_state,
       s.privileges_excess,
       s.privilege_notes, s.privileges_digest, s.privileges_checked_at, s.privilege_method,
       s.risk_accepted_digest, s.risk_accepted_at, s.ag_offers, u.username AS accepted_by_name
FROM template_bindings b
JOIN devices d ON d.id = b.device_id
LEFT JOIN infra_sql_sources s ON s.binding_id = b.id
LEFT JOIN users u ON u.id = s.risk_accepted_by
WHERE b.template_id = ANY(:t) {where}
ORDER BY d.name, b.id
LIMIT :n
"""


async def page(
    session: Any,
    rt: Any,
    *,
    admin: bool,
    binding_ids: Sequence[int] | None = None,
    q: str | None = None,
    state: str | None = None,
    after: tuple[str, int] | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """`SqlSource[]` ordered by device name, binding id: one statement for the rows, one for
    the page's collection states, one for the AG memberships (settings and the support context
    read once). `state`: `blocked` (blocking now) | `excess` | `unknown` (privilege state)."""
    from netmon.infra import credentials as cr
    from netmon.infra import texts
    from netmon.infra.bindings import version as ver
    from netmon.services import settings as settings_svc
    from netmon.services.serialize import iso

    protection = bool(await settings_svc.get(session, SRC.protection_key))
    where: list[str] = []
    params: dict[str, Any] = {"t": list(TEMPLATES), "n": limit}
    if binding_ids is not None:
        where.append("b.id = ANY(:ids)")
        params["ids"] = list(binding_ids)
    if q:
        where.append("(d.name ILIKE :q OR d.host ILIKE :q OR s.instance_name ILIKE :q)")
        params["q"] = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    if state in ("excess", "blocked"):
        where.append("s.privilege_state = 'excess'")
        if state == "blocked":
            if not protection:
                return []
            where.append("s.risk_accepted_digest IS DISTINCT FROM s.privileges_digest")
    elif state == "unknown":
        where.append("s.privilege_state = 'unknown'")
    if after is not None:
        where.append("(d.name, b.id) > (:an, :ab)")
        params["an"], params["ab"] = after
    sql = PAGE_SQL.format(where="".join(f"AND {w} " for w in where))
    rows = (await session.execute(text(sql), params)).all()
    if not rows:
        return []
    dids = sorted({int(r.device_id) for r in rows})
    states = {
        int(r.device_id): r
        for r in (
            await session.execute(
                text(
                    "SELECT * FROM infra_collection_state WHERE source = 'db' "
                    "AND device_id = ANY(:d)"
                ),
                {"d": dids},
            )
        ).all()
    }
    ags = await _ag_memberships(session, [int(r.binding_id) for r in rows])
    # S5-06: an FCI's owner node from the S4 cluster binding (cluster_role), never from SQL
    from netmon.infra.views import engine as views_engine

    owners = await views_engine.fci_owner_nodes(
        session,
        {
            int(r.binding_id): r.machine_name
            for r in rows
            if r.topology in ("fci", "fci_ag") and r.machine_name
        },
        views_engine.Reader.of(None, rt.features.enabled),
    )
    labels = await cr.credential_labels(
        session, {st.credential_ref for st in states.values()} - {None}
    )
    sctx = await ver.support_ctx(session, rt.clock.now())
    on = rt.features.enabled(SRC.feature)
    out = []
    for r in rows:
        rep = {
            "state": r.privilege_state or "not_checked",
            "method": r.privilege_method,
            "excess": r.privileges_excess or [],
            "digest": r.privileges_digest,
            "checked_at": iso(r.privileges_checked_at),
            "notes": r.privilege_notes or [],
        }
        accepted = r.risk_accepted_digest
        blocking_now = pstate.blocking(rep, accepted, protection)
        st = states.get(int(r.device_id))
        collection = (
            texts.state_out(st._mapping, labels, now=rt.clock.now())  # noqa: SLF001
            if st is not None
            else None
        )
        status, support = ver.support_view(
            r.resolved or {}, r.detected_version, r.version_status, sctx, facts=r.detected_facts
        )
        bid = int(r.binding_id)
        out.append(
            {
                "binding_id": bid,
                "device_id": int(r.device_id),
                "device_name": r.device_name,
                "about": about_from_row(r if r.s_id is not None else None),
                "version_status": status,
                "support": support,
                "topology": r.topology,
                # S5-06: the owner node comes from the S4 cluster binding (cluster_role
                # matcher); never read from SQL; null without a cluster binding or a match
                "fci_owner_node": owners.get(int(r.binding_id)),
                "privileges": privileges_out(rep, blocking_now, admin),
                "risk": {
                    "accepted": accepted is not None,
                    "accepted_at": iso(r.risk_accepted_at),
                    "accepted_by": r.accepted_by_name,
                    "digest": accepted,
                    "current": accepted is not None and accepted == rep.get("digest"),
                },
                "ag": ags.get(bid, [])
                + [
                    {"ag": o.get("ag"), "device_id": None, "listener": o.get("listener")}
                    for o in (r.ag_offers or [])
                    if o.get("ag") not in {a["ag"] for a in ags.get(bid, [])}
                ],
                "stale": not on or st is None or st.state != "ok" or blocking_now,
                "collection": collection,
            }
        )
    return out


async def _ag_memberships(session: Any, binding_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    """binding id → the AG devices its replica device is a `member_of` (source `db`)."""
    from netmon.infra.sql import ag

    return await ag.memberships(session, binding_ids)


async def one(session: Any, rt: Any, binding_id: int, *, admin: bool = True) -> dict[str, Any]:
    items = await page(session, rt, admin=admin, binding_ids=[binding_id], limit=1)
    if not items:
        from netmon.api.errors import not_found

        raise not_found("Binding")
    return items[0]


# ------------------------------------------------------------------ bind: dry run
@dataclass
class PreviewFacts:
    protection: bool
    set_max: int
    snapshot: Mapping[str, Any]
    device_id: int


def _sql_reason(res: Any) -> dict[str, Any]:
    """`about_error` from a failed `about` result: the step and reason of the session's error
    (`step: class` texts of S5-02), sanitised (NL-3)."""
    msg = (getattr(res, "message", None) or "").strip()
    step = "about"
    reason = getattr(res, "status", None) or "unreadable"
    m = re.match(r"^(resolve|connect|tls|login)\b", msg)
    if m:
        step = m.group(1)
    for r in ("encryption_required", "strict_not_supported", "routing_refused",
              "login_failed", "refused", "unreachable", "timeout", "not_installed",
              "instance_not_found", "browser_no_answer", "ntlm_disabled"):  # fmt: skip
        if r in msg:
            reason = r
            break
    from netmon.infra.collector.interface import clip_message

    shown = clip_message(msg) or "The instance could not be read"
    return {"step": step, "reason": reason, "message_l10n": {"en": shown, "he": shown}}


async def check_instance_gate(session: Any, device: Any, params: Mapping[str, Any]) -> None:
    """NL-1 for the bind (network lead's ruling, S5-04): the binding's `instance` / `port`
    params are travel values. When the device's effective `db` credential stores a password and
    **fixes** an instance or a port, a binding naming another instance or port would send that
    password elsewhere → `422 secret_required`. A credential that fixes neither is a device-wide
    login by the admin's choice: several instances of the same device may be bound under it
    (the target is always the device record's own host; a bind has no host override)."""
    from netmon.infra import credentials as cr

    inst = params.get("instance")
    want_inst = inst.strip() if isinstance(inst, str) and inst.strip() else None
    port = params.get("port")
    want_port = port if isinstance(port, int) and not isinstance(port, bool) and port > 0 else None
    if want_inst is None and want_port is None:
        return
    res = await cr.resolve_device(session, device, cr.DB)
    plain = await cr.open_handle(session, res.handle) if res.handle is not None else None
    if not plain or not plain.get("password"):
        return
    fixed_inst = plain.get("instance") or None
    fixed_port = plain.get("port") or None
    loc: str | None = None
    if want_inst is not None and fixed_inst and fixed_inst.lower() != want_inst.lower():
        loc = "instance"
    elif want_port is not None and fixed_port and int(fixed_port) != want_port:
        loc = "port"
    elif (
        want_inst is not None
        and want_port is None
        and fixed_port
        and not (fixed_inst and fixed_inst.lower() == want_inst.lower())
    ):
        loc = "instance"  # another instance, while the credential fixes a port
    if loc is None:
        return
    from netmon.api.errors import ApiError

    raise ApiError(
        422,
        "secret_required",
        "The device's database credential is saved for another instance or port: enter the "
        "credential for this one (or leave the credential's instance and port empty)",
        [{"loc": ["body", "params", loc], "msg": f"another {loc} than the credential's"}],
    )


async def preview_settings(session: Any, snapshot: Mapping[str, Any]) -> dict[str, Any] | None:
    """[infra-S5] The settings a preview's setting-backed set `max` reads (one statement, only
    when the snapshot has one; None otherwise)."""
    from netmon.infra.collector import bounds

    if not any(bounds.max_setting(s) for s in snapshot.get("instance_sets") or []):
        return None
    from netmon.services import settings as settings_svc

    return await settings_svc.get_all(session)


async def preview_hook(
    session: Any, device: Any, snapshot: Mapping[str, Any]
) -> Callable[[Any, float, Mapping[str, Any]], Awaitable[dict[str, Any]]] | None:
    if not applies(str(snapshot["template"]["id"])):
        return None
    from netmon.services import settings as settings_svc

    await check_instance_gate(session, device, snapshot.get("params") or {})
    facts = PreviewFacts(
        protection=bool(await settings_svc.get(session, SRC.protection_key)),
        set_max=int(await settings_svc.get(session, "infra_set_max_instances")),
        snapshot=snapshot,
        device_id=int(device.id),
    )
    known = await _ag_devices_by_name(session)
    settings = await preview_settings(session, snapshot)

    async def block(runner: Any, deadline: float, results: Mapping[str, Any]) -> dict[str, Any]:
        return await preview_block(facts, runner, deadline, results, known, settings)

    return block


async def _ag_devices_by_name(session: Any) -> dict[str, int]:
    from netmon.infra.sql import ag

    return await ag.devices_by_host(session)


async def preview_block(
    facts: PreviewFacts,
    runner: Any,
    deadline: float,
    results: Mapping[str, Any],
    known_ags: Mapping[str, int] | None = None,
    settings: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """`SqlPreview` (nothing stored)."""
    import asyncio

    from netmon.infra.privileges import check
    from netmon.infra.sets.plan import preview_counts
    from netmon.infra.storage.bind import counts_of

    loop = asyncio.get_running_loop()
    warnings: list[str] = []
    res = results.get(ABOUT_QUERY)
    about = with_host(
        about_of(res.rows[0] if res is not None and res.status == "ok" and res.rows else None),
        results.get(HOST_QUERY),
    )
    about_error = None
    if about is None:
        about_error = (
            _sql_reason(res)
            if res is not None
            else {
                "step": "connect",
                "reason": None,
                "message_l10n": {"en": "The instance was not read", "he": "המופע לא נקרא"},
            }  # fmt: skip
        )
        warnings.append(
            f"The SQL Server instance could not be read: {about_error['message_l10n']['en']}"[:300]
        )
    elif about["engine_edition"] in AZURE_EDITIONS:
        warnings.append("Azure SQL is not in scope: the instance is read best effort")
    ag_res = results.get(AG_REPLICAS_QUERY)
    ag_rows = ag_res.rows if ag_res is not None and ag_res.status == "ok" else None
    lst = results.get(AG_LISTENERS_QUERY)
    offers = ag_offers_of(lst.rows if lst is not None and lst.status == "ok" else None)
    known = {k.lower(): v for k, v in (known_ags or {}).items()}
    out: dict[str, Any] = {
        "about": about_out(about),
        "about_error": about_error,
        "topology": topology_of(about, ag_rows),
        "privileges": privileges_out({"state": "not_checked"}, False, True),
        "ag_offers": [{**o, "device_id": known.get(str(o["ag"]).lower())} for o in offers],
    }
    sess = runner.sessions.get(SOURCE)
    if sess is not None and about is not None:
        remaining = deadline - loop.time()
        if remaining > 1:
            try:
                from netmon.infra.sql import privileges as sql_privileges
                from netmon.infra.sql.session import binding_key

                # [S5-04] the binding's own instance (params.instance / params.port)
                key = binding_key(facts.snapshot.get("params") or {})
                rep = await asyncio.wait_for(sql_privileges.run_checker(sess, key), remaining)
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
    sets = []
    for s in facts.snapshot.get("instance_sets") or []:
        r = results.get(s["query"])
        rows = r.rows if r is not None and r.status == "ok" else []
        sets.append(preview_counts(s, rows, max_setting=facts.set_max, settings=settings))
    out["counts"] = counts_of(sets, results, facts.set_max, int(runner.ctx.query_max_rows))
    for item in sets:  # [infra-S5] a cap from a setting-backed max names that setting (item 20)
        cap = out["counts"].get(item["set"], {}).get("cap")
        if cap and cap["limit"] == "set_max" and item.get("max_setting"):
            if item.get("max_clamped_from") is None:
                cap["setting"] = item["max_setting"]
    if warnings:
        out["warnings"] = warnings  # moved into the preview's `warnings` by the caller
    return out


# ------------------------------------------------------------------ bind: apply
def check_body(template_id: str, body: Any) -> None:
    from netmon.api.errors import validation_error

    if body is not None and not applies(template_id):
        raise validation_error(["body", "sql"], "only for mssql_instance")


async def fresh_check(
    session: Any, device: Any, params: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """A privilege check on its own short SQL session with the device's effective `db`
    credential (no transaction open while the server answers). `502 db_error` names the step
    (never the server's text with literals: the session's messages are sanitised, NL-3)."""
    from netmon.api.bindings import _exec_ctx
    from netmon.api.errors import ApiError
    from netmon.infra import credentials as cr
    from netmon.infra import kinds
    from netmon.infra.bindings.preview import apply_ctx
    from netmon.infra.collector.interface import CollectFailure, DeviceRef

    spec = kinds.get("sql_query")
    if spec is None or spec.session_factory is None:
        raise ApiError(502, "db_error", "The SQL Server collector is not available")
    res = await cr.resolve_device(session, device, cr.DB)
    if res.handle is None:
        raise ApiError(
            502,
            "db_error",
            "No database credentials",
            [{"step": "login", "reason": "no_credentials"}],
        )
    secret = await cr.open_handle(session, res.handle)
    ref = DeviceRef(device.id, device.name, device.host, device.infra_kind)
    ctx = await _exec_ctx(session)  # the installation's protections, as the preview
    await session.rollback()
    sess = spec.session_factory()
    apply_ctx(sess, ctx)
    try:
        await sess.open(ref, secret)
        from netmon.infra.sql import privileges as sql_privileges
        from netmon.infra.sql.session import binding_key

        # [S5-04] the binding's own instance (params.instance / params.port)
        rep = await sql_privileges.run_checker(sess, binding_key(params or {}))
    except CollectFailure as exc:
        raise ApiError(
            502,
            "db_error",
            f"SQL Server check failed at {exc.step}",
            [{"step": exc.step, "reason": exc.error_class}],
        ) from None
    finally:
        await sess.close()
    return dict(rep or {})


async def before_bind(
    session: Any, device: Any, body: Any, params: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """With `accept_risk_digest`: a fresh check — another digest → `409 privileges_changed`
    (nothing created). Returns the report to store."""
    if body is None or not getattr(body, "accept_risk_digest", None):
        return None
    from netmon.api.errors import ApiError

    rep = await fresh_check(session, device, params)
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
    """In the bind's transaction: the source row (created with the binding) and, with an
    acceptance, the report, the acceptance and `infra_sql.risk_accept`."""
    from netmon.services import audit

    if not applies(b.template_id):
        return
    await session.execute(
        text("INSERT INTO infra_sql_sources (binding_id) VALUES (:b) ON CONFLICT DO NOTHING"),
        {"b": b.id},
    )
    if rep is None:
        return
    await apply_report(session, rt, b.id, device, rep)
    await session.execute(
        text(
            "UPDATE infra_sql_sources SET risk_accepted_digest = :d, risk_accepted_at = now(), "
            "risk_accepted_by = :u WHERE binding_id = :b"
        ),
        {"d": rep.get("digest"), "u": actx.actor_user_id, "b": b.id},
    )
    await audit.record(
        session,
        actx,
        "infra_sql.risk_accept",
        audit.entity("device", device.id, device.name, device_id=device.id),
        {
            "privileges": [None, pstate.excess_ids(rep)],
            "digest": [None, rep.get("digest")],
            "binding_id": [None, b.id],
        },
    )


def frame(rt: Any, template_id: str, binding_id: int, action: str) -> None:
    """After the commit: one `config.changed` `infra_sql_source` frame per binding."""
    if applies(template_id):
        rt.hub.broadcast(
            "config.changed",
            {"entity": "infra_sql_source", "id": binding_id, "action": action},
            admin_only=True,
        )
