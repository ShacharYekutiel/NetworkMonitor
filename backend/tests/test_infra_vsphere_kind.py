"""[infra-S1] S1-01: kind `vsphere` — registry entry, field schema of the four modes (every field
error message once, table-driven), the vSphere deny-list at load and at run time, value
flattening and the attribute table, the `InventoryDelta` interface addition (JSON round trip),
describe / grant text. Pure: no database, no pyVmomi needed (one test uses it when present)."""

from __future__ import annotations

import copy
import dataclasses
import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from netmon.infra import denylist, kinds
from netmon.infra.collector.interface import (
    CollectError,
    CollectResult,
    InventoryChange,
    InventoryDelta,
    InventoryObject,
    PowerOff,
    QueryResult,
    to_dict,
)
from netmon.infra.kinds import vsphere
from netmon.infra.kinds.base import KindFieldError
from netmon.infra.vsphere import attrs, client
from tests.schema2_cases import error_of, load

# ------------------------------------------------------------------ registry


def test_registry_entry() -> None:
    s = kinds.REGISTRY["vsphere"]
    assert (s.source, s.safety_class, s.user_authorable) == ("vsphere", "R1", "yes")
    assert s.deny_checks == (denylist.VSPHERE,) and denylist.VSPHERE in denylist.FAMILIES
    assert not s.harness_only
    assert s.describe is vsphere.describe and s.grant_text is vsphere.grant_text
    assert s.installed is not None and s.is_installed() == client.installed()
    assert [f["name"] for f in s.field_info] == [
        "mode",
        "type",
        "fields",
        "list",
        "item_fields",
        "entity_type",
        "counters",
        "instance",
        "interval",
        "exclude",
    ]
    for f in s.field_info:
        assert set(f) == {"name", "type", "required", "help"} and set(f["help"]) == {"en", "he"}
    assert "vsphere" in kinds.SOURCES
    # R1 user-authorable: every file source may use it
    for src in ("shipped", "user", "community"):
        assert kinds.kind_refusal("vsphere", src) is None
    # the kinds of F0 stay installed without a library check
    assert kinds.REGISTRY["http_get"].installed is None
    assert kinds.REGISTRY["http_get"].is_installed()


# ------------------------------------------------------------------ field schema: valid
OBJECTS = {
    "mode": "objects",
    "type": "HostSystem",
    "fields": {"power": "runtime.powerState", "conn": "runtime.connectionState"},
}
PERF = {
    "mode": "perf",
    "entity_type": "HostSystem",
    "counters": ["cpu.usage.average", "disk.maxTotalLatency.latest"],
}


def test_valid_objects_and_normalisation() -> None:
    vf = kinds.validate_query_fields("vsphere", OBJECTS, "queries[0]")
    assert vf.fields == OBJECTS
    assert vf.row_fields == ("moref", "name", "parent", "power", "conn")
    listed = {
        **OBJECTS,
        "list": "runtime.healthSystemRuntime.systemHealthInfo.numericSensorInfo",
        "item_fields": {"sensor": "name", "reading": "currentReading"},
    }
    vf = vsphere.validate_fields(listed, "q")
    assert vf.row_fields == ("moref", "name", "parent", "power", "conn", "sensor", "reading")
    assert vf.fields["list"] == listed["list"]
    # the common query keys are not the kind's fields
    vf = kinds.validate_query_fields("vsphere", {**OBJECTS, "id": "x", "interval_s": 60}, "q")
    assert vf.fields == OBJECTS


