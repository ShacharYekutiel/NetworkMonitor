"""[prefs] Per-account UI preferences (`users.preferences`, `PATCH /api/auth/me`).

This module is the single place that defines which keys exist and what they hold:

- `PREFERENCES`: exact keys -> checker.
- `FAMILIES`: families of similar keys (one per data table: `table.<table id>`) as a validated
  key pattern, a value checker and a cap on how many keys of the family an account may hold.

A new preference is one entry here (plus its use in the frontend, `frontend/src/lib/prefs.ts`).
Anything else is rejected with 422. A JSON `null` in a PATCH removes the key (the UI then uses
its built-in default), so stored values are never null. Every value is bounded (enums, booleans,
short strings, arrays / maps with a maximum length), the family counts are capped and the merged
object is checked against `MAX_BYTES`, so the column cannot grow without bound.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

Check = Callable[[Any], str | None]  # returns an error message or None

_INT_MAX = 2**31 - 1
MAX_BYTES = 32 * 1024  # the whole stored object, JSON-encoded
_COL_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,47}$")
_TREE_KEY = re.compile(r"^[gd][1-9][0-9]{0,9}$")
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$")
MAX_COLUMNS = 40
MAX_TREE_ENTRIES = 500
MIN_WIDTH, MAX_WIDTH = 24, 4000


def _bool(v: Any) -> str | None:
    return None if isinstance(v, bool) else "must be true or false"


def _int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)  # bool is an int subclass


def _id(v: Any) -> str | None:
    return None if _int(v) and 1 <= v <= _INT_MAX else "must be a positive integer id"


def _enum(*values: str) -> Check:
    def check(v: Any) -> str | None:
        return None if v in values and isinstance(v, str) else f"must be one of {list(values)}"

    return check


def _ids(v: Any, what: str) -> str | None:
    if not isinstance(v, list) or len(v) > MAX_COLUMNS:
        return f"{what} must be a list of at most {MAX_COLUMNS} column ids"
    if not all(isinstance(x, str) and _COL_ID.match(x) for x in v):
        return f"{what} must hold column ids"
    return None


def _table_layout(v: Any) -> str | None:
    """`{"order": [column id], "widths": {column id: px}}` (both optional)."""
    if not isinstance(v, dict) or not set(v) <= {"order", "widths"}:
        return "must be an object with 'order' and/or 'widths'"
    if "order" in v and (err := _ids(v["order"], "'order'")):
        return err
    w = v.get("widths", {})
    if not isinstance(w, dict) or len(w) > MAX_COLUMNS:
        return f"'widths' must map at most {MAX_COLUMNS} column ids to pixels"
    for k, px in w.items():
        if not _COL_ID.match(k) or not _int(px) or not MIN_WIDTH <= px <= MAX_WIDTH:
            return f"'widths' must map column ids to {MIN_WIDTH}-{MAX_WIDTH} px"
    return None


def _port_columns(v: Any) -> str | None:
    """`{"shown": [column id], "known": [column id]}`: the shown port-list columns and the
    columns that existed when the choice was saved (new default columns are added once)."""
    if not isinstance(v, dict) or set(v) != {"shown", "known"}:
        return "must be an object with 'shown' and 'known'"
    return _ids(v["shown"], "'shown'") or _ids(v["known"], "'known'")


def _tree_expanded(v: Any) -> str | None:
    """`{"g<id>" | "d<id>": bool}`: groups / devices opened or closed in the inventory tree."""
    if not isinstance(v, dict) or len(v) > MAX_TREE_ENTRIES:
        return f"must be an object of at most {MAX_TREE_ENTRIES} entries"
    if not all(_TREE_KEY.match(k) and isinstance(x, bool) for k, x in v.items()):
        return "must map 'g<group id>' / 'd<device id>' to true or false"
    return None


def _table_view(v: Any) -> str | None:
    """`{"hidden": [column id], "sort": {"col": column id, "dir": "asc" | "desc"}}` (both
    optional): hidden columns and the sort of one list (the notification send log)."""
    if not isinstance(v, dict) or not set(v) <= {"hidden", "sort"}:
        return "must be an object with 'hidden' and/or 'sort'"
    if "hidden" in v and (err := _ids(v["hidden"], "'hidden'")):
        return err
    if "sort" in v:
        s = v["sort"]
        if (
            not isinstance(s, dict)
            or set(s) != {"col", "dir"}
            or not isinstance(s["col"], str)
            or not _COL_ID.match(s["col"])
            or s["dir"] not in ("asc", "desc")
        ):
            return '\'sort\' must be {"col": column id, "dir": "asc" | "desc"}'
    return None


_RELEASE_VERSION = re.compile(r"^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$")


def _release_version(v: Any) -> str | None:
    ok = isinstance(v, str) and _RELEASE_VERSION.match(v)
    return None if ok else "must be a release version such as 1.11.0"


def _model_id(v: Any) -> str | None:
    return None if isinstance(v, str) and _MODEL_ID.match(v) else "must be a model id"


# [dash-D1] dashboard builder (data-model § [dash-D1] Preferences)
MAX_DASHBOARD_ORDER = 200
MAX_DASHVARS_ENTRIES = 10
_DASH_VAR_KEY = re.compile(r"^[a-z][a-z0-9_]{0,15}$")  # the definition's variable key pattern


def _dashboard_home(v: Any) -> str | None:
    """`"overview"` or a dashboard id."""
    if v == "overview" and isinstance(v, str):
        return None
    return None if _id(v) is None else 'must be "overview" or a positive integer id'


def _dashboard_order(v: Any) -> str | None:
    """Distinct dashboard ids (the list / switcher order)."""
    if not isinstance(v, list) or len(v) > MAX_DASHBOARD_ORDER:
        return f"must be a list of at most {MAX_DASHBOARD_ORDER} dashboard ids"
    if not all(_id(x) is None for x in v) or len(set(v)) != len(v):
        return "must hold distinct positive integer ids"
    return None


def _dashvars(v: Any) -> str | None:
    """`{"<variable key>": id}`: the viewer's variable values of one dashboard."""
    if not isinstance(v, dict) or not 1 <= len(v) <= MAX_DASHVARS_ENTRIES:
        return f"must be an object of 1 to {MAX_DASHVARS_ENTRIES} entries"
    if not all(_DASH_VAR_KEY.match(k) and _id(x) is None for k, x in v.items()):
        return "must map variable keys to positive integer ids"
    return None


