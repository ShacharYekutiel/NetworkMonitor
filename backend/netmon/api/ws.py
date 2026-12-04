"""WebSocket /ws."""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from netmon.api.errors import ApiError
from netmon.realtime.hub import WS_SUBSCRIPTION_MAX_IDS_DEFAULT, parse_id_topic
from netmon.services.auth import COOKIE_NAME
from netmon.services.serialize import me_out

log = logging.getLogger("netmon.ws")
router = APIRouter()
WS_TOPICS = ("syslog", "trap")  # [2b-3]


async def _max_ids(rt: object) -> int:
    """[dash-D1] `ws_subscription_max_ids`. The settings key is registered by task D1-B3
    (`services/settings.py`); until it exists (or if the read fails) the documented default
    applies."""
    from netmon.services import settings as settings_svc

    try:
        async with rt.sessionmaker() as session:  # type: ignore[attr-defined]
            value = await settings_svc.get(session, "ws_subscription_max_ids")
    except Exception:  # noqa: BLE001 - unknown key before D1-B3, or the database is down
        return WS_SUBSCRIPTION_MAX_IDS_DEFAULT
    return value if isinstance(value, int) and value > 0 else WS_SUBSCRIPTION_MAX_IDS_DEFAULT


def _origin_ok(ws: WebSocket, trust_proxy: bool) -> bool:
    from netmon.app import origin_matches

    origin = ws.headers.get("origin")
    return origin is None or origin_matches(origin, ws.headers, ws.url.scheme, trust_proxy)


@router.websocket("/ws")
async def websocket(ws: WebSocket) -> None:
    rt = ws.app.state.rt
    from netmon.api.deps import authenticate

    await ws.accept()
    if not _origin_ok(ws, rt.settings.netmon_trust_proxy):
        await ws.close(code=1008)
        return
    if not await rt.has_users():
        await ws.close(code=4403)
        return
    try:
        async with rt.sessionmaker() as session:
            user, claims = await authenticate(rt, session, ws.cookies.get(COOKIE_NAME))
    except ApiError:
        await ws.close(code=4401)
        return
    from netmon.realtime.hub import make_message

    hello = make_message(
        "hello",
        {"user": me_out(user), "version": rt.version, "timescale": rt.timescale_enabled},
    )
    client = rt.hub.register(
        ws, first=hello, user_id=user.id, is_admin=user.role == "admin", sid=claims.get("sid")
    )
    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if isinstance(msg, dict) and msg.get("type") == "ping":
                client.queue.put_nowait(make_message("pong", {}))
            elif isinstance(msg, dict) and msg.get("type") in ("subscribe", "unsubscribe"):
                # [2b-3] live views; [dash-D1] `filtered` and id topics. Unknown and malformed
                # topics are ignored; a socket that never subscribes `filtered` receives every
                # frame, as before.
                topics = msg.get("topics")
                max_ids = WS_SUBSCRIPTION_MAX_IDS_DEFAULT
                if isinstance(topics, list) and any(parse_id_topic(t) for t in topics):
                    max_ids = await _max_ids(rt)
                reply = client.apply_subscription(msg["type"], topics, max_ids)
                client.queue.put_nowait(make_message("subscribed", reply))
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001
        log.debug("WebSocket closed: %s", exc)
    finally:
        await rt.hub.unregister(client)
