"""[infra QA] "OFF is today" — the baseline that protects the network line (architecture § IT.4.1
D1-Q1, api.md § [dash-D1] "OFF is today", data-model § [teams-T] / § [dash-D1] / § [infra-F0]
feature toggles).

With the infrastructure toggles (`user_teams`, `dashboards`, the five `infra_*` areas) OFF — the
default, also after an upgrade — the product must behave exactly as 1.8.0 (migration head
`0027`). This file was written while the `infra` branch was still identical to main in
behaviour, and its goldens were generated from that code
(`tests/fixtures/infra_off_golden.json`), so it is green before the infrastructure code lands
and catches the first change of a shared path:

* upgrade from a 1.8.0 database (built with the migrations up to `0027` and 1.8.0-shaped rows,
  including a legacy `feature_teams_enabled = true` row left by the 2b-3 Teams-notification toggle,
  the reason the feature is named `user_teams`, contract 797a292):
  the upgrade changes no existing row, every new toggle reads OFF, the kiosk still shows its fixed
  widgets;
* `GET /api/dashboard` byte-for-byte (after id / time normalisation) for a fixture inventory, as
  admin and as viewer;
* `GET /api/kiosk/view` and the `KioskScreen` item: identical except the contract's additive keys
  (`rotation` / `dashboard` null, `dashboards` [] / `rotation_s` 30);
* the WebSocket: a socket that never subscribes, and one that subscribes only `syslog` / `trap`,
  receives every frame in order (latest-state frames of one entity merged by the [ws-burst]
  outbox, never an event); the `subscribed` reply has today's `topics` plus only the
  contract's additive keys at their neutral values;
* `GET /api/settings` and the public feature list: today's keys and values, plus only the new keys
  the contract names, each at its default (toggles false);
* every new endpoint family answers `409 feature_disabled` once its route exists (404 before).

The goldens are regenerated only from a checkout whose behaviour is 1.8.0:
`INFRA_OFF_WRITE_GOLDEN=1 betest.sh tests/test_infra_off.py -k golden` (never to make a red test
green: a difference is a finding).

[1.8.1 merge] The baseline is main, now 1.8.1: only 1.8.1's own differences were applied to the
golden by hand (`problem_count`; the three mellanox templates and `builtin_count` 22; the settings
`egress_allow_loopback_auto`, `important_port_auto_sensor`, `ingest_dropped_sources_max`,
`login_user_slowdown_after`, and `ingest_unknown_sources` = `drop` for a new installation). A write
run on the merged code was compared key by key: nothing else differs (the infra keys the contract
names are checked apart, as before).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import pytest
import uvicorn
import websockets

from netmon import kiosk
from netmon.app import create_app
from netmon.aws.flowlogs.settings import DEFAULTS as FLOWLOG_DEFAULTS
from netmon.db.engine import make_engine
from netmon.db.migrate import migration_head, run_migrations
from netmon.runtime import Runtime
from netmon.services.auth import hash_password_sync
from tests.conftest import (
    ADMIN,
    TEST_DATABASE_URL,
    _plain,
    db_url_for,
    make_device,
    make_sensor,
    make_settings,
    requires_db,
)
from tests.infra_helpers import down_revision_of

pytestmark = requires_db

GOLDEN = Path(__file__).parent / "fixtures" / "infra_off_golden.json"
WRITE_GOLDEN = os.environ.get("INFRA_OFF_WRITE_GOLDEN") == "1"
# main's head below the infra chain (1.8.0: `0027`; since the 1.8.1 merge `0030`): never a
# hard-coded number (data-model § [infra-F0] Migration numbering)
BASE_1_8_0 = down_revision_of("infra_teams")

# ---------------------------------------------------------- what the contract adds (OFF values)
# Feature registry names (data-model § [teams-T] Settings keys, § [dash-D1] Feature toggle,
# § [infra-F0] Settings keys): all OFF by default, also after the upgrade.
NEW_FEATURES = (
    "user_teams",
    "dashboards",
    "infra_servers",
    "infra_virtualization",
    "infra_storage",
    "infra_hardware",
    "infra_applications",
    "infra_mgmt_cmdlets",  # [infra-S6] option B
    "aws_inventory",  # [1.10] AWS inventory
    "aws_flow_logs",  # [1.10.0] part 2 (network line): VPC Flow Logs, OFF by default
)
# Settings keys the contract adds, with their code defaults. A callable checks a computed default.
NEW_SETTINGS: dict[str, Any] = {
    **{f"feature_{n}_enabled": False for n in NEW_FEATURES},
    # [1.10.0] part 2 (network line): the VPC Flow Logs limits at their code defaults
    **FLOWLOG_DEFAULTS,
    # [1.10.0 search, on-prem] owner item 1: the search for on-prem flows, OFF by default
    "flows_device_search_enabled": False,
    # [1.10.0 search, exposure] the Internet exposure view of Flows > AWS, OFF by default, and its
    # two limits at their code defaults (also in FLOWLOG_DEFAULTS above: listed as the contract)
    "flows_exposure_enabled": False,
    "aws_flowlogs_exposure_sensitive_ports": [
        22,
        23,
        135,
        139,
        445,
        1433,
        1521,
        2375,
        3306,
        3389,
        5432,
        5900,
        5985,
        5986,
        6379,
        9200,
        11211,
        27017,
    ],
    "aws_flowlogs_exposure_top_sources": 5,
    # [1.10.0] former constants of the filter language / suggestions (the old values)
    "aws_flowlogs_filter_errors_max": 20,
    "aws_flowlogs_filter_candidates_max": 10,
    "aws_flowlogs_lookup_max": 100,
    # [1.10.0] owner item 8: the new-version check, OFF (no request of any kind while OFF)
    "update_check_enabled": False,
    "update_check_interval_h": 24,
    "update_check_url": "https://api.github.com/repos/shacharyekutiel/networkmonitor/releases/latest",
    "update_check_notes_max_chars": 4000,  # [1.10.0] former constants
    "update_check_timeout_s": 20,
    "update_check_connect_timeout_s": 10,
    # [teams-T]
    "teams_ldap_max_groups_per_login": 50,
    # [dash-D1] Limits
    "dashboards_max_per_user": 100,
    "dashboards_max_per_team": 200,
    "dashboards_max_widgets": 60,
    "dashboards_max_variables": 3,
    "dashboards_max_chart_series": 8,
    "dashboards_max_selector_items": 2000,
    "dashboards_data_budget_ms": 3000,
    "dashboards_data_max_bytes": 2_097_152,
    "dashboards_definition_max_bytes": 262_144,
    "dashboards_revisions_kept": 20,
    "dashboards_cache_s": 5,
    "dashboards_chart_max_points": 2000,
    "kiosk_rotation_max": 20,
    "ws_subscription_max_ids": 5000,
    # [infra-F0]
    "infra_user_sql_allowed": False,
    "templates_auto_upgrade": False,
    "infra_auth_backoff_enabled": True,
    "infra_auth_backoff_failures": 2,
    "infra_auth_backoff_initial_s": 3600,
    "infra_auth_backoff_max_s": 86_400,
    "infra_auth_backoff_targets": 5,
    "infra_auth_backoff_window_s": 600,
    "infra_unknown_on_collection_failure": True,
    "infra_set_max_instances": 500,
    "infra_view_max_rows": 5000,
    "infra_binding_snapshot_max_bytes": 262_144,
    "infra_response_max_bytes": 4_194_304,
    "infra_query_max_rows": 5000,
    "infra_sessions_per_target": 1,
    "infra_collect_concurrency": lambda v: isinstance(v, int) and 1 <= v <= 1024,
    "infra_result_queue_max": 10_000,
    "infra_write_batch_max": lambda v: v in (250, 500),  # automatic: by DB mode (IT-X6)
    "infra_lag_warning_s": 30,
    "infra_lag_critical_s": 120,
    "infra_version_probe_interval_s": 86_400,
    "infra_instance_event_threshold": 5,
    # contract 1acf2e2 (IT-X27): first collections spread over up to 60 s above a burst of 10
    "infra_first_collection_spread_s": 60,
    "infra_first_collection_burst": 10,
    "infra_unbind_max_rounds": 3,  # IT.3.14 the unbind's lock loop
    "infra_unbind_max_restarts": 3,
    "infra_unbind_backoff_ms": 50,
    # [infra-S1] data-model § [infra-S1] Settings keys (S1-07)
    "infra_maintenance_follows_host": True,
    "infra_vsphere_block_excess_privileges": True,
    "infra_collect_threads_vsphere": lambda v: type(v) is int and 2 <= v <= 8,  # automatic
    "infra_vsphere_update_interval_s": 15,
    "infra_vsphere_resync_interval_s": 86_400,
    "infra_vsphere_perf_batch": 250,
    "infra_vsphere_inventory_max_objects": 100_000,
    "infra_vsphere_privilege_check_interval_s": 86_400,
    "infra_vsphere_privilege_batch": 200,
    "infra_vsphere_tags_interval_s": 600,
    "infra_vsphere_poweroff_lookback_s": 600,
    "infra_vsphere_host_device_cap": 200,
    "infra_vm_autopromote_cap": 200,
    "infra_inventory_removed_retention_days": 30,
    "infra_object_change_debounce_s": 60,
    "infra_support_end_notice_days": 90,
    "infra_object_picker_max": 50,
    "infra_maintenance_follow_horizon_s": 3600,
    "infra_forecast_window_days": 14,  # S1-15
    "infra_forecast_min_days": 3,
    "infra_forecast_min_r2_pct": 50,
    "infra_forecast_max_days": 3650,
    # [infra-S2] S2-05 (data-model § [infra-S2] Settings keys)
    "infra_storage_block_excess_privileges": True,
    "infra_storage_privilege_check_interval_s": 86_400,
    "infra_rest_page_size": 1000,
    "infra_rest_server_timeout_s": 15,
    "infra_rest_cursor_lookback_s": 900,
    "infra_vendor_events_max_per_poll": 100,
    # [infra-S3] S3-06 (data-model § [infra-S3] Settings keys; threads: automatic)
    "infra_winrm_https_only": True,
    "infra_ntlm_allowed": False,
    "infra_winrm_block_excess_privileges": True,
    "infra_collect_threads_winrm": lambda v: type(v) is int and 2 <= v <= 8,
    "infra_winrm_max_envelope_bytes": 512_000,
    "infra_winrm_max_elements": 100,
    "infra_winrm_privilege_check_interval_s": 86_400,
    "infra_eventlog_lookback_s": 900,
    "infra_winrm_perf_timeout_s": 60,  # [win-preview]
    "infra_ad_import_page_size": 500,
    "infra_ad_import_max": 5000,
    "infra_param_list_max_items": 64,  # [infra-S3] S3-12
    "infra_cluster_node_retry_s": 300,  # [infra-S4] S4-05
    # [infra-S5] S5-07 (architecture § IT.10.11; owner items 19-22 as settings)
    "infra_sql_block_excess_privileges": True,
    "infra_sql_ag_device_auto": False,
    "infra_sql_statement_timeout_s": 30,
    "infra_sql_lock_timeout_ms": 5000,
    "infra_sql_privilege_check_interval_s": 86_400,
    "infra_sql_privilege_db_batch": 100,
    "infra_sql_browser_timeout_ms": 2000,
    "infra_sql_backup_full_warning_h": 168,
    "infra_sql_backup_full_down_h": 336,
    "infra_sql_backup_log_warning_h": 4,
    "infra_sql_backup_log_down_h": 24,
    "infra_sql_database_sensor_max": 500,
    "infra_sql_backup_skip_databases": ["model", "tempdb"],
    "infra_sql_job_failed_status": "warning",
    "infra_sql_privilege_skip_dbs": "",  # owner item 40
    # [infra-S6] S6-03 (architecture § IT.11.13; owner items 24-28 as settings)
    "infra_mgmt_cmdlets_block_excess": True,
    "infra_exchange_psrp_https_only": True,
    "infra_ldap_page_size": 500,
    "infra_ldap_timeout_s": 30,
    "infra_probe_timeout_s": 10,
    "infra_psrp_operation_timeout_s": 60,
    "infra_psrp_max_objects": 5000,
    "infra_exchange_privilege_check_interval_s": 86_400,
    "infra_exchange_psrp_server_retry_s": 300,
    "infra_exchange_queue_warning": 100,
    "infra_exchange_queue_down": 500,
    "infra_exchange_poison_warning": 0,
    "infra_exchange_cert_warning_days": 60,
    "infra_exchange_cert_down_days": 14,
    "infra_first_run_concurrency": 4,  # QA8 DEFECT_CONFIRM_BIND
    "infra_soon_queue_max": 1000,  # run_soon while the collector starts
    "infra_exchange_db_not_preferred_status": "warning",
    "infra_exchange_maintenance_status": "warning",
    # [infra-S7] S7-06 (architecture § IT.12.12; owner items 30-36 as settings)
    "infra_sharepoint_member_auto": False,
    "infra_sharepoint_web_app_warning_ms": 2000,
    "infra_sharepoint_web_app_down_ms": 10_000,
    "infra_sharepoint_health_score_warning": 6,
    "infra_sharepoint_health_score_down": 9,
    "infra_sharepoint_cert_warning_days": 60,
    "infra_sharepoint_cert_down_days": 14,
    "infra_each_member_requests_max": 400,
    "infra_sharepoint_app_pool_sensor_max": 100,
    "infra_sharepoint_content_db_warning_gb": 200,
    "infra_sharepoint_content_db_down_gb": 0,
    "infra_sharepoint_app_pools_ignore": ["SharePoint Web Services Root"],
    "infra_sharepoint_app_pool_stopped_status": "down",
    # [1.10] AWS inventory (services.settings.AWS_LIMITS: the contract values as defaults)
    "aws_inventory_interval_min": 15,
    "aws_change_retention_days": 180,
    "aws_inventory_max_pages": 200,
    "aws_inventory_concurrency": 4,
    "aws_inventory_max_row_kb": 256,
    "aws_inventory_max_page_mb": 64,
    "aws_deleted_keep_days": 30,
    "aws_inventory_tag_keys": [],  # only these tag keys are stored besides Name (none)
    # [idea-S5] keep a device template in sync (services.settings.SYNC_LIMITS)
    "template_sync_interval_min": 60,
    "template_sync_max_new": 32,
    "template_sync_event_min": 1,
    # [1.11 stage C] D3/H3 (owner 2026-12-27): the bound of a discovery rule's opt-in keep_days
    "discovery_keep_days_max": 365,
    # contract 2308a04: always present, the automatic values and whether they are in effect
    # ([infra-S1]: the third automatic key)
    "settings_automatic": lambda v: (
        set(v)
        == {
            "infra_collect_concurrency",
            "infra_write_batch_max",
            "infra_collect_threads_vsphere",
            "infra_collect_threads_winrm",  # [infra-S3]
        }
        and all(e["active"] is True and type(e["value"]) is int for e in v.values())
    ),
    # [ws-burst] / [ops] (1.9.0 integration: the ops line is not in the 1.8.1 baseline): the keys
    # data-model § [ws-burst] WebSocket outbox settings and § [ops] Settings keys name, at the
    # defaults those tables state (the former fixed values; `discovery_keep_scans` 200: owner)
    "ws_queue_max_frames": 10_000,
    "ws_send_timeout_s": 30,
    "operations_retention_days": 30,
    "operations_flush_interval_s": 2,
    "operations_frame_interval_ms": 500,
    "operations_failure_details_max": 1000,
    "operations_result_details_max": 10_000,
    "operations_active_max_per_user": 20,
    "operations_sensor_batch_size": 1000,
    "sensor_bulk_sync_max": 1000,
    "tree_move_sync_max_devices": 5000,
    "tree_move_sync_max_groups": 1000,
    "discovery_import_sync_max_items": 256,
    "discovery_keep_scans": 200,
    "existing_problems_notify_max": 10_000,
    "audit_export_direct_max_rows": 100_000,
    "config_export_direct_max_devices": 2000,
    "assistant_export_direct_max_rows": 5000,
    "exports_assistant_max_rows": 100_000,
    "exports_assistant_timeout_s": 300,
    "exports_retention_hours": 72,
    "exports_max_total_mb": 5120,
    "exports_min_free_mb": 1024,
    "exports_concurrency": 2,
    # [1.9.0 merge] the network line's configurable ceilings (api.md "[next] Configurable
    # ceilings"): the former hard-coded values
    "snmp_template_table_max_rows": 1000,
    "snmp_topology_max_rows": 5000,
    "snmp_port_table_max_rows": 5000,
    # [1.10.0] [idea-S6] the assistant tools' ceilings (the former constants)
    "assistant_infra_cloud_max": 100,
    "assistant_infra_changes_max": 200,
    "assistant_infra_changes_days": 31,
    "assistant_infra_objects_max": 100,
    # [1.9.0] no `config_export_max_devices`: folded into config_export_direct_max_devices
    # [1.10.0] ש7 poll robustness (api.md § [1.10.0] Poll robustness; netmon.poller.guard):
    # protections ON by default; nothing visible changes for a healthy system
    "poll_write_timeouts_enabled": True,
    "poll_write_lock_timeout_ms": 5000,
    "poll_write_statement_timeout_s": 30,
    "poll_stuck_watch_enabled": True,
    "poll_stuck_margin_s": 60,
    "sensor_stuck_intervals": 3,
    # [1.10.0] former constants made settings (the defaults are the old values)
    "poll_write_failure_event_every_s": 3600,
    "assistant_flow_rows_max": 25,
    "assistant_flow_windows_max": 25,
    "assistant_flow_filter_errors_max": 10,
    "assistant_flow_candidates_max": 10,
    "assistant_flow_resolved_items_max": 20,
    "aws_cert_expiring_days": 30,
    "aws_http_connect_timeout_s": 10,
    "aws_http_timeout_s": 90,
    "aws_stream_first_event_timeout_s": 60,
    "aws_stream_idle_timeout_s": 30,
    "aws_metadata_timeout_s": 2,
}
ADDITIVE_KIOSK_SCREEN = {  # api.md § [dash-D1] Kiosk screens
    "dashboards": [],
    "rotation_s": 30,
    "display": "fit",  # owner decision 2026-12-03
    "viewport": None,
}
ADDITIVE_KIOSK_VIEW = {"rotation": None, "dashboard": None}
# api.md § [dash-D1] WebSocket: `subscribed` additive keys, OFF / unfiltered
ADDITIVE_SUBSCRIBED = {
    "filtered": False,
    "sensor_ids": 0,
    "device_ids": 0,
    "binding_ids": 0,
    "overflow": False,
}
# Endpoint families of the contract that answer 409 feature_disabled while OFF.
OFF_ENDPOINTS = (
    ("GET", "/api/dashboards", "dashboards"),
    ("POST", "/api/dashboards/data-preview", "dashboards"),
    ("GET", "/api/teams", "user_teams"),
    ("GET", "/api/infra/kinds", None),  # None: any infra area feature
    # [infra-S2] api.md § [infra-S2] Endpoints: every one 409 while infra_storage is OFF
    ("GET", "/api/infra/storage", "infra_storage"),
    ("GET", "/api/infra/storage/1", "infra_storage"),
    ("POST", "/api/infra/storage/1/privileges/check", "infra_storage"),
    ("POST", "/api/infra/storage/1/privileges/accept", "infra_storage"),
    ("DELETE", "/api/infra/storage/1/privileges/accept", "infra_storage"),
    ("PUT", "/api/devices/1/node-credentials/storage_api", "infra_storage"),
    ("PUT", "/api/groups/1/node-credentials/storage_api", "infra_storage"),
    # [infra-S3] api.md § [infra-S3] Endpoints: every one 409 while infra_servers is OFF
    ("GET", "/api/infra/servers", "infra_servers"),
    ("GET", "/api/infra/servers/1", "infra_servers"),
    ("POST", "/api/infra/servers/1/privileges/check", "infra_servers"),
    ("POST", "/api/infra/servers/1/privileges/accept", "infra_servers"),
    ("DELETE", "/api/infra/servers/1/privileges/accept", "infra_servers"),
    ("POST", "/api/infra/servers/privileges/accept-bulk", "infra_servers"),
    ("GET", "/api/discovery/ad-import/sources", "infra_servers"),
    ("POST", "/api/discovery/ad-import/ou-tree", "infra_servers"),
    ("POST", "/api/discovery/ad-import/preview", "infra_servers"),
    ("POST", "/api/discovery/ad-import", "infra_servers"),
    ("PUT", "/api/devices/1/node-credentials/winrm", "infra_servers"),
    ("PUT", "/api/groups/1/node-credentials/winrm", "infra_servers"),
    # [infra-S4] api.md § [infra-S4] Endpoints: every one 409 while infra_servers is OFF
    ("GET", "/api/infra/clusters", "infra_servers"),
    ("GET", "/api/infra/clusters/1", "infra_servers"),
    ("GET", "/api/infra/clusters/1/nodes/preview", "infra_servers"),
    ("POST", "/api/infra/clusters/1/nodes/confirm", "infra_servers"),
    ("POST", "/api/infra/clusters/1/nodes/2/unlink", "infra_servers"),
    ("PUT", "/api/infra/clusters/1/node-order", "infra_servers"),
    # [infra-S6] api.md § [infra-S6] Endpoints: every one 409 while infra_applications is OFF
    ("GET", "/api/infra/exchange", "infra_applications"),
    ("GET", "/api/infra/exchange/1", "infra_applications"),
    ("GET", "/api/infra/exchange/1/members/preview", "infra_applications"),
    ("POST", "/api/infra/exchange/1/members", "infra_applications"),
    ("PUT", "/api/infra/exchange/1/server-order", "infra_applications"),
    ("PUT", "/api/infra/exchange/1/cmdlets", "infra_applications"),
    ("POST", "/api/infra/exchange/1/privileges/check", "infra_applications"),
    ("POST", "/api/infra/exchange/1/privileges/accept", "infra_applications"),
    ("DELETE", "/api/infra/exchange/1/privileges/accept", "infra_applications"),
    ("PUT", "/api/devices/1/node-credentials/ldap", "infra_applications"),
    ("PUT", "/api/groups/1/node-credentials/ldap", "infra_applications"),
    ("PUT", "/api/devices/1/node-credentials/psrp", "infra_applications"),
    ("PUT", "/api/groups/1/node-credentials/psrp", "infra_applications"),
    # [infra-S7] api.md § [infra-S7] Endpoints: every one 409 while infra_applications is OFF
    ("GET", "/api/infra/sharepoint", "infra_applications"),
    ("GET", "/api/infra/sharepoint/1", "infra_applications"),
    ("GET", "/api/infra/sharepoint/1/members/preview", "infra_applications"),
    ("POST", "/api/infra/sharepoint/1/members", "infra_applications"),
    ("DELETE", "/api/infra/sharepoint/1/members/2", "infra_applications"),
)


# ---------------------------------------------------------------- normalisation
ISO = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)?$")


class Labels:
    """Ids → stable labels (`device:core-sw`) so a golden does not depend on sequence values."""

    def __init__(self) -> None:
        self.by_kind: dict[str, dict[int, str]] = {}

    def add(self, kind: str, id_: int, label: str) -> None:
        self.by_kind.setdefault(kind, {})[int(id_)] = f"{kind}:{label}"

    def of(self, key: str, value: int) -> Any:
        kind = {
            "sensor_id": "sensor",
            "device_id": "device",
            "group_id": "group",
            "parent_device_id": "device",
            "scope_group_id": "group",
            "user_id": "user",
            "ack_user_id": "user",
        }.get(key)
        if kind is None:
            return value
        return self.by_kind.get(kind, {}).get(int(value), f"{kind}:?{value}")


def normalise(obj: Any, labels: Labels, parent_kind: str | None = None) -> Any:
    """Replaces times by "<ts>" and known ids by labels; `parent_kind` labels a dict's own `id`."""
    if isinstance(obj, dict):
        if obj.get("kind") in ("device", "group") and "x" in obj:  # kiosk map node
            parent_kind = obj["kind"]
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k == "id" and isinstance(v, int) and parent_kind:
                out[k] = labels.by_kind.get(parent_kind, {}).get(v, f"{parent_kind}:?{v}")
            elif isinstance(v, int) and not isinstance(v, bool) and k.endswith("_id"):
                out[k] = labels.of(k, v)
            elif k in ("token_prefix",) and isinstance(v, str):
                out[k] = "<token-prefix>"
            else:
                child = {
                    "problem_sensors": "sensor",
                    "acknowledged_sensors": "sensor",
                    "unreachable_devices": "device",
                    "problems": None,
                    "down_devices": "device",
                    "group_tiles": "group",
                    "screen": "screen",
                    "recent_events": "event",
                    "recent_alerts": "event",
                }.get(k, parent_kind if isinstance(v, list) and k == "items" else None)
                out[k] = normalise(v, labels, child)
        return out
    if isinstance(obj, list):
        return [normalise(x, labels, parent_kind) for x in obj]
    if isinstance(obj, str) and ISO.match(obj):
        return "<ts>"
    return obj


