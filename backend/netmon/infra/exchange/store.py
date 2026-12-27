"""[infra-S6] S6-09 / S6-10 the database side of Exchange organisations (data-model
§ `infra_exchange_orgs`; api.md § [infra-S6] `ExchangeOrg`, `ExchangeCmdlets`; architecture
§ IT.11.7, IT.11.9, IT.11.10).

- **API side**: `org_binding` (`404`, `422 not_exchange_binding`, the binding's lock first),
  `page` / `one` (`ExchangeOrg`: the organisation, versions and support, members with their
  version and "removed" mark, member notices, DAGs (and the S4 cluster binding of the same
  name), databases not on their preferred server (item 26), the option-B state); `cmdlets_out`
  (`ExchangeCmdlets`: `privileges.excess` only for admins). Never a password, a filter value, a
  command line or CLIXML (NL-3): cmdlet names only.
- **Option B gate**: [1.11 stage D] the `mgmt_cmdlets` risk accepted on the device's PowerShell
  collection sensor (`netmon.infra.exchange.acceptance`; it replaces the 1.10 toggles and
  opt-in) and a privilege state that does not block, or no cmdlet query (architecture
  § IT.11.9). Without the acceptance no PSRP job at all; while `blocked`, only the shared
  check-only job (one `Get-Command` per check interval) so the organisation can unblock.
- **Writer hook** (`apply_result`): member notices after an `ldap` collection, the privilege
  report of a `psrp` job.
- **Privileges**: the shared rules (`netmon.infra.privileges`, `PrivilegeSource` `EXCHANGE`,
  one row per `exchange_org` binding, `privilege_method = "exchange_rbac"`).

Certificates expiring (item 25) and queues (item 24) come from the member servers' own sensors,
read once per page (`_member_values`, one statement for every member of the page, never one per
row; nothing read from a server, no opt-in needed):

- **queues**: the `exchange_server` binding's `queues` sensor channels (the
  `MSExchangeTransportQueues` counters): `total` = delivery + submission + unreachable + poison
  (every message queued on the server, as option B's `Get-Queue` sum; `retry_mailbox` and
  `largest` are parts of the delivery queues and are not added again), `poison` = the poison
  queue. A member with no counter values yet falls back to option B's `cmdlet_queues` rows of
  the organisation (when the opt-in collected them): `MessageCount` summed per server, the
  `<server>\\Poison` queue as `poison` — one row per member, never both.
- **certificates_expiring**: the `exchange_endpoints` binding's `days_left` channels of the
  `smtp_25`, `smtp_587` and `certificate_443` sensors (port from the sensor), listed when
  `days_left` is at or below the warning bound of item 25 — the sensor's own override, else the
  binding's `cert_warning_days` param when > 0, else the setting `infra_exchange_cert_warning_days`
  (the bound the sensor itself is evaluated with). `subject_cn`: the CN exactly as the probe
  reported it, from the endpoints binding's attributes-only set of that probe (`cert_smtp_25`,
  `cert_smtp_587`, `cert_tls_443`, template v2; read in the same set-rows statement); null
  before the first collection, when no TLS ran, or on a v1 binding. Option B's `certificates`
  rows carry no port and are not used."""

from __future__ import annotations

import base64
import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy import text

from netmon.infra.exchange import org as xorg
from netmon.infra.privileges import state as pstate

TEMPLATES = (xorg.TEMPLATE,)
MGMT_FEATURE = "infra_mgmt_cmdlets"
AREA_FEATURE = "infra_applications"
CLUSTER_TEMPLATE = "windows_failover_cluster"


def src() -> pstate.PrivilegeSource:
    return pstate.SOURCES["psrp"]


def applies(template_id: str) -> bool:
    return template_id in TEMPLATES


# ------------------------------------------------------------------ option B gate
def toggles_on(rt: Any) -> bool:
    f = getattr(rt, "features", None)
    return f is not None and f.enabled(AREA_FEATURE) and f.enabled(MGMT_FEATURE)


