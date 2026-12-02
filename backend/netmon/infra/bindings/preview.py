"""[infra-F0] Dry run of a binding (architecture § IT.3.6; api.md `BindingPreview`).

resolve snapshot → version probe (variants need the version) → every query once, through the
collector interface (`CollectJob`-shaped `ResolvedQuery` → kind executor → `QueryResult`), with
a 60 s overall deadline → set rules and caps over the returned rows → `BindingPreview`.
**Nothing is written** and nothing is changed on the target (every kind reads).

The remote side is reached only through `Runner` (default: the kind registry's executors with
one session per source, opened with the device's credential): a query always goes to the bound
device's own host (`DeviceRef.host`; no kind has a host field).

The auto-add rule evaluation (`rule_matches`, `set_plan`) is pure and is what the set sync of
F0-05 needs too (it may import it from here or move it to `infra/sets/`)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from netmon.infra import kinds
from netmon.infra.bindings import resolve, version
from netmon.infra.collector.interface import (
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    clip_message,
)
from netmon.util.saferegex import compile_safe

PREVIEW_DEADLINE_S = 60.0  # api.md: "at most 60 s" (a contract value)
SAMPLE_ROWS = 20  # BindingPreview.sets[].sample: "≤ 20 sample rows per set"

OpenCredential = Callable[[CredentialHandle], Awaitable[Mapping[str, Any] | None]]


# ------------------------------------------------------------------ rules (pure)
def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int | float):
        return float(v)
    try:
        return float(str(v).strip())
    except ValueError:
        return None


def _norm(v: Any) -> Any:
    """Comparison form of a cell or a rule value: strings case-insensitive, numbers as floats,
    booleans as themselves (`true` never equals the string "true")."""
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, int | float):
        return float(v)
    return str(v).strip().lower()


def rule_matches(rule: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """One `{field, op, value}` rule over one row (params already substituted). Readings:
    string comparisons are case-insensitive (service and volume names are, on the platforms
    the first slices cover); a missing field matches only `ne` / `not_in`."""
    op = rule["op"]
    value = rule["value"]
    cell = row.get(rule["field"])
    if op == "equals":
        return cell is not None and _norm(cell) == _norm(value)
    if op == "ne":
        return cell is None or _norm(cell) != _norm(value)
    if op in ("in", "not_in"):
        inside = cell is not None and _norm(cell) in {_norm(x) for x in (value or [])}
        return inside if op == "in" else not inside
    if op == "prefix":
        return cell is not None and str(cell).lower().startswith(str(value).lower())
    if op == "regex":
        if cell is None:
            return False
        text = str(cell)
        rx = compile_safe(str(value), ignorecase=False, max_input=max(len(text), 1))
        return rx is not None and rx.search(text) is not None
    if op in ("gt", "lt"):
        a, b = _num(cell), _num(value)
        if a is None or b is None:
            return False
        return a > b if op == "gt" else a < b
    return False


def rules_match_all(rules: list[Mapping[str, Any]], row: Mapping[str, Any]) -> bool:
    return all(rule_matches(r, row) for r in rules)


def auto_add_matches(
    auto_add: list[list[Mapping[str, Any]]] | None,
    exclude: list[Mapping[str, Any]] | None,
    row: Mapping[str, Any],
) -> bool:
    """`auto_add` = rule lists OR-ed (each list AND-ed); `exclude` = rules, any one excludes.
    Reading: a set without `auto_add` monitors every row (the template gave no filter)."""
    if exclude and any(rule_matches(r, row) for r in exclude):
        return False
    if not auto_add:
        return True
    return any(rules_match_all(lst, row) for lst in auto_add)


@dataclass
class SetPlan:
    set: str
    matching: int = 0
    with_sensor: int = 0
    capped: int = 0
    rows_only: int = 0
    sample: list[dict[str, Any]] = field(default_factory=list)

    def out(self) -> dict[str, Any]:
        return {
            "set": self.set,
            "matching": self.matching,
            "with_sensor": self.with_sensor,
            "capped": self.capped,
            "rows_only": self.rows_only,
            "sample": self.sample,
        }


def _key_text(v: Any) -> str:
    return "" if v is None else str(v)


def set_plan(s: Mapping[str, Any], rows: list[Mapping[str, Any]], max_instances: int) -> SetPlan:
    """What the first sync would do with `rows` (one per instance key; rows without a key are
    skipped, a repeated key counts once): the matching rows get a sensor up to
    `max_instances` (the set's `max`, clamped to `infra_set_max_instances`), in label order;
    the rest are rows only. An attributes-only set (no `sensor`) monitors nothing."""
    seen: set[str] = set()
    items = []
    for row in rows:
        key = _key_text(row.get(s["key"]))
        if not key or key in seen:
            continue
        seen.add(key)
        label = _key_text(row.get(s["label"])) or key
        items.append(
            (label.lower(), key, label, auto_add_matches(s.get("auto_add"), s.get("exclude"), row))
        )
    items.sort()
    plan = SetPlan(set=s["id"])
    has_sensor = s.get("sensor") is not None
    monitored = 0
    for _, key, label, match in items:
        if match:
            plan.matching += 1
        will = has_sensor and match and monitored < max_instances
        if will:
            monitored += 1
        elif has_sensor and match:
            plan.capped += 1
        if len(plan.sample) < SAMPLE_ROWS:
            plan.sample.append({"key": key[:256], "label": label[:256], "will_monitor": will})
    plan.with_sensor = monitored
    plan.rows_only = len(items) - monitored
    return plan


# ------------------------------------------------------------------ runner
class Runner:
    """Runs one query against the device through the kind registry, one session per source,
    sequentially (`infra_sessions_per_target` = 1 is the default protection of the target; a
    preview never opens more than one session per source)."""

    def __init__(
        self,
        device: DeviceRef,
        ctx: ExecCtx,
        credentials: Mapping[str, CredentialHandle | None] | None = None,
        open_credential: OpenCredential | None = None,
    ) -> None:
        self.device = device
        self.ctx = ctx
        self.credentials = dict(credentials or {})
        self.open_credential = open_credential
        self.sessions: dict[str, Any] = {}

    async def _session(self, source: str, spec: Any) -> Any:
        sess = self.sessions.get(source)
        if sess is None:
            sess = spec.session_factory()
            handle = self.credentials.get(source)
            secret = None
            if handle is not None and self.open_credential is not None:
                secret = await self.open_credential(handle)
            await sess.open(self.device, secret)
            self.sessions[source] = sess
        return sess

    async def run(self, q: ResolvedQuery, timeout_s: float) -> QueryResult:
        spec = kinds.get(q.kind)
        if spec is None:
            return QueryResult(q.query_id, q.binding_id, "error", message=f"unknown kind {q.kind}")
        started = time.perf_counter()
        try:
            sess = await self._session(spec.source, spec)
            return await asyncio.wait_for(spec.execute(sess, q, self.ctx), max(timeout_s, 0.1))
        except TimeoutError:
            return QueryResult(
                q.query_id,
                q.binding_id,
                "timeout",
                message=f"timed out after {timeout_s:g} s",
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        except Exception as exc:  # noqa: BLE001 - a query never fails the preview
            return QueryResult(
                q.query_id,
                q.binding_id,
                "error",
                message=clip_message(f"{type(exc).__name__}: {exc}"),
                duration_ms=int((time.perf_counter() - started) * 1000),
            )

    async def close(self) -> None:
        for sess in self.sessions.values():
            try:
                await sess.close()
            except Exception:  # noqa: BLE001, S110 - closing never fails the preview
                pass
        self.sessions.clear()


# ------------------------------------------------------------------ preview
def right_to_grant(kind: str, fields: Mapping[str, Any] | None) -> str:
    """What the target's administrator grants so a `denied` query can read (shown next to the
    query; never a secret). One line per kind; later slices add theirs."""
    f = fields or {}
    if kind == "http_get":
        return (
            f"HTTP GET {f.get('path') or '/'} for the account of the device's http_api "
            "credential (read-only access to this API path)"
        )
    spec = kinds.get(kind)
    src = spec.source if spec else kind
    return f"read access for the {src} account to what query kind {kind} reads"


@dataclass
class ProbeOutcome:
    version: version.Version | None = None
    text: str | None = None
    facts: dict[str, str] | None = None
    status: str = "unknown"
    variant_choice: dict[str, int | None] = field(default_factory=dict)
    result: QueryResult | None = None  # the probe query's own result
    probe_variant: int | None = None


def _resolved(q: Mapping[str, Any], variant: int | None, binding_id: int) -> ResolvedQuery | None:
    eff = resolve.effective(q, variant)
    if eff is None:
        return None
    return ResolvedQuery(
        binding_id=binding_id,
        query_id=q["id"],
        kind=eff["kind"],
        fields=dict(eff["fields"] or {}),
        variant=variant if q.get("variants") else None,
        timeout_s=float(q.get("timeout_s") or 30),
    )


def _remaining(deadline: float) -> float:
    return deadline - asyncio.get_running_loop().time()


async def probe_version(
    snapshot: Mapping[str, Any],
    runner: Runner,
    deadline: float,
    binding_id: int = 0,
) -> ProbeOutcome:
    """Run the template's `version_probe` query, parse the version and facts, and choose the
    variants. A template without a probe, or a probe that fails, gives `unknown` (the binding
    never fails because of the version)."""
    meta = snapshot["template"]
    probe = meta.get("version_probe")
    out = ProbeOutcome()
    if probe:
        q = resolve.query_of(snapshot, probe["query"])
        if q is not None:
            out.probe_variant = version.probe_variant(q)
            rq = _resolved(q, out.probe_variant, binding_id)
            if rq is not None and _remaining(deadline) > 0:
                res = await runner.run(rq, min(rq.timeout_s, _remaining(deadline)))
                out.result = res
                if res.status == "ok" and res.rows:
                    row = res.rows[0]
                    out.version, out.text = version.parse_detected(
                        row.get(probe["field"]), probe["parse"]
                    )
                    out.facts = version.facts_of(row, probe)
    out.status = version.version_status(meta, out.version)
    out.variant_choice = version.choose_variants(
        snapshot.get("queries") or [], out.version, out.facts, out.status
    )
    return out


@dataclass
class PreviewInput:
    snapshot: dict[str, Any]
    device: DeviceRef
    device_infra_kind: str | None
    lang: str
    set_max_instances: int  # setting infra_set_max_instances
    collection_status_sensor: bool  # no binding of this (device, source) yet
    deadline_s: float = PREVIEW_DEADLINE_S


async def run_preview(inp: PreviewInput, runner: Runner) -> dict[str, Any]:
    """The `BindingPreview` (api.md) of `inp.snapshot` on `inp.device`. Nothing is stored."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + inp.deadline_s
    snap = inp.snapshot
    meta = snap["template"]
    warnings: list[str] = []
    try:
        probe = await probe_version(snap, runner, deadline)
        results: dict[str, QueryResult] = {}
        out_queries = []
        for q in snap.get("queries") or []:
            variant = probe.variant_choice.get(q["id"]) if q.get("variants") else None
            rq = _resolved(q, variant, 0)
            if rq is None:
                ver = probe.text or "an unknown version"
                out_queries.append(
                    {
                        "id": q["id"],
                        "kind": q["variants"][0]["kind"],
                        "variant": None,
                        "status": "unsupported_version",
                        "message": f"not supported on {ver}",
                        "right_to_grant": None,
                        "rows": 0,
                    }
                )
                continue
            if (
                probe.result is not None
                and meta.get("version_probe")
                and q["id"] == meta["version_probe"]["query"]
                and variant == probe.probe_variant
            ):
                res = probe.result  # the probe already ran this exact query
            elif _remaining(deadline) <= 0:
                res = QueryResult(
                    q["id"],
                    0,
                    "timeout",
                    message=f"not run: the preview's {inp.deadline_s:g} s limit was reached",
                )
            else:
                res = await runner.run(rq, min(rq.timeout_s, _remaining(deadline)))
            results[q["id"]] = res
            out_queries.append(
                {
                    "id": q["id"],
                    "kind": rq.kind,
                    "variant": rq.variant,
                    "status": res.status,
                    "message": clip_message(res.message),
                    "right_to_grant": right_to_grant(rq.kind, rq.fields)
                    if res.status == "denied"
                    else None,
                    "rows": len(res.rows) if res.status == "ok" else 0,
                }
            )
    finally:
        await runner.close()

    if meta.get("version_probe") is None:
        warnings.append("The template has no version probe: the product version is not detected.")
    elif probe.version is None:
        warnings.append("The product version could not be detected.")
    if probe.status == "best_effort":
        warnings.append(
            f"Version {probe.text} is outside the vendor-supported versions of this template: "
            "best effort."
        )
    elif probe.status == "newer":
        warnings.append(
            f"Version {probe.text} is newer than this template: queries that fail are marked "
            '"not supported on this version yet".'
        )

    sets = []
    for s in snap.get("instance_sets") or []:
        limit = s["max"]
        if limit > inp.set_max_instances:
            limit = inp.set_max_instances
            warnings.append(
                f"Set {s['id']}: at most {limit} instances (setting infra_set_max_instances; "
                f"the template allows {s['max']})."
            )
        res = results.get(s["query"])
        rows = res.rows if res is not None and res.status == "ok" else []
        plan = set_plan(s, rows, limit)
        if plan.capped:
            warnings.append(
                f"Set {s['id']}: {plan.capped} matching instances above the limit of {limit} "
                "are kept as rows without sensors."
            )
        sets.append(plan.out())

    kind_change = None
    applies = (meta.get("applies_to") or {}).get("infra_kind") or []
    if applies and inp.device_infra_kind not in applies:
        kind_change = {"from": inp.device_infra_kind, "to": applies[0]}

    return {
        "template_id": meta["id"],
        "template_version": meta["version"],
        "params": snap["params"],
        "detected_version": probe.text if probe.version is not None or probe.text else None,
        "version_status": probe.status,
        "infra_kind_change": kind_change,
        "queries": out_queries,
        "sensors": [
            {"key": s["key"], "name": s["name"], "channels": s["channels"]}
            for s in resolve.scalar_sensors(snap, inp.lang)
        ],
        "sets": sets,
        "views": [v["id"] for v in snap.get("views") or []],
        "dashboards": [d["id"] for d in snap.get("dashboards") or []],
        "collection_status_sensor": inp.collection_status_sensor,
        "warnings": warnings,
    }
