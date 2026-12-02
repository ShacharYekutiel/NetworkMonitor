"""[dash-D1] Who widget data is computed for (api.md § [dash-D1] Batch data "Principal").

A dashboard never grants data: every widget is evaluated with the viewer's principal. In D1 a
signed-in user (admin or viewer) reads everything the API shows a signed-in user, so both see
the same data; a kiosk screen sees only its `scope_group_id` subtree and no addresses unless
`show_addresses`. The principal is an argument of every data function so scoped permissions
can filter here later.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Principal:
    kind: str  # "user" | "kiosk"
    user_id: int | None = None
    is_admin: bool = False
    screen_id: int | None = None
    scope_group_id: int | None = None  # kiosk: NULL = everything
    show_addresses: bool = True
    language: str = "en"  # kiosk: the screen's language (labels of the home map)

    @staticmethod
    def for_user(user: Any) -> Principal:
        return Principal("user", user_id=user.id, is_admin=user.role == "admin")

    @staticmethod
    def for_kiosk(
        screen_id: int, scope_group_id: int | None, show_addresses: bool, language: str = "en"
    ) -> Principal:
        return Principal(
            "kiosk",
            screen_id=screen_id,
            scope_group_id=scope_group_id,
            show_addresses=show_addresses,
            language=language,
        )

    @property
    def is_kiosk(self) -> bool:
        return self.kind == "kiosk"

    @property
    def cache_class(self) -> str:
        """Cache key part: admin | viewer | kiosk:<screen id> (D1: admin and viewer data are
        identical; the key is kept so scoped permissions only refines it)."""
        if self.is_kiosk:  # + what the screen's data depends on, so an edit is never stale
            return f"kiosk:{self.screen_id}:{self.scope_group_id}:{int(self.show_addresses)}"
        return "admin" if self.is_admin else "viewer"

    # ------------------------------------------------------------ scope filter
    def allowed_groups(self, inv: Any) -> set[int] | None:
        """The groups this principal may see; None = all."""
        if not self.is_kiosk or self.scope_group_id is None:
            return None
        if self.scope_group_id not in inv.groups:
            return set()
        return set(inv.descendants(self.scope_group_id))

    def sees_group(self, inv: Any, group_id: int, allowed: set[int] | None = None) -> bool:
        if group_id not in inv.groups:
            return False
        allowed = self.allowed_groups(inv) if allowed is None else allowed
        return allowed is None or group_id in allowed

    def sees_device(self, inv: Any, device_id: int, allowed: set[int] | None = None) -> bool:
        d = inv.devices.get(device_id)
        if d is None:
            return False
        allowed = self.allowed_groups(inv) if allowed is None else allowed
        return allowed is None or d["group_id"] in allowed

    def sees_sensor(self, inv: Any, sensor_id: int, allowed: set[int] | None = None) -> bool:
        s = inv.sensors.get(sensor_id)
        return s is not None and self.sees_device(inv, s["device_id"], allowed)

    def address(self, host: str | None) -> str | None:
        """Device hosts are hidden on kiosks without `show_addresses`."""
        if self.is_kiosk and not self.show_addresses:
            return None
        return host
