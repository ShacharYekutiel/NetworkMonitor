"""HTTP control of the 1.10.0 VPC Flow Logs stubs (`mock_s3.py`, `mock_logs.py`,
`mock_ec2_flowlogs.py`) for tests that run the mock as a separate process (the E2E harness,
tests/e2e/run.sh: `$BEDROCK_URL/_flowlogs`). The pytest tests reach the same state directly
(`mock.state.s3`, backend/tests/flowlogs_helpers.py).

`GET /_flowlogs` — the model without object bodies (keys, sizes, ETags; groups with event
counts; flow logs; modes).

`POST /_flowlogs` — a JSON body, applied in this order (every part optional):

    {"reset": true,                                   # s3 / logs / ec2 back to default_config()
     # buckets are created / replaced; their objects are kept unless "clear": true
     "buckets": {name: {"owner", "region", "principals": null | [role ARN], "clear": false}},
     "objects": [{"bucket",
                  "key": str | {"prefix", "account", "region", "fl", "t": epoch s,
                                "hive": false, "hourly": false, "ext": ".log.gz"},
                  "header": "v2" | "v5" | "<field names>",                 # default v2
                  "records": [{"v": 5, **build.v5 kwargs} | {"v": 2, **build.v2 kwargs}],
                  "lines": ["raw record line", …],                       # after the records
                  "nodata": [eni, start] …, "skipdata": [eni, start],     # build.nodata / skipdata
                  "junk_bytes": n,     # n random (incompressible, not gzip) bytes instead
                  "parquet": true,     # build.PARQUET instead
                  "bomb_mb": n,        # build.bomb(n) instead
                  "kms_denied": false, "etag": null}],
     # [1.10.0 search] requests vs replies: one object of generated v5 records (key time = "end")
     "scenarios": [{"name": "heartbeat_3343" | "tcp_syn" | "public_inbound", "bucket", "prefix",
                    "account",
                    "region", "fl", "vpc", "subnet", "eni", "instance"?, "end"?: epoch s (now),
                    **overrides of build.SCENARIO_DEFAULTS (minutes, local, remote, port,
                    red_at, red_replies, nodata_at, skipdata_at, unanswered_at, …)}],
     "delete_objects": [{"bucket", "key"}],
     # SSE-KMS: the key policy denies / allows the reader (GetObject → AccessDenied
     # "… kms:Decrypt" while denied); without "key": every object of the bucket
     "kms": [{"bucket", "key"?, "denied": bool}],
     "groups": {name: {"region", "account"}},          # log groups (events kept)
     "events": [{"group", "eventId", "timestamp": ms, "ingestionTime": ms, "message",
                 "logStreamName"?, "visible"?}],
     "visible": [{"group", "eventId", "visible": bool}],  # delayed visibility
     "flow_logs": [DescribeFlowLogs rows] (replace),
     "modes": {"s3": {...}, "logs": {...}, "ec2": {...}},  # merged into each stub's modes
     "page_size": {"s3": n, "logs": n, "ec2": n}}

The answer is `GET`'s, plus `"keys": [...]` — the generated keys of `objects` then `scenarios`, in
order, so a test knows the names the stub chose (`build.key` appends a random hash) — and
`"scenarios": [{"name", "key", "expect"}]`: what the requests-vs-replies chart must show (epoch s:
`t0` the first minute; heartbeat_3343: `red` {start, end, req_packets, rep_packets, pct}, `nodata`,
`skipdata`; tcp_syn: `unanswered` {start, end, syn_unanswered_per_bucket}; [exposure]
public_inbound: `end` (the end of the last minute) and `rows` — the Internet exposure rows the
view must show, sensitive first: [{eni, protocol, port, sensitive, public_sources, records,
accept {packets, bytes}, reject {packets, bytes}, not_public: the sources that must not count}])."""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from typing import Any

import mock_ec2_flowlogs
import mock_logs
import mock_s3
from flowlogs import build
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

HEADERS = {"v2": build.DEFAULT_V2, "v5": build.CUSTOM_V5}


def _key(spec: str | dict[str, Any]) -> str:
    if isinstance(spec, str):
        return spec
    t = datetime.fromtimestamp(float(spec["t"]), UTC)
    return build.key(
        spec.get("prefix", ""),
        spec["account"],
        spec["region"],
        spec["fl"],
        t,
        hive=bool(spec.get("hive")),
        hourly=bool(spec.get("hourly")),
        ext=spec.get("ext") or ".log.gz",
    )


def _body(o: dict[str, Any]) -> bytes:
    if o.get("junk_bytes"):
        return os.urandom(int(o["junk_bytes"]))
    if o.get("parquet"):
        return build.PARQUET
    if o.get("bomb_mb"):
        return build.bomb(int(o["bomb_mb"]))
    lines: list[str] = []
    for r in o.get("records") or []:
        r = dict(r)
        v = r.pop("v", 2)
        lines.append(build.v5(**r) if v == 5 else build.v2(**r))
    lines += list(o.get("lines") or [])
    for eni, start in o.get("nodata") or []:
        lines.append(build.nodata(eni, int(start)))
    for eni, start in o.get("skipdata") or []:
        lines.append(build.skipdata(eni, int(start)))
    header = o.get("header") or "v2"
    return build.obj(lines, HEADERS.get(header, header))


