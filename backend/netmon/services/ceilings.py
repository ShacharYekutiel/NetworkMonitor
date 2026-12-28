"""[next] Configurable ceilings (docs/dev/ceilings-inventory.md).

Owner rule: any size, no hard-coded ceilings. A limit that can cut user data is a setting
(the old constant is its default, so behaviour is unchanged), and reaching it is visible:
a WARNING log line every time, and a `system` event once per process for each
(setting, value, device, table) so a periodic job does not flood the event log.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.ceilings")

# setting key -> default (the former hard-coded value)
DEFAULTS: dict[str, int] = {
    # rows read per SNMP table column when a device template is applied (was
    # templates.apply.MAX_TABLE_ROWS)
    "snmp_template_table_max_rows": 1000,
    # rows read per SNMP table by a topology refresh: LLDP / CDP / ifName / ifDescr (was
    # topology.collect.MAX_ROWS)
    "snmp_topology_max_rows": 5000,
    # rows read per interface / VLAN / PoE / LAG column by the port inventory (was
    # ports.collect.TABLE_CAP)
    "snmp_port_table_max_rows": 5000,
    # [1.9.0] the config ZIP's device cap is the [ops] setting config_export_direct_max_devices
    # (api.configbackup.DIRECT_LIMIT_KEY); the former `config_export_max_devices` was folded
    # into it. A row of the old key left in the settings table is ignored (services.settings).
    # [1.10.0] [idea-S6] the assistant's AWS inventory / infrastructure tools
    # (assistant.tools_infra; were CLOUD_MAX, CHANGES_MAX, CHANGES_DAYS, OBJECTS_MAX): rows of one
    # answer (a larger `limit` asked by the model is cut and the answer marked truncated) and the
    # longest range of AWS changes in days (longer -> range_too_large)
    "assistant_infra_cloud_max": 100,
    "assistant_infra_changes_max": 200,
    "assistant_infra_changes_days": 31,
    "assistant_infra_objects_max": 100,
}
KEYS = tuple(DEFAULTS)
# validation bounds of the settings: >= 1 (0 would read nothing); the upper bound only keeps
# a typo from asking a device for an unbounded walk inside one run's time budget
MIN_VALUE = 1
MAX_VALUE = 10_000_000


async def value(rt: Runtime, key: str) -> int:
    """The current value of a ceiling setting (the default when unset or unreadable)."""
    from netmon.services import settings as settings_svc

    try:
        async with rt.sessionmaker() as session:
            v = int(await settings_svc.get(session, key))
    except Exception:  # noqa: BLE001 - a ceiling never stops the job that reads it
        log.exception("Cannot read the setting %s; using its default", key)
        return DEFAULTS[key]
    return v if v >= MIN_VALUE else DEFAULTS[key]


def _reported(rt: Runtime) -> set[tuple[Any, ...]]:
    seen = getattr(rt, "_ceilings_reported", None)
    if seen is None:
        seen = set()
        rt._ceilings_reported = seen  # type: ignore[attr-defined]  # noqa: SLF001
    return seen


async def exceeded(
    rt: Runtime,
    key: str,
    limit: int,
    what: str,
    *,
    device_id: int | None = None,
    device_name: str | None = None,
    unit: str = "rows",
    done: str = "read",
) -> bool:
    """Report that `what` (e.g. "SNMP table 1.3.6.1.2.1.31.1.1.1.1") had more than `limit`
    `unit` and only the first `limit` were `done` (read / included). Returns True when a
    `system` event was written (first time for this setting value / device / table in this
    process)."""
    from netmon.services import events as events_svc

    where = f" on {device_name}" if device_name else ""
    message = (
        f"{what}{where} has more than {limit} {unit}; only the first {limit} were {done}. "
        f"Raise the setting {key} to {'read' if done == 'read' else 'include'} all of them."
    )
    log.warning("%s", message)
    mark = (key, limit, device_id, what)
    seen = _reported(rt)
    if mark in seen:
        return False
    seen.add(mark)
    await events_svc.write_system_event(rt, message, device_id=device_id, device_name=device_name)
    return True
