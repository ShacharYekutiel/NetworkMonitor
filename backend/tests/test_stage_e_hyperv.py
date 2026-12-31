"""[1.11 stage E] Hyper-V over WinRM (docs/design-1.11.md §13): the shipped `hyperv_host`
template loads, every query is a read kind (no WMI method, no cmdlet), and every query reads its
rows from the WS-Man simulator serving the synthetic Hyper-V overlay (tests/sim/winrm/hyperv)
over the 2022 OS fixture; the channels evaluate to the expected states."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from netmon.infra import kinds
from netmon.infra.bindings import resolve
from netmon.infra.collector import writer
from netmon.infra.collector.interface import DeviceRef, ExecCtx, ResolvedQuery
from tests.schema2_cases import load

REPO = Path(__file__).resolve().parents[2]
FILE = REPO / "backend" / "netmon" / "templates" / "library" / "microsoft" / "hyperv_host.yaml"
SIMW = REPO / "tests" / "sim" / "winrm"
READ_KINDS = {"wmi_class", "perf_counter", "service_state"}


def _tpl(kind: str = "shipped") -> dict[str, Any]:
    return load(yaml.safe_load(FILE.read_text(encoding="utf-8")), kind)


def test_template_is_read_only_and_switch_gated() -> None:
    t = _tpl()
    assert t["requires"] == {
        "source": "winrm", "feature": "infra_virtualization", "collector": "hyperv",
    }  # fmt: skip
    assert t["applies_to"] == {"infra_kind": ["hypervisor"]}
    assert {q["kind"] for q in t["queries"]} <= READ_KINDS
    for q in t["queries"]:
        spec = kinds.get(q["kind"])
        assert spec is not None and spec.safety_class == "R1", q["id"]
    _tpl("user")  # also valid as a user file: nothing in it is shipped-only


def _capture(tmp: Path) -> Path:
    base = SIMW / "fixtures" / "2022"
    classes = json.loads((base / "classes.json").read_text())
    registry = json.loads((base / "registry.json").read_text())
    overlay = json.loads((SIMW / "hyperv" / "overlay.json").read_text())
    svc = classes["root/cimv2"]["Win32_Service"]
    svc["instances"] += [{p: s.get(p) for p in svc["properties"]} for s in overlay["services"]]
    for ns, cl in overlay["classes"].items():
        classes.setdefault(ns, {}).update(cl)
    doc = {
        "format": "netmon-capture/1",
        "source": "winrm",
        "classes": classes,
        "registry": registry,
        "about": {"Version": "10.0.20348", "ProductType": "3", "Caption": "Windows Server 2022"},
    }
    path = tmp / "hyperv-capture.json"
    path.write_text(json.dumps(doc))
    return path


async def test_every_query_against_the_simulator(winrm_sim_factory: Any, tmp_path: Path) -> None:
    from netmon.infra.winrm.session import WinrmSession

    sim = winrm_sim_factory(capture=_capture(tmp_path))
    t = _tpl()
    s = WinrmSession()
    secret = {
        "auth": "basic",
        "username": sim.username(),
        "password": sim.password,
        "port": urlsplit(sim.https_url).port,
        "ca_pem": sim.ca_pem,
    }
    await s.open(DeviceRef(1, "hv", sim.host), secret)
    rows: dict[str, Any] = {}
    try:
        for q in t["queries"]:
            eff = resolve.effective(q, None)
            assert eff is not None
            rq = ResolvedQuery(1, q["id"], eff["kind"], eff["fields"], timeout_s=30)
            res = await kinds.get(rq.kind).execute(s, rq, ExecCtx())  # type: ignore[union-attr]
            assert res.status == "ok", (q["id"], res.message)
            rows[q["id"]] = res.rows
    finally:
        await s.close()
    assert [r["Name"] for r in rows["vmms"]] == ["vmms"]
    assert int(rows["hv_cpu"][0]["PercentTotalRunTime"]) == 37  # the _Total instance only
    vms = {r["ElementName"]: r for r in rows["vms"]}
    assert set(vms) == {"web-01", "db-01", "test-01", "build-01"}  # not the host itself
    by_id = {s["id"]: s for s in t["sensors"]}

    def channel(sensor: dict[str, Any], key: str, data: list[dict[str, Any]]) -> Any:
        ch = next(c for c in sensor["channels"] if c["key"] == key)
        return writer.compute_channel(ch, data, {}, 0.0)

    run = channel(by_id["running"], "running", rows["vms"])
    assert run.value == 2
    state = channel(by_id["vmms"], "state", rows["vmms"])
    assert state.status == "up"
    crit = channel(by_id["vm_health"], "critical", rows["vm_health"])
    assert crit.value == 1
    vm_set = t["instance_sets"][0]
    st = {
        name: channel(vm_set["sensor"], "state", [vms[name]]).status
        for name in ("web-01", "test-01", "build-01")
    }
    assert st == {"web-01": "up", "test-01": "down", "build-01": "warning"}
    health = channel(vm_set["sensor"], "health", [vms["db-01"]]).status
    assert health == "down"
