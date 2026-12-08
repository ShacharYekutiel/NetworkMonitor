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


# ------------------------------------------------------------------ part 4: vSphere read_path
def test_read_path_through_a_list_of_data_objects() -> None:
    from types import SimpleNamespace as NS

    from netmon.infra.vsphere import attrs

    ext = [NS(diskName="naa.600a0980aa", partition=1), NS(diskName="naa.6000c29bb", partition=2)]
    vmfs = {"info": NS(vmfs=NS(extent=ext, name="ds"), nas=None)}
    assert attrs.read_path(vmfs, "info.vmfs.extent.diskName") == ["naa.600a0980aa", "naa.6000c29bb"]
    assert attrs.flatten(attrs.read_path(vmfs, "info.vmfs.extent.diskName")) == (
        "naa.600a0980aa,naa.6000c29bb"
    )
    # mappings, `[]` unchanged; scalars inside a list are never read through; ≤ 16 when flattened
    assert attrs.read_path({"a": [{"b": 1}, {"b": 2}]}, "a.b") == [1, 2]
    assert attrs.read_path({"a": [{"b": 1}, {"c": 2}]}, "a[].b") == [1]
    assert attrs.read_path({"a": ["text", 3, {"b": 4}]}, "a.b") == [4]
    assert attrs.read_path({"a": ["upper"]}, "a.upper") == []
    many = {"a": [{"b": f"n{i}"} for i in range(40)]}
    assert attrs.flatten(attrs.read_path(many, "a.b")) == ",".join(f"n{i}" for i in range(16))
    # a NAS datastore: no vmfs → null; the nas paths read as before
    nas = {"info": NS(nas=NS(remoteHost="10.0.0.5", remotePath="/vol/data"))}
    assert attrs.read_path(nas, "info.vmfs.extent.diskName") is None
    assert attrs.read_path(nas, "info.nas.remoteHost") == "10.0.0.5"
    # the deny-list still applies to every segment, through a list as well
    secret = {"a": [{"password": "hunter2"}], "b": [{"c": [{"secretX": "hunter2"}]}]}
    assert attrs.read_path(secret, "a.password") is None
    assert attrs.read_path(secret, "b.c.secretX") is None
    # the end of the path being a list keeps returning the list itself (as before)
    assert attrs.read_path({"a": {"b": [1, 2]}}, "a.b") == [1, 2]


# ------------------------------------------------------------------ part 4: the two templates
def _shipped(tid: str, before: bool = False, file: str | None = None) -> dict[str, Any]:
    from pathlib import Path

    import yaml

    from netmon.templates import library, schema2

    sub = {"vmware_vcenter": "vmware", "netapp_ontap": "netapp"}[tid]
    if before or file:  # kept as fixtures: CI clones are shallow and history is rewritten at merge
        f = (
            Path(__file__).resolve().parent
            / "fixtures/templates_infra/previous"
            / (file or BEFORE[tid])
        )
    else:
        f = (
            Path(__file__).resolve().parents[2]
            / f"backend/netmon/templates/library/{sub}/{tid}.yaml"
        )
    text = f.read_text(encoding="utf-8")
    return library.validate_template(
        yaml.safe_load(text), tid, schema2.LoadContext(source="shipped")
    )


# the versions shipped before S2-15 part 4 (taken from ea323cf)
BEFORE = {"vmware_vcenter": "vmware_vcenter-v2.yaml", "netapp_ontap": "netapp_ontap-v1.yaml"}
# the version S2-15 part 4 shipped, where a later bump replaced it (netapp_ontap v2: 8bba9c94;
# v3 = the owner's 9.12.1P5 round, takeover_check variants)
AFTER = {"netapp_ontap": "netapp_ontap-v2.yaml"}


def test_vcenter_datastores_backing() -> None:
    t = _shipped("vmware_vcenter")
    assert t["version"] == 3
    q = next(x for x in t["queries"] if x["id"] == "datastores")["variants"][0]["fields"]["fields"]
    assert (q["nas_host"], q["nas_path"], q["naa"]) == (
        "info.nas.remoteHost",
        "info.nas.remotePath",
        "info.vmfs.extent.diskName",
    )
    s = next(x for x in t["instance_sets"] if x["id"] == "datastores")
    assert s["attributes"][-3:] == ["nas_host", "nas_path", "naa"] and len(s["attributes"]) == 8
    views = {v["id"]: v for v in t["views"]}
    assert views["datastores"]["backed_by"] == {"template": "netapp_ontap", "match": "nfs"}
    assert views["datastores_vmfs"]["backed_by"] == {
        "template": "netapp_ontap",
        "match": "vmfs_naa",
    }
    cols = {c["field"]: c for c in views["datastores"]["columns"]}
    assert cols["attr.nas_host"]["address"] is True  # the source host is an address column
    assert {"backed_by.label", "backed_by.device", "backed_by.status"} <= set(cols)
    assert "backed_by" not in views["hosts"]


