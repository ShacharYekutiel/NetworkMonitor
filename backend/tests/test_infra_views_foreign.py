"""[infra-S7] S7-05 foreign views (architecture § IT.12.8; api.md `ViewPage` `hidden_rows`,
`feature_off`, `cell_status`): `infra/views/foreign.py` through `engine.evaluate`.

- `content_dbs` (`bindings: {param: sql_instances}`): only the listed `mssql_instance` bindings
  (a removed id and a binding of another template are skipped), the row filter from the farm's
  `content_db_pattern`, `cell_bounds` from the size settings (200 GB warning; a down setting of
  0 = no red); a SQL device outside the reader's scope → its rows counted in `hidden_rows`, no
  name of it anywhere in the page.
- `servers` (`bindings: members`): the `sharepoint_server` bindings of the devices `member_of`
  the farm through this binding only.
- The target's feature OFF → no rows, `feature_off`, and no statement on the target's rows.
- A fixed number of statements per page at 50 and at 5 000 rows (the request's own connection
  only)."""

from __future__ import annotations

import json
from typing import Any

import httpx
from sqlalchemy import event, text

from netmon.infra.bindings import resolve
from netmon.infra.views import engine, foreign
from netmon.templates import registry
from tests.conftest import default_group_id, make_device, requires_db

GB = 1024


def test_cell_status_rules() -> None:
    b = {"field": "attr.size_mb", "divide_by": 1024, "warning_max": {"setting": "w"},
         "down_max": {"setting": "d"}}  # fmt: skip
    assert foreign.cell_status(230 * GB, b, {"w": 200, "d": 0}) == "warning"  # 0 = no red
    assert foreign.cell_status(230 * GB, b, {"w": 200, "d": 220}) == "down"
    assert foreign.cell_status(100 * GB, b, {"w": 200, "d": 0}) == "up"
    assert foreign.cell_status("n/a", b, {"w": 200}) is None
    assert foreign.cell_status(5, {"field": "x", "warning_min": 10}, {}) == "warning"


async def _x(rt: Any, sql: str, **p: Any) -> Any:
    async with rt.sessionmaker() as session:
        res = await session.execute(text(sql), p)
        out = res.all() if res.returns_rows else None
        await session.commit()
        return out


async def _binding(rt: Any, device_id: int, template: str, params: Any = None,
                   resolved: Any = None) -> int:  # fmt: skip
    rows = await _x(
        rt,
        "INSERT INTO template_bindings (device_id, template_id, template_version, "
        "template_source, resolved, resolved_digest, params) VALUES (:d, :t, 1, 'builtin', "
        "CAST(:r AS jsonb), 'x', CAST(:p AS jsonb)) RETURNING id",
        d=device_id, t=template, r=json.dumps(resolved or {}), p=json.dumps(params or {}),
    )  # fmt: skip
    return int(rows[0][0])


async def _set(rt: Any, binding_id: int, device_id: int, key: str, rows: list[dict]) -> int:
    sid = int(
        (
            await _x(
                rt,
                "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, "
                "max_instances, missing_policy) VALUES (:b, :d, :k, 500, 'warning') RETURNING id",
                b=binding_id,
                d=device_id,
                k=key,
            )  # fmt: skip
        )[0][0]
    )
    for r in rows:
        await _x(
            rt,
            "INSERT INTO infra_instances (set_id, key, label, attributes, present, first_seen, "
            "last_seen) VALUES (:s, :k, :l, CAST(:a AS jsonb), true, now(), now())",
            s=sid, k=r["label"], l=r["label"], a=json.dumps(r["attrs"]),
        )  # fmt: skip
    return sid


def _dbs(prefix: str) -> list[dict[str, Any]]:
    return [
        {"label": f"WSS_Content_{prefix}", "attrs": {"size_mb": 230 * GB, "state_desc": "ONLINE"}},
        {"label": f"SP_Content_{prefix}", "attrs": {"size_mb": 10 * GB}},
        {"label": f"SharePoint_Config_{prefix}", "attrs": {"size_mb": 1 * GB}},
        {"label": "master", "attrs": {"size_mb": 1}},
    ]


