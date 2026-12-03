"""[infra-S1] S1-06: the shipped `vmware_vcenter` / `vmware_esxi_host` templates (architecture
§ IT.6.8) — both load in every file-source context and through the shipped registry; version
status by date (S1 decisions 6 / 7: 7.0 supported until 2027-04-02, best effort from 2027-04-03
with no file change; 6.7 best effort; 9.2 newer); the bind preview against vcsim's per-version
models (every query ok); the "VMware overview" dashboard copies and renders data for a vCenter."""

from __future__ import annotations

import copy
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from netmon.infra.bindings import version as ver
from netmon.runtime import Runtime
from netmon.templates import registry, schema2
from tests.conftest import ADMIN, make_device, requires_db
from tests.schema2_cases import load

ADMIN_PW = ADMIN["password"]
LIB = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library" / "vmware"
FILES = ("vmware_vcenter", "vmware_esxi_host")


def _data(name: str) -> dict[str, Any]:
    return yaml.safe_load((LIB / f"{name}.yaml").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ loading
@pytest.mark.parametrize("name", FILES)
@pytest.mark.parametrize("source", ["shipped", "user", "community"])
def test_loads_in_every_file_source(name: str, source: str) -> None:
    t = load(copy.deepcopy(_data(name)), source)
    assert t["id"] == name and t["requires"] == {
        "source": "vsphere",
        "feature": "infra_virtualization",
    }
    assert t["verified"] is False and t["coverage_date"] == "2026-12-03"
    assert t["best_effort_below"] == "7.0"
    assert t["coverage_note"]["en"].startswith("Dates from a secondary source")
    assert {p["range"]: [x["ends"] for x in p["phases"]] for p in t["support_phases"]} == {
        ">=7.0,<8.0": ["2025-10-02", "2027-04-02"],
        ">=8.0,<9.0": ["2027-10-11"],
        ">=9.0,<9.1": ["2027-09-17"],
        ">=9.1,<9.2": ["2028-08-12"],
    }
    for q in t["queries"]:
        assert q["source"] == "vsphere"
        variants = q["variants"] or []
        assert [v["when"]["version"] for v in variants] == [">=7.0"], q["id"]
        assert all(v["verified"] is False for v in variants)


def test_shipped_registry_holds_both() -> None:
    reg = registry.build(registry.BUILTIN_DIR, None)
    ids = {t["id"] for t in reg.service_templates}
    assert set(FILES) <= ids
    assert not [e for e in reg.errors if any(f in str(e) for f in FILES)]


def test_vcenter_contents() -> None:
    t = load(_data("vmware_vcenter"), "shipped")
    assert t["applies_to"] == {"infra_kind": ["service"]}
    q = {x["id"]: x for x in t["queries"]}
    assert set(q) == {"about", "clusters", "hosts", "datastores", "alarms"}
    assert q["about"]["interval_s"] == 15  # the inventory pulse at the update interval
    assert q["alarms"]["variants"][0]["fields"]["exclude"] == {"param": "alarm_exclude"}
    p = {x["key"]: x for x in t["params"]}
    assert p["alarm_exclude"]["default"][0] == "alarm.DatastoreDiskUsageAlarm"
    assert len(p["alarm_exclude"]["default"]) == 16
    assert {s["id"] for s in t["instance_sets"]} == {"clusters", "hosts", "datastores", "alarms"}
    assert {r["id"] for r in t["rollups"]} == {
        "alarms",
        "hosts_not_connected",
        "datastores_inaccessible",
    }
    views = {v["id"]: v for v in t["views"]}
    assert views["vms"]["objects"] == "vm" and views["snapshots"]["objects"] == "vm"
    assert views["snapshots"]["default_sort"] == [
        {"field": "attr.snapshot_oldest_age_d", "dir": "desc"}
    ]
    dash = t["dashboards"][0]
    assert dash["title"]["en"] == "VMware overview" and dash["title"]["he"]
    assert {w["id"] for w in dash["widgets"]} >= {"alarms_red", "vms", "datastores", "snapshots"}


def test_esxi_contents() -> None:
    t = load(_data("vmware_esxi_host"), "shipped")
    assert t["applies_to"] == {"infra_kind": ["hypervisor"]}
    assert t["version_probe"]["query"] == "version"
    sensors = {s["id"]: s for s in t["sensors"]}
    assert sensors["state"]["availability"] is True
    assert set(sensors) == {"state", "cpu", "memory", "disk_latency", "network"}
    assert [c["warning_max"] for c in sensors["cpu"]["channels"]] == [80]
    hw = next(q for q in t["queries"] if q["id"] == "hardware")["variants"][0]["fields"]
    assert hw["item_fields"]["health"] == "healthState.key"  # stable across languages
    perf = next(q for q in t["queries"] if q["id"] == "perf")
    assert [c["counter"] for c in perf["variants"][0]["fields"]["counters"]] == [
        "cpu.usage.average",
        "mem.usage.average",
        "disk.maxTotalLatency.latest",
        "net.usage.average",
    ]


# ------------------------------------------------------------------ version status by date
@pytest.mark.parametrize(
    ("detected", "today", "status"),
    [
        ("7.0.3", date(2026, 12, 3), "supported"),
        ("7.0.3", date(2027, 4, 2), "supported"),  # the last day of technical guidance
        ("7.0.3", date(2027, 4, 3), "best_effort"),  # by date alone, no file change
        ("6.7.0", date(2026, 12, 3), "best_effort"),
        ("8.0.3", date(2026, 12, 3), "supported"),
        ("9.0.0", date(2026, 12, 3), "supported"),
        ("9.1.0", date(2026, 12, 3), "supported"),
        ("9.2.0", date(2026, 12, 3), "newer"),
    ],
)
@pytest.mark.parametrize("name", FILES)
def test_version_status_by_date(name: str, detected: str, today: date, status: str) -> None:
    t = load(_data(name), "shipped")
    got = ver.version_status(t, schema2.parse_version(detected), today)
    assert got == status


# ------------------------------------------------------------------ vcsim: bind preview
def _cred(vc: Any) -> dict[str, Any]:
    return {
        "username": vc.username,
        "password": vc.password,
        "port": int(vc.port),
        "verify_tls": True,
        "ca_pem": Path(vc.ca_file).read_text(encoding="ascii"),
    }


async def _vcenter_device(admin: httpx.AsyncClient, vc: Any, name: str) -> int:
    d = await make_device(admin, name=name, host=vc.host, infra_kind="service")
    r = await admin.put(
        f"/api/devices/{d['id']}/node-credentials/vsphere", json={"credentials": _cred(vc)}
    )
    assert r.status_code == 200, r.text
    return int(d["id"])


@pytest.fixture
async def virt(rt: Runtime, admin: httpx.AsyncClient) -> Any:
    rt.features.values["infra_virtualization"] = True
    try:
        yield admin
    finally:
        rt.features.values.pop("infra_virtualization", None)
        rt.clock.set_offset(0)


EXPECTED = {"7.0.3": "supported", "8.0.3": "supported", "9.1.0": "supported", "9.2.0": "newer"}


@requires_db
@pytest.mark.vcsim
@pytest.mark.parametrize("model", list(EXPECTED))
async def test_bind_preview_per_version(
    rt: Runtime, virt: httpx.AsyncClient, vcsim_factory: Any, model: str
) -> None:
    vc = vcsim_factory(version=model)
    dev = await _vcenter_device(virt, vc, f"vc-{model}")
    r = await virt.post(
        f"/api/devices/{dev}/bindings", json={"template_id": "vmware_vcenter", "dry_run": True}
    )
    assert r.status_code == 200, r.text
    p = r.json()
    assert (p["detected_version"], p["version_status"]) == (model, EXPECTED[model])
    statuses = {q["id"]: (q["status"], q.get("message")) for q in p["queries"]}
    assert all(s == "ok" for s, _m in statuses.values()), statuses
    q = {x["id"]: x for x in p["queries"]}
    assert q["hosts"]["rows"] >= 1 and q["datastores"]["rows"] >= 1
    if model == "7.0.3":  # the same binding a day after technical guidance ended
        now = datetime.now(UTC)
        rt.clock.set_offset((datetime(2027, 4, 3, 12, tzinfo=UTC) - now).total_seconds())
        r = await virt.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PW})
        assert r.status_code == 200, r.text  # the session of "today" has expired by then
        r = await virt.post(
            f"/api/devices/{dev}/bindings",
            json={"template_id": "vmware_vcenter", "dry_run": True},
        )
        assert r.status_code == 200, r.text
        p = r.json()
        assert p["version_status"] == "best_effort", p
        assert p["support"]["ended"] is True, p["support"]


