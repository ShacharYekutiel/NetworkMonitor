"""[infra-S2] S2-15 (stretch) part 3: the `backed_by` engine hook (architecture § IT.7.12a;
api.md `ViewPage` S2-15 row): the columns, `backed_by_ambiguous`, the reader's visibility (a
target outside a kiosk's scope → null and flag false, never `ambiguous`), the target feature
OFF → null, a host name → null, sort → 422, `q` not searching them, and the statement count
(+2 nfs / +1 vmfs per page, equal at 50 and 5 000 rows, nothing without a `backed_by.*` column).

The two templates are synthetic harness templates; the instance rows are written straight into
their sets (the engine reads rows only) and the source binding's snapshot gets the views (the
synthetic kind cannot declare `nas_host` / `nas_path` / `naa`; the loader key is part 2's)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from netmon.infra.views import engine
from netmon.templates import registry
from tests.conftest import default_group_id, make_device, requires_db

SRC = """
schema: 2
id: qa_bb_src
version: 1
name: {en: "Backed-by source"}
priority: 0
match: []
requires: {source: synthetic, feature: infra_servers}
queries:
  - {id: rows, kind: synthetic, interval_s: 60, rows: 5, fields: 4}
instance_sets:
  - {id: datastores, name: {en: Datastores}, query: rows, key: key, label: label,
     attributes: [f1], max: 100, missing_policy: warning}
views:
  - id: plain
    title: {en: Plain}
    set: datastores
    columns: [{field: label, title: {en: Name}}]
"""

TGT = """
schema: 2
id: qa_bb_tgt
version: 1
name: {en: "Backed-by target"}
priority: 0
match: []
requires: {source: synthetic, feature: infra_storage}
queries:
  - {id: rows, kind: synthetic, interval_s: 60, rows: 5, fields: 4}
instance_sets:
  - {id: lifs, name: {en: LIFs}, query: rows, key: key, label: label, attributes: [f1],
     max: 100, missing_policy: warning}
  - {id: volumes, name: {en: Volumes}, query: rows, key: key, label: label, attributes: [f1],
     max: 100, missing_policy: warning}
  - {id: luns, name: {en: LUNs}, query: rows, key: key, label: label, attributes: [f1],
     max: 100, missing_policy: warning}
