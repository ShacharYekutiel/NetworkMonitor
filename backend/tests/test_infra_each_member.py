"""[infra-S7] S7-06 `each_member` planning and the SharePoint settings (architecture § IT.12.7,
IT.12.11 item 2, IT.12.12; NL-1, NL-2).

- Three members of a farm binding (`member_of` through that binding): one answers, one refuses
  the connection, one is blocked by the egress guard (cloud-metadata address). One merged
  result per query: rows gain `member`; the two failures are rows with `alive: 0` and their
  status, never dropped; the message names our devices and the status class only.
- The cap `infra_each_member_requests_max` (2 here): requests item-major, the rest not checked
  and the message names the setting; a query with no request sent reads `error`.
- Never a credential: no credential is resolved or opened for a member job, no
  `Authorization` header reaches the server, even when the farm and the members have one.
- No members → `error` "no member servers".
- Settings: defaults, ranges, the cross-key rules (each `_down` against its `_warning`, the
  certificate days reversed, the content-database red only when > 0), the pool name list."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from netmon.infra.sharepoint import checks
from tests.conftest import make_device, requires_db

KEYWORD = "farm-page-ok"


# ---------------------------------------------------------------- pure
def test_plan_requests_item_major_and_cap() -> None:
    m = [checks.Member(i, f"sp{i}", f"h{i}") for i in (1, 2, 3)]
    keys = [(9, "web_app_members__a"), (9, "web_app_members__b")]
    per, skipped = checks.plan_requests(keys, {9: m}, 400)
    assert per == {1: keys, 2: keys, 3: keys} and skipped == {}
    per, skipped = checks.plan_requests(keys, {9: m}, 4)
    assert per == {1: keys, 2: [keys[0]], 3: [keys[0]]} and skipped == {keys[1]: 2}
    per, skipped = checks.plan_requests(keys, {9: m}, 2)
    assert per == {1: [keys[0]], 2: [keys[0]]} and skipped == {keys[0]: 1, keys[1]: 3}
    assert checks.plan_requests(keys, {}, 2) == ({}, {})


# ---------------------------------------------------------------- a local HTTP server
@dataclass
class Seen:
    port: int = 0
    requests: list[tuple[str, str]] = field(default_factory=list)  # (Host, path)
    authorization: list[str] = field(default_factory=list)


async def _serve() -> tuple[asyncio.Server, Seen]:
    seen = Seen()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()
            return
        lines = head.split("\r\n")
        path = lines[0].split(" ")[1]
        host = ""
        for line in lines[1:]:
            k, _, v = line.partition(":")
            if k.lower() == "host":
                host = v.strip()
            if k.lower() == "authorization":
                seen.authorization.append(v.strip())
        seen.requests.append((host, path))
        body = f"<html>{KEYWORD}</html>".encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n"
            + f"Content-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        await writer.drain()
        writer.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)  # 127.0.0.2 refuses
    seen.port = srv.sockets[0].getsockname()[1]
    return srv, seen


@pytest.fixture
async def server() -> AsyncIterator[Seen]:
    srv, seen = await _serve()
    try:
        yield seen
    finally:
        srv.close()
        await srv.wait_closed()


@pytest.fixture
async def apps(rt: Any, admin: httpx.AsyncClient) -> AsyncIterator[httpx.AsyncClient]:
    rt.features.values["infra_applications"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_applications", None)


# ---------------------------------------------------------------- the farm
async def _farm(rt: Any, c: httpx.AsyncClient, name: str, members: bool = True) -> dict[str, Any]:
    """A farm device with a `sharepoint_farm`-like binding whose snapshot holds two `for_each`
    copies of an `each_member` query (items a, b), and three members: `sp-a` answers (the
    local server), `sp-b` refuses (127.0.0.2: nothing listens there), `sp-c` is the cloud
    metadata address (always blocked by the egress guard)."""
    farm = await make_device(c, name=f"farm-{name}", host="127.0.0.1")
    devs = []
    if members:
        for n, host in (("sp-a", "127.0.0.1"), ("sp-b", "127.0.0.2"), ("sp-c", "169.254.169.254")):
            devs.append(await make_device(c, name=f"{n}-{name}", host=host))
    snap = {
        "template": {"id": "sharepoint_farm", "version": 1},
        "queries": [{"id": "web_app"}, {"id": "web_app_members__a"},
                    {"id": "web_app_members__b"}],
    }  # fmt: skip
    async with rt.sessionmaker() as s:
        bid = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'sharepoint_farm', "
                    "1, 'builtin', CAST(:r AS jsonb), repeat('a', 64)) RETURNING id"
                ),
                {"d": farm["id"], "r": json.dumps(snap)},
            )
        ).scalar_one()
        for d in devs:
            await s.execute(
                text(
                    "INSERT INTO infra_relations (from_device_id, kind, to_device_id, source, "
                    "binding_id) VALUES (:s, 'member_of', :o, 'winrm', :b)"
                ),
                {"s": d["id"], "o": farm["id"], "b": bid},
            )
        await s.commit()
    return {"farm": farm, "members": devs, "binding": int(bid), "name": name}


def _units(o: dict[str, Any], port: int) -> list[Any]:
    from netmon.infra.collector import runtime as rmod
    from netmon.infra.collector.interface import ResolvedQuery
    from netmon.infra.kinds import http_get

    fields = http_get.validate_fields(
        {"scheme": "http", "port": port, "path": "/", "http_auth": False,
         "extract": [{"field": "keyword", "contains": KEYWORD}]},
        "q",
    ).fields  # fmt: skip
    bid, fid = o["binding"], o["farm"]["id"]
    out = []
    for item in ("b", "a"):  # out of order on purpose: the snapshot's order decides
        qid = f"web_app_members__{item}"
        rq = ResolvedQuery(bid, qid, "http_get", dict(fields), timeout_s=5.0)
        out.append(rmod.Unit(("b", bid, qid), fid, "http", bid, rq, 120, "availability", [],
                             each_member=True))  # fmt: skip
    return out


@pytest.fixture
def no_credential(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every way to a credential is a recorder that must stay empty."""
    from netmon.infra import credentials as cr

    calls: list[Any] = []

    async def resolve(*a: Any, **k: Any) -> Any:
        calls.append(("resolve", a[1:2]))
        raise AssertionError("no credential may be resolved for a member request")

    async def open_handle(*a: Any, **k: Any) -> Any:
        calls.append(("open", a[1:2]))
        raise AssertionError("no credential may be opened for a member request")

    monkeypatch.setattr(cr, "resolve_device", resolve)
    monkeypatch.setattr(cr, "open_handle", open_handle)
    return calls


