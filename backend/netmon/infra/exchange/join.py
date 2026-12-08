"""[infra-S6] S6-04 the organisation join (architecture § IT.11.8 "Mounted-on join (code,
`infra/exchange/join.py`, nothing read twice)"; data-model § [infra-S6] Sets).

The `exchange_org` sets hold names, not LDAP DNs or codes: before the writer syncs a batch, the
rows of an `exchange_org` binding's queries gain the **derived row fields** of `DERIVED` (the
loader accepts them on that shipped template's queries only, `schema2.derived_row_fields`):

- `servers`: `dns_name` (from `networkAddress` `ncacn_ip_tcp:<fqdn>`), `version` (from
  `serialNumber` `Version 15.2 (Build 32562.17)`, the build's leading `3` subtracted —
  **unverified**), `roles` (the `msExchCurrentServerRoles` bits, `,`-joined), `dag` (the DAG's
  name from `msExchMDBAvailabilityGroupLink`);
- `dags`: `servers` (member count, from this pass's `servers` rows or the stored set) and
  `ipv4` (`,`-joined);
- `db_copies`: `database` (the parent database), `server` (from `msExchHostServerLink`),
  `activation_preference`;
- `databases`: `owning`, `dag`, `copies`, `preferred_server` (the copy with preference 1; a
  database without copies: its owning server), `mounted_on`, `on_preferred` and, while option
  B ran, `mounted`, `size_mb`, `last_full_backup_at`. `mounted_on` comes from option B's
  `MountedOnServer` (this pass's `database_status` rows, else the stored `database_status` set)
  when known — it wins — else from the **stored** `mounted_databases` rows of the
  `exchange_server` bindings (one statement; the database read on that server's own binding,
  never again). Either way it is the **Exchange server's** short name in lower case — option
  A names the binding's device by the organisation's `servers` row it is (DNS name, else short
  name; `server_of`), never the device's own name — so the tracked value does not flip when
  option B stops or resumes. `on_preferred = mounted_on == preferred_server` (short names,
  case-insensitive; null when either is unknown). `mounted_on` is a `track` attribute: a new
  value is stored only once a second collection confirms it, so `on_preferred` is kept only
  when this pass's `mounted_on` is the one the row will carry after this pass — already
  stored, or confirmed now by the writer's attribute tracker — else null until then: the two
  always agree, never "not on preferred" without its mounting server (`settle_preferred`, one
  statement reading the stored `databases` rows);
- `component_state` (option B): `state_key` = `<server>/<Component>` (the set's key);
- `certificates` (option B): `cert_key` = `<server>/<Thumbprint>` (one certificate is often
  installed on every server).

Statements per batch with an `exchange_org` result: one to find those bindings, then at most
one per stored set read (copies, servers, database_status, the mounted rows, the stored
databases) — never per row."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

TEMPLATE = "exchange_org"
SOURCES = ("ldap", "psrp")
DERIVED: dict[str, tuple[str, ...]] = {
    "servers": ("dns_name", "version", "roles", "dag"),
    "dags": ("servers", "ipv4"),
    "db_copies": ("database", "server", "activation_preference"),
    "databases": (
        "owning",
        "dag",
        "copies",
        "preferred_server",
        "mounted_on",
        "on_preferred",
        "mounted",
        "size_mb",
        "last_full_backup_at",
    ),  # fmt: skip
    "component_state": ("state_key",),
    "certificates": ("cert_key",),
}
DAG_CONTAINER = "cn=database availability groups,"
_SERIAL_RE = re.compile(r"Version\s+(\d+)\.(\d+)\s*\(Build\s+(\d+)\.(\d+)\)", re.IGNORECASE)
_SIZE_RE = re.compile(r"\(([\d,]+)\s*bytes\)", re.IGNORECASE)
# msExchCurrentServerRoles bits (Exchange 2013+; **unverified** per version)
ROLE_BITS = ((2, "Mailbox"), (4, "ClientAccess"), (16, "UnifiedMessaging"),
             (32, "HubTransport"), (64, "EdgeTransport"))  # fmt: skip


# ------------------------------------------------------------------ pure
def values(v: Any) -> list[Any]:
    """A multi-valued LDAP cell: a JSON list text (the `ldap_read` row form), a list or one
    value."""
    if isinstance(v, list):
        return v
    if isinstance(v, str) and v.startswith("["):
        try:
            parsed = json.loads(v)
        except ValueError:
            return [v]
        return parsed if isinstance(parsed, list) else [v]
    return [] if v is None or v == "" else [v]


def cn_of(dn: Any) -> str | None:
    """The first RDN's value of a DN (`CN=QA-EXSE-01,CN=Servers,…` → `QA-EXSE-01`); a plain
    name or FQDN gives its short name."""
    vals = values(dn)
    if not vals or not isinstance(vals[0], str):
        return None
    first = re.split(r"(?<!\\),", vals[0], maxsplit=1)[0]
    if "=" not in first:  # not a DN: a server name or FQDN (MountedOnServer) → its short name
        return first.strip().rstrip(".").split(".", 1)[0] or None
    return first.split("=", 1)[1].replace("\\,", ",").strip() or None


def parent_cn(dn: Any) -> str | None:
    """The second RDN's value (a copy's parent database)."""
    vals = values(dn)
    if not vals or not isinstance(vals[0], str):
        return None
    parts = re.split(r"(?<!\\),", vals[0])
    return cn_of(parts[1]) if len(parts) > 1 else None


def short(name: Any) -> str | None:
    if not isinstance(name, str) or not name.strip():
        return None
    return name.strip().rstrip(".").split(".", 1)[0].lower() or None


def dns_of(network_address: Any) -> str | None:
    for v in values(network_address):
        if isinstance(v, str) and v.lower().startswith("ncacn_ip_tcp:"):
            return v.split(":", 1)[1].strip().rstrip(".").lower() or None
    return None


def version_of_serial(serial: Any) -> str | None:
    vals = values(serial)
    m = _SERIAL_RE.search(str(vals[0])) if vals else None
    if not m:
        return None
    major, minor, build, rev = (int(x) for x in m.groups())
    if build >= 30000:  # the leading 3 (unverified)
        build -= 30000
    return f"{major}.{minor}.{build}.{rev}"


def roles_of(v: Any) -> str | None:
    vals = values(v)
    try:
        bits = int(vals[0]) if vals else None
    except (TypeError, ValueError):
        return None
    if bits is None:
        return None
    return ",".join(name for bit, name in ROLE_BITS if bits & bit)


def size_mb(v: Any) -> int | None:
    """`ByteQuantifiedSize` text (`1.2 GB (1,288,490,188 bytes)`) or a number of bytes → MB."""
    if isinstance(v, int | float) and not isinstance(v, bool):
        return int(v) // 1_048_576
    m = _SIZE_RE.search(str(v or ""))
    return int(m.group(1).replace(",", "")) // 1_048_576 if m else None


def _truth(v: Any) -> int | None:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, str) and v.lower() in ("true", "false"):
        return int(v.lower() == "true")
    return None


def derive_servers(rows: Iterable[dict[str, Any]]) -> None:
    for r in rows:
        r["dns_name"] = dns_of(r.get("networkAddress"))
        r["version"] = version_of_serial(r.get("serialNumber"))
        r["roles"] = roles_of(r.get("msExchCurrentServerRoles"))
        r["dag"] = cn_of(r.get("msExchMDBAvailabilityGroupLink"))


def derive_dags(rows: Iterable[dict[str, Any]], server_dags: Sequence[Any]) -> None:
    counts: dict[str, int] = {}
    for d in server_dags:
        if isinstance(d, str) and d:
            counts[d.lower()] = counts.get(d.lower(), 0) + 1
    for r in rows:
        r["servers"] = counts.get(str(r.get("name") or "").lower(), 0)
        ips = [str(x) for x in values(r.get("msExchMDBAvailabilityGroupIPv4Addresses"))]
        r["ipv4"] = ",".join(ips) or None


def derive_copies(rows: Iterable[dict[str, Any]]) -> None:
    for r in rows:
        r["database"] = parent_cn(r.get("dn"))
        r["server"] = cn_of(r.get("msExchHostServerLink")) or r.get("name")
        try:
            r["activation_preference"] = int(values(r.get("msExchActivationPreference"))[0])
        except (IndexError, TypeError, ValueError):
            r["activation_preference"] = None


def derive_databases(
    rows: Iterable[dict[str, Any]],
    copies: Sequence[Mapping[str, Any]],
    status: Mapping[str, Mapping[str, Any]],
    mounted: Mapping[str, str],
) -> None:
    """`copies`: rows with `database`, `server`, `activation_preference`; `status`: option B's
    `Get-MailboxDatabase -Status` rows by lower-case name; `mounted`: lower-case database →
    the server it is mounted on, from the `exchange_server` bindings."""
    by_db: dict[str, list[Mapping[str, Any]]] = {}
    for c in copies:
        if c.get("database"):
            by_db.setdefault(str(c["database"]).lower(), []).append(c)
    for r in rows:
        name = str(r.get("name") or "")
        key = name.lower()
        r["owning"] = cn_of(r.get("msExchOwningServer"))
        master = values(r.get("msExchMasterServerOrAvailabilityGroup"))
        is_dag = bool(master) and DAG_CONTAINER in str(master[0]).lower()
        r["dag"] = cn_of(master) if is_dag else None
        mine = sorted(by_db.get(key, []), key=lambda c: c.get("activation_preference") or 99)
        r["copies"] = len(mine)
        pref = next((c["server"] for c in mine if c.get("activation_preference") == 1), None)
        r["preferred_server"] = pref if pref is not None or mine else r["owning"]
        st = status.get(key)
        on = short(cn_of(st.get("MountedOnServer"))) if st else None
        r["mounted_on"] = on if on else mounted.get(key)
        a, b = short(r["mounted_on"]), short(r["preferred_server"])
        r["on_preferred"] = None if a is None or b is None else int(a == b)
        r["mounted"] = _truth(st.get("Mounted")) if st else None
        r["size_mb"] = size_mb(st.get("DatabaseSize")) if st else None
        r["last_full_backup_at"] = (st.get("LastFullBackup") or None) if st else None


def settle_preferred(
    rows: Iterable[dict[str, Any]],
    stored: Mapping[str, Mapping[str, Any]],
    tracker: Any = None,
) -> None:
    """`on_preferred` only for the `mounted_on` the row carries after this pass (`stored`:
    lower-case database name → its stored attributes with `_set` / `_key`; `tracker`: the
    writer's `AttrTracker`). A stored row whose `mounted_on` differs from this pass's keeps the
    stored one until a second collection confirms the change (`track`): unless this pass is
    that confirmation (the tracker's pending value is this one), `on_preferred` is null, so the
    two stored attributes never disagree. A new database (not stored yet) is inserted whole."""
    pending = getattr(tracker, "pending", None) or {}
    for r in rows:
        st = stored.get(str(r.get("name") or "").lower())
        if st is None or _same(st.get("mounted_on"), r.get("mounted_on")):
            continue
        tk = (st.get("_set"), st.get("_key"), "mounted_on")
        new = r.get("mounted_on")
        if new is not None and tk in pending and _same(pending[tk], new):
            continue  # confirmed now: both are written by this pass
        r["on_preferred"] = None


def _same(a: Any, b: Any) -> bool:
    return (None if a is None else str(a)) == (None if b is None else str(b))


def derive_component_state(rows: Iterable[dict[str, Any]]) -> None:
    for r in rows:
        r["state_key"] = f"{r.get('server') or ''}/{r.get('Component') or ''}"


def derive_certificates(rows: Iterable[dict[str, Any]]) -> None:
    for r in rows:
        r["cert_key"] = f"{r.get('server') or ''}/{r.get('Thumbprint') or ''}"


# ------------------------------------------------------------------ the writer step
async def _stored(session: Any, binding_id: int, set_key: str) -> list[dict[str, Any]]:
    from sqlalchemy import text

    res = await session.execute(
        text(
            "SELECT s.id AS set_id, i.key, i.label, i.attributes FROM infra_instance_sets s "
            "JOIN infra_instances i ON i.set_id = s.id "
            "WHERE s.binding_id = :b AND s.set_key = :k AND i.present ORDER BY i.id"
        ),
        {"b": binding_id, "k": set_key},
    )
    return [
        {**dict(r.attributes or {}), "_label": r.label, "_key": r.key, "_set": int(r.set_id)}
        for r in res
    ]


def server_of(name: Any, host: Any, servers: Sequence[Mapping[str, Any]]) -> str | None:
    """The Exchange server (the organisation's `servers` row: `name` / `_label`, `dns_name`) a
    member device is: its host equal to the server's DNS name, else its host's or its name's
    short name equal to the server's — the server's short name, lower case (option B's
    `MountedOnServer` normalisation), never the device's own name; None when no server is it."""
    rows = [(short(r.get("name") or r.get("_label")), str(r.get("dns_name") or "").lower())
            for r in servers]  # fmt: skip
    h = str(host or "").strip().rstrip(".").lower()
    for sname, dns in rows:
        if h and dns and h == dns:
            return sname
    for key in (short(host), short(name)):
        if key is not None and key in {sname for sname, _ in rows}:
            return key
    return None


async def _mounted(
    session: Any, databases: Sequence[str], servers: Sequence[Mapping[str, Any]]
) -> dict[str, str]:
    """Lower-case database → the Exchange server it is mounted on (stored `mounted_databases`
    rows of the `exchange_server` bindings: `DatabaseMounted = 1` of Active Manager, or — the
    2016 fallback — an `MSExchangeIS Store` instance, which exists only for a mounted database;
    one statement). The binding's device is named by the organisation's `servers` row it is
    (`server_of`): a member linked under another device name still names its server."""
    from sqlalchemy import text

    if not databases:
        return {}
    res = await session.execute(
        text(
            "SELECT lower(i.label) AS db, d.name, d.host FROM infra_instances i "
            "JOIN infra_instance_sets s ON s.id = i.set_id "
            "JOIN template_bindings b ON b.id = s.binding_id "
            "JOIN devices d ON d.id = b.device_id "
            "WHERE b.template_id = 'exchange_server' AND s.set_key = 'mounted_databases' "
            "AND i.present AND (i.attributes->>'DatabaseMounted' IN ('1', '1.0') "
            "OR (i.attributes->>'DatabaseMounted' IS NULL "
            "AND i.attributes->>'ActiveMailboxes' IS NOT NULL)) "
            "AND lower(i.label) = ANY(:dbs) ORDER BY i.id"
        ),
        {"dbs": sorted({d.lower() for d in databases})},
    )
    out: dict[str, str] = {}
    for r in res:
        server = server_of(r.name, r.host, servers)
        if server is not None:
            out.setdefault(str(r.db), server)
    return out


async def enrich(session: Any, batch: Sequence[Any], tracker: Any = None) -> int:
    """Add the derived fields to the rows of every `exchange_org` binding's results in `batch`
    (in place, before the set sync and the evaluation; `tracker`: the writer's attribute
    tracker, read only). Returns the number of bindings."""
    from sqlalchemy import text

    items = [it for it in batch if it.result.source in SOURCES]
    bids = sorted({q.binding_id for it in items for q in it.result.results or [] if q.rows})
    if not bids:
        return 0
    orgs = {
        int(r.id)
        for r in await session.execute(
            text("SELECT id FROM template_bindings WHERE id = ANY(:b) AND template_id = :t"),
            {"b": bids, "t": TEMPLATE},
        )
    }
    if not orgs:
        return 0
    for bid in sorted(orgs):
        by_q: dict[str, list[dict[str, Any]]] = {}
        for it in items:
            for q in it.result.results or []:
                if q.binding_id == bid and q.status == "ok":
                    by_q.setdefault(q.query_id, []).extend(q.rows)
        if "servers" in by_q:
            derive_servers(by_q["servers"])
        if "db_copies" in by_q:
            derive_copies(by_q["db_copies"])
        if "component_state" in by_q:
            derive_component_state(by_q["component_state"])
        if "certificates" in by_q:
            derive_certificates(by_q["certificates"])
        if "dags" in by_q:
            if "servers" in by_q:
                dags = [r.get("dag") for r in by_q["servers"]]
            else:
                dags = [r.get("dag") for r in await _stored(session, bid, "servers")]
            derive_dags(by_q["dags"], dags)
        if "databases" in by_q:
            copies = by_q.get("db_copies")
            if copies is None:
                copies = await _stored(session, bid, "copies")
            st_rows = by_q.get("database_status")
            if st_rows is None:
                st_rows = await _stored(session, bid, "database_status")
            status = {str(r.get("Name") or r.get("_label") or "").lower(): r for r in st_rows}
            names = [str(r.get("name")) for r in by_q["databases"] if r.get("name")]
            known = {n.lower() for n in names if cn_of((status.get(n.lower()) or {}).get(
                "MountedOnServer"))}  # fmt: skip
            want = [n for n in names if n.lower() not in known]
            servers = by_q.get("servers")
            if servers is None and want:
                servers = await _stored(session, bid, "servers")
            mounted = await _mounted(session, want, servers or [])
            derive_databases(by_q["databases"], copies, status, mounted)
            stored = await _stored(session, bid, "databases")
            settle_preferred(
                by_q["databases"], {str(r.get("_label") or "").lower(): r for r in stored}, tracker
            )
    return len(orgs)
