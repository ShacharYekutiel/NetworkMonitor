"""[infra-S7] S7-08 values of `binding_list` params (architecture § IT.12.11 item 6; api.md
§ [infra-S7] `Param`): checked at bind and at a params change, after the loader's type check
(a list of at most `max_items` ids). Each id must be a binding of the param's `template` that the
caller may see; anything else — including an id that exists but is not visible — gives the same
`422` at `["body","params","<key>",<index>]` "binding N is not a <template> binding" (never a
hint that it exists). One statement per binding_list param."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import text


def binding_list_params(template: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [p for p in template.get("params") or [] if p.get("type") == "binding_list"]


async def check(
    session: Any,
    template: Mapping[str, Any],
    params: Mapping[str, Any] | None,
    groups: frozenset[int] | None = None,
) -> None:
    """`groups`: the device groups the caller sees (None = every group)."""
    from netmon.api.errors import validation_error

    for spec in binding_list_params(template):
        key = str(spec["key"])
        ids = list((params or {}).get(key) or [])
        if not ids:
            continue
        want = str(spec.get("template") or "")
        found = {
            int(r.id): r.group_id
            for r in await session.execute(
                text(
                    "SELECT b.id, d.group_id FROM template_bindings b JOIN devices d "
                    "ON d.id = b.device_id WHERE b.id = ANY(:b) AND b.template_id = :t"
                ),
                {"b": [int(i) for i in ids if isinstance(i, int) and not isinstance(i, bool)],
                 "t": want},
            )
        }  # fmt: skip
        for i, v in enumerate(ids):
            ok = isinstance(v, int) and not isinstance(v, bool) and int(v) in found
            if ok and groups is not None:
                ok = found[int(v)] is not None and int(found[int(v)]) in groups
            if not ok:
                raise validation_error(
                    ["body", "params", key, i], f"binding {v} is not a {want} binding"
                )
