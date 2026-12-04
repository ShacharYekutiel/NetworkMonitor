"""[dash-D1] Validator / normaliser of the dashboard definition document (data-model.md
§ [dash-D1] Definition document, `"schema": 1`).

Pure: no database access, no I/O. The same function validates API writes, imports and (F0)
template dashboards. References (sensor / device / group ids, variables' defaults) are never
looked up: a missing target is a render state (`not_found`), so a save never fails because an
object was deleted. Id `0` is accepted wherever an id is expected: it is the "unresolved import
reference" of api.md § Import / export (stored as id 0, rendered `not_found`).

`validate(doc, ctx)` returns the normalised document (every key present, defaults filled,
widgets sorted by `(y, x)`) or raises `DefinitionInvalid` with every problem found (at most
`MAX_ISSUES`, first problems first), each `{loc, msg, code}` with the reason codes of the
contract (`details[]` of `422 validation_error`).
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from netmon.dashboards.builtin import BLOCKS

# Set to True by [infra-F0] when it is merged: the binding kinds `view` and `template_sensor`,
# the scope `binding_id`, the selector key `template` and the variable type `binding`.
# [infra-F0] F0-06 (the views engine) turned it on.
INFRA_BINDINGS_AVAILABLE = True

MAX_ISSUES = 50
MAX_NESTING = 32
SCHEMA = 1

WIDGET_TYPES = (
    "value",
    "gauge",
    "status_grid",
    "status_list",
    "table",
    "chart",
    "top_n",
    "text",
    "builtin",
)
VARIABLE_TYPES = ("device", "group", "binding")
STATUSES = ("up", "warning", "down", "unreachable", "paused", "unknown")
SELECTOR_OF = ("sensors", "devices", "groups")
TABLE_COLUMNS = (
    "name",
    "device",
    "group",
    "type",
    "status",
    "value",
    "since",
    "message",
    "address",
)
CHART_RANGES = ("1h", "6h", "24h", "7d", "30d", "90d")
ORDERS = ("desc", "asc")
INFRA_KINDS = ("view", "template_sensor")
KINDS = ("sensor", "series", "selector", "builtin", *INFRA_KINDS)
ALLOWED_KINDS: dict[str, tuple[str, ...]] = {
    "value": ("sensor", "template_sensor"),
    "gauge": ("sensor", "template_sensor"),
    "chart": ("series", "selector", "template_sensor"),
    # [infra-S3] S3-13 template_sensor over every copy of a `for_each` sensor (template rules in
    # templates/schema2.py; evaluation S3-14)
    "status_grid": ("selector", "view", "template_sensor"),
    "status_list": ("selector", "view", "template_sensor"),
    "table": ("selector", "view", "template_sensor"),
    "top_n": ("selector",),
    "text": (),
    "builtin": ("builtin",),
}
TEXT_MAX_BYTES = 4096
# [infra-S3] S3-13 options of a widget over `for_each` copies (template_sensor bind only; in the
# normalised form only when given, so existing definitions and template digests are unchanged)
COPY_AGGREGATES = ("sum", "max", "min", "count_not_up")
COPY_ORDERS = ("item", "status")
NEEDS_INFRA = "needs infrastructure foundations"

_VAR_KEY = re.compile(r"^[a-z][a-z0-9_]{0,15}$")
_WIDGET_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

Loc = tuple[str | int, ...]


@dataclass(frozen=True)
class Context:
    """Limits (settings, data-model § [dash-D1] Limits) and what this build supports."""

    max_widgets: int = 60
    max_variables: int = 3
    max_chart_series: int = 8
    definition_max_bytes: int = 262_144
    infra_bindings: bool = field(default_factory=lambda: INFRA_BINDINGS_AVAILABLE)
    # registered sensor types for `selector.sensor_types`; None = the poller's registry
    sensor_types: frozenset[str] | None = None


@dataclass(frozen=True)
class Issue:
    loc: Loc
    msg: str
    code: str

    def as_dict(self) -> dict[str, Any]:
        return {"loc": list(self.loc), "msg": self.msg, "code": self.code}


class DefinitionInvalid(ValueError):
    def __init__(self, issues: list[Issue]) -> None:
        super().__init__(f"{len(issues)} problem(s) in the dashboard definition")
        self.issues = issues

    def details(self) -> list[dict[str, Any]]:
        return [i.as_dict() for i in self.issues]


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v: Any) -> bool:
    return (_is_int(v) or isinstance(v, float)) and math.isfinite(v)


def _depth(doc: Any) -> int:
    """Nesting depth of lists / objects (iterative: a hostile document cannot overflow)."""
    deepest, stack = 0, [(doc, 1)]
    while stack:
        node, d = stack.pop()
        if isinstance(node, dict):
            children: Iterable[Any] = node.values()
        elif isinstance(node, list):
            children = node
        else:
            continue
        deepest = max(deepest, d)
        if deepest > MAX_NESTING:
            break
        stack.extend((c, d + 1) for c in children)
    return deepest


def _registered_sensor_types() -> frozenset[str]:
    from netmon.poller.sensor_types import SENSOR_TYPES_ORDER

    return frozenset(SENSOR_TYPES_ORDER)


class _Checker:
    def __init__(self, ctx: Context, base: Loc) -> None:
        self.ctx = ctx
        self.base = base
        self.issues: list[Issue] = []
        self.var_types: dict[str, str] = {}

    # ------------------------------------------------------------------ reporting
    def add(self, loc: Loc, msg: str, code: str) -> None:
        if len(self.issues) < MAX_ISSUES:
            self.issues.append(Issue(self.base + loc, msg, code))

    def obj(
        self, v: Any, loc: Loc, allowed: tuple[str, ...], required: tuple[str, ...] = ()
    ) -> bool:
        """`v` is an object with only `allowed` keys and every `required` key."""
        if not isinstance(v, dict):
            self.add(loc, "must be an object", "invalid_value")
            return False
        for k in v:
            if k not in allowed:
                self.add((*loc, str(k)), "unknown key", "unknown_key")
        for k in required:
            if k not in v:
                self.add((*loc, k), "required", "missing_key")
        return True

    # ------------------------------------------------------------------ scalars
    def id_or_none(self, v: Any, loc: Loc) -> int | None:
        if v is None:
            return None
        return self.id(v, loc)

    def id(self, v: Any, loc: Loc) -> int:
        if not _is_int(v) or v < 0:
            self.add(loc, "must be an id (an integer, 0 = unresolved reference)", "invalid_value")
            return 0
        return v

    def int_range(self, v: Any, loc: Loc, lo: int, hi: int, code: str = "invalid_value") -> int:
        if not _is_int(v):
            self.add(loc, "must be an integer", "invalid_value")
            return lo
        if not lo <= v <= hi:
            self.add(loc, f"must be between {lo} and {hi}", code)
        return v

    def boolean(self, v: Any, loc: Loc) -> bool:
        if not isinstance(v, bool):
            self.add(loc, "must be true or false", "invalid_value")
            return False
        return v

    def enum(self, v: Any, loc: Loc, values: tuple[Any, ...], code: str = "invalid_value") -> Any:
        if isinstance(v, bool) or v not in values:
            self.add(loc, "must be one of: " + ", ".join(str(x) for x in values), code)
        return v

    def string(self, v: Any, loc: Loc, max_len: int) -> str:
        if not isinstance(v, str):
            self.add(loc, "must be a string", "invalid_value")
            return ""
        if not 1 <= len(v) <= max_len:
            self.add(loc, f"must be 1 to {max_len} characters", "invalid_value")
        return v

    def str_or_none(self, v: Any, loc: Loc, max_len: int) -> str | None:
        return None if v is None else self.string(v, loc, max_len)

    def l10n(self, v: Any, loc: Loc, max_len: int) -> str | dict[str, str]:
        """A string, or `{"en", "he"?}` (normalised to both keys, `he` defaulting to `en`)."""
        if isinstance(v, str):
            return self.string(v, loc, max_len)
        if not self.obj(v, loc, ("en", "he"), ("en",)):
            return ""
        en = self.string(v["en"], (*loc, "en"), max_len) if "en" in v else ""
        he = self.string(v["he"], (*loc, "he"), max_len) if "he" in v else en
        return {"en": en, "he": he}

    def options(self, v: Any, loc: Loc, defaults: dict[str, Any]) -> dict[str, Any]:
        """Known keys over defaults (unknown keys reported)."""
        if v is None:
            return dict(defaults)
        if not self.obj(v, loc, tuple(defaults)):
            return dict(defaults)
        return {k: v.get(k, d) for k, d in defaults.items()}

    # ------------------------------------------------------------------ document
    def document(self, doc: Any) -> dict[str, Any]:
        if not self.obj(doc, (), ("schema", "variables", "widgets", "mobile"), ("schema",)):
            return {}
        if "schema" in doc and (not _is_int(doc["schema"]) or doc["schema"] != SCHEMA):
            self.add(
                ("schema",),
                f"unsupported schema (this version reads {SCHEMA})",
                "schema_unsupported",
            )
        variables = self.variables(doc.get("variables", []))
        widgets = self.widgets(doc.get("widgets", []))
        ids = {w["id"] for w in widgets if isinstance(w.get("id"), str)}
        mobile = self.mobile(doc.get("mobile"), ids)
        return {
            "schema": SCHEMA,
            "variables": variables,
            "widgets": sorted(widgets, key=lambda w: (w["y"], w["x"])),
            "mobile": mobile,
        }

    # ------------------------------------------------------------------ variables
    def variables(self, v: Any) -> list[dict[str, Any]]:
        loc: Loc = ("variables",)
        if not isinstance(v, list):
            self.add(loc, "must be a list", "invalid_value")
            return []
        if len(v) > self.ctx.max_variables:
            self.add(
                loc,
                f"at most {self.ctx.max_variables} variables (setting dashboards_max_variables)",
                "too_many_variables",
            )
        out = [self.variable(item, (*loc, i)) for i, item in enumerate(v)]
        return [x for x in out if x is not None]

    def variable(self, v: Any, loc: Loc) -> dict[str, Any] | None:
        if not self.obj(
            v, loc, ("key", "type", "label", "default", "filter"), ("key", "type", "label")
        ):
            return None
        key = v.get("key")
        if "key" in v:
            if not isinstance(key, str) or not _VAR_KEY.match(key):
                self.add((*loc, "key"), "must match ^[a-z][a-z0-9_]{0,15}$", "invalid_value")
                key = None
            elif key in self.var_types:
                self.add((*loc, "key"), "variable key used twice", "variable_key_duplicate")
        vtype = v.get("type")
        allowed = VARIABLE_TYPES if self.ctx.infra_bindings else ("device", "group")
        if "type" in v and (not isinstance(vtype, str) or vtype not in allowed):
            msg = NEEDS_INFRA if vtype == "binding" else "must be one of: " + ", ".join(allowed)
            self.add((*loc, "type"), msg, "variable_type_unknown")
            vtype = None
        if isinstance(key, str) and key not in self.var_types and vtype is not None:
            self.var_types[key] = vtype
        label = self.l10n(v["label"], (*loc, "label"), 64) if "label" in v else ""
        default = self.id_or_none(v.get("default"), (*loc, "default"))
        return {
            "key": key,
            "type": vtype,
            "label": label,
            "default": default,
            "filter": self.variable_filter(vtype, v.get("filter"), (*loc, "filter")),
        }

    def variable_filter(self, vtype: str | None, v: Any, loc: Loc) -> dict[str, Any]:
        if vtype == "device":
            f = self.options(v, loc, {"group_id": None})
            return {"group_id": self.id_or_none(f["group_id"], (*loc, "group_id"))}
        if vtype == "group":
            f = self.options(v, loc, {"parent_group_id": None})
            return {
                "parent_group_id": self.id_or_none(f["parent_group_id"], (*loc, "parent_group_id"))
            }
        if vtype == "binding":
            if not self.obj(v, loc, ("template",), ("template",)):
                return {"template": ""}
            t = v.get("template")
            return {"template": self.string(t, (*loc, "template"), 64) if "template" in v else ""}
        return {}

    # ------------------------------------------------------------------ widgets
    def widgets(self, v: Any) -> list[dict[str, Any]]:
        loc: Loc = ("widgets",)
        if not isinstance(v, list):
            self.add(loc, "must be a list", "invalid_value")
            return []
        if len(v) > self.ctx.max_widgets:
            self.add(
                loc,
                f"at most {self.ctx.max_widgets} widgets (setting dashboards_max_widgets)",
                "too_many_widgets",
            )
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        boxes: list[tuple[int, str, tuple[int, int, int, int]]] = []
        for i, item in enumerate(v):
            w = self.widget(item, (*loc, i))
            if w is None:
                continue
            wid = w["id"]
            if isinstance(wid, str):
                if wid in seen:
                    self.add((*loc, i, "id"), "widget id used twice", "widget_id_duplicate")
                seen.add(wid)
            if w.pop("_box_ok"):
                boxes.append((i, str(wid), (w["x"], w["y"], w["w"], w["h"])))
            out.append(w)
        self.overlaps(boxes)
        return out

    def overlaps(self, boxes: list[tuple[int, str, tuple[int, int, int, int]]]) -> None:
        for a in range(len(boxes)):
            ia, ida, (ax, ay, aw, ah) = boxes[a]
            for b in range(a + 1, len(boxes)):
                ib, idb, (bx, by, bw, bh) = boxes[b]
                if ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah:
                    self.add(("widgets", ia), f"overlaps widget {idb}", "widget_overlap")
                    self.add(("widgets", ib), f"overlaps widget {ida}", "widget_overlap")

    def widget(self, v: Any, loc: Loc) -> dict[str, Any] | None:
        keys = ("id", "type", "x", "y", "w", "h", "title", "bind", "options")
        if not self.obj(v, loc, keys, ("id", "type", "x", "y", "w", "h")):
            return None
        wid = v.get("id")
        if "id" in v and (not isinstance(wid, str) or not _WIDGET_ID.match(wid)):
            self.add((*loc, "id"), "must match ^[a-z0-9][a-z0-9_-]{0,31}$", "invalid_value")
            wid = None
        wtype = v.get("type")
        if "type" in v and (not isinstance(wtype, str) or wtype not in WIDGET_TYPES):
            self.add((*loc, "type"), "unknown widget type", "widget_type_unknown")
            wtype = None
        n = len(self.issues)
        x = self.int_range(v.get("x", 0), (*loc, "x"), 0, 11, "widget_out_of_grid")
        y = self.int_range(v.get("y", 0), (*loc, "y"), 0, 9999, "widget_out_of_grid")
        w = self.int_range(v.get("w", 1), (*loc, "w"), 1, 12, "widget_out_of_grid")
        h = self.int_range(v.get("h", 1), (*loc, "h"), 1, 48, "widget_out_of_grid")
        box_ok = len(self.issues) == n and all(k in v for k in ("x", "y", "w", "h"))
        if box_ok and x + w > 12:
            self.add((*loc, "w"), "x + w must be at most 12", "widget_out_of_grid")
            box_ok = False
        title = v.get("title")
        if title is not None:
            title = self.l10n(title, (*loc, "title"), 128)
        bind = self.bind(wtype, v.get("bind"), (*loc, "bind")) if wtype else None
        options = self.widget_options(wtype, bind, v.get("options"), (*loc, "options"))
        return {
            "id": wid,
            "type": wtype,
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "title": title,
            "bind": bind,
            "options": options,
            "_box_ok": box_ok,
        }

    # ------------------------------------------------------------------ bindings
    def bind(self, wtype: str, v: Any, loc: Loc) -> dict[str, Any] | None:
        allowed = ALLOWED_KINDS[wtype]
        if v is None:
            if allowed:
                self.add(loc, "this widget type needs a binding", "binding_missing")
            return None
        if not isinstance(v, dict):
            self.add(loc, "must be an object or null", "invalid_value")
            return None
        if not v:
            self.add(loc, "this widget type needs a binding", "binding_missing")
            return None
        if len(v) > 1:
            self.add(loc, "exactly one binding kind", "invalid_value")
            return None
        kind, body = next(iter(v.items()))
        kloc = (*loc, kind)
        if kind not in KINDS:
            self.add(kloc, "unknown binding kind", "unknown_key")
            return None
        if kind in INFRA_KINDS and not self.ctx.infra_bindings:
            self.add(kloc, NEEDS_INFRA, "binding_not_allowed")
            return None
        if kind not in allowed:
            self.add(kloc, f"not allowed for a {wtype} widget", "binding_not_allowed")
            return None
        return {kind: getattr(self, f"kind_{kind}")(wtype, body, kloc)}

    def kind_sensor(self, wtype: str, v: Any, loc: Loc) -> dict[str, Any]:
        if not self.obj(v, loc, ("sensor_id", "channel"), ("sensor_id",)):
            return {"sensor_id": 0, "channel": None}
        return {
            "sensor_id": self.id(v["sensor_id"], (*loc, "sensor_id")) if "sensor_id" in v else 0,
            "channel": self.str_or_none(v.get("channel"), (*loc, "channel"), 64),
        }

    def kind_series(self, wtype: str, v: Any, loc: Loc) -> list[dict[str, Any]]:
        if not isinstance(v, list):
            self.add(loc, "must be a list", "invalid_value")
            return []
        cap = self.ctx.max_chart_series
        if not 1 <= len(v) <= cap:
            self.add(
                loc, f"1 to {cap} series (setting dashboards_max_chart_series)", "invalid_value"
            )
        out, seen = [], set()
        for i, item in enumerate(v):
            s = self.kind_sensor(wtype, item, (*loc, i))
            pair = (s["sensor_id"], s["channel"])
            if pair in seen and s["sensor_id"]:
                self.add((*loc, i), "the same series twice", "invalid_value")
            seen.add(pair)
            out.append(s)
        return out

    def kind_selector(self, wtype: str, v: Any, loc: Loc) -> dict[str, Any]:
        keys = ("of", "scope", "sensor_types", "name_regex", "status", "channel", "template")
        out: dict[str, Any] = {
            "of": "sensors",
            "scope": None,
            "sensor_types": [],
            "name_regex": None,
            "status": [],
            "channel": None,
            "template": None,
        }
        if not self.obj(v, loc, keys, ("of",)):
            return out
        of = v.get("of", "sensors")
        if "of" in v:
            self.enum(of, (*loc, "of"), SELECTOR_OF)
        out["of"] = of
        if wtype in ("chart", "top_n") and of != "sensors":
            self.add((*loc, "of"), f"a {wtype} widget reads sensors", "invalid_value")
        out["scope"] = self.scope(v.get("scope"), (*loc, "scope"), nullable=True)
        out["sensor_types"] = self.sensor_types(
            v.get("sensor_types", []), (*loc, "sensor_types"), of
        )
        out["name_regex"] = self.regex(v.get("name_regex"), (*loc, "name_regex"))
        out["status"] = self.statuses(v.get("status", []), (*loc, "status"))
        channel = v.get("channel")
        if channel is not None:
            channel = self.string(channel, (*loc, "channel"), 64)
            if of != "sensors":
                self.add((*loc, "channel"), "only for of: sensors", "invalid_value")
        elif wtype in ("chart", "top_n"):
            self.add((*loc, "channel"), f"required for a {wtype} widget", "missing_key")
        out["channel"] = channel
        template = v.get("template")
        if template is not None:
            if not self.ctx.infra_bindings:
                self.add((*loc, "template"), NEEDS_INFRA, "binding_not_allowed")
            else:
                template = self.string(template, (*loc, "template"), 64)
        out["template"] = template
        return out

    def sensor_types(self, v: Any, loc: Loc, of: Any) -> list[str]:
        if not isinstance(v, list):
            self.add(loc, "must be a list", "invalid_value")
            return []
        if v and of != "sensors":
            self.add(loc, "only for of: sensors", "invalid_value")
        if len(v) > 16:
            self.add(loc, "at most 16 sensor types", "invalid_value")
        known = self.ctx.sensor_types or _registered_sensor_types()
        out: list[str] = []
        for i, t in enumerate(v):
            if not isinstance(t, str) or t not in known:
                self.add((*loc, i), "unknown sensor type", "invalid_value")
            elif t not in out:
                out.append(t)
        return out

    def regex(self, v: Any, loc: Loc) -> str | None:
        if v is None:
            return None
        if not isinstance(v, str) or not v:
            self.add(loc, "must be a non-empty string or null", "invalid_value")
            return None
        from netmon.util.saferegex import SafePatternError, check_safe

        try:
            check_safe(v, max_len=200, ignorecase=True)
        except SafePatternError as exc:
            self.add(loc, str(exc), "regex_invalid")
        return v

    def statuses(self, v: Any, loc: Loc) -> list[str]:
        if not isinstance(v, list):
            self.add(loc, "must be a list", "invalid_value")
            return []
        out: list[str] = []
        for i, s in enumerate(v):
            if not isinstance(s, str) or s not in STATUSES:
                self.add((*loc, i), "must be one of: " + ", ".join(STATUSES), "invalid_value")
            elif s not in out:
                out.append(s)
        return out

    def scope(
        self, v: Any, loc: Loc, *, nullable: bool, binding_var: bool = False
    ) -> dict[str, Any] | None:
        if v is None:
            if not nullable:
                self.add(loc, "required", "missing_key")
            return None
        if not isinstance(v, dict) or len(v) != 1:
            self.add(loc, "one of group_id, device_id, var, binding_id, device_of", "invalid_value")
            return None
        key, val = next(iter(v.items()))
        if key in ("group_id", "device_id"):
            return {key: self.id(val, (*loc, key))}
        if key == "binding_id":
            if not self.ctx.infra_bindings:
                self.add((*loc, key), NEEDS_INFRA, "binding_not_allowed")
                return None
            return {key: self.id(val, (*loc, key))}
        if key == "var":
            if not isinstance(val, str) or val not in self.var_types:
                self.add((*loc, key), "not a variable of this dashboard", "unknown_variable")
            elif self.var_types[val] == "binding" and not binding_var:
                self.add(
                    (*loc, key), "a device or group variable is needed", "variable_type_mismatch"
                )
            return {key: val}
        if key == "device_of":  # [infra-S3] S3-13: the device of a binding variable's binding
            if not self.ctx.infra_bindings:
                self.add((*loc, key), NEEDS_INFRA, "binding_not_allowed")
                return None
            if not isinstance(val, str) or val not in self.var_types:
                self.add((*loc, key), "not a variable of this dashboard", "unknown_variable")
            elif self.var_types[val] != "binding":
                self.add((*loc, key), "a binding variable is needed", "variable_type_mismatch")
            return {key: val}
        self.add((*loc, str(key)), "unknown key", "unknown_key")
        return None

    def kind_builtin(self, wtype: str, v: Any, loc: Loc) -> dict[str, Any]:
        if not self.obj(v, loc, ("block", "scope"), ("block",)):
            return {"block": None, "scope": None}
        block = v.get("block")
        spec = BLOCKS.get(block) if isinstance(block, str) else None
        if "block" in v and spec is None:
            self.add((*loc, "block"), "unknown block", "invalid_value")
        scope = v.get("scope")
        if scope is not None:
            if not self.obj(scope, (*loc, "scope"), ("group_id",), ("group_id",)):
                scope = None
            else:
                scope = (
                    {"group_id": self.id(scope["group_id"], (*loc, "scope", "group_id"))}
                    if "group_id" in scope
                    else None
                )
                if spec is not None and not spec.scope:
                    self.add((*loc, "scope"), "this block has no scope", "invalid_value")
        return {"block": block, "scope": scope}

    def kind_view(self, wtype: str, v: Any, loc: Loc) -> dict[str, Any]:
        if not self.obj(v, loc, ("template", "view", "scope"), ("template", "view", "scope")):
            return {"template": "", "view": "", "scope": None}
        return {
            "template": self.string(v.get("template"), (*loc, "template"), 64),
            "view": self.string(v.get("view"), (*loc, "view"), 64),
            "scope": self.scope(v.get("scope"), (*loc, "scope"), nullable=False, binding_var=True),
        }

    def kind_template_sensor(self, wtype: str, v: Any, loc: Loc) -> dict[str, Any]:
        keys = ("template", "sensor", "channel", "scope")
        if not self.obj(v, loc, keys, ("template", "sensor", "scope")):
            return {"template": "", "sensor": "", "channel": None, "scope": None}
        return {
            "template": self.string(v.get("template"), (*loc, "template"), 64),
            "sensor": self.string(v.get("sensor"), (*loc, "sensor"), 64),
            "channel": self.str_or_none(v.get("channel"), (*loc, "channel"), 64),
            "scope": self.scope(v.get("scope"), (*loc, "scope"), nullable=False, binding_var=True),
        }

    # ------------------------------------------------------------------ options
    def widget_options(
        self, wtype: str | None, bind: dict[str, Any] | None, v: Any, loc: Loc
    ) -> dict[str, Any]:
        if wtype is None:
            return {}
        return getattr(self, f"opt_{wtype}")(bind or {}, v, loc)

    def copy_options(
        self, bind: dict[str, Any], v: Any, loc: Loc, keys: tuple[str, ...]
    ) -> tuple[Any, dict[str, Any]]:
        """[infra-S3] S3-13 `aggregate` / `copy_order` of a template_sensor widget: taken out of
        `v` (the rest validated as before) and returned when given; with another binding they
        stay in `v` and are reported as unknown keys, as before."""
        if "template_sensor" not in bind or not isinstance(v, dict):
            return v, {}
        rest = {k: x for k, x in v.items() if k not in keys}
        extra = {k: v[k] for k in keys if k in v}
        if "aggregate" in extra:
            self.enum(extra["aggregate"], (*loc, "aggregate"), COPY_AGGREGATES)
        if "copy_order" in extra:
            self.enum(extra["copy_order"], (*loc, "copy_order"), COPY_ORDERS)
        return rest, extra

    def opt_value(self, bind: dict[str, Any], v: Any, loc: Loc) -> dict[str, Any]:
        v, extra = self.copy_options(bind, v, loc, ("aggregate", "copy_order"))
        o = self.options(v, loc, {"sparkline": True, "decimals": None})
        self.boolean(o["sparkline"], (*loc, "sparkline"))
        if o["decimals"] is not None:
            self.int_range(o["decimals"], (*loc, "decimals"), 0, 6)
        return {**o, **extra}

    def opt_gauge(self, bind: dict[str, Any], v: Any, loc: Loc) -> dict[str, Any]:
        o = self.options(v, loc, {"min": None, "max": None})
        ok = True
        for k in ("min", "max"):
            if o[k] is not None and not _is_number(o[k]):
                self.add((*loc, k), "must be a number or null", "invalid_value")
                ok = False
        if ok and o["min"] is not None and o["max"] is not None and not o["min"] < o["max"]:
            self.add((*loc, "max"), "max must be greater than min", "invalid_value")
        return o

    def opt_status_grid(self, bind: dict[str, Any], v: Any, loc: Loc) -> dict[str, Any]:
        v, extra = self.copy_options(bind, v, loc, ("copy_order",))
        o = self.options(v, loc, {"group_by": "none", "show_counts": True})
        self.enum(o["group_by"], (*loc, "group_by"), ("none", "group", "device"))
        sel = bind.get("selector")
        if o["group_by"] == "device" and sel is not None and sel["of"] != "sensors":
            self.add((*loc, "group_by"), "group_by device needs of: sensors", "invalid_value")
        self.boolean(o["show_counts"], (*loc, "show_counts"))
        return {**o, **extra}

    def opt_status_list(self, bind: dict[str, Any], v: Any, loc: Loc) -> dict[str, Any]:
        # `show` (owner decision 2026-12-03): absent = "all", so definitions stored or exported
        # before the key keep showing every item; the editor's new widget writes "problems"
        v, extra = self.copy_options(bind, v, loc, ("copy_order",))
        o = self.options(
            v,
            loc,
            {"limit": 50, "include_acknowledged": True, "sort": "problems_first", "show": "all"},
        )
        self.int_range(o["limit"], (*loc, "limit"), 1, 200)
        self.boolean(o["include_acknowledged"], (*loc, "include_acknowledged"))
        self.enum(o["sort"], (*loc, "sort"), ("problems_first", "name", "since"))
        self.enum(o["show"], (*loc, "show"), ("problems", "all"))
        return {**o, **extra}

    def opt_table(self, bind: dict[str, Any], v: Any, loc: Loc) -> dict[str, Any]:
        v, extra = self.copy_options(bind, v, loc, ("copy_order",))
        o = self.options(
            v,
            loc,
            {
                "columns": ["name", "device", "status", "value", "since"],
                "page_size": 25,
                "sort": {"col": "status", "dir": "desc"},
            },
        )
        view = "view" in bind  # [infra-F0] the view's own columns
        cols = o["columns"]
        if not isinstance(cols, list) or not 1 <= len(cols) <= (24 if view else 9):
            self.add((*loc, "columns"), "a list of 1 to 9 columns", "invalid_value")
        else:
            for i, c in enumerate(cols):
                if not isinstance(c, str) or (not view and c not in TABLE_COLUMNS):
                    self.add((*loc, "columns", i), "unknown column", "invalid_value")
                elif cols.index(c) != i:
                    self.add((*loc, "columns", i), "column used twice", "invalid_value")
        self.enum(o["page_size"], (*loc, "page_size"), (25, 50, 100))
        sort = self.options(o["sort"], (*loc, "sort"), {"col": "status", "dir": "desc"})
        if not isinstance(sort["col"], str) or (not view and sort["col"] not in TABLE_COLUMNS):
            self.add((*loc, "sort", "col"), "unknown column", "invalid_value")
        self.enum(sort["dir"], (*loc, "sort", "dir"), ORDERS)
        o["sort"] = sort
        return {**o, **extra}

    def opt_chart(self, bind: dict[str, Any], v: Any, loc: Loc) -> dict[str, Any]:
        v, extra = self.copy_options(bind, v, loc, ("copy_order",))
        o = self.options(v, loc, {"range": "24h", "top": None, "order": "desc", "stacked": False})
        self.enum(o["range"], (*loc, "range"), CHART_RANGES)
        if o["top"] is not None:
            self.int_range(o["top"], (*loc, "top"), 1, self.ctx.max_chart_series)
        elif "selector" in bind:
            self.add((*loc, "top"), "required with a selector", "missing_key")
        self.enum(o["order"], (*loc, "order"), ORDERS)
        self.boolean(o["stacked"], (*loc, "stacked"))
        return {**o, **extra}

    def opt_top_n(self, bind: dict[str, Any], v: Any, loc: Loc) -> dict[str, Any]:
        o = self.options(v, loc, {"n": 10, "order": "desc"})
        self.int_range(o["n"], (*loc, "n"), 1, 25)
        self.enum(o["order"], (*loc, "order"), ORDERS)
        return o

    def opt_text(self, bind: dict[str, Any], v: Any, loc: Loc) -> dict[str, Any]:
        o = self.options(v, loc, {"markdown": ""})
        md = o["markdown"]
        if not isinstance(md, str):
            self.add((*loc, "markdown"), "must be a string", "invalid_value")
        elif len(md.encode("utf-8")) > TEXT_MAX_BYTES:
            self.add((*loc, "markdown"), f"at most {TEXT_MAX_BYTES} bytes", "text_too_long")
        return o

    def opt_builtin(self, bind: dict[str, Any], v: Any, loc: Loc) -> dict[str, Any]:
        return self.options(v, loc, {})

    # ------------------------------------------------------------------ mobile
    def mobile(self, v: Any, ids: set[str]) -> dict[str, Any]:
        loc: Loc = ("mobile",)
        out: dict[str, Any] = {"order": None, "heights": {}}
        if v is None:
            return out
        if not self.obj(v, loc, ("order", "heights")):
            return out
        order = v.get("order")
        if order is not None:
            if not isinstance(order, list):
                self.add((*loc, "order"), "must be a list of widget ids or null", "invalid_value")
                order = None
            else:
                for i, wid in enumerate(order):
                    if not isinstance(wid, str) or wid not in ids:
                        self.add(
                            (*loc, "order", i), "not a widget of this dashboard", "invalid_value"
                        )
                    elif order.index(wid) != i:
                        self.add((*loc, "order", i), "widget listed twice", "invalid_value")
        out["order"] = order
        heights = v.get("heights", {})
        if not isinstance(heights, dict):
            self.add((*loc, "heights"), "must be an object", "invalid_value")
            heights = {}
        for wid, h in heights.items():
            if wid not in ids:
                continue  # entries of removed widgets are dropped on save
            self.int_range(h, (*loc, "heights", wid), 1, 48)
            out["heights"][wid] = h
        return out


def validate(
    doc: Any, ctx: Context | None = None, *, loc: Loc = ("body", "definition")
) -> dict[str, Any]:
    """Validate and normalise a definition document. Raises `DefinitionInvalid`."""
    ctx = ctx or Context()
    # depth first (iterative): serialising a hostile, deeply nested document would recurse
    if _depth(doc) > MAX_NESTING:
        raise DefinitionInvalid(
            [Issue(loc, f"nested deeper than {MAX_NESTING} levels", "definition_too_large")]
        )
    try:
        encoded = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise DefinitionInvalid([Issue(loc, "not a JSON document", "invalid_value")]) from None
    if len(encoded.encode("utf-8")) > ctx.definition_max_bytes:
        raise DefinitionInvalid(
            [
                Issue(
                    loc,
                    f"at most {ctx.definition_max_bytes} bytes "
                    "(setting dashboards_definition_max_bytes)",
                    "definition_too_large",
                )
            ]
        )
    checker = _Checker(ctx, loc)
    out = checker.document(doc)
    if checker.issues:
        raise DefinitionInvalid(checker.issues)
    return out


def empty_definition() -> dict[str, Any]:
    """The definition of a new, empty dashboard (normalised)."""
    return {
        "schema": SCHEMA,
        "variables": [],
        "widgets": [],
        "mobile": {"order": None, "heights": {}},
    }
