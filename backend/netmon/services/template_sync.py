"""[idea-S5] Keep a device template in sync after it was applied.

A device template's `snmp_table` entries (disks, power supplies, fans, temperatures, ...) create one
sensor per row when the template is applied; a row that appears later was never monitored and a
row that disappeared stayed a sensor stuck in `down`. With "keep in sync" ON for a (device,
template), a periodic read-only plan (`templates.apply.plan_table_rows`: SNMP gets / walks only)
is compared with the device's sensors:

- **new**: a row present now, never seen by this sync, without a sensor and not ignored by the
  user -> a sensor is created exactly as the template would create it (`origin = template:<id>`)
  and marked "new" (`state.template_sync_new`) until the user acknowledges it. At most
  `template_sync_max_new` per sync (a setting; 0 = no limit); the rest are listed as capped.
- **missing**: a template sensor whose row is gone -> paused with the message "No longer present
  on the device" (`state.template_sync_missing`), never deleted; the user removes it or it comes
  back by itself when the row reappears (only a sensor this sync paused is resumed).
- A sensor the user deleted is never re-added (its key stays in `known`); a row the user excluded
  (`ignored`) is never added.
- Flood protection: a sensor is "gone" only when its table was walked in full and the walk did
  not answer its row at all. A row the walk answered but the template does not select now (value
  0 with `skip_zero`, dropped by `filters`, past `max`) is "present, not selected": never created
  by the sync, never paused. A table that fails, times out, is skipped by a `when`, is cut at the
  row ceiling or answers no rows at all is a collection failure, not "every row missing".
- [1.10.0] **Row identity by name**: a row is identified by its label (with the second label
  column, e.g. "HomeWiFi (na)") when that label is unique in its table, else by its SNMP index (no
  label, or a label several rows share). When the device renumbers its rows (a row inserted or
  removed in the middle), a template sensor whose stored label (`config.label`) is the unique
  label of another row now is re-pointed to it (its `oid` / `percent_of_oid` in our database; the
  device is only read), so it stays with its row; a row is new / a sensor gone only when the
  label really appears / disappears. A re-point onto an index another sensor keeps is not done
  (old behaviour). `known` / `ignored` keys of an earlier version (index keys) are mapped once to
  the rows' label keys at the first sync after the upgrade (`KEYS_MARK` in `known`).
- [1.10 fix] A row is also gone when a template sensor's own unique stored label is no row's label
  in a walk read in full (deleted, replaced or renamed on the device), not only when `known` had it:
  a sync turned on after the change, and an apply of the template (`templates.apply`), pause it
  too. A paused sensor of a gone row shows no number (its channels' last value is cleared).
- One `infra_sync` event per sync when it changed at least `template_sync_event_min` sensors,
  never one event per sensor (the pause / resume write no status-change event of their own);
  every automatic change is audited with actor `system`.

With sync OFF (the default; no row) the device is exactly as before: nothing is read or written.

[1.11 stage C] The record is the (device, template)'s `snmp_table` discovery rule and its objects
(`netmon.links.discovery.store`): `known` and `ignored` are read from the objects; every write
also writes the 1.10 row of `device_template_sync` exactly as 1.10 did, in the same transaction
(the 1.10 endpoints read it, and a downgrade gets it back). A pair whose rule cannot exist (its
template is unknown, or its id is taken by a service-template binding on the device) keeps the
1.10 row alone, as in 1.10.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text

from netmon.models import Device, DeviceTemplateSync, Sensor

log = logging.getLogger("netmon.template_sync")

NEW_FLAG = "template_sync_new"
MISSING_FLAG = "template_sync_missing"
MISSING_MESSAGE = "No longer present on the device"
# [1.10.0] last_result.error of a sync in which no table of the template was read
NO_ANSWER = "no_answer"
# [1.11] the item key a sensor of a link whose row is gone keeps (`_release_items`)
GONE_KEY = '["snmp_custom_gone",{}]'


def _name(template: dict[str, Any] | None, template_id: str) -> str:
    """The template's display name (events are stored in English, as every event), else its id."""
    name = (template or {}).get("name")
    if isinstance(name, dict):
        name = name.get("en")
    return str(name or template_id)


BACK_MESSAGE = "Present on the device again"
TICK_S = 60.0
# [1.10.0] in `known`: its keys are row keys (label keys); without it, index keys of an earlier
# version, mapped to the rows' label keys at the next sync
KEYS_MARK = ("#row-keys", 1)
ROW_KEY = "row"  # as netmon.templates.apply.ROW_KEY (first element of a label key)


def key_json(key: Sequence[Any]) -> list[Any]:
    return [x for x in key]


def key_of(value: Any) -> tuple[Any, ...]:
    return tuple(value) if isinstance(value, list | tuple) else (value,)


def origin(template_id: str) -> str:
    return f"template:{template_id}"


@dataclass
class Diff:
    present: int = 0
    new: list[Any] = field(default_factory=list)  # TableRow, to create
    capped: list[Any] = field(default_factory=list)  # TableRow past the cap
    missing: list[Sensor] = field(default_factory=list)  # to pause
    back: list[Sensor] = field(default_factory=list)  # paused by the sync, present again
    failed: list[str] = field(default_factory=list)  # columns not evaluated (or no rows)
    partial: list[str] = field(default_factory=list)  # columns read in part
    truncated: list[str] = field(default_factory=list)
    known_now: set[tuple[Any, ...]] = field(default_factory=set)
    # [1.10.0] (sensor, new oid, new percent_of_oid | None): the row was renumbered
    moves: list[tuple[Sensor, str, str | None]] = field(default_factory=list)
    # [1.11] the sensors whose row is gone by its label, and the label keys of sensors still held
    # by their index (their label answered nowhere, their index still answered: not decided)
    gone: set[int] = field(default_factory=set)
    unsure: set[tuple[Any, ...]] = field(default_factory=set)
    # [1.10 fix] sensors whose row is at another index now that could not follow it (`Follow`)
    stuck: list[Sensor] = field(default_factory=list)

    def changes(self) -> int:
        return len(self.new) + len(self.missing) + len(self.back) + len(self.moves)

    def summary(self) -> dict[str, Any]:
        return {
            "present": self.present,
            "new": [{"name": r.name, "key": key_json(row_key(r))} for r in self.new],
            "capped": [{"name": r.name, "key": key_json(row_key(r))} for r in self.capped],
            "missing": [{"sensor_id": s.id, "name": s.name} for s in self.missing],
            "back": [{"sensor_id": s.id, "name": s.name} for s in self.back],
            "failed_entries": list(self.failed),
            "partial_entries": list(self.partial),
            "truncated_tables": list(self.truncated),
            "repointed": [
                {
                    "sensor_id": s.id,
                    "name": s.name,
                    "from_oid": str((s.config or {}).get("oid")),
                    "to_oid": oid,
                }
                for s, oid, _pct in self.moves
            ],
            "stuck": [
                {"sensor_id": s.id, "name": s.name, "oid": str((s.config or {}).get("oid"))}
                for s in self.stuck
            ],
        }