_INFRA_TAB = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def _infra_server_tab(v: Any) -> str | None:
    """[infra-F0] A server page tab id."""
    if isinstance(v, str) and _INFRA_TAB.match(v):
        return None
    return "must be a tab id (lower-case letters, digits, _ or -; at most 32 characters)"


# [infra-S1] the VM list's saved view (data-model § [infra-S1] Preferences, readings S1-F1)
VMS_VIEW_MAX_BYTES = 2048
VM_SORT_FIELDS = (  # api.md `GET /api/infra/objects` `sort`
    "name",
    "power",
    "host",
    "cluster",
    "guest_os",
    "ip",
    "cpu_mhz",
    "mem_mb_used",
    "snapshot_oldest_age_d",
    "snapshot_count",
    "status",
    "first_seen",
    "deleted_at",
)
_VM_POWER = ("on", "off", "suspended")
_VM_CONDITIONS = (  # data-model § [infra-S1] `infra_inventory_conditions.condition`
    "power_off_unexpected",
    "snapshot_age",
    "tools_not_running",
    "heartbeat_lost",
    "guest_disk_full",
)


def _text(max_len: int) -> Check:
    def check(v: Any) -> str | None:
        if isinstance(v, str) and 1 <= len(v) <= max_len:
            return None
        return f"must be a text of 1 to {max_len} characters"

    return check


def _vm_power(v: Any) -> str | None:
    if isinstance(v, list) and all(isinstance(x, str) and x in _VM_POWER for x in v):
        if len(set(v)) == len(v):
            return None
    return f"must be a list of distinct values of {list(_VM_POWER)}"


