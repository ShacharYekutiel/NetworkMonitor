"""[ops] x [infra-S7] Operation warnings from a move's warnings (NL-V 5, api.md § [ops]
"Warnings"): `vhost_move_warnings` items `{code, device_id, device}` -> `{code, message,
params}` for `Handle.warn`. Device ids and names only, never a credential."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


def from_move_warnings(items: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for w in items:
        name = str(w.get("device") or "")
        out.append(
            {
                "code": w.get("code"),
                "message": (
                    f"device {name} has a check with vhost: its http_api credential is not sent"
                ),
                "params": {"device_id": w.get("device_id"), "device": name},
            }
        )
    return out
