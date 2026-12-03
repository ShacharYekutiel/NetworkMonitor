"""Runtime settings stored in the `settings` table, with code defaults."""

from __future__ import annotations

import copy
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from netmon.assistant.config import SCALAR_DEFAULTS as ASSISTANT_DEFAULTS
from netmon.flows.settings import DEFAULTS as FLOW_DEFAULTS
from netmon.models import Setting
from netmon.schemas.operations import OPERATIONS_KEYS
from netmon.schemas.operations import SETTINGS_DEFAULTS as OPERATIONS_DEFAULTS
from netmon.services import secretbox
from netmon.services.alert_grouping import SETTINGS_DEFAULTS as GROUPING_DEFAULTS
from netmon.services.features import FEATURES
from netmon.services.home_map import DEFAULT as HOME_MAP_DEFAULT
from netmon.services.security import DEFAULTS as SECURITY_DEFAULTS
from netmon.services.settings_p3c import DEFAULTS as P3C_DEFAULTS
from netmon.services.severity import DEFAULT_MAPPING as SEVERITY_DEFAULT_MAPPING

DEFAULTS: dict[str, Any] = {
    "smtp": {
        "host": "",
        "port": 587,
        "security": "starttls",
        "username": None,
        "password": None,
        "from_address": "",
        "from_name": "NetworkMonitor",
    },
    "retention_days": 90,
    "event_retention_days": 365,
    "default_interval_s": 60,
    "default_language": "en",
    "public_base_url": None,
    # [2b-1]; the timezone default is computed (TZ when valid, else UTC), see defaults()
    "timezone": None,
    "topology_refresh_min": 30,
    # [2b-2] switch ports view
    "port_inventory_min": 10,
    "uplink_mac_threshold": 5,
    "port_mac_retention_days": 30,
    "reverse_dns": True,
    # [2b-3] Active Directory (data-model § LDAP settings) and audit retention
    "ldap": {
        "servers": [],
        "security": "ldaps",
        "tls_verify": True,
        "domain": "",
        "netbios_domain": "",
        "base_dn": "",
        "bind_dn": "",
        "bind_password_enc": None,
        "admin_group_dn": "",
        "viewer_group_dn": "",
        "timeout_s": 5,
    },
    "audit_retention_days": 365,
    # [2b-3] feature toggles (all OFF by default, also after an upgrade) and ingestion
    **{f"feature_{n}_enabled": False for n in FEATURES},
    "trap_retention_days": 30,
    "syslog_retention_days": 30,
    "trap_community_check": "any",
    "trap_communities": [],
    "trap_v3_users": [],
    # [1.8.1] new installations drop syslog / traps from addresses that are not a device;
    # migration 0028 stores "store" (the earlier default) for an existing installation
    "ingest_unknown_sources": "drop",
    # [1.8.1] at most this many senders of dropped unknown-source messages are listed (the
    # table `ingest_dropped_sources` and the in-memory pending set): anyone can send UDP with
    # any (spoofed) source address, so the list must not grow without bound; the least
    # recently seen sender is evicted first; 0 = do not record dropped senders
    "ingest_dropped_sources_max": 1000,
    "ingest_ignored_sources": [],
    # [1.2.1] repetitive traps: keep only the newest N per source and OID (OFF by default)
    "trap_collapse_enabled": False,
    "trap_collapse_oids": [
        "1.3.6.1.4.1.25506.2.38.1.6.3.0.1",
        "1.3.6.1.2.1.192.0.1",
    ],
    "trap_collapse_keep": 10,
    # [syslog-protection] ON by default (an upgrade changes behaviour: docs/production.md);
    # the filter rules live in the `syslog_filters` table (empty by default)
    "syslog_dedup_enabled": True,
    "syslog_dedup_window_s": 60,
    "syslog_rate_limit_enabled": True,
    "syslog_rate_limit_per_min": 3000,
    "trap_names_version": "",  # internal: OID name table version of the stored trap names
    "flap_threshold": 5,
    "flap_window_min": 10,
    "flap_quiet_min": 15,
    "event_linkdown_scope": "important",
    # [1.3] important ports: trunk = mode trunk with >= N tagged VLANs; trunks count for the
    # link-down / flapping scope "important"
    "trunk_min_tagged_vlans": 2,
    "event_linkdown_include_trunks": True,
    # [if-noise] sensor event noise (ON by default; netmon.services.event_noise) and the
    # important-port criteria (netmon.ports.importance; an upgraded install gets
    # `critical_sensor` added by migration 0020, the pre-upgrade meaning)
    "sensor_event_debounce_enabled": True,
    "sensor_event_debounce_polls": 1,
    "sensor_event_debounce_min_s": 0,
    "sensor_event_flap_enabled": True,
    "important_port_criteria": ["uplink", "lag", "trunk", "irf"],
    "important_port_description_pattern": "",
    # [1.8.1] marking a port important creates its interface sensor, removing the mark deletes
    # it (netmon.ports.mark_sensor); ON also after an upgrade (a fix, not a new feature)
    "important_port_auto_sensor": True,
    # [1.8.1] read-only: written by migration 0028 when it turned `egress_allow_loopback` on
    # ({"at", "targets": [{"kind", "host"}]}); cleared when an admin saves that setting
    "egress_allow_loopback_auto": None,
    # internal: version of the one-time interface-sensor impact backfill that has run
    "impact_backfill_version": "",
    "siem_targets": [],
    # [3] config backup (data-model § [3] Settings keys)
    "config_backup_time": "02:47",
    "config_backup_window_min": 60,
    "config_backup_concurrency": 4,
    "config_backup_timeout_s": 120,
    "config_backup_mask_secrets": True,
    "config_backup_max_versions": 100,
    "config_backup_min_versions": 10,
    "config_backup_retention_days": 365,
    # [backup-report] 1.8.0: alert on the first failed backup (was 2; an install that never
    # saved the key follows the new default); one report per backup run (ON)
    "config_backup_fail_threshold": 1,
    "config_backup_run_report": True,
    "config_change_alert": False,
    "config_change_clear_min": 60,
    # [3] new-device alerts (newdev_learning_until: set by the first ON, read-only in the API)
    "newdev_learning_days": 7,
    "newdev_learning_until": None,
    "newdev_scope_group_ids": [],
    "newdev_ignore_random_macs": True,
    "newdev_condition_clear_min": 1440,
    "newdev_forget_after_days": 0,
    # [3] flow collector (netmon.flows.settings)
    **FLOW_DEFAULTS,
    # [3] SSO objects, reports, chat acknowledge (netmon.services.settings_p3c)
    **P3C_DEFAULTS,
    # [3b] assistant scalar keys (the `assistant` / `assistant_kb` objects are served by
    # /api/assistant/settings and /api/assistant/knowledge, netmon.assistant.config)
    **ASSISTANT_DEFAULTS,
    # [1.4.1] security hardening (netmon.services.security)
    **SECURITY_DEFAULTS,
    # [premium] home network map (GET/PUT /api/settings/home-map, netmon.services.home_map)
    "home_map": copy.deepcopy(HOME_MAP_DEFAULT),
    # [severity] GET/PUT /api/settings/severity-mapping (netmon.services.severity)
    "severity_mapping": dict(SEVERITY_DEFAULT_MAPPING),
    "severity_in_subject": False,  # [severity] the email subject names the severity
    # [grouping] per-device alert grouping (ON by default, also after an upgrade) and the
    # held-notification events (netmon.services.alert_grouping)
    **GROUPING_DEFAULTS,
    # [notif-log] notification send log (netmon.services.notification_log)
    "notification_log_retention_days": 30,
    "notification_log_unmatched": True,
    # [ws-burst] per-socket WebSocket outbox (netmon.realtime.hub): at most this many frames wait
    # for one socket before the waiting state frames are replaced by one `resync`; a send that
    # makes no progress for this long closes the socket
    "ws_queue_max_frames": 10_000,
    "ws_send_timeout_s": 30,
    # [ops] My operations, large actions and exports (netmon.schemas.operations: ranges;
    # data-model.md § [ops] Settings keys: reasons). The former fixed ceilings are the
    # defaults (discovery_keep_scans: 200 instead of 20, owner decision: keeps more scans)
    **OPERATIONS_DEFAULTS,
}