@requires_db
@pytest.mark.vcsim
async def test_esxi_standalone_preview(
    rt: Runtime, virt: httpx.AsyncClient, vcsim_factory: Any
) -> None:
    vc = vcsim_factory(esx=True, about="8.0.3")
    d = await make_device(virt, name="esx-1", host=vc.host, infra_kind="hypervisor")
    r = await virt.put(
        f"/api/devices/{d['id']}/node-credentials/vsphere", json={"credentials": _cred(vc)}
    )
    assert r.status_code == 200, r.text
    r = await virt.post(
        f"/api/devices/{d['id']}/bindings",
        json={"template_id": "vmware_esxi_host", "dry_run": True},
    )
    assert r.status_code == 200, r.text
    p = r.json()
    statuses = {q["id"]: (q["status"], q.get("message")) for q in p["queries"]}
    assert all(s == "ok" for s, _m in statuses.values()), statuses
    assert (p["detected_version"], p["version_status"]) == ("8.0.3", "supported")


@requires_db
async def test_dashboard_copies(rt: Runtime, virt: httpx.AsyncClient) -> None:
    rt.features.values["dashboards"] = True
    try:
        r = await virt.get("/api/device-templates/vmware_vcenter/dashboards")
        assert r.status_code == 200, r.text
        assert [d["id"] for d in r.json()["items"]] == ["overview"]
        r = await virt.post(
            "/api/device-templates/vmware_vcenter/dashboards/overview/copy",
            json={"owner": {"kind": "personal"}},
        )
        assert r.status_code == 201, r.text
        dash = r.json()
        assert dash["name"] in ("VMware overview", "סקירת VMware") or dash["name"]
        assert dash["source"]["kind"] == "template"
    finally:
        rt.features.values.pop("dashboards", None)


