"""[dash-D1] Dashboard export / import (api.md § [dash-D1] Import / export).

Export: every id of the definition (sensor ids of `sensor` / `series` bindings, the ids of
scopes, variable defaults and variable filters) is replaced by `{"ref": "rN"}` and `refs` maps
each `rN` to a **natural reference** (device name + host, sensor name + type, group path) —
never an id, a value, a secret or a user name. Ids that do not resolve (0 = already
unresolved, or a deleted object) stay `0`.

Import: the file is checked (shape, version, size), every ref is matched against what the
caller can see (device by (name, host) -> by host -> by name; sensor by (name, type) on the
matched device; group by full path; binding by (template, device, instance_key)), and the
preview carries a SHA-256 digest of the canonical file. Apply re-checks the digest, takes the
user's `mapping` (ref -> id or null) over the proposed matches, stores unresolved refs as `0`
(an unresolved binding-variable default as `null`) and validates the result with the definition
validator.

[infra-F0] IT-X13 (api.md "[infra-F0] Binding references"): binding ids are exported as
`{kind: "binding", template, device: {name, host}, instance_key}` (with F0-06's `InfraIndex`);
the preview adds per ref `used_by` (widget ids, then `var:<key>`) and `reason` (unresolved
binding refs: `no_device` / `not_bound`), and `templates` (every referenced template with its
state here and the widgets using it); `warnings` are one count line per problem class.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from netmon.dashboards.data.principal import Principal

FILE_VERSION = 1
MAX_CANDIDATES = 10
_REF_KEY = re.compile(r"^r[1-9][0-9]{0,5}$")


@dataclass
class Infra:
    """[infra-F0] What binding references need (built by the API): binding id -> (device id,
    template id, instance key) (F0-06 `InfraIndex.bindings`), the installed service templates
    (registry `service_by_id`), whether a feature is ON, the caller's language."""

    bindings: Mapping[int, tuple[int, str, str]] = field(default_factory=dict)
    templates: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    feature_on: Callable[[str], bool] = lambda _f: False
    lang: str = "en"

    def template_name(self, tid: str) -> str:
        t = self.templates.get(tid)
        if t is None:
            return tid
        name = t.get("name") or {}
        return str(name.get(self.lang) or name.get("en") or tid)


class ImportInvalid(ValueError):
    def __init__(self, loc: list[Any], msg: str) -> None:
        super().__init__(msg)
        self.loc = loc
        self.msg = msg

    def details(self) -> list[dict[str, Any]]:
        return [{"loc": self.loc, "msg": self.msg, "code": "import_invalid"}]


# ---------------------------------------------------------------- natural references
def group_path(inv: Any, gid: int) -> list[str]:
    path: list[str] = []
    seen: set[int] = set()
    cur: int | None = gid
    while cur is not None and cur in inv.groups and cur not in seen:
        seen.add(cur)
        path.append(inv.groups[cur]["name"])
        cur = inv.groups[cur]["parent_id"]
    return path[::-1]


def _device_ref(inv: Any, did: int) -> dict[str, Any]:
    d = inv.devices[did]
    return {"name": d["name"], "host": d["host"] or None}


def natural(inv: Any, kind: str, oid: int, infra: Infra | None = None) -> dict[str, Any] | None:
    """The natural reference of an object, None when it does not exist."""
    if kind == "sensor":
        s = inv.sensors.get(oid)
        if s is None or s["device_id"] not in inv.devices:
            return None
        return {
            "kind": "sensor",
            "device": _device_ref(inv, s["device_id"]),
            "sensor": {"name": s["name"], "type": s["type"]},
        }
    if kind == "device":
        if oid not in inv.devices:
            return None
        return {"kind": "device", **_device_ref(inv, oid)}
    if kind == "group":
        if oid not in inv.groups:
            return None
        return {"kind": "group", "path": group_path(inv, oid)}
    if kind == "binding" and infra is not None:
        b = infra.bindings.get(oid)
        if b is None or b[0] not in inv.devices:
            return None
        return {
            "kind": "binding",
            "template": b[1],
            "device": _device_ref(inv, b[0]),
            "instance_key": b[2],
        }
    return None


# ---------------------------------------------------------------- id positions
def _scope_slots(scope: Any) -> list[tuple[dict[str, Any], str, str]]:
    if not isinstance(scope, dict):
        return []
    for key, kind in (("group_id", "group"), ("device_id", "device"), ("binding_id", "binding")):
        if key in scope:
            return [(scope, key, kind)]
    return []


