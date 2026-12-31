"""[infra-F0] F0-05 attribute refresh of an instance set at every collection of its query
(data-model § `infra_instances`, design § 4.5). Pure.

- Attributes: the set's declared fields (≤ 16), each value a string ≤ 256 characters, a number
  or a boolean (`None` / absent → the key is left out; lists / maps → their text); a row's JSON
  is kept ≤ 4 KiB by dropping the last declared fields until it fits (declaration order is the
  template author's priority).
- Only rows whose `label`, `attributes` or `present` changed are written, plus rows whose
  `last_seen` is older than the set's `sync_interval_s` (written at most once per interval per
  row). New and disappeared keys are not acted on here: they wait for the sync.
- A key stored as missing that is back in the result is present again (that is not a new key).
- `track: event` attributes (`AttrTracker`): a changed value is written, with its
  `infra_attr_change` event, only once a second collection confirms it (debounce); until then
  the stored value stays. More than `COLLAPSE_AFTER` confirmed changes of one attribute within
  `COLLAPSE_WINDOW_S` are collapsed (the 1.7.0 flapping pattern; IT-X15, data-model
  § `infra_instances` "Correction (`track: event` across a restart)"): the change that opens
  the episode writes **one** event at once ("changing often: N changes in the last hour, now X;
  further changes are summarised"), the further ones write no event each, and one closing event
  "changed N times" is written when the attribute has been quiet for the window. The tracker
  lives in memory: after a restart a pending change is simply detected again (the stored value
  is still the old one); a graceful stop writes the closing event of every open episode that
  suppressed a change (`AttrTracker.flush`, called from the writer's stop); after an unclean stop
  only that closing count is lost (the opening event is on record, the stored value current)."""

from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from netmon.infra.sets.plan import Classified

ATTR_TEXT_MAX = 256  # contract: each value a string ≤ 256 characters
ATTR_ROW_MAX_BYTES = 4096  # contract: row ≤ 4 KiB
COLLAPSE_AFTER = 3  # contract: "more than 3 changes of one attribute in 1 h are collapsed"
COLLAPSE_WINDOW_S = 3600.0