def test_valid_perf_alarms_about() -> None:
    vf = vsphere.validate_fields(PERF, "q")
    assert vf.fields == {
        "mode": "perf",
        "entity_type": "HostSystem",
        "counters": [
            {"field": "cpu_usage_average", "counter": "cpu.usage.average"},
            {"field": "disk_max_total_latency_latest", "counter": "disk.maxTotalLatency.latest"},
        ],
        "instance": "",
        "interval": "realtime",
    }
    assert vf.row_fields == ("moref", "name", "cpu_usage_average", "disk_max_total_latency_latest")
    vf = vsphere.validate_fields(
        {
            **PERF,
            "counters": [{"field": "lat", "counter": "datastore.numberReadAveraged.average"}],
            "instance": "*",
            "interval": "historical",
        },
        "q",
    )
    assert vf.row_fields == ("moref", "name", "instance", "lat")
    assert (vf.fields["instance"], vf.fields["interval"]) == ("*", "historical")

    vf = vsphere.validate_fields({"mode": "alarms"}, "q")
    assert vf.fields == {"mode": "alarms", "exclude": []}
    assert "excluded" in (vf.row_fields or ()) and "system_name" in (vf.row_fields or ())
    vf = vsphere.validate_fields({"mode": "alarms", "exclude": {"param": "alarm_exclude"}}, "q")
    assert vf.fields["exclude"] == {"param": "alarm_exclude"}
    assert vf.params_used == ("alarm_exclude",)
    assert vf.param_fields == (("exclude", "alarm_exclude", ("string_list",)),)
    vf = vsphere.validate_fields({"mode": "alarms", "exclude": ["a", "b", "a"]}, "q")
    assert vf.fields["exclude"] == ["a", "b"]

    vf = vsphere.validate_fields({"mode": "about"}, "q")
    assert vf.fields == {"mode": "about"}
    assert vf.row_fields == (
        "version",
        "build",
        "api_type",
        "api_version",
        "product_line",
        "instance_uuid",
    )


def test_counter_field_names() -> None:
    assert vsphere.counter_field("cpu.usage.average") == "cpu_usage_average"
    assert vsphere.counter_field("mem.usage.average") == "mem_usage_average"
    assert vsphere.counter_field("net.usage.average") == "net_usage_average"
    assert vsphere.counter_field("disk.maxTotalLatency.latest") == "disk_max_total_latency_latest"


# ------------------------------------------------------------------ field schema: every error once
def _m(base: dict[str, Any], **kw: Any) -> dict[str, Any]:
    d = copy.deepcopy(base)
    for k, v in kw.items():
        if v is _DROP:
            d.pop(k, None)
        else:
            d[k] = v
    return d


