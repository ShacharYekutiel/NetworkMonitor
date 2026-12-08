"""[infra-S1] Inventory conditions (data-model § Inventory conditions; D17, owner decision 3).

Pure: per VM, the state of each enabled condition from its flattened attributes, its host's
attributes, the condition's params and the maintenance facts — `{condition: {state, since,
detail}}`, only the conditions currently met. Also the params schema (defaults, ranges, labels
for `ConditionInfo.param_defs`) and the condition sensor's status text.

Excluded from every condition: VM templates, removed objects, and objects whose host is in
maintenance mode or that a NetworkMonitor maintenance window covers — except that an unexpected
power-off raised before the maintenance stays (lead ruling, S1-11 reading 2).

`power_off_unexpected` is sticky: set by an `on → off` change (with the collector's power-off
classification, `poweroff.condition`) and kept until the VM is powered on or removed (or its
sensor is acknowledged — ordinary acknowledge on the sensor; the object state stays). A VM first
seen off is never flagged."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from netmon.infra.collector.interface import PowerOff
from netmon.infra.vsphere import poweroff

CONDITIONS = (
    "power_off_unexpected",
    "snapshot_age",
    "tools_not_running",
    "heartbeat_lost",
    "guest_disk_full",
)
STATE_RANK = {"down": 2, "warning": 1}
NAMES_MAX = 10
DETAIL_MAX = 200

NAMES: dict[str, dict[str, str]] = {
    "power_off_unexpected": {"en": "Unexpected power-off", "he": "כיבוי לא צפוי"},
    "snapshot_age": {"en": "Old snapshots", "he": "תמונות מצב ישנות"},
    "tools_not_running": {"en": "VMware Tools not running", "he": "VMware Tools לא פועל"},
    "heartbeat_lost": {"en": "Heartbeat lost", "he": "אובדן דופק"},
    "guest_disk_full": {"en": "Guest disk full", "he": "דיסק אורח מלא"},
}


@dataclass(frozen=True)
class ParamDef:
    key: str
    type: str  # "integer" | "boolean"
    default: int | bool
    min: int | None = None
    max: int | None = None
    unit: str | None = None
    label: dict[str, str] | None = None


PARAMS: dict[str, tuple[ParamDef, ...]] = {
    "power_off_unexpected": (
        ParamDef(
            "alert_every_power_off",
            "boolean",
            False,
            label={"en": "Alert on every power-off", "he": "התראה על כל כיבוי"},
        ),
    ),
    "snapshot_age": (
        ParamDef(
            "warning_days",
            "integer",
            3,
            1,
            3650,
            "days",
            {"en": "Warning after", "he": "אזהרה אחרי"},
        ),
        ParamDef(
            "down_days", "integer", 14, 1, 3650, "days", {"en": "Down after", "he": "תקלה אחרי"}
        ),
    ),
    "tools_not_running": (
        ParamDef(
            "only_installed",
            "boolean",
            True,
            label={
                "en": "Only VMs with Tools installed",
                "he": "רק מכונות שבהן Tools מותקן",
            },
        ),
    ),
    "heartbeat_lost": (),
    "guest_disk_full": (
        ParamDef("warning_pct", "integer", 85, 1, 100, "%", {"en": "Warning at", "he": "אזהרה ב"}),
        ParamDef("down_pct", "integer", 95, 1, 100, "%", {"en": "Down at", "he": "תקלה ב"}),
    ),
}
DEFAULT_ENABLED = dict.fromkeys(CONDITIONS, True)


class ParamError(ValueError):
    def __init__(self, key: str, message: str) -> None:
        super().__init__(message)
        self.key = key
        self.message = message


def defaults(condition: str) -> dict[str, int | bool]:
    return {p.key: p.default for p in PARAMS[condition]}


def validate_params(condition: str, given: Mapping[str, Any], current: Mapping[str, Any]) -> dict:
    """Merge `given` into `current` (defaults for missing keys): unknown key / wrong type / out
    of range → ParamError(key); `down_*` below `warning_*` → ParamError on the down key."""
    defs = {p.key: p for p in PARAMS[condition]}
    out = {**defaults(condition), **{k: v for k, v in current.items() if k in defs}}
    for k, v in given.items():
        d = defs.get(k)
        if d is None:
            raise ParamError(k, f"unknown param: {k}")
        if d.type == "boolean":
            if not isinstance(v, bool):
                raise ParamError(k, "must be true or false")
        else:
            if isinstance(v, bool) or not isinstance(v, int):
                raise ParamError(k, "must be an integer")
            if not d.min <= v <= d.max:  # type: ignore[operator]
                raise ParamError(k, f"must be {d.min}-{d.max}")
        out[k] = v
    for lo, hi in (("warning_days", "down_days"), ("warning_pct", "down_pct")):
        if lo in out and hi in out and out[hi] < out[lo]:
            raise ParamError(hi, f"must be at least {lo} ({out[lo]})")
    return out


def param_defs(condition: str) -> list[dict[str, Any]]:
    return [
        {
            "key": p.key,
            "type": p.type,
            "min": p.min,
            "max": p.max,
            "unit": p.unit,
            "label": dict(p.label or {"en": p.key, "he": p.key}),
        }
        for p in PARAMS[condition]
    ]


# ------------------------------------------------------------------ evaluation
@dataclass(frozen=True)
class Facts:
    """What a VM's evaluation needs besides its own attributes."""

    host_in_maintenance: bool = False
    in_window: bool = False  # a NetworkMonitor maintenance window covers the VM's / host's device
    poweroff: PowerOff | None = None  # the collector's classification of an on → off change
    powered_off_now: bool = False  # this update batch saw on → off
    removed: bool = False


