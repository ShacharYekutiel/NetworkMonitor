"""Apply a device template: create the missing sensors (idempotent).

Shared by `POST /api/devices/{id}/apply-template` and the discovery importer."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from netmon.api.errors import ApiError
from netmon.models import Device, Sensor
from netmon.poller.processor import execute_check
from netmon.poller.sensor_types import (
    get_type,
    validate_channel_overrides,
    validate_config,
)
from netmon.poller.snmp_client import (
    SnmpError,
    as_text,
    snmp_get_typed,
    snmp_walk,
    walk_to_index,
)
from netmon.poller.types import CheckContext
from netmon.services import ceilings
from netmon.services import settings as settings_svc
from netmon.services.sensors import build_channels, effective_credentials
from netmon.services.snmp_enum import enumerate_interfaces

if TYPE_CHECKING:
    from netmon.runtime import Runtime

log = logging.getLogger("netmon.templates")

BUDGET_S = 120.0
PROBES_PER_DEVICE = 4
# [next] the default of the setting `snmp_template_table_max_rows` (services.ceilings)
MAX_TABLE_ROWS = 1000


def identity(type_: str, config: dict[str, Any]) -> tuple[Any, ...] | None:
    """The idempotency key of a sensor (docs/data-model.md "Idempotency")."""
    if type_ in ("ping", "snmp_system", "snmp_cpu", "snmp_memory"):
        return (type_,)
    if type_ == "snmp_interface":
        try:
            return (type_, int(config.get("if_index")))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
    if type_ == "snmp_disk":
        return (type_, config.get("storage_descr"))
    if type_ == "snmp_custom":
        # [2b-1] percent_of_oid is part of the identity: the HPE templates read the same
        # column as a percentage (PoE usage) and as a plain value (PoE power)
        pct = str(config.get("percent_of_oid") or "").lstrip(".") or None
        return (type_, str(config.get("oid") or "").lstrip("."), pct)
    if type_ == "snmp_walk_count":  # [2b-2]
        cv = config.get("count_values")
        values = tuple(sorted(cv)) if isinstance(cv, list) else None
        return (type_, str(config.get("oid") or "").lstrip("."), values)
    if type_ == "http":
        return (type_, config.get("url"))
    if type_ == "tcp_port":
        return (type_, config.get("port"))
    if type_ == "dns":
        return (type_, config.get("query_name"), config.get("record_type"))
    return None


def _follow_ports(ctx: _Ctx, items: list[dict[str, Any]]) -> None:
    """[1.10 fix] An interface sensor "exists" for the port it follows by name (the device may
    have renumbered its interfaces since the sensor's last poll; services.if_identity): its
    idempotency key and the unselected-sensor removal use that ifIndex."""
    from netmon.services.if_identity import target_index

    names = {int(it["if_index"]): (it.get("name") or "", it.get("descr") or "") for it in items}
    ctx.iface_names = names
    ctx.existing -= {k for k in ctx.existing if k and k[0] == "snmp_interface"}
    for sid, cfg in ctx.ifaces:
        idx = target_index(cfg, names)
        if idx is not None:
            ctx.iface_target[sid] = idx
            ctx.existing.add(("snmp_interface", idx))


@dataclass
class _Candidate:
    type: str
    name: str
    config: dict[str, Any]
    overrides: dict[str, dict[str, float | None]]
    interval_s: int | None
    probe: bool
    skip: dict[str, Any] | None = None  # set when the candidate turned into a skip
    probe_result: Any = None
    when: list[dict[str, Any]] = field(default_factory=list)  # [2b-2]
    impact: str = "critical"  # [1.3]
    expect: dict[str, Any] | None = None  # [1.3] expect_from_probe


@dataclass
class _Slot:
    """One output position (entries keep their order in created/skipped)."""

    candidate: _Candidate | None = None
    skip: dict[str, Any] | None = None


@dataclass
class _RowSensor:
    """[1.10 fix] What `_follow_rows` reads of a device sensor (a copy: nothing is written before
    the apply's write transaction)."""

    id: int
    type: str
    name: str
    origin: str | None
    config: dict[str, Any]
    edits: tuple[Any, ...]  # the fields a user can change (`_edits`), to tell an untouched copy
    # [1.10 fix] paused by the keep-in-sync or an apply because its row is gone (the sync's mark,
    # `template_sync.MISSING_FLAG`): only such a pause is undone when its row is back
    missing: bool = False
    enabled: bool = True
    # [1.11] its template link and item key (`template_sync.follow_rows`: a move onto a key
    # another sensor of the link keeps is not done; a gone sensor gives its key up)
    link_id: int | None = None
    item_key: str | None = None

    @classmethod
    def of(cls, s: Sensor) -> _RowSensor:
        from netmon.services.template_sync import MISSING_FLAG

        return cls(s.id, s.type, s.name, s.origin, dict(s.config or {}), _edits(s),
                   bool((s.state or {}).get(MISSING_FLAG)), bool(s.enabled), s.link_id,
                   s.item_key)  # fmt: skip


def _edits(s: Any) -> tuple[Any, ...]:
    """[1.10 fix] The user-editable fields of a sensor besides name and config (as compared with
    what the template creates, `_untouched`)."""
    chans = tuple(
        sorted(
            (c.key, c.unit, c.warning_min, c.warning_max, c.down_min, c.down_max)
            for c in s.channels or []
        )
    )
    return (
        int(s.interval_s),
        bool(s.enabled),
        s.impact or "critical",
        s.severity_down,
        s.severity_warning,
        s.noise_debounce or "inherit",
        s.noise_flap or "inherit",
        s.noise_debounce_polls,
        s.noise_debounce_min_s,
        s.ack_at is not None,
        chans,
    )


@dataclass
class _Ctx:
    host: str
    creds: dict[str, Any]
    lang: str
    existing: set[tuple[Any, ...]]
    deadline: float
    probe_sem: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(4))
    # identity -> (sensor id, name) of the device's sensors, to repair ambiguous names
    existing_names: dict[tuple[Any, ...], tuple[int, str]] = field(default_factory=dict)
    renames: list[tuple[int, str, str]] = field(default_factory=list)
    entity: dict[str, str] | None = None  # entPhysicalIndex -> stack unit label (cached)
    selection: Any = None  # [1.3] templates.selection.Selection
    # [1.10 fix] (sensor id, config) of the device's interface sensors and, once the interfaces
    # were walked, the ifIndex each one follows (services.if_identity)
    ifaces: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    iface_target: dict[int, int] = field(default_factory=dict)
    iface_names: dict[int, tuple[str, str]] = field(default_factory=dict)  # [1.11] the walk
    # [next] rows read per table column (setting snmp_template_table_max_rows) and the
    # columns that had more (ApplyTemplateResult.truncated_tables)
    table_max_rows: int = MAX_TABLE_ROWS
    truncated: list[str] = field(default_factory=list)
    # [idea-S5] when set (the read-only `plan_table_rows` only): walked column -> every row
    # suffix the walk answered, before `skip_zero`, `filters` and `max`
    walked: dict[str, set[str]] | None = None
    # [1.10.0] with `walked`: walked column -> row suffix -> the row's plain label (as
    # `_row_text`, "" when the row has none), for every row the walk answered
    row_texts: dict[str, dict[str, str]] | None = None
    # [1.10 fix] with `walked`: walked column -> every row's plain label in either language
    # (`_labels_any`), None when a row's label cannot tell that the row is gone
    row_labels_any: dict[str, frozenset[str] | None] | None = None
    # [1.10 fix] apply only (None in `plan_table_rows`): the template's table sensors follow their
    # row by label (`_follow_rows`). Every sensor of the device as `_RowSensor` (oids as moved so
    # far), the template id, the re-points (sensor id -> (from oid, oid, percent_of_oid | None)),
    # the duplicates to remove (sensor id -> the older sensor kept) and the default interval
    row_sensors: list[_RowSensor] | None = None
    template_id: str = ""
    row_moves: dict[int, tuple[str, str, str | None]] = field(default_factory=dict)
    row_dups: dict[int, int] = field(default_factory=dict)
    row_dup_seen: dict[int, _RowSensor] = field(default_factory=dict)  # each as read
    default_interval: int = 60
    # sensor ids another row refers to (a dependency, an alert rule scope, ...): never removed
    row_refs: set[int] = field(default_factory=set)
    # [1.11] the id of this (device, template)'s keep-in-sync rule (its objects are not a
    # reference, `_referenced`), None without one
    row_rule: int | None = None
    row_reports: list[dict[str, Any]] = field(default_factory=list)  # skipped entries to add
    # [1.10 fix] sensor id -> its oid as read: its row is gone, paused as the sync pauses it
    # (`row_pause`); its row is back, the pause of the sync / an apply is undone (`row_back`)
    row_pause: dict[int, str] = field(default_factory=dict)
    row_back: dict[int, str] = field(default_factory=dict)
    # [1.11] sensor id -> its oid as read: a gone sensor of a template link that still holds the
    # item key of its oid (`template_sync._release_items`)
    row_release: dict[int, str] = field(default_factory=dict)


def _l10n(name: Any, lang: str) -> str:
    if isinstance(name, dict):
        return str(name.get(lang) or name.get("en") or "")
    return str(name or "")


def _skip(name: str, type_: str, reason: str, message: str = "") -> dict[str, Any]:
    return {"name": name[:128], "type": type_, "reason": reason, "message": message}


def _remaining(ctx: _Ctx) -> float:
    return ctx.deadline - asyncio.get_running_loop().time()


ENT_SENSOR_SCALE = "1.3.6.1.2.1.99.1.1.1.2"  # entPhySensorScale (EntitySensorDataScale)
ENT_SENSOR_PRECISION = "1.3.6.1.2.1.99.1.1.1.3"  # entPhySensorPrecision (-8..9)


def entity_sensor_multiplier(scale: Any, precision: Any) -> float:
    """Factor turning an entPhySensorValue into base units: scale units(9) = 10^0, each step
    10^3 (milli(8) = 10^-3, kilo(10) = 10^3); precision p = p decimal places (10^-p).
    Unreadable or out-of-range values count as units / 0."""
    try:
        sc = int(scale)
    except (TypeError, ValueError):
        sc = 9
    try:
        pr = int(precision)
    except (TypeError, ValueError):
        pr = 0
    if not 1 <= sc <= 17:
        sc = 9
    if not -8 <= pr <= 9:
        pr = 0
    return 10.0 ** (3 * (sc - 9) - pr)


async def _walk_column(rt: Runtime, ctx: _Ctx, oid: str) -> dict[str, Any]:
    async with rt.semaphore:
        rows = await asyncio.wait_for(
            snmp_walk(ctx.host, ctx.creds, oid, max_rows=ctx.table_max_rows),
            max(1.0, _remaining(ctx)),
        )
    if getattr(rows, "truncated", False) and oid not in ctx.truncated:
        ctx.truncated.append(oid)
    return walk_to_index(rows, oid)


def _suffix_key(s: str) -> tuple[int, ...]:
    try:
        return tuple(int(p) for p in s.split("."))
    except ValueError:
        return (1 << 30,)


def _sensor_candidate(entry: dict[str, Any], ctx: _Ctx) -> _Slot:
    type_ = entry["type"]
    name = _l10n(entry["name"], ctx.lang)[:128]
    cfg = validate_config(type_, dict(entry.get("config") or {}))
    if identity(type_, cfg) in ctx.existing:
        return _Slot(skip=_skip(name, type_, "exists"))
    overrides = validate_channel_overrides(type_, entry.get("channels") or [])
    return _Slot(
        candidate=_Candidate(
            type_,
            name,
            cfg,
            overrides,
            entry.get("interval_s"),
            bool(entry.get("probe")),
            when=list(entry.get("when") or []),
            expect=entry.get("expect_from_probe"),
        )
    )


async def _interface_slots(rt: Runtime, entry: dict[str, Any], ctx: _Ctx) -> list[_Slot]:
    """[1.3] The interfaces of one `snmp_interfaces` entry chosen by `ctx.selection`
    ("important" / "all": entry filters + oper_up_only + max; an ifIndex list: the type / name
    filters only; "none": nothing)."""
    from netmon.templates.selection import Selection, entry_passes

    sel: Selection = ctx.selection or Selection("all")
    if sel.mode == "none":
        return []
    label = "Interfaces" if ctx.lang != "he" else "ממשקים"
    try:
        async with rt.semaphore:
            items = await asyncio.wait_for(
                enumerate_interfaces(ctx.host, ctx.creds), max(1.0, _remaining(ctx))
            )
    except TimeoutError:
        return [_Slot(skip=_skip(label, "snmp_interface", "probe_failed", "Timed out"))]
    except SnmpError as exc:
        return [_Slot(skip=_skip(label, "snmp_interface", "snmp_error", str(exc)))]
    if not items:
        return [_Slot(skip=_skip(label, "snmp_interface", "no_rows", "No interfaces found"))]
    overrides = validate_channel_overrides("snmp_interface", entry.get("channels") or [])
    by_index = {int(it["if_index"]): it for it in items}
    _follow_ports(ctx, items)
    passing = [it for it in sorted(items, key=lambda x: x["if_index"]) if entry_passes(entry, it)]
    if sel.selected is not None and not isinstance(sel.mode, list):
        if sel.mode == "important" and not sel.legacy():
            sel.selected |= {int(it["if_index"]) for it in passing if sel.is_important(it)[0]}
        else:
            sel.selected |= {int(it["if_index"]) for it in passing}

    def candidate(it: dict[str, Any]) -> _Slot:
        if_name = (it.get("name") or it.get("descr") or f"Interface {it['if_index']}")[:128]
        cfg = validate_config("snmp_interface", {"if_index": it["if_index"], "if_name": if_name})
        if identity("snmp_interface", cfg) in ctx.existing:
            return _Slot(skip=_skip(if_name, "snmp_interface", "exists"))
        impact = "critical"
        if sel.importance is not None:
            impact = "critical" if sel.is_important(it)[0] else "warning"
        return _Slot(
            candidate=_Candidate(
                "snmp_interface", if_name, cfg, overrides, None, False, impact=impact
            )
        )

    if isinstance(sel.mode, list):  # explicit ifIndexes: no oper_up_only / max
        slots = []
        for idx in sel.mode:
            it = by_index.get(idx)
            if it is None:
                slots.append(
                    _Slot(
                        skip=_skip(
                            f"Interface {idx}",
                            "snmp_interface",
                            "not_applicable",
                            f"Interface {idx} not found",
                        )
                    )
                )
            elif not entry_passes(entry, it):
                name = (it.get("name") or it.get("descr") or f"Interface {idx}")[:128]
                slots.append(
                    _Slot(
                        skip=_skip(
                            name, "snmp_interface", "not_applicable", "Excluded by the template"
                        )
                    )
                )
            else:
                slots.append(candidate(it))
        return slots
    kept = []
    for it in passing:
        if entry.get("oper_up_only") and it.get("oper_status") != "up":
            continue
        if sel.mode == "important" and not sel.legacy() and not sel.is_important(it)[0]:
            continue
        kept.append(it)
    if not kept:
        return [
            _Slot(skip=_skip(label, "snmp_interface", "no_rows", "No matching interfaces found"))
        ]
    max_n = int(entry.get("max") or len(kept))
    slots = [candidate(it) for it in kept[:max_n]]
    rest = len(kept) - max_n
    if rest > 0:
        slots.append(
            _Slot(
                skip=_skip(
                    label,
                    "snmp_interface",
                    "max_reached",
                    f"{rest} more interfaces not added (max {max_n})",
                )
            )
        )
    return slots


ENT_PHYSICAL = "1.3.6.1.2.1.47.1.1.1.1"  # ENTITY-MIB entPhysicalEntry
ENT_CHASSIS = 3
UNIT_WORD = {"en": "Unit", "he": "יחידה"}


async def _entity_units(rt: Runtime, ctx: _Ctx) -> dict[str, str]:
    """entPhysicalIndex -> the stack unit it sits in ("Unit 2" or the chassis name), only when the
    device has more than one chassis (an IRF / VSF / stack); {} otherwise."""
    if ctx.entity is not None:
        return ctx.entity
    contained = await _walk_column(rt, ctx, f"{ENT_PHYSICAL}.4")
    classes = await _walk_column(rt, ctx, f"{ENT_PHYSICAL}.5")
    chassis = sorted((i for i, c in classes.items() if _as_int(c) == ENT_CHASSIS), key=_suffix_key)
    units: dict[str, str] = {}
    if len(chassis) > 1:
        names = await _walk_column(rt, ctx, f"{ENT_PHYSICAL}.7")
        texts = [as_text(names.get(c)).strip() for c in chassis]
        distinct = all(texts) and len(set(texts)) == len(texts)
        word = UNIT_WORD.get(ctx.lang, "Unit")
        label = {c: (texts[n] if distinct else f"{word} {n + 1}") for n, c in enumerate(chassis)}
        for idx in classes:
            cur, hops = idx, 0
            while cur in contained and hops < 32 and cur not in label:
                cur = str(_as_int(contained.get(cur)) or 0)
                hops += 1
            if cur in label:
                units[idx] = label[cur]
    ctx.entity = units
    return units


async def _unique_labels(
    rt: Runtime, ctx: _Ctx, entry: dict[str, Any], rows: list[tuple[str, str]]
) -> dict[str, str]:
    """Row labels made unique within one table entry: rows that share a name (e.g. "PSU 1" on
    every member of an IRF stack) get their stack unit (ENTITY-MIB tables), then "#n"."""
    out = dict(rows)
    if all(n == 1 for n in Counter(out.values()).values()):
        return out
    if str(entry.get("label_oid") or "").strip(".").startswith(ENT_PHYSICAL):
        try:
            units = await _entity_units(rt, ctx)
        except (TimeoutError, SnmpError):
            units = {}
        counts = Counter(out.values())
        for s, text in rows:
            if counts[text] > 1 and units.get(s):
                out[s] = f"{text[:44]} · {units[s]}"[:64]
    counts = Counter(out.values())
    seen: Counter[str] = Counter()
    for s, _ in rows:
        text = out[s]
        if counts[text] > 1:
            seen[text] += 1
            out[s] = f"{text[:58]} #{seen[text]}"
    return out


def _legacy_name(name: str, entry: dict[str, Any], s: str, labels: dict[str, Any]) -> bool:
    """[1.3.1] `name` is one an earlier template version gave row `s` (`rename_from`, in either
    language, also with the " · unit" / " #n" suffixes of the unique labels)."""
    legacy = entry.get("rename_from")
    if not legacy:
        return False
    label = ((as_text(labels.get(s)) if s in labels else "") or s)[:64]
    for lang in ("en", "he"):
        cand = _l10n(legacy["name"], lang).replace("{label}", label).replace("{index}", s)[:128]
        if name == cand or name.startswith((cand + " · ", cand + " #")):
            return True
    return False


def _labels_any(
    entry: dict[str, Any], ctx: _Ctx, labels: dict[str, Any], labels2: dict[str, Any], rows: Any
) -> frozenset[str] | None:
    """[1.10 fix] Every row's plain label in either language (`_row_text`; a stored label is
    compared with these to tell a row that is gone, `template_sync.gone_by_label`). None when a
    label cannot tell: a label column was cut at the row ceiling, or the entry renames sensors of
    an earlier version (`rename_from`: their labels came from another column)."""
    if entry.get("rename_from"):
        return None
    for col in (entry.get("label_oid"), entry.get("label2_oid")):
        if col and (str(col) in ctx.truncated or str(col).strip(".") in ctx.truncated):
            return None
    out = {_row_text(entry, lang, labels, labels2, x) for x in rows for lang in ("en", "he")}
    return frozenset(out - {""})


def _row_text(
    entry: dict[str, Any], lang: str, labels: dict[str, Any], labels2: dict[str, Any], s: str
) -> str:
    """The plain label of row `s` (label_format, " (label2)"), "" when the row has no label."""
    text = as_text(labels.get(s)) if s in labels else ""
    text2 = as_text(labels2.get(s)) if s in labels2 else ""
    if text and entry.get("label_format"):  # [1.3.1] e.g. member "1" -> "Unit 1"
        text = _l10n(entry["label_format"], lang).replace("{label}", text)
    if text and text2:
        text = f"{text} ({text2})"
    return text[:64]


async def _table_slots(rt: Runtime, entry: dict[str, Any], ctx: _Ctx) -> list[_Slot]:
    name_tpl = _l10n(entry["name"], ctx.lang)
    label = re.sub(r"\s+", " ", name_tpl.replace("{label}", "").replace("{index}", "")).strip()
    label = label or "SNMP"
    walk_oid = str(entry["walk_oid"]).strip(".")
    if entry.get("when"):  # [1.3] the table is walked only when every condition holds
        cond = _Candidate("snmp_custom", label, {}, {}, None, False, when=list(entry["when"]))
        await _check_when(rt, ctx, cond)
        if cond.skip is not None:
            return [_Slot(skip=cond.skip)]
    try:
        values = await _walk_column(rt, ctx, walk_oid)
        labels = await _walk_column(rt, ctx, entry["label_oid"]) if entry.get("label_oid") else {}
        labels2 = (
            await _walk_column(rt, ctx, entry["label2_oid"]) if entry.get("label2_oid") else {}
        )
        legacy_labels: dict[str, Any] = {}
        legacy = entry.get("rename_from")
        if legacy and legacy.get("label_oid") and ctx.existing_names:
            try:  # [1.3.1] only to recognise old names: a failure renames nothing
                legacy_labels = await _walk_column(rt, ctx, legacy["label_oid"])
            except (SnmpError, TimeoutError):
                legacy_labels = {}
        scales: dict[str, Any] = {}
        precisions: dict[str, Any] = {}
        if entry.get("entity_sensor_scale"):
            scales = await _walk_column(rt, ctx, ENT_SENSOR_SCALE)
            precisions = await _walk_column(rt, ctx, ENT_SENSOR_PRECISION)
    except TimeoutError:
        return [_Slot(skip=_skip(label, "snmp_custom", "probe_failed", "Timed out"))]
    except SnmpError as exc:
        return [_Slot(skip=_skip(label, "snmp_custom", "snmp_error", str(exc)))]
    if not values:
        return [_Slot(skip=_skip(label, "snmp_custom", "no_rows", "The table has no rows"))]
    if ctx.walked is not None:
        ctx.walked[walk_oid] = set(values)
    if ctx.row_texts is not None:
        ctx.row_texts[walk_oid] = {
            x: _row_text(entry, ctx.lang, labels, labels2, x) for x in values
        }
    labels_any = _labels_any(entry, ctx, labels, labels2, values)
    if ctx.row_labels_any is not None:
        ctx.row_labels_any[walk_oid] = labels_any
    if ctx.row_sensors is not None and walk_oid not in ctx.truncated:
        _follow_rows(ctx, entry, walk_oid, {
            x: _row_text(entry, ctx.lang, labels, labels2, x) for x in values
        }, labels_any)  # fmt: skip
    suffixes = sorted(values, key=_suffix_key)
    if entry.get("skip_zero"):
        suffixes = [x for x in suffixes if _nonzero_number(values[x])]
    filters = list(entry.get("filters") or [])
    if filters and suffixes:
        try:
            suffixes = await _apply_filters(rt, ctx, walk_oid, values, suffixes, filters)
        except TimeoutError:
            return [_Slot(skip=_skip(label, "snmp_custom", "probe_failed", "Timed out"))]
        except SnmpError as exc:
            return [_Slot(skip=_skip(label, "snmp_custom", "snmp_error", str(exc)))]
    if not suffixes:
        return [_Slot(skip=_skip(label, "snmp_custom", "no_rows", "No matching rows"))]
    max_n = int(entry.get("max") or len(suffixes))
    overrides = validate_channel_overrides("snmp_custom", entry.get("channels") or [])
    slots = []
    base: list[tuple[str, str]] = []
    for s in suffixes[:max_n]:
        base.append((s, (_row_text(entry, ctx.lang, labels, labels2, s) or s)[:64]))
    unique = await _unique_labels(rt, ctx, entry, base)
    for s, plain in base:
        row_label = unique[s]
        cfg_in = {**(entry.get("config") or {}), "oid": f"{walk_oid}.{s}", "label": row_label}
        if entry.get("percent_of_column"):
            cfg_in["percent_of_oid"] = f"{str(entry['percent_of_column']).strip('.')}.{s}"
        if entry.get("entity_sensor_scale"):
            factor = entity_sensor_multiplier(scales.get(s), precisions.get(s))
            mult = float(cfg_in.get("multiplier", 1.0)) * factor
            if mult != 1.0:
                cfg_in["multiplier"] = mult
        cfg = validate_config("snmp_custom", cfg_in)
        name = name_tpl.replace("{label}", row_label).replace("{index}", s)[:128]
        key = identity("snmp_custom", cfg)
        if key in ctx.existing:
            # an earlier apply gave this sensor the ambiguous name: repair it, unless the
            # user renamed it since
            old = ctx.existing_names.get(key) if key is not None else None
            ambiguous = name_tpl.replace("{label}", plain).replace("{index}", s)[:128]
            stale = old is not None and old[1] != name
            if stale and old is not None:
                stale = old[1] == ambiguous or _legacy_name(old[1], entry, s, legacy_labels)
            if stale and old is not None:
                ctx.renames.append((old[0], name, row_label))
                slots.append(_Slot(skip=_skip(name, "snmp_custom", "exists", "Renamed")))
            elif old is not None and old[0] in ctx.row_back:
                slots.append(_Slot(skip=_skip(name, "snmp_custom", "exists", BACK)))
            elif old is not None and old[0] in ctx.row_moves:
                slots.append(_Slot(skip=_skip(name, "snmp_custom", "exists", FOLLOWED)))
            else:
                slots.append(_Slot(skip=_skip(name, "snmp_custom", "exists")))
            continue
        slots.append(
            _Slot(
                candidate=_Candidate(
                    "snmp_custom", name, cfg, overrides, entry.get("interval_s"), False
                )
            )
        )
    rest = len(suffixes) - max_n
    if rest > 0:
        slots.append(
            _Slot(
                skip=_skip(
                    label, "snmp_custom", "max_reached", f"{rest} more rows not added (max {max_n})"
                )
            )
        )
    return slots


FOLLOWED = "Followed its row"
STUCK = "Its row is at another index now, which another sensor keeps: not moved"
# [1.10 fix] its row is gone from the device (paused, as the keep-in-sync pauses it) / back
GONE = "No longer present on the device: paused"
BACK = "Present on the device again: resumed"


def _follow_rows(
    ctx: _Ctx,
    entry: dict[str, Any],
    walk_oid: str,
    texts: dict[str, str],
    labels_any: frozenset[str] | None = None,
) -> None:
    """[1.10 fix] A re-apply identifies a table row by its label, as the keep-in-sync does
    (services.template_sync.follow_rows, the one shared rule): a template sensor of this entry
    whose stored label is the unique label of a row now is that row's sensor; when the device
    renumbered the row it is re-pointed there (written by the apply, `template_sync.repoint`) and
    no new sensor is created for the row. A shared label keeps the index behaviour. A sensor whose
    own unique label no row has now (`labels_any`, the walk read in full) is gone: paused as the
    sync pauses it (never deleted, its index is not its row any more, so another sensor may follow
    its row there or a new row get a sensor there); one paused so whose label is back is resumed.
    Two or more sensors of the entry with the same such label (a duplicate an earlier
    apply created when the rows had shifted): the older one is kept (its history), the newer ones
    are removed when nobody changed them (`_untouched`), else reported and kept."""
    from netmon.services import template_sync as tsync

    assert ctx.row_sensors is not None
    pct_col = str(entry.get("percent_of_column") or "").strip(".") or None
    mine = tsync.origin(ctx.template_id)

    def label_of(s: _RowSensor) -> str | None:
        if s.origin != mine or s.type != "snmp_custom":
            return None
        at = tsync.row_of(str(s.config.get("oid") or ""), [walk_oid])
        lab = tsync._label_of(s, *at) if at is not None else None  # type: ignore[arg-type]
        return lab[0] if lab is not None and lab[1] == pct_col else None

    ours = [s for s in ctx.row_sensors if label_of(s) is not None]
    if not ours:
        return
    plan = TablePlan([], {}, {walk_oid: frozenset(texts)}, [], [])
    _merge_names(plan, walk_oid, texts)
    if labels_any is not None:
        plan.labels_any = {walk_oid: labels_any}
    names = plan.names.get(walk_oid) or {}
    groups: dict[str, list[_RowSensor]] = {}
    for x in ours:
        label = label_of(x)
        if label is not None and names.get(label) is not None:
            groups.setdefault(label, []).append(x)
    drop: set[int] = set()
    for label, group in groups.items():
        keep = min(group, key=lambda x: x.id)
        for d in group:
            if d is keep:
                continue
            if d.id not in ctx.row_refs and _untouched(ctx, entry, d, label):
                drop.add(d.id)
                ctx.row_dups[d.id] = keep.id
                ctx.row_dup_seen[d.id] = replace(d, config=dict(d.config))
            else:
                msg = f"Duplicate of sensor #{keep.id}, changed by a user: not removed"
                ctx.row_reports.append(_skip(d.name, "snmp_custom", "exists", msg))
    before = {x.id: identity(x.type, x.config) for x in ours}
    if drop:
        ctx.row_sensors[:] = [x for x in ctx.row_sensors if x.id not in drop]
        ours = [x for x in ours if x.id not in drop]
    f = tsync.follow_rows(plan, ctx.row_sensors, ours)
    for x in ours:
        if x.id in f.moves:
            oid, pct = f.moves[x.id]
            ctx.row_moves[x.id] = (str(x.config.get("oid") or ""), oid, pct)
            x.config = {**x.config, "oid": oid, **({"percent_of_oid": pct} if pct else {})}
        elif x.id in f.stuck:
            ctx.row_reports.append(_skip(x.name, "snmp_custom", "exists", STUCK))
        if x.id in f.gone:
            # as the sync: a pause of its own (enabled, not paused by the sync) only; a sensor the
            # user paused stays as it is, and is reported only when the sync / an apply paused it
            if x.enabled and not x.missing:
                ctx.row_pause[x.id] = str(x.config.get("oid") or "")
            # [1.11] its index is not its row: it gives up the item key of its oid (as the sync)
            if x.link_id is not None and not str(x.item_key or "").startswith(
                '["snmp_custom_gone",'
            ):
                ctx.row_release[x.id] = str(x.config.get("oid") or "")
            if x.id in ctx.row_pause or x.missing:
                ctx.row_reports.append(_skip(x.name, "snmp_custom", "exists", GONE))
        elif x.id in f.named and x.missing and x.id not in f.stuck:
            ctx.row_back[x.id] = str(x.config.get("oid") or "")
    # the identities the moves, removals and gone rows changed, from the sensors as they are now
    touched = {before[i] for i in drop | set(f.moves) | f.gone} | {
        identity(x.type, x.config) for x in ours if x.id in f.moves
    }
    touched.discard(None)
    ctx.existing -= touched
    for k in touched:
        ctx.existing_names.pop(k, None)
    for x in ctx.row_sensors:
        k = identity(x.type, x.config)
        if k in touched and x.id not in f.gone:
            ctx.existing.add(k)
            ctx.existing_names[k] = (x.id, x.name)


def _changed() -> ApiError:
    return ApiError(
        409, "conflict", "The device's sensors changed during the apply: apply the template again"
    )


async def _sync_rule_id(session: Any, device_id: int, template_id: str) -> int | None:
    """[1.11] The id of the (device, template)'s keep-in-sync rule, None without one."""
    from netmon.links.discovery import store

    rule = await store.sync_rule(session, device_id, template_id)
    return None if rule is None else int(rule.id)


async def _write_rows(
    session: Any, ctx: _Ctx, device_id: int, skip: set[int], device_enabled: bool
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[int], list[int]]:
    """[1.10 fix] What `_follow_rows` decided, in the apply's write transaction (the device's
    roots held), before the new sensors are inserted and linked: the newer duplicates nobody
    changed are deleted, the re-points are made (`template_sync.repoint`, as the sync), the
    sensors of gone rows are paused and those whose row is back resumed (`_write_gone`). The rows
    are locked (ascending id) and checked again: a duplicate changed or referred to meanwhile, a
    sensor moved or deleted meanwhile -> 409, nothing written. [1.11] A sensor of a gone row gives
    up the item key of its oid (`template_sync._release_items`, as the sync); a re-pointed sensor
    of a template link takes the item key of its new oid (`template_sync._move_items`, through
    temporary keys: a chain of moves onto the indexes the next sensors leave is one step), in a
    savepoint: a key a sensor that stays holds now -> 409 (nothing is taken from it); a resumed
    sensor takes its key back (`template_sync._restore_items`). The own keep-in-sync rule's
    objects of a paused / resumed sensor are gone / present (as its next sync makes them).
    `skip`: sensors deleted by another part of the apply. -> (removed, repointed, paused,
    resumed)."""
    from sqlalchemy.exc import IntegrityError

    from netmon.services import template_sync as tsync

    dup_ids = sorted(i for i in ctx.row_dups if i not in skip)
    ids = sorted(
        set(dup_ids) | set(ctx.row_moves) | set(ctx.row_pause) | set(ctx.row_back)
        | set(ctx.row_release)
    )  # fmt: skip
    if not ids:
        return [], [], [], []
    locked = {
        row.id: row
        for row in (
            await session.execute(
                select(Sensor)
                .where(Sensor.id.in_(ids))
                .order_by(Sensor.id)
                .with_for_update(of=Sensor)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    }
    removed: list[dict[str, Any]] = []
    rule_id = await _sync_rule_id(session, device_id, ctx.template_id)
    if dup_ids:
        refs = await _referenced(session, dup_ids, rule_id)
        for sensor_id in dup_ids:
            row = locked.get(sensor_id)
            if row is None or row.device_id != device_id:
                continue  # deleted meanwhile
            if sensor_id in refs or _RowSensor.of(row) != ctx.row_dup_seen[sensor_id]:
                raise _changed()
            removed.append({"sensor_id": row.id, "name": row.name})
            await session.delete(row)
        await session.flush()  # its item key is free for the sensor that takes its row
    moved: list[dict[str, Any]] = []
    rows: list[Sensor] = []
    for sensor_id, (from_oid, oid, pct) in sorted(ctx.row_moves.items()):
        row = locked.get(sensor_id)
        if row is None or row.device_id != device_id or (row.config or {}).get("oid") != from_oid:
            raise _changed()
        tsync.repoint(row, oid, pct)
        rows.append(row)
        moved.append({"sensor_id": row.id, "name": row.name, "from_oid": from_oid, "to_oid": oid})
    paused, resumed = _write_gone(ctx, locked, device_id, device_enabled)
    release: list[Sensor] = []
    for sensor_id, oid in sorted(ctx.row_release.items()):
        row = locked.get(sensor_id)
        if row is None or row.device_id != device_id or (row.config or {}).get("oid") != oid:
            raise _changed()
        release.append(row)
    try:
        async with session.begin_nested():
            await tsync._release_items(session, release)
            await tsync._move_items(session, rows, take=False)
    except IntegrityError as exc:
        raise _changed() from exc
    await tsync._restore_items(session, [locked[i] for i in resumed if i not in ctx.row_moves])
    if rule_id is not None and (paused or resumed):
        await _sync_objects(session, rule_id, paused, resumed)
    return removed, moved, paused, resumed


async def _sync_objects(session: Any, rule_id: int, paused: list[int], resumed: list[int]) -> None:
    """[1.11] The own keep-in-sync rule's objects of the sensors the apply paused (their row is
    gone) / resumed (back): gone / present, as `links.discovery.store.reconcile` makes them for
    a sensor with / without the sync's mark (the next sync finds them so; a removal after
    `keep_days` still needs a sync that reads the row gone)."""
    from sqlalchemy import text

    if paused:
        await session.execute(
            text(
                "UPDATE discovered_objects SET present = false, missing_since = now() "
                "WHERE rule_id = :r AND sensor_id = ANY(:ids) AND present"
            ),
            {"r": rule_id, "ids": paused},
        )
    if resumed:
        await session.execute(
            text(
                "UPDATE discovered_objects SET present = true, missing_since = NULL, "
                "last_seen = now() WHERE rule_id = :r AND sensor_id = ANY(:ids)"
            ),
            {"r": rule_id, "ids": resumed},
        )


def _write_gone(
    ctx: _Ctx, rows: dict[int, Sensor], device_id: int, device_enabled: bool
) -> tuple[list[int], list[int]]:
    """[1.10 fix] The pauses and resumes `_follow_rows` decided, written as the keep-in-sync
    writes them (`template_sync.MISSING_FLAG` / `MISSING_MESSAGE` / `BACK_MESSAGE`), on the rows
    locked by the apply's write transaction: a sensor moved or deleted meanwhile -> 409, nothing
    written; one a user paused or resumed meanwhile is left as it is. -> (paused, resumed) ids."""
    from netmon.services import template_sync as tsync

    now = datetime.now(UTC).isoformat()
    paused: list[int] = []
    resumed: list[int] = []
    for sensor_id, oid in sorted(ctx.row_pause.items()):
        row = rows.get(sensor_id)
        if row is None or row.device_id != device_id or (row.config or {}).get("oid") != oid:
            raise _changed()
        if not row.enabled or (row.state or {}).get(tsync.MISSING_FLAG):
            continue
        tsync.pause_gone(row, now)
        paused.append(row.id)
    for sensor_id, oid in sorted(ctx.row_back.items()):
        row = rows.get(sensor_id)
        moved = ctx.row_moves.get(sensor_id)
        want = moved[1] if moved is not None else oid  # `_write_rows` re-pointed it already
        if row is None or row.device_id != device_id or (row.config or {}).get("oid") != want:
            raise _changed()
        if row.enabled or not (row.state or {}).get(tsync.MISSING_FLAG):
            continue
        state = dict(row.state or {})
        state.pop(tsync.MISSING_FLAG, None)
        row.state = state
        row.enabled = True
        row.status = "unknown" if device_enabled else "paused"
        row.status_message = tsync.BACK_MESSAGE
        resumed.append(row.id)
    return paused, resumed


def _untouched(ctx: _Ctx, entry: dict[str, Any], s: _RowSensor, label: str) -> bool:
    """[1.10 fix] The sensor is exactly as this entry creates it for its row (name in either
    language, config, interval, channels, impact, enabled, no override, never acknowledged):
    nobody changed it, so a duplicate of it can be removed without losing a user's work."""
    at = str(s.config.get("oid") or "").strip(".")
    suffix = at[len(walk_col := str(entry["walk_oid"]).strip(".")) + 1 :]
    if not at.startswith(walk_col + "."):
        return False
    names = {
        _l10n(entry["name"], lang).replace("{label}", label).replace("{index}", suffix)[:128]
        for lang in ("en", "he")
    }
    if s.name not in names:
        return False
    cfg_in = {**(entry.get("config") or {}), "oid": at, "label": label}
    if entry.get("percent_of_column"):
        cfg_in["percent_of_oid"] = f"{str(entry['percent_of_column']).strip('.')}.{suffix}"
    try:
        cfg = validate_config("snmp_custom", cfg_in)
    except Exception:  # noqa: BLE001 - a template that no longer validates: keep the sensor
        return False
    skip = {"oid", "percent_of_oid"} | (
        {"multiplier"} if entry.get("entity_sensor_scale") else set()
    )

    def strip(c: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in c.items() if k not in skip}

    if strip(cfg) != strip(s.config):
        return False
    overrides = validate_channel_overrides("snmp_custom", entry.get("channels") or [])
    interval = int(entry.get("interval_s") or ctx.default_interval)
    want = SimpleNamespace(interval_s=interval, enabled=True, impact="critical",
                           severity_down=None, severity_warning=None, noise_debounce="inherit",
                           noise_flap="inherit", noise_debounce_polls=None,
                           noise_debounce_min_s=None, ack_at=None,
                           channels=build_channels("snmp_custom", overrides, cfg))  # fmt: skip
    return s.edits == _edits(want)


async def _referenced(session: Any, ids: list[int], own_rule: int | None = None) -> set[int]:
    """[1.10 fix] Of `ids`, the sensors another table refers to (a group / device dependency, an
    alert rule's scope, an infra binding, ...; not their own channels, not past events).
    [1.11] Every table with a key to `sensors` counts (a discovered object of an interface
    discovery or of another rule, an infra instance, ...), except the objects of `own_rule`, this
    (device, template)'s keep-in-sync rule: they are its bookkeeping of the rows (as the 1.10
    `device_template_sync.known`), set to NULL by the delete (ON DELETE SET NULL, as every
    sensor delete) and bound again by the next sync."""
    from sqlalchemy import column, table

    from netmon.models.base import Base

    if not ids:
        return set()
    out: set[int] = set()
    for t in Base.metadata.sorted_tables:
        if t.name in ("sensor_channels", "events"):
            continue
        for fk in t.foreign_keys:
            if fk.column.table.name != "sensors":
                continue
            col = column(fk.parent.name)
            if t.name == "discovered_objects" and own_rule is not None:
                rule = column("rule_id")
                q = (
                    select(col)
                    .select_from(table(t.name, col, rule))
                    .where(col.in_(ids), rule != own_rule)
                    .distinct()
                )
            else:
                q = select(col).select_from(table(t.name, col)).where(col.in_(ids)).distinct()
            out |= {int(v) for v in (await session.execute(q)).scalars() if v is not None}
    return out


def _nonzero_number(v: Any) -> bool:
    """skip_zero: rows whose value is 0 or not numeric are ignored."""
    if isinstance(v, bool):
        return False
    if isinstance(v, int | float):
        return v != 0
    try:
        return float(as_text(v)) != 0
    except ValueError:
        return False


def _as_int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    try:
        return int(as_text(v))
    except ValueError:
        return None


FILTER_GET_CHUNK = 16


async def _apply_filters(
    rt: Runtime,
    ctx: _Ctx,
    walk_oid: str,
    values: dict[str, Any],
    suffixes: list[str],
    filters: list[dict[str, Any]],
) -> list[str]:
    """Keep the rows whose `oid.S` value (integer) is in `in` / not in `not_in` for every
    filter. A missing or non-integer value drops the row. A filter on the walked column reuses
    the walked values; others are fetched with GETs (in chunks)."""
    kept = list(suffixes)
    for f in filters:
        oid = str(f.get("oid") or "").strip(".")
        if not oid or not kept:
            continue
        if oid == walk_oid:
            got = {x: values.get(x) for x in kept}
        else:
            got = {}
            for i in range(0, len(kept), FILTER_GET_CHUNK):
                chunk = kept[i : i + FILTER_GET_CHUNK]
                oids = [f"{oid}.{x}" for x in chunk]
                async with rt.semaphore:
                    res = await asyncio.wait_for(
                        snmp_get_typed(ctx.host, ctx.creds, oids), max(1.0, _remaining(ctx))
                    )
                for x, o in zip(chunk, oids, strict=True):
                    got[x] = res.get(o, (None, ""))[0]
        allowed, denied = f.get("in"), f.get("not_in")
        nxt = []
        for x in kept:
            v = _as_int(got.get(x))
            if v is None:
                continue
            if allowed is not None and v not in allowed:
                continue
            if denied is not None and v in denied:
                continue
            nxt.append(x)
        kept = nxt
    return kept


def when_passes(filters: list[dict[str, Any]], values: dict[str, Any]) -> str | None:
    """[2b-2] None when every condition holds, else the OID of the first failing one. A value
    must be an integer passing `in` / `not_in`; a missing value fails."""
    for f in filters:
        oid = str(f.get("oid") or "").strip().lstrip(".")
        v = _as_int(values.get(oid)) if values.get(oid) is not None else None
        allowed, denied = f.get("in"), f.get("not_in")
        if v is None or (allowed is not None and v not in allowed):
            return oid
        if denied is not None and v in denied:
            return oid
    return None


async def _check_when(rt: Runtime, ctx: _Ctx, cand: _Candidate) -> None:
    """[2b-2] One GET for all `when` OIDs of the entry; a failure -> skipped not_applicable."""
    oids = [str(f.get("oid") or "").strip().lstrip(".") for f in cand.when]
    if not oids:
        return
    values: dict[str, Any] = {}
    async with ctx.probe_sem:
        try:
            if _remaining(ctx) <= 0:
                raise TimeoutError
            async with rt.semaphore:
                res = await asyncio.wait_for(
                    snmp_get_typed(ctx.host, ctx.creds, oids), max(1.0, _remaining(ctx))
                )
            values = {o: v for o, (v, _) in res.items()}
        except (TimeoutError, SnmpError):
            values = {}
    failed = when_passes(cand.when, values)
    if failed is not None:
        cand.skip = _skip(cand.name, cand.type, "not_applicable", f"Condition not met: {failed}")


async def _run_probe(rt: Runtime, ctx: _Ctx, cand: _Candidate) -> None:
    remaining = _remaining(ctx)
    if remaining <= 0:
        cand.skip = _skip(cand.name, cand.type, "probe_failed", "Timed out")
        return
    tdef = get_type(cand.type)
    check = CheckContext(
        None,
        cand.type,
        dict(cand.config),
        ctx.host,
        ctx.creds if tdef.requires_snmp else {},
        {},
        timeout_s=min(60.0, max(1.0, remaining)),
        lang=ctx.lang,
    )
    async with ctx.probe_sem:
        if _remaining(ctx) <= 0:
            cand.skip = _skip(cand.name, cand.type, "probe_failed", "Timed out")
            return
        try:
            raw, _, _ = await asyncio.wait_for(
                execute_check(check, rt.semaphore), max(1.0, _remaining(ctx))
            )
        except TimeoutError:
            cand.skip = _skip(cand.name, cand.type, "probe_failed", "Timed out")
            return
    if not raw.ok:
        cand.skip = _skip(cand.name, cand.type, "probe_failed", raw.message or "Check failed")
        return
    if cand.type == "snmp_walk_count" and not (raw.values.get("rows") or 0) >= 1:
        cand.skip = _skip(cand.name, cand.type, "probe_failed", "No rows")  # [2b-2]
        return
    cand.probe_result = raw
    if raw.config_update:
        cand.config = {**cand.config, **raw.config_update}
    if cand.expect:  # [1.3] a threshold = the value seen at apply time
        value = raw.values.get(cand.expect["channel"])
        if value is None:
            cand.skip = _skip(cand.name, cand.type, "probe_failed", "No value")
            return
        cand.overrides = {
            **cand.overrides,
            cand.expect["channel"]: {
                **cand.overrides.get(cand.expect["channel"], {}),
                cand.expect["bound"]: float(value),
            },
        }


_device_locks: dict[int, tuple[asyncio.Lock, int]] = {}


@dataclass
class TableRow:
    """[idea-S5] One row an `snmp_table` entry would monitor now (`plan_table_rows`)."""

    key: tuple[Any, ...]  # identity()
    type: str
    name: str
    config: dict[str, Any]
    overrides: dict[str, dict[str, float | None]]
    interval_s: int | None
    column: str  # the entry's walked column (`walk_oid`): stable when the template is edited
    # [1.10.0] the row's identity for the sync: ("row", column, percent column | None, plain
    # label) when the label is unique in the column (a row keeps it when the device renumbers
    # its rows), else `key` (no label, or the label is shared by several rows)
    row_key: tuple[Any, ...] = ()


@dataclass
class TablePlan:
    rows: list[TableRow]  # the rows the entries select now (after skip_zero, filters and max)
    # walked column -> "ok" (every selected row read), "partial" (rows past the entry's `max`
    # or the table-row ceiling were not read), "empty" (no row selected), "failed" (walk failed,
    # timed out, a `when` not met, ...); keyed by column, never by entry position
    entries: dict[str, str]
    # walked column -> every row suffix the walk answered, before skip_zero / filters / max; only
    # for a column read in full (not failed, not empty, not cut at the ceiling). A sensor is
    # "gone" only when its column is here and its row suffix is not: a row present but zero or
    # filtered out now is "present, not selected", never gone
    present: dict[str, frozenset[str]]
    capped: list[dict[str, Any]]  # entries with more rows than their `max`
    truncated: list[str]  # columns past snmp_template_table_max_rows
    # [1.10.0] column read in full (as `present`) -> plain row label -> the row suffix that has it,
    # None when several rows share it (ambiguous); rows without a label are not here
    names: dict[str, dict[str, str | None]] = field(default_factory=dict)
    # [1.10.0] column read in full -> row suffix -> plain label ("" = the row has none)
    texts: dict[str, dict[str, str]] = field(default_factory=dict)
    # [1.10 fix] column read in full whose label columns were read in full too -> every row's
    # plain label in either language: a template sensor whose own unique stored label is none of
    # them (nor one made unique from them) is gone (`template_sync.follow_rows`); a column of an
    # entry with `rename_from` is not here (its sensors' labels may come from another column)
    labels_any: dict[str, frozenset[str]] = field(default_factory=dict)


async def plan_table_rows(
    rt: Runtime,
    device_id: int,
    template: dict[str, Any],
    lang: str = "en",
    *,
    budget_s: float = BUDGET_S,
) -> TablePlan:
    """[idea-S5] Read-only: the rows the template's `snmp_table` entries would monitor on the
    device now, every row (whether a sensor exists or not), with the same names, configs and
    identity keys as `apply_template`, and every row each walked column answered. SNMP gets /
    walks only; nothing is written and no sensor is renamed (no existing sensors are given, so no
    rename and no legacy-label walk). Used by the keep-in-sync of a device template
    (netmon.services.template_sync)."""
    loop = asyncio.get_running_loop()
    async with rt.sessionmaker() as session:
        device = await session.get(Device, device_id)
        if device is None:
            raise ApiError(404, "not_found", "Device not found")
        creds = await effective_credentials(session, device)
        host = device.host
    ctx = _Ctx(host, creds, lang if lang in ("en", "he") else "en", set(), loop.time() + budget_s)
    ctx.table_max_rows = await ceilings.value(rt, "snmp_template_table_max_rows")
    ctx.probe_sem = asyncio.Semaphore(PROBES_PER_DEVICE)
    ctx.walked = {}
    ctx.row_texts = {}
    ctx.row_labels_any = {}
    no_labels_any: set[str] = set()  # a column of an entry whose labels cannot tell (`_labels_any`)
    out = TablePlan([], {}, {}, [], [])
    texts_of: dict[int, dict[str, str]] = {}  # id(TableRow) -> its entry's row texts
    for entry in template["entries"]:
        if entry["kind"] != "snmp_table":
            continue
        column = str(entry["walk_oid"]).strip(".")
        if _remaining(ctx) <= 0:
            out.entries[column] = "failed"
            continue
        state = "ok"
        partial = False
        rows: list[TableRow] = []
        ctx.walked.pop(column, None)  # a column of two entries: this entry's own walk
        ctx.row_texts.pop(column, None)
        ctx.row_labels_any.pop(column, None)
        for slot in await _table_slots(rt, entry, ctx):
            if slot.skip is not None:
                reason = slot.skip["reason"]
                if reason == "max_reached":
                    out.capped.append(slot.skip)
                    partial = True
                elif reason == "no_rows":
                    state = "empty"
                else:  # snmp_error, probe_failed, a `when` not met, ...: not evaluated
                    state = "failed"
                continue
            cand = slot.candidate
            if cand is None or (key := identity(cand.type, cand.config)) is None:
                continue
            rows.append(TableRow(key, cand.type, cand.name, cand.config, cand.overrides,
                                 cand.interval_s, column))  # fmt: skip
        entry_texts = ctx.row_texts.get(column) or {}
        for r in rows:
            texts_of[id(r)] = entry_texts
        cut = column in ctx.truncated
        if state == "ok" and (partial or cut):
            state = "partial"
        state = state if rows or state == "failed" else "empty"
        # two entries on one column: the worse state wins (failed > empty > partial > ok)
        rank = {"ok": 0, "partial": 1, "empty": 2, "failed": 3}
        if rank[state] >= rank[out.entries.get(column, "ok")]:
            out.entries[column] = state
        walked = ctx.walked.get(column)
        if state != "failed" and walked and not cut:
            out.present[column] = frozenset(walked) | out.present.get(column, frozenset())
            _merge_names(out, column, entry_texts)
            any_now = ctx.row_labels_any.get(column)
            if any_now is None:
                no_labels_any.add(column)
            else:
                out.labels_any[column] = any_now | out.labels_any.get(column, frozenset())
        elif entry.get("label_oid"):
            no_labels_any.add(column)  # [1.10 fix] another entry on it was not read in full
        if state in ("ok", "partial"):
            out.rows.extend(rows)
    for column, st in out.entries.items():
        if st == "failed":  # any failed entry on a column: nothing on it may be called gone
            out.present.pop(column, None)
            out.names.pop(column, None)
            out.texts.pop(column, None)
    for column in set(out.labels_any) - set(out.present) | no_labels_any:
        out.labels_any.pop(column, None)
    for r in out.rows:
        r.row_key = _row_key(out, r, texts_of.get(id(r)) or {})
    out.truncated = list(ctx.truncated)
    return out


ROW_KEY = "row"


def _merge_names(out: TablePlan, column: str, texts: dict[str, str]) -> None:
    """[1.10.0] Add one entry's row labels to the column's name map (two entries on one column:
    a label two rows have, in either entry, is ambiguous)."""
    names = out.names.setdefault(column, {})
    at = out.texts.setdefault(column, {})
    for suffix, text in texts.items():
        if text and not at.get(suffix):
            at[suffix] = text
        elif suffix not in at:
            at[suffix] = ""
        if not text:
            continue
        if text in names and names[text] != suffix:
            names[text] = None
        else:
            names.setdefault(text, suffix)


def _row_key(out: TablePlan, r: TableRow, texts: dict[str, str]) -> tuple[Any, ...]:
    """[1.10.0] `TableRow.row_key`: the row's unique label in its column, else its index key."""
    oid = str(r.config.get("oid") or "").strip(".")
    if not oid.startswith(r.column + "."):
        return r.key
    suffix = oid[len(r.column) + 1 :]
    text = texts.get(suffix) or ""
    if not text or (out.names.get(r.column) or {}).get(text) != suffix:
        return r.key
    pct = str(r.config.get("percent_of_oid") or "").strip(".")
    pct_col: str | None = None
    if pct:
        if not pct.endswith("." + suffix):
            return r.key
        pct_col = pct[: -len(suffix) - 1]
    return (ROW_KEY, r.column, pct_col, text)


async def apply_template(
    rt: Runtime,
    device_id: int,
    template: dict[str, Any],
    lang: str = "en",
    *,
    budget_s: float = BUDGET_S,
    broadcast: bool = True,
    audit_ctx: Any = None,
    interfaces: str | list[int] = "important",
    remove_unselected: bool = False,
    refresh_s: float = 0.0,
    remove_sensor_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Create the template's missing sensors on a device. Returns ApplyTemplateResult.
    [2b-3] `audit_ctx` (AuditCtx): records `device.apply_template` in the same transaction.
    [1.3] `interfaces` chooses the interface sensors (templates.selection);
    `remove_unselected` deletes the device's snmp_interface sensors whose ifIndex is not
    selected; `refresh_s` bounds a port inventory run when "important" finds no inventory.
    [template-switch] `remove_sensor_ids`: sensors this template replaces
    (templates.replaces) to delete in the same transaction as the new sensors; an id that is
    not such a candidate for this device and template -> 422 before anything is changed.

    Applies to the same device are serialized (per-device lock), so concurrent apply-template /
    import calls cannot create duplicate sensors."""
    async with device_lock(device_id):
        replace_ids: list[int] = []
        if remove_sensor_ids:
            replace_ids = await _validate_replace_ids(rt, device_id, template, remove_sensor_ids)
        from netmon.templates import includes

        if includes.includes(template):  # [1.11 H7] the parent and each included template
            return await _apply_tree(
                rt,
                device_id,
                template,
                lang,
                budget_s=budget_s,
                broadcast=broadcast,
                audit_ctx=audit_ctx,
                interfaces=interfaces,
                remove_unselected=remove_unselected,
                refresh_s=refresh_s,
                replace_ids=replace_ids,
            )
        return await _apply_template(
            rt,
            device_id,
            template,
            lang,
            budget_s=budget_s,
            broadcast=broadcast,
            audit_ctx=audit_ctx,
            interfaces=interfaces,
            remove_unselected=remove_unselected,
            refresh_s=refresh_s,
            replace_ids=replace_ids,
        )


def _empty_result(device_id: int, template_id: str) -> dict[str, Any]:
    out: dict[str, Any] = {"device_id": device_id, "template_id": template_id}
    for key in ("created", "skipped", "truncated_tables", "removed", "replaced", "kept_important"):
        out[key] = []
    return out


async def _apply_tree(
    rt: Runtime,
    device_id: int,
    template: dict[str, Any],
    lang: str,
    *,
    budget_s: float,
    broadcast: bool,
    audit_ctx: Any,
    interfaces: str | list[int],
    remove_unselected: bool,
    refresh_s: float,
    replace_ids: list[int],
) -> dict[str, Any]:
    """[1.11 H7] Apply a template that includes others: its own entries on its own link, then
    each included template (depth-first) on its child link, each exactly as a single template is
    applied (`_apply_template`: the same row follow, gone = paused, linking). The interface
    choices go to the one template of the tree with the interfaces (duplicates are refused at
    load), the replaced sensors to the parent. Child links the tree no longer holds are paused
    and kept (`links.nested.reconcile`). ApplyTemplateResult with `template_id` on every created
    and skipped item and `includes` (one row per included template)."""
    from netmon.links import nested
    from netmon.templates import includes, registry

    loop = asyncio.get_running_loop()
    started = loop.time()
    by_id = registry.current().by_id
    order = [template, *(by_id[n.template_id] for n in includes.tree(template, by_id))]
    iface_owner = next(
        (t["id"] for t in order if any(e["kind"] == "snmp_interfaces" for e in t["entries"])),
        template["id"],
    )
    async with rt.sessionmaker() as session:
        links = await nested.link_tree(session, device_id, template, by_id)
        await session.commit()
    out = _empty_result(device_id, str(template["id"]))
    out["includes"] = []
    for t in order:
        tid = str(t["id"])
        info = links.get(tid) or {}
        if t["entries"]:
            res = await _apply_template(
                rt,
                device_id,
                t,
                lang,
                budget_s=max(1.0, budget_s - (loop.time() - started)),
                broadcast=False,
                audit_ctx=audit_ctx,
                interfaces=interfaces if tid == iface_owner else "none",
                remove_unselected=remove_unselected and tid == iface_owner,
                refresh_s=refresh_s if tid == iface_owner else 0.0,
                replace_ids=replace_ids if t is template else None,
            )
        else:
            res = _empty_result(device_id, tid)
        for key in ("created", "skipped", "removed", "replaced", "kept_important"):
            out[key] += [{**x, "template_id": tid} for x in res.get(key) or []]
        out["truncated_tables"] += res.get("truncated_tables") or []
        if t is not template:
            out["includes"].append(
                {
                    "template_id": tid,
                    "parent_template_id": info.get("parent_template_id"),
                    "link_id": info.get("link_id"),
                    "linked": info.get("linked", "none"),
                    "created": len(res.get("created") or []),
                    "skipped": len(res.get("skipped") or []),
                }
            )
    out["include_changes"] = await nested.reconcile_now(rt, device_id, template, audit_ctx)
    if broadcast:
        rt.config_changed("device", device_id, "updated")
    return out


@contextlib.asynccontextmanager
async def device_lock(device_id: int) -> AsyncIterator[None]:
    """The per-device lock of the sensor-creating paths (template apply, discovery import,
    [1.8.1] the automatic sensor of a port marked important): one at a time per device."""
    lock, users = _device_locks.get(device_id, (asyncio.Lock(), 0))
    _device_locks[device_id] = (lock, users + 1)
    try:
        async with lock:
            yield
    finally:
        lock, users = _device_locks[device_id]
        if users <= 1:
            del _device_locks[device_id]
        else:
            _device_locks[device_id] = (lock, users - 1)


async def _validate_replace_ids(
    rt: Runtime, device_id: int, template: dict[str, Any], ids: list[int]
) -> list[int]:
    """[template-switch] Every id must be a current candidate (never an arbitrary sensor)."""
    from netmon.api.errors import validation_error
    from netmon.templates.replaces import replace_candidates

    async with rt.sessionmaker() as session:
        allowed = {c["sensor_id"] for c in await replace_candidates(session, device_id, template)}
    wanted = sorted(set(ids))
    bad = [i for i in wanted if i not in allowed]
    if bad:
        raise validation_error(
            ["body", "remove_sensor_ids"],
            f"not sensors this template replaces on this device: {bad[:20]}",
        )
    return wanted


async def _apply_template(
    rt: Runtime,
    device_id: int,
    template: dict[str, Any],
    lang: str,
    *,
    budget_s: float,
    broadcast: bool,
    audit_ctx: Any = None,
    interfaces: str | list[int] = "important",
    remove_unselected: bool = False,
    refresh_s: float = 0.0,
    replace_ids: list[int] | None = None,
) -> dict[str, Any]:
    from netmon.templates.selection import load_selection

    loop = asyncio.get_running_loop()
    started = loop.time()
    selection = await load_selection(rt, device_id, interfaces, refresh_s)
    iface_entries_all = [e for e in template["entries"] if e["kind"] == "snmp_interfaces"]
    if (
        interfaces == "important"
        and selection.importance is None
        and selection.switch_like
        and not selection.refreshed
        and refresh_s > 0
        and iface_entries_all
        and len(iface_entries_all) < len(template["entries"])
    ):
        # A switch whose port inventory cannot run yet (e.g. just imported by discovery: no
        # SNMP sensor so far): create the other sensors first, then run the inventory and
        # choose the interfaces from it (LAG interfaces only when it still fails).
        first = await _apply_template(
            rt,
            device_id,
            {**template, "entries": [e for e in template["entries"] if e not in iface_entries_all]},
            lang,
            budget_s=budget_s,
            broadcast=False,
            audit_ctx=audit_ctx,
            interfaces=interfaces,
            refresh_s=0.0,
            replace_ids=replace_ids,  # with the CPU / memory sensors that replace them
        )
        second = await _apply_template(
            rt,
            device_id,
            {**template, "entries": iface_entries_all},
            lang,
            budget_s=max(1.0, budget_s - (loop.time() - started)),
            broadcast=broadcast,
            audit_ctx=audit_ctx,
            interfaces=interfaces,
            remove_unselected=remove_unselected,
            refresh_s=refresh_s,
        )
        return {
            **first,
            "template_id": template["id"],
            "created": first["created"] + second["created"],
            "skipped": first["skipped"] + second["skipped"],
            "truncated_tables": first["truncated_tables"] + second["truncated_tables"],  # [next]
            "removed": second["removed"],
            "replaced": first["replaced"],
            "kept_important": second["kept_important"],
        }
    if remove_unselected:
        selection.selected = set(interfaces) if isinstance(interfaces, list) else set()
    async with rt.sessionmaker() as session:
        device = await session.get(Device, device_id)
        if device is None:
            raise ApiError(404, "not_found", "Device not found")
        creds = await effective_credentials(session, device)
        sensors = (
            (await session.execute(select(Sensor).where(Sensor.device_id == device_id)))
            .scalars()
            .all()
        )
        existing = {k for s in sensors if (k := identity(s.type, s.config)) is not None}
        existing_names = {
            k: (s.id, s.name) for s in sensors if (k := identity(s.type, s.config)) is not None
        }
        next_sort = max((s.sort_order for s in sensors), default=-1) + 1
        default_interval = int(await settings_svc.get(session, "default_interval_s"))
        host, device_enabled = device.host, device.enabled
        device_name = device.name
        # [1.10 fix] the table sensors follow their row by label (`_follow_rows`)
        row_sensors = [_RowSensor.of(s) for s in sensors]
        mine = f"template:{template['id']}"
        row_rule = await _sync_rule_id(session, device_id, str(template["id"]))
        row_refs = await _referenced(
            session,
            [s.id for s in sensors if s.origin == mine and s.type == "snmp_custom"],
            row_rule,
        )
    ctx = _Ctx(
        host, creds, lang if lang in ("en", "he") else "en", existing, loop.time() + budget_s
    )
    ctx.table_max_rows = await ceilings.value(rt, "snmp_template_table_max_rows")
    ctx.probe_sem = asyncio.Semaphore(PROBES_PER_DEVICE)
    ctx.existing_names = existing_names
    ctx.ifaces = [(s.id, dict(s.config or {})) for s in sensors if s.type == "snmp_interface"]
    ctx.selection = selection
    ctx.row_sensors = row_sensors
    ctx.template_id = str(template["id"])
    ctx.default_interval = default_interval
    ctx.row_refs = row_refs
    ctx.row_rule = row_rule
    iface_entries = 0
    iface_failed = False

    slots: list[_Slot] = []
    for entry in template["entries"]:
        kind = entry["kind"]
        if _remaining(ctx) <= 0:
            if kind == "sensor":
                slots.append(
                    _Slot(
                        skip=_skip(
                            _l10n(entry["name"], ctx.lang),
                            entry["type"],
                            "probe_failed",
                            "Timed out",
                        )
                    )
                )
            else:
                t = "snmp_interface" if kind == "snmp_interfaces" else "snmp_custom"
                slots.append(_Slot(skip=_skip(kind, t, "probe_failed", "Timed out")))
            continue
        if kind == "sensor":
            slots.append(_sensor_candidate(entry, ctx))
        elif kind == "snmp_interfaces":
            iface_entries += 1
            got = await _interface_slots(rt, entry, ctx)
            iface_failed = iface_failed or any(
                g.skip is not None and g.skip["reason"] in ("snmp_error", "probe_failed")
                for g in got
            )
            slots.extend(got)
        elif kind == "snmp_table":
            slots.extend(await _table_slots(rt, entry, ctx))

    # [2b-2] order per entry: exists (above) -> when -> probe
    conditional = [s.candidate for s in slots if s.candidate is not None and s.candidate.when]
    if conditional:
        await asyncio.gather(*(_check_when(rt, ctx, c) for c in conditional))
    probes = [
        s.candidate
        for s in slots
        if s.candidate is not None and s.candidate.probe and s.candidate.skip is None
    ]
    if probes:
        await asyncio.gather(*(_run_probe(rt, ctx, c) for c in probes))

    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    new_sensors: list[Sensor] = []
    seen = set(existing)
    async with rt.sessionmaker() as session:
        # [1.9] root first for the whole write (services.sensors.lock_device_roots): group,
        # device FOR KEY SHARE, with the groups / devices that depend on a sensor this apply may
        # delete (ON DELETE SET NULL: the replaced sensors, and with `remove_unselected` the
        # device's interface sensors), before the inserts and the sensor locks below.
        from netmon.services.sensors import lock_device_roots

        maybe_deleted = list(replace_ids or []) + sorted(ctx.row_dups)
        if remove_unselected:
            maybe_deleted += [
                int(x)
                for x in (
                    await session.execute(
                        select(Sensor.id).where(
                            Sensor.device_id == device_id, Sensor.type == "snmp_interface"
                        )
                    )
                ).scalars()
            ]
        await lock_device_roots(session, [device_id], dependents_of=maybe_deleted)
        from netmon.services.if_identity import stored_index

        if any(
            sid in ctx.iface_target and ctx.iface_target[sid] != stored_index(cfg)
            for sid, cfg in ctx.ifaces
        ):
            # [1.11] the interface sensors that follow a renumbered port by name take its
            # ifIndex and item key now (services.if_repoint), so a new sensor at an ifIndex one
            # of them left takes that ifIndex's item key (linked, not standalone)
            from netmon.services import if_repoint

            await if_repoint.apply(session, device_id, ctx.iface_names, why="template apply")
        # [1.10 fix] the table rows' duplicates and re-points (`_follow_rows`), before the new
        # sensors are inserted and linked
        row_removed, repointed, gone_paused, gone_back = await _write_rows(
            session, ctx, device_id, set(replace_ids or []), device_enabled
        )
        for slot in slots:
            if slot.skip is not None:
                skipped.append(slot.skip)
                continue
            cand = slot.candidate
            assert cand is not None
            if cand.skip is not None:
                skipped.append(cand.skip)
                continue
            key = identity(cand.type, cand.config)
            if key is not None and key in seen:
                skipped.append(_skip(cand.name, cand.type, "exists"))
                continue
            if key is not None:
                seen.add(key)
            s = Sensor(
                device_id=device_id,
                impact=cand.impact,
                name=cand.name,
                type=cand.type,
                config=cand.config,
                interval_s=int(cand.interval_s or default_interval),
                enabled=True,
                status="unknown" if device_enabled else "paused",
                status_message="",
                state={},
                sort_order=next_sort,
                channels=build_channels(cand.type, cand.overrides, cand.config),
                origin=f"template:{template['id']}",  # [template-switch]
            )
            next_sort += 1
            session.add(s)
            new_sensors.append(s)
        # [1.11] dual-write: the new sensors belong to the device's link of this template
        # ([1.10 fix] after the table rows' re-points above: a new sensor at an index a sensor
        # left takes that index's item key)
        from netmon.links.schema1 import attach as attach_link

        await attach_link(session, device_id, template, new_sensors)
        skipped.extend(ctx.row_reports)
        renamed: list[int] = []
        for sensor_id, new_name, new_label in ctx.renames:
            row = await session.get(Sensor, sensor_id)
            if row is None:
                continue
            row.name = new_name
            if (row.config or {}).get("label") is not None:
                row.config = {**row.config, "label": new_label}
            renamed.append(sensor_id)
        # [1.3] remove the interface sensors that are not selected (only with a known
        # selection: an explicit list, "none", or a successful enumeration)
        removed: list[dict[str, Any]] = []
        remove_ids: list[int] = []
        kept_important: list[dict[str, Any]] = []
        sel_set = selection.selected
        if remove_unselected and sel_set is not None:
            known = isinstance(interfaces, list) or interfaces == "none"
            known = known or (iface_entries > 0 and not iface_failed)
            if known:
                from netmon.ports.mark_sensor import marked_ports

                rows = (
                    await session.execute(
                        select(Sensor.id, Sensor.name, Sensor.type, Sensor.config)
                        .where(Sensor.device_id == device_id, Sensor.type == "snmp_interface")
                        .order_by(Sensor.id)
                    )
                ).all()
                # [1.8.1] the sensor of a port the user marked important stays (auto-sensor on)
                marked = await marked_ports(session, device_id)
                new_ids = {s.id for s in new_sensors}  # flushed (ids set) by the query above
                for r in rows:
                    if r.id in new_ids:
                        continue
                    key = identity(r.type, r.config)
                    if key is not None and r.id in ctx.iface_target:  # [1.10 fix] by name
                        key = (key[0], ctx.iface_target[r.id])
                    if key is None or key[1] in sel_set:
                        continue
                    if key[1] in marked:
                        kept_important.append({"sensor_id": r.id, "name": r.name})
                        continue
                    remove_ids.append(r.id)
        # Lock order: every sensor row to delete is locked (ascending id) before anything of
        # it is deleted. Deleting a loaded Sensor flushes `DELETE FROM sensor_channels` (the
        # loaded channels, delete cascade) before `DELETE FROM sensors`, whereas the poller's
        # result writer (poller.processor.persist) locks the sensor row first and then updates
        # its channels: without these locks the two transactions can deadlock.
        locked: dict[int, Sensor] = {}
        to_lock = set(remove_ids) | set(replace_ids or [])
        if to_lock:
            for row in (
                (
                    await session.execute(
                        select(Sensor)
                        .where(Sensor.id.in_(sorted(to_lock)))
                        .order_by(Sensor.id)
                        .with_for_update(of=Sensor)
                        .execution_options(populate_existing=True)
                    )
                )
                .scalars()
                .all()
            ):
                locked[row.id] = row
        for sensor_id in remove_ids:
            row = locked.get(sensor_id)
            if row is None or row.device_id != device_id:
                continue  # deleted meanwhile
            removed.append({"sensor_id": row.id, "name": row.name})
            await session.delete(row)
        # [1.10 fix] the newer duplicates of a table row nobody changed (`_write_rows`, above)
        removed.extend(row_removed)
        # [template-switch] the sensors this template replaces that the user ticked (validated
        # in apply_template), deleted as DELETE /api/sensors/{id} does (audit row per sensor)
        replaced: list[dict[str, Any]] = []
        for sensor_id in replace_ids or []:
            row = locked.get(sensor_id)
            if row is None or row.device_id != device_id or sensor_id in remove_ids:
                continue  # deleted meanwhile (or already removed above)
            if audit_ctx is not None and audit_ctx.enabled:
                from netmon.api.sensors import sensor_audit_values, sensor_entity
                from netmon.services import audit

                await audit.record(
                    session,
                    audit_ctx,
                    "sensor.delete",
                    sensor_entity(row),
                    audit.deleted(sensor_audit_values(row)),
                )
            replaced.append({"sensor_id": row.id, "name": row.name, "type": row.type})
            await session.delete(row)
        if audit_ctx is not None and audit_ctx.enabled:
            from netmon.services import audit

            await session.flush()
            dev = await session.get(Device, device_id)
            await audit.record(
                session,
                audit_ctx,
                "device.apply_template",
                audit.entity("device", device_id, dev.name if dev else None, device_id=device_id),
                {
                    "template_id": [None, template["id"]],
                    "created": [None, [f"{s.name} ({s.type})" for s in new_sensors]],
                    "renamed": [None, renamed],
                    **(
                        {"removed": [None, [f"{r['name']} (#{r['sensor_id']})" for r in removed]]}
                        if removed
                        else {}
                    ),
                    # [1.10 fix] as the sync audits them
                    **({"paused": [None, gone_paused]} if gone_paused else {}),
                    **({"resumed": [None, gone_back]} if gone_back else {}),
                    **(
                        {
                            "repointed": [
                                None,
                                [
                                    f"{m['name']} (#{m['sensor_id']}): {m['from_oid']} -> "
                                    f"{m['to_oid']}"
                                    for m in repointed
                                ],
                            ]
                        }
                        if repointed
                        else {}
                    ),
                    **(
                        {
                            "replaced": [
                                None,
                                [f"{r['name']} (#{r['sensor_id']})" for r in replaced],
                            ]
                        }
                        if replaced
                        else {}
                    ),
                },
            )
        await session.commit()
        for s in new_sensors:
            created.append({"sensor_id": s.id, "name": s.name, "type": s.type})
    if rt.scheduler:
        for s in new_sensors:
            await rt.scheduler.upsert(s.id)
        for sensor_id in renamed:
            await rt.scheduler.upsert(sensor_id)
        for m in repointed:
            await rt.scheduler.upsert(m["sensor_id"])
        for sensor_id in gone_back:
            await rt.scheduler.upsert(sensor_id)
        for sensor_id in gone_paused:
            rt.scheduler.remove(sensor_id)
        for r in removed + replaced:
            rt.scheduler.remove(r["sensor_id"])
    if removed or replaced:
        from netmon.services.retention import delete_sensor_measurements

        rt.spawn(delete_sensor_measurements(rt, [r["sensor_id"] for r in removed + replaced]))
        for r in removed + replaced:
            rt.config_changed("sensor", r["sensor_id"], "deleted")
    if broadcast:
        rt.config_changed("device", device_id, "updated")
    for oid in ctx.truncated:  # [next] visible: WARNING + one system event per table
        await ceilings.exceeded(
            rt,
            "snmp_template_table_max_rows",
            ctx.table_max_rows,
            f"SNMP table {oid}",
            device_id=device_id,
            device_name=device_name,
        )
    return {
        "device_id": device_id,
        "template_id": template["id"],
        "created": created,
        "skipped": skipped,
        # [next] table columns that had more rows than snmp_template_table_max_rows: the
        # sensors of the rows past the limit were not considered
        "truncated_tables": [{"oid": oid, "max_rows": ctx.table_max_rows} for oid in ctx.truncated],
        "removed": removed,  # [1.3]
        "replaced": replaced,  # [template-switch]
        "kept_important": kept_important,  # [1.8.1] not removed: the port is marked important
    }
