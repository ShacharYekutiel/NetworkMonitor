"""[1.10.0] part 2: names through the infrastructure line's lookup (architecture § 15.2.10).

`lookup_for(rt)` returns the infra lookup (`netmon.cloud.lookup`) when that module is installed
and `aws_inventory` is ON, else `NullLookup` (flow-only mode: ids only). The import is guarded,
so flow logs land and test without the inventory. Every call is time-boxed by
`aws_flowlogs_lookup_timeout_ms`: a timeout or an error gives ids only (`names: "partial"`),
never an error and never a wait.

The infra contract (`netmon.cloud.lookup.Lookup`) answers `CloudRef` objects (`name`, `vpc_id`,
`subnet_id`, …); consumers read them with `getattr`; `resolve_ips` takes `(ip, vpc_id)` queries.
The contract defines no runtime accessor yet (design § 15.2.19 question 2): `lookup_for` uses
`netmon.cloud.lookup.for_runtime(rt)` (or `rt.cloud_lookup`) when present, else the contract's
`NullLookup`."""

from __future__ import annotations

import asyncio
import importlib
import logging
from typing import Any

log = logging.getLogger("netmon.aws.flowlogs")


def _module() -> Any:
    try:
        return importlib.import_module("netmon.cloud.lookup")
    except ImportError:  # the inventory line is not installed: flow-only
        return None


class _LocalNull:
    """Used only when `netmon.cloud.lookup` cannot be imported (its `NullLookup` otherwise)."""

    def available(self) -> bool:
        return False

    async def names(self, ids: Any) -> dict[str, str]:
        return {}

    async def resolve_enis(self, eni_ids: Any) -> dict[str, Any]:
        return {}

    async def resolve_ips(self, ips: Any, **kw: Any) -> dict[Any, Any]:
        return {}


_MOD = _module()
NullLookup: Any = getattr(_MOD, "NullLookup", _LocalNull) if _MOD is not None else _LocalNull
NULL = NullLookup()


def lookup_for(rt: Any) -> Any:
    features = getattr(rt, "features", None)
    try:
        on = bool(features.enabled("aws_inventory")) if features is not None else False
    except Exception:  # noqa: BLE001 - an unknown feature name on this branch
        on = False
    if not on:
        return NULL
    accessor = getattr(_MOD, "for_runtime", None) if _MOD is not None else None
    if accessor is None:
        accessor = getattr(rt, "cloud_lookup", None)  # an instance-providing attribute, if any
        accessor = (lambda _rt, lk=accessor: lk) if accessor is not None else None
    if accessor is None:
        return NULL
    try:
        lk = accessor(rt)
    except Exception:  # noqa: BLE001
        log.exception("The inventory lookup is unavailable")
        return NULL
    return lk if lk is not None else NULL


class Names:
    """One response's batch of lookups. `state`: `ids` (no lookup), `inventory` (all answered),
    `partial` (a lookup timed out or failed)."""

    def __init__(self, lookup: Any, timeout_s: float) -> None:
        self.lookup = lookup
        self.timeout_s = timeout_s
        try:
            avail = bool(lookup.available())
        except Exception:  # noqa: BLE001
            avail = False
        self.available = avail
        self.state = "inventory" if avail else "ids"

    async def _call(self, coro: Any) -> Any:
        if not self.available:
            coro.close()
            return {}
        try:
            return await asyncio.wait_for(coro, self.timeout_s) or {}
        except Exception:  # noqa: BLE001 - TimeoutError and any lookup error
            self.state = "partial"
            return {}

    async def names(self, ids: list[str]) -> dict[str, str]:
        ids = sorted({i for i in ids if i})
        if not ids:
            return {}
        return dict(await self._call(self.lookup.names(ids)))

    async def resolve_enis(self, eni_ids: list[str]) -> dict[str, Any]:
        ids = sorted({i for i in eni_ids if i})
        if not ids:
            return {}
        return dict(await self._call(self.lookup.resolve_enis(ids)))

    async def resolve_ips(self, pairs: list[tuple[str, str]]) -> dict[Any, Any]:
        pairs = sorted(set(pairs))
        if not pairs:
            return {}
        return dict(await self._call(self.lookup.resolve_ips(pairs)))


def names_for(rt: Any, cfg: dict[str, Any]) -> Names:
    from netmon.aws.flowlogs import settings as fls

    return Names(lookup_for(rt), fls.num(cfg, "aws_flowlogs_lookup_timeout_ms") / 1000)
