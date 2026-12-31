"""[1.11 stage E] The DMTF Redfish resources the collector reads (docs/design-1.11.md §13.1),
walked from the service root by the standard links only (no vendor path, no OEM section):

| resource | path |
|---|---|
| `systems` | ServiceRoot.Systems → members (ComputerSystem) |
| `managers` | ServiceRoot.Managers → members (Manager) |
| `temperatures` | Chassis → `Thermal.Temperatures[]`; else `Sensors` (ReadingType Temperature) |
| `fans` | Chassis → `Thermal.Fans[]`; else `ThermalSubsystem.Fans` members |
| `power_supplies` | Chassis → `Power.PowerSupplies[]`; else `PowerSubsystem.PowerSupplies` |
| `power_control` | Chassis → `Power.PowerControl[]`; else `EnvironmentMetrics.PowerWatts` |

`Thermal` / `Power` (deprecated in 2020.4, on most BMCs) come first; the newer resources are the
generic fallbacks. Collections follow at most `infra_redfish_max_members` members (the rest is
counted in `skipped`). Rows: plain cells; `health` / `state` are the DMTF `Status` values."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

Row = dict[str, Any]
Get = Callable[[str], Awaitable[dict[str, Any]]]
RESOURCES = ("systems", "managers", "temperatures", "fans", "power_supplies", "power_control")


def _link(doc: dict[str, Any], *keys: str) -> str | None:
    cur: Any = doc
    for k in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    if isinstance(cur, dict):
        cur = cur.get("@odata.id")
    return cur if isinstance(cur, str) else None


def _status(doc: Any) -> tuple[Any, Any, Any]:
    st = doc.get("Status") if isinstance(doc, dict) else None
    st = st if isinstance(st, dict) else {}
    return st.get("Health"), st.get("State"), st.get("HealthRollup")


def _num(v: Any) -> Any:
    return v if isinstance(v, int | float) and not isinstance(v, bool) else None


class Walk:
    def __init__(self, get: Get, max_members: int) -> None:
        self.get = get
        self.max = max(1, int(max_members))
        self.skipped = 0
        self._root: dict[str, Any] | None = None

    async def root(self) -> dict[str, Any]:
        if self._root is None:
            self._root = await self.get("/redfish/v1")
        return self._root

    async def members(self, path: str | None) -> list[dict[str, Any]]:
        if not path:
            return []
        coll = await self.get(path)
        links = [m.get("@odata.id") for m in coll.get("Members") or [] if isinstance(m, dict)]
        links = [x for x in links if isinstance(x, str)]
        self.skipped += max(0, len(links) - self.max)
        out = []
        for link in links[: self.max]:
            out.append(await self.get(link))
        return out

    async def top(self, name: str) -> list[dict[str, Any]]:
        root = await self.root()
        return await self.members(_link(root, name) or f"/redfish/v1/{name}")

    async def sub(self, doc: dict[str, Any], name: str) -> dict[str, Any] | None:
        link = _link(doc, name)
        if not link:
            return None
        from netmon.infra.redfish.client import RedfishError

        try:
            return await self.get(link)
        except RedfishError as exc:
            if exc.status == "not_present":
                return None
            raise


def _key(chassis: dict[str, Any], item: dict[str, Any], i: int) -> str:
    cid = str(chassis.get("Id") or chassis.get("@odata.id") or "")
    iid = item.get("MemberId") or item.get("Id") or item.get("Name") or str(i)
    return f"{cid}/{iid}"


async def systems(w: Walk) -> list[Row]:
    out: list[Row] = []
    for s in await w.top("Systems"):
        health, state, rollup = _status(s)
        proc = s.get("ProcessorSummary") if isinstance(s.get("ProcessorSummary"), dict) else {}
        mem = s.get("MemorySummary") if isinstance(s.get("MemorySummary"), dict) else {}
        out.append(
            {
                "key": str(s.get("Id") or s.get("@odata.id") or ""),
                "name": s.get("Name"),
                "power_state": s.get("PowerState"),
                "health": health,
                "health_rollup": rollup or health,
                "state": state,
                "manufacturer": s.get("Manufacturer"),
                "model": s.get("Model"),
                "serial": s.get("SerialNumber"),
                "bios": s.get("BiosVersion"),
                "cpus": _num(proc.get("Count")),
                "cpu_health": _status(proc)[2] or _status(proc)[0],
                "memory_gib": _num(mem.get("TotalSystemMemoryGiB")),
                "memory_health": _status(mem)[2] or _status(mem)[0],
            }
        )
    return out


async def managers(w: Walk) -> list[Row]:
    out: list[Row] = []
    for m in await w.top("Managers"):
        health, state, _r = _status(m)
        out.append(
            {
                "key": str(m.get("Id") or m.get("@odata.id") or ""),
                "name": m.get("Name"),
                "health": health,
                "state": state,
                "firmware": m.get("FirmwareVersion"),
                "model": m.get("Model"),
                "manager_type": m.get("ManagerType"),
            }
        )
    return out


async def _chassis(w: Walk) -> list[dict[str, Any]]:
    return await w.top("Chassis")


async def temperatures(w: Walk) -> list[Row]:
    out: list[Row] = []
    for c in await _chassis(w):
        thermal = await w.sub(c, "Thermal")
        if thermal is not None:
            for i, t in enumerate(thermal.get("Temperatures") or []):
                if not isinstance(t, dict):
                    continue
                health, state, _r = _status(t)
                out.append(
                    {
                        "key": _key(c, t, i),
                        "name": t.get("Name"),
                        "reading": _num(t.get("ReadingCelsius")),
                        "upper_warning": _num(t.get("UpperThresholdNonCritical")),
                        "upper_critical": _num(t.get("UpperThresholdCritical")),
                        "health": health,
                        "state": state,
                        "chassis": c.get("Id"),
                    }
                )
            continue
        sensors = _link(c, "Sensors")  # the newer generic sensor collection
        for s in await w.members(sensors):
            if s.get("ReadingType") != "Temperature":
                continue
            health, state, _r = _status(s)
            th = s.get("Thresholds") if isinstance(s.get("Thresholds"), dict) else {}

            def bound(name: str, th: dict[str, Any] = th) -> Any:
                b = th.get(name)
                return _num(b.get("Reading")) if isinstance(b, dict) else None

            out.append(
                {
                    "key": _key(c, s, len(out)),
                    "name": s.get("Name"),
                    "reading": _num(s.get("Reading")),
                    "upper_warning": bound("UpperCaution"),
                    "upper_critical": bound("UpperCritical"),
                    "health": health,
                    "state": state,
                    "chassis": c.get("Id"),
                }
            )
    return out


async def fans(w: Walk) -> list[Row]:
    out: list[Row] = []
    for c in await _chassis(w):
        thermal = await w.sub(c, "Thermal")
        if thermal is not None:
            for i, f in enumerate(thermal.get("Fans") or []):
                if not isinstance(f, dict):
                    continue
                health, state, _r = _status(f)
                out.append(
                    {
                        "key": _key(c, f, i),
                        "name": f.get("Name") or f.get("FanName"),
                        "reading": _num(f.get("Reading")),
                        "units": f.get("ReadingUnits"),
                        "health": health,
                        "state": state,
                        "chassis": c.get("Id"),
                    }
                )
            continue
        sub = await w.sub(c, "ThermalSubsystem")
        for f in await w.members(_link(sub, "Fans") if sub else None):
            health, state, _r = _status(f)
            speed = f.get("SpeedPercent") if isinstance(f.get("SpeedPercent"), dict) else {}
            out.append(
                {
                    "key": _key(c, f, len(out)),
                    "name": f.get("Name"),
                    "reading": _num(speed.get("Reading")),
                    "units": "Percent",
                    "health": health,
                    "state": state,
                    "chassis": c.get("Id"),
                }
            )
    return out


async def power_supplies(w: Walk) -> list[Row]:
    out: list[Row] = []
    for c in await _chassis(w):
        power = await w.sub(c, "Power")
        if power is not None:
            items = [p for p in power.get("PowerSupplies") or [] if isinstance(p, dict)]
        else:
            sub = await w.sub(c, "PowerSubsystem")
            items = await w.members(_link(sub, "PowerSupplies") if sub else None)
        for i, p in enumerate(items):
            health, state, _r = _status(p)
            out.append(
                {
                    "key": _key(c, p, i),
                    "name": p.get("Name"),
                    "health": health,
                    "state": state,
                    "capacity_w": _num(p.get("PowerCapacityWatts")),
                    "output_w": _num(p.get("LastPowerOutputWatts")),
                    "model": p.get("Model"),
                    "chassis": c.get("Id"),
                }
            )
    return out


async def power_control(w: Walk) -> list[Row]:
    out: list[Row] = []
    for c in await _chassis(w):
        power = await w.sub(c, "Power")
        if power is not None:
            for i, p in enumerate(power.get("PowerControl") or []):
                if not isinstance(p, dict):
                    continue
                out.append(
                    {
                        "key": _key(c, p, i),
                        "name": p.get("Name"),
                        "consumed_w": _num(p.get("PowerConsumedWatts")),
                        "capacity_w": _num(p.get("PowerCapacityWatts")),
                        "chassis": c.get("Id"),
                    }
                )
            continue
        env = await w.sub(c, "EnvironmentMetrics")
        watts = env.get("PowerWatts") if isinstance(env, dict) else None
        if isinstance(watts, dict):
            out.append(
                {
                    "key": f"{c.get('Id')}/power",
                    "name": c.get("Name"),
                    "consumed_w": _num(watts.get("Reading")),
                    "capacity_w": None,
                    "chassis": c.get("Id"),
                }
            )
    return out


READERS: dict[str, Callable[[Walk], Awaitable[list[Row]]]] = {
    "systems": systems,
    "managers": managers,
    "temperatures": temperatures,
    "fans": fans,
    "power_supplies": power_supplies,
    "power_control": power_control,
}
ROW_FIELDS: dict[str, tuple[str, ...]] = {
    "systems": (
        "key", "name", "power_state", "health", "health_rollup", "state", "manufacturer", "model",
        "serial", "bios", "cpus", "cpu_health", "memory_gib", "memory_health",
    ),
    "managers": ("key", "name", "health", "state", "firmware", "model", "manager_type"),
    "temperatures": (
        "key", "name", "reading", "upper_warning", "upper_critical", "health", "state", "chassis",
    ),
    "fans": ("key", "name", "reading", "units", "health", "state", "chassis"),
    "power_supplies": (
        "key", "name", "health", "state", "capacity_w", "output_w", "model", "chassis",
    ),
    "power_control": ("key", "name", "consumed_w", "capacity_w", "chassis"),
}  # fmt: skip
assert set(READERS) == set(RESOURCES) == set(ROW_FIELDS)
