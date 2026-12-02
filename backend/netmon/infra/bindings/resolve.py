"""[infra-F0] Binding snapshot resolution (architecture § IT.3.6; data-model § `template_bindings`).

Pure functions over the loader's normalised schema-2 template (`templates.schema2.validate`):

- `validate_params(template, given, base)` → the binding's params (defaults filled, every value
  checked against the template's `params`), or `ParamError(key, message)`;
- `instance_key(template, params)` → the value of the template's `instance_param` ('' without);
- `resolve(template, params)` → the **snapshot** stored in `template_bindings.resolved`: the
  template's queries (every variant kept), sensors, sets, rollups, views and dashboards as bound,
  with the params substituted into the typed fields. The collector reads the snapshot, never the
  registry: a template file that changes or disappears changes nothing until an upgrade.

The snapshot also keeps the normalised template it was resolved from (`source_template`), so a
params change re-resolves from the **same** template version (api.md `PATCH /api/bindings/{id}`)
and the upgrade preview diffs against what was bound, whatever the registry holds now."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from typing import Any

from netmon.infra.kinds import http_get
from netmon.infra.kinds.base import KindFieldError
from netmon.templates import schema2

SNAPSHOT_FORMAT = 1
# binding-only sensor type of each source (data-model § [infra-F0] Sensor types)
SOURCE_SENSOR_TYPE: dict[str, str] = {
    "http": "app_probe",
    "synthetic": "app_probe",
    "ldap": "app_probe",
    "winrm": "win_query",
    "psrp": "win_query",
    "vsphere": "vsphere",
    "storage_api": "storage_api",
    "db": "db_query",
    "ssh": "ssh_query",
    "exporter": "exporter",
    "redfish": "redfish",
    "ipmi": "ipmi",
}
TEMPLATE_META_KEYS = (
    "id",
    "version",
    "name",
    "vendor",
    "verified",
    "requires",
    "applies_to",
    "priority_class",
    "version_probe",
    "supported_versions",
    "best_effort_below",
    "coverage_date",
    "instance_param",
)


class ParamError(ValueError):
    def __init__(self, key: str, message: str) -> None:
        super().__init__(f"{key}: {message}")
        self.key = key
        self.message = message


class SnapshotTooLarge(ValueError):
    def __init__(self, size: int, limit: int) -> None:
        super().__init__(f"snapshot of {size} bytes is above {limit}")
        self.size = size
        self.limit = limit


def sensor_type_for(source: str) -> str:
    return SOURCE_SENSOR_TYPE.get(source, "app_probe")


# ------------------------------------------------------------------ params
def _type_message(spec: Mapping[str, Any]) -> str:
    t = spec["type"]
    if t in ("integer", "number"):
        lo, hi = spec.get("min"), spec.get("max")
        rng = (
            ""
            if lo is None and hi is None
            else f" ({lo if lo is not None else ''}-{hi if hi is not None else ''})"
        )
        return f"must be {'an integer' if t == 'integer' else 'a number'}{rng}"
    if t == "string":
        return f"must be a string of at most {spec['max_len']} characters"
    if t == "string_list":
        return (
            f"must be a list of at most {spec['max_items']} strings of at most "
            f"{spec['max_len']} characters"
        )
    if t == "enum":
        return f"must be one of {', '.join(schema2.enum_values(spec))}"
    return "must be true or false"


def validate_params(
    template: Mapping[str, Any],
    given: Mapping[str, Any] | None,
    base: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The full params of a binding: `base` (the binding's current params, for a PATCH) or the
    template defaults, overlaid with `given`. Unknown keys, wrong types and a `required` param
    left at an empty value are refused (`ParamError`)."""
    specs = {p["key"]: p for p in template.get("params") or []}
    given = dict(given or {})
    for key in given:
        if key not in specs:
            raise ParamError(str(key), f"unknown param: {key}")
    out: dict[str, Any] = {}
    for key, spec in specs.items():
        if key in given:
            value = given[key]
        elif base is not None and key in base:
            value = base[key]
        else:
            value = spec["default"]
        if value is None and spec.get("required"):  # [F0-04c] required, no default, not given
            raise ParamError(key, "a value is required")
        if not schema2.validate_param_value(spec, value):
            raise ParamError(key, f"invalid value: {_type_message(spec)}")
        if spec.get("required") and value in ("", []):
            raise ParamError(key, "a value is required")
        out[key] = copy.deepcopy(value)
    return out


def instance_key(template: Mapping[str, Any], params: Mapping[str, Any]) -> str:
    ip = template.get("instance_param")
    if not ip:
        return ""
    return str(params.get(ip) or "")[:128]


