"""[idea-S6] The assistant's read-only tools over the AWS inventory and the infrastructure areas
(netmon.assistant.tools_infra): each offered only while the assistant and its own feature are ON;
"which instances were added to VPC prod this week"; the changes the inventory recorded; the
vCenter VMs; a device's infrastructure status; names written by others marked untrusted."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import text

from netmon.assistant import tools, tools_infra
from netmon.assistant.tools import iso
from tests.conftest import make_device, requires_db
from tests.test_3b_tools import ALL_ON, call, gate

pytestmark = requires_db
A = "111122223333"
ON = {**ALL_ON, "cloud_inventory": True, "infra_virtualization": True, "infra_servers": True}


async def _aws(rt: Any) -> None:
    now = rt.clock.now()
    async with rt.sessionmaker() as s:
        for t in ("cloud_resource_changes", "cloud_addresses", "cloud_resources", "cloud_accounts"):
            await s.execute(text(f"DELETE FROM {t}"))  # noqa: S608 - not in the TRUNCATE list
        await s.execute(
            text(
                "INSERT INTO cloud_accounts (account_id, name, regions) VALUES (:a, 'Prod', "
                "'{eu-west-1}')"
            ),  # fmt: skip
            {"a": A},
        )
        for t, rid, vpc, name, age_days, deleted in (
            ("vpc", "vpc-1", "vpc-1", "prod", 90, None),
            ("vpc", "vpc-2", "vpc-2", "dev", 90, None),
            ("instance", "i-new", "vpc-1", "web-3", 2, None),
            ("instance", "i-old", "vpc-1", "web-1", 60, None),
            ("instance", "i-dev", "vpc-2", "dev-1", 1, None),
            ("instance", "i-gone", "vpc-1", "web-0", 3, now),
        ):
            await s.execute(
                text(
                    "INSERT INTO cloud_resources (account_id, location, type, resource_id, "
                    "network, "
                    "name, first_seen, deleted_at) VALUES (:a, 'eu-west-1', :t, :r, :v, :n, "
                    ":fs, :del)"
                ),
                {
                    "a": A,
                    "t": t,
                    "r": rid,
                    "v": vpc,
                    "n": name,
                    "fs": now - timedelta(days=age_days),
                    "del": deleted,
                },  # fmt: skip
            )
        for kind, rid, days, change in (
            ("created", "i-new", 2, {}),
            ("updated", "i-old", 1, {"state": ["running", "stopped"], "tags": [{}, {}]}),
            ("deleted", "i-gone", 0, {}),
            ("created", "i-ancient", 40, {}),
        ):
            await s.execute(
                text(
                    "INSERT INTO cloud_resource_changes (time, refresh_id, account_id, location, "
                    "type, resource_id, network, name, kind, change) VALUES (:t, 1, :a, "
                    "'eu-west-1', 'instance', :r, 'vpc-1', :r, :k, CAST(:c AS jsonb))"
                ),
                {
                    "t": now - timedelta(days=days),
                    "a": A,
                    "r": rid,
                    "k": kind,
                    "c": json.dumps(change),
                },  # fmt: skip
            )
        await s.commit()


MINE = {"list_cloud_resources", "list_cloud_changes", "list_infra_objects", "get_infra_status"}


def _offered(features: dict[str, bool]) -> set[str]:
    return {t.name for t in tools.available(tools.GateInfo(features=features))} & MINE


async def test_gates() -> None:
    assert _offered(ALL_ON) == set()
    assert _offered(ON) == MINE
    assert _offered({**ON, "assistant": False}) == set()
    # one infra area is enough for the status tool; the VM tool needs virtualization
    assert _offered({**ALL_ON, "infra_storage": True}) == {"get_infra_status"}
    assert _offered({**ALL_ON, "cloud_inventory": True}) == {
        "list_cloud_resources",
        "list_cloud_changes",
    }


async def test_agent_gate_follows_infrastructure_in_use(rt: Any, monkeypatch: Any) -> None:
    """[1.11 stage D] no area toggle any more: the agent's gate offers the infra tools while
    infrastructure is in use, and a network-only install exactly the 1.10 tools."""
    from netmon.assistant import agent
    from netmon.infra.bindings import service as svc

    monkeypatch.setitem(rt.features.values, "assistant", True)
    monkeypatch.setitem(rt.features.values, "cloud_inventory", False)
    infra = {"list_infra_objects", "get_infra_status"}
    monkeypatch.setattr(svc, "infra_in_use", lambda _rt: False)
    g = agent.gate_info(rt, {}, "ask")
    assert {t.name for t in tools.available(g)} & MINE == set()
    assert tools_infra._gate_infra(g) == "feature_off:infra"  # noqa: SLF001 - get_timeline's
    monkeypatch.setattr(svc, "infra_in_use", lambda _rt: True)
    g = agent.gate_info(rt, {}, "ask")
    assert {t.name for t in tools.available(g)} & MINE == infra
    assert tools_infra._gate_infra(g) is None  # noqa: SLF001


async def test_added_to_a_vpc_this_week(rt: Any, clean: Any) -> None:
    await _aws(rt)
    week = (rt.clock.now() - timedelta(days=7)).isoformat()
    args = {"vpc": "prod", "type": "instance", "added_since": week}
    res = await call(rt, "list_cloud_resources", args, g=gate(**ON))
    assert res.ok, res.envelope
    items = res.envelope["data"]["items"]
    assert [i["resource_id"] for i in items] == ["i-new"]  # not the old one, not dev, not deleted
    assert items[0]["vpc_name"] == "prod" and items[0]["name"] == "web-3"
    assert "name" in res.envelope["untrusted_fields"]
    # by VPC id, deleted ones included on request
    args = {"vpc": "vpc-1", "type": "instance", "include_deleted": True}
    res = await call(rt, "list_cloud_resources", args, g=gate(**ON))
    assert {i["resource_id"] for i in res.envelope["data"]["items"]} == {"i-new", "i-old", "i-gone"}
    # an unknown VPC / type
    res = await call(rt, "list_cloud_resources", {"vpc": "nope"}, g=gate(**ON))
    assert res.error == "not_found"
    res = await call(rt, "list_cloud_resources", {"type": "bucket"}, g=gate(**ON))
    assert res.error == "invalid_arguments"
    # the feature OFF: not offered
    res = await call(rt, "list_cloud_resources", {}, g=gate(**{**ON, "cloud_inventory": False}))
    assert res.error in ("feature_disabled", "unknown_tool")


async def test_cloud_changes(rt: Any, clean: Any) -> None:
    await _aws(rt)
    res = await call(rt, "list_cloud_changes", {"vpc": "prod"}, g=gate(**ON))
    assert res.ok, res.envelope
    items = res.envelope["data"]["items"]
    assert [(i["kind"], i["resource_id"]) for i in items] == [
        ("deleted", "i-gone"),
        ("updated", "i-old"),
        ("created", "i-new"),
    ]  # the default 7 days: not the 40-day-old one
    assert items[1]["fields"] == ["state", "tags"]  # names only, never the values
    assert "running" not in json.dumps(res.envelope)
    month = (rt.clock.now() - timedelta(days=30)).isoformat()
    res = await call(rt, "list_cloud_changes", {"kind": "created", "since": month}, g=gate(**ON))
    assert [i["resource_id"] for i in res.envelope["data"]["items"]] == ["i-new"]
    two = (rt.clock.now() - timedelta(days=60)).isoformat()
    res = await call(rt, "list_cloud_changes", {"since": two}, g=gate(**ON))
    assert res.error == "range_too_large"


async def _vsphere(rt: Any, c: httpx.AsyncClient) -> int:
    d = await make_device(c, name="vc01", host="vc01.example.test")
    now = rt.clock.now()
    async with rt.sessionmaker() as s:
        b = (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, resolved, resolved_digest) VALUES (:d, 'vmware_vcenter', "
                    "1, 'builtin', '{}', repeat('a', 64)) RETURNING id"
                ),
                {"d": d["id"]},
            )
        ).scalar_one()
        for ref, type_, name, attrs, cond in (
            ("host-1", "host", "esx01", {"mgmt_ip": "10.0.0.5", "power": "poweredOn"}, {}),
            ("vm-1", "vm", "sql01", {"ip": "10.0.2.20", "power": "poweredOn", "host_ref": "host-1",
                                     "guest_os": "Windows Server 2022"}, {}),
            ("vm-2", "vm", "web-1", {"power": "poweredOff", "host_ref": "host-1"},
             {"power_off_unexpected": {"since": "x"}}),
        ):  # fmt: skip
            await s.execute(
                text(
                    "INSERT INTO infra_objects (binding_id, source_device_id, type, ref, name, "
                    "attributes, conditions, first_seen, last_seen) VALUES (:b, :d, :t, :r, :n, "
                    "CAST(:a AS jsonb), CAST(:c AS jsonb), :fs, :fs)"
                ),
                {
                    "b": b,
                    "d": d["id"],
                    "t": type_,
                    "r": ref,
                    "n": name,
                    "a": json.dumps(attrs),
                    "c": json.dumps(cond),
                    "fs": now,
                },  # fmt: skip
            )
        await s.commit()
    return int(d["id"])


async def test_infra_objects(rt: Any, admin: httpx.AsyncClient) -> None:
    await _vsphere(rt, admin)
    res = await call(rt, "list_infra_objects", {}, g=gate(**ON))
    assert res.ok, res.envelope
    items = {i["name"]: i for i in res.envelope["data"]["items"]}
    assert set(items) == {"sql01", "web-1"}
    assert items["sql01"]["host"] == "esx01" and items["sql01"]["ip"] == "10.0.2.20"
    assert items["sql01"]["guest_os"] == "Windows Server 2022"
    res = await call(rt, "list_infra_objects", {"with_condition": True}, g=gate(**ON))
    got = res.envelope["data"]["items"]
    assert [i["name"] for i in got] == ["web-1"] and got[0]["conditions"] == [
        "power_off_unexpected"
    ]
    res = await call(rt, "list_infra_objects", {"type": "host"}, g=gate(**ON))
    assert [i["ip"] for i in res.envelope["data"]["items"]] == ["10.0.0.5"]


async def test_infra_status(rt: Any, admin: httpx.AsyncClient) -> None:
    d = await make_device(admin, name="SQL01", host="sql01.example.test")
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO template_bindings (device_id, template_id, template_version, "
                "template_source, resolved, resolved_digest) VALUES (:d, 'windows_server', "
                "2, 'builtin', '{}', repeat('b', 64))"
            ),
            {"d": d["id"]},
        )
        await s.execute(
            text(
                "INSERT INTO infra_collection_state (device_id, source, state, last_attempt_at, "
                "error_class, error, auth_failures) VALUES (:d, 'winrm', 'failed', now(), "
                "'auth', 'Access is denied', 2)"
            ),
            {"d": d["id"]},
        )
        await s.execute(
            text(
                "INSERT INTO infra_winrm_hosts (device_id, os_caption, privilege_state) "
                "VALUES (:d, 'Microsoft Windows Server 2022', 'read_only')"
            ),  # fmt: skip
            {"d": d["id"]},
        )
        await s.commit()
    res = await call(rt, "get_infra_status", {"device_id": d["id"]}, g=gate(**ON))
    assert res.ok, res.envelope
    data = res.envelope["data"]
    assert data["bindings"][0]["template"] == "windows_server"
    assert data["bindings"][0]["changed_since"] is True  # applied within the last 24 h
    assert data["collection"][0]["state"] == "failed"
    assert data["collection"][0]["auth_failures"] == 2
    assert data["windows"]["privileges"] == "read_only"
    assert "error" in res.envelope["untrusted_fields"]
    res = await call(rt, "get_infra_status", {"device_id": 999999}, g=gate(**ON))
    assert res.error == "not_found"


async def test_timeline_of_an_infra_device_carries_templates_and_collection(
    rt: Any, admin: httpx.AsyncClient
) -> None:
    """[1.10.0 real-AWS test] "what changed on dc-test since yesterday": the templates and the
    collection state come with get_timeline's first answer (they needed a follow-up); a network
    device, or every infra area OFF, answers exactly as before."""
    d = await make_device(admin, name="dc-test", host="dc-test.example.test")
    plain = await make_device(admin, name="sw-1", host="192.0.2.10")
    async with rt.sessionmaker() as s:
        await s.execute(
            text(
                "INSERT INTO template_bindings (device_id, template_id, template_version, "
                "template_source, resolved, resolved_digest) VALUES (:d, 'windows_server', "
                "3, 'builtin', '{}', repeat('c', 64))"
            ),
            {"d": d["id"]},
        )
        await s.execute(
            text(
                "INSERT INTO infra_collection_state (device_id, source, state, last_attempt_at, "
                "last_success_at, auth_failures) VALUES (:d, 'winrm', 'ok', now(), now(), 0)"
            ),
            {"d": d["id"]},
        )
        await s.commit()
    since = (rt.clock.now() - timedelta(days=1)).isoformat()
    args = {"device_id": d["id"], "since": since}
    res = await call(rt, "get_timeline", args, g=gate(**ON))
    assert res.ok, res.envelope
    infra = res.envelope["data"]["infra"]
    (b,) = infra["bindings"]
    assert (b["template"], b["version"], b["paused"], b["changed_since"]) == (
        "windows_server", 3, False, True,
    )  # fmt: skip
    (c,) = infra["collection"]
    assert (c["source"], c["state"], c["auth_failures"]) == ("winrm", "ok", 0)
    assert c["last_success_at"] is not None and infra["windows"] is None
    assert {"error", "os"} <= set(res.envelope["untrusted_fields"])
    # the same as get_infra_status for the same range
    st = await call(rt, "get_infra_status", args, g=gate(**ON))
    assert st.envelope["data"]["bindings"] == infra["bindings"]
    assert st.envelope["data"]["collection"] == infra["collection"]
    # a network device: no `infra` part
    res = await call(rt, "get_timeline", {"device_id": plain["id"]}, g=gate(**ON))
    assert res.ok and "infra" not in res.envelope["data"]
    # every infra area OFF: no `infra` part, the answer as before
    off = {k: v for k, v in ON.items() if not k.startswith("infra_")}
    res = await call(rt, "get_timeline", args, g=gate(**off))
    assert res.ok and set(res.envelope["data"]) == {"device_ref", "since", "until", "items"}


async def _bind(s: Any, device_id: int, template: str, sources: list[str], paused: bool) -> int:
    snap = {"queries": [{"id": f"q{i}", "source": src} for i, src in enumerate(sources)]}
    return int(
        (
            await s.execute(
                text(
                    "INSERT INTO template_bindings (device_id, template_id, template_version, "
                    "template_source, instance_key, resolved, resolved_digest, state) VALUES "
                    "(:d, :t, 1, 'builtin', :t, CAST(:r AS jsonb), repeat('d', 64), :st) "
                    "RETURNING id"
                ),
                {
                    "d": device_id,
                    "t": template,
                    "r": json.dumps(snap),
                    "st": "paused" if paused else "active",
                },
            )
        ).scalar_one()
    )


async def _state(s: Any, device_id: int, source: str, state: str, last_ok: Any, **kw: Any) -> None:
    await s.execute(
        text(
            "INSERT INTO infra_collection_state (device_id, source, state, last_attempt_at, "
            "last_success_at, error_class, error, auth_failures, backoff_until) VALUES (:d, :s, "
            ":st, :t, :ok, :cls, :err, 0, :bo)"
        ),
        {
            "d": device_id,
            "s": source,
            "st": state,
            "t": kw.get("attempt", last_ok),
            "ok": last_ok,
            "cls": kw.get("cls"),
            "err": kw.get("err"),
            "bo": kw.get("backoff"),
        },
    )


async def test_timeline_states_the_collection_status(rt: Any, admin: httpx.AsyncClient) -> None:
    """[1.10 NET-252] "what changed on server X": the timeline says explicitly whether the server
    is collected: collecting / stale since T / failing with the reason code / not collected
    (paused, not yet), per source and overall; never the collector's error text."""
    from netmon.models import Sensor

    now = rt.clock.now()
    srv = await make_device(admin, name="app-srv", host="app-srv.example.test")
    old = await make_device(admin, name="old-srv", host="old-srv.example.test")
    new = await make_device(admin, name="new-srv", host="new-srv.example.test")
    secret = "password=hunter2 rejected"
    async with rt.sessionmaker() as s:
        b1 = await _bind(s, srv["id"], "windows_server", ["winrm"], False)
        await _bind(s, srv["id"], "sql_server", ["db"], False)
        await _bind(s, srv["id"], "iis", ["http_api"], True)  # paused
        b_old = await _bind(s, old["id"], "windows_server", ["winrm"], False)
        await _bind(s, new["id"], "windows_server", ["winrm"], False)
        for dev, b in ((srv["id"], b1), (old["id"], b_old)):
            s.add(
                Sensor(
                    device_id=dev, name="CPU", type="ping", config={"binding_id": b}, interval_s=60
                )
            )
        await _state(s, srv["id"], "winrm", "ok", now - timedelta(minutes=2))
        await _state(
            s,
            srv["id"],
            "db",
            "backoff",
            now - timedelta(hours=3),
            cls="auth_failed",
            err=secret,
            backoff=now + timedelta(minutes=30),
        )
        await _state(s, srv["id"], "http_api", "ok", now - timedelta(days=2))
        # last success 11 minutes ago, sensors every 60 s: stale (after max(3 x 60 s, 10 min))
        await _state(s, old["id"], "winrm", "ok", now - timedelta(minutes=11), attempt=now)
        await s.commit()
    since = (now - timedelta(days=1)).isoformat()

    async def status(device_id: int) -> dict[str, Any]:
        res = await call(rt, "get_timeline", {"device_id": device_id, "since": since}, g=gate(**ON))
        assert res.ok, res.envelope
        assert secret not in json.dumps(res.envelope["data"]["infra"]["collection_status"])
        assert "collection_status.line" in res.envelope["data"]["infra"]["note"]
        return res.envelope["data"]["infra"]["collection_status"]

    cs = await status(srv["id"])
    by = {x["source"]: x for x in cs["sources"]}
    assert cs["status"] == "failing"
    assert by["winrm"]["status"] == "collecting" and by["winrm"]["stale_after_s"] == 600
    assert (by["db"]["status"], by["db"]["reason"]) == ("failing", "auth_failed")
    assert by["db"]["since"] == iso(now - timedelta(hours=3))
    assert by["db"]["paused_until"] == iso(now + timedelta(minutes=30))
    assert (by["http_api"]["status"], by["http_api"]["reason"]) == ("not_collected", "paused")
    assert cs["line"].startswith("Collection status: ")
    assert "db failing (auth_failed; last success " in cs["line"]
    assert "http_api not collected (paused)" in cs["line"]
    assert "winrm collecting (last success " in cs["line"]
    cs = await status(old["id"])
    assert cs["status"] == "stale"
    assert cs["line"] == (
        f"Collection status: winrm stale since {iso(now - timedelta(minutes=11))}."
    )
    cs = await status(new["id"])  # bound, never collected
    assert cs["status"] == "not_collected"
    assert cs["line"] == "Collection status: winrm not collected (not_collected_yet)."
    # get_infra_status carries the same
    st = await call(rt, "get_infra_status", {"device_id": old["id"], "since": since}, g=gate(**ON))
    assert st.envelope["data"]["collection_status"]["status"] == "stale"