def row_key(r: Any) -> tuple[Any, ...]:
    """[1.10.0] The key `known` / `ignored` / the preview use for a plan row."""
    return tuple(getattr(r, "row_key", None) or r.key)


def upgrade_map(plan: Any) -> dict[tuple[Any, ...], tuple[Any, ...]]:
    """[1.10.0] index key -> the label key of the row at that index now (rows keyed by label)."""
    return {tuple(r.key): rk for r in plan.rows if (rk := row_key(r)) != tuple(r.key)}


def upgrade_keys(plan: Any, keys: set[tuple[Any, ...]]) -> set[tuple[Any, ...]]:
    """[1.10.0] Index keys of an earlier version -> the label key of the row at that index now
    (one time, at the first sync after the upgrade); keys of no current row are kept."""
    by_index = upgrade_map(plan)
    return {by_index.get(k, k) for k in keys}


def row_of(oid: str, columns: Iterable[str]) -> tuple[str, str] | None:
    """(column, row suffix) of a sensor's oid under the longest of `columns`, else None."""
    oid = oid.strip(".")
    best = max((c for c in columns if oid.startswith(c + ".")), key=len, default=None)
    return None if best is None else (best, oid[len(best) + 1 :])


def _label_of(s: Sensor, column: str, suffix: str) -> tuple[str, str | None] | None:
    """(stored plain label, percent column | None) of a template table sensor, None when it has
    no usable label (empty, the row index itself, or a percent oid of another row)."""
    cfg = s.config or {}
    label = str(cfg.get("label") or "")
    if not label or label == suffix:
        return None
    pct = str(cfg.get("percent_of_oid") or "").strip(".")
    if not pct:
        return label, None
    if not pct.endswith("." + suffix):
        return None
    return label, pct[: -len(suffix) - 1]


@dataclass
class Follow:
    """[1.10.0] The template's table sensors resolved by their stored label (`follow_rows`)."""

    named: set[int] = field(default_factory=set)  # its label is the unique label of a row now
    # no row has its label now: it was a known row's, or [1.10 fix] its own unique stored label is
    # no row's label in a column read in full (`follow_rows`)
    gone: set[int] = field(default_factory=set)
    # sensor id -> (oid, percent_of_oid | None) of its row now: the device renumbered the row
    moves: dict[int, tuple[str, str | None]] = field(default_factory=dict)
    # [1.10 fix] its label is another index's now, but that index is kept by another sensor (or
    # two would move onto it): not re-pointed (old behaviour) and reported, never "all fine"
    stuck: set[int] = field(default_factory=set)
    # [1.11] the label keys of sensors still held by their index (`Diff.unsure`)
    unsure: set[tuple[Any, ...]] = field(default_factory=set)

    def identity(self, s: Any) -> tuple[Any, ...] | None:
        """The sensor's idempotency key once the moves are done."""
        from netmon.templates.apply import identity

        cfg = s.config or {}
        if s.id in self.moves:
            oid, pct = self.moves[s.id]
            cfg = {**cfg, "oid": oid, **({"percent_of_oid": pct} if pct else {})}
        return identity(s.type, cfg)


def follow_rows(
    plan: Any, sensors: Sequence[Any], ours: Sequence[Any], known: Iterable[tuple[Any, ...]] = ()
) -> Follow:
    """[1.10.0] Pure, shared by the sync (`diff`) and [1.10 fix] the apply of the template
    (`templates.apply`): which of `ours` (the template's `snmp_custom` sensors) follow a renumbered
    row by their stored label. `plan` needs `present`, `names` and `texts` (`TablePlan`);
    `sensors` are every sensor of the device (a re-point onto an index one of them keeps, or of two
    sensors onto one index, is not done: old behaviour). A sensor whose label is gone is "gone"
    when `known` (the sync's known row keys) has its row, or [1.10 fix] when its stored label is
    unique among `ours` and is no row's label in either language (`plan.labels_any`: only for a
    column whose walk and label walks were read in full): the sensor's own label tells, so an
    apply, and a sync turned on after the row vanished, find it too (`gone_by_label`).
    [1.11] A sensor of a template link (`link_id`) takes the item key of its new oid
    (`links.keys.schema1_item_key`, unique per link): a move whose new key another sensor of the
    link keeps (one that neither moves nor is gone) is not done either (`stuck`); the key of a
    gone sensor is released to the sensor that takes its index (`_move_items`). A chain of
    moves (a row inserted: each sensor onto the index the next one leaves), a swap or a cycle is
    done (`_move_items` writes it through temporary keys)."""
    from collections import Counter

    names: dict[str, dict[str, str | None]] = getattr(plan, "names", None) or {}
    texts: dict[str, dict[str, str]] = getattr(plan, "texts", None) or {}
    labels_any: dict[str, frozenset[str]] = getattr(plan, "labels_any", None) or {}
    known = set(known)
    out = Follow()
    stored: Counter[tuple[str, str | None, str]] = Counter()  # how many of ours store a label
    for s in ours:
        at = row_of(str((s.config or {}).get("oid") or ""), plan.present)
        if at is not None and (lab := _label_of(s, *at)) is not None:
            stored[(at[0], lab[1], lab[0])] += 1
    for s in ours:
        at = row_of(str((s.config or {}).get("oid") or ""), plan.present)
        if at is None or not names.get(at[0]):
            continue  # not read in full, or no row of the column has a label: by index
        column, suffix = at
        lab = _label_of(s, column, suffix)
        if lab is None:
            continue
        label, pct_col = lab
        if label in names[column]:
            target = names[column][label]
            if target is None:
                continue  # several rows have it now: by index
            out.named.add(s.id)
            if target != suffix:
                out.moves[s.id] = (f"{column}.{target}", f"{pct_col}.{target}" if pct_col else None)
        elif (ROW_KEY, column, pct_col, label) in known or (
            column in labels_any
            and stored[(column, pct_col, label)] == 1
            and gone_by_label(label, labels_any[column])
            and not _same_row(label, (texts.get(column) or {}).get(suffix, ""))
        ):
            here = (texts.get(column) or {}).get(suffix, "")
            # gone by its label only when its index is gone too or another row's label is there
            # (a row whose label is empty now stays "by index": never a flood of missing)
            if suffix not in plan.present[column] or here:
                out.gone.add(s.id)
        if label not in names[column] and s.id not in out.gone:  # [1.11] `Diff.unsure`
            out.unsure.add((ROW_KEY, column, pct_col, label))
    ident = out.identity
    mine = {s.id for s in ours}
    # [1.11] (link, item key) -> the sensor holding it
    holder = {
        (s.link_id, str(s.item_key)): s.id
        for s in sensors
        if getattr(s, "link_id", None) is not None and getattr(s, "item_key", None)
    }

    def key_held(s: Any) -> bool:
        if getattr(s, "link_id", None) is None:
            return False
        from netmon.links.keys import schema1_key_text

        k = ident(s)
        h = None if k is None else holder.get((s.link_id, schema1_key_text(k)))
        return h is not None and h != s.id and h not in out.moves and h not in out.gone

    while True:
        staying = Counter(
            ident(s) for s in sensors if s.id not in out.moves and s.id not in out.gone
        )
        targets = Counter(ident(s) for s in sensors if s.id in out.moves)
        blocked = [s.id for s in sensors if s.id in mine and s.id in out.moves
                   and (k := ident(s)) is not None
                   and (staying[k] or targets[k] > 1 or key_held(s))]  # fmt: skip
        if not blocked:
            break
        for i in blocked:
            out.moves.pop(i, None)
            out.stuck.add(i)
    return out


