"""In-memory WebSocket fan-out."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Iterable
from typing import Any

from starlette.websockets import WebSocket

from netmon.services.serialize import iso, now_utc

log = logging.getLogger("netmon.realtime")

# [1.8.1] Frames one socket may have waiting. A socket whose queue is full is closed (the client
# reconnects and refetches). Frames sent within one event-loop tick cannot drain, so the bound is
# also the largest burst a screen survives: a device going down with dependent sensors sends two
# frames per sensor at once. 1 000 (up to 1.8.0) closed every screen at 501 dependent sensors;
# 10 000 holds 5 000. Memory stays bounded: a frame is a few hundred bytes.
QUEUE_MAX_FRAMES = 10_000


def make_message(type_: str, data: dict[str, Any]) -> str:
    return json.dumps({"type": type_, "ts": iso(now_utc()), "data": data}, ensure_ascii=False)


PLAIN_TOPICS = ("syslog", "trap", "filtered")  # [2b-3] live views + [dash-D1] `filtered`
ID_TOPIC_FAMILIES = ("sensors", "devices", "bindings")  # [dash-D1] / [infra-F0]
ID_TOPIC_MAX_IDS = 1000  # api.md § [dash-D1] WebSocket: "≤ 1000 ids per topic string"
WS_SUBSCRIPTION_MAX_IDS_DEFAULT = 5000  # data-model § [dash-D1] Settings `ws_subscription_max_ids`
_ID_TOPIC = re.compile(r"^(sensors|devices|bindings):([0-9]{1,18}(?:,[0-9]{1,18})*)$")


def parse_id_topic(topic: object) -> tuple[str, set[int]] | None:
    """`sensors:1,2,3` → ("sensors", {1, 2, 3}); anything malformed (not a string, an unknown
    family, empty or non-decimal ids, more than ID_TOPIC_MAX_IDS ids) → None (ignored like an
    unknown topic)."""
    if not isinstance(topic, str):
        return None
    m = _ID_TOPIC.match(topic)
    if m is None:
        return None
    parts = m.group(2).split(",")
    if len(parts) > ID_TOPIC_MAX_IDS:
        return None
    return m.group(1), {int(p) for p in parts}


class _Client:
    def __init__(
        self,
        ws: WebSocket,
        user_id: int | None = None,
        is_admin: bool = False,
        sid: str | None = None,
    ) -> None:
        self.ws = ws
        self.user_id = user_id
        self.sid = sid  # [1.4.1] session id of the cookie the socket was opened with
        self.is_admin = is_admin
        self.queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=QUEUE_MAX_FRAMES)
        self.task: asyncio.Task[None] | None = None
        self.topics: set[str] = set()  # [2b-3] live views (syslog, trap); per socket
        # [dash-D1] value filtering (api.md § [dash-D1] WebSocket). `filtered` is False until the
        # socket subscribes the topic `filtered`; while False the socket receives every frame, as
        # before D1. The id sets are kept whatever `filtered` says (a client may send ids first).
        self.filtered = False
        self.sensor_ids: set[int] = set()
        self.device_ids: set[int] = set()
        self.binding_ids: set[int] = set()  # [infra-F0] `infra.instances` recipients

    def id_count(self) -> int:
        return len(self.sensor_ids) + len(self.device_ids) + len(self.binding_ids)

    def _ids(self, family: str) -> set[int]:
        return {
            "sensors": self.sensor_ids,
            "devices": self.device_ids,
            "bindings": self.binding_ids,
        }[family]

    def apply_subscription(self, action: str, topics: object, max_ids: int) -> dict[str, Any]:
        """[2b-3] + [dash-D1] one `subscribe` / `unsubscribe` message; returns the `subscribed`
        reply data. Unknown and malformed topics are ignored.

        Overflow (subscribe that would take the socket's ids, all families together, above
        `max_ids`): none of the message's ids are added and filtering is turned off (the socket
        receives every frame again; fail-open). The message's plain topics `syslog` / `trap` are
        still applied — they hold no ids, and dropping them would lose a live view; `filtered` in
        that same message is not (filtering stays off). `overflow` in the reply is true for the
        reply to that message only."""
        items = topics if isinstance(topics, list) else []
        plain = {t for t in items if isinstance(t, str) and t in PLAIN_TOPICS}
        ids: dict[str, set[int]] = {f: set() for f in ID_TOPIC_FAMILIES}
        for t in items:
            parsed = parse_id_topic(t)
            if parsed is not None:
                ids[parsed[0]] |= parsed[1]
        overflow = False
        if action == "subscribe":
            added = sum(len(ids[f] - self._ids(f)) for f in ID_TOPIC_FAMILIES)
            if added and self.id_count() + added > max_ids:
                overflow = True
                self.filtered = False
                plain.discard("filtered")
            else:
                for f in ID_TOPIC_FAMILIES:
                    self._ids(f).update(ids[f])
            self.topics |= plain - {"filtered"}
            if "filtered" in plain:
                self.filtered = True
        else:
            for f in ID_TOPIC_FAMILIES:
                self._ids(f).difference_update(ids[f])
            self.topics -= plain
            if "filtered" in plain:
                self.filtered = False
                for f in ID_TOPIC_FAMILIES:
                    self._ids(f).clear()
        return self.subscription_state(overflow)

    def subscription_state(self, overflow: bool = False) -> dict[str, Any]:
        topics = set(self.topics)
        if self.filtered:
            topics.add("filtered")
        return {
            "topics": sorted(topics),
            "filtered": self.filtered,
            "sensor_ids": len(self.sensor_ids),
            "device_ids": len(self.device_ids),
            "binding_ids": len(self.binding_ids),
            "overflow": overflow,
        }

    def wants(self, type_: str, data: dict[str, Any]) -> bool:
        """[dash-D1] The filtering rule, in one place. Only `sensor.update` is filtered, and only
        for a socket that opted in; `infra.instances` goes only to subscribers of the binding."""
        if type_ == "sensor.update":
            if not self.filtered:
                return True
            # [IT-X5] the `acknowledged` key is not a delivery signal: the poller puts it on every
            # frame; acknowledgement changes travel as `sensor.ack` (never filtered)
            return (
                data.get("status_changed") is True
                or data.get("id") in self.sensor_ids
                or data.get("device_id") in self.device_ids
            )
        if type_ == "infra.instances":
            return data.get("binding_id") in self.binding_ids
        return True

    async def sender(self) -> None:
        while True:
            msg = await self.queue.get()
            if msg is None:
                return
            try:
                await self.ws.send_text(msg)
            except Exception:  # noqa: BLE001
                return


class Hub:
    def __init__(self) -> None:
        self._clients: set[_Client] = set()
        self.listeners: list[asyncio.Queue[dict[str, Any]]] = []  # for tests / internal use

    @property
    def count(self) -> int:
        return len(self._clients)

    def register(
        self,
        ws: WebSocket,
        first: str | None = None,
        user_id: int | None = None,
        is_admin: bool = False,
        sid: str | None = None,
    ) -> _Client:
        client = _Client(ws, user_id, is_admin, sid)
        if first is not None:
            client.queue.put_nowait(first)
        client.task = asyncio.create_task(client.sender())
        self._clients.add(client)
        return client

    async def unregister(self, client: _Client) -> None:
        self._clients.discard(client)
        with contextlib.suppress(asyncio.QueueFull):
            client.queue.put_nowait(None)
        if client.task:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client.task, 2)

    def broadcast(self, type_: str, data: dict[str, Any], admin_only: bool = False) -> None:
        """Send to every socket; `admin_only` messages (discovery.*) only to admin sockets
        (the role at connect time; a role change closes the socket)."""
        for q in self.listeners:
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait({"type": type_, "data": data, "admin_only": admin_only})
        if not self._clients:
            return
        msg = make_message(type_, data)
        for client in list(self._clients):
            if admin_only and not client.is_admin:
                continue
            if not client.wants(type_, data):  # [dash-D1] filtered sockets, binding subscribers
                continue
            try:
                client.queue.put_nowait(msg)
            except asyncio.QueueFull:
                log.warning("Dropping slow WebSocket client")
                self._clients.discard(client)
                asyncio.ensure_future(_close(client.ws, 1008))

    def send_to_user(self, user_id: int, type_: str, data: dict[str, Any]) -> int:
        """[3b] Send only to the sockets of one user (`assistant.message`). Returns the number of
        recipients."""
        for q in self.listeners:
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait({"type": type_, "data": data, "user_id": user_id})
        targets = [c for c in self._clients if c.user_id == user_id]
        if not targets:
            return 0
        msg = make_message(type_, data)
        for client in targets:
            try:
                client.queue.put_nowait(msg)
            except asyncio.QueueFull:
                log.warning("Dropping slow WebSocket client")
                self._clients.discard(client)
                asyncio.ensure_future(_close(client.ws, 1008))
        return len(targets)

    def send_to_users(self, user_ids: Iterable[int], type_: str, data: dict[str, Any]) -> int:
        """[dash-D1] Send only to the sockets of these users (`config.changed` entity `dashboard`
        goes to the users who can see the dashboard). Returns the number of recipient sockets."""
        wanted = set(user_ids)
        for q in self.listeners:
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait({"type": type_, "data": data, "user_ids": sorted(wanted)})
        targets = [c for c in self._clients if c.user_id is not None and c.user_id in wanted]
        if not targets:
            return 0
        msg = make_message(type_, data)
        for client in targets:
            try:
                client.queue.put_nowait(msg)
            except asyncio.QueueFull:
                log.warning("Dropping slow WebSocket client")
                self._clients.discard(client)
                asyncio.ensure_future(_close(client.ws, 1008))
        return len(targets)

    # [2b-3] topic subscriptions (`{"type":"subscribe","topics":[...]}`)
    def has_subscribers(self, topic: str) -> bool:
        return any(topic in c.topics for c in self._clients)

    def broadcast_topic(self, topic: str, type_: str, data: dict[str, Any]) -> int:
        """Send only to sockets subscribed to `topic`. Returns the number of recipients."""
        for q in self.listeners:
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait({"type": type_, "data": data, "topic": topic})
        targets = [c for c in self._clients if topic in c.topics]
        if not targets:
            return 0
        msg = make_message(type_, data)
        for client in targets:
            try:
                client.queue.put_nowait(msg)
            except asyncio.QueueFull:
                log.warning("Dropping slow WebSocket client")
                self._clients.discard(client)
                asyncio.ensure_future(_close(client.ws, 1008))
        return len(targets)

    async def close_user(self, user_id: int, code: int = 4401) -> int:
        """Close every socket of a user (session revoked). Returns the number closed."""
        victims = [c for c in self._clients if c.user_id == user_id]
        for client in victims:
            self._clients.discard(client)
            await _close(client.ws, code)
        return len(victims)

    async def close_session(self, sid: str, code: int = 4401) -> int:
        """[1.4.1] Close the sockets of one login session (logout)."""
        victims = [c for c in self._clients if c.sid == sid]
        for client in victims:
            self._clients.discard(client)
            await _close(client.ws, code)
        return len(victims)

    async def close_all(self, code: int = 1001) -> None:
        for client in list(self._clients):
            await _close(client.ws, code)
            await self.unregister(client)


async def _close(ws: WebSocket, code: int) -> None:
    with contextlib.suppress(Exception):
        await ws.close(code=code)
