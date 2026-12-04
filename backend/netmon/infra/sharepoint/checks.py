"""[infra-S7] S7-06 `each_member` queries (architecture § IT.12.7, IT.12.11 item 2; NL-1, NL-2).

A query marked `each_member: true` (only `http` service templates; the loader's rule) runs once
per device that is `member_of` the binding's device **through this binding**
(`infra_relations.binding_id`), against **that member's own host** — resolved and
egress-checked by the `http` session as every request (NL-2) — and **never with a credential**
(the job carries none, so no secret is resolved or opened; NL-1). One merged result per query
and pass: each member's rows gain `member` (the device name).

- **Order and cap:** the (query, member) requests of one pass are taken item-major — the
  binding's query order (`for_each` copies in item order), members by name — and at most
  `infra_each_member_requests_max` are sent; the rest are **not checked** and the query's
  message says so, naming the setting (no silent loss). A query none of whose requests were
  sent reads `error` with that message.
- **Per member:** one job, its queries sequential (one connection at a time to that server);
  members run side by side (the collector's own concurrency bounds the pass).
- **A member that fails** (refused, timeout, blocked by the egress guard, an unexpected status)
  gives a row `{member, alive: 0, status: <query status>}` — the server is shown as not
  answering, never dropped; no server text is kept (the message names our device and the
  status class only, NL-3).
- **No members** (none confirmed yet): every `each_member` query reads `error` "no member
  servers".

Pure parts (`plan_requests`, `merge`) are tested without a database; `run_pass` reads the
members, the query order and the cap (three statements) and runs the jobs."""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import text

SOURCE = "http"
CAP_SETTING = "infra_each_member_requests_max"
JOB_DEADLINE_MAX_S = 300.0


@dataclasses.dataclass(frozen=True)
class Member:
    id: int
    name: str
    host: str


def plan_requests(
    query_ids: Sequence[tuple[int, str]],
    members: Mapping[int, Sequence[Member]],
    cap: int,
) -> tuple[dict[int, list[tuple[int, str]]], dict[tuple[int, str], int]]:
    """(member id → the (binding, query) pairs it runs, (binding, query) → requests not sent).
    `query_ids` in the pass order (binding's query order); item-major: each query on every
    member of its binding before the next query; at most `cap` requests in all."""
    per_member: dict[int, list[tuple[int, str]]] = {}
    skipped: dict[tuple[int, str], int] = {}
    left = max(0, int(cap))
    for key in query_ids:
        for m in members.get(key[0], ()):
            if left > 0:
                per_member.setdefault(m.id, []).append(key)
                left -= 1
            else:
                skipped[key] = skipped.get(key, 0) + 1
    return per_member, skipped


def _member_rows(res: Any, query_id: str, binding_id: int, m: Member) -> tuple[str, list[Any]]:
    """(this member's status for the query, its rows with `member`)."""
    q = None
    if res is not None:
        q = next(
            (r for r in res.results if r.query_id == query_id and r.binding_id == binding_id),
            None,
        )
    if q is not None and q.status == "ok":
        return "ok", [{**dict(r), "member": m.name} for r in q.rows]
    if q is not None:
        status = q.status
    elif res is not None and res.error is not None:
        status = "timeout" if res.error.cls == "timeout" else "error"
    else:
        status = "error"
    return status, [{"member": m.name, "alive": 0, "status": status}]


def merge(
    key: tuple[int, str],
    members: Sequence[Member],
    results: Mapping[int, Any],
    ran: Mapping[int, Sequence[tuple[int, str]]],
    skipped: int,
    cap: int,
) -> Any:
    """One `QueryResult` of an `each_member` query from its members' job results (`results`:
    member id → CollectResult; `ran`: member id → the pairs it was given)."""
    from netmon.infra.collector.interface import QueryResult

    bid, qid = key
    rows: list[Any] = []
    failed: list[str] = []
    duration = 0
    checked = 0
    for m in members:
        if key not in (ran.get(m.id) or ()):
            continue
        checked += 1
        res = results.get(m.id)
        status, mrows = _member_rows(res, qid, bid, m)
        rows += mrows
        if status != "ok":
            failed.append(f"{m.name} ({status})")
        q = next(
            (r for r in (res.results if res else []) if (r.binding_id, r.query_id) == key), None
        )
        duration += int(getattr(q, "duration_ms", 0) or 0)
    notes = []
    if not members:
        return QueryResult(qid, bid, "error", message="no member servers (add them on the farm "
                           "card)")  # fmt: skip
    if failed:
        notes.append(f"{len(failed)} of {checked} servers did not answer: " + ", ".join(failed))
    if skipped:
        notes.append(f"{skipped} server request(s) not checked: {CAP_SETTING} ({cap}) reached")
    message = "; ".join(notes)[:300] or None
    if not checked:
        return QueryResult(qid, bid, "error", message=message)
    return QueryResult(qid, bid, "ok", rows=rows, message=message, duration_ms=duration)


