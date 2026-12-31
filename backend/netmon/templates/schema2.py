"""[infra-F0] Service template files, `schema: 2` (data-model § [infra-F0] Service template file
format; architecture § IT.3.5).

`library.validate_template` dispatches here for `schema: 2` when the caller passes a
`LoadContext` (the file's source and the `infra_user_sql_allowed` value at load time); without a
context the schema-1 path answers as before (`unsupported schema version: 2`), so every existing
caller is unchanged. Errors are `library.TemplateError(path, message)` in the schema-1 style; the
first error rejects the file. Pure: no database, no runtime.

Also exported for the binding code (F0-07a / F0-07b): version parsing and range matching
(`parse_version`, `parse_range`, `range_matches`), `validate_param_value`, `substitute_refs`,
`template_digest`."""

from __future__ import annotations

import contextvars
import copy
import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from netmon.infra import kinds
from netmon.infra.kinds.base import FIELD_NAME_RE, KindFieldError, param_ref
from netmon.templates import library as lib
from netmon.templates.library import TemplateError
from netmon.util.saferegex import SafePatternError, check_safe, compile_safe

SCHEMA_VERSION = 2

# requires.feature: the infrastructure area a template belongs to (data-model § [infra-F0]); [1.11
# stage D] a label only: the area toggles are removed, every area is always available
INFRA_AREAS = (
    "infra_servers",
    "infra_virtualization",
    "infra_storage",
    "infra_hardware",
    "infra_applications",
)
# [1.11 stage E] the collector switches a template may need (`requires.collector`; the toggles of
# netmon.services.features COLLECTOR_FEATURES): listed, linked and collected only while ON
COLLECTORS = ("hyperv", "linux_ssh", "redfish", "ipmi")
INFRA_KINDS = ("server", "hypervisor", "vm", "storage", "bmc", "service")
# requires.source: the collectors of data-model § [infra-F0] Sensor types (a source whose kinds
# arrive with a later slice is a valid name; its queries fail on the kind until then)
DOCUMENTED_SOURCES = (
    "http",
    "synthetic",
    "winrm",
    "psrp",
    "vsphere",
    "storage_api",
    "db",
    "ldap",
    "ssh",
    "exporter",
    "redfish",
    "ipmi",
)
SOURCES = tuple(dict.fromkeys((*DOCUMENTED_SOURCES, *kinds.SOURCES)))
PRIORITY_CLASSES = ("availability", "performance", "capacity", "inventory", "certificate")
PARAM_TYPES = (
    "string", "string_list", "integer", "number", "boolean", "enum", "object_list",
    "binding_list",  # [infra-S7] IT.12.11 item 6
)  # fmt: skip
BINDING_LIST_MAX = 64  # [infra-S7] max_items 1-64 (data-model § [infra-S7])
BINDING_LIST_DEFAULT = 16
# [infra-S3] S3-11 list-of-objects params (architecture § IT.8.5a)
OBJECT_FIELD_TYPES = ("string", "integer", "number", "boolean", "enum", "string_list")
OBJECT_FIELD_KEYS = (
    "key", "type", "required", "default", "min", "max", "max_len", "values", "max_items",
    "label", "help", "unit",
)  # fmt: skip
MAX_OBJECT_FIELDS = 12
OBJECT_LIST_MAX = 10_000
ITEM_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
ITEM_PARAM_PREFIX = "item__"  # a `{item: f}` is checked as the synthetic param `item__f`
MISSING_POLICIES = ("alert", "warning", "pause_after_days")
RULE_OPS = ("equals", "ne", "in", "not_in", "regex", "prefix", "gt", "lt")
STATUS_VALUES = ("up", "warning", "down", "unknown")
AGE_FORMATS = ("iso", "wmi_datetime", "epoch")
SORT_DIRS = ("asc", "desc")
VIEW_FIXED_FIELDS = ("label", "key", "status", "since", "device")

# Format limits: constants, not settings (a shared template validates the same everywhere).
MAX_PARAMS = 30
MAX_QUERIES = 40
MAX_SENSORS = 100
MAX_SETS = 20
MAX_ROLLUPS = 40
MAX_VIEWS = 20
MAX_DASHBOARDS = 5
MAX_DASHBOARD_WIDGETS = 60
MAX_VARIANTS = 10
MAX_CHANNELS = 64
MAX_ATTRIBUTES = 16
MAX_RULES = 20
# a query's `timeout_s` when the template gives none (1-120); the collector, the bind preview
# and the capture harness read the snapshot's value and fall back to this one
QUERY_TIMEOUT_DEFAULT_S = 30
MAX_RULE_LISTS = 10
MAX_RULE_LIST_VALUES = 500
MAX_REGEX = 200
MAX_SET_INSTANCES = 500
MAX_VIEW_COLUMNS = 24
MAX_SORT = 3
MAX_CARD_FIELDS = 2
MAX_VALUE_MAP = 100
MAX_VERSION_RANGES = 50
MAX_FACT_VALUES = 32
MAX_PLATFORM_VALUES = 8  # [infra-S3] supported_versions[].platform
MAX_EVENT_LOGS = 10  # [infra-S3] top-level event_logs
BUILTIN_EVENT_LOGS = ("System", "Application")
MAX_SUPPORT_PHASES = 6  # [infra-S1] S1 decision 6
COVERAGE_NOTE_MAX = 300
# [infra-S1] data-model § Support phases: the vendor support phases a range may list, and
# which of them count as vendor support (S1 decisions 6 / 7); `paid_esu` and `self_service`
# do not. `netmon.infra.bindings.version.COUNTED_PHASES` is this constant.
SUPPORT_PHASES = (
    "full",  # [infra-S2] NetApp's "full support" (counted)
    "general",
    "mainstream",
    "extended",
    "technical_guidance",
    "limited",
    "self_service",
    "paid_esu",
)
COUNTED_PHASES = frozenset(
    {"full", "general", "mainstream", "extended", "technical_guidance", "limited"}
)
STRING_MAX_LEN = 1024
STRING_DEFAULT_LEN = 128
LIST_MAX_ITEMS = 500
LIST_DEFAULT_ITEMS = 64
ENUM_MAX_VALUES = 50

CHANNEL_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
ID_MESSAGE = "invalid value: id must match ^[a-z][a-z0-9_]{1,31}$"

# source of a library file → the file source of the safety rules
FILE_SOURCE = {"builtin": "shipped", "shipped": "shipped", "user": "user", "community": "community"}


@dataclass(frozen=True)
class LoadContext:
    """`source`: "shipped" (the package library), "user" (user directory, imports) or
    "community" (treated as user files). `load_harness`: None = the process environment."""

    source: str = "user"
    user_sql_allowed: bool = False
    load_harness: bool | None = None
    # IT-X11: the file text and its suffix (".yaml" / ".yml" / ".json") for the strict second
    # parse (duplicate keys, the author's spelling of YAML booleans); None = data only
    text: str | None = None
    suffix: str = ""

    @property
    def file_source(self) -> str:
        return FILE_SOURCE.get(self.source, "user")

    def for_file(self, text: str, suffix: str) -> LoadContext:
        """This context for one file (its text and suffix: the strict second parse)."""
        return replace(self, text=text, suffix=suffix)


join = lib._join

# ------------------------------------------------------------------ human-facing texts (F0-04c)
# Shipped files need en and he wherever a text is required; user / imported / community files
# need one of them (the other falls back to it; a bare string is both). Set by `validate`.
_SHIPPED: contextvars.ContextVar[bool] = contextvars.ContextVar("schema2_shipped", default=False)
MISSING_HE = "missing Hebrew text (shipped templates need en and he)"
MISSING_EN = "missing English text (shipped templates need en and he)"
SECRET_PARAM_WORDS = ("password", "passwd", "secret", "token", "apikey", "api_key", "credential")
SECRET_PARAM_MESSAGE = "params cannot hold secrets (credentials come from a connection profile)"


def _text(v: Any, path: str, lo: int, hi: int) -> dict[str, str]:
    """A schema-2 l10n text `{en, he}` (both keys in the result)."""
    shipped = _SHIPPED.get()
    if isinstance(v, str):
        if shipped and lo > 0:  # one text for both languages: Hebrew is missing
            raise TemplateError(join(path, "he"), MISSING_HE)
        t = lib._str(v, path, lo, hi)
        return {"en": t, "he": t}
    d = lib._mapping(v, path)
    lib._keys(d, path, ("en", "he"), ())
    en = None if d.get("en") is None else lib._str(d["en"], join(path, "en"), 0, hi)
    he = None if d.get("he") is None else lib._str(d["he"], join(path, "he"), 0, hi)
    if shipped and lo > 0:
        if not en:
            raise TemplateError(join(path, "en"), MISSING_EN)
        if not he:
            raise TemplateError(join(path, "he"), MISSING_HE)
    if en is None and he is None:
        raise TemplateError(path, "missing key: en or he")
    en = en if en else (he or "")
    he = he if he else en
    for lang, t in (("en", en), ("he", he)):
        if not lo <= len(t) <= hi:
            raise TemplateError(join(path, lang), f"invalid value: must be {lo}-{hi} characters")
    return {"en": en, "he": he}


def _opt_text(v: Any, path: str, lo: int, hi: int) -> dict[str, str] | None:
    return None if v is None else _text(v, path, lo, hi)


# ------------------------------------------------------------------ versions
# ------------------------------------------------------------------ YAML without traps (IT-X11)
# data-model § `views[]` "`lookup.on` and YAML": a schema-2 file is parsed a second time refusing
# repeated keys; the boolean key `true` inside `views[].lookup` is read as `on`; a boolean key
# anywhere else, or a boolean value where a text is required, gets a hint. The second parse also
# keeps the author's spelling of every YAML boolean written as on / off / yes / no (any case), so
# a rule value `on` can still be compared as text with a string attribute (`value_text`).
BOOL_HINT_KEY = "YAML reads an unquoted on / off / yes / no as true / false; put the key in quotes"
BOOL_HINT_VALUE = (
    "YAML reads an unquoted on / off / yes / no as true / false; put the value in quotes"
)
_LOOKUP_PATH_RE = re.compile(r"^views\[\d+\]\.lookup$")
_PATH_TOKEN_RE = re.compile(r"([^.\[\]]+)|\[(\d+)\]")
_YAML_BOOL_TAG = "tag:yaml.org,2002:bool"
_YAML_MERGE_TAG = "tag:yaml.org,2002:merge"
# path of a YAML boolean scalar → the author's text, for booleans not spelled true / false
_BOOL_TEXT: contextvars.ContextVar[dict[str, str]] = contextvars.ContextVar(
    "schema2_bool_text",
    default={},  # noqa: B039 - never mutated, replaced per load
)


def _key_seg(k: Any, in_lookup: bool) -> str:
    if isinstance(k, bool):
        if in_lookup:
            return "on" if k else "off"
        return "true" if k else "false"
    return str(k)


def _strict_yaml(text: str) -> dict[str, str]:
    """Walk the composed node graph of a YAML file: refuse a repeated key in a mapping
    (`duplicate key: X` at the mapping's path) and collect the spelling of the booleans not
    written true / false. Each mapping / sequence node is visited once (aliases share it)."""
    import yaml

    loader = yaml.SafeLoader(text)
    texts: dict[str, str] = {}
    try:
        root = loader.get_single_node()
        if root is None:
            return texts
        seen: set[int] = set()
        stack: list[tuple[Any, str]] = [(root, "")]
        while stack:
            node, path = stack.pop()
            if isinstance(node, yaml.ScalarNode):
                if node.tag == _YAML_BOOL_TAG and node.value.lower() not in ("true", "false"):
                    texts.setdefault(path, node.value)
                continue
            if id(node) in seen:
                continue
            seen.add(id(node))
            children: list[tuple[Any, str]] = []
            if isinstance(node, yaml.SequenceNode):
                children = [(c, join(path, i)) for i, c in enumerate(node.value)]
            elif isinstance(node, yaml.MappingNode):
                in_lookup = bool(_LOOKUP_PATH_RE.match(path))
                keys: set[Any] = set()
                for knode, vnode in node.value:
                    if knode.tag == _YAML_MERGE_TAG:
                        continue  # `<<: *base` keys may be overridden; checked at the anchor
                    try:
                        k = loader.construct_object(knode, deep=True)
                        norm = "on" if in_lookup and k is True else k
                        dup = norm in keys
                    except Exception:  # noqa: BLE001 - an unhashable key: the first parse said so
                        continue
                    if dup:
                        raise TemplateError(path, f"duplicate key: {_key_seg(k, in_lookup)}")
                    keys.add(norm)
                    children.append((vnode, join(path, _key_seg(k, in_lookup))))
            stack.extend(reversed(children))
    finally:
        loader.dispose()
    return texts


class _JsonObject(dict):
    """A JSON object that remembers its first repeated key (`json.loads` keeps the last)."""

    dup: str | None = None


def _json_pairs(pairs: list[tuple[str, Any]]) -> _JsonObject:
    d = _JsonObject()
    for k, v in pairs:
        if k in d and d.dup is None:
            d.dup = k
        d[k] = v
    return d


def _strict_json(text: str) -> None:
    data = json.loads(text, object_pairs_hook=_json_pairs)
    stack: list[tuple[Any, str]] = [(data, "")]
    while stack:
        node, path = stack.pop()
        if isinstance(node, _JsonObject):
            if node.dup is not None:
                raise TemplateError(path, f"duplicate key: {node.dup}")
            stack.extend(reversed([(v, join(path, k)) for k, v in node.items()]))
        elif isinstance(node, list):
            stack.extend(reversed([(v, join(path, i)) for i, v in enumerate(node)]))


def _strict_parse(text: str, suffix: str) -> dict[str, str]:
    """The second parse of a schema-2 file (the first one, `library.parse_text`, succeeded)."""
    if suffix == ".json":
        _strict_json(text)
        return {}
    return _strict_yaml(text)


_MISSING = object()


def _at(data: Any, path: str) -> Any:
    """The value at an error path (`views[0].lookup`) in the parsed file, else _MISSING."""
    cur = data
    for name, idx in _PATH_TOKEN_RE.findall(path):
        if idx:
            if not isinstance(cur, list) or int(idx) >= len(cur):
                return _MISSING
            cur = cur[int(idx)]
        elif isinstance(cur, dict) and name in cur:
            cur = cur[name]
        else:
            return _MISSING
    return cur


def _with_hint(exc: TemplateError, data: Any, suffix: str) -> TemplateError:
    """The error with the YAML-boolean hint where a boolean key / value caused it."""
    if suffix == ".json":
        return exc
    at = _at(data, exc.path)
    for b in (True, False):
        if exc.message == f"unknown key: {b}" and isinstance(at, dict):
            if any(k is b for k in at):
                return TemplateError(
                    exc.path, f"unknown key: {_key_seg(b, False)} ({BOOL_HINT_KEY})"
                )
    if isinstance(at, bool) and "true or false" not in exc.message:
        return TemplateError(exc.path, f"{exc.message} ({BOOL_HINT_VALUE})")
    return exc


_VERSION_RE = re.compile(r"^\d{1,9}(\.\d{1,9}){0,3}$")
_TERM_RE = re.compile(r"^(>=|<=|==|>|<)\s*(\S+)$")
VERSION_PARTS = 4


def parse_version(text: Any) -> tuple[int, ...] | None:
    """A dotted version of 1-4 numeric components as a comparable 4-tuple (missing components
    are 0); None when not one."""
    if not isinstance(text, str) or not _VERSION_RE.match(text.strip()):
        return None
    parts = [int(x) for x in text.strip().split(".")]
    return tuple(parts + [0] * (VERSION_PARTS - len(parts)))