def strip_additive(obj: dict[str, Any], additive: dict[str, Any], where: str) -> dict[str, Any]:
    """The contract's additive keys must, when present, carry exactly their OFF value; they are
    then removed so the rest is compared with today's golden."""
    out = dict(obj)
    for k, want in additive.items():
        if k in out:
            assert out[k] == want, (
                f"{where}: additive key {k!r} is {out[k]!r}, OFF value is {want!r}"
            )
            del out[k]
    return out


def check_new_settings(
    values: dict[str, Any], baseline_keys: set[str], where: str
) -> dict[str, Any]:
    """Every key not in today's set must be one the contract names, at its default."""
    unknown = sorted(set(values) - baseline_keys - set(NEW_SETTINGS))
    assert not unknown, f"{where}: settings keys the contract does not name: {unknown}"
    for k in set(values) & set(NEW_SETTINGS) - baseline_keys:
        want = NEW_SETTINGS[k]
        ok = want(values[k]) if callable(want) else values[k] == want
        assert ok, f"{where}: {k} = {values[k]!r}, contract default {want!r}"
    return {k: v for k, v in values.items() if k in baseline_keys}


def check_features(features: dict[str, bool], baseline: dict[str, bool], where: str) -> None:
    unknown = sorted(set(features) - set(baseline) - set(NEW_FEATURES))
    assert not unknown, f"{where}: features the contract does not name: {unknown}"
    for n in NEW_FEATURES:
        if n in features:
            assert features[n] is False, f"{where}: new feature {n} is ON"
    assert {k: v for k, v in features.items() if k in baseline} == baseline, where


