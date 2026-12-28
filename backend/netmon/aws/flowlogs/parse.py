"""[1.10.0] part 2: flow-log line parser (architecture § 15.2.8, data-model "Flow-log pure
vectors"). Pure; `str.split`, int and `ipaddress` parsing, no regular expression.

`Parser(fields)` precomputes the field positions; `parse(line)` returns a `RawRecord` or one
of the issue strings `parse_errors`, `nodata`, `skipdata`. Ids that do not match their pattern
(`eni-…`, `vpc-…`, `subnet-…`, `i-…`, a 12-digit account) are dropped from the record and
counted by the caller (`invalid_id`)."""

from __future__ import annotations

import ipaddress
from collections.abc import Sequence

from netmon.aws.flowlogs.fields import normalize_field_name

INT64_MAX = 2**63 - 1
PARSE_ERRORS = "parse_errors"
NODATA = "nodata"
SKIPDATA = "skipdata"
_HEX = set("0123456789abcdef")


def valid_id(value: str | None, prefix: str) -> bool:
    """`<prefix>[0-9a-f]{8,17}` (e.g. `eni-`, `vpc-`, `subnet-`, `i-`)."""
    if not value or not value.startswith(prefix):
        return False
    rest = value[len(prefix) :]
    return 8 <= len(rest) <= 17 and set(rest) <= _HEX


def valid_account(value: str | None) -> bool:
    return bool(value) and len(value) == 12 and value.isdigit()  # type: ignore[union-attr]


def valid_region(value: str | None) -> bool:
    from netmon.aws.endpoints import REGION_RE

    return bool(value) and REGION_RE.match(value or "") is not None


class RawRecord:
    """One parsed flow-log record. Addresses are canonical text; `action` is `accept`,
    `reject` or None (`-`); `flow_dir` is `egress`, `ingress` or None."""

    __slots__ = (
        "account",
        "eni",
        "src",
        "dst",
        "sport",
        "dport",
        "proto",
        "packets",
        "nbytes",
        "start",
        "end",
        "action",
        "vpc",
        "subnet",
        "instance",
        "pkt_src",
        "pkt_dst",
        "region",
        "flow_dir",
        "invalid_ids",
        "flow_log",
        "status",
        "tcp_flags",
    )

    def __init__(self) -> None:
        self.account: str | None = None
        self.eni: str | None = None
        self.src = ""
        self.dst = ""
        self.sport = 0
        self.dport = 0
        self.proto = 0
        self.packets = 0
        self.nbytes = 0
        self.start = 0
        self.end = 0
        self.action: str | None = None
        self.vpc: str | None = None
        self.subnet: str | None = None
        self.instance: str | None = None
        self.pkt_src: str | None = None
        self.pkt_dst: str | None = None
        self.region: str | None = None
        self.flow_dir: str | None = None
        self.invalid_ids = 0
        self.flow_log: str | None = None  # the flow-log id (S3 key / the log group's one)
        # [1.10.0 search] None = an OK record; "nodata" / "skipdata" = a status line kept for the
        # record store (`Parser(keep_status=True)`), never aggregated
        self.status: str | None = None
        self.tcp_flags: int | None = None  # `tcp-flags` 0-255 (None: absent, `-` or invalid)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"RawRecord({self.eni} {self.src}:{self.sport}->{self.dst}:{self.dport} p{self.proto} "
            f"{self.nbytes}B {self.packets}p {self.start}-{self.end} {self.action} {self.vpc})"
        )


def parse_header(line: str) -> list[str]:
    """The header line of an S3 object → normalised field names."""
    return [normalize_field_name(t) for t in line.split()]


def _ip(v: str) -> str | None:
    if v == "-":
        return None
    try:
        return str(ipaddress.ip_address(v))
    except ValueError:
        return None


def _num(v: str, hi: int) -> int | None:
    if not v.isdigit():  # also refuses "-5" and "-"
        return None
    n = int(v)
    return n if n <= hi else None