def parse_range(text: Any) -> list[tuple[str, tuple[int, ...]]]:
    """`">=16.0,<17.0"` → [(">=", (16,0,0,0)), ("<", (17,0,0,0))]; comma = AND. ValueError when
    the text is not a range."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty")
    terms: list[tuple[str, tuple[int, ...]]] = []
    for raw in text.split(","):
        m = _TERM_RE.match(raw.strip())
        if m is None:
            raise ValueError(raw)
        v = parse_version(m.group(2))
        if v is None:
            raise ValueError(raw)
        terms.append((m.group(1), v))
    return terms


def range_matches(terms: list[tuple[str, tuple[int, ...]]], version: tuple[int, ...]) -> bool:
    for op, v in terms:
        if not {
            ">=": version >= v,
            ">": version > v,
            "<=": version <= v,
            "<": version < v,
            "==": version == v,
        }[op]:
            return False
    return True


def range_empty(terms: list[tuple[str, tuple[int, ...]]]) -> bool:
    """Whether no version can satisfy every term (bounds treated as on a continuous line)."""
    lo: tuple[tuple[int, ...], bool] | None = None  # (bound, inclusive)
    hi: tuple[tuple[int, ...], bool] | None = None
    for op, v in terms:
        if op in (">=", ">", "=="):
            inc = op != ">"
            if lo is None or v > lo[0] or (v == lo[0] and not inc):
                lo = (v, inc)
        if op in ("<=", "<", "=="):
            inc = op != "<"
            if hi is None or v < hi[0] or (v == hi[0] and not inc):
                hi = (v, inc)
    if lo is None or hi is None:
        return False
    if lo[0] > hi[0]:
        return True
    return lo[0] == hi[0] and not (lo[1] and hi[1])


def _range(v: Any, path: str) -> str:
    try:
        parse_range(v)
    except ValueError:
        raise TemplateError(path, f"invalid version range: {v}") from None
    return str(v).strip()


# ------------------------------------------------------------------ primitives
def _items(v: Any, path: str, name: str, hi: int, lo: int = 0) -> list[Any]:
    if v is None and lo == 0:
        return []
    if not isinstance(v, list):
        raise TemplateError(path, "invalid value: must be a list")
    if len(v) > hi:
        raise TemplateError(path, f"too many {name} (max {hi})")
    if len(v) < lo:
        raise TemplateError(path, f"invalid value: must be a list of {lo}-{hi} items")
    return v


def _id(obj: Mapping[str, Any], path: str, seen: set[str]) -> str:
    v = obj.get("id")
    if not isinstance(v, str) or not lib.ID_RE.match(v):
        raise TemplateError(join(path, "id"), ID_MESSAGE)
    if v in seen:
        raise TemplateError(join(path, "id"), f"duplicate id: {v}")
    seen.add(v)
    return v


def _number(v: Any, path: str) -> float | int:
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise TemplateError(path, "invalid value: must be a number")
    return v


def _opt_number(v: Any, path: str) -> float | int | None:
    return None if v is None else _number(v, path)


# [infra-S5] a template value that follows an installation setting (owner items 19-21): the
# settings contract decides which keys exist and what they hold. Imported lazily (the settings
# module reads the database; the loader only needs its registries).
SETTING_LIMIT_TABLES = (
    "INFRA_LIMITS", "VSPHERE_LIMITS", "STORAGE_LIMITS", "SERVERS_LIMITS", "SQL_LIMITS",
    "EXCH_LIMITS",  # [infra-S6] items 24 / 25
    "SP_LIMITS",  # [infra-S7] items 30, 32, 34 and the member request cap
)  # fmt: skip
SETTING_OTHER_TABLES = ("SQL_OTHER", "EXCH_OTHER", "SP_OTHER")  # [infra-S6] 26/27, [infra-S7] 36


def setting_kind(key: Any) -> str | None:
    """`number` (a registered limit), `list` (a list of names) or `status` (a status value);
    None: not a setting a template may name."""
    if not isinstance(key, str):
        return None
    from netmon.services import settings as st

    for name in SETTING_LIMIT_TABLES:
        if key in (getattr(st, name, None) or {}):
            return "number"
    for name in SETTING_OTHER_TABLES:
        table = getattr(st, name, None) or {}
        if key in table:
            v = table[key]
            if isinstance(v, list):
                return "list"
            if isinstance(v, str) and v in STATUS_VALUES:
                return "status"
    return None


def setting_default(key: str) -> Any:
    from netmon.services import settings as st

    for name in SETTING_LIMIT_TABLES:
        table = getattr(st, name, None) or {}
        if key in table:
            return table[key][0]
    for name in SETTING_OTHER_TABLES:
        table = getattr(st, name, None) or {}
        if key in table:
            return table[key]
    raise KeyError(key)


def _setting_name(v: Any, path: str, want: str) -> str:
    kind = setting_kind(v)
    if kind is None:
        raise TemplateError(path, f"unknown setting: {v}")
    if kind != want:
        raise TemplateError(path, f"invalid value: setting {v} is not a {want} setting")
    return str(v)


def _setting_number(
    v: Any,
    path: str,
    params: Mapping[str, Any] | None,
    item_fields: Mapping[str, Any] | None = None,
    used: list[str] | None = None,
) -> tuple[float, dict[str, Any]]:
    """`{setting: <limit key>, param?: <integer / number param>}` → (the setting's default as
    the plain value, the reference); a param value > 0 overrides the setting at evaluation.
    [infra-S7] `{setting, item: <integer / number item field>}` inside a `for_each` sensor: the
    list item's value > 0 overrides the setting (null / 0 = follow it); `item` kept only when
    used."""
    d = lib._mapping(v, path)
    lib._keys(d, path, ("setting", "param", "item"), ("setting",))
    key = _setting_name(d["setting"], join(path, "setting"), "number")
    if d.get("item") is not None:
        ipath = join(path, "item")
        if d.get("param") is not None:
            raise TemplateError(path, "invalid value: exactly one of param and item")
        f = d["item"]
        if item_fields is None:
            raise TemplateError(ipath, "invalid value: {item} is only allowed in a for_each entry")
        if not isinstance(f, str) or f not in item_fields:
            raise TemplateError(ipath, f"unknown item field: {f}")
        if item_fields[f]["type"] not in ("integer", "number"):
            raise TemplateError(ipath, f"item field {f} is not numeric")
        if used is not None:
            used.append(f)
        return float(setting_default(key)), {"setting": key, "param": None, "item": f}
    param = d.get("param")
    if param is not None:
        spec = (params or {}).get(param) if isinstance(param, str) else None
        if spec is None:
            raise TemplateError(join(path, "param"), f"unknown param: {param}")
        if spec["type"] not in ("integer", "number"):
            raise TemplateError(join(path, "param"), f"param {param} is not a number")
    return float(setting_default(key)), {"setting": key, "param": param}


def _scalar(v: Any, path: str) -> str | int | float | bool:
    if isinstance(v, bool | int | float):
        return v
    if isinstance(v, str):
        return lib._str(v, path, 0, 256)
    raise TemplateError(path, "invalid value: must be a string, number or boolean")


def _regex(v: Any, path: str) -> str:
    if not isinstance(v, str):
        raise TemplateError(path, "invalid value: must be a string")
    try:
        check_safe(v, max_len=MAX_REGEX, ignorecase=False)
    except SafePatternError as exc:
        raise TemplateError(path, f"invalid regex: {exc}") from None
    return v


def _fact_list(v: Any, path: str) -> list[str] | None:
    if v is None:
        return None
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_FACT_VALUES:
        raise TemplateError(path, f"invalid value: must be a list of 1-{MAX_FACT_VALUES} items")
    return lib._str_list(v, path, 64)


# ------------------------------------------------------------------ params
PARAM_KEYS = (
    "key",
    "type",
    "default",
    "label",
    "help",
    "required",
    "min",
    "max",
    "unit",
    "max_items",
    "max_len",
    "values",
    "item_key",  # [infra-S3] object_list
    "fields",
    "template",  # [infra-S7] binding_list
)
PARAM_ONLY_FOR = {
    "min": ("integer", "number"),
    "max": ("integer", "number"),
    "unit": ("integer", "number"),
    "max_len": ("string", "string_list"),
    "max_items": ("string_list", "object_list", "binding_list"),
    "values": ("enum",),
    "item_key": ("object_list",),
    "fields": ("object_list",),
    "template": ("binding_list",),
}


def validate_param_value(spec: Mapping[str, Any], value: Any) -> bool:
    """Whether `value` is valid for the normalised param `spec` (also used for binding params)."""
    t = spec["type"]
    if t == "boolean":
        return isinstance(value, bool)
    if t in ("integer", "number"):
        if isinstance(value, bool):
            return False
        if t == "integer" and not isinstance(value, int):
            return False
        if t == "number" and not isinstance(value, int | float):
            return False
        lo, hi = spec.get("min"), spec.get("max")
        return (lo is None or value >= lo) and (hi is None or value <= hi)
    if t == "string":
        return isinstance(value, str) and len(value) <= spec["max_len"]
    if t == "enum":
        return isinstance(value, str) and value in enum_values(spec)
    if t == "string_list":
        return (
            isinstance(value, list)
            and len(value) <= spec["max_items"]
            and all(isinstance(x, str) and len(x) <= spec["max_len"] for x in value)
        )
    if t == "object_list":
        return object_list_problem(spec, value) is None
    if t == "binding_list":  # [infra-S7] binding ids; existence is checked at bind (API)
        return (
            isinstance(value, list)
            and len(value) <= spec["max_items"]
            and all(isinstance(x, int) and not isinstance(x, bool) and x > 0 for x in value)
            and len(set(value)) == len(value)
        )
    return False


# ------------------------------------------------------------------ [infra-S3] object_list
def field_message(spec: Mapping[str, Any]) -> str:
    t = spec["type"]
    if t in ("integer", "number"):
        lo, hi = spec.get("min"), spec.get("max")
        rng = (
            ""
            if lo is None and hi is None
            else f" ({'' if lo is None else lo}-{'' if hi is None else hi})"
        )
        return f"must be {'an integer' if t == 'integer' else 'a number'}{rng}"
    if t == "string":
        return f"must be a string of at most {spec['max_len']} characters"
    if t == "string_list":
        return (
            f"must be a list of at most {spec['max_items']} strings "
            f"of at most {spec['max_len']} characters"
        )
    if t == "enum":
        return f"must be one of {', '.join(enum_values(spec))}"
    return "must be true or false"


def object_list_problem(
    spec: Mapping[str, Any], value: Any, cap: int | None = None
) -> tuple[int | None, str | None, str] | None:
    """The first problem of an `object_list` value: (item index, field, message), or None.
    `cap`: the installation's `infra_param_list_max_items` (the smaller of it and the file's
    `max_items` applies; the message names the setting when it is the one that limits)."""
    if not isinstance(value, list):
        return None, None, "must be a list of items"
    own = spec.get("max_items")
    limit = min(x for x in (own, cap) if x is not None) if (own or cap) else None
    if limit is not None and len(value) > limit:
        why = (
            " (setting infra_param_list_max_items)"
            if cap is not None and limit == cap and (own is None or cap < own)
            else ""
        )
        return None, None, f"at most {limit} items{why}"
    fields = {f["key"]: f for f in spec["fields"]}
    seen: set[str] = set()
    for i, item in enumerate(value):
        if not isinstance(item, Mapping):
            return i, None, "must be an object"
        for k in item:
            if k not in fields:
                return i, str(k), f"unknown field: {k}"
        for k, f in fields.items():
            v = item.get(k)
            if v is None:
                if f.get("required"):
                    return i, k, "a value is required"
                continue
            if not validate_param_value(f, v):
                return i, k, f"invalid value: {field_message(f)}"
        ident = item.get(spec["item_key"])
        if not isinstance(ident, str) or not ITEM_ID_RE.match(ident):
            return (
                i,
                spec["item_key"],
                "invalid value: an item id must match ^[a-z][a-z0-9_]{0,23}$",
            )
        if ident in seen:
            return i, spec["item_key"], f"duplicate item id: {ident}"
        seen.add(ident)
    return None


def object_list_items(
    spec: Mapping[str, Any], value: list[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The items with every field present (missing optional fields → their default / None)."""
    out = []
    for item in value:
        full = {}
        for f in spec["fields"]:
            v = item.get(f["key"])
            full[f["key"]] = copy.deepcopy(f.get("default")) if v is None else copy.deepcopy(v)
        out.append(full)
    return out


def _object_fields(d: Mapping[str, Any], path: str) -> tuple[str, list[dict[str, Any]]]:
    fpath = join(path, "fields")
    raw = d.get("fields")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_OBJECT_FIELDS:
        raise TemplateError(fpath, f"invalid value: must be a list of 1-{MAX_OBJECT_FIELDS} fields")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for j, f in enumerate(raw):
        p = join(fpath, j)
        fd = lib._mapping(f, p)
        lib._keys(fd, p, OBJECT_FIELD_KEYS, ("key", "type", "label"))
        key = fd["key"]
        if not isinstance(key, str) or not FIELD_NAME_RE.match(key):
            raise TemplateError(
                join(p, "key"), "invalid value: key must match ^[a-z][a-z0-9_]{0,31}$"
            )
        if key in seen:
            raise TemplateError(join(p, "key"), f"duplicate key: {key}")
        seen.add(key)
        t = fd["type"]
        if t == "object_list":
            raise TemplateError(join(p, "type"), "invalid value: object_list fields cannot nest")
        if t not in OBJECT_FIELD_TYPES:
            raise TemplateError(
                join(p, "type"), f"invalid value: must be one of {', '.join(OBJECT_FIELD_TYPES)}"
            )
        spec: dict[str, Any] = {
            "key": key,
            "type": t,
            "label": _text(fd["label"], join(p, "label"), 1, 64),
            "help": _opt_text(fd.get("help"), join(p, "help"), 0, 500),
            "required": lib._bool(fd.get("required", False), join(p, "required")),
        }
        if t == "integer":
            for b in ("min", "max"):
                spec[b] = None if fd.get(b) is None else lib._int(fd[b], join(p, b))
        elif t == "number":
            for b in ("min", "max"):
                spec[b] = _opt_number(fd.get(b), join(p, b))
        if t in ("integer", "number"):
            spec["unit"] = lib._str(fd.get("unit", ""), join(p, "unit"), 0, 16)
        if t in ("string", "string_list"):
            spec["max_len"] = lib._int(
                fd.get("max_len", STRING_DEFAULT_LEN), join(p, "max_len"), 1, STRING_MAX_LEN
            )
        if t == "string_list":
            spec["max_items"] = lib._int(
                fd.get("max_items", LIST_DEFAULT_ITEMS), join(p, "max_items"), 1, LIST_MAX_ITEMS
            )
        if t == "enum":
            spec["values"] = _enum_values(fd.get("values"), join(p, "values"))
        if fd.get("default") is not None and not validate_param_value(spec, fd["default"]):
            raise TemplateError(join(p, "default"), f"invalid default for field {key}")
        spec["default"] = copy.deepcopy(fd.get("default"))
        out.append(spec)
    item_key = d.get("item_key")
    by = {f["key"]: f for f in out}
    if not isinstance(item_key, str) or item_key not in by:
        raise TemplateError(join(path, "item_key"), f"unknown field: {item_key}")
    if by[item_key]["type"] != "string":
        raise TemplateError(
            join(path, "item_key"), f"invalid value: item_key {item_key} must be a string field"
        )
    by[item_key]["required"] = True
    return item_key, out


def enum_values(spec: Mapping[str, Any]) -> list[str]:
    """The allowed values of an enum param (normalised `values` = [{value, label}])."""
    return [str(v["value"]) for v in spec.get("values") or []]


def _enum_values(vals: Any, path: str) -> list[dict[str, Any]]:
    if not isinstance(vals, list) or not 1 <= len(vals) <= ENUM_MAX_VALUES:
        raise TemplateError(path, f"invalid value: must be a list of 1-{ENUM_MAX_VALUES} items")
    out: list[dict[str, Any]] = []
    for i, item in enumerate(vals):
        p = join(path, i)
        if isinstance(item, str):
            value = lib._str(item, p, 1, 128)
            label = {"en": value, "he": value}  # a plain string is its own label
        else:
            d = lib._mapping(item, p)
            lib._keys(d, p, ("value", "label"), ("value", "label"))
            value = lib._str(d["value"], join(p, "value"), 1, 128)
            label = _text(d["label"], join(p, "label"), 1, 64)
        if value in (x["value"] for x in out):
            raise TemplateError(p, f"duplicate value: {value}")
        out.append({"value": value, "label": label})
    return out