def feature_state(rt: Any) -> str:
    """`ExchangeCmdlets.feature_state`: "on" (both ON), "inactive" (the cmdlets toggle stored ON
    while `infra_applications` is OFF), else "off"."""
    f = getattr(rt, "features", None)
    if f is None or not f.enabled(MGMT_FEATURE):
        return "off"
    return "on" if f.enabled(AREA_FEATURE) else "inactive"


# ------------------------------------------------------------------ texts
def excess_names(rep: Mapping[str, Any]) -> list[str]:
    return pstate.excess_ids(rep)


def message_l10n(rep: Mapping[str, Any]) -> dict[str, str]:
    state = rep.get("state")
    if state == "excess":
        ids = excess_names(rep)
        shown = ", ".join(ids[:5]) + ("…" if len(ids) > 5 else "")
        return {
            "en": f"The cmdlet account can run {len(ids)} commands beyond the approved ones: "
            f"{shown}",
            "he": f"חשבון פקודות הניהול יכול להריץ {len(ids)} פקודות מעבר למאושרות: {shown}",
        }
    if state == "unknown":
        return {
            "en": "The cmdlet account's commands could not be listed",
            "he": "לא ניתן לרשום את הפקודות של חשבון פקודות הניהול",
        }
    if state == "read_only":
        return {
            "en": "The cmdlet account can run only the approved commands",
            "he": "חשבון פקודות הניהול יכול להריץ רק את הפקודות המאושרות",
        }
    return {"en": "Privileges not checked yet", "he": "ההרשאות עוד לא נבדקו"}


def privileges_out(rep: Mapping[str, Any], blocking_now: bool, admin: bool) -> dict[str, Any]:
    """api.md `PrivilegeReport` (method `exchange_rbac` | `none`; excess = cmdlet names)."""
    return {
        "state": rep.get("state") or "not_checked",
        "method": rep.get("method"),
        "excess": list(rep.get("excess") or []) if admin else [],
        "digest": rep.get("digest"),
        "checked_at": rep.get("checked_at"),
        "blocking": bool(blocking_now),
        "message_l10n": message_l10n(rep),
        "notes": [n for n in rep.get("notes") or [] if isinstance(n, str)],
    }


# ------------------------------------------------------------------ API side
async def org_binding(session: Any, binding_id: int, group_ids: Iterable[int] = ()) -> Any:
    """The `exchange_org` binding (FOR KEY SHARE; its device and group, and `group_ids` — the
    groups a members confirm creates devices in — first); `404`, `422 not_exchange_binding`."""
    from netmon.api.errors import ApiError, not_found
    from netmon.infra.inventory import locks
    from netmon.models.infra import TemplateBinding

    await locks.share_binding(session, binding_id, group_ids)  # a binding delete waits (S1 QA D1)
    b = await session.get(TemplateBinding, binding_id, populate_existing=True)
    if b is None:
        raise not_found("Binding")
    if not applies(b.template_id):
        raise ApiError(
            422,
            "not_exchange_binding",
            "Not an Exchange organisation binding",
            [{"loc": ["path", "binding_id"], "msg": "not an exchange_org binding"}],
        )
    return b


async def org_row(session: Any, binding_id: int) -> Any:
    return (
        await session.execute(
            text("SELECT * FROM infra_exchange_orgs WHERE binding_id = :b"), {"b": binding_id}
        )
    ).first()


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
SELECT b.id AS binding_id, b.device_id, b.resolved, b.detected_version, b.version_status,
       b.detected_facts, d.name AS device_name, o.binding_id AS o_id, o.org_name, o.org_guid,
       o.versions_seen, o.server_order, o.member_notices, o.server_failures, o.cmdlets_opt_in,
       o.cmdlets_opt_in_at, ou.username AS opt_in_by_name, o.privilege_state,
       o.privileges_excess, o.privilege_notes, o.privileges_digest, o.privileges_checked_at,
       o.privilege_method, o.risk_accepted_digest, o.risk_accepted_at,
       u.username AS accepted_by_name
