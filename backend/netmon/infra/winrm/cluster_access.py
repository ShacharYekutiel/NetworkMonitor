"""[infra-S4] S4-02 cluster access of the WinRM account (architecture § IT.9.5). Collector code.

- **Pure parser** of a self-relative security descriptor (`MSCluster_Cluster.Security_Descriptor`,
  a byte array; property name **unverified** per version: `Security_Descriptor`, then
  `SecurityDescriptor`): header → DACL → ACEs (`ACCESS_ALLOWED` / `ACCESS_DENIED`, mask, SID as
  `S-1-…`). Anything malformed → `SdError` (never an exception from the caller's point of view).
- **Full cluster access** = an allowed ACE whose mask holds `CLUSAPI_CHANGE_ACCESS` (0x2) or a
  generic write / all right (the cluster's "Full Control" is READ | CHANGE = 0x3) — **unverified**
  against real clusters (simulator vectors + the stop).
- **Classification** for the account's SID (read once from `Win32_UserAccount` with an exact
  `Domain` + `Name` filter): a full ACE for the account itself → excess `cluster full access`;
  a full ACE for any other SID (a group: nested membership cannot be resolved without the token)
  → note `cluster_access_via_group_unknown` (BUILTIN\\Administrators and SYSTEM are left out: the
  node check already covers Administrators membership; so are SIDs that can contain no account:
  service SIDs, LOCAL / NETWORK SERVICE, CREATOR OWNER); unreadable → note
  `cluster_access_unknown`. Notes never block."""

from __future__ import annotations

import struct
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from netmon.infra.winrm import wql, wsman

EXCESS_L10N = {"en": "cluster full access", "he": "גישה מלאה לאשכול"}
EXCESS = EXCESS_L10N["en"]
NOTE_VIA_GROUP = "cluster_access_via_group_unknown"
NOTE_UNKNOWN = "cluster_access_unknown"
NAMESPACE = "root/MSCluster"
SD_PROPERTIES = ("Security_Descriptor", "SecurityDescriptor")  # unverified per version

SE_DACL_PRESENT = 0x0004
SE_SELF_RELATIVE = 0x8000
ACCESS_ALLOWED = 0x00
ACCESS_DENIED = 0x01
CLUSAPI_READ_ACCESS = 0x00000001
CLUSAPI_CHANGE_ACCESS = 0x00000002
GENERIC_ALL = 0x10000000
GENERIC_WRITE = 0x40000000
FULL_BITS = CLUSAPI_CHANGE_ACCESS | GENERIC_ALL | GENERIC_WRITE
COVERED_BY_NODE_CHECK = frozenset({"S-1-5-32-544", "S-1-5-18"})  # Administrators, SYSTEM
# SIDs that can never have our account as a member, so a full ACE for them says nothing about our
# access: LOCAL SERVICE, NETWORK SERVICE, CREATOR OWNER (a placeholder), and every service SID
# (NT SERVICE\\<name>, S-1-5-80-...; e.g. the cluster service's own). Without this, a full ACE for
# NT SERVICE\\ClusSvc would put the via-group note on every cluster.
NOT_A_GROUP = frozenset({"S-1-5-19", "S-1-5-20", "S-1-3-0"})
SERVICE_SID_PREFIX = "S-1-5-80-"
SD_MAX = 65_536


class SdError(ValueError):
    """A security descriptor that cannot be read."""


@dataclass(frozen=True)
class Ace:
    type: int
    mask: int
    sid: str

    @property
    def full(self) -> bool:
        return self.type == ACCESS_ALLOWED and bool(self.mask & FULL_BITS)


def sid_text(data: bytes, off: int = 0) -> tuple[str, int]:
    """(`S-1-…`, its length in bytes) of the SID at `off`."""
    if len(data) < off + 8:
        raise SdError("truncated SID")
    rev, n = data[off], data[off + 1]
    if rev != 1 or n > 15:
        raise SdError("not a SID")
    size = 8 + 4 * n
    if len(data) < off + size:
        raise SdError("truncated SID")
    auth = int.from_bytes(data[off + 2 : off + 8], "big")
    subs = struct.unpack_from(f"<{n}I", data, off + 8) if n else ()
    return "S-1-" + "-".join(str(x) for x in (auth, *subs)), size


