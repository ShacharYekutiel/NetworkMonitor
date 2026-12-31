"""[1.10.0] part 2: the `cloud_traffic_*` settings keys (data-model § "Flow-log settings keys").

Every limit is a setting with a reason; the collector reads them at each poll (no restart).
`LIMITS`: key -> (default, minimum, maximum, reason)."""

from __future__ import annotations

import copy
import ipaddress
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, field_validator, model_validator

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

FEATURE_KEY = "feature_cloud_traffic_enabled"

LIMITS: dict[str, tuple[int, int, int, str]] = {
    "cloud_traffic_poll_s": (
        300,
        60,
        3600,
        "AWS delivers S3 objects every 1-10 min; polling faster costs LIST requests and (CWL) "
        "re-reads",
    ),
    "cloud_traffic_max_sources": (100, 1, 10_000, "bounds the poll tasks of one server"),
    "cloud_traffic_max_records_s": (
        20_000,
        1_000,
        1_000_000,
        "CPU share of parsing; separate from the UDP collector's budget so flow logs never "
        "starve NetFlow",
    ),
    "cloud_traffic_max_concurrent_reads": (4, 1, 64, "memory and bandwidth of objects in flight"),
    "cloud_traffic_max_object_mb": (
        256,
        1,
        10_240,
        "AWS writes objects of at most 75 MB; a larger one is not a flow-log file",
    ),
    "cloud_traffic_max_decompressed_mb": (4096, 64, 102_400, "decompression-bomb guard per object"),
    "cloud_traffic_batch_records": (
        500_000,
        10_000,
        10_000_000,
        "memory of one in-flight batch and the size of one transaction",
    ),
    "cloud_traffic_batch_objects": (16, 1, 1000, "same, for many small objects"),
    "cloud_traffic_max_list_pages": (50, 1, 100_000, "LIST requests per source and poll"),
    "cloud_traffic_full_list_pages": (
        5,
        1,
        1000,
        "above this a partition is listed per flow-log id",
    ),
    "cloud_traffic_max_partitions": (
        500,
        1,
        100_000,
        "prefixes listed per source and poll (accounts x regions x days / hours)",
    ),
    "cloud_traffic_discovery_min": (
        60,
        5,
        1440,
        "how often accounts / regions under AWSLogs/ are re-discovered and partitions fully "
        "re-listed",
    ),
    "cloud_traffic_max_page_mb": (16, 1, 256, "size of one AWS response page held in memory"),
    "cloud_traffic_cwl_max_pages": (
        200,
        1,
        100_000,
        "FilterLogEvents pages per slice before the slice is split",
    ),
    "cloud_traffic_cwl_tail_max": (
        1_000_000,
        10_000,
        100_000_000,
        "rows of the CWL dedup tail per source",
    ),
    "cloud_traffic_max_keys_per_batch": (
        300_000,
        10_000,
        10_000_000,
        'aggregation keys per batch (memory); past it phase-3 "other" rows',
    ),
    "cloud_traffic_max_vpcs": (500, 1, 100_000, "cloud exporter pairs"),
    "cloud_traffic_max_enis_per_vpc": (
        5000,
        10,
        1_000_000,
        "interface rows per VPC (per-minute interface rows grow with it)",
    ),
    "cloud_traffic_max_addresses_per_eni": (
        16,
        1,
        1000,
        "learned / looked-up addresses kept per ENI",
    ),
    "cloud_traffic_retry_failed": (3, 0, 100, "read attempts of a failed object"),
    "cloud_traffic_lookup_timeout_ms": (
        300,
        50,
        10_000,
        "a name lookup never delays a view or ingest by more",
    ),
    "cloud_traffic_group_prefix_v4": (
        16,
        8,
        32,
        "flow-only CIDR grouping of unnamed private IPv4 addresses",
    ),
    "cloud_traffic_group_prefix_v6": (48, 16, 128, "the same for IPv6 unique-local addresses"),
    # [1.10.0 search] the record store (data-model "[search] Settings keys")
    "cloud_traffic_raw_retention_hours": (
        72,
        1,
        87_600,
        "records are kept this long for search; space grows linearly (about 0.34 GB per 1M "
        "records/day per day kept, plain PostgreSQL); the summaries keep their own retention. "
        "Raising it keeps only what is not deleted yet",
    ),
    "cloud_traffic_raw_max_records_day": (
        0,
        0,
        10_000_000_000,
        "per source and UTC day; 0 = unlimited. A busy VPC writes 10-100M records a day; the "
        "budget caps the space one source can take; over it the records are counted, not stored "
        "(summaries complete)",
    ),
    "cloud_traffic_raw_compress_after_hours": (
        6,
        1,
        87_600,
        "TimescaleDB only: chunks older than this are compressed (8-15x smaller; searches on "
        "them decompress); newer chunks stay fast to write (late records still arrive within "
        "the lookback)",
    ),
    "cloud_traffic_raw_chunk_minutes": (
        60,
        15,
        1440,
        "TimescaleDB chunk length: the unit of retention and compression; applies to new chunks",
    ),
    "cloud_traffic_raw_partitions_ahead_days": (
        2,
        1,
        365,
        "plain PostgreSQL: day partitions created ahead so the ingest path never waits for DDL",
    ),
    "cloud_traffic_test_estimate_pages": (
        5,
        1,
        10_000,
        "CloudWatch Logs pages the Test reads for the volume estimate (FilterLogEvents requests)",
    ),
    # [1.10.0 search] search, filter language, suggestions, CSV export (milestone B)
    "cloud_traffic_search_timeout_ms": (
        15_000,
        100,
        3_600_000,
        "longest one records query may run (a broad filter over a long range on a busy store); "
        "past it the query is cancelled and the page says how to narrow it",
    ),
    "cloud_traffic_search_concurrency": (
        4,
        1,
        256,
        "records queries running at once on this server (database CPU / IO share for the rest "
        "of NetworkMonitor)",
    ),
    "cloud_traffic_search_page_max": (
        1000,
        10,
        1_000_000,
        "rows of one records page (browser memory and response size)",
    ),
    "cloud_traffic_filter_max_chars": (
        2000,
        100,
        1_000_000,
        "length of one filter expression (it travels in URLs; parser time)",
    ),
    "cloud_traffic_filter_max_terms": (
        64,
        1,
        100_000,
        "comparisons in one expression (SQL size and planning time)",
    ),
    "cloud_traffic_filter_max_depth": (
        16,
        1,
        1000,
        "nesting of parentheses / NOT (parser recursion)",
    ),
    "cloud_traffic_filter_max_in_values": (256, 1, 1_000_000, "values in one IN (...)"),
    "cloud_traffic_filter_max_expansion": (
        5000,
        10,
        10_000_000,
        "ENIs / ids one name or subnet may expand to (SQL size)",
    ),
    "cloud_traffic_suggest_window_min": (
        60,
        1,
        10_080,
        "addresses / ports suggested from the records of this recent window (a scan of that "
        "window per keystroke)",
    ),
    "cloud_traffic_suggest_timeout_ms": (
        2000,
        100,
        60_000,
        "autocomplete must stay interactive",
    ),
    "cloud_traffic_export_direct_max_rows": (
        100_000,
        1000,
        100_000_000,
        "rows of a direct CSV download (built while the browser waits); more: the background "
        "export",
    ),
    "cloud_traffic_export_max_rows": (
        10_000_000,
        1000,
        10_000_000_000,
        "rows of one background CSV (disk; the [ops] space limits also apply)",
    ),
    # [1.10.0 search] requests vs replies (milestone C)
    "cloud_traffic_rr_red_ratio_pct": (
        80,
        1,
        100,
        "a bucket is red when answered request packets are below this share; healthy request / "
        "reply traffic is about 100 %, timing noise between the two directions' windows a few %",
    ),
    "cloud_traffic_rr_min_requests": (
        10,
        1,
        1_000_000,
        "request packets a bucket needs before it can be red (a lone packet is not a failure)",
    ),
    "cloud_traffic_rr_max_points": (
        1500,
        60,
        100_000,
        "buckets of one requests-vs-replies chart (the bucket grows with the range)",
    ),
    # [1.10.0 search, exposure] Internet exposure (architecture § 15.2.36)
    "cloud_traffic_exposure_top_sources": (
        5,
        1,
        50,
        'public source addresses listed per exposure row (the rest are counted as "and K '
        'more", never dropped silently); each is a row of the answer and the CSV',
    ),
    # [1.11 exposure rollup] blocked scans: one row per ENI and protocol (with the toggle below)
    "cloud_traffic_exposure_rollup_min_ports": (
        10,
        2,
        65_535,
        "rejected-only ports of one ENI and protocol before they are merged into one row: a "
        "client that hits a few closed ports stays visible port by port, a port scan touches "
        "many ports and would otherwise fill the row cap (cloud_traffic_search_page_max)",
    ),
    # [1.10.0] former constants of the filter language and the name lookup (no hidden ceilings)
    "cloud_traffic_filter_errors_max": (
        20,
        1,
        1000,
        "errors one invalid filter reports at once (the answer gives the total when it lists "
        "fewer); one fix at a time is the usual way, a long list only fills the screen",
    ),
    "cloud_traffic_filter_candidates_max": (
        10,
        1,
        1000,
        "candidates listed for an ambiguous name in a filter (the answer gives the total when "
        "it lists fewer); the id or a narrower name picks one",
    ),
    "cloud_traffic_lookup_max": (
        100,
        1,
        10_000,
        "the highest `limit` of one suggestion list of the filter box (GET /api/flows/*/suggest: "
        "names and values); each answer is one inventory / records query",
    ),
}
RAW_KEYS = tuple(k for k in LIMITS if k.startswith("cloud_traffic_raw_"))
MAX_CIDR_BLOCKS = 1000
# [1.10.0 search, exposure] the ports whose public exposure is listed first (remote shells and
# desktops, file sharing, databases, caches, search engines, container APIs: services that
# should not answer the Internet)
EXPOSURE_SENSITIVE_PORTS = [
    22, 23, 135, 139, 445, 1433, 1521, 2375, 3306, 3389, 5432, 5900, 5985, 5986, 6379, 9200,
    11211, 27017,
]  # fmt: skip
MAX_SENSITIVE_PORTS = 1024
# the reasons of the keys outside LIMITS (data-model "[exposure] Settings keys")
EXTRA_REASONS = {
    "flows_exposure_enabled": (
        "the Internet exposure view of Flows > AWS (which ENIs public addresses reach, on which "
        "port); OFF by default: new features are opt-in, and with it OFF every screen and API "
        "stays as before"
    ),
    "cloud_traffic_exposure_sensitive_ports": (
        "rows on these ports (TCP / UDP / SCTP) are marked sensitive and listed first: remote "
        "administration, file sharing and databases should not be reachable from the Internet"
    ),
    "cloud_traffic_exposure_reject_rollup": (
        "the exposure view merges the rejected-only ports of one ENI and protocol into one row "
        "(port range and port count) once there are cloud_traffic_exposure_rollup_min_ports of "
        "them, so a blocked port scan does not fill the row cap; accepted traffic and sensitive "
        "ports stay per port. OFF by default: with it OFF the view, its API and its CSV stay as "
        "before"
    ),
}