async def _pass(rt: Any, o: dict[str, Any], port: int) -> Any:
    from netmon.infra.collector import runtime as rmod

    c = rmod.InfraCollector(rt)
    try:

        async def no_open(_h: Any) -> Any:
            raise AssertionError("open_credential called")

        c.open_credential = no_open  # type: ignore[method-assign]
        res = await c._collect((o["farm"]["id"], "http"), _units(o, port))  # noqa: SLF001
        return res, c
    finally:
        await c.end()


@requires_db
async def test_three_members_merged(
    rt: Any, apps: httpx.AsyncClient, server: Seen, no_credential: list[Any]
) -> None:
    o = await _farm(rt, apps, "m1")
    res, c = await _pass(rt, o, server.port)
    assert res.outcome == "ok" and res.device_id == o["farm"]["id"] and res.source == "http"
    assert [r.query_id for r in res.results] == ["web_app_members__a", "web_app_members__b"]
    for r in res.results:
        assert r.status == "ok" and r.binding_id == o["binding"]
        by = {row["member"]: row for row in r.rows}
        assert by["sp-a-m1"] == {"keyword": 1, "member": "sp-a-m1"}
        assert by["sp-b-m1"] == {"member": "sp-b-m1", "alive": 0, "status": "error"}
        assert by["sp-c-m1"] == {"member": "sp-c-m1", "alive": 0, "status": "error"}
        assert r.message == "2 of 3 servers did not answer: sp-b-m1 (error), sp-c-m1 (error)"
        assert "169.254" not in r.message and "refused" not in r.message.lower()
    # only the answering member was reached, once per query, at its own address
    assert server.requests == [(f"127.0.0.1:{server.port}", "/")] * 2
    assert server.authorization == [] and no_credential == []
    assert c._last[o["binding"]]["web_app_members__a"]["status"] == "ok"  # noqa: SLF001