def attr_value(v: Any) -> str | int | float | bool | None:
    if v is None:
        return None
    if isinstance(v, bool | int | float):
        return v
    if isinstance(v, dict | list):
        v = json.dumps(v, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return str(v)[:ATTR_TEXT_MAX]


def _size(d: Mapping[str, Any]) -> int:
    return len(json.dumps(d, ensure_ascii=False, separators=(",", ":")).encode())


def attributes_of(set_spec: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in set_spec.get("attributes") or []:
        v = attr_value(row.get(name))
        if v is not None:
            out[name] = v
    while out and _size(out) > ATTR_ROW_MAX_BYTES:
        out.pop(next(reversed(out)))
    return out


@dataclass
class StoredInstance:
    """An `infra_instances` row as the planners see it."""

    id: int
    key: str
    label: str
    attributes: dict[str, Any]
    present: bool
    last_seen: datetime
    missing_since: datetime | None = None
    monitor: str = "auto"
    sensor_id: int | None = None
    first_seen: datetime | None = None


@dataclass
class RowUpdate:
    id: int
    label: str
    attributes: dict[str, Any]
    present: bool
    missing_since: datetime | None
    last_seen: datetime
    old_label: str = ""
    reappeared: bool = False
    sensor_id: int | None = None
    changed: bool = True  # label / attributes / present changed (else only last_seen)


# `infra_attr_change` messages, en / he. The stored `message` is the English one (every event
# message is English, data-model § Events); the API adds `message_l10n` read from it at read
# time (`message_l10n_of`). The label and the values are data; a tracked attribute's name is
# shown in Hebrew where `FIELD_NAMES_HE` has it (every `track:` attribute of a shipped template).
MESSAGES: dict[str, dict[str, str]] = {
    "opening": {
        "en": "{label}: {field} changing often: {count} changes in the last hour, now {new}; "
        "further changes are summarised",
        "he": "{label}: {field} משתנה לעתים קרובות: {count} שינויים בשעה האחרונה, כעת {new}; "
        "שינויים נוספים יסוכמו",
    },
    "repeated": {
        "en": "{label}: {field} changed {count} times in the last hour, now {new}",
        "he": "{label}: {field}: {count} שינויים בשעה האחרונה, כעת {new}",
    },
    "change": {
        "en": "{label}: {field} {old} → {new}",
        "he": "{label}: {field}: היה {old}, כעת {new}",
    },
}
# a field's own sentence (the cluster role's owner node: "the role moved")
FIELD_MESSAGES_HE: dict[tuple[str, str], str] = {
    ("OwnerNode", "change"): "{label}: התפקיד עבר מהצומת {old} לצומת {new}",
}
FIELD_NAMES_HE: dict[str, str] = {
    "OwnerNode": "הצומת המחזיק",
    "State": "המצב",
    "state": "המצב",
    "mounted_on": "השרת המחבר",
    "role_desc": "תפקיד הרפליקה",
    "version": "הגרסה",
    "farm_id": "מזהה החווה",
    "is_home": "ביציאת הבית",
    "EnabledState": "מצב ההפעלה",  # [1.11 stage E] a Hyper-V virtual machine (Msvm_ComputerSystem)
}
_SLOTS = {
    "label": r"(?P<label>.*)",
    "field": r"(?P<field>[A-Za-z_][A-Za-z0-9_]*)",
    "count": r"(?P<count>\d+)",
    "old": r"(?P<old>.*?)",
    "new": r"(?P<new>.*)",
}


def _pattern(en: str) -> re.Pattern[str]:
    parts = re.split(r"\{(\w+)\}", en)
    out = "".join(_SLOTS[p] if i % 2 else re.escape(p) for i, p in enumerate(parts))
    return re.compile(f"^{out}$", re.DOTALL)


_PATTERNS = {kind: _pattern(t["en"]) for kind, t in MESSAGES.items()}


def message_texts(
    kind: str, label: str, field: str, old: Any, new: Any, count: int
) -> dict[str, str]:
    """`{en, he}` of one `infra_attr_change` message (`kind`: change / repeated / opening)."""
    values = {"label": label, "old": old, "new": new, "count": count}
    he = FIELD_MESSAGES_HE.get((field, kind), MESSAGES[kind]["he"])
    return {
        "en": MESSAGES[kind]["en"].format(field=field, **values)[:4000],
        "he": he.format(field=FIELD_NAMES_HE.get(field, field), **values)[:4000],
    }


def message_l10n_of(message: str) -> dict[str, str] | None:
    """`{en, he}` of a stored `infra_attr_change` message (None: not one of `MESSAGES`, e.g. cut
    at 4000 characters — the client shows `message`). `en` is the stored message itself."""
    for kind, rx in _PATTERNS.items():
        m = rx.match(message)
        if m is None:
            continue
        g = m.groupdict()
        out = message_texts(
            kind, g["label"], g["field"], g.get("old"), g["new"], int(g.get("count") or 1)
        )
        return {**out, "en": message}
    return None


@dataclass
class AttrEvent:
    instance_id: int
    key: str
    label: str
    field: str
    old: Any
    new: Any
    count: int = 1  # > 1: a collapsed episode ("changed N times")
    sensor_id: int | None = None
    opening: bool = False  # IT-X15: the event written when the collapsing starts

    def message_l10n(self) -> dict[str, str]:
        kind = "opening" if self.opening else "repeated" if self.count > 1 else "change"
        return message_texts(kind, self.label, self.field, self.old, self.new, self.count)

    def message(self) -> str:
        return self.message_l10n()["en"]


@dataclass
class _Episode:
    count: int
    last_at: float
    old: Any
    new: Any
    label: str
    instance_id: int
    sensor_id: int | None
    opened: int = COLLAPSE_AFTER + 1  # the count in the opening event

    def closing(self, tk: tuple[int, str, str]) -> AttrEvent:
        return AttrEvent(
            self.instance_id,
            tk[1],
            self.label,
            tk[2],
            self.old,
            self.new,
            self.count,
            self.sensor_id,
        )


@dataclass
class AttrTracker:
    """Debounce / collapse state of `track: event` attributes, per (set id, key, field)."""

    pending: dict[tuple[int, str, str], Any] = field(default_factory=dict)
    history: dict[tuple[int, str, str], deque[float]] = field(default_factory=dict)
    episodes: dict[tuple[int, str, str], _Episode] = field(default_factory=dict)

    def step(
        self, tk: tuple[int, str, str], stored: Any, new: Any, now: float
    ) -> tuple[bool, bool]:
        """One collection's value of a tracked attribute → (write the new value now, write an
        event for it). Unchanged → nothing; first sight of a change → pending (stored value
        kept); confirmed → written."""
        if new == stored:
            self.pending.pop(tk, None)
            return False, False
        if tk not in self.pending or self.pending[tk] != new:
            self.pending[tk] = new
            return False, False
        del self.pending[tk]
        hist = self.history.setdefault(tk, deque())
        while hist and now - hist[0] > COLLAPSE_WINDOW_S:
            hist.popleft()
        hist.append(now)
        if len(hist) > COLLAPSE_AFTER or tk in self.episodes:
            return True, False  # collapsed: counted in the episode by the caller
        return True, True

    def collapse(self, tk: tuple[int, str, str], ev: AttrEvent, now: float) -> AttrEvent | None:
        """Count a collapsed change; the change that opens an episode returns its opening
        event (written at once, so the episode is on record before anything is suppressed)."""
        ep = self.episodes.get(tk)
        if ep is None:
            ep = self.episodes[tk] = _Episode(
                COLLAPSE_AFTER + 1, now, ev.old, ev.new, ev.label, ev.instance_id, ev.sensor_id
            )
            return AttrEvent(
                ev.instance_id,
                tk[1],
                ev.label,
                tk[2],
                ev.old,
                ev.new,
                ep.count,
                ev.sensor_id,
                opening=True,
            )
        else:
            ep.count += 1
            ep.last_at = now
            ep.new = ev.new
            ep.label = ev.label
        return None

    def settled(self, set_id: int, now: float) -> list[AttrEvent]:
        """Episodes of the set quiet for the window: one "changed N times" event each."""
        out = []
        for tk, ep in list(self.episodes.items()):
            if tk[0] != set_id or now - ep.last_at < COLLAPSE_WINDOW_S:
                continue
            del self.episodes[tk]
            out.append(ep.closing(tk))
        return out

    def flush(self) -> list[AttrEvent]:
        """Graceful stop: the closing event of every open episode that suppressed a change
        (removed); an episode with nothing suppressed stays (its opening event says it all)."""
        out = []
        for tk, ep in list(self.episodes.items()):
            if ep.count > ep.opened:
                del self.episodes[tk]
                out.append(ep.closing(tk))
        return out

    def forget_set(self, set_id: int) -> None:
        for d in (self.pending, self.history, self.episodes):
            for tk in [k for k in d if k[0] == set_id]:
                del d[tk]


def refresh_plan(
    set_id: int,
    set_spec: Mapping[str, Any],
    stored: Mapping[str, StoredInstance],
    instances: list[Classified],
    now: datetime,
    sync_interval_s: int,
    tracker: AttrTracker | None = None,
) -> tuple[list[RowUpdate], list[AttrEvent]]:
    """The rows to write for one collection and the `infra_attr_change` events (see the module
    docstring). `stored`: by key. Keys not stored are left to the sync."""
    track = set(set_spec.get("track") or [])
    ts = now.timestamp()
    updates: list[RowUpdate] = []
    events: list[AttrEvent] = []
    for inst in instances:
        st = stored.get(inst.key)
        if st is None:
            continue
        new_attrs = attributes_of(set_spec, inst.row)
        if track and tracker is not None:
            for f in sorted(track):
                old_v, new_v = st.attributes.get(f), new_attrs.get(f)
                write, event = tracker.step((set_id, inst.key, f), old_v, new_v, ts)
                if not write:
                    if old_v is None:
                        new_attrs.pop(f, None)
                    else:
                        new_attrs[f] = old_v  # keep the stored value until confirmed
                    continue
                ev = AttrEvent(st.id, inst.key, inst.label, f, old_v, new_v, 1, st.sensor_id)
                if event:
                    events.append(ev)
                elif (opening := tracker.collapse((set_id, inst.key, f), ev, ts)) is not None:
                    events.append(opening)
            order = set_spec.get("attributes") or []
            new_attrs = {k: new_attrs[k] for k in order if k in new_attrs}
        stale = (now - st.last_seen).total_seconds() >= sync_interval_s
        changed = inst.label != st.label or new_attrs != st.attributes or not st.present
        if not changed and not stale:
            continue
        updates.append(
            RowUpdate(
                st.id,
                inst.label,
                new_attrs,
                True,
                None,
                now if (stale or not st.present) else st.last_seen,
                st.label,
                not st.present,
                st.sensor_id,
                changed,
            )
        )
        st.label, st.attributes = inst.label, new_attrs
        if stale or not st.present:
            st.last_seen = now
        st.present, st.missing_since = True, None
    if tracker is not None:
        events.extend(tracker.settled(set_id, ts))
    return updates, events
