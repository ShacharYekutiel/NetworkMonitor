"""Mellanox / NVIDIA switch templates (Onyx / MLNX-OS, Cumulus Linux, SONiC) and their read-only
config backup drivers.

NOT verified on real equipment: there was no device and no SNMP walk. Identification samples are
marked "sourced" (published text, see tests/fixtures/mellanox/README.md) or "synthetic" (made up
in the documented format). The simulated walks are SYNTHETIC, built only from standard-MIB
objects, to prove the template mechanics (which sensors are created, how values are scaled and
mapped), not that a real switch answers these OIDs."""

from __future__ import annotations

import re
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from netmon.configbackup import drivers, normalize
from netmon.discovery.classify import classify_host, suggest_template
from netmon.templates.library import VENDOR_PREFIX, load_dir
from tests.conftest import make_device, requires_db
from tests.snmpsim_agents import FIXED, RAM, Record, host_resources, interfaces, start_agent, system

LIB = Path(__file__).resolve().parents[1] / "netmon" / "templates" / "library"
IDS = ("mellanox_onyx", "nvidia_cumulus", "sonic")
NOTES = Path(__file__).resolve().parent / "fixtures" / "mellanox" / "README.md"

# ------------------------------------------------------------------ identification samples
# sourced: LibreNMS test data cumulus_mellanox (a real Cumulus 4.2.1 walk)
CUMULUS_4_DESCR = (
    "Linux mlnx-sw-1 4.19.0-cl-1-amd64 #1 SMP Cumulus 4.19.94-1+cl4.2.1u1 (2020-08-28) x86_64"
)
# sourced: IXP Manager mailing list, SONiC on an SN2700
SONIC_DESCR = (
    "SONiC Software Version: SONiC.202012.29-08bf372b - HwSku: ACS-MSN2700 - "
    "Distribution: Debian 10.8 - Kernel: 4.19.0-12-2-amd64"
)
NET_SNMP_LINUX = "1.3.6.1.4.1.8072.3.2.10"

SAMPLES = [
    # (label, sysObjectID, sysDescr, expected template)
    ("onyx SN2700 (synthetic descr)", "1.3.6.1.4.1.33049.1.1.1.2700",
     "MSN2700,Onyx,SWv3.10.4006", "mellanox_onyx"),
    ("onyx SN4600C, unknown descr", "1.3.6.1.4.1.33049.1.1.1.460013", "Linux", "mellanox_onyx"),
    ("onyx model this release never heard of (synthetic OID)",
     "1.3.6.1.4.1.33049.1.1.1.98765", "", "mellanox_onyx"),
    ("mlnx-os InfiniBand SB7800", "1.3.6.1.4.1.33049.1.1.1.7800",
     "SB7800,MLNX-OS,SWv3.9.2000", "mellanox_onyx"),
    ("onyx outside the product arc, Onyx in sysDescr (synthetic)", "1.3.6.1.4.1.33049.2.1",
     "MSN2010,Onyx,SWv3.8.2004", "mellanox_onyx"),
    ("cumulus 4.2.1 (sourced, Net-SNMP OID)", NET_SNMP_LINUX, CUMULUS_4_DESCR, "nvidia_cumulus"),
    ("cumulus default sysObjectID (sourced OID, plain descr)", "1.3.6.1.4.1.40310", "Linux",
     "nvidia_cumulus"),
    ("cumulus 5.x (synthetic descr)", NET_SNMP_LINUX,
     "Linux leaf01 6.1.0-cl-1-amd64 #1 SMP PREEMPT_DYNAMIC Debian 6.1.38-4+cl5.9.1u1 "
     "(2024-05-07) x86_64", "nvidia_cumulus"),
    ("sonic on SN2700 (sourced)", NET_SNMP_LINUX, SONIC_DESCR, "sonic"),
    ("sonic other vendor build (synthetic)", "1.3.6.1.4.1.674.11000.5000.100",
     "SONiC Software Version: SONiC.4.2.0-Enterprise_Base - HwSku: DellEMC-S5248f-P-25G - "
     "Distribution: Debian 10.13 - Kernel: 5.10.0-21-2-amd64", "sonic"),
]  # fmt: skip

