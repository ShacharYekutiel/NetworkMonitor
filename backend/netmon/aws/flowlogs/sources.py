"""[1.10.0] part 2: flow-log sources — storage, validation (data-model `cloud_traffic_sources`),
`source_hash` (the Test binding), the API shape and the stats document."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from datetime import datetime
from typing import Any

from sqlalchemy import text

from netmon.aws import connections as conns
from netmon.aws.endpoints import REGION_RE
from netmon.aws.flowlogs import fields as flf
from netmon.aws.flowlogs.parse import valid_account, valid_id

BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
PREFIX_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789!_.*'()=/-")
LOG_GROUP_RE = re.compile(r"^[.\-_/#A-Za-z0-9]{1,512}$")
LOG_GROUP_ARN_RE = re.compile(
    r"^arn:aws:logs:([a-z]{2}(?:-gov|-iso[a-z]*)?-[a-z]+-\d):(\d{12}):log-group:([.\-_/#A-Za-z0-9]{1,512})(:\*)?$"
)
KMS_RE = re.compile(
    r"^arn:aws:kms:[a-z]{2}(?:-gov|-iso[a-z]*)?-[a-z]+-\d:\d{12}:(key|alias)/[\w/-]{1,256}$"
)
MAX_ACCOUNTS = 1000
MAX_REGIONS = 50
MAX_FLOW_LOG_IDS = 1000

COUNTERS = (
    "objects",
    "events",
    "records",
    "bytes",
    "skipped_old",
    "unsupported_format",
    "foreign_keys",
    "failed_objects",
    "too_large",
    "changed_after_read",
    "parse_errors",
    "nodata",
    "skipdata",
    "action_unknown",
    "direction_unknown",
    "twin_skipped",
    "too_old",
    "conv_too_old",
    "deferred_pages",
    "deferred_partitions",
    "deferred_polls",
    "late_recovered",
    "throttled",
    "tail_overflow",
    "eni_limit",
    "vpc_limit",
    "aggregation_overflow",
    "db_error",
    "invalid_id",
)
# counters the Flows banner reports (`degraded`), with the setting to raise when one applies
DEGRADING = {
    "skipped_old": None,
    "failed_objects": "cloud_traffic_retry_failed",
    "too_large": "cloud_traffic_max_object_mb",
    "skipdata": None,
    "parse_errors": None,
    "deferred_pages": "cloud_traffic_max_list_pages",
    "deferred_partitions": "cloud_traffic_max_partitions",
    "deferred_polls": None,
    "tail_overflow": "cloud_traffic_cwl_tail_max",
    "eni_limit": "cloud_traffic_max_enis_per_vpc",
    "vpc_limit": "cloud_traffic_max_vpcs",
    "aggregation_overflow": "cloud_traffic_max_keys_per_batch",
    "too_old": None,
    "conv_too_old": None,
    "changed_after_read": None,
}
HOURLY_KEEP = 400  # hours of per-hour counter deltas kept in `stats.hourly`

EDITABLE = (
    "name",
    "enabled",
    "destination",
    "connection_id",
    "access",
    "region",
    "bucket",
    "bucket_owner",
    "prefix",
    "layout",
    "hourly",
    "log_accounts",
    "log_regions",
    "flow_log_ids",
    "log_group",
    "stream_prefix",
    "fields",
    "kms_key_arn",
    "lookback_h",
    "max_records_per_poll",
    "cwl_overlap_s",
    "cwl_safety_s",
    "cwl_tail_s",
    "cwl_slice_s",
    "raw_store",  # [1.10.0 search] not in HASH_FIELDS: toggling it needs no Test
)
DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "connection_id": None,
    "access": {"mode": "direct", "role_arn": None, "external_id": None},
    "bucket": None,
    "bucket_owner": None,
    "prefix": "",
    "layout": "auto",
    "hourly": None,
    "log_accounts": [],
    "log_regions": [],
    "flow_log_ids": [],
    "log_group": None,
    "stream_prefix": None,
    "fields": None,
    "kms_key_arn": None,
    "lookback_h": 6,
    "max_records_per_poll": 2_000_000,
    "cwl_overlap_s": 1200,
    "cwl_safety_s": 60,
    "cwl_tail_s": 300,
    "cwl_slice_s": 300,
    "raw_store": False,
}
INT_RANGES = {
    "lookback_h": (1, 168),
    "max_records_per_poll": (10_000, 100_000_000),
    "cwl_overlap_s": (120, 21600),
    "cwl_safety_s": (10, 600),
    "cwl_tail_s": (10, 3600),
    "cwl_slice_s": (10, 3600),
}
HASH_FIELDS = (
    "destination",
    "region",
    "bucket",
    "bucket_owner",
    "prefix",
    "log_group",
    "stream_prefix",
    "fields",
)
RESET_S3 = ("bucket", "prefix", "bucket_owner")
RESET_CWL = ("log_group", "stream_prefix")

_SELECT = "SELECT * FROM cloud_traffic_sources"


def _json(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def row_of(m: Any) -> dict[str, Any]:
    d = dict(m)
    for k in ("access", "detected", "cursor", "stats", "last_test"):
        d[k] = _json(d.get(k))
    d["access"] = conns.normalize_access(d.get("access"))
    d["detected"] = d.get("detected") or {}
    d["cursor"] = d.get("cursor") or {}
    d["stats"] = d.get("stats") or {}
    for k in ("log_accounts", "log_regions", "flow_log_ids", "health_reasons", "dirty_hours"):
        d[k] = list(d.get(k) or [])
    if d.get("bucket_owner"):
        d["bucket_owner"] = str(d["bucket_owner"]).strip()
    return d


async def list_rows(session: Any) -> list[dict[str, Any]]:
    return [
        row_of(m) for m in (await session.execute(text(_SELECT + " ORDER BY name, id"))).mappings()
    ]


async def get_row(session: Any, source_id: int, *, lock: bool = False) -> dict[str, Any] | None:
    sql = _SELECT + " WHERE id = :id" + (" FOR UPDATE" if lock else "")
    m = (await session.execute(text(sql), {"id": source_id})).mappings().first()
    return row_of(m) if m is not None else None


def _params(row: dict[str, Any]) -> dict[str, Any]:
    p = {k: row.get(k, DEFAULTS.get(k)) for k in EDITABLE}
    p["access"] = json.dumps(conns.normalize_access(p.get("access")))
    return p


_COLS = ", ".join(EDITABLE)
_VALS = ", ".join(f"CAST(:{k} AS jsonb)" if k == "access" else f":{k}" for k in EDITABLE)


async def insert(session: Any, row: dict[str, Any]) -> int:
    res = await session.execute(
        text(f"INSERT INTO cloud_traffic_sources ({_COLS}) VALUES ({_VALS}) RETURNING id"),  # noqa: S608
        _params(row),
    )
    return int(res.scalar_one())


async def update(session: Any, source_id: int, row: dict[str, Any]) -> None:
    sets = ", ".join(
        f"{k} = CAST(:{k} AS jsonb)" if k == "access" else f"{k} = :{k}" for k in EDITABLE
    )
    await session.execute(
        text(f"UPDATE cloud_traffic_sources SET {sets}, updated_at = now() WHERE id = :id"),  # noqa: S608
        {**_params(row), "id": source_id},
    )


async def name_taken(session: Any, name: str, exclude: int | None = None) -> bool:
    res = await session.execute(
        text("SELECT 1 FROM cloud_traffic_sources WHERE lower(name) = lower(:n) AND id <> :x"),
        {"n": name, "x": exclude or 0},
    )
    return res.first() is not None


async def count(session: Any) -> int:
    return int(
        (await session.execute(text("SELECT count(*) FROM cloud_traffic_sources"))).scalar_one()
    )


# ---------------------------------------------------------------- input normalisation
def normalize_fields(value: Any) -> list[str] | None:
    """`fields` input: a list of names, or one `${…}` / space-separated string."""
    if value is None or value == "" or value == []:
        return None
    if isinstance(value, str):
        return flf.parse_log_format(value)
    if isinstance(value, list):
        out: list[str] = []
        for v in value:
            out += flf.parse_log_format(str(v))
        return out
    return value  # type: ignore[no-any-return]


def normalize_prefix(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    v = value.strip()
    if v and not v.endswith("/"):
        v += "/"
    return v


def normalize(fields: dict[str, Any]) -> dict[str, Any]:
    out = dict(fields)
    if "fields" in out:
        out["fields"] = normalize_fields(out["fields"])
    if "prefix" in out:
        out["prefix"] = normalize_prefix(out["prefix"]) if out["prefix"] is not None else ""
    for k in ("bucket", "bucket_owner", "log_group", "stream_prefix", "kms_key_arn", "region"):
        if isinstance(out.get(k), str):
            out[k] = out[k].strip() or None
    for k in ("log_accounts", "log_regions", "flow_log_ids"):
        if out.get(k) is None and k in out:
            out[k] = []
        elif isinstance(out.get(k), list):
            out[k] = [str(x).strip() for x in out[k] if str(x).strip()]
    if "access" in out:
        out["access"] = conns.normalize_access(out["access"])
    return out


def merged(row: dict[str, Any] | None, fields: dict[str, Any]) -> dict[str, Any]:
    base = {**DEFAULTS, **{k: v for k, v in (row or {}).items() if k in EDITABLE}}
    base.update(normalize(fields))
    if base.get("destination") == "s3":
        base["log_group"] = None
        base["stream_prefix"] = None
    elif base.get("destination") == "cwl":
        base["bucket"] = None
        base["bucket_owner"] = None
        base["prefix"] = ""
    return base


# ---------------------------------------------------------------- validation
def errors(src: dict[str, Any], *, minute_retention_h: int) -> list[dict[str, Any]]:
    errs: list[dict[str, Any]] = []

    def bad(field: str, msg: str) -> None:
        errs.append({"loc": ["body", field], "msg": msg})

    name = src.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 128:
        bad("name", "1-128 characters")
    dest = src.get("destination")
    if dest not in ("s3", "cwl"):
        bad("destination", "must be s3 or cwl")
    region = src.get("region")
    if not isinstance(region, str) or not REGION_RE.match(region):
        bad("region", "invalid AWS region")
    if not isinstance(src.get("enabled"), bool):
        bad("enabled", "must be true or false")
    if not isinstance(src.get("raw_store", False), bool):
        bad("raw_store", "must be true or false")
    if src.get("connection_id") is not None and not isinstance(src.get("connection_id"), int):
        bad("connection_id", "must be a connection id or null")
    for e in conns.access_errors(conns.normalize_access(src.get("access")), None):
        errs.append(e)
    if dest == "s3":
        b = src.get("bucket")
        if not b:
            bad("bucket", "required")
        elif not BUCKET_RE.match(b) or ".." in b or _is_ipv4(b):
            bad("bucket", "invalid bucket name")
        if not src.get("bucket_owner"):
            bad("bucket_owner", "required (12-digit account id)")
        elif not valid_account(src["bucket_owner"]):
            bad("bucket_owner", "must be a 12-digit account id")
        p = src.get("prefix") or ""
        if len(p) > 512 or not set(p) <= PREFIX_CHARS or p.startswith("/") or ".." in p:
            bad("prefix", "letters, digits and !_.*'()=/- only; no leading / and no ..")
        elif p.endswith("AWSLogs/"):
            bad("prefix", "the prefix is the part before AWSLogs/ (remove AWSLogs/)")
        if src.get("layout") not in ("auto", "plain", "hive"):
            bad("layout", "must be auto, plain or hive")
        if src.get("hourly") not in (None, True, False):
            bad("hourly", "must be true, false or null")
        accts = src.get("log_accounts") or []
        if len(accts) > MAX_ACCOUNTS or not all(valid_account(a) for a in accts):
            bad("log_accounts", f"at most {MAX_ACCOUNTS} 12-digit account ids")
        regs = src.get("log_regions") or []
        if len(regs) > MAX_REGIONS or not all(REGION_RE.match(r) for r in regs):
            bad("log_regions", f"at most {MAX_REGIONS} regions")
        fls = src.get("flow_log_ids") or []
        if len(fls) > MAX_FLOW_LOG_IDS or not all(valid_id(f, "fl-") for f in fls):
            bad("flow_log_ids", f"at most {MAX_FLOW_LOG_IDS} ids fl-<8-17 hex>")
    elif dest == "cwl":
        g = src.get("log_group")
        if not g:
            bad("log_group", "required")
        elif not (LOG_GROUP_RE.match(g) or LOG_GROUP_ARN_RE.match(g)):
            bad("log_group", "a log group name or ARN")
        sp = src.get("stream_prefix")
        if sp is not None and (len(sp) > 512 or ":" in sp or "*" in sp):
            bad("stream_prefix", "at most 512 characters, no : or *")
    fl = src.get("fields")
    if fl is not None:
        if (
            not isinstance(fl, list)
            or len(fl) > flf.MAX_FIELDS
            or not all(isinstance(f, str) and flf.valid_name(f) for f in fl)
        ):
            bad("fields", f"at most {flf.MAX_FIELDS} field names (a-z, 0-9, -)")
        elif flf.unusable(fl):
            bad("fields", "missing required fields: " + ", ".join(flf.required_missing(fl)))
    k = src.get("kms_key_arn")
    if k is not None and (len(k) > 2048 or not KMS_RE.match(k)):
        bad("kms_key_arn", "arn:aws:kms:<region>:<account>:key/<id> or alias/<name>")
    for f, (lo, hi) in INT_RANGES.items():
        v = src.get(f)
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            bad(f, f"must be {lo}-{hi}")
    if isinstance(src.get("cwl_tail_s"), int) and isinstance(src.get("cwl_safety_s"), int):
        if src["cwl_tail_s"] < src["cwl_safety_s"]:
            bad("cwl_tail_s", "must be at least cwl_safety_s")
    lb = src.get("lookback_h")
    if isinstance(lb, int) and lb > minute_retention_h - 2:
        bad(
            "lookback_h",
            f"lookback_h {lb} must be at most flow_minute_retention_hours ({minute_retention_h}) "
            "- 2",
        )
    return errs


def _is_ipv4(v: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(v), ipaddress.IPv4Address)
    except ValueError:
        return False


def log_group_parts(log_group: str) -> tuple[str | None, str | None, str]:
    """(region, account, name) of a log group name or ARN."""
    m = LOG_GROUP_ARN_RE.match(log_group or "")
    if m:
        return m.group(1), m.group(2), m.group(3)
    return None, None, log_group


# ---------------------------------------------------------------- test binding
def source_hash(src: dict[str, Any], conn_id: int | None, conn_hash: str) -> str:
    a = conns.normalize_access(src.get("access"))
    ext = a.get("external_id")
    data = {
        "connection_id": conn_id,
        "connection_hash": conn_hash,
        "mode": a["mode"],
        "role_arn": a.get("role_arn"),
        "external_id": hashlib.sha256(ext.encode()).hexdigest() if ext else None,
        **{f: src.get(f) for f in HASH_FIELDS},
    }
    blob = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


# ---------------------------------------------------------------- stats
def empty_stats(now: datetime | None = None) -> dict[str, Any]:
    from netmon.services.serialize import iso

    return {
        "since": iso(now) if now else None,
        "counters": dict.fromkeys(COUNTERS, 0),
        "last_poll": None,
        "lag_s": None,
        "newest_object_at": None,
        "delay_p99_s": None,
        "delay_max_s": None,
        "last_ok": None,
        "last_error": None,
        "hourly": {},
    }


def merge_stats(stats: dict[str, Any], delta: dict[str, int], now: datetime) -> dict[str, Any]:
    """Cumulative counters + the per-hour deltas (`hourly`, bounded) the banner reads."""
    from netmon.services.serialize import iso

    out = {**empty_stats(now), **(stats or {})}
    out["since"] = out.get("since") or iso(now)
    c = dict.fromkeys(COUNTERS, 0)
    c.update(out.get("counters") or {})
    hour = iso(now.replace(minute=0, second=0, microsecond=0))
    hourly = dict(out.get("hourly") or {})
    h = dict(hourly.get(hour) or {})
    for k, v in delta.items():
        if not v:
            continue
        c[k] = int(c.get(k, 0)) + int(v)
        h[k] = int(h.get(k, 0)) + int(v)
    out["counters"] = c
    if h:
        hourly[hour] = h
    if len(hourly) > HOURLY_KEEP:
        for k in sorted(hourly)[: len(hourly) - HOURLY_KEEP]:
            del hourly[k]
    out["hourly"] = hourly
    return out


def stats_out(stats: dict[str, Any]) -> dict[str, Any]:
    s = {**empty_stats(), **(stats or {})}
    counters = dict.fromkeys(COUNTERS, 0)
    counters.update({k: int(v) for k, v in (s.get("counters") or {}).items()})
    return {
        "since": s.get("since"),
        "counters": counters,
        "last_poll": s.get("last_poll"),
        "lag_s": s.get("lag_s"),
        "newest_object_at": s.get("newest_object_at"),
        "delay_p99_s": s.get("delay_p99_s"),
        "delay_max_s": s.get("delay_max_s"),
        "last_ok": s.get("last_ok"),
        "last_error": s.get("last_error"),
    }


# ---------------------------------------------------------------- API shape
def out(
    row: dict[str, Any], connection: dict[str, Any] | None, raw: dict[str, Any] | None = None
) -> dict[str, Any]:
    """`FlowLogSource`; `raw` = its `FlowLogRawUsage` (the caller adds the size share and the
    budget; without it the counters alone)."""
    from netmon.services.serialize import iso

    if raw is None:
        from netmon.aws.flowlogs import rawstore
        from netmon.services.serialize import now_utc

        raw = rawstore.usage_out(row.get("stats"), {}, now_utc())

    return {
        "id": row["id"],
        "name": row["name"],
        "enabled": bool(row["enabled"]),
        "destination": row["destination"],
        "connection_id": row.get("connection_id"),
        "connection": (
            {
                "id": connection["id"],
                "name": connection["name"],
                "is_default": bool(connection.get("is_default")),
            }
            if connection
            else None
        ),
        "access": conns.normalize_access(row.get("access")),
        "region": row["region"],
        "bucket": row.get("bucket"),
        "bucket_owner": row.get("bucket_owner"),
        "prefix": row.get("prefix") or "",
        "layout": row.get("layout") or "auto",
        "hourly": row.get("hourly"),
        "log_accounts": list(row.get("log_accounts") or []),
        "log_regions": list(row.get("log_regions") or []),
        "flow_log_ids": list(row.get("flow_log_ids") or []),
        "log_group": row.get("log_group"),
        "stream_prefix": row.get("stream_prefix"),
        "fields": list(row["fields"]) if row.get("fields") else None,
        "kms_key_arn": row.get("kms_key_arn"),
        "lookback_h": row["lookback_h"],
        "max_records_per_poll": row["max_records_per_poll"],
        "cwl_overlap_s": row["cwl_overlap_s"],
        "cwl_safety_s": row["cwl_safety_s"],
        "cwl_tail_s": row["cwl_tail_s"],
        "cwl_slice_s": row["cwl_slice_s"],
        "raw_store": bool(row.get("raw_store")),  # [1.10.0 search]
        "raw": raw,
        "detected": row.get("detected") or {},
        "health": row.get("health") or "disabled",
        "health_reasons": list(row.get("health_reasons") or []),
        "stats": stats_out(row.get("stats") or {}),
        "last_test": row.get("last_test"),
        "created_at": iso(row["created_at"]) if row.get("created_at") else None,
        "updated_at": iso(row["updated_at"]) if row.get("updated_at") else None,
    }
