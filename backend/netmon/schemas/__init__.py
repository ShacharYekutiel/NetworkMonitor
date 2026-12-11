"""Pydantic request models mirroring docs/api.md (responses are built in services/serialize.py
with exactly the api.md field names)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from netmon.auth.ldap_config import LdapSettingsIn
from netmon.aws.flowlogs.settings import FlowLogSettingsMixin
from netmon.flows.settings import FlowSettingsMixin
from netmon.schemas.assistant import Phase3bSettingsMixin
from netmon.schemas.grouping import AlertGroupingIn, GroupingSettingsMixin  # noqa: F401
from netmon.schemas.infra_settings import InfraSettingsPut  # [dash-D1] D1-B9
from netmon.schemas.ingest import IngestSettingsMixin, source_addresses
from netmon.schemas.noise import (  # noqa: F401 - re-exported
    BulkEventNoiseIn,
    EventNoiseIn,
    NoiseSettingsMixin,
)
from netmon.schemas.operations import OperationsSettingsMixin
from netmon.schemas.phase3 import (
    ConfigBackupSettingsMixin,
    NewdevSettingsMixin,
    Phase3FeaturesMixin,
    SshCredentialsIn,
)
from netmon.schemas.phase3c import Phase3CSettingsMixin
from netmon.schemas.realtime import RealtimeSettingsMixin
from netmon.schemas.security import SecuritySettingsMixin
from netmon.services.update_check import UpdateCheckSettingsMixin  # [1.10.0] owner item 8

USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{3,64}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

Role = Literal["admin", "viewer"]
Language = Literal["en", "he"]
StatusLit = Literal["up", "warning", "down", "paused", "unknown", "unreachable"]
InventoryMode = Literal["auto", "on", "off"]  # [2b-2]
Impact = Literal["critical", "warning", "none"]  # [1.3]
Severity = Literal["critical", "major", "minor", "warning", "info"]  # [severity]


class _In(BaseModel):
    model_config = ConfigDict(extra="ignore")


def _email(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    if v == "":
        return None
    if len(v) > 255 or not EMAIL_RE.match(v):
        raise ValueError("invalid email address")
    return v


def _username(v: str) -> str:
    if not USERNAME_RE.match(v):
        raise ValueError("must be 3-64 characters: letters, digits, '.', '_' or '-'")
    return v


# ---------------------------------------------------------------- setup / auth / users
def _tz(v: str | None) -> str | None:
    from netmon.services.maintenance import valid_timezone

    if v is None:
        return None
    if not valid_timezone(v):
        raise ValueError("must be a valid IANA time zone name (e.g. Asia/Jerusalem)")
    return v


class SetupIn(_In):
    username: str
    password: str = Field(min_length=8, max_length=128)
    email: str | None = None
    language: Language = "en"
    # [2b-1] the browser zone; an invalid value is ignored by the setup endpoint (logged)
    timezone: str | None = Field(default=None, max_length=128)
    # [1.8.1] the one-time setup token (server log / data-dir file `setup-token`)
    setup_token: str | None = Field(default=None, max_length=256)

    _u = field_validator("username")(lambda cls, v: _username(v))
    _e = field_validator("email")(lambda cls, v: _email(v))


class LoginIn(_In):
    # [2b-3] AD names: `user`, `DOMAIN\\user`, `user@suffix` (1-256 chars)
    username: str = Field(min_length=1, max_length=256)
    password: str = Field(max_length=1024)


class MePatch(_In):
    email: str | None = None
    language: Language | None = None
    # [prefs] partial object merged key by key (null removes a key); whitelist and types in
    # services/preferences.py. `preferences: null` = no change.
    preferences: dict[str, Any] | None = None

    _e = field_validator("email")(lambda cls, v: _email(v))

    @field_validator("preferences", mode="before")
    @classmethod
    def _prefs(cls, v: Any) -> Any:
        from netmon.services.preferences import validate_patch

        return None if v is None else validate_patch(v)


class MePreferencesPatch(_In):
    """[1.9] `PATCH /api/auth/me/preferences`: a JSON merge patch of the caller's preferences
    (validated after the merge, services/preferences.py `merge_patch`). null / {} = no change."""

    preferences: dict[str, Any] | None = None


class LogoutIn(_In):
    """[1.4.1] `everywhere`: end every session of the user, not only this one. [1.8.1]
    `revoke_api_tokens` (with `everywhere`, default true): also revoke the user's API tokens."""

    everywhere: bool = False
    revoke_api_tokens: bool = True


class ChangePasswordIn(_In):
    current_password: str = Field(max_length=128)
    new_password: str = Field(min_length=8, max_length=128)
    # [1.8.1] a new password also revokes the user's API tokens (false keeps them)
    revoke_api_tokens: bool = True


class UserCreate(_In):
    username: str
    password: str = Field(min_length=8, max_length=128)
    email: str | None = None
    role: Role = "viewer"
    language: Language = "en"

    _u = field_validator("username")(lambda cls, v: _username(v))
    _e = field_validator("email")(lambda cls, v: _email(v))


class UserPatch(_In):
    email: str | None = None
    role: Role | None = None
    language: Language | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=128)
    # [1.8.1] with `password`: also revoke the user's API tokens (false keeps them)
    revoke_api_tokens: bool = True

    _e = field_validator("email")(lambda cls, v: _email(v))


