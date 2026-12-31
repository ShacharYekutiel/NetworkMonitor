"""[ops] The kind registry: the single definition of every operation kind (api.md § [ops] Kinds).
The frontend mirrors it in `frontend/src/lib/operations.ts`.

Per kind: the `params` whitelist (the only keys an operation's public `params` may hold), the
progress unit, the counter keys, the result type, cancel / "Run again", the permission (admin or
any role), whether an interactive session is needed (API tokens get 403), the features (any of
them ON), and, as import strings, the handler of a kind started by `POST /api/operations` and the
"Run again" adapter of a kind started by its own endpoint.

Handler protocol (`POST /api/operations` kinds, `handler` = ``"module:ATTR"``)::

    class Handler:
        model: type[BaseModel]                  # validates OperationStart.params (no ceiling)
        slot: Literal["exports"] | None = None  # exports wait for an exports_concurrency slot
        async def precheck(self, ctx: StartContext, data: BaseModel) -> Plan
            # the old endpoint's 4xx checks (raise the same ApiError, loc under
            # ["body","params",...]); runs in the request, before the operation row exists
        async def run(self, ctx: StartContext, handle: Handle, plan: Plan) -> None
            # the work, in a background task (`rt.operations.run`); ctx.session is closed by
            # then (open own sessions); call handle.finish(...) (if it returns without
            # finishing, the service finishes from the counts: succeeded / partial / failed)
        async def estimate(self, ctx: StartContext, data: BaseModel) -> dict   # export kinds

"Run again" adapter of a kind started by its own endpoint (`rerun` = ``"module:fn"``)::

    async def fn(ctx: StartContext, input: Mapping[str, Any]) -> Handle
        # the same start path as the original route (same checks, audit rows and errors,
        # e.g. 409 scan_running) with the stored `operations.input`; returns the NEW handle
        # (started with strict=True, so a database failure answers 500)

A kind whose handler / adapter cannot be imported (not built yet) is refused at start
(`422`, loc ["body","kind"]) and offers no "Run again".
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from netmon.operations.service import FileSpec, ResultRef, Target

log = logging.getLogger("netmon.operations")

UNITS = ("hosts", "devices", "sensors", "items", "rules", "rows", "subtrees")
RESULT_TYPES = (
    "discovery_scan",
    "topology",
    "config_backups",
    "device",
    "group",
    "report_run",
    "syslog_filter",
    "template_walk",
    "digest",
    "incident",
    "alert_rule",
)
TARGET_TYPES = (
    "device",
    "group",
    "discovery_profile",
    "discovery_scan",
    "report",
    "report_run",
    "syslog_filter",
    "alert_rule",
    "incident",
    "message",
)
ERROR_CODES = (
    "restart",
    "shutdown",
    "feature_off",
    "timeout",
    "cap_reached",
    "target_gone",
    "conflict",
    "export_space",
    "subsystem",
    "internal",
)
ACTIVE = ("queued", "running")
TERMINAL = ("succeeded", "partial", "failed", "cancelled", "interrupted")
STATES = (*ACTIVE, *TERMINAL)


@dataclass(frozen=True)
class Kind:
    name: str
    unit: str | None
    params: tuple[str, ...] = ()
    counters: tuple[str, ...] = ()
    result_type: str | None = None
    cancel: bool = False
    rerun: bool = False
    admin: bool = True  # False: any role
    session: bool = False  # True: an interactive login (API tokens get 403)
    features: tuple[str, ...] = ()  # any of them ON
    api: bool = False  # started by POST /api/operations (run by the service)
    handler: str | None = None  # "module:ATTR" of an `api` kind
    rerun_handler: str | None = None  # "module:fn" of a kind started by its own endpoint
    export: bool = False  # an export kind (file, estimate, exports slot)
    # per-item results (api.md § Item results): the outcomes and the `detail` keys kept
    result_outcomes: tuple[str, ...] = ()
    result_detail_keys: tuple[str, ...] = ()


_K = "netmon.operations.kinds"
_BULK_COUNTERS = ("updated", "unchanged", "gone", "not_started")

KINDS: dict[str, Kind] = {
    k.name: k
    for k in (
        # ---- started by their own endpoints (architecture § 18.5; hooks by backend-2)
        Kind(
            "discovery.scan",
            "hosts",
            ("profile_name", "hosts"),
            ("found", "new"),
            "discovery_scan",
            cancel=True,
            rerun=True,
            rerun_handler=f"{_K}.existing:rerun_discovery_scan",
        ),
        Kind(
            "topology.refresh",
            "devices",
            (),
            ("ok", "failed", "links"),
            "topology",
            rerun=True,
            rerun_handler=f"{_K}.existing:rerun_topology_refresh",
        ),
        Kind(
            "config_backup.run",
            "devices",
            ("device_count",),
            ("ok", "failed", "skipped"),
            "config_backups",
            rerun=True,
            features=("config_backup",),
            rerun_handler=f"{_K}.existing:rerun_config_backup",
        ),
        Kind(
            "ports.refresh",
            None,
            (),
            (),
            "device",
            rerun=True,
            rerun_handler=f"{_K}.existing:rerun_ports_refresh",
        ),
        Kind(
            "report.run",
            None,
            ("report_name", "send", "period_start", "period_end"),
            ("deliveries_ok", "deliveries_failed"),
            "report_run",
            rerun=True,
            features=("reports",),
            rerun_handler=f"{_K}.existing:rerun_report_run",
        ),
        Kind(
            "report.preview",
            None,
            ("period_start", "period_end"),
            (),
            "report_run",
            features=("reports",),
        ),
        Kind(
            "report.resend",
            None,
            ("report_name", "targets"),
            ("deliveries_ok", "deliveries_failed"),
            "report_run",
            features=("reports",),
        ),
        Kind(
            "syslog.cleanup",
            "rows",
            ("rule_name", "action", "keep_n", "until"),
            ("deleted",),
            "syslog_filter",
            cancel=True,
            features=("syslog",),
        ),
        Kind(
            "assistant.template_walk",
            "subtrees",
            ("device_name", "subtrees"),
            ("varbinds",),
            "template_walk",
            cancel=True,
            session=True,
            features=("ai_template_drafts",),
        ),
        Kind(
            "assistant.digest",
            None,
            ("day", "send"),
            (),
            "digest",
            session=True,
            features=("ai_syslog_digest",),
        ),
        Kind(
            "assistant.incident_summary",
            None,
            (),
            (),
            "incident",
            session=True,
            features=("ai_correlation",),
        ),
        # ---- started by POST /api/operations (architecture § 18.6)
        Kind(
            "discovery.import",
            "hosts",
            ("scan_id", "group_name", "items"),
            ("created", "failed", "not_started"),
            "group",
            cancel=True,
            api=True,
            handler=f"{_K}.discovery_import:HANDLER",
            result_outcomes=("created", "failed", "not_started"),
            result_detail_keys=(
                "result_id",
                "ip",
                "template_id",
                "sensors_created",
                "sensors_skipped",
                "sensors_skipped_total",
                "snmp_mode",
                "snmp_profile_id",
                "snmp_profile_name",
                "ssh_mode",
                "ssh_profile_id",
                "ssh_profile_name",
                "device_id",
            ),
        ),
        Kind(
            "sensors.bulk_impact",
            "sensors",
            ("impact", "sensors"),
            _BULK_COUNTERS,
            None,
            cancel=True,
            rerun=True,
            api=True,
            handler=f"{_K}.sensors:BULK_IMPACT",
        ),
        Kind(
            "sensors.bulk_severity",
            "sensors",
            ("severity_down", "severity_warning", "sensors"),
            _BULK_COUNTERS,
            None,
            cancel=True,
            rerun=True,
            api=True,
            handler=f"{_K}.sensors:BULK_SEVERITY",
        ),
        Kind(
            "sensors.bulk_event_noise",
            "sensors",
            ("debounce", "flap", "debounce_polls", "debounce_min_s", "sensors"),
            (*_BULK_COUNTERS, "skipped_passive"),
            None,
            cancel=True,
            rerun=True,
            api=True,
            handler=f"{_K}.sensors:BULK_EVENT_NOISE",
        ),
        Kind(
            "sensors.bulk_delete",
            "sensors",
            ("sensors",),
            ("deleted", "gone", "not_started"),
            None,
            cancel=True,
            rerun=True,
            api=True,
            handler=f"{_K}.sensors:BULK_DELETE",
        ),
        Kind(
            "sensors.create_many",
            "sensors",
            ("type", "sensors"),
            ("created", "failed", "not_started"),
            "device",
            cancel=True,
            api=True,
            handler=f"{_K}.sensors:CREATE_MANY",
        ),
        Kind(
            "event_rules.enable_many",
            "rules",
            ("rules", "enabled"),
            ("updated", "unchanged", "gone"),
            None,
            features=("traps", "syslog"),
            api=True,
            handler=f"{_K}.event_rules:ENABLE_MANY",
        ),
        Kind(
            "tree.move",
            "items",
            ("devices", "groups", "target_group_name"),
            ("moved_devices", "moved_groups", "skipped"),
            "group",
            cancel=True,
            rerun=True,
            api=True,
            handler=f"{_K}.tree:HANDLER",
        ),
        Kind(
            "template.apply",
            None,
            ("template_id", "template_name", "interfaces", "remove"),
            ("created", "exists", "skipped", "removed", "kept_important"),
            "device",
            rerun=True,
            api=True,
            handler=f"{_K}.template_apply:HANDLER",
            # [1.11 H7] `included`: one item per template a parent includes (its child link);
            # `template_id` on an item of a parent's apply: the template of the tree that made it
            result_outcomes=(
                "created",
                "replaced",
                "removed",
                "kept_important",
                "skipped",
                "included",
            ),
            result_detail_keys=("type", "template_id", "parent_template_id", "linked", "created"),
        ),
        Kind(
            "alert_rule.existing_problems",
            None,
            ("rule_name", "action"),
            ("messages_sent", "messages_failed", "notifications"),
            "alert_rule",
            api=True,
            handler=f"{_K}.existing_problems:HANDLER",
        ),
        Kind(
            "export.audit_csv",
            "rows",
            (
                "since",
                "until",
                "actor",
                "action",
                "entity_type",
                "entity_id",
                "device_id",
                "ip",
            ),
            ("rows",),
            None,
            cancel=True,
            rerun=True,
            features=("audit",),
            api=True,
            handler=f"{_K}.export_audit:HANDLER",
            export=True,
        ),
        Kind(
            "export.config_zip",
            "devices",
            ("group_name",),
            ("devices",),
            None,
            cancel=True,
            rerun=True,
            features=("config_backup",),
            api=True,
            handler=f"{_K}.export_config:HANDLER",
            export=True,
        ),
        Kind(
            "export.ports_csv",
            "rows",
            (),
            ("rows",),
            None,
            cancel=True,
            rerun=True,
            admin=False,
            api=True,
            handler=f"{_K}.export_ports:HANDLER",
            export=True,
        ),
        Kind(  # [1.10.0 search] the records of a flow-log filter (any role)
            "export.flow_records_csv",
            "rows",
            ("filter", "since", "until", "action", "symmetric"),
            ("rows", "truncated"),
            None,
            cancel=True,
            admin=False,
            features=("cloud_traffic",),
            api=True,
            handler=f"{_K}.export_flow_records:HANDLER",
            export=True,
        ),
        Kind(  # [1.10.0 search, on-prem] the conversations of a device-scope flow filter
            "export.flow_conversations_csv",
            "rows",
            ("filter", "since", "until", "exporter_id"),
            ("rows", "truncated"),
            None,
            cancel=True,
            admin=False,
            features=("flows",),
            api=True,
            handler=f"{_K}.export_flow_conversations:HANDLER",
            export=True,
        ),
        Kind(  # [1.10.0 search, exposure] the Internet exposure rows (any role)
            "export.flow_exposure_csv",
            "rows",
            ("filter", "since", "until", "action"),
            ("rows", "truncated"),
            None,
            cancel=True,
            admin=False,
            features=("cloud_traffic",),
            api=True,
            handler=f"{_K}.export_flow_exposure:HANDLER",
            export=True,
        ),
        Kind(
            "export.assistant_table",
            "rows",
            ("source", "format"),
            ("rows", "capped"),
            None,
            cancel=True,
            rerun=True,
            session=True,
            features=("assistant",),
            api=True,
            handler=f"{_K}.export_assistant:HANDLER",
            export=True,
        ),
    )
}


def get(name: str) -> Kind | None:
    return KINDS.get(name)


_resolved: dict[str, Any] = {}
_missing_logged: set[str] = set()


def resolve(path: str | None) -> Any | None:
    """The object at ``"module:attr"``, or None when it cannot be imported (logged once)."""
    if not path:
        return None
    if path in _resolved:
        return _resolved[path]
    mod_name, _, attr = path.partition(":")
    try:
        obj = getattr(importlib.import_module(mod_name), attr)
    except (ImportError, AttributeError) as exc:
        if path not in _missing_logged:
            _missing_logged.add(path)
            log.warning("Operation handler %s is not available: %s", path, type(exc).__name__)
        return None
    _resolved[path] = obj
    return obj


def handler_of(kind: Kind) -> Any | None:
    return resolve(kind.handler) if kind.api else None


def rerun_of(kind: Kind) -> Any | None:
    """The object that runs "Run again": the `api` kind's handler, or the adapter."""
    if not kind.rerun:
        return None
    return resolve(kind.handler) if kind.api else resolve(kind.rerun_handler)