def gone_by_label(label: str, labels: Iterable[str]) -> bool:
    """[1.10 fix] A stored row label that no row has now: not a row's plain label in either
    language, nor one made unique from it (" #n", " · unit", `templates.apply._unique_labels`)."""
    for t in labels:
        if t and (label == t or label.startswith((f"{t[:58]} #", f"{t[:44]} · "))):
            return False
    return True


def _same_row(label: str, here: str) -> bool:
    """[1.10 fix] The label at the sensor's index is a longer or shorter form of its stored label
    (e.g. a label column added to or dropped from the template since, "Guest" / "Guest (ng)"):
    its row, by index as before, never gone by its own label."""
    return bool(here) and (here.startswith(label) or label.startswith(here))


def pause_gone(s: Any, at: str) -> None:
    """Pause a template sensor whose row is gone (the sync's own pause, `MISSING_FLAG`; never
    deleted, its history stays). [1.10 fix] Shared with the apply of the template; its channels'
    last value is cleared: a paused sensor of a gone row shows no number (its last reading may be
    of the row that took its index), the measurements are kept."""
    s.enabled = False
    s.status = "paused"
    s.status_message = MISSING_MESSAGE
    s.state = {**(s.state or {}), MISSING_FLAG: at}
    for c in s.channels or []:
        c.last_value = None


def repoint(s: Any, oid: str, pct: str | None) -> str:
    """[1.10.0] Point a template table sensor at its row's new index (in our database only; it
    keeps its id, name, history and channels). A value of another row is no baseline (the counter
    state is reset, as a PATCH of the oid); the sync's own marks stay. Returns the old oid."""
    old = str((s.config or {}).get("oid") or "")
    cfg = {**(s.config or {}), "oid": oid}
    if pct:
        cfg["percent_of_oid"] = pct
    s.config = cfg
    s.state = {k: v for k, v in (s.state or {}).items() if k.startswith("template_sync_")}
    return old


def diff(
    plan: Any,
    sensors: Iterable[Sensor],
    template_id: str,
    known: set[tuple[Any, ...]],
    ignored: set[tuple[Any, ...]],
    max_new: int,
) -> Diff:
    """Pure: the plan (`TablePlan`) against the device's sensors."""
    out = Diff(present=len(plan.rows), truncated=list(plan.truncated))
    out.failed = sorted(i for i, st in plan.entries.items() if st in ("failed", "empty"))
    out.partial = sorted(i for i, st in plan.entries.items() if st == "partial")
    texts: dict[str, dict[str, str]] = getattr(plan, "texts", None) or {}
    mine = origin(template_id)
    sensors = list(sensors)
    ours = [s for s in sensors if s.origin == mine and s.type == "snmp_custom"]
    f = follow_rows(plan, sensors, ours, known)
    named, gone, moves = f.named, f.gone, f.moves
    out.stuck = [s for s in ours if s.id in f.stuck]
    out.unsure = set(f.unsure)

    def ident(s: Sensor) -> tuple[Any, ...] | None:
        return f.identity(s)

    by_key: dict[tuple[Any, ...], Sensor] = {}
    for s in sensors:
        if s.id in gone:
            continue  # its row is gone: its old index is not its row
        k = ident(s)
        if k is not None:
            by_key.setdefault(k, s)
    for r in plan.rows:
        rk = row_key(r)
        out.known_now.add(rk)
        if r.key in by_key or rk in known or rk in ignored:
            continue
        if max_new and len(out.new) >= max_new:
            out.capped.append(r)
        else:
            out.new.append(r)
    out.gone = set(gone)
    for s in ours:
        flagged = bool((s.state or {}).get(MISSING_FLAG))
        if s.id in moves:
            oid, pct = moves[s.id]
            out.moves.append((s, oid, pct))
        if s.id in gone:
            if not flagged and s.enabled:
                out.missing.append(s)
            continue
        if s.id in named:
            # [1.10 fix] never resumed on another row's index (its re-point could not be done)
            if flagged and s.id not in f.stuck:
                out.back.append(s)
            continue
        at = row_of(str((s.config or {}).get("oid") or ""), plan.present)
        if at is None:
            continue  # its table was not read in full: never called missing, never resumed
        if at[1] in plan.present[at[0]]:  # the walk answered its row (selected or not)
            if flagged and not _other_row(s, at, texts):
                out.back.append(s)
        elif not flagged and s.enabled:
            out.missing.append(s)
    return out


def _other_row(s: Sensor, at: tuple[str, str], texts: dict[str, dict[str, str]]) -> bool:
    """[1.10.0] A paused sensor's index now holds a row with another label: not its row, never
    resumed there (a label with a " #n" / " · unit" suffix of its plain label is its row)."""
    lab = _label_of(s, at[0], at[1])
    here = (texts.get(at[0]) or {}).get(at[1], "")
    return lab is not None and bool(here) and not lab[0].startswith(here)


async def _plan(rt: Any, device_id: int, template_id: str) -> Any:
    from netmon.api.errors import ApiError
    from netmon.templates import registry
    from netmon.templates.apply import plan_table_rows

    template = registry.current().by_id.get(template_id)
    if template is None:
        raise ApiError(404, "not_found", "Template not found")
    if not any(e["kind"] == "snmp_table" for e in template["entries"]):
        raise ApiError(
            422,
            "nothing_to_sync",
            "This template has no table to keep in sync",
            [{"loc": ["path", "template_id"], "msg": "no snmp_table entry"}],
        )
    return template, await plan_table_rows(rt, device_id, template)