NOT_OURS = [
    ("UFM appliance (MELLANOX-PRODUCTS-MIB ufmAppliance)", "1.3.6.1.4.1.33049.1.1.2.1", "Linux"),
    ("mellanox enterprise, no Onyx marker", "1.3.6.1.4.1.33049.2.1", "Linux host 5.4"),
    ("plain Ubuntu", NET_SNMP_LINUX, "Linux web1 5.15.0-91-generic #101-Ubuntu SMP x86_64"),
    ("Debian server named cumulus", NET_SNMP_LINUX,
     "Linux cumulus-backup 6.1.0-18-amd64 #1 SMP PREEMPT_DYNAMIC Debian 6.1.76-1 x86_64"),
    ("server named sonic", NET_SNMP_LINUX, "Linux sonic-dev 6.1.0-18-amd64 #1 SMP x86_64"),
]  # fmt: skip


def _suggest(oid: str, descr: str) -> str:
    c = classify_host(oid, descr, "sw1", [], False, [22, 443], True)
    return suggest_template(
        {
            "device_class": c.device_class,
            "vendor": c.vendor,
            "snmp_ok": True,
            "open_ports": [22, 443],
            "sys_object_id": oid,
            "sys_descr": descr,
        }
    )


@pytest.mark.parametrize(("label", "oid", "descr", "want"), SAMPLES, ids=[s[0] for s in SAMPLES])
def test_identification(label: str, oid: str, descr: str, want: str) -> None:
    assert _suggest(oid, descr) == want


@pytest.mark.parametrize(("label", "oid", "descr"), NOT_OURS, ids=[s[0] for s in NOT_OURS])
def test_not_identified(label: str, oid: str, descr: str) -> None:
    assert _suggest(oid, descr) not in IDS


# ------------------------------------------------------------------ [1.8.1] classification
CLASSES = {  # label -> (device_class, vendor)
    "onyx SN2700 (synthetic descr)": ("switch", "mellanox"),
    "onyx SN4600C, unknown descr": ("switch", "mellanox"),
    "onyx model this release never heard of (synthetic OID)": ("switch", "mellanox"),
    "mlnx-os InfiniBand SB7800": ("switch", "mellanox"),
    "onyx outside the product arc, Onyx in sysDescr (synthetic)": ("switch", "mellanox"),
    "cumulus 4.2.1 (sourced, Net-SNMP OID)": ("switch", "nvidia"),
    "cumulus default sysObjectID (sourced OID, plain descr)": ("switch", "nvidia"),
    "cumulus 5.x (synthetic descr)": ("switch", "nvidia"),
    "sonic on SN2700 (sourced)": ("switch", "sonic"),
    "sonic other vendor build (synthetic)": ("switch", "sonic"),
}


@pytest.mark.parametrize(("label", "oid", "descr", "want"), SAMPLES, ids=[s[0] for s in SAMPLES])
def test_classified_as_switch(label: str, oid: str, descr: str, want: str) -> None:
    c = classify_host(oid, descr, "sw1", [], False, [22, 443], True)
    assert (c.device_class, c.vendor, c.confidence, c.classified_by) == (
        *CLASSES[label],
        "high",
        "snmp",
    )


@pytest.mark.parametrize(("label", "oid", "descr"), NOT_OURS, ids=[s[0] for s in NOT_OURS])
def test_not_classified_as_switch(label: str, oid: str, descr: str) -> None:
    c = classify_host(oid, descr, "x", [], False, [22], True)
    assert c.device_class == "server"
    assert c.vendor == ("mellanox" if "33049" in oid else "linux")


def test_neo_appliance_not_a_switch() -> None:
    c = classify_host(
        "1.3.6.1.4.1.33049.1.1.3.1", "Linux neo 5.4.0 x86_64", "neo", [], False, [], True
    )
    assert (c.device_class, c.vendor) == ("server", "mellanox")


# ------------------------------------------------------------------ library / schema
def test_templates_load_unverified_standard_mibs_only() -> None:
    templates, errors = load_dir(LIB, "builtin")
    assert errors == []
    by_id = {t["id"]: t for t in templates}
    for tid in IDS:
        t = by_id[tid]
        assert t["file"] == f"mellanox/{tid}.yaml"
        assert t["verified"] is False and t["verified_note"]
        assert t["description"]["en"].startswith("NOT YET VERIFIED on real equipment")
        assert t["description"]["he"].startswith("טרם נבדק על ציוד אמיתי")
        assert t["requires_snmp"] is True and t["priority"] == 50 and t["replaces"] == []
        kinds = [e["kind"] for e in t["entries"]]
        assert kinds.count("snmp_interfaces") == 1
        for e in t["entries"]:
            oids = [e.get("walk_oid"), e.get("label_oid"), e.get("percent_of_column")]
            oids += [f["oid"] for f in e.get("filters", [])]
            assert not any(o and o.startswith(VENDOR_PREFIX) for o in oids), (tid, e)
        iface = next(e for e in t["entries"] if e["kind"] == "snmp_interfaces")
        assert iface["exclude_if_types"] == [1, 24, 53, 131, 136] and iface["oper_up_only"]


