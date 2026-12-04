"""[infra-F0] The database CHECKs equal the code lists (the merge rule of infra-monitoring.md
§ 10.3): `sensors_type_check` = `SENSOR_TYPES_ORDER`, `events_kind_check` ⊇ the infra kinds."""

from __future__ import annotations

import re
from typing import Any

import asyncpg

from netmon.poller.sensor_types import (
    BINDING_ONLY_SOURCES,
    SENSOR_TYPES,
    SENSOR_TYPES_ORDER,
    is_binding_only,
)
from tests.conftest import _plain, requires_db

pytestmark = requires_db

INFRA_EVENT_KINDS = {"infra_sync", "infra_collection", "infra_attr_change", "infra_binding_version"}


async def _check_values(rt: Any, constraint: str) -> list[str]:
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        sql = await conn.fetchval(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = $1", constraint
        )
    finally:
        await conn.close()
    assert sql, constraint
    return re.findall(r"'([a-z_0-9]+)'", sql)


async def test_sensor_type_check_equals_the_code_list(rt: Any) -> None:
    assert await _check_values(rt, "sensors_type_check") == SENSOR_TYPES_ORDER


async def test_event_kind_check_has_the_infra_kinds(rt: Any) -> None:
    kinds = await _check_values(rt, "events_kind_check")
    assert INFRA_EVENT_KINDS <= set(kinds)
    assert len(kinds) == len(set(kinds))


def test_binding_only_registry() -> None:
    assert set(SENSOR_TYPES_ORDER) == set(SENSOR_TYPES)
    assert SENSOR_TYPES_ORDER[-9:] == list(BINDING_ONLY_SOURCES)  # appended, in order
    for t, d in SENSOR_TYPES.items():
        assert d.binding_only is is_binding_only(t)
        assert (d.source is not None) is d.binding_only
        api = d.to_api()
        if d.binding_only:
            assert api["binding_only"] is True and api["source"] == d.source
        else:  # a network type's item is unchanged
            assert "binding_only" not in api and "source" not in api
        if d.binding_only:
            assert not d.passive and not d.requires_snmp and d.channels == []
