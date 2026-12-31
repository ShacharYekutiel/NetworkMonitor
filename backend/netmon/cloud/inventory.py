"""[1.10 M6] `rt.cloud`, the AWS inventory collector (architecture § 15.2.2 / § 15.2.3;
docs/dev/aws-inventory-1.10.md).

A feature component for `cloud_inventory`: while ON, one loop refreshes each enabled account when
it is due (`cloud_inventory_interval_min`), accounts in sequence, the regions of an account in
sequence, at most `cloud_inventory_concurrency` API calls at a time per account. While OFF nothing
runs and no AWS request is made; a refresh in flight is cancelled at its next await point (its
uncommitted writes are discarded).

One refresh of an account:
1. credentials from the shared connection's chain (`rt.aws.chain("cloud_inventory:<id>")`), and
   `sts:GetCallerIdentity`: the identity must be in the account (else nothing is written:
   `account_mismatch`);
2. the regions (typed, or `ec2:DescribeRegions` for all enabled regions);
3. per region every registry call (`netmon.cloud.project.TYPES`), each paginated to the end or
   the page cap, through an HTTP client that may send only those operations
   (`INVENTORY_OPERATIONS`, on top of the transport's read-only rule);
4. the pure plan (`netmon.cloud.refresh.plan`) and its writes, one transaction per region:
   `cloud_resources`, `cloud_resource_changes`, the inventory rows of `cloud_addresses`, the
   account's `status`.

A type derived from another call (a subnet's route table and NACL, a security group's rules) is
only as usable as the calls it is built from: when one of them failed or was truncated the
derived type is left unchanged too (never a false "updated").

Nothing here logs a request, a response body, an AWS error message or a credential: only AWS
error codes are kept (an UnauthorizedOperation message can carry an encoded policy document)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import text

from netmon.aws import connections as conns
from netmon.aws import endpoints
from netmon.aws import sts as stsmod
from netmon.aws import transport as tp
from netmon.aws.errors import AssistantError, make
from netmon.cloud import accounts as accts
from netmon.cloud import aws_send, ec2api, project
from netmon.cloud.refresh import Plan, Stored, TypeRead, plan
from netmon.services.serialize import iso

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.cloud.inventory")

# every operation the inventory's HTTP client may send (exactly the expected IAM policy)
INVENTORY_OPERATIONS = frozenset(project.required_actions())
# derived types: usable only when every call they are built from is usable
DEPENDS: dict[str, tuple[str, ...]] = {
    "subnet": ("route_table", "network_acl"),
    "security_group": ("sg_rule",),
}
TICK_S = 30.0

Send = Callable[[str, dict[str, str]], Awaitable[tuple[int, bytes]]]


@dataclass(frozen=True)
class Limits:
    """The settings of one refresh (AWS_LIMITS; no hard-coded ceiling)."""

    max_pages: int = 200
    concurrency: int = 4
    max_row_kb: int = 256
    max_page_mb: int = 64
    tag_keys: tuple[str, ...] = ()

    @property
    def max_page_bytes(self) -> int:
        return self.max_page_mb * 1024 * 1024 if self.max_page_mb > 0 else 1 << 62


@dataclass
class RegionResult:
    reads: dict[str, TypeRead] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)  # action -> AWS code
    truncated: list[str] = field(default_factory=list)  # every truncated call, sg_rule included
    pages: int = 0


def _code_of(exc: BaseException) -> str:
    if isinstance(exc, ec2api.Ec2Error):
        return exc.code
    if isinstance(exc, ec2api.XmlError):
        return "invalid_response"
    if isinstance(exc, AssistantError):
        return exc.code
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.HTTPError):
        return "network"
    return "error"


async def read_region(send: Send, lim: Limits) -> RegionResult:
    """Every registry call of one (account, region) → the `TypeRead`s of the resource types.
    Never raises for an AWS / network error of one call: it is that call's error code."""
    out = RegionResult()
    raw: dict[str, ec2api.PageResult] = {}
    failed: dict[str, str] = {}

    async def one(spec: project.TypeSpec) -> None:
        try:
            raw[spec.type] = await ec2api.describe_all(
                send, spec, max_pages=lim.max_pages, max_bytes=lim.max_page_bytes
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — recorded as the call's code, never raised
            failed[spec.type] = _code_of(exc)

    await asyncio.gather(*(one(s) for s in project.TYPES))
    for t, code in failed.items():
        out.errors[project.BY_TYPE[t].action] = code
    for t, res in raw.items():
        out.pages += res.pages
        if res.truncated:
            out.truncated.append(t)

    def usable(t: str) -> bool:
        return t in raw and not raw[t].truncated

    rows: list[project.Row] = []
    for spec in project.TYPES:
        if spec.project is None or spec.type not in raw:
            continue
        for item in raw[spec.type].items:
            r = project.project(spec.type, item, lim.tag_keys)
            if r.resource_id:
                rows.append(r)
    rules = raw["sg_rule"].items if usable("sg_rule") else []
    rows = project.link(rows, rules)
    max_bytes = lim.max_row_kb * 1024
    by_type: dict[str, list[project.Row]] = {}
    for r in rows:
        if max_bytes > 0:
            r = project.Row(
                r.type, r.resource_id, r.parent_id, r.vpc_id, r.name, r.cidrs, r.state,
                project.bound_data(r.data, max_bytes),
            )  # fmt: skip
        by_type.setdefault(r.type, []).append(r)
    for t in project.RESOURCE_TYPES:
        if t in failed:
            out.reads[t] = TypeRead(error=failed[t])
            continue
        if not usable(t):
            out.reads[t] = TypeRead(truncated=True)
            continue
        dep_bad = [d for d in DEPENDS.get(t, ()) if not usable(d)]
        if dep_bad:
            d = dep_bad[0]
            # derived from a failed / truncated call: unchanged (the call's own error is listed)
            out.reads[t] = TypeRead(error=failed[d]) if d in failed else TypeRead(truncated=True)
            continue
        out.reads[t] = TypeRead(rows=tuple(by_type.get(t, ())))
    return out


# ---------------------------------------------------------------- database
def _j(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


async def load_stored(session: Any, account_id: str, region: str) -> list[Stored]:
    res = await session.execute(
        text(
            "SELECT type, resource_id, parent_id, network AS vpc_id, name, cidrs::text[] AS "
            "cidrs, state, data, missed, deleted_at FROM cloud_resources WHERE account_id = :a "
            "AND location = :r"
        ),
        {"a": account_id, "r": region},
    )
    out = []
    for m in res.mappings():
        if m["type"] not in project.BY_TYPE:
            continue  # a type of a later version: left alone
        row = project.Row(
            m["type"], m["resource_id"], m["parent_id"], m["vpc_id"], m["name"],
            tuple(m["cidrs"] or ()), m["state"], _j(m["data"]) or {},
        )  # fmt: skip
        out.append(Stored(row, int(m["missed"]), m["deleted_at"]))
    return out


async def apply_plan(
    session: Any,
    account_id: str,
    region: str,
    p: Plan,
    refresh_id: int,
    now: datetime,
    stored: Iterable[Stored],
) -> None:
    """The writes of one region's plan (the caller commits)."""
    key = {"a": account_id, "r": region, "now": now}
    if p.upserts:
        await session.execute(
            text(
                "INSERT INTO cloud_resources (provider, account_id, location, type, resource_id, "
                "parent_id, network, name, cidrs, state, data, first_seen, last_seen, missed, "
                "deleted_at) VALUES ('aws', :a, :r, :type, :rid, :parent, :vpc, :name, "
                "CAST(:cidrs AS cidr[]), :state, CAST(:data AS jsonb), :now, :now, 0, NULL) "
                "ON CONFLICT (account_id, location, type, resource_id) DO UPDATE SET "
                "parent_id = EXCLUDED.parent_id, network = EXCLUDED.network, name = EXCLUDED.name, "
                "cidrs = EXCLUDED.cidrs, state = EXCLUDED.state, data = EXCLUDED.data, "
                "last_seen = EXCLUDED.last_seen, missed = 0, deleted_at = NULL"
            ),
            [
                {
                    **key,
                    "type": r.type,
                    "rid": r.resource_id,
                    "parent": r.parent_id,
                    "vpc": r.vpc_id,
                    "name": r.name,
                    "cidrs": list(r.cidrs),
                    "state": r.state,
                    "data": json.dumps(r.data, separators=(",", ":")),
                }
                for r in p.upserts
            ],  # fmt: skip
        )
    if p.missed:
        await session.execute(
            text(
                "UPDATE cloud_resources SET missed = :n WHERE account_id = :a AND location = :r "
                "AND type = :type AND resource_id = :rid"
            ),
            [{**key, "type": t, "rid": rid, "n": n} for (t, rid), n in p.missed.items()],
        )
    if p.deleted:
        await session.execute(
            text(
                "UPDATE cloud_resources SET deleted_at = :now, missed = missed + 1 "
                "WHERE account_id = :a AND location = :r AND type = :type AND resource_id = :rid "
                "AND deleted_at IS NULL"
            ),
            [{**key, "type": t, "rid": rid} for t, rid in p.deleted],
        )
    if p.changes:
        await session.execute(
            text(
                "INSERT INTO cloud_resource_changes (time, refresh_id, account_id, location, type, "
                "resource_id, network, name, kind, change) VALUES (:now, :refresh, :a, :r, :type, "
                ":rid, :vpc, :name, :kind, CAST(:change AS jsonb))"
            ),
            [
                {
                    **key,
                    "refresh": refresh_id,
                    "type": t,
                    "rid": rid,
                    "vpc": row.vpc_id,
                    "name": row.name,
                    "kind": kind,
                    "change": json.dumps(change, separators=(",", ":"), default=str),
                }
                for kind, t, rid, change, row in p.changes
            ],  # fmt: skip
        )
    # the IP index of this (account, region), rebuilt from the plan
    enis = {s.row.resource_id: s.row for s in stored if s.row.type == "eni"}
    enis.update({r.resource_id: r for r in p.upserts if r.type == "eni"})
    await session.execute(
        text(
            "DELETE FROM cloud_addresses WHERE origin = 'inventory' AND account_id = :a AND "
            "location = :r"
        ),
        key,
    )
    seen: set[tuple[str, str]] = set()
    ip_rows = []
    for ip, eni_id, kind in p.ip_rows:
        if (ip, eni_id) in seen:
            continue
        seen.add((ip, eni_id))
        e = enis.get(eni_id)
        ip_rows.append(
            {**key, "ip": ip, "eni": eni_id, "kind": kind,
             "vpc": e.vpc_id if e else None, "subnet": e.parent_id if e else None,
             "name": e.name if e else None}
        )  # fmt: skip
    if ip_rows:
        await session.execute(
            text(
                "INSERT INTO cloud_addresses (ip, interface_id, origin, account_id, location, "
                "network, subnet, name, kind) VALUES (CAST(:ip AS inet), :eni, 'inventory', :a, "
                ":r, :vpc, :subnet, :name, :kind) "
                # ENI ids are unique in AWS; a repeated (ip, ENI) never aborts the refresh
                "ON CONFLICT (ip, interface_id) WHERE origin = 'inventory' DO NOTHING"
            ),
            ip_rows,
        )


async def purge(session: Any, now: datetime, retention_days: int, deleted_keep_days: int) -> None:
    """Deleted rows past `cloud_deleted_keep_days`, change records past
    `cloud_change_retention_days`."""
    await session.execute(
        text("DELETE FROM cloud_resources WHERE deleted_at IS NOT NULL AND deleted_at < :t"),
        {"t": now - timedelta(days=deleted_keep_days)},
    )
    await session.execute(
        text("DELETE FROM cloud_addresses i WHERE i.origin = 'inventory' AND NOT EXISTS "
             "(SELECT 1 FROM cloud_resources r WHERE r.type = 'eni' AND r.resource_id = "
             "i.interface_id AND r.account_id = i.account_id AND r.location = i.location)"),
    )  # fmt: skip
    await session.execute(
        text("DELETE FROM cloud_resource_changes WHERE time < :t"),
        {"t": now - timedelta(days=retention_days)},
    )


async def purge_account(session: Any, account_id: str) -> None:
    """An account removed (or its id changed): its inventory goes with it; change records stay
    until their retention."""
    for table, only in (("cloud_addresses", "origin = 'inventory' AND "), ("cloud_resources", "")):
        await session.execute(
            text(f"DELETE FROM {table} WHERE {only}account_id = :a"),  # noqa: S608 — fixed names
            {"a": account_id},
        )


async def purge_regions(session: Any, account_id: str, *, keep: list[str]) -> None:
    """The rows of the account's regions that are no longer refreshed (removed from the account,
    or no longer enabled in AWS)."""
    for table, only in (("cloud_addresses", "origin = 'inventory' AND "), ("cloud_resources", "")):
        await session.execute(
            text(f"DELETE FROM {table} WHERE {only}account_id = :a "  # noqa: S608 — fixed names
                 "AND NOT (location = ANY(:keep))"),
            {"a": account_id, "keep": list(keep)},
        )  # fmt: skip


# ---------------------------------------------------------------- the component
def region_status(
    prev: Mapping[str, Any] | None, res: RegionResult, p: Plan, now: datetime, ms: int
) -> dict[str, Any]:
    baseline = sorted(set((prev or {}).get("baseline") or []) | set(p.baseline_types))
    counts: dict[str, int] = {}
    for r in p.upserts:
        counts[r.type] = counts.get(r.type, 0) + 1
    return {
        "last_refresh": iso(now),
        "ok": not res.errors and not res.truncated,
        "errors": dict(sorted(res.errors.items())),
        "truncated": sorted(res.truncated),
        "baseline": baseline,
        "counts": counts,
        "changes": len(p.changes),
        "pages": res.pages,
        "duration_ms": ms,
    }


class InventoryCollector:
    features = ("cloud_inventory",)

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.on = False
        self._loop_task: asyncio.Task[Any] | None = None
        self.running: int | None = None  # the account (row id) being refreshed
        self.requested: set[int] = set()  # "refresh now"
        self.http: dict[tuple[Any, ...], httpx.AsyncClient] = {}
        self.autorun = True  # tests: False = only `refresh_account` calls refresh
        self.last_purge = 0.0
        self._wake = asyncio.Event()  # [1.11 cloud fixes] C: a request starts the pass at once

    # ------------------------------------------------------------ component
    async def start(self, snapshot: dict[str, bool]) -> None:
        if snapshot.get("cloud_inventory"):
            await self._start()

    async def feature_changed(self, name: str, on: bool) -> None:
        if on and not self.on:
            await self._start()
        elif not on and self.on:
            await self._stop()

    async def stop(self) -> None:
        await self._stop()

    async def _start(self) -> None:
        from netmon.cloud import sensor

        sensor.bind(self.rt)  # [1.10 M8] the cloud_resource_state sensor reads this runtime's state
        self.on = True
        self._loop_task = asyncio.ensure_future(self._loop())

    async def _stop(self) -> None:
        from netmon.cloud import sensor

        sensor.unbind(self.rt)
        self.on = False
        t = self._loop_task
        if t is not None:
            t.cancel()
            with contextlib.suppress(BaseException):
                await t
        self._loop_task = None
        self.running = None
        for http in list(self.http.values()):
            with contextlib.suppress(Exception):
                await http.aclose()
        self.http.clear()

    # ------------------------------------------------------------ settings
    async def limits(self, session: Any) -> tuple[Limits, int, tuple[int, int]]:
        from netmon.services import settings as settings_svc

        async def num(k: str) -> int:
            return int(await settings_svc.get(session, k))

        lim = Limits(
            max_pages=await num("cloud_inventory_max_pages"),
            concurrency=max(1, await num("cloud_inventory_concurrency")),
            max_row_kb=await num("cloud_inventory_max_row_kb"),
            max_page_mb=await num("cloud_inventory_max_page_mb"),
            tag_keys=tuple(await settings_svc.get(session, "cloud_inventory_tag_keys") or ()),
        )
        keep = (await num("cloud_change_retention_days"), await num("cloud_deleted_keep_days"))
        return lim, await num("cloud_inventory_interval_min"), keep

    # ------------------------------------------------------------ loop
    async def _loop(self) -> None:
        while self.on:
            self._wake.clear()  # a request from now on wakes the wait below
            try:
                if self.autorun or self.requested:
                    await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("AWS inventory pass failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), TICK_S)

    def request(self, acct_id: int) -> None:
        """An admin's "refresh now": runs at once (the loop is woken; after a running refresh),
        before the due accounts."""
        self.requested.add(acct_id)
        self._wake.set()

    async def tick(self) -> None:
        now = self.rt.clock.now()
        async with self.rt.sessionmaker() as s:
            rows = await accts.list_rows(s)
            _, interval_min, (retention, deleted_keep) = await self.limits(s)
        due: list[int] = [i for i in sorted(self.requested) if any(r["id"] == i for r in rows)]
        for r in rows:
            if not r["enabled"] or r["id"] in due or not self.autorun:
                continue
            last = (r.get("status") or {}).get("last_refresh")
            if last is None or _parse(last) <= now - timedelta(minutes=interval_min):
                due.append(r["id"])
        for acct_id in due:
            if not self.on:
                return
            self.requested.discard(acct_id)
            await self.refresh_account(acct_id)
        if time.monotonic() - self.last_purge >= 3600:
            self.last_purge = time.monotonic()
            async with self.rt.sessionmaker() as s:
                await purge(s, self.rt.clock.now(), retention, deleted_keep)
                await s.commit()

    # ------------------------------------------------------------ one account
    def _http(self, view: dict[str, Any]) -> httpx.AsyncClient:
        key = (view.get("_id"), conns.connection_hash(view, self.rt.secret_key))
        http = self.http.get(key)
        if http is None:
            http = self.http[key] = tp.make_client(view, operations=INVENTORY_OPERATIONS)
        return http

    async def refresh_account(self, acct_id: int) -> dict[str, Any]:
        """One refresh of one account; returns (and stores) its status."""
        t0 = time.monotonic()
        self.running = acct_id
        try:
            async with self.rt.sessionmaker() as s:
                acct = await accts.get_row(s, acct_id)
                if acct is None:
                    return {}
                lim, _, _ = await self.limits(s)
                conn = await conns.resolve(s, acct.get("connection_id"))
            prev = acct.get("status") or {}
            status: dict[str, Any] = {"regions": dict(prev.get("regions") or {})}
            try:
                await self._refresh(acct, conn, lim, status)
                status["error"] = None
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — the account's error code, never a message
                status["error"] = _code_of(exc)
                if not isinstance(exc, (AssistantError, httpx.HTTPError, ec2api.Ec2Error,
                                        ec2api.XmlError)):  # fmt: skip
                    log.exception("AWS inventory refresh of account %s failed", acct["account_id"])
            now = self.rt.clock.now()
            status["last_refresh"] = iso(now)
            status["duration_ms"] = int((time.monotonic() - t0) * 1000)
            async with self.rt.sessionmaker() as s:
                await s.execute(
                    text("UPDATE cloud_accounts SET status = CAST(:st AS jsonb) WHERE id = :i "
                         "AND account_id = :a"),
                    {"st": json.dumps(status), "i": acct_id, "a": acct["account_id"]},
                )  # fmt: skip
                await s.commit()
            await self._devices(acct)  # [1.11 stage I] H12, after the account's status
            return status
        finally:
            self.running = None

    async def _devices(self, acct: dict[str, Any]) -> None:
        """[1.11 stage I] H12: the account's machines / gateways in the device list while the
        setting `cloud_inventory_devices_enabled` is ON (default OFF: nothing). Never fails
        the refresh."""
        from netmon.cloud import devices as cdev

        try:
            async with self.rt.sessionmaker() as s:
                if not await cdev.enabled(s):
                    return
            await cdev.sync_account(self.rt, "aws", str(acct["account_id"]))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Cloud devices of account %s could not be updated", acct["account_id"])

    async def _refresh(
        self,
        acct: dict[str, Any],
        conn: dict[str, Any] | None,
        lim: Limits,
        status: dict[str, Any],
    ) -> None:
        view = conns.view(conn) if conn is not None else None
        if view is None or not conns.configured(view):
            raise make("aws_connection_unconfigured")
        account_id = str(acct["account_id"])
        provider = self.rt.aws.chain(
            f"cloud_inventory:{account_id}", view, acct.get("access") or {}
        )
        http = self._http(view)
        # 1. the identity is in this account
        creds = await provider.get()
        sts_url = endpoints.sts_endpoint(view)
        ident = await stsmod.StsClient(
            http, str(view["region"]), sts_url, via=tp.via(sts_url, view), now=self.rt.clock.now
        ).get_caller_identity(creds)
        got = ident.get("account")
        status["identity"] = {"account": got}
        if got != account_id:
            raise make("account_mismatch")
        # 2. regions
        slots = asyncio.Semaphore(lim.concurrency)

        def sender(region: str) -> Send:
            inner = aws_send.make_send(
                provider, http, region, aws_send.ec2_endpoint(view, region), now=self.rt.clock.now
            )

            async def send(action: str, params: dict[str, str]) -> tuple[int, bytes]:
                async with slots:
                    return await inner(action, params)

            return send

        if acct.get("all_regions"):
            regions = await ec2api.enabled_regions(
                sender(str(view["region"])), max_bytes=lim.max_page_bytes
            )
        else:
            regions = list(acct.get("regions") or [])
        status["regions"] = {r: status["regions"][r] for r in regions if r in status["regions"]}
        async with self.rt.sessionmaker() as s:  # a region no longer listed: its rows go
            await purge_regions(s, account_id, keep=regions)
            await s.commit()
        # 3-4. each region in its own transaction
        for region in regions:
            t0 = time.monotonic()
            res = await read_region(sender(region), lim)
            async with self.rt.sessionmaker() as s:
                stored = await load_stored(s, account_id, region)
                prev = status["regions"].get(region) or {}
                p = plan(stored, res.reads, prev.get("baseline") or [])
                refresh_id = int(
                    (await s.execute(text("SELECT nextval('cloud_refresh_id_seq')"))).scalar_one()
                )
                now = self.rt.clock.now()
                await apply_plan(s, account_id, region, p, refresh_id, now, stored)
                await s.commit()
            status["regions"][region] = region_status(
                prev, res, p, now, int((time.monotonic() - t0) * 1000)
            )


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