def test_notes_file_lists_every_oid() -> None:
    """Every OID a template reads has a line in the certainty notes."""
    text = NOTES.read_text(encoding="utf-8")
    templates, _ = load_dir(LIB, "builtin")
    for t in (x for x in templates if x["id"] in IDS):
        for e in t["entries"]:
            for o in [e.get("walk_oid"), e.get("label_oid")] + [
                f["oid"] for f in e.get("filters", [])
            ]:
                if o:
                    table = o.rsplit(".", 1)[0] if o.startswith("1.3.6.1.2.1.99.") else o
                    assert table in text, (t["id"], o)


# ------------------------------------------------------------------ config backup drivers
D = drivers.library().drivers


def test_drivers_load_read_only() -> None:
    assert drivers.library().errors == []
    onyx = D["mellanox_onyx"]
    assert onyx.confidence == "unverified"
    assert onyx.mode == "shell" and onyx.enable is not None
    assert onyx.session_setup == ("no cli session paging enable",)
    assert [c.command for c in onyx.commands] == ["show running-config"]
    # [1.8.1] SONiC (config_db JSON) and Cumulus NVUE (YAML) print SNMP community names as keys:
    # masked by the structure rules of the context-aware masking (fixtures/mellanox/README.md)
    for did, cmd in (
        ("sonic", "show runningconfiguration all"),
        ("nvidia_cumulus", "nv config show"),
    ):
        d = D[did]
        assert d.confidence == "unverified" and d.mode == "exec"
        assert [c.command for c in d.commands] == [cmd]
        assert d.structure is not None and d.structure.keys_under


@pytest.mark.parametrize(
    "cmd",
    ["nv config apply", "nv config show -o json", "nv config show -o json; reboot",
     "nv config show --color off", "nv set system hostname x", "nv config showx",
     "nv config show ", " nv config show", "nv  config show", "NV config show", "nv config",
     "nv show system", "nv config show | tee x", "nv config save", "nv unset system"],
)  # fmt: skip
def test_nvue_exact_match_only(cmd: str) -> None:
    with pytest.raises(drivers.DriverError):
        drivers.check_backup_command(cmd, "commands[0].command")


def test_nvue_exact_command_allowed() -> None:
    assert drivers.check_backup_command("nv config show", "c") == "nv config show"
    with pytest.raises(drivers.DriverError):  # not a session command either
        drivers.check_setup_command("nv config show", "session_setup[0]")


@pytest.mark.parametrize(
    "setup", ["cli session paging enable", "no cli default paging enable", "configure terminal"]
)
def test_paging_allow_list_is_exact(setup: str) -> None:
    with pytest.raises(drivers.DriverError):
        drivers.check_setup_command(setup, "session_setup[0]")
    assert drivers.check_setup_command("No CLI  session paging enable", "x")


@pytest.mark.parametrize(
    ("templates", "oid", "want"),
    [
        (["mellanox_onyx"], None, ("mellanox_onyx", "template")),
        ([], "1.3.6.1.4.1.33049.1.1.1.2410", ("mellanox_onyx", "sys_object_id")),
        ([], "1.3.6.1.4.1.33049.1.1.2.1", (None, None)),  # UFM appliance
        (["sonic"], NET_SNMP_LINUX, ("sonic", "template")),
        ([], NET_SNMP_LINUX, (None, None)),
        (["nvidia_cumulus"], NET_SNMP_LINUX, ("nvidia_cumulus", "template")),
    ],
)
def test_match_driver(templates: list[str], oid: str | None, want: tuple) -> None:
    assert drivers.match_driver(D, templates, oid) == want


@pytest.mark.parametrize(
    "prompt",
    ["sw-1 [standalone: master] >", "sw-1 [standalone: master] # ",
     "switch-a1b2c3 [my-mlag: standby] #", "switch >", "switch #"],
)  # fmt: skip
def test_onyx_prompt(prompt: str) -> None:
    assert re.search(D["mellanox_onyx"].prompt or "", prompt)
    assert re.search(D["mellanox_onyx"].enable.when, "sw-1 [standalone: master] >")  # type: ignore[union-attr]


