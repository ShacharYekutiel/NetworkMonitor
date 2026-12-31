"""[infra-F0] The collector interface (architecture.md § IT.3.2, normative).

Every type here is plain data: `dataclasses.asdict(x)` → `json.dumps` → `json.loads` →
`<Type>.from_dict` gives back an equal object, so a job and its result can later cross a process
or network boundary (the scale-out slice) unchanged. No secret is ever part of a job or a result:
`CredentialHandle` names a credential, `ExecCtx.open_credential` (injected) turns it into the
secret inside the collector.

Pure module: imports nothing from the database layer or the runtime (import rule)."""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Cell = str | int | float | bool | None
Row = dict[str, Cell]
# A row cell `<field>__why`: why the value of `<field>` is what it is, in words (e.g. the alarms
# triggered on a vSphere object next to its `overallStatus`). A value-mapped channel reading
# `<field>` that sets a warning / down status names it in the sensor's message (ESXi finding 3).
WHY_SUFFIX = "__why"

QueryStatus = Literal["ok", "denied", "not_present", "unsupported_version", "timeout", "error"]
QUERY_STATUSES: tuple[str, ...] = (
    "ok",
    "denied",
    "not_present",
    "unsupported_version",
    "timeout",
    "error",
)
Outcome = Literal["ok", "partial", "failed"]
OUTCOMES: tuple[str, ...] = ("ok", "partial", "failed")

CELL_MAX_CHARS = 1024  # "cells ≤ 1 KiB text" (§ IT.3.2): a contract value, not a setting
MESSAGE_MAX_CHARS = 500  # sanitised result / error messages


@dataclass(frozen=True)
class DeviceRef:
    id: int
    name: str
    host: str
    infra_kind: str | None = None

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> DeviceRef:
        return cls(
            id=int(d["id"]),
            name=str(d["name"]),
            host=str(d["host"]),
            infra_kind=d.get("infra_kind"),
        )


@dataclass(frozen=True)
class CredentialHandle:
    """Names a credential; never carries the secret. `ref` is e.g. "profile:5" or "node:9"."""

    kind: str
    ref: str
    version: int = 0

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> CredentialHandle:
        return cls(kind=str(d["kind"]), ref=str(d["ref"]), version=int(d.get("version", 0)))


@dataclass(frozen=True)
class ResolvedQuery:
    """One query of a binding's snapshot, params already substituted into its typed fields."""

    binding_id: int
    query_id: str
    kind: str
    fields: dict[str, Any]
    variant: int | None = None
    timeout_s: float = 30.0
    cursor: dict[str, Any] | None = None

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> ResolvedQuery:
        return cls(
            binding_id=int(d["binding_id"]),
            query_id=str(d["query_id"]),
            kind=str(d["kind"]),
            fields=dict(d.get("fields") or {}),
            variant=d.get("variant"),
            timeout_s=float(d.get("timeout_s", 30.0)),
            cursor=d.get("cursor"),
        )


def query_timeout(q: ResolvedQuery, ctx: ExecCtx | None) -> float:
    """[win-preview] The timeout a query runs with: a `perf_counter` query's is at least the
    setting `infra_winrm_perf_timeout_s` — a floor: the WMI performance provider's cold start
    is the server's, not the template's; a template's (or a user copy's) larger `timeout_s`
    is kept. Every other query: its template `timeout_s`."""
    if ctx is not None and q.kind == "perf_counter":
        return max(float(q.timeout_s), float(ctx.winrm_perf_timeout_s))
    return float(q.timeout_s)


def with_ctx_timeout(q: ResolvedQuery, ctx: ExecCtx | None) -> ResolvedQuery:
    t = query_timeout(q, ctx)
    return q if t == q.timeout_s else dataclasses.replace(q, timeout_s=t)


@dataclass(frozen=True)
class CollectJob:
    job_id: str
    source: str
    device: DeviceRef
    binding_ids: list[int]
    queries: list[ResolvedQuery]
    credential: CredentialHandle | None
    deadline_s: float
    previous_facts: dict[str, Any] | None = None

    @staticmethod
    def new_id() -> str:
        return uuid.uuid4().hex

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> CollectJob:
        cred = d.get("credential")
        return cls(
            job_id=str(d["job_id"]),
            source=str(d["source"]),
            device=DeviceRef.from_dict(d["device"]),
            binding_ids=[int(b) for b in d.get("binding_ids") or []],
            queries=[ResolvedQuery.from_dict(q) for q in d.get("queries") or []],
            credential=CredentialHandle.from_dict(cred) if cred is not None else None,
            deadline_s=float(d["deadline_s"]),
            previous_facts=d.get("previous_facts"),
        )