def id_slots(definition: dict[str, Any]) -> list[tuple[dict[str, Any], str, str]]:
    """(container, key, kind) of every id of a normalised definition."""
    slots: list[tuple[dict[str, Any], str, str]] = []
    for var in definition.get("variables", []):
        if var["type"] in ("device", "group", "binding"):
            slots.append((var, "default", var["type"]))
        filt = var.get("filter") or {}
        for key in ("group_id", "parent_group_id"):
            if filt.get(key) is not None:
                slots.append((filt, key, "group"))
    for w in definition.get("widgets", []):
        bind = w.get("bind") or {}
        if "sensor" in bind:
            slots.append((bind["sensor"], "sensor_id", "sensor"))
        for item in bind.get("series", []) or []:
            slots.append((item, "sensor_id", "sensor"))
        for kind in ("selector", "builtin", "view", "template_sensor"):
            if kind in bind:
                slots += _scope_slots(bind[kind].get("scope"))
    return slots


# ---------------------------------------------------------------- export
def export(
    inv: Any,
    name: str,
    definition: dict[str, Any],
    version: str,
    now: str,
    infra: Infra | None = None,
) -> Any:
    doc = copy.deepcopy(definition)
    refs: dict[str, dict[str, Any]] = {}
    by_obj: dict[tuple[str, int], str] = {}
    for container, key, kind in id_slots(doc):
        oid = container.get(key)
        if not isinstance(oid, int) or isinstance(oid, bool) or oid <= 0:
            continue
        ref = by_obj.get((kind, oid))
        if ref is None:
            nat = natural(inv, kind, oid, infra)
            if nat is None:
                container[key] = 0  # a deleted object: unresolved in the file
                continue
            ref = f"r{len(refs) + 1}"
            refs[ref] = nat
            by_obj[(kind, oid)] = ref
        container[key] = {"ref": ref}
    return {
        "netmon_dashboard": FILE_VERSION,
        "exported_at": now,
        "product_version": version,
        "name": name,
        "definition": doc,
        "refs": refs,
    }


def slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:60] or "dashboard"


