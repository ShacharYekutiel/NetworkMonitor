"""[infra-S6] S6-06 the organisation device and its members (architecture § IT.11.10; api.md
§ [infra-S6] `ExchangePreview`, `POST /api/infra/exchange/{binding}/members`).

- **Bind preview** (`preview_hook`): the `exchange` block of an `exchange_org` dry run, built
  from the preview's own query results (`org`, `servers`, `dags`, `databases`): org name and
  GUID, servers (DNS name, version, roles, DAG) matched to existing devices — DNS name first
  (host or name), then short name, case-insensitive; **ambiguous is never linked** (`skip` with
  `candidates`, the S1 / S4 rules); the organisation device itself takes part (bound on one of
  its own servers: that row links to it, `self`, never a duplicate) —, DAGs, the database
  count, versions with their support. Nothing is stored. The LDAP reads go through the
  organisation device's effective `ldap` credential only, to that credential's own DCs (NL-1:
  the runner resolves it; `infra/ldap` never connects to the device's host).
- **Apply** (`before_bind` / `after_bind`): one `exchange_org` binding per organisation GUID
  (`409 exchange_org_bound` naming the existing device); the `infra_exchange_orgs` row in the
  bind's transaction, and the `servers` rows it read stored in the binding's `servers` set
  (`seed_servers`: the members preview / confirm work before the first collection).
- **Members** (`confirm`): link / create the server devices (`infra_kind = server`),
  `member_of` → the organisation device (source `ldap`), optional `exchange_server` /
  `exchange_endpoints` bindings with defaults and no per-device dry run (the AD-import rule);
  created devices in `created_members`. Only servers of the current read are accepted
  (`422 unknown_server`).
- **Later changes** (`after_collection`): a new server → one notice + one `infra_sync` event
  (never created automatically); a server gone → `member_of` kept, one `removed` notice + one
  event (`infra_relations` has no `attributes` column: the "removed" mark is the notice);
  never deleted or paused.

Version from LDAP `serialNumber` (`Version 15.2 (Build 32562.17)`, the build's leading `3`
subtracted — **unverified**, architecture § IT.11.8)."""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from sqlalchemy import text

from netmon.infra.exchange import join

TEMPLATE = "exchange_org"
SERVER_TEMPLATE = "exchange_server"
ENDPOINTS_TEMPLATE = "exchange_endpoints"
SOURCE = "ldap"
ORG_QUERY = "org"
SERVERS_QUERY = "servers"
DAGS_QUERY = "dags"
DATABASES_QUERY = "databases"
MAX_MEMBERS = 100
_SERIAL_RE = re.compile(r"Version\s+(\d+)\.(\d+)\s*\(Build\s+(\d+)\.(\d+)\)", re.IGNORECASE)
_DOTTED_RE = re.compile(r"^\s*(\d{1,3})\.(\d{1,3})\.(\d{1,6})\.(\d{1,6})")
# msExchCurrentServerRoles bits (Exchange 2013+; **unverified** per version)
ROLE_BITS = ((2, "Mailbox"), (4, "ClientAccess"), (16, "UnifiedMessaging"),
             (32, "HubTransport"), (64, "EdgeTransport"))  # fmt: skip


# The organisation's members, one row per (organisation device, member device): the `member_of`
# relations (source `ldap`), plus the organisation device itself when it is one of its own
# servers — derived, nothing stored (no relation from a device to itself): the organisation
# device carries an `exchange_server` binding (what the members confirm's self link binds) and
# matches a server of this organisation's `servers` set (full or short name / DNS name,
# case-insensitive, as `plan_notices`; a row kept with `present = false` still counts, so a
# server gone stays a member with its `removed` notice, as any member). Every reader of "the
# members" uses this derived table.
_KEYS_SQL = (
    "ARRAY[lower(rtrim({x}, '.')), CASE WHEN {x} ~ '^[0-9]{{1,3}}(\\.[0-9]{{1,3}}){{3}}$' "
    "OR {x} LIKE '%:%' THEN NULL ELSE split_part(lower(rtrim({x}, '.')), '.', 1) END]"
)


def _keys_sql(*cols: str) -> str:
    """SQL: the lower-case full and short names (no IP literal's first octet) of `cols`."""
    return "(" + " || ".join(_KEYS_SQL.format(x=c) for c in cols) + ")"


MEMBERS_SQL = (
    "(SELECT r.to_device_id AS org_id, r.from_device_id AS member_id, false AS self "
    "FROM infra_relations r WHERE r.kind = 'member_of' AND r.source = 'ldap' "
    "UNION SELECT b.device_id, b.device_id, true FROM template_bindings b "
    "JOIN devices sd ON sd.id = b.device_id WHERE b.template_id = 'exchange_org' "
    "AND EXISTS (SELECT 1 FROM template_bindings xb WHERE xb.device_id = b.device_id "
    "AND xb.template_id = 'exchange_server') "
    "AND EXISTS (SELECT 1 FROM infra_instance_sets ss JOIN infra_instances si "
    "ON si.set_id = ss.id WHERE ss.binding_id = b.id AND ss.set_key = 'servers' AND "
    + _keys_sql("sd.host", "sd.name")
    + " && "
    + _keys_sql("si.label", "NULLIF(si.attributes->>'dns_name', '')")
    + "))"
)


