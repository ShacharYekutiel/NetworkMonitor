"""[infra-S1] The `alarms` mode (data-model § vCenter alarms rollup): one row per triggered alarm
state, read from the mirror (`triggeredAlarmState` of every entity is part of the filter), with
alarm definitions (`info.name`, `info.systemName`) cached per alarm moref — one remote call
reads the definitions not yet cached. An alarm propagates to the parents of its entity, so the
same state appears on several entities; rows are de-duplicated by `<alarm>/<entity>`.

`excluded` = the alarm's system name or its exact name is in the query's `exclude` list (the
binding param `alarm_exclude`)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from netmon.infra.collector.interface import Row, clip_cell
from netmon.infra.vsphere import attrs

TRIGGERED = ("red", "yellow")


def _ref(v: Any) -> str | None:
    moid = getattr(v, "_moId", None)
    return moid if isinstance(moid, str) else (v if isinstance(v, str) else None)


def _get(o: Any, name: str) -> Any:
    return o.get(name) if isinstance(o, Mapping) else getattr(o, name, None)


def states(objects: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """`key → {alarm, entity, status, time, acknowledged}` of every triggered alarm state in the
    mirror (`objects`: ref → MObj)."""
    out: dict[str, dict[str, Any]] = {}
    for o in objects.values():
        for st in o.props.get("triggeredAlarmState") or []:
            alarm, entity = _ref(_get(st, "alarm")), _ref(_get(st, "entity"))
            status = str(_get(st, "overallStatus") or "")
            if not alarm or not entity or status not in TRIGGERED:
                continue
            key = f"{alarm}/{entity}"
            if key in out:
                continue
            t = _get(st, "time")
            out[key] = {
                "alarm": alarm,
                "entity": entity,
                "status": status,
                "time": attrs.flatten(t) if isinstance(t, datetime) else None,
                "acknowledged": bool(_get(st, "acknowledged")),
            }
    return out


NAMES_SHOWN = 3  # names in a "why" text, then "+N more"


def names_on(
    found: Mapping[str, Mapping[str, Any]],
    definitions: Mapping[str, Mapping[str, Any]],
    entity: str,
) -> str | None:
    """The alarms triggered on `entity` itself, red first then by name: "Host storage
    connectivity, Host CPU usage" (None: none). A definition not read: its system name, else
    the alarm's moref."""
    named: dict[str, tuple[int, str]] = {}
    for s in found.values():
        if s["entity"] != entity:
            continue
        d = definitions.get(s["alarm"]) or {}
        name = str(d.get("name") or d.get("system_name") or s["alarm"])
        rank = 0 if s["status"] == "red" else 1
        named[name] = min(named.get(name, (rank, name)), (rank, name))
    if not named:
        return None
    ordered = [n for _r, n in sorted(named.values())]
    more = len(ordered) - NAMES_SHOWN
    return ", ".join(ordered[:NAMES_SHOWN]) + (f", +{more} more" if more > 0 else "")


def missing(found: Mapping[str, Mapping[str, Any]], cache: Mapping[str, Any]) -> list[str]:
    return sorted({s["alarm"] for s in found.values()} - set(cache))


def fetch_definitions(content: Any, pv: Any, refs: Iterable[str]) -> dict[str, dict[str, Any]]:
    """`info.name` / `info.systemName` of alarms, one `RetrieveContents` call (pool thread)."""
    refs = list(refs)
    if not refs:
        return {}
    vim, ps = pv.vim, pv.vmodl.query.PropertyCollector
    stub = content.rootFolder._stub  # noqa: SLF001 - pyVmomi's stub of this session
    spec = ps.FilterSpec(
        objectSet=[ps.ObjectSpec(obj=vim.alarm.Alarm(r, stub), skip=False) for r in refs],
        propSet=[ps.PropertySpec(type=vim.alarm.Alarm, pathSet=["info.name", "info.systemName"])],
    )
    out: dict[str, dict[str, Any]] = {r: {"name": None, "system_name": None} for r in refs}
    for oc in content.propertyCollector.RetrieveContents([spec]) or []:
        d = out.setdefault(oc.obj._moId, {"name": None, "system_name": None})  # noqa: SLF001
        for p in oc.propSet or []:
            d["name" if p.name == "info.name" else "system_name"] = p.val
    return out


def rows(
    found: Mapping[str, Mapping[str, Any]],
    definitions: Mapping[str, Mapping[str, Any]],
    exclude: Iterable[str],
    objects: Mapping[str, Any],
    max_chars: int,
    only: str | None = None,
) -> list[Row]:
    ex = set(exclude)
    out: list[Row] = []
    for key in sorted(found):
        s = found[key]
        if only is not None and s["entity"] != only:
            continue
        d = definitions.get(s["alarm"]) or {}
        ent = objects.get(s["entity"])
        name, sysname = d.get("name"), d.get("system_name")
        out.append(
            {
                "key": key,
                "system_name": clip_cell(sysname, max_chars),
                "name": clip_cell(name, max_chars),
                "status": s["status"],
                "entity_type": attrs.OBJECT_TYPES.get(ent.wsdl) if ent is not None else None,
                "entity_name": clip_cell(ent.props.get("name"), max_chars) if ent else None,
                "time": s["time"],
                "acknowledged": s["acknowledged"],
                "excluded": bool((sysname and sysname in ex) or (name and name in ex)),
            }
        )
    return out
