"""[1.10.0] part 2: VPC flow-log record fields (architecture § 15.2.8). Pure.

The field table of the versions 2–5 (AWS documentation, "Flow log records"), the default
version-2 format, `${…}` format strings and the required fields. Unknown field names are
accepted (and ignored by the parser)."""

from __future__ import annotations

# name -> (version, type); type: "int", "ip", "id", "str"
FIELDS: dict[str, tuple[int, str]] = {
    "version": (2, "int"),
    "account-id": (2, "id"),
    "interface-id": (2, "id"),
    "srcaddr": (2, "ip"),
    "dstaddr": (2, "ip"),
    "srcport": (2, "int"),
    "dstport": (2, "int"),
    "protocol": (2, "int"),
    "packets": (2, "int"),
    "bytes": (2, "int"),
    "start": (2, "int"),
    "end": (2, "int"),
    "action": (2, "str"),
    "log-status": (2, "str"),
    "vpc-id": (3, "id"),
    "subnet-id": (3, "id"),
    "instance-id": (3, "id"),
    "tcp-flags": (3, "int"),
    "type": (3, "str"),
    "pkt-srcaddr": (3, "ip"),
    "pkt-dstaddr": (3, "ip"),
    "region": (4, "str"),
    "az-id": (4, "str"),
    "sublocation-type": (4, "str"),
    "sublocation-id": (4, "str"),
    "pkt-src-aws-service": (5, "str"),
    "pkt-dst-aws-service": (5, "str"),
    "flow-direction": (5, "str"),
    "traffic-path": (5, "int"),
}

DEFAULT_V2: tuple[str, ...] = (
    "version",
    "account-id",
    "interface-id",
    "srcaddr",
    "dstaddr",
    "srcport",
    "dstport",
    "protocol",
    "packets",
    "bytes",
    "start",
    "end",
    "action",
    "log-status",
)
REQUIRED = ("srcaddr", "dstaddr", "bytes", "packets")
MAX_FIELDS = 64
MAX_NAME = 64
_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789-")


def normalize_field_name(name: str) -> str:
    """`${pkt_srcaddr}` / `PKT_SRCADDR` / `pkt-srcaddr` → `pkt-srcaddr`."""
    n = name.strip()
    if n.startswith("${") and n.endswith("}"):
        n = n[2:-1]
    return n.strip().lower().replace("_", "-")


def valid_name(name: str) -> bool:
    return 0 < len(name) <= MAX_NAME and set(name) <= _NAME_CHARS


def parse_log_format(fmt: str) -> list[str]:
    """`"${version} ${vpc-id} ${interface-id}"` (or the same names without `${}`) → names."""
    return [normalize_field_name(tok) for tok in fmt.split() if tok.strip()]


def to_log_format(fields: list[str] | tuple[str, ...]) -> str:
    return " ".join(f"${{{f}}}" for f in fields)


def required_missing(fields: list[str] | tuple[str, ...]) -> list[str]:
    """The required fields a format lacks (`start` / `end`: one of them is enough)."""
    have = set(fields)
    out = [f for f in REQUIRED if f not in have]
    if "start" not in have and "end" not in have:
        out.append("start|end")
    return out


def unusable(fields: list[str] | tuple[str, ...]) -> bool:
    return bool(required_missing(fields))