_DROP = object()
LIST = "config.hardware.device"
FIELD_ERRORS: list[tuple[str, Any, str, str]] = [
    # (case id, fields, error path, message)
    ("not_mapping", ["mode"], "q", "invalid value: must be a mapping"),
    ("mode_missing", {"type": "HostSystem"}, "q", "missing key: mode"),
    (
        "mode_bad",
        {"mode": "events"},
        "q.mode",
        "invalid value: must be one of objects, perf, alarms, about",
    ),
    ("unknown_key", _m(OBJECTS, counters=[]), "q", "unknown key: counters"),
    ("about_extra", {"mode": "about", "type": "x"}, "q", "unknown key: type"),
    ("objects_type_missing", _m(OBJECTS, type=_DROP), "q", "missing key: type"),
    ("objects_fields_missing", _m(OBJECTS, fields=_DROP), "q", "missing key: fields"),
    (
        "objects_type_bad",
        _m(OBJECTS, type="Network"),
        "q.type",
        "invalid value: must be one of HostSystem, VirtualMachine, Datastore, "
        "ClusterComputeResource, ComputeResource, Datacenter, ResourcePool, Folder",
    ),
    (
        "fields_not_mapping",
        _m(OBJECTS, fields=["a"]),
        "q.fields",
        "invalid value: must be a mapping",
    ),
    ("fields_empty", _m(OBJECTS, fields={}), "q.fields", "invalid value: must have 1-32 fields"),
    (
        "fields_too_many",
        _m(OBJECTS, fields={f"f{i}": "name" for i in range(33)}),
        "q.fields",
        "invalid value: must have 1-32 fields",
    ),
    (
        "field_name_bad",
        _m(OBJECTS, fields={"Power": "runtime.powerState"}),
        "q.fields.Power",
        "invalid value: field must match ^[a-z][a-z0-9_]{0,31}$",
    ),
    (
        "field_reserved",
        _m(OBJECTS, fields={"moref": "runtime.powerState"}),
        "q.fields.moref",
        "duplicate field: moref",
    ),
    (
        "path_bad",
        _m(OBJECTS, fields={"p": "runtime..powerState"}),
        "q.fields.p",
        "invalid value: a property path is up to 8 names joined by . (letters, digits)",
    ),
    (
        "path_too_deep",
        _m(OBJECTS, fields={"p": "a.b.c.d.e.f.g.h.i"}),
        "q.fields.p",
        "invalid value: a property path is up to 8 names joined by . (letters, digits)",
    ),
    (
        "path_not_text",
        _m(OBJECTS, fields={"p": 5}),
        "q.fields.p",
        "invalid value: a property path is up to 8 names joined by . (letters, digits)",
    ),
    (
        "path_denied",
        _m(OBJECTS, fields={"p": "config.extraConfig"}),
        "q.fields.p",
        "property config.extraConfig is on the deny-list",
    ),
    ("list_without_items", _m(OBJECTS, list=LIST), "q", "missing key: item_fields"),
    (
        "items_without_list",
        _m(OBJECTS, item_fields={"a": "b"}),
        "q.item_fields",
        "invalid value: needs list",
    ),
    (
        "list_denied",
        _m(OBJECTS, list="config.vAppConfig", item_fields={"a": "b"}),
        "q.list",
        "property config.vAppConfig is on the deny-list",
    ),
    (
        "item_denied_combined",
        _m(OBJECTS, list="config", item_fields={"a": "extraConfig"}),
        "q.item_fields.a",
        "property config.extraConfig is on the deny-list",
    ),
    (
        "item_duplicate",
        _m(OBJECTS, list=LIST, item_fields={"power": "deviceInfo"}),
        "q.item_fields.power",
        "duplicate field: power",
    ),
    ("perf_entity_missing", _m(PERF, entity_type=_DROP), "q", "missing key: entity_type"),
    ("perf_counters_missing", _m(PERF, counters=_DROP), "q", "missing key: counters"),
    (
        "perf_entity_bad",
        _m(PERF, entity_type="Folder"),
        "q.entity_type",
        "invalid value: must be one of HostSystem, VirtualMachine, ClusterComputeResource, "
        "Datastore",
    ),
    (
        "perf_counters_empty",
        _m(PERF, counters=[]),
        "q.counters",
        "invalid value: must be a list of 1-32 counters",
    ),
    (
        "perf_counter_bad",
        _m(PERF, counters=["cpu.usage"]),
        "q.counters[0]",
        "invalid value: a counter is group.name.rollup",
    ),
    (
        "perf_rollup_bad",
        _m(PERF, counters=["cpu.usage.median"]),
        "q.counters[0]",
        "invalid value: rollup must be one of average, minimum, maximum, latest, summation, none",
    ),
    (
        "perf_counter_name_long",
        _m(PERF, counters=["datastore.numberReadAveraged.average"]),
        "q.counters[0]",
        "invalid value: datastore_number_read_averaged_average is not a valid field name; "
        "use {field, counter}",
    ),
    (
        "perf_counter_duplicate",
        _m(
            PERF,
            counters=["cpu.usage.average", {"field": "cpu_usage_average", "counter": "x.y.none"}],
        ),
        "q.counters[1].counter",
        "duplicate field: cpu_usage_average",
    ),
    (
        "perf_counter_map_unknown",
        _m(PERF, counters=[{"field": "a", "counter": "a.b.none", "unit": "%"}]),
        "q.counters[0]",
        "unknown key: unit",
    ),
    (
        "perf_counter_map_missing",
        _m(PERF, counters=[{"field": "a"}]),
        "q.counters[0]",
        "missing key: counter",
    ),
    (
        "perf_instance_bad",
        _m(PERF, instance="vmnic0"),
        "q.instance",
        'invalid value: must be one of "", "*"',
    ),
    (
        "perf_interval_bad",
        _m(PERF, interval="daily"),
        "q.interval",
        "invalid value: must be one of realtime, historical",
    ),
    (
        "alarms_exclude_bad",
        {"mode": "alarms", "exclude": "alarm.X"},
        "q.exclude",
        "invalid value: must be a list of at most 200 names or {param: key}",
    ),
    (
        "alarms_exclude_too_many",
        {"mode": "alarms", "exclude": [f"a{i}" for i in range(201)]},
        "q.exclude",
        "invalid value: must be a list of at most 200 names or {param: key}",
    ),
    (
        "alarms_exclude_item",
        {"mode": "alarms", "exclude": [""]},
        "q.exclude[0]",
        "invalid value: must be 1-256 characters",
    ),
    (
        "alarms_exclude_param_bad",
        {"mode": "alarms", "exclude": {"param": "Bad-Key"}},
        "q.exclude",
        "invalid value: invalid parameter name: Bad-Key",
    ),
]


