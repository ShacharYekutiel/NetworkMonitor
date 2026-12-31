"""Runtime settings stored in the `settings` table, with code defaults."""

from __future__ import annotations

import copy
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from netmon.assistant.config import SCALAR_DEFAULTS as ASSISTANT_DEFAULTS
from netmon.assistant.flowlimits import DEFAULTS as ASSISTANT_FLOW_DEFAULTS
from netmon.aws.certs import SETTINGS_DEFAULTS as AWS_CERT_DEFAULTS
from netmon.aws.flowlogs.settings import DEFAULTS as FLOWLOG_DEFAULTS
from netmon.aws.transport import SETTINGS_DEFAULTS as AWS_HTTP_DEFAULTS
from netmon.flows.settings import DEFAULTS as FLOW_DEFAULTS
from netmon.models import Setting
from netmon.poller.guard import DEFAULTS as POLL_DEFAULTS
from netmon.services import secretbox
from netmon.services.alert_grouping import SETTINGS_DEFAULTS as GROUPING_DEFAULTS
from netmon.services.ceilings import DEFAULTS as CEILING_DEFAULTS
from netmon.services.features import FEATURES
from netmon.services.home_map import DEFAULT as HOME_MAP_DEFAULT
from netmon.services.security import DEFAULTS as SECURITY_DEFAULTS
from netmon.services.settings_ops import OPERATIONS_KEYS
from netmon.services.settings_ops import SETTINGS_DEFAULTS as OPERATIONS_DEFAULTS
from netmon.services.settings_p3c import DEFAULTS as P3C_DEFAULTS
from netmon.services.severity import DEFAULT_MAPPING as SEVERITY_DEFAULT_MAPPING
from netmon.services.update_check import SETTINGS_DEFAULTS as UPDATE_CHECK_DEFAULTS

# [dash-D1] dashboard builder limits (data-model § [dash-D1] Limits; owner rule (a): no
# hard-coded ceilings, every limit is a setting whose reason the UI shows): key -> (default,
# minimum, maximum). Code defaults, no rows; `ws_subscription_max_ids` is read by api/ws.py.
DASHBOARD_LIMITS: dict[str, tuple[int, int, int]] = {
    "dashboards_max_per_user": (100, 1, 10_000),
    "dashboards_max_per_team": (200, 1, 10_000),
    "dashboards_max_widgets": (60, 1, 500),
    "dashboards_max_variables": (3, 0, 10),
    "dashboards_max_chart_series": (8, 1, 50),
    "dashboards_max_selector_items": (2000, 10, 100_000),
    "dashboards_data_budget_ms": (3000, 500, 30_000),
    "dashboards_data_max_bytes": (2_097_152, 262_144, 16_777_216),
    "dashboards_definition_max_bytes": (262_144, 16_384, 2_097_152),
    "dashboards_revisions_kept": (20, 1, 200),
    "dashboards_cache_s": (5, 0, 60),
    "dashboards_chart_max_points": (2000, 100, 20_000),
    "kiosk_rotation_max": (20, 1, 100),
    "ws_subscription_max_ids": (5000, 100, 100_000),
}
# [teams-T] data-model § [teams-T] Settings keys: key -> (default, minimum, maximum)
TEAMS_SETTINGS: dict[str, tuple[int, int, int]] = {
    "teams_ldap_max_groups_per_login": (50, 1, 1000),
}
# [infra-F0] boolean settings of data-model § [infra-F0] Settings keys: key -> default
INFRA_FLAGS: dict[str, bool] = {
    "infra_user_sql_allowed": False,  # F0-04a/b: user-written SQL in templates (protection)
    "templates_auto_upgrade": False,  # IT-X6
    "infra_auth_backoff_enabled": True,  # IT-X6 (protection, ON)
    "infra_unknown_on_collection_failure": True,  # IT-X6 (protection, ON)
    # [1.11 stage D] the two merged protections (docs/design-1.11.md §5, owner H2 2026-12-27)
    "infra_block_excess_privileges": True,  # was 5 keys (MERGED_PROTECTIONS)
    "infra_encrypted_transport_only": True,  # was 2 keys (MERGED_PROTECTIONS)
}
# [1.11 stage D] protections 13 -> 8: each old key of a merged group -> (merged key, area). The
# old keys are no longer settings (not in GET, ignored by PUT); their 1.10 rows stay untouched
# for a downgrade. Reading an old key (`get`, `get_all`) answers its **effective** value for its
# area: the merged key, unless the area has a recorded exception (table protection_exceptions,
# written once by migration 0053 where the old key was OFF; an admin can only end one), which
# keeps the area's 1.10 behaviour (unprotected). Every reader of an old key is thereby correct.
MERGED_PROTECTIONS: dict[str, tuple[str, str]] = {
    "infra_vsphere_block_excess_privileges": ("infra_block_excess_privileges", "vsphere"),
    "infra_storage_block_excess_privileges": ("infra_block_excess_privileges", "storage"),
    "infra_winrm_block_excess_privileges": ("infra_block_excess_privileges", "winrm"),
    "infra_sql_block_excess_privileges": ("infra_block_excess_privileges", "sql"),
    "infra_mgmt_cmdlets_block_excess": ("infra_block_excess_privileges", "exchange_cmdlets"),
    "infra_winrm_https_only": ("infra_encrypted_transport_only", "winrm"),
    "infra_exchange_psrp_https_only": ("infra_encrypted_transport_only", "exchange_psrp"),
}


def _cpus() -> int:
    import os

    return max(1, os.cpu_count() or 1)


_DB_MODE = {"timescale": False}  # set at start-up by the runtime (`set_db_mode`)


def set_db_mode(timescale: bool) -> None:
    """[infra-F0] IT-X6: the database mode the adaptive defaults follow (runtime start-up)."""
    _DB_MODE["timescale"] = bool(timescale)


# [infra-F0] IT-X6: adaptive defaults (data-model § [infra-F0] Settings keys: "automatic (N)"):
# computed, never stored as a row; `null` in a PUT deletes the row (back to automatic)
ADAPTIVE: dict[str, Any] = {
    "infra_collect_concurrency": lambda: min(64, 8 * _cpus()),
    "infra_write_batch_max": lambda: 500 if _DB_MODE["timescale"] else 250,
    # [infra-S1] threads that run the synchronous pyVmomi calls
    "infra_collect_threads_vsphere": lambda: min(8, max(2, _cpus())),
    "infra_collect_threads_winrm": lambda: min(8, max(2, _cpus())),  # [infra-S3]
}
ADAPTIVE_KEYS = frozenset(ADAPTIVE)