async def test_limits_are_settings_defaults_unchanged_changed_value_applies(
    rt: Any, clean: Any, admin: httpx.AsyncClient
) -> None:
    """[1.10.0] No fixed ceiling: the rows and the longest range are ceilings settings (the former
    constants as defaults); a changed value applies; out of range is a 422; the model's `limit`
    above the setting is cut to it and the answer marked truncated."""
    from netmon.assistant import tools_infra
    from netmon.services import ceilings

    keys = {
        "assistant_infra_cloud_max": 100,
        "assistant_infra_changes_max": 200,
        "assistant_infra_changes_days": 31,
        "assistant_infra_objects_max": 100,
    }
    got = (await admin.get("/api/settings")).json()
    assert {k: got[k] for k in keys} == keys == {k: ceilings.DEFAULTS[k] for k in keys}
    for key in keys:
        for bad in (0, 10_000_001):
            r = await admin.put("/api/settings", json={key: bad})
            assert r.status_code == 422, (key, bad)
    # the argument's own bound is the settings' highest value (not a fixed 100 / 200)
    assert tools_infra.CloudResourcesArgs(limit=1000).limit == 1000
    await _aws(rt)
    res = await call(rt, "list_cloud_resources", {"type": "instance"}, g=gate(**ON))
    assert res.ok and len(res.envelope["data"]["items"]) == 3  # defaults: as before
    try:
        r = await admin.put(
            "/api/settings",
            json={
                "assistant_infra_cloud_max": 2,
                "assistant_infra_changes_max": 1,
                "assistant_infra_changes_days": 90,
            },
        )
        assert r.status_code == 200, r.text
        res = await call(
            rt, "list_cloud_resources", {"type": "instance", "limit": 50}, g=gate(**ON)
        )
        assert len(res.envelope["data"]["items"]) == 2 and res.truncated
        two = (rt.clock.now() - timedelta(days=60)).isoformat()
        res = await call(rt, "list_cloud_changes", {"since": two}, g=gate(**ON))
        assert res.ok, res.envelope  # 60 days now allowed
        assert len(res.envelope["data"]["items"]) == 1 and res.truncated
        r = await admin.put("/api/settings", json={"assistant_infra_changes_days": 3})
        assert r.status_code == 200
        res = await call(rt, "list_cloud_changes", {}, g=gate(**ON))  # default 7 days → 3
        assert res.ok, res.envelope
        five = (rt.clock.now() - timedelta(days=5)).isoformat()
        res = await call(rt, "list_cloud_changes", {"since": five}, g=gate(**ON))
        assert res.error == "range_too_large"
    finally:
        await admin.put("/api/settings", json=keys)