def note_caps(
    collector: Any,
    keys: Sequence[tuple[int, str]],
    per_member: Mapping[int, Sequence[tuple[int, str]]],
    skipped: Mapping[tuple[int, str], int],
) -> None:
    """The last pass's member requests per binding, `{checked, skipped}` (in memory, for the farm
    card's `member_checks_capped`; null when nothing was skipped)."""
    caps = getattr(collector, "member_caps", None)
    if caps is None:
        caps = {}
        try:
            collector.member_caps = caps
        except AttributeError:
            return
    for bid in {k[0] for k in keys}:
        checked = sum(1 for ks in per_member.values() for k in ks if k[0] == bid)
        sk = sum(n for k, n in skipped.items() if k[0] == bid)
        caps[bid] = {"checked": checked, "skipped": sk} if sk else None


async def members_of(session: Any, binding_device: Mapping[int, int]) -> dict[int, list[Member]]:
    """binding id → its member devices (enabled, `member_of` the binding's device through this
    binding), by name. One statement."""
    if not binding_device:
        return {}
    rows = (
        await session.execute(
            text(
                "SELECT r.binding_id, d.id, d.name, d.host FROM infra_relations r "
                "JOIN template_bindings b ON b.id = r.binding_id AND b.device_id = r.to_device_id "
                "JOIN devices d ON d.id = r.from_device_id WHERE r.binding_id = ANY(:b) "
                "AND r.kind = 'member_of' AND d.enabled ORDER BY lower(d.name), d.id"
            ),
            {"b": sorted(binding_device)},
        )
    ).all()
    out: dict[int, list[Member]] = {}
    for r in rows:
        if r.host:
            out.setdefault(int(r.binding_id), []).append(Member(int(r.id), r.name, r.host))
    return out


async def query_order(session: Any, binding_ids: Sequence[int]) -> dict[tuple[int, str], int]:
    """(binding, query id) → its position in the binding's snapshot (`for_each` copies are in
    item order there). One statement."""
    rows = (
        await session.execute(
            text("SELECT id, resolved FROM template_bindings WHERE id = ANY(:b)"),
            {"b": sorted(set(binding_ids))},
        )
    ).all()
    out: dict[tuple[int, str], int] = {}
    for r in rows:
        for i, q in enumerate((r.resolved or {}).get("queries") or []):
            out[(int(r.id), str(q.get("id")))] = i
    return out


async def run_pass(collector: Any, gk: tuple[int, str], units: Sequence[Any]) -> list[Any]:
    """The `each_member` units of one (farm device, `http`) pass → one `QueryResult` each."""
    from netmon.infra.collector.interface import CollectJob, DeviceRef
    from netmon.services import settings as settings_svc

    by_key = {(u.binding_id, u.query.query_id): u for u in units}
    async with collector.rt.sessionmaker() as session:
        members = await members_of(session, {u.binding_id: u.device_id for u in units})
        order = await query_order(session, [u.binding_id for u in units])
        cap = int(await settings_svc.get(session, CAP_SETTING))
    keys = sorted(by_key, key=lambda k: (k[0], order.get(k, 1 << 30), k[1]))
    per_member, skipped = plan_requests(keys, members, cap)
    devices = {m.id: m for ms in members.values() for m in ms}

    async def one(mid: int) -> tuple[int, Any]:
        m = devices[mid]
        qs = [by_key[k].query for k in per_member[mid]]
        job = CollectJob(
            job_id=CollectJob.new_id(),
            source=SOURCE,
            device=DeviceRef(m.id, m.name, m.host, "server"),
            binding_ids=sorted({q.binding_id for q in qs}),
            queries=qs,
            credential=None,  # NL-1: never a credential to a member
            deadline_s=min(JOB_DEADLINE_MAX_S, sum(q.timeout_s for q in qs) + 5.0),
        )
        job = CollectJob.from_dict(dataclasses.asdict(job))
        try:
            res = await collector.pool.run_job(job, collector.exec_ctx(), None)
        except Exception as exc:  # noqa: BLE001 - one member never fails the pass
            from netmon.infra.collector.runtime import internal_failure

            res = internal_failure((m.id, SOURCE), exc)
        collector.jobs_run += 1
        collector.queries_run += len(qs)
        return mid, res

    done = await asyncio.gather(*(one(mid) for mid in per_member))
    results = dict(done)
    note_caps(collector, keys, per_member, skipped)
    return [
        merge(k, members.get(k[0], []), results, per_member, skipped.get(k, 0), cap) for k in keys
    ]
