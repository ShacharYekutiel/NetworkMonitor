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
    """`item`: [infra-S3] (index, field | None) of an object_list item at fault — the API's loc
    is `["body","params",key,index,field]`."""

    def __init__(self, key: str, message: str, item: tuple[int, str | None] | None = None) -> None:
        super().__init__(f"{key}: {message}")
        self.key = key
        self.message = message
        self.item = item

    @property
    def loc(self) -> list[Any]:
        out: list[Any] = ["body", "params", self.key]
        if self.item is not None:
            out.append(self.item[0])
            if self.item[1] is not None:
                out.append(self.item[1])
        return out


class SnapshotTooLarge(ValueError):
    def __init__(self, size: int, limit: int) -> None:
        super().__init__(f"snapshot of {size} bytes is above {limit}")
        self.size = size
        self.limit = limit


def sensor_type_for(source: str) -> str:
    return SOURCE_SENSOR_TYPE.get(source, "app_probe")


# ------------------------------------------------------------------ params
def type_message(spec: Mapping[str, Any]) -> str:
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
    if t == "object_list":
        return "must be a list of items"
    if t == "binding_list":  # [infra-S7]
        return f"must be a list of at most {spec['max_items']} binding ids"
    return "must be true or false"


def validate_params(
    template: Mapping[str, Any],
    given: Mapping[str, Any] | None,
    base: Mapping[str, Any] | None = None,
    *,
    list_max_items: int | None = None,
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
        if spec["type"] == "object_list":  # [infra-S3] S3-11, IT.8.5a
            problem = schema2.object_list_problem(spec, value, list_max_items)
            if problem is not None:
                index, field, msg = problem
                raise ParamError(key, msg, None if index is None else (index, field))
            if spec.get("required") and not value:
                raise ParamError(key, "a value is required")
            out[key] = schema2.object_list_items(spec, value)
            continue
        if not schema2.validate_param_value(spec, value):
            raise ParamError(key, f"invalid value: {type_message(spec)}")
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
    whole = kind == "http_get" and schema2.param_ref(fields.get("path")) is not None
    out = schema2.substitute_refs(dict(fields), params)
    # [hotfix 1.9.1] a `vhost` from a parameter (http_get, probe tls_cert): bound empty → no vhost
    # at all (the request is exactly the one without the key); bound → a host name, checked here
    # so a bad value is refused at bind instead of failing every run
    vref = schema2.param_ref(fields.get("vhost")) if kind in ("http_get", "probe") else None
    if vref is not None:
        if out.get("vhost") in (None, ""):
            out.pop("vhost", None)
        else:
            try:
                out["vhost"] = http_get.check_vhost(out["vhost"])
            except KindFieldError as exc:
                raise ParamError(vref, exc.message) from None
    if whole:  # [infra-S3] a whole path from a param: checked like a path in the file
        try:
            http_get.check_path(out.get("path"))
        except KindFieldError as exc:
            raise ParamError(str(schema2.param_ref(fields.get("path"))), exc.message) from None
    elif kind == "http_get" and isinstance(out.get("path"), str):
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


# ------------------------------------------------------------------ [infra-S3] for_each expansion
def _item_value(obj: Any, item: Mapping[str, Any]) -> Any:
    from urllib.parse import quote

    ref = schema2.item_ref(obj)
    if ref is not None:
        return copy.deepcopy(item.get(ref))
    if isinstance(obj, dict):
        return {k: _item_value(v, item) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_item_value(v, item) for v in obj]
    if isinstance(obj, str) and "{" in obj:
        text = schema2._ITEM_TEXT_RE.sub(
            lambda m: quote(str(item.get(m.group(1)) or ""), safe=""), obj
        )
        return schema2._ITEM_NAME_RE.sub(
            lambda m: str(item.get(m.group(1)) if item.get(m.group(1)) is not None else ""), text
        )
    return obj


def _copy(
    entry: Mapping[str, Any], item: Mapping[str, Any], key: str, item_key: str
) -> dict[str, Any]:
    """One `for_each` copy: id `<id>__<item id>`, `item: {param, id}`, the item substituted."""
    e = _item_value({k: v for k, v in entry.items() if k != "for_each"}, item)
    e["id"] = f"{entry['id']}__{item[item_key]}"
    e["item"] = {"param": key, "id": item[item_key]}
    return e


def _items(
    template: Mapping[str, Any], params: Mapping[str, Any], key: str, when: str | None = None
) -> tuple[str, list[dict[str, Any]]]:
    """(item key, the items) — [infra-S7] with `when` (`for_each_when`), only the items whose
    boolean field is true."""
    spec = next(p for p in template.get("params") or [] if p["key"] == key)
    items = list(params.get(key) or [])
    if when:
        items = [it for it in items if it.get(when) is True]
    return spec["item_key"], items


def _item_bounds(sensor: dict[str, Any], item: Mapping[str, Any]) -> None:
    """[infra-S7] A copy's `{setting, item}` bounds carry the item's value (`value`; null / 0 =
    follow the setting, `collector.bounds.resolve_ref`)."""
    for ch in sensor.get("channels") or []:
        for ref in (ch.get("bounds_from") or {}).values():
            if isinstance(ref, dict) and isinstance(ref.get("item"), str):
                ref["value"] = copy.deepcopy(item.get(ref["item"]))


def expand(
    template: Mapping[str, Any], params: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(queries, sensors) with every `for_each` entry expanded per item of its list."""
    queries: list[dict[str, Any]] = []
    for q in template.get("queries") or []:
        if not q.get("for_each"):
            queries.append(q)
            continue
        ik, items = _items(template, params, q["for_each"], q.get("for_each_when"))
        queries += [_copy(q, it, q["for_each"], ik) for it in items]
    sensors: list[dict[str, Any]] = []
    for sd in template.get("sensors") or []:
        if not sd.get("for_each"):
            sensors.append(sd)
            continue
        ik, items = _items(template, params, sd["for_each"], sd.get("for_each_when"))
        for it in items:
            c = _copy(sd, it, sd["for_each"], ik)
            c["query"] = f"{sd['query']}__{it[ik]}"
            _item_bounds(c, it)
            sensors.append(c)
    return queries, sensors


NOT_ENCRYPTED = "not encrypted: plain HTTP (no credentials are sent)"


def _item_note(q: Mapping[str, Any], params: Mapping[str, Any]) -> str | None:
    """[infra-S3] A per-item note for the bind preview: an `http_get` over plain http."""
    for part in q.get("variants") or [q]:
        if part.get("kind") != "http_get":
            continue
        try:
            scheme = schema2.substitute_refs((part.get("fields") or {}).get("scheme"), params)
        except KeyError:
            continue
        if scheme == "http":
            return NOT_ENCRYPTED
    return None


def item_warnings(template: Mapping[str, Any], params: Mapping[str, Any]) -> list[str]:
    """[infra-S3] `BindingPreview.warnings` lines for the items' notes (`<query>: <note>`)."""
    return [f"{r['query']}: {r['note']}" for r in item_results(template, params) if r["note"]]


def _expect_item(
    template: Mapping[str, Any], q: Mapping[str, Any], part: Mapping[str, Any]
) -> str | None:
    """[infra-S7] The item field an `http_get` copy's `expect_status` came from, or None."""
    for tq in template.get("queries") or []:
        if str(q["id"]).startswith(f"{tq['id']}__") and tq.get("for_each"):
            for tp in tq.get("variants") or [tq]:
                ref = schema2.item_ref((tp.get("fields") or {}).get("expect_status"))
                if ref and tp.get("kind") == part.get("kind"):
                    return ref
    return None


def item_results(template: Mapping[str, Any], params: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Per expanded query: `{param, id, index, query, ok, message, note}` — every copy checked by
    its kind's field schema (and an event log against `event_logs`); the dry run lists them."""
    from netmon.infra import kinds

    queries, _ = expand(template, params)
    out = []
    for q in queries:
        it = q.get("item")
        if not it:
            continue
        ids = [
            x.get(_items(template, params, it["param"])[0]) for x in params.get(it["param"]) or []
        ]
        msg = None
        for part in q.get("variants") or [q]:
            fields = schema2.substitute_refs(part.get("fields") or {}, params)
            try:
                kinds.validate_query_fields(part["kind"], fields, f"queries.{q['id']}")
            except KindFieldError as exc:
                msg = exc.message
                field = _expect_item(template, q, part)
                if field is not None and ".expect_status" in exc.path:  # [infra-S7]
                    msg = f"expect_status item {field} holds a value that is not a status code"
                break
            except KeyError as exc:
                msg = f"unknown param: {exc.args[0]}"
                break
            if part["kind"] == "event_log":
                msg = schema2.log_allowed(fields.get("log"), list(template.get("event_logs") or []))
                if msg is not None:
                    break
        out.append({"param": it["param"], "id": it["id"], "index": ids.index(it["id"]),
                    "query": q["id"], "ok": msg is None, "message": msg,
                    "note": _item_note(q, params)})  # fmt: skip
    return out


def resolve(template: Mapping[str, Any], params: Mapping[str, Any]) -> dict[str, Any]:
    """The binding snapshot (see the module docstring). [infra-S3] `for_each` queries and
    sensors are expanded per item (ids `<id>__<item id>`, `item: {param, id}`); a copy its kind
    refuses → `ParamError` at that item."""
    for r in item_results(template, params):
        if not r["ok"]:
            raise ParamError(r["param"], f"{r['query']}: {r['message']}", (r["index"], None))
    queries, sensors = expand(template, params)
    meta = {k: copy.deepcopy(template.get(k)) for k in TEMPLATE_META_KEYS}
    meta["source"] = "user" if template.get("source") == "user" else "builtin"
    source_template = {
        k: copy.deepcopy(v) for k, v in template.items() if k not in schema2.SOURCE_KEYS
    }
    extra = {  # [infra-S4] only when the template declares them: other snapshots unchanged
        k: copy.deepcopy(template[k]) for k in ("members", "facts") if template.get(k)
    }
    return {
        **extra,
        "format": SNAPSHOT_FORMAT,
        "template": meta,
        "params": copy.deepcopy(dict(params)),
        "queries": [_query(q, params) for q in queries],
        "sensors": copy.deepcopy(sensors),
        "instance_sets": gate_rules(
            schema2.substitute_refs(copy.deepcopy(template.get("instance_sets") or []), params)
        ),
        "rollups": schema2.substitute_refs(copy.deepcopy(template.get("rollups") or []), params),
        "views": copy.deepcopy(template.get("views") or []),
        "dashboards": copy.deepcopy(template.get("dashboards") or []),
        "source_template": source_template,
    }


def gate_rules(sets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """[win-preview] An `exclude` rule with `unless: <param value>` (substituted): dropped while
    the value is true, kept without the key otherwise — the snapshot's rules are plain rules
    (the preview, the sync and `InstanceSet.template_exclude` read them as they are)."""
    for st in sets:
        excl = st.get("exclude")
        if not isinstance(excl, list) or not any("unless" in r for r in excl):
            continue
        st["exclude"] = [
            {k: v for k, v in r.items() if k != "unless"}
            for r in excl
            if r.get("unless") is not True
        ]
    return sets


# ------------------------------------------------------------------ [infra-S7] sets over for_each
def set_queries(snapshot: Mapping[str, Any], set_spec: Mapping[str, Any]) -> list[str]:
    """The snapshot query ids a set reads: its query, or — a set over a `for_each` query
    (`set_spec.for_each`) — every copy `<query>__<item id>` of it, in the snapshot's (item)
    order (none when the list is empty or every item is off by `for_each_when`)."""
    base = str(set_spec["query"])
    if not set_spec.get("for_each"):
        return [base]
    return [
        str(q["id"])
        for q in snapshot.get("queries") or []
        if (q.get("item") or {}).get("param") == set_spec["for_each"]
        and str(q["id"]) == f"{base}__{q['item']['id']}"
    ]


def union_rows(
    snapshot: Mapping[str, Any], results_by_copy: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The rows of a set over a `for_each` query: the union of the copies' rows (copy id →
    its rows, or an object with `.rows`), in the snapshot's order, each row gaining `item`
    (the copy's item id). Every other field is kept as is (`member` of an `each_member`
    copy, its failure rows `{member, alive: 0, status}` included)."""
    item_of = {
        str(q["id"]): (q.get("item") or {}).get("id")
        for q in snapshot.get("queries") or []
        if q.get("item")
    }
    out: list[dict[str, Any]] = []
    for qid in [q for q in item_of if q in results_by_copy]:
        res = results_by_copy[qid]
        rows = getattr(res, "rows", res) or []
        out += [{**dict(r), schema2.ITEM_FIELD: item_of[qid]} for r in rows]
    return out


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
    variant (None: no variant applies), or of the query itself when it has no variants.

    [infra-S6] A `for_each_member` query's fields carry `for_each_member: true` (the `psrp`
    session binds the entry's member parameter per member server from it, IT.11.11)."""
    if q.get("variants"):
        if variant is None or not 0 <= variant < len(q["variants"]):
            return None
        v = q["variants"][variant]
        out = {
            "kind": v["kind"],
            "source": v["source"],
            "fields": v["fields"],
            "row_fields": v.get("row_fields"),
            "verified": bool(v.get("verified")),
        }
    else:
        out = {
            "kind": q["kind"],
            "source": q["source"],
            "fields": q["fields"],
            "row_fields": q.get("row_fields"),
            "verified": None,
        }
    if q.get("for_each_member"):
        out["fields"] = {**(out["fields"] or {}), "for_each_member": True}
    return out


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
