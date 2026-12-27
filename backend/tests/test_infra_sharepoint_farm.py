"""[infra-S7] S7-07 the farm and its members (architecture § IT.12.3, IT.12.7; api.md § [infra-S7]
`SharePointPreview`, the bind `sharepoint` body, members; data-model § `infra_sharepoint_farms`).

Built against the `setup` set contract agreed with B12 (set `setup` of `sharepoint_server`,
query `sp_setup`, attributes `version`, `server_role`, `farm_id`, `farm_id_note`,
`build_month`); the templates themselves are S7-04, so the farm functions are driven directly
here (the API wiring is exercised once the templates are in the registry, S7-08).

- Preview: candidates by the seed's `farm_id` (stored rows), add by name (link / create /
  ambiguous → skip), lowest build, `checks` / `member_checks`, content databases by RE2;
  nothing created; one live read through the **seed's** credential when it has no stored row,
  `not_present` → `422 seed_not_sharepoint_server`, unreadable → manual only.
- Apply: the farm row; a second binding of the same farm → `409 sharepoint_farm_bound`.
- Members: preview from the stored rows only, confirm (link / create in the farm's or the
  item's group, `member_of` source `winrm`, an existing binding skipped silently, `422
  unknown_server`).
- Notices after a member collection: new server → one event + notice (announced once); member
  with another farm id → `removed`, kept; unreadable → nothing; `infra_sharepoint_member_auto`
  → linked with one event and audit; `builds_seen` refreshed."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.sharepoint import farm as spfarm
from netmon.infra.sharepoint import store as spstore
from tests.conftest import make_device, requires_db

F1 = "0f8fad5b-d9cb-469f-a165-70867728950e"
F2 = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
SE_NEW = "16.0.20326.20278"
SE_OLD = "16.0.17928.20238"


# ---------------------------------------------------------------- pure
def test_names_products_builds() -> None:
    from netmon.api.errors import ApiError

    assert spfarm.check_names([" SP1.Corp.Example. ", "sp1.corp.example", "sp2"]) == [
        "sp1.corp.example",
        "sp2",
    ]
    for bad in (["10.0.0.1"], ["http://x"], ["a b"], ["x" * 254], ["-a.b"], [5]):
        with pytest.raises(ApiError):
            spfarm.check_names(bad)
    with pytest.raises(ApiError):
        spfarm.check_names([f"s{i}" for i in range(51)])
    assert spfarm.product_of(SE_NEW) == "se"
    assert spfarm.product_of("16.0.10417.20027") == "2019"
    assert spfarm.product_of("16.0.5565.1000") == "2016"
    assert spfarm.product_of("15.0.5571.1000") is None
    assert spfarm.lowest_build([SE_NEW, None, SE_OLD, "x"]) == SE_OLD
    assert spfarm.builds_seen([SE_NEW, SE_OLD, SE_NEW, None]) == [
        {"build": SE_OLD, "servers": 1},
        {"build": SE_NEW, "servers": 2},
    ]
    assert spfarm.norm_guid("{" + F1.upper() + "}") == F1 and spfarm.norm_guid("x") is None


def test_typed_names_unmatched_default_is_skip() -> None:
    """The farm's typed names share the Exchange `match()`: a name with no device is proposed
    `skip` (owner decision; `create` only when the admin chooses it), one device → `link`."""
    from netmon.infra.exchange import org as xorg

    d = SimpleNamespace
    rows = spfarm.match_names(
        ["new.corp.example", "sp1.corp.example"], [d(id=5, name="sp1", host="10.0.0.5")]
    )
    assert [(r["name"], r["action"], r["device_id"]) for r in rows] == [
        ("new.corp.example", "skip", None),
        ("sp1.corp.example", "link", 5),
    ]
    assert rows[0]["action"] == xorg.UNMATCHED_ACTION and rows[0]["candidates"] == []
    assert rows[0]["warning_l10n"] is None
    by_name = spfarm.server_rows([], rows, exclude=0)
    assert [(r["name"], r["action"], r["source"]) for r in by_name] == [
        ("new.corp.example", "skip", "by_name"),
        ("sp1.corp.example", "link", "by_name"),
    ]


def test_web_app_checks_and_content_dbs() -> None:
    params = {
        "web_apps": [
            {"id": "intranet", "host": "intranet.corp.example"},
            {"id": "plain", "host": "p.corp.example", "scheme": "http", "via_farm": False},
            {"id": "farmonly", "host": "f.corp.example", "via_members": False, "cert": False},
        ]
    }
    assert spfarm.web_app_checks(params, 3) == [
        {"id": "intranet", "host": "intranet.corp.example", "checks": 5, "member_checks": 3},
        {"id": "plain", "host": "p.corp.example", "checks": 3, "member_checks": 3},
        {"id": "farmonly", "host": "f.corp.example", "checks": 1, "member_checks": 0},
    ]
    dbs = ["WSS_Content", "WSS_Content_HR", "SharePoint_Config", "Search_DB"]
    assert spfarm.content_db_count(dbs, "(?i)content") == 2
    assert spfarm.content_db_count(dbs, "Config$") == 1
    assert spfarm.content_db_count(dbs, None) == 4


def test_plan_notices() -> None:
    old = [{"server": "sp9", "device_id": 9, "change": "new", "at": "t0"}]
    notes, ann = spstore.plan_notices(old, 5, "sp5", "new")
    assert ann and notes[1]["device_id"] == 5 and notes[0] == old[0]
    again, ann = spstore.plan_notices([*old, {**notes[1], "at": "t1"}], 5, "sp5", "new")
    assert not ann and len(again) == 2  # announced once
    gone, ann = spstore.plan_notices(again, 5, "sp5", None)
    assert not ann and gone == old  # the condition ended
    flip, ann = spstore.plan_notices(again, 5, "sp5", "removed")
    assert ann and [n["change"] for n in flip] == ["new", "removed"]
    for ch in ("new", "removed", "auto"):
        t = spstore.notice_text("sp5", ch, "farm")
        assert set(t) == {"en", "he"} and "sp5" in t["en"] and "sp5" in t["he"]


# ---------------------------------------------------------------- fixtures
@pytest.fixture
async def apps(rt: Any, admin: httpx.AsyncClient) -> Any:
    await admin.put("/api/settings", json={"feature_audit_enabled": True})
    rt.features.values["infra_applications"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)


async def _binding(rt: Any, device_id: int, template_id: str) -> int:
    async with rt.sessionmaker() as s:
        bid = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, :t, 1, 'builtin', "
                    "CAST(:r AS jsonb), repeat('a', 64)) RETURNING id"
                ),
                {"d": device_id, "t": template_id,
                 "r": json.dumps({"template": {"id": template_id, "version": 1}})},
            )
        ).scalar_one()  # fmt: skip
        await s.commit()
    return int(bid)


async def _server(
    rt: Any, c: httpx.AsyncClient, name: str, farm_id: str | None, version: str = SE_NEW,
    note: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    """A server device with a `sharepoint_server` binding and its stored `setup` row."""
    d = await make_device(c, name=name, host=f"{name}.corp.example")
    bid = await _binding(rt, d["id"], "sharepoint_server")
    attrs = {"version": version, "server_role": "WebFrontEnd", "farm_id": farm_id,
             "farm_id_note": note, "build_month": None}  # fmt: skip
    async with rt.sessionmaker() as s:
        sid = (
            await s.execute(
                text(
                    "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, "
                    "max_instances, missing_policy) VALUES (:b, :d, 'setup', 1, 'warning') "
                    "RETURNING id"
                ),
                {"b": bid, "d": d["id"]},
            )
        ).scalar_one()
        await s.execute(
            text(
                "INSERT INTO infra_instances (set_id, key, label, attributes, first_seen, "
                "last_seen) VALUES (:s, 'setup', :l, CAST(:a AS jsonb), now(), now())"
            ),
            {"s": sid, "l": version, "a": json.dumps(attrs)},
        )
        await s.commit()
    return {**d, "binding": bid}


async def _count(rt: Any, sql: str, **p: Any) -> int:
    async with rt.sessionmaker() as s:
        return int((await s.execute(text(sql), p)).scalar_one())


def _body(seed: int | None, names: list[str] | None = None) -> Any:
    return SimpleNamespace(seed_device_id=seed, add_by_name=names, probe=False)


SNAP = {"template": {"id": "sharepoint_farm", "version": 1}}


async def _preview(rt: Any, farm_id: int, body: Any, params: dict[str, Any]) -> dict[str, Any]:
    from netmon.models import Device

    async with rt.sessionmaker() as s:
        s.info["rt"] = rt
        dev = await s.get(Device, farm_id)
        hook = await spfarm.preview_hook(s, dev, SNAP, params, body)
        assert hook is not None
        return await hook(None, 0.0, {})


# ---------------------------------------------------------------- preview
@requires_db
async def test_preview_from_stored_rows(rt: Any, apps: httpx.AsyncClient) -> None:
    farm = await make_device(apps, name="farm-p1", host="portal.corp.example")
    seed = await _server(rt, apps, "sp-p1a", F1)
    low = await _server(rt, apps, "sp-p1b", F1, version=SE_OLD)
    other = await _server(rt, apps, "sp-p1c", F2)
    existing = await make_device(apps, name="sp-p1d", host="sp-p1d.corp.example")
    await make_device(apps, name="dup-p1.lab", host="10.0.9.1")
    await make_device(apps, name="dup-p1.prod", host="10.0.9.2")
    sql = await make_device(apps, name="sql-p1", host="sql-p1.corp.example")
    sql_bid = await _binding(rt, sql["id"], "mssql_instance")
    async with rt.sessionmaker() as s:
        sid = (
            await s.execute(
                text(
                    "INSERT INTO infra_instance_sets (binding_id, device_id, set_key, "
                    "max_instances, missing_policy) VALUES (:b, :d, 'databases', 500, 'warning') "
                    "RETURNING id"
                ),
                {"b": sql_bid, "d": sql["id"]},
            )
        ).scalar_one()
        for n in ("WSS_Content", "WSS_Content_HR", "SharePoint_Config"):
            await s.execute(
                text(
                    "INSERT INTO infra_instances (set_id, key, label, attributes, first_seen, "
                    "last_seen) VALUES (:s, :k, :k, '{}', now(), now())"
                ),
                {"s": sid, "k": n},
            )
        await s.commit()
    before = await _count(rt, "SELECT count(*) FROM devices")
    params = {"web_apps": [{"id": "intranet", "host": "intranet.corp.example"}],
              "sql_instances": [sql_bid, 999_999], "content_db_pattern": "(?i)content"}  # fmt: skip
    block = await _preview(
        rt, farm["id"], _body(seed["id"], ["sp-p1d.corp.example", "new-p1.corp.example",
                                           "dup-p1"]), params,
    )  # fmt: skip
    assert block["seed"] == {"device_id": seed["id"], "name": "sp-p1a"}
    assert block["farm_id"] == F1 and block["farm_id_note"] is None and block["seed_error"] is None
    rows = {r["name"]: r for r in block["servers"]}
    assert rows["sp-p1a"]["action"] == "link" and rows["sp-p1a"]["source"] == "farm_id"
    assert rows["sp-p1b"]["device_id"] == low["id"] and rows["sp-p1b"]["version"] == SE_OLD
    assert "sp-p1c" not in rows and other["id"] not in {r["device_id"] for r in block["servers"]}
    assert rows["sp-p1d.corp.example"]["action"] == "link"
    assert rows["sp-p1d.corp.example"]["device_id"] == existing["id"]
    # a typed name with no device: skipped by default (the Exchange `UNMATCHED_ACTION`)
    assert rows["new-p1.corp.example"]["action"] == "skip"
    assert rows["new-p1.corp.example"]["candidates"] == []
    assert rows["dup-p1"]["action"] == "skip" and len(rows["dup-p1"]["candidates"]) == 2
    assert block["version"]["build"] == SE_OLD and block["version"]["product"] == "se"
    assert block["sql_instances"] == [{"binding_id": sql_bid, "label": "sql-p1", "content_dbs": 2}]
    # members = link / create rows (3: a, b, d; the unmatched name is skipped by default);
    # 1 farm + 3 members + 1 cert
    assert block["web_apps"] == [
        {"id": "intranet", "host": "intranet.corp.example", "checks": 5, "member_checks": 3}
    ]
    assert await _count(rt, "SELECT count(*) FROM devices") == before  # nothing created
    assert await _count(rt, "SELECT count(*) FROM infra_sharepoint_farms") == 0


@requires_db
async def test_seed_live_read(
    rt: Any, apps: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netmon.api.errors import ApiError
    from netmon.infra.collector.interface import QueryResult

    farm = await make_device(apps, name="farm-l1", host="portal-l1.corp.example")
    seed = await make_device(apps, name="sp-l1", host="sp-l1.corp.example")
    calls: list[Any] = []
    answer: dict[str, Any] = {}

    async def read(session: Any, dev: Any) -> Any:
        calls.append(int(dev.id))
        return answer["res"]

    monkeypatch.setattr(spfarm, "live_setup_read", read)
    ok = {"version": SE_NEW, "server_role": "Application", "farm_id": F1.upper(),
          "farm_id_note": None}  # fmt: skip
    answer["res"] = QueryResult("sp_setup", 0, "ok", rows=[ok])
    block = await _preview(rt, farm["id"], _body(seed["id"]), {})
    assert calls == [seed["id"]]  # the seed only, never the farm device
    assert block["farm_id"] == F1 and block["servers"][0]["device_id"] == seed["id"]
    # unreadable farm id: manual membership only
    unreadable = {**ok, "farm_id": None, "farm_id_note": "unreadable"}
    answer["res"] = QueryResult("sp_setup", 0, "ok", rows=[unreadable])
    block = await _preview(rt, farm["id"], _body(seed["id"], ["sp-l9.corp.example"]), {})
    assert block["farm_id"] is None and block["farm_id_note"] == "unreadable"
    assert [r["source"] for r in block["servers"]] == ["farm_id", "by_name"]
    # a failed read is reported, not fatal
    answer["res"] = QueryResult("sp_setup", 0, "denied", message="auth: access denied")
    block = await _preview(rt, farm["id"], _body(seed["id"]), {})
    assert block["seed_error"]["step"] == "auth" and block["farm_id"] is None
    # not SharePoint 2016+ → 422
    answer["res"] = QueryResult("sp_setup", 0, "not_present", message="not found")
    with pytest.raises(ApiError) as e:
        await _preview(rt, farm["id"], _body(seed["id"]), {})
    assert e.value.code == "seed_not_sharepoint_server"
    for body in (_body(None), _body(farm["id"]), _body(999_999)):
        with pytest.raises(ApiError) as e:
            await _preview(rt, farm["id"], body, {})
        assert e.value.status == 422


@requires_db
async def test_live_read_uses_the_seed_credential(
    rt: Any, apps: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NL-1: the live read resolves the **seed's** `winrm` credential and runs on the seed."""
    from netmon.infra import credentials as cr
    from netmon.infra.bindings import preview as pv
    from netmon.infra.collector.interface import QueryResult
    from netmon.models import Device

    seed = await make_device(apps, name="sp-c1", host="sp-c1.corp.example")
    seen: dict[str, Any] = {}

    async def creds(session: Any, device: Any, sources: list[str]) -> Any:
        seen["device"], seen["sources"] = int(device.id), sources
        return {"winrm": None}, {}

    async def run(self: Any, q: Any, timeout_s: float) -> Any:
        seen["host"], seen["query"] = self.device.host, (q.kind, q.fields)
        return QueryResult(q.query_id, 0, "not_present")

    async def close(self: Any) -> None:
        seen["closed"] = True

    monkeypatch.setattr(cr, "runner_credentials", creds)
    monkeypatch.setattr(pv.Runner, "run", run)
    monkeypatch.setattr(pv.Runner, "close", close)
    async with rt.sessionmaker() as s:
        s.info["rt"] = rt
        res = await spfarm.live_setup_read(s, await s.get(Device, seed["id"]))
    assert res.status == "not_present"
    assert seen == {"device": seed["id"], "sources": ["winrm"], "host": "sp-c1.corp.example",
                    "query": ("wmi_method_read", {"ref": "registry.sharepoint_setup", "args": {}}),
                    "closed": True}  # fmt: skip


