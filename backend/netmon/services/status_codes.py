"""[1.11 F] Stable codes of the system's own sensor status messages and event texts.

The server stores and sends these messages in English (`Sensor.status_message`, `Event.message`:
notifications, the API, exports and back-compat read them as they are). The UI shows them in the
viewer's language from a stable code: `Sensor.status_message_code` / `Event.message_code`
(`{code, params}`, api.md § [1.11 F] "Message codes"), rendered from the frontend's
`statusMessages.<code>` texts (en / he). The code is read back from the stored text at read time,
so rows written before 1.11 (or by 1.10) render too, and nothing is migrated. A message that is not
one of these (a device's own answer, a check's free text) has no code: the UI shows the stored text
as before.

One table, `TEXTS`: the code, the English text exactly as the writers store it (`{name}` = a
parameter), and the sensor types it belongs to (empty = any sensor; a type-bound text is never
read from another sensor's message). `tests/test_111f_closing.py` checks that every writer's
constant is the text here and that the frontend's English is the same text, so they cannot drift.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import Any

Code = dict[str, Any]  # {"code": str, "params": {name: str | int | list[Code]}}


@dataclass(frozen=True)
class Text:
    code: str
    en: str
    types: tuple[str, ...] = ()
    slots: Mapping[str, str] = field(default_factory=dict)  # name -> regex (default `.+?`)


# the English noun of a cloud resource type in the resource-state sensor's "could not read …s"
CLOUD_NOUNS = {
    "tgw_attachment": "attachment",
    "tgw": "transit gateway",
    "nat_gateway": "NAT gateway",
    "instance": "instance",
    "vpn_connection": "VPN connection",
}
_CLOUD = ("cloud_resource_state",)
_IF = ("snmp_interface",)
_NUM = r"\d+"

TEXTS: tuple[Text, ...] = (
    # ---- [1.10 ש5 / 1.11 stage C] discovery: a row / interface no longer found = paused + kept
    Text("sync_missing", "No longer present on the device"),
    Text("sync_back", "Present on the device again"),
    Text("apply_gone", "No longer present on the device: paused"),
    Text("apply_back", "Present on the device again: resumed"),
    # ---- [1.11 H7] nested templates
    Text("include_gone", "No longer included by its parent template: paused"),
    Text("include_back", "Included by its parent template again: resumed"),
    # ---- [1.11 stage D] links paused by the upgrade (area switches removed)
    Text("area_switch_removed", "Paused: the area switch was removed in 1.11. Resume to collect"),
    # ---- [infra] link / collector states
    Text("binding_paused", "Template binding paused"),
    Text("cmdlets_off", "Management cmdlets are off"),
    Text(
        "collector_off",
        "{collector} collector is off (Settings › Features)",
        slots={"collector": r"Hyper-V|Linux over SSH|Redfish|IPMI"},
    ),
    Text(
        "cluster_no_members",
        "No data yet: the cluster has no enabled member node to collect through",
    ),
    Text("condition_off", "Condition turned off"),
    # ---- [1.10 fix] interface sensor on 32-bit counters
    Text(
        "if_wrap32",
        "32-bit counters wrap faster than the poll interval at this speed, so no traffic rate is "
        "shown; use SNMP v2c/v3 (64-bit counters) or a shorter interval",
        _IF,
    ),
    # ---- [1.11 NET-259] a re-point refused
    Text(
        "if_repoint_blocked",
        "Interface {name} is now ifIndex {new} on the device, but another sensor of the template "
        "link holds that ifIndex: this sensor stays on ifIndex {old} (no value until the other "
        "sensor moves or interface discovery re-points them)",
        _IF,
        {"new": _NUM, "old": _NUM},
    ),
    # ---- [1.11 stage I] the cloud resource-state sensor (netmon.cloud.sensor)
    Text("cloud_inventory_off", "The cloud inventory is OFF: no state to show", _CLOUD),
    Text(
        "cloud_unknown_type",
        "{provider} {type}: not a resource with a known state",
        _CLOUD,
        {"provider": r"\S+"},
    ),
    Text(
        "cloud_not_in_inventory",
        "{resource} is not in the cloud inventory of account {account}",
        _CLOUD,
        {"resource": r"\S+"},
    ),
    Text("cloud_deleted", "{resource} was deleted", _CLOUD, {"resource": r"\S+"}),
    # [1.11 cloud fixes] A: a deleted / missing resource takes its sensors down (an alert). The
    # wording names the cloud account and is this sensor's alone, so these are read on any row
    # (no type): the status-change event of the down shows them in the viewer's language too
    Text(
        "cloud_not_found",
        "{resource} was not found in cloud account {account}",
        (),
        {"resource": r"\S+", "account": r"\S+"},
    ),
    Text(
        "cloud_deleted_gone",
        "{label} was deleted: no longer in cloud account {account}",
        (),
        {"account": r"\S+"},
    ),
    Text(
        "cloud_deleting",
        "{label}: {state} (deleted or being deleted in cloud account {account})",
        (),
        {"state": r"\S+", "account": r"\S+"},
    ),
    # most specific first: a shorter pattern would read the suffix as part of {state}
    Text(
        "cloud_state_tunnels_stale",
        "{label}: {state} (tunnels up: {up} of {total}) (may be out of date: the last inventory "
        "refresh could not read {noun}s)",
        _CLOUD,
        {"up": _NUM, "total": _NUM},
    ),
    Text(
        "cloud_state_stale",
        "{label}: {state} (may be out of date: the last inventory refresh could not read {noun}s)",
        _CLOUD,
    ),
    Text(
        "cloud_state_tunnels",
        "{label}: {state} (tunnels up: {up} of {total})",
        _CLOUD,
        {"up": _NUM, "total": _NUM},
    ),
    Text("cloud_state", "{label}: {state}", _CLOUD, {"state": r"[^:()]+"}),
    # ---- older fixed texts of the network line, shown on the same pages
    Text("events_off", "Event alerts are turned off"),
    Text("flap_off", "Port flapping detection is turned off"),
    Text("cleared_by_admin", "Cleared by admin"),
    Text("idle_trap", "Receiving traps", ("trap",)),
    Text("idle_syslog", "Receiving syslog", ("syslog",)),
    Text("idle_port_flap", "No flapping ports", ("port_flap",)),
    Text("idle_config_backup", "Configuration backup OK", ("config_backup",)),
    Text("idle_new_mac", "No new devices", ("new_mac",)),
    Text("config_backup_off", "Configuration backup is turned off", ("config_backup",)),
    Text("newdev_off", "New-device alerts are turned off", ("new_mac",)),
)
BY_CODE: dict[str, Text] = {t.code: t for t in TEXTS}
assert len(BY_CODE) == len(TEXTS), "duplicate status code"

# the stored parameter -> the code's parameter (the UI translates a code, not an English noun)
_POST: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "cloud_state_stale": lambda p: _noun_to_type(p),
    "cloud_state_tunnels_stale": lambda p: _noun_to_type(p),
}


def _noun_to_type(p: dict[str, Any]) -> dict[str, Any]:
    noun = p.pop("noun", "")
    p["resource_type"] = next((k for k, v in CLOUD_NOUNS.items() if v == noun), noun)
    return p


def text(code: str, **params: Any) -> str:
    """The stored (English) text of `code` with its parameters."""
    return BY_CODE[code].en.format(**params)


def _compile(t: Text) -> re.Pattern[str]:
    parts = re.split(r"\{(\w+)\}", t.en)
    rx = "".join(
        re.escape(p) if i % 2 == 0 else f"(?P<{p}>{t.slots.get(p, '.+?')})"
        for i, p in enumerate(parts)
    )
    return re.compile(f"^{rx}$", re.S)


@cache
def _patterns() -> tuple[tuple[Text, re.Pattern[str]], ...]:
    return tuple((t, _compile(t)) for t in TEXTS)


def _params(t: Text, m: re.Match[str]) -> dict[str, Any]:
    p: dict[str, Any] = {
        k: (int(v) if t.slots.get(k) == _NUM else v) for k, v in m.groupdict().items()
    }
    post = _POST.get(t.code)
    return post(p) if post else p


def code_of(message: str | None, sensor_type: str | None = None) -> Code | None:
    """`{code, params}` of a stored sensor status message, else None."""
    if not isinstance(message, str) or not message:
        return None
    for t, rx in _patterns():
        if t.types and sensor_type not in t.types:
            continue
        m = rx.match(message)
        if m is not None:
            return {"code": t.code, "params": _params(t, m)}
    return None


def field(key: str, code: Code | None) -> dict[str, Code]:
    """`{key: code}` when there is a code, else `{}`: the key is absent from every answer whose
    message is no system text (a network-only installation's objects stay exactly as in 1.10)."""
    return {key: code} if code is not None else {}


def sensor_code(s: Any) -> Code | None:
    """`Sensor.status_message_code` of a sensor row (or any object with type / status_message)."""
    return code_of(getattr(s, "status_message", None), getattr(s, "type", None))


# ------------------------------------------------------------------ events
# A summary event of a sync: "<head>: <part>, <part>" (template sync, 1.10 ש5; interface
# discovery, 1.11 stage C) or "<head>: <part>; <part>" (nested templates, 1.11 H7). Each part is
# one of its family's texts; a message with any other part has no code.
@dataclass(frozen=True)
class Summary:
    code: str
    head: str
    sep: str
    parts: tuple[Text, ...]
    kinds: tuple[str, ...]


_N = {"count": _NUM}
_SYNC_PARTS = (
    Text("part_renumbered", "{count} renumbered by the device (same sensor, new ifIndex)", (), _N),
    Text("part_added", "{count} added", (), _N),
    Text("part_missing", "{count} no longer present (paused)", (), _N),
    Text("part_back", "{count} present again", (), _N),
    Text(
        "part_moved", "{count} followed their renumbered row ({names})", (), {**_N, "names": ".*"}
    ),
)
_INCLUDE_PARTS = (
    Text(
        "part_not_included",
        "{template} is no longer included: {count} sensors paused and kept",
        (),
        {**_N, "template": r"[a-z][a-z0-9_]*"},
    ),
    Text(
        "part_included_again",
        "{template} is included again: {count} sensors resumed",
        (),
        {**_N, "template": r"[a-z][a-z0-9_]*"},
    ),
)
SUMMARIES = (
    Summary(
        "sync_summary", "Template {template} on {device}: ", ", ", _SYNC_PARTS, ("infra_sync",)
    ),
    Summary(
        "interfaces_summary",
        "Interfaces of template {template} on {device}: ",
        ", ",
        _SYNC_PARTS,
        ("infra_sync",),
    ),
    Summary(
        "include_summary", "Template {template} on {device}: ", "; ", _INCLUDE_PARTS, ("system",)
    ),
)


@cache
def _summary_rx() -> tuple[tuple[Summary, re.Pattern[str], tuple[re.Pattern[str], ...]], ...]:
    out = []
    for s in SUMMARIES:
        head = _compile(Text("", s.head)).pattern[1:-1]
        out.append(
            (s, re.compile(f"^{head}(?P<rest>.+)$", re.S), tuple(_compile(p) for p in s.parts))
        )
    return tuple(out)


def _split_parts(
    rest: str, sep: str, parts: tuple[Text, ...], rxs: tuple[re.Pattern[str], ...]
) -> list[Code] | None:
    """`rest` read as parts joined by `sep`; a part may itself hold `sep` (a names list), so
    every cut is tried, shortest first."""
    cuts = [m.start() for m in re.finditer(re.escape(sep), rest)] + [len(rest)]
    for cut in cuts:
        head = rest[:cut]
        tail = rest[cut + len(sep) :] if cut < len(rest) else None
        for t, rx in zip(parts, rxs, strict=True):
            m = rx.match(head)
            if m is None:
                continue
            more = [] if tail is None else (_split_parts(tail, sep, parts, rxs) if tail else None)
            if more is not None:
                return [{"code": t.code, "params": _params(t, m)}, *more]
    return None


# The upgrade's own `system` events (migrations 0050, 0051, 0053): written once, in English, by
# the migration; their codes carry the counts and names so the events list shows them in the
# viewer's language. `{version}` is the release ("1.11"), `{areas}` the stored area keys.
_UP = "Upgrade to {version}: "
_UP_V = {"version": r"[0-9.]+"}
_UP_HOLD = (
    " on {device} collected nothing in 1.10 (their area was off) and stay paused. Resume them "
    "to collect."
)
EVENT_TEXTS: tuple[Text, ...] = (
    Text(
        "upgrade_links",
        _UP + "{total} template links ({device_templates} device templates, {service_templates} "
        "service templates), {standalone} template sensors stay standalone, {paused} links "
        "paused. Nothing was started or stopped. Admins: see the upgrade report.",
        ("system",),
        {
            **_UP_V,
            **{
                k: _NUM
                for k in ("total", "device_templates", "service_templates", "standalone", "paused")
            },
        },
    ),
    Text(
        "upgrade_kinds",
        _UP + "{count} devices have a device kind that could not be decided (their discovered "
        "class and their server kind disagree); they show as unknown until a kind is chosen. "
        "Nothing was started or stopped. Admins: see the upgrade report.",
        ("system",),
        {**_UP_V, "count": _NUM},
    ),
    Text(
        "upgrade_protections",
        _UP + "the protections were merged (13 -> 8). {count} areas keep the setting they had "
        "because it was turned off: {areas}. Nothing was started or stopped. Admins: see "
        "Settings > Protections.",
        ("system",),
        {**_UP_V, "count": _NUM, "areas": ".+"},
    ),
    Text(
        "upgrade_holds_both",
        _UP + "the area switches were removed. {links} template links and {sensors} detached "
        "sensors" + _UP_HOLD,
        ("system",),
        {**_UP_V, "links": _NUM, "sensors": _NUM},
    ),
    Text(
        "upgrade_holds_links",
        _UP + "the area switches were removed. {links} template links" + _UP_HOLD,
        ("system",),
        {**_UP_V, "links": _NUM},
    ),
    Text(
        "upgrade_holds_sensors",
        _UP + "the area switches were removed. {sensors} detached sensors" + _UP_HOLD,
        ("system",),
        {**_UP_V, "sensors": _NUM},
    ),
)


# ---- [1.11 F] the cloud layer's own system events. Their templates (en + he) live in
# netmon/cloud/texts.py and are read back with its own parser, so they are written once. The
# cloud devices' events exist only while cloud inventory is ON. The flow-log source events also
# show on installations whose flows feature is OFF (rows of an older run): they get a code only
# while `cloud_traffic` is ON, so with it OFF they read exactly as before (OFF is today).
CLOUD_DEVICE_EVENTS = ("gone_paused", "gone_kept", "gone", "back_paused", "back")
_features: Callable[[str], bool] | None = None


def set_features(enabled: Callable[[str], bool] | None) -> None:
    """The running server's `FeatureManager.enabled` (set by the runtime)."""
    global _features
    _features = enabled


def _flows_on() -> bool:
    return _features is not None and bool(_features("cloud_traffic"))


def _cloud_event_code(message: str) -> Code | None:
    from netmon.cloud import texts

    got = texts.parse(message)
    if got is not None:
        key, values = got
        params: dict[str, Any] = dict(values)
        if key in CLOUD_DEVICE_EVENTS:
            params["cloud_type"] = params.pop("type")
            return {"code": f"cloud_{key}", "params": params}
        if key.startswith("flow_") and _flows_on():
            return {"code": key, "params": params}
        return None
    if not _flows_on():
        return None
    lim = texts.flow_limit_parse(message)
    if lim is None:
        return None
    outer, (what, values) = lim
    part: Code = {"code": f"flow_limit_{what}", "params": dict(values)}
    return {"code": "flow_limit", "params": {**outer, "parts": [part]}}


def cloud_codes(lang: str = "en") -> dict[str, str]:
    """The cloud events' codes with their text in `lang` (`{name}` parameters), from
    netmon/cloud/texts.py: the frontend's catalogue must say exactly this (tests)."""
    from netmon.cloud import texts

    out = {
        f"cloud_{k}": texts.EVENTS[k][lang].replace("{type}", "{cloud_type}")
        for k in CLOUD_DEVICE_EVENTS
    }
    out.update({k: v[lang] for k, v in texts.EVENTS.items() if k.startswith("flow_")})
    out["flow_limit"] = texts.FLOW_LIMIT[lang].replace("{what}", "{parts}")
    out.update({f"flow_limit_{k}": v[lang] for k, v in texts.FLOW_LIMIT_WHAT.items()})
    return out


@cache
def _event_patterns() -> tuple[tuple[Text, re.Pattern[str]], ...]:
    return tuple((t, _compile(t)) for t in EVENT_TEXTS)


def event_code(kind: str | None, message: str | None) -> Code | None:
    """`Event.message_code` of a stored event: a sensor status change carries the sensor's
    message (any-sensor texts only: the event has no sensor type), a sync summary its parts."""
    if not isinstance(message, str) or not message:
        return None
    if kind == "status_change":
        for t, rx in _patterns():
            if not t.types and (m := rx.match(message)) is not None:
                return {"code": t.code, "params": _params(t, m)}
        return None
    if kind == "system" and message.startswith(("Cloud ", "Flow-log source ")):
        return _cloud_event_code(message)
    for t, rx in _event_patterns():
        if kind in t.types and (m := rx.match(message)) is not None:
            return {"code": t.code, "params": _params(t, m)}
    for s, rx, part_rx in _summary_rx():
        if kind not in s.kinds or (m := rx.match(message)) is None:
            continue
        parts = _split_parts(m.group("rest"), s.sep, s.parts, part_rx)
        if parts:
            g = {k: v for k, v in m.groupdict().items() if k != "rest"}
            return {"code": s.code, "params": {**g, "parts": parts}}
    return None


def all_codes() -> dict[str, str]:
    """Every code with its English text (`{name}` parameters): the frontend's catalogue must say
    exactly this in English (tests)."""
    out = {t.code: t.en for t in (*TEXTS, *EVENT_TEXTS)}
    out.update(cloud_codes())
    for s in SUMMARIES:
        out[s.code] = s.head + "{parts}"
        out.update({p.code: p.en for p in s.parts})
    return out
