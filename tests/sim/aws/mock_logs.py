"""CloudWatch Logs mock (`FilterLogEvents`, JSON 1.1) for the 1.10.0 VPC Flow Logs tests
(docs/architecture.md § 15.2.16). Mounted on the shared mock app: `POST /` with
`X-Amz-Target: Logs_20140328.FilterLogEvents`, SigV4 service `logs` verified with botocore.

Model (`MockLogs` helpers / `configure`): `groups = {name: {"region", "account", "events": [
{"eventId", "timestamp", "ingestionTime", "message", "logStreamName", "visible": bool}]}}`.
Events are returned by event time (`startTime` ≤ timestamp ≤ `endTime`), filtered by
`logStreamNamePrefix`, only while `visible` (delayed visibility), paginated by `page_size`
(`nextToken`). Modes: `throttle` (ThrottlingException), `denied` (AccessDeniedException).
Any other `X-Amz-Target` is answered 400 and recorded `forbidden: true`."""

from __future__ import annotations

import json
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

TARGET = "Logs_20140328.FilterLogEvents"


def default_config() -> dict[str, Any]:
    return {"groups": {}, "modes": {}, "page_size": 10000}


def _err(status: int, etype: str, message: str) -> Response:
    return JSONResponse({"__type": etype, "message": message}, status_code=status,
                        headers={"x-amzn-ErrorType": etype})


def take(state: Any, name: str) -> bool:
    with state.lock:
        n = state.logs["modes"].get(name, 0)
        if n:
            state.logs["modes"][name] = n - 1
            return True
    return False


def add_events(state: Any, group: str, events: list[dict[str, Any]]) -> None:
    g = state.logs["groups"][group]
    for e in events:
        g["events"].append({"logStreamName": "eni-0aaaaaaaaaaaaaaaa-all", "visible": True, **e})


def make_handler(state: Any, finish: Any, base_entry: Any, verify: Any) -> Any:
    async def logs(request: Request) -> Response:
        body = await request.body()
        entry = state.record(base_entry(request, "logs", body))
        target = request.headers.get("x-amz-target", "")
        if target != TARGET:
            entry["op"] = "logs_forbidden"
            entry["forbidden"] = True
            return finish(entry, _err(400, "UnknownOperationException", "not allowed"))
        entry["op"] = "logs_filter_log_events"
        ok, etype, msg, info = await verify(request, body, "logs")
        entry["sig"] = {"ok": ok, "error": etype}
        entry["region"] = info.get("region")
        if not ok:
            return finish(entry, _err(400, "InvalidSignatureException", "signature"))
        if take(state, "throttle"):
            return finish(entry, _err(400, "ThrottlingException", "Rate exceeded"))
        req = json.loads(body or b"{}")
        name = req.get("logGroupName") or (req.get("logGroupIdentifier") or "").rsplit(":", 1)[-1]
        # `denied_groups`: refused for exactly these log groups until cleared — unlike the one-shot
        # `denied`, a background poll of another (or the same, saved) source cannot use it up
        denied_groups = state.logs["modes"].get("denied_groups") or []
        if (
            name in denied_groups
            or take(state, "denied")
            or state.logs["modes"].get("denied_always")
        ):
            return finish(entry, _err(400, "AccessDeniedException", "User is not authorized"))
        g = state.logs["groups"].get(name)
        if g is None or g["region"] != info.get("region"):
            return finish(entry, _err(400, "ResourceNotFoundException",
                                      "The specified log group does not exist."))
        lo, hi = int(req.get("startTime", 0)), int(req.get("endTime", 2**62))
        sp = req.get("logStreamNamePrefix")
        evs = sorted((e for e in g["events"] if e.get("visible", True) and lo <= e["timestamp"] <= hi
                      and (not sp or e["logStreamName"].startswith(sp))),
                     key=lambda e: (e["timestamp"], e["eventId"]))
        start = int(req.get("nextToken") or 0)
        size = min(int(req.get("limit") or 10000), int(state.logs.get("page_size") or 10000))
        page = evs[start:start + size]
        entry["events"] = len(page)
        out: dict[str, Any] = {"events": [{k: e[k] for k in ("logStreamName", "timestamp", "message",
                                                             "ingestionTime", "eventId")} for e in page],
                               "searchedLogStreams": []}
        if start + size < len(evs):
            out["nextToken"] = str(start + size)
        return finish(entry, JSONResponse(out))

    return logs