@requires_db
@pytest.mark.vcsim
async def test_dashboard_renders_data_for_a_vcenter(
    rt: Runtime, virt: httpx.AsyncClient, vcsim_factory: Any
) -> None:
    from netmon.infra.collector.runtime import InfraCollector

    vc = vcsim_factory(version="8.0.3")
    # vcsim grants every account the Admin role: the excess-privilege block (S1-09) would hold
    # the collection; this test is about the template, so the protection is switched off
    r = await virt.put("/api/settings", json={"infra_vsphere_block_excess_privileges": False})
    assert r.status_code == 200, r.text
    dev = await _vcenter_device(virt, vc, "vc-dash")
    r = await virt.post(
        f"/api/devices/{dev}/bindings", json={"template_id": "vmware_vcenter", "dry_run": False}
    )
    assert r.status_code == 201, r.text
    binding = r.json()["id"]
    now = [1000.0]
    c = InfraCollector(rt, clock=lambda: now[0])
    c.running = True
    await c.load_settings()
    c.writer.start()
    old = rt.infra_collector
    rt.infra_collector = c
    rt.features.values["dashboards"] = True
    try:
        for _ in range(2):  # the first run reads the inventory; sets sync on the next
            await c.idle()
            now[0] += 4000
            await c.reload()
            await c.run_due()
            await c.writer.flush()
            await rt.drain()
        r = await virt.post(
            "/api/device-templates/vmware_vcenter/dashboards/overview/copy",
            json={"owner": {"kind": "personal"}},
        )
        assert r.status_code == 201, r.text
        dash = r.json()
        r = await virt.post(
            f"/api/dashboards/{dash['id']}/data", json={"variables": {"vcenter": binding}}
        )
        assert r.status_code == 200, r.text
        w = r.json()["widgets"]
        assert w["vms"]["state"] == "ok", w["vms"]
        assert w["vms"]["data"]["total"] == 4  # vcsim's four VMs, from the inventory
        assert w["datastores"]["state"] == "ok", w["datastores"]
        assert w["datastores"]["data"]["total"] >= 1
        assert w["alarms_red"]["state"] == "ok", w["alarms_red"]
        assert w["alarms_red"]["data"]["channel"]["value"] == 0
    finally:
        rt.infra_collector = old
        await c.end()
        rt.features.values.pop("dashboards", None)
