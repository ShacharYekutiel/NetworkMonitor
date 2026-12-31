"""Model -> API JSON (field names mirror docs/api.md exactly)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from netmon.poller.sensor_types import SENSOR_TYPES
from netmon.services import status_codes
from netmon.services.preferences import clean as _prefs_clean
from netmon.services.status import Inventory, empty_counts

SNMP_FIELDS = [
    "version",
    "port",
    "timeout_s",
    "retries",
    "community",
    "v3_username",
    "v3_security_level",
    "v3_auth_protocol",
    "v3_auth_key",
    "v3_priv_protocol",
    "v3_priv_key",
]


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_utc() -> datetime:
    return datetime.now(UTC)


def user_out(u: Any) -> dict[str, Any]:
    return {
        "id": u.id,
        "username": u.username,
        "email": u.email,
        "role": u.role,
        "language": u.language,
        "is_active": u.is_active,
        "last_login_at": iso(u.last_login_at),
        "created_at": iso(u.created_at),
        # [2b-3]
        "source": getattr(u, "source", None) or "local",
        "display_name": getattr(u, "display_name", None),
        "ldap_synced_at": iso(getattr(u, "ldap_synced_at", None)),
    }


def me_out(u: Any) -> dict[str, Any]:
    """[prefs] The caller's own `User`: with `preferences`. Only for responses about the
    signed-in user (login, setup, SSO, GET/PATCH /api/auth/me, the WebSocket hello); the users API
    and anything else about another user use `user_out`, which never carries them."""
    out = {**user_out(u), "preferences": _prefs_clean(getattr(u, "preferences", None))}
    # [1.10.0] owner item 8: an admin's shell asks for the new-version banner only while the check
    # is ON; the key is absent while OFF (every response stays as it was)
    from netmon.services import update_check

    if u.role == "admin" and update_check.is_on():
        out["update_check"] = True
    return out


def snmp_out(
    creds: dict[str, Any] | None, kind: str | None = None, row_id: int | None = None
) -> dict[str, Any] | None:
    """API `SnmpCredentials` (secrets never returned). [1.4.2] Works on the stored form (a
    secret may be `<name>_enc`); `credentials_unreadable` when an encrypted secret cannot be
    decrypted with the current secret.key."""
    if creds is None:
        return None
    from netmon.services import secretbox

    def is_set(name: str) -> bool:
        return bool(creds.get(name) or creds.get(name + secretbox.ENC))

    unreadable = bool(kind) and secretbox.snmp_unreadable(creds, kind or "", row_id)
    version = creds.get("version", "v2c")
    return {
        "version": version,
        "port": creds.get("port", 161),
        "timeout_s": creds.get("timeout_s", 2),
        "retries": creds.get("retries", 1),
        "community": None,
        # [1.7.0] v3 has no community: a value stored by older versions (the "public"
        # default) is dormant and never reported as set.
        "community_set": version != "v3" and is_set("community") and not unreadable,
        "v3_username": creds.get("v3_username"),
        "v3_security_level": creds.get("v3_security_level"),
        "v3_auth_protocol": creds.get("v3_auth_protocol"),
        "v3_auth_key": None,
        "v3_auth_key_set": is_set("v3_auth_key") and not unreadable,
        "v3_priv_protocol": creds.get("v3_priv_protocol"),
        "v3_priv_key": None,
        "v3_priv_key_set": is_set("v3_priv_key") and not unreadable,
        "credentials_unreadable": unreadable,  # [1.4.2]
    }


def credential_modes_out(node_type: str, node: Any, inv: Inventory | None) -> dict[str, Any]:
    """[profiles] `<kind>_mode`, `<kind>_profile_id` / `_profile_name` (the node's own
    reference), `<kind>_has_saved_manual` (dormant manual data, Q2) and `effective_<kind>`
    (api.md `CredentialOrigin`). Nothing of a profile's data or of dormant data."""
    from netmon.services import conn_profiles

    inv = inv or Inventory()
    out: dict[str, Any] = {}
    for kind, sp in conn_profiles.KINDS.items():
        pid = inv.assignments.get((kind, node_type, node.id))
        creds = getattr(node, sp.column, None)
        prof = inv.profiles.get(pid) if pid is not None else None
        out[f"{kind}_mode"] = conn_profiles.node_mode(creds, pid)
        out[f"{kind}_profile_id"] = pid
        out[f"{kind}_profile_name"] = prof.name if prof is not None else None
        out[f"{kind}_has_saved_manual"] = conn_profiles.has_saved_manual(creds, pid)
        known = node.id in (inv.devices if node_type == "device" else inv.groups)
        if known:
            out[f"effective_{kind}"] = (
                inv.origin(kind, device_id=node.id)
                if node_type == "device"
                else inv.origin(kind, group_id=node.id)
            )
        else:
            out[f"effective_{kind}"] = conn_profiles.origin(
                kind,
                [
                    conn_profiles.ChainNode(
                        node_type, node.id, creds, pid, getattr(node, "name", None)
                    )
                ],
                inv.profiles,
            )
    return out


