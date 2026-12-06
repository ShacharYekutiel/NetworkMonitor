"""[infra-S7] S7-08 the farm card (api.md § [infra-S7] `SharePointFarm`; architecture § IT.12.10).

Computed per request with the reader's visibility (`groups`: the device groups the reader sees,
None = every group — a signed-in user today; S2-15 ruling (a)): counts of rows of devices the
reader may not see are `hidden`, never names. A fixed number of statements per page, whatever
the number of farms, members or web applications.

Sources (nothing is read from a server):

- **members**: `member_of` (source `winrm`) through the farm binding, their stored
  `sharepoint_server` `setup` row (role, version) and `winrm` collection state; `removed` = an
  open `removed` notice of that device.
- **version**: the lowest member build (IT.12.5 ranges, the `sharepoint_server` template's
  phases); `build_released` = that member's `build_month` (SE only);
  `build_older_than_12_months` (owner item 37, shown only); `builds` / `mixed_builds` (item 38).
- **web_apps**: the farm binding's `web_app__<id>` sensors (status, `ms`, `health_score`,
  `tls_ok` channels) and `cert__<id>` (`days_left`); `members_failing` = the member names of
  the `web_app_servers` rows of that item with `alive = 0` (reader-visible members only);
  `sp_version` is null (a sensor stores numbers only).
- **sql_instances / content_dbs**: the `sql_instances` param's `mssql_instance` bindings and
  their stored `databases` rows, counted by the rules of the farm template's foreign view
  `content_dbs` (S7-05): its `row_filter` pattern and its `cell_bounds` on `attr.size_mb`
  (`foreign.cell_status`; the size settings, 0 = no red).
- **problems**: members' `services` rows (auto-start, not running), `app_pools` rows not running
  (the `sharepoint_server` rollup `app_pools_not_running`'s own rule and ignore list; state
  values **unverified**), web applications down, failing member checks, certificates
  expiring (stored `days_left` within `infra_sharepoint_cert_warning_days`, not past) and
  certificates invalid (wrong name, untrusted chain, expired).
- **member_checks_capped**: the collector's last pass (`checks.note_caps`), null when nothing
  was skipped or the collector has not run it."""

from __future__ import annotations

import base64
import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any

from sqlalchemy import text

from netmon.infra.sharepoint import farm as spfarm

CERT_SENSOR_PREFIX = "cert__"
CERT_WARNING_SETTING = "infra_sharepoint_cert_warning_days"  # owner item 32

AREA_FEATURE = "infra_applications"
WEB_APP_SET = "web_app_servers"
SERVICES_SET = "services"
APP_POOLS_SET = "app_pools"
POOLS_ROLLUP = "app_pools_not_running"  # the sharepoint_server rollup the card counts as


def encode_cursor(name: str, binding_id: int) -> str:
    return base64.urlsafe_b64encode(json.dumps([name, binding_id]).encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, int]:
    from netmon.api.errors import ApiError

    try:
        doc = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        return str(doc[0]), int(doc[1])
    except Exception:  # noqa: BLE001
        raise ApiError(400, "invalid_cursor", "Malformed cursor") from None


async def farm_binding(session: Any, binding_id: int, group_ids: Iterable[int] = ()) -> Any:
    """The `sharepoint_farm` binding (the binding's lock first; its device and group, and
    `group_ids` — the groups a members confirm creates devices in — before it); `404`, `422
    not_sharepoint_binding`."""
    from netmon.api.errors import ApiError, not_found
    from netmon.infra.inventory import locks
    from netmon.models.infra import TemplateBinding

    await locks.share_binding(session, binding_id, group_ids)
    b = await session.get(TemplateBinding, binding_id, populate_existing=True)
    if b is None:
        raise not_found("Binding")
    if not spfarm.applies(b.template_id):
        raise ApiError(
            422,
            "not_sharepoint_binding",
            "Not a SharePoint farm binding",
            [{"loc": ["path", "binding_id"], "msg": "not a sharepoint_farm binding"}],
        )
    return b


def _visible(groups: frozenset[int] | None, group_id: Any) -> bool:
    return groups is None or (group_id is not None and int(group_id) in groups)


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        try:
            return float(v) if isinstance(v, str) and v.strip() else None
        except ValueError:
            return None
    return float(v)