# [infra-F0] IT-X6: the integer settings of data-model § [infra-F0] Settings keys: key ->
# (default, minimum, maximum); the default of an ADAPTIVE key is recomputed by `defaults()`
INFRA_LIMITS: dict[str, tuple[int, int, int]] = {
    "infra_auth_backoff_failures": (2, 1, 10),
    "infra_auth_backoff_initial_s": (3600, 60, 86_400),
    "infra_auth_backoff_max_s": (86_400, 3600, 604_800),
    "infra_auth_backoff_targets": (5, 1, 1000),
    "infra_auth_backoff_window_s": (600, 60, 86_400),
    "infra_collect_concurrency": (min(64, 8 * _cpus()), 1, 1024),
    "infra_sessions_per_target": (1, 1, 8),
    "infra_result_queue_max": (10_000, 100, 1_000_000),
    "infra_write_batch_max": (250, 10, 5000),
    "infra_response_max_bytes": (4_194_304, 65_536, 67_108_864),
    "infra_query_max_rows": (5000, 100, 1_000_000),
    "infra_set_max_instances": (500, 1, 100_000),
    "infra_view_max_rows": (5000, 100, 1_000_000),
    "infra_binding_snapshot_max_bytes": (262_144, 65_536, 4_194_304),
    "infra_version_probe_interval_s": (86_400, 3600, 604_800),
    "infra_instance_event_threshold": (5, 1, 1000),
    "infra_lag_warning_s": (30, 5, 3600),
    "infra_lag_critical_s": (120, 10, 86_400),  # and > infra_lag_warning_s
    "infra_first_collection_spread_s": (60, 0, 600),  # IT-X27
    "infra_first_collection_burst": (10, 1, 10_000),  # IT-X27
    # the unbind's bounded lock loop (architecture § IT.3.14, infra.inventory.locks.lock_unbind)
    "infra_unbind_max_rounds": (3, 1, 20),
    # worst-case total wait inside the request: backoff_ms x (2^restarts - 1) = 1000 x 31 = 31 s
    "infra_unbind_max_restarts": (3, 0, 5),
    "infra_unbind_backoff_ms": (50, 0, 1000),
}
# [infra-S1] data-model § [infra-S1] Settings keys (append-only; kept apart from the F0 registry,
# whose contract test lists exactly the F0 keys): protections (booleans) -> default ...
from netmon.infra.sets.forecast import REASONS as _FORECAST_REASONS  # noqa: E402 - pure
from netmon.infra.sets.forecast import SETTINGS as _FORECAST_SETTINGS  # noqa: E402