# ---------------------------------------------------------------- SNMP credentials
class SnmpIn(_In):
    version: Literal["v1", "v2c", "v3"] = "v2c"
    port: int = Field(default=161, ge=1, le=65535)
    timeout_s: int = Field(default=2, ge=1, le=30)
    retries: int = Field(default=1, ge=0, le=5)
    community: str | None = Field(default=None, max_length=255)  # write-only secret
    v3_username: str | None = Field(default=None, max_length=64)
    v3_security_level: Literal["noAuthNoPriv", "authNoPriv", "authPriv"] | None = None
    v3_auth_protocol: Literal["MD5", "SHA", "SHA224", "SHA256", "SHA384", "SHA512"] | None = None
    v3_auth_key: str | None = None
    v3_priv_protocol: Literal["DES", "AES128", "AES192", "AES256"] | None = None
    v3_priv_key: str | None = None

    @field_validator("v3_auth_key", "v3_priv_key")
    @classmethod
    def _secret(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return v
        if not 8 <= len(v) <= 64:
            raise ValueError("must be 8-64 characters")
        return v


# ---------------------------------------------------------------- [2b-1] dependencies
class DependencyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["inherit", "none", "device", "infra"]  # [infra-S1] infra: the VM's host
    device_id: int | None = None
    sensor_id: int | None = None


class DependencyBulkItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_id: int
    dependency: DependencyIn


class DependencyBulkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[DependencyBulkItem] = Field(min_length=1, max_length=1000)

    @field_validator("items")
    @classmethod
    def _unique(cls, v: list[DependencyBulkItem]) -> list[DependencyBulkItem]:
        ids = [i.device_id for i in v]
        if len(set(ids)) != len(ids):
            raise ValueError("device_id values must be unique")
        return v


class TreeMoveIn(BaseModel):
    """[tree-move] `POST /api/tree/move`: devices and groups into one target group (or the top
    level for groups: `target_group_id: null`)."""

    model_config = ConfigDict(extra="forbid")
    # [ops] no ceiling here: POST /api/tree/move checks tree_move_sync_max_devices / _groups
    # (settings); the `tree.move` operation kind has none
    device_ids: list[int] = Field(default_factory=list)
    group_ids: list[int] = Field(default_factory=list)
    target_group_id: int | None = Field(...)


# ---------------------------------------------------------------- groups / devices
class GroupCreate(_In):
    name: str = Field(min_length=1, max_length=128)
    parent_id: int | None = None
    description: str = Field(default="", max_length=10000)
    snmp_credentials: SnmpIn | None = None
    sort_order: int = 0
    dependency: DependencyIn | None = None
    ssh_credentials: SshCredentialsIn | None = None  # [3]
    event_noise: EventNoiseIn | None = None  # [if-noise] overrides (omitted = unchanged)
    snmp_profile_id: int | None = None  # [profiles]
    ssh_profile_id: int | None = None  # [profiles]
    alert_grouping: AlertGroupingIn | None = None  # [grouping] overrides (omitted = unchanged)


class GroupPatch(_In):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    parent_id: int | None = None
    description: str | None = Field(default=None, max_length=10000)
    snmp_credentials: SnmpIn | None = None
    sort_order: int | None = None
    dependency: DependencyIn | None = None
    ssh_credentials: SshCredentialsIn | None = None  # [3] null = inherit
    event_noise: EventNoiseIn | None = None  # [if-noise] overrides (omitted = unchanged)
    snmp_profile_id: int | None = None  # [profiles] (api.md request-mode table)
    ssh_profile_id: int | None = None  # [profiles]
    alert_grouping: AlertGroupingIn | None = None  # [grouping] overrides (omitted = unchanged)


def validate_http_url(v: str) -> str:
    """An absolute http(s) URL with a host and a valid port, parseable by httpx."""
    from urllib.parse import urlsplit

    import httpx

    v = v.strip()
    if not re.match(r"^https?://\S+$", v, re.IGNORECASE):
        raise ValueError("must start with http:// or https://")
    try:
        parts = urlsplit(v)
        _ = parts.port  # raises on a bad port
        httpx.URL(v)
    except (ValueError, httpx.InvalidURL) as exc:
        raise ValueError(f"invalid URL: {exc}") from exc
    if not parts.hostname:
        raise ValueError("the URL has no host")
    return v


HOST_RE = re.compile(r"^[A-Za-z0-9._:%\-\[\]]+$")


def _host(v: str) -> str:
    v = v.strip()
    if not v or len(v) > 255 or not HOST_RE.match(v) or v.startswith("-"):
        raise ValueError("must be a hostname, IPv4 or IPv6 address")
    return v.strip("[]")


def _if_indexes(v: list[int] | None) -> list[int] | None:
    """[3] newdev_excluded_ports: positive ifIndexes, deduplicated, sorted."""
    if v is None:
        return v
    for x in v:
        if not 1 <= int(x) <= 2_147_483_647:
            raise ValueError("ifIndexes must be positive")
    return sorted(set(v))


InfraKind = Literal["server", "hypervisor", "vm", "storage", "bmc", "service"]  # [infra-F0]


class DeviceCreate(_In):
    group_id: int
    name: str = Field(min_length=1, max_length=128)
    host: str
    description: str = Field(default="", max_length=10000)
    enabled: bool = True
    snmp_credentials: SnmpIn | None = None
    sort_order: int = 0
    auto_sensors: list[str] = Field(default_factory=list)
    dependency: DependencyIn | None = None
    port_inventory: InventoryMode = "auto"  # [2b-2]
    arp_collect: InventoryMode = "auto"  # [2b-2]
    source_addresses: list[str] = Field(default_factory=list)  # [2b-3]
    # [3] config backup and new-device alerts
    ssh_credentials: SshCredentialsIn | None = None
    config_backup: InventoryMode = "auto"
    config_backup_driver: str | None = Field(default=None, max_length=64)
    newdev_excluded_ports: list[int] = Field(default_factory=list, max_length=256)
    event_noise: EventNoiseIn | None = None  # [if-noise] overrides (omitted = unchanged)
    snmp_profile_id: int | None = None  # [profiles]
    ssh_profile_id: int | None = None  # [profiles]
    alert_grouping: AlertGroupingIn | None = None  # [grouping] overrides (omitted = unchanged)
    infra_kind: InfraKind | None = None  # [infra-F0] null = a network device

    _h = field_validator("host")(lambda cls, v: _host(v))
    _sa = field_validator("source_addresses")(lambda cls, v: source_addresses(v))
    _nex = field_validator("newdev_excluded_ports")(lambda cls, v: _if_indexes(v))


class DevicePatch(_In):
    group_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=128)
    host: str | None = None
    description: str | None = Field(default=None, max_length=10000)
    enabled: bool | None = None
    snmp_credentials: SnmpIn | None = None
    sort_order: int | None = None
    dependency: DependencyIn | None = None
    port_inventory: InventoryMode | None = None  # [2b-2]
    arp_collect: InventoryMode | None = None  # [2b-2]
    source_addresses: list[str] | None = None  # [2b-3]
    # [3]
    ssh_credentials: SshCredentialsIn | None = None  # null = inherit
    config_backup: InventoryMode | None = None
    config_backup_driver: str | None = Field(default=None, max_length=64)  # null = auto
    newdev_excluded_ports: list[int] | None = Field(default=None, max_length=256)
    event_noise: EventNoiseIn | None = None  # [if-noise] overrides (omitted = unchanged)
    snmp_profile_id: int | None = None  # [profiles] (api.md request-mode table)
    ssh_profile_id: int | None = None  # [profiles]
    alert_grouping: AlertGroupingIn | None = None  # [grouping] overrides (omitted = unchanged)
    infra_kind: InfraKind | None = None  # [infra-F0] omitted = unchanged, null = clear

    _sa = field_validator("source_addresses")(lambda cls, v: source_addresses(v))
    _nex = field_validator("newdev_excluded_ports")(lambda cls, v: _if_indexes(v))

    @field_validator("port_inventory", "arp_collect", "config_backup")
    @classmethod
    def _mode_not_null(cls, v: str | None) -> str:
        # omitted = unchanged; an explicit null is invalid (only auto | on | off)
        if v is None:
            raise ValueError("must be one of 'auto', 'on', 'off'")
        return v

    @field_validator("host")
    @classmethod
    def _hv(cls, v: str | None) -> str | None:
        return None if v is None else _host(v)