async def _sensors(session: Any, device_id: int) -> list[Sensor]:
    return list(
        (await session.execute(select(Sensor).where(Sensor.device_id == device_id))).scalars().all()
    )


async def _setting(session: Any, key: str) -> int:
    from netmon.services import settings as settings_svc

    return int(await settings_svc.get(session, key))


async def preview(
    rt: Any, device_id: int, template_id: str, *, removal: bool = False
) -> dict[str, Any]:
    """What the next sync would do now (nothing is written). [1.11 D3/H3] `removal` (the rule
    API's preview only; the 1.10 answer is unchanged): `due_for_removal`, the objects the sync
    would remove (`keep_days`)."""
    parent = _parent(template_id)
    if parent is not None:  # [1.11 H7]
        return await _preview_parent(rt, device_id, parent)
    _template, plan = await _plan(rt, device_id, template_id)
    extra: dict[str, Any] = {}
    async with rt.sessionmaker() as session:
        row = await session.get(DeviceTemplateSync, (device_id, template_id))
        known, ignored, _renamed = await _lists(session, device_id, template_id, row, plan)
        max_new = await _setting(session, "template_sync_max_new")
        sensors = await _sensors(session, device_id)
        d = diff(plan, sensors, template_id, known, ignored, max_new)
        if removal:
            from netmon.links.discovery import retention, store

            rule = await store.sync_rule(session, device_id, template_id)
            keep = int(rule.keep_days or 0) if rule is not None else 0
            due: list[dict[str, Any]] = []
            if keep and not no_answer(plan):
                due, _ = await _removals(session, rule, plan, d, sensors, template_id, keep,
                                         retention.now(), {s.id for s in sensors})  # fmt: skip
            extra["due_for_removal"] = len(due)
    return {"device_id": device_id, "template_id": template_id, **d.summary(), **extra}


async def _lists(
    session: Any, device_id: int, template_id: str, row: Any, plan: Any, rule: Any = None
) -> tuple[set[tuple[Any, ...]], set[tuple[Any, ...]], dict[tuple[Any, ...], tuple[Any, ...]]]:
    """[1.11 stage C] (known, ignored, renamed): from the rule's objects, else from the 1.10
    row. [1.10.0] Until the 1.10 row carries `KEYS_MARK` (written beside the objects in the same
    transaction), index keys of an earlier version are mapped to the rows' label keys, once:
    `renamed` (old key -> row key) is what the rule's objects must follow."""
    from netmon.links.discovery import store

    if rule is None:
        rule = await store.sync_rule(session, device_id, template_id)
    if rule is None:
        known, ignored = keys_of(plan, row)
        return known, ignored, {}
    known, ignored = await store.lists(session, rule.id)
    if row is not None and KEYS_MARK in {key_of(k) for k in row.known or []}:
        return known, ignored, {}
    renamed = {k: v for k, v in upgrade_map(plan).items() if k in known | ignored}
    return (
        {renamed.get(k, k) for k in known},
        {renamed.get(k, k) for k in ignored},
        renamed,
    )


async def _rule(session: Any, device_id: int, template_id: str, row: Any) -> Any:
    """[1.11 stage C] The pair's rule, created (and seeded from the 1.10 row) when missing."""
    from netmon.links.discovery import store
    from netmon.templates import registry

    return await store.ensure_sync_rule(
        session, device_id, registry.current().by_id.get(template_id), row
    )


def _found(plan: Any, d: Diff) -> Any:
    """[1.11 stage C] key -> True (selected now, or its row answered: present, not selected),
    False (its column was walked in full and no longer answers it), None (not read in full).
    [1.10.0] A label key: its label answered in its column (unique or shared now) or not; None
    when the column answered no labels, or while its sensor is still held by its index."""
    names: dict[str, dict[str, str | None]] = getattr(plan, "names", None) or {}

    def found(key: tuple[Any, ...]) -> bool | None:
        if key in d.known_now:
            return True
        if len(key) == 4 and key[0] == ROW_KEY:
            if key in d.unsure or key[1] not in plan.present or not names.get(key[1]):
                return None
            return key[3] in names[key[1]]
        if len(key) >= 2 and key[0] == "snmp_custom":
            at = row_of(str(key[1] or ""), plan.present)
            if at is not None:
                return at[1] in plan.present[at[0]]
        return None

    return found


def label_key(s: Sensor, plan: Any) -> tuple[Any, ...] | None:
    """[1.10.0] The label key a table sensor of the template was created for (its stored label),
    None when its table was not read in full or it has no usable label."""
    at = row_of(str((s.config or {}).get("oid") or ""), plan.present)
    lab = None if at is None else _label_of(s, at[0], at[1])
    return None if at is None or lab is None else (ROW_KEY, at[0], lab[1], lab[0])


def keys_of(plan: Any, row: DeviceTemplateSync | None) -> tuple[set[Any], set[Any]]:
    """(known, ignored) of the row, as row keys ([1.10.0] index keys of an earlier version are
    mapped to the rows' label keys; `KEYS_MARK` is not in the result)."""
    known = {key_of(k) for k in (row.known if row else None) or []}
    ignored = {key_of(k) for k in (row.ignored if row else None) or []}
    if KEYS_MARK not in known:
        known, ignored = upgrade_keys(plan, known), upgrade_keys(plan, ignored)
    known.discard(KEYS_MARK)
    return known, ignored


def _new_sensor(device: Device, r: Any, template_id: str, sort: int, interval: int) -> Sensor:
    from netmon.services.sensors import build_channels

    return Sensor(
        device_id=device.id,
        impact="critical",
        name=r.name,
        type=r.type,
        config=r.config,
        interval_s=int(r.interval_s or interval),
        enabled=True,
        status="unknown" if device.enabled else "paused",
        status_message="",
        state={NEW_FLAG: True},
        sort_order=sort,
        channels=build_channels(r.type, r.overrides, r.config),
        origin=origin(template_id),
    )


# ------------------------------------------------------------------ [1.11 H7] nested templates
NOT_INCLUDED = "not_included"


def _parent(template_id: str) -> dict[str, Any] | None:
    """The template when it includes others (its keep-in-sync is the parent's), else None."""
    from netmon.templates import includes, registry

    t = registry.current().by_id.get(template_id)
    return t if t is not None and includes.includes(t) else None


def has_tables(template: dict[str, Any] | None) -> bool:
    return bool(template) and any(e["kind"] == "snmp_table" for e in template["entries"])


def tree_syncable(template_id: str) -> list[str]:
    """[1.11 H7] The templates a keep-in-sync of `template_id` turns on: the template itself (a
    parent always, its row holds the tree's state) and every template of its include tree that
    has a table to keep in sync."""
    from netmon.templates import includes, registry

    by_id = registry.current().by_id
    t = by_id.get(template_id)
    if t is None:
        return []
    ids = includes.tree_ids(t, by_id)
    return [i for i in ids if i == template_id or has_tables(by_id.get(i))]