# synthetic output in the documented Onyx format
ONYX_RAW = (
    'show running-config\r\n##\r\n## Running database "initial"\r\n'
    "## Generated at 2026/12/02 10:05:16 +0000\r\n## Hostname: sw-1\r\n##\r\n"
    "interface ethernet 1/1 description uplink\r\n"
    "snmp-server community s3cr3t ro\r\n"
    "username admin password 7 $6$abcdef$xyz\r\n"
    "radius-server key 7 radkey\r\n"
    "snmp-server user mon v3 auth sha authkey1 priv aes-128 privkey1\r\n"
    "sw-1 [standalone: master] # "
)


def test_onyx_normalisation() -> None:
    n = normalize.normalize([("show running-config", ONYX_RAW)], D["mellanox_onyx"])
    assert n.text == (
        '##\n## Running database "initial"\n## Hostname: sw-1\n##\n'
        "interface ethernet 1/1 description uplink\n"
        "snmp-server community <secret removed> ro\n"
        "username admin password 7 <secret removed>\n"
        "radius-server key 7 <secret removed>\n"
        "snmp-server user mon v3 auth sha <secret removed> priv aes-128 <secret removed>\n"
    )
    later = ONYX_RAW.replace("10:05:16", "11:11:11")
    assert normalize.normalize([("show running-config", later)], D["mellanox_onyx"]).sha256 == (
        n.sha256
    )


# ------------------------------------------------------------------ simulated walks (SYNTHETIC)
ENT_SENSOR = "1.3.6.1.2.1.99.1.1.1"
ENT_PHYS = "1.3.6.1.2.1.47.1.1.1.1"
ENT_STATE_OPER = "1.3.6.1.2.1.131.1.1.1.3"


def _free_udp_port(ip: str) -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((ip, 0))
    port = s.getsockname()[1]
    s.close()
    return port


def entity_sensors(rows: list[tuple[int, str, int, int, int, int, int]]) -> list[Record]:
    """rows: (entPhysicalIndex, entPhysicalName, entPhySensorType, scale, precision, value,
    oper status). Standard ENTITY-MIB / ENTITY-SENSOR-MIB objects only."""
    out: list[Record] = []
    for i, name, typ, scale, prec, value, oper in rows:
        out += [
            (f"{ENT_SENSOR}.1.{i}", 2, str(typ)),
            (f"{ENT_SENSOR}.2.{i}", 2, str(scale)),
            (f"{ENT_SENSOR}.3.{i}", 2, str(prec)),
            (f"{ENT_SENSOR}.4.{i}", 2, str(value)),
            (f"{ENT_SENSOR}.5.{i}", 2, str(oper)),
            (f"{ENT_PHYS}.5.{i}", 2, "8"),  # sensor(8)
            (f"{ENT_PHYS}.7.{i}", 4, name),
        ]
    return out


# (index, name, type, scale, precision, value, oper): celsius 8, rpm 10, watts 6, volts DC 4
SENSORS = [
    (100011, "Ambient T1", 8, 9, 1, 315, 1),           # 31.5 °C
    (401191311, "L01/QSFP-ASIC-1/T1", 8, 8, 0, 74000, 1),  # 74 °C (milli) -> warning
    (501020021, "FAN1/FAN/F1", 10, 9, 0, 9000, 1),
    (601010031, "PS1/PS/P1", 6, 9, 0, 120, 3),         # nonoperational -> down
    (601010051, "PS1/PS/V1", 4, 9, 2, 1200, 1),
    (1000012742, "Port 127 RX", 7, 9, 0, 1, 1),        # dBm-like type 7: not selected
]  # fmt: skip
BASE_IFACES = [(1, "mgmt0", 6, 1), (24, "lo", 24, 1)]


def onyx_records() -> list[Record]:
    recs = system("MSN2700,Onyx,SWv3.10.4006", "1.3.6.1.4.1.33049.1.1.1.2700", "sw-onyx")
    recs += interfaces([*BASE_IFACES, (101, "Eth1/1", 6, 1), (102, "Eth1/2", 6, 2)])
    recs += host_resources(
        [(1, RAM, "Physical memory", 1024, 1000, 400), (31, FIXED, "/", 4096, 1000, 100)]
    )
    recs += entity_sensors(SENSORS)
    # ENTITY-STATE-MIB: chassis (3) is filtered out; PSU (6) enabled, fan (7) disabled
    for i, cls, name, oper in ((1, 3, "Chassis", 3), (60100, 6, "PS1", 3), (50100, 7, "FAN1", 2)):
        recs += [(f"{ENT_PHYS}.5.{i}", 2, str(cls)), (f"{ENT_PHYS}.7.{i}", 4, name)]
        recs += [(f"{ENT_STATE_OPER}.{i}", 2, str(oper))]
    return recs


