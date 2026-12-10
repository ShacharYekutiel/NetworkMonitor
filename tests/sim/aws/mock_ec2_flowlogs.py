"""EC2 `DescribeFlowLogs` mock (Query protocol 2016-11-15) for the 1.10.0 VPC Flow Logs tests
(docs/architecture.md § 15.2.16). Mounted on the shared mock app (`POST /`, form body with
`Action=DescribeFlowLogs`, SigV4 service `ec2` verified with botocore).

Model: `flow_logs = [{"FlowLogId", "ResourceId", "LogDestinationType", "LogDestination",
"LogGroupName", "LogFormat", "FlowLogStatus", "TrafficType", "MaxAggregationInterval",
"FileFormat", "HiveCompatiblePartitions", "PerHourPartition"}]`, filters
`log-destination-type` / `log-group-name`, `NextToken` pagination (`page_size`), mode
`denied` (UnauthorizedOperation). [1.10] The AWS inventory's actions (DescribeRegions + the
registry's Describe* calls, `mock_ec2_inventory.ACTIONS`) are SigV4-verified the same way,
recorded as op `ec2_inventory` and answered by `mock_ec2_inventory.handle`. Any other EC2 action
is answered 400 and recorded `forbidden: true`."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs

import mock_ec2_inventory
from starlette.requests import Request
from starlette.responses import Response

NS = "http://ec2.amazonaws.com/doc/2016-11-15/"


def default_config() -> dict[str, Any]:
    return {"flow_logs": [], "modes": {}, "page_size": 1000}


def _err(status: int, code: str, message: str) -> Response:
    return Response(f"<Response><Errors><Error><Code>{code}</Code><Message>{message}</Message>"
                    "</Error></Errors><RequestID>x</RequestID></Response>", status_code=status,
                    media_type="text/xml")


def _x(v: Any) -> str:
    return str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def make_handler(state: Any, finish: Any, base_entry: Any, verify: Any) -> Any:
    async def ec2(request: Request) -> Response:
        body = await request.body()
        entry = state.record(base_entry(request, "ec2", b""))
        form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
        if form.get("Action") in mock_ec2_inventory.ACTIONS:  # [1.10] the inventory's calls
            entry["op"] = "ec2_inventory"
            entry["action"] = form["Action"]
            ok, etype, msg, info = await verify(request, body, "ec2")
            entry["sig"] = {"ok": ok, "error": etype}
            entry["region"] = info.get("region")
            if not ok:
                return finish(entry, _err(401, "AuthFailure", "signature"))
            with state.lock:
                status, xml = mock_ec2_inventory.handle(state.ec2inv, form, entry["region"])
            return finish(entry, Response(xml, status_code=status, media_type="text/xml"))
        if form.get("Action") != "DescribeFlowLogs":
            entry["op"] = "ec2_forbidden"
            entry["forbidden"] = True
            return finish(entry, _err(400, "InvalidAction", "not allowed"))
        entry["op"] = "ec2_describe_flow_logs"
        ok, etype, msg, info = await verify(request, body, "ec2")
        entry["sig"] = {"ok": ok, "error": etype}
        entry["region"] = info.get("region")
        if not ok:
            return finish(entry, _err(401, "AuthFailure", "signature"))
        cfg = state.ec2
        if cfg["modes"].get("denied"):
            return finish(entry, _err(403, "UnauthorizedOperation",
                                      "You are not authorized to perform this operation."))
        filters: dict[str, str] = {}
        i = 1
        while f"Filter.{i}.Name" in form:
            filters[form[f"Filter.{i}.Name"]] = form.get(f"Filter.{i}.Value.1", "")
            i += 1
        rows = [f for f in cfg["flow_logs"]
                if ("log-destination-type" not in filters
                    or f.get("LogDestinationType") == filters["log-destination-type"])
                and ("log-group-name" not in filters or f.get("LogGroupName") == filters["log-group-name"])]
        start = int(form.get("NextToken") or 0)
        size = int(cfg.get("page_size") or 1000)
        page = rows[start:start + size]
        items = []
        for f in page:
            opts = ""
            if f.get("LogDestinationType") == "s3":
                opts = (f"<destinationOptions><fileFormat>{f.get('FileFormat', 'plain-text')}</fileFormat>"
                        f"<hiveCompatiblePartitions>{str(f.get('HiveCompatiblePartitions', False)).lower()}"
                        f"</hiveCompatiblePartitions><perHourPartition>"
                        f"{str(f.get('PerHourPartition', False)).lower()}</perHourPartition></destinationOptions>")
            items.append(
                "<item>" + "".join(
                    f"<{t}>{_x(f[k])}</{t}>" for k, t in (
                        ("FlowLogId", "flowLogId"), ("ResourceId", "resourceId"),
                        ("LogDestinationType", "logDestinationType"), ("LogDestination", "logDestination"),
                        ("LogGroupName", "logGroupName"), ("LogFormat", "logFormat"),
                        ("FlowLogStatus", "flowLogStatus"), ("TrafficType", "trafficType"),
                        ("MaxAggregationInterval", "maxAggregationInterval")) if f.get(k) is not None
                ) + opts + "</item>")
        nxt = f"<nextToken>{start + size}</nextToken>" if start + size < len(rows) else ""
        return finish(entry, Response(
            f'<DescribeFlowLogsResponse xmlns="{NS}"><requestId>x</requestId><flowLogSet>'
            + "".join(items) + f"</flowLogSet>{nxt}</DescribeFlowLogsResponse>",
            media_type="text/xml"))

    return ec2
