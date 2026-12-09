"""[1.10.0] part 2: S3 key grammar (data-model "S3 layout" vectors)."""

from __future__ import annotations

from datetime import UTC, datetime

from netmon.aws.flowlogs import layout as lay

NAME = "123456789010_vpcflowlogs_eu-west-1_fl-0123456789abcdef0_20261209T0255Z_ab12cd34.log.gz"
PLAIN = f"central/AWSLogs/123456789010/vpcflowlogs/eu-west-1/2026/12/09/{NAME}"
HIVE = (
    "central/AWSLogs/aws-account-id=123456789010/aws-service=vpcflowlogs/"
    f"aws-region=eu-west-1/year=2026/month=12/day=09/hour=02/{NAME}"
)


def test_parse_key_vectors() -> None:
    k = lay.parse_key(PLAIN, "central/")
    assert k is not None
    assert (k.account, k.region, k.flow_log_id) == (
        "123456789010",
        "eu-west-1",
        "fl-0123456789abcdef0",
    )
    assert k.key_time == datetime(2026, 12, 9, 2, 55, tzinfo=UTC)
    assert not k.hive and not k.hourly and not k.parquet
    assert k.partition == "central/AWSLogs/123456789010/vpcflowlogs/eu-west-1/2026/12/09/"
    h = lay.parse_key(HIVE, "central/")
    assert h is not None and h.hive and h.hourly
    pq = lay.parse_key(PLAIN.replace(".log.gz", ".log.parquet"), "central/")
    assert pq is not None and pq.parquet
    assert lay.parse_key("central/AWSLogs/123456789010/other.txt", "central/") is None
    assert lay.parse_key(PLAIN, "other/") is None
    assert lay.parse_key(PLAIN.replace("/eu-west-1/2026", "/eu-west-2/2026"), "central/") is None


def test_partition_prefixes() -> None:
    now = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)
    base = "central/AWSLogs/123456789010/vpcflowlogs/eu-west-1/"
    daily = lay.partition_prefixes(
        "central/", ["123456789010"], ["eu-west-1"], now, 6, hive=False, hourly=False
    )
    assert daily == [f"{base}2026/12/08/", f"{base}2026/12/09/"]
    hourly = lay.partition_prefixes(
        "central/", ["123456789010"], ["eu-west-1"], now, 6, hive=False, hourly=True
    )
    assert (
        len(hourly) == 7
        and hourly[0] == f"{base}2026/12/08/21/"
        and hourly[-1] == f"{base}2026/12/09/03/"
    )
    hive = lay.partition_prefixes(
        "central/", ["123456789010"], ["eu-west-1"], now, 6, hive=True, hourly=True
    )
    assert hive[-1].endswith("aws-region=eu-west-1/year=2026/month=12/day=09/hour=03/")


def test_synthetic_start_after() -> None:
    part = "central/AWSLogs/123456789010/vpcflowlogs/eu-west-1/2026/12/09/"
    sa = lay.synthetic_start_after(
        part,
        "123456789010",
        "eu-west-1",
        "fl-0123456789abcdef0",
        datetime(2026, 12, 9, 2, 55, tzinfo=UTC),
    )
    assert sa == f"{part}123456789010_vpcflowlogs_eu-west-1_fl-0123456789abcdef0_20261209T0240Z"
    assert sa < f"{part}{NAME}"


def test_layout_detection() -> None:
    assert lay.accounts_from_prefixes("p/", ["p/AWSLogs/123456789010/", "p/AWSLogs/x/"]) == (
        "plain",
        ["123456789010"],
    )
    assert lay.accounts_from_prefixes("", ["AWSLogs/aws-account-id=123456789010/"]) == (
        "hive",
        ["123456789010"],
    )
    assert lay.accounts_from_prefixes("", []) == (None, [])
    base = lay.account_prefix("", "123456789010", True)
    assert lay.regions_from_prefixes(base, [f"{base}aws-region=eu-west-1/"], True) == ["eu-west-1"]
    assert lay.hourly_from_listing("d/", ["d/02/"], []) is True
    assert lay.hourly_from_listing("d/", [], ["d/x.log.gz"]) is False
