"""[dash-D1] / [teams-T] D1-B9: the infrastructure keys of `PUT /api/settings`.

`InfraSettingsPut` is mixed into `SettingsPut`. The two toggles are written by the existing feature
loop of `api/settings.py` (it iterates the feature registry, so `feature_user_teams_enabled`
takes effect only once the `user_teams` feature is registered by T-B2; until then it is ignored).
The legacy 2b-3 key `feature_teams_enabled` is not a field: it stays ignored like any unknown key.
The [dash-D1] limit keys (data-model § [dash-D1] Limits) are written by `put_limits`, the
one call in `api/settings.py`. Ranges: `services.settings.DASHBOARD_LIMITS` (one source)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, field_validator

from netmon.services.settings import (
    AWS_LIMITS,
    AWS_OTHER,
    AWS_TAG_KEYS_MAX,
    DASHBOARD_LIMITS,
    EXCH_FLAGS,
    EXCH_LIMITS,
    EXCH_OTHER,
    INFRA_FLAGS,
    INFRA_LIMITS,
    SERVERS_FLAGS,
    SERVERS_LIMITS,
    SERVERS_OTHER,
    SP_APP_POOLS_IGNORE_MAX,
    SP_FLAGS,
    SP_LIMITS,
    SP_OTHER,
    SQL_FLAGS,
    SQL_LIMITS,
    SQL_OTHER,
    SQL_PRIVILEGE_SKIP_MAX,
    SQL_SKIP_DATABASES_MAX,
    STORAGE_FLAGS,
    STORAGE_LIMITS,
    SYNC_LIMITS,
    TEAMS_SETTINGS,
    VSPHERE_FLAGS,
    VSPHERE_LIMITS,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


_TAG_KEY_RE = re.compile(r"^[\w .:/=+\-@]{1,128}$")  # [1.10] AWS tag-key characters


def _limit(key: str) -> Any:
    _default, lo, hi = {
        **DASHBOARD_LIMITS,
        **TEAMS_SETTINGS,
        **INFRA_LIMITS,
        **VSPHERE_LIMITS,
        **STORAGE_LIMITS,
        **SERVERS_LIMITS,
        **SQL_LIMITS,
        **EXCH_LIMITS,  # [infra-S6]
        **SP_LIMITS,  # [infra-S7]
        **AWS_LIMITS,  # [1.10]
        **SYNC_LIMITS,  # [idea-S5]
    }[key]
    return Field(default=None, ge=lo, le=hi, strict=True)  # strict: `true` is not 1


class InfraSettingsPut(BaseModel):
    feature_dashboards_enabled: bool | None = None
    feature_user_teams_enabled: bool | None = None  # [teams-T] (not the legacy 2b-3 key)
    # [infra-F0] the boolean settings ([1.11 stage D] the area toggles are removed)
    feature_cloud_inventory_enabled: bool | None = None  # [1.10] AWS inventory
    # [1.11 stage E] "Server and hardware collectors" and its four nested switches
    feature_server_collectors_enabled: bool | None = Field(default=None, strict=True)
    feature_hyperv_enabled: bool | None = Field(default=None, strict=True)
    feature_linux_ssh_enabled: bool | None = Field(default=None, strict=True)
    feature_redfish_enabled: bool | None = Field(default=None, strict=True)
    feature_ipmi_enabled: bool | None = Field(default=None, strict=True)
    infra_user_sql_allowed: bool | None = Field(default=None, strict=True)
    # [infra-F0] IT-X6: the other boolean and integer settings (strict, ranges in INFRA_LIMITS)
    templates_auto_upgrade: bool | None = Field(default=None, strict=True)
    infra_auth_backoff_enabled: bool | None = Field(default=None, strict=True)
    infra_unknown_on_collection_failure: bool | None = Field(default=None, strict=True)
    # [1.11 stage D] the two merged protections (the 7 old keys are no longer fields: ignored)
    infra_block_excess_privileges: bool | None = Field(default=None, strict=True)
    infra_encrypted_transport_only: bool | None = Field(default=None, strict=True)
    infra_auth_backoff_failures: int | None = _limit("infra_auth_backoff_failures")
    infra_auth_backoff_initial_s: int | None = _limit("infra_auth_backoff_initial_s")
    infra_auth_backoff_max_s: int | None = _limit("infra_auth_backoff_max_s")
    infra_auth_backoff_targets: int | None = _limit("infra_auth_backoff_targets")
    infra_auth_backoff_window_s: int | None = _limit("infra_auth_backoff_window_s")
    infra_set_max_instances: int | None = _limit("infra_set_max_instances")
    infra_view_max_rows: int | None = _limit("infra_view_max_rows")
    infra_binding_snapshot_max_bytes: int | None = _limit("infra_binding_snapshot_max_bytes")
    infra_response_max_bytes: int | None = _limit("infra_response_max_bytes")
    infra_query_max_rows: int | None = _limit("infra_query_max_rows")
    infra_sessions_per_target: int | None = _limit("infra_sessions_per_target")
    infra_collect_concurrency: int | None = _limit("infra_collect_concurrency")
    infra_result_queue_max: int | None = _limit("infra_result_queue_max")
    infra_write_batch_max: int | None = _limit("infra_write_batch_max")
    infra_lag_warning_s: int | None = _limit("infra_lag_warning_s")
    infra_lag_critical_s: int | None = _limit("infra_lag_critical_s")
    infra_version_probe_interval_s: int | None = _limit("infra_version_probe_interval_s")
    infra_instance_event_threshold: int | None = _limit("infra_instance_event_threshold")
    infra_first_collection_spread_s: int | None = _limit("infra_first_collection_spread_s")
    infra_first_collection_burst: int | None = _limit("infra_first_collection_burst")
    infra_unbind_max_rounds: int | None = _limit("infra_unbind_max_rounds")
    infra_unbind_max_restarts: int | None = _limit("infra_unbind_max_restarts")
    infra_unbind_backoff_ms: int | None = _limit("infra_unbind_backoff_ms")
    dashboards_max_per_user: int | None = _limit("dashboards_max_per_user")
    dashboards_max_per_team: int | None = _limit("dashboards_max_per_team")
    dashboards_max_widgets: int | None = _limit("dashboards_max_widgets")
    dashboards_max_variables: int | None = _limit("dashboards_max_variables")
    dashboards_max_chart_series: int | None = _limit("dashboards_max_chart_series")
    dashboards_max_selector_items: int | None = _limit("dashboards_max_selector_items")
    dashboards_data_budget_ms: int | None = _limit("dashboards_data_budget_ms")
    dashboards_data_max_bytes: int | None = _limit("dashboards_data_max_bytes")
    dashboards_definition_max_bytes: int | None = _limit("dashboards_definition_max_bytes")
    dashboards_revisions_kept: int | None = _limit("dashboards_revisions_kept")
    dashboards_cache_s: int | None = _limit("dashboards_cache_s")
    dashboards_chart_max_points: int | None = _limit("dashboards_chart_max_points")
    kiosk_rotation_max: int | None = _limit("kiosk_rotation_max")
    ws_subscription_max_ids: int | None = _limit("ws_subscription_max_ids")
    teams_ldap_max_groups_per_login: int | None = _limit("teams_ldap_max_groups_per_login")
    # [infra-S1] data-model § [infra-S1] Settings keys (protections, then limits)
    infra_maintenance_follows_host: bool | None = Field(default=None, strict=True)
    infra_collect_threads_vsphere: int | None = _limit("infra_collect_threads_vsphere")
    infra_vsphere_update_interval_s: int | None = _limit("infra_vsphere_update_interval_s")
    infra_vsphere_resync_interval_s: int | None = _limit("infra_vsphere_resync_interval_s")
    infra_vsphere_perf_batch: int | None = _limit("infra_vsphere_perf_batch")
    infra_vsphere_inventory_max_objects: int | None = _limit("infra_vsphere_inventory_max_objects")
    infra_vsphere_privilege_check_interval_s: int | None = _limit(
        "infra_vsphere_privilege_check_interval_s"
    )
    infra_vsphere_privilege_batch: int | None = _limit("infra_vsphere_privilege_batch")
    infra_vsphere_tags_interval_s: int | None = _limit("infra_vsphere_tags_interval_s")
    infra_vsphere_poweroff_lookback_s: int | None = _limit("infra_vsphere_poweroff_lookback_s")
    infra_vsphere_host_device_cap: int | None = _limit("infra_vsphere_host_device_cap")
    infra_vm_autopromote_cap: int | None = _limit("infra_vm_autopromote_cap")
    infra_inventory_removed_retention_days: int | None = _limit(
        "infra_inventory_removed_retention_days"
    )
    infra_object_change_debounce_s: int | None = _limit("infra_object_change_debounce_s")
    infra_support_end_notice_days: int | None = _limit("infra_support_end_notice_days")
    infra_object_picker_max: int | None = _limit("infra_object_picker_max")
    infra_maintenance_follow_horizon_s: int | None = _limit("infra_maintenance_follow_horizon_s")
    # [infra-S1] S1-15 capacity forecast (shared with S2)
    infra_forecast_window_days: int | None = _limit("infra_forecast_window_days")
    infra_forecast_min_days: int | None = _limit("infra_forecast_min_days")
    infra_forecast_min_r2_pct: int | None = _limit("infra_forecast_min_r2_pct")
    infra_forecast_max_days: int | None = _limit("infra_forecast_max_days")
    # [infra-S2] data-model § [infra-S2] Settings keys
    infra_storage_privilege_check_interval_s: int | None = _limit(
        "infra_storage_privilege_check_interval_s"
    )
    infra_rest_page_size: int | None = _limit("infra_rest_page_size")
    infra_rest_server_timeout_s: int | None = _limit("infra_rest_server_timeout_s")
    infra_rest_cursor_lookback_s: int | None = _limit("infra_rest_cursor_lookback_s")
    infra_vendor_events_max_per_poll: int | None = _limit("infra_vendor_events_max_per_poll")
    # [infra-S3] data-model § [infra-S3] Settings keys
    infra_ntlm_allowed: bool | None = Field(default=None, strict=True)
    infra_collect_threads_winrm: int | None = _limit("infra_collect_threads_winrm")
    infra_winrm_max_envelope_bytes: int | None = _limit("infra_winrm_max_envelope_bytes")
    infra_winrm_max_elements: int | None = _limit("infra_winrm_max_elements")
    infra_winrm_privilege_check_interval_s: int | None = _limit(
        "infra_winrm_privilege_check_interval_s"
    )
    infra_eventlog_lookback_s: int | None = _limit("infra_eventlog_lookback_s")
    infra_winrm_perf_timeout_s: int | None = _limit("infra_winrm_perf_timeout_s")  # win-preview
    infra_ad_import_page_size: int | None = _limit("infra_ad_import_page_size")
    infra_ad_import_max: int | None = _limit("infra_ad_import_max")
    infra_param_list_max_items: int | None = _limit("infra_param_list_max_items")  # [infra-S3]
    infra_cluster_node_retry_s: int | None = _limit("infra_cluster_node_retry_s")  # [infra-S4]
    infra_ssh_connect_timeout_s: int | None = _limit("infra_ssh_connect_timeout_s")  # [1.11 E]
    infra_ssh_command_timeout_s: int | None = _limit("infra_ssh_command_timeout_s")  # [1.11 E]
    infra_redfish_timeout_s: int | None = _limit("infra_redfish_timeout_s")  # [1.11 stage E]
    infra_redfish_max_members: int | None = _limit("infra_redfish_max_members")  # [1.11 stage E]
    infra_ipmi_timeout_s: int | None = _limit("infra_ipmi_timeout_s")  # [1.11 stage E]
    infra_ipmi_retries: int | None = _limit("infra_ipmi_retries")  # [1.11 stage E]
    infra_ipmi_max_processes: int | None = _limit("infra_ipmi_max_processes")  # [1.11 stage E]
    infra_ipmi_backend: Literal["auto", "ipmitool", "pyghmi"] | None = None  # [1.11]
    # [infra-S5] architecture § IT.10.11 (owner items 19-22 as settings)
    infra_sql_ag_device_auto: bool | None = Field(default=None, strict=True)
    infra_sql_statement_timeout_s: int | None = _limit("infra_sql_statement_timeout_s")
    infra_sql_lock_timeout_ms: int | None = _limit("infra_sql_lock_timeout_ms")
    infra_sql_privilege_check_interval_s: int | None = _limit(
        "infra_sql_privilege_check_interval_s"
    )
    infra_sql_privilege_db_batch: int | None = _limit("infra_sql_privilege_db_batch")
    infra_sql_browser_timeout_ms: int | None = _limit("infra_sql_browser_timeout_ms")
    infra_sql_backup_full_warning_h: int | None = _limit("infra_sql_backup_full_warning_h")
    infra_sql_backup_full_down_h: int | None = _limit("infra_sql_backup_full_down_h")
    infra_sql_backup_log_warning_h: int | None = _limit("infra_sql_backup_log_warning_h")
    infra_sql_backup_log_down_h: int | None = _limit("infra_sql_backup_log_down_h")
    infra_sql_database_sensor_max: int | None = _limit("infra_sql_database_sensor_max")
    infra_sql_backup_skip_databases: list[str] | None = Field(
        default=None, max_length=SQL_SKIP_DATABASES_MAX
    )
    infra_sql_job_failed_status: Literal["warning", "down"] | None = None
    infra_sql_privilege_skip_dbs: str | None = Field(
        default=None, max_length=SQL_PRIVILEGE_SKIP_MAX
    )
    # [infra-S6] architecture § IT.11.13 (owner items 24-28 as settings)
    infra_ldap_page_size: int | None = _limit("infra_ldap_page_size")
    infra_ldap_timeout_s: int | None = _limit("infra_ldap_timeout_s")
    infra_probe_timeout_s: int | None = _limit("infra_probe_timeout_s")
    infra_psrp_operation_timeout_s: int | None = _limit("infra_psrp_operation_timeout_s")
    infra_psrp_max_objects: int | None = _limit("infra_psrp_max_objects")
    infra_exchange_privilege_check_interval_s: int | None = _limit(
        "infra_exchange_privilege_check_interval_s"
    )
    infra_exchange_psrp_server_retry_s: int | None = _limit("infra_exchange_psrp_server_retry_s")
    infra_exchange_queue_warning: int | None = _limit("infra_exchange_queue_warning")
    infra_exchange_queue_down: int | None = _limit("infra_exchange_queue_down")
    infra_exchange_poison_warning: int | None = _limit("infra_exchange_poison_warning")
    infra_exchange_cert_warning_days: int | None = _limit("infra_exchange_cert_warning_days")
    infra_exchange_cert_down_days: int | None = _limit("infra_exchange_cert_down_days")
    infra_first_run_concurrency: int | None = _limit("infra_first_run_concurrency")
    infra_soon_queue_max: int | None = _limit("infra_soon_queue_max")
    infra_exchange_db_not_preferred_status: Literal["warning", "down", "off"] | None = None
    infra_exchange_maintenance_status: Literal["warning", "down", "off"] | None = None
    # [infra-S7] architecture § IT.12.12 (owner items 30-36 as settings)
    infra_sharepoint_member_auto: bool | None = Field(default=None, strict=True)
    infra_sharepoint_web_app_warning_ms: int | None = _limit("infra_sharepoint_web_app_warning_ms")
    infra_sharepoint_web_app_down_ms: int | None = _limit("infra_sharepoint_web_app_down_ms")
    infra_sharepoint_health_score_warning: int | None = _limit(
        "infra_sharepoint_health_score_warning"
    )
    infra_sharepoint_health_score_down: int | None = _limit("infra_sharepoint_health_score_down")
    infra_sharepoint_cert_warning_days: int | None = _limit("infra_sharepoint_cert_warning_days")
    infra_sharepoint_cert_down_days: int | None = _limit("infra_sharepoint_cert_down_days")
    # [1.10] AWS inventory (AWS_LIMITS)
    cloud_inventory_interval_min: int | None = _limit("cloud_inventory_interval_min")
    cloud_change_retention_days: int | None = _limit("cloud_change_retention_days")
    cloud_inventory_max_pages: int | None = _limit("cloud_inventory_max_pages")
    cloud_inventory_concurrency: int | None = _limit("cloud_inventory_concurrency")
    cloud_inventory_max_row_kb: int | None = _limit("cloud_inventory_max_row_kb")
    cloud_inventory_max_page_mb: int | None = _limit("cloud_inventory_max_page_mb")
    cloud_deleted_keep_days: int | None = _limit("cloud_deleted_keep_days")
    cloud_inventory_tag_keys: list[str] | None = Field(default=None, max_length=AWS_TAG_KEYS_MAX)
    cloud_inventory_devices_enabled: bool | None = Field(default=None, strict=True)  # [1.11 I]
    # [idea-S5] template sync (SYNC_LIMITS)
    template_sync_interval_min: int | None = _limit("template_sync_interval_min")
    template_sync_max_new: int | None = _limit("template_sync_max_new")
    template_sync_event_min: int | None = _limit("template_sync_event_min")
    discovery_keep_days_max: int | None = _limit("discovery_keep_days_max")  # [1.11 stage C]
    template_row_follow_s: int | None = _limit("template_row_follow_s")  # [1.11 NET-259]
    template_row_follow_concurrency: int | None = _limit("template_row_follow_concurrency")
    template_include_max_depth: int | None = _limit("template_include_max_depth")  # [1.11 H7]
    infra_each_member_requests_max: int | None = _limit("infra_each_member_requests_max")
    infra_sharepoint_app_pool_sensor_max: int | None = _limit(
        "infra_sharepoint_app_pool_sensor_max"
    )
    infra_sharepoint_content_db_warning_gb: int | None = _limit(
        "infra_sharepoint_content_db_warning_gb"
    )
    infra_sharepoint_content_db_down_gb: int | None = _limit("infra_sharepoint_content_db_down_gb")
    infra_sharepoint_app_pools_ignore: list[str] | None = Field(
        default=None, max_length=SP_APP_POOLS_IGNORE_MAX
    )
    infra_sharepoint_app_pool_stopped_status: Literal["warning", "down"] | None = None

    @field_validator("infra_sharepoint_app_pools_ignore")
    @classmethod
    def _pool_names(cls, v: list[str] | None) -> list[str] | None:
        """[infra-S7] application pool names (1-256 characters, no control characters);
        duplicates (case-insensitive, as IIS) kept once, order kept."""
        if v is None:
            return None
        out: list[str] = []
        seen: set[str] = set()
        for name in v:
            n = name.strip()
            if not 1 <= len(n) <= 256 or any(ord(c) < 32 for c in n):
                raise ValueError("application pool names are 1 to 256 characters")
            if n.lower() not in seen:
                seen.add(n.lower())
                out.append(n)
        return out

    @field_validator("infra_sql_privilege_skip_dbs")
    @classmethod
    def _skip_rule(cls, v: str | None) -> str | None:
        """[infra-S5] owner item 40: an RE2 pattern (case-insensitive, searched in the database
        name); "" = none skipped. Backreferences / lookaround are refused (RE2)."""
        from netmon.util import saferegex

        if v is None or v == "":
            return v
        try:
            saferegex.check_safe(v, max_len=SQL_PRIVILEGE_SKIP_MAX)
        except saferegex.SafePatternError as exc:
            raise ValueError(str(exc)) from None
        return v

    @field_validator("cloud_inventory_tag_keys")
    @classmethod
    def _tag_keys(cls, v: list[str] | None) -> list[str] | None:
        """[1.10] AWS tag keys (1-128 of letters, digits, spaces and `_ . : / = + - @`); tag
        keys are case-sensitive in AWS: exact duplicates kept once, order kept."""
        if v is None:
            return None
        out: list[str] = []
        for key in v:
            k = key.strip()
            if not _TAG_KEY_RE.match(k):
                raise ValueError(
                    "tag keys are 1 to 128 letters, digits, spaces and _ . : / = + - @"
                )
            if k not in out:
                out.append(k)
        return out

    @field_validator("infra_sql_backup_skip_databases")
    @classmethod
    def _db_names(cls, v: list[str] | None) -> list[str] | None:
        """[infra-S5] database names (1-128 characters, no control characters); duplicates
        (case-insensitive, as SQL Server's default collation) kept once, order kept."""
        if v is None:
            return None
        out: list[str] = []
        seen: set[str] = set()
        for name in v:
            n = name.strip()
            if not 1 <= len(n) <= 128 or any(ord(c) < 32 for c in n):
                raise ValueError("database names are 1 to 128 characters")
            if n.lower() not in seen:
                seen.add(n.lower())
                out.append(n)
        return out


async def put_limits(body: Any, fields: set[str], session: AsyncSession) -> None:
    """Write the limit keys present in the request (null / omitted = keep)."""
    from netmon.services import settings as settings_svc

    await _check_lag_pair(body, fields, session)
    await _check_sql_backup_pairs(body, fields, session)  # [infra-S5]
    await _check_exchange_pairs(body, fields, session)  # [infra-S6]
    await _check_sharepoint_pairs(body, fields, session)  # [infra-S7]
    for key in (
        *DASHBOARD_LIMITS,
        *TEAMS_SETTINGS,
        *INFRA_LIMITS,
        *VSPHERE_LIMITS,
        *STORAGE_LIMITS,  # [infra-S2]
        *SERVERS_LIMITS,  # [infra-S3]
        *SQL_LIMITS,  # [infra-S5]
        *EXCH_LIMITS,  # [infra-S6]
        *SP_LIMITS,  # [infra-S7]
        *AWS_LIMITS,  # [1.10]
        *SYNC_LIMITS,  # [idea-S5]
    ):
        if key in fields and getattr(body, key, None) is not None:
            await settings_svc.put(session, key, int(getattr(body, key)))
        elif key in fields and key in settings_svc.ADAPTIVE_KEYS:  # null -> automatic
            await settings_svc.reset(session, key)
    for key in (
        *INFRA_FLAGS, *VSPHERE_FLAGS, *STORAGE_FLAGS, *SERVERS_FLAGS, *SQL_FLAGS, *EXCH_FLAGS,
        *SP_FLAGS,  # [infra-S7]
    ):  # fmt: skip
        if key in fields and getattr(body, key, None) is not None:  # F0, S1-S3, S5, [infra-S6]
            await settings_svc.put(session, key, bool(getattr(body, key)))
    for key in AWS_OTHER:  # [1.10] the tag keys
        if key in fields and getattr(body, key, None) is not None:
            await settings_svc.put(session, key, getattr(body, key))
    for key in SERVERS_OTHER:  # [1.11] the IPMI client choice
        if key in fields and getattr(body, key, None) is not None:
            await settings_svc.put(session, key, getattr(body, key))
    for key in SQL_OTHER:  # [infra-S5] the name list and the status choice
        if key in fields and getattr(body, key, None) is not None:
            await settings_svc.put(session, key, getattr(body, key))
    for key in EXCH_OTHER:  # [infra-S6] the status choices of items 26 / 27
        if key in fields and getattr(body, key, None) is not None:
            await settings_svc.put(session, key, getattr(body, key))
    for key in SP_OTHER:  # [infra-S7] the pool name list and the status choice (item 36)
        if key in fields and getattr(body, key, None) is not None:
            await settings_svc.put(session, key, getattr(body, key))


async def _check_exchange_pairs(body: Any, fields: set[str], session: AsyncSession) -> None:
    """[infra-S6] architecture § IT.11.13 cross-key rules: `infra_exchange_queue_down` below
    `_warning`, or `infra_exchange_cert_down_days` above `_warning_days` → 422 at the down key
    (equal is allowed); checked against the stored value of the key not in the request.
    Nothing applied."""
    from netmon.api.errors import ApiError
    from netmon.services import settings as settings_svc

    for warn_key, down_key, side in settings_svc.EXCH_PAIRS:
        given = {k: getattr(body, k, None) for k in (warn_key, down_key) if k in fields}
        given = {k: v for k, v in given.items() if v is not None}
        if not given:
            continue
        warn = given.get(warn_key)
        down = given.get(down_key)
        if warn is None:
            warn = await settings_svc.get(session, warn_key)
        if down is None:
            down = await settings_svc.get(session, down_key)
        bad = int(down) < int(warn) if side == "ge" else int(down) > int(warn)
        if bad:
            rel = "below" if side == "ge" else "above"
            raise ApiError(
                422,
                "validation_error",
                f"{down_key} must not be {rel} {warn_key}",
                [{"loc": ["body", down_key], "msg": f"the red value ({down}) must not be {rel} "
                  f"the yellow value ({warn})"}],
            )  # fmt: skip


async def _check_sharepoint_pairs(body: Any, fields: set[str], session: AsyncSession) -> None:
    """[infra-S7] architecture § IT.12.12 cross-key rules: each `_down` below its `_warning`
    (`infra_sharepoint_cert_down_days` above `_warning_days`) → 422 at the down key (equal is
    allowed); `infra_sharepoint_content_db_down_gb` only when > 0. Checked against the stored
    value of the key not in the request. Nothing applied."""
    from netmon.api.errors import ApiError
    from netmon.services import settings as settings_svc

    for warn_key, down_key, side, zero_none in settings_svc.SP_PAIRS:
        given = {k: getattr(body, k, None) for k in (warn_key, down_key) if k in fields}
        given = {k: v for k, v in given.items() if v is not None}
        if not given:
            continue
        warn = given.get(warn_key)
        down = given.get(down_key)
        if warn is None:
            warn = await settings_svc.get(session, warn_key)
        if down is None:
            down = await settings_svc.get(session, down_key)
        if zero_none and int(down) == 0:
            continue
        bad = int(down) < int(warn) if side == "ge" else int(down) > int(warn)
        if bad:
            rel = "below" if side == "ge" else "above"
            raise ApiError(
                422,
                "validation_error",
                f"{down_key} must not be {rel} {warn_key}",
                [{"loc": ["body", down_key], "msg": f"the red value ({down}) must not be {rel} "
                  f"the yellow value ({warn})"}],
            )  # fmt: skip


async def _check_sql_backup_pairs(body: Any, fields: set[str], session: AsyncSession) -> None:
    """[infra-S5] data-model § [infra-S5] Settings keys: a `_down_h` below its `_warning_h` →
    422 at the down key (equal is allowed); checked against the stored value of the key not in
    the request. Nothing applied."""
    from netmon.api.errors import ApiError
    from netmon.services import settings as settings_svc

    for warn_key, down_key in settings_svc.SQL_BACKUP_PAIRS:
        given = {k: getattr(body, k, None) for k in (warn_key, down_key) if k in fields}
        given = {k: v for k, v in given.items() if v is not None}
        if not given:
            continue
        warn = given.get(warn_key)
        down = given.get(down_key)
        if warn is None:
            warn = await settings_svc.get(session, warn_key)
        if down is None:
            down = await settings_svc.get(session, down_key)
        if int(down) < int(warn):
            raise ApiError(
                422,
                "validation_error",
                f"{down_key} must not be below {warn_key}",
                [
                    {
                        "loc": ["body", down_key],
                        "msg": f"the red age ({down} h) must not be below the yellow age "
                        f"({warn} h)",
                    }
                ],
            )


async def _check_lag_pair(body: Any, fields: set[str], session: AsyncSession) -> None:
    """`infra_lag_critical_s` must stay above `infra_lag_warning_s` (data-model § Settings keys);
    checked against the stored value of the key not in the request. 422, nothing applied."""
    from netmon.api.errors import ApiError
    from netmon.services import settings as settings_svc

    def new(key: str) -> int | None:
        v = getattr(body, key, None) if key in fields else None
        return int(v) if v is not None else None

    warn, crit = new("infra_lag_warning_s"), new("infra_lag_critical_s")
    if warn is None and crit is None:
        return
    if warn is None:
        warn = int(await settings_svc.get(session, "infra_lag_warning_s"))
    if crit is None:
        crit = int(await settings_svc.get(session, "infra_lag_critical_s"))
    if crit <= warn:
        key = "infra_lag_critical_s" if "infra_lag_critical_s" in fields else "infra_lag_warning_s"
        raise ApiError(
            422,
            "validation_error",
            "infra_lag_critical_s must be greater than infra_lag_warning_s",
            [
                {
                    "loc": ["body", key],
                    "msg": f"critical delay ({crit} s) must be greater than the warning delay "
                    f"({warn} s)",
                }
            ],
        )


async def after_put(rt: Any, before: dict[str, Any], after: dict[str, Any]) -> None:
    """[infra-F0] After the commit: a change of `infra_user_sql_allowed` reloads the template
    registry, so user templates with `sql_query` queries become errors (switch OFF) or load
    again (ON) — architecture § IT.3.5. IT-X6: a change of any other infra setting reaches the
    running collector at once (no restart); the other readers read the table on each use."""
    from netmon.infra.inventory import follow

    await follow.after_settings_change(rt, before, after)  # [infra-S1] follow windows end
    keys = (*INFRA_FLAGS, *INFRA_LIMITS, *VSPHERE_FLAGS, *VSPHERE_LIMITS)
    keys += (*STORAGE_FLAGS, *STORAGE_LIMITS)  # [infra-S2]
    keys += (*SERVERS_FLAGS, *SERVERS_LIMITS, *SERVERS_OTHER)  # [infra-S3], [1.11]
    keys += (*SQL_FLAGS, *SQL_LIMITS, *SQL_OTHER)  # [infra-S5]
    keys += (*EXCH_FLAGS, *EXCH_LIMITS, *EXCH_OTHER)  # [infra-S6]
    keys += (*SP_FLAGS, *SP_LIMITS, *SP_OTHER)  # [infra-S7]
    changed = {k for k in keys if before.get(k) != after.get(k)}
    collector = getattr(rt, "infra_collector", None)
    if changed - {"infra_user_sql_allowed"} and collector is not None:
        await collector.settings_changed()
    # [1.11 H7] the include depth decides which templates load: reloaded when it changes
    depth = "template_include_max_depth"
    if "infra_user_sql_allowed" not in changed and before.get(depth) == after.get(depth):
        return
    from netmon.templates import registry

    await registry.reload(rt)