# ---------------------------------------------------------------- sensors
class SensorCreate(_In):
    device_id: int
    name: str | None = Field(default=None, max_length=128)
    type: str
    config: dict[str, Any] = Field(default_factory=dict)
    interval_s: int | None = Field(default=None, ge=10, le=86400)
    enabled: bool = True
    sort_order: int = 0
    channels: list[dict[str, Any]] | None = None
    # [1.3] null/absent: snmp_interface by port importance, every other type critical
    impact: Impact | None = None
    # [severity] optional overrides (null = the mapping / event rule decides)
    severity_down: Severity | None = None
    severity_warning: Severity | None = None
    event_noise: EventNoiseIn | None = None  # [if-noise] overrides (omitted = unchanged)


class SensorPatch(_In):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    type: str | None = None
    config: dict[str, Any] | None = None
    interval_s: int | None = Field(default=None, ge=10, le=86400)
    enabled: bool | None = None
    sort_order: int | None = None
    channels: list[dict[str, Any]] | None = None
    impact: Impact | None = None  # [1.3]
    severity_down: Severity | None = None  # [severity] null clears the override
    severity_warning: Severity | None = None
    event_noise: EventNoiseIn | None = None  # [if-noise] overrides (omitted = unchanged)


class BulkImpactIn(_In):
    """[1.3] POST /api/sensors/bulk-impact"""

    # [ops] no ceiling here: the endpoint checks `sensor_bulk_sync_max` (setting); the
    # operation kind has none (the request body limit bounds the list)
    sensor_ids: list[int] = Field(min_length=1)
    impact: Impact


class BulkSeverityIn(_In):
    """[severity] POST /api/sensors/bulk-severity: an omitted key keeps each sensor's value,
    null clears the override, a level sets it."""

    model_config = ConfigDict(extra="forbid")
    # [ops] no ceiling here: the endpoint checks `sensor_bulk_sync_max` (setting); the
    # operation kind has none (the request body limit bounds the list)
    sensor_ids: list[int] = Field(min_length=1)
    severity_down: Severity | None = None
    severity_warning: Severity | None = None


class BulkDeleteIn(_In):
    """POST /api/sensors/bulk-delete"""

    # [ops] no ceiling here: the endpoint checks `sensor_bulk_sync_max` (setting); the
    # operation kind has none (the request body limit bounds the list)
    sensor_ids: list[int] = Field(min_length=1)