def parse(raw: bytes | Iterable[Any]) -> list[Ace]:
    """The DACL's ACEs of a self-relative security descriptor (bytes, or the byte array as
    WS-Man returns it: a list of numbers / numeric strings)."""
    data = raw if isinstance(raw, bytes | bytearray) else _bytes(raw)
    if len(data) < 20 or len(data) > SD_MAX:
        raise SdError("not a security descriptor")
    rev, _sbz, control, _own, _grp, _sacl, dacl = struct.unpack_from("<BBHIIII", data, 0)
    if rev != 1 or not control & SE_SELF_RELATIVE:
        raise SdError("not a self-relative security descriptor")
    if not control & SE_DACL_PRESENT or dacl == 0:
        return []  # no DACL: nobody is granted anything by it here (read as "no full ACE")
    if dacl + 8 > len(data):
        raise SdError("DACL outside the descriptor")
    _arev, _s1, acl_size, count, _s2 = struct.unpack_from("<BBHHH", data, dacl)
    end = dacl + acl_size
    if acl_size < 8 or end > len(data):
        raise SdError("bad ACL size")
    out: list[Ace] = []
    off = dacl + 8
    for _ in range(count):
        if off + 4 > end:
            raise SdError("truncated ACE")
        atype, _flags, asize = struct.unpack_from("<BBH", data, off)
        if asize < 8 or off + asize > end:
            raise SdError("bad ACE size")
        if atype in (ACCESS_ALLOWED, ACCESS_DENIED):
            (mask,) = struct.unpack_from("<I", data, off + 4)
            sid, slen = sid_text(data, off + 8)
            if 8 + slen > asize:
                raise SdError("SID outside its ACE")
            out.append(Ace(atype, mask, sid))
        off += asize  # other ACE types (object, callback, audit) are skipped
    return out


def _bytes(raw: Iterable[Any]) -> bytes:
    try:
        vals = [int(x) for x in raw]
    except (TypeError, ValueError):
        raise SdError("not a byte array") from None
    if any(not 0 <= v <= 255 for v in vals):
        raise SdError("not a byte array")
    return bytes(vals)


def classify(aces: list[Ace], account_sid: str | None) -> tuple[list[str], list[str]]:
    """(excess entries, notes) for the account. An explicit deny of change access for the
    account outranks its allow (Windows evaluates denies first in canonical order)."""
    if account_sid is None:
        return [], [NOTE_UNKNOWN]
    denied = any(
        a.type == ACCESS_DENIED and a.sid == account_sid and a.mask & FULL_BITS for a in aces
    )
    excess: list[str] = []
    notes: list[str] = []
    for a in aces:
        if not a.full:
            continue
        if a.sid == account_sid:
            if not denied:
                excess = [EXCESS]
        elif (
            a.sid not in COVERED_BY_NODE_CHECK
            and a.sid not in NOT_A_GROUP
            and not a.sid.startswith(SERVICE_SID_PREFIX)
            and NOTE_VIA_GROUP not in notes
        ):
            notes.append(NOTE_VIA_GROUP)
    return excess, notes


# ------------------------------------------------------------------ reads (R1)
async def account_sid(
    client: Any, limits: wsman.Limits, domain: str | None, name: str
) -> str | None:
    """The account's SID from `Win32_UserAccount` (exact `Domain` + `Name`; without a known
    domain, by `Name` when exactly one account has it). None: not found / not readable."""
    if not name:
        return None
    where: list[dict[str, Any]] = [{"property": "Name", "op": "eq", "value": name}]
    if domain:
        where.insert(0, {"property": "Domain", "op": "eq", "value": domain})
    try:
        rows, _ = await client.enumerate(
            "root/cimv2", wql.select("Win32_UserAccount", ["Domain", "Name", "SID"], where), limits
        )
    except wsman.WsmanError:
        return None
    sids = {str(r.get("SID")) for r in rows if r.get("SID")}
    return next(iter(sids)) if len(sids) == 1 else None


async def read_sd(client: Any, limits: wsman.Limits) -> tuple[bool, Any]:
    """(cluster present, the descriptor's raw value or None when unreadable). Not a cluster
    node (namespace / class absent) → (False, None)."""
    for prop in SD_PROPERTIES:
        try:
            rows, _ = await client.enumerate(
                NAMESPACE, wql.select("MSCluster_Cluster", ["Name", prop]), limits
            )
        except wsman.WsmanError as exc:
            if exc.status == "not_present":  # no root/MSCluster or no class: not a cluster node
                return False, None
            if exc.status == "error" and exc.wmi_code == 0x80041017:  # invalid query: property
                continue
            return True, None  # denied / other: a cluster we cannot read
        if not rows:
            return False, None
        return True, rows[0].get(prop)
    return True, None


async def check(
    client: Any, limits: wsman.Limits, domain: str | None, name: str
) -> tuple[list[str], list[str]] | None:
    """(excess entries, notes) of the cluster access, or None on a server that is not a
    cluster node."""
    present, raw = await read_sd(client, limits)
    if not present:
        return None
    if raw is None:
        return [], [NOTE_UNKNOWN]
    try:
        aces = parse(raw if isinstance(raw, list) else [raw])
    except SdError:
        return [], [NOTE_UNKNOWN]
    return classify(aces, await account_sid(client, limits, domain, name))
