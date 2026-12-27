"""[infra-S7] S7-07 the farm device and its members (architecture § IT.12.3, IT.12.7, IT.12.10;
api.md § [infra-S7] `SharePointPreview`, bind `sharepoint` body, members endpoints).

- **Farm identity** (`seed_identity`): the seed server's stored `sharepoint_server` `setup` row
  (set `setup`, attributes `version`, `server_role`, `farm_id`, `farm_id_note`, `build_month`;
  agreed with B12), else **one live** `registry.sharepoint_setup` read through the **seed's own**
  `winrm` credential (NL-1: `resolve_device`, nothing typed; NL-2: the seed's host, egress-checked
  by the session). `16.0` key missing (`not_present`) and no stored row → `422
  seed_not_sharepoint_server`. A null `farm_id` (unreadable) is allowed: membership by hand only.
- **Preview** (`preview_hook`): the `sharepoint` block — seed, farm id and note, the servers
  (candidates = devices whose stored `setup` row has the seed's `farm_id`, proposed `link`;
  plus `add_by_name` (≤ 50 DNS names) matched to devices by DNS / short name, ambiguous → `skip`
  with candidates, none → `skip` unless the admin chooses `create`), the version of the lowest
  build, the linked SQL instances with their content-database count (RE2 `content_db_pattern`
  over the stored S5 `databases` rows; authoritative), the web applications with `checks` (every
  request per pass) and
  `member_checks` (the member part, what `infra_each_member_requests_max` limits). A dry run sends
  no web-application request unless `"probe": true` (`preview_runner`). Nothing is stored.
- **Apply** (`before_bind` / `after_bind`): one `sharepoint_farm` binding per `farm_id` (`409
  sharepoint_farm_bound` naming the device; the partial unique index catches a race); the
  `infra_sharepoint_farms` row in the bind's transaction.
- **Members** (`members_preview`, `confirm`): from the **stored** rows only (no remote call);
  `link` / `create` (+ `windows_server` / `sharepoint_server` with defaults; an existing binding
  is skipped silently, never `409` — lead's decision 3), `member_of` source `winrm` with the farm
  binding, `created_members`; a created device goes to the item's `group_id`, else the farm's
  (decision 2). `422 unknown_server` for a server not in the current preview."""

from __future__ import annotations

import ipaddress
import json
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from sqlalchemy import text

TEMPLATE = "sharepoint_farm"
SERVER_TEMPLATE = "sharepoint_server"
WINDOWS_TEMPLATE = "windows_server"
SQL_TEMPLATE = "mssql_instance"
SETUP_SET = "setup"
SETUP_QUERY = "sp_setup"
SETUP_REF = "registry.sharepoint_setup"
DATABASES_SET = "databases"
WEB_APP_QUERIES = ("web_app", "web_app_members", "web_app_cert")
ADD_BY_NAME_MAX = 50
MAX_MEMBERS = 100
SEED_READ_TIMEOUT_S = 30.0
_DNS_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
# IT.12.5 build families (verified 2026-12-04): (lowest build, product)
PRODUCTS = (((16, 0, 14000), "se"), ((16, 0, 10000), "2019"), ((16, 0, 4000), "2016"))


def applies(template_id: str) -> bool:
    return template_id == TEMPLATE


def _l10n(en: str, he: str) -> dict[str, str]:
    return {"en": en, "he": he}


# ------------------------------------------------------------------ pure
def norm_guid(v: Any) -> str | None:
    try:
        return str(uuid.UUID(str(v).strip().strip("{}"))) if v not in (None, "") else None
    except ValueError:
        return None