class SensorTestIn(_In):
    device_id: int | None = None
    host: str | None = None
    type: str
    config: dict[str, Any] = Field(default_factory=dict)
    snmp_credentials: SnmpIn | None = None
    channels: list[dict[str, Any]] | None = None

    @field_validator("host")
    @classmethod
    def _hv(cls, v: str | None) -> str | None:
        return None if v is None else _host(v)


# ---------------------------------------------------------------- notifications / alerts
ChannelType = Literal["email", "webhook", "telegram", "teams"]


class NotificationChannelCreate(_In):
    name: str = Field(min_length=1, max_length=128)
    type: ChannelType
    enabled: bool = True
    config: dict[str, Any]


class NotificationChannelPatch(_In):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    type: ChannelType | None = None
    enabled: bool | None = None
    config: dict[str, Any] | None = None


class EmailConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    to: list[str] = Field(min_length=1, max_length=20)
    ack_link: bool = False  # [3] chat_ack: "Acknowledge" link in problem mails
    ai_note_email: bool = True  # [3b] AI note as a threaded reply (§ 14.8.3)

    @field_validator("to")
    @classmethod
    def _to(cls, v: list[str]) -> list[str]:
        out = []
        for a in v:
            e = _email(a)
            if e is None:
                raise ValueError("invalid email address")
            out.append(e)
        return out


class WebhookConfig(BaseModel):
    """[1.8.1] `url` and the header values are write-only secrets (webhook URLs commonly embed
    a token): None = keep on PATCH; in `headers` a null value keeps that header's stored value
    and an omitted header is removed. Responses carry `url: null`, `url_set`, `url_host` and
    the header names with null values (`headers_set`)."""

    model_config = ConfigDict(extra="forbid")
    url: str | None = Field(default=None, max_length=2048)
    headers: dict[str, str | None] | None = Field(default=None, max_length=50)
    verify_tls: bool = True
    timeout_s: int = Field(default=10, ge=1, le=60)
    # response-only keys a client may echo back; ignored
    url_set: bool | None = None
    url_host: str | None = None
    headers_set: bool | None = None

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return v
        return validate_http_url(v)


TELEGRAM_TOKEN_RE = re.compile(r"^\d{3,20}:[A-Za-z0-9_-]{20,100}$")
TELEGRAM_CHAT_RE = re.compile(r"^(-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{3,31})$")


