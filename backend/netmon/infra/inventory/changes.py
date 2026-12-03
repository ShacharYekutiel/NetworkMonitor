"""[infra-S1] `infra_object_change` events of the vSphere inventory (data-model § `infra_objects`
"Change events"). Pure; the state lives in memory (per runtime).

- Tracked fields: `power`, `host_ref` (vMotion), `connection`, `maintenance`; condition states
  are added by the condition step (S1-11, `inventory.conditions`) through the same tracker, as
  the field `condition:<condition>` (old / new = the state, `None` when not met).
- **Debounce:** a change is written only when the new value is still the same
  `infra_object_change_debounce_s` later; a change reverted within that time writes nothing
  (0 = at once). A further change before then restarts the wait from the original value.
- **Collapse** (IT-X15 pattern, as `track: event` attributes): more than `COLLAPSE_AFTER`
  confirmed changes of one object within `COLLAPSE_WINDOW_S` → one opening "changing often"
  event at once, no event for the further ones, one closing summary when the object has been
  quiet for the window.
- After a restart a pending change is lost (the stored value is already the new one): the
  debounce is a noise filter, not a record; an unclean stop also loses an open episode's
  closing count (its opening event is on record).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

TRACKED = ("power", "host_ref", "connection", "maintenance")
COLLAPSE_AFTER = 3
COLLAPSE_WINDOW_S = 3600.0
TYPE_LABEL = {
    "vm": "VM",
    "host": "Host",
    "cluster": "Cluster",
    "datastore": "Datastore",
    "datacenter": "Datacenter",
    "folder": "Folder",
    "resource_pool": "Resource pool",
}


@dataclass(frozen=True)
class ObjectRef:
    """What an event names: the object and the devices it belongs to."""

    object_id: int
    binding_id: int
    ref: str
    type: str
    name: str
    source_device_id: int  # the vCenter device (the event's device)
    object_device_id: int | None = None  # the object's own device when promoted / a host device


@dataclass
class Change:
    obj: ObjectRef
    field: str
    old: Any
    new: Any
    detail: str = ""  # e.g. "power-off source unknown", "esx3" for a host_ref
    count: int = 1  # > 1: a collapsed summary
    opening: bool = False

    def label(self) -> str:
        return f"{TYPE_LABEL.get(self.obj.type, self.obj.type)} {self.obj.name}"

    def message(self) -> str:
        lb = self.label()
        if self.opening:
            text = (
                f"{lb}: changing often: {self.count} changes in the last hour, now "
                f"{self._what()}; further changes are summarised"
            )
        elif self.count > 1:
            text = f"{lb}: changed {self.count} times in the last hour, now {self._what()}"
        elif self.field == "host_ref":
            text = f"{lb} moved to host {self.detail or self.new}"
        else:
            text = f"{lb}: {self._what()}"
        return text[:4000]

    def _what(self) -> str:
        f, new = self.field, self.new
        if f == "power":
            word = {"on": "powered on", "off": "powered off", "suspended": "suspended"}.get(
                str(new), f"power {new}"
            )
            return f"{word} ({self.detail})" if self.detail else word
        if f == "maintenance":
            return "in maintenance mode" if new is True else "out of maintenance mode"
        if f == "host_ref":
            return f"on host {self.detail or new}"
        if f == "connection":
            return str(new).replace("_", " ")
        if f.startswith("condition:"):  # [S1-11]
            from netmon.infra.vsphere.conditions import NAMES

            cond = f.split(":", 1)[1]
            label = NAMES.get(cond, {}).get("en", cond)
            if new is None:
                return f"{label} cleared"
            return f"{label} {new}" + (f" ({self.detail})" if self.detail else "")
        return f"{f} {self.old} → {new}"

    def details(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "object_id": self.obj.object_id,
            "ref": self.obj.ref,
            "type": self.obj.type,
            "field": self.field,
            "from": self.old,
            "to": self.new,
        }
        if self.obj.object_device_id is not None:
            out["object_device_id"] = self.obj.object_device_id
        if self.count > 1:
            out["count"] = self.count
        return out


@dataclass
class _Pending:
    change: Change
    since: float


@dataclass
class _Episode:
    count: int
    last_at: float
    last: Change


@dataclass
class ChangeTracker:
    pending: dict[tuple[int, str], _Pending] = field(default_factory=dict)
    history: dict[int, deque[float]] = field(default_factory=dict)
    episodes: dict[int, _Episode] = field(default_factory=dict)

    def observe(self, change: Change, now: float) -> None:
        """A stored value changed (old → new) in an update batch."""
        key = (change.obj.object_id, change.field)
        p = self.pending.get(key)
        if p is None:
            self.pending[key] = _Pending(change, now)
            return
        if change.new == p.change.old:
            del self.pending[key]  # reverted within the debounce: nothing to record
            return
        change.old = p.change.old
        self.pending[key] = _Pending(change, now)

    def due(self, now: float, debounce_s: float) -> list[Change]:
        """Pending changes that lasted `debounce_s`, after the collapse rule (the events to
        write now, in observation order)."""
        out: list[Change] = []
        for key, p in list(self.pending.items()):
            if now - p.since < debounce_s:
                continue
            del self.pending[key]
            ev = self._confirm(p.change, now)
            if ev is not None:
                out.append(ev)
        return out

    def _confirm(self, change: Change, now: float) -> Change | None:
        oid = change.obj.object_id
        hist = self.history.setdefault(oid, deque())
        while hist and now - hist[0] > COLLAPSE_WINDOW_S:
            hist.popleft()
        hist.append(now)
        ep = self.episodes.get(oid)
        if ep is not None:
            ep.count += 1
            ep.last_at = now
            ep.last = change
            return None
        if len(hist) > COLLAPSE_AFTER:
            self.episodes[oid] = _Episode(len(hist), now, change)
            change.count = len(hist)
            change.opening = True
        return change

    def settled(self, now: float, binding_id: int | None = None) -> list[Change]:
        """Episodes quiet for the window: one closing "changed N times" event each."""
        out: list[Change] = []
        for oid, ep in list(self.episodes.items()):
            if binding_id is not None and ep.last.obj.binding_id != binding_id:
                continue
            if now - ep.last_at < COLLAPSE_WINDOW_S:
                continue
            del self.episodes[oid]
            last = ep.last
            out.append(Change(last.obj, last.field, last.old, last.new, last.detail, ep.count))
        return out

    def forget_binding(self, binding_id: int) -> None:
        for k in [k for k, p in self.pending.items() if p.change.obj.binding_id == binding_id]:
            del self.pending[k]
        for oid in [o for o, e in self.episodes.items() if e.last.obj.binding_id == binding_id]:
            del self.episodes[oid]
