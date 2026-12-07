"""[infra-S4] S4-02 the cluster access check (architecture § IT.9.5), on recorded-style WS-Man
answers until the simulator has root/MSCluster (S4-Q0):

- the pure self-relative security-descriptor parser: a direct full ACE → excess `cluster full
  access`; a read-only ACE → nothing; a full ACE for a group → note
  `cluster_access_via_group_unknown` (Administrators / SYSTEM left to the node check); an
  explicit deny outranks the allow; no DACL → nothing; malformed → `SdError`;
- through `privileges.check` with the profiles "read granted", "no cluster access"
  (0x80041003 on root/MSCluster only), "full access in the descriptor", "descriptor unreadable",
  "not a cluster node": merged into the node's report; nothing blocks while the descriptor is
  unreadable (note only); the account's SID read with an exact Domain + Name filter."""

# ruff: noqa: E501
from __future__ import annotations

import struct
from typing import Any

import pytest

from netmon.infra.winrm import cluster_access as ca
from netmon.infra.winrm import privileges
from tests.test_infra_winrm_kinds import Endpoint, FakeSession, _items
from tests.test_infra_wsman import _fault, _reply, _wsman_fault

ACCOUNT = "S-1-5-21-1000-2000-3000-1105"
GROUP = "S-1-5-21-1000-2000-3000-1201"
ADMINS = "S-1-5-32-544"


def sid_bytes(sid: str) -> bytes:
    parts = [int(x) for x in sid.split("-")[2:]]
    auth, subs = parts[0], parts[1:]
    return bytes([1, len(subs)]) + auth.to_bytes(6, "big") + struct.pack(f"<{len(subs)}I", *subs)


def ace(atype: int, mask: int, sid: str) -> bytes:
    body = struct.pack("<I", mask) + sid_bytes(sid)
    return struct.pack("<BBH", atype, 0, 4 + len(body)) + body


def sd(*aces: bytes, dacl: bool = True) -> bytes:
    acl = b"".join(aces)
    acl_hdr = struct.pack("<BBHHH", 2, 0, 8 + len(acl), len(aces), 0)
    control = ca.SE_SELF_RELATIVE | (ca.SE_DACL_PRESENT if dacl else 0)
    return struct.pack("<BBHIIII", 1, 0, control, 0, 0, 0, 20 if dacl else 0) + (
        acl_hdr + acl if dacl else b""
    )


ALLOW, DENY = ca.ACCESS_ALLOWED, ca.ACCESS_DENIED
FULL, READ = ca.CLUSAPI_READ_ACCESS | ca.CLUSAPI_CHANGE_ACCESS, ca.CLUSAPI_READ_ACCESS


# ------------------------------------------------------------------ pure
@pytest.mark.parametrize(
    ("desc", "excess", "notes"),
    [
        (sd(ace(ALLOW, FULL, ACCOUNT)), ["cluster full access"], []),
        (sd(ace(ALLOW, ca.GENERIC_ALL, ACCOUNT)), ["cluster full access"], []),
        (sd(ace(ALLOW, READ, ACCOUNT)), [], []),
        (sd(ace(ALLOW, READ, GROUP)), [], []),
        (
            sd(ace(ALLOW, FULL, GROUP), ace(ALLOW, READ, ACCOUNT)),
            [],
            ["cluster_access_via_group_unknown"],
        ),
        (
            sd(ace(ALLOW, FULL, ADMINS), ace(ALLOW, FULL, "S-1-5-18"), ace(ALLOW, READ, ACCOUNT)),
            [],
            [],
        ),
        (sd(ace(DENY, ca.CLUSAPI_CHANGE_ACCESS, ACCOUNT), ace(ALLOW, FULL, ACCOUNT)), [], []),
        (sd(dacl=False), [], []),
        (  # a service SID (NT SERVICE\\ClusSvc) and LOCAL / NETWORK SERVICE hold no accounts
            sd(
                ace(ALLOW, FULL, "S-1-5-80-1-2-3-4-5"),
                ace(ALLOW, FULL, "S-1-5-19"),
                ace(ALLOW, FULL, "S-1-5-20"),
                ace(ALLOW, FULL, "S-1-3-0"),
                ace(ALLOW, READ, ACCOUNT),
            ),
            [],
            [],
        ),
        (  # ...but a real group next to them still gets the note
            sd(ace(ALLOW, FULL, "S-1-5-80-1-2-3-4-5"), ace(ALLOW, FULL, GROUP)),
            [],
            ["cluster_access_via_group_unknown"],
        ),
    ],
    ids=[
        "direct-full",
        "generic-all",
        "read-only",
        "group-read",
        "group-full",
        "admins-system",
        "deny-wins",
        "no-dacl",
        "service-sids",
        "service-sid-and-group",
    ],
)
def test_vectors(desc: bytes, excess: list[str], notes: list[str]) -> None:
    aces = ca.parse(desc)
    assert ca.classify(aces, ACCOUNT) == (excess, notes)
    assert ca.parse(list(desc)) == aces  # the WS-Man byte array form
    assert ca.parse([str(b) for b in desc]) == aces