async def _farm(rt: Any, admin: httpx.AsyncClient) -> dict[str, Any]:
    root = await default_group_id(admin)
    r = await admin.post("/api/groups", json={"name": "Hidden SQL"})
    assert r.status_code == 201, r.text
    hidden_group = int(r.json()["id"])
    farm_dev = await make_device(admin, name="farm", host="10.7.0.1", infra_kind="service")
    sql_a = await make_device(admin, name="sql-a", host="10.7.0.2", infra_kind="server")
    sql_b = await make_device(admin, name="sql-secret", host="10.7.0.3", infra_kind="server",
                              group_id=hidden_group)  # fmt: skip
    sp1 = await make_device(admin, name="sp1", host="10.7.0.4", infra_kind="server")
    sp2 = await make_device(admin, name="sp2", host="10.7.0.5", infra_kind="server")
    t = registry.current().service_by_id["sharepoint_farm"]
    ba = await _binding(rt, sql_a["id"], "mssql_instance")
    bb = await _binding(rt, sql_b["id"], "mssql_instance")
    s1 = await _binding(rt, sp1["id"], "sharepoint_server")
    s2 = await _binding(rt, sp2["id"], "sharepoint_server")
    params = resolve.validate_params(t, {"sql_instances": [ba, bb, 999999, s1]})
    snap = resolve.resolve(t, params)
    farm = await _binding(rt, farm_dev["id"], "sharepoint_farm", params, snap)
    await _set(rt, ba, sql_a["id"], "databases", _dbs("A"))
    await _set(rt, bb, sql_b["id"], "databases", _dbs("B"))
    for b, dev in ((s1, sp1), (s2, sp2)):
        await _set(
            rt,
            b,
            dev["id"],
            "setup",
            [{"label": "16.0.20326.20278", "attrs": {"version": "16.0.20326.20278"}}],
        )
    # sp1 is a member through this farm binding; sp2 only through no binding (not this farm)
    await _x(rt, "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
             "binding_id) VALUES (:f, 'member_of', :t, 'winrm', :b)",
             f=sp1["id"], t=farm_dev["id"], b=farm)  # fmt: skip
    await _x(rt, "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source) "
             "VALUES (:f, 'member_of', :t, 'winrm')", f=sp2["id"], t=farm_dev["id"])  # fmt: skip
    return {"farm": farm, "snap": snap, "root": root, "hidden_group": hidden_group,
            "sql_a": ba, "sql_b": bb}  # fmt: skip


async def _page(rt: Any, f: dict[str, Any], view_id: str, groups: Any, on: bool = True,
                seen: list[str] | None = None, **req: Any) -> dict[str, Any]:  # fmt: skip
    """`seen`: collects the statements of THIS request's connection only (an engine-wide listener
    also caught background work, e.g. the status inventory reload `_farm` triggers: a flake)."""
    view = engine.view_of(f["snap"], view_id)
    assert view is not None
    reader = engine.Reader.of(groups, lambda _f: on)

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        assert seen is not None
        seen.append(statement)

    async with rt.sessionmaker() as session:
        sync_conn = (await session.connection()).sync_connection if seen is not None else None
        if sync_conn is not None:
            event.listen(sync_conn, "before_cursor_execute", count)
        try:
            page = await engine.evaluate(
                session,
                view=view,
                binding_ids=[f["farm"]],
                req=engine.PageRequest(**req),
                max_rows=5000,
                reader=reader,
            )
        finally:
            if sync_conn is not None:
                event.remove(sync_conn, "before_cursor_execute", count)
    return page.as_dict()