DEFAULTS: dict[str, Any] = {
    "cloud_traffic_require_test": True,
    **{k: v[0] for k, v in LIMITS.items()},
    "cloud_traffic_cidr_blocks": [],
    # [1.10.0 search, exposure] the view's toggle (OFF by default) and its sensitive ports
    "flows_exposure_enabled": False,
    "cloud_traffic_exposure_sensitive_ports": list(EXPOSURE_SENSITIVE_PORTS),
    # [1.11 exposure rollup] blocked scans merged per ENI and protocol, OFF by default
    "cloud_traffic_exposure_reject_rollup": False,
}
KEYS = tuple(DEFAULTS)


def reason(key: str) -> str:
    return LIMITS[key][3] if key in LIMITS else EXTRA_REASONS.get(key, "")


class CidrBlock(BaseModel):
    model_config = {"extra": "forbid"}

    name: str = Field(min_length=1, max_length=64)
    cidr: str

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("must not be empty")
        return v

    @field_validator("cidr")
    @classmethod
    def _cidr(cls, v: str) -> str:
        try:
            return str(ipaddress.ip_network(v.strip(), strict=False))
        except ValueError:
            raise ValueError("must be a CIDR block (e.g. 10.0.0.0/16)") from None


def _bounded(key: str) -> Any:
    _, lo, hi, _ = LIMITS[key]
    return Field(default=None, ge=lo, le=hi)