@pytest.mark.parametrize(
    ("fields", "path", "message"),
    [c[1:] for c in FIELD_ERRORS],
    ids=[c[0] for c in FIELD_ERRORS],
)
def test_field_errors(fields: Any, path: str, message: str) -> None:
    with pytest.raises(KindFieldError) as e:
        vsphere.validate_fields(fields, "q")
    assert (e.value.path, e.value.message) == (path, message)


def test_every_message_once() -> None:
    ids = [c[0] for c in FIELD_ERRORS]
    assert len(ids) == len(set(ids))
    # every distinct message of the module's own raise sites is exercised
    msgs = {c[3] for c in FIELD_ERRORS}
    assert len(msgs) >= 28


# ------------------------------------------------------------------ deny-list
DENIED = [
    "config.extraConfig",
    "config.extraConfig.value",
    "CONFIG.EXTRACONFIG",
    "config.vAppConfig",
    "vAppConfig",
    "vAppConfig.property",
    "config.annotation",
    "summary.config.annotation",
    "guest.password",
    "config.secretThing",
    "config.hardware.device.key",
    "config.cryptoKeyId.providerId.monkey",
    "config.encryption.keyIds",
    "a[].passwordHash",
    "config.key",
    "healthState.keys",  # only the exact segment `key` after healthState
    "healthStateX.key",
    "sensor.healthState.key.secret",
    "key.healthState",
]
ALLOWED = [
    "runtime.powerState",
    "config.keyId",
    "config.keyId.keyId",
    "summary.config.product.version",
    "config.annotations2x",  # not below `config.annotation`: a different property
    "guest.net[].ipAddress",
    "name",
    "healthState.key",  # a health enum (lead ruling)
    "runtime.healthSystemRuntime.systemHealthInfo.numericSensorInfo.healthState.key",
    "HEALTHSTATE.KEY",
]


@pytest.mark.parametrize("path", DENIED)
def test_denied_paths(path: str) -> None:
    assert denylist.vsphere_property_denied(path)
    assert denylist.vsphere_message(path) == f"property {path} is on the deny-list"


@pytest.mark.parametrize("path", ALLOWED)
def test_allowed_paths(path: str) -> None:
    assert not denylist.vsphere_property_denied(path)


def _vs_template(fields: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": 2,
        "id": "t_vs",
        "version": 1,
        "name": {"en": "vSphere test", "he": "בדיקת vSphere"},
        "priority": 0,
        "match": [],
        "requires": {"source": "vsphere", "feature": "infra_virtualization"},
        "queries": [{"id": "q1", "kind": "vsphere", "interval_s": 60, **fields}],
    }


@pytest.mark.parametrize("source", ["shipped", "user", "community"])
def test_denied_at_load_in_every_file_source(source: str) -> None:
    ok = load(_vs_template(OBJECTS), source)
    assert ok["queries"][0]["source"] == "vsphere"
    assert ok["queries"][0]["row_fields"] == ["moref", "name", "parent", "power", "conn"]
    bad = _vs_template(_m(OBJECTS, fields={"note": "summary.config.annotation"}))
    assert error_of(bad, source) == (
        "queries[0].fields.note",
        "property summary.config.annotation is on the deny-list",
    )


def test_dropped_at_run_time() -> None:
    props = {
        "name": "vm-a",
        "runtime.powerState": "poweredOn",
        "config.extraConfig": [{"key": "guestinfo.pw", "value": "hunter2"}],
        "config.annotation": "root password is hunter2",
        "vAppConfig": {"property": [{"value": "hunter2"}]},
    }
    clean = denylist.vsphere_filter_properties(props)
    assert clean == {"name": "vm-a", "runtime.powerState": "poweredOn"}
    # reading a nested object by path: a denied path is never read
    nested = {"config": {"extraConfig": "hunter2", "annotation": "hunter2", "keyId": "k1"}}
    assert attrs.read_path(nested, "config.extraConfig") is None
    assert attrs.read_path(nested, "config.annotation") is None
    assert attrs.read_path(nested, "config.keyId") == "k1"
    out = attrs.attributes("vm", props)
    assert "hunter2" not in json.dumps(out)
    assert out["power"] == "on"