def _empty(device_id: int, template_id: str) -> dict[str, Any]:
    return {**Diff().summary(), "device_id": device_id, "template_id": template_id}


async def _preview_parent(rt: Any, device_id: int, template: dict[str, Any]) -> dict[str, Any]:
    """The preview of a parent: its own tables (if any), each included template's table preview
    (`includes`), and what the tree's changes do to the child links (`include_changes`: removed
    = paused and kept, back = resumed, new = linked by the next apply)."""
    from netmon.links import nested

    tid = str(template["id"])
    if has_tables(template):
        _t, plan = await _plan(rt, device_id, tid)
        async with rt.sessionmaker() as session:
            row = await session.get(DeviceTemplateSync, (device_id, tid))
            known, ignored, _r = await _lists(session, device_id, tid, row, plan)
            max_new = await _setting(session, "template_sync_max_new")
            d = diff(plan, await _sensors(session, device_id), tid, known, ignored, max_new)
        out = {"device_id": device_id, "template_id": tid, **d.summary()}
    else:
        out = _empty(device_id, tid)
    out["includes"] = []
    for cid in tree_syncable(tid)[1:]:
        if cid == tid:
            continue
        async with rt.sessionmaker() as session:
            paused = await nested.paused_child(session, device_id, cid)
        if paused:
            out["includes"].append({**_empty(device_id, cid), "error": NOT_INCLUDED})
            continue
        out["includes"].append(await preview(rt, device_id, cid))
    async with rt.sessionmaker() as session:
        changes = await nested.reconcile(session, rt, device_id, template, write=False)
        await session.rollback()
    out["include_changes"] = changes
    return out


async def _mark(rt: Any, device_id: int, template_id: str, result: dict[str, Any]) -> None:
    """The row (and rule) of a parent without tables of its own: its last sync and result."""
    now = datetime.now(UTC)
    async with rt.sessionmaker() as session:
        row = await session.get(DeviceTemplateSync, (device_id, template_id), with_for_update=True)
        if row is None:
            row = DeviceTemplateSync(device_id=device_id, template_id=template_id, known=[],
                                     ignored=[], enabled=False)  # fmt: skip
            session.add(row)
        row.last_sync_at = now
        row.last_result = {"at": now.isoformat(), "added": 0, "missing": 0, "back": 0,
                           "repointed": 0, "stuck": 0, "capped": 0, "present": 0,
                           "failed_entries": [], "truncated_tables": [], **result}  # fmt: skip
        rule = await _rule(session, device_id, template_id, row)
        if rule is not None:
            rule.last_sync_at, rule.last_result = row.last_sync_at, row.last_result
        await session.commit()


async def _run_parent(
    rt: Any, device_id: int, template: dict[str, Any], *, first: bool
) -> dict[str, Any]:
    """One keep-in-sync of a parent: the child links follow its include tree (a removed include:
    paused and kept), then its own tables, as a single template's. Each included template with
    tables is kept in sync by its own row (turned on with the parent's)."""
    from netmon.links import nested
    from netmon.templates.apply import device_lock

    tid = str(template["id"])
    async with device_lock(device_id):
        changes = await nested.reconcile_now(rt, device_id, template)
    counts = {"includes_paused": len(changes["removed"]), "includes_back": len(changes["back"]),
              "includes_new": len(changes["new"])}  # fmt: skip
    if has_tables(template):
        _t, plan = await _plan(rt, device_id, tid)
        async with device_lock(device_id):
            out = await _write(rt, device_id, tid, plan, first=first, template=template)
    else:
        await _mark(rt, device_id, tid, counts)
        out = {"device_id": device_id, "template_id": tid, "added": [], "missing": [],
               "back": [], "repointed": [], "stuck": [], "capped": [],
               "failed_entries": []}  # fmt: skip
    out["include_changes"] = changes
    return out


async def run(rt: Any, device_id: int, template_id: str, *, first: bool = False) -> dict[str, Any]:
    """One sync of (device, template). `first`: the sync that turns it on (the preview the user
    accepted): it adds the rows shown there and records every row as known. Serialized with
    apply-template / discovery import on the device (`device_lock`) only for the
    compare-and-write: the SNMP plan (up to the walk budget) is read before the lock, and the
    sensors are re-read under it, so an apply or import never waits for a walk."""
    from netmon.links import nested
    from netmon.templates.apply import device_lock

    parent = _parent(template_id)
    if parent is not None:  # [1.11 H7]
        return await _run_parent(rt, device_id, parent, first=first)
    async with rt.sessionmaker() as session:
        not_included = await nested.paused_child(session, device_id, template_id)
    if not_included:  # [1.11 H7] its parent no longer includes it: paused and kept, not synced
        await _mark(rt, device_id, template_id, {"error": NOT_INCLUDED})
        return {"device_id": device_id, "template_id": template_id, "error": NOT_INCLUDED,
                "added": [], "missing": [], "back": [], "repointed": [], "stuck": [],
                "capped": [], "failed_entries": []}  # fmt: skip
    template, plan = await _plan(rt, device_id, template_id)
    async with device_lock(device_id):
        return await _write(rt, device_id, template_id, plan, first=first, template=template)


def no_answer(plan: Any) -> bool:
    """[1.10.0] Not one table of the template was read (the device did not answer SNMP, every walk
    timed out or failed): the sync failed. It changes nothing (no sensor added, paused or resumed,
    `known` kept) and is recorded as a failure (`last_result.error`), never as "0 added, 0 gone"."""
    entries = getattr(plan, "entries", None) or {}
    return bool(entries) and all(st == "failed" for st in entries.values())


