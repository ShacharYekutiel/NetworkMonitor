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


# ------------------------------------------------------------------ part 2: the loader key
# data-model § [infra-S2] Schema-2 additions `views[].backed_by`
from tests.schema2_cases import BASE, error_of, load, mut  # noqa: E402


def _nas_base() -> dict[str, Any]:
    """BASE whose `items` set declares the nfs and vmfs_naa source attributes."""
    d = mut({})
    q = d["queries"][1]["variants"]
    for v in q:
        v["extract"] += [
            {"field": "nas_host", "json_pointer": "/h"},
            {"field": "nas_path", "json_pointer": "/p"},
            {"field": "naa", "json_pointer": "/n"},
        ]
    d["instance_sets"][0]["attributes"] += ["nas_host", "nas_path", "naa"]
    return d


def _bb_view(**kw: Any) -> dict[str, Any]:
    v: dict[str, Any] = {
        "id": "items",
        "title": {"en": "Items", "he": "Items (he)"},
        "set": "items",
        "backed_by": {"template": "netapp_ontap", "match": "nfs"},
        "columns": [
            {"field": "label", "title": {"en": "Name", "he": "x"}},
            {"field": "attr.nas_host", "title": {"en": "Host", "he": "x"}, "address": True},
            {"field": "backed_by.label", "title": {"en": "Volume", "he": "x"}},
            {"field": "backed_by.device", "title": {"en": "Cluster", "he": "x"}},
            {"field": "backed_by.status", "title": {"en": "Status", "he": "x"}},
            {"field": "backed_by.attr.svm", "title": {"en": "SVM", "he": "x"}},
        ],
    }
    v.update(kw)
    return {k: x for k, x in v.items() if x is not None}


def test_loader_backed_by_normalised_only_when_declared() -> None:
    d = _nas_base()
    d["views"] = [_bb_view()]
    v = load(d)["views"][0]
    assert v["backed_by"] == {"template": "netapp_ontap", "match": "nfs"}
    assert [c["field"] for c in v["columns"]][2:] == [
        "backed_by.label",
        "backed_by.device",
        "backed_by.status",
        "backed_by.attr.svm",
    ]
    assert "backed_by" not in load(mut({}))["views"][0]  # existing digests unchanged
    assert "backed_by" not in load(BASE)["views"][0]


def test_loader_backed_by_vmfs_and_lookup_coexist() -> None:
    d = _nas_base()
    d["views"] = [
        _bb_view(
            backed_by={"template": "netapp_ontap", "match": "vmfs_naa"},
            lookup={"set": "others", "key": "state", "on": "key"},
            default_sort=[{"field": "label"}],
            card_fields=["backed_by.label"],
        )
    ]
    v = load(d)["views"][0]
    assert v["backed_by"]["match"] == "vmfs_naa" and v["lookup"]["set"] == "others"
    assert v["card_fields"] == ["backed_by.label"]


@pytest.mark.parametrize(
    ("name", "view", "path", "message"),
    [
        (
            "unknown_matcher",
            _bb_view(backed_by={"template": "netapp_ontap", "match": "iscsi"}),
            "views[0].backed_by.match",
            "unknown matcher: iscsi",
        ),
        (
            "matcher_not_text",
            _bb_view(backed_by={"template": "netapp_ontap", "match": ["nfs"]}),
            "views[0].backed_by.match",
            "unknown matcher: ['nfs']",
        ),
        (
            "bad_template_id",
            _bb_view(backed_by={"template": "Net App", "match": "nfs"}),
            "views[0].backed_by.template",
            "invalid value: id must match ^[a-z][a-z0-9_]{1,31}$",
        ),
        (
            "missing_match",
            _bb_view(backed_by={"template": "netapp_ontap"}),
            "views[0].backed_by",
            None,
        ),
        (
            "extra_key",
            _bb_view(backed_by={"template": "netapp_ontap", "match": "nfs", "x": 1}),
            "views[0].backed_by",
            None,
        ),
        (
            "not_a_mapping",
            _bb_view(backed_by="netapp_ontap"),
            "views[0].backed_by",
            None,
        ),
    ],
)
def test_loader_backed_by_errors(
    name: str, view: dict[str, Any], path: str, message: str | None
) -> None:
    d = _nas_base()
    d["views"] = [view]
    got = error_of(d)
    assert got[0] == path, name
    if message is not None:
        assert got[1] == message, name


def test_loader_backed_by_needs_the_source_attributes() -> None:
    d = mut({})  # `items` declares neither nas_host / nas_path nor naa
    d["views"] = [_bb_view(columns=[{"field": "label", "title": {"en": "N", "he": "x"}}])]
    assert error_of(d) == (
        "views[0].backed_by",
        "backed_by nfs needs attributes nas_host, nas_path on set items",
    )
    d["views"][0]["backed_by"]["match"] = "vmfs_naa"
    assert error_of(d) == (
        "views[0].backed_by",
        "backed_by vmfs_naa needs attributes naa on set items",
    )


@pytest.mark.parametrize(
    "fld", ["backed_by.label", "backed_by.device", "backed_by.status", "backed_by.attr.svm"]
)
def test_loader_backed_by_fields_need_the_key(fld: str) -> None:
    d = _nas_base()
    d["views"] = [
        _bb_view(backed_by=None, columns=[{"field": fld, "title": {"en": "N", "he": "x"}}])
    ]
    assert error_of(d) == ("views[0].columns[0].field", f"unknown field: {fld}")


@pytest.mark.parametrize("fld", ["backed_by.nope", "backed_by.attr.", "backed_by.attr.Bad-Name"])
def test_loader_backed_by_unknown_fields(fld: str) -> None:
    d = _nas_base()
    d["views"] = [_bb_view(columns=[{"field": fld, "title": {"en": "N", "he": "x"}}])]
    assert error_of(d) == ("views[0].columns[0].field", f"unknown field: {fld}")


@pytest.mark.parametrize("fld", ["backed_by.label", "backed_by.attr.svm"])
def test_loader_backed_by_fields_cannot_be_sorted_on(fld: str) -> None:
    d = _nas_base()
    d["views"] = [_bb_view(default_sort=[{"field": "label"}, {"field": fld, "dir": "desc"}])]
    assert error_of(d) == (
        "views[0].default_sort[1].field",
        "backed_by fields cannot be sorted on",
    )


def test_loader_backed_by_refused_on_object_views() -> None:
    from tests.test_infra_object_views import _view, _vs

    d = _vs(views=[_view(backed_by={"template": "netapp_ontap", "match": "vmfs_naa"})])
    assert error_of(d, "shipped") == (
        "views[0].backed_by",
        "backed_by is not allowed on object views",
    )