# [if-noise] plain keys written by PUT /api/settings as they come (validated by the schema)
NOISE_KEYS = (
    "sensor_event_debounce_enabled",
    "sensor_event_debounce_polls",
    "sensor_event_debounce_min_s",
    "sensor_event_flap_enabled",
)
IMPORTANT_PORT_KEYS = ("important_port_criteria", "important_port_description_pattern")
PORT_SENSOR_KEYS = ("important_port_auto_sensor",)  # [1.8.1] plain keys
GROUPING_KEYS = tuple(GROUPING_DEFAULTS)  # [grouping] plain keys written by PUT /api/settings
# [notif-log] plain keys written by PUT /api/settings
NOTIF_LOG_KEYS = ("notification_log_retention_days", "notification_log_unmatched")
REALTIME_KEYS = ("ws_queue_max_frames", "ws_send_timeout_s")  # [ws-burst] plain keys

# [3] plain keys written by PUT /api/settings as they come (validated by the schema mixins)
CONFIG_BACKUP_KEYS = (
    "config_backup_time",
    "config_backup_window_min",
    "config_backup_concurrency",
    "config_backup_timeout_s",
    "config_backup_mask_secrets",
    "config_backup_max_versions",
    "config_backup_min_versions",
    "config_backup_retention_days",
    "config_backup_fail_threshold",
    "config_backup_run_report",  # [backup-report]
    "config_change_alert",
    "config_change_clear_min",
)
NEWDEV_KEYS = (
    "newdev_learning_days",
    "newdev_scope_group_ids",
    "newdev_ignore_random_macs",
    "newdev_condition_clear_min",
    "newdev_forget_after_days",
)