@requires_db
async def test_cap_names_the_setting(
    rt: Any, apps: httpx.AsyncClient, server: Seen, no_credential: list[Any]
) -> None:
    r = await apps.put("/api/settings", json={"infra_each_member_requests_max": 2})
    assert r.status_code == 200, r.text
    try:
        o = await _farm(rt, apps, "m2")
        res, _c = await _pass(rt, o, server.port)
    finally:
        await apps.put("/api/settings", json={"infra_each_member_requests_max": 400})
    a, b = res.results
    assert a.query_id == "web_app_members__a" and a.status == "ok"
    assert {row["member"] for row in a.rows} == {"sp-a-m2", "sp-b-m2"}  # sp-c not checked
    assert "1 server request(s) not checked: infra_each_member_requests_max (2) reached" in (
        a.message or ""
    )
    assert b.status == "error" and b.rows == []
    assert (
        b.message == "3 server request(s) not checked: infra_each_member_requests_max (2) reached"
    )
    assert server.requests == [(f"127.0.0.1:{server.port}", "/")]
    assert no_credential == []


@requires_db
async def test_no_members(rt: Any, apps: httpx.AsyncClient, server: Seen) -> None:
    o = await _farm(rt, apps, "m3", members=False)
    res, _c = await _pass(rt, o, server.port)
    assert res.outcome == "ok"
    assert {(r.status, r.message) for r in res.results} == {
        ("error", "no member servers (add them on the farm card)")
    }
    assert server.requests == []


@requires_db
async def test_members_of_other_binding_not_used(
    rt: Any, apps: httpx.AsyncClient, server: Seen
) -> None:
    """Only members through **this** binding (`infra_relations.binding_id`); a disabled
    member is not checked."""
    o = await _farm(rt, apps, "m4")
    async with rt.sessionmaker() as s:
        await s.execute(
            text("UPDATE infra_relations SET binding_id = NULL WHERE from_device_id = :d"),
            {"d": o["members"][1]["id"]},
        )
        await s.execute(
            text("UPDATE devices SET enabled = false WHERE id = :d"), {"d": o["members"][2]["id"]}
        )
        await s.commit()
        got = await checks.members_of(s, {o["binding"]: o["farm"]["id"]})
    assert [m.name for m in got[o["binding"]]] == ["sp-a-m4"]
    res, _c = await _pass(rt, o, server.port)
    assert all(r.status == "ok" and r.message is None for r in res.results)
    assert [row["member"] for r in res.results for row in r.rows] == ["sp-a-m4"] * 2


# ---------------------------------------------------------------- settings (§ IT.12.12)
LIMITS_CONTRACT = {
    "infra_sharepoint_web_app_warning_ms": (2000, 1, 600_000),
    "infra_sharepoint_web_app_down_ms": (10_000, 1, 600_000),
    "infra_sharepoint_health_score_warning": (7, 0, 10),
    "infra_sharepoint_health_score_down": (10, 0, 10),
    "infra_sharepoint_cert_warning_days": (60, 1, 3650),
    "infra_sharepoint_cert_down_days": (14, 0, 3650),
    "infra_each_member_requests_max": (400, 1, 10_000),
    "infra_sharepoint_app_pool_sensor_max": (100, 1, 100_000),
    "infra_sharepoint_content_db_warning_gb": (200, 1, 1_000_000),
    "infra_sharepoint_content_db_down_gb": (0, 0, 1_000_000),
}
FLAGS_CONTRACT = {"infra_sharepoint_member_auto": False}
OTHER_CONTRACT = {
    "infra_sharepoint_app_pools_ignore": ["SharePoint Web Services Root"],
    "infra_sharepoint_app_pool_stopped_status": "down",
}