class TelegramConfig(BaseModel):
    """Telegram channel config. `bot_token` is a write-only secret (None = keep on PATCH)."""

    model_config = ConfigDict(extra="forbid")
    bot_token: str | None = None
    bot_token_set: bool | None = None  # ignored on input
    chat_id: str = Field(max_length=64)
    parse_mode: Literal["HTML"] | None = "HTML"
    disable_notification: bool = False
    ack_buttons: bool = False  # [3] chat_ack: inline "Acknowledge" button (callback)
    ack_link: bool = False  # [3] chat_ack: URL button to the ack page (without ack_buttons)
    ai_ask: bool = False  # [3b] `/ask` to this bot (feature ai_chat_ask, § 14.8.9)

    @field_validator("bot_token")
    @classmethod
    def _token(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return v
        if not TELEGRAM_TOKEN_RE.match(v):
            raise ValueError("invalid bot token format")
        return v

    @field_validator("chat_id")
    @classmethod
    def _chat(cls, v: str) -> str:
        v = v.strip()
        if not TELEGRAM_CHAT_RE.match(v):
            raise ValueError("must be a numeric chat id or @channelname")
        return v


class TeamsConfig(BaseModel):
    """[2b-3] Teams Workflows webhook. `url` is a write-only secret (None = keep on PATCH)."""

    model_config = ConfigDict(extra="forbid")
    url: str | None = Field(default=None, max_length=2048)
    # response-only keys a client may echo back; ignored
    url_set: bool | None = None
    url_host: str | None = None
    legacy: bool | None = None
    ack_link: bool = True  # [3] chat_ack: Action.OpenUrl to the ack page

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return v
        v = validate_http_url(v)
        if not v.lower().startswith("https://"):
            raise ValueError("must start with https://")
        return v


class RuleScopeIn(_In):
    """[scope] api.md `RuleScope` (missing lists = [])."""

    mode: Literal["all", "selected"]
    sensor_ids: list[int] = Field(default_factory=list, max_length=10000)
    sensor_types: list[str] = Field(default_factory=list, max_length=50)
    group_ids: list[int] = Field(default_factory=list, max_length=1000)
    device_ids: list[int] = Field(default_factory=list, max_length=10000)


class ScopePreviewIn(_In):
    """[scope] `POST /api/alert-rules/scope-preview`."""

    scope: RuleScopeIn
    limit: int = Field(default=50, ge=1, le=200)


class AlertRuleCreate(_In):
    name: str = Field(min_length=1, max_length=128)
    sensor_id: int | None = None  # legacy; `scope` wins ([scope])
    scope: RuleScopeIn | None = None  # [scope] None = from `sensor_id`
    on_statuses: list[Literal["down", "warning", "up"]] = Field(min_length=1)
    delay_s: int = Field(default=0, ge=0, le=86400)
    enabled: bool = True
    channel_ids: list[int] = Field(min_length=1)
    escalation_after_s: int | None = Field(default=None, ge=60, le=604800)  # [2b-1]
    escalation_channel_ids: list[int] = Field(default_factory=list, max_length=100)
    repeat_every_s: int | None = Field(default=None, ge=300, le=604800)
    ai_note: bool = False  # [3b] AI note after the problem notification (§ 14.8.3)
    severities: list[Severity] = Field(default_factory=list, max_length=5)  # [severity] [] = all
    grouping_mode: Literal["wait", "immediate"] | None = None  # [grouping] null = global mode


class AlertRulePatch(_In):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    sensor_id: int | None = None  # legacy; `scope` wins ([scope])
    scope: RuleScopeIn | None = None  # [scope] replaces the whole scope; null -> 422
    on_statuses: list[Literal["down", "warning", "up"]] | None = Field(default=None, min_length=1)
    delay_s: int | None = Field(default=None, ge=0, le=86400)
    enabled: bool | None = None
    channel_ids: list[int] | None = Field(default=None, min_length=1)
    escalation_after_s: int | None = Field(default=None, ge=60, le=604800)  # [2b-1]
    escalation_channel_ids: list[int] | None = Field(default=None, max_length=100)
    repeat_every_s: int | None = Field(default=None, ge=300, le=604800)
    ai_note: bool | None = None  # [3b]
    severities: list[Severity] | None = Field(default=None, max_length=5)  # [severity]
    grouping_mode: Literal["wait", "immediate"] | None = None  # [grouping] null = global mode


class ExistingProblemsDraft(_In):
    """[existing] The create form's draft rule for the existing-problems preview (the
    `AlertRuleCreate` fields; `name`, `delay_s`, `enabled`, `ai_note` are ignored)."""

    name: str | None = None
    sensor_id: int | None = None
    scope: RuleScopeIn | None = None  # [scope] as in a create; wins over `sensor_id`
    rule_id: int | None = None  # [scope] the stored rule being edited (its live rows count)
    on_statuses: list[Literal["down", "warning", "up"]] = Field(default_factory=list)
    channel_ids: list[int] = Field(default_factory=list, max_length=100)
    escalation_after_s: int | None = Field(default=None, ge=60, le=604800)
    escalation_channel_ids: list[int] = Field(default_factory=list, max_length=100)
    repeat_every_s: int | None = Field(default=None, ge=300, le=604800)
    severities: list[Severity] = Field(default_factory=list, max_length=5)
    grouping_mode: Literal["wait", "immediate"] | None = None
    delay_s: int | None = None
    enabled: bool | None = None
    ai_note: bool | None = None


class ExistingProblemsAction(_In):
    """[existing] `POST /api/alert-rules/{id}/existing-problems`."""

    request_id: str = Field(
        pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
    )
    action: Literal["summary", "notify"]
    confirm_flood: bool = False
    expected_messages: int | None = Field(default=None, ge=0)


# ---------------------------------------------------------------- [2b-1] acknowledge
class AcknowledgeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    comment: str = Field(default="", max_length=1000)


# ---------------------------------------------------------------- [2b-1] maintenance
START_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class MaintenanceWindowIn(BaseModel):
    """Create (all fields) and PATCH (subset) of a maintenance window; the cross-field rules
    are checked in the API on the merged state."""

    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=128)
    enabled: bool | None = None
    scope: Literal["global", "group", "device"] | None = None
    group_id: int | None = None
    device_id: int | None = None
    kind: Literal["once", "weekly"] | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    weekdays: list[int] | None = Field(default=None, max_length=7)
    start_time: str | None = None
    duration_min: int | None = Field(default=None, ge=1, le=10080)
    comment: str | None = Field(default=None, max_length=1000)

    @field_validator("start_time")
    @classmethod
    def _st(cls, v: str | None) -> str | None:
        if v is not None and not START_TIME_RE.match(v):
            raise ValueError("must be HH:MM (00:00-23:59)")
        return v

    @field_validator("weekdays")
    @classmethod
    def _wd(cls, v: list[int] | None) -> list[int] | None:
        if v is None:
            return v
        if not v:
            raise ValueError("must not be empty")
        if any(not 1 <= d <= 7 for d in v) or len(set(v)) != len(v):
            raise ValueError("ISO weekdays 1-7, distinct")
        return sorted(v)

    @field_validator("starts_at", "ends_at")
    @classmethod
    def _aware(cls, v: datetime | None) -> datetime | None:
        if v is not None and v.tzinfo is None:
            from datetime import UTC

            v = v.replace(tzinfo=UTC)
        return v


# ---------------------------------------------------------------- [2b-1] topology
class TopologyLinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    a_device_id: int | None = None
    a_if_index: int | None = Field(default=None, ge=1)
    a_port: str | None = Field(default=None, max_length=255)
    b_device_id: int | None = None
    b_neighbor_id: int | None = None
    b_if_index: int | None = Field(default=None, ge=1)
    b_port: str | None = Field(default=None, max_length=255)


class LayoutPosition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node: str = Field(min_length=1, max_length=32)
    x: float = Field(allow_inf_nan=False)
    y: float = Field(allow_inf_nan=False)


class LayoutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    positions: list[LayoutPosition] = Field(min_length=1, max_length=5000)


class ClockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    offset_s: int = Field(ge=-31536000, le=31536000)