# ---------------------------------------------------------------- apply / lock
@requires_db
async def test_farm_lock(rt: Any, apps: httpx.AsyncClient) -> None:
    from netmon.api.errors import ApiError
    from netmon.models import Device

    farm = await make_device(apps, name="farm-k1", host="portal-k1.corp.example")
    farm2 = await make_device(apps, name="farm-k2", host="portal-k2.corp.example")
    seed = await _server(rt, apps, "sp-k1", F2)
    bid = await _binding(rt, farm["id"], "sharepoint_farm")
    async with rt.sessionmaker() as s:
        s.info["rt"] = rt
        ident = await spfarm.before_bind(s, await s.get(Device, farm["id"]), _body(seed["id"]))
        await spfarm.after_bind(s, SimpleNamespace(id=bid), ident)
        await s.commit()
        row = await spfarm.farm_row(s, bid)
    assert str(row.farm_id) == F2 and row.seed_device_id == seed["id"]
    assert row.builds_seen == [{"build": SE_NEW, "servers": 1}]
    async with rt.sessionmaker() as s:
        s.info["rt"] = rt
        with pytest.raises(ApiError) as e:
            await spfarm.before_bind(s, await s.get(Device, farm2["id"]), _body(seed["id"]))
    assert e.value.code == "sharepoint_farm_bound" and e.value.details == [
        {"device_id": farm["id"]}
    ]
    # a concurrent bind that passed the check: the index answers, as a 409
    bid2 = await _binding(rt, farm2["id"], "sharepoint_farm")
    async with rt.sessionmaker() as s:
        with pytest.raises(ApiError) as e:
            await spfarm.after_bind(s, SimpleNamespace(id=bid2), ident)
        await s.rollback()
    assert e.value.code == "sharepoint_farm_bound"
    # a null farm id (unreadable) is not unique
    async with rt.sessionmaker() as s:
        for b in (bid2,):
            await spfarm.after_bind(s, SimpleNamespace(id=b), {"farm_id": None, "seed": None})
        await s.commit()
    assert await _count(rt, "SELECT count(*) FROM infra_sharepoint_farms") >= 2