def older_than_12_months(build_month: Any, today: date) -> bool | None:
    try:
        y, m = (int(x) for x in str(build_month).split("-", 1))
    except (TypeError, ValueError):
        return None
    return (today.year - y) * 12 + (today.month - m) > 12


def web_apps_out(
    params: Mapping[str, Any],
    sensors: Sequence[Any],
    rows: Sequence[Any],
    member_names: set[str],
) -> list[dict[str, Any]]:
    """`SharePointWebApp[]` in the param's order (pure)."""
    by_sensor = {str(s.sensor): s for s in sensors}
    out = []
    for it in params.get("web_apps") or []:
        if not isinstance(it, Mapping) or not it.get("id"):
            continue
        wid = str(it["id"])
        s = by_sensor.get(f"web_app__{wid}")
        c = by_sensor.get(f"cert__{wid}")
        vals = dict(s.vals or {}) if s is not None else {}
        tls = _num(vals.get("tls_ok"))
        failing = sorted(
            {
                str(_attr(r, "member"))
                for r in rows
                if str(_attr(r, "item")) == wid
                and _num(_attr(r, "alive")) == 0
                and str(_attr(r, "member")) in member_names
            }
        )
        days = _num((c.vals or {}).get("days_left")) if c is not None else None
        out.append({
            "id": wid, "host": str(it.get("host") or ""), "path": str(it.get("path") or "/"),
            "status": s.status if s is not None else None, "ms": _num(vals.get("ms")),
            "health_score": _num(vals.get("health_score")), "sp_version": None,
            "tls_ok": None if tls is None else tls >= 1, "members_failing": failing,
            "cert_days_left": None if days is None else int(days),
        })  # fmt: skip
    return out


def _attr(row: Any, name: str) -> Any:
    a = row.attributes or {}
    if name in a:
        return a[name]
    low = {str(k).lower(): v for k, v in a.items()}
    return low.get(name.lower())


# the foreign view the farm template shows its content databases with (S7-05); the card
# counts by the same rules: its `row_filter` pattern and its `cell_bounds` on `attr.size_mb`
CONTENT_VIEW = "content_dbs"
DEFAULT_SIZE_BOUND = {
    "field": "attr.size_mb",
    "divide_by": 1024,
    "warning_max": {"setting": "infra_sharepoint_content_db_warning_gb"},
    "down_max": {"setting": "infra_sharepoint_content_db_down_gb"},
}


def content_view(snap: Mapping[str, Any]) -> Mapping[str, Any]:
    """The farm snapshot's foreign view over the S5 `databases` set (else a stand-in with the
    contract's defaults: the `content_db_pattern` param and the two size settings)."""
    for v in snap.get("views") or []:
        f = v.get("foreign") if isinstance(v, Mapping) else None
        if isinstance(f, Mapping) and f.get("set") == spfarm.DATABASES_SET:
            return v
    rf = {"field": "label", "regex": {"param": "content_db_pattern"}}
    return {"id": CONTENT_VIEW, "row_filter": rf, "cell_bounds": [DEFAULT_SIZE_BOUND]}


def view_settings_keys(view: Mapping[str, Any]) -> set[str]:
    from netmon.infra.views import foreign

    return {
        str(b["setting"])
        for e in view.get("cell_bounds") or []
        for b in (e.get(k) for k in foreign.BOUNDS)
        if isinstance(b, Mapping) and b.get("setting")
    }


