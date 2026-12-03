"""[infra-S1] `QueryPerf` batching (architecture § IT.6.5).

One `QueryPerf` call per vCenter per interval kind (realtime 20 s samples, historical 300 s)
for **all** entities that have a `perf` query due in the job, at most
`infra_vsphere_perf_batch` entities per call (several calls above that). Counter ids are
resolved once per session from `perfManager.perfCounter` (`group.name.rollup` → key, unit).
A row carries the average of the samples newer than the previous collection of that entity
(the first collection: the latest sample). Units: a counter whose unit is `percent` is in
hundredths (`cpu.usage.average` 3279 → 32.79) and is divided by 100; other units are as
vSphere reports them (per-version units **unverified**, IT.6.12-6).

`plan()` / `rows()` / `averages()` are pure; `query()` runs in the vSphere thread pool."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from netmon.infra.collector.interface import ResolvedQuery, Row

INTERVAL_ID = {"realtime": 20, "historical": 300}
MAX_SAMPLES = {"realtime": 180, "historical": 12}  # an hour at most
PERCENT_UNITS = frozenset({"percent"})


@dataclass(frozen=True)
class Counter:
    key: int
    unit: str


def counter_map(perf_counters: Iterable[Any]) -> dict[str, Counter]:
    out: dict[str, Counter] = {}
    for c in perf_counters or []:
        name = f"{c.groupInfo.key}.{c.nameInfo.key}.{c.rollupType}"
        out[name] = Counter(int(c.key), str(getattr(c.unitInfo, "key", "") or ""))
    return out


@dataclass
class Plan:
    """What one job asks: per interval kind, entity ref → {(counter name, instance)}."""

    wants: dict[str, dict[str, set[tuple[str, str]]]] = field(default_factory=dict)

    def entities(self, interval: str) -> list[str]:
        return sorted(self.wants.get(interval, {}))


def plan(queries: Iterable[ResolvedQuery], entities_of: Any) -> Plan:
    """`entities_of(entity_type) -> [ref]`: the mirror's objects of that type."""
    p = Plan()
    for q in queries:
        f = q.fields
        if q.kind != "vsphere" or f.get("mode") != "perf":
            continue
        by = p.wants.setdefault(str(f.get("interval") or "realtime"), {})
        only = f.get("object_ref")  # a via-binding: its host only
        for ref in entities_of(str(f.get("entity_type"))):
            if only is not None and ref != only:
                continue
            want = by.setdefault(ref, set())
            for c in f.get("counters") or []:
                want.add((str(c["counter"]), str(f.get("instance") or "")))
    return p


def batches(refs: list[str], size: int) -> list[list[str]]:
    size = max(1, int(size))
    return [refs[i : i + size] for i in range(0, len(refs), size)]


def max_samples(interval: str, elapsed_s: float | None) -> int:
    if elapsed_s is None:
        return 1
    step = INTERVAL_ID[interval]
    return max(1, min(MAX_SAMPLES[interval], math.ceil(elapsed_s / step) + 1))


Values = dict[tuple[str, str, str], float | None]  # (entity, counter, instance) → value


def averages(
    results: Iterable[Any],
    names: Mapping[int, str],
    units: Mapping[int, str],
    since: Mapping[str, datetime],
) -> tuple[Values, dict[str, datetime]]:
    """Averages of the samples newer than `since[entity]` (all when unknown — the caller asked
    for one sample then); `-1` = no value. Returns (values, newest sample time per entity)."""
    out: Values = {}
    newest: dict[str, datetime] = {}
    for em in results or []:
        ref = em.entity._moId  # noqa: SLF001
        times = [si.timestamp for si in (em.sampleInfo or [])]
        cut = since.get(ref)
        keep = [i for i, t in enumerate(times) if cut is None or t > cut]
        if times:
            newest[ref] = max(times)
        for series in em.value or []:
            key = int(series.id.counterId)
            name = names.get(key)
            if name is None:
                continue
            vals = list(series.value or [])
            picked = [vals[i] for i in keep if i < len(vals) and vals[i] is not None]
            picked = [v for v in picked if v >= 0]
            if not picked and cut is not None and vals:  # nothing new since: the latest
                picked = [v for v in vals[:1] if v is not None and v >= 0]
            avg = sum(picked) / len(picked) if picked else None
            if avg is not None and units.get(key) in PERCENT_UNITS:
                avg = avg / 100.0
            out[(ref, name, str(series.id.instance or ""))] = (
                round(avg, 4) if avg is not None else None
            )
    return out, newest


def query(
    content: Any,
    pv: Any,
    counters: Mapping[str, Counter],
    interval: str,
    wants: Mapping[str, set[tuple[str, str]]],
    batch: int,
    since: Mapping[str, datetime],
    elapsed_s: float | None,
    types: Mapping[str, str],
) -> tuple[Values, dict[str, datetime], int]:
    """QueryPerf for every entity of `wants`, ≤ `batch` entities per call. Returns (values,
    newest sample per entity, number of calls). Unknown counters are skipped; `types`: ref →
    managed-object type (from the mirror)."""
    vim = pv.vim
    pm = content.perfManager
    stub = content.rootFolder._stub  # noqa: SLF001
    names = {c.key: n for n, c in counters.items()}
    units = {c.key: c.unit for c in counters.values()}
    out: Values = {}
    newest: dict[str, datetime] = {}
    calls = 0
    for chunk in batches(sorted(wants), batch):
        specs = []
        for ref in chunk:
            ids = [
                vim.PerformanceManager.MetricId(counterId=counters[n].key, instance=inst)
                for n, inst in sorted(wants[ref])
                if n in counters
            ]
            if not ids:
                continue
            specs.append(
                vim.PerformanceManager.QuerySpec(
                    entity=getattr(vim, types[ref])(ref, stub),
                    metricId=ids,
                    intervalId=INTERVAL_ID[interval],
                    maxSample=max_samples(interval, elapsed_s if ref in since else None),
                )
            )
        if not specs:
            continue
        calls += 1
        v, n = averages(pm.QueryPerf(specs), names, units, since)
        out.update(v)
        newest.update(n)
    return out, newest, calls


def rows(
    fields: Mapping[str, Any], refs: Iterable[str], names: Mapping[str, Any], values: Values
) -> list[Row]:
    """One row per entity (and instance with `"*"`): `moref`, `name`, one field per counter."""
    counters = [(str(c["field"]), str(c["counter"])) for c in fields.get("counters") or []]
    inst = str(fields.get("instance") or "")
    out: list[Row] = []
    for ref in refs:
        if inst == "*":
            instances = sorted({i for (r, _c, i) in values if r == ref})
            for i in instances:
                row: Row = {"moref": ref, "name": names.get(ref), "instance": i}
                for fname, cname in counters:
                    row[fname] = values.get((ref, cname, i))
                out.append(row)
        else:
            row = {"moref": ref, "name": names.get(ref)}
            for fname, cname in counters:
                row[fname] = values.get((ref, cname, ""))
            out.append(row)
    return out
