"""[1.11 stage D] owner H1: the SQL Server / Exchange / SharePoint card and list routes are
removed, while their collection and stored data stay. The tests that checked what those cards
showed (collected data, members, privilege state) read the same answer through the store
functions the routes called; `get(rt, path)` answers like the removed route did."""

from __future__ import annotations

import json
import re
from typing import Any


class Answer:
    status_code = 200

    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body
        self.text = json.dumps(body, default=str)

    def json(self) -> dict[str, Any]:
        return self._body


async def get(rt: Any, path: str, *, admin: bool = True, **params: Any) -> Answer:
    """`GET /api/infra/{sql|exchange|sharepoint}[/{binding_id}]` as 1.10 answered it (an
    `ApiError` answers with its status, as the route did). `rt` may be the test client."""
    from netmon.api.errors import ApiError

    if not hasattr(rt, "sessionmaker"):  # an httpx client on the app
        rt = rt._transport.app.state.rt  # noqa: SLF001
    try:
        return await _get(rt, path, admin=admin, **params)
    except ApiError as e:
        out = Answer({"error": {"code": e.code}})
        out.status_code = e.status
        return out


async def _get(rt: Any, path: str, *, admin: bool, **params: Any) -> Answer:
    m = re.fullmatch(r"/api/infra/(sql|exchange|sharepoint)(?:/(\d+))?", path)
    assert m, path
    kind, bid = m.group(1), int(m.group(2)) if m.group(2) else None
    async with rt.sessionmaker() as s:
        if kind == "sql":
            from netmon.infra.sql import store as mod

            if bid is None:
                items = await mod.page(
                    s,
                    rt,
                    admin=admin,
                    q=params.get("q"),
                    state=params.get("state"),
                    after=None,
                    limit=200,
                )
                return Answer({"items": items, "next_cursor": None})
            b = await mod.sql_binding(s, bid)
            return Answer(await mod.one(s, rt, b.id, admin=admin))
        if kind == "exchange":
            from netmon.infra.exchange import store as mod

            if bid is None:
                items = await mod.page(s, rt, admin=admin, limit=200)
                return Answer({"items": items, "next_cursor": None})
            b = await mod.org_binding(s, bid)
            return Answer(await mod.one(s, rt, b.id, admin=admin))
        from netmon.infra.sharepoint import card as mod

        if bid is None:
            items = await mod.page(s, rt, q=params.get("q"), after=None, limit=200)
            return Answer({"items": items, "next_cursor": None})
        b = await mod.farm_binding(s, bid)
        return Answer(await mod.one(s, rt, b.id))