FROM template_bindings b
JOIN devices d ON d.id = b.device_id
LEFT JOIN infra_exchange_orgs o ON o.binding_id = b.id
LEFT JOIN users u ON u.id = o.risk_accepted_by
LEFT JOIN users ou ON ou.id = o.cmdlets_opt_in_by
WHERE b.template_id = ANY(:t) {where}
ORDER BY d.name, b.id
LIMIT :n
"""


async def _members(session: Any, org_device_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    """org device id → its members (`member_of`, source `ldap`, and the organisation device
    itself when it is one of its servers: `self`; `org.MEMBERS_SQL`) with the version of their
    `exchange_server` binding and the "removed" mark. One statement."""
    rows = (
        await session.execute(
            text(
                "SELECT m.org_id, d.id, d.name, m.self, "
                "(SELECT sb.detected_version FROM template_bindings sb WHERE sb.device_id = d.id "
                " AND sb.template_id = :srv ORDER BY sb.id LIMIT 1) AS version "
                f"FROM {xorg.MEMBERS_SQL} m JOIN devices d ON d.id = m.member_id "
                "WHERE m.org_id = ANY(:o) ORDER BY d.name, d.id"
            ),
            {"o": org_device_ids, "srv": xorg.SERVER_TEMPLATE},
        )
    ).all()
    out: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(int(r.org_id), []).append(
            {
                "device_id": int(r.id),
                "name": r.name,
                "removed": False,
                "version": r.version,
                "self": bool(r.self),
            }  # fmt: skip
        )
    return out


def mark_removed(members: list[dict[str, Any]], notices: Sequence[Any]) -> list[dict[str, Any]]:
    """`removed` from the member notices: a member whose name (or short name) has "removed" as
    its latest notice. (`infra_relations` has no `attributes` column: the contract's
    `attributes.removed_at` is kept as the notice instead — no DDL on the shared table.)"""
    last: dict[str, str] = {}
    for n in notices or []:
        if isinstance(n, Mapping) and n.get("server"):
            last[str(n["server"]).lower()] = str(n.get("change"))
    for m in members:
        name = str(m["name"]).lower()
        m["removed"] = (last.get(name) or last.get(name.split(".", 1)[0])) == "removed"
    return members


async def _set_rows(
    session: Any, binding_ids: list[int], set_keys: Sequence[str]
) -> dict[tuple[int, str], list[Any]]:
    """(binding id, set key) → the present instances (`label`, `attributes`). One statement."""
    rows = (
        await session.execute(
            text(
                "SELECT s.binding_id, s.set_key, i.label, i.attributes FROM infra_instance_sets s "
                "JOIN infra_instances i ON i.set_id = s.id WHERE s.binding_id = ANY(:b) "
                "AND s.set_key = ANY(:k) AND i.present ORDER BY i.label"
            ),
            {"b": binding_ids, "k": list(set_keys)},
        )
    ).all()
    out: dict[tuple[int, str], list[Any]] = {}
    for r in rows:
        out.setdefault((int(r.binding_id), r.set_key), []).append(r)
    return out


async def _clusters_by_name(session: Any) -> dict[str, int]:
    """Lower-case cluster name → the S4 `windows_failover_cluster` binding (the `dag_cluster`
    rule: the DAG's name equals the cluster's; never re-read)."""
    rows = (
        await session.execute(
            text(
                "SELECT b.id, d.name, c.cluster_name FROM template_bindings b "
                "JOIN devices d ON d.id = b.device_id "
                "LEFT JOIN infra_cluster_sources c ON c.binding_id = b.id "
                "WHERE b.template_id = :t ORDER BY b.id"
            ),
            {"t": CLUSTER_TEMPLATE},
        )
    ).all()
    out: dict[str, int] = {}
    for r in rows:
        for name in (r.cluster_name, r.name):
            if name:
                out.setdefault(str(name).split(".", 1)[0].lower(), int(r.id))
    return out


def _attr(row: Any, *names: str) -> Any:
    a = row.attributes or {}
    by = {str(k).lower(): v for k, v in a.items()}
    for n in names:
        if by.get(n.lower()) not in (None, ""):
            return by[n.lower()]
    return None


def _flag(v: Any) -> bool | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes")


# ------------------------------------------------------------------ items 24 / 25
QUEUES_SENSOR = "queues"  # exchange_server
QUEUE_CHANNELS = ("delivery", "submission", "unreachable", "poison")  # summed into `total`
CERT_SENSORS = {"smtp_25": 25, "smtp_587": 587, "certificate_443": 443}  # exchange_endpoints
CERT_SETS = {"smtp_25": "cert_smtp_25", "smtp_587": "cert_smtp_587",
             "certificate_443": "cert_tls_443"}  # sensor → its probe's CN set (v2)  # fmt: skip
CERT_CHANNEL = "days_left"
CERT_WARNING = {"setting": "infra_exchange_cert_warning_days", "param": "cert_warning_days"}
CERT_WARNING_SETTING = str(CERT_WARNING["setting"])
CMDLET_QUEUES_SET = "cmdlet_queues"  # exchange_org, option B


async def _member_values(session: Any, device_ids: list[int]) -> list[Any]:
    """The member servers' `queues` (`exchange_server`) and certificate (`exchange_endpoints`)
    sensors with their channels' last values and own `warning_min` and the binding's params.
    One statement for all members of the page."""
    if not device_ids:
        return []
    return list(
        (
            await session.execute(
                text(
                    "SELECT b.id AS binding_id, b.device_id, b.template_id, b.params, "
                    "s.id AS sensor_id, "
                    "s.config->>'sensor' AS sensor, "
                    "jsonb_object_agg(c.key, c.last_value) FILTER (WHERE c.key IS NOT NULL) "
                    "AS vals, "
                    "jsonb_object_agg(c.key, c.warning_min) FILTER (WHERE c.key IS NOT NULL) "
                    "AS wmin "
                    "FROM template_bindings b JOIN sensors s "
                    "ON s.config->>'binding_id' = CAST(b.id AS text) "
                    "LEFT JOIN sensor_channels c ON c.sensor_id = s.id "
                    "WHERE b.device_id = ANY(:d) AND ("
                    "(b.template_id = :srv AND s.config->>'sensor' = :q) OR "
                    "(b.template_id = :ep AND s.config->>'sensor' = ANY(:certs))) "
                    "GROUP BY b.id, b.device_id, b.template_id, b.params, s.id ORDER BY s.id"
                ),
                {"d": device_ids, "srv": xorg.SERVER_TEMPLATE, "q": QUEUES_SENSOR,
                 "ep": xorg.ENDPOINTS_TEMPLATE, "certs": list(CERT_SENSORS)},
            )
        ).all()
    )  # fmt: skip


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def queues_out(
    members: Sequence[Mapping[str, Any]], values: Sequence[Any], cmdlet_rows: Sequence[Any]
) -> list[dict[str, Any]]:
    """`ExchangeOrg.queues`: one row per member with queue values, in the members' order — the
    counters of its `queues` sensor, else option B's `cmdlet_queues` rows for that server."""
    counters: dict[int, dict[str, Any]] = {}
    for v in values:
        if v.template_id == xorg.SERVER_TEMPLATE and v.sensor == QUEUES_SENSOR:
            vals = v.vals or {}
            if any(_num(vals.get(k)) is not None for k in QUEUE_CHANNELS):
                counters.setdefault(int(v.device_id), vals)  # first binding of the device
    by_server: dict[str, list[float]] = {}
    for i in cmdlet_rows:
        server, count = _attr(i, "server"), _num(_attr(i, "MessageCount"))
        if server is None or count is None:
            continue
        acc = by_server.setdefault(str(server).split(".", 1)[0].lower(), [0.0, 0.0])
        acc[0] += count
        if str(_attr(i, "Identity") or i.label).rsplit("\\", 1)[-1].lower() == "poison":
            acc[1] += count
    out = []
    for m in members:
        did = int(m["device_id"])
        vals = counters.get(did)
        if vals is not None:
            nums = [_num(vals.get(k)) for k in QUEUE_CHANNELS]
            total, poison = sum(n for n in nums if n is not None), nums[-1] or 0.0
        else:
            acc = by_server.get(str(m["name"]).split(".", 1)[0].lower())
            if acc is None:
                continue
            total, poison = acc
        out.append({"device_id": did, "total": int(total), "poison": int(poison)})
    return out


