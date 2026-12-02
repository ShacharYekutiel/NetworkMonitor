"""[infra-F0] Kind `synthetic` (harness / tests only; data-model § `queries[]`).

`{rows: 1–5000, fields: 1–16, latency_ms: 0–60 000, fail_rate: 0–1, churn: 0–1}`. Returns
deterministic pseudo-random rows — the same (device, query, cycle) always gives the same rows —
so the load harness can create realistic load without a network. Accepted in a template file only
when `NETMON_LOAD_HARNESS=1` (the loader passes that through `ExecCtx.load_harness` /
`harness_enabled()`)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import random
import time
from collections.abc import Mapping
from typing import Any

from netmon.infra.collector.interface import (
    DeviceRef,
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    Row,
)
from netmon.infra.kinds.base import (
    KindFieldError,
    ValidatedFields,
    int_in,
    known_keys,
    mapping,
    number_in,
)

KEYS = ("rows", "fields", "latency_ms", "fail_rate", "churn")
DEFAULTS: dict[str, Any] = {
    "rows": 10,
    "fields": 4,
    "latency_ms": 0,
    "fail_rate": 0.0,
    "churn": 0.0,
}
HARNESS_MESSAGE = "kind synthetic is only available to the load harness"


def harness_enabled() -> bool:
    return os.environ.get("NETMON_LOAD_HARNESS") == "1"


def row_field_names(n: int) -> tuple[str, ...]:
    return ("key", "label", *(f"f{i}" for i in range(1, n)))[: max(n, 2)]


def validate_fields(fields: Mapping[str, Any], path: str) -> ValidatedFields:
    d = mapping(fields, path)
    known_keys(d, path, KEYS)
    out = {
        "rows": int_in(d.get("rows", DEFAULTS["rows"]), f"{path}.rows", 1, 5000),
        "fields": int_in(d.get("fields", DEFAULTS["fields"]), f"{path}.fields", 1, 16),
        "latency_ms": int_in(
            d.get("latency_ms", DEFAULTS["latency_ms"]), f"{path}.latency_ms", 0, 60_000
        ),
        "fail_rate": number_in(
            d.get("fail_rate", DEFAULTS["fail_rate"]), f"{path}.fail_rate", 0, 1
        ),
        "churn": number_in(d.get("churn", DEFAULTS["churn"]), f"{path}.churn", 0, 1),
    }
    return ValidatedFields(fields=out, row_fields=row_field_names(out["fields"]))


def _rng(*parts: Any) -> random.Random:
    seed = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
    return random.Random(int.from_bytes(seed[:8], "big"))  # noqa: S311 - not security


class SyntheticSession:
    """No connection; remembers the device so rows depend on it."""

    def __init__(self) -> None:
        self.device: DeviceRef | None = None
        self.opened = 0

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None:
        self.device = device
        self.opened += 1

    async def close(self) -> None:
        self.device = None


def make_rows(device_id: int, q: ResolvedQuery, cycle: int) -> list[Row]:
    f = {**DEFAULTS, **q.fields}
    names = row_field_names(int(f["fields"]))
    rows: list[Row] = []
    for i in range(int(f["rows"])):
        # churn: a share of the instances is replaced by new keys every cycle
        churned = _rng(device_id, q.query_id, "churn", cycle, i).random() < float(f["churn"])
        key = f"i{i}-c{cycle}" if churned else f"i{i}"
        r = _rng(device_id, q.query_id, key, cycle)
        row: Row = {"key": key, "label": f"Instance {key}"}
        for name in names[2:]:
            row[name] = round(r.random() * 100, 3)
        rows.append({k: row[k] for k in names})
    return rows


async def execute(session: SyntheticSession, q: ResolvedQuery, ctx: ExecCtx) -> QueryResult:
    started = time.perf_counter()
    if not ctx.load_harness:
        return QueryResult(q.query_id, q.binding_id, "error", message=HARNESS_MESSAGE)
    f = {**DEFAULTS, **q.fields}
    device_id = session.device.id if session.device else 0
    cycle = int((q.cursor or {}).get("cycle", 0))
    if f["latency_ms"]:
        await asyncio.sleep(min(float(f["latency_ms"]) / 1000.0, q.timeout_s))
        if float(f["latency_ms"]) / 1000.0 > q.timeout_s:
            return QueryResult(
                q.query_id,
                q.binding_id,
                "timeout",
                message=f"timed out after {q.timeout_s:g} s",
                cursor={"cycle": cycle + 1},
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
    if _rng(device_id, q.query_id, "fail", cycle).random() < float(f["fail_rate"]):
        return QueryResult(
            q.query_id,
            q.binding_id,
            "error",
            message="synthetic failure",
            cursor={"cycle": cycle + 1},
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
    rows = make_rows(device_id, q, cycle)
    truncated = len(rows) > ctx.query_max_rows
    return QueryResult(
        q.query_id,
        q.binding_id,
        "ok",
        rows=rows[: ctx.query_max_rows],
        truncated=truncated,
        cursor={"cycle": cycle + 1},
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


__all__ = [
    "HARNESS_MESSAGE",
    "KindFieldError",
    "SyntheticSession",
    "execute",
    "harness_enabled",
    "make_rows",
    "validate_fields",
]