def cumulus_records() -> list[Record]:
    recs = system(CUMULUS_4_DESCR, NET_SNMP_LINUX, "leaf01")  # sourced identity
    recs += interfaces([*BASE_IFACES, (3, "swp1", 6, 1), (4, "swp2", 6, 2)])
    recs += host_resources(
        [(1, RAM, "Physical memory", 1024, 1000, 400), (36, FIXED, "/", 4096, 1000, 100)]
    )
    recs += entity_sensors(SENSORS)
    return recs


def sonic_records() -> list[Record]:
    recs = system(SONIC_DESCR, NET_SNMP_LINUX, "sonic")  # sourced identity
    recs += interfaces([*BASE_IFACES, (1001, "Ethernet0", 6, 1), (1005, "Ethernet4", 6, 2)])
    recs += host_resources([(1, RAM, "Physical memory", 1024, 1000, 400)])
    recs += entity_sensors(SENSORS)
    return recs


@pytest.fixture(scope="module")
def agents() -> Iterator[dict[str, Any]]:
    out: dict[str, Any] = {}
    for key, ip, recs in (
        ("mellanox_onyx", "127.0.8.181", onyx_records()),
        ("nvidia_cumulus", "127.0.8.182", cumulus_records()),
        ("sonic", "127.0.8.183", sonic_records()),
    ):
        a = start_agent(ip, _free_udp_port(ip), {"public": recs})
        if a is None:
            for x in out.values():
                x.stop()
            pytest.skip("snmpsim not available")
        out[key] = a
    yield out
    for a in out.values():
        a.stop()


COMMON = ["Ping", "System", "CPU Load", "Memory"]
ENV = [
    "Temperature Ambient T1",
    "Temperature L01/QSFP-ASIC-1/T1",
    "FAN1/FAN/F1 status",
    "PS1/PS/P1 status",
    "PS1/PS/V1 status",
]
EXPECTED = {
    "mellanox_onyx": [*COMMON, "Disk /", *ENV, "FAN1 state", "PS1 state"],
    "nvidia_cumulus": [*COMMON, "Disk /", *ENV],
    "sonic": [*COMMON, *ENV],
}
UP_PORT = {"mellanox_onyx": "Eth1/1", "nvidia_cumulus": "swp1", "sonic": "Ethernet0"}


@requires_db
@pytest.mark.parametrize("tid", IDS)
async def test_simulated_walk(tid: str, admin: httpx.AsyncClient, agents: dict[str, Any]) -> None:
    agent = agents[tid]
    dev = await make_device(
        admin, name=f"sw-{tid}", host=agent.ip,
        snmp_credentials={"port": agent.port, "timeout_s": 1, "retries": 0},
    )  # fmt: skip
    ident = (await admin.post(f"/api/devices/{dev['id']}/identify")).json()
    assert ident["suggested_template"] == tid, ident
    r = await admin.post(
        f"/api/devices/{dev['id']}/apply-template",
        json={"template_id": tid, "interfaces": "all"},
    )
    assert r.status_code == 200, r.text
    res = r.json()
    created = [c for c in res["created"] if c["type"] != "snmp_interface"]
    assert [c["name"] for c in created] == EXPECTED[tid], res
    ifaces = [c["name"] for c in res["created"] if c["type"] == "snmp_interface"]
    assert len(ifaces) == 2 and any(UP_PORT[tid] in n for n in ifaces), ifaces  # mgmt0 + up port
    assert not any("lo" == n or "Eth1/2" in n or "swp2" in n for n in ifaces)
    bad = [s for s in res["skipped"] if s["reason"] in ("snmp_error", "probe_failed", "no_rows")]
    assert bad == [], bad

    st = {}
    for c in created:
        body = (await admin.post(f"/api/sensors/{c['sensor_id']}/run")).json()
        st[c["name"]] = (body["status"], body["channels"][0]["value"])
    assert st["Temperature Ambient T1"] == ("up", 31.5)
    assert st["Temperature L01/QSFP-ASIC-1/T1"] == ("warning", 74.0)
    assert st["FAN1/FAN/F1 status"][0] == "up"
    assert st["PS1/PS/P1 status"][0] == "down"
    if tid == "mellanox_onyx":
        assert (st["PS1 state"][0], st["FAN1 state"][0]) == ("up", "down")