def content_dbs_out(
    sql_bids: Sequence[int],
    dbs: Sequence[Any],
    view: Mapping[str, Any],
    params: Mapping[str, Any],
    groups: frozenset[int] | None,
    settings: Mapping[str, Any],
) -> dict[str, Any]:
    """`content_dbs` of one farm: the rows of its SQL instances that pass the view's
    `row_filter` (RE2 of the safe subset, as the view's PostgreSQL `~`), sized by its
    `cell_bounds` (`foreign.cell_status`: a `down` setting of 0 = no red); rows of devices the
    reader may not see are counted in `hidden`, never named."""
    from netmon.infra.views import foreign
    from netmon.util.saferegex import compile_safe

    rf = view.get("row_filter") if isinstance(view.get("row_filter"), Mapping) else {}
    pattern = rf.get("regex") if rf else None
    if isinstance(pattern, Mapping):
        pattern = params.get(str(pattern.get("param")))
    field = str((rf or {}).get("field") or "label")
    rx = compile_safe(pattern, ignorecase=False) if isinstance(pattern, str) and pattern else None
    bound = next(
        (e for e in view.get("cell_bounds") or [] if e.get("field") == "attr.size_mb"), None
    )
    count = hidden = over_w = over_d = 0
    largest: dict[str, Any] | None = None
    for r in dbs:
        if int(r.binding_id) not in sql_bids:
            continue
        if isinstance(pattern, str) and pattern:
            subject = r.label if field == "label" else _attr(r, field[len("attr.") :])
            if rx is None or subject is None or not rx.search(str(subject)):
                continue
        if not _visible(groups, r.group_id):
            hidden += 1
            continue
        count += 1
        size = _num(_attr(r, "size_mb"))
        if size is None:
            continue
        st = foreign.cell_status(size, bound, settings) if bound is not None else None
        over_w += int(st in ("warning", "down"))
        over_d += int(st == "down")
        if largest is None or size > largest["size_mb"]:
            largest = {"name": str(r.label), "size_mb": size}
    return {"count": count, "hidden": hidden, "over_warning": over_w, "over_down": over_d,
            "largest": largest}  # fmt: skip


PAGE_SQL = """
SELECT b.id AS binding_id, b.device_id, b.params, b.resolved, d.name AS device_name, d.group_id,
       f.binding_id AS f_id, f.farm_id, f.member_notices, f.builds_seen
FROM template_bindings b
JOIN devices d ON d.id = b.device_id
LEFT JOIN infra_sharepoint_farms f ON f.binding_id = b.id
WHERE b.template_id = :t {where}
ORDER BY d.name, b.id
LIMIT :n
"""


