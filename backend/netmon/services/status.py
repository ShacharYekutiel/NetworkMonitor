"""Status rollup (computed on read, see data-model.md "Status rollup")."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from netmon.poller.types import SEVERITY, worst
from netmon.services.alert_grouping import override_of as grouping_override_of
from netmon.services.noise_override import override_of

STATUSES = ("up", "warning", "down", "paused", "unknown", "unreachable")


def empty_counts() -> dict[str, int]:
    return {
        "up": 0,
        "warning": 0,
        "down": 0,
        "paused": 0,
        "unknown": 0,
        "unreachable": 0,
        "total": 0,
    }


def add_counts(a: dict[str, int], b: dict[str, int]) -> None:
    for k in a:
        a[k] += b[k]


IMPACTS = ("critical", "warning", "none")


def impact_status(status: str, impact: str | None) -> str:
    """[1.3] What one sensor contributes to its device's status (data-model "Status rollup"):
    `critical` = its status; `warning` = at most warning (down / unreachable -> warning);
    `none` = no problem status at all (down / warning / unreachable -> up). `paused` and
    `unknown` are passed through unchanged for every impact, so the paused / unknown rules of
    the device do not depend on the impact."""
    if impact == "warning" and status in ("down", "unreachable"):
        return "warning"
    if impact == "none" and status in ("down", "warning", "unreachable"):
        return "up"
    return status


def device_status(
    enabled: bool, sensor_statuses: list[str], impacts: list[str] | None = None
) -> str:
    if not enabled:
        return "paused"
    if not sensor_statuses:
        return "unknown"
    if impacts is not None:
        sensor_statuses = [
            impact_status(s, i) for s, i in zip(sensor_statuses, impacts, strict=True)
        ]
    active = [s for s in sensor_statuses if s != "paused"]
    if not active:
        return "paused"
    return worst(active)


def group_status(member_statuses: list[str]) -> str:
    """member_statuses: statuses of direct devices and non-empty child groups."""
    if not member_statuses:
        return "unknown"
    active = [s for s in member_statuses if s != "paused"]
    if not active:
        return "paused"
    return worst(active)


@dataclass
class Inventory:
    groups: dict[int, dict[str, Any]] = field(default_factory=dict)
    devices: dict[int, dict[str, Any]] = field(default_factory=dict)
    sensors: dict[int, dict[str, Any]] = field(default_factory=dict)
    children: dict[int | None, list[int]] = field(default_factory=dict)
    group_devices: dict[int, list[int]] = field(default_factory=dict)
    device_sensors: dict[int, list[int]] = field(default_factory=dict)
    device_status: dict[int, str] = field(default_factory=dict)
    device_counts: dict[int, dict[str, int]] = field(default_factory=dict)
    group_status: dict[int, str] = field(default_factory=dict)
    group_counts: dict[int, dict[str, int]] = field(default_factory=dict)
    group_has_members: dict[int, bool] = field(default_factory=dict)
    detected_class: dict[int, str | None] = field(default_factory=dict)  # [2b-2]
    # [profiles] (kind, "group" | "device", node id) -> profile id; profile id -> Profile
    assignments: dict[tuple[str, str, int], int] = field(default_factory=dict)
    profiles: dict[int, Any] = field(default_factory=dict)
    # [infra-S1] VM device -> host device of its `runs_on` relation (empty while the feature
    # `infra_virtualization` is OFF: `dependency_mode = 'infra'` then resolves as none), and
    # host device -> its binding availability sensor (the dependency sensor after `ping`)
    runs_on: dict[int, int] = field(default_factory=dict)
    availability: dict[int, int] = field(default_factory=dict)

    def ancestors(self, group_id: int) -> list[int]:
        """[group_id, parent, grandparent, ...]"""
        out: list[int] = []
        cur: int | None = group_id
        seen: set[int] = set()
        while cur is not None and cur in self.groups and cur not in seen:
            out.append(cur)
            seen.add(cur)
            cur = self.groups[cur]["parent_id"]
        return out

    def descendants(self, group_id: int) -> list[int]:
        out = [group_id]
        i = 0
        while i < len(out):
            out.extend(self.children.get(out[i], []))
            i += 1
        return out

    def chain(
        self, kind: str, device_id: int | None = None, group_id: int | None = None
    ) -> list[Any]:
        """[profiles] The resolution chain (conn_profiles.ChainNode) of a device, or of a group
        (starting at the group), from the preloaded rows."""
        from netmon.services.conn_profiles import KINDS, ChainNode

        col = KINDS[kind].column
        nodes: list[Any] = []
        gid = group_id
        if device_id is not None:
            d = self.devices[device_id]
            nodes.append(
                ChainNode(
                    "device",
                    device_id,
                    d.get(col),
                    self.assignments.get((kind, "device", device_id)),
                    d.get("name"),
                )
            )
            gid = d["group_id"]
        if gid is not None:
            for g in self.ancestors(gid):
                nodes.append(
                    ChainNode(
                        "group",
                        g,
                        self.groups[g].get(col),
                        self.assignments.get((kind, "group", g)),
                        self.groups[g].get("name"),
                    )
                )
        return nodes

    def resolution(
        self, kind: str, device_id: int | None = None, group_id: int | None = None
    ) -> Any:
        """[profiles] conn_profiles.resolve over the preloaded inventory."""
        from netmon.services.conn_profiles import resolve

        return resolve(kind, self.chain(kind, device_id, group_id), self.profiles)

    def origin(self, kind: str, device_id: int | None = None, group_id: int | None = None) -> Any:
        """[profiles] api.md `CredentialOrigin` (effective_snmp / effective_ssh)."""
        from netmon.services.conn_profiles import origin

        return origin(kind, self.chain(kind, device_id, group_id), self.profiles)

    def effective_snmp(self, device_id: int) -> tuple[str, int | None]:
        """ "device" | "group" | "default" and the group that decides (manual or profile)."""
        res = self.resolution("snmp", device_id=device_id)
        return res.source, res.group_id

    def effective_ssh(self, device_id: int) -> tuple[str, int | None]:
        """[3] "device" | "group" | "none" and the group that decides (manual or profile)."""
        res = self.resolution("ssh", device_id=device_id)
        return res.source, res.group_id

    def compute(self) -> None:
        for gid in self.groups:
            self.children.setdefault(gid, [])
            self.group_devices.setdefault(gid, [])
        for gid, g in self.groups.items():
            self.children.setdefault(g["parent_id"], []).append(gid)
        for did, d in self.devices.items():
            self.group_devices.setdefault(d["group_id"], []).append(did)
            self.device_sensors.setdefault(did, [])
        for sid, s in self.sensors.items():
            self.device_sensors.setdefault(s["device_id"], []).append(sid)
        for did, d in self.devices.items():
            statuses = [self.sensors[s]["status"] for s in self.device_sensors[did]]
            impacts = [
                self.sensors[s].get("impact") or "critical" for s in self.device_sensors[did]
            ]
            c = empty_counts()  # [1.3] counts stay raw sensor statuses (impact ignored)
            for st in statuses:
                c[st] += 1
                c["total"] += 1
            self.device_counts[did] = c
            self.device_status[did] = device_status(d["enabled"], statuses, impacts)

        def visit(gid: int, stack: set[int]) -> None:
            if gid in self.group_status:
                return
            stack.add(gid)
            counts = empty_counts()
            members: list[str] = []
            has_members = False
            for did in self.group_devices.get(gid, []):
                add_counts(counts, self.device_counts[did])
                members.append(self.device_status[did])
                has_members = True
            for cid in self.children.get(gid, []):
                if cid in stack:
                    continue
                visit(cid, stack)
                add_counts(counts, self.group_counts[cid])
                if self.group_has_members[cid]:
                    members.append(self.group_status[cid])
                    has_members = True
            self.group_counts[gid] = counts
            self.group_status[gid] = group_status(members)
            self.group_has_members[gid] = has_members
            stack.discard(gid)

        for gid in self.groups:
            visit(gid, set())

    def snapshot(self) -> dict[tuple[str, int], tuple[str, tuple[int, ...]]]:
        snap: dict[tuple[str, int], tuple[str, tuple[int, ...]]] = {}
        for did in self.devices:
            snap[("device", did)] = (
                self.device_status[did],
                tuple(self.device_counts[did].values()),
            )
        for gid in self.groups:
            snap[("group", gid)] = (self.group_status[gid], tuple(self.group_counts[gid].values()))
        return snap


async def load_inventory(session: AsyncSession) -> Inventory:
    inv = Inventory()
    for row in await session.execute(
        text(
            "SELECT id, parent_id, name, snmp_credentials, sort_order, dependency_mode, "
            "dependency_device_id, dependency_sensor_id, ssh_credentials, noise_debounce, "
            "noise_flap, noise_debounce_polls, noise_debounce_min_s, alert_grouping, "
            "alert_grouping_min_sensors, alert_grouping_window_s, alert_grouping_join_max_age_h "
            "FROM groups"
        )
    ):
        inv.groups[row.id] = {
            "parent_id": row.parent_id,
            "name": row.name,
            "snmp_credentials": row.snmp_credentials,
            "sort_order": row.sort_order,
            "dependency_mode": row.dependency_mode,
            "dependency_device_id": row.dependency_device_id,
            "dependency_sensor_id": row.dependency_sensor_id,
            "ssh_credentials": row.ssh_credentials,  # [3]
            "noise": override_of(row._mapping),  # [if-noise] event noise overrides
            "grouping": grouping_override_of(row._mapping),  # [grouping]
        }
    for row in await session.execute(
        text(
            "SELECT id, group_id, name, host, enabled, snmp_credentials, dependency_mode, "
            "dependency_device_id, dependency_sensor_id, source_addresses, ssh_credentials, "
            "noise_debounce, noise_flap, noise_debounce_polls, noise_debounce_min_s, "
            "alert_grouping, alert_grouping_min_sensors, alert_grouping_window_s, "
            "alert_grouping_join_max_age_h FROM devices"
        )
    ):
        inv.devices[row.id] = {
            "group_id": row.group_id,
            "name": row.name,
            "host": row.host,
            "enabled": row.enabled,
            "snmp_credentials": row.snmp_credentials,
            "dependency_mode": row.dependency_mode,
            "dependency_device_id": row.dependency_device_id,
            "dependency_sensor_id": row.dependency_sensor_id,
            "source_addresses": [str(a) for a in row.source_addresses or []],  # [2b-3]
            "ssh_credentials": row.ssh_credentials,  # [3]
            "noise": override_of(row._mapping),  # [if-noise]
            "grouping": grouping_override_of(row._mapping),  # [grouping]
        }
    for row in await session.execute(
        text(
            "SELECT id, device_id, name, type, enabled, sort_order, status, impact, "
            "ack_at IS NOT NULL AS acked, severity FROM sensors"
        )
    ):
        inv.sensors[row.id] = {
            "device_id": row.device_id,
            "status": row.status,
            "name": row.name,
            "type": row.type,
            "enabled": row.enabled,
            "sort_order": row.sort_order,
            "acknowledged": row.acked,
            "impact": row.impact,  # [1.3]
            "severity": row.severity,  # [severity] current problem severity
        }
    for row in await session.execute(  # [2b-2]
        text("SELECT device_id, detected_class FROM port_inventory_status")
    ):
        inv.detected_class[row.device_id] = row.detected_class
    from netmon.services import conn_profiles  # [profiles] one query each

    inv.assignments = await conn_profiles.load_assignments(session)
    inv.profiles = await conn_profiles.load_profiles(session)
    await load_runs_on(session, inv)  # [infra-S1] one query
    inv.compute()
    return inv


# [infra-S1] the feature as stored (the API toggle writes the row before it applies it); used
# where the inventory is loaded without the runtime
INFRA_VIRT_ON_SQL = (
    "EXISTS (SELECT 1 FROM settings WHERE key = 'feature_infra_virtualization_enabled' "
    "AND value = 'true'::jsonb)"
)
# a host device's binding availability sensor (schema-2 `sensors[].availability: true`): the
# enabled binding sensor whose snapshot definition is marked, lowest (sort_order, id) first
AVAILABILITY_SQL = """
    SELECT DISTINCT ON (s.device_id) s.device_id, s.id
    FROM sensors s
    JOIN template_bindings b ON b.id::text = s.config->>'binding_id'
    WHERE s.device_id = ANY({hosts}) AND s.enabled AND s.config ? 'sensor'
      AND jsonb_typeof(b.resolved->'sensors') = 'array'
      AND EXISTS (
          SELECT 1 FROM jsonb_array_elements(b.resolved->'sensors') e
          WHERE e->>'id' = s.config->>'sensor' AND e->>'availability' = 'true'
      )
    ORDER BY s.device_id, s.sort_order, s.id
"""


async def load_runs_on(session: AsyncSession, inv: Inventory) -> None:
    """[infra-S1] `Inventory.runs_on` / `availability` in one statement (nothing while the
    feature is OFF or before migration `0035`)."""
    rows = await session.execute(
        text(
            "WITH ro AS (SELECT from_device_id, to_device_id FROM infra_relations "
            f"WHERE kind = 'runs_on' AND to_device_id IS NOT NULL AND {INFRA_VIRT_ON_SQL}), "
            "av AS ("
            + AVAILABILITY_SQL.format(hosts="ARRAY(SELECT DISTINCT to_device_id FROM ro)")
            + ") SELECT ro.from_device_id, ro.to_device_id, av.id AS avail FROM ro "
            "LEFT JOIN av ON av.device_id = ro.to_device_id"
        )
    )
    for r in rows:
        inv.runs_on[int(r.from_device_id)] = int(r.to_device_id)
        if r.avail is not None:
            inv.availability[int(r.to_device_id)] = int(r.avail)


def severity_key(status: str) -> int:
    return SEVERITY.get(status, 0)