class Parser:
    def __init__(self, fields: Sequence[str], keep_status: bool = False) -> None:
        """`keep_status` ([1.10.0 search], the source stores records): a NODATA / SKIPDATA line
        returns a `RawRecord` with `status` set (account, ENI, VPC, start, end parsed; no
        addresses) instead of the issue string."""
        self.keep_status = keep_status
        self.fields = [normalize_field_name(f) for f in fields]
        self.n = len(self.fields)
        pos = {name: i for i, name in enumerate(self.fields)}

        def at(name: str) -> int:
            return pos.get(name, -1)

        self.i_account = at("account-id")
        self.i_eni = at("interface-id")
        self.i_src = at("srcaddr")
        self.i_dst = at("dstaddr")
        self.i_sport = at("srcport")
        self.i_dport = at("dstport")
        self.i_proto = at("protocol")
        self.i_packets = at("packets")
        self.i_bytes = at("bytes")
        self.i_start = at("start")
        self.i_end = at("end")
        self.i_action = at("action")
        self.i_status = at("log-status")
        self.i_vpc = at("vpc-id")
        self.i_subnet = at("subnet-id")
        self.i_instance = at("instance-id")
        self.i_pkt_src = at("pkt-srcaddr")
        self.i_pkt_dst = at("pkt-dstaddr")
        self.i_region = at("region")
        self.i_dir = at("flow-direction")
        self.i_flags = at("tcp-flags")

    def parse(self, line: str) -> RawRecord | str:
        p = line.split()
        if len(p) != self.n:
            return PARSE_ERRORS
        if self.i_status >= 0:
            st = p[self.i_status]
            if st == "NODATA":
                return self._status(p, NODATA) if self.keep_status else NODATA
            if st == "SKIPDATA":
                return self._status(p, SKIPDATA) if self.keep_status else SKIPDATA
        r = RawRecord()
        src = _ip(p[self.i_src]) if self.i_src >= 0 else None
        dst = _ip(p[self.i_dst]) if self.i_dst >= 0 else None
        if src is None or dst is None:
            return PARSE_ERRORS
        r.src, r.dst = src, dst
        nb = _num(p[self.i_bytes], INT64_MAX) if self.i_bytes >= 0 else None
        pk = _num(p[self.i_packets], INT64_MAX) if self.i_packets >= 0 else None
        if nb is None or pk is None:
            return PARSE_ERRORS
        r.nbytes, r.packets = nb, pk
        start = _num(p[self.i_start], INT64_MAX) if self.i_start >= 0 else None
        end = _num(p[self.i_end], INT64_MAX) if self.i_end >= 0 else None
        if start is None and end is None:
            return PARSE_ERRORS
        if start is None:
            start = end
        if end is None:
            end = start
        assert start is not None and end is not None
        if start > end:
            return PARSE_ERRORS
        r.start, r.end = start, end
        for idx, hi, attr in (
            (self.i_sport, 65535, "sport"),
            (self.i_dport, 65535, "dport"),
            (self.i_proto, 255, "proto"),
        ):
            if idx < 0 or p[idx] == "-":
                continue
            v = _num(p[idx], hi)
            if v is None:
                return PARSE_ERRORS
            setattr(r, attr, v)
        if self.i_action >= 0:
            a = p[self.i_action]
            r.action = "accept" if a == "ACCEPT" else "reject" if a == "REJECT" else None
        bad = 0
        if self.i_account >= 0 and p[self.i_account] != "-":
            if valid_account(p[self.i_account]):
                r.account = p[self.i_account]
            else:
                bad += 1
        for idx, prefix, attr in (
            (self.i_eni, "eni-", "eni"),
            (self.i_vpc, "vpc-", "vpc"),
            (self.i_subnet, "subnet-", "subnet"),
            (self.i_instance, "i-", "instance"),
        ):
            if idx < 0 or p[idx] == "-":
                continue
            if valid_id(p[idx], prefix):
                setattr(r, attr, p[idx])
            else:
                bad += 1
        if self.i_region >= 0 and p[self.i_region] != "-":
            if valid_region(p[self.i_region]):
                r.region = p[self.i_region]
            else:
                bad += 1
        if self.i_pkt_src >= 0:
            r.pkt_src = _ip(p[self.i_pkt_src])
        if self.i_pkt_dst >= 0:
            r.pkt_dst = _ip(p[self.i_pkt_dst])
        if self.i_dir >= 0:
            d = p[self.i_dir]
            r.flow_dir = d if d in ("egress", "ingress") else None
        if self.i_flags >= 0:  # never a parse error: the aggregate counters stay identical
            r.tcp_flags = _num(p[self.i_flags], 255)
        r.invalid_ids = bad
        return r

    def _status(self, p: list[str], status: str) -> RawRecord | str:
        """A NODATA / SKIPDATA line as a status record (the store's missing-data rows). Without
        a usable time window it stays the issue string (counted exactly the same)."""
        start = _num(p[self.i_start], INT64_MAX) if self.i_start >= 0 else None
        end = _num(p[self.i_end], INT64_MAX) if self.i_end >= 0 else None
        if start is None and end is None:
            return status
        start = end if start is None else start
        end = start if end is None else end
        assert start is not None and end is not None
        if start > end:
            return status
        r = RawRecord()
        r.status = status
        r.start, r.end = start, end
        if self.i_account >= 0 and valid_account(p[self.i_account]):
            r.account = p[self.i_account]
        for idx, prefix, attr in (
            (self.i_eni, "eni-", "eni"),
            (self.i_vpc, "vpc-", "vpc"),
            (self.i_subnet, "subnet-", "subnet"),
            (self.i_instance, "i-", "instance"),
        ):
            if idx >= 0 and valid_id(p[idx], prefix):
                setattr(r, attr, p[idx])
        if self.i_region >= 0 and valid_region(p[self.i_region]):
            r.region = p[self.i_region]
        return r


def parse_line(fields: Sequence[str], line: str) -> RawRecord | str:
    """One-off parse (tests, the Test step); readers keep a `Parser`."""
    return Parser(fields).parse(line)