VSPHERE_FLAGS: dict[str, bool] = {
    "infra_maintenance_follows_host": True,  # protection, ON
    # [1.11 stage D] infra_vsphere_block_excess_privileges: MERGED_PROTECTIONS
}
# ... and limits -> (default, minimum, maximum); `infra_collect_threads_vsphere` is automatic
VSPHERE_LIMITS: dict[str, tuple[int, int, int]] = {
    "infra_collect_threads_vsphere": (min(8, max(2, _cpus())), 1, 64),
    "infra_vsphere_update_interval_s": (15, 5, 300),
    "infra_vsphere_resync_interval_s": (86_400, 3600, 604_800),
    "infra_vsphere_perf_batch": (250, 10, 5000),
    "infra_vsphere_inventory_max_objects": (100_000, 1000, 5_000_000),
    "infra_vsphere_privilege_check_interval_s": (86_400, 3600, 604_800),
    "infra_vsphere_privilege_batch": (200, 10, 2000),
    "infra_vsphere_tags_interval_s": (600, 60, 86_400),
    "infra_vsphere_poweroff_lookback_s": (600, 60, 3600),
    "infra_vsphere_host_device_cap": (200, 0, 100_000),
    "infra_vm_autopromote_cap": (200, 0, 100_000),
    "infra_inventory_removed_retention_days": (30, 1, 3650),
    "infra_object_change_debounce_s": (60, 0, 3600),
    "infra_support_end_notice_days": (90, 0, 730),  # S1 decision 6
    "infra_object_picker_max": (50, 10, 1000),  # reading S1-F1
    "infra_maintenance_follow_horizon_s": (3600, 600, 86_400),
    **_FORECAST_SETTINGS,  # S1-15 capacity forecast (shared with S2)
}
VSPHERE_REASONS: dict[str, str] = {
    **_FORECAST_REASONS,
    "infra_maintenance_follows_host": "host maintenance mode opens a maintenance window for the "
    "host and its VMs (protection, ON)",
    "infra_vsphere_block_excess_privileges": "an account with more than read rights collects "
    "nothing until an admin accepts the risk; OFF = warning only (protection, ON)",
    "infra_collect_threads_vsphere": "threads that run vSphere calls; every vCenter uses one "
    "session, so more threads help only with many vCenters; automatic: CPUs, 2 to 8",
    "infra_vsphere_update_interval_s": "how often each vCenter is asked for inventory changes; "
    "each call returns only what changed",
    "infra_vsphere_resync_interval_s": "full re-read of the inventory, a guard against a missed "
    "change",
    "infra_vsphere_perf_batch": "entities per performance query call; protects vCenter from very "
    "large calls",
    "infra_vsphere_inventory_max_objects": "objects one vCenter may report before the collection "
    "stops with 'inventory too large' (protects memory)",
    "infra_vsphere_privilege_check_interval_s": "how often the vCenter account's privileges are "
    "re-checked",
    "infra_vsphere_privilege_batch": "entities per privilege-check call",
    "infra_vsphere_tags_interval_s": "how often vSphere tags are read (promotion rules and the VM "
    "list)",
    "infra_vsphere_poweroff_lookback_s": "how far back tasks and events are searched to explain a "
    "VM power-off",
    "infra_vsphere_host_device_cap": "a mistaken binding must not create a flood of devices",
    "infra_vm_autopromote_cap": "a mistaken rule must not create thousands of devices",
    "infra_inventory_removed_retention_days": "how long an object deleted in vCenter stays "
    "visible as 'no longer exists'",
    "infra_object_change_debounce_s": "a change of an inventory object is recorded as an event "
    "only when it lasts this long",
    "infra_support_end_notice_days": "time to plan an upgrade before a version leaves vendor "
    "support; 0 = no notice",
    "infra_object_picker_max": "rows a host or cluster picker returns per keystroke; typing "
    "narrows the list, a long list would only slow the screen",
    "infra_maintenance_follow_horizon_s": "a host-maintenance window ends on its own this long "
    "after NetworkMonitor last heard from vCenter",
}
# [infra-S3] data-model § [infra-S3] Settings keys (append-only): protections -> default ...
SERVERS_FLAGS: dict[str, bool] = {
    "infra_ntlm_allowed": False,  # protection: NTLM refused while OFF
    # [1.11 stage D] infra_winrm_https_only, infra_winrm_block_excess_privileges: merged
}
# ... and limits -> (default, minimum, maximum); `infra_collect_threads_winrm` is automatic
SERVERS_LIMITS: dict[str, tuple[int, int, int]] = {
    "infra_collect_threads_winrm": (min(8, max(2, _cpus())), 1, 64),
    "infra_winrm_max_envelope_bytes": (512_000, 153_600, 8_388_608),
    "infra_winrm_max_elements": (100, 1, 10_000),
    "infra_winrm_privilege_check_interval_s": (86_400, 3600, 604_800),
    "infra_eventlog_lookback_s": (900, 60, 86_400),
    "infra_winrm_perf_timeout_s": (60, 10, 120),  # [win-preview] the perf provider's cold start
    "infra_ad_import_page_size": (500, 50, 5000),
    "infra_ad_import_max": (5000, 1, 1_000_000),  # lead: the minimum is the admin's choice
    "infra_param_list_max_items": (64, 1, 10_000),  # [infra-S3] S3-12 (IT.8.5a)
    "infra_cluster_node_retry_s": (300, 60, 86_400),  # [infra-S4] S4-05 (IT.9.1)
    # [1.11 stage E] the server and hardware collectors (docs/design-1.11.md §13.5)
    "infra_ssh_connect_timeout_s": (15, 1, 600),
    "infra_ssh_command_timeout_s": (30, 1, 3600),
    "infra_redfish_timeout_s": (15, 1, 600),
    "infra_redfish_max_members": (256, 1, 100_000),
    "infra_ipmi_timeout_s": (10, 1, 600),
    "infra_ipmi_retries": (1, 0, 10),
    "infra_ipmi_max_processes": (4, 1, 256),
}
# [1.11] the IPMI client: `auto` = ipmitool when it is on the PATH, else the built-in pyghmi
# client (netmon.infra.ipmi.runner.BACKENDS)
SERVERS_OTHER: dict[str, Any] = {
    "infra_ipmi_backend": "auto",
}
IPMI_BACKENDS = ("auto", "ipmitool", "pyghmi")
SERVERS_REASONS: dict[str, str] = {
    # [1.11 stage E]
    "infra_ssh_connect_timeout_s": "time to open the SSH connection of the Linux collector and "
    "sign in",
    "infra_ssh_command_timeout_s": "time one read command of the Linux collector may run; a slow "
    "file system (df) on a busy server needs more",
    "infra_redfish_timeout_s": "time the BMC may take for one Redfish answer; BMCs are slow "
    "web servers",
    "infra_redfish_max_members": "members of one Redfish collection that are read (systems, "
    "chassis, sensors); more are counted, never read silently",
    "infra_ipmi_timeout_s": "seconds ipmitool waits for the BMC's answer (-N); the built-in "
    "client's budget per read is this x (retries + 1) + 5 s",
    "infra_ipmi_retries": "times an unanswered request is repeated (ipmitool -R; the built-in "
    "client repeats the whole read); IPMI runs over UDP",
    "infra_ipmi_max_processes": "IPMI reads at a time for the whole installation (ipmitool "
    "processes or built-in client threads)",
    "infra_ipmi_backend": "the IPMI client: auto = ipmitool when it is installed, else the "
    "built-in pyghmi client (no install, e.g. on Windows); ipmitool / pyghmi force one",
    "infra_winrm_https_only": "WinRM only over HTTPS; OFF allows HTTP 5985 with Kerberos / NTLM "
    "message encryption, never Basic or certificate over HTTP (protection, ON)",
    "infra_ntlm_allowed": "NTLM is weaker than Kerberos; ON allows auth ntlm (protection, OFF)",
    "infra_winrm_block_excess_privileges": "a Windows account that can change the server "
    "collects nothing there until an admin accepts the risk; OFF = warning only (protection, ON)",
    "infra_collect_threads_winrm": "threads for the synchronous Kerberos / GSSAPI calls; "
    "automatic: CPUs, 2 to 8",
    "infra_winrm_max_envelope_bytes": "largest WS-Man answer asked for; must not exceed the "
    "servers' MaxEnvelopeSizekb (Windows default 500 KB)",
    "infra_winrm_max_elements": "items per WS-Man page; fewer keeps each answer under the "
    "envelope size",
    "infra_winrm_privilege_check_interval_s": "how often the Windows account's rights are "
    "re-checked per server",
    "infra_eventlog_lookback_s": "how far back an event-log query reads at its first collection "
    "or after the log was cleared",
    "infra_winrm_perf_timeout_s": "minimum timeout of a perf_counter query (a larger template "
    "value is kept): WMI perf provider cold start; at most 120 s, a template timeout's limit",
    "infra_ad_import_page_size": "LDAP page size of the AD computer import; AD's own MaxPageSize "
    "is 1000 by default",
    "infra_ad_import_max": "computer objects shown in one import preview; more asks to narrow "
    "the OU or filter, never cut silently",
    "infra_param_list_max_items": "each item of a list parameter adds queries and sensors; the "
    "cap keeps one binding's collection bounded",
    "infra_cluster_node_retry_s": "a node that failed to serve the cluster's queries is tried "
    "again after this time; meanwhile the next node in the order collects",
}
# [infra-S5] architecture § IT.10.11 (append-only): booleans -> default (a protection, and the
# owner item 22 switch) ...
SQL_FLAGS: dict[str, bool] = {
    # [1.11 stage D] infra_sql_block_excess_privileges: MERGED_PROTECTIONS
    "infra_sql_ag_device_auto": False,  # owner item 22: an AG device is only offered
}
# ... integer limits -> (default, minimum, maximum) (owner items 19 / 20 as settings) ...
SQL_LIMITS: dict[str, tuple[int, int, int]] = {
    "infra_sql_statement_timeout_s": (30, 1, 600),
    "infra_sql_lock_timeout_ms": (5000, 0, 60_000),
    "infra_sql_privilege_check_interval_s": (86_400, 3600, 604_800),
    "infra_sql_privilege_db_batch": (100, 1, 10_000),
    "infra_sql_browser_timeout_ms": (2000, 100, 30_000),
    "infra_sql_backup_full_warning_h": (168, 1, 8760),  # item 19
    "infra_sql_backup_full_down_h": (336, 1, 8760),  # item 19 (>= warning)
    "infra_sql_backup_log_warning_h": (4, 1, 8760),  # item 19
    "infra_sql_backup_log_down_h": (24, 1, 8760),  # item 19 (>= warning)
    "infra_sql_database_sensor_max": (500, 1, 100_000),  # item 20 (clamped at use)
}
# ... and the two other values (a name list, a status choice)
SQL_OTHER: dict[str, Any] = {
    "infra_sql_backup_skip_databases": ["model", "tempdb"],  # item 19 (<= 100 names)
    "infra_sql_job_failed_status": "warning",  # item 21: "warning" | "down"
    "infra_sql_privilege_skip_dbs": "",  # owner item 40: RE2 name rule, "" = none skipped
}
SQL_PRIVILEGE_SKIP_MAX = 200  # characters of the item 40 rule
SQL_SKIP_DATABASES_MAX = 100
SQL_JOB_FAILED_STATUSES = ("warning", "down")
# a `_down_h` below its `_warning_h` -> 422 at the down key (data-model § [infra-S5] Settings)
SQL_BACKUP_PAIRS = (
    ("infra_sql_backup_full_warning_h", "infra_sql_backup_full_down_h"),
    ("infra_sql_backup_log_warning_h", "infra_sql_backup_log_down_h"),
)
SQL_REASONS: dict[str, str] = {
    "infra_sql_block_excess_privileges": "a SQL login that can change the server collects "
    "nothing until an admin accepts the risk; OFF = warning only (protection, ON)",
    "infra_sql_ag_device_auto": "owner item 22: OFF = an availability-group device is only "
    "offered for an admin to confirm; ON = created automatically with one event",
    "infra_sql_statement_timeout_s": "longest a monitoring query may run on the SQL Server",
    "infra_sql_lock_timeout_ms": "a monitoring read gives up instead of waiting on the server's "
    "own locks; 0 = never wait",
    "infra_sql_privilege_check_interval_s": "how often the SQL login's rights are re-checked",
    "infra_sql_privilege_db_batch": "databases checked per call of the per-database rights check",
    "infra_sql_browser_timeout_ms": "how long to wait for the SQL Browser's answer about a named "
    "instance's port",
    "infra_sql_backup_full_warning_h": "owner item 19: a database whose last full / differential "
    "backup is older turns yellow",
    "infra_sql_backup_full_down_h": "owner item 19: a database whose last full / differential "
    "backup is older turns red",
    "infra_sql_backup_log_warning_h": "owner item 19: last log backup age (full / bulk-logged "
    "recovery only) for yellow",
    "infra_sql_backup_log_down_h": "owner item 19: last log backup age (full / bulk-logged "
    "recovery only) for red",
    "infra_sql_backup_skip_databases": "owner item 19: databases whose backups are never checked",
    "infra_sql_database_sensor_max": "owner item 20: databases per instance with their own "
    "sensor; the rest are rows covered by the rollups",
    "infra_sql_job_failed_status": "owner item 21: status of Agent jobs whose last run failed; "
    "jobs listed as critical on a binding are always down",
    "infra_sql_privilege_skip_dbs": "owner item 40: databases the SQL rights check does not "
    "enter, e.g. SharePoint's; excess rights inside them are not found",
}
# [infra-S6] architecture § IT.11.13 (append-only): protections -> default ...
EXCH_FLAGS: dict[str, bool] = {
    # [1.11 stage D] infra_mgmt_cmdlets_block_excess, infra_exchange_psrp_https_only: merged
}
# ... integer limits -> (default, minimum, maximum) (owner items 24 / 25 as settings) ...
EXCH_LIMITS: dict[str, tuple[int, int, int]] = {
    "infra_ldap_page_size": (500, 1, 1000),
    "infra_ldap_timeout_s": (30, 1, 300),
    "infra_probe_timeout_s": (10, 1, 120),
    "infra_psrp_operation_timeout_s": (60, 5, 600),
    "infra_psrp_max_objects": (5000, 1, 100_000),  # clamped to infra_query_max_rows at use
    "infra_exchange_privilege_check_interval_s": (86_400, 3600, 604_800),
    "infra_exchange_psrp_server_retry_s": (300, 60, 86_400),
    "infra_exchange_queue_warning": (100, 0, 1_000_000),  # item 24
    "infra_exchange_queue_down": (500, 0, 1_000_000),  # item 24 (>= warning)
    "infra_exchange_poison_warning": (0, 0, 1_000_000),  # item 24
    "infra_exchange_cert_warning_days": (60, 1, 3650),  # item 25
    "infra_exchange_cert_down_days": (14, 0, 3650),  # item 25 (<= warning)
    # QA8 DEFECT_CONFIRM_BIND: the first runs of a confirm's / promote's new bindings at once
    "infra_first_run_concurrency": (4, 1, 1024),
    # [infra-F0] run_soon while the collector starts: requests kept (one per binding)
    "infra_soon_queue_max": (1000, 1, 100_000),
}
# ... and the two status choices (items 26 / 27)
EXCH_OTHER: dict[str, Any] = {
    "infra_exchange_db_not_preferred_status": "warning",  # item 26
    "infra_exchange_maintenance_status": "warning",  # item 27
}
EXCH_STATUSES = ("warning", "down", "off")
# (warning key, down key, the down key's allowed side of the warning key): a queue's red
# length must not be below its yellow one; a certificate's red days must not be above its
# yellow days -> 422 at the down key (architecture § IT.11.13 cross-key rules)
EXCH_PAIRS = (
    ("infra_exchange_queue_warning", "infra_exchange_queue_down", "ge"),
    ("infra_exchange_cert_warning_days", "infra_exchange_cert_down_days", "le"),
)
EXCH_REASONS: dict[str, str] = {
    "infra_mgmt_cmdlets_block_excess": "a cmdlet account that can run more than the 7 approved "
    "Get-* cmdlets collects nothing until an admin accepts the risk; OFF = warning only",
    "infra_exchange_psrp_https_only": "owner item 28: the cmdlet connection uses HTTPS; OFF "
    "allows HTTP only with Kerberos message encryption (protection, ON)",
    "infra_ldap_page_size": "entries per LDAP page; AD's default page limit is 1000",
    "infra_ldap_timeout_s": "longest an LDAP search may take",
    "infra_probe_timeout_s": "longest a TCP / TLS / SMTP / DNS probe waits",
    "infra_psrp_operation_timeout_s": "longest one management cmdlet may run on the Exchange "
    "server",
    "infra_psrp_max_objects": "objects kept from one cmdlet's output (at most the query row limit)",
    "infra_exchange_privilege_check_interval_s": "how often the cmdlet account's commands are "
    "re-checked",
    "infra_exchange_psrp_server_retry_s": "a server that failed to serve the cmdlets is tried "
    "again after this time; meanwhile the next server serves",
    "infra_exchange_queue_warning": "owner item 24: a transport queue longer than this turns "
    "yellow",
    "infra_exchange_queue_down": "owner item 24: a transport queue longer than this turns red",
    "infra_exchange_poison_warning": "owner item 24: the poison queue turns yellow above this "
    "many messages (0 = from the first)",
    "infra_exchange_cert_warning_days": "owner item 25: a certificate expiring within this many "
    "days turns yellow",
    "infra_exchange_cert_down_days": "owner item 25: a certificate expiring within this many "
    "days turns red",
    "infra_exchange_db_not_preferred_status": "owner item 26: status when a database runs on a "
    "server other than its preferred one; off = shown only",
    "infra_exchange_maintenance_status": "owner item 27: status of an Exchange server in "
    "maintenance; off = shown only",
    "infra_first_run_concurrency": "newly bound servers getting their first version check and "
    "collection at the same time; protects the collector and the servers after a large confirm",
    "infra_soon_queue_max": "bindings whose immediate collection was asked while the "
    "collector starts, kept until it is up; more are logged and spread within one interval",
}
# [infra-S7] architecture § IT.12.12 (append-only; owner items 30-36 as settings). No protection
# switch: the read-only and no-credential rules are by construction. The boolean ...
SP_FLAGS: dict[str, bool] = {
    "infra_sharepoint_member_auto": False,  # owner item 35: a new farm server is only offered
}
# ... integer limits -> (default, minimum, maximum) ...
SP_LIMITS: dict[str, tuple[int, int, int]] = {
    "infra_sharepoint_web_app_warning_ms": (2000, 1, 600_000),  # item 30
    "infra_sharepoint_web_app_down_ms": (10_000, 1, 600_000),  # item 30 (>= warning)
    # item 30: yellow from 7, red at 10; a bound turns a value above it (">"), so 6 / 9
    "infra_sharepoint_health_score_warning": (6, 0, 10),  # item 30
    "infra_sharepoint_health_score_down": (9, 0, 10),  # item 30 (>= warning)
    "infra_sharepoint_cert_warning_days": (60, 1, 3650),  # item 32
    "infra_sharepoint_cert_down_days": (14, 0, 3650),  # item 32 (<= warning)
    "infra_each_member_requests_max": (400, 1, 10_000),
    "infra_sharepoint_app_pool_sensor_max": (100, 1, 100_000),  # clamped to the set max at use
    "infra_sharepoint_content_db_warning_gb": (200, 1, 1_000_000),  # item 34
    "infra_sharepoint_content_db_down_gb": (0, 0, 1_000_000),  # item 34 (0 = none, else >= warn)
}
# ... and the two other values (a name list, a status choice; item 36)
SP_OTHER: dict[str, Any] = {
    "infra_sharepoint_app_pools_ignore": ["SharePoint Web Services Root"],  # <= 100 names
    "infra_sharepoint_app_pool_stopped_status": "down",  # "warning" | "down"
}
SP_APP_POOLS_IGNORE_MAX = 100
SP_STOPPED_STATUSES = ("warning", "down")
# (warning key, down key, side, zero = none): the down key's allowed side of the warning key
# -> 422 at the down key (architecture § IT.12.12 cross-key rules); `zero_none`: a down value
# of 0 means "no red" and is not compared
SP_PAIRS = (
    ("infra_sharepoint_web_app_warning_ms", "infra_sharepoint_web_app_down_ms", "ge", False),
    ("infra_sharepoint_health_score_warning", "infra_sharepoint_health_score_down", "ge", False),
    ("infra_sharepoint_cert_warning_days", "infra_sharepoint_cert_down_days", "le", False),
    ("infra_sharepoint_content_db_warning_gb", "infra_sharepoint_content_db_down_gb", "ge", True),
)
SP_REASONS: dict[str, str] = {
    "infra_sharepoint_member_auto": "owner item 35: OFF = a newly seen server of the farm is "
    "offered; ON = linked automatically with one event",
    "infra_sharepoint_web_app_warning_ms": "owner item 30: a web application slower than this "
    "turns yellow",
    "infra_sharepoint_web_app_down_ms": "owner item 30: a web application slower than this turns "
    "red",
    "infra_sharepoint_health_score_warning": "owner item 30: SharePoint's own load score (0-10) "
    "above this turns yellow (above 6 = 7-10 yellow)",
    "infra_sharepoint_health_score_down": "owner item 30: SharePoint's load score above this "
    "turns red (above 9 = 10 red: the server is throttling requests)",
    "infra_sharepoint_cert_warning_days": "owner item 32: a web application's certificate "
    "expiring within this many days turns yellow",
    "infra_sharepoint_cert_down_days": "owner item 32: a web application's certificate expiring "
    "within this many days turns red",
    "infra_each_member_requests_max": "requests one farm pass may send to member servers (web "
    "applications x servers); the rest are reported as not checked",
    "infra_sharepoint_app_pool_sensor_max": "application pools per server with their own "
    "sensor; the rest are rows covered by the rollup",
    "infra_sharepoint_app_pools_ignore": "owner item 36: application pools left stopped on "
    "purpose, never alarmed",
    "infra_sharepoint_app_pool_stopped_status": "owner item 36: status of application pools "
    "that are not running",
    "infra_sharepoint_content_db_warning_gb": "owner item 34: content databases larger than "
    "this are marked yellow in the farm's table",
    "infra_sharepoint_content_db_down_gb": "owner item 34: content databases larger than this "
    "are marked red; 0 = never red",
}
# [infra-S2] data-model § [infra-S2] Settings keys (append-only): protections -> default ...
STORAGE_FLAGS: dict[str, bool] = {
    # [1.11 stage D] infra_storage_block_excess_privileges: MERGED_PROTECTIONS
}
# ... and limits -> (default, minimum, maximum)
STORAGE_LIMITS: dict[str, tuple[int, int, int]] = {
    "infra_storage_privilege_check_interval_s": (86_400, 3600, 604_800),
    "infra_rest_page_size": (1000, 50, 10_000),
    "infra_rest_server_timeout_s": (15, 1, 120),
    "infra_rest_cursor_lookback_s": (900, 60, 86_400),
    "infra_vendor_events_max_per_poll": (100, 0, 10_000),
}
# [1.10] AWS inventory (architecture § 15.2.3; docs/dev/aws-inventory-1.10.md "No hard-coded
# ceilings": every fixed bound of the contract is a setting whose default is the contract value)
AWS_LIMITS: dict[str, tuple[int, int, int]] = {
    "cloud_inventory_interval_min": (15, 5, 1440),
    "cloud_change_retention_days": (180, 7, 3650),
    "cloud_inventory_max_pages": (200, 0, 1_000_000),  # pages per Describe call; 0 = no limit
    "cloud_inventory_concurrency": (4, 1, 64),  # API calls at a time per account
    "cloud_inventory_max_row_kb": (256, 0, 65_536),  # one stored projection; 0 = no limit
    "cloud_inventory_max_page_mb": (64, 0, 4096),  # one API answer; 0 = no limit
    "cloud_deleted_keep_days": (30, 1, 3650),  # deleted resources stay resolvable (old flows)
}
# [idea-S5] keep a device template in sync (netmon.services.template_sync): no fixed ceiling,
# every bound is a setting
SYNC_LIMITS: dict[str, tuple[int, int, int]] = {
    "template_sync_interval_min": (60, 10, 10_080),
    "template_sync_max_new": (32, 0, 100_000),  # 0 = no limit
    "template_sync_event_min": (1, 1, 100_000),
    # [1.11 stage C, D3/H3] the bound of a discovery rule's opt-in `keep_days` (0 = keep forever)
    "discovery_keep_days_max": (365, 1, 3650),
    # [1.11 NET-259] a template table sensor finds its row by name when polled (0 = off)
    "template_row_follow_s": (120, 0, 86_400),
    "template_row_follow_concurrency": (2, 1, 64),
    # [1.11 H7] the depth of a template's `include:` tree (netmon.templates.includes); the maximum
    # only keeps the number sane (a tree is never deeper than the templates loaded)
    "template_include_max_depth": (3, 1, 10_000),
}
SYNC_REASONS: dict[str, str] = {
    "template_row_follow_s": "seconds at least between two reads of a template table whose "
    "sensor saw another row's label at its index (the row is then found by name); 0 = off: "
    "the stored index is read until the next apply or sync",
    "template_row_follow_concurrency": "template tables read at the same time to find moved "
    "rows by name",
    "template_sync_interval_min": "minutes between two syncs of a device template kept in sync",
    "template_sync_max_new": "sensors one sync may add to a device for one template; more are "
    "listed, not added; 0 = no limit",
    "template_sync_event_min": "changes (added, missing, back) in one sync before it writes its "
    "one event; never one event per sensor",
    "discovery_keep_days_max": "the most days a discovery rule may keep a gone object before its "
    "sync removes it (keep_days, opt-in per rule; 0 = kept forever, the default)",
    "template_include_max_depth": "levels of include: below a template (it is level 0); a "
    "template whose include tree is deeper is refused when the templates are loaded",
}
# ... and the tag keys stored besides `Name` (contract `aws_cloud.tag_keys`, default none: only
# the listed keys are ever stored, never all tags)
AWS_OTHER: dict[str, Any] = {
    "cloud_inventory_tag_keys": [],
    # [1.11 stage I] H12: machines and gateways of the cloud inventory in the device list. OFF by
    # default (a new feature; OFF = the device list exactly as in 1.10). Never creates a sensor.
    "cloud_inventory_devices_enabled": False,
}
AWS_TAG_KEYS_MAX = 50  # AWS's own limit of tags on one resource
AWS_REASONS: dict[str, str] = {
    "cloud_inventory_interval_min": "minutes between two inventory refreshes of each account and "
    "region",
    "cloud_change_retention_days": "days the record of created, changed and deleted AWS resources "
    "is kept",
    "cloud_inventory_max_pages": "pages read from one AWS list call before it is recorded as "
    "truncated; 0 = no limit",
    "cloud_inventory_concurrency": "AWS API calls made at the same time for one account",
    "cloud_inventory_max_row_kb": "largest stored detail of one AWS resource; longer lists are "
    "shortened and marked truncated; 0 = no limit",
    "cloud_inventory_max_page_mb": "largest answer accepted from one AWS API call; 0 = no limit",
    "cloud_deleted_keep_days": "days a deleted AWS resource stays known, so older flows keep its "
    "name",
    "cloud_inventory_tag_keys": "AWS tag keys stored besides Name; no other tag is ever stored",
    "cloud_inventory_devices_enabled": "machines (instances) and gateways (NAT, transit) of the "
    "cloud inventory also appear in the device list, joined to an existing device only when an "
    "address and the name both match it; nothing is monitored until a sensor is added",
}
STORAGE_REASONS: dict[str, str] = {
    "infra_storage_block_excess_privileges": "a storage account that can change the system "
    "collects nothing until an admin accepts the risk; OFF = warning only (protection, ON)",
    "infra_storage_privilege_check_interval_s": "how often the storage account's role is "
    "re-checked",
    "infra_rest_page_size": "records asked per page of a vendor REST list; smaller pages keep "
    "each answer below the response cap and the array responsive",
    "infra_rest_server_timeout_s": "time the array may spend on one page before it answers with "
    "what it has; longer asks more of the array",
    "infra_rest_cursor_lookback_s": "how far back an event query reads at its first collection "
    "(or when its cursor was lost)",
    "infra_vendor_events_max_per_poll": "vendor events written per collection; more are counted "
    "in one summary event, never dropped silently; 0 = count only",
}

