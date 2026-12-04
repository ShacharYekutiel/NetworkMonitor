"""[infra-S2] S2-15 (stretch) part 1: the pure `backed_by` matchers (architecture § IT.7.12a):
NAA decode table (the NetApp prefix, other vendors ignored, bad hex), IPv6 normalisation, host
names never matching, the longest segment-wise prefix (trailing `/`, ties → first by id +
ambiguous), the ≤ 32 prefix bound, the loader message helper."""

# ruff: noqa: E501
from __future__ import annotations

from typing import Any

import pytest

from netmon.infra.views import backed_by as bb


def _naa(serial: str) -> str:
    return "naa.600a0980" + serial.encode("ascii").hex()


@pytest.mark.parametrize(
    ("name", "want"),
    [
        (_naa("80Z7c+AbCdE1"), "80Z7c+AbCdE1"),
        (_naa("80Z7c+AbCdE1").upper().replace("NAA.", "naa."), "80Z7c+AbCdE1"),  # hex case
        ("naa.60000970000197900123533030304644", None),  # another vendor (EMC)
        ("naa.600a0980", None),  # no serial
        ("naa.600a0980" + "4" * 3, None),  # odd hex
        ("naa.600a0980zz", None),  # not hex
        ("naa.600a0980" + "0001", None),  # not printable
        ("t10.ATA_____disk", None),  # not an NAA id
        (None, None),
    ],
)
def test_naa_decode(name: Any, want: str | None) -> None:
    assert bb.naa_serial(name) == want


def test_naa_serials_order_dedup_and_cap() -> None:
    a, b = _naa("SERIAL-A"), _naa("SERIAL-B")
    other = "naa.60000970000197900123533030304644"
    assert bb.naa_serials(f"{other},{a},{b},{a}") == ["SERIAL-A", "SERIAL-B"]
    many = ",".join([other] * 16 + [a])  # beyond 16 extents: not read
    assert bb.naa_serials(many) == []
    assert bb.pick_vmfs(f"{a},{b}", {"SERIAL-B": [7], "SERIAL-A": [9, 4]}) == bb.Pick(4, True)
    assert bb.pick_vmfs(f"{other},{b}", {"SERIAL-B": [7]}) == bb.Pick(7, False)
    assert bb.pick_vmfs(other, {"SERIAL-B": [7]}) == bb.Pick(None, False)


@pytest.mark.parametrize(
    ("v", "want"),
    [
        ("10.0.0.5", "10.0.0.5"),
        ("2001:DB8:0:0::1", "2001:db8::1"),
        ("[2001:db8::1]", "2001:db8::1"),
        ("fe80::1%eth0", "fe80::1"),
        ("nas01.corp.example", None),  # a host name never matches (open question IT.7.13-7)
        ("", None),
        (None, None),
    ],
)
def test_normalise_address(v: Any, want: str | None) -> None:
    assert bb.normalise_address(v) == want


def test_path_prefixes_and_longest_junction() -> None:
    assert bb.path_prefixes("/vol/ds01/") == ["/vol/ds01", "/vol", "/"]
    assert bb.path_prefixes("/") == ["/"]
    assert bb.path_prefixes("vol/x") == [] and bb.path_prefixes(None) == []
    deep = "/" + "/".join(f"s{i}" for i in range(40))
    assert len(bb.path_prefixes(deep)) == bb.MAX_PREFIXES and bb.path_prefixes(deep)[0] == deep
    vols = [(10, "/"), (11, "/vol"), (12, "/vol/ds01/"), (13, "/vol/ds0")]
    assert bb.best_junction("/vol/ds01/sub", vols) == (12, False)  # segment-wise, not string prefix
    assert bb.best_junction("/vol/ds02", vols) == (11, False)
    assert bb.best_junction("/other", [(11, "/vol")]) == (None, False)
    assert bb.best_junction("/vol/ds01", [(30, "/vol/ds01"), (21, "/vol/ds01/")]) == (
        21,
        True,
    )  # tie
    assert bb.best_junction("/vol/x", [(1, None), (2, "relative")]) == (None, False)


def test_pick_first_and_loader_message() -> None:
    assert bb.pick_first([]) == bb.Pick(None, False)
    assert bb.pick_first([9, 3, 3]) == bb.Pick(3, True)
    assert bb.pick_first([5]) == bb.Pick(5, False)
    assert bb.source_problem("nfs", ["nas_host", "nas_path", "x"], "datastores") is None
    assert bb.source_problem("vmfs_naa", ["naa"], "datastores") is None
    assert bb.source_problem("smb", [], "datastores") == "unknown matcher: smb"
    assert (
        bb.source_problem("nfs", ["nas_host"], "datastores")
        == "backed_by nfs needs attributes nas_host, nas_path on set datastores"
    )