def test_settings_registry_matches_the_contract() -> None:
    from netmon.services import settings as s
    from netmon.templates import schema2

    assert s.SP_LIMITS == LIMITS_CONTRACT
    assert s.SP_FLAGS == FLAGS_CONTRACT
    assert s.SP_OTHER == OTHER_CONTRACT
    assert set(s.SP_REASONS) == set(LIMITS_CONTRACT) | set(FLAGS_CONTRACT) | set(OTHER_CONTRACT)
    assert all(20 < len(r) <= 160 for r in s.SP_REASONS.values())
    for other in (s.INFRA_LIMITS, s.VSPHERE_LIMITS, s.STORAGE_LIMITS, s.SERVERS_LIMITS,
                  s.SQL_LIMITS, s.EXCH_LIMITS):  # fmt: skip
        assert not set(other) & set(LIMITS_CONTRACT)
    # templates may name them (setting-backed bounds, skip lists, status_from)
    assert schema2.setting_kind("infra_sharepoint_web_app_warning_ms") == "number"
    assert schema2.setting_kind("infra_sharepoint_app_pools_ignore") == "list"
    assert schema2.setting_kind("infra_sharepoint_app_pool_stopped_status") == "status"


@requires_db
async def test_settings_defaults_ranges_and_pairs(admin: httpx.AsyncClient) -> None:
    got = (await admin.get("/api/settings")).json()
    for key, (default, _lo, _hi) in LIMITS_CONTRACT.items():
        assert got[key] == default, key
    for key, default in {**FLAGS_CONTRACT, **OTHER_CONTRACT}.items():
        assert got[key] == default, key
    try:
        for key, (_d, lo, hi) in LIMITS_CONTRACT.items():
            for bad in (lo - 1, hi + 1, True):
                r = await admin.put("/api/settings", json={key: bad})
                assert r.status_code == 422, (key, bad)
        # cross-key rules: 422 at the down key, nothing applied
        for body, down in (
            ({"infra_sharepoint_web_app_down_ms": 1000}, "infra_sharepoint_web_app_down_ms"),
            ({"infra_sharepoint_health_score_warning": 10, "infra_sharepoint_health_score_down": 9},
             "infra_sharepoint_health_score_down"),
            ({"infra_sharepoint_cert_down_days": 61}, "infra_sharepoint_cert_down_days"),
            ({"infra_sharepoint_content_db_down_gb": 100}, "infra_sharepoint_content_db_down_gb"),
        ):  # fmt: skip
            r = await admin.put("/api/settings", json=body)
            assert r.status_code == 422, body
            assert r.json()["error"]["details"][0]["loc"] == ["body", down]
        after = (await admin.get("/api/settings")).json()
        assert after["infra_sharepoint_web_app_down_ms"] == 10_000
        assert after["infra_sharepoint_health_score_warning"] == 7
        # equal is allowed; content-db red 0 = none whatever the yellow
        r = await admin.put(
            "/api/settings",
            json={"infra_sharepoint_web_app_down_ms": 2000, "infra_sharepoint_cert_down_days": 60,
                  "infra_sharepoint_content_db_warning_gb": 500,
                  "infra_sharepoint_content_db_down_gb": 0},
        )  # fmt: skip
        assert r.status_code == 200, r.text
        r = await admin.put("/api/settings", json={"infra_sharepoint_content_db_down_gb": 500})
        assert r.status_code == 200, r.text
        # the pool list (trimmed, case-insensitive duplicates once) and the status choice
        r = await admin.put(
            "/api/settings",
            json={"infra_sharepoint_app_pools_ignore": [" Pool A ", "pool a", "Pool B"],
                  "infra_sharepoint_app_pool_stopped_status": "warning",
                  "infra_sharepoint_member_auto": True},
        )  # fmt: skip
        assert r.status_code == 200, r.text
        got = (await admin.get("/api/settings")).json()
        assert got["infra_sharepoint_app_pools_ignore"] == ["Pool A", "Pool B"]
        assert got["infra_sharepoint_app_pool_stopped_status"] == "warning"
        assert got["infra_sharepoint_member_auto"] is True
        for body in ({"infra_sharepoint_app_pool_stopped_status": "off"},
                     {"infra_sharepoint_app_pools_ignore": ["x\ny"]},
                     {"infra_sharepoint_app_pools_ignore": ["p"] * 101},
                     {"infra_sharepoint_member_auto": 1}):  # fmt: skip
            assert (await admin.put("/api/settings", json=body)).status_code == 422, body
    finally:
        await admin.put(
            "/api/settings",
            json={
                **{k: v[0] for k, v in LIMITS_CONTRACT.items()},
                **FLAGS_CONTRACT,
                **OTHER_CONTRACT,
            },
        )
