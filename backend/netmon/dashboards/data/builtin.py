"""[dash-D1] `builtin` widget (api.md § Batch data, payload `builtin`).

For a signed-in user, a block without scope is rendered by the client from today's queries
(`GET /api/dashboard` etc.): `{client_source: "dashboard"}`, which keeps parity with today's page
and its live patching. Blocks with a `group_id` scope, and every block on a kiosk, carry their
own payload: built by task D1-B5 (scoped blocks) and D1-B8 (kiosk) on
`services/home_dashboard.build`.
"""

from __future__ import annotations

from typing import Any

from netmon.dashboards.data.engine import WidgetCtx, result


async def builtin_widget(ctx: WidgetCtx, w: dict[str, Any]) -> dict[str, Any]:
    b = w["bind"]["builtin"]
    if b["scope"] is None and not ctx.principal.is_kiosk:
        return result("ok", data={"client_source": "dashboard"})
    return result("error", reason="internal", detail="scoped and kiosk blocks: not served yet")