"""

BB_COLS = [
    {"field": "label", "title": {"en": "Name"}, "address": False},
    {"field": "attr.nas_host", "title": {"en": "Host"}, "address": True},
    {"field": "backed_by.label", "title": {"en": "Volume"}, "address": False},
    {"field": "backed_by.device", "title": {"en": "Cluster"}, "address": False},
    {"field": "backed_by.status", "title": {"en": "Status"}, "address": False},
    {"field": "backed_by.attr.svm", "title": {"en": "SVM"}, "address": False},
    {"field": "backed_by.attr.address", "title": {"en": "LIF"}, "address": True},
]


def _v(vid: str, match: str | None, cols: list[dict[str, Any]]) -> dict[str, Any]:
    v: dict[str, Any] = {
        "id": vid,
        "title": {"en": vid},
        "set": "datastores",
        "lookup": None,
        "columns": cols,
        "default_sort": [{"field": "label", "dir": "asc"}],
        "card_fields": [],
    }
    if match is not None:
        v["backed_by"] = {"template": "qa_bb_tgt", "match": match}
    return v


VIEWS = [
    _v("nfs", "nfs", BB_COLS),
    _v("vmfs", "vmfs_naa", [BB_COLS[0], BB_COLS[2], BB_COLS[3], BB_COLS[5]]),
    _v("nocol", "nfs", [BB_COLS[0], BB_COLS[1]]),  # backed_by declared, no backed_by.* column
    _v("plain", None, [BB_COLS[0], BB_COLS[1]]),
    _v("plainv", None, [BB_COLS[0]]),
]


def _naa(serial: str) -> str:
    return "naa.600a0980" + serial.encode("ascii").hex()


@pytest.fixture
def bb_templates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("NETMON_LOAD_HARNESS", "1")
    (tmp_path / "qa_bb_src.yaml").write_text(SRC)
    (tmp_path / "qa_bb_tgt.yaml").write_text(TGT)
    before = registry.current()
    registry.install(registry.build(registry.BUILTIN_DIR, tmp_path))
    cur = registry.current().service_by_id
    assert "qa_bb_src" in cur and "qa_bb_tgt" in cur, registry.current().errors
    try:
        yield
    finally:
        registry.install(before)


@pytest.fixture
async def features(rt: Any) -> AsyncIterator[None]:
    for f in ("infra_servers", "infra_storage"):
        rt.features.values[f] = True
    try:
        yield
    finally:
        for f in ("infra_servers", "infra_storage"):
            rt.features.values.pop(f, None)


async def _x(rt: Any, sql: str, **p: Any) -> Any:
    async with rt.sessionmaker() as session:
        res = await session.execute(text(sql), p)
        out = list(res) if res.returns_rows else None
        await session.commit()
        return out


async def _bind(admin: httpx.AsyncClient, name: str, template: str, **kw: Any) -> dict[str, Any]:
    d = await make_device(admin, name=name, host=f"10.77.0.{len(name) + 10}", **kw)
    r = await admin.post(f"/api/devices/{d['id']}/bindings", json={"template_id": template})
    assert r.status_code == 201, r.text
    return r.json()


async def _rows(rt: Any, b: dict[str, Any], set_key: str, rows: list[dict[str, Any]]) -> list[int]:
    sid = (
        await _x(
            rt,
            "SELECT id FROM infra_instance_sets WHERE binding_id = :b AND set_key = :k",
            b=b["id"],
            k=set_key,
        )
    )[0].id
    ids = []
    for r in rows:
        ids.append(
            (
                await _x(
                    rt,
                    "INSERT INTO infra_instances (set_id, key, label, attributes, present, "
                    "first_seen, last_seen) VALUES (:s, :k, :l, CAST(:a AS jsonb), true, now(), "
                    "now()) RETURNING id",
                    s=sid,
                    k=r["key"],
                    l=r["label"],
                    a=json.dumps(r["attrs"]),
                )
            )[0].id
        )
    return ids


def _r(key: str, label: str, **attrs: Any) -> dict[str, Any]:
    return {"key": key, "label": label, "attrs": attrs}


@pytest.fixture
async def lab(
    rt: Any, admin: httpx.AsyncClient, bb_templates: None, features: None
) -> dict[str, Any]:
    root = await default_group_id(admin)
    site = (await admin.post("/api/groups", json={"name": "Site", "parent_id": root})).json()["id"]
    far = (await admin.post("/api/groups", json={"name": "Far", "parent_id": root})).json()["id"]
    vc = await _bind(admin, "vc1", "qa_bb_src", group_id=site)
    nas1 = await _bind(admin, "nas1", "qa_bb_tgt", group_id=site)
    nas2 = await _bind(admin, "nas2", "qa_bb_tgt", group_id=far)
    await _x(
        rt,
        "UPDATE template_bindings SET resolved = jsonb_set(resolved, '{views}', "
        "CAST(:v AS jsonb)) WHERE id = :b",
        v=json.dumps(VIEWS),
        b=vc["id"],
    )
    await _rows(
        rt,
        vc,
        "datastores",
        [
            _r("d1", "ds1 nested", nas_host="10.0.0.5", nas_path="/vol/data/sub/"),
            _r("d2", "ds2 ipv6", nas_host="[FD00:0:0::0005]", nas_path="/x/y"),
            _r("d3", "ds3 by name", nas_host="nas1.example", nas_path="/vol/data"),
            _r("d4", "ds4 far only", nas_host="10.0.0.9", nas_path="/far"),
            _r("d5", "ds5 tie", nas_host="10.0.0.7", nas_path="/amb/q"),
            _r("d6", "ds6 both sites", nas_host="10.0.0.8", nas_path="/same"),
            _r("d7", "ds7 no volume", nas_host="10.0.0.5", nas_path="/nothing"),
            _r(
                "v1",
                "vm1 vmfs",
                naa=f"naa.6000c29aaaa,{_naa('lunSER1')}",
            ),
            _r("v2", "vm2 vmfs other vendor", naa="naa.60000970000192600000"),
            _r("v3", "vm3 vmfs far", naa=_naa("farSER9")),
        ],
    )
    await _rows(
        rt,
        nas1,
        "lifs",
        [
            _r("l1", "svm1:lif1", address="10.0.0.5", svm="svm1"),
            _r("l2", "svm6:lif6", address="fd00::5", svm="svm6"),
            _r("l3", "svm7:lif7", address="10.0.0.7", svm="svm7"),
            _r("l4", "svm8:lif8", address="10.0.0.8", svm="svm8"),
        ],
    )
    vols1 = await _rows(
        rt,
        nas1,
        "volumes",
        [
            _r("a", "svm1:vol_root", svm="svm1", junction_path="/vol"),
            _r("b", "svm1:data", svm="svm1", junction_path="/vol/data"),
            _r("c", "svm2:deeper", svm="svm2", junction_path="/vol/data/sub"),  # other SVM
            _r("d", "svm6:x", svm="svm6", junction_path="/x/"),
            _r("e", "svm7:amb1", svm="svm7", junction_path="/amb"),
            _r("f", "svm7:amb2", svm="svm7", junction_path="/amb"),
            _r("g", "svm8:same", svm="svm8", junction_path="/same"),
        ],
    )
    luns1 = await _rows(
        rt, nas1, "luns", [_r("u1", "svm1:/vol/l/lun1", svm="svm1", serial="lunSER1")]
    )
    await _rows(
        rt,
        nas2,
        "lifs",
        [
            _r("m1", "svmf:lif", address="10.0.0.9", svm="svmf"),
            _r("m2", "svm8b:lif", address="10.0.0.8", svm="svm8b"),
        ],
    )
    vols2 = await _rows(
        rt,
        nas2,
        "volumes",
        [
            _r("h", "svmf:far", svm="svmf", junction_path="/far"),
            _r("i", "svm8b:same", svm="svm8b", junction_path="/same"),
        ],
    )
    await _rows(rt, nas2, "luns", [_r("u9", "svmf:/vol/f/lun", svm="svmf", serial="farSER9")])
    return {
        "site": site,
        "far": far,
        "vc": vc,
        "nas1": nas1,
        "nas2": nas2,
        "vols1": vols1,
        "vols2": vols2,
        "luns1": luns1,
    }


def _by_label(page: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {r["cells"]["label"]: r for r in page["rows"]}


async def _page(c: httpx.AsyncClient, lab: dict[str, Any], view: str, **q: Any) -> Any:
    return await c.get(f"/api/bindings/{lab['vc']['id']}/views/{view}", params={"limit": 100, **q})


# ---------------------------------------------------------------- columns and flags
@requires_db
async def test_nfs_columns_and_flags(viewer: httpx.AsyncClient, lab: dict[str, Any]) -> None:
    r = await _page(viewer, lab, "nfs")
    assert r.status_code == 200, r.text
    rows = _by_label(r.json())
    nested = rows["ds1 nested"]
    # the longest segment-wise prefix of /vol/data/sub/ in the LIF's SVM (svm2's deeper volume
    # is another SVM); the device name, never the host; no sensor → null status
    assert nested["cells"] == {
        "label": "ds1 nested",
        "attr.nas_host": "10.0.0.5",
        "backed_by.label": "svm1:data",
        "backed_by.device": "nas1",
        "backed_by.status": None,
        "backed_by.attr.svm": "svm1",
        "backed_by.attr.address": None,  # volumes have no such attribute
    }
    assert nested["backed_by_ambiguous"] is False
    # IPv6 normalised on both sides; the stored trailing `/` of the junction path ignored
    assert rows["ds2 ipv6"]["cells"]["backed_by.label"] == "svm6:x"
    # a host name never matches (IT.7.13-7): null, not an error
    assert rows["ds3 by name"]["cells"]["backed_by.label"] is None
    assert rows["ds3 by name"]["backed_by_ambiguous"] is False
    # a signed-in user sees every device: the far cluster's volume is a candidate
    assert rows["ds4 far only"]["cells"]["backed_by.device"] == "nas2"
    # two volumes with the same junction path → the first by instance id + ambiguous
    assert rows["ds5 tie"]["cells"]["backed_by.label"] == "svm7:amb1"
    assert rows["ds5 tie"]["backed_by_ambiguous"] is True
    # the same address on both clusters: both volumes are candidates for this user
    assert rows["ds6 both sites"]["cells"]["backed_by.label"] == "svm8:same"
    assert rows["ds6 both sites"]["backed_by_ambiguous"] is True
    assert rows["ds7 no volume"]["cells"]["backed_by.label"] is None
    assert rows["ds7 no volume"]["backed_by_ambiguous"] is False
    # rows of a view without backed_by never carry the flag
    plain = (await _page(viewer, lab, "plain")).json()
    assert plain["rows"] and all("backed_by_ambiguous" not in x for x in plain["rows"])
    # a view with backed_by but no backed_by.* column: flag present, false
    nocol = (await _page(viewer, lab, "nocol")).json()
    assert all(x["backed_by_ambiguous"] is False for x in nocol["rows"])


@requires_db
async def test_vmfs_columns_and_status(
    rt: Any, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, lab: dict[str, Any]
) -> None:
    # the LUN gets an instance sensor: backed_by.status is that sensor's status
    s = await admin.post(
        "/api/sensors",
        json={"device_id": lab["nas1"]["device_id"], "type": "ping", "name": "lun probe"},
    )
    assert s.status_code == 201, s.text
    await _x(
        rt,
        "UPDATE sensors SET status = 'warning' WHERE id = :s",
        s=s.json()["id"],
    )
    await _x(
        rt,
        "UPDATE infra_instances SET sensor_id = :s WHERE id = :i",
        s=s.json()["id"],
        i=lab["luns1"][0],
    )
    rows = _by_label((await _page(viewer, lab, "vmfs")).json())
    vm1 = rows["vm1 vmfs"]
    assert vm1["cells"] == {
        "label": "vm1 vmfs",
        "backed_by.label": "svm1:/vol/l/lun1",  # the second extent: the first is another vendor
        "backed_by.device": "nas1",
        "backed_by.attr.svm": "svm1",
    }
    assert vm1["backed_by_ambiguous"] is False
    assert rows["vm2 vmfs other vendor"]["cells"]["backed_by.label"] is None
    assert rows["vm3 vmfs far"]["cells"]["backed_by.device"] == "nas2"
    assert rows["ds1 nested"]["cells"]["backed_by.label"] is None  # no naa attribute
    status = (await _page(viewer, lab, "nfs")).json()  # nfs view of a datastore
    assert status["rows"]
    st_rows = _by_label(
        (
            await viewer.get(
                f"/api/bindings/{lab['vc']['id']}/views/vmfs",
                params={"limit": 100, "q": "vm1"},
            )
        ).json()
    )
    assert set(st_rows) == {"vm1 vmfs"}
    # status column: through the nfs view's column set on a vmfs-only view definition
    await _x(
        rt,
        "UPDATE template_bindings SET resolved = jsonb_set(resolved, '{views,1,columns}', "
        "CAST(:c AS jsonb)) WHERE id = :b",
        c=json.dumps([BB_COLS[0], BB_COLS[4]]),
        b=lab["vc"]["id"],
    )
    rows = _by_label((await _page(viewer, lab, "vmfs")).json())
    assert rows["vm1 vmfs"]["cells"]["backed_by.status"] == "warning"
    assert rows["vm3 vmfs far"]["cells"]["backed_by.status"] is None  # no sensor


@requires_db
async def test_target_feature_off_gives_null(
    rt: Any, viewer: httpx.AsyncClient, lab: dict[str, Any]
) -> None:
    rt.features.values["infra_storage"] = False
    rows = _by_label((await _page(viewer, lab, "nfs")).json())
    assert all(r["cells"]["backed_by.label"] is None for r in rows.values())
    assert all(r["backed_by_ambiguous"] is False for r in rows.values())
    rows = _by_label((await _page(viewer, lab, "vmfs")).json())
    assert all(r["cells"]["backed_by.device"] is None for r in rows.values())


@requires_db
async def test_sort_422_and_search_ignores_backing(
    viewer: httpx.AsyncClient, lab: dict[str, Any]
) -> None:
    for f in ("backed_by.label", "backed_by.device", "backed_by.status", "backed_by.attr.svm"):
        r = await _page(viewer, lab, "nfs", sort=f)
        assert r.status_code == 422, (f, r.text)
        assert r.json()["error"]["details"][0]["loc"] == ["query", "sort"]
    # `q` does not search backed_by cells: "svm1:data" is only a target label
    r = await _page(viewer, lab, "nfs", q="svm1")
    assert r.status_code == 200 and r.json()["total"] == 0
    assert engine.sortable_fields(VIEWS[0]) == ["label", "attr.nas_host"]


@requires_db
async def test_no_reader_no_backing(rt: Any, lab: dict[str, Any]) -> None:
    """The hook never runs without the principal's visibility (no silent widening)."""
    async with rt.sessionmaker() as session:
        with pytest.raises(TypeError):
            await engine.evaluate(
                session,
                view=VIEWS[0],
                binding_ids=[lab["vc"]["id"]],
                req=engine.PageRequest(limit=100),
                max_rows=5000,
            )
        # without a backed_by column the reader is not needed
        page = await engine.evaluate(
            session,
            view=VIEWS[2],
            binding_ids=[lab["vc"]["id"]],
            req=engine.PageRequest(limit=100),
            max_rows=5000,
        )
        assert page.total == 10


