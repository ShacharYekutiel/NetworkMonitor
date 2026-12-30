"""[1.10.0 search] Name resolution of a parsed filter (architecture § 15.2.25 "Name resolution").

Every comparison on `instance`, `eni`, `subnet`, `vpc`, `account`, `region` or `source` gets, per
value, the ids it names and their SQL expansion (`Expansion`): cloud exporter ids, `(exporter
ids, if-indexes)` groups (one per cloud key: an exporter pair shares its if-indexes) and / or
source ids. An id-shaped value is used as is (no data → the warning `no_data`); a name goes
through the inventory lookup (`by_name`, exact case first) or the source names. Errors:
`unknown_name` (hint `inventory` while the lookup is unavailable), `ambiguous_name` (≤ 10
candidates), `too_many_matches`, `lookup_timeout` (never a silent "no match")."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from netmon.aws.flowlogs import filterlang as fl
from netmon.aws.flowlogs import names as nm
from netmon.aws.flowlogs import settings as fls
from netmon.aws.flowlogs import sources as srcs

ID_RE = {
    "instance": re.compile(r"^i-[0-9a-f]{8,17}$"),
    "eni": re.compile(r"^eni-[0-9a-f]{8,17}$"),
    "subnet": re.compile(r"^subnet-[0-9a-f]{8,17}$"),
    "vpc": re.compile(r"^(vpc-[0-9a-f]{8,17}|unresolved:[0-9]+)$"),
    "account": re.compile(r"^[0-9]{12}$"),
}
# [1.10.0] the candidates of an ambiguous name: setting `cloud_traffic_filter_candidates_max`
CANDIDATES_KEY = "cloud_traffic_filter_candidates_max"
ABSENT_FIELDS = {"tcp_flags": "tcp-flags", "flow_direction": "flow-direction"}


@dataclass
class Expansion:
    """The rows one value matches: `exporter_id = ANY(exporters)` OR one of the
    `(exporter_id = ANY(e) AND if_index = ANY(i))` groups OR `source_id = ANY(sources)`."""

    exporters: list[int] = field(default_factory=list)
    pairs: list[tuple[list[int], list[int]]] = field(default_factory=list)
    sources: list[int] = field(default_factory=list)
    ids: list[str] = field(default_factory=list)
    label: str | None = None
    # [1.10.0 search, on-prem] the interface column(s) a pair group tests: `if_index` (AWS: the
    # capturing ENI); the device scope `in_if`, `out_if` or both (`interface`)
    if_cols: tuple[str, ...] = ("if_index",)

    def empty(self) -> bool:
        return not (self.exporters or self.pairs or self.sources)

    def size(self) -> int:
        return len(self.exporters) + len(self.sources) + sum(len(e) * len(i) for e, i in self.pairs)


@dataclass
class Resolved:
    parsed: fl.Parsed
    warnings: list[dict[str, Any]] = field(default_factory=list)
    resolved: list[dict[str, Any]] = field(default_factory=list)
    lookup_state: str = "ids"
    grammar: fl.Grammar = fl.CLOUD

    @property
    def ast(self) -> fl.Node | None:
        return self.parsed.ast


class _Ctx:
    def __init__(self, rt: Any, session: Any, cfg: dict[str, Any]) -> None:
        self.rt = rt
        self.session = session
        self.cfg = cfg
        self.lookup = nm.lookup_for(rt)
        try:
            self.available = bool(self.lookup.available())
        except Exception:  # noqa: BLE001
            self.available = False
        self.timeout = fls.num(cfg, "cloud_traffic_lookup_timeout_ms") / 1000
        self.max_exp = fls.num(cfg, "cloud_traffic_filter_max_expansion")
        self.max_cands = fls.num(cfg, CANDIDATES_KEY)
        self.errors: list[fl.FilterError] = []

    async def call(self, name: str, *args: Any) -> Any:
        fn = getattr(self.lookup, name, None)
        if fn is None or not self.available:
            return None
        return await asyncio.wait_for(fn(*args), self.timeout)


def _ref(r: Any) -> dict[str, Any]:
    if hasattr(r, "as_dict"):
        return dict(r.as_dict())
    return {
        k: getattr(r, k, None)
        for k in ("kind", "id", "name", "account_id", "region", "vpc_id", "subnet_id", "detail")
    }


def cut_total(items: list[Any], mx: int) -> int | None:
    """The total of a list cut at `mx` (None: not cut)."""
    return len(items) if len(items) > mx else None


async def _ids_of(ctx: _Ctx, f: str, v: fl.Value) -> tuple[list[str], str | None] | None:
    """(ids, label) of one value, or None after recording an error."""
    raw = str(v.v)
    if f == "region":
        return [raw], None
    if f == "source":
        rows = await srcs.list_rows(ctx.session)
        if raw.isdigit():
            row = next((r for r in rows if int(r["id"]) == int(raw)), None)
            return [raw], (row["name"] if row else None)
        exact = [r for r in rows if r["name"] == raw]
        hits = exact or [r for r in rows if r["name"].casefold() == raw.casefold()]
        if not hits:
            ctx.errors.append(
                fl.FilterError(
                    "unknown_name", f"No flow-log source named '{raw}'", v.start, v.end, field=f
                )
            )
            return None
        if len(hits) > 1:
            ctx.errors.append(
                fl.FilterError(
                    "ambiguous_name",
                    f"Several flow-log sources are named '{raw}': use the id",
                    v.start,
                    v.end,
                    field=f,
                    candidates=[
                        {
                            "kind": "source",
                            "id": str(r["id"]),
                            "name": r["name"],
                            "account_id": None,
                            "region": r["region"],
                            "vpc_id": None,
                            "subnet_id": None,
                            "detail": None,
                        }  # fmt: skip
                        for r in hits[: ctx.max_cands]
                    ],
                    candidates_total=cut_total(hits, ctx.max_cands),
                )
            )
            return None
        return [str(hits[0]["id"])], hits[0]["name"]
    if ID_RE[f].match(raw):
        label = None
        try:
            got = await ctx.call("names", [raw])
            label = (got or {}).get(raw)
        except Exception:  # noqa: BLE001 - a label is optional
            label = None
        return [raw], label
    if not ctx.available:
        ctx.errors.append(
            fl.FilterError(
                "unknown_name",
                f"'{raw}' is not an id, and names need the AWS inventory: use the id",
                v.start,
                v.end,
                field=f,
                hint="inventory",
            )
        )
        return None
    try:
        refs = await ctx.call("by_name", f, raw) or []
    except Exception:  # noqa: BLE001 - TimeoutError and any lookup error
        ctx.errors.append(
            fl.FilterError(
                "lookup_timeout",
                f"The inventory did not answer in time for '{raw}' "
                "(cloud_traffic_lookup_timeout_ms)",
                v.start,
                v.end,
                field=f,
                setting="cloud_traffic_lookup_timeout_ms",
            )
        )
        return None
    exact = [r for r in refs if getattr(r, "name", None) == raw]
    hits = exact or list(refs)
    if not hits:
        ctx.errors.append(
            fl.FilterError("unknown_name", f"No {f} named '{raw}'", v.start, v.end, field=f)
        )
        return None
    if len(hits) > 1:
        ctx.errors.append(
            fl.FilterError(
                "ambiguous_name",
                f"Several {f}s are named '{raw}': use the id",
                v.start,
                v.end,
                field=f,
                candidates=[_ref(r) for r in hits[: ctx.max_cands]],
                candidates_total=cut_total(hits, ctx.max_cands),
            )
        )
        return None
    return [str(hits[0].id)], getattr(hits[0], "name", None)


async def _pairs(
    session: Any, where: str, params: dict[str, Any]
) -> list[tuple[list[int], list[int]]]:
    """`(exporter ids of a cloud key, if-indexes)` groups of the interface rows of `where`."""
    rows = (
        await session.execute(
            text(
                "SELECT i.cloud_key, array_agg(DISTINCT i.if_index) AS ifs FROM "
                f"cloud_traffic_interfaces i WHERE {where} GROUP BY i.cloud_key "  # noqa: S608
                "ORDER BY i.cloud_key"
            ),
            params,
        )
    ).all()
    if not rows:
        return []
    ex: dict[str, list[int]] = {}
    for r in await session.execute(
        text("SELECT id, cloud_key FROM flow_exporters WHERE cloud_key = ANY(:k) ORDER BY id"),
        {"k": [r.cloud_key for r in rows]},
    ):
        ex.setdefault(str(r.cloud_key), []).append(int(r.id))
    return [(ex[r.cloud_key], sorted(int(x) for x in r.ifs)) for r in rows if ex.get(r.cloud_key)]


async def _expand(ctx: _Ctx, f: str, ids: list[str]) -> Expansion:
    s = ctx.session
    e = Expansion(ids=list(ids))
    if f == "source":
        e.sources = sorted({int(i) for i in ids})
        return e
    if f in ("eni", "subnet"):
        col = "eni_id" if f == "eni" else "subnet_id"
        e.pairs = await _pairs(s, f"i.{col} = ANY(:v)", {"v": ids})
        return e
    if f == "instance":
        enis: set[str] = set()
        try:
            got = await ctx.call("enis_of", ids) or {}
            for lst in got.values():
                enis |= {str(x) for x in lst}
        except Exception:  # noqa: BLE001 - the flow-only part still answers
            pass
        e.pairs = await _pairs(
            s, "(i.instance_id = ANY(:v) OR i.eni_id = ANY(:e))", {"v": ids, "e": sorted(enis)}
        )
        return e
    if f == "vpc":
        vpcs = [i for i in ids if not i.startswith("unresolved:")]
        usids = [int(i.split(":", 1)[1]) for i in ids if i.startswith("unresolved:")]
        rows = await s.execute(
            text(
                "SELECT id FROM flow_exporters WHERE (kind = 'cloud_network' AND vpc_id = "
                "ANY(:v)) OR "
                "(kind = 'cloud_unresolved' AND source_id = ANY(:u)) ORDER BY id"
            ),
            {"v": vpcs, "u": usids},
        )
        e.exporters = [int(r.id) for r in rows]
        return e
    # account / region: the exporters of the VPCs + the unresolved exporters' interfaces
    col = "account_id" if f == "account" else "region"
    rows = await s.execute(
        text(
            f"SELECT id FROM flow_exporters WHERE kind = 'cloud_network' AND {col} = ANY(:v) "  # noqa: S608
            "ORDER BY id"
        ),
        {"v": ids},
    )
    e.exporters = [int(r.id) for r in rows]
    e.pairs = await _pairs(s, f"i.cloud_key LIKE 'awsfl:%' AND i.{col} = ANY(:v)", {"v": ids})
    return e


async def resolve(rt: Any, session: Any, parsed: fl.Parsed, cfg: dict[str, Any]) -> Resolved:
    """Fill `Cmp.resolved` (one Expansion per value) of the named comparisons. Raises
    FilterInvalid with every name error."""
    ctx = _Ctx(rt, session, cfg)
    out = Resolved(parsed, lookup_state="inventory" if ctx.available else "ids")
    for c in fl.comparisons(parsed.ast):
        if c.field not in fl.NAMED_FIELDS:
            continue
        c.resolved = []
        for v in c.values:
            got = await _ids_of(ctx, c.field, v)
            if got is None:
                c.resolved.append(Expansion())
                continue
            ids, label = got
            exp = await _expand(ctx, c.field, ids)
            exp.label = label
            if exp.size() > ctx.max_exp:
                ctx.errors.append(
                    fl.FilterError(
                        "too_many_matches",
                        f"'{v.raw}' matches more than {ctx.max_exp} interfaces / ids "
                        "(cloud_traffic_filter_max_expansion)",
                        v.start,
                        v.end,
                        field=c.field,
                        setting="cloud_traffic_filter_max_expansion",
                    )
                )
            if exp.empty():
                out.warnings.append(
                    {
                        "code": "no_data",
                        "field": c.field,
                        "start": v.start,
                        "end": v.end,
                        "message": f"No flow-log data for {c.field} '{v.raw}'",
                    }
                )
            c.resolved.append(exp)
            out.resolved.append(
                {
                    "start": v.start,
                    "end": v.end,
                    "field": c.field,
                    "value": v.raw,
                    "ids": ids,
                    "label": label,
                }
            )
    if ctx.errors:
        raise fl.FilterInvalid(ctx.errors)
    # a field the formats of the searched sources lack: it can match nothing there
    used = {c.field for c in fl.comparisons(parsed.ast)} & set(ABSENT_FIELDS)
    if used:
        rows = [r for r in await srcs.list_rows(session) if r.get("raw_store")]
        for f in sorted(used):
            name = ABSENT_FIELDS[f]
            if not any(name in ((r.get("detected") or {}).get("fields") or []) for r in rows):
                c = next(x for x in fl.comparisons(parsed.ast) if x.field == f)
                out.warnings.append(
                    {
                        "code": "field_absent",
                        "field": f,
                        "start": c.start,
                        "end": c.end,
                        "message": f"No source storing records has {name} in its format",
                    }
                )
    return out


# ---------------------------------------------------------------- FilterInfo
# [1.10.0 search, on-prem] requests vs replies needs per-record directions: AWS scope only
DEVICE_RR = {"eligible": False, "kind": None, "port": None, "protocol": None, "reason": "scope"}


def coarse(node: fl.Node | None, grammar: fl.Grammar = fl.CLOUD) -> dict[str, Any] | None:
    """The summary parameters when the filter is empty or a conjunction of single-value `=` on
    account / region / VPC / subnet / ENI / source / action, each field once. Device scope:
    `exporter` naming exactly one exporter (`{"exporter_id": n}`)."""
    out: dict[str, Any] = {}
    for c in fl.conjuncts(node):
        if not isinstance(c, fl.Cmp) or c.op != "=" or c.field not in grammar.coarse:
            return None
        key = grammar.coarse[c.field]
        if key in out:
            return None
        if c.field == "action":
            out[key] = c.values[0].v
            continue
        exp = c.resolved[0] if c.resolved else None
        if grammar.scope == "device":
            if exp is None or len(exp.exporters) != 1 or exp.pairs:
                return None
            out[key] = int(exp.exporters[0])
            continue
        if exp is None or len(exp.ids) != 1:
            return None
        out[key] = int(exp.ids[0]) if c.field == "source" else exp.ids[0]
    return out


def info(res: Resolved) -> dict[str, Any]:
    """`FilterInfo` (api.md)."""
    ast = res.ast
    terms = []
    for c in fl.conjuncts(ast):
        neg = isinstance(c, fl.Not)
        cmp_ = c.child if neg else c
        simple = isinstance(cmp_, fl.Cmp)
        labels: list[str | None] = []
        if simple:
            exps = cmp_.resolved or [None] * len(cmp_.values)
            labels = [getattr(e, "label", None) for e in exps]
        terms.append(
            {
                "start": c.start,
                "end": c.end,
                "simple": simple,
                "negated": bool(neg and simple),
                "field": cmp_.field if simple else None,
                "op": cmp_.op if simple else None,
                "values": [v.raw for v in cmp_.values] if simple else [],
                "labels": labels,
            }
        )
    return {
        "expr": res.parsed.text,
        "normalized": fl.normalized(ast),
        "empty": ast is None,
        "conjuncts": terms,
        "coarse": coarse(ast, res.grammar),
        "rr": fl.rr_info(ast) if res.grammar.scope == "cloud" else DEVICE_RR,
        "warnings": res.warnings,
        "resolved": res.resolved,
    }
