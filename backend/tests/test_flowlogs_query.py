"""[1.10.0] part 2: the flows API in cloud scope (api.md "[4] Flows API: cloud scope") and the
device scope unchanged: device responses byte-identical before / after cloud data and the
`cloud_traffic` toggle; cloud filters, the action split, breakdowns (with the unresolved
marker), group=cidr, ENI series, names `partial` on a lookup timeout, the feature gates."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any

import httpx
import pytest

from netmon.aws.flowlogs import names as nm
from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import (
    ACCT,
    FL,
    REGION,
    A,
    B,
    build,
    execute,
    feats,
    insert_source,
    poll,
    put,
    scalar,
)

pytestmark = requires_db
VPC = "vpc-0a1b2c3d4e5f67890"
SUB = "subnet-0123456789abcdef0"
DEVICE_PATHS = (
    "/api/flows/top/talkers",
    "/api/flows/top/applications",
    "/api/flows/top/conversations",
    "/api/flows/interfaces",
    "/api/flows/series",
    "/api/flows/exporters",
)
TALKERS_KEYS = {"since", "until", "source", "total_bytes", "items", "other_bytes"}
TALKER_ITEM_KEYS = {
    "key",
    "label",
    "ip",
    "hostname",
    "device_id",
    "bytes",
    "packets",
    "flows",
    "share",
}


async def _device(rt: Runtime) -> tuple[int, str, str]:
    await execute(
        rt,
        "INSERT INTO flow_exporters (address, state, first_seen, last_seen) "
        "VALUES ('10.5.5.5', 'accepted', now(), now())",
    )
    eid = int(await scalar(rt, "SELECT id FROM flow_exporters WHERE address = '10.5.5.5'"))
    t = rt.clock.now().replace(second=0, microsecond=0) - timedelta(minutes=10)
    for sql in (
        "INSERT INTO flow_host_1m VALUES (:t, :e, '10.5.0.1', 'src', false, 1000, 10, 1)",
        "INSERT INTO flow_app_1m VALUES (:t, :e, 6, 443, 1000, 10, 1)",
        "INSERT INTO flow_if_1m VALUES (:t, :e, 3, 'in', 1000, 10, 1)",
        "INSERT INTO flow_conv_1m VALUES (:t, :e, 3, 0, '10.5.0.1', '10.5.0.9', 6, 0, 443, false, "
        "1000, 10, 1)",
    ):
        await execute(rt, sql, t=t, e=eid)
    until = rt.clock.now().replace(second=0, microsecond=0)
    return eid, (until - timedelta(hours=1)).isoformat(), until.isoformat()


async def _device_answers(c: httpx.AsyncClient, since: str, until: str) -> dict[str, str]:
    out = {}
    for p in DEVICE_PATHS:
        r = await c.get(
            p, params={"since": since, "until": until} if "exporters" not in p else None
        )
        assert r.status_code == 200, (p, r.text)
        out[p] = r.text
    return out


async def _cloud_data(rt: Runtime, mock: Any) -> int:
    t = rt.clock.now() - timedelta(minutes=20)
    ts = int(t.timestamp())
    lines = [
        build.v5(VPC, SUB, A, "10.0.1.10", "10.0.2.20", 51000, 443, 1000, ts, ts, "egress"),
        build.v5(VPC, SUB, B, "10.0.1.10", "10.0.2.20", 51000, 443, 1000, ts, ts, "ingress"),
        build.v5(
            VPC, SUB, B, "198.51.100.7", "10.0.2.20", 40000, 22, 60, ts, ts, "ingress", "REJECT"
        ),
        build.v5(
            VPC, SUB, B, "10.0.1.10", "10.0.2.20", 52000, 5432, 120, ts, ts, "ingress", "REJECT"
        ),
    ]
    put(mock, build.key("central/", ACCT, REGION, FL, t), build.obj(lines, build.CUSTOM_V5))
    # a v2 object of another flow log: no vpc-id → the source's "VPC unknown" exporter
    put(
        mock,
        build.key("central/", ACCT, REGION, "fl-0ddddddddddddddd1", t),
        build.obj(
            [build.v2("eni-0ccccccccccccccc1", "10.9.0.1", "10.9.0.2", 1, 53, 17, 1, 33, ts, ts)]
        ),
    )
    sid = await insert_source(rt)
    # A's and B's addresses known (as the lookup / earlier learning would give)
    for eni, ip in ((A, "10.0.1.10"), (B, "10.0.2.20")):
        await execute(
            rt,
            "INSERT INTO cloud_addresses (traffic_key, ip, interface_id, origin, last_seen) "
            "VALUES (:ck, CAST(:ip AS inet), :eni, 'lookup', now())",
            ck=f"aws:{ACCT}:{REGION}:{VPC}",
            ip=ip,
            eni=eni,
        )
    out = await poll(rt, sid)
    assert out["ok"], out
    return sid


async def test_device_scope_unchanged_and_cloud_views(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    await feats(admin, flows=True)
    _, since, until = await _device(rt)
    before = await _device_answers(admin, since, until)
    talk = json.loads(before["/api/flows/top/talkers"])
    assert set(talk) == TALKERS_KEYS and set(talk["items"][0]) == TALKER_ITEM_KEYS
    assert [e["address"] for e in json.loads(before["/api/flows/exporters"])["items"]] == [
        "10.5.5.5"
    ]
    await feats(admin, cloud_traffic=True)
    sid = await _cloud_data(rt, mock)
    after = await _device_answers(admin, since, until)
    assert after == before  # byte-identical with cloud data present and the feature ON
    # cloud filters with scope=device → 422
    r = await admin.get("/api/flows/top/talkers", params={"vpc_id": VPC})
    assert r.status_code == 422
    rng = {"since": since, "until": until, "scope": "cloud"}
    # action split (accept default)
    acc = (
        await admin.get("/api/flows/top/talkers", params={**rng, "vpc_id": VPC, "side": "src"})
    ).json()
    assert acc["scope"] == "cloud" and acc["names"] == "ids" and acc["degraded"] == []
    assert acc["total_bytes"] == 1000  # the ingress twin at B is not counted twice
    rej = (
        await admin.get(
            "/api/flows/top/talkers",
            params={**rng, "vpc_id": VPC, "action": "reject", "side": "src"},
        )
    ).json()
    assert rej["total_bytes"] == 180
    items = {i["key"]: i for i in rej["items"]}
    assert items["10.0.1.10"]["eni_id"] == A and items["10.0.1.10"]["bytes"] == 120
    assert items["198.51.100.7"]["eni_id"] is None and items["198.51.100.7"]["group_kind"] == "ip"
    # group=cidr: a named block wins, else /16 for private, else Internet
    await admin.put(
        "/api/settings",
        json={"cloud_traffic_cidr_blocks": [{"name": "app tier", "cidr": "10.0.1.0/24"}]},
    )
    g = (
        await admin.get(
            "/api/flows/top/talkers",
            params={**rng, "action": "all", "group": "cidr", "side": "src"},
        )
    ).json()
    kinds = {i["key"]: i["group_kind"] for i in g["items"]}
    assert kinds["10.0.1.0/24"] == "named_cidr" and kinds["internet"] == "internet"
    assert kinds["10.9.0.0/16"] == "cidr"
    ge = (
        await admin.get(
            "/api/flows/top/talkers", params={**rng, "vpc_id": VPC, "group": "eni", "action": "all"}
        )
    ).json()
    assert {i["key"] for i in ge["items"]} >= {A, B, "outside"}
    # ENI: tops from conversations, series labelled for the ENI
    ca = (
        await admin.get(
            "/api/flows/top/applications", params={**rng, "eni_id": B, "action": "reject"}
        )
    ).json()
    assert {(i["port"], i["bytes"]) for i in ca["items"]} == {(22, 60), (5432, 120)}
    se = (await admin.get("/api/flows/series", params={**rng, "eni_id": B})).json()
    assert se["interface"]["eni_id"] == B and se["interface"]["speed_bps"] is None
    assert {s["label"] for s in se["series"]} == {"sent by the ENI", "received by the ENI"}
    conv = (
        await admin.get(
            "/api/flows/top/conversations", params={**rng, "vpc_id": VPC, "action": "reject"}
        )
    ).json()
    assert {(i["in_eni"], i["out_eni"]) for i in conv["items"]} == {(None, B), (A, B)}
    # breakdowns: called without scope=cloud, with action / filters
    bv = (
        await admin.get(
            "/api/flows/cloud/breakdown", params={"by": "vpc", "since": since, "until": until}
        )
    ).json()
    rows = {i["key"]: i for i in bv["items"]}
    assert rows[VPC]["accept_bytes"] == 1000 and rows[VPC]["reject_bytes"] == 180
    assert rows[VPC]["unresolved"] is False
    un = rows[f"unresolved:{sid}"]
    assert un["unresolved"] is True and un["source_id"] == sid
    assert un["label"] == "VPC unknown (source central-logs)" and un["accept_bytes"] == 33
    be = (
        await admin.get(
            "/api/flows/cloud/breakdown",
            params={"by": "eni", "since": since, "until": until, "vpc_id": VPC},
        )
    ).json()
    eb = {i["key"]: i for i in be["items"]}
    assert eb[A]["sent_bytes"] == 1000 + 120 and eb[B]["received_bytes"] == 1000 + 180
    ba = (
        await admin.get(
            "/api/flows/cloud/breakdown",
            params={"by": "action", "since": since, "until": until, "action": "reject"},
        )
    ).json()
    assert [i["key"] for i in ba["items"]] == ["reject"]
    # entities and the unresolved filter
    ents = (await admin.get("/api/flows/cloud/entities", params={"kind": "vpc"})).json()
    ids = {e["id"]: e for e in ents["items"]}
    assert ids[VPC]["unresolved"] is False and ids[f"unresolved:{sid}"]["unresolved"] is True
    uq = (
        await admin.get("/api/flows/top/talkers", params={**rng, "vpc_id": f"unresolved:{sid}"})
    ).json()
    assert uq["total_bytes"] == 66  # src + dst sides of the one record
    enis = (
        await admin.get("/api/flows/cloud/entities", params={"kind": "eni", "vpc_id": VPC})
    ).json()
    assert {e["id"] for e in enis["items"]} == {A, B}
    st = (await admin.get("/api/flows/cloud/status")).json()
    assert st["names"] == "ids" and st["sources"][0]["name"] == "central-logs"
    assert "bucket" not in json.dumps(st["sources"])
    # cloud exporters: listed by kind, PATCH / DELETE refused
    ex = (await admin.get("/api/flows/exporters", params={"kind": "cloud_network"})).json()["items"]
    assert {e["action"] for e in ex} == {"accept", "reject"} and ex[0]["address"] is None
    assert (
        await admin.patch(f"/api/flows/exporters/{ex[0]['id']}", json={"state": "ignored"})
    ).status_code == 409
    assert (await admin.delete(f"/api/flows/exporters/{ex[0]['id']}")).status_code == 409
    # flows OFF, cloud_traffic ON: device scope 409 (flows), cloud scope served
    await feats(admin, flows=False)
    r = await admin.get("/api/flows/top/talkers")
    assert r.status_code == 409 and r.json()["error"]["details"] == [{"feature": "flows"}]
    assert (await admin.get("/api/flows/top/talkers", params=rng)).status_code == 200


class _Slow:
    def available(self) -> bool:
        return True

    async def names(self, ids: Any) -> dict[str, str]:
        await asyncio.sleep(5)
        return {}

    async def resolve_enis(self, ids: Any) -> dict[str, Any]:
        return {}

    async def resolve_ips(self, ips: Any, **kw: Any) -> dict[Any, Any]:
        return {}


class _Fast(_Slow):
    async def names(self, ids: Any) -> dict[str, str]:
        return {i: f"name-{i}" for i in ids}


@pytest.mark.parametrize(("lookup", "state"), [(_Slow(), "partial"), (_Fast(), "inventory")])
async def test_names_time_boxed(
    rt: Runtime,
    admin: httpx.AsyncClient,
    fl_env: Any,
    monkeypatch: pytest.MonkeyPatch,
    lookup: Any,
    state: str,
) -> None:
    await feats(admin, cloud_traffic=True)
    await _cloud_data(rt, fl_env["mock"])
    monkeypatch.setattr(nm, "lookup_for", lambda rt: lookup)
    r = await admin.get("/api/flows/cloud/breakdown", params={"by": "vpc"})
    assert r.status_code == 200 and r.json()["names"] == state
    if state == "inventory":
        assert {i["name"] for i in r.json()["items"] if not i["unresolved"]} == {f"name-{VPC}"}


def test_lookup_for_flow_only() -> None:
    class Rt:
        features = None

    assert not nm.lookup_for(Rt()).available()


async def test_breakdown_by_source_attributes_only_unresolved_exporters(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """`by=source` (api.md "GET /api/flows/cloud/breakdown"): a VPC exporter is shared by every
    source whose records went to that VPC (§ 15.2.9: one exporter pair per VPC, not per source),
    so its bytes cannot be split by source without double counting. Only a source's own
    "VPC unknown" (unresolved) exporters are attributed to it; the VPC traffic is absent from
    `by=source` (its `total_bytes` is the unresolved traffic only). The `source_id` FILTER is a
    different thing: the source's unresolved exporters plus the VPCs its records went to."""
    mock = fl_env["mock"]
    await feats(admin, cloud_traffic=True)
    t = rt.clock.now() - timedelta(minutes=20)
    ts = int(t.timestamp())
    other_fl = "fl-0ddddddddddddddd1"
    for prefix, vpc_bytes, unres_bytes, eni in (
        ("central/", 1000, 33, "eni-0ccccccccccccccc1"),
        ("other/", 500, 44, "eni-0ccccccccccccccc2"),
    ):
        put(
            mock,
            build.key(prefix, ACCT, REGION, FL, t),
            build.obj(
                [
                    build.v5(
                        VPC,
                        SUB,
                        A,
                        "10.0.1.10",
                        "198.51.100.7",
                        51000,
                        443,
                        vpc_bytes,
                        ts,
                        ts,
                        "egress",
                    )
                ],
                build.CUSTOM_V5,
            ),
        )
        # v2 without vpc-id, no DescribeFlowLogs, no inventory: the source's "VPC unknown"
        put(
            mock,
            build.key(prefix, ACCT, REGION, other_fl, t),
            build.obj([build.v2(eni, "10.9.0.1", "10.9.0.2", 1, 53, 17, 1, unres_bytes, ts, ts)]),
        )
    s1 = await insert_source(rt)
    s2 = await insert_source(rt, name="other-logs", prefix="other/")
    for sid in (s1, s2):
        out = await poll(rt, sid)
        assert out["ok"], out
    rng = {
        "since": (t - timedelta(hours=1)).isoformat(),
        "until": (t + timedelta(hours=1)).isoformat(),
    }
    bs = (await admin.get("/api/flows/cloud/breakdown", params={**rng, "by": "source"})).json()
    assert bs["by"] == "source" and bs["total_bytes"] == 33 + 44
    got = {i["key"]: i for i in bs["items"]}
    assert set(got) == {str(s1), str(s2)}
    assert got[str(s1)]["accept_bytes"] == 33 and got[str(s1)]["source_id"] == s1
    assert got[str(s1)]["label"] == "central-logs" and got[str(s1)]["unresolved"] is False
    assert got[str(s2)]["accept_bytes"] == 44 and got[str(s2)]["label"] == "other-logs"
    # the VPC's 1500 bytes are in by=vpc (once), never split across the two sources
    bv = (await admin.get("/api/flows/cloud/breakdown", params={**rng, "by": "vpc"})).json()
    vrows = {i["key"]: i["accept_bytes"] for i in bv["items"]}
    assert vrows == {VPC: 1500, f"unresolved:{s1}": 33, f"unresolved:{s2}": 44}
    assert bv["total_bytes"] == 1500 + 33 + 44
    # the source_id filter: the source's unresolved exporter AND the (shared) VPC exporter
    f1 = (
        await admin.get("/api/flows/cloud/breakdown", params={**rng, "by": "vpc", "source_id": s1})
    ).json()
    assert {i["key"]: i["accept_bytes"] for i in f1["items"]} == {
        VPC: 1500,
        f"unresolved:{s1}": 33,
    }
    # by=source with the filter: that source's unresolved row only
    fs = (
        await admin.get(
            "/api/flows/cloud/breakdown", params={**rng, "by": "source", "source_id": s2}
        )
    ).json()
    assert [(i["key"], i["accept_bytes"]) for i in fs["items"]] == [(str(s2), 44)]