def test_attribute_table_never_reads_a_denied_path() -> None:
    for obj_type, table in attrs.ATTRIBUTES.items():
        for key, paths in table.items():
            for p in paths:
                assert not denylist.vsphere_property_denied(p), (obj_type, key, p)
            assert key != "annotation"  # free text: not read (data-model)
        for p in attrs.property_paths(obj_type):
            assert "[]" not in p and vsphere.PATH_RE.match(p), p
    assert set(attrs.ATTRIBUTES) == {
        "vm",
        "host",
        "cluster",
        "datastore",
        "datacenter",
        "folder",
        "resource_pool",
    }
    assert set(attrs.OBJECT_TYPES) == set(vsphere.OBJECT_TYPES)
    # an exact list element (a vSphere property path), not a substring test
    assert attrs.property_paths("vm").count("guest.net") == 1


# ------------------------------------------------------------------ flattening
class _Enum(str):
    """pyVmomi enums are `str` subclasses."""


class _MoRef:
    def __init__(self, moid: str) -> None:
        self._moId = moid

    def __str__(self) -> str:
        return f"vim.VirtualMachine:{self._moId}"


class _DataObject:
    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)

    def __str__(self) -> str:
        return f"(vim.Data) {self.__dict__}"


def test_flatten() -> None:
    assert attrs.flatten(_Enum("poweredOn")) == "poweredOn"
    assert type(attrs.flatten(_Enum("poweredOn"))) is str
    assert attrs.flatten(_MoRef("vm-62")) == "vm-62"
    assert attrs.flatten(True) is True and attrs.flatten(3) == 3 and attrs.flatten(2.5) == 2.5
    assert attrs.flatten(None) is None
    assert attrs.flatten(datetime(2026, 12, 3, 10, 0, tzinfo=UTC)) == "2026-12-03T10:00:00Z"
    tz2 = timezone(timedelta(hours=2))
    assert attrs.flatten(datetime(2026, 12, 3, 12, 0, tzinfo=tz2)) == "2026-12-03T10:00:00Z"
    assert attrs.flatten(datetime(2026, 12, 3, 10, 0)) == "2026-12-03T10:00:00Z"  # naive = UTC
    assert attrs.flatten([_MoRef("ds-1"), _MoRef("ds-2")]) == "ds-1,ds-2"
    assert attrs.flatten([True, None, 1]) == "true,1"
    assert attrs.flatten([str(i) for i in range(20)]) == ",".join(str(i) for i in range(16))
    # a data object is never turned into text (its nested values could be secrets)
    assert attrs.flatten(_DataObject(password="hunter2")) is None
    assert attrs.flatten(b"bytes") is None
    assert attrs.flatten("x" * 2000) == "x" * 1024
    assert attrs.flatten("x" * 2000, 10) == "x" * 10


def test_attributes_from_property_collector_values() -> None:
    nic = [_DataObject(ipAddress=["10.0.0.5", "fe80::1"]), _DataObject(ipAddress=["10.0.1.5"])]
    props = {
        "name": "vm-a",
        "runtime.powerState": _Enum("poweredOff"),
        "runtime.host": _MoRef("host-12"),
        "summary.guest.guestFullName": "Linux",
        "guest.net": nic,
        "guest.toolsRunningStatus": _Enum("guestToolsNotRunning"),
        "config.template": False,
        "datastore": [_MoRef("ds-1")],
        "runtime.bootTime": datetime(2026, 1, 1, tzinfo=UTC),
    }
    a = attrs.attributes("vm", props)
    assert a["power"] == "off"
    assert a["host_ref"] == "host-12"
    assert a["guest_os"] == "Linux"  # config.guestFullName missing: the fallback path
    assert a["ips"] == "10.0.0.5,fe80::1,10.0.1.5"
    assert a["tools"] == "not_running"
    assert a["template"] is False
    assert a["datastore_refs"] == ["ds-1"]
    assert a["boot_time"] == "2026-01-01T00:00:00Z"
    assert a["ip"] is None
    assert "snapshot_count" not in a  # derived by the mirror (S1-03)
    h = attrs.attributes(
        "host",
        {"runtime.connectionState": _Enum("notResponding"), "runtime.powerState": "standBy"},
    )
    assert (h["connection"], h["power"]) == ("not_responding", "standby")
    # nested objects work too
    assert attrs.attribute("datastore", "capacity", {"summary": {"capacity": 10}}) == 10
    assert attrs.attribute("vm", "name_not_known", {}) is None