# ---------------------------------------------------------------- visibility
@requires_db
async def test_kiosk_scope_never_leaks_a_target(rt: Any, lab: dict[str, Any]) -> None:
    """A kiosk scoped to the site: the far cluster's LIFs / volumes / LUNs are never candidates:
    null cells and flag false — not `ambiguous` — and the address columns blanked."""
    from netmon.dashboards.data.principal import Principal
    from tests.test_infra_views import _compute, _w

    def doc(view: str) -> dict[str, Any]:
        bind = {"view": {"template": "qa_bb_src", "view": view, "scope": {"group_id": lab["site"]}}}
        return {"widgets": [_w("t", "table", 0, bind, page_size=100)]}

    kiosk = Principal.for_kiosk(screen_id=7, scope_group_id=lab["site"], show_addresses=False)
    user = Principal("user", user_id=1, is_admin=False)
    k = await _compute(rt, doc("nfs"), kiosk)
    assert k["t"]["state"] == "ok", k["t"]
    rows = _by_label(k["t"]["data"])
    assert rows["ds4 far only"]["cells"]["backed_by.label"] is None
    assert rows["ds4 far only"]["cells"]["backed_by.device"] is None
    assert rows["ds4 far only"]["backed_by_ambiguous"] is False
    # the same address on both clusters: only the site's volume, so not ambiguous
    assert rows["ds6 both sites"]["cells"]["backed_by.label"] == "svm8:same"
    assert rows["ds6 both sites"]["backed_by_ambiguous"] is False
    # in scope: shown; device name not blanked; address columns blanked
    assert rows["ds1 nested"]["cells"]["backed_by.device"] == "nas1"
    assert rows["ds1 nested"]["cells"]["attr.nas_host"] is None
    assert rows["ds1 nested"]["cells"]["backed_by.attr.address"] is None
    assert rows["ds5 tie"]["backed_by_ambiguous"] is True  # both in scope
    v = _by_label((await _compute(rt, doc("vmfs"), kiosk))["t"]["data"])
    assert v["vm3 vmfs far"]["cells"]["backed_by.label"] is None
    assert v["vm1 vmfs"]["cells"]["backed_by.label"] == "svm1:/vol/l/lun1"
    # the signed-in viewer of the same dashboard sees both clusters
    u = _by_label((await _compute(rt, doc("nfs"), user))["t"]["data"])
    assert u["ds4 far only"]["cells"]["backed_by.device"] == "nas2"
    assert u["ds6 both sites"]["backed_by_ambiguous"] is True
    # a kiosk whose scope group is gone sees nothing (no widening)
    gone = Principal.for_kiosk(screen_id=8, scope_group_id=999999, show_addresses=True)
    g = await _compute(rt, doc("nfs"), gone)
    assert g["t"]["state"] != "ok" or all(
        r["cells"]["backed_by.label"] is None for r in g["t"]["data"]["rows"]
    )