# ---------------------------------------------------------------- import: file checks
def canonical(file: Any) -> bytes:
    return json.dumps(
        file, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def digest(file: Any) -> str:
    return hashlib.sha256(canonical(file)).hexdigest()


def _str(v: Any, n: int = 256) -> bool:
    return isinstance(v, str) and 0 < len(v) <= n


def _check_ref(v: Any) -> bool:
    if not isinstance(v, dict):
        return False
    kind = v.get("kind")

    def device_ok(d: Any) -> bool:
        return (
            isinstance(d, dict)
            and set(d) == {"name", "host"}
            and _str(d["name"])
            and (d["host"] is None or _str(d["host"]))
        )

    if kind == "device":
        return set(v) == {"kind", "name", "host"} and device_ok(
            {"name": v["name"], "host": v["host"]}
        )
    if kind == "sensor":
        s = v.get("sensor")
        return (
            set(v) == {"kind", "device", "sensor"}
            and device_ok(v["device"])
            and isinstance(s, dict)
            and set(s) == {"name", "type"}
            and _str(s["name"])
            and _str(s["type"], 64)
        )
    if kind == "group":
        p = v.get("path")
        return (
            set(v) == {"kind", "path"}
            and isinstance(p, list)
            and 0 < len(p) <= 64
            and all(_str(x) for x in p)
        )
    if kind == "binding":
        return (
            set(v) == {"kind", "template", "device", "instance_key"}
            and _str(v["template"])
            and device_ok(v["device"])
            and isinstance(v["instance_key"], str)
        )
    return False


def check_file(file: Any, max_bytes: int) -> None:
    """Raises ImportInvalid (loc under body.file)."""
    base: list[Any] = ["body", "file"]
    if not isinstance(file, dict):
        raise ImportInvalid(base, "not a dashboard export")
    try:
        size = len(canonical(file))
    except (TypeError, ValueError):
        raise ImportInvalid(base, "not a dashboard export") from None
    if size > max_bytes:
        raise ImportInvalid(base, f"the file is larger than {max_bytes} bytes")
    if "netmon_dashboard" not in file:
        raise ImportInvalid(base, "not a dashboard export")
    if file["netmon_dashboard"] != FILE_VERSION:
        raise ImportInvalid([*base, "netmon_dashboard"], "unsupported file version")
    if not _str(file.get("name"), 128):
        raise ImportInvalid([*base, "name"], "a name of 1 to 128 characters is required")
    if not isinstance(file.get("definition"), dict):
        raise ImportInvalid([*base, "definition"], "the definition is missing")
    refs = file.get("refs")
    if not isinstance(refs, dict):
        raise ImportInvalid([*base, "refs"], "refs must be an object")
    for key, ref in refs.items():
        if not _REF_KEY.match(key) or not _check_ref(ref):
            raise ImportInvalid([*base, "refs", key], "not a valid reference")


# ---------------------------------------------------------------- import: matching
def _ci(s: str | None) -> str:
    return (s or "").casefold()


def _devices_for(inv: Any, principal: Principal, want: dict[str, Any]) -> list[int]:
    visible = [d for d in inv.devices if principal.sees_device(inv, d)]
    name, host = _ci(want["name"]), _ci(want.get("host"))
    steps = []
    if host:
        steps.append(
            lambda d: _ci(inv.devices[d]["name"]) == name and _ci(inv.devices[d]["host"]) == host
        )
        steps.append(lambda d: _ci(inv.devices[d]["host"]) == host)
    steps.append(lambda d: _ci(inv.devices[d]["name"]) == name)
    for step in steps:
        found = sorted(d for d in visible if step(d))
        if found:
            return found
    return []


def _label(inv: Any, kind: str, oid: int, infra: Infra | None = None) -> str:
    if kind == "binding" and infra is not None:
        did, tid, key = infra.bindings[oid]
        label = f"{inv.devices[did]['name']} / {infra.template_name(tid)}"
        return f"{label} ({key})" if key else label
    if kind == "sensor":
        s = inv.sensors[oid]
        return f"{inv.devices[s['device_id']]['name']} / {s['name']}"
    if kind == "device":
        d = inv.devices[oid]
        return f"{d['name']} ({d['host']})" if d["host"] else d["name"]
    return " / ".join(group_path(inv, oid))


def candidates(
    inv: Any, principal: Principal, want: dict[str, Any], infra: Infra | None = None
) -> list[int]:
    kind = want["kind"]
    if kind == "device":
        return _devices_for(inv, principal, want)
    if kind == "sensor":
        devs = set(_devices_for(inv, principal, want["device"]))
        name, typ = _ci(want["sensor"]["name"]), want["sensor"]["type"]
        return sorted(
            sid
            for sid, s in inv.sensors.items()
            if s["device_id"] in devs and _ci(s["name"]) == name and s["type"] == typ
        )
    if kind == "group":
        path = [_ci(p) for p in want["path"]]
        return sorted(
            g
            for g in inv.groups
            if principal.sees_group(inv, g) and [_ci(p) for p in group_path(inv, g)] == path
        )
    if kind == "binding" and infra is not None:
        devs = set(_devices_for(inv, principal, want["device"]))
        return sorted(
            bid
            for bid, (did, tid, ikey) in infra.bindings.items()
            if did in devs and tid == want["template"] and ikey == want["instance_key"]
        )
    return []


# ---------------------------------------------------------------- import: what uses what
def _find(obj: Any, key: str) -> list[Any]:
    """The values of every one-key dict `{key: value}` inside `obj` (file order)."""
    out: list[Any] = []
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if set(cur) == {key}:
                out.append(cur[key])
            else:
                stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))
    return out


def _items(definition: Any, name: str) -> list[dict[str, Any]]:
    items = definition.get(name) if isinstance(definition, dict) else None
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


def _wid(w: dict[str, Any]) -> str:
    return str(w.get("id", ""))


def uses(definition: Any) -> dict[str, list[str]]:
    """ref -> the widget ids that use it (directly, or through a variable whose default it is),
    then `var:<key>` of the variables holding it."""
    var_default: dict[str, list[str]] = {}
    var_refs: dict[str, list[str]] = {}
    for v in _items(definition, "variables"):
        key = str(v.get("key", ""))
        var_refs[key] = [r for r in _find(v, "ref") if isinstance(r, str)]
        var_default[key] = [r for r in _find(v.get("default"), "ref") if isinstance(r, str)]
    out: dict[str, list[str]] = {}
    for w in _items(definition, "widgets"):
        refs = [r for r in _find(w.get("bind"), "ref") if isinstance(r, str)]
        for var in _find(w.get("bind"), "var"):
            refs += var_default.get(var, []) if isinstance(var, str) else []
        for r in refs:
            if _wid(w) not in out.setdefault(r, []):
                out[r].append(_wid(w))
    for key, refs in var_refs.items():
        for r in refs:
            if f"var:{key}" not in out.setdefault(r, []):
                out[r].append(f"var:{key}")
    return out