MERGED_OBJECTS = ("smtp", "ldap", "kerberos", "oidc")  # stored objects merged over their defaults


def defaults() -> dict[str, Any]:
    from netmon.services.maintenance import default_timezone

    out = copy.deepcopy(DEFAULTS)
    out["timezone"] = default_timezone()
    return out


async def get_all(session: AsyncSession) -> dict[str, Any]:
    """[1.4.2] Values are returned decrypted (netmon.services.secretbox); never pass them to
    a log line or the assistant as they are (`settings_out` masks the secrets)."""
    out = defaults()
    for row in (await session.execute(select(Setting))).scalars():
        value = secretbox.open_setting(row.key, row.value)
        if row.key in MERGED_OBJECTS and isinstance(value, dict):
            out[row.key] = {**out[row.key], **value}
        elif row.key in out:
            out[row.key] = value
    return out


async def get(session: AsyncSession, key: str) -> Any:
    row = await session.get(Setting, key)
    if row is None:
        return defaults()[key]
    value = secretbox.open_setting(key, row.value)
    if key in MERGED_OBJECTS and isinstance(value, dict):
        return {**copy.deepcopy(DEFAULTS[key]), **value}
    return value


async def put(session: AsyncSession, key: str, value: Any) -> None:
    value = secretbox.seal_setting(key, value)  # [1.4.2] secrets encrypted at rest
    stmt = insert(Setting).values(key=key, value=value)
    stmt = stmt.on_conflict_do_update(index_elements=[Setting.key], set_={"value": value})
    await session.execute(stmt)


async def ensure_defaults(session: AsyncSession) -> None:
    existing = set((await session.execute(select(Setting.key))).scalars())
    for key, value in defaults().items():
        if key not in existing:
            await put(session, key, copy.deepcopy(value))


