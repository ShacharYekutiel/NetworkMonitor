"""[1.10.0] part 2: `/api/cloud/traffic/*` (1.10 `/api/aws/flowlogs/*`) (api.md § "[1.10.0] Phase
4, part 2"): CRUD,
validation, 409 while OFF, the Test (steps, hints, test_id) and `test_required`, Discover,
policies, audit, connections `used_by`, and no secret / ExternalId in any response or audit row."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx

from netmon.runtime import Runtime
from tests.conftest import requires_db
from tests.flowlogs_helpers import (
    ACCT,
    BUCKET,
    CWL_SOURCE,
    FL,
    REGION,
    S3_SOURCE,
    build,
    feats,
    forbidden,
    put,
    rows,
)
from tests.p4_aws import BEDROCK_ROLE, EXT_ID, STATIC_ARN, trust_model

pytestmark = requires_db


def _objects(rt: Runtime, mock: Any) -> None:
    t = rt.clock.now() - timedelta(minutes=20)
    ts = int(t.timestamp())
    put(
        mock,
        build.key("central/", ACCT, REGION, FL, t),
        build.obj(
            [build.v2("eni-0aaaaaaaaaaaaaaaa", "10.0.1.10", "10.0.2.20", 1, 443, 6, 1, 99, ts, ts)]
        ),
    )


def _flowlogs(mock: Any) -> None:
    mock.state.ec2["flow_logs"] = [
        {
            "FlowLogId": FL,
            "ResourceId": "vpc-0a1b2c3d4e5f67890",
            "LogDestinationType": "s3",
            "LogDestination": f"arn:aws:s3:::{BUCKET}/central/",
            "LogFormat": "${version} ${account-id} ${interface-id} ${srcaddr} ${dstaddr} "
            "${srcport} ${dstport} ${protocol} ${packets} ${bytes} ${start} ${end} ${action} "
            "${log-status}",
            "FlowLogStatus": "ACTIVE",
            "TrafficType": "ALL",
            "MaxAggregationInterval": 600,
            "FileFormat": "plain-text",
            "HiveCompatiblePartitions": False,
            "PerHourPartition": False,
        },
        {
            "FlowLogId": "fl-0bbbbbbbbbbbbbbb1",
            "ResourceId": "tgw-attach-0123456789abcdef0",
            "LogDestinationType": "s3",
            "LogDestination": f"arn:aws:s3:::{BUCKET}/tgw/",
            "LogFormat": "${version}",
            "FlowLogStatus": "ACTIVE",
        },
        {
            "FlowLogId": "fl-0ccccccccccccccc1",
            "ResourceId": "vpc-0ccccccccccccccc1",
            "LogDestinationType": "s3",
            "LogDestination": f"arn:aws:s3:::{BUCKET}/pq/",
            "LogFormat": "${version}",
            "FlowLogStatus": "ACTIVE",
            "FileFormat": "parquet",
        },
    ]


async def test_off_409_and_no_aws_call(rt: Runtime, admin: httpx.AsyncClient, fl_env: Any) -> None:
    mock = fl_env["mock"]
    n = len(mock.state.log)
    for method, path in (
        ("GET", "/api/cloud/traffic/sources"),
        ("POST", "/api/cloud/test"),
        ("POST", "/api/cloud/traffic/discover"),
        ("POST", "/api/cloud/policy"),
        ("GET", "/api/flows/cloud/status"),
        ("GET", "/api/flows/top/talkers?scope=cloud"),
    ):
        body = {"/api/cloud/test": {"target": "traffic_source"},
                "/api/cloud/policy": {"for": "traffic_source"}}.get(path, {})  # fmt: skip
        r = await admin.request(method, path, json=body if method == "POST" else None)
        assert r.status_code == 409, (path, r.text)
        assert r.json()["error"]["details"] == [{"feature": "cloud_traffic"}]
    assert len(mock.state.log) == n


async def test_crud_test_required_and_secrets(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    await feats(admin, audit=True, cloud_traffic=True)
    _objects(rt, mock)
    _flowlogs(mock)
    trust_model(mock, caller=STATIC_ARN, require_source_identity=None)
    access = {"mode": "assume_role", "role_arn": BEDROCK_ROLE, "external_id": EXT_ID}
    body = {**S3_SOURCE, "access": access, "enabled": True}
    # validation
    bad = await admin.post(
        "/api/cloud/traffic/sources",
        json={**body, "prefix": "central/AWSLogs/", "bucket_owner": "12"},
    )
    assert bad.status_code == 422
    locs = {e["loc"][-1] for e in bad.json()["error"]["details"]}
    assert {"prefix", "bucket_owner"} <= locs
    r = await admin.post("/api/cloud/traffic/sources", json={**body, "lookback_h": 47})
    assert r.status_code == 422 and "flow_minute_retention_hours" in r.text
    # enabled without a Test
    r = await admin.post("/api/cloud/traffic/sources", json=body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "test_required"
    assert r.json()["error"]["details"] == [{"source_id": None, "reason": "enable"}]
    # the Test of the draft
    t = await admin.post(
        "/api/cloud/test", json={"target": "traffic_source", "source_id": None, "source": body}
    )
    assert t.status_code == 200, t.text
    res = t.json()
    assert res["ok"], res
    steps = [s["step"] for s in res["steps"]]
    assert steps[:1] == ["config"] and steps[-3:] == ["list", "read", "parse"]
    assert "hop" in steps and "describe_flow_logs" in steps
    assert res["detected"]["layout"] == "plain" and res["detected"]["sample"]["records"] == 1
    assert res["detected"]["flow_logs"][0]["level"] == "vpc"
    r = await admin.post("/api/cloud/traffic/sources", json={**body, "test_id": res["test_id"]})
    assert r.status_code == 201, r.text
    src = r.json()
    assert src["health"] == "ok" and src["access"]["external_id"] == EXT_ID
    assert src["connection"]["is_default"] is True
    # the draft Test's last_test / detected are kept with the saved source (non-secret)
    assert src["last_test"]["ok"] is True and src["last_test"]["error_code"] is None
    assert src["last_test"]["arn"] and src["last_test"]["by"]
    assert src["detected"]["layout"] == "plain" and "sample" not in src["detected"]
    assert EXT_ID not in json.dumps(src["last_test"]) + json.dumps(src["detected"])
    assert rt.aws.tests.memo(res["test_id"]) is None  # consumed with the test_id
    sid = src["id"]
    # duplicate name
    r = await admin.post("/api/cloud/traffic/sources", json={**body, "enabled": False})
    assert r.status_code == 409
    # PATCH a bound field of an enabled source → test_required (changed); disabling is free
    r = await admin.patch(f"/api/cloud/traffic/sources/{sid}", json={"prefix": "other/"})
    assert r.status_code == 422 and r.json()["error"]["details"][0]["reason"] == "changed"
    r = await admin.patch(
        f"/api/cloud/traffic/sources/{sid}", json={"enabled": False, "lookback_h": 3}
    )
    assert r.status_code == 200 and r.json()["health"] == "disabled"
    r = await admin.post(f"/api/cloud/traffic/sources/{sid}/poll")
    assert r.status_code == 202 and r.json() == {"queued": False, "reason": "disabled"}
    # policies of the saved source (reader = the hop role)
    p = (
        await admin.post("/api/cloud/policy", json={"for": "traffic_source", "source_id": sid})
    ).json()
    assert p["reader_policy"]["Statement"][0]["Resource"] == f"arn:aws:s3:::{BUCKET}"
    assert p["bucket_policy"] is None or p["bucket_policy"]["Statement"][0]["Principal"]
    assert p["hop_caller_policy"] is not None
    # connections: used_by lists the source; delete refused
    conn = (await admin.get(f"/api/cloud/connections/{fl_env['conn']['id']}")).json()
    assert {
        "kind": "flowlog_source",
        "id": sid,
        "name": "central-logs",
        "access_mode": "assume_role",
    } in conn["used_by"]
    r = await admin.delete(f"/api/cloud/connections/{fl_env['conn']['id']}")
    assert r.status_code == 409
    # no ExternalId in audit rows, no secret anywhere
    audit = await rows(
        rt,
        "SELECT action, row_to_json(a)::text AS j FROM audit_log a "
        "WHERE action LIKE 'aws_flowlog_source.%'",
    )
    actions = {a.action for a in audit}
    assert {
        "aws_flowlog_source.create",
        "aws_flowlog_source.test",
        "aws_flowlog_source.update",
        "aws_flowlog_source.disable",
        "aws_flowlog_source.poll_now",
    } <= actions
    assert all(EXT_ID not in a.j for a in audit)
    assert any("external_id_set" in a.j for a in audit)
    dump = json.dumps(res) + json.dumps(p)
    from tests.p4_aws import SECRET

    assert SECRET not in dump and EXT_ID not in json.dumps(res)
    assert forbidden(mock) == []
    # delete keeps the data, drops the register
    r = await admin.delete(f"/api/cloud/traffic/sources/{sid}")
    assert r.status_code == 204
    assert (await admin.get(f"/api/cloud/traffic/sources/{sid}")).status_code == 404


async def test_failing_test_hints_and_discover(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    mock = fl_env["mock"]
    await feats(admin, cloud_traffic=True)
    _flowlogs(mock)
    mock.state.s3["buckets"][BUCKET]["principals"] = ["arn:aws:iam::999999999999:role/other"]
    res = (
        await admin.post("/api/cloud/test", json={"target": "traffic_source", "source": S3_SOURCE})
    ).json()
    assert not res["ok"]
    st = next(s for s in res["steps"] if not s["ok"])
    assert st["step"] == "list" and st["error_code"] == "aws_s3_access_denied"
    h = {x["code"]: x for x in st["hints"]}
    assert h["s3_list_permission"]["values"]["bucket"] == BUCKET
    assert h["s3_list_permission"]["values"]["prefix"] == "central/AWSLogs/*"
    assert res["test_id"] is None
    # DescribeFlowLogs denied: a warning, not a failure
    mock.state.s3["buckets"][BUCKET]["principals"] = None
    mock.state.ec2["modes"]["denied"] = True
    _objects(rt, mock)
    res = (
        await admin.post("/api/cloud/test", json={"target": "traffic_source", "source": S3_SOURCE})
    ).json()
    assert res["ok"], res
    d = next(s for s in res["steps"] if s["step"] == "describe_flow_logs")
    assert d["ok"] and d["hints"][0]["code"] == "describe_flow_logs_optional"
    assert "format_vpc_id" in res["warnings"]
    # Discover
    mock.state.ec2["modes"]["denied"] = False
    r = await admin.post(
        "/api/cloud/traffic/discover",
        json={"connection_id": None, "region": REGION, "destination": "s3"},
    )
    assert r.status_code == 200, r.text
    items = {i["flow_log_id"]: i for i in r.json()["items"]}
    assert items[FL]["supported"] and items[FL]["prefill"]["bucket"] == BUCKET
    assert items[FL]["prefill"]["prefix"] == "central/" and items[FL]["level"] == "vpc"
    assert items["fl-0bbbbbbbbbbbbbbb1"]["reason"] == "transit_gateway"
    assert items["fl-0ccccccccccccccc1"]["reason"] == "parquet"
    assert items["fl-0ccccccccccccccc1"]["prefill"] is None
    mock.state.ec2["modes"]["denied"] = True
    r = await admin.post("/api/cloud/traffic/discover", json={"region": REGION})
    assert r.status_code == 200 and r.json()["error"]["code"] == "aws_ec2_access_denied"


async def test_cwl_source_fields_string_and_reset(
    rt: Runtime, admin: httpx.AsyncClient, fl_env: Any
) -> None:
    await feats(admin, cloud_traffic=True)
    body = {
        **CWL_SOURCE,
        "fields": "${version} ${account-id} ${interface-id} ${srcaddr} "
        "${dstaddr} ${srcport} ${dstport} ${protocol} ${packets} ${bytes} ${start} ${end} "
        "${action} ${log-status} ${flow-direction}",
        "enabled": False,
    }
    r = await admin.post("/api/cloud/traffic/sources", json=body)
    assert r.status_code == 201, r.text
    src = r.json()
    assert src["fields"][-1] == "flow-direction" and src["log_group"] == CWL_SOURCE["log_group"]
    assert src["bucket"] is None
    r = await admin.post(
        "/api/cloud/traffic/sources", json={**body, "name": "x", "fields": "${version}"}
    )
    assert r.status_code == 422
    sid = src["id"]
    from tests.flowlogs_helpers import execute

    await execute(
        rt, "UPDATE cloud_traffic_sources SET cursor = '{\"c_prev\": 5}' WHERE id = :i", i=sid
    )
    r = await admin.patch(f"/api/cloud/traffic/sources/{sid}", json={"stream_prefix": "eni-0abc"})
    assert r.status_code == 200
    assert (await rows(rt, "SELECT cursor FROM cloud_traffic_sources WHERE id = :i", i=sid))[0][
        0
    ] == {}
    lst = (await admin.get("/api/cloud/traffic/sources")).json()["items"]
    assert [s["name"] for s in lst] == ["prod-cwl"]


async def test_settings_and_preferences(rt: Runtime, admin: httpx.AsyncClient) -> None:
    s = (await admin.get("/api/settings")).json()
    assert s["feature_cloud_traffic_enabled"] is False and s["cloud_traffic_poll_s"] == 300
    assert s["cloud_traffic_require_test"] is True and s["cloud_traffic_cidr_blocks"] == []
    r = await admin.put("/api/settings", json={"cloud_traffic_poll_s": 30})
    assert r.status_code == 422
    r = await admin.put(
        "/api/settings",
        json={
            "cloud_traffic_cidr_blocks": [
                {"name": "a", "cidr": "10.0.0.0/8"},
                {"name": "b", "cidr": "10.0.0.0/8"},
            ]
        },
    )
    assert r.status_code == 422
    r = await admin.put(
        "/api/settings",
        json={
            "cloud_traffic_cidr_blocks": [{"name": "prod", "cidr": "10.1.0.0/16"}],
            "cloud_traffic_poll_s": 120,
        },
    )
    assert r.status_code == 200 and r.json()["cloud_traffic_poll_s"] == 120

    # preferences: a partial flows_cloud merges into the stored object
    async def prefs(v: dict) -> httpx.Response:
        return await admin.patch(
            "/api/auth/me/preferences", json={"preferences": {"flows_cloud": v}}
        )

    r = await prefs({"scope": "cloud", "action": "accept", "group": "ip", "breakdown_by": "vpc"})
    assert r.status_code == 200, r.text
    r = await prefs({"action": "reject", "group": "cidr"})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["preferences"]["flows_cloud"] == {
        "scope": "cloud",
        "action": "reject",
        "group": "cidr",
        "breakdown_by": "vpc",
    }
    assert (await prefs({"action": "x"})).status_code == 422