def _template_uses(definition: Any, refs: dict[str, Any], used: dict[str, list[str]]) -> dict:
    """template id -> the widget ids using it: a view / template_sensor / selector naming it, a
    widget using a binding variable filtered on it, a widget using a binding ref of it."""
    out: dict[str, list[str]] = {}

    def add(tid: Any, wid: str | None) -> None:
        if isinstance(tid, str) and tid:
            lst = out.setdefault(tid, [])
            if wid is not None and wid not in lst:
                lst.append(wid)

    var_template: dict[str, str] = {}
    for v in _items(definition, "variables"):
        if v.get("type") == "binding":
            t = (
                (v.get("filter") or {}).get("template")
                if isinstance(v.get("filter"), dict)
                else None
            )
            add(t, None)
            if isinstance(t, str):
                var_template[str(v.get("key", ""))] = t
    for w in _items(definition, "widgets"):
        bind = w.get("bind") if isinstance(w.get("bind"), dict) else {}
        for kind in ("view", "template_sensor", "selector"):
            body = bind.get(kind)
            if isinstance(body, dict):
                add(body.get("template"), _wid(w))
        for var in _find(bind, "var"):
            if isinstance(var, str) and var in var_template:
                add(var_template[var], _wid(w))
    for key, want in refs.items():
        if want.get("kind") == "binding":
            add(want["template"], None)
            for wid in used.get(key, []):
                if not wid.startswith("var:"):
                    add(want["template"], wid)
    return out


def preview_templates(
    definition: Any, refs: dict[str, Any], infra: Infra | None
) -> list[dict[str, Any]]:
    infra = infra or Infra()
    out = []
    for tid, wids in sorted(_template_uses(definition, refs, uses(definition)).items()):
        t = infra.templates.get(tid)
        if t is None:
            state = "not_installed"
        else:
            req = t.get("requires") or {}
            # [1.11 F] what the template needs that is a switch: its collector (stage E) and its
            # `requires.feature` (an area since stage D: always available); empty = nothing
            needs = [str(req.get(k) or "") for k in ("feature", "collector")]
            on = all(infra.feature_on(f) for f in needs if f)
            state = "available" if on else "feature_off"
        name = copy.deepcopy(t["name"]) if t is not None else None
        out.append({"template": tid, "name": name, "state": state, "widgets": wids})
    return out


def preview_refs(
    inv: Any,
    principal: Principal,
    refs: dict[str, Any],
    infra: Infra | None = None,
    definition: Any = None,
) -> list[dict[str, Any]]:
    used = uses(definition)
    out = []
    for key in sorted(refs, key=lambda k: int(k[1:])):
        want = refs[key]
        found = candidates(inv, principal, want, infra)
        kind = want["kind"]
        status = "matched" if len(found) == 1 else "ambiguous" if found else "unresolved"
        reason = None
        if kind == "binding" and status == "unresolved":
            reason = "not_bound" if _devices_for(inv, principal, want["device"]) else "no_device"
        out.append(
            {
                "ref": key,
                "wanted": want,
                "status": status,
                "match": {"id": found[0], "label": _label(inv, kind, found[0], infra)}
                if status == "matched"
                else None,
                "candidates": [
                    {"id": c, "label": _label(inv, kind, c, infra)} for c in found[:MAX_CANDIDATES]
                ]
                if status == "ambiguous"
                else [],
                "used_by": used.get(key, []),
                "reason": reason,
            }
        )
    return out


def _count_line(n: int, one: str, many: str) -> str:
    return f"1 {one}" if n == 1 else f"{n} {many}"


def _count_he(n: int, one: str, many: str) -> str:
    """Hebrew count of widgets (masculine noun "רכיב"): "רכיב אחד …", "שני רכיבים …",
    "3 רכיבים …"; `one` / `many` hold the noun and verb in agreement."""
    if n == 1:
        return f"רכיב אחד {one}"
    return f"{'שני' if n == 2 else n} רכיבים {many}"


