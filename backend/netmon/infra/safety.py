"""[infra-F0] The safety summary of a schema-2 template (api.md § [infra-F0] Types
`SafetySummary`; design § 4.10): what a template may do, shown and confirmed before an imported
template is saved and on every template list item.

Pure: computed from the normalised template (`netmon.templates.schema2`) and the kind registry."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from netmon.infra import kinds

SQL_KIND = "sql_query"
SUMMARY_SOURCES = ("builtin", "user", "community")


def _variants(q: Mapping[str, Any]) -> Iterator[tuple[int | None, Mapping[str, Any]]]:
    if q.get("variants"):
        yield from enumerate(q["variants"])
    else:
        yield None, q


def _what(kind: str, fields: Mapping[str, Any]) -> str:
    spec = kinds.get(kind)
    if spec is not None and spec.describe is not None:
        try:
            return spec.describe(fields)
        except Exception:  # noqa: BLE001 - a summary line never breaks the summary
            pass
    return kind


def summary(
    template: Mapping[str, Any], source: str, *, overrides_builtin: bool = False
) -> dict[str, Any]:
    """`SafetySummary` of a normalised schema-2 template. `source`: "builtin", "user" or
    "community"."""
    if source not in SUMMARY_SOURCES:
        source = "user"
    counts: dict[str, int] = {}
    reads: list[dict[str, str]] = []
    by_reference: list[str] = []
    user_sql = 0
    for q in template.get("queries") or []:
        seen_in_query: set[str] = set()
        for index, v in _variants(q):
            kind = str(v["kind"])
            fields = v.get("fields") or {}
            if kind not in seen_in_query:
                counts[kind] = counts.get(kind, 0) + 1
                seen_in_query.add(kind)
            what = _what(kind, fields)
            if index is not None:
                when = (v.get("when") or {}).get("version")
                what = f"{what} [variant {index + 1}{f': {when}' if when else ''}]"
            reads.append({"query_id": str(q["id"]), "kind": kind, "what": what})
            spec = kinds.get(kind)
            if spec is not None and spec.user_authorable == "reference_only":
                ref = fields.get("ref")
                if isinstance(ref, str) and ref not in by_reference:
                    by_reference.append(ref)
            if kind == SQL_KIND:
                user_sql += 1
    kind_list = []
    for kind, n in counts.items():
        spec = kinds.get(kind)
        kind_list.append(
            {"kind": kind, "safety_class": spec.safety_class if spec else "R1", "queries": n}
        )
    warnings: list[str] = []
    tid = str(template.get("id"))
    if overrides_builtin:
        warnings.append(f"replaces the built-in template {tid}")
    classes = {k["safety_class"] for k in kind_list}
    if "R2" in classes:
        warnings.append(
            "reads with an operation that is read-only only through the account's rights "
            "(safety class R2): use a least-privilege account"
        )
    if "X" in classes:
        warnings.append("runs shipped commands on the target, referenced by id (safety class X)")
    if user_sql:
        warnings.append(
            f"{user_sql} SQL statement(s): needs the setting infra_user_sql_allowed in a "
            "user template"
        )
    if not template.get("verified"):
        warnings.append("not verified on real equipment")
    requires = template.get("requires") or {}
    # [1.11 stage D] a retired area toggle (RETIRED_FEATURES) is no longer required: always on
    from netmon.services.features import RETIRED_FEATURES

    feature = requires.get("feature")
    return {
        "template_id": tid,
        "schema": 2,
        "version": int(template.get("version") or 1),
        "source": source,
        "overrides_builtin": bool(overrides_builtin),
        "kinds": kind_list,
        "reads": reads,
        "hosts": "bound_device_only",
        "by_reference": by_reference,
        "user_sql": user_sql,
        # [1.11 F] plus the collector switch (stage E `requires.collector`), which is one
        "features_required": [
            f
            for f in (feature, requires.get("collector"))
            if isinstance(f, str) and f and f not in RETIRED_FEATURES
        ],
        "warnings": warnings,
    }
