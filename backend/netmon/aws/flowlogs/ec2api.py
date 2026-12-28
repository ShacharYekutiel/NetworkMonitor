"""[1.10.0] part 2: EC2 `DescribeFlowLogs` (Query protocol, version 2016-11-15; NextToken,
page cap) → `FlowLogInfo` rows (architecture § 15.2.8 / Discover)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from netmon.aws import awsxml, endpoints, sigv4
from netmon.aws.errors import make
from netmon.aws.flowlogs.client import AwsCaller, map_ec2

VERSION = "2016-11-15"


@dataclass
class DescribedFlowLog:
    flow_log_id: str
    resource_id: str
    destination_type: str  # s3 | cloud-watch-logs | kinesis-data-firehose
    destination: str  # ARN or ""
    log_group: str
    log_format: str
    status: str
    traffic_type: str | None
    max_aggregation_s: int | None
    file_format: str | None
    hive: bool | None
    hourly: bool | None


def level_of(resource_id: str) -> str:
    if resource_id.startswith("vpc-"):
        return "vpc"
    if resource_id.startswith("subnet-"):
        return "subnet"
    if resource_id.startswith("eni-"):
        return "eni"
    if resource_id.startswith("tgw-attach-"):
        return "tgw_attachment"
    if resource_id.startswith("tgw-"):
        return "tgw"
    return "other"


def _bool(v: str | None) -> bool | None:
    if v is None:
        return None
    return v.strip().lower() == "true"


class Ec2Api:
    def __init__(
        self, caller: AwsCaller, *, region: str, overrides: list[dict[str, Any]] | None = None
    ) -> None:
        self.caller = caller
        self.region = region
        self.url = endpoints.endpoint("ec2", region, overrides).rstrip("/") + "/"

    async def describe(
        self, filters: dict[str, str] | None = None, *, max_pages: int = 50
    ) -> tuple[list[DescribedFlowLog], bool]:
        """(flow logs, truncated)."""
        out: list[DescribedFlowLog] = []
        token: str | None = None
        for _ in range(max_pages):
            params: dict[str, Any] = {"MaxResults": 1000, "NextToken": token}
            for i, (name, value) in enumerate(sorted((filters or {}).items()), start=1):
                params[f"Filter.{i}.Name"] = name
                params[f"Filter.{i}.Value.1"] = value
            body = sigv4.query_body("DescribeFlowLogs", params, version=VERSION)
            _, data = await self.caller.call(
                "POST",
                self.url,
                service="ec2",
                region=self.region,
                headers={"Content-Type": sigv4.FORM_CONTENT_TYPE},
                body=body,
                mapper=map_ec2,
            )
            page, token = parse_describe(data, self.caller.max_page_bytes)
            out += page
            if not token:
                return out, False
        return out, True


def parse_describe(body: bytes, max_bytes: int) -> tuple[list[DescribedFlowLog], str | None]:
    try:
        root = awsxml.parse(body, max_bytes=max_bytes)
    except awsxml.XmlError as exc:
        raise make("aws_network", host="ec2", aws=f"invalid response ({exc})") from None
    out = []
    fset = root.find("flowLogSet")
    for it in fset.findall("item") if fset is not None else []:

        def t(path: str, el: Any = it) -> str | None:
            v = el.findtext(path)
            return v.strip() if v is not None else None

        agg = t("maxAggregationInterval")
        out.append(
            DescribedFlowLog(
                flow_log_id=t("flowLogId") or "",
                resource_id=t("resourceId") or "",
                destination_type=t("logDestinationType") or "cloud-watch-logs",
                destination=t("logDestination") or "",
                log_group=t("logGroupName") or "",
                log_format=t("logFormat") or "",
                status=t("flowLogStatus") or "",
                traffic_type=t("trafficType"),
                max_aggregation_s=int(agg) if agg and agg.isdigit() else None,
                file_format=t("destinationOptions/fileFormat"),
                hive=_bool(t("destinationOptions/hiveCompatiblePartitions")),
                hourly=_bool(t("destinationOptions/perHourPartition")),
            )
        )
    tok = root.findtext("nextToken")
    return out, (tok.strip() if tok and tok.strip() else None)
