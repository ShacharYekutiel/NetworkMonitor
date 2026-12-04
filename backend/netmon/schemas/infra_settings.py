"""[dash-D1] / [teams-T] D1-B9: the infrastructure keys of `PUT /api/settings`.

`InfraSettingsPut` is mixed into `SettingsPut`. The two toggles are written by the existing feature
loop of `api/settings.py` (it iterates the feature registry, so `feature_user_teams_enabled`
takes effect only once the `user_teams` feature is registered by T-B2; until then it is ignored).
The legacy 2b-3 key `feature_teams_enabled` is not a field: it stays ignored like any unknown key.
The [dash-D1] limit keys (data-model § [dash-D1] Limits) are written by `put_limits`, the
one call in `api/settings.py`. Ranges: `services.settings.DASHBOARD_LIMITS` (one source)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from netmon.services.settings import (
    DASHBOARD_LIMITS,
    INFRA_FLAGS,
    INFRA_LIMITS,
    SERVERS_FLAGS,
    SERVERS_LIMITS,
    STORAGE_FLAGS,
    STORAGE_LIMITS,
    TEAMS_SETTINGS,
    VSPHERE_FLAGS,
    VSPHERE_LIMITS,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


def _limit(key: str) -> Any:
    _default, lo, hi = {
        **DASHBOARD_LIMITS,
        **TEAMS_SETTINGS,
        **INFRA_LIMITS,
        **VSPHERE_LIMITS,
        **STORAGE_LIMITS,
        **SERVERS_LIMITS,
    }[key]
    return Field(default=None, ge=lo, le=hi, strict=True)  # strict: `true` is not 1


class InfraSettingsPut(BaseModel):
    feature_dashboards_enabled: bool | None = None
    feature_user_teams_enabled: bool | None = None  # [teams-T] (not the legacy 2b-3 key)
    # [infra-F0] the area toggles (written by the feature loop) and the boolean settings
    feature_infra_servers_enabled: bool | None = None
    feature_infra_virtualization_enabled: bool | None = None
    feature_infra_storage_enabled: bool | None = None
    feature_infra_hardware_enabled: bool | None = None
    feature_infra_applications_enabled: bool | None = None
    infra_user_sql_allowed: bool | None = Field(default=None, strict=True)
    # [infra-F0] IT-X6: the other boolean and integer settings (strict, ranges in INFRA_LIMITS)
    templates_auto_upgrade: bool | None = Field(default=None, strict=True)
    infra_auth_backoff_enabled: bool | None = Field(default=None, strict=True)
    infra_unknown_on_collection_failure: bool | None = Field(default=None, strict=True)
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
    infra_vsphere_block_excess_privileges: bool | None = Field(default=None, strict=True)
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
    infra_storage_block_excess_privileges: bool | None = Field(default=None, strict=True)
    infra_storage_privilege_check_interval_s: int | None = _limit(
        "infra_storage_privilege_check_interval_s"
    )
    infra_rest_page_size: int | None = _limit("infra_rest_page_size")
    infra_rest_server_timeout_s: int | None = _limit("infra_rest_server_timeout_s")
    infra_rest_cursor_lookback_s: int | None = _limit("infra_rest_cursor_lookback_s")
    infra_vendor_events_max_per_poll: int | None = _limit("infra_vendor_events_max_per_poll")
    # [infra-S3] data-model § [infra-S3] Settings keys
    infra_winrm_https_only: bool | None = Field(default=None, strict=True)
    infra_ntlm_allowed: bool | None = Field(default=None, strict=True)
    infra_winrm_block_excess_privileges: bool | None = Field(default=None, strict=True)
    infra_collect_threads_winrm: int | None = _limit("infra_collect_threads_winrm")
    infra_winrm_max_envelope_bytes: int | None = _limit("infra_winrm_max_envelope_bytes")
    infra_winrm_max_elements: int | None = _limit("infra_winrm_max_elements")
    infra_winrm_privilege_check_interval_s: int | None = _limit(
        "infra_winrm_privilege_check_interval_s"
    )
    infra_eventlog_lookback_s: int | None = _limit("infra_eventlog_lookback_s")
    infra_ad_import_page_size: int | None = _limit("infra_ad_import_page_size")
    infra_ad_import_max: int | None = _limit("infra_ad_import_max")
    infra_param_list_max_items: int | None = _limit("infra_param_list_max_items")  # [infra-S3]
    infra_cluster_node_retry_s: int | None = _limit("infra_cluster_node_retry_s")  # [infra-S4]


async def put_limits(body: Any, fields: set[str], session: AsyncSession) -> None:
    """Write the limit keys present in the request (null / omitted = keep)."""
    from netmon.services import settings as settings_svc

    await _check_lag_pair(body, fields, session)
    for key in (
        *DASHBOARD_LIMITS,
        *TEAMS_SETTINGS,
        *INFRA_LIMITS,
        *VSPHERE_LIMITS,
        *STORAGE_LIMITS,  # [infra-S2]
        *SERVERS_LIMITS,  # [infra-S3]
    ):
        if key in fields and getattr(body, key, None) is not None:
            await settings_svc.put(session, key, int(getattr(body, key)))
        elif key in fields and key in settings_svc.ADAPTIVE_KEYS:  # null -> automatic
            await settings_svc.reset(session, key)
    for key in (*INFRA_FLAGS, *VSPHERE_FLAGS, *STORAGE_FLAGS, *SERVERS_FLAGS):  # F0, S1-S3
        if key in fields and getattr(body, key, None) is not None:
            await settings_svc.put(session, key, bool(getattr(body, key)))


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
    keys += (*SERVERS_FLAGS, *SERVERS_LIMITS)  # [infra-S3]
    changed = {k for k in keys if before.get(k) != after.get(k)}
    collector = getattr(rt, "infra_collector", None)
    if changed - {"infra_user_sql_allowed"} and collector is not None:
        await collector.settings_changed()
    if "infra_user_sql_allowed" not in changed:
        return
    from netmon.templates import registry

    await registry.reload(rt)