_VM_FILTERS: dict[str, Check] = {
    "source": _id,  # the vCenter / standalone ESXi binding id
    "power": _vm_power,
    "condition": _enum("any", *_VM_CONDITIONS),
    "status": _enum("up", "warning", "down"),
    "promoted": _bool,
    "removed": _enum("hide", "include", "only"),
    "host": _text(64),  # a moref, meaningful only with `source`
    "cluster": _text(64),
    "folder": _text(256),  # path prefix
    "tag": _text(128),  # exact tag name
}


def _infra_vms_view(v: Any) -> str | None:
    """[infra-S1] `{"filters"?: {...}, "sort"?: {"field", "dir"}, "hidden"?: [column id]}`: every
    filter of the VM list except the free-text search, its sort and its hidden columns."""
    if not isinstance(v, dict) or not set(v) <= {"filters", "sort", "hidden"}:
        return "must be an object with 'filters', 'sort' and/or 'hidden'"
    if len(json.dumps(v, separators=(",", ":"))) > VMS_VIEW_MAX_BYTES:
        return f"must take at most {VMS_VIEW_MAX_BYTES} bytes"
    f = v.get("filters", {})
    if not isinstance(f, dict):
        return "'filters' must be an object"
    for key, value in f.items():
        check = _VM_FILTERS.get(key)
        if check is None:
            return f"'filters' has an unknown key '{key}'"
        if msg := check(value):
            return f"'filters.{key}' {msg}"
    if ("host" in f or "cluster" in f) and "source" not in f:
        return "'filters.host' / 'filters.cluster' need 'filters.source' (refs are per vCenter)"
    if "sort" in v:
        s = v["sort"]
        if (
            not isinstance(s, dict)
            or set(s) != {"field", "dir"}
            or s["field"] not in VM_SORT_FIELDS
            or not isinstance(s["field"], str)
            or s["dir"] not in ("asc", "desc")
        ):
            return '\'sort\' must be {"field": a sort field of the VM list, "dir": "asc" | "desc"}'
    if "hidden" in v and (err := _ids(v["hidden"], "'hidden'")):
        return err
    return None


# key -> checker. Comments: what it is (UI default when absent).
_FLOWS_CLOUD = {
    "scope": _enum("device", "cloud"),
    "action": _enum("accept", "reject", "all"),
    "group": _enum("ip", "cidr", "eni", "subnet", "vpc"),
    "breakdown_by": _enum("vpc", "subnet", "eni", "account", "action"),
}


def _flows_cloud(v: Any) -> str | None:
    """`{scope, action, group, breakdown_by}` (each optional, enums)."""
    if not isinstance(v, dict) or not set(v) <= set(_FLOWS_CLOUD):
        return f"must be an object with some of {sorted(_FLOWS_CLOUD)}"
    for k, val in v.items():
        err = _FLOWS_CLOUD[k](val)
        if err:
            return f"'{k}' {err}"
    return None


SAVED_FILTERS_MAX = 25  # [1.10.0 search] data-model § [search] Preference `flows_saved_filters`
SAVED_FILTER_NAME_MAX = 64
SAVED_FILTER_EXPR_MAX = 1000


def _flows_saved_filters(v: Any) -> str | None:
    """`[{"name": 1-64 characters, unique case-insensitively, "expr": 1-1000 characters}]`,
    at most 25 (stored as text; the expression is checked when it is used). [1.10.0 search,
    on-prem] an optional `"scope": "device"` (or `"cloud"`, the same as absent) marks which
    scope's language the expression is in; names are unique within a scope; one shared list."""
    if not isinstance(v, list) or len(v) > SAVED_FILTERS_MAX:
        return f"must be a list of at most {SAVED_FILTERS_MAX} saved filters"
    seen: set[tuple[str, str]] = set()
    for f in v:
        if not isinstance(f, dict) or set(f) - {"scope"} != {"name", "expr"}:
            return "each saved filter must be an object with 'name' and 'expr'"
        scope = f.get("scope", "cloud")
        if scope not in ("cloud", "device"):
            return "a saved filter's scope must be 'cloud' or 'device'"
        name, expr = f["name"], f["expr"]
        if not isinstance(name, str) or not name.strip() or len(name) > SAVED_FILTER_NAME_MAX:
            return f"each name must be 1-{SAVED_FILTER_NAME_MAX} characters"
        if not isinstance(expr, str) or not expr.strip() or len(expr) > SAVED_FILTER_EXPR_MAX:
            return f"each expression must be 1-{SAVED_FILTER_EXPR_MAX} characters"
        key = (scope, name.strip().casefold())
        if key in seen:
            return f"the name '{name.strip()}' is used twice (names are compared ignoring case)"
        seen.add(key)
    return None