class FlowLogSettingsMixin(BaseModel):
    """Fields of `PUT /api/settings` (all optional; null / omitted keeps the stored value)."""

    feature_cloud_traffic_enabled: bool | None = None
    cloud_traffic_require_test: bool | None = None
    cloud_traffic_poll_s: int | None = _bounded("cloud_traffic_poll_s")
    cloud_traffic_max_sources: int | None = _bounded("cloud_traffic_max_sources")
    cloud_traffic_max_records_s: int | None = _bounded("cloud_traffic_max_records_s")
    cloud_traffic_max_concurrent_reads: int | None = _bounded("cloud_traffic_max_concurrent_reads")
    cloud_traffic_max_object_mb: int | None = _bounded("cloud_traffic_max_object_mb")
    cloud_traffic_max_decompressed_mb: int | None = _bounded("cloud_traffic_max_decompressed_mb")
    cloud_traffic_batch_records: int | None = _bounded("cloud_traffic_batch_records")
    cloud_traffic_batch_objects: int | None = _bounded("cloud_traffic_batch_objects")
    cloud_traffic_max_list_pages: int | None = _bounded("cloud_traffic_max_list_pages")
    cloud_traffic_full_list_pages: int | None = _bounded("cloud_traffic_full_list_pages")
    cloud_traffic_max_partitions: int | None = _bounded("cloud_traffic_max_partitions")
    cloud_traffic_discovery_min: int | None = _bounded("cloud_traffic_discovery_min")
    cloud_traffic_max_page_mb: int | None = _bounded("cloud_traffic_max_page_mb")
    cloud_traffic_cwl_max_pages: int | None = _bounded("cloud_traffic_cwl_max_pages")
    cloud_traffic_cwl_tail_max: int | None = _bounded("cloud_traffic_cwl_tail_max")
    cloud_traffic_max_keys_per_batch: int | None = _bounded("cloud_traffic_max_keys_per_batch")
    cloud_traffic_max_vpcs: int | None = _bounded("cloud_traffic_max_vpcs")
    cloud_traffic_max_enis_per_vpc: int | None = _bounded("cloud_traffic_max_enis_per_vpc")
    cloud_traffic_max_addresses_per_eni: int | None = _bounded(
        "cloud_traffic_max_addresses_per_eni"
    )
    cloud_traffic_retry_failed: int | None = _bounded("cloud_traffic_retry_failed")
    cloud_traffic_lookup_timeout_ms: int | None = _bounded("cloud_traffic_lookup_timeout_ms")
    cloud_traffic_group_prefix_v4: int | None = _bounded("cloud_traffic_group_prefix_v4")
    cloud_traffic_group_prefix_v6: int | None = _bounded("cloud_traffic_group_prefix_v6")
    cloud_traffic_raw_retention_hours: int | None = _bounded("cloud_traffic_raw_retention_hours")
    cloud_traffic_raw_max_records_day: int | None = _bounded("cloud_traffic_raw_max_records_day")
    cloud_traffic_raw_compress_after_hours: int | None = _bounded(
        "cloud_traffic_raw_compress_after_hours"
    )
    cloud_traffic_raw_chunk_minutes: int | None = _bounded("cloud_traffic_raw_chunk_minutes")
    cloud_traffic_raw_partitions_ahead_days: int | None = _bounded(
        "cloud_traffic_raw_partitions_ahead_days"
    )
    cloud_traffic_test_estimate_pages: int | None = _bounded("cloud_traffic_test_estimate_pages")
    cloud_traffic_search_timeout_ms: int | None = _bounded("cloud_traffic_search_timeout_ms")
    cloud_traffic_search_concurrency: int | None = _bounded("cloud_traffic_search_concurrency")
    cloud_traffic_search_page_max: int | None = _bounded("cloud_traffic_search_page_max")
    cloud_traffic_filter_max_chars: int | None = _bounded("cloud_traffic_filter_max_chars")
    cloud_traffic_filter_max_terms: int | None = _bounded("cloud_traffic_filter_max_terms")
    cloud_traffic_filter_max_depth: int | None = _bounded("cloud_traffic_filter_max_depth")
    cloud_traffic_filter_max_in_values: int | None = _bounded("cloud_traffic_filter_max_in_values")
    cloud_traffic_filter_max_expansion: int | None = _bounded("cloud_traffic_filter_max_expansion")
    cloud_traffic_suggest_window_min: int | None = _bounded("cloud_traffic_suggest_window_min")
    cloud_traffic_suggest_timeout_ms: int | None = _bounded("cloud_traffic_suggest_timeout_ms")
    cloud_traffic_export_direct_max_rows: int | None = _bounded(
        "cloud_traffic_export_direct_max_rows"
    )
    cloud_traffic_export_max_rows: int | None = _bounded("cloud_traffic_export_max_rows")
    cloud_traffic_rr_red_ratio_pct: int | None = _bounded("cloud_traffic_rr_red_ratio_pct")
    cloud_traffic_rr_min_requests: int | None = _bounded("cloud_traffic_rr_min_requests")
    cloud_traffic_rr_max_points: int | None = _bounded("cloud_traffic_rr_max_points")
    cloud_traffic_cidr_blocks: list[CidrBlock] | None = Field(
        default=None, max_length=MAX_CIDR_BLOCKS
    )
    # [1.10.0 search, exposure]
    flows_exposure_enabled: bool | None = None
    cloud_traffic_exposure_sensitive_ports: list[int] | None = Field(
        default=None, max_length=MAX_SENSITIVE_PORTS
    )
    cloud_traffic_exposure_top_sources: int | None = _bounded("cloud_traffic_exposure_top_sources")
    # [1.11 exposure rollup]
    cloud_traffic_exposure_reject_rollup: bool | None = None
    cloud_traffic_exposure_rollup_min_ports: int | None = _bounded(
        "cloud_traffic_exposure_rollup_min_ports"
    )
    # [1.10.0] former constants
    cloud_traffic_filter_errors_max: int | None = _bounded("cloud_traffic_filter_errors_max")
    cloud_traffic_filter_candidates_max: int | None = _bounded(
        "cloud_traffic_filter_candidates_max"
    )
    cloud_traffic_lookup_max: int | None = _bounded("cloud_traffic_lookup_max")

    @field_validator("cloud_traffic_exposure_sensitive_ports")
    @classmethod
    def _ports(cls, v: list[int] | None) -> list[int] | None:
        if v is None:
            return v
        seen: set[int] = set()
        for p in v:
            if not 1 <= p <= 65535:
                raise ValueError(f"port {p} is not 1-65535")
            if p in seen:
                raise ValueError(f"duplicate port {p}")
            seen.add(p)
        return v

    @model_validator(mode="after")
    def _unique_cidrs(self) -> FlowLogSettingsMixin:
        blocks = self.cloud_traffic_cidr_blocks or []
        seen: set[str] = set()
        for b in blocks:
            if b.cidr in seen:
                raise ValueError(f"cloud_traffic_cidr_blocks: duplicate CIDR {b.cidr}")
            seen.add(b.cidr)
        return self