# ---------------------------------------------------------------- members
async def _bound_farm(rt: Any, c: httpx.AsyncClient, name: str, farm_id: str | None) -> Any:
    farm = await make_device(c, name=f"farm-{name}", host=f"portal-{name}.corp.example")
    bid = await _binding(rt, farm["id"], "sharepoint_farm")
    async with rt.sessionmaker() as s:
        await spfarm.after_bind(s, SimpleNamespace(id=bid), {"farm_id": farm_id, "seed": None})
        await s.commit()
    return farm, bid


@requires_db
async def test_members_preview_and_confirm(rt: Any, apps: httpx.AsyncClient) -> None:
    from netmon.api.errors import ApiError
    from netmon.models import Device

    farm, bid = await _bound_farm(rt, apps, "m1", F1)
    a = await _server(rt, apps, "sp-m1a", F1)
    await _server(rt, apps, "sp-m1x", F2)
    await _binding(rt, a["id"], "windows_server")  # already bound: skipped silently
    grp = (await apps.post("/api/groups", json={"name": "sp-members-m1"})).json()
    async with rt.sessionmaker() as s:
        cur = await spfarm.members_preview(s, bid, farm["id"], ["new-m1.corp.example"])
    # the typed name matches no device: proposed `skip`; the admin chooses `create` below
    want = [("sp-m1a", "link"), ("new-m1.corp.example", "skip")]
    assert [(r["name"], r["action"]) for r in cur] == want
    item = SimpleNamespace
    async with rt.sessionmaker() as s:
        fdev = await s.get(Device, farm["id"])
        with pytest.raises(ApiError) as e:
            await spfarm.confirm(s, rt, SimpleNamespace(id=bid), fdev, cur,
                                 [item(server="sp-m1x", action="link", device_id=None,
                                       group_id=None, bind=[])], "en")  # fmt: skip
        assert e.value.code == "unknown_server"
        await s.rollback()
        fdev = await s.get(Device, farm["id"])
        out = await spfarm.confirm(
            s, rt, SimpleNamespace(id=bid), fdev, cur,
            [item(server="sp-m1a", action="link", device_id=None, group_id=None,
                  bind=["windows_server"]),
             item(server="new-m1.corp.example", action="create", device_id=None,
                  group_id=grp["id"], bind=[])],
            "en",
        )  # fmt: skip
        await s.commit()
    assert out == {"linked": 1, "created": 1, "bound": 0, "skipped": 0}
    async with rt.sessionmaker() as s:
        rels = (
            await s.execute(
                text(
                    "SELECT d.name, d.group_id, d.infra_kind, r.source, r.binding_id "
                    "FROM infra_relations r JOIN devices d ON d.id = r.from_device_id "
                    "WHERE r.to_device_id = :o ORDER BY d.name"
                ),
                {"o": farm["id"]},
            )
        ).all()
        created = (await spfarm.farm_row(s, bid)).created_members
        nwin = await _count(
            rt, "SELECT count(*) FROM template_bindings WHERE device_id = :d "
            "AND template_id = 'windows_server'", d=a["id"],
        )  # fmt: skip
        again = await spfarm.members_preview(s, bid, farm["id"])
    assert [(r.name, r.source, r.binding_id) for r in rels] == [
        ("new-m1.corp.example", "winrm", bid), ("sp-m1a", "winrm", bid)]  # fmt: skip
    assert rels[0].group_id == grp["id"] and {r.infra_kind for r in rels} == {"server"}
    assert len(created) == 1 and nwin == 1
    assert again == []  # members are no longer offered