# ---------------------------------------------------------------- settings
class SmtpIn(_In):
    host: str | None = Field(default=None, max_length=255)
    port: int | None = Field(default=None, ge=1, le=65535)
    security: Literal["none", "starttls", "ssl"] | None = None
    username: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=255)
    from_address: str | None = Field(default=None, max_length=255)
    from_name: str | None = Field(default=None, max_length=128)

    @field_validator("from_address")
    @classmethod
    def _from(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return v
        return _email(v)


class SettingsPut(
    _In,
    IngestSettingsMixin,
    Phase3FeaturesMixin,  # [3]
    ConfigBackupSettingsMixin,
    NewdevSettingsMixin,
    FlowSettingsMixin,
    FlowLogSettingsMixin,  # [1.10.0] part 2: VPC Flow Logs toggle and limits
    Phase3CSettingsMixin,  # [3] reports / chat ack
    Phase3bSettingsMixin,  # [3b] assistant toggles and scalar keys
    SecuritySettingsMixin,  # [1.4.1] egress filter, session lifetime, login cap, framing
    NoiseSettingsMixin,  # [if-noise] sensor event debounce / flapping, important ports
    GroupingSettingsMixin,  # [grouping] per-device alert grouping, held-notification events
    RealtimeSettingsMixin,  # [ws-burst] WebSocket outbox bound and stuck-sender timeout
    OperationsSettingsMixin,  # [ops] operations, large-action ceilings, exports
    InfraSettingsPut,  # [dash-D1] / [teams-T] toggles and dashboard limits (D1-B9)
    UpdateCheckSettingsMixin,  # [1.10.0] owner item 8: new-version check
):
    smtp: SmtpIn | None = None
    retention_days: int | None = Field(default=None, ge=1, le=3650)
    event_retention_days: int | None = Field(default=None, ge=1, le=3650)
    default_interval_s: int | None = Field(default=None, ge=10, le=86400)
    default_language: Language | None = None
    public_base_url: str | None = Field(default=None, max_length=512)
    timezone: str | None = None  # [2b-1]
    topology_refresh_min: int | None = Field(default=None, ge=0, le=1440)  # [2b-1]
    # [2b-2]
    port_inventory_min: int | None = Field(default=None, ge=0, le=1440)
    uplink_mac_threshold: int | None = Field(default=None, ge=1, le=1000)
    port_mac_retention_days: int | None = Field(default=None, ge=1, le=365)
    reverse_dns: bool | None = None
    # [2b-3] Active Directory (merged field by field) and audit retention
    ldap: LdapSettingsIn | None = None
    audit_retention_days: int | None = Field(default=None, ge=30, le=3650)
    feature_alert_severity_enabled: bool | None = None  # [severity]
    # [notif-log] notification send log
    notification_log_retention_days: int | None = Field(default=None, ge=1, le=365)
    notification_log_unmatched: bool | None = None
    # [next] configurable ceilings (netmon.services.ceilings; bounds: ceilings.MIN/MAX_VALUE)
    snmp_template_table_max_rows: int | None = Field(default=None, ge=1, le=10_000_000)
    snmp_topology_max_rows: int | None = Field(default=None, ge=1, le=10_000_000)
    snmp_port_table_max_rows: int | None = Field(default=None, ge=1, le=10_000_000)
    # [1.10.0] [idea-S6] assistant tool ceilings (ceilings.DEFAULTS)
    assistant_infra_cloud_max: int | None = Field(default=None, ge=1, le=10_000_000)
    assistant_infra_changes_max: int | None = Field(default=None, ge=1, le=10_000_000)
    assistant_infra_changes_days: int | None = Field(default=None, ge=1, le=10_000_000)
    assistant_infra_objects_max: int | None = Field(default=None, ge=1, le=10_000_000)
    # [1.10.0] ש7 poll robustness (netmon.poller.guard: LIMITS, REASONS)
    poll_write_timeouts_enabled: bool | None = None
    poll_write_lock_timeout_ms: int | None = Field(default=None, ge=100, le=600_000)
    poll_write_statement_timeout_s: int | None = Field(default=None, ge=1, le=3600)
    poll_stuck_watch_enabled: bool | None = None
    poll_stuck_margin_s: int | None = Field(default=None, ge=0, le=86_400)
    sensor_stuck_intervals: int | None = Field(default=None, ge=0, le=1000)
    poll_write_failure_event_every_s: int | None = Field(default=None, ge=60, le=86_400)
    # [1.10.0] former constants (ranges: netmon.assistant.flowlimits.LIMITS, aws.certs.LIMITS,
    # aws.transport.LIMITS; reasons there)
    assistant_flow_rows_max: int | None = Field(default=None, ge=1, le=1000)
    assistant_flow_windows_max: int | None = Field(default=None, ge=1, le=1000)
    assistant_flow_filter_errors_max: int | None = Field(default=None, ge=1, le=100)
    assistant_flow_candidates_max: int | None = Field(default=None, ge=1, le=100)
    assistant_flow_resolved_items_max: int | None = Field(default=None, ge=1, le=1000)
    aws_cert_expiring_days: int | None = Field(default=None, ge=1, le=365)
    aws_http_connect_timeout_s: int | None = Field(default=None, ge=1, le=120)
    aws_http_timeout_s: int | None = Field(default=None, ge=5, le=900)
    aws_stream_first_event_timeout_s: int | None = Field(default=None, ge=5, le=900)
    aws_stream_idle_timeout_s: int | None = Field(default=None, ge=5, le=900)
    aws_metadata_timeout_s: int | None = Field(default=None, ge=1, le=30)

    _tzv = field_validator("timezone")(lambda cls, v: _tz(v))

    @field_validator("topology_refresh_min", "port_inventory_min")
    @classmethod
    def _trm(cls, v: int | None) -> int | None:
        if v is not None and 0 < v < 5:
            raise ValueError("must be 0 (off) or 5-1440")
        return v

    @field_validator("sensor_stuck_intervals")
    @classmethod
    def _ssi(cls, v: int | None) -> int | None:
        if v is not None and 0 < v < 2:
            raise ValueError("must be 0 (off) or 2-1000")
        return v

    @field_validator("public_base_url")
    @classmethod
    def _pbu(cls, v: str | None) -> str | None:
        if v is None or v.strip() == "":
            return None
        if not re.match(r"^https?://\S+$", v.strip(), re.IGNORECASE):
            raise ValueError("must start with http:// or https://")
        return v.strip().rstrip("/")


class SmtpTestIn(_In):
    to: str

    @field_validator("to")
    @classmethod
    def _to(cls, v: str) -> str:
        e = _email(v)
        if e is None:
            raise ValueError("invalid email address")
        return e


# ---------------------------------------------------------------- [2a] discovery
V3Level = Literal["noAuthNoPriv", "authNoPriv", "authPriv"]
V3Auth = Literal["MD5", "SHA", "SHA224", "SHA256", "SHA384", "SHA512"]
V3Priv = Literal["DES", "AES128", "AES192", "AES256"]


class ExtraV3In(BaseModel):
    """One extra SNMPv3 credential (same rules as SNMP credentials)."""

    model_config = ConfigDict(extra="forbid")
    v3_username: str = Field(min_length=1, max_length=64)
    v3_security_level: V3Level = "noAuthNoPriv"
    v3_auth_protocol: V3Auth | None = None
    v3_auth_key: str | None = None
    v3_auth_key_set: bool | None = None  # ignored on input
    v3_priv_protocol: V3Priv | None = None
    v3_priv_key: str | None = None
    v3_priv_key_set: bool | None = None  # ignored on input

    @field_validator("v3_auth_key", "v3_priv_key")
    @classmethod
    def _secret(cls, v: str | None) -> str | None:
        if v is None or v == "":
            return None
        if not 8 <= len(v) <= 64:
            raise ValueError("must be 8-64 characters")
        return v

    @model_validator(mode="after")
    def _keys_for_level(self) -> ExtraV3In:
        level = self.v3_security_level
        if level in ("authNoPriv", "authPriv") and not self.v3_auth_key:
            raise ValueError("v3_auth_key is required for this security level")
        if level == "authPriv" and not self.v3_priv_key:
            raise ValueError("v3_priv_key is required for this security level")
        return self

    def stored(self) -> dict[str, Any]:
        level = self.v3_security_level
        auth = level in ("authNoPriv", "authPriv")
        priv = level == "authPriv"
        return {
            "v3_username": self.v3_username,
            "v3_security_level": level,
            "v3_auth_protocol": (self.v3_auth_protocol or "SHA") if auth else None,
            "v3_auth_key": self.v3_auth_key if auth else None,
            "v3_priv_protocol": (self.v3_priv_protocol or "AES128") if priv else None,
            "v3_priv_key": self.v3_priv_key if priv else None,
        }


class ScanOptionsIn(BaseModel):
    """Scan options; every key is optional (omitted keys keep the defaults / stored value)."""

    model_config = ConfigDict(extra="forbid")
    ping: bool | None = None
    ping_timeout_ms: int | None = Field(default=None, ge=100, le=5000)
    snmp: bool | None = None
    snmp_port: int | None = Field(default=None, ge=1, le=65535)
    snmp_timeout_s: int | None = Field(default=None, ge=1, le=10)
    extra_communities: list[str] | None = Field(default=None, max_length=5)
    extra_communities_count: int | None = None  # ignored on input
    extra_v3: list[ExtraV3In] | None = Field(default=None, max_length=3)
    extra_v3_count: int | None = None  # ignored on input
    tcp: bool | None = None
    tcp_ports: list[int] | None = Field(default=None, min_length=1, max_length=32)
    tcp_timeout_ms: int | None = Field(default=None, ge=100, le=5000)
    dns: bool | None = None
    fingerprint: bool | None = None  # [2b-1]
    fingerprint_timeout_ms: int | None = Field(default=None, ge=500, le=5000)  # [2b-1]
    # [profiles] connection profiles tried after the group's credentials (ordered, distinct)
    snmp_profile_ids: list[int] | None = Field(default=None, max_length=8)
    # [profiles] opt-in SSH login check (owner decision Q3)
    ssh_profile_ids: list[int] | None = Field(default=None, max_length=3)
    ssh_credentials: SshCredentialsIn | None = None  # write-only; null = remove
    ssh_credentials_set: bool | None = None  # ignored on input
    ssh_username: str | None = None  # ignored on input

    @field_validator("snmp_profile_ids", "ssh_profile_ids")
    @classmethod
    def _profile_ids(cls, v: list[int] | None) -> list[int] | None:
        if v is None:
            return v
        if len(set(v)) != len(v):
            raise ValueError("profile ids must be distinct")
        return v

    @field_validator("extra_communities")
    @classmethod
    def _comms(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return v
        for c in v:
            if not 1 <= len(c) <= 64:
                raise ValueError("each community must be 1-64 characters")
        return v

    @field_validator("tcp_ports")
    @classmethod
    def _ports(cls, v: list[int] | None) -> list[int] | None:
        if v is None:
            return v
        for p in v:
            if not 1 <= p <= 65535:
                raise ValueError("ports must be 1-65535")
        if len(set(v)) != len(v):
            raise ValueError("ports must be distinct")
        return v

    def given(self) -> dict[str, Any]:
        """Only the keys present in the request (explicit nulls included), with the v3
        entries normalized to their stored form."""
        out: dict[str, Any] = {}
        for key in self.model_fields_set:
            if key in (
                "extra_communities_count",
                "extra_v3_count",
                "ssh_credentials_set",
                "ssh_username",
            ):
                continue
            value = getattr(self, key)
            if key == "extra_v3" and value is not None:
                value = [e.stored() for e in value]
            elif key == "ssh_credentials":
                pass  # kept as the input model (merged with the [3] rules by the API)
            elif value is None and key not in ("snmp_port", "extra_communities", "extra_v3"):
                continue  # null for a non-nullable option = keep
            out[key] = value
        return out


class DiscoveryProfileCreate(_In):
    name: str = Field(min_length=1, max_length=128)
    targets: list[str] = Field(min_length=1, max_length=64)
    group_id: int
    options: ScanOptionsIn | None = None
    schedule_enabled: bool = False
    schedule_every_hours: int = Field(default=24, ge=1, le=720)
    notify_new_hosts: bool = False
    notify_channel_ids: list[int] = Field(default_factory=list)


class DiscoveryProfilePatch(_In):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    targets: list[str] | None = Field(default=None, min_length=1, max_length=64)
    group_id: int | None = None
    options: ScanOptionsIn | None = None
    schedule_enabled: bool | None = None
    schedule_every_hours: int | None = Field(default=None, ge=1, le=720)
    notify_new_hosts: bool | None = None
    notify_channel_ids: list[int] | None = None


class DiscoveryScanCreate(_In):
    targets: list[str] = Field(min_length=1, max_length=64)
    group_id: int
    options: ScanOptionsIn | None = None


class ImportItem(_In):
    result_id: int
    template_id: str
    name: str | None = Field(default=None, min_length=1, max_length=128)
    # [profiles] save the credentials that worked on the device (null / omitted = no: the
    # device inherits from the import group; owner decision for 1.6.0)
    save_snmp: bool | None = None
    save_ssh: bool | None = None


class ImportRequest(_In):
    group_id: int | None = None
    # [ops] no ceiling here: the import endpoint checks discovery_import_sync_max_items
    # (setting); the `discovery.import` operation kind has none
    items: list[ImportItem] = Field(min_length=1)

    @field_validator("items")
    @classmethod
    def _unique(cls, v: list[ImportItem]) -> list[ImportItem]:
        ids = [i.result_id for i in v]
        if len(set(ids)) != len(ids):
            raise ValueError("result_id values must be unique")
        return v


class ApplyTemplateRequest(_In):
    template_id: str
    # [1.3] which interfaces get snmp_interface sensors: "important" | "none" | "all" | ifIndexes
    interfaces: Literal["important", "none", "all"] | list[int] = "important"
    remove_unselected_interfaces: bool = False
    # [template-switch] sensors this template replaces to delete (ids from
    # GET /api/devices/{id}/apply-template/replaces); nothing is deleted when empty
    remove_sensor_ids: list[int] = Field(default_factory=list, max_length=1000)

    @field_validator("interfaces")
    @classmethod
    def _ifaces(cls, v: Any) -> Any:
        if isinstance(v, list):
            if len(v) > 1000:
                raise ValueError("at most 1000 ifIndexes")
            if any(i < 1 or i > 2147483647 for i in v):
                raise ValueError("ifIndexes must be 1-2147483647")
            return sorted(set(v))
        return v


# ---------------------------------------------------------------- [profiles] connection profiles
class ConnectionProfileIn(BaseModel):
    """`POST /api/connection-profiles` (credentials validated by the kind's input model)."""

    model_config = ConfigDict(extra="forbid")
    kind: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    credentials: dict[str, Any]

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not 1 <= len(v) <= 128:
            raise ValueError("1-128 characters")
        return v


class ConnectionProfilePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=1000)
    credentials: dict[str, Any] | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip()
        if not 1 <= len(v) <= 128:
            raise ValueError("1-128 characters")
        return v


class ProfileTestIn(BaseModel):
    """`POST /api/connection-profiles/{id}/test`: `device_id` or `host` (one of them)."""

    model_config = ConfigDict(extra="forbid")
    device_id: int | None = None
    host: str | None = Field(default=None, max_length=255)
    credentials: dict[str, Any] | None = None  # partial, merged over the stored profile
    driver: str | None = Field(default=None, max_length=64)  # SSH only
    path: str | None = Field(default=None, max_length=512)  # [infra-F0] http_api only
    port: int | None = Field(default=None, ge=1, le=65535)  # [infra-F0] IT-X16 http_api only
    instance: str | None = Field(default=None, max_length=128)  # [infra-S5] db only
    server_device_id: int | None = None  # [infra-S6] psrp only: a member server


class ProfileTestNewIn(ProfileTestIn):
    """`POST /api/connection-profiles/test`: a profile not saved yet."""

    kind: str = Field(min_length=1, max_length=32)
    # required, except [infra-S3] kind `winrm` with `device_id`: the device's effective credential
    credentials: dict[str, Any] | None = None


class CopyFromProfileIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_id: int | None = None