# the one-line reason of every [infra-F0] setting (data-model § Settings keys; product rule (a)).
# The UI shows its own he / en help texts (IT-X7); these are for logs, docs and the harness.
INFRA_REASONS: dict[str, str] = {
    "infra_user_sql_allowed": "user-written SQL in templates; the real control is a read-only "
    "database login (protection, OFF)",
    "templates_auto_upgrade": "apply template upgrades automatically when their preview only "
    "adds things",
    "infra_auth_backoff_enabled": "stop retrying a failing login for a while so the monitored "
    "account is not locked out (protection, ON)",
    "infra_unknown_on_collection_failure": "when a collection fails, its sensors read unknown "
    "instead of down, so only the collection-status sensor alerts (protection, ON)",
    # [1.11 stage D] the merged protections (design §5)
    "infra_block_excess_privileges": "stop collecting from an account that can do more than "
    "read, until an admin accepts it (vSphere, storage, WinRM, SQL, cmdlets; protection, ON)",
    "infra_encrypted_transport_only": "connect to Windows and Exchange over HTTPS only, never "
    "plain HTTP (protection, ON)",
    "infra_auth_backoff_failures": "consecutive authentication failures before backing off",
    "infra_auth_backoff_initial_s": "first back-off after repeated authentication failures "
    "(doubles up to the maximum)",
    "infra_auth_backoff_max_s": "longest back-off after repeated authentication failures",
    "infra_auth_backoff_targets": "one credential failing on more devices than this within the "
    "window is paused everywhere",
    "infra_auth_backoff_window_s": "the window in which failing devices of one credential are "
    "counted",
    "infra_set_max_instances": "ceiling for an instance set's size; each instance can become a "
    "sensor",
    "infra_view_max_rows": "rows a view evaluates on the server (shown in pages)",
    "infra_binding_snapshot_max_bytes": "size of one binding's stored template snapshot",
    "infra_response_max_bytes": "bytes of one remote response held in memory (protects the server)",
    "infra_query_max_rows": "rows one query may return (protects memory and the write rate)",
    "infra_sessions_per_target": "concurrent sessions per device and source (protects the "
    "monitored target)",
    "infra_collect_concurrency": "collections running at the same time in total, and the size "
    "of the SQL Server driver's thread pool; automatic: 8 per CPU, at most 64",
    "infra_write_batch_max": "results per database transaction; automatic: 500 with TimescaleDB, "
    "250 on plain PostgreSQL (uncompressed rows: shorter transactions)",
    "infra_result_queue_max": "results waiting to be written; when full, collections wait "
    "instead of dropping results",
    "infra_lag_warning_s": "collection delay (p95) above which monitoring is marked degraded",
    "infra_lag_critical_s": "collection delay (p95) above which monitoring is marked overloaded",
    "infra_version_probe_interval_s": "how often each binding re-detects the product version",
    "infra_instance_event_threshold": "more instance additions than this in one sync give one "
    "summary event",
    "infra_first_collection_spread_s": "spreads first collections after a start or a burst of "
    "binds over this many seconds (at most one interval), sparing database and screens; "
    "0 = at once",
    "infra_first_collection_burst": "first collections a user's bind or resume may start at once "
    "within the spread window before further ones are spread",
    "infra_unbind_max_rounds": "device-locking rounds one unbind attempt may take while its "
    "device plan grows before it starts again",
    "infra_unbind_max_restarts": "times an unbind whose devices keep changing starts again from "
    "scratch before it answers 409 (try again)",
    "infra_unbind_backoff_ms": "wait before an unbind's first restart, doubled for each next one; "
    "total wait backoff x (2^restarts - 1), at most 31 s; 0 = at once",
}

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
    **{k: v[0] for k, v in DASHBOARD_LIMITS.items()},  # [dash-D1]
    **{k: v[0] for k, v in TEAMS_SETTINGS.items()},  # [teams-T]
    **INFRA_FLAGS,  # [infra-F0]
    **dict.fromkeys(MERGED_PROTECTIONS, True),  # [1.11 stage D] read only, never in GET
    **{k: v[0] for k, v in INFRA_LIMITS.items()},  # [infra-F0] IT-X6
    **VSPHERE_FLAGS,  # [infra-S1]
    **{k: v[0] for k, v in VSPHERE_LIMITS.items()},  # [infra-S1]
    **STORAGE_FLAGS,  # [infra-S2]
    **{k: v[0] for k, v in STORAGE_LIMITS.items()},  # [infra-S2]
    **SERVERS_FLAGS,  # [infra-S3]
    **{k: v[0] for k, v in SERVERS_LIMITS.items()},  # [infra-S3]
    **SERVERS_OTHER,  # [1.11] infra_ipmi_backend
    **SQL_FLAGS,  # [infra-S5]
    **{k: v[0] for k, v in SQL_LIMITS.items()},  # [infra-S5]
    **SQL_OTHER,  # [infra-S5]
    **EXCH_FLAGS,  # [infra-S6]
    **{k: v[0] for k, v in EXCH_LIMITS.items()},  # [infra-S6]
    **EXCH_OTHER,  # [infra-S6]
    **SP_FLAGS,  # [infra-S7]
    **{k: v[0] for k, v in SP_LIMITS.items()},  # [infra-S7]
    **SP_OTHER,  # [infra-S7]
    **{k: v[0] for k, v in AWS_LIMITS.items()},  # [1.10] AWS inventory
    **AWS_OTHER,  # [1.10] AWS inventory
    **{k: v[0] for k, v in SYNC_LIMITS.items()},  # [idea-S5] template sync
    # [next] configurable ceilings (netmon.services.ceilings, docs/dev/ceilings-inventory.md)
    **CEILING_DEFAULTS,
    # [1.10.0] part 2: VPC Flow Logs limits (netmon.aws.flowlogs.settings)
    **FLOWLOG_DEFAULTS,
    # [1.10.0] owner item 8: new-version check (netmon.services.update_check), OFF
    **UPDATE_CHECK_DEFAULTS,
    # [1.10.0] ש7 poll robustness (netmon.poller.guard: ranges, reasons)
    **POLL_DEFAULTS,
    # [1.10.0] former constants made settings (ranges / reasons in each module)
    **ASSISTANT_FLOW_DEFAULTS,  # netmon.assistant.flowlimits
    **AWS_CERT_DEFAULTS,  # netmon.aws.certs
    **AWS_HTTP_DEFAULTS,  # netmon.aws.transport
}
UPDATE_CHECK_KEYS = tuple(UPDATE_CHECK_DEFAULTS)  # [1.10.0] plain keys written by PUT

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
CEILING_KEYS = tuple(CEILING_DEFAULTS)  # [next] plain keys written by PUT /api/settings
POLL_KEYS = tuple(POLL_DEFAULTS)  # [1.10.0] ש7 plain keys written by PUT /api/settings
# [1.10.0] former constants: plain keys written by PUT /api/settings (assistant flow tools: read
# per call; certificate days and AWS timeouts: applied after PUT, `apply_limits_110`)
LIMIT_110_KEYS = (*ASSISTANT_FLOW_DEFAULTS, *AWS_CERT_DEFAULTS, *AWS_HTTP_DEFAULTS)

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
    for key, fn in ADAPTIVE.items():  # [infra-F0] IT-X6 automatic defaults
        out[key] = fn()
    return out