@requires_db
async def test_members_preview_answer_lists_the_confirmed_members(
    rt: Any, apps: httpx.AsyncClient
) -> None:
    """[1.11 stage D] DEFECT_SP_MEMBERS_LIST: the preview's `items` are the servers that are not
    members yet; its `members` are the confirmed ones (with the stored role), so the link set-up
    can list them with "Remove from the farm"."""
    farm, bid = await _bound_farm(rt, apps, "mlist", F1)
    a = await _server(rt, apps, "sp-ml-a", F1)
    b = await _server(rt, apps, "sp-ml-b", F1)
    url = f"/api/infra/sharepoint/{bid}/members/preview"
    r = await apps.get(url)
    assert r.status_code == 200, r.text
    assert r.json()["members"] == []
    assert [x["name"] for x in r.json()["items"]] == ["sp-ml-a", "sp-ml-b"]
    r = await apps.post(f"/api/infra/sharepoint/{bid}/members", json={"items": [
        {"server": "sp-ml-a", "action": "link", "bind": []}]})  # fmt: skip
    assert r.status_code == 200, r.text
    body = (await apps.get(url)).json()
    assert body["members"] == [{"device_id": a["id"], "name": "sp-ml-a",
                                "server_role": "WebFrontEnd", "version": SE_NEW}]  # fmt: skip
    assert [x["device_id"] for x in body["items"]] == [b["id"]]
    r = await apps.delete(f"/api/infra/sharepoint/{bid}/members/{a['id']}")
    assert r.status_code == 204
    assert (await apps.get(url)).json()["members"] == []


