"""[1.10.0] part 2: CloudWatch Logs `FilterLogEvents` (JSON 1.1,
`X-Amz-Target: Logs_20140328.FilterLogEvents`; architecture § 15.2.6)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

from netmon.aws import endpoints
from netmon.aws.errors import make
from netmon.aws.flowlogs.client import AwsCaller, map_logs

TARGET = "Logs_20140328.FilterLogEvents"
CONTENT_TYPE = "application/x-amz-json-1.1"
PAGE_LIMIT = 10_000


def parse_http_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None


def skew_s(local: datetime, server: datetime | None) -> float | None:
    """|local − AWS| in seconds (the `Date` header has a 1-second resolution)."""
    if server is None:
        return None
    return abs((local - server).total_seconds())


@dataclass
class LogEvent:
    event_id: str
    timestamp: int  # event time (ms)
    ingestion: int  # ingestion time (ms)
    message: str
    stream: str


class LogsApi:
    def __init__(
        self,
        caller: AwsCaller,
        *,
        region: str,
        log_group: str,
        stream_prefix: str | None = None,
        overrides: list[dict[str, Any]] | None = None,
    ) -> None:
        self.caller = caller
        self.region = region
        self.log_group = log_group
        self.stream_prefix = stream_prefix
        self.url = endpoints.endpoint("logs", region, overrides).rstrip("/") + "/"
        self.last_date: datetime | None = None  # the `Date` header of the last answer

    async def page(
        self, start_ms: int, end_ms: int, token: str | None = None, limit: int = PAGE_LIMIT
    ) -> tuple[list[LogEvent], str | None]:
        body: dict[str, Any] = {"startTime": start_ms, "endTime": end_ms, "limit": limit}
        if self.log_group.startswith("arn:"):
            body["logGroupIdentifier"] = self.log_group.removesuffix(":*")
        else:
            body["logGroupName"] = self.log_group
        if self.stream_prefix:
            body["logStreamNamePrefix"] = self.stream_prefix
        if token:
            body["nextToken"] = token
        raw = json.dumps(body, separators=(",", ":")).encode()
        resp, data = await self.caller.call(
            "POST",
            self.url,
            service="logs",
            region=self.region,
            headers={"Content-Type": CONTENT_TYPE, "X-Amz-Target": TARGET},
            body=raw,
            mapper=map_logs,
        )
        self.last_date = parse_http_date(resp.headers.get("date"))
        try:
            doc = json.loads(data or b"{}")
        except ValueError:
            raise make("aws_network", host="logs", aws="invalid response") from None
        out = []
        for e in doc.get("events") or []:
            try:
                out.append(
                    LogEvent(
                        str(e["eventId"]),
                        int(e["timestamp"]),
                        int(e.get("ingestionTime", e["timestamp"])),
                        str(e.get("message") or ""),
                        str(e.get("logStreamName") or ""),
                    )
                )
            except (KeyError, TypeError, ValueError):
                continue
        nxt = doc.get("nextToken")
        return out, (str(nxt) if nxt else None)