def check_names(names: Sequence[Any] | None) -> list[str]:
    """`add_by_name`: DNS names (RFC 1123, ≤ 253, no IP literal), lower-cased, duplicates
    once; `422` at `["body","sharepoint","add_by_name",i]` otherwise; ≤ 50."""
    from netmon.api.errors import validation_error

    out: list[str] = []
    loc = ["body", "sharepoint", "add_by_name"]
    if names is None:
        return out
    if len(names) > ADD_BY_NAME_MAX:
        raise validation_error(loc, f"at most {ADD_BY_NAME_MAX} names")
    for i, raw in enumerate(names):
        n = str(raw).strip().rstrip(".").lower() if isinstance(raw, str) else ""
        ok = 0 < len(n) <= 253 and all(_DNS_LABEL.match(p) for p in n.split("."))
        try:
            ipaddress.ip_address(n)
            ok = False
        except ValueError:
            pass
        if not ok:
            raise validation_error([*loc, i], "must be a DNS host name")
        if n not in out:
            out.append(n)
    return out


def product_of(build: str | None) -> str | None:
    from netmon.templates import schema2

    v = schema2.parse_version(build) if build else None
    if v is None:
        return None
    for low, name in PRODUCTS:
        if tuple(v[:3]) >= low:
            return name
    return None


def lowest_build(builds: Sequence[Any]) -> str | None:
    from netmon.templates import schema2

    parsed = [(schema2.parse_version(b), str(b)) for b in builds if b]
    parsed = [p for p in parsed if p[0] is not None]
    return min(parsed)[1] if parsed else None