# ---------------------------------------------------------------- statement count
@requires_db
async def test_statements_per_page_fixed_at_50_and_5000(
    rt: Any, admin: httpx.AsyncClient, lab: dict[str, Any]
) -> None:
    background = ("netmon-rollup", "netmon-infra-load")
    stmts: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *a: Any) -> None:
        task = asyncio.current_task()
        if task is None or task.get_name() not in background:
            stmts.append(statement)

    reader = engine.Reader.of(None, rt.features.enabled)

    async def n_of(view: dict[str, Any]) -> int:
        async with rt.sessionmaker() as session:
            stmts.clear()
            event.listen(rt.engine.sync_engine, "before_cursor_execute", count)
            try:
                page = await engine.evaluate(
                    session,
                    view=view,
                    binding_ids=[lab["vc"]["id"]],
                    req=engine.PageRequest(limit=100),
                    max_rows=5000,
                    reader=reader,
                )
            finally:
                event.remove(rt.engine.sync_engine, "before_cursor_execute", count)
            assert page.rows
            return len(stmts)

    async def bulk(n: int, start: int) -> None:
        sid = (
            await _x(
                rt,
                "SELECT id FROM infra_instance_sets WHERE binding_id = :b "
                "AND set_key = 'datastores'",
                b=lab["vc"]["id"],
            )
        )[0].id
        await _x(
            rt,
            "INSERT INTO infra_instances (set_id, key, label, attributes, present, first_seen, "
            "last_seen) SELECT :s, 'bulk' || g, 'a bulk ' || lpad(g::text, 5, '0'), "
            "jsonb_build_object('nas_host', '10.0.0.' || (5 + (g % 2) * 2), "
            "'nas_path', '/vol/data/b' || g, 'naa', CAST(:naa AS text)), true, now(), now() "
            "FROM generate_series(CAST(:a AS integer), CAST(:z AS integer)) g",
            s=sid,
            a=start,
            z=start + n - 1,
            naa=_naa("lunSER1"),
        )

    await bulk(40, 1)  # 50 rows in the set
    counts = {}
    for label, view in (
        ("plain", VIEWS[3]),
        ("nocol", VIEWS[2]),
        ("nfs", VIEWS[0]),
        ("vmfs", VIEWS[1]),
    ):
        counts[label] = await n_of(view)
    await bulk(4950, 41)  # 5 000 rows
    big = {
        label: await n_of(view)
        for label, view in (
            ("plain", VIEWS[3]),
            ("nocol", VIEWS[2]),
            ("nfs", VIEWS[0]),
            ("vmfs", VIEWS[1]),
        )
    }
    assert counts == big, (counts, big)
    assert counts["nocol"] == counts["plain"]  # only with a backed_by.* column
    assert counts["nfs"] == counts["plain"] + 2  # the LIFs, then the volumes
    # vmfs: the LUNs; its column set differs from plain's only by backed_by.*
    assert counts["vmfs"] == counts["plain"] + 1
