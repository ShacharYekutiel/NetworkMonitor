"""[1.11 stage B] "Add sensor" by device kind, with candidates discovered from the device
(api.md § [1.11 stage B] Add sensor by kind).

- `catalog`: the sensor types that fit the device's kind (network types, created with
  `POST /api/sensors`), each with the discovery it offers, and the instance sets of the device's
  service-template links (a service, a volume, a NIC… is added to its one binding: the instance
  is monitored, no new binding).
- `candidates`: what one discovery finds, read-only toward the device, with the existing
  read-only readers only: the SNMP interface table (`snmp_enum.enumerate_interfaces`), the SNMP
  storage table (`enumerate_storage`), and the instances an instance set's sync already found
  (read from the database; the sync is the collector's read-only query). Each candidate carries
  what creates it: a `POST /api/sensors` body, or the instance to monitor
  (`POST /api/infra/sets/{set_id}/instances/{instance_id}/monitor`, `monitor: on`).

A type gated by a feature that is OFF is not offered (as `POST /api/sensors` refuses it);
binding-only types are never offered here (their sensors come from a binding)."""

from __future__ import annotations

from typing import Any

# kind -> the network sensor types that fit it (order = the order offered)
_NET = (
    "ping", "snmp_system", "snmp_cpu", "snmp_memory", "snmp_interface", "snmp_custom",
    "snmp_walk_count", "http", "tcp_port", "dns", "trap", "syslog", "port_flap", "config_backup",
    "new_mac",
)  # fmt: skip
_HOST = (
    "ping", "snmp_system", "snmp_cpu", "snmp_memory", "snmp_disk", "snmp_interface",
    "snmp_custom", "snmp_walk_count", "http", "tcp_port", "dns", "trap", "syslog",
)  # fmt: skip
FITS: dict[str, tuple[str, ...]] = {
    "router": _NET,
    "switch": _NET,
    "access_point": _NET,
    "firewall": _NET,
    "printer": ("ping", "snmp_system", "snmp_custom", "snmp_walk_count", "http", "tcp_port",
                "trap", "syslog"),
    "nas": _HOST,
    "storage": _HOST,
    "server": _HOST,
    "workstation": _HOST,
    "hypervisor": _HOST,
    "vm": _HOST,
    "bmc": ("ping", "snmp_system", "snmp_custom", "snmp_walk_count", "http", "tcp_port", "trap",
            "syslog"),
    "service": ("ping", "http", "tcp_port", "dns"),
}  # fmt: skip
# type -> the discovery that finds its candidates on the device
DISCOVERY: dict[str, str] = {"snmp_interface": "snmp_interfaces", "snmp_disk": "snmp_storage"}
SOURCES = ("snmp_interfaces", "snmp_storage")


def fitting(kind: str, available: list[str]) -> list[str]:
    """The creatable types (`available`, in their order) that fit `kind`; `unknown`: all."""
    if kind not in FITS:
        return list(available)
    want = set(FITS[kind])
    return [t for t in available if t in want]


def type_item(tdef: Any, fits: bool, exists: bool) -> dict[str, Any]:
    return {
        "type": tdef.type,
        "requires_snmp": bool(tdef.requires_snmp),
        "passive": bool(tdef.passive),
        "fits": fits,
        "discovery": DISCOVERY.get(tdef.type),
        "exists": exists,  # an event sensor: one per device (already there)
    }


def interface_candidates(
    device_id: int, items: list[dict[str, Any]], existing: dict[int, int]
) -> list[dict[str, Any]]:
    from netmon.poller.sensor_types import default_sensor_name, validate_config

    out = []
    for it in items:
        cfg = validate_config("snmp_interface", {"if_index": int(it["if_index"])})
        label = it.get("name") or it.get("descr") or str(it["if_index"])
        out.append(
            {
                "key": str(it["if_index"]),
                "label": label,
                "details": {
                    "descr": it.get("descr"),
                    "alias": it.get("alias"),
                    "speed_bps": it.get("speed_bps"),
                    "admin_status": it.get("admin_status"),
                    "oper_status": it.get("oper_status"),
                },
                "existing_sensor_id": existing.get(int(it["if_index"])),
                "create": {
                    "via": "sensor",
                    "sensor": {
                        "device_id": device_id,
                        "type": "snmp_interface",
                        "name": f"{default_sensor_name('snmp_interface', cfg)} {label}"[:128],
                        "config": cfg,
                    },
                },
            }
        )
    return out


def storage_candidates(
    device_id: int, items: list[dict[str, Any]], existing: dict[str, int]
) -> list[dict[str, Any]]:
    from netmon.poller.sensor_types import default_sensor_name, validate_config

    out = []
    for it in items:
        descr = it.get("descr")
        if not isinstance(descr, str) or not descr:
            continue
        cfg = validate_config("snmp_disk", {"storage_descr": descr})
        out.append(
            {
                "key": descr,
                "label": descr,
                "details": {
                    "type": it.get("type"),
                    "size_bytes": it.get("size_bytes"),
                    "used_bytes": it.get("used_bytes"),
                },
                "existing_sensor_id": existing.get(descr),
                "create": {
                    "via": "sensor",
                    "sensor": {
                        "device_id": device_id,
                        "type": "snmp_disk",
                        "name": default_sensor_name("snmp_disk", cfg)[:128],
                        "config": cfg,
                    },
                },
            }
        )
    return out


def instance_candidates(set_id: int, rows: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "key": str(r.key),
            "label": str(r.label or r.key),
            "details": {
                "present": bool(r.present),
                "monitor": str(r.monitor),
                "missing_since": r.missing_since.isoformat() if r.missing_since else None,
            },
            "existing_sensor_id": int(r.sensor_id) if r.sensor_id is not None else None,
            "create": {"via": "instance", "set_id": set_id, "instance_id": int(r.id)},
        }
        for r in rows
    ]
