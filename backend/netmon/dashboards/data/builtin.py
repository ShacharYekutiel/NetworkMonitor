"""[dash-D1] `builtin` widget (api.md § Batch data, payload `builtin`).

For a signed-in user, a block without scope is rendered by the client from today's queries
(`GET /api/dashboard` etc.): `{client_source: "dashboard"}`, which keeps parity with today's page
and its live patching. Blocks with a `group_id` scope, `group_tiles` / `topology_map` always, and
every block on a kiosk carry their own payload (api.md § Built-in block payloads): built by task
D1-B5 on `services/home_dashboard.build`; on a kiosk the blocks with controls are `ok` / `null`.
"""

from __future__ import annotations

from typing import Any

from netmon.dashboards.data.engine import WidgetCtx, result


# blocks that always carry their own payload, also without a scope (today's GET /api/dashboard
# has no such parts)
PAYLOAD_ALWAYS = ("group_tiles", "topology_map")
# blocks with controls: rendered as nothing on a kiosk
NO_KIOSK = ("quick_actions", "screens_nav", "ai_incidents")


async def builtin_widget(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    b = w["bind"]["builtin"]
    if ctx.principal.is_kiosk and b["block"] in NO_KIOSK:
        return result("ok", data=None)
    if b["scope"] is None and not ctx.principal.is_kiosk and b["block"] not in PAYLOAD_ALWAYS:
        return result("ok", data={"client_source": "dashboard"})
    # the per-block payloads (api.md § Built-in block payloads): task D1-B5
    return result("error", reason="internal", detail="block payloads: not served yet")