def test_ontap_volumes_junction_path() -> None:
    t = _shipped("netapp_ontap")
    assert t["version"] >= 2
    q = next(x for x in t["queries"] if x["id"] == "volumes")
    for v in q["variants"]:
        assert "nas.path" in v["fields"]["select"]
        assert {"field": "junction_path", "json_pointer": "/nas/path"} in v["fields"]["extract"]
    sets = {s["id"]: s for s in t["instance_sets"]}
    assert sets["volumes"]["attributes"][-1] == "junction_path"
    # what the matchers read by fixed names exists in the target
    assert {"address", "svm"} <= set(sets["lifs"]["attributes"])
    assert {"svm", "junction_path"} <= set(sets["volumes"]["attributes"])
    assert "serial" in sets["luns"]["attributes"]


@pytest.mark.parametrize("tid", ["vmware_vcenter", "netapp_ontap"])
def test_upgrade_preview_only_adds(tid: str) -> None:
    """The binding upgrade of both bumps adds and changes nothing else: no query, sensor, set,
    view or param removed, nothing unfed, no threshold changed; every changed query, set and
    view of the old snapshot is kept whole in the new one (superset)."""
    from types import SimpleNamespace

    from netmon.infra.bindings import resolve, upgrade

    old, new = _shipped(tid, before=True), _shipped(tid, file=AFTER.get(tid))
    assert new["version"] == old["version"] + 1
    params = {p["key"]: p.get("default") for p in old["params"]}
    b = SimpleNamespace(
        id=1,
        resolved=resolve.resolve(old, params),
        params=params,
        template_version=old["version"],
        upgrade=None,
    )
    pv, snap = upgrade.preview(b, [], new)
    assert pv["sensors_unfed"] == [] and pv["thresholds_changed"] == []
    assert pv["params_added"] == [] and pv["params_removed"] == [] and pv["params_changed"] == []
    assert all(q["change"] != "removed" for q in pv["queries_changed"])
    assert pv["sensors_added"] == [] and pv["sets_added"] == [] and pv["dashboards_changed"] == []
    for section in ("queries", "instance_sets", "views", "dashboards", "rollups", "sensors"):
        before = {x["id"]: x for x in b.resolved.get(section) or []}
        after = {x["id"]: x for x in snap.get(section) or []}
        assert set(before) <= set(after), section
        for k, v in before.items():
            assert upgrade.superset(v, after[k]), (section, k)
    if tid == "vmware_vcenter":
        assert pv["queries_changed"] == [{"id": "datastores", "change": "changed"}]
        assert pv["sets_changed"] == ["datastores"]
        assert pv["views_changed"] == ["datastores_vmfs", "datastores"]
    else:
        assert pv["queries_changed"] == [{"id": "volumes", "change": "changed"}]
        assert pv["sets_changed"] == ["volumes"] and pv["views_changed"] == []


# ------------------------------------------------------------------ [infra-S6] S6-05 Exchange
def test_exchange_matchers_declared() -> None:
    from netmon.infra.views import backed_by as bb

    assert bb.MATCHERS["exchange_db_mount"] == ("mounted_on",)
    assert bb.MATCHERS["exchange_queue"] == () and bb.MATCHERS["dag_cluster"] == ()
    assert bb.source_problem("exchange_db_mount", ["owning"], "databases") == (
        "backed_by exchange_db_mount needs attributes mounted_on on set databases"
    )
    assert bb.source_problem("dag_cluster", [], "dags") is None


def test_pick_db_mount() -> None:
    from netmon.infra.views import backed_by as bb

    cands = [
        (7, "EX02", "DB01"),
        (3, "ex01.example.test", "db01"),  # the same server by its DNS name, any case
        (5, "EX01", "DB 02"),
    ]
    assert bb.pick_db_mount("DB01", "EX01", cands) == bb.Pick(3, False)
    assert bb.pick_db_mount("db 02", "ex01.example.test.", cands) == bb.Pick(5, False)
    assert bb.pick_db_mount("DB01", "EX03", cands) == bb.Pick(None, False)
    assert bb.pick_db_mount("DB01", None, cands) == bb.Pick(None, False)
    assert bb.pick_db_mount("", "EX01", cands) == bb.Pick(None, False)
    dup = [*cands, (2, "EX01", "DB01")]
    assert bb.pick_db_mount("DB01", "EX01", dup) == bb.Pick(2, True)


def test_pick_server_and_dag_cluster() -> None:
    from netmon.infra.views import backed_by as bb

    assert bb.pick_server("ex02.example.test", [(4, "EX01"), (9, "EX02")]) == bb.Pick(9, False)
    assert bb.pick_server(None, [(4, "EX01")]) == bb.Pick(None, False)
    clusters = [(11, "DAG-SE"), (12, "CLU-SQL"), (13, "dag-se.example.test")]
    assert bb.pick_dag_cluster("DAG-SE", clusters) == bb.Pick(11, True)
    assert bb.pick_dag_cluster("DAG-19", clusters) == bb.Pick(None, False)  # IP-less DAG