@dataclass
class StartContext:
    """Who starts an operation and from where (the start request or a rerun request)."""

    rt: Any
    session: Any  # the request's AsyncSession: valid only while the request runs (precheck)
    user: Any  # netmon.models.User (role = the request's effective role)
    auth: Any = None  # netmon.api.deps.AuthInfo | None
    audit: Any = None  # netmon.services.audit.AuditCtx of the request, kept for the operation
    request_id: str | None = None
    rerun_of: int | None = None  # the operation id "Run again" was used on


@dataclass
class Plan:
    """What a kind's precheck decided; the service starts the operation from it. The stored
    `input` is always the validated params (JSON): "Run again" and the `request_id` replay
    check use exactly that; anything else the run needs from the checks goes in `extra`."""

    params: Mapping[str, Any] = field(default_factory=dict)  # public; whitelisted again
    target: Target | None = None
    total: int | None = None
    result: ResultRef | None = None
    file: FileSpec | None = None  # export kinds: the download name and media type
    queued: bool = False
    extra: Any = None  # in memory only, handed to run() (never stored)


def allowed(kind: Kind, role: str | None, auth_kind: str | None = "session") -> bool:
    """The caller's role (and session kind) may act on the kind now."""
    if kind.admin and role != "admin":
        return False
    return not (kind.session and auth_kind == "token")