def settings_out(values: dict[str, Any], secret_key: str | None = None) -> dict[str, Any]:
    """API shape. `secret_key` lets the [2b-3] `ldap` object report an unreadable stored bind
    password (`bind_password_unreadable`)."""
    from netmon.auth.ldap_config import ldap_out

    smtp = dict(values["smtp"])
    smtp["password_set"] = bool(smtp.get("password"))
    smtp["password"] = None
    return {
        "smtp": {
            k: smtp.get(k)
            for k in (
                "host",
                "port",
                "security",
                "username",
                "password",
                "password_set",
                "from_address",
                "from_name",
            )
        },
        "retention_days": values["retention_days"],
        "event_retention_days": values["event_retention_days"],
        "default_interval_s": values["default_interval_s"],
        "default_language": values["default_language"],
        "public_base_url": values["public_base_url"],
        "timezone": values["timezone"],
        "topology_refresh_min": values["topology_refresh_min"],
        "port_inventory_min": values["port_inventory_min"],
        "uplink_mac_threshold": values["uplink_mac_threshold"],
        "port_mac_retention_days": values["port_mac_retention_days"],
        "reverse_dns": values["reverse_dns"],
        # [2b-3]
        "ldap": ldap_out(values["ldap"], secret_key),
        "audit_retention_days": values["audit_retention_days"],
        **ingest_settings_out(values),
        # [3]
        **{k: values[k] for k in (*CONFIG_BACKUP_KEYS, *NEWDEV_KEYS)},
        **{k: values[k] for k in FLOW_DEFAULTS},  # [3] flows
        "newdev_learning_until": values.get("newdev_learning_until"),
        # [3] reports / chat ack (kerberos / oidc: GET /api/sso/*, never here)
        **{
            k: values[k]
            for k in ("report_retention_days", "chat_ack_ttl_h", "telegram_poll_timeout_s")
        },
        **{k: values[k] for k in ASSISTANT_DEFAULTS},  # [3b]
        **{k: values[k] for k in SECURITY_DEFAULTS},  # [1.4.1]
        **{k: values[k] for k in (*NOISE_KEYS, *IMPORTANT_PORT_KEYS)},  # [if-noise]
        **{k: values[k] for k in PORT_SENSOR_KEYS},  # [1.8.1]
        "egress_allow_loopback_auto": values.get("egress_allow_loopback_auto"),  # [1.8.1]
        **{k: values[k] for k in GROUPING_KEYS},  # [grouping]
        **{k: values[k] for k in NOTIF_LOG_KEYS},  # [notif-log]
        **{k: values[k] for k in REALTIME_KEYS},  # [ws-burst]
        **{k: values[k] for k in OPERATIONS_KEYS},  # [ops]
    }


def ingest_settings_out(values: dict[str, Any]) -> dict[str, Any]:
    """[2b-3] feature toggles and ingestion keys (secrets write-only)."""
    out: dict[str, Any] = {
        f"feature_{n}_enabled": bool(values[f"feature_{n}_enabled"]) for n in FEATURES
    }
    users = [
        {
            "username": u.get("username"),
            "security_level": u.get("security_level"),
            "auth_protocol": u.get("auth_protocol"),
            "auth_key": None,
            "auth_key_set": bool(u.get("auth_key")),
            "priv_protocol": u.get("priv_protocol"),
            "priv_key": None,
            "priv_key_set": bool(u.get("priv_key")),
        }
        for u in values.get("trap_v3_users") or []
    ]
    out.update(
        {
            "trap_retention_days": values["trap_retention_days"],
            "syslog_retention_days": values["syslog_retention_days"],
            "trap_community_check": values["trap_community_check"],
            "trap_communities": None,
            "trap_communities_count": len(values.get("trap_communities") or []),
            "trap_v3_users": users,
            "ingest_unknown_sources": values["ingest_unknown_sources"],
            "ingest_dropped_sources_max": int(values.get("ingest_dropped_sources_max", 1000)),
            "ingest_ignored_sources": list(values.get("ingest_ignored_sources") or []),
            "trap_collapse_enabled": bool(values.get("trap_collapse_enabled", False)),
            "trap_collapse_oids": list(values.get("trap_collapse_oids") or []),
            "trap_collapse_keep": int(values.get("trap_collapse_keep") or 10),
            "syslog_dedup_enabled": bool(values.get("syslog_dedup_enabled", True)),
            "syslog_dedup_window_s": int(values.get("syslog_dedup_window_s") or 60),
            "syslog_rate_limit_enabled": bool(values.get("syslog_rate_limit_enabled", True)),
            "syslog_rate_limit_per_min": int(values.get("syslog_rate_limit_per_min") or 3000),
            "flap_threshold": values["flap_threshold"],
            "flap_window_min": values["flap_window_min"],
            "flap_quiet_min": values["flap_quiet_min"],
            "event_linkdown_scope": values["event_linkdown_scope"],
            "trunk_min_tagged_vlans": int(values.get("trunk_min_tagged_vlans") or 2),  # [1.3]
            "event_linkdown_include_trunks": bool(
                values.get("event_linkdown_include_trunks", True)
            ),
            "siem_targets": list(values.get("siem_targets") or []),
        }
    )
    return out