def golden() -> dict[str, Any]:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def write_golden(part: str, value: Any) -> None:
    data = golden() if GOLDEN.exists() else {}
    data[part] = value
    GOLDEN.write_text(
        json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True) + "\n", "utf-8"
    )


def compare(part: str, value: Any) -> None:
    if WRITE_GOLDEN:
        write_golden(part, value)
        return
    want = golden()[part]
    assert value == want, f"{part} differs from 1.8.0 (golden): see the assertion diff"


# ---------------------------------------------------------------- fixture inventory
async def sql(rt: Runtime, query: str, *args: Any) -> Any:
    conn = await asyncpg.connect(_plain(rt.settings.database_url))
    try:
        return await conn.fetch(query, *args)
    finally:
        await conn.close()


async def inventory(rt: Runtime, admin: httpx.AsyncClient) -> Labels:
    """Two sites, five devices, problems in every state the home page shows: down, warning,
    acknowledged, unreachable, paused, up; status-change events at fixed times."""
    lb = Labels()
    groups = {}
    for name in ("Site A", "Site B"):
        r = await admin.post("/api/groups", json={"name": name})
        assert r.status_code == 201, r.text
        groups[name] = r.json()["id"]
        lb.add("group", groups[name], name)
    for g in (await admin.get("/api/groups", params={"parent_id": "root"})).json()["items"]:
        lb.add("group", g["id"], g["name"])
    devs = {}
    for name, host, site in (
        ("core-sw", "10.20.0.1", "Site A"),
        ("edge-1", "10.20.0.2", "Site A"),
        ("srv-db", "10.20.1.5", "Site B"),
        ("srv-web", "10.20.1.6", "Site B"),
        ("printer", "10.20.1.9", "Site B"),
    ):
        d = await make_device(admin, name=name, host=host, group_id=groups[site])
        devs[name] = d["id"]
        lb.add("device", d["id"], name)
    sens: dict[str, int] = {}
    for dev, name, typ, cfg in (
        ("core-sw", "Ping", "ping", {}),
        ("core-sw", "Web UI", "http", {"url": "http://10.20.0.1/"}),
        ("edge-1", "Ping", "ping", {}),
        ("srv-db", "Ping", "ping", {}),
        ("srv-db", "Port 5432", "tcp_port", {"port": 5432}),
        ("srv-web", "Ping", "ping", {}),
        ("srv-web", "HTTPS", "http", {"url": "https://10.20.1.6/"}),
        ("printer", "Ping", "ping", {}),
    ):
        s = await make_sensor(admin, devs[dev], typ, cfg, name=name)
        key = f"{dev}/{name}"
        sens[key] = s["id"]
        lb.add("sensor", s["id"], key)
    # statuses with fixed "since" times (ordering of the lists is by state, then by since)
    for key, status, msg, since in (
        ("core-sw/Ping", "down", "timeout", "2026-11-30T08:00:00Z"),
        ("core-sw/Web UI", "warning", "slow response", "2026-11-30T09:00:00Z"),
        ("edge-1/Ping", "unreachable", "parent down", "2026-11-30T08:00:05Z"),
        ("srv-db/Ping", "up", "", "2026-11-29T00:00:00Z"),
        ("srv-db/Port 5432", "down", "connection refused", "2026-11-30T10:00:00Z"),
        ("srv-web/Ping", "up", "", "2026-11-29T00:00:00Z"),
        ("srv-web/HTTPS", "warning", "certificate expires in 5 days", "2026-11-30T07:00:00Z"),
        ("printer/Ping", "up", "", "2026-11-29T00:00:00Z"),
    ):
        await sql(
            rt,
            "UPDATE sensors SET status = $1, status_message = $2, "
            "last_status_change_at = $3::text::timestamptz, last_check_at = $3::text::timestamptz "
            "WHERE id = $4",
            status,
            msg,
            since,
            sens[key],
        )
    r = await admin.patch(f"/api/sensors/{sens['printer/Ping']}", json={"enabled": False})
    assert r.status_code == 200, r.text
    await sql(rt, "UPDATE sensors SET status = 'paused' WHERE id = $1", sens["printer/Ping"])
    r = await admin.post(
        f"/api/sensors/{sens['srv-web/HTTPS']}/acknowledge", json={"comment": "renewal ordered"}
    )
    assert r.status_code == 200, r.text
    # the acknowledgement event is now; the status-change history at fixed times
    for i, (key, old, new, at) in enumerate(
        (
            ("srv-web/HTTPS", "up", "warning", "2026-11-30T07:00:00Z"),
            ("core-sw/Ping", "up", "down", "2026-11-30T08:00:00Z"),
            ("edge-1/Ping", "up", "unreachable", "2026-11-30T08:00:05Z"),
            ("core-sw/Web UI", "up", "warning", "2026-11-30T09:00:00Z"),
            ("srv-db/Port 5432", "up", "down", "2026-11-30T10:00:00Z"),
        )
    ):
        dev, name = key.split("/")
        row = await sql(
            rt,
            "INSERT INTO events (time, kind, sensor_id, device_id, sensor_name, device_name, "
            "old_status, new_status, message) VALUES ($1::text::timestamptz, 'status_change', "
            "$2, $3, $4, $5, $6, $7, $8) RETURNING id",
            at,
            sens[key],
            devs[dev],
            name,
            dev,
            old,
            new,
            f"{name} is {new}",
        )
        lb.add("event", row[0]["id"], f"{i}:{key}:{new}")
    labelled = set(lb.by_kind.get("event", {}))
    for row in await sql(rt, "SELECT id, kind, sensor_name, new_status FROM events ORDER BY id"):
        if row["id"] not in labelled:  # written by the API calls above (pause, acknowledge)
            lb.add("event", row["id"], f"{row['kind']}:{row['sensor_name']}:{row['new_status']}")
    for row in await sql(rt, "SELECT id, username FROM users"):
        lb.add("user", row["id"], row["username"])
    return lb