def _age_days(iso: Any, now: datetime) -> float | None:
    if not isinstance(iso, str) or not iso:
        return None
    try:
        t = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return (now - t).total_seconds() / 86400.0


# The detail of each condition in both languages (`detail` = the English one; `detail_l10n` beside
# it, api.md `InfraObject.conditions`). Values (a count, a tools state, a percentage) are data.
DETAILS: dict[str, dict[str, str]] = {
    "snapshot_age": {
        "en": "oldest snapshot {days} days",
        "he": "תמונת המצב הישנה ביותר בת {days} ימים",
    },
    "heartbeat_lost": {"en": "heartbeat red", "he": "הדופק במצב אדום"},
    "tools_not_running": {"en": "VMware Tools {tools}", "he": "VMware Tools במצב {tools}"},
    "guest_disk_full": {"en": "guest disk {pct} %", "he": "דיסק האורח מלא ב-{pct} %"},
}


def detail_l10n(cond: str, **values: Any) -> dict[str, str]:
    return {lang: t.format(**values) for lang, t in DETAILS[cond].items()}


def _state(
    prev: Mapping[str, Any] | None, state: str, detail: Mapping[str, str], now: datetime
) -> dict[str, Any]:
    """`detail`: `{en, he}` (stored as `detail` = en, and `detail_l10n`)."""
    since = prev.get("since") if prev and prev.get("state") == state else None
    return {
        "state": state,
        "since": since or now.isoformat().replace("+00:00", "Z"),
        "detail": detail["en"][:DETAIL_MAX],
        "detail_l10n": {k: v[:DETAIL_MAX] for k, v in detail.items()},
    }


def evaluate(
    attrs: Mapping[str, Any],
    prev: Mapping[str, Mapping[str, Any]],
    enabled: Mapping[str, bool],
    params: Mapping[str, Mapping[str, Any]],
    facts: Facts,
    now: datetime,
) -> dict[str, dict[str, Any]]:
    """The conditions a VM meets now (`prev` = its stored `conditions`)."""
    if facts.removed or attrs.get("template") is True:
        return {}
    if facts.host_in_maintenance or facts.in_window:
        # no new hit during maintenance; an unexpected power-off from before it stays (lead
        # ruling on S1-11 reading 2: maintenance must not hide an earlier problem)
        cond = "power_off_unexpected"
        if (
            enabled.get(cond)
            and attrs.get("power") == "off"
            and not facts.powered_off_now
            and prev.get(cond)
        ):
            return {cond: dict(prev[cond])}
        return {}
    out: dict[str, dict[str, Any]] = {}
    power = attrs.get("power")
    on = power == "on"

    def p(cond: str) -> Mapping[str, Any]:
        return {**defaults(cond), **(params.get(cond) or {})}

    if enabled.get("power_off_unexpected"):
        cond = "power_off_unexpected"
        if facts.powered_off_now:
            po = facts.poweroff or PowerOff("unknown")
            down, _detail = poweroff.condition(
                po, alert_every_power_off=bool(p(cond)["alert_every_power_off"])
            )
            if down:
                out[cond] = _state(None, "down", poweroff.detail_l10n(po), now)
        elif power == "off" and prev.get(cond):
            out[cond] = dict(prev[cond])  # sticky until powered on / removed
    if enabled.get("snapshot_age"):
        cond = "snapshot_age"
        age = _age_days(attrs.get("snapshot_oldest"), now)
        if age is not None:
            pp = p(cond)
            state = (
                "down"
                if age >= pp["down_days"]
                else "warning"
                if age >= pp["warning_days"]
                else None
            )
            if state:
                out[cond] = _state(prev.get(cond), state, detail_l10n(cond, days=int(age)), now)
    if enabled.get("heartbeat_lost") and on:
        if attrs.get("tools") not in (None, "not_installed") and attrs.get("heartbeat") == "red":
            out["heartbeat_lost"] = _state(
                prev.get("heartbeat_lost"), "down", detail_l10n("heartbeat_lost"), now
            )
    if enabled.get("tools_not_running") and on:
        cond = "tools_not_running"
        tools = attrs.get("tools")
        installed = attrs.get("tools_version_status") not in (None, "guestToolsNotInstalled")
        counted = installed or not bool(p(cond)["only_installed"])
        if tools is not None and tools != "running" and counted:
            out[cond] = _state(prev.get(cond), "warning", detail_l10n(cond, tools=tools), now)
    if enabled.get("guest_disk_full"):
        cond = "guest_disk_full"
        pct = attrs.get("guest_disk_max_pct")
        if isinstance(pct, int | float) and not isinstance(pct, bool):
            pp = p(cond)
            state = (
                "down" if pct >= pp["down_pct"] else "warning" if pct >= pp["warning_pct"] else None
            )
            if state:
                out[cond] = _state(prev.get(cond), state, detail_l10n(cond, pct=f"{pct:g}"), now)
    return out


def sensor_text(flagged: list[tuple[str, str]]) -> str:
    """The condition sensor's status message: "<n> VMs: <names ≤ 10>, +k more", the worst
    state first (then by name). `flagged` = (name, state) pairs."""
    if not flagged:
        return "No VMs"
    rows = sorted(flagged, key=lambda x: (-STATE_RANK.get(x[1], 0), x[0].lower()))
    names = [n for n, _s in rows[:NAMES_MAX]]
    more = len(rows) - len(names)
    word = "VM" if len(rows) == 1 else "VMs"
    text = f"{len(rows)} {word}: {', '.join(names)}"
    return text + (f", +{more} more" if more else "")