def builds_seen(builds: Sequence[Any]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for b in builds:
        if b:
            counts[str(b)] = counts.get(str(b), 0) + 1
    return [{"build": b, "servers": n} for b, n in sorted(counts.items())]


def match_names(names: Sequence[str], devices: Sequence[Any]) -> list[dict[str, Any]]:
    """Typed DNS names → `link` (one device by host / name, then short name), `skip` with
    candidates (ambiguous; never linked), `skip` (none: `UNMATCHED_ACTION`, created only when the
    admin chooses `create`). The S6 rules."""
    from netmon.infra.exchange import org as xorg

    rows = xorg.match([{"name": n, "dns_name": n} for n in names], devices)
    return [{**r, "name": n} for r, n in zip(rows, names, strict=True)]


def web_app_checks(params: Mapping[str, Any], members: int) -> list[dict[str, Any]]:
    """`web_apps[]` of the preview: `checks` = every request of the application per pass (farm
    address + one per member + the certificate), `member_checks` = the member part (lead's
    decisions; the runtime cap limits only that part)."""
    out = []
    for it in params.get("web_apps") or []:
        if not isinstance(it, Mapping):
            continue
        member = members if it.get("via_members", True) else 0
        farm = 1 if it.get("via_farm", True) else 0
        cert = 1 if it.get("cert", True) and (it.get("scheme") or "https") == "https" else 0
        out.append({"id": str(it.get("id")), "host": str(it.get("host") or ""),
                    "checks": farm + member + cert, "member_checks": member})  # fmt: skip
    return out


def content_db_count(names: Sequence[str], pattern: str | None) -> int:
    from netmon.util.saferegex import compile_safe

    rx = compile_safe(pattern or "", ignorecase=False)
    if rx is None:
        return 0 if pattern else len(names)
    return sum(1 for n in names if rx.search(str(n)))


# ------------------------------------------------------------------ database reads
async def setup_rows(
    session: Any, *, farm_id: str | None = None, device_ids: Sequence[int] | None = None
) -> list[Any]:
    """Stored `setup` rows of `sharepoint_server` bindings: `(device_id, name, host, version,
    server_role, farm_id, farm_id_note)`, filtered by farm id or devices. One statement."""
    where, params = "", {"t": SERVER_TEMPLATE, "k": SETUP_SET}
    if farm_id is not None:
        where += " AND lower(i.attributes->>'farm_id') = :f"
        params["f"] = farm_id
    if device_ids is not None:
        where += " AND b.device_id = ANY(:d)"
        params["d"] = list(device_ids)
    rows = await session.execute(
        text(
            "SELECT b.device_id, d.name, d.host, i.label, i.attributes FROM template_bindings b "
            "JOIN devices d ON d.id = b.device_id "
            "JOIN infra_instance_sets s ON s.binding_id = b.id AND s.set_key = :k "
            "JOIN infra_instances i ON i.set_id = s.id AND i.present "
            f"WHERE b.template_id = :t{where} ORDER BY lower(d.name), d.id"  # noqa: S608
        ),
        params,
    )
    out = []
    for r in rows:
        a = dict(r.attributes or {})
        out.append(
            {
                "device_id": int(r.device_id), "name": r.name, "host": r.host,
                "version": a.get("version") or r.label or None,
                "server_role": a.get("server_role"), "farm_id": norm_guid(a.get("farm_id")),
                "farm_id_note": a.get("farm_id_note"), "build_month": a.get("build_month"),
            }
        )  # fmt: skip
    return out


async def all_devices(session: Any) -> list[Any]:
    return list(
        (await session.execute(text("SELECT id, name, host FROM devices ORDER BY id"))).all()
    )


async def bound_device(session: Any, farm_id: str | None, exclude: int | None = None) -> int | None:
    if not farm_id:
        return None
    row = (
        await session.execute(
            text(
                "SELECT b.device_id FROM infra_sharepoint_farms f JOIN template_bindings b "
                "ON b.id = f.binding_id WHERE f.farm_id = CAST(:f AS uuid) AND "
                "(CAST(:x AS integer) IS NULL OR f.binding_id <> :x)"
            ),
            {"f": farm_id, "x": exclude},
        )
    ).first()
    return int(row.device_id) if row is not None else None


def farm_bound_error(device_id: int) -> Exception:
    from netmon.api.errors import ApiError

    return ApiError(
        409,
        "sharepoint_farm_bound",
        "This SharePoint farm is already bound on another device",
        [{"device_id": device_id}],
    )


def seed_not_server_error() -> Exception:
    from netmon.api.errors import ApiError

    return ApiError(
        422,
        "seed_not_sharepoint_server",
        "The seed server is not a SharePoint 2016 / 2019 / Subscription Edition server",
        [{"loc": ["body", "sharepoint", "seed_device_id"], "msg": "not a SharePoint server"}],
    )


# ------------------------------------------------------------------ seed identity
async def live_setup_read(session: Any, seed: Any) -> Any:
    """One `registry.sharepoint_setup` read on the seed through its **own** `winrm` credential
    (the preview runner: `resolve_device`, back-off respected). The session's transaction ends
    before the server answers. Returns the `QueryResult`."""
    from netmon.api import bindings as api_bindings
    from netmon.infra import credentials as cr
    from netmon.infra.bindings import preview as pv
    from netmon.infra.collector.interface import ResolvedQuery

    rt = session.info.get("rt")
    ctx = await api_bindings._exec_ctx(session)  # noqa: SLF001 - the bind's own ExecCtx
    handles, blocked = await cr.runner_credentials(session, seed, ["winrm"])
    runner = pv.Runner(
        api_bindings._device_ref(seed),  # noqa: SLF001
        ctx,
        credentials=handles,
        open_credential=cr.opener(rt) if rt is not None else None,
        blocked=blocked,
    )
    await session.rollback()
    rq = ResolvedQuery(0, SETUP_QUERY, "wmi_method_read", {"ref": SETUP_REF, "args": {}},
                       timeout_s=SEED_READ_TIMEOUT_S)  # fmt: skip
    try:
        return await runner.run(rq, SEED_READ_TIMEOUT_S)
    finally:
        await runner.close()


def seed_error_of(res: Any) -> dict[str, Any] | None:
    from netmon.infra.collector.interface import clip_message

    if res is None or res.status in ("ok", "not_present"):
        return None
    msg = clip_message(res.message or "") or res.status
    step = {"denied": "auth", "timeout": "connect"}.get(res.status, "read")
    m = re.match(r"^(resolve|connect|tls|auth|read)\b", msg)
    if m:
        step = m.group(1)
    return {"step": step, "reason": res.status, "message_l10n": _l10n(msg, msg)}


async def seed_identity(session: Any, seed_id: int, farm_device_id: int) -> dict[str, Any]:
    """`{seed, farm_id, farm_id_note, seed_error, row}` from the seed's stored row, else one
    live read. Raises `422 seed_not_sharepoint_server`. May end the session's transaction."""
    from netmon.api.errors import validation_error
    from netmon.models import Device

    if seed_id == farm_device_id:
        raise validation_error(["body", "sharepoint", "seed_device_id"], "not the farm device")
    seed = await session.get(Device, seed_id)
    if seed is None:
        raise validation_error(["body", "sharepoint", "seed_device_id"], "no such device")
    out: dict[str, Any] = {"seed": {"device_id": int(seed.id), "name": seed.name}}
    stored = await setup_rows(session, device_ids=[int(seed.id)])
    if stored:
        row = stored[0]
        out.update(farm_id=row["farm_id"], farm_id_note=row["farm_id_note"], seed_error=None,
                   row=row)  # fmt: skip
        return out
    name, host = seed.name, seed.host
    res = await live_setup_read(session, seed)
    if res.status == "not_present":
        raise seed_not_server_error()
    rows = list(res.rows or []) if res.status == "ok" else []
    r0 = dict(rows[0]) if rows else {}
    if res.status == "ok" and not rows:
        raise seed_not_server_error()
    farm = norm_guid(r0.get("farm_id"))
    note = r0.get("farm_id_note") or ("unreadable" if res.status == "ok" and farm is None else None)
    row = {
        "device_id": seed_id, "name": name, "host": host, "version": r0.get("version"),
        "server_role": r0.get("server_role"), "farm_id": farm, "farm_id_note": note,
        "build_month": r0.get("build_month"),
    }  # fmt: skip
    out.update(farm_id=farm, farm_id_note=note if res.status == "ok" else None,
               seed_error=seed_error_of(res), row=row if res.status == "ok" else None)  # fmt: skip
    return out


# ------------------------------------------------------------------ servers / preview block
def server_rows(
    farm_rows: Sequence[Mapping[str, Any]],
    by_name: Sequence[Mapping[str, Any]],
    exclude: int,
) -> list[dict[str, Any]]:
    """`SharePointServerRow[]`: the farm-id candidates (`link`, `source: farm_id`) then the typed
    names not already among them (`source: by_name`)."""
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for r in farm_rows:
        if int(r["device_id"]) == exclude or int(r["device_id"]) in seen:
            continue
        seen.add(int(r["device_id"]))
        out.append({
            "device_id": int(r["device_id"]), "name": r["name"], "farm_id": r["farm_id"],
            "version": r["version"], "server_role": r["server_role"], "action": "link",
            "source": "farm_id", "candidates": [],
        })  # fmt: skip
    for r in by_name:
        if r["device_id"] is not None and (
            int(r["device_id"]) in seen or r["device_id"] == exclude
        ):
            continue
        cands = [c for c in r.get("candidates") or [] if c["device_id"] != exclude]
        out.append({
            "device_id": r["device_id"], "name": r["name"], "farm_id": None, "version": None,
            "server_role": None, "action": r["action"], "source": "by_name",
            "candidates": cands,
        })  # fmt: skip
    return out


async def version_view(session: Any, build: str | None, sctx: Any = None) -> dict[str, Any]:
    """The lowest member build → product, `version_status`, `support` (the `sharepoint_server`
    template's ranges and phases when it is in the registry; else `unknown`)."""
    from netmon.infra.bindings import service as svc
    from netmon.infra.bindings import version as ver
    from netmon.templates import schema2

    out = {"build": build, "product": product_of(build), "version_status": "unknown",
           "support": None}  # fmt: skip
    tpl = svc.registry_template(SERVER_TEMPLATE)
    parsed = schema2.parse_version(build) if build else None
    rt = session.info.get("rt")
    if tpl is None or parsed is None or rt is None:
        return out
    if sctx is None:  # (the farm card reads it once per page)
        sctx = await ver.support_ctx(session, rt.clock.now())
    phases = ver.phases_of(tpl)
    out["version_status"] = ver.version_status(tpl, parsed, sctx.today, phases)
    out["support"] = ver.support(phases, parsed, sctx.today, sctx.notice_days)
    return out


async def sql_instances(
    session: Any, binding_ids: Sequence[Any], pattern: str | None
) -> list[dict[str, Any]]:
    """`sql_instances[]` with `content_dbs` (RE2 over the stored S5 `databases` rows). Ids that
    are not `mssql_instance` bindings are left out (the params check reports them)."""
    ids = [int(b) for b in binding_ids or [] if isinstance(b, int) and not isinstance(b, bool)]
    if not ids:
        return []
    rows = (
        await session.execute(
            text(
                "SELECT b.id, d.name, COALESCE(array_agg(i.label) FILTER (WHERE i.id IS NOT NULL), "
                "'{}') AS dbs FROM template_bindings b JOIN devices d ON d.id = b.device_id "
                "LEFT JOIN infra_instance_sets s ON s.binding_id = b.id AND s.set_key = :k "
                "LEFT JOIN infra_instances i ON i.set_id = s.id AND i.present "
                "WHERE b.id = ANY(:b) AND b.template_id = :t GROUP BY b.id, d.name"
            ),
            {"b": ids, "k": DATABASES_SET, "t": SQL_TEMPLATE},
        )
    ).all()
    by = {int(r.id): r for r in rows}
    return [
        {"binding_id": i, "label": by[i].name, "content_dbs": content_db_count(by[i].dbs, pattern)}
        for i in ids
        if i in by
    ]


async def preview_hook(
    session: Any,
    device: Any,
    snapshot: Mapping[str, Any],
    params: Mapping[str, Any],
    body: Any,
) -> Callable[[Any, float, Mapping[str, Any]], Awaitable[dict[str, Any]]] | None:
    """The `sharepoint` block's builder for a `sharepoint_farm` dry run (None otherwise). The
    seed's identity (maybe one live read) and every stored row are read now."""
    if not applies(str(snapshot["template"]["id"])):
        return None
    if body is None or body.seed_device_id is None:
        from netmon.api.errors import validation_error

        raise validation_error(["body", "sharepoint", "seed_device_id"], "a seed server is needed")
    names = check_names(body.add_by_name)
    farm_device_id = int(device.id)
    ident = await seed_identity(session, int(body.seed_device_id), farm_device_id)
    block = await _block(session, farm_device_id, ident, names, params)

    async def run(runner: Any, deadline: float, results: Mapping[str, Any]) -> dict[str, Any]:
        return block

    return run


async def _block(
    session: Any,
    farm_device_id: int,
    ident: Mapping[str, Any],
    names: Sequence[str],
    params: Mapping[str, Any],
) -> dict[str, Any]:
    farm_id = ident.get("farm_id")
    farm_rows = await setup_rows(session, farm_id=farm_id) if farm_id else []
    seed_row = ident.get("row")
    if seed_row is not None and all(r["device_id"] != seed_row["device_id"] for r in farm_rows):
        farm_rows = [seed_row, *farm_rows]
    devices = [d for d in await all_devices(session) if int(d.id) != farm_device_id]
    servers = server_rows(farm_rows, match_names(names, devices), farm_device_id)
    members = sum(1 for s in servers if s["action"] != "skip")
    build = lowest_build([r["version"] for r in farm_rows])
    return {
        "seed": ident.get("seed"),
        "farm_id": farm_id,
        "farm_id_note": ident.get("farm_id_note"),
        "seed_error": ident.get("seed_error"),
        "servers": servers,
        "version": await version_view(session, build),
        "sql_instances": await sql_instances(
            session, params.get("sql_instances") or [], params.get("content_db_pattern")
        ),
        "web_apps": web_app_checks(params, members),
        "counts": {},
    }


def preview_runner(runner: Any, probe: bool) -> Any:
    """A dry run of `sharepoint_farm` sends no web-application request unless `probe` (api.md):
    those queries read "not run" instead."""
    if probe:
        return runner
    return _NoWebAppRunner(runner)


class _NoWebAppRunner:
    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def run(self, q: Any, timeout_s: float) -> Any:
        from netmon.infra.collector.interface import QueryResult

        base = str(q.query_id).split("__", 1)[0]
        if base in WEB_APP_QUERIES:
            return QueryResult(
                q.query_id, q.binding_id, "error",
                message="not run by a dry run (ask for a probe to send it)",
            )  # fmt: skip
        return await self.inner.run(q, timeout_s)

    async def close(self) -> None:
        await self.inner.close()


# ------------------------------------------------------------------ apply
async def before_bind(session: Any, device: Any, body: Any) -> dict[str, Any]:
    """The seed's identity and the farm-id lock before anything is created (may end the
    session's transaction: the caller reads its rows again)."""
    from netmon.api.errors import validation_error

    if body is None or body.seed_device_id is None:
        raise validation_error(["body", "sharepoint", "seed_device_id"], "a seed server is needed")
    check_names(body.add_by_name)
    ident = await seed_identity(session, int(body.seed_device_id), int(device.id))
    other = await bound_device(session, ident.get("farm_id"))
    if other is not None:
        raise farm_bound_error(other)
    return ident


async def after_bind(session: Any, b: Any, ident: Mapping[str, Any]) -> None:
    """The `infra_sharepoint_farms` row in the bind's transaction; a concurrent bind of the same
    farm → `409 sharepoint_farm_bound` (the partial unique index)."""
    from sqlalchemy.exc import IntegrityError

    row = ident.get("row") or {}
    try:
        async with session.begin_nested():
            await session.execute(
                text(
                    "INSERT INTO infra_sharepoint_farms (binding_id, farm_id, seed_device_id, "
                    "builds_seen) VALUES (:b, CAST(:f AS uuid), :s, CAST(:v AS jsonb))"
                ),
                {"b": b.id, "f": ident.get("farm_id"), "s": (ident.get("seed") or {}).get(
                    "device_id"), "v": json.dumps(builds_seen([row.get("version")]))},
            )  # fmt: skip
    except IntegrityError:
        other = await bound_device(session, ident.get("farm_id"), exclude=int(b.id))
        raise farm_bound_error(other or 0) from None


# ------------------------------------------------------------------ members
async def farm_row(session: Any, binding_id: int) -> Any:
    return (
        await session.execute(
            text("SELECT * FROM infra_sharepoint_farms WHERE binding_id = :b"), {"b": binding_id}
        )
    ).first()


async def members(session: Any, binding_id: int, farm_device_id: int) -> list[Any]:
    return list(
        (
            await session.execute(
                text(
                    "SELECT d.id, d.name, d.host FROM infra_relations r JOIN devices d "
                    "ON d.id = r.from_device_id WHERE r.binding_id = :b AND r.to_device_id = :o "
                    "AND r.kind = 'member_of' AND r.source = 'winrm' ORDER BY lower(d.name), d.id"
                ),
                {"b": binding_id, "o": farm_device_id},
            )
        ).all()
    )


async def member_rows(session: Any, binding_id: int, farm_device_id: int) -> list[dict[str, Any]]:
    """`SharePointMemberRow[]`: the farm's confirmed members (its `member_of` rows), each with
    the role / version its stored `setup` row holds (`null` when it has none). No remote call."""
    ms = await members(session, binding_id, farm_device_id)
    if not ms:
        return []
    stored = await setup_rows(session, device_ids=[int(m.id) for m in ms])
    setup = {r["device_id"]: r for r in stored}
    out = []
    for m in ms:
        r = setup.get(int(m.id)) or {}
        out.append({"device_id": int(m.id), "name": m.name, "server_role": r.get("server_role"),
                    "version": r.get("version")})  # fmt: skip
    return out


async def members_preview(
    session: Any, binding_id: int, farm_device_id: int, add_by_name: Sequence[str] | None = None
) -> list[dict[str, Any]]:
    """`SharePointServerRow[]` from the **stored** rows (no remote call): the devices whose
    `setup` row has this farm's id and are not yet members, plus the typed names."""
    row = await farm_row(session, binding_id)
    farm_id = str(row.farm_id) if row is not None and row.farm_id is not None else None
    have = {int(m.id) for m in await members(session, binding_id, farm_device_id)}
    farm_rows = await setup_rows(session, farm_id=farm_id) if farm_id else []
    farm_rows = [r for r in farm_rows if r["device_id"] not in have]
    names = check_names(add_by_name)
    devices = [d for d in await all_devices(session) if int(d.id) != farm_device_id]
    return server_rows(farm_rows, match_names(names, devices), farm_device_id)


async def confirm(
    session: Any,
    rt: Any,
    b: Any,
    farm_device: Any,
    current: Sequence[Mapping[str, Any]],
    items: Sequence[Any],
    lang: str,
) -> dict[str, int]:
    """Apply the admin's choices for the servers of the current preview (the S6 rules; lead's
    decisions 2 and 3). `422 unknown_server` for a name not in it, `422 validation_error` at
    `items[i].group_id` for a group that does not exist (a created device goes to the item's
    `group_id`, else the farm device's group, never any other); nothing written then."""
    from netmon.api.errors import ApiError, validation_error
    from netmon.infra.exchange.org import check_create_groups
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
                "A server is not in the farm's current preview",
                [{"loc": ["body", "items", i, "server"], "msg": "not in the current preview"}],
            )
    await check_create_groups(session, items, int(farm_device.group_id))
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
            if did is None or int(did) not in allowed or int(did) == int(farm_device.id):
                raise validation_error(
                    ["body", "items", i, "device_id"], "one of the server's matching devices"
                )
            dev = await session.get(Device, int(did))
            if dev is None:
                raise validation_error(["body", "items", i, "device_id"], "no such device")
            counts["linked"] += 1
        else:
            dev = Device(
                group_id=int(it.group_id or farm_device.group_id),
                name=str(row["name"])[:255],
                host=str(row["name"])[:255],
                infra_kind="server",
                enabled=True,
            )
            session.add(dev)
            await session.flush()
            created.append(int(dev.id))
            counts["created"] += 1
        dev.infra_kind = "server"
        await session.execute(
            text(
                "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                "binding_id) VALUES (:s, 'member_of', :o, 'winrm', :b) ON CONFLICT DO NOTHING"
            ),
            {"s": int(dev.id), "o": int(farm_device.id), "b": int(b.id)},
        )
        for tid in it.bind or []:
            existing = (
                (await session.execute(_select_binding(TemplateBinding, int(dev.id), tid)))
                .scalars()
                .first()
            )
            if existing is not None:  # decision 3: already bound → skipped silently
                continue
            if await bind_defaults(session, dev, tid, lang) is not None:
                continue
            await session.flush()
            nb = (
                (await session.execute(_select_binding(TemplateBinding, int(dev.id), tid)))
                .scalars()
                .first()
            )
            if nb is not None:
                await hosts.binding_created(session, nb)
                counts["bound"] += 1
    if created:
        await session.execute(
            text(
                "UPDATE infra_sharepoint_farms SET created_members = created_members || "
                "CAST(:c AS jsonb) WHERE binding_id = :b"
            ),
            {"c": json.dumps(created), "b": int(b.id)},
        )
    return counts


def _select_binding(model: Any, device_id: int, template_id: str) -> Any:
    from sqlalchemy import select

    return select(model).where(model.device_id == device_id, model.template_id == template_id)