def _params(v: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, p in enumerate(_items(v, "params", "params", MAX_PARAMS)):
        path = join("params", i)
        d = lib._mapping(p, path)
        lib._keys(d, path, PARAM_KEYS, ("key", "type", "label"))
        key = d["key"]
        if not isinstance(key, str) or not lib.ID_RE.match(key):
            raise TemplateError(
                join(path, "key"), "invalid value: key must match ^[a-z][a-z0-9_]{1,31}$"
            )
        if any(w in key.lower() for w in SECRET_PARAM_WORDS):
            raise TemplateError(join(path, "key"), SECRET_PARAM_MESSAGE)
        if key in seen:
            raise TemplateError(join(path, "key"), f"duplicate key: {key}")
        seen.add(key)
        t = d["type"]
        if t not in PARAM_TYPES:
            raise TemplateError(
                join(path, "type"), f"invalid value: must be one of {', '.join(PARAM_TYPES)}"
            )
        for k, types in PARAM_ONLY_FOR.items():
            if k in d and t not in types:
                raise TemplateError(
                    join(path, k), f"invalid value: {k} applies only to {' / '.join(types)}"
                )
        spec: dict[str, Any] = {
            "key": key,
            "type": t,
            "label": _text(d["label"], join(path, "label"), 1, 64),
            "help": _opt_text(d.get("help"), join(path, "help"), 0, 500),
            "required": lib._bool(d.get("required", False), join(path, "required")),
        }
        if t == "integer":
            for b in ("min", "max"):
                spec[b] = None if d.get(b) is None else lib._int(d[b], join(path, b))
        elif t == "number":
            for b in ("min", "max"):
                spec[b] = _opt_number(d.get(b), join(path, b))
        if t in ("integer", "number"):
            if spec["min"] is not None and spec["max"] is not None and spec["min"] > spec["max"]:
                raise TemplateError(join(path, "max"), "invalid value: max is below min")
            spec["unit"] = lib._str(d.get("unit", ""), join(path, "unit"), 0, 16)
        if t in ("string", "string_list"):
            spec["max_len"] = lib._int(
                d.get("max_len", STRING_DEFAULT_LEN), join(path, "max_len"), 1, STRING_MAX_LEN
            )
        if t == "string_list":
            spec["max_items"] = lib._int(
                d.get("max_items", LIST_DEFAULT_ITEMS), join(path, "max_items"), 1, LIST_MAX_ITEMS
            )
        if t == "enum":
            spec["values"] = _enum_values(d.get("values"), join(path, "values"))
        if t == "object_list":  # [infra-S3] S3-11
            spec["item_key"], spec["fields"] = _object_fields(d, path)
            spec["max_items"] = (
                None if d.get("max_items") is None
                else lib._int(d["max_items"], join(path, "max_items"), 1, OBJECT_LIST_MAX)
            )  # fmt: skip
            if "default" not in d:
                d = {**d, "default": []}
        if t == "binding_list":  # [infra-S7] IT.12.11 item 6: the target is another file
            tmpl = d.get("template")
            if not isinstance(tmpl, str) or not lib.ID_RE.match(tmpl):
                raise TemplateError(join(path, "template"), ID_MESSAGE)
            spec["template"] = tmpl
            spec["max_items"] = lib._int(
                d.get("max_items", BINDING_LIST_DEFAULT),
                join(path, "max_items"),
                1,
                BINDING_LIST_MAX,
            )
            if "default" not in d:
                d = {**d, "default": []}
        # `required: true` may leave out the default (the bind dialog then asks for a value);
        # otherwise the default is what an empty field means
        if "default" not in d and not spec["required"]:
            raise TemplateError(path, "missing key: default")
        if "default" in d and not validate_param_value(spec, d["default"]):
            raise TemplateError(join(path, "default"), f"invalid default for param {key}")
        spec["default"] = copy.deepcopy(d.get("default"))
        out.append(spec)
    return out


def _check_param(
    key: Any, types: tuple[str, ...] | None, path: str, params: Mapping[str, dict[str, Any]]
) -> None:
    if not isinstance(key, str) or key not in params:
        raise TemplateError(path, f"unknown param: {key}")
    if types is not None and params[key]["type"] not in types:
        raise TemplateError(
            path, f"invalid value: param {key} must be of type {' or '.join(types)}"
        )


# ------------------------------------------------------------------ queries
QUERY_VARIANT_KEYS = (
    "id",
    "name",
    "description",
    "grant",
    "interval_s",
    "timeout_s",
    "variants",
    "events",  # [infra-S2] a query-level key (never in a variant)
    "for_each",  # [infra-S3] a query-level key (never in a variant)
    "each_node",  # [infra-S4] a query-level key (never in a variant)
    "requires_opt_in",  # [infra-S6] a query-level key (never in a variant)
    "for_each_member",  # [infra-S6] a query-level key (never in a variant)
    "each_member",  # [infra-S7] a query-level key (never in a variant)
    "for_each_when",  # [infra-S7] a query-level key (never in a variant)
)
EVENT_LEVELS = ("info", "warning", "critical")
EVENT_KEYS = ("time", "level", "level_map", "name", "text", "subject", "prefix", "source")
MAX_LEVEL_MAP = 16


def _events(
    v: Any, path: str, qid: str, row_fields: list[str] | None, variants: list[dict[str, Any]]
) -> dict[str, Any]:
    """[infra-S2] `queries[].events` (data-model § Schema-2 additions): each named field a row
    field of the query; `level_map` 1–16 entries to info / warning / critical; `prefix` 1–16
    characters (default: the writer uses the query id upper-cased); the query (every variant)
    must keep a `cursor` — else every collection would write the same events again."""
    d = lib._mapping(v, path)
    lib._keys(d, path, EVENT_KEYS, ("time", "level", "level_map", "name", "text"))
    out: dict[str, Any] = {}
    for k in ("time", "level", "name", "text", "subject", "source"):
        if k in ("subject", "source") and d.get(k) is None:  # source: [infra-S3] 0cb673a
            continue
        out[k] = _field_ref(d[k], join(path, k), row_fields, True)
    mpath = join(path, "level_map")
    lm = lib._mapping(d["level_map"], mpath)
    if not 1 <= len(lm) <= MAX_LEVEL_MAP:
        raise TemplateError(mpath, f"invalid value: must have 1-{MAX_LEVEL_MAP} entries")
    level_map: dict[str, str] = {}
    for raw, level in lm.items():
        if not isinstance(raw, str | int) or isinstance(raw, bool) or str(raw) == "":
            raise TemplateError(mpath, "invalid value: keys must be vendor values")
        if level not in EVENT_LEVELS:
            raise TemplateError(
                join(mpath, str(raw)),
                f"invalid value: must be one of {', '.join(EVENT_LEVELS)}",
            )
        level_map[str(raw)] = level
    out["level_map"] = level_map
    if d.get("prefix") is not None:
        p = d["prefix"]
        ppath = join(path, "prefix")
        if not isinstance(p, str) or not 1 <= len(p) <= 16 or any(ord(c) < 32 for c in p):
            raise TemplateError(ppath, "invalid value: must be 1-16 characters")
        out["prefix"] = p
    if not variants or any(not (var.get("fields") or {}).get("cursor") for var in variants):
        raise TemplateError(path, f"events need a cursor on query {qid}")
    return out


# ------------------------------------------------------------------ [infra-S3] {item: field}
# Unambiguous (CodeQL polynomial-regex): the field is non-empty, so the whitespace runs on either
# side of it never compete; an empty field is the separate `_ITEM_EMPTY_RE` (one `\s*` run).
_ITEM_TEXT_RE = re.compile(r"\{\s*item\s*:\s*([A-Za-z0-9_]+)\s*\}")
_ITEM_EMPTY_RE = re.compile(r"\{\s*item\s*:\s*\}")
_ITEM_PARAM_TEXT_RE = re.compile(r"\{\s*param\s*:\s*" + ITEM_PARAM_PREFIX + r"([A-Za-z0-9_]+)\s*\}")
_ITEM_NAME_RE = re.compile(r"\{item\.([A-Za-z0-9_]+)\}")
TYPE_WORDS = {
    "string": "a string", "integer": "an integer", "number": "a number", "boolean": "a boolean",
    "enum": "an enum", "string_list": "a string list",
}  # fmt: skip


def item_ref(v: Any) -> str | None:
    if isinstance(v, Mapping) and len(v) == 1 and "item" in v:
        return v["item"] if isinstance(v["item"], str) else ""
    return None


def _items_to_params(obj: Any, fields: Mapping[str, Any] | None, path: str, used: list[str]) -> Any:
    """`{item: f}` → `{param: item__f}` (and the same inside text) so the kinds' typed-param
    checks see them; refused outside `for_each` and for an unknown field."""
    ref = item_ref(obj)
    if ref is not None:
        if fields is None:
            raise TemplateError(path, "invalid value: {item} is only allowed in a for_each entry")
        if ref not in fields:
            raise TemplateError(path, f"unknown item field: {ref}")
        used.append(ref)
        return {"param": ITEM_PARAM_PREFIX + ref}
    if isinstance(obj, dict):
        return {k: _items_to_params(v, fields, join(path, str(k)), used) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_items_to_params(v, fields, join(path, i), used) for i, v in enumerate(obj)]
    if isinstance(obj, str) and _ITEM_EMPTY_RE.search(obj):
        _items_to_params({"item": ""}, fields, path, used)  # the same message as {item: ""}
    if isinstance(obj, str) and _ITEM_TEXT_RE.search(obj):
        for m in _ITEM_TEXT_RE.finditer(obj):
            _items_to_params({"item": m.group(1)}, fields, path, used)
        return _ITEM_TEXT_RE.sub(lambda m: "{param: " + ITEM_PARAM_PREFIX + m.group(1) + "}", obj)
    return obj


def _params_to_items(obj: Any) -> Any:
    ref = param_ref(obj)
    if ref is not None and ref.startswith(ITEM_PARAM_PREFIX):
        return {"item": ref[len(ITEM_PARAM_PREFIX) :]}
    if isinstance(obj, dict):
        return {k: _params_to_items(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_params_to_items(v) for v in obj]
    if isinstance(obj, str):
        return _ITEM_PARAM_TEXT_RE.sub(lambda m: "{item: " + m.group(1) + "}", obj)
    return obj


def _check_item_type(
    field: str, spec: Mapping[str, Any], types: tuple[str, ...] | None, path: str
) -> None:
    if types is not None and spec["type"] not in types:
        want = " or ".join(TYPE_WORDS.get(t, t) for t in types)
        raise TemplateError(
            path, f"item field {field} is {TYPE_WORDS[spec['type']]}, {want} is required here"
        )


def _kind_part(
    d: Mapping[str, Any],
    path: str,
    ctx: LoadContext,
    params: Mapping[str, dict[str, Any]],
    item_fields: Mapping[str, dict[str, Any]] | None = None,
    used: list[str] | None = None,
) -> dict[str, Any]:
    kind = d.get("kind")
    if "kind" not in d:
        raise TemplateError(path, "missing key: kind")
    d = _items_to_params(dict(d), item_fields, path, used if used is not None else [])
    own = {k: v for k, v in d.items() if k not in kinds.COMMON_QUERY_KEYS}
    refusal = kinds.kind_refusal(
        kind,
        ctx.file_source,
        user_sql_allowed=ctx.user_sql_allowed,
        fields=own,
        load_harness=ctx.load_harness,
    )
    if refusal is not None:
        raise TemplateError(join(path, "kind"), refusal)
    try:
        vf = kinds.validate_query_fields(kind, d, path)
    except KindFieldError as exc:
        raise TemplateError(exc.path, exc.message) from None
    typed = set()
    for fpath, key, types in vf.param_fields:
        typed.add(key)
        if key.startswith(ITEM_PARAM_PREFIX) and item_fields is not None:
            f = key[len(ITEM_PARAM_PREFIX) :]
            _check_item_type(f, item_fields[f], types, join(path, fpath))
            continue
        _check_param(key, types, join(path, fpath), params)
    for key in vf.params_used:
        if key not in typed and not key.startswith(ITEM_PARAM_PREFIX):
            _check_param(key, None, path, params)
    spec = kinds.get(kind)
    assert spec is not None
    return {
        "kind": kind,
        "source": spec.source,
        "fields": _params_to_items(copy.deepcopy(vf.fields)),
        "row_fields": None if vf.row_fields is None else list(vf.row_fields),
    }


def _when(v: Any, path: str) -> dict[str, Any]:
    d = lib._mapping(v, path)
    lib._keys(d, path, ("version", "edition", "platform"), ())
    version = None
    if d.get("version") is not None:
        vpath = join(path, "version")
        version = _range(d["version"], vpath)
        if range_empty(parse_range(version)):
            raise TemplateError(vpath, f"variant never matches: {d['version']}")
    return {
        "version": version,
        "edition": _fact_list(d.get("edition"), join(path, "edition")),
        "platform": _fact_list(d.get("platform"), join(path, "platform")),
    }


EACH_NODE_FIELD = "node"  # [infra-S4] the field each_node rows gain (the node device's name)
EACH_MEMBER_FIELD = "member"  # [infra-S7] the field each_member rows gain (the member's name)
ITEM_FIELD = "item"  # [infra-S7] the field a set over a for_each query adds (the item id)
EACH_MEMBER_NEEDS = "each_member needs a service template over http"
EACH_MEMBER_FEEDS_SETS = "each_member queries feed sets"
NODE_CURSOR_MAX = 64  # infra_query_cursors.query_id (widened by 0038)


def node_cursor_id(query_id: str, node_device_id: int) -> str:
    """[infra-S4] IT.9.3 the stored cursor id of an `each_node` query on one node:
    `<query id>@<node device id>` (≤ 64 characters: a query id is ≤ 32)."""
    out = f"{query_id}@{int(node_device_id)}"
    if len(out) > NODE_CURSOR_MAX:
        raise ValueError(f"cursor id longer than {NODE_CURSOR_MAX} characters")
    return out


def derived_row_fields(template_id: str, file_source: str) -> dict[str, tuple[str, ...]]:
    """[infra-S6] IT.11.8 the row fields code adds to a template's query rows before the writer
    (`netmon.infra.exchange.join.DERIVED`, by query id): only the shipped `exchange_org`."""
    if template_id != "exchange_org" or file_source != "shipped":
        return {}
    from netmon.infra.exchange import join as exchange_join

    return dict(exchange_join.DERIVED)


MGMT_CMDLET_KIND = "mgmt_cmdlet"  # [infra-S6] IT.11.11
OPT_IN_VALUES = ("mgmt_cmdlets",)
OPT_IN_NEEDED = "mgmt_cmdlet queries need requires_opt_in: mgmt_cmdlets"
OPT_IN_ONLY = "requires_opt_in is only for mgmt_cmdlet queries"
EACH_MEMBER_ONLY = (
    "for_each_member is only for mgmt_cmdlet queries of a template with requires.source: ldap"
)


def _cmdlet_keys(d: Mapping[str, Any], item: dict[str, Any], path: str, org: bool) -> None:
    """[infra-S6] IT.11.11 `requires_opt_in` (required on, and only on, `mgmt_cmdlet` queries)
    and `for_each_member` (only on `mgmt_cmdlet` queries of an organisation template — one with
    `requires.source: ldap` — whose catalog entry has a member parameter). Each is kept on the
    query only when used, so the digest of a template without them is unchanged."""
    from netmon.infra.kinds import mgmt_cmdlet

    parts = item["variants"] or [item]
    cmdlet = [p.get("kind") == MGMT_CMDLET_KIND for p in parts]
    opath = join(path, "requires_opt_in")
    if d.get("requires_opt_in") is not None:
        if not all(cmdlet):
            raise TemplateError(opath, OPT_IN_ONLY)
        if d["requires_opt_in"] not in OPT_IN_VALUES:
            raise TemplateError(opath, f"invalid value: must be one of {', '.join(OPT_IN_VALUES)}")
        item["requires_opt_in"] = d["requires_opt_in"]
    elif any(cmdlet):
        raise TemplateError(path, OPT_IN_NEEDED)
    if d.get("for_each_member") is None:
        return
    mpath = join(path, "for_each_member")
    if not lib._bool(d["for_each_member"], mpath):
        return
    if not org or not all(cmdlet):
        raise TemplateError(mpath, EACH_MEMBER_ONLY)
    for p in parts:
        ref = (p.get("fields") or {}).get("ref")
        if mgmt_cmdlet.member_param(str(ref)) is None:
            raise TemplateError(mpath, f"ref {ref} takes no member parameter")
    item["for_each_member"] = True


def _queries(
    v: Any,
    ctx: LoadContext,
    params: Mapping[str, dict[str, Any]],
    cluster: bool = False,
    org: bool = False,
    derived: Mapping[str, tuple[str, ...]] | None = None,
    farm: bool = False,
) -> list[dict[str, Any]]:
    """`cluster`: an `applies_to: [service]` + `winrm` template, where `each_node` may stand;
    `org`: a `requires.source: ldap` template, where `for_each_member` may stand; `derived`:
    query id → the row fields code adds (`derived_row_fields`); `farm`: [infra-S7] an
    `applies_to: [service]` + `http` template, where `each_member` may stand."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, q in enumerate(_items(v, "queries", "queries", MAX_QUERIES, lo=1)):
        path = join("queries", i)
        d = lib._mapping(q, path)
        qid = _id(d, path, seen)
        if "interval_s" not in d:
            raise TemplateError(path, "missing key: interval_s")
        fe, item_fields = _for_each(d, path, params)
        used: list[str] = []
        item: dict[str, Any] = {
            "id": qid,
            "name": _opt_text(d.get("name"), join(path, "name"), 1, 64),
            "description": _opt_text(d.get("description"), join(path, "description"), 0, 300),
            # IT-X8: what the target's administrator grants when the query is denied
            "grant": _opt_text(d.get("grant"), join(path, "grant"), 1, 300),
            "interval_s": lib._int(d["interval_s"], join(path, "interval_s"), 10, 86400),
            "timeout_s": lib._int(
                d.get("timeout_s", QUERY_TIMEOUT_DEFAULT_S), join(path, "timeout_s"), 1, 120
            ),
        }
        if "variants" in d:
            lib._keys(d, path, QUERY_VARIANT_KEYS, ())
            vpath = join(path, "variants")
            raw = d["variants"]
            if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_VARIANTS:
                raise TemplateError(
                    vpath, f"invalid value: must be a list of 1-{MAX_VARIANTS} items"
                )
            variants = []
            for j, var in enumerate(raw):
                p = join(vpath, j)
                vd = lib._mapping(var, p)
                for k in QUERY_VARIANT_KEYS:
                    if k in vd:
                        raise TemplateError(p, f"unknown key: {k}")
                if "when" not in vd:
                    raise TemplateError(p, "missing key: when")
                when = _when(vd["when"], join(p, "when"))
                verified = lib._bool(vd.get("verified", False), join(p, "verified"))
                variants.append(
                    {"when": when, "verified": verified,
                     **_kind_part(vd, p, ctx, params, item_fields, used)}
                )  # fmt: skip
            rows: list[str] | None = []
            for var in variants:
                if var["row_fields"] is None or rows is None:
                    rows = None
                else:
                    rows = list(dict.fromkeys((*rows, *var["row_fields"])))
            item.update(kind=None, source=variants[0]["source"], fields=None, row_fields=rows)
            item["variants"] = variants
        else:
            for k in ("when", "verified"):
                if k in d:
                    raise TemplateError(path, f"unknown key: {k}")
            item.update(_kind_part(d, path, ctx, params, item_fields, used))
            item["variants"] = None
        if fe is not None:  # [infra-S3] present only when declared
            if not used:
                raise TemplateError(join(path, "for_each"), "for_each without an item reference")
            item["for_each"] = fe
        if d.get("each_node") is not None:  # [infra-S4] IT.9.3; present only when true
            enpath = join(path, "each_node")
            if lib._bool(d["each_node"], enpath):
                if not cluster:
                    raise TemplateError(enpath, "each_node needs a cluster template")
                item["each_node"] = True
                if item["row_fields"] is not None:  # rows gain `node`
                    item["row_fields"] = list(dict.fromkeys((*item["row_fields"], EACH_NODE_FIELD)))
        _member_keys(d, item, path, farm, item_fields)  # [infra-S7] IT.12.11 items 2 / 3
        _cmdlet_keys(d, item, path, org)  # [infra-S6] IT.11.11
        extra = (derived or {}).get(qid)
        if extra and item["row_fields"] is not None:  # [infra-S6] the organisation join
            item["row_fields"] = list(dict.fromkeys((*item["row_fields"], *extra)))
        if d.get("events") is not None:  # [infra-S2] present only when declared
            item["events"] = _events(
                d["events"],
                join(path, "events"),
                qid,
                item["row_fields"],
                item["variants"] or [item],
            )
        out.append(item)
    _expanded_ids_free("queries", out)
    return out


def _for_each_when(
    d: Mapping[str, Any], path: str, item_fields: Mapping[str, dict[str, Any]] | None
) -> str | None:
    """[infra-S7] IT.12.11 item 3 `for_each_when: <boolean item field>`: only the items whose
    field is true are copied."""
    fw = d.get("for_each_when")
    if fw is None:
        return None
    wpath = join(path, "for_each_when")
    if item_fields is None:
        raise TemplateError(wpath, "for_each_when needs for_each")
    if not isinstance(fw, str) or fw not in item_fields:
        raise TemplateError(wpath, f"unknown item field: {fw}")
    if item_fields[fw]["type"] != "boolean":
        raise TemplateError(wpath, f"item field {fw} is not a boolean")
    return fw


def _member_keys(
    d: Mapping[str, Any],
    item: dict[str, Any],
    path: str,
    farm: bool,
    item_fields: Mapping[str, dict[str, Any]] | None,
) -> None:
    """[infra-S7] `each_member` (only in `applies_to: [service]` + `http` templates; rows gain
    `member`; never with `each_node`) and `for_each_when`. Each is kept on the query only when
    used (digests of other templates unchanged); `for_each` copies keep both."""
    fw = _for_each_when(d, path, item_fields)
    if fw is not None:
        item["for_each_when"] = fw
    if d.get("each_member") is None:
        return
    mpath = join(path, "each_member")
    if not lib._bool(d["each_member"], mpath):
        return
    if not farm:
        raise TemplateError(mpath, EACH_MEMBER_NEEDS)
    if item.get("each_node"):
        raise TemplateError(mpath, "each_member cannot be combined with each_node")
    item["each_member"] = True
    if item["row_fields"] is not None:  # rows gain `member`
        item["row_fields"] = list(dict.fromkeys((*item["row_fields"], EACH_MEMBER_FIELD)))


def _for_each(
    d: Mapping[str, Any], path: str, params: Mapping[str, dict[str, Any]]
) -> tuple[str | None, dict[str, dict[str, Any]] | None]:
    fe = d.get("for_each")
    if fe is None:
        return None, None
    if not isinstance(fe, str) or fe not in params or params[fe]["type"] != "object_list":
        raise TemplateError(join(path, "for_each"), f"unknown object_list param: {fe}")
    return fe, {f["key"]: f for f in params[fe]["fields"]}


def _expanded_ids_free(section: str, entries: list[dict[str, Any]]) -> None:
    """An expanded id `<id>__<item id>` may not collide with another entry's id."""
    for e in entries:
        if not e.get("for_each"):
            continue
        for i, other in enumerate(entries):
            if other is not e and str(other["id"]).startswith(f"{e['id']}__"):
                raise TemplateError(
                    join(join(section, i), "id"),
                    f"invalid value: {other['id']} collides with the ids of for_each {e['id']}",
                )


# ------------------------------------------------------------------ rules, compute, channels
def _field_ref(v: Any, path: str, fields: tuple[str, ...] | list[str] | None, query: bool) -> str:
    if not isinstance(v, str) or not v:
        raise TemplateError(path, "invalid value: must be a field name")
    if fields is not None and v not in fields:
        suffix = " (not in the query's fields)" if query else ""
        raise TemplateError(path, f"unknown field: {v}{suffix}")
    return v


def _rule(
    v: Any,
    path: str,
    fields: list[str] | None,
    params: Mapping[str, dict[str, Any]],
    query: bool,
) -> dict[str, Any]:
    d = lib._mapping(v, path)
    lib._keys(d, path, ("field", "op", "value"), ("field", "op", "value"))
    field = _field_ref(d["field"], join(path, "field"), fields, query)
    op = d["op"]
    if op not in RULE_OPS:
        raise TemplateError(
            join(path, "op"), f"invalid value: must be one of {', '.join(RULE_OPS)}"
        )
    vpath = join(path, "value")
    value = d["value"]
    ref = param_ref(value)
    if ref is not None:
        if op in ("in", "not_in"):
            types: tuple[str, ...] = ("string_list",)
        elif op in ("gt", "lt"):
            types = ("integer", "number")
        else:
            types = ("string", "integer", "number", "boolean", "enum")
        _check_param(ref, types, vpath, params)
        value = {"param": ref}
    elif op in ("in", "not_in"):
        if not isinstance(value, list) or len(value) > MAX_RULE_LIST_VALUES:
            raise TemplateError(
                vpath, f"invalid value: must be a list of at most {MAX_RULE_LIST_VALUES} values"
            )
        value = [_scalar(x, join(vpath, k)) for k, x in enumerate(value)]
    elif op == "regex":
        value = _regex(value, vpath)
    elif op in ("gt", "lt"):
        value = _number(value, vpath)
    else:
        value = _scalar(value, vpath)
    out: dict[str, Any] = {"field": field, "op": op, "value": value}
    # the author's spelling of a YAML boolean written on / off / yes / no (`infra/sets/rules.py`
    # compares it as text with a string attribute); absent when there is none
    texts = _BOOL_TEXT.get()
    if texts:
        if isinstance(value, bool) and vpath in texts:
            out["value_text"] = texts[vpath]
        elif isinstance(value, list):
            spelled = [
                texts.get(join(vpath, k)) if isinstance(x, bool) else None
                for k, x in enumerate(value)
            ]
            if any(t is not None for t in spelled):
                out["value_text"] = spelled
    return out


def _rules(v: Any, path: str, fields: list[str] | None, params: Any, query: bool) -> list[dict]:
    if not isinstance(v, list):
        raise TemplateError(path, "invalid value: must be a list of rules")
    if len(v) > MAX_RULES:
        raise TemplateError(path, f"invalid value: at most {MAX_RULES} rules")
    return [_rule(r, join(path, i), fields, params, query) for i, r in enumerate(v)]


def _where(v: Any, path: str, fields: list[str] | None, params: Any, query: bool) -> list[dict]:
    """A rule or a list of rules (AND); normalised to a list."""
    if isinstance(v, dict):
        return [_rule(v, path, fields, params, query)]
    return _rules(v, path, fields, params, query)


def _map_value(v: Any, path: str) -> str | int | float:
    if isinstance(v, str) and v in STATUS_VALUES:
        return v
    if isinstance(v, int | float) and not isinstance(v, bool):
        return v
    raise TemplateError(path, f"invalid value: must be {', '.join(STATUS_VALUES)} or a number")


def _value_map(v: Any, path: str) -> dict[str, Any]:
    d = lib._mapping(v, path)
    if not 1 <= len(d) <= MAX_VALUE_MAP:
        raise TemplateError(path, f"invalid value: must have 1-{MAX_VALUE_MAP} entries")
    out: dict[str, Any] = {}
    for k, val in d.items():
        if isinstance(k, bool):
            key = "true" if k else "false"
        elif isinstance(k, int | float | str):
            key = str(k)
        else:
            raise TemplateError(path, "invalid value: keys must be strings or numbers")
        out[key] = _map_value(val, join(path, key))
    return out


# op → (required args, allowed args)
SENSOR_OPS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "pct_used": (("total",), ("total", "free", "used")),
    "forecast_days": (("total",), ("total", "free", "used")),  # [infra-S1] S1-15
    "pct": (("part", "total"), ("part", "total")),
    "rate": (("field",), ("field",)),
    "delta": (("field",), ("field",)),
    "age_s": (("field", "format"), ("field", "format")),
    "count": ((), ("where",)),
    "count_where": (("where",), ("where",)),
    "sum": (("field",), ("field", "where")),
    "min": (("field",), ("field", "where")),
    "max": (("field",), ("field", "where")),
    "first": (("field",), ("field",)),
    "value_map": (("field", "map", "default"), ("field", "map", "default")),
}
ROLLUP_OPS = ("count", "count_where", "sum", "min", "max")
FIELD_ARGS = ("total", "free", "used", "part", "field")


def _compute(
    v: Any,
    path: str,
    fields: list[str] | None,
    params: Any,
    ops: tuple[str, ...],
    query: bool,
) -> dict[str, Any]:
    d = lib._mapping(v, path)
    op = d.get("op")
    if "op" not in d:
        raise TemplateError(path, "missing key: op")
    if not isinstance(op, str) or op not in ops:
        raise TemplateError(join(path, "op"), f"unknown compute op: {op}")
    required, allowed = SENSOR_OPS[op]
    lib._keys(d, path, ("op", *allowed), ())
    for a in required:
        if a not in d:
            raise TemplateError(path, f"missing argument {a} for op {op}")
    if op in ("pct_used", "forecast_days") and ("free" in d) == ("used" in d):
        raise TemplateError(path, f"missing argument free or used for op {op}")
    out: dict[str, Any] = {"op": op}
    for a in allowed:
        if a not in d:
            continue
        apath = join(path, a)
        if a in FIELD_ARGS:
            out[a] = _field_ref(d[a], apath, fields, query)
        elif a == "where":
            out[a] = _where(d[a], apath, fields, params, query)
        elif a == "format":
            if d[a] not in AGE_FORMATS:
                raise TemplateError(
                    apath, f"invalid value: must be one of {', '.join(AGE_FORMATS)}"
                )
            out[a] = d[a]
        elif a == "map":
            out[a] = _value_map(d[a], apath)
        elif a == "default":
            out[a] = _map_value(d[a], apath)
    return out


CHANNEL_KEYS = (
    "key",
    "name",
    "unit",
    "from",
    "compute",
    "value_map",
    "value_map_default",
    *lib.BOUNDS,
    "primary",
    "skip_when",  # [infra-S5] rows named by a list setting are not evaluated
    "status_from",  # [infra-S5] a crossed bound takes the status of a setting
)


def _channels(
    v: Any,
    path: str,
    fields: list[str] | None,
    params: Any,
    *,
    ops: tuple[str, ...] = tuple(SENSOR_OPS),
    allow_from: bool = True,
    query: bool = True,
    item_fields: Mapping[str, Any] | None = None,
    used: list[str] | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_CHANNELS:
        raise TemplateError(path, f"invalid value: must be a list of 1-{MAX_CHANNELS} items")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    allowed = (
        CHANNEL_KEYS
        if allow_from
        else tuple(k for k in CHANNEL_KEYS if k not in ("from", "value_map", "value_map_default"))
    )
    for i, c in enumerate(v):
        p = join(path, i)
        d = lib._mapping(c, p)
        lib._keys(d, p, allowed, ("key",))
        key = d["key"]
        if not isinstance(key, str) or not CHANNEL_KEY_RE.match(key):
            raise TemplateError(
                join(p, "key"), "invalid value: key must match ^[a-z][a-z0-9_]{0,31}$"
            )
        if key in seen:
            raise TemplateError(join(p, "key"), f"duplicate key: {key}")
        seen.add(key)
        if allow_from and ("from" in d) == ("compute" in d):
            raise TemplateError(p, "invalid value: exactly one of from and compute")
        if not allow_from and "compute" not in d:
            raise TemplateError(p, "missing key: compute")
        ch: dict[str, Any] = {
            "key": key,
            "name": _opt_text(d.get("name"), join(p, "name"), 1, 64),
            "unit": lib._str(d.get("unit", ""), join(p, "unit"), 0, 16),
            "from": None,
            "compute": None,
        }
        if "from" in d:
            ch["from"] = _field_ref(d["from"], join(p, "from"), fields, query)
        else:
            ch["compute"] = _compute(d["compute"], join(p, "compute"), fields, params, ops, query)
        if allow_from:
            vm = d.get("value_map")
            ch["value_map"] = None if vm is None else _value_map(vm, join(p, "value_map"))
            vmd = d.get("value_map_default")
            if vmd is not None and vm is None:
                raise TemplateError(
                    join(p, "value_map_default"), "invalid value: value_map_default needs value_map"
                )
            ch["value_map_default"] = (
                None
                if vm is None
                else _map_value(vmd if vmd is not None else "warning", join(p, "value_map_default"))
            )
        for b in lib.BOUNDS:
            if isinstance(d.get(b), Mapping):  # [infra-S5] {setting, param}
                ch[b], ref = _setting_number(d[b], join(p, b), params, item_fields, used)
                ch.setdefault("bounds_from", {})[b] = ref
            else:
                ch[b] = _opt_number(d.get(b), join(p, b))
        if d.get("skip_when") is not None:  # [infra-S5] present only when used
            spath = join(p, "skip_when")
            sw = lib._mapping(d["skip_when"], spath)
            lib._keys(sw, spath, ("field", "in_setting"), ("field", "in_setting"))
            ch["skip_when"] = {
                "field": _field_ref(sw["field"], join(spath, "field"), fields, query),
                "in_setting": _setting_name(sw["in_setting"], join(spath, "in_setting"), "list"),
            }
        if d.get("status_from") is not None:  # [infra-S5] present only when used
            spath = join(p, "status_from")
            sf = lib._mapping(d["status_from"], spath)
            lib._keys(sf, spath, ("setting",), ("setting",))
            ch["status_from"] = {
                "setting": _setting_name(sf["setting"], join(spath, "setting"), "status")
            }
        ch["primary"] = lib._bool(d.get("primary", False), join(p, "primary"))
        out.append(ch)
    primaries = [c for c in out if c["primary"]]
    if len(primaries) > 1:
        raise TemplateError(path, "invalid value: only one channel may be primary")
    if not primaries:
        out[0]["primary"] = True
    return out


# ------------------------------------------------------------------ sensors, sets, rollups
def _sensors(v: Any, queries: Mapping[str, dict[str, Any]], params: Any) -> list[dict[str, Any]]:
    out = []
    seen: set[str] = set()
    for i, s in enumerate(_items(v, "sensors", "sensors", MAX_SENSORS)):
        path = join("sensors", i)
        d = lib._mapping(s, path)
        lib._keys(
            d,
            path,
            (
                "id", "name", "query", "interval_s", "channels", "availability", "for_each",
                "for_each_when",  # [infra-S7]
            ),
            ("id", "name", "query", "channels"),
        )  # fmt: skip
        sid = _id(d, path, seen)
        q = d["query"]
        if q not in queries:
            raise TemplateError(join(path, "query"), f"unknown query: {q}")
        fe, item_fields = _for_each(d, path, params)
        if fe != queries[q].get("for_each"):  # [infra-S3] the expanded query of the same list
            what = f"for_each sensor {sid}" if fe else f"sensor {sid}"
            raise TemplateError(
                join(path, "query"),
                f"{what} reads query {q} of another list" if queries[q].get("for_each")
                or fe else f"{what} reads query {q}",
            )  # fmt: skip
        if queries[q].get("each_member"):  # [infra-S7] a set reads it (rows per member)
            raise TemplateError(join(path, "query"), EACH_MEMBER_FEEDS_SETS)
        fw = _for_each_when(d, path, item_fields)  # [infra-S7] the same items as the query
        qfw = queries[q].get("for_each_when")
        if fw is not None and fw != qfw:
            raise TemplateError(
                join(path, "for_each_when"),
                f"for_each_when must match query {q} ({qfw})"
                if qfw
                else f"query {q} has no for_each_when",
            )
        used: list[str] = []
        name = _text(d["name"], join(path, "name"), 1, 128)
        _item_names(name, item_fields, join(path, "name"), used)
        raw_channels, restore = _channel_items(
            d["channels"], item_fields, join(path, "channels"), used
        )
        sensor = {
            "id": sid,
            "name": name,
            "query": q,
            "interval_s": lib._opt_int(d.get("interval_s"), join(path, "interval_s"), 10, 86400),
            "channels": _channels(
                raw_channels,
                join(path, "channels"),
                queries[q]["row_fields"],
                params,
                item_fields=item_fields,
                used=used,
            ),
        }
        for idx, key, ref in restore:
            sensor["channels"][idx][key] = {"item": ref}
        for idx, ch in enumerate(sensor["channels"]):
            if isinstance(ch.get("name"), dict):
                _item_names(
                    ch["name"], item_fields, join(join(join(path, "channels"), idx), "name"), used
                )
        if fe is not None:
            if not used:
                raise TemplateError(join(path, "for_each"), "for_each without an item reference")
            sensor["for_each"] = fe
            if qfw:  # [infra-S7] copies follow the query's items (present only when used)
                sensor["for_each_when"] = qfw
        # [infra-S1] the sensor whose state is the device's availability (data-model
        # § dependency_mode infra); the key only when set, so F0 templates keep their digest
        if lib._bool(d.get("availability", False), join(path, "availability")):
            sensor["availability"] = True
        out.append(sensor)
    _expanded_ids_free("sensors", out)
    return out


def _item_names(
    name: Mapping[str, str], fields: Mapping[str, Any] | None, path: str, used: list[str]
) -> None:
    for lang, text in name.items():
        for m in _ITEM_NAME_RE.finditer(text):
            if fields is None:
                raise TemplateError(
                    join(path, lang), "invalid value: {item.…} is only allowed in a for_each entry"
                )
            if m.group(1) not in fields:
                raise TemplateError(join(path, lang), f"unknown item field: {m.group(1)}")
            used.append(m.group(1))


def _channel_items(
    v: Any, fields: Mapping[str, Any] | None, path: str, used: list[str]
) -> tuple[Any, list[tuple[int, str, str]]]:
    """Channel `unit` and threshold values given as `{item: f}`: checked (a string field for the
    unit, a number for a bound) and set aside so the channel rules see a plain value."""
    if not isinstance(v, list):
        return v, []
    out, restore = [], []
    for i, c in enumerate(v):
        if not isinstance(c, Mapping):
            out.append(c)
            continue
        c = dict(c)
        for key in ("unit", *lib.BOUNDS):
            ref = item_ref(c.get(key))
            if ref is None:
                continue
            p = join(join(path, i), key)
            if fields is None:
                raise TemplateError(p, "invalid value: {item} is only allowed in a for_each entry")
            if ref not in fields:
                raise TemplateError(p, f"unknown item field: {ref}")
            _check_item_type(
                ref, fields[ref], ("string",) if key == "unit" else ("integer", "number"), p
            )
            used.append(ref)
            restore.append((i, key, ref))
            c[key] = "" if key == "unit" else None
        out.append(c)
    return out, restore


SET_KEYS = (
    "id",
    "name",
    "description",
    "query",
    "key",
    "label",
    "attributes",
    "track",
    "auto_add",
    "exclude",
    "max",
    "missing_policy",
    "missing_days",
    "sync_interval_s",
    "sensor",
    "purge_missing",  # [infra-S2] data-model § Schema-2 additions
    "label_alt",  # [win-preview] a readable label for rows whose label field is not one
)
MAX_LABEL_ALT = 4
_LABEL_SLOT = re.compile(r"\{(\w+)(?::(\w+))?\}")
LABEL_FORMATS = ("size",)  # `{Capacity:size}` → "614 MB" / "100 GB"


def _exclude(v: Any, path: str, fields: list[str] | None, params: Any) -> list[dict]:
    """A set's `exclude` rules; [win-preview] a rule may carry `unless: {param: <boolean>}`:
    the binding snapshot drops it while that param is true (`resolve.gate_rules`)."""
    if not isinstance(v, list):
        raise TemplateError(path, "invalid value: must be a list of rules")
    gates: list[str | None] = []
    plain: list[Any] = []
    for i, r in enumerate(v):
        if isinstance(r, Mapping) and "unless" in r:
            upath = join(join(path, i), "unless")
            ref = param_ref(r["unless"])
            if ref is None:
                raise TemplateError(upath, "invalid value: must be {param: <a boolean param>}")
            _check_param(ref, ("boolean",), upath, params)
            gates.append(ref)
            plain.append({k: x for k, x in r.items() if k != "unless"})
        else:
            gates.append(None)
            plain.append(r)
    out = _rules(plain, path, fields, params, True)
    for rule, ref in zip(out, gates, strict=True):
        if ref is not None:
            rule["unless"] = {"param": ref}
    return out


def _label_alt(v: Any, path: str, fields: list[str] | None, params: Any) -> list[dict[str, Any]]:
    """[win-preview] `label_alt: [{when: [rule …], label: l10n}]` (1-4, the first whose rules all
    match gives the row's label): `{Field}` is a row field's text, `{Field:size}` a byte count
    as "614 MB" (`plan.human_size`)."""
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_LABEL_ALT:
        raise TemplateError(path, f"invalid value: must be a list of 1-{MAX_LABEL_ALT} entries")
    out = []
    for i, e in enumerate(v):
        epath = join(path, i)
        d = lib._mapping(e, epath)
        lib._keys(d, epath, ("when", "label"), ("when", "label"))
        when = _rules(d["when"], join(epath, "when"), fields, params, True)
        if not when:
            raise TemplateError(join(epath, "when"), "invalid value: at least one rule")
        label = _text(d["label"], join(epath, "label"), 1, 128)
        for lang, text in label.items():
            for m in _LABEL_SLOT.finditer(text):
                _field_ref(m.group(1), join(join(epath, "label"), lang), fields, True)
                if m.group(2) is not None and m.group(2) not in LABEL_FORMATS:
                    raise TemplateError(
                        join(join(epath, "label"), lang), f"unknown format: {m.group(2)}"
                    )
        out.append({"when": when, "label": label})
    return out


def _label_name(v: Any, path: str) -> dict[str, str]:
    name = _text(v, path, 1, 128)
    for lang, text in name.items():
        if "{label}" not in text:
            raise TemplateError(join(path, lang), "invalid value: needs {label}")
    return name


def _sets(v: Any, queries: Mapping[str, dict[str, Any]], params: Any) -> list[dict[str, Any]]:
    out = []
    seen: set[str] = set()
    for i, s in enumerate(_items(v, "instance_sets", "instance_sets", MAX_SETS)):
        path = join("instance_sets", i)
        d = lib._mapping(s, path)
        lib._keys(
            d,
            path,
            SET_KEYS,
            ("id", "name", "query", "key", "label", "attributes", "max", "missing_policy"),
        )
        sid = _id(d, path, seen)
        q = d["query"]
        if q not in queries:
            raise TemplateError(join(path, "query"), f"unknown query: {q}")
        fields = queries[q]["row_fields"]
        fe = queries[q].get("for_each")
        if fe and fields is not None:  # [infra-S7] the union of the copies; rows gain `item`
            fields = list(dict.fromkeys((*fields, ITEM_FIELD)))
        apath = join(path, "attributes")
        attrs = d["attributes"]
        if not isinstance(attrs, list):
            raise TemplateError(apath, "invalid value: must be a list")
        if len(attrs) > MAX_ATTRIBUTES:
            raise TemplateError(apath, f"invalid value: at most {MAX_ATTRIBUTES} attributes")
        attributes: list[str] = []
        for j, a in enumerate(attrs):
            a = _field_ref(a, join(apath, j), fields, True)
            if a in attributes:
                raise TemplateError(join(apath, j), f"duplicate field: {a}")
            attributes.append(a)
        track: list[str] = []
        if d.get("track") is not None:
            tpath = join(path, "track")
            if not isinstance(d["track"], list):
                raise TemplateError(tpath, "invalid value: must be a list")
            for j, t in enumerate(d["track"]):
                if t not in attributes:
                    raise TemplateError(join(tpath, j), f"invalid value: {t} is not an attribute")
                if t not in track:
                    track.append(t)
        auto_add = None
        if d.get("auto_add") is not None:
            aapath = join(path, "auto_add")
            if not isinstance(d["auto_add"], list):
                raise TemplateError(aapath, "invalid value: must be a list of rule lists")
            if len(d["auto_add"]) > MAX_RULE_LISTS:
                raise TemplateError(aapath, f"invalid value: at most {MAX_RULE_LISTS} rule lists")
            auto_add = [
                _rules(lst, join(aapath, j), fields, params, True)
                for j, lst in enumerate(d["auto_add"])
            ]
        exclude = (
            None
            if d.get("exclude") is None
            else _exclude(d["exclude"], join(path, "exclude"), fields, params)
        )
        policy = d["missing_policy"]
        if policy not in MISSING_POLICIES:
            raise TemplateError(
                join(path, "missing_policy"),
                f"invalid value: must be one of {', '.join(MISSING_POLICIES)}",
            )
        sensor = None
        if d.get("sensor") is not None:
            spath = join(path, "sensor")
            sd = lib._mapping(d["sensor"], spath)
            lib._keys(sd, spath, ("name", "channels"), ("name", "channels"))
            sensor = {
                "name": _label_name(sd["name"], join(spath, "name")),
                "channels": _channels(sd["channels"], join(spath, "channels"), fields, params),
            }
        out.append(
            {
                "id": sid,
                "name": _text(d["name"], join(path, "name"), 1, 64),
                "description": _opt_text(d.get("description"), join(path, "description"), 0, 300),
                "query": q,
                "key": _set_field(d["key"], join(path, "key"), fields),
                "label": _set_field(d["label"], join(path, "label"), fields),
                "attributes": attributes,
                "track": track,
                "auto_add": auto_add,
                "exclude": exclude,
                "max": _set_max(d["max"], join(path, "max")),
                "missing_policy": policy,
                "missing_days": lib._int(
                    d.get("missing_days", 7), join(path, "missing_days"), 1, 365
                ),
                "sync_interval_s": lib._int(
                    d.get("sync_interval_s", 3600), join(path, "sync_interval_s"), 600, 86400
                ),
                "sensor": sensor,
            }
        )
        if fe:  # [infra-S7] a set over a for_each query; present only when used
            out[-1]["for_each"] = fe
        if isinstance(d["max"], Mapping):  # [infra-S5] present only when used
            out[-1]["max_from"] = {"setting": d["max"]["setting"]}
        if d.get("label_alt") is not None:  # [win-preview] present only when declared
            out[-1]["label_alt"] = _label_alt(
                d["label_alt"], join(path, "label_alt"), fields, params
            )
        if d.get("purge_missing") is not None:  # [infra-S2] present only when true
            if lib._bool(d["purge_missing"], join(path, "purge_missing")):
                out[-1]["purge_missing"] = True
    return out


MAX_KEY_FIELDS = 4
KEY_JOIN = "/"  # [infra-S7] `key: [item, member]` → `intranet/sp-wfe2`
LABEL_JOIN = " / "


def _set_field(v: Any, path: str, fields: list[str] | None) -> str | list[str]:
    """A set's `key` / `label`: a row field, or [infra-S7] a list of 2-4 row fields whose
    values are joined (`row_value`) — e.g. `[item, member]` over an `each_member` query."""
    if not isinstance(v, list):
        return _field_ref(v, path, fields, True)
    if not 2 <= len(v) <= MAX_KEY_FIELDS:
        raise TemplateError(path, f"invalid value: must be a field or a list of 2-{MAX_KEY_FIELDS}")
    out = [_field_ref(x, join(path, i), fields, True) for i, x in enumerate(v)]
    if len(set(out)) != len(out):
        raise TemplateError(path, "invalid value: a field is named twice")
    return out


def row_value(row: Mapping[str, Any], spec: str | list[str], sep: str = KEY_JOIN) -> Any:
    """A set row's key / label value: the field's, or the listed fields' joined with `sep`
    (None when one of them is empty: the row has no key)."""
    if isinstance(spec, str):
        return row.get(spec)
    parts = [row.get(f) for f in spec]
    if any(p is None or p == "" for p in parts):
        return None
    return sep.join(str(p) for p in parts)


def _set_max(v: Any, path: str) -> int:
    """A number, or [infra-S5] `{setting: <limit key>}`: the setting's default (clamped to the
    format limit) is the plain value; the setting is resolved at set sync."""
    if isinstance(v, Mapping):
        d = lib._mapping(v, path)
        lib._keys(d, path, ("setting",), ("setting",))
        key = _setting_name(d["setting"], join(path, "setting"), "number")
        return max(1, min(int(setting_default(key)), MAX_SET_INSTANCES))
    return lib._int(v, path, 1, MAX_SET_INSTANCES)


def _set_fields(s: Mapping[str, Any]) -> list[str]:
    """Fields a rollup / view may read of a set's instances."""
    chans = [f"channel.{c['key']}" for c in (s["sensor"] or {}).get("channels", [])]
    return ["key", "label", *s["attributes"], *chans]


def _rollups(
    v: Any, sets: Mapping[str, dict[str, Any]], sensor_ids: set[str], params: Any
) -> list[dict[str, Any]]:
    out = []
    seen: set[str] = set()
    for i, r in enumerate(_items(v, "rollups", "rollups", MAX_ROLLUPS)):
        path = join("rollups", i)
        d = lib._mapping(r, path)
        lib._keys(
            d,
            path,
            ("id", "name", "set", "channels", "list_field"),
            ("id", "name", "set", "channels"),
        )
        rid = _id(d, path, seen)
        if rid in sensor_ids:  # a template sensor and a rollup share one id space (dashboards)
            raise TemplateError(join(path, "id"), f"duplicate id: {rid}")
        sk = d["set"]
        if sk not in sets:
            raise TemplateError(join(path, "set"), f"unknown set: {sk}")
        s = sets[sk]
        list_field = d.get("list_field")
        if list_field is not None and list_field != "label" and list_field not in s["attributes"]:
            raise TemplateError(join(path, "list_field"), f"unknown field: {list_field}")
        out.append(
            {
                "id": rid,
                "name": _text(d["name"], join(path, "name"), 1, 128),
                "set": sk,
                "channels": _channels(
                    d["channels"],
                    join(path, "channels"),
                    _set_fields(s),
                    params,
                    ops=ROLLUP_OPS,
                    allow_from=False,
                    query=False,
                ),
                "list_field": list_field,
            }
        )
    return out


# ------------------------------------------------------------------ views
# [infra-S2] S2-15 `backed_by.*` column fields (architecture § IT.7.12a): only in a view with
# `backed_by`; the target template is another file, so `backed_by.attr.<a>` checks the name only
BACKED_BY_FIXED_FIELDS = ("backed_by.label", "backed_by.device", "backed_by.status")
BACKED_ATTR_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


def _view_field(
    v: Any,
    path: str,
    s: Mapping[str, Any],
    other: Mapping[str, Any] | None,
    backed: bool = False,
) -> str:
    ok = False
    if isinstance(v, str):
        if v in VIEW_FIXED_FIELDS:
            ok = True
        elif v.startswith("attr."):
            ok = v[5:] in s["attributes"]
        elif v.startswith("channel."):
            ok = v in _set_fields(s)
        elif v == "lookup.label":
            ok = other is not None
        elif v.startswith("lookup.attr."):
            ok = other is not None and v[12:] in other["attributes"]
        elif v in BACKED_BY_FIXED_FIELDS:
            ok = backed
        elif v.startswith("backed_by.attr."):
            # [infra-S5] a target set's attribute: S4's are WMI property names (`OwnerNode`)
            ok = backed and bool(BACKED_ATTR_RE.match(v[15:]))
    if not ok:
        raise TemplateError(path, f"unknown field: {v}")
    return str(v)


# [infra-S1] object views (architecture § IT.6.7): a table over the vSphere inventory objects
OBJECT_VIEW_TYPES = ("vm", "host", "cluster", "datastore")
OBJECT_VIEW_FIXED = ("label", "key", "status", "since", "device", "host.name", "cluster.name")
OBJECT_CONDITIONS = (
    "power_off_unexpected",
    "snapshot_age",
    "tools_not_running",
    "heartbeat_lost",
    "guest_disk_full",
)


def object_view_attributes(obj_type: str) -> tuple[str, ...]:
    from netmon.infra.vsphere import attrs

    extra = ("snapshot_oldest_age_d",) if obj_type == "vm" else ()
    return (*attrs.ATTRIBUTES.get(obj_type, {}), *extra)


def _object_field(v: Any, path: str, obj_type: str) -> str:
    ok = False
    if isinstance(v, str):
        if v in OBJECT_VIEW_FIXED:
            ok = True
        elif v.startswith("attr."):
            ok = v[5:] in object_view_attributes(obj_type)
        elif v.startswith("condition."):
            ok = v[10:] in OBJECT_CONDITIONS
    if not ok:
        raise TemplateError(path, f"unknown field: {v}")
    return str(v)


def _object_view(d: Mapping[str, Any], path: str, vid: str, source: str) -> dict[str, Any]:
    if source != "vsphere":
        raise TemplateError(join(path, "objects"), "object views need a vsphere template")
    if d.get("lookup") is not None:
        raise TemplateError(join(path, "lookup"), "lookup is not allowed on object views")
    if d.get("backed_by") is not None:
        raise TemplateError(join(path, "backed_by"), "backed_by is not allowed on object views")
    t = d["objects"]
    if t not in OBJECT_VIEW_TYPES:
        raise TemplateError(
            join(path, "objects"),
            f"invalid value: must be one of {', '.join(OBJECT_VIEW_TYPES)}",
        )
    cpath = join(path, "columns")
    cols = d["columns"]
    if not isinstance(cols, list) or not 1 <= len(cols) <= MAX_VIEW_COLUMNS:
        raise TemplateError(cpath, f"invalid value: must be a list of 1-{MAX_VIEW_COLUMNS} items")
    columns = []
    for j, c in enumerate(cols):
        p = join(cpath, j)
        cd = lib._mapping(c, p)
        lib._keys(cd, p, ("field", "title", "address"), ("field", "title"))
        field = _object_field(cd["field"], join(p, "field"), t)
        columns.append(
            {
                "field": field,
                "title": _text(cd["title"], join(p, "title"), 1, 64),
                # the address attributes are always address columns (kiosk blanking)
                "address": lib._bool(cd.get("address", False), join(p, "address"))
                or field in OBJECT_ADDRESS_FIELDS,
            }
        )
    sort = []
    if d.get("default_sort") is not None:
        spath = join(path, "default_sort")
        sv = d["default_sort"]
        if not isinstance(sv, list) or len(sv) > MAX_SORT:
            raise TemplateError(spath, f"invalid value: must be a list of 0-{MAX_SORT} items")
        for j, e in enumerate(sv):
            p = join(spath, j)
            ed = lib._mapping(e, p)
            lib._keys(ed, p, ("field", "dir"), ("field",))
            direction = ed.get("dir", "asc")
            if direction not in SORT_DIRS:
                raise TemplateError(join(p, "dir"), "invalid value: must be asc or desc")
            sort.append(
                {"field": _object_field(ed["field"], join(p, "field"), t), "dir": direction}
            )
    cards = []
    if d.get("card_fields") is not None:
        kpath = join(path, "card_fields")
        kv = d["card_fields"]
        if not isinstance(kv, list) or not 1 <= len(kv) <= MAX_CARD_FIELDS:
            raise TemplateError(
                kpath, f"invalid value: must be a list of 1-{MAX_CARD_FIELDS} items"
            )
        cards = [_object_field(f, join(kpath, j), t) for j, f in enumerate(kv)]
    return {
        "id": vid,
        "title": _text(d["title"], join(path, "title"), 1, 128),
        "set": None,
        "objects": t,
        "lookup": None,
        "columns": columns,
        "default_sort": sort,
        "card_fields": cards,
    }


OBJECT_ADDRESS_FIELDS = ("attr.ip", "attr.ips", "attr.mgmt_ip", "attr.hostname")

# ------------------------------------------------------------------ [infra-S7] foreign views
FOREIGN_BINDINGS = ("members",)
FOREIGN_FIXED_FIELDS = ("label", "key", "status", "since", "device")
FOREIGN_ATTR_RE = re.compile(r"^(attr|channel)\.[A-Za-z][A-Za-z0-9_]{0,63}$")
FOREIGN_ONLY = "{k} is only for foreign views"
MAX_CELL_BOUNDS = 8
DIVIDE_BY_MAX = 1_048_576


def _foreign_field(v: Any, path: str) -> str:
    """A foreign view's column: a fixed field or `attr.<a>` / `channel.<k>` — checked against the
    target template at read time (unknown → a null cell), so only the syntax here."""
    if isinstance(v, str) and (v in FOREIGN_FIXED_FIELDS or FOREIGN_ATTR_RE.match(v)):
        return v
    raise TemplateError(path, f"unknown field: {v}")


def _foreign_view(
    d: Mapping[str, Any],
    path: str,
    vid: str,
    params: Mapping[str, dict[str, Any]],
    service: bool,
) -> dict[str, Any]:
    """[infra-S7] IT.12.8 / IT.12.11 item 7: `foreign: {template, set, bindings: members |
    {param: <binding_list key>}}`, `row_filter`, `cell_bounds` (data-model § [infra-S7])."""
    fpath = join(path, "foreign")
    if not service:
        raise TemplateError(fpath, "foreign views are for service templates")
    if "set" in d:
        raise TemplateError(join(path, "set"), "foreign views name their set in foreign")
    if "objects" in d:
        raise TemplateError(join(path, "objects"), "foreign views name their set in foreign")
    for k in ("lookup", "backed_by"):
        if d.get(k) is not None:
            raise TemplateError(join(path, k), "foreign views take no lookup or backed_by")
    fd = lib._mapping(d["foreign"], fpath)
    lib._keys(fd, fpath, ("template", "set", "bindings"), ("template", "set", "bindings"))
    if not isinstance(fd["template"], str) or not lib.ID_RE.match(fd["template"]):
        raise TemplateError(join(fpath, "template"), ID_MESSAGE)
    if not isinstance(fd["set"], str) or not lib.ID_RE.match(fd["set"]):
        raise TemplateError(join(fpath, "set"), ID_MESSAGE)
    bpath = join(fpath, "bindings")
    bsel = fd["bindings"]
    if isinstance(bsel, str) and bsel in FOREIGN_BINDINGS:
        bindings: str | dict[str, str] = bsel
    else:
        ref = param_ref(bsel)
        if ref is None:
            raise TemplateError(bpath, "invalid value: must be members or {param: <key>}")
        _check_param(ref, ("binding_list",), bpath, params)
        if params[ref].get("template") != fd["template"]:
            raise TemplateError(
                bpath, f"param {ref} is not a binding_list of {fd['template']} bindings"
            )
        bindings = {"param": ref}
    cpath = join(path, "columns")
    cols = d["columns"]
    if not isinstance(cols, list) or not 1 <= len(cols) <= MAX_VIEW_COLUMNS:
        raise TemplateError(cpath, f"invalid value: must be a list of 1-{MAX_VIEW_COLUMNS} items")
    columns = []
    for j, c in enumerate(cols):
        p = join(cpath, j)
        cd = lib._mapping(c, p)
        lib._keys(cd, p, ("field", "title", "address"), ("field", "title"))
        columns.append(
            {
                "field": _foreign_field(cd["field"], join(p, "field")),
                "title": _text(cd["title"], join(p, "title"), 1, 64),
                "address": lib._bool(cd.get("address", False), join(p, "address")),
            }
        )
    sort = []
    if d.get("default_sort") is not None:
        spath = join(path, "default_sort")
        sv = d["default_sort"]
        if not isinstance(sv, list) or len(sv) > MAX_SORT:
            raise TemplateError(spath, f"invalid value: must be a list of 0-{MAX_SORT} items")
        for j, e in enumerate(sv):
            p = join(spath, j)
            ed = lib._mapping(e, p)
            lib._keys(ed, p, ("field", "dir"), ("field",))
            direction = ed.get("dir", "asc")
            if direction not in SORT_DIRS:
                raise TemplateError(join(p, "dir"), "invalid value: must be asc or desc")
            sort.append({"field": _foreign_field(ed["field"], join(p, "field")), "dir": direction})
    cards = []
    if d.get("card_fields") is not None:
        kpath = join(path, "card_fields")
        kv = d["card_fields"]
        if not isinstance(kv, list) or not 1 <= len(kv) <= MAX_CARD_FIELDS:
            raise TemplateError(
                kpath, f"invalid value: must be a list of 1-{MAX_CARD_FIELDS} items"
            )
        cards = [_foreign_field(f, join(kpath, j)) for j, f in enumerate(kv)]
    item: dict[str, Any] = {
        "id": vid,
        "title": _text(d["title"], join(path, "title"), 1, 128),
        "set": None,
        "foreign": {"template": fd["template"], "set": fd["set"], "bindings": bindings},
        "lookup": None,
        "columns": columns,
        "default_sort": sort,
        "card_fields": cards,
    }
    if d.get("row_filter") is not None:
        item["row_filter"] = _row_filter(d["row_filter"], join(path, "row_filter"), params)
    if d.get("cell_bounds") is not None:
        item["cell_bounds"] = _cell_bounds(d["cell_bounds"], join(path, "cell_bounds"))
    return item


def _row_filter(v: Any, path: str, params: Mapping[str, dict[str, Any]]) -> dict[str, Any]:
    """`{field: label | attr.<a>, regex: {param: <string key>} | <RE2 ≤ 200>}` (case as
    written: `(?i)` makes it case-insensitive)."""
    d = lib._mapping(v, path)
    lib._keys(d, path, ("field", "regex"), ("field", "regex"))
    field = d["field"]
    if not isinstance(field, str) or not (
        field == "label" or (field.startswith("attr.") and FOREIGN_ATTR_RE.match(field))
    ):
        raise TemplateError(join(path, "field"), f"unknown field: {field}")
    rpath = join(path, "regex")
    ref = param_ref(d["regex"])
    if ref is not None:
        _check_param(ref, ("string",), rpath, params)
        default = params[ref].get("default")
        if isinstance(default, str) and default:
            _regex(default, rpath)  # the shipped default must itself be a safe pattern
        return {"field": field, "regex": {"param": ref}}
    return {"field": field, "regex": _regex(d["regex"], rpath)}


def _cell_bounds(v: Any, path: str) -> list[dict[str, Any]]:
    """`[{field: attr.<a> | channel.<k>, divide_by?, warning_min?, warning_max?, down_min?,
    down_max?}]` (≤ 8): a read-time cell status, never a sensor or an alert."""
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_CELL_BOUNDS:
        raise TemplateError(path, f"invalid value: must be a list of 1-{MAX_CELL_BOUNDS} items")
    out: list[dict[str, Any]] = []
    for i, e in enumerate(v):
        p = join(path, i)
        d = lib._mapping(e, p)
        lib._keys(d, p, ("field", "divide_by", *lib.BOUNDS), ("field",))
        field = d["field"]
        if not isinstance(field, str) or not FOREIGN_ATTR_RE.match(field):
            raise TemplateError(join(p, "field"), f"unknown field: {field}")
        item: dict[str, Any] = {"field": field}
        if d.get("divide_by") is not None:
            item["divide_by"] = lib._int(d["divide_by"], join(p, "divide_by"), 1, DIVIDE_BY_MAX)
        if not any(d.get(b) is not None for b in lib.BOUNDS):
            raise TemplateError(p, "invalid value: needs at least one bound")
        for b in lib.BOUNDS:
            if d.get(b) is None:
                continue
            if isinstance(d[b], Mapping):
                bd = lib._mapping(d[b], join(p, b))
                lib._keys(bd, join(p, b), ("setting",), ("setting",))
                item[b] = {
                    "setting": _setting_name(bd["setting"], join(join(p, b), "setting"), "number")
                }
            else:
                item[b] = _number(d[b], join(p, b))
        out.append(item)
    return out


def _views(
    v: Any,
    sets: Mapping[str, dict[str, Any]],
    source: str = "",
    params: Mapping[str, dict[str, Any]] | None = None,
    service: bool = False,
) -> list[dict[str, Any]]:
    out = []
    seen: set[str] = set()
    keys = (
        "id",
        "title",
        "set",
        "objects",
        "lookup",
        "backed_by",
        "columns",
        "default_sort",
        "card_fields",
        "foreign",  # [infra-S7] IT.12.8
        "row_filter",
        "cell_bounds",
    )
    for i, w in enumerate(_items(v, "views", "views", MAX_VIEWS)):
        path = join("views", i)
        d = lib._mapping(w, path)
        lib._keys(d, path, keys, ("id", "title", "columns"))
        vid = _id(d, path, seen)
        if "foreign" in d:  # [infra-S7] another template's set over chosen bindings
            out.append(_foreign_view(d, path, vid, params or {}, service))
            continue
        for k in ("row_filter", "cell_bounds"):
            if d.get(k) is not None:
                raise TemplateError(join(path, k), FOREIGN_ONLY.format(k=k))
        if ("set" in d) == ("objects" in d):
            raise TemplateError(path, "a view needs exactly one of set / objects")
        if "objects" in d:
            out.append(_object_view(d, path, vid, source))
            continue
        sk = d["set"]
        if sk not in sets:
            raise TemplateError(join(path, "set"), f"unknown set: {sk}")
        s = sets[sk]
        lookup = None
        other = None
        if d.get("lookup") is not None:
            lpath = join(path, "lookup")
            ld = lib._mapping(d["lookup"], lpath)
            if any(k is True for k in ld):  # IT-X11: YAML's unquoted `on:` is the key true
                if "on" in ld:
                    raise TemplateError(lpath, "duplicate key: on")
                ld = {("on" if k is True else k): x for k, x in ld.items()}
            lib._keys(ld, lpath, ("set", "key", "on"), ("set", "key", "on"))
            if ld["set"] not in sets:
                raise TemplateError(join(lpath, "set"), f"unknown set: {ld['set']}")
            other = sets[ld["set"]]
            if ld["key"] not in s["attributes"]:
                raise TemplateError(join(lpath, "key"), f"unknown field: {ld['key']}")
            if ld["on"] != "key" and ld["on"] not in other["attributes"]:
                raise TemplateError(join(lpath, "on"), f"unknown field: {ld['on']}")
            lookup = {"set": ld["set"], "key": ld["key"], "on": ld["on"]}
        backed_by = _backed_by(d.get("backed_by"), join(path, "backed_by"), s, sk)
        backed = backed_by is not None
        cpath = join(path, "columns")
        cols = d["columns"]
        if not isinstance(cols, list) or not 1 <= len(cols) <= MAX_VIEW_COLUMNS:
            raise TemplateError(
                cpath, f"invalid value: must be a list of 1-{MAX_VIEW_COLUMNS} items"
            )
        columns = []
        for j, c in enumerate(cols):
            p = join(cpath, j)
            cd = lib._mapping(c, p)
            lib._keys(cd, p, ("field", "title", "address", "map", "format"), ("field", "title"))
            col: dict[str, Any] = {
                "field": _view_field(cd["field"], join(p, "field"), s, other, backed),
                "title": _text(cd["title"], join(p, "title"), 1, 64),
                "address": lib._bool(cd.get("address", False), join(p, "address")),
            }
            _column_display(cd, col, p)
            columns.append(col)
        sort = []
        if d.get("default_sort") is not None:
            spath = join(path, "default_sort")
            sv = d["default_sort"]
            if not isinstance(sv, list) or len(sv) > MAX_SORT:
                raise TemplateError(spath, f"invalid value: must be a list of 0-{MAX_SORT} items")
            for j, e in enumerate(sv):
                p = join(spath, j)
                ed = lib._mapping(e, p)
                lib._keys(ed, p, ("field", "dir"), ("field",))
                direction = ed.get("dir", "asc")
                if direction not in SORT_DIRS:
                    raise TemplateError(join(p, "dir"), "invalid value: must be asc or desc")
                sfield = _view_field(ed["field"], join(p, "field"), s, other, backed)
                if sfield.startswith("backed_by."):  # S2-15: joined per page, never sortable
                    raise TemplateError(join(p, "field"), "backed_by fields cannot be sorted on")
                sort.append(
                    {
                        "field": sfield,
                        "dir": direction,
                    }
                )
        cards = []
        if d.get("card_fields") is not None:
            kpath = join(path, "card_fields")
            kv = d["card_fields"]
            if not isinstance(kv, list) or not 1 <= len(kv) <= MAX_CARD_FIELDS:
                raise TemplateError(
                    kpath, f"invalid value: must be a list of 1-{MAX_CARD_FIELDS} items"
                )
            cards = [_view_field(f, join(kpath, j), s, other, backed) for j, f in enumerate(kv)]
        item: dict[str, Any] = {
            "id": vid,
            "title": _text(d["title"], join(path, "title"), 1, 128),
            "set": sk,
            "lookup": lookup,
            "columns": columns,
            "default_sort": sort,
            "card_fields": cards,
        }
        if backed_by is not None:  # present only when declared (existing digests unchanged)
            item["backed_by"] = backed_by
        out.append(item)
    return out


# [cluster-views] a view column's display of a raw value (data-model `views[]`, `map` / `format`):
# `map: {<value>: l10n}` names an enumeration's values (a WMI State 0 → "Up"; a value not in the
# map is shown as it is, without a thousands separator); `format: packed_version` shows an
# integer `major << 16 | minor` as "major.minor". Display only: the stored value, the sort, the
# rules and the rollups keep the raw value. Kept on the column only when declared (other
# digests unchanged).
MAX_COLUMN_MAP = 64
COLUMN_FORMATS = ("packed_version",)
DISPLAY_FIELD_PREFIXES = ("attr.", "lookup.attr.")


def _column_display(cd: Mapping[str, Any], col: dict[str, Any], path: str) -> None:
    for k in ("map", "format"):
        if cd.get(k) is not None and not col["field"].startswith(DISPLAY_FIELD_PREFIXES):
            raise TemplateError(join(path, k), f"invalid value: {k} is only for attr.<a> columns")
    if cd.get("map") is not None and cd.get("format") is not None:
        raise TemplateError(join(path, "format"), "invalid value: a column has map or format")
    if cd.get("map") is not None:
        mpath = join(path, "map")
        d = lib._mapping(cd["map"], mpath)
        if not 1 <= len(d) <= MAX_COLUMN_MAP:
            raise TemplateError(mpath, f"invalid value: must have 1-{MAX_COLUMN_MAP} entries")
        out: dict[str, dict[str, str]] = {}
        for k, val in d.items():
            if isinstance(k, bool):
                key = "true" if k else "false"
            elif isinstance(k, int | str) and str(k).strip():
                key = str(k)
            else:
                raise TemplateError(mpath, "invalid value: keys must be strings or integers")
            if key in out:
                raise TemplateError(join(mpath, key), f"duplicate key: {key}")
            out[key] = _text(val, join(mpath, key), 1, 64)
        col["map"] = out
    if cd.get("format") is not None:
        if cd["format"] not in COLUMN_FORMATS:
            raise TemplateError(
                join(path, "format"),
                f"invalid value: must be one of {', '.join(COLUMN_FORMATS)}",
            )
        col["format"] = cd["format"]


def _backed_by(v: Any, path: str, s: Mapping[str, Any], set_id: str) -> dict[str, str] | None:
    """[infra-S2] S2-15 `views[].backed_by: {template, match}` (architecture § IT.7.12a): the
    template id's syntax and the matcher's source attributes on this view's set; the target
    template is another file and is not checked here (a missing target reads as null cells)."""
    if v is None:
        return None
    from netmon.infra.views import backed_by as bb

    d = lib._mapping(v, path)
    lib._keys(d, path, ("template", "match"), ("template", "match"))
    if not isinstance(d["template"], str) or not lib.ID_RE.match(d["template"]):
        raise TemplateError(join(path, "template"), ID_MESSAGE)
    match = d["match"]
    if not isinstance(match, str) or match not in bb.MATCHERS:
        raise TemplateError(join(path, "match"), f"unknown matcher: {match}")
    problem = bb.source_problem(match, s["attributes"], set_id)
    if problem is not None:
        raise TemplateError(path, problem)
    return {"template": d["template"], "match": match}


# ------------------------------------------------------------------ dashboards
def _loc_path(loc: tuple[Any, ...]) -> str:
    path = ""
    for part in loc:
        path = join(path, part if isinstance(part, int) else str(part))
    return path


def _dashboards(
    v: Any,
    tid: str,
    sensor_channels: Mapping[str, list[str]],
    view_ids: set[str],
    for_each_sensors: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    from netmon.dashboards import definition

    out = []
    seen: set[str] = set()
    ctx = definition.Context(max_widgets=MAX_DASHBOARD_WIDGETS, infra_bindings=True)
    for i, dash in enumerate(_items(v, "dashboards", "dashboards", MAX_DASHBOARDS)):
        path = join("dashboards", i)
        d = lib._mapping(dash, path)
        lib._keys(
            d,
            path,
            ("id", "title", "variables", "widgets", "mobile", "companions"),
            ("id", "title", "widgets"),
        )
        did = _id(d, path, seen)
        title = _text(d["title"], join(path, "title"), 1, 128)
        companions = _companions(d.get("companions"), join(path, "companions"), tid)
        doc = {k: copy.deepcopy(d[k]) for k in ("variables", "widgets", "mobile") if k in d}
        doc["schema"] = definition.SCHEMA
        for k, w in enumerate(d.get("widgets") or []):  # [infra-S3] S3-13 (before D1's checks)
            body = _template_sensor_body(w)
            if body is None or body.get("template") != tid:
                continue  # a companion's widgets: the registry (`companion_problems`)
            bad = for_each_widget_problem(w, body.get("sensor") in for_each_sensors)
            if bad is not None:
                raise TemplateError(join(join(join(path, "widgets"), k), bad[0]), bad[1])
        try:
            norm = definition.validate(doc, ctx, loc=("dashboards", i))
        except definition.DefinitionInvalid as exc:
            first = exc.issues[0]
            raise TemplateError(_loc_path(first.loc), first.msg) from None
        for j, var in enumerate(norm["variables"]):
            t = (var.get("filter") or {}).get("template")
            if var["type"] == "binding" and t != tid:
                raise TemplateError(
                    join(join(join(path, "variables"), j), "filter"),
                    f"dashboard variable {var['key']} references template {t} "
                    "(only this template is allowed)",
                )
        index = {
            w.get("id"): k for k, w in enumerate(d.get("widgets") or []) if isinstance(w, dict)
        }
        for w in norm["widgets"]:
            wid = w["id"]
            wpath = join(join(path, "widgets"), index.get(wid, 0))
            bind = w.get("bind")
            if not bind:
                continue
            kind, body = next(iter(bind.items()))
            bpath = join(join(wpath, "bind"), kind)
            if kind not in ("template_sensor", "view", "selector") or (
                kind == "selector" and body.get("template") is None
            ):
                what = "selector without template" if kind == "selector" else kind
                raise TemplateError(
                    join(wpath, "bind"),
                    f"dashboard widget {wid} uses a {what} binding (template dashboards allow "
                    "template_sensor, view and selector with template)",
                )
            if body.get("template") in companions:
                continue  # [infra-S3] checked against the companion by the registry
            if body.get("template") != tid:
                raise TemplateError(
                    join(bpath, "template"),
                    f"dashboard widget {wid} references template {body.get('template')} "
                    + (
                        "(only this template and its companions are allowed)"
                        if companions
                        else "(only this template is allowed)"
                    ),
                )
            if kind == "template_sensor":
                sid = body.get("sensor")
                if sid not in sensor_channels:
                    raise TemplateError(join(bpath, "sensor"), f"unknown sensor: {sid}")
                ch = body.get("channel")
                if ch is not None and ch not in sensor_channels[sid]:
                    raise TemplateError(join(bpath, "channel"), f"unknown channel: {ch}")
            elif kind == "view" and body.get("view") not in view_ids:
                raise TemplateError(join(bpath, "view"), f"unknown view: {body.get('view')}")
        entry = {"id": did, "title": title, **norm}
        if companions:  # [infra-S3] present only when declared (digests unchanged)
            entry["companions"] = companions
        out.append(entry)
    return out


MAX_COMPANIONS = 4


def _companions(v: Any, path: str, tid: str) -> list[str]:
    """[infra-S3] `dashboards[].companions`: ≤ 4 other template ids whose sensors / views the
    widgets may show too (scope `device_of`); resolved against the registry."""
    if v is None:
        return []
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_COMPANIONS:
        raise TemplateError(
            path, f"invalid value: must be a list of 1-{MAX_COMPANIONS} template ids"
        )
    out: list[str] = []
    for i, c in enumerate(v):
        if not isinstance(c, str) or not lib.ID_RE.match(c):
            raise TemplateError(join(path, i), f"invalid value: not a template id: {c}")
        if c == tid:
            raise TemplateError(join(path, i), "invalid value: a template is not its own companion")
        if c not in out:
            out.append(c)
    return out


# [infra-S3] S3-13 widgets over every copy of a `for_each` sensor (api.md § [infra-S3]
# "template_sensor over all copies"; options validated by D1's definition; evaluation S3-14)
FOR_EACH_WIDGET_TYPES = ("status_grid", "status_list", "table", "chart")
COPY_AGGREGATES = ("sum", "max", "min", "count_not_up")


def _template_sensor_body(w: Any) -> dict[str, Any] | None:
    bind = w.get("bind") if isinstance(w, Mapping) else None
    if not isinstance(bind, Mapping) or len(bind) != 1 or "template_sensor" not in bind:
        return None
    body = bind["template_sensor"]
    return body if isinstance(body, dict) else None


def for_each_widget_problem(w: Mapping[str, Any], for_each: bool) -> tuple[str, str] | None:
    """(path inside the widget, message) of a widget naming a template sensor, or None: a
    `for_each` base id needs a list widget or a `value` with `options.aggregate`; `aggregate`
    needs a `for_each` sensor."""
    wid, wtype = w.get("id"), w.get("type")
    opts = w.get("options") if isinstance(w.get("options"), Mapping) else {}
    agg = opts.get("aggregate")
    if for_each:
        if wtype not in FOR_EACH_WIDGET_TYPES and not (wtype == "value" and agg is not None):
            return (
                "bind.template_sensor.sensor",
                f"dashboard widget {wid}: a for_each sensor needs a list widget or value with "
                "aggregate",
            )
        if agg is not None and agg not in COPY_AGGREGATES:
            return (
                "options.aggregate",
                f"invalid value: must be one of {', '.join(COPY_AGGREGATES)}",
            )
        return None
    if agg is not None:
        return "options.aggregate", "aggregate needs a for_each sensor"
    return None


def companion_problems(
    template: Mapping[str, Any], services: Mapping[str, Mapping[str, Any]]
) -> list[tuple[str, str]]:
    """[infra-S3] Widget references into companions: the companion exists and has the sensor
    (and channel) / view (expanded `for_each` sensors cannot be named in a file)."""
    out: list[tuple[str, str]] = []
    for i, dash in enumerate(template.get("dashboards") or []):
        comps = dash.get("companions") or []
        dpath = join("dashboards", i)
        for j, c in enumerate(comps):
            if c not in services:
                out.append((join(join(dpath, "companions"), j), f"unknown companion template: {c}"))
        for k, w in enumerate(dash.get("widgets") or []):
            bind = w.get("bind") or {}
            if not bind:
                continue
            kind, body = next(iter(bind.items()))
            comp = services.get(body.get("template")) if body.get("template") in comps else None
            if comp is None:
                continue
            bpath = join(join(join(dpath, "widgets"), k), "bind")
            if kind == "template_sensor":
                chans = {
                    s["id"]: [c["key"] for c in s["channels"]]
                    for s in (*(comp.get("sensors") or []), *(comp.get("rollups") or []))
                }
                fe = {s["id"] for s in comp.get("sensors") or [] if s.get("for_each")}
                bad = for_each_widget_problem(w, body.get("sensor") in fe)
                if bad is not None:
                    out.append((join(join(join(dpath, "widgets"), k), bad[0]), bad[1]))
                    continue
                if body.get("sensor") not in chans:
                    out.append(
                        (
                            join(bpath, "sensor"),
                            f"unknown sensor: {body.get('sensor')} (template {comp['id']})",
                        )
                    )
                elif (
                    body.get("channel") is not None and body["channel"] not in chans[body["sensor"]]
                ):
                    out.append((join(bpath, "channel"), f"unknown channel: {body['channel']}"))
            elif kind == "view" and body.get("view") not in {
                v["id"] for v in comp.get("views") or []
            }:
                out.append(
                    (
                        join(bpath, "view"),
                        f"unknown view: {body.get('view')} (template {comp['id']})",
                    )
                )
    return out


# ------------------------------------------------------------------ top level
TOP_KEYS = (
    "schema",
    "id",
    "version",
    "vendor",
    "verified",
    "verified_note",
    "name",
    "description",
    "priority",
    "match",
    "replaces",
    "entries",
    "requires",
    "applies_to",
    "coverage_date",
    "supported_versions",
    "best_effort_below",
    "coverage_note",  # [infra-S1]
    "version_probe",
    "instance_param",
    "priority_class",
    "params",
    "event_logs",  # [infra-S3] classic logs beyond System / Application an event_log may read
    "members",  # [infra-S4] the query whose rows are a cluster's member nodes
    "facts",  # [infra-S4] S4-04 binding facts derived from a query's rows (code-known names)
    "collects",  # [infra-S5] false: a non-collecting marker template (no queries)
    "queries",
    "sensors",
    "instance_sets",
    "rollups",
    "views",
    "dashboards",
    "include",  # [1.11 H7] netmon.templates.includes
)
REQUIRED_KEYS = ("id", "name", "priority", "match", "requires", "queries")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _requires(v: Any) -> dict[str, str]:
    d = lib._mapping(v, "requires")
    lib._keys(d, "requires", ("source", "feature", "collector"), ("source", "feature"))
    if not isinstance(d["source"], str) or d["source"] not in SOURCES:
        raise TemplateError("requires.source", f"unknown source: {d['source']}")
    if not isinstance(d["feature"], str) or d["feature"] not in INFRA_AREAS:
        raise TemplateError(
            "requires.feature",
            f"the requires.feature {d['feature']} is not an infrastructure feature",
        )
    out = {"source": d["source"], "feature": d["feature"]}
    if "collector" in d:  # [1.11 stage E] a collector switch of "Server and hardware collectors"
        if not isinstance(d["collector"], str) or d["collector"] not in COLLECTORS:
            raise TemplateError("requires.collector", f"unknown collector: {d['collector']}")
        out["collector"] = d["collector"]
    return out


def _applies_to(v: Any) -> dict[str, list[str]] | None:
    if v is None:
        return None
    d = lib._mapping(v, "applies_to")
    lib._keys(d, "applies_to", ("infra_kind",), ("infra_kind",))
    path = "applies_to.infra_kind"
    vals = d["infra_kind"]
    if not isinstance(vals, list) or not 1 <= len(vals) <= len(INFRA_KINDS):
        raise TemplateError(path, f"invalid value: must be a list of 1-{len(INFRA_KINDS)} items")
    out: list[str] = []
    for i, k in enumerate(vals):
        if k not in INFRA_KINDS:
            raise TemplateError(join(path, i), f"invalid value: unknown infra kind {k}")
        if k not in out:
            out.append(k)
    return {"infra_kind": out}


def _coverage_date(v: Any) -> str | None:
    if v is None:
        return None
    msg = "invalid value: must be a date YYYY-MM-DD"
    if not isinstance(v, str | date) or (isinstance(v, str) and not _DATE_RE.match(v)):
        raise TemplateError("coverage_date", msg)
    if isinstance(v, date):  # YAML reads an unquoted 2026-12-01 as a date
        return v.isoformat()
    try:
        date.fromisoformat(v)
    except ValueError:
        raise TemplateError("coverage_date", msg) from None
    return v


def _phase_end(v: Any, path: str) -> str | None:
    if v is None:
        return None
    msg = "invalid value: must be a date YYYY-MM-DD or null"
    if isinstance(v, date):  # YAML reads an unquoted 2027-04-02 as a date
        return v.isoformat()
    if not isinstance(v, str) or not _DATE_RE.match(v):
        raise TemplateError(path, msg)
    try:
        date.fromisoformat(v)
    except ValueError:
        raise TemplateError(path, msg) from None
    return v


def _supported_item(v: Any, path: str) -> tuple[str, dict[str, Any] | None]:
    """[infra-S1] A `supported_versions` item: the F0 range string, or `{range, phases}` (S1
    decision 6). Returns (range, normalised `{range, phases: [{phase, ends}]}` or None)."""
    if not isinstance(v, Mapping):
        return _range(v, path), None
    lib._keys(v, path, ("range", "phases", "platform"), ("range", "phases"))
    rng = _range(v["range"], join(path, "range"))
    ppath = join(path, "phases")
    items = _items(v["phases"], ppath, "support phases", MAX_SUPPORT_PHASES, 1)
    phases: list[dict[str, Any]] = []
    for i, p in enumerate(items):
        ip = join(ppath, i)
        d = lib._mapping(p, ip)
        lib._keys(d, ip, ("phase", "ends"), ("phase", "ends"))
        if d["phase"] not in SUPPORT_PHASES:
            raise TemplateError(join(ip, "phase"), f"unknown support phase: {d['phase']}")
        phases.append({"phase": str(d["phase"]), "ends": _phase_end(d["ends"], join(ip, "ends"))})
    for i, p in enumerate(phases[:-1]):
        if p["ends"] is None:
            raise TemplateError(
                join(join(ppath, i), "ends"), "only the last phase may have no end date"
            )
    for i in range(1, len(phases)):
        prev, cur = phases[i - 1]["ends"], phases[i]["ends"]
        if cur is not None and prev is not None and cur <= prev:
            raise TemplateError(
                join(join(ppath, i), "ends"), "support phases must end in time order"
            )
    item: dict[str, Any] = {"range": rng, "phases": phases}
    if v.get("platform") is not None:  # [infra-S3] only when declared (digests unchanged)
        ppath = join(path, "platform")
        plat = v["platform"]
        if not isinstance(plat, list) or not 1 <= len(plat) <= MAX_PLATFORM_VALUES:
            raise TemplateError(
                ppath, f"invalid value: must be a list of 1-{MAX_PLATFORM_VALUES} items"
            )
        item["platform"] = [str(x) for x in lib._str_list(plat, ppath, 64)]
    return rng, item


def support_ends(phases: list[Mapping[str, Any]]) -> str | None:
    """`support_ends` of a range: the `ends` of its last counted phase (None = open, and None
    when no phase counts — see `support_phases_out`)."""
    counted = [p for p in phases if p["phase"] in COUNTED_PHASES]
    return counted[-1]["ends"] if counted else None


def support_phases_out(template: Mapping[str, Any]) -> list[dict[str, Any]]:
    """api.md `ServiceTemplateListItem.support_phases`: the normalised phases with `counted`
    per phase and the derived `support_ends` per range (`[]` when the template has none)."""
    return [
        {
            "range": r["range"],
            "phases": [
                {"phase": p["phase"], "ends": p["ends"], "counted": p["phase"] in COUNTED_PHASES}
                for p in r["phases"]
            ],
            "support_ends": support_ends(r["phases"]),
        }
        for r in template.get("support_phases") or []
    ]


MEMBERS_MATCH = ("name",)
# [infra-S4] S4-04 the facts a template may derive (code-known: a template never writes an
# arbitrary fact that drives behaviour) and how
# [infra-S5] QA4 S5-Q1: mssql_instance's `host` (sys.dm_os_host_info answered) and
# `ag_listeners` (the replica has AG listeners) — their rows feed the db writer hook
FACT_NAMES = ("cluster_member", "sql_host_info", "sql_ag_listeners")
FACT_OPS = ("rows",)  # true when the query returned at least one row, false when none
MAX_FACTS = len(FACT_NAMES)


def _facts(v: Any, queries: Mapping[str, dict[str, Any]]) -> list[dict[str, str]]:
    """`facts: [{fact, query, op: rows}]` — lead ruling (a) on S4-04."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for i, f in enumerate(_items(v, "facts", "facts", MAX_FACTS, lo=1)):
        path = join("facts", i)
        d = lib._mapping(f, path)
        lib._keys(d, path, ("fact", "query", "op"), ("fact", "query", "op"))
        name = d["fact"]
        if name not in FACT_NAMES:
            raise TemplateError(join(path, "fact"), f"unknown fact: {name}")
        if name in seen:
            raise TemplateError(join(path, "fact"), f"duplicate fact: {name}")
        seen.add(name)
        qid = d["query"]
        if not isinstance(qid, str) or qid not in queries:
            raise TemplateError(join(path, "query"), f"unknown query: {qid}")
        if queries[qid].get("for_each") or queries[qid].get("each_node"):
            raise TemplateError(
                join(path, "query"),
                "a fact reads one query of the binding (not for_each / each_node)",
            )
        if queries[qid].get("each_member"):  # [infra-S7]
            raise TemplateError(join(path, "query"), EACH_MEMBER_FEEDS_SETS)
        if d["op"] not in FACT_OPS:
            raise TemplateError(
                join(path, "op"), f"invalid value: must be one of {', '.join(FACT_OPS)}"
            )
        out.append({"fact": name, "query": qid, "op": d["op"]})
    return out


def _members(v: Any, queries: Mapping[str, dict[str, Any]]) -> dict[str, Any]:
    """[infra-S4] IT.9.3 `members: {query, key, match: name}` (at most one per template)."""
    d = lib._mapping(v, "members")
    lib._keys(d, "members", ("query", "key", "match"), ("query", "key"))
    qid = d["query"]
    if not isinstance(qid, str) or qid not in queries:
        raise TemplateError("members.query", "members.query must be a query of this template")
    q = queries[qid]
    if q.get("each_node") or q.get("for_each") or q.get("each_member"):
        raise TemplateError("members.query", "members needs exactly one row-set query")
    key = _field_ref(d["key"], "members.key", q["row_fields"], True)
    match = d.get("match", "name")
    if match not in MEMBERS_MATCH:
        raise TemplateError(
            "members.match", f"invalid value: must be one of {', '.join(MEMBERS_MATCH)}"
        )
    return {"query": qid, "key": key, "match": match}


def _version_probe(v: Any, queries: Mapping[str, dict[str, Any]]) -> dict[str, Any] | None:
    if v is None:
        return None
    path = "version_probe"
    d = lib._mapping(v, path)
    keys = ("query", "field", "parse", "edition_field", "platform_field")
    lib._keys(d, path, keys, ("query", "field", "parse"))
    if (
        d["query"] not in queries
        or queries[d["query"]].get("for_each")
        or queries[d["query"]].get("each_node")  # [infra-S4] one value, not one per node
        or queries[d["query"]].get("each_member")  # [infra-S7] the farm has no version probe
    ):
        raise TemplateError(
            join(path, "query"), "version_probe.query must be a query of this template"
        )
    fields = queries[d["query"]]["row_fields"]
    out: dict[str, Any] = {"query": d["query"]}
    for k in ("field", "edition_field", "platform_field"):
        out[k] = None if d.get(k) is None else _field_ref(d[k], join(path, k), fields, True)
    parse = d["parse"]
    ppath = join(path, "parse")
    if parse in ("dotted", "semver"):
        out["parse"] = parse
    elif isinstance(parse, dict) and set(parse) == {"regex"}:
        rx = _regex(parse["regex"], join(ppath, "regex"))
        compiled = compile_safe(rx, ignorecase=False)
        if compiled is None or compiled.groups != 1:
            raise TemplateError(join(ppath, "regex"), "invalid regex: needs exactly one group")
        out["parse"] = {"regex": rx}
    else:
        raise TemplateError(ppath, "invalid value: must be dotted, semver or {regex: …}")
    return out


def validate(data: dict[str, Any], stem: str, ctx: LoadContext) -> dict[str, Any]:
    """Validate one parsed `schema: 2` file; returns the normalised template (every key
    present, without the source keys). Raises TemplateError on the first problem."""
    texts = {} if ctx.text is None else _strict_parse(ctx.text, ctx.suffix)
    token = _SHIPPED.set(ctx.file_source == "shipped")
    ttoken = _BOOL_TEXT.set(texts)
    try:
        return _validate(data, stem, ctx)
    except TemplateError as exc:
        raise _with_hint(exc, data, ctx.suffix) from None
    finally:
        _BOOL_TEXT.reset(ttoken)
        _SHIPPED.reset(token)


def _validate(data: dict[str, Any], stem: str, ctx: LoadContext) -> dict[str, Any]:
    lib._keys(data, "", TOP_KEYS, REQUIRED_KEYS)
    tid = data["id"]
    if not isinstance(tid, str) or not lib.ID_RE.match(tid):
        raise TemplateError("id", ID_MESSAGE)
    if tid != stem:
        raise TemplateError("id", f'id must match the file name (expected "{stem}")')
    desc = data.get("description")
    entries = [
        lib._entry(e, join("entries", i))
        for i, e in enumerate(lib._list(data.get("entries", []), "entries", 0, 100))
    ]
    out: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "id": tid,
        "name": _text(data["name"], "name", 1, 128),
        "description": {"en": "", "he": ""} if desc is None else _text(desc, "description", 0, 500),
        "priority": lib._int(data["priority"], "priority", 0, 1000),
        "match": [
            lib._rule(r, join("match", i))
            for i, r in enumerate(lib._list(data["match"], "match", 0, 20))
        ],
        "entries": entries,
        "version": lib._int(data.get("version", 1), "version", 1),
        "verified": lib._bool(data.get("verified", False), "verified"),
        "verified_note": lib._str(data.get("verified_note", ""), "verified_note", 0, 200),
        "vendor": lib._opt_str(data.get("vendor"), "vendor", 64),
    }
    out["replaces"] = lib._replaces(data.get("replaces"), entries)
    out["requires"] = _requires(data["requires"])
    out["applies_to"] = _applies_to(data.get("applies_to"))
    sv = [
        _supported_item(r, join("supported_versions", i))
        for i, r in enumerate(
            _items(
                data.get("supported_versions"),
                "supported_versions",
                "supported_versions",
                MAX_VERSION_RANGES,
            )
        )
    ]
    supported = [rng for rng, _ in sv]
    out["coverage_date"] = _coverage_date(data.get("coverage_date"))
    if supported and out["coverage_date"] is None:
        raise TemplateError("", "missing key: coverage_date")
    out["supported_versions"] = supported
    # [infra-S1] S1 decision 6: the map items' phases (`supported_versions` stays the ranges)
    out["support_phases"] = [p for _, p in sv if p is not None]
    note = data.get("coverage_note")
    out["coverage_note"] = (
        None if note is None else _text(note, "coverage_note", 1, COVERAGE_NOTE_MAX)
    )
    below = data.get("best_effort_below")
    if below is not None and parse_version(below) is None:
        raise TemplateError("best_effort_below", f"invalid version: {below}")
    out["best_effort_below"] = None if below is None else str(below).strip()
    params = _params(data.get("params"))
    by_param = {p["key"]: p for p in params}
    out["params"] = params
    cluster = out["requires"]["source"] == "winrm" and (out["applies_to"] or {}).get(
        "infra_kind"
    ) == ["service"]  # [infra-S4] where each_node may stand
    # [infra-S5] `collects: false`: a marker that only gives a device a binding (an AG service
    # device's `mssql_ag`): no query, sensor, set, rollup or view; present only when false
    collects = lib._bool(data.get("collects", True), "collects")
    if collects:
        org = out["requires"]["source"] == "ldap"  # [infra-S6] where for_each_member may stand
        derived = derived_row_fields(tid, ctx.file_source)  # [infra-S6] IT.11.8
        farm = out["requires"]["source"] == "http" and (out["applies_to"] or {}).get(
            "infra_kind"
        ) == ["service"]  # [infra-S7] where each_member may stand
        queries = _queries(data["queries"], ctx, by_param, cluster, org, derived, farm)
    else:
        for k in ("queries", "sensors", "instance_sets", "rollups", "views", "version_probe"):
            if data.get(k):
                raise TemplateError(k, f"a template that does not collect has no {k}")
        queries = []
        out["collects"] = False
    if data.get("event_logs") is not None:  # [infra-S3] present only when declared
        out["event_logs"] = _event_logs(data["event_logs"])
    _check_event_logs(queries, out.get("event_logs") or [])
    by_query = {q["id"]: q for q in queries}
    out["queries"] = queries
    out["version_probe"] = _version_probe(data.get("version_probe"), by_query)
    if data.get("members") is not None:  # [infra-S4] present only when declared
        out["members"] = _members(data["members"], by_query)
    if data.get("facts") is not None:  # [infra-S4] S4-04; present only when declared
        out["facts"] = _facts(data["facts"], by_query)
    ip = data.get("instance_param")
    if ip is not None and (ip not in by_param or by_param[ip]["type"] != "string"):
        raise TemplateError("instance_param", f"unknown param: {ip}")
    out["instance_param"] = ip
    pc = data.get("priority_class", "availability")
    if pc not in PRIORITY_CLASSES:
        raise TemplateError(
            "priority_class", f"invalid value: must be one of {', '.join(PRIORITY_CLASSES)}"
        )
    out["priority_class"] = pc
    sensors = _sensors(data.get("sensors"), by_query, by_param)
    out["sensors"] = sensors
    sets = _sets(data.get("instance_sets"), by_query, by_param)
    by_set = {s["id"]: s for s in sets}
    out["instance_sets"] = sets
    rollups = _rollups(data.get("rollups"), by_set, {s["id"] for s in sensors}, by_param)
    out["rollups"] = rollups
    service = (out["applies_to"] or {}).get("infra_kind") == ["service"]
    views = _views(data.get("views"), by_set, out["requires"]["source"], by_param, service)
    out["views"] = views
    channels = {s["id"]: [c["key"] for c in s["channels"]] for s in (*sensors, *rollups)}
    out["dashboards"] = _dashboards(
        data.get("dashboards"),
        tid,
        channels,
        {v["id"] for v in views},
        frozenset(s["id"] for s in sensors if s.get("for_each")),
    )
    if data.get("include") is not None:  # [1.11 H7] only when the file has it
        from netmon.templates.includes import parse

        out["include"] = parse(data["include"])
    return copy.deepcopy(out)


ANY_CLASSIC = "any_classic"  # [infra-S3] S3-11: any classic log name, never Security
NEVER_LOGS = ("security",)


def _event_logs(v: Any) -> list[str]:
    """[infra-S3] `event_logs: [name | any_classic]` (≤ 10 classic log names; `Security` is
    never read)."""
    from netmon.infra.kinds.event_log import LOG_RE

    if not isinstance(v, list) or not 1 <= len(v) <= MAX_EVENT_LOGS:
        raise TemplateError(
            "event_logs", f"invalid value: must be a list of 1-{MAX_EVENT_LOGS} log names"
        )
    out: list[str] = []
    for i, name in enumerate(v):
        if name == ANY_CLASSIC:
            pass
        elif not isinstance(name, str) or not LOG_RE.match(name):
            raise TemplateError(join("event_logs", i), f"invalid event log name: {name}")
        elif name.lower() in NEVER_LOGS:
            raise TemplateError(join("event_logs", i), "the Security log is never read")
        if name not in out:
            out.append(name)
    return out


def log_allowed(log: Any, declared: list[str]) -> str | None:
    """None when an `event_log` query may read `log`, else the message."""
    from netmon.infra.kinds.event_log import LOG_RE

    if not isinstance(log, str) or not LOG_RE.match(log):
        return f"invalid event log name: {log}"
    if log.lower() in NEVER_LOGS:
        return "the Security log is never read"
    if log in BUILTIN_EVENT_LOGS or log in declared:
        return None
    if ANY_CLASSIC in declared:
        return None
    return f"event log {log} is not declared in event_logs"


def _check_event_logs(queries: list[dict[str, Any]], declared: list[str]) -> None:
    """[infra-S3] An `event_log` query reads `System`, `Application`, a declared log, or (with
    `any_classic`) any classic log but Security. A log from an item is checked at expansion."""
    for i, q in enumerate(queries):
        parts = [(join("queries", i), q)] + [
            (join(join(join("queries", i), "variants"), j), var)
            for j, var in enumerate(q.get("variants") or [])
        ]
        for path, part in parts:
            if part.get("kind") != "event_log":
                continue
            log = (part.get("fields") or {}).get("log")
            if item_ref(log) is not None or param_ref(log) is not None:
                continue
            msg = log_allowed(log, declared)
            if msg is not None:
                raise TemplateError(join(path, "log"), msg)


# ------------------------------------------------------------------ helpers for bindings
SOURCE_KEYS = ("source", "overrides_builtin", "file")


def template_digest(template: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical JSON (sorted keys, UTF-8) of the normalised template, without
    the registry's source keys (`resolved_digest`, the import digest uses the file text)."""
    body = {k: v for k, v in template.items() if k not in SOURCE_KEYS}
    # [infra-S1] keys added by S1 decision 6 count only when used: a file without them keeps
    # its F0 digest (no spurious "upgrade available")
    for key, empty in (("support_phases", []), ("coverage_note", None)):
        if key in body and body[key] == empty:
            del body[key]
    text = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def substitute_refs(obj: Any, params: Mapping[str, Any]) -> Any:
    """A deep copy of `obj` with every typed-field reference `{param: key}` replaced by the
    param value (text segments such as an http_get path are the kind's own business:
    `http_get.substitute_path`). KeyError for an undeclared key."""
    ref = param_ref(obj)
    if ref is not None:
        return copy.deepcopy(params[ref])
    if isinstance(obj, dict):
        return {k: substitute_refs(v, params) for k, v in obj.items()}
    if isinstance(obj, list):
        return [substitute_refs(v, params) for v in obj]
    return obj


# ------------------------------------------------------------------ import (F0-04b)
IMPORT_SOURCE = "user"  # an imported file is a user file (community files too)


def content_digest(content: str) -> str:
    """The import digest: SHA-256 of the file text (UTF-8) as uploaded."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def check_import(
    file_name: str, content: str, *, user_sql_allowed: bool = False
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Validate an uploaded template file exactly as the loader would validate it in the user
    directory. Returns (normalised template, []) or (None, [TemplateLoadError])."""
    suffix = ""
    if "." in file_name:
        suffix = "." + file_name.rsplit(".", 1)[1].lower()
    stem = file_name[: -len(suffix)] if suffix else file_name
    tid: str | None = None
    try:
        if suffix not in lib.EXTENSIONS:
            raise TemplateError("", "invalid value: the file name must end in .yaml, .yml or .json")
        if len(content.encode("utf-8")) > lib.MAX_FILE_BYTES:
            raise TemplateError("", f"file too large (max {lib.MAX_FILE_BYTES // 1024} KiB)")
        data = lib.parse_text(content.removeprefix("\ufeff"), suffix)
        if isinstance(data, dict) and isinstance(data.get("id"), str):
            tid = data["id"]
        ctx = LoadContext(
            source=IMPORT_SOURCE,
            user_sql_allowed=user_sql_allowed,
            text=content.removeprefix("\ufeff"),
            suffix=suffix,
        )
        return lib.validate_template(data, stem, ctx), []
    except TemplateError as exc:
        return None, [lib._error(IMPORT_SOURCE, file_name, tid, exc.path, exc.message)]
    except RecursionError:
        kind = "JSON" if suffix == ".json" else "YAML"
        return None, [
            lib._error(IMPORT_SOURCE, file_name, tid, "", f"invalid {kind}: nesting too deep")
        ]
