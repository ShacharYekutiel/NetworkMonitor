"""[infra-F0] F0-05 instance-set sync planner (design § 3.4 rules 1–6; data-model § Sync,
normative). Pure: `plan_sync(stored, result_rows, policy, now) -> SyncPlan`; the database
executor is `netmon.infra.sets.executor`.

The rows are classified exactly as the bind preview classifies them (`plan.classify`: missing
key / duplicate / excluded dropped, instances in label order, `auto_add` match), so the
preview's counts and the first sync agree.

Rules:
1. New keys become instance rows. Those that get a sensor: the set has a `sensor:` definition,
   `auto_add` is not `off`, the row matches the (user's or template's) rules, and the set has
   room under `max_instances` (clamped by `infra_set_max_instances`; every existing instance
   sensor counts). Stored rows with `monitor = 'auto'`, no sensor and a match (after a rules
   change or a raised max) are candidates too. Candidates are served in label order; the rest
   stay rows without sensors, `capped` is set and counted ("not monitored (limit)").
2. New sensors start `unknown` (the writer gives them one interval of grace before `down`).
3. More additions than `infra_instance_event_threshold` (5) in one sync → one `infra_sync`
   event; also one when instances went missing, were paused, or the cap was hit (newly or with
   more capped than before) — never one event per instance.
4. Keys absent from the result → `present = false`, `missing_since = now`; their sensors follow
   `missing_policy` (`alert`: down "Instance no longer present"; `warning`; `pause_after_days`:
   down, then paused after `missing_days` with an `infra_sync` event). Never deleted
   automatically. A result with **zero rows** while present instances are stored is a
   collection failure (the set is left as it is, the result's `error` says so), not "all
   instances missing" — flood protection.
   [infra-S2] Exception, opted into by `purge_missing: true` on the set: a row **without a
   sensor** missing longer than `infra_inventory_removed_retention_days` is deleted
   (`purge`, counted in `last_sync_result.purged`); rows with a sensor never; nothing is
   purged from a truncated answer.
5. A changed label (written by the attribute refresh at every collection) renames the
   instance sensor only when the sensor still has the name the template gave it for the old
   label (the user did not rename it) — `sensor_name`, applied by the executor.
6. Every automatic change is audited by the executor with actor `system` (`infra_set.sync`)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from netmon.infra.sets.attrs import StoredInstance, attributes_of
from netmon.infra.sets.plan import classify

MISSING_MESSAGE = "Instance no longer present"
SENSOR_NAME_MAX = 128


@dataclass(frozen=True)
class SyncPolicy:
    has_sensor: bool
    auto_add_on: bool  # infra_instance_sets.auto_add != 'off'
    auto_add: list[list[Mapping[str, Any]]] | None  # effective rule lists
    exclude: list[Mapping[str, Any]] | None  # effective exclude rules
    max_instances: int  # already clamped by infra_set_max_instances
    missing_policy: str
    missing_days: int
    event_threshold: int = 5
    was_capped: int = 0  # the previous sync's `capped` count
    purge_after_days: int | None = None  # [infra-S2] `purge_missing`: the retention, else None
    limit_setting: str | None = None  # [infra-S5] the setting the max follows (item 20)


@dataclass
class NewInstance:
    key: str
    label: str
    attributes: dict[str, Any]
    sensor: bool


@dataclass
class SyncPlan:
    insert: list[NewInstance] = field(default_factory=list)
    sensors_for: list[int] = field(default_factory=list)  # stored ids that get a sensor now
    missing: list[int] = field(default_factory=list)  # stored ids → present = false
    pause: list[int] = field(default_factory=list)  # stored ids whose sensor is paused now
    capped: int = 0  # matching instances left without a sensor by the cap
    dropped: dict[str, int] = field(default_factory=dict)
    rows: int = 0
    whole_set_gone: bool = False
    truncated: bool = False
    purge: list[int] = field(default_factory=list)  # [infra-S2] stored ids deleted now
    purge_on: bool = False

    @property
    def added(self) -> int:
        return len(self.insert)

    @property
    def sensors_added(self) -> int:
        return sum(1 for n in self.insert if n.sensor) + len(self.sensors_for)

    def changed(self) -> bool:
        return bool(self.insert or self.sensors_for or self.missing or self.pause or self.purge)

    def result(self) -> dict[str, Any]:
        """`infra_instance_sets.last_sync_result` (`purged` only for a `purge_missing` set)."""
        out = {
            "added": self.added,
            "removed": len(self.missing),
            "paused": len(self.pause),
            "capped": self.capped,
            "sensors_added": self.sensors_added,
            "error": (
                "the query returned no rows: treated as a collection failure, no instance "
                "was marked missing"
                if self.whole_set_gone
                else "the answer was cut at infra_query_max_rows: no instance was marked missing"
                if self.truncated
                else None
            ),
        }
        if self.purge_on:
            out["purged"] = len(self.purge)
        return out


def sensor_name(set_spec: Mapping[str, Any], label: str, lang: str) -> str:
    """The instance sensor's name: the set's `sensor.name` with `{label}`."""
    name = (set_spec.get("sensor") or {}).get("name") or {}
    if isinstance(name, Mapping):
        text = str(name.get(lang) or name.get("en") or name.get("he") or "{label}")
    else:
        text = str(name or "{label}")
    return text.replace("{label}", label)[:SENSOR_NAME_MAX]


def plan_sync(
    set_spec: Mapping[str, Any],
    stored: Mapping[str, StoredInstance],
    result_rows: list[Mapping[str, Any]],
    policy: SyncPolicy,
    now: datetime,
    *,
    truncated: bool = False,
    sensor_paused: Mapping[int, bool] | None = None,
    lang: str = "en",
) -> SyncPlan:
    """See the module docstring. `stored`: by key; `truncated`: the query's answer was cut at
    `infra_query_max_rows`, so absent keys may still exist — none is marked missing;
    `sensor_paused`: sensor id → already paused (so `pause_after_days` pauses once)."""
    plan = SyncPlan(
        rows=len(result_rows), truncated=truncated, purge_on=policy.purge_after_days is not None
    )
    dropped, kept = classify(
        set_spec, result_rows, exclude=policy.exclude, auto_add=policy.auto_add, lang=lang
    )
    plan.dropped = dropped
    present_stored = [s for s in stored.values() if s.present]
    if not result_rows and present_stored:
        plan.whole_set_gone = True
        return plan
    seen = {c.key for c in kept}
    # rule 4: missing
    for st in stored.values():
        if st.key in seen or (truncated and st.present):
            continue
        if st.present:
            plan.missing.append(st.id)
            missing_since = now
        else:
            missing_since = st.missing_since or now
            if (
                policy.purge_after_days is not None
                and not truncated
                and st.sensor_id is None
                and now - missing_since > timedelta(days=policy.purge_after_days)
            ):
                plan.purge.append(st.id)  # [infra-S2] purge_missing
                continue
        if (
            policy.missing_policy == "pause_after_days"
            and st.sensor_id is not None
            and now - missing_since >= timedelta(days=policy.missing_days)
            and not (sensor_paused or {}).get(st.sensor_id, False)
        ):
            plan.pause.append(st.id)
    # rule 1: additions and sensors, in label order
    room = max(0, policy.max_instances - sum(1 for s in stored.values() if s.sensor_id))
    can_monitor = policy.has_sensor and policy.auto_add_on
    for c in kept:
        st = stored.get(c.key)
        wants = can_monitor and c.match
        if st is None:
            give = wants and room > 0
            if give:
                room -= 1
            elif wants:
                plan.capped += 1
            plan.insert.append(NewInstance(c.key, c.label, attributes_of(set_spec, c.row), give))
            continue
        if wants and st.monitor == "auto" and st.sensor_id is None:
            if room > 0:
                room -= 1
                plan.sensors_for.append(st.id)
            else:
                plan.capped += 1
    return plan


def _message(
    plan: SyncPlan, device: str, set_name: str, max_instances: int, setting: str | None = None
) -> str:
    """The `infra_sync` text (en; `infra/event_texts.py` has the en / he templates)."""
    from netmon.infra import event_texts

    parts: list[str] = []
    values: dict[str, Any] = {"device": device, "set": set_name}
    if plan.added:
        parts.append("added")
        values["added"] = plan.added
    if plan.missing:
        parts.append("missing")
        values["missing"] = len(plan.missing)
    if plan.pause:
        parts.append("paused")
        values["paused"] = len(plan.pause)
    if plan.capped:  # [infra-S5] the cap names its setting
        parts.append("capped_setting" if setting else "capped")
        values.update(capped=plan.capped, max=max_instances)
        if setting:
            values["setting"] = setting
    key = event_texts.set_sync_key(parts)
    return event_texts.render("infra_sync", key, **values)["en"][:4000]


def needs_event(plan: SyncPlan, policy: SyncPolicy) -> bool:
    """Rule 3: one event when the additions exceed the threshold, or instances went missing /
    were paused, or the cap was hit (newly, or with more capped instances than before)."""
    return (
        plan.added > policy.event_threshold
        or bool(plan.missing)
        or bool(plan.pause)
        or (plan.capped > 0 and plan.capped > policy.was_capped)
    )


def sync_message(plan: SyncPlan, policy: SyncPolicy, device: str, set_name: str) -> str | None:
    if not needs_event(plan, policy):
        return None
    return _message(plan, device, set_name, policy.max_instances, policy.limit_setting)


def missing_status(policy: str) -> tuple[str, str]:
    """The status a missing instance's sensor shows (rule 4)."""
    if policy == "warning":
        return "warning", MISSING_MESSAGE
    return "down", MISSING_MESSAGE