async def page(
    session: Any,
    rt: Any,
    *,
    groups: frozenset[int] | None = None,
    binding_ids: Sequence[int] | None = None,
    q: str | None = None,
    after: tuple[str, int] | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """`SharePointFarm[]` ordered by device name, binding id (farms of devices the reader may
    not see are left out). A fixed number of statements per page."""
    from netmon.infra import credentials as cr
    from netmon.infra import texts
    from netmon.infra.bindings import version as ver
    from netmon.services import settings as settings_svc

    where: list[str] = []
    params: dict[str, Any] = {"t": spfarm.TEMPLATE, "n": limit}
    if binding_ids is not None:
        where.append("b.id = ANY(:ids)")
        params["ids"] = list(binding_ids)
    if q:
        where.append("(d.name ILIKE :q OR d.host ILIKE :q)")
        params["q"] = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    if after is not None:
        where.append("(d.name, b.id) > (:an, :ab)")
        params["an"], params["ab"] = after
    if groups is not None:
        where.append("d.group_id = ANY(:g)")
        params["g"] = sorted(groups)
    rows = (
        await session.execute(
            text(PAGE_SQL.format(where="".join(f"AND {w} " for w in where))), params
        )
    ).all()
    if not rows:
        return []
    bids = [int(r.binding_id) for r in rows]
    farm_devs = [int(r.device_id) for r in rows]
    mem_rows = (
        await session.execute(
            text(
                "SELECT r.binding_id, d.id, d.name, d.group_id FROM infra_relations r "
                "JOIN devices d ON d.id = r.from_device_id WHERE r.binding_id = ANY(:b) "
                "AND r.kind = 'member_of' AND r.source = 'winrm' ORDER BY lower(d.name), d.id"
            ),
            {"b": bids},
        )
    ).all()
    mem_ids = sorted({int(m.id) for m in mem_rows})
    setups = {r["device_id"]: r for r in await spfarm.setup_rows(session, device_ids=mem_ids)}
    states = {
        (int(r.device_id), r.source): r
        for r in (
            await session.execute(
                text(
                    "SELECT * FROM infra_collection_state WHERE (source = 'winrm' AND "
                    "device_id = ANY(:m)) OR (source = 'http' AND device_id = ANY(:f))"
                ),
                {"m": mem_ids, "f": farm_devs},
            )
        ).all()
    }
    sensors = (
        await session.execute(
            text(
                "SELECT CAST(s.config->>'binding_id' AS integer) AS binding_id, "
                "s.config->>'sensor' AS sensor, s.status, "
                "jsonb_object_agg(c.key, c.last_value) FILTER (WHERE c.key IS NOT NULL) AS vals "
                "FROM sensors s LEFT JOIN sensor_channels c ON c.sensor_id = s.id "
                "WHERE s.config->>'binding_id' = ANY(:b) AND (s.config->>'sensor' LIKE "
                "'web\\_app\\_\\_%' OR s.config->>'sensor' LIKE 'cert\\_\\_%') "
                "GROUP BY s.id ORDER BY s.id"
            ),
            {"b": [str(b) for b in bids]},
        )
    ).all()
    set_rows = (
        await session.execute(
            text(
                "SELECT s.binding_id, s.device_id, s.set_key, i.label, i.attributes "
                "FROM infra_instance_sets s JOIN infra_instances i ON i.set_id = s.id "
                "AND i.present WHERE (s.binding_id = ANY(:b) AND s.set_key = :w) OR "
                "(s.device_id = ANY(:m) AND s.set_key = ANY(:k) AND s.binding_id IN "
                "(SELECT id FROM template_bindings WHERE template_id = :srv))"
            ),
            {"b": bids, "w": WEB_APP_SET, "m": mem_ids, "k": [SERVICES_SET, APP_POOLS_SET],
             "srv": spfarm.SERVER_TEMPLATE},
        )
    ).all()  # fmt: skip
    sql_bids = sorted(
        {
            int(x)
            for r in rows
            for x in (r.params or {}).get("sql_instances") or []
            if isinstance(x, int) and not isinstance(x, bool)
        }
    )
    sql_rows = (
        await session.execute(
            text(
                "SELECT b.id, d.name, d.group_id FROM template_bindings b JOIN devices d "
                "ON d.id = b.device_id WHERE b.id = ANY(:b) AND b.template_id = :t"
            ),
            {"b": sql_bids, "t": spfarm.SQL_TEMPLATE},
        )
    ).all()
    dbs = (
        await session.execute(
            text(
                "SELECT s.binding_id, d.group_id, i.label, i.attributes FROM infra_instance_sets s "
                "JOIN devices d ON d.id = s.device_id JOIN infra_instances i ON i.set_id = s.id "
                "AND i.present WHERE s.binding_id = ANY(:b) AND s.set_key = :k"
            ),
            {"b": sql_bids, "k": spfarm.DATABASES_SET},
        )
    ).all()
    labels = await cr.credential_labels(
        session, {st.credential_ref for st in states.values()} - {None}
    )
    views = {int(r.binding_id): content_view(r.resolved or {}) for r in rows}
    keys = set().union(*(view_settings_keys(v) for v in views.values()))
    bound_values = {k: await settings_svc.get(session, k) for k in sorted(keys)}
    cert_warning_days = int(await settings_svc.get(session, CERT_WARNING_SETTING))
    pools_rule = pools_channel()
    pool_settings = {k: await settings_svc.get(session, k) for k in _channel_settings(pools_rule)}
    now = rt.clock.now()
    sctx = await ver.support_ctx(session, now)
    on = rt.features.enabled(AREA_FEATURE)
    caps = getattr(getattr(rt, "infra_collector", None), "member_caps", None) or {}
    sql_by = {int(r.id): r for r in sql_rows}
    out = []
    for r in rows:
        bid, did = int(r.binding_id), int(r.device_id)
        prm = dict(r.params or {})
        notices = list(r.member_notices or []) if r.f_id is not None else []
        removed = {
            n.get("device_id")
            for n in notices
            if isinstance(n, Mapping) and n.get("change") == "removed"
        }
        mems = [m for m in mem_rows if int(m.binding_id) == bid]
        visible = [m for m in mems if _visible(groups, m.group_id)]
        members = []
        for m in visible:
            sr = setups.get(int(m.id)) or {}
            st = states.get((int(m.id), "winrm"))
            members.append({
                "device_id": int(m.id), "name": m.name, "server_role": sr.get("server_role"),
                "version": sr.get("version"), "removed": int(m.id) in removed,
                "collection": texts.state_out(st._mapping, labels, now=now) if st else None,  # noqa: SLF001
            })  # fmt: skip
        builds = [setups.get(int(m.id), {}).get("version") for m in mems]
        low = spfarm.lowest_build(builds)
        low_row = next(
            (
                setups[int(m.id)]
                for m in mems
                if low is not None and setups.get(int(m.id), {}).get("version") == low
            ),
            None,
        )
        month = low_row.get("build_month") if low_row else None
        version = await _version(session, rt, low, sctx)
        member_ids = {int(m.id) for m in mems}
        wrows = [s for s in set_rows if s.set_key == WEB_APP_SET and int(s.binding_id) == bid]
        web_apps = web_apps_out(
            prm, [s for s in sensors if int(s.binding_id) == bid], wrows,
            {m.name for m in visible},
        )  # fmt: skip
        srv_rows = [
            s for s in set_rows if int(s.device_id) in member_ids and s.set_key != WEB_APP_SET
        ]
        fstate = states.get((did, "http"))
        own_sql = [
            int(x) for x in prm.get("sql_instances") or []
            if isinstance(x, int) and not isinstance(x, bool)
        ]  # fmt: skip
        out.append(
            {
                "binding_id": bid,
                "device_id": did,
                "device_name": r.device_name,
                "farm_id": str(r.farm_id) if r.farm_id is not None else None,
                "version": version,
                "build_released": month if version.get("product") == "se" else None,
                "build_older_than_12_months": older_than_12_months(month, sctx.today)
                if version.get("product") == "se"
                else None,
                "builds": list(r.builds_seen or []) or spfarm.builds_seen(builds),
                "mixed_builds": len({b for b in builds if b}) > 1,
                "members": members,
                "member_notices": notices,
                "web_apps": web_apps,
                "sql_instances": [
                    {
                        "binding_id": i,
                        "label": sql_by[i].name if i in sql_by else None,
                        "missing": i not in sql_by,
                    }
                    for i in own_sql
                ],  # fmt: skip
                "content_dbs": content_dbs_out(
                    [i for i in own_sql if i in sql_by],
                    dbs,
                    views[bid],
                    prm,
                    groups,
                    bound_values,
                ),  # fmt: skip
                "problems": problems_out(
                    web_apps,
                    wrows,
                    srv_rows,
                    {m.name for m in visible},
                    [s for s in sensors if int(s.binding_id) == bid],
                    cert_warning_days,
                    pools_rule,
                    pool_settings,
                ),  # fmt: skip
                "member_checks_capped": caps.get(bid),
                "stale": not on or fstate is None or fstate.state != "ok",
                "collection": texts.state_out(fstate._mapping, labels, now=now)  # noqa: SLF001
                if fstate is not None
                else None,
            }
        )
    return out


def problems_out(
    web_apps: Sequence[Mapping[str, Any]],
    web_rows: Sequence[Any],
    server_rows: Sequence[Any],
    member_names: set[str],
    sensors: Sequence[Any] = (),
    cert_warning_days: int = 60,
    pools_rule: Mapping[str, Any] | None = None,
    pool_settings: Mapping[str, Any] | None = None,
) -> dict[str, int]:
    """`SharePointFarm.problems` (pure). [infra-S7] DEFECT_S7_CERTS_EXPIRING: `certs_expiring`
    counts the `cert__<id>` sensors whose stored `days_left` is within owner item 32's
    `infra_sharepoint_cert_warning_days` and not yet past (0 < days_left <= setting: "a
    certificate expiring within this many days"), whatever the sensor's status;
    `certs_invalid` counts those that fail as certificates — a wrong name (`name_ok` 0), an
    untrusted chain (`chain_ok` 0) or already expired (days_left <= 0). A certificate can be in
    both (e.g. a wrong name and 20 days left); one with no stored value is in neither.
    DEFECT_POOLS_NOT_RUNNING: `app_pools_not_running` is the members' own
    `app_pools_not_running` rollup channel (`pools_rule`, from the `sharepoint_server` template)
    evaluated by the collector's own functions over the stored `app_pools` rows — its
    `count_where` on `CurrentApplicationPoolState` and its `skip_when` list
    (`infra_sharepoint_app_pools_ignore`, owner item 36) — so the two cannot drift."""
    certs = [dict(s.vals or {}) for s in sensors if str(s.sensor).startswith(CERT_SENSOR_PREFIX)]

    def expiring(v: Mapping[str, Any]) -> bool:
        days = _num(v.get("days_left"))
        return days is not None and 0 < days <= cert_warning_days

    def invalid(v: Mapping[str, Any]) -> bool:
        days = _num(v.get("days_left"))
        return (
            _num(v.get("name_ok")) == 0
            or _num(v.get("chain_ok")) == 0
            or (days is not None and days <= 0)
        )

    def auto_stopped(r: Any) -> bool:
        mode = str(_attr(r, "StartMode") or "").lower()
        state = str(_attr(r, "State") or "").lower()
        return mode.startswith("auto") and state not in ("running", "")

    return {
        "services_stopped": sum(
            1 for r in server_rows if r.set_key == SERVICES_SET and auto_stopped(r)
        ),
        "app_pools_not_running": pools_not_running(
            [r for r in server_rows if r.set_key == APP_POOLS_SET], pools_rule, pool_settings
        ),
        "web_apps_down": sum(1 for w in web_apps if w["status"] == "down"),
        "member_checks_failing": sum(
            1
            for r in web_rows
            if _num(_attr(r, "alive")) == 0 and str(_attr(r, "member")) in member_names
        ),
        "certs_expiring": sum(1 for v in certs if expiring(v)),
        "certs_invalid": sum(1 for v in certs if invalid(v)),  # [infra-S7] additive
    }


def pools_channel() -> Mapping[str, Any] | None:
    """The primary channel of the installed `sharepoint_server` template's
    `app_pools_not_running` rollup (None when the template is not installed)."""
    from netmon.templates import registry

    t = registry.current().service_by_id.get(spfarm.SERVER_TEMPLATE)
    roll = next((r for r in (t or {}).get("rollups") or [] if r.get("id") == POOLS_ROLLUP), None)
    chans = list((roll or {}).get("channels") or [])
    return next((c for c in chans if c.get("primary")), chans[0] if chans else None)


def _channel_settings(ch: Mapping[str, Any] | None) -> list[str]:
    from netmon.infra.collector import bounds

    sw = bounds.skip_when(ch) if ch is not None else None
    return [sw[1]] if sw is not None else []


def pools_not_running(
    rows: Sequence[Any], rule: Mapping[str, Any] | None, settings: Mapping[str, Any] | None
) -> int:
    """The pools the rollup channel `rule` counts over the stored `app_pools` rows (the set's
    `label` and attributes, as the rollup sees them), its `skip_when` list applied (pure)."""
    from netmon.infra.collector import bounds
    from netmon.infra.collector.writer import compute_channel

    if rule is None:
        return 0
    flat: list[Mapping[str, Any]] = [
        {**dict(r.attributes or {}), "label": r.label, "key": r.label} for r in rows
    ]
    kept = bounds.kept_rows(rule, flat, settings or {})
    v = compute_channel(rule, flat if kept is None else kept, {}, 0.0).value
    return int(v or 0)


async def _version(session: Any, rt: Any, build: str | None, sctx: Any) -> dict[str, Any]:
    session.info.setdefault("rt", rt)
    return await spfarm.version_view(session, build, sctx)


async def one(session: Any, rt: Any, binding_id: int, groups: frozenset[int] | None = None) -> Any:
    from netmon.api.errors import not_found

    items = await page(session, rt, groups=groups, binding_ids=[binding_id], limit=1)
    if not items:
        raise not_found("Binding")
    return items[0]


def frame(rt: Any, binding_id: int, action: str = "updated") -> None:
    from netmon.infra.sharepoint import store

    store.frame(rt, spfarm.TEMPLATE, binding_id, action)