@pytest.mark.parametrize(
    "bad",
    [b"", b"\x01" * 10, sd(ace(ALLOW, FULL, ACCOUNT))[:-3], b"\x02" + sd(ace(ALLOW, FULL, ACCOUNT))[1:],
     struct.pack("<BBHIIII", 1, 0, 0x0004, 0, 0, 0, 20) + b"\x00" * 8, [1, 2, 300], ["x"]],
    ids=["empty", "short", "truncated", "revision", "not-self-relative", "not-bytes", "not-numbers"],
)  # fmt: skip
def test_malformed(bad: Any) -> None:
    with pytest.raises(ca.SdError):
        ca.parse(bad)


def test_sid_text_and_unknown_account() -> None:
    assert ca.sid_text(sid_bytes(ACCOUNT)) == (ACCOUNT, 8 + 4 * 5)
    assert ca.classify(ca.parse(sd(ace(ALLOW, FULL, ACCOUNT))), None) == (
        [],
        ["cluster_access_unknown"],
    )


# ------------------------------------------------------------------ through privileges.check
WMI_DENIED = _fault(
    "w:InternalError",
    "The WS-Management service cannot process the request.",
    _wsman_fault(2147749891, "Access denied"),
)
INVALID_NAMESPACE = _fault(
    "w:InternalError", "The WS-Management service cannot process the request.",
    '<p:MSFT_WmiError xmlns:p="http://schemas.microsoft.com/wbem/wsman/1/wmi/root/cimv2/MSFT_WmiError">'
    "<p:error_Code>2147749902</p:error_Code><p:Message>Invalid namespace </p:Message></p:MSFT_WmiError>",
)  # fmt: skip
REG = (
    '<p:CheckAccess_OUTPUT xmlns:p="http://schemas.microsoft.com/wbem/wsman/1/wmi/root/default/StdRegProv">'
    "<p:bGranted>false</p:bGranted><p:ReturnValue>0</p:ReturnValue></p:CheckAccess_OUTPUT>"
)


def _handler(profile: str, seen: list[str]) -> Any:
    def handle(action: str, what: str, _body: bytes) -> Any:
        seen.append(what)
        if action == "CheckAccess":
            return _reply(REG)
        if "FROM Win32_OperatingSystem" in what:
            return _items(
                {
                    "Caption": "Microsoft Windows Server 2022 Standard",
                    "Version": "10.0.20348",
                    "ProductType": "3",
                }
            )
        if "FROM Win32_Group " in what or what.endswith("FROM Win32_Group"):
            return _items()
        if "FROM Win32_Service" in what:  # the services probe of every WinRM check (§ 3.1)
            return _items({"Name": "ClusSvc", "StartMode": "Auto"})
        if "FROM Win32_UserAccount" in what:
            return _items({"Domain": "CORP", "Name": "svc-cluster", "SID": ACCOUNT})
        if "FROM MSCluster_Cluster" in what:
            if profile == "standalone":
                return 500, INVALID_NAMESPACE
            if profile == "no_cluster_access":
                return 500, WMI_DENIED
            if profile == "unreadable":
                return _items({"Name": "CLU01", "Security_Descriptor": None})
            grant = FULL if profile == "full_access" else READ
            desc = sd(ace(ALLOW, FULL, ADMINS), ace(ALLOW, grant, ACCOUNT))
            return _items({"Name": "CLU01", "Security_Descriptor": list(desc)})
        raise AssertionError(what)

    return handle


class _Sess(FakeSession):
    def account_secret(self) -> dict[str, Any]:
        return {"auth": "kerberos", "username": "CORP\\svc-cluster"}


@pytest.mark.parametrize(
    ("profile", "state", "excess", "notes"),
    [
        ("read_granted", "read_only", [], []),
        ("full_access", "excess", ["cluster full access"], []),
        ("no_cluster_access", "read_only", [], ["cluster_access_unknown"]),
        ("unreadable", "read_only", [], ["cluster_access_unknown"]),
        ("standalone", "read_only", [], []),
    ],
)
async def test_profiles(profile: str, state: str, excess: list[str], notes: list[str]) -> None:
    seen: list[str] = []
    s = _Sess(Endpoint(_handler(profile, seen)))
    rep = await privileges.check(s)
    assert (rep["state"], [e["privilege"] for e in rep["excess"]], rep["notes"]) == (
        state,
        excess,
        notes,
    )
    if state == "excess":
        assert rep["digest"] == privileges.digest(excess)
    # the SID: an exact Domain + Name filter, and only on a readable descriptor
    sid_q = [w for w in seen if "FROM Win32_UserAccount" in w]
    if profile in ("read_granted", "full_access"):
        assert sid_q == [
            'SELECT Domain, Name, SID FROM Win32_UserAccount WHERE Domain = "CORP" AND Name = "svc-cluster"'
        ]
    else:
        assert sid_q == []
