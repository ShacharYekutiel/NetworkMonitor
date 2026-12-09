"""Fixture builders of the 1.10.0 VPC Flow Logs tests (docs/architecture.md § 15.2.16).

The objects are generated (not stored) because their key times and record times must lie
inside the test's lookback window: default v2 and custom v5 (`flow-direction`) gzip text
objects, plain and Hive keys, daily or hourly partitions, a Parquet magic file, a gzip bomb,
wrong field-count lines and NODATA / SKIPDATA lines."""

from __future__ import annotations

import gzip
import io
import secrets
from datetime import UTC, datetime

DEFAULT_V2 = ("version account-id interface-id srcaddr dstaddr srcport dstport protocol packets "
              "bytes start end action log-status")
CUSTOM_V5 = ("version vpc-id subnet-id instance-id interface-id account-id type srcaddr dstaddr "
             "srcport dstport pkt-srcaddr pkt-dstaddr protocol bytes packets start end action "
             "tcp-flags log-status flow-direction traffic-path")


def gz(text: str) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as f:
        f.write(text.encode())
    return buf.getvalue()


def obj(lines: list[str], header: str = DEFAULT_V2) -> bytes:
    return gz(header + "\n" + "\n".join(lines) + "\n")


def v2(eni: str, src: str, dst: str, sport: int, dport: int, proto: int, packets: int,
       nbytes: int, start: int, end: int, action: str = "ACCEPT", account: str = "123456789010",
       status: str = "OK") -> str:
    return (f"2 {account} {eni} {src} {dst} {sport} {dport} {proto} {packets} {nbytes} {start} {end} "
            f"{action} {status}")


def v5(vpc: str, subnet: str, eni: str, src: str, dst: str, sport: int, dport: int, nbytes: int,
       start: int, end: int, direction: str, action: str = "ACCEPT",
       account: str = "123456789010") -> str:
    return (f"5 {vpc} {subnet} i-0123456789abcdef0 {eni} {account} IPv4 {src} {dst} {sport} {dport} "
            f"{src} {dst} 6 {nbytes} 1 {start} {end} {action} 2 OK {direction} 1")


def nodata(eni: str, start: int) -> str:
    return f"2 123456789010 {eni} - - - - - - - {start} {start + 60} - NODATA"


def skipdata(eni: str, start: int) -> str:
    return f"2 123456789010 {eni} - - - - - - - {start} {start + 60} - SKIPDATA"


def key(prefix: str, account: str, region: str, fl: str, t: datetime, *, hive: bool = False,
        hourly: bool = False, ext: str = ".log.gz") -> str:
    t = t.astimezone(UTC)
    if hive:
        part = (f"{prefix}AWSLogs/aws-account-id={account}/aws-service=vpcflowlogs/aws-region={region}/"
                f"year={t:%Y}/month={t:%m}/day={t:%d}/" + (f"hour={t:%H}/" if hourly else ""))
    else:
        part = f"{prefix}AWSLogs/{account}/vpcflowlogs/{region}/{t:%Y}/{t:%m}/{t:%d}/" + (
            f"{t:%H}/" if hourly else "")
    return f"{part}{account}_vpcflowlogs_{region}_{fl}_{t:%Y%m%dT%H%M}Z_{secrets.token_hex(4)}{ext}"


PARQUET = b"PAR1" + b"\x00" * 64 + b"PAR1"


def bomb(mb: int) -> bytes:
    """A small gzip object that decompresses to `mb` MiB (a header line, then zeros)."""
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as f:
        f.write((DEFAULT_V2 + "\n").encode())
        chunk = b"0" * (1024 * 1024)
        for _ in range(mb):
            f.write(chunk)
    return buf.getvalue()