async def get_all(session: AsyncSession) -> dict[str, Any]:
    """[1.4.2] Values are returned decrypted (netmon.services.secretbox); never pass them to
    a log line or the assistant as they are (`settings_out` masks the secrets)."""
    out = defaults()
    for row in (await session.execute(select(Setting))).scalars():
        value = secretbox.open_setting(row.key, row.value)
        if row.key in MERGED_OBJECTS and isinstance(value, dict):
            out[row.key] = {**out[row.key], **value}
        elif row.key in ADAPTIVE_KEYS and value is None:
            continue  # [infra-F0] automatic
        elif row.key in out and row.key not in MERGED_PROTECTIONS:
            out[row.key] = value
    exceptions = await protection_exceptions(session)  # [1.11 stage D]
    for key, (merged, area) in MERGED_PROTECTIONS.items():
        out[key] = _effective(out[merged], merged, area, exceptions)
    return out


async def protection_exceptions(session: AsyncSession) -> set[tuple[str, str]]:
    """[1.11 stage D] the recorded (merged key, area) exceptions (empty before migration 0053)."""
    from sqlalchemy import text

    if not (
        await session.execute(text("SELECT to_regclass('protection_exceptions') IS NOT NULL"))
    ).scalar():
        return set()
    rows = await session.execute(text("SELECT key, area FROM protection_exceptions"))
    return {(str(r.key), str(r.area)) for r in rows}