def summary(state: Any) -> dict[str, Any]:
    with state.lock:
        buckets = {
            n: {
                "owner": b["owner"],
                "region": b["region"],
                "principals": b.get("principals"),
                "objects": [
                    {
                        "key": k,
                        "size": len(o["body"]),
                        "etag": o["etag"],
                        "kms_denied": o.get("kms_denied", False),
                    }
                    for k, o in sorted(b["objects"].items())
                ],
            }
            for n, b in state.s3["buckets"].items()
        }
        groups = {
            n: {"region": g["region"], "account": g.get("account"), "events": len(g["events"])}
            for n, g in state.logs["groups"].items()
        }
        return {
            "buckets": buckets,
            "groups": groups,
            "flow_logs": state.ec2["flow_logs"],
            "modes": {
                "s3": state.s3["modes"],
                "logs": state.logs["modes"],
                "ec2": state.ec2["modes"],
            },
        }


def apply(
    state: Any, b: dict[str, Any], scenarios: list[dict[str, Any]] | None = None
) -> list[str]:
    keys: list[str] = []
    scenarios = scenarios if scenarios is not None else []
    with state.lock:
        if b.get("reset"):
            state.s3 = mock_s3.default_config()
            state.logs = mock_logs.default_config()
            state.ec2 = mock_ec2_flowlogs.default_config()
        for name, cfg in (b.get("buckets") or {}).items():
            old = state.s3["buckets"].get(name) or {}
            state.s3["buckets"][name] = {
                "owner": cfg["owner"],
                "region": cfg["region"],
                "principals": cfg.get("principals"),
                "objects": {} if cfg.get("clear") else old.get("objects", {}),
            }
        for o in b.get("objects") or []:
            k = _key(o["key"])
            mock_s3.put_object(
                state, o["bucket"], k, _body(o), etag=o.get("etag"), kms_denied=o.get("kms_denied")
            )
            keys.append(k)
        for sc in b.get("scenarios") or []:
            sc = dict(sc)
            end = int(sc.pop("end", None) or time.time())
            name, bucket = sc.pop("name"), sc.pop("bucket")
            loc = {k: sc.pop(k) for k in ("prefix", "account", "region", "fl")}
            lines, expect = build.scenario(
                name, vpc=sc.pop("vpc"), subnet=sc.pop("subnet"), eni=sc.pop("eni"), end=end,
                account=loc["account"], **sc,
            )
            k = _key({**loc, "t": end})
            mock_s3.put_object(state, bucket, k, build.obj(lines, build.CUSTOM_V5))
            keys.append(k)
            scenarios.append({"name": name, "key": k, "expect": expect})
        for o in b.get("delete_objects") or []:
            state.s3["buckets"][o["bucket"]]["objects"].pop(o["key"], None)
        for o in b.get("kms") or []:
            objs = state.s3["buckets"][o["bucket"]]["objects"]
            for k in [o["key"]] if o.get("key") else list(objs):
                objs[k]["kms_denied"] = bool(o["denied"])
        for name, cfg in (b.get("groups") or {}).items():
            old = state.logs["groups"].get(name) or {}
            state.logs["groups"][name] = {
                "region": cfg["region"],
                "account": cfg.get("account"),
                "events": old.get("events", []),
            }
        by_group: dict[str, list[dict[str, Any]]] = {}
        for e in b.get("events") or []:
            e = dict(e)
            by_group.setdefault(e.pop("group"), []).append(e)
        for g, evs in by_group.items():
            mock_logs.add_events(state, g, evs)
        for v in b.get("visible") or []:
            for e in state.logs["groups"][v["group"]]["events"]:
                if e["eventId"] == v["eventId"]:
                    e["visible"] = bool(v["visible"])
        if "flow_logs" in b:
            state.ec2["flow_logs"] = list(b["flow_logs"])
        for svc, modes in (b.get("modes") or {}).items():
            getattr(state, svc)["modes"].update(modes)
        for svc, n in (b.get("page_size") or {}).items():
            getattr(state, svc)["page_size"] = int(n)
    return keys


def make_handler(state: Any) -> Any:
    async def control(request: Request) -> Response:
        keys: list[str] = []
        scenarios: list[dict[str, Any]] = []
        if request.method == "POST":
            raw = await request.body()
            try:
                keys = apply(state, json.loads(raw) if raw else {}, scenarios)
            except (KeyError, TypeError, ValueError) as e:
                return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=400)
        return JSONResponse({**summary(state), "keys": keys, "scenarios": scenarios})

    return control