@dataclass(frozen=True)
class QueryResult:
    query_id: str
    binding_id: int
    status: QueryStatus
    rows: list[Row] = field(default_factory=list)
    truncated: bool = False
    message: str | None = None
    cursor: dict[str, Any] | None = None
    duration_ms: int = 0
    # [infra-S3] rows the kind read but did not return (e.g. older event-log entries beyond the
    # query's max_rows): counted into the vendor-events summary, never silent
    skipped: int = 0

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> QueryResult:
        status = str(d["status"])
        if status not in QUERY_STATUSES:
            raise ValueError(f"unknown query status: {status}")
        return cls(
            query_id=str(d["query_id"]),
            binding_id=int(d["binding_id"]),
            status=status,  # type: ignore[arg-type]
            rows=[dict(r) for r in d.get("rows") or []],
            truncated=bool(d.get("truncated", False)),
            message=d.get("message"),
            cursor=d.get("cursor"),
            duration_ms=int(d.get("duration_ms", 0)),
            skipped=int(d.get("skipped", 0) or 0),
        )


@dataclass(frozen=True)
class CollectError:
    step: str  # "connect", "auth", "probe", "query", …
    cls: str  # error class: "auth_failed", "unreachable", "timeout", "tls", "error", …
    message: str  # sanitised

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> CollectError:
        return cls(step=str(d["step"]), cls=str(d["cls"]), message=str(d["message"]))


class CollectFailure(Exception):  # noqa: N818 - a contract name, not an error of the code
    """[infra-S1] Raised by a session's `open()` (or an executor) to fail the whole job with a
    stated step and class instead of the generic `connect` / `refused`: e.g. the vSphere
    collector's `NotInstalled` (`connect` / `not_installed`). The message is already sanitised
    (no secret, no address beyond what the user configured)."""

    step: str = "connect"
    error_class: str = "internal"

    def __init__(self, message: str, *, step: str | None = None, cls: str | None = None) -> None:
        super().__init__(message)
        if step is not None:
            self.step = step
        if cls is not None:
            self.error_class = cls

    def collect_error(self) -> CollectError:
        return CollectError(self.step, self.error_class, clip_message(str(self)) or "")


# ------------------------------------------------------------------ [infra-S1] inventory delta
POWEROFF_SOURCES: tuple[str, ...] = ("user", "guest", "unknown")


@dataclass(frozen=True)
class InventoryObject:
    """One managed object of a vSphere inventory as the collector sees it (data-model
    § `infra_objects`): `attributes` are the flattened attributes of its type
    (`netmon.infra.vsphere.attrs.ATTRIBUTES`)."""

    ref: str
    type: str  # "vm" | "host" | "cluster" | "datastore" | "datacenter" | "folder" | "resource_pool"
    name: str
    parent_ref: str | None = None
    uuid: str | None = None
    attributes: dict[str, Cell] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> InventoryObject:
        return cls(
            ref=str(d["ref"]),
            type=str(d["type"]),
            name=str(d["name"]),
            parent_ref=d.get("parent_ref"),
            uuid=d.get("uuid"),
            attributes=dict(d.get("attributes") or {}),
        )


@dataclass(frozen=True)
class InventoryChange:
    """The attributes of one object that changed since the previous delta (only those);
    `name` / `parent_ref` are set only when they changed (None = unchanged)."""

    ref: str
    attrs: dict[str, Cell] = field(default_factory=dict)
    name: str | None = None
    parent_ref: str | None = None

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> InventoryChange:
        return cls(
            ref=str(d["ref"]),
            attrs=dict(d.get("attrs") or {}),
            name=d.get("name"),
            parent_ref=d.get("parent_ref"),
        )


