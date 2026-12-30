"""[infra-F0] Dry run of a binding (architecture § IT.3.6; api.md `BindingPreview`).

resolve snapshot → version probe (variants need the version) → every query once, through the
collector interface (`CollectJob`-shaped `ResolvedQuery` → kind executor → `QueryResult`), with
a 60 s overall deadline → set rules and caps over the returned rows → `BindingPreview`.
**Nothing is written** and nothing is changed on the target (every kind reads).

The remote side is reached only through `Runner` (default: the kind registry's executors with
one session per source, opened with the device's credential): a query always goes to the bound
device's own host (`DeviceRef.host`; no kind has a host field).

The set counts come from the sync planner (`netmon.infra.sets.plan.preview_counts`, F0-04c),
passed through unchanged, so the preview and the first sync classify rows the same way."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from netmon.infra import kinds
from netmon.infra.bindings import preview_texts, resolve, version
from netmon.infra.collector.interface import (
    CollectFailure,
    CredentialHandle,
    DeviceRef,
    ExecCtx,
    QueryResult,
    ResolvedQuery,
    clip_message,
    with_ctx_timeout,
)
from netmon.infra.sets.plan import preview_counts
from netmon.templates.schema2 import QUERY_TIMEOUT_DEFAULT_S

PREVIEW_DEADLINE_S = 60.0  # api.md: "at most 60 s" (a contract value)

OpenCredential = Callable[[CredentialHandle], Awaitable[Mapping[str, Any] | None]]


# ------------------------------------------------------------------ runner


def apply_ctx(sess: Any, ctx: Any) -> None:
    """The installation's settings (`ExecCtx`) to a session before its `open`, for the session
    kinds that take them (WinRM: HTTPS only / NTLM; SQL: limits; LDAP / PSRP). Every place that
    opens a session of its own calls this (owner BLOCKER, Server 2025: the bind's and "check now"'s
    privilege checks did not, so the default HTTPS-only policy refused HTTP 5985 at connect)."""
    fn = getattr(sess, "apply_ctx", None)
    if fn is not None:
        fn(ctx)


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
        blocked: Mapping[str, str] | None = None,
        facts: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self.device = device
        # [1.11 stage E] source -> plain facts its session needs (`ssh`: the pinned host key)
        self.facts = dict(facts or {})
        self.ctx = ctx
        self.credentials = dict(credentials or {})
        self.open_credential = open_credential
        # source -> message: its credential is paused by the back-off; not tried (QA D2)
        self.blocked = dict(blocked or {})
        self.sessions: dict[str, Any] = {}

    async def _session(self, source: str, spec: Any) -> Any:
        sess = self.sessions.get(source)
        if sess is None:
            sess = spec.session_factory()
            handle = self.credentials.get(source)
            secret = None
            if handle is not None and self.open_credential is not None:
                secret = await self.open_credential(handle)
            apply_ctx(sess, self.ctx)
            bind = getattr(sess, "bind_facts", None)
            if bind is not None and source in self.facts:  # [1.11 stage E]
                bind(self.facts[source])
            await sess.open(self.device, secret)
            self.sessions[source] = sess
        return sess

    async def run(self, q: ResolvedQuery, timeout_s: float) -> QueryResult:
        spec = kinds.get(q.kind)
        if spec is None:
            return QueryResult(q.query_id, q.binding_id, "error", message=f"unknown kind {q.kind}")
        if spec.source in self.blocked:
            return QueryResult(
                q.query_id, q.binding_id, "denied", message=self.blocked[spec.source]
            )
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
        except CollectFailure as exc:  # [infra-S1] e.g. "Collector not installed: …" as it is
            return QueryResult(
                q.query_id,
                q.binding_id,
                "error",
                message=clip_message(str(exc)),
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
def right_to_grant(
    kind: str, fields: Mapping[str, Any] | None, grant: Mapping[str, str] | None = None
) -> dict[str, str]:
    """IT-X8: what the target's administrator grants so a `denied` query can read, as l10n
    `{en, he}` (api.md BindingPreview): the query's own `grant` text, else the kind's built-in
    text (`KindSpec.grant_text`). Never a secret."""
    if grant:
        return {"en": str(grant.get("en") or ""), "he": str(grant.get("he") or "")}
    spec = kinds.get(kind)
    if spec is not None and spec.grant_text is not None:
        return spec.grant_text(fields or {})
    src = spec.source if spec else kind
    return {
        "en": f"Read access for the {src} account to what query kind {kind} reads.",
        "he": f"הרשאת קריאה לחשבון {src} למה שסוג השאילתה {kind} קורא.",
    }


@dataclass
class ProbeOutcome:
    version: version.Version | None = None
    text: str | None = None
    facts: dict[str, str] | None = None
    status: str = "unknown"
    variant_choice: dict[str, int | None] = field(default_factory=dict)
    result: QueryResult | None = None  # the probe query's own result
    probe_variant: int | None = None


def _resolved(
    q: Mapping[str, Any], variant: int | None, binding_id: int, ctx: ExecCtx | None = None
) -> ResolvedQuery | None:
    """[win-preview] with `ctx`: the timeout the collection gives it (`with_ctx_timeout`:
    a perf_counter query runs at least `infra_winrm_perf_timeout_s`)."""
    eff = resolve.effective(q, variant)
    if eff is None:
        return None
    return with_ctx_timeout(
        ResolvedQuery(
            binding_id=binding_id,
            query_id=q["id"],
            kind=eff["kind"],
            fields=dict(eff["fields"] or {}),
            variant=variant if q.get("variants") else None,
            timeout_s=float(q.get("timeout_s") or QUERY_TIMEOUT_DEFAULT_S),
        ),
        ctx,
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
            rq = _resolved(q, out.probe_variant, binding_id, getattr(runner, "ctx", None))
            if rq is not None and _remaining(deadline) > 0:
                res = await runner.run(rq, min(rq.timeout_s, _remaining(deadline)))
                out.result = res
                if res.status == "ok" and res.rows:
                    row = res.rows[0]
                    out.version, out.text = version.parse_detected(
                        row.get(probe["field"]), probe["parse"]
                    )
                    out.facts = version.facts_of(row, probe)
    out.status = version.version_status(meta, out.version, facts=out.facts)  # [infra-S3]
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
    support: Any = None  # [infra-S1] S1-17 `version.SupportCtx` (None: F0 behaviour)
    # [infra-S1] S1-14 the `vsphere` block: run on the preview's open sessions before they close
    # (`(runner, deadline) -> VspherePreview`); None: `vsphere: null`
    vsphere: Callable[[Runner, float], Awaitable[dict[str, Any]]] | None = None
    # [infra-S2] S2-09 the `storage` block: run on the open sessions after every query ran once
    # (`(runner, deadline, results by query id) -> StoragePreview`); None: `storage: null`
    storage: Callable[[Runner, float, dict[str, QueryResult]], Awaitable[dict[str, Any]]] | None = (
        None
    )
    # [infra-S3] S3-09 the `winrm` block (same contract as `storage`); None: `winrm: null`
    winrm: Callable[[Runner, float, dict[str, QueryResult]], Awaitable[dict[str, Any]]] | None = (
        None
    )
    # [infra-S4] S4-07 the `cluster` block (same contract as `storage`); None: `cluster: null`
    cluster: Callable[[Runner, float, dict[str, QueryResult]], Awaitable[dict[str, Any]]] | None = (
        None
    )
    # [infra-S5] the settings a setting-backed set `max` reads (None: no such set)
    settings: Mapping[str, Any] | None = None
    # [infra-S5] S5-08 the `sql` block (same contract as `storage`); None: `sql: null`
    sql: Callable[[Runner, float, dict[str, QueryResult]], Awaitable[dict[str, Any]]] | None = None
    # [infra-S6] S6-06 the `exchange` block (same contract as `storage`); None: `exchange: null`
    exchange: (
        Callable[[Runner, float, dict[str, QueryResult]], Awaitable[dict[str, Any]]] | None
    ) = None
    # [infra-S7] S7-07 the `sharepoint` block (same contract as `storage`); None: `sharepoint: null`
    sharepoint: (
        Callable[[Runner, float, dict[str, QueryResult]], Awaitable[dict[str, Any]]] | None
    ) = None


async def run_preview(inp: PreviewInput, runner: Runner) -> dict[str, Any]:
    """The `BindingPreview` (api.md) of `inp.snapshot` on `inp.device`. Nothing is stored."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + inp.deadline_s
    snap = inp.snapshot
    meta = snap["template"]
    warnings: list[str] = []
    vsphere_block = None
    storage_block = None
    winrm_block = None
    cluster_block = None
    sql_block = None
    exchange_block = None  # [infra-S6]
    sharepoint_block = None  # [infra-S7]
    try:
        probe = await probe_version(snap, runner, deadline)
        results: dict[str, QueryResult] = {}
        out_queries = []
        for q in snap.get("queries") or []:
            variant = probe.variant_choice.get(q["id"]) if q.get("variants") else None
            rq = _resolved(q, variant, 0, getattr(runner, "ctx", None))
            if rq is None:
                ver = probe.text or "an unknown version"
                out_queries.append(
                    {
                        "id": q["id"],
                        "kind": q["variants"][0]["kind"],
                        "variant": None,
                        "status": "unsupported_version",
                        "message": f"not supported on {ver}",
                        "message_l10n": preview_texts.message_l10n(f"not supported on {ver}"),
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
                    # [win-preview] the preview's own text in en / he (null for a remote one)
                    "message_l10n": preview_texts.message_l10n(clip_message(res.message)),
                    "right_to_grant": right_to_grant(rq.kind, rq.fields, q.get("grant"))
                    if res.status == "denied"
                    else None,
                    "rows": len(res.rows) if res.status == "ok" else 0,
                }
            )
        if inp.vsphere is not None:  # [infra-S1] S1-14 (B1)
            vsphere_block = await inp.vsphere(runner, deadline)
        if inp.storage is not None:  # [infra-S2] S2-09
            storage_block = await inp.storage(runner, deadline, results)
        if inp.winrm is not None:  # [infra-S3] S3-09
            winrm_block = await inp.winrm(runner, deadline, results)
        if inp.cluster is not None:  # [infra-S4] S4-07
            cluster_block = await inp.cluster(runner, deadline, results)
        if inp.sql is not None:  # [infra-S5] S5-08
            sql_block = await inp.sql(runner, deadline, results)
        if inp.exchange is not None:  # [infra-S6] S6-06
            exchange_block = await inp.exchange(runner, deadline, results)
        if inp.sharepoint is not None:  # [infra-S7] S7-07
            sharepoint_block = await inp.sharepoint(runner, deadline, results)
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
    for st in snap.get("instance_sets") or []:
        res = results.get(st["query"])
        rows = res.rows if res is not None and res.status == "ok" else []
        item = preview_counts(
            st, rows, max_setting=inp.set_max_instances, settings=inp.settings, lang=inp.lang
        )
        if item["max_clamped_from"] is not None:
            warnings.append(
                f"Set {st['id']}: at most {item['max']} instances (setting "
                f"infra_set_max_instances; the template allows {item['max_clamped_from']})."
            )
        if item["capped"]:
            warnings.append(
                f"Set {st['id']}: {item['capped']} matching instances above the limit of "
                f"{item['max']} are kept as rows without sensors."
            )
        sets.append(item)

    kind_change = None
    applies = (meta.get("applies_to") or {}).get("infra_kind") or []
    if applies and inp.device_infra_kind not in applies:
        kind_change = {"from": inp.device_infra_kind, "to": applies[0]}

    status, support = probe.status, None
    if inp.support is not None and probe.version is not None:  # [infra-S1] S1-17
        phases = version.phases_of(snap)
        status = version.version_status(
            meta, probe.version, inp.support.today, phases, facts=probe.facts
        )
        support = version.support(
            phases, probe.version, inp.support.today, inp.support.notice_days, facts=probe.facts
        )
    all_warnings = (
        warnings
        + list((vsphere_block or {}).pop("warnings", []))
        + list((storage_block or {}).pop("warnings", []))
        + list((winrm_block or {}).pop("warnings", []))
        + list((cluster_block or {}).pop("warnings", []))
        + list((sql_block or {}).pop("warnings", []))
        + list((exchange_block or {}).pop("warnings", []))
        + list((sharepoint_block or {}).pop("warnings", []))
    )
    blocks = (vsphere_block, storage_block, winrm_block, cluster_block, sql_block,
              exchange_block, sharepoint_block)  # fmt: skip
    return {
        "template_id": meta["id"],
        "template_version": meta["version"],
        "params": snap["params"],
        "detected_version": probe.text if probe.version is not None or probe.text else None,
        "version_status": status,
        "support": support,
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
        "warnings": all_warnings,
        # [win-preview] aligned with `warnings` (api.md); the API recomputes it after adding its
        # own lines (`api/bindings.py` `_preview`)
        "warnings_l10n": preview_texts.warnings_l10n(all_warnings, snap, blocks),
        "vsphere": vsphere_block,  # [infra-S1] S1-14: null for every other template
        "storage": storage_block,  # [infra-S2] S2-09: null for every other template
        "winrm": winrm_block,  # [infra-S3] S3-09: null for templates of another source
        "cluster": cluster_block,  # [infra-S4] S4-07: null for every other template
        "sql": sql_block,  # [infra-S5] S5-08: null for every other template
        "exchange": exchange_block,  # [infra-S6] S6-06: null for every other template
        "sharepoint": sharepoint_block,  # [infra-S7] S7-07: null for every other template
    }