def warnings_l10n(
    refs: list[dict[str, Any]], templates: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """One count line per problem class (api.md "[infra-F0] Binding references") in en / he;
    `warnings` is the English of these, index by index."""
    unmatched = {
        w
        for r in refs
        if r["wanted"]["kind"] == "binding" and r["status"] == "unresolved"
        for w in r["used_by"]
        if not w.startswith("var:")
    }
    missing = {w for t in templates if t["state"] == "not_installed" for w in t["widgets"]}
    off = {w for t in templates if t["state"] == "feature_off" for w in t["widgets"]}
    out = []
    if unmatched:
        n = len(unmatched)
        out.append(
            {
                "en": _count_line(
                    n,
                    "widget uses bindings that could not be matched",
                    "widgets use bindings that could not be matched",
                ),
                "he": _count_he(
                    n,
                    "משתמש בשיוכי תבנית שלא נמצאה להם התאמה",
                    "משתמשים בשיוכי תבנית שלא נמצאה להם התאמה",
                ),
            }
        )
    if missing:
        n = len(missing)
        out.append(
            {
                "en": _count_line(
                    n,
                    "widget uses templates not installed here",
                    "widgets use templates not installed here",
                ),
                "he": _count_he(
                    n,
                    "משתמש בתבניות שאינן מותקנות כאן",
                    "משתמשים בתבניות שאינן מותקנות כאן",
                ),
            }
        )
    if off:
        n = len(off)
        out.append(
            {
                "en": _count_line(
                    n,
                    "widget needs a feature that is OFF (Settings › Features)",
                    "widgets need a feature that is OFF (Settings › Features)",
                ),
                "he": _count_he(
                    n,
                    "דורש תכונה כבויה (הגדרות › תכונות)",
                    "דורשים תכונה כבויה (הגדרות › תכונות)",
                ),
            }
        )
    return out


def warnings(refs: list[dict[str, Any]], templates: list[dict[str, Any]]) -> list[str]:
    """One count line per problem class (api.md "[infra-F0] Binding references")."""
    return [w["en"] for w in warnings_l10n(refs, templates)]


def valid_target(
    inv: Any,
    principal: Principal,
    kind: str,
    oid: int,
    want: Mapping[str, Any] | None = None,
    infra: Infra | None = None,
) -> bool:
    if kind == "binding":
        b = infra.bindings.get(oid) if infra is not None else None
        return (
            b is not None
            and want is not None
            and b[1] == want.get("template")
            and principal.sees_device(inv, b[0])
        )
    if kind == "sensor":
        return principal.sees_sensor(inv, oid)
    if kind == "device":
        return principal.sees_device(inv, oid)
    if kind == "group":
        return principal.sees_group(inv, oid)
    return False


def apply_ids(definition: Any, ids: dict[str, int]) -> Any:
    """`substitute`, then an unresolved (0) binding-variable default becomes null (the viewer
    picks one: `misconfigured / variable_unset`)."""
    doc = substitute(definition, ids)
    for v in _items(doc, "variables"):
        if v.get("type") == "binding" and type(v.get("default")) is int and v["default"] == 0:
            v["default"] = None
    return doc


async def infra_for(session: Any, rt: Any, lang: str, need_bindings: bool) -> Infra:
    """The [infra-F0] context of an export / import: the bindings (F0-06's `InfraIndex`, read
    only when the definition / file has binding ids or refs), the installed templates, the
    features."""
    from netmon.infra.views.widgets import load_index
    from netmon.templates import registry

    bindings = (await load_index(session)).bindings if need_bindings else {}
    features = getattr(rt, "features", None)
    return Infra(
        bindings=bindings,
        templates=registry.current().service_by_id,
        # [1.11 F] an empty name needs nothing (Features.enabled); no runtime = nothing is ON
        feature_on=lambda f: features is not None and bool(features.enabled(f)),
        lang=lang if lang in ("en", "he") else "en",
    )


def substitute(doc: Any, ids: dict[str, int]) -> Any:
    """Replaces every `{"ref": "rN"}` by its id (0 = unresolved); an unknown ref -> 0."""
    if isinstance(doc, dict):
        if set(doc) == {"ref"} and isinstance(doc["ref"], str):
            return ids.get(doc["ref"], 0)
        return {k: substitute(v, ids) for k, v in doc.items()}
    if isinstance(doc, list):
        return [substitute(v, ids) for v in doc]
    return doc
