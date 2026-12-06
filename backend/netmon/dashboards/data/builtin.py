"""[dash-D1] `builtin` widget (api.md § Batch data, payload `builtin`; § Built-in block payloads).

For a signed-in user, a block without scope is rendered by the client from today's queries
(`GET /api/dashboard` etc.): `{client_source: "dashboard"}`, which keeps parity with today's page
and its live patching. Blocks with a `group_id` scope, `group_tiles` / `topology_map` always, and
every block on a kiosk carry their own payload: an object holding exactly the block's keys, each
with the shape and limits of the key of the same name in `GET /api/dashboard`
(`services.home_dashboard.build`, computed over the scope), `KioskView` (`group_tiles`, `map`:
`kiosk.view.build_view`) or `GET /api/overview/map` (`overview_map`). On a kiosk the blocks with
controls are `ok` / `null`, and the scope is intersected with the screen's.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from netmon.dashboards.data.engine import WidgetCtx, result

# blocks that always carry their own payload, also without a scope (today's GET /api/dashboard
# has no such parts)
PAYLOAD_ALWAYS = ("group_tiles", "topology_map")
# blocks with controls: rendered as nothing on a kiosk
NO_KIOSK = ("quick_actions", "screens_nav", "ai_incidents")
# block -> its keys of GET /api/dashboard (api.md § Built-in block payloads)
HOME_KEYS: dict[str, tuple[str, ...]] = {
    "home_header": ("sensor_counts", "device_counts", "problem_sensors", "problem_count"),
    "status_counts": ("sensor_counts", "device_counts", "group_count"),
    "maintenance_banner": ("maintenance",),
    "problems": (
        "problem_sensors",
        "problem_count",  # [1.8.1]
        "severity_counts",
        "severity_counts_unacknowledged",
    ),
    "acknowledged": ("acknowledged_sensors", "acknowledged_count"),
    "unreachable": ("unreachable_devices",),
    "recent_events": ("recent_events",),
}


def _scope_devices(ctx: WidgetCtx, gid: int | None) -> list[int]:
    groups = set(ctx.inv.descendants(gid)) if gid is not None else None
    if ctx.allowed_groups is not None:
        groups = ctx.allowed_groups if groups is None else groups & ctx.allowed_groups
    return sorted(
        d for d, info in ctx.inv.devices.items() if groups is None or info["group_id"] in groups
    )


async def _home(ctx: WidgetCtx, gid: int | None) -> dict[str, Any]:
    from netmon.services import home_dashboard

    async def make() -> dict[str, Any]:
        async with ctx.session() as session:
            return await home_dashboard.build(session, ctx.rt, ctx.principal, gid)

    return await ctx.once(("home", gid), make)  # type: ignore[no-any-return]


async def _kiosk_part(ctx: WidgetCtx, gid: int | None, part: str) -> Any:
    """`KioskView.group_tiles` / `KioskView.map` over the group `gid` (None: everything the
    principal sees) — the kiosk's own computation, through a stand-in screen."""
    from netmon.kiosk.view import build_view

    scope = gid if gid is not None else ctx.principal.scope_group_id
    screen = SimpleNamespace(
        name="",
        language=ctx.principal.language,
        widgets=[part],
        refresh_s=0,
        scope_group_id=scope,
        show_addresses=ctx.principal.show_addresses,
    )
    async with ctx.session() as session:
        view = await build_view(ctx.rt, session, screen)
    return view[part]


async def _overview_map(ctx: WidgetCtx, gid: int | None) -> dict[str, Any]:
    from netmon.api.overview import overview_map

    scope = gid if gid is not None else ctx.principal.scope_group_id
    async with ctx.session() as session:
        out = await overview_map(
            SimpleNamespace(language=ctx.principal.language), session, group_id=scope
        )
    if ctx.principal.address("x") is None:  # no addresses: a host shown as a node's subtitle
        for node in out["nodes"]:
            ref = node.get("ref") or {}
            if node.get("kind") == "device" and ref.get("type") == "device":
                info = ctx.inv.devices.get(ref["id"])
                if info is not None and node["subtitle"] == (info["host"] or ""):
                    node["subtitle"] = ""
    return out  # type: ignore[no-any-return]


async def builtin_widget(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    b = w["bind"]["builtin"]
    block = b["block"]
    kiosk = ctx.principal.is_kiosk
    if kiosk and block in NO_KIOSK:
        return result("ok", data=None)
    if b["scope"] is None and not kiosk and block not in PAYLOAD_ALWAYS:
        return result("ok", data={"client_source": "dashboard"})
    resolved = ctx.scope(b["scope"])  # not_found when the group is gone or outside the kiosk
    gid = resolved[1] if resolved is not None else None
    devices = _scope_devices(ctx, gid if gid is not None else ctx.principal.scope_group_id)
    if block in HOME_KEYS:
        home = await _home(ctx, gid)
        data = {k: home[k] for k in HOME_KEYS[block]}
    elif block == "group_tiles":
        data = {"group_tiles": await _kiosk_part(ctx, gid, "group_tiles")}
    elif block == "topology_map":
        data = {"map": await _kiosk_part(ctx, gid, "map")}
    elif block == "home_map":  # kiosk only (a session block without scope is client_source)
        data = {"overview_map": await _overview_map(ctx, gid)}
    else:  # a block with controls in a session, given a scope by a hand-written definition
        return result("ok", data={"client_source": "dashboard"})
    return result("ok", data=data, device_ids=devices)