def _own_creds(kind: str, node_type: str, node: Any, inv: Inventory | None) -> Any:
    """The node's manual data as stored; None in mode `profile` (dormant data never leaves)."""
    from netmon.services.conn_profiles import KINDS

    if inv is not None and (kind, node_type, node.id) in inv.assignments:
        return None
    return getattr(node, KINDS[kind].column, None)


def group_out(
    g: Any,
    inv: Inventory | None,
    noise_glob: dict[str, Any] | None = None,
    grouping_glob: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from netmon.services.dependencies import dependency_out

    return {
        "id": g.id,
        "parent_id": g.parent_id,
        "name": g.name,
        "description": g.description,
        "snmp_credentials": snmp_out(_own_creds("snmp", "group", g, inv), "group", g.id),
        "ssh_credentials": _ssh_out(_own_creds("ssh", "group", g, inv)),  # [3]
        **credential_modes_out("group", g, inv),  # [profiles]
        "sort_order": g.sort_order,
        "status": inv.group_status.get(g.id, "unknown") if inv else "unknown",
        "status_counts": dict(inv.group_counts.get(g.id, empty_counts()))
        if inv
        else empty_counts(),
        "dependency": dependency_out(inv or Inventory(), g),
        **noise_out(g, inv, noise_glob, group_id=g.id),
        **grouping_out(g, inv, grouping_glob, group_id=g.id),
        "created_at": iso(g.created_at),
        "updated_at": iso(g.updated_at),
    }


def device_out(
    d: Any,
    inv: Inventory,
    maint: Any = None,
    noise_glob: dict[str, Any] | None = None,
    grouping_glob: dict[str, Any] | None = None,
    incident: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from netmon.services.dependencies import dependency_out, effective_dependency_out

    source, gid = inv.effective_snmp(d.id) if d.id in inv.devices else ("default", None)
    in_maint = bool(maint is not None and maint.in_maintenance(d.id))
    return {
        "id": d.id,
        "group_id": d.group_id,
        "name": d.name,
        "host": d.host,
        "description": d.description,
        "enabled": d.enabled,
        # [infra-F0] only on infrastructure devices: a network device's object is unchanged
        **({"infra_kind": d.infra_kind} if getattr(d, "infra_kind", None) else {}),
        "snmp_credentials": snmp_out(_own_creds("snmp", "device", d, inv), "device", d.id),
        **credential_modes_out("device", d, inv),  # [profiles]
        "effective_snmp_source": source,
        "effective_snmp_group_id": gid,
        "sort_order": d.sort_order,
        "status": inv.device_status.get(d.id, "unknown"),
        "status_counts": dict(inv.device_counts.get(d.id, empty_counts())),
        "dependency": dependency_out(inv, d),
        "effective_dependency": effective_dependency_out(inv, d.id)
        if d.id in inv.devices
        else None,
        "in_maintenance": in_maint,
        "maintenance": maint.maintenance_ref(d.id) if in_maint else None,
        "identity": d.identity,
        **inventory_flags_out(d, inv),
        **source_addresses_out(d, inv),
        **phase3_device_out(d, inv),
        **noise_out(d, inv, noise_glob, device_id=d.id),
        **grouping_out(d, inv, grouping_glob, device_id=d.id),
        "active_device_incident": incident,  # [grouping]
        "created_at": iso(d.created_at),
        "updated_at": iso(d.updated_at),
    }


def noise_out(
    obj: Any,
    inv: Inventory | None,
    glob: dict[str, Any] | None,
    *,
    device_id: int | None = None,
    group_id: int | None = None,
) -> dict[str, Any]:
    """[if-noise] `event_noise` (the row's own overrides) and `effective_event_noise` (what
    applies and which level decided; null without the global values or the inventory)."""
    from netmon.services.noise_override import inv_levels, override_of, resolve

    eff = None
    if glob is not None and inv is not None:
        if device_id is not None and device_id in inv.devices:
            eff = resolve(inv_levels(inv, device_id=device_id), glob).out()
        elif group_id is not None and group_id in inv.groups:
            eff = resolve(inv_levels(inv, group_id=group_id), glob).out()
    return {"event_noise": override_of(obj), "effective_event_noise": eff}


def grouping_out(
    obj: Any,
    inv: Inventory | None,
    glob: dict[str, Any] | None,
    *,
    device_id: int | None = None,
    group_id: int | None = None,
) -> dict[str, Any]:
    """[grouping] `alert_grouping` (the row's own overrides) and `effective_alert_grouping`
    (null without the global values or the inventory)."""
    from netmon.services import alert_grouping as grouping

    eff = None
    if glob is not None and inv is not None:
        e = grouping.effective_from_inv(inv, glob, device_id=device_id, group_id=group_id)
        if e is not None:
            eff = e.out()
            if device_id is None:  # groups: never "too few sensors"
                eff["too_few_sensors"] = False
                eff["effective"] = bool(e.grouping.value)
    return {"alert_grouping": grouping.override_of(obj), "effective_alert_grouping": eff}


def _ssh_out(stored: Any) -> dict[str, Any] | None:
    from netmon.configbackup.credentials import ssh_out

    return ssh_out(stored)


def phase3_device_out(d: Any, inv: Inventory) -> dict[str, Any]:
    """[3] SSH credentials (+ effective source), config backup mode / driver override,
    new-device excluded ports."""
    source, gid = inv.effective_ssh(d.id) if d.id in inv.devices else ("none", None)
    return {
        "ssh_credentials": _ssh_out(_own_creds("ssh", "device", d, inv)),
        "effective_ssh_source": source,
        "effective_ssh_group_id": gid,
        "config_backup": getattr(d, "config_backup", "auto") or "auto",
        "config_backup_driver": getattr(d, "config_backup_driver", None),
        "newdev_excluded_ports": list(getattr(d, "newdev_excluded_ports", None) or []),
    }


def source_addresses_out(d: Any, inv: Inventory) -> dict[str, Any]:
    """[2b-3] additional sender addresses, conflicts with other devices, deleted event
    sensors."""
    addrs = [str(a) for a in (getattr(d, "source_addresses", None) or [])]
    conflicts = []
    for addr in addrs:
        for oid, o in sorted(inv.devices.items()):
            if oid == d.id:
                continue
            if addr in (o.get("source_addresses") or []) or str(o.get("host") or "") == addr:
                conflicts.append({"address": addr, "device_id": oid, "device_name": o["name"]})
    return {
        "source_addresses": addrs,
        "source_address_conflicts": conflicts,
        "event_sensor_optout": list(getattr(d, "event_sensor_optout", None) or []),
    }


def inventory_flags_out(d: Any, inv: Inventory) -> dict[str, Any]:
    """[2b-2] port_inventory / arp_collect and their effective state."""
    from netmon.ports.eligibility import SNMP_TYPES, arp_effective, effective_class, ports_effective

    has_snmp = any(inv.sensors[s]["type"] in SNMP_TYPES for s in inv.device_sensors.get(d.id, []))
    cls = effective_class(d.identity, inv.detected_class.get(d.id))
    return {
        "port_inventory": d.port_inventory,
        "arp_collect": d.arp_collect,
        "ports_effective": ports_effective(d.port_inventory, d.enabled, has_snmp, cls),
        "arp_effective": arp_effective(d.arp_collect, d.enabled, has_snmp, cls),
        "effective_class": cls,
    }


def channel_out(c: Any) -> dict[str, Any]:
    return {
        "key": c.key,
        "unit": c.unit,
        "warning_min": c.warning_min,
        "warning_max": c.warning_max,
        "down_min": c.down_min,
        "down_max": c.down_max,
        "last_value": c.last_value,
        "status": c.status,
    }


def _with_bounds(out: dict[str, Any], s: Any) -> dict[str, Any]:
    """[infra-S5] a channel with setting-bound thresholds also carries `effective_thresholds`
    (bound → `{value, source: sensor | param | setting, setting, param}`, as last evaluated;
    absent for every other channel)."""
    eff = ((getattr(s, "state", None) or {}).get("infra_bounds") or {}).get(out["key"])
    if eff:
        out["effective_thresholds"] = eff
    return out


def ordered_channels(sensor: Any) -> list[Any]:
    tdef = SENSOR_TYPES.get(sensor.type)
    order = {ch.key: i for i, ch in enumerate(tdef.channels)} if tdef else {}
    return sorted(sensor.channels, key=lambda c: order.get(c.key, 999))


MASK = "********"


def public_config(type_: str, config: dict[str, Any], reveal_secrets: bool) -> dict[str, Any]:
    """Sensor config as shown to a user. HTTP header values (tokens, basic auth) are masked for
    non-admins; the header names stay visible. [1.8.1] So are the secret parts of the URL
    (user info, token-like query values: `netmon.util.urlredact`)."""
    out = dict(config)
    if not reveal_secrets and type_ == "http":
        if isinstance(out.get("headers"), dict):
            out["headers"] = {k: MASK for k in out["headers"]}
        if isinstance(out.get("url"), str):
            from netmon.util.urlredact import redact_url

            out["url"] = redact_url(out["url"])
    return out


def acknowledgement_out(s: Any) -> dict[str, Any] | None:
    if getattr(s, "ack_at", None) is None:
        return None
    return {
        "by": s.ack_by,
        "at": iso(s.ack_at),
        "comment": s.ack_comment or "",
        "status": s.ack_status,
    }


def _binding_ref(s: Any) -> dict[str, Any] | None:
    """[infra-F0] `Sensor.binding` of a binding-only sensor (F0-07a)."""
    from netmon.infra.bindings.service import sensor_binding_ref

    return sensor_binding_ref(s.config, getattr(s, "origin", None))


def _stretched(s: Any) -> int | None:
    """[infra-F0] F0-09 `Sensor.stretched_interval_s` (null unless the load stretched it)."""
    from netmon.infra.load import stretched_interval_s

    return stretched_interval_s(s.id)


def _primary_channel(s: Any, tdef: Any) -> str:
    """The type's primary channel; [infra-F0] a binding-only type has no fixed channels: its
    primary is the snapshot's, stored as the sensor's first channel row."""
    if tdef is None:
        return ""
    if tdef.binding_only:
        chans = list(getattr(s, "channels", None) or [])
        return chans[0].key if chans else ""
    return tdef.primary_channel


def _forecast(s: Any, tdef: Any) -> dict[str, Any]:
    if tdef is None or not tdef.binding_only:
        return {}
    state = getattr(s, "state", None)
    if not state or "infra_forecast_state" not in state:
        return {}
    from netmon.infra.sets.forecast import sensor_out as forecast_out

    out = forecast_out(state)
    return {} if out is None else {"forecast": out}


def _message_l10n(s: Any) -> dict[str, Any]:
    from netmon.infra import sensor_texts

    if not sensor_texts.is_infra_sensor(getattr(s, "config", None)):
        return {}
    return {"status_message_l10n": status_message_l10n_of(s)}


def status_message_l10n_of(s: Any) -> dict[str, str] | None:
    """`Sensor.status_message_l10n` (api.md): `{en, he}` of an infra sensor's stored message,
    read back at read time (netmon.infra.sensor_texts); None for other sensors / messages."""
    from netmon.infra import sensor_texts

    if not sensor_texts.is_infra_sensor(getattr(s, "config", None)):
        return None
    return sensor_texts.status_message_l10n(getattr(s, "status_message", None))


def status_cause_of(s: Any, host: str | None = None) -> dict[str, Any]:
    """`Sensor.status_cause` / `status_hints` (additive, api.md; `GET /api/sensors/{id}` only,
    so the list / dashboard objects stay as they are): read from the stored status message of a
    sensor that is not up; `{}` when the message is no connection failure."""
    if getattr(s, "status", None) in (None, "up", "unknown", "paused"):
        return {}
    msg = getattr(s, "status_message", None)
    if not msg:
        return {}
    from netmon.util import netcause

    d = netcause.describe(str(msg), host=host)
    if d is None:
        return {}
    return {"status_cause": d["cause"], "status_hints": d["hints"]}


def sensor_out(
    s: Any,
    device_name: str,
    group_id: int,
    reveal_secrets: bool = True,
    in_maintenance: bool = False,
    effective_noise: Any = None,
    grouping: dict[str, Any] | None = None,
    device_enabled: bool = True,
) -> dict[str, Any]:
    """[grouping] `grouping`: {device_incident_id, pending_notification[,
    pending_notifications]} (`services.device_incidents.sensor_fields`); null fields without.
    [1.10.0] ש7 `device_enabled`: a sensor of a disabled device is never "stuck"."""
    from netmon.poller.guard import stuck_fields
    from netmon.services.noise_override import override_of

    tdef = SENSOR_TYPES.get(s.type)
    return {
        "id": s.id,
        "device_id": s.device_id,
        "device_name": device_name,
        "group_id": group_id,
        "name": s.name,
        "type": s.type,
        "config": public_config(s.type, s.config, reveal_secrets),
        "interval_s": s.interval_s,
        # [infra-F0] binding sensors only (a network sensor's object is unchanged): the binding
        # it belongs to (filled by F0-07a) and the interval used while degraded (F0-09)
        **(
            {"binding": _binding_ref(s), "stretched_interval_s": _stretched(s)}
            if tdef is not None and tdef.binding_only
            else {}
        ),
        # [infra-S1] S1-15 capacity forecast: the stored last evaluation (no computation, no
        # query per row); present only when a `forecast_days` channel has been evaluated
        **_forecast(s, tdef),
        "enabled": s.enabled,
        "status": s.status,
        "status_message": s.status_message,
        # [1.11 F] the stable code of a system message (api.md § [1.11 F] "Message codes")
        **status_codes.field("status_message_code", status_codes.sensor_code(s)),
        # ONTAP 9.12.1P5 round, finding 8: en / he of an infra sensor's message (read time);
        # the key only on an infra sensor (a network sensor's object is unchanged)
        **_message_l10n(s),
        "last_check_at": iso(s.last_check_at),
        # [1.10.0] ש7: `stuck: true` / `stuck_since` only while not checked for N intervals
        # (additive; a sensor that is not stuck has neither key, its status is unchanged)
        **stuck_fields(s, device_enabled),
        "last_status_change_at": iso(s.last_status_change_at),
        "primary_channel": _primary_channel(s, tdef),
        "channels": [
            _with_bounds(channel_out(c), s) for c in ordered_channels(s)
        ],  # [infra-S5] setting-bound thresholds: `effective_thresholds`
        "sort_order": s.sort_order,
        "impact": getattr(s, "impact", None) or "critical",  # [1.3]
        "acknowledgement": acknowledgement_out(s),
        "in_maintenance": bool(in_maintenance),
        # [severity] current problem severity (null: no problem / feature off) and overrides
        "severity": getattr(s, "severity", None),
        "severity_down": getattr(s, "severity_down", None),
        "severity_warning": getattr(s, "severity_warning", None),
        # [if-noise] own overrides and (sensor endpoints) the effective values with their source
        "event_noise": override_of(s),
        "effective_event_noise": effective_noise.out() if effective_noise is not None else None,
        # [grouping] the device incident it is a listed member of and its held notification
        "device_incident_id": (grouping or {}).get("device_incident_id"),
        "pending_notification": (grouping or {}).get("pending_notification"),
        **(
            {"pending_notifications": grouping["pending_notifications"]}
            if grouping is not None and "pending_notifications" in grouping
            else {}
        ),
        "created_at": iso(s.created_at),
        "updated_at": iso(s.updated_at),
    }


def _event_message_l10n(e: Any) -> dict[str, str] | None:
    """[infra] `{en, he}` of an event whose stored (English) message the server can say in both
    languages, read from the message at read time; None for every other event (the client shows
    `message`). Every infra kind (`netmon/infra/event_texts.py` `KINDS`)."""
    if str(e.kind or "").startswith("infra_"):
        from netmon.infra.event_texts import message_l10n

        return message_l10n(e.kind, e.message)
    if e.kind == "system" and str(e.message or "").startswith("Cloud "):
        # [1.11 cloud fixes] E: the cloud devices' own system events (netmon/cloud/texts.py), which
        # exist only while cloud inventory is ON. Every other system event: absent, as before;
        # the flow-log source events of the older flows feature stay English here (OFF-is-today:
        # their 1.8.0 screens are unchanged), their Hebrew is left to the message-code stage.
        from netmon.cloud.texts import message_l10n as cloud_l10n

        return cloud_l10n(e.message)
    return None


def event_out(e: Any) -> dict[str, Any]:
    out = {
        "id": e.id,
        "time": iso(e.time),
        "kind": e.kind,
        "sensor_id": e.sensor_id,
        "device_id": e.device_id,
        "group_id": e.group_id,
        "sensor_name": e.sensor_name,
        "device_name": e.device_name,
        "old_status": e.old_status,
        "new_status": e.new_status,
        "message": e.message,
        "in_maintenance": bool(getattr(e, "in_maintenance", False)),
        "severity": getattr(e, "severity", None),  # [severity]
        # [if-noise] null = shown in the event log; pending / debounced / flapping = hidden
        "noise": getattr(e, "noise", None),
        "flap_count": getattr(e, "flap_count", None),
        "flap_last": iso(getattr(e, "flap_last", None)),
        "flap_end": iso(getattr(e, "flap_end", None)),
        # [grouping]
        "incident_id": getattr(e, "incident_id", None),
        "hold_reason": getattr(e, "hold_reason", None),
        "hold_until": iso(getattr(e, "hold_until", None)),
        "cause_event_id": getattr(e, "cause_event_id", None),
    }
    # [infra] the server's own text in en / he, built at read time from the stored English
    # message; only for the infra kinds that have one, absent otherwise (api.md [infra-F0]: an
    # infra key is never added to a network object)
    l10n = _event_message_l10n(e)
    if l10n is not None:
        out["message_l10n"] = l10n
    # [1.11 F] the stable code of a system text (api.md § [1.11 F] "Message codes"); absent
    # for any other message
    code = status_codes.event_code(e.kind, e.message)
    if code is not None:
        out["message_code"] = code
    return out


def public_channel_config(type_: str, config: dict[str, Any]) -> dict[str, Any]:
    """Channel config as returned by the API (secrets replaced by *_set flags)."""
    if type_ == "telegram":
        return {
            "bot_token": None,
            "bot_token_set": bool(config.get("bot_token")),
            "chat_id": config.get("chat_id"),
            "parse_mode": config.get("parse_mode", "HTML"),
            "disable_notification": bool(config.get("disable_notification", False)),
            "ack_buttons": bool(config.get("ack_buttons", False)),  # [3] chat_ack
            "ack_link": bool(config.get("ack_link", False)),
            "ai_ask": bool(config.get("ai_ask", False)),  # [3b] Telegram /ask (§ 14.8.9)
        }
    if type_ == "email":  # [3] chat_ack link flag (default false on older rows)
        return {
            **config,
            "ack_link": bool(config.get("ack_link", False)),
            "ai_note_email": bool(config.get("ai_note_email", True)),  # [3b] § 14.8.3
        }
    if type_ == "teams":  # [2b-3] the Workflows URL is signed: write-only
        from netmon.alerts.teams import config_out

        return config_out(config)
    if type_ == "webhook":  # [1.8.1] the URL and the header values are write-only
        from netmon.alerts.teams import url_host

        url = config.get("url")
        headers = config.get("headers") or {}
        return {
            "url": None,
            "url_set": bool(url),
            "url_host": url_host(url),
            "headers": dict.fromkeys(headers),
            "headers_set": bool(headers),
            "verify_tls": bool(config.get("verify_tls", True)),
            "timeout_s": int(config.get("timeout_s") or 10),
        }
    return dict(config)


def notification_channel_out(c: Any) -> dict[str, Any]:
    from netmon.services import secretbox

    return {
        "id": c.id,
        "name": c.name,
        "type": c.type,
        "enabled": c.enabled,
        "config": public_channel_config(c.type, secretbox.open_channel(c.type, c.id, c.config)),
        "created_at": iso(c.created_at),
        "updated_at": iso(c.updated_at),
    }


def check_result_out(ev: Any, host: str | None = None) -> dict[str, Any]:
    """[1.10.0] owner item 3: + `cause` / `hints` (additive; None / [] unless the check failed
    on a connection failure; `host` = the checked host, for the hints' values)."""
    from netmon.util import netcause

    nc = (
        netcause.fields(str(ev.message or ""), host=host)
        if ev.status not in ("up", "unknown") and ev.message
        else {"cause": None, "hints": []}
    )
    return {
        "ok": ev.ok,
        "status": ev.status,
        "message": ev.message,
        "duration_ms": round(ev.duration_ms, 3),
        "checked_at": iso(ev.checked_at),
        "channels": [
            {"key": c.key, "unit": c.unit, "value": c.value, "status": c.status}
            for c in ev.channels
        ],
        **nc,
    }


def page(items: list[Any], total: int, page_no: int, page_size: int) -> dict[str, Any]:
    return {"items": items, "total": total, "page": page_no, "page_size": page_size}