def _effective(merged_on: bool, merged: str, area: str, exceptions: set[tuple[str, str]]) -> bool:
    return bool(merged_on) and (merged, area) not in exceptions


async def get(session: AsyncSession, key: str) -> Any:
    if key in MERGED_PROTECTIONS:  # [1.11 stage D] the old key's effective value
        merged, area = MERGED_PROTECTIONS[key]
        return _effective(
            await get(session, merged), merged, area, await protection_exceptions(session)
        )
    row = await session.get(Setting, key)
    if row is None or (key in ADAPTIVE_KEYS and row.value is None):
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


async def reset(session: AsyncSession, key: str) -> None:
    """[infra-F0] IT-X6: back to the code default (an adaptive key: automatic again)."""
    row = await session.get(Setting, key)
    if row is not None:
        await session.delete(row)
        await session.flush()


async def ensure_defaults(session: AsyncSession) -> None:
    existing = set((await session.execute(select(Setting.key))).scalars())
    for key, value in defaults().items():
        if key in MERGED_PROTECTIONS:  # [1.11 stage D] read only: never a new row
            continue
        if key not in existing and key not in ADAPTIVE_KEYS:  # [infra-F0] adaptive: no row
            await put(session, key, copy.deepcopy(value))


async def automatic_keys(session: AsyncSession) -> set[str]:
    """[infra-F0] IT-X9: the ADAPTIVE keys with no stored value (no row, or a null row)."""
    rows = await session.execute(select(Setting).where(Setting.key.in_(list(ADAPTIVE))))
    stored = {r.key for r in rows.scalars() if r.value is not None}
    return set(ADAPTIVE) - stored