def _cn(rows: Sequence[Any] | None) -> str | None:
    """The CN the probe reported for the certificate now presented (the present row)."""
    for i in rows or []:
        cn = _attr(i, "subject_cn")
        if cn is not None:
            return str(cn)
    return None


def certificates_expiring(
    members: Sequence[Mapping[str, Any]],
    values: Sequence[Any],
    setting: Any,
    sets: Mapping[tuple[int, str], list[Any]] | None = None,
) -> list[dict[str, Any]]:
    """`ExchangeOrg.certificates_expiring`: each member certificate whose `days_left` is at or
    below its item 25 warning bound, soonest first; `subject_cn` from the probe's CN set."""
    from netmon.infra.collector import bounds

    ids = {int(m["device_id"]) for m in members}
    seen: set[tuple[int, int]] = set()
    out = []
    for v in values:
        port = CERT_SENSORS.get(v.sensor)
        did = int(v.device_id)
        if v.template_id != xorg.ENDPOINTS_TEMPLATE or port is None or did not in ids:
            continue
        days = _num((v.vals or {}).get(CERT_CHANNEL))
        if days is None or (did, port) in seen:
            continue
        warn = _num((v.wmin or {}).get(CERT_CHANNEL))  # the per-sensor override wins
        if warn is None:
            warn = bounds.resolve_ref(CERT_WARNING, v.params or {}, {CERT_WARNING_SETTING: setting})
        if warn is None or days > warn:
            continue
        seen.add((did, port))
        cn = _cn((sets or {}).get((int(v.binding_id), CERT_SETS[v.sensor])))
        out.append({"device_id": did, "port": port, "days_left": int(days), "subject_cn": cn})
    out.sort(key=lambda c: (c["days_left"], c["device_id"], c["port"]))
    return out