@dataclass(frozen=True)
class PowerOff:
    """How an `on → off` change of a VM was classified by the collector (data-model
    § Unexpected power-off): `user` (a task / event with a user name), `guest` (a clean guest
    shutdown), `unknown`. Maintenance is decided on the database side."""

    source: str
    user: str | None = None

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> PowerOff:
        source = str(d["source"])
        if source not in POWEROFF_SOURCES:
            raise ValueError(f"unknown power-off source: {source}")
        return cls(source=source, user=d.get("user"))


@dataclass(frozen=True)
class InventoryDelta:
    """[infra-S1] architecture § IT.6.4: what changed in a vCenter's inventory since the
    previous collection. `full: true` (after a (re)connect, `InvalidCollectorVersion`, a filter
    rebuild or the daily re-sync) = `added` holds every object and the writer reconciles it
    against the stored rows (flood guard); otherwise `added` / `changed` / `removed` are
    increments. `counts` = objects per type in the mirror after the delta."""

    full: bool
    added: list[InventoryObject] = field(default_factory=list)
    changed: list[InventoryChange] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    poweroff: dict[str, PowerOff] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    tags_available: bool | None = None  # None: tags not read in this collection
    # the session saw an error while reading (a property fault in an update round, a re-login
    # in the middle of the read): a full delta may then miss objects that still exist, so the
    # writer's flood guard treats "fewer than half of a type" as a collection failure
    partial: bool = False
    partial_reason: str | None = None  # sanitised, <= 300 characters

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> InventoryDelta:
        return cls(
            full=bool(d["full"]),
            added=[InventoryObject.from_dict(o) for o in d.get("added") or []],
            changed=[InventoryChange.from_dict(c) for c in d.get("changed") or []],
            removed=[str(r) for r in d.get("removed") or []],
            poweroff={str(k): PowerOff.from_dict(v) for k, v in (d.get("poweroff") or {}).items()},
            counts={str(k): int(v) for k, v in (d.get("counts") or {}).items()},
            tags_available=d.get("tags_available"),
            partial=bool(d.get("partial", False)),
            partial_reason=d.get("partial_reason"),
        )


@dataclass(frozen=True)
class CollectResult:
    job_id: str
    source: str
    device_id: int
    started_at: str  # ISO UTC
    finished_at: str  # ISO UTC
    outcome: Outcome
    error: CollectError | None = None
    auth_failed: bool = False
    results: list[QueryResult] = field(default_factory=list)
    facts: dict[str, Any] | None = None
    # [infra-S1] the vSphere inventory delta of this collection (None for every other source)
    inventory: InventoryDelta | None = None

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> CollectResult:
        outcome = str(d["outcome"])
        if outcome not in OUTCOMES:
            raise ValueError(f"unknown outcome: {outcome}")
        err = d.get("error")
        return cls(
            job_id=str(d["job_id"]),
            source=str(d["source"]),
            device_id=int(d["device_id"]),
            started_at=str(d["started_at"]),
            finished_at=str(d["finished_at"]),
            outcome=outcome,  # type: ignore[arg-type]
            error=CollectError.from_dict(err) if err is not None else None,
            auth_failed=bool(d.get("auth_failed", False)),
            results=[QueryResult.from_dict(r) for r in d.get("results") or []],
            facts=d.get("facts"),
            inventory=InventoryDelta.from_dict(inv) if (inv := d.get("inventory")) else None,
        )


def to_dict(obj: Any) -> dict[str, Any]:
    """`dataclasses.asdict` (kept as one name so callers do not depend on the representation)."""
    return dataclasses.asdict(obj)