@requires_db
async def test_members_create_group_default_is_the_farm_devices_group(
    rt: Any, apps: httpx.AsyncClient
) -> None:
    """`POST …/members` (HTTP): a `create` item without `group_id` goes to the farm device's
    group (api.md S7 lead's decision 2), never to another group the server picks; with
    `group_id` → that group."""
    from tests.conftest import default_group_id

    farm, bid = await _bound_farm(rt, apps, "g1", F1)
    farm_grp = (await apps.post("/api/groups", json={"name": "sp-farm-grp-g1"})).json()["id"]
    other = (await apps.post("/api/groups", json={"name": "sp-other-grp-g1"})).json()["id"]
    r = await apps.patch(f"/api/devices/{farm['id']}", json={"group_id": farm_grp})
    assert r.status_code == 200, r.text
    assert farm_grp != await default_group_id(apps)
    url = f"/api/infra/sharepoint/{bid}/members"
    names = ["new-g1a.corp.example", "new-g1b.corp.example"]

    async def members() -> dict[str, int]:
        async with rt.sessionmaker() as s:
            rows = await s.execute(
                text(
                    "SELECT d.name, d.group_id FROM infra_relations r JOIN devices d "
                    "ON d.id = r.from_device_id WHERE r.to_device_id = :o"
                ),
                {"o": farm["id"]},
            )
            return {str(n): int(g) for n, g in rows.all()}

    # no group_id → the farm device's group; an explicit group_id is kept
    r = await apps.post(url, json={
        "items": [{"server": names[0], "action": "create"},
                  {"server": names[1], "action": "create", "group_id": other}],
        "add_by_name": names})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 2
    assert await members() == {names[0]: farm_grp, names[1]: other}


