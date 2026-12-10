"""[1.10.0] part 2: the S3 key grammar of VPC flow logs (architecture § 15.2.5). Pure.

- plain: `<prefix>AWSLogs/<account>/vpcflowlogs/<region>/<yyyy>/<mm>/<dd>/[<hh>/]<file>`
- Hive: `<prefix>AWSLogs/aws-account-id=<a>/aws-service=vpcflowlogs/aws-region=<r>/year=<y>/
  month=<m>/day=<d>/[hour=<h>/]<file>`
- file: `<account>_vpcflowlogs_<region>_<flow-log-id>_<yyyymmdd>T<hhmm>Z_<hash>.log.gz`
  (`.log.parquet`: Parquet, counted and skipped)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from netmon.aws.flowlogs.parse import valid_account, valid_id, valid_region

AWSLOGS = "AWSLogs/"
SERVICE = "vpcflowlogs"
START_AFTER_BACK = timedelta(minutes=15)


@dataclass(frozen=True)
class KeyInfo:
    account: str
    region: str
    flow_log_id: str
    key_time: datetime
    hive: bool
    hourly: bool
    parquet: bool
    partition: str  # the key up to and including the last "/"


def _int(v: str, lo: int, hi: int) -> int | None:
    if not v.isdigit():
        return None
    n = int(v)
    return n if lo <= n <= hi else None


def parse_file_name(name: str) -> tuple[str, str, str, datetime, bool] | None:
    """(account, region, flow-log id, key time, parquet) of a flow-log object name."""
    if name.endswith(".log.gz"):
        stem, parquet = name[: -len(".log.gz")], False
    elif name.endswith(".log.parquet"):
        stem, parquet = name[: -len(".log.parquet")], True
    else:
        return None
    parts = stem.split("_")
    if len(parts) != 6 or parts[1] != SERVICE:
        return None
    account, _, region, fl, stamp, _hash = parts
    if not (valid_account(account) and valid_region(region) and valid_id(fl, "fl-")):
        return None
    t = parse_stamp(stamp)
    if t is None:
        return None
    return account, region, fl, t, parquet


def parse_stamp(stamp: str) -> datetime | None:
    """`20261209T0255Z` → datetime (UTC)."""
    if len(stamp) != 14 or stamp[8] != "T" or stamp[13] != "Z":
        return None
    try:
        return datetime.strptime(stamp, "%Y%m%dT%H%MZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def stamp_of(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y%m%dT%H%MZ")


def parse_key(key: str, prefix: str) -> KeyInfo | None:
    """KeyInfo of a flow-log key under `prefix` (None: a foreign key)."""
    base = prefix + AWSLOGS
    if not key.startswith(base):
        return None
    parts = key[len(base) :].split("/")
    if len(parts) not in (7, 8):
        return None
    hourly = len(parts) == 8
    name = parts[-1]
    f = parse_file_name(name)
    if f is None:
        return None
    account, region, fl, kt, parquet = f
    dirs = parts[:-1]
    if dirs[0].startswith("aws-account-id="):
        hive = True
        want = [
            f"aws-account-id={account}",
            f"aws-service={SERVICE}",
            f"aws-region={region}",
        ]
        if dirs[:3] != want:
            return None
        vals = []
        for d, label in zip(dirs[3:], ("year", "month", "day", "hour"), strict=False):
            if not d.startswith(label + "="):
                return None
            vals.append(d[len(label) + 1 :])
    else:
        hive = False
        if dirs[:3] != [account, SERVICE, region]:
            return None
        vals = dirs[3:]
    y = _int(vals[0], 1970, 9999) if len(vals[0]) == 4 else None
    m = _int(vals[1], 1, 12) if len(vals[1]) == 2 else None
    d = _int(vals[2], 1, 31) if len(vals[2]) == 2 else None
    h = _int(vals[3], 0, 23) if hourly and len(vals[3]) == 2 else (0 if not hourly else None)
    if None in (y, m, d, h):
        return None
    partition = key[: len(key) - len(name)]
    return KeyInfo(account, region, fl, kt, hive, hourly, parquet, partition)


def account_prefix(prefix: str, account: str, hive: bool) -> str:
    if hive:
        return f"{prefix}{AWSLOGS}aws-account-id={account}/aws-service={SERVICE}/"
    return f"{prefix}{AWSLOGS}{account}/{SERVICE}/"


def region_prefix(prefix: str, account: str, region: str, hive: bool) -> str:
    base = account_prefix(prefix, account, hive)
    return f"{base}aws-region={region}/" if hive else f"{base}{region}/"


def partition_prefix(
    prefix: str, account: str, region: str, t: datetime, *, hive: bool, hourly: bool
) -> str:
    base = region_prefix(prefix, account, region, hive)
    if hive:
        out = f"{base}year={t:%Y}/month={t:%m}/day={t:%d}/"
        return out + (f"hour={t:%H}/" if hourly else "")
    out = f"{base}{t:%Y}/{t:%m}/{t:%d}/"
    return out + (f"{t:%H}/" if hourly else "")


def partition_times(now: datetime, lookback_h: int, hourly: bool) -> list[datetime]:
    """Start times of the partitions overlapping `[now − lookback, now]`, oldest first."""
    now = now.astimezone(UTC)
    lo = now - timedelta(hours=lookback_h)
    step = timedelta(hours=1) if hourly else timedelta(days=1)
    t = lo.replace(minute=0, second=0, microsecond=0)
    if not hourly:
        t = t.replace(hour=0)
    out = []
    while t <= now:
        if t + step > lo:
            out.append(t)
        t += step
    return out


def partition_prefixes(
    prefix: str,
    accounts: list[str],
    regions: list[str],
    now: datetime,
    lookback_h: int,
    *,
    hive: bool,
    hourly: bool,
) -> list[str]:
    """Every partition prefix of one poll, oldest first (accounts × regions × days / hours)."""
    times = partition_times(now, lookback_h, hourly)
    out = [
        (t, partition_prefix(prefix, a, r, t, hive=hive, hourly=hourly))
        for a in accounts
        for r in regions
        for t in times
    ]
    out.sort(key=lambda x: (x[0], x[1]))
    return [p for _, p in out]


def synthetic_start_after(
    partition: str, account: str, region: str, flow_log_id: str, newest: datetime
) -> str:
    """`StartAfter` for listing one flow log's new keys in a partition: its file-name prefix
    with the newest registered key time minus 15 minutes."""
    t = newest - START_AFTER_BACK
    return f"{partition}{account}_{SERVICE}_{region}_{flow_log_id}_{stamp_of(t)}"


def flow_log_key_prefix(partition: str, account: str, region: str, flow_log_id: str) -> str:
    return f"{partition}{account}_{SERVICE}_{region}_{flow_log_id}_"


# ---------------------------------------------------------------- layout detection
def accounts_from_prefixes(prefix: str, common: list[str]) -> tuple[str | None, list[str]]:
    """Delimiter listing of `<prefix>AWSLogs/` → (layout `plain` | `hive` | None, accounts)."""
    base = prefix + AWSLOGS
    plain, hive = [], []
    for cp in common:
        if not cp.startswith(base):
            continue
        seg = cp[len(base) :].rstrip("/")
        if seg.startswith("aws-account-id=") and valid_account(seg[len("aws-account-id=") :]):
            hive.append(seg[len("aws-account-id=") :])
        elif valid_account(seg):
            plain.append(seg)
    if hive and not plain:
        return "hive", sorted(set(hive))
    if plain and not hive:
        return "plain", sorted(set(plain))
    if hive and plain:  # both: the one with more accounts wins (a mixed bucket is unusual)
        return (
            ("hive", sorted(set(hive))) if len(hive) > len(plain) else ("plain", sorted(set(plain)))
        )
    return None, []


def regions_from_prefixes(base: str, common: list[str], hive: bool) -> list[str]:
    """Delimiter listing of an account prefix (`account_prefix`) → regions."""
    out = []
    for cp in common:
        if not cp.startswith(base):
            continue
        seg = cp[len(base) :].rstrip("/")
        if hive:
            if not seg.startswith("aws-region="):
                continue
            seg = seg[len("aws-region=") :]
        if valid_region(seg):
            out.append(seg)
    return sorted(set(out))


def hourly_from_listing(day_prefix: str, common: list[str], keys: list[str]) -> bool | None:
    """Delimiter listing of a day partition: sub-prefixes → hourly, objects → daily."""
    subs = [c for c in common if c.startswith(day_prefix)]
    if subs:
        return True
    if any(k.startswith(day_prefix) for k in keys):
        return False
    return None