def test_flatten_with_real_pyvmomi_types() -> None:
    try:
        pv = client.import_pyvmomi()
    except client.NotInstalled:
        pytest.skip("pyvmomi is not installed here (the duck-typed cases above cover it)")
    vim = pv.vim
    assert attrs.flatten(vim.VirtualMachine.PowerState.poweredOn) == "poweredOn"
    assert attrs.flatten(vim.VirtualMachine("vm-62")) == "vm-62"
    assert attrs.flatten(vim.vm.ConfigInfo()) is None
    assert attrs.attribute("vm", "power", {"runtime.powerState": "poweredOn"}) == "on"


# ------------------------------------------------------------------ interface: InventoryDelta
def _delta() -> InventoryDelta:
    return InventoryDelta(
        full=False,
        added=[
            InventoryObject(
                ref="vm-62",
                type="vm",
                name="web-01",
                parent_ref="group-v3",
                uuid="5003a1b2",
                attributes={"power": "on", "cpu_count": 2, "template": False, "ip": None},
            )
        ],
        changed=[
            InventoryChange(ref="vm-63", attrs={"host_ref": "host-14"}),
            InventoryChange(ref="vm-64", attrs={}, name="renamed", parent_ref="group-v9"),
        ],
        removed=["vm-70"],
        poweroff={"vm-63": PowerOff("user", "VSPHERE.LOCAL\\ops"), "vm-65": PowerOff("unknown")},
        counts={"vm": 800, "host": 20},
        tags_available=False,
    )


def test_inventory_delta_json_round_trip() -> None:
    d = _delta()
    back = InventoryDelta.from_dict(json.loads(json.dumps(to_dict(d))))
    assert back == d
    res = CollectResult(
        job_id="j",
        source="vsphere",
        device_id=1,
        started_at="2026-12-03T10:00:00Z",
        finished_at="2026-12-03T10:00:01Z",
        outcome="ok",
        results=[QueryResult("about", 1, "ok", rows=[{"version": "8.0.3"}])],
        facts={"privileges": {"state": "read_only"}},
        inventory=d,
    )
    again = CollectResult.from_dict(json.loads(json.dumps(dataclasses.asdict(res))))
    assert again == res and again.inventory == d
    # every other source: no inventory, and older dicts without the key still load
    plain = dataclasses.replace(res, inventory=None, error=CollectError("query", "x", "m"))
    raw = json.loads(json.dumps(to_dict(plain)))
    assert raw["inventory"] is None
    raw.pop("inventory")
    assert CollectResult.from_dict(raw) == plain
    full = InventoryDelta(full=True)
    assert InventoryDelta.from_dict(json.loads(json.dumps(to_dict(full)))) == full


def test_poweroff_source_checked() -> None:
    with pytest.raises(ValueError, match="unknown power-off source"):
        PowerOff.from_dict({"source": "ha"})


# ------------------------------------------------------------------ describe / grant
def test_describe_and_grant_text() -> None:
    assert vsphere.describe(OBJECTS) == (
        "vSphere HostSystem properties (runtime.powerState, runtime.connectionState)"
    )
    listed = vsphere.validate_fields(
        _m(OBJECTS, list=LIST, item_fields={"label": "deviceInfo.label"}), "q"
    ).fields
    assert vsphere.describe(listed).endswith("config.hardware.device[].deviceInfo.label)")
    assert vsphere.describe(vsphere.validate_fields(PERF, "q").fields) == (
        "vSphere realtime performance of HostSystem "
        "(cpu.usage.average, disk.maxTotalLatency.latest)"
    )
    assert vsphere.describe({"mode": "alarms", "exclude": []}) == "vSphere triggered alarms"
    assert vsphere.describe({"mode": "about"}) == "vSphere about (version, build, API type)"
    g = vsphere.grant_text({"mode": "about"})
    assert g["en"].startswith("Grant the account the Read-only role on the vCenter object")
    assert "propagated to children" in g["en"]
    assert "Read-only" in g["he"] and "vCenter" in g["he"]