def cmdlets_out(
    r: Any,
    rt: Any,
    protection: bool,
    admin: bool,
    credential: bool,
    members: Sequence[Mapping[str, Any]],
    cmdlets_accepted: bool = False,
) -> dict[str, Any]:
    """`ExchangeCmdlets` of a page row (`r` with the `o.*` columns). [1.11 stage D]
    `cmdlets_accepted`: the `mgmt_cmdlets` risk is accepted on the device's PowerShell
    collection sensor (`acceptance.accepted_bindings`, the collector's option-B gate; it
    replaces the 1.10 toggles and opt-in) — only then is a server serving the cmdlets."""
    from netmon.services.serialize import iso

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
    order = [int(x) for x in (r.server_order or []) if isinstance(x, int)]
    names = {m["device_id"]: m["name"] for m in members}
    live = [m["device_id"] for m in members if not m["removed"]]
    failures = r.server_failures or {}
    ranked = sorted(live, key=lambda d: (order.index(d) if d in order else len(order), d))
    serving = next((d for d in ranked if str(d) not in failures), None)
    return {
        "feature_on": toggles_on(rt),
        "feature_state": feature_state(rt),
        "opt_in": bool(r.cmdlets_opt_in),
        "opt_in_by": r.opt_in_by_name,
        "opt_in_at": iso(r.cmdlets_opt_in_at),
        "credential": credential,
        "privileges": privileges_out(rep, blocking_now, admin),
        "risk": {
            "accepted": accepted is not None,
            "accepted_at": iso(r.risk_accepted_at),
            "accepted_by": r.accepted_by_name,
            "digest": accepted,
            "current": accepted is not None and accepted == rep.get("digest"),
        },
        "serving_server": (
            {"device_id": serving, "name": names.get(serving, "")}
            if serving is not None and cmdlets_accepted
            else None
        ),
        "server_failures": [
            {
                "device_id": int(k),
                "name": names.get(int(k), ""),
                "reason": str(v.get("reason")),
                "at": v.get("at"),
            }
            for k, v in sorted(failures.items())
            if str(k).isdigit() and isinstance(v, dict)
        ],  # fmt: skip
    }


