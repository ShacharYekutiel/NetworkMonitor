"""[1.11] The item key of a linked sensor: which template item it came from (unique per link).

- schema 1 (device templates): the sensor's identity (`templates.apply.identity`, the key that
  makes an apply idempotent) as compact JSON with sorted object keys, e.g. `["snmp_interface",3]`.
  The same text the "keep in sync" keys (`device_template_sync.known`) map to.
- schema 2 (service templates): the binding item of `config` (query, sensor, set, instance,
  rollup, condition; null members left out) as PostgreSQL renders that jsonb object, computed in
  SQL (`SCHEMA2_ITEM_KEY_SQL`) so every writer produces the same text."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

# s = the sensors row (the migration 0050 keeps a frozen copy; a test compares both)
SCHEMA2_ITEM_KEY_SQL = (
    "jsonb_strip_nulls(jsonb_build_object("
    "'query', s.config->'query', 'sensor', s.config->'sensor', 'set', s.config->'set', "
    "'instance', s.config->'instance', 'rollup', s.config->'rollup', "
    "'condition', s.config->'condition'))::text"
)


def schema1_key_text(key: Sequence[Any]) -> str:
    """The text of an identity tuple (or a `known` list of the template sync)."""
    return json.dumps(list(key), separators=(",", ":"), ensure_ascii=False, sort_keys=True)


def schema1_item_key(type_: str, config: dict[str, Any]) -> str | None:
    """A schema-1 sensor's item key; None when it has no identity (it stays standalone)."""
    from netmon.templates.apply import identity

    key = identity(type_, config or {})
    return None if key is None else schema1_key_text(key)
