"""In-memory WebSocket fan-out.

[ws-burst] Every socket has its own outbox (a bounded queue drained by one sender task):

- **Coalescing.** A frame type in `COALESCE_KEYS` carries the full latest state of one entity.
  While a frame of the same type and entity is still waiting in the outbox, the new one
  replaces it (latest wins). It takes the earlier frame's place only when no other kind of
  frame (an event, a reply, ...) was queued after that one; otherwise the earlier frame is
  removed and the new one queued at the end, so a newer state never overtakes an event that
  was sent before it (an acknowledge, a status-change event carrying a severity): every state
  frame arrives between the same two events it was sent between. Every other frame (events,
  replies, log batches, ...) is queued as it comes.
- **Overflow.** When a frame does not fit (`ws_queue_max_frames` waiting), the socket is not
  closed: the waiting state frames are dropped, and if the events left would still fill more
  than half the outbox they are dropped too (so overflows are at least half an outbox apart and
  their cost stays O(1) per frame); one `resync` frame tells the client to refetch everything it
  shows. Nothing is dropped without a `resync` behind it, and the outbox never holds more than
  `ws_queue_max_frames` frames plus that one `resync`.
- **Stuck consumer.** A send that makes no progress for `ws_send_timeout_s` closes the socket
  (1008) — the client reconnects and refetches.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from collections import deque
from collections.abc import Iterable
from typing import Any

from starlette.websockets import WebSocket

from netmon.services.serialize import iso, now_utc

log = logging.getLogger("netmon.realtime")

# [ws-burst] settings keys (netmon.services.settings) and their code defaults
QUEUE_MAX_DEFAULT = 10_000  # 1.8.1 shipped a fixed 10 000: an upgrade must not lower it
QUEUE_MAX_FRAMES = QUEUE_MAX_DEFAULT  # [1.8.1] name (tests/test_ws_burst.py): the default bound
SEND_TIMEOUT_DEFAULT_S = 30
CLOSE_STUCK = 1008
RESYNC = "resync"
_LOG_EVERY_S = 60.0

# [ws-burst] frame type -> the data key naming its entity. Only frames that carry the whole
# latest state of that entity (api.md "Coalescing"); a later frame makes an earlier one useless.
COALESCE_KEYS: dict[str, str] = {
    "sensor.update": "id",
    "device.status": "id",
    "group.status": "id",
    "sensor.severity": "id",
    "sensor.pending": "id",
    "device_incident.updated": "id",
    "config_backup.update": "device_id",
    "discovery.progress": "scan_id",
    # [ops] the whole latest operation / summary (api.md § [ops] WebSocket); owner sockets only
    "operation.update": "id",
    "operations.summary": "user_id",
}

# [ws-burst] x [dash-D1] (1.9.0 integration, lead rule) COALESCE_KEYS is an ALLOW-LIST: only the
# latest-state frame types above are ever merged; every other type (unknown ones included) is
# queued as it comes. A frame that carries a discrete event — `event.*` (event.created,
# event.updated, ...), `sensor.ack`, `incident.update`, `config.changed`, `infra.instances`, … —
# is never merged with another and never replaced by a later one; it can leave the outbox only
# through an overflow, and then always with a `resync` behind it (the refetch brings it back).
DISCRETE_TYPE_PREFIXES = ("event.",)  # never in COALESCE_KEYS (checked at import)
_wrong = [t for t in COALESCE_KEYS if t.startswith(DISCRETE_TYPE_PREFIXES)]
if _wrong:  # pragma: no cover - a programming error, caught by tests/test_ws_hub_units.py
    raise RuntimeError(f"discrete event frames must never coalesce: {_wrong}")


def coalescible(type_: str) -> bool:
    """True only for the allow-listed latest-state frame types (COALESCE_KEYS)."""
    return type_ in COALESCE_KEYS and not type_.startswith(DISCRETE_TYPE_PREFIXES)


def make_message(type_: str, data: dict[str, Any]) -> str:
    return json.dumps({"type": type_, "ts": iso(now_utc()), "data": data}, ensure_ascii=False)


class Frame:
    """One outgoing frame, serialised once and shared by every socket it goes to."""

    __slots__ = ("type", "key", "ts", "data", "text")

    def __init__(
        self,
        type_: str,
        data: dict[str, Any] | None,
        text: str | None = None,
        ts: str | None = None,
    ) -> None:
        self.type = type_
        self.data = data
        field = COALESCE_KEYS.get(type_) if coalescible(type_) else None
        ident = data.get(field) if field is not None and data is not None else None
        self.key: tuple[str, Any] | None = (type_, ident) if ident is not None else None
        self.ts = ts if ts is not None else iso(now_utc())
        self.text = (
            text
            if text is not None
            else json.dumps({"type": type_, "ts": self.ts, "data": data}, ensure_ascii=False)
        )

    @classmethod
    def raw(cls, text: str) -> Frame:
        """A pre-serialised frame (`hello`, `pong`, `subscribed`): never coalesced."""
        return cls("", None, text=text, ts="")


def _merge(old: Frame, new: Frame) -> Frame:
    """Latest state wins. `sensor.update` keeps `status_changed: true` (and that frame's `ts`,
    the change time the client shows) when a later frame of the same sensor did not change the
    status again."""
    if (
        new.type == "sensor.update"
        and old.data is not None
        and new.data is not None
        and old.data.get("status_changed")
        and not new.data.get("status_changed")
    ):
        return Frame(new.type, {**new.data, "status_changed": True}, ts=old.ts)
    return new


class _Slot:
    __slots__ = ("frame", "seq")

    def __init__(self, frame: Frame | None, seq: int = 0) -> None:
        self.frame = frame  # None = stop the sender
        self.seq = seq  # order in which the slot was queued on its socket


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
        hub: Hub | None = None,
    ) -> None:
        self.ws = ws
        self.user_id = user_id
        self.sid = sid  # [1.4.1] session id of the cookie the socket was opened with
        self.is_admin = is_admin
        self.hub = hub
        self.outbox: deque[_Slot] = deque()
        self.index: dict[tuple[str, Any], _Slot] = {}  # waiting coalescable frames
        self.resync_queued = False
        self._resync_dropped = 0
        self._seq = 0  # slots queued so far
        self._event_seq = 0  # seq of the last non-coalescable slot queued
        self.task: asyncio.Task[None] | None = None
        self.topics: set[str] = set()  # [2b-3] live views (syslog, trap); per socket
        self.closed = False
        self.dropped = 0  # frames replaced by a resync (diagnostics, tests)
        self.resyncs = 0
        self._wake = asyncio.Event()
        self._last_log = 0.0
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

    # ---------------------------------------------------------------- producer side
    @property
    def queue_max(self) -> int:
        return self.hub.queue_max if self.hub is not None else QUEUE_MAX_DEFAULT

    def send(self, msg: str | Frame) -> None:
        """Queue one frame; never blocks, never raises."""
        if self.closed:
            return
        frame = msg if isinstance(msg, Frame) else Frame.raw(msg)
        if frame.key is not None:
            slot = self.index.get(frame.key)
            if slot is not None and slot.frame is not None:
                merged = _merge(slot.frame, frame)
                if slot.seq > self._event_seq:  # only state frames after it: same place
                    slot.frame = merged
                    return
                # an event waits behind it: the newer state must not overtake that event,
                # so it moves to the end (O(n) for n waiting, n <= ws_queue_max_frames)
                self.outbox.remove(slot)
                del self.index[frame.key]
                frame = merged
        if len(self.outbox) >= self.queue_max:
            self._overflow()
        self._append(frame)
        self._wake.set()

    def _append(self, frame: Frame) -> None:
        self._seq += 1
        slot = _Slot(frame, self._seq)
        self.outbox.append(slot)
        if frame.key is not None:
            self.index[frame.key] = slot
        else:
            self._event_seq = self._seq

    def _overflow(self) -> None:
        """Make room: drop the waiting state frames (and, if that is not enough, the waiting
        events too) and queue one `resync` behind what is kept."""
        limit = self.queue_max
        before = len(self.outbox)
        kept = deque(
            s
            for s in self.outbox
            if s.frame is not None and s.frame.key is None and s.frame.type != RESYNC
        )
        if len(kept) > limit // 2:
            # mostly events left: the refetch covers them as well. Keeping more than half an
            # outbox would make the next overflow come after a few frames, each one scanning
            # the whole outbox again (a stalled socket would block the event loop)
            kept.clear()
        dropped = before - len(kept) - (1 if self.resync_queued else 0)
        self.outbox = kept
        self.index.clear()
        if not self.resync_queued:
            self.resyncs += 1
            self._resync_dropped = 0
        self._resync_dropped += dropped  # since the last resync that was sent
        self._append(Frame(RESYNC, {"reason": "overflow", "dropped": self._resync_dropped}))
        self.resync_queued = True
        self.dropped += dropped
        now = time.monotonic()
        if now - self._last_log >= _LOG_EVERY_S:
            self._last_log = now
            log.warning(
                "WebSocket client of user %s fell %d frames behind; dropped %d, sent resync",
                self.user_id,
                limit,
                dropped,
            )

    def stop(self) -> None:
        self.closed = True
        self.outbox.append(_Slot(None))
        self._wake.set()

    # ---------------------------------------------------------------- sender task
    async def sender(self) -> None:
        while True:
            while not self.outbox:
                self._wake.clear()
                await self._wake.wait()
            slot = self.outbox.popleft()
            frame = slot.frame
            if frame is None:
                return
            if frame.key is not None and self.index.get(frame.key) is slot:
                del self.index[frame.key]
            if frame.type == RESYNC:
                self.resync_queued = False
            timeout = self.hub.send_timeout_s if self.hub is not None else SEND_TIMEOUT_DEFAULT_S
            try:
                await asyncio.wait_for(self.ws.send_text(frame.text), timeout)
            except TimeoutError:
                log.warning(
                    "Closing stuck WebSocket client of user %s (no progress for %s s)",
                    self.user_id,
                    timeout,
                )
                self._release()
                if self.hub is not None:
                    self.hub._clients.discard(self)  # noqa: SLF001
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(_close(self.ws, CLOSE_STUCK), 5)
                return
            except Exception:  # noqa: BLE001
                self._release()
                return

    def _release(self) -> None:
        """The sender is gone: accept nothing more and free the waiting frames."""
        self.closed = True
        self.outbox.clear()
        self.index.clear()

    @property
    def waiting(self) -> int:
        return len(self.outbox)


class Hub:
    def __init__(self) -> None:
        self._clients: set[_Client] = set()
        self.listeners: list[asyncio.Queue[dict[str, Any]]] = []  # for tests / internal use
        self.queue_max = QUEUE_MAX_DEFAULT  # [ws-burst] settings `ws_queue_max_frames`
        self.send_timeout_s: float = SEND_TIMEOUT_DEFAULT_S  # `ws_send_timeout_s`

    def configure(self, values: dict[str, Any]) -> None:
        """[ws-burst] Apply the settings keys; open sockets follow at once."""
        self.queue_max = int(values.get("ws_queue_max_frames") or QUEUE_MAX_DEFAULT)
        self.send_timeout_s = float(values.get("ws_send_timeout_s") or SEND_TIMEOUT_DEFAULT_S)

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
        client = _Client(ws, user_id, is_admin, sid, hub=self)
        if first is not None:
            client.send(first)
        client.task = asyncio.create_task(client.sender())
        self._clients.add(client)
        return client

    async def unregister(self, client: _Client) -> None:
        self._clients.discard(client)
        client.stop()
        if client.task:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client.task, 2)

    def broadcast(self, type_: str, data: dict[str, Any], admin_only: bool = False) -> None:
        """Send to every socket; `admin_only` messages (discovery.*) only to admin sockets
        (the role at connect time; a role change closes the socket)."""
        if type_ == "sensor.update" and "status_message_code" not in data:
            # [1.11 F] a live sensor update carries the stable code of a system message (the
            # writers that know the sensor type add it; any-sensor texts here). No code, no key:
            # a frame with no system text stays exactly as in 1.10.
            from netmon.services.status_codes import code_of, field

            data = {**data, **field("status_message_code", code_of(data.get("status_message")))}
        for q in self.listeners:
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait({"type": type_, "data": data, "admin_only": admin_only})
        if not self._clients:
            return
        frame = Frame(type_, data)
        for client in list(self._clients):
            if admin_only and not client.is_admin:
                continue
            if not client.wants(type_, data):  # [dash-D1] filtered sockets, binding subscribers
                continue
            client.send(frame)

    def send_to_user(self, user_id: int, type_: str, data: dict[str, Any]) -> int:
        """[3b] Send only to the sockets of one user (`assistant.message`). Returns the number of
        recipients."""
        for q in self.listeners:
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait({"type": type_, "data": data, "user_id": user_id})
        targets = [c for c in self._clients if c.user_id == user_id]
        if not targets:
            return 0
        frame = Frame(type_, data)
        for client in targets:
            client.send(frame)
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
        frame = Frame(type_, data)  # [ws-burst] the outbox, never a close on overflow
        for client in targets:
            client.send(frame)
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
        frame = Frame(type_, data)
        for client in targets:
            client.send(frame)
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