async def test_cloud_conversation_keys_are_unique_per_exporter(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    """Two VPC exporters with the same if_index and 5-tuple are two rows with two keys (the
    frontend keys its table rows by `key`)."""
    await feats(admin, cloud_traffic=True)
    t = rt.clock.now().replace(second=0, microsecond=0) - timedelta(minutes=10)
    for vpc in ("vpc-0a0000000000000a1", "vpc-0a0000000000000a2"):
        ck = f"aws:{ACCT}:{REGION}:{vpc}"
        await execute(
            rt,
            "INSERT INTO flow_exporters (address, provider, kind, ext_key, cloud_key, action, "
            "account_id, "
            "region, vpc_id, state, protocols, sampling_seen, first_seen, last_seen) VALUES "
            "(NULL, 'aws', 'cloud_network', :e, :ck, 'accept', :a, :r, :v, 'accepted', "
            "ARRAY['vpc_flow_log'], "
            "1, now(), now())",
            e=f"{ck}:accept",
            ck=ck,
            a=ACCT,
            r=REGION,
            v=vpc,
        )
        eid = int(await scalar(rt, "SELECT id FROM flow_exporters WHERE cloud_key = :ck", ck=ck))
        await execute(
            rt,
            "INSERT INTO flow_conv_1m VALUES (:t, :e, 1, 0, '10.0.1.10', '10.0.2.20', 6, 51000, "
            "443, false, 1000, 10, 1)",
            t=t,
            e=eid,
        )
    until = rt.clock.now().replace(second=0, microsecond=0) + timedelta(minutes=1)
    r = await admin.get(
        "/api/flows/top/conversations",
        params={
            "scope": "cloud",
            "since": (until - timedelta(hours=1)).isoformat(),
            "until": until.isoformat(),
        },
    )
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert len(items) == 2
    assert len({i["key"] for i in items}) == 2