def applies(template_id: str) -> bool:
    return template_id == TEMPLATE


# ------------------------------------------------------------------ rows (pure)
def _norm(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _get(row: Mapping[str, Any], *names: str) -> Any:
    by = {_norm(k): v for k, v in row.items()}
    for n in names:
        v = by.get(_norm(n))
        if v not in (None, ""):
            return v
    return None


def _first(v: Any) -> Any:
    vals = _values(v)
    return vals[0] if vals else None


def version_of_serial(serial: Any) -> str | None:
    """`Version 15.2 (Build 32562.17)` → `15.2.2562.17` (the build's leading 3 subtracted when
    it has five digits); an already dotted `15.2.2562.17` is kept; None otherwise."""
    s = _first(serial)
    if s is None:
        return None
    s = str(s)
    m = _SERIAL_RE.search(s)
    if m:
        major, minor, build, rev = (int(x) for x in m.groups())
        if build >= 30000:
            build -= 30000
        return f"{major}.{minor}.{build}.{rev}"
    m = _DOTTED_RE.match(s)
    return ".".join(m.groups()) if m else None


def _values(v: Any) -> list[Any]:
    """A multi-valued cell: a list, a JSON list text (B1's row cells) or one value."""
    if isinstance(v, list):
        return v
    if isinstance(v, str) and v.startswith("["):
        import json

        try:
            parsed = json.loads(v)
        except ValueError:
            return [v]
        return parsed if isinstance(parsed, list) else [v]
    return [] if v is None else [v]


def dns_of(network_address: Any) -> str | None:
    """The DNS name from `networkAddress` values (`ncacn_ip_tcp:<fqdn>`), lower case."""
    for v in _values(network_address):
        if isinstance(v, str) and v.lower().startswith("ncacn_ip_tcp:"):
            return v.split(":", 1)[1].strip().rstrip(".").lower() or None
    return None


def roles_of(v: Any) -> list[str]:
    if isinstance(v, list):
        return [str(x) for x in v]
    try:
        bits = int(_first(v))
    except (TypeError, ValueError):
        return [str(v)] if v else []
    return [name for bit, name in ROLE_BITS if bits & bit]


def _guid(v: Any) -> str | None:
    v = _first(v)
    if v is None:
        return None
    try:
        return str(uuid.UUID(str(v)))
    except ValueError:
        return None


def server_rows(rows: Sequence[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """The `servers` query's rows → `{name, dns_name, version, roles, dag, guid}`, by name."""
    out = []
    for r in rows or []:
        name = _first(_get(r, "name", "cn"))
        if not name:
            continue
        dns = _get(r, "dns_name")
        dns = str(dns).lower() if dns else dns_of(_get(r, "networkAddress"))
        version = _get(r, "version") or version_of_serial(_get(r, "serialNumber"))
        roles = _get(r, "roles")
        roles = roles_of(roles if roles is not None else _get(r, "msExchCurrentServerRoles"))
        # a stored row carries `dag`; a live `servers` read carries the DAG's DN, derived as the
        # collection side derives it (`join.cn_of`, the same helper)
        dag = _first(_get(r, "dag")) or join.cn_of(_get(r, "msExchMDBAvailabilityGroupLink"))
        out.append({
            "name": str(name)[:256], "dns_name": dns, "version": str(version) if version else None,
            "roles": roles, "dag": str(dag) if dag else None,
            "guid": _guid(_get(r, "objectGUID", "guid")),
        })  # fmt: skip
    return sorted(out, key=lambda s: s["name"].lower())


def org_of_rows(rows: Sequence[Mapping[str, Any]] | None) -> dict[str, str] | None:
    for r in rows or []:
        name = _first(_get(r, "name", "cn"))
        guid = _guid(_get(r, "objectGUID", "guid"))
        if name and guid:
            return {"name": str(name)[:256], "guid": guid}
    return None


def dag_rows(rows: Sequence[Mapping[str, Any]] | None, servers: Sequence[Mapping[str, Any]]):  # noqa: ANN201
    by_dag: dict[str, int] = {}
    for s in servers:
        if s.get("dag"):
            by_dag[str(s["dag"]).lower()] = by_dag.get(str(s["dag"]).lower(), 0) + 1
    out = []
    for r in rows or []:
        name = _first(_get(r, "name", "cn"))
        if not name:
            continue
        n = _get(r, "servers")
        try:
            count = int(n) if n is not None else by_dag.get(str(name).lower(), 0)
        except (TypeError, ValueError):
            count = by_dag.get(str(name).lower(), 0)
        out.append({"name": str(name), "servers": count})
    return sorted(out, key=lambda d: d["name"].lower())


def versions_seen(servers: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for s in servers:
        if s.get("version"):
            counts[s["version"]] = counts.get(s["version"], 0) + 1
    return [{"version": v, "servers": counts[v]} for v in sorted(counts, key=_vkey, reverse=True)]


def _vkey(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in v.split("."))
    except ValueError:
        return ()


# ------------------------------------------------------------------ device matching (pure)
# What a server that matches no existing device is proposed as: `skip` (owner decision: nothing
# is added unless the admin chooses `create` on the row, in the members confirm). Also the
# SharePoint farm's typed names (`farm.match_names`) and the servers that appear later (the
# members preview after a `new` notice: offered, never created by the collection).
UNMATCHED_ACTION = "skip"
_HOSTNAME_RE = re.compile(r"^[a-z0-9_-]+(\.[a-z0-9_-]+)+$")
_IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


def _nk(v: Any) -> str:
    """A host / name compared: trimmed, lower case, no trailing dot."""
    return str(v or "").strip().lower().rstrip(".")


def _is_ip(k: str) -> bool:
    return bool(_IPV4_RE.match(k)) or ":" in k


def _short_of(k: str) -> str | None:
    """The short name (before the first dot); none for an IP literal (`10.0.0.5` is not `10`)."""
    return None if not k or _is_ip(k) else k.split(".", 1)[0]


def _dotted(d: Any) -> list[str]:
    """The device's DNS-looking names with a domain (host or name), IP literals left out."""
    out = []
    for k in (_nk(d.host), _nk(d.name)):
        if k and k not in out and _HOSTNAME_RE.match(k) and not _is_ip(k):
            out.append(k)
    return out


def _conflicts(d: Any, dns: str) -> str | None:
    """A device found by its short name whose own DNS name(s) disagree with the server's (another
    domain): the first such name, else None. A partial name of the same FQDN (`ex1.corp` for
    `ex1.corp.example`) agrees."""
    if "." not in dns:
        return None
    names = _dotted(d)
    if not names or any(dns == k or dns.startswith(k + ".") for k in names):
        return None
    return names[0]


def _warn_several(server: str, cands: Sequence[Any]) -> dict[str, str]:
    names = ", ".join(_shown(c.name) for c in cands[:5]) + (", …" if len(cands) > 5 else "")
    n = len(cands)
    return _l10n(
        f"{n} devices match {server} ({names}): not linked. Choose the right one, or skip.",
        f"{n} התקנים תואמים את {server} ({names}): לא קושר. בחרו את ההתקן הנכון, או דלגו.",
    )


def _warn_conflict(server: str, dns: str, d: Any, other: str) -> dict[str, str]:
    name = _shown(d.name)
    return _l10n(
        f"{name} matches {server} by its short name only, but its DNS name {other} is not "
        f"{dns}: not linked. Link it if it is the same server.",
        f"{name} תואם את {server} לפי השם הקצר בלבד, אבל שם ה-DNS שלו {other} אינו {dns}: "
        "לא קושר. קשרו אותו אם זה אותו שרת.",
    )


def match(
    servers: Sequence[Mapping[str, Any]], devices: Sequence[Any], self_id: int | None = None
) -> list[dict[str, Any]]:
    """`ExchangeServerRow[]`: each server matched to an existing device by DNS name (device host
    or name, case-insensitive, trailing dot ignored), then by short name (the server's DNS short
    name or its name against each device host's / name's short name; never an IP literal's
    first octet). One match → `link`; none → `UNMATCHED_ACTION`; several → `skip` with
    `candidates` (never linked) and a `warning_l10n`; a single short-name match whose own DNS
    name is in another domain → `skip` with it as the candidate and a `warning_l10n` (never
    guessed). `self_id`: the organisation device, matched like any device (it may be one of its
    own servers: `self: true`; the confirm then links it without a `member_of` to itself). No
    name is resolved (a device known only by an IP address and another name is not found)."""
    full: dict[str, list[Any]] = {}
    short: dict[str, list[Any]] = {}
    for d in devices:
        for key in {_nk(d.host), _nk(d.name)}:
            if not key:
                continue
            full.setdefault(key, []).append(d)
            sk = _short_of(key)
            if sk:
                short.setdefault(sk, []).append(d)
    out = []
    for s in servers:
        dns = _nk(s.get("dns_name"))
        sname = _nk(s["name"])
        shown = _shown(s["name"])
        cands = _uniq(full.get(dns, [])) if dns else []
        by_short = not cands
        if by_short:
            keys = {k for k in (_short_of(dns) if dns else None, sname, _short_of(sname)) if k}
            cands = _uniq([d for k in sorted(keys) for d in short.get(k, [])])
        row = {k: s.get(k) for k in ("name", "dns_name", "version", "roles", "dag")}
        row.update(self=False, warning_l10n=None)
        other = _conflicts(cands[0], dns) if by_short and len(cands) == 1 and dns else None
        if len(cands) == 1 and other is None:
            is_self = self_id is not None and int(cands[0].id) == int(self_id)
            row.update(device_id=int(cands[0].id), action="link", candidates=[], self=is_self)
        elif not cands:
            row.update(device_id=None, action=UNMATCHED_ACTION, candidates=[])
        else:
            cl = [{"device_id": int(c.id), "name": c.name} for c in cands]
            warn = (
                _warn_conflict(shown, dns, cands[0], other)
                if other is not None
                else _warn_several(shown, cands)
            )
            row.update(device_id=None, action="skip", candidates=cl, warning_l10n=warn)
        out.append(row)
    return out


def _uniq(ds: Sequence[Any]) -> list[Any]:
    seen: dict[int, Any] = {}
    for d in ds:
        seen.setdefault(int(d.id), d)
    return [seen[k] for k in sorted(seen)]


async def all_devices(session: Any) -> list[Any]:
    return list(
        (await session.execute(text("SELECT id, name, host FROM devices ORDER BY id"))).all()
    )


# ------------------------------------------------------------------ the preview block
def _l10n(en: str, he: str) -> dict[str, str]:
    return {"en": en, "he": he}


def org_error_of(res: Any) -> dict[str, Any]:
    """`org_error` from a failed `org` result: the step and reason of the session's error
    (`<step>: …` texts of `infra/ldap`), sanitised (NL-3)."""
    from netmon.infra.collector.interface import clip_message

    if res is None:
        l10n = _l10n("The directory was not read", "הספרייה לא נקראה")
        return {"step": "connect", "reason": None, "message_l10n": l10n}
    msg = (getattr(res, "message", None) or "").strip()
    m = re.match(r"^(resolve|connect|tls|bind|read)\b", msg)
    step = m.group(1) if m else "read"
    reason = None
    from netmon.infra.exchange.conntest import LDAP_REASONS

    for r in LDAP_REASONS:
        if r in msg:
            reason = r
            break
    if res.status == "ok":  # read, but no organisation container
        step, reason = "read", "no_exchange_org"
    shown = clip_message(msg) or "No Exchange organisation was read"
    return {"step": step, "reason": reason, "message_l10n": _l10n(shown, shown)}


def preview_block(
    snapshot: Mapping[str, Any],
    results: Mapping[str, Any],
    devices: Sequence[Any],
    set_max: int,
    query_rows: int,
    support: Any = None,
    settings: Mapping[str, Any] | None = None,
    self_id: int | None = None,
) -> dict[str, Any]:
    """`ExchangePreview` (nothing stored). `self_id`: the organisation device (`match`)."""
    from netmon.infra.sets.plan import preview_counts
    from netmon.infra.storage.bind import counts_of

    def rows(qid: str) -> list[Mapping[str, Any]] | None:
        r = results.get(qid)
        return list(r.rows or []) if r is not None and r.status == "ok" else None

    org_res = results.get(ORG_QUERY)
    org = org_of_rows(rows(ORG_QUERY))
    servers = server_rows(rows(SERVERS_QUERY))
    out: dict[str, Any] = {
        "org": org,
        "org_error": None if org is not None else org_error_of(org_res),
        "servers": match(servers, devices, self_id),
        "dags": dag_rows(rows(DAGS_QUERY), servers),
        "databases": len(rows(DATABASES_QUERY) or []),
        "versions": versions_out(snapshot, versions_seen(servers), support),
    }
    sets = []
    for s in snapshot.get("instance_sets") or []:
        sets.append(preview_counts(s, rows(s["query"]) or [], max_setting=set_max,
                                   settings=settings))  # fmt: skip
    out["counts"] = counts_of(sets, results, set_max, query_rows)
    if org is None:
        why = out["org_error"]["message_l10n"]["en"]
        out["warnings"] = [f"The Exchange organisation could not be read: {why}"[:300]]
    return out


def versions_out(
    snapshot: Mapping[str, Any], seen: Sequence[Mapping[str, Any]], support: Any
) -> list[dict[str, Any]]:
    """`versions[]` with each version's `version_status` / `support` (the template's
    `supported_versions` and phases, today)."""
    from netmon.infra.bindings import version as ver
    from netmon.templates import schema2

    meta = snapshot.get("template") or {}
    phases = ver.phases_of(snapshot)
    out = []
    for v in seen:
        parsed = schema2.parse_version(v["version"]) if v.get("version") else None
        status = "unknown"
        sup = None
        if parsed is not None:
            today = support.today if support is not None else None
            status = ver.version_status(meta, parsed, today, phases)
            if support is not None:
                sup = ver.support(phases, parsed, support.today, support.notice_days)
        out.append({"version": v["version"], "servers": v["servers"], "version_status": status,
                    "support": sup})  # fmt: skip
    return out


async def preview_hook(
    session: Any, device: Any, snapshot: Mapping[str, Any]
) -> Callable[[Any, float, Mapping[str, Any]], Awaitable[dict[str, Any]]] | None:
    """The `exchange` block's builder for an `exchange_org` dry run (None for every other
    template: `exchange: null`). Everything it needs from the database is read now (the
    preview closes its transaction before the directory answers)."""
    if not applies(str(snapshot["template"]["id"])):
        return None
    from netmon.infra.bindings import version as ver
    from netmon.services import settings as settings_svc

    devices = await all_devices(session)  # the organisation device too (it may be a server)
    self_id = int(device.id)
    set_max = int(await settings_svc.get(session, "infra_set_max_instances"))
    query_rows = int(await settings_svc.get(session, "infra_query_max_rows"))
    rt = session.info.get("rt")
    support = await ver.support_ctx(session, rt.clock.now()) if rt is not None else None
    from netmon.infra.sql import store as sql_store  # the set-max settings reader (S5)

    settings = await sql_store.preview_settings(session, snapshot)

    async def block(runner: Any, deadline: float, results: Mapping[str, Any]) -> dict[str, Any]:
        return preview_block(
            snapshot, results, devices, set_max, query_rows, support, settings, self_id
        )

    return block


# ------------------------------------------------------------------ apply
async def bound_device(session: Any, guid: str | None, exclude: int | None = None) -> int | None:
    """The device of the `exchange_org` binding that holds this organisation GUID."""
    if not guid:
        return None
    row = (
        await session.execute(
            text(
                "SELECT b.device_id FROM infra_exchange_orgs o JOIN template_bindings b "
                "ON b.id = o.binding_id WHERE o.org_guid = :g AND (CAST(:x AS integer) IS NULL "
                "OR o.binding_id <> :x)"
            ),
            {"g": guid, "x": exclude},
        )
    ).first()
    return int(row.device_id) if row is not None else None


def org_bound_error(device_id: int) -> Exception:
    from netmon.api.errors import ApiError

    return ApiError(
        409,
        "exchange_org_bound",
        "This Exchange organisation is already bound on another device",
        [{"device_id": device_id}],
    )


async def check_org(session: Any, org: Mapping[str, str] | None) -> None:
    """`409 exchange_org_bound` when another binding holds the organisation's GUID."""
    if org is None:
        return
    other = await bound_device(session, org.get("guid"))
    if other is not None:
        raise org_bound_error(other)


async def after_bind(
    session: Any,
    b: Any,
    org: Mapping[str, str] | None,
    servers: Sequence[Mapping[str, Any]],
    seed_rows: Sequence[Mapping[str, Any]] | None = None,
) -> None:
    """The `infra_exchange_orgs` row in the bind's transaction (org, versions seen, the server
    order empty until members exist); with `seed_rows` (the apply's own `servers` read) the
    binding's `servers` set is seeded (`seed_servers`)."""
    import json

    if seed_rows:
        await seed_servers(session, b, seed_rows)

    await session.execute(
        text(
            "INSERT INTO infra_exchange_orgs (binding_id, org_name, org_guid, versions_seen) "
            "VALUES (:b, :n, CAST(:g AS uuid), CAST(:v AS jsonb)) ON CONFLICT DO NOTHING"
        ),
        {
            "b": b.id,
            "n": (org or {}).get("name"),
            "g": (org or {}).get("guid"),
            "v": json.dumps(versions_seen(servers)),
        },
    )


async def seed_servers(session: Any, b: Any, raw_rows: Sequence[Mapping[str, Any]]) -> int:
    """[infra-S6] QA8 DEFECT_BIND_MEMBERS: the `servers` rows the apply read, stored in the new
    binding's `servers` set in the bind's transaction, exactly as a collection stores them (the
    join's `derive_servers`, the set's classification, key, label and attributes) — so the
    members preview / confirm (`stored_servers`) work right after the bind, before the first
    collection. The set's `last_sync_at` stays NULL: the first collection still runs its full
    sync (these rows are then existing instances, their attributes refreshed). Returns the
    number of rows stored."""
    import json

    from netmon.infra.sets import attrs, plan

    spec = next(
        (s for s in (b.resolved or {}).get("instance_sets") or [] if s["id"] == SERVERS_QUERY),
        None,
    )
    if spec is None:
        return 0
    row = (
        await session.execute(
            text(
                "SELECT id, max_instances FROM infra_instance_sets "
                "WHERE binding_id = :b AND set_key = :k"
            ),
            {"b": int(b.id), "k": SERVERS_QUERY},
        )
    ).first()
    if row is None:
        return 0
    rows = [dict(r) for r in raw_rows]
    join.derive_servers(rows)
    _, kept = plan.classify(spec, rows)
    kept = [c for c in kept if c.match][: int(row.max_instances)]
    if not kept:
        return 0
    dumps = [
        json.dumps(attrs.attributes_of(spec, c.row), ensure_ascii=False, sort_keys=True)
        for c in kept
    ]
    await session.execute(
        text(
            "INSERT INTO infra_instances (set_id, key, label, attributes, present, first_seen, "
            "last_seen) SELECT :s, v.key, v.label, CAST(v.attrs AS jsonb), true, now(), now() "
            "FROM unnest(CAST(:keys AS text[]), CAST(:labels AS text[]), CAST(:attrs AS text[])) "
            "AS v(key, label, attrs) ON CONFLICT (set_id, key) DO NOTHING"
        ),
        {"s": int(row.id), "keys": [c.key for c in kept], "labels": [c.label for c in kept],
         "attrs": dumps},
    )  # fmt: skip
    return len(kept)


# ------------------------------------------------------------------ one read (apply, members)
async def read_queries(
    session: Any, device: Any, snapshot: Mapping[str, Any], query_ids: Sequence[str]
) -> dict[str, Any]:
    """Run these queries of the snapshot once on the organisation device with its effective
    credentials (the runner resolves them: NL-1, the `ldap` secret only to its own DCs); the
    session's transaction ends before the directory answers. `{query id: QueryResult}`."""
    import asyncio

    from netmon.api import bindings as api_bindings
    from netmon.infra.bindings import preview as pv

    ctx = await api_bindings._exec_ctx(session)  # noqa: SLF001 - the bind's own ExecCtx
    runner = await api_bindings._runner(session, device, ctx, dict(snapshot))  # noqa: SLF001
    await session.rollback()
    out: dict[str, Any] = {}
    deadline = asyncio.get_running_loop().time() + pv.PREVIEW_DEADLINE_S
    try:
        for q in snapshot.get("queries") or []:
            if q["id"] not in query_ids:
                continue
            rq = pv._resolved(q, None, 0)  # noqa: SLF001 - the preview's own resolution
            if rq is None:
                continue
            left = max(1.0, deadline - asyncio.get_running_loop().time())
            out[q["id"]] = await runner.run(rq, min(rq.timeout_s, left))
    finally:
        await runner.close()
    return out


def rows_of(results: Mapping[str, Any], qid: str) -> list[Mapping[str, Any]] | None:
    r = results.get(qid)
    return list(r.rows or []) if r is not None and r.status == "ok" else None


# ------------------------------------------------------------------ members confirm
def create_group_ids(items: Sequence[Any]) -> list[int]:
    """The explicit `group_id`s of the `create` items: the members confirm passes them to its
    binding lookup (`org_binding` / `farm_binding` → `share_binding`), which locks them in step
    1 with the parent device's group (the default), before the device and the binding."""
    return sorted({int(it.group_id) for it in items if it.action == "create" and it.group_id})


async def check_create_groups(session: Any, items: Sequence[Any], default_group: int) -> None:
    """The groups the `create` items go to: the item's `group_id`, else `default_group` (the
    organisation's / farm's device group; S6 and S7 members confirm), never any other group.
    FOR KEY SHARE (lock order step 1, `locks.share_groups`): the caller's binding lookup took
    them already, in its own step 1 (`create_group_ids`; the default is the parent device's
    group), so this re-reads them; a concurrent group delete cannot fail the device INSERT nor
    deadlock with it. A group that does not exist → `422 validation_error` at
    `["body", "items", i, "group_id"]`, nothing written."""
    from netmon.api.errors import validation_error
    from netmon.infra.inventory.locks import share_groups

    want = {
        i: int(it.group_id or default_group) for i, it in enumerate(items) if it.action == "create"
    }
    found = await share_groups(session, want.values())
    for i, g in want.items():
        if g not in found:
            raise validation_error(["body", "items", i, "group_id"], "group does not exist")


async def confirm(
    session: Any,
    rt: Any,
    b: Any,
    org_device: Any,
    current: Sequence[Mapping[str, Any]],
    items: Sequence[Any],
    lang: str,
) -> dict[str, int]:
    """Apply the admin's choices for the servers of the current read (`current`: `match()`
    rows). `link` needs one of the row's devices (its match or a candidate, or `device_id`);
    `create` a new device in `group_id` (default: the organisation device's group; never any
    other group). Each linked / created server: `infra_kind = server`, `member_of` → the
    organisation (source `ldap`), the asked templates bound with their defaults. The
    organisation device itself, when it is one of its servers (its own row or a candidate):
    linked with `exchange_server` (always: that binding is what makes it a member, `MEMBERS_SQL`)
    and the other asked templates — no `member_of` to itself, its `infra_kind` kept, nothing
    created; never another server's device. `422
    unknown_server` for a name not in the read, `422 validation_error` at `items[i].group_id`
    for a group that does not exist; nothing is written then."""
    from netmon.api.errors import ApiError, validation_error
    from netmon.infra.inventory.hosts import bind_defaults
    from netmon.infra.servers import hosts
    from netmon.models import Device
    from netmon.models.infra import TemplateBinding

    by_name = {str(s["name"]).lower(): s for s in current}
    for i, it in enumerate(items):
        if str(it.server).lower() not in by_name:
            raise ApiError(
                422,
                "unknown_server",
                "A server is not in the organisation's current read",
                [{"loc": ["body", "items", i, "server"], "msg": "not in the current read"}],
            )
    await check_create_groups(session, items, int(org_device.group_id))
    counts = {"linked": 0, "created": 0, "bound": 0, "skipped": 0}
    created: list[int] = []
    for i, it in enumerate(items):
        row = by_name[str(it.server).lower()]
        if it.action == "skip":
            counts["skipped"] += 1
            continue
        if it.action == "link":
            allowed = {int(c["device_id"]) for c in row.get("candidates") or []}
            if row.get("device_id") is not None:
                allowed.add(int(row["device_id"]))
            did = it.device_id if it.device_id is not None else row.get("device_id")
            if did is None or int(did) not in allowed:
                raise validation_error(
                    ["body", "items", i, "device_id"], "one of the server's matching devices"
                )
            dev = await session.get(Device, int(did))
            if dev is None:
                raise validation_error(["body", "items", i, "device_id"], "no such device")
            counts["linked"] += 1
        else:
            dev = Device(
                group_id=int(it.group_id or org_device.group_id),
                name=str(row["name"])[:255],
                host=str(row.get("dns_name") or row["name"])[:255],
                infra_kind="server",
                enabled=True,
            )
            session.add(dev)
            await session.flush()
            created.append(int(dev.id))
            counts["created"] += 1
        it_bind = list(it.bind or [])
        if int(dev.id) == int(org_device.id):
            # a self link: a member through its `exchange_server` binding (`MEMBERS_SQL`), never a
            # `member_of` to itself — so that binding is always made, asked or not
            if SERVER_TEMPLATE not in it_bind:
                it_bind.insert(0, SERVER_TEMPLATE)
        else:
            dev.infra_kind = "server"
            await session.execute(
                text(
                    "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                    "binding_id) VALUES (:s, 'member_of', :o, 'ldap', :b) ON CONFLICT DO NOTHING"
                ),
                {"s": int(dev.id), "o": int(org_device.id), "b": int(b.id)},
            )
        for tid in it_bind:
            if await bind_defaults(session, dev, tid, lang) is not None:
                continue
            await session.flush()
            nb = (
                (
                    await session.execute(
                        select_binding(TemplateBinding, int(dev.id), tid)  # one row
                    )
                )
                .scalars()
                .first()
            )
            if nb is not None:
                await hosts.binding_created(session, nb)
                counts["bound"] += 1
    if created:
        import json

        await session.execute(
            text(
                "UPDATE infra_exchange_orgs SET created_members = created_members || "
                "CAST(:c AS jsonb) WHERE binding_id = :b"
            ),
            {"c": json.dumps(created), "b": int(b.id)},
        )
    return counts


def select_binding(model: Any, device_id: int, template_id: str) -> Any:
    from sqlalchemy import select

    return select(model).where(model.device_id == device_id, model.template_id == template_id)


async def stored_servers(session: Any, binding_id: int) -> list[dict[str, Any]]:
    """The organisation's servers from its stored `servers` set (the last collection; no
    remote call): `{name, dns_name, version, roles, dag, guid}` by name."""
    rows = (
        await session.execute(
            text(
                "SELECT i.key, i.label, i.attributes FROM infra_instance_sets s "
                "JOIN infra_instances i ON i.set_id = s.id WHERE s.binding_id = :b "
                "AND s.set_key = :k AND i.present ORDER BY i.label"
            ),
            {"b": binding_id, "k": SERVERS_QUERY},
        )
    ).all()
    out = []
    for r in rows:
        a = {str(k): v for k, v in (r.attributes or {}).items()}
        out.append({"name": r.label, "objectGUID": r.key, **a})
    return server_rows(out)


async def current_preview(
    session: Any, binding_id: int, org_device_id: int
) -> list[dict[str, Any]]:
    """`ExchangeServerRow[]` of the stored servers matched to today's devices (the "current
    preview" the members confirm is checked against)."""
    devices = await all_devices(session)  # the organisation device too (it may be a server)
    return match(await stored_servers(session, binding_id), devices, org_device_id)


# ------------------------------------------------------------------ later changes (notices)
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
NOTICE_NAME_MAX = 128


def _shown(name: Any) -> str:
    """A server name as shown in an event / notice: control characters dropped, clipped."""
    return _CTRL_RE.sub("", str(name)).strip()[:NOTICE_NAME_MAX]


def _keys(*names: Any) -> set[str]:
    """Lower-case full and short names (before the first dot) of a server / device."""
    out: set[str] = set()
    for n in names:
        s = _nk(n)
        if s:
            out.add(s)
            sk = _short_of(s)  # never an IP literal's first octet
            if sk:
                out.add(sk)
    return out


def notice_text(server: str, change: str, org: str) -> dict[str, str]:
    """The `infra_sync` event text of one member change (en + he). Names the server only."""
    from netmon.infra import event_texts  # the templates of every `infra_sync` text

    key = "exchange_new" if change == "new" else "exchange_removed"
    return event_texts.render("infra_sync", key, server=server, org=org)


def plan_notices(
    servers: Sequence[Mapping[str, Any]],
    members: Sequence[Any],
    old: Sequence[Any],
    org: Any = None,
) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """(the open notices, the changes to announce now) from the servers of one collection,
    the organisation's member devices (`name`, `host`) and the stored `member_notices`.

    - a server that matches no member (full or short name / DNS name, case-insensitive) →
      `new`; a member that matches no server → `removed` (the member device's name);
    - a server that is the organisation device itself (`org`: `name`, `host`; never its own
      member) is never `new`;
    - a notice already open is kept as it is (announced once: no new event, same `at`);
    - a notice whose condition ended (the server became a member, the member is back) leaves
      the list (its event stays in the event log).
    The returned notices have no `at` yet for the new changes (the caller stamps them)."""
    srv = [(s, _keys(s.get("name"), s.get("dns_name"))) for s in servers]
    mem = [(m, _keys(m.name, m.host)) for m in members]
    own = _keys(org.name, org.host) if org is not None else set()
    current: dict[tuple[str, str], str] = {}
    for s, k in srv:
        if not k & own and not any(k & mk for _m, mk in mem):
            name = _shown(s["name"])
            current.setdefault((name.lower(), "new"), name)
    for m, mk in mem:
        if not any(mk & k for _s, k in srv):
            name = _shown(m.name)
            current.setdefault((name.lower(), "removed"), name)
    kept: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for n in old or []:
        if not isinstance(n, Mapping) or not n.get("server"):
            continue
        key = (str(n["server"]).lower(), str(n.get("change")))
        if key in current and key not in seen:
            kept.append(dict(n))
            seen.add(key)
    added = [(current[k], k[1]) for k in current if k not in seen]
    return kept, added


async def after_collection(
    session: Any, rt: Any, binding_id: int, org_dev: Any, rows: Sequence[Mapping[str, Any]]
) -> list[Any]:
    """The `servers` rows of one `exchange_org` collection (in the writer's transaction) against
    the organisation's members (`member_of`, source `ldap`): one `infra_sync` event per new /
    removed server, announced once each (`member_notices`). Nothing is created, deleted or
    paused: a removed server's device and `member_of` row are kept (the admin decides through
    the members confirm). Only once the organisation has members (before the first confirm
    every server is "new": the members preview shows them). Returns the events (published by
    the writer after its commit)."""
    import json

    from netmon.services import events as events_svc
    from netmon.services.serialize import iso

    servers = server_rows(rows)
    if not servers:  # nothing read: never "every member removed"
        return []
    row = (
        await session.execute(
            text("SELECT member_notices FROM infra_exchange_orgs WHERE binding_id = :b FOR UPDATE"),
            {"b": binding_id},
        )
    ).first()
    if row is None:
        return []
    members = (
        await session.execute(
            text(
                f"SELECT d.id, d.name, d.host FROM {MEMBERS_SQL} m "
                "JOIN devices d ON d.id = m.member_id WHERE m.org_id = :o ORDER BY d.name, d.id"
            ),
            {"o": int(org_dev.id)},
        )
    ).all()
    if not members:
        return []
    old = list(row.member_notices or [])
    kept, added = plan_notices(servers, members, old, org_dev)
    if not added and kept == old:
        return []
    at = iso(rt.clock.now())
    notices = kept + [{"server": name, "change": change, "at": at} for name, change in added]
    await session.execute(
        text(
            "UPDATE infra_exchange_orgs SET member_notices = CAST(:n AS jsonb) "
            "WHERE binding_id = :b"
        ),
        {"b": binding_id, "n": json.dumps(notices)},
    )
    org = _shown(org_dev.name)
    evs = []
    for name, change in added:
        evs.append(
            await events_svc.add_event(
                session,
                "infra_sync",
                notice_text(name, change, org)["en"],
                device_id=int(org_dev.id),
                device_name=org_dev.name,
                group_id=org_dev.group_id,
            )
        )
    return evs