def automatic_out(automatic: set[str]) -> dict[str, dict[str, Any]]:
    """`settings_automatic` (api.md § [infra-F0] Settings): every ADAPTIVE key, its automatic
    value now and whether it is in force (no admin value stored)."""
    return {k: {"value": int(fn()), "active": k in automatic} for k, fn in ADAPTIVE.items()}


def settings_out(
    values: dict[str, Any], secret_key: str | None = None, automatic: set[str] | None = None
) -> dict[str, Any]:
    """API shape. `secret_key` lets the [2b-3] `ldap` object report an unreadable stored bind
    password (`bind_password_unreadable`). `automatic` ([infra-F0] IT-X9, from
    `automatic_keys`): which automatic keys are in force (None: all of them)."""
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
        **{k: values[k] for k in DASHBOARD_LIMITS},  # [dash-D1]
        **{k: values[k] for k in TEAMS_SETTINGS},  # [teams-T]
        **{k: bool(values[k]) for k in INFRA_FLAGS},  # [infra-F0]
        **{k: values[k] for k in INFRA_LIMITS},  # [infra-F0] IT-X6
        **{k: bool(values[k]) for k in VSPHERE_FLAGS},  # [infra-S1]
        **{k: values[k] for k in VSPHERE_LIMITS},  # [infra-S1]
        **{k: bool(values[k]) for k in STORAGE_FLAGS},  # [infra-S2]
        **{k: values[k] for k in STORAGE_LIMITS},  # [infra-S2]
        **{k: bool(values[k]) for k in SERVERS_FLAGS},  # [infra-S3]
        **{k: values[k] for k in SERVERS_LIMITS},  # [infra-S3]
        **{k: values[k] for k in SERVERS_OTHER},  # [1.11] infra_ipmi_backend
        **{k: bool(values[k]) for k in SQL_FLAGS},  # [infra-S5]
        **{k: values[k] for k in SQL_LIMITS},  # [infra-S5]
        **{k: copy.deepcopy(values[k]) for k in SQL_OTHER},  # [infra-S5]
        **{k: bool(values[k]) for k in EXCH_FLAGS},  # [infra-S6]
        **{k: values[k] for k in EXCH_LIMITS},  # [infra-S6]
        **{k: values[k] for k in EXCH_OTHER},  # [infra-S6]
        **{k: bool(values[k]) for k in SP_FLAGS},  # [infra-S7]
        **{k: values[k] for k in SP_LIMITS},  # [infra-S7]
        **{k: copy.deepcopy(values[k]) for k in SP_OTHER},  # [infra-S7]
        **{k: values[k] for k in AWS_LIMITS},  # [1.10] AWS inventory
        **{k: copy.deepcopy(values[k]) for k in AWS_OTHER},  # [1.10] AWS inventory
        **{k: values[k] for k in SYNC_LIMITS},  # [idea-S5] template sync
        # [infra-F0] IT-X9 read-only automatic signal
        "settings_automatic": automatic_out(set(ADAPTIVE) if automatic is None else automatic),
        **{k: values[k] for k in CEILING_KEYS},  # [next]
        **{k: copy.deepcopy(values[k]) for k in FLOWLOG_DEFAULTS},  # [1.10.0] part 2
        **{k: values[k] for k in UPDATE_CHECK_KEYS},  # [1.10.0] owner item 8
        **{k: values[k] for k in POLL_KEYS},  # [1.10.0] ש7
        **{k: values[k] for k in LIMIT_110_KEYS},  # [1.10.0] former constants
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


def apply_limits_110(values: dict[str, Any]) -> None:
    """[1.10.0] The former constants kept in the process (certificate "expiring" days, AWS
    timeouts): at startup and after `PUT /api/settings`, so no restart is needed."""
    from netmon.aws import certs
    from netmon.aws import transport as tp

    certs.configure(values)
    tp.configure(values)