async def page(
    session: Any,
    rt: Any,
    *,
    admin: bool,
    binding_ids: Sequence[int] | None = None,
    q: str | None = None,
    after: tuple[str, int] | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """`ExchangeOrg[]` ordered by device name, binding id. A fixed number of statements per
    page (rows, collection states, members, set rows, the members' queue and certificate
    sensors, clusters, psrp credentials)."""
    from netmon.infra import credentials as cr
    from netmon.infra import texts
    from netmon.infra.bindings import version as ver
    from netmon.infra.exchange import acceptance
    from netmon.services import settings as settings_svc

    protection = bool(await settings_svc.get(session, "infra_mgmt_cmdlets_block_excess"))
    where: list[str] = []
    params: dict[str, Any] = {"t": list(TEMPLATES), "n": limit}
    if binding_ids is not None:
        where.append("b.id = ANY(:ids)")
        params["ids"] = list(binding_ids)
    if q:
        where.append("(d.name ILIKE :q OR d.host ILIKE :q OR o.org_name ILIKE :q)")
        params["q"] = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    if after is not None:
        where.append("(d.name, b.id) > (:an, :ab)")
        params["an"], params["ab"] = after
    sql = PAGE_SQL.format(where="".join(f"AND {w} " for w in where))
    rows = (await session.execute(text(sql), params)).all()
    if not rows:
        return []
    dids = sorted({int(r.device_id) for r in rows})
    bids = [int(r.binding_id) for r in rows]
    states = {
        int(r.device_id): r
        for r in (
            await session.execute(
                text(
                    "SELECT * FROM infra_collection_state WHERE source = 'ldap' "
                    "AND device_id = ANY(:d)"
                ),
                {"d": dids},
            )
        ).all()
    }
    members = await _members(session, dids)
    member_ids = sorted({m["device_id"] for ms in members.values() for m in ms})
    values = await _member_values(session, member_ids)
    ep_ids = sorted({int(v.binding_id) for v in values if v.sensor in CERT_SENSORS})
    sets = await _set_rows(
        session, bids + ep_ids, ("dags", "databases", CMDLET_QUEUES_SET, *CERT_SETS.values())
    )
    cert_warning = await settings_svc.get(session, CERT_WARNING_SETTING) if values else None
    clusters = await _clusters_by_name(session)
    creds = await _psrp_credentials(session, dids)
    accepted = await acceptance.accepted_bindings(session)  # [1.11 stage D] option B's gate
    labels = await cr.credential_labels(
        session, {st.credential_ref for st in states.values()} - {None}
    )
    sctx = await ver.support_ctx(session, rt.clock.now())
    on = rt.features.enabled(AREA_FEATURE)
    out = []
    for r in rows:
        bid, did = int(r.binding_id), int(r.device_id)
        st = states.get(did)
        collection = (
            texts.state_out(st._mapping, labels, now=rt.clock.now())  # noqa: SLF001
            if st is not None
            else None
        )
        status, support = ver.support_view(
            r.resolved or {}, r.detected_version, r.version_status, sctx, facts=r.detected_facts
        )
        mem = mark_removed(members.get(did, []), r.member_notices or [])
        dags = [
            {"name": i.label, "servers": int(_attr(i, "servers") or 0),
             "cluster_binding_id": clusters.get(str(i.label).split(".", 1)[0].lower())}
            for i in sets.get((bid, "dags"), [])
        ]  # fmt: skip
        not_pref = [
            {"database": i.label, "mounted_on": str(_attr(i, "mounted_on")),
             "preferred": str(_attr(i, "preferred_server"))}
            for i in sets.get((bid, "databases"), [])
            if _flag(_attr(i, "on_preferred")) is False
        ]  # fmt: skip
        has_org = r.o_id is not None and r.org_guid is not None
        out.append(
            {
                "binding_id": bid,
                "device_id": did,
                "device_name": r.device_name,
                "org": {"name": r.org_name or "", "guid": str(r.org_guid)} if has_org else None,
                "version_status": status,
                "support": support,
                "versions": xorg.versions_out(r.resolved or {}, r.versions_seen or [], sctx),
                "members": mem,
                "member_notices": list(r.member_notices or []) if r.o_id is not None else [],
                "dags": dags,
                "databases_not_preferred": not_pref,
                "certificates_expiring": certificates_expiring(mem, values, cert_warning, sets),
                "queues": queues_out(mem, values, sets.get((bid, CMDLET_QUEUES_SET), [])),
                "cmdlets": cmdlets_out(r, rt, protection, admin, did in creds, mem, bid in accepted)
                if r.o_id is not None
                else _empty_cmdlets(rt, did in creds),
                "stale": not on or st is None or st.state != "ok",
                "collection": collection,
            }
        )
    return out


def _empty_cmdlets(rt: Any, credential: bool) -> dict[str, Any]:
    return {
        "feature_on": toggles_on(rt), "feature_state": feature_state(rt), "opt_in": False,
        "opt_in_by": None, "opt_in_at": None,
        "credential": credential, "privileges": privileges_out({}, False, False),
        "risk": {"accepted": False, "accepted_at": None, "accepted_by": None, "digest": None,
                 "current": False},
        "serving_server": None, "server_failures": [],
    }  # fmt: skip


async def _psrp_credentials(session: Any, device_ids: list[int]) -> set[int]:
    """The organisation devices a `psrp` credential resolves for (the inheritance walk)."""
    from netmon.infra import credentials as cr
    from netmon.models import Device

    out: set[int] = set()
    for did in device_ids:
        d = await session.get(Device, did)
        if d is not None and (await cr.resolve_device(session, d, cr.PSRP)).handle is not None:
            out.add(did)
    return out


async def one(session: Any, rt: Any, binding_id: int, *, admin: bool = True) -> dict[str, Any]:
    items = await page(session, rt, admin=admin, binding_ids=[binding_id], limit=1)
    if not items:
        from netmon.api.errors import not_found

        raise not_found("Binding")
    return items[0]


def frame(rt: Any, template_id: str, binding_id: int, action: str) -> None:
    """One `config.changed` `{"entity": "infra_exchange_org", "id", "action"}` frame."""
    if not applies(template_id):
        return
    rt.hub.broadcast(
        "config.changed",
        {"entity": "infra_exchange_org", "id": binding_id, "action": action},
        admin_only=False,
    )


# ------------------------------------------------------------------ fresh privilege check
async def fresh_check(session: Any, rt: Any, org_device: Any) -> dict[str, Any]:
    """`Get-Command` now, on the first member server in the organisation's order, with the
    organisation device's effective `psrp` credential (NL-1: only a member, only this
    credential); no transaction stays open while the server answers. `422 no_psrp_credential`
    without one; `502 psrp_error` with the step and reason."""
    from netmon.api.errors import ApiError, validation_error
    from netmon.infra import credentials as cr
    from netmon.infra.exchange import conntest
    from netmon.services import settings as settings_svc

    res = await cr.resolve_device(session, org_device, cr.PSRP)
    secret = await cr.open_handle(session, res.handle) if res.handle is not None else None
    if not secret:
        raise ApiError(
            422, "no_psrp_credential", "The organisation has no management cmdlets credential"
        )
    members = [m for m in await cr.psrp_members(session, int(org_device.id)) if m is not None]
    if not members:
        raise validation_error(["path", "binding_id"], "the organisation has no member servers yet")
    m = members[0]

    async def get(key: str) -> Any:
        return await settings_svc.get(session, key)

    limits = {
        "operation_timeout_s": int(await get("infra_psrp_operation_timeout_s")),
        "max_objects": int(await get("infra_psrp_max_objects")),
        "response_max_bytes": int(await get("infra_response_max_bytes")),
        "https_only": bool(await get("infra_exchange_psrp_https_only")),
    }
    server = {"device_id": int(m.id), "name": m.name, "host": m.host}
    await session.rollback()
    out = await conntest.psrp_test(rt, server, secret, limits)
    rep = dict(out.get("privileges") or {})
    rep.setdefault("method", "exchange_rbac")
    return rep


async def apply_report(
    session: Any, rt: Any, binding_id: int, dev: Any, rep: Mapping[str, Any]
) -> dict[str, Any]:
    from netmon.infra.privileges import store

    notes = [n for n in rep.get("notes") or [] if isinstance(n, str) and n.startswith("missing: ")]
    return await store.apply_report(
        session, rt, src(), binding_id, dev, rep, {"privilege_notes": notes}
    )


# ------------------------------------------------------------------ the writer's hook
async def apply_result(session: Any, rt: Any, dev: Any, res: Any) -> tuple[bool, list[Any]]:
    """The writer's hook for an `ldap` / `psrp` result of an organisation device (in its
    transaction). `ldap`: the member notices of each `exchange_org` binding's `servers` rows
    (`org.after_collection`; an `ok`, not truncated result only — a partial read never marks a
    member removed). `psrp`: the cmdlet account's privilege report when the check ran now (the
    check-only job of a blocked organisation included, IT.11.9: that is how it unblocks).
    Returns (whether the device's warning mark changed, the events to publish after commit)."""
    by_binding: dict[int, dict[str, Any]] = {}
    for q in res.results or []:
        by_binding.setdefault(int(q.binding_id), {})[q.query_id] = q
    bids = await _org_bindings_of(session, int(dev.id))
    if not bids:
        return False, []
    changed = False
    evs: list[Any] = []
    if res.source == "ldap":
        for bid in bids:
            q = by_binding.get(bid, {}).get(xorg.SERVERS_QUERY)
            if q is None or q.status != "ok" or q.truncated:
                continue
            evs.extend(await xorg.after_collection(session, rt, bid, dev, q.rows or []))
        if evs:
            _pending_frames(rt).update(bids)
    elif res.source == "psrp":
        rep = dict((res.facts or {}).get("privileges") or {})
        if rep.pop("checked", False) and rep.get("state"):
            for bid in bids:  # one organisation binding per device in practice
                out = await apply_report(session, rt, bid, dev, rep)
                changed = changed or bool(out["warnings_changed"])
            _pending_frames(rt).update(bids)
    return changed, evs


async def _org_bindings_of(session: Any, device_id: int) -> list[int]:
    rows = await session.execute(
        text(
            "SELECT b.id FROM template_bindings b JOIN infra_exchange_orgs o "
            "ON o.binding_id = b.id WHERE b.device_id = :d AND b.template_id = ANY(:t) "
            "ORDER BY b.id"
        ),
        {"d": device_id, "t": list(TEMPLATES)},
    )
    return [int(r.id) for r in rows]


def _pending_frames(rt: Any) -> set[int]:
    """Bindings whose `config.changed` frame waits for the writer's commit (`flush_frames`)."""
    pending = getattr(rt, "_infra_exchange_frames", None)
    if pending is None:
        pending = set()
        try:
            rt._infra_exchange_frames = pending  # noqa: SLF001
        except AttributeError:
            pass
    return pending  # type: ignore[no-any-return]


def flush_frames(rt: Any) -> None:
    """After the writer's commit: one `config.changed` frame per organisation that changed."""
    pending = getattr(rt, "_infra_exchange_frames", None)
    if not pending:
        return
    for bid in sorted(pending):
        frame(rt, xorg.TEMPLATE, bid, "updated")
    pending.clear()