@requires_db
async def test_members_create_unknown_group_is_422(rt: Any, apps: httpx.AsyncClient) -> None:
    """An unknown `group_id` on a `create` item → `422` at that item (was a 500 from the
    foreign key), nothing written."""
    farm, bid = await _bound_farm(rt, apps, "u1", F1)
    names = ["new-u1a.corp.example", "new-u1b.corp.example"]
    r = await apps.post(f"/api/infra/sharepoint/{bid}/members", json={
        "items": [{"server": names[0], "action": "create"},
                  {"server": names[1], "action": "create", "group_id": 999_999_999}],
        "add_by_name": names})  # fmt: skip
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert err["code"] == "validation_error"
    assert err["details"][0]["loc"] == ["body", "items", 1, "group_id"]
    async with rt.sessionmaker() as s:
        n = (
            await s.execute(text("SELECT count(*) FROM devices WHERE name = ANY(:n)"), {"n": names})
        ).scalar_one()
    assert n == 0


# ---------------------------------------------------------------- notices after a collection
async def _collect(rt: Any, dev: dict[str, Any], row: dict[str, Any] | None, status: str = "ok"):  # noqa: ANN202
    from netmon.infra.collector import writer as fw
    from netmon.infra.collector.interface import CollectResult, QueryResult
    from netmon.services.serialize import iso

    at = iso(rt.clock.now())
    q = QueryResult("sp_setup", dev["binding"], status, rows=[row] if row else [])
    res = CollectResult("j", "winrm", dev["id"], at, at, "ok", results=[q])
    await fw.apply_batch(rt, [fw.WriteItem(result=res, targets=[])])
    await rt.drain()


