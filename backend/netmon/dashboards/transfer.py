"""[dash-D1] Dashboard export / import (api.md § [dash-D1] Import / export).

Export: every id of the definition (sensor ids of `sensor` / `series` bindings, the ids of
scopes, variable defaults and variable filters) is replaced by `{"ref": "rN"}` and `refs` maps
each `rN` to a **natural reference** (device name + host, sensor name + type, group path) —
never an id, a value, a secret or a user name. Ids that do not resolve (0 = already
unresolved, or a deleted object) stay `0`.

Import: the file is checked (shape, version, size), every ref is matched against what the
caller can see (device by (name, host) -> by host -> by name; sensor by (name, type) on the
matched device; group by full path; binding: not before [infra-F0]), and the preview carries a
SHA-256 digest of the canonical file. Apply re-checks the digest, takes the user's `mapping`
(ref -> id or null) over the proposed matches, stores unresolved refs as `0` and validates the
result with the definition validator.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from typing import Any

from netmon.dashboards.data.principal import Principal

FILE_VERSION = 1
MAX_CANDIDATES = 10
_REF_KEY = re.compile(r"^r[1-9][0-9]{0,5}$")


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


def natural(inv: Any, kind: str, oid: int) -> dict[str, Any] | None:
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
    return None  # binding ([infra-F0])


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
def export(inv: Any, name: str, definition: dict[str, Any], version: str, now: str) -> Any:
    doc = copy.deepcopy(definition)
    refs: dict[str, dict[str, Any]] = {}
    by_obj: dict[tuple[str, int], str] = {}
    for container, key, kind in id_slots(doc):
        oid = container.get(key)
        if not isinstance(oid, int) or isinstance(oid, bool) or oid <= 0:
            continue
        ref = by_obj.get((kind, oid))
        if ref is None:
            nat = natural(inv, kind, oid)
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


def _label(inv: Any, kind: str, oid: int) -> str:
    if kind == "sensor":
        s = inv.sensors[oid]
        return f"{inv.devices[s['device_id']]['name']} / {s['name']}"
    if kind == "device":
        d = inv.devices[oid]
        return f"{d['name']} ({d['host']})" if d["host"] else d["name"]
    return " / ".join(group_path(inv, oid))


def candidates(inv: Any, principal: Principal, want: dict[str, Any]) -> list[int]:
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
    return []  # binding: [infra-F0]


def preview_refs(inv: Any, principal: Principal, refs: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for key in sorted(refs, key=lambda k: int(k[1:])):
        want = refs[key]
        found = candidates(inv, principal, want)
        kind = want["kind"]
        status = "matched" if len(found) == 1 else "ambiguous" if found else "unresolved"
        out.append(
            {
                "ref": key,
                "wanted": want,
                "status": status,
                "match": {"id": found[0], "label": _label(inv, kind, found[0])}
                if status == "matched"
                else None,
                "candidates": [
                    {"id": c, "label": _label(inv, kind, c)} for c in found[:MAX_CANDIDATES]
                ]
                if status == "ambiguous"
                else [],
            }
        )
    return out


def warnings(refs: dict[str, Any], definition: dict[str, Any]) -> list[str]:
    out = []
    n = sum(1 for r in refs.values() if r["kind"] == "binding")
    infra = sum(
        1
        for w in definition.get("widgets", []) or []
        if isinstance(w, dict)
        and isinstance(w.get("bind"), dict)
        and ({"view", "template_sensor"} & set(w["bind"]))
    )
    if infra or n:
        out.append(
            f"{infra} widgets use infrastructure bindings that are not available"
            if infra
            else f"{n} references to infrastructure bindings cannot be matched"
        )
    return out


def valid_target(inv: Any, principal: Principal, kind: str, oid: int) -> bool:
    if kind == "sensor":
        return principal.sees_sensor(inv, oid)
    if kind == "device":
        return principal.sees_device(inv, oid)
    if kind == "group":
        return principal.sees_group(inv, oid)
    return False


def substitute(doc: Any, ids: dict[str, int]) -> Any:
    """Replaces every `{"ref": "rN"}` by its id (0 = unresolved); an unknown ref -> 0."""
    if isinstance(doc, dict):
        if set(doc) == {"ref"} and isinstance(doc["ref"], str):
            return ids.get(doc["ref"], 0)
        return {k: substitute(v, ids) for k, v in doc.items()}
    if isinstance(doc, list):
        return [substitute(v, ids) for v in doc]
    return doc
