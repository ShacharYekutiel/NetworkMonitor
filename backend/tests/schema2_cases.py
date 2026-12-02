"""[infra-F0] Shared helpers of the schema-2 loader tests (F0-04a): a valid base template that
uses every section, and `mut()` to derive one broken variant per case."""

from __future__ import annotations

import copy
from typing import Any

from netmon.templates import library, schema2

DROP = object()

BASE: dict[str, Any] = {
    "schema": 2,
    "id": "t_svc",
    "version": 1,
    "name": {"en": "Test service"},
    "priority": 0,
    "match": [],
    "requires": {"source": "http", "feature": "infra_applications"},
    "params": [
        {
            "key": "port",
            "type": "integer",
            "default": 8080,
            "min": 1,
            "max": 65535,
            "label": {"en": "Port"},
        },
        {"key": "inst", "type": "string", "default": "", "label": {"en": "Instance"}},
        {"key": "names", "type": "string_list", "default": [], "label": {"en": "Names"}},
        {"key": "level", "type": "number", "default": 1.5, "label": {"en": "Level"}},
    ],
    "queries": [
        {
            "id": "about",
            "kind": "http_get",
            "interval_s": 60,
            "port": {"param": "port"},
            "path": "/about",
            "extract": [
                {"field": "version", "json_pointer": "/v"},
                {"field": "edition", "json_pointer": "/e"},
            ],
        },
        {
            "id": "items",
            "interval_s": 120,
            "variants": [
                {
                    "when": {"version": ">=2.0"},
                    "verified": True,
                    "kind": "http_get",
                    "path": "/v2/items",
                    "rows": "/items",
                    "extract": [
                        {"field": "name", "json_pointer": "/name"},
                        {"field": "state", "json_pointer": "/state"},
                        {"field": "size", "json_pointer": "/size"},
                        {"field": "free", "json_pointer": "/free"},
                    ],
                },
                {
                    "when": {"version": ">=1.0,<2.0"},
                    "kind": "http_get",
                    "path": "/v1/items",
                    "rows": "/items",
                    "extract": [
                        {"field": "name", "json_pointer": "/n"},
                        {"field": "state", "json_pointer": "/s"},
                    ],
                },
            ],
        },
    ],
    "sensors": [
        {
            "id": "health",
            "name": {"en": "Health"},
            "query": "about",
            "channels": [{"key": "version", "from": "version"}],
        }
    ],
    "instance_sets": [
        {
            "id": "items",
            "name": {"en": "Items"},
            "query": "items",
            "key": "name",
            "label": "name",
            "attributes": ["state", "size", "free"],
            "max": 10,
            "missing_policy": "alert",
            "sensor": {
                "name": {"en": "Item {label}"},
                "channels": [
                    {"key": "used", "compute": {"op": "pct_used", "total": "size", "free": "free"}}
                ],
            },
        },
        {
            "id": "others",
            "name": {"en": "Others"},
            "query": "items",
            "key": "name",
            "label": "name",
            "attributes": ["state"],
            "max": 10,
            "missing_policy": "warning",
        },
    ],
    "rollups": [
        {
            "id": "stopped",
            "name": {"en": "Stopped"},
            "set": "items",
            "channels": [
                {
                    "key": "n",
                    "compute": {
                        "op": "count_where",
                        "where": [{"field": "state", "op": "equals", "value": "stopped"}],
                    },
                }
            ],
        }
    ],
    "views": [
        {
            "id": "items",
            "title": {"en": "Items"},
            "set": "items",
            "columns": [{"field": "label", "title": {"en": "Name"}}],
        }
    ],
    "dashboards": [
        {
            "id": "main",
            "title": {"en": "Main"},
            "variables": [
                {
                    "key": "b",
                    "type": "binding",
                    "label": {"en": "Binding"},
                    "filter": {"template": "t_svc"},
                }
            ],
            "widgets": [
                {
                    "id": "w1",
                    "type": "value",
                    "x": 0,
                    "y": 0,
                    "w": 3,
                    "h": 2,
                    "bind": {
                        "template_sensor": {
                            "template": "t_svc",
                            "sensor": "health",
                            "channel": "version",
                            "scope": {"var": "b"},
                        }
                    },
                },
                {
                    "id": "w2",
                    "type": "table",
                    "x": 0,
                    "y": 2,
                    "w": 12,
                    "h": 4,
                    "bind": {"view": {"template": "t_svc", "view": "items", "scope": {"var": "b"}}},
                },
            ],
        }
    ],
}


def _bilingual(obj: Any) -> Any:
    """Every `{"en": x}` text gets `"he": "x (he)"` (shipped files need both languages)."""
    if isinstance(obj, dict):
        if set(obj) == {"en"} and isinstance(obj["en"], str):
            return {"en": obj["en"], "he": f"{obj['en']} (he)"}
        return {k: _bilingual(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_bilingual(v) for v in obj]
    return obj


BASE = _bilingual(BASE)


def _split(path: str) -> list[str | int]:
    return [int(p) if p.isdigit() else p for p in path.split(".")]


def mut(edits: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    """A deep copy of BASE with `{"queries.0.interval_s": 5, "sensors": DROP}` applied."""
    d = copy.deepcopy(BASE if base is None else base)
    for path, value in edits.items():
        parts = _split(path)
        cur: Any = d
        for p in parts[:-1]:
            cur = cur[p]
        last = parts[-1]
        if value is DROP:
            del cur[last]
        elif isinstance(cur, list) and last == len(cur):
            cur.append(value)
        else:
            cur[last] = copy.deepcopy(value)
    return d


def load(data: Any, source: str = "user", **kw: Any) -> dict[str, Any]:
    ctx = schema2.LoadContext(source=source, **kw)
    return library.validate_template(data, data.get("id", "t_svc"), ctx)


def error_of(data: Any, source: str = "user", **kw: Any) -> tuple[str, str]:
    try:
        load(data, source, **kw)
    except library.TemplateError as exc:
        return exc.path, exc.message
    raise AssertionError("the template loaded")
