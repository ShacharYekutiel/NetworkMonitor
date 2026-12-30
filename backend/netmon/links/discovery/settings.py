"""[1.11 stage C] The one settings group of discovery (design dup 3): the settings that bound every
kind of discovery rule, listed together: the 1.10 keys, each read where it was read in 1.10, and
the one key 1.11 adds (`discovery_keep_days_max`, the bound of a rule's `keep_days`), shown (and
edited with `PUT /api/settings`) as one group."""

from __future__ import annotations

from typing import Any

# key -> the rule kinds it bounds, in the order the group shows them
GROUP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("template_sync_interval_min", ("snmp_table", "snmp_interfaces")),
    ("template_sync_max_new", ("snmp_table", "snmp_interfaces")),
    ("template_sync_event_min", ("snmp_table", "snmp_interfaces")),
    ("snmp_template_table_max_rows", ("snmp_table",)),
    ("infra_set_max_instances", ("instance_set",)),
    ("infra_instance_event_threshold", ("instance_set",)),
    ("infra_query_max_rows", ("instance_set",)),
    ("infra_inventory_removed_retention_days", ("instance_set",)),
    # [1.11 stage C, D3/H3] the one key added in 1.11: the bound of `keep_days`
    ("discovery_keep_days_max", ("snmp_table", "snmp_interfaces", "instance_set")),
    # [1.11 NET-259] a table sensor finds its row by name when polled
    ("template_row_follow_s", ("snmp_table",)),
    ("template_row_follow_concurrency", ("snmp_table",)),
)
REASONS = {
    "snmp_template_table_max_rows": "rows read per SNMP table column when a device template is "
    "applied or kept in sync; a table cut at this limit marks nothing as gone",
    "infra_instance_event_threshold": "instances one sync may add before it writes its one "
    "event; never one event per instance",
    "infra_inventory_removed_retention_days": "days an instance without a sensor stays listed "
    "as gone, only for a set that opted into removing them (purge_missing)",
}


def _bounds(key: str) -> tuple[Any, int | None, int | None]:
    from netmon.services import settings as s

    for reg in (s.SYNC_LIMITS, s.INFRA_LIMITS, s.VSPHERE_LIMITS):
        if key in reg:
            d, lo, hi = reg[key]
            return d, lo, hi
    return s.DEFAULTS.get(key), None, None


def _reason(key: str) -> str:
    from netmon.services import settings as s

    for reg in (REASONS, s.SYNC_REASONS, s.INFRA_REASONS, s.VSPHERE_REASONS):
        if key in reg:
            return str(reg[key])
    return ""


async def group(session: Any) -> list[dict[str, Any]]:
    from netmon.services import settings as settings_svc

    out = []
    for key, kinds in GROUP:
        default, lo, hi = _bounds(key)
        out.append(
            {
                "key": key,
                "value": await settings_svc.get(session, key),
                "default": default,
                "min": lo,
                "max": hi,
                "reason": _reason(key),
                "applies_to": list(kinds),
            }
        )
    return out