async def _farm_state(rt: Any, farm_id: int, bid: int) -> tuple[list[str], list[Any], Any]:
    async with rt.sessionmaker() as s:
        evs = list(
            (
                await s.execute(
                    text("SELECT message FROM events WHERE device_id = :d "
                         "AND kind = 'infra_sync' ORDER BY id"), {"d": farm_id},
                )
            ).scalars()
        )  # fmt: skip
        row = await spfarm.farm_row(s, bid)
    return evs, list(row.member_notices or []), row


def _row(farm_id: str | None, version: str = SE_NEW) -> dict[str, Any]:
    return {"version": version, "server_role": "WebFrontEnd", "farm_id": farm_id,
            "farm_id_note": None if farm_id else "unreadable", "build_month": None}  # fmt: skip


@requires_db
async def test_notices_after_member_collections(rt: Any, apps: httpx.AsyncClient) -> None:
    farm, bid = await _bound_farm(rt, apps, "n1", F1)
    new = await _server(rt, apps, "sp-n1a", F1)
    mem = await _server(rt, apps, "sp-n1b", F1, version=SE_OLD)
    async with rt.sessionmaker() as s:
        await s.execute(
            text("INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                 "binding_id) VALUES (:s, 'member_of', :o, 'winrm', :b)"),
            {"s": mem["id"], "o": farm["id"], "b": bid},
        )  # fmt: skip
        await s.commit()
    # a server of this farm that is not a member: one event + a `new` notice, once
    await _collect(rt, new, _row(F1))
    await _collect(rt, new, _row(F1))
    evs, notes, _row0 = await _farm_state(rt, farm["id"], bid)
    assert len(evs) == 1 and "sp-n1a" in evs[0] and "New SharePoint server" in evs[0]
    assert [(n["server"], n["device_id"], n["change"]) for n in notes] == [
        ("sp-n1a", new["id"], "new")]  # fmt: skip
    assert notes[0]["at"]
    # unreadable / failed reads change nothing
    await _collect(rt, mem, _row(None))
    await _collect(rt, mem, None, status="denied")
    evs, notes, row = await _farm_state(rt, farm["id"], bid)
    assert len(evs) == 1 and len(notes) == 1
    # a member that now reports another farm: `removed`, kept
    await _collect(rt, mem, _row(F2, version=SE_OLD))
    evs, notes, row = await _farm_state(rt, farm["id"], bid)
    assert len(evs) == 2 and "no longer in farm" in evs[1]
    assert {(n["server"], n["change"]) for n in notes} == {("sp-n1a", "new"), ("sp-n1b", "removed")}
    assert await _count(rt, "SELECT count(*) FROM infra_relations WHERE from_device_id = :d",
                        d=mem["id"]) == 1  # fmt: skip
    assert row.builds_seen == [{"build": SE_OLD, "servers": 1}]
    # back in the farm: the mark leaves, no event
    await _collect(rt, mem, _row(F1, version=SE_NEW))
    evs, notes, row = await _farm_state(rt, farm["id"], bid)
    assert len(evs) == 2 and [n["change"] for n in notes] == ["new"]
    assert row.builds_seen == [{"build": SE_NEW, "servers": 1}]


@requires_db
async def test_member_auto(rt: Any, apps: httpx.AsyncClient) -> None:
    farm, bid = await _bound_farm(rt, apps, "a1", F1)
    srv = await _server(rt, apps, "sp-a1", F1)
    r = await apps.put("/api/settings", json={"infra_sharepoint_member_auto": True})
    assert r.status_code == 200, r.text
    try:
        await _collect(rt, srv, _row(F1))
        await _collect(rt, srv, _row(F1))
    finally:
        await apps.put("/api/settings", json={"infra_sharepoint_member_auto": False})
    evs, notes, _row0 = await _farm_state(rt, farm["id"], bid)
    assert len(evs) == 1 and "automatically" in evs[0] and notes == []
    assert await _count(
        rt, "SELECT count(*) FROM infra_relations WHERE from_device_id = :d AND binding_id = :b "
        "AND source = 'winrm'", d=srv["id"], b=bid,
    ) == 1  # fmt: skip
    rows = (await apps.get("/api/audit", params={"page_size": 50})).json()["items"]
    auto = [i for i in rows if i["action"] == "infra_sharepoint.member_auto"]
    assert len(auto) == 1 and auto[0]["actor_type"] == "system"