# ------------------------------------------------------------------ substitution
def substitute_fields(
    kind: str | None, fields: Mapping[str, Any] | None, params: Mapping[str, Any]
) -> Any:
    """A query's kind fields with the params put into the typed fields (`{param: key}`) and,
    for `http_get`, into the path's text segments (percent-encoded, one segment each)."""
    if fields is None:
        return None
    out = schema2.substitute_refs(dict(fields), params)
    if kind == "http_get" and isinstance(out.get("path"), str):
        try:
            out["path"] = http_get.substitute_path(out["path"], params)
        except KindFieldError as exc:
            raise ParamError("", exc.message) from None
    return out


def _query(q: Mapping[str, Any], params: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(dict(q))
    out["fields"] = substitute_fields(q.get("kind"), q.get("fields"), params)
    if q.get("variants"):
        out["variants"] = [
            {**copy.deepcopy(v), "fields": substitute_fields(v["kind"], v["fields"], params)}
            for v in q["variants"]
        ]
    return out


def resolve(template: Mapping[str, Any], params: Mapping[str, Any]) -> dict[str, Any]:
    """The binding snapshot (see the module docstring)."""
    meta = {k: copy.deepcopy(template.get(k)) for k in TEMPLATE_META_KEYS}
    meta["source"] = "user" if template.get("source") == "user" else "builtin"
    source_template = {
        k: copy.deepcopy(v) for k, v in template.items() if k not in schema2.SOURCE_KEYS
    }
    return {
        "format": SNAPSHOT_FORMAT,
        "template": meta,
        "params": copy.deepcopy(dict(params)),
        "queries": [_query(q, params) for q in template.get("queries") or []],
        "sensors": copy.deepcopy(template.get("sensors") or []),
        "instance_sets": schema2.substitute_refs(
            copy.deepcopy(template.get("instance_sets") or []), params
        ),
        "rollups": schema2.substitute_refs(copy.deepcopy(template.get("rollups") or []), params),
        "views": copy.deepcopy(template.get("views") or []),
        "dashboards": copy.deepcopy(template.get("dashboards") or []),
        "source_template": source_template,
    }


def snapshot_size(snapshot: Mapping[str, Any]) -> int:
    return len(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def check_size(snapshot: Mapping[str, Any], limit: int) -> None:
    size = snapshot_size(snapshot)
    if size > limit:
        raise SnapshotTooLarge(size, limit)


def digest(template: Mapping[str, Any]) -> str:
    """`resolved_digest`: SHA-256 of the canonical JSON of the whole normalised template."""
    return schema2.template_digest(template)


# ------------------------------------------------------------------ snapshot lookups
def query_of(snapshot: Mapping[str, Any], query_id: str) -> dict[str, Any] | None:
    for q in snapshot.get("queries") or []:
        if q["id"] == query_id:
            return q
    return None


def set_of(snapshot: Mapping[str, Any], set_id: str) -> dict[str, Any] | None:
    for s in snapshot.get("instance_sets") or []:
        if s["id"] == set_id:
            return s
    return None


def sources(snapshot: Mapping[str, Any]) -> list[str]:
    """The collector sources the snapshot's queries use (first-seen order)."""
    return list(dict.fromkeys(str(q["source"]) for q in snapshot.get("queries") or []))


def effective(q: Mapping[str, Any], variant: int | None) -> dict[str, Any] | None:
    """The query as it runs: `{kind, source, fields, row_fields, verified}` of the chosen
    variant (None: no variant applies), or of the query itself when it has no variants."""
    if q.get("variants"):
        if variant is None or not 0 <= variant < len(q["variants"]):
            return None
        v = q["variants"][variant]
        return {
            "kind": v["kind"],
            "source": v["source"],
            "fields": v["fields"],
            "row_fields": v.get("row_fields"),
            "verified": bool(v.get("verified")),
        }
    return {
        "kind": q["kind"],
        "source": q["source"],
        "fields": q["fields"],
        "row_fields": q.get("row_fields"),
        "verified": None,
    }


def scalar_sensors(snapshot: Mapping[str, Any], lang: str) -> list[dict[str, Any]]:
    """The binding's scalar and rollup sensors (the ones a bind creates; instance sensors are
    the set sync's): `{key, name, channels, query, kind: "sensor" | "rollup", def}`."""
    out = []
    for s in snapshot.get("sensors") or []:
        out.append(
            {
                "key": s["id"],
                "name": l10n(s["name"], lang),
                "channels": [c["key"] for c in s["channels"]],
                "query": s["query"],
                "kind": "sensor",
                "def": s,
            }
        )
    for r in snapshot.get("rollups") or []:
        st = set_of(snapshot, r["set"])
        out.append(
            {
                "key": r["id"],
                "name": l10n(r["name"], lang),
                "channels": [c["key"] for c in r["channels"]],
                "query": st["query"] if st else None,
                "kind": "rollup",
                "def": r,
            }
        )
    return out


def l10n(name: Any, lang: str) -> str:
    if isinstance(name, Mapping):
        return str(name.get(lang) or name.get("en") or "")
    return str(name or "")