PREFERENCES: dict[str, Check] = {
    "theme": _enum("system", "light", "dark"),  # colour scheme (system)
    "topology.neighbors": _bool,  # map: show unmanaged neighbours (false)
    "topology.stale": _bool,  # map: show stale links (true)
    "topology.traffic": _bool,  # map: traffic overlay (false)
    "topology.group": _id,  # map: group filter (all groups)
    "logs.live": _bool,  # syslog / traps live tail (false)
    "sensor.history_range": _enum("1h", "24h", "7d", "30d"),  # sensor page chart range (24h)
    "menu.pinned": _bool,  # ☰ menu docked as a side panel (false)
    "menu.tab": _enum("screens", "inventory"),  # ☰ menu tab (screens)
    "tree.expanded": _tree_expanded,  # inventory tree open/closed nodes ({})
    "ports.columns": _port_columns,  # port list column chooser (built-in set)
    "assistant.chat_model": _model_id,  # assistant chat model (the main model)
    # notifications page tab (channels)
    "notifications.tab": _enum("channels", "rules", "grouping", "log"),
    "notification_log.view": _table_view,  # send log: hidden columns, sort (all shown, newest)
    "report.button": _bool,  # [1.8.1] floating "report a bug / request a feature" button (true)
    # [ops] completion toasts (all), also on the operation's own screen (false), the export
    # buttons' preselected choice (direct), [ops-sched] also record and show scheduled runs of
    # discovery profiles / reports whose schedule I saved (false; read by the server)
    "operations.toast": _enum("all", "failures", "off"),
    "operations.toast_own_screen": _bool,
    "exports.mode": _enum("direct", "background"),
    "operations.scheduled": _bool,
    # [1.10.0] part 2: the Flows page's cloud view (scope, action, talker grouping, breakdown)
    "flows_cloud": _flows_cloud,
    # [1.10.0 search] the Flows search bar's saved filters ([] / none)
    "flows_saved_filters": _flows_saved_filters,
}


@dataclass(frozen=True)
class Family:
    name: str
    pattern: re.Pattern[str]
    check: Check
    max_keys: int


FAMILIES: tuple[Family, ...] = (
    # column order and widths of one data table (`useColumnLayout(<table id>)`)
    Family("table", re.compile(r"^table\.[a-z][a-z0-9-]{0,47}$"), _table_layout, 30),
    # [dash-D1] the viewer's variable values of one dashboard (`dashvars.<dashboard id>`); the
    # server never evicts: the UI drops the least recently opened key in the same PATCH
    Family("dashvars", re.compile(r"^dashvars\.[1-9][0-9]{0,9}$"), _dashvars, 30),
    # [dash-D1] two single keys, registered as one-key "families" (exact patterns) rather than in
    # PREFERENCES: tests/test_user_preferences.py (network line) requires its sample to cover
    # every PREFERENCES key, and D1-B10 leaves that file unchanged. Same validation either way.
    Family("dashboard.home", re.compile(r"^dashboard\.home$"), _dashboard_home, 1),  # (overview)
    Family("dashboard.order", re.compile(r"^dashboard\.order$"), _dashboard_order, 1),  # (name)
    # [infra-F0] the server page's last chosen tab (an unknown id: the first tab); same one-key
    # family registration as the two above
    Family("infra.server.tab", re.compile(r"^infra\.server\.tab$"), _infra_server_tab, 1),
    # [infra-S1] the VM list's filters / sort / hidden columns (no search text); one-key family
    Family("infra.vms.view", re.compile(r"^infra\.vms\.view$"), _infra_vms_view, 1),
    # [1.10.0] owner item 8: the release version whose "new version" banner this admin dismissed
    # (a newer release shows the banner again); one-key family as above
    Family("update.dismissed", re.compile(r"^update\.dismissed$"), _release_version, 1),
)