async def make_screen(admin: httpx.AsyncClient, **kw: Any) -> dict[str, Any]:
    body = {
        "name": kw.pop("name", "Wall"),
        "allowed_sources": ["127.0.0.0/8"],
        "widgets": ["summary", "down_devices", "problems", "recent_alerts", "map", "group_tiles"],
        "language": "en",
        **kw,
    }
    r = await admin.post("/api/kiosk-screens", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def kiosk_get(app: Any, token: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
        return await c.get("/api/kiosk/view", headers={"X-Netmon-Kiosk": token})


@pytest.fixture
async def noc(rt: Any, admin: httpx.AsyncClient, feats: Any, app: Any) -> AsyncIterator[Any]:
    feats(noc=True)
    if getattr(app.state, "kiosk_limiter", None) is not None:
        app.state.kiosk_limiter.clear()
    await rt.kiosk.feature_changed("noc", True)
    yield rt.kiosk
    await rt.kiosk.feature_changed("noc", False)


def _route_exists(app: Any, method: str, path: str) -> bool:
    """Whether the app serves `method path` (walks included routers: FastAPI >= 0.165 keeps them
    as `_IncludedRouter` entries with an `original_router`)."""

    def walk(routes: Any) -> bool:
        for route in routes:
            inner = getattr(route, "original_router", None)
            if inner is not None and walk(inner.routes):
                return True
            if getattr(route, "path", None) == "/{path:path}":
                continue  # the SPA's catch-all (present when the built SPA is there) serves no API
            rx = getattr(route, "path_regex", None)  # `{id}` patterns too ([infra-S2] paths)
            matches = rx.match(path) if rx is not None else getattr(route, "path", None) == path
            if matches and method in (getattr(route, "methods", None) or ()):
                return True
        return False

    return walk(app.routes)


# ---------------------------------------------------------------- golden: /api/dashboard, kiosk
async def test_golden_home_dashboard_admin_and_viewer(
    rt: Runtime, admin: httpx.AsyncClient, viewer: httpx.AsyncClient, feats: Any
) -> None:
    """`GET /api/dashboard` is byte-identical with the toggles OFF (api.md § [dash-D1] OFF is
    today) — admin (secrets revealed in sensor config) and viewer."""
    lb = await inventory(rt, admin)
    for row in await sql(rt, "SELECT id, username FROM users"):
        lb.add("user", row["id"], row["username"])
    for who, c in (("admin", admin), ("viewer", viewer)):
        r = await c.get("/api/dashboard")
        assert r.status_code == 200, r.text
        compare(f"dashboard_{who}", normalise(r.json(), lb))


async def test_golden_kiosk_screen_and_view(
    rt: Runtime, app: Any, admin: httpx.AsyncClient, noc: Any
) -> None:
    """A kiosk screen (no rotation rows) and its view: today's fixed widgets; only the contract's
    additive keys are new, at their OFF values."""
    lb = await inventory(rt, admin)
    site_a = next(k for k, v in lb.by_kind["group"].items() if v == "group:Site A")
    out = await make_screen(admin, name="Wall all", show_addresses=True)
    scoped = await make_screen(admin, name="Wall A", scope_group_id=site_a)
    for o in (out, scoped):
        lb.add("screen", o["item"]["id"], o["item"]["name"])
    items = (await admin.get("/api/kiosk-screens")).json()["items"]
    items = [strip_additive(i, ADDITIVE_KIOSK_SCREEN, "KioskScreen") for i in items]
    compare("kiosk_screens", normalise(items, lb, "screen"))
    for name, o in (("all", out), ("scope_a", scoped)):
        r = await kiosk_get(app, o["token"])
        assert r.status_code == 200, r.text
        view = strip_additive(r.json(), ADDITIVE_KIOSK_VIEW, "KioskView")
        compare(f"kiosk_view_{name}", normalise(view, lb))
    # the rotation keys while OFF: 409 feature_disabled once D1 knows them (api.md § Kiosk
    # screens); before, today's handling; in both cases the screen is unchanged
    seen = (await admin.get("/api/kiosk-screens")).json()["items"]
    has_rotation = "rotation_s" in seen[0]
    seen = [strip_additive(i, ADDITIVE_KIOSK_SCREEN, "KioskScreen") for i in seen]
    # [dash-D1] 2026-12-03: `display` is refused the same way (QA)
    for body in ({"rotation_s": 60}, {"dashboards": []}, {"display": "scroll"}):
        r = await admin.patch(f"/api/kiosk-screens/{out['item']['id']}", json=body)
        if has_rotation:
            assert r.status_code == 409, (body, r.status_code, r.text)
            err = r.json()["error"]
            assert err["code"] == "feature_disabled" and {"feature": "dashboards"} in err["details"]
        else:
            assert r.status_code < 500, r.text
    items = (await admin.get("/api/kiosk-screens")).json()["items"]
    if has_rotation:
        for i in items:
            assert (i.get("display"), i.get("viewport")) == ("fit", None), i
    items = [strip_additive(i, ADDITIVE_KIOSK_SCREEN, "KioskScreen") for i in items]
    assert normalise(items, lb, "screen") == normalise(seen, lb, "screen")


async def test_golden_settings_and_features(
    admin: httpx.AsyncClient, viewer: httpx.AsyncClient
) -> None:
    """`GET /api/settings` (admin) and `GET /api/settings/public`: today's keys and values; new
    keys only those the contract names, at their defaults; every new toggle OFF."""
    s = (await admin.get("/api/settings")).json()
    pub = (await viewer.get("/api/settings/public")).json()
    if WRITE_GOLDEN:
        compare("settings", s)
        compare("settings_public", pub)
        return
    g = golden()
    assert check_new_settings(s, set(g["settings"]), "GET /api/settings") == g["settings"]
    check_features(pub["features"], g["settings_public"]["features"], "public features")
    assert {k: v for k, v in pub.items() if k != "features"} == {
        k: v for k, v in g["settings_public"].items() if k != "features"
    }


async def test_new_endpoints_off(app: Any, admin: httpx.AsyncClient) -> None:
    """While OFF every new family answers 409 feature_disabled (once its route exists); before the
    route lands it is today's 404 (405 when a sibling pattern matches). `GET /api/teams/mine` is
    the documented exception: 200 []."""
    for method, path, feature in OFF_ENDPOINTS:
        r = await admin.request(method, path, json={} if method in ("POST", "PUT") else None)
        if not _route_exists(app, method, path):
            # not built yet: today's answer (404; 405 where a sibling path pattern matches)
            assert r.status_code in (404, 405), (path, r.status_code, r.text)
            continue
        assert r.status_code == 409, (path, r.status_code, r.text)
        body = r.json()
        assert body["error"]["code"] == "feature_disabled", body
        names = {d.get("feature") for d in body["error"].get("details") or []}
        if feature is None:
            # the area toggles ([infra-S6] `infra_mgmt_cmdlets` is not an area)
            areas = {n for n in NEW_FEATURES if n.startswith("infra_")} - {"infra_mgmt_cmdlets"}
            assert areas <= names, body
        else:
            assert feature in names, body
    r = await admin.get("/api/teams/mine")
    if _route_exists(app, "GET", "/api/teams/mine"):
        assert r.status_code == 200 and r.json() == {"items": []}, r.text
    else:
        assert r.status_code == 404, r.text


# [infra-S1] S1-12: the 2b-1 `MaintenanceWindow` keys (api.md § Maintenance windows); a window
# made by a user never carries `infra_follow`, ON or OFF
MAINTENANCE_WINDOW_KEYS = {
    "id", "name", "enabled", "scope", "group_id", "group_name", "device_id", "device_name",
    "kind", "starts_at", "ends_at", "weekdays", "start_time", "duration_min", "timezone",
    "comment", "active_now", "occurrence_start", "occurrence_end", "created_by", "created_at",
    "updated_at",
}  # fmt: skip


async def test_infra_s1_network_paths_off(admin: httpx.AsyncClient) -> None:
    """[infra-S1] OFF: a maintenance window object has exactly today's keys (list and detail),
    its edit works as today, and `dependency.mode = "infra"` is refused (409 feature_disabled)
    on devices and groups while the old modes keep working."""
    from datetime import UTC, datetime, timedelta

    start = datetime.now(UTC) + timedelta(days=2)
    r = await admin.post(
        "/api/maintenance-windows",
        json={
            "name": "off-golden",
            "scope": "global",
            "kind": "once",
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(hours=1)).isoformat(),
        },
    )
    assert r.status_code == 201, r.text
    assert set(r.json()) == MAINTENANCE_WINDOW_KEYS
    wid = r.json()["id"]
    items = (await admin.get("/api/maintenance-windows")).json()["items"]
    assert all(set(i) == MAINTENANCE_WINDOW_KEYS for i in items)
    r = await admin.patch(f"/api/maintenance-windows/{wid}", json={"name": "off-golden-2"})
    assert r.status_code == 200 and set(r.json()) == MAINTENANCE_WINDOW_KEYS
    assert (await admin.delete(f"/api/maintenance-windows/{wid}")).status_code == 204
    d = await make_device(admin, name="off-dep", host="10.9.9.9")
    r = await admin.patch(f"/api/devices/{d['id']}", json={"dependency": {"mode": "infra"}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "feature_disabled"
    r = await admin.patch(f"/api/devices/{d['id']}", json={"dependency": {"mode": "none"}})
    assert r.status_code == 200 and r.json()["dependency"]["mode"] == "none"
    await admin.delete(f"/api/devices/{d['id']}")


# [infra-S2] data-model § [infra-S2] "OFF is today"
STORAGE_PROFILE = {
    "kind": "storage_api",
    "name": "off-ontap",
    "credentials": {"auth": "basic", "username": "off-user", "password": "off-secret-1"},
}


async def test_infra_s2_storage_off(rt: Runtime, admin: httpx.AsyncClient) -> None:
    """[infra-S2] infra_storage OFF — also while another infra area is ON: every [infra-S2]
    endpoint answers 409 feature_disabled (infra_storage), a storage_api profile too (node
    credentials with another area ON: the test below);
    the event list accepts the new kind value and shows nothing; no netapp_ontap template is
    listed; nothing is stored in the new tables."""
    for others_on in (False, True):
        if others_on:
            rt.features.values["infra_virtualization"] = True
        try:
            # a node-table kind is written only while its own area is ON (lead ruling, 0f3ddbb)
            r = await admin.post("/api/connection-profiles", json=STORAGE_PROFILE)
            assert r.status_code == 409, (others_on, r.status_code, r.text)
            assert {"feature": "infra_storage"} in r.json()["error"]["details"], r.text
            if not others_on:
                d = await make_device(admin, name="off-ontap", host="192.0.2.50")
                r = await admin.put(
                    f"/api/devices/{d['id']}/node-credentials/storage_api",
                    json={"credentials": STORAGE_PROFILE["credentials"]},
                )
                assert r.status_code == 409, (others_on, r.status_code, r.text)
            r = await admin.get("/api/infra/storage")
            if r.status_code != 404:  # the route lands with S2-07
                assert r.status_code == 409, r.text
                assert r.json()["error"]["details"] == [{"feature": "infra_storage"}], r.text
            r = await admin.get("/api/events", params={"kind": "infra_vendor_event"})
            assert r.status_code == 200 and r.json()["items"] == [], r.text
            ids = [t.get("id") for t in (await admin.get("/api/device-templates")).json()["items"]]
            assert "netapp_ontap" not in ids, ids
        finally:
            rt.features.values.pop("infra_virtualization", None)
    for table in ("infra_storage_sources", "infra_query_cursors"):
        assert (await sql(rt, f"SELECT count(*) FROM {table}"))[0][0] == 0, table
    q = "SELECT count(*) FROM events WHERE kind = 'infra_vendor_event'"
    assert (await sql(rt, q))[0][0] == 0
    n = "SELECT count(*) FROM node_credentials WHERE kind = 'storage_api'"
    assert (await sql(rt, n))[0][0] == 0


async def test_infra_s2_storage_credential_needs_infra_storage(
    rt: Runtime, admin: httpx.AsyncClient
) -> None:
    rt.features.values["infra_virtualization"] = True
    try:
        d = await make_device(admin, name="off-ontap-virt", host="192.0.2.51")
        r = await admin.put(
            f"/api/devices/{d['id']}/node-credentials/storage_api",
            json={"credentials": STORAGE_PROFILE["credentials"]},
        )
        assert r.status_code == 409, (r.status_code, r.text)
        assert r.json()["error"]["details"] == [{"feature": "infra_storage"}], r.text
    finally:
        rt.features.values.pop("infra_virtualization", None)


# [infra-S3] data-model § [infra-S3] "OFF is today" (S3-Q2)
def _winrm_profile() -> dict[str, Any]:
    import secrets

    return {
        "kind": "winrm",
        "name": "off-windows",
        "credentials": {
            "auth": "basic",
            "username": "off-user",
            "transport": "https",
            "password": secrets.token_urlsafe(18),
        },  # fmt: skip
    }


async def test_infra_s3_servers_off(rt: Runtime, app: Any, admin: httpx.AsyncClient) -> None:
    """[infra-S3] infra_servers OFF — also while another infra area is ON: the winrm credential
    kind is refused (409 naming infra_servers, profile and node credentials); every [infra-S3]
    route answers 409 once it exists; `GET /api/events` ignores `log` / `source` while
    infra_servers and infra_storage are both OFF (no 422, today's rows) and no `Event` carries
    `vendor`; the Windows templates are neither listed nor bindable; `GET /api/infra/kinds` has
    no winrm capability while infra_servers is OFF; nothing is stored in the S3 tables."""
    prof = _winrm_profile()
    d = await make_device(admin, name="off-win", host="192.0.2.60")
    for others_on in (False, True):
        if others_on:
            rt.features.values["infra_virtualization"] = True
        try:
            r = await admin.post("/api/connection-profiles", json=prof)
            assert r.status_code == 409, (others_on, r.status_code, r.text)
            assert {"feature": "infra_servers"} in r.json()["error"]["details"], r.text
            for node in (f"/api/devices/{d['id']}", "/api/groups/1"):
                r = await admin.put(
                    f"{node}/node-credentials/winrm", json={"credentials": prof["credentials"]}
                )
                assert r.status_code == 409, (others_on, node, r.status_code, r.text)
                assert {"feature": "infra_servers"} in r.json()["error"]["details"], r.text
            for method, path in (
                ("GET", "/api/infra/servers"),
                ("GET", "/api/discovery/ad-import/sources"),
            ):
                if _route_exists(app, method, path):
                    r = await admin.request(method, path)
                    assert r.status_code == 409, (path, r.text)
                    assert r.json()["error"]["details"] == [{"feature": "infra_servers"}], r.text
            # the events list: log / source ignored (no 422 without device_id), the same rows
            plain = (await admin.get("/api/events", params={"page_size": 50})).json()["items"]
            for params in ({"log": "System"}, {"source": "Service Control Manager"},
                           {"log": ["System", "Application"], "source": "x"}):  # fmt: skip
                r = await admin.get("/api/events", params={"page_size": 50, **params})
                assert r.status_code == 200, (params, r.text)
                assert [e["id"] for e in r.json()["items"]] == [e["id"] for e in plain], params
            assert all("vendor" not in e for e in plain), [e for e in plain if "vendor" in e][:1]
            ids = [t.get("id") for t in (await admin.get("/api/device-templates")).json()["items"]]
            assert "windows_server" not in ids and "windows_app_generic" not in ids, ids
            r = await admin.post(
                f"/api/devices/{d['id']}/bindings",
                json={"template_id": "windows_server", "dry_run": True},
            )
            assert r.status_code in (404, 409, 422), (others_on, r.status_code, r.text)
            if others_on:
                caps = (await admin.get("/api/infra/kinds")).json().get("capabilities") or {}
                assert not {k for k in caps if k.startswith("winrm")}, caps
        finally:
            rt.features.values.pop("infra_virtualization", None)
    for table in ("infra_winrm_hosts", "infra_vendor_event_fields"):
        exists = (await sql(rt, "SELECT to_regclass($1) IS NOT NULL", table))[0][0]
        if exists:
            assert (await sql(rt, f"SELECT count(*) FROM {table}"))[0][0] == 0, table
    n = "SELECT count(*) FROM node_credentials WHERE kind = 'winrm'"
    assert (await sql(rt, n))[0][0] == 0
    n = "SELECT count(*) FROM connection_profiles WHERE kind = 'winrm'"
    assert (await sql(rt, n))[0][0] == 0
    await admin.delete(f"/api/devices/{d['id']}")


# [infra-S4] data-model § [infra-S4] / api.md § [infra-S4]: OFF is today (S4-Q2)
async def test_infra_s4_clusters_off(rt: Runtime, app: Any, admin: httpx.AsyncClient) -> None:
    """[infra-S4] infra_servers OFF — also while another infra area is ON: every cluster route
    answers 409 naming infra_servers; `windows_failover_cluster` is neither listed nor bindable
    (with or without the `cluster` body, dry run or not); the servers list with the S4 filter /
    sort is refused as the list is; nothing is stored in `infra_cluster_sources` and no
    `member_of` relation with source `winrm` exists."""
    clu = await make_device(admin, name="off-cluster", host="192.0.2.70", infra_kind="service")
    seed = await make_device(admin, name="off-node1", host="192.0.2.71", infra_kind="server")
    body = {"template_id": "windows_failover_cluster", "cluster": {"seed_device_id": seed["id"]}}
    for others_on in (False, True):
        if others_on:
            rt.features.values["infra_virtualization"] = True
        try:
            for method, path in (
                ("GET", "/api/infra/clusters"),
                ("GET", "/api/infra/clusters/1"),
                ("GET", "/api/infra/clusters/1/nodes/preview"),
                ("POST", "/api/infra/clusters/1/nodes/confirm"),
                ("POST", "/api/infra/clusters/1/nodes/2/unlink"),
                ("PUT", "/api/infra/clusters/1/node-order"),
            ):
                if not _route_exists(app, method, path):
                    continue
                r = await admin.request(
                    method, path, json={} if method in ("POST", "PUT") else None
                )
                assert r.status_code == 409, (others_on, path, r.status_code, r.text)
                assert r.json()["error"]["details"] == [{"feature": "infra_servers"}], r.text
            for params in ({"cluster_member": "true"}, {"sort": "cluster_member"}):
                r = await admin.get("/api/infra/servers", params=params)
                assert r.status_code == 409, (params, r.text)
            ids = [t.get("id") for t in (await admin.get("/api/device-templates")).json()["items"]]
            assert "windows_failover_cluster" not in ids, ids
            for dry in (True, False):
                for b in (body, {"template_id": "windows_failover_cluster"}):
                    r = await admin.post(
                        f"/api/devices/{clu['id']}/bindings", json={**b, "dry_run": dry}
                    )
                    assert r.status_code in (404, 409, 422), (others_on, dry, r.text)
        finally:
            rt.features.values.pop("infra_virtualization", None)
    assert (await sql(rt, "SELECT count(*) FROM infra_cluster_sources"))[0][0] == 0
    q = "SELECT count(*) FROM infra_relations WHERE source = 'winrm'"
    assert (await sql(rt, q))[0][0] == 0
    q = "SELECT count(*) FROM template_bindings WHERE device_id = $1"
    assert (await sql(rt, q, clu["id"]))[0][0] == 0
    for d in (clu, seed):
        await admin.delete(f"/api/devices/{d['id']}")


# [infra-S6] data-model § [infra-S6] / api.md § [infra-S6]: OFF is today (S6-Q2)
EXCHANGE_TEMPLATES = ("exchange_server", "exchange_endpoints", "exchange_org")
EXCHANGE_ROUTES = (
    ("GET", "/api/infra/exchange"),
    ("GET", "/api/infra/exchange/1"),
    ("GET", "/api/infra/exchange/1/members/preview"),
    ("POST", "/api/infra/exchange/1/members"),
    ("PUT", "/api/infra/exchange/1/server-order"),
    ("PUT", "/api/infra/exchange/1/cmdlets"),
    ("POST", "/api/infra/exchange/1/privileges/check"),
    ("POST", "/api/infra/exchange/1/privileges/accept"),
    ("DELETE", "/api/infra/exchange/1/privileges/accept"),
)


def _exchange_credentials() -> dict[str, dict[str, Any]]:
    import secrets

    pw = secrets.token_urlsafe(18)  # per run
    return {
        "ldap": {"source": "credential", "hosts": ["dc1.example.test"], "security": "ldaps",
                 "username": "svc-off@example.test", "password": pw, "verify_tls": True},
        "psrp": {"username": "svc-off@EXAMPLE.TEST", "password": pw, "realm": "EXAMPLE.TEST",
                 "transport": "https", "verify_tls": True},
    }  # fmt: skip


async def test_infra_s6_exchange_off(rt: Runtime, app: Any, admin: httpx.AsyncClient) -> None:
    """[infra-S6] infra_applications OFF — alone, while another infra area is ON, and while
    `infra_mgmt_cmdlets` is stored ON (option B inactive): every [infra-S6] route answers 409
    naming infra_applications; the `ldap` and `psrp` credential kinds are refused (profiles, node
    credentials, connection tests); the Exchange templates are neither listed nor bindable (dry
    run or not); the kinds list has no `mgmt_cmdlet` while the cmdlets toggle is OFF; turning the
    cmdlets ON while the area is OFF is refused (`422 feature_dependency`, nothing applied);
    nothing is stored: no `infra_exchange_orgs` row, no ldap / psrp credential, no `member_of`
    relation with source `ldap`, no `infra_exchange.*` audit row."""
    creds = _exchange_credentials()
    org = await make_device(admin, name="off-exorg", host="192.0.2.80", infra_kind="service")
    srv = await make_device(admin, name="off-exsrv", host="192.0.2.81", infra_kind="server")

    def body_of(r: httpx.Response) -> dict[str, Any]:
        return r.json()["error"]

    for state in ("all_off", "servers_on", "cmdlets_stored_on"):
        if state == "servers_on":
            rt.features.values["infra_servers"] = True
        if state == "cmdlets_stored_on":
            rt.features.values["infra_mgmt_cmdlets"] = True
        try:
            for method, path in EXCHANGE_ROUTES:
                if not _route_exists(app, method, path):
                    continue
                r = await admin.request(
                    method, path, json={} if method in ("POST", "PUT") else None
                )
                assert r.status_code == 409, (state, path, r.status_code, r.text)
                assert body_of(r)["details"] == [{"feature": "infra_applications"}], (state, r.text)
            for kind in ("ldap", "psrp"):
                r = await admin.post(
                    "/api/connection-profiles",
                    json={"kind": kind, "name": f"off-{kind}", "credentials": creds[kind]},
                )
                assert r.status_code == 409, (state, kind, r.status_code, r.text)
                assert {"feature": "infra_applications"} in body_of(r)["details"], r.text
                for node in (f"/api/devices/{org['id']}", "/api/groups/1"):
                    r = await admin.put(
                        f"{node}/node-credentials/{kind}", json={"credentials": creds[kind]}
                    )
                    assert r.status_code == 409, (state, node, kind, r.status_code, r.text)
                    assert {"feature": "infra_applications"} in body_of(r)["details"], r.text
                r = await admin.post(
                    "/api/connection-profiles/test",
                    json={"kind": kind, "device_id": org["id"], "credentials": creds[kind]},
                )
                assert r.status_code == 409, (state, kind, r.status_code, r.text)
            ids = [t.get("id") for t in (await admin.get("/api/device-templates")).json()["items"]]
            assert not set(EXCHANGE_TEMPLATES) & set(ids), ids
            for tpl, dev in (("exchange_org", org), ("exchange_server", srv),
                             ("exchange_endpoints", srv)):  # fmt: skip
                for dry in (True, False):
                    r = await admin.post(
                        f"/api/devices/{dev['id']}/bindings",
                        json={"template_id": tpl, "dry_run": dry},
                    )
                    assert r.status_code in (404, 409, 422), (state, tpl, dry, r.text)
            if state == "servers_on":
                kinds = {k["kind"] for k in (await admin.get("/api/infra/kinds")).json()["items"]}
                assert "mgmt_cmdlet" not in kinds, kinds
        finally:
            rt.features.values.pop("infra_servers", None)
            rt.features.values.pop("infra_mgmt_cmdlets", None)
    # the dependency: infra_mgmt_cmdlets cannot be turned ON while infra_applications is OFF
    before = (await admin.get("/api/settings")).json()
    r = await admin.put("/api/settings", json={"feature_infra_mgmt_cmdlets_enabled": True})
    assert r.status_code == 422, r.text
    assert body_of(r)["code"] == "feature_dependency", r.text
    assert body_of(r)["details"] == [
        {"feature": "infra_mgmt_cmdlets", "requires": "infra_applications"}
    ], r.text
    assert (await admin.get("/api/settings")).json() == before
    # nothing stored
    assert (await sql(rt, "SELECT count(*) FROM infra_exchange_orgs"))[0][0] == 0
    for kind in ("ldap", "psrp"):
        n = "SELECT count(*) FROM node_credentials WHERE kind = $1"
        assert (await sql(rt, n, kind))[0][0] == 0, kind
        n = "SELECT count(*) FROM connection_profiles WHERE kind = $1"
        assert (await sql(rt, n, kind))[0][0] == 0, kind
    q = "SELECT count(*) FROM infra_relations WHERE source = 'ldap'"
    assert (await sql(rt, q))[0][0] == 0
    q = "SELECT count(*) FROM template_bindings WHERE device_id = ANY($1::int[])"
    assert (await sql(rt, q, [org["id"], srv["id"]]))[0][0] == 0
    q = "SELECT count(*) FROM audit_log WHERE action LIKE 'infra_exchange.%'"
    assert (await sql(rt, q))[0][0] == 0
    for d in (org, srv):
        await admin.delete(f"/api/devices/{d['id']}")


# [infra-S7] data-model § [infra-S7] / api.md § [infra-S7]: OFF is today (S7-Q4). S7 adds no toggle,
# no credential kind and no table read while OFF: `infra_applications` gates all of it.
SHAREPOINT_TEMPLATES = ("sharepoint_server", "sharepoint_farm")
SHAREPOINT_ROUTES = (
    ("GET", "/api/infra/sharepoint"),
    ("GET", "/api/infra/sharepoint/1"),
    ("GET", "/api/infra/sharepoint/1/members/preview"),
    ("POST", "/api/infra/sharepoint/1/members"),
    ("DELETE", "/api/infra/sharepoint/1/members/2"),
)


async def test_infra_s7_sharepoint_off(rt: Runtime, app: Any, admin: httpx.AsyncClient) -> None:
    """[infra-S7] infra_applications OFF — alone and while `infra_servers` is ON: every [infra-S7]
    route answers 409 naming infra_applications; the SharePoint templates are neither listed nor
    bindable (dry run or not, with a `sharepoint` seed body); the S7 settings keys read their
    defaults (NEW_SETTINGS); nothing is stored: no `infra_sharepoint_farms` row,
    no binding, no `member_of` relation, no `infra_sharepoint.*` audit row."""
    farm = await make_device(admin, name="off-spfarm", host="192.0.2.82", infra_kind="service")
    srv = await make_device(admin, name="off-spsrv", host="192.0.2.83", infra_kind="server")
    s = (await admin.get("/api/settings")).json()
    for k, v in NEW_SETTINGS.items():
        if k.startswith(("infra_sharepoint_", "infra_each_member_")):
            assert s.get(k) == v, (k, s.get(k))
    web_apps = [{"id": "intranet", "host": "intranet.example.test"}]
    for state in ("all_off", "servers_on"):
        if state == "servers_on":
            rt.features.values["infra_servers"] = True
        try:
            for method, path in SHAREPOINT_ROUTES:
                if not _route_exists(app, method, path):
                    continue
                r = await admin.request(
                    method, path, json={"items": []} if method == "POST" else None
                )
                assert r.status_code == 409, (state, path, r.status_code, r.text)
                e = r.json()["error"]
                assert e["code"] == "feature_disabled", (state, r.text)
                assert e["details"] == [{"feature": "infra_applications"}], (state, r.text)
            ids = [t.get("id") for t in (await admin.get("/api/device-templates")).json()["items"]]
            assert not set(SHAREPOINT_TEMPLATES) & set(ids), ids
            bodies = (
                (srv, {"template_id": "sharepoint_server"}),
                (farm, {"template_id": "sharepoint_farm", "params": {"web_apps": web_apps},
                        "sharepoint": {"seed_device_id": srv["id"]}}),
            )  # fmt: skip
            for dev, body in bodies:
                for dry in (True, False):
                    r = await admin.post(
                        f"/api/devices/{dev['id']}/bindings", json={**body, "dry_run": dry}
                    )
                    assert r.status_code in (404, 409, 422), (state, body, dry, r.text)
        finally:
            rt.features.values.pop("infra_servers", None)
    assert (await sql(rt, "SELECT count(*) FROM infra_sharepoint_farms"))[0][0] == 0
    q = "SELECT count(*) FROM template_bindings WHERE device_id = ANY($1::int[])"
    assert (await sql(rt, q, [farm["id"], srv["id"]]))[0][0] == 0
    q = "SELECT count(*) FROM infra_relations WHERE from_device_id = ANY($1::int[])"
    assert (await sql(rt, q, [farm["id"], srv["id"]]))[0][0] == 0
    q = "SELECT count(*) FROM audit_log WHERE action LIKE 'infra_sharepoint.%'"
    assert (await sql(rt, q))[0][0] == 0
    for d in (farm, srv):
        await admin.delete(f"/api/devices/{d['id']}")


# ------------------------------------ golden: network objects (api.md § [infra-F0] Type changes)
def _own_kind(obj: dict[str, Any]) -> str | None:
    """Which object a dict is, for labelling its own `id` (sensors carry device_id + type)."""
    if "device_id" in obj and ("type" in obj or "sensor_type" in obj):
        return "sensor"
    if "host" in obj and "name" in obj:
        return "device"
    if "parent_id" in obj and "name" in obj:
        return "group"
    return None


def normalise_objects(obj: Any, lb: Labels) -> Any:
    """`normalise` for device / sensor / group objects nested in each other (the shared
    `normalise` above stays untouched: other tests import it)."""
    if isinstance(obj, dict):
        kind = _own_kind(obj)
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k == "id" and isinstance(v, int) and kind:
                out[k] = lb.by_kind.get(kind, {}).get(v, f"{kind}:?{v}")
            elif isinstance(v, int) and not isinstance(v, bool) and k.endswith("_id"):
                out[k] = lb.of(k, v)
            else:
                out[k] = normalise_objects(v, lb)
        return out
    if isinstance(obj, list):
        return [normalise_objects(x, lb) for x in obj]
    if isinstance(obj, str) and ISO.match(obj):
        return "<ts>"
    return obj


async def _network_objects(admin: httpx.AsyncClient, lb: Labels) -> dict[str, Any]:
    """The network responses the additive-key rule keeps byte-identical while every infra toggle
    is OFF: device / sensor objects (list and detail), the tree, groups, sensor types and the
    template list (schema-1 items only)."""
    dev = {v.split(":", 1)[1]: k for k, v in lb.by_kind["device"].items()}
    sen = {v.split(":", 1)[1]: k for k, v in lb.by_kind["sensor"].items()}
    out: dict[str, Any] = {}
    for part, path in (
        ("devices", "/api/devices"),
        ("device_core_sw", f"/api/devices/{dev['core-sw']}"),
        ("device_srv_web", f"/api/devices/{dev['srv-web']}"),
        ("sensors_core_sw", f"/api/sensors?device_id={dev['core-sw']}"),
        ("sensor_core_sw_web", f"/api/sensors/{sen['core-sw/Web UI']}"),
        ("sensor_srv_web_https", f"/api/sensors/{sen['srv-web/HTTPS']}"),
        ("tree", "/api/tree"),
        ("groups", "/api/groups"),
        ("sensor_types", "/api/sensor-types"),
        ("device_templates", "/api/device-templates"),
    ):
        r = await admin.get(path)
        assert r.status_code == 200, (path, r.status_code, r.text)
        out[part] = normalise_objects(r.json(), lb)
    lib = out["device_templates"].get("library") or {}
    if isinstance(lib.get("user_dir"), str):  # the test's temporary data directory
        assert lib["user_dir"].endswith("/templates"), lib
        lib["user_dir"] = "<data_dir>/templates"
    return out


async def test_golden_network_objects(rt: Runtime, admin: httpx.AsyncClient, feats: Any) -> None:
    """[infra-F0] additive-key rule (api.md § [infra-F0] Type changes): with every infra toggle
    OFF, `Device`, `Sensor`, the tree, groups, `GET /api/sensor-types` (binding-only types not
    listed) and `GET /api/device-templates` (no schema-2 item) are byte-identical to 1.8.0 after
    id / time normalisation. Then, as a contrast that proves the golden can see a change:
    `infra_applications` ON lists binding-only types with exactly `binding_only: true` and
    `source`, and OFF again restores the 1.8.0 list."""
    lb = await inventory(rt, admin)
    objects = await _network_objects(admin, lb)
    if WRITE_GOLDEN:
        compare("network_objects", objects)
        return
    want = golden()["network_objects"]
    for part, value in objects.items():
        assert value == want[part], f"{part} differs from 1.8.0 (golden): see the assertion diff"
    from netmon.services.features import FEATURES

    if "infra_applications" not in FEATURES:  # before F0 registered the areas
        return
    feats(infra_applications=True)
    r = await admin.get("/api/sensor-types")
    assert r.status_code == 200, r.text
    items_on = normalise_objects(r.json(), lb)["items"]
    items_off = want["sensor_types"]["items"]
    extra = [t for t in items_on if t not in items_off]
    assert extra, "infra_applications ON lists no binding-only sensor type"
    for t in extra:
        assert t.get("binding_only") is True and isinstance(t.get("source"), str), t
    assert [t for t in items_on if t in items_off] == items_off, "ON changed a network sensor type"
    feats(infra_applications=False)
    r = await admin.get("/api/sensor-types")
    assert normalise_objects(r.json(), lb) == want["sensor_types"], "OFF again: not the 1.8.0 list"


# ---------------------------------------------------------------- WebSocket: unsubscribed sockets
@pytest.fixture
async def server(app: Any, clean: None) -> AsyncIterator[int]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    srv = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    )
    task = asyncio.create_task(srv.serve())
    for _ in range(100):
        if srv.started:
            break
        await asyncio.sleep(0.05)
    yield port
    srv.should_exit = True
    await task


async def _next(ws: Any, timeout: float = 5.0) -> dict[str, Any]:
    return json.loads(await asyncio.wait_for(ws.recv(), timeout))


async def _frames_until(ws: Any, marker: str, timeout: float = 10.0) -> list[dict[str, Any]]:
    """Every frame up to (excluding) the `config.changed` marker frame with `action == marker`."""
    got: list[dict[str, Any]] = []

    async def loop() -> None:
        while True:
            m = json.loads(await ws.recv())
            if m["type"] == "config.changed" and m["data"].get("action") == marker:
                return
            got.append(m)

    await asyncio.wait_for(loop(), timeout)
    return got


async def test_ws_unsubscribed_and_syslog_sockets_receive_every_frame(
    rt: Runtime, server: int
) -> None:
    """api.md § [dash-D1] WebSocket "Backward compatibility": a socket that never subscribes
    `filtered` gets every frame, whatever else it subscribes; the `subscribed` reply is today's
    plus only the additive keys."""
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server}") as c:
        r = await c.post("/api/setup", json=ADMIN)
        assert r.status_code == 201, r.text
        headers = {"Cookie": f"netmon_session={r.cookies['netmon_session']}"}
    url = f"ws://127.0.0.1:{server}/ws"
    async with (
        websockets.connect(url, additional_headers=headers) as plain,
        websockets.connect(url, additional_headers=headers) as topics,
    ):
        for ws in (plain, topics):
            assert (await _next(ws))["type"] == "hello"
        await topics.send(json.dumps({"type": "subscribe", "topics": ["syslog", "trap", "nope"]}))
        sub = await _next(topics)
        assert sub["type"] == "subscribed"
        assert sub["data"]["topics"] == ["syslog", "trap"]
        assert strip_additive(sub["data"], ADDITIVE_SUBSCRIBED, "subscribed") == {
            "topics": ["syslog", "trap"]
        }
        await topics.send(json.dumps({"type": "unsubscribe", "topics": ["trap"]}))
        sub = await _next(topics)
        assert strip_additive(sub["data"], ADDITIVE_SUBSCRIBED, "subscribed") == {
            "topics": ["syslog"]
        }
        # value frames of many sensors (status unchanged, no acknowledgement), status frames,
        # other message types: all reach both sockets, in order
        sent: list[tuple[str, dict[str, Any]]] = []
        for i in range(1, 41):
            sent.append(
                (
                    "sensor.update",
                    {
                        "id": 1000 + i,
                        "device_id": 500 + i % 7,
                        "status": "up",
                        "status_changed": False,
                        "channels": [{"key": "rtt", "value": float(i)}],
                    },
                )
            )
        sent.append(
            (
                "sensor.update",
                {"id": 1001, "device_id": 501, "status": "down", "status_changed": True},
            )
        )
        sent.append(("device.status", {"id": 501, "status": "down"}))
        sent.append(("group.status", {"id": 3, "status": "down"}))
        sent.append(("event.new", {"id": 77, "kind": "status_change"}))
        for type_, data in sent:
            rt.hub.broadcast(type_, data)
        rt.hub.broadcast("config.changed", {"entity": "qa", "id": 0, "action": "end-marker"})
        # [ws-burst] (1.9.0 integration, api.md "Outbox, coalescing and `resync`"): the two states
        # of sensor 1001 are latest-state frames with only state frames between them, so the
        # outbox merges them in the first one's place (latest wins, `status_changed` kept). That
        # is the designed coalescing (sensor.update is on the allow-list); every other frame —
        # the status frames and the event — arrives as sent, in order.
        expected = [sent[40], *sent[1:40], *sent[41:]]
        for ws in (plain, topics):
            got = await _frames_until(ws, "end-marker")
            assert [(m["type"], m["data"]) for m in got] == expected
            assert ("event.new", {"id": 77, "kind": "status_change"}) in [
                (m["type"], m["data"]) for m in got
            ]


# ---------------------------------------------------------------- upgrade from a 1.8.0 database
async def _snapshot(conn: asyncpg.Connection, columns: dict[str, list[str]]) -> dict[str, Any]:
    out = {}
    for table, cols in sorted(columns.items()):
        if table == "alembic_version":
            continue
        collist = ", ".join(f'"{c}"' for c in cols)
        order = ", ".join(str(i + 1) for i in range(len(cols)))
        rows = await conn.fetch(f'SELECT {collist} FROM "{table}" ORDER BY {order}')
        out[table] = [tuple(str(v) for v in r.values()) for r in rows]
    return out


async def _columns(conn: asyncpg.Connection) -> dict[str, list[str]]:
    rows = await conn.fetch(
        "SELECT c.table_name, c.column_name FROM information_schema.columns c "
        "JOIN pg_tables t ON t.tablename = c.table_name AND t.schemaname = 'public' "
        "WHERE c.table_schema = 'public' ORDER BY c.table_name, c.ordinal_position"
    )
    cols: dict[str, list[str]] = {}
    for r in rows:
        cols.setdefault(r["table_name"], []).append(r["column_name"])
    return cols


async def _seed_1_8_0(url: str) -> tuple[str, dict[str, str]]:
    """1.8.0-shaped rows written as 1.8.0 would hold them; returns the kiosk token and the
    passwords."""
    token = kiosk.new_token()
    pw = {"admin": "Upgrade-admin-1", "viewer": "Upgrade-viewer-1"}
    c = await asyncpg.connect(url)
    try:
        for name, role in (("admin", "admin"), ("viewer", "viewer")):
            await c.execute(
                "INSERT INTO users (username, password_hash, role, language, preferences) "
                "VALUES ($1, $2, $3, $4, $5::jsonb)",
                name,
                hash_password_sync(pw[name]),
                role,
                "he" if role == "viewer" else "en",
                json.dumps({"theme": "dark", "menu.pinned": True} if role == "admin" else {}),
            )
        gid = await c.fetchval(
            "INSERT INTO groups (name, created_at, updated_at) "
            "VALUES ('Upgrade site', now(), now()) RETURNING id"
        )
        did = await c.fetchval(
            "INSERT INTO devices (group_id, name, host, created_at, updated_at) "
            "VALUES ($1, 'upg-sw', '10.30.0.1', now(), now()) RETURNING id",
            gid,
        )
        for name, status in (("Ping", "down"), ("Web", "up")):
            await c.execute(
                "INSERT INTO sensors (device_id, name, type, config, status, status_message, "
                "last_status_change_at, created_at, updated_at) "
                "VALUES ($1, $2, 'ping', '{}', $3, '', now(), now(), now())",
                did,
                name,
                status,
            )
        for key, value in (
            ("feature_noc_enabled", "true"),
            ("feature_audit_enabled", "true"),
            # a row left by the 2b-3 build that had a Teams-notification toggle (data-model § 2b-3:
            # "rows left by earlier builds are ignored"); it must not switch `user_teams` ON
            ("feature_teams_enabled", "true"),
            ("feature_api_tokens_enabled", "true"),
            ("default_language", '"he"'),
        ):
            await c.execute(
                "INSERT INTO settings (key, value) VALUES ($1, $2::jsonb) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                key,
                value,
            )
        await c.execute(
            "INSERT INTO kiosk_screens (name, token_hash, token_prefix, allowed_sources, widgets, "
            "language) VALUES ('Upgrade wall', $1, $2, $3, $4, 'en')",
            kiosk.token_hash(token),
            kiosk.token_prefix(token),
            ["127.0.0.0/8"],
            ["summary", "down_devices", "problems"],
        )
    finally:
        await c.close()
    return token, pw


async def test_upgrade_from_1_8_0_changes_nothing_and_everything_new_is_off(
    rt: Runtime, tmp_path: Path
) -> None:
    """A 1.8.0 database (migrations to `0027`, 1.8.0 rows) upgraded to this head: no existing row
    changes (every column 1.8.0 had), new toggles OFF — `user_teams` too, with the legacy
    `feature_teams_enabled = true` row a 2b-3 build left — kiosks show fixed widgets, the home
    endpoint answers."""
    assert TEST_DATABASE_URL
    mode_off = rt.settings.netmon_disable_timescale
    name = f"netmon_test_up180_{os.getpid()}_{id(tmp_path) % 100000}"
    admin_conn = await asyncpg.connect(_plain(TEST_DATABASE_URL))
    await admin_conn.execute(f'DROP DATABASE IF EXISTS "{name}"')
    await admin_conn.execute(f'CREATE DATABASE "{name}"')
    await admin_conn.close()
    url = db_url_for(name)
    engine = make_engine(url.replace("postgresql://", "postgresql+asyncpg://"))
    runtime: Runtime | None = None
    try:
        from netmon.db import timescale

        await run_migrations(engine, target=BASE_1_8_0)
        await timescale.bootstrap_status(engine, 90, disabled=bool(mode_off))
        token, pw = await _seed_1_8_0(url)
        c = await asyncpg.connect(url)
        try:
            assert await c.fetchval("SELECT version_num FROM alembic_version") == BASE_1_8_0
            cols_before = await _columns(c)
            before = await _snapshot(c, cols_before)
        finally:
            await c.close()
        # the upgrade itself (what `netmon serve` runs at start)
        await run_migrations(engine)
        c = await asyncpg.connect(url)
        try:
            assert await c.fetchval("SELECT version_num FROM alembic_version") == migration_head()
            cols_after = await _columns(c)
            for table, cols in cols_before.items():
                assert table in cols_after, f"upgrade dropped table {table}"
                assert set(cols) <= set(cols_after[table]), f"upgrade dropped columns of {table}"
            after = await _snapshot(c, cols_before)
        finally:
            await c.close()
        for table in before:
            assert after[table] == before[table], f"the upgrade changed rows of {table}"
        # start the upgraded install as an operator would
        settings = make_settings(
            url,
            tmp_path,
            **({"NETMON_DISABLE_TIMESCALE": "1"} if mode_off else {}),
        )
        runtime = Runtime(settings)
        await runtime.start(run_poller=False, maintenance=False)
        for n in NEW_FEATURES:
            assert not runtime.features.enabled(n), f"{n} is ON after the upgrade"
        app = create_app(runtime.settings, runtime=runtime, manage_runtime=False)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as a:
            r = await a.post("/api/auth/login", json={"username": "admin", "password": pw["admin"]})
            assert r.status_code == 200, r.text
            me = (await a.get("/api/auth/me")).json()["user"]
            assert me["preferences"] == {"theme": "dark", "menu.pinned": True}
            pub = (await a.get("/api/settings/public")).json()
            for n in NEW_FEATURES:
                assert pub["features"].get(n, False) is False, (
                    f"public feature {n} ON after upgrade"
                )
            assert pub["features"]["noc"] is True and pub["features"]["audit"] is True
            # the legacy rows stay ignored (2b-3): no `teams` / `api_tokens` feature, no key
            assert "teams" not in pub["features"] and "api_tokens" not in pub["features"]
            assert pub["default_language"] == "he"
            s = (await a.get("/api/settings")).json()
            for n in NEW_FEATURES:
                assert s.get(f"feature_{n}_enabled", False) is False, n
            assert "feature_teams_enabled" not in s and "feature_api_tokens_enabled" not in s
            dash = (await a.get("/api/dashboard")).json()
            assert dash["sensor_counts"]["down"] == 1 and dash["sensor_counts"]["total"] == 2
            assert [p["device_name"] for p in dash["problem_sensors"]] == ["upg-sw"]
            screens = (await a.get("/api/kiosk-screens")).json()["items"]
            assert [x["name"] for x in screens] == ["Upgrade wall"]
            strip_additive(screens[0], ADDITIVE_KIOSK_SCREEN, "KioskScreen after upgrade")
            for method, path, _feature in OFF_ENDPOINTS:
                r = await a.request(method, path, json={} if method in ("POST", "PUT") else None)
                assert r.status_code in (
                    (409,) if _route_exists(app, method, path) else (404, 405)
                ), (
                    path,
                    r.status_code,
                )
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as k:
            r = await k.get("/api/kiosk/view", headers={"X-Netmon-Kiosk": token})
            assert r.status_code == 200, r.text
            view = strip_additive(r.json(), ADDITIVE_KIOSK_VIEW, "KioskView after upgrade")
            assert view["summary"]["device_counts"]["total"] == 1
            assert [d["name"] for d in view["down_devices"]] == ["upg-sw"]
            assert view["map"] is None  # widget not configured: as 1.8.0
    finally:
        if runtime is not None:
            await runtime.stop()
        await engine.dispose()
        admin_conn = await asyncpg.connect(_plain(TEST_DATABASE_URL))
        await admin_conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin_conn.close()