@requires_db
async def test_content_dbs_selection_filter_visibility_and_bounds(
    rt: Any, admin: httpx.AsyncClient
) -> None:
    f = await _farm(rt, admin)
    # every group visible (a signed-in user): both instances, the content databases only
    p = await _page(rt, f, "content_dbs", None, limit=100)
    labels = sorted(r["cells"]["label"] for r in p["rows"])
    assert labels == ["SP_Content_A", "SP_Content_B", "WSS_Content_A", "WSS_Content_B"]
    assert p["hidden_rows"] == 0 and p["feature_off"] is None
    big = next(r for r in p["rows"] if r["cells"]["label"] == "WSS_Content_A")
    assert big["cell_status"]["attr.size_mb"] == "warning"  # 230 GB > 200; down 0 = no red
    small = next(r for r in p["rows"] if r["cells"]["label"] == "SP_Content_A")
    assert small["cell_status"]["attr.size_mb"] == "up"
    assert p["rows"][0]["cells"]["attr.size_mb"] == 230 * GB  # default sort: largest first
    # a kiosk scoped to the root group: the hidden SQL device's rows are counted, never named
    p = await _page(rt, f, "content_dbs", [f["root"]], limit=100)
    assert sorted(r["cells"]["label"] for r in p["rows"]) == ["SP_Content_A", "WSS_Content_A"]
    assert p["hidden_rows"] == 2
    blob = json.dumps(p)
    assert "sql-secret" not in blob and "_B" not in blob
    # the pattern follows the farm binding's param (case as written: (?i) = insensitive)
    await _x(rt, "UPDATE template_bindings SET params = jsonb_set(params, '{content_db_pattern}',"
             " '\"^WSS_\"') WHERE id = :b", b=f["farm"])  # fmt: skip
    p = await _page(rt, f, "content_dbs", None, limit=100)
    assert sorted(r["cells"]["label"] for r in p["rows"]) == ["WSS_Content_A", "WSS_Content_B"]


@requires_db
async def test_members_selection(rt: Any, admin: httpx.AsyncClient) -> None:
    f = await _farm(rt, admin)
    p = await _page(rt, f, "servers", None, limit=100)
    assert [r["cells"]["device"] for r in p["rows"]] == ["sp1"]  # sp2: not through this binding
    assert p["rows"][0]["cells"]["attr.version"] == "16.0.20326.20278"
    assert p["rows"][0]["cells"]["attr.server_role"] is None  # unknown column → null


@requires_db
async def test_feature_off_no_rows_no_target_statement(rt: Any, admin: httpx.AsyncClient) -> None:
    f = await _farm(rt, admin)
    seen: list[str] = []
    p = await _page(rt, f, "content_dbs", None, on=False, seen=seen, limit=100)
    assert p["rows"] == [] and p["total"] == 0
    assert p["feature_off"] == "infra_applications" and p["hidden_rows"] == 0
    assert not [s for s in seen if "infra_instances" in s or "template_bindings" in s], seen


@requires_db
async def test_fixed_statements_at_50_and_5000_rows(rt: Any, admin: httpx.AsyncClient) -> None:
    f = await _farm(rt, admin)

    async def measure() -> tuple[int, dict[str, Any]]:
        calls: list[str] = []  # this request's connection only (no background statement)
        p = await _page(rt, f, "content_dbs", [f["root"]], seen=calls, limit=100)
        return len(calls), p

    async def grow(n: int, prefix: str) -> None:
        for sid_row in await _x(rt, "SELECT id, binding_id FROM infra_instance_sets WHERE "
                                "set_key = 'databases'"):  # fmt: skip
            await _x(
                rt,
                "INSERT INTO infra_instances (set_id, key, label, attributes, present, "
                "first_seen, last_seen) SELECT :s, :p || g, 'WSS_Content_' || :p || g, "
                "jsonb_build_object('size_mb', g), true, now(), now() "
                "FROM generate_series(1, :n) g",
                s=sid_row[0], n=n, p=prefix,
            )  # fmt: skip

    await grow(25, "s")
    small, p50 = await measure()
    assert p50["total"] == 27 and p50["hidden_rows"] == 27
    await grow(2500, "b")  # → 2 527 rows per instance, about 5 000 selected
    big, p5000 = await measure()
    assert p5000["total"] == 2527 and p5000["hidden_rows"] == 2527
    # selection + pattern param + count + page + hidden count + settings: never per row
    assert 0 < small == big <= 6, (small, big)  # > 0: the listener sees this connection