def _checker(key: str) -> Check | None:
    if key in PREFERENCES:
        return PREFERENCES[key]
    for f in FAMILIES:
        if f.pattern.match(key):
            return f.check
    return None


def _value_error(key: str, value: Any) -> str | None:
    check = _checker(key)
    if check is None:
        return f"unknown preference '{key}'"
    if value is not None and (msg := check(value)):
        return f"'{key}' {msg}"
    return None


def validate_patch(v: Any) -> dict[str, Any]:
    """Validate a partial preferences object; raises ValueError naming every bad key."""
    if not isinstance(v, dict):
        raise ValueError("must be an object")
    if len(v) > len(PREFERENCES) + sum(f.max_keys for f in FAMILIES):
        raise ValueError("too many keys")
    errors = [e for key, value in v.items() if (e := _value_error(key, value))]
    if errors:
        raise ValueError("; ".join(errors))
    return v


def validate_stored(merged: dict[str, Any]) -> str | None:
    """The merged object after a PATCH: family caps and the total size."""
    for f in FAMILIES:
        n = sum(1 for k in merged if f.pattern.match(k))
        if n > f.max_keys:
            return f"at most {f.max_keys} '{f.name}.*' preferences"
    if len(json.dumps(merged, separators=(",", ":"))) > MAX_BYTES:
        return f"the preferences may take at most {MAX_BYTES} bytes"
    return None


def split_patch(patch: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """(keys to set, keys to remove) of a validated patch."""
    return (
        {k: v for k, v in patch.items() if v is not None},
        [k for k, v in patch.items() if v is None],
    )


def clean(stored: Any) -> dict[str, Any]:
    """The stored object as returned by the API: only known keys with valid values (a key
    dropped from the whitelist in a later release, or a hand-edited row, is not echoed)."""
    if not isinstance(stored, dict):
        return {}
    return {k: v for k, v in stored.items() if v is not None and _value_error(k, v) is None}


# ---------------------------------------------------------------- [1.9] deep merge (decision 9)
def _merge(target: Any, patch: Any) -> Any:
    """RFC 7386 JSON merge patch: an object merges into the stored object field by field (a
    `null` field removes it), anything else (scalar, array) replaces the stored value."""
    if not isinstance(patch, dict):
        return patch
    out = dict(target) if isinstance(target, dict) else {}
    for k, v in patch.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = _merge(out.get(k), v)
    return out


def merge_patch(stored: Any, patch: Any) -> dict[str, Any]:
    """[1.9] `PATCH /api/auth/me/preferences`: the stored preferences with `patch` merged in as a
    JSON merge patch (a key set to null is removed; an object value merges into the stored
    object, so two windows changing different fields of one preference, e.g. the sort and the
    hidden columns of `notification_log.view`, keep both). Every key the patch touches must be
    known and its merged value valid, else ValueError naming every bad key (nothing applies)."""
    if not isinstance(patch, dict):
        raise ValueError("must be an object")
    if len(patch) > len(PREFERENCES) + sum(f.max_keys for f in FAMILIES):
        raise ValueError("too many keys")
    base = dict(stored) if isinstance(stored, dict) else {}
    merged = _merge(base, patch)
    errors = []
    for key in patch:
        if _checker(key) is None:
            errors.append(f"unknown preference '{key}'")
        elif key in merged and (err := _value_error(key, merged[key])):
            errors.append(err)
    if errors:
        raise ValueError("; ".join(errors))
    return merged
