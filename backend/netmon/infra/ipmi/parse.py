"""[1.11 stage E] Parsers of the `ipmitool` read commands (pure; tests feed them recorded text).

- `sdr elist full`: `name | id | status | entity | reading` per line → rows
  `{key, name, status, entity, reading, unit, kind}`; `status` is the SDR's (ok, cr, nc, nr, ns,
  lnc, lcr, lnr, unc, ucr, unr); `kind` temperature / fan / voltage / power / current / other
  by the reading's unit.
- `chassis status`: `Key : value` lines → one row (power_on, overload, interlock, power_fault,
  control_fault, drive_fault, fan_fault, intrusion).
- `fru print 0` / `mc info`: `Key : value` lines → one row (product, serial, firmware …)."""

from __future__ import annotations

import re
from typing import Any

Row = dict[str, Any]
_NUM = re.compile(r"^(-?\d+(?:\.\d+)?)\s*(.*)$")
_UNIT_KIND = {
    "degrees c": "temperature",
    "degrees f": "temperature",
    "rpm": "fan",
    "percent": "fan",
    "volts": "voltage",
    "watts": "power",
    "amps": "current",
}


def sdr(text: str) -> list[Row]:
    rows: list[Row] = []
    seen: dict[str, int] = {}
    for line in text.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 5 or not parts[0]:
            continue
        name, sid, status, entity, reading = parts[:5]
        value: float | None = None
        unit = ""
        m = _NUM.match(reading)
        if m:
            value = float(m.group(1))
            unit = m.group(2).strip()
        n = seen.get(name, 0)
        seen[name] = n + 1
        rows.append(
            {
                "key": name if n == 0 else f"{name} #{n + 1}",
                "name": name,
                "sensor_id": sid,
                "status": status.lower() or None,
                "entity": entity,
                "reading": value,
                "unit": unit or None,
                "kind": _UNIT_KIND.get(unit.lower(), "other") if value is not None else "discrete",
                "text": None if value is not None else reading[:120],
            }
        )
    return rows


def _pairs(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        k, sep, v = line.partition(":")
        if sep and k.strip() and k.strip() not in out:
            out[k.strip()] = v.strip()
    return out


def _bool(v: str | None) -> bool | None:
    if v is None:
        return None
    low = v.lower()
    if low in ("true", "on", "active", "yes"):
        return True
    if low in ("false", "off", "inactive", "no"):
        return False
    return None


def chassis(text: str) -> list[Row]:
    p = _pairs(text)
    return [
        {
            "power_on": _bool(p.get("System Power")),
            "overload": _bool(p.get("Power Overload")),
            "interlock": _bool(p.get("Power Interlock")),
            "power_fault": _bool(p.get("Main Power Fault")),
            "control_fault": _bool(p.get("Power Control Fault")),
            "drive_fault": _bool(p.get("Drive Fault")),
            "fan_fault": _bool(p.get("Cooling/Fan Fault")),
            "intrusion": _bool(p.get("Chassis Intrusion")),
            "restore_policy": p.get("Power Restore Policy"),
        }
    ]


def fru(text: str) -> list[Row]:
    p = _pairs(text)
    return [
        {
            "key": "fru0",  # FRU device 0 (the board / chassis); one row
            "manufacturer": p.get("Product Manufacturer") or p.get("Board Mfg"),
            "product": p.get("Product Name") or p.get("Board Product"),
            "serial": p.get("Product Serial") or p.get("Board Serial") or p.get("Chassis Serial"),
            "part": p.get("Product Part Number") or p.get("Board Part Number"),
        }
    ]


def mc(text: str) -> list[Row]:
    p = _pairs(text)
    return [
        {
            "key": "bmc",  # the BMC itself; one row
            "firmware": p.get("Firmware Revision"),
            "ipmi_version": p.get("IPMI Version"),
            "manufacturer_id": p.get("Manufacturer ID"),
            "manufacturer": p.get("Manufacturer Name"),
            "product_id": p.get("Product ID"),
        }
    ]


PARSERS = {"sdr": sdr, "chassis": chassis, "fru": fru, "mc": mc}
ROW_FIELDS: dict[str, tuple[str, ...]] = {
    "sdr": ("key", "name", "sensor_id", "status", "entity", "reading", "unit", "kind", "text"),
    "chassis": (
        "power_on", "overload", "interlock", "power_fault", "control_fault", "drive_fault",
        "fan_fault", "intrusion", "restore_policy",
    ),
    "fru": ("key", "manufacturer", "product", "serial", "part"),
    "mc": ("key", "firmware", "ipmi_version", "manufacturer_id", "manufacturer", "product_id"),
}  # fmt: skip