# ------------------------------------------------------------------ execution contracts
@dataclass(frozen=True)
class ExecCtx:
    """What an executor may use besides its session and query. Limits are the installation's
    settings, passed in by the runtime (collector code never reads the database)."""

    response_max_bytes: int = 4_194_304  # setting infra_response_max_bytes
    query_max_rows: int = 5000  # setting infra_query_max_rows
    cell_max_chars: int = CELL_MAX_CHARS
    load_harness: bool = False  # NETMON_LOAD_HARNESS=1 (kind `synthetic`)
    # [infra-S1] vSphere limits (data-model § [infra-S1] Settings keys)
    vsphere_update_interval_s: float = 15.0
    vsphere_resync_interval_s: float = 86_400.0
    vsphere_inventory_max_objects: int = 100_000
    vsphere_perf_batch: int = 250
    vsphere_poweroff_lookback_s: float = 600.0
    vsphere_tags_interval_s: float = 600.0
    # [infra-S2] vendor REST limits (data-model § [infra-S2] Settings keys)
    rest_page_size: int = 1000  # infra_rest_page_size
    rest_server_timeout_s: float = 15.0  # infra_rest_server_timeout_s
    rest_cursor_lookback_s: float = 900.0  # infra_rest_cursor_lookback_s
    # [infra-S3] WS-Man limits (data-model § [infra-S3] Settings keys)
    winrm_max_envelope_bytes: int = 512_000  # infra_winrm_max_envelope_bytes
    winrm_max_elements: int = 100  # infra_winrm_max_elements
    eventlog_lookback_s: float = 900.0  # infra_eventlog_lookback_s
    # [win-preview] the minimum timeout of a perf_counter query (`with_ctx_timeout`)
    winrm_perf_timeout_s: float = 60.0  # infra_winrm_perf_timeout_s
    winrm_https_only: bool = True  # infra_winrm_https_only (protection)
    winrm_ntlm_allowed: bool = False  # infra_ntlm_allowed (protection)
    # [infra-S5] SQL Server limits (data-model § [infra-S5] Settings keys)
    sql_statement_timeout_s: float = 30.0  # infra_sql_statement_timeout_s
    sql_lock_timeout_ms: int = 5000  # infra_sql_lock_timeout_ms
    sql_browser_timeout_ms: int = 2000  # infra_sql_browser_timeout_ms
    sql_privilege_db_batch: int = 100  # infra_sql_privilege_db_batch
    sql_privilege_skip_dbs: str = ""  # infra_sql_privilege_skip_dbs (owner item 40)
    # [infra-S6] LDAP / probe limits (data-model § [infra-S6] Settings keys)
    ldap_page_size: int = 500  # infra_ldap_page_size
    ldap_timeout_s: float = 30.0  # infra_ldap_timeout_s
    probe_timeout_s: float = 10.0  # infra_probe_timeout_s
    psrp_operation_timeout_s: float = 60.0  # infra_psrp_operation_timeout_s
    psrp_max_objects: int = 5000  # infra_psrp_max_objects (clamped to query_max_rows)
    exchange_psrp_https_only: bool = True  # infra_exchange_psrp_https_only (protection)
    # [1.11 stage E] the server and hardware collectors (data-model § [1.11 stage E])
    ssh_connect_timeout_s: float = 15.0  # infra_ssh_connect_timeout_s
    ssh_command_timeout_s: float = 30.0  # infra_ssh_command_timeout_s
    redfish_timeout_s: float = 15.0  # infra_redfish_timeout_s
    redfish_max_members: int = 256  # infra_redfish_max_members
    ipmi_timeout_s: int = 10  # infra_ipmi_timeout_s
    ipmi_retries: int = 1  # infra_ipmi_retries
    ipmi_max_processes: int = 4  # infra_ipmi_max_processes
    ipmi_backend: str = "auto"  # infra_ipmi_backend: auto | ipmitool | pyghmi


class SourceSession(Protocol):
    """One open session to one device for one source (`infra_sessions_per_target` of them at
    most). Sync libraries run in a bounded thread pool per source (F0-03)."""

    async def open(self, device: DeviceRef, secret: Mapping[str, Any] | None) -> None: ...

    async def close(self) -> None: ...


class KindExecutor(Protocol):
    async def __call__(
        self, session: SourceSession, q: ResolvedQuery, ctx: ExecCtx
    ) -> QueryResult: ...


# credentials.open(handle) → the secret, injected by the runtime (F0-08); a remote collector
# later receives per-job secrets over an authenticated channel.
OpenCredential = Callable[[CredentialHandle], Awaitable[Mapping[str, Any] | None]]


def clip_cell(value: Any, max_chars: int = CELL_MAX_CHARS) -> Cell:
    """A row cell: scalars kept (text cut at `max_chars`), anything else as its text."""
    if value is None or isinstance(value, bool | int | float):
        return value
    text = value if isinstance(value, str) else str(value)
    return text[:max_chars]


def clip_message(text: str | None) -> str | None:
    if text is None:
        return None
    return " ".join(str(text).split())[:MESSAGE_MAX_CHARS]