async def _write(
    rt: Any,
    device_id: int,
    template_id: str,
    plan: Any,
    *,
    first: bool,
    template: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from netmon.links.discovery import retention
    from netmon.services import audit
    from netmon.services import events as events_svc

    now = retention.now()
    created: list[Sensor] = []
    paused: list[int] = []
    resumed: list[int] = []
    moved: list[dict[str, Any]] = []
    events: list[Any] = []
    deleted: list[Sensor] = []
    removed: list[dict[str, Any]] = []
    async with rt.sessionmaker() as session:
        from netmon.links.discovery import store as dstore
        from netmon.services.sensors import lock_device_roots

        device = await session.get(Device, device_id)
        if device is None:
            from netmon.api.errors import not_found

            raise not_found("Device")
        # [1.11 D3/H3] the sensors keep_days may delete: their dependents locked with the roots
        pre = await dstore.sync_rule(session, device_id, template_id)
        candidates = set(await retention.candidate_sensors(session, pre and pre.id, now))
        await lock_device_roots(session, [device_id], dependents_of=candidates)
        row = await session.get(DeviceTemplateSync, (device_id, template_id), with_for_update=True)
        if row is None:
            row = DeviceTemplateSync(device_id=device_id, template_id=template_id, known=[],
                                     ignored=[], enabled=False)  # fmt: skip
            session.add(row)
        rule = await _rule(session, device_id, template_id, row)
        if no_answer(plan):
            row.last_sync_at = now
            failed = sorted((plan.entries or {}).keys())
            row.last_result = {"at": now.isoformat(), "error": NO_ANSWER, "failed_entries": failed}
            if rule is not None:
                rule.last_sync_at, rule.last_result = row.last_sync_at, row.last_result
            await session.commit()
            return {"device_id": device_id, "template_id": template_id, "error": NO_ANSWER,
                    "added": [], "missing": [], "back": [], "repointed": [], "stuck": [],
                    "capped": [], "failed_entries": failed}  # fmt: skip
        upgraded = KEYS_MARK not in {key_of(k) for k in row.known or []}
        known, ignored, renamed = await _lists(session, device_id, template_id, row, plan, rule)
        if upgraded:
            row.ignored = [key_json(k) for k in sorted(ignored, key=repr)]
        if renamed and rule is not None:  # [1.10.0] in 1.11: the rule's objects follow the keys
            await dstore.rename_keys(session, rule.id, renamed)
        max_new = await _setting(session, "template_sync_max_new")
        sensors = await _sensors(session, device_id)
        d = diff(plan, sensors, template_id, known, ignored, max_new)
        keep = int(rule.keep_days or 0) if rule is not None and row.enabled else 0
        if keep:  # [1.11 D3/H3] gone past keep_days, confirmed gone by this walk
            removed, deleted = await _removals(session, rule, plan, d, sensors, template_id,
                                               keep, now, candidates)  # fmt: skip
            gone_ids = {s.id for s in deleted}
            await retention.lock_sensors(session, gone_ids)
            d.missing = [s for s in d.missing if s.id not in gone_ids]
            d.back = [s for s in d.back if s.id not in gone_ids]
            d.moves = [m for m in d.moves if m[0].id not in gone_ids]
            sensors = [s for s in sensors if s.id not in gone_ids]
            known -= {tuple(x["key"]) for x in removed}
        old_oids = {s.id: str((s.config or {}).get("oid") or "") for s, _o, _p in d.moves}
        sort = max((s.sort_order for s in sensors), default=-1) + 1
        interval = await _setting(session, "default_interval_s")
        for r in d.new:
            s = _new_sensor(device, r, template_id, sort, interval)
            sort += 1
            session.add(s)
            created.append(s)
        for s, oid, pct in d.moves:  # [1.10.0] the device renumbered the row: follow it
            repoint(s, oid, pct)
            moved.append({"sensor_id": s.id, "name": s.name, "from_oid": old_oids[s.id],
                          "to_oid": oid})  # fmt: skip
        # [1.11 x 1.10 fix] a sensor whose row is gone gives up the item key of its oid first: a
        # sensor that follows its row onto that index, or a new row's sensor there, takes it
        missing_ids = {s.id for s in d.missing}
        await _release_items(session, [s for s in sensors if s.id in d.gone or s.id in missing_ids])
        await _move_items(session, [s for s, _o, _p in d.moves])
        await _restore_items(session, [s for s in d.back if s.id not in {m[0].id for m in d.moves}])
        if created:  # [1.11] dual-write: the sensors belong to the device's link of the template
            from netmon.links.schema1 import attach as attach_link
            from netmon.templates import registry

            tpl = template or registry.current().by_id.get(template_id)
            await attach_link(session, device_id, tpl, created)
        for s in d.missing:
            pause_gone(s, now.isoformat())
            paused.append(s.id)
        for s in d.back:
            state = dict(s.state or {})
            state.pop(MISSING_FLAG, None)
            s.state = state
            s.enabled = True
            s.status = "unknown" if device.enabled else "paused"
            s.status_message = BACK_MESSAGE
            resumed.append(s.id)
        # known: every row seen now and every sensor created (a sensor the user deletes later
        # is never re-added); capped rows stay unknown so a later sync (or a raised cap) adds them
        added_keys = {row_key(r) for r in d.new}
        capped_keys = {row_key(r) for r in d.capped}
        known |= (d.known_now - capped_keys) | added_keys
        row.known = [key_json(KEYS_MARK)] + [key_json(k) for k in sorted(known, key=repr)]
        row.last_sync_at = now
        summary = d.summary()
        row.last_result = {
            "at": now.isoformat(),
            "added": len(created),
            "missing": len(paused),
            "back": len(resumed),
            "repointed": len(moved),
            "stuck": len(d.stuck),
            "capped": len(d.capped),
            "present": d.present,
            "failed_entries": summary["failed_entries"],
            "truncated_tables": summary["truncated_tables"],
            **({"removed": len(removed)} if keep else {}),  # [1.11 D3/H3]
        }
        await retention.delete_sensors(session, rt, deleted)
        await session.flush()
        if rule is not None:  # [1.11 stage C] the rule and its objects, beside the 1.10 row
            from netmon.links.discovery import store
            from netmon.templates.apply import identity

            # [1.10.0] the objects follow the row keys: a sensor by its identity, the row key of
            # the plan row of that identity, and the label key it was created for
            row_keys = {tuple(r.key): row_key(r) for r in plan.rows}
            by_key: dict[tuple[Any, ...], Sensor] = {}
            for s in [*sensors, *created]:
                if s.origin != origin(template_id):
                    continue
                k = identity(s.type, s.config or {})
                if k and s.id not in d.gone:
                    by_key.setdefault(k, s)
                    if k in row_keys:
                        by_key.setdefault(row_keys[k], s)
                if lk := label_key(s, plan):
                    by_key.setdefault(lk, s)
            await store.reconcile(session, rule.id, known, ignored, now,
                                  found=_found(plan, d),
                                  labels={row_key(r): r.name for r in plan.rows},
                                  sensors=by_key)  # fmt: skip
            rule.auto_add = "rules" if row.enabled else "off"
            rule.last_sync_at, rule.last_result = row.last_sync_at, row.last_result
            rule.capped = bool(d.capped)
        if removed:  # [1.11 D3/H3] one event per sync that removed something
            events.append(
                await events_svc.add_event(
                    session,
                    "infra_sync",
                    retention.message(
                        "snmp_table",
                        _name(template, template_id),
                        device.name,
                        len(removed),
                        keep,
                        len(deleted),
                    ),  # fmt: skip
                    device_id=device.id,
                    device_name=device.name,
                    group_id=device.group_id,
                )
            )
        changes = d.changes()
        event_min = await _setting(session, "template_sync_event_min")
        if changes and changes >= event_min and not first:
            parts = []
            if created:
                parts.append(f"{len(created)} added")
            if paused:
                parts.append(f"{len(paused)} no longer present (paused)")
            if resumed:
                parts.append(f"{len(resumed)} present again")
            if moved:
                more = ", ..." if len(moved) > 10 else ""
                shown = ", ".join(m["name"] for m in moved[:10]) + more
                parts.append(f"{len(moved)} followed their renumbered row ({shown})")
            events.append(
                await events_svc.add_event(
                    session,
                    "infra_sync",
                    f"Template {_name(template, template_id)} on {device.name}: {', '.join(parts)}"[
                        :4000
                    ],
                    device_id=device.id,
                    device_name=device.name,
                    group_id=device.group_id,
                )
            )
        if changes or removed:
            ctx = audit.AuditCtx.system(rt)
            await audit.record(
                session,
                ctx,
                "device.template_sync",
                audit.entity("device", device.id, device.name, device_id=device.id),
                {
                    "template_id": [None, template_id],
                    "added": [None, [f"{s.name} (#{s.id})" for s in created]],
                    "paused": [None, paused],
                    "resumed": [None, resumed],
                    **(
                        {
                            "repointed": [
                                None,
                                [
                                    f"{m['name']} (#{m['sensor_id']}): {m['from_oid']} -> "
                                    f"{m['to_oid']}"
                                    for m in moved
                                ],
                            ]
                        }
                        if moved
                        else {}
                    ),
                    "capped": [None, len(d.capped)],
                    **(
                        {
                            "removed": [
                                None,
                                [
                                    f"{x['name']} (#{x['sensor_id']})"
                                    if x["sensor_id"]
                                    else x["name"]
                                    for x in removed
                                ],
                            ]
                        }
                        if removed
                        else {}
                    ),  # fmt: skip
                },
            )
        await session.commit()
        result = {
            "device_id": device_id,
            "template_id": template_id,
            "added": [{"sensor_id": s.id, "name": s.name} for s in created],
            "missing": [{"sensor_id": i} for i in paused],
            "back": [{"sensor_id": i} for i in resumed],
            "repointed": moved,
            "stuck": summary["stuck"],
            "capped": summary["capped"],
            "failed_entries": summary["failed_entries"],
            **({"removed": removed} if keep else {}),  # [1.11 D3/H3]
        }
    await retention.after_commit(rt, [device_id], [s.id for s in deleted])
    if rt.scheduler:
        for s in created:
            await rt.scheduler.upsert(s.id)
        for i in resumed:
            await rt.scheduler.upsert(i)
        for m in moved:
            await rt.scheduler.upsert(m["sensor_id"])
        for i in paused:
            rt.scheduler.remove(i)
    if created or paused or resumed or moved or removed:
        rt.config_changed("device", device_id, "updated")
    if events:
        events_svc.published(rt, events)
    return result


async def _move_items(session: Any, sensors: list[Any], *, take: bool = True) -> None:
    """[1.11] A re-pointed sensor of the link takes the item key of its new oid. Two steps
    through a temporary key, so a swap of two rows (or a chain: a row inserted in the middle,
    a cycle) never meets the unique key halfway. `take` (the sync): a sensor paused as gone that
    still holds a new key gives it up; [1.10 fix] the apply passes False (nothing of another
    sensor is taken: a key held now fails on the unique index, the caller's savepoint decides)."""
    from netmon.links import keys

    linked = [s for s in sensors if s.link_id is not None]
    if not linked:
        return
    want = {s.id: keys.schema1_item_key(s.type, s.config or {}) for s in linked}
    # a sensor whose row is gone (paused) may still hold the item of the new oid: its row is not
    # that item any more, it keeps a key of its own (it takes its item again if its row returns)
    held = (
        (
            await session.execute(
                select(Sensor).where(
                    Sensor.link_id.in_({s.link_id for s in linked}),
                    Sensor.item_key.in_([k for k in want.values() if k]),
                    Sensor.id.not_in(list(want)),
                )
            )
        ).scalars()
        if take
        else []
    )
    for s in held:
        s.item_key = GONE_KEY.format(s.id)
    for s in linked:
        s.item_key = f'["snmp_custom_moving",{s.id}]'
    await session.flush()
    for s in linked:
        s.item_key = want[s.id]
    await session.flush()


async def _release_items(session: Any, sensors: list[Any]) -> list[int]:
    """[1.11 x 1.10 fix] Sensors of the link whose row is gone (paused as gone, or gone by their
    label) give up the item key of their oid: they keep a key of their own (`GONE_KEY`), so the
    index's key is free for the sensor that follows its row there or for a new row's sensor;
    `_restore_items` gives it back when the row returns. Returns the ids changed."""
    out: list[int] = []
    for s in sensors:
        if s.link_id is None or str(s.item_key or "").startswith('["snmp_custom_gone",'):
            continue
        s.item_key = GONE_KEY.format(s.id)
        out.append(s.id)
    if out:
        await session.flush()
    return out


async def _restore_items(session: Any, sensors: list[Sensor]) -> None:
    """[1.11] A sensor present again takes back the item `_move_items` took from it, unless
    another sensor of the link holds it now."""
    from netmon.links import keys

    for s in sensors:
        if s.link_id is None or not str(s.item_key or "").startswith('["snmp_custom_gone",'):
            continue
        k = keys.schema1_item_key(s.type, s.config or {})
        taken = (
            await session.execute(
                select(Sensor.id).where(Sensor.link_id == s.link_id, Sensor.item_key == k)
            )
        ).first()
        if k is not None and taken is None:
            s.item_key = k
            await session.flush()


async def _removals(
    session: Any,
    rule: Any,
    plan: Any,
    d: Diff,
    sensors: list[Sensor],
    template_id: str,
    keep: int,
    now: datetime,
    candidates: set[int],
) -> tuple[list[dict[str, Any]], list[Sensor]]:
    """[1.11 D3/H3] The rule's objects this sync removes (gone past `keep_days` and confirmed
    gone by this walk: their column read in full without them), and our sensors of them (the
    template's, locked with the roots). Objects first: `[{key, name, sensor_id}]`."""
    from netmon.links.discovery import retention, store
    from netmon.models.links import DiscoveredObject

    found = _found(plan, d)
    by_id = {s.id: s for s in sensors}
    mine = origin(template_id)
    removed: list[dict[str, Any]] = []
    deleted: list[Sensor] = []
    rows = await session.execute(
        select(DiscoveredObject).where(DiscoveredObject.rule_id == rule.id)
    )
    for o in rows.scalars():
        k = store.key_tuple(o.key)
        if not retention.removable(o, keep, now) or found(k) is not False:
            continue
        s = by_id.get(o.sensor_id) if o.sensor_id is not None else None
        if s is not None and (s.id not in candidates or s.origin != mine):
            if s.id not in candidates:
                continue  # not locked with the roots: a later sync
            s = None  # not the template's sensor: kept
        removed.append({"key": list(k), "name": o.label, "sensor_id": s.id if s else None})
        if s is not None:
            deleted.append(s)
    return removed, deleted


async def set_enabled(
    rt: Any, device_id: int, template_id: str, enabled: bool, ignored: list[Any] | None
) -> None:
    async with rt.sessionmaker() as session:
        row = await session.get(DeviceTemplateSync, (device_id, template_id), with_for_update=True)
        if row is None:
            row = DeviceTemplateSync(device_id=device_id, template_id=template_id, known=[],
                                     ignored=[], enabled=enabled)  # fmt: skip
            session.add(row)
        row.enabled = enabled
        if ignored is not None:
            row.ignored = [key_json(key_of(k)) for k in ignored]
        rule = await _rule(session, device_id, template_id, row)
        if rule is not None:  # [1.11 stage C] the rule and its objects, beside the 1.10 row
            from netmon.links.discovery import store

            known, was_ignored = await store.lists(session, rule.id)
            now_ignored = {key_of(k) for k in row.ignored or []}
            if now_ignored != was_ignored:
                await store.reconcile(session, rule.id, known, now_ignored, datetime.now(UTC))
            rule.auto_add = "rules" if enabled else "off"
        await session.commit()


async def acknowledge(rt: Any, device_id: int, template_id: str) -> int:
    """Clear the "new" marks of the template's sensors on the device ([1.11 H7] a parent: of
    every template of its tree)."""
    n = 0
    mine = {origin(t) for t in tree_syncable(template_id)} | {origin(template_id)}
    async with rt.sessionmaker() as session:
        for s in await _sensors(session, device_id):
            if s.origin in mine and (s.state or {}).get(NEW_FLAG):
                state = dict(s.state)
                state.pop(NEW_FLAG, None)
                s.state = state
                n += 1
        await session.commit()
    if n:
        rt.config_changed("device", device_id, "updated")
    return n


async def applied_templates(session: Any, device_id: int) -> list[str]:
    """Templates the device's sensors came from (`origin = template:<id>`)."""
    rows = (
        await session.execute(
            text(
                "SELECT DISTINCT substr(origin, 10) FROM sensors WHERE device_id = :d "
                "AND origin LIKE 'template:%' ORDER BY 1"
            ),
            {"d": device_id},
        )
    ).scalars()
    return [str(r) for r in rows]


# [1.11 stage C] the pairs due: from their rule (on, last sync), and the 1.10 rows that have no
# rule (a pair whose rule cannot exist) as in 1.10; the same order and page as 1.10
DUE_SQL = """
SELECT device_id, template_id FROM (
    SELECT b.device_id, b.template_id, r.last_sync_at
    FROM discovery_rules r JOIN template_bindings b ON b.id = r.link_id AND b.schema = 1
    JOIN devices d ON d.id = b.device_id
    WHERE r.kind = 'snmp_table' AND r.legacy_source = 'template_sync' AND r.auto_add = 'rules'
      AND d.enabled AND b.state <> 'paused'  -- [1.11 H7] a paused link never syncs
      AND (r.last_sync_at IS NULL OR r.last_sync_at <= :t)
    UNION ALL
    SELECT s.device_id, s.template_id, s.last_sync_at FROM device_template_sync s
    JOIN devices d ON d.id = s.device_id
    WHERE s.enabled AND d.enabled AND (s.last_sync_at IS NULL OR s.last_sync_at <= :t)
      AND NOT EXISTS (
          SELECT 1 FROM template_bindings b JOIN discovery_rules r ON r.link_id = b.id
          WHERE b.device_id = s.device_id AND b.template_id = s.template_id AND b.schema = 1
            AND b.instance_key = '' AND r.item_key = 'snmp_table')
) x ORDER BY last_sync_at NULLS FIRST, device_id, template_id LIMIT 50
"""


async def due(session: Any, now: datetime, interval_min: int) -> list[tuple[int, str]]:
    rows = (
        await session.execute(text(DUE_SQL), {"t": now - timedelta(minutes=interval_min)})
    ).all()
    return [(int(r[0]), str(r[1])) for r in rows]


class TemplateSyncRunner:
    """Runtime component: every TICK_S, the (device, template) pairs due by
    `template_sync_interval_min`, one at a time. No feature of its own (a pair syncs only once a
    user turned it on)."""

    features: tuple[str, ...] = ()

    def __init__(self, rt: Any) -> None:
        self.rt = rt
        self._task: Any = None

    async def start(self, snapshot: dict[str, bool]) -> None:
        import asyncio

        self._task = asyncio.create_task(self._loop())

    async def feature_changed(self, name: str, on: bool) -> None:
        return None

    async def stop(self) -> None:
        import asyncio
        import contextlib

        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    async def tick(self) -> int:
        async with self.rt.sessionmaker() as session:
            interval = await _setting(session, "template_sync_interval_min")
            pairs = await due(session, datetime.now(UTC), interval)
        for device_id, template_id in pairs:
            try:
                await run(self.rt, device_id, template_id)
            except Exception as exc:  # noqa: BLE001 - one pair never stops the others
                log.warning("template sync %s on device %s failed: %s", template_id, device_id,
                            type(exc).__name__)  # fmt: skip
                async with self.rt.sessionmaker() as session:
                    row = await session.get(DeviceTemplateSync, (device_id, template_id))
                    if row is not None:
                        row.last_sync_at = datetime.now(UTC)
                        row.last_result = {"at": row.last_sync_at.isoformat(),
                                           "error": type(exc).__name__}  # fmt: skip
                    from netmon.links.discovery import store

                    rule = await store.sync_rule(session, device_id, template_id)
                    if rule is not None:  # [1.11 stage C] the rule beside the 1.10 row
                        at = datetime.now(UTC)
                        rule.last_sync_at = row.last_sync_at if row is not None else at
                        rule.last_result = (
                            row.last_result
                            if row is not None
                            else {"at": at.isoformat(), "error": type(exc).__name__}
                        )
                    await session.commit()
        # [1.11 stage C] then the interface discovery rules due (the same interval setting)
        from netmon.links.discovery import runner

        return len(pairs) + await runner.tick(self.rt, interval)

    async def _loop(self) -> None:
        import asyncio

        while True:
            await asyncio.sleep(TICK_S)
            try:
                await self.tick()
            except Exception:  # noqa: BLE001
                log.exception("template sync tick failed")