def values_of(stored: dict[str, Any]) -> dict[str, Any]:
    """The flow-log keys of a settings dict (defaults for missing keys)."""
    return {k: copy.deepcopy(stored.get(k, v)) for k, v in DEFAULTS.items()}


def settings_out(values: dict[str, Any]) -> dict[str, Any]:
    return values_of(values)


def num(cfg: dict[str, Any], key: str) -> int:
    """A limit within its range (the default when unreadable)."""
    default, lo, hi, _ = LIMITS[key]
    try:
        v = int(cfg.get(key, default))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


async def load(session: AsyncSession) -> dict[str, Any]:
    from sqlalchemy import select

    from netmon.flows import settings as flow_settings
    from netmon.models import Setting

    keys = (*KEYS, *flow_settings.KEYS)
    rows = (await session.execute(select(Setting).where(Setting.key.in_(keys)))).scalars()
    stored = {r.key: r.value for r in rows}
    return {**flow_settings.values_of(stored), **values_of(stored)}


async def put(body: Any, fields: set[str], session: AsyncSession) -> None:
    """Store the flow-log keys present in a `PUT /api/settings` body (same transaction); the
    feature toggle is written with the other feature toggles."""
    from netmon.services import settings as settings_svc

    for key in KEYS:
        if key not in fields:
            continue
        value = getattr(body, key, None)
        if value is None:
            continue
        if key == "cloud_traffic_cidr_blocks":
            value = [b.model_dump() if hasattr(b, "model_dump") else dict(b) for b in value]
        await settings_svc.put(session, key, value)


async def after_put(rt: Any, before: dict[str, Any], after: dict[str, Any]) -> None:
    """After the commit: the collector re-reads its limits."""
    svc = getattr(rt, "flowlogs", None)
    if svc is None:
        return
    if any(before.get(k) != after.get(k) for k in KEYS):
        svc.configure(values_of(after))
    # [1.10.0 search] a record-store key changed: the Timescale policies are re-applied at once
    if any(before.get(k, DEFAULTS[k]) != after.get(k, DEFAULTS[k]) for k in RAW_KEYS):
        from netmon.aws.flowlogs import rawstore

        await rawstore.settings_changed(rt, values_of(after))
